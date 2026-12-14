/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * CameraRdiGate.h - Boot-arg gate for Wave 53-S2 Active Camera CCI + VFE-Gen4
 * RDI Frame Capture Core (Cat 3 C3-04, Track AG-4).
 *
 * Hard invariants:
 *   - Default elden-cam-rdi=0 (+0 B default boot-args, mmio_writes=0, ldo_writes=0).
 *   - Zero modification to drivers/EldenCamera/SharedBusSource.py (C2-24 safety base intact).
 *   - Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __mod_init_func).
 *   - Active CCI / WL2868C LDO / VFE-Gen4 RDI WM programming is permitted ONLY when
 *     boot-arg elden-cam-rdi=1 is explicitly passed and SMMU SID == 0x1c00.
 */
#ifndef ELDEN_CAMERA_RDI_GATE_H
#define ELDEN_CAMERA_RDI_GATE_H

#include <stdint.h>
#include "CameraRdiOffline.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ELDEN_CAM_RDI_BOOT_ARG          "elden-cam-rdi"
#define ELDEN_CAM_RDI_DEFAULT_ENABLED   0U
#define ELDEN_CAM_RDI_REQUIRED_SMMU_SID 0x1C00U

typedef struct EldenCamRdiGateStatus {
    uint32_t boot_arg_enabled;
    uint32_t smmu_sid_ok;
    uint32_t mmio_writes_allowed;
    uint32_t ldo_writes_allowed;
} EldenCamRdiGateStatus;

static inline EldenCamRdiGateStatus elden_cam_rdi_eval_gate(
    uint32_t boot_arg_val,
    uint32_t smmu_sid)
{
    EldenCamRdiGateStatus st;
    st.boot_arg_enabled = (boot_arg_val != 0U) ? 1U : 0U;
    st.smmu_sid_ok = (smmu_sid == ELDEN_CAM_RDI_REQUIRED_SMMU_SID) ? 1U : 0U;
    st.mmio_writes_allowed = (st.boot_arg_enabled && st.smmu_sid_ok) ? 1U : 0U;
    st.ldo_writes_allowed = st.mmio_writes_allowed;
    return st;
}

#ifdef __cplusplus
}
#endif

#endif /* ELDEN_CAMERA_RDI_GATE_H */
