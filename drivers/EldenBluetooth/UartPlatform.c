/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Register facts and 1x8 packing from exact TB322FC Linux6f97250e,
 * qcom-geni-se / qcom_geni_serial / gcc-sm8750. Canonical BtGeni is retained
 * for read-only discovery, basic setup and receiver commands.
 */
#include "UartPlatform.h"
#include "EldenBluetoothBoard.h"
#define ROOT_EN 2u
#define ROOT_OFF (1u<<31)
#define UPDATE 1u
#define RATE_MASK 0x371fu
#define PIN_MASK (3u|(15u<<2)|(7u<<6)|(1u<<9))
#define GLOBAL_IRQ 0xe1cu
#define PACK_1X8 0x0fu
#define OTHER_SE_VOTES ((0xffu<<4)&~(1u<<10))
static const uint32_t halts[]={ELDEN_BT_HALT_M_AHB,ELDEN_BT_HALT_S_AHB,
    ELDEN_BT_HALT_CORE,ELDEN_BT_HALT_CORE_2X,ELDEN_BT_HALT_SE6};
static const uint32_t config[]={PB_SE_CGC_CTRL,PB_SE_DMA_GENERAL_CFG,PB_SE_OUTPUT_CTRL,
    PB_SE_FORCE_DEFAULT,PB_SE_GSI_EVENT_EN,PB_SE_DMA_MODE,PB_SE_TX_PACK0,PB_SE_TX_PACK1,
    PB_SE_RX_PACK0,PB_SE_RX_PACK1,PB_SE_BYTE_GRAN,PB_SE_TX_WATERMARK,
    PB_SE_RX_WATERMARK,PB_SE_RFR_WATERMARK,PB_SE_M_IRQ_EN,PB_SE_S_IRQ_EN,
    PB_SE_UART_LOOPBACK,PB_SE_UART_TX_TRANS_CFG,PB_SE_UART_TX_PARITY,
    PB_SE_UART_RX_TRANS_CFG,PB_SE_UART_RX_PARITY,PB_SE_UART_TX_WORD_LEN,
    PB_SE_UART_RX_WORD_LEN,PB_SE_UART_TX_STOP_LEN,PB_SE_UART_RX_STALE,
    PB_SE_UART_MANUAL_RFR,PB_SE_CLK_SEL,PB_SE_M_CLK_CFG,PB_SE_S_CLK_CFG,
    PB_SE_UART_TX_TRANS_LEN,GLOBAL_IRQ};
typedef struct {uint32_t baud,hz;unsigned source,m,n,div;} Rate;
static const Rate rates[]={{115200,7372800,6,384,15625,4},
                          {8000000,128000000,1,16,75,1}};
static uint32_t rd(EldenWcnUart *u,EldenWcnUartSpace space,uint32_t reg){
    return u->io.read(u->io.context,space,reg);
}
static void wr(EldenWcnUart *u,EldenWcnUartSpace space,uint32_t reg,uint32_t value){
    u->io.write(u->io.context,space,reg,value);
}
static int fail(EldenWcnUart *u,int error,bool uncertain){
    u->error=error;u->quarantined|=uncertain;return error;
}
static int live(EldenWcnUart *u){
    if(!u||!u->acquired||u->quarantined)return EldenWcnUartProtocol;
    int rc=u->io.admit(u->io.context,EldenWcnUartLive);
    return rc?fail(u,rc,true):0;
}
static uint32_t se_rd(void *context,uint32_t reg){return rd(context,EldenWcnUartSe,reg);}
static void se_wr(void *context,uint32_t reg,uint32_t value){wr(context,EldenWcnUartSe,reg,value);}
static void delay(void *context,unsigned us){EldenWcnUart *u=context;u->io.delay_us(u->io.context,us);}
static void sleep_ms(void *context,unsigned ms){delay(context,ms*1000u);}
static uint64_t now_ms(void *context){EldenWcnUart *u=context;return u->io.now_us(u->io.context)/1000;}
static int wait_bits(EldenWcnUart *u,EldenWcnUartSpace space,uint32_t reg,uint32_t mask,bool on){
    for(unsigned n=0;n<1000;n++){
        if((rd(u,space,reg)&mask)==(on?mask:0))return 0;
        delay(u,10);
    }
    return fail(u,EldenWcnUartTimeout,true);
}
static int vote(EldenWcnUart *u,bool restore){
    int rc=u->io.gcc_lock(u->io.context,true);if(rc)return fail(u,rc,true);
    uint32_t current=rd(u,EldenWcnUartGcc,ELDEN_BT_GCC_VOTE),mask=ELDEN_BT_GCC_VOTE_MASK;
    if(restore&&(current&OTHER_SE_VOTES))mask&=~0xfu; /* keep a live sibling wrapper */
    uint32_t value=restore?(current&~mask)|(u->vote&mask):current|mask;
    wr(u,EldenWcnUartGcc,ELDEN_BT_GCC_VOTE,value);
    bool good=(rd(u,EldenWcnUartGcc,ELDEN_BT_GCC_VOTE)&mask)==(value&mask);
    int unlocked=u->io.gcc_lock(u->io.context,false);
    if(!good||unlocked)return fail(u,unlocked?unlocked:EldenWcnUartClock,true);
    return 0;
}
static int apply_rate(EldenWcnUart *u,const Rate *r){
    uint32_t parent=u->io.parent_hz(u->io.context,r->source);
    if(!parent||(uint64_t)parent*r->m/r->n!=r->hz)return EldenWcnUartClock;
    uint32_t m=r->m,n=~(r->n-r->m)&65535u,d=~r->n&65535u;
    uint32_t cfg=(r->source<<8)|(2u<<12)|1u;
    uint32_t dfs=rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+0x14);
    if(dfs&1){
        for(unsigned level=0;level<8;level++){
            if((rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+0x1c+4*level)&RATE_MASK)==cfg&&
               (rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+0x5c+4*level)&65535u)==m&&
               (rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+0x9c+4*level)&65535u)==n){
                u->level=level;return 0;
            }
        }
        return EldenWcnUartClock;
    }
    u->rate_changed=true;
    const uint32_t values[]={cfg,m,n,d};
    for(unsigned i=0;i<4;i++){
        uint32_t reg=ELDEN_BT_RCG+4+4*i,mask=i?65535u:RATE_MASK;
        wr(u,EldenWcnUartGcc,reg,(rd(u,EldenWcnUartGcc,reg)&~mask)|(values[i]&mask));
    }
    wr(u,EldenWcnUartGcc,ELDEN_BT_RCG,rd(u,EldenWcnUartGcc,ELDEN_BT_RCG)|UPDATE);
    if(wait_bits(u,EldenWcnUartGcc,ELDEN_BT_RCG,UPDATE,false))return u->error;
    for(unsigned i=0;i<4;i++){
        uint32_t mask=i?65535u:RATE_MASK;
        if((rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+4+4*i)&mask)!=(values[i]&mask))
            return fail(u,EldenWcnUartClock,true);
    }
    u->level=0;return 0;
}
static int stop_rx(EldenWcnUart *u){
    if(!u->engine.rx_running)return 0;
    if(pb_geni_rx_stop(&u->engine)||
       (rd(u,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_S_ACTIVE))
        return fail(u,EldenWcnUartProtocol,true);
    return 0;
}
static void cancel_tx(EldenWcnUart *u);
/* GENI SE DMA registers & Linux/QcaBluetooth@de1b1411 parity helpers */
#define DMA_TX_PTR_L 0xc30u
#define DMA_TX_PTR_H 0xc34u
#define DMA_TX_ATTR 0xc38u
#define DMA_TX_LEN 0xc3cu
#define DMA_TX_IRQ_STAT 0xc40u
#define DMA_TX_IRQ_CLR 0xc44u
#define DMA_TX_IRQ_SET 0xc4cu
#define DMA_TX_IRQ_CLR_EN 0xc50u
#define DMA_TX_LEN_IN 0xc54u
#define DMA_TX_FSM_RST 0xc58u
#define DMA_RX_PTR_L 0xd30u
#define DMA_RX_PTR_H 0xd34u
#define DMA_RX_ATTR 0xd38u
#define DMA_RX_LEN 0xd3cu
#define DMA_RX_IRQ_STAT 0xd40u
#define DMA_RX_IRQ_CLR 0xd44u
#define DMA_RX_IRQ_SET 0xd4cu
#define DMA_RX_IRQ_CLR_EN 0xd50u
#define DMA_RX_LEN_IN 0xd54u
#define DMA_RX_FSM_RST 0xd58u
#define DMA_IF_EN 0x2004u
#define DMA_TX_ATTR_EOT_BUF 1u
#define DMA_UART_PARAM_RFR_OPEN (1u<<7)
#define DMA_IRQ_DONE 1u
#define DMA_IRQ_EOT 2u
#define DMA_IRQ_SBE 4u
#define DMA_IRQ_RESET_DONE 8u
#define DMA_IRQ_RX_LINE_ERR ((1u<<5)|(3u<<7))
#define DMA_PACK_4X8_0 0x4380eu
#define DMA_PACK_4X8_1 0xc3e0eu
#define DMA_RX_STALE_160 160u
#define DMA_RFR_OFF (PB_UART_RFR_MANUAL|PB_UART_RFR_NOT_READY)
static bool dma_valid_cfg(const EldenWcnUartDma *d){
    if(!d||!d->enabled||!d->cache_sync||!d->tx_va||!d->tx_pa||d->tx_size<ELDEN_BT_DMA_TX_SIZE||(d->tx_pa&63u)||d->rx_size<ELDEN_BT_DMA_RX_SIZE)return false;
    for(unsigned i=0;i<ELDEN_BT_DMA_RX_COUNT;i++){
        if(!d->rx_va[i]||!d->rx_pa[i]||(d->rx_pa[i]&63u))return false;
    }
    return true;
}
static void dma_rfr(EldenWcnUart *u,bool ready){
    /* Keep CTS hardware flow enabled; deassert RTS via MANUAL_RFR when paused. */
    wr(u,EldenWcnUartSe,PB_SE_UART_TX_TRANS_CFG,0u);
    wr(u,EldenWcnUartSe,PB_SE_UART_MANUAL_RFR,ready?0u:DMA_RFR_OFF);
}
static int dma_rx_start(EldenWcnUart *u){
    if(!u->engine.ready)return EldenWcnUartProtocol;
    if(u->engine.rx_running)return 0;
    wr(u,EldenWcnUartSe,PB_SE_S_IRQ_CLEAR,0xffffffffu);
    wr(u,EldenWcnUartSe,PB_SE_S_CMD0,PB_UART_START_RX|DMA_UART_PARAM_RFR_OPEN);
    u->engine.rx_running=1;
    return 0;
}
static void dma_rx_arm(EldenWcnUart *u){
    if(!u->dma_active||u->dma_rx_busy||u->dma_rx_ready>=ELDEN_BT_DMA_RX_COUNT)return;
    unsigned i=(u->dma_rx_head+u->dma_rx_ready)%ELDEN_BT_DMA_RX_COUNT;
    u->dma.cache_sync(u->io.context,u->dma.rx_va[i],ELDEN_BT_DMA_RX_SIZE,true,false);
    wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR,0xffffffffu);
    /* de1b1411: use IRQ_EN_SET register */
    wr(u,EldenWcnUartSe,DMA_RX_IRQ_SET,DMA_IRQ_DONE|DMA_IRQ_EOT|DMA_IRQ_SBE);
    wr(u,EldenWcnUartSe,DMA_RX_PTR_L,(uint32_t)u->dma.rx_pa[i]);
    wr(u,EldenWcnUartSe,DMA_RX_PTR_H,(uint32_t)(u->dma.rx_pa[i]>>32));
    wr(u,EldenWcnUartSe,DMA_RX_ATTR,0u);
    u->dma_rx_active=i;u->dma_rx_busy=true;
    wr(u,EldenWcnUartSe,DMA_RX_LEN,ELDEN_BT_DMA_RX_SIZE);
    if(u->rfr_ready)dma_rfr(u,true);
}
static int dma_rx_stop(EldenWcnUart *u){
    if(!u->dma_active)return 0;
    dma_rfr(u,false);
    if(stop_rx(u))return u->error;
    if(u->dma_rx_busy){
        wr(u,EldenWcnUartSe,DMA_RX_IRQ_SET,DMA_IRQ_RESET_DONE);
        wr(u,EldenWcnUartSe,DMA_RX_FSM_RST,1u);
        bool done=false;
        for(unsigned n=0;n<2000;n++){
            if(rd(u,EldenWcnUartSe,DMA_RX_IRQ_STAT)&DMA_IRQ_RESET_DONE){done=true;break;}
            delay(u,10);
        }
        wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR,0xffffffffu);
        if(!done)return fail(u,EldenWcnUartTimeout,true);
        u->dma_rx_busy=false;
    }
    u->dma_rx_head=0;u->dma_rx_ready=0;u->dma_rx_off=0;
    return 0;
}
static void dma_tx_cancel(EldenWcnUart *u){
    cancel_tx(u);
    wr(u,EldenWcnUartSe,DMA_TX_IRQ_SET,DMA_IRQ_RESET_DONE);
    wr(u,EldenWcnUartSe,DMA_TX_FSM_RST,1u);
    for(unsigned n=0;n<2000;n++){
        if(rd(u,EldenWcnUartSe,DMA_TX_IRQ_STAT)&DMA_IRQ_RESET_DONE)break;
        delay(u,10);
    }
    wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR,0xffffffffu);
}
/* stop_rx + DMA helpers defined above */
int elden_wcn_uart_acquire(EldenWcnUart *u){
    if(!u||!u->io.read||!u->io.write||!u->io.now_us||!u->io.delay_us||
       !u->io.admit||!u->io.parent_hz||!u->io.gcc_lock||
       u->acquired||u->quarantined||u->clock_changed)return EldenWcnUartArgument;
    int rc=u->io.admit(u->io.context,EldenWcnUartAcquire);if(rc)return rc;
    /* Qualify both exact parents before the first register write. */
    if(u->io.parent_hz(u->io.context,1)!=600000000||
       u->io.parent_hz(u->io.context,6)!=300000000)return EldenWcnUartClock;
    u->stage=1;u->vote=rd(u,EldenWcnUartGcc,ELDEN_BT_GCC_VOTE);
    for(unsigned i=0;i<5;i++)u->rcg[i]=rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+4*i);
    if(u->rcg[0]&UPDATE)return EldenWcnUartBusy;
    u->clock_changed=true;
    wr(u,EldenWcnUartGcc,ELDEN_BT_RCG,u->rcg[0]|ROOT_EN);
    if(wait_bits(u,EldenWcnUartGcc,ELDEN_BT_RCG,ROOT_OFF,false)||vote(u,false))return u->error;
    for(unsigned i=0;i<5;i++){
        uint32_t value=rd(u,EldenWcnUartGcc,halts[i]);
        if((value&ROOT_OFF)&&!(value&2u)&&wait_bits(u,EldenWcnUartGcc,halts[i],ROOT_OFF,false))return u->error;
    }
    PbGeniIo io={u,se_rd,se_wr,delay,sleep_ms,now_ms};PbGeniInfo info={0};
    rc=pb_geni_probe(&u->engine,&io,&info);u->stage=2;
    unsigned width=(info.param0>>24)&63u,depth=(info.param0>>16)&255u,rx=(info.param1>>16)&255u;
    if(rc||width!=32||depth<16||depth>128||rx<16||rx>128||
       (info.status&(PB_STATUS_M_ACTIVE|PB_STATUS_S_ACTIVE))||
       rd(u,EldenWcnUartSe,PB_SE_GSI_EVENT_EN)||rd(u,EldenWcnUartSe,PB_SE_DMA_MODE)||
       (rd(u,EldenWcnUartSe,PB_SE_TX_FIFO_STATUS)&PB_TX_FIFO_WC)||
       (rd(u,EldenWcnUartSe,PB_SE_RX_FIFO_STATUS)&PB_RX_FIFO_WC))
        return fail(u,rc?rc:EldenWcnUartBusy,false);
    for(unsigned i=0;i<4;i++){
        u->pin[i]=rd(u,EldenWcnUartPins,i*ELDEN_BT_GPIO_STRIDE);
        if(((u->pin[i]>>2)&15u)>ELDEN_BT_GPIO_FUNC)return fail(u,EldenWcnUartBusy,false);
    }
    for(unsigned i=0;i<sizeof(config)/sizeof(config[0]);i++)u->configuration[i]=rd(u,EldenWcnUartSe,config[i]);
    if((rc=apply_rate(u,&rates[0])))return fail(u,rc,u->rate_changed);
    u->pins_changed=true;
    for(unsigned i=0;i<4;i++){
        uint32_t value=(u->pin[i]&~PIN_MASK)|(ELDEN_BT_GPIO_FUNC<<2)|(i<2?1u:3u);
        wr(u,EldenWcnUartPins,i*ELDEN_BT_GPIO_STRIDE,value);
        if((rd(u,EldenWcnUartPins,i*ELDEN_BT_GPIO_STRIDE)&PIN_MASK)!=(value&PIN_MASK))
            return fail(u,EldenWcnUartProtocol,true);
    }
    u->engine_changed=true;wr(u,EldenWcnUartSe,GLOBAL_IRQ,0);
    if(pb_geni_config(&u->engine,rates[0].div,u->level))return fail(u,EldenWcnUartProtocol,true);
    if(dma_valid_cfg(&u->dma)){
        wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR_EN,0xffffffffu);
        wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR_EN,0xffffffffu);
        wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR,0xffffffffu);
        wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR,0xffffffffu);
        wr(u,EldenWcnUartSe,PB_SE_DMA_MODE,1u);
        if((rd(u,EldenWcnUartSe,DMA_IF_EN)&1u)==0u)
            wr(u,EldenWcnUartSe,DMA_IF_EN,rd(u,EldenWcnUartSe,DMA_IF_EN)|1u);
        wr(u,EldenWcnUartSe,PB_SE_S_IRQ_EN,
           rd(u,EldenWcnUartSe,PB_SE_S_IRQ_EN)&~(PB_IRQ_RX_WATERMARK|PB_IRQ_RX_LAST));
        wr(u,EldenWcnUartSe,PB_SE_TX_PACK0,DMA_PACK_4X8_0);wr(u,EldenWcnUartSe,PB_SE_TX_PACK1,DMA_PACK_4X8_1);
        wr(u,EldenWcnUartSe,PB_SE_RX_PACK0,DMA_PACK_4X8_0);wr(u,EldenWcnUartSe,PB_SE_RX_PACK1,DMA_PACK_4X8_1);
        wr(u,EldenWcnUartSe,PB_SE_UART_RX_STALE,DMA_RX_STALE_160);
        if(u->engine.rx_depth>2)wr(u,EldenWcnUartSe,PB_SE_RFR_WATERMARK,u->engine.rx_depth-2u);
        if(rd(u,EldenWcnUartSe,PB_SE_DMA_MODE)!=1u||
           rd(u,EldenWcnUartSe,PB_SE_TX_PACK0)!=DMA_PACK_4X8_0)return fail(u,EldenWcnUartProtocol,true);
        if(dma_rx_start(u))return fail(u,EldenWcnUartProtocol,true);
        u->dma_active=true;u->rfr_ready=true;u->baud=115200;
        dma_rfr(u,true);dma_rx_arm(u);
        u->stage=3;u->acquired=true;return 0;
    }
    /* Stop bit terminates the packing vector after one byte. No FIFO tail
     * padding enters H4 even if the reader asks for a single byte. */
    wr(u,EldenWcnUartSe,PB_SE_TX_PACK0,PACK_1X8);wr(u,EldenWcnUartSe,PB_SE_TX_PACK1,0);
    wr(u,EldenWcnUartSe,PB_SE_RX_PACK0,PACK_1X8);wr(u,EldenWcnUartSe,PB_SE_RX_PACK1,0);
    if(rd(u,EldenWcnUartSe,PB_SE_TX_PACK0)!=PACK_1X8||
       rd(u,EldenWcnUartSe,PB_SE_RX_PACK0)!=PACK_1X8)return fail(u,EldenWcnUartProtocol,true);
    if(pb_geni_rx_start(&u->engine))return fail(u,EldenWcnUartProtocol,true);
    pb_geni_flow(&u->engine,1,1);u->rfr_ready=true;u->baud=115200;
    u->stage=3;u->acquired=true;return 0;
}
int elden_wcn_uart_flow(EldenWcnUart *u,bool ready){
    int rc=live(u);if(rc)return rc;
    if(u->dma_active){dma_rfr(u,ready);u->rfr_ready=ready;return 0;}
    pb_geni_flow(&u->engine,1,ready);u->rfr_ready=ready;return 0;
}
int elden_wcn_uart_baud(EldenWcnUart *u,uint32_t baud){
    int rc=live(u);if(rc)return rc;
    const Rate *rate=NULL;for(unsigned i=0;i<2;i++)if(rates[i].baud==baud)rate=&rates[i];
    if(!rate)return EldenWcnUartArgument;
    if(u->rfr_ready||(rd(u,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_M_ACTIVE)||
       (rd(u,EldenWcnUartSe,PB_SE_RX_FIFO_STATUS)&PB_RX_FIFO_WC))return fail(u,EldenWcnUartBusy,true);
    if(u->dma_active){if(dma_rx_stop(u))return u->error;}
    else if(stop_rx(u))return u->error;
    if((rc=apply_rate(u,rate))||pb_geni_set_clock(&u->engine,rate->div,u->level))
        return fail(u,rc?rc:EldenWcnUartProtocol,true);
    if(u->dma_active){
        if(dma_rx_start(u))return fail(u,EldenWcnUartProtocol,true);
        dma_rx_arm(u);
    }else if(pb_geni_rx_start(&u->engine))return fail(u,EldenWcnUartProtocol,true);
    u->baud=baud;return 0;
}
static void cancel_tx(EldenWcnUart *u){
    const uint32_t requests[]={PB_CMD_CTRL_CANCEL,PB_CMD_CTRL_ABORT};
    const uint32_t flags[]={PB_IRQ_CANCEL,PB_IRQ_ABORT};
    for(unsigned phase=0;phase<2;phase++){
        wr(u,EldenWcnUartSe,PB_SE_M_CMD_CTRL,requests[phase]);
        for(unsigned n=0;n<1000;n++){
            if((rd(u,EldenWcnUartSe,PB_SE_M_IRQ_STATUS)&flags[phase])&&
               !(rd(u,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_M_ACTIVE)){
                wr(u,EldenWcnUartSe,PB_SE_M_IRQ_CLEAR,flags[phase]|PB_IRQ_DONE);return;
            }
            delay(u,10);
        }
    }
}
int elden_wcn_uart_write(EldenWcnUart *u,const uint8_t *data,size_t size,unsigned timeout){
    int rc=live(u);if(rc)return rc;
    if(!data||!size||size>65535||!timeout||timeout>5000)return EldenWcnUartArgument;
    if(rd(u,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_M_ACTIVE)return fail(u,EldenWcnUartBusy,true);
    if(u->dma_active){
        uint64_t start=u->io.now_us(u->io.context);size_t sent=0;
        while(sent<size){
            size_t chunk=size-sent;if(chunk>ELDEN_BT_DMA_TX_SIZE)chunk=ELDEN_BT_DMA_TX_SIZE;
            for(size_t k=0;k<chunk;k++)u->dma.tx_va[k]=data[sent+k];
            u->dma.cache_sync(u->io.context,u->dma.tx_va,chunk,true,true);
            wr(u,EldenWcnUartSe,PB_SE_M_IRQ_CLEAR,0xffffffffu);
            wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR,0xffffffffu);
            wr(u,EldenWcnUartSe,DMA_TX_IRQ_SET,DMA_IRQ_DONE|DMA_IRQ_EOT|DMA_IRQ_SBE);
            wr(u,EldenWcnUartSe,PB_SE_UART_TX_TRANS_LEN,(uint32_t)chunk);
            wr(u,EldenWcnUartSe,PB_SE_M_CMD0,PB_UART_START_TX);
            wr(u,EldenWcnUartSe,DMA_TX_PTR_L,(uint32_t)u->dma.tx_pa);
            wr(u,EldenWcnUartSe,DMA_TX_PTR_H,(uint32_t)(u->dma.tx_pa>>32));
            wr(u,EldenWcnUartSe,DMA_TX_ATTR,DMA_TX_ATTR_EOT_BUF);
            wr(u,EldenWcnUartSe,DMA_TX_LEN,(uint32_t)chunk);
            rc=EldenWcnUartTimeout;
            for(unsigned n=0;n<timeout*40u+1000u;n++){
                uint32_t ti=rd(u,EldenWcnUartSe,DMA_TX_IRQ_STAT);
                uint32_t mi=rd(u,EldenWcnUartSe,PB_SE_M_IRQ_STATUS);
                if((ti&DMA_IRQ_SBE)||(mi&PB_M_IRQ_ERRORS)){u->dma_errors++;rc=EldenWcnUartProtocol;break;}
                if((ti&DMA_IRQ_DONE)&&!(rd(u,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_M_ACTIVE)){
                    wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR,ti);wr(u,EldenWcnUartSe,PB_SE_M_IRQ_CLEAR,mi);
                    u->dma_tx_count++;sent+=chunk;rc=0;break;
                }
                uint64_t now=u->io.now_us(u->io.context);
                if(now<start||now-start>=(uint64_t)timeout*1000u){rc=EldenWcnUartTimeout;break;}
                delay(u,n<4u?5u:25u);
            }
            if(rc){dma_tx_cancel(u);return fail(u,rc,true);}
        }
        u->tx_bytes+=(unsigned)size;return 0;
    }
    wr(u,EldenWcnUartSe,PB_SE_M_IRQ_CLEAR,0xffffffffu);
    wr(u,EldenWcnUartSe,PB_SE_UART_TX_TRANS_LEN,(uint32_t)size);
    wr(u,EldenWcnUartSe,PB_SE_M_CMD0,PB_UART_START_TX);
    uint64_t start=u->io.now_us(u->io.context);size_t sent=0;
    /* Independent poll cap bounds a stopped hardware counter too. */
    for(unsigned n=0;n<timeout*40u+1000u;n++){
        uint32_t irq=rd(u,EldenWcnUartSe,PB_SE_M_IRQ_STATUS);
        uint32_t used=rd(u,EldenWcnUartSe,PB_SE_TX_FIFO_STATUS)&PB_TX_FIFO_WC;
        if((irq&PB_M_IRQ_ERRORS)||used>u->engine.tx_depth){rc=EldenWcnUartProtocol;break;}
        while(used<u->engine.tx_depth&&sent<size){wr(u,EldenWcnUartSe,PB_SE_TX_FIFO,data[sent++]);used++;}
        if(sent==size&&(irq&PB_IRQ_DONE)){
            if(used||(rd(u,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_M_ACTIVE)){rc=EldenWcnUartProtocol;break;}
            wr(u,EldenWcnUartSe,PB_SE_M_IRQ_CLEAR,PB_IRQ_DONE);u->tx_bytes+=(unsigned)size;return 0;
        }
        uint64_t now=u->io.now_us(u->io.context);
        if(now<start||now-start>=(uint64_t)timeout*1000u){rc=EldenWcnUartTimeout;break;}
        delay(u,25);
        rc=EldenWcnUartTimeout;
    }
    cancel_tx(u);return fail(u,rc,true);
}
int elden_wcn_uart_read(EldenWcnUart *u,uint8_t *out,size_t capacity,size_t *bytes){
    int rc=live(u);if(rc)return rc;
    if(!out||!bytes||!capacity||capacity>65535)return EldenWcnUartArgument;
    *bytes=0;
    if(u->dma_active){
        uint32_t si=rd(u,EldenWcnUartSe,PB_SE_S_IRQ_STATUS);
        uint32_t ri=rd(u,EldenWcnUartSe,DMA_RX_IRQ_STAT);
        if(si)wr(u,EldenWcnUartSe,PB_SE_S_IRQ_CLEAR,si);
        if(ri)wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR,ri);
        if((si&PB_S_IRQ_ERRORS)||(ri&DMA_IRQ_SBE)){u->dma_errors++;return fail(u,EldenWcnUartProtocol,true);}
        /* de1b1411: line errors stay non-terminal; drop corrupt chunk and continue RX */
        bool line_err=((si&PB_S_IRQ_GP)!=0u)||((ri&DMA_IRQ_RX_LINE_ERR)!=0u);
        if(line_err)u->dma_line_errors++;
        if(u->dma_rx_busy&&(ri&(DMA_IRQ_DONE|DMA_IRQ_EOT))){
            uint32_t got=rd(u,EldenWcnUartSe,DMA_RX_LEN_IN)&0x00ffffffu;
            u->dma_rx_busy=false;
            if(got>ELDEN_BT_DMA_RX_SIZE){u->dma_errors++;return fail(u,EldenWcnUartProtocol,true);}
            if(got&&!line_err){
                u->dma.cache_sync(u->io.context,u->dma.rx_va[u->dma_rx_active],got,false,false);
                u->dma_rx_len[u->dma_rx_active]=got;
                u->dma_rx_ready++;u->dma_rx_count++;
            }
            dma_rx_arm(u);
        }
        size_t copied=0;
        while(u->dma_rx_ready&&copied<capacity){
            unsigned i=u->dma_rx_head;
            unsigned rem=u->dma_rx_len[i]-u->dma_rx_off;
            size_t take=capacity-copied;if(take>rem)take=rem;
            for(size_t k=0;k<take;k++)out[copied+k]=u->dma.rx_va[i][u->dma_rx_off+k];
            copied+=take;u->dma_rx_off+=(unsigned)take;
            if(u->dma_rx_off>=u->dma_rx_len[i]){
                u->dma_rx_head=(i+1u)%ELDEN_BT_DMA_RX_COUNT;
                u->dma_rx_ready--;u->dma_rx_off=0;
                dma_rx_arm(u);
            }
        }
        *bytes=copied;u->rx_bytes+=(unsigned)copied;return 0;
    }
    uint32_t irq=rd(u,EldenWcnUartSe,PB_SE_S_IRQ_STATUS);
    if(irq&(PB_S_IRQ_ERRORS|PB_S_IRQ_GP))return fail(u,EldenWcnUartProtocol,true);
    uint32_t words=rd(u,EldenWcnUartSe,PB_SE_RX_FIFO_STATUS)&PB_RX_FIFO_WC;
    if(words>u->engine.rx_depth)return fail(u,EldenWcnUartProtocol,true);
    if(words>capacity)words=(uint32_t)capacity;
    for(unsigned i=0;i<words;i++)out[i]=(uint8_t)rd(u,EldenWcnUartSe,PB_SE_RX_FIFO);
    wr(u,EldenWcnUartSe,PB_SE_S_IRQ_CLEAR,irq);
    *bytes=words;u->rx_bytes+=words;return 0;
}
int elden_wcn_uart_release(EldenWcnUart *u){
    if(!u||!u->io.admit||!u->io.read||!u->io.write)return EldenWcnUartArgument;
    int rc=u->io.admit(u->io.context,EldenWcnUartRadioStopped);if(rc)return rc;
    /* Quarantine clears only after this physical owner proves radio reset and
     * every sequencer/FIFO is actually stopped. It is not software retry. */
    if(u->engine_changed){
        if(u->dma_active){
            if(dma_rx_stop(u))return u->error;
            wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR_EN,0xffffffffu);
            wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR_EN,0xffffffffu);
            wr(u,EldenWcnUartSe,DMA_TX_IRQ_CLR,0xffffffffu);
            wr(u,EldenWcnUartSe,DMA_RX_IRQ_CLR,0xffffffffu);
            wr(u,EldenWcnUartSe,PB_SE_DMA_MODE,0u);
            u->dma_active=false;u->rfr_ready=false;
        }else{
            pb_geni_flow(&u->engine,1,0);u->rfr_ready=false;
            if(stop_rx(u))return u->error;
        }
        if((rd(u,EldenWcnUartSe,PB_SE_STATUS)&(PB_STATUS_M_ACTIVE|PB_STATUS_S_ACTIVE))||
           (rd(u,EldenWcnUartSe,PB_SE_TX_FIFO_STATUS)&PB_TX_FIFO_WC))
            return fail(u,EldenWcnUartBusy,true);
        uint32_t words=rd(u,EldenWcnUartSe,PB_SE_RX_FIFO_STATUS)&PB_RX_FIFO_WC;
        if(words>u->engine.rx_depth)return fail(u,EldenWcnUartProtocol,true);
        for(unsigned i=0;i<words;i++){
            uint32_t word=rd(u,EldenWcnUartSe,PB_SE_RX_FIFO);
            if(!u->discarded_rx)u->first_discarded_rx=(uint8_t)word;
            u->discarded_rx++;
        }
        wr(u,EldenWcnUartSe,GLOBAL_IRQ,0);
        wr(u,EldenWcnUartSe,PB_SE_M_IRQ_CLEAR,0xffffffffu);wr(u,EldenWcnUartSe,PB_SE_S_IRQ_CLEAR,0xffffffffu);
        for(unsigned i=0;i<sizeof(config)/sizeof(config[0])-1;i++)wr(u,EldenWcnUartSe,config[i],u->configuration[i]);
        for(unsigned i=0;i<sizeof(config)/sizeof(config[0])-1;i++)
            if(rd(u,EldenWcnUartSe,config[i])!=u->configuration[i])return fail(u,EldenWcnUartProtocol,true);
        wr(u,EldenWcnUartSe,GLOBAL_IRQ,u->configuration[30]);
        if(rd(u,EldenWcnUartSe,GLOBAL_IRQ)!=u->configuration[30])
            return fail(u,EldenWcnUartProtocol,true);
        u->engine_changed=false;
    }
    if(u->pins_changed){
        for(unsigned i=0;i<4;i++){
            uint32_t reg=i*ELDEN_BT_GPIO_STRIDE,live_value=rd(u,EldenWcnUartPins,reg);
            wr(u,EldenWcnUartPins,reg,(live_value&~PIN_MASK)|(u->pin[i]&PIN_MASK));
            if((rd(u,EldenWcnUartPins,reg)&PIN_MASK)!=(u->pin[i]&PIN_MASK))
                return fail(u,EldenWcnUartProtocol,true);
        }
        u->pins_changed=false;
    }
    if(u->rate_changed){
        for(unsigned i=1;i<5;i++){
            uint32_t reg=ELDEN_BT_RCG+4*i,mask=i==1?RATE_MASK:65535u;
            wr(u,EldenWcnUartGcc,reg,(rd(u,EldenWcnUartGcc,reg)&~mask)|(u->rcg[i]&mask));
        }
        wr(u,EldenWcnUartGcc,ELDEN_BT_RCG,rd(u,EldenWcnUartGcc,ELDEN_BT_RCG)|UPDATE);
        if(wait_bits(u,EldenWcnUartGcc,ELDEN_BT_RCG,UPDATE,false))return u->error;
        for(unsigned i=1;i<5;i++){
            uint32_t mask=i==1?RATE_MASK:65535u;
            if((rd(u,EldenWcnUartGcc,ELDEN_BT_RCG+4*i)&mask)!=(u->rcg[i]&mask))
                return fail(u,EldenWcnUartClock,true);
        }
        u->rate_changed=false;
    }
    if(u->clock_changed){
        if(vote(u,true))return u->error;
        uint32_t current=rd(u,EldenWcnUartGcc,ELDEN_BT_RCG);
        wr(u,EldenWcnUartGcc,ELDEN_BT_RCG,(current&~ROOT_EN)|(u->rcg[0]&ROOT_EN));
        if((rd(u,EldenWcnUartGcc,ELDEN_BT_RCG)&ROOT_EN)!=(u->rcg[0]&ROOT_EN))
            return fail(u,EldenWcnUartClock,true);
        u->clock_changed=false;
    }
    u->acquired=false;u->quarantined=false;u->stage=4;return 0;
}
bool elden_wcn_uart_is_idle(const EldenWcnUart *u){
    if(!u||!u->acquired||u->quarantined)return false;
    EldenWcnUart *mu=(EldenWcnUart *)u;
    if(rd(mu,EldenWcnUartSe,PB_SE_STATUS)&PB_STATUS_M_ACTIVE)return false;
    if(u->dma_active){
        if(u->dma_rx_ready!=0u)return false;
        if(rd(mu,EldenWcnUartSe,DMA_TX_IRQ_STAT)&(DMA_IRQ_DONE|DMA_IRQ_EOT))return false;
        if(rd(mu,EldenWcnUartSe,DMA_RX_IRQ_STAT)&(DMA_IRQ_DONE|DMA_IRQ_EOT))return false;
        return true;
    }
    return (rd(mu,EldenWcnUartSe,PB_SE_RX_FIFO_STATUS)&PB_RX_FIFO_WC)==0u;
}
void elden_wcn_uart_ensure_cgc(EldenWcnUart *u){
    if(!u||!u->acquired||u->quarantined)return;
    uint32_t cgc=rd(u,EldenWcnUartSe,PB_SE_CGC_CTRL);
    if((cgc&0x7fu)!=0x7fu)wr(u,EldenWcnUartSe,PB_SE_CGC_CTRL,cgc|0x7fu);
    uint32_t dcfg=rd(u,EldenWcnUartSe,PB_SE_DMA_GENERAL_CFG);
    if((dcfg&0xfu)!=0xfu)wr(u,EldenWcnUartSe,PB_SE_DMA_GENERAL_CFG,dcfg|0xfu);
}
