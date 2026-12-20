#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S34 (Goal 10: G10-01 smoothness + NEON YCbCr + inline static
wallpaper + direct-phys encodeSignalEvent; G10-02 ib_writer/emitter pass-scoped gfx bindless
+ Fix D targetGen==0 coalescing + RestoreSpecPipe; G10-06 TILE6_3 4x MSAA color for Notes
highlighter; G10-07 air.mod.f32 GLIR + WebKit.GP rc=-2 reclaim; ref NativeMetal PR #87/#88
active-encoder sync + RAII guard) on CiscoMac.

Backs up W51-S33 sources to `_backup_w51s33/` first, rebuilds modified TUs into
`_out_w51s34/libair_to_nir_arm64.a`, `_out_w51s34/libpm4_a740_arm64.a`, and
`_out_w51s34/NativeAdrenoMetalV2_arm64.o`, links into 4K-signed
`NativeAdrenoMetalV2_w51s34.bundle` (`NO_IOKIT_LINK`), and emits `summary.json`.
"""
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_SRC = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
S31_OUT = BASE / "_out_w51s31"
OUT = BASE / "_out_w51s34"
BAK = BASE / "_backup_w51s33"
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


air_cpp = ROOT / "cpp/air-to-nir/src/air_to_nir.cpp"
ib_cpp = ROOT / "cpp/pm4-a740/src/ib_writer.cpp"
em_cpp = ROOT / "cpp/pm4-a740/src/emitter.cpp"
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

for p in (air_cpp, ib_cpp, em_cpp, mm):
    backup_once(p)

# ============================================================================
# 1. G10-07: air_to_nir.cpp — support air.mod.f32 / air.mod.f16 (GLSL mod())
#    Unblocks mediaserverd GLIR fragment shader compilation!
# ============================================================================
rep_once(
    air_cpp,
    """        if (starts_with(op, "air.fmod.") && a0() && a1()) {
            out.ssa = nir_frem(&b_, a0(), a1());
            return true;
        }""",
    """        if (starts_with(op, "air.fmod.") && a0() && a1()) {
            out.ssa = nir_frem(&b_, a0(), a1());
            return true;
        }
        if (starts_with(op, "air.mod.") && a0() && a1()) {
            // W51-S34 (G10-07): GLSL/GLIR mod(x, y) = x - y * floor(x / y) (fixes mediaserverd GLIR FS).
            nir_def *q = nir_ffloor(&b_, nir_fdiv(&b_, a0(), a1()));
            out.ssa = nir_fsub(&b_, a0(), nir_fmul(&b_, a1(), q));
            return true;
        }""",
    "air_to_nir.cpp W51-S34 G10-07 air.mod.f32/f16",
)

# ============================================================================
# 2. G10-02: ib_writer.cpp + emitter.cpp — pass-scoped graphics bindless
#    Prevents stale gfx_bindless_va_[] restore across render passes / GMEM scratch!
# ============================================================================
rep_once(
    ib_cpp,
    """        bool restored_gfx_bl = false;
        for (uint32_t s = 0; s < 8u; ++s) {
            if (gfx_bindless_va_[s] != 0ULL) {""",
    """        bool restored_gfx_bl = false;
        for (uint32_t s = 0; active_pass_id_ != 0 && s < 8u; ++s) {
            if (gfx_bindless_va_[s] != 0ULL) {""",
    "ib_writer.cpp W51-S34 G10-02 only restore gfx_bindless inside active render pass",
)

rep_once(
    ib_cpp,
    """NmEmitStatus IbWriter::end_pass(uint32_t pass_id) {
    if (pass_id == 0 || active_pass_id_ != pass_id) {
        return NM_EMIT_ERR_INVALID_ARGUMENT;
    }
    active_pass_id_ = 0;
    pass_unsplittable_ = false;
    return NM_EMIT_OK;
}""",
    """NmEmitStatus IbWriter::end_pass(uint32_t pass_id) {
    if (pass_id == 0 || active_pass_id_ != pass_id) {
        return NM_EMIT_ERR_INVALID_ARGUMENT;
    }
    active_pass_id_ = 0;
    pass_unsplittable_ = false;
    for (uint32_t s = 0; s < 8u; ++s) {
        gfx_bindless_va_[s] = 0ULL;
        gfx_bindless_tokens_[s] = NmResourceToken{};
    }
    return NM_EMIT_OK;
}""",
    "ib_writer.cpp W51-S34 G10-02 clear gfx_bindless_va_ on end_pass",
)

rep_once(
    em_cpp,
    """                    if (!pstate.binning_only) {
                        writer.set_graphics_bindless(slot, bl_va, find_token_for_va(idx, bl_va));
                    }""",
    """                    if (!record_only && !pstate.binning_only) {
                        dst_writer.set_graphics_bindless(slot, bl_va, find_token_for_va(idx, bl_va));
                    }""",
    "emitter.cpp W51-S34 G10-02 pass-scoped dst_writer.set_graphics_bindless",
)

# ============================================================================
# 3. NativeAdrenoMetalV2.mm — G10-01 + G10-02 + G10-06 + G10-07 + PR #87/#88
# ============================================================================

# 3a. Include <arm_neon.h> for userspace NEON YCbCr conversion
rep_once(
    mm,
    """#include <mach/thread_policy.h>""",
    """#include <mach/thread_policy.h>
#if defined(__ARM_NEON)
#include <arm_neon.h>
#endif""",
    "MM W51-S34 include <arm_neon.h>",
)

# 3b. G10-01: Add sample hash + static streak to NMV2IoSurfaceShadowRoot
rep_once(
    mm,
    """    uint64_t _ycbcrP1Rel;
    size_t _ycbcrP1Bpr;
    size_t _ycbcrP1Height;
}
@end""",
    """    uint64_t _ycbcrP1Rel;
    size_t _ycbcrP1Bpr;
    size_t _ycbcrP1Height;
    // W51-S34 (G10-01): Fast 24-word content sample hash + static streak so static 3416x3416
    // wallpaper & 600x600 backdrops never re-convert on every frame and keep runInline=YES!
    uint64_t _ycbcrSampleHash;
    uint32_t _ycbcrStaticStreak;
    BOOL     _ycbcrHashValid;
}
@end""",
    "MM W51-S34 G10-01 NMV2IoSurfaceShadowRoot sample hash fields",
)

# 3c. G10-01: Add nm_v2_ycbcr_sample_hash + NEON-vectorized nm_v2_convert_ycbcr_2plane_to_rgba8
rep_once(
    mm,
    """static inline uint8_t nm_v2_clamp_u8(int32_t v) {
    return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}

static BOOL nm_v2_convert_ycbcr_2plane_to_rgba8(""",
    """static inline uint8_t nm_v2_clamp_u8(int32_t v) {
    return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}

static inline uint64_t nm_v2_ycbcr_sample_hash(
    const uint8_t *surfBase, size_t allocSize,
    uint8_t mode, uint32_t width, uint32_t height,
    uint64_t p0Rel, size_t p0Bpr, size_t p0Height,
    uint64_t p1Rel, size_t p1Bpr, size_t p1Height) {
    if (!surfBase || width == 0u || height == 0u || p0Height == 0u || p1Height == 0u) return 0ULL;
    const BOOL is10Bit = (mode == 3u || mode == 4u);
    const size_t p0RowMin = (size_t)width * (is10Bit ? 2u : 1u);
    const uint32_t uvW = (width + 1u) >> 1u;
    const uint32_t uvH = (height + 1u) >> 1u;
    const size_t p1RowMin = (size_t)uvW * (is10Bit ? 4u : 2u);
    if (p0Bpr < p0RowMin || p1Bpr < p1RowMin) return 0ULL;
    if ((uint64_t)height > (uint64_t)p0Height || (uint64_t)uvH > (uint64_t)p1Height) return 0ULL;
    const uint64_t p0Need = (uint64_t)(height - 1u) * (uint64_t)p0Bpr + (uint64_t)p0RowMin;
    const uint64_t p1Need = (uint64_t)(uvH - 1u) * (uint64_t)p1Bpr + (uint64_t)p1RowMin;
    if (p0Rel > (uint64_t)allocSize || p0Need > (uint64_t)allocSize - p0Rel) return 0ULL;
    if (p1Rel > (uint64_t)allocSize || p1Need > (uint64_t)allocSize - p1Rel) return 0ULL;

    const uint8_t *yPlane = surfBase + p0Rel;
    const uint8_t *uvPlane = surfBase + p1Rel;
    uint64_t h = 14695981039346656037ULL;
    auto mix = [&](uint64_t v) { h ^= v; h *= 1099511628211ULL; };
    const size_t yMaxOff = (p0RowMin >= 8u) ? (p0RowMin - 8u) : 0u;
    for (uint32_t ri = 0u; ri < 4u; ++ri) {
        const uint32_t row = (uint32_t)(((uint64_t)(ri * 2u + 1u) * (uint64_t)height) / 8u);
        const uint8_t *rp = yPlane + (size_t)(row < height ? row : (height - 1u)) * p0Bpr;
        for (uint32_t ci = 0u; ci < 4u; ++ci) {
            const size_t off = (yMaxOff > 0u) ? ((yMaxOff * (ci * 2u + 1u)) / 8u) : 0u;
            uint64_t w = 0ULL;
            if (p0RowMin >= 8u) memcpy(&w, rp + off, 8u);
            else memcpy(&w, rp, p0RowMin);
            mix(w);
        }
    }
    const size_t uvMaxOff = (p1RowMin >= 8u) ? (p1RowMin - 8u) : 0u;
    for (uint32_t ri = 0u; ri < 2u; ++ri) {
        const uint32_t row = (uint32_t)(((uint64_t)(ri * 2u + 1u) * (uint64_t)uvH) / 4u);
        const uint8_t *rp = uvPlane + (size_t)(row < uvH ? row : (uvH - 1u)) * p1Bpr;
        for (uint32_t ci = 0u; ci < 4u; ++ci) {
            const size_t off = (uvMaxOff > 0u) ? ((uvMaxOff * (ci * 2u + 1u)) / 8u) : 0u;
            uint64_t w = 0ULL;
            if (p1RowMin >= 8u) memcpy(&w, rp + off, 8u);
            else memcpy(&w, rp, p1RowMin);
            mix(w);
        }
    }
    return h ? h : 1ULL;
}

static BOOL nm_v2_convert_ycbcr_2plane_to_rgba8(""",
    "MM W51-S34 G10-01 add nm_v2_ycbcr_sample_hash",
)

rep_once(
    mm,
    """        if (!is10Bit) {
            uint32_t x = 0u;
            for (; x + 1u < width; x += 2u) {""",
    """        if (!is10Bit) {
            uint32_t x = 0u;
#if defined(__ARM_NEON)
            // W51-S34 (G10-01): ARM64 NEON 8-pixel/iter YCbCr420 -> RGBA8 (~10x faster than scalar)
            const int16x8_t vYOff = vdupq_n_s16((int16_t)yOff);
            const int32x4_t vKY   = vdupq_n_s32(kY);
            const int32x4_t vKRV  = vdupq_n_s32(kRV);
            const int32x4_t vKGU  = vdupq_n_s32(kGU);
            const int32x4_t vKGV  = vdupq_n_s32(kGV);
            const int32x4_t vKBU  = vdupq_n_s32(kBU);
            const int32x4_t vBias = vdupq_n_s32(512);
            const uint8x8_t vAlpha = vdup_n_u8(255u);
            for (; x + 8u <= width; x += 8u) {
                const uint8x8_t y8 = vld1_u8(yRow + x);
                const uint8x8_t uvRaw = vld1_u8(uvRow + x);
                const uint8x8x2_t uvDe = vuzp_u8(uvRaw, uvRaw);
                // uvDe.val[0] = [cb0,cb1,cb2,cb3,...], uvDe.val[1] = [cr0,cr1,cr2,cr3,...]
                const int16x8_t y16 = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(y8)), vYOff);
                const int32x4_t yLo = vmulq_s32(vmovl_s16(vget_low_s16(y16)), vKY);
                const int32x4_t yHi = vmulq_s32(vmovl_s16(vget_high_s16(y16)), vKY);

                const int16x8_t cb16 = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(uvDe.val[0])), vdupq_n_s16(128));
                const int16x8_t cr16 = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(uvDe.val[1])), vdupq_n_s16(128));
                const int32x4_t cb4 = vmovl_s16(vget_low_s16(cb16));
                const int32x4_t cr4 = vmovl_s16(vget_low_s16(cr16));
                // Duplicate each chroma sample for pixel pairs: [c0,c0,c1,c1] and [c2,c2,c3,c3]
                const int32x4x2_t cbDup = vzipq_s32(cb4, cb4);
                const int32x4x2_t crDup = vzipq_s32(cr4, cr4);

                const int32x4_t drLo = vmlaq_s32(vBias, vKRV, crDup.val[0]);
                const int32x4_t drHi = vmlaq_s32(vBias, vKRV, crDup.val[1]);
                const int32x4_t dgLo = vmlsq_s32(vmlsq_s32(vBias, vKGU, cbDup.val[0]), vKGV, crDup.val[0]);
                const int32x4_t dgHi = vmlsq_s32(vmlsq_s32(vBias, vKGU, cbDup.val[1]), vKGV, crDup.val[1]);
                const int32x4_t dbLo = vmlaq_s32(vBias, vKBU, cbDup.val[0]);
                const int32x4_t dbHi = vmlaq_s32(vBias, vKBU, cbDup.val[1]);

                const int16x8_t r16 = vcombine_s16(vshrn_n_s32(vaddq_s32(yLo, drLo), 10),
                                                   vshrn_n_s32(vaddq_s32(yHi, drHi), 10));
                const int16x8_t g16 = vcombine_s16(vshrn_n_s32(vaddq_s32(yLo, dgLo), 10),
                                                   vshrn_n_s32(vaddq_s32(yHi, dgHi), 10));
                const int16x8_t b16 = vcombine_s16(vshrn_n_s32(vaddq_s32(yLo, dbLo), 10),
                                                   vshrn_n_s32(vaddq_s32(yHi, dbHi), 10));
                uint8x8x4_t rgba;
                rgba.val[0] = vqmovun_s16(r16);
                rgba.val[1] = vqmovun_s16(g16);
                rgba.val[2] = vqmovun_s16(b16);
                rgba.val[3] = vAlpha;
                vst4_u8(dst + (size_t)x * 4u, rgba);
            }
#endif
            for (; x + 1u < width; x += 2u) {""",
    "MM W51-S34 G10-01 NEON 8-px/iter YCbCr420 -> RGBA8",
)

# 3d. G10-01: Smart YCbCr upload gating in _prepareShadowEntriesForSubmit
rep_once(
    mm,
    """            BOOL needsUpload = NO;
            const BOOL isYCbCrVideo = (r->_ycbcrConvertMode != 0u) || nm_v2_iosurface_is_biplanar_ycbcr(r->_iosurface);
            [_shadowCond lock];
            needsUpload = !r->_shadowHasValidData || (curSeed != r->_lastSyncedSeed) || hasDirectAlias || isYCbCrVideo;
            [_shadowCond unlock];
            BOOL copyOk = YES;
            if (needsUpload) {
                void *surfBase = IOSurfaceGetBaseAddress(r->_iosurface);
                const size_t allocSize = IOSurfaceGetAllocSize(r->_iosurface);
                if (r->_ycbcrConvertMode != 0u) {
                    copyOk = nm_v2_convert_ycbcr_2plane_to_rgba8(
                        (const uint8_t *)surfBase, allocSize,
                        r->_ycbcrConvertMode, r->_ycbcrMatrix,
                        r->_ycbcrWidth, r->_ycbcrHeight,
                        r->_ycbcrP0Rel, r->_ycbcrP0Bpr, r->_ycbcrP0Height,
                        r->_ycbcrP1Rel, r->_ycbcrP1Bpr, r->_ycbcrP1Height,
                        (uint8_t *)r->_res.cpu_ptr, r->_shadowBpr, r->_shadowAllocBytes);
                }""",
    """            BOOL needsUpload = NO;
            uint64_t curYcbcrHash = 0ULL;
            if (r->_ycbcrConvertMode != 0u) {
                void *surfBase = IOSurfaceGetBaseAddress(r->_iosurface);
                const size_t allocSize = IOSurfaceGetAllocSize(r->_iosurface);
                curYcbcrHash = nm_v2_ycbcr_sample_hash(
                    (const uint8_t *)surfBase, allocSize,
                    r->_ycbcrConvertMode, r->_ycbcrWidth, r->_ycbcrHeight,
                    r->_ycbcrP0Rel, r->_ycbcrP0Bpr, r->_ycbcrP0Height,
                    r->_ycbcrP1Rel, r->_ycbcrP1Bpr, r->_ycbcrP1Height);
                [_shadowCond lock];
                needsUpload = !r->_shadowHasValidData || (curSeed != r->_lastSyncedSeed) || hasDirectAlias ||
                              !r->_ycbcrHashValid || (curYcbcrHash == 0ULL) || (curYcbcrHash != r->_ycbcrSampleHash);
                if (!needsUpload) {
                    if (r->_ycbcrStaticStreak < 100u) r->_ycbcrStaticStreak += 1u;
                } else {
                    r->_ycbcrStaticStreak = 0u;
                }
                [_shadowCond unlock];
            } else {
                const BOOL isRawYCbCr = nm_v2_iosurface_is_biplanar_ycbcr(r->_iosurface);
                [_shadowCond lock];
                needsUpload = !r->_shadowHasValidData || (curSeed != r->_lastSyncedSeed) || hasDirectAlias || isRawYCbCr;
                [_shadowCond unlock];
            }
            BOOL copyOk = YES;
            if (needsUpload) {
                void *surfBase = IOSurfaceGetBaseAddress(r->_iosurface);
                const size_t allocSize = IOSurfaceGetAllocSize(r->_iosurface);
                if (r->_ycbcrConvertMode != 0u) {
                    copyOk = nm_v2_convert_ycbcr_2plane_to_rgba8(
                        (const uint8_t *)surfBase, allocSize,
                        r->_ycbcrConvertMode, r->_ycbcrMatrix,
                        r->_ycbcrWidth, r->_ycbcrHeight,
                        r->_ycbcrP0Rel, r->_ycbcrP0Bpr, r->_ycbcrP0Height,
                        r->_ycbcrP1Rel, r->_ycbcrP1Bpr, r->_ycbcrP1Height,
                        (uint8_t *)r->_res.cpu_ptr, r->_shadowBpr, r->_shadowAllocBytes);
                    if (copyOk && curYcbcrHash != 0ULL) {
                        [_shadowCond lock];
                        r->_ycbcrSampleHash = curYcbcrHash;
                        r->_ycbcrHashValid = YES;
                        [_shadowCond unlock];
                    }
                }""",
    "MM W51-S34 G10-01 sample-hash gated YCbCr upload",
)

# 3e. G10-01: Allow pri-79 runInline=YES for clean static >1080p YCbCr wallpaper (3416x3416)
rep_once(
    mm,
    """            BOOL hasShadow = (cb->_curBatchShadowSyncs.count > 0) ||
                             (cb->_committedShadowWriteRoots.count > 0) ||
                             (cb->_curBatchDeferredUboCopies.count > 0) ||
                             hasDirectShadowOverlap;""",
    """            BOOL hasActiveCurShadow = NO;
            for (NMV2ShadowSyncEntry *se in cb->_curBatchShadowSyncs) {
                if (!se || !se->_root) continue;
                NMV2IoSurfaceShadowRoot *sr = se->_root;
                const BOOL isCleanStaticWallpaperYcbcr =
                    ((se->_accessFlags & kNMV2ShadowAccessShadowWrite) == 0u) &&
                    (sr->_ycbcrConvertMode != 0u) && !sr->_faulted &&
                    sr->_shadowHasValidData && sr->_ycbcrHashValid &&
                    (sr->_ycbcrStaticStreak >= 4u) &&
                    (((uint64_t)sr->_ycbcrWidth * (uint64_t)sr->_ycbcrHeight) > 2073600ULL) &&
                    sr->_iosurface && (IOSurfaceGetSeed(sr->_iosurface) == sr->_lastSyncedSeed);
                if (!isCleanStaticWallpaperYcbcr) {
                    hasActiveCurShadow = YES;
                    break;
                }
            }
            BOOL hasShadow = hasActiveCurShadow ||
                             (cb->_committedShadowWriteRoots.count > 0) ||
                             (cb->_curBatchDeferredUboCopies.count > 0) ||
                             hasDirectShadowOverlap;""",
    "MM W51-S34 G10-01 allow runInline=YES for clean static >1080p YCbCr wallpaper",
)

rep_once(
    mm,
    """    if (!hasExistingError && st && st->_dev && _batch &&
        (tailExplicitShadowSyncs.count > 0 || !tailDirectAccesses.empty())) {""",
    """    if (!hasExistingError && tailExplicitShadowSyncs.count > 0) {
        BOOL hasSkipCandidate = NO;
        for (NMV2ShadowSyncEntry *se in tailExplicitShadowSyncs) {
            if (!se || !se->_root) continue;
            NMV2IoSurfaceShadowRoot *sr = se->_root;
            if (((se->_accessFlags & kNMV2ShadowAccessShadowWrite) == 0u) &&
                (sr->_ycbcrConvertMode != 0u) && !sr->_faulted &&
                sr->_shadowHasValidData && sr->_ycbcrHashValid &&
                (sr->_ycbcrStaticStreak >= 4u) &&
                (((uint64_t)sr->_ycbcrWidth * (uint64_t)sr->_ycbcrHeight) > 2073600ULL) &&
                sr->_iosurface && (IOSurfaceGetSeed(sr->_iosurface) == sr->_lastSyncedSeed)) {
                hasSkipCandidate = YES;
                break;
            }
        }
        if (hasSkipCandidate) {
            NSMutableArray<NMV2ShadowSyncEntry *> *filtered = [[NSMutableArray alloc] initWithCapacity:tailExplicitShadowSyncs.count];
            for (NMV2ShadowSyncEntry *se in tailExplicitShadowSyncs) {
                if (!se || !se->_root) continue;
                NMV2IoSurfaceShadowRoot *sr = se->_root;
                const BOOL isCleanStaticWallpaperYcbcr =
                    ((se->_accessFlags & kNMV2ShadowAccessShadowWrite) == 0u) &&
                    (sr->_ycbcrConvertMode != 0u) && !sr->_faulted &&
                    sr->_shadowHasValidData && sr->_ycbcrHashValid &&
                    (sr->_ycbcrStaticStreak >= 4u) &&
                    (((uint64_t)sr->_ycbcrWidth * (uint64_t)sr->_ycbcrHeight) > 2073600ULL) &&
                    sr->_iosurface && (IOSurfaceGetSeed(sr->_iosurface) == sr->_lastSyncedSeed);
                if (!isCleanStaticWallpaperYcbcr) [filtered addObject:se];
            }
            tailExplicitShadowSyncs = filtered;
        }
    }
    if (!hasExistingError && st && st->_dev && _batch &&
        (tailExplicitShadowSyncs.count > 0 || !tailDirectAccesses.empty())) {""",
    "MM W51-S34 G10-01 skip shadow lock/upload for clean static >1080p YCbCr wallpaper",
)

# 3f. G10-01 + G10-02: Fix encodeSignalEvent: so direct-phys rotated textures flush A2D into _batch
#     BEFORE CP_MEM_WRITE with ZERO CB split; only seal segment if shadow writeback is actually needed!
rep_once(
    mm,
    """- (void)encodeSignalEvent:(id<MTLEvent>)event value:(uint64_t)value {
    if (![event isKindOfClass:[NMV2Event class]] || !_batch) return;
    BOOL hasPendingShadowWrite = NO;
    NMV2_LOCK(self) {
        if (_status >= MTLCommandBufferStatusCommitted) return;
        for (NMV2ShadowSyncEntry *e in _curBatchShadowSyncs) {
            if (e && (e->_accessFlags & kNMV2ShadowAccessShadowWrite) != 0u) {
                hasPendingShadowWrite = YES;
                break;
            }
        }
        if (!hasPendingShadowWrite &&
            (_hasRotatedWrite ||
             (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
             (_rotFlushedRecords && _rotFlushedRecords.count > 0))) {
            hasPendingShadowWrite = YES;
        }
    }""",
    """- (void)encodeSignalEvent:(id<MTLEvent>)event value:(uint64_t)value {
    if (![event isKindOfClass:[NMV2Event class]] || !_batch) return;
    // W51-S34 (G10-01/G10-02): Flush any dirty rotated textures into `_batch` BEFORE signaling
    // so direct-physical rotated swapchain surfaces (`_iosurfaceShadowRoot == nil`) preserve strict
    // GPU FIFO `A2D -> CP_MEM_WRITE` ordering with ZERO mid-frame CB split or CPU stall!
    [self _nmv2FlushRotationDirtyTextures];
    BOOL hasPendingShadowWrite = NO;
    NMV2_LOCK(self) {
        if (_status >= MTLCommandBufferStatusCommitted) return;
        for (NMV2ShadowSyncEntry *e in _curBatchShadowSyncs) {
            if (e && (e->_accessFlags & kNMV2ShadowAccessShadowWrite) != 0u) {
                hasPendingShadowWrite = YES;
                break;
            }
        }
        if (!hasPendingShadowWrite && _rotFlushedRecords && _rotFlushedRecords.count > 0) {
            for (NMV2RotationFlushRecord *rec in _rotFlushedRecords) {
                if (rec && rec->_tex && rec->_tex->_iosurfaceShadowRoot != nil) {
                    hasPendingShadowWrite = YES;
                    break;
                }
            }
        }
    }""",
    "MM W51-S34 G10-01/G10-02 direct-phys encodeSignalEvent zero CB split",
)

# 3g. G10-01: Do not let read-only _rotReadSyncRecs force async offload in -commit
rep_once(
    mm,
    """        const BOOL hasRotOrShadow = _hasRotatedWrite ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_rotFlushedRecords && _rotFlushedRecords.count > 0) ||
            (_rotReadSyncRecs && _rotReadSyncRecs.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);""",
    """        const BOOL hasRotOrShadow = _hasRotatedWrite ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_rotFlushedRecords && _rotFlushedRecords.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);""",
    "MM W51-S34 G10-01 read-only rotReadSync does not force async offload",
)

# 3h. G10-02: Fix D targetGen==0 coalescing via explicit _rotReadSyncEncodedValid
rep_once(
    mm,
    """    uint64_t _rotReadSyncEncodedGen;        // W51-S32 Fix D: backing gen encoded for fwdRot read-sync
    uint32_t _rotReadSyncEncodedSeed;       // W51-S32 Fix D: IOSurface seed encoded for fwdRot read-sync
    uint64_t _rotLocalWriteGen;             // W51-S32 Fix A: this wrapper's latest logical write gen""",
    """    uint64_t _rotReadSyncEncodedGen;        // W51-S32 Fix D: backing gen encoded for fwdRot read-sync
    uint32_t _rotReadSyncEncodedSeed;       // W51-S32 Fix D: IOSurface seed encoded for fwdRot read-sync
    BOOL     _rotReadSyncEncodedValid;      // W51-S34 G10-02: explicit valid flag so targetGen==0 coalesces cleanly
    uint64_t _rotLocalWriteGen;             // W51-S32 Fix A: this wrapper's latest logical write gen""",
    "MM W51-S34 G10-02 add _rotReadSyncEncodedValid field",
)

rep_once(
    mm,
    """        // W51-S32 Fix A/D: If another wrapper retired a newer physical write than what this
        // wrapper already synced (or already encoded in-flight), we MUST read-sync!
        if (bComp > _rotImportedPhysGen && bComp > _rotReadSyncEncodedGen) {
            return YES;
        }
    }
    if (!_rotSeedValid) {
        // Still allow coalescing within the same CB if read-sync was already encoded for curSeed.
        if (_rotReadSyncEncodedGen >= bComp && _rotReadSyncEncodedSeed == curSeed && _rotReadSyncEncodedGen > 0ULL) {
            return NO;
        }
        return YES;
    }
    if (curSeed != _rotLastSyncedSeed && curSeed != _rotReadSyncEncodedSeed) {
        return YES;
    }""",
    """        // W51-S32 Fix A/D + W51-S34 G10-02: If another wrapper retired a newer physical write than what this
        // wrapper already synced (or already encoded in-flight), we MUST read-sync!
        if (bComp > _rotImportedPhysGen && (!_rotReadSyncEncodedValid || bComp > _rotReadSyncEncodedGen)) {
            return YES;
        }
    }
    if (!_rotSeedValid) {
        // W51-S34 G10-02: Coalesce within the same CB even when bComp == 0 (targetGen == 0)
        // so initial landscape frames NEVER double-emit fwdRot mid-frame!
        if (_rotReadSyncEncodedValid && _rotReadSyncEncodedGen >= bComp && _rotReadSyncEncodedSeed == curSeed) {
            return NO;
        }
        return YES;
    }
    if (curSeed != _rotLastSyncedSeed && (!_rotReadSyncEncodedValid || curSeed != _rotReadSyncEncodedSeed)) {
        return YES;
    }""",
    "MM W51-S34 G10-02 Fix D targetGen==0 coalescing in _nmv2NeedsRotationReadSync",
)

rep_once(
    mm,
    """        canon->_rotReadSyncEncodedGen = targetGen;
        canon->_rotReadSyncEncodedSeed = curSeed;""",
    """        canon->_rotReadSyncEncodedGen = targetGen;
        canon->_rotReadSyncEncodedSeed = curSeed;
        canon->_rotReadSyncEncodedValid = YES;""",
    "MM W51-S34 G10-02 set _rotReadSyncEncodedValid=YES on read-sync encode",
)

rep_once(
    mm,
    """            } else {
                // Retire failed: invalidate encoded read-sync so next read retries cleanly.
                t->_rotReadSyncEncodedGen = t->_rotImportedPhysGen;
                t->_rotSeedValid = NO;
            }""",
    """            } else {
                // Retire failed: invalidate encoded read-sync so next read retries cleanly.
                t->_rotReadSyncEncodedGen = t->_rotImportedPhysGen;
                t->_rotReadSyncEncodedValid = NO;
                t->_rotSeedValid = NO;
            }""",
    "MM W51-S34 G10-02 clear _rotReadSyncEncodedValid on retire failure",
)

rep_once(
    mm,
    """        tex->_rotImportedPhysGen = 0ULL;
        tex->_rotReadSyncEncodedGen = 0ULL;
        tex->_rotReadSyncEncodedSeed = 0u;
        tex->_rotLocalWriteGen = 0ULL;""",
    """        tex->_rotImportedPhysGen = 0ULL;
        tex->_rotReadSyncEncodedGen = 0ULL;
        tex->_rotReadSyncEncodedSeed = 0u;
        tex->_rotReadSyncEncodedValid = NO;
        tex->_rotLocalWriteGen = 0ULL;""",
    "MM W51-S34 G10-02 init _rotReadSyncEncodedValid=NO on bind",
)

# 3i. G10-02: Fix G1-02a RestoreSpecPipe stale compute pipeline / bindless / dispatch words
rep_once(
    mm,
    """        ~RestoreSpecPipe() {
            if (swapped) {
                enc->_pipeline = orig;
            }
        }""",
    """        ~RestoreSpecPipe() {
            if (swapped) {
                enc->_pipeline = orig;
                if (enc->_lastEmittedComputePso != orig) {
                    enc->_computePipelineDirty = YES;
                    enc->_csBindlessDirty = YES;
                    enc->_hasLastDpWords = NO;
                }
            }
        }""",
    "MM W51-S34 G10-02 fix RestoreSpecPipe stale bindless/dispatch words",
)

# 3j. G10-06: Route color MSAA (sampleCount > 1, e.g. MobileNotes Highlighter 1024x1024 R8Unorm 4x MSAA)
#     to NM_LAYOUT_TILED_6_3 (Adreno 7xx/8xx HW requirement) and never skipPoolZero for MSAA!
rep_once(
    mm,
    """    if (isDepthStencil) {
        // D1-P0.3: Tiled 6_3 depth/stencil mip pyramids are not yet implemented; reject mips > 1 honestly.
        if (mips > 1 || is3D) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:", "tiled63_depth_mips_unsupported", desc, fmt, 0);
            return nil;
        }
        NmA740Tiled63Layout tiled{};""",
    """    const BOOL useTiled63MsaaColor = (!isDepthStencil && sampleCount > 1 && is2dOrMsaa && mips == 1 && !is3D);
    if (isDepthStencil || useTiled63MsaaColor) {
        // D1-P0.3 + W51-S34 (G10-06): Adreno 7xx/8xx HW requires TILE6_3 for Depth/Stencil AND
        // hardware MSAA (sampleCount > 1, e.g. MobileNotes Highlighter 1024x1024 R8Unorm 4x MSAA).
        if (mips > 1 || is3D) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:", "tiled63_depth_mips_unsupported", desc, fmt, 0);
            return nil;
        }
        NmA740Tiled63Layout tiled{};""",
    "MM W51-S34 G10-06 route color MSAA (R8Unorm 4x MSAA) to NM_LAYOUT_TILED_6_3",
)

rep_once(
    mm,
    """            const BOOL skipPoolZero =
                (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless) &&
                ((desc.usage & MTLTextureUsageRenderTarget) != 0);""",
    """            const BOOL skipPoolZero =
                (sampleCount == 1) &&
                (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless) &&
                ((desc.usage & MTLTextureUsageRenderTarget) != 0);""",
    "MM W51-S34 G10-06 always zero pooled MSAA textures for MTLLoadActionLoad",
)

# 3k. G10-07: WebKit.GP iosurface_alloc_err rc=-2 — reclaim owned BO pools + retry once!
rep_once(
    mm,
    """    if (rc != NM_V2_OK && rootInfo.token_id == 0 &&
        (rc == NM_V2_ERR_BACKEND || rc == NM_V2_ERR_PLAN)) {
        // Recover ONCE from hidden physical-page aliases (different VA/ID) or BO/IOVA/resident
        // pressure by purging all idle RO roots (also retrying if another thread concurrently
        // drained idle roots during our failed import!).
        const BOOL purged = [self _purgeIdleIoSurfaceRootsForFault:NO bumpEpoch:YES];
        if (purged || hadIdleBeforeImport) {
            [_ioSurfaceRootCond lock];
            importEpoch = _ioSurfaceCacheEpoch;
            [_ioSurfaceRootCond unlock];
            effGpuAccess = effWantRo ? 1u : 3u;
            rootInfo = NmV2ResourceInfo{};
            rc = nm_v2_resource_alloc_ex(
                _dev, NM_RES_EXTERNAL_IOSURFACE, totalPinBytes, 4096, fmt, NM_LAYOUT_LINEAR,
                width, height, bpr, pageAlignedBase, effGpuAccess, &effGpuAccess, &rootInfo);
        }
    }""",
    """    if (rc != NM_V2_OK && rootInfo.token_id == 0 &&
        (rc == NM_V2_ERR_BACKEND || rc == NM_V2_ERR_PLAN)) {
        // Recover ONCE from hidden physical-page aliases (different VA/ID) or BO/IOVA/resident
        // pressure by purging idle RO roots AND reclaiming owned BO pools (W51-S34 G10-07 WebKit.GP rc=-2).
        const BOOL purged = [self _purgeIdleIoSurfaceRootsForFault:NO bumpEpoch:YES];
        if (!purged && !hadIdleBeforeImport) {
            [self _reclaimGpuMemoryForAllocFailure];
        }
        [_ioSurfaceRootCond lock];
        importEpoch = _ioSurfaceCacheEpoch;
        [_ioSurfaceRootCond unlock];
        effGpuAccess = effWantRo ? 1u : 3u;
        rootInfo = NmV2ResourceInfo{};
        rc = nm_v2_resource_alloc_ex(
            _dev, NM_RES_EXTERNAL_IOSURFACE, totalPinBytes, 4096, fmt, NM_LAYOUT_LINEAR,
            width, height, bpr, pageAlignedBase, effGpuAccess, &effGpuAccess, &rootInfo);
        if (rc != NM_V2_OK && rootInfo.token_id == 0 && (purged || hadIdleBeforeImport)) {
            [self _reclaimGpuMemoryForAllocFailure];
            [_ioSurfaceRootCond lock];
            importEpoch = _ioSurfaceCacheEpoch;
            [_ioSurfaceRootCond unlock];
            effGpuAccess = effWantRo ? 1u : 3u;
            rootInfo = NmV2ResourceInfo{};
            rc = nm_v2_resource_alloc_ex(
                _dev, NM_RES_EXTERNAL_IOSURFACE, totalPinBytes, 4096, fmt, NM_LAYOUT_LINEAR,
                width, height, bpr, pageAlignedBase, effGpuAccess, &effGpuAccess, &rootInfo);
        }
    }""",
    "MM W51-S34 G10-07 reclaim owned BO pools on IOSurface import rc=-2",
)

# 3l. Reference NativeMetal PR #87 + #88 (f00ab658 + 24d15979): active encoder sync + RAII guard
rep_once(
    mm,
    """    BOOL _hasShadowAtCommit; // #510: frozen at commit; forces _submitQueue (never inline on caller thread)
    BOOL _inRenderPass; // #510: YES while inside an active NMV2RenderCommandEncoder""",
    """    BOOL _hasShadowAtCommit; // #510: frozen at commit; forces _submitQueue (never inline on caller thread)
    BOOL _inRenderPass; // #510: YES while inside an active NMV2RenderCommandEncoder
    std::atomic<uint32_t> _activeEncoderTotalAtomic; // PR #87 (f00ab658)
    uint32_t _activeRenderEncCount;
    uint32_t _activeParallelEncCount;
    BOOL _activeEncoderOwnerValid;
    pthread_t _activeEncoderOwnerThread;""",
    "MM W51-S34 PR#87 active encoder tracking fields",
)

rep_once(
    mm,
    """- (void)commit {
    [self _nmv2FlushRotationDirtyTextures];""",
    """- (void)_beginActiveRenderEncoder {
    if (!_waitCond) {
        _activeEncoderTotalAtomic.fetch_add(1u, std::memory_order_acq_rel);
        return;
    }
    [_waitCond lock];
    _activeRenderEncCount += 1u;
    if (_activeParallelEncCount == 0u) {
        _activeEncoderOwnerThread = pthread_self();
        _activeEncoderOwnerValid = YES;
    }
    _activeEncoderTotalAtomic.store(_activeRenderEncCount + _activeParallelEncCount, std::memory_order_release);
    [_waitCond unlock];
}
- (void)_endActiveRenderEncoder {
    if (!_waitCond) {
        _activeEncoderTotalAtomic.fetch_sub(1u, std::memory_order_acq_rel);
        return;
    }
    [_waitCond lock];
    if (_activeRenderEncCount > 0u) _activeRenderEncCount -= 1u;
    if (_activeRenderEncCount == 0u) _activeEncoderOwnerValid = NO;
    const uint32_t total = _activeRenderEncCount + _activeParallelEncCount;
    _activeEncoderTotalAtomic.store(total, std::memory_order_release);
    if (total == 0u) [_waitCond broadcast];
    [_waitCond unlock];
}
- (void)_beginActiveParallelEncoder {
    if (!_waitCond) {
        _activeEncoderTotalAtomic.fetch_add(1u, std::memory_order_acq_rel);
        return;
    }
    [_waitCond lock];
    _activeParallelEncCount += 1u;
    _activeEncoderTotalAtomic.store(_activeRenderEncCount + _activeParallelEncCount, std::memory_order_release);
    [_waitCond unlock];
}
- (void)_endActiveParallelEncoder {
    if (!_waitCond) {
        _activeEncoderTotalAtomic.fetch_sub(1u, std::memory_order_acq_rel);
        return;
    }
    [_waitCond lock];
    if (_activeParallelEncCount > 0u) _activeParallelEncCount -= 1u;
    const uint32_t total = _activeRenderEncCount + _activeParallelEncCount;
    _activeEncoderTotalAtomic.store(total, std::memory_order_release);
    if (total == 0u) [_waitCond broadcast];
    [_waitCond unlock];
}
- (void)_waitForActiveEncodersBeforeCommit {
    if (__builtin_expect(_activeEncoderTotalAtomic.load(std::memory_order_acquire) == 0u, 1)) return;
    if (!_waitCond) return;
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:0.25];
    [_waitCond lock];
    while (_activeRenderEncCount > 0u || _activeParallelEncCount > 0u) {
        if (_activeParallelEncCount == 0u && _activeEncoderOwnerValid &&
            pthread_equal(_activeEncoderOwnerThread, pthread_self())) {
            break;
        }
        if (![_waitCond waitUntilDate:deadline]) break;
    }
    [_waitCond unlock];
}
- (void)commit {
    [self _waitForActiveEncodersBeforeCommit];
    [self _nmv2FlushRotationDirtyTextures];""",
    "MM W51-S34 PR#87 active encoder helpers + commit sync",
)

rep_once(
    mm,
    """- (BOOL)commitAndWaitUntilSubmitted {
    [self _nmv2FlushRotationDirtyTextures];""",
    """- (BOOL)commitAndWaitUntilSubmitted {
    [self _waitForActiveEncodersBeforeCommit];
    [self _nmv2FlushRotationDirtyTextures];""",
    "MM W51-S34 PR#87 commitAndWaitUntilSubmitted sync",
)

rep_once(
    mm,
    """    penc->_descriptor = [desc copy];
    penc->_subEncoders = [[NSMutableArray alloc] init];
    penc->_ended = NO;
    return (id<MTLParallelRenderCommandEncoder>)penc;""",
    """    penc->_descriptor = [desc copy];
    penc->_subEncoders = [[NSMutableArray alloc] init];
    penc->_ended = NO;
    [self _beginActiveParallelEncoder];
    return (id<MTLParallelRenderCommandEncoder>)penc;""",
    "MM W51-S34 PR#87 _beginActiveParallelEncoder",
)

rep_once(
    mm,
    """    _hasGpuCommands = YES;
    _inRenderPass = YES;""",
    """    _hasGpuCommands = YES;
    _inRenderPass = YES;
    [self _beginActiveRenderEncoder];""",
    "MM W51-S34 PR#87 _beginActiveRenderEncoder",
)

rep_once(
    mm,
    """    if (_cmdBuf) {
        _cmdBuf->_inRenderPass = NO;
    }""",
    """    if (_cmdBuf) {
        _cmdBuf->_inRenderPass = NO;
        [_cmdBuf _endActiveRenderEncoder];
    }""",
    "MM W51-S34 PR#87 _endActiveRenderEncoder",
)

rep_once(
    mm,
    """    if (!cb || !desc) return;
    NMV2RenderCommandEncoder *realEnc = (NMV2RenderCommandEncoder *)[cb renderCommandEncoderWithDescriptor:desc];
    if (!realEnc) return;
    NSUInteger idx = 0;
    for (NMV2DeferredRenderCommandEncoder *sub in subs) {
        if (idx > 0) {
            [realEnc _resetSubEncoderState];
        }
        [sub _replayInto:realEnc];
        ++idx;
    }
    [realEnc endEncoding];""",
    """    if (!cb || !desc) {
        if (cb) [cb _endActiveParallelEncoder];
        return;
    }
    struct ParallelEncGuard {
        NMV2CommandBuffer *cb;
        ~ParallelEncGuard() { [cb _endActiveParallelEncoder]; }
    } guard{cb};
    NMV2RenderCommandEncoder *realEnc = (NMV2RenderCommandEncoder *)[cb renderCommandEncoderWithDescriptor:desc];
    if (!realEnc) return;
    NSUInteger idx = 0;
    for (NMV2DeferredRenderCommandEncoder *sub in subs) {
        if (idx > 0) {
            [realEnc _resetSubEncoderState];
        }
        [sub _replayInto:realEnc];
        ++idx;
    }
    [realEnc endEncoding];""",
    "MM W51-S34 PR#87/#88 ParallelEncGuard RAII (no @try/@finally)",
)

# ============================================================================
# 4. Compile updated air_to_nir.cpp, ib_writer.cpp, emitter.cpp, NativeAdrenoMetalV2.mm
# ============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 4a. Rebuild libair_to_nir_arm64.a (copy S31 objects, recompile air_to_nir.cpp)
air_obj_dir = OUT / "air_obj"
if air_obj_dir.exists():
    shutil.rmtree(air_obj_dir)
shutil.copytree(S31_OUT / "air_obj", air_obj_dir)
air_incs = [
    "-I", str(ROOT / "cpp/air-to-nir/include"),
    "-I", str(ROOT / "cpp/air-to-nir/src"),
    "-I", str(ROOT / "schema/include"),
    "-isystem", str(MESA_SRC / "include"),
    "-isystem", str(MESA_SRC / "src"),
    "-isystem", str(MESA_SRC / "src/compiler"),
    "-isystem", str(MESA_SRC / "src/compiler/nir"),
    "-isystem", str(MESA_SRC / "src/freedreno"),
    "-isystem", str(MESA_SRC / "src/freedreno/ir3"),
    "-isystem", str(MESA_SRC / "src/freedreno/common"),
    "-isystem", str(MESA_SRC / "src/util"),
    "-isystem", str(MESA_BLD / "src"),
    "-isystem", str(MESA_BLD / "src/compiler"),
    "-isystem", str(MESA_BLD / "src/compiler/nir"),
    "-isystem", str(MESA_BLD / "src/freedreno/ir3"),
    "-isystem", str(MESA_BLD / "src/freedreno/isa"),
    "-isystem", str(MESA_BLD / "src/util"),
]
subprocess.run([
    CLANGXX, *COMMON_FLAGS, "-std=c++20",
    "-DHAVE_FUNC_ATTRIBUTE_PACKED=1", "-DNM_AIR_HAS_MESA=1",
    *air_incs, "-c", str(air_cpp), "-o", str(air_obj_dir / "air_to_nir.o"),
], check=True)
print("[PASS] Recompiled air-to-nir/air_to_nir.cpp (air.mod.)", flush=True)
air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists():
    air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *map(str, sorted(air_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# 4b. Rebuild libpm4_a740_arm64.a (copy S31 objects, recompile ib_writer.cpp + emitter.cpp)
pm4_obj_dir = OUT / "pm4_obj"
if pm4_obj_dir.exists():
    shutil.rmtree(pm4_obj_dir)
shutil.copytree(S31_OUT / "pm4_obj", pm4_obj_dir)
pm4_incs = [
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/src"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "schema/include"),
]
for src_p in (ib_cpp, em_cpp):
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20", *pm4_incs,
        "-c", str(src_p), "-o", str(pm4_obj_dir / (src_p.name + ".o")),
    ], check=True)
    print(f"[PASS] Recompiled pm4-a740/{src_p.name}", flush=True)
pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists():
    pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *map(str, sorted(pm4_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# 4c. Compile NativeAdrenoMetalV2.mm
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert rust_lib.is_file(), f"Missing {rust_lib}"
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

# 4d. Link + NO_IOKIT_LINK + strip -x + 4K codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s34.bundle"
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
assert "IOKit" not in otool_out, f"Unexpected IOKit link: {otool_out}"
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
raw_bin = bundle_bin.read_bytes()
assert b"/usr/lib/libLLVM.dylib" in raw_bin, "Missing /usr/lib/libLLVM.dylib in W51-S34 binary!"
assert b"W51S32" in raw_bin, "Missing W51S32 ring telemetry in W51-S34 binary!"
summary = {
    "stage": "W51-S34-Goal10-Perf-Triangles-Highlighter-GLIR-PR87-88",
    "size": bundle_bin.stat().st_size,
    "sha256": sha,
    "cdhash": cdhash,
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S34_SUMMARY:", json.dumps(summary), flush=True)
