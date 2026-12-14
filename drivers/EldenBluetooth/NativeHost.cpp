// SPDX-License-Identifier: BSD-2-Clause-Patent
// Kernel transport adapter, based on pinned canonical PaganiBtHost c888efd3.
// Wire framing/flow/guards remain in canonical PBBridge, with scoped fixes.
#include "NativeHost.h"
#include "RunControl.h"
extern "C" {
#include "BtBridge.h"
#include "BtTlv.h"
#include "BtUtil.h"
}
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <libkern/c++/OSData.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <sys/errno.h>
#include <sys/kern_control.h>
#include <sys/kpi_mbuf.h>
#include <sys/proc.h>
#include <sys/signal.h>
extern "C" {
void elden_usb_log_putc(char);
void psignal(proc_t,int);
int PE_parse_boot_argn(const char *,void *,int);
extern volatile uint32_t elden_screen_off_state __attribute__((weak_import));
int elden_wcn_uart_backend_is_idle(void) __attribute__((weak_import));
void elden_wcn_uart_backend_idle_hint(int enter) __attribute__((weak_import));
extern volatile uint32_t elden_wifi_active_2g_freq_mhz __attribute__((weak_import));
extern volatile uint32_t elden_wifi_coex_eapol_active __attribute__((weak_import));
}
namespace {
constexpr const char *ControlName="com.apple.uart.sk.bluetooth";
constexpr const char *ServiceName="bluetooth";
struct Host{
    PbBridge bridge={};PbBridgeIo callbacks={};EldenWcnStartupIo uart={};
    IOLock *lock=nullptr;kern_ctl_ref control=nullptr;IOService *service=nullptr;
    IORegistryEntry *chosen=nullptr,*product=nullptr;
    OSObject *old_address=nullptr,*old_le=nullptr;
    OSData *address_property=nullptr,*le_property=nullptr;
    proc_t client_proc=nullptr;
    uint32_t kick=0,room=0;bool withdrawing=false;
    uint8_t clk_gate_enabled=0,clk_gated=0;
    uint8_t perf_tune=0,active_poll_ms=4u;
    uint64_t idle_since_ms=0;
    uint32_t gate_enters=0,gate_exits=0,gated_sleeps=0;
    uint32_t consec_drops=0;
};
constexpr uint32_t kEldenBtClkGateDefault=1u; /* Wave 47-P38 default-off (+0 B boot-args); elden-bt-clk-gate=1 opt-in */
constexpr uint64_t kEldenBtClkGateHoldMs=1000ULL;
constexpr unsigned kEldenBtClkGateSleepMs=250u;
static uint32_t bt_read_screen_off(void){
    return (&elden_screen_off_state!=nullptr)
        ?(__atomic_load_n(&elden_screen_off_state,__ATOMIC_ACQUIRE)&1u):0u;
}
static void bt_sync_wifi_coex(Host *h){
    const uint32_t f=(&elden_wifi_active_2g_freq_mhz!=nullptr)
        ?__atomic_load_n(&elden_wifi_active_2g_freq_mhz,__ATOMIC_ACQUIRE):0u;
    const uint32_t e=(&elden_wifi_coex_eapol_active!=nullptr)
        ?(__atomic_load_n(&elden_wifi_coex_eapol_active,__ATOMIC_ACQUIRE)&1u):0u;
    const uint8_t active=(f>=2412u&&f<=2472u)?1u:0u;
    h->bridge.wifi_2g_freq_mhz=active?(uint16_t)f:0u;
    h->bridge.wifi_2g_active=active;
    h->bridge.wifi_eapol_active=(uint8_t)e;
}
static bool bt_uart_is_idle(void){
    return (&elden_wcn_uart_backend_is_idle!=nullptr)?(elden_wcn_uart_backend_is_idle()!=0):false;
}
static void bt_clk_gate_exit(Host *h){
    if(!h->clk_gated)return;
    h->clk_gated=0u;h->idle_since_ms=0ULL;++h->gate_exits;
    if(&elden_wcn_uart_backend_idle_hint!=nullptr)elden_wcn_uart_backend_idle_hint(0);
}
static Host *gEldenBtHost;
static unsigned host_public_state;
static void log(const char *line){for(const char *p=line;*p;p++)elden_usb_log_putc(*p);elden_usb_log_putc('\n');}
static uint64_t now_ms(void *){uint64_t ns;absolutetime_to_nanoseconds(mach_absolute_time(),&ns);return ns/1000000;}
static uint64_t deadline(unsigned ms){uint64_t value;clock_interval_to_deadline(ms,kMillisecondScale,&value);return value;}
static void lock(void *p,int take){Host *h=static_cast<Host *>(p);if(take)IOLockLock(h->lock);else IOLockUnlock(h->lock);}
static int uart_write(void *p,const uint8_t *data,uint32_t bytes,unsigned timeout){
    Host *h=static_cast<Host *>(p);
    if(h->clk_gated)bt_clk_gate_exit(h);
    return h->uart.write(h->uart.context,data,bytes,timeout);
}
static uint32_t uart_read(void *p,uint8_t *data,uint32_t max){
    Host *h=static_cast<Host *>(p);size_t bytes=h->uart.read(h->uart.context,data,max);
    return bytes>max?max+1:(uint32_t)bytes;
}
static int put(void *p,uint32_t unit,const uint8_t *data,uint32_t bytes){
    Host *h=static_cast<Host *>(p);
    errno_t e=ctl_enqueuedata(h->control,unit,const_cast<uint8_t *>(data),bytes,0);
    return !e?0:e==ENOBUFS||e==ENOMEM?1:-1;
}
static void kick(void *p){Host *h=static_cast<Host *>(p);h->kick=1;IOLockWakeup(h->lock,&h->kick,true);}
static void wait_room(void *p,unsigned ms){Host *h=static_cast<Host *>(p);IOLockSleepDeadline(h->lock,&h->room,deadline(ms),THREAD_UNINT);}
static void wake_room(void *p){Host *h=static_cast<Host *>(p);IOLockWakeup(h->lock,&h->room,false);}
static void io_log(void *,const char *line){log(line);}
static errno_t connect(kern_ctl_ref,struct sockaddr_ctl *address,void **info){
    Host *h=gEldenBtHost;if(!h||__atomic_load_n(&h->withdrawing,__ATOMIC_ACQUIRE))return ECONNREFUSED;
    int pid=proc_selfpid();char name[32]={};proc_name(pid,name,sizeof(name));
    if(strcmp(name,"bluetoothd"))return EPERM;
    proc_t proc=proc_find(pid);if(proc==nullptr)return ESRCH;
    IOLockLock(h->lock);
    if(h->client_proc!=nullptr){IOLockUnlock(h->lock);proc_rele(proc);return EBUSY;}
    h->client_proc=proc;h->consec_drops=0;IOLockUnlock(h->lock);
    int rc=pb_bridge_connect(&h->bridge,address->sc_unit,pid);
    if(rc){
        IOLockLock(h->lock);if(h->client_proc==proc)h->client_proc=nullptr;IOLockUnlock(h->lock);
        proc_rele(proc);return rc==PbBridgeBusy?EBUSY:ECONNREFUSED;
    }
    *info=h;return 0;
}
static errno_t disconnect(kern_ctl_ref,u_int32_t unit,void *info){
    Host *h=static_cast<Host *>(info);if(!h)return 0;
    pb_bridge_disconnect(&h->bridge,unit);
    IOLockLock(h->lock);proc_t p=h->client_proc;h->client_proc=nullptr;h->consec_drops=0;IOLockUnlock(h->lock);
    if(p!=nullptr)proc_rele(p);return 0;
}
static errno_t send(kern_ctl_ref,u_int32_t unit,void *info,mbuf_t chain,int){
    Host *h=static_cast<Host *>(info);
    if(!h||h!=gEldenBtHost){mbuf_freem(chain);return ENOTCONN;}
    IOLockLock(h->lock);uint32_t dropped=h->bridge.tx_dropped;IOLockUnlock(h->lock);
    for(mbuf_t m=chain;m;m=mbuf_next(m)){
        size_t bytes=mbuf_len(m);
        if(bytes>UINT32_MAX){mbuf_freem(chain);pb_bridge_fail(&h->bridge);return EMSGSIZE;}
        if(bytes)pb_bridge_write(&h->bridge,unit,static_cast<const uint8_t *>(mbuf_data(m)),(uint32_t)bytes);
    }
    mbuf_freem(chain);
    IOLockLock(h->lock);
    const bool dead=h->bridge.link==PbLinkDead;
    const bool tx_drop=h->bridge.tx_dropped!=dropped;
    if(dead){h->consec_drops=0;IOLockUnlock(h->lock);pb_bridge_fail(&h->bridge);return EIO;}
    if(tx_drop){
        ++h->consec_drops;
        if(h->consec_drops>=16u){h->consec_drops=0;IOLockUnlock(h->lock);pb_bridge_fail(&h->bridge);return EIO;}
        IOLockUnlock(h->lock);return ENOBUFS;
    }
    h->consec_drops=0;IOLockUnlock(h->lock);return 0;
}
static bool control(Host *h){
    kern_ctl_reg r={};strlcpy(r.ctl_name,ControlName,sizeof(r.ctl_name));
    r.ctl_flags=CTL_FLAG_REG_SOCK_STREAM;r.ctl_sendsize=32768;r.ctl_recvsize=65536;
    r.ctl_connect=connect;r.ctl_disconnect=disconnect;r.ctl_send=send;
    return ctl_register(&r,&h->control)==0;
}
static bool publish(Host *h,const uint8_t wire[6]){
    uint8_t address[6];pb_bdaddr_written(wire,address);
    h->chosen=IORegistryEntry::fromPath("/chosen",gIODTPlane);
    h->product=IORegistryEntry::fromPath("/product",gIODTPlane);
    if(!h->chosen||!h->product)return false;
    h->old_address=h->chosen->getProperty("mac-address-bluetooth0");
    h->old_le=h->product->getProperty("bluetooth-le");
    if(h->old_address)h->old_address->retain();if(h->old_le)h->old_le->retain();
    uint32_t one=1,baud=8000000;
    h->address_property=OSData::withBytes(address,6);h->le_property=OSData::withBytes(&one,4);
    if(!h->address_property||!h->le_property||
       !h->chosen->setProperty("mac-address-bluetooth0",h->address_property)||
       !h->product->setProperty("bluetooth-le",h->le_property))return false;
    IOService *node=new IOService,*parent=IOService::getResourceService();
    if(!node||!parent||!node->init()){if(node)node->release();return false;}
    node->setName(ServiceName);static const char name[]="bluetooth";
    bool ok=node->setProperty("name",const_cast<char *>(name),sizeof(name))&&
        node->setProperty("local-mac-address",address,6)&&
        node->setProperty("transport-encoding",&one,4)&&
        node->setProperty("transport-speed",&baud,4)&&node->attach(parent);
    if(ok&&!node->start(parent)){node->detach(parent);ok=false;}
    if(!ok){node->release();return false;}
    h->service=node;
    __atomic_store_n(&host_public_state,1u,__ATOMIC_RELEASE);
    node->registerService();return true;
}
static void retract(Host *h){
    __atomic_store_n(&h->withdrawing,true,__ATOMIC_RELEASE);
    __atomic_store_n(&host_public_state,2u,__ATOMIC_RELEASE);
    if(h->chosen&&h->chosen->getProperty("mac-address-bluetooth0")==h->address_property){
        if(h->old_address)h->chosen->setProperty("mac-address-bluetooth0",h->old_address);
        else h->chosen->removeProperty("mac-address-bluetooth0");
    }
    if(h->product&&h->product->getProperty("bluetooth-le")==h->le_property){
        if(h->old_le)h->product->setProperty("bluetooth-le",h->old_le);
        else h->product->removeProperty("bluetooth-le");
    }
    if(h->service){
        h->service->terminate(kIOServiceRequired|kIOServiceSynchronous);
        h->service->release();h->service=nullptr;
    }
}
static void finish(Host *h){
    retract(h);
    IOLockLock(h->lock);proc_t p=h->client_proc;h->client_proc=nullptr;
    int pid=h->bridge.kill_pid;IOLockUnlock(h->lock);
    char line[192];snprintf(line,sizeof(line),"\nELDEN_BT_HOST withdrawn guard=%u out=%u up=%u dropped=%u\n",
        h->bridge.guard,h->bridge.packets_out,h->bridge.frames_up,h->bridge.tx_dropped);log(line);
    if(p!=nullptr){if(proc_pid(p)==pid&&pid>0)psignal(p,SIGKILL);proc_rele(p);}
    if(h->control){
        errno_t error=ctl_deregister(h->control);
        if(!error)h->control=nullptr;
    }
    // Retain the dead callback context for queued/disconnect callbacks until reboot.
}
}
extern "C" int elden_bt_host_publish(const EldenWcnStartupIo *uart,const uint8_t address[6],
    const PbH4Rx *rx,const uint8_t *rest,size_t bytes){
    if(elden_wcn_stop_requested())return -125;
    if(gEldenBtHost||!uart||!uart->write||!uart->read||!address||!rx||bytes>512||(!rest&&bytes))return -22;
    Host *h=static_cast<Host *>(IOMallocZero(sizeof(Host)));if(!h)return -12;
    h->lock=IOLockAlloc();if(!h->lock){IOFree(h,sizeof(Host));return -12;}
    h->uart=*uart;h->callbacks={h,lock,now_ms,uart_write,uart_read,put,kick,wait_room,wake_room,io_log};
    pb_bridge_init(&h->bridge,&h->callbacks,address,0); // actual controller only
    uint32_t bt_ibs=1u;
    (void)PE_parse_boot_argn("elden-bt-ibs",&bt_ibs,sizeof(bt_ibs));
    h->bridge.ibs.sleep_enabled=bt_ibs?1u:0u;
    uint32_t bt_le_fix=0u;
    (void)PE_parse_boot_argn("elden-bt-le-fix",&bt_le_fix,sizeof(bt_le_fix));
    h->bridge.le_mask_fix=bt_le_fix?1u:0u;
    uint32_t bt_le_coex=bt_le_fix?1u:0u;
    (void)PE_parse_boot_argn("elden-bt-le-coex",&bt_le_coex,sizeof(bt_le_coex));
    h->bridge.le_scan_coex=bt_le_coex?1u:0u;
    uint32_t bt_perf=bt_le_fix?1u:0u;
    (void)PE_parse_boot_argn("elden-bt-perf",&bt_perf,sizeof(bt_perf));
    h->perf_tune=bt_perf?1u:0u;
    h->bridge.le_perf_tune=h->perf_tune;
    uint32_t bt_poll_ms=4u;
    (void)PE_parse_boot_argn("elden-bt-poll-ms",&bt_poll_ms,sizeof(bt_poll_ms));
    h->active_poll_ms=(uint8_t)((bt_poll_ms>=1u&&bt_poll_ms<=16u)?bt_poll_ms:4u);
    uint32_t bt_clk_gate=kEldenBtClkGateDefault;
    (void)PE_parse_boot_argn("elden-bt-clk-gate",&bt_clk_gate,sizeof(bt_clk_gate));
    h->clk_gate_enabled=(bt_clk_gate==1u)?1u:0u;
    pb_bridge_up(&h->bridge,rx,rest,(uint32_t)bytes);gEldenBtHost=h;
    if(!control(h)||!publish(h,address)){
        pb_bridge_fail(&h->bridge);finish(h);return -19;
    }
    {
        char ibs_line[128];
        snprintf(ibs_line,sizeof(ibs_line),"\nELDEN_BT_HOST published actual H4 transport; no fabricated capabilities (ibs=%u perf=%u poll=%ums)",
            (unsigned)h->bridge.ibs.sleep_enabled,(unsigned)h->perf_tune,(unsigned)h->active_poll_ms);
        log(ibs_line);
    }
    return 0;
}
extern "C" void elden_bt_host_run(void){
    Host *h=gEldenBtHost;if(!h)return;
    uint64_t report_at=now_ms(h)+60000;
    for(;;){
        // Do not rely on another UART read noticing a revoked power lease:
        // client backpressure can intentionally prevent reads indefinitely.
        if(elden_wcn_stop_requested()){pb_bridge_fail(&h->bridge);break;}
        bt_sync_wifi_coex(h);
        int ms=pb_bridge_step(&h->bridge);if(ms<0)break;
        uint64_t now=now_ms(h);
        if(now>=report_at){
            report_at=now+60000;char b[192];
            snprintf(b,sizeof(b),"\nELDEN_BT_HOST live client=%u ready=%u out=%u up=%u bad=%u pending=%u acl=%u/%u sco=%u/%u ibs=%u slp=%u wk=%u fail=%u\n",
                h->bridge.client,h->bridge.ready,h->bridge.packets_out,h->bridge.frames_up,h->bridge.frames_bad,h->bridge.pending,
                h->bridge.acl_out,h->bridge.acl_in,h->bridge.sco_out,h->bridge.sco_in,
                (unsigned)h->bridge.ibs.sleep_enabled,h->bridge.ibs.sleeps_sent,h->bridge.ibs.wakes_sent,h->bridge.ibs.failures);log(b);
        }
        unsigned sleep_ms=(unsigned)ms;
        if(h->clk_gate_enabled){
            const bool screen_off=(bt_read_screen_off()!=0u);
            const bool ibs_sleeping=(h->bridge.ibs.sleep_enabled!=0u &&
                                     h->bridge.ibs.tx==PbIbsAsleep &&
                                     h->bridge.ibs.peer_awake==0u);
            const bool bridge_idle=(h->bridge.link==PbLinkUp && h->bridge.ready!=0u &&
                                    h->bridge.pending==0u && sleep_ms>=PbBridgeIdlePollMs);
            const bool uart_idle=bt_uart_is_idle();
            if(screen_off && ibs_sleeping && bridge_idle && uart_idle){
                if(h->idle_since_ms==0ULL)h->idle_since_ms=now;
                if(now>=h->idle_since_ms+kEldenBtClkGateHoldMs){
                    if(!h->clk_gated){
                        h->clk_gated=1u;++h->gate_enters;
                        if(&elden_wcn_uart_backend_idle_hint!=nullptr)elden_wcn_uart_backend_idle_hint(1);
                        if(h->gate_enters<=4u){
                            char gl[128];snprintf(gl,sizeof(gl),"\nELDEN_BT_CLK_GATE state=enter enters=%u sleep=%ums",h->gate_enters,kEldenBtClkGateSleepMs);log(gl);
                        }
                    }
                    if(sleep_ms<kEldenBtClkGateSleepMs)sleep_ms=kEldenBtClkGateSleepMs;
                    ++h->gated_sleeps;
                }
            }else{
                h->idle_since_ms=0ULL;
                if(h->clk_gated)bt_clk_gate_exit(h);
                /* Asteroids bcf62fa8b0 backoff: never tight-spin on refused UART clock-gate entry during screen-off IBS sleep. */
                if(screen_off && ibs_sleeping && !uart_idle && sleep_ms<20u)sleep_ms=20u;
            }
        }
        if(h->perf_tune && bt_read_screen_off()==0u &&
           h->bridge.client && h->bridge.ready && h->bridge.link==PbLinkUp &&
           sleep_ms>h->active_poll_ms){
            sleep_ms=h->active_poll_ms;
        }
        if(sleep_ms){IOLockLock(h->lock);if(!h->kick)IOLockSleepDeadline(h->lock,&h->kick,deadline(sleep_ms),THREAD_UNINT);bool kicked=(h->kick!=0u);h->kick=0;IOLockUnlock(h->lock);if(kicked&&h->clk_gated)bt_clk_gate_exit(h);}
    }
    if(h->clk_gated)bt_clk_gate_exit(h);
    finish(h);
}
extern "C" unsigned elden_bt_host_state(void){return __atomic_load_n(&host_public_state,__ATOMIC_ACQUIRE);}
