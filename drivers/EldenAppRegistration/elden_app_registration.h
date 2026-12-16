// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) App Registration Port from brunostjohn/ios-on-switch-lmao
// (drivers/SwitchAppRegistration/app_registration.h @ 1bf8a1a26).
// LaunchServices registration of built-in/staged/overlay apps in /Applications and
// package/sideloaded apps through LaunchServices' and InstalledContentLibrary's
// private classes, resolved at runtime by elden_app_registration_load().
#pragma once

#import <Foundation/Foundation.h>

// LaunchServices invokes one of these once lsd has saved, or failed to save, the operation UUID.
@protocol LSOperationSaveObserver <NSObject>
- (void)operationWithUUIDWasSaved:(NSUUID *)uuid;
- (void)operationWithUUID:(NSUUID *)uuid didFailToSaveWithError:(NSError *)error;
@end

BOOL elden_app_registration_load(NSError **error);
BOOL elden_app_registration_is_transient_error(NSError *error);
BOOL elden_app_installed(NSString *identifier);
BOOL elden_app_registered_at_path(NSString *path, NSString *identifier);
BOOL elden_register_builtin_app(NSString *path, NSUUID *uuid, id<LSOperationSaveObserver> observer, NSError **error);
BOOL elden_unregister_builtin_app(NSString *path, NSString *identifier, NSUUID *uuid,
                                  id<LSOperationSaveObserver> observer, NSError **error);

NSDictionary<NSString *, NSString *> *elden_registered_app_paths(void);
NSString *elden_registered_app_path(NSString *identifier);
BOOL elden_register_package_app(NSArray<NSDictionary *> *bundles, NSUUID *uuid, id<LSOperationSaveObserver> observer,
                                NSError **error);
BOOL elden_unregister_package_app(NSString *identifier, NSUUID *uuid, id<LSOperationSaveObserver> observer,
                                  NSError **error);
