#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S30 (Goal 6 Enhanced: End Landscape 90-deg
Stretched Frame Glitch + Tier-1 Metal Fixes) on CiscoMac.

Net deltas on top of W51-S29 (all 100% A830/iPadOS-safe, fb_rotate=0 preserved,
zero second full-screen rotation, zero ROT90/stride guesswork):
  1. Tier 0 Fix 1 — Eliminate premature/missing rotation sync & dirty ordering:
     - `copyFromTexture:` & `_stagedTiledCopyFromTexture:`: remove premature top-of-method
       read-sync/write-mark before `_recordCommandAccesses:allowSplit:YES` and deferred
       CPU blit segment sealing; sync source (and partial dst) AFTER access recording (or
       BEFORE deferred CPU blit seal) and mark destination dirty ONLY AFTER actual write
       or deferred CPU blit enqueue succeeds.
     - `renderCommandEncoderWithDescriptor:` & `endEncoding`: remove premature resolve
       mark before `_recordCommandAccesses`; mark rotated color + MSAA resolve targets
       ONLY AFTER `nm_v2_batch_begin_render_pass_mrt_*` succeeds; flush dirty rotated
       textures in `endEncoding` AFTER `ssResolveCopies` complete.
     - `copyFromBuffer:toTexture:` (all 3 paths: GPU aligned, deferred CPU, staged GPU):
       read-sync partial rotated dst and mark rotated dst dirty after write succeeds.
     - `copyFromTexture:toBuffer:`: read-sync rotated src on both GPU and deferred CPU paths.
     - `replaceRegion:`: route rotated linear IOSurfaces through internal staged blit queue
       so CPU `replaceRegion:` updates rotate cleanly into `_rotPhysRes` and publish post-retire.
     - Compute `processCsTex`: mark writable (`tw != 0`) rotated IOSurfaces dirty so
       CoreAnimation/MPS blur compute shaders flush back to `_rotPhysRes`.
  2. Tier 0 Fix 2 — Generation-based `RotationState` on canonical root:
     - Scalar `_rotWriteGen`, `_rotEncodedGen`, `_rotCompletedGen`, `_rotProducerFence`,
       `_rotAllocId` on canonical `NMV2Texture` root; `_nmv2EnsureRotationReadSync:` skips
       clobbering when `_rotWriteGen > _rotCompletedGen`; `_nmv2FlushRotationDirtyTextures`
       preserves failed/deferred items in `_rotDirtyTextures` instead of clearing upfront.
  3. Tier 0 Fix 3 — Post-retire IOSurface seed publish & `commit` `hasRotOrShadow` fix:
     - Defer `IOSurfaceLock/Unlock` + `_rotLastSyncedSeed` + `_rotCompletedGen` update out
       of encode-time `_nmv2FlushRotationDirtyTextures` into `_nmv2FinalizeRotatedWritesAfterRetire:fence:`
       strictly AFTER `nm_v2_wait_fence` + `_finalizeShadowEntriesAfterRetire:` complete!
     - Fix `commit` `hasRotOrShadow` to check `_hasRotatedWrite || _rotFlushedInCb.count > 0`
       (since `_rotDirtyTextures` was already flushed one line above).
  4. Tier 0 Fix 4 — Minimal 4-point lightweight ring probe (`W51S30-ROT BIND/WRITE/DONE/ANOMALY`):
     - Rate-limited BIND/WRITE/DONE + immediate ANOMALY on flush failure or unflushed tail.
  5. G6-5 — `NMV2Texture::gpuHandle` returns `[self gpuResourceID]._impl` (Tier-2 handle, PR #80).
  6. G6-5/G6-6 — `sysmem_3d.cpp` emits computed `cl_arr_sys` (`GRAS_CL_ARRAY_SIZE`).
  7. G6-7 — Compact `<64B` `nm_v2_log_nil_tex` (`NIL %s fmt=%lu ...`) + `fourcc`/`plane` log
     on `iosurface_unsupported_fmt_or_dims` + compact 1-shot `GLIR init` probe for `mediaserverd`.
"""
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT27 = BASE / "_out_w51s27"
OUT29 = BASE / "_out_w51s29"
OUT = BASE / "_out_w51s30"
BAK = BASE / "_backup_w51s29"
OUT.mkdir(exist_ok=True)
BAK.mkdir(exist_ok=True)


def backup_once(p: pathlib.Path):
    dst = BAK / p.name
    if not dst.exists():
        shutil.copy2(p, dst)


def rep_once(path: pathlib.Path, old: str, new: str, label: str):
    txt = path.read_text("utf-8")
    if new in txt:
        print(f"[SKIP] already applied: {label}", flush=True)
        return
    cnt = txt.count(old)
    assert cnt == 1, f"{label}: expected 1 match in {path.name}, got {cnt}"
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"[OK] applied: {label}", flush=True)


sys_cpp = ROOT / "cpp/pm4-a740/src/sysmem_3d.cpp"
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

for p in (sys_cpp, mm):
    backup_once(p)

# ---------------------------------------------------------------------------
# 1. sysmem_3d.cpp (G6-5/G6-6): actually emit computed cl_arr_sys (GRAS_CL_ARRAY_SIZE)
# ---------------------------------------------------------------------------
rep_once(
    sys_cpp,
    """    st = writer.emit_reg32(vfd_rm_sys);
    if (st != NM_EMIT_OK) return st;
    st = writer.emit_reg32(buf_cntl);""",
    """    st = writer.emit_reg32(vfd_rm_sys);
    if (st != NM_EMIT_OK) return st;
    st = writer.emit_reg32(cl_arr_sys);
    if (st != NM_EMIT_OK) return st;
    st = writer.emit_reg32(buf_cntl);""",
    "sysmem_3d.cpp emit GRAS_CL_ARRAY_SIZE (cl_arr_sys)",
)

# ---------------------------------------------------------------------------
# 2. NMV2Texture & NMV2CommandBuffer RotationState fields (Fix 2 + Fix 3)
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """    // Wave 51-S2 landscape rotation shim state (rotation in {0,1,2,3}; >=4 rejected, 0 wait(0) stall).
    uint8_t _iosRotation;
    uint32_t _rotLastSyncedSeed;
    BOOL _rotSeedValid; // W51-S20
    BOOL _rotShadowDirty;
    NmV2ResourceInfo _rotPhysRes;
    uint32_t _rotPhysW;
    uint32_t _rotPhysH;
    uint32_t _rotPhysBpr;
}""",
    """    // Wave 51-S2 / W51-S30 landscape rotation shim state (rotation in {0,1,2,3}; >=4 rejected, 0 wait(0) stall).
    uint8_t _iosRotation;
    uint32_t _rotLastSyncedSeed;
    BOOL _rotSeedValid; // W51-S20
    BOOL _rotShadowDirty;
    uint64_t _rotWriteGen;       // W51-S30: monotonic logical-shadow write generation on canonical root
    uint64_t _rotEncodedGen;     // W51-S30: generation encoded into A2D inverse-rotate flush
    uint64_t _rotCompletedGen;   // W51-S30: generation retired on GPU & published to IOSurface seed
    uint64_t _rotProducerFence;  // W51-S30: last retired fence for _rotCompletedGen
    uint64_t _rotAllocId;        // W51-S30: unique rotated surface binding id for 4-point ring probe
    NmV2ResourceInfo _rotPhysRes;
    uint32_t _rotPhysW;
    uint32_t _rotPhysH;
    uint32_t _rotPhysBpr;
}""",
    "MM NMV2Texture generation-based RotationState ivars",
)

rep_once(
    mm,
    """    NSMutableArray<NMV2Texture *> *_rotDirtyTextures;
    BOOL _hasRotatedWrite; // W51-S20""",
    """    NSMutableArray<NMV2Texture *> *_rotDirtyTextures;
    NSMutableArray<NMV2Texture *> *_rotFlushedInCb; // W51-S30: flushed in this CB, publish seed post-retire
    BOOL _hasRotatedWrite; // W51-S20""",
    "MM NMV2CommandBuffer _rotFlushedInCb ivar",
)

# ---------------------------------------------------------------------------
# 3. G6-5: NMV2Texture::gpuHandle -> [self gpuResourceID]._impl (Tier-2 handle)
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """- (uint64_t)gpuHandle {
    NMV2_LOCK_RAW(_purgeLock) { return _backingPurged ? 0ULL : _res.gpu_va; }
}""",
    """- (uint64_t)gpuHandle {
    return [self gpuResourceID]._impl;
}""",
    "MM NMV2Texture::gpuHandle Tier-2 indirect handle (G6-5)",
)

# ---------------------------------------------------------------------------
# 4. NMV2Texture canonical rotation methods + replaceRegion: rotated route
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """- (void)_nmv2MarkRotationShadowDirty {
    if (_iosRotation != 0u) {
        _rotShadowDirty = YES;
    }
}""",
    """- (void)_nmv2MarkRotationShadowDirty {
    if (_iosRotation != 0u) {
        _rotWriteGen += 1ULL;
        _rotShadowDirty = YES;
    }
}""",
    "MM NMV2Texture::_nmv2MarkRotationShadowDirty advances _rotWriteGen",
)

rep_once(
    mm,
    """    if (_layout == NM_LAYOUT_TILED_6_3) {
        BOOL purged = NO;""",
    """    if (_layout == NM_LAYOUT_TILED_6_3 || (_iosRotation != 0u && _rotPhysRes.token_id != 0)) {
        BOOL purged = NO;""",
    "MM replaceRegion routes rotated linear IOSurfaces through staged blit queue",
)

# ---------------------------------------------------------------------------
# 5. Rotation read-sync, write-mark, flush, and post-retire publish (Fix 2+3+4)
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """- (void)_nmv2EnsureRotationReadSync:(NMV2Texture *)tex {
    if (!tex || !_batch || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0 || tex->_res.token_id == 0) return;
    // W51-S29: canonicalize rotation seed/dirty tracking on root texture so sRGB/format views
    // sharing the same rotated shadow BO never overwrite freshly rendered shadow pixels!
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    if (canon->_rotShadowDirty) return;
    if (![canon _nmv2NeedsRotationReadSync]) return;
    if (canon->_iosurfaceShadowRoot) {
        std::vector<NMV2CmdPhysAccess> rotAcc;
        nm_v2_append_texture_accesses(rotAcc, canon, NO);
        if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) return;
    }
    const uint32_t fwdRot = (canon->_iosRotation == 1u) ? 3u : (canon->_iosRotation == 3u) ? 1u : 2u;
    const uint32_t wRot = canon->_rotPhysW | ((fwdRot & 3u) << 30);
    const int32_t rc = nm_v2_batch_blit_copy_texture(
        _batch,
        canon->_rotPhysRes.token_id, canon->_rotPhysRes.token_generation,
        canon->_rotPhysRes.token_kind, canon->_rotPhysRes.token_flags,
        canon->_res.token_id, canon->_res.token_generation,
        canon->_res.token_kind, canon->_res.token_flags,
        wRot, canon->_rotPhysH);
    if (rc == NM_V2_OK) {
        [canon _nmv2MarkRotationSeedSynced];
        if (tex != canon) {
            tex->_rotLastSyncedSeed = canon->_rotLastSyncedSeed;
            tex->_rotSeedValid = canon->_rotSeedValid;
        }
        [_retainedObjects addObject:canon];
        _hasGpuCommands = YES;
    }
}
- (void)_nmv2MarkRotationWriteTarget:(NMV2Texture *)tex {
    // W51-S20/S27: always mark _hasRotatedWrite & sync-retire rotated writes on canonical root
    if (!tex || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0) return;
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    _hasRotatedWrite = YES;
    [canon _nmv2MarkRotationShadowDirty];
    if (!_rotDirtyTextures) _rotDirtyTextures = [[NSMutableArray alloc] init];
    if (![_rotDirtyTextures containsObject:canon]) {
        [_rotDirtyTextures addObject:canon];
    }
}
- (void)_nmv2FlushRotationDirtyTextures {
    if (!_batch || !_rotDirtyTextures || _rotDirtyTextures.count == 0) return;
    NSArray<NMV2Texture *> *dirty = [_rotDirtyTextures copy];
    [_rotDirtyTextures removeAllObjects];
    for (NMV2Texture *tex in dirty) {
        if (!tex || !tex->_rotShadowDirty || tex->_iosRotation == 0u ||
            tex->_rotPhysRes.token_id == 0 || tex->_res.token_id == 0) continue;
        // W51-S15c: H10 silicon proved Adreno A2D rotate matches _iosRotation sign directly.
        const uint32_t invRot = (uint32_t)(tex->_iosRotation & 3u);
        const uint32_t logW = (uint32_t)(tex->_desc ? tex->_desc.width : 0);
        const uint32_t logH = (uint32_t)(tex->_desc ? tex->_desc.height : 0);
        if (logW == 0 || logH == 0) continue;
        if (tex->_iosurfaceShadowRoot) {
            std::vector<NMV2CmdPhysAccess> rotAcc;
            nm_v2_append_texture_accesses(rotAcc, tex, YES);
            if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) continue;
        }
        const uint32_t wRot = logW | ((invRot & 3u) << 30);
        const int32_t rc = nm_v2_batch_blit_copy_texture(
            _batch,
            tex->_res.token_id, tex->_res.token_generation,
            tex->_res.token_kind, tex->_res.token_flags,
            tex->_rotPhysRes.token_id, tex->_rotPhysRes.token_generation,
            tex->_rotPhysRes.token_kind, tex->_rotPhysRes.token_flags,
            wRot, logH);
        static std::atomic<uint32_t> sRotFlushLog{0u};
        if (sRotFlushLog.fetch_add(1u, std::memory_order_relaxed) < 4u) {
            nm_v2_oslog_err("W51S15-ROT flush r=%u inv=%u %ux%u rc=%d",
                            (unsigned)tex->_iosRotation, (unsigned)invRot, logW, logH, (int)rc);
        }
        if (rc == NM_V2_OK) {
            tex->_rotShadowDirty = NO;
            if (tex->_iosurface) {
                IOSurfaceLock(tex->_iosurface, 0, nullptr);
                IOSurfaceUnlock(tex->_iosurface, 0, nullptr);
                tex->_rotLastSyncedSeed = IOSurfaceGetSeed(tex->_iosurface);
                tex->_rotSeedValid = YES; // W51-S20-FLUSH
            }
            [_retainedObjects addObject:tex];
            _hasGpuCommands = YES;
        }
    }
}""",
    """- (void)_nmv2EnsureRotationReadSync:(NMV2Texture *)tex {
    if (!tex || !_batch || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0 || tex->_res.token_id == 0) return;
    // W51-S30: canonicalize rotation generation & seed tracking on root texture.
    // Never overwrite logical shadow BO while any logical write is still pending flush or GPU retire!
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    if (canon->_rotWriteGen > canon->_rotCompletedGen || canon->_rotShadowDirty) return;
    if (![canon _nmv2NeedsRotationReadSync]) return;
    if (canon->_iosurfaceShadowRoot) {
        std::vector<NMV2CmdPhysAccess> rotAcc;
        nm_v2_append_texture_accesses(rotAcc, canon, NO);
        if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) return;
    }
    const uint32_t fwdRot = (canon->_iosRotation == 1u) ? 3u : (canon->_iosRotation == 3u) ? 1u : 2u;
    const uint32_t wRot = canon->_rotPhysW | ((fwdRot & 3u) << 30);
    const int32_t rc = nm_v2_batch_blit_copy_texture(
        _batch,
        canon->_rotPhysRes.token_id, canon->_rotPhysRes.token_generation,
        canon->_rotPhysRes.token_kind, canon->_rotPhysRes.token_flags,
        canon->_res.token_id, canon->_res.token_generation,
        canon->_res.token_kind, canon->_res.token_flags,
        wRot, canon->_rotPhysH);
    if (rc == NM_V2_OK) {
        [canon _nmv2MarkRotationSeedSynced];
        if (tex != canon) {
            tex->_rotLastSyncedSeed = canon->_rotLastSyncedSeed;
            tex->_rotSeedValid = canon->_rotSeedValid;
        }
        [_retainedObjects addObject:canon];
        _hasGpuCommands = YES;
    } else {
        nm_v2_oslog_err("W51S30-ROT ANOMALY readsync sid=%u r=%u rc=%d",
                        canon->_iosurface ? (unsigned)IOSurfaceGetID(canon->_iosurface) : 0u,
                        (unsigned)canon->_iosRotation, (int)rc);
    }
}
- (void)_nmv2MarkRotationWriteTarget:(NMV2Texture *)tex {
    // W51-S30: advance canonical write generation & queue flush strictly AFTER write succeeds.
    if (!tex || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0) return;
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    _hasRotatedWrite = YES;
    [canon _nmv2MarkRotationShadowDirty];
    if (!_rotDirtyTextures) _rotDirtyTextures = [[NSMutableArray alloc] init];
    if (![_rotDirtyTextures containsObject:canon]) {
        [_rotDirtyTextures addObject:canon];
    }
    static std::atomic<uint32_t> sRotWriteLog{0u};
    if (sRotWriteLog.fetch_add(1u, std::memory_order_relaxed) < 8u) {
        nm_v2_oslog_err("W51S30-ROT WRITE sid=%u r=%u w=%llu e=%llu c=%llu",
                        canon->_iosurface ? (unsigned)IOSurfaceGetID(canon->_iosurface) : 0u,
                        (unsigned)canon->_iosRotation,
                        (unsigned long long)canon->_rotWriteGen,
                        (unsigned long long)canon->_rotEncodedGen,
                        (unsigned long long)canon->_rotCompletedGen);
    }
}
- (void)_nmv2FlushRotationDirtyTextures {
    if (!_batch || !_rotDirtyTextures || _rotDirtyTextures.count == 0) return;
    NSArray<NMV2Texture *> *dirty = [_rotDirtyTextures copy];
    NSMutableArray<NMV2Texture *> *remaining = nil;
    for (NMV2Texture *tex in dirty) {
        if (!tex || tex->_iosRotation == 0u ||
            tex->_rotPhysRes.token_id == 0 || tex->_res.token_id == 0) continue;
        if (tex->_rotEncodedGen >= tex->_rotWriteGen) {
            tex->_rotShadowDirty = NO;
            continue;
        }
        // W51-S15c: H10 silicon proved Adreno A2D rotate matches _iosRotation sign directly.
        const uint32_t invRot = (uint32_t)(tex->_iosRotation & 3u);
        const uint32_t logW = (uint32_t)(tex->_desc ? tex->_desc.width : 0);
        const uint32_t logH = (uint32_t)(tex->_desc ? tex->_desc.height : 0);
        if (logW == 0 || logH == 0) continue;
        if (tex->_iosurfaceShadowRoot) {
            std::vector<NMV2CmdPhysAccess> rotAcc;
            nm_v2_append_texture_accesses(rotAcc, tex, YES);
            if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) {
                if (!remaining) remaining = [[NSMutableArray alloc] init];
                [remaining addObject:tex];
                nm_v2_oslog_err("W51S30-ROT ANOMALY flush_acc sid=%u r=%u w=%llu e=%llu",
                                tex->_iosurface ? (unsigned)IOSurfaceGetID(tex->_iosurface) : 0u,
                                (unsigned)tex->_iosRotation,
                                (unsigned long long)tex->_rotWriteGen,
                                (unsigned long long)tex->_rotEncodedGen);
                continue;
            }
        }
        const uint32_t wRot = logW | ((invRot & 3u) << 30);
        const int32_t rc = nm_v2_batch_blit_copy_texture(
            _batch,
            tex->_res.token_id, tex->_res.token_generation,
            tex->_res.token_kind, tex->_res.token_flags,
            tex->_rotPhysRes.token_id, tex->_rotPhysRes.token_generation,
            tex->_rotPhysRes.token_kind, tex->_rotPhysRes.token_flags,
            wRot, logH);
        static std::atomic<uint32_t> sRotFlushLog{0u};
        if (sRotFlushLog.fetch_add(1u, std::memory_order_relaxed) < 6u) {
            nm_v2_oslog_err("W51S30-ROT flush sid=%u r=%u inv=%u %ux%u rc=%d",
                            tex->_iosurface ? (unsigned)IOSurfaceGetID(tex->_iosurface) : 0u,
                            (unsigned)tex->_iosRotation, (unsigned)invRot, logW, logH, (int)rc);
        }
        if (rc == NM_V2_OK) {
            tex->_rotEncodedGen = tex->_rotWriteGen;
            tex->_rotShadowDirty = NO;
            if (!_rotFlushedInCb) _rotFlushedInCb = [[NSMutableArray alloc] init];
            if (![_rotFlushedInCb containsObject:tex]) {
                [_rotFlushedInCb addObject:tex];
            }
            [_retainedObjects addObject:tex];
            _hasGpuCommands = YES;
        } else {
            if (!remaining) remaining = [[NSMutableArray alloc] init];
            [remaining addObject:tex];
            nm_v2_oslog_err("W51S30-ROT ANOMALY flush_rc=%d sid=%u r=%u w=%llu",
                            (int)rc,
                            tex->_iosurface ? (unsigned)IOSurfaceGetID(tex->_iosurface) : 0u,
                            (unsigned)tex->_iosRotation,
                            (unsigned long long)tex->_rotWriteGen);
        }
    }
    if (remaining && remaining.count > 0) {
        _rotDirtyTextures = remaining;
    } else {
        [_rotDirtyTextures removeAllObjects];
    }
}
- (void)_nmv2FinalizeRotatedWritesAfterRetire:(BOOL)allRetired fence:(uint64_t)fence {
    NSArray<NMV2Texture *> *flushed = nil;
    NSUInteger unflushedCnt = 0;
    NMV2_LOCK(self) {
        if (_rotFlushedInCb && _rotFlushedInCb.count > 0) {
            flushed = [_rotFlushedInCb copy];
            [_rotFlushedInCb removeAllObjects];
        }
        unflushedCnt = _rotDirtyTextures ? _rotDirtyTextures.count : 0;
    }
    if (unflushedCnt > 0) {
        nm_v2_oslog_err("W51S30-ROT ANOMALY unflushed=%lu f=%llu ret=%d",
                        (unsigned long)unflushedCnt, (unsigned long long)fence, (int)allRetired);
    }
    if (!flushed || flushed.count == 0) return;
    if (!allRetired) {
        nm_v2_oslog_err("W51S30-ROT ANOMALY unretired n=%lu f=%llu",
                        (unsigned long)flushed.count, (unsigned long long)fence);
        return;
    }
    static std::atomic<uint32_t> sRotDoneLog{0u};
    for (NMV2Texture *tex in flushed) {
        if (!tex) continue;
        if (tex->_rotCompletedGen < tex->_rotEncodedGen) {
            tex->_rotCompletedGen = tex->_rotEncodedGen;
        }
        tex->_rotProducerFence = fence;
        uint32_t newSeed = 0u;
        if (tex->_iosurface) {
            IOSurfaceLock(tex->_iosurface, 0, nullptr);
            IOSurfaceUnlock(tex->_iosurface, 0, nullptr);
            newSeed = IOSurfaceGetSeed(tex->_iosurface);
            tex->_rotLastSyncedSeed = newSeed;
            tex->_rotSeedValid = YES;
        }
        if (sRotDoneLog.fetch_add(1u, std::memory_order_relaxed) < 8u) {
            nm_v2_oslog_err("W51S30-ROT DONE sid=%u r=%u c=%llu f=%llu sd=%u",
                            tex->_iosurface ? (unsigned)IOSurfaceGetID(tex->_iosurface) : 0u,
                            (unsigned)tex->_iosRotation,
                            (unsigned long long)tex->_rotCompletedGen,
                            (unsigned long long)fence, (unsigned)newSeed);
        }
    }
}""",
    "MM generation-based RotationState + post-retire seed publish + 4-point ring probe",
)

# ---------------------------------------------------------------------------
# 6. Post-retire hook in _executeCommitOnSubmitQueue & commit hasRotOrShadow fix
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """            tailReservationsHeld = NO;
        }
        NSArray<NMV2IoSurfaceShadowRoot *> *committedWrites = nil;""",
    """            tailReservationsHeld = NO;
        }
        if (_hasRotatedWrite || (_rotFlushedInCb && _rotFlushedInCb.count > 0) ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0)) {
            [self _nmv2FinalizeRotatedWritesAfterRetire:allRetired fence:submittedFence];
        }
        NSArray<NMV2IoSurfaceShadowRoot *> *committedWrites = nil;""",
    "MM post-retire rotated write finalization in _executeCommitOnSubmitQueue",
)

rep_once(
    mm,
    """        const BOOL hasRotOrShadow = (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);""",
    """        const BOOL hasRotOrShadow = _hasRotatedWrite ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_rotFlushedInCb && _rotFlushedInCb.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);""",
    "MM fix commit hasRotOrShadow after _nmv2FlushRotationDirtyTextures",
)

# ---------------------------------------------------------------------------
# 7. Fix 1a: renderCommandEncoderWithDescriptor: + endEncoding ssResolveCopies
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """                    if (rtex->_iosRotation != 0u) {
                        resolveColors[i].clear_value[0] = resolveColors[i].clear_value[1] = resolveColors[i].clear_value[2] = resolveColors[i].clear_value[3] = 0u;
                        [self _nmv2MarkRotationWriteTarget:rtex];
                    }""",
    """                    if (rtex->_iosRotation != 0u) {
                        resolveColors[i].clear_value[0] = resolveColors[i].clear_value[1] = resolveColors[i].clear_value[2] = resolveColors[i].clear_value[3] = 0u;
                    }""",
    "MM remove premature resolve mark before _recordCommandAccesses",
)

rep_once(
    mm,
    """    for (NSUInteger i = 0; i < 8; ++i) {
        NMV2Texture *ct = colorTextures[i];
        if (ct && ct->_iosRotation != 0u && ct->_rotPhysRes.token_id != 0) {
            if (rp.colors[i].load_action == NM_LOAD_ACTION_LOAD) {
                [self _nmv2EnsureRotationReadSync:ct];
            }
            if (rp.colors[i].store_action != NM_STORE_ACTION_DONT_CARE) {
                [self _nmv2MarkRotationWriteTarget:ct];
            }
        }
    }

    const int32_t rc = (hasVisDesc || hasSepStencil)
        ? nm_v2_batch_begin_render_pass_mrt_full(
              _batch, &rp, resolveMask ? resolveColors : nullptr, resolveMask,
              hasSepStencil ? &sepStencilAtt : nullptr, renderArrayLen,
              hasVisDesc ? &visDesc : nullptr)
        : nm_v2_batch_begin_render_pass_mrt_ex(
              _batch, &rp, resolveMask ? resolveColors : nullptr, resolveMask, renderArrayLen);
    if (rc != NM_V2_OK) {
        nm_v2_oslog_err("begin_render_pass_mrt_ex failed rc=%d %ux%u colors=%u ds=%u mode=%u arr=%u",
                        rc, rp.render_width, rp.render_height, rp.color_count,
                        rp.has_depth_stencil, rp.render_mode, renderArrayLen);
        nm_v2_diag_logf("begin_render_pass_mrt_ex failed rc=%d %ux%u colors=%u ds=%u mode=%u arr=%u",
                        rc, rp.render_width, rp.render_height, rp.color_count,
                        rp.has_depth_stencil, rp.render_mode, renderArrayLen);
        NMV2_LOCK(self) {
            _error = nm_make_error(rc, @"nm_v2_batch_begin_render_pass_mrt_ex failed");
        }
        return nil;
    }""",
    """    for (NSUInteger i = 0; i < 8; ++i) {
        NMV2Texture *ct = colorTextures[i];
        if (ct && ct->_iosRotation != 0u && ct->_rotPhysRes.token_id != 0) {
            if (rp.colors[i].load_action == NM_LOAD_ACTION_LOAD) {
                [self _nmv2EnsureRotationReadSync:ct];
            }
        }
    }

    const int32_t rc = (hasVisDesc || hasSepStencil)
        ? nm_v2_batch_begin_render_pass_mrt_full(
              _batch, &rp, resolveMask ? resolveColors : nullptr, resolveMask,
              hasSepStencil ? &sepStencilAtt : nullptr, renderArrayLen,
              hasVisDesc ? &visDesc : nullptr)
        : nm_v2_batch_begin_render_pass_mrt_ex(
              _batch, &rp, resolveMask ? resolveColors : nullptr, resolveMask, renderArrayLen);
    if (rc != NM_V2_OK) {
        nm_v2_oslog_err("begin_render_pass_mrt_ex failed rc=%d %ux%u colors=%u ds=%u mode=%u arr=%u",
                        rc, rp.render_width, rp.render_height, rp.color_count,
                        rp.has_depth_stencil, rp.render_mode, renderArrayLen);
        nm_v2_diag_logf("begin_render_pass_mrt_ex failed rc=%d %ux%u colors=%u ds=%u mode=%u arr=%u",
                        rc, rp.render_width, rp.render_height, rp.color_count,
                        rp.has_depth_stencil, rp.render_mode, renderArrayLen);
        NMV2_LOCK(self) {
            _error = nm_make_error(rc, @"nm_v2_batch_begin_render_pass_mrt_ex failed");
        }
        return nil;
    }
    for (NSUInteger i = 0; i < 8; ++i) {
        NMV2Texture *ct = colorTextures[i];
        if (ct && ct->_iosRotation != 0u && ct->_rotPhysRes.token_id != 0 &&
            rp.colors[i].store_action != NM_STORE_ACTION_DONT_CARE) {
            [self _nmv2MarkRotationWriteTarget:ct];
        }
        NMV2Texture *rt = resolveTextures[i];
        if (rt && (resolveMask & (1u << (uint32_t)i)) != 0u &&
            rt->_iosRotation != 0u && rt->_rotPhysRes.token_id != 0) {
            [self _nmv2MarkRotationWriteTarget:rt];
        }
    }""",
    "MM mark rotated color + resolve targets strictly AFTER begin_render_pass succeeds",
)

rep_once(
    mm,
    """    if (_cmdBuf) {
        _cmdBuf->_inRenderPass = NO;
        [_cmdBuf _nmv2FlushRotationDirtyTextures]; // W51-S20-ENDRP
    }""",
    """    if (_cmdBuf) {
        _cmdBuf->_inRenderPass = NO;
    }""",
    "MM defer endEncoding rotation flush until after ssResolveCopies",
)

rep_once(
    mm,
    """            if (blit) {
                [blit endEncoding];
            }
        }
    }
}

- (void)_resetSubEncoderState {""",
    """            if (blit) {
                [blit endEncoding];
            }
        }
    }
    if (_cmdBuf) {
        [_cmdBuf _nmv2FlushRotationDirtyTextures]; // W51-S30-ENDRP (after ssResolveCopies)
    }
}

- (void)_resetSubEncoderState {""",
    "MM flush rotation dirty textures in endEncoding after ssResolveCopies",
)

# ---------------------------------------------------------------------------
# 8. Fix 1b: _stagedTiledCopyFromTexture + copyFromTexture (all 5 branches!)
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """    {
        std::vector<NMV2CmdPhysAccess> acc;
        nm_v2_append_texture_accesses(acc, s, NO);
        nm_v2_append_texture_accesses(acc, d, YES);
        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return YES;
    }
    [_cmdBuf->_retainedObjects addObject:s];
    [_cmdBuf->_retainedObjects addObject:d];
    [_cmdBuf->_retainedObjects addObject:stage];
    int32_t rc = nm_v2_batch_blit_copy_texture_to_buffer(
        _cmdBuf->_batch,
        s->_res.token_id, s->_res.token_generation, s->_res.token_kind, s->_res.token_flags,
        srcOff, (uint32_t)sw, (uint32_t)sh, (uint32_t)srcPitch,
        (uint32_t)sourceOrigin.x, (uint32_t)sourceOrigin.y,
        (uint32_t)sourceSize.width, (uint32_t)sourceSize.height,
        stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
        0ULL, (uint32_t)stagePitch);
    if (rc == NM_V2_OK) {
        rc = nm_v2_batch_blit_copy_buffer_to_texture(
            _cmdBuf->_batch,
            stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
            0ULL, (uint32_t)stagePitch,
            d->_res.token_id, d->_res.token_generation, d->_res.token_kind, d->_res.token_flags,
            dstOff, (uint32_t)dw, (uint32_t)dh, (uint32_t)dstPitch,
            (uint32_t)destinationOrigin.x, (uint32_t)destinationOrigin.y,
            (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
    }
    if (rc != NM_V2_OK) {
        NMV2_LOCK(_cmdBuf) { _cmdBuf->_error = nm_make_error(rc, @"staged tiled copyFromTexture blit failed"); }
        return YES;
    }
    _cmdBuf->_hasGpuCommands = YES;
    return YES;""",
    """    {
        std::vector<NMV2CmdPhysAccess> acc;
        nm_v2_append_texture_accesses(acc, s, NO);
        nm_v2_append_texture_accesses(acc, d, YES);
        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return YES;
    }
    if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
    const BOOL isPartialDst = !(destinationSlice == 0 && destinationLevel == 0 &&
                                destinationOrigin.x == 0 && destinationOrigin.y == 0 &&
                                sourceSize.width == dw && sourceSize.height == dh);
    if (d->_iosRotation != 0u && isPartialDst) [_cmdBuf _nmv2EnsureRotationReadSync:d];
    [_cmdBuf->_retainedObjects addObject:s];
    [_cmdBuf->_retainedObjects addObject:d];
    [_cmdBuf->_retainedObjects addObject:stage];
    int32_t rc = nm_v2_batch_blit_copy_texture_to_buffer(
        _cmdBuf->_batch,
        s->_res.token_id, s->_res.token_generation, s->_res.token_kind, s->_res.token_flags,
        srcOff, (uint32_t)sw, (uint32_t)sh, (uint32_t)srcPitch,
        (uint32_t)sourceOrigin.x, (uint32_t)sourceOrigin.y,
        (uint32_t)sourceSize.width, (uint32_t)sourceSize.height,
        stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
        0ULL, (uint32_t)stagePitch);
    if (rc == NM_V2_OK) {
        rc = nm_v2_batch_blit_copy_buffer_to_texture(
            _cmdBuf->_batch,
            stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
            0ULL, (uint32_t)stagePitch,
            d->_res.token_id, d->_res.token_generation, d->_res.token_kind, d->_res.token_flags,
            dstOff, (uint32_t)dw, (uint32_t)dh, (uint32_t)dstPitch,
            (uint32_t)destinationOrigin.x, (uint32_t)destinationOrigin.y,
            (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
    }
    if (rc != NM_V2_OK) {
        NMV2_LOCK(_cmdBuf) { _cmdBuf->_error = nm_make_error(rc, @"staged tiled copyFromTexture blit failed"); }
        return YES;
    }
    _cmdBuf->_hasGpuCommands = YES;
    if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
    return YES;""",
    "MM _stagedTiledCopyFromTexture ordered rotation sync + post-write mark",
)

rep_once(
    mm,
    """    NMV2Texture *s = (NMV2Texture *)sourceTexture;
    NMV2Texture *d = (NMV2Texture *)destinationTexture;
    if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
    if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
    if (d->_isImmutableGpuRo) {""",
    """    NMV2Texture *s = (NMV2Texture *)sourceTexture;
    NMV2Texture *d = (NMV2Texture *)destinationTexture;
    const BOOL isPartialDstRot =
        !(destinationSlice == 0 && destinationLevel == 0 &&
          destinationOrigin.x == 0 && destinationOrigin.y == 0 && destinationOrigin.z == 0 &&
          sourceSize.depth == 1 &&
          sourceSize.width == d->_desc.width && sourceSize.height == d->_desc.height);
    if (d->_isImmutableGpuRo) {""",
    "MM copyFromTexture remove premature top-of-method rotation sync/mark",
)

rep_once(
    mm,
    """            if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
            [_cmdBuf->_retainedObjects addObject:s];
            [_cmdBuf->_retainedObjects addObject:d];
            const int32_t crc = nm_v2_batch_blit_copy_buffer(
                _cmdBuf->_batch, s->_res.token_id, s->_res.token_generation,
                s->_res.token_kind, s->_res.token_flags, sOff,
                d->_res.token_id, d->_res.token_generation,
                d->_res.token_kind, d->_res.token_flags, dOff,
                sliceBytes);
            if (crc != NM_V2_OK) {
                NMV2_LOCK(_cmdBuf) {
                    _cmdBuf->_error = nm_make_error(crc, @"nm_v2_batch_blit_copy_buffer (MSAA/DS texture) failed");
                }
                return;
            }
            _cmdBuf->_hasGpuCommands = YES;
            return;""",
    """            if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
            if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
            if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];
            [_cmdBuf->_retainedObjects addObject:s];
            [_cmdBuf->_retainedObjects addObject:d];
            const int32_t crc = nm_v2_batch_blit_copy_buffer(
                _cmdBuf->_batch, s->_res.token_id, s->_res.token_generation,
                s->_res.token_kind, s->_res.token_flags, sOff,
                d->_res.token_id, d->_res.token_generation,
                d->_res.token_kind, d->_res.token_flags, dOff,
                sliceBytes);
            if (crc != NM_V2_OK) {
                NMV2_LOCK(_cmdBuf) {
                    _cmdBuf->_error = nm_make_error(crc, @"nm_v2_batch_blit_copy_buffer (MSAA/DS texture) failed");
                }
                return;
            }
            _cmdBuf->_hasGpuCommands = YES;
            if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
            return;""",
    "MM copyFromTexture MSAA/DS branch ordered rotation sync + post-write mark",
)

rep_once(
    mm,
    """        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
        [_cmdBuf->_retainedObjects addObject:s];
        [_cmdBuf->_retainedObjects addObject:d];
        const int32_t crc = nm_v2_batch_blit_copy_texture(
            _cmdBuf->_batch, s->_res.token_id, s->_res.token_generation,
            s->_res.token_kind, s->_res.token_flags,
            d->_res.token_id, d->_res.token_generation,
            d->_res.token_kind, d->_res.token_flags,
            (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
        if (crc != NM_V2_OK) {
            NMV2_LOCK(_cmdBuf) {
                _cmdBuf->_error = nm_make_error(crc, @"nm_v2_batch_blit_copy_texture failed");
            }
            return;
        }
        _cmdBuf->_hasGpuCommands = YES;
        return;""",
    """        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
        if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
        [_cmdBuf->_retainedObjects addObject:s];
        [_cmdBuf->_retainedObjects addObject:d];
        const int32_t crc = nm_v2_batch_blit_copy_texture(
            _cmdBuf->_batch, s->_res.token_id, s->_res.token_generation,
            s->_res.token_kind, s->_res.token_flags,
            d->_res.token_id, d->_res.token_generation,
            d->_res.token_kind, d->_res.token_flags,
            (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
        if (crc != NM_V2_OK) {
            NMV2_LOCK(_cmdBuf) {
                _cmdBuf->_error = nm_make_error(crc, @"nm_v2_batch_blit_copy_texture failed");
            }
            return;
        }
        _cmdBuf->_hasGpuCommands = YES;
        if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
        return;""",
    "MM copyFromTexture full-level0 A2D branch ordered rotation sync + post-write mark",
)

rep_once(
    mm,
    """        {
            std::vector<NMV2CmdPhysAccess> sAcc;
            nm_v2_append_texture_accesses(sAcc, s, NO);
            if (![_cmdBuf _recordCommandAccesses:sAcc allowSplit:YES outDidSplit:nullptr]) return;
        }
        [_cmdBuf->_retainedObjects addObject:s];
        [_cmdBuf->_retainedObjects addObject:d];
        [_cmdBuf->_retainedObjects addObject:stage];
        const int32_t rc = nm_v2_batch_blit_copy_texture_to_buffer(
            _cmdBuf->_batch,
            s->_res.token_id, s->_res.token_generation, s->_res.token_kind, s->_res.token_flags,
            srcSliceOff, (uint32_t)sw, (uint32_t)sh, (uint32_t)s->_bytesPerRow,
            (uint32_t)sourceOrigin.x, (uint32_t)sourceOrigin.y,
            (uint32_t)sourceSize.width, (uint32_t)sourceSize.height,
            stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
            0ULL, (uint32_t)stagePitch);""",
    """        {
            std::vector<NMV2CmdPhysAccess> sAcc;
            nm_v2_append_texture_accesses(sAcc, s, NO);
            if (![_cmdBuf _recordCommandAccesses:sAcc allowSplit:YES outDidSplit:nullptr]) return;
        }
        if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
        if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];
        [_cmdBuf->_retainedObjects addObject:s];
        [_cmdBuf->_retainedObjects addObject:d];
        [_cmdBuf->_retainedObjects addObject:stage];
        const int32_t rc = nm_v2_batch_blit_copy_texture_to_buffer(
            _cmdBuf->_batch,
            s->_res.token_id, s->_res.token_generation, s->_res.token_kind, s->_res.token_flags,
            srcSliceOff, (uint32_t)sw, (uint32_t)sh, (uint32_t)s->_bytesPerRow,
            (uint32_t)sourceOrigin.x, (uint32_t)sourceOrigin.y,
            (uint32_t)sourceSize.width, (uint32_t)sourceSize.height,
            stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
            0ULL, (uint32_t)stagePitch);""",
    "MM copyFromTexture tiled->RO detile branch read-sync",
)

rep_once(
    mm,
    """            [st _endDirectCpuCacheScope:cpuScope writeRanges:dstRanges writeExtraTokens:dstTokens];
            return YES;
        }];
        return;
    }

    // D2-P0.5b:""",
    """            [st _endDirectCpuCacheScope:cpuScope writeRanges:dstRanges writeExtraTokens:dstTokens];
            return YES;
        }];
        if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
        return;
    }

    // D2-P0.5b:""",
    "MM copyFromTexture tiled->RO deferred CPU blit post-enqueue dirty mark",
)

rep_once(
    mm,
    """                if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
                [_cmdBuf->_retainedObjects addObject:s];
                [_cmdBuf->_retainedObjects addObject:d];
                [_cmdBuf->_retainedObjects addObject:stage];
                const int32_t rc1 = nm_v2_batch_blit_copy_texture_to_buffer(
                    _cmdBuf->_batch,
                    s->_res.token_id, s->_res.token_generation, s->_res.token_kind, s->_res.token_flags,
                    srcOff, (uint32_t)sw, (uint32_t)sh, (uint32_t)sPitch,
                    (uint32_t)sourceOrigin.x, (uint32_t)sourceOrigin.y,
                    (uint32_t)sourceSize.width, (uint32_t)sourceSize.height,
                    stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
                    0ULL, (uint32_t)stagePitch);
                if (rc1 == NM_V2_OK) {
                    const int32_t rc2 = nm_v2_batch_blit_copy_buffer_to_texture(
                        _cmdBuf->_batch,
                        stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
                        0ULL, (uint32_t)stagePitch,
                        d->_res.token_id, d->_res.token_generation, d->_res.token_kind, d->_res.token_flags,
                        dstOff, (uint32_t)dw, (uint32_t)dh, (uint32_t)dPitch,
                        (uint32_t)destinationOrigin.x, (uint32_t)destinationOrigin.y,
                        (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
                    if (rc2 == NM_V2_OK) {
                        _cmdBuf->_hasGpuCommands = YES;
                        return;
                    }
                }""",
    """                if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
                if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
                if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];
                [_cmdBuf->_retainedObjects addObject:s];
                [_cmdBuf->_retainedObjects addObject:d];
                [_cmdBuf->_retainedObjects addObject:stage];
                const int32_t rc1 = nm_v2_batch_blit_copy_texture_to_buffer(
                    _cmdBuf->_batch,
                    s->_res.token_id, s->_res.token_generation, s->_res.token_kind, s->_res.token_flags,
                    srcOff, (uint32_t)sw, (uint32_t)sh, (uint32_t)sPitch,
                    (uint32_t)sourceOrigin.x, (uint32_t)sourceOrigin.y,
                    (uint32_t)sourceSize.width, (uint32_t)sourceSize.height,
                    stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
                    0ULL, (uint32_t)stagePitch);
                if (rc1 == NM_V2_OK) {
                    const int32_t rc2 = nm_v2_batch_blit_copy_buffer_to_texture(
                        _cmdBuf->_batch,
                        stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
                        0ULL, (uint32_t)stagePitch,
                        d->_res.token_id, d->_res.token_generation, d->_res.token_kind, d->_res.token_flags,
                        dstOff, (uint32_t)dw, (uint32_t)dh, (uint32_t)dPitch,
                        (uint32_t)destinationOrigin.x, (uint32_t)destinationOrigin.y,
                        (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
                    if (rc2 == NM_V2_OK) {
                        _cmdBuf->_hasGpuCommands = YES;
                        if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
                        return;
                    }
                }""",
    "MM copyFromTexture 2-step staged branch ordered rotation sync + post-write mark",
)

rep_once(
    mm,
    """    NSMutableArray<NMV2IoSurfaceShadowRoot *> *writeShadows =
        nm_v2_collect_cpu_blit_shadow_roots_one(d);
    [_cmdBuf _appendDeferredCpuBlitToRootToken:nm_v2_texture_root_token(d)""",
    """    NSMutableArray<NMV2IoSurfaceShadowRoot *> *writeShadows =
        nm_v2_collect_cpu_blit_shadow_roots_one(d);
    if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
    if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];
    const BOOL deferredCpuOk = [_cmdBuf _appendDeferredCpuBlitToRootToken:nm_v2_texture_root_token(d)""",
    "MM copyFromTexture deferred CPU blit pre-seal read-sync",
)

rep_once(
    mm,
    """        [st _endDirectCpuCacheScope:cpuScope writeRanges:dstRanges writeExtraTokens:dstTokens];
        return YES;
    }];
}
- (void)copyFromBuffer:(id<MTLBuffer>)sourceBuffer""",
    """        [st _endDirectCpuCacheScope:cpuScope writeRanges:dstRanges writeExtraTokens:dstTokens];
        return YES;
    }];
    if (deferredCpuOk && d->_iosRotation != 0u) {
        [_cmdBuf _nmv2MarkRotationWriteTarget:d];
    }
}
- (void)copyFromBuffer:(id<MTLBuffer>)sourceBuffer""",
    "MM copyFromTexture deferred CPU blit post-enqueue dirty mark",
)

# ---------------------------------------------------------------------------
# 9. Fix 1c: copyFromBuffer:toTexture: (all 3 paths) & copyFromTexture:toBuffer:
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """    if (allGpuAligned && !d->_gpuReadOnly) {
        // #510 P1 #2 / P2 #14: Use exact accessed buffer sub-range `[sourceOffset, totalSrcSpan)`
        // and record source + destination atomically in one `_recordCommandAccesses:` call!
        std::vector<NMV2CmdPhysAccess> acc;
        nm_v2_append_buffer_subrange_access(acc, s, (uint64_t)sourceOffset, totalSrcSpan, NO);
        nm_v2_append_texture_accesses(acc, d, YES);
        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;""",
    """    const BOOL isPartialDstRot =
        !(destinationSlice == 0 && destinationLevel == 0 &&
          destinationOrigin.x == 0 && destinationOrigin.y == 0 && destinationOrigin.z == 0 &&
          sourceSize.depth == 1 &&
          sourceSize.width == d->_desc.width && sourceSize.height == d->_desc.height);
    if (allGpuAligned && !d->_gpuReadOnly) {
        // #510 P1 #2 / P2 #14: Use exact accessed buffer sub-range `[sourceOffset, totalSrcSpan)`
        // and record source + destination atomically in one `_recordCommandAccesses:` call!
        std::vector<NMV2CmdPhysAccess> acc;
        nm_v2_append_buffer_subrange_access(acc, s, (uint64_t)sourceOffset, totalSrcSpan, NO);
        nm_v2_append_texture_accesses(acc, d, YES);
        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
        if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];""",
    "MM copyFromBuffer:toTexture GPU-aligned partial-dst read-sync",
)

rep_once(
    mm,
    """            if (rc != NM_V2_OK) {
                NMV2_LOCK(_cmdBuf) {
                    _cmdBuf->_error = nm_make_error(rc, @"nm_v2_batch_blit_copy_buffer_to_texture failed");
                }
                return;
            }
        }
        _cmdBuf->_hasGpuCommands = YES;
        return;""",
    """            if (rc != NM_V2_OK) {
                NMV2_LOCK(_cmdBuf) {
                    _cmdBuf->_error = nm_make_error(rc, @"nm_v2_batch_blit_copy_buffer_to_texture failed");
                }
                return;
            }
        }
        _cmdBuf->_hasGpuCommands = YES;
        if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
        return;""",
    "MM copyFromBuffer:toTexture GPU-aligned post-write dirty mark",
)

rep_once(
    mm,
    """        NSMutableArray<NMV2IoSurfaceShadowRoot *> *writeShadows =
            nm_v2_collect_cpu_blit_shadow_roots_one(d);
        [_cmdBuf _appendDeferredCpuBlitToRootToken:nm_v2_texture_root_token(d)
                                       iosurfaceId:(d->_iosurface ? IOSurfaceGetID(d->_iosurface) : 0u)
                                      srcPhysRange:(hasSSubPr ? &sSubPr : nullptr)""",
    """        NSMutableArray<NMV2IoSurfaceShadowRoot *> *writeShadows =
            nm_v2_collect_cpu_blit_shadow_roots_one(d);
        if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];
        const BOOL deferredB2TOk = [_cmdBuf _appendDeferredCpuBlitToRootToken:nm_v2_texture_root_token(d)
                                       iosurfaceId:(d->_iosurface ? IOSurfaceGetID(d->_iosurface) : 0u)
                                      srcPhysRange:(hasSSubPr ? &sSubPr : nullptr)""",
    "MM copyFromBuffer:toTexture deferred CPU partial-dst read-sync",
)

rep_once(
    mm,
    """            [st _endDirectCpuCacheScope:cpuScope writeRanges:dstRanges writeExtraTokens:dstTokens];
            return YES;
        }];
        return;
    }

    // Unaligned upload into UBWC_4 / TILED_6_3 texture:""",
    """            [st _endDirectCpuCacheScope:cpuScope writeRanges:dstRanges writeExtraTokens:dstTokens];
            return YES;
        }];
        if (deferredB2TOk && d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];
        return;
    }

    // Unaligned upload into UBWC_4 / TILED_6_3 texture:""",
    "MM copyFromBuffer:toTexture deferred CPU post-enqueue dirty mark",
)

rep_once(
    mm,
    """    {
        std::vector<NMV2CmdPhysAccess> dAcc;
        nm_v2_append_texture_accesses(dAcc, d, YES);
        if (![_cmdBuf _recordCommandAccesses:dAcc allowSplit:YES outDidSplit:nullptr]) return;
    }
    const int32_t rc = nm_v2_batch_blit_copy_buffer_to_texture(
        _cmdBuf->_batch,
        stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
        0ULL, (uint32_t)stagePitch,
        d->_res.token_id, d->_res.token_generation, d->_res.token_kind, d->_res.token_flags,
        mipOff, (uint32_t)lw, (uint32_t)lh, (uint32_t)texPitch,
        (uint32_t)destinationOrigin.x, (uint32_t)destinationOrigin.y,
        (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
    if (rc != NM_V2_OK) {
        NMV2_LOCK(_cmdBuf) {
            _cmdBuf->_error = nm_make_error(rc, @"staged nm_v2_batch_blit_copy_buffer_to_texture failed");
        }
        return;
    }
    _cmdBuf->_hasGpuCommands = YES;""",
    """    {
        std::vector<NMV2CmdPhysAccess> dAcc;
        nm_v2_append_texture_accesses(dAcc, d, YES);
        if (![_cmdBuf _recordCommandAccesses:dAcc allowSplit:YES outDidSplit:nullptr]) return;
    }
    if (d->_iosRotation != 0u && isPartialDstRot) [_cmdBuf _nmv2EnsureRotationReadSync:d];
    const int32_t rc = nm_v2_batch_blit_copy_buffer_to_texture(
        _cmdBuf->_batch,
        stage->_res.token_id, stage->_res.token_generation, stage->_res.token_kind, stage->_res.token_flags,
        0ULL, (uint32_t)stagePitch,
        d->_res.token_id, d->_res.token_generation, d->_res.token_kind, d->_res.token_flags,
        mipOff, (uint32_t)lw, (uint32_t)lh, (uint32_t)texPitch,
        (uint32_t)destinationOrigin.x, (uint32_t)destinationOrigin.y,
        (uint32_t)sourceSize.width, (uint32_t)sourceSize.height);
    if (rc != NM_V2_OK) {
        NMV2_LOCK(_cmdBuf) {
            _cmdBuf->_error = nm_make_error(rc, @"staged nm_v2_batch_blit_copy_buffer_to_texture failed");
        }
        return;
    }
    _cmdBuf->_hasGpuCommands = YES;
    if (d->_iosRotation != 0u) [_cmdBuf _nmv2MarkRotationWriteTarget:d];""",
    "MM copyFromBuffer:toTexture staged path rotation sync + post-write mark",
)

rep_once(
    mm,
    """        std::vector<NMV2CmdPhysAccess> acc;
        nm_v2_append_texture_accesses(acc, s, NO);
        nm_v2_append_buffer_subrange_access(acc, d, (uint64_t)destinationOffset, totalDstSpan, YES);
        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
        for (NSUInteger z = 0; z < sourceSize.depth; ++z) {""",
    """        std::vector<NMV2CmdPhysAccess> acc;
        nm_v2_append_texture_accesses(acc, s, NO);
        nm_v2_append_buffer_subrange_access(acc, d, (uint64_t)destinationOffset, totalDstSpan, YES);
        if (![_cmdBuf _recordCommandAccesses:acc allowSplit:YES outDidSplit:nullptr]) return;
        if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
        for (NSUInteger z = 0; z < sourceSize.depth; ++z) {""",
    "MM copyFromTexture:toBuffer GPU-aligned rotated read-sync",
)

rep_once(
    mm,
    """        NSMutableArray<NMV2IoSurfaceShadowRoot *> *readShadows =
            nm_v2_collect_cpu_blit_shadow_roots_one(s);
        [_cmdBuf _appendDeferredCpuBlitToRootToken:nm_v2_buffer_root_token(d)""",
    """        NSMutableArray<NMV2IoSurfaceShadowRoot *> *readShadows =
            nm_v2_collect_cpu_blit_shadow_roots_one(s);
        if (s->_iosRotation != 0u) [_cmdBuf _nmv2EnsureRotationReadSync:s];
        [_cmdBuf _appendDeferredCpuBlitToRootToken:nm_v2_buffer_root_token(d)""",
    "MM copyFromTexture:toBuffer deferred CPU rotated read-sync",
)

# ---------------------------------------------------------------------------
# 10. Fix 1d: Compute writable rotated IOSurface dirty tracking (CoreAnimation blur!)
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """            const uint8_t tw = texWritable ? 1u : 0u;
            pushRef(tex->_res, tw);
            if (tex->_plane1Res.token_id != 0) pushRef(tex->_plane1Res, tw);
            return YES;""",
    """            const uint8_t tw = texWritable ? 1u : 0u;
            pushRef(tex->_res, tw);
            if (tex->_plane1Res.token_id != 0) pushRef(tex->_plane1Res, tw);
            if (tw != 0u && tex->_iosRotation != 0u && tex->_rotPhysRes.token_id != 0 && _cmdBuf) {
                [_cmdBuf _nmv2MarkRotationWriteTarget:tex]; // W51-S30-CSWRITE
            }
            return YES;""",
    "MM compute writable rotated texture marks rotation write target",
)

# ---------------------------------------------------------------------------
# 11. Fix 4: ROT_BIND probe + _rotAllocId on rotated IOSurface bind
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """        tex->_iosRotation = reqRot;
        tex->_rotLastSyncedSeed = 0u;
        tex->_rotShadowDirty = NO;
        nm_v2_init_swizzle_from_channels(desc.swizzle, tex->_swizzle);
        return tex;""",
    """        static std::atomic<uint64_t> sRotAllocSeq{0ULL};
        tex->_rotAllocId = sRotAllocSeq.fetch_add(1ULL, std::memory_order_relaxed) + 1ULL;
        tex->_iosRotation = reqRot;
        tex->_rotLastSyncedSeed = 0u;
        tex->_rotShadowDirty = NO;
        tex->_rotWriteGen = 0ULL;
        tex->_rotEncodedGen = 0ULL;
        tex->_rotCompletedGen = 0ULL;
        tex->_rotProducerFence = 0ULL;
        static std::atomic<uint32_t> sRotBindLog{0u};
        if (sRotBindLog.fetch_add(1u, std::memory_order_relaxed) < 8u) {
            nm_v2_oslog_err("W51S30-ROT BIND id=%llu sid=%u r=%u %ux%u->%ux%u sh=%u",
                            (unsigned long long)tex->_rotAllocId, (unsigned)surfId,
                            (unsigned)reqRot, (unsigned)desc.width, (unsigned)desc.height,
                            (unsigned)p0PhysReqW, (unsigned)p0PhysReqH, rotShadowRoot ? 1u : 0u);
        }
        nm_v2_init_swizzle_from_channels(desc.swizzle, tex->_swizzle);
        return tex;""",
    "MM rotated IOSurface BIND probe + generation state init",
)

# ---------------------------------------------------------------------------
# 12. G6-7: Compact <64B nil-tex / fourcc / GLIR init diagnostics for mediaserverd
# ---------------------------------------------------------------------------
rep_once(
    mm,
    """    nm_v2_oslog_err("%s -> nil (%s rc=%d mtlFmt=%lu nmFmt=%u type=%lu %lux%lu mips=%lu arr=%lu samp=%lu storage=%lu usage=0x%lx%s%s)",
                    method, reason, rc,
                    (unsigned long)(desc ? desc.pixelFormat : 0),
                    (unsigned)nmFmt,
                    (unsigned long)(desc ? desc.textureType : 0),
                    (unsigned long)(desc ? desc.width : 0),
                    (unsigned long)(desc ? desc.height : 0),
                    (unsigned long)(desc ? desc.mipmapLevelCount : 0),
                    (unsigned long)(desc ? desc.arrayLength : 0),
                    (unsigned long)(desc ? desc.sampleCount : 0),
                    (unsigned long)(desc ? desc.storageMode : 0),
                    (unsigned long)(desc ? desc.usage : 0),
                    detail[0] ? " detail=" : "",
                    detail);""",
    """    nm_v2_oslog_err("NIL %s f=%lu n=%u %lux%lu t=%lu m=%lu a=%lu rc=%d",
                    reason,
                    (unsigned long)(desc ? desc.pixelFormat : 0),
                    (unsigned)nmFmt,
                    (unsigned long)(desc ? desc.width : 0),
                    (unsigned long)(desc ? desc.height : 0),
                    (unsigned long)(desc ? desc.textureType : 0),
                    (unsigned long)(desc ? desc.mipmapLevelCount : 0),
                    (unsigned long)(desc ? desc.arrayLength : 0),
                    rc);""",
    "MM compact <64B nm_v2_log_nil_tex for ELDEN_GPU_PROBE",
)

rep_once(
    mm,
    """        nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "iosurface_unsupported_fmt_or_dims", desc, fmt, -1);""",
    """        nm_v2_oslog_err("NIL ios_fmt f=%lu 4cc=%08x p=%lu/%lu %lux%lu t=%lu",
                        (unsigned long)rawMtlFmt, (unsigned)surfFourCC,
                        (unsigned long)plane, (unsigned long)planeCount,
                        (unsigned long)desc.width, (unsigned long)desc.height,
                        (unsigned long)desc.textureType);
        nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "iosurface_unsupported_fmt_or_dims", desc, fmt, -1);""",
    "MM compact fourcc/plane diagnostic on iosurface_unsupported_fmt_or_dims",
)

rep_once(
    mm,
    """        nm_v2_diag_logf("GLIR codegen init ready=%d ver=%s llvm=%p gld=%p gldPR=%p glesLib=%p gles=%p",
                        (int)sApi.llvmReady, matchedVer.empty() ? "unversioned" : matchedVer.c_str(),
                        hLlvm, hGld, (void *)sApi.gldGenPR, hGles, (void *)sApi.glesGen);""",
    """        nm_v2_oslog_err("GLIR init rdy=%d v=%s lv=%d gd=%d gl=%d",
                        (int)sApi.llvmReady, matchedVer.empty() ? "none" : matchedVer.c_str(),
                        hLlvm ? 1 : 0, hGld ? 1 : 0, hGles ? 1 : 0);
        nm_v2_diag_logf("GLIR codegen init ready=%d ver=%s llvm=%p gld=%p gldPR=%p glesLib=%p gles=%p",
                        (int)sApi.llvmReady, matchedVer.empty() ? "unversioned" : matchedVer.c_str(),
                        hLlvm, hGld, (void *)sApi.gldGenPR, hGles, (void *)sApi.glesGen);""",
    "MM compact 1-shot GLIR init probe for mediaserverd",
)

# Tag version W51-S30
mtxt = mm.read_text("utf-8")
if "W51-S29" in mtxt:
    mm.write_text(mtxt.replace("W51-S29", "W51-S30"), encoding="utf-8")
    print("[OK] tagged W51-S30", flush=True)

# ---------------------------------------------------------------------------
# 13. Build arm64 iOS W51-S30.bundle
# ---------------------------------------------------------------------------
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 13a. Rebuild modified sysmem_3d.cpp.o -> libpm4_a740_arm64.a (inheriting S29 pm4_obj)
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
for o in (OUT29 / "pm4_obj").glob("*.o"):
    shutil.copyfile(o, pm4_obj_dir / o.name)

pm4_incs = [
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/src"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "schema/include"),
]
subprocess.run(
    [CLANGXX, *COMMON_FLAGS, "-std=c++20", *pm4_incs, "-c", str(sys_cpp), "-o", str(pm4_obj_dir / "sysmem_3d.cpp.o")],
    check=True,
)
print("[PASS] Compiled sysmem_3d.cpp.o", flush=True)

pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists():
    pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *map(str, sorted(pm4_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# 13b. Compile NativeAdrenoMetalV2.mm
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
air_lib = OUT27 / "libair_to_nir_arm64.a"
assert rust_lib.is_file() and air_lib.is_file()

mm_obj = OUT / "NativeAdrenoMetalV2_arm64.o"
subprocess.run([
    CLANGXX, *COMMON_FLAGS, "-fobjc-arc", "-std=c++20",
    "-DNATIVE_METAL_IOKIT_DLOPEN=1",
    "-I", str(ROOT / "objc/NativeAdrenoMetalV2"),
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "cpp/air-to-nir/include"),
    "-I", str(ROOT / "schema/include"),
    "-I", str(ROOT / "rust/metal-plan/include"),
    "-c", str(mm), "-o", str(mm_obj),
], check=True)
print(f"[PASS] Compiled {mm_obj} ({mm_obj.stat().st_size} B)", flush=True)

# 13c. Link + strip + 4K ad-hoc codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s30.bundle"
if bundle_dir.exists():
    shutil.rmtree(bundle_dir)
bundle_dir.mkdir(parents=True)
bundle_bin = bundle_dir / "NativeAdrenoMetalV2"

subprocess.run([
    CLANGXX, *COMMON_FLAGS[:5], "-bundle", "-Wl,-dead_strip",
    "-o", str(bundle_bin),
    str(mm_obj), str(rust_lib), str(pm4_lib), str(air_lib), *mesa_libs,
    "-framework", "Foundation", "-framework", "Metal",
    "-framework", "IOSurface", "-framework", "CoreFoundation", "-lz",
], check=True)
otool_out = subprocess.check_output(["otool", "-L", str(bundle_bin)], text=True)
assert "IOKit" not in otool_out
subprocess.run([STRIP, "-x", str(bundle_bin)], check=True)
shutil.copyfile(BASE / "Info.plist", bundle_dir / "Info.plist")
subprocess.run([
    "codesign", "--force", "--sign", "-", "--pagesize", "4096",
    "--identifier", "org.blu-sharky.NativeAdrenoMetalV2",
    str(bundle_dir),
], check=True)
subprocess.run(["codesign", "--verify", "--strict", str(bundle_dir)], check=True)
cs_out = subprocess.check_output(["codesign", "-dvvv", str(bundle_dir)], stderr=subprocess.STDOUT, text=True)
cdhash = re.search(r"CDHash=([0-9a-f]{40})", cs_out).group(1)
sha = hashlib.sha256(bundle_bin.read_bytes()).hexdigest()
summary = {"stage": "W51-S30-Goal6-Enhanced", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S30_SUMMARY:", json.dumps(summary), flush=True)
