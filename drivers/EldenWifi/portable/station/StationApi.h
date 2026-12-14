/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#pragma once
#include "../PortableApi.h"
#include "upstream/PianoWifiNet.h"
#undef PIANO_WIFI_8021X_CONTROL
#define PIANO_WIFI_8021X_CONTROL "org.unixnu.elden.wifi.8021x"
#ifdef __cplusplus
extern "C" {
#endif
struct nw_bss_info;
struct nw_wifi_status;
struct nw_wifi_events;
typedef int (*EldenStationPacketReader)(void *,size_t,void *,size_t);
struct EldenStationPort {
    void *context;
    void (*lock)(void *);
    void (*unlock)(void *);
    int (*send)(void *,uint64_t,const void *,uint32_t);
};
struct EldenStationProfile {
    uint8_t ssid[32],psk[64],bssid[6];
    uint8_t ssid_bytes,psk_bytes,security,has_bssid,key_is_pmk;
};
struct EldenStationStatus {
    int step,error,failed_step;
    uint32_t vdev_started,authentication,association,port_open,keys_installed;
    uint32_t rx_frames,tx_frames,rx_eapol,tx_eapol,tx_completions,tx_acked;
};
int elden_wifi_station_requested(void);
int elden_wifi_station_native_start(void);
void elden_wifi_station_native_stop(void);
int elden_wifi_station_port_install(const struct EldenStationPort *);
int elden_wifi_station_port_open(uint64_t);
void elden_wifi_station_port_close(uint64_t);
int elden_wifi_station_port_receive(uint64_t,const uint8_t *,uint32_t);
int elden_wifi_station_profile(const struct EldenStationProfile *);
int elden_wifi_station_bss_get(int,struct nw_bss_info *);
int elden_wifi_station_scan(const uint8_t *,size_t);
int elden_wifi_station_connect(const uint8_t *,size_t,const uint8_t *,const char *,size_t);
int elden_wifi_station_connect_ex(const uint8_t *,size_t,const uint8_t *,const char *,size_t,uint8_t,uint8_t);
void elden_wifi_station_disconnect(void);
void elden_wifi_station_power(int);
int elden_wifi_station_tx(const uint8_t *,size_t);
int elden_wifi_station_tx_packet(void *,size_t,EldenStationPacketReader,void (*)(void *));
void elden_wifi_station_status(struct nw_wifi_status *);
void elden_wifi_station_events(const struct nw_wifi_events *);
void elden_wifi_station_counters(struct EldenStationStatus *);
void elden_wifi_station_set_ps_config(int mode,uint32_t inactivity_ms);
void elden_wifi_station_set_powersave(int requested);
int elden_wifi_station_get_powersave(void);
void elden_wifi_station_set_screen_off(int screen_off);
void elden_wifi_station_set_deep_dtim(uint32_t dtim_val);
int elden_wifi_station_is_idle(void);
struct EldenWifiPerfStats {
    uint32_t perf_flags;
    uint32_t addba_rx,addba_resp_tx,delba_rx,max_ba_win;
    uint32_t tx_no_buf,tx_ring_full,tx_queue_full,rx_recycle_full,rx_multi;
    uint32_t rx_bytes,tx_bytes;
    uint32_t rx_recycled,rx_link_desc,exc_entries,exc_links,rel_entries,refill_taken,refill_posted;
};
void elden_wifi_station_set_phy(uint32_t phy);
void elden_wifi_station_phy_info(uint32_t *kind,uint32_t *mode,uint32_t *width_mhz,uint32_t *center_freq);
void elden_wifi_station_set_perf_flags(uint32_t flags);
void elden_wifi_station_perf_counters(struct EldenWifiPerfStats *out);
#ifdef __cplusplus
}
#endif
