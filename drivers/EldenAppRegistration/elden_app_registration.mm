// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) App Registration Port from brunostjohn/ios-on-switch-lmao
// (drivers/SwitchAppRegistration/app_registration.mm @ 1bf8a1a26).
//
// Mirrors installd's built-in app registration on iPadOS 17.7 (21H461):
//   register   : MIExecutableBundle(URL) -> +[MILaunchServicesDatabaseGatherer
//                fetchInfoForBundle:forPersona:inContainer:withError:] (creates data container
//                and collects app + PlugIns records) -> +[ICLBundleRecord
//                bundleRecordArrayToInfoDictionaryArray:] -> LSApplicationWorkspace
//                registerContainerizedApplicationWithInfoDictionaries: (target user 501).
//   unregister : LSApplicationWorkspace unregisterContainerizedApplicationWithBundleIdentifier:
//                with unregistrationOperation = 3 (uninstall).
//
// Every LaunchServices IPC call retries up to 15 times (1 s backoff) on transient
// NSXPCConnectionInterrupted / NSXPCConnectionInvalid errors (extending installd's
// MIRetrySynchronousIPC for slow boot restarts or lsd contention).
// Requires entitlement: com.apple.private.coreservices.can-register-install-results.
#import "elden_app_registration.h"
#import "elden_package_records.h"

#include <dlfcn.h>
#include <unistd.h>

@protocol EldenLSApplicationWorkspace <NSObject>
+ (id)defaultWorkspace;
- (NSArray *)allInstalledApplications;
- (id)registerContainerizedApplicationWithInfoDictionaries:(NSArray *)infos
                                             operationUUID:(NSUUID *)uuid
                                            requestContext:(id)context
                                              saveObserver:(id<LSOperationSaveObserver>)observer
                                         registrationError:(NSError **)error;
- (id)registerContainerizedApplicationWithInstallationRecord:(id)record
                                extensionInstallationRecords:(NSArray *)extensions
                                        personaUniqueStrings:(NSArray *)personas
                                               operationUUID:(NSUUID *)uuid
                                              requestContext:(id)context
                                                saveObserver:(id<LSOperationSaveObserver>)observer
                                           registrationError:(NSError **)error;
- (BOOL)unregisterContainerizedApplicationWithBundleIdentifier:(NSString *)identifier
                                                 operationUUID:(NSUUID *)uuid
                                       unregistrationOperation:(unsigned int)operation
                                                  precondition:(id)precondition
                                                requestContext:(id)context
                                                  saveObserver:(id<LSOperationSaveObserver>)observer
                                           unregistrationError:(NSError **)error;
- (BOOL)unregisterBuiltinApplicationAtURL:(NSURL *)url
                            operationUUID:(NSUUID *)uuid
                           requestContext:(id)context
                             saveObserver:(id<LSOperationSaveObserver>)observer
                                    error:(NSError **)error;
@end

@protocol EldenLSApplicationProxy <NSObject>
+ (id)applicationProxyForIdentifier:(NSString *)identifier;
- (BOOL)isInstalled;
- (NSString *)applicationIdentifier;
- (NSURL *)bundleURL;
@end

@protocol EldenLSOperationRequestContext <NSObject>
- (void)setTargetUserID:(NSNumber *)uid;
@end

@protocol EldenMIBundle <NSObject>
- (instancetype)initWithBundleURL:(NSURL *)url error:(NSError **)error;
@end

@protocol EldenMILaunchServicesDatabaseGatherer <NSObject>
+ (NSArray *)fetchInfoForBundle:(id)bundle
                     forPersona:(NSString *)persona
                    inContainer:(id)container
                      withError:(NSError **)error;
+ (NSArray *)fetchInfoForBundle:(id)bundle
                    forPersonas:(NSSet *)personas
                    inContainer:(id)container
                      withError:(NSError **)error;
@end

@protocol EldenICLBundleRecord <NSObject>
+ (NSArray *)bundleRecordArrayToInfoDictionaryArray:(NSArray *)records;
@end

static const unsigned kMobileUser = 501;
static const unsigned kIPCAttempts = 15;

static Class<EldenLSApplicationWorkspace> workspaceClass;
static Class<EldenLSApplicationProxy> proxyClass;
static Class contextClass;
static Class bundleClass;
static Class<EldenMILaunchServicesDatabaseGatherer> gathererClass;
static Class<EldenICLBundleRecord> recordClass;

static NSError *failure(NSString *what)
{
    return [NSError errorWithDomain:@"org.unixnu.elden.appregd"
                               code:1
                           userInfo:@{NSLocalizedDescriptionKey : what}];
}

static Class loaded(NSString *name, NSError **error)
{
    Class found = NSClassFromString(name);
    if (!found && error)
        *error = failure([name stringByAppendingString:@" not found"]);
    return found;
}

BOOL elden_app_registration_load(NSError **error)
{
    static const char *const frameworks[] = {
        "/System/Library/Frameworks/CoreServices.framework/CoreServices",
        "/System/Library/PrivateFrameworks/InstalledContentLibrary.framework/InstalledContentLibrary",
    };
    for (const char *framework : frameworks) {
        if (!dlopen(framework, RTLD_NOW)) {
            if (error) {
                const char *msg = dlerror();
                *error = failure(msg ? @(msg) : @"dlopen failed");
            }
            return NO;
        }
    }
    workspaceClass = loaded(@"LSApplicationWorkspace", error);
    proxyClass = loaded(@"LSApplicationProxy", error);
    contextClass = loaded(@"LSOperationRequestContext", error);
    bundleClass = loaded(@"MIExecutableBundle", error);
    gathererClass = loaded(@"MILaunchServicesDatabaseGatherer", error);
    recordClass = loaded(@"ICLBundleRecord", error);
    return workspaceClass && proxyClass && contextClass && bundleClass && gathererClass && recordClass;
}

BOOL elden_app_installed(NSString *identifier)
{
    return [[proxyClass applicationProxyForIdentifier:identifier] isInstalled];
}

BOOL elden_app_registered_at_path(NSString *path, NSString *identifier)
{
    id<EldenLSApplicationProxy> proxy = [proxyClass applicationProxyForIdentifier:identifier];
    return [proxy.bundleURL.path.stringByStandardizingPath isEqualToString:path.stringByStandardizingPath];
}

NSDictionary<NSString *, NSString *> *elden_registered_app_paths(void)
{
    NSMutableDictionary *paths = [NSMutableDictionary new];
    for (id<EldenLSApplicationProxy> app in [[workspaceClass defaultWorkspace] allInstalledApplications]) {
        NSString *path = app.bundleURL.path;
        NSString *identifier = app.applicationIdentifier;
        if (path.length && identifier.length && app.isInstalled)
            paths[path] = identifier;
    }
    return paths;
}

NSString *elden_registered_app_path(NSString *identifier)
{
    id<EldenLSApplicationProxy> app = [proxyClass applicationProxyForIdentifier:identifier];
    return app.isInstalled ? app.bundleURL.path : nil;
}

static id requestContext(void)
{
    id<EldenLSOperationRequestContext> context = [contextClass new];
    [context setTargetUserID:@(kMobileUser)];
    return context;
}

BOOL elden_app_registration_is_transient_error(NSError *error)
{
    for (unsigned depth = 0; error && depth < 4; ++depth) {
        if ([error.domain isEqualToString:NSCocoaErrorDomain] &&
            (error.code == NSXPCConnectionInterrupted || error.code == NSXPCConnectionInvalid))
            return YES;
        id underlying = error.userInfo[NSUnderlyingErrorKey];
        error = [underlying isKindOfClass:NSError.class] ? underlying : nil;
    }
    return NO;
}

static BOOL retrying(BOOL (^call)(NSError **), NSError **error)
{
    for (unsigned attempt = 1;; ++attempt) {
        NSError *last = nil;
        if (call(&last))
            return YES;
        if (!elden_app_registration_is_transient_error(last) || attempt == kIPCAttempts) {
            if (error)
                *error = last;
            return NO;
        }
        sleep(1);
    }
}

static NSArray *gathered(NSString *path, NSError **error)
{
    id<EldenMIBundle> bundle = [[bundleClass alloc] initWithBundleURL:[NSURL fileURLWithPath:path isDirectory:YES]
                                                                error:error];
    if (!bundle)
        return nil;
#if defined(ELDEN_APPREGD_INSTALLATION_RECORDS) && ELDEN_APPREGD_INSTALLATION_RECORDS
    NSArray *records = [gathererClass fetchInfoForBundle:bundle forPersonas:nil inContainer:nil withError:error];
#else
    NSArray *records = [gathererClass fetchInfoForBundle:bundle forPersona:nil inContainer:nil withError:error];
#endif
    if (!records.count && error && !*error)
        *error = failure(@"MobileInstallation gathered no record");
    return records.count ? records : nil;
}

static BOOL elden_register_info_records(NSArray *records, NSUUID *uuid, id<LSOperationSaveObserver> observer,
                                        NSError **error)
{
    id<EldenLSApplicationWorkspace> workspace = [workspaceClass defaultWorkspace];
    id context = requestContext();
    return retrying(
        ^BOOL(NSError **last) {
            return [workspace registerContainerizedApplicationWithInfoDictionaries:records
                                                                     operationUUID:uuid
                                                                    requestContext:context
                                                                      saveObserver:observer
                                                                 registrationError:last] != nil;
        },
        error);
}

BOOL elden_register_builtin_app(NSString *path, NSUUID *uuid, id<LSOperationSaveObserver> observer, NSError **error)
{
    NSArray *records = gathered(path, error);
    if (!records)
        return NO;
#if defined(ELDEN_APPREGD_INSTALLATION_RECORDS) && ELDEN_APPREGD_INSTALLATION_RECORDS
    id<EldenLSApplicationWorkspace> workspace = [workspaceClass defaultWorkspace];
    id context = requestContext();
    NSArray *extensions = [records subarrayWithRange:NSMakeRange(1, records.count - 1)];
    return retrying(
        ^BOOL(NSError **last) {
            return [workspace registerContainerizedApplicationWithInstallationRecord:records.firstObject
                                                        extensionInstallationRecords:extensions
                                                                personaUniqueStrings:nil
                                                                       operationUUID:uuid
                                                                      requestContext:context
                                                                        saveObserver:observer
                                                                   registrationError:last] != nil;
        },
        error);
#else
    return elden_register_info_records([recordClass bundleRecordArrayToInfoDictionaryArray:records], uuid, observer,
                                       error);
#endif
}

BOOL elden_unregister_builtin_app(NSString *path, NSString *identifier, NSUUID *uuid,
                                  id<LSOperationSaveObserver> observer, NSError **error)
{
    id<EldenLSApplicationWorkspace> workspace = [workspaceClass defaultWorkspace];
    id context = requestContext();
#if defined(ELDEN_APPREGD_INSTALLATION_RECORDS) && ELDEN_APPREGD_INSTALLATION_RECORDS
    if ([[NSFileManager defaultManager] fileExistsAtPath:path]) {
        NSURL *url = [NSURL fileURLWithPath:path isDirectory:YES];
        return retrying(
            ^BOOL(NSError **last) {
                return [workspace unregisterBuiltinApplicationAtURL:url
                                                      operationUUID:uuid
                                                     requestContext:context
                                                       saveObserver:observer
                                                              error:last];
            },
            error);
    }
#endif
    (void)path;
    static const unsigned kUninstallOperation = 3;
    return retrying(
        ^BOOL(NSError **last) {
            return [workspace unregisterContainerizedApplicationWithBundleIdentifier:identifier
                                                                       operationUUID:uuid
                                                             unregistrationOperation:kUninstallOperation
                                                                        precondition:nil
                                                                      requestContext:context
                                                                        saveObserver:observer
                                                                 unregistrationError:last];
        },
        error);
}

BOOL elden_unregister_package_app(NSString *identifier, NSUUID *uuid, id<LSOperationSaveObserver> observer,
                                  NSError **error)
{
    id<EldenLSApplicationWorkspace> workspace = [workspaceClass defaultWorkspace];
    id context = requestContext();
    return retrying(
        ^BOOL(NSError **last) {
            return [workspace unregisterContainerizedApplicationWithBundleIdentifier:identifier
                                                                       operationUUID:uuid
                                                             unregistrationOperation:3
                                                                        precondition:nil
                                                                      requestContext:context
                                                                        saveObserver:observer
                                                                 unregistrationError:last];
        },
        error);
}

BOOL elden_register_package_app(NSArray<NSDictionary *> *bundles, NSUUID *uuid, id<LSOperationSaveObserver> observer,
                                NSError **error)
{
    NSArray<NSDictionary *> *records = elden_package_install_info(bundles, error);
    return records.count && elden_register_info_records(records, uuid, observer, error);
}
