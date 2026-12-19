/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Wave 29b: Single built-in digitizer stylus sink bridge.
 * Registers NO separate IOHIDDevice and NO 0x01/0x06 keyboard collection.
 * All AP501U pen frames decoded from the 109B NT36536 SPI packet (bytes 66..79)
 * are routed through EldenPenNativeRoute directly into the single built-in
 * NativeHidInput (touchOnly) Report 3 (62 B -> 72 B) sink callback. */
#include "EldenPenNative.h"
#include "EldenPenSingleSink.h"
#include "NativeRoute.h"
#include <IOKit/IOLib.h>
#include <IOKit/IOReturn.h>
#include <kern/clock.h>
#include <mach/mach_time.h>
#include <pexpert/pexpert.h>

static EldenPenSingleSinkFn activeSink;
static void *activeSinkContext;
static EldenPenNativeRoute route;
static EldenPenLimits limits = {19040, 30400, 4095, 60};
static unsigned enabled, stopped;
static unsigned eraserMode = 1u; /* 0=off, 1=hold-to-erase (default), 2=toggle-on-click */
static uint8_t eraserPrevBtn, eraserToggleOn;
static unsigned proMode = 0u; /* 0=off (default), 1=hover+double-tap+squeeze(sec-barrel), 2=squeeze-toggles-eraser */
static EldenPenProState proState;
static uint32_t firstPacketLogged;
static uint32_t firstCoordLogged;
static uint32_t firstBtnLogged;

static uint64_t nowUs() {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns / 1000;
}

extern "C" void elden_pen_set_sink(EldenPenSingleSinkFn fn, void *context) {
    __atomic_store_n(&activeSinkContext, context, __ATOMIC_RELEASE);
    __atomic_store_n(&activeSink, fn, __ATOMIC_RELEASE);
}

static int sendPen(void *, const EldenPenFrame *f) {
    EldenPenSingleSinkFn fn = __atomic_load_n(&activeSink, __ATOMIC_ACQUIRE);
    if (!fn) return int(kIOReturnNotReady);
    void *ctx = __atomic_load_n(&activeSinkContext, __ATOMIC_ACQUIRE);
    uint64_t packed = 0ULL;
    int rc = elden_pen_pack_single_digitizer(f, limits.max_pressure, &packed);
    if (rc) return rc;
    if (proMode) {
        const uint32_t prev_dt = proState.double_tap_events;
        const uint32_t prev_sq = proState.squeeze_events;
        packed = elden_pen_apply_pro_gestures(packed, f->distance, nowUs(), proMode, &proState);
        if (proState.double_tap_events != prev_dt) {
            IOLog("ELDEN_PEN_PRO gesture=double_tap count=%u eraser=%u\n", proState.double_tap_events, (unsigned)proState.eraser_latched);
        }
        if (proState.squeeze_events != prev_sq) {
            IOLog("ELDEN_PEN_PRO gesture=squeeze count=%u mode=%u dist=%u\n", proState.squeeze_events, proMode, (unsigned)proState.last_distance);
        }
    } else {
        packed = elden_pen_apply_eraser_mode(packed, eraserMode, &eraserPrevBtn, &eraserToggleOn);
    }
    if (f->kind == EldenPenCoordinate && f->in_range) {
        uint32_t expected = 0;
        if (__atomic_compare_exchange_n(&firstCoordLogged, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
            IOLog("ELDEN_PEN first-coord x=%u y=%u p=%u tx=%d ty=%d tip=%u btn=%u\n",
                  (unsigned)f->x, (unsigned)f->y, (unsigned)f->pressure,
                  (int)f->tilt_x, (int)f->tilt_y, (unsigned)f->tip, (unsigned)f->buttons);
        }
        if (f->buttons) {
            uint32_t bexp = 0;
            if (__atomic_compare_exchange_n(&firstBtnLogged, &bexp, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
                IOLog("ELDEN_PEN first-btn raw=%u flags=0x%02x eraser-mode=%u pro-mode=%u\n",
                      (unsigned)f->buttons, (unsigned)elden_pen_unpack_flags(packed), eraserMode, proMode);
            }
        }
    }
    return fn(ctx, packed);
}

static int released() {
    EldenPenOwnerStatus st;
    return elden_pen_route_status(&route, &st) ? 0 : st.delivery_released;
}

extern "C" int elden_pen_native_start(uintptr_t frame_owner) {
    unsigned mode = 0;
    PE_parse_boot_argn("elden-pen", &mode, sizeof(mode));
    if (mode != 1) PE_parse_boot_argn("epn", &mode, sizeof(mode));
    if (mode != 1) return 0;
    if (!frame_owner) return int(kIOReturnBadArgument);
    if (!enabled) {
        unsigned maximum = 4095;
        PE_parse_boot_argn("elden-pen-pressure", &maximum, sizeof(maximum));
        if (maximum != 4095 && maximum != 8191) return int(kIOReturnBadArgument);
        limits.max_pressure = (uint16_t)maximum;
        unsigned emode = 1u;
        PE_parse_boot_argn("elden-pen-eraser", &emode, sizeof(emode));
        eraserMode = (emode <= 2u) ? emode : 1u;
        eraserPrevBtn = 0u;
        eraserToggleOn = 0u;
        unsigned pmode = 0u;
        PE_parse_boot_argn("elden-pen-pro", &pmode, sizeof(pmode));
        proMode = (pmode <= 2u) ? pmode : 0u;
        proState = {};
        enabled = 1;
    }
    int rc = elden_pen_route_begin(&route, &limits, sendPen, nullptr, "EldenNvt36536",
                                   (uint64_t)frame_owner, (uint64_t)frame_owner);
    if (rc) return rc;
    stopped = 0;
    const unsigned sinkBound = __atomic_load_n(&activeSink, __ATOMIC_ACQUIRE) ? 1u : 0u;
    IOLog("ELDEN_PEN single-digitizer route armed generation=%llu provider=EldenNvt36536 sink=%u pressure-max=%u eraser-mode=%u pro-mode=%u; no separate HID device; no SPI writes\n",
          (unsigned long long)route.gen, sinkBound, (unsigned)limits.max_pressure, eraserMode, proMode);
    return 0;
}

extern "C" int elden_pen_native_packet(const uint8_t *packet, size_t bytes, uintptr_t frame_owner) {
    if (!enabled || stopped) return 0;
    uint32_t expected = 0;
    if (__atomic_compare_exchange_n(&firstPacketLogged, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
        IOLog("ELDEN_PEN spi-bypass rx=1 bytes=%zu owner=0x%llx\n", bytes, (unsigned long long)frame_owner);
    }
    return elden_pen_route_packet(&route, packet, bytes, (uint64_t)frame_owner, nowUs());
}

extern "C" int elden_pen_native_fault(void) {
    return enabled && route.armed ? elden_pen_route_fault(&route, nowUs()) : 0;
}

extern "C" int elden_pen_native_pause(void) {
    if (!enabled) return 0;
    if (stopped) return EldenPenStopped;
    if (!route.armed) return 0;
    int rc = elden_pen_route_pause(&route, nowUs());
    for (unsigned n = 0; n < 30 && !released(); ++n) {
        IOSleep(8);
        rc = elden_pen_route_tick(&route, nowUs());
    }
    if (rc) return rc;
    return released() ? 0 : int(kIOReturnNotReady);
}

extern "C" int elden_pen_native_resume(void) {
    return enabled && route.armed ? elden_pen_route_resume(&route, nowUs()) : 0;
}

extern "C" int elden_pen_native_stop(void) {
    if (!enabled) return 0;
    stopped = 1;
    eraserPrevBtn = 0u;
    eraserToggleOn = 0u;
    proState = {};
    if (!route.armed) return 0;
    int rc = elden_pen_route_stop(&route, nowUs());
    for (unsigned n = 0; n < 30 && !released(); ++n) {
        IOSleep(8);
        int rr = elden_pen_route_release(&route);
        if (rr) rc = rr;
    }
    EldenPenOwnerStatus st = {};
    elden_pen_route_status(&route, &st);
    int rel_flag = st.delivery_released ? 1 : 0;
    int trc = elden_pen_route_retire(&route);
    IOLog("ELDEN_PEN single-digitizer stop released=%u result=%x retire=%x sent=%u failures=%u\n",
          unsigned(rel_flag), unsigned(rc), unsigned(trc), st.transport_delivered, st.transport_failures);
    return rel_flag ? (trc ? trc : 0) : (rc ? rc : int(kIOReturnNotReady));
}
