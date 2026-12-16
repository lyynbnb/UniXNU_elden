// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700 Elden (21H461) Steady-State Registration Fingerprint ported from SwitchAppRegistration.
#pragma once

#import <Foundation/Foundation.h>

struct EldenSteadyStatePaths {
    NSString *journalPath;
    NSString *appliedPath;
    NSString *statePath;
    NSString *stagedApplications;
    NSString *overlayApplications;
    NSString *applications;
    NSString *installerApp;
    NSString *internalDaemonRoot;
    NSString *migrationSentinel;
    NSString *migrationMarker;
    NSString *migrationPrefs;
    NSString *osBuild;
};

NSDictionary *elden_steady_state_compute(const EldenSteadyStatePaths *paths);
BOOL elden_steady_state_matches(const EldenSteadyStatePaths *paths, NSArray<NSString *> **prunedApplied);
BOOL elden_steady_state_save(const EldenSteadyStatePaths *paths, NSError **error);
