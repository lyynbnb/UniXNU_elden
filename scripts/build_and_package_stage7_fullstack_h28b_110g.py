#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S30b + elden-appregd H26 + bench-s29),
and AVB-sign [H28b]-110g (Goal 6 Enhanced Complete: ALL G6-1..G6-10) in WSL Ubuntu-22.04.

Complete Net Deltas on top of silicon-verified [H27]-110g (H26b kernel + W51-S29 Metal):
  1. Userspace Metal — CiscoMac W51-S30b:
     - G6-1 (Tier 0): Full rotation state-machine & sync/dirty ordering across render/compute/blit/
       copy/replaceRegion + generation-based RotationState + post-retire IOSurface seed publish +
       commit hasRotOrShadow fix + 4-point compact ring probe (W51S30b-ROT).
     - G6-5: NMV2Texture::gpuHandle Tier-2 indirect handle ([self gpuResourceID]._impl).
     - G6-6: sysmem_3d.cpp emits computed cl_arr_sys (GRAS_CL_ARRAY_SIZE).
     - G6-7: Widened bindBiPlanarYCbCr (Apple private 500..508) + compact YCBCR_IOS, NIL ios_fmt,
       and 1-shot GLIR init probes.
  2. Kernel libNativeLegacyDisplay.late.a (0-UBSAN, 0 FP/SIMD, mod_init=0):
     - G6-1: NativeLegacyDisplay.late.o adds rate-limited 4th ring probe W51S30-ROT_FLIP in gpuWrote()
       (preserving elden-fence-strict=1 default and wakeBacklightSettleFrames=3).
     - G6-4: EldenHidGlue.o (from H28) boot-auto-wake handles state=3 and state=4->7.
     - G6-9: NativeHidInput.late.o (updated NativeHidInputPen80B.py):
       * Fix 9A: applyPose() accepts IOHIDEventDriver Tilt orientation (0 || 2) — restores Tilt Shading
         and Apple Notes Highlighter!
       * Fix 9B: stampPenPressure() sets AccurateMaxDigitizerPressureValue=1000 + DisplayIntegrated=true
         across all 3 layers (IOHIDEventDriver + IOHIDInterface + NativeHidInput).
       * Fix 9C: Secondary Barrel Switch (0x09,0x5a) in 1-byte stylus flags (exact 80 B Report 3).
       * Fix 9D: 1-shot ELDEN_PEN_HID first-stylus telemetry.
  3. Kernel libArmDTPlatform.a + libEldenBacklight.a (0-UBSAN, 0 FP/SIMD):
     - G6-3: ArmDTPlatform.o (mod_init=8B) calls weak elden_backlight_power_off_for_halt() BEFORE
       elden_ufs_queue_halt() + PSCI SYSTEM_OFF (0x84000008). BacklightRuntime.late.o (mod_init=0)
       blanks AW99706 (reg 0x0d bit 7 cleared, brightness 0) and skips restoreOriginal() on halt while
       keeping fastboot stop restoreConfirmed=1 completely intact.
  4. Kernel libEldenPcie.a (from H28, 0-UBSAN, 0 FP/SIMD, mod_init=0):
     - G6-2: Station.o + EldenWifiNet17.late.o Wi-Fi toggle OFF->ON auto-rejoin + saved RSN/auth.
  5. Kernel libShengUfs.a (0-UBSAN, 0 FP/SIMD, exact mod_init preserved):
     - G6-8: EldenSdamRecovery.inc adds Daily Mode (state=5, DEADLINE_DISABLED) when elden-autoreturn
       is omitted, returning 86400s from elden_recovery_deadline_remaining() so EldenPcie/CPU/PMIC/
       Thermal run without a 15-minute cutoff while keeping USB RPC fastboot return + manual shutdown!
  6. Kernel libEldenPen.a (0-UBSAN, 0 FP/SIMD, mod_init=0):
     - G6-9: EldenPenSingleSink.o reads both side-button bits (58|62), emits Secondary Barrel bit 5
       in elden_pen_unpack_flags(), and adds 1-shot ELDEN_PEN first-coord / first-btn telemetry.
  7. Images (4x AVB-signed 1738713600/0/3, elden-audio=0 preserved, boot-args <= 1023 B):
     - boot-signed-h28b-110g-120hz-pen.img       (120 Hz + Pen, Daily Mode — no 900s cutoff)
     - boot-signed-h28b-110g-144hz-pen.img       (144 Hz + Pen, Daily Mode — G6-10 1039us VBlank!)
     - boot-signed-h28b-110g-165hz-full.img      (165 Hz gaming/touch, Daily Mode)
     - boot-signed-h28b-110g-120hz-pixreg-bench.img (120 Hz CI/bench with elden-autoreturn=900 + bench=1)
"""
import gzip
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
MAIN_REPO = pathlib.Path('/mnt/d/Desktop/Git/UniXNU_elden')
PEN_PATCH_DIR = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/antigravity_work/wave38-patches/01-apple-pencil-mode')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
    str(PEN_PATCH_DIR),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6, CLEAN_BT_BASE, BASE_NATIVE,
    MACRO_PREFIX_FLAGS, patch_vfs_overlay,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
import NativeHidInputPen80B

LLVM_NM = LLVM_BIN / 'llvm-nm'
LLVM_OBJCOPY = LLVM_BIN / 'llvm-objcopy'

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h28b-110g')
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H24_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h24-110g')
H28_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h28-110g')
W52S5B_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave52s5b')
W52S9_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave52s9-s16')
H27_OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h27-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h28b-110g')
INPUTS = pathlib.Path('/root/elden-r86-inputs')
REPO_WSL = pathlib.Path('/root/elden-r86-work/UniXNU_elden')

W51S30B_BIN = OUT / 'w51s30b/NativeAdrenoMetalV2_w51s30b.bundle/NativeAdrenoMetalV2'
W51S30B_CR = OUT / 'w51s30b/NativeAdrenoMetalV2_w51s30b.bundle/_CodeSignature/CodeResources'
W51S30B_SUMMARY = OUT / 'w51s30b/summary.json'

H27_IMG = H27_OUT / 'boot-signed-h27-110g-120hz-pen.img'
H27_BENCH_IMG = H27_OUT / 'boot-signed-h27-110g-120hz-pixreg-bench.img'
H27_MANIFEST = json.loads((H27_OUT / 'manifest-h27-110g.json').read_text('utf-8'))

OLD_METAL_CDHASH = bytes.fromhex(H27_MANIFEST['metal_cdhash'])
S30B_META = json.loads(W51S30B_SUMMARY.read_text('utf-8'))
NEW_METAL_CDHASH = bytes.fromhex(S30B_META['cdhash'])
assert len(OLD_METAL_CDHASH) == 20 and len(NEW_METAL_CDHASH) == 20 and OLD_METAL_CDHASH != NEW_METAL_CDHASH

for req in (
    W51S30B_BIN, W51S30B_CR, H27_IMG, H27_BENCH_IMG,
    H28_WORK / 'libNativeLegacyDisplay.late.a',
    H28_WORK / 'pcie_ar/libEldenPcie.a',
    H28_WORK / 'link_cmd.json',
    H24_WORK / 'ufs_ar/libShengUfs.a',
    H24_WORK / 'ShengUfs.o',
    W52S5B_WORK / 'backlight/libEldenBacklight.a',
    W52S5B_WORK / 'backlight/gen/BacklightRuntime.cpp',
    W52S9_WORK / 'pen_ar/libEldenPen.a',
    MAIN_REPO / 'drivers/EldenRtc/upstream/ArmDTPlatform.cpp',
    MAIN_REPO / 'scripts/driver-patches/EldenSdamRecovery.inc',
    MAIN_REPO / 'drivers/EldenPen/EldenPenSingleSink.cpp',
    MAIN_REPO / 'drivers/EldenPen/EldenPenSingleSink.h',
):
    assert req.is_file(), f'Missing required input: {req}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)

env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"


def strip_ubsan_and_fp(cmd: list[str]) -> list[str]:
    out = []
    i = 0
    while i < len(cmd):
        a = cmd[i]
        if a.startswith('-fsanitize') or a.startswith('-fno-sanitize'):
            i += 1
            continue
        if a == '-target-feature' and i + 1 < len(cmd) and cmd[i + 1] in ('+fp-armv8', '+neon'):
            i += 2
            continue
        out.append(a)
        i += 1
    return out


def rep_once(src: str, old: str, new: str, label: str) -> str:
    n = src.count(old)
    assert n == 1, f'[{label}] expected 1 match, found {n}'
    return src.replace(old, new, 1)


ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_cwd = CLEAN_BT_BASE / 'units/working/EldenDisplayGlue'
if not disp_cwd.exists():
    disp_cwd = WORK

# ---------------------------------------------------------------------------
# 1. libNativeLegacyDisplay.late.a:
#    - Keep H28 EldenHidGlue.o (G6-4)
#    - Rebuild NativeLegacyDisplay.late.o (G6-1 4th ring probe W51S30-ROT_FLIP)
#    - Rebuild NativeHidInput.late.o (G6-9 Fix 9A/9B/9C/9D)
# ---------------------------------------------------------------------------
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
disp_src = (AGY_WT / 'profiles/v104-display-cache/sources/NativeLegacyDisplay.cpp').read_text('utf-8')
assert 'elden-fence-strict' in disp_src and 'sheng_display_standby_wait_awake' in disp_src
disp_src = rep_once(
    disp_src,
    '            ++fenceReportCount;\n'
    '            if(fenceReportCount==1 || fenceReportCount==4 || fenceReportCount==8 ||\n'
    '               fenceReportCount==16 || fenceReportCount==32 || fenceReportCount==64 ||\n'
    '               fenceReportCount==256 || fenceReportCount==1024 || fenceReportCount==4096) {\n'
    '                logFenceStats("frame");\n'
    '                logPllStats("frame");\n'
    '            }',
    '            ++fenceReportCount;\n'
    '            if(fenceReportCount==1 || fenceReportCount==4 || fenceReportCount==16 ||\n'
    '               fenceReportCount==64 || (fenceReportCount&511u)==0u) {\n'
    '                IOLog("\\nW51S30-ROT_FLIP frame=%u pa=%llx flags=0x%x surf=%u/%u glob=%u/%u strict=%u\\n",\n'
    '                    fenceReportCount,(unsigned long long)firstPa,(unsigned)e1Flags,\n'
    '                    e1SurfTarget[0],sfi.ring_done[0],fenceTarget,retired,strictFence);\n'
    '            }\n'
    '            if(fenceReportCount==1 || fenceReportCount==4 || fenceReportCount==8 ||\n'
    '               fenceReportCount==16 || fenceReportCount==32 || fenceReportCount==64 ||\n'
    '               fenceReportCount==256 || fenceReportCount==1024 || fenceReportCount==4096) {\n'
    '                logFenceStats("frame");\n'
    '                logPllStats("frame");\n'
    '            }',
    'NativeLegacyDisplay W51S30-ROT_FLIP 4th ring probe',
)
disp_cpp = WORK / 'NativeLegacyDisplay.cpp'
disp_cpp.write_text(disp_src, encoding='utf-8')

dcmd = strip_ubsan_and_fp(list(nres[str(disp_idx)]['command']))
dov = json.loads((H18C / 'disp-compile-h18c.overlay.json').read_text('utf-8'))
wt_abi = AGY_WT / 'profiles/v91/native-build/extra/c03770f68027/OriginalLegacyFramebufferABI.h'
patch_vfs_overlay(dov, {'NativeLegacyDisplay.cpp': str(disp_cpp), 'OriginalLegacyFramebufferABI.h': str(wt_abi)})
dov_p = WORK / 'disp-h28b.overlay.json'
dov_p.write_text(json.dumps(dov), encoding='utf-8')
dcmd[dcmd.index('-ivfsoverlay') + 1] = str(dov_p)
raw_disp = WORK / 'NativeLegacyDisplay.raw.o'
dcmd[dcmd.index('-o') + 1] = str(raw_disp)
ins_d = dcmd.index('-cc1') + 1
dcmd = dcmd[:ins_d] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(AGY_WT / 'profiles/v91/native-build/extra/c03770f68027'),
    '-I', str(AGY_WT / 'profiles/v104-display-cache/sources'),
    '-I', str(AGY_WT / 'profiles/v95-fbwc-pairs/sources'),
    '-I', str(AGY_WT / 'drivers/EldenDisplay'),
    '-I', str(AGY_WT / 'drivers/EldenFramebuffer'),
    '-I', str(AGY_WT / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/units-failed-mdarwin2/working/EldenDisplayGlue',
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + dcmd[ins_d:]
run(dcmd, 'disp-compile-h28b', WORK, cwd=WORK, env=env)
assert_zero_fp_simd_obj(raw_disp, 'NativeLegacyDisplay.raw.o')
late_disp = WORK / 'NativeLegacyDisplay.late.o'
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp',
    str(raw_disp), str(late_disp),
], 'disp-late-h28b', WORK)
assert mod_init_size(late_disp) == 0
assert b'W51S30-ROT_FLIP' in late_disp.read_bytes()

# 1b. NativeHidInput.late.o (G6-9 Fix 9A/9B/9C/9D + H26 S19 MOBA landscape edge opt-in)
active_hid_src = AGY_WT / 'profiles/gui-build/sources/a09dd7056f4855b4/NativeHidInput.cpp'
hid_text = NativeHidInputPen80B.derive_single_digitizer_hid_80b(active_hid_src.read_text('utf-8'))
hid_text = rep_once(
    hid_text,
    'static const int32_t kEdgeX=48*65536/1904,kEdgeY=48*65536/3040;',
    'static const int32_t kEdgeX=48*65536/1904,kEdgeY=48*65536/3040;\n'
    '// H26 (Wave 52-S19, opt-in elden-touch-landscape-edge=1, default 0): active thresholds in IOFixed.\n'
    'static int32_t activeEdgeX=kEdgeX,activeEdgeY=kEdgeY;',
    'NativeHidInput.cpp S19 activeEdge decl',
)
hid_text = rep_once(
    hid_text,
    'fromEdge[index]=x<kEdgeX || x>65536-kEdgeX || y<kEdgeY || y>65536-kEdgeY;',
    'fromEdge[index]=x<activeEdgeX || x>65536-activeEdgeX || y<activeEdgeY || y>65536-activeEdgeY;',
    'NativeHidInput.cpp S19 activeEdge compare',
)
hid_text = rep_once(
    hid_text,
    '    memcpy(copy,table,kSlots*sizeof(uintptr_t));\n    originalDispatch=copy[kDispatch];',
    '    memcpy(copy,table,kSlots*sizeof(uintptr_t));\n'
    '    unsigned landscapeEdge=0;\n'
    '    if(PE_parse_boot_argn("elden-touch-landscape-edge",&landscapeEdge,sizeof(landscapeEdge)) && landscapeEdge==1) {\n'
    '        unsigned rot=0;\n'
    '        if(!PE_parse_boot_argn("sheng-fb-rotate",&rot,sizeof(rot)))PE_parse_boot_argn("sfr",&rot,sizeof(rot));\n'
    '        rot&=3u;\n'
    '        if(rot==1u || rot==3u){activeEdgeX=kEdgeY;activeEdgeY=kEdgeX;}\n'
    '        else{activeEdgeX=kEdgeX;activeEdgeY=kEdgeY;}\n'
    '    } else {\n'
    '        activeEdgeX=kEdgeX;activeEdgeY=kEdgeY;\n'
    '    }\n'
    '    originalDispatch=copy[kDispatch];',
    'NativeHidInput.cpp S19 landscape edge boot-arg',
)
for m in ('0x09,0x5a', 'oldOrient!=0u && oldOrient!=2u', 'DisplayIntegrated', 'ELDEN_PEN_HID first-stylus', 'elden-touch-landscape-edge'):
    assert m in hid_text, f'Missing G6-9/H26 marker in derived NativeHidInput.cpp: {m}'
new_hid_src = WORK / 'NativeHidInput.cpp'
new_hid_src.write_text(hid_text, encoding='utf-8')
hid_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeHidInput.cpp'))
hcmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in hcmd:
    hvi = hcmd.index('-ivfsoverlay') + 1
    hov = json.loads(pathlib.Path(hcmd[hvi]).read_text('utf-8'))
    hov['fallthrough'] = True
    hov_p = WORK / 'NativeHidInput.overlay.json'
    hov_p.write_text(json.dumps(hov), encoding='utf-8')
    hcmd[hvi] = str(hov_p)
old_hsrc = next(x for x in hcmd if x.endswith('/NativeHidInput.cpp'))
hcmd[hcmd.index(old_hsrc)] = str(new_hid_src)
raw_hid = WORK / 'NativeHidInput.raw.o'
late_hid = WORK / 'NativeHidInput.late.o'
hcmd[hcmd.index('-o') + 1] = str(raw_hid)
ins_h = hcmd.index('-cc1') + 1
hcmd = hcmd[:ins_h] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + hcmd[ins_h:]
run(hcmd, 'hid-compile-h28b', WORK, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeHidInput.cpp',
    str(raw_hid), str(late_hid),
], 'hid-late-h28b', WORK)
assert mod_init_size(late_hid) == 0
assert_zero_fp_simd_obj(late_hid, 'NativeHidInput.late.o')
assert b'ELDEN_PEN_HID first-stylus' in late_hid.read_bytes() and b'DisplayIntegrated' in late_hid.read_bytes()

disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H28_WORK / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(late_disp), str(late_hid)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] 1/5 libNativeLegacyDisplay.late.a rebuilt (W51S30-ROT_FLIP + G6-4 + G6-9 HID, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 2. libArmDTPlatform.a (G6-3 PSCI SYSTEM_OFF + elden_backlight_power_off_for_halt)
# ---------------------------------------------------------------------------
ap_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/ArmDTPlatform.cpp'))
ap_src = MAIN_REPO / 'drivers/EldenRtc/upstream/ArmDTPlatform.cpp'
ap_cmd = strip_ubsan_and_fp(list(nres[str(ap_idx)]['command']))
if '-ivfsoverlay' in ap_cmd:
    vi = ap_cmd.index('-ivfsoverlay') + 1
    ov = json.loads(pathlib.Path(ap_cmd[vi]).read_text('utf-8'))
    ov['fallthrough'] = True
    ov_p = WORK / 'ArmDTPlatform.overlay.json'
    ov_p.write_text(json.dumps(ov), encoding='utf-8')
    ap_cmd[vi] = str(ov_p)
old_ap = next(x for x in ap_cmd if x.endswith('/ArmDTPlatform.cpp'))
ap_cmd[ap_cmd.index(old_ap)] = str(ap_src)
new_ap_obj = WORK / 'ArmDTPlatform.o'
ap_cmd[ap_cmd.index('-o') + 1] = str(new_ap_obj)
ins_ap = ap_cmd.index('-cc1') + 1
ap_cmd = ap_cmd[:ins_ap] + [
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + ap_cmd[ins_ap:]
ap_cwd = BASE_NATIVE / 'build/project/records/cpu-guard-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'
run(ap_cmd, 'armdt-compile-h28b', WORK, cwd=ap_cwd, env=env)
assert mod_init_size(new_ap_obj) == 8, f'Expected mod_init=8 in ArmDTPlatform.o, got {mod_init_size(new_ap_obj)}'
assert_zero_fp_simd_obj(new_ap_obj, 'ArmDTPlatform.o')
ap_nm = subprocess.check_output([str(LLVM_NM), str(new_ap_obj)], text=True)
assert 'U _elden_backlight_power_off_for_halt' in ap_nm
plat_ar_dir = WORK / 'platform_ar'
plat_ar_dir.mkdir()
shutil.copy2(new_ap_obj, plat_ar_dir / 'ArmDTPlatform.o')
new_plat_ar = plat_ar_dir / 'libArmDTPlatform.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_plat_ar), 'ArmDTPlatform.o'], 'armdt-ar-h28b', WORK, cwd=plat_ar_dir)
print('[PASS] 2/5 libArmDTPlatform.a rebuilt (G6-3 halt backlight hook + PSCI SYSTEM_OFF, 0 FP/SIMD, mod_init=8B)', flush=True)

# ---------------------------------------------------------------------------
# 3. libEldenBacklight.a (G6-3 elden_backlight_power_off_for_halt)
# ---------------------------------------------------------------------------
bl_dir = WORK / 'backlight'
bl_gen = bl_dir / 'gen'
shutil.copytree(W52S5B_WORK / 'backlight/gen', bl_gen)
bl_cpp_path = bl_gen / 'BacklightRuntime.cpp'
bl_src = bl_cpp_path.read_text('utf-8')
bl_src = rep_once(
    bl_src,
    'static volatile unsigned restoreConfirmed=1;',
    'static volatile unsigned restoreConfirmed=1;\n'
    'static volatile unsigned gHaltBlank=0;',
    'BacklightRuntime gHaltBlank',
)
bl_src = rep_once(
    bl_src,
    'struct Context {',
    'struct Context;\n'
    'static Context *volatile gActiveBlContext=nullptr;\n'
    'struct Context {',
    'BacklightRuntime gActiveBlContext',
)
bl_src = rep_once(
    bl_src,
    'static int restoreOriginal(Context *c){\n'
    '    if(!c->originalValid||(__atomic_load_n(&restoreConfirmed,__ATOMIC_ACQUIRE)&&c->chip.level==c->original))return 0;',
    'static int restoreOriginal(Context *c){\n'
    '    if(__atomic_load_n(&gHaltBlank,__ATOMIC_ACQUIRE))return 0;\n'
    '    if(!c->originalValid||(__atomic_load_n(&restoreConfirmed,__ATOMIC_ACQUIRE)&&c->chip.level==c->original))return 0;',
    'BacklightRuntime skip restoreOriginal on halt',
)
bl_src = rep_once(
    bl_src,
    'static void dispose(Context *c){\n'
    '    int rc=shared_bus_release(c);',
    'static void dispose(Context *c){\n'
    '    Context *expected=c;\n'
    '    __atomic_compare_exchange_n(&gActiveBlContext,&expected,nullptr,false,__ATOMIC_ACQ_REL,__ATOMIC_RELAXED);\n'
    '    int rc=shared_bus_release(c);',
    'BacklightRuntime clear gActiveBlContext on dispose',
)
bl_src = rep_once(
    bl_src,
    '    if(!rc){c->original=c->chip.level;c->originalValid=true;}',
    '    if(!rc){c->original=c->chip.level;c->originalValid=true;__atomic_store_n(&gActiveBlContext,c,__ATOMIC_RELEASE);}',
    'BacklightRuntime publish gActiveBlContext',
)
bl_src = rep_once(
    bl_src,
    'extern "C" int elden_backlight_request_stop(void){',
    'extern "C" void elden_backlight_power_off_for_halt(void){\n'
    '    __atomic_store_n(&gHaltBlank,1u,__ATOMIC_RELEASE);\n'
    '    Context *c=__atomic_load_n(&gActiveBlContext,__ATOMIC_ACQUIRE);\n'
    '    if(!c||c->platform.quarantined)return;\n'
    '    int fb=elden_aw99706_force_blank(&c->chip);\n'
    '    unsigned reg0d=(unsigned)(c->chip.led_config|(c->chip.enabled?0x80u:0u));\n'
    '    report("\\nELDEN_BACKLIGHT halt-power-off rc=%d level=%u reg0d=%02x\\n",fb,c->chip.level,reg0d);\n'
    '}\n'
    'extern "C" int elden_backlight_request_stop(void){',
    'BacklightRuntime export elden_backlight_power_off_for_halt',
)
bl_cpp_path.write_text(bl_src, encoding='utf-8')

bl_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in bl_cmd:
    bvi = bl_cmd.index('-ivfsoverlay') + 1
    bov = json.loads(pathlib.Path(bl_cmd[bvi]).read_text('utf-8'))
    bov['fallthrough'] = True
    bov_p = bl_dir / 'BacklightRuntime.overlay.json'
    bov_p.write_text(json.dumps(bov), encoding='utf-8')
    bl_cmd[bvi] = str(bov_p)
old_bsrc = next(x for x in bl_cmd if x.endswith('/NativeHidInput.cpp'))
bl_cmd[bl_cmd.index(old_bsrc)] = str(bl_cpp_path)
bl_raw_o = bl_dir / 'BacklightRuntime.raw.o'
bl_late_o = bl_dir / 'BacklightRuntime.late.o'
bl_cmd[bl_cmd.index('-o') + 1] = str(bl_raw_o)
ins_b = bl_cmd.index('-cc1') + 1
bl_incs = [
    bl_gen,
    AGY_WT / 'drivers/EldenBacklight',
    AGY_WT / 'profiles/v91/sources/backlight',
    AGY_WT / 'profiles/v91/sources/backlight-generated',
    AGY_WT / 'drivers/EldenPmicGlink',
    AGY_WT / 'drivers/EldenCamera',
    AGY_WT / 'package',
    AGY_WT / 'soc/sm8750/include',
]
bl_inc_flags = []
for inc in bl_incs:
    bl_inc_flags += ['-I', str(inc)]
bl_cmd = bl_cmd[:ins_b] + bl_inc_flags + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + bl_cmd[ins_b:]
run(bl_cmd, 'bl-compile-h28b', bl_dir, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_BacklightRuntime.cpp',
    str(bl_raw_o), str(bl_late_o),
], 'bl-late-h28b', bl_dir)
assert mod_init_size(bl_late_o) == 0
assert_zero_fp_simd_obj(bl_late_o, 'BacklightRuntime.late.o')
bl_nm = subprocess.check_output([str(LLVM_NM), '-g', str(bl_late_o)], text=True)
assert 'T _elden_backlight_power_off_for_halt' in bl_nm
assert b'ELDEN_BACKLIGHT halt-power-off' in bl_late_o.read_bytes()
bl_ar_dir = bl_dir / 'ar'
bl_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(W52S5B_WORK / 'backlight/libEldenBacklight.a')], 'bl-extract-h28b', bl_dir, cwd=bl_ar_dir)
shutil.copy2(bl_late_o, bl_ar_dir / 'BacklightRuntime.late.o')
bl_members = sorted(p.name for p in bl_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_bl_ar = bl_dir / 'libEldenBacklight.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_bl_ar), *bl_members], 'bl-ar-h28b', bl_dir, cwd=bl_ar_dir)
print('[PASS] 3/5 libEldenBacklight.a rebuilt (G6-3 halt-power-off AW99706 blank, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 4. libShengUfs.a (G6-8 Daily Mode state=5 DEADLINE_DISABLED + H24 PR#18)
# ---------------------------------------------------------------------------
ufs_src_dir = WORK / 'ufs_src'
shutil.copytree(H24_WORK / 'ufs_src', ufs_src_dir)
sdam_p = ufs_src_dir / 'EldenSdamRecovery.inc'
sdam_txt = sdam_p.read_text('utf-8')
assert sdam_txt.count('118111600640ULL') >= 2
sdam_txt = rep_once(
    sdam_txt,
    'extern "C" unsigned elden_recovery_deadline_remaining(void){\n'
    '  if(__atomic_load_n(&gEldenDeadline.state,__ATOMIC_ACQUIRE)!=1||!eldenDeadlineDataReady()||\n'
    '     __atomic_load_n(&gEldenRpcState,__ATOMIC_ACQUIRE)!=0)return 0;\n'
    '  uint64_t now=eldenDeadlineCounter();return now<gEldenDeadline.expires?(unsigned)((gEldenDeadline.expires-now)/19200000ULL):0;\n'
    '}',
    'extern "C" unsigned elden_recovery_deadline_remaining(void){\n'
    '  const unsigned st=__atomic_load_n(&gEldenDeadline.state,__ATOMIC_ACQUIRE);\n'
    '  if(!eldenDeadlineDataReady()||__atomic_load_n(&gEldenRpcState,__ATOMIC_ACQUIRE)!=0)return 0;\n'
    '  if(st==5u)return 86400u;\n'
    '  if(st!=1u)return 0;\n'
    '  uint64_t now=eldenDeadlineCounter();return now<gEldenDeadline.expires?(unsigned)((gEldenDeadline.expires-now)/19200000ULL):0;\n'
    '}',
    'EldenSdamRecovery.inc G6-8 deadline_remaining state==5',
)
sdam_txt = rep_once(
    sdam_txt,
    '  if(!seconds)return;\n'
    '  if(seconds<90||seconds>3600){eldenSdamLog("\\nELDEN_RECOVERY DEADLINE_REFUSED: seconds outside 90..3600\\n");return;}',
    '  if(!seconds){\n'
    '    gEldenDeadline.processor=current_processor();\n'
    '    gEldenDeadline.expires=0;\n'
    '    __atomic_store_n(&gEldenDeadline.state,5u,__ATOMIC_RELEASE);\n'
    '    char line[160];snprintf(line,sizeof(line),"\\nELDEN_RECOVERY DEADLINE_DISABLED session=%s mode=daily; USB RPC + manual shutdown active\\n",gEldenSdam.session);eldenSdamLog(line);\n'
    '    return;\n'
    '  }\n'
    '  if(seconds<90||seconds>3600){eldenSdamLog("\\nELDEN_RECOVERY DEADLINE_REFUSED: seconds outside 90..3600\\n");return;}',
    'EldenSdamRecovery.inc G6-8 Daily Mode state==5 + processor',
)
sdam_txt = rep_once(
    sdam_txt,
    '  if(smp||gEldenDeadline.state!=1||!elden_recovery_armed())return;',
    '  if(smp||(gEldenDeadline.state!=1&&gEldenDeadline.state!=5)||!elden_recovery_armed())return;',
    'EldenSdamRecovery.inc G6-8 vdog allow state==5',
)
sdam_txt = rep_once(
    sdam_txt,
    '  if(smp!=1||self!=1||cpus<2||cpus>8||gEldenDeadline.state!=1||!elden_recovery_armed())return;',
    '  if(smp!=1||self!=1||cpus<2||cpus>8||(gEldenDeadline.state!=1&&gEldenDeadline.state!=5)||!elden_recovery_armed())return;',
    'EldenSdamRecovery.inc G6-8 smpGuard allow state==5',
)
sdam_p.write_text(sdam_txt, encoding='utf-8')

ufs_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeUfs.cpp'))
ufs_cmd = strip_ubsan_and_fp(list(nres[str(ufs_idx)]['command']))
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
    '-I', str(REPO_WSL / 'scripts/driver-patches'),
    '-I', str(REPO_WSL / 'drivers'),
    '-I', str(REPO_WSL / 'package'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + ufs_cmd[ins_ufs:]
ufs_cwd = CLEAN_BT_BASE / 'units/working/ShengUfs'
if not ufs_cwd.exists():
    ufs_cwd = WORK
run(ufs_cmd, 'shengufs-compile-h28b', WORK, cwd=ufs_cwd, env=env)
assert_zero_fp_simd_obj(new_ufs_obj, 'ShengUfs.o')
assert mod_init_size(new_ufs_obj) == mod_init_size(H24_WORK / 'ShengUfs.o')
ufs_b = new_ufs_obj.read_bytes()
assert b'ELDEN_RECOVERY DEADLINE_DISABLED' in ufs_b and b'elden-ufs-readv' in ufs_b
ufs_ar_dir = WORK / 'ufs_ar'
ufs_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H24_WORK / 'ufs_ar/libShengUfs.a')], 'ufs-extract-h28b', WORK, cwd=ufs_ar_dir)
shutil.copy2(new_ufs_obj, ufs_ar_dir / 'ShengUfs.o')
ufs_members = sorted(p.name for p in ufs_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_ufs_ar = ufs_ar_dir / 'libShengUfs.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_ufs_ar), *ufs_members], 'ufs-ar-h28b', WORK, cwd=ufs_ar_dir)
print('[PASS] 4/5 libShengUfs.a rebuilt (G6-8 Daily Mode DEADLINE_DISABLED + H24 PR#18, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 5. libEldenPen.a (G6-9 EldenPenSingleSink.o: dual-button + sec barrel + 1-shot telemetry)
# ---------------------------------------------------------------------------
pen_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in pen_cmd:
    pvi = pen_cmd.index('-ivfsoverlay') + 1
    pov = json.loads(pathlib.Path(pen_cmd[pvi]).read_text('utf-8'))
    pov['fallthrough'] = True
    pov_p = WORK / 'EldenPenSingleSink.overlay.json'
    pov_p.write_text(json.dumps(pov), encoding='utf-8')
    pen_cmd[pvi] = str(pov_p)
old_psrc = next(x for x in pen_cmd if x.endswith('/NativeHidInput.cpp'))
pen_cmd[pen_cmd.index(old_psrc)] = str(MAIN_REPO / 'drivers/EldenPen/EldenPenSingleSink.cpp')
new_pen_obj = WORK / 'EldenPenSingleSink.o'
pen_cmd[pen_cmd.index('-o') + 1] = str(new_pen_obj)
ins_p = pen_cmd.index('-cc1') + 1
pen_cmd = pen_cmd[:ins_p] + [
    '-I', str(MAIN_REPO / 'drivers/EldenPen'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + pen_cmd[ins_p:]
run(pen_cmd, 'pen-compile-h28b', WORK, cwd=disp_cwd, env=env)
assert mod_init_size(new_pen_obj) == 0
assert_zero_fp_simd_obj(new_pen_obj, 'EldenPenSingleSink.o')
pen_b = new_pen_obj.read_bytes()
assert b'ELDEN_PEN first-coord' in pen_b and b'ELDEN_PEN first-btn' in pen_b
pen_ar_dir = WORK / 'pen_ar'
pen_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(W52S9_WORK / 'pen_ar/libEldenPen.a')], 'pen-extract-h28b', WORK, cwd=pen_ar_dir)
shutil.copy2(new_pen_obj, pen_ar_dir / 'EldenPenSingleSink.o')
pen_members = sorted(p.name for p in pen_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_pen_ar = pen_ar_dir / 'libEldenPen.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_pen_ar), *pen_members], 'pen-ar-h28b', WORK, cwd=pen_ar_dir)
print('[PASS] 5/5 libEldenPen.a rebuilt (G6-9 dual-button + sec barrel + telemetry, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 6. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
lc = json.loads((H28_WORK / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'disp': False, 'plat': False, 'bl': False, 'ufs': False, 'pen': False}
for a in lc:
    if skip_next:
        skip_next = False
        continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]
        skip_next = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}')
        swaps['disp'] = True
    elif 'libArmDTPlatform.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_plat_ar}')
        swaps['plat'] = True
    elif 'libEldenBacklight.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_bl_ar}')
        swaps['bl'] = True
    elif 'libShengUfs.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_ufs_ar}')
        swaps['ufs'] = True
    elif 'libEldenPen.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_pen_ar}')
        swaps['pen'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing link swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h28b-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824, f'Expected native.macho mod_init=824, got {mod_init_size(native_macho)}'
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in (
    'ELDEN_GPU_IOCOHER pass=1',
    'elden-gpu-dcvs-coldwake',
    'late-attach KEV_DL_IF_ATTACHED',
    'locationd-state-fix',
    'elden-ufs-readv',
    '.elden_ls_reseed_h26',
    'ELDEN_APPREGD_LAUNCH',
    'elden-touch-landscape-edge',
    'ELDEN_HID boot-auto-wake',
    'ELDEN_PLATFORM PE_halt_restart armed',
    'PSCI SYSTEM_OFF (0x84000008)',
    'ELDEN_BACKLIGHT halt-power-off',
    'ELDEN_RECOVERY DEADLINE_DISABLED',
    'station power off: rejoin armed',
    'W51S30-ROT_FLIP',
    'ELDEN_PEN first-coord',
    'ELDEN_PEN first-btn',
    'ELDEN_PEN_HID first-stylus',
):
    assert tok in nm_strings, f'Missing string in native.macho: {tok}'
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
run(pre, 'prelink-h28b-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h28b-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 7. Repack NGPUADD2 & TrustCache (W51-S30b) & AVB-sign 4 images
# ---------------------------------------------------------------------------
def extract_fat(img_path: pathlib.Path):
    raw = img_path.read_bytes()
    ks = struct.unpack_from('<I', raw, 8)[0]
    decomp = gzip.decompress(raw[4096:4096 + ks])
    fat_off = decomp.find(b'ELDENRAM   ') - 43
    return raw, decomp, fat_off, Fat(decomp[fat_off:])


h27_raw, decomp_prod, fat_off, fat_prod = extract_fat(H27_IMG)
_, _, _, fat_bench = extract_fat(H27_BENCH_IMG)

adt_b = fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.adt')
loader_b = fat_prod.read('EFI/BOOT/BOOTAA64.EFI')
data_b = fat_prod.read('EFI/UniXNU/Payloads/data.packed')
shim_b = decomp_prod[:0x1000]
uefi_b = decomp_prod[0x1000:fat_off]

w51s30b_bytes = W51S30B_BIN.read_bytes()
w51s30b_cr_bytes = W51S30B_CR.read_bytes()
assert hashlib.sha256(w51s30b_bytes).hexdigest() == S30B_META['sha256']


def swap_metal_in_gpuaddon(gpu_b: bytes) -> bytes:
    assert gpu_b[:8] == b'NGPUADD2'
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s30b_bytes, 9); rs = len(w51s30b_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s30b_cr_bytes, 9); rs = len(w51s30b_cr_bytes); replaced_cr = True
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)


def swap_metal_in_tc(tc_b: bytes) -> bytes:
    assert tc_b.count(OLD_METAL_CDHASH) == 1
    out_tc = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    assert NEW_METAL_CDHASH in out_tc and OLD_METAL_CDHASH not in out_tc
    return out_tc


gpu_prod = swap_metal_in_gpuaddon(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'))
tc_prod = swap_metal_in_tc(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))
gpu_bench = swap_metal_in_gpuaddon(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'))
tc_bench = swap_metal_in_tc(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))

base_toml = fat_prod.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
base_tpl = re.sub(r'elden-debug-session=[0-9a-f]{16}', 'elden-debug-session=@SESSION@', base_toml)
m_args = re.search(r'id = "xnu".*?args = "([^"]+)"', base_tpl, re.S)
assert m_args, 'Failed to parse xnu args from H27 unixnu.toml'
old_args = m_args.group(1)

stock_boot = INPUTS / 'signing/stock-boot.img'
avbtool = [sys.executable, str(INPUTS / 'signing/avbtool.py')]
avb_key = INPUTS / 'signing/signing-key.pem'
stock_meta = avb_metadata(stock_boot)
prop_args = []
for pk, pv in stock_meta['props'].items():
    prop_args += ['--prop', f'{pk}:{pv}']


def strip_token(args_s: str, tok: str) -> str:
    parts = [p for p in args_s.split() if p != tok]
    return ' '.join(parts)


def make_img(name: str, new_args: str, tc_blob: bytes, gpu_blob: bytes):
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
    hdr = bytearray(h27_raw[:4096])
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
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'args': new_args, 'fat_free_bytes': free_b}


assert 'elden-dpu-hz=120' in old_args and 'elden-autoreturn=900' in old_args
daily_base = strip_token(old_args, 'elden-autoreturn=900')
assert 'elden-autoreturn' not in daily_base

args_120_daily = daily_base
args_144_daily = daily_base.replace('elden-dpu-hz=120', 'elden-dpu-hz=144')
if 'elden-mm0-vote=1' not in args_144_daily:
    args_144_daily += ' elden-mm0-vote=1'
args_165_daily = daily_base.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
if 'elden-mm0-vote=1' not in args_165_daily:
    args_165_daily += ' elden-mm0-vote=1'
args_bench = old_args + ' elden-gpu-bench=1'

manifest = {
    'wave': 'H28b-110g',
    'kernel_source': 'H28b-110g (Prelink 30/30, mod_init=824B, 0 FP/SIMD, 0-UBSAN: G6-1..G6-10 Complete)',
    'metal_bundle': 'W51-S30b',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'metal_sha256': S30B_META['sha256'],
    'launchd_cdhash': H27_MANIFEST['launchd_cdhash'],
    'appregd_cdhash': H27_MANIFEST['appregd_cdhash'],
    'bench_bin': H27_MANIFEST['bench_bin'],
    'bench_cdhash': H27_MANIFEST['bench_cdhash'],
    'images': [
        make_img('boot-signed-h28b-110g-120hz-pen.img', args_120_daily, tc_prod, gpu_prod),
        make_img('boot-signed-h28b-110g-144hz-pen.img', args_144_daily, tc_prod, gpu_prod),
        make_img('boot-signed-h28b-110g-165hz-full.img', args_165_daily, tc_prod, gpu_prod),
        make_img('boot-signed-h28b-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h28b-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H28b-110g (Goal 6 Enhanced Complete) build, Prelink 30/30, NGPUADD2/TrustCache repack & 4x AVB signing complete!', flush=True)
