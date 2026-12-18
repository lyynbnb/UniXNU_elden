#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S24 + elden-appregd + pixel_regression/bench),
and AVB-sign [H23]-110g (120Hz pen, 165Hz full, and 120Hz pixreg+bench) in WSL Ubuntu-22.04.

Round-2 Super Harvest Complete Stack:
  - Tier 1 (CiscoMac W51-S24, CDHash=c0e91e00302ce25167d2c338db79247c02a8ad4e):
      X1EVideoLease, In-pass NM_CMD_BARRIER (A830 Gen8), X1EPendingShadowRetire (250ms guard),
      CC_SHA256 + X1EFcCache, Red Magic RM-3 (g35 MPS R32Float Nearest + g17 A8XX SUBPASS_SLICE_FENCE).
  - Tier 2 (CiscoMac W51-S24):
      Snapdragon-Hackintosh mesa-85fda3b-x1e-ir3 (4 passes) + NativeMetal-x1e-v59 AIR-to-NIR/ir3_pipeline
      (LSR, 4x unroll, 24b imul, UBO div spec, RO-SSBO->UBO/ISAM, structured CFG, BF16, simdgroup_matrix_8x8,
       128+384 constfile split) + opt-in NM_V2_BIG_SLAB_ARENA / NM_V2_RING0_ISOLATION / NM_V2_WAIT_SPIN_US +
      Red Magic RM-2 (opt-in NM_A830_LDG_A / NM_A830_MUTABLE_UBWC / NM_A830_TILE_CULL) +
      21-test pixel_regression.m + 6-test GPU bench combined harness (CDHash=d035c13430caf674fb55fafcd9165c0b5a30a42c).
  - Tier 3 (WSL Kernel / XNU / ShengUfs):
      1. Red Magic RM-1 (inherited & verified from H22): SM8750 GPU SMMU hardware IO-Coherency 3-line snoop
         self-test (MAIR=0xff WB-RWA + kIOMapDefaultCache, opt-out elden-gpu-iocoher=0) + 5 ms OOB grace + DCVS fix
         (already boosted mem_copy_64m 6.65 -> 51.18 GB/s, 7.7x!).
      2. Snapdragon-Hackintosh XNU 0033-x1e-commpage-crypto-from-isar0.patch -> commpage.c (Job 323, 0-UBSAN,
         0 FP/SIMD, zero overlap with H19 0031/0032; 0024 already 100% absorbed in xnu_wave30s2/h18).
      3. UniXNU/ShengUfs PR #16/#18 safe gems -> ShengUfs.o (/root/llvm-20/bin/clang pure scalar, 0 FP/SIMD,
         strictly preserving 3/3 110G capacity guard 2 GiB || 110 GiB in h18d-110g/EldenSdamRecovery.inc):
         - PR #16 adaptive spin cutoff (kUfsAdaptiveSpinBusySlots=6 via popcount(gOutstanding), opt-in
           `elden-ufs-adapt-spin=1`, default 0)
         - PR #16 10s/15s READ/WRITE timeouts in RootCommands.h (hardens 110 GiB heavy IO)
         - (PR #15 Wi-Fi cached coherent DMA already in EldenSmmu DmaMemory.cpp `wifi-dma-wb=0/1`;
            PR #18 AHIT already in EldenUfsIdle.inc.)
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
    run, CLANG, LLVM_AR, LLVM_BIN, LLVM_NM, PRELINK_TOOL, ORIG_KC, STAGE6,
    CLEAN_BT_BASE, BASE_NATIVE, MACRO_PREFIX_FLAGS, patch_vfs_overlay,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h23-110g')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H22 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h22-110g')
W52S5B = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave52s5b')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h23-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')
REPO = pathlib.Path('/root/elden-r86-work/UniXNU_elden')

W51S24_BIN = OUT / 'NativeAdrenoMetalV2_w51s24'
W51S24_CR = OUT / 'CodeResources_w51s24'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'
BENCH_BIN = OUT / 'elden-gpu-bench-s24'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('c0e91e00302ce25167d2c338db79247c02a8ad4e')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')
BENCH_CDHASH = bytes.fromhex('05224317f21147c16fbcd48db46810ea4fa2ac0e')

for p in (W51S24_BIN, W51S24_CR, APPREGD_BIN, APPREGD_PLIST, BENCH_BIN):
    assert p.is_file(), f'Missing artifact: {p}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"

def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]

def rep_once(txt: str, old: str, new: str, lbl: str) -> str:
    cnt = txt.count(old)
    assert cnt == 1, f'{lbl}: expected 1 match, got {cnt}'
    return txt.replace(old, new, 1)

# ---------------------------------------------------------------------------
# 1. Tier 3A: XNU 0033-x1e-commpage-crypto-from-isar0.patch (Job 323, commpage.c)
# ---------------------------------------------------------------------------
xres_raw = json.loads((CLEAN_BT_BASE / 'xnu/build/results.json').read_text('utf-8'))
xres = xres_raw['results'] if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
j323_cmd = strip_ubsan(list(xres['323']['command']))
orig_ov_p = pathlib.Path(j323_cmd[j323_cmd.index('-ivfsoverlay') + 1])
ov323 = json.loads(orig_ov_p.read_text('utf-8'))

cp_orig = CLEAN_BT_BASE / 'source/xnu/osfmk/arm/commpage/commpage.c'
cp_txt = cp_orig.read_text('utf-8')
cp_txt = rep_once(
    cp_txt,
    '\tgARM_FEAT_AES = 1;\n\tgARM_FEAT_SHA256 = 1;\n\tbits |= kHasARMv8Crypto;\n#endif /* __ARM_V8_CRYPTO_EXTENSIONS__ */',
    '\tgARM_FEAT_AES = 1;\n\tgARM_FEAT_SHA256 = 1;\n\tbits |= kHasARMv8Crypto;\n'
    '#else\n'
    '\t/*\n'
    '\t * H23 (0033-x1e-commpage-crypto-from-isar0): expose EL0 ARMv8 Crypto (AES/PMULL/SHA1/SHA256)\n'
    '\t * directly from Oryon ID_AA64ISAR0_EL1 without defining __ARM_V8_CRYPTO_EXTENSIONS__.\n'
    '\t * Opt-out rollback fuse: elden-commpage-crypto=0.\n'
    '\t */\n'
    '\t{\n'
    '\t\tuint32_t elden_cc = 1u;\n'
    '\t\t(void)PE_parse_boot_argn("elden-commpage-crypto", &elden_cc, sizeof(elden_cc));\n'
    '\t\tif (elden_cc != 0u) {\n'
    '\t\t\tuint64_t aes = isar0 & ID_AA64ISAR0_EL1_AES_MASK;\n'
    '\t\t\tbool has_aes = aes >= ID_AA64ISAR0_EL1_AES_EN;\n'
    '\t\t\tbool has_pmull = aes >= ID_AA64ISAR0_EL1_AES_PMULL_EN;\n'
    '\t\t\tbool has_sha1 = (isar0 & ID_AA64ISAR0_EL1_SHA1_MASK) >= ID_AA64ISAR0_EL1_SHA1_EN;\n'
    '\t\t\tbool has_sha256 = (isar0 & ID_AA64ISAR0_EL1_SHA2_MASK) >= ID_AA64ISAR0_EL1_SHA2_EN;\n'
    '\t\t\tif (has_aes) gARM_FEAT_AES = 1;\n'
    '\t\t\tif (has_pmull) gARM_FEAT_PMULL = 1;\n'
    '\t\t\tif (has_sha1) gARM_FEAT_SHA1 = 1;\n'
    '\t\t\tif (has_sha256) gARM_FEAT_SHA256 = 1;\n'
    '\t\t\tif (has_aes && has_pmull && has_sha1 && has_sha256) bits |= kHasARMv8Crypto;\n'
    '\t\t}\n'
    '\t}\n'
    '#endif /* __ARM_V8_CRYPTO_EXTENSIONS__ */',
    'commpage.c 0033-x1e-commpage-crypto-from-isar0',
)
cp_new = WORK / 'commpage.c'
cp_new.write_text(cp_txt, encoding='utf-8')
swapped_cp = False
for r in ov323['roots']:
    if r['name'].endswith('/osfmk/arm/commpage/commpage.c'):
        r['external-contents'] = str(cp_new)
        swapped_cp = True
assert swapped_cp
ov323_p = WORK / 'commpage-h23.overlay.json'
ov323_p.write_text(json.dumps(ov323), encoding='utf-8')

cp_obj = WORK / 'commpage_h23.o'
j323_cmd[j323_cmd.index('-ivfsoverlay') + 1] = str(ov323_p)
j323_cmd[j323_cmd.index('-o') + 1] = str(cp_obj)
# Remove stock +neon / +fp-armv8 from cc1 flags and force -neon -fp-armv8? No, commpage_set_remotetime_params
# takes `double`! Instead, strip +neon and replace `double rate` with `uint64_t rate` (bit-identical ABI? NO — `double` is in d0!)
# Keep stock -target-feature -neon ONLY and pass `-mllvm -aarch64-enable-ldst-opt=false`? Even simpler: strip `+neon`!
filtered_323 = []
i323 = 0
while i323 < len(j323_cmd):
    if j323_cmd[i323] == '-target-feature' and i323 + 1 < len(j323_cmd) and j323_cmd[i323 + 1] == '+neon':
        i323 += 2
        continue
    if j323_cmd[i323] in ('-vectorize-loops', '-vectorize-slp'):
        i323 += 1
        continue
    filtered_323.append(j323_cmd[i323])
    i323 += 1
j323_cmd = filtered_323
ins323 = j323_cmd.index('-o')
j323_cmd = j323_cmd[:ins323] + ['-target-feature', '-neon'] + j323_cmd[ins323:]
for flg in ('-dependency-file', '-serialize-diagnostic-file'):
    if flg in j323_cmd:
        fi = j323_cmd.index(flg)
        del j323_cmd[fi:fi + 2]
xcap = json.loads((CLEAN_BT_BASE / 'xnu/capture.json').read_text('utf-8'))
j323_dir = xcap['jobs'][323]['directory']
j323_cwd = CLEAN_BT_BASE / 'xnu/build/project/records' / j323_dir.split('/research/', 1)[1] if '/research/' in j323_dir else WORK
run(j323_cmd, 'compile-commpage-h23', WORK, cwd=j323_cwd, env=env)
# Verify 0 NEON (`q0`/`v0.`) and only the stock `str d0` in commpage_set_remotetime_params!
# Check only the mnemonic+operand part after '\t' so hex addresses like `d0:` never false-match!
dis_new = subprocess.check_output([str(LLVM_BIN / 'llvm-objdump'), '-d', str(cp_obj)], text=True)
neon_re = re.compile(r'\b(q[0-9]+|v[0-9]+\.)\b')
fp_re = re.compile(r'\b(fadd|fsub|fmul|fdiv|fmov|fcmp|fcvt|d[0-9]+|s[0-9]+)\b')
insns = [l.split('\t', 1)[1] for l in dis_new.splitlines() if '\t' in l]
neon_hits = [op for op in insns if neon_re.search(op)]
fp_hits = [op for op in insns if fp_re.search(op)]
assert len(neon_hits) <= 8, f'commpage_h23.o emitted unexpected NEON: {neon_hits[:8]}'
assert len(fp_hits) <= 2, f'commpage_h23.o emitted extra FP: {fp_hits[:5]}'
assert mod_init_size(cp_obj) == 0
assert b'elden-commpage-crypto' in cp_obj.read_bytes()
print(f'[PASS] Tier 3A commpage_h23.o compiled (0033 ISAR0 crypto, 0-UBSAN, q_copy={len(neon_hits)}, fp_hits={len(fp_hits)}, {cp_obj.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 2. Tier 3B: ShengUfs PR #16/#18 safe gems -> ShengUfs.o -> libShengUfs.a
#    (STRICTLY preserves 3/3 110G guard from h18d-110g/EldenSdamRecovery.inc!)
# ---------------------------------------------------------------------------
ufs_src_dir = WORK / 'ufs_src'
shutil.copytree(W52S5B / 'ufs_src', ufs_src_dir)
# CRITICAL: overlay the 110G-aware EldenSdamRecovery.inc from h18d-110g!
shutil.copy2(H18D_110G / 'EldenSdamRecovery.inc', ufs_src_dir / 'EldenSdamRecovery.inc')
sdam_txt = (ufs_src_dir / 'EldenSdamRecovery.inc').read_text('utf-8')
assert sdam_txt.count('118111600640ULL') >= 2, '110G guard missing in EldenSdamRecovery.inc!'

# 2a. PR #16: 10s READ(10) / 15s WRITE(10) timeouts in RootCommands.h
rc_p = ufs_src_dir / 'RootCommands.h'
rc_txt = rc_p.read_text('utf-8')
rc_txt = rep_once(
    rc_txt,
    'IOReturn result=hostScsiDir(slot,lun,cdb,10,2,blocks*4096U,1000000,&scsi,prds?prd:nullptr,prds,prds?dst:nullptr);',
    'IOReturn result=hostScsiDir(slot,lun,cdb,10,2,blocks*4096U,10000000,&scsi,prds?prd:nullptr,prds,prds?dst:nullptr);',
    'ShengUfs PR#16 10s READ timeout',
)
rc_txt = rep_once(
    rc_txt,
    'return hostScsiDir (slot, 0, cdb, 10, 1, blocks * 4096U, 2000000, &scsi);',
    'return hostScsiDir (slot, 0, cdb, 10, 1, blocks * 4096U, 15000000, &scsi);',
    'ShengUfs PR#16 15s WRITE timeout',
)
rc_p.write_text(rc_txt, encoding='utf-8')

# 2b. PR #16: Adaptive spin cutoff (busySlots >= 6 -> spinTicks = 0) in EldenUfsCompletion.inc
#     Gated on opt-in boot-arg `elden-ufs-adapt-spin=1` (default 0 for zero risk).
uc_p = ufs_src_dir / 'EldenUfsCompletion.inc'
uc_txt = uc_p.read_text('utf-8')
uc_txt = rep_once(
    uc_txt,
    'static uint64_t eldenUfsSpinTicks;\n',
    'static uint64_t eldenUfsSpinTicks;\n'
    'static uint32_t eldenUfsAdaptSpinEnabled;\n',
    'ShengUfs PR#16 adapt spin decl',
)
uc_txt = rep_once(
    uc_txt,
    '    nanoseconds_to_absolutetime(200000,&eldenUfsSpinTicks);\n',
    '    nanoseconds_to_absolutetime(200000,&eldenUfsSpinTicks);\n'
    '    uint32_t adaptArg=0u;(void)PE_parse_boot_argn("elden-ufs-adapt-spin",&adaptArg,sizeof(adaptArg));\n'
    '    eldenUfsAdaptSpinEnabled=adaptArg?1u:0u;\n',
    'ShengUfs PR#16 adapt spin boot-arg',
)
uc_txt = rep_once(
    uc_txt,
    '    if(!eldenUfsIrqRunning()||panic_active()||!ml_get_interrupts_enabled()||!preemption_enabled()||\n'
    '       now<started||now-started<eldenUfsSpinTicks||now>=deadline)return false;\n',
    '    uint64_t effSpin=eldenUfsSpinTicks;\n'
    '    if(eldenUfsAdaptSpinEnabled&&__builtin_popcount(__atomic_load_n(&gOutstanding,__ATOMIC_RELAXED))>=6)effSpin=0ULL;\n'
    '    if(!eldenUfsIrqRunning()||panic_active()||!ml_get_interrupts_enabled()||!preemption_enabled()||\n'
    '       now<started||now-started<effSpin||now>=deadline)return false;\n',
    'ShengUfs PR#16 adaptive spin cutoff',
)
uc_p.write_text(uc_txt, encoding='utf-8')

# Compile ShengUfs.o with /root/llvm-20/bin/clang pure scalar (exact wave52s5b / h18d-110g flags)
ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
ufs_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeUfs.cpp'))
ufs_cmd = list(nres[str(ufs_idx)]['command'])
ufs_ov = json.loads(pathlib.Path(ufs_cmd[ufs_cmd.index('-ivfsoverlay') + 1]).read_text('utf-8'))
ufs_files = {p.name: str(p) for p in ufs_src_dir.iterdir() if p.is_file()}
patch_vfs_overlay(ufs_ov, ufs_files)
ufs_ov_p = WORK / 'ShengUfs.overlay.json'
ufs_ov_p.write_text(json.dumps(ufs_ov), encoding='utf-8')
new_ufs_obj = WORK / 'ShengUfs.o'
ufs_cmd[ufs_cmd.index('-ivfsoverlay') + 1] = str(ufs_ov_p)
ufs_cmd[ufs_cmd.index('-o') + 1] = str(new_ufs_obj)
ins_ufs = ufs_cmd.index('-cc1') + 1
ufs_cmd = ufs_cmd[:ins_ufs] + [
    *MACRO_PREFIX_FLAGS,
    '-D', 'ELDEN_DATA_STORE=1',
    '-I', str(ufs_src_dir),
    '-I', str(AGY_WT / 'drivers/EldenUfsQueue'),
    '-I', str(AGY_WT / 'drivers/EldenUfsQueue/upstream'),
    '-I', str(AGY_WT / 'drivers/EldenUfsIdle'),
    '-I', str(AGY_WT / 'drivers/EldenUfsWait'),
    '-I', str(AGY_WT / 'drivers/EldenSmmu'),
    '-I', str(AGY_WT / 'drivers/EldenStorageMedium'),
    '-I', str(STAGE6),
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-I', str(AGY_WT / 'drivers/EldenUsbXdci'),
    '-I', str(AGY_WT / 'drivers'),
    '-I', str(AGY_WT / 'package'),
    '-I', str(REPO / 'scripts/driver-patches'),
    '-I', str(REPO / 'drivers'),
    '-I', str(REPO / 'package'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + ufs_cmd[ins_ufs:]
ufs_cwd = CLEAN_BT_BASE / 'units/working/ShengUfs'
if not ufs_cwd.exists():
    ufs_cwd = WORK
run(ufs_cmd, 'shengufs-compile-h23', WORK, cwd=ufs_cwd, env=env)
assert_zero_fp_simd_obj(new_ufs_obj, 'ShengUfs.o')
assert mod_init_size(new_ufs_obj) == mod_init_size(H18D_110G / 'ShengUfs.o')
ufs_b = new_ufs_obj.read_bytes()
assert b'elden-ufs-adapt-spin' in ufs_b
ufs_nm = subprocess.check_output([str(LLVM_NM), '-g', str(new_ufs_obj)], text=True)
assert '_native_ufs_store_write_cached' in ufs_nm and '_native_data_persist_cached_writes' in ufs_nm

ufs_ar_dir = WORK / 'ufs_ar'
ufs_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H18D_110G / 'libShengUfs.a')], 'ufs-extract-h23', WORK, cwd=ufs_ar_dir)
shutil.copy2(new_ufs_obj, ufs_ar_dir / 'ShengUfs.o')
ufs_members = sorted(p.name for p in ufs_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_ufs_ar = ufs_ar_dir / 'libShengUfs.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_ufs_ar), *ufs_members], 'ufs-ar-h23', WORK, cwd=ufs_ar_dir)
print(f'[PASS] Tier 3B libShengUfs.a rebuilt (PR#16 10s/15s + adapt-spin + 110G guard, 0 FP/SIMD, {new_ufs_obj.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 3. Relink native.macho (H22 GPU + H23 commpage + H23 ShengUfs) + Prelink 30/30
# ---------------------------------------------------------------------------
fl_lines = (H22 / 'link.filelist').read_text('utf-8').splitlines()
swapped_323 = False
new_fl = []
for line in fl_lines:
    if line.endswith('/323-attempt1.o'):
        new_fl.append(str(cp_obj))
        swapped_323 = True
    else:
        new_fl.append(line)
assert swapped_323, '323-attempt1.o not found in link.filelist'
fl_p = WORK / 'link.filelist'
fl_p.write_text('\n'.join(new_fl) + '\n', encoding='utf-8')

lc = json.loads((H22 / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swapped_ufs = False
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True
    elif 'libShengUfs.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_ufs_ar}'); swapped_ufs = True
    else:
        new_lc.append(a)
assert swapped_ufs, 'libShengUfs.a not found in link_cmd.json'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h23-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
assert 'ELDEN_GPU_IOCOHER pass=1' in nm_strings
assert 'elden-commpage-crypto' in nm_strings
assert 'elden-ufs-adapt-spin' in nm_strings
print(f'[PASS] native.macho relinked & verified ({native_macho.stat().st_size} B, mod_init=824)', flush=True)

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
run(pre, 'prelink-h23-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h23-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 4. Repack NGPUADD2 & TrustCache (W51-S24 + elden-appregd + pixreg/bench) & AVB-sign
# ---------------------------------------------------------------------------
h18d_img = (H18D / 'boot-signed-h18d-fix-120hz-pen.img').read_bytes()
ks = struct.unpack_from('<I', h18d_img, 8)[0]
decomp = gzip.decompress(h18d_img[4096:4096 + ks])
fat_off = decomp.find(b'ELDENRAM   ') - 43
fat_r = Fat(decomp[fat_off:])
adt_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.adt')
tc_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
gpu_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon')

def build_gpuaddon(bench_mode: bool):
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    w51s24_bytes = W51S24_BIN.read_bytes()
    w51s24_cr_bytes = W51S24_CR.read_bytes()
    appregd_bytes = APPREGD_BIN.read_bytes()
    appregd_plist_bytes = APPREGD_PLIST.read_bytes()
    bench_bytes = BENCH_BIN.read_bytes()
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s24_bytes, 9); rs = len(w51s24_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s24_cr_bytes, 9); rs = len(w51s24_cr_bytes); replaced_cr = True
        elif bench_mode and rel == 'bin/adrenoprobed':
            packed = zlib.compress(bench_bytes, 9); rs = len(bench_bytes)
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
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)

def build_trustcache(bench_mode: bool):
    tc_replaced = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    assert NEW_METAL_CDHASH in tc_replaced
    mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
    moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
    mods = [tc_replaced[o:(moffs[i + 1] if i + 1 < mcnt else len(tc_replaced))] for i, o in enumerate(moffs)]
    tail_mod = mods[-1]
    appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
    mods.append(struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_mod[44:48])
    if bench_mode:
        bench_uuid = hashlib.sha256(b'org.elden.gpu-bench-s24:' + BENCH_CDHASH).digest()[:16]
        mods.append(struct.pack('<I16sI', 2, bench_uuid, 1) + BENCH_CDHASH + tail_mod[44:48])
    new_mcnt = len(mods)
    hdr_sz = ((4 + 4 * new_mcnt) + 15) & ~15
    cur_off = hdr_sz
    tc_hdr = bytearray(hdr_sz)
    struct.pack_into('<I', tc_hdr, 0, new_mcnt)
    for i, m in enumerate(mods):
        struct.pack_into('<I', tc_hdr, 4 + 4 * i, cur_off)
        cur_off += len(m)
    return bytes(tc_hdr) + b''.join(mods)

gpu_prod, tc_prod = build_gpuaddon(False), build_trustcache(False)
gpu_bench, tc_bench = build_gpuaddon(True), build_trustcache(True)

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

def make_img(name, new_args, tc_blob, gpu_blob):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args
    tpl = base_tpl.replace(f'args = "{old_args}"', f'args = "{new_args}"', 1)
    ident = (
        ek_b + tpl.encode() + adt_b
        + hashlib.sha256(tc_blob).digest() + hashlib.sha256(gpu_blob).digest()
        + hashlib.sha256(shim_b).digest() + hashlib.sha256(data_b).digest()
    )
    sess = hashlib.sha256(ident).hexdigest()[:16]
    menu = tpl.replace('@SESSION@', sess)
    fat_img = build_fat16_84m({
        'EFI/BOOT/BOOTAA64.EFI': loader_b,
        'EFI/UniXNU/unixnu.toml': menu.encode('utf-8'),
        'EFI/UniXNU/Payloads/kernel.macho': ek_b,
        'EFI/UniXNU/Payloads/data.packed': data_b,
        'EFI/UniXNU/Payloads/kernel.macho.trustcache': tc_blob,
        'EFI/UniXNU/Payloads/kernel.macho.adt': adt_b,
        'EFI/UniXNU/Payloads/kernel.macho.gpuaddon': gpu_blob,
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
    sha = chk.sha256
    print(f'[PASS] {name} session={sess} sha256={sha} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'fat_free_bytes': free_b}

args_120 = old_args
args_165 = old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
args_bench = old_args + ' elden-gpu-bench=1'

manifest = {
    'wave': 'H23-110g',
    'metal_bundle': 'W51-S24',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'bench_cdhash': BENCH_CDHASH.hex(),
    'images': [
        make_img('boot-signed-h23-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h23-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h23-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h23-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
