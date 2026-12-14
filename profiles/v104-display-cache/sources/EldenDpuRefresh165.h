#pragma once
// SPDX-License-Identifier: BSD-2-Clause-Patent
// Wave 52-S11 Track B (PLAN A-09):
// SM8750 DPU 12.0 + Bonded Dual-DSI 6G Video Mode Gated 144/165 Hz Refresh
// Switcher & Read-Only Timing Probe for Lenovo Y700 Elden (TB322FC).
//
// Hardware source of truth (`edl_work\elden.fdt`, node
// `qcom,mdss_dsi_elden_nt36523_csot_3k_dsc_vid`, `qcom,dfps-timings/dtiming@0..5`):
//   - Single fixed C-PHY bitclk (758.65 MHz) & INTF compressed pixel clock (172.992 MHz)
//     across all 6 modes (3:1 DSC 1.2, 10bpc->8bpp, hact_dsc=254, hpw=16, hbp=16, vpw=4):
//     * 120 Hz (UEFI): hfp=138 (htotal=424), vbp=330, vfp=26  (vtotal=3400) -> 172.9920 MHz
//     * 144 Hz       : hfp=50  (htotal=336), vbp=50,  vfp=481 (vtotal=3575) -> 172.9728 MHz (144.016 Hz)
//     * 165 Hz       : hfp=50  (htotal=336), vbp=50,  vfp=26  (vtotal=3120) -> 172.9728 MHz (165.018 Hz)
//   - Zero C-PHY PLL relock, zero DISPCC RCG change, zero DCS commands in dtiming@0..5.
//
// Hard safety invariants:
//   - Strictly default-120 / dormant: `elden-dpu-hz` absent or 120 => 0 MMIO, +0 B boot-args.
//   - `elden-dpu-hz=1`: strictly read-only probe (0 MMIO writes, kIOMapReadOnly).
//   - `elden-dpu-hz=144` or `165`: requires MM0 RPMh bandwidth vote (`elden-mm0-vote=1`,
//     AB=4,704,860 kB/s) ACK BEFORE any timing write; atomic VBlank shadow latch with
//     readback + edge-to-edge rate + INTF1/INTF2 lockstep + TOP0 underrun verification
//     and instant rollback to 120 Hz on any anomaly.
//   - Preserves `elden-dpu-panel-off=0u` and `EldenDpuDarkVfp` 30 Hz screen-off path
//     (steps 144/165 -> 120 Hz before DarkVfp downshifts 120 -> 30 Hz).
//   - Pure scalar ARM64 (-mgeneral-regs-only): 0 FP/SIMD, 0 new __mod_init_func,
//     all stack frames <= 256 B.

#include <stdint.h>
#include <stddef.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <pexpert/pexpert.h>
#include <kern/clock.h>
#include "EldenDpuMm0Vote.h"

extern "C" boolean_t ml_set_interrupts_enabled(boolean_t enable);

namespace elden_dpu_refresh165 {

static constexpr uint32_t kDefaultHz          = 120u;
static constexpr uint32_t kModeProbeOnly      = 1u;

// Verified SM8750 / TB322FC DSC-compressed per-link geometry (elden.fdt timing@0)
static constexpr uint32_t kHpw                = 16u;
static constexpr uint32_t kHbp                = 16u;
static constexpr uint32_t kHactDsc            = 254u;
static constexpr uint32_t kHsyncBp            = kHpw + kHbp;            // 32
static constexpr uint32_t kHactEnd            = kHsyncBp + kHactDsc;    // 286
static constexpr uint32_t kVpw                = 4u;
static constexpr uint32_t kVact               = 3040u;

static constexpr uint32_t kHtotal120          = 424u; // 16 + 16 + 254 + 138
static constexpr uint32_t kVtotal120          = 3400u; // 4 + 330 + 3040 + 26
static constexpr uint32_t kVbp120             = 330u;
static constexpr uint32_t kVfp120             = 26u;

static constexpr uint32_t kHtotalHi           = 336u; // 16 + 16 + 254 + 50
static constexpr uint32_t kVbpHi              = 50u;
static constexpr uint32_t kVtotal144          = 3575u; // 4 + 50 + 3040 + 481
static constexpr uint32_t kVtotal165          = 3120u; // 4 + 50 + 3040 + 26

static constexpr uint32_t kWindowLo           = 400u;
static constexpr uint32_t kWindowHi           = 2600u;
static constexpr uint32_t kWindowIrqLo        = 380u;
static constexpr uint32_t kWindowIrqHi        = 2650u;

static constexpr uint64_t kGccDispAhbPage     = 0x00127000ull;
static constexpr uint32_t kGccDispAhbOff      = 0x00000004u;

static constexpr uint64_t kDispCcPhys         = 0x0AF00000ull;
static constexpr uint32_t kCcMdssGdsc         = 0x00009000u;
static constexpr uint32_t kCcAhb              = 0x000080B0u;
static constexpr uint32_t kCcMdp              = 0x00008010u;
static constexpr uint32_t kCcPclk0            = 0x00008004u;
static constexpr uint32_t kCcPclk1            = 0x00008008u;
static constexpr uint32_t kCcByte0            = 0x00008034u;
static constexpr uint32_t kCcByte1            = 0x0000803Cu;

static constexpr uint64_t kMdssPhys           = 0x0AE00000ull;
static constexpr uint32_t kMdssBytes          = 0x00001000u;
static constexpr uint32_t kMdssHwVersion      = 0x00000000u;
static constexpr uint32_t kExpectMdssVer      = 0xC0000000u;

static constexpr uint64_t kMdpPhys            = 0x0AE01000ull;
static constexpr uint32_t kMdpBytes           = 0x00093000u;
static constexpr uint64_t kDsiPhys[2]         = {0x0AE94000ull, 0x0AE96000ull};
static constexpr uint32_t kDsiBytes           = 0x00000400u;

// MDP TOP0 & CTL0 offsets
static constexpr uint32_t kTopIntrStatus      = 0x00000014u;
static constexpr uint32_t kTopIntrClear       = 0x00000018u;
static constexpr uint32_t kUnderrunBits       = (1u << 26) | (1u << 28); // INTF1 | INTF2

static constexpr uint32_t kCtl0Base           = 0x00015000u;
static constexpr uint32_t kCtlTop             = kCtl0Base + 0x014u;
static constexpr uint32_t kCtlFlush           = kCtl0Base + 0x018u;
static constexpr uint32_t kCtlIntfActive      = kCtl0Base + 0x0F4u;
static constexpr uint32_t kCtlIntfFlush       = kCtl0Base + 0x110u;
static constexpr uint32_t kCtlIntfMaster      = kCtl0Base + 0x134u;
static constexpr uint32_t kCtlTopCmdModeBit   = 1u << 17;
static constexpr uint32_t kFlushIntfBit       = 1u << 31;
static constexpr uint32_t kIntfActiveDsiPair  = (1u << 1) | (1u << 2); // 0x6
static constexpr uint32_t kIntfMasterDsi0     = 1u << 1;               // 0x2

// MDP INTF1 / INTF2 offsets (verified against PianoDpu DpuHw.h & EldenDpuSurvey.h)
static constexpr uint32_t kIntf1Base          = 0x00035000u;
static constexpr uint32_t kIntf2Base          = 0x00036000u;
static constexpr uint32_t kIntfEn             = 0x000u;
static constexpr uint32_t kIntfConfig         = 0x004u;
static constexpr uint32_t kIntfHsyncCtl       = 0x008u;
static constexpr uint32_t kIntfVsyncPeriod    = 0x00Cu;
static constexpr uint32_t kIntfVsyncWidth     = 0x014u;
static constexpr uint32_t kIntfDispVStart     = 0x01Cu;
static constexpr uint32_t kIntfDispVEnd       = 0x024u;
static constexpr uint32_t kIntfDispHctl       = 0x03Cu;
static constexpr uint32_t kIntfHsyncSkew      = 0x04Cu;
static constexpr uint32_t kIntfCountEn        = 0x0A8u;
static constexpr uint32_t kIntfFrameCount     = 0x0ACu;
static constexpr uint32_t kIntfLineCount      = 0x0B0u;
static constexpr uint32_t kIntfProgFetch      = 0x170u;
static constexpr uint32_t kIntfAvrControl     = 0x270u;
static constexpr uint32_t kIntfProgFetchBit   = 1u << 31;

// DSI 6G video timing registers (dsi.xml + 0x4 DSI_6G_REG_SHIFT)
static constexpr uint32_t kDsiCtrl            = 0x004u;
static constexpr uint32_t kDsiActiveH         = 0x024u;
static constexpr uint32_t kDsiActiveV         = 0x028u;
static constexpr uint32_t kDsiTotal           = 0x02Cu;
static constexpr uint32_t kDsiTimingDbFlush   = 0x1E8u; // SunUEFI proven SM8750 DB flush
static constexpr uint32_t kDsiTimingDbMode    = 0x1ECu; // SunUEFI proven SM8750 DB enable
static constexpr uint32_t kDsiCtrlVideoOn     = 0x3u;

struct TimingPlan {
    uint32_t hz;
    uint32_t htotal;
    uint32_t vtotal;
    uint32_t hsyncCtl;
    uint32_t vsyncPeriod;
    uint32_t vsyncWidth;
    uint32_t dispVStart;
    uint32_t dispVEnd;
    uint32_t progFetch;
    uint32_t dsiActiveV;
    uint32_t dsiTotal;
};

struct Refresh165State {
    uint32_t configParsed;
    uint32_t requestedHz;
    uint32_t activeHz;
    uint32_t bootBlocked;
    uint32_t progFetchEn;
    uint32_t fetchLines;
    uint32_t fetchOffset;
    uint32_t switchCount;
    uint32_t revertCount;
    uint32_t refusedStores;
    TimingPlan base120;
    TimingPlan target;
    IOMemoryDescriptor *mdssDesc;
    IOMemoryMap        *mdssMap;
    volatile uint32_t  *mdss;
    IOMemoryDescriptor *mdpDesc;
    IOMemoryMap        *mdpMap;
    volatile uint32_t  *mdp;
    IOMemoryDescriptor *dsiDesc[2];
    IOMemoryMap        *dsiMap[2];
    volatile uint32_t  *dsi[2];
};

static Refresh165State gR165 = {};

static inline uint64_t nowUs() {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000ULL;
}

static inline uint32_t rd32(const volatile uint32_t *base, uint32_t off) {
    const uint32_t v = base[off >> 2];
    __asm__ volatile("dsb ld" ::: "memory");
    return v;
}

static inline void memBarrier() {
    __asm__ volatile("dsb sy" ::: "memory");
}

static inline bool isHighRefreshTarget(uint32_t hz) {
    return hz == 144u || hz == 165u;
}

static inline bool makeTimingPlan(uint32_t hz, uint32_t progFetchEn,
                                  uint32_t fetchLines, uint32_t fetchOffset,
                                  TimingPlan &out) {
    uint32_t htotal = 0u, vbp = 0u, vtotal = 0u;
    if (hz == 120u) {
        htotal = kHtotal120; vbp = kVbp120; vtotal = kVtotal120;
    } else if (hz == 144u) {
        htotal = kHtotalHi;  vbp = kVbpHi;  vtotal = kVtotal144;
    } else if (hz == 165u) {
        htotal = kHtotalHi;  vbp = kVbpHi;  vtotal = kVtotal165;
    } else {
        return false;
    }
    const uint32_t vsyncBp = kVpw + vbp;
    const uint32_t vactEnd = vsyncBp + kVact;
    if (progFetchEn && (fetchLines == 0u || fetchLines > (vtotal - vactEnd) || fetchOffset >= htotal)) {
        return false;
    }
    out.hz          = hz;
    out.htotal      = htotal;
    out.vtotal      = vtotal;
    out.hsyncCtl    = (htotal << 16) | kHpw;
    out.vsyncPeriod = vtotal * htotal;
    out.vsyncWidth  = kVpw * htotal;
    out.dispVStart  = vsyncBp * htotal;
    out.dispVEnd    = vactEnd * htotal - 1u;
    out.progFetch   = progFetchEn ? ((vtotal - fetchLines) * htotal + 1u + fetchOffset) : 0u;
    out.dsiActiveV  = (vactEnd << 16) | vsyncBp;
    out.dsiTotal    = ((vtotal - 1u) << 16) | (htotal - 1u);
    return true;
}

// Strict Store Guard whitelists: physically blocks DCS/GPIO/PMIC/PLL/DISPCC writes
static inline bool mdpOffsetAllowed(uint32_t off) {
    if (off == kTopIntrClear || off == kCtlIntfFlush || off == kCtlFlush) return true;
    for (unsigned k = 0u; k < 2u; ++k) {
        const uint32_t b = (k == 0u) ? kIntf1Base : kIntf2Base;
        if (off == b + kIntfHsyncCtl ||
            off == b + kIntfVsyncPeriod ||
            off == b + kIntfVsyncWidth ||
            off == b + kIntfDispVStart ||
            off == b + kIntfDispVEnd ||
            off == b + kIntfProgFetch ||
            off == b + kIntfCountEn) {
            return true;
        }
    }
    return false;
}

static inline bool dsiOffsetAllowed(uint32_t off) {
    return off == kDsiActiveV ||
           off == kDsiTotal ||
           off == kDsiTimingDbFlush ||
           off == kDsiTimingDbMode;
}

static inline bool wrMdpGuarded(Refresh165State &st, uint32_t off, uint32_t val) {
    if (!st.mdp || !mdpOffsetAllowed(off)) {
        st.refusedStores++;
        return false;
    }
    st.mdp[off >> 2] = val;
    memBarrier();
    return true;
}

static inline bool wrDsiGuarded(Refresh165State &st, unsigned idx, uint32_t off, uint32_t val) {
    if (idx >= 2u || !st.dsi[idx] || !dsiOffsetAllowed(off)) {
        st.refusedStores++;
        return false;
    }
    st.dsi[idx][off >> 2] = val;
    memBarrier();
    return true;
}

static inline bool readPhysRo(uint64_t pagePhys, uint32_t off, uint32_t &outVal) {
    IOMemoryDescriptor *d = IOMemoryDescriptor::withPhysicalAddress(
        static_cast<IOPhysicalAddress>(pagePhys), 4096u, kIODirectionIn);
    if (!d) return false;
    IOMemoryMap *m = d->map(kIOMapAnywhere | kIOMapReadOnly | kIOMapInhibitCache);
    if (!m || !m->getVirtualAddress()) {
        OSSafeReleaseNULL(m);
        OSSafeReleaseNULL(d);
        return false;
    }
    const volatile uint32_t *p = reinterpret_cast<const volatile uint32_t *>(m->getVirtualAddress());
    outVal = rd32(p, off);
    m->release();
    d->release();
    return true;
}

static inline bool branchOn(uint32_t cbcr) {
    return cbcr != 0xffffffffu && ((cbcr >> 31) == 0u);
}

static inline bool branchHwGated(uint32_t cbcr) {
    return cbcr != 0xffffffffu && ((cbcr & 0x3u) == 0x3u);
}

static __attribute__((noinline)) bool checkClocksOnline() {
    uint32_t gccAhb = 0u, gdsc = 0u, ccAhb = 0u, ccMdp = 0u;
    uint32_t pclk0 = 0u, pclk1 = 0u, byte0 = 0u, byte1 = 0u;
    if (!readPhysRo(kGccDispAhbPage, kGccDispAhbOff, gccAhb)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcMdssGdsc & ~0xFFFu), kCcMdssGdsc & 0xFFFu, gdsc)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcAhb & ~0xFFFu), kCcAhb & 0xFFFu, ccAhb)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcMdp & ~0xFFFu), kCcMdp & 0xFFFu, ccMdp)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcPclk0 & ~0xFFFu), kCcPclk0 & 0xFFFu, pclk0)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcPclk1 & ~0xFFFu), kCcPclk1 & 0xFFFu, pclk1)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcByte0 & ~0xFFFu), kCcByte0 & 0xFFFu, byte0)) return false;
    if (!readPhysRo(kDispCcPhys + (kCcByte1 & ~0xFFFu), kCcByte1 & 0xFFFu, byte1)) return false;
    const bool gccOk = branchOn(gccAhb) || branchHwGated(gccAhb);
    const bool gdscOk = (gdsc != 0xffffffffu) && (((gdsc >> 31) & 1u) != 0u);
    return gccOk && gdscOk && branchOn(ccAhb) && branchOn(ccMdp) &&
           branchOn(pclk0) && branchOn(pclk1) && branchOn(byte0) && branchOn(byte1);
}

static __attribute__((noinline)) void unmapAll(Refresh165State &st) {
    for (unsigned i = 0u; i < 2u; ++i) {
        OSSafeReleaseNULL(st.dsiMap[i]);
        OSSafeReleaseNULL(st.dsiDesc[i]);
        st.dsi[i] = nullptr;
    }
    OSSafeReleaseNULL(st.mdpMap);
    OSSafeReleaseNULL(st.mdpDesc);
    st.mdp = nullptr;
    OSSafeReleaseNULL(st.mdssMap);
    OSSafeReleaseNULL(st.mdssDesc);
    st.mdss = nullptr;
}

static __attribute__((noinline)) bool mapAll(Refresh165State &st, bool readOnly) {
    if (st.mdss && st.mdp && st.dsi[0] && st.dsi[1]) return true;
    const IODirection dir = readOnly ? kIODirectionIn : kIODirectionInOut;
    const IOOptionBits opt = readOnly ? (kIOMapAnywhere | kIOMapReadOnly | kIOMapInhibitCache)
                                      : kIOMapInhibitCache;
    st.mdssDesc = IOMemoryDescriptor::withPhysicalAddress(kMdssPhys, kMdssBytes, kIODirectionIn);
    st.mdpDesc  = IOMemoryDescriptor::withPhysicalAddress(kMdpPhys, kMdpBytes, dir);
    st.dsiDesc[0] = IOMemoryDescriptor::withPhysicalAddress(kDsiPhys[0], kDsiBytes, dir);
    st.dsiDesc[1] = IOMemoryDescriptor::withPhysicalAddress(kDsiPhys[1], kDsiBytes, dir);
    if (!st.mdssDesc || !st.mdpDesc || !st.dsiDesc[0] || !st.dsiDesc[1]) {
        unmapAll(st); return false;
    }
    st.mdssMap = st.mdssDesc->map(kIOMapAnywhere | kIOMapReadOnly | kIOMapInhibitCache);
    st.mdpMap  = st.mdpDesc->map(opt);
    st.dsiMap[0] = st.dsiDesc[0]->map(opt);
    st.dsiMap[1] = st.dsiDesc[1]->map(opt);
    if (!st.mdssMap || !st.mdpMap || !st.dsiMap[0] || !st.dsiMap[1]) {
        unmapAll(st); return false;
    }
    st.mdss   = reinterpret_cast<volatile uint32_t *>(st.mdssMap->getVirtualAddress());
    st.mdp    = reinterpret_cast<volatile uint32_t *>(st.mdpMap->getVirtualAddress());
    st.dsi[0] = reinterpret_cast<volatile uint32_t *>(st.dsiMap[0]->getVirtualAddress());
    st.dsi[1] = reinterpret_cast<volatile uint32_t *>(st.dsiMap[1]->getVirtualAddress());
    return true;
}

static __attribute__((noinline)) const char *preflightCheck(Refresh165State &st, bool readOnly) {
    if (!checkClocksOnline()) return "clock_gate";
    if (!mapAll(st, readOnly)) return "mmio_map";

    if (rd32(st.mdss, kMdssHwVersion) != kExpectMdssVer) return "mdss_ver";
    if ((rd32(st.mdp, kCtlTop) & kCtlTopCmdModeBit) != 0u) return "not_video_mode";
    if (rd32(st.mdp, kCtlIntfActive) != kIntfActiveDsiPair ||
        rd32(st.mdp, kCtlIntfMaster) != kIntfMasterDsi0) return "intf_topo";
    if (rd32(st.mdp, kCtlFlush) != 0u) return "ctl_flush_busy";

    const uint32_t en1  = rd32(st.mdp, kIntf1Base + kIntfEn);
    const uint32_t en2  = rd32(st.mdp, kIntf2Base + kIntfEn);
    if (((en1 & 1u) == 0u) || ((en2 & 1u) == 0u)) return "intf_disabled";

    const uint32_t avr1 = rd32(st.mdp, kIntf1Base + kIntfAvrControl);
    const uint32_t avr2 = rd32(st.mdp, kIntf2Base + kIntfAvrControl);
    if (((avr1 | avr2) & 1u) != 0u) return "avr_active";

    const uint32_t skew1 = rd32(st.mdp, kIntf1Base + kIntfHsyncSkew);
    const uint32_t skew2 = rd32(st.mdp, kIntf2Base + kIntfHsyncSkew);
    if (skew1 != 0u || skew2 != 0u) return "hsync_skew_nonzero";

    const uint32_t cfg1  = rd32(st.mdp, kIntf1Base + kIntfConfig);
    const uint32_t cfg2  = rd32(st.mdp, kIntf2Base + kIntfConfig);
    if ((cfg1 & kIntfProgFetchBit) != (cfg2 & kIntfProgFetchBit)) return "prog_fetch_asym";

    const uint32_t hctl1 = rd32(st.mdp, kIntf1Base + kIntfHsyncCtl);
    const uint32_t hctl2 = rd32(st.mdp, kIntf2Base + kIntfHsyncCtl);
    const uint32_t per1  = rd32(st.mdp, kIntf1Base + kIntfVsyncPeriod);
    const uint32_t per2  = rd32(st.mdp, kIntf2Base + kIntfVsyncPeriod);
    const uint32_t vwid1 = rd32(st.mdp, kIntf1Base + kIntfVsyncWidth);
    const uint32_t vwid2 = rd32(st.mdp, kIntf2Base + kIntfVsyncWidth);
    const uint32_t vst1  = rd32(st.mdp, kIntf1Base + kIntfDispVStart);
    const uint32_t vst2  = rd32(st.mdp, kIntf2Base + kIntfDispVStart);
    const uint32_t vend1 = rd32(st.mdp, kIntf1Base + kIntfDispVEnd);
    const uint32_t vend2 = rd32(st.mdp, kIntf2Base + kIntfDispVEnd);
    const uint32_t pf1   = rd32(st.mdp, kIntf1Base + kIntfProgFetch);
    const uint32_t pf2   = rd32(st.mdp, kIntf2Base + kIntfProgFetch);

    if (hctl1 != hctl2 || (hctl1 >> 16) != kHtotal120 || (hctl1 & 0xFFFFu) != kHpw) {
        return "htotal_not_120hz";
    }
    if (per1 != per2 || per1 != (kVtotal120 * kHtotal120)) return "vtotal_not_120hz";
    if (vwid1 != vwid2 || vwid1 != (kVpw * kHtotal120)) return "vwid_mismatch";
    if (vst1 != vst2 || vst1 != ((kVpw + kVbp120) * kHtotal120)) return "vstart_mismatch";
    if (vend1 != vend2 || vend1 != ((kVpw + kVbp120 + kVact) * kHtotal120 - 1u)) return "vend_mismatch";

    if ((cfg1 & kIntfProgFetchBit) != 0u) {
        if (pf1 != pf2 || pf1 == 0u) return "prog_fetch_invalid";
        const uint32_t pfLine = (pf1 - 1u) / kHtotal120;
        const uint32_t pfOff  = (pf1 - 1u) % kHtotal120;
        if (pfLine < (kVpw + kVbp120 + kVact) || pfLine >= kVtotal120) return "prog_fetch_oob";
        st.progFetchEn = 1u;
        st.fetchLines  = kVtotal120 - pfLine;
        st.fetchOffset = pfOff;
    } else {
        st.progFetchEn = 0u;
        st.fetchLines  = 0u;
        st.fetchOffset = 0u;
    }

    const uint32_t dCtrl0 = rd32(st.dsi[0], kDsiCtrl);
    const uint32_t dCtrl1 = rd32(st.dsi[1], kDsiCtrl);
    if (((dCtrl0 & kDsiCtrlVideoOn) != kDsiCtrlVideoOn) ||
        ((dCtrl1 & kDsiCtrlVideoOn) != kDsiCtrlVideoOn)) return "dsi_not_video";

    const uint32_t dActV0 = rd32(st.dsi[0], kDsiActiveV);
    const uint32_t dActV1 = rd32(st.dsi[1], kDsiActiveV);
    const uint32_t dTot0  = rd32(st.dsi[0], kDsiTotal);
    const uint32_t dTot1  = rd32(st.dsi[1], kDsiTotal);

    if (!makeTimingPlan(120u, st.progFetchEn, st.fetchLines, st.fetchOffset, st.base120)) {
        return "plan_120_invalid";
    }
    if (dActV0 != st.base120.dsiActiveV || dActV1 != st.base120.dsiActiveV) return "dsi_actv_mismatch";
    if (dTot0  != st.base120.dsiTotal   || dTot1  != st.base120.dsiTotal)   return "dsi_tot_mismatch";

    if (!readOnly) {
        if ((rd32(st.mdp, kIntf1Base + kIntfCountEn) & 0x3u) != 0x3u) {
            if (!wrMdpGuarded(st, kIntf1Base + kIntfCountEn, 0x3u)) return "cnt_en1_fail";
        }
        if ((rd32(st.mdp, kIntf2Base + kIntfCountEn) & 0x3u) != 0x3u) {
            if (!wrMdpGuarded(st, kIntf2Base + kIntfCountEn, 0x3u)) return "cnt_en2_fail";
        }
        const uint32_t f1a = rd32(st.mdp, kIntf1Base + kIntfFrameCount);
        const uint32_t f2a = rd32(st.mdp, kIntf2Base + kIntfFrameCount);
        IOSleep(20u);
        const uint32_t f1b = rd32(st.mdp, kIntf1Base + kIntfFrameCount);
        const uint32_t f2b = rd32(st.mdp, kIntf2Base + kIntfFrameCount);
        if (f1b == f1a || f2b == f2a) return "counters_stalled";
    }
    return nullptr;
}

static __attribute__((noinline)) bool waitLineWindow(Refresh165State &st, uint32_t curVtotal,
                                                     uint32_t budgetUs) {
    const uint64_t t0 = nowUs();
    for (;;) {
        const uint32_t l1 = rd32(st.mdp, kIntf1Base + kIntfLineCount);
        const uint32_t l2 = rd32(st.mdp, kIntf2Base + kIntfLineCount);
        if (l1 >= kWindowLo && l1 <= kWindowHi && l2 >= kWindowLo && l2 <= kWindowHi) {
            return true;
        }
        if ((nowUs() - t0) >= budgetUs) return false;
        const uint32_t linesAway = (l1 < kWindowLo) ? (kWindowLo - l1)
                                                    : ((l1 < curVtotal) ? (curVtotal - l1 + kWindowLo) : 100u);
        const uint32_t estUs = (linesAway * 2u); // ~1.94..2.45 us/line
        if (estUs > 1500u) IOSleep(1u);
        else IODelay(30u);
    }
}

struct SwitchOutcome {
    bool ok;
    const char *why;
    uint32_t latchUs;
    uint32_t measuredMilliHz;
    uint32_t underrun;
};

static __attribute__((noinline)) SwitchOutcome executeSwitch(Refresh165State &st,
                                                             const TimingPlan &from,
                                                             const TimingPlan &to,
                                                             bool verifyRate) {
    SwitchOutcome out = {false, "unknown", 0u, 0u, 0u};
    if (!st.mdp || !st.dsi[0] || !st.dsi[1]) { out.why = "unmapped"; return out; }

    bool staged = false;
    for (unsigned attempt = 0u; attempt < 3u && !staged; ++attempt) {
        if (!waitLineWindow(st, from.vtotal, 40000u)) { out.why = "window_timeout"; return out; }
        const boolean_t prevIrq = ml_set_interrupts_enabled(FALSE);
        const uint32_t l1 = rd32(st.mdp, kIntf1Base + kIntfLineCount);
        const uint32_t l2 = rd32(st.mdp, kIntf2Base + kIntfLineCount);
        if (l1 >= kWindowIrqLo && l1 <= kWindowIrqHi && l2 >= kWindowIrqLo && l2 <= kWindowIrqHi) {
            (void)wrMdpGuarded(st, kTopIntrClear, kUnderrunBits);
            bool ok = true;
            for (unsigned d = 0u; d < 2u && ok; ++d) {
                ok &= wrDsiGuarded(st, d, kDsiTimingDbMode, 1u);
                ok &= (rd32(st.dsi[d], kDsiTimingDbMode) == 1u);
                if (!ok) break;
                ok &= wrDsiGuarded(st, d, kDsiActiveV, to.dsiActiveV);
                ok &= wrDsiGuarded(st, d, kDsiTotal, to.dsiTotal);
                ok &= wrDsiGuarded(st, d, kDsiTimingDbFlush, 1u);
            }
            for (unsigned k = 0u; k < 2u && ok; ++k) {
                const uint32_t b = (k == 0u) ? kIntf1Base : kIntf2Base;
                ok &= wrMdpGuarded(st, b + kIntfHsyncCtl, to.hsyncCtl);
                ok &= wrMdpGuarded(st, b + kIntfVsyncWidth, to.vsyncWidth);
                ok &= wrMdpGuarded(st, b + kIntfDispVStart, to.dispVStart);
                ok &= wrMdpGuarded(st, b + kIntfDispVEnd, to.dispVEnd);
                if (st.progFetchEn) ok &= wrMdpGuarded(st, b + kIntfProgFetch, to.progFetch);
                ok &= wrMdpGuarded(st, b + kIntfVsyncPeriod, to.vsyncPeriod);
            }
            if (ok) {
                ok &= wrMdpGuarded(st, kCtlIntfFlush, kIntfActiveDsiPair);
                ok &= wrMdpGuarded(st, kCtlFlush, kFlushIntfBit);
            }
            staged = ok;
        }
        ml_set_interrupts_enabled(prevIrq);
        if (!staged) IODelay(40u);
    }
    if (!staged) { out.why = "stage_failed"; return out; }

    // Wait for CTL0_FLUSH bit 31 to clear (latched at next VBlank)
    const uint64_t tFlush = nowUs();
    bool latched = false;
    for (;;) {
        if ((rd32(st.mdp, kCtlFlush) & kFlushIntfBit) == 0u) {
            latched = true;
            out.latchUs = static_cast<uint32_t>(nowUs() - tFlush);
            break;
        }
        if ((nowUs() - tFlush) >= 60000u) break;
        IODelay(50u);
    }
    // Always release DSI timing DB mode
    (void)wrDsiGuarded(st, 0u, kDsiTimingDbMode, 0u);
    (void)wrDsiGuarded(st, 1u, kDsiTimingDbMode, 0u);
    if (!latched) { out.why = "latch_timeout"; return out; }

    // Full register readback verification
    for (unsigned k = 0u; k < 2u; ++k) {
        const uint32_t b = (k == 0u) ? kIntf1Base : kIntf2Base;
        if (rd32(st.mdp, b + kIntfHsyncCtl) != to.hsyncCtl ||
            rd32(st.mdp, b + kIntfVsyncPeriod) != to.vsyncPeriod ||
            rd32(st.mdp, b + kIntfDispVStart) != to.dispVStart ||
            rd32(st.mdp, b + kIntfDispVEnd) != to.dispVEnd ||
            rd32(st.dsi[k], kDsiActiveV) != to.dsiActiveV ||
            rd32(st.dsi[k], kDsiTotal) != to.dsiTotal) {
            out.why = "readback_mismatch";
            return out;
        }
    }

    if (verifyRate) {
        const uint32_t f1a = rd32(st.mdp, kIntf1Base + kIntfFrameCount);
        const uint32_t f2a = rd32(st.mdp, kIntf2Base + kIntfFrameCount);
        const uint64_t t0 = nowUs();
        IOSleep(120u);
        const uint32_t f1b = rd32(st.mdp, kIntf1Base + kIntfFrameCount);
        const uint32_t f2b = rd32(st.mdp, kIntf2Base + kIntfFrameCount);
        const uint64_t dtUs = nowUs() - t0;
        const uint32_t d1 = f1b - f1a;
        const uint32_t d2 = f2b - f2a;
        out.underrun = rd32(st.mdp, kTopIntrStatus) & kUnderrunBits;
        if (d1 == 0u || dtUs == 0u) { out.why = "frames_stalled"; return out; }
        const uint32_t diff = (d1 >= d2) ? (d1 - d2) : (d2 - d1);
        if (diff > 1u) { out.why = "lockstep_drift"; return out; }
        out.measuredMilliHz = static_cast<uint32_t>((static_cast<uint64_t>(d1) * 1000000000ull) / dtUs);
        const uint32_t expectMhz = to.hz * 1000u;
        const uint32_t tolMhz = expectMhz / 20u; // +/- 5% over 120ms sleep window
        const uint32_t errMhz = (out.measuredMilliHz >= expectMhz)
            ? (out.measuredMilliHz - expectMhz) : (expectMhz - out.measuredMilliHz);
        if (errMhz > tolMhz) { out.why = "rate_out_of_tol"; return out; }
        if (out.underrun != 0u) { out.why = "intf_underrun"; return out; }
    } else {
        out.underrun = rd32(st.mdp, kTopIntrStatus) & kUnderrunBits;
        if (out.underrun != 0u) { out.why = "intf_underrun"; return out; }
    }

    out.ok = true;
    out.why = "ok";
    return out;
}

static inline uint32_t requestedBootHz() {
    unsigned hz = kDefaultHz;
    (void)PE_parse_boot_argn("elden-dpu-hz", &hz, sizeof(hz));
    return hz;
}

// Called by NativeLegacyDisplay to select effective VSync/IOMFB refresh rate
// without altering default 120 Hz behavior when elden-dpu-hz is absent/120.
static inline uint32_t effectiveVsyncHz(uint32_t shengVsyncHz) {
    if (gR165.activeHz == 144u || gR165.activeHz == 165u) {
        return gR165.activeHz;
    }
    const uint32_t req = requestedBootHz();
    if (!gR165.bootBlocked && isHighRefreshTarget(req) && shengVsyncHz == 0u) {
        return req;
    }
    return shengVsyncHz;
}

static inline uint32_t activeHz() {
    return gR165.activeHz ? gR165.activeHz : kDefaultHz;
}

static __attribute__((noinline)) void initIfEnabled() {
    if (gR165.configParsed) return;
    gR165.configParsed = 1u;
    gR165.activeHz = kDefaultHz;

    const uint32_t req = requestedBootHz();
    gR165.requestedHz = req;
    if (req == 0u || req == kDefaultHz) {
        return; // Strictly dormant default: 0 MMIO, +0 B boot-args
    }

    if (req == kModeProbeOnly) {
        const char *why = preflightCheck(gR165, true);
        if (why) {
            unmapAll(gR165);
            IOLog("\nELDEN_DPU_165HZ probe=1 ok=0 reason=%s wr=0\n", why);
            return;
        }
        TimingPlan p165 = {};
        (void)makeTimingPlan(165u, gR165.progFetchEn, gR165.fetchLines, gR165.fetchOffset, p165);
        IOLog("\nELDEN_DPU_165HZ probe=1 ok=1 htotal=%u vtotal=%u act_v=0x%x dsi_tot=0x%x pf=0x%x plan165_tot=0x%x plan165_actv=0x%x plan165_pf=0x%x wr=0\n",
              gR165.base120.htotal, gR165.base120.vtotal,
              gR165.base120.dsiActiveV, gR165.base120.dsiTotal, gR165.base120.progFetch,
              p165.dsiTotal, p165.dsiActiveV, p165.progFetch);
        unmapAll(gR165);
        return;
    }

    if (!isHighRefreshTarget(req)) {
        gR165.bootBlocked = 1u;
        IOLog("\nELDEN_DPU_165HZ switch=0 req=%u reason=unsupported_hz\n", req);
        return;
    }

    // Prerequisite Gate 1: MM0 RPMh bandwidth vote MUST succeed before raising pixel rate
    const uint32_t targetVtotal = (req == 165u) ? kVtotal165 : kVtotal144;
    if (!elden_dpu_mm0::voteForRefresh(targetVtotal, req)) {
        gR165.bootBlocked = 1u;
        IOLog("\nELDEN_DPU_165HZ switch=0 req=%u reason=mm0_vote_required\n", req);
        return;
    }

    // Prerequisite Gate 2: Full live-hardware 120 Hz baseline preflight
    const char *why = preflightCheck(gR165, false);
    if (why) {
        gR165.bootBlocked = 1u;
        unmapAll(gR165);
        IOLog("\nELDEN_DPU_165HZ switch=0 req=%u reason=%s\n", req, why);
        return;
    }
    if (!makeTimingPlan(req, gR165.progFetchEn, gR165.fetchLines, gR165.fetchOffset, gR165.target)) {
        gR165.bootBlocked = 1u;
        unmapAll(gR165);
        IOLog("\nELDEN_DPU_165HZ switch=0 req=%u reason=plan_invalid\n", req);
        return;
    }

    const SwitchOutcome sw = executeSwitch(gR165, gR165.base120, gR165.target, true);
    if (sw.ok) {
        gR165.activeHz = req;
        gR165.switchCount++;
        IOLog("\nELDEN_DPU_165HZ switch=1 hz=120->%u htotal=%u vtotal=%u pf=0x%x latch_us=%u mhz=%u underrun=0x%x\n",
              req, gR165.target.htotal, gR165.target.vtotal, gR165.target.progFetch,
              sw.latchUs, sw.measuredMilliHz, sw.underrun);
        return;
    }

    // Instant atomic rollback to 120 Hz on ANY failure
    const SwitchOutcome rb = executeSwitch(gR165, gR165.target, gR165.base120, false);
    gR165.bootBlocked = 1u;
    gR165.activeHz = kDefaultHz;
    gR165.revertCount++;
    IOLog("\nELDEN_DPU_165HZ switch=0 req=%u reason=%s latch_us=%u mhz=%u underrun=0x%x rollback_ok=%u\n",
          req, sw.why, sw.latchUs, sw.measuredMilliHz, sw.underrun, rb.ok ? 1u : 0u);
    unmapAll(gR165);
}

// Called BEFORE elden_dpu_dark_vfp::onDisplayOff(): step 144/165 -> 120 Hz cleanly
// so DarkVfp sees the exact expected 424x3400 120 Hz base for 30 Hz screen-off.
static __attribute__((noinline)) void onDisplayOff() {
    if (gR165.bootBlocked || !isHighRefreshTarget(gR165.activeHz)) return;
    const SwitchOutcome sw = executeSwitch(gR165, gR165.target, gR165.base120, false);
    if (sw.ok) {
        gR165.activeHz = kDefaultHz;
    } else {
        gR165.bootBlocked = 1u;
        gR165.revertCount++;
        IOLog("\nELDEN_DPU_165HZ suspend_revert_fail reason=%s\n", sw.why);
    }
}

// Called AFTER elden_dpu_dark_vfp::onDisplayOn(): restore 144/165 Hz after wake.
static __attribute__((noinline)) void onDisplayOn() {
    if (gR165.bootBlocked || !isHighRefreshTarget(gR165.requestedHz)) return;
    if (gR165.activeHz == gR165.requestedHz) return;
    if (!elden_dpu_mm0::voteForRefresh(gR165.target.vtotal, gR165.requestedHz)) return;
    const SwitchOutcome sw = executeSwitch(gR165, gR165.base120, gR165.target, false);
    if (sw.ok) {
        gR165.activeHz = gR165.requestedHz;
        gR165.switchCount++;
    } else {
        (void)executeSwitch(gR165, gR165.target, gR165.base120, false);
        gR165.bootBlocked = 1u;
        gR165.activeHz = kDefaultHz;
        gR165.revertCount++;
        IOLog("\nELDEN_DPU_165HZ resume_fail reason=%s\n", sw.why);
    }
}

static __attribute__((noinline)) void shutdown() {
    if (isHighRefreshTarget(gR165.activeHz)) {
        (void)executeSwitch(gR165, gR165.target, gR165.base120, false);
        gR165.activeHz = kDefaultHz;
    }
    unmapAll(gR165);
}

} // namespace elden_dpu_refresh165
