#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S23 + elden-appregd), and AVB-sign
[H22]-110g (120Hz pen, 165Hz full, and 120Hz bench) in WSL Ubuntu-22.04.

Fixes ALL 4 verified GPU performance bottlenecks discovered by Android Vulkan vs iPadOS Metal benchmarking:
  1. Hardware IO-Coherency 3-cache-line bidirectional snoop self-test in EldenGpuRuntime.cpp:
     Proves CPU->GPU (CP_MEM_TO_MEM) & GPU->CPU (CP_MEM_WRITE) snoop on WB-RWA Inner-Shareable page
     (MAIR=0xff, SH=3), then enables native_adreno_io_coherent=1 + native_adreno_owned_coherent=1
     (opt-out: elden-gpu-iocoher=0). Unlocks Adreno 830 L2/LLC caching & eliminates non-cacheable 6.65 GB/s cliff!
  2. Deferred 5 ms GMU OOB release grace window in EldenGpuRuntime.cpp (opt-out: elden-gpu-oob-grace=0):
     Stops releaseOobGpu() from collapsing GX into IFPC on every single CP_RB_WPTR write / submit,
     slashing submit+fence latency while keeping full IFPC power saving when idle >= 5 ms!
  3. Fixed elden_gpu_dcvs_tune_tick() busy detection & bandwidth floor:
     Boosts to topOpp (1100 MHz) + full bw=7 whenever outstanding > 0 or submits >= 8/500ms,
     and never drops bw to 1 (2.13 GB/s) while GPU is active.
  4. CiscoMac W51-S23 (CDHash=26a8296f...):
     Fixed-priority PRI 48R non-decaying _rtCompletionExecutor for client devices (matches PRI 48R submit executor).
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
    run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6,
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

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h22-110g')
H16S = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h16-super')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H21 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h21-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h22-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S23_BIN = OUT / 'NativeAdrenoMetalV2_w51s23'
W51S23_CR = OUT / 'CodeResources_w51s23'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'
BENCH_BIN = OUT / 'elden-gpu-bench'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('26a8296f1acc5bf74609f7e2b39653631f3b34b6')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')
BENCH_CDHASH = bytes.fromhex('0429fb5e75d7806391ba67df8c5d141ce30ba768')

for p in (W51S23_BIN, W51S23_CR, APPREGD_BIN, APPREGD_PLIST, BENCH_BIN):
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
# 1. Patch EldenGpuRuntime.cpp (IO-Coherency 3-line snoop + 5ms OOB grace + DCVS fix)
#    and rebuild EldenGpuRuntime.o -> libEldenGpu.a
# ---------------------------------------------------------------------------
rt_src = (H16S / 'EldenGpuRuntime.cpp').read_text('utf-8')

# 1a. Declare native_adreno_io_coherent / native_adreno_owned_coherent & OOB grace state
rt_src = rep_once(
    rt_src,
    'extern "C" volatile uint32_t native_adreno_wc_enabled;',
    'extern "C" volatile uint32_t native_adreno_wc_enabled;\n'
    'extern "C" volatile uint32_t native_adreno_io_coherent;\n'
    'extern "C" volatile uint32_t native_adreno_owned_coherent;\n'
    'static constexpr uint64_t kEldenGpuOobGraceUs = 5000ULL;\n'
    'static volatile uint32_t oobGpuGraceEnabled = 1u;\n'
    'static volatile uint64_t oobGpuLastReleaseUs = 0ULL;',
    'extern coherent + oob grace decls',
)

# 1b. Deferred 5 ms OOB release in releaseOobGpu() + helper flushOobGpuIfIdleLocked()
rt_src = rep_once(
    rt_src,
    '''static void releaseOobGpu() {
    if(!__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE))return;
    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
    if(!st || !st->oob_lock)return;
    IOLockLock(st->oob_lock);
    if(!__atomic_load_n(&oobGpuRefCount,__ATOMIC_RELAXED)) {IOLockUnlock(st->oob_lock);return;}
    const uint32_t next=__atomic_sub_fetch(&oobGpuRefCount,1u,__ATOMIC_ACQ_REL);
    __atomic_fetch_add(&oobGpuReleases,1ULL,__ATOMIC_RELAXED);
    if(next==0u && __atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE) && st->gmu.gpu_oob_held && !st->gmu.poisoned) {
        if(Sm8750GmuGpuOob(&st->gmu,0,&st->runtime))__atomic_fetch_add(&oobGpuErrors,1u,__ATOMIC_RELAXED);
        else __atomic_fetch_add(&oobGpuHwClears,1ULL,__ATOMIC_RELAXED);
    }
    IOLockUnlock(st->oob_lock);
}''',
    '''static void flushOobGpuLocked(State *st,bool force) {
    if(!st || !__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE))return;
    if(__atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)!=0u)return;
    if(!st->gmu.gpu_oob_held || st->gmu.poisoned)return;
    if(!force && __atomic_load_n(&oobGpuGraceEnabled,__ATOMIC_ACQUIRE)) {
        const uint64_t lastUs=__atomic_load_n(&oobGpuLastReleaseUs,__ATOMIC_ACQUIRE);
        const uint64_t nowUs=clockUs();
        if(nowUs>=lastUs && (nowUs-lastUs)<kEldenGpuOobGraceUs)return;
    }
    if(Sm8750GmuGpuOob(&st->gmu,0,&st->runtime))__atomic_fetch_add(&oobGpuErrors,1u,__ATOMIC_RELAXED);
    else __atomic_fetch_add(&oobGpuHwClears,1ULL,__ATOMIC_RELAXED);
}
static void releaseOobGpu() {
    if(!__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE))return;
    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
    if(!st || !st->oob_lock)return;
    IOLockLock(st->oob_lock);
    if(!__atomic_load_n(&oobGpuRefCount,__ATOMIC_RELAXED)) {IOLockUnlock(st->oob_lock);return;}
    const uint32_t next=__atomic_sub_fetch(&oobGpuRefCount,1u,__ATOMIC_ACQ_REL);
    __atomic_fetch_add(&oobGpuReleases,1ULL,__ATOMIC_RELAXED);
    if(next==0u) {
        __atomic_store_n(&oobGpuLastReleaseUs,clockUs(),__ATOMIC_RELEASE);
        if(!__atomic_load_n(&oobGpuGraceEnabled,__ATOMIC_ACQUIRE)) {
            flushOobGpuLocked(st,true);
        }
    }
    IOLockUnlock(st->oob_lock);
}''',
    'releaseOobGpu deferred 5ms grace',
)

# 1c. Flush OOB cleanly before GMU P1 lower (idleVotes down)
rt_src = rep_once(
    rt_src,
    '''        IOLockLock(st->oob_lock);
        if(!st->gmu.poisoned && __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)==0u) {
            const unsigned opp=(st->startup.gpu_count>kEldenGpuGmuP1IdleOpp)?kEldenGpuGmuP1IdleOpp:st->initial;''',
    '''        IOLockLock(st->oob_lock);
        flushOobGpuLocked(st,true);
        if(!st->gmu.poisoned && __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)==0u) {
            const unsigned opp=(st->startup.gpu_count>kEldenGpuGmuP1IdleOpp)?kEldenGpuGmuP1IdleOpp:st->initial;''',
    'flushOobGpuLocked before GMU P1 down',
)

# 1d. Add 3-cache-line bidirectional hardware IO-coherency self-test right after Elden GPU fence
rt_src = rep_once(
    rt_src,
    '''    if(sub_rc || fw_rc!=NativeAdrenoRingFenceComplete || sc0!=packet[3] || hlth_rc)return -1;
    static const NativeAdrenoAbiDeviceInfo info={NativeAdrenoChipA830,12u<<20,0x4000000,0x1fffffffff000ull,''',
    '''    if(sub_rc || fw_rc!=NativeAdrenoRingFenceComplete || sc0!=packet[3] || hlth_rc)return -1;
    {
        /* H22 (nx789j Wave-54): Bidirectional 3-cache-line hardware IO-coherency self-test.
         * Proves CPU->GPU (CP_MEM_TO_MEM) and GPU->CPU (CP_MEM_WRITE) hardware snoop on a
         * normal WB-RWA Inner-Shareable page (MAIR=0xff, SH=3) before advertising OwnedCoherent. */
        uint32_t wantCoher=1u,wantGrace=1u;
        PE_parse_boot_argn("elden-gpu-iocoher",&wantCoher,sizeof(wantCoher));
        PE_parse_boot_argn("elden-gpu-oob-grace",&wantGrace,sizeof(wantGrace));
        __atomic_store_n(&oobGpuGraceEnabled,wantGrace?1u:0u,__ATOMIC_RELEASE);
        if(wantCoher) {
            NativeAdrenoMemory coherMem;
            uint64_t coherHandle=0;
            constexpr uint64_t kCoherIova=0x310000ULL;
            constexpr uint32_t kC2gExp=0xa55a1234u,kG2cExp=0xc0de7e57u;
            IOReturn aRc=coherMem.allocate(4096u,g.gpu_report.output_bits?g.gpu_report.output_bits:40u,true,4096u);
            IOReturn mRc=(aRc==kIOReturnSuccess)?g.gpu_context.vm()->map(&coherMem,0,kCoherIova,ArmSmmu4KRead|ArmSmmu4KWrite,1u,3u,&coherHandle):aRc;
            if(aRc==kIOReturnSuccess && mRc==kIOReturnSuccess && coherMem.mapping()) {
                (void)g.gpu_context.vm()->invalidateTlb();
                auto *w=reinterpret_cast<volatile uint32_t *>(coherMem.mapping());
                w[0]=0x11111111u; w[16]=0x22222222u; w[32]=0x33333333u;
                (void)NativeAdrenoMaintainOwnedPages(coherMem.mapping(),4096u,NativeAdrenoCleanInvalidate);
                /* Warm lines 1 & 2 into CPU L1, then dirty line 0 in CPU L1 ONLY (no dc cvac). */
                uint32_t warm1=w[16],warm2=w[32]; (void)warm1; (void)warm2;
                w[0]=kC2gExp;
                __asm__ volatile("dmb ish" ::: "memory");
                uint32_t pk[11];
                if(!AdrenoPM4Type7(0x73,5,&pk[0]) && !AdrenoPM4Type7(0x3d,3,&pk[6]) && !AdrenoPM4Type7(0x26,0,&pk[10])) {
                    pk[1]=0u;
                    pk[2]=uint32_t(kCoherIova+0x40u); pk[3]=0u;
                    pk[4]=uint32_t(kCoherIova+0x00u); pk[5]=0u;
                    pk[7]=uint32_t(kCoherIova+0x80u); pk[8]=0u; pk[9]=kG2cExp;
                    uint32_t cfence=0,cobs=0;
                    int csub=g.ring.submit(pk,11,&cfence);
                    int cwait=csub?-1:int(g.ring.wait(cfence,&clock_io,200000,&cobs));
                    __asm__ volatile("dmb ish" ::: "memory");
                    uint32_t c2gGot=w[16],g2cGot=w[32];
                    int chlth=health();
                    if(!csub && cwait==NativeAdrenoRingFenceComplete && !chlth && c2gGot==kC2gExp && g2cGot==kG2cExp) {
                        native_adreno_io_coherent=1u;
                        native_adreno_owned_coherent=1u;
                        IOLog("ELDEN_GPU_IOCOHER pass=1 c2g=%08x/%08x g2c=%08x/%08x owned=1 grace_us=%llu\\n",
                              c2gGot,kC2gExp,g2cGot,kG2cExp,(unsigned long long)(wantGrace?kEldenGpuOobGraceUs:0ULL));
                    } else {
                        IOLog("ELDEN_GPU_IOCOHER pass=0 sub=%d wait=%d hlth=%d c2g=%08x/%08x g2c=%08x/%08x\\n",
                              csub,cwait,chlth,c2gGot,kC2gExp,g2cGot,kG2cExp);
                    }
                }
                (void)g.gpu_context.vm()->unmap(coherHandle);
            } else {
                IOLog("ELDEN_GPU_IOCOHER skip alloc=0x%x map=0x%x\\n",unsigned(aRc),unsigned(mRc));
            }
            coherMem.release();
        }
    }
    static const NativeAdrenoAbiDeviceInfo info={NativeAdrenoChipA830,12u<<20,0x4000000,0x1fffffffff000ull,''',
    '3-line IO-coherency self-test',
)

# 1e. Fix elden_gpu_dcvs_tune_tick(): boost to topOpp (1100 MHz) + bw=7 on active heavy load,
#     never drop bw=1 while active, and flush deferred OOB when truly idle!
rt_src = rep_once(
    rt_src,
    '''    /* Pure integer busy proxy in 500ms window: 60 submits/500ms == 120 Hz saturated. */
    const uint32_t busyPct=(submits>=60u)?100u:((submits*100u)/60u);
    uint32_t want=cur?cur:st->initial;
    uint32_t reason=0u;
    if((busyPct>topPct) || (dispTop && submits>0u)) {
        want=topOpp;reason=1u;
        __atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);
    } else if(outstanding || submits>0u) {
        if(want<actMin) {want=actMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
        else if(want>actMin && busyPct<=(topPct>15u?(topPct-15u):50u)) {
            const uint32_t streak=__atomic_add_fetch(&dcvsDownStreak,1u,__ATOMIC_ACQ_REL);
            if(streak>=4u) {want=want-1u;reason=3u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
        } else {__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
    } else if(quietUs>=400000ULL) {
        want=1u;reason=4u;
        __atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);
    }
    if(want<1u)want=1u;
    if(want>topOpp)want=topOpp;
    if(want==cur)return;
    /* Strict lock hierarchy: idleVotesLock -> st->oob_lock (same as Pack #34 GMU P1). */
    IOLockLock(idleVotesLock);
    if(!__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE) && !__atomic_load_n(&dcvsTuneBlocked,__ATOMIC_ACQUIRE)) {
        IOLockLock(st->oob_lock);
        if(!st->gmu.poisoned && __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)==0u) {
            const unsigned wantBw=(want>=st->initial)?st->bandwidth:(st->bandwidth>1u?1u:st->bandwidth);
            const Sm8750GmuStatus gs=Sm8750GmuSetPerformance(&st->gmu,want,wantBw,&st->runtime);''',
    '''    /* H22 DCVS fix: heavy compute/3D CBs take 5-20ms each (<50 submits/500ms at 100% busy).
     * Boost to topOpp (1100 MHz) + full bw whenever GPU has in-flight work or >=8 submits/500ms,
     * and flush deferred OOB once truly idle >= 5ms so IFPC power-saving stays intact. */
    const uint32_t busyPct=(submits>=60u)?100u:((submits*100u)/60u);
    uint32_t want=cur?cur:st->initial;
    uint32_t reason=0u;
    if(outstanding || submits>=8u || (busyPct>topPct) || (dispTop && submits>0u)) {
        want=topOpp;reason=1u;
        __atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);
    } else if(submits>0u) {
        if(want<actMin) {want=actMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
        else if(want>actMin && busyPct<=(topPct>15u?(topPct-15u):50u)) {
            const uint32_t streak=__atomic_add_fetch(&dcvsDownStreak,1u,__ATOMIC_ACQ_REL);
            if(streak>=4u) {want=want-1u;reason=3u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
        } else {__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
    } else if(quietUs>=400000ULL) {
        want=1u;reason=4u;
        __atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);
    }
    if(want<1u)want=1u;
    if(want>topOpp)want=topOpp;
    if(want==cur) {
        if(!outstanding && submits==0u && quietUs>=kEldenGpuOobGraceUs && st->gmu.gpu_oob_held) {
            IOLockLock(st->oob_lock);
            flushOobGpuLocked(st,false);
            IOLockUnlock(st->oob_lock);
        }
        return;
    }
    /* Strict lock hierarchy: idleVotesLock -> st->oob_lock (same as Pack #34 GMU P1). */
    IOLockLock(idleVotesLock);
    if(!__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE) && !__atomic_load_n(&dcvsTuneBlocked,__ATOMIC_ACQUIRE)) {
        IOLockLock(st->oob_lock);
        if(!outstanding && submits==0u) flushOobGpuLocked(st,false);
        if(!st->gmu.poisoned && __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)==0u) {
            const unsigned wantBw=(want>=8u)?st->bandwidth:((want>=actMin && st->bandwidth>3u)?3u:(st->bandwidth>1u?1u:st->bandwidth));
            const Sm8750GmuStatus gs=Sm8750GmuSetPerformance(&st->gmu,want,wantBw,&st->runtime);''',
    'DCVS busy detection & bw floor + OOB idle flush',
)

rt_cpp = WORK / 'EldenGpuRuntime.cpp'
rt_cpp.write_text(rt_src, encoding='utf-8')

# Compile EldenGpuRuntime.cpp using NativeLegacyDisplay.cpp cc1 template + H16S derived headers
ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
gcmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
gov = json.loads((H16S / 'gpu-runtime-compile-h16s.overlay.json').read_text('utf-8'))
for r in gov['roots']:
    if r['name'].endswith('/NativeLegacyDisplay.cpp') or r['external-contents'].endswith('/EldenGpuRuntime.cpp'):
        r['external-contents'] = str(rt_cpp)
gov_p = WORK / 'gpu-runtime-h22.overlay.json'
gov_p.write_text(json.dumps(gov), encoding='utf-8')
gcmd[gcmd.index('-ivfsoverlay') + 1] = str(gov_p)
gpu_rt_o = WORK / 'EldenGpuRuntime.o'
gcmd[gcmd.index('-o') + 1] = str(gpu_rt_o)
for i in range(len(gcmd) - 1, -1, -1):
    if gcmd[i].endswith('.cpp'):
        gcmd[i] = str(rt_cpp)
        break
ins_g = gcmd.index('-cc1') + 1
gcmd = gcmd[:ins_g] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(H16S / 'gpu_derived_hdrs'),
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
run(gcmd, 'gpu-runtime-compile-h22', WORK, cwd=BASE_NATIVE / 'build/project/records/cpu-full-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT', env=env)
assert_zero_fp_simd_obj(gpu_rt_o, 'EldenGpuRuntime.o')
assert mod_init_size(gpu_rt_o) == mod_init_size(H16S / 'EldenGpuRuntime.o')
rt_bytes = gpu_rt_o.read_bytes()
assert b'ELDEN_GPU_IOCOHER pass=1' in rt_bytes and b'elden-gpu-oob-grace' in rt_bytes

gpu_ar_dir = WORK / 'gpu_ar'
gpu_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H16S / 'gpu_ar/libEldenGpu.a')], 'gpu-extract-h22', WORK, cwd=gpu_ar_dir)
shutil.copy2(gpu_rt_o, gpu_ar_dir / 'EldenGpuRuntime.o')
gpu_members = sorted(p.name for p in gpu_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_gpu_ar = gpu_ar_dir / 'libEldenGpu.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_gpu_ar), *gpu_members], 'gpu-ar-h22', WORK, cwd=gpu_ar_dir)
print(f'[PASS] libEldenGpu.a rebuilt (IO-Coherency + 5ms OOB grace + DCVS fix, 0-UBSAN, 0 FP/SIMD, {gpu_rt_o.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 2. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
fl_p = WORK / 'link.filelist'
shutil.copy2(H21 / 'link.filelist', fl_p)
lc = json.loads((H21 / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swapped_gpu = False
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True
    elif 'libEldenGpu.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_gpu_ar}'); swapped_gpu = True
    else:
        new_lc.append(a)
assert swapped_gpu
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h22-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
assert 'ELDEN_GPU_IOCOHER pass=1' in nm_strings
assert 'IOMaximumByteCountRead' in nm_strings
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
run(pre, 'prelink-h22-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h22-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 3. Repack NGPUADD2 & TrustCache (prod + bench) and AVB-sign 3 images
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
    w51s23_bytes = W51S23_BIN.read_bytes()
    w51s23_cr_bytes = W51S23_CR.read_bytes()
    appregd_bytes = APPREGD_BIN.read_bytes()
    appregd_plist_bytes = APPREGD_PLIST.read_bytes()
    bench_bytes = BENCH_BIN.read_bytes()
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s23_bytes, 9); rs = len(w51s23_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s23_cr_bytes, 9); rs = len(w51s23_cr_bytes); replaced_cr = True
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
    mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
    moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
    mods = [tc_replaced[o:(moffs[i + 1] if i + 1 < mcnt else len(tc_replaced))] for i, o in enumerate(moffs)]
    tail_mod = mods[-1]
    appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
    mods.append(struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_mod[44:48])
    if bench_mode:
        bench_uuid = hashlib.sha256(b'org.elden.gpu-bench:' + BENCH_CDHASH).digest()[:16]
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
    print(f'[PASS] {name} session={sess} sha256={chk.sha256} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)

make_img('boot-signed-h22-110g-120hz-pen.img', old_args, tc_prod, gpu_prod)
make_img('boot-signed-h22-110g-165hz-full.img', old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165', 1), tc_prod, gpu_prod)
make_img('boot-signed-h22-110g-120hz-bench.img', old_args + ' elden-gpu-bench=1', tc_bench, gpu_bench)
