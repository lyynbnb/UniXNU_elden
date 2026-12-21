// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700-Elden (SM8750 / TB322FC / iPadOS 17.7.11 21H461) Device-only AppleUSBXDCI adapter.
// Rebased for UniXNU_elden@e857884 (Wave 47 Pack #22, default-off eusb=apple).
//
// HARD SAFETY REDLINE COMPLIANCE:
//   - Default mode remains COM13 single-port CDC (1209:7004); opt-in only via eusb=apple
//   - Strictly mutually exclusive with ecdc2=1 (Dual-CDC / KDP-over-CDC)
//   - 0 UCSI writes / 0 PMIC GLINK writes / 0 RPMh writes / 0 SPMI writes
//   - 0 PHY reset or reinit (inherited UEFI/ABL High-Speed 480 Mbps PHY only)
//   - 0 Host/xHCI code (Device-only 05ac:12ab)
//   - Pure scalar ARM64 (-mgeneral-regs-only, 0 FP/SIMD, stack <= 512 B)
//   - 0 new __DATA,__mod_init_func (OSMetaClass::preModLoad/postModLoad manual init)
//   - Bounded default 120s window auto-returns to COM13 CDC; persistent mode (0s)
//     requires USB-independent elden-autoreturn or elden-deadline (90..3600s)

#include "EldenAppleUsbXdci.h"
#include "OriginalUsbXdciABI.h"
#include "EldenUsbResources.h"
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOPlatformExpert.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/OSKextLib.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include <string.h>

extern kmod_info_t g_kernel_kmod_info;

extern "C" {
int armcpu_spi_attach(uint32_t irq, bool edge, void (*handler)(void *), void *ctx, uint32_t *out_a, uint64_t *out_b);
int armcpu_spi_mask(uint32_t irq, bool masked);
void elden_smmu_usb_route_write_lock(void) __attribute__((weak));
void elden_smmu_usb_route_write_unlock(void) __attribute__((weak));
int elden_smmu_usb_route_set_bank(uint32_t bank, uint32_t cbar, uint32_t cba2r) __attribute__((weak));
int elden_smmu_usb_route_set_slot(uint32_t slot, uint32_t smr, uint32_t s2cr) __attribute__((weak));
volatile uint32_t elden_xdci_stats[24];
}

namespace {

constexpr uint64_t kCore        = ELDEN_USB_DWC_PHYS;      // 0x0a600000
constexpr uint64_t kAppleWindow = kCore + 0xc000ULL;       // 0x0a60c000
constexpr uint64_t kQscratch    = ELDEN_USB_QSCRATCH_PHYS; // 0x0a6f8800
constexpr uint64_t kGcc         = ELDEN_USB_GCC_PHYS;      // 0x00139000
constexpr uint64_t kSmmu        = ELDEN_USB_SMMU_PHYS;     // 0x15000000
constexpr uint32_t kIrq         = 133u + 32u;              // GIC_SPI 133 -> INTID 165
constexpr uint32_t kSid         = ELDEN_USB_SID;           // 0x40

constexpr uint32_t kCbSctlr     = 0x000u;
constexpr uint32_t kCbTcr2      = 0x010u;
constexpr uint32_t kCbTtbr0     = 0x020u;
constexpr uint32_t kCbTtbr1     = 0x028u;
constexpr uint32_t kCbTcr       = 0x030u;
constexpr uint32_t kCbMair0     = 0x038u;
constexpr uint32_t kCbMair1     = 0x03cu;
constexpr uint32_t kCbFsr       = 0x058u;
constexpr uint32_t kCbTlbiAsid  = 0x610u;
constexpr uint32_t kCbTlbSync   = 0x7f0u;
constexpr uint32_t kCbTlbStatus = 0x7f4u;

struct Region {
    IOMemoryMap *map;
    volatile uint32_t *va;
};

// Self-contained SMMU serialization lock (no external AppsSmmuLock.h dependency).
IOLock *volatile gEldenXdciSmmuLock = nullptr;

class EldenXdciSmmuGuard {
    IOLock *lock_;
public:
    EldenXdciSmmuGuard() : lock_(nullptr) {
        IOLock *l = __atomic_load_n(&gEldenXdciSmmuLock, __ATOMIC_ACQUIRE);
        if (!l) {
            IOLock *fresh = IOLockAlloc();
            if (fresh) {
                IOLock *expected = nullptr;
                if (__atomic_compare_exchange_n(&gEldenXdciSmmuLock, &expected, fresh,
                                                false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                    l = fresh;
                } else {
                    IOLockFree(fresh);
                    l = expected;
                }
            }
        }
        if (l) {
            IOLockLock(l);
            lock_ = l;
        }
    }
    ~EldenXdciSmmuGuard() {
        if (lock_) IOLockUnlock(lock_);
    }
    bool ready() const { return lock_ != nullptr; }
};

Region gScratch = {};
Region gSmmu    = {};
IOBufferMemoryDescriptor *gSmmuTable = nullptr;
uint32_t gSmmuSlot = 0xffffffffu;
uint32_t gSmmuBank = 0xffffffffu;
uint32_t gSmmuPages = 0;
uint32_t gSavedSmr = 0;
uint32_t gSavedS2cr = 0;
bool gHadPriorSidRoute = false;
bool gClassesRegistered = false;

inline void barrier() { __asm__ volatile("dsb sy" ::: "memory"); }
inline void stage(int v) { elden_xdci_stats[0] = static_cast<uint32_t>(v); }

bool mapRegion(Region &r, uint64_t pa, uint64_t bytes) {
    if (r.va) return true;
    IODeviceMemory *d = IODeviceMemory::withRange(pa, bytes);
    r.map = d ? d->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
    OSSafeReleaseNULL(d);
    r.va = r.map ? reinterpret_cast<volatile uint32_t *>(r.map->getVirtualAddress()) : nullptr;
    return r.va != nullptr;
}

void unmapRegion(Region &r) {
    if (r.map) {
        r.map->release();
        r.map = nullptr;
    }
    r.va = nullptr;
}

bool hasDeadlineArmed() {
    unsigned sec = 0, ov = 0;
    PE_parse_boot_argn("elden-autoreturn", &sec, sizeof(sec));
    if (PE_parse_boot_argn("elden-deadline", &ov, sizeof(ov)) && ov) sec = ov;
    return sec >= 90u && sec <= 3600u;
}

bool verifyInheritedHardware() {
    Region gcc = {}, win = {};
    if (!mapRegion(gcc, kGcc, ELDEN_USB_GCC_BYTES)) { stage(-1); return false; }
    const uint32_t gdscr  = gcc.va[ELDEN_USB_GDSCR / 4];
    const uint32_t master = gcc.va[ELDEN_USB_MASTER_CLK / 4];
    const uint32_t cfg    = gcc.va[ELDEN_USB_CFG_CLK / 4];
    const uint32_t aggre  = gcc.va[ELDEN_USB_AGGRE_CLK / 4];
    unmapRegion(gcc);

    elden_xdci_stats[5] = gdscr;
    elden_xdci_stats[6] = master;
    if (!(gdscr & 0x80000000u) || (gdscr & 1u) || ((master | cfg | aggre) & 0x80000000u)) {
        IOLog("ELDEN_XDCI: inherited GCC clocks/power not ready (%08x %08x %08x %08x)\n",
              gdscr, master, cfg, aggre);
        stage(-2);
        return false;
    }
    if (!mapRegion(gScratch, kQscratch, ELDEN_USB_QSCRATCH_BYTES)) { stage(-3); return false; }
    if (!mapRegion(win, kAppleWindow, 0x1000)) { stage(-4); return false; }
    const uint32_t id   = win.va[0x120 / 4];
    const uint32_t gctl = win.va[0x110 / 4];
    elden_xdci_stats[1] = id;
    elden_xdci_stats[17] = gctl;
    unmapRegion(win);

    const uint32_t hi = id & 0xffff0000u;
    if (hi != 0x55330000u && hi != 0x33310000u && hi != 0x33320000u) {
        IOLog("ELDEN_XDCI: unexpected GSNPSID=%08x\n", id);
        stage(-5);
        return false;
    }
    stage(2);
    return true;
}

void vbusOverride(bool on) {
    if (!gScratch.va) return;
    volatile uint32_t *hs = gScratch.va + (0x10 / 4);
    volatile uint32_t *ss = gScratch.va + (0x30 / 4);
    constexpr uint32_t hsBits = (1u << 20) | (1u << 28);
    constexpr uint32_t ssBits = (1u << 24);
    if (on) {
        *ss = *ss | ssBits;
        *hs = *hs | hsBits;
    } else {
        *ss = *ss & ~ssBits;
        *hs = *hs & ~hsBits;
    }
    barrier();
    elden_xdci_stats[10] = *hs;
}

void smmuGlobalTlbSync() {
    // Qualcomm trapped MMIO: write non-zero to TLBIALLNSNH (0x68) and sTLBGSYNC (0x70).
    gSmmu.va[0x68 / 4] = 0xffffffffu;
    barrier();
    gSmmu.va[0x70 / 4] = 0xffffffffu;
    barrier();
    for (unsigned i = 0; i < 1000u && (gSmmu.va[0x74 / 4] & 1u); ++i) IODelay(10);
}

bool smmuInstallCoherentIdentity() {
    if (!mapRegion(gSmmu, kSmmu, ELDEN_USB_SMMU_BYTES)) { stage(-6); return false; }
    EldenXdciSmmuGuard guard;
    if (!guard.ready()) { stage(-6); return false; }

    const uint32_t idr0 = gSmmu.va[0x20 / 4];
    const uint32_t idr1 = gSmmu.va[0x24 / 4];
    unsigned groups = idr0 & 0xffu;
    if (groups > 128u) groups = 128u;
    const unsigned banks = idr1 & 0xffu;
    const unsigned pages = 1u << (((idr1 >> 28) & 7u) + 1u);
    if ((idr1 >> 31) || !groups || banks < 2u || banks > 128u || pages > 128u ||
        (pages + banks) * 4096u > ELDEN_USB_SMMU_BYTES) {
        stage(-7);
        return false;
    }

    uint64_t used[2] = {0, 0};
    uint32_t freeSlot = 0xffffffffu;
    uint32_t exactSidSlot = 0xffffffffu;
    for (unsigned i = 0; i < groups; ++i) {
        const uint32_t smr = gSmmu.va[(0x800 + 4 * i) / 4];
        if (!(smr & 0x80000000u)) {
            if (freeSlot == 0xffffffffu) freeSlot = i;
            continue;
        }
        const uint32_t s2cr = gSmmu.va[(0xc00 + 4 * i) / 4];
        const uint32_t mask = (smr >> 16) & 0x7fffu;
        if (((smr ^ kSid) & 0xffffu & ~mask) == 0) {
            if (mask == 0 && (smr & 0xffffu) == kSid && exactSidSlot == 0xffffffffu) {
                exactSidSlot = i;
                gSavedSmr = smr;
                gSavedS2cr = s2cr;
                gHadPriorSidRoute = true;
                elden_xdci_stats[8] = smr;
                elden_xdci_stats[9] = s2cr;
                continue;
            }
            IOLog("ELDEN_XDCI: conflicting SID 0x40 route smr=%08x s2cr=%08x\n", smr, s2cr);
            stage(-7);
            return false;
        }
        if (((s2cr >> 16) & 3u) == 0) {
            const unsigned b = s2cr & 127u;
            used[b / 64] |= 1ull << (b % 64);
        }
    }

    const uint32_t slot = (exactSidSlot != 0xffffffffu) ? exactSidSlot : freeSlot;
    if (slot == 0xffffffffu) { stage(-7); return false; }

    uint32_t bank = 0xffffffffu;
    for (unsigned b = banks - 1u; b-- > 0;) {
        if ((used[b / 64] >> (b % 64)) & 1ull) continue;
        if (gSmmu.va[(pages + b) * 1024] & 1u) continue;
        bank = b;
        break;
    }
    if (bank == 0xffffffffu) { stage(-7); return false; }

    if (!gSmmuTable) {
        gSmmuTable = IOBufferMemoryDescriptor::withOptions(
            static_cast<IOOptionBits>(kIODirectionInOut) | static_cast<IOOptionBits>(kIOMemoryPhysicallyContiguous),
            4096, 4096);
        if (!gSmmuTable || gSmmuTable->prepare() != kIOReturnSuccess) { stage(-8); return false; }
    }
    uint64_t *table = static_cast<uint64_t *>(gSmmuTable->getBytesNoCopy());
    bzero(table, 4096);
    for (uint64_t i = 2; i < 64; ++i) {
        table[i] = (i << 30) | (1ull << 10) | (3ull << 8) | (1ull << 6) | 1ull;
    }
    for (uintptr_t at = reinterpret_cast<uintptr_t>(table);
         at < reinterpret_cast<uintptr_t>(table) + 4096; at += 64) {
        __asm__ volatile("dc cvac, %0" :: "r"(at) : "memory");
    }
    barrier();

    if (gHadPriorSidRoute) {
        gSmmu.va[(0x800 + 4 * slot) / 4] = 0;
        barrier();
    }

    const uint64_t tablePa = gSmmuTable->getPhysicalSegment(0, nullptr, 0);
    volatile uint32_t *cb = gSmmu.va + (pages + bank) * 1024;
    const uint32_t usbCbar = (1u << 16) | (0xfu << 12) | (3u << 8);
    if (elden_smmu_usb_route_write_lock) elden_smmu_usb_route_write_lock();
    if (elden_smmu_usb_route_set_bank) (void)elden_smmu_usb_route_set_bank(bank, usbCbar, 1u);
    gSmmu.va[(0x1800 + 4 * bank) / 4] = 1u;
    gSmmu.va[(0x1000 + 4 * bank) / 4] = usbCbar;
    cb[kCbTcr2 / 4]      = 2u | (7u << 15); // 40-bit IPS
    cb[kCbTcr / 4]       = 28u | (1u << 8) | (1u << 10) | (3u << 12) | (1u << 23);
    cb[kCbTtbr0 / 4]     = static_cast<uint32_t>(tablePa);
    cb[kCbTtbr0 / 4 + 1] = static_cast<uint32_t>(tablePa >> 32);
    cb[kCbTtbr1 / 4]     = 0;
    cb[kCbTtbr1 / 4 + 1] = 0;
    cb[kCbMair0 / 4]     = 0xffu;
    cb[kCbMair1 / 4]     = 0;
    barrier();

    cb[kCbTlbiAsid / 4] = 0;
    cb[kCbTlbSync / 4]  = 0;
    barrier();
    for (unsigned i = 0; i < 1000u && (cb[kCbTlbStatus / 4] & 1u); ++i) IODelay(10);

    cb[kCbFsr / 4]   = cb[kCbFsr / 4];
    cb[kCbSctlr / 4] = 1u | (1u << 1) | (1u << 2) | (1u << 5) | (1u << 12);
    barrier();

    gSmmu.va[(0xc00 + 4 * slot) / 4] = bank;
    barrier();
    gSmmu.va[(0x800 + 4 * slot) / 4] = 0x80000000u | kSid;
    barrier();
    smmuGlobalTlbSync();
    if (elden_smmu_usb_route_set_slot) (void)elden_smmu_usb_route_set_slot(slot, 0x80000000u | kSid, bank);
    if (elden_smmu_usb_route_write_unlock) elden_smmu_usb_route_write_unlock();

    gSmmuSlot = slot;
    gSmmuBank = bank;
    gSmmuPages = pages;
    elden_xdci_stats[7] = slot | (bank << 16);

    const bool ok = (cb[kCbSctlr / 4] & 1u) &&
                    ((gSmmu.va[(0xc00 + 4 * slot) / 4] & 0xffu) == bank) &&
                    (gSmmu.va[(0x800 + 4 * slot) / 4] == (0x80000000u | kSid));
    if (!ok) { stage(-8); return false; }
    stage(5);
    return true;
}

void smmuRestoreForCdc() {
    if (!gSmmu.va || gSmmuSlot == 0xffffffffu) return;
    EldenXdciSmmuGuard guard;
    if (!guard.ready()) return;

    if (elden_smmu_usb_route_write_lock) elden_smmu_usb_route_write_lock();
    gSmmu.va[(0x800 + 4 * gSmmuSlot) / 4] = 0;
    barrier();
    if (gHadPriorSidRoute) {
        gSmmu.va[(0xc00 + 4 * gSmmuSlot) / 4] = gSavedS2cr;
        barrier();
        gSmmu.va[(0x800 + 4 * gSmmuSlot) / 4] = gSavedSmr;
        barrier();
    }
    if (gSmmuBank != 0xffffffffu) {
        volatile uint32_t *cb = gSmmu.va + (gSmmuPages + gSmmuBank) * 1024;
        cb[kCbSctlr / 4] = 0;
        barrier();
        cb[kCbTlbiAsid / 4] = 0;
        cb[kCbTlbSync / 4]  = 0;
        barrier();
        /* G11-USB-COEX: zero high bank CBAR/CBA2R so touch 64-frame SMMU audit never hits -16. */
        gSmmu.va[(0x1000 + 4 * gSmmuBank) / 4] = 0;
        gSmmu.va[(0x1800 + 4 * gSmmuBank) / 4] = 0;
        barrier();
    }
    smmuGlobalTlbSync();
    if (elden_smmu_usb_route_set_slot) (void)elden_smmu_usb_route_set_slot(gSmmuSlot, 0u, 0x0300006eu);
    if (elden_smmu_usb_route_set_bank && gSmmuBank != 0xffffffffu) (void)elden_smmu_usb_route_set_bank(gSmmuBank, 0u, 0u);
    if (elden_smmu_usb_route_write_unlock) elden_smmu_usb_route_write_unlock();
    gSmmuSlot = 0xffffffffu;
    gSmmuBank = 0xffffffffu;
}

} // namespace

class EldenDwc3Nub;
static EldenDwc3Nub *volatile gActiveNub = nullptr;
static bool gLineAttached = false;

class EldenDwc3Nub : public IOService {
    OSDeclareDefaultStructors(EldenDwc3Nub)
    IOInterruptAction action = nullptr;
    OSObject *target = nullptr;
    void *refcon = nullptr;
    bool enabled = false;

    static void primary(void *) {
        EldenDwc3Nub *self = gActiveNub;
        elden_xdci_stats[11] = elden_xdci_stats[11] + 1u;
        if (self && self->action) self->action(self->target, self->refcon, self, 0);
    }
    void syncMask() {
        if (gActiveNub == this) armcpu_spi_mask(kIrq, !enabled);
    }
public:
    static void route(EldenDwc3Nub *nub) {
        armcpu_spi_mask(kIrq, true);
        gActiveNub = nub;
        __asm__ volatile("dmb ish" ::: "memory");
        if (nub) nub->syncMask();
    }
    IOReturn getInterruptType(int source, int *type) override {
        if (source != 0 || !type) return kIOReturnNoInterrupt;
        *type = kIOInterruptTypeLevel;
        return kIOReturnSuccess;
    }
    IOReturn registerInterrupt(int source, OSObject *owner, IOInterruptAction handler, void *context) override {
        if (source != 0 || !handler) return kIOReturnNoInterrupt;
        if (action) return kIOReturnNoResources;
        target = owner; refcon = context; action = handler; enabled = false;
        __asm__ volatile("dmb ish" ::: "memory");
        if (!gLineAttached) {
            if (armcpu_spi_attach(kIrq, false, primary, nullptr, nullptr, nullptr) != kIOReturnSuccess) {
                action = nullptr;
                return kIOReturnNoResources;
            }
            gLineAttached = true;
        }
        syncMask();
        return kIOReturnSuccess;
    }
    IOReturn unregisterInterrupt(int source) override {
        if (source != 0) return kIOReturnNoInterrupt;
        enabled = false;
        syncMask();
        action = nullptr; target = nullptr; refcon = nullptr;
        return kIOReturnSuccess;
    }
    IOReturn enableInterrupt(int source) override {
        if (source != 0) return kIOReturnNoInterrupt;
        enabled = true;
        syncMask();
        return kIOReturnSuccess;
    }
    IOReturn disableInterrupt(int source) override {
        if (source != 0) return kIOReturnNoInterrupt;
        enabled = false;
        syncMask();
        return kIOReturnSuccess;
    }
};
OSDefineMetaClassAndStructors(EldenDwc3Nub, IOService)

class EldenDwc3Xdci : public AppleUSBXDCI {
    OSDeclareDefaultStructors(EldenDwc3Xdci)
    uint32_t regRead(uint32_t offset) {
        return (*reinterpret_cast<volatile uint32_t **>(reinterpret_cast<uint8_t *>(this) + XDCI_OFF_REG_BASE))[offset / 4];
    }
    void regWrite(uint32_t offset, uint32_t value) {
        (*reinterpret_cast<volatile uint32_t **>(reinterpret_cast<uint8_t *>(this) + XDCI_OFF_REG_BASE))[offset / 4] = value;
        barrier();
    }
public:
    bool start(IOService *provider) override {
        uint8_t *self = reinterpret_cast<uint8_t *>(this);
        IOMemoryMap *map = provider->mapDeviceMemoryWithIndex(0, kIOMapInhibitCache);
        if (!map) return false;
        *reinterpret_cast<IOMemoryMap **>(self + XDCI_OFF_REG_MAP) = map;
        *reinterpret_cast<uint64_t *>(self + XDCI_OFF_REG_BASE) = map->getVirtualAddress();
        return AppleUSBXDCI::start(provider);
    }
    bool XDCI_KEEP_CONFIGURATIONS() override { return false; }
    bool XDCI_TRANSPORT_ACTIVE() override { return true; }
#ifdef XDCI_DESIRED_POWER
    // 21H461 guard: slot 227 is ioGated (NOT desiredPower); only override if ABI explicitly maps desiredPower.
    uint32_t XDCI_DESIRED_POWER() override { return AppleUSBXDCI::XDCI_DESIRED_POWER(); }
#endif
    IOReturn XDCI_POWER_ON() override {
        elden_xdci_stats[12] = elden_xdci_stats[12] + 1u;
        vbusOverride(true);
        elden_xdci_stats[15] = regRead(0x70c);
        return kIOReturnSuccess;
    }
    IOReturn XDCI_POWER_OFF() override {
        elden_xdci_stats[13] = elden_xdci_stats[13] + 1u;
        vbusOverride(false);
        return kIOReturnSuccess;
    }
    void XDCI_PARAMETERS() override {
        uint32_t *fields = reinterpret_cast<uint32_t *>(reinterpret_cast<uint8_t *>(this) + XDCI_OFF_PARAMS);
        fields[0] = 1; fields[1] = 0; fields[2] = 4; fields[3] = 4;
    }
    IOReturn XDCI_CONTROLLER_RESET() override {
        const IOReturn result = AppleUSBXDCI::XDCI_CONTROLLER_RESET();
        elden_xdci_stats[14] = static_cast<uint32_t>(result);
        if (result != kIOReturnSuccess) return result;
        uint32_t *fields = reinterpret_cast<uint32_t *>(reinterpret_cast<uint8_t *>(this) + XDCI_OFF_PARAMS);
        const uint32_t gctl = regRead(0x110);
        fields[1] = gctl >> 19;
        regWrite(0x110, (gctl & ~(3u << 12)) | (2u << 12));
        const uint32_t hw0 = regRead(0x140), hw6 = regRead(0x158), hw7 = regRead(0x15c);
        const uint32_t mdwidth = ((hw0 >> 8) & 0xffu) | (((hw6 >> 8) & 3u) << 8);
        const uint32_t ram2 = hw7 >> 16;
        uint32_t nump = (ram2 * mdwidth / 8 > 40) ? ((ram2 * mdwidth / 8 - 40) / 1024) : 1;
        fields[2] = (nump > 16) ? 16 : (nump ? nump : 1);
        elden_xdci_stats[2] = hw0;
        elden_xdci_stats[3] = regRead(0x14c);
        elden_xdci_stats[4] = hw7;
        regWrite(0x200, regRead(0x200) & ~((1u << 6) | (1u << 8)));
        regWrite(0x2c0, regRead(0x2c0) & ~(1u << 17));
        regWrite(0x700, regRead(0x700) & ~7u);
        elden_xdci_stats[16] = regRead(0x700);
        elden_xdci_stats[17] = regRead(0x110);
        elden_xdci_stats[18] = regRead(0x200);
        return result;
    }
    uint32_t XDCI_PERIODIC_USAGE() override {
        return *reinterpret_cast<uint32_t *>(reinterpret_cast<uint8_t *>(this) + XDCI_OFF_PERIODIC) != 0;
    }
    void XDCI_PERIODIC_SET(uint32_t) override {}
    IOReturn setCableConnected(bool connected) {
        return changePowerStateTo(connected ? 4 : 0);
    }
};
OSDefineMetaClassAndStructors(EldenDwc3Xdci, AppleUSBXDCI)

static EldenDwc3Nub *gDeviceNub = nullptr;
static EldenDwc3Xdci *gController = nullptr;
extern "C" void elden_xdci_static_init(void) __asm__("__GLOBAL__sub_I_EldenAppleUsbXdci.cpp");

static void teardownAndReturnToCdc() {
    elden_xdci_stats[22] = 2u;
    IOService::getResourceService()->removeProperty("AppleUSBCableType");
    if (gController) {
        const uint32_t before = elden_xdci_stats[13];
        gController->setCableConnected(false);
        for (unsigned i = 0; i < 200u && elden_xdci_stats[13] == before; ++i) IOSleep(10);
    }
    vbusOverride(false);
    EldenDwc3Nub::route(nullptr);
    if (gDeviceNub) {
        gDeviceNub->terminate(kIOServiceSynchronous);
        gDeviceNub->release();
        gDeviceNub = nullptr;
        gController = nullptr;
    }
    smmuRestoreForCdc();
    elden_xdci_stats[22] = 0u;
    IOLog("ELDEN_XDCI: rolled back SMMU SID 0x40 & DWC3 ownership to COM13 CDC-ACM\n");
    if (elden_usb_cdc_resume_after_xdci) {
        elden_usb_cdc_resume_after_xdci();
    }
}

static void handoffWorker(void *arg, wait_result_t) {
    uint32_t timeoutSec = static_cast<uint32_t>(reinterpret_cast<uintptr_t>(arg));
    if (timeoutSec == 0u && !hasDeadlineArmed()) {
        timeoutSec = ELDEN_XDCI_DEFAULT_TIMEOUT_SEC;
        IOLog("ELDEN_XDCI: persistent mode clamped to %us (no elden-deadline/autoreturn armed)\n", timeoutSec);
    }
    elden_xdci_stats[23] = timeoutSec;
    elden_xdci_stats[22] = 1u;

    if (!verifyInheritedHardware() || !smmuInstallCoherentIdentity()) {
        teardownAndReturnToCdc();
        thread_terminate(current_thread());
        return;
    }

    const OSReturn loaded = OSKextLoadKextWithIdentifier("com.apple.driver.AppleUSBXDCI");
    elden_xdci_stats[21] = static_cast<uint32_t>(loaded);
    if (loaded != kOSReturnSuccess && loaded != kOSKextReturnStartStopError) {
        stage(-9);
        teardownAndReturnToCdc();
        thread_terminate(current_thread());
        return;
    }

    if (!gClassesRegistered) {
        void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
        if (!handle) { stage(-10); teardownAndReturnToCdc(); thread_terminate(current_thread()); return; }
        elden_xdci_static_init();
        if (OSMetaClass::postModLoad(handle)) {
            stage(-11);
            teardownAndReturnToCdc();
            thread_terminate(current_thread());
            return;
        }
        gClassesRegistered = true;
    }

    bool ok = false;
    do {
        OSData *zero = OSData::withBytes("\0\0\0\0", 1);
        EldenDwc3Nub *nub = OSTypeAlloc(EldenDwc3Nub);
        IOService *platform = IOService::getPlatform();
        IODeviceMemory *range = IODeviceMemory::withRange(kAppleWindow, 0x1000);
        const OSObject *rangeObj = range;
        OSArray *ranges = rangeObj ? OSArray::withObjects(&rangeObj, 1) : nullptr;
        if (!nub || !nub->init() || !ranges || !zero) { stage(-12); break; }

        nub->setDeviceMemory(ranges);
        nub->setName("usb-drd0");
        nub->setProperty("bus-number", zero);
        nub->setProperty("configuration-string", const_cast<char *>("standardBringup"), 16);
        nub->setProperty("u1-init-disable", true);
        nub->setProperty("u2-init-disable", true);

        if (!nub->attach(platform)) { stage(-13); break; }
        nub->registerService();
        OSSafeReleaseNULL(ranges);
        OSSafeReleaseNULL(range);
        OSSafeReleaseNULL(zero);
        stage(10);

        EldenDwc3Xdci *ctrl = OSTypeAlloc(EldenDwc3Xdci);
        if (!ctrl || !ctrl->init()) { stage(-14); break; }
        if (!ctrl->attach(nub)) { stage(-15); break; }
        EldenDwc3Nub::route(nub);
        const bool started = ctrl->start(nub);
        elden_xdci_stats[19] = started ? 1u : 0u;
        if (!started) { stage(-16); break; }
        stage(11);

        gDeviceNub = nub;
        gController = ctrl;
        IOService::getResourceService()->setProperty("AppleUSBCableType", "USBHost");
        elden_xdci_stats[20] = static_cast<uint32_t>(ctrl->setCableConnected(true));
        stage(12);
        ok = true;
        IOLog("ELDEN_XDCI: live on bus (05ac:12ab HS Device-only, timeout=%us)\n", timeoutSec);
    } while (false);

    if (!ok) {
        teardownAndReturnToCdc();
        thread_terminate(current_thread());
        return;
    }

    if (timeoutSec > 0u) {
        IOSleep(timeoutSec * 1000u);
        IOLog("ELDEN_XDCI: timed window %us expired; returning to COM13 CDC-ACM\n", timeoutSec);
        teardownAndReturnToCdc();
    }
    thread_terminate(current_thread());
}

extern "C" int elden_usb_xdci_handoff(uint32_t timeout_sec) {
    char eusbMode[16] = {};
    unsigned dualEn = 0;
    PE_parse_boot_argn("ecdc2", &dualEn, sizeof(dualEn));
    if (dualEn == 1u) return -4; // strictly mutually exclusive with ecdc2=1
    if (!PE_parse_boot_argn("eusb", eusbMode, sizeof(eusbMode)) || strcmp(eusbMode, "apple") != 0) {
        return -1;
    }
    if (elden_xdci_stats[22] != 0u) return -2;
    if (timeout_sec > ELDEN_XDCI_MAX_TIMEOUT_SEC) timeout_sec = ELDEN_XDCI_MAX_TIMEOUT_SEC;
    thread_t th = nullptr;
    if (kernel_thread_start(handoffWorker,
                            reinterpret_cast<void *>(static_cast<uintptr_t>(timeout_sec)),
                            &th) != KERN_SUCCESS) {
        return -3;
    }
    thread_deallocate(th);
    return 0;
}
