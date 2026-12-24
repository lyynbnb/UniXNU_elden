/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Board layout contract for the 256 GiB Y700: root lives in Android `super`,
 * the whole `userdata` partition is dedicated to persistent APFS Data.
 * Revalidate the GPT and root header on device; this is not permission to write.
 */
#pragma once
#include <stdint.h>
#define ELDEN_DATA_LUN 0u
#define ELDEN_DATA_PARTITION "userdata"
#define ELDEN_DATA_BLOCK 4096u
#define ELDEN_DATA_LOGICAL_MAX (UINT64_C(206)*1024*1024*1024)
#define ELDEN_DATA_STAGE_BYTES (UINT64_C(2)*1024*1024*1024)
#define ELDEN_DATA_LOG_BYTES (UINT64_C(256)*1024*1024)
/* Legacy constants kept for standalone capacity tests only; device validation
 * reads the live GPT bounds of `userdata` instead of these fixed LBA values. */
#define ELDEN_DATA_FIRST UINT64_C(0)
#define ELDEN_DATA_LAST UINT64_C(0)
#define ELDEN_DATA_ROOT_BYTES UINT64_C(0)
