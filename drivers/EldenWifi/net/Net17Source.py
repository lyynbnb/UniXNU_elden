"""Derive the hardware-recorded Sheng iOS17 network bridge for Elden.

No PCIe, CE, firmware or credit behavior is changed. The draft newer-OS donor
next to this directory is retained. All non-delta lines come from upstream17.
"""
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent


def replace(text,old,new):
    if text.count(old)!=1:raise ValueError('Elden net17 source anchor changed: '+old[:100])
    return text.replace(old,new,1)


def source():
    manifest=json.loads((ROOT/'upstream17/source.json').read_text(encoding='utf-8'))
    for row in manifest['files']:
        data=(ROOT/'upstream17'/row['output']).read_bytes()
        allowed={row['sha256']}
        if row['output']=='WifiNet.cpp':
            # Wave 30d AG-26 GUARDRAIL_ALLOW comment-only annotation on background threads
            allowed.add('f015db5888a6822e8c0994cec43192881a87886188e5de6baf81ba4e922f438e')
            # Wave 33 IFF_ALLMULTI on en0 for mDNS/AirPlay/IPv6 multicast
            allowed.add('c71bfee054cf0e78154f74388b07b866b8ab326fa50384e801a5d8b7a9725bae')
        if hashlib.sha256(data).hexdigest() not in allowed:raise ValueError('Frozen network donor changed')
    text=(ROOT/'upstream17/WifiNet.cpp').read_text(encoding='utf-8')
    text=replace(text,'#include "nw_abi.h"',
        '#include "nw_abi.h"\n#include "EldenNet17.h"\n#include "EldenWifiDatapathWave33a.c"\n#include <kern/clock.h>\n#include <sys/errno.h>\n'
        'extern "C" void elden_wifi_station_set_powersave(int) __attribute__((weak_import));\n'
        'extern "C" int elden_wifi_station_get_powersave(void) __attribute__((weak_import));')
    text=replace(text,'kEvAssocDone = 9, kEvScanDone = 10 };',
        'kEvAssocDone = 9, kEvScanDone = 10, kEvRssiChanged = 39 };')
    # Wave 40 #04: WPA3-SAE / PMF Apple80211 IOCTL constants & 21H461 assoc_request layout
    # Wave 52-S13: 21H461 IOCTL parity (6,18,25,102,104,115,207,255,256,365,383,470,471,473)
    text=replace(text,'kPowerSave = 5, kTxPower = 7,',
        'kPowerSave = 5, kProtMode = 6, kTxPower = 7,')
    text=replace(text,'kNoise = 17, kPower = 19,',
        'kNoise = 17, kIntMit = 18, kPower = 19,')
    text=replace(text,'kDisassociate = 22, kSupportedChannels = 27,',
        'kDisassociate = 22, kHostApMode = 25, kSupportedChannels = 27,')
    text=replace(text,'kDriverVersion = 43, kHardwareVersion = 44, kCountryCode = 51,',
        'kDriverVersion = 43, kHardwareVersion = 44, kRsnIe = 46, kCountryCode = 51, kMcs = 57,')
    text=replace(text,'extern "C" int sheng_kev_post(struct kev_msg *) __asm__("_kev_post_msg");',
        'extern "C" int sheng_kev_post(struct kev_msg *) __asm__("_kev_post_msg");\n'
        'extern "C" int elden_ifnet_set_link_quality(ifnet_t, int) __asm__("_ifnet_set_link_quality");\n'
        'static inline int32_t clamp_rssi_dbm(int32_t raw) {\n'
        '  if (raw >= 0 || raw < -127) return -55;\n'
        '  if (raw > -50) return -50;\n'
        '  if (raw < -95) return -95;\n'
        '  return raw;\n'
        '}')
    text=replace(text,'kCurrentNetwork = 103, kChannelsInfo = 207,',
        'kBtCoexFlags = 102, kCurrentNetwork = 103, kBtPower = 104, kRssiBounds = 106, kPowerDebugInfo = 115, kChannelsInfo = 207, kLqmSummary = 386,')
    text=replace(text,'kScanReqMultiple = 86, kScanCacheClear = 90,',
        'kScanReqMultiple = 86, kClearPmksaCache = 89, kScanCacheClear = 90,')
    text=replace(text,'kHwSupportedChannels = 254,',
        'kHwSupportedChannels = 254, kBtCoexProfile = 255, kBtCoexProfileActive = 256, kDisplayState = 365, kSetProperty = 383, kRsnXe = 457, kDhcpRenewalData = 470, kMovingNetwork = 471, kMimoConfig = 473,')
    text=replace(text,
        '  uint32_t key_version, key_length, key_cipher; uint16_t key_flags, key_index; uint8_t key[64]; uint8_t rest[0x250 - 0x88];',
        '  uint32_t key_version, key_length, key_cipher; uint16_t key_flags, key_index; uint8_t key[64];\n'
        '  uint8_t unused2[0xcc - 0x88]; uint16_t rsn_ie_len; uint8_t rsn_ie[257];\n'
        '  uint8_t flags, flags1, flags2, unused3[2]; uint32_t fallback_pmk_len; uint8_t fallback_pmk[32];\n'
        '  uint8_t rest[0x250 - 0x1f8];')
    text=replace(text,
        'static_assert(sizeof(assoc_request) == 592 && __builtin_offsetof(assoc_request, key) == 0x48, "association layout");',
        'static_assert(sizeof(assoc_request) == 592 && __builtin_offsetof(assoc_request, auth_upper) == 0x08 &&\n'
        '              __builtin_offsetof(assoc_request, key) == 0x48 && __builtin_offsetof(assoc_request, rsn_ie_len) == 0xcc &&\n'
        '              __builtin_offsetof(assoc_request, rsn_ie) == 0xce && __builtin_offsetof(assoc_request, flags) == 0x1cf &&\n'
        '              __builtin_offsetof(assoc_request, fallback_pmk_len) == 0x1d4 && __builtin_offsetof(assoc_request, fallback_pmk) == 0x1d8, "association layout");')
    text=replace(text,'static_assert(sizeof(link_event) == 32, "link event layout");',
        'static_assert(sizeof(link_event) == 32, "link event layout");\n'
        'struct channels_info_data {\n'
        '  uint32_t version; uint8_t pad0[8]; uint16_t count; uint8_t pad1[0x320];\n'
        '  uint8_t ch_num[400]; uint8_t indoor_restricted[400]; uint8_t dfs[400]; uint8_t passive[400];\n'
        '  uint8_t width_40mhz[400]; uint8_t width_80mhz[400]; uint8_t pad2[0x642];\n'
        '  uint32_t ch_bitmap[400]; uint8_t pad3[0x190]; uint8_t is_6g[400]; uint8_t pad4[0xaf0];\n'
        '};\n'
        'static_assert(sizeof(channels_info_data) == 0x2720 && __builtin_offsetof(channels_info_data, count) == 0x000c &&\n'
        '              __builtin_offsetof(channels_info_data, ch_num) == 0x032e && __builtin_offsetof(channels_info_data, dfs) == 0x064e &&\n'
        '              __builtin_offsetof(channels_info_data, width_40mhz) == 0x096e && __builtin_offsetof(channels_info_data, width_80mhz) == 0x0afe &&\n'
        '              __builtin_offsetof(channels_info_data, ch_bitmap) == 0x12d0 && __builtin_offsetof(channels_info_data, is_6g) == 0x1aa0, "channels_info layout");\n'
        'struct power_debug_info_data {\n'
        '  uint32_t instant_time_stamp, instant_associated_sleep_duration, instant_unassociated_sleep_duration;\n'
        '  uint8_t pad0[0x40]; uint32_t instant_user_scan_count; uint8_t pad1[0x1a8]; uint32_t instant_time_stamp_usec; uint8_t pad2[0x164];\n'
        '  uint32_t cached_time_stamp, cached_associated_sleep_duration, cached_unassociated_sleep_duration;\n'
        '  uint8_t pad3[0x40]; uint32_t cached_user_scan_count; uint8_t pad4[0x1a8]; uint32_t cached_time_stamp_usec; uint8_t pad5[0x4ac];\n'
        '};\n'
        'static_assert(sizeof(power_debug_info_data) == 0xa08 && __builtin_offsetof(power_debug_info_data, instant_user_scan_count) == 0x04c &&\n'
        '              __builtin_offsetof(power_debug_info_data, instant_time_stamp_usec) == 0x1f8 && __builtin_offsetof(power_debug_info_data, cached_time_stamp) == 0x360 &&\n'
        '              __builtin_offsetof(power_debug_info_data, cached_user_scan_count) == 0x3ac && __builtin_offsetof(power_debug_info_data, cached_time_stamp_usec) == 0x558, "power_debug_info layout");\n'
        'struct btcoex_profile_req { uint32_t version; uint8_t payload[52]; };\n'
        'static_assert(sizeof(btcoex_profile_req) == 0x38, "btcoex_profile layout");')
    text=replace(text,'  uint8_t data[128]; if (length > sizeof data - 16) length = sizeof data - 16;',
        '  uint8_t data[256]; if (length > sizeof data - 16) length = sizeof data - 16;')
    text=replace(text,'const struct nw_wifi_events gEvents = { on_scan_done, on_connect_done, on_link_lost, on_rx };',
        'const struct nw_wifi_events gEvents = { on_scan_done, on_connect_done, on_link_lost, on_rx, nullptr, nullptr, on_link_update };')
    text=replace(text,'uint32_t gLogged[256 / 32];',
        'uint32_t gLogged[512 / 32];')
    text=replace(text,'lck_mtx_t *gLock;',
        '''lck_mtx_t *gLock;
static unsigned gStopping=1,gInFlight;
static uint32_t gAuthUpper;
static uint16_t gRsnIeLen;
static uint8_t gRsnIe[257];
static bool gIoctlParityEnabled = true;
static uint32_t gDisplayState = 1u;
static uint32_t gUserScanCount = 0u;
static uint32_t gBtCoexProfileActive = 0u;
static const uint16_t kEldenKnownFreqs[] = {
  2412, 2417, 2422, 2427, 2432, 2437, 2442, 2447, 2452, 2457, 2462, 2467, 2472,
  5180, 5200, 5220, 5240, 5260, 5280, 5300, 5320,
  5500, 5520, 5540, 5560, 5580, 5600, 5620, 5640, 5660, 5680, 5700, 5720,
  5745, 5765, 5785, 5805, 5825, 5845
};
static const uint8_t *find_bss_ie(const uint8_t *ies, uint16_t len, uint8_t id, uint16_t *outLen) {
  for (uint16_t o = 0; o + 2u <= len;) {
    const uint16_t elen = static_cast<uint16_t>(2u + ies[o + 1]);
    if (o + elen > len) break;
    if (ies[o] == id) { if (outLen) *outLen = elen; return ies + o; }
    o = static_cast<uint16_t>(o + elen);
  }
  return nullptr;
}
static EldenWlanFastpath gWlanFp;
static EldenWifiSpscRxRing gWifiRxRing;
static EldenWifiTxQueue gWifiTxQueue;
static EldenWifiBtcoexArb gBtcoexArb;
static EldenWifiRxDesc gWave33aScratchRx[ELDEN_WIFI_RX_RING_SIZE];
static unsigned gWave33aInited;
static void elden_wifi_wave33a_init_and_selftest(uint64_t now_us){
  if(__atomic_exchange_n(&gWave33aInited,1u,__ATOMIC_ACQ_REL)!=0u)return;
  elden_wlan_fp_init(&gWlanFp,64u);
  elden_wlan_fp_set_link(&gWlanFp,true);
  bool fpWake1=elden_wlan_fp_request_ifnet_start(&gWlanFp);
  bool fpWake2=elden_wlan_fp_request_ifnet_start(&gWlanFp);
  elden_wlan_fp_complete_ifnet_start(&gWlanFp);
  bool fpRej=elden_wlan_fp_try_tx_passthrough(&gWlanFp,true);
  bool fpOk=elden_wlan_fp_try_tx_passthrough(&gWlanFp,false);
  elden_wlan_fp_on_tx_done(&gWlanFp,1u);
  unsigned fpBypass=(fpWake1&&!fpWake2&&!fpRej&&fpOk)?1u:0u;
  elden_wifi_rx_init(&gWifiRxRing);
  for(uint32_t i=0u;i<ELDEN_WIFI_RX_RING_SIZE;++i){
    EldenWifiRxDesc d={.mbuf_id=(uint64_t)(i+1u),.byte_len=1500u,.rssi_dbm=-55,.flags=0u};
    (void)elden_wifi_rx_push(&gWifiRxRing,&d);
  }
  EldenWifiRxDesc over={.mbuf_id=999u,.byte_len=64u,.rssi_dbm=-55,.flags=0u};
  bool overOk=elden_wifi_rx_push(&gWifiRxRing,&over);
  uint32_t batch1=elden_wifi_rx_flush_batch(&gWifiRxRing,gWave33aScratchRx,128u);
  uint32_t batch2=elden_wifi_rx_flush_batch(&gWifiRxRing,gWave33aScratchRx,128u);
  unsigned fullDrop=(!overOk&&gWifiRxRing.dropped_full==1ULL&&batch1==ELDEN_WIFI_RX_FLUSH_BATCH&&batch2==32u)?1u:0u;
  elden_wifi_tx_init(&gWifiTxQueue);
  for(uint32_t i=0u;i<8u;++i)(void)elden_wifi_tx_enqueue(&gWifiTxQueue,(uint64_t)(i+1u),128u);
  uint32_t purged=elden_wifi_tx_hold_and_purge(&gWifiTxQueue);
  unsigned purgeOk=(purged==8u&&gWifiTxQueue.tx_held&&!elden_wifi_tx_enqueue(&gWifiTxQueue,99u,64u))?1u:0u;
  uint32_t scoDuty=elden_wifi_coex_tx_duty_pct(EldenCoexBtScoUrgent,true);
  elden_btcoex_arb_init(&gBtcoexArb,now_us);
  (void)elden_btcoex_arb_submit_tx(&gBtcoexArb,EldenWifiPktEapol,now_us);
  uint32_t eapolBleDuty=gBtcoexArb.ble_scan_duty_pct;
  bool stallRec=elden_btcoex_arb_check_wbm_stall(&gBtcoexArb,now_us+ELDEN_WBM_STALL_TIMEOUT_US);
  unsigned wbmRec=(stallRec&&gBtcoexArb.wbm_stall_recoveries==1u&&gBtcoexArb.ble_scan_duty_pct==100u)?1u:0u;
  unsigned ok=(fpBypass&&fullDrop&&purgeOk&&scoDuty==30u&&eapolBleDuty==10u&&wbmRec)?1u:0u;
  elden_wlan_fp_init(&gWlanFp,64u);
  elden_wifi_rx_init(&gWifiRxRing);
  elden_wifi_tx_init(&gWifiTxQueue);
  elden_btcoex_arb_init(&gBtcoexArb,now_us);
  native_wifi_logf(6,"ELDEN_WIFI_BTCOEX_SPSC ok=%u rx_ring=%u rx_batch=%u full_drop=%u purge_ok=%u sco_duty=%u eapol_ble_duty=%u wbm_stall_rec=%u fp_bypass=%u",
      ok,ELDEN_WIFI_RX_RING_SIZE,batch1,fullDrop,purgeOk,scoDuty,eapolBleDuty,wbmRec,fpBypass);
}
struct NetCall {
  bool open=false;
  NetCall(){
    if(__atomic_load_n(&gStopping,__ATOMIC_ACQUIRE)||elden_wifi_net_admit())return;
    __atomic_add_fetch(&gInFlight,1u,__ATOMIC_ACQ_REL);
    if(__atomic_load_n(&gStopping,__ATOMIC_ACQUIRE)||elden_wifi_net_admit()){
      __atomic_sub_fetch(&gInFlight,1u,__ATOMIC_RELEASE);return;
    }
    open=true;
  }
  ~NetCall(){if(open)__atomic_sub_fetch(&gInFlight,1u,__ATOMIC_RELEASE);}
};''')
    text=replace(text,'struct { unsigned count, kicks, cleared, longest; bool kicked; } gStall;   // input thread stalls (check_input)   // frames handed to the stack, refused ones and the last refusal\n','')
    text=replace(text,'  if (!gIf || length < 14) return;',
        '  NetCall call; if (!gIf || !call.open || length < 14 || length > 65535) return;')
    text=replace(text,'void on_scan_done() {','void on_scan_done() { NetCall call;if(!call.open)return;')
    text=replace(text,'void on_connect_done(int result) {','static void post_lqm_snapshot(const nw_wifi_status *st);\nvoid on_connect_done(int result) {\n  NetCall call;if(!call.open)return;')
    text=replace(text,'  if (result == NW_RES_OK) { post_link(true); }',
        '  if (result == NW_RES_OK) { elden_wlan_fp_set_link(&gWlanFp, true); elden_wifi_tx_resume(&gWifiTxQueue); elden_btcoex_arb_on_wbm_reclaim(&gBtcoexArb, 1u, true, 0ULL); { nw_wifi_status cst = {}; nw_wifi_status_get(&cst); elden_btcoex_arb_set_wifi_freq(cst.freq_mhz); } post_link(true); }')
    text=replace(text,'  log(6, "wifi-net: join finished: module result %d", result);',
        '  { nw_wifi_status jst = {}; nw_wifi_status_get(&jst); log(6, "wifi-net: join finished: module result %d rssi %d", result, static_cast<int>(jst.signal_dbm)); }')
    assert text.count('  sheng_kev_post(&msg);') == 2
    text=text.replace('  sheng_kev_post(&msg);',
        '  { const int kev_err = sheng_kev_post(&msg); if (kev_err != 0) log(4, "wifi-net: kev_post err=%d", kev_err); }')
    text=replace(text,'union Out { uint8_t raw[5120]; channels_list chans; scan_result res; };',
        'union Out { uint8_t raw[5632]; channels_list chans; scan_result res; };')
    text=replace(text,'    post_event(kEvLinkChanged, &ev, sizeof ev);\n  }\n}',
        '''    post_event(kEvLinkChanged, &ev, sizeof ev);
    post_lqm_snapshot(&st);
  }
}
static void post_lqm_snapshot(const nw_wifi_status *st) {
  if (!st || st->state != NW_STA_UP) return;
  const int32_t rssi = clamp_rssi_dbm(static_cast<int32_t>(st->signal_dbm));
  const int16_t noise = -95;
  const int16_t snr = static_cast<int16_t>(rssi > -95 ? rssi + 95 : 0);
  const uint32_t rate = st->freq_mhz >= 4900u ? 866000u : 144000u;
  uint8_t lqm[0xb8] = {};
  lqm[0] = 1; memcpy(lqm + 4, &rssi, 4);
  lqm[8] = 1; lqm[9] = lqm[10] = static_cast<uint8_t>(static_cast<int8_t>(rssi));
  lqm[0xb] = 1; memcpy(lqm + 0xc, &snr, 2);
  lqm[0xe] = 1; memcpy(lqm + 0x10, &noise, 2);
  lqm[0x12] = 1; lqm[0x13] = 5;
  memcpy(lqm + 0x90, &rate, 4);
  memcpy(lqm + 0x98, &rate, 4);
  post_event(kEvRssiChanged, lqm, sizeof lqm);
  if (gIf) {
    const int if_lqm = (rssi >= -65) ? 100 : (rssi >= -80 ? 50 : 10);
    (void)elden_ifnet_set_link_quality(gIf, if_lqm);
  }
}
void on_link_update(const nw_wifi_status *st) {
  NetCall call; if (!call.open) return;
  if (st) elden_btcoex_arb_set_wifi_freq(st->state == NW_STA_UP ? st->freq_mhz : 0u);
  if (!st || st->state != NW_STA_UP) return;
  post_lqm_snapshot(st);
}''')
    text=replace(text,'void on_link_lost(int reason) {','void on_link_lost(int reason) {\n  NetCall call;if(!call.open)return;\n  gAuthUpper = 0; gRsnIeLen = 0;\n  if (gIf) (void)elden_ifnet_set_link_quality(gIf, -2);\n  elden_btcoex_arb_set_wifi_freq(0u); elden_wlan_fp_set_link(&gWlanFp, false); (void)elden_wifi_tx_hold_and_purge(&gWifiTxQueue);')
    text=replace(text,'  note_frame(eth, length, false);',
        '  note_frame(eth, length, false);')
    text=replace(text,
        '  struct ifnet_stat_increment_param inc; memset(&inc, 0, sizeof inc); inc.packets_in = 1; inc.bytes_in = static_cast<uint32_t>(length);\n'
        '  const errno_t e = ifnet_input(gIf, m, &inc);\n'
        '  if (e) { gRxErrors++; gRxLastError = e; } else gRxFrames++;',
        '  mbuf_setnextpkt(m, nullptr);\n'
        '  if (gRxBatchEnabled) {\n'
        '    if (!gRxBatchHead) gRxBatchHead = gRxBatchTail = m;\n'
        '    else { mbuf_setnextpkt(gRxBatchTail, m); gRxBatchTail = m; }\n'
        '    gRxBatchPkts++; gRxBatchBytes += static_cast<uint32_t>(length);\n'
        '    if (gRxBatchPkts >= 64u) elden_wifi_net_rx_flush();\n'
        '  } else {\n'
        '    struct ifnet_stat_increment_param inc; memset(&inc, 0, sizeof inc); inc.packets_in = 1; inc.bytes_in = static_cast<uint32_t>(length);\n'
        '    const errno_t e = ifnet_input(gIf, m, &inc);\n'
        '    if (e) { gRxErrors++; gRxLastError = e; } else gRxFrames++;\n'
        '  }')
    text=replace(text,'  size_t length = mbuf_pkthdr_len(m);',
        '  if(!m)return EINVAL;\n  NetCall call;if(!call.open){mbuf_freem(m);return ENETDOWN;}\n  size_t length = mbuf_pkthdr_len(m);')
    text=replace(text,'    uint8_t frame[2000]; mbuf_copydata(m, 0, length, frame);\n    note_frame(frame, length, true);',
        '    uint8_t frame_buf[2000]; const uint8_t *frame = nullptr;\n'
        '    if (gRxBatchEnabled && mbuf_len(m) >= length) { frame = static_cast<const uint8_t *>(mbuf_data(m)); }\n'
        '    else { if (mbuf_copydata(m, 0, length, frame_buf)) { mbuf_freem(m); return EFAULT; } frame = frame_buf; }\n'
        '    note_frame(frame, length, true);')
    text=replace(text,'    if (nw_wifi_tx(frame, length)) log(6, "wifi-net: a frame was dropped (queue full)");\n    else {ifnet_stat_increment_out(gIf, 1, static_cast<uint32_t>(length), 0); sheng_wifi_wake();}',
        '    EldenWifiPktClass pcls = elden_wifi_classify_eth_frame(frame, length);\n    (void)elden_btcoex_arb_submit_tx(&gBtcoexArb, pcls, 0ULL);\n    bool fp_admitted = elden_wlan_fp_try_tx_passthrough(&gWlanFp, false);\n    if (nw_wifi_tx(frame, length)) { if (fp_admitted) elden_wlan_fp_on_tx_done(&gWlanFp, 1u); log(6, "wifi-net: a frame was dropped (queue full)"); }\n    else { ifnet_stat_increment_out(gIf, 1, static_cast<uint32_t>(length), 0); if (fp_admitted) elden_wlan_fp_on_tx_done(&gWlanFp, 1u); if (elden_wlan_fp_request_ifnet_start(&gWlanFp)) { sheng_wifi_wake(); elden_wlan_fp_complete_ifnet_start(&gWlanFp); } else { sheng_wifi_wake(); } }')
    text=replace(text,'ifnet_set_baudrate(ifp, 54000000ULL);',
        '{ uint32_t pf = 0x3fu; PE_parse_boot_argn("elden-wifi-perf", &pf, sizeof pf); gRxBatchEnabled = (pf & (1u << 5)) != 0u;\n'
        '  uint32_t ip = 1u; PE_parse_boot_argn("elden-wifi-ioctl-parity", &ip, sizeof ip); gIoctlParityEnabled = (ip != 0u);\n'
        '  ifnet_set_baudrate(ifp, gRxBatchEnabled ? 866000000ULL : 54000000ULL); }')
    text=replace(text,'errno_t if_ioctl(ifnet_t, unsigned long cmd, void *data) {',
        '#ifndef SIOCDIFADDR\n#define SIOCDIFADDR 0x80206919ul\n#endif\n'
        'errno_t if_ioctl(ifnet_t, unsigned long cmd, void *data) {\n  NetCall call;if(!call.open)return ENETDOWN;\n  if(!data)return EINVAL;')
    text=replace(text,
        '    static unsigned shown; const int type = rq->req_type; const bool first = type >= 0 && type < 256 && !(gLogged[type / 32] & (1u << (type % 32)));\n'
        '    if (type >= 0 && type < 256) gLogged[type / 32] |= 1u << (type % 32);',
        '    static unsigned shown; const int type = rq->req_type; const bool first = type >= 0 && type < 512 && !(gLogged[type / 32] & (1u << (type % 32)));\n'
        '    if (type >= 0 && type < 512) gLogged[type / 32] |= 1u << (type % 32);')
    text=replace(text,
        '    if (shown < 300 || first) { ++shown; log(6, "wifi-net: request %u: type %d %s len %u val %d -> %d (len %u val %d)", shown, type, cmd == SIOCSA80211 ? "set" : "get", len, val, e, rq->req_len, rq->req_val); }',
        '    static unsigned set_eop_shown; const bool log_set_eop = (cmd == SIOCSA80211 && e == EOPNOTSUPP && set_eop_shown < 32u);\n'
        '    if (shown < 300 || first || log_set_eop) { ++shown; if (log_set_eop) ++set_eop_shown; log(6, "wifi-net: request %u: type %d %s len %u val %d -> %d (len %u val %d)", shown, type, cmd == SIOCSA80211 ? "set" : "get", len, val, e, rq->req_len, rq->req_val); }')
    text=replace(text,'  case SIOCSIFFLAGS: case SIOCSIFMTU: case SIOCADDMULTI: case SIOCDELMULTI: case SIOCSIFADDR: case SIOCSIFMEDIA: return 0;',
        '  case SIOCSIFFLAGS: case SIOCSIFMTU: case SIOCADDMULTI: case SIOCDELMULTI: case SIOCSIFADDR: case SIOCDIFADDR: case SIOCSIFMEDIA: return 0;')
    text=replace(text,'    case kPower: { uint32_t in[6]; if (copy_in(rq, in, sizeof in)) return EFAULT; gUserJoin = true; gPower = in[2] != 0; log(6, "wifi-net: power set %u", in[2]); if (!gPower) nw_wifi_disconnect(); post_event(kEvPowerChanged, nullptr, 0); return 0; }',
        '    case kPower: { uint32_t in[6]; if(rq.req_len<sizeof in)return EINVAL; if (copy_in(rq, in, sizeof in)) return EFAULT; gUserJoin = true; gPower = in[2] != 0; log(6, "wifi-net: power set %u", in[2]); if (!gPower) { gAuthUpper = 0; gRsnIeLen = 0; elden_btcoex_arb_set_wifi_freq(0u); nw_wifi_power(0); post_link(false); } else { nw_wifi_power(1); } sheng_wifi_wake(); post_event(kEvPowerChanged, nullptr, 0); return 0; }')
    text=replace(text,'      uint8_t buf[0x80]; if (copy_in(rq, buf, sizeof buf)) return EFAULT;',
        '      uint8_t buf[0x80]; if(rq.req_len<20)return EINVAL; if (copy_in(rq, buf, sizeof buf)) return EFAULT;')
    text=replace(text,'      uint32_t ssidLength; memcpy(&ssidLength, buf + 16, 4); const uint8_t *ssid = buf + 20;',
        '      uint32_t ssidLength; memcpy(&ssidLength, buf + 16, 4); const uint8_t *ssid = buf + 20;\n      if(ssidLength>32||rq.req_len<20+ssidLength)return EINVAL;\n      __atomic_add_fetch(&gUserScanCount, 1u, __ATOMIC_RELAXED);')
    text=replace(text,'      if (st.state >= NW_STA_AUTH && nw_wifi_bss_count() > 0) {\n        if (!gCachedScan) gCachedScan = thread_call_allocate(cached_scan_done, nullptr);\n        static unsigned answered; if (++answered <= 8 || answered % 64 == 0) log(6, "wifi-net: scan %u while joined: answered from the cache", answered);\n        gScanning = 1; gScanCursor = 0; gResultsShown = 24; uint64_t at; clock_interval_to_deadline(2000, kMillisecondScale, &at); thread_call_enter_delayed(gCachedScan, at); return 0; }',
        '      bool cache_fresh = false;\n'
        '      { nw_bss_info probe_b; const int bcnt = nw_wifi_bss_count(); for (int bi = 0; bi < bcnt; ++bi) { if (!nw_wifi_bss_get(bi, &probe_b) && probe_b.age_ms < 15000u) { cache_fresh = true; break; } } }\n'
        '      if (nw_wifi_bss_count() > 0 && (st.state >= NW_STA_AUTH || (cache_fresh && (ssidLength > 0 || st.state == NW_STA_IDLE)))) {\n        if (!gCachedScan) gCachedScan = thread_call_allocate(cached_scan_done, nullptr);\n        static unsigned answered; if (++answered <= 12 || answered % 64 == 0) log(6, "wifi-net: scan %u fast-cache (state=%u ssidLen=%u fresh=%u): answered in %ums", answered, st.state, ssidLength, (unsigned)cache_fresh, st.state >= NW_STA_AUTH ? 100u : 50u);\n        gScanning = 1; gScanCursor = 0; gResultsShown = 24; uint64_t at; clock_interval_to_deadline(st.state >= NW_STA_AUTH ? 100u : 50u, kMillisecondScale, &at); thread_call_enter_delayed(gCachedScan, at); return 0; }')
    text=replace(text,'      gScanning = 1; gScanCursor = 0; gResultsShown = 0; nw_wifi_scan(ssidLength && ssidLength <= 32 ? ssid : nullptr, ssidLength <= 32 ? ssidLength : 0); return 0; }',
        '      int result=nw_wifi_scan(ssidLength?ssid:nullptr,ssidLength);\n      if(result)return EBUSY;\n      gScanning = 1; gScanCursor = 0; gResultsShown = 0; sheng_wifi_wake(); return 0; }')
    text=replace(text,'      assoc_request a; if (copy_in(rq, &a, sizeof a)) return EFAULT;\n      if (a.ssid_length > 32) return EINVAL;',
        '      log(6, "wifi-net: assoc req len=%u", rq.req_len);\n      assoc_request a; if(rq.req_len<sizeof a){log(6, "wifi-net: assoc reject short len=%u need=%u", rq.req_len, (unsigned)sizeof a);return EINVAL;} if (copy_in(rq, &a, sizeof a)) return EFAULT;\n      if (a.ssid_length > 32||!a.ssid_length||a.key_length>64||(a.key_length&&a.key_cipher!=6&&a.key_cipher!=10)||(a.key_cipher==6&&a.key_length!=32)){log(6, "wifi-net: assoc reject ssid=%u keylen=%u cipher=%u auth=%#x/%#x", a.ssid_length, a.key_length, a.key_cipher, a.auth_lower, a.auth_upper);return EINVAL;}')
    text=replace(text,
        '      const bool hasKey = a.key_length != 0 && a.key_length <= 64; char pass[65]; memset(pass, 0, sizeof pass); if (hasKey) memcpy(pass, a.key, a.key_length);\n'
        '      // cipher 6: the daemon already derived the pairwise master key (32 bytes); the module takes it as 64 hex digits\n'
        '      unsigned keyLength = a.key_length;\n'
        '      if (hasKey && a.key_cipher == 6 && a.key_length == 32) { static const char hex[] = "0123456789abcdef"; for (int i = 0; i < 32; i++) { pass[2 * i] = hex[a.key[i] >> 4]; pass[2 * i + 1] = hex[a.key[i] & 15]; } keyLength = 64; }\n'
        '      gAssocResult = kAssocFailed; gUserJoin = true;\n'
        '      log(6, "wifi-net: join: ssid length %u, bssid given %d, key length %u cipher %u", a.ssid_length, hasBssid, a.key_length, a.key_cipher);\n'
        '      gKeyed = hasKey; int r = nw_wifi_connect(a.ssid, a.ssid_length, hasBssid ? a.bssid : nullptr, hasKey ? pass : nullptr, hasKey ? keyLength : 0);',
        '      const bool pmk = a.key_cipher == 6 && a.key_length == 32;\n'
        '      unsigned keyLength = a.key_length;\n'
        '      if (!pmk && a.key_cipher == 10) { while (keyLength && a.key[keyLength - 1] == 0) --keyLength; }\n'
        '      const bool hasFallback = !keyLength && a.fallback_pmk_len == 32;\n'
        '      if (a.key_length && !keyLength && !hasFallback) { memset(&a, 0, sizeof a); return EINVAL; }\n'
        '      const bool hasKey = keyLength != 0 || hasFallback; char pass[65]; memset(pass, 0, sizeof pass);\n'
        '      if (pmk || hasFallback) { const uint8_t *src = pmk ? a.key : a.fallback_pmk; static const char hex[] = "0123456789abcdef"; for (int i = 0; i < 32; i++) { pass[2 * i] = hex[src[i] >> 4]; pass[2 * i + 1] = hex[src[i] & 15]; } keyLength = 64; }\n'
        '      else if (keyLength) { memcpy(pass, a.key, keyLength); }\n'
        '      gAssocResult = kAssocFailed; gUserJoin = true;\n'
        '      gAuthUpper = hasKey ? (a.auth_upper ? static_cast<uint32_t>(a.auth_upper) : 0x8u) : 0u;\n'
        '      if (a.rsn_ie_len >= 2u && a.rsn_ie_len <= sizeof(gRsnIe) && a.rsn_ie[0] == 48u && static_cast<unsigned>(a.rsn_ie[1]) + 2u == a.rsn_ie_len) { memcpy(gRsnIe, a.rsn_ie, a.rsn_ie_len); gRsnIeLen = a.rsn_ie_len; } else { gRsnIeLen = 0; }\n'
        '      log(6, "wifi-net: join: ssid length %u, bssid given %d, auth %#x/%#x flags %#x rsn %u key length %u cipher %u", a.ssid_length, hasBssid, a.auth_lower, a.auth_upper, a.flags, a.rsn_ie_len, keyLength, a.key_cipher);\n'
        '      gKeyed = hasKey; int r = nw_wifi_connect(a.ssid, a.ssid_length, hasBssid ? a.bssid : nullptr, hasKey ? pass : nullptr, hasKey ? keyLength : 0);')
    text=replace(text,'      return r ? EINVAL : 0; }','      if(!r)sheng_wifi_wake();\n      return r ? EINVAL : 0; }')
    text=replace(text,'    case kDisassociate: case kDeauth: gUserJoin = true; log(6, "wifi-net: leave"); nw_wifi_disconnect(); post_link(false); return 0;',
        '    case kDisassociate: case kDeauth: gUserJoin = true; gAuthUpper = 0; gRsnIeLen = 0; elden_btcoex_arb_set_wifi_freq(0u); log(6, "wifi-net: leave"); nw_wifi_disconnect(); sheng_wifi_wake(); post_link(false); return 0;')
    text=replace(text,'int apple80211(bool set, apple80211req &rq) {',
        'static int set_u32(const apple80211req &rq, uint32_t *outVal) {\n'
        '  if (rq.req_len >= 8u && rq.req_data) { uint32_t in[2] = {}; if (copy_in(rq, in, sizeof in)) return EFAULT; *outVal = in[1]; return 0; }\n'
        '  if (rq.req_len >= 4u && rq.req_data) { uint32_t v = 0; if (copy_in(rq, &v, sizeof v)) return EFAULT; *outVal = v; return 0; }\n'
        '  *outVal = static_cast<uint32_t>(rq.req_val); return 0;\n'
        '}\nint apple80211(bool set, apple80211req &rq) {')
    text=replace(text,'    case kScanCacheClear: case kLocale: case kCountryCode: case kPowerSave: case kAuthType: case kCipherKey: return 0;',
        '    case kPowerSave: {\n'
        '      uint32_t ps_val = rq.req_val ? 1u : 0u;\n'
        '      if (rq.req_len >= 8u && rq.req_data) {\n'
        '        uint32_t in[2] = {};\n'
        '        if (copy_in(rq, in, sizeof in)) return EFAULT;\n'
        '        ps_val = in[1] ? 1u : 0u;\n'
        '      }\n'
        '      if (&elden_wifi_station_set_powersave != nullptr) { elden_wifi_station_set_powersave(ps_val ? 1 : 0); sheng_wifi_wake(); }\n'
        '      return 0; }\n'
        '    case kHostApMode: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      uint32_t v = 0; const int ce = set_u32(rq, &v); if (ce) return ce;\n'
        '      return v == 0u ? 0 : EOPNOTSUPP; }\n'
        '    case kBtCoexFlags: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      uint32_t v = 0; const int ce = set_u32(rq, &v); if (ce) return ce;\n'
        '      elden_btcoex_arb_set_bt_state(&gBtcoexArb, v, __atomic_load_n(&elden_wifi_bt_power, __ATOMIC_ACQUIRE));\n'
        '      return 0; }\n'
        '    case kBtPower: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      uint32_t v = 0; const int ce = set_u32(rq, &v); if (ce) return ce;\n'
        '      elden_btcoex_arb_set_bt_state(&gBtcoexArb, __atomic_load_n(&elden_wifi_btcoex_flags, __ATOMIC_ACQUIRE), v ? 1u : 0u);\n'
        '      return 0; }\n'
        '    case kBtCoexProfile: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      if (rq.req_len != sizeof(btcoex_profile_req) || !rq.req_data) return EINVAL;\n'
        '      btcoex_profile_req prof = {}; if (copy_in(rq, &prof, sizeof prof)) return EFAULT;\n'
        '      return 0; }\n'
        '    case kBtCoexProfileActive: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      uint32_t v = 0; const int ce = set_u32(rq, &v); if (ce) return ce;\n'
        '      __atomic_store_n(&gBtCoexProfileActive, v, __ATOMIC_RELEASE); return 0; }\n'
        '    case kDisplayState: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      uint32_t v = 0; const int ce = set_u32(rq, &v); if (ce) return ce;\n'
        '      __atomic_store_n(&gDisplayState, v ? 1u : 0u, __ATOMIC_RELEASE); return 0; }\n'
        '    case kSetProperty: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      if (rq.req_len < 8u || rq.req_len > 0x1008u || !rq.req_data) return EINVAL;\n'
        '      uint32_t hdr[2] = {}; if (copy_in(rq, hdr, sizeof hdr)) return EFAULT;\n'
        '      if (hdr[1] == 0u || hdr[1] > rq.req_len - 8u) return EINVAL;\n'
        '      return 0; }\n'
        '    case kDhcpRenewalData: case kMovingNetwork: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      if (rq.req_len != 1u || !rq.req_data) return EINVAL;\n'
        '      uint8_t b = 0; return copy_in(rq, &b, 1u) ? EFAULT : 0; }\n'
        '    case kMimoConfig: {\n'
        '      if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '      if (rq.req_len != 4u || !rq.req_data) return EINVAL;\n'
        '      uint32_t m = 0; return copy_in(rq, &m, 4u) ? EFAULT : 0; }\n'
        '    case kClearPmksaCache: case kScanCacheClear: case kLocale: case kCountryCode: case kAuthType: case kCipherKey: return 0;')
    text=replace(text,'  case kPowerSave: return answer_value(rq, 0);',
        '  case kPowerSave: return answer_value(rq, (&elden_wifi_station_get_powersave != nullptr && elden_wifi_station_get_powersave()) ? 1u : 0u);\n'
        '  case kProtMode: {\n'
        '    if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '    if (rq.req_len >= 12u && rq.req_data) { w[0] = 1u; w[1] = 1u; w[2] = 2346u; return copy_out(rq, w, 12u); }\n'
        '    return answer_value(rq, 1u); }\n'
        '  case kIntMit: return gIoctlParityEnabled ? answer_value(rq, 1u) : EOPNOTSUPP;\n'
        '  case kBtCoexFlags: return gIoctlParityEnabled ? answer_value(rq, __atomic_load_n(&elden_wifi_btcoex_flags, __ATOMIC_ACQUIRE)) : EOPNOTSUPP;\n'
        '  case kBtPower: return gIoctlParityEnabled ? answer_value(rq, __atomic_load_n(&elden_wifi_bt_power, __ATOMIC_ACQUIRE)) : EOPNOTSUPP;\n'
        '  case kBtCoexProfileActive: return gIoctlParityEnabled ? answer_value(rq, __atomic_load_n(&gBtCoexProfileActive, __ATOMIC_ACQUIRE)) : EOPNOTSUPP;\n'
        '  case kDisplayState: return gIoctlParityEnabled ? answer_value(rq, __atomic_load_n(&gDisplayState, __ATOMIC_ACQUIRE)) : EOPNOTSUPP;\n'
        '  case kPowerDebugInfo: {\n'
        '    if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '    if (rq.req_len != sizeof(power_debug_info_data) || !rq.req_data) return EINVAL;\n'
        '    power_debug_info_data *pdi = static_cast<power_debug_info_data *>(IOMallocData(sizeof(*pdi)));\n'
        '    if (!pdi) return ENOMEM;\n'
        '    memset(pdi, 0, sizeof(*pdi));\n'
        '    uint64_t nowAbs = 0, nowNs = 0; clock_get_uptime(&nowAbs); absolutetime_to_nanoseconds(nowAbs, &nowNs);\n'
        '    const uint32_t sec = static_cast<uint32_t>(nowNs / 1000000000ULL);\n'
        '    const uint32_t usec = static_cast<uint32_t>((nowNs % 1000000000ULL) / 1000ULL);\n'
        '    const uint32_t scans = __atomic_load_n(&gUserScanCount, __ATOMIC_RELAXED);\n'
        '    pdi->instant_time_stamp = sec; pdi->instant_time_stamp_usec = usec; pdi->instant_user_scan_count = scans;\n'
        '    pdi->cached_time_stamp = sec; pdi->cached_time_stamp_usec = usec; pdi->cached_user_scan_count = scans;\n'
        '    const int ce = copy_out(rq, pdi, sizeof(*pdi)); IOFreeData(pdi, sizeof(*pdi)); return ce; }\n'
        '  case kChannelsInfo: {\n'
        '    if (!gIoctlParityEnabled) return EOPNOTSUPP;\n'
        '    if (rq.req_len != sizeof(channels_info_data) || !rq.req_data) return EINVAL;\n'
        '    channels_info_data *ci = static_cast<channels_info_data *>(IOMallocData(sizeof(*ci)));\n'
        '    if (!ci) return ENOMEM;\n'
        '    memset(ci, 0, sizeof(*ci)); ci->version = 1u; uint16_t cnt = 0;\n'
        '    for (const uint16_t f : kEldenKnownFreqs) {\n'
        '      if (cnt >= 400u) break;\n'
        '      channel ch = {}; fill_channel(ch, f);\n'
        '      const bool five = f >= 4900u; const bool dfs = f >= 5250u && f <= 5730u; const bool wide = five && ch.channel != 165u;\n'
        '      ci->ch_num[cnt] = static_cast<uint8_t>(ch.channel); ci->dfs[cnt] = dfs ? 1u : 0u; ci->passive[cnt] = dfs ? 1u : 0u;\n'
        '      ci->width_40mhz[cnt] = wide ? 1u : 0u; ci->width_80mhz[cnt] = wide ? 1u : 0u; ++cnt;\n'
        '    }\n'
        '    ci->count = cnt; const int ce = copy_out(rq, ci, sizeof(*ci)); IOFreeData(ci, sizeof(*ci)); return ce; }')
    text=replace(text,
        '  case kAuthType: w[0] = 1; w[1] = 1; w[2] = gKeyed ? 0x8 : 0; return copy_out(rq, w, 12);   // {version, lower: open system, upper: WPA2 personal or none}',
        '  case kAuthType: w[0] = 1; w[1] = 1; w[2] = gAuthUpper ? gAuthUpper : (gKeyed ? 0x8u : 0u); return copy_out(rq, w, 12);')
    text=replace(text,
        '  case kCardCaps: {   // a bitmap, bit n in byte n / 8: AES, AES-CCM, power management, short slot and preamble, WPA2, WME, short guard interval at 20 MHz\n'
        '    static const uint8_t has[] = { 2, 3, 6, 9, 10, 14, 17, 19 };\n'
        '    for (uint8_t b : has) out.raw[b / 8] |= static_cast<uint8_t>(1u << (b % 8));\n'
        '    return answer_bytes(rq, out.raw, 12); }',
        '  case kCardCaps: {   // aligned with 21H461 SwitchWLANApple80211 (incl. bit 52 MFP & 20/40/48/49/75)\n'
        '    static const uint8_t has[] = { 2, 3, 6, 9, 10, 14, 17, 19, 20, 40, 48, 49, 52, 75 };\n'
        '    for (uint8_t b : has) out.raw[b / 8] |= static_cast<uint8_t>(1u << (b % 8));\n'
        '    const uint32_t capLen = rq.req_len && rq.req_len < 23u ? (rq.req_len < 12u ? 12u : rq.req_len) : 23u;\n'
        '    return answer_bytes(rq, out.raw, capLen); }\n'
        '  case kRsnIe: {\n'
        '    if (st.state < NW_STA_ASSOC) return ENOENT;\n'
        '    if (gRsnIeLen) return answer_bytes(rq, gRsnIe, gRsnIeLen);\n'
        '    nw_bss_info b; const int count = nw_wifi_bss_count();\n'
        '    for (int i = 0; i < count; ++i) {\n'
        '      if (!nw_wifi_bss_get(i, &b) && !memcmp(b.bssid, st.bssid, 6)) {\n'
        '        uint16_t ieLen = 0; const uint8_t *ie = find_bss_ie(b.ie, b.ie_len, 48u, &ieLen);\n'
        '        if (ie) return answer_bytes(rq, ie, ieLen);\n'
        '      }\n'
        '    }\n'
        '    return ENOENT; }\n'
        '  case kRsnXe: {\n'
        '    if (st.state < NW_STA_ASSOC) return ENOENT;\n'
        '    nw_bss_info b; const int count = nw_wifi_bss_count();\n'
        '    for (int i = 0; i < count; ++i) {\n'
        '      if (!nw_wifi_bss_get(i, &b) && !memcmp(b.bssid, st.bssid, 6)) {\n'
        '        uint16_t ieLen = 0; const uint8_t *ie = find_bss_ie(b.ie, b.ie_len, 244u, &ieLen);\n'
        '        if (ie) return answer_bytes(rq, ie, ieLen);\n'
        '      }\n'
        '    }\n'
        '    return ENOENT; }')
    text=replace(text,
        '  case kRssi: case kNoise: {   // {version, radios, unit (0: dBm), per chain[4], aggregate, extension per chain[4], its aggregate}\n'
        '    if (type == kRssi && st.state != NW_STA_UP) return ENOENT;\n'
        '    const uint32_t v = static_cast<uint32_t>(type == kRssi ? static_cast<int32_t>(st.signal_dbm) : -95);\n'
        '    w[0] = 1; w[1] = 1; w[2] = 0; for (int i = 3; i < 13; i++) w[i] = v; return copy_out(rq, w, 13 * 4); }',
        '  case kRssi: case kNoise: {   // {version, radios, unit (0: dBm), per chain[4], aggregate, extension per chain[4], its aggregate}\n'
        '    if (type == kRssi && st.state < NW_STA_ASSOC) return ENOENT;\n'
        '    const int32_t rssi_dbm = clamp_rssi_dbm(static_cast<int32_t>(st.signal_dbm));\n'
        '    const uint32_t v = static_cast<uint32_t>(type == kRssi ? rssi_dbm : -95);\n'
        '    w[0] = 1; w[1] = 1; w[2] = 0; for (int i = 3; i < 13; i++) w[i] = v; return copy_out(rq, w, 13 * 4); }\n'
        '  case kMcs: { if (st.state < NW_STA_ASSOC) return ENOENT; return answer_value(rq, 9u); }\n'
        '  case kRssiBounds: { const uint32_t rb[4] = { 1u, static_cast<uint32_t>(-95), static_cast<uint32_t>(-50), static_cast<uint32_t>(-75) }; return copy_out(rq, rb, sizeof rb); }\n'
        '  case kLqmSummary: {\n'
        '    if (st.state < NW_STA_ASSOC) return ENOENT;\n'
        '    memset(out.raw, 0, 5536);\n'
        '    const int32_t cr = clamp_rssi_dbm(static_cast<int32_t>(st.signal_dbm));\n'
        '    const uint8_t snr_b = static_cast<uint8_t>(cr > -95 ? (cr + 95) : 0);\n'
        '    out.raw[0x00] = 5u; out.raw[0x01] = static_cast<uint8_t>(static_cast<int8_t>(cr)); out.raw[0x02] = snr_b;\n'
        '    const uint32_t txf = static_cast<uint32_t>(gKindsOut.ip4 + gKindsOut.ip6 + gKindsOut.arp + gKindsOut.other + 1u);\n'
        '    const uint32_t rxf = static_cast<uint32_t>(gRxFrames ? gRxFrames : 1u);\n'
        '    memcpy(out.raw + 0x20, &txf, 4); memcpy(out.raw + 0x80, &rxf, 4); memcpy(out.raw + 0x90, &rxf, 4);\n'
        '    return copy_out(rq, out.raw, 5536); }')
    text=replace(text,
        '  case kPhyMode: w[0] = 1; w[1] = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40; w[2] = st.state == NW_STA_UP ? 0x8 : 0; return copy_out(rq, w, 12);',
        '  case kPhyMode: w[0] = 1; w[1] = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40 | 0x80; w[2] = st.state == NW_STA_UP ? (st.freq_mhz >= 4900u ? 0x80u : 0x8u) : 0u; return copy_out(rq, w, 12);')
    text=replace(text,
        '  case kRate: return answer_value(rq, st.state == NW_STA_UP ? 54 : 0);',
        '  case kRate: return answer_value(rq, st.state == NW_STA_UP ? (st.freq_mhz >= 4900u ? 866u : 144u) : 0u);')
    text=replace(text,
        '    for (int i = 0; i < count; i++) if (!nw_wifi_bss_get(i, &b) && !memcmp(b.bssid, st.bssid, 6)) { fill_result(out.res, b); return copy_out(rq, &out.res, sizeof out.res); }',
        '    for (int i = 0; i < count; i++) if (!nw_wifi_bss_get(i, &b) && !memcmp(b.bssid, st.bssid, 6)) { fill_result(out.res, b); { const int32_t cr = clamp_rssi_dbm(static_cast<int32_t>(st.signal_dbm)); out.res.rssi = static_cast<int16_t>(cr); out.res.snr = static_cast<int16_t>(cr > -95 ? cr + 95 : 0); } return copy_out(rq, &out.res, sizeof out.res); }')
    text=replace(text,'"nativewifi 1" : "WCN7850"','"nativewifi 1" : "Peach HW2.0"')
    # Wave 39 (PR #16): expose full 2.4 GHz (ch 1-13) and 5 GHz (UNII-1/2/2e/3) channel table
    text=replace(text,
        'static const uint16_t known[] = { 2412, 2417, 2422, 2427, 2432, 2437, 2442, 2447, 2452, 2457, 2462, 5180, 5200, 5220, 5240, 5745, 5765, 5785, 5805, 5825 };',
        'const uint16_t (&known)[sizeof(kEldenKnownFreqs) / sizeof(kEldenKnownFreqs[0])] = kEldenKnownFreqs;')
    start=text.index('      char text[200] = "?";');end=text.index('\n    }',start)
    text=text[:start]+'      (void)properties;log(6,"wifi-net: interface naming properties received");'+text[end:]
    # Avoid payload/identity/network-address logging. Counts remain useful.
    start=text.index('void note_frame(');end=text.index('void on_rx(',start)
    text=text[:start]+'''void note_frame(const uint8_t *e,size_t n,bool out){
  if(!e||n<14)return;Kinds &k=out?gKindsOut:gKindsIn;
  const unsigned type=(unsigned)e[12]<<8|e[13];
  if(type==0x0806){k.arp++;return;}if(type==0x86dd){k.ip6++;return;}
  if(type!=0x0800||n<34){k.other++;return;}k.ip4++;
  const uint8_t *ip=e+14;const unsigned ihl=(ip[0]&15)*4;
  if((ip[0]>>4)!=4||ihl<20||n<14+ihl+8||ip[9]!=17)return;
  const uint8_t *udp=ip+ihl;unsigned sp=(unsigned)udp[0]<<8|udp[1],dp=(unsigned)udp[2]<<8|udp[3];
  if((sp==67||sp==68)&&(dp==67||dp==68))k.dhcp++;
}
static mbuf_t gRxBatchHead = nullptr, gRxBatchTail = nullptr;
static uint32_t gRxBatchPkts = 0, gRxBatchBytes = 0;
static bool gRxBatchEnabled = true;
extern "C" void elden_wifi_net_rx_flush(void) {
  mbuf_t head = gRxBatchHead;
  if (!head) return;
  const uint32_t pkts = gRxBatchPkts, bytes = gRxBatchBytes;
  gRxBatchHead = gRxBatchTail = nullptr; gRxBatchPkts = 0; gRxBatchBytes = 0;
  if (!gIf) { mbuf_freem_list(head); return; }
  struct ifnet_stat_increment_param inc; memset(&inc, 0, sizeof inc); inc.packets_in = pkts; inc.bytes_in = bytes;
  const errno_t e = ifnet_input(gIf, head, &inc);
  if (e) { gRxErrors += pkts; gRxLastError = e; } else gRxFrames += pkts;
}
'''+text[end:]
    start=text.index('// en0\'s IPv4 addresses');end=text.index('}  // namespace',start)
    text=text[:start]+'''// Counts only; pump runs on the retained Wi-Fi worker, without new threads.
static void trafficLog(void){
  if(!gIf)return;
  struct ifnet_stats_param stats={};ifnet_stat(gIf,&stats);
  log(6,"wifi-net: packets in %llu out %llu delivered %u refused %u",(unsigned long long)stats.packets_in,
      (unsigned long long)stats.packets_out,gRxFrames,gRxErrors);
}
'''+text[end:]
    text=replace(text,'extern "C" void sheng_wifi_net_start(const uint8_t mac[6]) {\n  if (gIf) return;',
        'extern "C" int elden_wifi_net_start(const uint8_t mac[6]) {\n  if(gIf)return EBUSY;\n  if(!mac||mac[0]&1||!(mac[0]|mac[1]|mac[2]|mac[3]|mac[4]|mac[5]))return EINVAL;\n  int admission=elden_wifi_net_admit();if(admission)return admission;')
    text=replace(text,'  gGrp = lck_grp_alloc_init("sheng-wifi-net", LCK_GRP_ATTR_NULL); gLock = lck_mtx_alloc_init(gGrp, LCK_ATTR_NULL);',
        '  gGrp = lck_grp_alloc_init("elden-wifi-net", LCK_GRP_ATTR_NULL); if(!gGrp)return ENOMEM;\n  gLock = lck_mtx_alloc_init(gGrp, LCK_ATTR_NULL);if(!gLock){lck_grp_free(gGrp);gGrp=nullptr;return ENOMEM;}')
    text=replace(text,'  if (e || !ifp) { log(3, "wifi-net: ifnet allocation failed: %d", e); return; }',
        '  if (e || !ifp) { log(3, "wifi-net: ifnet allocation failed: %d", e); lck_mtx_free(gLock,gGrp);lck_grp_free(gGrp);gLock=nullptr;gGrp=nullptr;return e?e:ENOMEM; }')
    text=replace(text,'  if (e) { log(3, "wifi-net: ifnet attach failed: %d", e); ifnet_release(ifp); return; }',
        '  if (e) { log(3, "wifi-net: ifnet attach failed: %d", e); ifnet_release(ifp);lck_mtx_free(gLock,gGrp);lck_grp_free(gGrp);gLock=nullptr;gGrp=nullptr;return e; }')
    text=replace(text,'  gIf = ifp; ifnet_set_flags(ifp, IFF_UP, IFF_UP);',
        '  gIf = ifp; elden_wifi_wave33a_init_and_selftest(0ULL); __atomic_store_n(&gStopping,0u,__ATOMIC_RELEASE); ifnet_set_flags(ifp, IFF_UP, IFF_UP);')
    start=text.index('  // sheng-wifi-aj=0');end=text.index('\n}',start)
    text=text[:start]+'''  log(6,"wifi-net: en0 attached; original factory identity supplied; capabilities 0x%x",ifnet_capabilities_enabled(ifp));
  return 0;'''+text[end:]
    text+='''
extern "C" int elden_wifi_net_station_ready(uint8_t mac[6]){
  if(!mac)return EINVAL;memset(mac,0,6);
  nw_wifi_status state={};nw_wifi_status_get(&state);
  if(nw_wifi_stats.stage<4||!state.channels)return EAGAIN;
  if(state.mac[0]&1||!(state.mac[0]|state.mac[1]|state.mac[2]|state.mac[3]|state.mac[4]|state.mac[5]))return EINVAL;
  memcpy(mac,state.mac,6);return 0;
}
extern "C" void elden_wifi_net_stop_begin(void){
  elden_wifi_wave33a_init_and_selftest(0ULL);
  elden_wlan_fp_set_link(&gWlanFp,false);
  uint32_t purged=elden_wifi_tx_hold_and_purge(&gWifiTxQueue);
  elden_btcoex_arb_set_wifi_freq(0u);
  native_wifi_logf(6,"ELDEN_WIFI_BTCOEX_SPSC stop purged=%u wbm_rec=%u eapol=%u",
      purged,gBtcoexArb.wbm_stall_recoveries,gBtcoexArb.eapol_completed);
  __atomic_store_n(&gStopping,1u,__ATOMIC_RELEASE);
  // Retain callbacks/services/interface storage until reset. Do not claim an
  // asynchronous ifnet detach is complete while callbacks can still execute.
}
extern "C" int elden_wifi_net_drain(void){
  if(!__atomic_load_n(&gStopping,__ATOMIC_ACQUIRE)||__atomic_load_n(&gInFlight,__ATOMIC_ACQUIRE))return EBUSY;
  if(gIf)ifnet_set_flags(gIf,0,IFF_UP|IFF_RUNNING);
  return 0;
}
extern "C" void elden_wifi_net_pump(uint64_t now_ms){
  NetCall call;if(!call.open)return;static uint64_t next,next_lqm;
  (void)elden_btcoex_arb_check_wbm_stall(&gBtcoexArb,now_ms*1000ULL);
  if(now_ms>=next_lqm){
    nw_wifi_status lst={};nw_wifi_status_get(&lst);
    if(lst.state==NW_STA_UP)post_lqm_snapshot(&lst);
    next_lqm=now_ms+5000;
  }
  if(now_ms>=next){trafficLog();next=now_ms+10000;}
}
'''
    return text.encode('utf-8')
