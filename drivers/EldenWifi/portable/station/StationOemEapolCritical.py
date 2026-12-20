"""Derive the fixed OEM EAPOL critical-queue fields over the ready object."""

import hashlib

from ProfileReadySource import derive


READY_SOURCE_SHA = '3134fe2a0ee29a1660b08d289ce765f96f57a6ae75e1c7f62c1fcf9add4fed39'
DP_SOURCE_SHA = '3f04273a5955486cdd9f226a3e721e11ede72b56ff468c5b9251746edec5455c'
CE_SOURCE_SHA = '8d706d0995947a76d928da31d931219d0cf491372d86f871b97a8ed35d12eb74'


# r86: the r55-era ScanHttDrain residue accidentally discards the intended
# 8-byte HTT version request and always sends the 4-byte form.  Commit
# 04d275f explicitly selected 8-byte HTT + OEM v1 TCL metadata after the
# 4-byte form stalled CE.  The build imports this module before ScanHttDrain,
# so installing the corrected derivation here keeps the change inside this
# patcher while preserving the 56-byte Peach SRNG setup.
def _install_htt8_negotiation_fix():
    try:
        import ScanHttDrain as drain
    except ImportError:
        return

    def oem_srng_header_htt8(data, *, oem_htt_v1=False):
        if sha(data) != drain.HTT_SHA:
            raise ValueError('OEM SRNG setup requires the pinned HTT header')
        old = b'  const uint32_t bytes = kHttSrngSetupWords * 4;'
        new = b'''  // TB322FC htt_srng_setup sends 56 bytes. Its final word contains
  // IPA drop thresholds, which are unused on this polling path.
  const uint32_t bytes = (kHttSrngSetupWords + 1) * 4;'''
        if data.count(old) != 1:
            raise ValueError('SRNG setup encoder differs')
        return data.replace(old, new, 1)

    drain.oem_srng_header = oem_srng_header_htt8


_install_htt8_negotiation_fix()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replace_once(text, old, new, label):
    if text.count(old) != 1:
        raise ValueError('OEM EAPOL critical anchor differs: ' + label)
    return text.replace(old, new, 1)


def station(data, *, oem_target_pdev=False, oem_tcl_v1=False, shadow_v3=False, ce_only_shadow_v3=False, pure_piano_l45=False):
    if sha(data) != READY_SOURCE_SHA:
        raise ValueError('OEM EAPOL critical patch requires the qualified ready object')
    send = '        const bool sent=dpSend(dp,{owner_io.owner,owner_io.read,owner_io.write},f->bytes,f->length);'
    critical_arg = 'f->eapol'
    flush_reg = '0x08fcu' if (shadow_v3 and not ce_only_shadow_v3) else 'kDpWbm2Sw0R2'
    wake_line = '' if pure_piano_l45 else '        if(f->eapol&&(owner_io.read(owner_io.owner,0x3004u)&1u)==0u){owner_io.write(owner_io.owner,0x3004u,1u);uint64_t wt0,wt1;__asm__ volatile("mrs %0, cntpct_el0":"=r"(wt0));do{__asm__ volatile("mrs %0, cntpct_el0":"=r"(wt1));}while(wt1-wt0<96000ULL);}\n'
    replacement = f'''        // The successful station donor uses voice TID 7 on WMM peers.
        // OEM critical-flow routing remains a separate TCL decision.
        const uint32_t normal_tid=dp.tid;
        if(false&&f->eapol&&sta.phy.qos)dp.tid=7;
        dp.ptkReady=keys.pairwiseDone;
{wake_line}        const bool sent=dpSend(dp,{{owner_io.owner,owner_io.read,owner_io.write}},f->bytes,f->length,{critical_arg},f->eapol);
        dp.tid=normal_tid;
        if(sent&&f->eapol)(void)owner_io.read(owner_io.owner,{flush_reg});
        if(sent&&!f->eapol&&f->length>=14){{
            static unsigned en0_tx_log,en0_tx_arp,en0_tx_v6;
            const uint32_t et=(((uint32_t)f->bytes[12])<<8)|f->bytes[13];
            const bool log_it=(et==0x0800u&&en0_tx_log<32)||(et==0x0806u&&en0_tx_arp<4)||(et==0x86ddu&&en0_tx_v6<2);
            if(log_it){{
                if(et==0x0806u)++en0_tx_arp;
                else if(et==0x86ddu)++en0_tx_v6;
                ++en0_tx_log;
                uint32_t pr=0,sp=0,dp_p=0,sip=0,dip=0,aux=0;
                if(et==0x0800u&&f->length>=34){{
                    const uint32_t ihl=((uint32_t)(f->bytes[14]&0x0fu))*4u;
                    const uint32_t l4=14u+(ihl>=20u?ihl:20u);
                    pr=f->bytes[23];
                    sip=(((uint32_t)f->bytes[26])<<24)|(((uint32_t)f->bytes[27])<<16)|(((uint32_t)f->bytes[28])<<8)|f->bytes[29];
                    dip=(((uint32_t)f->bytes[30])<<24)|(((uint32_t)f->bytes[31])<<16)|(((uint32_t)f->bytes[32])<<8)|f->bytes[33];
                    if((pr==17u||pr==6u)&&f->length>=l4+4u){{
                        sp=(((uint32_t)f->bytes[l4])<<8)|f->bytes[l4+1u];
                        dp_p=(((uint32_t)f->bytes[l4+2u])<<8)|f->bytes[l4+3u];
                        if(pr==17u&&(sp==68u||dp_p==67u)&&f->length>=l4+9u)aux=f->bytes[l4+8u];
                        else if(pr==6u&&f->length>=l4+14u)aux=f->bytes[l4+13u];
                    }}else if(pr==1u&&f->length>=l4+2u){{
                        sp=f->bytes[l4];dp_p=f->bytes[l4+1u];
                    }}
                }}else if(et==0x0806u&&f->length>=42){{
                    pr=(((uint32_t)f->bytes[20])<<8)|f->bytes[21];
                    sip=(((uint32_t)f->bytes[28])<<24)|(((uint32_t)f->bytes[29])<<16)|(((uint32_t)f->bytes[30])<<8)|f->bytes[31];
                    dip=(((uint32_t)f->bytes[38])<<24)|(((uint32_t)f->bytes[39])<<16)|(((uint32_t)f->bytes[40])<<8)|f->bytes[41];
                }}
                const uint32_t v[]={{en0_tx_log,et,f->length,pr,sp,dp_p,sip,dip,aux}};
                diag_line("EN0_TX n/et/len/proto/sp/dp/srcIp/dstIp/aux",v,9);
            }}
        }}'''
    edits = [(send, replacement)]
    edits.append((
        'static void transmit(){\n    for(unsigned budget=0;budget<16;budget++){',
        'static void transmit(){\n    bool any_sent=false;\n    for(unsigned budget=0;budget<4;budget++){',
    ))
    edits.append((
        '        if(!f){unlock();return;}',
        '        if(!f){unlock();break;}',
    ))
    edits.append((
        '        if(sent)netQueuePop(tx_queue,true);unlock();if(!sent)return;\n    }\n}',
        '        if(sent){const bool was_eapol=f->eapol;if(!was_eapol)any_sent=true;netQueuePop(tx_queue,true);unlock();if(was_eapol)return;}else{unlock();break;}\n'
        '    }\n'
        f'    if(any_sent){{dpFlushTx(dp,{{owner_io.owner,owner_io.read,owner_io.write}});(void)owner_io.read(owner_io.owner,{flush_reg});}}\n'
        '}',
    ))
    edits.append((
        '        if(f->eapol&&live&&!dp.txReady){unlock();return;}',
        '        if(f->eapol&&live&&(!dp.txReady||!tx_ready_ms||rx_now-tx_ready_ms<50ull)){unlock();return;}',
    ))
    if oem_target_pdev or oem_tcl_v1:
        dp_state = 'static Dp dp;'
        begin = '        sta.note=sta_notice;sta.report=station_report;sta.ctx=owner_io.owner;staBegin(sta,o,environment,now);'
        response = '            uint32_t facts[9];for(unsigned i=0;i<9;i++)facts[i]=wmiGet(reply,i);'
        tx_setup = '''    if(current&&sta.vdevUp&&!dp.txReady){
        dpTxSetupPeer(dp,{owner_io.owner,owner_io.read,owner_io.write},link.options.vdevId,kDpPdevSingle,httPeerMapOf(htt,link.options.vdevId,sta.bssid));
    }'''
        if oem_tcl_v1:
            tx_replace = '''    if(current&&sta.vdevUp&&!dp.txReady&&tx_target_pdev){
        const HttPeerMap *pm=httPeerMapOf(htt,link.options.vdevId,sta.bssid);
        {const uint32_t pv[]={0u,pm?pm->type:0,pm?pm->peerId:0,pm?pm->hwPeerId:0,pm?pm->astHash:0,pm?(uint32_t)pm->hasSearch:0};diag_line("TX_LMAC_PM lmac/type/pid/hwpid/hash/has",pv,6);}
        if(!dp.programmed)dpProgram(dp,{owner_io.owner,owner_io.read,owner_io.write});
        dpTxSetupPeer(dp,{owner_io.owner,owner_io.read,owner_io.write},link.options.vdevId,kDpPdevSingle,pm);
    }'''
        else:
            tx_replace = '''    if(current&&sta.vdevUp&&!dp.txReady&&tx_target_pdev){
        dpTxSetupPeer(dp,{owner_io.owner,owner_io.read,owner_io.write},link.options.vdevId,tx_target_pdev,httPeerMapOf(htt,link.options.vdevId,sta.bssid));
    }'''
        edits.extend([
            (dp_state, dp_state + '\nstatic uint32_t tx_target_pdev;'),
            (begin, '        tx_target_pdev=0;\n' + begin),
            (response, response + '''
            if(station_began&&sta.step==kStaVdevStart&&sta.vdevStartSent&&facts[1]==0&&facts[2]==0)
                tx_target_pdev=(facts[3]==kWmiVdevStartOk)?(facts[6]+1u):0;'''),
            (tx_setup, tx_replace),
        ])
        diag_anchor = '    diag_line("TX_DESC metadata-only words2..7",desc,6);'
        diag_extra = diag_anchor + '''
    const uint32_t desc01[]={dpdetail::get32(dp.tcl.va+0),dpdetail::get32(dp.tcl.va+4)};
    diag_line("TX_DESC_W01 busLo/hiRbmCookie",desc01,2);
    const uint32_t wbm_sum[]={
        dp.st.lastTxSource,dp.st.lastTxReason,dp.st.txNotAcked,dp.st.txFwReleased,dp.st.txBadCookie,
        dp.st.rxEntries,dp.st.excEntries
    };
    diag_line("WBM_SUM src/rsn/nAck/fwRel/badC/rx/exc",wbm_sum,7);
    const uint32_t wbm_alt[]={
        owner_io.read(owner_io.owner,kDpWbm2Sw0R2+1u*kDpWbm2SwR2Stride),
        owner_io.read(owner_io.owner,kDpWbm2Sw0R2+1u*kDpWbm2SwR2Stride+4u),
        owner_io.read(owner_io.owner,kDpWbm2Sw0R2+2u*kDpWbm2SwR2Stride),
        owner_io.read(owner_io.owner,kDpWbm2Sw0R2+2u*kDpWbm2SwR2Stride+4u),
        owner_io.read(owner_io.owner,kDpWbm2Sw0R2+4u*kDpWbm2SwR2Stride),
        owner_io.read(owner_io.owner,kDpWbm2Sw0R2+4u*kDpWbm2SwR2Stride+4u)
    };
    diag_line("WBM_ALT sw1H/sw1T/sw2H/sw2T/sw4H/sw4T",wbm_alt,6);
    if(dp.st.txFrames&&(dp.st.txCompletions<dp.st.txFrames||(!dp.st.txAcked&&!dp.st.txFwReleased))){
        const uint32_t bhi=owner_io.read(owner_io.owner,0x28u);
        const uint32_t cepwr_tx[]={
            owner_io.read(owner_io.owner,0x1e04040u),owner_io.read(owner_io.owner,0x3004u),
            owner_io.read(owner_io.owner,0x3278u),
            bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x28u):0xffffffffu,
            bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x30u):0xffffffffu,
            bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x34u):0xffffffffu,
            bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x38u):0xffffffffu,
            bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x3cu):0xffffffffu,link.events
        };
        diag_line("CEPWR_TX scratch/wake/win/ee/err/d1/d2/d3/ev",cepwr_tx,9);
        const uint32_t dp_ring_ro[]={
            owner_io.read(owner_io.owner,kDpIdleLinkR2),
            owner_io.read(owner_io.owner,kDpIdleLinkR2+4u),
            owner_io.read(owner_io.owner,kDpSw2WbmR2),
            owner_io.read(owner_io.owner,kDpSw2WbmR2+4u),
            owner_io.read(owner_io.owner,kUnitTcl),
            owner_io.read(owner_io.owner,kUnitWbm)
        };
        diag_line("DP_RING_RO idlH/idlT/s2wH/s2wT/tcl0/wbm0",dp_ring_ro,6);}'''
        edits.append((diag_anchor, diag_extra))
    edits.append((
        'static uint64_t control_session,profile_revision,join_revision;',
        'static uint64_t control_session,profile_revision,join_revision;\n'
        'static uint64_t rx_now,tx_ready_ms,m1_last_ms;\n'
        'static uint32_t m1_tx_seen,m1_pend_len,m1_pend_gen;\n'
        'static uint8_t m1_pend_src[6],m1_pend_pdu[512];\n'
        'static bool m3_seen_flag;'
    ))
    edits.append((
        'static EldenPortableIo owner_io;',
        'static EldenPortableIo owner_io;\n'
        'static void (*raw_io_write)(void *,uint32_t,uint32_t);\n'
        'static void barrier_io_write(void *ctx,uint32_t address,uint32_t value){\n'
        '#if defined(__aarch64__)\n'
        '    __asm__ volatile("dsb oshst" ::: "memory");\n'
        '#else\n'
        '    __atomic_thread_fence(__ATOMIC_RELEASE);\n'
        '#endif\n'
        '    raw_io_write(ctx,address,value);\n'
        '}'
    ))
    edits.append((
        'prepared=1;owner_io=*io;arenaInit(arena,(uint8_t *)cpu,bus,bytes);',
        'prepared=1;owner_io=*io;raw_io_write=owner_io.write;owner_io.write=barrier_io_write;'
        'arenaInit(arena,(uint8_t *)cpu,bus,bytes);'
    ))
    edits.append((
        'httFill(htt);const ChipIo chip{io->owner,io->read,io->write};',
        'httFill(htt);const ChipIo chip{owner_io.owner,owner_io.read,owner_io.write};'
    ))
    edits.append((
        '    linkRun(link,now);\n    if(link.step==kLinkHandOff){',
        ('' if pure_piano_l45 else '    if(link.step==kLinkRxRings&&owner_io.read(owner_io.owner,0x3004u)==0u){owner_io.write(owner_io.owner,0x3004u,1u);uint64_t wt0,wt1;__asm__ volatile("mrs %0, cntpct_el0":"=r"(wt0));do{__asm__ volatile("mrs %0, cntpct_el0":"=r"(wt1));}while(wt1-wt0<96000ULL);}\n') +
        '    {static uint64_t htt_stall_ms;static uint32_t htt_kick_logs;\n'
        '     if((link.step==kLinkRxRings||link.step==kLinkHttVersion)&&link.httEndpoint>0&&link.httEndpoint<int(kHtcEndpoints)){\n'
        '         const auto &hep=link.htc.ep[link.httEndpoint];\n'
        '         const int hpi=ceIndexOf(hep.ulPipe);\n'
        '         if(hep.used&&hpi>=0&&ce.pipes[hpi].hasSrc){\n'
        '             const CeRing &hsrc=ce.pipes[hpi].src;\n'
        '             if(hsrc.taken!=hsrc.ours){\n'
        '                 if(!htt_stall_ms)htt_stall_ms=now;\n'
        '                 else if(now>=htt_stall_ms+150ull){\n'
        '                     if((owner_io.read(owner_io.owner,0x3004u)&1u)==0u){owner_io.write(owner_io.owner,0x3004u,1u);uint64_t wt0,wt1;__asm__ volatile("mrs %0, cntpct_el0":"=r"(wt0));do{__asm__ volatile("mrs %0, cntpct_el0":"=r"(wt1));}while(wt1-wt0<96000ULL);}\n'
        '                     cedetail::chipWrite(ce,link.io,hsrc.r2,cedetail::pointerOf(hsrc,hsrc.ours));\n'
        '                     htt_stall_ms=now;\n'
        '                     if(htt_kick_logs<8u){++htt_kick_logs;const uint32_t kv[]={htt_kick_logs,(uint32_t)link.step,hsrc.taken,hsrc.ours,link.options.htt?link.options.htt->announced:0u};diag_line("HTT_CE_REKICK n/step/taken/ours/ann",kv,5);}\n'
        '                 }\n'
        '             }else{htt_stall_ms=0;}\n'
        '         }\n'
        '     }else{htt_stall_ms=0;}}\n'
        '    linkRun(link,now);\n'
        '    {static unsigned scan_ce_diag;if(!scan_ce_diag&&(link.step==612||link.error==-4)){\n'
        '      scan_ce_diag=1;\n'
        '      const ChipIo cio{owner_io.owner,owner_io.read,owner_io.write};\n'
        '      const int cp0=ceIndexOf(0),cp1=ceIndexOf(1),cp2=ceIndexOf(2),cp3=ceIndexOf(3),cp4=ceIndexOf(4);\n'
        '      const CePipe *p0=cp0>=0?&ce.pipes[cp0]:nullptr,*p1=cp1>=0?&ce.pipes[cp1]:nullptr;\n'
        '      const CePipe *p2=cp2>=0?&ce.pipes[cp2]:nullptr,*p3=cp3>=0?&ce.pipes[cp3]:nullptr,*p4=cp4>=0?&ce.pipes[cp4]:nullptr;\n'
        '      const uint32_t cw[]={cio.read(cio.ctx,0x3278),\n'
        '        p0?cio.read(cio.ctx,p0->src.r2):0,p0?cio.read(cio.ctx,p0->src.r2+4):0,\n'
        '        p3?cio.read(cio.ctx,p3->src.r2):0,p3?cio.read(cio.ctx,p3->src.r2+4):0,\n'
        '        p4?cio.read(cio.ctx,p4->src.r2):0,p4?cio.read(cio.ctx,p4->src.r2+4):0,\n'
        '        p1?cio.read(cio.ctx,p1->dst.r2):0,p1?cio.read(cio.ctx,p1->dst.r2+4):0,\n'
        '        p2?cio.read(cio.ctx,p2->dst.r2):0,p2?cio.read(cio.ctx,p2->dst.r2+4):0,\n'
        '        p2?cio.read(cio.ctx,p2->status.r2):0,p2?cio.read(cio.ctx,p2->status.r2+4):0};\n'
        '      diag_line("CEWIN_SCAN win/c0hp/c0tp/c3hp/c3tp/c4hp/c4tp/d1hp/d1tp/d2hp/d2tp/s2hp/s2tp",cw,13);\n'
        '      const uint32_t cpw[]={cio.read(cio.ctx,0x1e04040),cio.read(cio.ctx,0x3008),cio.read(cio.ctx,0x38),cio.read(cio.ctx,0x48),cio.read(cio.ctx,0x3004),link.events};\n'
        '      diag_line("CEPWR_SCAN scratch/reset/mhictrl/mhistat/wake/ev",cpw,6);\n'
        '    }}\n'
        '    static uint32_t rescan_tries;static uint64_t rescan_at;\n'
        '    if(link.scan.count>0){rescan_tries=0;rescan_at=0;}\n'
        '    const bool need_rescan=!stopping&&!disabled&&link.ready.seen&&link.endpoint>0&&link.scan.count==0&&rescan_tries<3u&&\n'
        '        ((link.step==kLinkHandOff&&link.scanCompleted)||(link.step==kLinkDone)||(link.step==kLinkStopped&&link.error==kLinkErrTransport));\n'
        '    if(need_rescan){\n'
        '        if(!rescan_at){rescan_at=now+1000ull;}\n'
        '        else if(now>=rescan_at){\n'
        '            const int prev_step=link.step,prev_err=link.error;\n'
        '            const bool need_vdev=(prev_step==kLinkDone||link.deleted);\n'
        '            if(link.httEndpoint>0&&link.httEndpoint<int(kHtcEndpoints)){\n'
        '                const auto &ep=link.htc.ep[link.httEndpoint];\n'
        '                const int hp=ceIndexOf(ep.ulPipe);\n'
        '                if(ep.used&&hp>=0&&ce.pipes[hp].hasSrc){\n'
        '                    const CeRing &src=ce.pipes[hp].src;\n'
        '                    if(src.taken!=src.ours)\n'
        '                        cedetail::chipWrite(ce,link.io,src.r2,cedetail::pointerOf(src,src.ours));\n'
        '                }\n'
        '            }\n'
        '            ++rescan_tries;rescan_at=0;\n'
        '            link.error=kLinkErrNone;link.failedStep=0;\n'
        '            link.request.scanId=kWmiScanId+2u+rescan_tries;\n'
        '            link.scanStarted=false;link.scanCompleted=false;link.scanTimedOut=false;link.scanReason=0;\n'
        '            if(need_vdev){\n'
        '                link.deleted=false;link.stopped=false;link.settle=0;\n'
        '                const bool need_htt_rings=link.options.htt&&link.options.htt->announced<kHttRings;\n'
        '                if(need_htt_rings){link.srngSent=0;link.options.htt->announced=0;for(uint32_t ri=0;ri<kHttRings;++ri)link.options.htt->ring[ri].announced=false;}\n'
        '                link.round=need_htt_rings?0:1;\n'
        '                link.rounds[link.round].ran=true;\n'
        '                linkdetail::enter(link,kLinkVdev,now);\n'
        '                link.pending=kLinkSendVdev;\n'
        '            }else{\n'
        '                link.round=1;link.rounds[1].ran=true;\n'
        '                linkdetail::enter(link,kLinkScanStart,now);\n'
        '                link.pending=kLinkSendScan;\n'
        '            }\n'
        '            if(link.endpoint>0&&link.endpoint<int(kHtcEndpoints)){\n'
        '                const auto &wep=link.htc.ep[link.endpoint];\n'
        '                const int wp=ceIndexOf(wep.ulPipe);\n'
        '                if(wep.used&&wp>=0&&ce.pipes[wp].hasSrc){\n'
        '                    const CeRing &wsrc=ce.pipes[wp].src;\n'
        '                    if(wsrc.taken!=wsrc.ours)\n'
        '                        cedetail::chipWrite(ce,link.io,wsrc.r2,cedetail::pointerOf(wsrc,wsrc.ours));\n'
        '                }\n'
        '            }\n'
        '            const uint32_t rv[]={rescan_tries,(uint32_t)prev_step,(uint32_t)prev_err,link.scan.count};\n'
        '            diag_line("RESCAN_ARM tries/step/err/bss",rv,4);\n'
        '        }\n'
        '    }else{rescan_at=0;}\n'
        '    if(link.step!=kLinkHandOff&&link.scan.count>0){\n'
        '        lock();const bool pending_scan=scan_pending;scan_pending=false;unlock();\n'
        '        if(pending_scan&&callbacks.scan_done)callbacks.scan_done();\n'
        '    }\n'
        '    if(link.step==kLinkHandOff&&!need_rescan){'
    ))
    edits.append((
        '    out->freq_mhz=e.freq;out->signal_dbm=(int8_t)e.rssi;out->caps=e.capability;out->beacon_int=e.beaconInterval;',
        '    out->freq_mhz=e.freq;out->signal_dbm=(int8_t)e.rssi;out->caps=e.capability;out->beacon_int=e.beaconInterval;\n'
        '    {const uint64_t age=(e.lastSeenMs&&rx_now>=e.lastSeenMs)?(rx_now-e.lastSeenMs):0ull;'
        'out->age_ms=age>0xffffffffull?0xffffffffu:(uint32_t)age;}',
    ))
    edits.append((
        '    lock();const bool cached_scan=scan_pending;scan_pending=false;unlock();\n'
        '    if(cached_scan&&callbacks.scan_done)callbacks.scan_done();',
        '    static uint64_t last_hw_scan_ms;\n'
        '    lock();const bool cached_scan=scan_pending;scan_pending=false;unlock();\n'
        '    if(cached_scan){\n'
        '        const uint8_t *keep_bssid=live?sta.bssid:nullptr;\n'
        '        const uint32_t pruned=scanPruneStale(link.scan,now,180000ull,keep_bssid);\n'
        '        const bool can_hw_scan=!stopping&&!disabled&&!live&&(!station_began||staFinished(sta))&&'
        'link.step==kLinkHandOff&&(!last_hw_scan_ms||now>=last_hw_scan_ms+15000ull);\n'
        '        if(can_hw_scan){\n'
        '            last_hw_scan_ms=now;\n'
        '            link.error=kLinkErrNone;link.failedStep=0;\n'
        '            link.request.scanId+=1u;if(link.request.scanId<kWmiScanId)link.request.scanId=kWmiScanId+16u;\n'
        '            link.scanStarted=false;link.scanCompleted=false;link.scanTimedOut=false;link.scanReason=0;\n'
        '            link.round=1;link.rounds[1].ran=true;\n'
        '            linkdetail::enter(link,kLinkScanStart,now);\n'
        '            link.pending=kLinkSendScan;\n'
        '            scan_notice=false;\n'
        '            const uint32_t sv[]={link.request.scanId,pruned,link.scan.count};\n'
        '            diag_line("WAKE_RESCAN id/pruned/bss",sv,3);\n'
        '        }else if(callbacks.scan_done){callbacks.scan_done();}\n'
        '    }',
    ))
    edits.append((
        '    return link.step==kLinkStopped?(link.error?link.error:-5):0;',
        '    return (link.step==kLinkStopped&&!need_rescan)?(link.error?link.error:-5):0;',
    ))
    edits.append((
        '    dpPoll(dp,{owner_io.owner,owner_io.read,owner_io.write},receive);',
        '    rx_now=now;static bool aged_snap_logged;if(dp.txReady&&sta.vdevUp){if(!tx_ready_ms)tx_ready_ms=now;'
        'if(m1_pend_len&&!m3_seen_flag&&!m1_last_ms){'
        'lock();const uint64_t rsess=control_session;const uint32_t rgen=generation;unlock();'
        'if(rsess&&rgen==m1_pend_gen){'
        'uint8_t rmsg[PIANO_WIFI_8021X_MSG_MAX];'
        'const uint32_t rn=netBuildEapolRx(rmsg,sizeof(rmsg),++message_sequence,rgen,m1_pend_src,m1_pend_pdu,m1_pend_len);'
        'const uint32_t rlen=m1_pend_len;m1_pend_len=0;'
        'const int rrc=rn?send_message(rsess,rmsg,rn):-11;'
        'if(rrc==0){m1_last_ms=now;m1_tx_seen=dp.st.txEapol;}'
        'const uint32_t rv[]={rlen,(uint32_t)rrc,rgen,(uint32_t)dp.txReady};diag_line("EAPOL_M1_REPLAY len/rc/gen/ready",rv,4);'
        '}else if(!rsess||rgen!=m1_pend_gen){m1_pend_len=0;}}'
        '}else{tx_ready_ms=0;aged_snap_logged=false;}'
        '{static unsigned short txAge[80];for(unsigned bi=0;bi<kDpTxBuffers&&bi<80;++bi){if(dp.tx[bi].busy){if(txAge[bi]<65535u&&++txAge[bi]==120u){'
        'const uint32_t av[]={bi,txAge[bi],dp.st.txFrames,dp.st.txCompletions};diag_line("TX_SLOT_AGED bi/age/txF/txC",av,4);'
        'if(bi==0u&&!aged_snap_logged){aged_snap_logged=true;'
        'const uint32_t ts[]={dp.tcl.ours,dp.tcl.theirs?*dp.tcl.theirs:0xffffffffu,dp.txComp.ours,dp.txComp.theirs?*dp.txComp.theirs:0xffffffffu,'
        'owner_io.read(owner_io.owner,dp.tcl.r2),owner_io.read(owner_io.owner,dp.tcl.r2+4u),'
        'owner_io.read(owner_io.owner,dp.txComp.r2),owner_io.read(owner_io.owner,dp.txComp.r2+4u)};'
        'diag_line("TCL_STALL tclO/tclT/wbmO/wbmT/tclH/tclP/wbmH/wbmP",ts,8);'
        'const uint32_t bhi=owner_io.read(owner_io.owner,0x28u);'
        'const uint32_t cp[]={owner_io.read(owner_io.owner,0x1e04040u),owner_io.read(owner_io.owner,0x3004u),owner_io.read(owner_io.owner,0x3278u),'
        'bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x28u):0xffffffffu,bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x30u):0xffffffffu,'
        'bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x34u):0xffffffffu,bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x38u):0xffffffffu,'
        'bhi<0x10000u?owner_io.read(owner_io.owner,bhi+0x3cu):0xffffffffu,link.events};'
        'diag_line("CEPWR_TX scratch/wake/win/ee/err/d1/d2/d3/ev",cp,9);'
        'const uint32_t dr[]={owner_io.read(owner_io.owner,kDpIdleLinkR2),owner_io.read(owner_io.owner,kDpIdleLinkR2+4u),'
        'owner_io.read(owner_io.owner,kDpSw2WbmR2),owner_io.read(owner_io.owner,kDpSw2WbmR2+4u),'
        'owner_io.read(owner_io.owner,kUnitTcl),owner_io.read(owner_io.owner,kUnitWbm)};'
        'diag_line("DP_RING_RO idlH/idlT/s2wH/s2wT/tcl0/wbm0",dr,6);}'
        '}}else txAge[bi]=0;}dpPoll(dp,{owner_io.owner,owner_io.read,owner_io.write},receive);}'
    ))
    rx_old="""        uint8_t message[PIANO_WIFI_8021X_MSG_MAX];
        const uint32_t n=netBuildEapolRx(message,sizeof(message),++message_sequence,generation,frame+6,frame+14,bytes-14);
        const auto kind=netEapolKind(frame+14,bytes-14);
        uint32_t facts[]={kind.message,bytes-14,(uint32_t)dp.txReady,(uint32_t)sta.vdevUp};diag_line("EAPOL_RX message/bytes/TXready/up",facts,4);
        if(n)(void)send_message(session,message,n);"""
    rx_new="""        static uint32_t m1_gen=0;
        if(!sta.vdevUp||m1_gen!=generation){if(m1_gen!=generation){m1_gen=generation;m1_pend_len=0;}m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;}
        uint32_t eapol_bytes=bytes-14;
        const uint32_t eapol_len=4u+(((uint32_t)frame[16]<<8)|frame[17]);
        if(eapol_len>=4&&eapol_len<eapol_bytes)eapol_bytes=eapol_len;
        const uint32_t info=bytes>=21?(((uint32_t)frame[19]<<8)|frame[20]):0;
        const bool is_m1=(info&0x0088u)==0x0088u&&!(info&0x0100u);
        const bool is_m3=(info&0x01c8u)==0x01c8u;
        if(is_m1){
            const uint64_t m1_guard=4000ull;
            const bool tx_inflight=dp.st.txEapol>dp.st.txCompletions&&m1_last_ms&&(rx_now-m1_last_ms<4000ull);
            const bool early_hold=session&&(!dp.txReady||!sta.vdevUp)&&!m3_seen_flag&&!m1_last_ms&&eapol_bytes<=sizeof(m1_pend_pdu);
            if(early_hold){
                for(unsigned i=0;i<6;++i)m1_pend_src[i]=frame[6+i];
                for(unsigned i=0;i<eapol_bytes;++i)m1_pend_pdu[i]=frame[14+i];
                m1_pend_len=eapol_bytes;m1_pend_gen=generation;
                const uint32_t hv[]={eapol_bytes,(uint32_t)dp.txReady,(uint32_t)sta.vdevUp,generation};
                diag_line("EAPOL_M1_HOLD bytes/ready/up/gen",hv,4);return;
            }
            const bool skip=!session||!dp.txReady||!sta.vdevUp||m3_seen_flag||tx_inflight||(m1_last_ms&&rx_now-m1_last_ms<m1_guard);
            if(skip){const uint32_t sv[]={(uint32_t)(session!=0),(uint32_t)dp.txReady,(uint32_t)sta.vdevUp,(uint32_t)(m1_last_ms?rx_now-m1_last_ms:0)};diag_line("EAPOL_M1_SKIP sess/ready/up/dt",sv,4);return;}
        }
        if(is_m3){m3_seen_flag=true;m1_pend_len=0;}
        uint8_t message[PIANO_WIFI_8021X_MSG_MAX];
        const uint32_t n=netBuildEapolRx(message,sizeof(message),++message_sequence,generation,frame+6,frame+14,eapol_bytes);
        const auto kind=netEapolKind(frame+14,eapol_bytes);
        uint32_t facts[]={kind.message,eapol_bytes,(uint32_t)dp.txReady,(uint32_t)sta.vdevUp};diag_line("EAPOL_RX message/bytes/TXready/up",facts,4);
        const int send_rc=n?send_message(session,message,n):-11;
        if(is_m1&&send_rc==0){m1_last_ms=rx_now;m1_tx_seen=dp.st.txEapol;}"""
    edits.append((rx_old,rx_new))
    edits.append((
        '    if(pending&&connected&&sent&&ready&&(!station_began||staFinished(sta))){',
        '    static uint64_t first_join_ready_ms=0;\n'
        '    if(pending&&connected&&sent&&ready&&!station_began&&!first_join_ready_ms){first_join_ready_ms=now+400ull;}\n'
        '    if(pending&&connected&&sent&&ready&&(!station_began||staFinished(sta))&&(station_began||now>=first_join_ready_ms)){',
    ))
    edits.append((
        '    if(what==kStaRepPeerAssocConf||what==kStaRepStartResp){',
        '    if(what==kStaRepPeerAssocConf||what==kStaRepStartResp||what==kStaRepDisconnect){',
    ))
    edits.append((
        '    if(error)push_reply(request.seq,request.type,-error);\n    netWipeRequest(request);unlock();return error;',
        '    const bool was_eapol_req=request.kind==kNetReqEapol;\n'
        '    const uint32_t eapol_req_v[]={request.generation,request.pduLength,(uint32_t)snapshot.state,(uint32_t)error};\n'
        '    if(error)push_reply(request.seq,request.type,-error);\n'
        '    netWipeRequest(request);unlock();\n'
        '    if(was_eapol_req)diag_line("EAPOL_PORT_RX gen/len/state/err",eapol_req_v,4);\n'
        '    return error;',
    ))
    edits.append((
        '    if(sta.outLength){const int rc=linkSendWmi(link,sta.out,sta.outLength);if(rc==1)staSent(sta,now);}',
        '    static uint64_t wmi_out_wait_ms,wmi_out_next_ms;\n'
        '    if(!sta.outLength){wmi_out_wait_ms=0;wmi_out_next_ms=0;}\n'
        '    else{\n'
        '        if(!wmi_out_wait_ms)wmi_out_wait_ms=now;\n'
        '        if(!wmi_out_next_ms||now>=wmi_out_next_ms){\n'
        '            const int rc=linkSendWmi(link,sta.out,sta.outLength);\n'
        '            if(rc==1){staSent(sta,now);wmi_out_wait_ms=0;wmi_out_next_ms=0;}\n'
        '            else if(rc==0){\n'
        '                wmi_out_next_ms=now+200ull;\n'
        '                if(link.endpoint>0&&link.endpoint<int(kHtcEndpoints)){\n'
        '                    const int wp=ceIndexOf(link.htc.ep[link.endpoint].ulPipe);\n'
        '                    if(wp>=0&&ce.pipes[wp].hasSrc){\n'
        '                        const CeRing &wsrc=ce.pipes[wp].src;\n'
        '                        if(wsrc.taken!=wsrc.ours)\n'
        '                            cedetail::chipWrite(ce,link.io,wsrc.r2,cedetail::pointerOf(wsrc,wsrc.ours));\n'
        '                    }\n'
        '                }\n'
        '                if(sta.step==kStaTeardown&&now>=wmi_out_wait_ms+2500ull){\n'
        '                    const int32_t ep_cr=(link.endpoint>0&&link.endpoint<int(kHtcEndpoints))?link.htc.ep[link.endpoint].credits:-1;\n'
        '                    const uint32_t tv[]={sta.tdPhase,(uint32_t)ep_cr,link.creditWaits,link.events};\n'
        '                    diag_line("TEARDOWN_CREDIT_ABORT phase/cred/wait/ev",tv,4);\n'
        '                    sta.outLength=0;sta.teardownWait=0;\n'
        '                    sta.step=sta.error?kStaStopped:kStaDone;\n'
        '                    if(sta.note)sta.note(sta.ctx,sta.step,staStepName(sta.step));\n'
        '                    wmi_out_wait_ms=0;wmi_out_next_ms=0;\n'
        '                }\n'
        '            }else{sta.outLength=0;wmi_out_wait_ms=0;wmi_out_next_ms=0;}\n'
        '        }\n'
        '    }',
    ))
    edits.append((
        '    if(staFinished(sta)&&sta.error&&!network_notified){\n'
        '        network_notified=1;notice(sta.failedStep,"station ended with a protocol failure");\n'
        '        if(callbacks.connect_done)callbacks.connect_done(NW_RES_FAILED);\n'
        '    }',
        '    static uint32_t rejoin_tries;static uint64_t rejoin_at,rejoin_rev;\n'
        '    static uint64_t hs_arm_ms;static uint32_t hs_eapol_tx;\n'
        '    if(sta.authorized||join_revision!=rejoin_rev){rejoin_tries=0;rejoin_at=0;rejoin_rev=join_revision;}\n'
        '    if(sta.step==kStaAssociated&&!sta.authorized&&!sta.stopAsked&&!stopping&&!disabled&&dp.txReady&&rejoin_tries<3u){\n'
        '        if(dp.st.txEapol>hs_eapol_tx){\n'
        '            if(!hs_arm_ms){hs_arm_ms=now;}\n'
        '            else if(now>=hs_arm_ms+8000ull){\n'
        '                const uint32_t hv[]={rejoin_tries,dp.st.txEapol,dp.st.txCompletions,link.events};\n'
        '                diag_line("HANDSHAKE_STALL tries/txEapol/done/ev",hv,4);\n'
        '                hs_arm_ms=0;hs_eapol_tx=dp.st.txEapol;\n'
        '                stadetail::beginTeardown(sta,now);\n'
        '                if(link.endpoint>0&&link.endpoint<int(kHtcEndpoints)&&link.htc.ep[link.endpoint].credits<=2)\n'
        '                    sta.tdPhase=1;\n'
        '            }\n'
        '        }else{hs_arm_ms=0;}\n'
        '    }else{hs_arm_ms=0;hs_eapol_tx=dp.st.txEapol;}\n'
        '    if(staFinished(sta)&&!sta.authorized&&!sta.stopAsked&&!sta.badKey&&!bad_key&&!stopping&&!disabled&&rejoin_tries<3u){\n'
        '        if(!rejoin_at){rejoin_at=now+1500ull;}\n'
        '        else if(now>=rejoin_at){\n'
        '            const int32_t cur_cr=(link.endpoint>0&&link.endpoint<int(kHtcEndpoints))?link.htc.ep[link.endpoint].credits:0;\n'
        '            if(cur_cr<2){\n'
        '                if(link.endpoint>0&&link.endpoint<int(kHtcEndpoints)){\n'
        '                    const int wp=ceIndexOf(link.htc.ep[link.endpoint].ulPipe);\n'
        '                    if(wp>=0&&ce.pipes[wp].hasSrc){\n'
        '                        const CeRing &wsrc=ce.pipes[wp].src;\n'
        '                        if(wsrc.taken!=wsrc.ours)\n'
        '                            cedetail::chipWrite(ce,link.io,wsrc.r2,cedetail::pointerOf(wsrc,wsrc.ours));\n'
        '                    }\n'
        '                }\n'
        '                rejoin_at=now+500ull;\n'
        '            }else{\n'
        '            uint32_t new_gen=0;bool armed=false;\n'
        '            lock();\n'
        '            if(profile_set&&control_session&&!profile_pending&&!leave_pending){\n'
        '                ++generation;if(!generation)++generation;\n'
        '                new_gen=generation;\n'
        '                profile_pending=true;profile_sent=false;profile_offered=false;profile_ready=false;\n'
        '                link_sent=false;authorize_pending=false;netKeysReset(keys);group_completed=false;\n'
        '                dpTxStop(dp);for(uint32_t ti=0;ti<kDpTxBuffers;++ti)dp.tx[ti].busy=false;\n'
        '                tx_target_pdev=0;tx_ready_ms=0;m1_last_ms=0;m1_tx_seen=0;m1_pend_len=0;m3_seen_flag=false;\n'
        '                armed=true;\n'
        '            }\n'
        '            unlock();\n'
        '            if(armed){\n'
        '                ++rejoin_tries;rejoin_at=0;\n'
        '                const uint32_t rv[]={rejoin_tries,new_gen,(uint32_t)sta.disconnect,sta.disconnectReason};\n'
        '                diag_line("REJOIN_ARM tries/gen/disc/reason",rv,4);\n'
        '            }else{rejoin_at=now+500ull;}\n'
        '            }\n'
        '        }\n'
        '    }else{rejoin_at=0;}\n'
        '    if(staFinished(sta)&&sta.error&&!network_notified){\n'
        '        network_notified=1;notice(sta.failedStep,"station ended with a protocol failure");\n'
        '        if(callbacks.connect_done)callbacks.connect_done((sta.badKey||bad_key)?NW_RES_BAD_KEY:NW_RES_FAILED);\n'
        '    }',
    ))
    edits.append((
        '}else if(live&&sta.authorized&&callbacks.rx){callbacks.rx(frame,bytes);}',
        '}else if(live&&sta.authorized&&callbacks.rx){\n'
        '        static unsigned en0_rx_log,en0_rx_arp,en0_rx_v6;\n'
        '        if(bytes>=14){\n'
        '            const uint32_t et=(((uint32_t)frame[12])<<8)|frame[13];\n'
        '            const bool log_it=(et==0x0800u&&en0_rx_log<32)||(et==0x0806u&&en0_rx_arp<4)||(et==0x86ddu&&en0_rx_v6<2);\n'
        '            if(log_it){\n'
        '                if(et==0x0806u)++en0_rx_arp;\n'
        '                else if(et==0x86ddu)++en0_rx_v6;\n'
        '                ++en0_rx_log;\n'
        '                uint32_t pr=0,sp=0,dp_p=0,sip=0,dip=0,aux=0;\n'
        '                if(et==0x0800u&&bytes>=34){\n'
        '                    const uint32_t ihl=((uint32_t)(frame[14]&0x0fu))*4u;\n'
        '                    const uint32_t l4=14u+(ihl>=20u?ihl:20u);\n'
        '                    pr=frame[23];\n'
        '                    sip=(((uint32_t)frame[26])<<24)|(((uint32_t)frame[27])<<16)|(((uint32_t)frame[28])<<8)|frame[29];\n'
        '                    dip=(((uint32_t)frame[30])<<24)|(((uint32_t)frame[31])<<16)|(((uint32_t)frame[32])<<8)|frame[33];\n'
        '                    if((pr==17u||pr==6u)&&bytes>=l4+4u){\n'
        '                        sp=(((uint32_t)frame[l4])<<8)|frame[l4+1u];\n'
        '                        dp_p=(((uint32_t)frame[l4+2u])<<8)|frame[l4+3u];\n'
        '                        if(pr==17u&&(sp==67u||dp_p==68u)&&bytes>=l4+28u){\n'
        '                            const uint32_t op=frame[l4+8u];\n'
        '                            const uint32_t yi=(((uint32_t)frame[l4+24u])<<24)|(((uint32_t)frame[l4+25u])<<16)|(((uint32_t)frame[l4+26u])<<8)|frame[l4+27u];\n'
        '                            if(yi)dip=yi;\n'
        '                            aux=(op<<8)|(yi?1u:0u);\n'
        '                        }else if(pr==6u&&bytes>=l4+14u){\n'
        '                            aux=frame[l4+13u];\n'
        '                        }\n'
        '                    }else if(pr==1u&&bytes>=l4+2u){\n'
        '                        sp=frame[l4];dp_p=frame[l4+1u];\n'
        '                    }\n'
        '                }else if(et==0x0806u&&bytes>=42){\n'
        '                    pr=(((uint32_t)frame[20])<<8)|frame[21];\n'
        '                    sip=(((uint32_t)frame[28])<<24)|(((uint32_t)frame[29])<<16)|(((uint32_t)frame[30])<<8)|frame[31];\n'
        '                    dip=(((uint32_t)frame[38])<<24)|(((uint32_t)frame[39])<<16)|(((uint32_t)frame[40])<<8)|frame[41];\n'
        '                }\n'
        '                const uint32_t v[]={en0_rx_log,et,bytes,pr,sp,dp_p,sip,dip,aux};\n'
        '                diag_line("EN0_RX n/et/len/proto/sp/dp/srcIp/dstIp/aux",v,9);\n'
        '            }\n'
        '        }\n'
        '        callbacks.rx(frame,bytes);}'
    ))
    if shadow_v3 and ce_only_shadow_v3:
        edits.append((
            'extern "C" void elden_wifi_station_disconnect(void){',
            'extern "C" int elden_wifi_shadow_v3_install(void *ab){\n'
            '    static const uint32_t kShadowV3[7]={\n'
            '        0x01b80400u, 0x01b83400u, 0x01b8340cu, 0x01b85400u, 0x01b8540cu,\n'
            '        0x01b86400u, 0x01b88400u,\n'
            '    };\n'
            '    if(ab){\n'
            '        auto *base=static_cast<uint8_t *>(ab);\n'
            '        *reinterpret_cast<const uint32_t **>(base+0x190)=kShadowV3;\n'
            '        *reinterpret_cast<uint32_t *>(base+0x198)=7u;\n'
            '    }\n'
            '    return elden_wifi_station_native_start();\n'
            '}\n'
            'extern "C" void elden_wifi_station_disconnect(void){',
        ))
    elif shadow_v3:
        edits.append((
            'extern "C" void elden_wifi_station_disconnect(void){',
            'extern "C" int elden_wifi_shadow_v3_install(void *ab){\n'
            '    static const uint32_t kShadowV3[16]={\n'
            '        0x00a46000u, 0x00a370ccu, 0x00a3b04cu, 0x00a3b08cu, 0x00a370e4u,\n'
            '        0x00a370b8u, 0x00a37010u, 0x00a3b020u, 0x00a3b0acu,\n'
            '        0x01b80400u, 0x01b83400u, 0x01b8340cu, 0x01b85400u, 0x01b8540cu,\n'
            '        0x01b86400u, 0x01b88400u,\n'
            '    };\n'
            '    if(ab){\n'
            '        auto *base=static_cast<uint8_t *>(ab);\n'
            '        *reinterpret_cast<const uint32_t **>(base+0x190)=kShadowV3;\n'
            '        *reinterpret_cast<uint32_t *>(base+0x198)=16u;\n'
            '    }\n'
            '    return elden_wifi_station_native_start();\n'
            '}\n'
            'extern "C" void elden_wifi_station_disconnect(void){',
        ))
    edits.append((
        '    if(e.rsnElementLength&&e.rsnElementLength<=64){for(unsigned i=0;i<e.rsnElementLength;i++)out->ie[n++]=e.rsnElement[i];}\n'
        '    out->ie_len=(uint16_t)n;unlock();return 0;',
        '    if(e.rsnElementLength&&e.rsnElementLength<=64&&n+e.rsnElementLength<=sizeof(out->ie)){for(unsigned i=0;i<e.rsnElementLength;i++)out->ie[n++]=e.rsnElement[i];}\n'
        '    if(e.rsnxeLength&&n+e.rsnxeLength<=sizeof(out->ie)){for(unsigned i=0;i<e.rsnxeLength;i++)out->ie[n++]=e.rsnxe[i];}\n'
        '    if(e.vendorIesLength&&n+e.vendorIesLength<=sizeof(out->ie)){for(unsigned i=0;i<e.vendorIesLength;i++)out->ie[n++]=e.vendorIes[i];}\n'
        '    out->ie_len=(uint16_t)n;unlock();return 0;',
    ))
    return derive(data, READY_SOURCE_SHA, edits)


def dp_header(data, *, single_pdev_bank=False, oem_index_bank=False, shadow_v3=False, pure_piano_l45=False):
    if sha(data) != DP_SOURCE_SHA:
        raise ValueError('OEM EAPOL critical patch requires the fixed donor Dp header')
    text = data.decode()
    if shadow_v3:
        text = replace_once(
            text,
            'inline void write(Dp &dp, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++dp.writes;\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'inline void write(Dp &dp, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++dp.writes;\n'
            '  if (dp.programmed) {\n'
            '    static const uint32_t kShadow[9] = {\n'
            '      0x00a46000u, 0x00a370ccu, 0x00a3b04cu, 0x00a3b08cu, 0x00a370e4u,\n'
            '      0x00a370b8u, 0x00a37010u, 0x00a3b020u, 0x00a3b0acu,\n'
            '    };\n'
            '    for (unsigned i = 0; i < 9u; ++i) {\n'
            '      if (address == kShadow[i]) { address = 0x08fcu + 4u * i; break; }\n'
            '    }\n'
            '  }\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'wave29z: shadow_reg_v3 BAR0 doorbell redirect',
        )
    elif not pure_piano_l45:
        text = replace_once(
            text,
            'inline void write(Dp &dp, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++dp.writes;\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'inline void write(Dp &dp, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++dp.writes;\n'
            '  if (address >= 0xfe0u && (io.read(io.ctx, 0x3004u) & 1u) == 0u) {\n'
            '    io.write(io.ctx, 0x3004u, 1u);\n'
            '    uint64_t wt0, wt1;\n'
            '    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(wt0));\n'
            '    do { __asm__ volatile("mrs %0, cntpct_el0" : "=r"(wt1)); } while (wt1 - wt0 < 96000ULL);\n'
            '  }\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'wave29x24: DP per-access PCIE_SOC_WAKE guard >= 0xFE0',
        )
    if oem_index_bank and not single_pdev_bank:
        raise ValueError('OEM index bank requires the single-PDEV station')
    if single_pdev_bank:
        # The installed TB322FC module clears vdev_id_check_en on attach.
        # Keep the existing station search mode and the descriptor's VDEV ID.
        bank = 'kDpBankStation & ~kDpBankVdevCheck'
        if oem_index_bank:
            # wave29r/29v/29x18 proven working bank config (ENCAP=ETH(2) | INDEX_LOOKUP_EN | ADDRY_EN)
            bank = '0x00000a04u'
        text = replace_once(
            text,
            '  write(dp, io, kDpTclBankConfig + 4 * dp.bank, kDpBankStation);',
            f'  write(dp, io, kDpTclBankConfig + 4 * dp.bank, {bank});',
            'single-PDEV station bank',
        )
    text = replace_once(
        text,
        'inline bool dpSend(Dp &dp, const ChipIo &io, const uint8_t *frame, uint32_t length)\n{\n  using namespace dpdetail;',
        'inline void dpFlushTx(Dp &dp, const ChipIo &io)\n'
        '{\n  using namespace dpdetail;\n  publishBarrier();\n  write(dp, io, dp.tcl.r2, dp.tcl.ours * dp.tcl.words);\n}\n\n'
        'inline bool dpSend(Dp &dp, const ChipIo &io, const uint8_t *frame, uint32_t length, bool critical = false, bool ringDoorbell = true)\n'
        '{\n  using namespace dpdetail;\n',
        'TX encoder and critical descriptor fields',
    )
    text = replace_once(
        text,
        '  publishBarrier();\n  write(dp, io, r.r2, r.ours * r.words);',
        '  publishBarrier();\n  if (ringDoorbell) write(dp, io, r.r2, r.ours * r.words);',
        'wave29s: optional batch doorbell in dpSend',
    )
    text = replace_once(
        text,
        '  put32(e + 8, (dp.bank & 0x3fu) << kDpTclBankShift);                          // a buffer, bank 0',
        '  put32(e + 8, (dp.bank & 0x3fu) << kDpTclBankShift); // r93: clear tx_notify_frame=3 to avoid FW WBM2SW1 bypass',
        'TX notify field',
    )
    text = replace_once(
        text,
        '  put32(e + 4, uint32_t((b.bus >> 32) & 0xffu) | kDpRbmSw0 << 8 | (uint32_t(buffer) & 0xfffffu) << 12);',
        '  put32(e + 4, uint32_t((b.bus >> 32) & 0xffu) | kDpRbmSw0 << 8 | (uint32_t(buffer + 1u) & 0xfffffu) << 12);',
        'r89: nonzero 1-based sw_buffer_cookie',
    )
    text = replace_once(
        text,
        '  put32(e + 20, kDpTclTidOverwrite | (dp.tid & 0xfu) << kDpTclTidShift | (dp.vdevId & 0xffu) << kDpTclVdevShift);',
        '  put32(e + 20, kDpTclTidOverwrite |\n'
        '                    (dp.tid & 0xfu) << kDpTclTidShift |\n'
        '                    (dp.vdevId & 0xffu) << kDpTclVdevShift);',
        'wave29r: PMAC_ID=0 for single-PDEV chip (W5=0x00000001)',
    )
    text = replace_once(
        text,
        '  for (uint32_t i = 0; i < length; ++i) b.va[i] = frame[i];',
        '  (void)critical;\n'
        '  for (uint32_t i = 0; i < length; ++i) b.va[i] = frame[i];',
        'r88: Ethernet frame at b.va[0] (pkt_offset=0)',
    )
    text = replace_once(
        text,
        '  put32(e + 16, (length & 0xffffu) | (encEapol ? kDpTclToFw : 0u));             // to firmware only for post-PTK encrypted EAPOL',
        '  put32(e + 16, (length & 0xffffu) | (encEapol ? kDpTclToFw : 0u)); // wave33: ETH BUFFER + post-PTK encrypted EAPOL TO_FW',
        'wave29r: pktOff=0 pure ETH BUFFER in w4',
    )
    text = replace_once(
        text,
        'constexpr uint32_t kDpTclEntries = 64, kDpTxCompEntries = 64',
        'constexpr uint32_t kDpTclEntries = 512, kDpTxCompEntries = 1024',
        'Peach upstream TX ring sizes',
    )
    text = replace_once(
        text,
        '  CeRing tcl, txComp, reo, reoExc, rel3, idle;',
        '  CeRing tcl, txComp, tcl1, txComp1, tcl2, txComp2, reo, reoExc, rel3, idle;',
        'Peach three TX ring pairs',
    )
    text = replace_once(
        text,
        '  uint8_t *pointers = arenaAlloc(arena, 4 * 8, &pointersBus);',
        '  uint8_t *pointers = arenaAlloc(arena, 4 * 24, &pointersBus);',
        'Peach TX shadow pointers',
    )
    text = replace_once(
        text,
        '''  uint32_t index = 0;
  if (!plan(dp.tcl, arena, kDpTclEntries, kDpTclEntryWords, kDpTcl1R0, kDpTcl1R2, 0, pointers, pointersBus, index) ||
      !plan(dp.txComp, arena, kDpTxCompEntries, kDpWbmEntryWords, kDpWbm2Sw0R0, kDpWbm2Sw0R2, kDpRingIdWbm2Sw0, pointers,
            pointersBus, index) ||
      !plan(dp.reo, arena, kDpReoEntries, kDpReoEntryWords, kDpReo2Sw1R0, kDpReo2Sw1R2, kDpRingIdReo2Sw1, pointers, pointersBus,
            index) ||
      !plan(dp.reoExc, arena, kDpReoExcEntries, kDpReoEntryWords, kDpReo2Sw0R0, kDpReo2Sw0R2, kDpRingIdReo2Sw0, pointers,
            pointersBus, index) ||
      !plan(dp.rel3, arena, kDpRelEntries, kDpWbmEntryWords, kDpWbm2Sw0R0 + 3 * kDpWbm2SwR0Stride,
            kDpWbm2Sw0R2 + 3 * kDpWbm2SwR2Stride, kDpRingIdWbm2Sw0 + 3, pointers, pointersBus, index) ||
      !plan(dp.idle, arena, kDpIdleEntries, kDpIdleEntryWords, kDpIdleLinkR0, kDpIdleLinkR2, 0, pointers, pointersBus, index))
    return false;
''',
        '''  uint32_t index = 0;
  if (!plan(dp.tcl, arena, kDpTclEntries, kDpTclEntryWords, kDpTcl1R0, kDpTcl1R2, 0, pointers, pointersBus, index) ||
      !plan(dp.txComp, arena, kDpTxCompEntries, kDpWbmEntryWords, kDpWbm2Sw0R0, kDpWbm2Sw0R2, kDpRingIdWbm2Sw0, pointers,
            pointersBus, index) ||
      !plan(dp.tcl1, arena, kDpTclEntries, kDpTclEntryWords, kDpTcl1R0 + 0x78, kDpTcl1R2 + 8, 0, pointers, pointersBus, index) ||
      !plan(dp.txComp1, arena, kDpTxCompEntries, kDpWbmEntryWords, kDpWbm2Sw0R0 + 4 * kDpWbm2SwR0Stride,
            kDpWbm2Sw0R2 + 4 * kDpWbm2SwR2Stride, kDpRingIdWbm2Sw0 + 4, pointers, pointersBus, index) ||
      !plan(dp.tcl2, arena, kDpTclEntries, kDpTclEntryWords, kDpTcl1R0 + 2 * 0x78, kDpTcl1R2 + 2 * 8, 0, pointers, pointersBus,
            index) ||
      !plan(dp.txComp2, arena, kDpTxCompEntries, kDpWbmEntryWords, kDpWbm2Sw0R0 + 2 * kDpWbm2SwR0Stride,
            kDpWbm2Sw0R2 + 2 * kDpWbm2SwR2Stride, kDpRingIdWbm2Sw0 + 2, pointers, pointersBus, index) ||
      !plan(dp.reo, arena, kDpReoEntries, kDpReoEntryWords, kDpReo2Sw1R0, kDpReo2Sw1R2, kDpRingIdReo2Sw1, pointers, pointersBus,
            index) ||
      !plan(dp.reoExc, arena, kDpReoExcEntries, kDpReoEntryWords, kDpReo2Sw0R0, kDpReo2Sw0R2, kDpRingIdReo2Sw0, pointers,
            pointersBus, index) ||
      !plan(dp.rel3, arena, kDpRelEntries, kDpWbmEntryWords, kDpWbm2Sw0R0 + 3 * kDpWbm2SwR0Stride,
            kDpWbm2Sw0R2 + 3 * kDpWbm2SwR2Stride, kDpRingIdWbm2Sw0 + 3, pointers, pointersBus, index) ||
      !plan(dp.idle, arena, kDpIdleEntries, kDpIdleEntryWords, kDpIdleLinkR0, kDpIdleLinkR2, 0, pointers, pointersBus, index))
    return false;
''',
        'Peach three TCL completion pair layout',
    )
    text = replace_once(
        text,
        '    case kDpBlockTcl: program(dp, io, dp.tcl, true); break;',
        '''    case kDpBlockTcl:
      program(dp, io, dp.tcl, true);
      program(dp, io, dp.tcl1, true);
      program(dp, io, dp.tcl2, true);
      {
        // wave29r: initialize 32x24B DSCP_TID_MAP tables (linux-ath12k-7.0.14 wifi7/hal_tx.c:69-138)
        const uint32_t cmn = io.read(io.ctx, kUnitTcl + 0x20u);
        write(dp, io, kUnitTcl + 0x20u, cmn | (1u << 23));
        uint8_t tbl[24];
        for (uint32_t i = 0, d = 0; i < 24u; i += 3u) {
          uint32_t v = 0;
          for (uint32_t k = 0; k < 8u; ++k, ++d) v |= ((d >> 3) & 7u) << (3u * k);
          tbl[i] = uint8_t(v);
          tbl[i + 1u] = uint8_t(v >> 8);
          tbl[i + 2u] = uint8_t(v >> 16);
        }
        for (uint32_t id = 0; id < 32u; ++id) {
          uint32_t a = kUnitTcl + 0x240u + id * 24u;
          for (uint32_t i = 0; i < 24u; i += 4u, a += 4u)
            write(dp, io, a, uint32_t(tbl[i]) | (uint32_t(tbl[i + 1u]) << 8) |
                             (uint32_t(tbl[i + 2u]) << 16) | (uint32_t(tbl[i + 3u]) << 24));
        }
        write(dp, io, kUnitTcl + 0x20u, io.read(io.ctx, kUnitTcl + 0x20u) & ~(1u << 23));
      }
      break;''',
        'Peach three TCL rings programmed',
    )
    text = replace_once(
        text,
        '    case kDpBlockTxComp: program(dp, io, dp.txComp, false); break;',
        '''    case kDpBlockTxComp:
      program(dp, io, dp.txComp, false);
      program(dp, io, dp.txComp1, false);
      program(dp, io, dp.txComp2, false);
      break;''',
        'Peach three TX completion rings programmed',
    )
    text = replace_once(
        text,
        '        put32(e + 4, uint32_t((bus >> 32) & 0xffu) | kDpRbmIdleDescDev0 << 8 | (i & 0xfffffu) << 12);',
        '        put32(e + 4, uint32_t((bus >> 32) & 0xffu) | kDpRbmIdleDescDev0 << 8 | ((((i / 32u) + 0x400u) << 9) | (i & 31u)) << 12);',
        'Peach nonzero 16K-page idle-link cookie base',
    )
    # r75: the missing Peach ring fabric. hw_srng_table_peach inside the real qca_cld3_peach_v2.ko initializes
    # SW2WBM_RELEASE (ring id 121), REO_CMD (20), REO_STATUS (21) and REO_REINJECT (16) besides what r68 already
    # had; TCL_CMD_CREDIT/TCL_STATUS carry max_rings 0 there, so this build never sets them up either.
    text = replace_once(
        text,
        '  CeRing tcl, txComp, tcl1, txComp1, tcl2, txComp2, reo, reoExc, rel3, idle;',
        '  CeRing tcl, txComp, tcl1, txComp1, tcl2, txComp2, reo, reoExc, rel3, idle, sw2wbm, reoCmd, reoStatus, reoReinject;',
        'r75 fabric ring objects',
    )
    # The ring fabric constants live here rather than in portable/upstream/WifiHw.h because the donor provenance
    # check hashes that header. Values from the hw_srng_table_peach dump inside qca_cld3_peach_v2.ko.
    text = replace_once(
        text,
        '// Every ring, the link descriptors and the transmit buffers out of the window.',
        '''constexpr uint32_t kDpSw2WbmR0 = kUnitWbm + 0x37c, kDpSw2WbmR2 = kUnitWbm + 0x3010;
constexpr uint32_t kDpReoCmdR0 = kUnitReo + 0x2a8, kDpReoCmdR2 = kUnitReo + 0x3020;
constexpr uint32_t kDpReoStatusR0 = kUnitReo + 0xaa0, kDpReoStatusR2 = kUnitReo + 0x30a8;
constexpr uint32_t kDpReoReinjectR0 = kUnitReo + 0x320, kDpReoReinjectR2 = kUnitReo + 0x3028;
constexpr uint32_t kDpRingIdSw2Wbm = 121, kDpRingIdReoCmd = 20, kDpRingIdReoStatus = 21, kDpRingIdReoReinject = 16;
constexpr uint32_t kDpReoCmdEntryWords = 10, kDpReoStatusEntryWords = 28;

// Every ring, the link descriptors and the transmit buffers out of the window.''',
        'r75 fabric ring constants',
    )
    text = replace_once(
        text,
        '''      !plan(dp.idle, arena, kDpIdleEntries, kDpIdleEntryWords, kDpIdleLinkR0, kDpIdleLinkR2, 0, pointers, pointersBus, index))
    return false;
''',
        '''      !plan(dp.idle, arena, kDpIdleEntries, kDpIdleEntryWords, kDpIdleLinkR0, kDpIdleLinkR2, 0, pointers, pointersBus, index) ||
      !plan(dp.sw2wbm, arena, 128, kDpWbmEntryWords, kDpSw2WbmR0, kDpSw2WbmR2, kDpRingIdSw2Wbm, pointers, pointersBus, index) ||
      !plan(dp.reoCmd, arena, 128, kDpReoCmdEntryWords, kDpReoCmdR0, kDpReoCmdR2, kDpRingIdReoCmd, pointers, pointersBus, index) ||
      !plan(dp.reoStatus, arena, 128, kDpReoStatusEntryWords, kDpReoStatusR0, kDpReoStatusR2, kDpRingIdReoStatus, pointers, pointersBus, index) ||
      !plan(dp.reoReinject, arena, 32, kDpReoEntryWords, kDpReoReinjectR0, kDpReoReinjectR2, kDpRingIdReoReinject, pointers, pointersBus, index))
    return false;
''',
        'r75 fabric ring planning',
    )
    text = replace_once(
        text,
        '''      program(dp, io, dp.txComp2, false);
      break;''',
        '''      program(dp, io, dp.txComp2, false);
      program(dp, io, dp.sw2wbm, true);
      break;''',
        'r75 fabric rings programmed',
    )
    text = replace_once(
        text,
        '    case kDpBlockReo: program(dp, io, dp.reo, false); break;',
        '''    case kDpBlockReo:
      program(dp, io, dp.reo, false);
      for (uint32_t i = 0; i < dp.reoCmd.entries; ++i) {
        uint8_t *e = dp.reoCmd.va + i * dp.reoCmd.words * 4;
        for (uint32_t j = 0; j < dp.reoCmd.words * 4; ++j) e[j] = 0;
        put32(e + 8, (i + 1u) & 0xffffu);
      }
      program(dp, io, dp.reoCmd, true);
      program(dp, io, dp.reoStatus, false);
      program(dp, io, dp.reoReinject, true);
      break;''',
        'wave29s: REO_CMD (TLV64 cmd_num) + REO_STATUS + REO_REINJECT programmed',
    )
    text = replace_once(
        text,
        '      if (cookie < kDpTxBuffers && dp.tx[cookie].busy && addrOf(e) == dp.tx[cookie].bus) dp.tx[cookie].busy = false;',
        '      if (cookie >= 1u && cookie <= kDpTxBuffers && dp.tx[cookie - 1u].busy && (addrOf(e) == dp.tx[cookie - 1u].bus || addrOf(e) == dp.tx[cookie - 1u].bus + 1536u)) dp.tx[cookie - 1u].busy = false;',
        'Peach +0x28 TX completion buffer address (BUFFER or EXT_DESC)',
    )
    text = replace_once(
        text,
        """  for (uint32_t block = 0; block < kDpBlocks; ++block) {
    if (block > lastBlock) return;
    trace(block);
    switch (block) {
""",
        """  const uint32_t order[kDpBlocks] = {kDpBlockProbe, kDpBlockIdle, kDpBlockTcl, kDpBlockTxComp, kDpBlockReo,
                                     kDpBlockReoExc, kDpBlockRel, kDpBlockReoSetup};
  for (uint32_t position = 0; position < kDpBlocks; ++position) {
    const uint32_t block = order[position];
    if (position > lastBlock) return;
    trace(block);
    switch (block) {
""",
        'Peach WBM idle-link ring before data rings',
    )
    text = replace_once(
        text,
        '    dp.blocksDone = block + 1;',
        '    dp.blocksDone = position + 1;',
        'Peek ring programming order position',
    )
    # Wave 29e: ARM64 Normal-NC Write-Combine & Outer-Shareable DMA barrier fixes
    text = replace_once(
        text,
        'inline void put32(uint8_t *at, uint32_t v)\n{\n  for (unsigned i = 0; i < 4; ++i) at[i] = uint8_t(v >> (8 * i));\n}',
        'inline void put32(uint8_t *at, uint32_t v)\n{\n  *(volatile uint32_t *)at = v;\n}',
        'Wave 29e single 32-bit aligned put32',
    )
    text = replace_once(
        text,
        '  __asm__ volatile("dmb oshst" ::: "memory");',
        '  __asm__ volatile("dsb oshst" ::: "memory");',
        'Wave 29e publishBarrier dsb oshst',
    )
    text = replace_once(
        text,
        'inline uint32_t load(const volatile uint32_t *at)\n{\n  if (!at) return 0;\n  const uint32_t v = *at;\n  __atomic_thread_fence(__ATOMIC_ACQUIRE);\n  return v;\n}',
        'inline uint32_t load(const volatile uint32_t *at)\n{\n  if (!at) return 0;\n  const uint32_t v = *at;\n#if defined(__aarch64__)\n  __asm__ volatile("dmb oshld" ::: "memory");\n#else\n  __atomic_thread_fence(__ATOMIC_ACQUIRE);\n#endif\n  return v;\n}',
        'Wave 29e dpdetail::load dmb oshld',
    )
    text = replace_once(
        text,
        '      if (cookie >= 1u && cookie <= kDpTxBuffers && dp.tx[cookie - 1u].busy && (addrOf(e) == dp.tx[cookie - 1u].bus || addrOf(e) == dp.tx[cookie - 1u].bus + 1536u)) dp.tx[cookie - 1u].busy = false;\n'
        '      else ++dp.st.txBadCookie;\n'
        '      r.ours = (r.ours + 1) % r.entries;\n'
        '      moved = true;\n'
        '      ++seen;\n'
        '    }\n'
        '    if (moved) write(dp, io, r.r2 + 4, r.ours * r.words);',
        '      if (cookie >= 1u && cookie <= kDpTxBuffers && dp.tx[cookie - 1u].busy && (addrOf(e) == dp.tx[cookie - 1u].bus || addrOf(e) == dp.tx[cookie - 1u].bus + 1536u)) dp.tx[cookie - 1u].busy = false;\n'
        '      else ++dp.st.txBadCookie;\n'
        '      r.ours = (r.ours + 1) % r.entries;\n'
        '      moved = true;\n'
        '      ++seen;\n'
        '    }\n'
        '    if (moved) {\n'
        '#if defined(__aarch64__)\n'
        '      __asm__ volatile("dsb osh" ::: "memory");\n'
        '#endif\n'
        '      write(dp, io, r.r2 + 4, r.ours * r.words);\n'
        '    }',
        'Wave 29e WBM2SW0 tail update dsb osh',
    )
    return text.encode()


def ce_header(data, *, shadow_v3=False, shadow_base=0x0920, pure_piano_l45=False):
    if sha(data) != CE_SOURCE_SHA:
        raise ValueError('Wave 29e CE barrier patch requires the fixed donor Ce header')
    text = data.decode()
    if shadow_v3:
        text = replace_once(
            text,
            'inline void chipWrite(Ce &ce, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++ce.writes;\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'inline void chipWrite(Ce &ce, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++ce.writes;\n'
            '  if (value != 0u || ce.posted > 0u || ce.sent > 0u) {\n'
            '    static const uint32_t kCeShadow[7] = {\n'
            '      0x01b80400u, 0x01b83400u, 0x01b8340cu, 0x01b85400u, 0x01b8540cu,\n'
            '      0x01b86400u, 0x01b88400u,\n'
            '    };\n'
            '    for (unsigned i = 0; i < 7u; ++i) {\n'
            f'      if (address == kCeShadow[i]) {{ address = 0x{shadow_base:04x}u + 4u * i; break; }}\n'
            '    }\n'
            '  }\n'
            '  if (address >= 0xfe0u && (io.read(io.ctx, 0x3004u) & 1u) == 0u) {\n'
            '    io.write(io.ctx, 0x3004u, 1u);\n'
            '    uint64_t wt0, wt1;\n'
            '    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(wt0));\n'
            '    do { __asm__ volatile("mrs %0, cntpct_el0" : "=r"(wt1)); } while (wt1 - wt0 < 96000ULL);\n'
            '  }\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'wave30: CE0..CE4 shadow_reg_v3 BAR0 doorbell redirect',
        )
    elif not pure_piano_l45:
        text = replace_once(
            text,
            'inline void chipWrite(Ce &ce, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++ce.writes;\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'inline void chipWrite(Ce &ce, const ChipIo &io, uint32_t address, uint32_t value)\n'
            '{\n'
            '  ++ce.writes;\n'
            '  if (address >= 0xfe0u && (io.read(io.ctx, 0x3004u) & 1u) == 0u) {\n'
            '    io.write(io.ctx, 0x3004u, 1u);\n'
            '    uint64_t wt0, wt1;\n'
            '    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(wt0));\n'
            '    do { __asm__ volatile("mrs %0, cntpct_el0" : "=r"(wt1)); } while (wt1 - wt0 < 96000ULL);\n'
            '  }\n'
            '  io.write(io.ctx, address, value);\n'
            '}',
            'wave29x24: CE per-access PCIE_SOC_WAKE guard >= 0xFE0',
        )
    text = replace_once(
        text,
        'inline uint32_t load(const volatile uint32_t *at)\n{\n  if (!at) return 0;\n  const uint32_t value = *at;\n  __atomic_thread_fence(__ATOMIC_ACQUIRE);\n  return value;\n}',
        'inline uint32_t load(const volatile uint32_t *at)\n{\n  if (!at) return 0;\n  const uint32_t value = *at;\n#if defined(__aarch64__)\n  __asm__ volatile("dmb oshld" ::: "memory");\n#else\n  __atomic_thread_fence(__ATOMIC_ACQUIRE);\n#endif\n  return value;\n}',
        'Wave 29e cedetail::load dmb oshld',
    )
    return text.encode()
