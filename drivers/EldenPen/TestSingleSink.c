/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "EldenPenSingleSink.h"

int main(void) {
    /* 0. Verify 80 B Report 3 layout & Contact ID = 11 (>10 fingers, <31 backboardd limit). */
    assert(EldenPenSingleContactId == 11);
    assert(EldenPenSingleTouchReportBytes == 62);
    assert(EldenPenSingleStylusBytes == 10);
    assert(EldenPenSinglePoseBytes == 8);
    assert(EldenPenSingleReportBytes == 80);

    /* 1. Leave frame packs to 0 and fills 10+8 zero bytes in Report 3 tail. */
    EldenPenFrame leave = {0};
    leave.kind = EldenPenLeave;
    uint64_t packed = 0xdeadbeefULL;
    assert(elden_pen_pack_single_digitizer(&leave, 4095, &packed) == 0);
    assert(packed == 0ULL);
    uint8_t tail[EldenPenSingleStylusBytes];
    uint8_t pose[EldenPenSinglePoseBytes];
    memset(tail, 0xaa, sizeof(tail));
    memset(pose, 0xaa, sizeof(pose));
    elden_pen_put_stylus_report3(tail, packed);
    elden_pen_put_pose_report3(pose, packed);
    for (unsigned i = 0; i < EldenPenSingleStylusBytes; ++i) assert(tail[i] == 0);
    for (unsigned i = 0; i < EldenPenSinglePoseBytes; ++i) assert(pose[i] == 0);

    /* 2. Active stylus coordinate frame (tip + barrel + in_range + negative/positive tilt + pose). */
    EldenPenFrame f = {0};
    f.kind = EldenPenCoordinate;
    f.x = 16384;
    f.y = 24576;
    f.pressure = 2048;
    f.tilt_x = -45;
    f.tilt_y = 60;
    f.tip = 1;
    f.in_range = 1;
    f.buttons = 1;
    assert(elden_pen_pack_single_digitizer(&f, 4095, &packed) == 0);
    assert(packed != 0ULL);
    elden_pen_put_stylus_report3(tail, packed);
    elden_pen_put_pose_report3(pose, packed);
    /* flags: tip(1) | barrel(2) | in_range(16) = 19 */
    assert(tail[0] == 19);
    assert(tail[1] == EldenPenSingleContactId);
    assert((uint16_t)(tail[2] | ((uint16_t)tail[3] << 8)) == 16384);
    assert((uint16_t)(tail[4] | ((uint16_t)tail[5] << 8)) == 24576);
    assert((uint16_t)(tail[6] | ((uint16_t)tail[7] << 8)) == 2048);
    assert((int8_t)tail[8] == -45);
    assert((int8_t)tail[9] == 60);
    assert(pose[0] == 0xe7 && pose[1] == 0x01);
    assert((int8_t)pose[2] == -45 && (int8_t)pose[3] == 60);
    assert((uint16_t)(pose[4] | ((uint16_t)pose[5] << 8)) == 16384);
    assert((uint16_t)(pose[6] | ((uint16_t)pose[7] << 8)) == 24576);

    /* 3. Hover frame (in_range=1, tip=0, pressure=0, secondary button not mislabeled eraser). */
    EldenPenFrame hover = {0};
    hover.kind = EldenPenCoordinate;
    hover.x = 32767;
    hover.y = 0;
    hover.pressure = 0;
    hover.tilt_x = -60;
    hover.tilt_y = 0;
    hover.tip = 0;
    hover.in_range = 1;
    hover.buttons = 2;
    assert(elden_pen_pack_single_digitizer(&hover, 8191, &packed) == 0);
    elden_pen_put_stylus_report3(tail, packed);
    elden_pen_put_pose_report3(pose, packed);
    assert(tail[0] == 16); /* only in_range bit; never falsely sets invert/eraser */
    assert(tail[1] == 11);
    assert((uint16_t)(tail[2] | ((uint16_t)tail[3] << 8)) == 32767);
    assert((int8_t)tail[8] == -60);
    assert((int8_t)tail[9] == 0);
    assert(pose[0] == 0xe7 && pose[1] == 0x01 && (int8_t)pose[2] == -60 && (int8_t)pose[3] == 0);

    /* 4. Range checks reject invalid tilt / pressure / tip consistency. */
    EldenPenFrame bad = f;
    bad.tilt_x = 61;
    assert(elden_pen_pack_single_digitizer(&bad, 4095, &packed) == EldenPenRange);
    bad = f;
    bad.pressure = 4096;
    assert(elden_pen_pack_single_digitizer(&bad, 4095, &packed) == EldenPenRange);
    assert(elden_pen_pack_single_digitizer(&bad, 8191, &packed) == 0);
    bad = f;
    bad.in_range = 0;
    assert(elden_pen_pack_single_digitizer(&bad, 4095, &packed) == EldenPenRange);

    /* 5. AP501U physical side-button -> HID Invert+Eraser mapping (hold & toggle modes). */
    uint8_t prev_btn = 0, tog = 0;
    assert(elden_pen_pack_single_digitizer(&f, 4095, &packed) == 0);
    /* mode 0: pass-through barrel (tip=1 | barrel=2 | in_range=16 = 19). */
    assert(elden_pen_unpack_flags(elden_pen_apply_eraser_mode(packed, 0, &prev_btn, &tog)) == 19);
    /* mode 1 (hold-to-erase): side button + tip -> invert(4) | eraser(8) | in_range(16) = 28, tip=0. */
    uint64_t erased = elden_pen_apply_eraser_mode(packed, 1, &prev_btn, &tog);
    assert(elden_pen_unpack_flags(erased) == 28);
    /* mode 1 hover (tip=0, buttons=1) -> invert(4) | in_range(16) = 20. */
    EldenPenFrame hover_btn = hover;
    hover_btn.buttons = 1;
    assert(elden_pen_pack_single_digitizer(&hover_btn, 4095, &packed) == 0);
    assert(elden_pen_unpack_flags(elden_pen_apply_eraser_mode(packed, 1, &prev_btn, &tog)) == 20);
    /* mode 2 (toggle-on-click): rising edge enables eraser, release keeps eraser, next press disables. */
    assert(elden_pen_pack_single_digitizer(&f, 4095, &packed) == 0);
    assert(elden_pen_unpack_flags(elden_pen_apply_eraser_mode(packed, 2, &prev_btn, &tog)) == 28 && tog == 1);
    EldenPenFrame f_nobtn = f;
    f_nobtn.buttons = 0;
    assert(elden_pen_pack_single_digitizer(&f_nobtn, 4095, &packed) == 0);
    assert(elden_pen_unpack_flags(elden_pen_apply_eraser_mode(packed, 2, &prev_btn, &tog)) == 28 && prev_btn == 0);
    assert(elden_pen_pack_single_digitizer(&f, 4095, &packed) == 0);
    assert(elden_pen_unpack_flags(elden_pen_apply_eraser_mode(packed, 2, &prev_btn, &tog)) == 19 && tog == 0);

    /* 6. Apple Pencil Pro-style hover / double-tap / squeeze gesture state machine (elden-pen-pro=1|2). */
    EldenPenProState pst = {0};
    assert(elden_pen_pack_single_digitizer(&hover, 4095, &packed) == 0);
    uint64_t h1 = elden_pen_apply_pro_gestures(packed, 180, 1000000ULL, 1, &pst);
    assert(elden_pen_unpack_flags(h1) == 16 && pst.hover_active == 1 && pst.hover_frames == 1 && pst.last_distance == 180);
    /* Double-tap: two presses 200 ms apart toggle invert|eraser (20 = invert|in_range while hovering). */
    assert(elden_pen_pack_single_digitizer(&hover_btn, 4095, &packed) == 0);
    (void)elden_pen_apply_pro_gestures(packed, 150, 2000000ULL, 1, &pst);
    assert(elden_pen_pack_single_digitizer(&hover, 4095, &packed) == 0);
    (void)elden_pen_apply_pro_gestures(packed, 150, 2050000ULL, 1, &pst);
    assert(elden_pen_pack_single_digitizer(&hover_btn, 4095, &packed) == 0);
    uint64_t dt = elden_pen_apply_pro_gestures(packed, 150, 2200000ULL, 1, &pst);
    assert(pst.double_tap_events == 1 && pst.eraser_latched == 1 && elden_pen_unpack_flags(dt) == 20);
    /* Squeeze: hold side button >= 300 ms while hovering asserts bit 62 (secondary barrel). */
    pst.eraser_latched = 0; pst.prev_btn = 0; pst.squeeze_fired = 0; pst.last_click_us = 0;
    assert(elden_pen_pack_single_digitizer(&hover_btn, 4095, &packed) == 0);
    (void)elden_pen_apply_pro_gestures(packed, 120, 3000000ULL, 1, &pst);
    uint64_t sq = elden_pen_apply_pro_gestures(packed, 120, 3350000ULL, 1, &pst);
    assert(pst.squeeze_events == 1 && ((sq >> 62) & 1ULL) == 1ULL && ((sq >> 58) & 1ULL) == 0ULL);

    puts("PASS: TestSingleSink (Report 3 62B->80B stylus+pose packing, ContactId=11, eraser+pro modes, bounds)");
    return 0;
}
