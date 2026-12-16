// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) Package Record Builder ported from SwitchAppRegistration/package_records.h.
#pragma once

#import <Foundation/Foundation.h>

NSArray<NSDictionary *> *elden_package_install_info(NSArray<NSDictionary *> *bundles, NSError **error);
