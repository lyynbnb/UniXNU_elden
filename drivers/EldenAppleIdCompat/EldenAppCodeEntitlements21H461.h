/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / iPadOS 17.7 21H461) AMFI CoreEntitlements Factory Contract.
 * Harvested from brunostjohn/ios-on-switch-lmao (entitlements_factory_21H461.h).
 * Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __DATA,__mod_init_func).
 */
#ifndef ELDEN_APP_CODE_ENTITLEMENTS_21H461_H
#define ELDEN_APP_CODE_ENTITLEMENTS_21H461_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "EldenAppCodePolicy.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ELDEN_AMFI_FACTORY_DELTA_21H461 (-0x2848)

static const uint32_t elden_amfi_anchor_words_21h461[2] = {
    0xb4000140U, 0xa9bf7bfdU,
};

static const uint32_t elden_amfi_factory_words_21h461[8] = {
    0xd10183ffU, 0xa9025ff8U, 0xa90357f6U, 0xa9044ff4U,
    0xa9057bfdU, 0x910143fdU, 0xaa0203f3U, 0xaa0103f4U,
};

struct EldenAppCodeCapabilities {
    char identity[256];
    char team[256];
    void *xml;
    size_t xml_size;
};

#ifdef KERNEL
struct proc;
struct vnode;
struct cs_blob;

#define ELDEN_APP_CODE_CS_FLAGS (CS_VALID | CS_SIGNED | CS_ENTITLEMENTS_VALIDATED)

bool elden_app_entitlements_enabled(void);
bool elden_app_code_image(struct vnode *vp);
bool elden_app_code_process(struct proc *p);
void elden_app_code_exec(struct proc *p, bool enabled);
int elden_app_code_metadata(struct vnode *vp, void **data, size_t *size);
int elden_app_code_arch(struct vnode *vp, int64_t slice, int32_t *type, int32_t *subtype);
int elden_app_code_coverage(struct vnode *vp, int64_t slice, int64_t *coverage);
void *elden_app_code_native_dictionary(const void *der, size_t size);
void *elden_app_code_native_entitlements(const void *der, size_t size, const char *identity,
                                         struct cs_blob *blob);
int elden_app_code_capability_decode(const void *data, size_t size,
                                     struct EldenAppCodeCapabilities *result);
int elden_app_code_blob(struct vnode *vp, int64_t slice);
#endif

#ifdef __cplusplus
}
#endif

#endif /* ELDEN_APP_CODE_ENTITLEMENTS_21H461_H */
