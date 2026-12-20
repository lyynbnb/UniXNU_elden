
#include <sys/dirent.h>
#include <sys/sysctl.h>

/* Wave 29x32: Apple PMU monotonic clock sysctls (aligned with ios-on-switch-lmao SwitchMonotonicClock.cpp).
 * Fixes 21H461 locationd SIGABRT crash-loop inside CoreTime TMSetSourceUnavailable! */
struct w29x32_latched_time {
    uint64_t monotonic_usec;
    uint64_t mach_time;
};
static uint64_t w29x32_mono_base_usec;
static int64_t w29x32_mono_offset_usec;
static int w29x32_mono_offset_set;
static int w29x32_mono_registered;
static struct sysctl_oid w29x32_mono_oids[4];

static struct w29x32_latched_time w29x32_mono_latch(void) {
    struct w29x32_latched_time t;
    uint64_t ns = 0;
    t.mach_time = mach_absolute_time();
    absolutetime_to_nanoseconds(t.mach_time, &ns);
    t.monotonic_usec = w29x32_mono_base_usec + (ns / 1000ULL);
    return t;
}

static int w29x32_mono_sec SYSCTL_HANDLER_ARGS {
    (void)oidp; (void)arg1; (void)arg2;
    uint32_t secs = (uint32_t)(w29x32_mono_latch().monotonic_usec / 1000000ULL);
    return SYSCTL_OUT(req, &secs, sizeof(secs));
}

static int w29x32_mono_usecs SYSCTL_HANDLER_ARGS {
    (void)oidp; (void)arg1; (void)arg2;
    struct w29x32_latched_time t = w29x32_mono_latch();
    size_t len = sizeof(t);
    if (req->oldptr && req->oldlen < len) len = req->oldlen;
    return SYSCTL_OUT(req, &t, len);
}

static int w29x32_mono_rate SYSCTL_HANDLER_ARGS {
    (void)oidp; (void)arg1; (void)arg2;
    uint64_t rate = 1000ULL;
    return SYSCTL_OUT(req, &rate, sizeof(rate));
}

static int w29x32_mono_offset SYSCTL_HANDLER_ARGS {
    (void)oidp; (void)arg1; (void)arg2;
    int64_t off = 0;
    if (__atomic_load_n(&w29x32_mono_offset_set, __ATOMIC_ACQUIRE)) {
        off = __atomic_load_n(&w29x32_mono_offset_usec, __ATOMIC_RELAXED);
    } else {
        clock_sec_t cs = 0;
        clock_usec_t cu = 0;
        clock_get_calendar_microtime(&cs, &cu);
        struct w29x32_latched_time t = w29x32_mono_latch();
        uint64_t utc_usec = (uint64_t)cs * 1000000ULL + (uint64_t)cu;
        off = (int64_t)(utc_usec - t.monotonic_usec);
    }
    int err = SYSCTL_OUT(req, &off, sizeof(off));
    if (err || !req->newptr) return err;
    int64_t next = 0;
    err = SYSCTL_IN(req, &next, sizeof(next));
    if (err) return err;
    __atomic_store_n(&w29x32_mono_offset_usec, next, __ATOMIC_RELAXED);
    __atomic_store_n(&w29x32_mono_offset_set, 1, __ATOMIC_RELEASE);
    return 0;
}

static void w29x32_init_oid(struct sysctl_oid *oid, const char *name, int kind,
    int (*handler) SYSCTL_HANDLER_ARGS, const char *fmt, const char *descr) {
    memset(oid, 0, sizeof(*oid));
    oid->oid_parent = &sysctl__kern_children;
    oid->oid_number = OID_AUTO;
    oid->oid_kind = kind | CTLFLAG_OID2;
    oid->oid_name = name;
    oid->oid_handler = handler;
    oid->oid_fmt = fmt;
    oid->oid_descr = descr;
    oid->oid_version = SYSCTL_OID_VERSION;
}

/* Wave 42: Single authoritative kern.monotonicclock* registration source (CTLFLAG_ANYBODY, rate_us=1000).
 * Do NOT also invoke dormant wave30d bind_vfsops elden_rtc_register_monotonic_sysctls(). */
volatile int elden_monotonic_clock_owner = 0;

/* Wave 52-S7: Reclaim disk1s1 (2 GiB Data partition) by purging CrashReporter dumps &
 * os_log Persist/Special/HighVolume/Signpost files. Fixes ENOSPC (err 28) causing
 * Preferences exit & Spotlight crash-loop. Pure scalar, 0 FP/SIMD. Kill-switch: elden-no-disk-clean=1. */
static __attribute__((noinline)) void
elden_w52_reclaim_dir_files(proc_t p, user_addr_t scratch, const char *dir_path,
    uint8_t *kbuf, char *fpath, size_t fpath_sz, unsigned *unlinked)
{
    size_t plen = strlen(dir_path) + 1;
    if (plen > 0x200) return;
    if (copyout(dir_path, scratch, plen) != 0) return;
    int32_t fd = -1, res = 0;
    struct open_args op = {.path = scratch, .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW, .mode = 0};
    if (open(p, &op, &fd) != 0) return;
    int64_t pos = 0;
    int err = copyout(&pos, scratch + 0x200, sizeof(pos));
    for (unsigned iter = 0; !err && iter < 128; ++iter) {
        user_ssize_t nread = 0;
        struct getdirentries64_args gd = {
            .fd = fd, .buf = scratch + 0x210, .bufsize = 2048, .position = scratch + 0x200
        };
        err = getdirentries64(p, &gd, &nread);
        if (err || nread <= 0 || nread > 2048) break;
        if (copyin(scratch + 0x210, kbuf, (size_t)nread) != 0) break;
        size_t off = 0;
        while (off + 21 <= (size_t)nread) {
            uint16_t reclen = 0, namlen = 0;
            memcpy(&reclen, kbuf + off + 16, sizeof(reclen));
            memcpy(&namlen, kbuf + off + 18, sizeof(namlen));
            uint8_t dtype = kbuf[off + 20];
            if (reclen < 21 || off + reclen > (size_t)nread) break;
            if (dtype != 4 && namlen > 0 && (size_t)namlen < (size_t)reclen - 21) {
                const char *nm = (const char *)(kbuf + off + 21);
                if (!(namlen == 1 && nm[0] == '.') && !(namlen == 2 && nm[0] == '.' && nm[1] == '.')) {
                    int n = snprintf(fpath, fpath_sz, "%s/%.*s", dir_path, (int)namlen, nm);
                    if (n > 0 && (size_t)n + 1 <= 0x200 && copyout(fpath, scratch, (size_t)n + 1) == 0) {
                        struct unlink_args ul = {.path = scratch};
                        if (unlink(p, &ul, &res) == 0) (*unlinked)++;
                    }
                }
            }
            off += reclen;
        }
    }
    struct close_args cl = {.fd = fd};
    (void)sys_close(p, &cl, &res);
}

static __attribute__((noinline)) void
elden_w52_reclaim_disk1s1(proc_t p, user_addr_t scratch)
{
    extern volatile uint32_t native_data_persist_state;
    unsigned no_clean = 0;
    if (PE_parse_boot_argn("elden-no-disk-clean", &no_clean, sizeof(no_clean)) && no_clean != 0) {
        return;
    }
    unsigned force_clean = 0;
    (void)PE_parse_boot_argn("elden-disk-clean", &force_clean, sizeof(force_clean));
    if (native_data_persist_state == 2u && force_clean == 0u) {
        printf("ELDEN_DISK_CLEAN skipped=1 reason=persistent-110g\n");
        return;
    }
    static const char *const kCleanDirs[7] = {
        "/private/var/mobile/Library/Logs/CrashReporter",
        "/private/var/mobile/Library/Logs/CrashReporter/Retired",
        "/private/var/logs/CrashReporter",
        "/private/var/db/diagnostics/Persist",
        "/private/var/db/diagnostics/Special",
        "/private/var/db/diagnostics/HighVolume",
        "/private/var/db/diagnostics/Signpost",
    };
    uint8_t *kbuf = (uint8_t *)kalloc_data(2048 + 448, Z_WAITOK);
    if (!kbuf) return;
    char *fpath = (char *)(kbuf + 2048);
    unsigned unlinked = 0;
    for (unsigned di = 0; di < 7u; ++di) {
        elden_w52_reclaim_dir_files(p, scratch, kCleanDirs[di], kbuf, fpath, 448, &unlinked);
    }
    kfree_data(kbuf, 2048 + 448);
    printf("ELDEN_DISK_CLEAN unlinked=%u dirs=7\n", unlinked);
}

/* Wave 42-05: Ensure Keychains/installd/protected/trustd/vm dirs exist and are writable
 * on persistent LUN0 Data without mutating the 99:99 anonymous data-seed.json fixture.
 * Default-on with 0 B boot-arg kill-switch: elden-no-appleid-fix=1. Pure scalar, 0 FP/SIMD. */
static __attribute__((noinline)) void elden_w42_05_appleid_dir_perms(proc_t p, user_addr_t scratch) {
    unsigned no_aid = 0;
    int skip_aid = (PE_parse_boot_argn("elden-no-appleid-fix", &no_aid, sizeof(no_aid)) && no_aid != 0) ? 1 : 0;
    extern volatile uint32_t native_data_persist_state;
    uint32_t pstate = native_data_persist_state;
    int w42_err = 0;
    unsigned chmod_ok = 0;
    static const char *const kW42Dirs[5] = {
        "/private/var/Keychains",
        "/private/var/installd",
        "/private/var/protected",
        "/private/var/protected/trustd",
        "/private/var/vm",
    };
    if (!skip_aid) {
        for (unsigned di = 0; di < 5u; ++di) {
            const char *dp = kW42Dirs[di];
            size_t dlen = strlen(dp) + 1;
            int32_t dr = 0;
            int e = copyout(dp, scratch, dlen);
            if (!e) {
                struct mkdir_args md = {.path = scratch, .mode = 0775};
                e = mkdir(p, &md, &dr);
                if (e == EEXIST) e = 0;
            }
            if (!e && pstate == 2u) {
                struct chmod_args cm = {.path = scratch, .mode = 0775};
                int ce = chmod(p, &cm, &dr);
                if (ce == 0) {
                    ++chmod_ok;
                } else if (!w42_err) {
                    w42_err = ce;
                }
            } else if (e && !w42_err) {
                w42_err = e;
            }
        }
    }
    printf("ELDEN_W42_05_DIR_PERMS ok=%d skipped=%d persist=%u dirs=5 chmod_ok=%u err=%d\n",
        (skip_aid || w42_err == 0) ? 1 : 0, skip_aid, pstate, chmod_ok, w42_err);
}

/* Wave 52-S18: Auto-stage gpuaddon lib/libEldenInstallPolicy.dylib -> /usr/lib/ via
 * readonly union bindfs mount (/private/var/ngpu/lib -> /usr/lib) when present on Data.
 * Pure scalar ARM64 (-mgeneral-regs-only, 0 FP/SIMD, 0 new locks, +0 B default boot-args). */
static volatile int elden_install_policy_stage_status = -1;
static volatile int elden_install_policy_mount_stage = 0;

static __attribute__((noinline)) void elden_w52_s18_stage_install_policy_dylib(proc_t p, user_addr_t scratch) {
    static const char src_dir[] = "/private/var/ngpu/lib";
    static const char src_file[] = "/private/var/ngpu/lib/libEldenInstallPolicy.dylib";
    static const char dst_dir[] = "/usr/lib";
    static const char dst_file[] = "/usr/lib/libEldenInstallPolicy.dylib";
    vfs_context_t ctx = vfs_context_current();
    vnode_t vp = NULLVP;
    int err = vnode_lookup(src_file, VNODE_LOOKUP_NOFOLLOW, &vp, ctx);
    if (err != 0) {
        __atomic_store_n(&elden_install_policy_stage_status, err, __ATOMIC_RELEASE);
        printf("ELDEN_INSTALL_POLICY_STAGE present=0 mount_stage=0 status=%d\n", err);
        return;
    }
    struct vnode_attr va;
    VATTR_INIT(&va);
    VATTR_WANTED(&va, va_data_size);
    VATTR_WANTED(&va, va_mode);
    VATTR_WANTED(&va, va_uid);
    VATTR_WANTED(&va, va_gid);
    err = vnode_getattr(vp, &va, ctx);
    uint64_t fsize = (!err && VATTR_IS_SUPPORTED(&va, va_data_size)) ? va.va_data_size : 0ULL;
    if (err || vnode_vtype(vp) != VREG || fsize == 0ULL || fsize > (2ULL * 1024ULL * 1024ULL)) {
        vnode_put(vp);
        int st = err ? err : EINVAL;
        __atomic_store_n(&elden_install_policy_stage_status, st, __ATOMIC_RELEASE);
        printf("ELDEN_INSTALL_POLICY_STAGE present=0 bytes=%llu mount_stage=0 status=%d\n",
            (unsigned long long)fsize, st);
        return;
    }
    int mode_err = 0;
    if (!VATTR_IS_SUPPORTED(&va, va_mode) || (va.va_mode & 07777u) != 0555u ||
        !VATTR_IS_SUPPORTED(&va, va_uid) || va.va_uid != 0u ||
        !VATTR_IS_SUPPORTED(&va, va_gid) || va.va_gid != 0u) {
        struct vnode_attr va_set;
        VATTR_INIT(&va_set);
        VATTR_SET(&va_set, va_mode, 0555);
        VATTR_SET(&va_set, va_uid, 0);
        VATTR_SET(&va_set, va_gid, 0);
        mode_err = vnode_setattr(vp, &va_set, ctx);
    }
    vnode_put(vp);
    vp = NULLVP;

    volatile int lib_stage = 0;
    volatile int lib_status = -1;
    native_gpu_addon_mount(p, scratch, 0x800, src_dir, sizeof(src_dir), dst_dir, sizeof(dst_dir),
        "/usr/lib/dyld", dst_file, &lib_stage, &lib_status);
    __atomic_store_n(&elden_install_policy_mount_stage, lib_stage, __ATOMIC_RELAXED);
    __atomic_store_n(&elden_install_policy_stage_status, lib_status, __ATOMIC_RELEASE);
    printf("ELDEN_INSTALL_POLICY_STAGE present=1 bytes=%llu mode_err=%d mount_stage=%d status=%d\n",
        (unsigned long long)fsize, mode_err, lib_stage, lib_status);
}

static void w29x32_register_monotonic_clock(void) {
    if (__atomic_exchange_n(&w29x32_mono_registered, 1, __ATOMIC_ACQ_REL)) return;
    clock_sec_t cs = 0;
    clock_usec_t cu = 0;
    clock_get_calendar_microtime(&cs, &cu);
    if ((int64_t)cs > 946684800LL) {
        w29x32_mono_base_usec = (uint64_t)((int64_t)cs - 946684800LL) * 1000000ULL;
    } else {
        w29x32_mono_base_usec = 1000000ULL;
    }
    const int kRead = CTLFLAG_RD | CTLFLAG_KERN | CTLFLAG_LOCKED | CTLFLAG_ANYBODY;
    const int kRW = CTLFLAG_RW | CTLFLAG_KERN | CTLFLAG_LOCKED;
    w29x32_init_oid(&w29x32_mono_oids[0], "monotonicclock", CTLTYPE_INT | kRead,
        w29x32_mono_sec, "IU", "elapsed time");
    w29x32_init_oid(&w29x32_mono_oids[1], "monotonicclock_usecs", CTLTYPE_QUAD | kRead,
        w29x32_mono_usecs, "Q", "elapsed time");
    w29x32_init_oid(&w29x32_mono_oids[2], "monotonicclock_rate_usecs", CTLTYPE_QUAD | kRead,
        w29x32_mono_rate, "Q", "elapsed time rate");
    w29x32_init_oid(&w29x32_mono_oids[3], "monotoniclock_offset_usecs", CTLTYPE_QUAD | kRW,
        w29x32_mono_offset, "Q", "calendar time offset");
    for (unsigned i = 0; i < 4u; ++i) sysctl_register_oid(&w29x32_mono_oids[i]);
    __atomic_store_n(&elden_monotonic_clock_owner, 1, __ATOMIC_RELEASE);
    printf("ELDEN_MONOTONIC_CLOCK registered=4 owner=watchdog-policy rate_us=1000 base_sec=%llu\n",
        (unsigned long long)(w29x32_mono_base_usec / 1000000ULL));
}

/* Kept for Wave 37s1 ELDEN_TIMED_CACHE substring check */
static int w29x30_has_sub(const char *s, unsigned len, const char *sub) {
    unsigned slen = (unsigned)strlen(sub);
    if (slen == 0u || len < slen) return 0;
    for (unsigned i = 0; i + slen <= len; ++i) {
        unsigned j = 0;
        while (j < slen && s[i + j] == sub[j]) ++j;
        if (j == slen) return 1;
    }
    return 0;
}

/* Wave 42 (W42-03): Zero-spam lock-free proc_prepareexit crash-loop counter & serial health/exits RPC.
 * Replaces expired ew29x30-diag date scanner. Pure scalar ARM64, 0 FP/SIMD, 0 new locks, 0 boot-args. */
#define ELDEN_W42_EXIT_SLOTS 32u
#define ELDEN_W42_PINNED_SLOTS 12u
struct elden_w42_exit_slot {
    volatile uint32_t state;     /* 0=empty, 1=claiming, 2=ready */
    char name[32];
    volatile uint32_t exits;
    volatile uint32_t sig_exits;
    volatile int32_t last_pid;
    volatile uint32_t last_sig;
    volatile uint32_t last_ns;
    volatile uint64_t last_code;
    volatile uint32_t last_cs;
};
static struct elden_w42_exit_slot elden_w42_exit_table[ELDEN_W42_EXIT_SLOTS];
static volatile uint64_t elden_w42_total_exits;
static volatile uint64_t elden_w42_sig_exits;
static volatile uint64_t elden_w42_cs_killed;
static volatile uint32_t elden_w42_app_exit_logs;
static volatile int elden_w42_rot_unlinked;
static volatile int elden_w42_policy_status_cache = -1;

static int elden_w42_name_eq(const char *a, const char *b) {
    for (unsigned i = 0; i < 31u; ++i) {
        if (a[i] != b[i]) return 0;
        if (a[i] == '\0') return 1;
    }
    return 1;
}

/* Wave 52-S8 (H11 Preferences/UI exit-telemetry fix): reserve slots 0..11 for
 * critical UI/system processes so early-boot one-shots cannot starve ELDEN_HEALTH
 * into false 0/0 readings, and rate-limit serial ELDEN_APP_EXIT on UI app exits. */
static int elden_w42_pinned_index(const char *name) {
    static const char *const pinned[ELDEN_W42_PINNED_SLOTS] = {
        "SpringBoard", "backboardd", "Preferences", "MobileNotes",
        "MobileSafari", "Spotlight", "MobileTimer", "securityd",
        "trustd", "locationd", "bluetoothd", "wifid",
    };
    for (unsigned i = 0; i < ELDEN_W42_PINNED_SLOTS; ++i) {
        if (elden_w42_name_eq(name, pinned[i])) return (int)i;
    }
    return -1;
}

void elden_w42_record_process_exit(int pid, const char *name, int rv,
    uint32_t ns, uint64_t code, uint32_t csflags);
void elden_w42_record_process_exit(int pid, const char *name, int rv,
    uint32_t ns, uint64_t code, uint32_t csflags) {
    const char *src = (name && name[0]) ? name : "?";
    char key[32];
    unsigned k = 0;
    while (k < 31u && src[k]) {
        key[k] = src[k];
        ++k;
    }
    key[k] = '\0';

    uint32_t sig = (uint32_t)(rv & 0x7f);
    __atomic_fetch_add(&elden_w42_total_exits, 1ULL, __ATOMIC_RELAXED);
    if (sig != 0u) __atomic_fetch_add(&elden_w42_sig_exits, 1ULL, __ATOMIC_RELAXED);
    if ((csflags & 0x01000000u) != 0u) __atomic_fetch_add(&elden_w42_cs_killed, 1ULL, __ATOMIC_RELAXED);

    int pin = elden_w42_pinned_index(key);
    if (pin >= 0 && pin <= 6 && (rv != 0 || sig != 0u || ns != 0u)) {
        uint32_t nlog = __atomic_fetch_add(&elden_w42_app_exit_logs, 1u, __ATOMIC_RELAXED);
        if (nlog < 16u) {
            printf("ELDEN_APP_EXIT name=%s pid=%d rv=0x%x sig=%u ns=%u code=0x%llx cs=0x%x\n",
                key, pid, rv, sig, ns, (unsigned long long)code, csflags);
        }
    }

    int idx = -1;
    if (pin >= 0) {
        uint32_t st = __atomic_load_n(&elden_w42_exit_table[pin].state, __ATOMIC_ACQUIRE);
        if (st == 2u) {
            idx = pin;
        } else {
            uint32_t expected = 0u;
            if (__atomic_compare_exchange_n(&elden_w42_exit_table[pin].state, &expected, 1u,
                    0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
                for (unsigned c = 0; c < 32u; ++c) elden_w42_exit_table[pin].name[c] = key[c];
                __atomic_store_n(&elden_w42_exit_table[pin].state, 2u, __ATOMIC_RELEASE);
                idx = pin;
            } else if (__atomic_load_n(&elden_w42_exit_table[pin].state, __ATOMIC_ACQUIRE) == 2u) {
                idx = pin;
            }
        }
    } else {
        for (unsigned i = ELDEN_W42_PINNED_SLOTS; i < ELDEN_W42_EXIT_SLOTS; ++i) {
            if (__atomic_load_n(&elden_w42_exit_table[i].state, __ATOMIC_ACQUIRE) == 2u &&
                elden_w42_name_eq(elden_w42_exit_table[i].name, key)) {
                idx = (int)i;
                break;
            }
        }
        if (idx < 0) {
            for (unsigned i = ELDEN_W42_PINNED_SLOTS; i < ELDEN_W42_EXIT_SLOTS; ++i) {
                uint32_t expected = 0u;
                if (__atomic_compare_exchange_n(&elden_w42_exit_table[i].state, &expected, 1u,
                        0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
                    for (unsigned c = 0; c < 32u; ++c) elden_w42_exit_table[i].name[c] = key[c];
                    __atomic_store_n(&elden_w42_exit_table[i].state, 2u, __ATOMIC_RELEASE);
                    idx = (int)i;
                    break;
                }
            }
        }
    }
    if (idx >= 0) {
        struct elden_w42_exit_slot *s = &elden_w42_exit_table[idx];
        __atomic_fetch_add(&s->exits, 1u, __ATOMIC_RELAXED);
        if (sig != 0u) __atomic_fetch_add(&s->sig_exits, 1u, __ATOMIC_RELAXED);
        __atomic_store_n(&s->last_pid, (int32_t)pid, __ATOMIC_RELAXED);
        __atomic_store_n(&s->last_sig, sig, __ATOMIC_RELAXED);
        __atomic_store_n(&s->last_ns, ns, __ATOMIC_RELAXED);
        __atomic_store_n(&s->last_code, code, __ATOMIC_RELAXED);
        __atomic_store_n(&s->last_cs, csflags, __ATOMIC_RELAXED);
    }
}

int elden_w42_format_health(char *buf, size_t cap);
int elden_w42_format_health(char *buf, size_t cap) {
    if (!buf || cap < 64u) return -1;
    static const char *const watch[] = {
        "SpringBoard", "backboardd", "Preferences", "securityd",
        "trustd", "locationd", "bluetoothd", "wifid", "installd",
    };
    int off = snprintf(buf, cap,
        "ELDEN_HEALTH policy=w42-lean11 status=%d mono=%d rot_ul=%d exits=%llu sig=%llu csk=%llu watch=",
        __atomic_load_n(&elden_w42_policy_status_cache, __ATOMIC_RELAXED),
        __atomic_load_n(&elden_monotonic_clock_owner, __ATOMIC_ACQUIRE),
        __atomic_load_n(&elden_w42_rot_unlinked, __ATOMIC_RELAXED),
        (unsigned long long)__atomic_load_n(&elden_w42_total_exits, __ATOMIC_RELAXED),
        (unsigned long long)__atomic_load_n(&elden_w42_sig_exits, __ATOMIC_RELAXED),
        (unsigned long long)__atomic_load_n(&elden_w42_cs_killed, __ATOMIC_RELAXED));
    if (off < 0 || (size_t)off >= cap) return -1;
    for (unsigned w = 0; w < (unsigned)(sizeof(watch) / sizeof(watch[0])); ++w) {
        uint32_t ex = 0u, se = 0u;
        for (unsigned i = 0; i < ELDEN_W42_EXIT_SLOTS; ++i) {
            if (__atomic_load_n(&elden_w42_exit_table[i].state, __ATOMIC_ACQUIRE) == 2u &&
                elden_w42_name_eq(elden_w42_exit_table[i].name, watch[w])) {
                ex = __atomic_load_n(&elden_w42_exit_table[i].exits, __ATOMIC_RELAXED);
                se = __atomic_load_n(&elden_w42_exit_table[i].sig_exits, __ATOMIC_RELAXED);
                break;
            }
        }
        int n = snprintf(buf + off, cap - (size_t)off, "%s%s:%u/%u", w ? "," : "", watch[w], ex, se);
        if (n < 0 || (size_t)(off + n) >= cap - 3u) break;
        off += n;
    }
    if ((size_t)off + 3u <= cap) {
        buf[off++] = '\r';
        buf[off++] = '\n';
        buf[off] = '\0';
    }
    return off;
}

int elden_w42_format_exits(char *buf, size_t cap);
int elden_w42_format_exits(char *buf, size_t cap) {
    if (!buf || cap < 64u) return -1;
    unsigned used = 0u;
    uint32_t counts[ELDEN_W42_EXIT_SLOTS];
    for (unsigned i = 0; i < ELDEN_W42_EXIT_SLOTS; ++i) {
        if (__atomic_load_n(&elden_w42_exit_table[i].state, __ATOMIC_ACQUIRE) == 2u) {
            counts[i] = __atomic_load_n(&elden_w42_exit_table[i].exits, __ATOMIC_RELAXED);
            if (counts[i] > 0u) ++used;
        } else {
            counts[i] = 0u;
        }
    }
    int off = snprintf(buf, cap,
        "ELDEN_EXIT_TOP total=%llu sig=%llu csk=%llu slots=%u/%u top=",
        (unsigned long long)__atomic_load_n(&elden_w42_total_exits, __ATOMIC_RELAXED),
        (unsigned long long)__atomic_load_n(&elden_w42_sig_exits, __ATOMIC_RELAXED),
        (unsigned long long)__atomic_load_n(&elden_w42_cs_killed, __ATOMIC_RELAXED),
        used, (unsigned)ELDEN_W42_EXIT_SLOTS);
    if (off < 0 || (size_t)off >= cap) return -1;
    unsigned printed = 0u;
    for (unsigned pick = 0; pick < 6u; ++pick) {
        int best = -1;
        uint32_t best_c = 0u;
        for (unsigned i = 0; i < ELDEN_W42_EXIT_SLOTS; ++i) {
            if (counts[i] > best_c) {
                best_c = counts[i];
                best = (int)i;
            }
        }
        if (best < 0) break;
        counts[best] = 0u;
        const struct elden_w42_exit_slot *s = &elden_w42_exit_table[best];
        int n = snprintf(buf + off, cap - (size_t)off, "%s%.20s:%u(s=%u,ns=%u,c=%llx)",
            printed ? ";" : "",
            s->name,
            best_c,
            __atomic_load_n(&s->last_sig, __ATOMIC_RELAXED),
            __atomic_load_n(&s->last_ns, __ATOMIC_RELAXED),
            (unsigned long long)__atomic_load_n(&s->last_code, __ATOMIC_RELAXED));
        if (n < 0 || (size_t)(off + n) >= cap - 3u) break;
        off += n;
        ++printed;
    }
    if (printed == 0u && (size_t)off + 6u < cap) {
        int n = snprintf(buf + off, cap - (size_t)off, "none");
        if (n > 0) off += n;
    }
    if ((size_t)off + 3u <= cap) {
        buf[off++] = '\r';
        buf[off++] = '\n';
        buf[off] = '\0';
    }
    return off;
}

// SPDX-License-Identifier: MIT
// Adapted from UniXNU's BootWatchdogPolicy.c: normal launchd overrides on RAM Data.
// Explicit board bring-up switch; no executable, trust, or critical-exit patches.
#include <sys/fcntl.h>
#include <sys/stat.h>
static volatile int elden_watchdog_policy_status = -1;

/* Wave 28p: One-shot idempotent PosterBoard SNAPSHOT_* cleanup on persistent Data.
 * Pure-scalar ARM64, zero FP/SIMD, never hardcodes UUID; unlinks SNAPSHOT_* regular files only
 * (preserves contents/, metadata plists, and PBFPosterExtensionDataStoreSQLiteDatabase.sqlite3). */
static int
elden_psnap_contains(const char *hay, size_t hlen, const char *needle, size_t nlen)
{
    if (!hay || !needle || nlen == 0 || hlen < nlen) return 0;
    for (size_t i = 0; i + nlen <= hlen; ++i) {
        size_t j = 0;
        while (j < nlen && hay[i + j] == needle[j]) ++j;
        if (j == nlen) return 1;
    }
    return 0;
}

static int
elden_psnap_list_dir(proc_t p, user_addr_t scratch, const char *dir_path, uint8_t *kbuf,
    char *out_names, size_t stride, unsigned max_items, unsigned *out_count, int dirs_only)
{
    *out_count = 0;
    size_t plen = strlen(dir_path) + 1;
    if (plen > 0x200) return ENAMETOOLONG;
    int err = copyout(dir_path, scratch, plen);
    if (err) return err;
    int32_t fd = -1, cl_res = 0;
    struct open_args op = {.path = scratch, .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW, .mode = 0};
    err = open(p, &op, &fd);
    if (err) return err;
    int64_t pos = 0;
    err = copyout(&pos, scratch + 0x200, sizeof(pos));
    for (unsigned iter = 0; !err && iter < 32 && *out_count < max_items; ++iter) {
        user_ssize_t nread = 0;
        struct getdirentries64_args gd = {
            .fd = fd, .buf = scratch + 0x210, .bufsize = 2048, .position = scratch + 0x200
        };
        err = getdirentries64(p, &gd, &nread);
        if (err || nread <= 0 || nread > 2048) break;
        err = copyin(scratch + 0x210, kbuf, (size_t)nread);
        if (err) break;
        size_t off = 0;
        while (off + 21 <= (size_t)nread && *out_count < max_items) {
            uint16_t reclen = 0, namlen = 0;
            memcpy(&reclen, kbuf + off + 16, sizeof(reclen));
            memcpy(&namlen, kbuf + off + 18, sizeof(namlen));
            uint8_t dtype = kbuf[off + 20];
            if (reclen < 21 || off + reclen > (size_t)nread) break;
            if (namlen > 0 && (size_t)namlen < (size_t)reclen - 21 && (size_t)namlen + 1 <= stride) {
                const char *nm = (const char *)(kbuf + off + 21);
                int is_dot = (namlen == 1 && nm[0] == '.') || (namlen == 2 && nm[0] == '.' && nm[1] == '.');
                if (!is_dot && (!dirs_only || dtype == 4 || dtype == 0)) {
                    char *dst = out_names + ((size_t)(*out_count) * stride);
                    memcpy(dst, nm, namlen);
                    dst[namlen] = '\0';
                    (*out_count)++;
                }
            }
            off += reclen;
        }
    }
    struct close_args cl = {.fd = fd};
    (void)sys_close(p, &cl, &cl_res);
    return err;
}

static void
elden_psnap_unlink_all_reg(proc_t p, user_addr_t scratch, const char *dir_path,
    uint8_t *kbuf, char *pbuf, size_t pbuf_sz, unsigned *removed)
{
    size_t plen = strlen(dir_path) + 1;
    if (plen > 0x200) return;
    if (copyout(dir_path, scratch, plen)) return;
    int32_t fd = -1, res = 0;
    struct open_args op = {.path = scratch, .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW, .mode = 0};
    if (open(p, &op, &fd)) return;
    int64_t pos = 0;
    int err = copyout(&pos, scratch + 0x200, sizeof(pos));
    for (unsigned iter = 0; !err && iter < 32; ++iter) {
        user_ssize_t nread = 0;
        struct getdirentries64_args gd = {
            .fd = fd, .buf = scratch + 0x210, .bufsize = 2048, .position = scratch + 0x200
        };
        err = getdirentries64(p, &gd, &nread);
        if (err || nread <= 0 || nread > 2048) break;
        if (copyin(scratch + 0x210, kbuf, (size_t)nread)) break;
        size_t off = 0;
        while (off + 21 <= (size_t)nread) {
            uint16_t reclen = 0, namlen = 0;
            memcpy(&reclen, kbuf + off + 16, sizeof(reclen));
            memcpy(&namlen, kbuf + off + 18, sizeof(namlen));
            uint8_t dtype = kbuf[off + 20];
            if (reclen < 21 || off + reclen > (size_t)nread) break;
            if (dtype != 4 && namlen > 0 && (size_t)namlen < (size_t)reclen - 21) {
                const char *nm = (const char *)(kbuf + off + 21);
                int is_dot = (namlen == 1 && nm[0] == '.') || (namlen == 2 && nm[0] == '.' && nm[1] == '.');
                if (!is_dot) {
                    int n = snprintf(pbuf, pbuf_sz, "%s/%.*s", dir_path, (int)namlen, nm);
                    if (n > 0 && (size_t)n + 1 <= 0x200 && copyout(pbuf, scratch, (size_t)n + 1) == 0) {
                        struct unlink_args ul = {.path = scratch};
                        if (unlink(p, &ul, &res) == 0) (*removed)++;
                    }
                }
            }
            off += reclen;
        }
    }
    struct close_args cl = {.fd = fd};
    (void)sys_close(p, &cl, &res);
}

static void
elden_psnap_unlink_gallery(proc_t p, user_addr_t scratch, const char *ver_dir,
    uint8_t *kbuf, char *pbuf, size_t pbuf_sz, unsigned *removed, unsigned *rt_removed)
{
    size_t plen = strlen(ver_dir) + 1;
    if (plen > 0x200) return;
    if (copyout(ver_dir, scratch, plen)) return;
    int32_t fd = -1, res = 0;
    struct open_args op = {.path = scratch, .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW, .mode = 0};
    if (open(p, &op, &fd)) return;
    int64_t pos = 0;
    int err = copyout(&pos, scratch + 0x200, sizeof(pos));
    for (unsigned iter = 0; !err && iter < 32; ++iter) {
        user_ssize_t nread = 0;
        struct getdirentries64_args gd = {
            .fd = fd, .buf = scratch + 0x210, .bufsize = 2048, .position = scratch + 0x200
        };
        err = getdirentries64(p, &gd, &nread);
        if (err || nread <= 0 || nread > 2048) break;
        if (copyin(scratch + 0x210, kbuf, (size_t)nread)) break;
        size_t off = 0;
        while (off + 21 <= (size_t)nread) {
            uint16_t reclen = 0, namlen = 0;
            memcpy(&reclen, kbuf + off + 16, sizeof(reclen));
            memcpy(&namlen, kbuf + off + 18, sizeof(namlen));
            uint8_t dtype = kbuf[off + 20];
            if (reclen < 21 || off + reclen > (size_t)nread) break;
            if (dtype != 4 && namlen >= 9 && (size_t)namlen < (size_t)reclen - 21) {
                const char *nm = (const char *)(kbuf + off + 21);
                int is_snap = (strncmp(nm, "SNAPSHOT_", 9) == 0);
                int is_rt = (namlen >= 16 && strncmp(nm, "RuntimeSnapshot-", 16) == 0) ||
                    (namlen >= 24 && strncmp(nm, "RuntimeSnapshotMetadata-", 24) == 0);
                if (is_snap || is_rt) {
                    int n = snprintf(pbuf, pbuf_sz, "%s/%.*s", ver_dir, (int)namlen, nm);
                    if (n > 0 && (size_t)n + 1 <= 0x200 && copyout(pbuf, scratch, (size_t)n + 1) == 0) {
                        struct unlink_args ul = {.path = scratch};
                        if (unlink(p, &ul, &res) == 0) {
                            if (is_rt) (*rt_removed)++;
                            else (*removed)++;
                        }
                    }
                }
            }
            off += reclen;
        }
    }
    struct close_args cl = {.fd = fd};
    (void)sys_close(p, &cl, &res);
}

struct elden_psnap_ctx {
    uint8_t dirbuf[2048];
    char meta[2048];
    char pbuf[512];
    char store_root[512];
    char app_uuids[128][64];
    char ver_names[8][32];
    char ext_names[32][128];
    char desc_names[64][64];
    char dver_names[16][32];
    char bundle_names[32][96];
    char leaf[512];
    char sub[512];
};

static __attribute__((noinline)) void
elden_poster_snap_clean_w28k(proc_t p, user_addr_t scratch)
{
    static const char marker_dir[] = "/private/var/mobile/Library/Caches";
    static const char marker_path[] = "/private/var/mobile/Library/Caches/.elden_poster_snap_clean_h19";
    static const char apps_dir[] = "/private/var/mobile/Containers/Data/Application";
    static const char poster_id[] = "com.apple.PosterBoard";
    static const char *const desc_kinds[3] = {"descriptors", "staticdescriptors", "configurations"};
    int32_t res = 0;
    int resnap = 0;
    PE_parse_boot_argn("elden-poster-resnap", &resnap, sizeof(resnap));
    if (resnap != 1 && copyout(marker_path, scratch, sizeof(marker_path)) == 0) {
        struct open_args chk = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
        if (open(p, &chk, &res) == 0) {
            struct close_args cl = {.fd = res};
            (void)sys_close(p, &cl, &res);
            printf("ELDEN_POSTER_SNAP clean=0 marker=w28r removed=0 runtime=0 bundles=0 err=0\n");
            return;
        }
    }
    struct elden_psnap_ctx *c = (struct elden_psnap_ctx *)kalloc_data(sizeof(*c), Z_WAITOK);
    if (!c) {
        printf("ELDEN_POSTER_SNAP clean=1 marker=w28r removed=0 runtime=0 bundles=0 err=%d\n", ENOMEM);
        return;
    }
    unsigned removed = 0, rt_removed = 0, bundle_removed = 0;
    unsigned app_cnt = 0;
    int clean_err = elden_psnap_list_dir(p, scratch, apps_dir, c->dirbuf,
        &c->app_uuids[0][0], sizeof(c->app_uuids[0]), 128, &app_cnt, 1);
    int found_poster = 0;
    for (unsigned i = 0; !clean_err && i < app_cnt && !found_poster; ++i) {
        int n = snprintf(c->store_root, sizeof(c->store_root),
            "%s/%s/Library/Application Support/PRBPosterExtensionDataStore", apps_dir, c->app_uuids[i]);
        if (n <= 0 || (size_t)n + 1 > 0x200) continue;
        if (copyout(c->store_root, scratch, (size_t)n + 1) != 0) continue;
        struct open_args dop = {.path = scratch, .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW, .mode = 0};
        if (open(p, &dop, &res) != 0) continue;
        struct close_args dcl = {.fd = res};
        (void)sys_close(p, &dcl, &res);
        int mn = snprintf(c->pbuf, sizeof(c->pbuf),
            "%s/%s/.com.apple.mobile_container_manager.metadata.plist", apps_dir, c->app_uuids[i]);
        if (mn > 0 && (size_t)mn + 1 <= 0x200 && copyout(c->pbuf, scratch, (size_t)mn + 1) == 0) {
            struct open_args mop = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
            int32_t mfd = -1;
            if (open(p, &mop, &mfd) == 0) {
                user_ssize_t mr = 0;
                struct read_args mrd = {.fd = mfd, .cbuf = scratch + 0x210, .nbyte = sizeof(c->meta)};
                if (read(p, &mrd, &mr) == 0 && mr > 0 && mr <= (user_ssize_t)sizeof(c->meta)) {
                    if (copyin(scratch + 0x210, c->meta, (size_t)mr) == 0 &&
                        elden_psnap_contains(c->meta, (size_t)mr, poster_id, sizeof(poster_id) - 1)) {
                        found_poster = 1;
                    }
                }
                struct close_args mcl = {.fd = mfd};
                (void)sys_close(p, &mcl, &res);
            }
        }
    }
    if (found_poster) {
        unsigned ver_cnt = 0;
        (void)elden_psnap_list_dir(p, scratch, c->store_root, c->dirbuf,
            &c->ver_names[0][0], sizeof(c->ver_names[0]), 8, &ver_cnt, 1);
        for (unsigned v = 0; v < ver_cnt; ++v) {
            int en = snprintf(c->pbuf, sizeof(c->pbuf), "%s/%s/Extensions", c->store_root, c->ver_names[v]);
            if (en <= 0 || (size_t)en >= sizeof(c->pbuf)) continue;
            unsigned ext_cnt = 0;
            (void)elden_psnap_list_dir(p, scratch, c->pbuf, c->dirbuf,
                &c->ext_names[0][0], sizeof(c->ext_names[0]), 32, &ext_cnt, 1);
            for (unsigned e = 0; e < ext_cnt; ++e) {
                for (unsigned k = 0; k < 3; ++k) {
                    int dn = snprintf(c->pbuf, sizeof(c->pbuf), "%s/%s/Extensions/%s/%s",
                        c->store_root, c->ver_names[v], c->ext_names[e], desc_kinds[k]);
                    if (dn <= 0 || (size_t)dn >= sizeof(c->pbuf)) continue;
                    unsigned desc_cnt = 0;
                    (void)elden_psnap_list_dir(p, scratch, c->pbuf, c->dirbuf,
                        &c->desc_names[0][0], sizeof(c->desc_names[0]), 64, &desc_cnt, 1);
                    for (unsigned d = 0; d < desc_cnt; ++d) {
                        int vn = snprintf(c->pbuf, sizeof(c->pbuf), "%s/%s/Extensions/%s/%s/%s/versions",
                            c->store_root, c->ver_names[v], c->ext_names[e], desc_kinds[k], c->desc_names[d]);
                        if (vn <= 0 || (size_t)vn >= sizeof(c->pbuf)) continue;
                        unsigned dver_cnt = 0;
                        (void)elden_psnap_list_dir(p, scratch, c->pbuf, c->dirbuf,
                            &c->dver_names[0][0], sizeof(c->dver_names[0]), 16, &dver_cnt, 1);
                        for (unsigned dv = 0; dv < dver_cnt; ++dv) {
                            int ln = snprintf(c->leaf, sizeof(c->leaf), "%s/%s/Extensions/%s/%s/%s/versions/%s",
                                c->store_root, c->ver_names[v], c->ext_names[e], desc_kinds[k],
                                c->desc_names[d], c->dver_names[dv]);
                            if (ln > 0 && (size_t)ln < sizeof(c->leaf)) {
                                elden_psnap_unlink_gallery(p, scratch, c->leaf, c->dirbuf, c->pbuf, sizeof(c->pbuf), &removed, &rt_removed);
                                /* iOS 17 active lock/home snapshots live under
                                 * scratch/SnapshotCache.cachedb/PosterSnapshotCache.bundle/SnapshotBundles/<id>/Snapshot.pks/{Contents,Resources} */
                                int bn = snprintf(c->pbuf, sizeof(c->pbuf),
                                    "%s/scratch/SnapshotCache.cachedb/PosterSnapshotCache.bundle/SnapshotBundles", c->leaf);
                                if (bn > 0 && (size_t)bn < sizeof(c->pbuf)) {
                                    unsigned bcnt = 0;
                                    (void)elden_psnap_list_dir(p, scratch, c->pbuf, c->dirbuf,
                                        &c->bundle_names[0][0], sizeof(c->bundle_names[0]), 32, &bcnt, 1);
                                    for (unsigned b = 0; b < bcnt; ++b) {
                                        int rn = snprintf(c->sub, sizeof(c->sub),
                                            "%s/scratch/SnapshotCache.cachedb/PosterSnapshotCache.bundle/SnapshotBundles/%s/Snapshot.pks/Resources",
                                            c->leaf, c->bundle_names[b]);
                                        if (rn > 0 && (size_t)rn < sizeof(c->sub)) {
                                            elden_psnap_unlink_all_reg(p, scratch, c->sub, c->dirbuf, c->pbuf, sizeof(c->pbuf), &bundle_removed);
                                        }
                                        int cn = snprintf(c->sub, sizeof(c->sub),
                                            "%s/scratch/SnapshotCache.cachedb/PosterSnapshotCache.bundle/SnapshotBundles/%s/Snapshot.pks/Contents",
                                            c->leaf, c->bundle_names[b]);
                                        if (cn > 0 && (size_t)cn < sizeof(c->sub)) {
                                            elden_psnap_unlink_all_reg(p, scratch, c->sub, c->dirbuf, c->pbuf, sizeof(c->pbuf), &bundle_removed);
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    kfree_data(c, sizeof(*c));
    if (clean_err == 0 || clean_err == ENOENT) {
        if (copyout(marker_dir, scratch, sizeof(marker_dir)) == 0) {
            struct mkdir_args md = {.path = scratch, .mode = 0755};
            (void)mkdir(p, &md, &res);
        }
        if (copyout(marker_path, scratch, sizeof(marker_path)) == 0) {
            struct open_args mk = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_NOFOLLOW, .mode = 0644};
            int32_t mfd = -1;
            if (open(p, &mk, &mfd) == 0) {
                struct fsync_args sy = {.fd = mfd};
                (void)fsync(p, &sy, &res);
                struct close_args cl = {.fd = mfd};
                (void)sys_close(p, &cl, &res);
            }
        }
    }
    printf("ELDEN_POSTER_SNAP clean=1 marker=w28r removed=%u runtime=%u bundles=%u err=%d\n", removed, rt_removed, bundle_removed, clean_err);
}

/* Wave 52-S4: Pure-scalar 1-shot idempotent LaunchServices reseed for staged system apps
 * (Notes, Freeform, Weather, Calendar, Reminders, Maps, Books).
 * Pure ARM64 scalar, 0 FP/SIMD, heap-allocated working buffer (stack <= 512 B),
 * 0 hardcoded UUIDs, +0 B boot-args (default enabled once; kill-switch: elden-ls-reseed=0). */
struct elden_ls_reseed_ctx {
    uint8_t dirbuf[2048];
    char uuids[128][64];
    char caches_dir[320];
    char fpath[448];
};

static int
elden_ls_has_suffix(const char *s, size_t slen, const char *suf, size_t suflen)
{
    if (!s || !suf || slen < suflen) return 0;
    return strncmp(s + (slen - suflen), suf, suflen) == 0;
}

static __attribute__((noinline)) void
elden_ls_unlink_csstores(proc_t p, user_addr_t scratch, const char *caches_dir,
    uint8_t *kbuf, char *fpath, size_t fpath_sz, unsigned *unlinked)
{
    static const char ls_prefix[] = "com.apple.LaunchServices-";
    const size_t ls_prefix_len = sizeof(ls_prefix) - 1;
    size_t plen = strlen(caches_dir) + 1;
    if (plen > 0x200) return;
    if (copyout(caches_dir, scratch, plen) != 0) return;
    int32_t fd = -1, res = 0;
    struct open_args op = {.path = scratch, .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW, .mode = 0};
    if (open(p, &op, &fd) != 0) return;
    int64_t pos = 0;
    int err = copyout(&pos, scratch + 0x200, sizeof(pos));
    for (unsigned iter = 0; !err && iter < 32; ++iter) {
        user_ssize_t nread = 0;
        struct getdirentries64_args gd = {
            .fd = fd, .buf = scratch + 0x210, .bufsize = 2048, .position = scratch + 0x200
        };
        err = getdirentries64(p, &gd, &nread);
        if (err || nread <= 0 || nread > 2048) break;
        if (copyin(scratch + 0x210, kbuf, (size_t)nread) != 0) break;
        size_t off = 0;
        while (off + 21 <= (size_t)nread) {
            uint16_t reclen = 0, namlen = 0;
            memcpy(&reclen, kbuf + off + 16, sizeof(reclen));
            memcpy(&namlen, kbuf + off + 18, sizeof(namlen));
            uint8_t dtype = kbuf[off + 20];
            if (reclen < 21 || off + reclen > (size_t)nread) break;
            if (dtype != 4 && namlen > ls_prefix_len && (size_t)namlen < (size_t)reclen - 21) {
                const char *nm = (const char *)(kbuf + off + 21);
                if (strncmp(nm, ls_prefix, ls_prefix_len) == 0 &&
                    (elden_ls_has_suffix(nm, (size_t)namlen, ".csstore", 8) ||
                     elden_ls_has_suffix(nm, (size_t)namlen, ".csstore-shm", 12) ||
                     elden_ls_has_suffix(nm, (size_t)namlen, ".csstore-wal", 12))) {
                    int n = snprintf(fpath, fpath_sz, "%s/%.*s", caches_dir, (int)namlen, nm);
                    if (n > 0 && (size_t)n + 1 <= 0x200 && copyout(fpath, scratch, (size_t)n + 1) == 0) {
                        struct unlink_args ul = {.path = scratch};
                        if (unlink(p, &ul, &res) == 0) (*unlinked)++;
                    }
                }
            }
            off += reclen;
        }
    }
    struct close_args cl = {.fd = fd};
    (void)sys_close(p, &cl, &res);
}

static __attribute__((noinline)) void
elden_ls_reseed_v1(proc_t p, user_addr_t scratch)
{
    static const char marker_dir[] = "/private/var/db";
    static const char marker_path[] = "/private/var/db/.elden_ls_reseed_h26";
    static const char daemon_root[] = "/private/var/mobile/Containers/Data/InternalDaemon";
    static const char dm_dir[] = "/private/var/datamigrator";
    static const char dm_sentinel[] = "/private/var/datamigrator/migrate";
    int32_t res = 0;
    int ls_reseed = 1;
    PE_parse_boot_argn("elden-ls-reseed", &ls_reseed, sizeof(ls_reseed));
    if (ls_reseed == 0) {
        printf("ELDEN_LS_RESEED unlinked=0 migrate=0 marker=-1\n");
        return;
    }
    if (copyout(marker_path, scratch, sizeof(marker_path)) == 0) {
        struct open_args chk = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
        int32_t mfd = -1;
        if (open(p, &chk, &mfd) == 0) {
            struct close_args cl = {.fd = mfd};
            (void)sys_close(p, &cl, &res);
            printf("ELDEN_LS_RESEED unlinked=0 migrate=0 marker=1\n");
            return;
        }
    }
    struct elden_ls_reseed_ctx *c = (struct elden_ls_reseed_ctx *)kalloc_data(sizeof(*c), Z_WAITOK);
    if (!c) {
        printf("ELDEN_LS_RESEED unlinked=0 migrate=0 marker=%d\n", -ENOMEM);
        return;
    }
    unsigned unlinked = 0;
    unsigned uuid_cnt = 0;
    int list_err = elden_psnap_list_dir(p, scratch, daemon_root, c->dirbuf,
        &c->uuids[0][0], sizeof(c->uuids[0]), 128, &uuid_cnt, 1);
    for (unsigned i = 0; !list_err && i < uuid_cnt; ++i) {
        int n = snprintf(c->caches_dir, sizeof(c->caches_dir),
            "%s/%s/Library/Caches", daemon_root, c->uuids[i]);
        if (n <= 0 || (size_t)n >= sizeof(c->caches_dir)) continue;
        elden_ls_unlink_csstores(p, scratch, c->caches_dir, c->dirbuf,
            c->fpath, sizeof(c->fpath), &unlinked);
    }
    kfree_data(c, sizeof(*c));
    int migrate_ok = 0;
    if (copyout(dm_dir, scratch, sizeof(dm_dir)) == 0) {
        struct mkdir_args md = {.path = scratch, .mode = 0755};
        int md_err = mkdir(p, &md, &res);
        if (md_err == 0 || md_err == EEXIST) {
            if (copyout(dm_sentinel, scratch, sizeof(dm_sentinel)) == 0) {
                struct open_args op = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_NOFOLLOW, .mode = 0644};
                int32_t sfd = -1;
                if (open(p, &op, &sfd) == 0) {
                    struct fsync_args sy = {.fd = sfd};
                    (void)fsync(p, &sy, &res);
                    struct close_args cl = {.fd = sfd};
                    (void)sys_close(p, &cl, &res);
                    migrate_ok = 1;
                }
            }
        }
    }
    int marker_ok = 0;
    if (migrate_ok == 1 && (list_err == 0 || list_err == ENOENT)) {
        if (copyout(marker_dir, scratch, sizeof(marker_dir)) == 0) {
            struct mkdir_args md = {.path = scratch, .mode = 0755};
            (void)mkdir(p, &md, &res);
        }
        if (copyout(marker_path, scratch, sizeof(marker_path)) == 0) {
            struct open_args mk = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_NOFOLLOW, .mode = 0644};
            int32_t mfd = -1;
            if (open(p, &mk, &mfd) == 0) {
                struct fsync_args sy = {.fd = mfd};
                (void)fsync(p, &sy, &res);
                struct close_args cl = {.fd = mfd};
                (void)sys_close(p, &cl, &res);
                marker_ok = 1;
            }
        }
    }
    printf("ELDEN_LS_RESEED unlinked=%u migrate=%d marker=%d\n", unlinked, migrate_ok, marker_ok);
}

static __attribute__((noinline)) int
elden_watchdog_policy(proc_t p, user_addr_t scratch)
{
    int enabled = 0;
    PE_parse_boot_argn("elden-disable-watchdogd", &enabled, sizeof(enabled));
    if (enabled != 1) return 0;
    if (native_owner_data_status != 0 || native_owner_data_readonly != 0 ||
        (native_owner_data_seed_size != UINT64_C(2147483648) && native_owner_data_seed_size != UINT64_C(118111600640))) return EINVAL;
    static const char directory[] = "/private/var/db/com.apple.xpc.launchd";
    static const char path[] = "/private/var/db/com.apple.xpc.launchd/disabled.plist";
    static const char marker[] = "/private/var/db/com.apple.xpc.launchd/disabled.migrated";
    static const char policy_basic[] = "<?xml version=\"1.0\"?><plist version=\"1.0\"><dict>"
        "<key>com.apple.watchdogd</key><true/></dict></plist>\n";
    static const char policy_unported[] = "<?xml version=\"1.0\"?><plist version=\"1.0\"><dict>"
        "<key>com.apple.watchdogd</key><true/>"
        "<key>com.apple.softwareupdateservicesd</key><true/>"
        "<key>com.apple.fairplayd.A2</key><true/>"
        "<key>com.apple.lskdd</key><true/>"
        "<key>com.apple.liveactivitiesd</key><true/>"
        "<key>com.apple.duetexpertd</key><true/>"
        "<key>com.apple.biomesyncd</key><true/>"
        "<key>com.apple.coreduetd</key><true/>"
        "<key>com.apple.audiomxd</key><true/>"
        "<key>com.apple.mobile.obliteration</key><true/>"
        "<key>com.apple.passd</key><true/>"
        "<key>com.apple.WebBookmarks.webbookmarksd</key><true/>"
        "<key>com.apple.contextstored</key><true/>"
        "<key>com.apple.suggestd</key><true/>"
        "<key>com.apple.healthd</key><true/>"
        "</dict></plist>\n";
    static const char policy_unported_prefs_safe[] = "<?xml version=\"1.0\"?><plist version=\"1.0\"><dict>"
        "<key>com.apple.watchdogd</key><true/>"
        "<key>com.apple.softwareupdateservicesd</key><true/>"
        "<key>com.apple.fairplayd.A2</key><true/>"
        "<key>com.apple.lskdd</key><true/>"
        "<key>com.apple.audiomxd</key><true/>"
        "<key>com.apple.mobile.obliteration</key><true/>"
        "<key>com.apple.passd</key><true/>"
        "<key>com.apple.WebBookmarks.webbookmarksd</key><true/>"
        "</dict></plist>\n";
    /* Wave 52-S16 opt-in elden-audiomxd=1: enable com.apple.audiomxd for BT A2DP (AW88461/AW86937 stay locked). */
    static const char policy_unported_prefs_safe_audiomxd[] = "<?xml version=\"1.0\"?><plist version=\"1.0\"><dict>"
        "<key>com.apple.watchdogd</key><true/>"
        "<key>com.apple.softwareupdateservicesd</key><true/>"
        "<key>com.apple.fairplayd.A2</key><true/>"
        "<key>com.apple.lskdd</key><true/>"
        "<key>com.apple.mobile.obliteration</key><true/>"
        "<key>com.apple.passd</key><true/>"
        "<key>com.apple.WebBookmarks.webbookmarksd</key><true/>"
        "</dict></plist>\n";
    int unported = 0;
    if (!PE_parse_boot_argn("elden-disable-unported-services", &unported, sizeof(unported)))
        PE_parse_boot_argn("edus", &unported, sizeof(unported));
    if (unported != 0 && unported != 1) return EINVAL;
    /* Wave 52-S9 (P0-1 Preferences 0x8badf00d fix): default-on lean 8-service policy matching
     * 21H461 ios-on-switch-lmao (re-enables coreduetd/contextstored/duetexpertd/biomesyncd/
     * liveactivitiesd/suggestd/healthd while keeping all 8 safety/mute/AKS/OTA guardrails off).
     * Instant rollback fuse: elden-prefs-unban=0 restores 15-service w42-lean11. */
    unsigned prefs_unban = 1u;
    PE_parse_boot_argn("elden-prefs-unban", &prefs_unban, sizeof(prefs_unban));
    int audiomxd_en = 0;
    (void)PE_parse_boot_argn("elden-audiomxd", &audiomxd_en, sizeof(audiomxd_en));
    audiomxd_en = (audiomxd_en == 1) ? 1 : 0;
    const char *policy = !unported ? policy_basic :
        (prefs_unban ? (audiomxd_en ? policy_unported_prefs_safe_audiomxd : policy_unported_prefs_safe) : policy_unported);
    printf("ELDEN_PREFS_POLICY unban=%u audiomxd=%u svcs=%u\n",
        prefs_unban ? 1u : 0u, (unsigned)audiomxd_en,
        !unported ? 1u : (prefs_unban ? (audiomxd_en ? 7u : 8u) : 15u));
    size_t policy_bytes = strlen(policy);
    if (policy_bytes > 0x1000) return EINVAL;

    int error = 0, fd = -1;
    int32_t result = 0;
    if ((error = copyout(directory, scratch, sizeof(directory)))) goto done;
    struct mkdir_args md = {.path=scratch, .mode=0755};
    error = mkdir(p, &md, &result);
    if (error && error != EEXIST) goto done;
    if ((error = copyout(path, scratch, sizeof(path)))) goto done;
    // A fresh RAM seed is required. Never replace a pre-existing policy or follow a link.
    int reused = 0;
    struct open_args op = {.path=scratch, .flags=O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW, .mode=0644};
    if ((error = open(p, &op, &result))) {
        extern volatile uint32_t native_data_persist_state;
        if (error == EEXIST && native_data_persist_state == 2) {
            struct open_args op_upd = {.path=scratch, .flags=O_WRONLY|O_TRUNC|O_NOFOLLOW, .mode=0644};
            if ((error = open(p, &op_upd, &result))) goto done;
            reused = 1;
        } else {
            goto done;
        }
    }
    fd = result;
    for (size_t sent = 0; sent < policy_bytes;) {
        size_t piece = (policy_bytes - sent) < 0x1f0 ? (policy_bytes - sent) : 0x1f0;
        if ((error = copyout(policy + sent, scratch + 0x200, piece))) goto done;
        struct write_args wr = {.fd=fd, .cbuf=scratch+0x200, .nbyte=piece};
        user_ssize_t written = 0;
        if ((error = write(p, &wr, &written))) goto done;
        if (written != (user_ssize_t)(piece)) { error=EIO; goto done; }
        sent += piece;
    }
    struct fchown_args owner = {.fd=fd, .uid=0, .gid=0};
    if ((error = fchown(p, &owner, &result))) goto done;
    struct fchmod_args mode = {.fd=fd, .mode=0644};
    if ((error = fchmod(p, &mode, &result))) goto done;
    struct fsync_args sync = {.fd=fd};
    if ((error = fsync(p, &sync, &result))) goto done;
    static struct stat64 st;
    memset(&st, 0, sizeof(st));
    struct fstat64_args sa = {.fd=fd, .ub=scratch+0x800};
    if ((error=sys_fstat64(p,&sa,&result)) || (error=copyin(sa.ub,&st,sizeof(st)))) goto done;
    if (st.st_uid || st.st_gid || !S_ISREG(st.st_mode) || (st.st_mode&0777)!=0644 ||
        st.st_size != (off_t)(policy_bytes)) error=EINVAL;
done:
    if (fd>=0) { struct close_args cl={.fd=fd}; int e=sys_close(p,&cl,&result); if(!error)error=e; }
    if (!error) {
        error=copyout(marker,scratch,sizeof(marker));
        if (!error) {
            struct open_args mark={.path=scratch,.flags=O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW,.mode=0644};
            error=open(p,&mark,&result);
            if(!error){struct close_args cl={.fd=result};error=sys_close(p,&cl,&result);}
            else if(error==EEXIST && reused){error=0;}
        }
    }
    {
        extern volatile uint32_t native_data_persist_state;
        unsigned mg_clean = 0;
        (void)PE_parse_boot_argn("elden-mg-clean", &mg_clean, sizeof(mg_clean));
        if (native_data_persist_state != 2u || mg_clean == 1u) {
            static const char mg_cache[] =
                "/private/var/containers/Shared/SystemGroup/systemgroup.com.apple.mobilegestaltcache/Library/Caches/com.apple.MobileGestalt.plist";
            int mg_unlink_err = copyout(mg_cache, scratch, sizeof(mg_cache));
            if (!mg_unlink_err) {
                struct unlink_args ul = {.path = scratch};
                mg_unlink_err = unlink(p, &ul, &result);
            }
            printf("ELDEN_BOOT mobilegestalt cache cleanup unlink=%d (%s)\n",
                mg_unlink_err,
                mg_unlink_err == 0 ? "removed" : (mg_unlink_err == ENOENT ? "absent" : "err"));
        } else {
            printf("ELDEN_BOOT mobilegestalt cache cleanup skipped=1 (persistent)\n");
        }
    }
    static const char tz_dir[] = "/private/var/db/timezone";
    static const char tz_zi_link[] = "/private/var/db/timezone/zoneinfo";
    static const char tz_zi_target[] = "/usr/share/zoneinfo.default";
    static const char tz_def_hk[] = "/usr/share/zoneinfo.default/Asia/Hong_Kong";
    static const char tz_link[] = "/private/var/db/timezone/localtime";
    static const char tz_target[] = "/var/db/timezone/zoneinfo/Asia/Hong_Kong";
    int tz_err = copyout(tz_dir, scratch, sizeof(tz_dir));
    int tz_zi_err = 0;
    int tz_def_ok = 0;
    if (!tz_err) {
        struct mkdir_args tz_md = {.path = scratch, .mode = 0755};
        tz_err = mkdir(p, &tz_md, &result);
        if (tz_err == EEXIST) tz_err = 0;
    }
    if (!tz_err) {
        int def_e = copyout(tz_def_hk, scratch, sizeof(tz_def_hk));
        if (!def_e) {
            struct open_args def_op = {.path = scratch, .flags = O_RDONLY, .mode = 0};
            def_e = open(p, &def_op, &result);
            if (!def_e) {
                tz_def_ok = 1;
                struct close_args cl = {.fd = result};
                (void)sys_close(p, &cl, &result);
            }
        }
        tz_zi_err = copyout(tz_zi_link, scratch, sizeof(tz_zi_link));
        if (!tz_zi_err) {
            tz_zi_err = copyout(tz_zi_target, scratch + 0x100, sizeof(tz_zi_target));
            if (!tz_zi_err) {
                struct symlink_args zi_sl = {.path = scratch + 0x100, .link = scratch};
                tz_zi_err = symlink(p, &zi_sl, &result);
                if (tz_zi_err == EEXIST) tz_zi_err = 0;
            }
        }
    }
    if (!tz_err) {
        tz_err = copyout(tz_link, scratch, sizeof(tz_link));
        if (!tz_err) {
            struct unlink_args tz_ul = {.path = scratch};
            int ul_e = unlink(p, &tz_ul, &result);
            if (ul_e && ul_e != ENOENT) tz_err = ul_e;
        }
    }
    if (!tz_err) {
        tz_err = copyout(tz_target, scratch + 0x100, sizeof(tz_target));
        if (!tz_err) {
            struct symlink_args tz_sl = {.path = scratch + 0x100, .link = scratch};
            tz_err = symlink(p, &tz_sl, &result);
        }
    }
    printf("ELDEN_BOOT timezone=Asia/Hong_Kong ok=%d err=%d zi_err=%d def_ok=%d\n",
        (tz_err == 0 && tz_zi_err == 0) ? 1 : 0, tz_err, tz_zi_err, tz_def_ok);
    elden_poster_snap_clean_w28k(p, scratch);
    elden_ls_reseed_v1(p, scratch);
    /* Wave 29u: Zero MDM Managed Preferences; one-time clean (marker=w29v) of stale
     * MDM + user keyboard/InputModePreferences/Accessibility plists. Pure scalar, 0 FP/SIMD. */
    {
        static const char *const kCleanPaths[] = {
            "/private/var/Managed Preferences/mobile/com.apple.keyboard.preferences.plist",
            "/private/var/Managed Preferences/mobile/com.apple.Preferences.plist",
            "/private/var/Managed Preferences/mobile/com.apple.TextInput.preferences.plist",
            "/private/var/Managed Preferences/mobile/.GlobalPreferences.plist",
            "/private/var/mobile/Library/Preferences/com.apple.keyboard.preferences.plist",
            "/private/var/mobile/Library/Preferences/com.apple.Preferences.plist",
            "/private/var/mobile/Library/Preferences/com.apple.TextInput.preferences.plist",
            "/private/var/mobile/Library/Preferences/com.apple.UIKit.plist",
            "/private/var/mobile/Library/Preferences/com.apple.InputModePreferences.plist",
            "/private/var/mobile/Library/Preferences/com.apple.Accessibility.plist",
        };
        static const char kbd_marker[] = "/private/var/mobile/Library/Caches/.elden_kbd_prefs_clean_w29v";
        int kbd_clean = 0, unlinked = 0;
        int32_t kres = 0;
        int marker_exists = 0;
        if (copyout(kbd_marker, scratch, sizeof(kbd_marker)) == 0) {
            struct open_args chk = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
            if (open(p, &chk, &kres) == 0) {
                marker_exists = 1;
                struct close_args kc = {.fd = kres};
                (void)sys_close(p, &kc, &kres);
            }
        }
        if (!marker_exists) {
            kbd_clean = 1;
            for (unsigned ci = 0; ci < sizeof(kCleanPaths) / sizeof(kCleanPaths[0]); ++ci) {
                const char *cp = kCleanPaths[ci];
                size_t clen = 0;
                while (cp[clen]) ++clen;
                if (copyout(cp, scratch, clen + 1) == 0) {
                    struct unlink_args ul = {.path = scratch};
                    if (unlink(p, &ul, &kres) == 0) ++unlinked;
                }
            }
            if (copyout(kbd_marker, scratch, sizeof(kbd_marker)) == 0) {
                struct open_args km = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_NOFOLLOW, .mode = 0644};
                int32_t mfd = -1;
                if (open(p, &km, &mfd) == 0) {
                    struct fsync_args ms = {.fd = mfd};
                    (void)fsync(p, &ms, &kres);
                    struct close_args mc = {.fd = mfd};
                    (void)sys_close(p, &mc, &kres);
                }
            }
        }
        printf("ELDEN_KBD_PREFS clean=%d marker=w29v unlinked=%d\n", kbd_clean, unlinked);
    }

    /* Wave 29x8: One-time cleanup of stale Bluetooth-OFF prefs saved during Wave 29z hands-on test */
    {
        static const char bt_marker[] = "/private/var/mobile/Library/Caches/.elden_bt_on_reset_w29x8";
        static const char *const bt_plists[] = {
            "/private/var/preferences/SystemConfiguration/com.apple.radios.plist",
            "/private/var/mobile/Library/Preferences/com.apple.BTServer.plist",
            "/private/var/root/Library/Preferences/com.apple.BTServer.plist",
            "/private/var/mobile/Library/Preferences/com.apple.MobileBluetooth.debug.plist",
            "/private/var/mobile/Library/Preferences/com.apple.MobileBluetooth.devices.plist",
            "/private/var/mobile/Library/Preferences/com.apple.MobileBluetooth.ledevices.plist",
            "/private/var/Library/Preferences/com.apple.bluetooth.plist",
            "/private/var/root/Library/Preferences/com.apple.bluetooth.plist",
            "/private/var/mobile/Library/Preferences/com.apple.Bluetooth.plist",
            "/private/var/Library/Database/com.apple.bluetooth-restoration-v1.plist",
        };
        int bt_clean = 0;
        int bt_ul = 0;
        if (copyout(bt_marker, scratch, sizeof(bt_marker)) == 0) {
            struct open_args om = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
            int32_t mfd = -1;
            if (open(p, &om, &mfd) == 0) {
                struct close_args cm = {.fd = mfd};
                int32_t cr = 0;
                (void)sys_close(p, &cm, &cr);
            } else {
                bt_clean = 1;
                for (unsigned bi = 0; bi < 10u; bi++) {
                    size_t blen = strlen(bt_plists[bi]) + 1;
                    if (copyout(bt_plists[bi], scratch, blen) == 0) {
                        struct unlink_args ua = {.path = scratch};
                        int32_t ur = 0;
                        if (unlink(p, &ua, &ur) == 0) bt_ul++;
                    }
                }
                if (copyout(bt_marker, scratch, sizeof(bt_marker)) == 0) {
                    struct open_args oc = {.path = scratch, .flags = O_CREAT | O_WRONLY | O_TRUNC | O_NOFOLLOW, .mode = 0644};
                    int32_t cfd = -1;
                    if (open(p, &oc, &cfd) == 0) {
                        struct close_args cc = {.fd = cfd};
                        int32_t cr = 0;
                        (void)sys_close(p, &cc, &cr);
                    }
                }
            }
        }
        printf("ELDEN_BT_PREFS_RESET clean=%d marker=w29x7 unlinked=%d\n", bt_clean, bt_ul);
    }
    /* Wave 42: Clean SpringBoard prefs only on ephemeral RAM Data or once via marker on persistent LUN0 Data */
    {
        extern volatile uint32_t native_data_persist_state;
        static const char sb_plist[] = "/private/var/mobile/Library/Preferences/com.apple.springboard.plist";
        static const char rot_dir[] = "/private/var/mobile/Library/Caches";
        static const char rot_marker[] = "/private/var/mobile/Library/Caches/.elden_rot_prefs_reset_w42";
        int rot_clean = 0;
        int sb_ul = 0;
        uint32_t pstate = native_data_persist_state;
        if (pstate != 2u) {
            rot_clean = 1;
        } else if (copyout(rot_marker, scratch, sizeof(rot_marker)) == 0) {
            struct open_args chk = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
            int32_t mfd = -1, cr = 0;
            if (open(p, &chk, &mfd) == 0) {
                struct close_args mc = {.fd = mfd};
                (void)sys_close(p, &mc, &cr);
            } else {
                rot_clean = 1;
            }
        }
        if (rot_clean) {
            if (copyout(sb_plist, scratch, sizeof(sb_plist)) == 0) {
                struct unlink_args ua = {.path = scratch};
                int32_t ur = 0;
                if (unlink(p, &ua, &ur) == 0) sb_ul = 1;
            }
            if (pstate == 2u) {
                int32_t cr = 0;
                if (copyout(rot_dir, scratch, sizeof(rot_dir)) == 0) {
                    struct mkdir_args md = {.path = scratch, .mode = 0755};
                    (void)mkdir(p, &md, &cr);
                }
                if (copyout(rot_marker, scratch, sizeof(rot_marker)) == 0) {
                    struct open_args mk = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_NOFOLLOW, .mode = 0644};
                    int32_t mfd = -1;
                    if (open(p, &mk, &mfd) == 0) {
                        struct fsync_args sy = {.fd = mfd};
                        (void)fsync(p, &sy, &cr);
                        struct close_args mc = {.fd = mfd};
                        (void)sys_close(p, &mc, &cr);
                    }
                }
            }
        }
        __atomic_store_n(&elden_w42_rot_unlinked, sb_ul, __ATOMIC_RELAXED);
        printf("ELDEN_ROT_PREFS_RESET persist=%u clean=%d marker=w42 sb_unlinked=%d\n",
            (unsigned)pstate, rot_clean, sb_ul);
    }
    /* Wave 29x30 (graduated default-off 2026-12-20): Gate com.apple.locationd.Motion
     * Debug/Persist logging behind elden-motion-debug=1 to avoid constant os_log disk spam. */
    {
        static const char *const mdirs[] = {
            "/private/var/preferences",
            "/private/var/preferences/Logging",
            "/private/var/preferences/Logging/Subsystems",
        };
        static const char mpath[] = "/private/var/preferences/Logging/Subsystems/com.apple.locationd.Motion.plist";
        static const char mbody[] =
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<plist version=\"1.0\"><dict><key>DEFAULT-OPTIONS</key><dict><key>Level</key><dict>"
            "<key>Enable</key><string>Debug</string><key>Persist</key><string>Debug</string></dict></dict></dict></plist>\n";
        unsigned motion_dbg = 0;
        (void)PE_parse_boot_argn("elden-motion-debug", &motion_dbg, sizeof(motion_dbg));
        if (motion_dbg == 1u) {
            int merr = 0;
            for (unsigned mi = 0; mi < 3u && !merr; ++mi) {
                int32_t mr = 0;
                merr = copyout(mdirs[mi], scratch, strlen(mdirs[mi]) + 1);
                if (!merr) {
                    struct mkdir_args md = {.path = scratch, .mode = 0755};
                    merr = mkdir(p, &md, &mr);
                    if (merr == EEXIST) merr = 0;
                }
            }
            if (!merr) merr = copyout(mpath, scratch, sizeof(mpath));
            if (!merr) {
                int32_t mfd = -1, mcr = 0;
                struct open_args mop = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, .mode = 0644};
                merr = open(p, &mop, &mfd);
                if (!merr) {
                    merr = copyout(mbody, scratch + 0x200, sizeof(mbody) - 1);
                    if (!merr) {
                        user_ssize_t mw = 0;
                        struct write_args mwr = {.fd = mfd, .cbuf = scratch + 0x200, .nbyte = sizeof(mbody) - 1};
                        merr = write(p, &mwr, &mw);
                    }
                    struct close_args mcl = {.fd = mfd};
                    (void)sys_close(p, &mcl, &mcr);
                }
            }
            printf("ELDEN_MOTION_LOG_PLIST enabled=1 err=%d\n", merr);
        } else {
            int uerr = copyout(mpath, scratch, sizeof(mpath));
            if (!uerr) {
                struct unlink_args mul = {.path = scratch};
                int32_t mur = 0;
                uerr = unlink(p, &mul, &mur);
                if (uerr == ENOENT) uerr = 0;
            }
            printf("ELDEN_MOTION_LOG_PLIST enabled=0 cleanup_err=%d\n", uerr);
        }
    }
    /* Wave 37s1: BootUUID check & cleanup of stale /private/var/db/timed/com.apple.timed.plist */
    {
        extern char bootsessionuuid_string[];
        static const char timed_dir[] = "/private/var/db/timed";
        static const char timed_plist[] = "/private/var/db/timed/com.apple.timed.plist";
        static const char timed_marker[] = "/private/var/db/timed/.elden_timed_bootuuid";
        size_t uuid_len = strlen(bootsessionuuid_string);
        int keep_timed = 0;
        char last_uuid[64];
        size_t last_len = 0;
        if (uuid_len > 0 && uuid_len < sizeof(last_uuid) &&
            copyout(timed_marker, scratch, sizeof(timed_marker)) == 0) {
            int32_t tfd = -1, tcr = 0;
            struct open_args top = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
            if (open(p, &top, &tfd) == 0) {
                user_ssize_t trd = 0;
                struct read_args tr = {.fd = tfd, .cbuf = scratch + 0x200, .nbyte = sizeof(last_uuid) - 1};
                if (read(p, &tr, &trd) == 0 && trd == (user_ssize_t)uuid_len) {
                    if (copyin(scratch + 0x200, last_uuid, (size_t)trd) == 0) {
                        last_uuid[trd] = '\0';
                        last_len = (size_t)trd;
                    }
                }
                struct close_args tcl = {.fd = tfd};
                (void)sys_close(p, &tcl, &tcr);
            }
        }
        if (last_len == uuid_len && copyout(timed_plist, scratch, sizeof(timed_plist)) == 0) {
            int32_t pfd = -1, pcr = 0;
            struct open_args pop = {.path = scratch, .flags = O_RDONLY | O_NOFOLLOW, .mode = 0};
            if (open(p, &pop, &pfd) == 0) {
                user_ssize_t prd = 0;
                struct read_args pr = {.fd = pfd, .cbuf = scratch + 0x400, .nbyte = 3072};
                if (read(p, &pr, &prd) == 0 && prd > (user_ssize_t)last_len) {
                    char *pbuf = (char *)kalloc_data((vm_size_t)prd, Z_WAITOK);
                    if (pbuf) {
                        if (copyin(scratch + 0x400, pbuf, (size_t)prd) == 0) {
                            keep_timed = w29x30_has_sub(pbuf, (unsigned)prd, last_uuid);
                        }
                        kfree_data(pbuf, (vm_size_t)prd);
                    }
                }
                struct close_args pcl = {.fd = pfd};
                (void)sys_close(p, &pcl, &pcr);
            }
        }
        int timed_ul_err = 0;
        if (!keep_timed && copyout(timed_plist, scratch, sizeof(timed_plist)) == 0) {
            struct unlink_args tul = {.path = scratch};
            int32_t tur = 0;
            timed_ul_err = unlink(p, &tul, &tur);
            if (timed_ul_err == ENOENT) timed_ul_err = 0;
        }
        if (copyout(timed_dir, scratch, sizeof(timed_dir)) == 0) {
            struct mkdir_args tmd = {.path = scratch, .mode = 0755};
            int32_t tmr = 0;
            (void)mkdir(p, &tmd, &tmr);
        }
        if (uuid_len > 0 && uuid_len < 64 && copyout(timed_marker, scratch, sizeof(timed_marker)) == 0) {
            int32_t mfd = -1, mcr = 0;
            struct open_args mop = {.path = scratch, .flags = O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, .mode = 0644};
            if (open(p, &mop, &mfd) == 0 && copyout(bootsessionuuid_string, scratch + 0x200, uuid_len) == 0) {
                user_ssize_t mw = 0;
                struct write_args mwr = {.fd = mfd, .cbuf = scratch + 0x200, .nbyte = uuid_len};
                (void)write(p, &mwr, &mw);
            }
            if (mfd >= 0) {
                struct close_args mcl = {.fd = mfd};
                (void)sys_close(p, &mcl, &mcr);
            }
        }
        printf("ELDEN_TIMED_CACHE keep=%d unlink_err=%d\n", keep_timed, timed_ul_err);
    }
    elden_w52_reclaim_disk1s1(p, scratch);
    elden_w42_05_appleid_dir_perms(p, scratch);
    elden_w52_s18_stage_install_policy_dylib(p, scratch);
    w29x32_register_monotonic_clock();
    elden_watchdog_policy_status=error;
    __atomic_store_n(&elden_w42_policy_status_cache, error, __ATOMIC_RELAXED);
    printf("ELDEN_BOOT watchdog launch policy status=%d reused=%d unported-services=%d audiomxd=%s (w52s18-lean11)\n",error,reused,unported,(unported && !audiomxd_en)?"disabled":"enabled");
    return error;
}

/* Wave 28t + Wave 47 A9: Board-static kernel-only boot-args + dev-kernel perf disables
 * (frees 270 B external boot-args: 597 -> 327/1023 B; DarwinBoot cmdline still overrides all keys). */
char PE_builtin_boot_args[] = "offline-mobile-graphics-load offline-legacy-register offline-legacy-phase=4 offline-legacy-gop offline-legacy-pm offline-legacy-validate offline-legacy-transfer offline-legacy-cpu-present elden-adsp=2 elden-pmic elden-ucsi-init=2 elden-usb-icl=2 elden-charge-control elden-battery elden-key-events elden-key-state=2 elden-hid elden-touch=7 elden-touch-hid elden-touch-helper elden-touch-id-base elden-disable-watchdogd elden-thermal=3 elden-pcie-root elden-wlan-power elden-pcie-full-on elden-wcn-power=4 owner-staged-apps=1 sched_preemption_disable_debug_mode=0 interrupt-masked-debug-mode=0 validation_disables=0x11040 native-ufs-root sheng-vsync=120 sheng-vsync-fixed edus sheng-smp armcpu-self-ipi fbwc epe esm ewt sdp=2 edw ert epn emo=2 etw elden-gpu elden-gpu-hz=1050000000 sheng-gpu-addon ecp=4 elden-buttons=1 elden-dt2w=1 elden-touch-fast=1";
