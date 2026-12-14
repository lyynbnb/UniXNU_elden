/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / 21H461) /private/var/tmp Ephemeral Scratch Policy & f_uuid Contract.
 * Harvested from brunostjohn/ios-on-switch-lmao commit 55a892aac3:
 *   - Keep /private/var/tmp on APFS Data by default (+0 B default boot-args) so 10-15 GB
 *     installd IPA staging (e.g. Honor of Kings) never hits RAM tmpfs ENOSPC.
 *   - Require explicit opt-in boot-arg `elden-ephemeral-tmp=1` (and no disable switch)
 *     before mounting a bounded RAM tmpfs (4..64 MiB, default 32 MiB).
 *   - Populate RFC 4122 v4 volume UUID (`VFSATTR_f_uuid` / `ATTR_VOL_UUID`) when mounted.
 *
 * Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __mod_init_func).
 */
#ifndef ELDEN_EPHEMERAL_TMP_POLICY_H
#define ELDEN_EPHEMERAL_TMP_POLICY_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ELDEN_EPHEMERAL_TMP_MOUNT_PATH      "/private/var/tmp"
#define ELDEN_EPHEMERAL_TMP_BOOT_ARG_EN     "elden-ephemeral-tmp"
#define ELDEN_EPHEMERAL_TMP_BOOT_ARG_DIS    "elden-no-ephemeral-tmp"
#define ELDEN_EPHEMERAL_TMP_BOOT_ARG_MB     "elden-ephemeral-tmp-mb"
#define ELDEN_EPHEMERAL_TMP_DEFAULT_MB      32U
#define ELDEN_EPHEMERAL_TMP_MIN_MB          4U
#define ELDEN_EPHEMERAL_TMP_MAX_MB          64U

static inline bool elden_ephemeral_tmp_should_mount(uint32_t enabled_arg, uint32_t disabled_arg) {
    return (enabled_arg != 0U) && (disabled_arg == 0U);
}

static inline uint64_t elden_ephemeral_tmp_clamp_bytes(uint32_t mb_arg, bool has_mb_arg) {
    uint32_t mb = has_mb_arg ? mb_arg : ELDEN_EPHEMERAL_TMP_DEFAULT_MB;
    if (mb < ELDEN_EPHEMERAL_TMP_MIN_MB) {
        mb = ELDEN_EPHEMERAL_TMP_MIN_MB;
    } else if (mb > ELDEN_EPHEMERAL_TMP_MAX_MB) {
        mb = ELDEN_EPHEMERAL_TMP_MAX_MB;
    }
    return ((uint64_t)mb) << 20;
}

static inline bool elden_ephemeral_tmp_fill_vol_uuid(const uint8_t seed16[16], uint8_t out_uuid[16]) {
    if (seed16 == 0 || out_uuid == 0) {
        return false;
    }
    uint8_t nonzero = 0U;
    for (uint32_t i = 0U; i < 16U; ++i) {
        out_uuid[i] = seed16[i];
        nonzero |= seed16[i];
    }
    if (nonzero == 0U) {
        return false;
    }
    /* Set RFC 4122 version 4 and variant 10xx bits for VFSATTR_f_uuid / ATTR_VOL_UUID. */
    out_uuid[6] = (uint8_t)((out_uuid[6] & 0x0FU) | 0x40U);
    out_uuid[8] = (uint8_t)((out_uuid[8] & 0x3FU) | 0x80U);
    return true;
}

#ifdef __cplusplus
}
#endif

#endif /* ELDEN_EPHEMERAL_TMP_POLICY_H */
