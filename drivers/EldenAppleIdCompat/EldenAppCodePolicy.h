/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / iPadOS 17.7 21H461) SwitchAppCode Kernel Entitlement Policy.
 * Harvested from brunostjohn/ios-on-switch-lmao (commits 89ca55eaa / 297ffe402):
 *   - kernel/switch/include/switch/capabilities.h
 *   - kernel/switch/include/switch/app_code_rules.h
 *   - kernel/switch/include/switch/app_code_macho.h
 *
 * Security & ABI contract:
 *   - Strictly opt-in via boot-arg `elden-app-entitlements=1` (default 0, +0 B default boot-args).
 *   - Zero touches to NativeKeyStoreEvents.upstream.cpp or prelinked kext struct proc layout.
 *   - Uses dedicated unused p_lflag bit ELDEN_P_LAPP_CODE (0x00000100U; disjoint from ELDEN_P_LCOMPAT).
 *   - Allows app-identity, Keychain access groups, and App Groups while strictly blocking
 *     platform-application, no-sandbox, allow-root, get-task-allow, run-unsigned-code,
 *     wildcards, and com.apple.* privileged/private namespaces.
 *   - Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __DATA,__mod_init_func).
 */
#ifndef ELDEN_APP_CODE_POLICY_H
#define ELDEN_APP_CODE_POLICY_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define ELDEN_APP_ENTITLEMENTS_BOOT_ARG       "elden-app-entitlements"
#define ELDEN_APP_CODE_MARKER                 ".SwitchUnsigned"
#define ELDEN_APP_CODE_ENTITLEMENTS_SUFFIX    ".SwitchEntitlements"
#define ELDEN_P_LAPP_CODE                     0x00000100U
#define ELDEN_APP_CODE_METADATA               2U

#define ELDEN_CAPABILITIES_MAX_SIZE           65536U
#define ELDEN_CAPABILITIES_MAX_DEPTH          8U
#define ELDEN_CAPABILITIES_IDENTITY_MAX       255U

static inline bool elden_app_code_amfi_policy(const char *name) {
    return name != NULL &&
           name[0] == 'A' && name[1] == 'M' && name[2] == 'F' && name[3] == 'I' && name[4] == '\0';
}

static inline size_t elden_app_code_bundle_end(const char *path) {
    static const char *const roots[2] = {
        "/private/var/containers/Bundle/Application/",
        "/var/containers/Bundle/Application/",
    };
    if (path == NULL) {
        return 0U;
    }
    for (size_t root = 0U; root < 2U; ++root) {
        size_t at = 0U;
        while (roots[root][at] != '\0' && roots[root][at] == path[at]) {
            ++at;
        }
        if (roots[root][at] != '\0') {
            continue;
        }
        for (unsigned component = 0U; component < 2U; ++component) {
            const size_t begin = at;
            while (path[at] != '\0' && path[at] != '/') {
                ++at;
            }
            if (at == begin ||
                (at == begin + 1U && path[begin] == '.') ||
                (at == begin + 2U && path[begin] == '.' && path[begin + 1U] == '.')) {
                return 0U;
            }
            if (path[at] != '/') {
                return 0U;
            }
            if (component == 1U) {
                return path[at + 1U] != '\0' ? at : 0U;
            }
            ++at;
        }
    }
    return 0U;
}

static inline bool elden_app_code_marker_valid(bool regular, uint32_t mode, uint64_t size, uint64_t links) {
    /* Marker discards signing privileges; ownership cannot grant any. */
    return regular && (mode & 07777U) == 0600U && size == 0ULL && links == 1ULL;
}

static inline bool elden_app_code_metadata_attr_valid(bool regular, uint32_t mode, uint64_t size, uint64_t links) {
    return regular && (mode & 07777U) == 0600U && links == 1ULL &&
           size > 0ULL && size <= (uint64_t)ELDEN_CAPABILITIES_MAX_SIZE;
}

static inline int elden_capability_prefix(const char *value, const char *prefix) {
    return strncmp(value, prefix, strlen(prefix)) == 0;
}

static inline int elden_capability_namespace(const char *value, const char *prefix) {
    const size_t length = strlen(prefix);
    return strncmp(value, prefix, length) == 0 && (value[length] == '\0' || value[length] == '.');
}

static inline int elden_app_code_capability_group_allowed(const char *value) {
    if (value == NULL || value[0] == '\0' || strchr(value, '*') != NULL || strchr(value, '?') != NULL ||
        elden_capability_namespace(value, "apple") ||
        elden_capability_namespace(value, "group.apple") ||
        elden_capability_namespace(value, "com.apple") ||
        elden_capability_namespace(value, "group.com.apple") ||
        elden_capability_namespace(value, "systemgroup") ||
        elden_capability_namespace(value, "group.system")) {
        return 0;
    }
    for (const char *part = value; *part != '\0'; ++part) {
        if (*part == '.' && elden_capability_namespace(part + 1, "com.apple")) {
            return 0;
        }
    }
    return 1;
}

static inline int elden_app_code_capability_group_key(const char *key) {
    return strcmp(key, "keychain-access-groups") == 0 ||
           strcmp(key, "com.apple.security.application-groups") == 0 ||
           strcmp(key, "com.apple.developer.icloud-container-identifiers") == 0 ||
           strcmp(key, "com.apple.developer.ubiquity-container-identifiers") == 0 ||
           strcmp(key, "com.apple.developer.parent-application-identifiers") == 0 ||
           strcmp(key, "com.apple.developer.icloud-container-development-container-identifiers") == 0;
}

static inline int elden_app_code_capability_identity_key(const char *key) {
    return strcmp(key, "application-identifier") == 0 ||
           strcmp(key, "com.apple.application-identifier") == 0 ||
           strcmp(key, "com.apple.developer.team-identifier") == 0 ||
           strcmp(key, "com.apple.developer.associated-application-identifier") == 0 ||
           strcmp(key, "com.apple.developer.ubiquity-kvstore-identifier") == 0;
}

static inline int elden_app_code_capability_key_allowed(const char *key) {
    static const char *const denied[27] = {
        "platform-application",
        "get-task-allow",
        "task_for_pid-allow",
        "run-unsigned-code",
        "dynamic-codesigning",
        "seatbelt-profiles",
        "no-sandbox",
        "no-container",
        "allow-root",
        "proc_info-allow",
        "skip-library-validation",
        "allow-jit",
        "allow-unsigned-executable-memory",
        "com.apple.developer.system-extension",
        "com.apple.developer.driverkit",
        "com.apple.developer.endpoint-security",
        "com.apple.developer.endpointsecurity",
        "com.apple.developer.kernel",
        "com.apple.developer.security",
        "com.apple.developer.system-container",
        "com.apple.developer.debug",
        "com.apple.developer.private",
        "com.apple.developer.privileged",
        "com.apple.developer.root",
        "com.apple.developer.platform",
        "com.apple.developer.no-sandbox",
        "com.apple.developer.no-container",
    };
    if (key == NULL || key[0] == '\0' || strchr(key, '*') != NULL || strchr(key, '?') != NULL) {
        return 0;
    }
    for (size_t i = 0U; i < 27U; ++i) {
        const size_t length = strlen(denied[i]);
        if (strncmp(key, denied[i], length) == 0 && (key[length] == '\0' || key[length] == '.')) {
            return 0;
        }
    }
    if (elden_app_code_capability_group_key(key) || elden_app_code_capability_identity_key(key)) {
        return 1;
    }
    if (elden_capability_prefix(key, "com.apple.")) {
        return elden_capability_prefix(key, "com.apple.developer.");
    }
    return strchr(key, '.') != NULL ||
           strcmp(key, "aps-environment") == 0 ||
           strcmp(key, "inter-app-audio") == 0 ||
           strcmp(key, "beta-reports-active") == 0;
}

static inline uint32_t elden_app_code_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline uint64_t elden_app_code_u64(const uint8_t *p) {
    return (uint64_t)elden_app_code_u32(p) | ((uint64_t)elden_app_code_u32(p + 4) << 32);
}

static inline uint32_t elden_app_code_be32(const uint8_t *p) {
    return (uint32_t)p[3] | ((uint32_t)p[2] << 8) | ((uint32_t)p[1] << 16) | ((uint32_t)p[0] << 24);
}

static inline uint64_t elden_app_code_be64(const uint8_t *p) {
    return ((uint64_t)elden_app_code_be32(p) << 32) | (uint64_t)elden_app_code_be32(p + 4);
}

static inline size_t elden_app_code_fat_bytes(const uint8_t *p, size_t size) {
    if (p == NULL || size < 8U) {
        return 0U;
    }
    const uint32_t magic = elden_app_code_be32(p);
    if (magic != 0xcafebabeU && magic != 0xcafebabfU) {
        return 8U;
    }
    const uint32_t count = elden_app_code_be32(p + 4);
    return (count != 0U && count <= 256U) ? (8U + (size_t)count * (magic == 0xcafebabfU ? 32U : 20U)) : 0U;
}

static inline bool elden_app_code_slice_size(const uint8_t *p, size_t size, uint64_t file_size,
                                             uint64_t slice, uint64_t *result) {
    const size_t bytes = elden_app_code_fat_bytes(p, size);
    if (bytes == 0U || size < bytes || result == NULL) {
        return false;
    }
    if (bytes == 8U) {
        if (slice != 0ULL) {
            return false;
        }
        *result = file_size;
        return true;
    }
    const bool wide = elden_app_code_be32(p) == 0xcafebabfU;
    const size_t stride = wide ? 32U : 20U;
    bool found = false;
    for (size_t at = 8U; at < bytes; at += stride) {
        const uint64_t offset = wide ? elden_app_code_be64(p + at + 8) : (uint64_t)elden_app_code_be32(p + at + 8);
        const uint64_t length = wide ? elden_app_code_be64(p + at + 16) : (uint64_t)elden_app_code_be32(p + at + 12);
        if (offset < (uint64_t)bytes || length == 0ULL || offset > file_size || length > file_size - offset) {
            return false;
        }
        if (offset == slice) {
            if (found) {
                return false;
            }
            found = true;
            *result = length;
        }
        for (size_t other = 8U; other < at; other += stride) {
            const uint64_t lo = wide ? elden_app_code_be64(p + other + 8) : (uint64_t)elden_app_code_be32(p + other + 8);
            const uint64_t len = wide ? elden_app_code_be64(p + other + 16) : (uint64_t)elden_app_code_be32(p + other + 12);
            if (offset < lo + len && lo < offset + length) {
                return false;
            }
        }
    }
    return found;
}

static inline bool elden_app_code_macho_coverage(const uint8_t *p, size_t size, uint64_t slice_size,
                                                 uint64_t *coverage) {
    if (p == NULL || coverage == NULL || size < 32U ||
        elden_app_code_u32(p) != 0xfeedfacfU || elden_app_code_u32(p + 4) != 0x0100000cU) {
        return false;
    }
    const uint32_t count = elden_app_code_u32(p + 16);
    const uint32_t bytes = elden_app_code_u32(p + 20);
    if (count == 0U || bytes < 8U || bytes > 256U * 1024U || slice_size < 32ULL ||
        (uint64_t)bytes > slice_size - 32ULL || (size_t)bytes > size - 32U) {
        return false;
    }
    size_t at = 32U;
    uint64_t end = 32ULL + (uint64_t)bytes;
    bool executable = false;
    for (uint32_t i = 0U; i < count; ++i) {
        if (32U + (size_t)bytes - at < 8U) {
            return false;
        }
        const uint32_t command = elden_app_code_u32(p + at);
        const uint32_t length = elden_app_code_u32(p + at + 4);
        if (length < 8U || (length & 7U) != 0U || (size_t)length > 32U + (size_t)bytes - at) {
            return false;
        }
        if (command == 0x19U) {
            if (length < 72U || elden_app_code_u32(p + at + 64) > (length - 72U) / 80U) {
                return false;
            }
            const uint64_t offset = elden_app_code_u64(p + at + 40);
            const uint64_t amount = elden_app_code_u64(p + at + 48);
            if (offset > slice_size || amount > slice_size - offset) {
                return false;
            }
            if (end < offset + amount) {
                end = offset + amount;
            }
            if ((elden_app_code_u32(p + at + 60) & 4U) != 0U && amount != 0ULL) {
                executable = true;
            }
        }
        at += (size_t)length;
    }
    if (at != 32U + (size_t)bytes || !executable) {
        return false;
    }
    *coverage = end;
    return true;
}

static inline bool elden_app_code_entry_hint(uint32_t word) {
    return word == 0xd503245fU || word == 0xd503237fU;
}

static inline bool elden_app_code_entry_branch(uint32_t word) {
    return (word & 0xfc000000U) == 0x14000000U;
}

static inline bool elden_app_code_relocated_branch(uint32_t word, size_t skipped, uint32_t *relocated) {
    if (!elden_app_code_entry_branch(word) || skipped >= ((size_t)1U << 26) || relocated == NULL) {
        return false;
    }
    const uint32_t raw = word & 0x03ffffffU;
    const int64_t limit = (int64_t)1 << 25;
    const int64_t imm = (raw & 0x02000000U) ? ((int64_t)raw - ((int64_t)1 << 26)) : (int64_t)raw;
    const int64_t adjusted = imm + (int64_t)skipped;
    if (adjusted < -limit || adjusted >= limit) {
        return false;
    }
    *relocated = 0x14000000U | (uint32_t)((uint64_t)adjusted & 0x03ffffffULL);
    return true;
}

static inline bool elden_app_code_entry_match(const uint32_t *actual, const uint32_t *expected, size_t count) {
    if (actual == NULL || expected == NULL || count == 0U) {
        return false;
    }
    bool exact = true;
    for (size_t i = 0U; i < count; ++i) {
        if (actual[i] != expected[i] && !(expected[i] == 0xd503237fU && actual[i] == 0xd503201fU)) {
            exact = false;
            break;
        }
    }
    if (exact) {
        return true;
    }
    size_t skipped = 0U;
    while (skipped < count && elden_app_code_entry_hint(expected[skipped])) {
        ++skipped;
    }
    if (skipped == 0U || skipped == count) {
        return false;
    }
    for (size_t i = skipped; i < count; ++i) {
        uint32_t want = expected[i];
        if (elden_app_code_entry_branch(want)) {
            if (i + 1U != count || !elden_app_code_relocated_branch(want, skipped, &want)) {
                return false;
            }
        }
        if (actual[i - skipped] != want) {
            return false;
        }
    }
    if (elden_app_code_entry_branch(expected[count - 1U])) {
        for (size_t i = count - skipped; i < count; ++i) {
            if (actual[i] != 0xd503201fU) {
                return false;
            }
        }
    }
    return true;
}

#ifdef __cplusplus
}
#endif

#endif /* ELDEN_APP_CODE_POLICY_H */
