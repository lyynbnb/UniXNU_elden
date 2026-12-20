// SPDX-License-Identifier: BSD-2-Clause-Patent
// Elden lifecycle for catalog ShengHidInput: qualified keyboard/consumer source
// and an independently enabled board digitizer. Physical SPI has its own owner.
#include "OriginalHidDeviceABI.h"
#include "EldenPhysButtonsV2.h"
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOWorkLoop.h>
#include <libkern/c++/OSSymbol.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSBoolean.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include <mach/kmod.h>
extern "C" {
extern kmod_info_t g_kernel_kmod_info;
extern volatile int native_owner_data_status,elden_init_exec_accepted;
int elden_recovery_armed(void);
int elden_usb_preview_line(const char *,unsigned);
kern_return_t OSKextLoadKextWithIdentifier(const char *);
void native_hid_static_init(void) __asm__("__GLOBAL__sub_I_NativeHidInput.cpp");
IOService *native_hid_input_allocate(void);
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
#include "PointReport.h"
IOService *native_hid_touch_allocate(void);
#endif
void elden_preview_after_input(void) __attribute__((weak_import));
extern volatile uint32_t elden_screen_off_state __attribute__((weak_import));
// Idle contact producer until the separate NT36536 driver is qualified.
volatile uint32_t native_touch_seq,native_touch_count,native_touch_hid_reports;
// Optional bus0/EE0 SPMI transaction gate shared with ADC, WCN and RTC.
typedef void (*EldenButtonsSpmiDelay)(void *,unsigned);
int elden_spmi_transaction_acquire(unsigned owner,void *context,EldenButtonsSpmiDelay delay) __attribute__((weak_import));
int elden_spmi_transaction_release(unsigned owner,bool uncertain) __attribute__((weak_import));
// [0] stage (0=off,1=mapped,2=running,<0=err), [1] pon_apid, [2] volup_apid, [3] polls, [4] reports, [5] stable_mask, [6] spmi_errors, [7] last_rc
volatile int32_t elden_buttons_stats[8];
volatile int native_touch_xs[12],native_touch_ys[12],native_touch_ids[12];
}
static IOService *active;
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
static IOService *activeTouch,*startingTouch;
static unsigned touchReady;
static OSObject *touchObject;
static unsigned touchSinkGeneration;
static unsigned digitizerPublished;
static unsigned buttonBuiltInPublished;
static unsigned hidStopRequested,guardRunning,tapPending,tapAttempted,swipeAttempted;
static unsigned rpcTouchBudgetUsed;
static const unsigned kEldenUiRpcMaxActions=48u;
struct EldenUiRpcParams { unsigned x1,y1,x2,y2,used; bool isSwipe; };
static EldenUiRpcParams rpcTouchParams;
#endif
static IOLock *sinkLock;
static void (*touchSink)(void *);
static void *touchContext;
static void (*buttonSink)(void *,uint32_t);
static void *buttonContext;
static OSObject *buttonObject;
static unsigned buttonStopRequested,buttonPollActive;
static unsigned powerPending;
static uint32_t wakeLastGen;
static uint64_t wakeLastNs;
static constexpr uint64_t kWakeCooldownNs=1500000000ULL;
static unsigned attempted,ready,pending,events[8],lastDriver;
static void say(const char *text){elden_usb_preview_line(text,(unsigned)strlen(text));}
// Registration for later qualified board producers. The current virtual-only
// mode supplies no physical reports; setters and producers use worker context.
extern "C" void native_touch_set_sink(void (*fn)(void *),void *context){
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    OSObject *owned=fn?static_cast<OSObject *>(context):nullptr;if(owned)owned->retain();
    if(!sinkLock){if(owned)owned->release();return;}
    IOLockLock(sinkLock);OSObject *old=touchObject;touchObject=owned;touchSink=fn;touchContext=context;IOLockUnlock(sinkLock);
    unsigned generation=__atomic_add_fetch(&touchSinkGeneration,1u,__ATOMIC_RELAXED);
    char line[140];snprintf(line,sizeof(line),"\nELDEN_TOUCH_HID sink generation=%u registered=%u object=%u\n",generation,fn!=nullptr,owned!=nullptr);say(line);
    if(old)old->release();
#else
    if(!sinkLock)return;IOLockLock(sinkLock);touchSink=fn;touchContext=context;IOLockUnlock(sinkLock);
#endif
}
extern "C" void native_buttons_set_sink(void (*fn)(void *,uint32_t),void *context){
    OSObject *owned=fn?static_cast<OSObject *>(context):nullptr;if(owned)owned->retain();
    if(!sinkLock){if(owned)owned->release();return;}
    IOLockLock(sinkLock);OSObject *old=buttonObject;buttonObject=owned;buttonSink=fn;buttonContext=context;IOLockUnlock(sinkLock);
    if(old)old->release();
}
// Pure-scalar, read-only physical buttons poller for Lenovo Y700 Elden (TB322FC / SM8750).
// Hardware wiring (elden-recovered-reference.dts + sm8750-lenovo-elden.dts + pmk8550.dtsi):
//   - Power:       PMK8550 SID 0, pon_hlos@1300 (PPID 0x013), INT_RT_STS (0x10) bit 7 (active-high)
//   - Volume Down: PMK8550 SID 0, pon_hlos@1300 (PPID 0x013), INT_RT_STS (0x10) bit 6 (active-high)
//   - Volume Up:   PM8550  SID 1, pinctrl@8800 gpio6 -> 0x8d00 (PPID 0x18D), INT_RT_STS (0x10) bit 0 (active-low)
// Maps ONLY SPMI v7.2 core/cnfg/obsrvr; chnls (0x0c500000) is never mapped. Zero PMIC writes.
namespace {
constexpr uint64_t kBtnSpmiCorePhys=0x0c400000ULL,kBtnSpmiCoreBytes=0x3000ULL;
constexpr uint64_t kBtnSpmiCnfgPhys=0x0c42d000ULL,kBtnSpmiCnfgBytes=0x4000ULL;
constexpr uint64_t kBtnSpmiObsPhys=0x0c440000ULL,kBtnSpmiObsBytes=0x8000ULL;
constexpr uint32_t kBtnSpmiVersion=0x70020000u,kBtnSpmiApids=896u,kBtnSpmiEe=0u;
constexpr uint32_t kBtnApidMapOff=0x2000u,kBtnObsStride=0x20u;
constexpr uint32_t kBtnPonPpid=0x013u,kBtnVolUpPpid=0x18du;
constexpr uint8_t kBtnRegRtSts=0x10u;
constexpr uint8_t kBtnPonPwrBit=1u<<7,kBtnPonResinBit=1u<<6,kBtnGpioValBit=1u<<0;
// Report 2 bits matching NativeHidInput.cpp pure 0x0C/0x01 Consumer Control descriptor.
constexpr uint32_t kBtnReportPower=1u<<1,kBtnReportVolUp=1u<<2,kBtnReportVolDown=1u<<3;
constexpr unsigned kBtnSpmiOwnerButtons=4u,kBtnSpmiOwnerRtcFallback=3u;
constexpr unsigned kBtnPollMs=20u,kBtnDebounceTicks=2u,kBtnPowerPressDebounceTicks=3u,kBtnBurstMaxTransitions=20u,kBtnMaxConsecErrors=16u,kBtnMaxLogs=32u;
constexpr uint64_t kBtnBurstWindowNs=1000000000ULL;
struct EldenPhysicalButtons {
    IOMemoryMap *coreMap,*cnfgMap,*obsMap;
    volatile uint32_t *core,*cnfg,*obs;
    IOWorkLoop *loop;
    IOTimerEventSource *timer;
    int ponApid,volUpApid;
    uint32_t stableMask,candidateMask;
    unsigned candidateTicks,consecErrors,logsEmitted;
    uint64_t burstWindowNs;
    unsigned burstCount;
    bool seeded;
};
static EldenPhysicalButtons gPhysButtons;
static EldenPhysBtnCoordState gPhysBtnCoord;
static void btnDelayUs(void *,unsigned us){IODelay(us);}
static uint32_t btnRead32(volatile uint32_t *base,uint32_t byteOff){
    uint32_t v=base[byteOff/4u];
    __asm__ volatile("dsb sy":::"memory");
    return v;
}
static void btnWrite32(volatile uint32_t *base,uint32_t byteOff,uint32_t value){
    __asm__ volatile("dsb sy":::"memory");
    base[byteOff/4u]=value;
    __asm__ volatile("dsb sy":::"memory");
}
static volatile uint32_t *btnMapWindow(uint64_t phys,uint64_t size,IOMemoryMap **outMap){
    IODeviceMemory *mem=IODeviceMemory::withRange(phys,size);
    IOMemoryMap *map=mem?mem->map(kIOMapAnywhere|kIOMapInhibitCache):nullptr;
    if(mem)mem->release();
    if(!map)return nullptr;
    *outMap=map;
    return reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress());
}
static int btnFindApid(uint32_t ppid){
    int found=-1;
    for(uint32_t i=0;i<kBtnSpmiApids;++i){
        uint32_t entry=btnRead32(gPhysButtons.core,kBtnApidMapOff+4u*i);
        if(!entry||((entry>>8)&0xfffu)!=ppid)continue;
        uint32_t owner=btnRead32(gPhysButtons.cnfg,4u*i)&7u;
        if(found<0||owner==kBtnSpmiEe)found=(int)i;
    }
    return found;
}
static int btnSpmiObserverRead8(int apid,uint8_t reg,uint8_t *out){
    if(!out||apid<0||(uint32_t)apid>=kBtnSpmiApids||reg!=kBtnRegRtSts||!gPhysButtons.obs)return -22;
    unsigned gateOwner=0u;
    if(&elden_spmi_transaction_acquire&&&elden_spmi_transaction_release){
        int grc=elden_spmi_transaction_acquire(kBtnSpmiOwnerButtons,nullptr,btnDelayUs);
        if(grc==-22){
            gateOwner=kBtnSpmiOwnerRtcFallback;
            grc=elden_spmi_transaction_acquire(gateOwner,nullptr,btnDelayUs);
        }else{
            gateOwner=kBtnSpmiOwnerButtons;
        }
        if(grc)return grc;
    }
    const uint32_t chOff=(uint32_t)apid*kBtnObsStride;
    const uint32_t cmd=(1u<<27)|((uint32_t)reg<<4); // OP_EXT_READL, 1 byte
    int rc=-110;
    bool timedOut=true;
    btnWrite32(gPhysButtons.obs,chOff+0x00u,cmd);
    for(unsigned n=0;n<1000u;++n){
        uint32_t st=btnRead32(gPhysButtons.obs,chOff+0x08u);
        if(st&1u){
            timedOut=false;
            if(st&0xeu){rc=-5;break;}
            *out=(uint8_t)(btnRead32(gPhysButtons.obs,chOff+0x18u)&0xffu);
            rc=0;
            break;
        }
        IODelay(1);
    }
    if(gateOwner){
        int rel=elden_spmi_transaction_release(gateOwner,timedOut);
        if(!rc&&rel)rc=rel;
    }
    return rc;
}
static void btnDispatch(uint32_t mask){
    if(!sinkLock)return;
    IOLockLock(sinkLock);
    void (*fn)(void *,uint32_t)=buttonSink;
    void *ctx=buttonContext;
    OSObject *obj=buttonObject;
    if(obj)obj->retain();
    IOLockUnlock(sinkLock);
    if(fn&&obj){
        fn(ctx,mask&0xeu);
        elden_buttons_stats[4]=elden_buttons_stats[4]+1;
    }
    if(obj)obj->release();
}
static void btnSetCoordMask(bool isVirt,uint32_t mask){
    if(!sinkLock)return;
    const uint32_t clean=mask&kEldenPhysBtnMaskValid;
    IOLockLock(sinkLock);
    if(isVirt)__atomic_store_n(&gPhysBtnCoord.virtMask,clean,__ATOMIC_RELEASE);
    else __atomic_store_n(&gPhysBtnCoord.physMask,clean,__ATOMIC_RELEASE);
    const uint32_t merged=elden_phys_btn_compute_merged(
        __atomic_load_n(&gPhysBtnCoord.physMask,__ATOMIC_ACQUIRE),
        __atomic_load_n(&gPhysBtnCoord.virtMask,__ATOMIC_ACQUIRE));
    if(merged==gPhysBtnCoord.lastDispatchedMask){
        IOLockUnlock(sinkLock);
        return;
    }
    gPhysBtnCoord.lastDispatchedMask=merged;
    void (*fn)(void *,uint32_t)=buttonSink;
    void *ctx=buttonContext;
    OSObject *obj=buttonObject;
    if(obj)obj->retain();
    IOLockUnlock(sinkLock);
    if(fn&&obj){
        fn(ctx,merged);
        elden_buttons_stats[4]=elden_buttons_stats[4]+1;
        __atomic_fetch_add(&gPhysBtnCoord.mergedDispatches,1u,__ATOMIC_RELAXED);
    }
    if(obj)obj->release();
}
static void btnSetPhysMask(uint32_t mask){
    if(__atomic_load_n(&gPhysBtnCoord.v2Enabled,__ATOMIC_ACQUIRE))btnSetCoordMask(false,mask);
    else btnDispatch(mask);
}
static void btnSetVirtMask(uint32_t mask){
    btnSetCoordMask(true,mask);
}
static int btnSampleRaw(uint32_t *outMask){
    uint8_t pon=0u,gpio=0xffu;
    int rc=btnSpmiObserverRead8(gPhysButtons.ponApid,kBtnRegRtSts,&pon);
    if(rc)return rc;
    uint32_t mask=0u;
    if(pon&kBtnPonPwrBit)mask|=kBtnReportPower;
    if(pon&kBtnPonResinBit)mask|=kBtnReportVolDown;
    if(gPhysButtons.volUpApid>=0){
        rc=btnSpmiObserverRead8(gPhysButtons.volUpApid,kBtnRegRtSts,&gpio);
        if(rc)return rc;
        if(!(gpio&kBtnGpioValBit))mask|=kBtnReportVolUp;
    }
    *outMask=mask;
    return 0;
}
extern "C" int elden_hid_request_wake_only(uint32_t off_gen);
static __attribute__((noinline)) void btnBootAutoWakeTick(uint32_t offState,bool screenOff){
    // G8-03 (H30): Cold boot on 120Hz/165Hz can sleep twice before Lock Screen stabilizes
    // (early state=3 AND SpringBoard state=7 ~100ms after state=4). Allow up to 2 guarded
    // wake_only calls while offState < 8 and no physical button has fired; kill-switch:
    // elden-boot-wake=0.
    static uint8_t stage=0u;
    static uint8_t wakesSent=0u;
    static uint32_t targetGen=0u;
    static uint32_t lastWokenGen=0u;
    static uint8_t settleTicks=0u;
    if(stage>=4u)return;
    if(stage==0u){
        unsigned en=1u,bench=0u;
        PE_parse_boot_argn("elden-boot-wake",&en,sizeof(en));
        PE_parse_boot_argn("elden-gpu-bench",&bench,sizeof(bench));
        // G10-04: Never burn gen=3 wake slot during CI bench-s29 window.
        stage=(en==0u||bench!=0u)?4u:1u;
        if(stage>=4u)return;
    }
    if(gPhysButtons.logsEmitted!=0u||gPhysButtons.stableMask!=0u||offState>=8u||wakesSent>=2u){
        stage=4u;
        return;
    }
    if(stage==1u){
        if(screenOff&&offState>=1u){
            targetGen=offState;
            settleTicks=0u;
            stage=3u;
        }else if(offState>=2u&&!screenOff){
            stage=2u;
        }
    }else if(stage==2u){
        if(screenOff&&offState>=3u&&offState>lastWokenGen){
            targetGen=offState;
            settleTicks=0u;
            stage=3u;
        }
    }else if(stage==3u){
        if(!screenOff||offState!=targetGen){
            // Screen woke on its own or generation advanced; stay armed in stage=2
            // until offState >= 8 or 2 wakes sent so subsequent state=7 sleep still wakes!
            stage=2u;
            settleTicks=0u;
            return;
        }
        if(++settleTicks>=3u){
            lastWokenGen=offState;
            ++wakesSent;
            stage=(wakesSent>=2u||offState>=7u)?4u:2u;
            settleTicks=0u;
            const int wrc=elden_hid_request_wake_only(offState);
            char line[112];
            snprintf(line,sizeof(line),"\nELDEN_HID boot-auto-wake gen=%u wake=%u rc=%d\n",offState,(unsigned)wakesSent,wrc);
            say(line);
        }
    }
}
static void btnPollTick(OSObject *,IOTimerEventSource *sender){
    const bool v2=(__atomic_load_n(&gPhysBtnCoord.v2Enabled,__ATOMIC_ACQUIRE)!=0u);
    if(__atomic_load_n(&buttonStopRequested,__ATOMIC_ACQUIRE)){
        if(gPhysButtons.stableMask){gPhysButtons.stableMask=0u;btnSetPhysMask(0u);}
        __atomic_store_n(&buttonPollActive,0u,__ATOMIC_RELEASE);
        return;
    }
    elden_buttons_stats[3]=elden_buttons_stats[3]+1;
    uint32_t raw=0u;
    int rc=btnSampleRaw(&raw);
    if(rc){
        elden_buttons_stats[6]=elden_buttons_stats[6]+1;
        elden_buttons_stats[7]=rc;
        gPhysButtons.consecErrors=gPhysButtons.consecErrors+1u;
        gPhysButtons.candidateMask=gPhysButtons.stableMask;
        gPhysButtons.candidateTicks=0u;
        if(rc==-5||gPhysButtons.consecErrors>=kBtnMaxConsecErrors){
            if(gPhysButtons.stableMask){gPhysButtons.stableMask=0u;btnSetPhysMask(0u);}
            elden_buttons_stats[0]=-6;
            __atomic_store_n(&buttonPollActive,0u,__ATOMIC_RELEASE);
            char line[128];snprintf(line,sizeof(line),"\nELDEN_BUTTONS disabled rc=%d consec=%u\n",rc,gPhysButtons.consecErrors);say(line);
            return;
        }
        sender->setTimeoutMS(kBtnPollMs);
        return;
    }
    gPhysButtons.consecErrors=0u;
    const uint32_t offState=(&elden_screen_off_state)?__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE):0u;
    const bool screenOff=((offState&1u)!=0u);
    btnBootAutoWakeTick(offState,screenOff);
    if(!gPhysButtons.seeded){
        gPhysButtons.seeded=true;
        gPhysButtons.stableMask=raw;
        gPhysButtons.candidateMask=raw;
        gPhysButtons.candidateTicks=0u;
        if(v2)__atomic_store_n(&gPhysBtnCoord.physMask,raw&kEldenPhysBtnMaskValid,__ATOMIC_RELEASE);
        elden_buttons_stats[5]=(int32_t)raw;
        const unsigned nextMs=elden_phys_btn_next_poll_ms(v2,screenOff,gPhysButtons.stableMask,0u,raw);
        if(v2)gPhysBtnCoord.lastPollWasSleep=(nextMs==kEldenPhysBtnSleepPollMs)?1u:0u;
        sender->setTimeoutMS(nextMs);
        return;
    }
    if(raw==gPhysButtons.stableMask){
        gPhysButtons.candidateMask=raw;
        gPhysButtons.candidateTicks=0u;
    }else if(raw==gPhysButtons.candidateMask){
        gPhysButtons.candidateTicks=gPhysButtons.candidateTicks+1u;
        const bool powerPressEdge=(raw&kBtnReportPower)&&!(gPhysButtons.stableMask&kBtnReportPower);
        const unsigned neededTicks=powerPressEdge?kBtnPowerPressDebounceTicks:kBtnDebounceTicks;
        if(gPhysButtons.candidateTicks>=neededTicks){
            uint64_t nowNs=0ULL;
            absolutetime_to_nanoseconds(mach_absolute_time(),&nowNs);
            if(nowNs<gPhysButtons.burstWindowNs||(nowNs-gPhysButtons.burstWindowNs)>kBtnBurstWindowNs){
                gPhysButtons.burstWindowNs=nowNs;
                gPhysButtons.burstCount=0u;
            }
            gPhysButtons.burstCount=gPhysButtons.burstCount+1u;
            if(gPhysButtons.burstCount>kBtnBurstMaxTransitions){
                if(gPhysButtons.stableMask){gPhysButtons.stableMask=0u;btnSetPhysMask(0u);}
                elden_buttons_stats[0]=-7;
                __atomic_store_n(&buttonPollActive,0u,__ATOMIC_RELEASE);
                char line[128];snprintf(line,sizeof(line),"\nELDEN_BUTTONS disabled chatter=%u\n",gPhysButtons.burstCount);say(line);
                return;
            }
            const uint32_t prevStable=gPhysButtons.stableMask;
            gPhysButtons.stableMask=raw;
            gPhysButtons.candidateTicks=0u;
            elden_buttons_stats[5]=(int32_t)raw;
            if(elden_phys_btn_should_stamp_wake(v2,prevStable,raw,offState)){
                __atomic_store_n(&wakeLastGen,offState,__ATOMIC_RELEASE);
                __atomic_store_n(&wakeLastNs,nowNs?nowNs:1ULL,__ATOMIC_RELEASE);
            }
            btnSetPhysMask(raw);
            if(gPhysButtons.logsEmitted<kBtnMaxLogs){
                gPhysButtons.logsEmitted=gPhysButtons.logsEmitted+1u;
                char line[128];
                snprintf(line,sizeof(line),"\nELDEN_BUTTONS mask=0x%x pwr=%u vup=%u vdn=%u reports=%d\n",
                    raw,(raw&kBtnReportPower)?1u:0u,(raw&kBtnReportVolUp)?1u:0u,(raw&kBtnReportVolDown)?1u:0u,elden_buttons_stats[4]);
                say(line);
            }
        }
    }else{
        gPhysButtons.candidateMask=raw;
        gPhysButtons.candidateTicks=1u;
    }
    const unsigned nextMs=elden_phys_btn_next_poll_ms(v2,screenOff,gPhysButtons.stableMask,gPhysButtons.candidateTicks,raw);
    if(v2){
        if(nextMs==kEldenPhysBtnSleepPollMs){
            __atomic_fetch_add(&gPhysBtnCoord.sleepPolls,1u,__ATOMIC_RELAXED);
            gPhysBtnCoord.lastPollWasSleep=1u;
        }else{
            if(gPhysBtnCoord.lastPollWasSleep&&screenOff){
                __atomic_fetch_add(&gPhysBtnCoord.snapBacks,1u,__ATOMIC_RELAXED);
            }
            gPhysBtnCoord.lastPollWasSleep=0u;
        }
    }
    sender->setTimeoutMS(nextMs);
}
static void startPhysicalButtons(IOService *owner){
    unsigned enabled=0u,physV2=kEldenPhysBtnDefault;
    PE_parse_boot_argn("elden-buttons",&enabled,sizeof(enabled));
    PE_parse_boot_argn("elden-phys-btn",&physV2,sizeof(physV2));
    const bool useV2=(physV2==1u);
    if((!useV2&&enabled!=1u)||!owner||elden_buttons_stats[0]!=0)return;
    gPhysButtons.core=btnMapWindow(kBtnSpmiCorePhys,kBtnSpmiCoreBytes,&gPhysButtons.coreMap);
    gPhysButtons.cnfg=btnMapWindow(kBtnSpmiCnfgPhys,kBtnSpmiCnfgBytes,&gPhysButtons.cnfgMap);
    gPhysButtons.obs=btnMapWindow(kBtnSpmiObsPhys,kBtnSpmiObsBytes,&gPhysButtons.obsMap);
    if(!gPhysButtons.core||!gPhysButtons.cnfg||!gPhysButtons.obs){elden_buttons_stats[0]=-1;say("\nELDEN_BUTTONS spmi map failed\n");return;}
    elden_buttons_stats[0]=1;
    const uint32_t ver=btnRead32(gPhysButtons.core,0u);
    const uint32_t apids=btnRead32(gPhysButtons.core,4u)&0x7ffu;
    if(ver!=kBtnSpmiVersion||apids!=kBtnSpmiApids){elden_buttons_stats[0]=-2;elden_buttons_stats[7]=(int32_t)ver;say("\nELDEN_BUTTONS spmi layout mismatch\n");return;}
    gPhysButtons.ponApid=btnFindApid(kBtnPonPpid);
    gPhysButtons.volUpApid=btnFindApid(kBtnVolUpPpid);
    elden_buttons_stats[1]=gPhysButtons.ponApid;
    elden_buttons_stats[2]=gPhysButtons.volUpApid;
    if(gPhysButtons.ponApid<0){elden_buttons_stats[0]=-3;say("\nELDEN_BUTTONS pon apid absent\n");return;}
    gPhysButtons.loop=IOWorkLoop::workLoop();
    gPhysButtons.timer=gPhysButtons.loop?IOTimerEventSource::timerEventSource(owner,&btnPollTick):nullptr;
    if(!gPhysButtons.loop||!gPhysButtons.timer||gPhysButtons.loop->addEventSource(gPhysButtons.timer)!=kIOReturnSuccess){
        elden_buttons_stats[0]=-4;say("\nELDEN_BUTTONS timer setup failed\n");return;
    }
    __atomic_store_n(&gPhysBtnCoord.v2Enabled,useV2?1u:0u,__ATOMIC_RELEASE);
    __atomic_store_n(&buttonStopRequested,0u,__ATOMIC_RELEASE);
    __atomic_store_n(&buttonPollActive,1u,__ATOMIC_RELEASE);
    elden_buttons_stats[0]=2;
    gPhysButtons.timer->setTimeoutMS(kBtnPollMs);
    char line[160];
    snprintf(line,sizeof(line),"\nELDEN_BUTTONS started spmi=v7.2 apids=%u pon=%d volup=%d poll=%ums/%ums debounce=%u v2=%u\n",
        apids,gPhysButtons.ponApid,gPhysButtons.volUpApid,kBtnPollMs,useV2?kEldenPhysBtnSleepPollMs:kBtnPollMs,kBtnDebounceTicks,useV2?1u:0u);
    say(line);
}
} // namespace
static bool eventDriver(IORegistryEntry *parent,unsigned depth){
    if(!depth)return false;
    OSIterator *it=parent->getChildIterator(gIOServicePlane);if(!it)return false;
    bool found=false;
    while(OSObject *o=it->getNextObject()){
        IORegistryEntry *entry=OSDynamicCast(IORegistryEntry,o);
        if(entry && (entry->metaCast("IOHIDEventDriver") || eventDriver(entry,depth-1))){found=true;break;}
    }
    it->release();return found;
}
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
// Adapted from sheng HidInputProbe.cpp@a68ee4ee: backboardd classifies the
// event service/provider, not only the HID device. Return retained nodes.
static IORegistryEntry *copyEventDriver(IORegistryEntry *parent,unsigned depth){
    if(!parent||!depth)return nullptr;
    OSIterator *it=parent->getChildIterator(gIOServicePlane);if(!it)return nullptr;
    IORegistryEntry *found=nullptr;
    while(OSObject *o=it->getNextObject()){
        IORegistryEntry *entry=OSDynamicCast(IORegistryEntry,o);if(!entry)continue;
        if(entry->metaCast("IOHIDEventDriver")){entry->retain();found=entry;}
        else found=copyEventDriver(entry,depth-1);
        if(found)break;
    }
    it->release();return found;
}
static unsigned numberProperty(IORegistryEntry *entry,const char *key){
    OSObject *value=entry->copyProperty(key);OSNumber *n=OSDynamicCast(OSNumber,value);
    unsigned result=n?n->unsigned32BitValue():0xffffffffu;if(value)value->release();return result;
}
static bool trueProperty(IORegistryEntry *entry,const char *key){
    OSObject *value=entry->copyProperty(key);bool result=value==kOSBooleanTrue;if(value)value->release();return result;
}
static bool digitizerProperties(IORegistryEntry *entry){
    return numberProperty(entry,"PrimaryUsagePage")==0x0d&&numberProperty(entry,"PrimaryUsage")==4&&
        trueProperty(entry,"Built-In")&&trueProperty(entry,"DisplayIntegrated");
}
static bool ensureDigitizerProperties(IORegistryEntry *entry){
    if(digitizerProperties(entry))return true;
    bool ok=entry->setProperty("Built-In",kOSBooleanTrue)&&entry->setProperty("DisplayIntegrated",kOSBooleanTrue)&&
        entry->setProperty("PrimaryUsagePage",(unsigned long long)0x0d,32)&&entry->setProperty("PrimaryUsage",(unsigned long long)4,32);
    return ok&&digitizerProperties(entry);
}
static bool publishDigitizer(IORegistryEntry *driver){
    unsigned oldPage=numberProperty(driver,"PrimaryUsagePage"),oldUsage=numberProperty(driver,"PrimaryUsage");
    bool changed=!digitizerProperties(driver);bool ok=ensureDigitizerProperties(driver);
    OSIterator *parents=driver->getParentIterator(gIOServicePlane);IORegistryEntry *parent=nullptr;
    if(parents){parent=OSDynamicCast(IORegistryEntry,parents->getNextObject());if(parent)parent->retain();parents->release();}
    if(parent){changed|=!digitizerProperties(parent);ok=ensureDigitizerProperties(parent)&&ok;parent->release();}
    else ok=false;
    __atomic_store_n(&digitizerPublished,(unsigned)ok,__ATOMIC_RELEASE);
    if(changed){char line[180];snprintf(line,sizeof(line),"\nELDEN_TOUCH_HID service-publish=%u before=%u,%u usage=13,4 built-in=1 integrated=1\n",ok,oldPage,oldUsage);say(line);}
    return ok;
}
static bool ensureButtonBuiltIn(IORegistryEntry *entry){
    if(trueProperty(entry,"Built-In"))return true;
    return entry->setProperty("Built-In",kOSBooleanTrue)&&trueProperty(entry,"Built-In");
}
static bool publishButtonBuiltIn(IORegistryEntry *driver){
    bool changed=!trueProperty(driver,"Built-In");
    bool ok=ensureButtonBuiltIn(driver);
    OSIterator *parents=driver->getParentIterator(gIOServicePlane);IORegistryEntry *parent=nullptr;
    if(parents){parent=OSDynamicCast(IORegistryEntry,parents->getNextObject());if(parent)parent->retain();parents->release();}
    if(parent){changed|=!trueProperty(parent,"Built-In");ok=ensureButtonBuiltIn(parent)&&ok;parent->release();}
    else ok=false;
    __atomic_store_n(&buttonBuiltInPublished,(unsigned)ok,__ATOMIC_RELEASE);
    if(changed){char line[160];snprintf(line,sizeof(line),"\nELDEN_HID button-built-in=%u driver=%u\n",ok,trueProperty(driver,"Built-In"));say(line);}
    return ok;
}
static void buttonGuard(void *context,wait_result_t){
    IOService *device=static_cast<IOService *>(context);unsigned stopAt=180000;
    for(unsigned ms=0;ms<stopAt&&!__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE);ms+=2){
        IORegistryEntry *driver=copyEventDriver(device,4);
        if(driver){
            publishButtonBuiltIn(driver);IOService *service=OSDynamicCast(IOService,driver);
            if(stopAt==180000&&service&&(service->getState()&kIOServiceRegisteredState)&&ms+10000<stopAt)stopAt=ms+10000;
            driver->release();
        }
        IOSleep(2);
    }
    device->release();__atomic_sub_fetch(&guardRunning,1u,__ATOMIC_RELEASE);thread_terminate(current_thread());
}
static void startButtonGuard(IOService *device){
    if(__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE))return;
    __atomic_add_fetch(&guardRunning,1u,__ATOMIC_ACQ_REL);
    device->retain();thread_t t=nullptr;
    if(kernel_thread_start(buttonGuard,device,&t)==KERN_SUCCESS)thread_deallocate(t);
    else{device->release();__atomic_sub_fetch(&guardRunning,1u,__ATOMIC_RELEASE);say("\nELDEN_HID button built-in guard unavailable\n");}
}
static void digitizerGuard(void *context,wait_result_t){
    IOService *device=static_cast<IOService *>(context);unsigned stopAt=180000;
    for(unsigned ms=0;ms<stopAt&&!__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE);ms+=2){
        IORegistryEntry *driver=copyEventDriver(device,4);
        if(driver){
            publishDigitizer(driver);IOService *service=OSDynamicCast(IOService,driver);
            if(stopAt==180000&&service&&(service->getState()&kIOServiceRegisteredState)&&ms+10000<stopAt)stopAt=ms+10000;
            driver->release();
        }
        IOSleep(2);
    }
    device->release();__atomic_sub_fetch(&guardRunning,1u,__ATOMIC_RELEASE);thread_terminate(current_thread());
}
static void startDigitizerGuard(IOService *device){
    if(__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE))return;
    __atomic_add_fetch(&guardRunning,1u,__ATOMIC_ACQ_REL);
    device->retain();thread_t t=nullptr;
    if(kernel_thread_start(digitizerGuard,device,&t)==KERN_SUCCESS)thread_deallocate(t);
    else{device->release();__atomic_sub_fetch(&guardRunning,1u,__ATOMIC_RELEASE);say("\nELDEN_TOUCH_HID property guard unavailable\n");}
}
static void describeTouchBranch(IORegistryEntry *entry,unsigned depth,unsigned &remaining){
    if(!entry||depth>4||!remaining)return;--remaining;
    IOService *service=OSDynamicCast(IOService,entry);char line[220];
    snprintf(line,sizeof(line),"\nELDEN_TOUCH_TREE depth=%u name=%.64s class=%.64s state=%lx\n",depth,
        entry->getName(),entry->getMetaClass()->getClassName(),service?(unsigned long)service->getState():0ul);say(line);
    OSIterator *it=entry->getChildIterator(gIOServicePlane);if(!it)return;
    while(remaining){OSObject *o=it->getNextObject();if(!o)break;IORegistryEntry *child=OSDynamicCast(IORegistryEntry,o);if(child)describeTouchBranch(child,depth+1,remaining);}
    it->release();
}
#endif
extern "C" void native_hid_live_checkpoint(IOService *device){
    bool found=device && eventDriver(device,4);
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    if(device==__atomic_load_n(&activeTouch,__ATOMIC_ACQUIRE)||
       device==__atomic_load_n(&startingTouch,__ATOMIC_ACQUIRE)){
        if(!__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)){
            IORegistryEntry *driver=copyEventDriver(device,4);
            if(driver){publishDigitizer(driver);driver->release();}
            else __atomic_store_n(&digitizerPublished,0u,__ATOMIC_RELEASE);
        }
        if(found!=__atomic_exchange_n(&touchReady,(unsigned)found,__ATOMIC_ACQ_REL)){
            char line[100];snprintf(line,sizeof(line),"\nELDEN_TOUCH_HID event-driver=%u separate-digitizer=%u\n",found,device!=active);say(line);
            unsigned remaining=16;describeTouchBranch(device,0,remaining);
        }
        if(device!=active)return;
    } else if(device==active&&!__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)){
        IORegistryEntry *driver=copyEventDriver(device,4);
        if(driver){publishButtonBuiltIn(driver);driver->release();}
        else __atomic_store_n(&buttonBuiltInPublished,0u,__ATOMIC_RELEASE);
    }
#endif
    if(found!=lastDriver){lastDriver=found;char line[100];snprintf(line,sizeof(line),"\nELDEN_HID event-driver=%u virtual-source=1\n",found);say(line);}
    __atomic_store_n(&ready,found,__ATOMIC_RELEASE);
}
extern "C" void native_hid_input_observed(unsigned event,int result){
    if(event>=8)return;
    unsigned n=__atomic_add_fetch(&events[event],1,__ATOMIC_RELAXED);
    bool emit=(event!=3 && event!=6) || n==1;
    if(event==6 && result!=0){
        static unsigned touchErrs;
        unsigned e=__atomic_add_fetch(&touchErrs,1u,__ATOMIC_RELAXED);
        emit=(e<=16u || (e%256u)==0u);
    }
    if(emit){char line[128];snprintf(line,sizeof(line),"\nELDEN_HID event=%u result=%x count=%u\n",event,(unsigned)result,n);say(line);}
    if(event==5){
        __atomic_store_n(&pending,0,__ATOMIC_RELEASE);
        if(result==0 && elden_preview_after_input)elden_preview_after_input();
    }
}
extern "C" bool native_hid_input_requested(void){
    return __sync_bool_compare_and_swap(&pending,1,2);
}
extern "C" int elden_hid_home_ready(void){
    return active && __atomic_load_n(&ready,__ATOMIC_ACQUIRE) &&
        native_owner_data_status==0 && elden_init_exec_accepted==1 &&
        __atomic_load_n(&pending,__ATOMIC_ACQUIRE)==0;
}
extern "C" int elden_hid_request_home(void){
    if(!elden_hid_home_ready())return -1;
    return __sync_bool_compare_and_swap(&pending,0,1)?0:-2;
}
static void powerKeyWorker(void *arg,wait_result_t){
    const uint32_t expectedOffGen=(uint32_t)(uintptr_t)arg;
    if(expectedOffGen!=0u){
        if(!(&elden_screen_off_state)||
           __atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)!=expectedOffGen){
            char line[128];
            snprintf(line,sizeof(line),"\nELDEN_HID wake-only aborted gen=%u\n",expectedOffGen);
            say(line);
            __atomic_store_n(&powerPending,0u,__ATOMIC_RELEASE);
            thread_terminate(current_thread());
            return;
        }
    }
    const bool v2=(__atomic_load_n(&gPhysBtnCoord.v2Enabled,__ATOMIC_ACQUIRE)!=0u);
    if(v2){
        if(expectedOffGen!=0u&&
           (__atomic_load_n(&gPhysBtnCoord.physMask,__ATOMIC_ACQUIRE)&kBtnReportPower)!=0u){
            __atomic_fetch_add(&gPhysBtnCoord.virtConflictSkipped,1u,__ATOMIC_RELAXED);
            char line[128];
            snprintf(line,sizeof(line),"\nELDEN_HID wake-only skipped phys_pwr=1 gen=%u\n",expectedOffGen);
            say(line);
            __atomic_store_n(&powerPending,0u,__ATOMIC_RELEASE);
            thread_terminate(current_thread());
            return;
        }
        btnSetVirtMask(kBtnReportPower);
        IOSleep(100);
        btnSetVirtMask(0u);
    }else{
        const uint32_t baseMask=gPhysButtons.stableMask&0xeu;
        btnDispatch(baseMask|kBtnReportPower);
        IOSleep(100);
        btnDispatch(baseMask);
    }
    char line[128];
    snprintf(line,sizeof(line),"\nELDEN_HID virtual-power sent=1 release=0 wake_gen=%u\n",expectedOffGen);
    say(line);
    __atomic_store_n(&powerPending,0u,__ATOMIC_RELEASE);
    thread_terminate(current_thread());
}
static int eldenHidRequestPowerInternal(uint32_t expectedOffGen){
    if(!active || !__atomic_load_n(&ready,__ATOMIC_ACQUIRE) ||
       native_owner_data_status!=0 || elden_init_exec_accepted!=1 ||
       __atomic_load_n(&buttonStopRequested,__ATOMIC_ACQUIRE) || !sinkLock)return -1;
    IOLockLock(sinkLock);
    const bool hasSink=(buttonSink!=nullptr && buttonObject!=nullptr);
    IOLockUnlock(sinkLock);
    if(!hasSink)return -1;
    if(!__sync_bool_compare_and_swap(&powerPending,0u,1u))return -4;
    thread_t thread=nullptr;
    if(kernel_thread_start(powerKeyWorker,(void *)(uintptr_t)expectedOffGen,&thread)!=KERN_SUCCESS){__atomic_store_n(&powerPending,0u,__ATOMIC_RELEASE);return -3;}
    thread_deallocate(thread);return 0;
}
extern "C" int elden_hid_request_power(void){
    return eldenHidRequestPowerInternal(0u);
}
extern "C" int elden_hid_request_wake_only(uint32_t off_gen){
    if(!(&elden_screen_off_state))return -19;
    if((off_gen&1u)==0u)return -22;
    const uint32_t cur=__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE);
    if((cur&1u)==0u)return -114;
    if(cur!=off_gen)return -116;
    if(__atomic_load_n(&gPhysBtnCoord.v2Enabled,__ATOMIC_ACQUIRE)){
        const uint32_t curPhys=__atomic_load_n(&gPhysBtnCoord.physMask,__ATOMIC_ACQUIRE);
        if(!elden_phys_btn_allow_dt2w_wake(true,curPhys)){
            __atomic_fetch_add(&gPhysBtnCoord.dt2wSuppressed,1u,__ATOMIC_RELAXED);
            return -16;
        }
    }
    uint64_t nowNs=0ULL;
    absolutetime_to_nanoseconds(mach_absolute_time(),&nowNs);
    const uint64_t prevNs=__atomic_load_n(&wakeLastNs,__ATOMIC_ACQUIRE);
    if(prevNs!=0ULL && nowNs>=prevNs && (nowNs-prevNs)<kWakeCooldownNs)return -11;
    const uint32_t lastGen=__atomic_load_n(&wakeLastGen,__ATOMIC_ACQUIRE);
    static volatile uint32_t wakeGenRetries=0u;
    if(lastGen==cur){
        // G10-04: If an earlier wake_only on this off_gen did not wake the display, allow
        // bounded retries (up to 6) after a 2.5s cooldown instead of permanently locking DT2W (-16).
        const uint64_t retryCooldownNs=2500000000ULL;
        const uint32_t retries=__atomic_load_n(&wakeGenRetries,__ATOMIC_ACQUIRE);
        if(prevNs==0ULL || nowNs<prevNs || (nowNs-prevNs)<retryCooldownNs || retries>=6u)return -16;
        if(!__sync_bool_compare_and_swap(&wakeGenRetries,retries,retries+1u))return -16;
    }else{
        if(!__sync_bool_compare_and_swap(&wakeLastGen,lastGen,cur))return -16;
        __atomic_store_n(&wakeGenRetries,0u,__ATOMIC_RELEASE);
    }
    const int rc=eldenHidRequestPowerInternal(cur);
    if(rc!=0){
        if(lastGen!=cur)__sync_bool_compare_and_swap(&wakeLastGen,cur,lastGen);
        return rc;
    }
    __atomic_store_n(&wakeLastNs,nowNs?nowNs:1ULL,__ATOMIC_RELEASE);
    char line[128];
    snprintf(line,sizeof(line),"\nELDEN_HID wake-only accepted gen=%u\n",cur);
    say(line);
    return 0;
}
static void worker(void *,wait_result_t){
    for(unsigned n=0;n<12000 && (!elden_recovery_armed() || native_owner_data_status!=0);++n)IOSleep(10);
    if(!elden_recovery_armed() || native_owner_data_status!=0){say("\nELDEN_HID refused: baseline not ready\n");thread_terminate(current_thread());return;}
    int loaded=OSKextLoadKextWithIdentifier("com.apple.iokit.IOHIDFamily");
    int matching=loaded?loaded:OSKextLoadKextWithIdentifier("com.apple.iokit.IOHIDEventDriver");
    const OSSymbol *name=OSSymbol::withCString("IOHIDDevice");
    const OSMetaClass *meta=name?OSMetaClass::getMetaClassWithName(name):nullptr;OSSafeReleaseNULL(name);
    char line[160];snprintf(line,sizeof(line),"\nELDEN_HID family=%d matching=%d original-size=%u\n",loaded,matching,meta?meta->getClassSize():0);say(line);
    if(loaded || matching || !meta || meta->getClassSize()!=208 || meta!=&IOHIDDevice::gMetaClass){thread_terminate(current_thread());return;}
    OSDictionary *match=IOService::serviceMatching("IOHIDResource");
    IOService *resource=match?IOService::waitForMatchingService(match,5000000000ULL):nullptr;OSSafeReleaseNULL(match);
    if(!resource){say("\nELDEN_HID resource absent\n");thread_terminate(current_thread());return;}
    void *handle=OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if(!handle){resource->release();thread_terminate(current_thread());return;}
    native_hid_static_init();int status=OSMetaClass::postModLoad(handle);
    snprintf(line,sizeof(line),"\nELDEN_HID metaclass=%d\n",status);say(line);
    if(!status)sinkLock=IOLockAlloc();
    IOService *device=(status || !sinkLock)?nullptr:native_hid_input_allocate();bool attached=false;
    if(device && device->metaCast("IOHIDDevice") && device->init() &&
       (attached=device->attach(resource)) && device->start(resource)){
        active=device;say("\nELDEN_HID started virtual keyboard/consumer source; physical-touch=unqualified\n");
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
        startButtonGuard(active);
#endif
        startPhysicalButtons(active);
    }else{if(attached)device->detach(resource);OSSafeReleaseNULL(device);say("\nELDEN_HID start failed\n");}
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    unsigned enableTouch=0,combined=0;PE_parse_boot_argn("elden-touch-hid",&enableTouch,sizeof(enableTouch));
    PE_parse_boot_argn("sheng-touch-hid",&combined,sizeof(combined));
    if(active&&enableTouch==1&&combined==1){
        __atomic_store_n(&activeTouch,active,__ATOMIC_RELEASE);
        startDigitizerGuard(active);
        say("\nELDEN_TOUCH_HID combined keyboard/digitizer selected\n");
    }else if(active&&enableTouch==1){
        IOService *touch=native_hid_touch_allocate();bool attachedTouch=false;
        __atomic_store_n(&startingTouch,touch,__ATOMIC_RELEASE);
        if(touch&&touch->metaCast("IOHIDDevice")&&touch->init()&&
           (attachedTouch=touch->attach(resource))&&touch->start(resource)){
            __atomic_store_n(&activeTouch,touch,__ATOMIC_RELEASE);
            startDigitizerGuard(touch);
            say("\nELDEN_TOUCH_HID started separate NT36536 digitizer, normalized coordinates\n");
        }else{
            __atomic_store_n(&touchReady,0u,__ATOMIC_RELEASE);
            if(attachedTouch)touch->detach(resource);OSSafeReleaseNULL(touch);say("\nELDEN_TOUCH_HID start failed\n");
        }
        __atomic_store_n(&startingTouch,(IOService *)nullptr,__ATOMIC_RELEASE);
    }
#endif
    resource->release();thread_terminate(current_thread());
}
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
extern "C" int elden_touch_hid_ready(void){
    return __atomic_load_n(&activeTouch,__ATOMIC_ACQUIRE)&&__atomic_load_n(&touchReady,__ATOMIC_ACQUIRE);
}
extern "C" int elden_touch_hid_publish(const struct elden_nvt_frame *frame){
    if(!frame||frame->count>10)return -1001;
    if(!sinkLock)return -1002;
    if(!__atomic_load_n(&activeTouch,__ATOMIC_ACQUIRE))return -1003;
    if(!__atomic_load_n(&touchReady,__ATOMIC_ACQUIRE))return -1004;
    unsigned ids=0;
    for(unsigned i=0;i<frame->count;++i){
        const auto &c=frame->contacts[i];
        if(c.id>=10||c.x>32767||c.y>32767||(ids&(1u<<c.id)))return -2;
        ids|=1u<<c.id;
    }
    IOLockLock(sinkLock);
    void (*fn)(void *)=touchSink;void *context=touchContext;OSObject *object=touchObject;
    if(!fn||!object){
        unsigned missing=(!fn?1u:0u)|(!object?2u:0u);IOLockUnlock(sinkLock);
        char line[120];snprintf(line,sizeof(line),"\nELDEN_TOUCH_HID missing-sink=%u generation=%u\n",missing,__atomic_load_n(&touchSinkGeneration,__ATOMIC_ACQUIRE));say(line);
        return -1010-(int)missing;
    }
    // Cache elden-touch-id-base once outside the odd seqlock window (360Hz MOBA hot path).
    static int cachedIdBase=-1;
    int base=__atomic_load_n(&cachedIdBase,__ATOMIC_ACQUIRE);
    if(base<0){
        unsigned parsed=0;PE_parse_boot_argn("elden-touch-id-base",&parsed,sizeof(parsed));
        base=(parsed==1u)?1:0;
        __atomic_store_n(&cachedIdBase,base,__ATOMIC_RELEASE);
    }
    const unsigned idBase=(unsigned)base;
    object->retain();
    __atomic_add_fetch(&native_touch_seq,1u,__ATOMIC_ACQ_REL);
    for(unsigned i=0;i<frame->count;++i){native_touch_ids[i]=frame->contacts[i].id+idBase;native_touch_xs[i]=frame->contacts[i].x;native_touch_ys[i]=frame->contacts[i].y;}
    native_touch_count=frame->count;__atomic_add_fetch(&native_touch_seq,1u,__ATOMIC_RELEASE);
    IOLockUnlock(sinkLock);
    fn(context);object->release();return 0;
}
// One explicitly gated UI diagnostic per boot, replaying the owner's recorded
// Settings location. This is software input, never physical-touch evidence.
static void settingsTapWorker(void *,wait_result_t){
    int down=-1,up=-1;
    uint64_t downStart=0,downEnd=0,upStart=0,upEnd=0;
    if(!__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)){
        elden_nvt_frame f={};f.count=1;f.contacts[0].id=0;
        f.contacts[0].x=27285;f.contacts[0].y=12934;f.contacts[0].width=1;
        clock_get_uptime(&downStart);down=elden_touch_hid_publish(&f);clock_get_uptime(&downEnd);IOSleep(100);
        elden_nvt_frame empty={};clock_get_uptime(&upStart);up=elden_touch_hid_publish(&empty);clock_get_uptime(&upEnd);
        if(!down&&!up&&elden_preview_after_input)elden_preview_after_input();
    }
    char line[160];snprintf(line,sizeof(line),"\nELDEN_UI_REPLAY settings down=%d up=%d normalized=27285,12934 source=software\n",down,up);say(line);
    if(downStart && downEnd>=downStart && upStart>=downEnd && upEnd>=upStart){
        uint64_t downNs,intervalNs,upNs;
        absolutetime_to_nanoseconds(downEnd-downStart,&downNs);
        absolutetime_to_nanoseconds(upStart-downStart,&intervalNs);
        absolutetime_to_nanoseconds(upEnd-upStart,&upNs);
        snprintf(line,sizeof(line),"\nELDEN_UI_TIMING down-call-us=%llu down-to-up-us=%llu up-call-us=%llu\n",downNs/1000,intervalNs/1000,upNs/1000);say(line);
    }
    __atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);thread_terminate(current_thread());
}
// One bounded bottom-edge swipe through the same normalized producer as the
// panel. It is diagnostic software input; stop/error always sends a release.
static void swipeWorker(void *,wait_result_t){
    int error=0;unsigned sent=0;
    for(unsigned step=0;step<25;++step){
        if(__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)){error=-4;break;}
        elden_nvt_frame f={};f.count=1;f.contacts[0].id=0;
        f.contacts[0].x=16384;f.contacts[0].y=(uint16_t)(32700-step*(32700-19660)/24);
        f.contacts[0].width=1;error=elden_touch_hid_publish(&f);
        if(error)break;++sent;IOSleep(16);
    }
    elden_nvt_frame empty={};int release=elden_touch_hid_publish(&empty);
    char line[180];snprintf(line,sizeof(line),"\nELDEN_UI_REPLAY swipe-up sent=%u error=%d release=%d source=software\n",sent,error,release);say(line);
    if(!error&&!release&&elden_preview_after_input)elden_preview_after_input();
    __atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);thread_terminate(current_thread());
}
// Bounded arbitrary-coordinate software touch RPC for elden-ui-replay=1 only.
// Reuses elden_touch_hid_publish(); never touches physical SPI or DMA routes.
static void rpcTouchWorker(void *,wait_result_t){
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    const EldenUiRpcParams p=rpcTouchParams;
    char line[220];
    if(!p.isSwipe){
        int down=-1,up=-1;
        if(!__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)){
            elden_nvt_frame f={};f.count=1;f.contacts[0].id=0;
            f.contacts[0].x=(uint16_t)p.x1;f.contacts[0].y=(uint16_t)p.y1;f.contacts[0].width=1;
            down=elden_touch_hid_publish(&f);IOSleep(100);
            elden_nvt_frame empty={};up=elden_touch_hid_publish(&empty);
            if(!down&&!up&&elden_preview_after_input)elden_preview_after_input();
        }
        snprintf(line,sizeof(line),"\nELDEN_UI_REPLAY tap x=%u y=%u down=%d up=%d used=%u/%u source=software\n",
            p.x1,p.y1,down,up,p.used,kEldenUiRpcMaxActions);say(line);
    }else{
        int error=0;unsigned sent=0;
        for(unsigned step=0;step<25;++step){
            if(__atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)){error=-4;break;}
            int32_t sx=(int32_t)p.x1+((int32_t)p.x2-(int32_t)p.x1)*(int32_t)step/24;
            int32_t sy=(int32_t)p.y1+((int32_t)p.y2-(int32_t)p.y1)*(int32_t)step/24;
            elden_nvt_frame f={};f.count=1;f.contacts[0].id=0;
            f.contacts[0].x=(uint16_t)sx;f.contacts[0].y=(uint16_t)sy;f.contacts[0].width=1;
            error=elden_touch_hid_publish(&f);if(error)break;++sent;IOSleep(16);
        }
        elden_nvt_frame empty={};int release=elden_touch_hid_publish(&empty);
        snprintf(line,sizeof(line),"\nELDEN_UI_REPLAY swipe x1=%u y1=%u x2=%u y2=%u sent=%u error=%d release=%d used=%u/%u source=software\n",
            p.x1,p.y1,p.x2,p.y2,sent,error,release,p.used,kEldenUiRpcMaxActions);say(line);
        if(!error&&!release&&elden_preview_after_input)elden_preview_after_input();
    }
    __atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);thread_terminate(current_thread());
}
static int eldenHidQueueUiRpc(unsigned x1,unsigned y1,unsigned x2,unsigned y2,bool isSwipe){
    if(x1>32767u||y1>32767u||x2>32767u||y2>32767u)return -5;
    unsigned enabled=0;PE_parse_boot_argn("elden-ui-replay",&enabled,sizeof(enabled));
    if(enabled!=1||!elden_touch_hid_ready()||!__atomic_load_n(&digitizerPublished,__ATOMIC_ACQUIRE)||
       __atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)||native_touch_count||
       native_owner_data_status||!elden_init_exec_accepted)return -1;
    if(!__sync_bool_compare_and_swap(&tapPending,0u,1u))return -4;
    unsigned used=0;
    for(;;){
        unsigned cur=__atomic_load_n(&rpcTouchBudgetUsed,__ATOMIC_ACQUIRE);
        if(cur>=kEldenUiRpcMaxActions){__atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);return -2;}
        if(__sync_bool_compare_and_swap(&rpcTouchBudgetUsed,cur,cur+1u)){used=cur+1u;break;}
    }
    rpcTouchParams={x1,y1,x2,y2,used,isSwipe};
    __atomic_thread_fence(__ATOMIC_RELEASE);
    thread_t thread=nullptr;
    if(kernel_thread_start(rpcTouchWorker,nullptr,&thread)!=KERN_SUCCESS){__atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);return -3;}
    thread_deallocate(thread);return 0;
}
#endif
extern "C" int elden_hid_request_settings_tap(void){
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    unsigned enabled=0;PE_parse_boot_argn("elden-ui-replay",&enabled,sizeof(enabled));
    if(enabled!=1||!elden_touch_hid_ready()||!__atomic_load_n(&digitizerPublished,__ATOMIC_ACQUIRE)||
       __atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)||native_touch_count||
       native_owner_data_status||!elden_init_exec_accepted)return -1;
    if(!__sync_bool_compare_and_swap(&tapAttempted,0u,1u))return -2;
    if(!__sync_bool_compare_and_swap(&tapPending,0u,1u))return -4;
    thread_t thread=nullptr;
    if(kernel_thread_start(settingsTapWorker,nullptr,&thread)!=KERN_SUCCESS){__atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);return -3;}
    thread_deallocate(thread);return 0;
#else
    return -1;
#endif
}
extern "C" int elden_hid_request_swipe_up(void){
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    unsigned enabled=0;PE_parse_boot_argn("elden-ui-replay",&enabled,sizeof(enabled));
    if(enabled!=1||!elden_touch_hid_ready()||!__atomic_load_n(&digitizerPublished,__ATOMIC_ACQUIRE)||
       __atomic_load_n(&hidStopRequested,__ATOMIC_ACQUIRE)||native_touch_count||
       native_owner_data_status||!elden_init_exec_accepted)return -1;
    if(!__sync_bool_compare_and_swap(&swipeAttempted,0u,1u))return -2;
    if(!__sync_bool_compare_and_swap(&tapPending,0u,1u))return -4;
    thread_t thread=nullptr;
    if(kernel_thread_start(swipeWorker,nullptr,&thread)!=KERN_SUCCESS){__atomic_store_n(&tapPending,0u,__ATOMIC_RELEASE);return -3;}
    thread_deallocate(thread);return 0;
#else
    return -1;
#endif
}
extern "C" int elden_hid_request_tap(unsigned x,unsigned y){
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    return eldenHidQueueUiRpc(x,y,x,y,false);
#else
    (void)x;(void)y;return -1;
#endif
}
extern "C" int elden_hid_request_swipe(unsigned x1,unsigned y1,unsigned x2,unsigned y2){
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    return eldenHidQueueUiRpc(x1,y1,x2,y2,true);
#else
    (void)x1;(void)y1;(void)x2;(void)y2;return -1;
#endif
}
extern "C" int elden_hid_request_stop(void){
    __atomic_store_n(&buttonStopRequested,1u,__ATOMIC_RELEASE);
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    __atomic_store_n(&hidStopRequested,1u,__ATOMIC_RELEASE);
    return !__atomic_load_n(&tapPending,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&guardRunning,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&buttonPollActive,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&powerPending,__ATOMIC_ACQUIRE);
#else
    return !__atomic_load_n(&buttonPollActive,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&powerPending,__ATOMIC_ACQUIRE);
#endif
}
extern "C" int elden_hid_stop_ready(void){
#if defined(ELDEN_TOUCH_HID_BUILD) && ELDEN_TOUCH_HID_BUILD
    return !__atomic_load_n(&tapPending,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&guardRunning,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&buttonPollActive,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&powerPending,__ATOMIC_ACQUIRE);
#else
    return !__atomic_load_n(&buttonPollActive,__ATOMIC_ACQUIRE)&&!__atomic_load_n(&powerPending,__ATOMIC_ACQUIRE);
#endif
}
extern "C" void elden_hid_input_start(void){
    unsigned enabled=0;PE_parse_boot_argn("elden-hid",&enabled,sizeof(enabled));
    if(enabled!=1 || __atomic_exchange_n(&attempted,1,__ATOMIC_ACQ_REL))return;
    thread_t thread=nullptr;
    if(kernel_thread_start(worker,nullptr,&thread)==KERN_SUCCESS)thread_deallocate(thread);
    else say("\nELDEN_HID worker failed\n");
}
