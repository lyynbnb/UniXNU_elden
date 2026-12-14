#!/usr/bin/env python3
"""
elden_apfs_checkpoint_guard.py
Harvested from brunostjohn/ios-on-switch-lmao commit eb748aa2db:
  - Skip reclaimed older APFS checkpoints in the checkpoint ring (common after
    C3-05 LUN0 Data expansion or 10-15 GB IPA installs) while still failing hard
    if the newest live checkpoint (idx == 0) or a live volume superblock is corrupt.
  - Reject oversized/invalid APFS block sizes (> 65536 B or non-power-of-two)
    before allocation to prevent host OOM on corrupt containers.
"""
from __future__ import annotations

import itertools
import struct
import unittest
from typing import Callable

NX_MAGIC = b"NXSB"
APFS_MAGIC = b"APSB"
OBJECT_TYPE_FS = 0xD
OMAP_VAL_DELETED = 0x1
MIN_APFS_BLOCK_SIZE = 4096
MAX_APFS_BLOCK_SIZE = 65536


class ApfsCheckpointError(Exception):
    pass


def validate_apfs_block_size(block_size: int) -> int:
    if (
        block_size < MIN_APFS_BLOCK_SIZE
        or block_size > MAX_APFS_BLOCK_SIZE
        or (block_size & (block_size - 1)) != 0
    ):
        raise ApfsCheckpointError(
            f"Unsupported/oversized APFS block_size={block_size} (allowed power-of-2 in 4096..65536)"
        )
    return block_size


def fletcher64(block: bytes) -> int:
    words = struct.unpack_from(f"<{(len(block) - 8) // 4}I", block, 8)
    sum1 = sum(words) % 0xFFFFFFFF
    sum2 = sum(itertools.accumulate(words)) % 0xFFFFFFFF
    c1 = 0xFFFFFFFF - ((sum1 + sum2) % 0xFFFFFFFF)
    c2 = 0xFFFFFFFF - ((sum1 + c1) % 0xFFFFFFFF)
    return (c2 << 32) | c1


def checksum_ok(block: bytes) -> bool:
    return len(block) >= 40 and struct.unpack_from("<Q", block, 0)[0] == fletcher64(block)


def object_header(block: bytes) -> tuple[int, int, int, int]:
    oid, xid, kind, subtype = struct.unpack_from("<QQII", block, 8)
    return oid, xid, kind & 0xFFFF, subtype


def live_volume_paddrs(
    nxsb_xid: int,
    entries: dict[tuple[int, int], tuple[int, int]],
    fs_oids: set[int],
) -> set[int]:
    newest: dict[int, tuple[int, int, int]] = {}
    for (oid, at), (flags, paddr) in entries.items():
        if oid in fs_oids and at <= nxsb_xid and (oid not in newest or at > newest[oid][0]):
            newest[oid] = (at, flags, paddr)
    return {paddr for _, flags, paddr in newest.values() if not (flags & OMAP_VAL_DELETED)}


def collect_checkpoint_volumes(
    nxsb_xid: int,
    omap_paddr: int,
    fs_oids: set[int],
    is_newest: bool,
    read_omap_entries: Callable[[int], dict[tuple[int, int], tuple[int, int]]],
    read_block: Callable[[int], bytes],
    blocks: dict[int, bytes],
) -> None:
    try:
        entries = read_omap_entries(omap_paddr)
    except ApfsCheckpointError:
        if is_newest:
            raise
        # Older checkpoints in the ring may reference omap blocks APFS already reclaimed.
        return

    live = live_volume_paddrs(nxsb_xid, entries, fs_oids) if is_newest else set()
    for (oid, _xid), (_flags, paddr) in entries.items():
        if oid not in fs_oids or paddr in blocks:
            continue
        try:
            block = read_block(paddr)
        except ApfsCheckpointError:
            if paddr in live:
                raise
            continue
        if (
            len(block) >= 40
            and block[32:36] == APFS_MAGIC
            and object_header(block)[2] == OBJECT_TYPE_FS
            and (paddr in live or checksum_ok(block))
        ):
            blocks[paddr] = block


def _make_fs_block(oid: int, xid: int, corrupt_cksum: bool = False) -> bytes:
    buf = bytearray(4096)
    struct.pack_into("<QQII", buf, 8, oid, xid, OBJECT_TYPE_FS, 0)
    buf[32:36] = APFS_MAGIC
    ck = fletcher64(bytes(buf))
    struct.pack_into("<Q", buf, 0, ck ^ (1 if corrupt_cksum else 0))
    return bytes(buf)


class TestApfsCheckpointGuard(unittest.TestCase):
    def test_oversized_block_rejected_without_oom(self) -> None:
        self.assertEqual(validate_apfs_block_size(4096), 4096)
        self.assertEqual(validate_apfs_block_size(65536), 65536)
        with self.assertRaises(ApfsCheckpointError):
            validate_apfs_block_size(128 * 1024 * 1024)
        with self.assertRaises(ApfsCheckpointError):
            validate_apfs_block_size(6000)

    def test_reclaimed_older_checkpoint_skipped_but_newest_raises(self) -> None:
        blocks: dict[int, bytes] = {}

        def bad_omap(_paddr: int) -> dict[tuple[int, int], tuple[int, int]]:
            raise ApfsCheckpointError("reclaimed omap")

        # Older checkpoint: silently skipped
        collect_checkpoint_volumes(10, 99, {1024}, False, bad_omap, lambda _: b"", blocks)
        self.assertEqual(blocks, {})

        # Newest checkpoint: must raise
        with self.assertRaises(ApfsCheckpointError):
            collect_checkpoint_volumes(11, 100, {1024}, True, bad_omap, lambda _: b"", blocks)

    def test_live_volume_collected_and_reclaimed_stale_block_skipped(self) -> None:
        good = _make_fs_block(1024, 11)
        blocks: dict[int, bytes] = {}
        entries = {(1024, 11): (0, 50), (1024, 9): (0, 49)}

        def read_blk(paddr: int) -> bytes:
            if paddr == 50:
                return good
            raise ApfsCheckpointError("reclaimed stale superblock")

        collect_checkpoint_volumes(11, 10, {1024}, True, lambda _: entries, read_blk, blocks)
        self.assertEqual(list(blocks.keys()), [50])


if __name__ == "__main__":
    unittest.main(verbosity=2)
