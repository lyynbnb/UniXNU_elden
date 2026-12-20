#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S32 (Goal 8: Codex 5-Part Rotation Overhaul +
32 KiB Ring Buffer + FoXLinne YCbCr Converted Shadow + iPadOS 17 GLIR Paths)
on CiscoMac.

Inherits the clean W51-S31 source tree on CiscoMac (backs up `NativeAdrenoMetalV2.mm`
to `_backup_w51s31/` first) and links against W51-S31's `libair_to_nir_arm64.a`,
`libpm4_a740_arm64.a`, and `libnative_metal_v2_ffi.a` into a 4K-signed iOS 17 arm64
bundle `NativeAdrenoMetalV2_w51s32.bundle`.

Net deltas on top of W51-S31:
  1. G8-06 Fix A: Shared `NMV2RotationBackingState` keyed by (iosurfaceId, plane, slice)
     inside `NMV2DeviceState` + per-wrapper shadow generation tracking (`_rotImportedPhysGen`,
     `_rotLocalWriteGen`), closing the cross-wrapper rotation visibility hole.
  2. G8-06 Fix B: Immutable `NMV2RotationFlushRecord` snapshot per CB/segment flush +
     retire gate requiring `finalRc == NM_V2_OK && tailCommitOk && allRetired && tailWbOk`,
     preventing old CB retire from confirming a newer CB's encoded generation.
  3. G8-06 Fix C: Compute dispatch marks rotated targets dirty strictly AFTER dispatch
     succeeds; Blit `endEncoding` & Compute `endEncoding` flush dirty rotated targets;
     `encodeSignalEvent:` seals & flushes rotated Shadow BOs before signaling.
  4. G8-06 Fix D: Split read sync into `readSyncEncodedGen` / `readSyncCompletedGen`
     (no premature `_rotSeedValid = YES` at encode time before GPU retire).
  5. G8-06 Fix P1:
     - `getBytes:` checks shared rotation backing freshness and remaps physical pixels
       if physical IOSurface is newer than logical shadow BO.
     - Compute `_declaredResources` hooks rotation read sync & post-dispatch write mark.
     - Graphics shader writable textures mark rotation dirty symmetrically.
     - Eliminate silent `_iosRotation != 0 && _rotPhysRes.token_id == 0` blind spots on
       shadow/slice paths with diagnostic counter & direct handling.
  6. G8-06 32 KiB Ring Buffer (`512 x 64 B` `RB/RR/RW/RF/RD/DP`) + 4 persistent atomic
     counters (`completed_ahead_of_cb`, `stale_shadow_read`, `physical_read_before_flush`,
     `rotation_missing_phys_view`), exporting anomalies directly via `nm_v2_probe_log_cstr`
     bypassing `nm_v2_oslog_err`'s 16-message serial cap.
  7. G8-07 (YouTube green/magenta tint root fix): Port `FoXLinne-NativeMetal` converted
     YCbCr shadow root (`500/505/520/525/0` -> seed-tracked `RGBA8_UNORM`/`RGBA8_UNORM_SRGB`
     with BT.601/BT.709/BT.2020 matrix from `IOSurfaceYCbCrMatrix`), preserving hardware
     TPL1 `(Cr,Y,Cb,1)` for raw code formats `540/543`.
  8. G7-02: Expand iPadOS 17.7 (`21H461`) `GPUCompiler`/`OpenGLES` GLIR search versions
     (`32023`, `31001`, `A`, `32024`, `32025`, unversioned) and `dlerror()` diagnostics.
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
S31_OUT = BASE / "_out_w51s31"
OUT = BASE / "_out_w51s32"
BAK = BASE / "_backup_w51s31"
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


mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
backup_once(mm)

# ===========================================================================
# PART 1: 32 KiB Independent Rotation Ring Buffer + 4 Atomic Counters
# ===========================================================================

rep_once(
    mm,
    """extern "C" void nm_v2_probe_log_cstr(const char *cstr);
static std::atomic<bool> sNmV2IsA830Chip{false};""",
    """extern "C" void nm_v2_probe_log_cstr(const char *cstr);
static std::atomic<bool> sNmV2IsA830Chip{false};

// W51-S32 (G8-06): Independent 32 KiB (512 x 64 B) rotation event ring + 4 persistent
// anomaly counters bypassing nm_v2_oslog_err's 16-line serial cap.
enum NMV2RotRingKind : uint8_t {
    kNMV2RotEvBind  = 1u, // RB
    kNMV2RotEvRead  = 2u, // RR
    kNMV2RotEvWrite = 3u, // RW
    kNMV2RotEvFlush = 4u, // RF
    kNMV2RotEvDone  = 5u, // RD
    kNMV2RotEvDump  = 6u, // DP / anomaly
};

struct alignas(8) NMV2RotRingEntry {
    uint64_t tsNs;
    uint64_t allocId;
    uint64_t genA;
    uint64_t genB;
    uint64_t fence;
    uint32_t sid;
    uint32_t physTok;
    uint32_t flags;
    uint16_t width;
    uint16_t height;
    uint8_t  kind;
    uint8_t  rot;
    uint8_t  plane;
    uint8_t  aux;
};
static_assert(sizeof(NMV2RotRingEntry) == 64u, "NMV2RotRingEntry must be exactly 64 bytes");

static constexpr uint32_t kNMV2RotRingCap = 512u; // 512 * 64 B = 32 KiB
static NMV2RotRingEntry gNmv2RotRing[kNMV2RotRingCap];
static std::atomic<uint32_t> gNmv2RotRingHead{0u};
static std::atomic<uint32_t> gNmv2RotCntCompletedAhead{0u};
static std::atomic<uint32_t> gNmv2RotCntStaleShadowRead{0u};
static std::atomic<uint32_t> gNmv2RotCntPhysReadBeforeFlush{0u};
static std::atomic<uint32_t> gNmv2RotCntMissingPhysView{0u};
static std::atomic<uint32_t> gNmv2RotDirectProbeBudget{0u};

static inline void nm_v2_rot_ring_emit(
    uint8_t kind, uint64_t allocId, uint32_t sid, uint32_t physTok,
    uint8_t rot, uint8_t plane, uint16_t w, uint16_t h,
    uint64_t genA, uint64_t genB, uint64_t fence, uint32_t flags, uint8_t aux) {
    const uint32_t idx = gNmv2RotRingHead.fetch_add(1u, std::memory_order_relaxed) & (kNMV2RotRingCap - 1u);
    NMV2RotRingEntry &e = gNmv2RotRing[idx];
    e.tsNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    e.allocId = allocId;
    e.genA = genA;
    e.genB = genB;
    e.fence = fence;
    e.sid = sid;
    e.physTok = physTok;
    e.flags = flags;
    e.width = w;
    e.height = h;
    e.kind = kind;
    e.rot = rot;
    e.plane = plane;
    e.aux = aux;
}

static void nm_v2_rot_probe_direct(const char *tag, uint32_t sid, uint8_t rot,
                                   uint64_t a, uint64_t b, uint64_t f) {
    const uint32_t n = gNmv2RotDirectProbeBudget.fetch_add(1u, std::memory_order_relaxed);
    if (n >= 16u) return;
    char buf[256];
    snprintf(buf, sizeof(buf),
             "W51S32-ROT %s s=%u r=%u a=%llu b=%llu f=%llu c=%u/%u/%u/%u",
             tag, (unsigned)sid, (unsigned)rot,
             (unsigned long long)a, (unsigned long long)b, (unsigned long long)f,
             gNmv2RotCntCompletedAhead.load(std::memory_order_relaxed),
             gNmv2RotCntStaleShadowRead.load(std::memory_order_relaxed),
             gNmv2RotCntPhysReadBeforeFlush.load(std::memory_order_relaxed),
             gNmv2RotCntMissingPhysView.load(std::memory_order_relaxed));
    ::nm_v2_probe_log_cstr(buf);
}""",
    "MM W51-S32 32 KiB rotation ring buffer and 4 atomic counters",
)

# ===========================================================================
# PART 2: FoXLinne YCbCr Converted Shadow Root + Shared RotationBackingState
# ===========================================================================

rep_once(
    mm,
    """    uint32_t _lastSyncedSeed;
    BOOL _faulted;                // Permanently YES after ANY unretired GPU fence -> never reusable!
}
@end""",
    """    uint32_t _lastSyncedSeed;
    BOOL _faulted;                // Permanently YES after ANY unretired GPU fence -> never reusable!
    // W51-S32 (G8-07): FoXLinne YCbCr->RGBA8 converted shadow fields
    uint8_t _ycbcrConvertMode;    // 0=raw plane, 1=420v->RGBA8, 2=420f->RGBA8, 3=P010v->RGBA8, 4=P010f->RGBA8
    uint8_t _ycbcrMatrix;         // 0=BT.601, 1=BT.709, 2=BT.2020
    uint32_t _ycbcrWidth;
    uint32_t _ycbcrHeight;
    uint64_t _ycbcrP0Rel;
    size_t _ycbcrP0Bpr;
    size_t _ycbcrP0Height;
    uint64_t _ycbcrP1Rel;
    size_t _ycbcrP1Bpr;
    size_t _ycbcrP1Height;
}
@end

// W51-S32 (G8-07): Bi-planar YCbCr -> RGBA8 conversion helpers (ported from FoXLinne-NativeMetal)
static inline BOOL nm_v2_iosurface_is_biplanar_ycbcr(IOSurfaceRef surf) {
    if (!surf || IOSurfaceGetPlaneCount(surf) != 2) return NO;
    const OSType fcc = IOSurfaceGetPixelFormat(surf);
    return (fcc == 0x34323076u /* '420v' */ ||
            fcc == 0x34323066u /* '420f' */ ||
            fcc == 0x78343230u /* 'x420' */ ||
            fcc == 0x78663230u /* 'xf20' */);
}

static inline uint8_t nm_v2_ycbcr_matrix_from_iosurface(IOSurfaceRef surf) {
    if (!surf) return 0u;
    CFTypeRef val = IOSurfaceCopyValue(surf, CFSTR("IOSurfaceYCbCrMatrix"));
    uint8_t mat = 0u;
    if (val) {
        if (CFGetTypeID(val) == CFStringGetTypeID()) {
            CFStringRef s = (CFStringRef)val;
            if (CFEqual(s, CFSTR("ITU_R_709_2"))) mat = 1u;
            else if (CFEqual(s, CFSTR("ITU_R_2020"))) mat = 2u;
        }
        CFRelease(val);
    }
    return mat;
}

static inline uint8_t nm_v2_clamp_u8(int32_t v) {
    return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}

static BOOL nm_v2_convert_ycbcr_2plane_to_rgba8(
    const uint8_t *surfBase, size_t allocSize,
    uint8_t mode, uint8_t matrix,
    uint32_t width, uint32_t height,
    uint64_t p0Rel, size_t p0Bpr, size_t p0Height,
    uint64_t p1Rel, size_t p1Bpr, size_t p1Height,
    uint8_t *dstBase, uint32_t dstBpr, uint64_t dstBufSize) {
    if (!surfBase || !dstBase || width == 0u || height == 0u || p0Height == 0u || p1Height == 0u) return NO;
    const BOOL is10Bit = (mode == 3u || mode == 4u);
    const BOOL isFull = (mode == 2u || mode == 4u);
    const size_t p0RowMin = (size_t)width * (is10Bit ? 2u : 1u);
    const uint32_t uvW = (width + 1u) >> 1u;
    const uint32_t uvH = (height + 1u) >> 1u;
    const size_t p1RowMin = (size_t)uvW * (is10Bit ? 4u : 2u);
    const size_t dstRowBytes = (size_t)width * 4u;
    if (p0Bpr < p0RowMin || p1Bpr < p1RowMin || (size_t)dstBpr < dstRowBytes) return NO;
    if ((uint64_t)height > (uint64_t)p0Height || (uint64_t)uvH > (uint64_t)p1Height) return NO;
    const uint64_t p0Need = (uint64_t)(height - 1u) * (uint64_t)p0Bpr + (uint64_t)p0RowMin;
    const uint64_t p1Need = (uint64_t)(uvH - 1u) * (uint64_t)p1Bpr + (uint64_t)p1RowMin;
    if (p0Rel > (uint64_t)allocSize || p0Need > (uint64_t)allocSize - p0Rel) return NO;
    if (p1Rel > (uint64_t)allocSize || p1Need > (uint64_t)allocSize - p1Rel) return NO;
    if ((uint64_t)height * (uint64_t)dstBpr > dstBufSize) return NO;

    int32_t kY, yOff, kRV, kGU, kGV, kBU;
    if (isFull) {
        kY = 1024; yOff = 0;
        if (matrix == 1u) {        // BT.709 full
            kRV = 1613; kGU = 192; kGV = 479; kBU = 1900;
        } else if (matrix == 2u) { // BT.2020 full
            kRV = 1510; kGU = 169; kGV = 585; kBU = 1927;
        } else {                   // BT.601 full
            kRV = 1436; kGU = 352; kGV = 731; kBU = 1815;
        }
    } else {
        kY = 1192; yOff = 16;
        if (matrix == 1u) {        // BT.709 video
            kRV = 1836; kGU = 218; kGV = 546; kBU = 2163;
        } else if (matrix == 2u) { // BT.2020 video
            kRV = 1719; kGU = 192; kGV = 666; kBU = 2193;
        } else {                   // BT.601 video
            kRV = 1634; kGU = 401; kGV = 833; kBU = 2066;
        }
    }

    const uint8_t *yPlane = surfBase + p0Rel;
    const uint8_t *uvPlane = surfBase + p1Rel;
    const size_t padBytes = (size_t)dstBpr - dstRowBytes;
    for (uint32_t y = 0u; y < height; ++y) {
        const uint8_t *yRow = yPlane + (size_t)y * p0Bpr;
        const uint8_t *uvRow = uvPlane + (size_t)(y >> 1u) * p1Bpr;
        uint8_t *dst = dstBase + (size_t)y * (size_t)dstBpr;
        if (!is10Bit) {
            uint32_t x = 0u;
            for (; x + 1u < width; x += 2u) {
                const uint8_t *uv = uvRow + x;
                const int32_t cb = (int32_t)uv[0] - 128;
                const int32_t cr = (int32_t)uv[1] - 128;
                const int32_t dr = kRV * cr + 512;
                const int32_t dg = -kGU * cb - kGV * cr + 512;
                const int32_t db = kBU * cb + 512;
                int32_t y0 = ((int32_t)yRow[x] - yOff) * kY;
                int32_t y1 = ((int32_t)yRow[x + 1u] - yOff) * kY;
                uint8_t *p = dst + (size_t)x * 4u;
                p[0] = nm_v2_clamp_u8((y0 + dr) >> 10);
                p[1] = nm_v2_clamp_u8((y0 + dg) >> 10);
                p[2] = nm_v2_clamp_u8((y0 + db) >> 10);
                p[3] = 255u;
                p[4] = nm_v2_clamp_u8((y1 + dr) >> 10);
                p[5] = nm_v2_clamp_u8((y1 + dg) >> 10);
                p[6] = nm_v2_clamp_u8((y1 + db) >> 10);
                p[7] = 255u;
            }
            if (x < width) {
                const uint8_t *uv = uvRow + ((x >> 1u) * 2u);
                const int32_t cb = (int32_t)uv[0] - 128;
                const int32_t cr = (int32_t)uv[1] - 128;
                const int32_t y0 = ((int32_t)yRow[x] - yOff) * kY;
                uint8_t *p = dst + (size_t)x * 4u;
                p[0] = nm_v2_clamp_u8((y0 + kRV * cr + 512) >> 10);
                p[1] = nm_v2_clamp_u8((y0 - kGU * cb - kGV * cr + 512) >> 10);
                p[2] = nm_v2_clamp_u8((y0 + kBU * cb + 512) >> 10);
                p[3] = 255u;
            }
        } else {
            const uint16_t *yRow16 = (const uint16_t *)yRow;
            const uint16_t *uvRow16 = (const uint16_t *)uvRow;
            for (uint32_t x = 0u; x < width; ++x) {
                const uint32_t uvIdx = (x >> 1u) * 2u;
                const int32_t cb = (int32_t)(uvRow16[uvIdx] >> 8) - 128;
                const int32_t cr = (int32_t)(uvRow16[uvIdx + 1u] >> 8) - 128;
                const int32_t y0 = ((int32_t)(yRow16[x] >> 8) - yOff) * kY;
                uint8_t *p = dst + (size_t)x * 4u;
                p[0] = nm_v2_clamp_u8((y0 + kRV * cr + 512) >> 10);
                p[1] = nm_v2_clamp_u8((y0 - kGU * cb - kGV * cr + 512) >> 10);
                p[2] = nm_v2_clamp_u8((y0 + kBU * cb + 512) >> 10);
                p[3] = 255u;
            }
        }
        if (padBytes > 0u) {
            memset(dst + dstRowBytes, 0, padBytes);
        }
    }
    return YES;
}

// W51-S32 (G8-06 Fix A & Fix B): Shared physical backing rotation state across all
// independent IOSurface texture wrappers + immutable per-CB flush & read-sync snapshots.
@class NMV2Texture;

@interface NMV2RotationBackingState : NSObject {
@public
    os_unfair_lock _lock;
    uint64_t _backingKey;
    uint32_t _iosurfaceId;
    uint64_t _writeGen;
    uint64_t _encodedGen;
    uint64_t _completedGen;
    uint64_t _producerFence;
    uint32_t _physicalSeed;
    BOOL     _seedValid;
    uint32_t _physicalToken;
    uint8_t  _rotation;
    uint32_t _recoveryEpoch;
}
@end
@implementation NMV2RotationBackingState
- (instancetype)init {
    self = [super init];
    if (self) { _lock = OS_UNFAIR_LOCK_INIT; }
    return self;
}
@end

@interface NMV2RotationFlushRecord : NSObject {
@public
    NMV2Texture *_tex;
    NMV2RotationBackingState *_backing;
    uint64_t _allocationId;
    uint32_t _iosurfaceId;
    uint64_t _writeGeneration;
    uint64_t _encodedGeneration;
    uint64_t _producerFence;
    uint32_t _physicalToken;
    uint32_t _physicalTokenGeneration;
    uint32_t _segmentIndex;
    uint8_t  _rotation;
    uint32_t _recoveryEpoch;
}
@end
@implementation NMV2RotationFlushRecord
@end

@interface NMV2RotationReadSyncRecord : NSObject {
@public
    NMV2Texture *_tex;
    NMV2RotationBackingState *_backing;
    uint64_t _targetBackingGen;
    uint32_t _targetSeed;
}
@end
@implementation NMV2RotationReadSyncRecord
@end""",
    "MM W51-S32 YCbCr converter helpers + RotationBackingState + immutable Flush/ReadSync records",
)

# Add rotation backing map ivars & method decls on NMV2DeviceState
rep_once(
    mm,
    """    BOOL _shadowClosing;
    std::atomic<uint64_t> _diagDirectIoSurfaceImports;""",
    """    BOOL _shadowClosing;
    os_unfair_lock _rotBackingLock;
    NSMutableDictionary<NSNumber *, NMV2RotationBackingState *> *_rotBackingMap;
    std::atomic<uint64_t> _diagDirectIoSurfaceImports;""",
    "MM NMV2DeviceState _rotBackingMap ivars",
)

rep_once(
    mm,
    """- (void)_releaseShadowRoot:(NMV2IoSurfaceShadowRoot *)root;""",
    """- (NMV2IoSurfaceShadowRoot *)_acquireYCbCrConvertedShadowRootForDevice:(id<MTLDevice>)device
                                                             iosurface:(IOSurfaceRef)iosurface
                                                             physRange:(const NMV2PhysRange &)physRange
                                                           convertMode:(uint8_t)convertMode
                                                                matrix:(uint8_t)matrix
                                                                 width:(uint32_t)width
                                                                height:(uint32_t)height
                                                                 p0Rel:(uint64_t)p0Rel
                                                                 p0Bpr:(size_t)p0Bpr
                                                              p0Height:(size_t)p0Height
                                                                 p1Rel:(uint64_t)p1Rel
                                                                 p1Bpr:(size_t)p1Bpr
                                                              p1Height:(size_t)p1Height
                                                                 outRc:(int32_t *)outRc;
- (NMV2RotationBackingState *)_acquireRotationBackingForKey:(uint64_t)key
                                                iosurfaceId:(uint32_t)surfId
                                                   rotation:(uint8_t)rot
                                                  physToken:(uint32_t)physTok;
- (void)_releaseShadowRoot:(NMV2IoSurfaceShadowRoot *)root;""",
    "MM NMV2DeviceState YCbCr converted shadow & RotationBacking decls",
)

# Initialize _rotBackingLock / _rotBackingMap in NMV2DeviceState init
rep_once(
    mm,
    """    _liveShadowRoots = [[NSMutableArray alloc] init];""",
    """    _liveShadowRoots = [[NSMutableArray alloc] init];
    _rotBackingLock = OS_UNFAIR_LOCK_INIT;
    _rotBackingMap = [[NSMutableDictionary alloc] init];""",
    "MM NMV2DeviceState init _rotBackingMap",
)

# Skip converted YCbCr shadow roots in raw _acquireShadowRootForDevice matching
rep_once(
    mm,
    """        for (NMV2IoSurfaceShadowRoot *r in _liveShadowRoots) {
            if (!r || r->_faulted || r->_state == NMV2IoSurfaceShadowRootStateDestroying) continue;
            if (!nm_v2_phys_ranges_overlap(r->_physRange, physRange)) continue;""",
    """        for (NMV2IoSurfaceShadowRoot *r in _liveShadowRoots) {
            if (!r || r->_faulted || r->_state == NMV2IoSurfaceShadowRootStateDestroying) continue;
            if (r->_ycbcrConvertMode != 0u) continue;
            if (!nm_v2_phys_ranges_overlap(r->_physRange, physRange)) continue;""",
    "MM _acquireShadowRootForDevice skips YCbCr converted roots",
)

# Implement _acquireYCbCrConvertedShadowRootForDevice and _acquireRotationBackingForKey
rep_once(
    mm,
    """- (void)_releaseShadowRoot:(NMV2IoSurfaceShadowRoot *)root {""",
    """- (NMV2RotationBackingState *)_acquireRotationBackingForKey:(uint64_t)key
                                                iosurfaceId:(uint32_t)surfId
                                                   rotation:(uint8_t)rot
                                                  physToken:(uint32_t)physTok {
    NSNumber *kObj = @(key);
    NMV2RotationBackingState *bs = nil;
    os_unfair_lock_lock(&_rotBackingLock);
    if (!_rotBackingMap) _rotBackingMap = [[NSMutableDictionary alloc] init];
    bs = _rotBackingMap[kObj];
    if (!bs) {
        if (_rotBackingMap.count > 2048u) {
            [_rotBackingMap removeAllObjects];
        }
        bs = [[NMV2RotationBackingState alloc] init];
        bs->_backingKey = key;
        bs->_iosurfaceId = surfId;
        bs->_rotation = rot;
        bs->_physicalToken = physTok;
        _rotBackingMap[kObj] = bs;
    } else {
        os_unfair_lock_lock(&bs->_lock);
        if (physTok != 0u) bs->_physicalToken = physTok;
        if (rot != 0u) bs->_rotation = rot;
        os_unfair_lock_unlock(&bs->_lock);
    }
    os_unfair_lock_unlock(&_rotBackingLock);
    return bs;
}

- (NMV2IoSurfaceShadowRoot *)_acquireYCbCrConvertedShadowRootForDevice:(id<MTLDevice>)device
                                                             iosurface:(IOSurfaceRef)iosurface
                                                             physRange:(const NMV2PhysRange &)physRange
                                                           convertMode:(uint8_t)convertMode
                                                                matrix:(uint8_t)matrix
                                                                 width:(uint32_t)width
                                                                height:(uint32_t)height
                                                                 p0Rel:(uint64_t)p0Rel
                                                                 p0Bpr:(size_t)p0Bpr
                                                              p0Height:(size_t)p0Height
                                                                 p1Rel:(uint64_t)p1Rel
                                                                 p1Bpr:(size_t)p1Bpr
                                                              p1Height:(size_t)p1Height
                                                                 outRc:(int32_t *)outRc {
    if (outRc) *outRc = NM_V2_OK;
    if (!_dev || !iosurface || convertMode == 0u || width == 0u || height == 0u ||
        p0Bpr == 0u || p0Height == 0u || p1Bpr == 0u || p1Height == 0u || physRange.byteExtent == 0ULL) {
        if (outRc) *outRc = NM_V2_ERR_INVALID_ARG;
        _diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
        return nil;
    }
    const uint64_t rawRow64 = (uint64_t)width * 4ULL;
    const uint64_t shadowBpr64 = (rawRow64 + 63ULL) & ~63ULL;
    if (shadowBpr64 == 0ULL || shadowBpr64 > UINT32_MAX ||
        (uint64_t)height > (UINT64_MAX - 4095ULL) / shadowBpr64) {
        if (outRc) *outRc = NM_V2_ERR_INVALID_ARG;
        _diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
        return nil;
    }
    const uint32_t shadowBpr = (uint32_t)shadowBpr64;
    const uint64_t shadowViewBytes = shadowBpr64 * (uint64_t)height;
    const uint64_t shadowAllocBytes = (shadowViewBytes + 4095ULL) & ~4095ULL;
    const uint64_t maxBo = _devInfo.max_bo_bytes ? _devInfo.max_bo_bytes : (512ULL * 1024ULL * 1024ULL);
    if (shadowAllocBytes == 0ULL || shadowAllocBytes > maxBo) {
        if (outRc) *outRc = NM_V2_ERR_INVALID_ARG;
        _diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
        return nil;
    }

    NMV2IoSurfaceShadowRoot *placeholder = nil;
    [_shadowCond lock];
    for (;;) {
        if (_shadowClosing || [self _hasFaultedDirectRangeOverlappingLocked:physRange]) {
            [_shadowCond unlock];
            if (outRc) *outRc = NM_V2_ERR_FAULT;
            _diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
            return nil;
        }
        BOOL waitCreating = NO;
        NMV2IoSurfaceShadowRoot *matched = nil;
        for (NMV2IoSurfaceShadowRoot *r in _liveShadowRoots) {
            if (!r || r->_faulted || r->_state == NMV2IoSurfaceShadowRootStateDestroying) continue;
            if (r->_ycbcrConvertMode != convertMode) continue;
            const BOOL sameSurface =
                (physRange.iosurfaceId != 0u && r->_physRange.iosurfaceId == physRange.iosurfaceId) ||
                (physRange.iosurfaceId == 0u && r->_physRange.iosurfaceId == 0u &&
                 physRange.fallbackSurfPtr != 0ULL &&
                 r->_physRange.fallbackSurfPtr == physRange.fallbackSurfPtr);
            if (!sameSurface) continue;
            if (r->_state == NMV2IoSurfaceShadowRootStateCreating) {
                waitCreating = YES;
                break;
            }
            if (r->_ycbcrMatrix == matrix &&
                r->_ycbcrWidth == width && r->_ycbcrHeight == height &&
                r->_ycbcrP0Rel == p0Rel && r->_ycbcrP0Bpr == p0Bpr && r->_ycbcrP0Height == p0Height &&
                r->_ycbcrP1Rel == p1Rel && r->_ycbcrP1Bpr == p1Bpr && r->_ycbcrP1Height == p1Height) {
                matched = r;
                break;
            }
        }
        if (waitCreating) {
            [_shadowCond wait];
            continue;
        }
        if (matched) {
            matched->_refCount += 1u;
            [_shadowCond unlock];
            _diagShadowHitCount.fetch_add(1ULL, std::memory_order_relaxed);
            return matched;
        }
        placeholder = [[NMV2IoSurfaceShadowRoot alloc] init];
        placeholder->_device = device;
        placeholder->_backendBox = _backendBox;
        CFRetain(iosurface);
        placeholder->_iosurface = iosurface;
        placeholder->_physRange = physRange;
        placeholder->_plane = 0;
        placeholder->_slice = 0;
        placeholder->_origBpr = (size_t)rawRow64;
        placeholder->_planeHeight = (size_t)height;
        placeholder->_lastRowCopyBytes = (size_t)rawRow64;
        placeholder->_shadowBpr = shadowBpr;
        placeholder->_shadowViewBytes = shadowViewBytes;
        placeholder->_shadowAllocBytes = shadowAllocBytes;
        placeholder->_ycbcrConvertMode = convertMode;
        placeholder->_ycbcrMatrix = matrix;
        placeholder->_ycbcrWidth = width;
        placeholder->_ycbcrHeight = height;
        placeholder->_ycbcrP0Rel = p0Rel;
        placeholder->_ycbcrP0Bpr = p0Bpr;
        placeholder->_ycbcrP0Height = p0Height;
        placeholder->_ycbcrP1Rel = p1Rel;
        placeholder->_ycbcrP1Bpr = p1Bpr;
        placeholder->_ycbcrP1Height = p1Height;
        placeholder->_state = NMV2IoSurfaceShadowRootStateCreating;
        placeholder->_refCount = 0u;
        placeholder->_boGeneration = _nextShadowBoGen++;
        [_liveShadowRoots addObject:placeholder];
        { const uint32_t _nmShadowCnt = (uint32_t)_liveShadowRoots.count; _liveShadowRootCount.store(_nmShadowCnt, std::memory_order_release); if (_backendBox) { os_unfair_lock_lock(&_backendBox->_didModifyFastLock); _backendBox->_liveShadowRootCount.store(_nmShadowCnt, std::memory_order_release); os_unfair_lock_unlock(&_backendBox->_didModifyFastLock); } }
        [_shadowCond unlock];
        break;
    }

    NmV2ResourceInfo boInfo{};
    uint32_t actualAccess = 3u;
    const int32_t arc = nm_v2_resource_alloc_ex(
        _dev, NM_RES_BUFFER, shadowAllocBytes, 4096, NM_FMT_NONE, NM_LAYOUT_LINEAR,
        (uint32_t)std::min<uint64_t>(shadowAllocBytes, UINT32_MAX), 1u,
        shadowBpr, 0ULL, 3u, &actualAccess, &boInfo);
    if (arc != NM_V2_OK || boInfo.token_id == 0 || boInfo.gpu_va == 0ULL || !boInfo.cpu_ptr) {
        if (boInfo.token_id != 0) {
            nm_v2_resource_destroy(_dev, boInfo.token_id, boInfo.token_generation,
                                   boInfo.token_kind, boInfo.token_flags);
        }
        IOSurfaceRef surfToRelease = nullptr;
        [_shadowCond lock];
        surfToRelease = placeholder->_iosurface;
        placeholder->_iosurface = nullptr;
        placeholder->_state = NMV2IoSurfaceShadowRootStateDestroying;
        [_liveShadowRoots removeObjectIdenticalTo:placeholder];
        { const uint32_t _nmShadowCnt = (uint32_t)_liveShadowRoots.count; _liveShadowRootCount.store(_nmShadowCnt, std::memory_order_release); if (_backendBox) { os_unfair_lock_lock(&_backendBox->_didModifyFastLock); _backendBox->_liveShadowRootCount.store(_nmShadowCnt, std::memory_order_release); os_unfair_lock_unlock(&_backendBox->_didModifyFastLock); } }
        [_shadowCond broadcast];
        [_shadowCond unlock];
        if (surfToRelease) CFRelease(surfToRelease);
        if (outRc) *outRc = (arc != NM_V2_OK) ? arc : NM_V2_ERR_BACKEND;
        _diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
        return nil;
    }

    memset(boInfo.cpu_ptr, 0, (size_t)shadowAllocBytes);

    BOOL closingOrFaultRace = NO;
    [_shadowCond lock];
    if (_shadowClosing || [self _hasFaultedDirectRangeOverlappingLocked:physRange]) {
        closingOrFaultRace = YES;
        placeholder->_state = NMV2IoSurfaceShadowRootStateDestroying;
        [_liveShadowRoots removeObjectIdenticalTo:placeholder];
        { const uint32_t _nmShadowCnt = (uint32_t)_liveShadowRoots.count; _liveShadowRootCount.store(_nmShadowCnt, std::memory_order_release); if (_backendBox) { os_unfair_lock_lock(&_backendBox->_didModifyFastLock); _backendBox->_liveShadowRootCount.store(_nmShadowCnt, std::memory_order_release); os_unfair_lock_unlock(&_backendBox->_didModifyFastLock); } }
    } else {
        placeholder->_res = boInfo;
        placeholder->_state = NMV2IoSurfaceShadowRootStateActive;
        placeholder->_refCount = 1u;
    }
    [_shadowCond broadcast];
    [_shadowCond unlock];

    if (closingOrFaultRace) {
        nm_v2_resource_destroy(_dev, boInfo.token_id, boInfo.token_generation,
                               boInfo.token_kind, boInfo.token_flags);
        if (placeholder->_iosurface) {
            CFRelease(placeholder->_iosurface);
            placeholder->_iosurface = nullptr;
        }
        if (outRc) *outRc = NM_V2_ERR_FAULT;
        _diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
        return nil;
    }
    _diagShadowAllocCount.fetch_add(1ULL, std::memory_order_relaxed);
    _diagShadowAllocBytes.fetch_add(shadowAllocBytes, std::memory_order_relaxed);
    return placeholder;
}

- (void)_releaseShadowRoot:(NMV2IoSurfaceShadowRoot *)root {""",
    "MM NMV2DeviceState _acquireRotationBackingForKey and _acquireYCbCrConvertedShadowRootForDevice",
)

# Shadow upload & writeback support for converted YCbCr
rep_once(
    mm,
    """            BOOL needsUpload = NO;
            [_shadowCond lock];
            needsUpload = !r->_shadowHasValidData || (curSeed != r->_lastSyncedSeed) || hasDirectAlias;
            [_shadowCond unlock];
            BOOL copyOk = YES;
            if (needsUpload) {
                void *surfBase = IOSurfaceGetBaseAddress(r->_iosurface);
                const size_t allocSize = IOSurfaceGetAllocSize(r->_iosurface);
                if (!surfBase || !r->_res.cpu_ptr ||""",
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
                } else if (!surfBase || !r->_res.cpu_ptr ||""",
    "MM shadow upload YCbCr->RGBA8 conversion",
)

rep_once(
    mm,
    """        if ((e->_accessFlags & kNMV2ShadowAccessShadowWrite) != 0u) {
            // Wait for any pre-existing async direct readers/writers on this physical range""",
    """        if ((e->_accessFlags & kNMV2ShadowAccessShadowWrite) != 0u && r->_ycbcrConvertMode == 0u) {
            // Wait for any pre-existing async direct readers/writers on this physical range""",
    "MM shadow writeback skips converted YCbCr roots",
)

# ===========================================================================
# PART 3: NMV2Texture & NMV2CommandBuffer Rotation Ivars (Fix A, B, D)
# ===========================================================================

rep_once(
    mm,
    """    uint64_t _rotAllocId;        // W51-S31: unique rotated surface binding id for 4-point ring probe""",
    """    uint64_t _rotAllocId;        // W51-S31: unique rotated surface binding id for 4-point ring probe
    NMV2RotationBackingState *_rotBacking;  // W51-S32 Fix A: shared physical backing state
    uint64_t _rotImportedPhysGen;           // W51-S32 Fix A/D: backing gen confirmed synced into this shadow BO
    uint64_t _rotReadSyncEncodedGen;        // W51-S32 Fix D: backing gen encoded for fwdRot read-sync
    uint32_t _rotReadSyncEncodedSeed;       // W51-S32 Fix D: IOSurface seed encoded for fwdRot read-sync
    uint64_t _rotLocalWriteGen;             // W51-S32 Fix A: this wrapper's latest logical write gen""",
    "MM NMV2Texture W51-S32 Fix A/D ivars",
)

rep_once(
    mm,
    """    NSMutableArray<NMV2Texture *> *_rotDirtyTextures;
    NSMutableArray<NMV2Texture *> *_rotFlushedInCb; // W51-S31: flushed in this CB, publish seed post-retire""",
    """    NSMutableArray<NMV2Texture *> *_rotDirtyTextures;
    NSMutableArray<NMV2RotationFlushRecord *> *_rotFlushedRecords;  // W51-S32 Fix B: immutable flush snapshots
    NSMutableArray<NMV2RotationReadSyncRecord *> *_rotReadSyncRecs; // W51-S32 Fix D: deferred read-sync retire
    uint32_t _rotSegSeq;                                            // W51-S32 Fix B: segment counter""",
    "MM NMV2CommandBuffer W51-S32 immutable flush & read-sync record arrays",
)

# ===========================================================================
# PART 4: GLIR iPadOS 17.7 (21H461) Search Paths (G7-02)
# ===========================================================================

rep_once(
    mm,
    """        for (const char *fb : {"32023", "32024", "32025"}) {
            if (std::find(vers.begin(), vers.end(), fb) == vers.end()) vers.emplace_back(fb);
        }
        vers.emplace_back(""); // Unversioned GPUCompiler / OpenGLES.framework fallback (iPadOS)""",
    """        for (const char *fb : {"32023", "31001", "A", "32023.1", "32024", "32025"}) {
            if (std::find(vers.begin(), vers.end(), fb) == vers.end()) vers.emplace_back(fb);
        }
        vers.emplace_back(""); // Unversioned GPUCompiler / OpenGLES.framework fallback (iPadOS)""",
    "MM G7-02 expand GPUCompiler version list for 21H461",
)

rep_once(
    mm,
    """            std::string llvmPath = v.empty()
                ? "/System/Library/PrivateFrameworks/GPUCompiler.framework/Libraries/libLLVM.dylib"
                : ("/System/Library/PrivateFrameworks/GPUCompiler.framework/Versions/" + v + "/Libraries/libLLVM.dylib");
            void *candLlvm = dlopen(llvmPath.c_str(), RTLD_NOW | RTLD_LOCAL);
            if (!candLlvm) continue;""",
    """            std::vector<std::string> llvmCands;
            if (v.empty()) {
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/Libraries/libLLVM.dylib");
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/libLLVM.dylib");
                llvmCands.push_back("/System/Library/Frameworks/OpenGLES.framework/libLLVM.dylib");
            } else {
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/Versions/" + v + "/Libraries/libLLVM.dylib");
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/Versions/" + v + "/libLLVM.dylib");
            }
            void *candLlvm = nullptr;
            for (const auto &lp : llvmCands) {
                candLlvm = dlopen(lp.c_str(), RTLD_NOW | RTLD_LOCAL);
                if (candLlvm) break;
            }
            if (!candLlvm) continue;""",
    "MM G7-02 probe multiple iPadOS libLLVM.dylib candidate paths",
)

# ===========================================================================
# PART 5: NMV2Texture Rotation Methods + getBytes (Fix P1) + newTextureView
# ===========================================================================

rep_once(
    mm,
    """- (BOOL)_nmv2NeedsRotationReadSync {
    if (_iosRotation == 0u || !_iosurface) return NO;
    if (!_rotSeedValid) return YES; // W51-S20
    return IOSurfaceGetSeed(_iosurface) != _rotLastSyncedSeed;
}
- (void)_nmv2MarkRotationSeedSynced {
    _rotLastSyncedSeed = _iosurface ? IOSurfaceGetSeed(_iosurface) : 0u;
    _rotSeedValid = YES;
}
- (void)_nmv2MarkRotationShadowDirty {
    if (_iosRotation != 0u) {
        _rotWriteGen += 1ULL;
        _rotShadowDirty = YES;
    }
}""",
    """- (BOOL)_nmv2NeedsRotationReadSync {
    if (_iosRotation == 0u || !_iosurface) return NO;
    const uint32_t curSeed = IOSurfaceGetSeed(_iosurface);
    uint64_t bComp = 0ULL;
    if (_rotBacking) {
        os_unfair_lock_lock(&_rotBacking->_lock);
        bComp = _rotBacking->_completedGen;
        os_unfair_lock_unlock(&_rotBacking->_lock);
        // W51-S32 Fix A/D: If another wrapper retired a newer physical write than what this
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
    }
    return NO;
}
- (void)_nmv2MarkRotationSeedSynced {
    // W51-S32 Fix D: Called only after GPU retire (or CPU sync completion), never at encode time.
    _rotLastSyncedSeed = _iosurface ? IOSurfaceGetSeed(_iosurface) : 0u;
    _rotSeedValid = YES;
}
- (void)_nmv2MarkRotationShadowDirty {
    if (_iosRotation != 0u) {
        uint64_t newGen = 0ULL;
        if (_rotBacking) {
            os_unfair_lock_lock(&_rotBacking->_lock);
            _rotBacking->_writeGen += 1ULL;
            newGen = _rotBacking->_writeGen;
            os_unfair_lock_unlock(&_rotBacking->_lock);
        } else {
            newGen = _rotWriteGen + 1ULL;
        }
        _rotWriteGen = newGen;
        _rotLocalWriteGen = newGen;
        _rotShadowDirty = YES;
    }
}""",
    "MM NMV2Texture W51-S32 Fix A/D shared backing read-sync & dirty tracking",
)

# Fix P1: getBytes: on rotated textures & converted YCbCr skip
rep_once(
    mm,
    """    if (_iosurfaceShadowRoot && _iosRotation == 0u) {
        // #510: Read directly from the real IOSurface after acquiring the shadow root reservation""",
    """    if (_iosurfaceShadowRoot && _iosurfaceShadowRoot->_ycbcrConvertMode != 0u) {
        return;
    }
    if (_iosRotation != 0u && _iosurface && level == 0 && slice == 0 &&
        region.origin.z == 0 && region.size.depth == 1 && bw == 1u && bh == 1u &&
        (bpp == 1u || bpp == 2u || bpp == 4u || bpp == 8u)) {
        // W51-S32 Fix P1: Check whether logical shadow BO is stale relative to physical IOSurface;
        // if so (and no pending local write), remap directly from physical IOSurface so getBytes:
        // never returns stale rotated shadow bytes!
        NMV2Texture *canon = self;
        while (canon->_parentTexture) canon = canon->_parentTexture;
        const BOOL hasPendingLocal = (canon->_rotShadowDirty || canon->_rotLocalWriteGen > canon->_rotCompletedGen);
        if (!hasPendingLocal && [canon _nmv2NeedsRotationReadSync]) {
            gNmv2RotCntStaleShadowRead.fetch_add(1u, std::memory_order_relaxed);
            nm_v2_rot_ring_emit(kNMV2RotEvDump, canon->_rotAllocId, IOSurfaceGetID(_iosurface),
                                canon->_rotPhysRes.token_id, _iosRotation, (uint8_t)_iosurfacePlane,
                                (uint16_t)lw, (uint16_t)lh, canon->_rotImportedPhysGen,
                                canon->_rotBacking ? canon->_rotBacking->_completedGen : 0ULL,
                                0ULL, 1u, 1u);
            if (IOSurfaceLock(_iosurface, kIOSurfaceLockReadOnly, nullptr) == kIOReturnSuccess) {
                const size_t pc = IOSurfaceGetPlaneCount(_iosurface);
                const uint8_t *pBase = (const uint8_t *)((pc > 0)
                    ? IOSurfaceGetBaseAddressOfPlane(_iosurface, _iosurfacePlane)
                    : IOSurfaceGetBaseAddress(_iosurface));
                const size_t pBpr = (pc > 0)
                    ? IOSurfaceGetBytesPerRowOfPlane(_iosurface, _iosurfacePlane)
                    : IOSurfaceGetBytesPerRow(_iosurface);
                const size_t pH = (pc > 0)
                    ? IOSurfaceGetHeightOfPlane(_iosurface, _iosurfacePlane)
                    : IOSurfaceGetHeight(_iosurface);
                const size_t pW = (pc > 0)
                    ? IOSurfaceGetWidthOfPlane(_iosurface, _iosurfacePlane)
                    : IOSurfaceGetWidth(_iosurface);
                if (pBase && pBpr >= pW * bpp && pW > 0 && pH > 0) {
                    const uint8_t r = _iosRotation & 3u;
                    uint8_t *dstOut = (uint8_t *)pixelBytes;
                    for (NSUInteger dy = 0; dy < region.size.height; ++dy) {
                        const NSUInteger ly = region.origin.y + dy;
                        uint8_t *dstRow = dstOut + dy * dstStride;
                        for (NSUInteger dx = 0; dx < region.size.width; ++dx) {
                            const NSUInteger lx = region.origin.x + dx;
                            NSUInteger px = lx, py = ly;
                            if (r == 1u) {        // 90 deg
                                px = (pW > 0 && ly < pW) ? (pW - 1u - ly) : 0u;
                                py = (lx < pH) ? lx : 0u;
                            } else if (r == 2u) { // 180 deg
                                px = (lx < pW) ? (pW - 1u - lx) : 0u;
                                py = (ly < pH) ? (pH - 1u - ly) : 0u;
                            } else if (r == 3u) { // 270 deg
                                px = (ly < pW) ? ly : 0u;
                                py = (lx < pH) ? (pH - 1u - lx) : 0u;
                            }
                            if (px < pW && py < pH) {
                                memcpy(dstRow + dx * bpp, pBase + py * pBpr + px * bpp, bpp);
                            }
                        }
                    }
                    IOSurfaceUnlock(_iosurface, kIOSurfaceLockReadOnly, nullptr);
                    return;
                }
                IOSurfaceUnlock(_iosurface, kIOSurfaceLockReadOnly, nullptr);
            }
        }
    }
    if (_iosurfaceShadowRoot && _iosRotation == 0u) {
        // #510: Read directly from the real IOSurface after acquiring the shadow root reservation""",
    "MM getBytes: W51-S32 Fix P1 rotated physical fallback & YCbCr skip",
)

# Converted YCbCr view support in newTextureViewWithPixelFormat:
rep_once(
    mm,
    """    const uint16_t viewFmt = isX32Stencil8View
        ? (uint16_t)NM_FMT_STENCIL8
        : (isD32PlaneView ? (uint16_t)NM_FMT_DEPTH32_FLOAT
                          : nm_v2_map_mtl_pixel_format((uint64_t)pixelFormat));""",
    """    const BOOL isConvertedYCbCrView =
        (_iosurfaceShadowRoot != nil && _iosurfaceShadowRoot->_ycbcrConvertMode != 0u &&
         ((uint64_t)pixelFormat == 500ULL || (uint64_t)pixelFormat == 505ULL ||
          (uint64_t)pixelFormat == 520ULL || (uint64_t)pixelFormat == 525ULL));
    const uint16_t viewFmt = isX32Stencil8View
        ? (uint16_t)NM_FMT_STENCIL8
        : (isD32PlaneView ? (uint16_t)NM_FMT_DEPTH32_FLOAT
                          : (isConvertedYCbCrView
                                 ? (((uint64_t)pixelFormat == 520ULL || (uint64_t)pixelFormat == 525ULL)
                                        ? (uint16_t)NM_FMT_RGBA8_UNORM_SRGB
                                        : (uint16_t)NM_FMT_RGBA8_UNORM)
                                 : nm_v2_map_mtl_pixel_format((uint64_t)pixelFormat)));""",
    "MM newTextureViewWithPixelFormat supports converted YCbCr 500/505/520/525 views",
)

# ===========================================================================
# PART 6: NMV2CommandBuffer Rotation Core (Fix A, B, C, D + Ring Buffer)
# ===========================================================================

rep_once(
    mm,
    """- (void)_nmv2EnsureRotationReadSync:(NMV2Texture *)tex {
    if (!tex || !_batch || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0 || tex->_res.token_id == 0) return;
    // W51-S31: canonicalize rotation generation & seed tracking on root texture.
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
    // W51-S31: advance canonical write generation & queue flush strictly AFTER write succeeds.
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
    """- (void)_nmv2EnsureRotationReadSync:(NMV2Texture *)tex {
    if (!tex || !_batch || tex->_iosRotation == 0u || tex->_res.token_id == 0) return;
    if (tex->_rotPhysRes.token_id == 0) {
        gNmv2RotCntMissingPhysView.fetch_add(1u, std::memory_order_relaxed);
        return;
    }
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    // W51-S32 Fix A/D: Do not overwrite THIS wrapper's logical shadow BO while it has
    // unretired local writes. If a DIFFERENT wrapper has un-flushed writes on the shared
    // backing, flush our own dirty list first (if any) and note the cross-wrapper hazard.
    if (canon->_rotShadowDirty || canon->_rotLocalWriteGen > canon->_rotCompletedGen) return;
    NMV2RotationBackingState *bs = canon->_rotBacking;
    uint64_t bWrite = 0ULL, bEnc = 0ULL, bComp = 0ULL;
    if (bs) {
        os_unfair_lock_lock(&bs->_lock);
        bWrite = bs->_writeGen;
        bEnc = bs->_encodedGen;
        bComp = bs->_completedGen;
        os_unfair_lock_unlock(&bs->_lock);
        if (bWrite > bEnc && _rotDirtyTextures && _rotDirtyTextures.count > 0) {
            // Another wrapper in the same CB wrote to the same backing — flush it first!
            BOOL sameBackingDirty = NO;
            for (NMV2Texture *dt in _rotDirtyTextures) {
                if (dt && dt->_rotBacking == bs) { sameBackingDirty = YES; break; }
            }
            if (sameBackingDirty) {
                [self _nmv2FlushRotationDirtyTextures];
                os_unfair_lock_lock(&bs->_lock);
                bWrite = bs->_writeGen;
                bEnc = bs->_encodedGen;
                bComp = bs->_completedGen;
                os_unfair_lock_unlock(&bs->_lock);
            }
        }
        if (bWrite > bComp) {
            gNmv2RotCntPhysReadBeforeFlush.fetch_add(1u, std::memory_order_relaxed);
            nm_v2_rot_ring_emit(kNMV2RotEvDump, canon->_rotAllocId,
                                canon->_iosurface ? IOSurfaceGetID(canon->_iosurface) : 0u,
                                canon->_rotPhysRes.token_id, canon->_iosRotation,
                                (uint8_t)canon->_iosurfacePlane,
                                (uint16_t)(canon->_desc ? canon->_desc.width : 0u),
                                (uint16_t)(canon->_desc ? canon->_desc.height : 0u),
                                bWrite, bComp, 0ULL, 2u, 2u);
        }
    }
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
    const uint32_t sid = canon->_iosurface ? IOSurfaceGetID(canon->_iosurface) : 0u;
    if (rc == NM_V2_OK) {
        // W51-S32 Fix D: Record read-sync as ENCODED only; do NOT set _rotSeedValid=YES
        // until GPU retire confirms the fwdRot blit actually completed!
        const uint32_t curSeed = canon->_iosurface ? IOSurfaceGetSeed(canon->_iosurface) : 0u;
        const uint64_t targetGen = (bComp > bEnc) ? bComp : bEnc;
        canon->_rotReadSyncEncodedGen = targetGen;
        canon->_rotReadSyncEncodedSeed = curSeed;
        NMV2RotationReadSyncRecord *rrec = [[NMV2RotationReadSyncRecord alloc] init];
        rrec->_tex = canon;
        rrec->_backing = bs;
        rrec->_targetBackingGen = targetGen;
        rrec->_targetSeed = curSeed;
        if (!_rotReadSyncRecs) _rotReadSyncRecs = [[NSMutableArray alloc] init];
        [_rotReadSyncRecs addObject:rrec];
        [_retainedObjects addObject:canon];
        _hasGpuCommands = YES;
        nm_v2_rot_ring_emit(kNMV2RotEvRead, canon->_rotAllocId, sid, canon->_rotPhysRes.token_id,
                            canon->_iosRotation, (uint8_t)canon->_iosurfacePlane,
                            (uint16_t)canon->_rotPhysW, (uint16_t)canon->_rotPhysH,
                            targetGen, (uint64_t)curSeed, 0ULL, 0u, (uint8_t)fwdRot);
    } else {
        nm_v2_rot_probe_direct("ANOMALY_RR", sid, canon->_iosRotation, bWrite, bComp, (uint64_t)(int64_t)rc);
    }
}
- (void)_nmv2MarkRotationWriteTarget:(NMV2Texture *)tex {
    // W51-S32 Fix A/C: advance shared backing & wrapper write generation strictly AFTER write succeeds.
    if (!tex || tex->_iosRotation == 0u) return;
    if (tex->_rotPhysRes.token_id == 0) {
        gNmv2RotCntMissingPhysView.fetch_add(1u, std::memory_order_relaxed);
        return;
    }
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    _hasRotatedWrite = YES;
    [canon _nmv2MarkRotationShadowDirty];
    if (!_rotDirtyTextures) _rotDirtyTextures = [[NSMutableArray alloc] init];
    if (![_rotDirtyTextures containsObject:canon]) {
        [_rotDirtyTextures addObject:canon];
    }
    const uint32_t sid = canon->_iosurface ? IOSurfaceGetID(canon->_iosurface) : 0u;
    nm_v2_rot_ring_emit(kNMV2RotEvWrite, canon->_rotAllocId, sid, canon->_rotPhysRes.token_id,
                        canon->_iosRotation, (uint8_t)canon->_iosurfacePlane,
                        (uint16_t)(canon->_desc ? canon->_desc.width : 0u),
                        (uint16_t)(canon->_desc ? canon->_desc.height : 0u),
                        canon->_rotWriteGen, canon->_rotEncodedGen, 0ULL, _rotSegSeq, 0u);
}
- (void)_nmv2FlushRotationDirtyTextures {
    if (!_batch || !_rotDirtyTextures || _rotDirtyTextures.count == 0) return;
    NSArray<NMV2Texture *> *dirty = [_rotDirtyTextures copy];
    NSMutableArray<NMV2Texture *> *remaining = nil;
    const uint32_t curSeg = _rotSegSeq;
    for (NMV2Texture *tex in dirty) {
        if (!tex || tex->_iosRotation == 0u || tex->_res.token_id == 0) continue;
        if (tex->_rotPhysRes.token_id == 0) {
            gNmv2RotCntMissingPhysView.fetch_add(1u, std::memory_order_relaxed);
            continue;
        }
        const uint64_t snapWriteGen = tex->_rotLocalWriteGen ? tex->_rotLocalWriteGen : tex->_rotWriteGen;
        if (tex->_rotEncodedGen >= snapWriteGen) {
            tex->_rotShadowDirty = NO;
            continue;
        }
        // W51-S15c: H10 silicon proved Adreno A2D rotate matches _iosRotation sign directly.
        const uint32_t invRot = (uint32_t)(tex->_iosRotation & 3u);
        const uint32_t logW = (uint32_t)(tex->_desc ? tex->_desc.width : 0);
        const uint32_t logH = (uint32_t)(tex->_desc ? tex->_desc.height : 0);
        if (logW == 0 || logH == 0) continue;
        const uint32_t sid = tex->_iosurface ? IOSurfaceGetID(tex->_iosurface) : 0u;
        if (tex->_iosurfaceShadowRoot) {
            std::vector<NMV2CmdPhysAccess> rotAcc;
            nm_v2_append_texture_accesses(rotAcc, tex, YES);
            if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) {
                if (!remaining) remaining = [[NSMutableArray alloc] init];
                [remaining addObject:tex];
                nm_v2_rot_probe_direct("ANOMALY_FACC", sid, tex->_iosRotation, snapWriteGen, tex->_rotEncodedGen, curSeg);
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
        if (rc == NM_V2_OK) {
            tex->_rotEncodedGen = snapWriteGen;
            tex->_rotShadowDirty = NO;
            NMV2RotationBackingState *bs = tex->_rotBacking;
            uint32_t recEpoch = 0u;
            if (bs) {
                os_unfair_lock_lock(&bs->_lock);
                if (bs->_encodedGen < snapWriteGen) bs->_encodedGen = snapWriteGen;
                recEpoch = bs->_recoveryEpoch;
                os_unfair_lock_unlock(&bs->_lock);
            }
            // W51-S32 Fix B: Record immutable snapshot for retire verification!
            NMV2RotationFlushRecord *rec = [[NMV2RotationFlushRecord alloc] init];
            rec->_tex = tex;
            rec->_backing = bs;
            rec->_allocationId = tex->_rotAllocId;
            rec->_iosurfaceId = sid;
            rec->_writeGeneration = snapWriteGen;
            rec->_encodedGeneration = snapWriteGen;
            rec->_producerFence = 0ULL;
            rec->_physicalToken = tex->_rotPhysRes.token_id;
            rec->_physicalTokenGeneration = tex->_rotPhysRes.token_generation;
            rec->_segmentIndex = curSeg;
            rec->_rotation = tex->_iosRotation;
            rec->_recoveryEpoch = recEpoch;
            if (!_rotFlushedRecords) _rotFlushedRecords = [[NSMutableArray alloc] init];
            [_rotFlushedRecords addObject:rec];
            [_retainedObjects addObject:tex];
            _hasGpuCommands = YES;
            nm_v2_rot_ring_emit(kNMV2RotEvFlush, tex->_rotAllocId, sid, tex->_rotPhysRes.token_id,
                                tex->_iosRotation, (uint8_t)tex->_iosurfacePlane,
                                (uint16_t)logW, (uint16_t)logH,
                                snapWriteGen, (uint64_t)curSeg, 0ULL, 0u, (uint8_t)invRot);
        } else {
            if (!remaining) remaining = [[NSMutableArray alloc] init];
            [remaining addObject:tex];
            nm_v2_rot_probe_direct("ANOMALY_FRC", sid, tex->_iosRotation, snapWriteGen, (uint64_t)(int64_t)rc, curSeg);
        }
    }
    if (remaining && remaining.count > 0) {
        _rotDirtyTextures = remaining;
    } else {
        [_rotDirtyTextures removeAllObjects];
    }
}
- (void)_nmv2FinalizeRotatedWritesAfterRetire:(BOOL)publishOk fence:(uint64_t)fence {
    NSArray<NMV2RotationFlushRecord *> *flushed = nil;
    NSArray<NMV2RotationReadSyncRecord *> *readSyncs = nil;
    NSUInteger unflushedCnt = 0;
    NMV2_LOCK(self) {
        if (_rotFlushedRecords && _rotFlushedRecords.count > 0) {
            flushed = [_rotFlushedRecords copy];
            [_rotFlushedRecords removeAllObjects];
        }
        if (_rotReadSyncRecs && _rotReadSyncRecs.count > 0) {
            readSyncs = [_rotReadSyncRecs copy];
            [_rotReadSyncRecs removeAllObjects];
        }
        unflushedCnt = _rotDirtyTextures ? _rotDirtyTextures.count : 0;
    }
    if (unflushedCnt > 0) {
        nm_v2_rot_probe_direct("ANOMALY_UNFL", 0u, 0u, (uint64_t)unflushedCnt, publishOk ? 1ULL : 0ULL, fence);
    }
    // W51-S32 Fix D: Finalize read-sync records strictly after GPU retire succeeds.
    if (readSyncs && readSyncs.count > 0) {
        for (NMV2RotationReadSyncRecord *rrec in readSyncs) {
            if (!rrec || !rrec->_tex) continue;
            NMV2Texture *t = rrec->_tex;
            if (publishOk) {
                if (t->_rotImportedPhysGen < rrec->_targetBackingGen) {
                    t->_rotImportedPhysGen = rrec->_targetBackingGen;
                }
                t->_rotLastSyncedSeed = rrec->_targetSeed;
                t->_rotSeedValid = YES;
            } else {
                // Retire failed: invalidate encoded read-sync so next read retries cleanly.
                t->_rotReadSyncEncodedGen = t->_rotImportedPhysGen;
                t->_rotSeedValid = NO;
            }
        }
    }
    if (!flushed || flushed.count == 0) return;
    if (!publishOk) {
        nm_v2_rot_probe_direct("ANOMALY_UNRET", flushed.firstObject->_iosurfaceId,
                               flushed.firstObject->_rotation, (uint64_t)flushed.count, 0ULL, fence);
        return;
    }
    // W51-S32 Fix B: Only confirm each record's OWN immutable _encodedGeneration!
    for (NMV2RotationFlushRecord *rec in flushed) {
        if (!rec || !rec->_tex) continue;
        NMV2Texture *tex = rec->_tex;
        NMV2RotationBackingState *bs = rec->_backing;
        const uint64_t recGen = rec->_encodedGeneration;
        if (tex->_rotCompletedGen > recGen) {
            gNmv2RotCntCompletedAhead.fetch_add(1u, std::memory_order_relaxed);
        } else {
            tex->_rotCompletedGen = recGen;
        }
        if (tex->_rotImportedPhysGen < recGen) {
            tex->_rotImportedPhysGen = recGen;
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
        if (bs) {
            os_unfair_lock_lock(&bs->_lock);
            if (bs->_completedGen > recGen) {
                gNmv2RotCntCompletedAhead.fetch_add(1u, std::memory_order_relaxed);
            } else {
                bs->_completedGen = recGen;
                bs->_producerFence = fence;
            }
            if (newSeed != 0u) {
                bs->_physicalSeed = newSeed;
                bs->_seedValid = YES;
            }
            os_unfair_lock_unlock(&bs->_lock);
        }
        nm_v2_rot_ring_emit(kNMV2RotEvDone, rec->_allocationId, rec->_iosurfaceId, rec->_physicalToken,
                            rec->_rotation, (uint8_t)tex->_iosurfacePlane,
                            (uint16_t)(tex->_desc ? tex->_desc.width : 0u),
                            (uint16_t)(tex->_desc ? tex->_desc.height : 0u),
                            recGen, (uint64_t)newSeed, fence, rec->_segmentIndex, 0u);
    }
    static std::atomic<uint32_t> sS32DoneSummary{0u};
    if (sS32DoneSummary.fetch_add(1u, std::memory_order_relaxed) < 2u) {
        NMV2RotationFlushRecord *first = flushed.firstObject;
        nm_v2_rot_probe_direct("DONE_OK", first->_iosurfaceId, first->_rotation,
                               first->_encodedGeneration, (uint64_t)flushed.count, fence);
    }
}""",
    "MM W51-S32 Fix A/B/D rotation read-sync, flush snapshot, and retire finalizer",
)

# Increment _rotSegSeq on _sealCurrentBatchSegment
rep_once(
    mm,
    """- (BOOL)_sealCurrentBatchSegment {
    NMV2DeviceState *st = nm_v2_state(_device);
    if (!st || !st->_dev || !_batch) return NO;
    [self _nmv2FlushRotationDirtyTextures];""",
    """- (BOOL)_sealCurrentBatchSegment {
    NMV2DeviceState *st = nm_v2_state(_device);
    if (!st || !st->_dev || !_batch) return NO;
    [self _nmv2FlushRotationDirtyTextures];
    _rotSegSeq += 1u;""",
    "MM W51-S32 increment _rotSegSeq on segment seal",
)

# Fix C: encodeSignalEvent: covers rotated Shadow BOs (_rotDirtyTextures / _rotFlushedRecords / _hasRotatedWrite)
rep_once(
    mm,
    """    NMV2_LOCK(self) {
        if (_status >= MTLCommandBufferStatusCommitted) return;
        for (NMV2ShadowSyncEntry *e in _curBatchShadowSyncs) {
            if (e && (e->_accessFlags & kNMV2ShadowAccessShadowWrite) != 0u) {
                hasPendingShadowWrite = YES;
                break;
            }
        }
    }""",
    """    NMV2_LOCK(self) {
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
    "MM W51-S32 Fix C encodeSignalEvent covers rotated Shadow BOs",
)

# Fix B: Retire caller checks finalRc == NM_V2_OK && tailCommitOk && allRetired && tailWbOk + handles _rotReadSyncRecs
rep_once(
    mm,
    """        if (tailReservationsHeld && st && mergedTailShadowSyncs.count > 0) {
            NSError *wbErr = nil;
            const BOOL wbOk = [st _finalizeShadowEntriesAfterRetire:mergedTailShadowSyncs
                                                           commitOk:tailCommitOk
                                                       fenceRetired:allRetired
                                                           outError:&wbErr];
            if (finalRc == NM_V2_OK && tailCommitOk && allRetired && !wbOk) {
                finalRc = wbErr ? (int32_t)wbErr.code : NM_V2_ERR_BACKEND;
                if (wbErr) {
                    NMV2_LOCK(self) {
                        if (!_error) _error = wbErr;
                    }
                }
            }
            tailReservationsHeld = NO;
        }
        if (_hasRotatedWrite || (_rotFlushedInCb && _rotFlushedInCb.count > 0) ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0)) {
            [self _nmv2FinalizeRotatedWritesAfterRetire:allRetired fence:submittedFence];
        }""",
    """        BOOL tailWbOk = YES;
        if (tailReservationsHeld && st && mergedTailShadowSyncs.count > 0) {
            NSError *wbErr = nil;
            tailWbOk = [st _finalizeShadowEntriesAfterRetire:mergedTailShadowSyncs
                                                    commitOk:tailCommitOk
                                                fenceRetired:allRetired
                                                    outError:&wbErr];
            if (finalRc == NM_V2_OK && tailCommitOk && allRetired && !tailWbOk) {
                finalRc = wbErr ? (int32_t)wbErr.code : NM_V2_ERR_BACKEND;
                if (wbErr) {
                    NMV2_LOCK(self) {
                        if (!_error) _error = wbErr;
                    }
                }
            }
            tailReservationsHeld = NO;
        }
        if (_hasRotatedWrite || (_rotFlushedRecords && _rotFlushedRecords.count > 0) ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_rotReadSyncRecs && _rotReadSyncRecs.count > 0)) {
            const BOOL rotPublishOk = (finalRc == NM_V2_OK && tailCommitOk && allRetired && tailWbOk);
            [self _nmv2FinalizeRotatedWritesAfterRetire:rotPublishOk fence:submittedFence];
        }""",
    "MM W51-S32 Fix B/D retire checks finalRc & tailWbOk before publishing rotation",
)

# Also ensure async-retire path clears/finalizes read-sync records if any existed on read-only CB
rep_once(
    mm,
    """        x1e_complete_after_retire(st, retireDone, ^{
            [self _completeWithWaitCode:asyncFinalRc
                           fenceRetired:asyncAllRetired
                            deviceState:asyncSt
                        tailShadowSyncs:nil
                   tailReservationsHeld:NO
                           tailCommitOk:tailCommitOk
                      tailDirectLeaseId:0ULL];
        });""",
    """        x1e_complete_after_retire(st, retireDone, ^{
            if (self->_rotReadSyncRecs && self->_rotReadSyncRecs.count > 0) {
                [self _nmv2FinalizeRotatedWritesAfterRetire:(asyncFinalRc == NM_V2_OK && tailCommitOk && asyncAllRetired)
                                                      fence:submittedFence];
            }
            [self _completeWithWaitCode:asyncFinalRc
                           fenceRetired:asyncAllRetired
                            deviceState:asyncSt
                        tailShadowSyncs:nil
                   tailReservationsHeld:NO
                           tailCommitOk:tailCommitOk
                      tailDirectLeaseId:0ULL];
        });""",
    "MM W51-S32 Fix D async-retire finalizes read-sync records",
)

# Fix B/D: inline commit check uses _rotFlushedRecords / _rotReadSyncRecs
rep_once(
    mm,
    """        const BOOL hasRotOrShadow = _hasRotatedWrite ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_rotFlushedInCb && _rotFlushedInCb.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);""",
    """        const BOOL hasRotOrShadow = _hasRotatedWrite ||
            (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_rotFlushedRecords && _rotFlushedRecords.count > 0) ||
            (_rotReadSyncRecs && _rotReadSyncRecs.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);""",
    "MM W51-S32 Fix B/D inline commit hasRotOrShadow check",
)

# Fix C: Blit endEncoding & Compute endEncoding flush dirty rotated textures
rep_once(
    mm,
    """    [self copyFromTexture:sourceTexture sourceSlice:0 sourceLevel:0
                toTexture:destinationTexture destinationSlice:0 destinationLevel:0
               sliceCount:slices levelCount:levels];
}
- (void)endEncoding {}""",
    """    [self copyFromTexture:sourceTexture sourceSlice:0 sourceLevel:0
                toTexture:destinationTexture destinationSlice:0 destinationLevel:0
               sliceCount:slices levelCount:levels];
}
- (void)endEncoding {
    if (_cmdBuf && _cmdBuf->_rotDirtyTextures && _cmdBuf->_rotDirtyTextures.count > 0) {
        [_cmdBuf _nmv2FlushRotationDirtyTextures]; // W51-S32 Fix C: Blit endEncoding flush
    }
}""",
    "MM W51-S32 Fix C Blit endEncoding rotation flush",
)

rep_once(
    mm,
    """- (void)endEncoding {
    for (uint32_t i = 0; i < kNMV2MaxComputeBufferSlots; ++i) {
        _boundTransientBuffers[i] = nil;
    }
}""",
    """- (void)endEncoding {
    if (_cmdBuf && _cmdBuf->_rotDirtyTextures && _cmdBuf->_rotDirtyTextures.count > 0) {
        [_cmdBuf _nmv2FlushRotationDirtyTextures]; // W51-S32 Fix C: Compute endEncoding flush
    }
    for (uint32_t i = 0; i < kNMV2MaxComputeBufferSlots; ++i) {
        _boundTransientBuffers[i] = nil;
    }
}""",
    "MM W51-S32 Fix C Compute endEncoding rotation flush",
)

# Fix P1 + Fix C on Compute: declaredResources hooks rotation & defer dirty mark until AFTER dispatch succeeds!
rep_once(
    mm,
    """                } else if ([entry->_resource isKindOfClass:[NMV2Texture class]]) {
                    nm_v2_append_texture_accesses(_scratchPhysAcc, (NMV2Texture *)entry->_resource, dw);
                }""",
    """                } else if ([entry->_resource isKindOfClass:[NMV2Texture class]]) {
                    NMV2Texture *dt = (NMV2Texture *)entry->_resource;
                    if (!dw && dt->_iosRotation != 0u && dt->_rotPhysRes.token_id != 0 && _cmdBuf) {
                        [_cmdBuf _nmv2EnsureRotationReadSync:dt]; // W51-S32 Fix P1 declaredResource read
                    }
                    nm_v2_append_texture_accesses(_scratchPhysAcc, dt, dw);
                }""",
    "MM W51-S32 Fix P1 Compute _declaredResources read-sync hook",
)

rep_once(
    mm,
    """            const uint8_t tw = texWritable ? 1u : 0u;
            pushRef(tex->_res, tw);
            if (tex->_plane1Res.token_id != 0) pushRef(tex->_plane1Res, tw);
            if (tw != 0u && tex->_iosRotation != 0u && tex->_rotPhysRes.token_id != 0 && _cmdBuf) {
                [_cmdBuf _nmv2MarkRotationWriteTarget:tex]; // W51-S31-CSWRITE
            }
            return YES;""",
    """            const uint8_t tw = texWritable ? 1u : 0u;
            pushRef(tex->_res, tw);
            if (tex->_plane1Res.token_id != 0) pushRef(tex->_plane1Res, tw);
            // W51-S32 Fix C: Defer rotation dirty mark until strictly AFTER dispatch succeeds!
            return YES;""",
    "MM W51-S32 Fix C remove premature pre-dispatch compute rotation dirty mark",
)

rep_once(
    mm,
    """    _cmdBuf->_diagDispatchCount += 1u;""",
    """    // W51-S32 Fix C & P1: Mark rotated compute output textures (bound & declared) dirty
    // strictly AFTER nm_v2_batch_dispatch_* / commit_compute_bundle succeeded!
    if (_cmdBuf) {
        auto markCsRotSlot = [&](uint32_t t) {
            __unsafe_unretained NMV2Texture *tex = _boundTextures[t];
            if (!tex || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0) return;
            const BOOL texRo = tex->_gpuReadOnly || tex->_isImmutableGpuRo;
            const BOOL texWritable = (_pipeline && _pipeline->_hasBindingReflection)
                ? ((t < 64u) ? ((_pipeline->_rwTexSlotMaskLo & (1ULL << t)) != 0ULL)
                             : ((_pipeline->_rwTexSlotMaskHi & (1ULL << (t - 64u))) != 0ULL))
                : (!texRo && ((tex->_desc.usage == MTLTextureUsageUnknown) ||
                              ((tex->_desc.usage & MTLTextureUsageShaderWrite) != 0)));
            if (texWritable) [_cmdBuf _nmv2MarkRotationWriteTarget:tex];
        };
        uint64_t rmLo = _csTexMaskLo;
        while (rmLo != 0ULL) {
            const uint32_t t = (uint32_t)__builtin_ctzll(rmLo);
            rmLo &= (rmLo - 1ULL);
            markCsRotSlot(t);
        }
        uint64_t rmHi = _csTexMaskHi;
        while (rmHi != 0ULL) {
            const uint32_t t = 64u + (uint32_t)__builtin_ctzll(rmHi);
            rmHi &= (rmHi - 1ULL);
            markCsRotSlot(t);
        }
        if (_declaredResources && _declaredResources.count > 0) {
            for (NMV2DeclaredResourceEntry *entry in _declaredResources) {
                if (!entry || !entry->_resource || (entry->_usage & MTLResourceUsageWrite) == 0) continue;
                if ([entry->_resource isKindOfClass:[NMV2Texture class]]) {
                    NMV2Texture *dt = (NMV2Texture *)entry->_resource;
                    if (dt->_iosRotation != 0u && dt->_rotPhysRes.token_id != 0) {
                        [_cmdBuf _nmv2MarkRotationWriteTarget:dt];
                    }
                }
            }
        }
    }
    _cmdBuf->_diagDispatchCount += 1u;""",
    "MM W51-S32 Fix C & P1 post-dispatch compute rotation dirty marking",
)

# Fix P1: Graphics shader writable textures mark rotation dirty symmetrically
rep_once(
    mm,
    """                const uint8_t tw = texWritable ? 1u : 0u;
                pushRef(tex->_res, tw);
                if (tex->_plane1Res.token_id != 0) pushRef(tex->_plane1Res, tw);
                return YES;""",
    """                const uint8_t tw = texWritable ? 1u : 0u;
                pushRef(tex->_res, tw);
                if (tex->_plane1Res.token_id != 0) pushRef(tex->_plane1Res, tw);
                if (tw != 0u && tex->_iosRotation != 0u && tex->_rotPhysRes.token_id != 0 && _cmdBuf) {
                    [_cmdBuf _nmv2MarkRotationWriteTarget:tex]; // W51-S32 Fix P1 gfx writable tex
                }
                return YES;""",
    "MM W51-S32 Fix P1 graphics shader writable texture rotation dirty mark",
)

# ===========================================================================
# PART 7: IOSurface Import (G8-07 YCbCr Converted Shadow + Fix A Backing Attach + Fix P1)
# ===========================================================================

rep_once(
    mm,
    """    // Detect explicit bi-planar YCbCr request (invalid/Apple private YCbCr 500..508) vs explicit
    // single-plane R8/RG8 views (which AVFoundation/CoreAnimation also use on '420v' IOSurfaces).
    const BOOL bindBiPlanarYCbCr =
        (ycbcrFmt != NM_FMT_NONE) &&
        (rawMtlFmt == (uint64_t)MTLPixelFormatInvalid || (rawMtlFmt >= 500u && rawMtlFmt <= 508u));""",
    """    // W51-S32 (G8-07, FoXLinne): Distinguish unconverted YCbCr code formats (540/543 -> hardware
    // 2-plane TPL1 with (Cr,Y,Cb,1) swizzle) from converted RGB/sRGB YCbCr formats (Invalid=0,
    // YCBCR8_420_2P=500, YCBCR10_420_2P=505, YCBCR8_420_2P_sRGB=520, YCBCR10_420_2P_sRGB=525 ->
    // RGBA8/RGBA8_sRGB converted shadow) vs explicit single-plane R8/RG8 views.
    const BOOL bindYCbCrCodes =
        (ycbcrFmt != NM_FMT_NONE) && (rawMtlFmt == 540u || rawMtlFmt == 543u);
    const BOOL bindYCbCrConverted =
        (ycbcrFmt != NM_FMT_NONE) &&
        (rawMtlFmt == (uint64_t)MTLPixelFormatInvalid ||
         rawMtlFmt == 500u || rawMtlFmt == 505u || rawMtlFmt == 520u || rawMtlFmt == 525u);
    const BOOL bindBiPlanarYCbCr = bindYCbCrCodes || bindYCbCrConverted;""",
    "MM W51-S32 G8-07 split bindYCbCrCodes vs bindYCbCrConverted",
)

# Insert converted YCbCr path right before the FAST PATH rotation check
rep_once(
    mm,
    """    // ========================================================================
    // FAST PATH: 100% Zero-Copy Direct Import (completely untouched when all
    // required planes satisfy A740 64B pitch & base alignment — WindowServer!)
    // ========================================================================
    if (!p1NeedsShadow && reqRot != 0u && !bindBiPlanarYCbCr) {""",
    """    // W51-S32 (G8-07, FoXLinne): Converted YCbCr (YCBCR8_420_2P=500, YCBCR8_420_2P_sRGB=520,
    // YCBCR10_420_2P=505/525, Invalid=0) -> RGBA8/RGBA8_sRGB converted shadow root!
    // Fixes YouTube / WebKit green & magenta tint caused by raw unconverted TPL1 (Cr,Y,Cb,1).
    if (bindYCbCrConverted) {
        uint8_t convMode = 1u;
        if (surfFourCC == 0x34323066u /* '420f' */) convMode = 2u;
        else if (surfFourCC == 0x78343230u /* 'x420' */) convMode = 3u;
        else if (surfFourCC == 0x78663230u /* 'xf20' */) convMode = 4u;
        const uint8_t yuvMatrix = nm_v2_ycbcr_matrix_from_iosurface(iosurface);
        const uint16_t convFmt =
            (rawMtlFmt == 520u || rawMtlFmt == 525u) ? (uint16_t)NM_FMT_RGBA8_UNORM_SRGB : (uint16_t)NM_FMT_RGBA8_UNORM;
        const NMV2PhysRange fullSurfRange =
            nm_v2_make_phys_range(surfId, fallbackPtr, (uint64_t)surfAddr, 0ULL, (uint64_t)allocSize);
        int32_t convRc = NM_V2_OK;
        NMV2IoSurfaceShadowRoot *convRoot = [st _acquireYCbCrConvertedShadowRootForDevice:(id<MTLDevice>)self
                                                                                iosurface:iosurface
                                                                                physRange:fullSurfRange
                                                                              convertMode:convMode
                                                                                   matrix:yuvMatrix
                                                                                    width:(uint32_t)desc.width
                                                                                   height:(uint32_t)desc.height
                                                                                    p0Rel:planeRelToSurf
                                                                                    p0Bpr:bpr
                                                                                 p0Height:planeHeight
                                                                                    p1Rel:p1Rel
                                                                                    p1Bpr:plane1Bpr
                                                                                 p1Height:plane1Height
                                                                                    outRc:&convRc];
        if (!convRoot) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "ycbcr_conv_root_err", desc, convFmt, convRc, st->_dev);
            return nil;
        }
        NmV2ResourceInfo convViewInfo{};
        const int32_t vrc = nm_v2_resource_create_view(
            st->_dev, convRoot->_res.token_id, convRoot->_res.token_generation,
            convRoot->_res.token_kind, convRoot->_res.token_flags,
            NM_RES_TEXTURE_2D, 0ULL, convRoot->_shadowViewBytes,
            convFmt, (uint32_t)desc.width, (uint32_t)desc.height,
            convRoot->_shadowBpr, &convViewInfo);
        if (vrc != NM_V2_OK || convViewInfo.token_id == 0 || convViewInfo.gpu_va == 0ULL) {
            [st _releaseShadowRoot:convRoot];
            nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "ycbcr_conv_view_err", desc, convFmt, vrc, st->_dev);
            return nil;
        }
        NMV2Texture *tex = [[NMV2Texture alloc] init];
        tex->_device = (id<MTLDevice>)self;
        tex->_backendBox = st->_backendBox;
        tex->_res = convViewInfo;
        tex->_iosurfaceShadowRoot = convRoot;
        tex->_ownsShadowRootRef = YES;
        tex->_physRange = fullSurfRange;
        tex->_desc = [desc copy];
        CFRetain(iosurface);
        tex->_iosurface = iosurface;
        tex->_iosurfacePlane = plane;
        tex->_bytesPerRow = (NSUInteger)convRoot->_shadowBpr;
        tex->_bytesPerImage = (NSUInteger)convRoot->_shadowViewBytes;
        tex->_bufferOffset = 0;
        tex->_nmPixelFormat = convFmt;
        tex->_gpuReadOnly = YES;
        tex->_iosRotation = 0u;
        nm_v2_init_swizzle_from_channels(desc.swizzle, tex->_swizzle);
        return tex;
    }

    // ========================================================================
    // FAST PATH: 100% Zero-Copy Direct Import (completely untouched when all
    // required planes satisfy A740 64B pitch & base alignment — WindowServer!)
    // ========================================================================
    if (!p1NeedsShadow && reqRot != 0u && !bindBiPlanarYCbCr) {""",
    "MM W51-S32 G8-07 YCbCr converted RGBA8 shadow path",
)

# Attach shared NMV2RotationBackingState + ring RB event in rotated IOSurface creation
rep_once(
    mm,
    """        tex->_rotWriteGen = 0ULL;
        tex->_rotEncodedGen = 0ULL;
        tex->_rotCompletedGen = 0ULL;
        tex->_rotProducerFence = 0ULL;
        static std::atomic<uint32_t> sRotBindLog{0u};
        if (sRotBindLog.fetch_add(1u, std::memory_order_relaxed) < 8u) {
            nm_v2_oslog_err("W51S30-ROT BIND id=%llu sid=%u r=%u %ux%u->%ux%u sh=%u",
                            (unsigned long long)tex->_rotAllocId, (unsigned)surfId,
                            (unsigned)reqRot, (unsigned)desc.width, (unsigned)desc.height,
                            (unsigned)p0PhysReqW, (unsigned)p0PhysReqH, rotShadowRoot ? 1u : 0u);
        }""",
    """        const uint64_t bKey = (surfId != 0u)
            ? (((uint64_t)surfId << 16) | (((uint64_t)plane & 0xFFULL) << 8))
            : ((uint64_t)(uintptr_t)iosurface ^ ((uint64_t)plane << 48));
        NMV2RotationBackingState *rotBacking = [st _acquireRotationBackingForKey:bKey
                                                                     iosurfaceId:surfId
                                                                        rotation:reqRot
                                                                       physToken:physView.token_id];
        tex->_rotBacking = rotBacking;
        tex->_rotWriteGen = 0ULL;
        tex->_rotEncodedGen = 0ULL;
        tex->_rotCompletedGen = 0ULL;
        tex->_rotProducerFence = 0ULL;
        tex->_rotImportedPhysGen = 0ULL;
        tex->_rotReadSyncEncodedGen = 0ULL;
        tex->_rotReadSyncEncodedSeed = 0u;
        tex->_rotLocalWriteGen = 0ULL;
        nm_v2_rot_ring_emit(kNMV2RotEvBind, tex->_rotAllocId, surfId, physView.token_id,
                            reqRot, (uint8_t)plane, (uint16_t)desc.width, (uint16_t)desc.height,
                            rotBacking ? rotBacking->_writeGen : 0ULL,
                            rotBacking ? rotBacking->_completedGen : 0ULL,
                            0ULL, rotShadowRoot ? 1u : 0u, (uint8_t)planeCount);
        static std::atomic<uint32_t> sRotBindLog{0u};
        if (sRotBindLog.fetch_add(1u, std::memory_order_relaxed) < 4u) {
            nm_v2_rot_probe_direct("BIND", surfId, reqRot, tex->_rotAllocId,
                                   ((uint64_t)desc.width << 16) | (uint64_t)desc.height,
                                   rotShadowRoot ? 1ULL : 0ULL);
        }""",
    "MM W51-S32 Fix A attach shared NMV2RotationBackingState & emit RB ring event",
)

# Fix P1: detect and count any shadow fallback path that arrives with sanitizedRot != 0
rep_once(
    mm,
    """        tex->_iosRotation = sanitizedRot;
        tex->_rotLastSyncedSeed = 0u;
        tex->_rotShadowDirty = NO;""",
    """        if (sanitizedRot != 0u) {
            gNmv2RotCntMissingPhysView.fetch_add(1u, std::memory_order_relaxed);
            nm_v2_rot_probe_direct("MISS_PHYS", surfId, sanitizedRot,
                                   (uint64_t)desc.width, (uint64_t)desc.height, (uint64_t)plane);
        }
        tex->_iosRotation = 0u; // W51-S32 Fix P1: never leave _iosRotation!=0 with _rotPhysRes==0
        tex->_rotLastSyncedSeed = 0u;
        tex->_rotShadowDirty = NO;""",
    "MM W51-S32 Fix P1 eliminate silent _iosRotation!=0 && _rotPhysRes==0 blind spot",
)

# Tag version W51-S31 -> W51-S32
mtxt = mm.read_text("utf-8")
if "W51-S32" not in mtxt:
    assert "W51-S31" in mtxt, "Expected W51-S31 tag in NativeAdrenoMetalV2.mm"
    mm.write_text(mtxt.replace("W51-S31", "W51-S32"), encoding="utf-8")
    print("[OK] tagged W51-S32", flush=True)

# ===========================================================================
# PART 8: Compile NativeAdrenoMetalV2.mm, link with W51-S31 static libs, 4K sign
# ===========================================================================

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

air_lib = S31_OUT / "libair_to_nir_arm64.a"
pm4_lib = S31_OUT / "libpm4_a740_arm64.a"
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert air_lib.is_file(), f"Missing {air_lib}"
assert pm4_lib.is_file(), f"Missing {pm4_lib}"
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

mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s32.bundle"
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
summary = {
    "stage": "W51-S32-Goal8-CodexRot5-YCbCrConv-GLIR",
    "size": bundle_bin.stat().st_size,
    "sha256": sha,
    "cdhash": cdhash,
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S32_SUMMARY:", json.dumps(summary), flush=True)
