// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) Package Record Builder ported from SwitchAppRegistration/package_records.mm.
#import "elden_package_records.h"

#include <dlfcn.h>

extern "C" OSStatus SecStaticCodeCreateWithPathAndAttributes(CFURLRef, uint32_t, CFDictionaryRef, CFTypeRef *);
extern "C" OSStatus SecCodeCopySigningInformation(CFTypeRef, uint32_t, CFDictionaryRef *);
extern "C" const CFStringRef kSecCodeInfoEntitlementsDict;
extern "C" const CFStringRef kSecCodeInfoFlags;
extern "C" const CFStringRef kSecCodeInfoIdentifier;
extern "C" const CFStringRef kSecCodeInfoTeamIdentifier;

static constexpr uint32_t elden_signing_information = (1u << 1) | (1u << 2);
static constexpr uint32_t elden_ad_hoc_code = 1u << 1;

@protocol EldenMCMContainer <NSObject>
+ (instancetype)containerWithIdentifier:(NSString *)identifier
                      createIfNecessary:(BOOL)create
                                existed:(BOOL *)existed
                                  error:(NSError **)error;
- (NSURL *)url;
@end

static NSError *elden_package_error(NSString *description)
{
    return [NSError errorWithDomain:@"org.unixnu.elden.appregd"
                               code:1
                           userInfo:@{NSLocalizedDescriptionKey : description}];
}

static NSDictionary *elden_package_signing_info(NSString *executable, NSError **error)
{
    CFTypeRef image = NULL;
    OSStatus status = SecStaticCodeCreateWithPathAndAttributes(
        (__bridge CFURLRef)[NSURL fileURLWithPath:executable isDirectory:NO], 0, NULL, &image);
    CFDictionaryRef info = NULL;
    if (!status && image)
        status = SecCodeCopySigningInformation(image, elden_signing_information, &info);
    if (image)
        CFRelease(image);
    if (status || !info) {
        if (info)
            CFRelease(info);
        if (error)
            *error = status ? [NSError errorWithDomain:NSOSStatusErrorDomain code:status userInfo:nil]
                            : elden_package_error(@"Security returned no signing information");
        return nil;
    }
    return CFBridgingRelease(info);
}

static NSString *elden_package_container(NSString *containerClass, NSString *identifier, NSError **error)
{
    Class<EldenMCMContainer> factory = NSClassFromString(containerClass);
    id<EldenMCMContainer> container = [factory containerWithIdentifier:identifier
                                                     createIfNecessary:YES
                                                               existed:NULL
                                                                 error:error];
    NSString *path = container.url.path;
    if (!path.length && error && !*error)
        *error = elden_package_error([NSString stringWithFormat:@"%@ has no path for %@", containerClass, identifier]);
    return path;
}

static BOOL elden_package_add_groups(NSMutableDictionary *record, NSDictionary *entitlements, NSError **error)
{
    NSMutableDictionary<NSString *, NSString *> *paths = [NSMutableDictionary new];

    const struct {
        NSString *entitlement;
        NSString *containerClass;
        NSString *flag;
    } groups[] = {
        {@"com.apple.security.application-groups", @"MCMSharedDataContainer", @"HasAppGroupContainers"},
        {@"com.apple.security.system-groups", @"MCMSystemDataContainer", @"HasSystemGroupContainers"},
    };

    for (const auto &group : groups) {
        id identifiers = entitlements[group.entitlement];
        if (!identifiers)
            continue;
        if (![identifiers isKindOfClass:NSArray.class]) {
            if (error)
                *error = elden_package_error(@"Invalid signed group container identifiers");
            return NO;
        }
        for (NSString *identifier in identifiers) {
            if (![identifier isKindOfClass:NSString.class] || !identifier.length) {
                if (error)
                    *error = elden_package_error(@"Invalid signed group container identifier");
                return NO;
            }
            NSString *path = elden_package_container(group.containerClass, identifier, error);
            if (!path.length)
                return NO;
            paths[identifier] = path;
            record[group.flag] = @YES;
        }
    }
    if (paths.count)
        record[@"GroupContainers"] = paths;
    return YES;
}

static NSDictionary *elden_package_record(NSDictionary *bundle, NSString *owner, NSError **error)
{
    NSString *path = bundle[@"Path"];
    NSString *identifier = bundle[@"CFBundleIdentifier"];
    NSDictionary *signature =
        elden_package_signing_info([path stringByAppendingPathComponent:bundle[@"CFBundleExecutable"]], error);
    if (!signature)
        return nil;
    NSDictionary *entitlements = signature[(__bridge NSString *)kSecCodeInfoEntitlementsDict];
    if (![entitlements isKindOfClass:NSDictionary.class])
        entitlements = @{};
    id required = entitlements[@"com.apple.private.security.container-required"];
    id noContainer = entitlements[@"com.apple.private.security.no-container"];
    const BOOL containerized = !([noContainer isKindOfClass:NSNumber.class] && [noContainer boolValue]) &&
                               !([required isKindOfClass:NSNumber.class] && ![required boolValue]);
    NSString *containerID = [required isKindOfClass:NSString.class] && [required length] ? required : identifier;
    NSString *container = elden_package_container(owner ? @"MCMPluginKitPluginDataContainer" : @"MCMAppDataContainer",
                                                  containerID, error);
    if (!container.length)
        return nil;
    NSString *home = containerized ? container : @"/var/mobile";
    NSString *temporary = containerized ? [container stringByAppendingPathComponent:@"tmp"] : @"/var/tmp";
    NSString *appType = bundle[@"ApplicationType"];
    if (![appType isKindOfClass:NSString.class] || !appType.length)
        appType = owner ? @"PluginKitPlugin" : @"System";
    NSMutableDictionary *record = [@{
        @"ApplicationType" : appType,
        @"CFBundleIdentifier" : identifier,
        @"CodeInfoIdentifier" : signature[(__bridge NSString *)kSecCodeInfoIdentifier] ?: identifier,
        @"CompatibilityState" : @0,
        @"Container" : container,
        @"Entitlements" : entitlements,
        @"EnvironmentVariables" : @{@"CFFIXED_USER_HOME" : home, @"HOME" : home, @"TMPDIR" : temporary},
        @"IsContainerized" : @(containerized),
        @"Path" : path,
    } mutableCopy];
    id team = signature[(__bridge NSString *)kSecCodeInfoTeamIdentifier]
                  ?: entitlements[@"com.apple.developer.team-identifier"];
    if ([team isKindOfClass:NSString.class])
        record[@"TeamIdentifier"] = team;
    if (owner)
        record[@"PluginOwnerBundleID"] = owner;
    else {
        id flags = signature[(__bridge NSString *)kSecCodeInfoFlags];
        record[@"IsAdHocSigned"] =
            @([flags isKindOfClass:NSNumber.class] && ([flags unsignedIntValue] & elden_ad_hoc_code));
        record[@"IsDeletable"] = [appType isEqualToString:@"User"] ? @YES : @NO;
        record[@"LSInstallType"] = @1;
    }
    return elden_package_add_groups(record, entitlements, error) ? record : nil;
}

NSArray<NSDictionary *> *elden_package_install_info(NSArray<NSDictionary *> *bundles, NSError **error)
{
    static void *const framework =
        dlopen("/System/Library/PrivateFrameworks/MobileContainerManager.framework/MobileContainerManager", RTLD_NOW);
    if (!framework) {
        if (error)
            *error = elden_package_error(@"MobileContainerManager is unavailable");
        return nil;
    }
    NSMutableArray *records = [NSMutableArray arrayWithCapacity:bundles.count];
    NSString *owner = nil;
    for (NSDictionary *bundle in bundles) {
        NSDictionary *record = elden_package_record(bundle, owner, error);
        if (!record)
            return nil;
        [records addObject:record];
        if (!owner)
            owner = bundle[@"CFBundleIdentifier"];
    }
    return records;
}
