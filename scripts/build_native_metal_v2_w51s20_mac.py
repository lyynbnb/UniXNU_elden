import hashlib, json, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
OUT19 = BASE / "_out_w51s19"
OUT = BASE / "_out_w51s20"
OUT.mkdir(parents=True, exist_ok=True)
PM4_OBJ = OUT / "pm4_obj"
PM4_OBJ.mkdir(parents=True, exist_ok=True)

def patch_once(path: pathlib.Path, marker: str, old: str, new: str, label: str):
    txt = path.read_text("utf-8")
    if marker in txt:
        print(f"[OK] {label} already applied", flush=True)
        return False
    assert old in txt, f"Anchor missing for {label} in {path}"
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"[PATCHED] {label}", flush=True)
    return True

# 1. NativeAdrenoMetalV2.mm: W51-S20 fixes (backboardd compositor parity + rotation read/write sync + dsb sy + restore tex BO recycle)
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

# 1a. Revert W51-S19d tex BO recycle disable (H18e A/B proved it wasn't BO recycling)
txt = mm.read_text("utf-8")
old_rec = '    if (isTex && !getenv("NM_V2_RECYCLE_TEX_BO")) return NO;\n'
if old_rec in txt:
    mm.write_text(txt.replace(old_rec, "", 1), encoding="utf-8")
    print("[PATCHED] Re-enabled owned texture BO pool recycling (W51-S19d A/B closed)", flush=True)

# 1b. Treat backboardd as compositor (WindowServer parity: RealtimeExecutor, Ring 0, inline commit, 128-slot IOSurface LRU)
patch_once(
    mm,
    'strcmp(prog, "backboardd") == 0)) ? YES : NO; // W51-S20',
    '    const char *prog = getprogname();\n    return (prog && strcmp(prog, "WindowServer") == 0) ? YES : NO;',
    '    const char *prog = getprogname();\n    return (prog && (strcmp(prog, "WindowServer") == 0 || strcmp(prog, "backboardd") == 0)) ? YES : NO; // W51-S20',
    "nm_v2_use_realtime_executors backboardd parity",
)
patch_once(
    mm,
    'strcmp(prog, "backboardd") == 0)); // W51-S20',
    '        const char *prog = getprogname();\n        sIsWs = (prog != nullptr && strcmp(prog, "WindowServer") == 0);',
    '        const char *prog = getprogname();\n        sIsWs = (prog != nullptr && (strcmp(prog, "WindowServer") == 0 || strcmp(prog, "backboardd") == 0)); // W51-S20',
    "nm_v2_is_window_server_proc backboardd parity",
)
patch_once(
    mm,
    'strcmp(prog, "backboardd") == 0)); // W51-S20-CAP',
    '        const char *prog = getprogname();\n        const BOOL isWs = (prog && strcmp(prog, "WindowServer") == 0);',
    '        const char *prog = getprogname();\n        const BOOL isWs = (prog && (strcmp(prog, "WindowServer") == 0 || strcmp(prog, "backboardd") == 0)); // W51-S20-CAP',
    "isWs memory cap backboardd parity",
)

# 1c. Track _hasRotatedWrite on NMV2CommandBuffer + fix rotation sync/flush ordering
patch_once(
    mm,
    'BOOL _hasRotatedWrite; // W51-S20',
    '    NSMutableArray<NMV2Texture *> *_rotDirtyTextures;\n',
    '    NSMutableArray<NMV2Texture *> *_rotDirtyTextures;\n    BOOL _hasRotatedWrite; // W51-S20\n',
    "NMV2CommandBuffer _hasRotatedWrite ivar",
)

patch_once(
    mm,
    '// W51-S20: always mark _hasRotatedWrite & sync-retire rotated writes',
    '''- (void)_nmv2MarkRotationWriteTarget:(NMV2Texture *)tex {
    if (!tex || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0) return;
    [tex _nmv2MarkRotationShadowDirty];
    if (!_rotDirtyTextures) _rotDirtyTextures = [[NSMutableArray alloc] init];
    if (![_rotDirtyTextures containsObject:tex]) {
        [_rotDirtyTextures addObject:tex];
    }
}''',
    '''- (void)_nmv2MarkRotationWriteTarget:(NMV2Texture *)tex {
    // W51-S20: always mark _hasRotatedWrite & sync-retire rotated writes
    if (!tex || tex->_iosRotation == 0u || tex->_rotPhysRes.token_id == 0) return;
    _hasRotatedWrite = YES;
    [tex _nmv2MarkRotationShadowDirty];
    if (!_rotDirtyTextures) _rotDirtyTextures = [[NSMutableArray alloc] init];
    if (![_rotDirtyTextures containsObject:tex]) {
        [_rotDirtyTextures addObject:tex];
    }
}''',
    "_nmv2MarkRotationWriteTarget sets _hasRotatedWrite",
)

# 1d. Fix _nmv2FlushRotationDirtyTextures to also handle _parentTexture (views over rotated IOSurfaces!)
#     and flush immediately at endEncoding of render pass AND blit pass!
patch_once(
    mm,
    'W51-S20-ENDRP',
    '''    if (_cmdBuf) {
        _cmdBuf->_inRenderPass = NO;
    }''',
    '''    if (_cmdBuf) {
        _cmdBuf->_inRenderPass = NO;
        [_cmdBuf _nmv2FlushRotationDirtyTextures]; // W51-S20-ENDRP
    }''',
    "flush rotated dirty textures at render encoder endEncoding",
)

# 1e. In graphics & compute texture binding, ensure rotated textures read-sync BEFORE draw/dispatch (via batch_builder hoist!)
patch_once(
    mm,
    '[_cmdBuf _nmv2EnsureRotationReadSync:tex]; // W51-S20-GFXREAD',
    '''            auto processTexSlot = [&](uint32_t t) -> BOOL {
                __unsafe_unretained NMV2Texture *tex =
                    (texs && texs[t]) ? texs[t] : ((fallbackTexs && fallbackTexs[t]) ? fallbackTexs[t] : nil);
                if (!tex) return YES;''',
    '''            auto processTexSlot = [&](uint32_t t) -> BOOL {
                __unsafe_unretained NMV2Texture *tex =
                    (texs && texs[t]) ? texs[t] : ((fallbackTexs && fallbackTexs[t]) ? fallbackTexs[t] : nil);
                if (!tex) return YES;
                if (tex->_iosRotation != 0u && tex->_rotPhysRes.token_id != 0 && _cmdBuf) {
                    [_cmdBuf _nmv2EnsureRotationReadSync:tex]; // W51-S20-GFXREAD
                }''',
    "ensure rotated textures read-sync when sampled in graphics pass",
)
patch_once(
    mm,
    '[_cmdBuf _nmv2EnsureRotationReadSync:tex]; // W51-S20-CSREAD',
    '''        auto processCsTex = [&](uint32_t t) -> BOOL {
            __unsafe_unretained NMV2Texture *tex = _boundTextures[t];
            if (!tex) return YES;''',
    '''        auto processCsTex = [&](uint32_t t) -> BOOL {
            __unsafe_unretained NMV2Texture *tex = _boundTextures[t];
            if (!tex) return YES;
            if (tex->_iosRotation != 0u && tex->_rotPhysRes.token_id != 0 && _cmdBuf) {
                [_cmdBuf _nmv2EnsureRotationReadSync:tex]; // W51-S20-CSREAD
            }''',
    "ensure rotated textures read-sync when sampled in compute pass",
)

# 1f. In _executeCommitOnSubmitQueue: sync-retire rotated writes (like nx789j t121 backboardd nativePresentation sync!)
#     AND emit arm64 dsb sy before nm_v2_batch_commit* (nx789j g27 Darwin Gen8 submit barrier)
patch_once(
    mm,
    'const BOOL needSyncRetire = tailReservationsHeld || hasShadowedPresent || _hasRotatedWrite; // W51-S20',
    '    const BOOL needSyncRetire = tailReservationsHeld || hasShadowedPresent;',
    '    const BOOL needSyncRetire = tailReservationsHeld || hasShadowedPresent || _hasRotatedWrite; // W51-S20',
    "sync-retire rotated writes (t121 scanout sync)",
)
patch_once(
    mm,
    '__asm__ volatile("dsb sy" ::: "memory"); // W51-S20-G27-BARRIER1',
    '        const int32_t crc = nm_v2_batch_commit(_dev, batch, outFence);',
    '        __asm__ volatile("dsb sy" ::: "memory"); // W51-S20-G27-BARRIER1\n        const int32_t crc = nm_v2_batch_commit(_dev, batch, outFence);',
    "A8XX dsb sy before nm_v2_batch_commit",
)
patch_once(
    mm,
    '__asm__ volatile("dsb sy" ::: "memory"); // W51-S20-G27-BARRIER2',
    '    const int32_t crc = nm_v2_batch_commit_with_seeds(_dev, batch, ptr, count, outFence);',
    '    __asm__ volatile("dsb sy" ::: "memory"); // W51-S20-G27-BARRIER2\n    const int32_t crc = nm_v2_batch_commit_with_seeds(_dev, batch, ptr, count, outFence);',
    "A8XX dsb sy before nm_v2_batch_commit_with_seeds",
)

# 1g. Also ensure rotated read-sync handles initial sync even if seed==0 (use BOOL _rotHasSynced instead of seed!=0)
patch_once(
    mm,
    'BOOL _rotSeedValid; // W51-S20',
    '    uint32_t _rotLastSyncedSeed;\n',
    '    uint32_t _rotLastSyncedSeed;\n    BOOL _rotSeedValid; // W51-S20\n',
    "_rotSeedValid ivar on NMV2Texture",
)
patch_once(
    mm,
    'if (!_rotSeedValid) return YES; // W51-S20',
    '''- (BOOL)_nmv2NeedsRotationReadSync {
    if (_iosRotation == 0u || !_iosurface) return NO;
    return IOSurfaceGetSeed(_iosurface) != _rotLastSyncedSeed;
}
- (void)_nmv2MarkRotationSeedSynced {
    _rotLastSyncedSeed = _iosurface ? IOSurfaceGetSeed(_iosurface) : 0u;
}''',
    '''- (BOOL)_nmv2NeedsRotationReadSync {
    if (_iosRotation == 0u || !_iosurface) return NO;
    if (!_rotSeedValid) return YES; // W51-S20
    return IOSurfaceGetSeed(_iosurface) != _rotLastSyncedSeed;
}
- (void)_nmv2MarkRotationSeedSynced {
    _rotLastSyncedSeed = _iosurface ? IOSurfaceGetSeed(_iosurface) : 0u;
    _rotSeedValid = YES;
}''',
    "_rotSeedValid read sync fix",
)
patch_once(
    mm,
    'tex->_rotSeedValid = YES; // W51-S20-FLUSH',
    '''                IOSurfaceLock(tex->_iosurface, 0, nullptr);
                IOSurfaceUnlock(tex->_iosurface, 0, nullptr);
                tex->_rotLastSyncedSeed = IOSurfaceGetSeed(tex->_iosurface);''',
    '''                IOSurfaceLock(tex->_iosurface, 0, nullptr);
                IOSurfaceUnlock(tex->_iosurface, 0, nullptr);
                tex->_rotLastSyncedSeed = IOSurfaceGetSeed(tex->_iosurface);
                tex->_rotSeedValid = YES; // W51-S20-FLUSH''',
    "_rotSeedValid on rotation flush",
)

# 2. Rust metal-plan: hoist BlitCopyTexture before active BeginPass when called inside an active render pass!
bb = ROOT / "rust/metal-plan/src/batch_builder.rs"
patch_once(
    bb,
    '// W51-S20: hoist rotation read-sync blit before active render pass',
    '''    pub fn blit_copy_texture(
        &mut self,
        src: NmResourceToken,
        dst: NmResourceToken,
        width: u32,
        height: u32,
    ) {
        self.explicit_leases.add(src, ACCESS_READ);
        self.explicit_leases.add(dst, ACCESS_WRITE);
        self.ops.push(PlannedOp::BlitCopyTexture {
            src,
            dst,
            width,
            height,
        });
    }''',
    '''    pub fn blit_copy_texture(
        &mut self,
        src: NmResourceToken,
        dst: NmResourceToken,
        width: u32,
        height: u32,
    ) {
        self.explicit_leases.add(src, ACCESS_READ);
        self.explicit_leases.add(dst, ACCESS_WRITE);
        let op = PlannedOp::BlitCopyTexture {
            src,
            dst,
            width,
            height,
        };
        // W51-S20: hoist rotation read-sync blit before active render pass
        if self.active_pass_id != 0 {
            if let Some(pos) = self.ops.iter().rposition(|o| {
                matches!(o, PlannedOp::BeginPass { pass_id, .. } if *pass_id == self.active_pass_id)
            }) {
                self.ops.insert(pos, op);
                return;
            }
        }
        self.ops.push(op);
    }''',
    "batch_builder.rs hoist BlitCopyTexture before active BeginPass",
)

# 3. pm4-a740: A830 errata from nx789j g26 + g27 (QCTDD11454083 PC_DGEN_RAST_CNTL + r35b zero SP_{HS,DS,GS}_BASE)
sys3d = ROOT / "cpp/pm4-a740/src/sysmem_3d.cpp"
patch_once(
    sys3d,
    '// W51-S20 QCTDD11454083',
    '    const auto pc_rast = PC_DGEN_RAST_CNTL(A7XX, .mode = poly_mode);',
    '    const auto pc_poly_mode = (writer.is_a830() && poly_mode == POLYMODE6_TRIANGLES) ? POLYMODE6_LINES : poly_mode; // W51-S20 QCTDD11454083\n    const auto pc_rast = PC_DGEN_RAST_CNTL(A7XX, .mode = pc_poly_mode);',
    "sysmem_3d.cpp A830 QCTDD11454083 PC_DGEN_RAST_CNTL",
)

ibw = ROOT / "cpp/pm4-a740/src/ib_writer.cpp"
patch_once(
    ibw,
    '// W51-S20 r35b: zero disabled SP_{HS,DS,GS}_BASE on A830',
    '''            []{ fd_reg_pair r{}; r.reg = 0xab08u; r.value = 1u; return r; }(), // W51-S14u: A8XX SP_GFX_BINDLESS_INVALIDATE
            []{ fd_reg_pair r{}; r.reg = 0xa9c0u; r.value = 1u; return r; }(), // W51-S14u: A8XX SP_CS_BINDLESS_INVALIDATE
        };''',
    '''            []{ fd_reg_pair r{}; r.reg = 0xab08u; r.value = 1u; return r; }(), // W51-S14u: A8XX SP_GFX_BINDLESS_INVALIDATE
            []{ fd_reg_pair r{}; r.reg = 0xa9c0u; r.value = 1u; return r; }(), // W51-S14u: A8XX SP_CS_BINDLESS_INVALIDATE
            // W51-S20 r35b: zero disabled SP_{HS,DS,GS}_BASE on A830
            []{ fd_reg_pair r{}; r.reg = 0xa834u; r.value = 0u; return r; }(),
            []{ fd_reg_pair r{}; r.reg = 0xa835u; r.value = 0u; return r; }(),
            []{ fd_reg_pair r{}; r.reg = 0xa85cu; r.value = 0u; return r; }(),
            []{ fd_reg_pair r{}; r.reg = 0xa85du; r.value = 0u; return r; }(),
            []{ fd_reg_pair r{}; r.reg = 0xa88du; r.value = 0u; return r; }(),
            []{ fd_reg_pair r{}; r.reg = 0xa88eu; r.value = 0u; return r; }(),
        };''',
    "ib_writer.cpp r35b zero SP_{HS,DS,GS}_BASE on A830",
)

ibh = ROOT / "cpp/pm4-a740/include/pm4_a740/ib_writer.hpp"
patch_once(
    ibh,
    'kIb1PreambleDwordsA750 = 402;',
    '    static constexpr uint32_t kIb1PreambleDwordsA750 = 386;\n    static constexpr uint32_t kStateRestoreReserveDwordsA740 = 434;\n    static constexpr uint32_t kStateRestoreReserveDwordsA750 = 482;',
    '    static constexpr uint32_t kIb1PreambleDwordsA750 = 402;\n    static constexpr uint32_t kStateRestoreReserveDwordsA740 = 434;\n    static constexpr uint32_t kStateRestoreReserveDwordsA750 = 498;',
    "ib_writer.hpp bump A750/A830 preamble reserve (+16 dwords)",
)

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()

# 4. Rebuild Rust libnative_metal_v2_ffi.a for aarch64-apple-ios
env_cargo = dict(**subprocess.os.environ)
env_cargo["CARGO_TARGET_DIR"] = str(BASE / "_cargo_target_arm64")
env_cargo["PATH"] = f"{pathlib.Path.home()}/.cargo/bin:" + env_cargo.get("PATH", "")
# Find rust manifest for native_metal_v2_ffi
cargo_toml = next((ROOT / "rust").rglob("Cargo.toml"))
print(f"[BUILD] cargo build --release --target aarch64-apple-ios in {ROOT / 'rust'}", flush=True)
subprocess.run(
    ["cargo", "build", "--release", "--target", "aarch64-apple-ios", "-p", "native-metal-v2-ffi"],
    cwd=str(ROOT / "rust"),
    env=env_cargo,
    check=True,
)
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert rust_lib.is_file()
print(f"[PASS] Rebuilt {rust_lib} ({rust_lib.stat().st_size} B)", flush=True)

# 5. Rebuild pm4-a740 static lib
pm4_srcs = [
    "descriptors_a740.cpp", "emitter.cpp", "gmem_a740.cpp",
    "ib_writer.cpp", "sysmem_3d.cpp", "ubwc_a740.cpp",
]
pm4_objs = []
for src_name in pm4_srcs:
    src_p = ROOT / "cpp/pm4-a740/src" / src_name
    obj_p = PM4_OBJ / f"{src_name}.o"
    subprocess.run([
        CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
        "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
        "-std=c++20",
        "-I", str(ROOT / "cpp/pm4-a740/include"),
        "-I", str(ROOT / "cpp/pm4-a740/src"),
        "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
        "-I", str(ROOT / "schema/include"),
        "-c", str(src_p), "-o", str(obj_p),
    ], check=True)
    pm4_objs.append(str(obj_p))
pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists(): pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *pm4_objs], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# 6. Compile NativeAdrenoMetalV2.mm
mm_obj = OUT / "NativeAdrenoMetalV2_arm64.o"
subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
    "-fobjc-arc", "-std=c++20",
    "-DNATIVE_METAL_IOKIT_DLOPEN=1",
    "-I", str(ROOT / "objc/NativeAdrenoMetalV2"),
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "cpp/air-to-nir/include"),
    "-I", str(ROOT / "schema/include"),
    "-I", str(ROOT / "rust/metal-plan/include"),
    "-c", str(mm), "-o", str(mm_obj),
], check=True)
print(f"[PASS] Compiled NativeAdrenoMetalV2_arm64.o ({mm_obj.stat().st_size} B)", flush=True)

# 7. Link, strip, 4K codesign NativeAdrenoMetalV2_w51s20.bundle
air_lib = BASE / "_out_w51s14ab/libair_to_nir_arm64.a"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]

bundle_dir = OUT / "NativeAdrenoMetalV2_w51s20.bundle"
if bundle_dir.exists(): shutil.rmtree(bundle_dir)
bundle_dir.mkdir(parents=True)
bundle_bin = bundle_dir / "NativeAdrenoMetalV2"
subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-bundle", "-Wl,-dead_strip",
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
summary = {"size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash, "otool_iokit": 0, "codesign_strict": "PASS"}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S20_SUMMARY:", json.dumps(summary), flush=True)
