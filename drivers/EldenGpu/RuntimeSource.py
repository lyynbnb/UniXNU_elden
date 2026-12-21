"""Derive the Elden runtime from a hash-pinned real A830 implementation."""
from pathlib import Path
import hashlib,json
HERE=Path(__file__).resolve().parent
def sha(b):return hashlib.sha256(b).hexdigest()
def once(s,a,b):
    if s.count(a)!=1:raise ValueError('Runtime source anchor not unique: '+a[:90])
    return s.replace(a,b)
def board():
    spec=json.loads((HERE/'upstream/source.json').read_text());raw=(HERE/'upstream/PaganiGpu.cpp').read_bytes().replace(b'\r\n',b'\n')
    if sha(raw)!=spec['sha256']:raise ValueError('Donor runtime source changed')
    s=raw.decode().replace('\r\n','\n')
    # Keep the real platform operations; discard phone-only status integration.
    s=s[:s.index('extern "C" int pagani_gpu_start()')]
    s=once(s,'#include <IOKit/IOLib.h>','#include <IOKit/IOLib.h>\n#include <IOKit/IOLocks.h>')
    s=once(s,'#include "PaganiGpuVotes.h"','#include "EldenGpuVotes.h"\n#include "Runtime.h"\n#include "Sm8750Rpmh.h"')
    s=once(s,'#include "PeripheralStatus.h"','')
    s=once(s,'int startup_result=kIOReturnNotReady;','')
    for line in ['extern "C" void boot_progress_display_status(const char *,uint64_t);',
                 'extern "C" int boot_log_export_put(uint32_t,uint32_t,uint32_t,const void *,uint32_t) {return -1;}',
                 'extern "C" void pagani_gpu_trace_start();']:
        s=once(s,line,'')
    s=once(s,'namespace {','''extern "C" int elden_recovery_armed(void);
extern "C" int elden_recovery_rpc_ready(void);
extern "C" IOReturn native_adreno_quiesce_for_reboot(uint32_t);
extern "C" void native_adreno_close_gate(void);
extern "C" void elden_gpu_framebuffer_block_for_reboot(void);
extern "C" volatile int32_t native_adsp_stats[16];
extern "C" IOReturn armcpu_spi_attach(uint32_t intid,bool edge,void (*handler)(void *),void *context,uint32_t *readback,uint64_t *router) __attribute__((weak_import));
extern "C" IOReturn armcpu_spi_mask(uint32_t intid,bool masked) __attribute__((weak_import));
extern "C" void native_adreno_gpu_fence_irq(uint32_t hwDone) __attribute__((weak_import));
extern "C" volatile uint32_t elden_screen_off_state __attribute__((weak_import));
extern "C" uint32_t elden_dpu_dark_vfp_active_hz(void) __attribute__((weak_import));
extern "C" volatile uint32_t elden_dpu_panel_scanout_stopped __attribute__((weak_import));
namespace {
static volatile uint32_t runtimeState=EldenGpuIdle,runtimeStage,runtimeResult,stopRequested;
static constexpr uint32_t kEldenGpuIdleVotesDefault=1u; /* Wave 47-S4 promoted default-on (+0 B boot-args); elden-gpu-idle-votes=0 fuse */
static constexpr uint64_t kEldenGpuIdleVotesDelayUs=1000000ULL; /* > 1000 ms screen-off + outstanding==0 */
static constexpr uint32_t kEldenGpuIdleVotesRailVlvl=0x140u;    /* SM8750 NOM_L1 (safe floor for MMCX/UFS/USB/PCIe) */
static constexpr uint32_t kEldenGpuIdleVotesDdrIndex=3u;        /* 6.07 GB/s >= 2x 2.78 GB/s 120Hz scanout, ACV perfmode=0 */
static constexpr uint32_t kEldenGpuSleepFloorDefault=2u;        /* Wave 47 Pack #34 default-OFF (+0 B): 0=base, 1=VFP30Hz(ddr=1), 2=PanelOff(ddr=0,SVS 0x80) */
static constexpr uint32_t kEldenGpuSleepFloorVfpDdrIndex=1u;    /* 2.137 GB/s (3.08x margin over 30Hz 0.695 GB/s, 0 underrun) */
static constexpr uint32_t kEldenGpuSleepFloorVfpMaxHz=30u;
static constexpr uint32_t kEldenGpuSleepFloorPanelOffDdrIndex=0u; /* 0 kB/s keepalive min (ONLY when L2b scanout stopped) */
static constexpr uint32_t kEldenGpuSleepFloorPanelOffRailVlvl=0x80u; /* SM8750 SVS (matches GMU OPP 650 MHz level 128) */
static constexpr uint32_t kEldenGpuGmuP1Default=1u;             /* Wave 47 Pack #34 default-OFF (+0 B): 1=GMU HFI idle perf/bw floor */
static constexpr uint32_t kEldenGpuGmuP1IdleOpp=1u;
static constexpr uint32_t kEldenGpuDcvsTuneDefault=1u;          /* Wave 48-S1 promoted default-ON (+0 B, elden-gpu-dcvs-tune=0 fuse): A830Dcvs anti-top-pin + 6+2 lease */
static constexpr uint32_t kEldenGpuDcvsDisplayTopDefault=0u;    /* UniXNU-sheng db44dde: gpu-dcvs-display-top=0 */
static constexpr uint32_t kEldenGpuDcvsActiveMinDefault=5u;     /* G11-SMOOTH-COLD: OPP 5 (443 MHz) prevents 144/165Hz micro-stutter on light UI ramps */
static constexpr uint32_t kEldenGpuDcvsColdFloorMsDefault=45000u; /* G11-SMOOTH-COLD: hold >= OPP 7 (607 MHz) + full DDR BW for first 45s cold boot */
static constexpr uint32_t kEldenGpuDcvsColdFloorOpp=7u;
static constexpr uint32_t kEldenGpuDcvsTopBusyPctDefault=85u;   /* UniXNU-sheng cef3848: kGpuTop 75% -> 85% */
static constexpr uint32_t kEldenGpuRenderLeaseSlots=64u;        /* SM8750 6x Oryon-M + 2x Oryon-L 64-slot lock-free seqlock */
static constexpr uint32_t kEldenGpuRenderLeaseMsDefault=250u;   /* 250 ms GPU render lease window */
struct EldenGpuRenderLeaseSlot {uint64_t tid,tg_id,expire_us;uint32_t seq;};
static EldenGpuRenderLeaseSlot dcvsRenderLeaseSlots[kEldenGpuRenderLeaseSlots];
static volatile uint32_t dcvsTuneEnabled=0,dcvsTuneBlocked=0;
static volatile uint32_t dcvsDisplayTop=0,dcvsActiveMin=kEldenGpuDcvsActiveMinDefault,dcvsTopBusyPct=kEldenGpuDcvsTopBusyPctDefault;
static volatile uint32_t dcvsLeaseMs=kEldenGpuRenderLeaseMsDefault,dcvsCurrentOpp=0,dcvsVotes=0,dcvsDownStreak=0;
static volatile uint32_t dcvsWindowSubmits=0,dcvsLeaseNotes=0;
static volatile uint64_t dcvsLastSubmitUs=0,dcvsColdFloorUntilUs=0;
static volatile uint32_t dcvsColdFloorMs=kEldenGpuDcvsColdFloorMsDefault;
static IOLock *idleVotesLock=nullptr;
static volatile uint32_t idleVotesEnabled=0,idleVotesDown=0,idleVotesBlocked=0;
static volatile uint32_t idleVotesDowns=0,idleVotesUps=0,idleVotesFailures=0;
static volatile uint32_t idleVotesSleepFloorMode=0,idleVotesPanelOffBootArg=0,idleVotesTier=0;
static volatile uint32_t idleVotesAppliedDdr=0,idleVotesAppliedRail=0;
static volatile uint32_t gmuP1Enabled=0,gmuP1Down=0,gmuP1Blocked=0,gmuP1Downs=0,gmuP1Ups=0;
static volatile uint64_t idleVotesScreenOffSinceUs=0,idleVotesLastSubmitUs=0;
static volatile uint32_t ifpcActive=0,oobGpuRefCount=0,oobGpuErrors=0;
static volatile uint64_t oobGpuAcquires=0,oobGpuReleases=0,oobGpuHwSets=0,oobGpuHwClears=0;
static constexpr uint32_t kEldenGpuGicIntid=332u;        /* SM8750 GIC_SPI 300 (level-high) */
static constexpr uint32_t kEldenGpuRbbmClearReg=0x61u;   /* A8XX_RBBM_INT_CLEAR_CMD */
static constexpr uint32_t kEldenGpuRbbmMaskReg=0x62u;    /* A8XX_RBBM_INT_0_MASK */
static constexpr uint32_t kEldenGpuRbbmStatusReg=0x6au;  /* A8XX_RBBM_INT_0_STATUS */
static constexpr uint32_t kEldenGpuFenceIrqBit=1u<<20;   /* CP_CACHE_FLUSH_TS */
static constexpr uint32_t kEldenGpuIrqStormLimit=16u;
static volatile uint32_t eldenGpuIrqActive=0,eldenGpuIrqStuckRun=0,eldenGpuIrqStormTrips=0;
static volatile uint64_t eldenGpuIrqCount=0,eldenGpuFenceIrqCount=0;
static volatile uint64_t eldenGpuIrqKeepaliveHits=0,eldenGpuIrqKeepaliveTimeouts=0;
static constexpr uint32_t kEldenGpuIfpcDefault=1u; /* Wave 47 promoted default-on; =0 0-B kill-switch */
static constexpr uint32_t kGmuPwrColKeepalive=0x1f7e4u; /* ISR-only: A8XX_GMUCX_PWR_COL_KEEPALIVE */
static constexpr uint32_t kGmuAhbFenceCtrl=0x23b10u;    /* ISR-only: A8XX_GMUAO_AHB_FENCE_CTRL (0 = ALLOW) */
static constexpr uint32_t kGmuAhbFencePolls=100u;       /* ISR-only: 100 x 1 us [PianoA830 A830Irq::keepAlive] */
static uint64_t targetHz,startDeadline;
static uint64_t clockUs(){uint64_t ns=0;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);return ns/1000;}
static bool ioAllowed(){unsigned state=__atomic_load_n(&runtimeState,__ATOMIC_ACQUIRE);
    return state==EldenGpuStarting?(!__atomic_load_n(&stopRequested,__ATOMIC_ACQUIRE)&&clockUs()<startDeadline):
        state==EldenGpuReady||state==EldenGpuClosing;}
''')
    s=once(s,'    bool open(uint64_t physical,size_t length,bool memory=false) {','    bool open(uint64_t physical,size_t length,bool memory=false) {\n        if(!ioAllowed())return false;')
    s=once(s,'return cpu && !(at&3)','return ioAllowed() && cpu && !(at&3)')
    s=once(s,'struct State {','''struct State {
    IOLock *oob_lock=nullptr;
    static void *operator new(size_t bytes) noexcept {return IOMallocZero(bytes);}
    static void operator delete(void *p,size_t bytes) noexcept {if(p)IOFree(p,bytes);}''')
    s=once(s,'} g;','};\nstatic State *context;\n#define g (*context)')
    s=once(s,'__atomic_store_n(&current_stage,name,__ATOMIC_RELEASE);boot_progress_display_status(name,value);',
              '__atomic_store_n(&current_stage,name,__ATOMIC_RELEASE);__atomic_fetch_add(&runtimeStage,1u,__ATOMIC_RELAXED);')
    s=s.replace('Pagani GPU:', 'Elden GPU:')
    begin=s.index('int vote(const rpmh_command *commands,unsigned count) {');end=s.index('\nuint32_t maximum',begin)
    s=s[:begin]+'''int vote(const rpmh_command *commands,unsigned count) {
    if(!count||count>16||!ioAllowed())return -22;
    Sm8750RpmhCmd request[16];for(unsigned i=0;i<count;++i)request[i]={commands[i].address,commands[i].value};
    const Sm8750RpmhIo io={nullptr,rsc_read,rsc_write,rsc_delay};Sm8750RpmhResult result{};
    const uint32_t wait_mask=(count>0 && count<32)?((1u<<count)-1u):0u;
    int rc=Sm8750RpmhWriteActive(&io,request,count,wait_mask,&result);
    if(rc) {
        IOLog("Elden GPU rpmh vote fail rc=%d count=%u wait_mask=0x%x step=%u status=0x%x reg=0x%x value=0x%x tcs=0x%x\\n",
            rc,count,wait_mask,result.step,result.status,result.reg,result.value,result.tcs);
        stage("GPU shared RPMh failed",(uint64_t(result.tcs)<<32)|uint32_t(rc));
    }
    return rc;
}'''+s[end:]
    prep_begin=s.index('int prepare_inputs() {');prep_end=s.index('\nint prepare_smmu()',prep_begin)
    s=s[:prep_begin]+'''int prepare_inputs() {
    int snap_rc=0,cmd_db_rc=0,soc_rc1=0,soc_rc2=0,qfprom_rc=0,build_rc=0;
    const char *fail_step=nullptr;
    if(!g.cmddb.open(0x81c60000,0x20000,true)) {fail_step="open_cmddb";}
    else if(!g.smem.open(0x81d00000,0x200000,true)) {fail_step="open_smem";}
    else if(!g.qfprom.open(0x221c8000,0x1000)) {fail_step="open_qfprom";}
    else if((snap_rc=snapshot(g.cmddb,g.db_snapshot))!=0) {fail_step="snapshot";}
    else if((cmd_db_rc=Sm8750GmuCommandDbInputs(static_cast<const uint8_t *>(g.db_snapshot.mapping()),g.db_snapshot.bytes(),&g.votes))!=0) {fail_step="cmd_db";}
    else if((soc_rc1=Sm8750SocInfoGpuCode(g.smem.cpu,g.smem.bytes,&g.soc_id,&g.soc_code))!=0) {fail_step="socinfo1";}
    else if((g.soc_id&0xffff)!=0x26a && (g.soc_id&0xffff)!=0x27f) {fail_step="soc_whitelist";}
    else {
        uint32_t second_id=0,second_code=0;
        barrier(nullptr);
        if((soc_rc2=Sm8750SocInfoGpuCode(g.smem.cpu,g.smem.bytes,&second_id,&second_code))!=0) {fail_step="socinfo2";}
        else if(second_id!=g.soc_id || second_code!=g.soc_code) {fail_step="socinfo_mismatch";}
        else if((qfprom_rc=g.qfprom.read(0x138,&g.speed_bin))!=0) {fail_step="qfprom_read";}
        else {
            g.speed_bin&=511;
            build_rc=int(elden_gpu_build_startup(&g.votes,g.speed_bin,targetHz,&g.startup,&g.initial,&g.bandwidth));
            if(build_rc) {
                fail_step="build_startup";
            } else {
                uint32_t ifpc_opt=kEldenGpuIfpcDefault;
                PE_parse_boot_argn("elden-gpu-ifpc",&ifpc_opt,sizeof(ifpc_opt));
                if(elden_gpu_configure_ifpc(&g.startup,ifpc_opt?1u:0u)!=AdrenoHfiStartupSuccess) fail_step="configure_ifpc";
            }
        }
    }
    if(fail_step) {
        IOLog("Elden GPU prepare_inputs fail step=%s snap_rc=%d cmd_db_rc=%d soc_rc=%d/%d soc_id=0x%x soc_code=0x%x qfprom_rc=%d speed_bin=0x%x target_hz=%llu build_rc=%d\\n",
            fail_step,snap_rc,cmd_db_rc,soc_rc1,soc_rc2,g.soc_id,g.soc_code,qfprom_rc,g.speed_bin,(unsigned long long)targetHz,build_rc);
        return -1;
    }
    IOLog("Elden GPU prepare_inputs ok soc_id=0x%x soc_code=0x%x speed_bin=0x%x target_hz=%llu initial=%u bw=%u gpu_cnt=%u gmu_cnt=%u ifpc=%u\\n",
        g.soc_id,g.soc_code,g.speed_bin,(unsigned long long)targetHz,g.initial,g.bandwidth,g.startup.gpu_count,g.startup.gmu_count,g.startup.enable_ifpc);
    return 0;
}'''+s[prep_end:]
    s=once(s,
        'int gpu_read(void *,uint32_t reg,uint32_t *value) {return g.core[Sm8750GmuGpu].read(size_t(reg)*4,value);}\n'
        'int gpu_write(void *,uint32_t reg,uint32_t value) {return g.core[Sm8750GmuGpu].write(size_t(reg)*4,value);}',
        'static int acquireOobGpu() {\n'
        '    if(!__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE))return 0;\n'
        '    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);\n'
        '    if(!st || !st->oob_lock)return -1;\n'
        '    IOLockLock(st->oob_lock);\n'
        '    if(!__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE)) {IOLockUnlock(st->oob_lock);return 0;}\n'
        '    if(st->gmu.poisoned) {__atomic_fetch_add(&oobGpuErrors,1u,__ATOMIC_RELAXED);IOLockUnlock(st->oob_lock);return -1;}\n'
        '    if(__atomic_load_n(&oobGpuRefCount,__ATOMIC_RELAXED)==0u && !st->gmu.gpu_oob_held) {\n'
        '        if(Sm8750GmuGpuOob(&st->gmu,1,&st->runtime)) {\n'
        '            __atomic_fetch_add(&oobGpuErrors,1u,__ATOMIC_RELAXED);\n'
        '            IOLockUnlock(st->oob_lock);return -1;\n'
        '        }\n'
        '        __atomic_fetch_add(&oobGpuHwSets,1ULL,__ATOMIC_RELAXED);\n'
        '    }\n'
        '    __atomic_add_fetch(&oobGpuRefCount,1u,__ATOMIC_ACQ_REL);\n'
        '    __atomic_fetch_add(&oobGpuAcquires,1ULL,__ATOMIC_RELAXED);\n'
        '    IOLockUnlock(st->oob_lock);return 1;\n'
        '}\n'
        'static void releaseOobGpu() {\n'
        '    if(!__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE))return;\n'
        '    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);\n'
        '    if(!st || !st->oob_lock)return;\n'
        '    IOLockLock(st->oob_lock);\n'
        '    if(!__atomic_load_n(&oobGpuRefCount,__ATOMIC_RELAXED)) {IOLockUnlock(st->oob_lock);return;}\n'
        '    const uint32_t next=__atomic_sub_fetch(&oobGpuRefCount,1u,__ATOMIC_ACQ_REL);\n'
        '    __atomic_fetch_add(&oobGpuReleases,1ULL,__ATOMIC_RELAXED);\n'
        '    if(next==0u && __atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE) && st->gmu.gpu_oob_held && !st->gmu.poisoned) {\n'
        '        if(Sm8750GmuGpuOob(&st->gmu,0,&st->runtime))__atomic_fetch_add(&oobGpuErrors,1u,__ATOMIC_RELAXED);\n'
        '        else __atomic_fetch_add(&oobGpuHwClears,1ULL,__ATOMIC_RELAXED);\n'
        '    }\n'
        '    IOLockUnlock(st->oob_lock);\n'
        '}\n'
        'int gpu_read(void *,uint32_t reg,uint32_t *value) {\n'
        '    const int oob=acquireOobGpu();\n'
        '    if(oob<0)return -1;\n'
        '    int rc=g.core[Sm8750GmuGpu].read(size_t(reg)*4,value);\n'
        '    if(oob>0)releaseOobGpu();return rc;\n'
        '}\n'
        'int gpu_write(void *,uint32_t reg,uint32_t value) {\n'
        '    const int oob=acquireOobGpu();\n'
        '    if(oob<0)return -1;\n'
        '    int rc=g.core[Sm8750GmuGpu].write(size_t(reg)*4,value);\n'
        '    if(oob>0)releaseOobGpu();return rc;\n'
        '}')
    s=once(s,'    int power_rc=Sm8750GpuPowerOn(&power,&g.power);\n    if(power_rc)return power_rc;',
              '    int power_rc=Sm8750GpuPowerOn(&power,&g.power);\n    IOLog("Elden GPU power rc=%d stage=%u win=%u off=0x%x val=0x%x\\n",power_rc,g.power.stage,g.power.window,g.power.offset,g.power.value);\n    if(power_rc)return power_rc;')
    s=once(s,'    uint32_t reset;\n    if(gmu_read(nullptr,REG_GMU_CM3_SYSRESET,&reset) || reset!=1)return -1;',
              '    uint32_t reset=~0u;\n    int reset_rc=gmu_read(nullptr,REG_GMU_CM3_SYSRESET,&reset);\n    if(reset_rc || reset!=1){IOLog("Elden GPU cm3_reset fail rc=%d val=0x%x\\n",reset_rc,reset);return -1;}')
    s=once(s,'    stage("GPU secure CX");if(Sm8750GpuSecureCxInit(&scm_io,&g.cx_result))return -1;',
              '    stage("GPU secure CX");\n    wait_adsp_scm_idle();\n    uint32_t cx_smc0=scm_invoke_calls,cx_tr20=scm_tr2_retries,cx_wq0=scm_wq_resumes;\n    int cx_rc=Sm8750GpuSecureCxInit(&scm_io,&g.cx_result);\n    IOLog("Elden GPU secure_cx rc=%d tr=%lld res=0x%llx calls=%u smc=%u tr2=%u wq=%u\\n",cx_rc,(long long)g.cx_result.transport,(unsigned long long)g.cx_result.result,g.cx_result.calls,scm_invoke_calls-cx_smc0,scm_tr2_retries-cx_tr20,scm_wq_resumes-cx_wq0);\n    if(cx_rc)return -1;')
    s=once(s,'const Sm8750ScmIo scm_io={nullptr,Sm8750ScmInvoke,now,delay,scm_publish};',
              'static uint32_t scm_invoke_calls=0,scm_tr2_retries=0,scm_wq_resumes=0;\nstatic void wait_adsp_scm_idle() {\n    int32_t st0=__atomic_load_n(&native_adsp_stats[0],__ATOMIC_ACQUIRE);\n    if(st0<=0 || st0>=10)return;\n    uint32_t waited_ms=0;\n    while(waited_ms<4000 && ioAllowed()) {\n        IOSleep(10);\n        waited_ms+=10;\n        int32_t st=__atomic_load_n(&native_adsp_stats[0],__ATOMIC_ACQUIRE);\n        if(st<0 || st>=10){IOLog("Elden GPU adsp_scm_wait st0=%d st1=%d waited_ms=%u\\n",st0,st,waited_ms);return;}\n    }\n    IOLog("Elden GPU adsp_scm_wait timeout st0=%d st1=%d waited_ms=%u\\n",st0,__atomic_load_n(&native_adsp_stats[0],__ATOMIC_ACQUIRE),waited_ms);\n}\nint elden_scm_invoke(void *cookie,uint64_t r[8]) {\n    uint64_t orig[8];\n    for(unsigned i=0;i<8;++i)orig[i]=r[i];\n    for(unsigned attempt=0;attempt<=32;++attempt) {\n        for(unsigned i=0;i<8;++i)r[i]=orig[i];\n        ++scm_invoke_calls;\n        int rc=Sm8750ScmInvoke(cookie,r);\n        if(rc)return rc;\n        if((int64_t)r[0]!=2)return 0;\n        if(attempt==32)return 0;\n        ++scm_tr2_retries;\n        uint32_t wq_ctx=(uint32_t)r[1];\n        uint32_t call_ctx=(uint32_t)r[2];\n        bool woken=false;\n        for(unsigned wq_poll=0;wq_poll<32 && !woken;++wq_poll) {\n            uint64_t gq[8]={0xc2002403ULL,0,0,0,0,0,0,0};\n            ++scm_invoke_calls;\n            if(!Sm8750ScmInvoke(cookie,gq) && gq[0]==0) {\n                if((uint32_t)gq[1]==wq_ctx){woken=true;break;}\n            } else {\n                IODelay(wq_poll<3?(2000u+wq_poll*1000u):5000u);\n            }\n        }\n        if(woken) {\n            ++scm_wq_resumes;\n            uint64_t wfn=0x42002402ULL,wa6=0;\n            for(unsigned cont=0;cont<64;++cont) {\n                uint64_t res[8]={wfn,1ULL,(uint64_t)call_ctx,0,0,0,wa6,0};\n                ++scm_invoke_calls;\n                int wrc=Sm8750ScmInvoke(cookie,res);\n                if(wrc)return wrc;\n                if(res[0]==1){wfn=1ULL;wa6=res[6];continue;}\n                for(unsigned i=0;i<8;++i)r[i]=res[i];\n                if((int64_t)r[0]!=2)return 0;\n                break;\n            }\n        }\n        IODelay(attempt<3?(2000u+attempt*1000u):5000u);\n    }\n    return 0;\n}\nconst Sm8750ScmIo scm_io={nullptr,elden_scm_invoke,now,delay,scm_publish};')
    s=once(s,'    if(vote(&cnoc,1) || vote(ddr,3))return -1;',
              '    int cnoc_rc=vote(&cnoc,1),ddr_rc=cnoc_rc?0:vote(ddr,3);\n    if(cnoc_rc || ddr_rc){IOLog("Elden GPU bus_vote fail cnoc=%d ddr=%d\\n",cnoc_rc,ddr_rc);return -1;}')
    s=once(s,'    stage("GPU SMMU");int smmu_rc=prepare_smmu();if(smmu_rc)return smmu_rc;',
              '    stage("GPU SMMU");int smmu_rc=prepare_smmu();\n    IOLog("Elden GPU smmu rc=%d phase=%u id1=0x%x off=0x%zx val=0x%x ctx=%u gmu_step=%u gpu_step=%u\\n",smmu_rc,g.smmu_plan.phase,g.smmu_id1,g.smmu_offset,g.smmu_value,g.smmu_context,g.gmu_report.step,g.gpu_report.step);\n    if(smmu_rc)return smmu_rc;')
    s=once(s,'    stage("GPU firmware memory");if(prepare_memory())return -1;',
              '    stage("GPU firmware memory");int mem_rc=prepare_memory();\n    if(mem_rc){IOLog("Elden GPU memory fail rc=%d\\n",mem_rc);return -1;}')
    s=once(s,'    if(Sm8750GmuColdStart(&g.gmu,&g.config,&g.startup,&limits,&g.gmu_result) ||\n        Sm8750GmuSetPerformance(&g.gmu,g.initial,g.bandwidth,&g.runtime))return -1;',
              '    int cold_rc=int(Sm8750GmuColdStart(&g.gmu,&g.config,&g.startup,&limits,&g.gmu_result));\n    int perf_rc=cold_rc?0:int(Sm8750GmuSetPerformance(&g.gmu,g.initial,g.bandwidth,&g.runtime));\n    IOLog("Elden GPU gmu cold=%d perf=%d load_p=%u fw=0x%x hfi=0x%x proto=%u ao=0x%x cm3=0x%x\\n",cold_rc,perf_rc,g.gmu_result.load.phase,g.gmu_result.load.firmware_init_result,g.gmu_result.load.hfi_status,unsigned(g.gmu_result.protocol_status),g.gmu_result.load.ao_fault_status,g.gmu_result.load.cm3_fault_status);\n    if(cold_rc || perf_rc)return -1;')
    s=once(s,'    if(Sm8750GmuGpuOob(&g.gmu,1,&g.runtime))return -1;\n    uint32_t gx;\n    if(gmu_read(nullptr,0x1f7e8,&gx) || (gx&3) || g.cxmisc.read(0x83*4,&gx) || (gx&0x18))return -1;',
              '    int oob_rc=int(Sm8750GmuGpuOob(&g.gmu,1,&g.runtime));\n    uint32_t gx=0,cxm=0;\n    int gx_rc=oob_rc?0:gmu_read(nullptr,0x1f7e8,&gx);\n    int cxm_rc=(oob_rc||gx_rc)?0:g.cxmisc.read(0x83*4,&cxm);\n    IOLog("Elden GPU oob=%d gx_rc=%d gx=0x%x cxm_rc=%d cxm=0x%x\\n",oob_rc,gx_rc,gx,cxm_rc,cxm);\n    if(oob_rc || gx_rc || (gx&3) || cxm_rc || (cxm&0x18))return -1;')
    s=once(s,'    const NativeAdrenoCpInitConfig cp={GpuSqeIova,GpuPwrupIova,1,GpuAqeIova};uint32_t fence,observed;\n    if(g.cp.run(&gpu_io,&g.ring,&cp,&fence) || g.ring.wait(fence,&clock_io,200000,&observed)!=NativeAdrenoRingFenceComplete)return -1;',
              '    const NativeAdrenoCpInitConfig cp={GpuSqeIova,GpuPwrupIova,1,GpuAqeIova};uint32_t fence=0,observed=0;\n    int cp_rc=g.cp.run(&gpu_io,&g.ring,&cp,&fence);\n    int cp_wait=cp_rc?-1:int(g.ring.wait(fence,&clock_io,200000,&observed));\n    IOLog("Elden GPU cp run=%d wait=%d fence=%u obs=%u\\n",cp_rc,cp_wait,fence,observed);\n    if(cp_rc || cp_wait!=NativeAdrenoRingFenceComplete)return -1;')
    s=once(s,'    stage("GPU ZAP secure exit");\n    if(g.hardware.finish(&g.ring,&g.cp,&clock_io,200000,authenticate,nullptr,\n        const_cast<uint8_t *>(g.gpu_memory[3].cpu),GpuPageBytes,&visibility))return -1;',
              '    stage("GPU ZAP secure exit");\n    wait_adsp_scm_idle();\n    uint32_t zap_smc0=scm_invoke_calls,zap_tr20=scm_tr2_retries,zap_wq0=scm_wq_resumes;\n    int zap_rc=g.hardware.finish(&g.ring,&g.cp,&clock_io,200000,authenticate,nullptr,\n        const_cast<uint8_t *>(g.gpu_memory[3].cpu),GpuPageBytes,&visibility);\n    IOLog("Elden GPU zap rc=%d phase=%u auth=%u tr=%lld res=0x%llx calls=%u smc=%u tr2=%u wq=%u\\n",zap_rc,g.zap_result.phase,g.zap_result.authenticated,(long long)g.zap_result.scm.transport,(unsigned long long)g.zap_result.scm.result,g.zap_result.scm.calls,scm_invoke_calls-zap_smc0,scm_tr2_retries-zap_tr20,scm_wq_resumes-zap_wq0);\n    if(zap_rc)return -1;')
    s=once(s,'    if(g.ring.submit(packet,4,&fence) || g.ring.wait(fence,&clock_io,200000,&observed)!=NativeAdrenoRingFenceComplete ||\n        scratch[0]!=packet[3] || health())return -1;',
              '    int sub_rc=g.ring.submit(packet,4,&fence);\n    int fw_rc=sub_rc?-1:int(g.ring.wait(fence,&clock_io,200000,&observed));\n    uint32_t sc0=scratch[0];int hlth_rc=health();\n    IOLog("Elden GPU fence sub=%d wait=%d obs=%u scratch=0x%x health=%d\\n",sub_rc,fw_rc,observed,sc0,hlth_rc);\n    if(sub_rc || fw_rc!=NativeAdrenoRingFenceComplete || sc0!=packet[3] || hlth_rc)return -1;')
    s=once(s,'    if(g.submit.attach(g.gpu_context.vm(),&g.ring) || g.timer.attach(&time,NativeAdrenoTimeCp,NativeAdrenoChipA830) ||\n        native_adreno_publish(g.gpu_context.vm(),&g.submit,&g.ring,&clock_io,&g.timer,&info,g.gpu_context.inputBits(),g.gpu_report.output_bits))return -1;\n    stage("GPU Metal service");return metal();',
              '    int pub_rc=(g.submit.attach(g.gpu_context.vm(),&g.ring) || g.timer.attach(&time,NativeAdrenoTimeCp,NativeAdrenoChipA830) ||\n        native_adreno_publish(g.gpu_context.vm(),&g.submit,&g.ring,&clock_io,&g.timer,&info,g.gpu_context.inputBits(),g.gpu_report.output_bits))?-1:0;\n    IOLog("Elden GPU publish rc=%d\\n",pub_rc);\n    if(pub_rc)return -1;\n'
              '    eldenGpuIrqAttach();\n'
              '    if(g.startup.enable_ifpc && g.oob_lock) {\n'
              '        IOLockLock(g.oob_lock);\n'
              '        int oob_rel=int(Sm8750GmuGpuOob(&g.gmu,0,&g.runtime));\n'
              '        if(!oob_rel) {\n'
              '            __atomic_store_n(&oobGpuRefCount,0u,__ATOMIC_RELEASE);\n'
              '            __atomic_fetch_add(&oobGpuHwClears,1ULL,__ATOMIC_RELAXED);\n'
              '            __atomic_store_n(&ifpcActive,1u,__ATOMIC_RELEASE);\n'
              '        } else {\n'
              '            __atomic_fetch_add(&oobGpuErrors,1u,__ATOMIC_RELAXED);\n'
              '        }\n'
              '        IOLockUnlock(g.oob_lock);\n'
              '        IOLog("ELDEN_GPU_IFPC enabled=%u oob_rel=%d active=%u oob_ref=%u hw_set=%llu hw_clr=%llu err=%u irq=%u\\n",'
              'g.startup.enable_ifpc,oob_rel,__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE),'
              '__atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE),'
              '(unsigned long long)__atomic_load_n(&oobGpuHwSets,__ATOMIC_RELAXED),'
              '(unsigned long long)__atomic_load_n(&oobGpuHwClears,__ATOMIC_RELAXED),'
              '__atomic_load_n(&oobGpuErrors,__ATOMIC_RELAXED),'
              '__atomic_load_n(&eldenGpuIrqActive,__ATOMIC_ACQUIRE));\n'
              '    }\n'
              '    stage("GPU Metal service");int metal_rc=metal();\n    IOLog("Elden GPU metal rc=%d\\n",metal_rc);\n    return metal_rc;')
    s=once(s,'    service->setProperty("MetalPluginName","NativeAdrenoMetal");',
              '    char metalMode[16]={0};\n'
              '    const bool useMetalV2=(PE_parse_boot_argn("elden-metal",metalMode,sizeof(metalMode)) &&\n'
              '        metalMode[0]==\'v\' && metalMode[1]==\'2\' && metalMode[2]==\'\\0\');\n'
              '    const char *metalPluginName=useMetalV2?"NativeAdrenoMetalV2":"NativeAdrenoMetal";\n'
              '    service->setProperty("MetalPluginName",metalPluginName);\n'
              '    IOLog("ELDEN_METAL_SELECT plugin=%s mode=%s\\n",metalPluginName,useMetalV2?"v2":"legacy");')
    s=once(s,'    service->setProperty("IOGLBundleName","AppleMetalOpenGLRenderer");',
              '    uint32_t glBundleMode=0u;\n'
              '    PE_parse_boot_argn("elden-gl-bundle",&glBundleMode,sizeof(glBundleMode));\n'
              '    if(glBundleMode==1u) {\n'
              '        service->setProperty("IOGLBundleName","AppleMetalOpenGLRenderer");\n'
              '        service->setProperty("IOGLESBundleName","AppleMetalGLRenderer");\n'
              '        IOLog("ELDEN_GL_BUNDLE mode=1 iogl=1 iogles=AppleMetalGLRenderer\\n");\n'
              '    } else if(glBundleMode==2u) {\n'
              '        IOLog("ELDEN_GL_BUNDLE mode=2 iogl=0 iogles=off\\n");\n'
              '    } else {\n'
              '        service->setProperty("IOGLBundleName","AppleMetalOpenGLRenderer");\n'
              '        IOLog("ELDEN_GL_BUNDLE mode=0 iogl=1 iogles=default_off\\n");\n'
              '    }')
    s=once(s,'    if(g.irq_ready && !g.faulted) {',
              '    const bool ifpcIdle=__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE)!=0u && __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)==0u && !g.submit.outstanding();\n'
              '    if(g.irq_ready && !g.faulted && !__atomic_load_n(&eldenGpuIrqActive,__ATOMIC_ACQUIRE) && !ifpcIdle) {')
    s=once(s,'    stage("GPU board inputs");if(prepare_inputs())return -1;',
              '    g.oob_lock=IOLockAlloc();if(!g.oob_lock)return -1;\n    stage("GPU board inputs");if(prepare_inputs())return -1;')
    s=once(s,'int start() {',
              'static void eldenGpuIrqStop(bool gxAccessible=true) {\n'
              '    if(!__atomic_exchange_n(&eldenGpuIrqActive,0u,__ATOMIC_ACQ_REL))return;\n'
              '    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);\n'
              '    if(gxAccessible && st)(void)st->core[Sm8750GmuGpu].write(size_t(kEldenGpuRbbmMaskReg)*4u,0u);\n'
              '    if(&armcpu_spi_mask)(void)armcpu_spi_mask(kEldenGpuGicIntid,true);\n'
              '}\n'
              'static bool eldenGpuIsrKeepAlive(State *st,bool on) {\n'
              '    if(st->core[Sm8750GmuCore].write(size_t(kGmuPwrColKeepalive)*4u-SM8750_GMU_CORE_GPU_DELTA,on?1u:0u))return false;\n'
              '    __asm__ volatile("dsb sy":::"memory");\n'
              '    if(!on)return true;\n'
              '    for(unsigned poll=0;;++poll) {\n'
              '        uint32_t fence=1u;\n'
              '        if(!st->core[Sm8750GmuCore].read(size_t(kGmuAhbFenceCtrl)*4u-SM8750_GMU_CORE_GPU_DELTA,&fence) && fence==0u) {\n'
              '            __atomic_fetch_add(&eldenGpuIrqKeepaliveHits,1ULL,__ATOMIC_RELAXED);\n'
              '            return true;\n'
              '        }\n'
              '        if(poll==kGmuAhbFencePolls)return false;\n'
              '        IODelay(1);\n'
              '    }\n'
              '}\n'
              'static void eldenGpuFenceIsr(void *) {\n'
              '    if(!__atomic_load_n(&eldenGpuIrqActive,__ATOMIC_ACQUIRE))return;\n'
              '    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);\n'
              '    if(!st)return;\n'
              '    __atomic_fetch_add(&eldenGpuIrqCount,1ULL,__ATOMIC_RELAXED);\n'
              '    const bool ifpc=__atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE)!=0u;\n'
              '    if(ifpc && !eldenGpuIsrKeepAlive(st,true)) {\n'
              '        __atomic_fetch_add(&eldenGpuIrqKeepaliveTimeouts,1ULL,__ATOMIC_RELAXED);\n'
              '        (void)eldenGpuIsrKeepAlive(st,false);\n'
              '        if(__atomic_add_fetch(&eldenGpuIrqStuckRun,1u,__ATOMIC_RELAXED)>=kEldenGpuIrqStormLimit) {\n'
              '            __atomic_fetch_add(&eldenGpuIrqStormTrips,1u,__ATOMIC_RELAXED);\n'
              '            eldenGpuIrqStop(false);\n'
              '        }\n'
              '        return;\n'
              '    }\n'
              '    uint32_t status=0,reread=0;\n'
              '    if(st->core[Sm8750GmuGpu].read(size_t(kEldenGpuRbbmStatusReg)*4u,&status))status=0;\n'
              '    if(status)(void)st->core[Sm8750GmuGpu].write(size_t(kEldenGpuRbbmClearReg)*4u,status);\n'
              '    if(st->core[Sm8750GmuGpu].read(size_t(kEldenGpuRbbmStatusReg)*4u,&reread))reread=status;\n'
              '    const bool stuck=(status==0u) || ((reread&status)==status);\n'
              '    if(stuck) {\n'
              '        if(__atomic_add_fetch(&eldenGpuIrqStuckRun,1u,__ATOMIC_RELAXED)>=kEldenGpuIrqStormLimit) {\n'
              '            __atomic_fetch_add(&eldenGpuIrqStormTrips,1u,__ATOMIC_RELAXED);\n'
              '            eldenGpuIrqStop(true);\n'
              '        }\n'
              '    } else {\n'
              '        __atomic_store_n(&eldenGpuIrqStuckRun,0u,__ATOMIC_RELAXED);\n'
              '    }\n'
              '    if((status&kEldenGpuFenceIrqBit) && st->gpu_memory[2].cpu) {\n'
              '        __atomic_fetch_add(&eldenGpuFenceIrqCount,1ULL,__ATOMIC_RELAXED);\n'
              '        __asm__ volatile("dsb sy":::"memory");\n'
              '        const uint32_t hwDone=reinterpret_cast<const volatile uint32_t *>(st->gpu_memory[2].cpu)[1];\n'
              '        if(&native_adreno_gpu_fence_irq)native_adreno_gpu_fence_irq(hwDone);\n'
              '    }\n'
              '    if(ifpc)(void)eldenGpuIsrKeepAlive(st,false);\n'
              '}\n'
              'static void eldenGpuIrqAttach() {\n'
              '    uint32_t wantIrq=1u;\n'
              '    PE_parse_boot_argn("elden-gpu-irq",&wantIrq,sizeof(wantIrq));\n'
              '    if(!wantIrq || !&armcpu_spi_attach || !&native_adreno_gpu_fence_irq) {\n'
              '        IOLog("ELDEN_GPU_IRQ polled want=%u ifpc=%u\\n",wantIrq,g.startup.enable_ifpc);\n'
              '        return;\n'
              '    }\n'
              '    const int oob=acquireOobGpu();\n'
              '    if(oob<0) {\n'
              '        IOLog("ELDEN_GPU_IRQ polled oob_err=1 ifpc=%u\\n",g.startup.enable_ifpc);\n'
              '        return;\n'
              '    }\n'
              '    (void)g.core[Sm8750GmuGpu].write(size_t(kEldenGpuRbbmMaskReg)*4u,0u);\n'
              '    (void)g.core[Sm8750GmuGpu].write(size_t(kEldenGpuRbbmClearReg)*4u,~0u);\n'
              '    uint32_t cfg=0;uint64_t router=0;\n'
              '    IOReturn irc=armcpu_spi_attach(kEldenGpuGicIntid,false,eldenGpuFenceIsr,nullptr,&cfg,&router);\n'
              '    if(irc==kIOReturnSuccess) {\n'
              '        __atomic_store_n(&eldenGpuIrqStuckRun,0u,__ATOMIC_RELAXED);\n'
              '        __atomic_store_n(&eldenGpuIrqActive,1u,__ATOMIC_RELEASE);\n'
              '        (void)g.core[Sm8750GmuGpu].write(size_t(kEldenGpuRbbmMaskReg)*4u,kEldenGpuFenceIrqBit);\n'
              '    }\n'
              '    if(oob>0)releaseOobGpu();\n'
              '    IOLog("ELDEN_GPU_IRQ attach intid=%u rc=0x%x cfg=0x%x router=0x%llx mask=0x%x ifpc=%u\\n",kEldenGpuGicIntid,unsigned(irc),cfg,(unsigned long long)router,kEldenGpuFenceIrqBit,g.startup.enable_ifpc);\n'
              '}\n'
              'int start() {')
    s=once(s,'g.gpucc.open(0x3d90000,0xa000)','g.gpucc.open(0x3d90000,0x9800)')
    # TB322FC Linux arm-smmu-qcom: PREFETCH_DEEP|CPRE|CMTLB for both
    # qcom,adreno and qcom,adreno-gmu. Do not inherit the phone's extra bits.
    s=once(s,'g.smmu.write(g.smmu_offset,0x32b) || g.smmu.read(g.smmu_offset,&g.smmu_value) || g.smmu_value!=0x32b',
              'g.smmu.write(g.smmu_offset,0x303) || g.smmu.read(g.smmu_offset,&g.smmu_value) || g.smmu_value!=0x303')
    s=once(s,'    for(unsigned i=0;i<2;++i)g.bank_offset[i]=g.smmu_plan.bank_offset[i];',
              '    for(unsigned i=0;i<2;++i)g.bank_offset[i]=g.smmu_plan.bank_offset[i];\n    IOLog("Elden GPU smmu plan banks=%u/%u slots=%u/%u/%u\\n",g.smmu_plan.banks[0],g.smmu_plan.banks[1],g.smmu_plan.slots[0],g.smmu_plan.slots[1],g.smmu_plan.slots[2]);')
    s=once(s,'    return g.gpu_context.bringUp(&g.smmu_io,0,2,g.smmu_plan.slots,sids,nullptr,&g.gpu_report,NativeAdrenoChipA830);',
              '    rc=g.gpu_context.bringUp(&g.smmu_io,g.smmu_plan.banks[0],2,g.smmu_plan.slots,sids,nullptr,&g.gpu_report,NativeAdrenoChipA830);\n    IOLog("Elden GPU smmu gpu_report rc=%d step=%u status=0x%x id2=0x%x out_bits=%u prog=%u/%u route=%u/%u\\n",rc,g.gpu_report.step,unsigned(g.gpu_report.status),g.gpu_report.id2,g.gpu_report.output_bits,g.gpu_report.program_phase,g.gpu_report.program_status,g.gpu_report.route_phase,g.gpu_report.route_status);\n    return rc;')
    # Reuse maximum-vote retention while shared firmware consumers have no
    # precise live ledger. Do not lower a shared rail on shutdown.
    s=s.replace('// shortcut: retain maximum valid shared corners; replace when inherited display/CPU votes have a common owner.',
       '// Initial retention policy: keep highest valid shared corners; do not lower inherited consumers. Dynamic power management is separate.')
    s+=r'''
extern "C" int elden_gpu_oob_acquire(void) {return acquireOobGpu();}
extern "C" void elden_gpu_oob_release(void) {releaseOobGpu();}
extern "C" uint32_t elden_gpu_ifpc_is_active(void) {return __atomic_load_n(&ifpcActive,__ATOMIC_ACQUIRE);}
extern "C" uint32_t elden_gpu_oob_refcount(void) {return __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE);}
static uint32_t eldenGpuComputeSleepFloorTier() {
    const uint32_t mode=__atomic_load_n(&idleVotesSleepFloorMode,__ATOMIC_ACQUIRE);
    if(mode>=2u && __atomic_load_n(&idleVotesPanelOffBootArg,__ATOMIC_ACQUIRE)==2u &&
       &elden_dpu_panel_scanout_stopped &&
       __atomic_load_n(&elden_dpu_panel_scanout_stopped,__ATOMIC_ACQUIRE)==1u) {
        return 3u;
    }
    if(mode>=1u && &elden_dpu_dark_vfp_active_hz) {
        const uint32_t hz=elden_dpu_dark_vfp_active_hz();
        if(hz>0u && hz<=kEldenGpuSleepFloorVfpMaxHz)return 2u;
    }
    return 1u;
}
static void eldenGpuSleepFloorParams(State *st,uint32_t tier,unsigned *outDdr,uint32_t *outCx,uint32_t *outMx) {
    const unsigned topDdr=st->startup.bandwidth_count-1u;
    unsigned wantDdr=(st->startup.bandwidth_count>kEldenGpuIdleVotesDdrIndex+1u)
        ?kEldenGpuIdleVotesDdrIndex:(topDdr>1u?topDdr-1u:topDdr);
    uint32_t wantRail=kEldenGpuIdleVotesRailVlvl;
    if(tier==2u) {
        wantDdr=(st->startup.bandwidth_count>kEldenGpuSleepFloorVfpDdrIndex+1u)
            ?kEldenGpuSleepFloorVfpDdrIndex:wantDdr;
    } else if(tier==3u) {
        wantDdr=kEldenGpuSleepFloorPanelOffDdrIndex;
        wantRail=kEldenGpuSleepFloorPanelOffRailVlvl;
    }
    const uint32_t cxMax=maximum(st->votes.cx),mxMax=maximum(st->votes.mx);
    *outDdr=wantDdr;
    *outCx=(cxMax>wantRail)?wantRail:cxMax;
    *outMx=(mxMax>wantRail)?wantRail:mxMax;
}
static void eldenGpuGmuP1ApplyLocked(State *st,bool lower,unsigned targetDdr) {
    if(!__atomic_load_n(&gmuP1Enabled,__ATOMIC_ACQUIRE))return;
    if(!st || !st->oob_lock)return;
    if(lower) {
        if(__atomic_load_n(&gmuP1Blocked,__ATOMIC_ACQUIRE))return;
        IOLockLock(st->oob_lock);
        if(!st->gmu.poisoned && __atomic_load_n(&oobGpuRefCount,__ATOMIC_ACQUIRE)==0u) {
            const unsigned opp=(st->startup.gpu_count>kEldenGpuGmuP1IdleOpp)?kEldenGpuGmuP1IdleOpp:st->initial;
            const unsigned minBw=(st->bandwidth>1u)?1u:st->bandwidth;
            const unsigned wantBw=(targetDdr<minBw)?minBw:targetDdr;
            const unsigned bw=(wantBw<st->bandwidth)?wantBw:st->bandwidth;
            int rc=int(Sm8750GmuSetPerformance(&st->gmu,opp,bw,&st->runtime));
            if(rc) {
                (void)Sm8750GmuSetPerformance(&st->gmu,st->initial,st->bandwidth,&st->runtime);
                __atomic_store_n(&gmuP1Down,0u,__ATOMIC_RELEASE);
                __atomic_store_n(&gmuP1Blocked,1u,__ATOMIC_RELEASE);
                IOLog("ELDEN_GPU_GMU_P1 err=%d blocked=1\n",rc);
            } else {
                __atomic_store_n(&gmuP1Down,1u,__ATOMIC_RELEASE);
                const uint32_t downs=__atomic_add_fetch(&gmuP1Downs,1u,__ATOMIC_RELAXED);
                if(downs<=4u)IOLog("ELDEN_GPU_GMU_P1 down=%u opp=%u bw=%u/%u\n",downs,opp,bw,st->bandwidth);
            }
        }
        IOLockUnlock(st->oob_lock);
        return;
    }
    if(!__atomic_load_n(&gmuP1Down,__ATOMIC_ACQUIRE))return;
    IOLockLock(st->oob_lock);
    int rc=0;
    if(!st->gmu.poisoned)rc=int(Sm8750GmuSetPerformance(&st->gmu,st->initial,st->bandwidth,&st->runtime));
    __atomic_store_n(&gmuP1Down,0u,__ATOMIC_RELEASE);
    if(rc) {
        __atomic_store_n(&gmuP1Blocked,1u,__ATOMIC_RELEASE);
        IOLog("ELDEN_GPU_GMU_P1 restore_err=%d blocked=1\n",rc);
    } else {
        const uint32_t ups=__atomic_add_fetch(&gmuP1Ups,1u,__ATOMIC_RELAXED);
        if(ups<=4u)IOLog("ELDEN_GPU_GMU_P1 up=%u\n",ups);
    }
    IOLockUnlock(st->oob_lock);
}
static int eldenGpuIdleVotesRestoreTopLocked(State *st) {
    if(!st || !ioAllowed() || st->startup.ddr_count!=3u || st->startup.bandwidth_count<2u)return -22;
    const unsigned topDdr=st->startup.bandwidth_count-1u;
    const uint32_t cxMax=maximum(st->votes.cx),mxMax=maximum(st->votes.mx);
    rpmh_command railCmds[2];
    int rc=Sm8750GpuRailCommands(&st->votes,cxMax,mxMax,railCmds);
    /* Raise order: MX first (railCmds[0]), CX second (railCmds[1]), then DDR top. */
    int rcMx=rc?rc:vote(&railCmds[0],1u);
    int rcCx=rc?rc:vote(&railCmds[1],1u);
    rpmh_command ddr[3];
    for(unsigned i=0;i<3u;++i)ddr[i]={st->startup.ddr_addresses[i],st->startup.ddr_data[topDdr][i]};
    int rcDdr=vote(ddr,3u);
    eldenGpuGmuP1ApplyLocked(st,false,topDdr);
    __atomic_store_n(&idleVotesTier,0u,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesAppliedDdr,topDdr,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesAppliedRail,cxMax,__ATOMIC_RELEASE);
    return rc?rc:(rcMx?rcMx:(rcCx?rcCx:rcDdr));
}
static int eldenGpuIdleVotesApplyTierLocked(State *st,uint32_t targetTier) {
    if(!st || !ioAllowed() || st->startup.ddr_count!=3u || st->startup.bandwidth_count<2u)return -22;
    const unsigned topDdr=st->startup.bandwidth_count-1u;
    const uint32_t prevTier=__atomic_load_n(&idleVotesTier,__ATOMIC_ACQUIRE);
    if(targetTier==prevTier && __atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE))return 0;
    unsigned idleDdr=0;
    uint32_t cxIdle=0,mxIdle=0;
    eldenGpuSleepFloorParams(st,targetTier,&idleDdr,&cxIdle,&mxIdle);
    rpmh_command ddr[3];
    for(unsigned i=0;i<3u;++i)ddr[i]={st->startup.ddr_addresses[i],st->startup.ddr_data[idleDdr][i]};
    rpmh_command railCmds[2];
    int rc=Sm8750GpuRailCommands(&st->votes,cxIdle,mxIdle,railCmds);
    const bool lowering=(prevTier==0u || targetTier>prevTier);
    if(!rc) {
        if(lowering) {
            /* Lower order: DDR first, then CX (railCmds[1]), then MX (railCmds[0]). */
            rc=vote(ddr,3u);
            if(!rc)rc=vote(&railCmds[1],1u);
            if(!rc)rc=vote(&railCmds[0],1u);
        } else {
            /* Raise order (shallower sleep tier): MX first, then CX, then DDR. */
            rc=vote(&railCmds[0],1u);
            if(!rc)rc=vote(&railCmds[1],1u);
            if(!rc)rc=vote(ddr,3u);
        }
    }
    if(rc) {
        (void)eldenGpuIdleVotesRestoreTopLocked(st);
        __atomic_store_n(&idleVotesDown,0u,__ATOMIC_RELEASE);
        __atomic_store_n(&idleVotesBlocked,1u,__ATOMIC_RELEASE);
        __atomic_fetch_add(&idleVotesFailures,1u,__ATOMIC_RELAXED);
        IOLog("ELDEN_GPU_IDLE_VOTES down_err=%d tier=%u blocked=1\n",rc,targetTier);
        return rc;
    }
    __atomic_store_n(&idleVotesTier,targetTier,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesAppliedDdr,idleDdr,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesAppliedRail,cxIdle,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesDown,1u,__ATOMIC_RELEASE);
    eldenGpuGmuP1ApplyLocked(st,true,idleDdr);
    const uint32_t downs=__atomic_add_fetch(&idleVotesDowns,1u,__ATOMIC_RELAXED);
    if(downs<=6u)IOLog("ELDEN_GPU_IDLE_VOTES down=%u tier=%u cx=0x%x mx=0x%x ddr_idx=%u/%u\n",downs,targetTier,cxIdle,mxIdle,idleDdr,topDdr);
    return 0;
}
static void eldenGpuIdleVotesInit() {
    uint32_t want=kEldenGpuIdleVotesDefault;
    PE_parse_boot_argn("elden-gpu-idle-votes",&want,sizeof(want));
    if(want!=1u)return;
    uint32_t sleepFloor=kEldenGpuSleepFloorDefault;
    PE_parse_boot_argn("elden-gpu-sleep-floor",&sleepFloor,sizeof(sleepFloor));
    if(sleepFloor>2u)sleepFloor=0u;
    uint32_t panelOffArg=0u;
    PE_parse_boot_argn("elden-dpu-panel-off",&panelOffArg,sizeof(panelOffArg));
    uint32_t gmuP1=kEldenGpuGmuP1Default;
    PE_parse_boot_argn("elden-gpu-gmu-p1",&gmuP1,sizeof(gmuP1));
    if(gmuP1>1u)gmuP1=0u;
    if(!idleVotesLock)idleVotesLock=IOLockAlloc();
    if(!idleVotesLock)return;
    __atomic_store_n(&idleVotesSleepFloorMode,sleepFloor,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesPanelOffBootArg,panelOffArg,__ATOMIC_RELEASE);
    __atomic_store_n(&gmuP1Enabled,gmuP1,__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesLastSubmitUs,clockUs(),__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesEnabled,1u,__ATOMIC_RELEASE);
    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
    const unsigned topDdr=(st && st->startup.bandwidth_count>=2u)?(st->startup.bandwidth_count-1u):0u;
    const unsigned idleDdr=(st && st->startup.bandwidth_count>kEldenGpuIdleVotesDdrIndex+1u)?kEldenGpuIdleVotesDdrIndex:(topDdr>1u?topDdr-1u:topDdr);
    IOLog("ELDEN_GPU_IDLE_VOTES enabled=1 rail=0x%x ddr_idx=%u/%u delay_ms=1000 sleep_floor=%u panel_off=%u gmu_p1=%u\n",
        kEldenGpuIdleVotesRailVlvl,idleDdr,topDdr,sleepFloor,panelOffArg,gmuP1);
}
extern "C" void elden_gpu_idle_votes_wake(void) {
    if(!__atomic_load_n(&idleVotesEnabled,__ATOMIC_ACQUIRE))return;
    __atomic_store_n(&idleVotesLastSubmitUs,clockUs(),__ATOMIC_RELEASE);
    __atomic_store_n(&idleVotesScreenOffSinceUs,0ULL,__ATOMIC_RELEASE);
    if(!__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE) || !idleVotesLock)return;
    IOLockLock(idleVotesLock);
    if(__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE)) {
        const uint32_t fromTier=__atomic_load_n(&idleVotesTier,__ATOMIC_ACQUIRE);
        State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
        int rc=eldenGpuIdleVotesRestoreTopLocked(st);
        __atomic_store_n(&idleVotesDown,0u,__ATOMIC_RELEASE);
        if(rc) {
            __atomic_store_n(&idleVotesBlocked,1u,__ATOMIC_RELEASE);
            __atomic_fetch_add(&idleVotesFailures,1u,__ATOMIC_RELAXED);
            IOLog("ELDEN_GPU_IDLE_VOTES restore_err=%d blocked=1\n",rc);
        } else {
            const uint32_t ups=__atomic_add_fetch(&idleVotesUps,1u,__ATOMIC_RELAXED);
            if(ups<=6u)IOLog("ELDEN_GPU_IDLE_VOTES up=%u from_tier=%u\n",ups,fromTier);
        }
    }
    IOLockUnlock(idleVotesLock);
}
extern "C" void elden_gpu_idle_votes_tick(uint32_t outstanding) {
    if(!__atomic_load_n(&idleVotesEnabled,__ATOMIC_ACQUIRE))return;
    const uint32_t screenOff=(&elden_screen_off_state!=nullptr)
        ?(__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u):0u;
    if(!screenOff || outstanding!=0u) {
        __atomic_store_n(&idleVotesScreenOffSinceUs,0ULL,__ATOMIC_RELEASE);
        if(__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE))elden_gpu_idle_votes_wake();
        return;
    }
    if(__atomic_load_n(&idleVotesBlocked,__ATOMIC_ACQUIRE) || !idleVotesLock)return;
    if(__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE)) {
        if(__atomic_load_n(&idleVotesSleepFloorMode,__ATOMIC_ACQUIRE)==0u)return;
        const uint32_t wantTier=eldenGpuComputeSleepFloorTier();
        if(wantTier==__atomic_load_n(&idleVotesTier,__ATOMIC_ACQUIRE))return;
        IOLockLock(idleVotesLock);
        const uint32_t screenOffNow=(&elden_screen_off_state!=nullptr)
            ?(__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u):0u;
        if(screenOffNow && !__atomic_load_n(&idleVotesBlocked,__ATOMIC_ACQUIRE) && __atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE)) {
            State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
            (void)eldenGpuIdleVotesApplyTierLocked(st,eldenGpuComputeSleepFloorTier());
        }
        IOLockUnlock(idleVotesLock);
        return;
    }
    const uint64_t nowUs=clockUs();
    uint64_t offSince=__atomic_load_n(&idleVotesScreenOffSinceUs,__ATOMIC_ACQUIRE);
    if(!offSince){__atomic_store_n(&idleVotesScreenOffSinceUs,nowUs,__ATOMIC_RELEASE);return;}
    const uint64_t lastSub=__atomic_load_n(&idleVotesLastSubmitUs,__ATOMIC_ACQUIRE);
    if(nowUs<=offSince || (nowUs-offSince)<=kEldenGpuIdleVotesDelayUs)return;
    if(nowUs<=lastSub || (nowUs-lastSub)<=kEldenGpuIdleVotesDelayUs)return;
    IOLockLock(idleVotesLock);
    const uint32_t screenOffNow=(&elden_screen_off_state!=nullptr)
        ?(__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u):0u;
    if(screenOffNow && !__atomic_load_n(&idleVotesBlocked,__ATOMIC_ACQUIRE) && !__atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE)) {
        State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
        (void)eldenGpuIdleVotesApplyTierLocked(st,eldenGpuComputeSleepFloorTier());
    }
    IOLockUnlock(idleVotesLock);
}
extern "C" uint32_t elden_gpu_idle_votes_is_down(void) {return __atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE);}
static void eldenGpuDcvsTuneInit() {
    uint32_t tune=kEldenGpuDcvsTuneDefault;
    PE_parse_boot_argn("elden-gpu-dcvs-tune",&tune,sizeof(tune));
    if(!tune) {
        __atomic_store_n(&dcvsTuneEnabled,0u,__ATOMIC_RELEASE);
        return;
    }
    uint32_t dispTop=kEldenGpuDcvsDisplayTopDefault;
    PE_parse_boot_argn("gpu-dcvs-display-top",&dispTop,sizeof(dispTop));
    dispTop=dispTop?1u:0u;
    uint32_t actMin=kEldenGpuDcvsActiveMinDefault;
    PE_parse_boot_argn("gpu-dcvs-active-min",&actMin,sizeof(actMin));
    if(actMin<1u)actMin=1u;
    uint32_t topPct=kEldenGpuDcvsTopBusyPctDefault;
    PE_parse_boot_argn("gpu-dcvs-top-pct",&topPct,sizeof(topPct));
    if(topPct<50u || topPct>99u)topPct=kEldenGpuDcvsTopBusyPctDefault;
    uint32_t leaseMs=kEldenGpuRenderLeaseMsDefault;
    PE_parse_boot_argn("elden-gpu-render-lease-ms",&leaseMs,sizeof(leaseMs));
    if(leaseMs<50u || leaseMs>1000u)leaseMs=kEldenGpuRenderLeaseMsDefault;
    uint32_t coldMs=kEldenGpuDcvsColdFloorMsDefault;
    PE_parse_boot_argn("elden-gpu-cold-floor-ms",&coldMs,sizeof(coldMs));
    if(coldMs>180000u)coldMs=180000u;
    __atomic_store_n(&dcvsColdFloorMs,coldMs,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsColdFloorUntilUs,0ULL,__ATOMIC_RELEASE);
    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
    const uint32_t topOpp=(st && st->startup.gpu_count>1u)?(st->startup.gpu_count-1u):1u;
    if(actMin>topOpp)actMin=topOpp;
    __atomic_store_n(&dcvsDisplayTop,dispTop,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsActiveMin,actMin,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsTopBusyPct,topPct,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsLeaseMs,leaseMs,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsCurrentOpp,st?st->initial:1u,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsTuneBlocked,0u,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsTuneEnabled,1u,__ATOMIC_RELEASE);
    IOLog("ELDEN_GPU_DCVS_TUNE enabled=1 display_top=%u active_min=%u top_pct=%u lease_ms=%u init_opp=%u top_opp=%u\n",
        dispTop,actMin,topPct,leaseMs,st?st->initial:0u,topOpp);
}
extern "C" uint32_t elden_gpu_dcvs_tune_enabled(void) {return __atomic_load_n(&dcvsTuneEnabled,__ATOMIC_ACQUIRE);}
extern "C" void elden_gpu_note_render_lease(uint64_t tid,uint64_t tg_id) {
    if(!__atomic_load_n(&dcvsTuneEnabled,__ATOMIC_RELAXED) || !tid)return;
    const uint64_t nowUs=clockUs();
    const uint64_t leaseUs=uint64_t(__atomic_load_n(&dcvsLeaseMs,__ATOMIC_RELAXED))*1000ULL;
    const uint32_t idx=uint32_t((tid^(tid>>6))&(kEldenGpuRenderLeaseSlots-1u));
    EldenGpuRenderLeaseSlot *slot=&dcvsRenderLeaseSlots[idx];
    const uint32_t seq=__atomic_load_n(&slot->seq,__ATOMIC_RELAXED);
    __atomic_store_n(&slot->seq,seq+1u,__ATOMIC_RELEASE);
    slot->tid=tid;slot->tg_id=tg_id;slot->expire_us=nowUs+leaseUs;
    __atomic_store_n(&slot->seq,seq+2u,__ATOMIC_RELEASE);
    __atomic_store_n(&dcvsLastSubmitUs,nowUs,__ATOMIC_RELEASE);
    __atomic_fetch_add(&dcvsWindowSubmits,1u,__ATOMIC_RELAXED);
    __atomic_fetch_add(&dcvsLeaseNotes,1u,__ATOMIC_RELAXED);
}
extern "C" uint32_t elden_gpu_render_lease_active(uint64_t tid) {
    if(!__atomic_load_n(&dcvsTuneEnabled,__ATOMIC_ACQUIRE) || !tid)return 0u;
    const uint64_t nowUs=clockUs();
    const uint32_t idx=uint32_t((tid^(tid>>6))&(kEldenGpuRenderLeaseSlots-1u));
    const EldenGpuRenderLeaseSlot *slot=&dcvsRenderLeaseSlots[idx];
    for(unsigned attempt=0;attempt<2u;++attempt) {
        const uint32_t s0=__atomic_load_n(&slot->seq,__ATOMIC_ACQUIRE);
        if(s0&1u)continue;
        const uint64_t slotTid=slot->tid;
        const uint64_t expireUs=slot->expire_us;
        const uint32_t s1=__atomic_load_n(&slot->seq,__ATOMIC_ACQUIRE);
        if(s0==s1)return (slotTid==tid && nowUs<=expireUs)?1u:0u;
    }
    return 0u;
}
extern "C" void elden_gpu_dcvs_tune_tick(uint32_t outstanding) {
    if(!__atomic_load_n(&dcvsTuneEnabled,__ATOMIC_ACQUIRE) || __atomic_load_n(&dcvsTuneBlocked,__ATOMIC_ACQUIRE))return;
    if(!idleVotesLock || __atomic_load_n(&idleVotesDown,__ATOMIC_ACQUIRE))return;
    const uint32_t screenOff=(&elden_screen_off_state!=nullptr)?(__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u):0u;
    if(screenOff)return;
    State *st=__atomic_load_n(&context,__ATOMIC_ACQUIRE);
    if(!st || !st->oob_lock || st->gmu.poisoned || st->startup.gpu_count<2u || st->startup.bandwidth_count<2u)return;
    const uint32_t submits=__atomic_exchange_n(&dcvsWindowSubmits,0u,__ATOMIC_ACQ_REL);
    const uint64_t nowUs=clockUs();
    const uint64_t lastSub=__atomic_load_n(&dcvsLastSubmitUs,__ATOMIC_ACQUIRE);
    const uint64_t quietUs=(nowUs>lastSub)?(nowUs-lastSub):0ULL;
    const uint32_t topOpp=st->startup.gpu_count-1u;
    const uint32_t actMin=__atomic_load_n(&dcvsActiveMin,__ATOMIC_ACQUIRE);
    const uint32_t dispTop=__atomic_load_n(&dcvsDisplayTop,__ATOMIC_ACQUIRE);
    const uint32_t topPct=__atomic_load_n(&dcvsTopBusyPct,__ATOMIC_ACQUIRE);
    const uint32_t cur=__atomic_load_n(&dcvsCurrentOpp,__ATOMIC_ACQUIRE);
    uint64_t coldUntil=__atomic_load_n(&dcvsColdFloorUntilUs,__ATOMIC_ACQUIRE);
    if(!coldUntil) {
        const uint32_t cms=__atomic_load_n(&dcvsColdFloorMs,__ATOMIC_ACQUIRE);
        coldUntil=cms?(nowUs+uint64_t(cms)*1000ULL):1ULL;
        __atomic_store_n(&dcvsColdFloorUntilUs,coldUntil,__ATOMIC_RELEASE);
    }
    const bool inColdFloor=(coldUntil>1ULL && nowUs<coldUntil);
    const uint32_t effMin=(inColdFloor && kEldenGpuDcvsColdFloorOpp>actMin)?kEldenGpuDcvsColdFloorOpp:actMin;
    /* Pure integer busy proxy in 500ms window: 60 submits/500ms == 120 Hz saturated. */
    const uint32_t busyPct=(submits>=60u)?100u:((submits*100u)/60u);
    uint32_t want=cur?cur:st->initial;
    uint32_t reason=0u;
    if((busyPct>topPct) || (dispTop && submits>0u)) {
        want=topOpp;reason=1u;
        __atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);
    } else if(outstanding || submits>0u || (inColdFloor && quietUs<1500000ULL)) {
        if(want<effMin) {want=effMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
        else if(want>effMin && busyPct<=(topPct>15u?(topPct-15u):50u)) {
            const uint32_t streak=__atomic_add_fetch(&dcvsDownStreak,1u,__ATOMIC_ACQ_REL);
            if(streak>=4u) {want=want-1u;reason=3u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
        } else {__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}
    } else if(quietUs>=800000ULL) {
        want=inColdFloor?effMin:1u;reason=4u;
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
            const unsigned wantBw=(want>=effMin || want>=st->initial)?st->bandwidth:(st->bandwidth>1u?1u:st->bandwidth);
            const Sm8750GmuStatus gs=Sm8750GmuSetPerformance(&st->gmu,want,wantBw,&st->runtime);
            if(gs==Sm8750GmuSuccess) {
                __atomic_store_n(&dcvsCurrentOpp,want,__ATOMIC_RELEASE);
                native_gpu_dcvs[1]=want;
                const uint32_t nv=__atomic_add_fetch(&dcvsVotes,1u,__ATOMIC_RELAXED);
                if(nv<=12u)IOLog("ELDEN_GPU_DCVS_TUNE vote=%u opp=%u->%u bw=%u reason=%u submits=%u\n",nv,cur,want,wantBw,reason,submits);
            } else {
                __atomic_store_n(&dcvsTuneBlocked,1u,__ATOMIC_RELEASE);
                IOLog("ELDEN_GPU_DCVS_TUNE hfi_err=%u blocked=1\n",unsigned(gs));
            }
        }
        IOLockUnlock(st->oob_lock);
    }
    IOLockUnlock(idleVotesLock);
}
extern "C" int elden_gpu_start(uint64_t hz) {
    if(!hz||hz>1100000000ULL||!elden_recovery_armed()||!elden_recovery_rpc_ready())return kIOReturnNotReady;
    uint32_t idle=EldenGpuIdle;
    if(!__atomic_compare_exchange_n(&runtimeState,&idle,EldenGpuStarting,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))return kIOReturnBusy;
    __atomic_store_n(&targetHz,hz,__ATOMIC_RELEASE);startDeadline=clockUs()+15000000ULL;
    __atomic_store_n(&context,new State,__ATOMIC_RELEASE);
    int rc=context?start():kIOReturnNoMemory;
    if(!rc&&__atomic_load_n(&stopRequested,__ATOMIC_ACQUIRE))rc=kIOReturnAborted;
    if(rc)native_adreno_close_gate();
    __atomic_store_n(&runtimeResult,uint32_t(rc),__ATOMIC_RELAXED);
    __atomic_store_n(&runtimeState,rc?EldenGpuHeld:EldenGpuReady,__ATOMIC_RELEASE);
    if(!rc) {eldenGpuIdleVotesInit();eldenGpuDcvsTuneInit();}
    IOLog("Elden GPU startup rc=%x requested=%llu retained=1\n",unsigned(rc),hz);
    return rc;
}
extern "C" int elden_gpu_quiesce_for_reboot(uint32_t budget) {
    if(!budget||budget>2000000)return kIOReturnBadArgument;
    if(__atomic_load_n(&runtimeState,__ATOMIC_ACQUIRE)==EldenGpuReady)elden_gpu_idle_votes_wake();
    __atomic_store_n(&stopRequested,1u,__ATOMIC_RELEASE);
    unsigned state=__atomic_load_n(&runtimeState,__ATOMIC_ACQUIRE);
    if(state==EldenGpuIdle){unsigned old=EldenGpuIdle;__atomic_compare_exchange_n(&runtimeState,&old,EldenGpuDrained,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);state=__atomic_load_n(&runtimeState,__ATOMIC_ACQUIRE);}
    if(state==EldenGpuDrained)return 0;
    if(state!=EldenGpuReady)return kIOReturnBusy;
    unsigned ready=EldenGpuReady;
    if(!__atomic_compare_exchange_n(&runtimeState,&ready,EldenGpuClosing,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))return kIOReturnBusy;
    const int oob=acquireOobGpu();
    eldenGpuIrqStop(oob>=0);
    int rc=native_adreno_quiesce_for_reboot(budget);
    if(oob>0)releaseOobGpu();
    if(!rc)elden_gpu_framebuffer_block_for_reboot();
    __atomic_store_n(&runtimeResult,uint32_t(rc),__ATOMIC_RELAXED);
    __atomic_store_n(&runtimeState,rc?EldenGpuHeld:EldenGpuDrained,__ATOMIC_RELEASE);
    return rc;
}
extern "C" void elden_gpu_runtime_status(EldenGpuRuntimeStatus *out) {
    if(!out)return;
    out->state=__atomic_load_n(&runtimeState,__ATOMIC_ACQUIRE);
    out->stage=__atomic_load_n(&runtimeStage,__ATOMIC_RELAXED);
    out->status=__atomic_load_n(&runtimeResult,__ATOMIC_RELAXED);
    out->retained=__atomic_load_n(&context,__ATOMIC_ACQUIRE)!=nullptr;out->requested_hz=__atomic_load_n(&targetHz,__ATOMIC_ACQUIRE);
}
'''
    return s.encode()

def publisher(raw):
    # Function names/init ABI stay intact; add a caller gate and bounded drain.
    spec=json.loads((HERE/'upstream/publisher-source.json').read_text())
    if sha(raw.replace(b'\r\n',b'\n'))!=spec['sha256']:raise ValueError('Publisher source changed; review the new upstream first')
    s=raw.decode().replace('\r\n','\n')
    s=once(s,'extern "C" int boot_log_export_put(uint32_t generation,uint32_t total,uint32_t offset,const void *data,uint32_t size) __attribute__((weak_import));',
        '''// Elden has no persistent GPU export provider. A static null provider
// preserves the original guarded refusal path without an unreachable BL to0.
using EldenGpuBootLogProvider=int (*)(uint32_t,uint32_t,uint32_t,const void *,uint32_t);
static constexpr EldenGpuBootLogProvider boot_log_export_put=nullptr;''')
    s=once(s,'struct Published {','#include "CallGate.h"\n'
        'extern "C" int elden_gpu_oob_acquire(void) __attribute__((weak_import));\n'
        'extern "C" void elden_gpu_oob_release(void) __attribute__((weak_import));\n'
        'extern "C" uint32_t elden_gpu_ifpc_is_active(void) __attribute__((weak_import));\n'
        'extern "C" void elden_gpu_idle_votes_wake(void) __attribute__((weak_import));\n'
        'extern "C" void elden_gpu_idle_votes_tick(uint32_t outstanding) __attribute__((weak_import));\n'
        'extern "C" void elden_gpu_note_render_lease(uint64_t tid,uint64_t tg_id) __attribute__((weak_import));\n'
        'extern "C" void elden_gpu_dcvs_tune_tick(uint32_t outstanding) __attribute__((weak_import));\n'
        'struct EldenGpuOobScope {\n'
        '    int state;\n'
        '    explicit EldenGpuOobScope(bool need) : state((need && &elden_gpu_oob_acquire)?elden_gpu_oob_acquire():0) {}\n'
        '    ~EldenGpuOobScope() {if(state>0 && &elden_gpu_oob_release)elden_gpu_oob_release();}\n'
        '    bool ok() const {return state>=0;}\n'
        '};\n'
        'static EldenGpuCallGate eldenGate;\n'
        'static volatile uint32_t gEldenPresentWaiting=0;\n'
        'static NativeAdrenoVm *gEldenLastSubmitVm=nullptr;\n'
        'static volatile uint32_t gEldenLockLastSlowTag=0;\n'
        'static volatile uint64_t gEldenLockLastSlowUs=0;\n'
        'static uint32_t gEldenLockActiveTag=0;\n'
        'static uint64_t gEldenLockActiveStartUs=0;\n'
        'struct Published {')
    s=once(s,'} g;\n}',
        '} g;\n}\n'
        'static bool eldenRingFencePending(uint32_t fence)\n{\n'
        '    if(!fence || !g.ring || g.ring->poisoned())return false;\n'
        '    uint32_t done=0;\n'
        '    if(g.ring->fenceValue(&done)!=kIOReturnSuccess)return false;\n'
        '    return (int32_t)(fence-done)>0;\n'
        '}\n'
        'static void eldenWaitFenceOutsideLock(uint32_t fence,uint64_t timeoutUs)\n{\n'
        '    if(!fence || !g.clock.now_us || !eldenRingFencePending(fence))return;\n'
        '    const uint64_t began=g.clock.now_us(g.clock.cookie);\n'
        '    for(;;) {\n'
        '        if(!eldenRingFencePending(fence))break;\n'
        '        if(g.clock.now_us(g.clock.cookie)-began>=timeoutUs)break;\n'
        '        if(!g.clock.idle || g.clock.idle(g.clock.cookie))break;\n'
        '    }\n'
        '}\n'
        'static void eldenYieldToPresentOutsideLock(uint64_t maxWaitUs)\n{\n'
        '    if(!g.clock.now_us || !g.clock.idle || !__atomic_load_n(&gEldenPresentWaiting,__ATOMIC_ACQUIRE))return;\n'
        '    const uint64_t began=g.clock.now_us(g.clock.cookie);\n'
        '    while(__atomic_load_n(&gEldenPresentWaiting,__ATOMIC_ACQUIRE)) {\n'
        '        if(g.clock.now_us(g.clock.cookie)-began>=maxWaitUs)break;\n'
        '        if(g.clock.idle(g.clock.cookie))break;\n'
        '    }\n'
        '}\n'
        'static inline void eldenNoteLockBegin(uint32_t tag)\n{\n'
        '    gEldenLockActiveTag=tag;\n'
        '    gEldenLockActiveStartUs=g.clock.now_us?g.clock.now_us(g.clock.cookie):0;\n'
        '}\n'
        'static inline void eldenNoteLockEnd()\n{\n'
        '    if(gEldenLockActiveStartUs && g.clock.now_us) {\n'
        '        const uint64_t held=g.clock.now_us(g.clock.cookie)-gEldenLockActiveStartUs;\n'
        '        if(held>=500ULL) {__atomic_store_n(&gEldenLockLastSlowTag,gEldenLockActiveTag,__ATOMIC_RELAXED);__atomic_store_n(&gEldenLockLastSlowUs,held,__ATOMIC_RELAXED);}\n'
        '    }\n'
        '    gEldenLockActiveTag=0;gEldenLockActiveStartUs=0;\n'
        '}')
    s=once(s,'        IOSleep(500);\n        IOLockLock(g.lock);\n        bool hung=false;\n        if(g.submit && !g.submit->hangCheck(&hung) && hung) {','''        IOSleep(500);
        if(eldenGpuClosed(&eldenGate)){thread_terminate(current_thread());return;}
        IOLockLock(g.lock);
        if(eldenGpuClosed(&eldenGate)){IOLockUnlock(g.lock);thread_terminate(current_thread());return;}
        bool hung=false;
        if(g.submit && g.submit->outstanding() && g.ring && !eldenRingFencePending(g.ring->lastSubmitted())) {
            (void)g.submit->retireCompleted(g.lock);
        }
        const bool ifpcIdle=(&elden_gpu_ifpc_is_active && elden_gpu_ifpc_is_active()!=0u) && (!g.submit || !g.submit->outstanding());
        if(!ifpcIdle && g.submit) {
            EldenGpuOobScope oobScope(true);
            if(!oobScope.ok() || g.submit->hangCheck(&hung))hung=false;
        }
        if(&elden_gpu_idle_votes_tick)elden_gpu_idle_votes_tick((g.submit && g.submit->outstanding())?1u:0u);
        if(&elden_gpu_dcvs_tune_tick)elden_gpu_dcvs_tune_tick((g.submit && g.submit->outstanding())?1u:0u);
        if(hung) {
            static uint32_t elden_hang_logs=0;
            if(!g.restart && elden_hang_logs<4){
                elden_hang_logs++;
                IOLog("ELDEN_GPU_HANG n=%u fence=%u out=%u pois=%u/%u\\n",
                      elden_hang_logs,g.ring?(unsigned)g.ring->lastSubmitted():0u,
                      g.submit?(unsigned)g.submit->outstanding():0u,
                      (g.submit&&g.submit->poisoned())?1u:0u,(g.ring&&g.ring->poisoned())?1u:0u);
            }''')
    s=once(s,'        IOSleep(1);\n        if(!gMailboxOwner',
        '        IOSleep(1);\n        if(eldenGpuClosed(&eldenGate)){thread_terminate(current_thread());return;}\n        if(!gMailboxOwner')
    # Gate complete calls, including sections where existing code drops g.lock.
    for signature,refusal in [('bool AGXDeviceUserClient::mount(', 'false'),
        ('static IOReturn runCore(AGXDeviceUserClient *connection,', 'kIOReturnNotReady'),
        ('IOReturn AGXDeviceUserClient::clientMemoryForType(', 'kIOReturnNotReady'),
        ('IOReturn AGXDeviceUserClient::externalMethod(', 'kIOReturnNotReady')]:
        if s.count(signature)!=1:raise ValueError('Publisher entry changed: '+signature)
        at=s.index('{',s.index(signature))+1
        prefix=''
        if 'clientMemoryForType' in signature:
            s=once(s,'    if(memory)*memory=nullptr;','')
            prefix='\n    if(memory)*memory=nullptr;'
        s=s[:at]+prefix+'\n    EldenGpuCallLease lease(&eldenGate);if(!lease)return '+refusal+';'+s[at:]
    s=once(s,'    IOLockUnlock(g.lock);\n    if(core)delete core;\n    return ok;\n}',
        '    IOLockUnlock(g.lock);\n    if(core)delete core;\n    if(!ok){IOLog("ELDEN_GPU_UC mount proc=%s ok=0 kernel=%d step=%u rc=0x%x pois=%u/%u\\n",name_,kernel?1:0,(unsigned)native_adreno_mount_fail[0],(unsigned)native_adreno_mount_fail[1],(g.submit&&g.submit->poisoned())?1u:0u,(g.ring&&g.ring->poisoned())?1u:0u);}else{IOLog("ELDEN_GPU_UC mount proc=%s ok=1 kernel=%d\\n",name_,kernel?1:0);}\n    return ok;\n}')
    s=once(s,'        native_adreno_metal_diag.reports=native_adreno_metal_diag.reports+1;\n    }',
        '        native_adreno_metal_diag.reports=native_adreno_metal_diag.reports+1;\n'
        '        IOLog("ELDEN_GPU_PROBE[%s] %s\\n",connection->name_,line);\n'
        '        static uint32_t elden_meta_logs=0;\n'
        '        if(elden_meta_logs<40){elden_meta_logs++;IOLog("ELDEN_GPU_META n=%u proc=%s handle=0x%llx bytes=%u text=%s\\n",elden_meta_logs,connection->name_,(unsigned long long)meta->handle,(unsigned)meta->bytes,line);}\n'
        '    }')
    s=once(s,'    if(status)__atomic_store_n(&native_adreno_last_error,(uint64_t(method)<<32)|uint32_t(status),__ATOMIC_RELAXED);\n    return status;\n}',
        '    if(status)__atomic_store_n(&native_adreno_last_error,(uint64_t(method)<<32)|uint32_t(status),__ATOMIC_RELAXED);\n'
        '    static uint32_t elden_uc_submit_logs=0;\n'
        '    if((method==NativeAdrenoMethodSubmit || method==NativeAdrenoMethodSubmitManifest) && (status || elden_uc_submit_logs<16)){\n'
        '        elden_uc_submit_logs++;\n'
        '        IOLog("ELDEN_GPU_UC submit proc=%s m=%u rc=0x%x fence=%u n=%u\\n",connection->name_,(unsigned)method,(unsigned)status,g.ring?(unsigned)g.ring->lastSubmitted():0u,elden_uc_submit_logs);\n'
        '    }\n'
        '    return status;\n}')
    s=once(s,'static bool fencePending(uint64_t fence)\n{\n'
        '    uint32_t submitted=0,retired=0;\n'
        '    if(!fence || fence>UINT32_MAX || !native_adreno_fences(&submitted,&retired) || g.ring->poisoned())return false;\n'
        '    return fence<=submitted && retired<fence;\n'
        '}',
        'static bool fencePending(uint64_t fence)\n{\n'
        '    if(!fence || fence>UINT32_MAX || !g.published || !g.ring || g.ring->poisoned())return false;\n'
        '    if(g.submit && !g.submit->preemption()) {\n'
        '        const uint32_t f=uint32_t(fence);\n'
        '        return (int32_t)(f-g.ring->lastSubmitted())<=0 && eldenRingFencePending(f);\n'
        '    }\n'
        '    uint32_t submitted=0,retired=0;\n'
        '    if(!native_adreno_fences(&submitted,&retired))return false;\n'
        '    return fence<=submitted && retired<fence;\n'
        '}')
    s=once(s,'        NativeAdrenoSystemPages freed{};\n'
        '        const bool freeing=method==NativeAdrenoMethodBoFree;\n'
        '        lockTimed(lockWait);',
        '        NativeAdrenoSystemPages freed{};\n'
        '        const bool freeing=method==NativeAdrenoMethodBoFree;\n'
        '        const bool submitting=(method==NativeAdrenoMethodSubmit && input && input_size==sizeof(NativeAdrenoAbiSubmit)) ||\n'
        '            (method==NativeAdrenoMethodSubmitManifest && input && input_size==sizeof(NativeAdrenoAbiSubmitManifest));\n'
        '        if(submitting) {\n'
        '            const auto *sub=static_cast<const NativeAdrenoAbiSubmit *>(input);\n'
        '            uint64_t wf=0,wt=0;\n'
        '            memcpy(&wf,&sub->wait_fence,sizeof(wf));memcpy(&wt,&sub->wait_timeout_ns,sizeof(wt));\n'
        '            if(wf && wf<=UINT32_MAX && wt) {\n'
        '                const uint64_t wus=wt/1000ULL;\n'
        '                eldenWaitFenceOutsideLock(uint32_t(wf),wus>2000000ULL?2000000ULL:wus);\n'
        '            }\n'
        '            eldenYieldToPresentOutsideLock(4000ULL);\n'
        '        }\n'
        '        lockTimed(lockWait);\n'
        '        if(submitting && connection->live_ && g.submit && g.submit->tableMode()==1 && g.clock.now_us) {\n'
        '            NativeAdrenoVm *const targetVm=connection->kernel_?g.vm:(connection->space_?connection->space_->vm():nullptr);\n'
        '            const uint64_t drainBegan=g.clock.now_us(g.clock.cookie);\n'
        '            while(connection->live_ && !eldenGpuClosed(&eldenGate) && targetVm && targetVm!=gEldenLastSubmitVm && !g.ring->poisoned()) {\n'
        '                (void)g.submit->retireCompleted(g.lock);\n'
        '                if(!g.submit->outstanding())break;\n'
        '                const uint64_t elapsed=g.clock.now_us(g.clock.cookie)-drainBegan;\n'
        '                if(elapsed>=2000000ULL)break;\n'
        '                const uint32_t drainFence=g.ring->lastSubmitted();\n'
        '                unlockTimed(lockWait);\n'
        '                eldenWaitFenceOutsideLock(drainFence,2000000ULL-elapsed);\n'
        '                eldenYieldToPresentOutsideLock(4000ULL);\n'
        '                lockTimed(lockWait);\n'
        '            }\n'
        '        }\n'
        '        eldenNoteLockBegin(method);')
    s=once(s,'        status=connection->live_?connection->core_->dispatch(method,input,input_size,output,output_size,&g.clock):kIOReturnNotReady;',
        '        {\n'
        '            if(submitting && &elden_gpu_idle_votes_wake)elden_gpu_idle_votes_wake();\n'
        '            if(submitting && &elden_gpu_note_render_lease)elden_gpu_note_render_lease((uint64_t)(uintptr_t)current_thread(),(uint64_t)(uintptr_t)current_task());\n'
        '            EldenGpuOobScope oobScope(submitting);\n'
        '            status=!oobScope.ok()?kIOReturnIOError:(connection->live_?connection->core_->dispatch(method,input,input_size,output,output_size,&g.clock):kIOReturnNotReady);\n'
        '        }\n'
        '        if(submitting && !status && connection->live_)gEldenLastSubmitVm=connection->kernel_?g.vm:(connection->space_?connection->space_->vm():nullptr);\n'
        '        eldenNoteLockEnd();')
    s=once(s,'        native_adreno_metal_diag.inflight=method+1;\n'
        '        lockTimed(lockWait);\n'
        '        const IOReturn status=live_?core_->importBo(&request,current_task(),&reply):kIOReturnNotReady;\n'
        '        unlockTimed(lockWait);',
        '        native_adreno_metal_diag.inflight=method+1;\n'
        '        task_t callerTask=current_task();\n'
        '        lockTimed(lockWait);\n'
        '        const bool wasLive=live_;\n'
        '        const uint64_t limit=wasLive?core_->boLimit():0;\n'
        '        const unsigned outBits=g.output_bits;\n'
        '        unlockTimed(lockWait);\n'
        '        NativeAdrenoImportedPages prepared{};\n'
        '        IOReturn prepStatus=kIOReturnSuccess;\n'
        '        const bool canPrep=wasLive && callerTask && request.address && !((request.address|request.bytes)&4095) &&\n'
        '            request.bytes && request.bytes<=limit && outBits;\n'
        '        if(canPrep) {\n'
        '            prepStatus=NativeAdrenoMemory::prepareImport(callerTask,request.address,(size_t)request.bytes,\n'
        '                outBits,(size_t)request.bytes,&prepared);\n'
        '        }\n'
        '        eldenYieldToPresentOutsideLock(4000ULL);\n'
        '        lockTimed(lockWait);\n'
        '        eldenNoteLockBegin(NativeAdrenoMethodBoImport);\n'
        '        IOReturn status=kIOReturnNotReady;\n'
        '        if(live_) {\n'
        '            if(canPrep)status=prepStatus?core_->recordImportFailure(&request,prepStatus,&prepared):\n'
        '                core_->importBoPrepared(&request,callerTask,&prepared,&reply);\n'
        '            else status=core_->importBo(&request,callerTask,&reply);\n'
        '        }\n'
        '        eldenNoteLockEnd();\n'
        '        unlockTimed(lockWait);\n'
        '        NativeAdrenoMemory::discardImport(&prepared);')
    s=once(s,'    if(live_) {\n'
        '        const uint64_t peak=core_->windowPeak();',
        '    if(live_ && g.submit && g.ring && g.clock.now_us) {\n'
        '        const uint64_t drainBegan=g.clock.now_us(g.clock.cookie);\n'
        '        while(live_ && !eldenGpuClosed(&eldenGate) && !g.ring->poisoned()) {\n'
        '            (void)g.submit->retireCompleted(g.lock);\n'
        '            if(!g.submit->outstanding())break;\n'
        '            const uint64_t elapsed=g.clock.now_us(g.clock.cookie)-drainBegan;\n'
        '            if(elapsed>=2000000ULL)break;\n'
        '            const uint32_t drainFence=g.ring->lastSubmitted();\n'
        '            IOLockUnlock(g.lock);\n'
        '            eldenWaitFenceOutsideLock(drainFence,2000000ULL-elapsed);\n'
        '            eldenYieldToPresentOutsideLock(4000ULL);\n'
        '            IOLockLock(g.lock);\n'
        '        }\n'
        '    }\n'
        '    if(live_) {\n'
        '        eldenNoteLockBegin(0xF1u);\n'
        '        const uint64_t peak=core_->windowPeak();')
    s=once(s,'    IOLockUnlock(g.lock);\n    if(mailbox)mailbox->release();',
        '    eldenNoteLockEnd();\n    IOLockUnlock(g.lock);\n    if(mailbox)mailbox->release();')
    s=once(s,'        if(!status && space_)status=g.submit->forgetVm(space_->vm(),&g.clock,2000000);',
        '        if(!status && space_) {status=g.submit->forgetVm(space_->vm(),&g.clock,2000000);gEldenLastSubmitVm=nullptr;}')
    s=once(s,'                const IOReturn status=g.submit->recover(g.restart,g.restart_cookie,&g.clock,&result);',
        '                const IOReturn status=g.submit->recover(g.restart,g.restart_cookie,&g.clock,&result);\n'
        '                gEldenLastSubmitVm=nullptr;')
    s+='\n'+(HERE/'PublisherQuiesce.inc').read_text()
    s+='\n'+(HERE/'NativeAdrenoRotatePresent.inc').read_text()
    return s.encode()

def memory(raw):
    spec=json.loads((HERE/'upstream/memory-source.json').read_text())
    if sha(raw.replace(b'\r\n',b'\n'))!=spec['sha256']:raise ValueError('Memory source changed; review required')
    s=raw.decode().replace('\r\n','\n')
    return memory_append_rotate_helpers(s).encode()

def memory_append_rotate_helpers(s):
    start=s.index('#if defined(NATIVE_ADRENO_HOST_TEST) && !defined(__APPLE__)\nextern "C" unsigned int native_pmap_user_mappings')
    end=s.index('#endif',start)+len('#endif')
    if 'weak_import' not in s[start:end]:raise ValueError('Mapping diagnostic declaration changed')
    s=s[:start]+'''// Optional observation only: no pmap mapping reporter exists in this
// kernel. Keep the original null guard and all allocation/free protections.
using EldenGpuMappingObserver=unsigned int (*)(ppnum_t,void **,uint64_t *,char *);
static constexpr EldenGpuMappingObserver native_pmap_user_mappings=nullptr;'''+s[end:]
    s+='''
IOReturn NativeAdrenoMemory::importDescriptor(IOMemoryDescriptor *desc,size_t bytes,unsigned bits)
{
    if(descriptor_ || imported_ || spans_ || quarantined_ || borrowed_)return kIOReturnBusy;
    if(!desc || !bytes || (bytes&4095) || !outputWidth(bits) || desc->getLength()<bytes)return kIOReturnBadArgument;
    NativeAdrenoCpuState cpu{};
    IOReturn status=NativeAdrenoQueryCpu4K(&cpu);if(status!=kIOReturnSuccess)return status;
    const uint64_t limit=UINT64_C(1)<<bits;
    desc->retain();
    imported_=desc;
    read_only_=true;
    status=imported_->prepare(kIODirectionOut);
    if(status!=kIOReturnSuccess) {imported_->release();imported_=nullptr;read_only_=false;return status;}
    prepared_=true;bytes_=bytes;
    span_capacity_=bytes/4096;
    spans_=IONewData(NativeAdrenoPhysicalSpan,span_capacity_);
    if(!spans_) {status=kIOReturnNoMemory;goto failed;}
    for(size_t offset=0;offset<bytes;) {
        IOByteCount length=0;
        addr64_t physical=imported_->getPhysicalSegment(offset,&length,kIOMemoryMapperNone);
        if(!physical || (physical&4095) || length<4096 || physical>=limit || 4096>limit-physical) {
            status=kIOReturnUnsupported;goto failed;
        }
        size_t step=size_t(length)&~size_t(4095);
        if(step>bytes-offset)step=bytes-offset;
        if(step>limit-physical)step=size_t(limit-physical)&~size_t(4095);
        if(step<4096) {status=kIOReturnUnsupported;goto failed;}
        if(span_count_ && physical==spans_[span_count_-1].physical+spans_[span_count_-1].bytes)
            spans_[span_count_-1].bytes+=step;
        else spans_[span_count_++]={offset,physical,step};
        offset+=step;
    }
    owner_uncached_=NativeAdrenoPagesUncached(spans_,span_count_);
    return kIOReturnSuccess;
failed:
    (void)release();return status;
}
IOReturn NativeAdrenoMemory::importPhysical(uint64_t physical,size_t bytes,unsigned bits)
{
    if(descriptor_ || imported_ || spans_ || quarantined_ || borrowed_)return kIOReturnBusy;
    if(!physical || (physical&4095) || !bytes || (bytes&4095) || !outputWidth(bits))return kIOReturnBadArgument;
    const uint64_t limit=UINT64_C(1)<<bits;
    if(physical>=limit || bytes>limit-physical)return kIOReturnUnsupported;
    spans_=IONewData(NativeAdrenoPhysicalSpan,1);
    if(!spans_)return kIOReturnNoMemory;
    span_capacity_=1;span_count_=1;spans_[0]={0,physical,bytes};
    mapping_=nullptr;bytes_=bytes;prepared_=true;borrowed_=true;owner_uncached_=true;synchronized_=true;
    return kIOReturnSuccess;
}
'''
    return s

def memory_header(raw):
    s=raw.decode().replace('\r\n','\n')
    s=once(s,'    IOReturn borrow(void *mapping,uint64_t physical,size_t bytes);',
           '    IOReturn borrow(void *mapping,uint64_t physical,size_t bytes);\n    IOReturn importDescriptor(IOMemoryDescriptor *desc,size_t bytes,unsigned output_bits);\n    IOReturn importPhysical(uint64_t physical,size_t bytes,unsigned output_bits);')
    return s.encode()
