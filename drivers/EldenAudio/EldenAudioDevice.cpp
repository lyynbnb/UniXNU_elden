// SPDX-License-Identifier: BSD-2-Clause-Patent
//
// Y700 Elden (TB322FC / SM8750) Wave 40 Stage 1-2 Audio Service:
//   - Default elden-audio=0: zero overhead (probe/boot_init returns 0 immediately).
//   - elden-audio=1: read-only survey of Wave 36 SMMU ADSP 4/4 bypass + CDSP
//     0x9da00000 WC carveout contract + EldenAudioSafetyGate (-30 dB / audio_out=0).
//   - elden-audio=2: Null-transport IOAudio2Device ("Speaker" stereo 48 kHz S16
//     with silent 2-ch TapStream 'taps'=1 + "Hawking" mono 48 kHz S16 silent
//     input 'phki') runtime-reparented under 21H461 IOAudio2Family
//     NOTE (CoreAudio 19.2 MHz vs 24 MHz host clock): framesToAbsolute() uses
//     XNU's true 19.2 MHz SM8750P arch timer; 21H461 audiomxd hardcodes 24 MHz
//     in AudioGetHostClockFrequency() (1.25x ratio on non-Apple SoCs).
//     (IOAudio2Device -> IOService, IOAudio2DeviceUserClient -> IOUserClient),
//     with elden_audio_gate_process_frame() welded in null_play() (forced mute,
//     audio_out=0, 0 AW88461 I2C writes).
//
// Pure scalar ARM64 (-mgeneral-regs-only, 0 FP/SIMD).
// Zero static global C++ constructors; OSDefineMetaClassAndStructors is stripped
// by UniXNU's standard --remove-section=__DATA,__mod_init_func link step.
#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/OSKextLib.h>
#include <kern/clock.h>
#include <kern/ipc_mig.h>
#include <kern/thread.h>
#include <mach/message.h>
#include <pexpert/pexpert.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "AudioPcm.h"

extern "C" {
volatile uint32_t elden_audio_dev_out_running = 0u;
volatile uint32_t elden_audio_dev_in_running = 0u;
volatile uint32_t elden_audio_dev_clients = 0u;
volatile uint64_t elden_audio_dev_periods = 0ull;
volatile uint64_t elden_audio_dev_late = 0ull;
volatile uint64_t elden_audio_dev_played = 0ull;
volatile uint64_t elden_audio_dev_captured = 0ull;
volatile uint64_t elden_audio_dev_last_selector = 0ull;
volatile uint64_t elden_audio_dev_selectors = 0ull;
volatile uint64_t elden_audio_dev_bad_selectors = 0ull;
volatile uint64_t elden_audio_dev_maps = 0ull;
volatile int      elden_audio_dev_family_status = -1;
volatile int      elden_audio_dev_hog_owner = -1;
volatile int      elden_audio_dev_stage = 0;
}

namespace {

enum : uint32_t {
    Rate               = ELDEN_AUDIO_RATE,
    RingFrames         = ELDEN_AUDIO_RING_FRAMES,
    PeriodFrames       = ELDEN_AUDIO_PERIOD_FRAMES,
    ZeroTimePeriod     = ELDEN_AUDIO_ZERO_TIME_PERIOD,
    EngineLatency      = ELDEN_AUDIO_ENGINE_LATENCY,
    SafetyOffset       = ELDEN_AUDIO_SAFETY_OFFSET,
    OutputChannels     = ELDEN_AUDIO_OUTPUT_CHANNELS,
    InputChannels      = ELDEN_AUDIO_INPUT_CHANNELS,
    StreamID           = 1u,
    TapStreamID        = 2u,
    ClockDomainSpeaker = 1u,
    ClockDomainHawking = 3u,          /* Distinct non-zero domain for Hawking input */
    TransportBuiltIn   = 0x626c746eu, /* 'bltn' */
    FormatLinearPCM    = 0x6c70636du, /* 'lpcm' */
    FlagsS16           = 0x4u | 0x8u, /* signed integer, packed, little-endian */
    TerminalSpeaker    = 0x73706b72u, /* 'spkr' */
    TerminalMicrophone = 0x6d696372u, /* 'micr' */
    TerminalTap        = 0x74617073u, /* 'taps' */
    PortHawking        = 0x70686b69u, /* 'phki' */
    StatusType         = 0u,
    StreamMemory       = 0x10000000u,
    ControlVolume      = ELDEN_AUDIO_CTRL_ID_VOLUME,
    ControlMute        = ELDEN_AUDIO_CTRL_ID_MUTE,
    EventCval          = 0x6376616cu, /* 'cval' */
    EventCrng          = 0x63726e67u, /* 'crng' */
};

struct EngineStatus {
    volatile uint64_t sampleTime;
    volatile uint64_t hostTime;
    volatile uint64_t seed;
    volatile uint64_t reserved;
    volatile uint64_t writeEnd;
};
static_assert(sizeof(EngineStatus) >= 0x28, "IOAudio2EngineStatus ABI >= 0x28 bytes");
static_assert(RingFrames % PeriodFrames == 0u, "period divides ring");

struct EldenAudio2ControlNotification {
    uint32_t controlID;
    uint32_t event;
    int32_t  value;
    uint32_t reserved[5];
};
struct EldenAudio2NotificationMessage {
    mach_msg_header_t header;
    uint32_t reserved;
    uint32_t count;
    EldenAudio2ControlNotification entry;
};
static_assert(sizeof(EldenAudio2ControlNotification) == 32u, "IOAudio2 control record ABI");
static_assert(sizeof(EldenAudio2NotificationMessage) == sizeof(mach_msg_header_t) + 40u, "IOAudio2 notify ABI");

constexpr int64_t fixed64(uint32_t hz) { return int64_t(hz) << 32; }
constexpr IOOptionBits kSharedMemOpts = IOOptionBits(kIODirectionInOut) | IOOptionBits(kIOMemoryKernelUserShared);

const EldenPcmTransport *gTransport = nullptr;
IOLock *gTransportLock = nullptr;
bool gOutRunning = false;
bool gInRunning = false;

static const char *levelKey(bool isInput) {
    return isInput ? "elden-audio-input-level" : "elden-audio-volume";
}
static const char *muteKey(bool isInput) {
    return isInput ? "elden-audio-input-mute" : "elden-audio-mute";
}

static void transportSet(bool output, bool running) {
    if (!gTransportLock || !gTransport) return;
    IOLockLock(gTransportLock);
    if (output) gOutRunning = running; else gInRunning = running;
    elden_audio_dev_out_running = gOutRunning ? 1u : 0u;
    elden_audio_dev_in_running = gInRunning ? 1u : 0u;
    if (gTransport->running) {
        gTransport->running(gTransport->context, gOutRunning ? 1 : 0, gInRunning ? 1 : 0);
    }
    IOLockUnlock(gTransportLock);
}

static uint64_t framesToAbsolute(uint64_t frames) {
    uint64_t t = 0ull;
    nanoseconds_to_absolutetime(elden_audio_frames_to_ns(frames), &t);
    return t;
}

static void setNumber(OSDictionary *d, const char *key, uint64_t value, unsigned bits = 32u) {
    if (OSNumber *n = OSNumber::withNumber(value, bits)) {
        d->setObject(key, n);
        n->release();
    }
}
static void setNumber(IORegistryEntry *e, const char *key, uint64_t value, unsigned bits = 32u) {
    if (OSNumber *n = OSNumber::withNumber(value, bits)) {
        e->setProperty(key, n);
        n->release();
    }
}
static void setBool(OSDictionary *d, const char *key, bool value) {
    d->setObject(key, value ? kOSBooleanTrue : kOSBooleanFalse);
}

static OSDictionary *makeFormat(uint32_t channels) {
    OSDictionary *f = OSDictionary::withCapacity(8);
    if (!f) return nullptr;
    setNumber(f, "sample rate", uint64_t(fixed64(Rate)), 64u);
    setNumber(f, "format ID", FormatLinearPCM);
    setNumber(f, "format flags", FlagsS16);
    setNumber(f, "bytes per packet", 2u * channels);
    setNumber(f, "frames per packet", 1u);
    setNumber(f, "bytes per frame", 2u * channels);
    setNumber(f, "channels per frame", channels);
    setNumber(f, "bits per channel", 16u);
    return f;
}

static OSArray *makeStreams(uint32_t id, uint32_t channels, uint32_t terminal, bool isTap = false) {
    OSDictionary *stream = OSDictionary::withCapacity(12);
    OSDictionary *current = makeFormat(channels);
    OSDictionary *range = makeFormat(channels);
    OSArray *available = OSArray::withCapacity(1);
    OSArray *list = OSArray::withCapacity(1);
    if (stream && current && range && available && list) {
        setNumber(range, "min sample rate", uint64_t(fixed64(Rate)), 64u);
        setNumber(range, "max sample rate", uint64_t(fixed64(Rate)), 64u);
        available->setObject(range);
        setNumber(stream, "stream ID", id);
        setNumber(stream, "starting channel", 1u);
        setNumber(stream, "latency", 0u);
        setNumber(stream, "terminal type", terminal);
        setNumber(stream, "taps", isTap ? 1u : 0u);
        if (isTap) {
            setBool(stream, "is tap", true);
            setBool(stream, "tap stream", true);
        }
        stream->setObject("current format", current);
        stream->setObject("available formats", available);
        list->setObject(stream);
    }
    OSSafeReleaseNULL(stream);
    OSSafeReleaseNULL(current);
    OSSafeReleaseNULL(range);
    OSSafeReleaseNULL(available);
    return list;
}

static OSArray *makeControlSelectors() {
    OSArray *a = OSArray::withCapacity(2);
    if (!a) return nullptr;
    if (OSNumber *n = OSNumber::withNumber(EventCval, 32u)) { a->setObject(n); n->release(); }
    if (OSNumber *n = OSNumber::withNumber(EventCrng, 32u)) { a->setObject(n); n->release(); }
    return a;
}

/* Pure-integer 32.32 fixed-point dB range map (-36 dB..0 dB across 0..100). */
static bool populateLevelRangeMap(OSDictionary *d, uint32_t value, uint32_t channels) {
    OSDictionary *range = OSDictionary::withCapacity(4);
    OSArray *map = OSArray::withCapacity(1);
    if (!range || !map) {
        OSSafeReleaseNULL(range);
        OSSafeReleaseNULL(map);
        return false;
    }
    setNumber(range, "start int value", 0u, 32u);
    setNumber(range, "start db value", uint64_t(-36LL * (1LL << 32)), 64u);
    setNumber(range, "integer steps", 100u, 32u);
    setNumber(range, "db per step", ((36ULL << 24) / 100ULL) << 8, 64u);
    map->setObject(range);
    d->setObject("range map", map);
    range->release();
    map->release();
    setNumber(d, "minimum value", 0u, 32u);
    setNumber(d, "maximum value", 100u, 32u);
    setNumber(d, "transfer function", 0u, 32u);
    setNumber(d, "left value", value, 32u);
    setNumber(d, "center value", value, 32u);
    setNumber(d, "right value", value, 32u);
    setNumber(d, "left channel", 1u, 32u);
    setNumber(d, "right channel", channels == 1u ? 1u : 2u, 32u);
    return true;
}

static OSDictionary *makeControl(uint32_t id, uint32_t baseClass, uint32_t cls,
                                 uint32_t value, bool isMute, bool isInput) {
    OSDictionary *d = OSDictionary::withCapacity(28);
    if (!d) return nullptr;
    setNumber(d, "control ID", id);
    setNumber(d, "UsageCase", isMute ? 2u : 1u);
    setNumber(d, "SampleRate", uint64_t(fixed64(Rate)), 64u);
    setNumber(d, "IOAudioEngineDescription", 0u);
    setNumber(d, "base class", baseClass);
    setNumber(d, "class", cls);
    setNumber(d, "scope", isInput ? ELDEN_AUDIO_CTRL_SCOPE_INPUT : ELDEN_AUDIO_CTRL_SCOPE_OUTPUT);
    setNumber(d, "element", 0u);
    setBool(d, "read only", false);
    setNumber(d, "value", value);
    if (OSArray *a = makeControlSelectors()) { d->setObject("property selectors", a); a->release(); }
    if (isMute) {
        setNumber(d, "minimum value", 0u);
        setNumber(d, "maximum value", 1u);
        setNumber(d, "integer steps", 1u);
        setNumber(d, "left value", value);
        setNumber(d, "center value", value);
        setNumber(d, "right value", value);
        setNumber(d, "left channel", 1u);
        setNumber(d, "right channel", isInput ? 1u : 2u);
    } else if (!populateLevelRangeMap(d, value, isInput ? InputChannels : OutputChannels)) {
        d->release();
        return nullptr;
    }
    setNumber(d, "selectors", 0u);
    setNumber(d, "mapping options", 0u);
    setNumber(d, "descriptor", 0u);
    return d;
}

} // namespace

class EldenAudioDevice : public IOService {
    OSDeclareDefaultStructors(EldenAudioDevice)
    typedef IOService super;
public:
    bool isInput = false;
    const char *uid = nullptr;
    IOBufferMemoryDescriptor *statusMemory = nullptr;
    IOBufferMemoryDescriptor *ring = nullptr;
    IOBufferMemoryDescriptor *tapRing = nullptr; /* Silent 2-ch TapStream ring for Speaker */
    IOLock *lock = nullptr;
    thread_t engine = nullptr;
    bool running = false;
    bool stopping = false;
    uint64_t startTime = 0ull;
    uint32_t seed = 0u;
    int32_t hogOwner = -1;
    uint32_t volumePercent = 100u;
    bool masterMute = true; /* Default muted baseline */

    bool initRole(bool input, const char *deviceUID);
    void free() override;
    bool start(IOService *provider) override;
    EngineStatus *status() { return static_cast<EngineStatus *>(statusMemory->getBytesNoCopy()); }
    uint32_t channels() const { return isInput ? InputChannels : OutputChannels; }
    IOMemoryDescriptor *memory(uint32_t type);
    IOReturn startIO();
    IOReturn stopIO();
    void publish(IORegistryEntry *entry);
    OSArray *controls() const;
    IOReturn setProperties(OSObject *properties) override;
    IOReturn apply(OSObject *properties, IORegistryEntry *client);
    static void engineMain(void *, wait_result_t);
    void run();
};

class EldenAudioUserClient : public IOUserClient {
    OSDeclareDefaultStructors(EldenAudioUserClient)
    typedef IOUserClient super;
    EldenAudioDevice *device = nullptr;
    bool startedIO = false;
    mach_port_t notificationPort = MACH_PORT_NULL;
    io_user_reference_t notificationRefCon = 0;
public:
    bool start(IOService *provider) override;
    void free() override;
    IOReturn clientClose() override;
    void stop(IOService *provider) override;
    IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *arguments,
                            IOExternalMethodDispatch *dispatch, OSObject *target, void *reference) override;
    IOReturn clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory) override;
    IOReturn registerNotificationPort(mach_port_t port, UInt32 type, io_user_reference_t refCon) override;
    IOReturn setProperties(OSObject *properties) override;
    mach_msg_return_t sendControlNotification(uint32_t controlID, uint32_t applied);
};

OSDefineMetaClassAndStructors(EldenAudioDevice, IOService)
OSDefineMetaClassAndStructors(EldenAudioUserClient, IOUserClient)

bool EldenAudioDevice::initRole(bool input, const char *deviceUID) {
    if (!super::init(nullptr)) return false;
    isInput = input;
    uid = deviceUID;
    lock = IOLockAlloc();
    statusMemory = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kSharedMemOpts, page_size, page_size);
    ring = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kSharedMemOpts,
                                                       RingFrames * 2u * channels(), page_size);
    if (!isInput) {
        tapRing = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kSharedMemOpts,
                                                              RingFrames * 2u * OutputChannels, page_size);
    }
    if (!lock || !statusMemory || !ring || (!isInput && !tapRing)) return false;
    bzero(statusMemory->getBytesNoCopy(), page_size);
    bzero(ring->getBytesNoCopy(), ring->getLength());
    if (tapRing) bzero(tapRing->getBytesNoCopy(), tapRing->getLength());
    return true;
}

void EldenAudioDevice::free() {
    OSSafeReleaseNULL(statusMemory);
    OSSafeReleaseNULL(ring);
    OSSafeReleaseNULL(tapRing);
    if (lock) {
        IOLockFree(lock);
        lock = nullptr;
    }
    super::free();
}

OSArray *EldenAudioDevice::controls() const {
    OSArray *a = OSArray::withCapacity(2);
    if (!a) return nullptr;
    OSDictionary *level = makeControl(ControlVolume, ELDEN_AUDIO_CTRL_BASE_LEVEL,
                                      ELDEN_AUDIO_CTRL_CLASS_VOLUME, volumePercent, false, isInput);
    OSDictionary *mute = makeControl(ControlMute, ELDEN_AUDIO_CTRL_BASE_TOGGLE,
                                     ELDEN_AUDIO_CTRL_CLASS_MUTE, masterMute ? 1u : 0u, true, isInput);
    if (level) { a->setObject(level); level->release(); }
    if (mute)  { a->setObject(mute);  mute->release();  }
    return a;
}

void EldenAudioDevice::publish(IORegistryEntry *e) {
    e->setProperty("device UID", uid);
    e->setProperty("device name", uid);
    e->setProperty("device manufacturer", "Apple Inc.");
    e->setProperty("model UID", uid);
    setNumber(e, "transport type", TransportBuiltIn);
    setNumber(e, "clock domain", isInput ? ClockDomainHawking : ClockDomainSpeaker);
    if (isInput) {
        setNumber(e, "port type", PortHawking);
    }
    const uint32_t outLat = EngineLatency + (gTransport ? gTransport->output_latency : 0u);
    const uint32_t inLat  = EngineLatency + (gTransport ? gTransport->input_latency : 0u);
    setNumber(e, "output latency", outLat);
    setNumber(e, "input latency", inLat);
    setNumber(e, "output safety offset", SafetyOffset);
    setNumber(e, "input safety offset", SafetyOffset);
    setNumber(e, "io buffer frame size", RingFrames);
    setNumber(e, "sample rate", uint64_t(fixed64(Rate)), 64u);
    setNumber(e, "exclusive access owner", uint32_t(hogOwner));
    e->setProperty("is running", running ? kOSBooleanTrue : kOSBooleanFalse);
    e->setProperty("is private", kOSBooleanFalse);
    e->setProperty("supports prewarming", kOSBooleanFalse);
    e->setProperty("supports client description", kOSBooleanFalse);
    e->setProperty("wants output trap", kOSBooleanFalse);
    e->setProperty("wants input trap", kOSBooleanFalse);
    e->setProperty("can be system default", kOSBooleanTrue);
    e->setProperty("can be content default", kOSBooleanTrue);
    e->setProperty("can be default", kOSBooleanTrue);
    const char *streamKey = isInput ? "input streams" : "output streams";
    if (OSArray *a = makeStreams(StreamID, channels(), isInput ? TerminalMicrophone : TerminalSpeaker, false)) {
        e->setProperty(streamKey, a);
        a->release();
    }
    if (!isInput) {
        /* 21H461 VirtualAudio expanseEnabled requires a Speaker input TapStream ('taps'=1). */
        if (OSArray *tap = makeStreams(TapStreamID, OutputChannels, TerminalTap, true)) {
            e->setProperty("input streams", tap);
            tap->release();
        }
        setNumber(e, "taps", 1u);
    }
    if (OSArray *a = controls()) {
        e->setProperty("controls", a);
        a->release();
    }
    e->setProperty("elden-audio-transport", gTransport ? gTransport->name : "none");
    setNumber(e, levelKey(isInput), volumePercent);
    e->setProperty(muteKey(isInput), masterMute ? kOSBooleanTrue : kOSBooleanFalse);
}

bool EldenAudioDevice::start(IOService *provider) {
    if (!super::start(provider)) return false;
    publish(this);
    setProperty("IOUserClientClass", "EldenAudioUserClient");
    registerService();
    return true;
}

IOReturn EldenAudioDevice::apply(OSObject *properties, IORegistryEntry *client) {
    OSDictionary *d = OSDynamicCast(OSDictionary, properties);
    if (!d) return kIOReturnBadArgument;
    bool changed = false;
    OSNumber *vol = OSDynamicCast(OSNumber, d->getObject(levelKey(isInput)));
    OSBoolean *mut = OSDynamicCast(OSBoolean, d->getObject(muteKey(isInput)));
    const int v = (vol && vol->unsigned32BitValue() <= 100u) ? int(vol->unsigned32BitValue()) : -1;
    const int m = mut ? (mut->isTrue() ? 1 : 0) : -1;
    if (v >= 0 || m >= 0) {
        if (gTransport) {
            auto fn = isInput ? gTransport->input_control : gTransport->control;
            if (fn) fn(gTransport->context, v, m);
        }
        if (v >= 0) { volumePercent = uint32_t(v); setNumber(this, levelKey(isInput), volumePercent); changed = true; }
        if (m >= 0) { masterMute = (m != 0); setProperty(muteKey(isInput), masterMute ? kOSBooleanTrue : kOSBooleanFalse); changed = true; }
    }
    if (OSNumber *owner = OSDynamicCast(OSNumber, d->getObject("exclusive access owner"))) {
        IOLockLock(lock);
        hogOwner = int32_t(owner->unsigned32BitValue());
        IOLockUnlock(lock);
        setNumber(this, "exclusive access owner", uint32_t(hogOwner));
        if (client) setNumber(client, "exclusive access owner", uint32_t(hogOwner));
        elden_audio_dev_hog_owner = hogOwner;
    }
    if (changed) {
        publish(this);
        if (client) publish(client);
    }
    return kIOReturnSuccess;
}

IOReturn EldenAudioDevice::setProperties(OSObject *properties) {
    return apply(properties, nullptr);
}

IOMemoryDescriptor *EldenAudioDevice::memory(uint32_t type) {
    if (type == StatusType) return statusMemory;
    if (type == StreamMemory + StreamID) return ring;
    if (!isInput && type == StreamMemory + TapStreamID) return tapRing;
    return nullptr;
}

IOReturn EldenAudioDevice::startIO() {
    IOLockLock(lock);
    if (!running) {
        while (stopping) IOLockSleep(lock, &stopping, THREAD_UNINT);
        bzero(ring->getBytesNoCopy(), RingFrames * 2u * channels());
        if (tapRing) bzero(tapRing->getBytesNoCopy(), tapRing->getLength());
        EngineStatus *s = status();
        startTime = mach_absolute_time();
        s->sampleTime = 0ull;
        s->hostTime = startTime;
        s->seed = ++seed;
        s->writeEnd = 0ull;
        __asm__ volatile("dmb ish" ::: "memory");
        running = true;
        setProperty("is running", kOSBooleanTrue);
        transportSet(!isInput, true);
        if (kernel_thread_start(engineMain, this, &engine) == KERN_SUCCESS) {
            thread_deallocate(engine);
        } else {
            running = false;
            transportSet(!isInput, false);
        }
    }
    IOLockUnlock(lock);
    return running ? kIOReturnSuccess : kIOReturnNoResources;
}

IOReturn EldenAudioDevice::stopIO() {
    IOLockLock(lock);
    if (running) {
        running = false;
        stopping = true;
        while (stopping) IOLockSleep(lock, &stopping, THREAD_UNINT);
        setProperty("is running", kOSBooleanFalse);
        transportSet(!isInput, false);
    }
    IOLockUnlock(lock);
    return kIOReturnSuccess;
}

void EldenAudioDevice::engineMain(void *self, wait_result_t) {
    static_cast<EldenAudioDevice *>(self)->run();
}

void EldenAudioDevice::run() {
    retain();
    thread_set_thread_name(current_thread(), isInput ? "elden-audio-in" : "elden-audio-out");
    int16_t *buffer = static_cast<int16_t *>(ring->getBytesNoCopy());
    const uint32_t ch = channels();
    int16_t period[PeriodFrames * OutputChannels];
    uint64_t done = 0ull;
    for (;;) {
        IOLockLock(lock);
        const bool live = running;
        IOLockUnlock(lock);
        if (!live) break;
        const uint64_t deadline = startTime + framesToAbsolute(done + PeriodFrames);
        if (mach_absolute_time() > deadline + framesToAbsolute(PeriodFrames)) {
            elden_audio_dev_late = elden_audio_dev_late + 1ull;
        } else {
            clock_delay_until(deadline);
        }
        IOLockLock(lock);
        if (!running) { IOLockUnlock(lock); continue; }
        if (isInput) {
            const uint32_t cap = (gTransport && gTransport->capture)
                               ? gTransport->capture(gTransport->context, period, PeriodFrames)
                               : 0u;
            if (cap < PeriodFrames) {
                bzero(period + cap * ch, (PeriodFrames - cap) * 2u * ch);
            }
            elden_audio_copy_to_ring(buffer, RingFrames, done, period, PeriodFrames, ch);
            elden_audio_dev_captured = elden_audio_dev_captured + cap;
        } else {
            elden_audio_copy_from_ring(period, buffer, RingFrames, done, PeriodFrames, ch);
            /* Null transport unconditionally routes period through elden_audio_gate_process_frame(). */
            const uint32_t played = (gTransport && gTransport->play)
                                  ? gTransport->play(gTransport->context, period, PeriodFrames)
                                  : 0u;
            elden_audio_zero_ring(buffer, RingFrames, done, PeriodFrames, ch);
            elden_audio_dev_played = elden_audio_dev_played + played;
        }
        const uint64_t before = done;
        done += PeriodFrames;
        if (before / ZeroTimePeriod != done / ZeroTimePeriod) {
            EngineStatus *s = status();
            const uint64_t anchor = (done / ZeroTimePeriod) * ZeroTimePeriod;
            s->hostTime = startTime + framesToAbsolute(anchor);
            __asm__ volatile("dmb ish" ::: "memory");
            s->sampleTime = anchor;
            __asm__ volatile("dmb ish" ::: "memory");
        }
        elden_audio_dev_periods = elden_audio_dev_periods + 1ull;
        IOLockUnlock(lock);
    }
    IOLockLock(lock);
    stopping = false;
    IOLockWakeup(lock, &stopping, false);
    IOLockUnlock(lock);
    release();
}

bool EldenAudioUserClient::start(IOService *provider) {
    device = OSDynamicCast(EldenAudioDevice, provider);
    if (!device || !super::start(provider)) return false;
    device->publish(this);
    elden_audio_dev_clients = elden_audio_dev_clients + 1u;
    return true;
}

IOReturn EldenAudioUserClient::clientClose() {
    if (startedIO && device) device->stopIO();
    startedIO = false;
    if (!isInactive()) terminate();
    return kIOReturnSuccess;
}

void EldenAudioUserClient::stop(IOService *provider) {
    if (elden_audio_dev_clients > 0u) elden_audio_dev_clients = elden_audio_dev_clients - 1u;
    super::stop(provider);
}

void EldenAudioUserClient::free() {
    if (notificationPort != MACH_PORT_NULL) {
        IOUserClient::releaseNotificationPort(notificationPort);
        notificationPort = MACH_PORT_NULL;
    }
    notificationRefCon = 0;
    super::free();
}

mach_msg_return_t EldenAudioUserClient::sendControlNotification(uint32_t controlID, uint32_t applied) {
    mach_port_t port = notificationPort;
    if (port == MACH_PORT_NULL) return MACH_SEND_INVALID_DEST;
    EldenAudio2NotificationMessage msg;
    memset(&msg, 0, sizeof(msg));
    msg.header.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0);
    msg.header.msgh_size = sizeof(msg);
    msg.header.msgh_remote_port = port;
    msg.count = 1u;
    msg.entry.controlID = controlID;
    msg.entry.event = EventCval;
    msg.entry.value = int32_t(applied);
    return mach_msg_send_from_kernel(&msg.header, msg.header.msgh_size);
}

IOReturn EldenAudioUserClient::externalMethod(uint32_t selector, IOExternalMethodArguments *a,
                                              IOExternalMethodDispatch *, OSObject *, void *) {
    elden_audio_dev_last_selector = selector;
    elden_audio_dev_selectors = elden_audio_dev_selectors + 1ull;
    switch (selector) {
    case 0: case 10: { /* StartIO / StartIOWithFlags */
        IOReturn r = device->startIO();
        if (r == kIOReturnSuccess) startedIO = true;
        if (selector == 10 && a->scalarOutputCount >= 1u) { a->scalarOutput[0] = 0ull; a->scalarOutputCount = 1u; }
        return r;
    }
    case 1: case 11: { /* StopIO / StopIOWithFlags */
        startedIO = false;
        return device->stopIO();
    }
    case 2: { /* SetControlValue (pure-scalar integer ABI) */
        if (!device || a->scalarInputCount < 2u || a->scalarInput[0] > UINT32_MAX) return kIOReturnBadArgument;
        const uint32_t id = uint32_t(a->scalarInput[0]);
        const int decoded = elden_audio_control_decode_scalar(id, a->scalarInput[1]);
        if (decoded < 0) return kIOReturnBadArgument;
        OSDictionary *d = OSDictionary::withCapacity(1);
        if (!d) return kIOReturnNoMemory;
        IOReturn res = kIOReturnSuccess;
        if (id == ControlVolume) {
            if (OSNumber *n = OSNumber::withNumber(uint32_t(decoded), 32u)) {
                d->setObject(levelKey(device->isInput), n);
                n->release();
            } else {
                res = kIOReturnNoMemory;
            }
        } else {
            d->setObject(muteKey(device->isInput), decoded ? kOSBooleanTrue : kOSBooleanFalse);
        }
        if (res == kIOReturnSuccess) res = device->apply(d, this);
        d->release();
        if (res == kIOReturnSuccess) {
            const uint32_t applied = (id == ControlMute) ? (device->masterMute ? 1u : 0u) : device->volumePercent;
            (void)sendControlNotification(id, applied);
            if (a->scalarOutputCount >= 1u) { a->scalarOutput[0] = applied; a->scalarOutputCount = 1u; }
        }
        return res;
    }
    case 3:  /* PerformConfigChange */
        return kIOReturnSuccess;
    case 4: { /* SetNominalSampleRate */
        int64_t rate = 0;
        if (a->structureInputSize == sizeof(rate)) memcpy(&rate, a->structureInput, sizeof(rate));
        return rate == fixed64(Rate) ? kIOReturnSuccess : kIOReturnUnsupported;
    }
    case 5: { /* SetStreamCurrentFormat */
        struct { int64_t rate; uint32_t id, flags, bpp, fpp, bpf, ch, bits, res; } f;
        if (a->scalarInputCount < 1u || a->structureInputSize != sizeof(f)) return kIOReturnBadArgument;
        memcpy(&f, a->structureInput, sizeof(f));
        return (f.rate == fixed64(Rate) && f.id == FormatLinearPCM && f.ch == device->channels() && f.bits == 16u)
             ? kIOReturnSuccess : kIOReturnUnsupported;
    }
    case 6: case 12: /* SetStreamActive / SetClientDescription */
        return kIOReturnSuccess;
    default:
        elden_audio_dev_bad_selectors = elden_audio_dev_bad_selectors + 1ull;
        return kIOReturnUnsupported;
    }
}

IOReturn EldenAudioUserClient::clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory) {
    IOMemoryDescriptor *m = device ? device->memory(type) : nullptr;
    if (!m) return kIOReturnBadArgument;
    m->retain();
    *memory = m;
    *options = 0;
    elden_audio_dev_maps = elden_audio_dev_maps + 1ull;
    return kIOReturnSuccess;
}

IOReturn EldenAudioUserClient::setProperties(OSObject *properties) {
    return device ? device->apply(properties, this) : kIOReturnNotReady;
}

IOReturn EldenAudioUserClient::registerNotificationPort(mach_port_t port, UInt32 type, io_user_reference_t refCon) {
    if (type != 0u) return kIOReturnBadArgument;
    if (port != MACH_PORT_NULL) {
        if (notificationPort != MACH_PORT_NULL) IOUserClient::releaseNotificationPort(notificationPort);
        notificationRefCon = refCon;
        __sync_synchronize();
        notificationPort = port;
    } else {
        mach_port_t old = notificationPort;
        notificationRefCon = 0;
        __sync_synchronize();
        notificationPort = MACH_PORT_NULL;
        if (old != MACH_PORT_NULL) IOUserClient::releaseNotificationPort(old);
    }
    return kIOReturnSuccess;
}

/*
 * Runtime OSMetaClass reparenting verified against 21H461 KC:
 *   IOAudio2Device::superClass           == IOService::gMetaClass    (0xfffffff007b135b8)
 *   IOAudio2DeviceUserClient::superClass == IOUserClient::gMetaClass (0xfffffff007b14da8)
 */
static bool reparentMetaClass(const OSMetaClass *meta, const OSMetaClass *defined, const char *familyName) {
    const OSSymbol *sym = OSSymbol::withCString(familyName);
    const OSMetaClass *parent = sym ? OSMetaClass::getMetaClassWithName(sym) : nullptr;
    OSSafeReleaseNULL(sym);
    const OSMetaClass **link = reinterpret_cast<const OSMetaClass **>(const_cast<OSMetaClass *>(meta)) + 2;
    bool conforms = false;
    for (const OSMetaClass *c = parent; c && !conforms; c = c->getSuperClass()) {
        conforms = (c == defined);
    }
    if (!parent || *link != defined || !conforms) return false;
    *link = parent;
    return true;
}

static bool publishEldenDevice(IOService *resources, bool input, const char *uid, const char *nubName) {
    IOService *nub = OSTypeAlloc(IOService);
    if (!nub || !nub->init()) { OSSafeReleaseNULL(nub); return false; }
    nub->setName(nubName);
    nub->setProperty("built-in", kOSBooleanTrue);
    if (!nub->attach(resources)) { nub->release(); return false; }
    nub->registerService();
    EldenAudioDevice *dev = OSTypeAlloc(EldenAudioDevice);
    bool ok = dev && dev->initRole(input, uid) && dev->attach(nub) && dev->start(nub);
    if (!ok && dev) {
        if (dev->getProvider()) dev->detach(nub);
        dev->release();
    }
    return ok;
}

extern "C" int elden_audio_devices_stage(void) {
    return elden_audio_dev_stage;
}

extern "C" int elden_audio_devices_attach(const EldenPcmTransport *transport) {
    IOService *resources = IOService::getResourceService();
    if (!resources || !transport || elden_audio_dev_stage) return -1;
    gTransportLock = IOLockAlloc();
    if (!gTransportLock) { elden_audio_dev_stage = -1; return -1; }
    gTransport = transport;
    elden_audio_dev_stage = 1;
    elden_audio_dev_family_status = OSKextLoadKextWithIdentifier("com.apple.iokit.IOAudio2Family");
    elden_audio_dev_stage = 2;
    if (!reparentMetaClass(EldenAudioDevice::metaClass, IOService::metaClass, "IOAudio2Device") ||
        !reparentMetaClass(EldenAudioUserClient::metaClass, IOUserClient::metaClass, "IOAudio2DeviceUserClient")) {
        elden_audio_dev_stage = -2;
        return -1;
    }
    elden_audio_dev_stage = 3;
    const bool spk = publishEldenDevice(resources, false, "Speaker", "elden-audio-out");
    /* Wave 52-S18 P0-2: 21H461 J120 VirtualAudio expects "Hawking" (phki) for PlayAndRecord. */
    const bool mic = publishEldenDevice(resources, true,  "Hawking", "elden-audio-in");
    if (!spk && !mic) { elden_audio_dev_stage = -3; return -1; }
    elden_audio_dev_stage = 4;
    return (spk ? 1 : 0) | (mic ? 2 : 0);
}

/*
 * Explicit boot-arg gated entry point (0 __mod_init_func overhead):
 *   elden-audio=0 (default): immediate no-op (0 allocation, 0 MMIO, 0 I2C, 0 GPR).
 *   elden-audio=1: read-only Wave 36 SMMU 4/4 + CDSP 0x9da00000 + SafetyGate survey.
 *   elden-audio=2: Stage 1 survey + mute-gated Null-transport Speaker/Mic IOAudio2Device.
 */
extern "C" int elden_audio_boot_init(EldenSmmuShared *smmu_shared) {
    uint32_t raw_stage = 0u;
    (void)PE_parse_boot_argn("elden-audio", &raw_stage, sizeof(raw_stage));
    const uint32_t stage = elden_audio_parse_stage(raw_stage);
    if (stage == ELDEN_AUDIO_STAGE_OFF) {
        return 0;
    }

    EldenSmmuAdspBypassStatus smmu_st;
    (void)elden_dsp_smmu_query_ready(smmu_shared, &smmu_st);
    EldenAudioStage1Report rep;
    int rc = elden_audio_stage1_survey(&smmu_st, stage, &rep);
    IOLog("ELDEN_AUDIO stage=%u smmu_adsp=%u/4 fail_mask=0x%x rc=%d carveout=0x%llx play=0x%llx cap=0x%llx locked=%u audio_out=%u pa_gain_mb=%d i2c_writes=%u\n",
          rep.stage_effective, rep.smmu_adsp_ok, rep.smmu_adsp_fail_mask, rep.smmu_adsp_error,
          (unsigned long long)rep.audio_carveout_pa,
          (unsigned long long)rep.play_slice_pa,
          (unsigned long long)rep.cap_slice_pa,
          rep.gate_locked ? 1u : 0u, (unsigned)rep.audio_out_enabled,
          (int)rep.pa_max_gain_mb, rep.i2c_writes);
    if (rc != EldenAudioOk || stage == ELDEN_AUDIO_STAGE_SURVEY) {
        return rc;
    }

    const int mask = elden_audio_devices_attach(elden_pcm_null());
    IOLog("ELDEN_AUDIO stage=2 null_attach_mask=0x%x dev_stage=%d family_rc=%d hawking_phki=1 speaker_taps=1 audio_out=0 i2c_writes=0\n",
          mask < 0 ? 0u : unsigned(mask), elden_audio_devices_stage(), elden_audio_dev_family_status);
    return mask > 0 ? 0 : -1;
}
