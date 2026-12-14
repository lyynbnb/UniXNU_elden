/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * Pure native PianoWifi Level 4-5 (PBL/BHI/BHIe + MHI + QRTR + QMI WLFW)
 * replacing Linux ath12k/mhi in WifiRuntimeMsiBinding.o for WCN7861 (17cb:110e).
 */
#include <stddef.h>
#include <stdint.h>
#include <stdarg.h>

extern "C" {
void *memset(void *, int, size_t);
void *memcpy(void *, const void *, size_t);
int memcmp(const void *, const void *, size_t);
int strcmp(const char *, const char *);
size_t strlen(const char *);
int snprintf(char *, size_t, const char *, ...);
int vsnprintf(char *, size_t, const char *, va_list);

int elden_wifi_runtime_bind(void *consumer);
int elden_wifi_runtime_unbind(void *consumer);
int elden_wifi_runtime_enable_master(void);
int elden_wifi_runtime_aspm_caps(uint32_t *root_exp, uint32_t *ep_exp, uint32_t *ep_id) __attribute__((weak_import));
int elden_wifi_runtime_l1ss_caps(uint32_t *root_l1ss, uint32_t *ep_l1ss) __attribute__((weak_import));
int elden_wifi_runtime_aspm_root_read(uint32_t off, uint32_t *value) __attribute__((weak_import));
int elden_wifi_runtime_aspm_root_write(uint32_t off, uint32_t value) __attribute__((weak_import));
int elden_wifi_runtime_aspm_ep_read(uint32_t off, uint32_t *value) __attribute__((weak_import));
int elden_wifi_runtime_aspm_ep_write(uint32_t off, uint32_t value) __attribute__((weak_import));
int PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_len) __attribute__((weak_import));
extern volatile uint32_t elden_screen_off_state __attribute__((weak_import));
}

#include "../../net/upstream17/nw_abi.h"
#include "../PortableApi.h"
#include "../station/StationApi.h"
#include "EldenWifiAspm.h"
#include "EldenWifiDeepPs.h"

/* Isolate PianoWifi's QRTR symbols from EldenPower/EldenMotion's QcomQrtr. */
#define qcom_qrtr_init         elden_pw_qrtr_init
#define qcom_qrtr_add_service  elden_pw_qrtr_add_service
#define qcom_qrtr_add_client   elden_pw_qrtr_add_client
#define qcom_qrtr_remove_port  elden_pw_qrtr_remove_port
#define qcom_qrtr_del_client   elden_pw_qrtr_del_client
#define qcom_qrtr_start        elden_pw_qrtr_start
#define qcom_qrtr_receive      elden_pw_qrtr_receive
#define qcom_qrtr_send_data    elden_pw_qrtr_send_data
#define qcom_qrtr_find_remote  elden_pw_qrtr_find_remote
#define qcom_qrtr_send_buffer  elden_pw_qrtr_send_buffer
#define qcom_qrtr_poll         elden_pw_qrtr_poll
#define qcom_qrtr_find_service elden_pw_qrtr_find_service
#define qcom_qmi_parse         elden_pw_qmi_parse
#define qcom_qmi_tlv           elden_pw_qmi_tlv
#define qcom_servloc_answer    elden_pw_servloc_answer

#include "upstream/WifiHw.h"
#include "upstream/WifiMhi.h"
#include "upstream/WifiPbl.h"
#include "upstream/WifiRddm.h"
#include "upstream/WifiChannels.h"
#include "upstream/WifiQrtr.h"
#include "upstream/WifiQmi.h"
#include "upstream/WifiWlfw.h"

/* Include WifiQrtr.c directly inside this TU with prefixed symbols. */
extern "C" {
#include "upstream/WifiQrtr.c"
}

namespace {

using namespace pianowifi;

constexpr uint32_t kL45ArenaBytes = 64u << 20;
constexpr uint32_t kStaArenaBytes = 16u << 20;
constexpr uint32_t kFwTimeoutMs = 15000u;
constexpr uint32_t kQmiTimeoutMs = 10000u;

const struct lx_platform *g_plat;
struct nw_board g_board;
uintptr_t g_bar_va;
uint32_t g_bar_bytes;
uint32_t g_consumer_tag;
bool g_bound;
bool g_started;
bool g_portable_ready;
bool g_station_native_started;
bool g_chip_dead;
bool g_wake_asserted;
static constexpr uint32_t kEldenWifiDeepPsDefault = 3u; /* Default ON (Wave 47-Sprint 10, +0 B boot-args); 0=OFF kill-switch, 1=DTIM, 2=+MHI M2, 3=+PCIe0 L1SS */
static constexpr uint32_t kEldenWifiDeepDtimDefault = 3u;
uint32_t g_deep_ps_mode = kEldenWifiDeepPsDefault;
uint32_t g_deep_ps_dtim = kEldenWifiDeepDtimDefault;
bool g_deep_ps_allow_m2;
eldenwifi::MhiWakeState g_mhi_wake;
eldenwifi::L1ssState g_l1ss;
uint32_t g_l1ss_root_cap;
uint32_t g_l1ss_ep_cap;
static bool mhi_ensure_awake();

void *g_l45_cpu;
uint64_t g_l45_bus;
void *g_sta_cpu;
uint64_t g_sta_bus;

alignas(Arena) uint8_t g_arena_raw[sizeof(Arena)];
alignas(MhiBoot) uint8_t g_boot_raw[sizeof(MhiBoot)];
alignas(MhiContexts) uint8_t g_contexts_raw[sizeof(MhiContexts)];
alignas(Ipcr) uint8_t g_ipcr_raw[sizeof(Ipcr)];
alignas(WlfwClient) uint8_t g_client_raw[sizeof(WlfwClient)];
alignas(Rddm) uint8_t g_rddm_raw[sizeof(Rddm)];
alignas(RddmReport) uint8_t g_rddm_report_raw[sizeof(RddmReport)];
uint8_t g_rddm_scratch[kRddmScratchBytes];
bool g_rddm_armed;
bool g_rddm_dumped;
QcomQrtr g_router;
#define g_arena       (*reinterpret_cast<Arena *>(g_arena_raw))
#define g_boot        (*reinterpret_cast<MhiBoot *>(g_boot_raw))
#define g_contexts    (*reinterpret_cast<MhiContexts *>(g_contexts_raw))
#define g_ipcr        (*reinterpret_cast<Ipcr *>(g_ipcr_raw))
#define g_client      (*reinterpret_cast<WlfwClient *>(g_client_raw))
#define g_rddm        (*reinterpret_cast<Rddm *>(g_rddm_raw))
#define g_rddm_report (*reinterpret_cast<RddmReport *>(g_rddm_report_raw))
struct WlfwExtraAlloc { void *cpu; uint64_t bus; uint32_t bytes; };
WlfwExtraAlloc g_wlfw_extra[64];
unsigned g_wlfw_extra_count;
uint32_t g_wlfw_instance;
uint32_t g_m0_events, g_m1_answers, g_qrtr_unrouted;
uint64_t g_last_report_ms;
struct EldenPortableStatus g_port_status;
struct nw_wifi_events g_saved_events;
bool g_has_saved_events;
bool g_profile_loaded;

static inline void dsb_sy() { __asm__ volatile("dsb sy" ::: "memory"); }

static void l45_log(int level, const char *fmt, ...)
{
    if (!g_plat || !g_plat->log) return;
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    g_plat->log(level, buf);
}

static uint64_t now_ms()
{
    return (g_plat && g_plat->now_ms) ? g_plat->now_ms() : 0;
}

static void sleep_ms(unsigned ms)
{
    if (g_plat && g_plat->sleep_ms) g_plat->sleep_ms(ms);
}

static uint32_t bar_rd(void *, uint32_t off)
{
    if (!g_bar_va || (off & 3u) || off + 4u > g_bar_bytes) return 0xffffffffu;
    return *reinterpret_cast<volatile uint32_t *>(g_bar_va + off);
}

static void bar_wr(void *, uint32_t off, uint32_t value)
{
    if (!g_bar_va || (off & 3u) || off + 4u > g_bar_bytes) return;
    dsb_sy();
    *reinterpret_cast<volatile uint32_t *>(g_bar_va + off) = value;
    dsb_sy();
}

static constexpr uint32_t kWifiPerfWinCache = 1u << 3;
static constexpr uint32_t kWifiPerfAspmDefer = 1u << 4;
static constexpr uint32_t kWifiPerfDefault = 0x3fu;
static uint32_t g_wifi_perf_flags = kWifiPerfDefault;
static uint32_t g_chip_window_cached = 0xffffffffu;
static uint64_t g_chip_window_hits = 0, g_chip_window_misses = 0;
static uint64_t g_aspm_sample_ms = 0, g_last_dp_busy_ms = 0;
static uint32_t g_prev_rx_frames = 0, g_prev_tx_frames = 0, g_prev_rx_bytes = 0, g_prev_tx_bytes = 0;

static inline void chip_select_window(uint32_t address)
{
    const uint32_t win = kChipWindowEnable | ((address >> kChipWindowShift) & kChipWindowMask);
    if ((g_wifi_perf_flags & kWifiPerfWinCache) != 0u && g_chip_window_cached == win) {
        ++g_chip_window_hits;
        return;
    }
    ++g_chip_window_misses;
    bar_wr(nullptr, kChipWindowReg, win);
    (void)bar_rd(nullptr, kChipWindowReg);
    g_chip_window_cached = win;
}

static uint32_t chip_read(void *, uint32_t address)
{
    if (g_mhi_wake.released || g_mhi_wake.inM2) (void)mhi_ensure_awake();
    if (address < kChipWindowStart) return bar_rd(nullptr, address);
    chip_select_window(address);
    return bar_rd(nullptr, kChipWindowStart + (address & kChipWindowRange));
}

static void chip_write(void *, uint32_t address, uint32_t value)
{
    if (g_mhi_wake.released || g_mhi_wake.inM2) (void)mhi_ensure_awake();
    if (address < kChipWindowStart) {
        bar_wr(nullptr, address, value);
        return;
    }
    chip_select_window(address);
    bar_wr(nullptr, kChipWindowStart + (address & kChipWindowRange), value);
}

static void portable_note(void *, int level, const char *line)
{
    if (g_plat && g_plat->log && line) g_plat->log(level, line);
}

static MhiIo mhi_io() { return MhiIo{nullptr, bar_rd, bar_wr}; }
static ChipIo chip_io() { return ChipIo{nullptr, chip_read, chip_write}; }

static int enable_msi()
{
    if (!g_board.cfg_read || !g_board.cfg_write || !g_board.msi_target || !g_board.msi_cap) return -22;
    uint32_t lo = 0, hi = 0, data = 0;
    int rc = g_board.msi_target(&lo, &hi, &data);
    if (rc) return rc;
    uint32_t head = 0;
    rc = g_board.cfg_read((int)g_board.msi_cap, 4, &head);
    if (rc) return rc;
    if ((head & 0xffu) != 0x05u) return -19;
    const uint32_t ctl = head >> 16;
    const bool is64 = (ctl & kMsiCtl64) != 0;
    const bool has_mask = (ctl & kMsiCtlMask) != 0;
    /* Disable MSI while programming, 1 vector (MME = 0), matching PianoWifi & Config.c */
    const uint32_t ctl_off = ctl & ~(kMsiCtlEnable | kMsiCtlMmeMask);
    rc = g_board.cfg_write((int)g_board.msi_cap, 4, (head & 0xffffu) | (ctl_off << 16));
    if (rc) return rc;
    rc = g_board.cfg_write((int)g_board.msi_cap + 4, 4, lo);
    if (rc) return rc;
    if (is64) {
        rc = g_board.cfg_write((int)g_board.msi_cap + 8, 4, hi);
        if (rc) return rc;
    }
    rc = g_board.cfg_write((int)g_board.msi_cap + (is64 ? 12 : 8), 2, data & 0xffffu);
    if (rc) return rc;
    if (has_mask) {
        rc = g_board.cfg_write((int)g_board.msi_cap + (is64 ? 16 : 12), 4, 0);
        if (rc) return rc;
    }
    const uint32_t ctl_on = ctl_off | kMsiCtlEnable;
    rc = g_board.cfg_write((int)g_board.msi_cap, 4, (head & 0xffffu) | (ctl_on << 16));
    if (rc) return rc;
    l45_log(4, "ELDEN_PIANO_L45 msi=1 cap=%#x lo=%#x is64=%u", g_board.msi_cap, lo, (unsigned)is64);
    return 0;
}

static bool wlfw_find(uint32_t *node, uint32_t *port)
{
    if (!qcom_qrtr_find_service(&g_router, kWlfwService, g_wlfw_instance, node, port)) return true;
    for (uint32_t i = 0; i < g_router.remote_count; ++i) {
        if (g_router.remote[i].service == kWlfwService) {
            g_wlfw_instance = g_router.remote[i].instance;
            if (node) *node = g_router.remote[i].node;
            if (port) *port = g_router.remote[i].port;
            return true;
        }
    }
    return false;
}

static int qrtr_send_cb(void *, const uint8_t *packet, uint32_t length)
{
    if (g_mhi_wake.released || g_mhi_wake.inM2) {
        if (!mhi_ensure_awake()) return -1;
    }
    const MhiIo io = mhi_io();
    for (unsigned i = 0; i < kIpcrOutBuffers; ++i) {
        if (g_ipcr.tx[i].va == packet) return ipcrSubmitTx(g_ipcr, io, i, length) ? 0 : -1;
    }
    const int idx = ipcrClaimTx(g_ipcr);
    if (idx < 0 || length > g_ipcr.tx[idx].bytes) return -1;
    memcpy(g_ipcr.tx[idx].va, packet, length);
    return ipcrSubmitTx(g_ipcr, io, (unsigned)idx, length) ? 0 : -1;
}

static void qrtr_rx_cb(void *, QcomQrtr *, uint32_t, uint32_t, uint32_t, const uint8_t *data, uint32_t length)
{
    wlfwReceive(g_client, data, length);
}

static unsigned pump_mhi(bool &stop)
{
    bool fatal = false;
    const MhiIo io = mhi_io();
    const unsigned seen = ipcrPoll(g_ipcr, g_contexts, io,
        [&](uint32_t kind, uint32_t, uint32_t code, uint32_t length, uint8_t *va) {
            switch (kind) {
            case kIpcrPacket:
                if (qcom_qrtr_receive(&g_router, va, length)) ++g_qrtr_unrouted;
                break;
            case kIpcrState:
                if (code == kStateM0) {
                    ++g_m0_events;
                    ipcrRingAll(g_ipcr, g_contexts, io);
                } else if (code == kStateM1) {
                    ++g_m1_answers;
                    const eldenwifi::MhiWakeIo wio = {
                        nullptr, nullptr,
                        [](void *, uint32_t st) { mhiSetState(mhi_io(), st); },
                        nullptr, nullptr, nullptr, nullptr, nullptr
                    };
                    if (eldenwifi::mhiDeepPsOnM1(g_mhi_wake, wio, g_deep_ps_mode >= 2u && g_deep_ps_allow_m2)) {
                        g_wake_asserted = false;
                    } else {
                        mhiSetState(io, kStateM2);
                        mhiDevWake(io, g_boot.reglen, false);
                        mhiDevWake(io, g_boot.reglen, true);
                    }
                } else if (code == kStateSysErr) {
                    fatal = true;
                }
                break;
            case kIpcrEe:
                if (code == kEeRddm) fatal = true;
                break;
            default:
                break;
            }
        });
    if (seen) {
        if (g_mhi_wake.released || g_mhi_wake.inM2) (void)mhi_ensure_awake();
        ipcrPostRx(g_ipcr, io);
    }
    qcom_qrtr_poll(&g_router);
    if (!g_mhi_wake.inM2 || g_wake_asserted || seen) {
        const MhiHealth h = mhiHealth(io, g_boot.bhi);
        if (h.dead()) fatal = true;
    }
    if (fatal) g_chip_dead = true;
    stop = fatal;
    return seen;
}

__attribute__((noinline)) static bool mhi_ensure_awake()
{
    if (!g_mhi_wake.released && !g_mhi_wake.inM2) return true;
    if (!g_bar_va || !g_boot.reglen) return false;
    const eldenwifi::MhiWakeIo wio = {
        nullptr,
        [](void *, bool on) -> bool {
            const bool ok = mhiDevWake(mhi_io(), g_boot.reglen, on);
            if (ok) g_wake_asserted = on;
            return ok;
        },
        [](void *, uint32_t st) { mhiSetState(mhi_io(), st); },
        [](void *) -> uint32_t { return mhiStateRead(g_boot); },
        [](void *) -> bool { return mhiHealth(mhi_io(), g_boot.bhi).dead(); },
        [](void *) -> uint64_t { return now_ms(); },
        [](void *, unsigned ms) { sleep_ms(ms); },
        [](void *) {
            bool s = false;
            (void)pump_mhi(s);
        }
    };
    const bool ok = eldenwifi::mhiDeepPsEnsureAwake(g_mhi_wake, wio, eldenwifi::kMhiDeepPsWakeTimeoutMs);
    g_chip_window_cached = 0xffffffffu;
    if (!ok) {
        l45_log(3, "ELDEN_WIFI_DEEP_PS mhi_wake_timeout state=%#x blocked=1 wakes=%u to=%u",
                g_mhi_wake.lastState, g_mhi_wake.wakes, g_mhi_wake.wakeTimeouts);
    }
    return ok;
}

static void dump_rddm_crash(const char *when)
{
    if (g_rddm_dumped) return;
    g_rddm_dumped = true;
    const MhiIo io = mhi_io();
    MhiHealth h = mhiHealth(io, g_boot.bhi);
    l45_log(3, "ELDEN_PIANO_RDDM %s status=%#x state=%#x ee=%#x err=%#x dbg=%#x/%#x/%#x rxst=%#x",
            when ? when : "", h.status, h.state, h.ee,
            bar_rd(nullptr, g_boot.bhi + kBhiErrCode),
            bar_rd(nullptr, g_boot.bhi + kBhiErrDbg1),
            bar_rd(nullptr, g_boot.bhi + kBhiErrDbg2),
            bar_rd(nullptr, g_boot.bhi + kBhiErrDbg3),
            bar_rd(nullptr, g_boot.bhie + kBhieRxVecStatus));
    const uint64_t start = now_ms();
    while (!h.rddm && !h.gone && now_ms() - start < 1000u) {
        sleep_ms(5);
        h = mhiHealth(io, g_boot.bhi);
    }
    if (!g_rddm_armed) {
        l45_log(3, "ELDEN_PIANO_RDDM not armed");
        return;
    }
    uint32_t poll = kRddmWaiting;
    bool rearmed = false;
    while (now_ms() - start < 4000u) {
        poll = rddmPoll(g_rddm, io, g_boot.bhie);
        if (poll != kRddmWaiting) break;
        if (!rearmed && h.rddm && now_ms() - start >= 1500u) {
            bool touched = false;
            if (g_rddm.segments && g_rddm.seg[0]) {
                for (uint32_t i = 0; i < 4096u; i += 8u) {
                    if (*reinterpret_cast<volatile uint64_t *>(g_rddm.seg[0] + i)) { touched = true; break; }
                }
            }
            if (!touched) {
                rddmArm(g_rddm, io, g_boot.bhie, g_rddm.seq + 0x101u);
                rearmed = true;
            }
        }
        sleep_ms(5);
    }
    l45_log(3, "ELDEN_PIANO_RDDM poll=%s ms=%llu rxst=%#x match=%u rearmed=%u",
            rddmPollName(poll), (unsigned long long)(now_ms() - start), g_rddm.status,
            (unsigned)rddmSessionMatches(g_rddm), (unsigned)rearmed);
    const uint32_t serial = bar_rd(nullptr, g_boot.bhi + kBhiSerialNumber);
    rddmDecode(g_rddm, g_rddm_scratch, [](uint8_t *to, const uint8_t *from, uint32_t n) { memcpy(to, from, n); },
               serial, g_rddm_report);
    l45_log(3, "ELDEN_PIANO_RDDM segs=%u/%u dataEnd=%#llx hdr=%u files=%u",
            g_rddm_report.segmentsWithData, g_rddm.segments, (unsigned long long)g_rddm_report.dataEnd,
            (unsigned)g_rddm_report.header, g_rddm_report.files);
    if (g_rddm_report.reason[0]) {
        l45_log(3, "ELDEN_PIANO_RDDM SFR(%s): %s",
                g_rddm_report.reasonFile >= 0 ? g_rddm_report.file[g_rddm_report.reasonFile].name : "?",
                g_rddm_report.reason);
    } else if (g_rddm_report.why) {
        l45_log(3, "ELDEN_PIANO_RDDM why=%s w0=%#x w1=%#x", g_rddm_report.why, g_rddm_report.word0, g_rddm_report.word1);
    }
    for (unsigned i = 0; i < g_rddm_report.strings; ++i) {
        l45_log(3, "ELDEN_PIANO_RDDM str[%u] +%#llx: %s", i,
                (unsigned long long)g_rddm_report.string[i].at, g_rddm_report.string[i].text);
    }
}

static bool start_ipcr_channel(uint32_t channel)
{
    using namespace ipcrdetail;
    const MhiIo io = mhi_io();
    if (!ipcrStart(g_ipcr, io, channel)) {
        l45_log(3, "ELDEN_PIANO_L45 ipcrStart(%u) refused err=%s", channel, g_ipcr.error ? g_ipcr.error : "none");
        return false;
    }
    const uint64_t began = now_ms(), deadline = began + kMhiCommandTimeoutMs;
    unsigned rerings = 0;
    while (now_ms() < deadline) {
        bool stop = false;
        pump_mhi(stop);
        if (stop) {
            l45_log(3, "ELDEN_PIANO_L45 ipcr(%u) chip-dead ee=%#x state=%#x", channel, mhiEeRead(g_boot), mhiStateRead(g_boot));
            dump_rddm_crash("ipcr-start");
            return false;
        }
        const unsigned slot = (channel == kChanIpcrOut) ? 0u : 1u;
        if (g_ipcr.started[slot]) {
            l45_log(4, "ELDEN_PIANO_L45 ipcr(%u) started ms=%llu rerings=%u", channel, (unsigned long long)(now_ms() - began), rerings);
            return true;
        }
        if (g_ipcr.commandErrors) {
            l45_log(3, "ELDEN_PIANO_L45 ipcr(%u) cmdErr code=%#x", channel, g_ipcr.lastCode);
            return false;
        }
        const uint64_t dt = now_ms() - began;
        if ((rerings == 0 && dt >= 250) || (rerings == 1 && dt >= 1000)) {
            ipcrRingAll(g_ipcr, g_contexts, io);
            ++rerings;
        }
        sleep_ms(2);
    }
    uint8_t *ev = mhiEventCtx(g_contexts, 0);
    l45_log(3, "ELDEN_PIANO_L45 ipcr(%u) timeout st=%#x ee=%#x cmdRp=%#llx cmdWp=%#llx pend=%#llx evRp=%#llx evWp=%#llx",
            channel, mhiStateRead(g_boot), mhiEeRead(g_boot),
            (unsigned long long)get64(g_ipcr.cmd.ctx + kChanRp),
            (unsigned long long)get64(g_ipcr.cmd.ctx + kChanWp),
            (unsigned long long)g_ipcr.cmdPending,
            (unsigned long long)(ev ? get64(ev + 28) : 0),
            (unsigned long long)(ev ? get64(ev + 36) : 0));
    return false;
}

static const char *map_fw_name(const char *name)
{
    if (!name) return nullptr;
    if (!strcmp(name, kRegdbName)) return "regdb.bin";
    if (!strcmp(name, kM3Name)) return "m3.bin";
    if (!strcmp(name, kAuxUcName)) return "aux_ucode.bin";
    if (!strcmp(name, kQdssName)) return "qdss_trace_config.bin";
    /* Wave 39 (PR #16): prefer board-specific BDF if present in firmware cache, else fall back to board.bin */
    if (g_plat && g_plat->fw_get) {
        const uint8_t *probe = nullptr;
        size_t probe_bytes = 0;
        if (g_plat->fw_get(name, &probe, &probe_bytes) == 0 && probe && probe_bytes) return name;
    }
    l45_log(4, "ELDEN_PIANO_L45 bdf-fallback req=%s -> board.bin (board=%#x)", name, g_client.boardId);
    return "board.bin";
}

static uint8_t *wlfw_claim_cb(void *, uint32_t *capacity)
{
    const int idx = ipcrClaimTx(g_ipcr);
    if (idx < 0) return nullptr;
    *capacity = g_ipcr.tx[idx].bytes - QCOM_QRTR_HEADER;
    return g_ipcr.tx[idx].va + QCOM_QRTR_HEADER;
}

static int wlfw_send_cb(void *, uint8_t *buffer, uint32_t length)
{
    uint8_t *base = buffer - QCOM_QRTR_HEADER;
    uint32_t node = 0, port = 0;
    if (!wlfw_find(&node, &port)) return -1;
    for (unsigned i = 0; i < kIpcrOutBuffers; ++i) {
        if (g_ipcr.tx[i].va == base) {
            return qcom_qrtr_send_buffer(&g_router, base, g_ipcr.tx[i].bytes, kQrtrClientPort, node, port, length);
        }
    }
    return -1;
}

static uint32_t wlfw_file_size_cb(void *, const char *name)
{
    const char *mapped = map_fw_name(name);
    if (!mapped || !g_plat || !g_plat->fw_get) return 0;
    const uint8_t *data = nullptr;
    size_t bytes = 0;
    if (g_plat->fw_get(mapped, &data, &bytes) != 0 || !data || !bytes) return 0;
    return (uint32_t)bytes;
}

static int wlfw_file_read_cb(void *, const char *name, uint64_t offset, void *to, uint32_t bytes)
{
    const char *mapped = map_fw_name(name);
    if (!mapped || !g_plat || !g_plat->fw_get || !to) return -1;
    const uint8_t *data = nullptr;
    size_t total = 0;
    if (g_plat->fw_get(mapped, &data, &total) != 0 || !data) return -1;
    if (offset > total || bytes > total - offset) return -1;
    memcpy(to, data + offset, bytes);
    return 0;
}

static uint64_t wlfw_memory_cb(void *, uint32_t bytes, uint8_t **va)
{
    uint64_t bus = 0;
    uint8_t *p = arenaAlloc(g_arena, bytes, &bus);
    if (!p && g_plat && g_plat->dma_alloc && g_wlfw_extra_count < 64u) {
        void *cpu = g_plat->dma_alloc(bytes, &bus);
        if (cpu && bus) {
            g_wlfw_extra[g_wlfw_extra_count++] = WlfwExtraAlloc{cpu, bus, bytes};
            p = static_cast<uint8_t *>(cpu);
        }
    }
    if (!p) return 0;
    if (va) *va = p;
    return bus;
}

static void wlfw_step_cb(void *, int step, const char *what)
{
    l45_log(4, "ELDEN_PIANO_L45 wlfw step=%d %s", step, what ? what : "");
}

static int run_level4_and_level5()
{
    const MhiIo mio = mhi_io();
    const ChipIo cio = chip_io();

    /* 1. Load amss.bin from Elden firmware cache */
    const uint8_t *amss = nullptr;
    size_t amss_bytes = 0;
    if (g_plat->fw_get("amss.bin", &amss, &amss_bytes) != 0 || !amss || amss_bytes <= kMhiSblBytes) {
        l45_log(3, "ELDEN_PIANO_L45 amss.bin missing/short bytes=%llu", (unsigned long long)amss_bytes);
        return -2;
    }
    FwLayout layout;
    const uint8_t *magic2 = amss + kMhiSblBytes;
    if (!firmwareLayoutFromMagic(magic2, (uint32_t)amss_bytes, kMhiSblBytes, layout)) {
        l45_log(3, "ELDEN_PIANO_L45 invalid amss layout bytes=%llu", (unsigned long long)amss_bytes);
        return -22;
    }
    const uint32_t segments = (layout.imageBytes + kMhiSegBytes - 1u) / kMhiSegBytes;
    if (segments == 0 || segments > kMhiMaxSegments) return -22;

    /* 2. Allocate 32 MiB contiguous DMA arena for Level 4-5 */
    g_l45_cpu = g_plat->dma_alloc(kL45ArenaBytes, &g_l45_bus);
    if (!g_l45_cpu || !g_l45_bus) {
        l45_log(3, "ELDEN_PIANO_L45 dma_alloc 32MiB failed");
        return -12;
    }
    g_arena = Arena{static_cast<uint8_t *>(g_l45_cpu), g_l45_bus, kL45ArenaBytes, 0};

    /* 3. Stage SBL + BHIe segments + BHIe vector table */
    uint64_t sbl_bus = 0, table_bus = 0;
    uint8_t *sbl_va = arenaAlloc(g_arena, kMhiSblBytes, &sbl_bus);
    if (!sbl_va) return -12;
    memcpy(sbl_va, amss + layout.sblOffset, layout.sblBytes);

    uint64_t seg_bus[kMhiMaxSegments] = {};
    for (uint32_t i = 0; i < segments; ++i) {
        uint8_t *sv = arenaAlloc(g_arena, kMhiSegBytes, &seg_bus[i]);
        if (!sv) return -12;
        const uint32_t done = i * kMhiSegBytes;
        const uint32_t left = layout.imageBytes - done;
        memcpy(sv, amss + layout.imageOffset + done, left < kMhiSegBytes ? left : kMhiSegBytes);
    }
    BhieEntry *table = reinterpret_cast<BhieEntry *>(arenaAlloc(g_arena, 4096u, &table_bus));
    if (!table) return -12;
    const uint32_t table_entries = bhieTable(table, 4096u / sizeof(BhieEntry), seg_bus, layout.imageBytes, kMhiSegBytes);
    if (!table_entries) return -12;

    /* 4. Open MHI registers, plan contexts, run chipPowerOnReset + clear RX vectors + arm RDDM, then enable MSI + Bus Master (exact PianoWifi order) */
    if (!mhiOpen(g_boot, mio, g_bar_bytes)) {
        l45_log(3, "ELDEN_PIANO_L45 mhiOpen failed err=%d", (int)g_boot.error);
        return -5;
    }
    uint64_t ctx_bus = 0;
    uint8_t *ctx_va = arenaAlloc(g_arena, kMhiContextBytes, &ctx_bus);
    if (!ctx_va || !mhiContextsPlan(g_contexts, ctx_va, ctx_bus, kMhiContextBytes)) return -12;

    ChipReset cr;
    chipPowerOnReset(cio, sleep_ms, g_boot.bhi, cr);
    const unsigned rx_cleared = mhiClearRxVectors(g_boot);
    l45_log(4, "ELDEN_PIANO_L45 chipReset ee=%#x mhi=%#x->%#x linkLost=%u rxClr=%u l45Bus=%#llx",
            cr.ee, cr.mhiStatusBefore, cr.mhiStatusAfter, (unsigned)cr.linkLost, rx_cleared,
            (unsigned long long)g_l45_bus);
    if (cr.linkLost) return -5;

    if (rddmPlan(g_rddm, g_arena, kRddmBytes)) {
        rddmArm(g_rddm, mio, g_boot.bhie, (uint32_t)(now_ms() * 2654435761u) | 1u);
        g_rddm_armed = true;
        l45_log(4, "ELDEN_PIANO_L45 rddm armed segs=%u table=%#llx seq=%#x",
                g_rddm.segments, (unsigned long long)g_rddm.tableBus, g_rddm.seq);
    }

    int rc = enable_msi();
    if (rc) {
        l45_log(3, "ELDEN_PIANO_L45 enable_msi failed rc=%d", rc);
        return rc;
    }
    rc = elden_wifi_runtime_enable_master();
    if (rc) {
        l45_log(3, "ELDEN_PIANO_L45 enable_master failed rc=%d", rc);
        return rc;
    }

    /* 5. Plan IPCR channels 20/21 before doorbell */
    if (!ipcrPlan(g_ipcr, g_arena, g_contexts)) return -12;
    dsb_sy();

    /* 6. BHI + BHIe firmware load to Mission Mode */
    uint32_t phase = mhiBegin(g_boot, 0, sbl_bus, layout.sblBytes, table_bus,
                              table_entries * (uint32_t)sizeof(BhieEntry), (uint32_t)now_ms() | 1u);
    const uint64_t l4_start = now_ms();
    uint64_t since = l4_start;
    uint32_t last_phase = phase;
    while (phase != kMhiDone && phase != kMhiFailed) {
        if (phase == kMhiNeedContexts) {
            dsb_sy();
            mhiContextsProgram(g_contexts, mio, g_boot.reglen);
            phase = mhiContextsDone(g_boot);
        } else {
            phase = mhiStep(g_boot);
            if (phase != kMhiNeedContexts && phase != kMhiDone && phase != kMhiFailed) {
                mhiEventAck(g_contexts, mio, g_boot.reglen);
            }
        }
        const uint64_t t = now_ms();
        if (phase != last_phase) {
            l45_log(4, "ELDEN_PIANO_L45 mhi phase=%s ee=%s state=%#x ms=%llu",
                    mhiPhaseName(phase), mhiEeName(g_boot.ee), g_boot.state, (unsigned long long)(t - l4_start));
            last_phase = phase;
            since = t;
        }
        if (t - since > kFwTimeoutMs) {
            phase = mhiTimedOut(g_boot);
            break;
        }
        sleep_ms(5);
    }
    if (phase != kMhiDone) {
        l45_log(3, "ELDEN_PIANO_L45 level4 FAILED phase=%s err=%s code=%#x dbg=%#x/%#x/%#x",
                mhiPhaseName(g_boot.failedPhase), mhiFailName(g_boot.error),
                g_boot.errcode, g_boot.errdbg[0], g_boot.errdbg[1], g_boot.errdbg[2]);
        if (g_boot.error == kMhiErrRddm || g_boot.error == kMhiErrSysErr) dump_rddm_crash("level4");
        return -110;
    }

    /* 7. Mission Mode: assert MHI DEV_WAKE (ch 127 = 1) ONCE, NEVER touch 0x3004! */
    g_wake_asserted = mhiDevWake(mio, g_boot.reglen, true);
    l45_log(4, "ELDEN_PIANO_L45 mission-mode ms=%llu devWake=%u",
            (unsigned long long)(now_ms() - l4_start), (unsigned)g_wake_asserted);
    if (mhiHealth(mio, g_boot.bhi).dead()) {
        dump_rddm_crash("after-mission-mode");
        return -5;
    }

    /* 8. Level 5: IPCR channels 20/21 + QRTR + QMI WLFW (mode=1, shadow=0!) */
    if (!ipcrOpen(g_ipcr, mio, g_boot.reglen)) return -5;
    if (!start_ipcr_channel(kChanIpcrOut) || !start_ipcr_channel(kChanIpcrIn)) {
        l45_log(3, "ELDEN_PIANO_L45 IPCR channel start failed");
        return -5;
    }
    ipcrPostRx(g_ipcr, mio);
    if (!ipcrRxPosted(g_ipcr)) return -5;

    qcom_qrtr_init(&g_router, kQrtrLocalNode, qrtr_send_cb, nullptr);
    if (qcom_qrtr_add_client(&g_router, kQrtrClientPort, qrtr_rx_cb, nullptr) != 0) return -12;

    const uint64_t hello_from = now_ms();
    bool died = false;
    while (!g_router.hello_received && now_ms() - hello_from < 500u) {
        bool stop = false;
        pump_mhi(stop);
        if (stop) { died = true; break; }
        sleep_ms(2);
    }
    if (!g_router.hello_sent && !died) qcom_qrtr_start(&g_router);

    uint32_t node = 0, port = 0;
    uint64_t deadline = now_ms() + kQmiTimeoutMs;
    while (!died && now_ms() < deadline) {
        bool stop = false;
        pump_mhi(stop);
        if (stop) { died = true; break; }
        if (wlfw_find(&node, &port)) break;
        sleep_ms(5);
    }
    if (died || !wlfw_find(&node, &port)) {
        l45_log(3, "ELDEN_PIANO_L45 WLFW service not announced died=%u hello=%u",
                (unsigned)died, (unsigned)g_router.hello_received);
        if (died) dump_rddm_crash("qrtr-wait");
        return -110;
    }

    WlfwIo wio = {};
    wio.claim = wlfw_claim_cb;
    wio.send = wlfw_send_cb;
    wio.file_size = wlfw_file_size_cb;
    wio.file_read = wlfw_file_read_cb;
    wio.memory = wlfw_memory_cb;
    wio.step = wlfw_step_cb;
    if (!wlfwStart(g_client, wio, /*mode=*/1u, /*shadow=*/0u)) {
        l45_log(3, "ELDEN_PIANO_L45 wlfwStart failed err=%s", wlfwErrorName(g_client.error));
        return -5;
    }

    int last_step = g_client.step;
    unsigned heard = 0;
    deadline = now_ms() + kQmiTimeoutMs;
    while (g_client.step != kWlfwStepDone && g_client.step != kWlfwStepStopped) {
        bool stop = false;
        pump_mhi(stop);
        if (stop) { wlfwTimedOut(g_client); break; }
        const unsigned now_heard = g_client.responses + g_client.indications;
        if (g_client.step != last_step || now_heard != heard) {
            last_step = g_client.step;
            heard = now_heard;
            deadline = now_ms() + kQmiTimeoutMs;
            continue;
        }
        if (now_ms() > deadline) {
            wlfwTimedOut(g_client);
            break;
        }
        sleep_ms(2);
    }
    if (g_client.step != kWlfwStepDone) {
        l45_log(3, "ELDEN_PIANO_L45 WLFW failed step=%d(%s) err=%s result=%u/%#x board=%#x",
                g_client.step, wlfwStepName(g_client.step), wlfwErrorName(g_client.error),
                g_client.result, g_client.resultError, g_client.boardId);
        if (g_chip_dead) dump_rddm_crash("wlfw");
        return -110;
    }
    l45_log(4, "ELDEN_PIANO_L45 WLFW DONE chip=%#x board=%#x fw=%#x arenaUsed=%u/%u m1=%u",
            g_client.chipId, g_client.boardId, g_client.fwVersion,
            g_arena.used, g_arena.bytes, g_m1_answers);
    return 0;
}

}  // namespace

extern "C" {

struct nw_wifi_stats nw_wifi_stats;

void nw_wifi_set_platform(const struct lx_platform *plat)
{
    g_plat = plat;
}

void nw_wifi_irq_mode(int) {}
void nw_wifi_irq_pending(uint32_t) {}
void nw_wifi_poll(void) {}

unsigned nw_wifi_wait_ms(unsigned max_ms)
{
    return max_ms > 5u ? 5u : max_ms;
}

void nw_wifi_set_events(const struct nw_wifi_events *ev)
{
    if (ev) {
        g_saved_events = *ev;
        g_has_saved_events = true;
    } else {
        memset(&g_saved_events, 0, sizeof(g_saved_events));
        g_has_saved_events = false;
    }
    elden_wifi_station_events(g_has_saved_events ? &g_saved_events : nullptr);
}

void nw_wifi_platform_shutdown(void) {}

int nw_wifi_bss_count(void)
{
    return (int)g_port_status.bss;
}

int nw_wifi_bss_get(int index, struct nw_bss_info *out)
{
    return elden_wifi_station_bss_get(index, out);
}

int nw_wifi_scan(const uint8_t *ssid, size_t len)
{
    return elden_wifi_station_scan(ssid, len);
}

int nw_wifi_connect(const uint8_t *ssid, size_t slen, const uint8_t *bssid, const char *pass, size_t plen)
{
    return elden_wifi_station_connect(ssid, slen, bssid, pass, plen);
}

void nw_wifi_disconnect(void)
{
    elden_wifi_station_disconnect();
}

void nw_wifi_power(int enabled)
{
    elden_wifi_station_power(enabled);
}

void nw_wifi_status_get(struct nw_wifi_status *st)
{
    elden_wifi_station_status(st);
}

int nw_wifi_tx(const uint8_t *eth, size_t len)
{
    return elden_wifi_station_tx(eth, len);
}

int nw_wifi_tx_packet(void *context, size_t length, nw_packet_reader reader, void (*release)(void *))
{
    return elden_wifi_station_tx_packet(context, length, reader, release);
}

/* Unused legacy Linux control-socket stubs (Station uses elden_wifi_station_port_* instead). */
int nw_wifi_control_attach(uint64_t *session) { if (session) *session = 0; return -19; }
void nw_wifi_control_detach(uint64_t) {}
int nw_wifi_control_receive(uint64_t, size_t, int (*)(void *, void *, size_t), void *) { return -19; }
void nw_wifi_control_stats_get(void *out) { if (out) memset(out, 0, 64); }
int nw_wifi_control_transport_set(const void *) { return 0; }
void nw_wifi_control_writable(uint64_t) {}

static constexpr uint32_t kEldenWifiAspmDefault = 1u; /* Wave 47-S4 promoted default-on (+0 B boot-args); =0 fuse, =2 dark-idle */
static eldenwifi::AspmState g_aspm = {};
static uint32_t g_aspm_mode = kEldenWifiAspmDefault;
static uint32_t g_aspm_root_exp = 0u;
static uint32_t g_aspm_ep_exp = 0u;
static uint32_t g_aspm_ep_id = 0u;

static int elden_aspm_root_rd(void *, uint32_t off, uint32_t *v)
{
    return (&elden_wifi_runtime_aspm_root_read != nullptr) ? elden_wifi_runtime_aspm_root_read(off, v) : -19;
}
static int elden_aspm_root_wr(void *, uint32_t off, uint32_t v)
{
    return (&elden_wifi_runtime_aspm_root_write != nullptr) ? elden_wifi_runtime_aspm_root_write(off, v) : -19;
}
static int elden_aspm_ep_rd(void *, uint32_t off, uint32_t *v)
{
    return (&elden_wifi_runtime_aspm_ep_read != nullptr) ? elden_wifi_runtime_aspm_ep_read(off, v) : -19;
}
static int elden_aspm_ep_wr(void *, uint32_t off, uint32_t v)
{
    return (&elden_wifi_runtime_aspm_ep_write != nullptr) ? elden_wifi_runtime_aspm_ep_write(off, v) : -19;
}
static const eldenwifi::AspmIo g_aspm_io = {
    nullptr, elden_aspm_root_rd, elden_aspm_root_wr, elden_aspm_ep_rd, elden_aspm_ep_wr
};

static const eldenwifi::L1ssIo g_l1ss_io = {
    nullptr, elden_aspm_root_rd, elden_aspm_root_wr, elden_aspm_ep_rd, elden_aspm_ep_wr
};

__attribute__((noinline)) static void elden_wifi_deep_ps_stop(void)
{
    g_deep_ps_allow_m2 = false;
    if (g_mhi_wake.released || g_mhi_wake.inM2) (void)mhi_ensure_awake();
    if (g_l1ss.applied && g_l1ss_root_cap) {
        eldenwifi::l1ssRootOff(g_l1ss, g_l1ss_io, g_l1ss_root_cap);
        l45_log(4, "ELDEN_WIFI_L1SS stop root_off rctl1=%08x", g_l1ss.rootCtl1);
    }
    g_l1ss_root_cap = 0u;
    g_l1ss_ep_cap = 0u;
}

__attribute__((noinline)) static void elden_wifi_deep_ps_turn(int scr_off, int active_work, uint64_t t)
{
    if (g_deep_ps_mode < 2u && !g_mhi_wake.released && !g_mhi_wake.inM2 && !g_l1ss.applied) return;
    const bool ready = (nw_wifi_stats.stage >= 4);
    const bool sta_idle = ready && (elden_wifi_station_is_idle() != 0);
    if (active_work || !scr_off || !sta_idle) {
        g_deep_ps_allow_m2 = false;
        g_mhi_wake.lastActivityMs = t;
        if (g_mhi_wake.released || g_mhi_wake.inM2) (void)mhi_ensure_awake();
    } else if (g_deep_ps_mode >= 2u && !g_mhi_wake.blocked) {
        g_deep_ps_allow_m2 = true;
        if (eldenwifi::mhiDeepPsCanSleep(g_mhi_wake, true, scr_off != 0, sta_idle,
                                         active_work != 0, t, eldenwifi::kMhiDeepPsIdleDelayMs)) {
            const eldenwifi::MhiWakeIo wio = {
                nullptr,
                [](void *, bool on) -> bool {
                    const bool ok = mhiDevWake(mhi_io(), g_boot.reglen, on);
                    if (ok) g_wake_asserted = on;
                    return ok;
                },
                nullptr, nullptr, nullptr, nullptr, nullptr, nullptr
            };
            (void)eldenwifi::mhiDeepPsReleaseWake(g_mhi_wake, wio);
        }
    }
    if (g_deep_ps_mode >= 3u || g_l1ss.applied) {
        const bool want_l1ss = (g_deep_ps_mode >= 3u) && ready && (scr_off != 0) && (g_aspm.applied != 0u);
        if (eldenwifi::l1ssDue(g_l1ss, want_l1ss)) {
            if ((!g_aspm_root_exp || !g_aspm_ep_exp || !g_aspm_ep_id) &&
                &elden_wifi_runtime_aspm_caps != nullptr) {
                (void)elden_wifi_runtime_aspm_caps(&g_aspm_root_exp, &g_aspm_ep_exp, &g_aspm_ep_id);
            }
            if ((!g_l1ss_root_cap || !g_l1ss_ep_cap) && &elden_wifi_runtime_l1ss_caps != nullptr) {
                (void)elden_wifi_runtime_l1ss_caps(&g_l1ss_root_cap, &g_l1ss_ep_cap);
            }
            if (g_aspm_root_exp && g_aspm_ep_exp && g_aspm_ep_id && g_l1ss_root_cap && g_l1ss_ep_cap) {
                const bool restore_l1 = (g_aspm_mode == 1u) || (g_aspm_mode == 2u && scr_off != 0);
                const uint32_t r = eldenwifi::l1ssApply(
                    g_l1ss, g_l1ss_io, g_aspm_root_exp, g_aspm_ep_exp,
                    g_l1ss_root_cap, g_l1ss_ep_cap, g_aspm_ep_id, want_l1ss, restore_l1);
                l45_log(4, "ELDEN_WIFI_L1SS req=%u outcome=%s applied=%u blocked=%u en=%x rcap=%08x ecap=%08x rctl1=%08x ectl1=%08x",
                        want_l1ss ? 1u : 0u, eldenwifi::l1ssOutcomeName(r), g_l1ss.applied, g_l1ss.blocked,
                        g_l1ss.enabledBits, g_l1ss.rootCap, g_l1ss.endpointCap,
                        g_l1ss.rootCtl1, g_l1ss.endpointCtl1);
            }
        }
    }
}

__attribute__((noinline)) static void elden_wifi_aspm_stop(void)
{
    if (g_aspm.applied && g_aspm_root_exp) {
        eldenwifi::aspmRootOff(g_aspm, g_aspm_io, g_aspm_root_exp);
        l45_log(4, "ELDEN_WIFI_ASPM stop root_off rctl=%04x", g_aspm.rootCtl);
    }
    g_aspm_root_exp = 0u;
    g_aspm_ep_exp = 0u;
    g_aspm_ep_id = 0u;
}

__attribute__((noinline)) static void elden_wifi_aspm_turn(int scr_off, uint64_t t, bool dp_active)
{
    if (g_aspm_mode == 0u && !g_aspm.applied) return;
    const bool defer = (g_wifi_perf_flags & kWifiPerfAspmDefer) != 0u;
    if (g_aspm.applied && (!defer || t - g_aspm_sample_ms >= 100u)) {
        g_aspm_sample_ms = t;
        uint32_t dbg0 = 0u;
        if (elden_aspm_root_rd(nullptr, eldenwifi::kAspmPortDebug0, &dbg0) == 0) {
            eldenwifi::aspmSample(g_aspm, dbg0);
        }
    }
    const bool ready = (nw_wifi_stats.stage >= 4);
    const bool recent_traffic = defer && scr_off == 0 && (dp_active || (g_last_dp_busy_ms != 0u && t - g_last_dp_busy_ms < 5000u));
    const bool want = ready && !recent_traffic && ((g_aspm_mode == 1u) || (g_aspm_mode == 2u && scr_off != 0));
    if (!eldenwifi::aspmDue(g_aspm, want)) return;
    if (!g_aspm_root_exp || !g_aspm_ep_exp || !g_aspm_ep_id) {
        if (&elden_wifi_runtime_aspm_caps == nullptr ||
            elden_wifi_runtime_aspm_caps(&g_aspm_root_exp, &g_aspm_ep_exp, &g_aspm_ep_id) != 0) {
            return;
        }
    }
    const uint32_t r = eldenwifi::aspmApply(
        g_aspm, g_aspm_io, g_aspm_root_exp, g_aspm_ep_exp, g_aspm_ep_id, want);
    l45_log(4, "ELDEN_WIFI_ASPM req=%u outcome=%s applied=%u blocked=%u rcap=%08x rctl=%04x ecap=%08x ectl=%04x chg=%u fail=%u",
            want ? 1u : 0u, eldenwifi::aspmOutcomeName(r), g_aspm.applied, g_aspm.blocked,
            g_aspm.rootCap, g_aspm.rootCtl, g_aspm.endpointCap, g_aspm.endpointCtl,
            g_aspm.changes, g_aspm.failures);
}

void nw_wifi_stop(void)
{
    g_chip_window_cached = 0xffffffffu;
    elden_wifi_deep_ps_stop();
    elden_wifi_aspm_stop();
    if (g_portable_ready) {
        const uint64_t deadline = now_ms() + 1000u;
        while (now_ms() < deadline) {
            if (elden_wifi_portable_stop_tick(&g_consumer_tag, now_ms()) != 0) break;
            sleep_ms(5);
        }
        elden_wifi_portable_disable(&g_consumer_tag);
        g_portable_ready = false;
    }
    if (g_station_native_started) {
        elden_wifi_station_native_stop();
        g_station_native_started = false;
    }
    if (g_wake_asserted && g_bar_va && g_boot.reglen) {
        mhiDevWake(mhi_io(), g_boot.reglen, false);
        g_wake_asserted = false;
    }
    if (g_plat && g_plat->dma_free) {
        for (unsigned i = 0; i < g_wlfw_extra_count; ++i) {
            if (g_wlfw_extra[i].cpu) {
                g_plat->dma_free(g_wlfw_extra[i].bytes, g_wlfw_extra[i].cpu, g_wlfw_extra[i].bus);
            }
        }
    }
    g_wlfw_extra_count = 0;
    if (g_sta_cpu && g_plat && g_plat->dma_free) {
        g_plat->dma_free(kStaArenaBytes, g_sta_cpu, g_sta_bus);
        g_sta_cpu = nullptr;
        g_sta_bus = 0;
    }
    if (g_l45_cpu && g_plat && g_plat->dma_free) {
        g_plat->dma_free(kL45ArenaBytes, g_l45_cpu, g_l45_bus);
        g_l45_cpu = nullptr;
        g_l45_bus = 0;
    }
    if (g_bound) {
        elden_wifi_runtime_unbind(&g_consumer_tag);
        g_bound = false;
    }
    g_started = false;
}

int nw_wifi_start(const struct lx_platform *plat, const struct nw_board *board)
{
    if (!plat || !board || !board->bar || board->bar_len < 0x100000u) return -22;
    g_plat = plat;
    g_board = *board;
    g_bar_va = reinterpret_cast<uintptr_t>(board->bar);
    g_bar_bytes = (board->bar_len > kBar0BytesExpected) ? kBar0BytesExpected : (uint32_t)board->bar_len;
    g_bound = false;
    g_started = false;
    g_portable_ready = false;
    g_station_native_started = false;
    g_chip_dead = false;
    g_wake_asserted = false;
    g_l45_cpu = nullptr; g_l45_bus = 0;
    g_sta_cpu = nullptr; g_sta_bus = 0;
    g_rddm_armed = false; g_rddm_dumped = false;
    g_wlfw_extra_count = 0;
    g_profile_loaded = false;
    g_m0_events = g_m1_answers = g_qrtr_unrouted = 0;
    g_last_report_ms = 0;
    g_wlfw_instance = kWlfwInstanceWord;
    memset(&nw_wifi_stats, 0, sizeof(nw_wifi_stats));
    memset(&g_port_status, 0, sizeof(g_port_status));
    renew(g_arena);
    renew(g_boot);
    renew(g_contexts);
    renew(g_ipcr);
    renew(g_client);
    renew(g_rddm);

    int rc = elden_wifi_runtime_bind(&g_consumer_tag);
    if (rc) {
        nw_wifi_stats.last_err = rc;
        return rc;
    }
    g_bound = true;
    nw_wifi_stats.stage = 2;

    rc = run_level4_and_level5();
    if (rc) {
        nw_wifi_stats.last_err = rc;
        nw_wifi_stop();
        return rc;
    }

    /* Handoff to Level 6-8 (Station.cpp) with pure PianoWifi BAR0 ChipIo */
    g_sta_cpu = g_plat->dma_alloc(kStaArenaBytes, &g_sta_bus);
    if (!g_sta_cpu || !g_sta_bus) {
        nw_wifi_stats.last_err = -12;
        nw_wifi_stop();
        return -12;
    }
    uint8_t mac[6] = {0x02, 0x70, 0x00, 0x00, 0x78, 0x61};
    const uint8_t *mac_data = nullptr;
    size_t mac_bytes = 0;
    if (g_plat->fw_get && g_plat->fw_get("wlan_mac.bin", &mac_data, &mac_bytes) == 0 && mac_data && mac_bytes >= 12) {
        auto hex_val = [](uint8_t c) -> int {
            if (c >= '0' && c <= '9') return c - '0';
            if (c >= 'a' && c <= 'f') return c - 'a' + 10;
            if (c >= 'A' && c <= 'F') return c - 'A' + 10;
            return -1;
        };
        const char *key = "Intf0MacAddress=";
        const size_t klen = 16;
        for (size_t i = 0; i + klen + 12 <= mac_bytes; ++i) {
            if (memcmp(mac_data + i, key, klen) == 0) {
                uint8_t parsed[6] = {};
                bool ok = true;
                for (unsigned b = 0; b < 6; ++b) {
                    int hi = hex_val(mac_data[i + klen + 2 * b]);
                    int lo = hex_val(mac_data[i + klen + 2 * b + 1]);
                    if (hi < 0 || lo < 0) { ok = false; break; }
                    parsed[b] = (uint8_t)((hi << 4) | lo);
                }
                if (ok && (parsed[0] & 1u) == 0 && (parsed[0] | parsed[1] | parsed[2] | parsed[3] | parsed[4] | parsed[5])) {
                    memcpy(mac, parsed, 6);
                }
                break;
            }
        }
    }
    rc = elden_wifi_station_native_start();
    l45_log(4, "ELDEN_PIANO_L45 station_native_start rc=%d (pure PianoWifi L4-L8)", rc);
    if (rc) {
        nw_wifi_stats.last_err = rc;
        nw_wifi_stop();
        return rc;
    }
    g_station_native_started = true;
    struct EldenPortableIo pio = {&g_consumer_tag, chip_read, chip_write, portable_note};
    rc = elden_wifi_portable_prepare(&pio, g_sta_cpu, g_sta_bus, kStaArenaBytes, mac, now_ms());
    if (rc) {
        l45_log(3, "ELDEN_PIANO_L45 portable_prepare failed rc=%d", rc);
        nw_wifi_stats.last_err = rc;
        nw_wifi_stop();
        return rc;
    }
    g_portable_ready = true;
    uint32_t ps_mode = 1u;
    uint32_t ps_idle_ms = 200u;
    if (&PE_parse_boot_argn != nullptr) {
        (void)PE_parse_boot_argn("elden-wifi-ps", &ps_mode, sizeof(ps_mode));
        (void)PE_parse_boot_argn("elden-wifi-psidle", &ps_idle_ms, sizeof(ps_idle_ms));
    }
    if (ps_idle_ms < 50u || ps_idle_ms > 5000u) ps_idle_ms = 200u;
    elden_wifi_station_set_ps_config((int)ps_mode, ps_idle_ms);
    l45_log(4, "ELDEN_WIFI_PS mode=%u idle_ms=%u", ps_mode, ps_idle_ms);
    uint32_t aspm_mode = kEldenWifiAspmDefault;
    if (&PE_parse_boot_argn != nullptr) {
        (void)PE_parse_boot_argn("elden-wifi-aspm", &aspm_mode, sizeof(aspm_mode));
    }
    if (aspm_mode > 2u) aspm_mode = kEldenWifiAspmDefault;
    g_aspm_mode = aspm_mode;
    g_aspm_root_exp = 0u;
    g_aspm_ep_exp = 0u;
    g_aspm_ep_id = 0u;
    eldenwifi::aspmNewPass(g_aspm);
    l45_log(4, "ELDEN_WIFI_ASPM init mode=%u default=%u", g_aspm_mode, kEldenWifiAspmDefault);
    uint32_t deep_ps_mode = kEldenWifiDeepPsDefault;
    uint32_t deep_ps_dtim = kEldenWifiDeepDtimDefault;
    if (&PE_parse_boot_argn != nullptr) {
        (void)PE_parse_boot_argn("elden-wifi-deep-ps", &deep_ps_mode, sizeof(deep_ps_mode));
        (void)PE_parse_boot_argn("elden-wifi-dtim", &deep_ps_dtim, sizeof(deep_ps_dtim));
    }
    if (deep_ps_mode > 3u) deep_ps_mode = kEldenWifiDeepPsDefault;
    if (deep_ps_dtim < 3u || deep_ps_dtim > 5u) deep_ps_dtim = kEldenWifiDeepDtimDefault;
    g_deep_ps_mode = deep_ps_mode;
    g_deep_ps_dtim = deep_ps_dtim;
    g_deep_ps_allow_m2 = false;
    g_l1ss_root_cap = 0u;
    g_l1ss_ep_cap = 0u;
    eldenwifi::mhiDeepPsReset(g_mhi_wake, now_ms());
    eldenwifi::l1ssNewPass(g_l1ss);
    elden_wifi_station_set_deep_dtim((g_deep_ps_mode >= 1u) ? g_deep_ps_dtim : 0u);
    uint32_t phy_wish = 2u;
    if (&PE_parse_boot_argn != nullptr) {
        (void)PE_parse_boot_argn("elden-wifi-phy", &phy_wish, sizeof(phy_wish));
    }
    if (phy_wish > 2u) phy_wish = 2u;
    elden_wifi_station_set_phy(phy_wish);
    g_wifi_perf_flags = kWifiPerfDefault;
    if (&PE_parse_boot_argn != nullptr) {
        (void)PE_parse_boot_argn("elden-wifi-perf", &g_wifi_perf_flags, sizeof(g_wifi_perf_flags));
    }
    g_chip_window_cached = 0xffffffffu;
    g_chip_window_hits = 0;
    g_chip_window_misses = 0;
    g_aspm_sample_ms = 0;
    g_last_dp_busy_ms = 0;
    elden_wifi_station_set_perf_flags(g_wifi_perf_flags);
    l45_log(4, "ELDEN_WIFI_PHY init wish=%u perf=0x%x", phy_wish, g_wifi_perf_flags);
    l45_log(4, "ELDEN_WIFI_DEEP_PS init mode=%u default=%u dtim=%u",
            g_deep_ps_mode, kEldenWifiDeepPsDefault, g_deep_ps_dtim);
    if (g_has_saved_events) elden_wifi_station_events(&g_saved_events);
    nw_wifi_stats.stage = 3;
    g_started = true;
    return 0;
}

int nw_wifi_step(void)
{
    if (!g_started || !g_portable_ready) return 0;
    if (g_has_saved_events && nw_wifi_stats.stage < 4) elden_wifi_station_events(&g_saved_events);
    const int scr_off = (&elden_screen_off_state != nullptr)
        ? (int)(__atomic_load_n(&elden_screen_off_state, __ATOMIC_ACQUIRE) & 1u) : 0;
    elden_wifi_station_set_screen_off(scr_off);
    if ((g_mhi_wake.released || g_mhi_wake.inM2) && (!scr_off || !elden_wifi_station_is_idle())) {
        g_deep_ps_allow_m2 = false;
        (void)mhi_ensure_awake();
    }
    bool stop = false;
    const unsigned mhi_ev = pump_mhi(stop);
    const uint64_t t = now_ms();
    const int busy = elden_wifi_portable_tick(&g_consumer_tag, t, &g_port_status);
    const bool dp_active = (busy > 0);
    if (dp_active) g_last_dp_busy_ms = t;
    if (nw_wifi_stats.stage < 4) {
        struct nw_wifi_status station = {};
        elden_wifi_station_status(&station);
        if (g_port_status.step == 629 && station.channels) nw_wifi_stats.stage = 4;
    }
    if (nw_wifi_stats.stage == 4 && !g_profile_loaded && g_plat && g_plat->fw_get) {
        const uint8_t *pdata = nullptr;
        size_t pbytes = 0;
        if (g_plat->fw_get("elden-station-profile.bin", &pdata, &pbytes) == 0 &&
            pdata && (pbytes == sizeof(struct EldenStationProfile) ||
                      pbytes == offsetof(struct EldenStationProfile, key_is_pmk))) {
            struct EldenStationProfile prof = {};
            __builtin_memcpy(&prof, pdata, pbytes);
            if (elden_wifi_station_profile(&prof) == 0) {
                g_profile_loaded = true;
            }
            volatile uint8_t *vp = reinterpret_cast<volatile uint8_t *>(&prof);
            for (size_t i = 0; i < sizeof(prof); ++i) vp[i] = 0;
        }
    }
    elden_wifi_aspm_turn(scr_off, t, dp_active);
    elden_wifi_deep_ps_turn(scr_off, (dp_active || mhi_ev) ? 1 : 0, t);
    nw_wifi_stats.bss_seen = g_port_status.bss;
    nw_wifi_stats.last_err = g_port_status.error;
    if (t - g_last_report_ms >= 1000u) {
        g_last_report_ms = t;
        struct EldenStationStatus st = {};
        elden_wifi_station_counters(&st);
        l45_log(4, "ELDEN_PORTABLE state=%d error=%d ready=%u commands=%u events=%u credits=%u wait=%u m1=%u",
                g_port_status.step, g_port_status.error, g_port_status.ready,
                g_port_status.commands, g_port_status.events,
                g_port_status.credit_reports, g_port_status.credit_waits, g_m1_answers);
        l45_log(4, "ELDEN_PORTABLE scan=%u started=%u completed=%u bss=%u mgmt=%u htt=%u CE=%u/%u/%u dropped=%u",
                g_port_status.scans, g_port_status.started, g_port_status.completed,
                g_port_status.bss, g_port_status.management_frames, g_port_status.htt_announced,
                g_port_status.ce_sent, g_port_status.ce_received, g_port_status.ce_completions,
                g_port_status.ce_dropped);
        l45_log(4, "ELDEN_STATION stage=%d error=%d failed=%d start=%u auth=%u assoc=%u port=%u keys=%u RX=%u TX=%u EAPOL=%u/%u done=%u ack=%u",
                st.step, st.error, st.failed_step, st.vdev_started, st.authentication, st.association,
                st.port_open, st.keys_installed, st.rx_frames, st.tx_frames,
                st.rx_eapol, st.tx_eapol, st.tx_completions, st.tx_acked);
        uint32_t phy_kind = 0u, phy_mode = 0u, phy_bw = 20u, phy_center = 0u;
        elden_wifi_station_phy_info(&phy_kind, &phy_mode, &phy_bw, &phy_center);
        l45_log(4, "ELDEN_WIFI_PHY_STAT kind=%u mode=%u bw=%uMHz center=%u",
                phy_kind, phy_mode, phy_bw, phy_center);
        struct EldenWifiPerfStats ps = {};
        elden_wifi_station_perf_counters(&ps);
        const uint32_t d_rx_pkts = st.rx_frames - g_prev_rx_frames;
        const uint32_t d_tx_pkts = st.tx_frames - g_prev_tx_frames;
        const uint32_t d_rx_mbps = ((ps.rx_bytes - g_prev_rx_bytes) * 8u) / 1000000u;
        const uint32_t d_tx_mbps = ((ps.tx_bytes - g_prev_tx_bytes) * 8u) / 1000000u;
        g_prev_rx_frames = st.rx_frames; g_prev_tx_frames = st.tx_frames;
        g_prev_rx_bytes = ps.rx_bytes; g_prev_tx_bytes = ps.tx_bytes;
        l45_log(4, "ELDEN_WIFI_PERF_STAT flags=0x%x rx=%upps/%uMbps tx=%upps/%uMbps ba_win=%u addba=%u/%u delba=%u drop_nb=%u/%u/%u win_hit=%llu/%llu rec=%u/%u ld=%u exc=%u/%u rel=%u rf=%u/%u",
                ps.perf_flags, d_rx_pkts, d_rx_mbps, d_tx_pkts, d_tx_mbps, ps.max_ba_win,
                ps.addba_rx, ps.addba_resp_tx, ps.delba_rx, ps.tx_no_buf, ps.tx_ring_full, ps.tx_queue_full,
                (unsigned long long)g_chip_window_hits, (unsigned long long)g_chip_window_misses,
                ps.rx_recycled, ps.rx_recycle_full, ps.rx_link_desc, ps.exc_entries, ps.exc_links,
                ps.rel_entries, ps.refill_taken, ps.refill_posted);
        if (g_aspm_mode != 0u || g_aspm.applied || g_aspm.failures) {
            l45_log(4, "ELDEN_WIFI_ASPM_STAT mode=%u applied=%u blocked=%u ltssm=0x%02x samples=%llu l1=%llu l0=%llu other=%llu",
                    g_aspm_mode, g_aspm.applied, g_aspm.blocked, g_aspm.lastLtssm,
                    (unsigned long long)g_aspm.samples, (unsigned long long)g_aspm.l1,
                    (unsigned long long)g_aspm.l0, (unsigned long long)g_aspm.other);
        }
        if (g_deep_ps_mode != 0u || g_mhi_wake.released || g_mhi_wake.inM2 || g_l1ss.applied) {
            l45_log(4, "ELDEN_WIFI_DEEP_PS_STAT mode=%u dtim=%u mhi_rel=%u m2=%u mhi_blk=%u wakes=%u wake_ms=%u/%u l1ss=%u l1ss_blk=%u l1ss_en=%x",
                    g_deep_ps_mode, g_deep_ps_dtim, g_mhi_wake.released, g_mhi_wake.m2Entries,
                    g_mhi_wake.blocked, g_mhi_wake.wakes, g_mhi_wake.lastWakeMs, g_mhi_wake.maxWakeMs,
                    g_l1ss.applied, g_l1ss.blocked, g_l1ss.enabledBits);
        }
    }
    return (dp_active || mhi_ev) ? 1 : 0;
}

}  // extern "C"
