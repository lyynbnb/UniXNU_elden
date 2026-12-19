#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S30 + elden-appregd H26 + bench-s29),
and AVB-sign [H28]-110g (Goal 6 Enhanced: W51-S30 Rotation State-Machine + G6-2 Wi-Fi Toggle
OFF->ON Auto-Rejoin + G6-3 Clean PSCI SYSTEM_OFF Shutdown + G6-4 Boot Auto-Wake + G6-5/6/7/10)
in WSL Ubuntu-22.04.

Net Deltas stacked cleanly on top of silicon-verified [H27]-110g (H26b kernel + W51-S29 Metal):
  1. Userspace Metal — CiscoMac W51-S30 (CDHash=89c986d8cd2838fd7a44a7fd9b4d253d7ee89f57):
     - Tier 0 (G6-1): Eliminates landscape 90-deg stretched frame glitches:
       * Compute shader writable rotated IOSurfaces (`processCsTex` with `tw != 0`) now mark
         destination rotation dirty (covers Lock Screen / App Library / Today View MPS blur).
       * Reorders `copyFromTexture:` (all 5 branches), `_stagedTiledCopyFromTexture:`,
         `copyFromBuffer:toTexture:`, `copyFromTexture:toBuffer:`, `replaceRegion:` (rotated
         linear routed via staged blit queue), and `renderCommandEncoderWithDescriptor:` /
         `endEncoding` (mark strictly AFTER `begin_render_pass_mrt_* == NM_V2_OK`, flush
         AFTER `ssResolveCopies`) so `_sealCurrentBatchSegment` never drops rotated writeback.
       * Monotonic generation-based `RotationState` (`_rotWriteGen/_rotEncodedGen/_rotCompletedGen`)
         with deferred post-retire `IOSurfaceLock/Unlock` + seed publish after GPU fence retire.
       * Fixes `commit` `hasRotOrShadow` check after `_nmv2FlushRotationDirtyTextures`.
       * Adds 4-point compact ring probe (`W51S30-ROT BIND/WRITE/DONE/ANOMALY`).
     - G6-5: `NMV2Texture::gpuHandle` returns Tier-2 indirect `[self gpuResourceID]._impl` (PR #80).
     - G6-6: `sysmem_3d.cpp` emits computed `cl_arr_sys` (`GRAS_CL_ARRAY_SIZE`).
     - G6-7: Compact `<64B` `NIL ios_fmt` (mtlFmt/fourcc/plane) and 1-shot `GLIR init` probes.
  2. Kernel libEldenPcie.a (`Station.o` + `EldenWifiNet17.late.o`, 0-UBSAN, 0 FP/SIMD, mod_init=0):
     - G6-2: Wi-Fi UI toggle OFF->ON auto-rejoin fix:
       * `Station.cpp`: `wifi_rejoin_enabled()` defaults ON (`elden-wifi-rejoin=0` opt-out);
         tracks `last_disconnect_ms` via `cntpct_el0/cntfrq_el0` so when `wifid` sends
         `kDisassociate` immediately (<5s) before `kPower(0)`, `power_off_rejoin` stays armed.
       * `EldenWifiNet17.cpp`: preserves `gSavedAuthUpper`/`gSavedRsnIe` across power-off and
         restores them on auto-rejoin `on_connect_done(NW_RES_OK)`.
  3. Kernel libArmDTPlatform.a (`ArmDTPlatform.o`, 0-UBSAN, 0 FP/SIMD, mod_init=8 B exact):
     - G6-3: Installs `PE_halt_restart = &armdtHaltRestart` (`elden-psci-halt=0` kill-switch):
       * `kPEHaltCPU`/`kPEUPSDelayHaltCPU` -> `elden_ufs_queue_halt()` + PSCI `SYSTEM_OFF` (`0x84000008`).
       * `kPERestartCPU` -> `elden_ufs_queue_halt()` + PSCI `SYSTEM_RESET` (`0x84000009`).
       * Panic types (`4`/`7`) return `-1` so `elden-panic-delay=180` fastboot return is untouched.
  4. Kernel libNativeLegacyDisplay.late.a (`EldenHidGlue.o`, 0-UBSAN, 0 FP/SIMD, mod_init=0):
     - G6-4: Refines `btnBootAutoWakeTick()` to handle both H27 `state=3` and H26b `state=4->7`
       post-boot sleeps while preserving `gPhysButtons.logsEmitted == 0` guard (`+0 B` boot-args).
"""
import gzip, hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
MAIN_REPO = pathlib.Path('/mnt/d/Desktop/Git/UniXNU_elden')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6, CLEAN_BT_BASE, BASE_NATIVE,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat

CLANGXX = LLVM_BIN / 'clang++'
LLVM_NM = LLVM_BIN / 'llvm-nm'

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h28-110g')
H25_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h25-110g')
H26_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26-110g')
H26B_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26b-110g')
H27_OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h27-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h28-110g')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S30_BIN = OUT / 'w51s30/NativeAdrenoMetalV2_w51s30.bundle/NativeAdrenoMetalV2'
W51S30_CR = OUT / 'w51s30/NativeAdrenoMetalV2_w51s30.bundle/_CodeSignature/CodeResources'
W51S30_SUMMARY = OUT / 'w51s30/summary.json'

H27_IMG = H27_OUT / 'boot-signed-h27-110g-120hz-pen.img'
H27_BENCH_IMG = H27_OUT / 'boot-signed-h27-110g-120hz-pixreg-bench.img'
H27_MANIFEST = json.loads((H27_OUT / 'manifest-h27-110g.json').read_text('utf-8'))

OLD_METAL_CDHASH = bytes.fromhex(H27_MANIFEST['metal_cdhash'])
S30_META = json.loads(W51S30_SUMMARY.read_text('utf-8'))
NEW_METAL_CDHASH = bytes.fromhex(S30_META['cdhash'])
assert len(OLD_METAL_CDHASH) == 20 and len(NEW_METAL_CDHASH) == 20 and OLD_METAL_CDHASH != NEW_METAL_CDHASH

for req in (
    W51S30_BIN, W51S30_CR, H27_IMG, H27_BENCH_IMG,
    H26B_WORK / 'libNativeLegacyDisplay.late.a',
    H26B_WORK / 'link_cmd.json',
    H26_WORK / 'pcie_ar/libEldenPcie.a',
    H26_WORK / 'wifi_station/portable/station/Station.cpp',
    H25_WORK / 'wifi_net17/EldenWifiNet17.cpp',
    MAIN_REPO / 'drivers/EldenRtc/upstream/ArmDTPlatform.cpp',
):
    assert req.is_file(), f'Missing required input: {req}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)

env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"


def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]


def rep_once(src: str, old: str, new: str, label: str) -> str:
    n = src.count(old)
    assert n == 1, f'[{label}] expected 1 match, found {n}'
    return src.replace(old, new, 1)


ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr

# ---------------------------------------------------------------------------
# 1. libNativeLegacyDisplay.late.a -> EldenHidGlue.o (G6-4 boot-auto-wake)
# ---------------------------------------------------------------------------
hg_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/EldenHidGlue.cpp'))
hg_src = AGY_WT / 'scripts/driver-patches/EldenHidGlue.cpp'
hg_cmd = strip_ubsan(list(nres[str(hg_idx)]['command']))
if '-ivfsoverlay' in hg_cmd:
    vi = hg_cmd.index('-ivfsoverlay') + 1
    ov = json.loads(pathlib.Path(hg_cmd[vi]).read_text('utf-8'))
    ov['fallthrough'] = True
    ov_p = WORK / 'EldenHidGlue.overlay.json'
    ov_p.write_text(json.dumps(ov), encoding='utf-8')
    hg_cmd[vi] = str(ov_p)
old_src = next(x for x in hg_cmd if x.endswith('/EldenHidGlue.cpp'))
hg_cmd[hg_cmd.index(old_src)] = str(hg_src)
new_hg_obj = WORK / 'EldenHidGlue.o'
hg_cmd[hg_cmd.index('-o') + 1] = str(new_hg_obj)
ins = hg_cmd.index('-cc1') + 1
hg_cmd = hg_cmd[:ins] + [
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + hg_cmd[ins:]
disp_cwd = CLEAN_BT_BASE / 'units/working/EldenDisplayGlue'
if not disp_cwd.exists():
    disp_cwd = WORK
run(hg_cmd, 'hid-glue-compile-h28', WORK, cwd=disp_cwd, env=env)
assert mod_init_size(new_hg_obj) == 0, f'Unexpected mod_init in EldenHidGlue.o: {mod_init_size(new_hg_obj)}'
assert_zero_fp_simd_obj(new_hg_obj, 'EldenHidGlue.o')
hg_bytes = new_hg_obj.read_bytes()
for tok in (b'ELDEN_HID boot-auto-wake', b'elden-boot-wake', b'ELDEN_HID virtual-power'):
    assert tok in hg_bytes, f'Missing token in EldenHidGlue.o: {tok}'
hg_log = (WORK / 'hid-glue-compile-h28.log').read_text('utf-8', errors='replace')
for line in hg_log.splitlines():
    if 'stack frame size' in line and 'rpcTouchWorker' not in line:
        raise AssertionError(f'Unexpected stack frame warning in EldenHidGlue.o: {line}')
disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H26B_WORK / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(new_hg_obj)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print(f'[PASS] 1/3 libNativeLegacyDisplay.late.a updated (H28 G6-4 EldenHidGlue.o, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 2. libArmDTPlatform.a -> ArmDTPlatform.o (G6-3 PSCI SYSTEM_OFF / RESET)
# ---------------------------------------------------------------------------
ap_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/ArmDTPlatform.cpp'))
ap_src = MAIN_REPO / 'drivers/EldenRtc/upstream/ArmDTPlatform.cpp'
ap_cmd = strip_ubsan(list(nres[str(ap_idx)]['command']))
# Ensure scalar-only ARM64 (remove +fp-armv8/+neon from captured flags before forcing -neon/-fp-armv8)
cleaned_ap = []
i_ap = 0
while i_ap < len(ap_cmd):
    if ap_cmd[i_ap] == '-target-feature' and i_ap + 1 < len(ap_cmd) and ap_cmd[i_ap + 1] in ('+fp-armv8', '+neon'):
        i_ap += 2
        continue
    cleaned_ap.append(ap_cmd[i_ap])
    i_ap += 1
ap_cmd = cleaned_ap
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
run(ap_cmd, 'armdt-compile-h28', WORK, cwd=ap_cwd, env=env)
assert mod_init_size(new_ap_obj) == 8, f'Expected mod_init=8 in ArmDTPlatform.o, got {mod_init_size(new_ap_obj)}'
assert_zero_fp_simd_obj(new_ap_obj, 'ArmDTPlatform.o')
ap_bytes = new_ap_obj.read_bytes()
for tok in (
    b'ELDEN_PLATFORM PE_halt_restart armed',
    b'PSCI SYSTEM_OFF (0x84000008)',
    b'PSCI SYSTEM_RESET (0x84000009)',
    b'elden-psci-halt',
    b'armdt_platform_clock_register',
):
    assert tok in ap_bytes, f'Missing token in ArmDTPlatform.o: {tok}'
plat_ar_dir = WORK / 'platform_ar'
plat_ar_dir.mkdir()
shutil.copy2(new_ap_obj, plat_ar_dir / 'ArmDTPlatform.o')
new_plat_ar = plat_ar_dir / 'libArmDTPlatform.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_plat_ar), 'ArmDTPlatform.o'], 'armdt-ar-h28', WORK, cwd=plat_ar_dir)
print(f'[PASS] 2/3 libArmDTPlatform.a rebuilt (H28 G6-3 PSCI SYSTEM_OFF/RESET, 0 FP/SIMD, mod_init=8B)', flush=True)

# ---------------------------------------------------------------------------
# 3. libEldenPcie.a -> Station.o + EldenWifiNet17.late.o (G6-2 Wi-Fi OFF->ON)
# ---------------------------------------------------------------------------
sta_build_dir = WORK / 'wifi_station'
shutil.copytree(H26_WORK / 'wifi_station', sta_build_dir)
sta_cpp = sta_build_dir / 'portable/station/Station.cpp'
sta_src = sta_cpp.read_text('utf-8')
sta_src = rep_once(
    sta_src,
    'static bool wifi_rejoin_enabled(void){\n'
    '    static int cached=-1;\n'
    '    if(cached<0){unsigned v=0u;cached=(PE_parse_boot_argn("elden-wifi-rejoin",&v,sizeof(v))&&v!=0u)?1:0;}\n'
    '    return cached!=0;\n'
    '}',
    'static bool wifi_rejoin_enabled(void){\n'
    '    static int cached=-1;\n'
    '    if(cached<0){unsigned v=1u;PE_parse_boot_argn("elden-wifi-rejoin",&v,sizeof(v));cached=(v!=0u)?1:0;}\n'
    '    return cached!=0;\n'
    '}',
    'Station.cpp G6-2 wifi_rejoin_enabled default-ON',
)
sta_src = rep_once(
    sta_src,
    'static bool power_off,power_off_rejoin;',
    'static bool power_off,power_off_rejoin;\nstatic uint64_t last_disconnect_ms=0;',
    'Station.cpp G6-2 last_disconnect_ms state',
)
sta_src = rep_once(
    sta_src,
    'extern "C" void elden_wifi_station_disconnect(void){if(!port.context)return;lock();leave_pending=true;user_leave=true;profile_pending=false;if(!power_off)power_off_rejoin=false;unlock();}\n'
    'extern "C" void elden_wifi_station_power(int on){\n'
    '    if(!port.context)return;\n'
    '    const bool rejoin_fix=wifi_rejoin_enabled();\n'
    '    if(!on){\n'
    '        lock();\n'
    '        power_off=true;\n'
    '        power_off_rejoin=rejoin_fix?(profile_set&&!bad_key&&!user_leave):false;\n'
    '        leave_pending=true;user_leave=true;profile_pending=false;\n'
    '        unlock();\n'
    '        return;\n'
    '    }',
    'static uint64_t station_now_ms(void){\n'
    '    uint64_t cnt=0,frq=0;\n'
    '    __asm__ volatile("mrs %0, cntpct_el0\\n\\tmrs %1, cntfrq_el0":"=r"(cnt),"=r"(frq));\n'
    '    return (frq>=1000ULL)?(cnt/(frq/1000ULL)):last_snapshot_ms;\n'
    '}\n'
    'extern "C" void elden_wifi_station_disconnect(void){\n'
    '    if(!port.context)return;\n'
    '    lock();\n'
    '    if(live||told_up||station_began)last_disconnect_ms=station_now_ms();\n'
    '    leave_pending=true;user_leave=true;profile_pending=false;\n'
    '    if(!power_off)power_off_rejoin=false;\n'
    '    unlock();\n'
    '}\n'
    'extern "C" void elden_wifi_station_power(int on){\n'
    '    if(!port.context)return;\n'
    '    const bool rejoin_fix=wifi_rejoin_enabled();\n'
    '    if(!on){\n'
    '        lock();\n'
    '        const uint64_t now_ms=station_now_ms();\n'
    '        const bool recent_dc=user_leave&&last_disconnect_ms!=0&&now_ms>=last_disconnect_ms&&(now_ms-last_disconnect_ms)<=5000ULL;\n'
    '        power_off=true;\n'
    '        power_off_rejoin=rejoin_fix?(profile_set&&!bad_key&&(!user_leave||recent_dc)):false;\n'
    '        const bool saved_rejoin=power_off_rejoin;\n'
    '        leave_pending=true;user_leave=true;profile_pending=false;\n'
    '        unlock();\n'
    '        notice(803,saved_rejoin?"station power off: rejoin armed":"station power off: rejoin idle");\n'
    '        return;\n'
    '    }',
    'Station.cpp G6-2 recent_disconnect grace window',
)
sta_cpp.write_text(sta_src, encoding='utf-8')
new_sta_obj = WORK / 'Station.o'
run([
    str(CLANGXX), '--target=arm64-apple-ios17.0',
    '-std=c++17', '-O2', '-ffreestanding', '-nostdinc++', '-fno-builtin',
    '-fno-exceptions', '-fno-rtti', '-fno-stack-protector',
    '-fno-threadsafe-statics', '-mgeneral-regs-only', '-Wframe-larger-than=512',
    '-I', str(sta_build_dir / 'portable/station'),
    '-I', str(sta_build_dir / 'portable/upstream'),
    '-I', str(sta_build_dir / 'portable/station/upstream'),
    '-c', str(sta_cpp), '-o', str(new_sta_obj),
], 'wifi-station-compile-h28', WORK, env=env)
assert mod_init_size(new_sta_obj) == 0
assert_zero_fp_simd_obj(new_sta_obj, 'Station.o')
assert b'station power off: rejoin armed' in new_sta_obj.read_bytes()

# 3b. EldenWifiNet17.late.o: preserve gSavedAuthUpper / gSavedRsnIe across power-off auto-rejoin
wifi_dir = WORK / 'wifi_net17'
wifi_dir.mkdir()
net17_src = (H25_WORK / 'wifi_net17/EldenWifiNet17.cpp').read_text('utf-8')
net17_src = rep_once(
    net17_src,
    'static uint32_t gAuthUpper;\nstatic uint16_t gRsnIeLen;\nstatic uint8_t gRsnIe[257];',
    'static uint32_t gAuthUpper, gSavedAuthUpper;\nstatic uint16_t gRsnIeLen, gSavedRsnIeLen;\nstatic uint8_t gRsnIe[257], gSavedRsnIe[257];',
    'EldenWifiNet17 G6-2 saved RSN/auth globals',
)
net17_src = rep_once(
    net17_src,
    '  if (result == NW_RES_OK) { elden_wlan_fp_set_link(&gWlanFp, true);',
    '  if (result == NW_RES_OK) { if (!gAuthUpper && gSavedAuthUpper) gAuthUpper = gSavedAuthUpper; if (!gRsnIeLen && gSavedRsnIeLen) { memcpy(gRsnIe, gSavedRsnIe, gSavedRsnIeLen); gRsnIeLen = gSavedRsnIeLen; } elden_wlan_fp_set_link(&gWlanFp, true);',
    'EldenWifiNet17 G6-2 restore RSN/auth on rejoin OK',
)
net17_src = rep_once(
    net17_src,
    '      gAuthUpper = hasKey ? (a.auth_upper ? static_cast<uint32_t>(a.auth_upper) : 0x8u) : 0u;\n'
    '      if (a.rsn_ie_len >= 2u && a.rsn_ie_len <= sizeof(gRsnIe) && a.rsn_ie[0] == 48u && static_cast<unsigned>(a.rsn_ie[1]) + 2u == a.rsn_ie_len) { memcpy(gRsnIe, a.rsn_ie, a.rsn_ie_len); gRsnIeLen = a.rsn_ie_len; } else { gRsnIeLen = 0; }',
    '      gAuthUpper = hasKey ? (a.auth_upper ? static_cast<uint32_t>(a.auth_upper) : 0x8u) : 0u;\n'
    '      gSavedAuthUpper = gAuthUpper;\n'
    '      if (a.rsn_ie_len >= 2u && a.rsn_ie_len <= sizeof(gRsnIe) && a.rsn_ie[0] == 48u && static_cast<unsigned>(a.rsn_ie[1]) + 2u == a.rsn_ie_len) { memcpy(gRsnIe, a.rsn_ie, a.rsn_ie_len); gRsnIeLen = a.rsn_ie_len; memcpy(gSavedRsnIe, a.rsn_ie, a.rsn_ie_len); gSavedRsnIeLen = a.rsn_ie_len; } else { gRsnIeLen = 0; gSavedRsnIeLen = 0; }',
    'EldenWifiNet17 G6-2 save RSN/auth on kAssociate',
)
net17_cpp = wifi_dir / 'EldenWifiNet17.cpp'
net17_cpp.write_text(net17_src, encoding='utf-8')
wcn_row = json.loads((CLEAN_BT_BASE / 'units/result.json').read_text('utf-8'))['units']['WcnPowerNative']
wcmd = strip_ubsan(list(wcn_row['command']))
wov = json.loads((H25_WORK / 'wifi_net17/net17.overlay.json').read_text('utf-8'))
for r in wov['roots']:
    if r['name'].endswith('/WcnPowerNative.cpp') or r['external-contents'].endswith('/EldenWifiNet17.cpp'):
        r['external-contents'] = str(net17_cpp)
wov_p = wifi_dir / 'net17.overlay.json'
wov_p.write_text(json.dumps(wov), encoding='utf-8')
raw_net17 = wifi_dir / 'EldenWifiNet17.o'
wcmd[wcmd.index('-ivfsoverlay') + 1] = str(wov_p)
wcmd[wcmd.index('-main-file-name') + 1] = 'EldenWifiNet17.cpp'
wcmd[wcmd.index('-o') + 1] = str(raw_net17)
ins_w = wcmd.index('-cc1') + 1
wcmd = wcmd[:ins_w] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + wcmd[ins_w:]
run(wcmd, 'wifi-net17-compile-h28', wifi_dir, cwd=CLEAN_BT_BASE / 'units/working/WcnPowerNative', env=env)
listed = subprocess.check_output([str(LLVM_NM), str(raw_net17)], text=True)
inits = re.findall(r'\b[ts] (__GLOBAL__sub_I_[^\s]+)$', listed, re.M)
assert len(inits) == 1, f'Expected 1 init, got {inits}'
late_net17 = wifi_dir / 'EldenWifiNet17.late.o'
run([
    str(LLVM_BIN / 'llvm-objcopy'),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=' + inits[0],
    '--redefine-sym=' + inits[0] + '=_elden_wifi_net_static_init',
    str(raw_net17), str(late_net17),
], 'wifi-net17-late-h28', wifi_dir)
assert mod_init_size(late_net17) == 0
assert_zero_fp_simd_obj(late_net17, 'EldenWifiNet17.late.o')
assert b'late-attach KEV_DL_IF_ATTACHED' in late_net17.read_bytes()

pcie_ar_dir = WORK / 'pcie_ar'
pcie_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H26_WORK / 'pcie_ar/libEldenPcie.a')], 'pcie-extract-h28', WORK, cwd=pcie_ar_dir)
shutil.copy2(new_sta_obj, pcie_ar_dir / 'Station.o')
shutil.copy2(late_net17, pcie_ar_dir / 'EldenWifiNet17.late.o')
pcie_members = sorted(p.name for p in pcie_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_pcie_ar = pcie_ar_dir / 'libEldenPcie.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_pcie_ar), *pcie_members], 'pcie-ar-h28', WORK, cwd=pcie_ar_dir)
print(f'[PASS] 3/3 libEldenPcie.a rebuilt (H28 G6-2 Station.o + EldenWifiNet17.late.o, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 4. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
lc = json.loads((H26B_WORK / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'disp': False, 'plat': False, 'pcie': False}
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
    elif 'libEldenPcie.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_pcie_ar}')
        swaps['pcie'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing link swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h28-110g', WORK, env=env)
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
    'elden-boot-wake',
    'ELDEN_PLATFORM PE_halt_restart armed',
    'PSCI SYSTEM_OFF (0x84000008)',
    'station power off: rejoin armed',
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
run(pre, 'prelink-h28-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h28-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 5. Repack NGPUADD2 & TrustCache (swap W51-S29 -> W51-S30) & AVB-sign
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

w51s30_bytes = W51S30_BIN.read_bytes()
w51s30_cr_bytes = W51S30_CR.read_bytes()
assert hashlib.sha256(w51s30_bytes).hexdigest() == S30_META['sha256']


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
            packed = zlib.compress(w51s30_bytes, 9); rs = len(w51s30_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s30_cr_bytes, 9); rs = len(w51s30_cr_bytes); replaced_cr = True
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
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'fat_free_bytes': free_b}


args_120 = old_args
args_165 = old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
args_bench = old_args + ' elden-gpu-bench=1'

manifest = {
    'wave': 'H28-110g',
    'kernel_source': 'H28-110g (Prelink 30/30, mod_init=824B, 0 FP/SIMD, 0-UBSAN: G6-2 Wi-Fi rejoin + G6-3 PSCI SYSTEM_OFF + G6-4 boot-auto-wake)',
    'metal_bundle': 'W51-S30',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'metal_sha256': S30_META['sha256'],
    'launchd_cdhash': H27_MANIFEST['launchd_cdhash'],
    'appregd_cdhash': H27_MANIFEST['appregd_cdhash'],
    'bench_bin': H27_MANIFEST['bench_bin'],
    'bench_cdhash': H27_MANIFEST['bench_cdhash'],
    'images': [
        make_img('boot-signed-h28-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h28-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h28-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h28-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H28-110g kernel build, Prelink 30/30, NGPUADD2/TrustCache repack & AVB signing complete!', flush=True)
