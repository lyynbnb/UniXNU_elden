#!/usr/bin/env python3
"""Tier 2B on CiscoMac -> Final 4K-signed W51-S24 bundle:
  1. RM-2 g27 r41-p4: CP_REG_TEST + CP_COND_REG_EXEC(PRED_TEST) empty-tile culling on A830
     (opt-in NM_A830_TILE_CULL=1, default 0) + A830 5-dword CP_SET_BIN_DATA5_OFFSET.
  2. RM-2 g27 r28: A830 Mutable Color UBWC 5.0 (opt-in NM_A830_MUTABLE_UBWC=1, default 0).
  3. Snapdragon-Hackintosh Tier 2B runtime opts (all independent opt-in env-gated, iPadOS Jetsam-safe):
     - NM_V2_BIG_SLAB_ARENA=1 (64 MiB client / 32 MiB compositor transient pool, 1 MiB data arena)
     - NM_V2_RING0_ISOLATION=1 (X1E_6LAYER_RING0_ISOLATION: backboardd/WindowServer exclusive Ring 0)
     - NM_V2_WAIT_SPIN_US=<us> (lock-free status-page spin before kernel WAIT_FENCE syscall)
"""
import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT24B = BASE / "_out_w51s24b"
OUT = BASE / "_out_w51s24"
OUT.mkdir(parents=True, exist_ok=True)


def patch_once(path: pathlib.Path, marker: str, old: str, new: str, label: str):
    txt = path.read_text("utf-8")
    if marker in txt:
        print(f"[OK] {label} already applied", flush=True)
        return False
    cnt = txt.count(old)
    assert cnt == 1, f"Anchor mismatch ({cnt}) for {label} in {path}"
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"[PATCHED] {label}", flush=True)
    return True


# =============================================================================
# 1. RM-2 g27 r41-p4: CP_REG_TEST empty-tile culling in pm4-a740 (opt-in NM_A830_TILE_CULL=1)
# =============================================================================
ibh = ROOT / "cpp/pm4-a740/include/pm4_a740/ib_writer.hpp"
patch_once(
    ibh, "void patch_word(uint32_t idx, uint32_t val)",
    "    [[nodiscard]] uint32_t word_count() const { return static_cast<uint32_t>(batch_.words.size()); }",
    "    [[nodiscard]] uint32_t word_count() const { return static_cast<uint32_t>(batch_.words.size()); }\n"
    "    void patch_word(uint32_t idx, uint32_t val) { if (idx < batch_.words.size()) batch_.words[idx] = val; }",
    "ib_writer.hpp patch_word helper",
)
patch_once(
    ibh, "const NmA740VscPlan *vsc = nullptr);",
    """NmEmitStatus emit_gmem_tile_end_mrt(IbWriter &writer,
                                    const NmRenderPassBeginPayload &rp,
                                    const NmA740GmemTilePlan &plan,
                                    const NmRenderPassAttachmentDesc *resolve_colors,
                                    uint32_t resolve_mask,
                                    const NmA740GmemClipRect *clip = nullptr,
                                    bool hw_vsc_active = false,
                                    bool disable_sample_counter = false,
                                    const NmRenderPassAttachmentDesc *sep_stencil = nullptr);""",
    """NmEmitStatus emit_gmem_tile_end_mrt(IbWriter &writer,
                                    const NmRenderPassBeginPayload &rp,
                                    const NmA740GmemTilePlan &plan,
                                    const NmRenderPassAttachmentDesc *resolve_colors,
                                    uint32_t resolve_mask,
                                    const NmA740GmemClipRect *clip = nullptr,
                                    bool hw_vsc_active = false,
                                    bool disable_sample_counter = false,
                                    const NmRenderPassAttachmentDesc *sep_stencil = nullptr,
                                    uint32_t tx = 0u,
                                    uint32_t ty = 0u,
                                    const NmA740VscPlan *vsc = nullptr);""",
    "ib_writer.hpp emit_gmem_tile_end_mrt optional vsc coords",
)

gmem = ROOT / "cpp/pm4-a740/src/gmem_a740.cpp"
patch_once(
    gmem, "if (writer.is_a750() || writer.is_a830()) {",
    "        // Adreno 750 (a7xx_gen3, has_abs_bin_mask=true) uses 5-dword CP_SET_BIN_DATA5_OFFSET with ABS_MASK.\n"
    "        if (writer.is_a750()) {",
    "        // Adreno 750 / 830 (has_abs_bin_mask=true) use 5-dword CP_SET_BIN_DATA5_OFFSET with ABS_MASK.\n"
    "        if (writer.is_a750() || writer.is_a830()) {",
    "gmem_a740.cpp A830 5-dword CP_SET_BIN_DATA5_OFFSET",
)
patch_once(
    gmem, "const NmA740VscPlan *vsc) {",
    """NmEmitStatus emit_gmem_tile_end_mrt(IbWriter &writer,
                                    const NmRenderPassBeginPayload &rp,
                                    const NmA740GmemTilePlan &plan,
                                    const NmRenderPassAttachmentDesc *resolve_colors,
                                    uint32_t resolve_mask,
                                    const NmA740GmemClipRect *clip,
                                    bool hw_vsc_active,
                                    bool disable_sample_counter,
                                    const NmRenderPassAttachmentDesc *sep_stencil) {""",
    """NmEmitStatus emit_gmem_tile_end_mrt(IbWriter &writer,
                                    const NmRenderPassBeginPayload &rp,
                                    const NmA740GmemTilePlan &plan,
                                    const NmRenderPassAttachmentDesc *resolve_colors,
                                    uint32_t resolve_mask,
                                    const NmA740GmemClipRect *clip,
                                    bool hw_vsc_active,
                                    bool disable_sample_counter,
                                    const NmRenderPassAttachmentDesc *sep_stencil,
                                    uint32_t tx,
                                    uint32_t ty,
                                    const NmA740VscPlan *vsc) {""",
    "gmem_a740.cpp emit_gmem_tile_end_mrt def signature",
)
patch_once(
    gmem, "NM_A830_TILE_CULL",
    """    const uint32_t m_resolve = pack_marker(RM6_BIN_RESOLVE, true);
    st = writer.emit_pkt7(CP_SET_MARKER, &m_resolve, 1);
    if (st != NM_EMIT_OK) return st;""",
    """    // RM-2 g27 r41-p4 (nx789j): Opt-in CP_REG_TEST + CP_COND_REG_EXEC(PRED_TEST) empty-tile store culling
    // on Adreno 830 (env NM_A830_TILE_CULL=1, default 0 for safe fallback). Only eligible for single-color
    // LOAD+STORE 1x tiled passes with no clear/resolve/depth-store/OQ.
    static const bool sA830TileCull = []() {
        const char *e = getenv("NM_A830_TILE_CULL");
        return e && e[0] == '1';
    }();
    bool condStorePredActive = false;
    uint32_t condStoreLenWordIdx = 0u;
    if (sA830TileCull && writer.is_a830() && hw_vsc_active && vsc != nullptr && vsc->used_pipes > 0u &&
        !disable_sample_counter && resolve_mask == 0u && rp.sample_count <= 1u && rp.color_count == 1u &&
        rp.depth_stencil.store_action != NM_STORE_ACTION_STORE &&
        (!sep_stencil || sep_stencil->store_action != NM_STORE_ACTION_STORE) &&
        rp.colors[0].pixel_format != NM_FMT_NONE &&
        rp.colors[0].load_action == NM_LOAD_ACTION_LOAD &&
        rp.colors[0].store_action == NM_STORE_ACTION_STORE &&
        !color_store_uses_cp_blit(rp.colors[0], rp.sample_count, rp.render_width, rp.render_height)) {
        const uint32_t px = tx / vsc->pipe_w;
        const uint32_t py = ty / vsc->pipe_h;
        const uint32_t pipe = py * vsc->pipe_count_x + px;
        const uint32_t local_x = tx % vsc->pipe_w;
        const uint32_t local_y = ty % vsc->pipe_h;
        const uint32_t last_w = ((plan.tile_count_x - 1u) % vsc->pipe_w) + 1u;
        const uint32_t pw = (px + 1u == vsc->pipe_count_x) ? last_w : vsc->pipe_w;
        const uint32_t slot = local_y * pw + local_x;
        constexpr uint32_t kPredBit = 3u;
        const uint32_t regTestWord =
            A6XX_CP_REG_TEST_0_SCRATCH_MEM_OFFSET(pipe) |
            A6XX_CP_REG_TEST_0_SOURCE(SOURCE_SCRATCH_MEM) |
            A6XX_CP_REG_TEST_0_BIT(slot) |
            A6XX_CP_REG_TEST_0_SKIP_WAIT_FOR_ME |
            A6XX_CP_REG_TEST_0_PRED_BIT(kPredBit);
        st = writer.emit_pkt7(CP_REG_TEST, &regTestWord, 1);
        if (st != NM_EMIT_OK) return st;
        const uint32_t condWords[2] = {
            CP_COND_REG_EXEC_0_MODE(PRED_TEST) | CP_COND_REG_EXEC_0_PRED_BIT(kPredBit),
            0u,
        };
        st = writer.emit_pkt7(CP_COND_REG_EXEC, condWords, 2);
        if (st != NM_EMIT_OK) return st;
        condStoreLenWordIdx = writer.word_count() - 1u;
        condStorePredActive = true;
    }

    const uint32_t m_resolve = pack_marker(RM6_BIN_RESOLVE, true);
    st = writer.emit_pkt7(CP_SET_MARKER, &m_resolve, 1);
    if (st != NM_EMIT_OK) return st;""",
    "gmem_a740.cpp RM-2 r41-p4 CP_REG_TEST predicate begin",
)
# Patch right before RM6_BIN_RENDER_END so RM6_BIN_RENDER_END executes unconditionally for every tile!
gmem_txt = gmem.read_text("utf-8")
if "if (condStorePredActive)" not in gmem_txt:
    idx_fn = gmem_txt.index("NmEmitStatus emit_gmem_tile_end_mrt(")
    idx_end = gmem_txt.index("\n}\n", idx_fn)
    fn_tail = gmem_txt[idx_end - 160 : idx_end]
    end_marker = "    const uint32_t m_end = pack_marker(RM6_BIN_RENDER_END, false);"
    assert end_marker in fn_tail, f"Unexpected emit_gmem_tile_end_mrt tail: {fn_tail!r}"
    patched_tail = fn_tail.replace(
        end_marker,
        "    if (condStorePredActive) {\n"
        "        const uint32_t skipped = writer.word_count() - (condStoreLenWordIdx + 1u);\n"
        "        writer.patch_word(condStoreLenWordIdx, PRED_TEST_CP_COND_REG_EXEC_1_DWORDS(skipped));\n"
        "    }\n" + end_marker,
        1,
    )
    gmem.write_text(gmem_txt[: idx_end - 160] + patched_tail + gmem_txt[idx_end:], encoding="utf-8")
    print("[PATCHED] gmem_a740.cpp RM-2 r41-p4 patch CP_COND_REG_EXEC skip_dwords before RM6_BIN_RENDER_END", flush=True)
else:
    print("[OK] gmem_a740.cpp RM-2 r41-p4 patch skip_dwords already applied", flush=True)

p_emit = ROOT / "cpp/pm4-a740/src/emitter.cpp"
patch_once(
    p_emit, "tx, ty, run_hw_vsc ? &vsc_plan : nullptr);",
    """                                    st = emit_gmem_tile_end_mrt(writer, rp, plan, resolve_colors, resolve_mask,
                                                                tile_clip, run_hw_vsc, gmem_has_oq, sep_stencil_ptr);""",
    """                                    st = emit_gmem_tile_end_mrt(writer, rp, plan, resolve_colors, resolve_mask,
                                                                tile_clip, run_hw_vsc, gmem_has_oq, sep_stencil_ptr,
                                                                tx, ty, run_hw_vsc ? &vsc_plan : nullptr);""",
    "emitter.cpp pass tx/ty/vsc_plan to emit_gmem_tile_end_mrt",
)

# =============================================================================
# 2. Rust native-metal-v2-ffi: NM_V2_WAIT_SPIN_US opt-in status-page spin
# =============================================================================
ffi_rs = ROOT / "rust/native-metal-v2-ffi/src/lib.rs"
patch_once(
    ffi_rs, "NM_V2_WAIT_SPIN_US",
    """                if !hw_already_retired {
                    match backend_xnu_adreno::transport::iokit::wait_fence_tunnel_raw(""",
    """                // W51-S24 (Snapdragon-Hackintosh Tier 2B): opt-in lock-free status-page spin
                // (NM_V2_WAIT_SPIN_US=<us>, default 0) before sleeping in kernel WAIT_FENCE syscall.
                if !hw_already_retired && timeout_ns > 0 && fence_value <= u32::MAX as u64 {
                    static SPIN_US: std::sync::OnceLock<u64> = std::sync::OnceLock::new();
                    let spin_us = *SPIN_US.get_or_init(|| {
                        std::env::var("NM_V2_WAIT_SPIN_US")
                            .ok()
                            .and_then(|s| s.parse::<u64>().ok())
                            .unwrap_or(0)
                            .min(500)
                    });
                    if spin_us > 0 {
                        if let Some(sp_ptr) = d.status_page_ptr {
                            let f32v = fence_value as u32;
                            let deadline = std::time::Instant::now()
                                + std::time::Duration::from_micros(spin_us.min(timeout_ns / 1000).max(1));
                            while std::time::Instant::now() < deadline {
                                if let Some((flags, submitted, global_retired, _)) =
                                    XnuAdrenoBackend::<ActiveTransport>::peek_status_page_retired(sp_ptr)
                                {
                                    if (flags & backend_xnu_adreno::abi::status_page::FLAG_POISONED) != 0 {
                                        break;
                                    }
                                    if (submitted.wrapping_sub(f32v) as i32) >= 0
                                        && (global_retired.wrapping_sub(f32v) as i32) >= 0
                                    {
                                        hw_already_retired = true;
                                        hw_retired_u64 = u64::from(global_retired).max(fence_value);
                                        break;
                                    }
                                }
                                std::hint::spin_loop();
                            }
                        }
                    }
                }
                if !hw_already_retired {
                    match backend_xnu_adreno::transport::iokit::wait_fence_tunnel_raw(""",
    "lib.rs NM_V2_WAIT_SPIN_US opt-in status-page spin",
)

# =============================================================================
# 3. NativeAdrenoMetalV2.mm: RM-2 r28 Mutable UBWC 5.0 + NM_V2_BIG_SLAB_ARENA + NM_V2_RING0_ISOLATION
# =============================================================================
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

# 3a. NM_V2_BIG_SLAB_ARENA (opt-in, safely scaled for Elden 16 GiB / iPadOS Jetsam)
patch_once(
    mm, "NM_V2_BIG_SLAB_ARENA",
    """static inline uint64_t nm_v2_transient_pool_max_bytes(void) {
    return nm_v2_is_window_server_proc() ? kNMV2TransientPoolMaxTotalBytesWs : kNMV2TransientPoolMaxTotalBytesClient;
}
static inline uint64_t nm_v2_data_arena_chunk_bytes(void) {
    return nm_v2_is_window_server_proc() ? kNMV2DataArenaChunkBytesWs : kNMV2DataArenaChunkBytesClient;
}""",
    """static inline BOOL nm_v2_big_slab_arena_enabled(void) {
    static int sEn = -1;
    if (__builtin_expect(sEn < 0, 0)) {
        const char *e = getenv("NM_V2_BIG_SLAB_ARENA");
        sEn = (e && e[0] == '1') ? 1 : 0;
    }
    return sEn != 0;
}
static inline uint64_t nm_v2_transient_pool_max_bytes(void) {
    if (nm_v2_big_slab_arena_enabled()) {
        // Safely scaled for Elden iPadOS Jetsam (32 MiB compositor / 64 MiB client).
        return nm_v2_is_window_server_proc() ? (32ULL * 1024ULL * 1024ULL) : (64ULL * 1024ULL * 1024ULL);
    }
    return nm_v2_is_window_server_proc() ? kNMV2TransientPoolMaxTotalBytesWs : kNMV2TransientPoolMaxTotalBytesClient;
}
static inline uint64_t nm_v2_data_arena_chunk_bytes(void) {
    if (nm_v2_big_slab_arena_enabled()) {
        return 1024ULL * 1024ULL;
    }
    return nm_v2_is_window_server_proc() ? kNMV2DataArenaChunkBytesWs : kNMV2DataArenaChunkBytesClient;
}""",
    "NativeAdrenoMetalV2.mm NM_V2_BIG_SLAB_ARENA (opt-in, Jetsam-scaled)",
)

# 3b. X1E_6LAYER_RING0_ISOLATION (opt-in NM_V2_RING0_ISOLATION=1)
patch_once(
    mm, "nm_v2_apply_kernel_priority(",
    """- (BOOL)setGPUPriority:(NSUInteger)priority offset:(unsigned short)offset {
    (void)offset;
    if (priority == 3 || priority > 5) return NO;
    _gpuPriority = priority;
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        nm_v2_device_set_priority(st->_dev, (uint32_t)_gpuPriority, (uint32_t)_bgPriority);
    }
    return YES;
}
- (NSUInteger)getGPUPriority { return _gpuPriority; }
- (BOOL)setBackgroundGPUPriority:(NSUInteger)priority {
    return [self setBackgroundGPUPriority:priority offset:0];
}
- (BOOL)setBackgroundGPUPriority:(NSUInteger)priority offset:(unsigned short)offset {
    (void)offset;
    if (priority > 5) return NO;
    _bgPriority = priority;
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        nm_v2_device_set_priority(st->_dev, (uint32_t)_gpuPriority, (uint32_t)_bgPriority);
    }
    return YES;
}
- (NSUInteger)getBackgroundGPUPriority { return _bgPriority; }
- (BOOL)_setGPUPriority:(NSUInteger)priority backgroundPriority:(NSUInteger)bgPriority {
    if (priority == 3 || priority > 5 || bgPriority > 5) return NO;
    _gpuPriority = priority;
    _bgPriority = bgPriority;
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        nm_v2_device_set_priority(st->_dev, (uint32_t)_gpuPriority, (uint32_t)_bgPriority);
    }
    return YES;
}""",
    """static inline void nm_v2_apply_kernel_priority(NmV2Device *dev, uint32_t fg, uint32_t bg) {
    if (!dev) return;
    static int sRing0Iso = -1;
    if (__builtin_expect(sRing0Iso < 0, 0)) {
        const char *e = getenv("NM_V2_RING0_ISOLATION");
        sRing0Iso = (e && e[0] == '1') ? 1 : 0;
    }
    if (sRing0Iso) {
        if (nm_v2_is_window_server_proc()) {
            fg = 0u; bg = 0u;
        } else {
            if (fg == 0u || fg == 4u || fg == 5u) fg = 1u;
            if (bg == 0u || bg == 4u || bg == 5u) bg = 2u;
        }
    }
    (void)nm_v2_device_set_priority(dev, fg, bg);
}
- (BOOL)setGPUPriority:(NSUInteger)priority offset:(unsigned short)offset {
    (void)offset;
    if (priority == 3 || priority > 5) return NO;
    _gpuPriority = priority;
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        nm_v2_apply_kernel_priority(st->_dev, (uint32_t)_gpuPriority, (uint32_t)_bgPriority);
    }
    return YES;
}
- (NSUInteger)getGPUPriority { return _gpuPriority; }
- (BOOL)setBackgroundGPUPriority:(NSUInteger)priority {
    return [self setBackgroundGPUPriority:priority offset:0];
}
- (BOOL)setBackgroundGPUPriority:(NSUInteger)priority offset:(unsigned short)offset {
    (void)offset;
    if (priority > 5) return NO;
    _bgPriority = priority;
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        nm_v2_apply_kernel_priority(st->_dev, (uint32_t)_gpuPriority, (uint32_t)_bgPriority);
    }
    return YES;
}
- (NSUInteger)getBackgroundGPUPriority { return _bgPriority; }
- (BOOL)_setGPUPriority:(NSUInteger)priority backgroundPriority:(NSUInteger)bgPriority {
    if (priority == 3 || priority > 5 || bgPriority > 5) return NO;
    _gpuPriority = priority;
    _bgPriority = bgPriority;
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        nm_v2_apply_kernel_priority(st->_dev, (uint32_t)_gpuPriority, (uint32_t)_bgPriority);
    }
    return YES;
}""",
    "NativeAdrenoMetalV2.mm X1E_6LAYER_RING0_ISOLATION (opt-in NM_V2_RING0_ISOLATION=1)",
)

# 3c. RM-2 g27 r28: A830 Mutable Color UBWC 5.0 (opt-in NM_A830_MUTABLE_UBWC=1, default 0)
patch_once(
    mm, "NM_A830_MUTABLE_UBWC",
    """    const BOOL ubwcEligible =
        !sDisableUbwc &&
        !NM_IS_ADRENO830_CHIP(st->_devInfo.chip_id) &&
        is2dOrMsaa &&
        mips == 1 && layers == 1 &&
        desc.width >= NM_A740_UBWC_MIN_WIDTH &&
        ((isDepthStencil && nm_v2_is_depth_ubwc_format(fmt) &&
          (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless)) ||
         (!isDepthStencil && sampleCount == 1 &&
          (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless)));""",
    """    // RM-2 g27 r28 (nx789j): Opt-in A830 Mutable Color UBWC 5.0 (NM_A830_MUTABLE_UBWC=1, default 0).
    // Eligible on A830 Gen8 for uncompressed single-plane >=16 bpp color textures (excl. RGB9E5).
    static const bool sA830MutableUbwc = []() {
        const char *e = getenv("NM_A830_MUTABLE_UBWC");
        return e && e[0] == '1';
    }();
    const BOOL isA830 = NM_IS_ADRENO830_CHIP(st->_devInfo.chip_id);
    const BOOL a830ColorUbwcOk =
        isA830 && sA830MutableUbwc && !isDepthStencil && sampleCount == 1 &&
        desc.pixelFormat != MTLPixelFormatRGB9E5Float &&
        bpp >= 2u && (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless);
    const BOOL ubwcEligible =
        !sDisableUbwc &&
        is2dOrMsaa &&
        mips == 1 && layers == 1 &&
        desc.width >= NM_A740_UBWC_MIN_WIDTH &&
        (a830ColorUbwcOk ||
         (!isA830 &&
          ((isDepthStencil && nm_v2_is_depth_ubwc_format(fmt) &&
            (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless)) ||
           (!isDepthStencil && sampleCount == 1 &&
            (desc.storageMode == MTLStorageModePrivate || desc.storageMode == MTLStorageModeMemoryless)))));""",
    "NativeAdrenoMetalV2.mm RM-2 r28 A830 Mutable Color UBWC 5.0 (opt-in)",
)

# Tag version W51-S24
txt = mm.read_text("utf-8")
if "W51-S23" in txt:
    mm.write_text(txt.replace("W51-S23", "W51-S24"), encoding="utf-8")

# =============================================================================
# 4. Rebuild Rust FFI + pm4-a740 + NativeAdrenoMetalV2.mm -> W51-S24.bundle
# =============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 4a. Rust FFI
env_cargo = dict(os.environ)
env_cargo["CARGO_TARGET_DIR"] = str(BASE / "_cargo_target_arm64")
env_cargo["PATH"] = f"{pathlib.Path.home()}/.cargo/bin:" + env_cargo.get("PATH", "")
print("[BUILD] cargo build --release --target aarch64-apple-ios -p native-metal-v2-ffi", flush=True)
subprocess.run(
    ["cargo", "build", "--release", "--target", "aarch64-apple-ios", "-p", "native-metal-v2-ffi"],
    cwd=str(ROOT / "rust"), env=env_cargo, check=True,
)
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
print(f"[PASS] Rebuilt {rust_lib} ({rust_lib.stat().st_size} B)", flush=True)

# 4b. pm4-a740
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
pm4_srcs = ["descriptors_a740.cpp", "emitter.cpp", "gmem_a740.cpp", "ib_writer.cpp", "sysmem_3d.cpp", "ubwc_a740.cpp"]
pm4_objs = []
for s in pm4_srcs:
    obj = pm4_obj_dir / f"{s}.o"
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20",
        "-I", str(ROOT / "cpp/pm4-a740/include"),
        "-I", str(ROOT / "cpp/pm4-a740/src"),
        "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
        "-I", str(ROOT / "schema/include"),
        "-c", str(ROOT / "cpp/pm4-a740/src" / s), "-o", str(obj),
    ], check=True)
    pm4_objs.append(str(obj))
pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists(): pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *pm4_objs], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# 4c. NativeAdrenoMetalV2.mm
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
air_lib = OUT24B / "libair_to_nir_arm64.a"
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s24.bundle"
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
summary = {"stage": "W51-S24-Full-Tier1+2+RM2+RM3", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S24_SUMMARY:", json.dumps(summary), flush=True)
