/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
    uint32_t slot,bank,smr,s2cr,cbar,cba2r;
} EldenSmmuBootRoute;
enum {EldenSmmuBootMaxRoutes=11};
/* One atomic early transaction may contain exact Wi-Fi1401, camera1c00 and
 * all4 ADSP sessionN(100N/104N/106N/108N,N3..8) routes. No masks/aliases or
 * other consumers. Shared sensor rows must share the same actual bank image;
 * Wi-Fi/camera/sensor groups must have different banks and distinct slots.
 * Legacy single-Wi-Fi APIs retain their exact one-row/no-append behavior. */
int elden_smmu_boot_routes_reserve(const void *provider,uint64_t epoch,const EldenSmmuBootRoute *,unsigned count);
int elden_smmu_boot_routes_commit(const void *provider,uint64_t epoch,const EldenSmmuBootRoute *observed,unsigned count);
int elden_smmu_boot_routes_peek(const void *provider,uint64_t epoch,uint32_t offset,uint32_t baseline,uint32_t *expected);
int elden_smmu_boot_routes_poison(const void *provider,uint64_t epoch);
int elden_smmu_boot_routes_early(const void *provider,uint64_t epoch);
enum {EldenSmmuBootOpen,EldenSmmuBootPreparing,EldenSmmuBootReady,
      EldenSmmuBootSealedEmpty,EldenSmmuBootSealedReady,EldenSmmuBootPoisoned};
/* One early provider, before UFS/Data publication permits touch DMA startup.
 * Reserve AFTER real baseline/ownership preflight and BEFORE the first SMMU
 * write. The registry is bookkeeping, not MMIO/lease/table/fault-handler proof.
 * The provider must own its bank/tables and keep WLAN physically quiesced. */
int elden_smmu_boot_route_reserve(const void *provider,const EldenSmmuBootRoute *);
/* observed must contain actual post-program register reads; caller must also
 * verify the context/table/translation state, not copy the intended values.
 * Failed programming/readback must poison; no retry or late replacement. */
int elden_smmu_boot_route_commit(const void *provider,const EldenSmmuBootRoute *observed);
int elden_smmu_boot_route_poison(const void *provider);
/* Called before the first touch snapshot. Empty/ready seal permanently. An
 * in-progress provider refuses: startup ordering must ensure it is terminal.
 * The published mapping then stays unchanged, including through stopping,
 * until platform reset; no DMA/power claim follows from registry membership. */
int elden_smmu_boot_route_seal(void);
int elden_smmu_boot_route_expected(uint32_t offset,uint32_t baseline,uint32_t *expected);
unsigned elden_smmu_boot_route_state(void);
/* G9-01: Bounded dynamic Apps SMMU route registration for Iris VPU 3.5 (PianoVideo)
 * strictly restricted to high video bank [64..82] and high video slots [100..127]
 * with exact SIDs 0x1940/0x1947 (or invalid 0). Serialized against full touch
 * SMMU snapshot reads via atomic reader-writer lock. Slots 0..99 and banks 0..63
 * remain permanently immutable. */
void elden_smmu_route_read_lock(void);
void elden_smmu_route_read_unlock(void);
void elden_smmu_video_route_write_lock(void);
void elden_smmu_video_route_write_unlock(void);
int elden_smmu_video_route_set_bank(uint32_t bank,uint32_t cbar,uint32_t cba2r);
int elden_smmu_video_route_set_slot(unsigned idx,uint32_t slot,uint32_t smr,uint32_t s2cr);
/* G11-USB-COEX: Bounded dynamic Apps SMMU route registration for Apple USB xDCI
 * (eusb=apple) restricted to high bank [64..82] and SID 0x40 (or invalid 0).
 * Shares the atomic rwlock with touch snapshot reads and PianoVideo routes.
 * Zero effect when eusb=apple is disabled. */
void elden_smmu_usb_route_write_lock(void);
void elden_smmu_usb_route_write_unlock(void);
int elden_smmu_usb_route_set_bank(uint32_t bank,uint32_t cbar,uint32_t cba2r);
int elden_smmu_usb_route_set_slot(uint32_t slot,uint32_t smr,uint32_t s2cr);
#ifdef __cplusplus
}
#endif
