/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Wave 25: Real iPadOS 17 Sensor Page IOHIDDevice publisher for EldenMotion.
 * Publishes 0x20/0x73 (Accel), 0x20/0x7a (Gyro), and 0x20/0x8a (Device
 * Orientation with 0xff00/0x23 -> 0xff15/0x02 64-bit mach_absolute_time()).
 * Pure scalar ARM64 (-target-feature -neon -fp-armv8); zero __mod_init_func
 * (stripped via llvm-objcopy and invoked explicitly via preModLoad/postModLoad). */
#include "OriginalHidDeviceABI.h"
#include "SensorPageHid.h"
#include "NativeHid.h"
#include "Hid.h"
#include "Core.h"
#if defined(__has_include)
#if __has_include("MotionOriginalAbi.h")
#include "MotionOriginalAbi.h"
#endif
#endif
/* Qualified iPadOS 17 (21H461) IOHIDEvent / IOHIDEventDriver ABI targets
 * (verified in lab/records/motion-hid-20261119/closure.json). */
#ifndef ELDEN_MOTION_ACCEL_EVENT
#define ELDEN_MOTION_ACCEL_EVENT 0xfffffff004afb970ULL
#endif
#ifndef ELDEN_MOTION_GYRO_EVENT
#define ELDEN_MOTION_GYRO_EVENT 0xfffffff004afb9c8ULL
#endif
#ifndef ELDEN_MOTION_DRIVER_DISPATCH
#define ELDEN_MOTION_DRIVER_DISPATCH 0xfffffff004aface8ULL
#endif
#ifndef ELDEN_MOTION_DRIVER_SET_PROPERTIES
#define ELDEN_MOTION_DRIVER_SET_PROPERTIES 0xfffffff004af5988ULL
#endif
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOLib.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <kern/clock.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>
#include <stdarg.h>

class IOCatalogue;
extern IOCatalogue *gIOCatalogue;
extern "C" bool elden_sensor_catalogue_add(IOCatalogue *, OSArray *, bool) __asm__("__ZN11IOCatalogue10addDriversEP7OSArrayb");
extern kmod_info_t g_kernel_kmod_info;

extern "C" {
void elden_usb_log_putc(char);
kern_return_t OSKextLoadKextWithIdentifier(const char *);
boolean_t ml_at_interrupt_context(void);
void elden_sensor_page_hid_static_init(void) __asm__("__GLOBAL__sub_I_SensorPageNativeHid.cpp");
extern volatile uint32_t elden_screen_off_state __attribute__((weak_import));
}

namespace {
static constexpr uint32_t kEldenSensorBackoffDefault = 1u; /* Wave 47-S8: default-on (+0 B); elden-sensor-backoff=0 fuse */
static constexpr uint32_t kEldenSensorBindNormalMs = 50u;
static constexpr uint32_t kEldenSensorBindDarkMs = 500u;
static constexpr uint32_t kEldenSensorWaitNormalMs = 200u;
static constexpr uint32_t kEldenSensorWaitDarkMs = 500u;
static volatile uint32_t gEldenSensorBackoffMode = 2u; /* 2=unparsed, 0=off, 1=on */
static volatile uint32_t gEldenSensorDarkHits = 0u;

static inline bool eldenSensorBackoffEnabled(void) {
    uint32_t mode = __atomic_load_n(&gEldenSensorBackoffMode, __ATOMIC_ACQUIRE);
    if (mode == 2u) {
        uint32_t val = kEldenSensorBackoffDefault;
        PE_parse_boot_argn("elden-sensor-backoff", &val, sizeof(val));
        mode = (val != 0u) ? 1u : 0u;
        __atomic_store_n(&gEldenSensorBackoffMode, mode, __ATOMIC_RELEASE);
    }
    return mode != 0u;
}

static inline bool eldenSensorScreenOff(void) {
    return (&elden_screen_off_state != nullptr) &&
           ((__atomic_load_n(&elden_screen_off_state, __ATOMIC_ACQUIRE) & 1u) != 0u);
}

static inline uint32_t eldenSensorPollMs(uint32_t normalMs, uint32_t darkMs) {
    if (eldenSensorBackoffEnabled() && eldenSensorScreenOff()) {
        __atomic_add_fetch(&gEldenSensorDarkHits, 1u, __ATOMIC_RELAXED);
        return darkMs;
    }
    return normalMs;
}
}

class EldenSensorPageHid;

namespace {

static void hlog(const char *fmt, ...) {
    char buf[320];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    for (const char *p = buf; *p; ++p) elden_usb_log_putc(*p);
}

static uint64_t now_ms_monotonic(void) {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000000ULL;
}

static uint32_t isqrt64(uint64_t x) {
    uint64_t r = 0, bit = 1ULL << 62;
    while (bit > x) bit >>= 2;
    while (bit) {
        if (x >= r + bit) { x -= r + bit; r = (r >> 1) + bit; }
        else r >>= 1;
        bit >>= 2;
    }
    return (uint32_t)r;
}

struct ReportArg {
    const uint8_t *bytes;
    uint32_t length;
};

static IORegistryEntry *findEventDriver(IORegistryEntry *parent, unsigned depth) {
    if (!parent || !depth) return nullptr;
    OSIterator *it = parent->getChildIterator(gIOServicePlane);
    if (!it) return nullptr;
    IORegistryEntry *found = nullptr;
    unsigned count = 0;
    while (OSObject *child = it->getNextObject()) {
        if (++count > 32u) break;
        IORegistryEntry *entry = OSDynamicCast(IORegistryEntry, child);
        if (!entry) continue;
        if (entry->metaCast("IOHIDEventDriver")) {
            found = entry;
            break;
        }
        found = findEventDriver(entry, depth - 1u);
        if (found) break;
    }
    it->release();
    return found;
}

static unsigned countDriverClients(IORegistryEntry *driver) {
    if (!driver) return 0;
    unsigned clients = 0;
    OSIterator *it = driver->getChildIterator(gIOServicePlane);
    if (!it) return 0;
    while (it->getNextObject()) {
        if (clients < 255u) ++clients;
    }
    it->release();
    return clients;
}

static void stampEventDriver(IORegistryEntry *driver, unsigned kind) {
    if (!driver) return;
    IORegistryEntry *targets[2] = { driver, driver->getParentEntry(gIOServicePlane) };
    if (kind == ELDEN_SENSOR_HID_ORIENT) {
        /* Wave 29x13: Exact UniXNU-gts7xlwifi stampBuiltIn (keep descriptor's DeviceUsagePairs!) */
        for (unsigned i = 0; i < 2u; ++i) {
            IORegistryEntry *t = targets[i];
            if (!t) continue;
            t->setProperty("Built-In", kOSBooleanTrue);
            t->setProperty("PrimaryUsagePage", 0x20ULL, 32);
            t->setProperty("PrimaryUsage", 0x8aULL, 32);
        }
        return;
    }
    const unsigned appleUsage = (kind == ELDEN_SENSOR_HID_ACCEL) ? 3u : 9u;
    const unsigned sensorUsage = (kind == ELDEN_SENSOR_HID_ACCEL) ? 0x73u : 0x7au;
    OSArray *pairs = OSArray::withCapacity(2);
    const unsigned values[2][2] = { { 0xff00u, appleUsage }, { 0x20u, sensorUsage } };
    for (unsigned i = 0; pairs && i < 2u; ++i) {
        OSDictionary *pair = OSDictionary::withCapacity(2);
        OSNumber *page = OSNumber::withNumber((unsigned long long)values[i][0], 32);
        OSNumber *usage = OSNumber::withNumber((unsigned long long)values[i][1], 32);
        if (pair && page && usage) {
            pair->setObject("DeviceUsagePage", page);
            pair->setObject("DeviceUsage", usage);
            pairs->setObject(pair);
        }
        OSSafeReleaseNULL(page);
        OSSafeReleaseNULL(usage);
        OSSafeReleaseNULL(pair);
    }
    for (unsigned i = 0; i < 2u; ++i) {
        IORegistryEntry *t = targets[i];
        if (!t) continue;
        t->setProperty("Built-In", kOSBooleanTrue);
        t->setProperty("PrimaryUsagePage", 0xff00ULL, 32);
        t->setProperty("PrimaryUsage", (unsigned long long)appleUsage, 32);
        if (pairs) t->setProperty("DeviceUsagePairs", pairs);
    }
    OSSafeReleaseNULL(pairs);
}

static const char *kindName(unsigned kind) {
    if (kind == ELDEN_SENSOR_HID_ACCEL) return "accel";
    if (kind == ELDEN_SENSOR_HID_GYRO) return "gyro";
    if (kind == ELDEN_SENSOR_HID_ORIENT) return "orient";
    return "unknown";
}

static constexpr uint32_t kEldenSensorVendorID = 0x17efu;
static constexpr uint32_t kEldenSensorProbeScore = 10000u;

static uint32_t sensorProductId(unsigned kind) {
    if (kind == ELDEN_SENSOR_HID_ACCEL) return 0x5105u;
    if (kind == ELDEN_SENSOR_HID_GYRO) return 0x5106u;
    return 0x5107u;
}

static uint32_t sensorPrimaryUsagePage(unsigned kind) {
    return (kind == ELDEN_SENSOR_HID_ORIENT) ? 0x20u : 0xff00u;
}

static uint32_t sensorPrimaryUsage(unsigned kind) {
    if (kind == ELDEN_SENSOR_HID_ACCEL) return 0x03u;
    if (kind == ELDEN_SENSOR_HID_GYRO) return 0x09u;
    return 0x8au;
}

static OSArray *buildDeviceUsagePairs(unsigned kind) {
    if (kind == ELDEN_SENSOR_HID_ORIENT) {
        OSArray *pairs = OSArray::withCapacity(1);
        OSDictionary *pair = OSDictionary::withCapacity(2);
        OSNumber *page = OSNumber::withNumber(0x20ULL, 32);
        OSNumber *usage = OSNumber::withNumber(0x8aULL, 32);
        if (pairs && pair && page && usage) {
            pair->setObject("DeviceUsagePage", page);
            pair->setObject("DeviceUsage", usage);
            pairs->setObject(pair);
        } else {
            OSSafeReleaseNULL(pairs);
        }
        OSSafeReleaseNULL(page);
        OSSafeReleaseNULL(usage);
        OSSafeReleaseNULL(pair);
        return pairs;
    }
    const unsigned appleUsage = (kind == ELDEN_SENSOR_HID_ACCEL) ? 0x03u : 0x09u;
    const unsigned sensorUsage = (kind == ELDEN_SENSOR_HID_ACCEL) ? 0x73u : 0x7au;
    const unsigned values[2][2] = { { 0xff00u, appleUsage }, { 0x20u, sensorUsage } };
    OSArray *pairs = OSArray::withCapacity(2);
    for (unsigned i = 0; pairs && i < 2u; ++i) {
        OSDictionary *pair = OSDictionary::withCapacity(2);
        OSNumber *page = OSNumber::withNumber((unsigned long long)values[i][0], 32);
        OSNumber *usage = OSNumber::withNumber((unsigned long long)values[i][1], 32);
        if (pair && page && usage) {
            pair->setObject("DeviceUsagePage", page);
            pair->setObject("DeviceUsage", usage);
            pairs->setObject(pair);
        }
        OSSafeReleaseNULL(page);
        OSSafeReleaseNULL(usage);
        OSSafeReleaseNULL(pair);
    }
    return pairs;
}

static bool registerSensorEventDriverPersonality(unsigned kind) {
    static bool registered[ELDEN_SENSOR_HID_COUNT] = {};
    if (kind >= ELDEN_SENSOR_HID_COUNT) return false;
    if (registered[kind]) return true;
    if (!gIOCatalogue) return false;
    const uint32_t pid = sensorProductId(kind);
    const uint32_t usagePage = sensorPrimaryUsagePage(kind);
    const uint32_t usage = sensorPrimaryUsage(kind);
    OSDictionary *dict = OSDictionary::withCapacity(12);
    OSDictionary *pair = OSDictionary::withCapacity(2);
    OSArray *pairs = OSArray::withCapacity(1);
    OSArray *personalities = OSArray::withCapacity(1);
    const OSNumber *pageNum = OSNumber::withNumber((unsigned long long)usagePage, 32);
    const OSNumber *usageNum = OSNumber::withNumber((unsigned long long)usage, 32);
    const OSNumber *vendorNum = OSNumber::withNumber((unsigned long long)kEldenSensorVendorID, 32);
    const OSNumber *productNum = OSNumber::withNumber((unsigned long long)pid, 32);
    const OSNumber *scoreNum = OSNumber::withNumber((unsigned long long)kEldenSensorProbeScore, 32);
    const OSString *ioClass = OSString::withCString("IOHIDEventDriver");
    const OSString *provider = OSString::withCString("IOHIDInterface");
    const OSString *bundle = OSString::withCString("com.apple.iokit.IOHIDFamily");
    const OSString *defaultBehavior = OSString::withCString("");
    bool ok = dict && pair && pairs && personalities && pageNum && usageNum &&
              vendorNum && productNum && scoreNum && ioClass && provider && bundle && defaultBehavior;
    if (ok) {
        ok = dict->setObject("IOClass", ioClass) &&
             dict->setObject("IOProviderClass", provider) &&
             dict->setObject("CFBundleIdentifier", bundle) &&
             dict->setObject("HIDDefaultBehavior", defaultBehavior) &&
             dict->setObject("IOProbeScore", scoreNum) &&
             dict->setObject("VendorID", vendorNum) &&
             dict->setObject("ProductID", productNum) &&
             dict->setObject("Built-In", kOSBooleanTrue) &&
             personalities->setObject(dict) &&
             elden_sensor_catalogue_add(gIOCatalogue, personalities, false);
    }
    OSSafeReleaseNULL(personalities); OSSafeReleaseNULL(dict); OSSafeReleaseNULL(pair); OSSafeReleaseNULL(pairs);
    OSSafeReleaseNULL(pageNum); OSSafeReleaseNULL(usageNum); OSSafeReleaseNULL(vendorNum); OSSafeReleaseNULL(productNum);
    OSSafeReleaseNULL(scoreNum); OSSafeReleaseNULL(ioClass); OSSafeReleaseNULL(provider); OSSafeReleaseNULL(bundle);
    OSSafeReleaseNULL(defaultBehavior);
    if (ok) registered[kind] = true;
    hlog("\nELDEN_MOTION_PERSONALITY kind=%u(%s) add=%u score=%u vid=0x%04x pid=0x%04x usage=0x%04x,0x%02x\n",
         kind, kindName(kind), (unsigned)ok, (unsigned)kEldenSensorProbeScore,
         (unsigned)kEldenSensorVendorID, (unsigned)pid, (unsigned)usagePage, (unsigned)usage);
    return ok;
}

struct SensorHidStats {
    uint32_t published;
    uint32_t bound;
    uint32_t clients;
    uint32_t sent;
    uint32_t errors;
    uint32_t dropped_no_driver;
    uint32_t last_rc;
};

using MotionEventFn = OSObject *(*)(uint64_t, int32_t, int32_t, int32_t, uint32_t, uint32_t, uint32_t, uint32_t);
using DispatchEventFn = void (*)(IOService *, OSObject *, uint32_t);
using MotionSetPropertiesFn = IOReturn (*)(IOService *, OSObject *);

static SensorHidStats gStats[ELDEN_SENSOR_HID_COUNT] = {};
static EldenMotionNativeProducer gProducer = {};
static uint64_t gMotionFirstSampleMs = 0;
static EldenOrientState gOrientState = {};
static EldenMotionRotation gLegacyRotation = {};
static uint32_t gStarted = 0;
static uint32_t gBoundDemand = 0;
static uint32_t gStopping = 0;
static uint32_t gAccelSamples = 0;
static uint32_t gGyroSamples = 0;
static uint32_t gOrientDelivered = 0;
static uint32_t gOrientBank = 0;
static uint64_t gOrientLastTs = 0;
static uint64_t gOrientLastKeepaliveMs = 0;
static uint64_t gLastOrientPack = 0; /* (state << 56) | (mach_ts & ((1ULL<<56)-1)) */
static uint32_t gSpuClientLogs = 0;
static uint32_t gOrientReplayLogs = 0;
static uint64_t gSpuFirstActiveMs = 0;
static uint32_t gPostSpuReplayIdx = 0;
static void requestOrientReplay(void);
static constexpr uint32_t kEldenSpuClientType = 0x61736864u; /* 'ashd' */
static constexpr uint32_t kEldenSpuSelOpen = 4u;
static constexpr uint32_t kEldenSpuSelClose = 5u;
static constexpr uint32_t kEldenSpuSelCommand = 6u;
static constexpr uint32_t kEldenSpuSelConfig = 0x20u;
static constexpr const char *kEldenSpuPluginType = "7ACF5332-1A35-4893-87CB-BA64E1887FAE";
static constexpr const char *kEldenSpuPluginPath = "AppleSPU.kext/PlugIns/AppleSPULib.plugin";
static constexpr const char *kEldenSpuSandboxGrant = "backboardd,locationd,SpringBoard,sensorkitd,audiomxd";

static int publishProductDtNode(const char *name) {
    IORegistryEntry *product = IORegistryEntry::fromPath("/product", gIODTPlane);
    if (!product) return -2;
    IORegistryEntry *existing = product->childFromPath(name, gIODTPlane);
    if (existing) {
        existing->release();
        product->release();
        return 1;
    }
    IOService *node = new IOService;
    if (node && !node->init()) {
        node->release();
        node = nullptr;
    }
    if (!node) {
        product->release();
        return -12;
    }
    uint32_t n = 0;
    while (name[n]) ++n;
    OSData *bytes = OSData::withBytes(name, n + 1u);
    bool ok = bytes && node->setProperty("name", bytes);
    OSSafeReleaseNULL(bytes);
    node->setName(name);
    ok = ok && node->attachToParent(product, gIODTPlane);
    node->release();
    product->release();
    return ok ? 0 : -5;
}
static uintptr_t gHookTable[222] = {};
static uintptr_t *gOrigVptr = nullptr;
static uint32_t gHookState = 0; /* 0=uninit, 1=init, 2=ready */

static IOReturn intervalHook(IOService *drv, OSObject *object);

static bool installDriverIntervalHook(IOService *drv) {
    if (!drv) return false;
    uintptr_t *vptr = *(uintptr_t **)drv;
    if (!vptr) return false;
    if (vptr == gHookTable + 2) return true;
    if (vptr[44] != (uintptr_t)ELDEN_MOTION_DRIVER_SET_PROPERTIES) return false;
    uint32_t st = __atomic_load_n(&gHookState, __ATOMIC_ACQUIRE);
    if (st == 0u && __atomic_compare_exchange_n(&gHookState, &st, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        for (unsigned i = 0; i < 222u; ++i) gHookTable[i] = vptr[(int)i - 2];
        gHookTable[46] = (uintptr_t)&intervalHook; /* slot 44 = setProperties */
        __atomic_store_n(&gOrigVptr, vptr, __ATOMIC_RELEASE);
        __atomic_store_n(&gHookState, 2u, __ATOMIC_RELEASE);
    } else {
        while (__atomic_load_n(&gHookState, __ATOMIC_ACQUIRE) != 2u) {}
        if (vptr != __atomic_load_n(&gOrigVptr, __ATOMIC_ACQUIRE)) return false;
    }
    __atomic_store_n((uintptr_t **)drv, gHookTable + 2, __ATOMIC_RELEASE);
    return true;
}

} // namespace

/* Wave 29u: 'ashd' IOUserClient required by CoreMotion CLOrientationNotifier
 * (AppleSPU.kext/PlugIns/AppleSPULib.plugin) on the 0x20/0x8a orientation device. */
class EldenSensorSpuClient final : public IOUserClient {
    OSDeclareDefaultStructors(EldenSensorSpuClient)
public:
    IOReturn clientClose() override {
        terminate();
        return kIOReturnSuccess;
    }

    IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *arguments,
                            IOExternalMethodDispatch *, OSObject *, void *) override {
        if (selector == 0u || selector == kEldenSpuSelOpen || selector == kEldenSpuSelClose) {
            if (arguments) {
                arguments->scalarOutputCount = 0;
                arguments->structureOutputSize = 0;
            }
            return kIOReturnSuccess;
        }
        if (selector != kEldenSpuSelCommand && selector != kEldenSpuSelConfig) {
            return kIOReturnUnsupported;
        }
        uint64_t cmd = (arguments && arguments->scalarInputCount) ? arguments->scalarInput[0] : 0;
        const uint8_t *inb = (arguments && arguments->structureInput && arguments->structureInputSize > 0u)
                             ? static_cast<const uint8_t *>(arguments->structureInput)
                             : nullptr;
        uint8_t *outb = (arguments && arguments->structureOutput && arguments->structureOutputSize > 0u)
                        ? static_cast<uint8_t *>(arguments->structureOutput)
                        : nullptr;
        uint32_t inSz = arguments ? (uint32_t)arguments->structureInputSize : 0u;
        uint32_t outCap = arguments ? (uint32_t)arguments->structureOutputSize : 0u;
        uint32_t outSz = 0u;
        if (arguments) arguments->scalarOutputCount = 0;

        if (selector == kEldenSpuSelCommand && cmd == kEldenSpuSelConfig && inb && inSz > 0u) {
            if (inb[0] == 0x04u) {
                uint32_t echo = inSz < 3u ? inSz : 3u;
                if (outb && outCap >= echo) {
                    for (uint32_t i = 0; i < echo; ++i) outb[i] = inb[i];
                    outSz = echo;
                }
            } else if (inb[0] == 0x02u && outb && outCap >= 10u) {
                /* Exact SwitchOrientationClient.cpp LastOrientation 10B reply: [0x02, orient, ts_le64] */
                uint64_t packed = __atomic_load_n(&gLastOrientPack, __ATOMIC_ACQUIRE);
                uint8_t orient = (uint8_t)(packed >> 56);
                uint64_t stamp = packed & ((1ULL << 56) - 1ULL);
                outb[0] = 0x02u;
                outb[1] = orient;
                for (unsigned i = 0; i < 8u; ++i) outb[2u + i] = (uint8_t)(stamp >> (8u * i));
                outSz = 10u;
            }
        }
        if (arguments) arguments->structureOutputSize = outSz;

        uint32_t n = __atomic_fetch_add(&gSpuClientLogs, 1u, __ATOMIC_RELAXED);
        if (n < 64u) {
            char hex[24] = "none";
            if (inb && inSz > 0u) {
                static const char kHex[] = "0123456789abcdef";
                uint32_t cnt = inSz > 8u ? 8u : inSz;
                for (uint32_t i = 0; i < cnt; ++i) {
                    hex[i * 2u] = kHex[inb[i] >> 4];
                    hex[i * 2u + 1u] = kHex[inb[i] & 0xfu];
                }
                hex[cnt * 2u] = '\0';
            }
            unsigned outOrient = (outb && outSz >= 2u) ? (unsigned)outb[1] : 0xffu;
            hlog("\nELDEN_MOTION_SPU selector=%u cmd=0x%llx in_bytes=%u in=[%s] out_bytes=%u out1=%u\n",
                 selector, (unsigned long long)cmd, inSz, hex, outSz, outOrient);
        }
        return kIOReturnSuccess;
    }
};
OSDefineMetaClassAndStructors(EldenSensorSpuClient, IOUserClient)

class EldenSensorPageHid final : public IOHIDDevice {
    OSDeclareDefaultStructors(EldenSensorPageHid)
    IOTimerEventSource *timer = nullptr;
    bool driverBound = false;
public:
    IOWorkLoop *loop = nullptr;
    IOService *driver = nullptr;
    uint64_t last_ticks = 0;
    uint32_t sequence = 0;
    uint32_t last_hz = 0;
    uint32_t closed = 0;
    unsigned kind = ELDEN_SENSOR_HID_ACCEL;

    IOWorkLoop *getWorkLoop() const override { return loop; }

    IOReturn newUserClient(task_t owner, void *security, UInt32 type,
                           OSDictionary *properties, IOUserClient **handler) override {
        if (kind == ELDEN_SENSOR_HID_ORIENT) {
            hlog("\nELDEN_MOTION_UC kind=%u type=0x%08x\n", kind, (unsigned)type);
        }
        if (kind != ELDEN_SENSOR_HID_ORIENT || type != kEldenSpuClientType) {
            return IOHIDDevice::newUserClient(owner, security, type, properties, handler);
        }
        auto *client = new EldenSensorSpuClient;
        if (!client) return kIOReturnNoMemory;
        if (!client->initWithTask(owner, security, type, properties) || !client->attach(this)) {
            client->release();
            return kIOReturnError;
        }
        if (!client->start(this)) {
            client->detach(this);
            client->release();
            return kIOReturnError;
        }
        *handler = client;
        return kIOReturnSuccess;
    }

    OSString *newTransportString() const override {
        return OSString::withCString("SPU");
    }

    OSString *newProductString() const override {
        if (kind == ELDEN_SENSOR_HID_ACCEL) return OSString::withCString("Elden Accelerometer");
        if (kind == ELDEN_SENSOR_HID_GYRO) return OSString::withCString("Elden Gyroscope");
        return OSString::withCString("Elden Device Orientation");
    }

    IOReturn newReportDescriptor(IOMemoryDescriptor **out) const override {
        if (!out) return kIOReturnBadArgument;
        *out = nullptr;
        uint8_t desc[ELDEN_SENSOR_MAX_DESC_BYTES];
        /* Wave 29x29: Restore with_kbd_prefix=1 (required on 21H461 for IOHIDEventDriver bind)
         * combined with IOHIDResource parent + SwitchHID 2-bank 11B + 10B LastOrientation. */
        size_t len = elden_sensor_hid_build_descriptor(kind, 1, desc, sizeof(desc));
        if (!len) return kIOReturnBadArgument;
        *out = IOBufferMemoryDescriptor::withBytes(desc, len, kIODirectionNone);
        return *out ? kIOReturnSuccess : kIOReturnNoMemory;
    }

    bool ensureDriverBound() {
        if (driverBound) {
            IORegistryEntry *drv = findEventDriver(this, 4);
            if (drv) {
                unsigned cl = countDriverClients(drv);
                unsigned prev = __atomic_exchange_n(&gStats[kind].clients, cl, __ATOMIC_ACQ_REL);
                if (kind == ELDEN_SENSOR_HID_ORIENT && prev == 0u && cl > 0u) {
                    requestOrientReplay();
                }
            }
            return true;
        }
        IORegistryEntry *drv = findEventDriver(this, 4);
        if (!drv) return false;
        stampEventDriver(drv, kind);
        bool hooked = false;
        if (kind == ELDEN_SENSOR_HID_ACCEL || kind == ELDEN_SENSOR_HID_GYRO) {
            IOService *svc = OSDynamicCast(IOService, drv);
            if (!svc) return false;
            hooked = installDriverIntervalHook(svc);
            svc->retain();
            __atomic_store_n(&driver, svc, __ATOMIC_RELEASE);
            /* Catch any ReportInterval set by CoreMotion before hook install. */
            OSObject *val = svc->copyProperty("ReportInterval");
            OSNumber *num = OSDynamicCast(OSNumber, val);
            uint32_t hz = 0;
            if (num && elden_motion_hid_interval(num->unsigned64BitValue(), &hz) == 0 &&
                hz != last_hz && gProducer.demand) {
                int drc = gProducer.demand(gProducer.context, gProducer.owner, gProducer.epoch, kind + 1u, hz);
                if (drc == 0) {
                    last_hz = hz;
                    hlog("\nELDEN_MOTION_HID interval-catch kind=%u(%s) hz=%u\n", kind, kindName(kind), hz);
                }
            }
            OSSafeReleaseNULL(val);
        }
        driverBound = true;
        unsigned cl = countDriverClients(drv);
        __atomic_store_n(&gStats[kind].bound, 1u, __ATOMIC_RELEASE);
        __atomic_store_n(&gStats[kind].clients, cl, __ATOMIC_RELEASE);
        if (kind == ELDEN_SENSOR_HID_ORIENT && cl > 0u && __atomic_load_n(&gOrientDelivered, __ATOMIC_ACQUIRE)) {
            requestOrientReplay();
        }
        hlog("\nELDEN_MOTION_HID driver-bound kind=%u(%s) clients=%u hooked=%u\n",
             kind, kindName(kind), cl, (unsigned)hooked);
        return true;
    }

    static void onTick(OSObject *owner, IOTimerEventSource *src) {
        auto *self = OSDynamicCast(EldenSensorPageHid, owner);
        if (!self || __atomic_load_n(&self->closed, __ATOMIC_ACQUIRE)) return;
        if (!self->ensureDriverBound()) {
            src->setTimeoutMS(eldenSensorPollMs(kEldenSensorBindNormalMs, kEldenSensorBindDarkMs));
            return;
        }
        if (self->kind == ELDEN_SENSOR_HID_ORIENT &&
            gOrientState.state > ELDEN_ORIENT_UNKNOWN) {
            uint64_t baseMs = __atomic_load_n(&gMotionFirstSampleMs, __ATOMIC_ACQUIRE);
            uint64_t tickNowMs = now_ms_monotonic();
            if (baseMs == 0) {
                src->setTimeoutMS(eldenSensorPollMs(kEldenSensorWaitNormalMs, kEldenSensorWaitDarkMs));
                return;
            }
            if (!__atomic_load_n(&gOrientDelivered, __ATOMIC_ACQUIRE)) {
                uint8_t report[ELDEN_SENSOR_ORIENT_REPORT_BYTES];
                uint64_t ts = mach_absolute_time();
                if (ts <= gOrientLastTs) ts = gOrientLastTs + 1ULL;
                uint32_t bank = __atomic_load_n(&gOrientBank, __ATOMIC_ACQUIRE) & 1u;
                if (elden_sensor_hid_encode_orient(gOrientState.state, bank, ts, report)) {
                    IOReturn rc = self->sendLocked(report, sizeof(report));
                    if (rc == kIOReturnSuccess) {
                        gOrientLastTs = ts;
                        __atomic_store_n(&gOrientBank, bank ^ 1u, __ATOMIC_RELEASE);
                        __atomic_store_n(&gLastOrientPack, ((uint64_t)(uint8_t)gOrientState.state << 56) | (ts & ((1ULL << 56) - 1ULL)), __ATOMIC_RELEASE);
                        __atomic_store_n(&gOrientDelivered, 1u, __ATOMIC_RELEASE);
                        gOrientLastKeepaliveMs = now_ms_monotonic();
                        hlog("\nELDEN_MOTION_HID orient-initial state=%d(%s) bank=%u\n",
                             gOrientState.state, elden_orient_name(gOrientState.state), bank);
                    }
                }
            }
            /* Wave 29x22: Removed kPostSpuDelaysMs + 12s orient-replay clr(flags=0) spam
             * that interrupted iPadOS rotation animations mid-flight. */
        }
        src->setTimeoutMS(1000);
    }

    bool start(IOService *provider) override {
        loop = IOWorkLoop::workLoop();
        if (!loop) return false;
        /* Wave 29x29: Restore HIDDefaultBehavior=true + Built-In=true for IOHIDEventDriver bind. */
        if (!setProperty("HIDDefaultBehavior", kOSBooleanTrue) ||
            !setProperty("Built-In", kOSBooleanTrue)) {
            return false;
        }
        if (kind == ELDEN_SENSOR_HID_ORIENT) {
            OSDictionary *types = OSDictionary::withCapacity(1);
            OSString *path = OSString::withCString(kEldenSpuPluginPath);
            bool spuOk = types && path && types->setObject(kEldenSpuPluginType, path) &&
                         setProperty("IOCFPlugInTypes", types) &&
                         setProperty("NativeSandboxGrantProcess", kEldenSpuSandboxGrant);
            OSSafeReleaseNULL(types);
            OSSafeReleaseNULL(path);
            if (!spuOk) return false;
        }
        if (!IOHIDDevice::start(provider)) return false;
        timer = IOTimerEventSource::timerEventSource(this, &EldenSensorPageHid::onTick);
        if (!timer || loop->addEventSource(timer) != kIOReturnSuccess) {
            OSSafeReleaseNULL(timer);
            IOHIDDevice::stop(provider);
            return false;
        }
        timer->setTimeoutMS(eldenSensorPollMs(kEldenSensorBindNormalMs, kEldenSensorBindDarkMs));
        return true;
    }

    IOReturn sendLocked(const uint8_t *bytes, uint32_t length) {
        if (__atomic_load_n(&closed, __ATOMIC_ACQUIRE)) return kIOReturnNotReady;
        if (!ensureDriverBound()) {
            __atomic_add_fetch(&gStats[kind].dropped_no_driver, 1u, __ATOMIC_RELAXED);
            return kIOReturnNotReady;
        }
        IOBufferMemoryDescriptor *buf = IOBufferMemoryDescriptor::withBytes(bytes, length, kIODirectionNone);
        IOReturn rc = buf ? handleReport(buf, 0, 0) : kIOReturnNoMemory;
        OSSafeReleaseNULL(buf);
        __atomic_store_n(&gStats[kind].last_rc, (uint32_t)rc, __ATOMIC_RELAXED);
        if (rc == kIOReturnSuccess) {
            __atomic_add_fetch(&gStats[kind].sent, 1u, __ATOMIC_RELAXED);
        } else {
            __atomic_add_fetch(&gStats[kind].errors, 1u, __ATOMIC_RELAXED);
        }
        return rc;
    }

    static IOReturn sendAction(OSObject *owner, void *arg, void *, void *, void *) {
        auto *self = OSDynamicCast(EldenSensorPageHid, owner);
        auto *r = static_cast<ReportArg *>(arg);
        if (!self || !r || !r->bytes || !r->length) return kIOReturnBadArgument;
        return self->sendLocked(r->bytes, r->length);
    }

    IOReturn submitReport(const uint8_t *bytes, uint32_t length) {
        if (!loop || __atomic_load_n(&closed, __ATOMIC_ACQUIRE)) return kIOReturnNotReady;
        ReportArg arg = { bytes, length };
        return loop->runAction(&EldenSensorPageHid::sendAction, this, &arg);
    }

    IOReturn dispatchSampleLocked(const EldenMotionSample *s) {
        if (!s || __atomic_load_n(&closed, __ATOMIC_ACQUIRE) || s->kind != kind + 1u) {
            return kIOReturnNotReady;
        }
        if (!ensureDriverBound()) {
            __atomic_add_fetch(&gStats[kind].dropped_no_driver, 1u, __ATOMIC_RELAXED);
            return kIOReturnNotReady;
        }
        IOService *drv = __atomic_load_n(&driver, __ATOMIC_ACQUIRE);
        if (!drv) {
            __atomic_add_fetch(&gStats[kind].dropped_no_driver, 1u, __ATOMIC_RELAXED);
            return kIOReturnNotReady;
        }
        if (s->suid.low != gProducer.suid[kind].low || s->suid.high != gProducer.suid[kind].high) {
            return kIOReturnNotPermitted;
        }
        if (!s->timestamp_ticks || s->timestamp_ticks <= last_ticks || sequence == UINT32_MAX) {
            return kIOReturnNotPermitted;
        }
        EldenMotionHidEvent ev = {};
        uint32_t nextSeq = sequence + 1u;
        if (elden_motion_hid_event(s, gProducer.negate_axes[kind], nextSeq, &ev) != 0) {
            __atomic_add_fetch(&gStats[kind].errors, 1u, __ATOMIC_RELAXED);
            return kIOReturnBadArgument;
        }
        /* Wave 29x15: Send 7B Report 4 (accel) / Report 6 (gyro) via handleReport() like UniXNU-gts7xlwifi */
        uint8_t report[ELDEN_SENSOR_ACCEL_REPORT_BYTES];
        size_t rlen = (kind == ELDEN_SENSOR_HID_ACCEL)
                      ? elden_sensor_hid_encode_accel(ev.q16, report)
                      : elden_sensor_hid_encode_gyro(ev.q16, report);
        if (!rlen) {
            __atomic_add_fetch(&gStats[kind].errors, 1u, __ATOMIC_RELAXED);
            return kIOReturnBadArgument;
        }
        IOReturn rc = sendLocked(report, (uint32_t)rlen);
        if (rc != kIOReturnSuccess) return rc;
        sequence = nextSeq;
        last_ticks = s->timestamp_ticks;
        return kIOReturnSuccess;
    }

    static IOReturn dispatchAction(OSObject *owner, void *arg, void *, void *, void *) {
        auto *self = OSDynamicCast(EldenSensorPageHid, owner);
        auto *s = static_cast<const EldenMotionSample *>(arg);
        return self ? self->dispatchSampleLocked(s) : kIOReturnBadArgument;
    }

    IOReturn submitSample(const EldenMotionSample *s) {
        if (!loop || !s || __atomic_load_n(&closed, __ATOMIC_ACQUIRE)) return kIOReturnNotReady;
        return loop->runAction(&EldenSensorPageHid::dispatchAction, this, const_cast<EldenMotionSample *>(s));
    }

    static IOReturn demandAction(OSObject *owner, void *drvObj, void *propsObj, void *, void *);

    static IOReturn closeAction(OSObject *owner, void *, void *, void *, void *) {
        auto *self = OSDynamicCast(EldenSensorPageHid, owner);
        if (!self) return kIOReturnBadArgument;
        __atomic_store_n(&self->closed, 1u, __ATOMIC_RELEASE);
        if (self->timer) self->timer->cancelTimeout();
        return kIOReturnSuccess;
    }

    void quiesce() {
        __atomic_store_n(&closed, 1u, __ATOMIC_RELEASE);
        if (loop) (void)loop->runAction(&EldenSensorPageHid::closeAction, this);
    }

    void stop(IOService *provider) override {
        __atomic_store_n(&closed, 1u, __ATOMIC_RELEASE);
        if (timer) {
            timer->cancelTimeout();
            if (loop) loop->removeEventSource(timer);
            OSSafeReleaseNULL(timer);
        }
        IOHIDDevice::stop(provider);
    }

    void free() override {
        OSSafeReleaseNULL(driver);
        OSSafeReleaseNULL(loop);
        IOHIDDevice::free();
    }
};

OSDefineMetaClassAndStructors(EldenSensorPageHid, IOHIDDevice)

namespace {
static EldenSensorPageHid *gDevices[ELDEN_SENSOR_HID_COUNT] = {};
static uint32_t gOrientReplayPending = 0;

static void requestOrientReplay(void) {
    __atomic_store_n(&gOrientReplayPending, 1u, __ATOMIC_RELEASE);
}
}

namespace {
static IOReturn intervalHook(IOService *drv, OSObject *object) {
    EldenSensorPageHid *dev = nullptr;
    for (unsigned i = 0; i < 2u; ++i) {
        auto *p = __atomic_load_n(&gDevices[i], __ATOMIC_ACQUIRE);
        if (p && __atomic_load_n(&p->driver, __ATOMIC_ACQUIRE) == drv) {
            dev = p;
            break;
        }
    }
    if (!dev || !dev->loop) {
        return ((MotionSetPropertiesFn)ELDEN_MOTION_DRIVER_SET_PROPERTIES)(drv, object);
    }
    return dev->loop->runAction(&EldenSensorPageHid::demandAction, dev, drv, object);
}
} // namespace

IOReturn EldenSensorPageHid::demandAction(OSObject *owner, void *drvObj, void *propsObj, void *, void *) {
    auto *dev = OSDynamicCast(EldenSensorPageHid, owner);
    auto *drv = static_cast<IOService *>(drvObj);
    auto *obj = static_cast<OSObject *>(propsObj);
    if (!dev || __atomic_load_n(&dev->driver, __ATOMIC_ACQUIRE) != drv ||
        __atomic_load_n(&dev->closed, __ATOMIC_ACQUIRE) || __atomic_load_n(&gStopping, __ATOMIC_ACQUIRE)) {
        return kIOReturnNotReady;
    }
    OSDictionary *dict = OSDynamicCast(OSDictionary, obj);
    OSObject *val = dict ? dict->getObject("ReportInterval") : nullptr;
    uint32_t hz = dev->last_hz;
    uint64_t intervalUs = 0;
    if (val) {
        auto *num = OSDynamicCast(OSNumber, val);
        if (!num) return kIOReturnBadArgument;
        intervalUs = num->unsigned64BitValue();
        if (elden_motion_hid_interval(intervalUs, &hz) != 0) return kIOReturnBadArgument;
        uint32_t eff_hz = hz;
        if ((dev->kind == ELDEN_SENSOR_HID_ACCEL || dev->kind == ELDEN_SENSOR_HID_GYRO) && eff_hz == 0u &&
            __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_ORIENT], __ATOMIC_ACQUIRE) != nullptr) {
            eff_hz = 25u;
        }
        int drc = gProducer.demand(gProducer.context, gProducer.owner, gProducer.epoch, dev->kind + 1u, eff_hz);
        if (drc == EldenMotionPeer && eff_hz > 100u) {
            /* Gracefully clamp if iOS asks > sensor max rate (e.g. 400Hz on 200Hz ICM-4x6xa). */
            static const uint32_t kFallbacks[] = { 200u, 100u, 50u, 10u };
            for (unsigned f = 0; f < 4u && drc != 0; ++f) {
                if (kFallbacks[f] < eff_hz) {
                    drc = gProducer.demand(gProducer.context, gProducer.owner, gProducer.epoch, dev->kind + 1u, kFallbacks[f]);
                    if (drc == 0) { hz = kFallbacks[f]; eff_hz = kFallbacks[f]; }
                }
            }
        }
        if (drc != 0) return kIOReturnNotReady;
        hlog("\nELDEN_MOTION_HID interval kind=%u(%s) us=%llu hz=%u->%u eff=%u\n",
             dev->kind, kindName(dev->kind), (unsigned long long)intervalUs, dev->last_hz, hz, eff_hz);
    }
    IOReturn rc = ((MotionSetPropertiesFn)ELDEN_MOTION_DRIVER_SET_PROPERTIES)(drv, obj);
    if (rc == kIOReturnSuccess) {
        dev->last_hz = hz;
    } else if (val) {
        uint32_t prev_eff = dev->last_hz;
        if ((dev->kind == ELDEN_SENSOR_HID_ACCEL || dev->kind == ELDEN_SENSOR_HID_GYRO) && prev_eff == 0u &&
            __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_ORIENT], __ATOMIC_ACQUIRE) != nullptr) {
            prev_eff = 25u;
        }
        (void)gProducer.demand(gProducer.context, gProducer.owner, gProducer.epoch, dev->kind + 1u, prev_eff);
    }
    return rc;
}

extern "C" int elden_motion_native_hid_start(const EldenMotionNativeProducer *p) {
    if (!p || !p->demand || ml_at_interrupt_context()) return -22;
    uint32_t expected = 0;
    if (!__atomic_compare_exchange_n(&gStarted, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return -16;
    }
    gProducer = *p;
    elden_orient_init(&gOrientState);
    __atomic_store_n(&gStopping, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gOrientDelivered, 0u, __ATOMIC_RELEASE);
    gOrientLastKeepaliveMs = 0;

    hlog("\nELDEN_MOTION_EMO2 hid-start accel_suid=%016llx:%016llx gyro_suid=%016llx:%016llx\n",
         (unsigned long long)p->suid[0].high, (unsigned long long)p->suid[0].low,
         (unsigned long long)p->suid[1].high, (unsigned long long)p->suid[1].low);

    /* Wave 29x35: Publish IOMFBNumLayers = {MaxNumLayers: 1} on NativeLegacyDisplay
     * (exact gts7xlwifi/NativeLegacyDisplay.cpp:551 + ios-on-switch-lmao:6191 fix).
     * Forces CoreAnimation to composite rotated landscape layers into layer 0 instead
     * of detaching them to a nonexistent IOSurfaceAccelerator/overlay (black screen!). */
    if (OSDictionary *dm = IOService::serviceMatching("NativeLegacyDisplay")) {
        if (IOService *disp = IOService::waitForMatchingService(dm, 1000000000ULL)) {
            OSDictionary *layers = OSDictionary::withCapacity(1);
            OSNumber *count = OSNumber::withNumber(1ULL, 32);
            bool ok = layers && count && layers->setObject("MaxNumLayers", count) &&
                      disp->setProperty("IOMFBNumLayers", layers);
            hlog("\nELDEN_DISPLAY_ONE_LAYER ok=%u\n", (unsigned)ok);
            OSSafeReleaseNULL(count);
            OSSafeReleaseNULL(layers);
            disp->release();
        }
        dm->release();
    }

    kern_return_t k1 = OSKextLoadKextWithIdentifier("com.apple.iokit.IOHIDFamily");
    kern_return_t k2 = OSKextLoadKextWithIdentifier("com.apple.iokit.IOHIDEventDriver");
    void *modHandle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!modHandle) {
        hlog("\nELDEN_MOTION_HID preModLoad failed k1=%x k2=%x\n", (unsigned)k1, (unsigned)k2);
        return -19;
    }
    elden_sensor_page_hid_static_init();
    kern_return_t postRc = OSMetaClass::postModLoad(modHandle);
    if (postRc != KERN_SUCCESS) {
        hlog("\nELDEN_MOTION_HID postModLoad failed rc=%x\n", (unsigned)postRc);
        return -19;
    }

    IOService *resource = nullptr;
    OSDictionary *hidMatch = IOService::serviceMatching("IOHIDResource");
    if (hidMatch) {
        resource = IOService::waitForMatchingService(hidMatch, 5000000000ULL);
        hidMatch->release();
    }
    const bool usedHidResource = (resource != nullptr);
    if (!resource) {
        resource = IOService::getResourceService();
        if (resource) resource->retain();
    }
    if (!resource) {
        hlog("\nELDEN_MOTION_HID getResourceService returned null\n");
        return -19;
    }

    unsigned pubCount = 0;
    for (unsigned k = 0; k < ELDEN_SENSOR_HID_COUNT; ++k) {
        auto *dev = new EldenSensorPageHid;
        if (!dev) continue;
        dev->kind = k;
        if (!dev->init() || !dev->attach(resource) || !dev->start(resource)) {
            dev->detach(resource);
            dev->release();
            hlog("\nELDEN_MOTION_HID publish-failed kind=%u(%s)\n", k, kindName(k));
            continue;
        }
        __atomic_store_n(&gDevices[k], dev, __ATOMIC_RELEASE);
        __atomic_store_n(&gStats[k].published, 1u, __ATOMIC_RELEASE);
        ++pubCount;
    }
    resource->release();
    hlog("\nELDEN_MOTION_HID published=%u/3 parent=%s accel=0xff00/0x03 gyro=0xff00/0x09 orient=0x20/0x8a(switch-11b-2bank)\n",
         pubCount, usedHidResource ? "IOHIDResource" : "IOResources");
    return pubCount == ELDEN_SENSOR_HID_COUNT ? 0 : -19;
}

extern "C" int elden_motion_native_hid_bind(uint64_t owner, uint64_t epoch) {
    if (!__atomic_load_n(&gStarted, __ATOMIC_ACQUIRE)) return -19;
    if (owner != gProducer.owner || epoch != gProducer.epoch) return -116;
    uint32_t expected = 0;
    if (__atomic_compare_exchange_n(&gBoundDemand, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        int rc1 = gProducer.demand(gProducer.context, owner, epoch, EldenMotionAccel, 10u);
        int rc2 = gProducer.demand(gProducer.context, owner, epoch, EldenMotionGyro, 10u);
        auto *adev = __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_ACCEL], __ATOMIC_ACQUIRE);
        auto *gdev = __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_GYRO], __ATOMIC_ACQUIRE);
        if (adev && rc1 == 0) adev->last_hz = 10u;
        if (gdev && rc2 == 0) gdev->last_hz = 10u;
        hlog("\nELDEN_MOTION_EMO2 hid-bind demand10hz accel_rc=%d gyro_rc=%d\n", rc1, rc2);
    }
    return 1;
}

extern "C" int elden_motion_native_hid_packet(const EldenMotionSample *s) {
    if (!s) return -22;
    if (__atomic_load_n(&gStopping, __ATOMIC_ACQUIRE)) return 0;

    if (s->kind == EldenMotionAccel) {
        uint32_t cnt = __atomic_add_fetch(&gAccelSamples, 1u, __ATOMIC_ACQ_REL);
        int32_t axis = 0;
        (void)elden_motion_rotation(&gLegacyRotation, s, 300000u, &axis);

        auto *dev = __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_ACCEL], __ATOMIC_ACQUIRE);
        if (dev) (void)dev->submitSample(s);

        int32_t oq16[3] = { s->q16[0], s->q16[1], s->q16[2] };
        uint8_t neg = gProducer.negate_axes[ELDEN_SENSOR_HID_ACCEL];
        for (unsigned i = 0; i < 3u; ++i) {
            if ((neg & (1u << i)) && oq16[i] != INT32_MIN) oq16[i] = -oq16[i];
        }

        uint64_t nowMs = now_ms_monotonic();
        uint64_t zeroBase = 0;
        if (nowMs > 0) {
            __atomic_compare_exchange_n(&gMotionFirstSampleMs, &zeroBase, nowMs, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        }
        uint64_t baseMs = __atomic_load_n(&gMotionFirstSampleMs, __ATOMIC_ACQUIRE);
        int changed = elden_orient_update(&gOrientState, oq16[0], oq16[1], oq16[2], nowMs);
        auto *odev = __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_ORIENT], __ATOMIC_ACQUIRE);
        if (odev && gOrientState.state > ELDEN_ORIENT_UNKNOWN && baseMs != 0) {
            static bool gOrientWasScreenOff = false;
            bool screenOffNow = (&elden_screen_off_state != nullptr) &&
                ((__atomic_load_n(&elden_screen_off_state, __ATOMIC_ACQUIRE) & 1u) != 0u);
            if (gOrientWasScreenOff && !screenOffNow) {
                requestOrientReplay();
            }
            gOrientWasScreenOff = screenOffNow;
            bool delivered = __atomic_load_n(&gOrientDelivered, __ATOMIC_ACQUIRE) != 0;
            bool replayReq = __atomic_exchange_n(&gOrientReplayPending, 0u, __ATOMIC_ACQ_REL) != 0;
            if (changed > 0 || !delivered || replayReq) {
                uint8_t orep[ELDEN_SENSOR_ORIENT_REPORT_BYTES];
                uint64_t ots = mach_absolute_time();
                if (ots <= gOrientLastTs) ots = gOrientLastTs + 1ULL;
                uint32_t bank = __atomic_load_n(&gOrientBank, __ATOMIC_ACQUIRE) & 1u;
                if (elden_sensor_hid_encode_orient(gOrientState.state, bank, ots, orep)) {
                    IOReturn orc = odev->submitReport(orep, sizeof(orep));
                    if (orc == kIOReturnSuccess) {
                        gOrientLastTs = ots;
                        __atomic_store_n(&gOrientBank, bank ^ 1u, __ATOMIC_RELEASE);
                        __atomic_store_n(&gLastOrientPack, ((uint64_t)(uint8_t)gOrientState.state << 56) | (ots & ((1ULL << 56) - 1ULL)), __ATOMIC_RELEASE);
                        __atomic_store_n(&gOrientDelivered, 1u, __ATOMIC_RELEASE);
                        gOrientLastKeepaliveMs = nowMs;
                        if (changed > 0) {
                            hlog("\nELDEN_MOTION_HID orient-change state=%d(%s) bank=%u ts=%llu\n",
                                 changed, elden_orient_name(changed), bank, (unsigned long long)ots);
                        } else if (replayReq) {
                            uint32_t rn = __atomic_fetch_add(&gOrientReplayLogs, 1u, __ATOMIC_RELAXED);
                            if (rn < 16u) {
                                hlog("\nELDEN_MOTION_HID orient-replay state=%d(%s) bank=%u sent=%u rc=%x\n",
                                     gOrientState.state, elden_orient_name(gOrientState.state), bank,
                                     gStats[ELDEN_SENSOR_HID_ORIENT].sent, (unsigned)orc);
                            }
                        }
                    }
                }
            }
        }

        if (cnt <= 8u || (cnt % 50u == 0u)) {
            int64_t x = s->q16[0], y = s->q16[1], z = s->q16[2];
            uint64_t mag_q16 = isqrt64((uint64_t)(x * x + y * y + z * z));
            uint32_t mag_mms2 = (uint32_t)((mag_q16 * 1000ULL) >> 16);
            hlog("\nELDEN_MOTION_EMO2 sample kind=accel n=%u q16=%d,%d,%d mag_mms2=%u ts=%llu rot=%d\n",
                 cnt, s->q16[0], s->q16[1], s->q16[2], mag_mms2,
                 (unsigned long long)s->timestamp_ticks, axis);
        }
        if (cnt == 10u || (cnt % 50u == 0u)) {
            hlog("\nELDEN_MOTION_HID stats pub=%u/%u/%u bound=%u/%u/%u sent=%u/%u/%u err=%u/%u/%u drop=%u/%u/%u orient=%d(%s) cl=%u/%u/%u\n",
                 gStats[0].published, gStats[1].published, gStats[2].published,
                 gStats[0].bound, gStats[1].bound, gStats[2].bound,
                 gStats[0].sent, gStats[1].sent, gStats[2].sent,
                 gStats[0].errors, gStats[1].errors, gStats[2].errors,
                 gStats[0].dropped_no_driver, gStats[1].dropped_no_driver, gStats[2].dropped_no_driver,
                 gOrientState.state, elden_orient_name(gOrientState.state),
                 gStats[0].clients, gStats[1].clients, gStats[2].clients);
        }
    } else if (s->kind == EldenMotionGyro) {
        uint32_t cnt = __atomic_add_fetch(&gGyroSamples, 1u, __ATOMIC_ACQ_REL);
        auto *dev = __atomic_load_n(&gDevices[ELDEN_SENSOR_HID_GYRO], __ATOMIC_ACQUIRE);
        if (dev) (void)dev->submitSample(s);
        if (cnt <= 8u || (cnt % 50u == 0u)) {
            hlog("\nELDEN_MOTION_EMO2 sample kind=gyro n=%u q16=%d,%d,%d ts=%llu\n",
                 cnt, s->q16[0], s->q16[1], s->q16[2],
                 (unsigned long long)s->timestamp_ticks);
        }
    }
    return 0;
}

extern "C" int elden_motion_native_hid_stop(uint64_t owner, uint64_t epoch) {
    __atomic_store_n(&gStopping, 1u, __ATOMIC_RELEASE);
    for (unsigned k = 0; k < ELDEN_SENSOR_HID_COUNT; ++k) {
        auto *dev = __atomic_load_n(&gDevices[k], __ATOMIC_ACQUIRE);
        if (dev) dev->quiesce();
    }
    if (__atomic_load_n(&gStarted, __ATOMIC_ACQUIRE) &&
        owner == gProducer.owner && epoch == gProducer.epoch && gProducer.demand) {
        (void)gProducer.demand(gProducer.context, owner, epoch, EldenMotionAccel, 0u);
        (void)gProducer.demand(gProducer.context, owner, epoch, EldenMotionGyro, 0u);
    }
    hlog("\nELDEN_MOTION_HID stop pub=%u/%u/%u bound=%u/%u/%u sent=%u/%u/%u err=%u/%u/%u orient=%d(%s) samples=%u/%u\n",
         gStats[0].published, gStats[1].published, gStats[2].published,
         gStats[0].bound, gStats[1].bound, gStats[2].bound,
         gStats[0].sent, gStats[1].sent, gStats[2].sent,
         gStats[0].errors, gStats[1].errors, gStats[2].errors,
         gOrientState.state, elden_orient_name(gOrientState.state),
         __atomic_load_n(&gAccelSamples, __ATOMIC_ACQUIRE),
         __atomic_load_n(&gGyroSamples, __ATOMIC_ACQUIRE));
    return 0;
}
