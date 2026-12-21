/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * Portable protocol from the fixed hardware-tested Piano donor. This adapter
 * gives that protocol the existing Elden owner/IOVA and iOS17 network ABI.
 * No macOS private framework, new board voltage or firmware replacement.
 */
#include "StationApi.h"
#include "../../net/upstream17/nw_abi.h"
#include "../upstream/WifiLink.h"
#include "upstream/WifiSta.h"
#include "upstream/WifiDp.h"
#include "upstream/WifiNet.h"

extern "C" int PE_parse_boot_argn(const char *arg_string,void *arg_ptr,int max_len);
extern "C" void elden_wifi_net_rx_flush(void) __attribute__((weak));

namespace {
static bool wifi_rejoin_enabled(void){
    static int cached=-1;
    if(cached<0){unsigned v=1u;PE_parse_boot_argn("elden-wifi-rejoin",&v,sizeof(v));cached=(v!=0u)?1:0;}
    return cached!=0;
}
static constexpr uint32_t kWifiPerfBa=1u<<0,kWifiPerfBusyPoll=1u<<1,kWifiPerfTxBatch=1u<<2;
static uint32_t wifi_perf_flags=0x3fu;
static uint64_t last_snapshot_ms=0;
using namespace pianowifi;
static Ce ce;
static HttRx htt;
static Link link;
static Dp dp;
static Sta sta;
static StaEnv environment;
static StaDma reoq_pool[8];
static uint32_t reoq_slot;
/* Empty aggregate braces make every slot including payload zero-initialized
 * in BSS; no C++ global constructor is allowed in the prelinked kernel. */
static NetQueue tx_queue{};
static NetKeys keys;
static Arena arena;
static EldenPortableIo owner_io;
static EldenStationPort port;
static nw_wifi_events callbacks;
static nw_wifi_status snapshot;
static EldenStationProfile profile;
static unsigned prepared,stopping,disabled,station_began,network_notified;
static bool profile_pending,profile_set,profile_sent,link_sent,leave_pending,user_leave,query_pending,authorize_pending;
static bool power_off,power_off_rejoin;
static uint64_t last_disconnect_ms=0;
static bool scan_notice,scan_pending;
static uint64_t control_session,profile_revision,join_revision;
static uint32_t generation,message_sequence,rx_selection;
static uint64_t key_wait;
static uint32_t key_sent_index;
static KeyComplete key_answer;
static bool key_answered,live,told_up;
static bool group_completed,bad_key;
static bool sae_done_pending,sae_done_has_pmkid;
static uint16_t sae_done_status;
static uint32_t sae_done_seq;
static uint8_t sae_done_pmkid[16];
static uint32_t authorize_seq,leave_seq;
static uint16_t leave_reason;
static uint8_t key_output[768];
static uint8_t eapol_frame[PIANO_WIFI_NET_FRAME_MAX];
static uint8_t packet_copy[PIANO_WIFI_NET_FRAME_MAX];
static uint32_t ps_mode,ps_inactivity_ms,ps_generation,ps_applied,ps_step,ps_changes;
static uint64_t ps_screen_off_since;
static bool ps_upper_req,ps_screen_off;
static uint8_t ps_output[128];
static constexpr uint32_t kPsScreenOffDelayMs=2000u;
static constexpr uint32_t kPsDefaultInactivityMs=200u;
static uint32_t ps_deep_dtim,ps_dtim_applied,ps_dtim_changes;
static constexpr uint32_t kWmiVdevParamListenInterval=0x04u;
static uint32_t desired_phy=kPhyVht;

struct Reply {uint64_t session;uint32_t seq,type,generation,detail;int error;};
static Reply replies[16];
static unsigned reply_head,reply_tail;
static void lock(){port.lock(port.context);}
static void unlock(){port.unlock(port.context);}
static void wipe(void *p,uint32_t n){netdetail::wipe((volatile uint8_t *)p,n);}
static void notice(int step,const char *what){if(owner_io.note)owner_io.note(owner_io.owner,step,what);}
static void sta_notice(void *,int step,const char *what){notice(step,what);}
static void push_reply(uint32_t seq,uint32_t type,int error,uint32_t detail=0){
    const unsigned next=(reply_head+1)%16;
    if(next==reply_tail){leave_pending=true;leave_reason=15;return;}
    replies[reply_head]={control_session,seq,type,generation,detail,error};reply_head=next;
}
static int send_message(uint64_t session,const void *m,uint32_t bytes){
    if(!session||!bytes)return -11;
    return port.send(port.context,session,m,bytes);
}
static void protocol_status(EldenPortableStatus *s){
    if(s)*s={link.step,link.error,(uint32_t)link.ready.seen,link.commands,link.events,
        link.htc.creditReports,link.creditWaits,link.round+1,(uint32_t)link.scanStarted,
        (uint32_t)link.scanCompleted,link.scan.count,link.mgmtFrames,ce.sent,ce.received,
        ce.completions,ce.dropped,htt.announced};
}
static bool hook(void *,uint32_t id,const uint8_t *payload,uint32_t bytes,uint64_t now){
    if(id==kWmiEvtVdevInstallKeyComplete){
        KeyComplete value;
        if(assocParseKeyComplete(value,payload,bytes)){
            lock();if(keys.inFlight&&value.vdevId==0&&value.index==key_sent_index){key_answer=value;key_answered=true;}unlock();
        }
        return true;
    }
    return station_began&&staOnEvent(sta,id,payload,bytes,now);
}
static void publish_snapshot(){
    lock();
    snapshot.state=disabled||stopping?NW_STA_OFF:live&&sta.authorized?NW_STA_UP:
        live?NW_STA_KEYS:station_began&&sta.step>=kStaAuth&&sta.step<=kStaPeerAssoc?NW_STA_AUTH:
        link.step==kLinkHandOff?NW_STA_IDLE:NW_STA_SCANNING;
    snapshot.result=(sta.badKey||bad_key)?NW_RES_BAD_KEY:(sta.error&&!user_leave&&!(wifi_rejoin_enabled()&&profile_pending))?NW_RES_FAILED:NW_RES_OK;
    for(unsigned i=0;i<6;i++){snapshot.mac[i]=link.vdevMac[i];snapshot.bssid[i]=live?sta.bssid[i]:0;}
    snapshot.ssid_len=station_began?sta.ssidLength:0;
    for(unsigned i=0;i<32;i++)snapshot.ssid[i]=i<snapshot.ssid_len?sta.ssid[i]:0;
    int32_t best_rssi=station_began?sta.choice.rssi:0;
    if(live){
        for(uint32_t i=0;i<link.scan.count;++i){
            const auto &e=link.scan.entries[i];
            if(stadetail::sameMac(e.bssid,sta.bssid)&&e.rssi<0&&e.rssi>=-127){best_rssi=e.rssi;break;}
        }
    }
    snapshot.freq_mhz=station_began?sta.choice.freq:0;
    snapshot.signal_dbm=(best_rssi<0&&best_rssi>=-127)?(int8_t)best_rssi:(live&&sta.authorized?(int8_t)-55:(int8_t)0);
    snapshot.channels=link.chanList.count;
    snapshot.tx_rate_100kbps=live&&sta.authorized?540:0;
    static int8_t last_pub_rssi=0;
    const bool notify_rssi=live&&sta.authorized&&told_up&&snapshot.signal_dbm<0&&
        (last_pub_rssi==0||snapshot.signal_dbm-last_pub_rssi>=3||last_pub_rssi-snapshot.signal_dbm>=3);
    nw_wifi_status notify_st={};
    void (*notify_cb)(const struct nw_wifi_status *)=nullptr;
    if(notify_rssi){last_pub_rssi=snapshot.signal_dbm;notify_st=snapshot;notify_cb=callbacks.link_update;}
    else if(!live){last_pub_rssi=0;}
    unlock();
    if(notify_cb)notify_cb(&notify_st);
}
static void port_profile(){
    piano_wifi_8021x_profile p{};uint64_t session;
    lock();session=control_session;
    if(profile_set&&!profile_sent&&session){
        p.version=1;p.generation=generation;p.security=profile.security;
        p.ssid_len=profile.ssid_bytes;p.psk_len=profile.psk_bytes;
        p.flags=profile.key_is_pmk?PIANO_WIFI_8021X_PROFILE_FLAG_PMK:0;
        for(unsigned i=0;i<32;i++)p.ssid[i]=profile.ssid[i];
        for(unsigned i=0;i<64;i++)p.psk[i]=profile.psk[i];
    }
    unlock();
    if(!p.ssid_len)return;
    uint8_t message[sizeof(p)+kNetHdrBytes];
    const uint32_t n=netBuildProfile(message,sizeof(message),++message_sequence,p);
    const int rc=send_message(session,message,n);
    if(!rc){lock();if(control_session==session)profile_sent=true;unlock();}
    wipe(&p,sizeof(p));wipe(message,sizeof(message));
}
static void port_link(){
    piano_wifi_8021x_link value{};uint64_t session;bool due;
    lock();session=control_session;due=query_pending||(live&&!link_sent);
    query_pending=false;unlock();if(!session||!due)return;
    value.version=1;value.state=live&&sta.authorized?2:live?1:0;value.generation=generation;
    for(unsigned i=0;i<6;i++){value.own[i]=link.vdevMac[i];value.bssid[i]=sta.bssid[i];}
    value.aid=sta.aid;value.freq=(uint16_t)sta.choice.freq;value.security=sta.rsn?1:0;
    value.pairwise=sta.pairwise;value.group=sta.groupCipher;value.akm=sta.akm;
    value.reason=(uint16_t)sta.disconnectReason;
    if(sta.rsn){
        const auto &net=sta.choice.net;
        value.ap_rsn_len=net.rsnElementLength<=sizeof(value.ap_rsn)?net.rsnElementLength:0;
        for(unsigned i=0;i<value.ap_rsn_len;i++)value.ap_rsn[i]=net.rsnElement[i];
        value.own_rsn_len=(uint8_t)netRsnElement(value.own_rsn,sizeof(value.own_rsn),sta.groupCipher,sta.pairwise,sta.akm,
            sta.pmf,sta.mfpRequired,sta.groupMgmtCipher,sta.hasPmkid?sta.pmkid:nullptr);
    }
    uint8_t message[sizeof(value)+kNetHdrBytes];
    const uint32_t n=netBuildLink(message,sizeof(message),++message_sequence,value);
    const int rc=send_message(session,message,n);
    lock();if(control_session==session){if(!rc&&live)link_sent=true;else if(rc)query_pending=true;}unlock();
}
static void follow(uint64_t now){
    const bool current=sta.assocAnswered&&sta.assocStatus==0&&!sta.disconnect&&!sta.stopAsked&&
        sta.step>=kStaPeerAssoc&&sta.step<=kStaAssociated;
    if(current&&!live){live=true;link_sent=false;key_answered=false;key_wait=0;lock();netKeysReset(keys);group_completed=false;unlock();notice(800,"association accepted; controlled port closed");}
    if(current&&sta.vdevUp&&!dp.txReady){
        dpTxSetupPeer(dp,{owner_io.owner,owner_io.read,owner_io.write},link.options.vdevId,kDpPdevSingle,httPeerMapOf(htt,link.options.vdevId,sta.bssid));
    }
    if(!current&&live){
        live=false;dpTxStop(dp);link_sent=false;
        lock();query_pending=true;netKeysReset(keys);group_completed=false;netQueueClear(tx_queue);unlock();
        ps_applied=0;ps_step=0;ps_dtim_applied=1u;
        if(told_up&&callbacks.link_lost)callbacks.link_lost((int)sta.disconnectReason);
        told_up=false;network_notified=0;
    }
    if(current&&sta.authorized&&!told_up){
        bad_key=false;told_up=true;publish_snapshot();
        if(callbacks.connect_done)callbacks.connect_done(NW_RES_OK);
        query_pending=true;notice(801,"WPA2 keys installed; controlled port opened");
    }
    (void)now;
}
static void receive(uint32_t kind,const uint8_t *frame,uint32_t bytes){
    if(!frame||bytes<14)return;
    if(kind==kDpRxEapol){
        if(!live||!stadetail::sameMac(frame+6,sta.bssid))return;
        uint64_t session;lock();session=control_session;unlock();
        if(!session)return;
        uint8_t message[PIANO_WIFI_8021X_MSG_MAX];
        const uint32_t n=netBuildEapolRx(message,sizeof(message),++message_sequence,generation,frame+6,frame+14,bytes-14);
        if(n)(void)send_message(session,message,n);
    }else if(live&&sta.authorized&&callbacks.rx){callbacks.rx(frame,bytes);}
}
static void port_replies(){
    for(unsigned budget=0;budget<16;budget++){
        lock();if(reply_head==reply_tail){unlock();break;}
        const Reply r=replies[reply_tail];const uint64_t session=control_session;unlock();
        uint8_t message[kNetHdrBytes+sizeof(piano_wifi_8021x_result)];
        const uint32_t n=netBuildResult(message,sizeof(message),r.seq,r.type,r.error,r.detail,r.generation);
        if(session==r.session&&send_message(session,message,n))break;
        lock();reply_tail=(reply_tail+1)%16;unlock();
    }
}
static void key_turn(uint64_t now){
    if(!live||!sta.vdevUp||sta.outLength)return;
    lock();
    if(keys.inFlight&&(key_answered||now>key_wait+2000)){
        const bool ok=key_answered&&key_answer.status==0;
        if(ok&&keys.inFlightGroup)group_completed=true;
        const uint32_t seq=netKeysDone(keys,ok);key_answered=false;
        push_reply(seq,PIANO_WIFI_8021X_KEY,ok?0:5,ok?0:1);
        notice(802,ok?"key completion accepted":"key completion failed");
    }
    uint32_t seq=0;const auto *next=netKeysNext(keys,&seq);
    if(next){
        if(next->index>=4||next->group>=2){
            /* IEEE 802.11w / ath12k/mac.c:6166: IGTK (index 4/5) is Host-only; never send to WMI. */
            netKeysSent(keys,next->group!=0,now);
            (void)netKeysDone(keys,true);
            push_reply(seq,PIANO_WIFI_8021X_KEY,0,0);
            notice(802,"IGTK accepted in host software (skipped WMI)");
            unlock();return;
        }
        KeyInstall k;k.vdevId=0;k.index=next->index;k.group=next->group!=0;
        k.cipher=next->cipher==kRsnCipherTkip?kWmiCipherTkip:kWmiCipherCcmp;
        for(unsigned i=0;i<6;i++)k.peer[i]=sta.bssid[i];
        uint8_t key[32];for(unsigned i=0;i<32;i++)key[i]=i<next->key_len?next->key[i]:0;
        if(k.cipher==kWmiCipherTkip&&next->key_len==32)for(unsigned i=0;i<8;i++){key[16+i]=next->key[24+i];key[24+i]=next->key[16+i];}
        k.key=key;k.keyBytes=next->key_len;k.rsc=next->rsc&0xffffffffffffull;
        WmiWriter writer;const uint32_t n=assocBuildInstallKey(writer,key_output,sizeof(key_output),k);
        const int result=n?linkSendWmi(link,key_output,n):-1;
        wipe(key,sizeof(key));wipe(key_output,sizeof(key_output));
        if(result==1){key_sent_index=next->index;netKeysSent(keys,next->group!=0,now);key_wait=now;key_answered=false;}
        else if(result<0){push_reply(seq,PIANO_WIFI_8021X_KEY,5);netKeysReset(keys);}
        unlock();return;
    }
    const bool authorize=authorize_pending;const uint32_t aseq=authorize_seq;unlock();
    if(authorize&&keys.pairwiseDone&&group_completed){
        WmiWriter writer;const uint32_t n=assocBuildPeerSetParam(writer,key_output,sizeof(key_output),0,sta.bssid,kWmiPeerParamAuthorize,1);
        const int result=n?linkSendWmi(link,key_output,n):-1;
        if(result){lock();authorize_pending=false;if(result==1)sta.authorized=true;push_reply(aseq,PIANO_WIFI_8021X_AUTHORIZE,result==1?0:5);unlock();}
    }
}
static void ps_turn(uint64_t now){
    if(!live||!sta.authorized||stopping||disabled||sta.outLength)return;
    lock();
    const uint32_t gen=generation,mode=ps_mode,idle_ms=ps_inactivity_ms?ps_inactivity_ms:kPsDefaultInactivityMs;
    const bool scr=ps_screen_off,upper=ps_upper_req;
    const uint64_t scr_since=ps_screen_off_since;
    const uint32_t deep_dtim=ps_deep_dtim;
    unlock();
    if(ps_generation!=gen){ps_generation=gen;ps_applied=0;ps_step=0;ps_dtim_applied=1u;}
    if(!ps_dtim_applied)ps_dtim_applied=1u;
    if(scr&&!scr_since){lock();if(ps_screen_off&&!ps_screen_off_since)ps_screen_off_since=now;unlock();return;}
    // G11-WIFI-DHCP: Hold CAM active during initial 8s post-assoc DHCP window (and whenever screen is ON
    // to eliminate BMPS/MHI wake micro-delay on Safari URL Enter & interactive browsing).
    const bool dhcp_hold=(sta.associatedAt&&now>=sta.associatedAt&&(now-sta.associatedAt)<8000ull);
    uint32_t want=0;
    if(!dhcp_hold){
        if(mode==1u){
            if(scr&&(upper||(now>=scr_since&&now-scr_since>=kPsScreenOffDelayMs)))want=1u;
        }else if(mode>=2u){
            if(scr&&now>=scr_since&&now-scr_since>=kPsScreenOffDelayMs)want=1u;
        }
    }
    /* Guarantee DTIM=1 is restored BEFORE exiting BMPS/CAM on wake. */
    const uint32_t want_dtim=(want&&scr&&deep_dtim>=3u)?deep_dtim:1u;
    if(!want&&ps_dtim_applied>1u){
        WmiWriter dw;
        const uint32_t dn=assocBuildVdevSetParam(dw,ps_output,sizeof(ps_output),link.options.vdevId,kWmiVdevParamListenInterval,1u);
        const int drc=dn?linkSendWmi(link,ps_output,dn):-1;
        if(drc==0)return;
        ps_dtim_applied=1u;if(drc==1)++ps_dtim_changes;
        notice(804,drc==1?"station power save deep DTIM restored to 1":"station power save deep DTIM restore failed");
        return;
    }
    if(want==ps_applied&&ps_step==0){
        if(want&&want_dtim!=ps_dtim_applied){
            WmiWriter dw;
            const uint32_t dn=assocBuildVdevSetParam(dw,ps_output,sizeof(ps_output),link.options.vdevId,kWmiVdevParamListenInterval,want_dtim);
            const int drc=dn?linkSendWmi(link,ps_output,dn):-1;
            if(drc==0)return;
            ps_dtim_applied=want_dtim;if(drc==1)++ps_dtim_changes;
            notice(804,drc==1?"station power save deep DTIM enabled":"station power save deep DTIM send failed");
        }
        return;
    }
    WmiWriter w;uint32_t n=0;
    if(want&&ps_step==0){
        n=assocBuildStaPsParam(w,ps_output,sizeof(ps_output),link.options.vdevId,kWmiStaPsParamInactivityTime,idle_ms);
    }else{
        n=assocBuildPowersaveMode(w,ps_output,sizeof(ps_output),link.options.vdevId,want?kWmiStaPsOn:kWmiStaPsOff);
    }
    const int rc=n?linkSendWmi(link,ps_output,n):-1;
    if(rc==0)return;
    if(rc<0){
        ps_step=0;ps_applied=want;
        notice(804,want?"station power save BMPS send failed":"station power save CAM send failed");
        return;
    }
    if(want&&ps_step==0){ps_step=1;return;}
    ps_step=0;ps_applied=want;++ps_changes;
    notice(804,want?"station power save BMPS enabled":"station power save CAM active");
}
static uint32_t transmit(){
    const bool batch=(wifi_perf_flags&kWifiPerfTxBatch)!=0u;
    const unsigned max_budget=batch?64u:16u;
    uint32_t sent_count=0u;
    for(unsigned budget=0;budget<max_budget;budget++){
        lock();const NetFrame *f=netQueuePeek(tx_queue);
        if(!f){unlock();break;}
        if(f->eapol&&live&&!dp.txReady){unlock();break;}
        if(!dp.txReady||(!f->eapol&&!sta.authorized)){netQueuePop(tx_queue,false);unlock();continue;}
        const bool sent=batch?dpSendQueued(dp,f->bytes,f->length)
                             :dpSend(dp,{owner_io.owner,owner_io.read,owner_io.write},f->bytes,f->length);
        if(sent){netQueuePop(tx_queue,true);++sent_count;}
        unlock();
        if(!sent)break;
    }
    if(batch&&sent_count)dpTxFlush(dp,{owner_io.owner,owner_io.read,owner_io.write});
    return sent_count;
}
static void station_turn(uint64_t now){
    if(link.step!=kLinkHandOff)return;
    lock();const bool pending=profile_pending;const bool connected=control_session!=0;const bool sent=profile_sent;
    const uint64_t revision=profile_revision;unlock();
    if(pending&&station_began&&revision!=join_revision&&!staFinished(sta))staStop(sta,now,300);
    if(pending&&connected&&sent&&(!station_began||staFinished(sta))){
        StaOptions o;o.chains=linkdetail::chainCountOf(link.caps.rfChains);o.holdMs=0;o.phy=desired_phy;
        const uint32_t slotA=reoq_slot++%8u;
        const uint32_t slotB=reoq_slot++%8u;
        environment.reoq=reoq_pool[slotA];
        environment.reoqBa=reoq_pool[slotB];
        for(uint32_t ri=0;ri<environment.reoq.bytes;++ri)environment.reoq.va[ri]=0;
        for(uint32_t ri=0;ri<environment.reoqBa.bytes;++ri)environment.reoqBa.va[ri]=0;
#if defined(__aarch64__)
        __asm__ volatile("dsb oshst" ::: "memory");
#else
        __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
        sta.note=sta_notice;sta.ctx=owner_io.owner;staBegin(sta,o,environment,now);
        sta.baEnabled=(wifi_perf_flags&kWifiPerfBa)!=0u;
        lock();
        if(profile_revision==revision){staSetProfile(sta,profile.ssid,profile.ssid_bytes,profile.security,profile.has_bssid?profile.bssid:nullptr,profile.key_is_pmk!=0);profile_pending=false;user_leave=false;join_revision=revision;sae_done_pending=false;}
        unlock();station_began=1;network_notified=0;
    }
    lock();const bool cached_scan=scan_pending;scan_pending=false;unlock();
    if(cached_scan&&callbacks.scan_done)callbacks.scan_done();
    if(!station_began)return;
    lock();const bool leave=leave_pending;const uint32_t seq=leave_seq;leave_pending=false;unlock();
    if(leave){staStop(sta,now,300);lock();push_reply(seq,PIANO_WIFI_8021X_LEAVE,0);unlock();}
    lock();const bool sdone=sae_done_pending;const uint16_t sstat=sae_done_status;
    const bool spmk=sae_done_has_pmkid;const uint32_t sseq=sae_done_seq;
    uint8_t spmkid[16];for(unsigned i=0;i<16;i++)spmkid[i]=sae_done_pmkid[i];
    sae_done_pending=false;unlock();
    if(sdone){const bool ok=staSaeDone(sta,sstat,spmk,spmkid,now);if(sstat==14||sstat==23){lock();bad_key=true;unlock();}lock();push_reply(sseq,PIANO_WIFI_8021X_AUTH_DONE,ok?0:107);unlock();}
    wipe(spmkid,sizeof(spmkid));
    staRun(sta,now);
    if(sta.saeStarted){
        uint64_t session;lock();session=control_session;unlock();
        if(session){
            piano_wifi_8021x_auth_start st{};st.generation=generation;st.akm=sta.akm;
            st.flags=sta.rsnxeH2e?PIANO_WIFI_8021X_AUTH_FLAG_H2E:0;st.group=19;
            for(unsigned i=0;i<6;i++){st.own[i]=link.vdevMac[i];st.bssid[i]=sta.bssid[i];}
            uint8_t msg[kNetHdrBytes+sizeof(st)];
            const uint32_t n=netBuildAuthStart(msg,sizeof(msg),++message_sequence,st);
            if(n&&!send_message(session,msg,n))sta.saeStarted=false;
        }
    }
    if(sta.saeRxReady){
        uint64_t session;lock();session=control_session;unlock();
        if(session){
            uint8_t msg[kNetHdrBytes+sizeof(piano_wifi_8021x_auth_frame)+PIANO_WIFI_8021X_AUTH_MAX];
            const uint32_t n=netBuildAuthRx(msg,sizeof(msg),++message_sequence,generation,sta.saeRxAlg,sta.saeRxSeq,sta.saeRxStatus,sta.saeRxBody,sta.saeRxLen);
            if(n&&!send_message(session,msg,n))sta.saeRxReady=false;
        }
    }
    if(sta.outLength){const int rc=linkSendWmi(link,sta.out,sta.outLength);if(rc==1)staSent(sta,now);}
    if(staFinished(sta)&&sta.error&&!network_notified){
        lock();const bool suppress=user_leave||profile_pending;unlock();
        network_notified=1;
        if(!suppress){
            notice(sta.failedStep,"station ended with a protocol failure");
            if(callbacks.connect_done)callbacks.connect_done(NW_RES_FAILED);
        }
    }
}
}

extern "C" int elden_wifi_portable_requested(void){return 1;}
extern "C" int elden_wifi_station_requested(void){return 1;}
extern "C" int elden_wifi_station_port_install(const EldenStationPort *value){
    if(port.context)return -16;
    if(!value||!value->context||!value->lock||!value->unlock||!value->send)return -22;
    port=*value;return 0;
}
extern "C" int elden_wifi_portable_prepare(const EldenPortableIo *io,void *cpu,uint64_t bus,uint32_t bytes,const uint8_t *mac,uint64_t now){
    if(prepared)return -16;
    if(!port.context||!io||!io->owner||!io->read||!io->write||!cpu||!mac||(bytes!=(4u<<20)&&bytes!=(16u<<20))||((uintptr_t)cpu&4095)||
       !bus||(bus&(bytes-1))||bus>UINT32_MAX-(uint64_t)bytes+1||!wmiMacUsable(mac))return -22;
    prepared=1;owner_io=*io;arenaInit(arena,(uint8_t *)cpu,bus,bytes);
    if(!cePlan(ce,arena,kCePipeMaskWithHtt)||!httPlan(htt,arena,true)||!dpPlan(dp,arena,&htt))return -12;
    for(unsigned i=0;i<kAssocFrameBuffers;i++){
        environment.frame[i].va=arenaAlloc(arena,kAssocFrameBytes,&environment.frame[i].bus);environment.frame[i].bytes=kAssocFrameBytes;
        if(!environment.frame[i].va)return -12;
    }
    for(unsigned i=0;i<8u;i++){
        reoq_pool[i].va=arenaAlloc(arena,stadetail::kStaReoqBytes,&reoq_pool[i].bus);reoq_pool[i].bytes=stadetail::kStaReoqBytes;
        if(!reoq_pool[i].va)return -12;
    }
    reoq_slot=0;environment.reoq=reoq_pool[0];
    httFill(htt);const ChipIo chip{io->owner,io->read,io->write};
    dpProgram(dp,chip);ceProgram(ce,chip);
    LinkOptions options;options.htt=&htt;options.handOff=true;options.ownMacSet=true;
    for(unsigned i=0;i<6;i++)options.ownMac[i]=mac[i];
    link.note=io->note;link.noteCtx=io->owner;link.hook=hook;linkBegin(link,ce,chip,options,now);
    environment.ownMac=link.vdevMac;environment.scan=&link.scan;environment.reg=&link.reg;
    environment.chanList=&link.chanList;environment.htt=&htt;
    return 0;
}
extern "C" int elden_wifi_portable_tick(void *owner,uint64_t now,EldenPortableStatus *out){
    if(!prepared||owner!=owner_io.owner||disabled)return -19;
    if(stopping)return -108;
    linkRun(link,now);
    if(link.step==kLinkHandOff){
        while(rx_selection<kRxRadios){uint8_t m[kHttRxSelectionWords*4];const uint32_t n=httBuildRxSelection(m,sizeof(m),rx_selection);
            const int rc=n?linkSendHtt(link,m,n):-1;if(rc!=1)break;rx_selection++;}
        if(!scan_notice){scan_notice=true;notice(803,"station interface ready from actual WMI/HTT scan");if(callbacks.scan_done)callbacks.scan_done();}
        port_profile();station_turn(now);follow(now);port_link();
    }
    const uint32_t dp_seen=dpPoll(dp,{owner_io.owner,owner_io.read,owner_io.write},receive);
    if(dp_seen&&&elden_wifi_net_rx_flush!=nullptr)elden_wifi_net_rx_flush();
    follow(now);key_turn(now);
    const uint32_t tx_sent=transmit();
    ps_turn(now);port_replies();
    const bool dp_busy=(dp_seen!=0u||tx_sent!=0u);
    if(!dp_busy||now-last_snapshot_ms>=100u){last_snapshot_ms=now;publish_snapshot();}
    protocol_status(out);
    if(link.step==kLinkStopped)return link.error?link.error:-5;
    return (dp_busy&&(wifi_perf_flags&kWifiPerfBusyPoll)!=0u)?1:0;
}
extern "C" int elden_wifi_portable_stop_tick(void *owner,uint64_t now){
    if(!prepared||owner!=owner_io.owner||disabled)return -19;
    if(!stopping){stopping=1;if(station_began)staStop(sta,now,100);}
    if(station_began&&!staFinished(sta)){
        linkRun(link,now);staRun(sta,now);
        if(sta.outLength&&linkSendWmi(link,sta.out,sta.outLength)==1)staSent(sta,now);
        dpPoll(dp,{owner_io.owner,owner_io.read,owner_io.write},[](uint32_t,const uint8_t *,uint32_t){});
        return 0;
    }
    return linkStopRequest(link,now)?1:0;
}
extern "C" void elden_wifi_portable_disable(void *owner){
    if(!prepared||owner!=owner_io.owner||disabled)return;
    stopping=1;dpTxStop(dp);linkDisable(link);disabled=1;
    lock();netQueueClear(tx_queue);netKeysReset(keys);wipe(&profile,sizeof(profile));control_session=0;unlock();
    publish_snapshot();
}
extern "C" int elden_wifi_station_port_open(uint64_t session){
    if(!port.context||!session||stopping||disabled)return -108;
    lock();int rc=control_session?-16:0;
    if(!rc){control_session=session;profile_sent=false;link_sent=false;query_pending=true;reply_head=reply_tail=0;}
    unlock();return rc;
}
extern "C" void elden_wifi_station_port_close(uint64_t session){
    if(!port.context)return;lock();if(control_session==session){control_session=0;profile_sent=false;leave_pending=true;leave_reason=15;authorize_pending=false;netKeysReset(keys);netQueueClear(tx_queue);}unlock();
}
extern "C" int elden_wifi_station_port_receive(uint64_t session,const uint8_t *message,uint32_t bytes){
    if(!prepared||stopping||disabled||!message||bytes>PIANO_WIFI_8021X_MSG_MAX)return -108;
    NetRequest request=netParseRequest(message,bytes);lock();
    int error=control_session!=session?-116:request.error?-22:
        request.kind!=kNetReqLinkQuery&&request.generation!=generation?-116:0;
    if(!error)switch(request.kind){
        case kNetReqLinkQuery:query_pending=true;break;
        case kNetReqEapol:{
            const uint32_t n=netEapolFrame(eapol_frame,sizeof(eapol_frame),snapshot.mac,snapshot.bssid,request.pdu,request.pduLength);
            if(snapshot.state<NW_STA_KEYS||!n)error=-107;else if(!netQueuePut(tx_queue,eapol_frame,n,true))error=-105;
            wipe(eapol_frame,sizeof(eapol_frame));break;}
        case kNetReqKey:if(snapshot.state<NW_STA_KEYS)error=-107;else if(!netKeysOffer(keys,request.key,request.seq))error=-16;break;
        case kNetReqAuthorize:if(snapshot.state<NW_STA_KEYS)error=-107;else if(authorize_pending)error=-16;else{authorize_pending=true;authorize_seq=request.seq;}break;
        case kNetReqLeave:leave_pending=true;leave_seq=request.seq;leave_reason=request.reason;if(request.reason==14||request.reason==23)bad_key=true;break;
        case kNetReqAuthTx:if(sta.step!=kStaAuth||sta.akm!=kRsnAkmSae)error=-107;else if(!staSaeOfferTx(sta,request.authSeq,request.authStatus,request.authBody,request.authBodyLength))error=-16;else push_reply(request.seq,request.type,0);break;
        case kNetReqAuthDone:if(sta.step!=kStaAuth||sta.akm!=kRsnAkmSae)error=-107;else if(sae_done_pending)error=-16;else{sae_done_pending=true;sae_done_status=request.authStatus;sae_done_has_pmkid=request.hasPmkid;sae_done_seq=request.seq;for(unsigned i=0;i<16;i++)sae_done_pmkid[i]=request.pmkid[i];}break;
        default:error=-22;break;
    }
    if(error)push_reply(request.seq,request.type,-error);
    netWipeRequest(request);unlock();return error;
}
extern "C" int elden_wifi_station_profile(const EldenStationProfile *value){
    if(!port.context||!value||value->ssid_bytes<1||value->ssid_bytes>32||value->psk_bytes>64||value->security>3||
        (value->security==0&&(value->psk_bytes||value->key_is_pmk))||
        (value->security==1&&(value->psk_bytes<8||value->psk_bytes>64))||
        (value->security==2&&(value->key_is_pmk||value->psk_bytes<1||value->psk_bytes>64))||
        (value->security==3&&(value->psk_bytes<1||value->psk_bytes>64||(value->key_is_pmk&&value->psk_bytes!=64))))return -22;
    if(value->has_bssid&&!wmiMacUsable(value->bssid))return -22;
    const bool raw_pmk=value->key_is_pmk||(value->security==1&&value->psk_bytes==64);
    for(unsigned i=0;i<value->psk_bytes;i++){
        uint8_t c=value->psk[i];
        if(raw_pmk){if(!((c>='0'&&c<='9')||(c>='a'&&c<='f')||(c>='A'&&c<='F')))return -22;}
        else if(value->security==1&&(c<0x20||c>0x7e))return -22;
        else if(c==0)return -22;
    }
    lock();if(stopping||disabled){unlock();return -108;}
    profile=*value;profile_set=true;profile_pending=true;profile_sent=false;profile_revision++;
    generation++;if(!generation)generation++;
    leave_pending=false;user_leave=false;power_off=false;power_off_rejoin=false;
    authorize_pending=false;sae_done_pending=false;netKeysReset(keys);group_completed=false;bad_key=false;unlock();return 0;
}
extern "C" int elden_wifi_station_connect_ex(const uint8_t *ssid,size_t bytes,const uint8_t *bssid,const char *psk,size_t key_bytes,uint8_t security,uint8_t key_is_pmk){
    if(!ssid||bytes<1||bytes>32||key_bytes>64||(!psk&&key_bytes)||(bssid&&!wmiMacUsable(bssid)))return -22;
    EldenStationProfile p{};p.ssid_bytes=(uint8_t)bytes;p.psk_bytes=(uint8_t)key_bytes;p.security=security;p.key_is_pmk=key_is_pmk?1:0;
    for(unsigned i=0;i<bytes;i++)p.ssid[i]=ssid[i];for(unsigned i=0;i<key_bytes;i++)p.psk[i]=(uint8_t)psk[i];
    if(bssid){p.has_bssid=1;for(unsigned i=0;i<6;i++)p.bssid[i]=bssid[i];}
    const int rc=elden_wifi_station_profile(&p);wipe(&p,sizeof(p));return rc;
}
extern "C" int elden_wifi_station_connect(const uint8_t *ssid,size_t bytes,const uint8_t *bssid,const char *psk,size_t key_bytes){
    uint8_t key_is_pmk=0;
    if(key_bytes==64&&psk){
        key_is_pmk=1;
        for(unsigned i=0;i<64;i++){uint8_t c=(uint8_t)psk[i];if(!((c>='0'&&c<='9')||(c>='a'&&c<='f')||(c>='A'&&c<='F'))){key_is_pmk=0;break;}}
    }
    const uint8_t sec=!key_bytes?0:(key_is_pmk?1:3);
    return elden_wifi_station_connect_ex(ssid,bytes,bssid,psk,key_bytes,sec,key_is_pmk);
}
static uint64_t station_now_ms(void){
    uint64_t cnt=0,frq=0;
    __asm__ volatile("mrs %0, cntpct_el0\n\tmrs %1, cntfrq_el0":"=r"(cnt),"=r"(frq));
    return (frq>=1000ULL)?(cnt/(frq/1000ULL)):last_snapshot_ms;
}
extern "C" void elden_wifi_station_disconnect(void){
    if(!port.context)return;
    lock();
    if(live||told_up||station_began)last_disconnect_ms=station_now_ms();
    leave_pending=true;user_leave=true;profile_pending=false;
    if(!power_off)power_off_rejoin=false;
    unlock();
}
extern "C" void elden_wifi_station_power(int on){
    if(!port.context)return;
    const bool rejoin_fix=wifi_rejoin_enabled();
    if(!on){
        lock();
        const uint64_t now_ms=station_now_ms();
        const bool recent_dc=user_leave&&last_disconnect_ms!=0&&now_ms>=last_disconnect_ms&&(now_ms-last_disconnect_ms)<=5000ULL;
        power_off=true;
        power_off_rejoin=rejoin_fix?(profile_set&&!bad_key&&(!user_leave||recent_dc)):false;
        const bool saved_rejoin=power_off_rejoin;
        leave_pending=true;user_leave=true;profile_pending=false;
        unlock();
        notice(803,saved_rejoin?"station power off: rejoin armed":"station power off: rejoin idle");
        return;
    }
    lock();
    const bool do_rejoin=rejoin_fix&&power_off_rejoin&&profile_set&&!bad_key;
    power_off=false;power_off_rejoin=false;
    leave_pending=false;
    authorize_pending=false;sae_done_pending=false;
    netKeysReset(keys);group_completed=false;bad_key=false;
    if(rejoin_fix){
        profile_sent=false;link_sent=false;
        if(do_rejoin){
            user_leave=false;profile_pending=true;
            profile_revision++;generation++;if(!generation)generation++;
        }else{
            user_leave=true;
        }
    }else{
        user_leave=false;
    }
    unlock();
    notice(804,do_rejoin?"station power on: auto-rejoining saved profile":"station power on: ready for wifid join");
}
extern "C" int elden_wifi_station_scan(const uint8_t *ssid,size_t bytes){
    if(bytes>32||(bytes&&!ssid))return -22;if(!prepared||stopping||disabled)return -108;
    lock();scan_pending=true;unlock();return 0;
}
extern "C" int elden_wifi_station_bss_get(int index,nw_bss_info *out){
    if(!out||index<0||!prepared)return -22;lock();
    if((unsigned)index>=link.scan.count){unlock();return -2;}
    const auto &e=link.scan.entries[index];*out={};
    for(unsigned i=0;i<6;i++)out->bssid[i]=e.bssid[i];out->ssid_len=e.ssidLength;
    for(unsigned i=0;i<e.ssidLength;i++)out->ssid[i]=e.ssidRaw[i];
    out->freq_mhz=e.freq;out->signal_dbm=(int8_t)e.rssi;out->caps=e.capability;out->beacon_int=e.beaconInterval;
    unsigned n=0;out->ie[n++]=0;out->ie[n++]=e.ssidLength;for(unsigned i=0;i<e.ssidLength;i++)out->ie[n++]=e.ssidRaw[i];
    if(e.rsnElementLength&&e.rsnElementLength<=64){for(unsigned i=0;i<e.rsnElementLength;i++)out->ie[n++]=e.rsnElement[i];}
    if(e.rsnxeLength&&e.rsnxeLength<=sizeof(e.rsnxe)&&n+e.rsnxeLength<=sizeof(out->ie)){for(unsigned i=0;i<e.rsnxeLength;i++)out->ie[n++]=e.rsnxe[i];}
    out->ie_len=(uint16_t)n;unlock();return 0;
}
extern "C" int elden_wifi_station_tx(const uint8_t *frame,size_t bytes){
    if(!frame||bytes<14||bytes>PIANO_WIFI_NET_FRAME_MAX)return -22;if(!prepared||stopping||disabled)return -108;
    lock();const bool open=snapshot.state==NW_STA_UP;const bool queued=open&&netQueuePut(tx_queue,frame,(uint32_t)bytes,false);unlock();
    return queued?0:open?-105:-100;
}
extern "C" int elden_wifi_station_tx_packet(void *context,size_t bytes,EldenStationPacketReader reader,void (*release)(void *)){
    if(!port.context||!reader||!release||bytes<14||bytes>sizeof(packet_copy))return -22;
    lock();int rc=reader(context,0,packet_copy,bytes);
    if(!rc){if(snapshot.state!=NW_STA_UP)rc=-100;else if(!netQueuePut(tx_queue,packet_copy,(uint32_t)bytes,false))rc=-105;}
    unlock();if(!rc)release(context);return rc;
}
extern "C" void elden_wifi_station_status(nw_wifi_status *out){if(!out)return;if(!port.context){*out={};return;}lock();*out=snapshot;unlock();}
extern "C" void elden_wifi_station_events(const nw_wifi_events *ev){if(!port.context)return;lock();callbacks=ev?*ev:nw_wifi_events{};unlock();}
extern "C" void elden_wifi_station_counters(EldenStationStatus *s){
    if(s)*s={sta.step,sta.error,sta.failedStep,(uint32_t)sta.vdevStarted,(uint32_t)sta.authAnswered,
        (uint32_t)sta.assocAnswered,(uint32_t)sta.authorized,keys.installed,dp.st.rxFrames,dp.st.txFrames,
        dp.st.rxEapol,dp.st.txEapol,dp.st.txCompletions,dp.st.txAcked};
}
extern "C" void elden_wifi_station_set_phy(uint32_t phy){
    desired_phy=(phy<=kPhyVht)?phy:kPhyVht;
}
extern "C" void elden_wifi_station_phy_info(uint32_t *kind,uint32_t *mode,uint32_t *width_mhz,uint32_t *center_freq){
    if(kind)*kind=sta.phy.kind;
    if(mode)*mode=sta.phy.phyMode;
    if(width_mhz)*width_mhz=phyWidthMhz(sta.phy);
    if(center_freq)*center_freq=sta.phy.centerFreq;
}
extern "C" void elden_wifi_station_set_perf_flags(uint32_t flags){
    wifi_perf_flags=flags;
    sta.baEnabled=(flags&kWifiPerfBa)!=0u;
}
extern "C" void elden_wifi_station_perf_counters(EldenWifiPerfStats *out){
    if(!out)return;
    uint32_t max_win=1u;
    for(uint32_t t=0;t<Sta::kStaBaTids;++t)if(sta.baActiveWin[t]>max_win)max_win=sta.baActiveWin[t];
    *out={wifi_perf_flags,sta.baAddbaRx,sta.baAddbaRespTx,sta.baDelbaRx,max_win,
          dp.st.txNoBuffer,dp.st.txRingFull,tx_queue.full,dp.st.rxRecycleFull,dp.st.rxMulti,
          dp.st.rxBytes,dp.st.txBytes,
          dp.st.rxRecycled,dp.st.rxLinkDesc,dp.st.excEntries,dp.st.excLinks,dp.st.relEntries,
          htt.refillTaken,htt.refillPosted};
}
extern "C" void elden_wifi_station_set_ps_config(int mode,uint32_t inactivity_ms){
    if(!port.context)return;
    if(inactivity_ms<50u||inactivity_ms>5000u)inactivity_ms=kPsDefaultInactivityMs;
    lock();
    ps_mode=mode>0?(uint32_t)mode:0u;
    ps_inactivity_ms=inactivity_ms;
    unlock();
}
extern "C" void elden_wifi_station_set_powersave(int requested){
    if(!port.context)return;
    lock();ps_upper_req=requested!=0;unlock();
}
extern "C" int elden_wifi_station_get_powersave(void){
    if(!port.context)return 0;
    lock();const int active=(ps_mode!=0u&&ps_applied!=0u)?1:0;unlock();
    return active;
}
extern "C" void elden_wifi_station_set_screen_off(int screen_off){
    if(!port.context)return;
    const bool off=screen_off!=0;
    lock();
    if(off!=ps_screen_off){
        ps_screen_off=off;
        ps_screen_off_since=0;
    }
    unlock();
}
extern "C" void elden_wifi_station_set_deep_dtim(uint32_t dtim_val){
    if(!port.context)return;
    if(dtim_val!=0u&&(dtim_val<3u||dtim_val>5u))dtim_val=3u;
    lock();
    ps_deep_dtim=dtim_val;
    if(!ps_dtim_applied)ps_dtim_applied=1u;
    unlock();
}
extern "C" int elden_wifi_station_is_idle(void){
    if(!port.context||!prepared||stopping||disabled)return 0;
    lock();
    bool idle=live&&sta.authorized&&ps_applied!=0u&&ps_step==0u&&
        sta.outLength==0u&&!keys.inFlight&&!authorize_pending&&
        !leave_pending&&!profile_pending&&!scan_pending&&
        netQueuePeek(tx_queue)==nullptr;
    if(idle&&ps_deep_dtim>=3u&&ps_screen_off&&ps_dtim_applied!=ps_deep_dtim)idle=false;
    if(idle){
        for(unsigned i=0;i<kDpTxBuffers;++i){
            if(dp.tx[i].busy){idle=false;break;}
        }
    }
    unlock();
    return idle?1:0;
}
