#!/usr/bin/env python3
"""Grow the known-good 512 MiB APFS Data seed to a large sparse logical size on macOS.

The raw disk image stays sparse.  Only non-zero 4 KiB blocks are packed into
DBRDISK1, so a 224 GiB Data volume has a small boot payload.  File data/hole
extents are discovered with SEEK_DATA/SEEK_HOLE instead of reading holes.
"""
from pathlib import Path
import argparse, hashlib, json, os, plistlib, shutil, struct, subprocess, sys, tempfile

BS = 4096

def read_packed512(path: Path):
    data = path.read_bytes()
    magic, ver, bs, logical, n = struct.unpack_from('<8sIIQQ', data, 0)
    if magic != b'DBRDISK1' or ver != 1 or bs != BS or logical != 536870912:
        raise SystemExit('unexpected 512MiB seed header')
    ext = [struct.unpack_from('<QQ', data, 32 + i * 16) for i in range(n)]
    if 32 + 16 * n > len(data):
        raise SystemExit('truncated extent table')
    return data, logical, ext

def reconstruct_512(inp: Path, outdir: Path):
    data, logical, ext = read_packed512(inp)
    raw = outdir / 'data512.raw'
    raw.touch(); raw.chmod(0o600)
    with raw.open('r+b') as f:
        f.truncate(logical)
        pos = 32 + 16 * len(ext)
        for start, count in ext:
            if start % BS or count % BS or start + count > logical:
                raise SystemExit('bad extent')
            chunk = data[pos:pos+count]
            if len(chunk) != count:
                raise SystemExit('truncated extent payload')
            pos += count
            f.seek(start); f.write(chunk)
        if pos != len(data):
            raise SystemExit('trailing data')
    if raw.read_bytes()[32:36] != b'NXSB':
        raise SystemExit('not an APFS container')
    return raw, logical, ext

def copy_sparse_grow(raw: Path, newraw: Path, logical: int, ext):
    """Copy only the known data extents from the 512 MiB seed into a large sparse file.

    Do not use SEEK_DATA on the freshly reconstructed source here: on macOS APFS,
    SEEK_DATA/SEEK_HOLE behavior on a sparse image is not portable and the first
    attempt produced an invalid raw image.  The source extent table is exact and
    tiny, so copy those extents directly (same method as make_data_seed_2g.py).
    """
    newraw.touch(); newraw.chmod(0o600)
    with newraw.open('r+b') as dst, raw.open('rb') as src:
        dst.truncate(logical)
        for s, count in ext:
            src.seek(s)
            chunk = src.read(count)
            if len(chunk) != count:
                raise SystemExit(f'short extent read at {s}')
            dst.seek(s); dst.write(chunk)

def attach_plist(raw: Path):
    info = plistlib.loads(subprocess.check_output([
        'hdiutil', 'attach', '-readwrite', '-nobrowse', '-owners', 'off',
        '-imagekey', 'diskimage-class=CRawDiskImage', '-plist', str(raw)]))
    return info, [e['dev-entry'] for e in info.get('system-entities', []) if e.get('dev-entry')]

def resize_container(devs, logical: int):
    last = ''
    candidates = ['0', str(logical), f'{logical}b', '224g']
    for size in candidates:
        for target in devs:
            r = subprocess.run(['diskutil', 'apfs', 'resizeContainer', target, size], capture_output=True, text=True)
            out = (r.stdout + r.stderr).strip()
            last = out
            print('resize', target, size, 'rc', r.returncode, out[-500:], flush=True)
            if r.returncode == 0:
                return True
    print('all resize attempts failed:', last, flush=True)
    return False

def sparse_pack(path: Path, packed: Path, logical: int):
    if not hasattr(os, 'SEEK_DATA') or not hasattr(os, 'SEEK_HOLE'):
        raise SystemExit('Python os.SEEK_DATA/SEEK_HOLE unavailable on this host')
    ext = []
    payload = packed.with_suffix('.payload.tmp')
    zero = bytes(BS)
    fd = os.open(path, os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        if size != logical:
            raise SystemExit(f'raw size {size} != logical {logical}')
        cur_start = None; cur_count = 0; pos = 0
        chunk_size = 4 * 1024 * 1024
        with payload.open('wb') as pay:
            while pos < size:
                try:
                    ds = os.lseek(fd, pos, os.SEEK_DATA)
                except OSError:
                    break
                try:
                    de = os.lseek(fd, ds, os.SEEK_HOLE)
                except OSError:
                    de = size
                de = min(de, size)
                ds &= ~(BS - 1)
                p = ds
                while p < de:
                    n = min(chunk_size, de - p)
                    buf = os.pread(fd, n, p)
                    if len(buf) != n:
                        raise SystemExit('short read while packing')
                    for off in range(0, n, BS):
                        page = buf[off:off+BS]
                        if len(page) != BS:
                            break
                        idx = (p + off) // BS
                        if page == zero:
                            if cur_count:
                                ext.append((cur_start, cur_count))
                                cur_start = None; cur_count = 0
                        else:
                            if cur_start is None:
                                cur_start = (p + off) // BS; cur_count = 1
                            elif cur_start + cur_count == idx:
                                cur_count += 1
                            else:
                                ext.append((cur_start, cur_count))
                                cur_start = idx; cur_count = 1
                            pay.write(page)
                    p += n
                pos = de
        if cur_count:
            ext.append((cur_start, cur_count))
    finally:
        os.close(fd)
    with packed.open('wb') as f:
        f.write(struct.pack('<8sIIQQ', b'DBRDISK1', 1, BS, logical, len(ext)))
        for blk, count in ext:
            f.write(struct.pack('<QQ', blk * BS, count * BS))
        with payload.open('rb') as pay:
            shutil.copyfileobj(pay, f, length=1024 * 1024)
    payload.unlink()
    return ext

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--gib', type=int, default=224)
    a = ap.parse_args()
    if sys.platform != 'darwin':
        raise SystemExit('macOS hdiutil/diskutil required')
    inp = a.input.resolve(); out = a.output.resolve()
    if out.exists():
        raise SystemExit('output must be new')
    out.mkdir(parents=True)
    logical = a.gib * 1024 ** 3
    raw, old_logical, old_ext = reconstruct_512(inp, out)
    newraw = out / f'data{a.gib}g.raw'
    print('growing sparse raw', old_logical, '->', logical, flush=True)
    copy_sparse_grow(raw, newraw, logical, old_ext)
    with newraw.open('rb') as f:
        head0 = f.read(4096)
    if head0[32:36] != b'NXSB' or len(head0) != 4096:
        raise SystemExit(f'grown raw is not APFS (head32={head0[32:36]!r}, len={len(head0)})')
    print('grown raw APFS NXSB ok, nx_block_count=', struct.unpack_from('<Q', head0, 40)[0], flush=True)
    info, devs = attach_plist(newraw)
    print('attached', devs, flush=True)
    ok = False
    try:
        ok = resize_container(devs, logical)
        if not ok:
            raise SystemExit('resizeContainer failed')
        listed = subprocess.run(['diskutil', 'apfs', 'list', '-plist'], capture_output=True, text=True)
        (out / 'apfs-list.plist').write_text(listed.stdout if listed.returncode == 0 else listed.stderr)
        mount = next((Path(e['mount-point']) for e in info.get('system-entities', []) if e.get('mount-point')), None)
        if mount is None:
            mounted = subprocess.run(['hdiutil', 'mount', '-plist', devs[0]], capture_output=True, text=True)
            if mounted.returncode == 0:
                mp = plistlib.loads(mounted.stdout.encode())
                mount = next((Path(e['mount-point']) for e in mp.get('system-entities', []) if e.get('mount-point')), None)
        print('mount point', mount, flush=True)
        if mount is None:
            raise SystemExit('APFS seed volume did not mount')
        prefs = plistlib.dumps({'CAEnableDeepFramebuffer': False, 'CAEnableFramebufferCompression': False,
                                'CAEnableIOSurfaceCompression': False}, fmt=plistlib.FMT_BINARY)
        for rel, uid, gid in [('Library/Preferences/com.apple.backboardd.plist', 0, 0),
                              ('Library/Preferences/backboardd.plist', 0, 0),
                              ('mobile/Library/Preferences/com.apple.backboardd.plist', 501, 20),
                              ('mobile/Library/Preferences/backboardd.plist', 501, 20),
                              ('root/Library/Preferences/com.apple.backboardd.plist', 0, 0),
                              ('root/Library/Preferences/backboardd.plist', 0, 0)]:
            dest = mount / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(prefs); dest.chmod(0o644)
            subprocess.run(['sudo', 'chown', f'{uid}:{gid}', str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print('wrote', rel, len(prefs), flush=True)
        subprocess.run(['sync'])
    finally:
        for dev in reversed(devs):
            subprocess.run(['hdiutil', 'detach', dev], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['hdiutil', 'detach', '-force', dev], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if newraw.stat().st_size != logical:
        raise SystemExit('grown image size differs')
    with newraw.open('rb') as f:
        head = f.read(4096)
    if head[32:36] != b'NXSB':
        raise SystemExit('grown image lost APFS container')
    nx_blocks = struct.unpack_from('<Q', head, 40)[0]
    total_blocks = logical // BS
    print('nx_block_count', nx_blocks, 'of', total_blocks, flush=True)
    if not (total_blocks * 0.95 <= nx_blocks <= total_blocks):
        raise SystemExit(f'grown container block count {nx_blocks} too small for {a.gib} GiB volume')
    packed = out / f'data{a.gib}g.packed'
    print('packing non-zero extents...', flush=True)
    ext = sparse_pack(newraw, packed, logical)
    report = {
        'logical_bytes': logical, 'logical_gib': a.gib, 'nx_block_count': nx_blocks,
        'extents': len(ext), 'extent_bytes': sum(c * BS for _, c in ext),
        'packed_bytes': packed.stat().st_size,
        'packed_sha256': hashlib.sha256(packed.read_bytes()).hexdigest(),
        'resize_ok': ok,
    }
    (out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2), flush=True)

if __name__ == '__main__':
    main()
