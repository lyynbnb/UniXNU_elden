// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <IOKit/IOCPU.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSSymbol.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <IOKit/IOLib.h>
#include "PsciIdle.h"
#include "EldenLlccIsland.h"

// Exact private entry from Darwin 23 arm/rtclock.h. Its full data header is
// not exported to IOKit; the IRQ path calls the real kernel implementation.
extern "C" void rtclock_intr (unsigned int);
// Kernel-internal entries used for secondary CPU startup (Darwin 23 osfmk).
extern "C" vm_offset_t ml_static_vtop (vm_offset_t);
extern "C" char LowResetVectorBase[], LowResetVectorEnd[], ResetHandlerData[], const_boot_args[];
extern "C" kern_return_t processor_start (processor_t);
extern "C" kern_return_t kernel_thread_start (void (*) (void *, wait_result_t), void *, thread_t *);
extern "C" void thread_deallocate (thread_t);
extern "C" thread_t current_thread (void);
extern "C" kern_return_t thread_terminate (thread_t);
extern "C" void thread_set_thread_name (thread_t, const char *);

extern "C" {
volatile uint32_t armcpu_registered = 0;
volatile uint32_t armcpu_gic_ready = 0;
volatile uint64_t armcpu_timer_interrupts = 0;
volatile uint64_t armcpu_ipi_interrupts = 0;
volatile uint64_t armcpu_ipi_sent = 0;       // SGIs the kernel asked ArmCpu::signalCPU to send
volatile uint64_t armcpu_ipi_selftest_sent = 0;
// Boot core's own GIC registers read back once after enabling (own frame, the same one just written): 0 IGROUPR0, 1 ISENABLER0, 2 GICD_CTLR,
// 3 GICD_TYPER, 4 IGRPMODR0, 5 ICC_PMR_EL1, 6 ICC_IGRPEN1_EL1, 7 ICC_SRE_EL1.
volatile uint32_t armcpu_gic_boot[8];
volatile uint32_t armcpu_core_timer[8], armcpu_core_sgi[8];   // per logical core: architectural timer interrupts and SGI 0 taken
static bool gSpiIpi = false;                // boot-arg armcpu-spi-ipi=1: IPIs are software-pended SPIs 1008+core routed to that core (ICC_SGI1R_EL1 generates nothing on this board)
static bool gSelfIpi = false;               // boot-arg armcpu-self-ipi=1: every core sends itself SGI 0 from initCPU
volatile uint32_t armcpu_irq_phase = 0,armcpu_irq_id = 1023;
volatile uint32_t armcpu_quiesce_calls = 0,armcpu_halt_calls = 0;
// Secondary-CPU bring-up evidence (sheng-smp=1). Step values: 1 nub started, 2 registered, 3 start thread running,
// 4 PSCI CPU_ON issued, 5 entered initCPU on the new core, 6 GIC redistributor ready, 7 running.
volatile uint32_t armcpu_smp_requested = 0, armcpu_smp_running = 0, armcpu_smp_conduit = 0;
volatile uint32_t armcpu_smp_step[8], armcpu_smp_mpidr[8], armcpu_smp_seen_mpidr[8], armcpu_smp_fail[8], armcpu_boot_mpidr = 0;
// System registers seen on each secondary core at initCPU entry: CurrentEL, SCTLR_EL1, TCR_EL1, MAIR_EL1 (low words), MIDR_EL1.
volatile uint32_t armcpu_smp_sys[8][5], armcpu_boot_sys[5];
volatile int32_t armcpu_smp_psci_rc[8];
// elden-psci-idle status: 0 not configured/off, 1 probing/self-test, 2 active, 3 failed/fused-off.
volatile uint32_t armcpu_idle_state = 0;
// Phase L3-A LLCC ISLAND1 (SCID 12) state: 0 off, 1 already_reserved, 2 programmed, 3 refused/blocked.
volatile uint32_t armcpu_l3_llcc_state = 0, armcpu_l3_llcc_blocked = 0;
// Phase L3-0 TZ-safe probe state: 0 off, 1 armed/waiting_cdc, 2 done, 3 no_thread.
volatile uint32_t armcpu_l3_probe_state = 0;
int elden_recovery_rpc_ready (void) __attribute__ ((weak_import));
// Phase L3-B empty-set DRV2 + timed s2idle + apps-pc (0x0200c354) state (default off, 7-gate TZ-Safe).
volatile uint32_t armcpu_l3b_mode = 0, armcpu_l3b_stale = 0, armcpu_l3b_cycles = 0;
volatile int32_t armcpu_l3_gpi_dma_active = 0;
volatile uint32_t elden_gpi_dma_active __attribute__ ((weak)) = 0u;
}

#define ARMCPU_SMP_SLOTS 8

class ArmCpu : public IOCPU {
  OSDeclareDefaultStructors (ArmCpu)
  OSSharedPtr<IOMemoryMap> distributor;
  OSSharedPtr<IOMemoryMap> redistributors;
  IOCPUInterruptController *controller = nullptr;
  const OSSymbol *cpuName = nullptr;
  uintptr_t dist = 0;
  uintptr_t redist = 0;
  uint64_t affinity = 0;
  uintptr_t redistBase = 0;
  uint64_t redistSize = 0;
  bool skipGic = false;
  bool diagnosePower = false;
  bool secondary = false;
  uint32_t logicalId = 0;
  bool mapGic (void);
  bool initDistributor (void);
  bool wakeRedistributor (bool local);
  bool finishSecondary (void);
  static void drainPending (void);
  bool prepareGic (void);
  void startSecondary (void);
  static void startThread (void *argument, wait_result_t);
  void enableGic (void);
  void interrupt (void);
  static void dispatch (void *target, void *, void *, int);
public:
  static int releaseSecondaries(void);
  static processor_t guardProcessor(unsigned);
  static int guardIpi(unsigned);
  IOService *probe (IOService *provider, SInt32 *score) override;
  bool start (IOService *provider) override;
  void initCPU (bool boot) override;
  void quiesceCPU (void) override;
  void haltCPU (void) override;
  kern_return_t startCPU (vm_offset_t, vm_offset_t) override;
  void signalCPU (IOCPU *target) override;
  uint64_t signalTarget (void) const { return affinity; }
  void enableCPUTimeBase (bool enabled) override;
  const OSSymbol *getCPUName (void) override;
};

OSDefineMetaClassAndStructors (ArmCpu, IOCPU)

// Redistributor ISENABLER0: SGIs 0..15 (only SGI 0 is used by the kernel; the others let the self-SGI probe tell which INTIDs the GIC accepts) and PPI 27.
static const uint32_t kSgiPpiEnable = 0xffffU | (1U << 27);

static const uint32_t kIpiSpiBase = 1008;   // INTIDs 1008..1015 stand for 'IPI to logical core 0..7'
static volatile uint32_t gSpiIpiConfigLock = 0;
static volatile uint32_t gSpiIpiLevelMask = 0;

static bool waitClear (uintptr_t base, unsigned offset, uint32_t mask);

static uint32_t read32 (uintptr_t base, unsigned offset)
{
  uint32_t value;const uintptr_t address=base+offset;
  __asm__ volatile("ldr %w0,[%1]":"=r"(value):"r"(address):"memory");
  return value;
}

static void write32 (uintptr_t base, unsigned offset, uint32_t value)
{
  *reinterpret_cast<volatile uint32_t *>(base + offset) = value;
}

// Distributor side of the software IPI of logical core `core`: group 1, edge-triggered, priority 0x80, routed to affinity `aff`, enabled.
static void spiIpiConfigure (uintptr_t dist, uint32_t core, uint64_t aff)
{
  const uint32_t id = kIpiSpiBase + (core & 7);
  const uint32_t word = (id / 32) * 4;
  const uint32_t bit = 1U << (id % 32);
  const uint32_t cfgOffset = 0xc00 + (id / 16) * 4;
  const uint32_t edgeBit = 2U << ((id % 16) * 2);

  while (__atomic_exchange_n (&gSpiIpiConfigLock, 1U, __ATOMIC_ACQUIRE) != 0) {
    __asm__ volatile ("yield" ::: "memory");
  }
  write32 (dist, 0x180 + word, bit);
  (void) waitClear (dist, 0, 1U << 31);
  write32 (dist, 0x280 + word, bit);
  write32 (dist, 0x80 + word, read32 (dist, 0x80 + word) | bit);
  write32 (dist, cfgOffset, read32 (dist, cfgOffset) | edgeBit);
  *reinterpret_cast<volatile uint8_t *> (dist + 0x400 + id) = 0x80;
  *reinterpret_cast<volatile uint64_t *>(dist + 0x6000 + 8ULL * id) = aff & 0xff00ffffffULL;
  __asm__ volatile ("dsb sy" ::: "memory");
  if ((read32 (dist, cfgOffset) & edgeBit) == 0) {
    __atomic_fetch_or (&gSpiIpiLevelMask, 1U << (core & 7), __ATOMIC_RELEASE);
  }
  write32 (dist, 0x100 + word, bit);
  __asm__ volatile ("dsb sy" ::: "memory");
  __atomic_store_n (&gSpiIpiConfigLock, 0U, __ATOMIC_RELEASE);
}

static void spiIpiSend (uintptr_t dist, uint32_t core)
{
  const uint32_t id = kIpiSpiBase + core;
  __asm__ volatile ("dsb ishst" ::: "memory");
  write32 (dist, 0x200 + (id / 32) * 4, 1U << (id % 32));
  __asm__ volatile ("dsb sy" ::: "memory");
}

static uint64_t counter (void)
{
  uint64_t value;
  __asm__ volatile ("isb\n\t mrs %0, cntvct_el0" : "=r" (value));
  return value;
}

static bool waitClear (uintptr_t base, unsigned offset, uint32_t mask)
{
  uint64_t frequency;
  __asm__ volatile ("mrs %0, cntfrq_el0" : "=r" (frequency));
  uint64_t started = counter ();
  while ((read32 (base, offset) & mask) != 0) {
    if (counter () - started > frequency / 10) {
      return false;
    }
  }
  return true;
}

// GIC state shared by all CPU nubs. The boot CPU maps the distributor and redistributor frames; a secondary core
// only needs the virtual addresses and its own redistributor frame.
static OSSharedPtr<IOMemoryMap> gDistMap, gRedistMap;
static uintptr_t gDist = 0, gFrames = 0;
static uint64_t gFramesSize = 0;
static IOCPUInterruptController *gController = nullptr;
static volatile uint32_t gGicShared = 0;
static uint64_t gRedistStride = 0; // DT redistributor-stride; 0 = infer from GICR_TYPER.VLPIS
volatile uint32_t armcpu_gic_stride = 0, armcpu_gic_typer_probe[2];
static bool gSmpWanted = false;
// Secondary nubs never wait for the boot CPU (IOSleep needs the timer that only the boot nub enables): they queue here and
// the boot nub, or a late secondary once the boot CPU is registered, finishes them.
static class ArmCpu *volatile gPending[ARMCPU_SMP_SLOTS];
static volatile uint32_t gBootRegistered = 0;
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
// Supplied by the board recovery controller, not by a boot argument. Absent
// evidence leaves all secondaries queued. The hook must be nonblocking and
// verify the current recovery lease, including an independent reset fallback.
extern "C" bool elden_smp_recovery_ready(void) __attribute__((weak_import));
static volatile uint32_t gEldenSmpReleased = 0;
static class ArmCpu *volatile gEldenRegistered[ARMCPU_SMP_SLOTS];
#endif

static bool gRemoteGic = false; // sheng-smp-gic=1: the boot CPU prepares a new core's redistributor before CPU_ON

// Shared peripheral interrupts (GICv3 SPIs, INTID 32..1019). A driver attaches a handler for one INTID; the line is set to
// Group 1 non-secure, priority 0xa0, the given trigger and routed to the boot CPU (GICD_IROUTER, affinity routing is on),
// then enabled. The handler runs in the primary interrupt context, before the EOI, and must clear a level source.
// An SPI without a handler is counted and disabled instead of being acknowledged forever.
#define ARMCPU_SPI_SLOTS 16
struct ArmCpuSpi {uint32_t id; void (*handler) (void *); void *context; volatile uint64_t count; uint64_t targetAffinity;};
static ArmCpuSpi gSpi[ARMCPU_SPI_SLOTS];
static volatile uint32_t gSpiUsed = 0;
static uint64_t gBootAffinity = 0;
static volatile uint64_t gOnlineAffinity[ARMCPU_SMP_SLOTS];
static volatile uint32_t gSpiTargetMask = 0;
static volatile uint32_t gSpiRetargeted = 0;
extern "C" {
volatile uint64_t armcpu_spi_unhandled = 0;
volatile uint32_t armcpu_spi_unhandled_id = 0;
volatile uint32_t armcpu_spi_target_mask = 0;
volatile uint32_t armcpu_spi_retargeted = 0;
}

IOService *ArmCpu::probe (IOService *provider, SInt32 *score)
{
  OSData *type = OSDynamicCast (OSData, provider->getProperty ("device_type"));
  OSData *reg = OSDynamicCast (OSData, provider->getProperty ("reg"));
  uint32_t id;
  if ((type == nullptr) || (type->getLength () != 4) ||
      (memcmp (type->getBytesNoCopy (), "cpu", 4) != 0) ||
      (reg == nullptr) || (reg->getLength () < sizeof (id))) {
    return nullptr;
  }
  memcpy (&id, reg->getBytesNoCopy (), sizeof (id));
  if (ml_get_cpu_number (id) != ml_get_boot_cpu_number ()) {
    unsigned smp = 0;
    PE_parse_boot_argn ("sheng-smp", &smp, sizeof (smp));
    if (smp == 0 || ml_get_cpu_number (id) < 0 || ml_get_cpu_number (id) >= ARMCPU_SMP_SLOTS) {
      return nullptr; // Secondary startup is opt-in (sheng-smp=1).
    }
  }
  return IOCPU::probe (provider, score);
}

bool ArmCpu::mapGic (void)
{
  IORegistryEntry *soc = IORegistryEntry::fromPath ("/arm-io", gIODTPlane);
  IORegistryEntry *gic = IORegistryEntry::fromPath ("/arm-io/intc", gIODTPlane);
  if ((soc == nullptr) || (gic == nullptr)) {
    if (soc != nullptr) { soc->release (); }
    if (gic != nullptr) { gic->release (); }
    return false;
  }
  OSData *ranges = OSDynamicCast (OSData, soc->getProperty ("ranges"));
  OSData *reg = OSDynamicCast (OSData, gic->getProperty ("reg"));
  OSData *compatible = OSDynamicCast (OSData, gic->getProperty ("compatible"));
  uint64_t bus[3];
  uint64_t regions[4];
  bool valid = (ranges != nullptr) && (ranges->getLength () == sizeof (bus)) &&
               (reg != nullptr) && (reg->getLength () == sizeof (regions)) &&
               (compatible != nullptr) && (compatible->getLength () == 11) &&
               (memcmp (compatible->getBytesNoCopy (), "arm,gic-v3", 11) == 0);
  if (valid) {
    memcpy (bus, ranges->getBytesNoCopy (), sizeof (bus));
    memcpy (regions, reg->getBytesNoCopy (), sizeof (regions));
  }
  OSData *strideProperty = OSDynamicCast (OSData, gic->getProperty ("redistributor-stride"));
  if (strideProperty != nullptr && strideProperty->getLength () == sizeof (uint64_t)) {
    memcpy (&gRedistStride, strideProperty->getBytesNoCopy (), sizeof (uint64_t));
    if (gRedistStride != 0x20000 && gRedistStride != 0x30000 && gRedistStride != 0x40000) { gRedistStride = 0; }
  }
  armcpu_gic_stride = static_cast<uint32_t> (gRedistStride);
  soc->release ();
  gic->release ();
  if (!valid || (regions[1] < 0x10000) || (regions[3] < 0x20000)) {
    return false;
  }
  for (unsigned index = 0; index < 4; index += 2) {
    if ((regions[index] < bus[0]) || (regions[index] - bus[0] > bus[2]) ||
        (regions[index + 1] > bus[2] - (regions[index] - bus[0])) ||
        (bus[1] + regions[index] - bus[0] < bus[1])) {
      return false;
    }
  }
  OSSharedPtr<IOMemoryDescriptor> distMemory (IOMemoryDescriptor::withPhysicalAddress (
      bus[1] + regions[0] - bus[0], regions[1], kIODirectionInOut), OSNoRetain);
  OSSharedPtr<IOMemoryDescriptor> rdMemory (IOMemoryDescriptor::withPhysicalAddress (
      bus[1] + regions[2] - bus[0], regions[3], kIODirectionInOut), OSNoRetain);
  if (!distMemory || !rdMemory) {
    return false;
  }
  distributor = OSSharedPtr<IOMemoryMap> (distMemory->map (kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
  redistributors = OSSharedPtr<IOMemoryMap> (rdMemory->map (kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
  if (!distributor || !redistributors) {
    return false;
  }
  dist = static_cast<uintptr_t> (distributor->getVirtualAddress ());
  if (((read32 (dist, 0xffe8) >> 4) & 15) != 3) {
    return false;
  }
  redistBase = static_cast<uintptr_t> (redistributors->getVirtualAddress ());
  redistSize = regions[3];
  gDistMap = distributor;
  gRedistMap = redistributors;
  gDist = dist;
  gFrames = redistBase;
  gFramesSize = redistSize;
  return true;
}

bool ArmCpu::initDistributor (void)
{
  uint32_t ctl = read32 (dist, 0);
  write32 (dist, 0, ctl & ~3U);
  if (!waitClear (dist, 0, 1U << 31)) { return false; }
  write32 (dist, 0, (ctl & ~3U) | 16U);
  if (!waitClear (dist, 0, 1U << 31)) { return false; }
  unsigned interrupts = ((read32 (dist, 4) & 31) + 1) * 32;
  for (unsigned id = 32; id < interrupts && id < 1020; id += 32) {
    write32 (dist, 0x180 + id / 8, 0xffffffff);
  }
  return true;
}

// Runs on the core whose redistributor is configured: the frame is selected by that core's own MPIDR affinity.
bool ArmCpu::wakeRedistributor (bool local)
{
  uintptr_t frames = redistBase;
  // local: this core finds its own frame from MPIDR. Remote: the boot CPU prepares a not-yet-started core's frame
  // from the DT affinity, so the new core never needs GIC MMIO of its own.
  if (local) { __asm__ volatile ("mrs %0, mpidr_el1" : "=r" (affinity)); }
  uint32_t target = static_cast<uint32_t> ((affinity & 0xffffff) | ((affinity >> 8) & 0xff000000));
  redist = 0;
  for (uint64_t offset = 0; offset + 0x20000 <= redistSize;) {
    armcpu_gic_typer_probe[0] = static_cast<uint32_t> (offset);
    uint64_t typer = *reinterpret_cast<volatile uint64_t *> (frames + offset + 8);
    armcpu_gic_typer_probe[1] = static_cast<uint32_t> (typer);
    if (static_cast<uint32_t> (typer >> 32) == target) {
      redist = frames + offset;
      break;
    }
    if ((typer & 16) != 0) { break; }
    offset += gRedistStride != 0 ? gRedistStride : ((typer & 2) != 0 ? 0x40000 : 0x20000);
  }
  if (redist == 0) { return false; }
  write32 (redist, 0x14, read32 (redist, 0x14) & ~2U);
  if (!waitClear (redist, 0x14, 4)) { return false; }
  uintptr_t sgi = redist + 0x10000;
  write32 (sgi, 0x180, 0xffffffff);
  write32 (sgi, 0x80, 0xffffffff);
  write32 (sgi, 0xd00, 0);
  write32 (sgi, 0x280, 0xffffffff);
  for (unsigned offset = 0x400; offset < 0x420; offset += 4) {
    write32 (sgi, offset, 0x80808080);
  }
  if (!local) { write32 (sgi, 0x100, kSgiPpiEnable); }
  __asm__ volatile ("dsb sy" ::: "memory");
  return waitClear (redist, 0, 8);
}

bool ArmCpu::prepareGic (void)
{
  if (!mapGic () || !initDistributor () || !wakeRedistributor (true)) { return false; }
  gGicShared = 1;
  return true;
}

void ArmCpu::enableGic (void)
{
  uint64_t value;
  __asm__ volatile ("mrs %0, icc_sre_el1" : "=r" (value));
  value |= 1;
  __asm__ volatile ("msr icc_sre_el1, %0\n\t isb" :: "r" (value) : "memory");
  __asm__ volatile ("mrs %0, icc_sre_el1" : "=r" (value));
  if ((value & 1) == 0) { panic ("ArmCpu: GICv3 system register interface unavailable"); }
  __asm__ volatile ("mrs %0, icc_ctlr_el1" : "=r" (value));
  value &= ~2ULL; // EOImode 0: EOIR also deactivates the interrupt.
  __asm__ volatile ("msr icc_ctlr_el1, %0" :: "r" (value) : "memory");
  value = 0xff;
  __asm__ volatile ("msr icc_pmr_el1, %0" :: "r" (value) : "memory");
  value = 0;
  __asm__ volatile ("msr icc_bpr1_el1, %0" :: "r" (value) : "memory");
  if (!secondary) { gBootAffinity = affinity & 0xff00ffffffULL; }
  if (!secondary || !gRemoteGic) {
    // ArmCpu PR #8: elevate architectural virtual timer PPI 27 priority (0x40) above IPIs (0x80) and peripheral SPIs (0xa0).
    *reinterpret_cast<volatile uint8_t *> (redist + 0x10000 + 0x400 + 27) = 0x40;
    write32 (redist + 0x10000, 0x100, kSgiPpiEnable);
    write32 (dist, 0, read32 (dist, 0) | 0x12U);
  }
  value = 1;
  __asm__ volatile ("msr icc_igrpen1_el1, %0\n\t dsb sy\n\t isb" :: "r" (value) : "memory");
  if (!secondary) {
    uint64_t pmr, ig, sre;
    __asm__ volatile ("mrs %0, icc_pmr_el1" : "=r" (pmr));
    __asm__ volatile ("mrs %0, icc_igrpen1_el1" : "=r" (ig));
    __asm__ volatile ("mrs %0, icc_sre_el1" : "=r" (sre));
    armcpu_gic_boot[0] = read32 (redist + 0x10000, 0x80);
    armcpu_gic_boot[1] = read32 (redist + 0x10000, 0x100);
    armcpu_gic_boot[2] = read32 (dist, 0);
    armcpu_gic_boot[3] = read32 (dist, 4);
    armcpu_gic_boot[4] = read32 (redist + 0x10000, 0xd00);
    armcpu_gic_boot[5] = static_cast<uint32_t> (pmr);
    armcpu_gic_boot[6] = static_cast<uint32_t> (ig);
    armcpu_gic_boot[7] = static_cast<uint32_t> (sre);
  }
  armcpu_gic_ready = 1;
}


// elden-psci-idle: XNU CPU idle via SM8750 PSCI CPU_SUSPEND retention states (c4=0x00000004, cl5=0x01000054;
// apps-pc=0x0200c354 is never requested). Promoted to kModeCluster (c4+cl5, 0 B boot-args delta) in Wave 44-Sprint 1
// with elden_psci_inhibit_cl5(+1/-1) guarding the 8 Mbps no-dma BT UART firmware download window;
// elden-psci-idle=0 disables (WFI), elden-psci-idle=1 forces c4-only.
static bool psciConduit (bool *hvc);
namespace {
constexpr uint32_t kDefaultIdleMode = psciidle::kModeCluster;
psciidle::Control gIdle;
bool gIdleHvc = false;
uint32_t gIdleLogSeconds = 30;
// File-scope BSS buffers keep every function strictly under -fwarn-stack-size=512:
// gIdleBootLine is used sequentially on the boot CPU before idleThread starts;
// gIdleSnapThen/gIdleSnapNow/gIdleThreadLine are owned exclusively by the singleton idleThread.
char gIdleBootLine[256];
char gIdleThreadLine[256];
psciidle::Snapshot gIdleSnapThen, gIdleSnapNow;

int64_t idleCall (void *, uint64_t function, uint64_t a, uint64_t b, uint64_t c)
{
  register uint64_t x0 __asm__ ("x0") = function;
  register uint64_t x1 __asm__ ("x1") = a;
  register uint64_t x2 __asm__ ("x2") = b;
  register uint64_t x3 __asm__ ("x3") = c;
  if (gIdleHvc) {
    __asm__ volatile ("hvc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3) :
                      : "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
  } else {
    __asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3) :
                      : "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
  }
  return static_cast<int64_t> (x0);
}

uint64_t idleNow (void *)
{
  uint64_t value;
  __asm__ volatile ("isb\n\tmrs %0, cntvct_el0" : "=r" (value) :: "memory");
  return value;
}

const psciidle::Io gIdleIo = {nullptr, idleCall, idleNow};

void idleLog (const char *text)
{
  kprintf ("ELDEN_PSCI_IDLE %s\n", text);
}

// XNU processor_idle hook (osfmk/arm64/cpu.c cpu_idle / cpu_idle_exit), IRQ/FIQ masked on the idle CPU.
void idleNotify (cpu_id_t, boolean_t enter, uint64_t *)
{
  if (!psciidle::running (&gIdle)) { return; }
  uint64_t mpidr;
  __asm__ volatile ("mrs %0, mpidr_el1" : "=r" (mpidr));
  if (!enter) {
    psciidle::exitIdle (&gIdle, mpidr, idleNow (nullptr));
    return;
  }
  uint64_t ctl, cval;
  __asm__ volatile ("mrs %0, cntv_ctl_el0\n\tmrs %1, cntv_cval_el0" : "=r" (ctl), "=r" (cval));
  psciidle::enterIdle (&gIdle, gIdleIo, mpidr, ctl, cval, idleNow (nullptr));
}

void idleNoteCpu (uint32_t logical, uint64_t mpidr)
{
  psciidle::noteCpu (&gIdle, logical, mpidr);
}

processor_idle_t idleConfigure (bool skipGic)
{
  unsigned mode = kDefaultIdleMode, c4Us = 0, clUs = 0, logSeconds = 30, screenOnCl5 = 0;
  PE_parse_boot_argn ("elden-psci-idle", &mode, sizeof (mode));
  if (mode == psciidle::kModeOff) { return nullptr; }
  PE_parse_boot_argn ("elden-psci-idle-c4-us", &c4Us, sizeof (c4Us));
  PE_parse_boot_argn ("elden-psci-idle-cl-us", &clUs, sizeof (clUs));
  PE_parse_boot_argn ("elden-psci-idle-log", &logSeconds, sizeof (logSeconds));
  PE_parse_boot_argn ("elden-psci-screenon-cl5", &screenOnCl5, sizeof (screenOnCl5));
  gIdleLogSeconds = logSeconds > 3600 ? 3600 : logSeconds;
  uint64_t hz;
  __asm__ volatile ("mrs %0, cntfrq_el0" : "=r" (hz));
  if (skipGic || !psciidle::configure (&gIdle, mode, hz, c4Us, clUs, screenOnCl5 != 0)) {
    gIdle.mode = psciidle::kModeOff;
    armcpu_idle_state = 3;
    idleLog (skipGic ? "idle: off: armcpu-skip-gic" : "idle: off: elden-psci-idle must be 0, 1, or 2");
    return nullptr;
  }
  return &idleNotify;
}

processor_idle_t idleHook (void)
{
  return gIdle.mode != psciidle::kModeOff ? &idleNotify : nullptr;
}

void idleOff (void)
{
  psciidle::Text t = psciidle::text (gIdleBootLine, sizeof (gIdleBootLine));
  psciidle::put (&t, "idle: off: ");
  psciidle::put (&t, gIdle.reason != nullptr ? gIdle.reason : "c4 not usable");
  idleLog (gIdleBootLine);
  armcpu_idle_state = 3;
}

__attribute__((noinline)) bool idleSelfTest (unsigned state, uint32_t us)
{
  if (state >= psciidle::kStates || psciidle::kState[state].param == psciidle::kAppsPcParam) { return false; }
  psciidle::Text t = psciidle::text (gIdleBootLine, sizeof (gIdleBootLine));
  psciidle::put (&t, "idle: self-test ");
  psciidle::put (&t, psciidle::kState[state].name);
  psciidle::put (&t, ' ');
  psciidle::putHex (&t, psciidle::kState[state].param);
  psciidle::put (&t, " with the timer in ");
  psciidle::putDec (&t, us);
  psciidle::put (&t, " us");
  idleLog (gIdleBootLine);
  const boolean_t enabled = ml_set_interrupts_enabled (FALSE);
  uint64_t ctl, cval;
  __asm__ volatile ("mrs %0, cntv_ctl_el0\n\tmrs %1, cntv_cval_el0" : "=r" (ctl), "=r" (cval));
  const uint64_t start = idleNow (nullptr);
  uint64_t deadline = start + psciidle::ticks (gIdle.hz, us);
  if ((ctl & 3) == 1 && cval < deadline) { deadline = cval; }
  const uint64_t on = 1;
  __asm__ volatile ("msr cntv_cval_el0, %0\n\tmsr cntv_ctl_el0, %1\n\tisb" :: "r" (deadline), "r" (on) : "memory");
  const int32_t rc = psciidle::result32 (idleCall (nullptr, psciidle::kCpuSuspend64, psciidle::kState[state].param, 0, 0));
  const uint64_t end = idleNow (nullptr);
  __asm__ volatile ("msr cntv_cval_el0, %0\n\tmsr cntv_ctl_el0, %1\n\tisb" :: "r" (cval), "r" (ctl) : "memory");
  ml_set_interrupts_enabled (enabled);
  const bool ok = psciidle::selfTest (&gIdle, state, rc, start, deadline, end);
  psciidle::selfTestLine (&gIdle, state, gIdleBootLine, sizeof (gIdleBootLine));
  idleLog (gIdleBootLine);
  return ok;
}

void idleThread (void *, wait_result_t)
{
  thread_set_thread_name (current_thread (), "elden-psci-idle");
  psciidle::snapshot (&gIdle, &gIdleIo, idleNow (nullptr), &gIdleSnapThen);
  for (;;) {
    IOSleep (gIdleLogSeconds * 1000);
    psciidle::snapshot (&gIdle, &gIdleIo, idleNow (nullptr), &gIdleSnapNow);
    psciidle::periodLine (&gIdle, &gIdleSnapThen, &gIdleSnapNow, gIdleThreadLine, sizeof (gIdleThreadLine));
    idleLog (gIdleThreadLine);
    gIdleSnapThen = gIdleSnapNow;
    if (!psciidle::running (&gIdle)) { armcpu_idle_state = 3; break; }
  }
  thread_terminate (current_thread ());
}

void idleStart (void)
{
  if (gIdle.mode == psciidle::kModeOff) { return; }
  armcpu_idle_state = 1;
  bool hvc = false;
  if (!psciConduit (&hvc)) {
    psciidle::fail (&gIdle, "no /psci method");
    idleOff ();
    return;
  }
  gIdleHvc = hvc;
  idleLog (hvc ? "idle: probing PSCI over HVC" : "idle: probing PSCI over SMC");
  unsigned appsPcMode = 0;
  PE_parse_boot_argn ("elden-l3-apps-pc", &appsPcMode, sizeof (appsPcMode));
  const bool probed = psciidle::probe (&gIdle, gIdleIo, appsPcMode != 0u);
  psciidle::factsLine (&gIdle, gIdleBootLine, sizeof (gIdleBootLine));
  idleLog (gIdleBootLine);
  if (!probed) { idleOff (); return; }
  if (!idleSelfTest (psciidle::kC4, 2000)) { idleOff (); return; }
  if (psciidle::usable (&gIdle, psciidle::kCl5)) { idleSelfTest (psciidle::kCl5, 12000); }
  if (!psciidle::start (&gIdle)) { idleOff (); return; }
  armcpu_idle_state = 2;
  psciidle::configLine (&gIdle, gIdleBootLine, sizeof (gIdleBootLine));
  idleLog (gIdleBootLine);
  if (gIdleLogSeconds == 0) { return; }
  thread_t thread;
  if (kernel_thread_start (&idleThread, nullptr, &thread) != KERN_SUCCESS) { idleLog ("idle: no log thread"); return; }
  thread_deallocate (thread);
}

// Wave 47 Pack #28: Phase L3-0 TZ-safe read-only probe (deferred post-CDC, 0 MMIO writes,
// 0 raw EL1 LLCC MMIO). Split sub-modes: elden-l3-probe=1 (AOP 0x0c3f0048), =2 (AOP+DRV2),
// =3 (DRV2 0x16520000). Both flags default to 0 (+0 B boot-args). Never touches kDefaultIdleMode
// or calls PSCI apps-pc (0x0200c354).
struct L3MmioWindow {
  OSSharedPtr<IOMemoryDescriptor> desc;
  OSSharedPtr<IOMemoryMap> map;
  uintptr_t va;
  uint32_t size;
  bool writable;

  bool open (uint64_t phys, uint32_t bytes, IODirection dir)
  {
    va = 0;
    size = 0;
    writable = (dir == kIODirectionInOut) || (dir == kIODirectionOut);
    desc = OSSharedPtr<IOMemoryDescriptor> (
        IOMemoryDescriptor::withPhysicalAddress (static_cast<IOPhysicalAddress> (phys), bytes, dir), OSNoRetain);
    if (!desc) { return false; }
    map = OSSharedPtr<IOMemoryMap> (desc->map (kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
    if (!map) {
      desc.reset ();
      return false;
    }
    va = static_cast<uintptr_t> (map->getVirtualAddress ());
    size = bytes;
    return va != 0;
  }

  uint32_t rd32 (uint32_t off) const
  {
    return *reinterpret_cast<const volatile uint32_t *> (va + off);
  }

  void wr32 (uint32_t off, uint32_t val) const
  {
    if (!writable || (va == 0) || (off + sizeof (uint32_t) > size)) { return; }
    *reinterpret_cast<volatile uint32_t *> (va + off) = val;
  }
};

__attribute__ ((noinline))
static void l3ProbeDrv2ReadOnly (void)
{
  L3MmioWindow win = {};
  if (!win.open (eldenl3::kDrv2Base, eldenl3::kDrv2MapSize, kIODirectionIn)) {
    kprintf ("ELDEN_L3_PROBE drv2 ok=0 map_fail\n");
    return;
  }
  const uint32_t id = win.rd32 (eldenl3::kDrv2RscId);
  const uint32_t solver = win.rd32 (eldenl3::kDrv2SolverCfg);
  const uint32_t cfg = win.rd32 (eldenl3::kDrv2PrntChldCfg);
  const uint32_t irqEn = win.rd32 (eldenl3::kDrv2IrqEnable);
  const uint32_t irqSt = win.rd32 (eldenl3::kDrv2IrqStatus);
  kprintf ("ELDEN_L3_PROBE drv2 ok=1 id=0x%08x(v%u.%u) solver=0x%08x(hw=%u) "
           "cfg=0x%08x(tcs=%u,ncmd=%u) irq_en=0x%08x irq_st=0x%08x\n",
           id, (id >> 16) & 0xffu, (id >> 8) & 0xffu,
           solver, (solver >> 24) & 1u,
           cfg, (cfg >> 12) & 0x3fu, (cfg >> 27) & 0x1fu,
           irqEn, irqSt);
  for (uint32_t t = 0; t < eldenl3::kDrv2ProbeTcsCount; ++t) {
    const uint32_t base = eldenl3::kDrv2TcsBase + t * eldenl3::kDrv2TcsStride;
    kprintf ("ELDEN_L3_PROBE drv2 tcs%u ctl=0x%08x st=0x%08x en=0x%08x\n",
             t, win.rd32 (base + eldenl3::kDrv2TcsControl),
             win.rd32 (base + eldenl3::kDrv2TcsStatus),
             win.rd32 (base + eldenl3::kDrv2TcsCmdEnable));
  }
}

__attribute__ ((noinline))
static void l3ProbeAopReadOnly (void)
{
  L3MmioWindow win = {};
  if (!win.open (eldenl3::kAopSramBase, eldenl3::kAopMapSize, kIODirectionIn)) {
    kprintf ("ELDEN_L3_PROBE aop ok=0 map_fail\n");
    return;
  }
  for (uint32_t i = 0; i < eldenl3::kAopRecordCount; ++i) {
    const uint32_t off = eldenl3::kAopStatsOffset + i * eldenl3::kAopRecordStride;
    const uint32_t st = win.rd32 (off + 0x00u);
    const uint32_t cnt = win.rd32 (off + 0x04u);
    const uint64_t ent = static_cast<uint64_t> (win.rd32 (off + 0x08u)) |
                         (static_cast<uint64_t> (win.rd32 (off + 0x0cu)) << 32);
    const uint64_t ext = static_cast<uint64_t> (win.rd32 (off + 0x10u)) |
                         (static_cast<uint64_t> (win.rd32 (off + 0x14u)) << 32);
    const uint64_t acc = static_cast<uint64_t> (win.rd32 (off + 0x18u)) |
                         (static_cast<uint64_t> (win.rd32 (off + 0x1cu)) << 32);
    kprintf ("ELDEN_L3_PROBE aop[%u] type=%c%c%c%c(0x%08x) cnt=%u ent=0x%llx ext=0x%llx acc=0x%llx\n",
             i,
             eldenl3::sanitizeAscii (static_cast<uint8_t> (st & 0xffu)),
             eldenl3::sanitizeAscii (static_cast<uint8_t> ((st >> 8) & 0xffu)),
             eldenl3::sanitizeAscii (static_cast<uint8_t> ((st >> 16) & 0xffu)),
             eldenl3::sanitizeAscii (static_cast<uint8_t> ((st >> 24) & 0xffu)),
             st, cnt,
             static_cast<unsigned long long> (ent),
             static_cast<unsigned long long> (ext),
             static_cast<unsigned long long> (acc));
  }
}

static uint32_t gL3ProbeMode = 0u;
static uint32_t gL3LlccRequested = 0u;

__attribute__ ((noinline))
static void l3ProbeThread (void *, wait_result_t)
{
  thread_set_thread_name (current_thread (), "elden-l3-probe");
  uint32_t waitedMs = 0u;
  bool cdcReady = false;
  if (elden_recovery_rpc_ready != nullptr) {
    while (waitedMs < eldenl3::kProbeWaitMaxMs) {
      if (elden_recovery_rpc_ready () != 0) {
        cdcReady = true;
        break;
      }
      IOSleep (eldenl3::kProbeWaitStepMs);
      waitedMs += eldenl3::kProbeWaitStepMs;
    }
    if (cdcReady) {
      IOSleep (eldenl3::kProbePostCdcSettleMs);
      waitedMs += eldenl3::kProbePostCdcSettleMs;
    }
  } else {
    IOSleep (eldenl3::kProbeFallbackDelayMs);
    waitedMs = eldenl3::kProbeFallbackDelayMs;
  }
  const uint32_t mode = gL3ProbeMode;
  const bool wantAop = eldenl3::probeWantsAop (mode);
  const bool wantDrv2 = eldenl3::probeWantsDrv2 (mode);
  kprintf ("ELDEN_L3_PROBE start mode=%u(%s) cdc_ready=%u waited_ms=%u llcc_raw_mmio=disabled\n",
           mode, eldenl3::probeModeName (mode), cdcReady ? 1u : 0u, waitedMs);
  if (wantAop) {
    l3ProbeAopReadOnly ();
  }
  if (wantDrv2) {
    l3ProbeDrv2ReadOnly ();
  }
  if (gL3LlccRequested != 0u) {
    armcpu_l3_llcc_state = 3u;
    armcpu_l3_llcc_blocked = 1u;
    kprintf ("ELDEN_L3_LLCC outcome=refused_tz_xpu writes=0 llcc_blocked=1 "
             "reason=tb322fc_retail_el1_mmio_blocked\n");
  }
  kprintf ("ELDEN_L3_PROBE done mode=%u aop=%u drv2=%u llcc_mmio=0\n",
           mode, wantAop ? 1u : 0u, wantDrv2 ? 1u : 0u);
  armcpu_l3_probe_state = 2u;
}

__attribute__ ((noinline))
static void l3ProbeAndLlccStart (void)
{
  unsigned probeFlag = 0, llccFlag = 0;
  PE_parse_boot_argn ("elden-l3-probe", &probeFlag, sizeof (probeFlag));
  PE_parse_boot_argn ("elden-l3-llcc", &llccFlag, sizeof (llccFlag));
  if ((probeFlag == 0u) && (llccFlag == 0u)) { return; }
  gL3ProbeMode = probeFlag;
  gL3LlccRequested = (llccFlag != 0u) ? 1u : 0u;
  armcpu_l3_probe_state = 1u;
  thread_t thread = nullptr;
  if (kernel_thread_start (&l3ProbeThread, nullptr, &thread) != KERN_SUCCESS) {
    armcpu_l3_probe_state = 3u;
    kprintf ("ELDEN_L3_PROBE deferred_thread_failed mode=%u\n", gL3ProbeMode);
    return;
  }
  thread_deallocate (thread);
}

// Wave 47 Pack #37: Phase L3-B Empty-Set DRV2 SLEEP/WAKE TCS + timed s2idle + apps-pc (0x0200c354).
// 7-Gate TZ-Safe (0 raw EL1 LLCC MMIO; never depends on elden-l3-llcc=1) + 64 B AOP stride.
// Strictly default OFF (elden-l3-apps-pc=0, +0 B boot-args). Does NOT alter ADT sleep-disabled=1,
// kDefaultIdleMode, UCSI, PMIC, or DDR/CX/MX active votes (100% DPU Video Mode safe).
// All large POD structs are static singleton globals (0 C++ constructors -> 0 __mod_init_func; stack <= 128 B).
static eldenl3::AopSnapshot gL3bAopBefore, gL3bAopAfter;
static eldenl3::L3bFlushResult gL3bFlushPre, gL3bFlushPost;
static uint32_t gL3bSec = 30u, gL3bCycles = 3u, gL3bDelaySec = 60u, gL3bWdtTest = 0u;

struct L3bDrv2Ctx {
  const L3MmioWindow *win;
  uint64_t pauseTicks;
};

static uint32_t l3bDrv2Read (void *ctxPtr, uint32_t off)
{
  return static_cast<const L3bDrv2Ctx *> (ctxPtr)->win->rd32 (off);
}

static void l3bDrv2Write (void *ctxPtr, uint32_t off, uint32_t val)
{
  static_cast<const L3bDrv2Ctx *> (ctxPtr)->win->wr32 (off, val);
  __asm__ volatile ("dsb sy" ::: "memory");
}

static void l3bDrv2Pause (void *ctxPtr)
{
  const uint64_t ticks = static_cast<const L3bDrv2Ctx *> (ctxPtr)->pauseTicks;
  const uint64_t until = idleNow (nullptr) + ticks;
  while (idleNow (nullptr) < until) {
  }
}

__attribute__ ((noinline))
static void l3bReadAopSnapshot (eldenl3::AopSnapshot *out)
{
  *out = {};
  L3MmioWindow win = {};
  if (!win.open (eldenl3::kAopSramBase, eldenl3::kAopMapSize, kIODirectionIn)) { return; }
  for (uint32_t i = 0; i < eldenl3::kAopRecordCount; ++i) {
    const uint32_t off = eldenl3::kAopStatsOffset + i * eldenl3::kAopRecordStride;
    eldenl3::AopStatRecord &rec = out->rec[i];
    rec.statType = win.rd32 (off + 0x00u);
    rec.count = win.rd32 (off + 0x04u);
    rec.lastEntered = static_cast<uint64_t> (win.rd32 (off + 0x08u)) |
                      (static_cast<uint64_t> (win.rd32 (off + 0x0cu)) << 32);
    rec.lastExited = static_cast<uint64_t> (win.rd32 (off + 0x10u)) |
                     (static_cast<uint64_t> (win.rd32 (off + 0x14u)) << 32);
    rec.accumulated = static_cast<uint64_t> (win.rd32 (off + 0x18u)) |
                      (static_cast<uint64_t> (win.rd32 (off + 0x1cu)) << 32);
  }
  out->ok = true;
}

static int32_t l3bGpiDmaCount (void)
{
  int32_t total = __atomic_load_n (&armcpu_l3_gpi_dma_active, __ATOMIC_ACQUIRE);
  if (&elden_gpi_dma_active != nullptr) {
    total += static_cast<int32_t> (__atomic_load_n (&elden_gpi_dma_active, __ATOMIC_ACQUIRE));
  }
  return total;
}

__attribute__ ((noinline))
static void l3bLogAopDelta (uint32_t cycleIdx)
{
  if (!gL3bAopBefore.ok || !gL3bAopAfter.ok) {
    kprintf ("ELDEN_L3B_AOP cycle=%u ok=0\n", cycleIdx);
    return;
  }
  for (uint32_t i = 0; i < eldenl3::kAopRecordCount; ++i) {
    const eldenl3::AopStatRecord &b = gL3bAopBefore.rec[i];
    const eldenl3::AopStatRecord &a = gL3bAopAfter.rec[i];
    const eldenl3::AopDelta d = eldenl3::computeAopDelta (b, a);
    kprintf ("ELDEN_L3B_AOP cycle=%u idx=%u type=%c%c%c%c cnt=%u->%u(+%u) dticks=%llu dus=%llu\n",
             cycleIdx, i,
             eldenl3::sanitizeAscii (static_cast<uint8_t> (d.statType & 0xffu)),
             eldenl3::sanitizeAscii (static_cast<uint8_t> ((d.statType >> 8) & 0xffu)),
             eldenl3::sanitizeAscii (static_cast<uint8_t> ((d.statType >> 16) & 0xffu)),
             eldenl3::sanitizeAscii (static_cast<uint8_t> ((d.statType >> 24) & 0xffu)),
             b.count, a.count, d.dCount,
             static_cast<unsigned long long> (d.dAccumTicks),
             static_cast<unsigned long long> (d.dAccumUs));
  }
}

__attribute__ ((noinline))
static void l3bRunSingleCycle (uint32_t cycleIdx)
{
  // Pre-map DRV2 MMIO BEFORE masking IRQs (zero memory allocations in Freeze state; 0 raw EL1 LLCC MMIO).
  L3MmioWindow drv2Win = {};
  const bool drv2Mapped = drv2Win.open (eldenl3::kDrv2Base, eldenl3::kDrv2MapSize, kIODirectionInOut);

  l3bReadAopSnapshot (&gL3bAopBefore);

  const uint64_t hz = (gIdle.hz != 0ull) ? gIdle.hz : 19200000ull;
  const uint64_t pauseTicks = (hz >= 1000000ull) ? (hz / 1000000ull) : 1ull;
  L3bDrv2Ctx drv2Ctx = {&drv2Win, pauseTicks};
  const eldenl3::Drv2Io drv2Io = {&drv2Ctx, l3bDrv2Read, l3bDrv2Write, l3bDrv2Pause};

  uint64_t asked = 0, entered = 0, denied = 0, rejected = 0, cl5Fb = 0, appsTicks = 0;
  bool disarmOk = true;

  const boolean_t irqPrev = ml_set_interrupts_enabled (FALSE);

  eldenl3::L3bGateInput gate = {};
  gate.mode = __atomic_load_n (&armcpu_l3b_mode, __ATOMIC_ACQUIRE);
  gate.stale = (__atomic_load_n (&armcpu_l3b_stale, __ATOMIC_ACQUIRE) != 0u);
  gate.psciOk = gIdle.facts.probed && (gIdle.facts.suspend >= 0);
  gate.osiActive = psciidle::osiReady (&gIdle);
  gate.drv2Mapped = drv2Mapped;
  gate.gpiDmaActive = l3bGpiDmaCount ();
  gate.cl5Inhibit = psciidle::cl5InhibitCount (&gIdle);
  gate.screenOff = psciidle::screenOff ();

  const eldenl3::L3bGateReason preReason = eldenl3::prepareEmptyDrv2Sets (gate, drv2Io, &gL3bFlushPre);
  if (preReason != eldenl3::kL3bOk) {
    ml_set_interrupts_enabled (irqPrev);
    kprintf ("ELDEN_L3B_GATE cycle=%u refused=%s(code=%u) osi=%u llcc_mmio=0 drv2=%u "
             "solver=0x%08x busy=0x%x amc=0x%x foreign=0x%x gpi=%d inh=%d scr_off=%u\n",
             cycleIdx, eldenl3::l3bGateName (preReason), static_cast<unsigned> (preReason),
             gate.osiActive ? 1u : 0u, gate.drv2Mapped ? 1u : 0u,
             gL3bFlushPre.solverCfg, gL3bFlushPre.busyMask, gL3bFlushPre.amcMask, gL3bFlushPre.foreignMask,
             gate.gpiDmaActive, gate.cl5Inhibit, gate.screenOff ? 1u : 0u);
    return;
  }

  // Save virtual timer state (same pattern as idleSelfTest), run bounded 1 s slices up to gL3bSec.
  uint64_t savedCtl = 0, savedCval = 0;
  __asm__ volatile ("mrs %0, cntv_ctl_el0\n\tmrs %1, cntv_cval_el0" : "=r" (savedCtl), "=r" (savedCval));
  const uint64_t startTicks = idleNow (nullptr);
  const uint64_t endTicks = startTicks + static_cast<uint64_t> (gL3bSec) * hz;
  const uint64_t sliceTicks = hz;
  const uint64_t wdtPeriod = 5ull * hz;
  uint64_t lastPet = startTicks;
  uint32_t failRun = 0;

  while (idleNow (nullptr) < endTicks) {
    const uint64_t now = idleNow (nullptr);
    if ((now - lastPet) >= wdtPeriod) {
      if ((gL3bWdtTest == 0u) || (gL3bWdtTest != cycleIdx)) {
        (void) idleCall (nullptr, eldenl3::kGunyahVdogPet, 0, 0, 0);
      }
      lastPet = now;
    }
    uint64_t nextWake = now + sliceTicks;
    if (nextWake > endTicks) { nextWake = endTicks; }
    const uint64_t timerOn = 1ull;
    __asm__ volatile ("msr cntv_cval_el0, %0\n\tmsr cntv_ctl_el0, %1\n\tisb" :: "r" (nextWake), "r" (timerOn) : "memory");

    const bool liveOk = (l3bGpiDmaCount () == 0) &&
                        (psciidle::cl5InhibitCount (&gIdle) <= 0) &&
                        psciidle::screenOff () &&
                        (failRun < eldenl3::kAppsPcFailLimit);
    if (liveOk) {
      asked++;
      const uint64_t t0 = idleNow (nullptr);
      const int32_t rc = psciidle::result32 (idleCall (nullptr, psciidle::kCpuSuspend64, eldenl3::kAppsPcPowerState, 0, 0));
      const uint64_t t1 = idleNow (nullptr);
      if (rc == psciidle::kSuccess) {
        entered++;
        failRun = 0;
        if (t1 >= t0) { appsTicks += (t1 - t0); }
      } else if (rc == psciidle::kDenied) {
        denied++;
        failRun++;
      } else {
        rejected++;
        failRun++;
      }
    } else {
      cl5Fb++;
      (void) idleCall (nullptr, psciidle::kCpuSuspend64, psciidle::kState[psciidle::kCl5].param, 0, 0);
    }
  }

  __asm__ volatile ("msr cntv_cval_el0, %0\n\tmsr cntv_ctl_el0, %1\n\tisb" :: "r" (savedCval), "r" (savedCtl) : "memory");

  // Immediately disarm TCS 3..6 CMD_ENABLE = 0 while STILL in IRQ-masked Freeze state.
  gL3bFlushPost = {};
  disarmOk = eldenl3::disarmDrv2SleepWake (drv2Io, &gL3bFlushPost);
  if (!disarmOk) {
    __atomic_store_n (&armcpu_l3b_stale, 1u, __ATOMIC_RELEASE);
  }

  ml_set_interrupts_enabled (irqPrev);

  __atomic_add_fetch (&armcpu_l3b_cycles, 1u, __ATOMIC_ACQ_REL);
  l3bReadAopSnapshot (&gL3bAopAfter);

  kprintf ("ELDEN_L3B_S2IDLE cycle=%u/%u sec=%u asked=%llu entered=%llu denied=%llu rejected=%llu "
           "cl5_fb=%llu ticks=%llu disarm_ok=%u stale=%u llcc_mmio=0\n",
           cycleIdx, gL3bCycles, gL3bSec,
           static_cast<unsigned long long> (asked),
           static_cast<unsigned long long> (entered),
           static_cast<unsigned long long> (denied),
           static_cast<unsigned long long> (rejected),
           static_cast<unsigned long long> (cl5Fb),
           static_cast<unsigned long long> (appsTicks),
           disarmOk ? 1u : 0u,
           __atomic_load_n (&armcpu_l3b_stale, __ATOMIC_ACQUIRE));
  l3bLogAopDelta (cycleIdx);
}

static void l3bS2idleThread (void *, wait_result_t)
{
  thread_set_thread_name (current_thread (), "elden-l3b-s2idle");
  IOSleep (gL3bDelaySec * 1000u);
  for (uint32_t c = 1u; c <= gL3bCycles; ++c) {
    if (__atomic_load_n (&armcpu_l3b_stale, __ATOMIC_ACQUIRE) != 0u) {
      kprintf ("ELDEN_L3B_S2IDLE cycle=%u skipped=stale_disarm\n", c);
      break;
    }
    uint32_t waited = 0;
    while (!psciidle::screenOff () && waited < 60u) {
      IOSleep (1000u);
      waited++;
    }
    l3bRunSingleCycle (c);
    IOSleep (5000u);
  }
  thread_terminate (current_thread ());
}

__attribute__ ((noinline))
static void l3bAppsPcStart (void)
{
  unsigned mode = 0, sec = 30u, cycles = 3u, delaySec = 60u, wdtTest = 0u;
  PE_parse_boot_argn ("elden-l3-apps-pc", &mode, sizeof (mode));
  if (mode == 0u) { return; }
  PE_parse_boot_argn ("elden-l3-s2idle-sec", &sec, sizeof (sec));
  PE_parse_boot_argn ("elden-l3-s2idle-cycles", &cycles, sizeof (cycles));
  PE_parse_boot_argn ("elden-l3-s2idle-delay", &delaySec, sizeof (delaySec));
  PE_parse_boot_argn ("elden-l3-wdt-test", &wdtTest, sizeof (wdtTest));
  if (sec < 5u) { sec = 5u; } else if (sec > 120u) { sec = 120u; }
  if (cycles < 1u) { cycles = 1u; } else if (cycles > 5u) { cycles = 5u; }
  if (delaySec < 15u) { delaySec = 15u; } else if (delaySec > 180u) { delaySec = 180u; }
  gL3bSec = sec;
  gL3bCycles = cycles;
  gL3bDelaySec = delaySec;
  gL3bWdtTest = wdtTest;
  __atomic_store_n (&armcpu_l3b_mode, mode, __ATOMIC_RELEASE);
  kprintf ("ELDEN_L3B_INIT mode=%u sec=%u cycles=%u delay=%u wdt_test=%u osi=%u llcc_mmio=0\n",
           mode, gL3bSec, gL3bCycles, gL3bDelaySec, gL3bWdtTest, psciidle::osiReady (&gIdle) ? 1u : 0u);
  thread_t thread;
  if (kernel_thread_start (&l3bS2idleThread, nullptr, &thread) != KERN_SUCCESS) {
    kprintf ("ELDEN_L3B_INIT thread_start_failed\n");
    return;
  }
  thread_deallocate (thread);
}
}  // namespace

extern "C" void elden_psci_inhibit_cl5 (int delta)
{
  psciidle::inhibitCl5 (&gIdle, static_cast<int32_t> (delta));
}

extern "C" void elden_l3_gpi_dma_inhibit (int delta)
{
  if (delta > 0) {
    __atomic_add_fetch (&armcpu_l3_gpi_dma_active, static_cast<int32_t> (delta), __ATOMIC_ACQ_REL);
  } else if (delta < 0) {
    int32_t cur = __atomic_load_n (&armcpu_l3_gpi_dma_active, __ATOMIC_ACQUIRE);
    while (cur > 0) {
      int32_t next = cur + static_cast<int32_t> (delta);
      if (next < 0) { next = 0; }
      if (__atomic_compare_exchange_n (&armcpu_l3_gpi_dma_active, &cur, next, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) { break; }
    }
  }
}

bool ArmCpu::start (IOService *provider)
{
  unsigned skip = 0;
  PE_parse_boot_argn ("armcpu-skip-gic", &skip, sizeof (skip));
  skipGic = skip != 0;
  unsigned selfIpi = 0;
  PE_parse_boot_argn ("armcpu-self-ipi", &selfIpi, sizeof (selfIpi));
  gSelfIpi = selfIpi == 1;
  unsigned spiIpi = 0;
  PE_parse_boot_argn ("armcpu-spi-ipi", &spiIpi, sizeof (spiIpi));
  gSpiIpi = spiIpi == 1;
  unsigned diagnostic = 0;
  PE_parse_boot_argn("armcpu-diagnostics", &diagnostic, sizeof(diagnostic));
  diagnosePower=diagnostic==1;
  uint32_t physical;
  OSData *reg = OSDynamicCast (OSData, provider->getProperty ("reg"));
  memcpy (&physical, reg->getBytesNoCopy (), sizeof (physical));
  logicalId = static_cast<uint32_t> (ml_get_cpu_number (physical));
  secondary = logicalId != static_cast<uint32_t> (ml_get_boot_cpu_number ());
  idleNoteCpu (logicalId, physical);
  if (secondary) {
    if (!IOCPU::start (provider)) { return false; }
    armcpu_smp_step[logicalId] = 1;
    affinity = physical;
    armcpu_smp_mpidr[logicalId] = physical;
    cpuName = OSSymbol::withCStringNoCopy ("ARM architectural secondary CPU");
    if (cpuName == nullptr) { return false; }
    retain ();
    __atomic_store_n (&gPending[logicalId], this, __ATOMIC_RELEASE);
    if (__atomic_load_n(&gBootRegistered, __ATOMIC_ACQUIRE) != 0) { drainPending (); }
    return true;
  } else {
    uint64_t bootMpidr;
    __asm__ volatile ("mrs %0, mpidr_el1" : "=r" (bootMpidr));
    armcpu_boot_mpidr = static_cast<uint32_t> (bootMpidr);
    if ((!skipGic && !prepareGic ()) || !IOCPU::start (provider)) { return false; }
  }
  cpuName = OSSymbol::withCStringNoCopy ("ARM architectural boot CPU");
  if (cpuName == nullptr) { return false; }
  ml_processor_info_t info = {};
  info.cpu_id = this;
  info.phys_id = physical;
  info.log_id = logicalId;
  info.cluster_id = static_cast<uint32_t> (ml_get_cluster_number (physical));
  info.cluster_type = ml_get_boot_cluster_type ();
  info.processor_idle = idleConfigure (skipGic);
  perfmon_interrupt_handler_func pmi = nullptr;
  kern_return_t status = ml_processor_register (&info, &machProcessor, &ipi_handler, &pmi);
  if (status != KERN_SUCCESS) { panic ("ArmCpu: CPU %u registration failed: %d", logicalId, status); }
  setCPUNumber (info.log_id);
  armcpu_registered = 1;
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
  __atomic_store_n(&gEldenRegistered[logicalId],this,__ATOMIC_RELEASE);
#endif
  unsigned smp = 0;
  PE_parse_boot_argn ("sheng-smp", &smp, sizeof (smp));
  gSmpWanted = smp != 0;
  unsigned remote = 0;
  PE_parse_boot_argn ("sheng-smp-gic", &remote, sizeof (remote));
  gRemoteGic = remote != 0;
  armcpu_smp_requested = gSmpWanted ? 1 : 0;
  unsigned cpuCount = static_cast<unsigned> (ml_get_max_cpu_number ()) + 1;
  controller = new IOCPUInterruptController;
  if ((controller == nullptr) || (controller->initCPUInterruptController (cpuCount, 1) != kIOReturnSuccess)) {
    panic ("ArmCpu: CPU interrupt controller allocation failed");
  }
  controller->registerCPUInterruptController ();
  controller->enableCPUInterrupt (this);
  if (controller->registerInterrupt (provider, logicalId, this, &ArmCpu::dispatch, nullptr) != kIOReturnSuccess) {
    panic ("ArmCpu: CPU IRQ action registration failed");
  }
  gController = controller;
  initCPU (true);
  idleStart ();
  l3ProbeAndLlccStart ();
  l3bAppsPcStart ();
  registerService ();
  __atomic_store_n (&gBootRegistered, 1U, __ATOMIC_RELEASE);
  drainPending ();
  return true;
}

void ArmCpu::drainPending (void)
{
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
  if (__atomic_load_n(&gBootRegistered, __ATOMIC_ACQUIRE) == 0 ||
      __atomic_load_n(&gEldenSmpReleased, __ATOMIC_ACQUIRE) == 0 ||
      !elden_smp_recovery_ready || !elden_smp_recovery_ready()) { return; }
#endif

  for (unsigned id = 1; id < ARMCPU_SMP_SLOTS; id++) {
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
    // Recheck between registrations. A lost lease never consumes pending work.
    if (!elden_smp_recovery_ready()) { return; }
#endif
    ArmCpu *cpu = __atomic_exchange_n (&gPending[id], static_cast<ArmCpu *> (nullptr), __ATOMIC_ACQ_REL);
    if (cpu != nullptr) { cpu->finishSecondary (); }
  }
}


// Return values: 0 release accepted, -1 not opted in/boot not ready,
// -2 recovery evidence unavailable, -3 this build has no deferred path.
int ArmCpu::releaseSecondaries(void)
{
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
  if (__atomic_load_n(&gBootRegistered, __ATOMIC_ACQUIRE) == 0 || !gSmpWanted) { return -1; }
  if (!elden_smp_recovery_ready || !elden_smp_recovery_ready()) { return -2; }
  __atomic_store_n(&gEldenSmpReleased, 1U, __ATOMIC_RELEASE);
  drainPending();
  return 0;
#else
  return -3;
#endif
}

extern "C" int elden_armcpu_release_secondaries(void)
{
  return ArmCpu::releaseSecondaries();
}

bool ArmCpu::finishSecondary (void)
{
  dist = gDist;
  redistBase = gFrames;
  redistSize = gFramesSize;
  if (gRemoteGic && !wakeRedistributor (false)) { armcpu_smp_fail[logicalId] = 3; return false; }
  ml_processor_info_t info = {};
  info.cpu_id = this;
  info.phys_id = static_cast<uint32_t> (affinity);
  info.log_id = logicalId;
  info.cluster_id = static_cast<uint32_t> (ml_get_cluster_number (static_cast<uint32_t> (affinity)));
  info.cluster_type = ml_get_boot_cluster_type ();
  info.processor_idle = idleHook ();
  perfmon_interrupt_handler_func pmi = nullptr;
  kern_return_t status = ml_processor_register (&info, &machProcessor, &ipi_handler, &pmi);
  if (status != KERN_SUCCESS) { armcpu_smp_fail[logicalId] = 4; return false; }
  setCPUNumber (info.log_id);
  armcpu_smp_step[logicalId] = 2;
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
  __atomic_store_n(&gEldenRegistered[logicalId],this,__ATOMIC_RELEASE);
#endif
  setCPUState (kIOCPUStateUninitalized);
  registerService ();
  startSecondary ();
  return true;
}


// Use the registered native processor and the existing signalCPU implementation.
// No new interrupt number, redistributor layout or clock policy is introduced.
processor_t ArmCpu::guardProcessor(unsigned id)
{
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
  if(id>=ARMCPU_SMP_SLOTS)return nullptr;
  ArmCpu *cpu=__atomic_load_n(&gEldenRegistered[id],__ATOMIC_ACQUIRE);
  if(!cpu||(id!=0&&armcpu_smp_step[id]!=7))return nullptr;
  return cpu->machProcessor;
#else
  (void)id;return nullptr;
#endif
}
int ArmCpu::guardIpi(unsigned id)
{
#if defined(ELDEN_ARMCPU_DEFERRED) && ELDEN_ARMCPU_DEFERRED
  uint64_t mpidr;__asm__ volatile("mrs %0,mpidr_el1":"=r"(mpidr));
  int self=ml_get_cpu_number(static_cast<uint32_t>(mpidr));
  if(self<0||self>=ARMCPU_SMP_SLOTS||id>=ARMCPU_SMP_SLOTS)return -1;
  ArmCpu *source=__atomic_load_n(&gEldenRegistered[self],__ATOMIC_ACQUIRE);
  ArmCpu *target=__atomic_load_n(&gEldenRegistered[id],__ATOMIC_ACQUIRE);
  if(!source||!target||!guardProcessor(id))return -2;
  source->signalCPU(target);return 0;
#else
  (void)id;return -3;
#endif
}
extern "C" processor_t elden_armcpu_guard_processor(unsigned id){return ArmCpu::guardProcessor(id);}
extern "C" int elden_armcpu_guard_ipi(unsigned id){return ArmCpu::guardIpi(id);}

// PSCI conduit comes from the /psci node of the device tree ("smc" or "hvc"); no default is assumed.
static bool psciConduit (bool *hvc)
{
  IORegistryEntry *psci = IORegistryEntry::fromPath ("/psci", gIODTPlane);
  if (psci == nullptr) { return false; }
  OSData *method = OSDynamicCast (OSData, psci->getProperty ("method"));
  bool ok = false;
  if (method != nullptr && method->getLength () == 4 && memcmp (method->getBytesNoCopy (), "smc", 4) == 0) {
    *hvc = false; ok = true;
  } else if (method != nullptr && method->getLength () == 4 && memcmp (method->getBytesNoCopy (), "hvc", 4) == 0) {
    *hvc = true; ok = true;
  }
  psci->release ();
  return ok;
}

static int64_t psciCall (bool hvc, uint64_t function, uint64_t a, uint64_t b, uint64_t c)
{
  register uint64_t x0 __asm__ ("x0") = function;
  register uint64_t x1 __asm__ ("x1") = a;
  register uint64_t x2 __asm__ ("x2") = b;
  register uint64_t x3 __asm__ ("x3") = c;
  if (hvc) {
    __asm__ volatile ("hvc #0" : "+r" (x0) : "r" (x1), "r" (x2), "r" (x3) : "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
  } else {
    __asm__ volatile ("smc #0" : "+r" (x0) : "r" (x1), "r" (x2), "r" (x3) : "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
  }
  return static_cast<int64_t> (x0);
}

void ArmCpu::startThread (void *argument, wait_result_t)
{
  ArmCpu *self = static_cast<ArmCpu *> (argument);
  armcpu_smp_step[self->logicalId] = 3;
  // Blocks until the new core reaches the scheduler; a core that never arrives only stalls this helper thread.
  processor_start (self->machProcessor);
  thread_terminate (current_thread ());
}

void ArmCpu::startSecondary (void)
{
  thread_t thread;
  if (kernel_thread_start (&ArmCpu::startThread, this, &thread) != KERN_SUCCESS) {
    armcpu_smp_psci_rc[logicalId] = -1000;
    return;
  }
  thread_deallocate (thread);
}

void ArmCpu::initCPU (bool boot)
{
  if (secondary) {
    if (!boot) { panic ("ArmCpu: secondary resume is unsupported"); }
    armcpu_smp_step[logicalId] = 5;
    uint64_t mpidr;
    __asm__ volatile ("mrs %0, mpidr_el1" : "=r" (mpidr));
    armcpu_smp_seen_mpidr[logicalId] = static_cast<uint32_t> (mpidr);
    // A failure is recorded and the core parked (rather than a panic that hides the other cores' state).
    if ((mpidr & 0xff00ffffffULL) != (affinity & 0xff00ffffffULL)) { armcpu_smp_fail[logicalId] = 1; for (;;) { __asm__ volatile ("wfe"); } }
    if (!gRemoteGic && !wakeRedistributor (true)) { armcpu_smp_fail[logicalId] = 2; for (;;) { __asm__ volatile ("wfe"); } }
    armcpu_smp_step[logicalId] = 6;
    enableGic ();
    if (gSpiIpi) { spiIpiConfigure (gDist, logicalId, affinity); }
    // The shared IOCPUInterruptController blocks registrations until every core is enabled, so the secondary cores
    // install their handler directly. ml_install_interrupt_handler() records it in the calling core's cpu_data.
    ml_install_interrupt_handler (this, static_cast<int> (logicalId), this, reinterpret_cast<IOInterruptHandler> (&ArmCpu::dispatch), nullptr);
    enableCPUTimeBase (true);
    setCPUState (kIOCPUStateRunning);
    if (logicalId < ARMCPU_SMP_SLOTS) {
      __atomic_store_n (&gOnlineAffinity[logicalId], affinity & 0xff00ffffffULL, __ATOMIC_RELEASE);
    }
    armcpu_smp_step[logicalId] = 7;
    __atomic_add_fetch (&armcpu_smp_running, 1, __ATOMIC_RELAXED);
    // XNU clears SIGPdisabled for a core the first time that core takes an IPI, and cpu_signal() silently skips a core until then; Apple's
    // CPU driver provokes it with a self-IPI from initCPU (osfmk/kern/machine.c, processor_up).
    if (gSelfIpi) { signalCPU (this); }
    return;
  }
  if (!boot) { panic ("ArmCpu: secondary/resume CPU startup is unsupported"); }
  if (skipGic) {
    // Explicit A/B hardware diagnostic: do not touch GIC MMIO or enable an
    // interrupt source. CPU registration still happens; the timer is left off.
    setCPUState (kIOCPUStateRunning);
    return;
  }
  enableGic ();
  if (gSpiIpi) { spiIpiConfigure (gDist, logicalId, affinity); }
  enableCPUTimeBase (true);
  setCPUState (kIOCPUStateRunning);
  if (gSelfIpi) { signalCPU (this); }
}

void ArmCpu::dispatch (void *target, void *, void *, int)
{
  static_cast<ArmCpu *> (target)->interrupt ();
}

void ArmCpu::interrupt (void)
{
  unsigned drained=0;
  for (;;) {
    armcpu_irq_phase=1;
    uint64_t id;
    __asm__ volatile ("mrs %0, icc_iar1_el1" : "=r" (id));
    armcpu_irq_id=static_cast<uint32_t>(id & 0xffffff);
    if ((id & 0xffffff) >= 1020) { armcpu_irq_phase=0;break; }
    if(diagnosePower && ++drained>128)panic("ArmCpu: IRQ drain exceeds 128 id=%llx timer=%llu IPI=%llu",id,armcpu_timer_interrupts,armcpu_ipi_interrupts);
    if ((id & 0xffffff) == 27) {
      armcpu_timer_interrupts = armcpu_timer_interrupts + 1;
      armcpu_core_timer[logicalId & 7] = armcpu_core_timer[logicalId & 7] + 1;
      armcpu_irq_phase=2;
      rtclock_intr (0);
      armcpu_irq_phase=3;
    } else if ((id & 0xffffff) == 0) {
      armcpu_ipi_interrupts = armcpu_ipi_interrupts + 1;
      armcpu_core_sgi[logicalId & 7] = armcpu_core_sgi[logicalId & 7] + 1;
      armcpu_irq_phase=4;
      if (ipi_handler != nullptr) { ipi_handler (); }
      armcpu_irq_phase=5;
    } else if (gSpiIpi && (id & 0xffffff) >= kIpiSpiBase && (id & 0xffffff) < kIpiSpiBase + 8) {
      const uint32_t intid = static_cast<uint32_t> (id & 0xffffff);
      if ((__atomic_load_n (&gSpiIpiLevelMask, __ATOMIC_ACQUIRE) & (1U << (intid - kIpiSpiBase))) != 0) {
        write32 (gDist, 0x280 + (intid / 32) * 4, 1U << (intid % 32));
        __asm__ volatile ("dsb sy" ::: "memory");
      }
      armcpu_ipi_interrupts = armcpu_ipi_interrupts + 1;
      armcpu_core_sgi[logicalId & 7] = armcpu_core_sgi[logicalId & 7] + 1;
      armcpu_irq_phase = 4;
      if (ipi_handler != nullptr) { ipi_handler (); }
      armcpu_irq_phase = 5;
    } else {
      const uint32_t intid = static_cast<uint32_t> (id & 0xffffff);
      ArmCpuSpi *spi = nullptr;
      const uint32_t used = __atomic_load_n (&gSpiUsed, __ATOMIC_ACQUIRE);
      for (uint32_t slot = 0; intid >= 32 && slot < used && spi == nullptr; slot++) {
        if (gSpi[slot].id == intid) { spi = &gSpi[slot]; }
      }
      if (spi != nullptr) {
        armcpu_irq_phase = 7;
        spi->count = spi->count + 1;
        spi->handler (spi->context);
      } else if (intid >= 32 && gDist != 0) {
        armcpu_spi_unhandled = armcpu_spi_unhandled + 1;
        armcpu_spi_unhandled_id = intid;
        write32 (gDist, 0x180 + (intid / 32) * 4, 1U << (intid % 32));
      } else {
        panic ("ArmCpu: unexpected architectural IRQ %llu", id);
      }
    }
    armcpu_irq_phase=6;
    __asm__ volatile ("msr icc_eoir1_el1, %0\n\t isb" :: "r" (id) : "memory");
  }
}

void ArmCpu::signalCPU (IOCPU *target)
{
  ArmCpu *peer = OSDynamicCast (ArmCpu, target);
  if (peer == nullptr || (peer->signalTarget () & 0xff) >= 16) {
    panic ("ArmCpu: unsupported CPU signal target");
  }
  uint64_t aff = peer->signalTarget ();
  uint64_t sgi = ((aff & 0xff00000000ULL) << 16) | ((aff & 0xff0000) << 16) |
                 ((aff & 0xff00) << 8) | (1ULL << (aff & 0xff));
  __atomic_fetch_add (&armcpu_ipi_sent, 1, __ATOMIC_RELAXED);
  if (gSpiIpi) { spiIpiSend (gDist, peer->logicalId & 7); return; }
  __asm__ volatile ("dsb ishst\n\t msr icc_sgi1r_el1, %0\n\t isb" :: "r" (sgi) : "memory");
}

// Diagnostic: sends SGI 0 to the core whose MPIDR affinity is aff (the DT "reg" value, e.g. 0x100 for core 1) exactly as signalCPU
// does. The handler on the target runs the kernel's IPI callback with nothing pending, which is harmless. Returns nothing: the caller
// compares armcpu_ipi_interrupts before and after.
// Read-only snapshot of the GIC state that decides whether SGI 0 reaches the core with MPIDR affinity aff: its redistributor's SGI frame and
// the distributor control register. out: 0 IGROUPR0, 1 ISENABLER0, 2 ISPENDR0, 3 IGRPMODR0, 4 GICR_WAKER, 5 GICD_CTLR, 6 IPRIORITYR0, 7 found(1).
// armcpu_gic_diag_stage names the access in progress, so a read that never returns is identified from another thread:
// 0x100+frame walk, 2 IGROUPR0, 3 ISENABLER0, 4 ISPENDR0, 5 IGRPMODR0, 6 WAKER, 7 GICD_CTLR, 8 IPRIORITYR0, 9 done, 0xe not found.
volatile uint32_t armcpu_gic_diag_stage = 0;
extern "C" void armcpu_gic_diag (uint64_t aff, uint32_t *out)
{
  for (unsigned i = 0; i < 8; i++) { out[i] = 0xdeadbeef; }
  if (gDist == 0 || gFrames == 0) { armcpu_gic_diag_stage = 0xe; return; }
  const uint32_t target = static_cast<uint32_t> ((aff & 0xffffff) | ((aff >> 8) & 0xff000000));
  for (uint64_t offset = 0; offset + 0x20000 <= gFramesSize;) {
    armcpu_gic_diag_stage = 0x100 + static_cast<uint32_t> (offset >> 16);
    const uint64_t typer = *reinterpret_cast<volatile uint64_t *> (gFrames + offset + 8);
    if (static_cast<uint32_t> (typer >> 32) == target) {
      const uintptr_t redist = gFrames + offset, sgi = redist + 0x10000;
      armcpu_gic_diag_stage = 2; out[0] = read32 (sgi, 0x80);
      armcpu_gic_diag_stage = 3; out[1] = read32 (sgi, 0x100);
      armcpu_gic_diag_stage = 4; out[2] = read32 (sgi, 0x200);
      armcpu_gic_diag_stage = 5; out[3] = read32 (sgi, 0xd00);
      armcpu_gic_diag_stage = 6; out[4] = read32 (redist, 0x14);
      armcpu_gic_diag_stage = 7; out[5] = read32 (gDist, 0);
      armcpu_gic_diag_stage = 8; out[6] = read32 (sgi, 0x400);
      out[7] = 1;
      armcpu_gic_diag_stage = 9;
      return;
    }
    if ((typer & 16) != 0) { break; }
    offset += gRedistStride != 0 ? gRedistStride : ((typer & 2) != 0 ? 0x40000 : 0x20000);
  }
  armcpu_gic_diag_stage = 0xe;
}

// Does an SGI sent to the calling core itself become pending at its own CPU interface, and which INTIDs? Only system registers are used (no GIC
// MMIO). With IRQs masked, SGIs 0..15 are sent one at a time to this core's own MPIDR affinity through ICC_SGI1R_EL1 (Group 1) and, when that
// shows nothing, through ICC_SGI0R_EL1 (Group 0); ICC_HPPIR1_EL1 / ICC_HPPIR0_EL1 is polled and a pending SGI is acknowledged and ended here so the
// kernel never sees it. out[8], out[9]: CNTVCT ticks of one ICC_SGI1R_EL1 write and of one ICC_PMR_EL1 read (a trapped write costs far more). out: 0 MPIDR, 1 INTIDs pending as Group 1, 2 INTIDs pending as Group 0, 3 ICC_PMR, 4 ICC_IGRPEN1, 5 ICC_SRE, 6 ICC_CTLR, 7 ICC_RPR.
extern "C" void armcpu_sgi_selfprobe (uint64_t *out)
{
  uint64_t mpidr, daif, v;
  __asm__ volatile ("mrs %0, mpidr_el1" : "=r" (mpidr));
  __asm__ volatile ("mrs %0, daif\n\t msr daifset, #2\n\t isb" : "=r" (daif) :: "memory");
  for (unsigned i = 0; i < 10; i++) { out[i] = 0; }
  out[0] = mpidr;
  __asm__ volatile ("mrs %0, icc_pmr_el1" : "=r" (v)); out[3] = v;
  __asm__ volatile ("mrs %0, icc_igrpen1_el1" : "=r" (v)); out[4] = v;
  __asm__ volatile ("mrs %0, icc_sre_el1" : "=r" (v)); out[5] = v;
  __asm__ volatile ("mrs %0, icc_ctlr_el1" : "=r" (v)); out[6] = v;
  __asm__ volatile ("mrs %0, icc_rpr_el1" : "=r" (v)); out[7] = v;
  if ((mpidr & 0xff) < 16) {
    const uint64_t base = ((mpidr & 0xff00000000ULL) << 16) | ((mpidr & 0xff0000) << 16) | ((mpidr & 0xff00) << 8) | (1ULL << (mpidr & 0xff));
    for (uint64_t intid = 0; intid < 16; intid++) {
      const uint64_t sgi = base | (intid << 24);
      uint64_t h = 1023, ta, tb;
      __asm__ volatile ("dsb ishst\n\t isb\n\t mrs %0, cntvct_el0\n\t isb" : "=r" (ta) :: "memory");
      __asm__ volatile ("msr icc_sgi1r_el1, %1\n\t isb\n\t mrs %0, cntvct_el0" : "=r" (tb) : "r" (sgi) : "memory");
      if (intid == 0) { out[8] = tb - ta; }
      for (unsigned polls = 0; polls < 400; polls++) {
        __asm__ volatile ("mrs %0, icc_hppir1_el1" : "=r" (h));
        if ((h & 0xffffff) == intid) { break; }
        __asm__ volatile ("isb" ::: "memory");
      }
      if ((h & 0xffffff) == intid) {
        out[1] |= 1ULL << intid;
        __asm__ volatile ("mrs %0, icc_iar1_el1" : "=r" (v));
        __asm__ volatile ("msr icc_eoir1_el1, %0\n\t isb" :: "r" (v) : "memory");
        continue;
      }
      __asm__ volatile ("dsb ishst\n\t msr icc_sgi0r_el1, %0\n\t isb" :: "r" (sgi) : "memory");
      for (unsigned polls = 0; polls < 400; polls++) {
        __asm__ volatile ("mrs %0, icc_hppir0_el1" : "=r" (h));
        if ((h & 0xffffff) == intid) { break; }
        __asm__ volatile ("isb" ::: "memory");
      }
      if ((h & 0xffffff) == intid) {
        out[2] |= 1ULL << intid;
        __asm__ volatile ("mrs %0, icc_iar0_el1" : "=r" (v));
        __asm__ volatile ("msr icc_eoir0_el1, %0\n\t isb" :: "r" (v) : "memory");
      }
    }
  }
  {
    uint64_t ta, tb;
    __asm__ volatile ("isb\n\t mrs %0, cntvct_el0\n\t isb\n\t mrs %2, icc_pmr_el1\n\t isb\n\t mrs %1, cntvct_el0" : "=r" (ta), "=r" (tb), "=r" (v) :: "memory");
    out[9] = tb - ta;
  }
  __asm__ volatile ("msr daif, %0\n\t isb" :: "r" (daif) : "memory");
}

extern "C" void armcpu_ipi_selftest (uint64_t aff)
{
  uint64_t sgi = ((aff & 0xff00000000ULL) << 16) | ((aff & 0xff0000) << 16) | ((aff & 0xff00) << 8) | (1ULL << (aff & 0xff));
  armcpu_ipi_selftest_sent = armcpu_ipi_selftest_sent + 1;
  if (gSpiIpi) { spiIpiSend (gDist, static_cast<uint32_t> ((aff >> 8) & 7)); return; }
  __asm__ volatile ("dsb ishst\n\t msr icc_sgi1r_el1, %0\n\t isb" :: "r" (sgi) : "memory");
}

void ArmCpu::enableCPUTimeBase (bool enabled)
{
  uint64_t value = enabled ? 1 : 2;
  __asm__ volatile ("msr cntv_ctl_el0, %0\n\t isb" :: "r" (value) : "memory");
}

void ArmCpu::quiesceCPU (void)
{
  armcpu_quiesce_calls=armcpu_quiesce_calls+1;
  if(diagnosePower)panic("ArmCpu: unsupported quiesce requested before timer/GIC disable caller=%p halt=%u timer=%llu phase=%u",__builtin_return_address(0),armcpu_halt_calls,armcpu_timer_interrupts,armcpu_irq_phase);
  enableCPUTimeBase (false);
  uint64_t value = 0;
  __asm__ volatile ("msr icc_igrpen1_el1, %0\n\t dsb sy\n\t isb" :: "r" (value) : "memory");
}

void ArmCpu::haltCPU (void)
{
  armcpu_halt_calls=armcpu_halt_calls+1;
  quiesceCPU ();
  setCPUState (kIOCPUStateStopped);
  __asm__ volatile ("msr daifset, #15" ::: "memory");
  for (;;) { __asm__ volatile ("wfi"); }
}

// The new core runs with its MMU and caches off until start_cpu enables them, so it reads the reset vector, ResetHandlerData
// and the boot arguments from memory. Write those lines back to the point of coherency first: on this SoC the boot CPU's
// dirty cache lines are not guaranteed to be visible to a core with caches off (XNU only flushes the per-CPU data).
static void cleanToMemory (const void *start, size_t length)
{
  uint64_t ctr;
  __asm__ volatile ("mrs %0, ctr_el0" : "=r" (ctr));
  uintptr_t line = static_cast<uintptr_t> (4) << ((ctr >> 16) & 15);
  uintptr_t address = reinterpret_cast<uintptr_t> (start) & ~(line - 1), end = reinterpret_cast<uintptr_t> (start) + length;
  for (; address < end; address += line) { __asm__ volatile ("dc civac, %0" :: "r" (address) : "memory"); }
  __asm__ volatile ("dsb sy\n\t isb" ::: "memory");
}

kern_return_t ArmCpu::startCPU (vm_offset_t, vm_offset_t)
{
  if (!secondary) { return KERN_NOT_SUPPORTED; }
  bool hvc = false;
  if (!psciConduit (&hvc)) { armcpu_smp_psci_rc[logicalId] = -1001; return KERN_NOT_SUPPORTED; }
  armcpu_smp_conduit = hvc ? 2 : 1;
  // PSCI 0.2 CPU_ON (SMC64 function id); the entry point is the kernel's physical reset vector page, whose reset
  // code selects this core's cpu_data entry by MPIDR affinity. The context id is unused by that code.
  uint64_t entry = static_cast<uint64_t> (ml_static_vtop (reinterpret_cast<vm_offset_t> (LowResetVectorBase)));
  cleanToMemory (LowResetVectorBase, 0x10000);   // reset vector, start_cpu and the code up to the MMU enable
  cleanToMemory (ResetHandlerData, 0x1000);
  cleanToMemory (const_boot_args, 0x1000);
  armcpu_smp_step[logicalId] = 4;
  int64_t result = psciCall (hvc, 0xc4000003ULL, affinity & 0xff00ffffffULL, entry, 0);
  armcpu_smp_psci_rc[logicalId] = static_cast<int32_t> (result);
  return result == 0 ? KERN_SUCCESS : KERN_FAILURE;
}

const OSSymbol *ArmCpu::getCPUName (void)
{
  return cpuName;
}

// Readback after configuration: bit 0 group 1, bit 1 enabled, bit 2 edge, bits 8..15 priority; IROUTER separately.
extern "C" IOReturn armcpu_spi_attach (uint32_t intid, bool edge, void (*handler) (void *), void *context,
                                       uint32_t *readback, uint64_t *router)
{
  if (gDist == 0 || armcpu_gic_ready == 0 || handler == nullptr) { return kIOReturnNotReady; }
  const unsigned interrupts = ((read32 (gDist, 4) & 31) + 1) * 32;
  if (intid < 32 || intid >= 1020 || intid >= interrupts) { return kIOReturnBadArgument; }
  const uint32_t used = __atomic_load_n (&gSpiUsed, __ATOMIC_ACQUIRE);
  for (uint32_t slot = 0; slot < used; slot++) {
    if (gSpi[slot].id == intid) { return kIOReturnExclusiveAccess; }
  }
  if (used >= ARMCPU_SPI_SLOTS) { return kIOReturnNoResources; }
  const uint32_t word = (intid / 32) * 4, bit = 1U << (intid % 32);
  write32 (gDist, 0x180 + word, bit); // ICENABLER while it is reconfigured
  if (!waitClear (gDist, 0, 1U << 31)) { return kIOReturnTimeout; }
  write32 (gDist, 0x80 + word, read32 (gDist, 0x80 + word) | bit); // IGROUPR: group 1 (RAZ/WI if secure owns it)
  *reinterpret_cast<volatile uint8_t *> (gDist + 0x400 + intid) = 0xa0;
  const unsigned cfg = 0xc00 + (intid / 16) * 4, shift = (intid % 16) * 2 + 1;
  write32 (gDist, cfg, (read32 (gDist, cfg) & ~(1U << shift)) | ((edge ? 1U : 0U) << shift));
  *reinterpret_cast<volatile uint64_t *> (gDist + 0x6000 + 8 * intid) = gBootAffinity;
  gSpi[used] = {intid, handler, context, 0, gBootAffinity};
  __atomic_store_n (&gSpiUsed, used + 1, __ATOMIC_RELEASE);
  __asm__ volatile ("dsb sy" ::: "memory");
  write32 (gDist, 0x100 + word, bit); // ISENABLER
  if (readback != nullptr) {
    *readback = ((read32 (gDist, 0x80 + word) & bit) ? 1U : 0U) | ((read32 (gDist, 0x100 + word) & bit) ? 2U : 0U) |
                (((read32 (gDist, cfg) >> shift) & 1U) << 2) |
                (static_cast<uint32_t> (*reinterpret_cast<volatile uint8_t *> (gDist + 0x400 + intid)) << 8);
  }
  if (router != nullptr) { *router = *reinterpret_cast<volatile uint64_t *> (gDist + 0x6000 + 8 * intid); }
  return kIOReturnSuccess;
}

extern "C" uint64_t armcpu_spi_count (uint32_t intid)
{
  const uint32_t used = __atomic_load_n (&gSpiUsed, __ATOMIC_ACQUIRE);
  for (uint32_t slot = 0; slot < used; slot++) {
    if (gSpi[slot].id == intid) { return gSpi[slot].count; }
  }
  return 0;
}

extern "C" IOReturn armcpu_spi_mask (uint32_t intid, bool masked)
{
  if (gDist == 0 || intid < 32) { return kIOReturnNotReady; }
  const unsigned interrupts = ((read32 (gDist, 4) & 31) + 1) * 32;
  if (intid >= interrupts) { return kIOReturnNotReady; }
  const uint32_t used = __atomic_load_n (&gSpiUsed, __ATOMIC_ACQUIRE);
  bool found = false;
  for (uint32_t slot = 0; slot < used; slot++) {
    if (gSpi[slot].id == intid) { found = true; }
  }
  if (!found) { return kIOReturnNotFound; }
  write32 (gDist, (masked ? 0x180 : 0x100) + (intid / 32) * 4, 1U << (intid % 32));
  __asm__ volatile ("dsb sy" ::: "memory");
  return kIOReturnSuccess;
}

// ArmCpu PR #9 (SM8750-adapted): retarget peripheral GICv3 SPIs round-robin across online non-boot
// Performance cores (CPU1..CPU5), keeping CPU0 and SM8750 Prime cores (CPU6/CPU7) clear for UI/RT.
// Boot-arg armcpu-spi-cpu=0 disables retargeting (legacy CPU0); 1..5 pins to a specific core.
extern "C" uint32_t armcpu_spi_retarget_pcores (void)
{
  if (gDist == 0 || armcpu_gic_ready == 0) { return 0; }
  uint32_t cfg = 0xffffffffU;
  if (PE_parse_boot_argn ("armcpu-spi-cpu", &cfg, sizeof (cfg)) && cfg == 0U) { return 0; }
  uint64_t targets[ARMCPU_SMP_SLOTS];
  uint32_t targetCount = 0;
  uint32_t mask = 0;
  if (cfg >= 1U && cfg < 6U && cfg < ARMCPU_SMP_SLOTS) {
    uint64_t aff = __atomic_load_n (&gOnlineAffinity[cfg], __ATOMIC_ACQUIRE);
    if (aff != 0ULL) { targets[targetCount++] = aff; mask |= (1U << cfg); }
  } else {
    for (uint32_t c = 1U; c < 6U && c < ARMCPU_SMP_SLOTS; ++c) {
      uint64_t aff = __atomic_load_n (&gOnlineAffinity[c], __ATOMIC_ACQUIRE);
      if (aff != 0ULL) { targets[targetCount++] = aff; mask |= (1U << c); }
    }
  }
  if (targetCount == 0U) { return 0; }
  const uint32_t used = __atomic_load_n (&gSpiUsed, __ATOMIC_ACQUIRE);
  uint32_t moved = 0;
  for (uint32_t slot = 0; slot < used; ++slot) {
    const uint32_t intid = gSpi[slot].id;
    if (intid < 32U || intid >= 1020U) { continue; }
    const uint64_t dest = targets[slot % targetCount];
    *reinterpret_cast<volatile uint64_t *> (gDist + 0x6000 + 8ULL * intid) = dest;
    gSpi[slot].targetAffinity = dest;
    ++moved;
  }
  __asm__ volatile ("dsb sy" ::: "memory");
  gSpiTargetMask = mask;
  gSpiRetargeted = moved;
  armcpu_spi_target_mask = mask;
  armcpu_spi_retargeted = moved;
  return moved;
}

extern "C" uint32_t armcpu_spi_park_to_boot (void)
{
  if (gDist == 0 || armcpu_gic_ready == 0) { return 0; }
  const uint32_t used = __atomic_load_n (&gSpiUsed, __ATOMIC_ACQUIRE);
  uint32_t parked = 0;
  for (uint32_t slot = 0; slot < used; ++slot) {
    const uint32_t intid = gSpi[slot].id;
    if (intid < 32U || intid >= 1020U) { continue; }
    *reinterpret_cast<volatile uint64_t *> (gDist + 0x6000 + 8ULL * intid) = gBootAffinity;
    gSpi[slot].targetAffinity = gBootAffinity;
    ++parked;
  }
  __asm__ volatile ("dsb sy" ::: "memory");
  armcpu_spi_target_mask = 1U;
  armcpu_spi_retargeted = 0U;
  return parked;
}
