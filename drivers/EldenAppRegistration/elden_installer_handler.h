// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) IPA Document Handler Registration ported from SwitchAppRegistration.
#pragma once

#import <Foundation/Foundation.h>

BOOL elden_register_installer_handler(NSError **error);
BOOL elden_register_ipa_handler_at(NSString *path, NSString *identifier, NSError **error);
id elden_installed_record(NSString *path, NSString *identifier, NSError **error);
