#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S35 + updated elden-appregd +
Iris VPU 3.5 vpu35_4v.mbn + bench-s29), and AVB-sign [H32]-110g (Goal 11:
G11-WAKE W3WakeProbe ABI + strict wakeEpoch/fence/latch backlight gate removing 250ms fallback;
G11-APPREGD-WIDGET EldenIconCpuCommon.inc CDHash sync + console steady-state proof;
G11-WIFI-DHCP zero-race ADDBA REO ping-pong + 8s post-assoc DHCP CAM hold + screen-ON CAM;
G11-ROT-A/B/C statically verified 21H461 SWAP_TRACE + conditional A2D xform=1/3 + eff surface;
G11-PEN W51-S35 MobileNotes/Freeform 1x highlighter; G11-VPU-YT 21H461 kRootLockOff=0x138;
G11-SMOOTH-COLD 45s cold-boot OPP floor + active_min=5; G11-USB-COEX BootRoute/DmaRoute/Runtime)
in WSL Ubuntu-22.04.
"""
import gzip
import hashlib
import importlib.util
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
import NativeHidInputPen80B

LLVM_NM = LLVM_BIN / 'llvm-nm'
LLVM_OBJCOPY = LLVM_BIN / 'llvm-objcopy'
CLANGXX = LLVM_BIN / 'clang++'

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h32-110g')
H16S = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h16-super')
H17_XMAS = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h17-xmas')
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H24_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h24-110g')
H26_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26-110g')
H28_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h28-110g')
H28B_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h28b-110g')
W37 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave37s1-human-feedback')
W46S1 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave46s1')
W52S5B_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave52s5b')
W3_WAKE_AR = pathlib.Path('/root/elden-r86-work/stage5-w3-chain/r4c/kernel/libEldenWake.a')
H28B_OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h28b-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h32-110g')
VPU35_FW = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/antigravity_work/wave52-s1-iris-vpu35-audit/firmware/vpu35_4v.mbn')
INPUTS = pathlib.Path('/root/elden-r86-inputs')
REPO_WSL = pathlib.Path('/root/elden-r86-work/UniXNU_elden')
RESEARCH_PIANO = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/research/UniXNU-xiaomipad8pro-lenzhang')

W51S35_BIN = OUT / 'w51s35/NativeAdrenoMetalV2'
W51S35_CR = OUT / 'w51s35/_CodeSignature/CodeResources'
W51S35_SUMMARY = OUT / 'w51s35/summary.json'
APPREGD_BIN = OUT / 'appregd/elden-appregd'

H28B_IMG = H28B_OUT / 'boot-signed-h28b-110g-120hz-pen.img'
H28B_BENCH_IMG = H28B_OUT / 'boot-signed-h28b-110g-120hz-pixreg-bench.img'
H28B_MANIFEST = json.loads((H28B_OUT / 'manifest-h28b-110g.json').read_text('utf-8'))

OLD_METAL_CDHASH = bytes.fromhex(H28B_MANIFEST['metal_cdhash'])
S35_META = json.loads(W51S35_SUMMARY.read_text('utf-8'))
NEW_METAL_CDHASH = bytes.fromhex(S35_META['cdhash'])
EXPECTED_LAUNCHD_CDHASH = bytes.fromhex(H28B_MANIFEST['launchd_cdhash'])
OLD_APPREGD_CDHASH = bytes.fromhex(H28B_MANIFEST['appregd_cdhash'])
NEW_APPREGD_CDHASH = bytes.fromhex(S35_META['appregd']['cdhash'])
APPREGD_EXPECTED_SHA256 = S35_META['appregd']['sha256']
assert len(OLD_METAL_CDHASH) == 20 and len(NEW_METAL_CDHASH) == 20 and OLD_METAL_CDHASH != NEW_METAL_CDHASH
assert len(OLD_APPREGD_CDHASH) == 20 and len(NEW_APPREGD_CDHASH) == 20 and OLD_APPREGD_CDHASH != NEW_APPREGD_CDHASH
assert EXPECTED_LAUNCHD_CDHASH.hex() == '4bc4e2a3909f7297f38e94c93ed305daeb302973'
appregd_bytes = APPREGD_BIN.read_bytes()
assert hashlib.sha256(appregd_bytes).hexdigest() == APPREGD_EXPECTED_SHA256
assert b'ELDEN_APPREGD steady-state=' in appregd_bytes, 'G11-APPREGD FATAL: missing console proof string in elden-appregd'

VPU35_EXPECTED_SHA256 = 'fca2c90e4a6a2d439b804303ff12bd3f3f1f44b402ede3dcd40b0002b3f07930'
vpu35_bytes = VPU35_FW.read_bytes()
assert len(vpu35_bytes) == 2392776 and hashlib.sha256(vpu35_bytes).hexdigest() == VPU35_EXPECTED_SHA256

for req in (
    W51S35_BIN, W51S35_CR, APPREGD_BIN, H28B_IMG, H28B_BENCH_IMG, VPU35_FW, W3_WAKE_AR,
    W52S5B_WORK / 'backlight/libEldenBacklight.a',
    W52S5B_WORK / 'backlight/gen/BacklightRuntime.cpp',
    MAIN_REPO / 'drivers/EldenBacklight/SettledTrial.h',
    MAIN_REPO / 'drivers/EldenWake/W3WakeProbe.cpp',
    MAIN_REPO / 'drivers/EldenNvt36536/Protocol.h',
    MAIN_REPO / 'drivers/EldenNvt36536/DmaRoute.c',
    MAIN_REPO / 'drivers/EldenVideo/vt/PianoVideoVTHost.cpp',
    MAIN_REPO / 'drivers/EldenWifi/portable/station/upstream/WifiSta.h',
    MAIN_REPO / 'profiles/v91/native-build/extra/c03770f68027/OriginalLegacyFramebufferABI.h',
    H28B_WORK / 'libNativeLegacyDisplay.late.a',
    H28B_WORK / 'NativeLegacyDisplay.cpp',
    H26_WORK / 'EldenGpuRuntime.cpp',
    H28_WORK / 'pcie_ar/libEldenPcie.a',
    H28_WORK / 'wifi_station/portable/station/Station.cpp',
    MAIN_REPO / 'drivers/EldenSmmu/BootRoute.c',
    MAIN_REPO / 'drivers/EldenSmmu/BootRoute.h',
    MAIN_REPO / 'drivers/EldenVideo/VideoSmmu.h',
    MAIN_REPO / 'drivers/EldenNvt36536/Runtime.cpp',
    PEN_PATCH_DIR / 'TouchSource.py',
    H28B_WORK / 'link_cmd.json',
    H17_XMAS / 'vid_ar/libEldenVideo.a',
    H26_WORK / 'ke_bsd_dir/kern_exec.c',
    H26_WORK / 'ke_bsd_dir/EldenWifiServiceAssets.h',
    H26_WORK / 'ke_bsd_dir/EldenIconCpuCommon.inc',
    H26_WORK / 'gpu_ar/libEldenGpu.a',
    H24_WORK / 'ufs_ar/libShengUfs.a',
    H24_WORK / 'ufs_src/RootCommands.h',
    H24_WORK / 'NativeAdrenoPublish.cpp',
    H16S / 'gpu_derived_hdrs/NativeAdrenoSubmit.h',
    W46S1 / 'kernel/gpu_derived_hdrs/NativeAdrenoSubmit.cpp',
    W46S1 / 'kernel/gpu_pinned/sources/smmu/ArmSmmu4KLive.c',
    W46S1 / 'kernel/gpu_pinned/sources/smmu/ArmSmmu4KLive.h',
    MAIN_REPO / 'patches/0020-arm-smmu-4k-pr6-2m-64k-hugepages.patch',
    MAIN_REPO / 'patches/xnu/EldenWatchdogPolicy.inc',
    MAIN_REPO / 'scripts/driver-patches/EldenHidGlue.cpp',
    MAIN_REPO / 'drivers/EldenKeyStore/NativeKeyStoreEvents.upstream.cpp',
    MAIN_REPO / 'drivers/EldenVideo/Sm8750Scm.h',
    MAIN_REPO / 'drivers/EldenVideo/Sm8750Scm.c',
    MAIN_REPO / 'drivers/EldenVideo/PianoVideo.cpp',
):
    assert req.is_file(), f'Missing required input: {req}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)
OUT.mkdir(parents=True, exist_ok=True)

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


def parse_c_u8_array(path: pathlib.Path, sym_name: str) -> bytes:
    txt = path.read_text('utf-8')
    m = re.search(rf'static const uint8_t {re.escape(sym_name)}\[(\d+)\]\s*=\s*\{{([^}}]+)\}};', txt, re.S)
    assert m, f'Array {sym_name} not found in {path}'
    expected_len = int(m.group(1))
    vals = [int(x, 0) for x in re.findall(r'0x[0-9a-fA-F]+|\d+', m.group(2))]
    assert len(vals) == expected_len, f'{sym_name}: expected {expected_len} bytes, got {len(vals)}'
    return bytes(vals)


def extract_cdhash_from_superblob(sig_bytes: bytes) -> bytes:
    """Parse Apple CSMAGIC_EMBEDDED_SIGNATURE (0xfade0cc0) and compute SHA-256 CDHash (first 20B)."""
    magic, length, count = struct.unpack_from('>III', sig_bytes, 0)
    assert magic == 0xfade0cc0, f'Unexpected SuperBlob magic: 0x{magic:08x}'
    for i in range(count):
        btype, boff = struct.unpack_from('>II', sig_bytes, 12 + i * 8)
        if btype == 0:  # CSSLOT_CODEDIRECTORY
            cd_magic, cd_len = struct.unpack_from('>II', sig_bytes, boff)
            assert cd_magic == 0xfade0c02, f'Unexpected CodeDirectory magic: 0x{cd_magic:08x}'
            return hashlib.sha256(sig_bytes[boff:boff + cd_len]).digest()[:20]
    raise AssertionError('No CSSLOT_CODEDIRECTORY in signature blob')


ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
disp_cwd = CLEAN_BT_BASE / 'units/working/EldenDisplayGlue'
if not disp_cwd.exists():
    disp_cwd = WORK
gpu_iokit_cwd = BASE_NATIVE / 'build/project/records/cpu-full-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'

# ---------------------------------------------------------------------------
# 1. XNU kern_exec.o (Job 584):
#    - G8-00a: ALL ke_bsd_dir headers explicitly mapped (EldenWifiServiceAssets.h + EldenIconCpuCommon.inc!)
#    - G8-02: Converged EldenWatchdogPolicy.inc (110G persistent MobileGestalt + .ips preservation)
#    - G8-04: Bounded /usr/sbin/bluetoothd exec gate waiting on elden_bt_host_state() != 0 (max 6s)
#    - Preserves NGPUADD2 EFI/* skip
# ---------------------------------------------------------------------------
xres_raw = json.loads((CLEAN_BT_BASE / 'xnu/build/results.json').read_text('utf-8'))
xres = xres_raw['results'] if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
ke_dir = WORK / 'ke_bsd_dir'
shutil.copytree(H26_WORK / 'ke_bsd_dir', ke_dir)
shutil.copy2(MAIN_REPO / 'patches/xnu/EldenWatchdogPolicy.inc', ke_dir / 'EldenWatchdogPolicy.inc')

# G11-APPREGD-WIDGET (ROOT CAUSE FIX!): Synchronize EldenIconCpuCommon.inc:181 expected_appregd[20]
# with our exact NEW_APPREGD_CDHASH so kern_exec.c:9082 elden_gpu_owner_launch() waives
# CODESIGNING_EXIT_REASON_LAUNCH_CONSTRAINT_VIOLATION instead of rejecting pid=56 with EPERM!
ic_path = ke_dir / 'EldenIconCpuCommon.inc'
ic_src = ic_path.read_text('utf-8')
old_appregd_c = '{' + ','.join(f'0x{b:02x}' for b in OLD_APPREGD_CDHASH) + '}'
new_appregd_c = '{' + ','.join(f'0x{b:02x}' for b in NEW_APPREGD_CDHASH) + '}'
ic_src = rep_once(
    ic_src,
    f'static const unsigned char expected_appregd[20]={old_appregd_c};',
    f'static const unsigned char expected_appregd[20]={new_appregd_c};',
    'EldenIconCpuCommon.inc G11-APPREGD expected_appregd[20] CDHash sync',
)
ic_path.write_text(ic_src, encoding='utf-8')
print(f'[PASS] G11-APPREGD pre-check: patched EldenIconCpuCommon.inc expected_appregd={NEW_APPREGD_CDHASH.hex()}', flush=True)

# G8-00a pre-compile verification: confirm EldenWifiServiceAssets.h carries exact 4bc4e2a3... launchd.plist!
launchd_sig_bytes = parse_c_u8_array(ke_dir / 'EldenWifiServiceAssets.h', 'elden_wifi_launch_cache_signature')
launchd_cdhash_computed = extract_cdhash_from_superblob(launchd_sig_bytes)
assert launchd_cdhash_computed == EXPECTED_LAUNCHD_CDHASH, (
    f'G8-00a pre-check FAILED: header CDHash={launchd_cdhash_computed.hex()} != expected {EXPECTED_LAUNCHD_CDHASH.hex()}'
)
print(f'[PASS] G8-00a pre-check: EldenWifiServiceAssets.h launchd.plist CDHash={launchd_cdhash_computed.hex()} ({len(launchd_sig_bytes)}B sig)', flush=True)

ke_c = ke_dir / 'kern_exec.c'
ke_src = ke_c.read_text('utf-8')
ke_src = rep_once(
    ke_src,
    '\t\tconst char *name = (const char *)(addon + at);\n'
    '\t\tat += (name_bytes + 7) & ~7ULL;\n'
    '\t\tsnprintf(path, sizeof(path), "/private/var/ngpu/%s", name);',
    '\t\tconst char *name = (const char *)(addon + at);\n'
    '\t\tat += (name_bytes + 7) & ~7ULL;\n'
    '\t\tif (strncmp(name, "EFI/", 4) == 0) {\n'
    '\t\t\tat += (packed + 7) & ~7ULL;\n'
    '\t\t\tcontinue;\n'
    '\t\t}\n'
    '\t\tsnprintf(path, sizeof(path), "/private/var/ngpu/%s", name);',
    'kern_exec.c NGPUADD2 skip EFI/* firmware entries',
)
# G8-04: Bounded /usr/sbin/bluetoothd exec gate waiting on elden_bt_host_state() != 0 (max 6s in 50ms steps)
ke_src = rep_once(
    ke_src,
    '\t\tif (strcmp(exec_path, "/usr/libexec/elden-appregd") == 0) {\n'
    '\t\t\tproc_t ap = current_proc();\n'
    '\t\t\tprintf("ELDEN_APPREGD_LAUNCH pid=%d\\n", ap ? proc_pid(ap) : -1);\n'
    '\t\t}',
    '\t\tif (strcmp(exec_path, "/usr/libexec/elden-appregd") == 0) {\n'
    '\t\t\tproc_t ap = current_proc();\n'
    '\t\t\tprintf("ELDEN_APPREGD_LAUNCH pid=%d\\n", ap ? proc_pid(ap) : -1);\n'
    '\t\t}\n'
    '\t\t/* H30 (G8-04): Prevent bluetoothd cold-boot race ahead of ELDEN_BT_HOST H4 publish\n'
    '\t\t * (eliminates client=0 ready=0 + 50% CPU spin on 120Hz/165Hz; 0ms when already ready). */\n'
    '\t\tif (strcmp(exec_path, "/usr/sbin/bluetoothd") == 0) {\n'
    '\t\t\textern unsigned elden_bt_host_state(void) __attribute__((weak_import));\n'
    '\t\t\textern void delay_for_interval(uint32_t interval, uint32_t scale_factor);\n'
    '\t\t\tif (&elden_bt_host_state != NULL) {\n'
    '\t\t\t\tunsigned bt_st = elden_bt_host_state();\n'
    '\t\t\t\tunsigned waited_ms = 0u;\n'
    '\t\t\t\twhile (bt_st == 0u && waited_ms < 6000u) {\n'
    '\t\t\t\t\tdelay_for_interval(50u, 1000000u);\n'
    '\t\t\t\t\twaited_ms += 50u;\n'
    '\t\t\t\t\tbt_st = elden_bt_host_state();\n'
    '\t\t\t\t}\n'
    '\t\t\t\tprintf("ELDEN_BT_EXEC_GATE waited_ms=%u state=%u\\n", waited_ms, bt_st);\n'
    '\t\t\t}\n'
    '\t\t}',
    'kern_exec.c G8-04 bluetoothd exec gate',
)
ke_c.write_text(ke_src, encoding='utf-8')

xres_h30 = dict(xres)
j584 = dict(xres['584'])
j584['command'] = strip_ubsan_and_fp(list(xres['584']['command']))
xres_h30['584'] = j584

ke_obj = WORK / 'kern_exec.o'
ke_replacements = {
    'kern_exec.c': str(ke_c),
    'EldenWatchdogPolicy.inc': str(ke_dir / 'EldenWatchdogPolicy.inc'),
    'EldenBtRuntime.inc': str(ke_dir / 'EldenBtRuntime.inc'),
    'EldenIconCpuStage.inc': str(ke_dir / 'EldenIconCpuStage.inc'),
    'EldenIconCpuCommon.inc': str(ke_dir / 'EldenIconCpuCommon.inc'),
    'EldenWifiServiceAssets.h': str(ke_dir / 'EldenWifiServiceAssets.h'),
}
compile_xnu_job(
    xres_h30, '584', ke_obj, WORK, 'compile-kern_exec-h30', env,
    replacements_by_basename=ke_replacements,
    extra_includes=[ke_dir, pathlib.Path('/root/elden-r86-work/UniXNU_elden/lab/wifi-service-owner-v175-20261116/core1')],
    base_overlay_path=(H18D_110G / 'kern_exec_base.overlay.json'),
    cwd=XNU_BSD_CWD,
)
assert_zero_fp_simd_obj(ke_obj, 'kern_exec.o')
assert mod_init_size(ke_obj) == 0
ke_b = ke_obj.read_bytes()
# G8-00a & G11-APPREGD binary verification: exact launchd.plist sig AND new elden-appregd CDHash MUST be in kern_exec.o!
assert launchd_sig_bytes in ke_b, 'G8-00a FATAL: H26 launchd.plist signature bytes NOT found in kern_exec.o!'
assert NEW_APPREGD_CDHASH in ke_b, 'G11-APPREGD FATAL: NEW_APPREGD_CDHASH NOT found in kern_exec.o!'
assert OLD_APPREGD_CDHASH not in ke_b, 'G11-APPREGD FATAL: stale OLD_APPREGD_CDHASH still in kern_exec.o!'
for tok in (
    b'locationd-state-fix',
    b'.elden_ls_reseed_h26',
    b'ELDEN_BT_EXEC_GATE waited_ms=%u state=%u',
    b'ELDEN_DISK_CLEAN skipped=1 reason=persistent-110g',
    b'mobilegestalt cache cleanup skipped=1 (persistent)',
    b'elden-motion-debug',
):
    assert tok in ke_b, f'Missing expected token in kern_exec.o: {tok!r}'
print(f'[PASS] 1/6 kern_exec.o rebuilt (G8-00a launchd verified + G8-04 BT gate + G8-02 convergence, {ke_obj.stat().st_size} B, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 1b. G7-04: 4 clean 4K-safe UniXNU PR #385 XNU kernel objects
#     - Job 435: bsd/net/necp.c (evaluate SIGNING_IDENTIFIER without APP_ID)
#     - Job 318: osfmk/arm/model_dep.c (SavePanicInfo NULL guard)
#     - Job 975: pexpert/arm/pe_init.c (PE_update_panicheader_nestedpanic NULL guard)
#     - Job 597: bsd/kern/kern_shutdown.c (proc_shutdown proc_rele(p) NULL guard)
# ---------------------------------------------------------------------------
XNU_CLEAN_SRC = CLEAN_BT_BASE / 'xnu/build/project/records/cpu-guard-20261111/tree/.cache/xnu-work'
pr385_dir = WORK / 'xnu_pr385'
pr385_dir.mkdir()
pr385_objs = {}

# Job 435: bsd/net/necp.c
necp_c = pr385_dir / 'necp.c'
necp_src = (XNU_CLEAN_SRC / 'bsd/net/necp.c').read_text('utf-8')
necp_src = rep_once(
    necp_src,
    '\t\t// Check signing identifier only after APP ID matched\n'
    '\t\tif (kernel_policy->condition_negated_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER ||\n'
    '\t\t    kernel_policy->condition_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER) {\n'
    '\t\t\tu_int8_t matched = necp_boolean_state_false;\n'
    '\t\t\tconst char *signing_id = cs_identity_get(proc ? proc : current_proc());\n'
    '\t\t\tNECP_DATA_TRACE_LOG_CONDITION_STR(debug, "SOCKET", kernel_policy->condition_negated_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER,\n'
    '\t\t\t    "NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER",\n'
    '\t\t\t    kernel_policy->cond_signing_identifier ? kernel_policy->cond_signing_identifier : "<n/a>",\n'
    '\t\t\t    signing_id ? signing_id : "<n/a>");\n'
    '\t\t\tif (signing_id != NULL) {\n'
    '\t\t\t\tsize_t signing_id_size = strlen(signing_id) + 1;\n'
    '\t\t\t\tif (memcmp(signing_id, kernel_policy->cond_signing_identifier, signing_id_size) == 0) {\n'
    '\t\t\t\t\tmatched = necp_boolean_state_true;\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\n'
    '\t\t\tif (kernel_policy->condition_negated_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER) {\n'
    '\t\t\t\tif (matched == necp_boolean_state_true) {\n'
    '\t\t\t\t\treturn FALSE;\n'
    '\t\t\t\t}\n'
    '\t\t\t} else {\n'
    '\t\t\t\tif (matched != necp_boolean_state_true) {\n'
    '\t\t\t\t\treturn FALSE;\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t}',
    '\t}\n'
    '\n'
    '\t// PR #385: Evaluate SIGNING_IDENTIFIER rules even when APP_ID is not present\n'
    '\tif (kernel_policy->condition_negated_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER ||\n'
    '\t    kernel_policy->condition_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER) {\n'
    '\t\tu_int8_t matched = necp_boolean_state_false;\n'
    '\t\tconst char *signing_id = cs_identity_get(proc ? proc : current_proc());\n'
    '\t\tNECP_DATA_TRACE_LOG_CONDITION_STR(debug, "SOCKET", kernel_policy->condition_negated_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER,\n'
    '\t\t    "NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER",\n'
    '\t\t    kernel_policy->cond_signing_identifier ? kernel_policy->cond_signing_identifier : "<n/a>",\n'
    '\t\t    signing_id ? signing_id : "<n/a>");\n'
    '\t\tif (signing_id != NULL && kernel_policy->cond_signing_identifier != NULL) {\n'
    '\t\t\tsize_t signing_id_size = strlen(signing_id) + 1;\n'
    '\t\t\tif (memcmp(signing_id, kernel_policy->cond_signing_identifier, signing_id_size) == 0) {\n'
    '\t\t\t\tmatched = necp_boolean_state_true;\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\n'
    '\t\tif (kernel_policy->condition_negated_mask & NECP_KERNEL_CONDITION_SIGNING_IDENTIFIER) {\n'
    '\t\t\tif (matched == necp_boolean_state_true) {\n'
    '\t\t\t\treturn FALSE;\n'
    '\t\t\t}\n'
    '\t\t} else {\n'
    '\t\t\tif (matched != necp_boolean_state_true) {\n'
    '\t\t\t\treturn FALSE;\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t}',
    'PR #385 necp.c SIGNING_IDENTIFIER without APP_ID',
)
necp_c.write_text(necp_src, encoding='utf-8')

# Job 318: osfmk/arm/model_dep.c
md_c = pr385_dir / 'model_dep.c'
md_src = (XNU_CLEAN_SRC / 'osfmk/arm/model_dep.c').read_text('utf-8')
md_src = rep_once(
    md_src,
    '\twhile (!panic_info || panic_info->eph_panic_log_offset == 0) {',
    '\tif (!panic_info) {\n\t\treturn;\n\t}\n\twhile (panic_info->eph_panic_log_offset == 0) {',
    'PR #385 model_dep.c SavePanicInfo NULL guard',
)
md_c.write_text(md_src, encoding='utf-8')

# Job 975: pexpert/arm/pe_init.c
pe_c = pr385_dir / 'pe_init.c'
pe_src = (XNU_CLEAN_SRC / 'pexpert/arm/pe_init.c').read_text('utf-8')
pe_src = rep_once(
    pe_src,
    '\t\t/* if this happens in development then blow up bigly */\n\t\tassert(panic_info);',
    '\t\t/* PR #385: Platforms without a panic region keep panic_info NULL; avoid recursive asserts on nested panics. */',
    'PR #385 pe_init.c nested panic NULL guard',
)
pe_c.write_text(pe_src, encoding='utf-8')

# Job 597: bsd/kern/kern_shutdown.c
ks_c = pr385_dir / 'kern_shutdown.c'
ks_src = (XNU_CLEAN_SRC / 'bsd/kern/kern_shutdown.c').read_text('utf-8')
ks_src = rep_once(
    ks_src,
    '\tif (p && p != self) {\n\t\tpsignal(p, SIGTERM);\n\t}\n\tproc_rele(p);',
    '\tif (p && p != self) {\n\t\tpsignal(p, SIGTERM);\n\t}\n\tif (p) {\n\t\tproc_rele(p);\n\t}',
    'PR #385 kern_shutdown.c proc_rele NULL guard',
)
ks_c.write_text(ks_src, encoding='utf-8')

XNU_DEV_BASE = XNU_BSD_CWD.parents[1]
for jid, fname, fpath, sub_cwd in [
    ('435', 'necp.c', necp_c, XNU_BSD_CWD),
    ('318', 'model_dep.c', md_c, XNU_DEV_BASE / 'osfmk/DEVELOPMENT'),
    ('975', 'pe_init.c', pe_c, XNU_DEV_BASE / 'pexpert/DEVELOPMENT'),
    ('597', 'kern_shutdown.c', ks_c, XNU_BSD_CWD),
]:
    jrow = dict(xres[jid])
    jrow['command'] = strip_ubsan_and_fp(list(xres[jid]['command']))
    xres_h30[jid] = jrow
    o_path = pr385_dir / f'{jid}-attempt1.o'
    compile_xnu_job(
        xres_h30, jid, o_path, WORK, f'compile-pr385-{jid}-h30b', env,
        replacements_by_basename={fname: str(fpath)},
        cwd=sub_cwd,
    )
    assert_zero_fp_simd_obj(o_path, o_path.name)
    assert mod_init_size(o_path) == 0
    pr385_objs[f'/{jid}-attempt1.o'] = o_path
print('[PASS] 1b/6 UniXNU PR #385 4K-safe XNU objects rebuilt (necp/model_dep/pe_init/kern_shutdown, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 2. libShengUfs.a:
#    - G8-01: eldenSmpHoldDaily() continuous watchdog pet in Daily Mode (no sh=600 cutoff!)
#    - Preserves H29 PR #22 streaming PRDT + PR #21 + B1-K8 persistent deadline + Daily Mode state=5
# ---------------------------------------------------------------------------
ufs_src_dir = WORK / 'ufs_src'
shutil.copytree(H24_WORK / 'ufs_src', ufs_src_dir)
sdam_p = ufs_src_dir / 'EldenSdamRecovery.inc'
sdam_txt = sdam_p.read_text('utf-8')
assert sdam_txt.count('118111600640ULL') >= 2 and 'elden_data_rpc_ready()' in sdam_txt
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
    'EldenSdamRecovery.inc G6-8 Daily Mode state==5',
)
sdam_txt = rep_once(
    sdam_txt,
    '  thread_deallocate(t);char line[140];snprintf(line,sizeof(line),"\\nELDEN_RECOVERY DEADLINE_ARMED session=%s seconds=%u RAM-only; independent of USB\\n",gEldenSdam.session,seconds);eldenSdamLog(line);',
    '  thread_deallocate(t);char line[140];snprintf(line,sizeof(line),"\\nELDEN_RECOVERY DEADLINE_ARMED session=%s seconds=%u persistent-safe; independent of USB\\n",gEldenSdam.session,seconds);eldenSdamLog(line);',
    'EldenSdamRecovery.inc B1-K8 persistent-safe log',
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
# G8-01: Daily Mode continuous watchdog pet when sh=600 is omitted and gEldenDeadline.state == 5
sdam_txt = rep_once(
    sdam_txt,
    'static __attribute__((noinline)) void eldenSmpHoldWindow(uint32_t mask)',
    'static __attribute__((noinline)) void eldenSmpHoldDaily(uint32_t mask)\n'
    '{\n'
    '  char line[180];unsigned rounds=0;\n'
    '  snprintf(line,sizeof(line),"\\nELDEN_SMP HOLD_DAILY mask=%x; continuous pet, no timer cutoff\\n",mask);eldenSdamLog(line);\n'
    '  for(;;){\n'
    '    IOSleep(1000);\n'
    '    __atomic_store_n(&gEldenSmpLease,0ULL,__ATOMIC_RELEASE);\n'
    '    if(__atomic_load_n(&gEldenSmpPanic,__ATOMIC_ACQUIRE))return;\n'
    '    uint32_t online=1;int error=__atomic_load_n(&gEldenSmpWorkFailed,__ATOMIC_ACQUIRE)!=0;\n'
    '    for(unsigned i=1;i<gEldenSmpCount;i++){\n'
    '      if(armcpu_smp_step[i]==7&&!armcpu_smp_fail[i])online|=1u<<i;\n'
    '      if(armcpu_smp_fail[i]||armcpu_smp_psci_rc[i])error=1;\n'
    '    }\n'
    '    const bool ready=eldenVdogTrialReady();\n'
    '    if(!ready||online!=mask||error){\n'
    '      snprintf(line,sizeof(line),"\\nELDEN_SMP HOLD_DAILY_END ready=%u online=%x err=%d; stop-pet\\n",ready?1u:0u,online,error);eldenSdamLog(line);return;\n'
    '    }\n'
    '    int rc=elden_vdog_pet(&gEldenVdog,eldenSmpSmc,nullptr);\n'
    '    if(rc){eldenVdogTrialReport("DAILY_PET_FAILED",rc);return;}\n'
    '    if(__atomic_load_n(&gEldenSmpPanic,__ATOMIC_ACQUIRE))return;\n'
    '    __atomic_store_n(&gEldenSmpLease,eldenDeadlineCounter()+19200000ULL,__ATOMIC_RELEASE);\n'
    '    if(++rounds%60==0){\n'
    '      snprintf(line,sizeof(line),"\\nELDEN_SMP HOLD_DAILY uptime-s=%u online=%x\\n",rounds,online);eldenSdamLog(line);\n'
    '    }\n'
    '  }\n'
    '}\n'
    'static __attribute__((noinline)) void eldenSmpHoldWindow(uint32_t mask)',
    'EldenSdamRecovery.inc G8-01 eldenSmpHoldDaily impl',
)
sdam_txt = rep_once(
    sdam_txt,
    '    if(action==EldenSmpQualified&&gEldenSmpHoldSeconds){\n'
    '      eldenSmpHoldWindow(policy.mask);\n'
    '      __atomic_store_n(&gEldenSmpLease,0ULL,__ATOMIC_RELEASE);\n'
    '      thread_terminate(current_thread());return;\n'
    '    }',
    '    if(action==EldenSmpQualified&&(gEldenSmpHoldSeconds||__atomic_load_n(&gEldenDeadline.state,__ATOMIC_ACQUIRE)==5u)){\n'
    '      if(gEldenSmpHoldSeconds)eldenSmpHoldWindow(policy.mask);\n'
    '      else eldenSmpHoldDaily(policy.mask);\n'
    '      __atomic_store_n(&gEldenSmpLease,0ULL,__ATOMIC_RELEASE);\n'
    '      thread_terminate(current_thread());return;\n'
    '    }',
    'EldenSdamRecovery.inc G8-01 dispatch eldenSmpHoldDaily when sh omitted in Daily Mode',
)
sdam_p.write_text(sdam_txt, encoding='utf-8')

rc_p = ufs_src_dir / 'RootCommands.h'
rc_txt = rc_p.read_text('utf-8')
rc_txt = rep_once(
    rc_txt,
    'static IOReturn hostIssue (const UfsSlot &slot, uint32_t direction, uint32_t dataBytes, uint32_t timeoutUs, uint64_t *deadline,',
    'static unsigned nativeBuildPrdsToTable(const void *buffer,uint64_t bytes,uint32_t *table);\n'
    'static IOReturn hostIssue (const UfsSlot &slot, uint32_t direction, uint32_t dataBytes, uint32_t timeoutUs, uint64_t *deadline,',
    'RootCommands.h fwd decl nativeBuildPrdsToTable',
)
rc_txt = rep_once(
    rc_txt,
    '  if (dataBytes) {\n'
    '    uint32_t *table = reinterpret_cast<uint32_t *> (slot.ucd + kPrdtOffset);\n'
    '    uint64_t sum = 0;\n'
    '    for (unsigned i = 0; i < entries; ++i) {\n'
    '      const uint64_t address = prds ? prd[i].addr : slot.dataPhys;\n'
    '      const uint32_t bytes = prds ? prd[i].bytes : dataBytes;\n'
    '      if (!bytes || bytes > kPrdMax || (bytes & 3) || (address & 3)) return kIOReturnBadArgument;\n'
    '      table[4 * i] = static_cast<uint32_t> (address);\n'
    '      table[4 * i + 1] = static_cast<uint32_t> (address >> 32);\n'
    '      table[4 * i + 2] = 0;\n'
    '      table[4 * i + 3] = bytes - 1;\n'
    '      sum += bytes;\n'
    '    }\n'
    '    if (sum != dataBytes) return kIOReturnBadArgument;\n'
    '  }',
    '  if (dataBytes) {\n'
    '    uint32_t *table = reinterpret_cast<uint32_t *> (slot.ucd + kPrdtOffset);\n'
    '    if (prds && !prd) {\n'
    '      if (nativeBuildPrdsToTable(buffer, dataBytes, table) != prds) return kIOReturnBadArgument;\n'
    '    } else {\n'
    '      uint64_t sum = 0;\n'
    '      for (unsigned i = 0; i < entries; ++i) {\n'
    '        const uint64_t address = prds ? prd[i].addr : slot.dataPhys;\n'
    '        const uint32_t bytes = prds ? prd[i].bytes : dataBytes;\n'
    '        if (!bytes || bytes > kPrdMax || (bytes & 3) || (address & 3)) return kIOReturnBadArgument;\n'
    '        table[4 * i] = static_cast<uint32_t> (address);\n'
    '        table[4 * i + 1] = static_cast<uint32_t> (address >> 32);\n'
    '        table[4 * i + 2] = 0;\n'
    '        table[4 * i + 3] = bytes - 1;\n'
    '        sum += bytes;\n'
    '      }\n'
    '      if (sum != dataBytes) return kIOReturnBadArgument;\n'
    '    }\n'
    '  }',
    'RootCommands.h hostIssue stream PRDT directly to slot.ucd',
)
rc_txt = rep_once(
    rc_txt,
    'static unsigned nativeBuildPrds(const void *buffer,uint64_t bytes,UfsPrd *out){\n'
    '    if(!buffer||!out||!bytes||bytes>kXferMax)return 0;\n'
    '    uintptr_t address=reinterpret_cast<uintptr_t>(buffer);\n'
    '    unsigned count=__atomic_load_n(&gSnapshotCount,__ATOMIC_ACQUIRE);\n'
    '    for(unsigned i=0;i<count;i++){\n'
    '        EldenSnapshot &s=gSnapshots[i];uintptr_t base=reinterpret_cast<uintptr_t>(s.bytes);\n'
    '        if(address<base||address-base>s.length||bytes>s.length-(address-base))continue;\n'
    '        struct Page {EldenSnapshot *s;uint64_t offset;} context={&s,address-base};\n'
    '        auto map=[](void *opaque,uint64_t offset)->uint64_t{\n'
    '            auto *p=static_cast<Page*>(opaque);return nativeSnapshotPage(p->s,p->offset+offset);\n'
    '        };\n'
    '        EldenUfsPrdtPlan plan;\n'
    '        if(!elden_ufs_prdt_build(address,bytes,s.length-context.offset,gDmaLimit,map,&context,&plan))return 0;\n'
    '        for(unsigned n=0;n<plan.count;n++){out[n].addr=plan.entries[n].address;out[n].bytes=plan.entries[n].bytes;}\n'
    '        return plan.count;\n'
    '    }\n'
    '    return 0; // ordinary caller memory retains the existing owned bounce path\n'
    '}\n'
    'static IOReturn hostRead4k(uint8_t lun,uint64_t lba,uint32_t blocks,void *dst){\n'
    '    if(!queueReady()||!dst||!blocks||lba>0xffffffffULL-(blocks-1))return kIOReturnBadArgument;\n'
    '    UfsPrd prd[kMaxPrds];unsigned prds=blocks<=kXferMax/4096?nativeBuildPrds(dst,uint64_t(blocks)*4096,prd):0;',
    'static unsigned nativeBuildPrdsToTable(const void *buffer,uint64_t bytes,uint32_t *table){\n'
    '    if(!buffer||!bytes||(bytes&4095u)||bytes>kXferMax||(reinterpret_cast<uintptr_t>(buffer)&4095u))return 0;\n'
    '    uintptr_t address=reinterpret_cast<uintptr_t>(buffer);\n'
    '    unsigned scount=__atomic_load_n(&gSnapshotCount,__ATOMIC_ACQUIRE);\n'
    '    for(unsigned i=0;i<scount;i++){\n'
    '        EldenSnapshot &s=gSnapshots[i];uintptr_t base=reinterpret_cast<uintptr_t>(s.bytes);\n'
    '        if(address<base||address-base>s.length||bytes>s.length-(address-base))continue;\n'
    '        const uint64_t startOff=address-base;\n'
    '        unsigned count=0;\n'
    '        uint64_t prevAddr=0;\n'
    '        uint32_t prevBytes=0;\n'
    '        for(uint64_t at=0;at<bytes;at+=4096ULL){\n'
    '            const uint64_t pa=nativeSnapshotPage(&s,startOff+at);\n'
    '            if(!pa||(pa&4095ULL)||(gDmaLimit&&pa>=gDmaLimit))return 0;\n'
    '            if(count&&prevAddr+prevBytes==pa&&prevBytes+4096u<=kPrdMax){\n'
    '                prevBytes+=4096u;\n'
    '                if(table)table[4*(count-1)+3]=prevBytes-1u;\n'
    '            }else{\n'
    '                if(count==kMaxPrds)return 0;\n'
    '                prevAddr=pa;prevBytes=4096u;\n'
    '                if(table){\n'
    '                    table[4*count]=static_cast<uint32_t>(pa);\n'
    '                    table[4*count+1]=static_cast<uint32_t>(pa>>32);\n'
    '                    table[4*count+2]=0u;\n'
    '                    table[4*count+3]=4095u;\n'
    '                }\n'
    '                ++count;\n'
    '            }\n'
    '        }\n'
    '        return count;\n'
    '    }\n'
    '    return 0;\n'
    '}\n'
    'static IOReturn hostRead4kSingle(uint8_t lun,uint64_t lba,uint32_t blocks,void *dst,unsigned prds){\n'
    '    NativeSlotGuard guard;if(!guard.valid)return kIOReturnNotReady;\n'
    '    const UfsSlot &slot=guard.slot;slot.diagnostic->lba=lba;\n'
    '    __atomic_fetch_add(prds?&gDirectCommands:&gStagedCommands,1ull,__ATOMIC_RELAXED);\n'
    '    uint8_t cdb[10]={0x28,0,uint8_t(lba>>24),uint8_t(lba>>16),uint8_t(lba>>8),uint8_t(lba),0,uint8_t(blocks>>8),uint8_t(blocks),0};\n'
    '    uint32_t scsi=0;\n'
    '    IOReturn result=hostScsiDir(slot,lun,cdb,10,2,blocks*4096U,10000000,&scsi,nullptr,prds,prds?dst:nullptr);\n'
    '    if(result==kIOReturnSuccess&&!prds)memcpy(dst,slot.data,blocks*4096U);\n'
    '    return result;\n'
    '}\n'
    'static IOReturn hostRead4k(uint8_t lun,uint64_t lba,uint32_t blocks,void *dst){\n'
    '    if(!queueReady()||!dst||!blocks||lba>0xffffffffULL-(blocks-1))return kIOReturnBadArgument;\n'
    '    const unsigned prds=blocks<=kXferMax/4096?nativeBuildPrdsToTable(dst,uint64_t(blocks)*4096,nullptr):0;',
    'RootCommands.h PR #22 nativeBuildPrdsToTable + hostRead4kSingle',
)
rc_txt = rep_once(
    rc_txt,
    '                for(unsigned i=0;i<n;++i){\n'
    '                    if(inFlight[i])continue;\n'
    '                    const IOReturn st=hostRead4k(lun,chunkLba[i],chunkCnt[i],chunkDst[i]);\n'
    '                    if(st!=kIOReturnSuccess&&finalRc==kIOReturnSuccess)finalRc=st;\n'
    '                }\n'
    '                if(finalRc!=kIOReturnSuccess)return finalRc;\n'
    '            }\n'
    '            return kIOReturnSuccess;\n'
    '        }\n'
    '        for(uint32_t done=0;done<blocks;done+=step){\n'
    '            uint32_t count=blocks-done>step?step:blocks-done;\n'
    '            IOReturn result=hostRead4k(lun,lba+done,count,static_cast<uint8_t*>(dst)+uint64_t(done)*4096);\n'
    '            if(result!=kIOReturnSuccess)return result;\n'
    '        }\n'
    '        return kIOReturnSuccess;\n'
    '    }\n'
    '    NativeSlotGuard guard;if(!guard.valid)return kIOReturnNotReady;\n'
    '    const UfsSlot &slot=guard.slot;slot.diagnostic->lba=lba;\n'
    '    __atomic_fetch_add(prds?&gDirectCommands:&gStagedCommands,1ull,__ATOMIC_RELAXED);\n'
    '    uint8_t cdb[10]={0x28,0,uint8_t(lba>>24),uint8_t(lba>>16),uint8_t(lba>>8),uint8_t(lba),0,uint8_t(blocks>>8),uint8_t(blocks),0};\n'
    '    uint32_t scsi=0;\n'
    '    IOReturn result=hostScsiDir(slot,lun,cdb,10,2,blocks*4096U,10000000,&scsi,prds?prd:nullptr,prds,prds?dst:nullptr);\n'
    '    if(result==kIOReturnSuccess&&!prds)memcpy(dst,slot.data,blocks*4096U);\n'
    '    return result; // no BUSY retry, cancel/reset or release of uncertain DMA',
    '                for(unsigned i=0;i<n;++i){\n'
    '                    if(inFlight[i])continue;\n'
    '                    const IOReturn st=hostRead4kSingle(lun,chunkLba[i],chunkCnt[i],chunkDst[i],0);\n'
    '                    if(st!=kIOReturnSuccess&&finalRc==kIOReturnSuccess)finalRc=st;\n'
    '                }\n'
    '                if(finalRc!=kIOReturnSuccess)return finalRc;\n'
    '            }\n'
    '            return kIOReturnSuccess;\n'
    '        }\n'
    '        for(uint32_t done=0;done<blocks;done+=step){\n'
    '            uint32_t count=blocks-done>step?step:blocks-done;\n'
    '            IOReturn result=hostRead4kSingle(lun,lba+done,count,static_cast<uint8_t*>(dst)+uint64_t(done)*4096,0);\n'
    '            if(result!=kIOReturnSuccess)return result;\n'
    '        }\n'
    '        return kIOReturnSuccess;\n'
    '    }\n'
    '    return hostRead4kSingle(lun,lba,blocks,dst,prds);',
    'RootCommands.h PR #22 eliminate hostRead4k recursion',
)
assert 'UfsPrd prd[' not in rc_txt
rc_p.write_text(rc_txt, encoding='utf-8')

nufs_p = ufs_src_dir / 'NativeUfs.cpp'
nufs_txt = nufs_p.read_text('utf-8')
if 'UINT64_MAX - 4096' in nufs_txt and 'tableBytes + 4096' in nufs_txt:
    nufs_txt = nufs_txt.replace('UINT64_MAX - 4096', 'UINT64_MAX - PAGE_SIZE', 1)
    nufs_txt = nufs_txt.replace('tableBytes + 4096', 'tableBytes + PAGE_SIZE', 1)
    nufs_p.write_text(nufs_txt, encoding='utf-8')

ufs_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeUfs.cpp'))
ufs_cmd = strip_ubsan_and_fp(list(nres[str(ufs_idx)]['command']))
ufs_ov = json.loads(pathlib.Path(ufs_cmd[ufs_cmd.index('-ivfsoverlay') + 1]).read_text('utf-8'))
ufs_files = {p.name: str(p) for p in ufs_src_dir.iterdir() if p.is_file()}
patch_vfs_overlay(ufs_ov, ufs_files)
ufs_ov_p = WORK / 'ShengUfs.overlay.json'
ufs_ov_p.write_text(json.dumps(ufs_ov), encoding='utf-8')
ufs_obj = WORK / 'ShengUfs.o'
ufs_cmd[ufs_cmd.index('-ivfsoverlay') + 1] = str(ufs_ov_p)
ufs_cmd[ufs_cmd.index('-o') + 1] = str(ufs_obj)
ins_u = ufs_cmd.index('-cc1') + 1
ufs_cmd = ufs_cmd[:ins_u] + [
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
    '-I', str(MAIN_REPO / 'scripts/driver-patches'),
    '-I', str(AGY_WT / 'drivers/EldenUsbXdci'),
    '-I', str(AGY_WT / 'drivers'),
    '-I', str(AGY_WT / 'package'),
    '-I', str(REPO_WSL / 'scripts/driver-patches'),
    '-I', str(REPO_WSL / 'drivers'),
    '-I', str(REPO_WSL / 'package'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + ufs_cmd[ins_u:]
ufs_cwd = CLEAN_BT_BASE / 'units/working/ShengUfs'
if not ufs_cwd.exists():
    ufs_cwd = WORK
run(ufs_cmd, 'ufs-compile-h30', WORK, cwd=ufs_cwd, env=env)
assert_zero_fp_simd_obj(ufs_obj, 'ShengUfs.o')
assert b'ELDEN_SMP HOLD_DAILY mask=%x' in ufs_obj.read_bytes()
assert b'ELDEN_RECOVERY DEADLINE_DISABLED' in ufs_obj.read_bytes()
assert b'persistent-safe; independent of USB' in ufs_obj.read_bytes()
assert b'elden-ufs-readv' in ufs_obj.read_bytes()

ufs_ar_dir = WORK / 'ufs_ar'
ufs_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H24_WORK / 'ufs_ar/libShengUfs.a')], 'ufs-extract-h30', WORK, cwd=ufs_ar_dir)
assert mod_init_size(ufs_obj) == mod_init_size(ufs_ar_dir / 'ShengUfs.o')
shutil.copy2(ufs_obj, ufs_ar_dir / 'ShengUfs.o')
ufs_members = sorted(p.name for p in ufs_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_ufs_ar = ufs_ar_dir / 'libShengUfs.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_ufs_ar), *ufs_members], 'ufs-ar-h30', WORK, cwd=ufs_ar_dir)
print('[PASS] 2/5 libShengUfs.a rebuilt (G8-01 HOLD_DAILY no sh=600 + PR #22 streaming PRDT, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 3. libNativeLegacyDisplay.late.a:
#    - B1-K6 AKS PR #4 (derived from UNTOUCHED NativeKeyStoreEvents.upstream.cpp!)
#    - G8-00b EldenDisplayGlue.o (5s defer for gate>=2 so ELDEN_TOUCH_DMA attaches slot 7 first!)
#    - G8-03 EldenHidGlue.o (dual-stage boot-auto-wake for gen=3 + gen=7)
#    - G8-05 NativeHidInput.late.o (AP501U altitude/azimuth Q16 degrees -> Q16 radians!)
#    - Keeps H28b NativeLegacyDisplay.late.o (W51S30-ROT_FLIP + 33e1ccb)
# ---------------------------------------------------------------------------
aks_src = (MAIN_REPO / 'drivers/EldenKeyStore/NativeKeyStoreEvents.upstream.cpp').read_text('utf-8')
aks_src = rep_once(
    aks_src,
    'constexpr uint32_t kSelLockState = 7, kSelGetSystem = 14, kSelDeviceState = 17, kSelExtendedDeviceState = 35;',
    'constexpr uint32_t kSelLockState = 7, kSelGetSystem = 14, kSelDeviceState = 17, kSelGetConfiguration = 31, kSelExtendedDeviceState = 35;',
    'AKS PR #4 kSelGetConfiguration',
)
aks_src = rep_once(
    aks_src,
    'IOReturn writeOutput(IOExternalMethodArguments *args, const uint8_t *data, size_t n) {\n'
    '    if (args->structureOutputDescriptor) {\n'
    '        if (n > args->structureOutputDescriptor->getLength()) return kIOReturnNoSpace;\n'
    '        args->structureOutputDescriptor->writeBytes(0, data, n);\n'
    '        args->structureOutputDescriptorSize = (uint32_t)n;\n'
    '        return kIOReturnSuccess;\n'
    '    }',
    'IOReturn writeOutput(IOExternalMethodArguments *args, const uint8_t *data, size_t n) {\n'
    '    if (args->structureOutputDescriptor) {\n'
    '        IOMemoryDescriptor *memory = args->structureOutputDescriptor;\n'
    '        if (n > memory->getLength()) return kIOReturnNoSpace;\n'
    '        IOReturn prep = memory->prepare();\n'
    '        if (prep != kIOReturnSuccess) return prep;\n'
    '        size_t wrote = memory->writeBytes(0, data, n);\n'
    '        memory->complete();\n'
    '        if (wrote != n) return kIOReturnVMError;\n'
    '        args->structureOutputDescriptorSize = (uint32_t)n;\n'
    '        return kIOReturnSuccess;\n'
    '    }',
    'AKS PR #4 writeOutput prepare/complete + short-write guard',
)
aks_src = rep_once(
    aks_src,
    'size_t entrySize(const char *key, uint64_t value) {\n'
    '    uint8_t c[9]; size_t kl = 0; while (key[kl]) ++kl;\n'
    '    size_t body = (2 + kl) + (2 + derIntegerContent(value, c));\n'
    '    return 2 + body;\n'
    '}\n'
    '}  // namespace',
    'size_t entrySize(const char *key, uint64_t value) {\n'
    '    uint8_t c[9]; size_t kl = 0; while (key[kl]) ++kl;\n'
    '    size_t body = (2 + kl) + (2 + derIntegerContent(value, c));\n'
    '    return 2 + body;\n'
    '}\n'
    'size_t octetEntrySize(const char *key, size_t vl) {\n'
    '    size_t kl = 0; while (key[kl]) ++kl;\n'
    '    size_t body = (2 + kl) + (2 + vl);\n'
    '    return 2 + body;\n'
    '}\n'
    'void putIntEntry(DerWriter &w, const char *key, uint64_t value) {\n'
    '    uint8_t c[9]; size_t kl = 0; while (key[kl]) ++kl;\n'
    '    size_t il = derIntegerContent(value, c);\n'
    '    w.put(0x30); w.len((2 + kl) + (2 + il));\n'
    '    w.put(0x0c); w.put((uint8_t)kl); for (size_t i = 0; i < kl; ++i) w.put((uint8_t)key[i]);\n'
    '    w.put(0x02); w.put((uint8_t)il); for (size_t i = 0; i < il; ++i) w.put(c[i]);\n'
    '}\n'
    'void putOctetEntry(DerWriter &w, const char *key, const uint8_t *val, size_t vl) {\n'
    '    size_t kl = 0; while (key[kl]) ++kl;\n'
    '    w.put(0x30); w.len((2 + kl) + (2 + vl));\n'
    '    w.put(0x0c); w.put((uint8_t)kl); for (size_t i = 0; i < kl; ++i) w.put((uint8_t)key[i]);\n'
    '    w.put(0x04); w.put((uint8_t)vl); for (size_t i = 0; i < vl; ++i) w.put(val[i]);\n'
    '}\n'
    '}  // namespace\n'
    'extern "C" size_t native_aks_encode_config(uint8_t *out, size_t capacity, const uint8_t *groupUuid, const uint8_t *userUuid) {\n'
    '    size_t total = entrySize("etp", 172800) + entrySize("epp", 604800) +\n'
    '                   entrySize("mua", 10) + entrySize("cf", 1) + entrySize("bd", 5) +\n'
    '                   entrySize("gp", 0) + entrySize("cpg", 0);\n'
    '    if (groupUuid) total += octetEntrySize("guuid", 16);\n'
    '    if (userUuid) total += octetEntrySize("uuuid", 16);\n'
    '    DerWriter w{out, capacity};\n'
    '    w.put(0x31); w.len(total);\n'
    '    putIntEntry(w, "etp", 172800);\n'
    '    putIntEntry(w, "epp", 604800);\n'
    '    if (groupUuid) putOctetEntry(w, "guuid", groupUuid, 16);\n'
    '    putIntEntry(w, "mua", 10);\n'
    '    putIntEntry(w, "cf", 1);\n'
    '    putIntEntry(w, "bd", 5);\n'
    '    if (userUuid) putOctetEntry(w, "uuuid", userUuid, 16);\n'
    '    putIntEntry(w, "gp", 0);\n'
    '    putIntEntry(w, "cpg", 0);\n'
    '    return w.ok ? w.n : 0;\n'
    '}',
    'AKS PR #4 native_aks_encode_config',
)
aks_src = rep_once(
    aks_src,
    '        case kSelBagUuid: rc = bagUuid(args); break;',
    '        case kSelBagUuid: rc = bagUuid(args); break;\n'
    '        case kSelGetConfiguration: {\n'
    '            if (args->scalarInputCount > 1 || args->scalarOutputCount != 0 ||\n'
    '                (args->scalarInputCount == 1 && !args->scalarInput)) {\n'
    '                rc = kIOReturnBadArgument; break;\n'
    '            }\n'
    '            uint8_t key[32], guuid[32], uuuid[32];\n'
    '            const uint8_t *gp = nullptr, *up = nullptr;\n'
    '            if (deviceKey(key)) {\n'
    '                const uint8_t gl = \'G\', ul = \'U\';\n'
    '                Sha256 hg, hu;\n'
    '                hg.update(key, 32); hg.update(&gl, 1); hg.final(guuid);\n'
    '                hu.update(key, 32); hu.update(&ul, 1); hu.final(uuuid);\n'
    '                gp = guuid; up = uuuid;\n'
    '            }\n'
    '            uint8_t der[192];\n'
    '            size_t n = native_aks_encode_config(der, sizeof der, gp, up);\n'
    '            if (!n) { rc = kIOReturnNoSpace; break; }\n'
    '            rc = writeOutput(args, der, n);\n'
    '            break;\n'
    '        }',
    'AKS PR #4 selector 31 handler',
)
aks_cpp = WORK / 'NativeKeyStoreEvents.cpp'
aks_cpp.write_text(aks_src, encoding='utf-8')
aks_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeKeyStoreEvents.cpp'))
aks_cmd = strip_ubsan_and_fp(list(nres[str(aks_idx)]['command']))
if '-ivfsoverlay' in aks_cmd:
    avi = aks_cmd.index('-ivfsoverlay') + 1
    aov = json.loads(pathlib.Path(aks_cmd[avi]).read_text('utf-8'))
    aov['fallthrough'] = True
    aov_p = WORK / 'NativeKeyStoreEvents.overlay.json'
    aov_p.write_text(json.dumps(aov), encoding='utf-8')
    aks_cmd[avi] = str(aov_p)
old_aks = next(x for x in aks_cmd if x.endswith('/NativeKeyStoreEvents.cpp'))
aks_cmd[aks_cmd.index(old_aks)] = str(aks_cpp)
raw_aks = WORK / 'NativeKeyStoreEvents.raw.o'
late_aks = WORK / 'NativeKeyStoreEvents.late.o'
aks_cmd[aks_cmd.index('-o') + 1] = str(raw_aks)
ins_aks = aks_cmd.index('-cc1') + 1
aks_cmd = aks_cmd[:ins_aks] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + aks_cmd[ins_aks:]
run(aks_cmd, 'aks-compile-h30', WORK, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeKeyStoreEvents.cpp',
    str(raw_aks), str(late_aks),
], 'aks-late-h30', WORK)
assert mod_init_size(late_aks) == 0
assert_zero_fp_simd_obj(late_aks, 'NativeKeyStoreEvents.late.o')

# 3b. EldenDisplayGlue.o (G8-00b: 5s defer when gate >= 2 so ELDEN_TOUCH_DMA attaches Apps SMMU first!)
eg_base = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave29t-hd-forensics4/kernel/EldenDisplayGlue.cpp')
assert eg_base.is_file(), f'Missing active EldenDisplayGlue.cpp: {eg_base}'
eg_src = eg_base.read_text('utf-8')
eg_src = rep_once(
    eg_src,
    'void native_legacy_display_static_init(void) __asm__("__GLOBAL__sub_I_NativeLegacyDisplay.cpp");',
    'void native_legacy_display_static_init(void) __asm__("__GLOBAL__sub_I_NativeLegacyDisplay.cpp");\n'
    'void piano_video_static_init(void) __asm__("__GLOBAL__sub_I_PianoVideo.cpp") __attribute__((weak_import));',
    'EldenDisplayGlue.cpp weak piano_video_static_init decl',
)
eg_src = rep_once(
    eg_src,
    '#ifdef ELDEN_POWER_INSPECT_BUILD\n'
    '        elden_power_inspect_start();\n'
    '#endif\n'
    '        return;',
    '#ifdef ELDEN_POWER_INSPECT_BUILD\n'
    '        elden_power_inspect_start();\n'
    '#endif\n'
    '        {\n'
    '            unsigned videoGate=0;\n'
    '            if(PE_parse_boot_argn("elden-video",&videoGate,sizeof(videoGate)) && videoGate!=0 &&\n'
    '               &piano_video_static_init!=nullptr) {\n'
    '                static auto videoWorker=[](void *arg,wait_result_t){\n'
    '                    const unsigned gate=(unsigned)(uintptr_t)arg;\n'
    '                    /* G8-00b: For active SMMU bringup (gate >= 2), defer 5s so ELDEN_TOUCH_DMA\n'
    '                     * attaches Apps SMMU 0x15000000 slot 7 cleanly with zero contention! */\n'
    '                    if(gate>=2u)IOSleep(5000);\n'
    '                    void *vh=OSMetaClass::preModLoad(g_kernel_kmod_info.name);\n'
    '                    int vmeta=-1;\n'
    '                    bool attached=false,started=false;\n'
    '                    if(vh){\n'
    '                        piano_video_static_init();\n'
    '                        vmeta=OSMetaClass::postModLoad(vh);\n'
    '                    }\n'
    '                    if(vmeta==0){\n'
    '                        OSDictionary *pmatch=IOService::serviceMatching("IOPlatformExpertDevice");\n'
    '                        IOService *plat=pmatch?IOService::waitForMatchingService(pmatch,5000000000ULL):nullptr;\n'
    '                        OSSafeReleaseNULL(pmatch);\n'
    '                        OSObject *obj=OSMetaClass::allocClassWithName("PianoVideo");\n'
    '                        IOService *vid=OSDynamicCast(IOService,obj);\n'
    '                        if(plat && vid && vid->init()){\n'
    '                            SInt32 vscore=0;\n'
    '                            if(vid->probe(plat,&vscore)==vid){\n'
    '                                attached=vid->attach(plat);\n'
    '                                if(attached)started=vid->start(plat);\n'
    '                                if(!started && attached)vid->detach(plat);\n'
    '                            }\n'
    '                        }\n'
    '                        if(!started && obj)obj->release();\n'
    '                        OSSafeReleaseNULL(plat);\n'
    '                    }\n'
    '                    report("\\nELDEN_VIDEO late-start gate=%u meta=%d attached=%u started=%u\\n",\n'
    '                        gate,vmeta,attached,started);\n'
    '                    thread_terminate(current_thread());\n'
    '                };\n'
    '                thread_t vt=nullptr;\n'
    '                if(kernel_thread_start(videoWorker,(void *)(uintptr_t)videoGate,&vt)==KERN_SUCCESS)\n'
    '                    thread_deallocate(vt);\n'
    '            }\n'
    '        }\n'
    '        return;',
    'EldenDisplayGlue.cpp elden_video_late_start deferred',
)
eg_cpp = WORK / 'EldenDisplayGlue.cpp'
eg_cpp.write_text(eg_src, encoding='utf-8')
eg_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/EldenDisplayGlue.cpp'))
eg_cmd = strip_ubsan_and_fp(list(nres[str(eg_idx)]['command']))
if '-ivfsoverlay' in eg_cmd:
    evi = eg_cmd.index('-ivfsoverlay') + 1
    eov = json.loads(pathlib.Path(eg_cmd[evi]).read_text('utf-8'))
    eov['fallthrough'] = True
    eov_p = WORK / 'EldenDisplayGlue.overlay.json'
    eov_p.write_text(json.dumps(eov), encoding='utf-8')
    eg_cmd[evi] = str(eov_p)
old_eg = next(x for x in eg_cmd if x.endswith('/EldenDisplayGlue.cpp'))
eg_cmd[eg_cmd.index(old_eg)] = str(eg_cpp)
new_eg_obj = WORK / 'EldenDisplayGlue.o'
eg_cmd[eg_cmd.index('-o') + 1] = str(new_eg_obj)
ins_eg = eg_cmd.index('-cc1') + 1
eg_cmd = eg_cmd[:ins_eg] + [
    '-D', 'ELDEN_BLUETOOTH_BUILD=1',
    '-D', 'ELDEN_WCN_POWER_BUILD=1',
    '-I', str(AGY_WT / 'profiles/v91/native-build/extra/c03770f68027'),
    '-I', str(MAIN_REPO / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'drivers/EldenFramebuffer'),
    '-I', str(AGY_WT / 'drivers/EldenDisplay'),
    '-I', str(AGY_WT / 'profiles/v104-display-cache/sources'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + eg_cmd[ins_eg:]
run(eg_cmd, 'display-glue-compile-h30b', WORK, cwd=disp_cwd, env=env)
assert mod_init_size(new_eg_obj) == 0
assert_zero_fp_simd_obj(new_eg_obj, 'EldenDisplayGlue.o')
# G9-02 IRONCLAD GATE: Compare EldenDisplayGlue.o undefined symbols against H28b!
h28b_eg_obj = WORK / 'EldenDisplayGlue.h28b.o'
h28b_eg_obj.write_bytes(subprocess.check_output([str(LLVM_AR), 'p', str(H28B_WORK / 'libNativeLegacyDisplay.late.a'), 'EldenDisplayGlue.o']))
h28b_eg_u = set(l.strip() for l in subprocess.check_output([str(LLVM_NM), '-u', str(h28b_eg_obj)], text=True).splitlines() if l.strip())
new_eg_u = set(l.strip() for l in subprocess.check_output([str(LLVM_NM), '-u', str(new_eg_obj)], text=True).splitlines() if l.strip())
required_eg_syms = {
    '_elden_bluetooth_inspect_start',
    '_elden_wcn_power_start',
    '_elden_wifi_fw_check_start',
    '_elden_hid_input_start',
    '_elden_keyevents_start',
    '_elden_touch_runtime_start',
    '_elden_user_wait_start',
    '_elden_gpu_display_ready',
    '__GLOBAL__sub_I_PianoVideo.cpp',
}
missing_req = required_eg_syms - new_eg_u
assert not missing_req, f'G9-02 FATAL: EldenDisplayGlue.o missing required startup symbols: {sorted(missing_req)}'
dropped_h28b = {s for s in (h28b_eg_u - new_eg_u) if not s.startswith('___ubsan') and not s.startswith('__')}
assert not dropped_h28b, f'G9-02 FATAL: EldenDisplayGlue.o dropped H28b startup symbols: {sorted(dropped_h28b)}'
print('[PASS] G9-02 EldenDisplayGlue.o symbol gate: all 9 startup chains verified (BT+WCN+WiFi+HID+KeyEvents+Touch+UserWait+GPU+PianoVideo, 0 dropped vs H28b)', flush=True)

# 3c. EldenHidGlue.o (G8-03 dual-stage boot-auto-wake for gen=3 + gen=7)
hg_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/EldenHidGlue.cpp'))
hg_cmd = strip_ubsan_and_fp(list(nres[str(hg_idx)]['command']))
if '-ivfsoverlay' in hg_cmd:
    hvi = hg_cmd.index('-ivfsoverlay') + 1
    hov = json.loads(pathlib.Path(hg_cmd[hvi]).read_text('utf-8'))
    hov['fallthrough'] = True
    patch_vfs_overlay(hov, {'EldenHidGlue.cpp': str(MAIN_REPO / 'scripts/driver-patches/EldenHidGlue.cpp')})
    hov_p = WORK / 'EldenHidGlue.overlay.json'
    hov_p.write_text(json.dumps(hov), encoding='utf-8')
    hg_cmd[hvi] = str(hov_p)
for i in range(len(hg_cmd) - 1, -1, -1):
    if hg_cmd[i].endswith('/EldenHidGlue.cpp'):
        hg_cmd[i] = str(MAIN_REPO / 'scripts/driver-patches/EldenHidGlue.cpp')
        break
new_hg_obj = WORK / 'EldenHidGlue.o'
hg_cmd[hg_cmd.index('-o') + 1] = str(new_hg_obj)
ins_hg = hg_cmd.index('-cc1') + 1
hg_cmd = hg_cmd[:ins_hg] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(AGY_WT / 'drivers/EldenHid'),
    '-I', str(AGY_WT / 'drivers/EldenButtons'),
    '-I', str(MAIN_REPO / 'drivers/EldenButtons'),
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + hg_cmd[ins_hg:]
run(hg_cmd, 'hid-glue-compile-h31', WORK, cwd=disp_cwd, env=env)
assert mod_init_size(new_hg_obj) == 0
assert_zero_fp_simd_obj(new_hg_obj, 'EldenHidGlue.o')
assert b'ELDEN_HID boot-auto-wake gen=%u wake=%u rc=%d' in new_hg_obj.read_bytes()
assert b'elden-gpu-bench' in new_hg_obj.read_bytes(), 'G10-04 FATAL: elden-gpu-bench gate missing in EldenHidGlue.o'

# 3d. NativeHidInput.late.o (G8-05 AP501U Q16 degrees -> Q16 radians + S19 landscape edge opt-in)
active_hid_src = AGY_WT / 'profiles/gui-build/sources/a09dd7056f4855b4/NativeHidInput.cpp'
hid_text = NativeHidInputPen80B.derive_single_digitizer_hid_80b(active_hid_src.read_text('utf-8'))
hid_text = rep_once(
    hid_text,
    'static const int32_t kEdgeX=48*65536/1904,kEdgeY=48*65536/3040;',
    'static const int32_t kEdgeX=48*65536/1904,kEdgeY=48*65536/3040;\n'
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
    '    }\n'
    '    originalDispatch=copy[kDispatch];',
    'NativeHidInput.cpp S19 landscape edge init',
)
hid_cpp = WORK / 'NativeHidInput.cpp'
hid_cpp.write_text(hid_text, encoding='utf-8')
hid_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeHidInput.cpp'))
hid_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in hid_cmd:
    hdi = hid_cmd.index('-ivfsoverlay') + 1
    hdov = json.loads(pathlib.Path(hid_cmd[hdi]).read_text('utf-8'))
    hdov['fallthrough'] = True
    patch_vfs_overlay(hdov, {'NativeHidInput.cpp': str(hid_cpp)})
    hdov_p = WORK / 'NativeHidInput.overlay.json'
    hdov_p.write_text(json.dumps(hdov), encoding='utf-8')
    hid_cmd[hdi] = str(hdov_p)
for i in range(len(hid_cmd) - 1, -1, -1):
    if hid_cmd[i].endswith('/NativeHidInput.cpp'):
        hid_cmd[i] = str(hid_cpp)
        break
raw_hid = WORK / 'NativeHidInput.raw.o'
late_hid = WORK / 'NativeHidInput.late.o'
hid_cmd[hid_cmd.index('-o') + 1] = str(raw_hid)
ins_hd = hid_cmd.index('-cc1') + 1
hid_cmd = hid_cmd[:ins_hd] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(AGY_WT / 'drivers/EldenPen'),
    '-I', str(MAIN_REPO / 'drivers/EldenPen'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + hid_cmd[ins_hd:]
run(hid_cmd, 'hid-input-compile-h30', WORK, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeHidInput.cpp',
    str(raw_hid), str(late_hid),
], 'hid-input-late-h30', WORK)
assert mod_init_size(late_hid) == 0
assert_zero_fp_simd_obj(late_hid, 'NativeHidInput.late.o')
assert b'altDeg=%d altRad=%d azimRad=%d' in late_hid.read_bytes()
assert b'ELDEN_PEN_HID first-tipdown' in late_hid.read_bytes(), 'G10-06 FATAL: first-tipdown telemetry missing in NativeHidInput.late.o'


# 3e. EldenNvtRuntime.o (G9-01: wrap touch SMMU attach/observe with elden_smmu_route_read_lock/unlock
#     while preserving 100% of AP501U pen sampling + DT2W via PEN_PATCH_DIR/TouchSource.py!)
spec_ts = importlib.util.spec_from_file_location('pen_touch_source', PEN_PATCH_DIR / 'TouchSource.py')
mod_ts = importlib.util.module_from_spec(spec_ts)
spec_ts.loader.exec_module(mod_ts)
mod_ts.ROOT = MAIN_REPO
mod_ts.EXPECTED = hashlib.sha256((MAIN_REPO / 'drivers/EldenNvt36536/Runtime.cpp').read_bytes()).hexdigest()
derived_rt_bytes = mod_ts.derive()
assert b'elden_smmu_route_read_lock' in derived_rt_bytes, 'G9-01 missing read lock in Runtime.cpp'
assert b'elden_pen_native_packet' in derived_rt_bytes, 'Missing pen hook in derived Runtime.cpp'
assert b'elden-dt2w-fix' in derived_rt_bytes, 'Missing DT2W hook in derived Runtime.cpp'
rt_cpp = WORK / 'EldenTouchRuntime.cpp'
rt_cpp.write_bytes(derived_rt_bytes)

rt_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in rt_cmd:
    rti = rt_cmd.index('-ivfsoverlay') + 1
    rtov = json.loads(pathlib.Path(rt_cmd[rti]).read_text('utf-8'))
    rtov['fallthrough'] = True
    patch_vfs_overlay(rtov, {'NativeHidInput.cpp': str(rt_cpp)})
    rtov_p = WORK / 'EldenNvtRuntime.overlay.json'
    rtov_p.write_text(json.dumps(rtov), encoding='utf-8')
    rt_cmd[rti] = str(rtov_p)
for i in range(len(rt_cmd) - 1, -1, -1):
    if rt_cmd[i].endswith('/NativeHidInput.cpp'):
        rt_cmd[i] = str(rt_cpp)
        break
raw_rt = WORK / 'EldenNvtRuntime.raw.o'
new_rt_obj = WORK / 'EldenNvtRuntime.o'
rt_cmd[rt_cmd.index('-o') + 1] = str(raw_rt)
ins_rt = rt_cmd.index('-cc1') + 1
rt_cmd = rt_cmd[:ins_rt] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(MAIN_REPO / 'drivers/EldenPen'),
    '-I', str(AGY_WT / 'drivers/EldenPen'),
    '-I', str(MAIN_REPO / 'drivers/EldenNvt36536'),
    '-I', str(MAIN_REPO / 'drivers/EldenSmmu'),
    '-I', str(AGY_WT / 'drivers/EldenWake'),
    '-I', str(AGY_WT / 'profiles/v91/reconstruction/cores/QcomGeniSpi'),
    '-I', str(AGY_WT / 'package'),
    '-I', str(AGY_WT / 'soc/sm8750/include'),
    '-I', str(CLEAN_BT_BASE / 'nvt'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + rt_cmd[ins_rt:]
run(rt_cmd, 'nvt-runtime-compile-h30b', WORK, cwd=disp_cwd, env=env)
if mod_init_size(raw_rt):
    run([str(LLVM_OBJCOPY), '--remove-section=__DATA,__mod_init_func', str(raw_rt), str(new_rt_obj)], 'nvt-runtime-strip-h30b', WORK)
else:
    shutil.copy2(raw_rt, new_rt_obj)
assert mod_init_size(new_rt_obj) == 0
assert_zero_fp_simd_obj(new_rt_obj, 'EldenNvtRuntime.o')
h28b_rt_obj = WORK / 'EldenNvtRuntime.h28b.o'
h28b_rt_obj.write_bytes(subprocess.check_output([str(LLVM_AR), 'p', str(H28B_WORK / 'libNativeLegacyDisplay.late.a'), 'EldenNvtRuntime.o']))
h28b_rt_u = set(l.strip() for l in subprocess.check_output([str(LLVM_NM), '-u', str(h28b_rt_obj)], text=True).splitlines() if l.strip())
new_rt_u = set(l.strip() for l in subprocess.check_output([str(LLVM_NM), '-u', str(new_rt_obj)], text=True).splitlines() if l.strip())
for sym in ('_elden_smmu_route_read_lock', '_elden_smmu_route_read_unlock', '_elden_pen_native_start', '_elden_pen_native_packet', '_elden_nvt_set_pen_scan', '_elden_touch_route_attach', '_elden_touch_route_observe', '_elden_wake_gesture'):
    assert sym in new_rt_u, f'G9-01 FATAL: EldenNvtRuntime.o missing {sym}'
dropped_rt = {s for s in (h28b_rt_u - new_rt_u) if not s.startswith('___ubsan') and not s.startswith('__')}
assert not dropped_rt, f'G9-01 FATAL: EldenNvtRuntime.o dropped H28b symbols: {sorted(dropped_rt)}'
print('[PASS] 3e EldenNvtRuntime.o rebuilt (G9-01 SMMU rwlock + G11-USB-COEX cleanup bypass + AP501U pen + DT2W, 0 FP/SIMD, mod_init=0)', flush=True)

# 3e2. EldenNvtDmaRoute.o (G11-USB-COEX: USB high-bank coordination via BootRoute + mismatch slot/bank log)
dmaroute_obj = WORK / 'EldenNvtDmaRoute.o'
cshim_early = WORK / 'cshim_early'
cshim_early.mkdir(exist_ok=True)
(cshim_early / 'stdbool.h').write_text('#pragma once\n#define bool _Bool\n#define true 1\n#define false 0\n', encoding='utf-8')
(cshim_early / 'stdint.h').write_text(
    '#pragma once\n'
    'typedef signed char int8_t; typedef unsigned char uint8_t;\n'
    'typedef short int16_t; typedef unsigned short uint16_t;\n'
    'typedef int int32_t; typedef unsigned int uint32_t;\n'
    'typedef long long int64_t; typedef unsigned long long uint64_t;\n'
    'typedef unsigned long size_t; typedef unsigned long uintptr_t;\n'
    '#define UINT32_MAX 0xffffffffu\n#define UINT64_MAX 0xffffffffffffffffull\n'
    '#define UINT64_C(x) x##ULL\n',
    encoding='utf-8',
)
(cshim_early / 'stddef.h').write_text('#pragma once\ntypedef unsigned long size_t;\n#define NULL ((void*)0)\n', encoding='utf-8')
resource_dir_early = subprocess.check_output([str(CLANG), '-print-resource-dir'], text=True).strip()
run([
    str(CLANG), '-target', 'arm64-apple-ios17.0', '-std=c11', '-O2',
    '-ffreestanding', '-fno-builtin', '-fno-stack-protector',
    '-mgeneral-regs-only', '-nostdinc',
    '-isystem', str(pathlib.Path(resource_dir_early) / 'include'),
    '-isystem', str(cshim_early),
    '-I', str(MAIN_REPO / 'package'),
    '-I', str(MAIN_REPO / 'soc/sm8750/include'),
    '-I', str(MAIN_REPO / 'drivers/EldenSmmu'),
    '-I', str(MAIN_REPO / 'drivers/EldenNvt36536'),
    '-Wall', '-Wextra',
    '-c', str(MAIN_REPO / 'drivers/EldenNvt36536/DmaRoute.c'), '-o', str(dmaroute_obj),
], 'nvt-dmaroute-compile-h32', WORK, env=env)
assert mod_init_size(dmaroute_obj) == 0
assert_zero_fp_simd_obj(dmaroute_obj, 'EldenNvtDmaRoute.o')
dr_nm = subprocess.check_output([str(LLVM_NM), str(dmaroute_obj)], text=True)
for sym in ('_elden_touch_route_attach', '_elden_touch_route_observe', '_elden_touch_route_observe_fast', '_elden_touch_route_detach', '_elden_touch_route_expected'):
    assert sym in dr_nm, f'G11-USB-COEX FATAL: EldenNvtDmaRoute.o missing {sym}'
assert b'ELDEN_TOUCH_DMA route-mismatch' in dmaroute_obj.read_bytes(), 'G11-USB-COEX FATAL: mismatch log missing in EldenNvtDmaRoute.o'
print('[PASS] 3e2 EldenNvtDmaRoute.o rebuilt (G11-USB-COEX BootRoute + slot/bank mismatch log, 0 FP/SIMD, mod_init=0)', flush=True)

# 3e3. NativeLegacyDisplay.late.o (G11-WAKE strict wakeEpoch/fence/latch gate removing 250ms fallback
#      + G11-ROT-A statically verified 21H461 SWAP_TRACE + G11-ROT-B conditional A2D xform=1/3 + G11-ROT-C eff surface)
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
disp_src = (H28B_WORK / 'NativeLegacyDisplay.cpp').read_text('utf-8')
assert 'W51S30-ROT_FLIP' in disp_src and 'wake_backlight fallback=1' in disp_src

# Helper: verified 21H461 IOSurfaceID reader (+0x10, zero raw pointers printed)
disp_src = rep_once(
    disp_src,
    'extern "C" uint32_t native_legacy_surface_format(OSObject *),native_legacy_surface_planes(OSObject *);',
    'extern "C" uint32_t native_legacy_surface_format(OSObject *),native_legacy_surface_planes(OSObject *);\n'
    'static inline uint32_t eldenSurfaceId21H461(OSObject *s) {\n'
    '    if(!s || !s->metaCast("IOSurface"))return 0u;\n'
    '    uint32_t sid=0u;\n'
    '    memcpy(&sid,reinterpret_cast<const unsigned char *>(s)+0x10u,sizeof(sid));\n'
    '    return sid;\n'
    '}\n'
    'static inline uint32_t eldenSwapId21H461(const OriginalLegacySwapRequest *req) {\n'
    '    if(!req)return 0u;\n'
    '    uint32_t sid=0u;\n'
    '    memcpy(&sid,reinterpret_cast<const unsigned char *>(req)+kRequestSwapId,sizeof(sid));\n'
    '    return sid;\n'
    '}',
    'NativeLegacyDisplay.cpp G11-ROT-A 21H461 surfaceID/swapID helpers',
)
# G11-WAKE: Add wakeEpoch / displayBlankedByHost / G11-ROT-A/B/C state members
disp_src = rep_once(
    disp_src,
    '    uint64_t wakeBacklightPresentCount=0,wakeBacklightFallbackCount=0;',
    '    uint64_t wakeBacklightPresentCount=0,wakeBacklightFallbackCount=0;\n'
    '    uint32_t wakeEpoch=0,wakeArmedEpoch=0;\n'
    '    bool displayBlankedByHost=false;\n'
    '    uint32_t lastSwapTraceCount=0,lastSwapTraceAnomCount=0;\n'
    '    const OriginalLegacySwapRequest *rotReqPending=nullptr;\n'
    '    uint32_t rotReqTurn=0u;\n'
    '    const OriginalLegacySwapRequest *effTakeoverReq=nullptr;\n'
    '    OSObject *effTakeoverSurf=nullptr;',
    'NativeLegacyDisplay.cpp G11-WAKE + G11-ROT state members',
)
# G11-WAKE: Cancel pending wake timer & bump wakeEpoch on notifyBacklightDisplay(false)
disp_src = rep_once(
    disp_src,
    '        if(!on) {\n'
    '            clearBootSplashBlack();\n'
    '            if(elden_dpu_direct::isActive())elden_dpu_direct::revertToSplash("backlight_off");\n'
    '            presentIsRotRing=false;presentRotRingSlot=0;\n'
    '        }',
    '        if(!on) {\n'
    '            cancelWakeBacklightTimer();\n'
    '            ++wakeEpoch;\n'
    '            displayBlankedByHost=true;\n'
    '            clearBootSplashBlack();\n'
    '            if(elden_dpu_direct::isActive())elden_dpu_direct::revertToSplash("backlight_off");\n'
    '            presentIsRotRing=false;presentRotRingSlot=0;\n'
    '        } else {\n'
    '            displayBlankedByHost=false;\n'
    '        }',
    'NativeLegacyDisplay.cpp G11-WAKE notifyBacklightDisplay(false) cancel timer + bump wakeEpoch',
)
# G11-WAKE: REMOVE 250ms wake_backlight fallback=1 auto-on; keep black on timeout & require valid fence+latch!
disp_src = rep_once(
    disp_src,
    '    void wakeBacklightTimeout() {\n'
    '        if(!pendingWakeBacklight)return;\n'
    '        pendingWakeBacklight=false;\n'
    '        wakeBacklightSettleFrames=0;\n'
    '        if(backlightBlanked) {\n'
    '            ++wakeBacklightFallbackCount;\n'
    '            IOLog("\\nELDEN_DISPLAY wake_backlight fallback=1 count=%llu\\n",wakeBacklightFallbackCount);\n'
    '            notifyBacklightDisplay(true);\n'
    '        }\n'
    '    }\n'
    '    void completeWakeBacklightIfPending() {\n'
    '        if(backlightBlanked && !pendingWakeBacklight) {\n'
    '            /* H18e: blank_swap wake never hits setPowerState(1), so arm wake-settle\n'
    '             * on the first non-blank wake frame while keeping backlight OFF, and flip\n'
    '             * elden_screen_off_state=0 early so SensorPageNativeHid replays orientation\n'
    '             * before the backlight illuminates. */\n'
    '            uint32_t sf=3u;\n'
    '            (void)PE_parse_boot_argn("elden-wake-settle-frames",&sf,sizeof(sf));\n'
    '            if(sf>8u)sf=8u;\n'
    '            if(sf>0u) {\n'
    '                updateScreenPowerState(true);\n'
    '                pendingWakeBacklight=true;\n'
    '                wakeBacklightSettleFrames=static_cast<uint8_t>(sf);\n'
    '                if(wakeBacklightTimer)wakeBacklightTimer->setTimeoutMS(250);\n'
    '                IOLog("\\nELDEN_DISPLAY wake_settle armed=1 frames=%u\\n",sf);\n'
    '                return;\n'
    '            }\n'
    '        }\n'
    '        if(pendingWakeBacklight) {\n'
    '            if(wakeBacklightSettleFrames>0) {\n'
    '                --wakeBacklightSettleFrames;\n'
    '                return;\n'
    '            }\n'
    '            cancelWakeBacklightTimer();\n'
    '            ++wakeBacklightPresentCount;\n'
    '            IOLog("\\nELDEN_DISPLAY wake_settle done=1 count=%llu\\n",wakeBacklightPresentCount);\n'
    '        }\n'
    '        if(backlightBlanked)notifyBacklightDisplay(true);\n'
    '    }',
    '    void wakeBacklightTimeout() {\n'
    '        /* G11-WAKE: NEVER force backlight ON on timeout over a blank/stale screen.\n'
    '         * Hold black until a real wakeEpoch-matched, fence-retired, DPU-latched frame arrives. */\n'
    '        if(!pendingWakeBacklight)return;\n'
    '        ++wakeBacklightFallbackCount;\n'
    '        IOLog("\\nELDEN_DISPLAY wake_backlight timeout_hold_black=1 epoch=%u armed=%u blank=%u count=%llu\\n",\n'
    '            wakeEpoch,wakeArmedEpoch,displayBlankedByHost?1u:0u,wakeBacklightFallbackCount);\n'
    '        if(displayBlankedByHost) {\n'
    '            pendingWakeBacklight=false;\n'
    '            wakeBacklightSettleFrames=0;\n'
    '        }\n'
    '    }\n'
    '    void completeWakeBacklightIfPending(bool fenceRetired=true,bool latchedOk=true) {\n'
    '        if(!fenceRetired || !latchedOk)return;\n'
    '        if(backlightBlanked && !pendingWakeBacklight) {\n'
    '            /* First real non-blank frame after sleep: clear blank latch, arm wakeEpoch,\n'
    '             * notify sensor HID early, and require 1 fresh post-wake latched frame. */\n'
    '            uint32_t sf=1u;\n'
    '            (void)PE_parse_boot_argn("elden-wake-settle-frames",&sf,sizeof(sf));\n'
    '            if(sf>8u)sf=8u;\n'
    '            displayBlankedByHost=false;\n'
    '            wakeArmedEpoch=wakeEpoch;\n'
    '            if(sf>0u) {\n'
    '                updateScreenPowerState(true);\n'
    '                pendingWakeBacklight=true;\n'
    '                wakeBacklightSettleFrames=static_cast<uint8_t>(sf);\n'
    '                if(wakeBacklightTimer)wakeBacklightTimer->setTimeoutMS(250);\n'
    '                IOLog("\\nELDEN_DISPLAY wake_settle armed=1 epoch=%u frames=%u\\n",wakeArmedEpoch,sf);\n'
    '                return;\n'
    '            }\n'
    '        }\n'
    '        if(pendingWakeBacklight) {\n'
    '            if(displayBlankedByHost || wakeArmedEpoch!=wakeEpoch) {\n'
    '                cancelWakeBacklightTimer();\n'
    '                return;\n'
    '            }\n'
    '            if(wakeBacklightSettleFrames>0) {\n'
    '                --wakeBacklightSettleFrames;\n'
    '                return;\n'
    '            }\n'
    '            cancelWakeBacklightTimer();\n'
    '            ++wakeBacklightPresentCount;\n'
    '            IOLog("\\nELDEN_DISPLAY wake_settle done=1 epoch=%u count=%llu\\n",wakeEpoch,wakeBacklightPresentCount);\n'
    '        }\n'
    '        if(backlightBlanked && !displayBlankedByHost)notifyBacklightDisplay(true);\n'
    '    }',
    'NativeLegacyDisplay.cpp G11-WAKE remove 250ms fallback + enforce wakeEpoch/fence/latch gate',
)
# G11-WAKE: In setPowerState(0) bump wakeEpoch & set displayBlankedByHost; in setPowerState(1) record wakeArmedEpoch
disp_src = rep_once(
    disp_src,
    '        if(ordinal==0) {\n'
    '            cancelWakeBacklightTimer();',
    '        if(ordinal==0) {\n'
    '            cancelWakeBacklightTimer();\n'
    '            ++wakeEpoch;\n'
    '            displayBlankedByHost=true;',
    'NativeLegacyDisplay.cpp G11-WAKE setPowerState(0) bump wakeEpoch',
)
disp_src = rep_once(
    disp_src,
    '            if(backlightBlanked) {\n'
    '                unsigned settle=2u;\n'
    '                (void)PE_parse_boot_argn("elden-wake-settle-frames",&settle,sizeof(settle));\n'
    '                if(settle>8u)settle=8u;\n'
    '                wakeBacklightSettleFrames=(uint8_t)settle;\n'
    '                if(wakeBacklightTimer) {\n'
    '                    pendingWakeBacklight=true;\n'
    '                    wakeBacklightTimer->setTimeoutMS(250);\n'
    '                } else {\n'
    '                    wakeBacklightSettleFrames=0;\n'
    '                    notifyBacklightDisplay(true);\n'
    '                }\n'
    '            }',
    '            displayBlankedByHost=false;\n'
    '            if(backlightBlanked) {\n'
    '                unsigned settle=1u;\n'
    '                (void)PE_parse_boot_argn("elden-wake-settle-frames",&settle,sizeof(settle));\n'
    '                if(settle>8u)settle=8u;\n'
    '                wakeArmedEpoch=wakeEpoch;\n'
    '                wakeBacklightSettleFrames=(uint8_t)settle;\n'
    '                pendingWakeBacklight=true;\n'
    '                if(wakeBacklightTimer)wakeBacklightTimer->setTimeoutMS(250);\n'
    '            }',
    'NativeLegacyDisplay.cpp G11-WAKE setPowerState(1) arm wakeArmedEpoch without instant fallback',
)
# G11-WAKE: In blank_swap (!surface) ALSO cancel pending wake timer & bump wakeEpoch!
# G11-ROT-C: If effTakeoverReq==request, adopt validated swapEffectiveSurfaces[0] cleanly!
disp_src = rep_once(
    disp_src,
    '        OSObject *surface=nullptr;\n'
    '        memcpy(&surface,reinterpret_cast<const unsigned char *>(request)+2624,sizeof(surface));\n'
    '        if(!surface) {\n'
    '            if(elden_dpu_direct::isActive())elden_dpu_direct::revertToSplash("blank_swap");',
    '        OSObject *surface=nullptr;\n'
    '        memcpy(&surface,reinterpret_cast<const unsigned char *>(request)+kRequestSurfaces,sizeof(surface));\n'
    '        if(!surface && effTakeoverReq==request && effTakeoverSurf && effTakeoverSurf->metaCast("IOSurface")) {\n'
    '            surface=effTakeoverSurf;\n'
    '            effTakeoverReq=nullptr;effTakeoverSurf=nullptr;\n'
    '        }\n'
    '        if(!surface) {\n'
    '            cancelWakeBacklightTimer();\n'
    '            ++wakeEpoch;\n'
    '            displayBlankedByHost=true;\n'
    '            if(elden_dpu_direct::isActive())elden_dpu_direct::revertToSplash("blank_swap");',
    'NativeLegacyDisplay.cpp G11-WAKE blank_swap cancel timer + G11-ROT-C effTakeover adoption',
)
# G11-ROT-B: Honor per-request transform=1/3 ONLY on A2D rotate path (never direct scanout!)
disp_src = rep_once(
    disp_src,
    '        const unsigned turn=eldenRotateMode();',
    '        unsigned turn=eldenRotateMode();\n'
    '        if(turn==0u && rotReqPending==request && (rotReqTurn==1u || rotReqTurn==3u)) {\n'
    '            turn=rotReqTurn;\n'
    '        }\n'
    '        if(rotReqPending==request) {rotReqPending=nullptr;rotReqTurn=0u;}',
    'NativeLegacyDisplay.cpp G11-ROT-B apply validated per-request transform=1/3 to A2D turn',
)
# G11-ROT-A: Link swap_id into W51S30-ROT_FLIP (gpuWrote) and finishTransfer!
disp_src = rep_once(
    disp_src,
    '                IOLog("\\nW51S30-ROT_FLIP frame=%u pa=%llx flags=0x%x surf=%u/%u glob=%u/%u strict=%u\\n",\n'
    '                    fenceReportCount,(unsigned long long)firstPa,(unsigned)e1Flags,\n'
    '                    e1SurfTarget[0],sfi.ring_done[0],fenceTarget,retired,strictFence);',
    '                IOLog("\\nW51S30-ROT_FLIP swap_id=%u frame=%u pa=%llx flags=0x%x surf=%u/%u glob=%u/%u strict=%u\\n",\n'
    '                    eldenSwapId21H461(request),fenceReportCount,(unsigned long long)firstPa,(unsigned)e1Flags,\n'
    '                    e1SurfTarget[0],sfi.ring_done[0],fenceTarget,retired,strictFence);',
    'NativeLegacyDisplay.cpp G11-ROT-A correlate swap_id in W51S30-ROT_FLIP',
)
disp_src = rep_once(
    disp_src,
    '        if(accepted)addValidated(request);else removeValidated(request);\n'
    '        native_legacy_swap_validation_observed(accepted,reason,request,surface);return accepted;',
    '        /* G11-ROT-B: Conditional safe single-layer transform=1/3 A2D rotate bypass\n'
    '         * (strictly keeps IOMFBSupportsRotation=0 and transform=0 165Hz direct scanout untouched). */\n'
    '        if(!accepted && reason==7 && enabled==1 && logicalPM && primary && bootMapping && request && surface) {\n'
    '            unsigned rotA2d=1u;(void)PE_parse_boot_argn("elden-rot-a2d",&rotA2d,sizeof(rotA2d));\n'
    '            const uint32_t xform0=word(kRequestTransforms)&7u;\n'
    '            uint32_t dw=0,dh=0;getDisplayDimensions(&dw,&dh);\n'
    '            if(rotA2d && (xform0==1u || xform0==3u) && dw && dh && elden_gpu_rotate_present) {\n'
    '                const uint64_t sw=native_legacy_surface_width(surface),sh=native_legacy_surface_height(surface);\n'
    '                const uint64_t sbpr=native_legacy_surface_stride(surface),salloc=native_legacy_surface_allocation(surface);\n'
    '                IOMemoryDescriptor *smem=native_legacy_surface_descriptor(surface);\n'
    '                const bool dimsOk=(sw>=dh && sh>=dw) || (sw>=dw && sh>=dh);\n'
    '                if(dimsOk && nativeBgra(native_legacy_surface_format(surface),native_legacy_surface_planes(surface)) &&\n'
    '                   smem && smem->metaCast("IOMemoryDescriptor") &&\n'
    '                   native_legacy_surface_bounds((uint32_t)sw,(uint32_t)sh,sbpr,salloc,smem->getLength())) {\n'
    '                    rotReqPending=request;rotReqTurn=xform0;\n'
    '                    reason=0;accepted=true;\n'
    '                }\n'
    '            }\n'
    '        }\n'
    '        /* G11-ROT-C: Conditional validated swapEffectiveSurfaces takeover for unupdated layer (not blank swap). */\n'
    '        OSObject *effSurf0=nullptr;\n'
    '        uint32_t effXform0=0u;\n'
    '        memcpy(&effSurf0,reinterpret_cast<const unsigned char *>(this)+kLegacyEffectiveSurfaces,sizeof(effSurf0));\n'
    '        memcpy(&effXform0,reinterpret_cast<const unsigned char *>(this)+kLegacyEffectiveTransforms,sizeof(effXform0));\n'
    '        if(!accepted && !surface && enabled==1 && logicalPM && primary && bootMapping && request &&\n'
    '           word(kRequestMasks)==0u && word(kRequestMasks+4u)==0u && effSurf0 && effSurf0->metaCast("IOSurface") && (effXform0&7u)==0u) {\n'
    '            uint32_t dw=0,dh=0;getDisplayDimensions(&dw,&dh);\n'
    '            IOMemoryDescriptor *emem=native_legacy_surface_descriptor(effSurf0);\n'
    '            if(dw && dh && native_legacy_surface_width(effSurf0)>=dw && native_legacy_surface_height(effSurf0)>=dh &&\n'
    '               nativeBgra(native_legacy_surface_format(effSurf0),native_legacy_surface_planes(effSurf0)) &&\n'
    '               emem && emem->metaCast("IOMemoryDescriptor") &&\n'
    '               native_legacy_surface_bounds(dw,dh,native_legacy_surface_stride(effSurf0),native_legacy_surface_allocation(effSurf0),emem->getLength())) {\n'
    '                effTakeoverReq=request;effTakeoverSurf=effSurf0;\n'
    '                surface=effSurf0;reason=0;accepted=true;\n'
    '                static volatile uint32_t effTakeCount=0u;\n'
    '                const uint32_t tc=__atomic_add_fetch(&effTakeCount,1u,__ATOMIC_RELAXED);\n'
    '                if(tc<=16u || (tc&127u)==0u) {\n'
    '                    IOLog("\\nELDEN_DISPLAY eff_takeover count=%u swap_id=%u eff_sid=%u\\n",\n'
    '                        tc,eldenSwapId21H461(request),eldenSurfaceId21H461(effSurf0));\n'
    '                }\n'
    '            }\n'
    '        }\n'
    '        /* G11-ROT-A: Statically verified 21H461 read-only SWAP_TRACE (rate-limited, 0 raw pointers). */\n'
    '        if(request) {\n'
    '            const uint32_t swId=eldenSwapId21H461(request);\n'
    '            const uint32_t xform0=word(kRequestTransforms);\n'
    '            const uint32_t subSid=eldenSurfaceId21H461(surface);\n'
    '            const uint32_t effSid=eldenSurfaceId21H461(effSurf0);\n'
    '            const bool interesting=(xform0!=0u) || (effXform0!=0u) || (effSid!=0u && effSid!=subSid) || (!accepted);\n'
    '            const uint32_t sc=++lastSwapTraceCount;\n'
    '            const bool emit=(sc<=8u) || ((sc&511u)==0u) || (interesting && (++lastSwapTraceAnomCount<=32u));\n'
    '            if(emit) {\n'
    '                uint32_t r0[4]={},r1[4]={};\n'
    '                memcpy(r0,bytes+kRequestRect0,sizeof(r0));memcpy(r1,bytes+kRequestRect1,sizeof(r1));\n'
    '                const uint64_t sw=surface?native_legacy_surface_width(surface):0ull;\n'
    '                const uint64_t sh=surface?native_legacy_surface_height(surface):0ull;\n'
    '                const uint64_t sbpr=surface?native_legacy_surface_stride(surface):0ull;\n'
    '                const uint64_t ew=(effSurf0&&effSurf0->metaCast("IOSurface"))?native_legacy_surface_width(effSurf0):0ull;\n'
    '                const uint64_t eh=(effSurf0&&effSurf0->metaCast("IOSurface"))?native_legacy_surface_height(effSurf0):0ull;\n'
    '                const uint64_t ebpr=(effSurf0&&effSurf0->metaCast("IOSurface"))?native_legacy_surface_stride(effSurf0):0ull;\n'
    '                IOLog("\\nELDEN_DISPLAY SWAP_TRACE swap_id=%u acc=%u r=%u xform0=%u eff_xform0=%u sub_sid=%u eff_sid=%u sub=%llux%llu/%llu eff=%llux%llu/%llu src=%u,%u,%u,%u dst=%u,%u,%u,%u m=%x/%x/%x\\n",\n'
    '                    swId,accepted?1u:0u,reason,xform0,effXform0,subSid,effSid,\n'
    '                    (unsigned long long)sw,(unsigned long long)sh,(unsigned long long)sbpr,\n'
    '                    (unsigned long long)ew,(unsigned long long)eh,(unsigned long long)ebpr,\n'
    '                    r0[0],r0[1],r0[2],r0[3],r1[0],r1[1],r1[2],r1[3],\n'
    '                    word(kRequestMasks),word(kRequestMasks+4u),word(kRequestMasks+8u));\n'
    '            }\n'
    '        }\n'
    '        if(accepted)addValidated(request);else removeValidated(request);\n'
    '        native_legacy_swap_validation_observed(accepted,reason,request,surface);return accepted;',
    'NativeLegacyDisplay.cpp G11-ROT-A SWAP_TRACE + G11-ROT-B A2D xform=1/3 + G11-ROT-C eff surface',
)
disp_cpp = WORK / 'NativeLegacyDisplay.cpp'
disp_cpp.write_text(disp_src, encoding='utf-8')

dcmd = strip_ubsan_and_fp(list(nres[str(disp_idx)]['command']))
dov = json.loads((H18C / 'disp-compile-h18c.overlay.json').read_text('utf-8'))
main_abi = MAIN_REPO / 'profiles/v91/native-build/extra/c03770f68027/OriginalLegacyFramebufferABI.h'
patch_vfs_overlay(dov, {'NativeLegacyDisplay.cpp': str(disp_cpp), 'OriginalLegacyFramebufferABI.h': str(main_abi)})
dov_p = WORK / 'disp-h32.overlay.json'
dov_p.write_text(json.dumps(dov), encoding='utf-8')
dcmd[dcmd.index('-ivfsoverlay') + 1] = str(dov_p)
raw_disp = WORK / 'NativeLegacyDisplay.raw.o'
dcmd[dcmd.index('-o') + 1] = str(raw_disp)
ins_d = dcmd.index('-cc1') + 1
dcmd = dcmd[:ins_d] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(MAIN_REPO / 'profiles/v91/native-build/extra/c03770f68027'),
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
run(dcmd, 'disp-compile-h32', WORK, cwd=WORK, env=env)
assert_zero_fp_simd_obj(raw_disp, 'NativeLegacyDisplay.raw.o')
late_disp = WORK / 'NativeLegacyDisplay.late.o'
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp',
    str(raw_disp), str(late_disp),
], 'disp-late-h32', WORK)
assert mod_init_size(late_disp) == 0
disp_b = late_disp.read_bytes()
assert b'ELDEN_DISPLAY SWAP_TRACE' in disp_b, 'G11-ROT-A FATAL: SWAP_TRACE missing in NativeLegacyDisplay.late.o'
assert b'wake_backlight timeout_hold_black=1' in disp_b, 'G11-WAKE FATAL: timeout_hold_black missing'
assert b'wake_backlight fallback=1' not in disp_b, 'G11-WAKE FATAL: old 250ms fallback=1 still present!'
print('[PASS] 3e3 NativeLegacyDisplay.late.o rebuilt (G11-WAKE strict gate + G11-ROT-A/B/C, 0 FP/SIMD, mod_init=0)', flush=True)

disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H28B_WORK / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(late_disp), str(late_aks), str(new_eg_obj), str(new_hg_obj), str(late_hid), str(new_rt_obj), str(dmaroute_obj)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] 3/7 libNativeLegacyDisplay.late.a rebuilt (G11-WAKE + G11-ROT-A/B/C + G11-USB-COEX + G9-01/02 + AKS + HidGlue + Pen, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 3g. libEldenWake.a (G11-WAKE Root Cause A: recompile wake_W3WakeProbe.o against
#     current drivers/EldenNvt36536/Protocol.h with fast_page/last_page so
#     ELDEN_WAKE ready=1, nvt_0x50_13=1, nvt_0x50_11=1!)
# ---------------------------------------------------------------------------
wake_ar_dir = WORK / 'wake_ar'
wake_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(W3_WAKE_AR)], 'wake-extract-h32', WORK, cwd=wake_ar_dir)
wk_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in wk_cmd:
    wki = wk_cmd.index('-ivfsoverlay') + 1
    wkov = json.loads(pathlib.Path(wk_cmd[wki]).read_text('utf-8'))
    wkov['fallthrough'] = True
    wkov_p = WORK / 'W3WakeProbe.overlay.json'
    wkov_p.write_text(json.dumps(wkov), encoding='utf-8')
    wk_cmd[wki] = str(wkov_p)
for i in range(len(wk_cmd) - 1, -1, -1):
    if wk_cmd[i].endswith('/NativeHidInput.cpp'):
        wk_cmd[i] = str(MAIN_REPO / 'drivers/EldenWake/W3WakeProbe.cpp')
        break
raw_wk = WORK / 'wake_W3WakeProbe.raw.o'
new_wk = wake_ar_dir / 'wake_W3WakeProbe.o'
wk_cmd[wk_cmd.index('-o') + 1] = str(raw_wk)
ins_wk = wk_cmd.index('-cc1') + 1
wk_cmd = wk_cmd[:ins_wk] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(MAIN_REPO / 'drivers/EldenWake'),
    '-I', str(MAIN_REPO / 'drivers/EldenNvt36536'),
    '-I', str(MAIN_REPO / 'package'),
    '-I', str(MAIN_REPO / 'soc/sm8750/include'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + wk_cmd[ins_wk:]
run(wk_cmd, 'wake-w3probe-compile-h32', WORK, cwd=disp_cwd, env=env)
if mod_init_size(raw_wk):
    run([str(LLVM_OBJCOPY), '--remove-section=__DATA,__mod_init_func', str(raw_wk), str(new_wk)], 'wake-w3probe-strip-h32', WORK)
else:
    shutil.copy2(raw_wk, new_wk)
assert mod_init_size(new_wk) == 0
assert_zero_fp_simd_obj(new_wk, 'wake_W3WakeProbe.o')
wake_members = sorted(p.name for p in wake_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_wake_ar = wake_ar_dir / 'libEldenWake.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_wake_ar), *wake_members], 'wake-ar-h32', WORK, cwd=wake_ar_dir)
print('[PASS] 3g libEldenWake.a rebuilt (G11-WAKE W3WakeProbe.o current Protocol.h ABI, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 3f. libEldenBacklight.a (G10-04 SettledTrial flags 8||9 + G6-3 halt-power-off)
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
assert '(s->observed_flags==8||s->observed_flags==9)' in (MAIN_REPO / 'drivers/EldenBacklight/SettledTrial.h').read_text('utf-8')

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
    MAIN_REPO / 'drivers/EldenBacklight',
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
# Verify preprocessor picks up MAIN_REPO/drivers/EldenBacklight/SettledTrial.h (flags 8||9)
bl_pp_cmd = list(bl_cmd)
bl_pp_cmd[bl_pp_cmd.index('-emit-obj')] = '-E'
bl_pp_out = bl_dir / 'BacklightRuntime.ii'
bl_pp_cmd[bl_pp_cmd.index('-o') + 1] = str(bl_pp_out)
run(bl_pp_cmd, 'bl-preprocess-h31', bl_dir, cwd=disp_cwd, env=env)
assert '(s->observed_flags==8||s->observed_flags==9)' in bl_pp_out.read_text('utf-8'), 'G10-04 FATAL: SettledTrial.h flags 8||9 not picked up!'
run(bl_cmd, 'bl-compile-h31', bl_dir, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_BacklightRuntime.cpp',
    str(bl_raw_o), str(bl_late_o),
], 'bl-late-h31', bl_dir)
assert mod_init_size(bl_late_o) == 0
assert_zero_fp_simd_obj(bl_late_o, 'BacklightRuntime.late.o')
bl_nm = subprocess.check_output([str(LLVM_NM), '-g', str(bl_late_o)], text=True)
assert 'T _elden_backlight_power_off_for_halt' in bl_nm
assert b'ELDEN_BACKLIGHT halt-power-off' in bl_late_o.read_bytes()
bl_ar_dir = bl_dir / 'ar'
bl_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(W52S5B_WORK / 'backlight/libEldenBacklight.a')], 'bl-extract-h31', bl_dir, cwd=bl_ar_dir)
shutil.copy2(bl_late_o, bl_ar_dir / 'BacklightRuntime.late.o')
bl_members = sorted(p.name for p in bl_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_bl_ar = bl_dir / 'libEldenBacklight.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_bl_ar), *bl_members], 'bl-ar-h31', bl_dir, cwd=bl_ar_dir)
print('[PASS] 3f libEldenBacklight.a rebuilt (G10-04 SettledTrial flags 8||9 + G6-3 halt-power-off, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 4. libEldenGpu.a:
#    - G8-00c: ArmSmmu4K PR #6 with 100% UNMODIFIED ArmSmmu4KLive.h ABI!
#      Runs host C ABI & functional self-test before archiving!
#    - Preserves Adreno740 PR #39 bothRingsFencesLockFree + elden-smmu-huge=1 opt-in
# ---------------------------------------------------------------------------
gpu_hdrs = WORK / 'gpu_hdrs'
shutil.copytree(H16S / 'gpu_derived_hdrs', gpu_hdrs)

smmu_dir = WORK / 'smmu_src'
shutil.copytree(W46S1 / 'kernel/gpu_pinned/sources/smmu', smmu_dir)
orig_smmu_h_sha = hashlib.sha256((smmu_dir / 'ArmSmmu4KLive.h').read_bytes()).hexdigest()
run(['patch', '-p1', '-i', str(MAIN_REPO / 'patches/0020-arm-smmu-4k-pr6-2m-64k-hugepages.patch')], 'smmu-pr6-patch-h30', WORK, cwd=smmu_dir)
# G8-00c hard invariant: ArmSmmu4KLive.h MUST be 100% byte-for-byte identical to W46S1!
assert hashlib.sha256((smmu_dir / 'ArmSmmu4KLive.h').read_bytes()).hexdigest() == orig_smmu_h_sha, (
    'G8-00c FATAL: ArmSmmu4KLive.h was modified! Struct ABI break would recur!'
)

smmu_live_c = smmu_dir / 'ArmSmmu4KLive.c'
smmu_txt = smmu_live_c.read_text('utf-8')
smmu_txt = rep_once(
    smmu_txt,
    '#define CONTIG_BIT (UINT64_C(1)<<52)',
    '#define CONTIG_BIT (UINT64_C(1)<<52)\n'
    '/* H30 (G8-00c + B3-1 G2-02c): opt-in gate + ABI-safe hugepage counters (ArmSmmu4KLiveResult unchanged!). */\n'
    'volatile uint32_t elden_smmu_huge_enabled = 0u;\n'
    'volatile uint64_t elden_smmu_huge_stats[4] = {0, 0, 0, 0};',
    'ArmSmmu4KLive.c elden_smmu_huge_enabled + stats decl',
)
smmu_txt = rep_once(
    smmu_txt,
    'static int can_l2_block(const ArmSmmu4KRange *r,uint64_t va)\n{',
    'static int can_l2_block(const ArmSmmu4KRange *r,uint64_t va)\n{\n'
    '    if(!__atomic_load_n(&elden_smmu_huge_enabled,__ATOMIC_RELAXED))return 0;',
    'ArmSmmu4KLive.c can_l2_block opt-in gate',
)
smmu_txt = rep_once(
    smmu_txt,
    'static int can_l3_contig(const ArmSmmu4KRange *r,uint64_t iova)\n{',
    'static int can_l3_contig(const ArmSmmu4KRange *r,uint64_t iova)\n{\n'
    '    if(!__atomic_load_n(&elden_smmu_huge_enabled,__ATOMIC_RELAXED))return 0;',
    'ArmSmmu4KLive.c can_l3_contig opt-in gate',
)
smmu_live_c.write_text(smmu_txt, encoding='utf-8')

# G8-00c Host C ABI verification test: verify sizeof(ArmSmmu4KLiveResult) == W46S1 and compile cleanly!
abi_test_c = WORK / 'test_smmu_abi.c'
abi_test_c.write_text(
    '#include <stdio.h>\n#include <stddef.h>\n#include "ArmSmmu4KLive.h"\n'
    'int main(void) { printf("SIZEOF=%zu\\n", sizeof(ArmSmmu4KLiveResult)); return 0; }\n',
    encoding='utf-8',
)
abi_bin_new = WORK / 'test_smmu_abi_new'
abi_bin_orig = WORK / 'test_smmu_abi_orig'
subprocess.run(['cc', '-I', str(smmu_dir), str(abi_test_c), '-o', str(abi_bin_new)], check=True)
subprocess.run(['cc', '-I', str(W46S1 / 'kernel/gpu_pinned/sources/smmu'), str(abi_test_c), '-o', str(abi_bin_orig)], check=True)
sz_new = subprocess.check_output([str(abi_bin_new)], text=True).strip()
sz_orig = subprocess.check_output([str(abi_bin_orig)], text=True).strip()
assert sz_new == sz_orig, f'G8-00c ABI mismatch: {sz_new} != {sz_orig}'
print(f'[PASS] G8-00c Host ABI test: ArmSmmu4KLiveResult {sz_new} == W46S1 {sz_orig} (0-byte delta!)', flush=True)

smmu_obj = WORK / 'ArmSmmu4KLive.o'
run([
    str(CLANG), '-target', 'arm64-apple-ios17.0',
    '-ffreestanding', '-O2', '-fno-stack-protector',
    '-mgeneral-regs-only',
    '-I', str(smmu_dir),
    '-c', str(smmu_live_c), '-o', str(smmu_obj),
], 'smmu-live-compile-h30', WORK, env=env)
assert_zero_fp_simd_obj(smmu_obj, 'ArmSmmu4KLive.o')
assert mod_init_size(smmu_obj) == 0

sub_h = gpu_hdrs / 'NativeAdrenoSubmit.h'
sub_h_txt = sub_h.read_text('utf-8')
sub_h_txt = rep_once(
    sub_h_txt,
    '    bool fenceProgress(uint32_t *submitted,uint32_t *retired,uint32_t *rings=nullptr);',
    '    bool fenceProgress(uint32_t *submitted,uint32_t *retired,uint32_t *rings=nullptr);\n'
    '    bool bothRingsFencesLockFree(uint32_t *r0_sub,uint32_t *r0_hw,uint32_t *r1_sub,uint32_t *r1_hw) const;',
    'NativeAdrenoSubmit.h bothRingsFencesLockFree decl',
)
sub_h.write_text(sub_h_txt, encoding='utf-8')

sub_cpp = WORK / 'NativeAdrenoSubmit.cpp'
sub_txt = (W46S1 / 'kernel/gpu_derived_hdrs/NativeAdrenoSubmit.cpp').read_text('utf-8')
sub_txt = rep_once(
    sub_txt,
    'bool NativeAdrenoSubmit::fenceProgress(uint32_t *submitted,uint32_t *retired,uint32_t *rings)\n{',
    'bool NativeAdrenoSubmit::bothRingsFencesLockFree(uint32_t *r0_sub,uint32_t *r0_hw,uint32_t *r1_sub,uint32_t *r1_hw) const\n'
    '{\n'
    '    if(!attached_ || poisoned_ || !r0_sub || !r0_hw || !r1_sub || !r1_hw)return false;\n'
    '    uint32_t done[2]={0,0};\n'
    '    const unsigned count=__atomic_load_n(&ring_count_,__ATOMIC_ACQUIRE);\n'
    '    if(!count || !rings_[0])return false;\n'
    '    if(rings_[0]->fenceValue(&done[0]))return false;\n'
    '    if(count>1 && rings_[1] && rings_[1]->fenceValue(&done[1]))return false;\n'
    '    const uint32_t s0=rings_[0]->lastSubmitted();\n'
    '    const uint32_t s1=(count>1 && rings_[1])?rings_[1]->lastSubmitted():0;\n'
    '    if(!s0 && !s1)return false;\n'
    '    *r0_sub=s0; *r0_hw=s0?done[0]:0;\n'
    '    *r1_sub=s1; *r1_hw=s1?done[1]:0;\n'
    '    return true;\n'
    '}\n'
    'bool NativeAdrenoSubmit::fenceProgress(uint32_t *submitted,uint32_t *retired,uint32_t *rings)\n{',
    'NativeAdrenoSubmit.cpp bothRingsFencesLockFree impl',
)
sub_cpp.write_text(sub_txt, encoding='utf-8')

pub_cpp = WORK / 'NativeAdrenoPublish.cpp'
pub_txt = (H24_WORK / 'NativeAdrenoPublish.cpp').read_text('utf-8')
pub_txt = rep_once(
    pub_txt,
    'extern "C" bool native_adreno_fences(uint32_t *submitted,uint32_t *retired)\n{\n    return native_adreno_fences_detail(submitted,retired,nullptr);\n}',
    'extern "C" bool native_adreno_fences(uint32_t *submitted,uint32_t *retired)\n{\n    return native_adreno_fences_detail(submitted,retired,nullptr);\n}\n'
    'extern "C" bool native_adreno_both_rings_fences(uint32_t *r0_sub,uint32_t *r0_hw,uint32_t *r1_sub,uint32_t *r1_hw)\n'
    '{\n'
    '    if(!g.published || !g.submit)return false;\n'
    '    return g.submit->bothRingsFencesLockFree(r0_sub,r0_hw,r1_sub,r1_hw);\n'
    '}\n'
    'extern "C" volatile uint32_t elden_smmu_huge_enabled;',
    'NativeAdrenoPublish.cpp export native_adreno_both_rings_fences + smmu huge decl',
)
pub_txt = rep_once(
    pub_txt,
    'extern "C" IOReturn native_adreno_publish(NativeAdrenoVm *vm,NativeAdrenoSubmit *submit,NativeAdrenoRing *ring,',
    'static void eldenInitSmmuHugeOptIn(void)\n'
    '{\n'
    '    uint32_t v=0u;\n'
    '    if(PE_parse_boot_argn("elden-smmu-huge",&v,sizeof(v)) && v==1u) {\n'
    '        __atomic_store_n(&elden_smmu_huge_enabled,1u,__ATOMIC_RELEASE);\n'
    '        IOLog("\\nELDEN_SMMU_HUGE enabled=1 (ArmSmmu4K PR#6 2MiB-L2 + 64KiB-L3-Contig)\\n");\n'
    '    }\n'
    '}\n'
    'extern "C" IOReturn native_adreno_publish(NativeAdrenoVm *vm,NativeAdrenoSubmit *submit,NativeAdrenoRing *ring,',
    'NativeAdrenoPublish.cpp eldenInitSmmuHugeOptIn helper',
)
pub_txt = rep_once(
    pub_txt,
    '    g.service=service;g.published=true;',
    '    eldenInitSmmuHugeOptIn();\n    g.service=service;g.published=true;',
    'NativeAdrenoPublish.cpp call eldenInitSmmuHugeOptIn',
)
pub_cpp.write_text(pub_txt, encoding='utf-8')


def compile_gpu_cpp(src_cpp: pathlib.Path, out_obj: pathlib.Path, log_name: str):
    gcmd = strip_ubsan_and_fp(list(nres[str(disp_idx)]['command']))
    gov = json.loads((H16S / 'gpu-runtime-compile-h16s.overlay.json').read_text('utf-8'))
    for r in gov['roots']:
        if r['name'].endswith('/NativeLegacyDisplay.cpp') or r['external-contents'].endswith('/EldenGpuRuntime.cpp'):
            r['external-contents'] = str(src_cpp)
    gov_p = WORK / f'{log_name}.overlay.json'
    gov_p.write_text(json.dumps(gov), encoding='utf-8')
    gcmd[gcmd.index('-ivfsoverlay') + 1] = str(gov_p)
    gcmd[gcmd.index('-o') + 1] = str(out_obj)
    for i in range(len(gcmd) - 1, -1, -1):
        if gcmd[i].endswith('.cpp'):
            gcmd[i] = str(src_cpp)
            break
    ins_g = gcmd.index('-cc1') + 1
    gcmd = gcmd[:ins_g] + [
        *MACRO_PREFIX_FLAGS,
        '-I', str(gpu_hdrs),
        '-I', str(smmu_dir),
        '-I', str(W37 / 'kernel/gpu_src'),
        '-I', str(W46S1 / 'kernel/gpu_pinned/sources/soc'),
        '-I', str(W46S1 / 'kernel/gpu_pinned/sources/soc/kits/Sm8750Platform'),
        '-I', str(W46S1 / 'kernel/gpu_pinned/sources/gpu'),
        '-I', str(W46S1 / 'kernel/gpu_pinned/sources/pm4'),
        '-I', str(W46S1 / 'kernel/gpu_pinned/sources/firmware'),
        '-I', str(W46S1 / 'kernel/gpu_fw'),
        '-I', str(W46S1 / 'kernel/gpu_pinned/sources/metal'),
        '-I', str(AGY_WT / 'drivers/EldenGpu'),
        '-I', str(AGY_WT / 'drivers/EldenGpu/upstream'),
        '-I', str(AGY_WT / 'soc/sm8750/include'),
        '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
        '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    ] + gcmd[ins_g:]
    run(gcmd, log_name, WORK, cwd=gpu_iokit_cwd, env=env)
    assert_zero_fp_simd_obj(out_obj, out_obj.name)


sub_obj = WORK / 'NativeAdrenoSubmit.o'
pub_obj = WORK / 'NativeAdrenoPublish.o'
compile_gpu_cpp(sub_cpp, sub_obj, 'gpu-submit-compile-h32')
compile_gpu_cpp(pub_cpp, pub_obj, 'gpu-publish-compile-h32')

# G11-SMOOTH-COLD: Rebuild EldenGpuRuntime.o from H26_WORK/EldenGpuRuntime.cpp (preserving
# H22/H25/H26 Frame-1 OPP 8 cold-wake + IFPC flushOobGpuLocked!) + 45s post-boot cold floor
# (OPP >= 8 + full DDR BW, elden-gpu-cold-floor-ms=45000) + steady-state active_min=5 & quietUs=800ms.
gpu_rt_src = (H26_WORK / 'EldenGpuRuntime.cpp').read_text('utf-8')
gpu_rt_src = rep_once(
    gpu_rt_src,
    'static constexpr uint32_t kEldenGpuDcvsActiveMinDefault=3u;',
    'static constexpr uint32_t kEldenGpuDcvsActiveMinDefault=5u;\n'
    'static constexpr uint32_t kEldenGpuDcvsColdFloorMsDefault=45000u;\n'
    'static constexpr uint32_t kEldenGpuDcvsColdFloorOpp=8u;\n'
    'static volatile uint64_t dcvsColdFloorUntilUs=0ULL;\n'
    'static volatile uint32_t dcvsColdFloorMs=kEldenGpuDcvsColdFloorMsDefault;',
    'EldenGpuRuntime.cpp G11-SMOOTH-COLD defaults & cold-floor state',
)
gpu_rt_src = rep_once(
    gpu_rt_src,
    '    const uint32_t cur=__atomic_load_n(&dcvsCurrentOpp,__ATOMIC_ACQUIRE);\n'
    '    /* H22 DCVS fix:',
    '    const uint32_t cur=__atomic_load_n(&dcvsCurrentOpp,__ATOMIC_ACQUIRE);\n'
    '    uint64_t coldUntil=__atomic_load_n(&dcvsColdFloorUntilUs,__ATOMIC_ACQUIRE);\n'
    '    if(!coldUntil) {\n'
    '        uint32_t cms=kEldenGpuDcvsColdFloorMsDefault;\n'
    '        (void)PE_parse_boot_argn("elden-gpu-cold-floor-ms",&cms,sizeof(cms));\n'
    '        if(cms>180000u)cms=180000u;\n'
    '        __atomic_store_n(&dcvsColdFloorMs,cms,__ATOMIC_RELEASE);\n'
    '        coldUntil=cms?(nowUs+uint64_t(cms)*1000ULL):1ULL;\n'
    '        __atomic_store_n(&dcvsColdFloorUntilUs,coldUntil,__ATOMIC_RELEASE);\n'
    '    }\n'
    '    const bool inColdFloor=(coldUntil>1ULL && nowUs<coldUntil);\n'
    '    const uint32_t effMin=(inColdFloor && kEldenGpuDcvsColdFloorOpp>actMin)?kEldenGpuDcvsColdFloorOpp:actMin;\n'
    '    /* H22 DCVS fix:',
    'EldenGpuRuntime.cpp G11-SMOOTH-COLD 45s cold-boot floor',
)
gpu_rt_src = rep_once(
    gpu_rt_src,
    '        } else if(want<actMin) {want=actMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '        else if(want>actMin && busyPct<=(topPct>15u?(topPct-15u):50u)) {\n'
    '            const uint32_t streak=__atomic_add_fetch(&dcvsDownStreak,1u,__ATOMIC_ACQ_REL);\n'
    '            if(streak>=4u) {want=want-1u;reason=3u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '        } else {__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '    } else if(quietUs>=400000ULL) {\n'
    '        want=1u;reason=4u;',
    '        } else if(want<effMin) {want=effMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '        else if(want>effMin && busyPct<=(topPct>15u?(topPct-15u):50u)) {\n'
    '            const uint32_t streak=__atomic_add_fetch(&dcvsDownStreak,1u,__ATOMIC_ACQ_REL);\n'
    '            if(streak>=4u) {want=want-1u;reason=3u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '        } else {__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '    } else if(inColdFloor && quietUs<1500000ULL) {\n'
    '        if(want<effMin) {want=effMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}\n'
    '    } else if(quietUs>=800000ULL) {\n'
    '        want=inColdFloor?effMin:1u;reason=4u;',
    'EldenGpuRuntime.cpp G11-SMOOTH-COLD effMin & 800ms quiet drop',
)
gpu_rt_cpp = WORK / 'EldenGpuRuntime.cpp'
gpu_rt_cpp.write_text(gpu_rt_src, encoding='utf-8')
gpu_rt_obj = WORK / 'EldenGpuRuntime.o'
compile_gpu_cpp(gpu_rt_cpp, gpu_rt_obj, 'gpu-runtime-compile-h32')

gpu_ar_dir = WORK / 'gpu_ar'
gpu_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H26_WORK / 'gpu_ar/libEldenGpu.a')], 'gpu-extract-h32', WORK, cwd=gpu_ar_dir)
assert mod_init_size(sub_obj) == mod_init_size(gpu_ar_dir / 'NativeAdrenoSubmit.o')
assert mod_init_size(pub_obj) == mod_init_size(gpu_ar_dir / 'NativeAdrenoPublish.o')
assert mod_init_size(smmu_obj) == mod_init_size(gpu_ar_dir / 'ArmSmmu4KLive.o')
assert mod_init_size(gpu_rt_obj) == mod_init_size(gpu_ar_dir / 'EldenGpuRuntime.o')
assert b'elden-gpu-cold-floor-ms' in gpu_rt_obj.read_bytes()
shutil.copy2(sub_obj, gpu_ar_dir / 'NativeAdrenoSubmit.o')
shutil.copy2(pub_obj, gpu_ar_dir / 'NativeAdrenoPublish.o')
shutil.copy2(smmu_obj, gpu_ar_dir / 'ArmSmmu4KLive.o')
shutil.copy2(gpu_rt_obj, gpu_ar_dir / 'EldenGpuRuntime.o')
gpu_members = sorted(p.name for p in gpu_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_gpu_ar = gpu_ar_dir / 'libEldenGpu.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_gpu_ar), *gpu_members], 'gpu-ar-h32', WORK, cwd=gpu_ar_dir)
print('[PASS] 4/7 libEldenGpu.a rebuilt (G11-SMOOTH-COLD 45s cold-floor + active_min=5 + G8-00c ArmSmmu4K PR#6 + PR#39, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 5. libEldenVideo.a (G8-00b: rebuild Sm8750Scm.o + PianoVideo.late.o with
#    PianoVideoScm* namespace prefix — ZERO collision with Sm8750GpuZap.o!)
# ---------------------------------------------------------------------------
vid_ar_dir = WORK / 'vid_ar'
vid_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H17_XMAS / 'vid_ar/libEldenVideo.a')], 'vid-extract-h30', WORK, cwd=vid_ar_dir)
vid_src_dir = MAIN_REPO / 'drivers/EldenVideo'
stage_inc = WORK / 'vid_stage_inc'
stage_common = WORK / 'vid_stage_common'
cshim_dir = WORK / 'vid_cshim'
stage_inc.mkdir()
stage_common.mkdir()
cshim_dir.mkdir()
for hdr in ('PianoFirmware.h', 'PianoExtraRamKernel.h', 'PianoExtraRamSysctl.h'):
    local = vid_src_dir / 'include' / hdr
    src = local if local.is_file() else (RESEARCH_PIANO / 'package/include' / hdr)
    shutil.copy2(src, stage_inc / hdr)
for fname in ('PianoFirmwareCore.h',):
    local = vid_src_dir / 'common' / fname
    src = local if local.is_file() else (RESEARCH_PIANO / 'package/common' / fname)
    shutil.copy2(src, stage_common / fname)
(cshim_dir / 'string.h').write_text(
    '#pragma once\n#include <stddef.h>\n'
    'void *memset(void *, int, size_t);\n'
    'void *memcpy(void *, const void *, size_t);\n'
    'int memcmp(const void *, const void *, size_t);\n',
    encoding='utf-8',
)
resource_dir = subprocess.check_output([str(CLANG), '-print-resource-dir'], text=True).strip()
scm_obj = vid_ar_dir / 'Sm8750Scm.o'
run([
    str(CLANG), '-target', 'arm64-apple-ios17.0', '-std=c11', '-O2',
    '-ffreestanding', '-fno-builtin', '-fno-stack-protector',
    '-mgeneral-regs-only', '-nostdinc',
    '-isystem', str(pathlib.Path(resource_dir) / 'include'),
    '-isystem', str(cshim_dir),
    '-I', str(vid_src_dir),
    '-I', str(vid_src_dir / 'include'),
    '-I', str(stage_inc),
    '-Wall', '-Wextra',
    '-c', str(vid_src_dir / 'Sm8750Scm.c'), '-o', str(scm_obj),
], 'vid-scm-compile-h30', WORK, env=env)
assert_zero_fp_simd_obj(scm_obj, 'Sm8750Scm.o')
assert mod_init_size(scm_obj) == 0

# Recompile PianoVideo.cpp -> PianoVideo.late.o using NativeHidInput cc1 template
pv_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in pv_cmd:
    pvi = pv_cmd.index('-ivfsoverlay') + 1
    pvov = json.loads(pathlib.Path(pv_cmd[pvi]).read_text('utf-8'))
    pvov['fallthrough'] = True
    pvov_p = WORK / 'PianoVideo.overlay.json'
    pvov_p.write_text(json.dumps(pvov), encoding='utf-8')
    pv_cmd[pvi] = str(pvov_p)
for i in range(len(pv_cmd) - 1, -1, -1):
    if pv_cmd[i].endswith('/NativeHidInput.cpp'):
        pv_cmd[i] = str(vid_src_dir / 'PianoVideo.cpp')
        break
raw_pv = WORK / 'PianoVideo.raw.o'
late_pv = vid_ar_dir / 'PianoVideo.late.o'
pv_cmd[pv_cmd.index('-o') + 1] = str(raw_pv)
ins_pv = pv_cmd.index('-cc1') + 1
pv_cmd = pv_cmd[:ins_pv] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(vid_src_dir),
    '-I', str(vid_src_dir / 'include'),
    '-I', str(vid_src_dir / 'common'),
    '-I', str(vid_src_dir / 'vt'),
    '-I', str(stage_inc),
    '-I', str(stage_common),
    '-I', '/root/xnu-tree/iokit',
    '-I', '/root/xnu-tree/bsd',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + pv_cmd[ins_pv:]
run(pv_cmd, 'vid-pianovideo-compile-h30', WORK, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_PianoVideo.cpp',
    str(raw_pv), str(late_pv),
], 'vid-pianovideo-late-h30', WORK)
assert mod_init_size(late_pv) == 0
assert_zero_fp_simd_obj(late_pv, 'PianoVideo.late.o')

# G8-00b Ironclad Symbol Check: ZERO _Sm8750ScmCall in PianoVideo.late.o & Sm8750Scm.o!
pv_nm = subprocess.check_output([str(LLVM_NM), str(late_pv)], text=True)
scm_nm = subprocess.check_output([str(LLVM_NM), str(scm_obj)], text=True)
assert '_Sm8750ScmCall' not in pv_nm and '_PianoVideoScmCall' in pv_nm, 'G8-00b FATAL: PianoVideo.late.o symbol check failed!'
assert '_Sm8750ScmCall' not in scm_nm and '_PianoVideoScmCall' in scm_nm, 'G8-00b FATAL: Sm8750Scm.o symbol check failed!'
for sym in ('_elden_smmu_video_route_write_lock', '_elden_smmu_video_route_write_unlock', '_elden_smmu_video_route_set_bank', '_elden_smmu_video_route_set_slot'):
    assert sym in pv_nm, f'G9-01 FATAL: PianoVideo.late.o missing {sym}'

# G11-VPU-YT: Recompile PianoVideoVTHost.o with verified 21H461 IOSurface offsets (kRootLockOff=0x138)
vth_cmd = strip_ubsan_and_fp(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in vth_cmd:
    vti = vth_cmd.index('-ivfsoverlay') + 1
    vtov = json.loads(pathlib.Path(vth_cmd[vti]).read_text('utf-8'))
    vtov['fallthrough'] = True
    vtov_p = WORK / 'PianoVideoVTHost.overlay.json'
    vtov_p.write_text(json.dumps(vtov), encoding='utf-8')
    vth_cmd[vti] = str(vtov_p)
for i in range(len(vth_cmd) - 1, -1, -1):
    if vth_cmd[i].endswith('/NativeHidInput.cpp'):
        vth_cmd[i] = str(vid_src_dir / 'vt/PianoVideoVTHost.cpp')
        break
raw_vth = WORK / 'PianoVideoVTHost.raw.o'
new_vth = vid_ar_dir / 'PianoVideoVTHost.o'
vth_cmd[vth_cmd.index('-o') + 1] = str(raw_vth)
ins_vth = vth_cmd.index('-cc1') + 1
vth_cmd = vth_cmd[:ins_vth] + [
    *MACRO_PREFIX_FLAGS,
    '-DPIANO_VIDEO_VT_IPADOS17_21H461_OFFSETS=1',
    '-I', str(vid_src_dir),
    '-I', str(vid_src_dir / 'include'),
    '-I', str(vid_src_dir / 'common'),
    '-I', str(vid_src_dir / 'vt'),
    '-I', str(stage_inc),
    '-I', str(stage_common),
    '-I', '/root/xnu-tree/iokit',
    '-I', '/root/xnu-tree/bsd',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + vth_cmd[ins_vth:]
run(vth_cmd, 'vid-vthost-compile-h32', WORK, cwd=disp_cwd, env=env)
if mod_init_size(raw_vth):
    run([str(LLVM_OBJCOPY), '--remove-section=__DATA,__mod_init_func', str(raw_vth), str(new_vth)], 'vid-vthost-strip-h32', WORK)
else:
    shutil.copy2(raw_vth, new_vth)
assert mod_init_size(new_vth) == 0
assert_zero_fp_simd_obj(new_vth, 'PianoVideoVTHost.o')
assert b'kernel surface id %u format %08x' in new_vth.read_bytes(), 'G11-VPU-YT FATAL: 21H461 kernelSurfaceFor not enabled in PianoVideoVTHost.o'

vid_members = sorted(p.name for p in vid_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_vid_ar = vid_ar_dir / 'libEldenVideo.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_vid_ar), *vid_members], 'vid-ar-h32', WORK, cwd=vid_ar_dir)
print('[PASS] 5/7 libEldenVideo.a rebuilt (G11-VPU-YT 21H461 kRootLockOff=0x138 + G8-00b PianoVideoScm* + G9-01 VideoRouteWriteGuard, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 5b. libEldenPcie.a:
#     - G9-01: Rebuild smmu_BootRoute.o from MAIN_REPO/drivers/EldenSmmu/BootRoute.c
#       (bounded Iris VPU 3.5 dynamic bank [64..82] & slots [100..127] + atomic rwlock)
#     - G8-09: Rebuild Station.o from H28_WORK/wifi_station with link-drop TX/EAPOL
#       reset + generation-scoped m1_gen/m3_seen_flag reset (fixes Control Center OFF->ON!)
# ---------------------------------------------------------------------------
pcie_ar_dir = WORK / 'pcie_ar'
pcie_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H28_WORK / 'pcie_ar/libEldenPcie.a')], 'pcie-extract-h30b', WORK, cwd=pcie_ar_dir)

# 5b-1. smmu_BootRoute.o (pure scalar C11 freestanding, 0 FP/SIMD, mod_init=0)
br_obj = WORK / 'smmu_BootRoute.o'
run([
    str(CLANG), '-target', 'arm64-apple-ios17.0', '-std=c11', '-O2',
    '-ffreestanding', '-fno-builtin', '-fno-stack-protector',
    '-mgeneral-regs-only', '-nostdinc',
    '-isystem', str(pathlib.Path(resource_dir) / 'include'),
    '-isystem', str(cshim_dir),
    '-I', str(MAIN_REPO / 'drivers/EldenSmmu'),
    '-Wall', '-Wextra',
    '-c', str(MAIN_REPO / 'drivers/EldenSmmu/BootRoute.c'), '-o', str(br_obj),
], 'smmu-bootroute-compile-h30b', WORK, env=env)
assert mod_init_size(br_obj) == 0
assert_zero_fp_simd_obj(br_obj, 'smmu_BootRoute.o')
br_nm = subprocess.check_output([str(LLVM_NM), '-g', str(br_obj)], text=True)
for sym in (
    '_elden_smmu_boot_route_expected',
    '_elden_smmu_route_read_lock',
    '_elden_smmu_route_read_unlock',
    '_elden_smmu_video_route_write_lock',
    '_elden_smmu_video_route_write_unlock',
    '_elden_smmu_video_route_set_bank',
    '_elden_smmu_video_route_set_slot',
    '_elden_smmu_usb_route_write_lock',
    '_elden_smmu_usb_route_write_unlock',
    '_elden_smmu_usb_route_set_bank',
    '_elden_smmu_usb_route_set_slot',
):
    assert sym in br_nm, f'G9-01/G11-USB-COEX FATAL: smmu_BootRoute.o missing {sym}'
shutil.copy2(br_obj, pcie_ar_dir / 'smmu_BootRoute.o')

# 5b-2. Station.o (G11-WIFI-DHCP zero-race ADDBA REO ping-pong + 8s post-assoc DHCP CAM hold
#       + screen-ON CAM + instant OFF->ON rejoin + G8-09/G10-07 EAPOL_M1_HOLD/REPLAY)
sta_build_dir = WORK / 'wifi_station'
shutil.copytree(H28_WORK / 'wifi_station', sta_build_dir)
# Sync updated WifiSta.h (StaEnv::reoqBa + baReoqBank ping-pong, eliminates 120Hz rec=2 exc=1 REO stall!)
shutil.copy2(
    MAIN_REPO / 'drivers/EldenWifi/portable/station/upstream/WifiSta.h',
    sta_build_dir / 'portable/station/upstream/WifiSta.h',
)
sta_cpp = sta_build_dir / 'portable/station/Station.cpp'
sta_src = sta_cpp.read_text('utf-8')
# G11-WIFI-DHCP: Allocate distinct alternate REO descriptor slab (reoqBa) per join
sta_src = rep_once(
    sta_src,
    '        environment.reoq=reoq_pool[reoq_slot++%8u];\n'
    '        for(uint32_t ri=0;ri<environment.reoq.bytes;++ri)environment.reoq.va[ri]=0;',
    '        const uint32_t slotA=reoq_slot++%8u;\n'
    '        const uint32_t slotB=reoq_slot++%8u;\n'
    '        environment.reoq=reoq_pool[slotA];\n'
    '        environment.reoqBa=reoq_pool[slotB];\n'
    '        for(uint32_t ri=0;ri<environment.reoq.bytes;++ri)environment.reoq.va[ri]=0;\n'
    '        for(uint32_t ri=0;ri<environment.reoqBa.bytes;++ri)environment.reoqBa.va[ri]=0;',
    'Station.cpp G11-WIFI-DHCP dual REO slab (reoq + reoqBa)',
)
# G11-WIFI-DHCP: Hold CAM active during initial 8s post-assoc DHCP window & while screen is ON
sta_src = rep_once(
    sta_src,
    '    if(mode==1u){\n'
    '        if(scr&&(upper||(now>=scr_since&&now-scr_since>=kPsScreenOffDelayMs)))want=1u;\n'
    '    }else if(mode>=2u){\n'
    '        if(upper||(scr&&now>=scr_since&&now-scr_since>=kPsScreenOffDelayMs))want=1u;\n'
    '    }',
    '    const bool dhcp_hold=(sta.associatedAt&&now>=sta.associatedAt&&(now-sta.associatedAt)<8000ull);\n'
    '    if(!dhcp_hold){\n'
    '        if(mode==1u){\n'
    '            if(scr&&(upper||(now>=scr_since&&now-scr_since>=kPsScreenOffDelayMs)))want=1u;\n'
    '        }else if(mode>=2u){\n'
    '            if(scr&&now>=scr_since&&now-scr_since>=kPsScreenOffDelayMs)want=1u;\n'
    '        }\n'
    '    }',
    'Station.cpp G11-WIFI-DHCP 8s DHCP CAM hold + screen-ON CAM',
)
sta_src = rep_once(
    sta_src,
    'static uint64_t rx_now,tx_ready_ms,m1_last_ms;\nstatic uint32_t m1_tx_seen;',
    'static uint64_t rx_now,tx_ready_ms,m1_last_ms;\n'
    'static uint32_t m1_tx_seen;\n'
    'static uint8_t m1_hold_frame[512];\n'
    'static uint32_t m1_hold_bytes,m1_hold_gen;',
    'Station.cpp G10-07 m1_hold_frame globals',
)
sta_src = rep_once(
    sta_src,
    '    if(!current&&live){\n'
    '        live=false;dpTxStop(dp);link_sent=false;',
    '    if(!current&&live){\n'
    '        live=false;dpTxStop(dp);for(uint32_t ti=0;ti<kDpTxBuffers;++ti)dp.tx[ti].busy=false;\n'
    '        tx_target_pdev=0;tx_ready_ms=0;m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;m1_hold_bytes=0;link_sent=false;',
    'Station.cpp G8-09/G10-07 link-drop TX/EAPOL state reset',
)
sta_src = rep_once(
    sta_src,
    '        if(!sta.vdevUp){m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;}',
    '        static uint32_t m1_gen=0;\n'
    '        if(!sta.vdevUp||m1_gen!=generation){m1_gen=generation;m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;if(!live)m1_hold_bytes=0;}',
    'Station.cpp G8-09/G10-07 generation-scoped EAPOL M1/M3 reset',
)
sta_src = rep_once(
    sta_src,
    '            const bool skip=!session||!dp.txReady||!sta.vdevUp||m3_seen_flag||tx_inflight||(m1_last_ms&&rx_now-m1_last_ms<m1_guard);\n'
    '            if(skip){const uint32_t sv[]={(uint32_t)(session!=0),(uint32_t)dp.txReady,(uint32_t)sta.vdevUp,(uint32_t)(m1_last_ms?rx_now-m1_last_ms:0)};diag_line("EAPOL_M1_SKIP sess/ready/up/dt",sv,4);return;}',
    '            if(session&&(!dp.txReady||!sta.vdevUp)&&!m3_seen_flag&&!m1_last_ms&&bytes<=sizeof(m1_hold_frame)){\n'
    '                for(uint32_t hi=0;hi<bytes;++hi)m1_hold_frame[hi]=frame[hi];m1_hold_bytes=bytes;m1_hold_gen=generation;\n'
    '                const uint32_t hv[]={bytes,(uint32_t)dp.txReady,(uint32_t)sta.vdevUp,generation};diag_line("EAPOL_M1_HOLD bytes/ready/up/gen",hv,4);return;\n'
    '            }\n'
    '            const bool skip=!session||!dp.txReady||!sta.vdevUp||m3_seen_flag||tx_inflight||(m1_last_ms&&rx_now-m1_last_ms<m1_guard);\n'
    '            if(skip){const uint32_t sv[]={(uint32_t)(session!=0),(uint32_t)dp.txReady,(uint32_t)sta.vdevUp,(uint32_t)(m1_last_ms?rx_now-m1_last_ms:0)};diag_line("EAPOL_M1_SKIP sess/ready/up/dt",sv,4);return;}',
    'Station.cpp G10-07 EAPOL_M1_HOLD deferred buffer',
)
sta_src = rep_once(
    sta_src,
    '        if(f->eapol&&live&&(!dp.txReady||!tx_ready_ms||rx_now-tx_ready_ms<300ull)){unlock();break;}',
    '        if(f->eapol&&live&&(!dp.txReady||!tx_ready_ms||rx_now-tx_ready_ms<50ull)){unlock();break;}',
    'Station.cpp G10-07 tighten M2 settle 300ms->50ms',
)
sta_src = rep_once(
    sta_src,
    '    if(pending&&connected&&sent&&ready&&!station_began&&!first_join_ready_ms){first_join_ready_ms=now+1500ull;}',
    '    if(pending&&connected&&sent&&ready&&!station_began&&!first_join_ready_ms){first_join_ready_ms=now+400ull;}',
    'Station.cpp G10-07 tighten first_join_ready_ms 1500ms->400ms',
)
sta_src = rep_once(
    sta_src,
    '    generation++;if(!generation)generation++;\n'
    '    leave_pending=false;user_leave=false;power_off=false;power_off_rejoin=false;',
    '    generation++;if(!generation)generation++;\n'
    '    tx_target_pdev=0;tx_ready_ms=0;m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;m1_hold_bytes=0;\n'
    '    leave_pending=false;user_leave=false;power_off=false;power_off_rejoin=false;',
    'Station.cpp G8-09/G10-07 reset EAPOL M1/M3 state on new profile',
)
sta_src = rep_once(
    sta_src,
    '        if(do_rejoin){\n'
    '            user_leave=false;profile_pending=true;\n'
    '            profile_revision++;generation++;if(!generation)generation++;',
    '        if(do_rejoin){\n'
    '            user_leave=false;profile_pending=true;\n'
    '            profile_revision++;generation++;if(!generation)generation++;\n'
    '            tx_target_pdev=0;tx_ready_ms=0;m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;m1_hold_bytes=0;',
    'Station.cpp G8-09/G10-07 reset EAPOL M1/M3 state on power-on rejoin',
)
sta_src = rep_once(
    sta_src,
    '    const uint32_t dp_seen=dpPoll(dp,{owner_io.owner,owner_io.read,owner_io.write},receive);',
    '    if(m1_hold_bytes&&dp.txReady&&sta.vdevUp&&live&&!m3_seen_flag&&!m1_last_ms&&m1_hold_gen==generation){\n'
    '        const uint32_t hb=m1_hold_bytes;m1_hold_bytes=0;\n'
    '        const uint32_t rv[]={hb,(uint32_t)dp.txReady,(uint32_t)sta.vdevUp,(uint32_t)(tx_ready_ms?now-tx_ready_ms:0)};\n'
    '        diag_line("EAPOL_M1_REPLAY bytes/ready/up/dt",rv,4);\n'
    '        receive(kDpRxEapol,m1_hold_frame,hb);\n'
    '    }\n'
    '    const uint32_t dp_seen=dpPoll(dp,{owner_io.owner,owner_io.read,owner_io.write},receive);',
    'Station.cpp G10-07 EAPOL_M1_REPLAY on dp.txReady+vdevUp',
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
], 'wifi-station-compile-h31', WORK, env=env)
assert mod_init_size(new_sta_obj) == 0
assert_zero_fp_simd_obj(new_sta_obj, 'Station.o')
assert b'station power off: rejoin armed' in new_sta_obj.read_bytes()
assert b'EAPOL_M1_REPLAY bytes/ready/up/dt' in new_sta_obj.read_bytes()
shutil.copy2(new_sta_obj, pcie_ar_dir / 'Station.o')

pcie_members = sorted(p.name for p in pcie_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_pcie_ar = pcie_ar_dir / 'libEldenPcie.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_pcie_ar), *pcie_members], 'pcie-ar-h30b', WORK, cwd=pcie_ar_dir)
print('[PASS] 6/6 libEldenPcie.a rebuilt (G9-01 smmu_BootRoute.o + G8-09 Station.o, 0 FP/SIMD, mod_init=0)', flush=True)


# ---------------------------------------------------------------------------
# 6. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
orig_fl = H26_WORK / 'link.filelist'
new_fl = WORK / 'link.filelist'
fl_lines = orig_fl.read_text('utf-8').splitlines()
ke_swapped = False
pr385_swapped = set()
out_fl = []
for ln in fl_lines:
    if ln.endswith('/kern_exec.o'):
        out_fl.append(str(ke_obj))
        ke_swapped = True
    else:
        replaced_pr385 = False
        for suffix, op in pr385_objs.items():
            if ln.endswith(suffix):
                out_fl.append(str(op))
                pr385_swapped.add(suffix)
                replaced_pr385 = True
                break
        if not replaced_pr385:
            out_fl.append(ln)
assert ke_swapped, 'Failed to swap kern_exec.o in link.filelist'
assert len(pr385_swapped) == len(pr385_objs), f'Failed to swap PR #385 objs: got {pr385_swapped}'
new_fl.write_text('\n'.join(out_fl) + '\n', encoding='utf-8')

lc = json.loads((H28B_WORK / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'fl': False, 'disp': False, 'bl': False, 'wake': False, 'ufs': False, 'gpu': False, 'vid': False, 'pcie': False}
for a in lc:
    if skip_next:
        skip_next = False
        continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]
        skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(new_fl)]
        skip_next = True
        swaps['fl'] = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}')
        swaps['disp'] = True
    elif 'libEldenBacklight.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_bl_ar}')
        swaps['bl'] = True
    elif 'libEldenWake.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_wake_ar}')
        swaps['wake'] = True
    elif 'libShengUfs.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_ufs_ar}')
        swaps['ufs'] = True
    elif 'libEldenGpu.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_gpu_ar}')
        swaps['gpu'] = True
    elif 'libEldenVideo.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_vid_ar}')
        swaps['vid'] = True
    elif 'libEldenPcie.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_pcie_ar}')
        swaps['pcie'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing link swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h32-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824, f'Expected native.macho mod_init=824, got {mod_init_size(native_macho)}'

# G8-00a, G8-00b, G11-APPREGD, G11-WAKE, G11-ROT-A, G11-USB-COEX Ironclad Binary Checks on final linked native.macho!
nm_bytes = native_macho.read_bytes()
assert launchd_sig_bytes in nm_bytes, 'G8-00a FATAL: H26 launchd.plist signature bytes NOT in native.macho!'
assert NEW_APPREGD_CDHASH in nm_bytes, 'G11-APPREGD FATAL: NEW_APPREGD_CDHASH NOT in native.macho!'
assert b'ELDEN_DISPLAY SWAP_TRACE' in nm_bytes, 'G11-ROT-A FATAL: SWAP_TRACE NOT in native.macho!'
assert b'wake_backlight timeout_hold_black=1' in nm_bytes, 'G11-WAKE FATAL: timeout_hold_black NOT in native.macho!'
assert b'wake_backlight fallback=1' not in nm_bytes, 'G11-WAKE FATAL: stale fallback=1 still in native.macho!'
assert b'ELDEN_TOUCH_DMA route-mismatch' in nm_bytes, 'G11-USB-COEX FATAL: route-mismatch log NOT in native.macho!'
assert b'elden-gpu-cold-floor-ms' in nm_bytes, 'G11-SMOOTH-COLD FATAL: cold-floor NOT in native.macho!'
nm_syms = subprocess.check_output([str(LLVM_NM), str(native_macho)], text=True)
assert ' _PianoVideoScmCall' in nm_syms, 'G8-00b FATAL: _PianoVideoScmCall missing from native.macho!'
assert ' _elden_smmu_huge_stats' in nm_syms, 'G8-00c FATAL: _elden_smmu_huge_stats missing from native.macho!'
assert ' _elden_smmu_usb_route_set_bank' in nm_syms, 'G11-USB-COEX FATAL: _elden_smmu_usb_route_set_bank missing from native.macho!'
for sym in (
    ' _elden_smmu_route_read_lock',
    ' _elden_smmu_video_route_write_lock',
    ' _elden_smmu_video_route_set_bank',
    ' _elden_smmu_video_route_set_slot',
    ' _elden_bluetooth_inspect_start',
    ' _elden_wcn_power_start',
):
    assert sym in nm_syms, f'G9-01/G9-02 FATAL: {sym} missing from native.macho!'
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in (
    'ELDEN_BT_EXEC_GATE waited_ms=%u state=%u',
    'ELDEN_SMP HOLD_DAILY mask=%x',
    'ELDEN_HID boot-auto-wake gen=%u wake=%u rc=%d',
    'altDeg=%d altRad=%d azimRad=%d',
    'ELDEN_PEN_HID first-tipdown',
    'EAPOL_M1_REPLAY bytes/ready/up/dt',
    'elden-bt-poll-ms',
    'ELDEN_GPU_IOCOHER pass=1',
    'ELDEN_SMMU_HUGE enabled=1',
    'ELDEN_VIDEO late-start',
    'ELDEN_DISK_CLEAN skipped=1 reason=persistent-110g',
    'mobilegestalt cache cleanup skipped=1 (persistent)',
    'ELDEN_RECOVERY DEADLINE_DISABLED',
    'ELDEN_BACKLIGHT halt-power-off',
    'W51S30-ROT_FLIP',
    'ELDEN_PEN first-coord',
    'kernel surface id %u format %08x',
    'ELDEN_DISPLAY SWAP_TRACE',
    'wake_backlight timeout_hold_black=1',
    'ELDEN_TOUCH_DMA route-mismatch',
    'elden-gpu-cold-floor-ms',
):
    assert tok in nm_strings, f'Missing string in native.macho: {tok}'
print(f'[PASS] native.macho relinked & verified ({native_macho.stat().st_size} B, mod_init=824, G8-00a/b/c+G8-01..05 OK)', flush=True)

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
run(pre, 'prelink-h30b-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h30b-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 7. Repack NGPUADD2 (W51-S33 + vpu35_4v.mbn) & TrustCache & AVB-sign 4 images
# ---------------------------------------------------------------------------
def extract_fat(img_path: pathlib.Path):
    raw = img_path.read_bytes()
    ks = struct.unpack_from('<I', raw, 8)[0]
    decomp = gzip.decompress(raw[4096:4096 + ks])
    fat_off = decomp.find(b'ELDENRAM   ') - 43
    return raw, decomp, fat_off, Fat(decomp[fat_off:])


h28b_raw, decomp_prod, fat_off, fat_prod = extract_fat(H28B_IMG)
_, _, _, fat_bench = extract_fat(H28B_BENCH_IMG)

adt_b = fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.adt')
loader_b = fat_prod.read('EFI/BOOT/BOOTAA64.EFI')
data_b = fat_prod.read('EFI/UniXNU/Payloads/data.packed')
shim_b = decomp_prod[:0x1000]
uefi_b = decomp_prod[0x1000:fat_off]

w51s35_bytes = W51S35_BIN.read_bytes()
w51s35_cr_bytes = W51S35_CR.read_bytes()
assert hashlib.sha256(w51s35_bytes).hexdigest() == S35_META['sha256']
appregd_packed = zlib.compress(appregd_bytes, 9)
vpu35_packed = zlib.compress(vpu35_bytes, 9)


def repack_gpuaddon(gpu_b: bytes, include_vpu35: bool) -> bytes:
    assert gpu_b[:8] == b'NGPUADD2'
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    replaced_bin = replaced_cr = replaced_appregd = has_vpu35 = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s35_bytes, 9); rs = len(w51s35_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s35_cr_bytes, 9); rs = len(w51s35_cr_bytes); replaced_cr = True
        elif rel == 'bin/elden-appregd':
            packed = appregd_packed; rs = len(appregd_bytes); replaced_appregd = True
        elif rel == 'EFI/UniXNU/firmware/EldenVideo/vpu35_4v.mbn':
            packed = vpu35_packed; rs = len(vpu35_bytes); has_vpu35 = True
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr and replaced_appregd
    if include_vpu35 and not has_vpu35:
        entries.append(('EFI/UniXNU/firmware/EldenVideo/vpu35_4v.mbn', 0o644, len(vpu35_bytes), vpu35_packed))
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)


def swap_metal_in_tc(tc_b: bytes) -> bytes:
    assert tc_b.count(OLD_METAL_CDHASH) == 1
    assert tc_b.count(OLD_APPREGD_CDHASH) == 1
    out_tc = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    out_tc = out_tc.replace(OLD_APPREGD_CDHASH, NEW_APPREGD_CDHASH, 1)
    assert NEW_METAL_CDHASH in out_tc and OLD_METAL_CDHASH not in out_tc
    assert NEW_APPREGD_CDHASH in out_tc and OLD_APPREGD_CDHASH not in out_tc
    assert EXPECTED_LAUNCHD_CDHASH in out_tc, 'G8-00a FATAL: launchd CDHash missing in TrustCache!'
    return out_tc


gpu_prod = repack_gpuaddon(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'), include_vpu35=True)
tc_prod = swap_metal_in_tc(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))
gpu_bench = repack_gpuaddon(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'), include_vpu35=True)
tc_bench = swap_metal_in_tc(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))

base_toml = fat_prod.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
base_tpl = re.sub(r'elden-debug-session=[0-9a-f]{16}', 'elden-debug-session=@SESSION@', base_toml)
base_tpl = base_tpl.replace(
    'title = "UniXNU Stage7 H14 (W52S9 + IrisVPU3.5 + NativeMetalV2 S16 120Hz)"',
    'title = "UniXNU Stage7 H31-110g (W51-S34 + Goal 10)"',
)
m_args = re.search(r'id = "xnu".*?args = "([^"]+)"', base_tpl, re.S)
assert m_args, 'Failed to parse xnu args from H28b unixnu.toml'
old_args = m_args.group(1)

stock_boot = INPUTS / 'signing/stock-boot.img'
avbtool = [sys.executable, str(INPUTS / 'signing/avbtool.py')]
avb_key = INPUTS / 'signing/signing-key.pem'
stock_meta = avb_metadata(stock_boot)
prop_args = []
for pk, pv in stock_meta['props'].items():
    prop_args += ['--prop', f'{pk}:{pv}']


def strip_token(args_s: str, tok: str) -> str:
    return ' '.join(p for p in args_s.split() if p != tok)


def make_img(name: str, new_args: str, tc_blob: bytes, gpu_blob: bytes, is_daily: bool):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args and 'm2v-lazy-staging' not in new_args
    if is_daily:
        assert 'sh=' not in new_args and 'smp-hold=' not in new_args, f'G8-01 FAIL: sh/smp-hold in daily {name}'
        assert 'elden-deadline' not in new_args and 'elden-autoreturn' not in new_args, f'G8-01 FAIL: deadline in daily {name}'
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
    assert free_b > 524288, f'FAT16 free too low: {free_b}'
    payload = gzip.compress(shim_b + uefi_b + fat_img, compresslevel=6, mtime=0)
    hdr = bytearray(h28b_raw[:4096])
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

    # Readback end-to-end static gate directly from the FINAL signed .img!
    _, _, _, vfat = extract_fat(out_p)
    vtc = vfat.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
    vtoml = vfat.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
    vkern = vfat.read('EFI/UniXNU/Payloads/kernel.macho')
    assert EXPECTED_LAUNCHD_CDHASH in vtc, f'READBACK FAIL: launchd CDHash missing in {name} TC'
    assert NEW_METAL_CDHASH in vtc, f'READBACK FAIL: W51-S35 CDHash missing in {name} TC'
    assert NEW_APPREGD_CDHASH in vtc, f'READBACK FAIL: new appregd CDHash missing in {name} TC'
    assert OLD_APPREGD_CDHASH not in vtc, f'READBACK FAIL: stale appregd CDHash still in {name} TC'
    assert launchd_sig_bytes in vkern, f'READBACK FAIL: H26 launchd sig missing in {name} kernel.macho'
    assert NEW_APPREGD_CDHASH in vkern, f'READBACK FAIL: G11-APPREGD CDHash missing in {name} kernel.macho'
    assert sess in vtoml, f'READBACK FAIL: session mismatch in {name}'
    assert 'elden-bt-poll-ms=2' in vtoml, f'READBACK FAIL: elden-bt-poll-ms=2 missing in {name}'
    if is_daily:
        assert 'sh=600' not in vtoml and 'elden-deadline' not in vtoml

    sha = chk.sha256
    print(f'[PASS] {name} session={sess} sha256={sha} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK READBACK=OK', flush=True)
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'args': new_args, 'fat_free_bytes': free_b}


# G8-01 + G10-07: Clean dead m2v-lazy-staging=0, add elden-bt-poll-ms=2 (halves BT ACL poll jitter), strip sh=600 from Daily Mode!
ci_base = strip_token(old_args, 'm2v-lazy-staging=0') + ' elden-bt-poll-ms=2'
daily_base = strip_token(ci_base, 'sh=600')
assert 'sh=600' in ci_base and 'sh=' not in daily_base
assert 'elden-autoreturn' not in daily_base and 'elden-deadline' not in daily_base and 'elden-dpu-hz=120' in daily_base

args_120_daily = daily_base
args_144_daily = daily_base.replace('elden-dpu-hz=120', 'elden-dpu-hz=144')
args_165_daily = daily_base.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
# CI/bench image keeps sh=600 + elden-deadline=300 + bench + ArmSmmu4K PR#6 hugepages + Iris VPU 3.5 level 4 + piano-video-vt=1 + vt-park=1000
args_bench = (
    ci_base.replace('elden-video=1', 'elden-video=4')
    + ' elden-deadline=300 elden-gpu-bench=1 elden-smmu-huge=1 piano-video-vt=1 piano-video-vt-park=1000'
)

manifest = {
    'wave': 'H32-110g',
    'hardware_qualified': False,
    'kernel_source': 'H32-110g (Prelink 30/30, mod_init=824B, 0 FP/SIMD, 0-UBSAN: G11-WAKE W3WakeProbe ABI + strict wakeEpoch/fence/latch backlight gate removing 250ms fallback; G11-APPREGD EldenIconCpuCommon.inc CDHash sync + console log; G11-WIFI-DHCP zero-race ADDBA REO ping-pong + 8s DHCP CAM hold; G11-ROT-A/B/C verified 21H461 SWAP_TRACE + conditional A2D xform=1/3 + eff surface; G11-VPU-YT 21H461 kRootLockOff=0x138; G11-SMOOTH-COLD 45s cold floor + active_min=5; G11-USB-COEX BootRoute/DmaRoute/Runtime)',
    'metal_bundle': 'W51-S35',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'metal_sha256': S35_META['sha256'],
    'vpu35_fw_path': 'EFI/UniXNU/firmware/EldenVideo/vpu35_4v.mbn',
    'vpu35_fw_sha256': VPU35_EXPECTED_SHA256,
    'vpu35_fw_bytes': len(vpu35_bytes),
    'vpu35_fw_packed_bytes': len(vpu35_packed),
    'launchd_cdhash': EXPECTED_LAUNCHD_CDHASH.hex(),
    'launchd_cdhash_verified_in_kernel_and_tc': True,
    'appregd_cdhash': NEW_APPREGD_CDHASH.hex(),
    'appregd_sha256': APPREGD_EXPECTED_SHA256,
    'appregd_cdhash_verified_in_kernel_and_tc': True,
    'bench_bin': H28B_MANIFEST['bench_bin'],
    'bench_cdhash': H28B_MANIFEST['bench_cdhash'],
    'images': [
        make_img('boot-signed-h32-110g-120hz-pen.img', args_120_daily, tc_prod, gpu_prod, is_daily=True),
        make_img('boot-signed-h32-110g-144hz-pen.img', args_144_daily, tc_prod, gpu_prod, is_daily=True),
        make_img('boot-signed-h32-110g-165hz-full.img', args_165_daily, tc_prod, gpu_prod, is_daily=True),
        make_img('boot-signed-h32-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench, is_daily=False),
    ],
}
(OUT / 'manifest-h32-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H32-110g (Goal 11) build, Prelink 30/30, NGPUADD2 (W51-S35 + elden-appregd + vpu35_4v.mbn), readback gates & 4x AVB signing complete!', flush=True)
