/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "EldenDataExpandGate.h"
#include "EldenDataExpandPowerLoss.h"
#include "../../package/EldenDataBoard.h"
#include <assert.h>
#include <stdio.h>

static unsigned g_checks = 0U;
#define CHECK(x) do { ++g_checks; assert(x); } while (0)

int main(void) {
    /* Real HA2A1PT2 LUN0 128 GiB ipados layout (EldenDataBoard.h):
     *   Primary GPT: 0..5 (end exclusive = 6)
     *   Android userdata: 5,972,392..215,283,455 (end exclusive = 215,283,456)
     *   ipados: 215,283,456..248,838,138 (end exclusive = 248,838,139)
     *   Data pool: 218,624,000..247,985,024 (end exclusive = 247,985,025)
     *   Tail p.log: 248,772,603..248,838,138 (protected, never clobber)
     *   Backup GPT: 248,838,139..248,838,143
     */
    const uint64_t data_first = 218624000ULL;
    const uint64_t data_110g_end = data_first + 28836721ULL; /* 247,460,721 exclusive */
    const uint64_t log_first = (ELDEN_DATA_LAST + 1ULL) - (ELDEN_DATA_LOG_BYTES / ELDEN_DATA_BLOCK);
    EldenLun0Layout lay = {
        6ULL,
        5972392ULL,
        ELDEN_DATA_FIRST,
        ELDEN_DATA_FIRST,
        log_first, /* cap exclusive end at p.log start so p.log is protected */
        ELDEN_DATA_LAST + 1ULL
    };

    /* 110 GiB C3-05 target inside ipados & below p.log MUST pass */
    CHECK(elden_lun0_expand_bounds_valid(&lay, data_first, data_110g_end, 0ULL, true, false));
    /* 1-sector overlap into Android userdata MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, ELDEN_DATA_FIRST - 1ULL, data_110g_end, 0ULL, false, false));
    /* 1-sector overflow into p.log (248,772,603) MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, data_first, log_first + 1ULL, 0ULL, false, false));
    /* Non-4K alignment MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, data_first, data_110g_end, 512ULL, false, false));
    /* Formatting over existing APFS NXSB superblock MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, data_first, data_110g_end, 0ULL, true, true));

    EldenPowerlossFence pf;
    elden_fence_init(&pf);

    /* Gate default-off (boot_arg=0) MUST refuse live expand */
    EldenDataExpandGateStatus st0 = elden_data_expand_eval_gate(
        0U, &lay, data_first, data_110g_end, 0ULL, true, ELDEN_APFS_NX_MAGIC, false, &pf);
    CHECK(st0.boot_arg_enabled == 0U && st0.gpt_untouched == 1U && st0.live_expand_permitted == 0U);

    /* Gate enabled with valid NXSB magic + clean fence + allow_format=false MUST permit */
    EldenDataExpandGateStatus st1 = elden_data_expand_eval_gate(
        1U, &lay, data_first, data_110g_end, 0ULL, true, ELDEN_APFS_NX_MAGIC, false, &pf);
    CHECK(st1.boot_arg_enabled == 1U && st1.magic_valid == 1U && st1.bounds_valid == 1U &&
          st1.fence_clean == 1U && st1.live_expand_permitted == 1U);

    /* Gate enabled with bad NXSB magic MUST refuse */
    EldenDataExpandGateStatus st_bad_magic = elden_data_expand_eval_gate(
        1U, &lay, data_first, data_110g_end, 0ULL, true, 0U, false, &pf);
    CHECK(st_bad_magic.magic_valid == 0U && st_bad_magic.live_expand_permitted == 0U);

    /* Gate enabled with allow_format=true over existing NXSB MUST refuse */
    EldenDataExpandGateStatus st_fmt = elden_data_expand_eval_gate(
        1U, &lay, data_first, data_110g_end, 0ULL, true, ELDEN_APFS_NX_MAGIC, true, &pf);
    CHECK(st_fmt.bounds_valid == 0U && st_fmt.live_expand_permitted == 0U);

    /* Power-loss fence state machine */
    elden_fence_begin_write_epoch(&pf);
    CHECK(pf.state == EldenFenceDirtyOpen && pf.half_written_tx);
    EldenDataExpandGateStatus st_dirty = elden_data_expand_eval_gate(
        1U, &lay, data_first, data_110g_end, 0ULL, true, ELDEN_APFS_NX_MAGIC, false, &pf);
    CHECK(st_dirty.fence_clean == 0U && st_dirty.live_expand_permitted == 0U);
    CHECK(!elden_fence_cold_boot_recover(&pf, false) && pf.state == EldenFenceReadOnlyDegr);
    elden_fence_begin_write_epoch(&pf);
    CHECK(elden_fence_cold_boot_recover(&pf, true) && pf.state == EldenFenceCleanClosed);
    elden_fence_begin_write_epoch(&pf);
    CHECK(elden_fence_commit_and_close(&pf, true) && pf.cache_flushed);

    printf("C3-05 EldenDataExpandGate + PowerLoss FSM tests: %u checks passed (0 failures)\n", g_checks);
    return 0;
}
