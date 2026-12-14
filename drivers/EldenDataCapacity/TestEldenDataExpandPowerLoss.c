/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "../data-expand-powerloss-offline/elden_data_expand_powerloss.h"
#include "../wifi-btcoex-wbm-offline/elden_wifi_btcoex_arb.h"
#include <assert.h>
#include <stdio.h>

static unsigned g_checks = 0U;
#define CHECK(x) do { ++g_checks; assert(x); } while (0)

int main(void) {
    /* AG-27: LUN0 APFS expand bounds & powerloss REBOOT_FENCE */
    EldenLun0Layout lay = { 6U, 1000ULL, 50000000ULL, 50000000ULL, 60000000ULL, 60000000ULL };
    CHECK(elden_lun0_expand_bounds_valid(&lay, 50000000ULL, 58000000ULL, 0ULL, true, false));
    /* 1-sector overlap into Android userdata MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, 49999999ULL, 58000000ULL, 0ULL, false, false));
    /* 1-sector overflow past ipados_part_end / backup GPT MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, 50000000ULL, 60000001ULL, 0ULL, false, false));
    /* Non-4K alignment MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, 50000000ULL, 58000000ULL, 512ULL, false, false));
    /* Formatting over existing APFS NXSB superblock MUST fail */
    CHECK(!elden_lun0_expand_bounds_valid(&lay, 50000000ULL, 58000000ULL, 0ULL, true, true));

    EldenPowerlossFence pf;
    elden_fence_init(&pf);
    elden_fence_begin_write_epoch(&pf);
    CHECK(pf.state == EldenFenceDirtyOpen && pf.half_written_tx);
    /* Sudden power-loss -> journal replay fails -> degrades safely to ReadOnly */
    CHECK(!elden_fence_cold_boot_recover(&pf, false) && pf.state == EldenFenceReadOnlyDegr);
    /* Journal replay succeeds -> recovers clean */
    elden_fence_begin_write_epoch(&pf);
    CHECK(elden_fence_cold_boot_recover(&pf, true) && pf.state == EldenFenceCleanClosed);
    elden_fence_begin_write_epoch(&pf);
    CHECK(elden_fence_commit_and_close(&pf, true) && pf.cache_flushed);

    /* AG-28: 1,000-cycle BLE concurrent scan + EAPOL M2/M4 + WBM=0 stall recovery */
    EldenWifiBtcoexArb arb;
    elden_btcoex_arb_init(&arb, 0ULL);
    for (uint64_t c = 0ULL; c < 1000ULL; ++c) {
        uint64_t t = c * 10000ULL;
        CHECK(elden_btcoex_arb_submit_tx(&arb, EldenWifiPktEapol, t));
        CHECK(arb.ble_scan_duty_pct == 10U && arb.handshake_active);
        elden_btcoex_arb_on_wbm_reclaim(&arb, 1U, true, t + 2000ULL);
        CHECK(arb.ble_scan_duty_pct == 100U && !arb.handshake_active);
    }
    CHECK(arb.eapol_completed == 1000U && arb.inflight_tx == 0U);

    /* Simulate WBM=0 freeze (> 50 ms) -> non-blocking drain & recovery */
    CHECK(elden_btcoex_arb_submit_tx(&arb, EldenWifiPktEapol, 20000000ULL));
    CHECK(!elden_btcoex_arb_check_wbm_stall(&arb, 20020000ULL));
    CHECK(elden_btcoex_arb_check_wbm_stall(&arb, 20060000ULL));
    CHECK(arb.wbm_stall_recoveries == 1U && arb.drained_on_stall == 1U && arb.inflight_tx == 0U);

    printf("AG-27 (LUN0 APFS/Powerloss) & AG-28 (Wi-Fi/BT WBM=0 Arb) tests: %u checks passed (0 failures)\n", g_checks);
    return 0;
}
