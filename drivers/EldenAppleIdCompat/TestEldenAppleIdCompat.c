/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host ASan/UBSan unit test suite for Track AG-5:
 *   - EldenCompatInject (7-daemon whitelist, AppStore container UUID, 3rd-party exclusion,
 *     boot-arg kill-switches, 21H461 AMFI syscall 90 flags 0x43, VFS FENCRYPTED strip).
 *   - EldenAksCompat (21H461 selector return codes, DMCA GID < 2000 refusal,
 *     SM8750 deterministic SHA-256 device key derivation & all-zero serial guard).
 */
#include "EldenCompatInject.h"
#include "EldenAksCompat.h"
#include "EldenInstallPolicyCore.h"
#include "EldenAppCodeEntitlements21H461.h"
#include "../EldenDataCapacity/EldenEphemeralTmpPolicy.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static unsigned g_checks = 0U;
#define CHECK(expr) do { ++g_checks; if (!(expr)) { \
    fprintf(stderr, "FAIL at %s:%d: %s\n", __FILE__, __LINE__, #expr); \
    assert(expr); \
} } while (0)

static void test_compat_inject_whitelist_and_killswitches(void) {
    /* locationd -> libEldenLocation.dylib */
    CHECK(strcmp(elden_compat_library_for_path("/usr/libexec/locationd", false, false, false),
                 ELDEN_COMPAT_LOCATION_LIBRARY) == 0);
    /* Pretranslated prefix stripping */
    CHECK(strcmp(elden_compat_library_for_path(
                     "/private/var/Elden/pretranslated/usr/libexec/locationd", false, false, false),
                 ELDEN_COMPAT_LOCATION_LIBRARY) == 0);
    /* location kill-switch */
    CHECK(elden_compat_library_for_path("/usr/libexec/locationd", false, true, false) == NULL);

    /* mobileactivationd -> libEldenActivation.dylib */
    CHECK(strcmp(elden_compat_library_for_path("/usr/libexec/mobileactivationd", false, false, false),
                 ELDEN_COMPAT_ACTIVATION_LIBRARY) == 0);

    /* All 6 AppleID / AMS paths + AppStore container UUID */
    static const char *const kAppleIdTargets[] = {
        "/System/Library/PrivateFrameworks/AuthKit.framework/akd",
        "/System/Library/Frameworks/Accounts.framework/accountsd",
        "/System/Library/PrivateFrameworks/AppStoreDaemon.framework/Support/appstored",
        "/System/Library/PrivateFrameworks/iTunesStore.framework/Support/itunesstored",
        "/System/Library/PrivateFrameworks/AppleMediaServices.framework/amsaccountsd",
        "/Applications/AppStore.app/AppStore",
        "/private/var/containers/Bundle/Application/12345678-ABCD-1234-ABCD-1234567890AB/AppStore.app/AppStore",
        "/var/containers/Bundle/Application/ABCDEF01-2345-6789-ABCD-EF0123456789/AppStore.app/AppStore",
    };
    for (size_t i = 0U; i < sizeof(kAppleIdTargets) / sizeof(kAppleIdTargets[0]); ++i) {
        CHECK(strcmp(elden_compat_library_for_path(kAppleIdTargets[i], false, false, false),
                     ELDEN_COMPAT_APPLEID_LIBRARY) == 0);
        /* appleid kill-switch disables all of them */
        CHECK(elden_compat_library_for_path(kAppleIdTargets[i], false, false, true) == NULL);
        /* 3rd-party app code image ALWAYS skipped */
        CHECK(elden_compat_library_for_path(kAppleIdTargets[i], true, false, false) == NULL);
    }

    /* Path traversal & non-whitelisted paths MUST return NULL */
    CHECK(elden_compat_library_for_path("/private/var/containers/Bundle/Application/./AppStore.app/AppStore", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path("/private/var/containers/Bundle/Application/../AppStore.app/AppStore", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path("/private/var/containers/Bundle/Application//AppStore.app/AppStore", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path("/usr/libexec/SpringBoard", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path("/usr/sbin/fairplayd.H2", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path("relative/path", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path(NULL, false, false, false) == NULL);
}

static void test_amfi_syscall90_and_fencrypted_strip(void) {
    uint64_t flags = 0x100ULL;
    /* Only ELDEN_P_LCOMPAT + "AMFI" + call 90 + result 0 gets 0x43 ORed */
    CHECK(elden_compat_apply_amfi_dyld_flags(ELDEN_P_LCOMPAT, "AMFI", 90, 0, &flags));
    CHECK(flags == (0x100ULL | 0x43ULL));

    /* Without ELDEN_P_LCOMPAT -> untouched */
    flags = 0x100ULL;
    CHECK(!elden_compat_apply_amfi_dyld_flags(0U, "AMFI", 90, 0, &flags));
    CHECK(flags == 0x100ULL);

    /* Wrong policy / wrong call / non-zero result -> untouched */
    CHECK(!elden_compat_apply_amfi_dyld_flags(ELDEN_P_LCOMPAT, "Sandbox", 90, 0, &flags));
    CHECK(!elden_compat_apply_amfi_dyld_flags(ELDEN_P_LCOMPAT, "AMFI", 91, 0, &flags));
    CHECK(!elden_compat_apply_amfi_dyld_flags(ELDEN_P_LCOMPAT, "AMFI", 90, -1, &flags));
    CHECK(flags == 0x100ULL);

    /* VFS FENCRYPTED strip ONLY on Data mount */
    uint32_t mode = ELDEN_VFS_FENCRYPTED_MASK | 0x3U;
    CHECK(elden_vfs_strip_fencrypted_open_mode(true, mode) == 0x3U);
    CHECK(elden_vfs_strip_fencrypted_open_mode(false, mode) == mode);
}

static void test_aks_21h461_selectors_and_dmca_device_key(void) {
    uint32_t out_cnt = 1U;
    uint64_t out_val = 99ULL;
    uint32_t notify = 0U;

    /* Simple success selectors */
    EldenAksDispatchResult r = elden_aks_dispatch_selector(ELDEN_AKS_SEL_OPEN, 0U, &out_cnt, &out_val, &notify);
    CHECK(r.handled && r.result == ELDEN_AKS_RET_SUCCESS && out_cnt == 0U);

    /* sel 2 / 43 -> kAksNotReady (0xe00002d8) */
    r = elden_aks_dispatch_selector(2U, 0U, &out_cnt, &out_val, &notify);
    CHECK(r.handled && r.result == ELDEN_AKS_RET_NOT_READY);
    r = elden_aks_dispatch_selector(43U, 0U, &out_cnt, &out_val, &notify);
    CHECK(r.handled && r.result == ELDEN_AKS_RET_NOT_READY);

    /* sel 31 / 57 / 135 / 139 -> kAksNotFound (0xe00002f0) */
    const uint32_t not_found_sels[4] = { 31U, 57U, 135U, 139U };
    for (size_t i = 0U; i < 4U; ++i) {
        r = elden_aks_dispatch_selector(not_found_sels[i], 0U, &out_cnt, &out_val, &notify);
        CHECK(r.handled && r.result == ELDEN_AKS_RET_NOT_FOUND);
    }

    /* sel 102 / 103 NotifyStateSet & NotifyStateIsSet */
    r = elden_aks_dispatch_selector(ELDEN_AKS_SEL_NOTIFY_STATE_SET, 0U, &out_cnt, &out_val, &notify);
    CHECK(r.handled && r.result == ELDEN_AKS_RET_SUCCESS && notify == 1U);
    out_cnt = 1U;
    r = elden_aks_dispatch_selector(ELDEN_AKS_SEL_NOTIFY_STATE_IS_SET, 0U, &out_cnt, &out_val, &notify);
    CHECK(r.handled && r.result == ELDEN_AKS_RET_SUCCESS && out_cnt == 1U && out_val == 1ULL);

    /* sel 107 SeSupportInRecovery -> 0 */
    out_cnt = 1U; out_val = 77ULL;
    r = elden_aks_dispatch_selector(ELDEN_AKS_SEL_SE_SUPPORT_RECOVERY, 0U, &out_cnt, &out_val, &notify);
    CHECK(r.handled && r.result == ELDEN_AKS_RET_SUCCESS && out_val == 0ULL);

    /* DMCA GID-class (< 2000) hard refusal */
    CHECK(!elden_aes_selector_is_uid_allowed(0U));
    CHECK(!elden_aes_selector_is_uid_allowed(1U));
    CHECK(!elden_aes_selector_is_uid_allowed(1999U));
    CHECK(elden_aes_selector_is_uid_allowed(2000U));
    CHECK(elden_aes_selector_is_uid_allowed(2048U));

    /* SM8750 deterministic SHA-256 device key derivation */
    const uint8_t serial_a[8] = { 0x48, 0x41, 0x32, 0x41, 0x31, 0x50, 0x54, 0x32 }; /* HA2A1PT2 */
    const uint8_t serial_b[8] = { 0x48, 0x41, 0x32, 0x41, 0x31, 0x50, 0x54, 0x33 };
    const uint8_t zeros[8]    = { 0, 0, 0, 0, 0, 0, 0, 0 };
    uint8_t key1[32], key2[32], key3[32];

    CHECK(elden_aks_derive_sm8750_device_key(serial_a, sizeof(serial_a), key1) == 0);
    CHECK(elden_aks_derive_sm8750_device_key(serial_a, sizeof(serial_a), key2) == 0);
    CHECK(memcmp(key1, key2, 32U) == 0); /* Deterministic across reboots */

    CHECK(elden_aks_derive_sm8750_device_key(serial_b, sizeof(serial_b), key3) == 0);
    CHECK(memcmp(key1, key3, 32U) != 0); /* Unique per device */

    /* All-zero or short serial MUST fail (never wipe Keychain with zero key!) */
    CHECK(elden_aks_derive_sm8750_device_key(zeros, sizeof(zeros), key1) != 0);
    CHECK(elden_aks_derive_sm8750_device_key(serial_a, 4U, key1) != 0);
    CHECK(elden_aks_derive_sm8750_device_key(NULL, 8U, key1) != 0);
}

static void test_switch_install_policy_and_tmpfs_harvest(void) {
    /* /usr/libexec/installd is OFF by default (+0 B boot-args), ON only with elden-install-policy=1 */
    CHECK(elden_compat_library_for_path("/usr/libexec/installd", false, false, false) == NULL);
    CHECK(elden_compat_library_for_path_v2("/usr/libexec/installd", false, false, false, false) == NULL);
    CHECK(elden_compat_library_for_path_v2("/usr/libexec/installd", true, false, false, true) == NULL);
    const char *inst_lib = elden_compat_library_for_path_v2("/usr/libexec/installd", false, false, false, true);
    CHECK(inst_lib != NULL && strcmp(inst_lib, ELDEN_COMPAT_INSTALL_POLICY_LIB) == 0);

    /* CS_CodeDirectory v0x20400 4K ad-hoc layout math */
    EldenAdHocCdLayout lay = elden_adhoc_cd_compute_layout(8192ULL, 16U, 5U);
    CHECK(lay.valid == 1U && lay.code_slots == 2U && lay.special_slots == 5U);
    CHECK(lay.superblob_length == 20U + lay.cd_length);
    CHECK(elden_adhoc_macho_needs_4k_resign(true, 12U, 2U) == false);
    CHECK(elden_adhoc_macho_needs_4k_resign(true, 14U, 2U) == true);
    CHECK(elden_adhoc_macho_needs_4k_resign(false, 12U, 2U) == true);

    /* 21H461 IPA admission gate */
    CHECK(elden_install_ipa_admit_21h461(15U, 0U, 0U, true, true, false, false) == true);
    CHECK(elden_install_ipa_admit_21h461(15U, 0U, 1U, true, true, false, true) == false);
    CHECK(elden_install_ipa_admit_21h461(18U, 0U, 0U, true, true, false, true) == false);
    CHECK(elden_install_ipa_admit_21h461(15U, 0U, 0U, true, false, true, false) == false);
    CHECK(elden_install_ipa_admit_21h461(15U, 0U, 0U, true, false, true, true) == true);

    /* 55a892aac3: /private/var/tmp stays on APFS Data by default + f_uuid v4 formatting */
    CHECK(elden_ephemeral_tmp_should_mount(0U, 0U) == false);
    CHECK(elden_ephemeral_tmp_should_mount(1U, 1U) == false);
    CHECK(elden_ephemeral_tmp_should_mount(1U, 0U) == true);
    CHECK(elden_ephemeral_tmp_clamp_bytes(0U, false) == (32ULL << 20));
    CHECK(elden_ephemeral_tmp_clamp_bytes(1U, true) == (4ULL << 20));
    CHECK(elden_ephemeral_tmp_clamp_bytes(512U, true) == (64ULL << 20));
    const uint8_t seed[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
    const uint8_t zeros[16] = {0};
    uint8_t out_uuid[16] = {0};
    CHECK(elden_ephemeral_tmp_fill_vol_uuid(zeros, out_uuid) == false);
    CHECK(elden_ephemeral_tmp_fill_vol_uuid(seed, out_uuid) == true);
    CHECK((out_uuid[6] & 0xF0U) == 0x40U && (out_uuid[8] & 0xC0U) == 0x80U);
}

static void test_app_code_entitlements_allowlist_and_macho(void) {
    /* Disjoint p_lflag bit & opt-in boot-arg contract */
    CHECK((ELDEN_P_LAPP_CODE & ELDEN_P_LCOMPAT) == 0U);
    CHECK(strcmp(ELDEN_APP_ENTITLEMENTS_BOOT_ARG, "elden-app-entitlements") == 0);
    CHECK(elden_app_code_amfi_policy("AMFI") == true);
    CHECK(elden_app_code_amfi_policy("Sandbox") == false);

    /* Bundle container path scoping */
    const char *hok = "/private/var/containers/Bundle/Application/11111111-2222-3333-4444-555555555555/HonorOfKings.app/HonorOfKings";
    CHECK(elden_app_code_bundle_end(hok) == 96U);
    CHECK(elden_app_code_bundle_end("/System/Library/CoreServices/SpringBoard.app/SpringBoard") == 0U);
    CHECK(elden_app_code_bundle_end("/private/var/containers/Bundle/Application/../evil.app/bin") == 0U);
    CHECK(elden_app_code_bundle_end("/private/var/containers/Bundle/Application/uuid/App.app/") == 0U);

    /* Marker & metadata vnode attribute checks */
    CHECK(elden_app_code_marker_valid(true, 0600U, 0ULL, 1ULL) == true);
    CHECK(elden_app_code_marker_valid(true, 0644U, 0ULL, 1ULL) == false);
    CHECK(elden_app_code_marker_valid(true, 0600U, 1ULL, 1ULL) == false);
    CHECK(elden_app_code_marker_valid(true, 0600U, 0ULL, 2ULL) == false);
    CHECK(elden_app_code_metadata_attr_valid(true, 0600U, 512ULL, 1ULL) == true);
    CHECK(elden_app_code_metadata_attr_valid(true, 0600U, 0ULL, 1ULL) == false);
    CHECK(elden_app_code_metadata_attr_valid(true, 0600U, 65537ULL, 1ULL) == false);

    /* Keychain -34018 allowlist PASS */
    CHECK(elden_app_code_capability_key_allowed("application-identifier") == 1);
    CHECK(elden_app_code_capability_key_allowed("keychain-access-groups") == 1);
    CHECK(elden_app_code_capability_key_allowed("com.apple.security.application-groups") == 1);
    CHECK(elden_app_code_capability_key_allowed("com.apple.developer.team-identifier") == 1);
    CHECK(elden_app_code_capability_key_allowed("aps-environment") == 1);
    CHECK(elden_app_code_capability_key_allowed("inter-app-audio") == 1);

    /* Security denylist BLOCK (platform-application / no-sandbox / allow-root / private / wildcards) */
    CHECK(elden_app_code_capability_key_allowed("platform-application") == 0);
    CHECK(elden_app_code_capability_key_allowed("no-sandbox") == 0);
    CHECK(elden_app_code_capability_key_allowed("no-container") == 0);
    CHECK(elden_app_code_capability_key_allowed("allow-root") == 0);
    CHECK(elden_app_code_capability_key_allowed("get-task-allow") == 0);
    CHECK(elden_app_code_capability_key_allowed("task_for_pid-allow") == 0);
    CHECK(elden_app_code_capability_key_allowed("run-unsigned-code") == 0);
    CHECK(elden_app_code_capability_key_allowed("dynamic-codesigning") == 0);
    CHECK(elden_app_code_capability_key_allowed("skip-library-validation") == 0);
    CHECK(elden_app_code_capability_key_allowed("allow-jit") == 0);
    CHECK(elden_app_code_capability_key_allowed("com.apple.private.security.no-container") == 0);
    CHECK(elden_app_code_capability_key_allowed("com.apple.developer.kernel.extended-virtual-addressing") == 0);
    CHECK(elden_app_code_capability_key_allowed("com.apple.developer.no-sandbox") == 0);
    CHECK(elden_app_code_capability_key_allowed("com.tencent.*") == 0);

    /* Group / identity namespace isolation */
    CHECK(elden_app_code_capability_group_allowed("TEAM123456.com.tencent.smoba") == 1);
    CHECK(elden_app_code_capability_group_allowed("group.com.tencent.smoba") == 1);
    CHECK(elden_app_code_capability_group_allowed("*") == 0);
    CHECK(elden_app_code_capability_group_allowed("com.apple.security") == 0);
    CHECK(elden_app_code_capability_group_allowed("group.com.apple.notes") == 0);
    CHECK(elden_app_code_capability_group_allowed("systemgroup.com.apple.mobilegestalt") == 0);
    CHECK(elden_app_code_capability_group_allowed("TEAM123456.com.apple.spoof") == 0);

    /* 21H461 AMFI anchor/factory instruction matcher */
    CHECK(elden_app_code_entry_match(elden_amfi_anchor_words_21h461, elden_amfi_anchor_words_21h461, 2U) == true);
    CHECK(elden_app_code_entry_match(elden_amfi_factory_words_21h461, elden_amfi_factory_words_21h461, 8U) == true);
    uint32_t bad_anchor[2] = {0xb4000140U, 0x00000000U};
    CHECK(elden_app_code_entry_match(bad_anchor, elden_amfi_anchor_words_21h461, 2U) == false);

    /* Minimal valid ARM64 Mach-O coverage (header 32 B + 1 LC_SEGMENT_64 72 B, executable) */
    uint8_t macho[104];
    memset(macho, 0, sizeof(macho));
    macho[0] = 0xcf; macho[1] = 0xfa; macho[2] = 0xed; macho[3] = 0xfe; /* MH_MAGIC_64 */
    macho[4] = 0x0c; macho[7] = 0x01;                                   /* CPU_TYPE_ARM64 */
    macho[16] = 1;                                                      /* ncmds = 1 */
    macho[20] = 72;                                                     /* sizeofcmds = 72 */
    macho[32] = 0x19;                                                   /* LC_SEGMENT_64 */
    macho[36] = 72;                                                     /* cmdsize = 72 */
    macho[32 + 40] = 0x00; macho[32 + 41] = 0x10;                       /* fileoff = 0x1000 */
    macho[32 + 48] = 0x00; macho[32 + 49] = 0x40;                       /* filesize = 0x4000 */
    macho[32 + 60] = 0x05;                                              /* initprot = R|X (bit 2 = X) */
    uint64_t cov = 0ULL;
    CHECK(elden_app_code_macho_coverage(macho, sizeof(macho), 0x8000ULL, &cov) == true);
    CHECK(cov == 0x5000ULL);
}

int main(void) {
    test_compat_inject_whitelist_and_killswitches();
    test_amfi_syscall90_and_fencrypted_strip();
    test_aks_21h461_selectors_and_dmca_device_key();
    test_switch_install_policy_and_tmpfs_harvest();
    test_app_code_entitlements_allowlist_and_macho();
    printf("AppleID/Activation/AKS/CompatInject/InstallPolicy host tests: %u checks passed (0 failures)\n", g_checks);
    return 0;
}
