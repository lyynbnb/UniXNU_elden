/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pinned Lenovo TB322FC OEM Iris VPU 3.5 firmware (EldenVideo/vpu35_4v.mbn). */
#ifndef PIANO_VIDEO_FIRMWARE_PINS_H
#define PIANO_VIDEO_FIRMWARE_PINS_H
#include <PianoFirmware.h>
#ifdef __cplusplus
extern "C" {
#endif

/* 2,392,776 B, SHA-256 fca2c90e4a6a2d439b804303ff12bd3f3f1f44b402ede3dcd40b0002b3f07930 */
PIANO_FW_PIN(piano_fw_pianovideo_vpu35_4v_pin,
             "EldenVideo/vpu35_4v.mbn",
             2392776u,
             0u,
             0xfcu, 0xa2u, 0xc9u, 0x0eu, 0x4au, 0x6au, 0x2du, 0x43u,
             0x9bu, 0x80u, 0x43u, 0x03u, 0xffu, 0x12u, 0xbdu, 0x3fu,
             0x3fu, 0x1fu, 0x44u, 0xb4u, 0x02u, 0xedu, 0xe3u, 0xdcu,
             0xd4u, 0x0bu, 0x00u, 0x02u, 0xb3u, 0xf0u, 0x79u, 0x30u);

extern const uint8_t piano_fw_pianovideo_vpu35_4v[];
extern const uint64_t piano_fw_pianovideo_vpu35_4v_size;

#ifdef __cplusplus
}
#endif
#endif /* PIANO_VIDEO_FIRMWARE_PINS_H */
