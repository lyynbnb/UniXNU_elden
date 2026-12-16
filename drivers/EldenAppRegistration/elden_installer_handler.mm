// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) IPA Document Handler Registration ported from SwitchAppRegistration.
#import "elden_installer_handler.h"
#import "elden_app_registration.h"

@protocol EldenContainerWorkspace <NSObject>
+ (instancetype)defaultWorkspace;
- (void)setDefaultHandlerForTypeRecord:(id)type
                   toApplicationRecord:(id)application
                     completionHandler:(void (^)(BOOL, NSError *))completion;
@end

struct EldenLSVersionNumber {
    unsigned char bytes[32];
};

@protocol EldenContainerRecord <NSObject>
- (instancetype)initWithURL:(NSURL *)url allowPlaceholder:(BOOL)placeholder error:(NSError **)error;
- (NSString *)bundleIdentifier;
- (NSURL *)URL;
- (struct EldenLSVersionNumber)_bundleVersion;
@end

@protocol EldenClaimBinding <NSObject>
- (instancetype)initWithTypeIdentifier:(NSString *)identifier error:(NSError **)error;
- (id<EldenContainerRecord>)bundleRecord;
@end

@protocol EldenContainerType <NSObject>
+ (instancetype)typeRecordWithIdentifier:(NSString *)identifier;
@end

@protocol EldenHandlerService <NSObject>
+ (id)XPCProxyWithErrorHandler:(void (^)(NSError *))handler;
- (void)setHandler:(NSString *)identifier
              version:(struct EldenLSVersionNumber)version
                roles:(uint32_t)roles
       forContentType:(NSString *)type
    completionHandler:(void (^)(BOOL, NSError *))completion;
@end

static BOOL elden_container_failure(NSError **error, NSString *reason)
{
    if (error)
        *error = [NSError errorWithDomain:@"org.unixnu.elden.appregd"
                                     code:2
                                 userInfo:@{NSLocalizedDescriptionKey : reason}];
    return NO;
}

static BOOL elden_set_ipa_handler(id<EldenContainerRecord> record, NSError **error)
{
    NSString *identifier = @"com.apple.itunes.ipa";
    dispatch_semaphore_t finished = dispatch_semaphore_create(0);
    __block BOOL succeeded = NO;
    __block NSError *failure = nil;
    void (^completion)(BOOL, NSError *) = ^(BOOL success, NSError *resultError) {
        succeeded = success && !resultError;
        failure = resultError;
        dispatch_semaphore_signal(finished);
    };
#if defined(ELDEN_APPREGD_INSTALLATION_RECORDS) && ELDEN_APPREGD_INSTALLATION_RECORDS
    Class<EldenContainerWorkspace> workspaceType = NSClassFromString(@"LSApplicationWorkspace");
    id<EldenContainerWorkspace> workspace = [workspaceType defaultWorkspace];
    Class<EldenContainerType> typeClass = NSClassFromString(@"UTTypeRecord");
    if (![workspace
            respondsToSelector:@selector(setDefaultHandlerForTypeRecord:toApplicationRecord:completionHandler:)] ||
        ![typeClass respondsToSelector:@selector(typeRecordWithIdentifier:)])
        return elden_container_failure(error, @"LaunchServices default document handler API unavailable");
    id type = [typeClass typeRecordWithIdentifier:identifier];
    if (!type)
        return elden_container_failure(error, @"IPA document type is not registered");
    [workspace setDefaultHandlerForTypeRecord:type toApplicationRecord:record completionHandler:completion];
#else
    Class<EldenHandlerService> service = NSClassFromString(@"_LSDModifyService");
    if (![service respondsToSelector:@selector(XPCProxyWithErrorHandler:)] ||
        ![record respondsToSelector:@selector(_bundleVersion)])
        return elden_container_failure(error, @"LaunchServices document handler service unavailable");
    id<EldenHandlerService> proxy = [service XPCProxyWithErrorHandler:^(NSError *resultError) {
        completion(NO, resultError);
    }];
    [proxy setHandler:record.bundleIdentifier
                  version:record._bundleVersion
                    roles:UINT32_MAX
           forContentType:identifier
        completionHandler:completion];
#endif
    if (dispatch_semaphore_wait(finished, dispatch_time(DISPATCH_TIME_NOW, 180 * NSEC_PER_SEC)))
        return elden_container_failure(error, @"LaunchServices did not finish setting the IPA handler");
    if (!succeeded) {
        if (failure && error)
            *error = failure;
        else
            elden_container_failure(error, @"LaunchServices rejected the IPA handler");
    }
    return succeeded;
}

id elden_installed_record(NSString *path, NSString *identifier, NSError **error)
{
    Class recordClass = NSClassFromString(@"LSApplicationRecord");
    NSURL *url = [NSURL fileURLWithPath:path isDirectory:YES];
    id<EldenContainerRecord> record = [(id<EldenContainerRecord>)[recordClass alloc] initWithURL:url
                                                                                allowPlaceholder:NO
                                                                                           error:error];
    if (!record)
        return nil;
    if (![record.bundleIdentifier isEqualToString:identifier]) {
        elden_container_failure(error, @"Unexpected bundle identity in LaunchServices record");
        return nil;
    }
    return record;
}

static BOOL elden_ipa_handler_matches(NSString *path, NSString *identifier)
{
    Class bindingClass = NSClassFromString(@"LSClaimBinding");
    if (!bindingClass || ![bindingClass instancesRespondToSelector:@selector(initWithTypeIdentifier:error:)])
        return NO;
    NSError *error = nil;
    id<EldenClaimBinding> binding =
        [(id<EldenClaimBinding>)[bindingClass alloc] initWithTypeIdentifier:@"com.apple.itunes.ipa" error:&error];
    id<EldenContainerRecord> bundle =
        [binding respondsToSelector:@selector(bundleRecord)] ? [binding bundleRecord] : nil;
    if (![bundle respondsToSelector:@selector(bundleIdentifier)] ||
        ![bundle.bundleIdentifier isEqualToString:identifier])
        return NO;
    if ([bundle respondsToSelector:@selector(URL)] && bundle.URL.isFileURL) {
        NSString *actual = bundle.URL.URLByResolvingSymlinksInPath.path;
        NSString *expected = [NSURL fileURLWithPath:path isDirectory:YES].URLByResolvingSymlinksInPath.path;
        if (![actual isEqualToString:expected])
            return NO;
    }
    return YES;
}

BOOL elden_register_ipa_handler_at(NSString *path, NSString *identifier, NSError **error)
{
    if (![[NSFileManager defaultManager] fileExistsAtPath:path])
        return YES;
    if (!elden_app_registered_at_path(path, identifier))
        return elden_container_failure(error, @"Installer's saved record does not point to its built-in bundle");
    if (elden_ipa_handler_matches(path, identifier))
        return YES;
    id record = elden_installed_record(path, identifier, error);
    return record && elden_set_ipa_handler(record, error);
}

BOOL elden_register_installer_handler(NSError **error)
{
    return elden_register_ipa_handler_at(@"/Applications/EldenInstaller.app",
                                         @"org.unixnu.elden.installer", error);
}
