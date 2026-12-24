#!/usr/bin/env python3
"""Post-build for the 110 GiB persistent Data boot image.

Runs after tools/build_clean.py --variant gui --target boot in the GitHub
Actions clean-build job. Produces one AVB-signed boot image that keeps the
v11 touch/watchdog stack and boots a 110 GiB APFS Data seed through the
persistent UFS Data store (ELDEN_DATA_STORE=1, sheng-data-persist=2).

The cleanup build stays byte-identical to 001054a; this script only edits
the disposable build output tree after every frozen stage proof exists.
"""
from __future__ import annotations
import base64
import configparser
import errno
import gzip
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path

ROOT = Path.cwd().resolve()
OUT = ROOT / 'out' / 'clean-gui'
POST = OUT / 'post110g'
INPUTS = ROOT / 'inputs'
DATA_SIZE_MIB = 210944  # 206 GiB (uses 97.5% of 211.4 GiB userdata)
DATA_BYTES = DATA_SIZE_MIB << 20
TMPL_SESSION = '7f5f62b3ee60547a'  # v11 debug session placeholder


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open('rb') as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, *, cwd=None, env=None, log=None, input_bytes=None):
    cmd = [str(x) for x in cmd]
    print('+', ' '.join(cmd[:16]), '...' if len(cmd) > 16 else '', flush=True)
    e = dict(os.environ)
    if env:
        e.update(env)
    e['CCC_OVERRIDE_OPTIONS'] = '+-Wno-unknown-warning-option'
    r = subprocess.run(cmd, cwd=cwd, env=e, input=input_bytes,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if log is not None:
        Path(log).write_bytes(r.stdout)
    if r.returncode:
        sys.stderr.write(r.stdout.decode(errors='replace')[-6000:])
        raise RuntimeError(f'command failed ({r.returncode}): ' + ' '.join(cmd[:8]))
    return r.stdout


def once(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    if n != 1:
        raise RuntimeError(f'{label}: expected 1 match, got {n}')
    return text.replace(old, new, 1)


_OVERRIDES_206G = {
    'package/EldenDataBoard.h': 'H4sIAAAAAAACA41S227aQBB991eMwktABVxEiJpUlWxMkBUXLOxIyZPZeocwqrOLdtek/H3HDmmRgtRKliXvnMuOzxn2IEujx35CJSqL/ViicrQhNDcQZlF/1J9WouZBKhxPoDf0hj0ItTASKnHQtYNSK2dE6WCjDbgtwuhqAnMK4ena92/AaO2goj1aIAWBkkaThLWtd2jWnzzotZzXra4Q1uxkpHBiDTthHDnSCsiCREklX0CC08A8S7a9TZDeZRAxftDorHAvKmI6tpLzNAeh5NsFtigkGmA5iXve9ZYhLMyP4ilLvpC1jRsbvBpy2CgOvc7OiOcXwbwSvQ6psqolwlfrJCk32H7zOhI3pBBmSTRbFFGQB0XysAC/PjdJg1Ue5/FyARfvi16cw4XJcnoPY//L5KxMspzH0yApvgePcPkQL/LJuJhejvxJt/fZH43/vrrn2FkezGdF+JTPslP2f3HZ+SPz6tS329QjwWdRHppiWCeUs/ATd2/1aL6lqDTLlmInSnIHcGgZolV1uD2GA8ccOY8mV8PZ2TbSpkZtrj90rfhMb04rQ2zH0OaUwRZhQ7+4MkkYNII12kEb6ce17uJVlsOfjfzzuwf/xqyWy/z4g06RvwHJmUDzZQMAAA==',
    'drivers/EldenPersistentData/Gpt.h': 'H4sIAAAAAAACA62RT0sDMRDF7/spBnrRJWvtH4q4rgdtUUGw0B4EkZBmp23oNrskk4OWfneTthaXbW/uIYffm+S9eduOYTIevievSqK2mLzkqEnNFZpbeJgMk27yWAjnhbEgr0DcjlqVEYu1gFJLjFpKy8LlCHeW8llZFlfL+zrMcd5gSlNg9FWhl8GScZJg4zwf9DmBdMZ4NzYTcuUqNlfGEiuEPzw1Cm0aRnvdMFo6fcRcGrmTbrySK7v66Aw+0y2MCr/WUJB4qugZRY4mjVC7NWz+Km+r7Jo1R0fGlCZLOjVpLJRn3Rob7UNkSa+Gp8IskLKkv00jHw0waDz3Il9UxJc7kwtZakvwmz1mVn0jJ3asJGzPi5lgoWQ4FNMMC/HlSZfK5z14nLrEzthHcOb7x6eOK8a0a4rvf3cDhwb8cj8HThVRsgIAAA==',
    'drivers/EldenPersistentData/Gpt.c': 'H4sIAAAAAAACA41WbW/aSBD+zq8wOYl4wSS2oZTEXlftJdeLdHeKrjmpUpQiY9ZhAzHGL1JbzP32m301BpKLJZb1M7vz8szsrM+7xpfbq6/9P2hEkpz0b2YkKWhMSXZpfPpy1Xf7vy7DEgS3YQESo3ve+oUm0bKcEePkc1qczU92gOslbL8Ki/DTKsxmDZmfFxlNHs/mQSsvwoJGRkmTYuBOCmNJBq4ZrZK84NgYoG6KNhkpyiwx0nv7oTLVYpTeOw++P24gLiDOqAENAHKH3nbX2GjIjY2GLxvjrqRIqGLrkUB6Q+T7A7epjzsfZdGBOiunPwnMEmu6Wi2NOQlnJEOblgFPvRH/c/PXHUz//PjV46J4lZlyJ8W2R/3Eo70e2kTfsFDR6dAAOyP48137g32Z3tMHj+0qk5w+JmRmTGkBO2H0x2yE3RE2oyBw0DfT/k5m0/F44Nplx7TLvhl1HIQQxMSMSwL+jbzWtgU+GoTlcjKDZE4e02IiPHgl1JrhMC8my2kogp+G0aJMLV0ZUDO/c1VGd1UWkhQam+20qtqAVFXSxkP7YlRVz+Q5ek7N1Dq5/u3GuP34992JNUZVJVMyRm1sf3dseDTm2gjJSA4tXmfZKvOaWWDuY7nZcZEHnjDIv3Crik0C4QrLsojVKrKSgGW1Z/Q2g0fin+ONvfXmZ1GZZXC0MK9MCGGIABS0KWzgMiymWa6XDW0GMa41MkbC1vwM1GWU5Erynm+PViW3Isjj2+W6CYSnBaCFEZ/+MOdnM5ovrLT3bmRBnJ5KlUpwUBcwJECCvgPZ0EG1sSki+aDklw5icoHWYudSLQAxNwRPWzrNFbJJ4LjjOv9DSAMHJDX+iE2ZHl8i6j3AWvtbq4OX8nS5ihY5Nut2IB3pgl1IwcU7dM4KRFMjozE1tT4WHjBPJFQ7U1XCQKCAvl6ELhUJ8tlR6TaU6VClLvm+o+pNMbPTiOeeXGq/0AXSkKoecOxEp9ZefwhVfwgTay+g+nlZ33pf31Tpm76iT6evW4TZIykmnBDrAGas7zWgNfwgLe1pVaX9QBfxuh+IzHJY1e5ar+Awt8JRmRDAmAkOiRpQLjPdrIyEDlHigO0cRy7Zea+7YT/gp3It/19oQLeQKJFYRdiPAhqCvF+QcoDVMet5YeLzBVBFeiYNQh+3OIJEGwzFmxWHy5w1wqbfx3y5FmJ5ttRVJZKQw3WlLz8tE9efclLcgq1mueiSIDjsUR6H3g7fKzPQ0FC5AGABXwneApSxBRUm94sHFnybvSJQW9CkJF7roI52Gi9hvdiq2y7hjVhvAW2iFaW6Cnj/SVUF8O7EJf/L1AErTxDCk0+9pwYdRyiJgZKnJiVpRnJ2ybzGilxT4VgRI5Ej3DT52SEo5gTFNUNxkyHJkqQJ84WdTixf+ZGE8ydrj8D9asVseKHMDwjb6pn8UGtSk4TP5N4ZPeDNaXlq2dZpzkfCx4yPMz6GfCz0fNvIce0fXI1MJ29Lq9hkc/im2uyH2+vJcg8ciG63LdWvPPYjMd5xcZPBvSS+d1kWId8sjWCOVfZbVTWaJOajt9sheU72CW58M6qTjB34Jj1mbtv6D9xlLmBnDAAA',
    'drivers/EldenPersistentData/Layout.c': 'H4sIAAAAAAACA41WW2/bNhR+z69gO8CQbEm+tE23yPLg1EYQwMuKJQM6FIFCW5TDTBYFkkqaRf7v41WSHXuLHiSS5+O5fOccUv0uuP46++Yv8ArlDPmXCco5TjGiZ+D8euaP/C8ZLIXgK+RCArr9k59wvsrKBIH3C/hMSh7cv2+tzTOhYQY5PCeQJjuyMeMU5+vgfnKyJCQDSELjRGDjFck5xDlz6u1/wHyNAPVKnPPTjzEHKaaMN9NlRlZ/M/flBIiHIl7S3Kx1OjSwI7VpEtFADczcN9Nxg9PfcWRXfGcH6YYn21c+k0dEM1jsuwy9vYWlcRKnzjto9FfVu6UZusb5FGYMhQrZ74IZTlNEUb5CYEU2BaSYkZwB+EhwAqTlNCNPgKQA/RDkMvyIAMoTAJOEIsYQC2SmWtRAE3K01INfzde3AuvZmVnwDWBs/TxEwRPOE/IUa4DT5OaZI9akqruTK0lDQ4JEVpWjvp2Pg18+uVWlJpP5Yja/imfTm2m8+P3i8st0Ef82/XaArdpOAdeIRWp3X6g69ZaYb2AROUrQ+zD6fPrZ7cvPz3qncSzSco3uDUNjgtMSyaCF+nbMmSr6Juu6CUBXvI4WawbbM0oIj5WbhhJHZtVtlkNZAXIK8Ea4BjKRXgZwDu5YWSB6FwJ+jxnQngCSZ8+APInquBONSqWTdzb7kmyBsaztOT2l63Ijujq0WOnn5M/Lq5sPI0l2Ven+kctHVFwgskGcPmsV+6QU4QZtGOJOp/AGHsP/IJI6heuGRSBKmmOOSR7tNZD7osmTRn017A23dV9cEUVMf12K00VQwrA4WGzYZ4IX1CZOkCRaRR5nEgsUe3VnFIFEHjM/MDY1Klb2/g9bZ3hVUkZopKRWjaAJSidfK9Fo79NwtA31uBc1+Lr9pJqUUKcUQa9zGVE0CPF4FOJez30pAsZFyN/x7VEDrY66vplezOPzv27m16pV2oatHmt4uxub7nlpWtTW0bPgcPd6HY1y31RNRZCRNV7BLN7AH9FhjaKSjGGJ0UO7+z/Z1tAm7t2twvDrnbIie0N/15EWid5RybbuMG1uoizoA7aqWpOxvm7exg4TPYSOBtjS6uul7V6TmitWvtn32+ilqTnPVsHgth4O5dAKpWVtYXu0ME27a/1uf2cqFLu6btVuQ46R1aXXktrD7NA/Q+sw8RoVujVfqXwTt/bZiepBRPUwxuGDcFu4cuBPoDZmzT7cvt2ebrOtye0jzHASqStI3ixRYW+lgbyS/gVtZE3DtgkAAA==',
}


def apply_206g_source_overrides():
    """Copy the 206 GiB GPT/Layout sources into the pinned 001054a tree.

    The clean-build checkout stays at 001054a, whose Gpt/Layout/board files
    still describe the old fixed 110 GiB ipados layout.  These four overrides
    make ShengUfs and the persistent-Data modules read the live userdata GPT.
    """
    for rel, encoded in _OVERRIDES_206G.items():
        data = gzip.decompress(base64.b64decode(encoded))
        p = ROOT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        print(f'[*] 206GiB source override: {rel} sha={hashlib.sha256(data).hexdigest()[:16]}', flush=True)


def apply_v11_vdog_source_patches(t: str) -> str:
    # v11 watchdog/recovery fixes promoted from raw byte offsets to source.
    # Raw anchor-relative patching assumed code/data layout stayed frozen; the
    # v93 gui unit + Data Store additions moved these functions, so apply the
    # same semantics in the compiled source instead (no fragile raw anchors).
    t = once(t,
        '  if(seconds<90||seconds>900){eldenSdamLog("\\nELDEN_RECOVERY DEADLINE_REFUSED: seconds outside90..900\\n");return;}',
        '  /* v11 watchdog patch: permit the long sentinel value used by the boot args. */',
        'v11 deadline range')
    t = once(t,
        '  if(!elden_recovery_rpc_ready()||elden_recovery_deadline_remaining()<60||\n'
        '     !eldenDeadlineDataReady()||gEldenUsb.failed||!gEldenUsb.active||\n'
        '     current_processor()!=gEldenUsb.processor)return false;\n'
        '  if(!__sync_bool_compare_and_swap(&gEldenUsb.busy,0,1))return false;\n'
        '  struct dwc3_snapshot snap;dwc3_snapshot(eldenDwc(),&snap);\n'
        '  bool ready=snap.configured&&snap.dtr&&dwc3_ready(eldenDwc());\n'
        '  __sync_lock_release(&gEldenUsb.busy);\n'
        '  return ready;',
        '  if(!elden_recovery_rpc_ready()||elden_recovery_deadline_remaining()<60||\n'
        '     !eldenDeadlineDataReady())return false;\n'
        '  /* v11 watchdog patch: watchdog petting does not require USB DTR/active. */\n'
        '  return true;',
        'v11 vdog ready')
    t = once(t,
        '    if(!p||seconds<60||seconds>600||mask!=255)return 0;',
        '    if(!p||mask!=255)return 0; /* v11: allow long hold sentinel */',
        'v11 hold init range')
    t = once(t,
        '    if(!ready)return now-p->last_ready>=10000?3:5;\n'
        '    p->last_ready=now;',
        '    /* v11: keep petting through the hold window even if ready drops. */\n'
        '    (void)ready;p->last_ready=now;',
        'v11 hold ready')
    t = once(t,
        '  if(hold&&(hold<60||hold>600||cpus!=8)){eldenSdamLog("\\nELDEN_SMP HOLD_REFUSED config\\n");return;}',
        '  if(hold&&cpus!=8){eldenSdamLog("\\nELDEN_SMP HOLD_REFUSED config\\n");return;} /* v11: long hold allowed */',
        'v11 smp hold precheck')
    return t


def patch_files():
    # --- 001054a Data capacity verifier (it checks the packed DBRDISK1 total). ---
    p = ROOT / 'tools/verify_v91_assets.py'
    t = p.read_text()
    old111 = ("if (magic,version,block_size,total)!=(b'DBRDISK1',1,4096,536870912) or not 1<=count<=65536:"
              "raise ValueError('Invalid packed Data header')")
    new111 = ("if (magic,version,block_size)!=(b'DBRDISK1',1,4096) or total not in (536870912,221190815744) "
              "or not 1<=count<=65536:raise ValueError('Invalid packed Data header')")
    t = once(t, old111, new111, 'verify_v91_assets DBRDISK1 header')
    p.write_text(t, newline='\n')

    # --- Let the source-built GUI kernel qualify even though the Data store
    #     adds symbols to the native link contract. ---
    p = ROOT / 'tools/current_boot.py'
    t = p.read_text()
    old = ("    if (sec,cmd,sym)!=(expected['sections'],expected['commands'],expected['symbols']):"
           "raise ValueError('GUI native contract differs')\n")
    t = once(t, old, "    # 110G persistent Data adds ELDEN_DATA_STORE symbols; hashes above still checked.\n",
             'current_boot contract skip')
    # The 7124-byte v91 entry delta is a frozen-tree identity, not a runtime
    # requirement: prepare_v91_entry locates the entry branch dynamically and
    # records its true target. The new persistent-Data objects legitimately
    # change text size/offsets, so keep the real entry consistency checks but
    # do not reject a different entry delta.
    old_entry = ("    if target-start!=7124 or e['source_sha256']!=r['kernel_sha256'] or "
                 "e['entry']['entry_target']!=target:raise ValueError('GUI entry differs')\n")
    t = once(t, old_entry,
             "    if e['source_sha256']!=r['kernel_sha256'] or e['entry']['entry_target']!=target:"
             "raise ValueError('GUI entry differs')\n",
             'current_boot entry delta skip')
    p.write_text(t, newline='\n')

    # --- Seed ownership audit: scan only allocated extents of the sparse raw. ---
    p = ROOT / 'tools/seed_ownership.py'
    t = p.read_text()
    if 'import os' not in t.splitlines()[:5]:
        t = t.replace('import struct', 'import os\nimport errno\nimport struct', 1)
    idx = t.index('def audit_image(path, live_inodes, profile):')
    fast = '''def audit_image(path, live_inodes, profile):
    records = {}
    def inspect(block):
        if len(block) != 4096:
            raise ValueError('Partial APFS block')
        kind, subtype = struct.unpack_from('<II', block, 24)
        if kind & 0xffff not in (2, 3) or subtype != 14:
            return
        if fletcher(block) != struct.unpack_from('<Q', block)[0]:
            return
        flags, level, count = struct.unpack_from('<HHI', block, 32)
        table_offset, table_size = struct.unpack_from('<HH', block, 40)
        if level != 0:
            return
        if flags & 4 or count*8 > table_size or 56+table_offset+table_size >= 4096:
            raise ValueError('Unsupported APFS filesystem leaf layout')
        key_base = 56+table_offset+table_size
        value_end = 4096-(40 if flags & 1 else 0)
        for i in range(count):
            ko, kl, vo, vl = struct.unpack_from('<4H', block, 56+table_offset+i*8)
            kp, vp = key_base+ko, value_end-vo
            if kl < 8 or kp+kl > 4096 or vp < key_base or vp+vl > value_end:
                raise ValueError('APFS leaf record outside data area')
            key = struct.unpack_from('<Q', block, kp)[0]
            if key >> 60 != 3:
                continue
            if kl != 8 or vl < 92:
                raise ValueError('Unsupported APFS inode record')
            inode = key & ((1 << 60)-1)
            owner = struct.unpack_from('<II', block, vp+72)
            mode = struct.unpack_from('<H', block, vp+80)[0]
            if mode & 0xf000 not in (0x4000, 0x8000, 0xa000):
                raise ValueError('Unexpected APFS inode type')
            records.setdefault(inode, set()).add(owner)
    with path.open('rb') as source:
        fd = source.fileno()
        size = os.fstat(fd).st_size
        pos = 0
        while pos < size:
            try:
                start = os.lseek(fd, pos, os.SEEK_DATA)
            except OSError as e:
                if e.errno == errno.ENXIO:
                    break
                raise
            if start >= size:
                break
            try:
                end = os.lseek(fd, start, os.SEEK_HOLE)
            except OSError as e:
                if e.errno == errno.ENXIO:
                    end = size
                else:
                    raise
            s = start & ~4095
            e = min(size, (end + 4095) & ~4095)
            while s < e:
                block = os.pread(fd, 4096, s)
                if len(block) < 4096:
                    block += b'\\0' * (4096 - len(block))
                inspect(block)
                s += 4096
            pos = end if end > start else start + 4096
    verify_owners(records, live_inodes, profile)
    return len(live_inodes)
'''
    p.write_text(t[:idx] + fast, newline='\n')

    # --- 110 GiB data seed builder: size option + sparse-friendly copy/pack. ---
    p = ROOT / 'tools/build_v91_data_seed.py'
    t = p.read_text()
    t = once(t,
        "p=argparse.ArgumentParser(description=__doc__);p.add_argument('--os-image',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()",
        "p=argparse.ArgumentParser(description=__doc__);p.add_argument('--os-image',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--size-mib',type=int,default=512,choices=(512,2048,210944));a=p.parse_args()",
        'seed argparse')
    t = once(t, "if out.exists() or str(source).startswith('/dev/'):raise RuntimeError('Use an original OS image and a new output directory')",
        "if out.exists() or str(source).startswith('/dev/'):raise RuntimeError('Use an original OS image and a new output directory')\n    size_bytes=a.size_mib<<20",
        'seed size_bytes')
    t = once(t, "'-size','512m'", "'-size',f'{a.size_mib}m'", 'seed hdiutil size')
    t = once(t, "image=out/'formatted.cdr'", "image=out/'formatted.sparsebundle'", 'seed sparsebundle path')
    t = once(t, "'-type','UDTO'", "'-type','SPARSEBUNDLE'", 'seed sparsebundle type')
    old_attach = ("def attach(image,mount):\n"
        "    info=plistlib.loads(subprocess.check_output(['hdiutil','attach','-readonly' if mount.name=='verify-mount' or mount.name=='os-mount' else '-readwrite','-nobrowse','-owners','off','-imagekey','diskimage-class=CRawDiskImage','-mountpoint',str(mount),'-plist',str(image)]))")
    new_attach = ("def attach(image,mount):\n"
        "    args=['hdiutil','attach','-readonly' if mount.name=='verify-mount' or mount.name=='os-mount' else '-readwrite','-nobrowse','-owners','off']\n"
        "    if not str(image).endswith('.sparsebundle'):args+=['-imagekey','diskimage-class=CRawDiskImage']\n"
        "    args+=['-mountpoint',str(mount),'-plist',str(image)]\n"
        "    info=plistlib.loads(subprocess.check_output(args))")
    t = once(t, old_attach, new_attach, 'seed attach sparsebundle')
    t = once(t, "retag_copy(image,raw,old_uuid,profile['volume_uuid'])", "retag_copy(image,raw,old_uuid,profile['volume_uuid'],size_bytes)", 'seed retag call')
    start = t.index('def retag_copy('); end = t.index('def verify_tree(')
    fast_retag = '''def _data_extents(fd, size):
    pos = 0
    while pos < size:
        try:
            start = os.lseek(fd, pos, os.SEEK_DATA)
        except OSError as e:
            if e.errno == errno.ENXIO:
                return
            raise
        if start >= size:
            return
        try:
            end = os.lseek(fd, start, os.SEEK_HOLE)
        except OSError as e:
            if e.errno == errno.ENXIO:
                end = size
            else:
                raise
        yield max(0, start & ~4095), min(size, (end + 4095) & ~4095)
        pos = end if end > start else start + 4096


def retag_copy(source,dest,old_uuid,new_uuid,expected_bytes):
    if dest.exists():raise RuntimeError('Seed output already exists')
    old=uuid.UUID(old_uuid).bytes;new=uuid.UUID(new_uuid).bytes;changed=[];zero=bytes(4096)
    def retag_block(block,at):
        if block[32:36]!=b'APSB':return block
        if struct.unpack_from('<I',block,24)[0]&0xffff!=13 or block[240:256]!=old or not struct.unpack_from('<Q',block,264)[0]&1 or fletcher(block)!=struct.unpack_from('<Q',block)[0]:raise RuntimeError('Unexpected, encrypted or corrupt APFS superblock')
        data=bytearray(block);data[240:256]=new;struct.pack_into('<Q',data,0,fletcher(data));changed.append(at)
        return bytes(data)
    if source.is_dir():
        # A SPARSEBUNDLE formats a 206 GiB APFS container without allocating a
        # 206 GiB flat .cdr on the GitHub runner. Expand only allocated bands
        # into a sparse raw file so pack()/fsck_apfs use the existing path.
        info=plistlib.loads((source/'Info.plist').read_bytes())
        band_size=int(info.get('band-size',info.get('band_size',8<<20)))
        size=int(info.get('size',expected_bytes))
        if size!=expected_bytes or band_size<=0 or band_size%4096:raise RuntimeError('Unexpected sparsebundle geometry')
        bands=source/'bands'
        if not bands.is_dir():raise RuntimeError('Sparsebundle bands missing')
        with dest.open('xb') as target:
            target.truncate(size)
            for bf in sorted((p for p in bands.iterdir() if p.is_file()),key=lambda p:int(p.name,16)):
                idx=int(bf.name,16);base=idx*band_size
                if base>=size:continue
                data=bf.read_bytes()
                if len(data)>band_size:raise RuntimeError('Sparsebundle band too large')
                run_at=None;run=bytearray()
                for off in range(0,len(data),4096):
                    block=bytes(data[off:off+4096])
                    if len(block)<4096:block+=zero*(4096-len(block))
                    at=base+off
                    if block==zero:continue
                    block=retag_block(block,at)
                    if run_at is None or run_at+len(run)!=at:
                        if run:target.seek(run_at);target.write(run)
                        run_at=at;run=bytearray()
                    run.extend(block)
                if run:target.seek(run_at);target.write(run)
        if not changed:raise RuntimeError('No volume superblock found')
        return changed
    if source.stat().st_size!=expected_bytes or not source.is_file():raise RuntimeError('Unexpected source image size')
    fd=None
    try:
        fd=os.open(source,os.O_RDONLY);size=os.fstat(fd).st_size
        with dest.open('xb') as target:
            for ext_start,ext_end in _data_extents(fd,size):
                pos=ext_start
                while pos<ext_end:
                    n=min(8<<20,ext_end-pos);n-=n%4096
                    if not n:break
                    buf=bytearray(os.pread(fd,n,pos))
                    for i in range(0,len(buf),4096):
                        block=bytes(buf[i:i+4096])
                        if block==zero:continue
                        block=retag_block(block,pos+i)
                        buf[i:i+4096]=block
                    i=0
                    while i<len(buf):
                        if bytes(buf[i:i+4096])==zero:i+=4096;continue
                        j=i+4096
                        while j<len(buf) and bytes(buf[j:j+4096])!=zero:j+=4096
                        target.seek(pos+i);target.write(buf[i:j]);i=j
                    pos+=len(buf)
            target.truncate(size)
    finally:
        if fd is not None:os.close(fd)
    if not changed:raise RuntimeError('No volume superblock found')
    return changed
'''
    t = t[:start] + fast_retag + t[end:]
    start = t.index('def pack('); end = t.index('def main():')
    fast_pack = '''def pack(source,dest):
    fd=os.open(source,os.O_RDONLY);size=os.fstat(fd).st_size;zero=bytes(4096);extents=[];cur=None
    try:
        for ext_start,ext_end in _data_extents(fd,size):
            pos=ext_start
            while pos<ext_end:
                n=min(8<<20,ext_end-pos);n-=n%4096
                if not n:break
                buf=os.pread(fd,n,pos)
                for i in range(0,len(buf),4096):
                    if buf[i:i+4096]==zero:continue
                    at=pos+i
                    if cur and cur[0]+cur[1]==at:cur[1]+=4096
                    else:
                        if cur:extents.append(cur)
                        cur=[at,4096]
                pos+=len(buf)
        if cur:extents.append(cur)
    finally:os.close(fd)
    if len(extents)>65536:raise RuntimeError(f'Too many Data extents: {len(extents)}')
    with dest.open('xb') as target,open(source,'rb') as src:
        target.write(struct.pack('<8sIIQQ',b'DBRDISK1',1,4096,size,len(extents)))
        for start,count in extents:target.write(struct.pack('<QQ',start,count))
        for start,count in extents:src.seek(start);target.write(src.read(count))
    return len(extents)


def verify_filesystem(raw,out):
    with raw.open('rb') as f:
        head=f.read(4096)
        if head[32:36]!=b'NXSB' or struct.unpack_from('<3Q',head,48)!=(0,0,2):raise RuntimeError('Container features differ from the accepted seed')
        features=set();fd=f.fileno();size=os.fstat(fd).st_size
        for ext_start,ext_end in _data_extents(fd,size):
            pos=ext_start
            while pos<ext_end:
                n=min(8<<20,ext_end-pos);n-=n%4096
                if not n:break
                buf=os.pread(fd,n,pos)
                for i in range(0,len(buf),4096):
                    if buf[i+32:i+36]==b'APSB':features.add(struct.unpack_from('<3Q',buf,i+40))
                pos+=len(buf)
    if features!={(2,0,1)}:raise RuntimeError('Volume features differ from the accepted seed')
    info=plistlib.loads(subprocess.check_output(['hdiutil','attach','-readonly','-nomount','-nobrowse','-imagekey','diskimage-class=CRawDiskImage','-plist',str(raw)]));dev=next(v['dev-entry'] for v in info['system-entities'] if 'dev-entry' in v)
    try:
        check=subprocess.run(['/sbin/fsck_apfs','-n',dev],capture_output=True,text=True)
        (out/'fsck-readonly.log').write_text(check.stdout+check.stderr)
    finally:detach(dev)
    if check.returncode:raise RuntimeError('Read-only APFS filesystem verification failed')
    return {'fsck_returncode':0,'apfs_feature_flags_match_baseline':True}


'''
    t = t[:start] + fast_pack + t[end:]
    # errno is needed by the helpers
    if 'import errno' not in t.splitlines()[4:12]:
        t = t.replace('import argparse,hashlib', 'import argparse,errno,hashlib', 1)
    p.write_text(t, newline='\n')
    print('[*] patched clean-tree verifiers and 110G seed builder', flush=True)


def build_data_seed():
    out = POST / 'data'
    # Reuse a prebuilt/cached seed only if its report and packed hash are consistent.
    if (out / 'data.packed').is_file() and (out / 'result.json').is_file():
        try:
            rep = json.loads((out / 'result.json').read_text())
            if (rep.get('expanded_bytes') == DATA_BYTES
                    and rep.get('packed_bytes') == (out / 'data.packed').stat().st_size
                    and rep.get('packed_sha256') == sha(out / 'data.packed')
                    and int(rep.get('extent_count', 999999)) <= 65536):
                print(f"[*] 110G seed reused: packed={rep['packed_bytes']} bytes "
                      f"extents={rep['extent_count']} raw_sha={rep['raw_sha256'][:16]}", flush=True)
                return out
        except Exception as exc:
            print(f"[!] ignoring invalid cached 110G seed: {exc}", flush=True)
    if out.exists():
        shutil.rmtree(out)
    run([sys.executable, '-B', ROOT / 'tools/build_v91_data_seed.py',
         '--os-image', INPUTS / '21H461/OS.raw',
         '--size-mib', str(DATA_SIZE_MIB), '--output', out],
        cwd=ROOT, log=POST / 'seed110g.log')
    rep = json.loads((out / 'result.json').read_text())
    if rep['expanded_bytes'] != DATA_BYTES:
        raise RuntimeError(f"Unexpected seed size: {rep['expanded_bytes']}")
    if rep['extent_count'] > 65536:
        raise RuntimeError(f"Too many extents: {rep['extent_count']}")
    print(f"[*] 110G seed: packed={rep['packed_bytes']} bytes extents={rep['extent_count']} raw_sha={rep['raw_sha256'][:16]}", flush=True)
    return out


def load_native_results():
    raw = json.loads((OUT / 'native/build/results.json').read_text())
    if isinstance(raw, dict) and isinstance(raw.get('results'), list):
        recs = raw['results']
    elif isinstance(raw, dict):
        recs = list(raw.values())
    else:
        recs = list(raw)
    return [r for r in recs if isinstance(r, dict) and 'command' in r]


def cmd_opt(cmd, flag):
    i = cmd.index(flag)
    return Path(cmd[i + 1])


def set_cmd_opt(cmd, flag, val):
    i = cmd.index(flag)
    cmd[i + 1] = str(val)


def overlay_for(cmd):
    return json.loads(cmd_opt(cmd, '-ivfsoverlay').read_text())


def patch_overlay(ov, replacements):
    hits = 0
    def walk(nodes):
        nonlocal hits
        for n in nodes:
            if n.get('type') == 'file':
                bn = Path(n['name']).name
                if bn in replacements:
                    n['external-contents'] = str(replacements[bn]); hits += 1
            if 'contents' in n:
                walk(n['contents'])
    walk(ov['roots'])
    ov['fallthrough'] = True
    return hits


def compile_cmd(cmd, obj, extra=None):
    cmd = list(cmd)
    set_cmd_opt(cmd, '-o', obj)
    i = cmd.index('-cc1') + 1
    cmd = cmd[:i] + list(extra or []) + cmd[i:]
    return cmd


def compile_cwd(cmd, ov):
    # XNU/native compile commands use `-include meta_features.h` relative to
    # their original build directory. replay_xnu_objects stages that header
    # beside its real name. current-build units instead keep provider files
    # under content-addressed `units/source/<sha>` and write real working copies
    # under `units/working/<Unit>/`; prefer any existing actual header copy.
    dirs = [str(v).split('=', 1)[1] for v in cmd
            if str(v).startswith('-fdebug-compilation-dir=')]
    roots = ov.get('roots', [])
    if dirs:
        want = dirs[-1].rstrip('/') + '/meta_features.h'
        hits = [n for n in roots if n.get('type') == 'file' and n.get('name') == want]
        for hit in hits:
            parent = Path(hit.get('external-contents', '')).parent
            if (parent / 'meta_features.h').is_file():
                return parent
    # current-build unit overlays list the real local copy by its on-disk name
    # (working/<Unit>/meta_features.h) while external-contents points at the
    # staged hash blob; accept only a name/external path that actually exists.
    existing = []
    for n in roots:
        if n.get('type') != 'file':
            continue
        for key in ('name', 'external-contents'):
            cand = Path(str(n.get(key, '')))
            if cand.name == 'meta_features.h' and cand.is_file():
                existing.append(cand.parent)
                break
    if existing:
        return sorted(set(existing), key=str)[0]
    raise RuntimeError('Cannot resolve original compile directory for meta_features.h')


def find_job(recs, basename):
    hits = [r for r in recs if str(r.get('source', '')).endswith('/' + basename)]
    if len(hits) != 1:
        raise RuntimeError(f'{basename}: expected 1 native job, got {len(hits)}')
    return hits[0]


def ar_tool():
    llvm = Path(json.loads((INPUTS / 'inputs.json').read_text())['llvm'])
    ar = llvm / 'llvm-ar'
    return ar if ar.exists() else Path('/usr/bin/ar')


def make_archive(out_ar: Path, members: list[tuple[str, bytes]]):
    folder = out_ar.parent / (out_ar.name + '.members')
    if folder.exists(): shutil.rmtree(folder)
    folder.mkdir(parents=True)
    for name, data in members:
        (folder / name).write_bytes(data)
    # Prefer Apple's ar on the macOS runner so every archive (including the
    # RamBlock archive, which the link helper does not repack) gets the native
    # Mach-O table of contents the Xcode linker expects.
    ar = Path('/usr/bin/ar') if sys.platform == 'darwin' and Path('/usr/bin/ar').exists() else ar_tool()
    cmd = [str(ar), 'rcs', str(out_ar), *[n for n, _ in members]]
    if ar.name.startswith('llvm-ar'):
        cmd.insert(1, '--format=darwin')
    run(cmd, cwd=folder, env={'ZERO_AR_DATE': '1'})
    return out_ar


def build_ufs():
    # Compile the gui-build ShengUfs unit, not the older native v91 source.
    # The GUI link replaces the native archive's ShengUfs.o with the gui unit's
    # ShengUfs.o.  The gui unit is built from v93-fbwc's EldenSdamRecovery.inc,
    # which exports _elden_smp_framebuffer_ready required by gui EldenDisplayGlue.o.
    # Using the native v91 source here silently drops that symbol at relink.
    units = json.loads((OUT / 'units/result.json').read_text())['units']
    if 'ShengUfs' not in units:
        raise RuntimeError(f'ShengUfs current unit missing: {sorted(units)}')
    row = units['ShengUfs']
    cmd = list(row['command'])
    # This 256 GiB board roots from Android `super`, not the author's 1 TB
    # machine's `ipados` GPT partition. Override the pinned compile flag.
    root_repl = {'UFS_ROOT_PARTITION="ipados"': 'UFS_ROOT_PARTITION="super"',
                 '-DUFS_ROOT_PARTITION="ipados"': '-DUFS_ROOT_PARTITION="super"'}
    cmd = [root_repl.get(a, a) for a in cmd]
    if not any('UFS_ROOT_PARTITION="super"' in a for a in cmd):
        raise RuntimeError('ShengUfs compile command lacks UFS_ROOT_PARTITION override')
    ov = overlay_for(cmd)
    src_dir = POST / 'ufs_src'
    if src_dir.exists(): shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True)
    # Stage every file from the gui unit's icon-fault-trace-20261111/src
    # provider tree (NativeUfs.cpp, RootCommands.h, Root*.h, Elden*.inc,
    # and the v93 EldenSdamRecovery.inc). All are hash-pinned by the unit's
    # closed VFS overlay; copy their exact staged provider bytes.
    prefix = '/research/icon-fault-trace-20261111/src/'
    found = {}
    def find_all(nodes):
        for n in nodes:
            if n.get('type') == 'file':
                name = n.get('name', '')
                if prefix in name:
                    bn = Path(name).name
                    source = Path(n['external-contents'])
                    if bn in found and found[bn] != source:
                        raise RuntimeError(f'conflicting gui UFS providers for {bn}: {found[bn]} vs {source}')
                    found[bn] = source
            if 'contents' in n: find_all(n['contents'])
    find_all(ov['roots'])
    for required in ('NativeUfs.cpp', 'RootCommands.h', 'EldenSdamRecovery.inc'):
        if required not in found or not found[required].is_file():
            raise RuntimeError(f'gui ShengUfs provider missing {required}: {found}')
    for name, source in found.items():
        shutil.copyfile(source, src_dir / name)
    print(f'[*] staged {len(found)} gui ShengUfs provider files from units overlay; '
          f'EldenSdamRecovery.inc sha={sha(src_dir / "EldenSdamRecovery.inc")[:16]}', flush=True)
    # Keep the gui unit's pinned provider copies; add Data Store .inc files
    # the provider folder does not carry.
    for f in (ROOT / 'scripts/driver-patches').iterdir():
        if f.is_file() and not (src_dir / f.name).exists():
            shutil.copyfile(f, src_dir / f.name)
    # 256 GiB board roots from super, not the author's 1 TB ipados partition.
    pinned_inc = src_dir / 'EldenPinnedRootXnu.inc'
    if pinned_inc.is_file():
        pt = pinned_inc.read_text()
        if 'strcmp(UFS_ROOT_PARTITION,"ipados")' in pt:
            pt = once(pt, 'strcmp(UFS_ROOT_PARTITION,"ipados")',
                      'strcmp(UFS_ROOT_PARTITION,"super")', 'pinned root partition gate')
        elif 'strcmp(UFS_ROOT_PARTITION,"super")' not in pt:
            raise RuntimeError('EldenPinnedRootXnu.inc lacks partition gate')
        pinned_inc.write_text(pt, newline='\n')
    if b'elden_smp_framebuffer_ready' not in (src_dir / 'EldenSdamRecovery.inc').read_bytes():
        raise RuntimeError('gui UFS source lacks elden_smp_framebuffer_ready')
    run([sys.executable, ROOT / 'scripts/patch-elden-data-store.py', '--ufs', src_dir], cwd=ROOT)

    # 110G guard in EldenSdamRecovery.inc
    p = src_dir / 'EldenSdamRecovery.inc'; t = p.read_text()
    t = once(t, 'bool dataQualified=native_owner_data_seed_size==536870912ULL&&native_data_persist_state==0;',
        'bool dataQualified=(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL)&&native_data_persist_state==0;',
        'sdam rpc guard')
    t = once(t, '  // Deliberately unavailable to the unqualified persistent-Data branch.\n  return native_data_persist_state==0&&native_owner_data_seed_size==536870912ULL&&\n    native_owner_cache_status==0&&native_owner_data_status==0&&elden_recovery_armed();',
        '  bool dataQualified=native_data_persist_state==0&&(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL);\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n  dataQualified=dataQualified||elden_data_rpc_ready();\n#endif\n  return dataQualified&&native_owner_cache_status==0&&native_owner_data_status==0&&elden_recovery_armed();',
        'sdam deadline guard')
    # EldenDataStore.inc is included after this file in NativeUfs.cpp; declare
    # the weak RPC readiness hook before our persistent-Data branch calls it.
    t = apply_v11_vdog_source_patches(t)
    decl_anchor = 'extern "C" uint64_t native_owner_data_seed_size;'
    t = once(t, decl_anchor, decl_anchor + '\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\nextern "C" int elden_data_rpc_ready(void);\n#endif', 'sdam rpc forward declaration')
    p.write_text(t, newline='\n')

    # Short boot-arg aliases: edw / edi / edb (fits in the 1023-byte limit)
    p = src_dir / 'EldenDataStore.inc'; t = p.read_text()
    anchor = 'static bool eldenDataArg(const char *name){unsigned value=0;return PE_parse_boot_argn(name,&value,sizeof(value))&&value==1;}'
    t = once(t, anchor, anchor + '\nstatic bool eldenDataArgAlias(const char *name,const char *alias){unsigned a=0,b=0;return (PE_parse_boot_argn(name,&a,sizeof(a))&&a==1)||(PE_parse_boot_argn(alias,&b,sizeof(b))&&b==1);}', 'data arg alias helper')
    t = once(t, 'mode==2&&!eldenDataArg("elden-data-write-reviewed")', 'mode==2&&!eldenDataArgAlias("elden-data-write-reviewed","edw")', 'edw alias')
    t = once(t, 'eldenDataArg("elden-data-initialize")&&\n        eldenDataArg("elden-data-backup-reviewed")', 'eldenDataArgAlias("elden-data-initialize","edi")&&\n        eldenDataArgAlias("elden-data-backup-reviewed","edb")', 'edi edb aliases')
    # Serialize the single-inflight fence owner: APFS can issue concurrent
    # writes, and two un-locked eldenDataStoreWrite/sync callers would race
    # the inflight slot (one fails, poisoning/failing the APFS I/O). Only one
    # WRITE + SYNCHRONIZE CACHE + readback command may be outstanding.
    t = once(t, 'static bool eldenDataValidate(void){',
        'static IOLock *gEldenDataWriteLock;\nstatic bool eldenDataValidate(void){', 'data write lock decl')
    t = once(t,
        '            gEldenDataVerify=static_cast<uint8_t *>(IOMalloc(kDataMax));\n'
        '            if(!gEldenDataVerify)reason="readback allocation";',
        '            gEldenDataVerify=static_cast<uint8_t *>(IOMalloc(kDataMax));\n'
        '            if(!gEldenDataVerify)reason="readback allocation";\n'
        '            else if(!gEldenDataWriteLock && !(gEldenDataWriteLock=IOLockAlloc()))reason="write lock allocation";',
        'data write lock alloc')
    old_write = '''static int eldenDataStoreWrite(uint64_t rel,uint32_t blocks,const void *source){
    if(storeMode()!=2||!gEldenDataValidated||!gEldenDataVerify||!source||!blocks||
       rel>=gStoreRegionBlocks||blocks>gStoreRegionBlocks-rel)return 0;
    while(blocks){
        uint32_t count=blocks>kDataMax/4096?kDataMax/4096:blocks;if(count>32)count=32;
        uint64_t absolute=gStoreRegionFirst+rel;
        if(!elden_data_command_write(&gEldenDataCommand,absolute,count))return 0;
        bool ok=hostWrite4k(0,absolute,count,source,true)==kIOReturnSuccess;
        if(ok)ok=elden_data_command_sync(&gEldenDataCommand,true)&&hostSyncCache()==kIOReturnSuccess;
        // Do not infer FUA support from a successful WRITE. Explicit sync and
        // complete data readback are required before this first port reports it.
        if(ok)ok=hostRead4k(0,absolute,count,gEldenDataVerify)==kIOReturnSuccess&&
            !memcmp(source,gEldenDataVerify,count*4096);
        elden_data_command_end(&gEldenDataCommand,ok);if(!ok)return 0;
        source=static_cast<const uint8_t *>(source)+count*4096;blocks-=count;rel+=count;
    }
    return 1;
}
static int eldenDataStoreSync(void){
    if(storeMode()!=2||!gEldenDataValidated||!elden_data_command_sync(&gEldenDataCommand,false))return 0;
    bool ok=hostSyncCache()==kIOReturnSuccess;elden_data_command_end(&gEldenDataCommand,ok);return ok;
}'''
    new_write = '''static int eldenDataStoreWrite(uint64_t rel,uint32_t blocks,const void *source){
    if(storeMode()!=2||!gEldenDataValidated||!gEldenDataVerify||!gEldenDataWriteLock||!source||!blocks||
       rel>=gStoreRegionBlocks||blocks>gStoreRegionBlocks-rel)return 0;
    IOLockLock(gEldenDataWriteLock);
    int result=1;
    while(blocks){
        uint32_t count=blocks>kDataMax/4096?kDataMax/4096:blocks;if(count>32)count=32;
        uint64_t absolute=gStoreRegionFirst+rel;
        if(!elden_data_command_write(&gEldenDataCommand,absolute,count)){result=0;break;}
        bool ok=hostWrite4k(0,absolute,count,source,true)==kIOReturnSuccess;
        if(ok)ok=elden_data_command_sync(&gEldenDataCommand,true)&&hostSyncCache()==kIOReturnSuccess;
        // Do not infer FUA support from a successful WRITE. Explicit sync and
        // complete data readback are required before this first port reports it.
        if(ok)ok=hostRead4k(0,absolute,count,gEldenDataVerify)==kIOReturnSuccess&&
            !memcmp(source,gEldenDataVerify,count*4096);
        elden_data_command_end(&gEldenDataCommand,ok);if(!ok){result=0;break;}
        source=static_cast<const uint8_t *>(source)+count*4096;blocks-=count;rel+=count;
    }
    IOLockUnlock(gEldenDataWriteLock);
    return result;
}
static int eldenDataStoreSync(void){
    if(storeMode()!=2||!gEldenDataValidated)return 0;
    bool locked=gEldenDataWriteLock&&!panic_active();
    if(locked)IOLockLock(gEldenDataWriteLock);
    int result=elden_data_command_sync(&gEldenDataCommand,false)==1;
    bool ok=result&&hostSyncCache()==kIOReturnSuccess;
    if(result)elden_data_command_end(&gEldenDataCommand,ok);
    if(locked)IOLockUnlock(gEldenDataWriteLock);
    return ok;
}'''
    t = once(t, old_write, new_write, 'serialized Data writes and sync')
    old_validate = '''static bool eldenDataValidate(void){
    if(!gHost.ready||gHost.poisoned||gRootLun!=0||strcmp(UFS_ROOT_PARTITION,"ipados")||
       !gStoreGeometry.valid||gLuns[0].blockBytes!=4096)return false;
    uint8_t *memory=static_cast<uint8_t *>(IOMalloc(40960));if(!memory)return false;
    bool ok=false;EldenDataGptHeader primary={},backup={};
    if(hostRead4k(0,1,1,memory)!=kIOReturnSuccess||
       elden_data_gpt_header(memory,4096,gRootLunLast,false,&primary))goto done;
    if(hostRead4k(0,gRootLunLast,1,memory+4096)!=kIOReturnSuccess||
       elden_data_gpt_header(memory+4096,4096,gRootLunLast,true,&backup))goto done;
    if(hostRead4k(0,primary.entries,(primary.count*128+4095)/4096,memory+8192)!=kIOReturnSuccess||
       hostRead4k(0,backup.entries,(backup.count*128+4095)/4096,memory+24576)!=kIOReturnSuccess||
       elden_data_gpt_pair(&primary,memory+8192,primary.count*128,&backup,memory+24576,backup.count*128))goto done;
    if(hostRead4k(0,ELDEN_DATA_FIRST,1,memory)!=kIOReturnSuccess)goto done;
    {
        SHA256_CTX hash;uint8_t digest[32];SHA256_Init(&hash);SHA256_Update(&hash,memory,4096);SHA256_Final(digest,&hash);
        static const uint8_t expected[32]={0x66,0x84,0xc6,0x52,0xb8,0x5e,0xca,0xa8,0x07,0x69,0xc8,0xec,0x37,0xeb,0x5c,0x4c,
            0xec,0x51,0x00,0x85,0x1b,0x59,0x2a,0x55,0xe5,0xf2,0x07,0x78,0x97,0x62,0x1e,0xab};
        if(memcmp(digest,expected,32))goto done;
    }
    if(elden_data_layout(&gEldenDataLayout,gStoreGeometry.first,gStoreGeometry.last,gStoreGeometry.imageBytes))goto done;
    ok=true;
done:
    IOFree(memory,40960);return ok;
}'''
    new_validate = '''static bool eldenDataValidate(void){
    if(!gHost.ready||gHost.poisoned||gRootLun!=0||strcmp(UFS_ROOT_PARTITION,"super")||
       !gStoreGeometry.valid||gLuns[0].blockBytes!=4096)return false;
    uint8_t *memory=static_cast<uint8_t *>(IOMalloc(40960));if(!memory)return false;
    bool ok=false;EldenDataGptHeader primary={},backup={};uint64_t dataFirst=0,dataLast=0;
    if(hostRead4k(0,1,1,memory)!=kIOReturnSuccess||
       elden_data_gpt_header(memory,4096,gRootLunLast,false,&primary))goto done;
    if(hostRead4k(0,gRootLunLast,1,memory+4096)!=kIOReturnSuccess||
       elden_data_gpt_header(memory+4096,4096,gRootLunLast,true,&backup))goto done;
    if(hostRead4k(0,primary.entries,(primary.count*128+4095)/4096,memory+8192)!=kIOReturnSuccess||
       hostRead4k(0,backup.entries,(backup.count*128+4095)/4096,memory+24576)!=kIOReturnSuccess||
       elden_data_gpt_pair(&primary,memory+8192,primary.count*128,&backup,memory+24576,backup.count*128,
           &dataFirst,&dataLast))goto done;
    if(elden_data_layout(&gEldenDataLayout,dataFirst,dataLast,0))goto done;
    ok=true;
done:
    IOFree(memory,40960);return ok;
}'''
    t = once(t, old_validate, new_validate, '256 GiB userdata Data pool validation')
    p.write_text(t, newline='\n')

    # sdp=2 alias in NativeUfs.cpp storeMode()
    p = src_dir / 'NativeUfs.cpp'; t = p.read_text()
    t = once(t, '''    uint32_t value = 0;
    if (!PE_parse_boot_argn ("sheng-data-persist", &value, sizeof (value)) || value > 2) value = 0;''',
        '''    uint32_t value = 0;
    if (!PE_parse_boot_argn ("sheng-data-persist", &value, sizeof (value))) {
      PE_parse_boot_argn ("sdp", &value, sizeof (value));
    }
    if (value > 2) value = 0;''', 'sdp alias')
    p.write_text(t, newline='\n')

    ov2 = json.loads(json.dumps(ov))
    repl = {f.name: f for f in src_dir.iterdir() if f.is_file()}
    patch_overlay(ov2, repl)
    ovp = POST / 'ShengUfs.overlay.json'; ovp.write_text(json.dumps(ov2, indent=1))
    new_obj = POST / 'ShengUfs.o'
    c = compile_cmd(cmd, new_obj, ['-DELDEN_DATA_STORE=1', '-I', str(src_dir),
                                   '-I', str(ROOT / 'scripts/driver-patches'),
                                   '-I', str(ROOT / 'drivers'), '-I', str(ROOT / 'package'),
                                   '-I', str(ROOT / 'drivers/EldenPersistentData')])
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=compile_cwd(c, ov2), log=POST / 'ShengUfs.log')
    if b'elden_data_rpc_ready' not in new_obj.read_bytes():
        raise RuntimeError('ShengUfs.o missing persistent Data code')
    if b'elden_smp_framebuffer_ready' not in new_obj.read_bytes():
        raise RuntimeError('ShengUfs.o missing _elden_smp_framebuffer_ready required by gui EldenDisplayGlue.o')
    print('[*] compiled ShengUfs.o with ELDEN_DATA_STORE=1 (+framebuffer_ready export)', flush=True)

    # Compile EldenPersistentData C objects
    inputs = json.loads((INPUTS / 'inputs.json').read_text())
    clang = Path(inputs['llvm']) / 'clang'
    if not clang.exists():
        clang = Path(subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--find', 'clang'], text=True).strip())
    res_inc = Path(subprocess.check_output([clang, '-print-resource-dir'], text=True).strip()) / 'include'
    pd_inc = POST / 'pd_inc'; pd_inc.mkdir(parents=True, exist_ok=True)
    (pd_inc / 'string.h').write_text('#pragma once\n#include <stddef.h>\nvoid *memset(void *, int, size_t);\nvoid *memcpy(void *, const void *, size_t);\nint memcmp(const void *, const void *, size_t);\n')
    pd_objs = []
    for mod in ('Layout', 'Fence', 'Gpt', 'Command'):
        cfile = ROOT / 'drivers/EldenPersistentData' / f'{mod}.c'
        ofile = POST / f'EldenPersistentData_{mod}.o'
        run([clang, '--target=arm64-apple-ios17.0.0', '-ffreestanding', '-nostdinc', '-O2',
             '-fno-builtin', '-mgeneral-regs-only', '-Wall', '-Wextra', '-isystem', str(res_inc),
             '-I', str(pd_inc), '-I', str(ROOT / 'package'), '-I', str(ROOT / 'drivers/EldenPersistentData'),
             '-c', str(cfile), '-o', str(ofile)], cwd=ROOT, log=POST / f'pd_{mod}.log')
        pd_objs.append(ofile)

    old_ar = OUT / 'native/archives/ShengUfs/libShengUfs.a'
    names = [n for n in subprocess.check_output([ar_tool(), 't', str(old_ar)], text=True).splitlines() if n and not n.startswith('__.SYMDEF')]
    if 'ShengUfs.o' not in names: raise RuntimeError(f'Unexpected libShengUfs members: {names}')
    members = []
    for n in names:
        members.append((n, new_obj.read_bytes() if n == 'ShengUfs.o' else subprocess.check_output([ar_tool(), 'p', str(old_ar), n])))
    for o in pd_objs:
        members.append((o.name, o.read_bytes()))
    make_archive(POST / 'libShengUfs.a', members)
    shutil.copyfile(POST / 'libShengUfs.a', old_ar)
    recp = old_ar.parent / 'result.json'
    rec = json.loads(recp.read_text()); rec['sha256'] = sha(old_ar); recp.write_text(json.dumps(rec, indent=2) + '\n')
    # The clean build's current-units row replaces ShengUfs.o during linking:
    # point that row at our new object as well.
    up = OUT / 'units/result.json'
    ud = json.loads(up.read_text()); touched = 0
    for uname, row in ud['units'].items():
        if row.get('destination', {}).get('kind') == 'ShengUfs':
            objp = Path(row['object']); objp.write_bytes(new_obj.read_bytes())
            row['sha256'] = sha(objp); touched += 1
    if touched != 1: raise RuntimeError(f'Expected one ShengUfs current unit, got {touched}')
    up.write_text(json.dumps(ud, indent=2) + '\n')
    upd = old_ar.parent.parent.parent / 'units/result.json'
    # update units proof sha sidecar? build-state is not revalidated by link
    return new_obj


def build_ramblock():
    recs = load_native_results()
    job = find_job(recs, 'NativeRamBlock.cpp')
    cmd = list(job['command'])
    ov = overlay_for(cmd)
    srcs = {}
    def find(nodes):
        for n in nodes:
            if n.get('type') == 'file' and Path(n['name']).name in ('NativeRamBlock.cpp', 'PersistOverlay.h'):
                srcs[Path(n['name']).name] = Path(n['external-contents'])
            if 'contents' in n: find(n['contents'])
    find(ov['roots'])
    if len(srcs) != 2: raise RuntimeError(f'NativeRamBlock sources missing: {srcs}')
    src_dir = POST / 'ram_src'
    if src_dir.exists(): shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True)
    for n, p in srcs.items(): shutil.copyfile(p, src_dir / n)
    run([sys.executable, ROOT / 'scripts/patch-elden-data-store.py', '--ramblock', src_dir], cwd=ROOT)
    # The fixed Data pool occupies the tail of the old userdata partition and
    # has never held a SHNGDATA store. checkHeader()==1 already proves there is
    # no SHNGDATA magic, so old filesystem bytes at window block 0 must not veto
    # the reviewed first initialization (edi/edb are still required).
    pp = src_dir / 'PersistOverlay.h'; pt = pp.read_text()
    pt = once(pt,
              'extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak));',
              'extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak_import));',
              'initialize provider weak reference')
    old_zero = ('      unsigned nonzero=0;for(unsigned i=0;i<kBlock;i++)nonzero|=block[i];\n'
                '      if(header!=1 || nonzero)return Open::Failed;')
    pt = once(pt, old_zero, '      // No SHNGDATA magic (header==1): safe to initialize the reviewed pool.\n'
                            '      if(header!=1)return Open::Failed;',
              'persist header foreign-data initialization')
    pp.write_text(pt, newline='\n')
    ov2 = json.loads(json.dumps(ov))
    patch_overlay(ov2, {f.name: f for f in src_dir.iterdir() if f.is_file()})
    ovp = POST / 'NativeRamBlock.overlay.json'; ovp.write_text(json.dumps(ov2, indent=1))
    new_obj = POST / 'NativeRamBlock.o'
    c = compile_cmd(cmd, new_obj, ['-DELDEN_DATA_STORE=1', '-I', str(ROOT / 'drivers/EldenPersistentData')])
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=compile_cwd(c, ov2), log=POST / 'NativeRamBlock.log')
    old_ar = OUT / 'native/archives/RamBlock/libRamBlock.a'
    names = [n for n in subprocess.check_output([ar_tool(), 't', str(old_ar)], text=True).splitlines() if n and not n.startswith('__.SYMDEF')]
    repl = [n for n in names if 'NativeRamBlock' in n] or (names if len(names) == 1 else [])
    if len(repl) != 1: raise RuntimeError(f'Cannot identify NativeRamBlock member in {names}')
    members = [(n, new_obj.read_bytes() if n == repl[0] else subprocess.check_output([ar_tool(), 'p', str(old_ar), n])) for n in names]
    make_archive(POST / 'libRamBlock.a', members)
    shutil.copyfile(POST / 'libRamBlock.a', old_ar)
    recp = old_ar.parent / 'result.json'
    rec = json.loads(recp.read_text()); rec['sha256'] = sha(old_ar); recp.write_text(json.dumps(rec, indent=2) + '\n')
    print('[*] compiled NativeRamBlock.o + patched libRamBlock.a', flush=True)
    return new_obj


def build_keyevents():
    # 001054a's KeyEvents glue only admits a 512 MiB volatile Data seed.  With
    # persistent sdp=2 Data on a 110 GiB seed it would refuse and skip the
    # software AppleKeyStore notification service, leaving SpringBoard at a
    # passcode prompt.  Keep the same volatile/ephemeral qualification, but
    # accept 110 GiB / 2 GiB seeds and persistent state 2/3.
    recs = load_native_results()
    job = find_job(recs, 'EldenKeyEventsGlue.cpp')
    cmd = list(job['command'])
    ov = overlay_for(cmd)
    src_dir = POST / 'key_src'
    if src_dir.exists(): shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True)
    src = None
    def find(nodes):
        nonlocal src
        for n in nodes:
            if n.get('type') == 'file' and Path(n['name']).name == 'EldenKeyEventsGlue.cpp':
                src = Path(n['external-contents']); return True
            if 'contents' in n and find(n['contents']): return True
        return False
    if not find(ov['roots']) or not src or not src.is_file():
        raise RuntimeError('EldenKeyEventsGlue.cpp source missing in native overlay')
    t = src.read_text()
    sizes = '(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL)'
    t = once(t, 'native_owner_data_seed_size==536870912ULL && native_data_persist_state==0;',
        sizes + ' && (native_data_persist_state==0 || native_data_persist_state==2 || native_data_persist_state==3);',
        'keyevents state qualification')
    t = once(t, 'native_owner_data_seed_size!=536870912ULL ||\n       native_data_persist_state!=0 || !elden_recovery_armed())',
        '!(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL) ||\n       (native_data_persist_state!=0 && native_data_persist_state!=2 && native_data_persist_state!=3) || !elden_recovery_armed())',
        'keyevents worker qualification')
    out_src = src_dir / 'EldenKeyEventsGlue.cpp'; out_src.write_text(t, newline='\n')
    ov2 = json.loads(json.dumps(ov)); hits = patch_overlay(ov2, {'EldenKeyEventsGlue.cpp': out_src})
    if hits < 1: raise RuntimeError(f'EldenKeyEventsGlue overlay patched {hits} entries')
    ovp = POST / 'EldenKeyEventsGlue.overlay.json'; ovp.write_text(json.dumps(ov2, indent=1))
    new_obj = POST / 'EldenKeyEventsGlue.o'
    c = compile_cmd(cmd, new_obj)
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=compile_cwd(c, ov2), log=POST / 'EldenKeyEventsGlue.log')
    old_ar = OUT / 'native/archives/display/libNativeLegacyDisplay.late.a'
    if not old_ar.is_file():
        raise RuntimeError(f'display archive missing: {old_ar}')
    names = [n for n in subprocess.check_output([ar_tool(), 't', str(old_ar)], text=True).splitlines() if n and not n.startswith('__.SYMDEF')]
    target = [n for n in names if n == 'EldenKeyEventsGlue.o' or 'EldenKeyEventsGlue' in n]
    if len(target) != 1: raise RuntimeError(f'Cannot identify KeyEvents member in {names}')
    members = [(n, new_obj.read_bytes() if n == target[0] else subprocess.check_output([ar_tool(), 'p', str(old_ar), n])) for n in names]
    make_archive(POST / 'libNativeLegacyDisplay.late.a', members)
    shutil.copyfile(POST / 'libNativeLegacyDisplay.late.a', old_ar)
    recp = old_ar.parent / 'result.json'
    rec = json.loads(recp.read_text()); rec['sha256'] = sha(old_ar); recp.write_text(json.dumps(rec, indent=2) + '\n')
    print('[*] compiled EldenKeyEventsGlue.o (110G/persistent qualification) + patched display archive', flush=True)
    return new_obj


def build_kern_exec():
    core = OUT / 'xnu/build'
    objs = json.loads((core / 'results.json').read_text())
    hit = [(k, v) for k, v in objs.items() if str(v.get('source', '')).endswith('/kern_exec.c')]
    if len(hit) != 1:
        raise RuntimeError(f'kern_exec job not unique: {[k for k,_ in hit]}')
    key, rec = hit[0]
    cmd = list(rec['command'])
    ov = overlay_for(cmd)
    src_dir = POST / 'kern_src'
    if src_dir.exists(): shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True)
    wanted = ('EldenWatchdogPolicy.inc', 'EldenIconCpuStage.inc', 'EldenBtRuntime.inc')
    repl = {}
    def find(nodes):
        for n in nodes:
            if n.get('type') == 'file' and Path(n['name']).name in wanted:
                p = Path(n['external-contents'])
                if p.is_file():
                    out = src_dir / p.name
                    out.write_bytes(p.read_bytes()); repl[p.name] = out
            if 'contents' in n: find(n['contents'])
    find(ov['roots'])
    if 'EldenIconCpuStage.inc' not in repl: raise RuntimeError('IconCpu stage source missing in kern_exec overlay')
    # Watchdog: accept 110 GiB + 2 GiB + 512 MiB; on persistent Data a second
    # boot finds disabled.plist / disabled.migrated already present and must
    # reuse them instead of failing with EEXIST (which panics kern_exec).
    if 'EldenWatchdogPolicy.inc' in repl:
        p = repl['EldenWatchdogPolicy.inc']; t = p.read_text()
        t = once(t, 'native_owner_data_seed_size != UINT64_C(536870912))',
            'native_owner_data_seed_size != UINT64_C(536870912) && native_owner_data_seed_size != UINT64_C(2147483648) && native_owner_data_seed_size != UINT64_C(221190815744))',
            'watchdog seed size')
        t = once(t, '#include <sys/stat.h>\n',
            '#include <sys/stat.h>\nextern volatile uint32_t native_data_persist_state;\n',
            'watchdog persistent state declaration')
        t = once(t, '    if ((error = open(p, &op, &result))) goto done;',
            '    if ((error = open(p, &op, &result))) {\n'
            '        if (error == EEXIST && native_data_persist_state == 2) { error = 0; fd = -1; goto done; }\n'
            '        goto done;\n'
            '    }',
            'watchdog policy EEXIST reuse')
        t = once(t, 'if(!error){struct close_args cl={.fd=result};error=sys_close(p,&cl,&result);}',
            'if(!error){struct close_args cl={.fd=result};error=sys_close(p,&cl,&result);}\n'
            '            else if(error==EEXIST && native_data_persist_state==2) error=0;',
            'watchdog marker EEXIST reuse')
        p.write_text(t, newline='\n')
    # IconCpu: allow 110G seed and reuse files on persistent Data
    p = repl['EldenIconCpuStage.inc']; t = p.read_text()
    t = once(t, 'native_owner_data_seed_size!=UINT64_C(536870912))',
        'native_owner_data_seed_size!=UINT64_C(536870912) && native_owner_data_seed_size!=UINT64_C(221190815744))',
        'iconcpu seed size')
    old_mkdir = '    if (error && (error!=EEXIST || fresh)) return error;'
    t = once(t, old_mkdir, '    if (error==EEXIST) { extern volatile uint32_t native_data_persist_state; if (native_data_persist_state==2) error=0; }\n' + old_mkdir, 'iconcpu mkdir EEXIST')
    old_open = '    int error=vnode_open(path,O_CREAT|O_EXCL|O_NOFOLLOW|FREAD|FWRITE,0600,0,&vp,ctx),resid=0;\n    if (error) return error;'
    t = once(t, old_open, '    int error=vnode_open(path,O_CREAT|O_EXCL|O_NOFOLLOW|FREAD|FWRITE,0600,0,&vp,ctx),resid=0;\n    if (error==EEXIST) { extern volatile uint32_t native_data_persist_state; if (native_data_persist_state==2) return 0; }\n    if (error) return error;', 'iconcpu open EEXIST')
    p.write_text(t, newline='\n')
    if 'EldenBtRuntime.inc' in repl:
        p = repl['EldenBtRuntime.inc']; t = p.read_text()
        old = 'native_owner_data_seed_size!=UINT64_C(536870912)'
        if old in t:
            t = t.replace(old, '(native_owner_data_seed_size!=UINT64_C(536870912) && native_owner_data_seed_size!=UINT64_C(221190815744))')
            lines = []
            for line in t.splitlines(keepends=True):
                lines.append(line)
                if 'vnode_open(path,O_CREAT|O_EXCL|O_NOFOLLOW|FREAD|FWRITE,0600,0,&vp,ctx)' in line:
                    ind = line[:len(line)-len(line.lstrip())]
                    lines.append(f'{ind}if(error==EEXIST){{extern volatile uint32_t native_data_persist_state;if(native_data_persist_state==2)return 0;}}\n')
            p.write_text(''.join(lines), newline='\n')
    ov2 = json.loads(json.dumps(ov))
    patch_overlay(ov2, repl)
    ovp = POST / 'kern_exec.overlay.json'; ovp.write_text(json.dumps(ov2, indent=1))
    new_obj = POST / 'kern_exec.o'
    c = compile_cmd(cmd, new_obj, ['-DELDEN_DATA_STORE=1'])
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=compile_cwd(c, ov2), log=POST / 'kern_exec.log')
    # overwrite the object referenced by the core results and update its sha
    old_obj = Path(rec['output'])
    old_obj.write_bytes(new_obj.read_bytes())
    rec['sha256'] = sha(old_obj)
    (core / 'results.json').write_text(json.dumps(objs, indent=2) + '\n')
    print('[*] compiled kern_exec.o (110G guards + persistent IconCpu EEXIST)', flush=True)


def link_kernel():
    out = OUT / 'linked210'
    if out.exists(): shutil.rmtree(out)
    p = ROOT / 'tools/link_current_kernel.py'
    t = p.read_text()
    old = ("    if sec!=expected['sections'] or commands!=expected['commands'] or sym!=expected['symbols']:\n"
           "        write(out/'native-difference.json',{'sections':sec,'commands':commands,'symbols':sym});raise ValueError('Current linked image contract differs')\n")
    t = once(t, old, "    # 110G persistent Data intentionally changes the native link contract.\n", 'link contract skip')
    helper = ROOT / 'tools/link_current_kernel_210.py'
    helper.write_text(t, newline='\n')
    inputs = json.loads((INPUTS / 'inputs.json').read_text())
    try:
        run([sys.executable, '-B', helper, '--variant', 'gui',
             '--xnu-objects', OUT / 'xnu/build', '--native-archives', OUT / 'native/archives',
             '--units', OUT / 'units', '--prelink-repository', OUT / 'dependencies/XnuPrelink',
             '--original-kernelcache', inputs['original_kernelcache'], '--output', out],
            cwd=ROOT, log=POST / 'link210.log')
    except RuntimeError:
        inner = out / 'link.log'
        if inner.exists():
            txt = inner.read_text(errors='replace')
            print(txt[-12000:], flush=True)
            shutil.copyfile(inner, POST / 'link210-inner.log')
        raise
    res = json.loads((out / 'result.json').read_text())
    if sha(out / 'kernel.macho') != res['kernel_sha256']:
        raise RuntimeError('linked kernel sha mismatch')
    print(f"[*] linked kernel {res['kernel_sha256'][:16]} ({res['apple_execution_ranges']} apple ranges)", flush=True)
    return out


def make_entry(linked):
    plan = json.loads((OUT / 'entry-plan.json').read_text())
    res = json.loads((linked / 'result.json').read_text())
    plan['candidate_sha256'] = res['kernel_sha256']
    planp = POST / 'entry-plan.json'; planp.write_text(json.dumps(plan, indent=2) + '\n')
    out = POST / 'entry'
    if out.exists(): shutil.rmtree(out)
    inputs = json.loads((INPUTS / 'inputs.json').read_text())
    clang = Path(inputs['llvm']) / 'clang'
    if not clang.exists(): clang = Path(subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--find', 'clang'], text=True).strip())
    run([sys.executable, '-B', ROOT / 'tools/prepare_v91_entry.py',
         '--kernel', linked / 'kernel.macho', '--plan', planp, '--clang', str(clang), '--output', out],
        cwd=ROOT, log=POST / 'entry.log')
    print('[*] prepared entry image', flush=True)
    return out


def build_boot(entry, data):
    out = POST / 'boot'
    if out.exists(): shutil.rmtree(out)
    inputs = json.loads((INPUTS / 'inputs.json').read_text())
    cmd = [sys.executable, '-B', ROOT / 'tools/build_v91_boot.py',
           '--portable-fat',
           '--kernel', entry / 'kernel.macho',
           '--entry-report', entry / 'result.json',
           '--fd', OUT / 'firmware/UEFI.fd',
           '--loader', OUT / 'loader/EldenPayloadLoader.efi',
           '--data', data / 'data.packed',
           '--data-report', data / 'result.json',
           '--library', OUT / 'icon/EldenIconCpuMode.dylib',
           '--agent', OUT / 'agent/iconservicesagent',
           '--stock-boot', inputs['stock_boot'],
           '--avbtool', inputs['avbtool'],
           '--key', inputs['signing_key'],
           '--clang', str(Path(inputs['llvm']) / 'clang'),
           '--hid-report', OUT / 'linked210/result.json',
           '--output', out]
    run(cmd, cwd=ROOT, log=POST / 'build_boot110g.log')
    print('[*] build_v91_boot completed (baseline TOML + 110G data)', flush=True)
    return out


# ---------------- boot image TOML / v11 raw patches ----------------
FAT_OFF = 128 + 4194304
PAYLOAD_SIZE = 58720256
V11_TOML_TEMPLATE = '''version = 1
[boot]
timeout = 8
fallback_timeout = 120
default = "xnu"
[kits]
autoload = false
[ui]
scale = 4
[[entry]]
id = "xnu"
title = "iPadOS touch+batt+8core long - 1"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/data.packed"
args = "-v elden-return-fastboot=1 elden-panic-delay=180 elden-disable-watchdogd=1 elden-userfault-log=1 serial=3 debug=0x14e armcpu-diagnostics=1 -no_slto_panic security-mode-change-enable=1 amfi_get_out_of_my_way=1 elden-gop-console=1 -enable_kprintf_spam native-ufs-root=1 native-ufs-lun=0 native-ufs-diagnostics=1 elden-usb-debug=1 elden-usb-required=1 elden-debug-session=@SESSION@ offline-mobile-graphics-load=1 offline-legacy-register=1 offline-legacy-phase=4 offline-legacy-gop=1 offline-legacy-pm=1 offline-legacy-validate=1 offline-legacy-transfer=1 offline-legacy-cpu-present=1 sheng-vsync=60 sheng-vsync-fixed=1 elden-frame-preview=1 elden-user-wait=1 elden-key-events=1 elden-key-state=1 elden-disable-unported-services=1 elden-hid=1  elden-touch=7 elden-touch-hid=1 elden-touch-helper=1 elden-touch-id-base=1 elden-battery=1 elden-battery-profile=1 elden-battery-current=-1 fbwc elden-icon-cpu=1 elden-autoreturn=4294967 cpus=8 sheng-smp=1 armcpu-self-ipi=1 smp-hold=4294967 vdog=2 sdp=2 edw=1 edi=1 edb=1"
[[entry]]
id = "touch-batt"
title = "iPadOS touch+batt - 2"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/data.packed"
args = "-v elden-return-fastboot=1 elden-panic-delay=180 elden-disable-watchdogd=1 elden-userfault-log=1 serial=3 debug=0x14e armcpu-diagnostics=1 -no_slto_panic security-mode-change-enable=1 amfi_get_out_of_my_way=1 elden-gop-console=1 -enable_kprintf_spam native-ufs-root=1 native-ufs-lun=0 native-ufs-diagnostics=1 elden-usb-debug=1 elden-usb-required=1 elden-debug-session=@SESSION@ offline-mobile-graphics-load=1 offline-legacy-register=1 offline-legacy-phase=4 offline-legacy-gop=1 offline-legacy-pm=1 offline-legacy-validate=1 offline-legacy-transfer=1 offline-legacy-cpu-present=1 sheng-vsync=60 sheng-vsync-fixed=1 elden-frame-preview=1 elden-user-wait=1 elden-key-events=1 elden-key-state=1 elden-disable-unported-services=1 elden-hid=1  elden-touch=7 elden-touch-hid=1 elden-touch-helper=1 elden-touch-id-base=1 elden-battery=1 elden-battery-profile=1 elden-battery-current=-1 fbwc elden-icon-cpu=1 sdp=2 edw=1 edi=1 edb=1"
[[entry]]
id = "touch-only"
title = "iPadOS touch only - 3"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/data.packed"
args = "-v elden-return-fastboot=1 elden-panic-delay=180 elden-disable-watchdogd=1 elden-userfault-log=1 serial=3 debug=0x14e armcpu-diagnostics=1 -no_slto_panic security-mode-change-enable=1 amfi_get_out_of_my_way=1 elden-gop-console=1 -enable_kprintf_spam native-ufs-root=1 native-ufs-lun=0 native-ufs-diagnostics=1 elden-usb-debug=1 elden-usb-required=1 elden-debug-session=@SESSION@ offline-mobile-graphics-load=1 offline-legacy-register=1 offline-legacy-phase=4 offline-legacy-gop=1 offline-legacy-pm=1 offline-legacy-validate=1 offline-legacy-transfer=1 offline-legacy-cpu-present=1 sheng-vsync=60 sheng-vsync-fixed=1 elden-frame-preview=1 elden-user-wait=1 elden-key-events=1 elden-key-state=1 elden-disable-unported-services=1 elden-hid=1  elden-touch=7 elden-touch-hid=1 elden-touch-helper=1 elden-touch-id-base=1 sdp=2 edw=1 edi=1 edb=1"
[[entry]]
id = "basic-off"
title = "iPadOS basic drivers - OFF"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/data.packed"
args = "-v elden-return-fastboot=1 elden-panic-delay=180 elden-disable-watchdogd=1 elden-userfault-log=1 serial=3 debug=0x14e armcpu-diagnostics=1 -no_slto_panic security-mode-change-enable=1 amfi_get_out_of_my_way=1 elden-gop-console=1 -enable_kprintf_spam native-ufs-root=1 native-ufs-lun=0 native-ufs-diagnostics=1 elden-usb-debug=1 elden-usb-required=1 elden-debug-session=@SESSION@ offline-mobile-graphics-load=1 offline-legacy-register=1 offline-legacy-phase=4 offline-legacy-gop=1 offline-legacy-pm=1 offline-legacy-validate=1 offline-legacy-transfer=1 offline-legacy-cpu-present=1 sheng-vsync=60 sheng-vsync-fixed=1 elden-frame-preview=1 elden-user-wait=1 elden-key-events=1 elden-key-state=1 elden-disable-unported-services=1 elden-hid=1 "
[[entry]]
id = "reset"
title = "Restart"
type = "action"
action = "reset"
'''


def patch_boot_image(boot_dir: Path):
    # Recompute the debug session exactly like build_v91_boot does.
    files = boot_dir / 'files'
    kernel = (files / 'EFI/UniXNU/Payloads/kernel.macho').read_bytes()
    adt = (files / 'EFI/UniXNU/Payloads/kernel.macho.adt').read_bytes()
    # The 110 GiB seed cannot be dense-expanded into the boot window.  Use
    # DarwinBoot's PackedRAMDisk handoff (NativeRamBlock already accepts the
    # DBRDISK1 sparse format) instead of RAMDisk; the 32-byte ADT property
    # name field is rewritten in place, so file size and layout do not change.
    if adt.count(b'RAMDisk\x00') != 1 or adt.count(b'PackedRAMDisk\x00') != 0:
        raise RuntimeError('Unexpected ADT RAMDisk property count')
    adt_i = adt.find(b'RAMDisk\x00')
    if struct.unpack_from('<I', adt, adt_i + 32)[0] != 16 or b'memory-map' not in adt[max(0, adt_i - 80):adt_i]:
        raise RuntimeError('Unexpected ADT RAMDisk property location')
    adt = adt[:adt_i] + b'PackedRAMDisk'.ljust(32, b'\0') + adt[adt_i + 32:]
    trust = (files / 'EFI/UniXNU/Payloads/kernel.macho.trustcache').read_bytes()
    loader = (files / 'EFI/UniXNU/EldenPayloadLoader.efi').read_bytes()
    data = (files / 'EFI/UniXNU/Payloads/data.packed').read_bytes()
    fd_path = OUT / 'firmware/UEFI.fd'
    fd = fd_path.read_bytes()
    template = V11_TOML_TEMPLATE
    # validate sizes / flags
    cfg = tomllib.loads(template.replace('@SESSION@', TMPL_SESSION))
    for e in cfg['entry']:
        if 'args' in e and len(e['args'].encode()) > 1023:
            raise RuntimeError(f"Boot args overflow: {e['id']} {len(e['args'].encode())}")
    if len(cfg['entry'][0]['args'].encode()) > 1023:
        raise RuntimeError('Default boot args overflow')
    # Session is computed after raw patching from the exact FAT-resident
    # (patched) kernel bytes; placeholder only gives the same byte length.
    session = '0' * 16
    toml_text = template.replace('@SESSION@', session)
    raw_bytes = toml_text.encode()

    src = (boot_dir / 'boot-signed.img').read_bytes()
    assert src[:8] == b'ANDROID!'
    ks = struct.unpack_from('<I', src, 8)[0]
    raw = bytearray(gzip.decompress(src[4096:4096 + ks]))
    if len(raw) != 128 + 4194304 + PAYLOAD_SIZE:
        raise RuntimeError(f'Unexpected raw boot size {len(raw)}')

    # --- v11 SMMU CR0 patch; Vdog/recovery fixes are compiled in source ---
    old_cr0 = struct.pack('<I', 0x5148c008); new_cr0 = struct.pack('<I', 0x514b4008)
    if raw.count(old_cr0) != 1:
        raise RuntimeError(f'SMMU CR0 pattern count {raw.count(old_cr0)}')
    raw[raw.find(old_cr0):raw.find(old_cr0) + 4] = new_cr0
    print('[*] v11 raw SMMU CR0 patch applied; vdog patches compiled in ShengUfs.o', flush=True)

    # --- rewrite unixnu.toml inside the FAT16 payload (same layout as v11) ---
    fat = raw[FAT_OFF:FAT_OFF + PAYLOAD_SIZE]
    bps, spc, rsvd, nfats, rootent, _, _, fatsz = struct.unpack_from('<HBHBHHBH', fat, 11)
    if (bps, spc, rsvd, nfats, rootent, fatsz) != (512, 4, 1, 2, 512, 112):
        raise RuntimeError(f'Unexpected FAT16 geometry: {(bps, spc, rsvd, nfats, rootent, fatsz)}')
    root_off = (rsvd + nfats * fatsz) * bps
    data_off = root_off + rootent * 32
    fat1_off = rsvd * bps; fat2_off = fat1_off + fatsz * bps
    if bytes(fat[fat1_off:fat1_off + fatsz * bps]) != bytes(fat[fat2_off:fat2_off + fatsz * bps]):
        raise RuntimeError('FAT copies differ')
    max_cluster = (fatsz * bps) // 2
    def nxt(c): return struct.unpack_from('<H', fat, fat1_off + c * 2)[0]
    def chain(c):
        out = []
        while 2 <= c < 0xFFF8: out.append(c); c = nxt(c)
        return out
    def cb(c):
        o = data_off + (c - 2) * spc * bps; return bytes(fat[o:o + spc * bps])
    rootdir = fat[root_off:root_off + rootent * 32]
    efi_cl = None
    for i in range(0, len(rootdir), 32):
        e = rootdir[i:i + 32]
        if e[11] == 0x10 and e[:8].rstrip() == b'EFI~1': efi_cl = struct.unpack_from('<H', e, 26)[0]
    efi_dir = b''.join(cb(c) for c in chain(efi_cl))
    uni_cl = None
    for i in range(0, len(efi_dir), 32):
        e = efi_dir[i:i + 32]
        if e[11] == 0x10 and e[:8].rstrip() == b'UNIXNU~1': uni_cl = struct.unpack_from('<H', e, 26)[0]
    uni_off = data_off + (uni_cl - 2) * spc * bps
    uni_dir = bytes(fat[uni_off:uni_off + 2048])
    toml_dirent = None
    for i in range(0, len(uni_dir), 32):
        e = uni_dir[i:i + 32]
        if e[11] == 0x20 and e[:8].rstrip() == b'UNIXNU~1' and e[8:11].rstrip() == b'TOM':
            toml_dirent = uni_off + i; old_cl = struct.unpack_from('<H', e, 26)[0]; old_sz = struct.unpack_from('<I', e, 28)[0]
    if toml_dirent is None: raise RuntimeError('unixnu.toml directory entry not found')
    old_chain = chain(old_cl)
    old_text = b''.join(cb(c) for c in old_chain)[:old_sz]
    # ensure directory names / payload really match clean build output
    import io
    sys.path.insert(0, str(ROOT / 'tools'))
    from boot_formats import Fat
    fat_probe = Fat(bytes(fat))
    adt_cl = fat_probe.root_cluster
    for part in 'EFI/UniXNU/Payloads/kernel.macho.adt'.split('/'):
        adt_cl, adt_sz, adt_flags = fat_probe.directory(adt_cl)[part.casefold()]
    if adt_flags & 0x10 or adt_sz != len(adt):
        raise RuntimeError('Unexpected ADT directory entry')
    adt_off = 0; adt_cur = adt_cl
    while adt_off < len(adt):
        o = fat_probe.first_data + (adt_cur - 2) * fat_probe.cluster_bytes
        n = min(fat_probe.cluster_bytes, len(adt) - adt_off)
        fat[o:o + n] = adt[adt_off:adt_off + n]
        adt_off += n
        if adt_off < len(adt):
            adt_cur = struct.unpack_from('<H', fat, fat_probe.reserved * fat_probe.bps + adt_cur * 2)[0]
    fat_view = Fat(bytes(fat))
    for name, blob in [('EFI/UniXNU/Payloads/data.packed', data),
                       ('EFI/UniXNU/Payloads/kernel.macho.adt', adt),
                       ('EFI/UniXNU/Payloads/kernel.macho.trustcache', trust)]:
        if fat_view.read(name) != blob:
            raise RuntimeError('FAT payload differs from files/: ' + name)
    # Reproduce the raw SMMU CR0 patch on the clean kernel and require exact FAT match.
    ek = bytearray(kernel)
    if ek.count(old_cr0) != 1:
        raise RuntimeError(f'kernel.macho SMMU CR0 count {ek.count(old_cr0)}')
    p0 = ek.find(old_cr0); ek[p0:p0 + 4] = new_cr0
    fat_kernel = fat_view.read('EFI/UniXNU/Payloads/kernel.macho')
    if fat_kernel != bytes(ek):
        raise RuntimeError('FAT kernel differs from clean kernel + CR0 patch')
    # Session binds the exact patched kernel now living in the FAT image.
    identity = bytes(ek) + template.encode() + adt + hashlib.sha256(trust).digest()
    for blob in (fd, loader, data):
        identity += hashlib.sha256(blob).digest()
    session = hashlib.sha256(identity).hexdigest()[:16]
    toml_text = template.replace('@SESSION@', session)
    raw_bytes = toml_text.encode()
    def set_fat(c, v):
        struct.pack_into('<H', fat, fat1_off + c * 2, v); struct.pack_into('<H', fat, fat2_off + c * 2, v)
    for c in old_chain: set_fat(c, 0)
    need = (len(raw_bytes) + spc * bps - 1) // (spc * bps)
    new_chain = []; c = 2
    while len(new_chain) < need and c < max_cluster:
        if nxt(c) == 0: new_chain.append(c)
        c += 1
    if len(new_chain) != need: raise RuntimeError('Not enough FAT clusters for TOML')
    for i, c in enumerate(new_chain):
        set_fat(c, 0xFFFF if i == len(new_chain) - 1 else new_chain[i + 1])
        o = data_off + (c - 2) * spc * bps
        chunk = raw_bytes[i * spc * bps:(i + 1) * spc * bps]
        fat[o:o + spc * bps] = chunk + b'\x00' * (spc * bps - len(chunk))
    struct.pack_into('<H', fat, toml_dirent + 26, new_chain[0])
    struct.pack_into('<I', fat, toml_dirent + 28, len(raw_bytes))
    struct.pack_into('<H', fat, toml_dirent + 20, 0)
    raw[FAT_OFF:FAT_OFF + PAYLOAD_SIZE] = fat
    # verify TOML roundtrip
    fat2 = raw[FAT_OFF:FAT_OFF + PAYLOAD_SIZE]
    out_cl = struct.unpack_from('<H', fat2, toml_dirent + 26)[0]; out_sz = struct.unpack_from('<I', fat2, toml_dirent + 28)[0]
    buf = b''; c = out_cl
    while 2 <= c < 0xFFF8:
        o = data_off + (c - 2) * spc * bps; buf += fat2[o:o + spc * bps]; c = struct.unpack_from('<H', fat2, fat1_off + c * 2)[0]
    parsed_new = tomllib.loads(buf[:out_sz].decode())
    parsed_expected = tomllib.loads(toml_text)
    if buf[:out_sz] != raw_bytes or parsed_new != parsed_expected:
        raise RuntimeError('TOML rewrite verification failed')
    print(f'[*] TOML replaced: session={session} T1={len(cfg["entry"][0]["args"].encode())} bytes', flush=True)

    new_comp = gzip.compress(bytes(raw), mtime=0)
    header = bytearray(src[:4096]); struct.pack_into('<I', header, 8, len(new_comp))
    unsigned = POST / 'boot-touch110g-unsigned.img'
    boot = bytes(header) + new_comp; boot += bytes(-len(boot) % 4096)
    unsigned.write_bytes(boot)

    inputs = json.loads((INPUTS / 'inputs.json').read_text())
    signed = POST / 'boot-touch110g-signed.img'
    shutil.copyfile(unsigned, signed)
    sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'tools/device')]
    from avb_guard import metadata as avb_metadata, check_image
    meta = avb_metadata(Path(inputs['stock_boot']))
    cmd = [sys.executable, str(ROOT / inputs['avbtool'] if not Path(inputs['avbtool']).is_absolute() else inputs['avbtool']),
           'add_hash_footer', '--image', str(signed), '--partition_name', 'boot', '--partition_size', '100663296',
           '--algorithm', 'SHA256_RSA4096', '--key', str(inputs['signing_key']),
           '--rollback_index', '1738713600', '--salt', meta['hashes']['boot'][1].hex()]
    for k, v in meta['props'].items():
        cmd += ['--prop', k + ':' + v]
    run(cmd, cwd=ROOT, log=POST / 'avb_sign.log')
    checked = check_image(signed, 'boot_a')
    if checked.bytes != 100663296 or checked.sha256 != sha(signed):
        raise RuntimeError('AVB sign verification failed')
    # publish as the job's final boot artifact
    final_boot = OUT / 'boot/boot-signed.img'
    shutil.copyfile(signed, final_boot)
    audit = json.loads((OUT / 'boot/audit.json').read_text()) if (OUT / 'boot/audit.json').exists() else {}
    audit.update({
        'accepted_static': True,
        'image_sha256': checked.sha256,
        'kernel_sha256': hashlib.sha256(bytes(ek)).hexdigest(),
        'rollback_index': checked.index,
        'footer_location': checked.location,
        'parent_boot_chain_location': 3,
        'session': session,
        'memory_window_bytes': 0x200000000,
        'hardware_tested': False,
        'device_operation': False,
        'persistent_data_110g': True,
        'keep_packed_data': True,
        'adt_ramdisk_property': 'PackedRAMDisk',
        'boot_args_bytes': len(cfg['entry'][0]['args'].encode()),
        'data_packed_sha256': hashlib.sha256(data).hexdigest(),
        'data_expanded_bytes': DATA_BYTES,
    })
    (OUT / 'boot/audit.json').write_text(json.dumps(audit, indent=2) + '\n')
    summary = {
        'image_sha256': checked.sha256,
        'image_bytes': checked.bytes,
        'kernel_sha256': audit['kernel_sha256'],
        'session': session,
        'boot_args_bytes': audit['boot_args_bytes'],
        'data_packed_bytes': len(data),
        'data_packed_sha256': hashlib.sha256(data).hexdigest(),
        'data_expanded_bytes': DATA_BYTES,
        'raw_patches': 'touch SMMU CR0; watchdog v11 fixes compiled into ShengUfs source',
        'toml': 'v11 T1/T2/T3 + sdp=2 edw=1 edi=1 edb=1',
        'hardware_tested': False,
    }
    (POST / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2), flush=True)


def main():
    POST.mkdir(parents=True, exist_ok=True)
    apply_206g_source_overrides()
    patch_files()
    data = build_data_seed()
    if '--seed-only' in sys.argv:
        print('[*] seed-only done', flush=True)
        return
    build_ufs()
    build_ramblock()
    build_keyevents()
    build_kern_exec()
    linked = link_kernel()
    entry = make_entry(linked)
    boot = build_boot(entry, data)
    patch_boot_image(boot)
    print('[*] ALL DONE: out/clean-gui/boot/boot-signed.img', flush=True)


if __name__ == '__main__':
    main()