// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) App Registration Daemon & CLI Tool.
// Ported from brunostjohn/ios-on-switch-lmao (drivers/SwitchAppRegistration/appregd.mm @ 1bf8a1a26).
//
// Decouples runtime app registration from LaunchServices full-database rebuilds:
//   1. Fast-paths steady-state boots (0 lsd IPC when OS build, .csstore anchors,
//      staged/overlay apps, and journal tokens are unchanged).
//   2. Applies /private/var/elden/app-registration.plist journal entries (Unregister
//      then Register) and records tokens only after lsd invokes operationWithUUIDWasSaved:.
//   3. Repairs any missing built-in app registrations for /private/var/staged_system_apps
//      (W52-S4 staged Notes/Freeform/Weather/Calendar/Reminders/Maps/Books unioned onto
//      /Applications/) and /private/var/elden/overlay/Applications.
//   4. Provides direct CLI modes (--repair-staged, --register-app, --register-package,
//      --unregister-id, --list) for sideloaded IPA icon recovery when lsd hits ETIMEDOUT.
#import <Foundation/Foundation.h>

#include <errno.h>
#include <fcntl.h>
#include <os/log.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sysexits.h>
#include <unistd.h>

#import "elden_app_registration.h"
#import "elden_installer_handler.h"
#import "elden_steady_state.h"

static NSString *const kJournalPath = @"/private/var/elden/app-registration.plist";
static NSString *const kAppliedPath =
    @"/private/var/mobile/Library/org.unixnu.elden.app-registration.applied.plist";
static NSString *const kStatePath =
    @"/private/var/mobile/Library/org.unixnu.elden.app-registration.state.plist";
static NSString *const kStagedApplications = @"/private/var/staged_system_apps";
static NSString *const kOverlayApplications = @"/private/var/elden/overlay/Applications";
static NSString *const kRegister = @"Register";
static NSString *const kUnregister = @"Unregister";
static NSString *const kIdentifier = @"BundleIdentifier";
static NSString *const kToken = @"Token";
static NSString *const kPath = @"Path";
static const int64_t kSaveTimeout = 180 * NSEC_PER_SEC;

static os_log_t logger;

@interface EldenSaveObserver : NSObject <LSOperationSaveObserver>
- (void)expect:(NSUUID *)uuid token:(NSString *)token;
- (void)cancel:(NSUUID *)uuid;
- (NSSet<NSString *> *)savedBy:(dispatch_time_t)deadline;
@end

@implementation EldenSaveObserver {
    NSMutableDictionary<NSUUID *, NSString *> *_pending;
    NSMutableSet<NSString *> *_saved;
    dispatch_group_t _group;
}

- (instancetype)init
{
    if ((self = [super init])) {
        _pending = [NSMutableDictionary new];
        _saved = [NSMutableSet new];
        _group = dispatch_group_create();
    }
    return self;
}

- (void)expect:(NSUUID *)uuid token:(NSString *)token
{
    @synchronized(self) {
        _pending[uuid] = token;
    }
    dispatch_group_enter(_group);
}

- (void)settle:(NSUUID *)uuid saved:(BOOL)saved
{
    NSString *token;
    @synchronized(self) {
        token = _pending[uuid];
        [_pending removeObjectForKey:uuid];
        if (token && saved)
            [_saved addObject:token];
    }
    if (token)
        dispatch_group_leave(_group);
}

- (void)cancel:(NSUUID *)uuid
{
    [self settle:uuid saved:NO];
}

- (void)operationWithUUIDWasSaved:(NSUUID *)uuid
{
    [self settle:uuid saved:YES];
}

- (void)operationWithUUID:(NSUUID *)uuid didFailToSaveWithError:(NSError *)error
{
    os_log_error(logger, "EldenAppRegistration: lsd did not save operation %{public}@: %{public}@", uuid, error);
    [self settle:uuid saved:NO];
}

- (NSSet<NSString *> *)savedBy:(dispatch_time_t)deadline
{
    dispatch_group_wait(_group, deadline);
    @synchronized(self) {
        for (NSUUID *uuid in _pending)
            os_log_error(logger, "EldenAppRegistration: lsd reported no save of operation %{public}@ in time", uuid);
        return [_saved copy];
    }
}

@end

static NSArray<NSDictionary *> *entries(NSDictionary *journal, NSString *stage)
{
    NSDictionary *byPath = journal[stage];
    if (![byPath isKindOfClass:NSDictionary.class])
        return @[];
    NSMutableArray *found = [NSMutableArray new];
    for (NSString *path in [byPath.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
        NSDictionary *entry = byPath[path];
        const BOOL app = path.pathComponents.count == 3 && [path hasPrefix:@"/Applications/"] &&
                         [path.pathExtension isEqualToString:@"app"];
        if (!app || ![entry isKindOfClass:NSDictionary.class] || ![entry[kToken] isKindOfClass:NSString.class] ||
            ![entry[kIdentifier] isKindOfClass:NSString.class]) {
            os_log_error(logger, "EldenAppRegistration: %{public}@ %{public}@: not an app entry", stage, path);
            continue;
        }
        [found addObject:@{kPath : path, kIdentifier : entry[kIdentifier], kToken : entry[kToken]}];
    }
    return found;
}

static BOOL apply(NSString *stage, NSDictionary *entry, NSUUID *uuid, EldenSaveObserver *observer, NSError **error)
{
    if ([stage isEqualToString:kRegister])
        return elden_register_builtin_app(entry[kPath], uuid, observer, error);
    return elden_unregister_builtin_app(entry[kPath], entry[kIdentifier], uuid, observer, error);
}

static BOOL elden_is_internal_non_launchable_app(NSString *name, NSDictionary *info)
{
    if ([info[@"LSBackgroundOnly"] boolValue] || [info[@"LSUIElement"] boolValue])
        return YES;
    id tags = info[@"SBAppTags"];
    if ([tags isKindOfClass:NSArray.class]) {
        for (id tag in (NSArray *)tags) {
            if ([tag isKindOfClass:NSString.class] && [(NSString *)tag isEqualToString:@"hidden"])
                return YES;
        }
    }
    static NSSet<NSString *> *kSkipNames;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        kSkipNames = [NSSet setWithArray:@[
            @"Setup.app", @"Diagnostics.app", @"WebSheet.app", @"FieldTest.app",
            @"Sidecar.app", @"PreBoard.app", @"CheckerBoard.app", @"SLGoogleAuth.app",
            @"SLYahooAuth.app", @"CTCarrierSpaceAuth.app", @"DataActivation.app",
            @"Magnifier.app", @"AdPlatformsDiagnostics.app", @"AccountAuthenticationDialog.app",
        ]];
    });
    return [kSkipNames containsObject:name];
}

static unsigned repairRegistrations(NSString *sourceApplications, NSString *applications)
{
    NSError *error = nil;
    NSArray<NSString *> *names = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:sourceApplications
                                                                                     error:&error];
    if (!names) {
        if ([error.domain isEqualToString:NSCocoaErrorDomain] && error.code == NSFileReadNoSuchFileError)
            return 0;
        os_log_error(logger, "EldenAppRegistration: cannot list %{public}@: %{public}@", sourceApplications, error);
        return 1;
    }
    const BOOL isDirectApplicationsScan = [sourceApplications isEqualToString:applications];
    EldenSaveObserver *observer = [EldenSaveObserver new];
    unsigned requested = 0;
    unsigned failed = 0;
    NSMutableDictionary<NSString *, NSString *> *requestedIdentifiers = [NSMutableDictionary new];
    for (NSString *name in [names sortedArrayUsingSelector:@selector(compare:)]) {
        if (![name.pathExtension isEqualToString:@"app"])
            continue;
        NSString *path = [applications stringByAppendingPathComponent:name];
        NSDictionary *info =
            [NSDictionary dictionaryWithContentsOfFile:[path stringByAppendingPathComponent:@"Info.plist"]];
        NSString *identifier = info[@"CFBundleIdentifier"];
        if (![identifier isKindOfClass:NSString.class] || !identifier.length) {
            if (isDirectApplicationsScan)
                continue;
            ++failed;
            os_log_error(logger, "EldenAppRegistration: cannot read bundle identifier at %{public}@", path);
            continue;
        }
        NSString *pkgType = info[@"CFBundlePackageType"];
        if (isDirectApplicationsScan &&
            [pkgType isKindOfClass:NSString.class] && pkgType.length &&
            ![pkgType isEqualToString:@"APPL"])
            continue;
        if (isDirectApplicationsScan && elden_is_internal_non_launchable_app(name, info))
            continue;
        // G10-05: Skip apps already registered in LaunchServices (at any valid path, e.g.
        // /Applications, /private/var/staged_system_apps, or /var/containers) so boot never
        // re-registers built-in apps one-by-one or triggers AMFI MACF storms starving SpringBoard/chronod!
        if (elden_app_installed(identifier) || elden_app_registered_at_path(path, identifier))
            continue;
        NSUUID *uuid = [NSUUID UUID];
        [observer expect:uuid token:path];
        ++requested;
        requestedIdentifiers[path] = identifier;
        error = nil;
        if (!elden_register_builtin_app(path, uuid, observer, &error)) {
            [observer cancel:uuid];
            os_log_error(logger, "EldenAppRegistration: repair %{public}@ failed: %{public}@", path, error);
        }
    }
    NSSet<NSString *> *saved = [observer savedBy:dispatch_time(DISPATCH_TIME_NOW, kSaveTimeout)];
    failed += requested - (unsigned)saved.count;
    os_log(logger, "EldenAppRegistration: repair %{public}@ requested=%u saved=%lu failed=%u",
           sourceApplications, requested, (unsigned long)saved.count, failed);
    for (NSString *path in saved) {
        if (!elden_app_registered_at_path(path, requestedIdentifiers[path])) {
            ++failed;
            os_log_error(logger, "EldenAppRegistration: saved repair still has no matching record at %{public}@",
                         path);
        }
    }
    return failed;
}

static EldenSteadyStatePaths defaultSteadyStatePaths(void)
{
    return {
        .journalPath = kJournalPath,
        .appliedPath = kAppliedPath,
        .statePath = kStatePath,
        .stagedApplications = kStagedApplications,
        .overlayApplications = kOverlayApplications,
        .applications = @"/Applications",
        .installerApp = @"/Applications/EldenInstaller.app",
        .internalDaemonRoot = @"/private/var/mobile/Containers/Data/InternalDaemon",
        .migrationSentinel = @"/private/var/datamigrator/migrate",
        .migrationMarker = @"/private/var/elden/system-app-migration",
        .migrationPrefs = @"/private/var/mobile/Library/Preferences/com.apple.migration.plist",
        .osBuild = nil,
    };
}

static BOOL writeAppliedTokens(NSArray<NSString *> *tokens, NSError **error)
{
    NSData *data = [NSPropertyListSerialization dataWithPropertyList:tokens
                                                              format:NSPropertyListXMLFormat_v1_0
                                                             options:0
                                                               error:error];
    return data && [data writeToFile:kAppliedPath
                             options:NSDataWritingAtomic | NSDataWritingFileProtectionNone
                               error:error];
}

static void elden_appregd_console_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void elden_appregd_console_log(const char *fmt, ...)
{
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n <= 0)
        return;
    size_t len = (size_t)n < sizeof(buf) ? (size_t)n : sizeof(buf) - 1;
    int fd = open("/dev/console", O_WRONLY | O_NOCTTY | O_NONBLOCK);
    if (fd >= 0) {
        (void)write(fd, buf, len);
        close(fd);
    }
}

static int applyJournalOnce(BOOL *canRetry)
{
    *canRetry = NO;
    const EldenSteadyStatePaths statePaths = defaultSteadyStatePaths();
    NSArray<NSString *> *prunedApplied = nil;
    if (elden_steady_state_matches(&statePaths, &prunedApplied)) {
        NSError *pruneError = nil;
        if (!prunedApplied || writeAppliedTokens(prunedApplied, &pruneError)) {
            elden_appregd_console_log("\nELDEN_APPREGD steady-state=1 pruned=%u status=0\n",
                                      prunedApplied ? 1u : 0u);
            return EXIT_SUCCESS;
        }
        os_log_error(logger, "EldenAppRegistration: %{public}@ not written: %{public}@", kAppliedPath, pruneError);
        elden_appregd_console_log("\nELDEN_APPREGD steady-state=1 pruned=err status=1\n");
        return EXIT_FAILURE;
    }
    NSDictionary *journal = [NSDictionary dictionaryWithContentsOfFile:kJournalPath] ?: @{};
    NSError *error = nil;
    if (!elden_app_registration_load(&error)) {
        os_log_error(logger, "EldenAppRegistration: %{public}@", error);
        return EXIT_FAILURE;
    }
    NSArray *listed = [NSArray arrayWithContentsOfFile:kAppliedPath];
    NSSet *applied = [NSSet setWithArray:listed ?: @[]];
    NSMutableSet<NSString *> *done = [NSMutableSet new];
    EldenSaveObserver *observer = [EldenSaveObserver new];
    unsigned failed = 0;
    unsigned requested = 0;
    for (NSString *stage in @[ kUnregister, kRegister ]) {
        for (NSDictionary *entry in entries(journal, stage)) {
            NSString *token = entry[kToken];
            if ([applied containsObject:token] || ([stage isEqualToString:kUnregister] &&
                                                   !elden_app_registered_at_path(entry[kPath], entry[kIdentifier]))) {
                [done addObject:token];
                continue;
            }
            NSUUID *uuid = [NSUUID UUID];
            [observer expect:uuid token:token];
            error = nil;
            if (apply(stage, entry, uuid, observer, &error)) {
                ++requested;
                os_log(logger, "EldenAppRegistration: %{public}@ %{public}@ (%{public}@)", stage, entry[kIdentifier],
                       entry[kPath]);
                continue;
            }
            [observer cancel:uuid];
            ++failed;
            os_log_error(logger, "EldenAppRegistration: %{public}@ %{public}@ (%{public}@) failed: %{public}@", stage,
                         entry[kIdentifier], entry[kPath], error);
        }
    }
    NSSet<NSString *> *saved = [observer savedBy:dispatch_time(DISPATCH_TIME_NOW, kSaveTimeout)];
    failed += requested - (unsigned)saved.count;
    [done unionSet:saved];
    if (![done isEqualToSet:applied]) {
        if (!writeAppliedTokens([done.allObjects sortedArrayUsingSelector:@selector(compare:)], &error)) {
            os_log_error(logger, "EldenAppRegistration: %{public}@ not written: %{public}@", kAppliedPath, error);
            return EXIT_FAILURE;
        }
    }
    failed += repairRegistrations(kStagedApplications, @"/Applications");
    failed += repairRegistrations(kOverlayApplications, @"/Applications");
    // G10-05: Only scan /Applications directly if kStagedApplications has no visible .app entries
    // (bindfs-hidden case), and treat any unregistrable system bundle in /Applications as non-fatal
    // so steady-state saves cleanly on first boot instead of triggering 3x retry storms every boot!
    NSArray<NSString *> *stagedList = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:kStagedApplications error:nil];
    BOOL hasStagedApps = NO;
    for (NSString *entryName in stagedList) {
        if ([entryName.pathExtension isEqualToString:@"app"]) {
            hasStagedApps = YES;
            break;
        }
    }
    if (!hasStagedApps) {
        const unsigned directFailed = repairRegistrations(@"/Applications", @"/Applications");
        if (directFailed) {
            os_log(logger, "EldenAppRegistration: /Applications best-effort scan skipped %u unregistrable bundles", directFailed);
        }
    }
    if (!failed && !elden_register_installer_handler(&error)) {
        ++failed;
        os_log_error(logger, "EldenAppRegistration: document handler registration failed: %{public}@", error);
    }
    if (!failed) {
        NSError *stateError = nil;
        const BOOL savedState = elden_steady_state_save(&statePaths, &stateError);
        if (!savedState && stateError)
            os_log_error(logger, "EldenAppRegistration: %{public}@ not written: %{public}@", kStatePath, stateError);
        elden_appregd_console_log("\nELDEN_APPREGD steady-state=0 requested=%u saved=%lu failed=0 state_saved=%u\n",
                                  requested, (unsigned long)saved.count, savedState ? 1u : 0u);
        return EXIT_SUCCESS;
    }
    elden_appregd_console_log("\nELDEN_APPREGD steady-state=0 requested=%u saved=%lu failed=%u retry=1\n",
                              requested, (unsigned long)saved.count, failed);
    *canRetry = YES;
    return EXIT_FAILURE;
}

static int applyJournal(void)
{
    static const unsigned kJournalAttempts = 3;
    for (unsigned attempt = 1;; ++attempt) {
        BOOL canRetry = NO;
        const int status = applyJournalOnce(&canRetry);
        if (status == EXIT_SUCCESS || !canRetry || attempt == kJournalAttempts)
            return status;
        sleep(attempt * 5);
    }
}

static NSDictionary *bundleDescriptorAtPath(NSString *path, NSString *appType)
{
    NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[path stringByAppendingPathComponent:@"Info.plist"]];
    NSString *identifier = info[@"CFBundleIdentifier"];
    NSString *executable = info[@"CFBundleExecutable"];
    if (![identifier isKindOfClass:NSString.class] || !identifier.length ||
        ![executable isKindOfClass:NSString.class] || !executable.length)
        return nil;
    return @{
        @"Path" : path,
        @"CFBundleIdentifier" : identifier,
        @"CFBundleExecutable" : executable,
        @"ApplicationType" : appType,
    };
}

static int registerPackageBundlePath(NSString *path, NSString *appType)
{
    NSError *error = nil;
    if (!elden_app_registration_load(&error)) {
        fprintf(stderr, "elden-appregd: %s\n", error.localizedDescription.UTF8String);
        return EX_UNAVAILABLE;
    }
    NSDictionary *app = bundleDescriptorAtPath(path, appType);
    if (!app) {
        fprintf(stderr, "elden-appregd: invalid bundle Info.plist at %s\n", path.UTF8String);
        return EX_DATAERR;
    }
    NSMutableArray<NSDictionary *> *bundles = [NSMutableArray arrayWithObject:app];
    NSString *pluginsDir = [path stringByAppendingPathComponent:@"PlugIns"];
    NSArray<NSString *> *pluginNames = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:pluginsDir error:nil];
    for (NSString *name in [pluginNames sortedArrayUsingSelector:@selector(compare:)]) {
        if (![name.pathExtension isEqualToString:@"appex"])
            continue;
        NSDictionary *plugin = bundleDescriptorAtPath([pluginsDir stringByAppendingPathComponent:name],
                                                      @"PluginKitPlugin");
        if (plugin)
            [bundles addObject:plugin];
    }
    NSUUID *uuid = [NSUUID UUID];
    EldenSaveObserver *observer = [EldenSaveObserver new];
    [observer expect:uuid token:app[@"CFBundleIdentifier"]];
    if (!elden_register_package_app(bundles, uuid, observer, &error)) {
        [observer cancel:uuid];
        fprintf(stderr, "elden-appregd: register %s failed: %s\n", path.UTF8String,
                error.localizedDescription.UTF8String);
        return elden_app_registration_is_transient_error(error) ? EX_TEMPFAIL : EX_SOFTWARE;
    }
    const BOOL saved =
        [[observer savedBy:dispatch_time(DISPATCH_TIME_NOW, kSaveTimeout)] containsObject:app[@"CFBundleIdentifier"]];
    return saved ? EX_OK : EX_TEMPFAIL;
}

static int registerSingleBuiltinPath(NSString *path)
{
    NSError *error = nil;
    if (!elden_app_registration_load(&error)) {
        fprintf(stderr, "elden-appregd: %s\n", error.localizedDescription.UTF8String);
        return EX_UNAVAILABLE;
    }
    NSUUID *uuid = [NSUUID UUID];
    EldenSaveObserver *observer = [EldenSaveObserver new];
    [observer expect:uuid token:path];
    if (!elden_register_builtin_app(path, uuid, observer, &error)) {
        [observer cancel:uuid];
        fprintf(stderr, "elden-appregd: register builtin %s failed: %s\n", path.UTF8String,
                error.localizedDescription.UTF8String);
        return elden_app_registration_is_transient_error(error) ? EX_TEMPFAIL : EX_SOFTWARE;
    }
    const BOOL saved = [[observer savedBy:dispatch_time(DISPATCH_TIME_NOW, kSaveTimeout)] containsObject:path];
    return saved ? EX_OK : EX_TEMPFAIL;
}

static int unregisterBundleIdentifier(NSString *identifier)
{
    NSError *error = nil;
    if (!elden_app_registration_load(&error)) {
        fprintf(stderr, "elden-appregd: %s\n", error.localizedDescription.UTF8String);
        return EX_UNAVAILABLE;
    }
    NSUUID *uuid = [NSUUID UUID];
    EldenSaveObserver *observer = [EldenSaveObserver new];
    [observer expect:uuid token:identifier];
    if (!elden_unregister_package_app(identifier, uuid, observer, &error)) {
        [observer cancel:uuid];
        fprintf(stderr, "elden-appregd: unregister %s failed: %s\n", identifier.UTF8String,
                error.localizedDescription.UTF8String);
        return elden_app_registration_is_transient_error(error) ? EX_TEMPFAIL : EX_SOFTWARE;
    }
    const BOOL saved = [[observer savedBy:dispatch_time(DISPATCH_TIME_NOW, kSaveTimeout)] containsObject:identifier];
    return saved ? EX_OK : EX_TEMPFAIL;
}

int main(int argc, char **argv)
{
    logger = os_log_create("org.unixnu.elden.appregd", "registration");
    if (argc == 2 && !strcmp(argv[1], "--list")) {
        NSError *error = nil;
        if (!elden_app_registration_load(&error)) {
            fprintf(stderr, "elden-appregd: %s\n", error.localizedDescription.UTF8String);
            return EX_UNAVAILABLE;
        }
        NSDictionary<NSString *, NSString *> *paths = elden_registered_app_paths();
        for (NSString *path in [paths.allKeys sortedArrayUsingSelector:@selector(compare:)])
            printf("%s %s\n", paths[path].UTF8String, path.UTF8String);
        return EX_OK;
    }
    if (argc == 2 && !strcmp(argv[1], "--repair-staged")) {
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            int status = EXIT_FAILURE;
            @autoreleasepool {
                NSError *error = nil;
                if (elden_app_registration_load(&error)) {
                    unsigned failed = repairRegistrations(kStagedApplications, @"/Applications");
                    failed += repairRegistrations(kOverlayApplications, @"/Applications");
                    status = failed ? EXIT_FAILURE : EXIT_SUCCESS;
                } else {
                    os_log_error(logger, "EldenAppRegistration: %{public}@", error);
                }
            }
            exit(status);
        });
        dispatch_main();
    }
    if (argc == 3 && !strcmp(argv[1], "--register-app")) {
        NSString *path = @(argv[2]);
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            int status;
            @autoreleasepool {
                status = registerSingleBuiltinPath(path);
            }
            exit(status);
        });
        dispatch_main();
    }
    if (argc == 3 && !strcmp(argv[1], "--register-package")) {
        NSString *path = @(argv[2]);
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            int status;
            @autoreleasepool {
                status = registerPackageBundlePath(path, @"User");
            }
            exit(status);
        });
        dispatch_main();
    }
    if (argc == 3 && !strcmp(argv[1], "--unregister-id")) {
        NSString *identifier = @(argv[2]);
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            int status;
            @autoreleasepool {
                status = unregisterBundleIdentifier(identifier);
            }
            exit(status);
        });
        dispatch_main();
    }
    if (argc != 1) {
        fprintf(stderr,
                "usage: elden-appregd [--repair-staged | --register-app PATH | --register-package PATH | "
                "--unregister-id BUNDLE_ID | --list]\n");
        return EX_USAGE;
    }
    // LaunchServices delivers save callbacks on internal queues; keep main queue free.
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        int status;
        @autoreleasepool {
            status = applyJournal();
        }
        exit(status);
    });
    dispatch_main();
}
