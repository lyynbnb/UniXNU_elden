/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "DmaRoute.h"
#include "EldenTouchBoard.h"
#include "EldenSmmuCr0Mask.h"
#define SLOT_SMR (0x800u+4*ELDEN_TOUCH_DMA_SLOT)
#define SLOT_S2CR (0xc00u+4*ELDEN_TOUCH_DMA_SLOT)
#define NEW_SMR (0x80000000u|ELDEN_TOUCH_SE_DMA_SID)
extern int elden_smmu_boot_route_seal(void) __attribute__((weak));
extern int elden_smmu_boot_route_expected(uint32_t offset,uint32_t baseline,uint32_t *expected) __attribute__((weak));
extern void IOLog(const char *format,...) __attribute__((weak,format(printf,1,2)));
static uint32_t g_last_mismatch_kind,g_last_mismatch_index,g_last_mismatch_got,g_last_mismatch_want;
static void note_mismatch(uint32_t kind,uint32_t index,uint32_t got,uint32_t want){
    g_last_mismatch_kind=kind;g_last_mismatch_index=index;
    g_last_mismatch_got=got;g_last_mismatch_want=want;
    if(IOLog){
        IOLog("\nELDEN_TOUCH_DMA route-mismatch kind=%s idx=%u got=%08x want=%08x\n",
              kind==1u?"slot_smr":kind==2u?"slot_s2cr":kind==3u?"bank_cbar":"bank_cba2r",
              index,got,want);
    }
}
static int expected_reg(uint32_t offset,uint32_t baseline,uint32_t *want){
    *want=baseline;
    if(elden_smmu_boot_route_expected&&(offset>=0x800u)){
        return elden_smmu_boot_route_expected(offset,baseline,want);
    }
    return 0;
}
static int reject(EldenTouchDmaRouteOwner *p,int error){
    p->error=error;if(p->writes)p->poisoned=true;return error;
}
static bool span(uint64_t a,size_t n,unsigned bits){
    return a&&n&&bits&&bits<64&&a<(UINT64_C(1)<<bits)&&n<=(UINT64_C(1)<<bits)-a;
}
/* 0=boot baseline, 1=owned active route, 2=owned invalid SMR tombstone. */
static int snapshot(EldenTouchDmaRouteOwner *p,unsigned state){
    const EldenTouchRouteIo *io=&p->io;
    if(!elden_smmu_cr0_valid(io->read(io->context,0))||
       io->read(io->context,0x20)!=ELDEN_TOUCH_DMA_ID0||
       io->read(io->context,0x24)!=ELDEN_TOUCH_DMA_ID1||
       io->read(io->context,0x28)!=ELDEN_TOUCH_DMA_ID2)return -95;
    /* Global fault status is observed, never acknowledged or suppressed. */
    if(io->read(io->context,0x48))return -5;
    const uint32_t active[]=ELDEN_TOUCH_DMA_ACTIVE_SMR;
    for(unsigned i=0;i<ELDEN_TOUCH_DMA_SLOTS;i++){
        uint32_t smr=i<7?active[i]:0,s2cr=i<7?i:ELDEN_TOUCH_DMA_UNUSED_S2CR;
        if(state&&i==ELDEN_TOUCH_DMA_SLOT){smr=state==1?NEW_SMR:0;s2cr=ELDEN_TOUCH_DMA_BANK;}
        else if(i!=ELDEN_TOUCH_DMA_SLOT){
            if(expected_reg(0x800u+4u*i,smr,&smr)||expected_reg(0xc00u+4u*i,s2cr,&s2cr))return -16;
        }
        const uint32_t got_smr=io->read(io->context,0x800+4*i);
        if(got_smr!=smr){note_mismatch(1u,i,got_smr,smr);return -16;}
        const uint32_t got_s2cr=io->read(io->context,0xc00+4*i);
        if(got_s2cr!=s2cr){note_mismatch(2u,i,got_s2cr,s2cr);return -16;}
    }
    for(unsigned i=0;i<ELDEN_TOUCH_DMA_BANKS;i++){
        uint32_t want_cbar=(i<7)?0x1f000u:0u;
        uint32_t want_cba2r=(i<7)?1u:0u;
        if(expected_reg(0x1000u+4u*i,want_cbar,&want_cbar)||
           expected_reg(0x1800u+4u*i,want_cba2r,&want_cba2r))return -16;
        const uint32_t got_cbar=io->read(io->context,0x1000+4*i);
        if(got_cbar!=want_cbar){note_mismatch(3u,i,got_cbar,want_cbar);return -16;}
        const uint32_t got_cba2r=io->read(io->context,0x1800+4*i);
        if(got_cba2r!=want_cba2r){note_mismatch(4u,i,got_cba2r,want_cba2r);return -16;}
    }
    /* Translation enable is SCTLR.M, not the entire SCTLR. Stock preserves
     * other control bits (UFS live evidence includes e0). Never rewrite them.
     * Capture the complete value once and require it unchanged thereafter. */
    uint32_t sctlr=io->read(io->context,ELDEN_TOUCH_DMA_CB0_OFFSET);
    if(sctlr==UINT32_MAX||(sctlr&1)){p->cb0_sctlr=sctlr;return -95;}
    if(p->cb0_seen&&sctlr!=p->cb0_sctlr)return -16;
    p->cb0_sctlr=sctlr;p->cb0_seen=true;
    const unsigned widths[]={32,36,40,42,44,48};
    for(unsigned shift=0;shift<=8;shift+=4){
        unsigned code=(ELDEN_TOUCH_DMA_ID2>>shift)&15;
        if(code>=6||!span(p->tx,p->bytes,widths[code])||!span(p->rx,p->bytes,widths[code]))return -22;
    }
    return io->idle(io->context);
}
static int put(EldenTouchDmaRouteOwner *p,unsigned offset,uint32_t value){
    if(offset!=SLOT_SMR&&offset!=SLOT_S2CR)return reject(p,-22);
    ++p->writes;int rc=p->io.write(p->io.context,offset,value);
    if(rc)return reject(p,rc);
    if(p->io.read(p->io.context,offset)!=value)return reject(p,-5);
    return 0;
}
int elden_touch_route_attach(EldenTouchDmaRouteOwner *p,const EldenTouchRouteIo *io,
                            uint64_t epoch,uint64_t tx,uint64_t rx,size_t bytes){
    if(!p||!io||!io->read||!io->write||!io->claim||!io->drop||!io->idle||!epoch||
       !tx||!rx||!bytes||bytes>UINT64_MAX-tx||bytes>UINT64_MAX-rx||
       !(tx+bytes<=rx||rx+bytes<=tx))return -22;
    if(p->attempted||p->claimed||p->attached||p->poisoned)return -16;
    p->io=*io;p->epoch=epoch;p->tx=tx;p->rx=rx;p->bytes=bytes;p->attempted=true;p->stage=1;
    int rc=io->claim(io->context,epoch);if(rc)return reject(p,rc);
    p->claimed=true;rc=elden_smmu_boot_route_seal?elden_smmu_boot_route_seal():0;
    if(!rc)rc=snapshot(p,false);
    if(rc){io->drop(io->context,epoch);p->claimed=false;return reject(p,rc);}
    p->stage=2;
    rc=put(p,SLOT_S2CR,ELDEN_TOUCH_DMA_BANK);if(rc)return rc;
    p->stage=3;rc=put(p,SLOT_SMR,NEW_SMR);if(rc)return rc;
    p->attached=true;p->stage=4;rc=snapshot(p,true);if(rc)return reject(p,rc);
    p->stage=5;p->error=0;return 0;
}
int elden_touch_route_observe(EldenTouchDmaRouteOwner *p,uint64_t epoch){
    if(!p||!p->claimed||!p->attached||p->poisoned||epoch!=p->epoch)return -16;
    int rc=snapshot(p,true);return rc?reject(p,rc):0;
}
int elden_touch_route_observe_fast(EldenTouchDmaRouteOwner *p,uint64_t epoch){
    if(!p||!p->claimed||!p->attached||p->poisoned||epoch!=p->epoch)return -16;
    const EldenTouchRouteIo *io=&p->io;
    if(!elden_smmu_cr0_valid(io->read(io->context,0))||io->read(io->context,0x48)||
       io->read(io->context,SLOT_SMR)!=NEW_SMR||io->read(io->context,SLOT_S2CR)!=ELDEN_TOUCH_DMA_BANK){
        return elden_touch_route_observe(p,epoch);
    }
    uint32_t sctlr=io->read(io->context,ELDEN_TOUCH_DMA_CB0_OFFSET);
    if(sctlr==UINT32_MAX||(sctlr&1)||(p->cb0_seen&&sctlr!=p->cb0_sctlr)){
        return elden_touch_route_observe(p,epoch);
    }
    p->cb0_sctlr=sctlr;p->cb0_seen=true;
    int rc=io->idle(io->context);
    return rc?elden_touch_route_observe(p,epoch):0;
}
int elden_touch_route_detach(EldenTouchDmaRouteOwner *p,uint64_t epoch){
    int rc=elden_touch_route_observe(p,epoch);if(rc)return rc;
    p->stage=6;rc=put(p,SLOT_SMR,0);if(rc)return rc;
    /* v28 hardware: writing the firmware's invalid-slot reset readout
     * 0300006e aborts. After SMR invalidation leave the proven S2CR value0;
     * no stream matches it. Never replay opaque/reserved reset readouts. */
    p->stage=7;rc=snapshot(p,2);if(rc)return reject(p,rc);
    p->attached=false;p->detached=true;p->stage=8;
    p->io.drop(p->io.context,p->epoch);p->claimed=false;p->error=0;return 0;
}
int elden_touch_route_expected(const EldenTouchDmaRouteOwner *p,uint64_t epoch,unsigned off,uint32_t baseline,uint32_t *out){
    if(!p||!out||!epoch)return -22;
    if(off!=SLOT_SMR&&off!=SLOT_S2CR){*out=baseline;return 0;}
    if(!p->attempted){*out=baseline;return 0;}
    if(p->epoch!=epoch||p->poisoned||p->error)return -16;
    if(p->attached&&p->claimed){*out=off==SLOT_SMR?NEW_SMR:ELDEN_TOUCH_DMA_BANK;return 0;}
    if(p->detached&&!p->claimed){*out=off==SLOT_SMR?0:ELDEN_TOUCH_DMA_BANK;return 0;}
    return -16;
}
