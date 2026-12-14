/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / iPadOS 17.7 21H461) Pure-Scalar Install Policy Core.
 * Harvested from brunostjohn/ios-on-switch-lmao commit 5924d8be48 (SwitchInstallPolicy).
 *
 * Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __mod_init_func).
 * Provides deterministic CS_CodeDirectory v0x20400 4K ad-hoc layout math and
 * 21H461 capability/device-family admission checks for staged third-party IPAs.
 */
#ifndef ELDEN_INSTALL_POLICY_CORE_H
#define ELDEN_INSTALL_POLICY_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ELDEN_CS_MAGIC_EMBEDDED_SIGNATURE  0xFADE0CC0U
#define ELDEN_CS_MAGIC_CODEDIRECTORY       0xFADE0C02U
#define ELDEN_CS_CD_VERSION_20400          0x00020400U
#define ELDEN_CS_ADHOC_FLAG                0x00000002U
#define ELDEN_CS_HASHTYPE_SHA256           2U
#define ELDEN_CS_SHA256_LEN                32U
#define ELDEN_CS_PAGE_SHIFT_4K             12U
#define ELDEN_CS_PAGE_SIZE_4K              4096U
#define ELDEN_CS_CD_HEADER_V20400_BYTES    88U
#define ELDEN_TARGET_OS_MAJOR_21H461       17U
#define ELDEN_TARGET_OS_MINOR_21H461       7U

typedef struct EldenAdHocCdLayout {
    uint32_t code_limit;
    uint32_t code_slots;
    uint32_t special_slots;
    uint32_t ident_offset;
    uint32_t hash_offset;
    uint32_t cd_length;
    uint32_t superblob_length;
    uint32_t valid;
} EldenAdHocCdLayout;

/*
 * Compute deterministic CS_CodeDirectory v0x20400 (CS_ADHOC, 4096 B pages, SHA-256)
 * layout sizes for an unsigned/re-signed Mach-O slice of `code_limit` bytes.
 */
EldenAdHocCdLayout elden_adhoc_cd_compute_layout(uint64_t code_limit,
                                                 size_t ident_len,
                                                 uint32_t special_slots);

/*
 * Returns true if a Mach-O slice needs 4K ad-hoc re-signing on 21H461
 * (missing signature, non-4K page_shift != 12, or non-SHA-256 hash_type != 2).
 */
bool elden_adhoc_macho_needs_4k_resign(bool has_signature,
                                       uint8_t page_shift,
                                       uint8_t hash_type);

/*
 * 21H461 staged IPA admission gate (MinimumOSVersion <= 17.7, cryptid == 0,
 * arm64 present, and device-family/capability override when install_policy_enabled).
 */
bool elden_install_ipa_admit_21h461(uint32_t min_os_major,
                                    uint32_t min_os_minor,
                                    uint32_t cryptid,
                                    bool has_arm64_slice,
                                    bool has_ipad_family,
                                    bool has_unsupported_hw_caps,
                                    bool install_policy_enabled);

#ifdef __cplusplus
}
#endif

#endif /* ELDEN_INSTALL_POLICY_CORE_H */
