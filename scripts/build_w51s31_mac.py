#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S31 (Goal 7: 5-Wave Upstream Harvest + G1-02a
Lock-Free _fastSpecLut + A830-Safe Null Descriptors & IB Bindless Restore) on
CiscoMac.

Inherits the clean W51-S30b source tree on CiscoMac (backs up modified files to
`_backup_w51s30b/` first) and builds all 7 `air-to-nir` objects, all 6
`pm4-a740` objects, and `NativeAdrenoMetalV2.mm` into a 4K-signed iOS 17 arm64
bundle `NativeAdrenoMetalV2_w51s31.bundle`.

Net deltas on top of W51-S30b (all 100% A830/Gen8/iPadOS-safe):
  1. PR #80 (`9c6b4ee`): reuse `cb->_deviceState` / `commitSt` / `_deviceState`
     on inline submit & commit hot paths (`cl_arr_sys` already in W51-S30).
  2. PR #81 (`db624fa171`):
     - `air-to-nir`: >255B MTLB function names (`const char *name` single-alloc),
       64-bit Tier-2 bindless slot clamping to safe null slot 0, `AmplificationId`
       (0) / `AmplificationCount` (1), `atomic.cmpxchg` `NM_AIR_ACCESS_WRITE` +
       `cmpxchg.weak` pointer expected form, graphics `PtrKind::DeviceBuffer` null
       pointer check via `resinfo.b`, and `kRevision*` cache bump (`v33s31-t2clamp`).
       (`widen_fp16_div_for_ftz` skipped: gen < 8 only; A830 is gen 8.)
     - `pm4-a740`: A830-aware `nm_a740_pack_null_texture_descriptor` (emits genuine
       `A8XX_TEX_MEMOBJ_0..4` null buffer descriptor on A830 and A6XX/A7XX fallback),
       IB-split graphics bindless restore (`set_graphics_bindless` + A830 `0xab08`
       invalidate + `last_bl_seg` cache invalidation in `emitter.cpp`), and
       `GRAS_SC_CNTL.single_prim_mode` preserving `FLUSH_PER_OVERLAP_AND_OVERWRITE`
       on both A750 and A830.
     - `NativeAdrenoMetalV2.mm`: 60s `kNMV2FenceWaitTimeoutNs`, Tier-2 tex/sampler
       heaps initialized/retired/freed with legal null descriptors (never FMT6_NONE),
       `NMV2IndirectArgumentBufferLayout` + `NMV2StructArgBufBuilder` +
       `newArgumentEncoderWithBufferBinding:` / `newIndirectArgumentBufferLayoutWithStructType:`
       / `setDepthStencilState:`, `>4096B -> 65535B` MTLB wrapper name cap,
       `funcs[i].name` null guard, and `nm_v2_heap_cs_only_ubwc_allowed()` (compute-only
       MTLHeap defaults to `TILE6_3`).
  3. `UniXNU-caihong @ b8519d5`: `< 32K px` MTLHeap Color RT skips UBWC (`TILE6_3`).
  4. `G1-02a`: lock-free `_fastSpecLut[8]` on `NMV2ComputePipelineState` +
     `_lastEmittedComputePso` on `NMV2ComputeCommandEncoder` (eliminates redundant
     pipeline/bindless/dispatch-param resets across consecutive specialized dispatches).

Explicitly preserved / skipped per Goal 7 redlines:
  - `DEFAULT_WAIT_SPIN_US` stays `0` (already in `libnative_metal_v2_ffi.a`).
  - `NM_A830_LDG_A` stays default `0` opt-in; `NM_A830_MUTABLE_UBWC` stays `0`.
  - `PR #82` UBWC 4.0 scanout stays default-OFF on A830 (UBWC 5.0 / HBB=16).
  - `Allenwdk @ 7f6c569` Apple3/XR10 capability stripping strictly skipped.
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
OUT = BASE / "_out_w51s31"
BAK = BASE / "_backup_w51s30b"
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


# Paths
air_mod_h = ROOT / "cpp/air-to-nir/include/air_to_nir/air_module.hpp"
air_cabi_h = ROOT / "cpp/air-to-nir/include/air_to_nir/air_to_nir_cabi.h"
air_meta_cpp = ROOT / "cpp/air-to-nir/src/air_metadata.cpp"
air_nir_cpp = ROOT / "cpp/air-to-nir/src/air_to_nir.cpp"
air_cabi_cpp = ROOT / "cpp/air-to-nir/src/air_to_nir_cabi.cpp"

desc_h = ROOT / "cpp/pm4-a740/include/pm4_a740/descriptors_a740.h"
desc_cpp = ROOT / "cpp/pm4-a740/src/descriptors_a740.cpp"
ibw_h = ROOT / "cpp/pm4-a740/include/pm4_a740/ib_writer.hpp"
ibw_cpp = ROOT / "cpp/pm4-a740/src/ib_writer.cpp"
emit_cpp = ROOT / "cpp/pm4-a740/src/emitter.cpp"
gmem_cpp = ROOT / "cpp/pm4-a740/src/gmem_a740.cpp"
sys_cpp = ROOT / "cpp/pm4-a740/src/sysmem_3d.cpp"

mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

for p in (
    air_mod_h, air_cabi_h, air_meta_cpp, air_nir_cpp, air_cabi_cpp,
    desc_h, desc_cpp, ibw_h, ibw_cpp, emit_cpp, gmem_cpp, sys_cpp, mm,
):
    backup_once(p)

# ===========================================================================
# PART A: air-to-nir (PR #81)
# ===========================================================================

rep_once(
    air_mod_h,
    """    BaseVertex,
    BaseInstance,
    Position,""",
    """    BaseVertex,
    BaseInstance,
    AmplificationId,
    AmplificationCount,
    Position,""",
    "air_module.hpp AmplificationId/AmplificationCount",
)

rep_once(
    air_cabi_h,
    """typedef struct NmAirFunctionDesc {
    char     name[256];""",
    """typedef struct NmAirFunctionDesc {
    const char *name;       /* NUL-terminated UTF-8 name owned by the array (freed by nm_air_metallib_free_functions) */""",
    "air_to_nir_cabi.h NmAirFunctionDesc const char *name",
)

rep_once(
    air_meta_cpp,
    """        } else if (key == "air.base_instance") {
            arg.kind = AirArgKind::BaseInstance;
        } else if (key == "air.position") {""",
    """        } else if (key == "air.base_instance") {
            arg.kind = AirArgKind::BaseInstance;
        } else if (key == "air.amplification_id") {
            arg.kind = AirArgKind::AmplificationId;
        } else if (key == "air.amplification_count") {
            arg.kind = AirArgKind::AmplificationCount;
        } else if (key == "air.position") {""",
    "air_metadata.cpp air.amplification_id/count",
)

rep_once(
    air_nir_cpp,
    """    nir_def *make_tex_bindless_handle(const PointerRef &p) {
        if (p.kind == PtrKind::GlobalAddr) {
            return make_bindless_handle_dynamic(2u, nir_u2u32(&b_, effective_global_va(p)));
        }
        return make_bindless_handle(stage_desc_set(), p.desc_slot);
    }

    nir_def *make_sampler_bindless_handle(const PointerRef &p) {
        if (p.kind == PtrKind::GlobalAddr) {
            return make_bindless_handle_dynamic(3u, nir_u2u32(&b_, effective_global_va(p)));
        }
        return make_bindless_handle(stage_desc_set(), p.desc_slot);
    }""",
    """    static constexpr uint32_t kTier2MaxTexSlots = 65536u;
    static constexpr uint32_t kTier2MaxSmpSlots = 4096u;

    nir_def *make_clamped_tier2_slot(const PointerRef &p, uint32_t limit) {
        nir_def *raw = effective_global_va(p);
        if (!raw) {
            return nir_imm_int(&b_, 0);
        }
        // Validate full 64-bit Tier-2 bindless handle in 32-bit halves so uninitialized
        // values or 48-bit VAs fold cleanly to reserved safe null descriptor slot 0.
        if (raw->bit_size == 64) {
            nir_def *lo = nir_unpack_64_2x32_split_x(&b_, raw);
            nir_def *hi = nir_unpack_64_2x32_split_y(&b_, raw);
            nir_def *in_range = nir_iand(&b_, nir_ieq_imm(&b_, hi, 0), nir_ult_imm(&b_, lo, limit));
            return nir_bcsel(&b_, in_range, lo, nir_imm_int(&b_, 0));
        }
        nir_def *slot32 = as_u32(raw);
        return nir_bcsel(&b_, nir_ult_imm(&b_, slot32, limit), slot32, nir_imm_int(&b_, 0));
    }

    nir_def *make_tex_bindless_handle(const PointerRef &p) {
        if (p.kind == PtrKind::GlobalAddr) {
            return make_bindless_handle_dynamic(2u, make_clamped_tier2_slot(p, kTier2MaxTexSlots));
        }
        return make_bindless_handle(stage_desc_set(), p.desc_slot);
    }

    nir_def *make_sampler_bindless_handle(const PointerRef &p) {
        if (p.kind == PtrKind::GlobalAddr) {
            return make_bindless_handle_dynamic(3u, make_clamped_tier2_slot(p, kTier2MaxSmpSlots));
        }
        return make_bindless_handle(stage_desc_set(), p.desc_slot);
    }""",
    "air_to_nir.cpp 64-bit Tier-2 bindless slot clamping",
)

rep_once(
    air_nir_cpp,
    """            case AirArgKind::BaseInstance:
                av.ssa = cast_sysval_to_type(nir_load_base_instance(&b_), tid);
                break;
            case AirArgKind::Position:""",
    """            case AirArgKind::BaseInstance:
                av.ssa = cast_sysval_to_type(nir_load_base_instance(&b_), tid);
                break;
            case AirArgKind::AmplificationId:
                if (entry_.stage == AirStage::Compute) {
                    return fail(NM_AIR_ERR_UNSUPPORTED_STAGE,
                                "air.amplification_id is not valid in compute shaders");
                }
                av.ssa = cast_sysval_to_type(nir_imm_int(&b_, 0), tid);
                break;
            case AirArgKind::AmplificationCount:
                if (entry_.stage == AirStage::Compute) {
                    return fail(NM_AIR_ERR_UNSUPPORTED_STAGE,
                                "air.amplification_count is not valid in compute shaders");
                }
                av.ssa = cast_sysval_to_type(nir_imm_int(&b_, 1), tid);
                break;
            case AirArgKind::Position:""",
    "air_to_nir.cpp AmplificationId/AmplificationCount lowering",
)

rep_once(
    air_nir_cpp,
    """        if (ptr.kind != PtrKind::DeviceBuffer) {
            return fail(NM_AIR_ERR_UNSUPPORTED_OPCODE, "atomic cmpxchg on non-device/non-threadgroup pointer");
        }
        nir_def *buf = opts_.bindless ? make_bindless_handle(stage_desc_set(), ptr.desc_slot)""",
    """        if (ptr.kind != PtrKind::DeviceBuffer) {
            return fail(NM_AIR_ERR_UNSUPPORTED_OPCODE, "atomic cmpxchg on non-device/non-threadgroup pointer");
        }
        for (auto &b : meta_.bindings) {
            if (b.kind == NM_AIR_BIND_BUFFER_DEVICE && b.desc_slot == ptr.desc_slot) {
                b.access |= NM_AIR_ACCESS_WRITE;
            }
        }
        nir_def *buf = opts_.bindless ? make_bindless_handle(stage_desc_set(), ptr.desc_slot)""",
    "air_to_nir.cpp atomic cmpxchg marks NM_AIR_ACCESS_WRITE",
)

rep_once(
    air_nir_cpp,
    """            if (contains(name, ".cmpxchg.") && args.size() >= 3 && args[1].ssa && args[2].ssa) {
                nir_def *old = nullptr;
                if (!lower_atomic_cmpxchg(ptr, args[1].ssa, args[2].ssa, is_local, old)) return false;
                out.ssa = old;
                return true;
            }""",
    """            if (contains(name, ".cmpxchg.") && args.size() >= 3 && args[2].ssa) {
                if (args[1].ssa) {
                    nir_def *old = nullptr;
                    if (!lower_atomic_cmpxchg(ptr, args[1].ssa, args[2].ssa, is_local, old)) return false;
                    out.ssa = old;
                    return true;
                }
                if (args[1].is_ptr) {
                    const uint32_t val_tid = args[2].type_id;
                    const uint32_t align = (args[2].ssa->bit_size == 64u) ? 8u : 4u;
                    AirVal exp_val;
                    if (!lower_load(args[1].ptr, val_tid, align, exp_val) || !exp_val.ssa) {
                        return fail(NM_AIR_ERR_UNSUPPORTED_INTRINSIC,
                                    name + " failed to load expected pointer");
                    }
                    nir_def *old = nullptr;
                    if (!lower_atomic_cmpxchg(ptr, exp_val.ssa, args[2].ssa, is_local, old)) return false;
                    AirVal old_val;
                    old_val.type_id = val_tid;
                    old_val.ssa = old;
                    if (!lower_store(args[1].ptr, old_val, align)) return false;
                    const bool ret_i1 = (inst.type_id < cur_mod_->types.size() &&
                                         cur_mod_->types[inst.type_id].kind == TypeKind::Integer &&
                                         cur_mod_->types[inst.type_id].bit_width == 1u);
                    out.ssa = ret_i1 ? nir_ieq(&b_, old, exp_val.ssa) : old;
                    return true;
                }
            }""",
    "air_to_nir.cpp atomic cmpxchg.weak pointer form",
)

rep_once(
    air_nir_cpp,
    """                            case PtrKind::ArgumentBuffer: {
                                if (nir_def *va = materialize_buffer_va(p)) {
                                    return nir_ieq_imm(&b_, va, 0);
                                }
                                return nullptr;
                            }""",
    """                            case PtrKind::ArgumentBuffer: {
                                if (nir_def *va = materialize_buffer_va(p)) {
                                    return nir_ieq_imm(&b_, va, 0);
                                }
                                if (p.kind == PtrKind::DeviceBuffer) {
                                    if (opts_.bindless) meta_.uses_bindless = true;
                                    nir_def *buf = opts_.bindless
                                                       ? make_bindless_handle(stage_desc_set(), p.desc_slot)
                                                       : nir_imm_int(&b_, static_cast<int>(p.metal_index));
                                    struct _nir_get_ssbo_size_indices sidx{};
                                    nir_def *sz = _nir_build_get_ssbo_size(&b_, 32, buf, sidx);
                                    return nir_ieq_imm(&b_, sz, 0);
                                }
                                return nullptr;
                            }""",
    "air_to_nir.cpp graphics DeviceBuffer null check via get_ssbo_size",
)

rep_once(
    air_cabi_cpp,
    """constexpr const char *kRevisionAliasRtPre =
    "air-to-nir-v33-a750r3-up66-aliasrt-preimm+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";
constexpr const char *kRevisionNoAliasRtPre =
    "air-to-nir-v33-a750r3-up66-noaliasrt-preimm+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";
constexpr const char *kRevisionAliasRtNoPre =
    "air-to-nir-v33-a750r3-up66-aliasrt-nopreimm+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";
constexpr const char *kRevisionNoAliasRtNoPre =
    "air-to-nir-v33-a750r3-up66-noaliasrt-nopreimm+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";""",
    """constexpr const char *kRevisionAliasRtPre =
    "air-to-nir-v33s31-a750r3-up81-aliasrt-preimm-t2clamp+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";
constexpr const char *kRevisionNoAliasRtPre =
    "air-to-nir-v33s31-a750r3-up81-noaliasrt-preimm-t2clamp+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";
constexpr const char *kRevisionAliasRtNoPre =
    "air-to-nir-v33s31-a750r3-up81-aliasrt-nopreimm-t2clamp+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";
constexpr const char *kRevisionNoAliasRtNoPre =
    "air-to-nir-v33s31-a750r3-up81-noaliasrt-nopreimm-t2clamp+mesa-85fda3b36405bcaea8bffc64aa4f2651dc90770d";""",
    "air_to_nir_cabi.cpp bump kRevision* for W51-S31 Tier-2 clamp",
)

rep_once(
    air_cabi_cpp,
    """    auto *arr = static_cast<NmAirFunctionDesc *>(
        std::calloc(arc.functions.size(), sizeof(NmAirFunctionDesc)));
    if (!arr) return NM_AIR_ERR_OUT_OF_MEMORY;

    for (size_t i = 0; i < arc.functions.size(); ++i) {
        const auto &f = arc.functions[i];
        std::snprintf(arr[i].name, sizeof(arr[i].name), "%s", f.name.c_str());""",
    """    if (arc.functions.size() > SIZE_MAX / sizeof(NmAirFunctionDesc)) {
        return NM_AIR_ERR_OUT_OF_MEMORY;
    }
    const size_t arr_bytes = arc.functions.size() * sizeof(NmAirFunctionDesc);
    size_t str_bytes = 0;
    for (const auto &f : arc.functions) {
        if (f.name.size() >= SIZE_MAX - str_bytes) {
            return NM_AIR_ERR_OUT_OF_MEMORY;
        }
        str_bytes += f.name.size() + 1u;
    }
    if (str_bytes > SIZE_MAX - arr_bytes) {
        return NM_AIR_ERR_OUT_OF_MEMORY;
    }
    auto *raw = static_cast<uint8_t *>(std::calloc(1u, arr_bytes + str_bytes));
    if (!raw) return NM_AIR_ERR_OUT_OF_MEMORY;

    auto *arr = reinterpret_cast<NmAirFunctionDesc *>(raw);
    char *str_dst = reinterpret_cast<char *>(raw + arr_bytes);
    for (size_t i = 0; i < arc.functions.size(); ++i) {
        const auto &f = arc.functions[i];
        std::memcpy(str_dst, f.name.data(), f.name.size());
        str_dst[f.name.size()] = '\\0';
        arr[i].name = str_dst;
        str_dst += f.name.size() + 1u;""",
    "air_to_nir_cabi.cpp variable-length >255B MTLB function names",
)

# ===========================================================================
# PART B: pm4-a740 (PR #81 with A830/Gen8 hardware correctness)
# ===========================================================================

rep_once(
    desc_h,
    """/* Pack a 16B A740 sampler descriptor into a 64B bindless slot (words 4..15 zeroed). */""",
    """/* Pack a 64B A740/A830 safe null texture descriptor (FMT6_8_8_8_8_UNORM + TILE6_LINEAR +
 * A6XX_TEX_BUFFER + SWIZ_ZERO x4 + WIDTH=0/HEIGHT=0/BASE=0, matching Mesa Turnip
 * null_descriptor) so unbound/nil Tier-2 slots never expose FMT6_NONE (0) to TPL1. */
NmEmitStatus nm_a740_pack_null_texture_descriptor(uint32_t out_dwords[16]);

/* Pack a 16B A740 sampler descriptor into a 64B bindless slot (words 4..15 zeroed). */""",
    "descriptors_a740.h declare nm_a740_pack_null_texture_descriptor",
)

rep_once(
    desc_cpp,
    """NmEmitStatus nm_a740_pack_sampler_descriptor(const NmA740SamplerDescParams *params,""",
    """NmEmitStatus nm_a740_pack_null_texture_descriptor(uint32_t out_dwords[16]) {
    if (!out_dwords) {
        return NM_EMIT_ERR_INVALID_ARGUMENT;
    }
    std::memset(out_dwords, 0, NM_A740_BINDLESS_DESC_BYTES);
    if (is_a830_desc_mode()) {
        // W51-S31 A830/Gen8 safe null texture descriptor (A8XX_TEX_MEMOBJ layout):
        // FMT6_8_8_8_8_UNORM + TILE6_LINEAR + A6XX_TEX_BUFFER + SWIZ_ZERO x4,
        // BASE=0, WIDTH=0, HEIGHT=0 so TPL1 returns (0,0,0,0) with zero memory fetch.
        const auto z = map_a6xx_swiz_to_a8xx(A6XX_TEX_ZERO);
        out_dwords[0] = A8XX_TEX_MEMOBJ_0_BASE_LO(0u);
        out_dwords[1] =
            A8XX_TEX_MEMOBJ_1_TYPE(A6XX_TEX_BUFFER) |
            A8XX_TEX_MEMOBJ_1_STRUCTSIZETEXELS(1);
        out_dwords[2] = A8XX_TEX_MEMOBJ_2_SAMPLES(MSAA_ONE);
        out_dwords[3] =
            A8XX_TEX_MEMOBJ_3_FMT(FMT6_8_8_8_8_UNORM) |
            A8XX_TEX_MEMOBJ_3_SWAP(WZYX) |
            A8XX_TEX_MEMOBJ_3_SWIZ_X(z) |
            A8XX_TEX_MEMOBJ_3_SWIZ_Y(z) |
            A8XX_TEX_MEMOBJ_3_SWIZ_Z(z) |
            A8XX_TEX_MEMOBJ_3_SWIZ_W(z);
        out_dwords[4] = A8XX_TEX_MEMOBJ_4_TILE_MODE(TILE6_LINEAR);
    } else {
        out_dwords[0] =
            A6XX_TEX_MEMOBJ_0_TILE_MODE(TILE6_LINEAR) |
            A6XX_TEX_MEMOBJ_0_SWAP(WZYX) |
            A6XX_TEX_MEMOBJ_0_FMT(FMT6_8_8_8_8_UNORM) |
            A6XX_TEX_MEMOBJ_0_MIPLVLS(0) |
            A6XX_TEX_MEMOBJ_0_SWIZ_X(A6XX_TEX_ZERO) |
            A6XX_TEX_MEMOBJ_0_SWIZ_Y(A6XX_TEX_ZERO) |
            A6XX_TEX_MEMOBJ_0_SWIZ_Z(A6XX_TEX_ZERO) |
            A6XX_TEX_MEMOBJ_0_SWIZ_W(A6XX_TEX_ZERO);
        out_dwords[2] = A6XX_TEX_MEMOBJ_2_TYPE(A6XX_TEX_BUFFER);
    }
    return NM_EMIT_OK;
}

NmEmitStatus nm_a740_pack_sampler_descriptor(const NmA740SamplerDescParams *params,""",
    "descriptors_a740.cpp A830-aware nm_a740_pack_null_texture_descriptor",
)

rep_once(
    ibw_h,
    """    void set_compute_state(const PersistentComputeState &state);
    void set_compute_bindless(uint32_t slot, uint64_t va, const NmResourceToken &token);""",
    """    void set_compute_state(const PersistentComputeState &state);
    void set_compute_bindless(uint32_t slot, uint64_t va, const NmResourceToken &token);
    void set_graphics_bindless(uint32_t slot, uint64_t va, const NmResourceToken &token);""",
    "ib_writer.hpp declare set_graphics_bindless",
)

rep_once(
    ibw_h,
    """    PersistentComputeState compute_state_{};
    TokenIndex seg_bo_index_{}; // over batch_.bo_refs of the open segment""",
    """    PersistentComputeState compute_state_{};
    uint64_t gfx_bindless_va_[8] = {};
    NmResourceToken gfx_bindless_tokens_[8] = {};
    TokenIndex seg_bo_index_{}; // over batch_.bo_refs of the open segment""",
    "ib_writer.hpp gfx_bindless_va_/tokens_ members",
)

rep_once(
    ibw_cpp,
    """            if (restored_any_bl) { // W51S14u
                st = is_a830()
                    ? emit_reg32_raw([]{ fd_reg_pair r{}; r.reg = 0xa9c0u; r.value = 1u; return r; }())
                    : emit_reg32(SP_UPDATE_CNTL(A7XX, .cs_bindless = 0xFFu));
                if (st != NM_EMIT_OK) return st;
            }
        }
    }
    return NM_EMIT_OK;""",
    """            if (restored_any_bl) { // W51S14u
                st = is_a830()
                    ? emit_reg32_raw([]{ fd_reg_pair r{}; r.reg = 0xa9c0u; r.value = 1u; return r; }())
                    : emit_reg32(SP_UPDATE_CNTL(A7XX, .cs_bindless = 0xFFu));
                if (st != NM_EMIT_OK) return st;
            }
        }
        bool restored_gfx_bl = false;
        for (uint32_t s = 0; s < 8u; ++s) {
            if (gfx_bindless_va_[s] != 0ULL) {
                if (gfx_bindless_tokens_[s].id != 0ULL) {
                    st = add_bo_ref(gfx_bindless_tokens_[s]);
                    if (st != NM_EMIT_OK) return st;
                }
                const auto bl_desc = __SP_GFX_BINDLESS_BASE_DESCRIPTOR<A7XX>(
                    s, {
                           .desc_size = BINDLESS_DESCRIPTOR_64B,
                           .qword = gfx_bindless_va_[s],
                       });
                st = emit_reg64(bl_desc, 0);
                if (st != NM_EMIT_OK) return st;
                restored_gfx_bl = true;
            }
        }
        if (restored_gfx_bl) {
            batch_.segments.back().flags |= NM_IB_SEG_REQUIRES_STATE_RESTORE;
            st = is_a830()
                ? emit_reg32_raw([]{ fd_reg_pair r{}; r.reg = 0xab08u; r.value = 1u; return r; }())
                : emit_reg32(SP_UPDATE_CNTL(A7XX, .gfx_bindless = 0xFFu));
            if (st != NM_EMIT_OK) return st;
        }
    }
    return NM_EMIT_OK;""",
    "ib_writer.cpp open_segment(true) A830-safe gfx bindless restore",
)

rep_once(
    ibw_cpp,
    """void IbWriter::set_compute_bindless(uint32_t slot, uint64_t va, const NmResourceToken &token) {
    if (slot < 8u) {
        compute_state_.bindless_va[slot] = va;
        compute_state_.bindless_tokens[slot] = token;
    }
}""",
    """void IbWriter::set_compute_bindless(uint32_t slot, uint64_t va, const NmResourceToken &token) {
    if (slot < 8u) {
        compute_state_.bindless_va[slot] = va;
        compute_state_.bindless_tokens[slot] = token;
    }
}

void IbWriter::set_graphics_bindless(uint32_t slot, uint64_t va, const NmResourceToken &token) {
    if (slot < 8u) {
        gfx_bindless_va_[slot] = va;
        gfx_bindless_tokens_[slot] = token;
    }
}""",
    "ib_writer.cpp implement set_graphics_bindless",
)

rep_once(
    emit_cpp,
    """        bool last_bl_valid[8]{};
        uint64_t last_bl_va[8]{};
        bool gfx_bindless_dirty = false;""",
    """        bool last_bl_valid[8]{};
        uint64_t last_bl_va[8]{};
        uint32_t last_bl_seg = 0u;
        bool gfx_bindless_dirty = false;""",
    "emitter.cpp pstate.last_bl_seg",
)

rep_once(
    emit_cpp,
    """            case NM_CMD_SET_GRAPHICS_BINDLESS: {
                if (!dst_writer.in_pass()) return NM_EMIT_ERR_INVALID_ARGUMENT;
                const uint32_t slot = static_cast<uint32_t>(c.inline_args[0]);
                const uint64_t bl_va = c.inline_args[1];
                if (pstate.binning_only && slot == 1u) return NM_EMIT_OK;
                if (slot < 8u && pstate.last_bl_valid[slot] && pstate.last_bl_va[slot] == bl_va) {
                    if (!record_only) {
                        rs = attach_refs_for(idx);
                        if (rs != NM_EMIT_OK) return rs;
                    }
                    return NM_EMIT_OK;
                }
                if (!record_only) {
                    rs = dst_writer.ensure_budget(8, n_new_bo, n_rel, NM_IB_SEG_CONTAINS_RENDER_PASS);
                    if (rs != NM_EMIT_OK) return rs;
                    rs = attach_refs_for(idx);
                    if (rs != NM_EMIT_OK) return rs;
                }
                // Defer SP_UPDATE_CNTL until the next draw so VS+FS bindless slot updates coalesce into 1 write.
                rs = emit_graphics_bindless(dst_writer, slot, bl_va, false);
                if (rs == NM_EMIT_OK && slot < 8u) {
                    pstate.last_bl_valid[slot] = true;
                    pstate.last_bl_va[slot] = bl_va;
                    pstate.gfx_bindless_dirty = true;
                }
                return rs;
            }""",
    """            case NM_CMD_SET_GRAPHICS_BINDLESS: {
                if (!dst_writer.in_pass()) return NM_EMIT_ERR_INVALID_ARGUMENT;
                const uint32_t slot = static_cast<uint32_t>(c.inline_args[0]);
                const uint64_t bl_va = c.inline_args[1];
                if (pstate.binning_only && slot == 1u) return NM_EMIT_OK;
                if (!record_only && pstate.last_bl_seg != dst_writer.segment_count()) {
                    for (uint32_t s = 0; s < 8u; ++s) {
                        pstate.last_bl_valid[s] = false;
                    }
                    pstate.gfx_bindless_dirty = false;
                    pstate.last_bl_seg = dst_writer.segment_count();
                }
                if (slot < 8u && pstate.last_bl_valid[slot] && pstate.last_bl_va[slot] == bl_va) {
                    if (!record_only) {
                        rs = attach_refs_for(idx);
                        if (rs != NM_EMIT_OK) return rs;
                    }
                    return NM_EMIT_OK;
                }
                if (!record_only) {
                    rs = dst_writer.ensure_budget(8, n_new_bo, n_rel, NM_IB_SEG_CONTAINS_RENDER_PASS);
                    if (rs != NM_EMIT_OK) return rs;
                    if (pstate.last_bl_seg != dst_writer.segment_count()) {
                        for (uint32_t s = 0; s < 8u; ++s) {
                            pstate.last_bl_valid[s] = false;
                        }
                        pstate.gfx_bindless_dirty = false;
                        pstate.last_bl_seg = dst_writer.segment_count();
                    }
                    rs = attach_refs_for(idx);
                    if (rs != NM_EMIT_OK) return rs;
                }
                // Defer SP_UPDATE_CNTL until the next draw so VS+FS bindless slot updates coalesce into 1 write.
                rs = emit_graphics_bindless(dst_writer, slot, bl_va, false);
                if (rs == NM_EMIT_OK && slot < 8u) {
                    pstate.last_bl_valid[slot] = true;
                    pstate.last_bl_va[slot] = bl_va;
                    pstate.gfx_bindless_dirty = true;
                    if (!pstate.binning_only) {
                        writer.set_graphics_bindless(slot, bl_va, find_token_for_va(idx, bl_va));
                    }
                }
                return rs;
            }""",
    "emitter.cpp invalidate last_bl_valid on IB split + track set_graphics_bindless",
)

rep_once(
    gmem_cpp,
    """    const auto gras_sc = GRAS_SC_CNTL(
        A7XX,
        .single_prim_mode = raster_order_feedback ? FLUSH_PER_OVERLAP_AND_OVERWRITE : NO_FLUSH,""",
    """    const auto fb_prim_mode =
        (writer.is_a750() || writer.is_a830()) ? FLUSH_PER_OVERLAP_AND_OVERWRITE : FLUSH_PER_OVERLAP;
    const auto gras_sc = GRAS_SC_CNTL(
        A7XX,
        .single_prim_mode = raster_order_feedback ? fb_prim_mode : NO_FLUSH,""",
    "gmem_a740.cpp GRAS_SC_CNTL single_prim_mode (A750/A830-safe)",
)

rep_once(
    sys_cpp,
    """        : GRAS_SC_CNTL(
              A7XX,
              .single_prim_mode = raster_order_feedback ? FLUSH_PER_OVERLAP_AND_OVERWRITE : NO_FLUSH,""",
    """        : GRAS_SC_CNTL(
              A7XX,
              .single_prim_mode = raster_order_feedback
                  ? (writer.is_a750() ? FLUSH_PER_OVERLAP_AND_OVERWRITE : FLUSH_PER_OVERLAP)
                  : NO_FLUSH,""",
    "sysmem_3d.cpp A7XX GRAS_SC_CNTL single_prim_mode (A830 branch preserved)",
)

# ===========================================================================
# PART C: NativeAdrenoMetalV2.mm (PR #80 + PR #81 + caihong b8519d5 + G1-02a)
# ===========================================================================

# C1. PR #81: 60s fence wait timeout
rep_once(
    mm,
    "static constexpr uint64_t kNMV2FenceWaitTimeoutNs = 30000000000ULL;",
    "static constexpr uint64_t kNMV2FenceWaitTimeoutNs = 60000000000ULL;",
    "MM kNMV2FenceWaitTimeoutNs 30s -> 60s",
)

# C2. PR #81: Tier-2 tex/sampler heap init, retire drain, and immediate free use legal null descriptors
rep_once(
    mm,
    """        memset(_tier2TexHeap.cpu_ptr, 0, (size_t)texBytes);
        _tier2TexNextSlot = 1u;""",
    """        uint32_t nullTex[16]{};
        (void)nm_a740_pack_null_texture_descriptor(nullTex);
        uint8_t *texBase = (uint8_t *)_tier2TexHeap.cpu_ptr;
        for (uint32_t s = 0u; s < kTier2MaxTexSlots; ++s) {
            memcpy(texBase + (uint64_t)s * 64ULL, nullTex, 64u);
        }
        _tier2TexNextSlot = 1u;""",
    "MM Tier-2 tex heap init with legal A740/A830 null descriptor",
)

rep_once(
    mm,
    """        memset(_tier2SmpHeap.cpu_ptr, 0, (size_t)smpBytes);
        _tier2SmpNextSlot = 1u;""",
    """        uint32_t nullSmp[16]{};
        const NmA740SamplerDescParams nullSmpParams{};
        (void)nm_a740_pack_sampler_descriptor(&nullSmpParams, nullSmp);
        uint8_t *smpBase = (uint8_t *)_tier2SmpHeap.cpu_ptr;
        for (uint32_t s = 0u; s < kTier2MaxSmpSlots; ++s) {
            memcpy(smpBase + (uint64_t)s * 64ULL, nullSmp, 64u);
        }
        _tier2SmpNextSlot = 1u;""",
    "MM Tier-2 sampler heap init with legal null descriptor",
)

rep_once(
    mm,
    """    while (!_tier2TexRetireQueue.empty() && _tier2TexRetireQueue.front().first <= completed) {
        const uint32_t s = _tier2TexRetireQueue.front().second;
        _tier2TexRetireQueue.pop_front();
        if (_tier2TexHeap.token_id != 0 && _tier2TexHeap.cpu_ptr && s > 0u && s < 65536u) {
            memset((uint8_t *)_tier2TexHeap.cpu_ptr + (uint64_t)s * 64ULL, 0, 64u);
            _tier2TexFreeSlots.push_back(s);
        }
    }
    while (!_tier2SmpRetireQueue.empty() && _tier2SmpRetireQueue.front().first <= completed) {
        const uint32_t s = _tier2SmpRetireQueue.front().second;
        _tier2SmpRetireQueue.pop_front();
        if (_tier2SmpHeap.token_id != 0 && _tier2SmpHeap.cpu_ptr && s > 0u && s < 4096u) {
            memset((uint8_t *)_tier2SmpHeap.cpu_ptr + (uint64_t)s * 64ULL, 0, 64u);
            _tier2SmpFreeSlots.push_back(s);
        }
    }""",
    """    BOOL texZeroed = NO;
    uint32_t nullTex[16]{};
    if (!_tier2TexRetireQueue.empty()) {
        (void)nm_a740_pack_null_texture_descriptor(nullTex);
    }
    while (!_tier2TexRetireQueue.empty() && _tier2TexRetireQueue.front().first <= completed) {
        const uint32_t s = _tier2TexRetireQueue.front().second;
        _tier2TexRetireQueue.pop_front();
        if (_tier2TexHeap.token_id != 0 && _tier2TexHeap.cpu_ptr && s > 0u && s < 65536u) {
            memcpy((uint8_t *)_tier2TexHeap.cpu_ptr + (uint64_t)s * 64ULL, nullTex, 64u);
            texZeroed = YES;
            _tier2TexFreeSlots.push_back(s);
        }
    }
    if (texZeroed) {
        nm_v2_resource_mark_cpu_written(_dev, _tier2TexHeap.token_id, _tier2TexHeap.token_generation,
                                        _tier2TexHeap.token_kind, _tier2TexHeap.token_flags);
    }
    BOOL smpZeroed = NO;
    uint32_t nullSmp[16]{};
    if (!_tier2SmpRetireQueue.empty()) {
        const NmA740SamplerDescParams nullSmpParams{};
        (void)nm_a740_pack_sampler_descriptor(&nullSmpParams, nullSmp);
    }
    while (!_tier2SmpRetireQueue.empty() && _tier2SmpRetireQueue.front().first <= completed) {
        const uint32_t s = _tier2SmpRetireQueue.front().second;
        _tier2SmpRetireQueue.pop_front();
        if (_tier2SmpHeap.token_id != 0 && _tier2SmpHeap.cpu_ptr && s > 0u && s < 4096u) {
            memcpy((uint8_t *)_tier2SmpHeap.cpu_ptr + (uint64_t)s * 64ULL, nullSmp, 64u);
            smpZeroed = YES;
            _tier2SmpFreeSlots.push_back(s);
        }
    }
    if (smpZeroed) {
        nm_v2_resource_mark_cpu_written(_dev, _tier2SmpHeap.token_id, _tier2SmpHeap.token_generation,
                                        _tier2SmpHeap.token_kind, _tier2SmpHeap.token_flags);
    }""",
    "MM Tier-2 retire drain writes legal null descriptors + cache flush",
)

rep_once(
    mm,
    """            } else {
                memset((uint8_t *)_tier2TexHeap.cpu_ptr + (uint64_t)slot * 64ULL, 0, 64u);
                _tier2TexFreeSlots.push_back(slot);
            }""",
    """            } else {
                uint32_t nullTex[16]{};
                (void)nm_a740_pack_null_texture_descriptor(nullTex);
                memcpy((uint8_t *)_tier2TexHeap.cpu_ptr + (uint64_t)slot * 64ULL, nullTex, 64u);
                nm_v2_resource_mark_cpu_written(_dev, _tier2TexHeap.token_id, _tier2TexHeap.token_generation,
                                                _tier2TexHeap.token_kind, _tier2TexHeap.token_flags);
                _tier2TexFreeSlots.push_back(slot);
            }""",
    "MM _freeTier2TexSlot writes legal null descriptor",
)

rep_once(
    mm,
    """            } else {
                memset((uint8_t *)_tier2SmpHeap.cpu_ptr + (uint64_t)slot * 64ULL, 0, 64u);
                _tier2SmpFreeSlots.push_back(slot);
            }""",
    """            } else {
                uint32_t nullSmp[16]{};
                const NmA740SamplerDescParams nullSmpParams{};
                (void)nm_a740_pack_sampler_descriptor(&nullSmpParams, nullSmp);
                memcpy((uint8_t *)_tier2SmpHeap.cpu_ptr + (uint64_t)slot * 64ULL, nullSmp, 64u);
                nm_v2_resource_mark_cpu_written(_dev, _tier2SmpHeap.token_id, _tier2SmpHeap.token_generation,
                                                _tier2SmpHeap.token_kind, _tier2SmpHeap.token_flags);
                _tier2SmpFreeSlots.push_back(slot);
            }""",
    "MM _freeTier2SmpSlot writes legal null descriptor",
)

# C3. PR #81: NMV2StructType isIndirectArgumentBuffer + NMV2IndirectArgumentBufferLayout + NMV2StructArgBufBuilder
rep_once(
    mm,
    """@interface NMV2StructType : MTLStructType {
@public
    NSArray<NMV2StructMember *> *_members;
}
@end
@implementation NMV2StructType
- (MTLDataType)dataType { return MTLDataTypeStruct; }
- (NSArray<MTLStructMember *> *)members { return _members ?: @[]; }""",
    """@interface NMV2StructType : MTLStructType {
@public
    NSArray<NMV2StructMember *> *_members;
    BOOL _isIndirectArgumentBuffer;
}
- (BOOL)isIndirectArgumentBuffer;
- (void)setIsIndirectArgumentBuffer:(BOOL)flag;
@end
static BOOL nm_v2_data_type_is_indirect_resource(MTLDataType dt) {
    switch ((NSUInteger)dt) {
        case MTLDataTypePointer:
        case MTLDataTypeTexture:
        case MTLDataTypeSampler:
        case 78:  // MTLDataTypeComputePipeline
        case 79:  // MTLDataTypeRenderPipeline
        case 80:  // MTLDataTypeIndirectCommandBuffer
        case 115: // MTLDataTypeVisibleFunctionTable
        case 116: // MTLDataTypeIntersectionFunctionTable
        case 117: // MTLDataTypePrimitiveAccelerationStructure
        case 118: // MTLDataTypeInstanceAccelerationStructure
        case 132: // MTLDataTypeDepthStencilState
            return YES;
        default:
            return NO;
    }
}
static BOOL nm_v2_struct_has_indirect_resource(MTLStructType *st, uint32_t depth);
static BOOL nm_v2_array_has_indirect_resource(MTLArrayType *at, uint32_t depth) {
    if (!at || depth >= 16u) return NO;
    const MTLDataType et = at.elementType;
    if (nm_v2_data_type_is_indirect_resource(et)) return YES;
    if (et == MTLDataTypeStruct) return nm_v2_struct_has_indirect_resource(at.elementStructType, depth + 1u);
    if (et == MTLDataTypeArray) return nm_v2_array_has_indirect_resource(at.elementArrayType, depth + 1u);
    return NO;
}
static BOOL nm_v2_struct_has_indirect_resource(MTLStructType *st, uint32_t depth) {
    if (!st || depth >= 16u) return NO;
    for (MTLStructMember *m in st.members) {
        const MTLDataType dt = m.dataType;
        if (nm_v2_data_type_is_indirect_resource(dt)) return YES;
        if (dt == MTLDataTypeStruct && nm_v2_struct_has_indirect_resource(m.structType, depth + 1u)) return YES;
        if (dt == MTLDataTypeArray && nm_v2_array_has_indirect_resource(m.arrayType, depth + 1u)) return YES;
    }
    return NO;
}
@implementation NMV2StructType
- (MTLDataType)dataType { return MTLDataTypeStruct; }
- (NSArray<MTLStructMember *> *)members { return _members ?: @[]; }
- (BOOL)isIndirectArgumentBuffer {
    if (_isIndirectArgumentBuffer) return YES;
    return nm_v2_struct_has_indirect_resource(self, 0u);
}
- (void)setIsIndirectArgumentBuffer:(BOOL)flag {
    _isIndirectArgumentBuffer = flag;
}""",
    "MM NMV2StructType isIndirectArgumentBuffer",
)

rep_once(
    mm,
    """struct NMV2ArgBufTable {
    std::vector<NMV2ArgBufLayoutEntry> layouts;
    std::vector<NMV2ArgBufSlotEntry> slots;
};

@interface NMV2ArgumentEncoder : NMV2Object <MTLArgumentEncoder> {""",
    """struct NMV2ArgBufTable {
    std::vector<NMV2ArgBufLayoutEntry> layouts;
    std::vector<NMV2ArgBufSlotEntry> slots;
};

@interface NMV2IndirectArgumentBufferLayout : NMV2Object {
@public
    __weak id<MTLDevice> _device;
    MTLStructType *_structType;
    std::shared_ptr<NMV2ArgBufTable> _table;
    uint32_t _layoutIndex;
    NSUInteger _encodedLength;
    NSUInteger _alignment;
    std::unordered_map<uint32_t, NMV2ArgBufSlotEntry> _slotMap;
}
+ (instancetype)_layoutWithDevice:(id<MTLDevice>)device
                            table:(std::shared_ptr<NMV2ArgBufTable>)table
                      layoutIndex:(uint32_t)layoutIndex
                       structType:(MTLStructType *)structType;
+ (instancetype)_layoutWithDevice:(id<MTLDevice>)device
                       structType:(MTLStructType *)structType
                         sizeHint:(NSUInteger)sizeHint
                        alignHint:(NSUInteger)alignHint;
@end

@interface NMV2ArgumentEncoder : NMV2Object <MTLArgumentEncoder> {""",
    "MM declare NMV2IndirectArgumentBufferLayout",
)

rep_once(
    mm,
    """+ (instancetype)_encoderWithDevice:(id<MTLDevice>)device
                       descriptors:(NSArray<MTLArgumentDescriptor *> *)arguments;
@end""",
    """+ (instancetype)_encoderWithDevice:(id<MTLDevice>)device
                       descriptors:(NSArray<MTLArgumentDescriptor *> *)arguments;
+ (instancetype)_encoderWithDevice:(id<MTLDevice>)device
                        structType:(MTLStructType *)structType
                          sizeHint:(NSUInteger)sizeHint
                         alignHint:(NSUInteger)alignHint;
@end""",
    "MM NMV2ArgumentEncoder _encoderWithDevice:structType: decl",
)

rep_once(
    mm,
    """    const size_t nameLen = strnlen(nameUtf8, 4096u);
    if (nameLen == 0u || nameLen >= 4096u) return nil;""",
    """    const size_t nameLen = strnlen(nameUtf8, 65535u);
    if (nameLen == 0u || nameLen >= 65535u) return nil;""",
    "MM nm_v2_wrap_air_bitcode_as_mtlb nameLen 4096 -> 65535",
)

# C4. caihong b8519d5 + PR #81: <32K px heap RT TILE6_3 + compute-only heap default TILE6_3
rep_once(
    mm,
    """    static const BOOL sDisableHeapCsOnlyUbwc = []() {
        const char *e = getenv("NATIVE_METAL_DISABLE_HEAP_CS_ONLY_UBWC");
        return (e && e[0] != '\\0' && e[0] != '0') ? YES : NO;
    }();""",
    """    const BOOL allowHeapCsOnlyUbwc = []() {
        const char *e = getenv("NATIVE_METAL_DISABLE_HEAP_CS_ONLY_UBWC");
        return (e && e[0] == '0' && e[1] == '\\0') ? YES : NO;
    }();""",
    "MM PR #81 compute-only MTLHeap defaults to TILE6_3",
)

rep_once(
    mm,
    """    const BOOL wantUbwc =
        !sDisableHeapUbwc &&
        !sNmV2IsA830Chip.load(std::memory_order_relaxed) &&
        ((isRt && (!isStorage || !sDisableHeapStorageUbwc)) ||
         (!isRt && isStorage && !sDisableHeapCsOnlyUbwc));""",
    """    const BOOL isSmallHeapRt =
        ((uint64_t)desc.width * (uint64_t)desc.height) < 32768ULL;
    const BOOL wantUbwc =
        !sDisableHeapUbwc && !isSmallHeapRt &&
        !sNmV2IsA830Chip.load(std::memory_order_relaxed) &&
        ((isRt && (!isStorage || !sDisableHeapStorageUbwc)) ||
         (!isRt && isStorage && allowHeapCsOnlyUbwc));""",
    "MM caihong b8519d5 <32K px heap RT TILE6_3 + PR #81 allowHeapCsOnlyUbwc",
)

# C5. PR #81: reflection marks _isIndirectArgumentBuffer
rep_once(
    mm,
    """                if ([elem isKindOfClass:[NMV2StructType class]]) pt->_elementStructType = elem;
                else if ([elem isKindOfClass:[NMV2ArrayType class]]) pt->_elementArrayType = elem;""",
    """                if ([elem isKindOfClass:[NMV2StructType class]]) {
                    pt->_elementStructType = elem;
                    if (pt->_elementIsArgumentBuffer) {
                        pt->_elementStructType->_isIndirectArgumentBuffer = YES;
                    }
                } else if ([elem isKindOfClass:[NMV2ArrayType class]]) {
                    pt->_elementArrayType = elem;
                }""",
    "MM reflection marks NMV2StructType _isIndirectArgumentBuffer",
)

# C6. PR #81: NMV2StructArgBufBuilder + NMV2IndirectArgumentBufferLayout impl
rep_once(
    mm,
    """@implementation NMV2ArgumentEncoder
+ (const char *)nmV2ReferenceIOGPUClassName { return "_MTLArgumentEncoder"; }""",
    """static uint64_t nm_v2_packed_vec3_bytes(MTLDataType dt, uint64_t &outScalarAlign) {
    switch ((NSUInteger)dt) {
        case MTLDataTypeChar3:
        case MTLDataTypeUChar3:
        case MTLDataTypeBool3:
            outScalarAlign = 1ULL;
            return 3ULL;
        case MTLDataTypeShort3:
        case MTLDataTypeUShort3:
        case MTLDataTypeHalf3:
        case 123: // BFloat3
            outScalarAlign = 2ULL;
            return 6ULL;
        case MTLDataTypeInt3:
        case MTLDataTypeUInt3:
        case MTLDataTypeFloat3:
            outScalarAlign = 4ULL;
            return 12ULL;
        case 105: // Long3
        case 109: // ULong3
            outScalarAlign = 8ULL;
            return 24ULL;
        default:
            outScalarAlign = 1ULL;
            return 0ULL;
    }
}

struct NMV2StructArgBufBuilder {
    std::shared_ptr<NMV2ArgBufTable> table;
    std::unordered_set<const void *> activeStructs;

    bool flattenArray(MTLArrayType *at,
                      uint64_t baseOff,
                      uint64_t baseArgIdx,
                      uint64_t structSizeHint,
                      uint32_t depth,
                      std::vector<NMV2ArgBufSlotEntry> &outSlots,
                      uint64_t &outMaxEnd,
                      uint64_t &outMaxAlign,
                      uint64_t &outIdSpan) {
        if (!at || depth >= 16u) return false;
        const uint64_t arrLen = (uint64_t)at.arrayLength;
        const MTLDataType et = at.elementType;
        uint64_t stride = (uint64_t)at.stride;
        uint64_t argIdxStride = (uint64_t)at.argumentIndexStride;

        if (et == MTLDataTypeStruct) {
            MTLStructType *est = at.elementStructType;
            if (!est) return false;
            std::vector<NMV2ArgBufSlotEntry> elemSlots;
            uint64_t elemMaxEnd = 0ULL, elemMaxAlign = 1ULL, elemIdSpan = 0ULL;
            if (!flattenStruct(est, 0ULL, 0ULL, stride, depth + 1u, elemSlots, elemMaxEnd, elemMaxAlign, elemIdSpan)) {
                return false;
            }
            if (elemMaxAlign > outMaxAlign) outMaxAlign = elemMaxAlign;
            if (stride == 0ULL) {
                const uint64_t mask = elemMaxAlign - 1ULL;
                if (elemMaxEnd > UINT32_MAX - mask) return false;
                stride = (elemMaxEnd + mask) & ~mask;
            }
            if (argIdxStride == 0ULL) {
                argIdxStride = (elemIdSpan > 0ULL) ? elemIdSpan : 1ULL;
            }
            if (stride > 0ULL && arrLen > (UINT32_MAX - baseOff) / stride) return false;
            if (baseOff + arrLen * stride > outMaxEnd) outMaxEnd = baseOff + arrLen * stride;
            for (uint64_t k = 0ULL; k < arrLen; ++k) {
                const uint64_t eOff = baseOff + k * stride;
                const uint64_t eIdx = baseArgIdx + k * argIdxStride;
                if (eOff > UINT32_MAX || eIdx > UINT32_MAX) return false;
                for (const auto &es : elemSlots) {
                    if (eOff > UINT32_MAX - es.byte_offset || eIdx > UINT32_MAX - es.argument_index) return false;
                    NMV2ArgBufSlotEntry s = es;
                    s.byte_offset = (uint32_t)(eOff + es.byte_offset);
                    s.argument_index = (uint32_t)(eIdx + es.argument_index);
                    outSlots.push_back(s);
                    const uint64_t endIdx = (uint64_t)s.argument_index + 1ULL;
                    if (endIdx > outIdSpan) outIdSpan = endIdx;
                }
            }
            return true;
        }
        if (et == MTLDataTypeArray) {
            MTLArrayType *sub = at.elementArrayType;
            if (!sub) return false;
            std::vector<NMV2ArgBufSlotEntry> elemSlots;
            uint64_t elemMaxEnd = 0ULL, elemMaxAlign = 1ULL, elemIdSpan = 0ULL;
            if (!flattenArray(sub, 0ULL, 0ULL, stride, depth + 1u, elemSlots, elemMaxEnd, elemMaxAlign, elemIdSpan)) {
                return false;
            }
            if (elemMaxAlign > outMaxAlign) outMaxAlign = elemMaxAlign;
            if (stride == 0ULL) stride = elemMaxEnd;
            if (argIdxStride == 0ULL) argIdxStride = (elemIdSpan > 0ULL) ? elemIdSpan : 1ULL;
            if (stride > 0ULL && arrLen > (UINT32_MAX - baseOff) / stride) return false;
            if (baseOff + arrLen * stride > outMaxEnd) outMaxEnd = baseOff + arrLen * stride;
            for (uint64_t k = 0ULL; k < arrLen; ++k) {
                const uint64_t eOff = baseOff + k * stride;
                const uint64_t eIdx = baseArgIdx + k * argIdxStride;
                if (eOff > UINT32_MAX || eIdx > UINT32_MAX) return false;
                for (const auto &es : elemSlots) {
                    if (eOff > UINT32_MAX - es.byte_offset || eIdx > UINT32_MAX - es.argument_index) return false;
                    NMV2ArgBufSlotEntry s = es;
                    s.byte_offset = (uint32_t)(eOff + es.byte_offset);
                    s.argument_index = (uint32_t)(eIdx + es.argument_index);
                    outSlots.push_back(s);
                    const uint64_t endIdx = (uint64_t)s.argument_index + 1ULL;
                    if (endIdx > outIdSpan) outIdSpan = endIdx;
                }
            }
            return true;
        }

        uint64_t elemSize = 0ULL, natAlign = 1ULL;
        uint32_t kind = kNMV2ArgBufConstant;
        if (!nm_v2_argdesc_type_size_align(et, elemSize, natAlign, kind)) {
            return false;
        }
        uint64_t slotSize = elemSize;
        uint64_t slotAlign = natAlign;
        uint64_t packedAlign = 1ULL;
        const uint64_t packedSz = nm_v2_packed_vec3_bytes(et, packedAlign);
        if (packedSz > 0ULL && stride >= packedSz && stride < elemSize) {
            slotSize = packedSz;
            slotAlign = packedAlign;
        }
        if (stride == 0ULL) stride = slotSize;
        if (argIdxStride == 0ULL) argIdxStride = 1ULL;
        if (slotAlign > outMaxAlign) outMaxAlign = slotAlign;

        uint32_t nestedLayout = UINT32_MAX;
        if (et == MTLDataTypePointer) {
            MTLPointerType *pt = at.elementPointerType;
            if (pt && pt.elementIsArgumentBuffer && pt.elementStructType) {
                if (!buildLayout(pt.elementStructType, pt.dataSize, pt.alignment, depth + 1u, nestedLayout)) {
                    return false;
                }
            }
        }
        if (stride > 0ULL && arrLen > (UINT32_MAX - baseOff) / stride) return false;
        const uint64_t arrayEnd = baseOff + arrLen * stride;
        if (arrayEnd > outMaxEnd) outMaxEnd = arrayEnd;
        (void)structSizeHint;
        for (uint64_t k = 0ULL; k < arrLen; ++k) {
            const uint64_t eOff = baseOff + k * stride;
            const uint64_t eIdx = baseArgIdx + k * argIdxStride;
            if (eOff > UINT32_MAX || eIdx > UINT32_MAX || slotSize > UINT32_MAX - eOff) return false;
            outSlots.push_back(NMV2ArgBufSlotEntry{
                (uint32_t)eIdx, kind, (uint32_t)eOff, (uint32_t)slotSize, nestedLayout,
            });
            if (eOff + slotSize > outMaxEnd) outMaxEnd = eOff + slotSize;
            if (eIdx + 1ULL > outIdSpan) outIdSpan = eIdx + 1ULL;
        }
        return true;
    }

    bool flattenStruct(MTLStructType *st,
                       uint64_t baseOff,
                       uint64_t baseArgIdx,
                       uint64_t structSizeHint,
                       uint32_t depth,
                       std::vector<NMV2ArgBufSlotEntry> &outSlots,
                       uint64_t &outMaxEnd,
                       uint64_t &outMaxAlign,
                       uint64_t &outIdSpan) {
        if (!st || depth >= 16u) return false;
        const void *key = (__bridge const void *)st;
        if (!activeStructs.insert(key).second) return false;
        struct ScopeGuard {
            std::unordered_set<const void *> &s;
            const void *k;
            ~ScopeGuard() { s.erase(k); }
        } guard{activeStructs, key};

        NSArray<MTLStructMember *> *members = st.members;
        const NSUInteger count = members.count;
        for (NSUInteger i = 0; i < count; ++i) {
            MTLStructMember *m = members[i];
            if (!m) continue;
            const uint64_t mOff = (uint64_t)m.offset;
            const uint64_t mIdx = (uint64_t)m.argumentIndex;
            if (mOff > UINT32_MAX - baseOff || mIdx > UINT32_MAX - baseArgIdx) return false;
            const uint64_t off = baseOff + mOff;
            const uint64_t idx = baseArgIdx + mIdx;
            const MTLDataType dt = m.dataType;

            uint64_t nextMemberOff = UINT64_MAX;
            for (NSUInteger j = i + 1; j < count; ++j) {
                MTLStructMember *nm = members[j];
                if (nm && (uint64_t)nm.offset > mOff) {
                    nextMemberOff = (uint64_t)nm.offset;
                    break;
                }
            }

            if (dt == MTLDataTypeStruct) {
                MTLStructType *child = m.structType;
                if (!child) return false;
                uint64_t childHint = 0ULL;
                if (nextMemberOff != UINT64_MAX) {
                    childHint = nextMemberOff - mOff;
                } else if (structSizeHint > mOff) {
                    childHint = structSizeHint - mOff;
                }
                if (!flattenStruct(child, off, idx, childHint, depth + 1u, outSlots, outMaxEnd, outMaxAlign, outIdSpan)) {
                    return false;
                }
            } else if (dt == MTLDataTypeArray) {
                if (!flattenArray(m.arrayType, off, idx, structSizeHint, depth + 1u, outSlots, outMaxEnd, outMaxAlign, outIdSpan)) {
                    return false;
                }
            } else {
                uint64_t elemSize = 0ULL, natAlign = 1ULL;
                uint32_t kind = kNMV2ArgBufConstant;
                if (!nm_v2_argdesc_type_size_align(dt, elemSize, natAlign, kind)) {
                    return false;
                }
                uint64_t slotSize = elemSize;
                uint64_t slotAlign = natAlign;
                uint64_t packedAlign = 1ULL;
                const uint64_t packedSz = nm_v2_packed_vec3_bytes(dt, packedAlign);
                if (packedSz > 0ULL) {
                    const uint64_t avail = (nextMemberOff != UINT64_MAX)
                        ? (nextMemberOff - mOff)
                        : ((structSizeHint > mOff) ? (structSizeHint - mOff) : UINT64_MAX);
                    if (avail >= packedSz && avail < elemSize) {
                        slotSize = packedSz;
                        slotAlign = packedAlign;
                    }
                }
                if (slotAlign > outMaxAlign) outMaxAlign = slotAlign;

                uint32_t nestedLayout = UINT32_MAX;
                if (dt == MTLDataTypePointer) {
                    MTLPointerType *pt = m.pointerType;
                    if (pt && pt.elementIsArgumentBuffer && pt.elementStructType) {
                        if (!buildLayout(pt.elementStructType, pt.dataSize, pt.alignment, depth + 1u, nestedLayout)) {
                            return false;
                        }
                    }
                }
                if (off > UINT32_MAX || idx > UINT32_MAX || slotSize > UINT32_MAX - off) return false;
                outSlots.push_back(NMV2ArgBufSlotEntry{
                    (uint32_t)idx, kind, (uint32_t)off, (uint32_t)slotSize, nestedLayout,
                });
                if (off + slotSize > outMaxEnd) outMaxEnd = off + slotSize;
                if (idx + 1ULL > outIdSpan) outIdSpan = idx + 1ULL;
            }
        }
        return true;
    }

    bool buildLayout(MTLStructType *st,
                     NSUInteger sizeHint,
                     NSUInteger alignHint,
                     uint32_t depth,
                     uint32_t &outLayoutIdx) {
        if (!st || depth >= 16u || sizeHint > UINT32_MAX || alignHint > UINT32_MAX) return false;
        const uint32_t layIdx = (uint32_t)table->layouts.size();
        table->layouts.push_back(NMV2ArgBufLayoutEntry{0u, 1u, 0u, 0u});

        std::vector<NMV2ArgBufSlotEntry> localSlots;
        uint64_t maxEnd = 0ULL, maxAlign = (alignHint > 0u) ? (uint64_t)alignHint : 1ULL, idSpan = 0ULL;
        if (!flattenStruct(st, 0ULL, 0ULL, (uint64_t)sizeHint, depth, localSlots, maxEnd, maxAlign, idSpan)) {
            return false;
        }
        if (maxAlign == 0ULL) maxAlign = 1ULL;
        if (maxAlign > UINT32_MAX) return false;
        const uint64_t alignMask = maxAlign - 1ULL;
        if (maxEnd > UINT32_MAX - alignMask) return false;
        uint64_t encodedLen = (maxEnd + alignMask) & ~alignMask;
        if ((uint64_t)sizeHint > encodedLen) encodedLen = (uint64_t)sizeHint;
        if (encodedLen > UINT32_MAX) return false;

        for (const auto &s : localSlots) {
            if ((uint64_t)s.byte_offset > encodedLen ||
                (uint64_t)s.byte_size > encodedLen - (uint64_t)s.byte_offset) {
                return false;
            }
        }

        table->layouts[layIdx].encoded_length = (uint32_t)encodedLen;
        table->layouts[layIdx].alignment = (uint32_t)maxAlign;
        table->layouts[layIdx].slot_start = (uint32_t)table->slots.size();
        table->layouts[layIdx].slot_count = (uint32_t)localSlots.size();
        table->slots.insert(table->slots.end(), localSlots.begin(), localSlots.end());
        outLayoutIdx = layIdx;
        return true;
    }
};

static std::shared_ptr<NMV2ArgBufTable> nm_v2_build_argbuf_table_from_struct(MTLStructType *structType,
                                                                             NSUInteger sizeHint,
                                                                             NSUInteger alignHint) {
    if (!structType) return nullptr;
    NMV2StructArgBufBuilder b;
    b.table = std::make_shared<NMV2ArgBufTable>();
    uint32_t rootIdx = UINT32_MAX;
    if (!b.buildLayout(structType, sizeHint, alignHint, 0u, rootIdx) ||
        rootIdx != 0u || b.table->layouts.empty()) {
        return nullptr;
    }
    return b.table;
}

@implementation NMV2IndirectArgumentBufferLayout
+ (const char *)nmV2ReferenceIOGPUClassName { return "_MTLIndirectArgumentBufferLayout"; }

+ (instancetype)_layoutWithDevice:(id<MTLDevice>)device
                            table:(std::shared_ptr<NMV2ArgBufTable>)table
                      layoutIndex:(uint32_t)layoutIndex
                       structType:(MTLStructType *)structType {
    if (!table || layoutIndex >= table->layouts.size()) return nil;
    const NMV2ArgBufLayoutEntry &lay = table->layouts[layoutIndex];
    if (lay.slot_start > table->slots.size() ||
        lay.slot_count > table->slots.size() - lay.slot_start) {
        return nil;
    }
    NMV2IndirectArgumentBufferLayout *obj = [[NMV2IndirectArgumentBufferLayout alloc] init];
    if (!obj) return nil;
    obj->_device = device;
    obj->_structType = structType;
    obj->_table = std::move(table);
    obj->_layoutIndex = layoutIndex;
    obj->_encodedLength = (NSUInteger)lay.encoded_length;
    obj->_alignment = (NSUInteger)(lay.alignment ? lay.alignment : 1u);
    obj->_slotMap.reserve(lay.slot_count);
    for (uint32_t i = 0u; i < lay.slot_count; ++i) {
        const NMV2ArgBufSlotEntry &s = obj->_table->slots[lay.slot_start + i];
        obj->_slotMap[s.argument_index] = s;
    }
    return obj;
}

+ (instancetype)_layoutWithDevice:(id<MTLDevice>)device
                       structType:(MTLStructType *)structType
                         sizeHint:(NSUInteger)sizeHint
                        alignHint:(NSUInteger)alignHint {
    auto table = nm_v2_build_argbuf_table_from_struct(structType, sizeHint, alignHint);
    if (!table) return nil;
    return [self _layoutWithDevice:device table:std::move(table) layoutIndex:0u structType:structType];
}

- (void)setStructType:(MTLStructType *)structType withDevice:(id<MTLDevice>)device {
    if (device) _device = device;
    if (!structType || structType == _structType) return;
    auto table = nm_v2_build_argbuf_table_from_struct(structType, 0u, 0u);
    if (!table || table->layouts.empty()) return;
    const NMV2ArgBufLayoutEntry &lay = table->layouts[0u];
    _structType = structType;
    _table = std::move(table);
    _layoutIndex = 0u;
    _encodedLength = (NSUInteger)lay.encoded_length;
    _alignment = (NSUInteger)(lay.alignment ? lay.alignment : 1u);
    _slotMap.clear();
    _slotMap.reserve(lay.slot_count);
    for (uint32_t i = 0u; i < lay.slot_count; ++i) {
        const NMV2ArgBufSlotEntry &s = _table->slots[lay.slot_start + i];
        _slotMap[s.argument_index] = s;
    }
}

- (id<MTLDevice>)device { return _device; }
- (NSUInteger)encodedLength { return _encodedLength; }
- (NSUInteger)alignment { return _alignment; }
- (BOOL)bufferLayoutMatchesFrontEndLayout { return YES; }
- (uint32_t)hashValue { return UINT32_MAX; }
- (uint32_t)hashOffset { return UINT32_MAX; }
- (uint32_t)hashMask { return UINT32_MAX; }
- (uint32_t)hashSignature { return UINT32_MAX; }

- (id)bufferLayoutForResourceAtIndex:(NSUInteger)resourceIndex {
    if (!_table || resourceIndex > UINT32_MAX) return nil;
    auto it = _slotMap.find((uint32_t)resourceIndex);
    if (it == _slotMap.end()) return nil;
    const NMV2ArgBufSlotEntry &s = it->second;
    if (s.nested_layout == UINT32_MAX || s.nested_layout >= _table->layouts.size()) return nil;
    return [NMV2IndirectArgumentBufferLayout _layoutWithDevice:_device
                                                         table:_table
                                                   layoutIndex:s.nested_layout
                                                    structType:nil];
}

- (NSUInteger)constantOffsetAtIndex:(NSUInteger)index {
    if (index > UINT32_MAX) return NSNotFound;
    auto it = _slotMap.find((uint32_t)index);
    if (it == _slotMap.end()) return NSNotFound;
    if (it->second.kind != kNMV2ArgBufConstant) return NSNotFound;
    return (NSUInteger)it->second.byte_offset;
}

- (uint64_t)_readHandleAtIndex:(NSUInteger)index
                  expectedKind:(uint32_t)kind
                      inBuffer:(id<MTLBuffer>)buf
                      atOffset:(NSUInteger)offset {
    if (!buf || index > UINT32_MAX) return 0ULL;
    auto it = _slotMap.find((uint32_t)index);
    if (it == _slotMap.end()) return 0ULL;
    const NMV2ArgBufSlotEntry &s = it->second;
    if (s.kind != kind || s.byte_size != 8u) return 0ULL;
    const uint8_t *base = (const uint8_t *)[buf contents];
    const NSUInteger len = [buf length];
    if (!base || offset > len || (NSUInteger)s.byte_offset > len - offset ||
        8u > len - offset - (NSUInteger)s.byte_offset) {
        return 0ULL;
    }
    uint64_t word = 0ULL;
    memcpy(&word, base + offset + s.byte_offset, sizeof(word));
    return word;
}

- (void *)virtualAddressForBufferAtIndex:(NSUInteger)index
                inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                atOffset:(NSUInteger)offset {
    return (void *)(uintptr_t)[self _readHandleAtIndex:index
                                          expectedKind:kNMV2ArgBufBuffer
                                              inBuffer:indirectArgumentBuffer
                                              atOffset:offset];
}
- (uint64_t)uniqueIdentifierForTextureAtIndex:(NSUInteger)index
                     inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                     atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufTexture inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForSamplerAtIndex:(NSUInteger)index
                     inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                     atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufSampler inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForRenderPipelineAtIndex:(NSUInteger)index
                            inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                            atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForComputePipelineAtIndex:(NSUInteger)index
                             inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                             atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForIndirectCommandBufferAtIndex:(NSUInteger)index
                                   inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                                   atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForVisibleFunctionTableAtIndex:(NSUInteger)index
                                  inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                                  atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForIntersectionFunctionTableAtIndex:(NSUInteger)index
                                       inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                                       atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForPrimitiveAccelerationStructureAtIndex:(NSUInteger)index
                                            inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                                            atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForInstanceAccelerationStructureAtIndex:(NSUInteger)index
                                           inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                                           atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
- (uint64_t)uniqueIdentifierForDepthStencilStateAtIndex:(NSUInteger)index
                               inIndirectArgumentBuffer:(id<MTLBuffer>)indirectArgumentBuffer
                                               atOffset:(NSUInteger)offset {
    return [self _readHandleAtIndex:index expectedKind:kNMV2ArgBufVft inBuffer:indirectArgumentBuffer atOffset:offset];
}
@end

@implementation NMV2ArgumentEncoder
+ (const char *)nmV2ReferenceIOGPUClassName { return "_MTLArgumentEncoder"; }""",
    "MM NMV2StructArgBufBuilder + NMV2IndirectArgumentBufferLayout impl",
)

rep_once(
    mm,
    """    return [self _encoderWithDevice:device table:std::move(table) layoutIndex:0u];
}""",
    """    return [self _encoderWithDevice:device table:std::move(table) layoutIndex:0u];
}

+ (instancetype)_encoderWithDevice:(id<MTLDevice>)device
                        structType:(MTLStructType *)structType
                          sizeHint:(NSUInteger)sizeHint
                         alignHint:(NSUInteger)alignHint {
    auto table = nm_v2_build_argbuf_table_from_struct(structType, sizeHint, alignHint);
    if (!table) return nil;
    return [self _encoderWithDevice:device table:std::move(table) layoutIndex:0u];
}""",
    "MM NMV2ArgumentEncoder _encoderWithDevice:structType: impl",
)

rep_once(
    mm,
    """- (void)setIntersectionFunctionTables:(const id<MTLIntersectionFunctionTable> __nullable [__nonnull])intersectionFunctionTables withBufferRange:(NSRange)range {
    [self setIntersectionFunctionTables:intersectionFunctionTables withRange:range];
}
@end""",
    """- (void)setIntersectionFunctionTables:(const id<MTLIntersectionFunctionTable> __nullable [__nonnull])intersectionFunctionTables withBufferRange:(NSRange)range {
    [self setIntersectionFunctionTables:intersectionFunctionTables withRange:range];
}
- (void)setDepthStencilState:(id<MTLDepthStencilState>)depthStencilState atIndex:(NSUInteger)index {
    (void)depthStencilState;
    [self _writeHandle:0ULL expectedKind:kNMV2ArgBufVft atIndex:index];
}
- (void)setDepthStencilStates:(const id<MTLDepthStencilState> __nullable [__nonnull])depthStencilStates withRange:(NSRange)range {
    for (NSUInteger i = 0; i < range.length; ++i) {
        [self setDepthStencilState:(depthStencilStates ? depthStencilStates[i] : nil) atIndex:(range.location + i)];
    }
}
@end""",
    "MM NMV2ArgumentEncoder setDepthStencilState(s)",
)

rep_once(
    mm,
    """- (id<MTLArgumentEncoder>)newArgumentEncoderWithArguments:(NSArray<MTLArgumentDescriptor *> *)arguments {
    return [NMV2ArgumentEncoder _encoderWithDevice:(id<MTLDevice>)self descriptors:arguments];
}""",
    """- (id<MTLArgumentEncoder>)newArgumentEncoderWithArguments:(NSArray<MTLArgumentDescriptor *> *)arguments {
    return [NMV2ArgumentEncoder _encoderWithDevice:(id<MTLDevice>)self descriptors:arguments];
}
- (id<MTLArgumentEncoder>)newArgumentEncoderWithBufferBinding:(id<MTLBufferBinding>)bufferBinding {
    if (!bufferBinding) return nil;
    MTLStructType *st = [bufferBinding bufferStructType];
    if (!st) return nil;
    return [NMV2ArgumentEncoder _encoderWithDevice:(id<MTLDevice>)self
                                        structType:st
                                          sizeHint:[bufferBinding bufferDataSize]
                                         alignHint:[bufferBinding bufferAlignment]];
}
- (id<MTLArgumentEncoder>)newIndirectArgumentEncoderWithLayout:(id)layout {
    if (![layout isKindOfClass:[NMV2IndirectArgumentBufferLayout class]]) return nil;
    NMV2IndirectArgumentBufferLayout *l = (NMV2IndirectArgumentBufferLayout *)layout;
    return [NMV2ArgumentEncoder _encoderWithDevice:(id<MTLDevice>)self
                                             table:l->_table
                                       layoutIndex:l->_layoutIndex];
}
- (id<MTLArgumentEncoder>)newArgumentEncoderWithLayout:(id)layout {
    return [self newIndirectArgumentEncoderWithLayout:layout];
}""",
    "MM MTLDevice newArgumentEncoderWithBufferBinding/Layout",
)

rep_once(
    mm,
    """- (id)newIndirectArgumentBufferLayoutWithStructType:(id)structType {
    (void)structType;
    return nil;
}""",
    """- (id)newIndirectArgumentBufferLayoutWithStructType:(id)structType {
    if (![structType isKindOfClass:[MTLStructType class]]) return nil;
    return [NMV2IndirectArgumentBufferLayout _layoutWithDevice:(id<MTLDevice>)self
                                                    structType:(MTLStructType *)structType
                                                      sizeHint:0u
                                                     alignHint:0u];
}""",
    "MM MTLDevice newIndirectArgumentBufferLayoutWithStructType:",
)

rep_once(
    mm,
    """    for (uint32_t i = 0; i < count; ++i) {
        NSString *fnName = [NSString stringWithUTF8String:funcs[i].name];""",
    """    for (uint32_t i = 0; i < count; ++i) {
        if (!funcs[i].name || !funcs[i].name[0]) continue;
        NSString *fnName = [NSString stringWithUTF8String:funcs[i].name];""",
    "MM funcs[i].name null/empty guard",
)

# C7. PR #80: reuse cb->_deviceState / commitSt / _deviceState
rep_once(
    mm,
    """    NMV2DeviceState *commitSt = nm_v2_state(_device);
    // #510 P2 #16: Only disable inline submit when this CB actually overlaps a live shadow root""",
    """    NMV2DeviceState *commitSt = cb->_deviceState ?: nm_v2_state(_device);
    // #510 P2 #16: Only disable inline submit when this CB actually overlaps a live shadow root""",
    "MM PR #80 commitSt = cb->_deviceState",
)

rep_once(
    mm,
    """    if (runInline) {
        NMV2DeviceState *st = nm_v2_state(_device);
        NMV2ThreadPtrScope submitScope(&tNMV2ActiveSubmitQueue, (__bridge const void *)self);""",
    """    if (runInline) {
        NMV2DeviceState *st = commitSt;
        NMV2ThreadPtrScope submitScope(&tNMV2ActiveSubmitQueue, (__bridge const void *)self);""",
    "MM PR #80 runInline reuse commitSt",
)

rep_once(
    mm,
    """    BOOL hasAnyPresent = NO;
    BOOL hasShadowedPresent = NO;
    NMV2DeviceState *st = nm_v2_state(_device);""",
    """    BOOL hasAnyPresent = NO;
    BOOL hasShadowedPresent = NO;
    NMV2DeviceState *st = _deviceState ?: nm_v2_state(_device);""",
    "MM PR #80 _executeCommitOnSubmitQueue reuse _deviceState",
)

# C8. G1-02a: Lock-free _fastSpecLut[8] + _lastEmittedComputePso
rep_once(
    mm,
    """    NSMutableDictionary<NSNumber *, id> *_tpgSpecCache;
    NMV2Lock _lock;
    BOOL _isTpgSpecialized;""",
    """    NSMutableDictionary<NSNumber *, id> *_tpgSpecCache;
    struct NMV2FastSpecEntry {
        std::atomic<uint64_t> key{0ULL};
        NMV2ComputePipelineState *__unsafe_unretained pso{nullptr};
    };
    NMV2FastSpecEntry _fastSpecLut[8];
    std::atomic<uint32_t> _fastSpecCount;
    NMV2Lock _lock;
    BOOL _isTpgSpecialized;""",
    "MM G1-02a NMV2ComputePipelineState _fastSpecLut[8] ivars",
)

rep_once(
    mm,
    """    const uint64_t keyVal = ((uint64_t)w) | ((uint64_t)h << 16) | ((uint64_t)d << 32);
    NSNumber *key = @(keyVal);
    NMV2_LOCK(self) {
        id cached = _tpgSpecCache[key];
        if (cached) {
            return [cached isKindOfClass:[NMV2ComputePipelineState class]]
                ? (NMV2ComputePipelineState *)cached
                : self;
        }
        if (_tpgSpecCache.count >= 4u) {
            return self;
        }
    }""",
    """    const uint64_t keyVal = ((uint64_t)w) | ((uint64_t)h << 16) | ((uint64_t)d << 32);
    static const bool sFastSpecLutEnabled = []() {
        const char *e = getenv("NM_V2_FAST_SPEC_LUT");
        return !(e && e[0] == '0' && e[1] == '\\0');
    }();
    if (sFastSpecLutEnabled) {
        const uint32_t lutN = _fastSpecCount.load(std::memory_order_acquire);
        for (uint32_t li = 0u; li < lutN && li < 8u; ++li) {
            if (_fastSpecLut[li].key.load(std::memory_order_acquire) == keyVal) {
                NMV2ComputePipelineState *hit = _fastSpecLut[li].pso;
                return hit ? hit : self;
            }
        }
    }
    NSNumber *key = @(keyVal);
    NMV2_LOCK(self) {
        id cached = _tpgSpecCache[key];
        if (cached) {
            return [cached isKindOfClass:[NMV2ComputePipelineState class]]
                ? (NMV2ComputePipelineState *)cached
                : self;
        }
        if (_tpgSpecCache.count >= 8u) {
            return self;
        }
    }""",
    "MM G1-02a lock-free _fastSpecLut[8] lookup",
)

rep_once(
    mm,
    """        if (result) {
            _tpgSpecCache[key] = result;
        } else {
            _tpgSpecCache[key] = [NSNull null];
        }
    }""",
    """        if (result) {
            _tpgSpecCache[key] = result;
        } else {
            _tpgSpecCache[key] = [NSNull null];
        }
        const uint32_t lutIdx = _fastSpecCount.load(std::memory_order_relaxed);
        if (lutIdx < 8u) {
            _fastSpecLut[lutIdx].pso = result;
            _fastSpecLut[lutIdx].key.store(keyVal, std::memory_order_release);
            _fastSpecCount.store(lutIdx + 1u, std::memory_order_release);
        }
    }""",
    "MM G1-02a lock-free _fastSpecLut[8] publish",
)

rep_once(
    mm,
    """    NMV2ComputePipelineState *_pipeline;
    __unsafe_unretained NMV2ComputePipelineState *_lastCsBindlessPso;""",
    """    NMV2ComputePipelineState *_pipeline;
    __unsafe_unretained NMV2ComputePipelineState *_lastEmittedComputePso;
    __unsafe_unretained NMV2ComputePipelineState *_lastCsBindlessPso;""",
    "MM G1-02a NMV2ComputeCommandEncoder _lastEmittedComputePso ivar",
)

rep_once(
    mm,
    """- (BOOL)_flushComputePipeline {
    if (!_pipeline || !_cmdBuf || !_cmdBuf->_batch) return NO;
    if (!_computePipelineDirty) return YES;""",
    """- (BOOL)_flushComputePipeline {
    if (!_pipeline || !_cmdBuf || !_cmdBuf->_batch) return NO;
    if (!_computePipelineDirty && _lastEmittedComputePso == _pipeline) return YES;""",
    "MM G1-02a _flushComputePipeline compares _lastEmittedComputePso",
)

rep_once(
    mm,
    """    _computePipelineDirty = NO;
    _cmdBuf->_hasGpuCommands = YES;
    return YES;
}""",
    """    _lastEmittedComputePso = _pipeline;
    _computePipelineDirty = NO;
    _cmdBuf->_hasGpuCommands = YES;
    return YES;
}""",
    "MM G1-02a _flushComputePipeline records _lastEmittedComputePso",
)

rep_once(
    mm,
    """        if (activePipe != nil && activePipe != origPipe) {
            swappedSpecPipe = YES;
            _pipeline = activePipe;
            _computePipelineDirty = YES;
            _csBindlessDirty = YES;
            _hasLastDpWords = NO;
            nm_v2_cb_retain_fast(_cmdBuf, activePipe);
        }
    }
    struct RestoreSpecPipe {
        NMV2ComputeCommandEncoder *enc;
        NMV2ComputePipelineState *orig;
        BOOL swapped;
        ~RestoreSpecPipe() {
            if (swapped) {
                enc->_pipeline = orig;
                enc->_computePipelineDirty = YES;
                enc->_csBindlessDirty = YES;
                enc->_hasLastDpWords = NO;
            }
        }
    } restoreSpecPipe{self, origPipe, swappedSpecPipe};""",
    """        if (activePipe != nil && activePipe != origPipe) {
            swappedSpecPipe = YES;
            _pipeline = activePipe;
            if (_lastEmittedComputePso != activePipe) {
                _computePipelineDirty = YES;
                _csBindlessDirty = YES;
                _hasLastDpWords = NO;
            }
            nm_v2_cb_retain_fast(_cmdBuf, activePipe);
        }
    }
    struct RestoreSpecPipe {
        NMV2ComputeCommandEncoder *enc;
        NMV2ComputePipelineState *orig;
        BOOL swapped;
        ~RestoreSpecPipe() {
            if (swapped) {
                enc->_pipeline = orig;
            }
        }
    } restoreSpecPipe{self, origPipe, swappedSpecPipe};""",
    "MM G1-02a avoid redundant pipeline/bindless reset across identical specialized dispatches",
)

# C9. Tag version W51-S30b -> W51-S31
mtxt = mm.read_text("utf-8")
if "W51-S31" not in mtxt:
    assert "W51-S30b" in mtxt, "Expected W51-S30b tag in NativeAdrenoMetalV2.mm"
    mm.write_text(mtxt.replace("W51-S30b", "W51-S31"), encoding="utf-8")
    print("[OK] tagged W51-S31", flush=True)

# ===========================================================================
# PART D: Rebuild all air-to-nir objs, all pm4-a740 objs, MM, link & 4K sign
# ===========================================================================

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# D1. Full rebuild of libair_to_nir_arm64.a (7 TUs)
air_obj_dir = OUT / "air_obj"
air_obj_dir.mkdir(exist_ok=True)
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
air_srcs = [
    "air_cache.cpp", "air_metadata.cpp", "air_to_nir.cpp", "air_to_nir_cabi.cpp",
    "bitcode_reader.cpp", "ir3_pipeline.cpp", "mtlb_parser.cpp",
]
for src_name in air_srcs:
    src_p = ROOT / "cpp/air-to-nir/src" / src_name
    obj_p = air_obj_dir / (src_p.stem + ".o")
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20",
        "-DHAVE_FUNC_ATTRIBUTE_PACKED=1", "-DNM_AIR_HAS_MESA=1",
        *air_incs, "-c", str(src_p), "-o", str(obj_p),
    ], check=True)
    print(f"[PASS] Compiled air-to-nir/{src_name}", flush=True)

air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists():
    air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *map(str, sorted(air_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# D2. Full rebuild of libpm4_a740_arm64.a (6 TUs)
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
pm4_incs = [
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/src"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "schema/include"),
]
pm4_srcs = [
    "descriptors_a740.cpp", "emitter.cpp", "gmem_a740.cpp",
    "ib_writer.cpp", "sysmem_3d.cpp", "ubwc_a740.cpp",
]
for src_name in pm4_srcs:
    src_p = ROOT / "cpp/pm4-a740/src" / src_name
    obj_p = pm4_obj_dir / (src_name + ".o")
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20", *pm4_incs,
        "-c", str(src_p), "-o", str(obj_p),
    ], check=True)
    print(f"[PASS] Compiled pm4-a740/{src_name}", flush=True)

pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists():
    pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *map(str, sorted(pm4_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# D3. Compile NativeAdrenoMetalV2.mm
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert rust_lib.is_file(), "Missing libnative_metal_v2_ffi.a"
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

# D4. Link + otool IOKit check + strip -x + 4K ad-hoc codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s31.bundle"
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
    "stage": "W51-S31-Goal7-5Wave-Harvest",
    "size": bundle_bin.stat().st_size,
    "sha256": sha,
    "cdhash": cdhash,
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S31_SUMMARY:", json.dumps(summary), flush=True)
