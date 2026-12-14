/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750 / 21H461) Stage 2B Kernel Hook Helper (included by kern_exec.c).
 * Pure scalar ARM64 C11 (-mgeneral-regs-only, 0 FP/SIMD, 0 __mod_init_func).
 *
 * Enforces:
 *   - _Static_assert that ELDEN_P_LCOMPAT (0x02000000U) has zero overlap with XNU p_lflag.
 *   - Exact 7-daemon + AppStore.app whitelist via elden_compat_library_for_path().
 *   - Unconditional skip of 3rd-party non-platform binaries (csproc_get_platform_binary(p)).
 *   - Default-off 0 B boot-arg kill-switches: elden-no-location-fix=1, elden-no-appleid-fix=1.
 */
#include "EldenCompatInject.h"

_Static_assert(
    (ELDEN_P_LCOMPAT & (P_LVMRSRCOWNER | P_LTERM_DECRYPTFAIL | P_LTERM_JETSAM |
                        P_JETSAM_MASK | P_LNSPACE_RESOLVER)) == 0U,
    "ELDEN_P_LCOMPAT collides with XNU proc_internal.h p_lflag bit"
);

static bool
elden_compat_boot_flag_disabled(const char *arg_name)
{
    uint32_t disabled = 0U;
    return PE_parse_boot_argn(arg_name, &disabled, sizeof(disabled)) && disabled != 0U;
}

static const char *
elden_compat_resolve_target_library(struct image_params *imgp, bool is_third_party_app)
{
    if (imgp == NULL || is_third_party_app) {
        return NULL;
    }
    const bool loc_off = elden_compat_boot_flag_disabled("elden-no-location-fix");
    const bool aid_off = elden_compat_boot_flag_disabled("elden-no-appleid-fix");
    const bool inst_on = elden_compat_boot_flag_disabled(ELDEN_COMPAT_INSTALL_POLICY_ARG);
    if (loc_off && aid_off && !inst_on) {
        return NULL;
    }

    const char *path = NULL;
    char *vnbuf = NULL;
    if (imgp->ip_vp != NULLVP) {
        vnbuf = kalloc_data(MAXPATHLEN, Z_WAITOK);
        if (vnbuf != NULL) {
            int vnlen = MAXPATHLEN;
            if (vn_getpath(imgp->ip_vp, vnbuf, &vnlen) == 0 && vnbuf[0] == '/') {
                path = vnbuf;
            }
        }
    }
    if (path == NULL && imgp->ip_strings != NULL) {
        const size_t key_len = sizeof(EXECUTABLE_KEY) - 1U;
        if (strncmp(imgp->ip_strings, EXECUTABLE_KEY, key_len) == 0) {
            path = imgp->ip_strings + key_len;
        }
    }

    const char *lib = elden_compat_library_for_path_v2(path, is_third_party_app,
                                                       loc_off, aid_off, inst_on);
    if (vnbuf != NULL) {
        kfree_data(vnbuf, MAXPATHLEN);
    }
    return lib;
}

static bool
elden_compat_env_list_contains(const char *list, const char *needle)
{
    const size_t nlen = strlen(needle);
    const char *p = list;
    while (p != NULL && *p != '\0') {
        const char *colon = strchr(p, ':');
        const size_t seg_len = colon ? (size_t)(colon - p) : strlen(p);
        if (seg_len == nlen && strncmp(p, needle, nlen) == 0) {
            return true;
        }
        p = colon ? (colon + 1) : NULL;
    }
    return false;
}

static int
elden_compat_inject_env(struct image_params *imgp, int pointer_size)
{
    if (pointer_size != 8) {
        return 0;
    }
    const char *library = elden_compat_resolve_target_library(imgp, false);
    if (library == NULL) {
        return 0;
    }

    static const char prefix[] = "DYLD_INSERT_LIBRARIES=";
    const size_t prefix_len = sizeof(prefix) - 1U;
    const size_t env_span = (size_t)(imgp->ip_strendp - imgp->ip_endargv);
    const size_t capacity = env_span + sizeof(prefix) + strlen(library) + 2U;
    char *value = kalloc_data(capacity, Z_WAITOK);
    if (value == NULL) {
        return ENOMEM;
    }
    memcpy(value, prefix, sizeof(prefix));

    char *entry = imgp->ip_endargv;
    while (entry < imgp->ip_strendp) {
        const size_t size = strlen(entry) + 1U;
        if (strncmp(entry, prefix, prefix_len) != 0) {
            entry += size;
            continue;
        }
        if (value[prefix_len] != '\0' && entry[prefix_len] != '\0') {
            strlcat(value, ":", capacity);
        }
        strlcat(value, entry + prefix_len, capacity);
        memmove(entry, entry + size, (size_t)(imgp->ip_strendp - entry) - size);
        imgp->ip_strendp -= size;
        imgp->ip_strspace += size;
        imgp->ip_argspace += size + pointer_size;
        imgp->ip_envc--;
    }

    if (!elden_compat_env_list_contains(value + prefix_len, library)) {
        if (value[prefix_len] != '\0') {
            strlcat(value, ":", capacity);
        }
        strlcat(value, library, capacity);
    }

    int error = exec_add_user_string(imgp, CAST_USER_ADDR_T(value), UIO_SYSSPACE, TRUE);
    kfree_data(value, capacity);
    if (error != 0) {
        return error;
    }
    if (imgp->ip_argspace < pointer_size) {
        return E2BIG;
    }
    imgp->ip_argspace -= pointer_size;
    imgp->ip_envc++;
    return 0;
}

static void
elden_compat_mark_proc(proc_t p, struct image_params *imgp)
{
    if (p == PROC_NULL) {
        return;
    }
    const bool is_platform = csproc_get_platform_binary(p) != 0;
    const bool enable = is_platform &&
        (elden_compat_resolve_target_library(imgp, !is_platform) != NULL);

    proc_lock(p);
    if (enable) {
        p->p_lflag |= ELDEN_P_LCOMPAT;
    } else {
        p->p_lflag &= ~ELDEN_P_LCOMPAT;
    }
    proc_unlock(p);
}
