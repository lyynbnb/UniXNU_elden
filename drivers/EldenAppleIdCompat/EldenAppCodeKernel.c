/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / iPadOS 17.7 21H461) SwitchAppCode Kernel Entitlement Loader.
 * Harvested from brunostjohn/ios-on-switch-lmao (89ca55eaa / 297ffe402):
 *   - kernel/switch/security/app_code.c
 *   - kernel/switch/security/entitlements_factory.c (XNU_10063_141_1 / 21H461 path)
 *
 * Opt-in behind boot-arg `elden-app-entitlements=1` (default 0, +0 B default boot-args).
 * Pure scalar ARM64 (-mgeneral-regs-only, 0 FP/SIMD, 0 __DATA,__mod_init_func).
 * Zero touches to NativeKeyStoreEvents.upstream.cpp or struct proc layout.
 */
#include <sys/param.h>
#include <sys/errno.h>
#include <sys/malloc.h>
#include <sys/namei.h>
#include <sys/proc_internal.h>
#include <sys/stat.h>
#include <sys/systm.h>
#include <sys/vnode_internal.h>
#include <sys/uio.h>
#include <mach-o/loader.h>
#include <kern/debug.h>
#include <kern/kalloc.h>
#include <libkern/libkern.h>
#include <libkern/amfi/amfi.h>
#include <pexpert/pexpert.h>

#include "EldenCompatInject.h"
#include "EldenAppCodeEntitlements21H461.h"

_Static_assert((ELDEN_P_LAPP_CODE & (P_LDELAYTERM | P_LHASTASK | P_LTERM | P_LEXIT | P_LPEXIT |
    P_LTRANSCOMMIT | P_LINTRANSIT | P_LTRANSWAIT | P_LTRACED | P_LSIGEXC | P_LNOATTACH | P_LPPWAIT |
    P_LPTHREADJITALLOWLIST | P_LPTHREADJITFREEZELATE | P_LTRACE_WAIT | P_LLIMCHANGE | P_LLIMWAIT | P_LWAITED |
    P_LINSIGNAL | P_LCUSTOM_STACK | P_LRAGE_VNODES | P_LREGISTER | P_LVMRSRCOWNER | P_LTERM_DECRYPTFAIL |
    P_LTERM_JETSAM | P_LNSPACE_RESOLVER | ELDEN_P_LCOMPAT)) == 0U,
    "ELDEN_P_LAPP_CODE overlaps XNU p_lflag or ELDEN_P_LCOMPAT");

bool
elden_app_entitlements_enabled(void)
{
    static int cached = -1;
    int val = __atomic_load_n(&cached, __ATOMIC_RELAXED);
    if (val < 0) {
        uint32_t arg = 0U;
        PE_parse_boot_argn(ELDEN_APP_ENTITLEMENTS_BOOT_ARG, &arg, sizeof(arg));
        val = (arg != 0U) ? 1 : 0;
        __atomic_store_n(&cached, val, __ATOMIC_RELAXED);
    }
    return val != 0;
}

static __attribute__((noreturn)) void
elden_entitlements_abort(const CERuntime_t runtime, const char *format, ...)
{
    (void)runtime;
    (void)format;
    panic("EldenAppCode: CoreEntitlements runtime invariant failed");
}

static bool
elden_entitlements_verify_entry(uintptr_t address, const uint32_t *expected, size_t count)
{
    if (address == 0U || (address & 3U) != 0U) {
        return false;
    }
    return elden_app_code_entry_match((const uint32_t *)address, expected, count);
}

static uintptr_t
elden_entitlements_factory_21h461(const void *der, size_t size)
{
    if (der == NULL || size == 0U || size > ELDEN_CAPABILITIES_MAX_SIZE ||
        amfi == NULL || amfi->OSEntitlements_invalidate == NULL) {
        return 0U;
    }
    const uintptr_t anchor = (uintptr_t)amfi->OSEntitlements_invalidate;
    const uintptr_t factory = (uintptr_t)((intptr_t)anchor + ELDEN_AMFI_FACTORY_DELTA_21H461);
    if (!elden_entitlements_verify_entry(anchor, elden_amfi_anchor_words_21h461, 2U) ||
        !elden_entitlements_verify_entry(factory, elden_amfi_factory_words_21h461, 8U)) {
        return 0U;
    }
    return factory;
}

void *
elden_app_code_native_dictionary(const void *der, size_t size)
{
    if (!elden_app_entitlements_enabled() || der == NULL || size == 0U ||
        size > ELDEN_CAPABILITIES_MAX_SIZE || amfi == NULL) {
        return NULL;
    }
    const coreentitlements_t *ce = &amfi->CoreEntitlements;
    if (!ce->Validate || !ce->AcquireUnmanagedContext || !amfi->query_context_to_object) {
        return NULL;
    }
    const struct CERuntime runtime = {
        .version = CE_RUNTIME_VERSION,
        .abort = elden_entitlements_abort,
    };
    CEValidationResult validated = {0};
    struct CEQueryContext context = {0};
    const uint8_t *bytes = (const uint8_t *)der;
    if (ce->Validate(&runtime, &validated, bytes, bytes + size) != ce->kNoError ||
        ce->AcquireUnmanagedContext(&runtime, validated, &context) != ce->kNoError) {
        return NULL;
    }
    return amfi->query_context_to_object(&context);
}

void *
elden_app_code_native_entitlements(const void *der, size_t size, const char *identity, struct cs_blob *blob)
{
    if (!elden_app_entitlements_enabled() || identity == NULL || identity[0] == '\0') {
        return NULL;
    }
    const uintptr_t factory = elden_entitlements_factory_21h461(der, size);
    if (factory == 0U || !amfi->CoreEntitlements.Validate) {
        return NULL;
    }
    const struct CERuntime runtime = {
        .version = CE_RUNTIME_VERSION,
        .abort = elden_entitlements_abort,
    };
    CEValidationResult validated = {0};
    const uint8_t *bytes = (const uint8_t *)der;
    if (amfi->CoreEntitlements.Validate(&runtime, &validated, bytes, bytes + size) !=
        amfi->CoreEntitlements.kNoError) {
        return NULL;
    }
    return ((void *(*)(const CEValidationResult *, struct cs_blob *, bool))factory)(&validated, blob, false);
}

static int
elden_app_code_lookup(const char *path, struct vnode **vp)
{
    struct nameidata *nd = kalloc_type(struct nameidata, Z_WAITOK);
    if (nd == NULL) {
        return ENOMEM;
    }
    NDINIT(nd, LOOKUP, OP_LOOKUP, NOFOLLOW, UIO_SYSSPACE, CAST_USER_ADDR_T(path), vfs_context_kernel());
    nd->ni_flag |= NAMEI_NOFOLLOW_ANY;
    const int error = namei(nd);
    if (error == 0) {
        *vp = nd->ni_vp;
        nameidone(nd);
    }
    kfree_type(struct nameidata, nd);
    return error;
}

bool
elden_app_code_image(struct vnode *vp)
{
    if (!elden_app_entitlements_enabled() || vp == NULLVP || !vnode_isreg(vp)) {
        return false;
    }
    mount_t mp = vnode_mount(vp);
    if (mp == NULL || (vfs_flags(mp) & MNT_RDONLY) != 0U) {
        return false;
    }
    char *path = zalloc(ZV_NAMEI);
    if (path == NULL) {
        return false;
    }
    int length = MAXPATHLEN;
    bool enabled = false;
    if (vn_getpath(vp, path, &length) == 0) {
        const size_t end = elden_app_code_bundle_end(path);
        if (end != 0U && end + sizeof("/" ELDEN_APP_CODE_MARKER) <= MAXPATHLEN) {
            memcpy(path + end, "/" ELDEN_APP_CODE_MARKER, sizeof("/" ELDEN_APP_CODE_MARKER));
            vnode_t marker = NULLVP;
            if (elden_app_code_lookup(path, &marker) == 0) {
                struct vnode_attr va;
                VATTR_INIT(&va);
                VATTR_WANTED(&va, va_mode);
                VATTR_WANTED(&va, va_data_size);
                VATTR_WANTED(&va, va_nlink);
                if (vnode_getattr(marker, &va, vfs_context_kernel()) == 0 && VATTR_ALL_SUPPORTED(&va)) {
                    enabled = elden_app_code_marker_valid(vnode_isreg(marker), va.va_mode,
                                                          va.va_data_size, va.va_nlink);
                }
                vnode_put(marker);
            }
        }
    }
    zfree(ZV_NAMEI, path);
    return enabled;
}

bool
elden_app_code_process(struct proc *p)
{
    return p != PROC_NULL &&
           ((__atomic_load_n(&p->p_lflag, __ATOMIC_RELAXED) & ELDEN_P_LAPP_CODE) != 0U);
}

void
elden_app_code_exec(struct proc *p, bool enabled)
{
    if (p == PROC_NULL) {
        return;
    }
    /* Unused local flag preserves prelinked kexts' struct proc layout. */
    proc_lock(p);
    if (enabled) {
        p->p_lflag |= ELDEN_P_LAPP_CODE;
    } else {
        p->p_lflag &= ~ELDEN_P_LAPP_CODE;
    }
    proc_unlock(p);
}

static int
elden_app_code_read(struct vnode *vp, void *data, size_t size, off_t offset)
{
    int resid = 0;
    int error = vn_rdwr(UIO_READ, vp, data, (int)size, offset, UIO_SYSSPACE, 0,
                        vfs_context_ucred(vfs_context_kernel()), &resid, current_proc());
    return error ? error : (resid ? EBADMACHO : 0);
}

int
elden_app_code_metadata(struct vnode *vp, void **data, size_t *size)
{
    if (!elden_app_entitlements_enabled() || vp == NULLVP || data == NULL || size == NULL) {
        return EINVAL;
    }
    char *path = zalloc(ZV_NAMEI);
    if (path == NULL) {
        return ENOMEM;
    }
    int length = MAXPATHLEN;
    int error = vn_getpath(vp, path, &length);
    vnode_t metadata = NULLVP;
    *data = NULL;
    *size = 0U;
    if (error == 0) {
        const size_t used = strlen(path);
        if (used + sizeof(ELDEN_APP_CODE_ENTITLEMENTS_SUFFIX) > MAXPATHLEN) {
            error = ENAMETOOLONG;
        } else {
            memcpy(path + used, ELDEN_APP_CODE_ENTITLEMENTS_SUFFIX,
                   sizeof(ELDEN_APP_CODE_ENTITLEMENTS_SUFFIX));
        }
    }
    if (error == 0) {
        error = elden_app_code_lookup(path, &metadata);
    }
    zfree(ZV_NAMEI, path);
    if (error != 0) {
        return error;
    }
    struct vnode_attr va;
    VATTR_INIT(&va);
    VATTR_WANTED(&va, va_mode);
    VATTR_WANTED(&va, va_data_size);
    VATTR_WANTED(&va, va_nlink);
    error = vnode_getattr(metadata, &va, vfs_context_kernel());
    if (error == 0 && (!VATTR_ALL_SUPPORTED(&va) ||
        !elden_app_code_metadata_attr_valid(vnode_isreg(metadata), va.va_mode,
                                            va.va_data_size, va.va_nlink))) {
        error = EINVAL;
    }
    if (error == 0) {
        *size = (size_t)va.va_data_size;
        *data = kalloc_data(*size, Z_WAITOK);
        if (*data == NULL) {
            error = ENOMEM;
        } else {
            error = elden_app_code_read(metadata, *data, *size, 0);
        }
    }
    vnode_put(metadata);
    if (error != 0 && *data != NULL) {
        kfree_data(*data, *size);
        *data = NULL;
        *size = 0U;
    }
    return error;
}

int
elden_app_code_arch(struct vnode *vp, int64_t slice, int32_t *type, int32_t *subtype)
{
    struct mach_header_64 header;
    int error = elden_app_code_read(vp, &header, sizeof(header), slice);
    if (error == 0 && (header.magic != MH_MAGIC_64 || header.cputype != CPU_TYPE_ARM64)) {
        error = EBADMACHO;
    }
    if (error == 0) {
        *type = header.cputype;
        *subtype = header.cpusubtype & ~CPU_SUBTYPE_MASK;
    }
    return error;
}

int
elden_app_code_coverage(struct vnode *vp, int64_t slice, int64_t *coverage)
{
    off_t file_size = 0;
    int error = vnode_size(vp, &file_size, vfs_context_kernel());
    if (error != 0) {
        return error;
    }
    if (slice < 0 || slice >= file_size || file_size < 8) {
        return EINVAL;
    }
    uint8_t prefix[32];
    error = elden_app_code_read(vp, prefix, 8U, 0);
    if (error != 0) {
        return error;
    }
    const size_t fat_bytes = elden_app_code_fat_bytes(prefix, 8U);
    if (fat_bytes == 0U || (uint64_t)fat_bytes > (uint64_t)file_size) {
        return EBADMACHO;
    }
    uint8_t *fat = kalloc_data(fat_bytes, Z_WAITOK);
    if (fat == NULL) {
        return ENOMEM;
    }
    error = elden_app_code_read(vp, fat, fat_bytes, 0);
    uint64_t slice_size = 0ULL;
    if (error == 0 && !elden_app_code_slice_size(fat, fat_bytes, (uint64_t)file_size, (uint64_t)slice, &slice_size)) {
        error = EBADMACHO;
    }
    kfree_data(fat, fat_bytes);
    if (error != 0) {
        return error;
    }
    if (slice_size < sizeof(prefix)) {
        return EBADMACHO;
    }
    error = elden_app_code_read(vp, prefix, sizeof(prefix), slice);
    if (error != 0) {
        return error;
    }
    const uint32_t bytes = elden_app_code_u32(prefix + 20);
    if (bytes == 0U || bytes > 256U * 1024U || (uint64_t)bytes > slice_size - sizeof(prefix)) {
        return EBADMACHO;
    }
    const size_t size = sizeof(prefix) + (size_t)bytes;
    uint8_t *commands = kalloc_data(size, Z_WAITOK);
    if (commands == NULL) {
        return ENOMEM;
    }
    error = elden_app_code_read(vp, commands, size, slice);
    uint64_t end = 0ULL;
    if (error == 0 && !elden_app_code_macho_coverage(commands, size, slice_size, &end)) {
        error = EBADMACHO;
    }
    if (error == 0) {
        *coverage = (int64_t)end;
    }
    kfree_data(commands, size);
    return error;
}
