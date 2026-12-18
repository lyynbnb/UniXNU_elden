#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S25 + elden-appregd + pixreg/bench/ufs),
and AVB-sign [H24]-110g (Goal 2 Wave A + Wave B complete delta) in WSL Ubuntu-22.04.

Kernel & Driver Deltas added on top of [H23]-110g:
  1. Wave A — libEldenGpu.a:
     - NativeAdreno PR #38 (6093143): observeStreamsChecked() 64x IODelay(3) transient SMMU StateMismatch
       retry + native_adreno_smmu_observe_diag[12] in NativeAdrenoVm.o (0-UBSAN, 0 FP/SIMD).
     - NativeAdrenoPublish.o L727 cached view-slot fix: preserve kIOMapAnywhere (cached WB-IS) when re-mapping
       a system() BO token instead of downgrading to kIOMapInhibitCache (0-UBSAN, 0 FP/SIMD).
     - Preserves H22 EldenGpuRuntime.o (ELDEN_GPU_IOCOHER pass=1, 5ms OOB grace, DCVS fix).
  2. Wave A — XNU kern_exec.o (Job 584):
     - UniXNU-official PR #366 (ecc63a1): inject OS_ACTIVITY_MODE=off for /usr/libexec/locationd
       (boot-arg locationd-state-fix=1 default, 0 disables; prevents locationd AB-BA deadlock).
     - Preserves H19 110G EldenWatchdogPolicy/EldenBtRuntime/EldenIconCpuStage (3/3 2 GiB || 110 GiB guard).
  3. Wave B — libShengUfs.a (ShengUfs.o, /root/llvm-20/bin/clang pure scalar, 0 FP/SIMD):
     - ShengUfs PR #18 4-slot pipelined READ(10) in hostRead4k() (kReadPipe=4, opt-out elden-ufs-readv=0):
       non-blocking nativeSlotTryTake() on gQueuePool + concurrent hostScsiIssue/hostScsiAwait +
       full multi-block pass-through in EldenDataStore.inc::eldenDataStoreRead() + automatic single-slot fallback!
     - Preserves H23 PR #16 10s/15s timeouts + elden-ufs-adapt-spin + 3/3 110G guard + Ah8Control.h 0xfc/0x24 masks.
  4. Wave B — libNativeLegacyDisplay.late.a (NativeLegacyDisplay.late.o, 0-UBSAN, 0 FP/SIMD):
     - GopFramebuffer ac8a31a weak display-standby wake fence hooks (sheng_display_standby_notify/wait_awake),
       preserving elden-dpu-panel-off=0u, wake_settle, 33e1ccb anti-wedge, f768618 DCVS wait.
  5. Wave B — libEldenPcie.a (smmu_DmaMemory.o, 0-UBSAN, 0 FP/SIMD):
     - ShengUfs PR #14 (78082a6) multi-UPL physical contiguity walk in drivers/EldenSmmu/DmaMemory.cpp
       (preserving wifi-dma-wb=0 default).
  6. Userspace — CiscoMac W51-S25 (CDHash=ac22e3822be5f6e2fb5a32b0e676f32fd04912af):
     - NM_V2_WAIT_SPIN_US=45 default + NM_V2_DIRECT_WAIT + NM_V2_INLINE_COMPUTE_MAX_OPS=128 +
       cbInlineSafeWaits lock skip + batch_builder.rs compute barrier coalescing + stage narrowing +
       Mesa g16 (ALIGN_POT + !is_local_atomic) + g19 T19-1 ir3_sched a0/a1 split + Redline #3 caps +
       WidgetRenderer* 1x single-sample (4-corner bleed fix) + simdgroup_matrix TEW + _nmv2StatsString.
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
    compile_xnu_job, run, CLANG, LLVM_AR, LLVM_BIN, LLVM_NM, PRELINK_TOOL, ORIG_KC, STAGE6,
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

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h24-110g')
H16S = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h16-super')
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H19_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h19-110g')
H21 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h21-110g')
H22 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h22-110g')
H23 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h23-110g')
W37 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave37s1-human-feedback')
W45S2 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave45s2')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h24-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')
REPO = pathlib.Path('/root/elden-r86-work/UniXNU_elden')

W51S25_BIN = OUT / 'NativeAdrenoMetalV2_w51s25'
W51S25_CR = OUT / 'CodeResources_w51s25'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'
BENCH_BIN = OUT / 'elden-gpu-bench-s25'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('98069af1a1c59f8da83c0f6622b4d67c08d01340')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')
BENCH_CDHASH = bytes.fromhex('1cc118e1b030bd52af26cb42bca703c04f759c15')

for p in (W51S25_BIN, W51S25_CR, APPREGD_BIN, APPREGD_PLIST, BENCH_BIN):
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

ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
gpu_iokit_cwd = BASE_NATIVE / 'build/project/records/cpu-full-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'

# ---------------------------------------------------------------------------
# 1. Wave A — libEldenGpu.a: NativeAdrenoVm.o (PR #38) + NativeAdrenoPublish.o (L727 view-slot)
# ---------------------------------------------------------------------------
gpu_hdrs = WORK / 'gpu_hdrs'
shutil.copytree(H16S / 'gpu_derived_hdrs', gpu_hdrs)

# 1a. Patch NativeAdrenoVm.cpp with PR #38 (6093143) observeStreamsChecked() retry
vm_src = (W37 / 'kernel/gpu_src/NativeAdrenoVm.cpp').read_text('utf-8')
vm_src = rep_once(
    vm_src,
    """ArmSmmu4KStatus NativeAdrenoVm::observe() const
{
    ArmSmmu4KStreamResult routes;
    ArmSmmu4KStatus status=notOurFault(ArmSmmu4KObserveStreams(&io_,streams_,context_,&routes),routes.global_fault);if(status)return status;
    ArmSmmu4KLiveRegion lower=region(0),upper=region(1);ArmSmmu4KLiveResult audit;
    status=ArmSmmu4KLiveAuditContext(context_,lower.arena?&lower:nullptr,upper.arena?&upper:nullptr,&audit);
    if(status)return status;
    return notOurFault(ArmSmmu4KObserveStreams(&io_,streams_,context_,&routes),routes.global_fault);
}
/* Global policy, the context image and the owned routes only. The scan of every other slot for a conflicting route read each
 * SMR/S2CR of the SMMU twice per map and unmap (int-152: 0.75 ms a pass, 1.3 s of the 3.2 s of 807 maps); observe(), which
 * observeCheap runs every 64 operations, keeps that scan. */
ArmSmmu4KStatus NativeAdrenoVm::observeStreamsOnly() const
{
    ArmSmmu4KStreamResult routes;
    return ArmSmmu4KObserveOwnedStreams(&io_,streams_,context_,&routes);
}
/* Every 64th table operation scans the SMMU's routes for a conflict with the owned ones; the ones between read no SMMU register
 * before the table transaction (int-159: a map read the owned routes before and after its transaction, 0.4 ms of its 1.7 ms). The
 * tables are not walked here: attach proved them whole and each transaction proves what it changes (i557u: a whole walk of both
 * regions every 64th operation stalled a map 37 ms). */
ArmSmmu4KStatus NativeAdrenoVm::observeCheap()
{
    if(++since_audit_>=64) {
        since_audit_=0;
        ArmSmmu4KStreamResult routes;
        return notOurFault(ArmSmmu4KObserveStreams(&io_,streams_,context_,&routes),routes.global_fault);
    }
    return ArmSmmu4KSuccess;
}""",
    """/* H24 (NativeAdreno PR #38 6093143): bounded 64x IODelay(3) retry for transient SMMU StateMismatch
 * under concurrent CP_SMMU_TABLE_UPDATE TTBR0 switching. */
extern "C" {volatile uint32_t native_adreno_smmu_observe_diag[12];}
static ArmSmmu4KStatus observeStreamsChecked(const ArmSmmu4KIo *io,const ArmSmmu4KStreamState *s,
    const ArmSmmu4KContextConfig *c,ArmSmmu4KStreamResult *routes,bool all_streams)
{
    auto run=[&]() -> ArmSmmu4KStatus {
        return all_streams?ArmSmmu4KObserveStreams(io,s,c,routes):ArmSmmu4KObserveOwnedStreams(io,s,c,routes);
    };
    ArmSmmu4KStatus status=run();
    if(status!=ArmSmmu4KStateMismatch || !c || !c->ttbr0_switched)return status;
    const ArmSmmu4KStreamResult first=*routes;
    unsigned attempts=0;
    for(attempts=1;attempts<=64;++attempts) {
        IODelay(3);
        status=run();
        if(status!=ArmSmmu4KStateMismatch)break;
    }
    native_adreno_smmu_observe_diag[3]=first.scr0;
    native_adreno_smmu_observe_diag[4]=first.context.readback.tcr;
    native_adreno_smmu_observe_diag[5]=first.context.readback.tcr2;
    native_adreno_smmu_observe_diag[6]=first.context.readback.sctlr;
    native_adreno_smmu_observe_diag[7]=first.context.readback.cbar;
    native_adreno_smmu_observe_diag[8]=first.context.readback.cba2r;
    native_adreno_smmu_observe_diag[9]=first.context.readback.mair0;
    native_adreno_smmu_observe_diag[10]=first.streams_verified;
    native_adreno_smmu_observe_diag[11]=(first.context.phase&0xffu)|(all_streams?0x100u:0u)|
        (status==ArmSmmu4KSuccess?0x1000u:0u);
    if(status==ArmSmmu4KSuccess) {
        __atomic_add_fetch(&native_adreno_smmu_observe_diag[0],1u,__ATOMIC_RELAXED);
        __atomic_add_fetch(&native_adreno_smmu_observe_diag[1],attempts,__ATOMIC_RELAXED);
        uint32_t prev_max=__atomic_load_n(&native_adreno_smmu_observe_diag[2],__ATOMIC_RELAXED);
        while(attempts>prev_max && !__atomic_compare_exchange_n(&native_adreno_smmu_observe_diag[2],
            &prev_max,attempts,false,__ATOMIC_RELAXED,__ATOMIC_RELAXED)) {}
    }
    return status;
}
ArmSmmu4KStatus NativeAdrenoVm::observe() const
{
    ArmSmmu4KStreamResult routes;
    ArmSmmu4KStatus status=notOurFault(observeStreamsChecked(&io_,streams_,context_,&routes,true),routes.global_fault);if(status)return status;
    ArmSmmu4KLiveRegion lower=region(0),upper=region(1);ArmSmmu4KLiveResult audit;
    status=ArmSmmu4KLiveAuditContext(context_,lower.arena?&lower:nullptr,upper.arena?&upper:nullptr,&audit);
    if(status)return status;
    return notOurFault(observeStreamsChecked(&io_,streams_,context_,&routes,true),routes.global_fault);
}
ArmSmmu4KStatus NativeAdrenoVm::observeStreamsOnly() const
{
    ArmSmmu4KStreamResult routes;
    return observeStreamsChecked(&io_,streams_,context_,&routes,false);
}
ArmSmmu4KStatus NativeAdrenoVm::observeCheap()
{
    if(++since_audit_>=64) {
        since_audit_=0;
        ArmSmmu4KStreamResult routes;
        return notOurFault(observeStreamsChecked(&io_,streams_,context_,&routes,true),routes.global_fault);
    }
    return ArmSmmu4KSuccess;
}""",
    'NativeAdrenoVm.cpp PR #38 observeStreamsChecked',
)
vm_cpp = WORK / 'NativeAdrenoVm.cpp'
vm_cpp.write_text(vm_src, encoding='utf-8')

# 1b. Patch NativeAdrenoPublish.cpp L727 cached system() BO view-slot options
pub_src = (gpu_hdrs / 'NativeAdrenoPublish.cpp').read_text('utf-8')
pub_src = rep_once(
    pub_src,
    """    View *v=viewSlot(type);
    if(v && v->descriptor && v->token==type) {
        v->descriptor->retain();*memory=v->descriptor;*options=kIOMapAnywhere|kIOMapInhibitCache;
        native_adreno_view_diag[2]=native_adreno_view_diag[2]+1;
        IOLockUnlock(g.lock);
        return kIOReturnSuccess;
    }""",
    """    View *v=viewSlot(type);
    if(v && v->descriptor && v->token==type) {
        NativeAdrenoMemory *cachedBacking=live_?core_->memoryForToken(type):nullptr;
        v->descriptor->retain();*memory=v->descriptor;
        *options=(cachedBacking && cachedBacking->system())?kIOMapAnywhere:(kIOMapAnywhere|kIOMapInhibitCache);
        native_adreno_view_diag[2]=native_adreno_view_diag[2]+1;
        IOLockUnlock(g.lock);
        return kIOReturnSuccess;
    }""",
    'NativeAdrenoPublish.cpp L727 cached system BO view options',
)
# 1c. Fine-grain 2 us WaitFence poll for first 150 us (cuts 10 us quantization -> 2 us)
pub_src = rep_once(
    pub_src,
    """            native_adreno_wait_outer[2]=native_adreno_wait_outer[2]+1;
            if(!g.clock.idle || g.clock.idle(g.clock.cookie)) {""",
    """            native_adreno_wait_outer[2]=native_adreno_wait_outer[2]+1;
            if(waited<150ULL) { IODelay(2); continue; }
            if(!g.clock.idle || g.clock.idle(g.clock.cookie)) {""",
    'NativeAdrenoPublish.cpp WaitFence 2us fine poll (<150us)',
)
pub_cpp = WORK / 'NativeAdrenoPublish.cpp'
pub_cpp.write_text(pub_src, encoding='utf-8')

def compile_gpu_cpp(src_cpp: pathlib.Path, out_obj: pathlib.Path, log_name: str):
    gcmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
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
        '-I', str(W37 / 'kernel/gpu_src'),
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/smmu',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/soc',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/soc/kits/Sm8750Platform',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/gpu',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/pm4',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/firmware',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_fw',
        '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/metal',
        '-I', str(AGY_WT / 'drivers/EldenGpu'),
        '-I', str(AGY_WT / 'drivers/EldenGpu/upstream'),
        '-I', str(AGY_WT / 'soc/sm8750/include'),
        '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
        '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    ] + gcmd[ins_g:]
    run(gcmd, log_name, WORK, cwd=gpu_iokit_cwd, env=env)
    assert_zero_fp_simd_obj(out_obj, out_obj.name)

vm_obj = WORK / 'NativeAdrenoVm.o'
pub_obj = WORK / 'NativeAdrenoPublish.o'
compile_gpu_cpp(vm_cpp, vm_obj, 'gpu-vm-compile-h24')
compile_gpu_cpp(pub_cpp, pub_obj, 'gpu-publish-compile-h24')
assert mod_init_size(vm_obj) == mod_init_size(H22 / 'gpu_ar/NativeAdrenoVm.o')
assert mod_init_size(pub_obj) == mod_init_size(H22 / 'gpu_ar/NativeAdrenoPublish.o')
vm_nm = subprocess.check_output([str(LLVM_NM), '-g', str(vm_obj)], text=True)
assert '_native_adreno_smmu_observe_diag' in vm_nm

gpu_ar_dir = WORK / 'gpu_ar'
gpu_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H22 / 'gpu_ar/libEldenGpu.a')], 'gpu-extract-h24', WORK, cwd=gpu_ar_dir)
shutil.copy2(vm_obj, gpu_ar_dir / 'NativeAdrenoVm.o')
shutil.copy2(pub_obj, gpu_ar_dir / 'NativeAdrenoPublish.o')
gpu_members = sorted(p.name for p in gpu_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_gpu_ar = gpu_ar_dir / 'libEldenGpu.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_gpu_ar), *gpu_members], 'gpu-ar-h24', WORK, cwd=gpu_ar_dir)
print(f'[PASS] Wave A libEldenGpu.a rebuilt (PR#38 SMMU retry + L727 view-slot + H22 IO-Coherency, 0-UBSAN, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 2. Wave A — kern_exec.o (Job 584): UniXNU PR #366 ecc63a1 (locationd OS_ACTIVITY_MODE=off)
# ---------------------------------------------------------------------------
xres_raw = json.loads((CLEAN_BT_BASE / 'xnu/build/results.json').read_text('utf-8'))
xres = xres_raw['results'] if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
ke_dir = WORK / 'ke_bsd_dir'
shutil.copytree(H19_110G / 'ke_bsd_dir', ke_dir)
ke_src = (W45S2 / 'kernel/kern_exec.c').read_text('utf-8')
ke_src = rep_once(
    ke_src,
    '\t/* Save space for envv[] NULL terminator */\n',
    '\t/* H24 (UniXNU PR #366 ecc63a1): prevent locationd AB-BA deadlock between SCNetworkReachability\n'
    '\t * and libsystem_trace os_state dumps (locationd-state-fix=1 default, 0 disables). */\n'
    '\t{\n'
    '\t\tstatic const char kLocdArg[] __attribute__((section("__DATA_CONST,__const"))) = "locationd-state-fix";\n'
    '\t\tstatic const char kLocdPath[] __attribute__((section("__DATA_CONST,__const"))) = "/usr/libexec/locationd";\n'
    '\t\tstatic const char kLocdEnv[] __attribute__((section("__DATA_CONST,__const"))) = "OS_ACTIVITY_MODE=off";\n'
    '\t\tstatic int locd_fix_enabled = -1;\n'
    '\t\tconst char *exec_path = imgp->ip_strings + strlen(EXECUTABLE_KEY);\n'
    '\t\tif (strcmp(exec_path, kLocdPath) == 0) {\n'
    '\t\t\tint enabled = __atomic_load_n(&locd_fix_enabled, __ATOMIC_RELAXED);\n'
    '\t\t\tif (enabled < 0) {\n'
    '\t\t\t\tint v = 1;\n'
    '\t\t\t\tPE_parse_boot_argn(kLocdArg, &v, sizeof(v));\n'
    '\t\t\t\tenabled = (v != 0) ? 1 : 0;\n'
    '\t\t\t\t__atomic_store_n(&locd_fix_enabled, enabled, __ATOMIC_RELAXED);\n'
    '\t\t\t}\n'
    '\t\t\tif (enabled != 0) {\n'
    '\t\t\t\tconst size_t key_len = sizeof("OS_ACTIVITY_MODE=") - 1;\n'
    '\t\t\t\tbool has_env = false;\n'
    '\t\t\t\tfor (const char *cur = imgp->ip_endargv; cur < imgp->ip_strendp;) {\n'
    '\t\t\t\t\tsize_t slen = strlen(cur);\n'
    '\t\t\t\t\tif (strncmp(cur, kLocdEnv, key_len) == 0) { has_env = true; break; }\n'
    '\t\t\t\t\tcur += slen + 1;\n'
    '\t\t\t\t}\n'
    '\t\t\t\tif (!has_env) {\n'
    '\t\t\t\t\terror = exec_add_user_string(imgp, CAST_USER_ADDR_T(kLocdEnv), UIO_SYSSPACE, TRUE);\n'
    '\t\t\t\t\tif (error) goto bad;\n'
    '\t\t\t\t\tif (imgp->ip_argspace < new_ptr_size) { error = E2BIG; goto bad; }\n'
    '\t\t\t\t\timgp->ip_argspace -= new_ptr_size;\n'
    '\t\t\t\t\timgp->ip_envc++;\n'
    '\t\t\t\t}\n'
    '\t\t\t}\n'
    '\t\t}\n'
    '\t}\n\n'
    '\t/* Save space for envv[] NULL terminator */\n',
    'kern_exec.c PR #366 locationd OS_ACTIVITY_MODE=off',
)
ke_c = ke_dir / 'kern_exec.c'
ke_c.write_text(ke_src, encoding='utf-8')
# Strip UBSAN from Job 584 copy
xres_h24 = dict(xres)
j584_entry = dict(xres['584'])
j584_entry['command'] = strip_ubsan(list(xres['584']['command']))
xres_h24['584'] = j584_entry

ke_obj = WORK / 'kern_exec.o'
compile_xnu_job(
    xres_h24, '584', ke_obj, WORK, 'compile-kern_exec-h24', env,
    replacements_by_basename={
        'kern_exec.c': str(ke_c),
        'EldenWatchdogPolicy.inc': str(ke_dir / 'EldenWatchdogPolicy.inc'),
        'EldenBtRuntime.inc': str(ke_dir / 'EldenBtRuntime.inc'),
        'EldenIconCpuStage.inc': str(ke_dir / 'EldenIconCpuStage.inc'),
    },
    extra_includes=[ke_dir, pathlib.Path('/root/elden-r86-work/UniXNU_elden/lab/wifi-service-owner-v175-20261116/core1')],
    base_overlay_path=(H18D_110G / 'kern_exec_base.overlay.json'), cwd=XNU_BSD_CWD,
)
assert_zero_fp_simd_obj(ke_obj, 'kern_exec.o')
assert mod_init_size(ke_obj) == 0
ke_b = ke_obj.read_bytes()
assert b'locationd-state-fix' in ke_b and b'OS_ACTIVITY_MODE=off' in ke_b and b'.elden_ls_reseed_h19' in ke_b
print(f'[PASS] Wave A kern_exec.o rebuilt (PR#366 locationd + 110G H19 markers, 0-UBSAN, 0 FP/SIMD, {ke_obj.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 3. Wave B — libShengUfs.a (PR #18 4-slot pipelined reads + H23 PR #16 + 110G guard)
# ---------------------------------------------------------------------------
ufs_src_dir = WORK / 'ufs_src'
shutil.copytree(H23 / 'ufs_src', ufs_src_dir)
assert (ufs_src_dir / 'EldenSdamRecovery.inc').read_text('utf-8').count('118111600640ULL') >= 2

# 3a. Non-blocking nativeSlotTryTake() on gQueuePool in EldenQueuePrelude.inc
qp_p = ufs_src_dir / 'EldenQueuePrelude.inc'
qp_txt = qp_p.read_text('utf-8')
qp_txt = rep_once(
    qp_txt,
    'static void nativeSlotGive(const UfsSlot &slot){',
    'static bool nativeSlotTryTake(UfsSlot &out){\n'
    '    if(!gHost.lock||panic_active()||queueFailed()||queueFinalStop())return false;\n'
    '    IOLockLock(gHost.lock);queueApplyStopLocked();\n'
    '    EldenUfsWaiter waiter={};EldenUfsPoolResult result=elden_ufs_pool_enqueue(&gQueuePool,&waiter);\n'
    '    if(result==EldenUfsQueued&&waiter.state==1)elden_ufs_pool_cancel(&gQueuePool,&waiter);\n'
    '    bool good=waiter.state==2&&!queueFailed()&&!queueFinalStop();\n'
    '    if(good){out=gSlotGeom[waiter.lease.slot];out.lease=waiter.lease;}\n'
    '    else if(waiter.state==2)elden_ufs_pool_release(&gQueuePool,&waiter.lease);\n'
    '    IOLockUnlock(gHost.lock);return good;\n'
    '}\n'
    'static void nativeSlotGive(const UfsSlot &slot){',
    'EldenQueuePrelude.inc non-blocking nativeSlotTryTake',
)
qp_p.write_text(qp_txt, encoding='utf-8')

# 3b. 4-slot pipelined multi-chunk READ(10) inside hostRead4k (opt-out elden-ufs-readv=0, fallback single-slot)
rc_p = ufs_src_dir / 'RootCommands.h'
rc_txt = rc_p.read_text('utf-8')
rc_txt = rep_once(
    rc_txt,
    """    if(!prds&&blocks>kDataMax/4096){
        const uint32_t step=blocks>kXferMax/4096?kXferMax/4096:kDataMax/4096;
        for(uint32_t done=0;done<blocks;done+=step){
            uint32_t count=blocks-done>step?step:blocks-done;
            IOReturn result=hostRead4k(lun,lba+done,count,static_cast<uint8_t*>(dst)+uint64_t(done)*4096);
            if(result!=kIOReturnSuccess)return result;
        }
        return kIOReturnSuccess;
    }""",
    """    if(!prds&&blocks>kDataMax/4096){
        static int32_t sReadvEnabled=-1;
        if(__atomic_load_n(&sReadvEnabled,__ATOMIC_RELAXED)<0){
            uint32_t v=1u;(void)PE_parse_boot_argn("elden-ufs-readv",&v,sizeof(v));
            __atomic_store_n(&sReadvEnabled,v?1:0,__ATOMIC_RELAXED);
        }
        const uint32_t step=kDataMax/4096;
        if(__atomic_load_n(&sReadvEnabled,__ATOMIC_RELAXED)!=0 && !panic_active()){
            /* H24 (ShengUfs PR #18): pipeline up to kReadPipe=4 concurrent 128 KiB READ(10) slots
             * across gQueuePool (slot 0 waits; slots 1..3 use non-blocking nativeSlotTryTake to avoid
             * slot-wait deadlock; any unissued/failed chunk falls back cleanly to single-slot hostRead4k). */
            static constexpr unsigned kReadPipe=4u;
            IOReturn finalRc=kIOReturnSuccess;
            uint32_t done=0;
            while(done<blocks){
                UfsSlot slots[kReadPipe]={};
                bool taken[kReadPipe]={},inFlight[kReadPipe]={};
                uint64_t dl[kReadPipe]={};
                uint32_t scsiSt[kReadPipe]={};
                uint32_t chunkCnt[kReadPipe]={};
                uint64_t chunkLba[kReadPipe]={};
                uint8_t *chunkDst[kReadPipe]={};
                unsigned n=0;
                for(;n<kReadPipe&&done<blocks;++n){
                    uint32_t c=(blocks-done)>step?step:(blocks-done);
                    chunkCnt[n]=c;chunkLba[n]=lba+done;
                    chunkDst[n]=static_cast<uint8_t*>(dst)+uint64_t(done)*4096;
                    done+=c;
                }
                for(unsigned i=0;i<n;++i){
                    bool got=(i==0)?nativeSlotTake(slots[i]):nativeSlotTryTake(slots[i]);
                    if(!got)continue;
                    taken[i]=true;slots[i].diagnostic->lba=chunkLba[i];
                    __atomic_fetch_add(&gStagedCommands,1ull,__ATOMIC_RELAXED);
                    const uint64_t cl=chunkLba[i];const uint32_t cc=chunkCnt[i];
                    uint8_t cdb[10]={0x28,0,uint8_t(cl>>24),uint8_t(cl>>16),uint8_t(cl>>8),uint8_t(cl),0,uint8_t(cc>>8),uint8_t(cc),0};
                    if(hostScsiIssue(slots[i],lun,cdb,10,2,cc*4096U,10000000,&dl[i],&scsiSt[i])==kIOReturnSuccess){
                        inFlight[i]=true;
                    }else{
                        nativeSlotGive(slots[i]);taken[i]=false;
                    }
                }
                for(unsigned i=0;i<n;++i){
                    if(!inFlight[i])continue;
                    const IOReturn st=hostScsiAwait(slots[i],lun,chunkCnt[i]*4096U,dl[i],&scsiSt[i],nullptr,2);
                    if(st==kIOReturnSuccess)memcpy(chunkDst[i],slots[i].data,chunkCnt[i]*4096U);
                    nativeSlotGive(slots[i]);taken[i]=false;
                    if(st!=kIOReturnSuccess)inFlight[i]=false;
                }
                for(unsigned i=0;i<n;++i){
                    if(inFlight[i])continue;
                    const IOReturn st=hostRead4k(lun,chunkLba[i],chunkCnt[i],chunkDst[i]);
                    if(st!=kIOReturnSuccess&&finalRc==kIOReturnSuccess)finalRc=st;
                }
                if(finalRc!=kIOReturnSuccess)return finalRc;
            }
            return kIOReturnSuccess;
        }
        for(uint32_t done=0;done<blocks;done+=step){
            uint32_t count=blocks-done>step?step:blocks-done;
            IOReturn result=hostRead4k(lun,lba+done,count,static_cast<uint8_t*>(dst)+uint64_t(done)*4096);
            if(result!=kIOReturnSuccess)return result;
        }
        return kIOReturnSuccess;
    }""",
    'RootCommands.h PR #18 4-slot pipelined hostRead4k',
)
rc_p.write_text(rc_txt, encoding='utf-8')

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
run(ufs_cmd, 'shengufs-compile-h24', WORK, cwd=ufs_cwd, env=env)
assert_zero_fp_simd_obj(new_ufs_obj, 'ShengUfs.o')
assert mod_init_size(new_ufs_obj) == mod_init_size(H23 / 'ShengUfs.o')
assert b'elden-ufs-readv' in new_ufs_obj.read_bytes()
ufs_ar_dir = WORK / 'ufs_ar'
ufs_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H23 / 'ufs_ar/libShengUfs.a')], 'ufs-extract-h24', WORK, cwd=ufs_ar_dir)
shutil.copy2(new_ufs_obj, ufs_ar_dir / 'ShengUfs.o')
ufs_members = sorted(p.name for p in ufs_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_ufs_ar = ufs_ar_dir / 'libShengUfs.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_ufs_ar), *ufs_members], 'ufs-ar-h24', WORK, cwd=ufs_ar_dir)
print(f'[PASS] Wave B libShengUfs.a rebuilt (PR#18 4-slot pipelined readv + PR#16 + 110G guard, 0 FP/SIMD, {new_ufs_obj.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 4. Wave B — libNativeLegacyDisplay.late.a (GopFramebuffer ac8a31a wake fence)
# ---------------------------------------------------------------------------
dcmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
dov = json.loads((H18C / 'disp-compile-h18c.overlay.json').read_text('utf-8'))
wt_disp = AGY_WT / 'profiles/v104-display-cache/sources/NativeLegacyDisplay.cpp'
wt_abi = AGY_WT / 'profiles/v91/native-build/extra/c03770f68027/OriginalLegacyFramebufferABI.h'
assert 'sheng_display_standby_wait_awake' in wt_disp.read_text('utf-8')
patch_vfs_overlay(dov, {'NativeLegacyDisplay.cpp': str(wt_disp), 'OriginalLegacyFramebufferABI.h': str(wt_abi)})
dov_p = WORK / 'disp-h24.overlay.json'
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
run(dcmd, 'disp-compile-h24', WORK, cwd=WORK, env=env)
assert_zero_fp_simd_obj(raw_disp, 'NativeLegacyDisplay.raw.o')
late_disp = WORK / 'NativeLegacyDisplay.late.o'
shutil.copy2(raw_disp, late_disp)
subprocess.run([
    str(LLVM_BIN / 'llvm-objcopy'),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp',
    str(late_disp),
], check=True)
assert mod_init_size(late_disp) == 0
disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H21 / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(late_disp)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] Wave B libNativeLegacyDisplay.late.a rebuilt (ac8a31a wake fence + 0-UBSAN + 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 5. Wave B — libEldenPcie.a (smmu_DmaMemory.o PR #14 multi-UPL contiguity)
# ---------------------------------------------------------------------------
smmu_dma_o = WORK / 'smmu_DmaMemory.o'
smmu_cmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
smmu_ov = json.loads((H16S / 'gpu-runtime-compile-h16s.overlay.json').read_text('utf-8'))
wt_dma_cpp = AGY_WT / 'drivers/EldenSmmu/DmaMemory.cpp'
assert 'PR #14 (78082a6)' in wt_dma_cpp.read_text('utf-8')
for r in smmu_ov['roots']:
    if r['name'].endswith('/NativeLegacyDisplay.cpp') or r['external-contents'].endswith('/EldenGpuRuntime.cpp'):
        r['external-contents'] = str(wt_dma_cpp)
smmu_ov_p = WORK / 'smmu-dma-h24.overlay.json'
smmu_ov_p.write_text(json.dumps(smmu_ov), encoding='utf-8')
smmu_cmd[smmu_cmd.index('-ivfsoverlay') + 1] = str(smmu_ov_p)
smmu_cmd[smmu_cmd.index('-o') + 1] = str(smmu_dma_o)
for i in range(len(smmu_cmd) - 1, -1, -1):
    if smmu_cmd[i].endswith('.cpp'):
        smmu_cmd[i] = str(wt_dma_cpp)
        break
ins_s = smmu_cmd.index('-cc1') + 1
smmu_cmd = smmu_cmd[:ins_s] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(AGY_WT / 'drivers/EldenSmmu'),
    '-I', str(AGY_WT / 'drivers'),
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + smmu_cmd[ins_s:]
run(smmu_cmd, 'smmu-dma-compile-h24', WORK, cwd=gpu_iokit_cwd, env=env)
assert_zero_fp_simd_obj(smmu_dma_o, 'smmu_DmaMemory.o')
assert mod_init_size(smmu_dma_o) == 0
pcie_ar_dir = WORK / 'pcie_ar'
pcie_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H18C / 'pcie_ar/libEldenPcie.a')], 'pcie-extract-h24', WORK, cwd=pcie_ar_dir)
shutil.copy2(smmu_dma_o, pcie_ar_dir / 'smmu_DmaMemory.o')
pcie_members = sorted(p.name for p in pcie_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_pcie_ar = pcie_ar_dir / 'libEldenPcie.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_pcie_ar), *pcie_members], 'pcie-ar-h24', WORK, cwd=pcie_ar_dir)
print(f'[PASS] Wave B libEldenPcie.a rebuilt (PR#14 multi-UPL DmaMemory.o, 0-UBSAN, 0 FP/SIMD, {smmu_dma_o.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 6. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
fl_lines = (H23 / 'link.filelist').read_text('utf-8').splitlines()
swapped_ke = False
new_fl = []
for line in fl_lines:
    if line.endswith('/kern_exec.o'):
        new_fl.append(str(ke_obj))
        swapped_ke = True
    else:
        new_fl.append(line)
assert swapped_ke, 'kern_exec.o not found in link.filelist'
fl_p = WORK / 'link.filelist'
fl_p.write_text('\n'.join(new_fl) + '\n', encoding='utf-8')

lc = json.loads((H23 / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'gpu': False, 'ufs': False, 'disp': False, 'pcie': False}
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True
    elif 'libEldenGpu.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_gpu_ar}'); swaps['gpu'] = True
    elif 'libShengUfs.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_ufs_ar}'); swaps['ufs'] = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}'); swaps['disp'] = True
    elif 'libEldenPcie.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_pcie_ar}'); swaps['pcie'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h24-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in ('ELDEN_GPU_IOCOHER pass=1', 'elden-commpage-crypto', 'locationd-state-fix', 'elden-ufs-readv'):
    assert tok in nm_strings, f'Missing string in native.macho: {tok}'
nm_syms = subprocess.check_output([str(LLVM_NM), str(native_macho)], text=True)
assert '_native_adreno_smmu_observe_diag' in nm_syms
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
run(pre, 'prelink-h24-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h24-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 7. Repack NGPUADD2 & TrustCache (W51-S25 + elden-appregd + bench-s25) & AVB-sign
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
    w51s25_bytes = W51S25_BIN.read_bytes()
    w51s25_cr_bytes = W51S25_CR.read_bytes()
    appregd_bytes = APPREGD_BIN.read_bytes()
    appregd_plist_bytes = APPREGD_PLIST.read_bytes()
    bench_bytes = BENCH_BIN.read_bytes()
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s25_bytes, 9); rs = len(w51s25_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s25_cr_bytes, 9); rs = len(w51s25_cr_bytes); replaced_cr = True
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
        bench_uuid = hashlib.sha256(b'org.elden.gpu-bench-s25:' + BENCH_CDHASH).digest()[:16]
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
    'wave': 'H24-110g',
    'metal_bundle': 'W51-S25',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'bench_cdhash': BENCH_CDHASH.hex(),
    'images': [
        make_img('boot-signed-h24-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h24-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h24-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h24-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
