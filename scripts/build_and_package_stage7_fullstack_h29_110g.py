#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S31 + Iris VPU 3.5 vpu35_4v.mbn
+ elden-appregd + bench-s29), and AVB-sign [H29]-110g (Goal 7: 5-Wave Upstream Harvest
+ Batch 1/2/3 + G2-02c SMMU 2M/64K Hugepages + G2-04b Iris VPU 3.5) in WSL Ubuntu-22.04.

Complete Net Deltas on top of silicon-verified [H28b]-110g (W51-S30b, main @ 37bd8a0):
  1. Userspace Metal — CiscoMac W51-S31 (CDHash=6ad4f65d23f8263de674db6d3ec838933b9d3b0d):
     - PR #80 (cb->_deviceState reuse; cl_arr_sys already in S30)
     - PR #81 (full A830-safe harvest: >255B MTLB names, 64-bit Tier-2 bindless clamp,
       A830-aware legal null descriptors, IB-split gfx bindless restore w/ 0xab08 invalidate,
       GRAS_SC_CNTL single_prim_mode A750/A830-safe, compute-only MTLHeap TILE6_3,
       AmplificationId/DeviceBuffer null check, NMV2IndirectArgumentBufferLayout + setDepthStencilState:)
     - UniXNU-caihong @ b8519d5 (<32K px MTLHeap Color RT TILE6_3)
     - G1-02a lock-free _fastSpecLut[8] + _lastEmittedComputePso
     - Preserves DEFAULT_WAIT_SPIN_US=0, NM_A830_LDG_A=0 (opt-in), NM_A830_MUTABLE_UBWC=0, UBWC scanout OFF.
  2. Kernel XNU kern_exec.o (Job 584, 0-UBSAN, 0 FP/SIMD, mod_init=0):
     - Converged EldenWatchdogPolicy.inc: 110G skip ELDEN_DISK_CLEAN (keep .ips), 110G skip forced
       MobileGestalt unlink, ELDEN_MOTION_LOG_PLIST gated behind elden-motion-debug=1, clean
       PE_builtin_boot_args[] (dropped elden-icon-cpu / elden-ui-replay=1 / elden-frame-preview=1).
     - NGPUADD2 staging skips EFI/* firmware entries (consumed directly in RAM by PianoFirmware).
  3. Kernel libShengUfs.a (ShengUfs.o, 0-UBSAN, 0 FP/SIMD, exact mod_init preserved):
     - B1-K1 ShengUfs PR #22: stream PRDT directly to slot.ucd + kPrdtOffset (nativeBuildPrdsToTable)
       + non-recursive hostRead4kSingle() eliminating ~8 KiB kernel-stack PRD array/recursion while
       preserving H24 PR #18 4-slot pipelined elden-ufs-readv and Ah8Control.h masks!
     - ShengUfs PR #21: configureVerification() 4096 -> PAGE_SIZE hygiene.
     - B1-K8 + H28b EldenSdamRecovery.inc: persistent-safe elden-deadline=300 for CI/bench + Daily Mode
       state=5 DEADLINE_DISABLED when elden-autoreturn/deadline omitted.
  4. Kernel libNativeLegacyDisplay.late.a (0-UBSAN, 0 FP/SIMD, mod_init=0):
     - B1-K6 AppleKeyStoreState PR #4: derived build-time NativeKeyStoreEvents.cpp from UNTOUCHED
       protected NativeKeyStoreEvents.upstream.cpp: writeOutput() memory->prepare()/writeBytes()/complete()
       + short-write kIOReturnVMError (fixes >4096 B OOL Panic) + Selector 31 aks_get_configuration DER SET.
     - B3-2 EldenDisplayGlue.o: guarded elden_video_late_start() invoking __GLOBAL__sub_I_PianoVideo.cpp
       on IOPlatformExpertDevice when elden-video != 0.
     - Preserves H28b NativeLegacyDisplay.late.o (W51S30-ROT_FLIP), NativeHidInput.late.o (G6-9),
       and EldenHidGlue.o (G6-4).
  5. Kernel libEldenGpu.a (0-UBSAN, 0 FP/SIMD, exact mod_init preserved):
     - B2-1 Adreno740 PR #39 (b3244e0 only, 0 16K/4K hybrid): native_adreno_both_rings_fences().
     - B3-1 ArmSmmu4K PR #6 (G2-02c): 2 MiB L2 block + 64 KiB L3 Contiguous (1<<52) + partial-unmap split
       + TLBIASID gated via pure-scalar opt-in elden-smmu-huge=1 (default 0 in daily images, =1 in CI/bench).
  6. Kernel libEldenVideo.a + NGPUADD2 Iris VPU 3.5 (G2-04b):
     - Stages pinned OEM TB322FC vpu35_4v.mbn (2,392,776 B, SHA-256 fca2c90e...) at
       EFI/UniXNU/firmware/EldenVideo/vpu35_4v.mbn inside NGPUADD2 (~866 KiB zlib-9, >1.5 MiB FAT16 free).
     - Preserves PianoVideoVTHost.o 21H461 kernelSurfaceFor() safety guard + piano-video-vt-park=1000.
  7. Images (4x AVB-signed 1738713600/0/3, dead m2v-lazy-staging=0 stripped, elden-audio=0 preserved):
     - boot-signed-h29-110g-120hz-pen.img          (Daily Mode, 120 Hz + Pen, elden-video=1)
     - boot-signed-h29-110g-144hz-pen.img          (Daily Mode, 144 Hz + Pen, elden-video=1)
     - boot-signed-h29-110g-165hz-full.img         (Daily Mode, 165 Hz, elden-video=1)
     - boot-signed-h29-110g-120hz-pixreg-bench.img (CI/Bench: elden-deadline=300 + elden-gpu-bench=1
       + elden-smmu-huge=1 + elden-video=4 + piano-video-vt-park=1000)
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

LLVM_NM = LLVM_BIN / 'llvm-nm'
LLVM_OBJCOPY = LLVM_BIN / 'llvm-objcopy'

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h29-110g')
H16S = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h16-super')
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H24_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h24-110g')
H26_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26-110g')
H28B_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h28b-110g')
W37 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave37s1-human-feedback')
W46S1 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave46s1')
H28B_OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h28b-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h29-110g')
VPU35_FW = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/antigravity_work/wave52-s1-iris-vpu35-audit/firmware/vpu35_4v.mbn')
INPUTS = pathlib.Path('/root/elden-r86-inputs')
REPO_WSL = pathlib.Path('/root/elden-r86-work/UniXNU_elden')

W51S31_BIN = OUT / 'w51s31/NativeAdrenoMetalV2_w51s31.bundle/NativeAdrenoMetalV2'
W51S31_CR = OUT / 'w51s31/NativeAdrenoMetalV2_w51s31.bundle/_CodeSignature/CodeResources'
W51S31_SUMMARY = OUT / 'w51s31/summary.json'

H28B_IMG = H28B_OUT / 'boot-signed-h28b-110g-120hz-pen.img'
H28B_BENCH_IMG = H28B_OUT / 'boot-signed-h28b-110g-120hz-pixreg-bench.img'
H28B_MANIFEST = json.loads((H28B_OUT / 'manifest-h28b-110g.json').read_text('utf-8'))

OLD_METAL_CDHASH = bytes.fromhex(H28B_MANIFEST['metal_cdhash'])
S31_META = json.loads(W51S31_SUMMARY.read_text('utf-8'))
NEW_METAL_CDHASH = bytes.fromhex(S31_META['cdhash'])
assert len(OLD_METAL_CDHASH) == 20 and len(NEW_METAL_CDHASH) == 20 and OLD_METAL_CDHASH != NEW_METAL_CDHASH

VPU35_EXPECTED_SHA256 = 'fca2c90e4a6a2d439b804303ff12bd3f3f1f44b402ede3dcd40b0002b3f07930'
vpu35_bytes = VPU35_FW.read_bytes()
assert len(vpu35_bytes) == 2392776 and hashlib.sha256(vpu35_bytes).hexdigest() == VPU35_EXPECTED_SHA256

for req in (
    W51S31_BIN, W51S31_CR, H28B_IMG, H28B_BENCH_IMG, VPU35_FW,
    H28B_WORK / 'libNativeLegacyDisplay.late.a',
    H28B_WORK / 'link_cmd.json',
    H26_WORK / 'ke_bsd_dir/kern_exec.c',
    H26_WORK / 'gpu_ar/libEldenGpu.a',
    H24_WORK / 'ufs_ar/libShengUfs.a',
    H24_WORK / 'ufs_src/RootCommands.h',
    H24_WORK / 'NativeAdrenoPublish.cpp',
    H16S / 'gpu_derived_hdrs/NativeAdrenoSubmit.h',
    W46S1 / 'kernel/gpu_derived_hdrs/NativeAdrenoSubmit.cpp',
    W46S1 / 'kernel/gpu_pinned/sources/smmu/ArmSmmu4KLive.c',
    MAIN_REPO / 'patches/0020-arm-smmu-4k-pr6-2m-64k-hugepages.patch',
    MAIN_REPO / 'patches/xnu/EldenWatchdogPolicy.inc',
    MAIN_REPO / 'scripts/driver-patches/EldenSdamRecovery.inc',
    MAIN_REPO / 'scripts/driver-patches/EldenDisplayGlue.cpp',
    MAIN_REPO / 'drivers/EldenKeyStore/NativeKeyStoreEvents.upstream.cpp',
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


ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
disp_cwd = CLEAN_BT_BASE / 'units/working/EldenDisplayGlue'
if not disp_cwd.exists():
    disp_cwd = WORK
gpu_iokit_cwd = BASE_NATIVE / 'build/project/records/cpu-full-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'

# ---------------------------------------------------------------------------
# 1. XNU kern_exec.o (Job 584): Converged EldenWatchdogPolicy.inc + EFI/ skip
# ---------------------------------------------------------------------------
xres_raw = json.loads((CLEAN_BT_BASE / 'xnu/build/results.json').read_text('utf-8'))
xres = xres_raw['results'] if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
ke_dir = WORK / 'ke_bsd_dir'
shutil.copytree(H26_WORK / 'ke_bsd_dir', ke_dir)
shutil.copy2(MAIN_REPO / 'patches/xnu/EldenWatchdogPolicy.inc', ke_dir / 'EldenWatchdogPolicy.inc')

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
ke_c.write_text(ke_src, encoding='utf-8')

xres_h29 = dict(xres)
j584 = dict(xres['584'])
j584['command'] = strip_ubsan_and_fp(list(xres['584']['command']))
xres_h29['584'] = j584

ke_obj = WORK / 'kern_exec.o'
compile_xnu_job(
    xres_h29, '584', ke_obj, WORK, 'compile-kern_exec-h29', env,
    replacements_by_basename={
        'kern_exec.c': str(ke_c),
        'EldenWatchdogPolicy.inc': str(ke_dir / 'EldenWatchdogPolicy.inc'),
        'EldenBtRuntime.inc': str(ke_dir / 'EldenBtRuntime.inc'),
        'EldenIconCpuStage.inc': str(ke_dir / 'EldenIconCpuStage.inc'),
    },
    extra_includes=[ke_dir, pathlib.Path('/root/elden-r86-work/UniXNU_elden/lab/wifi-service-owner-v175-20261116/core1')],
    base_overlay_path=(H18D_110G / 'kern_exec_base.overlay.json'),
    cwd=XNU_BSD_CWD,
)
assert_zero_fp_simd_obj(ke_obj, 'kern_exec.o')
assert mod_init_size(ke_obj) == 0
ke_b = ke_obj.read_bytes()
for tok in (
    b'locationd-state-fix',
    b'.elden_ls_reseed_h26',
    b'ELDEN_DISK_CLEAN skipped=1 reason=persistent-110g',
    b'mobilegestalt cache cleanup skipped=1 (persistent)',
    b'elden-motion-debug',
):
    assert tok in ke_b, f'Missing expected token in kern_exec.o: {tok!r}'
print(f'[PASS] 1/4 kern_exec.o rebuilt (4x worktree convergence + 110G guard + NGPUADD2 EFI skip, {ke_obj.stat().st_size} B, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 2. libShengUfs.a: B1-K1 ShengUfs PR #22 (streaming PRDT, 0 stack PRD / recursion)
#    + PR #21 (PAGE_SIZE) + B1-K8 persistent-safe elden-deadline + H28b Daily Mode
# ---------------------------------------------------------------------------
ufs_src_dir = WORK / 'ufs_src'
shutil.copytree(H24_WORK / 'ufs_src', ufs_src_dir)
sdam_p = ufs_src_dir / 'EldenSdamRecovery.inc'
sdam_txt = sdam_p.read_text('utf-8')
assert sdam_txt.count('118111600640ULL') >= 2 and 'elden_data_rpc_ready()' in sdam_txt
# B1-K8 persistent-safe eldenDeadlineDataReady() (already present) + H28b Daily Mode state=5 DEADLINE_DISABLED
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
sdam_p.write_text(sdam_txt, encoding='utf-8')

rc_p = ufs_src_dir / 'RootCommands.h'
rc_txt = rc_p.read_text('utf-8')
# Add forward declaration & streaming PRDT write inside hostIssue when prds > 0 && prd == nullptr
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
    '/* H29 (B1-K1 ShengUfs PR #22): stream PRDT directly to slot.ucd + kPrdtOffset (zero stack UfsPrd array). */\n'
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

# ShengUfs PR #21 hygiene (if configureVerification uses literal 4096)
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
    '-I', str(MAIN_REPO / 'scripts/driver-patches'),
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
run(ufs_cmd, 'shengufs-compile-h29', WORK, cwd=ufs_cwd, env=env)
assert_zero_fp_simd_obj(new_ufs_obj, 'ShengUfs.o')
assert mod_init_size(new_ufs_obj) == mod_init_size(H24_WORK / 'ShengUfs.o')
ufs_b = new_ufs_obj.read_bytes()
assert b'ELDEN_RECOVERY DEADLINE_DISABLED' in ufs_b and b'persistent-safe; independent of USB' in ufs_b and b'elden-ufs-readv' in ufs_b
ufs_ar_dir = WORK / 'ufs_ar'
ufs_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H24_WORK / 'ufs_ar/libShengUfs.a')], 'ufs-extract-h29', WORK, cwd=ufs_ar_dir)
shutil.copy2(new_ufs_obj, ufs_ar_dir / 'ShengUfs.o')
ufs_members = sorted(p.name for p in ufs_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_ufs_ar = ufs_ar_dir / 'libShengUfs.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_ufs_ar), *ufs_members], 'ufs-ar-h29', WORK, cwd=ufs_ar_dir)
print('[PASS] 2/4 libShengUfs.a rebuilt (PR #22 streaming PRDT + B1-K8 persistent deadline + H28b Daily Mode, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 3. libNativeLegacyDisplay.late.a:
#    - B1-K6 AppleKeyStoreState PR #4 (derived from UNTOUCHED NativeKeyStoreEvents.upstream.cpp!)
#    - B3-2 EldenDisplayGlue.o (elden_video_late_start() for Iris VPU 3.5)
#    - Keeps H28b NativeLegacyDisplay.late.o, NativeHidInput.late.o, EldenHidGlue.o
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
run(aks_cmd, 'aks-compile-h29', WORK, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeKeyStoreEvents.cpp',
    str(raw_aks), str(late_aks),
], 'aks-late-h29', WORK)
assert mod_init_size(late_aks) == 0
assert_zero_fp_simd_obj(late_aks, 'NativeKeyStoreEvents.late.o')
assert b'native_aks_encode_config' in subprocess.check_output([str(LLVM_NM), str(late_aks)])

# 3b. EldenDisplayGlue.o (B3-2 Iris VPU 3.5 late-start hook on active wave29t EldenDisplayGlue.cpp)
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
    'EldenDisplayGlue.cpp elden_video_late_start',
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
    '-I', str(AGY_WT / 'profiles/v91/native-build/extra/c03770f68027'),
    '-I', str(MAIN_REPO / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'drivers/EldenFramebuffer'),
    '-I', str(AGY_WT / 'drivers/EldenDisplay'),
    '-I', str(AGY_WT / 'profiles/v104-display-cache/sources'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + eg_cmd[ins_eg:]
run(eg_cmd, 'display-glue-compile-h29', WORK, cwd=disp_cwd, env=env)
assert mod_init_size(new_eg_obj) == 0
assert_zero_fp_simd_obj(new_eg_obj, 'EldenDisplayGlue.o')
assert b'ELDEN_VIDEO late-start' in new_eg_obj.read_bytes()

disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H28B_WORK / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(late_aks), str(new_eg_obj)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] 3/4 libNativeLegacyDisplay.late.a rebuilt (AKS PR #4 prepare/complete+sel31 + EldenDisplayGlue Iris VPU start, 0 FP/SIMD, mod_init=0)', flush=True)

# ---------------------------------------------------------------------------
# 4. libEldenGpu.a:
#    - B2-1 Adreno740 PR #39 (b3244e0): native_adreno_both_rings_fences()
#    - B3-1 ArmSmmu4K PR #6 (G2-02c): 2 MiB L2 + 64 KiB L3 Contiguous + partial-unmap split
#      gated behind pure-scalar opt-in elden-smmu-huge=1 (default 0)
# ---------------------------------------------------------------------------
gpu_hdrs = WORK / 'gpu_hdrs'
shutil.copytree(H16S / 'gpu_derived_hdrs', gpu_hdrs)

smmu_dir = WORK / 'smmu_src'
shutil.copytree(W46S1 / 'kernel/gpu_pinned/sources/smmu', smmu_dir)
run(['patch', '-p1', '-i', str(MAIN_REPO / 'patches/0020-arm-smmu-4k-pr6-2m-64k-hugepages.patch')], 'smmu-pr6-patch', WORK, cwd=smmu_dir)
smmu_live_c = smmu_dir / 'ArmSmmu4KLive.c'
smmu_txt = smmu_live_c.read_text('utf-8')
smmu_txt = rep_once(
    smmu_txt,
    '#define CONTIG_BIT (UINT64_C(1)<<52)',
    '#define CONTIG_BIT (UINT64_C(1)<<52)\n'
    '/* H29 (B3-1 G2-02c): opt-in gate for 2 MiB L2 blocks & 64 KiB L3 Contiguous (elden-smmu-huge=1, default 0). */\n'
    'volatile uint32_t elden_smmu_huge_enabled = 0u;',
    'ArmSmmu4KLive.c elden_smmu_huge_enabled decl',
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

# Compile ArmSmmu4KLive.o pure scalar C (arm64-apple-ios17.0 freestanding)
smmu_obj = WORK / 'ArmSmmu4KLive.o'
run([
    str(CLANG), '-target', 'arm64-apple-ios17.0',
    '-ffreestanding', '-O2', '-fno-stack-protector',
    '-mgeneral-regs-only',
    '-I', str(smmu_dir),
    '-c', str(smmu_live_c), '-o', str(smmu_obj),
], 'smmu-live-compile-h29', WORK, env=env)
assert_zero_fp_simd_obj(smmu_obj, 'ArmSmmu4KLive.o')
assert mod_init_size(smmu_obj) == 0
smmu_nm = subprocess.check_output([str(LLVM_NM), '-g', str(smmu_obj)], text=True)
assert '_elden_smmu_huge_enabled' in smmu_nm and '_ArmSmmu4KLiveUpdate' in smmu_nm

# Patch NativeAdrenoSubmit.h + NativeAdrenoSubmit.cpp + NativeAdrenoPublish.cpp for B2-1 + B3-1 boot-arg init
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
    '/* H29 (B2-1 Adreno740 PR #39 b3244e0): lock-free dual-ring fence reader for GopFramebuffer. */\n'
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
compile_gpu_cpp(sub_cpp, sub_obj, 'gpu-submit-compile-h29')
compile_gpu_cpp(pub_cpp, pub_obj, 'gpu-publish-compile-h29')

gpu_ar_dir = WORK / 'gpu_ar'
gpu_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H26_WORK / 'gpu_ar/libEldenGpu.a')], 'gpu-extract-h29', WORK, cwd=gpu_ar_dir)
assert mod_init_size(sub_obj) == mod_init_size(gpu_ar_dir / 'NativeAdrenoSubmit.o')
assert mod_init_size(pub_obj) == mod_init_size(gpu_ar_dir / 'NativeAdrenoPublish.o')
assert mod_init_size(smmu_obj) == mod_init_size(gpu_ar_dir / 'ArmSmmu4KLive.o')
shutil.copy2(sub_obj, gpu_ar_dir / 'NativeAdrenoSubmit.o')
shutil.copy2(pub_obj, gpu_ar_dir / 'NativeAdrenoPublish.o')
shutil.copy2(smmu_obj, gpu_ar_dir / 'ArmSmmu4KLive.o')
gpu_members = sorted(p.name for p in gpu_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_gpu_ar = gpu_ar_dir / 'libEldenGpu.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_gpu_ar), *gpu_members], 'gpu-ar-h29', WORK, cwd=gpu_ar_dir)
print('[PASS] 4/4 libEldenGpu.a rebuilt (PR #39 both_rings_fences + ArmSmmu4K PR #6 2M/64K opt-in, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 5. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
orig_fl = H26_WORK / 'link.filelist'
new_fl = WORK / 'link.filelist'
fl_lines = orig_fl.read_text('utf-8').splitlines()
ke_swapped = False
out_fl = []
for ln in fl_lines:
    if ln.endswith('/kern_exec.o'):
        out_fl.append(str(ke_obj))
        ke_swapped = True
    else:
        out_fl.append(ln)
assert ke_swapped, 'Failed to swap kern_exec.o in link.filelist'
new_fl.write_text('\n'.join(out_fl) + '\n', encoding='utf-8')

lc = json.loads((H28B_WORK / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'fl': False, 'disp': False, 'ufs': False, 'gpu': False}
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
    elif 'libShengUfs.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_ufs_ar}')
        swaps['ufs'] = True
    elif 'libEldenGpu.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_gpu_ar}')
        swaps['gpu'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing link swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h29-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824, f'Expected native.macho mod_init=824, got {mod_init_size(native_macho)}'
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in (
    'ELDEN_GPU_IOCOHER pass=1',
    'ELDEN_SMMU_HUGE enabled=1',
    'ELDEN_VIDEO late-start',
    'ELDEN_DISK_CLEAN skipped=1 reason=persistent-110g',
    'mobilegestalt cache cleanup skipped=1 (persistent)',
    'elden-motion-debug',
    'ELDEN_RECOVERY DEADLINE_DISABLED',
    'persistent-safe; independent of USB',
    'ELDEN_BACKLIGHT halt-power-off',
    'W51S30-ROT_FLIP',
    'ELDEN_PEN first-coord',
    'elden-ufs-readv',
    'kernelSurfaceFor refused',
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
run(pre, 'prelink-h29-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h29-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 6. Repack NGPUADD2 (W51-S31 + Iris VPU 3.5 vpu35_4v.mbn) & TrustCache & AVB-sign 4 images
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

w51s31_bytes = W51S31_BIN.read_bytes()
w51s31_cr_bytes = W51S31_CR.read_bytes()
assert hashlib.sha256(w51s31_bytes).hexdigest() == S31_META['sha256']
vpu35_packed = zlib.compress(vpu35_bytes, 9)


def repack_gpuaddon(gpu_b: bytes, include_vpu35: bool) -> bytes:
    assert gpu_b[:8] == b'NGPUADD2'
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    replaced_bin = replaced_cr = has_vpu35 = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s31_bytes, 9); rs = len(w51s31_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s31_cr_bytes, 9); rs = len(w51s31_cr_bytes); replaced_cr = True
        elif rel == 'EFI/UniXNU/firmware/EldenVideo/vpu35_4v.mbn':
            packed = vpu35_packed; rs = len(vpu35_bytes); has_vpu35 = True
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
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
    out_tc = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    assert NEW_METAL_CDHASH in out_tc and OLD_METAL_CDHASH not in out_tc
    return out_tc


gpu_prod = repack_gpuaddon(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'), include_vpu35=True)
tc_prod = swap_metal_in_tc(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))
gpu_bench = repack_gpuaddon(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'), include_vpu35=True)
tc_bench = swap_metal_in_tc(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))

base_toml = fat_prod.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
base_tpl = re.sub(r'elden-debug-session=[0-9a-f]{16}', 'elden-debug-session=@SESSION@', base_toml)
base_tpl = base_tpl.replace(
    'title = "UniXNU Stage7 H14 (W52S9 + IrisVPU3.5 + NativeMetalV2 S16 120Hz)"',
    'title = "UniXNU Stage7 H29-110g (W51-S31 + IrisVPU3.5 + SMMU-PR6)"',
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


def make_img(name: str, new_args: str, tc_blob: bytes, gpu_blob: bytes):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args and 'm2v-lazy-staging' not in new_args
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
    sha = chk.sha256
    print(f'[PASS] {name} session={sess} sha256={sha} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'args': new_args, 'fat_free_bytes': free_b}


# Clean dead m2v-lazy-staging=0; H28b daily base already has no elden-autoreturn/deadline
daily_base = strip_token(old_args, 'm2v-lazy-staging=0')
assert 'elden-autoreturn' not in daily_base and 'elden-deadline' not in daily_base and 'elden-dpu-hz=120' in daily_base

args_120_daily = daily_base
args_144_daily = daily_base.replace('elden-dpu-hz=120', 'elden-dpu-hz=144')
args_165_daily = daily_base.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
# CI/bench image: persistent-safe elden-deadline=300 + bench + ArmSmmu4K PR#6 hugepages + Iris VPU 3.5 level 4 (V1..V3 HFI bringup) + vt-park=1000
args_bench = (
    daily_base.replace('elden-video=1', 'elden-video=4')
    + ' elden-deadline=300 elden-gpu-bench=1 elden-smmu-huge=1 piano-video-vt-park=1000'
)

manifest = {
    'wave': 'H29-110g',
    'kernel_source': 'H29-110g (Prelink 30/30, mod_init=824B, 0 FP/SIMD, 0-UBSAN: Goal 7 5-Wave Harvest + SMMU PR#6 + Iris VPU 3.5)',
    'metal_bundle': 'W51-S31',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'metal_sha256': S31_META['sha256'],
    'vpu35_fw_path': 'EFI/UniXNU/firmware/EldenVideo/vpu35_4v.mbn',
    'vpu35_fw_sha256': VPU35_EXPECTED_SHA256,
    'vpu35_fw_bytes': len(vpu35_bytes),
    'vpu35_fw_packed_bytes': len(vpu35_packed),
    'launchd_cdhash': H28B_MANIFEST['launchd_cdhash'],
    'appregd_cdhash': H28B_MANIFEST['appregd_cdhash'],
    'bench_bin': H28B_MANIFEST['bench_bin'],
    'bench_cdhash': H28B_MANIFEST['bench_cdhash'],
    'images': [
        make_img('boot-signed-h29-110g-120hz-pen.img', args_120_daily, tc_prod, gpu_prod),
        make_img('boot-signed-h29-110g-144hz-pen.img', args_144_daily, tc_prod, gpu_prod),
        make_img('boot-signed-h29-110g-165hz-full.img', args_165_daily, tc_prod, gpu_prod),
        make_img('boot-signed-h29-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h29-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H29-110g (Goal 7) build, Prelink 30/30, NGPUADD2 (W51-S31 + vpu35_4v.mbn) & 4x AVB signing complete!', flush=True)
