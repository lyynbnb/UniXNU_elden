import hashlib, json, os, pathlib, re, shutil, subprocess, sys

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_SRC = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT26 = BASE / "_out_w51s26"
OUT = BASE / "_out_w51s27"
BAK = BASE / "_backup_w51s26"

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

# 1. descriptors_a740.cpp: YCbCr 420V/420F/P010 swizzle -> {Z, X, Y, ONE} (YouTube color fix!)
desc_cpp = ROOT / "cpp/pm4-a740/src/descriptors_a740.cpp"
backup_once(desc_cpp)
rep_once(
    desc_cpp,
    """        case NM_FMT_GBGR422:
        case NM_FMT_BGRG422:
            // Match Mesa fd6_view.cc:44-68 & Metal GBGR422/BGRG422 spec:
            // Adreno TPL1 decodes 4:2:2 into (X=Y, Y=Cb/U, Z=Cr/V) with WZYX swap;
            // swizzle to Metal (.r=Cr/V, .g=Y, .b=Cb/U, .a=1.0).""",
    """        case NM_FMT_GBGR422:
        case NM_FMT_BGRG422:
        case NM_FMT_YCBCR_420V:
        case NM_FMT_YCBCR_420F:
        case NM_FMT_YCBCR_P010:
            // W51-S27 (FoXLinne / Mesa fd6_view.cc:44-68):
            // Adreno TPL1 decodes 4:2:2 and 2-plane 4:2:0 into (X=Y, Y=Cb/U, Z=Cr/V) with WZYX swap;
            // swizzle to Metal (.r=Cr/V, .g=Y, .b=Cb/U, .a=1.0) so WebKit/YouTube YUV colors are exact.""",
    "descriptors_a740.cpp YCbCr 420V/420F/P010 swizzle",
)

# 2. air_to_nir_cabi.h + air_cache.cpp: FoXLinne 34db8dff branchstack validation (<= 64, even)
cabi_h = ROOT / "cpp/air-to-nir/include/air_to_nir/air_to_nir_cabi.h"
ac_cpp = ROOT / "cpp/air-to-nir/src/air_cache.cpp"
backup_once(cabi_h)
backup_once(ac_cpp)
if "NM_AIR_MAX_BRANCHSTACK" not in cabi_h.read_text("utf-8"):
    rep_once(
        cabi_h,
        "typedef enum NmAirBindingKind {",
        "#define NM_AIR_MAX_BRANCHSTACK UINT32_C(64)\n\ntypedef enum NmAirBindingKind {",
        "air_to_nir_cabi.h NM_AIR_MAX_BRANCHSTACK",
    )
rep_once(
    ac_cpp,
    """    if (r.binary_bytes != shader->ir3_byte_count ||
        r.binding_count > 4096u ||""",
    """    if (r.binary_bytes != shader->ir3_byte_count ||
        r.branchstack > NM_AIR_MAX_BRANCHSTACK || (r.branchstack & 1u) ||
        r.binding_count > 4096u ||""",
    "air_cache.cpp store branchstack guard",
)
rep_once(
    ac_cpp,
    """    if (!deserialize_reflection_scalars(rd, r) || r.binary_bytes != ir3_len || r.chip_id != chip_id) {""",
    """    if (!deserialize_reflection_scalars(rd, r) || r.binary_bytes != ir3_len || r.chip_id != chip_id ||
        r.branchstack > NM_AIR_MAX_BRANCHSTACK || (r.branchstack & 1u)) {""",
    "air_cache.cpp decode branchstack guard",
)

# 3. NativeAdrenoMetalV2.mm fixes:
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
backup_once(mm)

# 3a. supportsExtendedXR10Formats -> NO (stops AegirPoster 61x mtlFmt=555 crash-loop & Safari/Settings black bars)
rep_once(
    mm,
    "- (BOOL)supportsExtendedXR10Formats { return YES; }",
    "- (BOOL)supportsExtendedXR10Formats { return NO; } // W51-S27: prevent unmapped mtlFmt=555 (AegirPoster crash-loop / wide-gamut black bars)",
    "NativeAdrenoMetalV2.mm supportsExtendedXR10Formats=NO",
)

# 3b. Extend auto 1x single-sample to ChronoCore (widget host daemon) in addition to WidgetRenderer* / *Widget*
rep_once(
    mm,
    'if (prog && (strncmp(prog, "WidgetRenderer", 14) == 0 || strstr(prog, "Widget") != nullptr)) {',
    'if (prog && (strncmp(prog, "WidgetRenderer", 14) == 0 || strstr(prog, "Widget") != nullptr || strcmp(prog, "ChronoCore") == 0)) {',
    "NativeAdrenoMetalV2.mm auto 1x for ChronoCore",
)

# 3c. newTextureView: copy _rotPhysBpr, _rotLastSyncedSeed, _rotSeedValid, _rotShadowDirty
rep_once(
    mm,
    """    view->_iosRotation = _iosRotation;
    view->_rotPhysRes = _rotPhysRes;
    view->_rotPhysW = _rotPhysW;
    view->_rotPhysH = _rotPhysH;""",
    """    view->_iosRotation = _iosRotation;
    view->_rotPhysRes = _rotPhysRes;
    view->_rotPhysW = _rotPhysW;
    view->_rotPhysH = _rotPhysH;
    view->_rotPhysBpr = _rotPhysBpr;
    view->_rotLastSyncedSeed = _rotLastSyncedSeed;
    view->_rotSeedValid = _rotSeedValid;
    view->_rotShadowDirty = _rotShadowDirty;""",
    "NativeAdrenoMetalV2.mm newTextureView copy rotation sync state",
)

# 3d. Canonicalize rotation read-sync / dirty / flush state on root texture so parent & sRGB views never stomp each other
rep_once(
    mm,
    """- (void)_nmv2EnsureRotationReadSync:(NMV2Texture *)tex {
    if (!tex || !_batch || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0 || tex->_res.token_id == 0) return;
    if (![tex _nmv2NeedsRotationReadSync]) return;
    const uint32_t fwdRot = (tex->_iosRotation == 1u) ? 3u : (tex->_iosRotation == 3u) ? 1u : 2u;
    const uint32_t wRot = tex->_rotPhysW | ((fwdRot & 3u) << 30);
    const int32_t rc = nm_v2_batch_blit_copy_texture(
        _batch,
        tex->_rotPhysRes.token_id, tex->_rotPhysRes.token_generation,
        tex->_rotPhysRes.token_kind, tex->_rotPhysRes.token_flags,
        tex->_res.token_id, tex->_res.token_generation,
        tex->_res.token_kind, tex->_res.token_flags,
        wRot, tex->_rotPhysH);
    if (rc == NM_V2_OK) {
        [tex _nmv2MarkRotationSeedSynced];
        [_retainedObjects addObject:tex];
        _hasGpuCommands = YES;
    }
}
- (void)_nmv2MarkRotationWriteTarget:(NMV2Texture *)tex {
    // W51-S20: always mark _hasRotatedWrite & sync-retire rotated writes
    if (!tex || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0) return;
    _hasRotatedWrite = YES;
    [tex _nmv2MarkRotationShadowDirty];
    if (!_rotDirtyTextures) _rotDirtyTextures = [[NSMutableArray alloc] init];
    if (![_rotDirtyTextures containsObject:tex]) {
        [_rotDirtyTextures addObject:tex];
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
    // W51-S27: canonicalize rotation seed/dirty tracking on root texture so sRGB/format views
    // sharing the same rotated shadow BO never overwrite freshly rendered shadow pixels!
    NMV2Texture *canon = tex;
    while (canon->_parentTexture) canon = canon->_parentTexture;
    if (canon->_rotShadowDirty) return;
    if (![canon _nmv2NeedsRotationReadSync]) return;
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
    "NativeAdrenoMetalV2.mm canonical rotation root sync/dirty/flush",
)

# 3e. Log once if p0NeedsShadow && reqRot != 0 ever occurs
rep_once(
    mm,
    "    if (!p0NeedsShadow && !p1NeedsShadow && reqRot != 0u && !bindBiPlanarYCbCr) {",
    """    if ((p0NeedsShadow || p1NeedsShadow) && reqRot != 0u && !bindBiPlanarYCbCr) {
        static std::atomic<uint32_t> sUnalignedRotLog{0u};
        if (sUnalignedRotLog.fetch_add(1u, std::memory_order_relaxed) < 4u) {
            nm_v2_oslog_err("W51S27-ROT unaligned_shadow r=%u log=%lux%lu phys=%lux%lu bpr=%zu off=%llu",
                            (unsigned)reqRot, (unsigned long)desc.width, (unsigned long)desc.height,
                            (unsigned long)p0PhysReqW, (unsigned long)p0PhysReqH, bpr, (unsigned long long)planeOffsetFromPage);
        }
    }
    if (!p0NeedsShadow && !p1NeedsShadow && reqRot != 0u && !bindBiPlanarYCbCr) {""",
    "NativeAdrenoMetalV2.mm log unaligned rotated IOSurface",
)

# Tag version W51-S27
mtxt = mm.read_text("utf-8")
if "W51-S26" in mtxt:
    mm.write_text(mtxt.replace("W51-S26", "W51-S27"), encoding="utf-8")
    print("[OK] tagged W51-S27", flush=True)

# 4. Build arm64 iOS W51-S27.bundle
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 4a. Rebuild air_cache.o -> libair_to_nir_arm64.a
air_obj_dir = OUT / "air_obj"
air_obj_dir.mkdir(exist_ok=True)
for o in (OUT26 / "air_obj").glob("*.o"):
    shutil.copyfile(o, air_obj_dir / o.name)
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
    *air_incs, "-c", str(ac_cpp), "-o", str(air_obj_dir / "air_cache.o"),
], check=True)
air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists(): air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *map(str, sorted(air_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# 4b. Rebuild descriptors_a740.cpp.o -> libpm4_a740_arm64.a
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
for o in (OUT26 / "pm4_obj").glob("*.o"):
    shutil.copyfile(o, pm4_obj_dir / o.name)
subprocess.run([
    CLANGXX, *COMMON_FLAGS, "-std=c++20",
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/src"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "schema/include"),
    "-c", str(desc_cpp), "-o", str(pm4_obj_dir / "descriptors_a740.cpp.o"),
], check=True)
pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists(): pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *map(str, sorted(pm4_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# 4c. Compile NativeAdrenoMetalV2.mm
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert rust_lib.is_file()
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

# 4d. Link + strip + 4K codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s27.bundle"
if bundle_dir.exists(): shutil.rmtree(bundle_dir)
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
summary = {"stage": "W51-S27-Goal4-Cleanup", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S27_SUMMARY:", json.dumps(summary), flush=True)
