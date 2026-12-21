// SPDX-License-Identifier: BSD-2-Clause-Patent
// Default-off Elden touch owner. No physical operation occurs in mode zero.
// Modes: 1=running chip identification, 2=stock SRAM upload/PID, 3=real HID,
// 4=inherited engine/SMMU survey. Survey never starts SPI or programs SMMU.
// 5=exact single-SID SE-DMA takeover and running-chip identification only.
// 6=same qualified DMA path plus the stock volatile SRAM firmware upload.
// 7=stock SRAM plus continuous checked point frames and physical HID.
#include "EldenTouchBoard.h"
extern "C" {
#include "Platform.h"
#include "Protocol.h"
#include "PointReport.h"
#include "DmaSurvey.h"
#include "DmaRoute.h"
#include "DmaTransfer.h"
#include "RunControl.h"
#include "../EldenWake/Gesture.h"
#include "../EldenWake/NativeIrq.h"
}
#include "NativeDmaBuffer.h"
#include "EldenNvtFirmware.h" // generated, ignored build input; not in the repo
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOLib.h>
#include <pexpert/pexpert.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <kern/clock.h>
#include <stdarg.h>
extern "C" {
extern volatile int native_owner_data_status,elden_init_exec_accepted;
int elden_recovery_armed(void);
void elden_usb_log_putc(char);
int elden_touch_hid_ready(void);
int elden_touch_hid_publish(const struct elden_nvt_frame *);
int elden_hid_request_stop(void);
int elden_hid_stop_ready(void);
extern volatile uint32_t native_touch_hid_reports;
extern volatile uint32_t native_touch_edge_stats[4];
extern volatile uint32_t elden_screen_off_state __attribute__((weak_import));
extern volatile uint32_t elden_dpu_panel_scanout_stopped __attribute__((weak_import));
extern volatile uint32_t elden_dpu_panel_sleep_in __attribute__((weak_import));
int elden_hid_request_wake_only(uint32_t expected_screen_off_gen) __attribute__((weak_import));
void elden_smmu_route_read_lock(void) __attribute__((weak_import));
void elden_smmu_route_read_unlock(void) __attribute__((weak_import));
}
namespace {
static unsigned lease,smmu_lease;
static EldenTouchRunControl run_control={};
static int input_release_error;
static uint32_t dt2w_wake_seq;
constexpr uint64_t kDt2wOwner=0x454c444e574b31ULL,kDt2wEpoch=1ULL;
constexpr unsigned kDt2wEnterDelayMs=150u,kDt2wSettleMs=50u,kDt2wPocketStormLimit=16u;
constexpr unsigned kDt2wActiveTapPressMaxMs=300u,kDt2wActiveDoubleTapWindowMs=600u;
constexpr unsigned kDt2wActiveTapSlopRaw=2500u;
static void log(const char *format,...){
    char line[320];va_list args;va_start(args,format);vsnprintf(line,sizeof(line),format,args);va_end(args);
    for(const char *p=line;*p;++p)elden_usb_log_putc(*p);
}
struct Region {
    IOMemoryMap *keep=nullptr;uintptr_t va=0;unsigned bytes=0;
    ~Region(){if(keep)keep->release();}
    bool map(uint64_t pa,unsigned length){
        IODeviceMemory *memory=IODeviceMemory::withRange(pa,length);if(!memory)return false;
        keep=memory->map(kIOMapAnywhere|kIOMapInhibitCache);memory->release();
        va=keep?(uintptr_t)keep->getVirtualAddress():0;bytes=length;return va!=0;
    }
    uint32_t read(unsigned offset){
        if(!va||bytes<4||(offset&3)||offset>bytes-4)return 0xffffffffu;
        uint32_t value;uintptr_t address=va+offset;
        __asm__ volatile("ldr %w0, [%1]":"=r"(value):"r"(address):"memory");return value;
    }
    void write(unsigned offset,uint32_t value){
        if(!va||bytes<4||(offset&3)||offset>bytes-4)return;
        uintptr_t address=va+offset;
        __asm__ volatile("str %w0, [%1]\n\tdsb sy"::"r"(value),"r"(address):"memory");
    }
};
struct Context {
    static void *operator new(size_t bytes) noexcept {return IOMalloc(bytes);}
    static void operator delete(void *memory) noexcept {if(memory)IOFree(memory,sizeof(Context));}
    Region region[5];EldenTouchPlatform platform={};EldenNvtDevice device={};
    Region dma_global,dma_cb0;EldenTouchDmaRouteOwner route={};
    EldenTouchDmaTransfer dma_transfer={};EldenTouchDmaBuffer *dma_memory=nullptr;
    bool dma_mode=false,streaming=false,fast_mode=false;
    bool dt2w_irq_acquired=false,dt2w_latched_off=false;
    uint8_t tx[ELDEN_NVT_FW_CHUNK+1]={},rx[110]={},dt2w_packet[ELDEN_NVT_POINT_BYTES]={};
    elden_nvt_frame previous={};unsigned reports=0,invalid=0,errors=0,frames=0,hidWaits=0;
    bool map(){
        return region[EldenTouchGcc].map(ELDEN_TOUCH_GCC_BASE,0x60000)&&
            region[EldenTouchPins].map(ELDEN_TOUCH_TLMM_BASE+ELDEN_TOUCH_GPIO_MISO*ELDEN_TOUCH_GPIO_STRIDE,0x4000)&&
            region[EldenTouchIrq].map(ELDEN_TOUCH_TLMM_BASE+ELDEN_TOUCH_GPIO_IRQ*ELDEN_TOUCH_GPIO_STRIDE,0x1000)&&
            region[EldenTouchSe].map(ELDEN_TOUCH_SE_BASE,ELDEN_TOUCH_SE_SIZE)&&
            region[EldenTouchQup].map(ELDEN_TOUCH_QUP_BASE,ELDEN_TOUCH_QUP_SIZE);
    }
};
static uint32_t read(void *context,EldenTouchSpace space,uint32_t reg){return static_cast<Context *>(context)->region[space].read(reg);}
static void write(void *context,EldenTouchSpace space,uint32_t reg,uint32_t value){static_cast<Context *>(context)->region[space].write(reg,value);}
static void delay(void *,unsigned us){if(us>=1000)IOSleep((us+999)/1000);else IODelay(us);}
static int transfer(void *context,const uint8_t *tx,uint8_t *rx,size_t bytes){
    Context *c=static_cast<Context *>(context);
    if(!c->dma_mode)return elden_touch_platform_transfer(&c->platform,tx,rx,bytes);
    int rc=elden_touch_dma_transfer(&c->dma_transfer,tx,rx,bytes);
    if(!c->streaming||rc||c->dma_transfer.completed<80||c->dma_transfer.completed%1024==0)
    log("\nELDEN_TOUCH_DMA xfer=%u bytes=%u error=%d tx-in=%u rx-in=%u rx=%02x,%02x,%02x,%02x,%02x,%02x,%02x,%02x\n",
        c->dma_transfer.completed,(unsigned)bytes,rc,c->platform.spi.last_tx_in,c->platform.spi.last_rx_in,
        rx&&!rc&&bytes>0?rx[0]:0,rx&&!rc&&bytes>1?rx[1]:0,rx&&!rc&&bytes>2?rx[2]:0,rx&&!rc&&bytes>3?rx[3]:0,
        rx&&!rc&&bytes>4?rx[4]:0,rx&&!rc&&bytes>5?rx[5]:0,rx&&!rc&&bytes>6?rx[6]:0,rx&&!rc&&bytes>7?rx[7]:0);
    return rc;
}
static int dma_idle(void *p){
    Context *c=static_cast<Context *>(p);Region &r=c->region[EldenTouchSe];
    if(c->platform.quarantined||r.read(SE_GENI_STATUS)||r.read(SE_GENI_TX_FIFO_STATUS)||r.read(SE_GENI_RX_FIFO_STATUS)||
       r.read(SE_DMA_TX_IRQ_STAT)||r.read(SE_DMA_RX_IRQ_STAT)||r.read(SE_GENI_DMA_MODE_EN)!=1||
       r.read(SE_GSI_EVENT_EN)!=(c->platform.touched_engine?0u:15u))return -16;
    return 0;
}
static int dma_check(void *p,EldenTouchDmaCheck,uint64_t epoch,unsigned sid,uint64_t tx,uint64_t rx,size_t bytes){
    Context *c=static_cast<Context *>(p);
    if(sid!=ELDEN_TOUCH_SE_DMA_SID||tx!=c->route.tx||rx!=c->route.rx||bytes!=c->route.bytes)return -22;
    if(c->fast_mode&&c->streaming&&(c->dma_transfer.completed&63u)!=0u){
        return elden_touch_route_observe_fast(&c->route,epoch);
    }
    if(&elden_smmu_route_read_lock!=nullptr)elden_smmu_route_read_lock();
    int rc=elden_touch_route_observe(&c->route,epoch);
    if(&elden_smmu_route_read_unlock!=nullptr)elden_smmu_route_read_unlock();
    return rc;
}
static int dma_release_proof(void *p,uint64_t epoch){
    Context *c=static_cast<Context *>(p);
    return c->route.detached&&!c->route.claimed&&!c->route.poisoned&&c->route.epoch==epoch&&
        !c->platform.touched_engine&&!c->platform.quarantined?0:-16;
}
static int prepare_dma(Context *c){
    int rc=EldenTouchDmaBuffer::create(&c->dma_memory);if(rc)return rc;
    if(!c->dma_global.map(ELDEN_TOUCH_SMMU_BASE,ELDEN_TOUCH_SMMU_GLOBAL_BYTES)||
       !c->dma_cb0.map(ELDEN_TOUCH_SMMU_BASE+ELDEN_TOUCH_DMA_CB0_OFFSET,4096))return -12;
    EldenTouchRouteIo io={c,
        [](void *p,unsigned off)->uint32_t{Context *x=static_cast<Context *>(p);
            if(off==ELDEN_TOUCH_DMA_CB0_OFFSET)return x->dma_cb0.read(0);
            return x->dma_global.read(off);},
        [](void *p,unsigned off,uint32_t value)->int{
            if(off!=0x800+4*ELDEN_TOUCH_DMA_SLOT&&off!=0xc00+4*ELDEN_TOUCH_DMA_SLOT)return -22;
            static_cast<Context *>(p)->dma_global.write(off,value);return 0;},
        [](void *p,uint64_t epoch)->int{Context *x=static_cast<Context *>(p);
            /* Current frozen profile has no SMMU configuration writers after
             * storage/USB startup. Future clients must share this lease; the
             * full live snapshot also rejects any foreign route changes. */
            if(epoch!=1||!x->dma_mode||x->platform.stage!=2||native_owner_data_status||!elden_init_exec_accepted||
               !__sync_bool_compare_and_swap(&smmu_lease,0u,1u))return -16;
            return 0;},
        [](void *,uint64_t){__atomic_store_n(&smmu_lease,0u,__ATOMIC_RELEASE);},dma_idle};
    if(&elden_smmu_route_read_lock!=nullptr)elden_smmu_route_read_lock();
    rc=elden_touch_route_attach(&c->route,&io,1,c->dma_memory->txPhysical(),c->dma_memory->rxPhysical(),c->dma_memory->span());
    if(&elden_smmu_route_read_unlock!=nullptr)elden_smmu_route_read_unlock();
    log("\nELDEN_TOUCH_DMA attach=%d stage=%u writes=%u held=%u poison=%u slot=7 bank=0 tx=%llx rx=%llx bytes=%u\n",
        rc,c->route.stage,c->route.writes,c->route.claimed,c->route.poisoned,
        (unsigned long long)c->dma_memory->txPhysical(),(unsigned long long)c->dma_memory->rxPhysical(),(unsigned)c->dma_memory->span());
    log("\nELDEN_TOUCH_DMA cb0-sctlr=%08x captured=%u preserved=1\n",c->route.cb0_sctlr,c->route.cb0_seen);
    if(rc)return rc;
    EldenTouchDmaContract contract={};contract.context=c;contract.check=dma_check;contract.sid=ELDEN_TOUCH_SE_DMA_SID;
    rc=c->dma_memory->exportBuffers(&c->platform.spi,&contract,1,c->route.tx,c->route.rx);if(rc)return rc;
    rc=elden_touch_platform_activate_dma(&c->platform);if(rc)return rc;
    return elden_touch_dma_attach(&c->dma_transfer,&c->platform.spi,&contract);
}
static bool same(const elden_nvt_frame &a,const elden_nvt_frame &b){
    if(a.count!=b.count)return false;
    for(unsigned i=0;i<a.count;i++)if(a.contacts[i].id!=b.contacts[i].id||a.contacts[i].x!=b.contacts[i].x||a.contacts[i].y!=b.contacts[i].y)return false;
    return true;
}
static void release_contacts(Context *c){
    if(c->previous.count){
        elden_nvt_frame empty={};int rc=elden_touch_hid_publish(&empty);
        if(rc){__atomic_store_n(&input_release_error,rc,__ATOMIC_RELEASE);log("\nELDEN_TOUCH release-contact error=%d\n",rc);}
        else c->previous=empty;
    }
}
static void survey_smmu(){
    Region global;
    if(!global.map(ELDEN_TOUCH_SMMU_BASE,ELDEN_TOUCH_SMMU_GLOBAL_BYTES)){
        log("\nELDEN_TOUCH_DMA SMMU mapping refused\n");return;
    }
    EldenTouchDmaSurvey observed;
    int rc=elden_touch_dma_survey(&global,
        [](void *p,unsigned off){return static_cast<Region *>(p)->read(off);},
        [](void *,const EldenTouchDmaRoute *r){
            log("\nELDEN_TOUCH_DMA route sid=%x slot=%u smr=%08x s2cr=%08x type=%u bank=%u\n",
                r->sid,r->slot,r->smr,r->s2cr,r->type,r->bank);
            if(r->context_valid)log("\nELDEN_TOUCH_DMA context sid=%x bank=%u cbar=%08x cba2r=%08x\n",
                r->sid,r->bank,r->cbar,r->cba2r);
        },ELDEN_TOUCH_SE_DMA_SID,ELDEN_TOUCH_GPI_DMA_SID,&observed);
    log("\nELDEN_TOUCH_DMA SMMU result=%d cr0=%08x id0=%08x id1=%08x id2=%08x groups=%u\n",
        rc,observed.cr0,observed.id0,observed.id1,observed.id2,observed.groups);
    log("\nELDEN_TOUCH_DMA matches sid=%x count=%u sid=%x count=%u DMA-qualified=0\n",
        ELDEN_TOUCH_SE_DMA_SID,observed.matches[0],ELDEN_TOUCH_GPI_DMA_SID,observed.matches[1]);
    if(!rc){
        int inventory=elden_touch_dma_inventory(&global,
            [](void *p,unsigned off){return static_cast<Region *>(p)->read(off);},&observed,
            [](void *,unsigned i,uint32_t smr,uint32_t s2cr){
                log("\nELDEN_TOUCH_DMA slot=%u smr=%08x s2cr=%08x\n",i,smr,s2cr);
            },
            [](void *,unsigned i,uint32_t cbar,uint32_t cba2r){
                log("\nELDEN_TOUCH_DMA bank=%u cbar=%08x cba2r=%08x\n",i,cbar,cba2r);
            });
        log("\nELDEN_TOUCH_DMA inventory=%d slots=%u banks=%u global-only=1 writes=0\n",
            inventory,observed.groups,observed.id1&255);
    }
}
static void dt2w_signal_waiters(void){
    __atomic_add_fetch(&dt2w_wake_seq,1u,__ATOMIC_ACQ_REL);
    thread_wakeup((event_t)&dt2w_wake_seq);
    const void *irq_ev=elden_wake_native_irq_event();
    if(irq_ev)thread_wakeup((event_t)irq_ev);
}
static int dt2w_irq_gate(void *v,uint64_t owner,uint64_t epoch,int cleanup){
    Context *c=static_cast<Context *>(v);
    if(!c||owner!=kDt2wOwner||epoch!=kDt2wEpoch||!__atomic_load_n(&lease,__ATOMIC_ACQUIRE)||
       c->platform.quarantined||(!cleanup&&c->device.poisoned))return -13;
    if(!cleanup&&(elden_touch_run_state(&run_control)!=EldenTouchRunning||
       !elden_recovery_armed()||native_owner_data_status!=0||!elden_init_exec_accepted))return -125;
    if(c->dma_mode){
        if(c->dma_transfer.active||c->dma_transfer.quarantined||c->route.poisoned||!c->route.attached)return -16;
        if(!cleanup&&dma_idle(c)!=0)return -16;
    }
    return 0;
}
static __attribute__((noinline)) int dt2w_restore(Context *c,const EldenNvtImage *image,
    unsigned total_irqs,unsigned non15_irqs,bool in_deep_sleep){
    if(c->dt2w_irq_acquired){
        (void)elden_wake_native_irq_disarm(kDt2wOwner,kDt2wEpoch);
        uint32_t stale=0;
        (void)elden_wake_native_irq_take(kDt2wOwner,kDt2wEpoch,&stale);
    }
    if(elden_touch_run_state(&run_control)!=EldenTouchRunning)return 0;
    uint64_t t0=mach_absolute_time();
    int rc=elden_nvt_upload(&c->device,image);
    uint64_t dt_ns=0;
    absolutetime_to_nanoseconds(mach_absolute_time()-t0,&dt_ns);
    if(!rc&&(!c->device.ready||c->device.pid!=0x6097||c->device.reset_state<0xa0||c->device.reset_state>0xaf))rc=-19;
    log("\nELDEN_DT2W restore upload=%d pid=%04x rst=%02x ms=%llu irqs=%u non15=%u deep=%u\n",
        rc,c->device.pid,c->device.reset_state,(unsigned long long)(dt_ns/1000000ULL),
        total_irqs,non15_irqs,in_deep_sleep?1u:0u);
    if(rc){
        c->dt2w_latched_off=true;
        log("\nELDEN_DT2W fallback rc=%d stage=restore\n",rc);
        return rc;
    }
    release_contacts(c);
    c->errors=0;
    c->hidWaits=0;
    return 0;
}
static __attribute__((noinline)) int panel_sleep_restore(Context *c,const EldenNvtImage *image){
    if(elden_touch_run_state(&run_control)!=EldenTouchRunning)return 0;
    c->device.last_page=UINT32_MAX;
    uint64_t t0=mach_absolute_time();
    int rc=elden_nvt_upload(&c->device,image);
    uint64_t dt_ns=0;
    absolutetime_to_nanoseconds(mach_absolute_time()-t0,&dt_ns);
    log("\nELDEN_TOUCH panel-sleep restore upload=%d pid=%04x rst=%02x ms=%llu frames=%u\n",
        rc,c->device.pid,c->device.reset_state,(unsigned long long)(dt_ns/1000000ULL),c->frames);
    release_contacts(c);
    c->errors=0;
    c->hidWaits=0;
    return rc;
}
static uint64_t dt2w_now_ms(void){
    uint64_t ns=0;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);return ns/1000000ULL;
}
static unsigned dt2w_abs_diff(uint32_t a,uint32_t b){return a>=b?(a-b):(b-a);}
static unsigned dt2w_drain_latched_irq(Context *c){
    unsigned drained=0u;
    for(unsigned i=0;i<4u&&(c->region[EldenTouchIrq].read(4)&1u)==0u;++i){
        if(elden_nvt_points(&c->device,c->dt2w_packet)!=0)break;
        drained++;
    }
    return drained;
}
static __attribute__((noinline)) int dt2w_sleep_cycle(Context *c,const EldenNvtImage *image,
    unsigned dt2w_mode,unsigned dt2w_fix,unsigned fb_rot,bool panel_asleep,uint32_t off_gen){
    release_contacts(c);
    if(!c->dt2w_irq_acquired){
        int arc=elden_wake_native_irq_acquire(kDt2wOwner,kDt2wEpoch,c,dt2w_irq_gate);
        if(arc){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=acquire\n",arc);
            return 0;
        }
        c->dt2w_irq_acquired=true;
    }
    const bool use_active_irq=(dt2w_fix==1u&&!panel_asleep);
    int rc=0;
    if(!use_active_irq){
        c->device.last_page=UINT32_MAX;
        rc=elden_nvt_low_power_command(&c->device,true);
        if(rc){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=wkg-cmd\n",rc);
            return 0;
        }
        IOSleep(kDt2wSettleMs);
        if(elden_touch_run_state(&run_control)!=EldenTouchRunning||
           ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)==0u)){
            return dt2w_restore(c,image,0u,0u,false);
        }
    }
    unsigned drained=0u;
    if(dt2w_fix!=0u)drained=dt2w_drain_latched_irq(c);
    uint32_t stale=0;
    (void)elden_wake_native_irq_take(kDt2wOwner,kDt2wEpoch,&stale);
    rc=elden_wake_native_irq_arm(kDt2wOwner,kDt2wEpoch);
    if(rc){
        c->dt2w_latched_off=true;
        log("\nELDEN_DT2W fallback rc=%d stage=arm\n",rc);
        return use_active_irq?0:dt2w_restore(c,image,0u,0u,false);
    }
    if(dt2w_fix!=0u){
        log("\nELDEN_DT2W enter path=%s fix=%u gen=%u irq652=armed mode=%u gpio162=%u tlmm=%x drained=%u panel_asleep=%u\n",
            use_active_irq?"active-irq":"wkg-0x13",dt2w_fix,off_gen,dt2w_mode,
            c->region[EldenTouchIrq].read(4)&1u,c->region[EldenTouchIrq].read(0),drained,panel_asleep?1u:0u);
    }else{
        log("\nELDEN_DT2W enter wkg=0x13 gen=%u irq652=armed mode=%u\n",off_gen,dt2w_mode);
    }
    bool in_deep_sleep=false,wake_sent=false;
    unsigned total_irqs=0u,non15_irqs=0u;
    bool tap_down=false,tap_invalid=false,have_first_tap=false;
    uint64_t tap_down_ms=0ULL,first_tap_ms=0ULL;
    uint32_t tap_down_x=0u,tap_down_y=0u,first_tap_x=0u,first_tap_y=0u;
    while(elden_touch_run_state(&run_control)==EldenTouchRunning&&
          ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)!=0u)){
        const void *irq_ev=(!in_deep_sleep&&!wake_sent)?elden_wake_native_irq_event():nullptr;
        event_t wait_ev=(event_t)(irq_ev?irq_ev:&dt2w_wake_seq);
        uint32_t seq_before=__atomic_load_n(&dt2w_wake_seq,__ATOMIC_ACQUIRE);
        assert_wait(wait_ev,THREAD_UNINT);
        int pend=irq_ev?elden_wake_native_irq_pending(kDt2wOwner,kDt2wEpoch):0;
        if(pend!=0||
           elden_touch_run_state(&run_control)!=EldenTouchRunning||
           ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)==0u)||
           __atomic_load_n(&dt2w_wake_seq,__ATOMIC_ACQUIRE)!=seq_before){
            clear_wait(current_thread(),THREAD_AWAKENED);
        }else{
            thread_block(THREAD_CONTINUE_NULL);
        }
        if(elden_touch_run_state(&run_control)!=EldenTouchRunning||
           ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)==0u))break;
        if(in_deep_sleep||wake_sent)continue;
        if(pend<0){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=pending\n",pend);
            break;
        }
        uint32_t events=0u;
        rc=elden_wake_native_irq_take(kDt2wOwner,kDt2wEpoch,&events);
        if(rc){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=take\n",rc);
            break;
        }
        if(!events)continue;
        total_irqs++;
        rc=elden_wake_native_irq_disarm(kDt2wOwner,kDt2wEpoch);
        if(rc){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=disarm\n",rc);
            break;
        }
        rc=elden_nvt_points(&c->device,c->dt2w_packet);
        if(rc){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=points\n",rc);
            break;
        }
        bool double_tap_hit=false;
        EldenWakeGesture g={};
        int grc=0;
        if(use_active_irq){
            bool points_err=false;
            auto process_active_frame=[&](uint64_t ts_ms)->void{
                elden_nvt_frame df={};
                int dec=elden_nvt_decode_rotated(c->dt2w_packet,sizeof(c->dt2w_packet),ELDEN_TOUCH_RAW_MAX_X,ELDEN_TOUCH_RAW_MAX_Y,fb_rot,&df);
                if(dec!=0){
                    non15_irqs++;
                    if(tap_down)tap_invalid=true;
                    return;
                }
                if(df.count==1u){
                    const uint32_t rx=df.contacts[0].raw_x,ry=df.contacts[0].raw_y;
                    if(!tap_down){tap_down=true;tap_invalid=false;tap_down_ms=ts_ms;tap_down_x=rx;tap_down_y=ry;}
                    else if(dt2w_abs_diff(rx,tap_down_x)>kDt2wActiveTapSlopRaw||dt2w_abs_diff(ry,tap_down_y)>kDt2wActiveTapSlopRaw){tap_invalid=true;}
                }else if(df.count>1u){
                    if(!tap_down){tap_down=true;tap_down_ms=ts_ms;}
                    tap_invalid=true;
                }else if(tap_down){
                    const uint64_t dur=ts_ms>=tap_down_ms?(ts_ms-tap_down_ms):0ULL;
                    if(!tap_invalid&&dur<=kDt2wActiveTapPressMaxMs){
                        if(have_first_tap&&(tap_down_ms>=first_tap_ms&&(tap_down_ms-first_tap_ms)<=kDt2wActiveDoubleTapWindowMs)&&
                           dt2w_abs_diff(tap_down_x,first_tap_x)<=kDt2wActiveTapSlopRaw&&
                           dt2w_abs_diff(tap_down_y,first_tap_y)<=kDt2wActiveTapSlopRaw){
                            double_tap_hit=true;have_first_tap=false;
                        }else{
                            have_first_tap=true;first_tap_ms=ts_ms;first_tap_x=tap_down_x;first_tap_y=tap_down_y;
                        }
                    }else{
                        have_first_tap=false;
                        non15_irqs++;
                    }
                    tap_down=false;tap_invalid=false;
                }
            };
            process_active_frame(dt2w_now_ms());
            while(tap_down&&non15_irqs<kDt2wPocketStormLimit&&
                  elden_touch_run_state(&run_control)==EldenTouchRunning&&
                  ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)!=0u)){
                const uint64_t poll_ms=dt2w_now_ms();
                if(poll_ms>=tap_down_ms&&(poll_ms-tap_down_ms)>kDt2wActiveTapPressMaxMs+100ULL){
                    tap_down=false;tap_invalid=false;have_first_tap=false;non15_irqs++;
                    break;
                }
                IOSleep(4);
                if(elden_touch_run_state(&run_control)!=EldenTouchRunning||
                   ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)==0u))break;
                rc=elden_nvt_points(&c->device,c->dt2w_packet);
                if(rc){
                    c->dt2w_latched_off=true;
                    log("\nELDEN_DT2W fallback rc=%d stage=points\n",rc);
                    points_err=true;
                    break;
                }
                process_active_frame(dt2w_now_ms());
            }
            if(points_err)break;
            if(tap_down){tap_down=false;tap_invalid=false;}
            if(double_tap_hit){
                log("\nELDEN_DT2W active-irq double-tap raw=%u,%u gen=%u irqs=%u mode=%u\n",
                    tap_down_x,tap_down_y,off_gen,total_irqs,dt2w_mode);
                if(dt2w_mode==1u){
                    int wrc=(&elden_hid_request_wake_only)?elden_hid_request_wake_only(off_gen):-19;
                    log("\nELDEN_DT2W wake-request rc=%d gen=%u\n",wrc,off_gen);
                    if(wrc==0){wake_sent=true;continue;}
                }else{
                    log("\nELDEN_DT2W diag-hit active-irq gen=%u irqs=%u non15=%u no-wake=1\n",off_gen,total_irqs,non15_irqs);
                }
            }else if(non15_irqs>=kDt2wPocketStormLimit){
                log("\nELDEN_DT2W pocket-storm non15=%u -> deep-sleep 0x11 gen=%u\n",non15_irqs,off_gen);
                c->device.last_page=UINT32_MAX;
                int drc=elden_nvt_low_power_command(&c->device,false);
                if(drc){c->dt2w_latched_off=true;log("\nELDEN_DT2W fallback rc=%d stage=deep-sleep\n",drc);break;}
                in_deep_sleep=true;continue;
            }
        }else if((grc=elden_wake_gesture(c->dt2w_packet,sizeof(c->dt2w_packet),1,&g))==EldenWakeDoubleTap){
            log("\nELDEN_DT2W gesture id=%u raw=%u key=%u gen=%u mode=%u\n",
                g.id,g.raw_id,g.linux_key,off_gen,dt2w_mode);
            if(dt2w_mode==1u){
                int wrc=(&elden_hid_request_wake_only)?elden_hid_request_wake_only(off_gen):-19;
                log("\nELDEN_DT2W wake-request rc=%d gen=%u\n",wrc,off_gen);
                if(wrc==0){wake_sent=true;continue;}
            }else{
                log("\nELDEN_DT2W diag-hit id=15 raw=%u gen=%u irqs=%u non15=%u no-wake=1\n",
                    g.raw_id,off_gen,total_irqs,non15_irqs);
            }
        }else{
            non15_irqs++;
            if(dt2w_mode==2u){
                log("\nELDEN_DT2W diag-non15 grc=%d raw=%u p2=%u p3=%u count=%u/%u\n",
                    grc,(unsigned)(c->dt2w_packet[1]>>3),(unsigned)c->dt2w_packet[2],
                    (unsigned)c->dt2w_packet[3],non15_irqs,kDt2wPocketStormLimit);
            }
            if(non15_irqs>=kDt2wPocketStormLimit){
                log("\nELDEN_DT2W pocket-storm non15=%u -> deep-sleep 0x11 gen=%u\n",
                    non15_irqs,off_gen);
                c->device.last_page=UINT32_MAX;
                int drc=elden_nvt_low_power_command(&c->device,false);
                if(drc){
                    c->dt2w_latched_off=true;
                    log("\nELDEN_DT2W fallback rc=%d stage=deep-sleep\n",drc);
                    break;
                }
                in_deep_sleep=true;
                continue;
            }
        }
        if(elden_touch_run_state(&run_control)!=EldenTouchRunning||
           ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)==0u))break;
        rc=elden_wake_native_irq_arm(kDt2wOwner,kDt2wEpoch);
        if(rc){
            c->dt2w_latched_off=true;
            log("\nELDEN_DT2W fallback rc=%d stage=rearm\n",rc);
            break;
        }
    }
    if(use_active_irq&&!in_deep_sleep){
        (void)elden_wake_native_irq_disarm(kDt2wOwner,kDt2wEpoch);
        release_contacts(c);
        c->errors=0;c->hidWaits=0;
        log("\nELDEN_DT2W restore path=active-irq upload=0 ms=0 irqs=%u non15=%u deep=0\n",total_irqs,non15_irqs);
        return 0;
    }
    return dt2w_restore(c,image,total_irqs,non15_irqs,in_deep_sleep);
}
static void finish(Context *c,int error){
    if(c->dt2w_irq_acquired){
        int irq_rc=elden_wake_native_irq_stop(kDt2wOwner,kDt2wEpoch);
        log("\nELDEN_DT2W irq-stop rc=%d\n",irq_rc);
        c->dt2w_irq_acquired=false;
    }
    release_contacts(c);
    if(c->dma_mode){
        if(c->route.poisoned||c->dma_transfer.quarantined)c->platform.quarantined=true;
        if(c->route.attached&&!c->platform.quarantined){
            int route_rc=elden_touch_route_detach(&c->route,c->route.epoch);
            if(route_rc)c->platform.quarantined=true;
            log("\nELDEN_TOUCH_DMA detach=%d stage=%u writes=%u poison=%u\n",route_rc,c->route.stage,c->route.writes,c->route.poisoned);
        }
    }
    int released=elden_touch_platform_release(&c->platform);
    if(!released&&c->dma_memory){
        released=EldenTouchDmaBuffer::destroy(&c->dma_memory,c,dma_release_proof);
        log("\nELDEN_TOUCH_DMA memory-release=%d\n",released);
    }
    log("\nELDEN_TOUCH stop error=%d protocol-stage=%u platform-stage=%u released=%d quarantine=%u reports=%u invalid=%u\n",
        error,c->device.stage,c->platform.stage,released,c->platform.quarantined,c->reports,c->invalid);
    if(released==0){delete c;__atomic_store_n(&lease,0u,__ATOMIC_RELEASE);}
    // Uncertain transport retains maps/clock/pin ownership until full reset.
}
static void run(unsigned mode){
    if(elden_touch_run_state(&run_control)!=EldenTouchRunning)return;
    EldenNvtImage image={};int error=elden_nvt_image(&image,elden_nvt_firmware,sizeof(elden_nvt_firmware));
    if(error){log("\nELDEN_TOUCH refused firmware-preflight=%d hardware-writes=0\n",error);return;}
    if(!__sync_bool_compare_and_swap(&lease,0,1)){log("\nELDEN_TOUCH refused owner busy\n");return;}
    Context *c=new Context;
    if(!c){__atomic_store_n(&lease,0u,__ATOMIC_RELEASE);log("\nELDEN_TOUCH refused allocation\n");return;}
    if(!c->map()){delete c;__atomic_store_n(&lease,0u,__ATOMIC_RELEASE);log("\nELDEN_TOUCH refused mapping\n");return;}
    c->dma_mode=mode>=5;
    unsigned fast_arg=0;PE_parse_boot_argn("elden-touch-fast",&fast_arg,sizeof(fast_arg));
    c->fast_mode=(fast_arg==1);
    c->device.fast_page=c->fast_mode;
    c->platform.io={c,read,write,delay};c->platform.survey_only=mode>=4;
    error=elden_touch_platform_acquire(&c->platform);
    log("\nELDEN_TOUCH platform=%d stage=%u protocol=%u fifo-disabled=%u width=%u depth=%u mode=%u dma=0 source=TCXO spi-max=9600000\n",
        error,c->platform.stage,c->platform.spi.info.protocol,c->platform.spi.info.fifo_disabled,
        c->platform.spi.info.fifo_width_bits,c->platform.spi.info.tx_fifo_depth,mode);
    log("\nELDEN_TOUCH entry status=%x gsi=%x dma=%x tx=%x rx=%x mirq=%x sirq=%x dma-tx=%x dma-rx=%x tx-in=%x rx-in=%x\n",
        c->platform.spi.info.geni_status,c->platform.entry_gsi,c->platform.entry_dma,c->platform.entry_tx,c->platform.entry_rx,
        c->platform.entry_m_irq,c->platform.entry_s_irq,c->platform.entry_dma_tx_status,c->platform.entry_dma_rx_status,
        c->platform.entry_dma_tx_in,c->platform.entry_dma_rx_in);
    if(mode==4){
        if(!c->platform.quarantined)survey_smmu();
        finish(c,error);return;
    }
    if(error){finish(c,error);return;}
    if(mode>=5){
        error=prepare_dma(c);
        log("\nELDEN_TOUCH_DMA prepared=%d platform-stage=%u word=%u\n",error,c->platform.stage,c->platform.spi.cur_bpw);
        if(error){finish(c,error);return;}
    }
    c->device.context=c;c->device.transfer=transfer;c->device.delay_us=delay;
    c->device.tx=c->tx;c->device.rx=c->rx;c->device.tx_bytes=sizeof(c->tx);c->device.rx_bytes=sizeof(c->rx);
    if(mode==1||mode==5){
        error=elden_nvt_identify(&c->device,false);
        if(!error)error=elden_nvt_firmware_info(&c->device);
    }else error=elden_nvt_upload(&c->device,&image);
    log("\nELDEN_TOUCH chip=%d trim=%02x,%02x,%02x,%02x,%02x,%02x pid=%04x fw=%02x cascade=%u stage=%u\n",
        error,c->device.trim[0],c->device.trim[1],c->device.trim[2],c->device.trim[3],c->device.trim[4],c->device.trim[5],
        c->device.pid,c->device.firmware_version,c->device.cascade,c->device.stage);
    if(error||(mode!=3&&mode!=7)){finish(c,error);return;}
    for(unsigned n=0;n<12000&&!elden_touch_hid_ready()&&elden_touch_run_state(&run_control)==EldenTouchRunning;n++)IOSleep(10);
    if(elden_touch_run_state(&run_control)!=EldenTouchRunning){finish(c,0);return;}
    if(!elden_touch_hid_ready()){finish(c,-19);return;}
    unsigned fb_rot=0;
    if(!PE_parse_boot_argn("sheng-fb-rotate",&fb_rot,sizeof(fb_rot)))PE_parse_boot_argn("sfr",&fb_rot,sizeof(fb_rot));
    if(fb_rot!=1&&fb_rot!=3)fb_rot=0;
    unsigned touch_backoff=1,dt2w_mode=0,dt2w_fix=0;
    PE_parse_boot_argn("elden-touch-backoff",&touch_backoff,sizeof(touch_backoff));
    PE_parse_boot_argn("elden-dt2w",&dt2w_mode,sizeof(dt2w_mode));
    PE_parse_boot_argn("elden-dt2w-fix",&dt2w_fix,sizeof(dt2w_fix));
    if(dt2w_mode>2u)dt2w_mode=0u;
    if(dt2w_fix>2u)dt2w_fix=0u;
    log("\nELDEN_TOUCH real-input start gpio-irq=162 poll-ms=%u fast=%u backoff=%u dt2w=%u dt2w-fix=%u raw-max=19040,30400 normalized-max=32767 rotate=%u no-panel-reset=1\n",
        c->fast_mode?1u:8u,(unsigned)c->fast_mode,touch_backoff?1u:0u,dt2w_mode,dt2w_fix,fb_rot);
    c->streaming=true;
    uint32_t idle_polls=0,last_irq=c->region[EldenTouchIrq].read(4)&1u;
    uint32_t screen_off_ms=0;uint64_t dt2w_off_start_ms=0ULL;bool screen_backed_off=false;
    bool panel_sleep_paused=false;
    unsigned panel_wake_grace=0;
    auto panel_is_asleep=[]()->bool{
        if(&elden_dpu_panel_scanout_stopped!=nullptr&&
           __atomic_load_n(&elden_dpu_panel_scanout_stopped,__ATOMIC_ACQUIRE)!=0u)return true;
        if(&elden_dpu_panel_sleep_in!=nullptr&&
           __atomic_load_n(&elden_dpu_panel_sleep_in,__ATOMIC_ACQUIRE)!=0u)return true;
        return false;
    };
    while(elden_touch_run_state(&run_control)==EldenTouchRunning){
        if(panel_is_asleep()){
            if(dt2w_fix!=0u&&dt2w_mode!=0u&&!c->dt2w_latched_off&&(&elden_screen_off_state!=nullptr)){
                uint32_t off_gen=__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE);
                if((off_gen&1u)!=0u){
                    int drc=dt2w_sleep_cycle(c,&image,dt2w_mode,dt2w_fix,fb_rot,true,off_gen);
                    screen_off_ms=0;
                    if(drc){finish(c,drc);return;}
                    continue;
                }
            }
            if(!panel_sleep_paused){
                release_contacts(c);
                panel_sleep_paused=true;
                log("\nELDEN_TOUCH panel-sleep pause frames=%u\n",c->frames);
            }
            IOSleep(50);
            continue;
        }
        if(panel_sleep_paused){
            panel_sleep_paused=false;
            c->errors=0;
            panel_wake_grace=10u;
            log("\nELDEN_TOUCH panel-sleep resume frames=%u\n",c->frames);
            IOSleep(20);
            int prc=panel_sleep_restore(c,&image);
            if(prc){
                log("\nELDEN_TOUCH panel-sleep restore-warn=%d\n",prc);
            }
        }
        uint8_t packet[ELDEN_NVT_POINT_BYTES];elden_nvt_frame frame={};
        error=elden_nvt_points(&c->device,packet);
        if(error){finish(c,error);return;}
        error=elden_nvt_decode_rotated(packet,sizeof(packet),ELDEN_TOUCH_RAW_MAX_X,ELDEN_TOUCH_RAW_MAX_Y,fb_rot,&frame);
        if(c->frames+c->invalid<2||error){
            char raw[180];unsigned at=(unsigned)snprintf(raw,sizeof(raw),"\nELDEN_TOUCH_PACKET first66=");
            for(unsigned i=0;i<66;i++)at+=(unsigned)snprintf(raw+at,sizeof(raw)-at,"%02x",packet[i]);
            snprintf(raw+at,sizeof(raw)-at,"\n");log("%s",raw);
        }
        if(error){
            if(panel_is_asleep()||panel_wake_grace>0u){
                if(panel_wake_grace>0u)panel_wake_grace--;
                release_contacts(c);
                IOSleep(10);
                continue;
            }
            c->invalid++;c->errors++;release_contacts(c);
            log("\nELDEN_TOUCH bad-frame=%d consecutive=%u\n",error,c->errors);
            if(c->errors>=3){finish(c,error);return;}
        }else{
            panel_wake_grace=0;
            c->errors=0;c->frames++;
            if(c->frames<=2||c->frames%256==0)log("\nELDEN_TOUCH frames=%u reports=%u contacts=%u hid=%u irq=%u ready=%u edge=%u,%u,%u,%u\n",
                c->frames,c->reports,frame.count,native_touch_hid_reports,c->region[EldenTouchIrq].read(4)&1,elden_touch_hid_ready(),
                native_touch_edge_stats[0],native_touch_edge_stats[1],native_touch_edge_stats[2],native_touch_edge_stats[3]);
            if(!same(frame,c->previous)){
                error=elden_touch_hid_publish(&frame);
                if(error){
                    const elden_nvt_contact &p=frame.contacts[0];
                    if(!c->hidWaits||c->hidWaits%128==0)log("\nELDEN_TOUCH publish-error=%d contacts=%u first-id=%u raw=%u,%u normalized=%u,%u\n",
                            error,frame.count,p.id,p.raw_x,p.raw_y,p.x,p.y);
                    // These codes reject before updating or sending a report.
                    // Driver matching may briefly disappear during startup;
                    // keep sampling and publish the latest frame when ready.
                    if(error==-1002||error==-1003||error==-1004||(error<=-1011&&error>=-1013)){
                        c->hidWaits++;IOSleep(8);continue;
                    }
                    finish(c,error);return;
                }
                c->hidWaits=0;
                bool countChanged=frame.count!=c->previous.count;
                c->previous=frame;c->reports++;
                if(c->reports<=10||countChanged||c->reports%32==0){
                    const elden_nvt_contact &p=frame.contacts[0];
                    log("\nELDEN_TOUCH reports=%u contacts=%u hid=%u id=%u raw=%u,%u normalized=%u,%u\n",
                        c->reports,frame.count,native_touch_hid_reports,p.id,p.raw_x,p.raw_y,p.x,p.y);
                }
            }
        }
        // Periodic report reads also cover short IRQ pulses. No missing IRQ
        // is treated as a lift; a valid empty frame or explicit error releases.
        bool scr_off=(touch_backoff!=0)&&(&elden_screen_off_state!=nullptr)&&
            ((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)!=0u);
        if(scr_off){
            if(dt2w_mode!=0u&&!c->dt2w_latched_off){
                const uint64_t now_ms=dt2w_now_ms();
                if(dt2w_off_start_ms==0ULL)dt2w_off_start_ms=now_ms;
                if(now_ms>=dt2w_off_start_ms&&(now_ms-dt2w_off_start_ms)<kDt2wEnterDelayMs){
                    IOSleep(10);
                }else{
                    uint32_t off_gen=__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE);
                    if((off_gen&1u)!=0u){
                        int drc=dt2w_sleep_cycle(c,&image,dt2w_mode,dt2w_fix,fb_rot,false,off_gen);
                        dt2w_off_start_ms=0ULL;
                        screen_off_ms=0;
                        if(drc){finish(c,drc);return;}
                    }
                }
                continue;
            }
            if(screen_off_ms<500u){
                screen_off_ms+=c->fast_mode?1u:8u;
                IOSleep(c->fast_mode?1u:8u);
            }else{
                if(!screen_backed_off){
                    release_contacts(c);
                    screen_backed_off=true;
                    log("\nELDEN_TOUCH screen-off backoff=200ms frames=%u\n",c->frames);
                }
                for(unsigned chunk=0;chunk<4u;++chunk){
                    if(elden_touch_run_state(&run_control)!=EldenTouchRunning)break;
                    if((__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u)==0u)break;
                    IOSleep(50);
                }
            }
            continue;
        }
        if(screen_backed_off){screen_backed_off=false;log("\nELDEN_TOUCH screen-on resume=%ums frames=%u\n",c->fast_mode?1u:8u,c->frames);}
        screen_off_ms=0;dt2w_off_start_ms=0ULL;
        if(c->fast_mode){
            const bool pen_active=(packet[66]!=0u);
            uint32_t irq=c->region[EldenTouchIrq].read(4)&1u;
            if(frame.count>0||pen_active||irq==0u||irq!=last_irq){
                idle_polls=0;IOSleep(1);
            }else{
                if(idle_polls<4u){idle_polls++;IOSleep(2);}
                else if(idle_polls<12u){idle_polls++;IOSleep(4);}
                else{IOSleep(8);}
            }
            last_irq=irq;
        }else{
            IOSleep(8);
        }
    }
    log("\nELDEN_TOUCH stopping frames=%u reports=%u\n",c->frames,c->reports);
    finish(c,0);
}
static void worker(void *argument,wait_result_t){
    if(elden_touch_run_enter(&run_control)){
        for(unsigned n=0;n<12000&&elden_touch_run_state(&run_control)==EldenTouchRunning&&
            (!elden_recovery_armed()||native_owner_data_status!=0||!elden_init_exec_accepted);n++)IOSleep(10);
        if(elden_touch_run_state(&run_control)==EldenTouchRunning&&elden_recovery_armed()&&native_owner_data_status==0&&elden_init_exec_accepted)run((unsigned)(uintptr_t)argument);
        else log("\nELDEN_TOUCH skipped: stopped or baseline not ready\n");
    }
    elden_touch_run_complete(&run_control,__atomic_load_n(&lease,__ATOMIC_ACQUIRE)||__atomic_load_n(&input_release_error,__ATOMIC_ACQUIRE));
    thread_terminate(current_thread());
}
}
extern "C" void elden_touch_runtime_start(void){
    unsigned mode=0;PE_parse_boot_argn("elden-touch",&mode,sizeof(mode));
    if(!mode||mode>7||!elden_touch_run_queue(&run_control))return;
    thread_t thread=nullptr;
    if(kernel_thread_start(worker,(void *)(uintptr_t)mode,&thread)==KERN_SUCCESS)thread_deallocate(thread);
    else{elden_touch_run_complete(&run_control,false);log("\nELDEN_TOUCH refused worker allocation\n");}
}
extern "C" void elden_touch_screen_state_changed(void){
    dt2w_signal_waiters();
}
extern "C" int elden_touch_request_stop(void){
    unsigned state=elden_touch_run_request_stop(&run_control);
    dt2w_signal_waiters();
    int hidStopped=elden_hid_request_stop();
    for(unsigned n=0;n<300&&(state==EldenTouchStopping||!hidStopped);n++){
        IOSleep(10);state=elden_touch_run_state(&run_control);hidStopped=elden_hid_stop_ready();
    }
    return state==EldenTouchStopped&&hidStopped?1:0;
}
