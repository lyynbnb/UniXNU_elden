/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / 21H461) Pure-Scalar Install Policy Core Implementation.
 * Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __mod_init_func).
 */
#include "EldenInstallPolicyCore.h"

EldenAdHocCdLayout elden_adhoc_cd_compute_layout(uint64_t code_limit,
                                                 size_t ident_len,
                                                 uint32_t special_slots) {
    EldenAdHocCdLayout out;
    out.code_limit = 0U;
    out.code_slots = 0U;
    out.special_slots = 0U;
    out.ident_offset = 0U;
    out.hash_offset = 0U;
    out.cd_length = 0U;
    out.superblob_length = 0U;
    out.valid = 0U;

    if (code_limit == 0ULL || code_limit > 0x7FFFFFFFULL ||
        ident_len == 0U || ident_len > 255U || special_slots > 16U) {
        return out;
    }

    const uint64_t slots64 = (code_limit + (uint64_t)(ELDEN_CS_PAGE_SIZE_4K - 1U)) >> ELDEN_CS_PAGE_SHIFT_4K;
    if (slots64 == 0ULL || slots64 > 0x00100000ULL) {
        return out;
    }

    const uint32_t ident_off = ELDEN_CS_CD_HEADER_V20400_BYTES;
    const uint32_t ident_bytes = (uint32_t)(ident_len + 1U);
    const uint32_t special_bytes = special_slots * ELDEN_CS_SHA256_LEN;
    const uint32_t hash_off = ident_off + ident_bytes + special_bytes;
    const uint64_t code_hash_bytes = slots64 * (uint64_t)ELDEN_CS_SHA256_LEN;
    const uint64_t cd_len64 = (uint64_t)hash_off + code_hash_bytes;
    const uint64_t sb_len64 = 12ULL + 8ULL + cd_len64; /* CS_SuperBlob(12) + 1 CS_BlobIndex(8) + CD */
    if (sb_len64 > 0x08000000ULL) {
        return out;
    }

    out.code_limit = (uint32_t)code_limit;
    out.code_slots = (uint32_t)slots64;
    out.special_slots = special_slots;
    out.ident_offset = ident_off;
    out.hash_offset = hash_off;
    out.cd_length = (uint32_t)cd_len64;
    out.superblob_length = (uint32_t)sb_len64;
    out.valid = 1U;
    return out;
}

bool elden_adhoc_macho_needs_4k_resign(bool has_signature,
                                       uint8_t page_shift,
                                       uint8_t hash_type) {
    if (!has_signature) {
        return true;
    }
    if (page_shift != ELDEN_CS_PAGE_SHIFT_4K) {
        return true;
    }
    if (hash_type != ELDEN_CS_HASHTYPE_SHA256) {
        return true;
    }
    return false;
}

bool elden_install_ipa_admit_21h461(uint32_t min_os_major,
                                    uint32_t min_os_minor,
                                    uint32_t cryptid,
                                    bool has_arm64_slice,
                                    bool has_ipad_family,
                                    bool has_unsupported_hw_caps,
                                    bool install_policy_enabled) {
    if (cryptid != 0U || !has_arm64_slice) {
        return false;
    }
    if (min_os_major > ELDEN_TARGET_OS_MAJOR_21H461 ||
        (min_os_major == ELDEN_TARGET_OS_MAJOR_21H461 && min_os_minor > ELDEN_TARGET_OS_MINOR_21H461)) {
        return false;
    }
    if (!install_policy_enabled && (!has_ipad_family || has_unsupported_hw_caps)) {
        return false;
    }
    return true;
}
