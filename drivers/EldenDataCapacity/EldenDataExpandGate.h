/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * EldenDataExpandGate.h - Boot-arg gate for Wave 52+ / B6 LUN0 APFS 2 GiB
 * Data Expand Power-Loss FSM (Cat 3 C3-05, AG-27/AG-28).
 *
 * Hard invariants:
 *   - Default elden-data-expand-live=0 (+0 B default boot-args, gpt_untouched=1).
 *   - Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __mod_init_func).
 *   - Live expand is permitted ONLY when boot-arg elden-data-expand-live=1 is
 *     explicitly set during a user-attended maintenance window with a full LUN0
 *     Data backup, valid non-overlapping bounds, and a clean power-loss fence.
 *   - Fixed C3-05 audit bug: validate nx_magic explicitly against
 *     ELDEN_APFS_NX_MAGIC instead of passing uint32_t nx_magic as bool allow_format.
 */
#ifndef ELDEN_DATA_EXPAND_GATE_H
#define ELDEN_DATA_EXPAND_GATE_H

#include <stdbool.h>
#include <stdint.h>
#include "EldenDataExpandPowerLoss.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ELDEN_DATA_EXPAND_BOOT_ARG          "elden-data-expand-live"
#define ELDEN_DATA_EXPAND_DEFAULT_ENABLED   0U

typedef struct EldenDataExpandGateStatus {
    uint32_t boot_arg_enabled;
    uint32_t gpt_untouched;
    uint32_t bounds_valid;
    uint32_t magic_valid;
    uint32_t fence_clean;
    uint32_t live_expand_permitted;
} EldenDataExpandGateStatus;

static inline EldenDataExpandGateStatus elden_data_expand_eval_gate(
    uint32_t boot_arg_val,
    const EldenLun0Layout *layout,
    uint64_t target_start_lba,
    uint64_t target_end_lba,
    uint64_t byte_offset_check,
    bool existing_nx_superblock,
    uint32_t nx_magic,
    bool allow_format,
    const EldenPowerlossFence *fence)
{
    EldenDataExpandGateStatus st;
    st.boot_arg_enabled = (boot_arg_val != 0U) ? 1U : 0U;
    st.gpt_untouched = 1U;
    st.bounds_valid = 0U;
    st.magic_valid = 0U;
    st.fence_clean = 0U;
    st.live_expand_permitted = 0U;

    if (st.boot_arg_enabled == 0U || layout == 0 || fence == 0) {
        return st;
    }

    st.magic_valid = (!existing_nx_superblock || nx_magic == ELDEN_APFS_NX_MAGIC) ? 1U : 0U;
    st.bounds_valid = elden_lun0_expand_bounds_valid(
        layout, target_start_lba, target_end_lba,
        byte_offset_check, existing_nx_superblock, allow_format) ? 1U : 0U;
    st.fence_clean = (fence->state == EldenFenceCleanClosed && !fence->half_written_tx) ? 1U : 0U;

    if (st.magic_valid && st.bounds_valid && st.fence_clean) {
        st.live_expand_permitted = 1U;
    }
    return st;
}

#ifdef __cplusplus
}
#endif

#endif /* ELDEN_DATA_EXPAND_GATE_H */
