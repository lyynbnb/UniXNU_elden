import hashlib, json, os, pathlib, re, shutil, subprocess, sys

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT27 = BASE / "_out_w51s27"
OUT = BASE / "_out_w51s28"
OUT.mkdir(exist_ok=True)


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

# 1. Unified rotated IOSurface creation for BOTH aligned (!p0NeedsShadow) and unaligned (p0NeedsShadow)
#    Fixes H26 smoking gun: W51S27-ROT unaligned_shadow r=3 log=476x760 phys=760x476 bpr=3040
#    -> backboardd submit rc=-3 Emit(BoundsOverflow) (landscape App Switcher black wallpaper / 90deg flashes).
rep_once(
    mm,
    """    if ((p0NeedsShadow || p1NeedsShadow) && reqRot != 0u && !bindBiPlanarYCbCr) {
        static std::atomic<uint32_t> sUnalignedRotLog{0u};
        if (sUnalignedRotLog.fetch_add(1u, std::memory_order_relaxed) < 4u) {
            nm_v2_oslog_err("W51S27-ROT unaligned_shadow r=%u log=%lux%lu phys=%lux%lu bpr=%zu off=%llu",
                            (unsigned)reqRot, (unsigned long)desc.width, (unsigned long)desc.height,
                            (unsigned long)p0PhysReqW, (unsigned long)p0PhysReqH, bpr, (unsigned long long)planeOffsetFromPage);
        }
    }
    if (!p0NeedsShadow && !p1NeedsShadow && reqRot != 0u && !bindBiPlanarYCbCr) {
        // W51-S15a Layer 2: Rotated IOSurface Shadow BO + A830 A2D Hardware Rotation!
        int32_t rootRc = NM_V2_OK;
        NMV2IoSurfaceRoot *root = [st _acquireIoSurfaceRootForDevice:(id<MTLDevice>)self
                                                           iosurface:iosurface
                                                     pageAlignedBase:pageAlignedBase
                                                       totalPinBytes:totalPinBytes
                                                         iosurfaceId:surfId
                                                         pixelFormat:fmt
                                                               width:(uint32_t)p0PhysReqW
                                                              height:(uint32_t)p0PhysReqH
                                                         strideBytes:(uint32_t)bpr
                                                     wantGpuReadOnly:NO
                                                               outRc:&rootRc];
        if (!root) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_phys_root_err", desc, fmt, rootRc, st->_dev);
            return nil;
        }
        NmV2ResourceInfo physView{};
        const int32_t viewRc = nm_v2_resource_create_view(
            st->_dev, root->_res.token_id, root->_res.token_generation,
            root->_res.token_kind, root->_res.token_flags,
            NM_RES_EXTERNAL_IOSURFACE, planeOffsetFromPage, planeBytes,
            fmt, (uint32_t)p0PhysReqW, (uint32_t)p0PhysReqH, (uint32_t)bpr, &physView);
        if (viewRc != NM_V2_OK || physView.token_id == 0) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_phys_view_err", desc, fmt, viewRc, st->_dev);
            [st _releaseIoSurfaceRoot:root];
            return nil;
        }
        const uint64_t shadowBpr64 = ((uint64_t)desc.width * (uint64_t)p0BppVal + 63ULL) & ~63ULL;
        const uint64_t shadowBytes = shadowBpr64 * (uint64_t)desc.height;
        const uint64_t shadowAlloc = (shadowBytes + 4095ULL) & ~4095ULL;
        NmV2ResourceInfo shadowInfo{};
        const int32_t shRc = nm_v2_resource_alloc(
            st->_dev, NM_RES_TEXTURE_2D, shadowAlloc, 4096u, fmt,
            (uint32_t)desc.width, (uint32_t)desc.height, (uint32_t)shadowBpr64, 0u, &shadowInfo);
        if (shRc != NM_V2_OK || shadowInfo.token_id == 0) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_shadow_alloc_err", desc, fmt, shRc, st->_dev);
            nm_v2_resource_destroy(st->_dev, physView.token_id, physView.token_generation,
                                   physView.token_kind, physView.token_flags);
            [st _releaseIoSurfaceRoot:root];
            return nil;
        }
        // W51-S16: Zero-clear newly allocated/recycled rotated Shadow BO so stale wallpaper
        // pixels never bleed into widget rounded corners on MTLLoadActionDontCare.
        if (shadowInfo.cpu_ptr != nullptr && shadowAlloc > 0ULL) {
            memset(shadowInfo.cpu_ptr, 0, (size_t)shadowAlloc);
        }
        static std::atomic<uint32_t> sRotTexLog{0u};
        if (sRotTexLog.fetch_add(1u, std::memory_order_relaxed) < 4u) {
            nm_v2_oslog_err("W51S15-ROT newTex r=%u log=%ux%u phys=%ux%u bpr=%zu->%u",
                            (unsigned)reqRot, (unsigned)desc.width, (unsigned)desc.height,
                            (unsigned)p0PhysReqW, (unsigned)p0PhysReqH, bpr, (unsigned)shadowBpr64);
        }
        NMV2Texture *tex = [[NMV2Texture alloc] init];
        tex->_device = (id<MTLDevice>)self;
        tex->_backendBox = st->_backendBox;
        tex->_res = shadowInfo;
        tex->_iosurfaceRoot = root;
        tex->_rotPhysRes = physView;
        tex->_rotPhysW = (uint32_t)p0PhysReqW;
        tex->_rotPhysH = (uint32_t)p0PhysReqH;
        tex->_rotPhysBpr = (uint32_t)bpr;""",
    """    if (!p1NeedsShadow && reqRot != 0u && !bindBiPlanarYCbCr) {
        // W51-S15a + W51-S28: Rotated IOSurface Shadow BO + A830 A2D Hardware Rotation
        // for BOTH 64B-aligned direct IOSurfaces AND unaligned-pitch IOSurfaces (via p0ShadowRoot)!
        NMV2IoSurfaceRoot *root = nil;
        NMV2IoSurfaceShadowRoot *rotShadowRoot = nil;
        NmV2ResourceInfo physView{};
        uint32_t physBpr = (uint32_t)bpr;
        if (!p0NeedsShadow) {
            int32_t rootRc = NM_V2_OK;
            root = [st _acquireIoSurfaceRootForDevice:(id<MTLDevice>)self
                                            iosurface:iosurface
                                      pageAlignedBase:pageAlignedBase
                                        totalPinBytes:totalPinBytes
                                          iosurfaceId:surfId
                                          pixelFormat:fmt
                                                width:(uint32_t)p0PhysReqW
                                               height:(uint32_t)p0PhysReqH
                                          strideBytes:(uint32_t)bpr
                                      wantGpuReadOnly:NO
                                                outRc:&rootRc];
            if (!root) {
                nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_phys_root_err", desc, fmt, rootRc, st->_dev);
                return nil;
            }
            const int32_t viewRc = nm_v2_resource_create_view(
                st->_dev, root->_res.token_id, root->_res.token_generation,
                root->_res.token_kind, root->_res.token_flags,
                NM_RES_EXTERNAL_IOSURFACE, planeOffsetFromPage, planeBytes,
                fmt, (uint32_t)p0PhysReqW, (uint32_t)p0PhysReqH, (uint32_t)bpr, &physView);
            if (viewRc != NM_V2_OK || physView.token_id == 0) {
                nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_phys_view_err", desc, fmt, viewRc, st->_dev);
                [st _releaseIoSurfaceRoot:root];
                return nil;
            }
        } else {
            st->_diagShadowImportAttempts.fetch_add(1ULL, std::memory_order_relaxed);
            int32_t srRc = NM_V2_OK;
            rotShadowRoot = [st _acquireShadowRootForDevice:(id<MTLDevice>)self
                                                  iosurface:iosurface
                                                  physRange:p0PhysRange
                                                      plane:plane
                                                      slice:0
                                                    origBpr:bpr
                                                planeHeight:planeHeight
                                           lastRowCopyBytes:p0LastRowBytes
                                                      outRc:&srRc];
            if (!rotShadowRoot) {
                st->_diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
                nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_unaligned_root_err", desc, fmt, srRc, st->_dev);
                return nil;
            }
            const int32_t viewRc = nm_v2_resource_create_view(
                st->_dev, rotShadowRoot->_res.token_id, rotShadowRoot->_res.token_generation,
                rotShadowRoot->_res.token_kind, rotShadowRoot->_res.token_flags,
                NM_RES_TEXTURE_2D, 0ULL, rotShadowRoot->_shadowViewBytes,
                fmt, (uint32_t)p0PhysReqW, (uint32_t)p0PhysReqH,
                rotShadowRoot->_shadowBpr, &physView);
            if (viewRc != NM_V2_OK || physView.token_id == 0) {
                st->_diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
                nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_unaligned_view_err", desc, fmt, viewRc, st->_dev);
                [st _releaseShadowRoot:rotShadowRoot];
                return nil;
            }
            physBpr = rotShadowRoot->_shadowBpr;
        }
        const uint64_t shadowBpr64 = ((uint64_t)desc.width * (uint64_t)p0BppVal + 63ULL) & ~63ULL;
        const uint64_t shadowBytes = shadowBpr64 * (uint64_t)desc.height;
        const uint64_t shadowAlloc = (shadowBytes + 4095ULL) & ~4095ULL;
        NmV2ResourceInfo shadowInfo{};
        const int32_t shRc = nm_v2_resource_alloc(
            st->_dev, NM_RES_TEXTURE_2D, shadowAlloc, 4096u, fmt,
            (uint32_t)desc.width, (uint32_t)desc.height, (uint32_t)shadowBpr64, 0u, &shadowInfo);
        if (shRc != NM_V2_OK || shadowInfo.token_id == 0) {
            nm_v2_log_nil_tex("newTextureWithDescriptor:iosurface:plane:", "rot_shadow_alloc_err", desc, fmt, shRc, st->_dev);
            nm_v2_resource_destroy(st->_dev, physView.token_id, physView.token_generation,
                                   physView.token_kind, physView.token_flags);
            if (root) [st _releaseIoSurfaceRoot:root];
            if (rotShadowRoot) {
                st->_diagShadowImportFails.fetch_add(1ULL, std::memory_order_relaxed);
                [st _releaseShadowRoot:rotShadowRoot];
            }
            return nil;
        }
        // W51-S16: Zero-clear newly allocated/recycled rotated Shadow BO so stale wallpaper
        // pixels never bleed into widget rounded corners on MTLLoadActionDontCare.
        if (shadowInfo.cpu_ptr != nullptr && shadowAlloc > 0ULL) {
            memset(shadowInfo.cpu_ptr, 0, (size_t)shadowAlloc);
        }
        if (rotShadowRoot) {
            static std::atomic<uint32_t> sUnalignedRotOkLog{0u};
            if (sUnalignedRotOkLog.fetch_add(1u, std::memory_order_relaxed) < 8u) {
                nm_v2_oslog_err("W51S28-ROT unaligned_shadow_ok r=%u log=%ux%u phys=%ux%u bpr=%zu->%u->%u",
                                (unsigned)reqRot, (unsigned)desc.width, (unsigned)desc.height,
                                (unsigned)p0PhysReqW, (unsigned)p0PhysReqH,
                                bpr, (unsigned)physBpr, (unsigned)shadowBpr64);
            }
        } else {
            static std::atomic<uint32_t> sRotTexLog{0u};
            if (sRotTexLog.fetch_add(1u, std::memory_order_relaxed) < 4u) {
                nm_v2_oslog_err("W51S15-ROT newTex r=%u log=%ux%u phys=%ux%u bpr=%zu->%u",
                                (unsigned)reqRot, (unsigned)desc.width, (unsigned)desc.height,
                                (unsigned)p0PhysReqW, (unsigned)p0PhysReqH, bpr, (unsigned)shadowBpr64);
            }
        }
        NMV2Texture *tex = [[NMV2Texture alloc] init];
        tex->_device = (id<MTLDevice>)self;
        tex->_backendBox = st->_backendBox;
        tex->_res = shadowInfo;
        tex->_iosurfaceRoot = root;
        tex->_iosurfaceShadowRoot = rotShadowRoot;
        tex->_ownsShadowRootRef = (rotShadowRoot != nil);
        tex->_rotPhysRes = physView;
        tex->_rotPhysW = (uint32_t)p0PhysReqW;
        tex->_rotPhysH = (uint32_t)p0PhysReqH;
        tex->_rotPhysBpr = physBpr;""",
    "W51-S28 unified rotated unaligned shadow BO creation",
)

# 2. Ensure p0ShadowRoot is always recorded on _curBatch before A2D read-sync and write-flush
rep_once(
    mm,
    """    const uint32_t fwdRot = (canon->_iosRotation == 1u) ? 3u : (canon->_iosRotation == 3u) ? 1u : 2u;
    const uint32_t wRot = canon->_rotPhysW | ((fwdRot & 3u) << 30);
    const int32_t rc = nm_v2_batch_blit_copy_texture(""",
    """    if (canon->_iosurfaceShadowRoot) {
        std::vector<NMV2CmdPhysAccess> rotAcc;
        nm_v2_append_texture_accesses(rotAcc, canon, NO);
        if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) return;
    }
    const uint32_t fwdRot = (canon->_iosRotation == 1u) ? 3u : (canon->_iosRotation == 3u) ? 1u : 2u;
    const uint32_t wRot = canon->_rotPhysW | ((fwdRot & 3u) << 30);
    const int32_t rc = nm_v2_batch_blit_copy_texture(""",
    "W51-S28 record p0ShadowRoot read access before A2D read-sync",
)

rep_once(
    mm,
    """        const uint32_t wRot = logW | ((invRot & 3u) << 30);
        const int32_t rc = nm_v2_batch_blit_copy_texture(""",
    """        if (tex->_iosurfaceShadowRoot) {
            std::vector<NMV2CmdPhysAccess> rotAcc;
            nm_v2_append_texture_accesses(rotAcc, tex, YES);
            if (![self _recordCommandAccesses:rotAcc allowSplit:NO outDidSplit:nullptr]) continue;
        }
        const uint32_t wRot = logW | ((invRot & 3u) << 30);
        const int32_t rc = nm_v2_batch_blit_copy_texture(""",
    "W51-S28 record p0ShadowRoot write access before A2D write-flush",
)

# 3. Guard CPU-direct _iosurfaceShadowRoot layout paths when _iosRotation != 0u
#    (physical p0ShadowRoot is HxW while Metal logical coordinates are WxH -> use logical _res.cpu_ptr!)
rep_once(
    mm,
    "- (NSUInteger)bufferBytesPerRow { return _iosurfaceShadowRoot ? _iosurfaceShadowRoot->_origBpr : (_isBufferShadow ? _bufShadowOrigBpr : _bytesPerRow); }",
    "- (NSUInteger)bufferBytesPerRow { return (_iosurfaceShadowRoot && _iosRotation == 0u) ? _iosurfaceShadowRoot->_origBpr : (_isBufferShadow ? _bufShadowOrigBpr : _bytesPerRow); }",
    "W51-S28 bufferBytesPerRow logical stride for rotated shadow",
)

rep_once(
    mm,
    """    const NSUInteger srcImageStride = bytesPerImage ? bytesPerImage : (srcStride * copyBy);
    if (_iosurfaceShadowRoot) {""",
    """    const NSUInteger srcImageStride = bytesPerImage ? bytesPerImage : (srcStride * copyBy);
    if (_iosurfaceShadowRoot && _iosRotation == 0u) {""",
    "W51-S28 replaceRegion skip physical shadowRoot when rotated",
)

rep_once(
    mm,
    """    const NSUInteger dstImageStride = bytesPerImage ? bytesPerImage : (dstStride * copyBy);
    if (_iosurfaceShadowRoot) {""",
    """    const NSUInteger dstImageStride = bytesPerImage ? bytesPerImage : (dstStride * copyBy);
    if (_iosurfaceShadowRoot && _iosRotation == 0u) {""",
    "W51-S28 getBytes skip physical shadowRoot when rotated",
)

rep_once(
    mm,
    "    if (t->_iosurfaceShadowRoot) addRoot(t->_iosurfaceShadowRoot);",
    "    if (t->_iosurfaceShadowRoot && t->_iosRotation == 0u) addRoot(t->_iosurfaceShadowRoot);",
    "W51-S28 nm_v2_collect_cpu_blit_shadow_roots_one skip physical shadowRoot when rotated",
)

rep_once(
    mm,
    """        NMV2IoSurfaceShadowRoot *sSr = s->_iosurfaceShadowRoot;
        NMV2IoSurfaceShadowRoot *dSr = d->_iosurfaceShadowRoot;""",
    """        NMV2IoSurfaceShadowRoot *sSr = (s->_iosRotation == 0u) ? s->_iosurfaceShadowRoot : nil;
        NMV2IoSurfaceShadowRoot *dSr = (d->_iosRotation == 0u) ? d->_iosurfaceShadowRoot : nil;""",
    "W51-S28 copyFromTexture CPU fallback skip physical shadowRoot when rotated",
)

rep_once(
    mm,
    """    if (d->_layout == NM_LAYOUT_LINEAR && (d->_iosurfaceShadowRoot || d->_res.cpu_ptr)) {
        if (!d->_iosurfaceShadowRoot) {""",
    """    if (d->_layout == NM_LAYOUT_LINEAR && ((d->_iosurfaceShadowRoot && d->_iosRotation == 0u) || d->_res.cpu_ptr)) {
        if (!(d->_iosurfaceShadowRoot && d->_iosRotation == 0u)) {""",
    "W51-S28 copyFromBuffer:toTexture CPU fallback guard",
)

rep_once(
    mm,
    "            NMV2IoSurfaceShadowRoot *dSr = d->_iosurfaceShadowRoot;",
    "            NMV2IoSurfaceShadowRoot *dSr = (d->_iosRotation == 0u) ? d->_iosurfaceShadowRoot : nil;",
    "W51-S28 copyFromBuffer:toTexture CPU fallback dSr guard",
)

rep_once(
    mm,
    "    if (s->_layout == NM_LAYOUT_LINEAR && (s->_iosurfaceShadowRoot || s->_res.cpu_ptr)) {",
    "    if (s->_layout == NM_LAYOUT_LINEAR && ((s->_iosurfaceShadowRoot && s->_iosRotation == 0u) || s->_res.cpu_ptr)) {",
    "W51-S28 copyFromTexture:toBuffer CPU fallback guard",
)

rep_once(
    mm,
    "            NMV2IoSurfaceShadowRoot *sSr = s->_iosurfaceShadowRoot;",
    "            NMV2IoSurfaceShadowRoot *sSr = (s->_iosRotation == 0u) ? s->_iosurfaceShadowRoot : nil;",
    "W51-S28 copyFromTexture:toBuffer CPU fallback sSr guard",
)

# Tag W51-S28
mtxt = mm.read_text("utf-8")
if "W51-S27" in mtxt:
    mm.write_text(mtxt.replace("W51-S27", "W51-S28"), encoding="utf-8")
    print("[OK] tagged W51-S28", flush=True)

# 4. Build arm64 iOS W51-S28.bundle (reusing W51-S27 libair_to_nir_arm64.a & libpm4_a740_arm64.a)
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

air_lib = OUT27 / "libair_to_nir_arm64.a"
pm4_lib = OUT27 / "libpm4_a740_arm64.a"
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
for req in (air_lib, pm4_lib, rust_lib):
    assert req.is_file(), f"missing {req}"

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
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s28.bundle"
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
assert "IOKit" not in otool_out, f"Unexpected IOKit dep: {otool_out}"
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
summary = {"stage": "W51-S28-UnalignedRotShadow", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S28_SUMMARY:", json.dumps(summary), flush=True)
