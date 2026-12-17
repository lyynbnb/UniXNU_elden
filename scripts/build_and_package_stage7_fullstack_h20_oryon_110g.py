#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S21 + elden-appregd) + 24-mod TrustCache,
and AVB-sign [H20]-110g (120Hz pen + 165Hz full) in WSL Ubuntu-22.04.

Integrates ALL H19 + Round-2 nx789j-hakios-ios26 Tier-1 Essence:
  - XNU Oryon ARM64: FEAT_SSBS2, FEAT_TLBIRANGE, CTR_EL0 DIC/IDC, bcopy_phys_internal bounce,
    preheat_min_bytes=64KiB, PriorityHigh + 0-leeway VSync
  - H20 Round-2 XNU Gems:
      1. Strip UBSAN_MINIMAL_RUNTIME (-fsanitize=...) from rebuilt hot-path XNU & display objects
      2. bsd/kern/kern_event.c (job 582): KEV_IEEE80211_CLASS up to MCLBYTES (2048 B) via m_getcl()
      3. iokit/Kernel/IOPMrootDomain.cpp (job 965): bounded 2s quiescePowerTree deadline
  - CiscoMac W51-S21 (CDHash=cb4eaf6b...):
      1. Mesa 26.2 ir3: g26 32-wave A830 RA + FS wave-pair rounding, g26 unsigned 12b imm,
         g20 ir3_cf shaderInt8 fix, g23 ir3_merge_regs 20x compile speedup, g19 constlen + fmadz loop
      2. NativeAdrenoMetalV2 + pm4-a740: QCTDD10982019 A830 per-wave pvtmem*2,
         g20r3 normalizeMetalFileURL, g31 CIKernelMetalLib.h, W51-S20 backboardd compositor parity,
         rotation read-sync hoist + endEncoding flush + sync-retire, QCTDD11454083, r35b, dsb sy
  - elden-appregd (CDHash=2364612f...) + 110G LS/Poster steady-state
"""
import gzip, hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    compile_xnu_job, run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6,
    CLEAN_BT_BASE, BASE_NATIVE, MACRO_PREFIX_FLAGS, patch_vfs_overlay, XNU_BSD_CWD,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h20-110g')
XNU_DIR = WORK / 'xnu_h20'
XNU_SRC = XNU_DIR / 'source'
ASM_INC = XNU_DIR / 'asm_inc'
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H18E_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18e-110g')
H19_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h19-110g')
W30 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave30s2-hotpath-debug/xnu_wave30s2')
BASE_XNU = pathlib.Path('/root/elden-r86-work/clean-bt-kernel-linux2/xnu')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h20-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S21_BIN = OUT / 'NativeAdrenoMetalV2_w51s21'
W51S21_CR = OUT / 'CodeResources_w51s21'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('cb4eaf6b56e0d7478eadeadba1c2156d8f8cf35e')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')

for p in (W51S21_BIN, W51S21_CR, APPREGD_BIN, APPREGD_PLIST):
    assert p.is_file(), f'Missing artifact: {p}'

if WORK.exists():
    shutil.rmtree(WORK)
XNU_SRC.mkdir(parents=True)
(ASM_INC / 'pexpert/arm64').mkdir(parents=True)
(ASM_INC / 'arm64').mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)

def rep_once(txt: str, old: str, new: str, lbl: str) -> str:
    assert txt.count(old) == 1, f'Anchor count={txt.count(old)} for {lbl}'
    return txt.replace(old, new, 1)

def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]

# ---------------------------------------------------------------------------
# 1. Reuse H19 Oryon XNU sources + add H20 Round-2 gems (kern_event + IOPMrootDomain)
#    and recompile ALL C/C++ hot-path objects with UBSAN_MINIMAL_RUNTIME stripped!
# ---------------------------------------------------------------------------
xres_raw = json.loads((BASE_XNU / 'build/results.json').read_text('utf-8'))
xres = {str(e['index']): e for e in xres_raw['results']} if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
xcap = json.loads((BASE_XNU / 'capture.json').read_text('utf-8'))
h19_ov = json.loads((H19_110G / 'xnu_h19/h19-xnu-overlay.json').read_text('utf-8'))

def find_in_ov(ov, suffix):
    paths = sorted({r['external-contents'] for r in ov['roots'] if r['name'].endswith(suffix)})
    assert paths, f'Not found in overlay: {suffix}'
    return pathlib.Path(paths[0])

# Copy H19 patched sources into XNU_SRC
for f in (H19_110G / 'xnu_h19/source').iterdir():
    if f.is_file():
        shutil.copy2(f, XNU_SRC / f.name)

# 1a. bsd/kern/kern_event.c (job 582): wifi-kevt-mclbytes-t91 (MCLBYTES 2048B for Apple IEEE80211)
kevt_orig = find_in_ov(h19_ov, '/bsd/kern/kern_event.c')
kevt_txt = kevt_orig.read_text('utf-8')
kevt_txt = rep_once(
    kevt_txt,
    '\t/* Verify the message is small enough to fit in one mbuf w/o cluster */\n'
    '\ttotal_size = KEV_MSG_HEADER_SIZE;\n\n'
    '\tfor (i = 0; i < 5; i++) {\n'
    '\t\tif (event_msg->dv[i].data_length == 0) {\n'
    '\t\t\tbreak;\n'
    '\t\t}\n'
    '\t\ttotal_size += event_msg->dv[i].data_length;\n'
    '\t}\n\n'
    '\tif (total_size > MLEN) {\n'
    '\t\tos_atomic_inc(&kevtstat.kes_toobig, relaxed);\n'
    '\t\treturn EMSGSIZE;\n'
    '\t}\n\n'
    '\tm = m_get(wait, MT_DATA);\n',
    '\t/* H20 (nx789j t91): allow Apple IEEE 802.11 events up to MCLBYTES (2048 B) via cluster mbuf. */\n'
    '\tu_int32_t maximum = (event_msg->vendor_code == KEV_VENDOR_APPLE &&\n'
    '\t    event_msg->kev_class == KEV_IEEE80211_CLASS) ? MCLBYTES : MLEN;\n'
    '\ttotal_size = KEV_MSG_HEADER_SIZE;\n\n'
    '\tfor (i = 0; i < 5; i++) {\n'
    '\t\tif (event_msg->dv[i].data_length == 0) {\n'
    '\t\t\tbreak;\n'
    '\t\t}\n'
    '\t\tif (event_msg->dv[i].data_length > maximum - total_size) {\n'
    '\t\t\tos_atomic_inc(&kevtstat.kes_toobig, relaxed);\n'
    '\t\t\treturn EMSGSIZE;\n'
    '\t\t}\n'
    '\t\ttotal_size += event_msg->dv[i].data_length;\n'
    '\t}\n\n'
    '\tm = (total_size > MLEN) ? m_getcl(wait, MT_DATA, 0) : m_get(wait, MT_DATA);\n',
    'kern_event.c wifi-kevt-mclbytes-t91',
)
(XNU_SRC / 'kern_event.c').write_text(kevt_txt, encoding='utf-8')

# 1b. iokit/Kernel/IOPMrootDomain.cpp (job 965): bounded 2s quiescePowerTree deadline (nx789j t109)
iopm_orig = find_in_ov(h19_ov, '/iokit/Kernel/IOPMrootDomain.cpp')
iopm_txt = iopm_orig.read_text('utf-8')
iopm_txt = rep_once(
    iopm_txt,
    '\t\tAbsoluteTime quiesceTime = mach_absolute_time();\n\n'
    '\t\tIOLockLock(gPMHaltLock);\n'
    '\t\tgPMQuiesced = false;\n'
    '\t\tif (quiescePowerTree(this, &quiescePowerTreeCallback, &gPMQuiesced) ==\n'
    '\t\t    kIOReturnSuccess) {\n'
    '\t\t\twhile (!gPMQuiesced) {\n'
    '\t\t\t\tIOLockSleep(gPMHaltLock, &gPMQuiesced, THREAD_UNINT);\n'
    '\t\t\t}\n'
    '\t\t}\n',
    '\t\tAbsoluteTime quiesceTime = mach_absolute_time();\n'
    '\t\tAbsoluteTime quiesceDeadline;\n'
    '\t\tclock_interval_to_deadline(2, kSecondScale, &quiesceDeadline);\n\n'
    '\t\tIOLockLock(gPMHaltLock);\n'
    '\t\tgPMQuiesced = false;\n'
    '\t\tif (quiescePowerTree(this, &quiescePowerTreeCallback, &gPMQuiesced) ==\n'
    '\t\t    kIOReturnSuccess) {\n'
    '\t\t\twhile (!gPMQuiesced) {\n'
    '\t\t\t\tif (IOLockSleepDeadline(gPMHaltLock, &gPMQuiesced,\n'
    '\t\t\t\t    quiesceDeadline, THREAD_UNINT) == THREAD_TIMED_OUT) {\n'
    '\t\t\t\t\tprintf("ELDEN_PM quiesce timed out after 2s; proceeding\\n");\n'
    '\t\t\t\t\tbreak;\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t}\n',
    'IOPMrootDomain.cpp pm-quiesce-timeout-t109',
)
(XNU_SRC / 'IOPMrootDomain.cpp').write_text(iopm_txt, encoding='utf-8')

# Build H20 VFS overlay
h20_ov = json.loads(json.dumps(h19_ov))
for r in h20_ov['roots']:
    if str(H19_110G / 'xnu_h19/source') in r['external-contents']:
        r['external-contents'] = r['external-contents'].replace(str(H19_110G / 'xnu_h19/source'), str(XNU_SRC))
    if r['name'].endswith('/bsd/kern/kern_event.c'):
        r['external-contents'] = str(XNU_SRC / 'kern_event.c')
    elif r['name'].endswith('/iokit/Kernel/IOPMrootDomain.cpp'):
        r['external-contents'] = str(XNU_SRC / 'IOPMrootDomain.cpp')
h20_ov_p = XNU_DIR / 'h20-xnu-overlay.json'
h20_ov_p.write_text(json.dumps(h20_ov, indent=2) + '\n', encoding='utf-8')

# Compile C/C++ targets WITH UBSAN_MINIMAL_RUNTIME stripped!
rebuilt_xnu = {}
objdump = shutil.which('llvm-objdump') or '/usr/bin/llvm-objdump'
nm_bin = str(LLVM_BIN / 'llvm-nm')
for idx, name, extra_flags in [
    (321, 'status', []),
    (319, 'pcb', []),
    (266, 'pmap', ['-target-feature', '+tlb-rmi']),
    (296, 'loose_ends', []),
    (205, 'vm_object', []),
    (582, 'kern_event', []),
    (965, 'IOPMrootDomain', []),
]:
    out_obj = XNU_DIR / f'{name}.o'
    cmd = strip_ubsan(list(xres[str(idx)]['command']))
    cmd[cmd.index('-ivfsoverlay') + 1] = str(h20_ov_p)
    cmd[cmd.index('-o') + 1] = str(out_obj)
    ins = cmd.index('-o')
    cmd = cmd[:ins] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + extra_flags + cmd[ins:]
    for flg in ('-dependency-file', '-serialize-diagnostic-file'):
        if flg in cmd:
            cmd[cmd.index(flg) + 1] = str(XNU_DIR / f'{name}{flg}.out')
    jdir = xcap['jobs'][idx]['directory']
    cwd = BASE_XNU / 'build/project/records' / jdir.split('/research/', 1)[1] if '/research/' in jdir else XNU_DIR
    run(cmd, f'xnu-{name}', XNU_DIR, cwd=cwd, env=env)
    assert_zero_fp_simd_obj(out_obj, f'{name}.o')
    # Verify 0 __ubsan_handle_* references in stripped object!
    syms = subprocess.check_output([nm_bin, '-u', str(out_obj)], text=True, errors='ignore')
    assert '__ubsan_handle_' not in syms, f'{name}.o still has __ubsan_handle_!'
    # Check mod_init matches original
    old_cands = list((BASE_XNU / 'build/objects').glob(f'{idx}-attempt1.*'))
    if old_cands:
        assert mod_init_size(out_obj) == mod_init_size(old_cands[0]), f'{name}.o mod_init mismatch!'
    rebuilt_xnu[idx] = out_obj
    print(f'[PASS] XNU {name}.o (job {idx}, {out_obj.stat().st_size} B, 0 FP/SIMD, 0 UBSAN)', flush=True)

# Reuse verified H19 assembly objects (start.o, cswitch.o, caches_asm.o)
for idx, name in [(304, 'start'), (306, 'cswitch'), (284, 'caches_asm')]:
    dst = XNU_DIR / f'{name}.o'
    shutil.copy2(H19_110G / f'xnu_h19/{name}.o', dst)
    rebuilt_xnu[idx] = dst
    print(f'[OK] Reusing verified H19 {name}.o ({dst.stat().st_size} B)', flush=True)

# Verify H20 binary features in kern_event.o & IOPMrootDomain.o
kevt_syms = subprocess.check_output([nm_bin, '-u', str(rebuilt_xnu[582])], text=True, errors='ignore')
assert '_m_getcl' in kevt_syms, 'kern_event.o missing _m_getcl!'
iopm_strs = subprocess.check_output(['strings', str(rebuilt_xnu[965])], text=True, errors='ignore')
assert 'ELDEN_PM quiesce timed out after 2s' in iopm_strs, 'IOPMrootDomain.o missing 2s timeout!'
print('[PASS] Binary gates: kern_event.o(_m_getcl), IOPMrootDomain.o(2s quiesce), 0 UBSAN in all 7 hot-path objs', flush=True)

# ---------------------------------------------------------------------------
# 2. Reuse verified H19 kern_exec.o & libNativeLegacyDisplay.late.a
# ---------------------------------------------------------------------------
ke_obj = WORK / 'kern_exec.o'
shutil.copy2(H19_110G / 'kern_exec.o', ke_obj)
disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H19_110G / 'libNativeLegacyDisplay.late.a', disp_ar)

# ---------------------------------------------------------------------------
# 3. Update link.filelist + link_cmd.json & Relink + Prelink 30/30
# ---------------------------------------------------------------------------
orig_fl = (H19_110G / 'link.filelist').read_text('utf-8').splitlines()
replace_by_idx = {f'/{idx}-attempt1.': str(obj) for idx, obj in rebuilt_xnu.items()}
replace_by_name = {
    '/start.o': str(rebuilt_xnu[304]),
    '/cswitch.o': str(rebuilt_xnu[306]),
    '/caches_asm.o': str(rebuilt_xnu[284]),
    '/pmap.o': str(rebuilt_xnu[266]),
    '/status.o': str(rebuilt_xnu[321]),
    '/pcb.o': str(rebuilt_xnu[319]),
    '/loose_ends.o': str(rebuilt_xnu[296]),
    '/vm_object.o': str(rebuilt_xnu[205]),
    '/kern_exec.o': str(ke_obj),
}
new_fl = []
replaced_set = set()
for line in orig_fl:
    hit = None
    for pat, dst in replace_by_idx.items():
        if pat in line:
            hit = dst; replaced_set.add(pat); break
    if not hit:
        for suf, dst in replace_by_name.items():
            if line.endswith(suf):
                hit = dst; replaced_set.add(suf); break
    new_fl.append(hit or line)
for idx, obj in rebuilt_xnu.items():
    assert str(obj) in new_fl, f'Missing rebuilt XNU job {idx} ({obj.name}) in link.filelist!'
assert str(ke_obj) in new_fl
fl_p = WORK / 'link.filelist'
fl_p.write_text('\n'.join(new_fl) + '\n', encoding='utf-8')
print(f'[PASS] link.filelist updated ({len(replaced_set)} targets swapped)', flush=True)

lc = json.loads((H19_110G / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swapped_fl = False
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True; swapped_fl = True
    elif a.startswith('-Wl,-filelist,'):
        new_lc.append(f'-Wl,-filelist,{fl_p}'); swapped_fl = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}')
    else:
        new_lc.append(a)
assert swapped_fl
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h20-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
assert 'ELDEN_PM quiesce timed out after 2s' in nm_strings
assert '/private/var/db/.elden_ls_reseed_h19' in nm_strings
nm_syms = subprocess.check_output([nm_bin, str(native_macho)], text=True)
assert '_gARM_FEAT_TLBIRANGE' in nm_syms
print(f'[PASS] native.macho relinked & binary-verified ({native_macho.stat().st_size} B, mod_init=824)', flush=True)

k_macho = WORK / 'kernel.macho'
k_json = WORK / 'kernel.json'
orig_meta = json.loads((STAGE6 / 'kernel.json').read_text('utf-8'))
pplan = json.loads((AGY_WT / 'profiles/v91/image-build/plan.json').read_text('utf-8'))['prelink']
pre = [
    sys.executable, str(PRELINK_TOOL / 'emit_prelink.py'),
    '--kernel', str(native_macho),
    '--prelinked', str(ORIG_KC),
    '--slide=' + str(orig_meta['slide']),
    '--output', str(k_macho),
]
for n in pplan['roots']:
    pre += ['--root', n]
for n in pplan['early-security-initializers' if 'early-security-initializers' in pplan else 'early_security_initializers']:
    pre += ['--early-security-init', n]
run(pre, 'prelink-h20-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h20-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 4. Repack NGPUADD2 with W51-S21 + elden-appregd + 24-mod StaticTrustCache
# ---------------------------------------------------------------------------
h18d_img = (H18D / 'boot-signed-h18d-fix-120hz-pen.img').read_bytes()
ks = struct.unpack_from('<I', h18d_img, 8)[0]
decomp = gzip.decompress(h18d_img[4096:4096 + ks])
fat_off = decomp.find(b'ELDENRAM   ') - 43
fat_r = Fat(decomp[fat_off:])
adt_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.adt')
tc_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
gpu_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon')

assert gpu_b[:8] == b'NGPUADD2'
count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
assert zero == 0 and total == len(gpu_b)
off = 24
entries = []
w51s21_bytes = W51S21_BIN.read_bytes()
w51s21_cr_bytes = W51S21_CR.read_bytes()
appregd_bytes = APPREGD_BIN.read_bytes()
appregd_plist_bytes = APPREGD_PLIST.read_bytes()
replaced_bin = replaced_cr = False
for _ in range(count):
    pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off)
    off += 24
    rel = gpu_b[off:off + pl - 1].decode('utf-8')
    off += (pl + 7) & ~7
    packed = gpu_b[off:off + ps]
    off += (ps + 7) & ~7
    if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
        packed = zlib.compress(w51s21_bytes, 9); rs = len(w51s21_bytes); replaced_bin = True
    elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
        packed = zlib.compress(w51s21_cr_bytes, 9); rs = len(w51s21_cr_bytes); replaced_cr = True
    entries.append((rel, mode, rs, packed))
assert off == len(gpu_b) and replaced_bin and replaced_cr
entries.append(('bin/elden-appregd', 0o755, len(appregd_bytes), zlib.compress(appregd_bytes, 9)))
entries.append(('daemons/org.unixnu.elden.appregd.plist', 0o644, len(appregd_plist_bytes), zlib.compress(appregd_plist_bytes, 9)))
entries.sort(key=lambda x: x[0])
body = bytearray()
for rel, mode, rs, packed in entries:
    enc = rel.encode('utf-8') + b'\0'
    body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
    body += enc + bytes(-len(enc) % 8)
    body += packed + bytes(-len(packed) % 8)
gpu_new = b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)
print(f'[PASS] NGPUADD2 repacked ({len(entries)} files, {len(gpu_new)} B, W51-S21 + elden-appregd)', flush=True)

assert tc_b.count(OLD_METAL_CDHASH) == 1
tc_replaced = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
mods = [tc_replaced[o:(moffs[i + 1] if i + 1 < mcnt else len(tc_replaced))] for i, o in enumerate(moffs)]
tail_mod = mods[-1]
assert len(tail_mod) == 48 and struct.unpack_from('<I', tail_mod, 0)[0] == 2 and struct.unpack_from('<I', tail_mod, 20)[0] == 1
appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
mods.append(struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_mod[44:48])
new_mcnt = len(mods)
hdr_sz = ((4 + 4 * new_mcnt) + 15) & ~15
cur_off = hdr_sz
tc_hdr = bytearray(hdr_sz)
struct.pack_into('<I', tc_hdr, 0, new_mcnt)
for i, m in enumerate(mods):
    struct.pack_into('<I', tc_hdr, 4 + 4 * i, cur_off)
    cur_off += len(m)
tc_new = bytes(tc_hdr) + b''.join(mods)
assert NEW_METAL_CDHASH in tc_new and APPREGD_CDHASH in tc_new
print(f'[PASS] TrustCache rebuilt: {mcnt}->{new_mcnt} modules ({len(tc_new)} B, W51-S21 + elden-appregd)', flush=True)

# ---------------------------------------------------------------------------
# 5. Package & AVB-sign boot-signed-h20-110g-120hz-pen.img (+ 165hz-full.img)
# ---------------------------------------------------------------------------
shim_b = decomp[:128]
uefi_b = decomp[128:fat_off]
loader_p = INPUTS / 'boot-assets/EldenPayloadLoader.efi'
verify_loader(loader_p)
loader_b = loader_p.read_bytes()
data_b = DATA_110G.read_bytes()
orig_toml = fat_r.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
old_sess = re.findall(r'elden-debug-session=([0-9a-f]{16})', orig_toml)[0]
base_tpl = orig_toml.replace(old_sess, '@SESSION@')
old_args = re.search(r'^args\s*=\s*"([^"]+)"', base_tpl, re.M).group(1)

stock_boot = INPUTS / 'signing/stock-boot.img'
avbtool = [sys.executable, str(INPUTS / 'signing/avbtool.py')]
avb_key = INPUTS / 'signing/signing-key.pem'
stock_meta = avb_metadata(stock_boot)
prop_args = []
for pk, pv in stock_meta['props'].items():
    prop_args += ['--prop', f'{pk}:{pv}']

def make_img(name, new_args):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args
    tpl = base_tpl.replace(f'args = "{old_args}"', f'args = "{new_args}"', 1)
    ident = (
        ek_b + tpl.encode() + adt_b
        + hashlib.sha256(tc_new).digest() + hashlib.sha256(gpu_new).digest()
        + hashlib.sha256(shim_b).digest() + hashlib.sha256(data_b).digest()
    )
    sess = hashlib.sha256(ident).hexdigest()[:16]
    menu = tpl.replace('@SESSION@', sess)
    fat_img = build_fat16_84m({
        'EFI/BOOT/BOOTAA64.EFI': loader_b,
        'EFI/UniXNU/unixnu.toml': menu.encode('utf-8'),
        'EFI/UniXNU/Payloads/kernel.macho': ek_b,
        'EFI/UniXNU/Payloads/data.packed': data_b,
        'EFI/UniXNU/Payloads/kernel.macho.trustcache': tc_new,
        'EFI/UniXNU/Payloads/kernel.macho.adt': adt_b,
        'EFI/UniXNU/Payloads/kernel.macho.gpuaddon': gpu_new,
    })
    fr = fat16_free_bytes(fat_img)
    free_b = fr[0] if isinstance(fr, tuple) else fr
    assert free_b > 1048576
    payload = gzip.compress(shim_b + uefi_b + fat_img, compresslevel=6, mtime=0)
    hdr = bytearray(h18d_img[:4096])
    struct.pack_into('<I', hdr, 8, len(payload))
    kpad = (len(payload) + 4095) & ~4095
    out_p = OUT / name
    out_p.write_bytes(bytes(hdr) + payload + bytes(kpad - len(payload)))
    subprocess.run(
        avbtool + [
            'add_hash_footer', '--image', str(out_p),
            '--partition_size', '100663296',
            '--partition_name', 'boot', '--algorithm', 'SHA256_RSA4096',
            '--key', str(avb_key),
            '--rollback_index', '1738713600',
            '--rollback_index_location', '0',
            '--salt', stock_meta['hashes']['boot'][1].hex(),
        ] + prop_args,
        check=True,
    )
    chk = check_image(out_p, 'boot_a')
    assert dict(chk.props) == stock_meta['props']
    print(f'[PASS] {name} session={sess} sha256={chk.sha256} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)

make_img('boot-signed-h20-110g-120hz-pen.img', old_args)
make_img('boot-signed-h20-110g-165hz-full.img', old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165', 1))
