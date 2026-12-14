#pragma once
// SPDX-License-Identifier: BSD-2-Clause-Patent
// Wave 47 Offline Patch Pack #42 (PLAN A10):
//   1) SM8750 MM0 RPMh BCM Bandwidth Voting (cmd-db "MM0" + DRV-2 0x16520000)
//   2) NT36536 (CSOT PP8807HB1-1) 144/165Hz Safety Boundary Guard
//
// Default strictly OFF (elden-mm0-vote=0, elden-dpu-165hz=0, +0 B boot-args).
// Zero impact on EldenDpuDarkVfp 30Hz (915.552 MHz VFP family) and 5700/5700.

#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <pexpert/pexpert.h>
#include <stdint.h>
#include "../../../drivers/EldenGpu/upstream/Sm8750Rpmh.h"

namespace elden_dpu_mm0 {

static constexpr uint32_t kEldenMm0VoteDefault   = 0u;
static constexpr uint32_t kEldenDpu165HzDefault  = 0u;

static constexpr uint64_t kCmdDbPhys             = 0x81C60000ull;
static constexpr uint32_t kCmdDbBytes            = 0x00020000u;
static constexpr uint64_t kRpmhDrv2Phys          = 0x16520000ull;
static constexpr uint32_t kRpmhDrv2Bytes         = 0x00010000u;

// CSOT PP8807HB1-1 (Novatek NT36536) verified Linux timings:
//   120 Hz: 1904x3040, htotal=1122*2, vtotal=3400 (vbp=330, vfp=26),  pclk=915552.0 kHz
//   144 Hz: 1904x3040, htotal=1034*2, vtotal=3575 (vbp=50,  vfp=481), pclk=1064606.4 kHz
//   165 Hz: 1904x3040, htotal=1034*2, vtotal=3120 (vbp=50,  vfp=26),  pclk=1064606.4 kHz
static constexpr uint32_t kPanelWidth            = 1904u;
static constexpr uint32_t kVtotal120             = 3400u;
static constexpr uint32_t kBaseHz                = 120u;
static constexpr uint32_t kMm0PeakKBps           = 800000u;
static constexpr uint32_t kMm0BusChannels        = 2u;
static constexpr uint32_t kMm0BusWidthBytes      = 32u;

struct Mm0VoteState {
    uint32_t configParsed;
    uint32_t mm0Enabled;
    uint32_t req165Hz;
    uint32_t cmdDbReady;
    uint32_t mm0Addr;
    uint32_t mm0Unit;
    uint16_t mm0Width;
    uint16_t reserved;
    uint32_t lastAbVote;
    uint32_t lastIbVote;
    uint32_t voteCount;
    uint32_t failCount;
    IOMemoryDescriptor *drv2Desc;
    IOMemoryMap        *drv2Map;
    volatile uint32_t  *drv2;
};

static Mm0VoteState gMm0 = {};
static Sm8750CmdDb gCmdDb = {};

static inline uint32_t rscRead32(void *ctx, uint32_t off) {
    volatile uint32_t *base = reinterpret_cast<volatile uint32_t *>(ctx);
    return base[off >> 2];
}

static inline void rscWrite32(void *ctx, uint32_t off, uint32_t val) {
    volatile uint32_t *base = reinterpret_cast<volatile uint32_t *>(ctx);
    base[off >> 2] = val;
    __asm__ volatile("dsb sy" ::: "memory");
}

static inline void rscDelayUs(void *, uint32_t us) {
    IODelay(us);
}

static inline uint64_t bcmDiv(uint64_t val, uint32_t divisor) {
    if (val == 0ull || divisor == 0u) return 0ull;
    return (val < divisor) ? 1ull : (val / divisor);
}

static inline uint32_t scanoutAvgKBps(uint32_t vtotal, uint32_t hz) {
    return static_cast<uint32_t>(
        (static_cast<uint64_t>(kPanelWidth) * 4ull * vtotal * hz * 120ull) / 100ull / 1000ull);
}

static inline uint32_t mm0Field(uint32_t kbps, uint32_t unit, uint16_t auxWidth, uint32_t channels) {
    if (unit == 0u || auxWidth == 0u || channels == 0u) return 0u;
    const uint64_t scaled = bcmDiv(static_cast<uint64_t>(kbps) * auxWidth,
                                   kMm0BusWidthBytes * channels) * 1000ull;
    const uint64_t vote = bcmDiv(scaled, unit);
    return (vote > Sm8750RpmhBcmVoteMask)
        ? static_cast<uint32_t>(Sm8750RpmhBcmVoteMask)
        : static_cast<uint32_t>(vote);
}

static inline void unmapDrv2() {
    if (gMm0.drv2Map) {
        gMm0.drv2Map->release();
        gMm0.drv2Map = nullptr;
    }
    if (gMm0.drv2Desc) {
        gMm0.drv2Desc->release();
        gMm0.drv2Desc = nullptr;
    }
    gMm0.drv2 = nullptr;
}

static __attribute__((noinline)) bool ensureMapped() {
    if (gMm0.drv2 && gMm0.cmdDbReady) return true;
    if (!gMm0.cmdDbReady) {
        IOMemoryDescriptor *cdDesc = IOMemoryDescriptor::withPhysicalAddress(
            kCmdDbPhys, kCmdDbBytes, kIODirectionIn);
        if (!cdDesc) return false;
        IOMemoryMap *cdMap = cdDesc->map();
        if (!cdMap) {
            cdDesc->release();
            return false;
        }
        const Sm8750RpmhIo cdIo = {
            reinterpret_cast<void *>(cdMap->getVirtualAddress()),
            rscRead32,
            rscWrite32,
            rscDelayUs
        };
        const int rcSnap = Sm8750CmdDbCopy(&cdIo, &gCmdDb);
        cdMap->release();
        cdDesc->release();
        if (rcSnap != 0) return false;
        uint32_t addr = 0u, unit = 0u;
        uint16_t width = 0u;
        uint8_t vcd = 0u;
        if (Sm8750CmdDbBcm(&gCmdDb, "MM0", &addr, &unit, &width, &vcd) != 0) return false;
        gMm0.mm0Addr = addr;
        gMm0.mm0Unit = unit;
        gMm0.mm0Width = width;
        gMm0.cmdDbReady = 1u;
    }
    if (!gMm0.drv2) {
        IOMemoryDescriptor *desc = IOMemoryDescriptor::withPhysicalAddress(
            kRpmhDrv2Phys, kRpmhDrv2Bytes, kIODirectionInOut);
        if (!desc) return false;
        IOMemoryMap *map = desc->map(kIOMapInhibitCache);
        if (!map) {
            desc->release();
            return false;
        }
        gMm0.drv2Desc = desc;
        gMm0.drv2Map = map;
        gMm0.drv2 = reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress());
    }
    return gMm0.drv2 != nullptr && gMm0.cmdDbReady != 0u;
}

static __attribute__((noinline)) void voteKBps(uint32_t avgKBps, uint32_t peakKBps) {
    if (!gMm0.mm0Enabled || !ensureMapped()) return;
    const uint32_t ab = mm0Field(avgKBps, gMm0.mm0Unit, gMm0.mm0Width, kMm0BusChannels);
    const uint32_t ib = mm0Field(peakKBps, gMm0.mm0Unit, gMm0.mm0Width, 1u);
    if (gMm0.voteCount != 0u && ab == gMm0.lastAbVote && ib == gMm0.lastIbVote) return;

    Sm8750RpmhCmd cmd = {
        gMm0.mm0Addr,
        Sm8750BcmCommand(1, (ab != 0u || ib != 0u) ? 1 : 0, ab, ib)
    };
    const Sm8750RpmhIo io = {
        const_cast<uint32_t *>(gMm0.drv2),
        rscRead32,
        rscWrite32,
        rscDelayUs
    };
    Sm8750RpmhResult res = {};
    const int rc = Sm8750RpmhWriteActive(&io, &cmd, 1u, 1u, &res);
    if (rc == 0) {
        gMm0.lastAbVote = ab;
        gMm0.lastIbVote = ib;
        gMm0.voteCount++;
    } else {
        gMm0.failCount++;
        IOLog("\nELDEN_DPU_MM0 vote_fail=1 rc=%d step=%u status=0x%x ab=%u ib=%u\n",
              rc, res.step, res.status, ab, ib);
    }
}

static __attribute__((noinline)) void initIfEnabled() {
    if (gMm0.configParsed) return;
    gMm0.configParsed = 1u;

    unsigned v165 = kEldenDpu165HzDefault;
    (void)PE_parse_boot_argn("elden-dpu-165hz", &v165, sizeof(v165));
    gMm0.req165Hz = v165;
    if (v165 != 0u) {
        // Hard safety boundary: NT36536 144/165Hz requires 1064.6064 MHz C-PHY PLL
        // (0x0AE95000) + DISPCC RCG (0x0AF00000) relock and htotal=1034 / vbp=50 update.
        // Never mutate DPU/DSI VTOTAL without PLL relock.
        IOLog("\nELDEN_DPU_165HZ blocked=1 req=%u reason=no_cphy_pll_dispcc_driver\n", v165);
    }

    unsigned vMm0 = kEldenMm0VoteDefault;
    (void)PE_parse_boot_argn("elden-mm0-vote", &vMm0, sizeof(vMm0));
    gMm0.mm0Enabled = (vMm0 == 1u) ? 1u : 0u;
    if (!gMm0.mm0Enabled) return;

    if (ensureMapped()) {
        const uint32_t abKBps = scanoutAvgKBps(kVtotal120, kBaseHz);
        voteKBps(abKBps, kMm0PeakKBps);
        IOLog("\nELDEN_DPU_MM0 init=1 addr=0x%x unit=%u width=%u ab_kbps=%u ib_kbps=%u ab_vote=0x%x ib_vote=0x%x\n",
              gMm0.mm0Addr, gMm0.mm0Unit, static_cast<unsigned>(gMm0.mm0Width),
              abKBps, kMm0PeakKBps, gMm0.lastAbVote, gMm0.lastIbVote);
    } else {
        gMm0.failCount++;
        IOLog("\nELDEN_DPU_MM0 init=0 reason=cmddb_or_drv2_map_fail\n");
    }
}

static __attribute__((noinline)) bool voteForRefresh(uint32_t vtotal, uint32_t hz) {
    if (!gMm0.mm0Enabled || !ensureMapped()) return false;
    const uint32_t prevFails = gMm0.failCount;
    voteKBps(scanoutAvgKBps(vtotal, hz), kMm0PeakKBps);
    return gMm0.failCount == prevFails && gMm0.voteCount != 0u;
}

static __attribute__((noinline)) void onDisplayOff(bool scanoutStopped) {
    if (!gMm0.mm0Enabled) return;
    if (scanoutStopped) {
        voteKBps(0u, 0u);
    }
}

static __attribute__((noinline)) void onDisplayOn() {
    if (!gMm0.mm0Enabled) return;
    voteKBps(scanoutAvgKBps(kVtotal120, kBaseHz), kMm0PeakKBps);
}

static __attribute__((noinline)) void shutdown() {
    if (gMm0.mm0Enabled) {
        voteKBps(scanoutAvgKBps(kVtotal120, kBaseHz), kMm0PeakKBps);
    }
    unmapDrv2();
}

} // namespace elden_dpu_mm0
