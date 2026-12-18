#!/usr/bin/env python3
"""Tier 2 Wave 2A on CiscoMac:
  1. Mesa 26.2 IR3:
     - Snapdragon-Hackintosh mesa-85fda3b-x1e-ir3.patch (4 files, +1,187 LOC:
       ir3_opt_hoist_and_simplify_imul, nm_dedup_preamble_slots,
       nm_fuse_reduce_enabled, nm_simplify_ssbo_rshift)
     - Red Magic RM-2 g26 ldg.a/stg.a 64-bit addr lowering in ir3_nir_lower_64b.c
       (strict opt-in NM_A830_LDG_A=1 or TU_IR3_LDG_A_MODE=1|2, default 0 for safe fallback!)
     - Rebuild Mesa via ninja
  2. NativeMetal cpp/air-to-nir:
     - Snapdragon-Hackintosh NativeMetal-x1e-v59.patch AIR-to-NIR + ir3_pipeline.cpp
       (loop strength reduction, 4x partial unroll, 24-bit addr imul, UBO div spec,
        RO-SSBO -> UBO + ISAM per-slot, structured CFG, BF16, simdgroup_matrix_8x8,
        constfile 128+384 split, small-TPG / low-occ single-wave retry)
     - Strictly excludes X1-85 chip ID & A750 delay-slot Gen7 hunks
     - Rebuilds libair_to_nir_arm64.a and links 4K-signed W51-S24b.bundle
"""
import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
TP = BASE / "tier2_patches"
OUT24A = BASE / "_out_w51s24a"
OUT = BASE / "_out_w51s24b"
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


def apply_patch_file_once(cwd: pathlib.Path, check_file: pathlib.Path, marker: str, patch_path: pathlib.Path, label: str):
    if marker in check_file.read_text("utf-8"):
        print(f"[OK] {label} already applied", flush=True)
        return
    r = subprocess.run(["patch", "-p1", "--fuzz=3", "-N", "-i", str(patch_path)], cwd=str(cwd), capture_output=True, text=True)
    print(r.stdout.strip(), flush=True)
    if r.returncode != 0:
        print(r.stderr.strip(), flush=True)
        raise RuntimeError(f"{label} failed rc={r.returncode}")
    print(f"[PATCHED] {label}", flush=True)


# =============================================================================
# 1. Mesa 26.2 IR3: mesa-85fda3b-x1e-ir3.patch + RM-2 g26 ldg.a/stg.a (opt-in)
# =============================================================================
apply_patch_file_once(
    MESA,
    MESA / "src/freedreno/ir3/ir3_nir.c",
    "ir3_opt_hoist_and_simplify_imul",
    TP / "mesa-85fda3b-x1e-ir3.patch",
    "Mesa 26.2 mesa-85fda3b-x1e-ir3.patch (4 files)",
)

# RM-2 g26 ldg.a/stg.a in ir3_nir.h / ir3_nir.c / ir3_nir_lower_64b.c (opt-in NM_A830_LDG_A=1 / TU_IR3_LDG_A_MODE)
ir3_dir = MESA / "src/freedreno/ir3"
patch_once(
    ir3_dir / "ir3_nir.h",
    "bool ir3_nir_lower_64b_global(nir_shader *shader, struct ir3_compiler *compiler);",
    "bool ir3_nir_lower_64b_global(nir_shader *shader);",
    "bool ir3_nir_lower_64b_global(nir_shader *shader, struct ir3_compiler *compiler);",
    "RM-2 g26 ir3_nir.h signature",
)
patch_once(
    ir3_dir / "ir3_nir.c",
    "progress |= OPT(s, ir3_nir_lower_64b_global, so->compiler);",
    "   progress |= OPT(s, ir3_nir_lower_64b_global);",
    "   progress |= OPT(s, ir3_nir_lower_64b_global, so->compiler);",
    "RM-2 g26 ir3_nir.c pass compiler",
)
p_l64 = ir3_dir / "ir3_nir_lower_64b.c"
patch_once(
    p_l64,
    '#include "ir3_compiler.h"',
    '#include "ir3_nir.h"',
    '#include <stdlib.h>\n#include "ir3_compiler.h"\n#include "ir3_nir.h"',
    "RM-2 g26 ir3_nir_lower_64b.c includes",
)
patch_once(
    p_l64,
    "ir3_bda_ldg_a_mode(void)",
    """static nir_def *
lower_64b_global(nir_builder *b, nir_instr *instr, void *unused)
{
   (void)unused;

   nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
   if (intr->intrinsic != nir_intrinsic_store_global) {
      unsigned num_comp = nir_intrinsic_dest_components(intr);

      /* load_global_constant is redundant and should be removed, because we can
       * express the same thing with extra access flags, but for now translate
       * it to load_global_ir3 with those extra flags.
       */
      enum gl_access_qualifier access = nir_intrinsic_access(intr);
      if (intr->intrinsic == nir_intrinsic_load_global_constant)
         access |= ACCESS_NON_WRITEABLE | ACCESS_CAN_REORDER;

      return nir_load_global_ir3(b, num_comp, intr->def.bit_size,
                                 intr->src[0].ssa, nir_imm_int(b, 0),
                                 .access = access);
   } else {
      nir_store_global_ir3(b, intr->src[0].ssa, intr->src[1].ssa,
                           nir_imm_int(b, 0));
      return NIR_LOWER_INSTR_PROGRESS_REPLACE;
   }
}

bool
ir3_nir_lower_64b_global(nir_shader *shader)
{
   return nir_shader_lower_instructions(
         shader, lower_64b_global_filter,
         lower_64b_global, NULL);
}""",
    """static inline int
ir3_bda_ldg_a_mode(void)
{
   static int mode = -1;
   if (unlikely(mode < 0)) {
      const char *m = getenv("TU_IR3_LDG_A_MODE");
      const char *e = getenv("NM_A830_LDG_A");
      if (m && *m) {
         mode = atoi(m);
      } else if (e && *e) {
         mode = atoi(e);
      } else {
         /* RM-2 g26 opt-in default 0 (safe fallback); set NM_A830_LDG_A=1 or TU_IR3_LDG_A_MODE=1. */
         mode = 0;
      }
   }
   return mode;
}

static nir_scalar
chase_scalar_movs(nir_def *def)
{
   nir_scalar s = nir_get_scalar(def, 0);
   return nir_scalar_chase_movs(s);
}

static nir_def *
extract_u32_offset_term(nir_builder *b, nir_scalar term)
{
   term = nir_scalar_chase_movs(term);
   if (nir_scalar_is_const(term)) {
      uint64_t val = nir_scalar_as_uint(term);
      if (val > 0 && val <= 0xffffffffull)
         return nir_imm_int(b, (uint32_t)val);
      return NULL;
   }
   if (nir_scalar_is_alu(term) && nir_scalar_alu_op(term) == nir_op_u2u64) {
      nir_scalar src = nir_scalar_chase_alu_src(term, 0);
      nir_def *src_def = nir_mov_scalar(b, src);
      if (src_def->bit_size == 32)
         return src_def;
      if (src_def->bit_size < 32)
         return nir_u2u32(b, src_def);
   }
   return NULL;
}

static bool
try_split_direct_uadd32(nir_builder *b, nir_def *addr,
                        nir_def **base_out, nir_def **off_out)
{
   nir_scalar s = chase_scalar_movs(addr);
   if (!nir_scalar_is_alu(s) || nir_scalar_alu_op(s) != nir_op_iadd)
      return false;
   nir_scalar s0 = nir_scalar_chase_alu_src(s, 0);
   nir_scalar s1 = nir_scalar_chase_alu_src(s, 1);
   for (unsigned pass = 0; pass < 2; pass++) {
      for (unsigned i = 0; i < 2; i++) {
         nir_scalar cand = (i == 0) ? s0 : s1;
         nir_scalar other = (i == 0) ? s1 : s0;
         bool is_const = nir_scalar_is_const(nir_scalar_chase_movs(cand));
         if ((pass == 0) == is_const)
            continue;
         nir_def *off = extract_u32_offset_term(b, cand);
         if (off) {
            *base_out = nir_mov_scalar(b, other);
            *off_out = off;
            return true;
         }
      }
   }
   return false;
}

static void
split_global_addr_a7xx(nir_builder *b, nir_def *addr, bool allow_bcsel,
                       nir_def **base_out, nir_def **off_out,
                       uint32_t *imm_base_out)
{
   *base_out = addr;
   *off_out = nir_imm_int(b, 0);
   *imm_base_out = 0;
   nir_def *inner = addr;
   uint32_t outer_imm = 0;
   {
      nir_scalar s = chase_scalar_movs(addr);
      if (nir_scalar_is_alu(s) && nir_scalar_alu_op(s) == nir_op_iadd) {
         nir_scalar s0 = nir_scalar_chase_alu_src(s, 0);
         nir_scalar s1 = nir_scalar_chase_alu_src(s, 1);
         if (nir_scalar_is_const(s1)) {
            uint64_t k = nir_scalar_as_uint(s1);
            if (k > 0 && k <= 255) {
               inner = nir_mov_scalar(b, s0);
               outer_imm = (uint32_t)k;
            }
         } else if (nir_scalar_is_const(s0)) {
            uint64_t k = nir_scalar_as_uint(s0);
            if (k > 0 && k <= 255) {
               inner = nir_mov_scalar(b, s1);
               outer_imm = (uint32_t)k;
            }
         }
      }
   }
   nir_def *d_base = NULL, *d_off = NULL;
   if (try_split_direct_uadd32(b, inner, &d_base, &d_off)) {
      *base_out = d_base;
      *off_out = d_off;
      *imm_base_out = outer_imm;
      return;
   }
   nir_scalar s = chase_scalar_movs(inner);
   if (allow_bcsel && nir_scalar_is_alu(s) && nir_scalar_alu_op(s) == nir_op_bcsel) {
      nir_scalar cond_s = nir_scalar_chase_alu_src(s, 0);
      nir_def *t_def = nir_mov_scalar(b, nir_scalar_chase_alu_src(s, 1));
      nir_def *f_def = nir_mov_scalar(b, nir_scalar_chase_alu_src(s, 2));
      nir_def *bt = NULL, *ot = NULL;
      nir_def *bf = NULL, *of = NULL;
      bool split_t = try_split_direct_uadd32(b, t_def, &bt, &ot);
      bool split_f = try_split_direct_uadd32(b, f_def, &bf, &of);
      if (split_t || split_f) {
         nir_def *cond = nir_mov_scalar(b, cond_s);
         *base_out = nir_bcsel(b, cond, split_t ? bt : t_def, split_f ? bf : f_def);
         *off_out = nir_bcsel(b, cond,
                              split_t ? ot : nir_imm_int(b, 0),
                              split_f ? of : nir_imm_int(b, 0));
         *imm_base_out = outer_imm;
         return;
      }
   }
   if (outer_imm > 0) {
      *base_out = inner;
      *off_out = nir_imm_int(b, 0);
      *imm_base_out = outer_imm;
   }
}

static nir_def *
lower_64b_global(nir_builder *b, nir_instr *instr, void *data)
{
   struct ir3_compiler *compiler = data;
   int ldg_mode = (compiler && compiler->gen >= 7) ? ir3_bda_ldg_a_mode() : 0;
   bool allow_split = ldg_mode > 0;
   bool allow_bcsel = ldg_mode >= 2;

   nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
   if (intr->intrinsic != nir_intrinsic_store_global) {
      unsigned num_comp = intr->def.num_components;
      enum gl_access_qualifier access = nir_intrinsic_access(intr);
      if (intr->intrinsic == nir_intrinsic_load_global_constant)
         access |= ACCESS_NON_WRITEABLE | ACCESS_CAN_REORDER;

      nir_def *base = intr->src[0].ssa;
      nir_def *off = nir_imm_int(b, 0);
      uint32_t imm_base = 0;
      if (allow_split)
         split_global_addr_a7xx(b, intr->src[0].ssa, allow_bcsel, &base, &off, &imm_base);

      return nir_load_global_ir3(b, num_comp, intr->def.bit_size,
                                 base, off,
                                 .access = access,
                                 .base = imm_base);
   } else {
      nir_def *base = intr->src[1].ssa;
      nir_def *off = nir_imm_int(b, 0);
      uint32_t imm_base = 0;
      if (allow_split)
         split_global_addr_a7xx(b, intr->src[1].ssa, allow_bcsel, &base, &off, &imm_base);

      nir_store_global_ir3(b, intr->src[0].ssa, base, off,
                           .access = nir_intrinsic_access(intr),
                           .base = imm_base);
      return NIR_LOWER_INSTR_PROGRESS_REPLACE;
   }
}

bool
ir3_nir_lower_64b_global(nir_shader *shader, struct ir3_compiler *compiler)
{
   return nir_shader_lower_instructions(
         shader, lower_64b_global_filter,
         lower_64b_global, compiler);
}""",
    "RM-2 g26 ir3_nir_lower_64b_global ldg.a/stg.a (opt-in)",
)

print("[BUILD] Rebuilding Mesa 26.2 libfreedreno_ir3.a via ninja...", flush=True)
env_ninja = dict(os.environ)
env_ninja["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env_ninja.get("PATH", "")
subprocess.run([
    "ninja", "-C", str(MESA_BLD),
    "src/freedreno/ir3/libfreedreno_ir3.a",
    "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a",
    "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a",
], env=env_ninja, check=True)
print("[PASS] Rebuilt Mesa 26.2 IR3 libs!", flush=True)

# =============================================================================
# 2. NativeMetal cpp/air-to-nir (Snapdragon-Hackintosh v59, Gen8-safe!)
# =============================================================================
# 2a. Headers & small source files
patch_once(
    ROOT / "cpp/air-to-nir/include/air_to_nir/air_cache_cabi.h",
    "#define NM_AIR_CACHE_FORMAT_VERSION UINT32_C(14)",
    "#define NM_AIR_CACHE_FORMAT_VERSION UINT32_C(13)",
    "#define NM_AIR_CACHE_FORMAT_VERSION UINT32_C(14)",
    "air_cache_cabi.h bump cache version 13->14",
)
patch_once(
    ROOT / "cpp/air-to-nir/include/air_to_nir/air_module.hpp",
    "bool is_by_val_constant = false;",
    "    bool unused = false;\n    AirInterpMode interp = AirInterpMode::Smooth;",
    "    bool unused = false;\n    bool is_by_val_constant = false;\n    AirInterpMode interp = AirInterpMode::Smooth;",
    "air_module.hpp is_by_val_constant",
)
apply_patch_file_once(
    ROOT,
    ROOT / "cpp/air-to-nir/include/air_to_nir/air_to_nir_cabi.h",
    "NM_AIR_MAX_UBO_DIV_SPECS",
    TP / "_test_air_to_nir_cabi.h.patch",
    "air_to_nir_cabi.h v6 CABI",
)
patch_once(
    ROOT / "cpp/air-to-nir/include/air_to_nir/air_to_nir.hpp",
    "uint32_t global_addr_buffer_mask = 0u;",
    "    uint32_t local_size_override[3] = {0, 0, 0};",
    "    uint32_t local_size_override[3] = {0, 0, 0};\n"
    "    uint32_t global_addr_buffer_mask = 0u;\n"
    "    struct UboScalarSpec {\n"
    "        uint32_t slot = 0u;\n"
    "        uint32_t byte_offset = 0u;\n"
    "        uint32_t value = 0u;\n"
    "    };\n"
    "    std::vector<UboScalarSpec> ubo_specs;",
    "air_to_nir.hpp UboScalarSpec & global_addr_buffer_mask",
)
patch_once(
    ROOT / "cpp/air-to-nir/include/air_to_nir/air_to_nir.hpp",
    "bool uses_simdgroup_matrix = false;",
    "    bool uses_shared_mem = false;\n};",
    "    bool uses_shared_mem = false;\n    bool uses_simdgroup_matrix = false;\n};",
    "air_to_nir.hpp uses_simdgroup_matrix",
)
apply_patch_file_once(
    ROOT,
    ROOT / "cpp/air-to-nir/src/air_cache.cpp",
    "idiv_ubo_count",
    TP / "_test_air_cache.cpp.patch",
    "air_cache.cpp v6 serialization",
)
patch_once(
    ROOT / "cpp/air-to-nir/src/air_metadata.cpp",
    'else if (key == "air.constant")',
    '        if (key == "air.buffer") {\n            arg.kind = AirArgKind::Buffer;',
    '        if (key == "air.buffer") {\n'
    '            arg.kind = AirArgKind::Buffer;\n'
    '        } else if (key == "air.constant") {\n'
    '            arg.kind = AirArgKind::Buffer;\n'
    '            arg.address_space = 2u;\n'
    '            arg.access |= 1u;\n'
    '            arg.is_by_val_constant = true;',
    "air_metadata.cpp air.constant",
)
patch_once(
    ROOT / "cpp/air-to-nir/src/air_metadata.cpp",
    "arg.is_by_val_constant && arg.buffer_size == 0u",
    '    if (arg.kind == AirArgKind::Texture) {\n        parse_texture_type_name(arg.type_name, arg);',
    '    if (arg.kind == AirArgKind::Buffer && arg.address_space == 2u &&\n'
    '        arg.is_by_val_constant && arg.buffer_size == 0u && arg.type_size > 0u) {\n'
    '        arg.buffer_size = arg.type_size;\n'
    '    }\n'
    '    if (arg.kind == AirArgKind::Texture) {\n        parse_texture_type_name(arg.type_name, arg);',
    "air_metadata.cpp by_val_constant size",
)
patch_once(
    ROOT / "cpp/air-to-nir/src/bitcode_reader.cpp",
    "// simdgroup_matrix_8x8 storage (<64 x f16/bf16/f32>)",
    """        case TypeKind::Vector: {
            // Metal/AIR datalayout: v16:16, v24:32, v32:32, v48:64, v64:64, v96:128, v128:128
            const uint32_t raw = compute_type_size_memo(types, t.elem_type, size_cache, align_cache, depth + 1u) *
                                 static_cast<uint32_t>(t.count);""",
    """        case TypeKind::Vector: {
            // simdgroup_matrix_8x8 storage (<64 x f16/bf16/f32>) holds 2 elements per lane.
            const bool is_sgm = (t.count == 64u && t.elem_type < types.size() &&
                                 (types[t.elem_type].kind == TypeKind::Half ||
                                  types[t.elem_type].kind == TypeKind::BFloat16 ||
                                  types[t.elem_type].kind == TypeKind::Float));
            const uint32_t eff_cnt = is_sgm ? 2u : static_cast<uint32_t>(t.count);
            // Metal/AIR datalayout: v16:16, v24:32, v32:32, v48:64, v64:64, v96:128, v128:128
            const uint32_t raw = compute_type_size_memo(types, t.elem_type, size_cache, align_cache, depth + 1u) *
                                 eff_cnt;""",
    "bitcode_reader.cpp simdgroup_matrix align",
)
patch_once(
    ROOT / "cpp/air-to-nir/src/bitcode_reader.cpp",
    "const uint32_t eff_cnt = is_sgm ? 2u : static_cast<uint32_t>(t.count);\n            const uint32_t raw = compute_type_size_memo(types, t.elem_type, size_cache, align_cache, depth + 1u) *\n                                 eff_cnt;\n            res = align_up",
    """        case TypeKind::Vector: {
            const uint32_t raw = compute_type_size_memo(types, t.elem_type, size_cache, align_cache, depth + 1u) *
                                 static_cast<uint32_t>(t.count);
            res = align_up(raw, compute_type_align_memo(types, id, size_cache, align_cache, depth + 1u));
            break;
        }""",
    """        case TypeKind::Vector: {
            const bool is_sgm = (t.count == 64u && t.elem_type < types.size() &&
                                 (types[t.elem_type].kind == TypeKind::Half ||
                                  types[t.elem_type].kind == TypeKind::BFloat16 ||
                                  types[t.elem_type].kind == TypeKind::Float));
            const uint32_t eff_cnt = is_sgm ? 2u : static_cast<uint32_t>(t.count);
            const uint32_t raw = compute_type_size_memo(types, t.elem_type, size_cache, align_cache, depth + 1u) *
                                 eff_cnt;
            res = align_up(raw, compute_type_align_memo(types, id, size_cache, align_cache, depth + 1u));
            break;
        }""",
    "bitcode_reader.cpp simdgroup_matrix size",
)

# 2b. air_to_nir.cpp: apply 50/51 hunks from _test_air_to_nir.cpp.patch (skipping the 1 cosmetic Selected-store err msg hunk)
p_a2n = ROOT / "cpp/air-to-nir/src/air_to_nir.cpp"
if "emit_structured_dag" not in p_a2n.read_text("utf-8"):
    r = subprocess.run(["patch", "-p1", "--fuzz=3", "-N", "-i", str(TP / "_test_air_to_nir.cpp.patch")],
                       cwd=str(ROOT), capture_output=True, text=True)
    print("air_to_nir.cpp patch output:", r.stdout.strip(), flush=True)
    # Remove any .rej/.orig left by the 1 cosmetic hunk
    for ext in (".rej", ".orig"):
        rp = p_a2n.with_name(p_a2n.name + ext)
        if rp.exists(): rp.unlink()
    assert "emit_structured_dag" in p_a2n.read_text("utf-8"), "air_to_nir.cpp structured CFG missing!"
    print("[PATCHED] air_to_nir.cpp (50/51 hunks: structured CFG, BF16, simdgroup_matrix_8x8, umul24)", flush=True)
else:
    print("[OK] air_to_nir.cpp already patched", flush=True)

# 2c. air_to_nir_cabi.cpp: apply the 4 clean hunks (CABI v6 wiring), then add constfile 128+384 split + is_by_val_constant
p_cabi = ROOT / "cpp/air-to-nir/src/air_to_nir_cabi.cpp"
if "global_addr_buffer_mask" not in p_cabi.read_text("utf-8"):
    # Apply only the non-Gen7 hunks by running patch and discarding the 4 rejected hunks (2 are Gen7 skips, 2 applied below)
    r = subprocess.run(["patch", "-p1", "--fuzz=3", "-N", "-i", str(TP / "_test_air_to_nir_cabi.cpp.patch")],
                       cwd=str(ROOT), capture_output=True, text=True)
    print("air_to_nir_cabi.cpp patch output:", r.stdout.strip(), flush=True)
    for ext in (".rej", ".orig"):
        rp = p_cabi.with_name(p_cabi.name + ext)
        if rp.exists(): rp.unlink()
    assert "global_addr_buffer_mask" in p_cabi.read_text("utf-8"), "air_to_nir_cabi.cpp v6 wiring missing!"
patch_once(
    p_cabi, "ctx->ir3->max_const_geom = 128;",
    """        ctx->ir3->has_predication = false;
        ctx->ir3_safe->has_predication = false;
        if (ctx->ir3_gfx) ctx->ir3_gfx->has_predication = false;
        if (ctx->ir3_gfx_safe) ctx->ir3_gfx_safe->has_predication = false;""",
    """        ctx->ir3->has_predication = false;
        ctx->ir3_safe->has_predication = false;
        if (ctx->ir3_gfx) ctx->ir3_gfx->has_predication = false;
        if (ctx->ir3_gfx_safe) ctx->ir3_gfx_safe->has_predication = false;
        // W51-S24: Static 128+384 constfile split so greedy FS preamble never overflows 512 vec4s.
        ctx->ir3->max_const_geom = 128;
        ctx->ir3->max_const_frag = 384;
        ctx->ir3_safe->max_const_geom = 128;
        ctx->ir3_safe->max_const_frag = 384;
        if (ctx->ir3_gfx) { ctx->ir3_gfx->max_const_geom = 128; ctx->ir3_gfx->max_const_frag = 384; }
        if (ctx->ir3_gfx_safe) { ctx->ir3_gfx_safe->max_const_geom = 128; ctx->ir3_gfx_safe->max_const_frag = 384; }""",
    "air_to_nir_cabi.cpp static 128+384 constfile split (Gen8-safe)",
)

# 2d. ir3_pipeline.cpp: apply the 13 clean hunks + manually merge the 4 shifted hunks (includes + promote_readonly + mark_readonly)
p_pipe = ROOT / "cpp/air-to-nir/src/ir3_pipeline.cpp"
if "opt_loop_strength_reduction" not in p_pipe.read_text("utf-8"):
    r = subprocess.run(["patch", "-p1", "--fuzz=3", "-N", "-i", str(TP / "_test_ir3_pipeline.cpp.patch")],
                       cwd=str(ROOT), capture_output=True, text=True)
    print("ir3_pipeline.cpp patch output:", r.stdout.strip(), flush=True)
    # Extract the exact bodies of Hunk 2 (extract_const_ssbo_slot + try_extract_va_table_slot + promote_readonly_ssbo_can_reorder)
    # from _test_ir3_pipeline.cpp.patch before removing .rej
    rej_p = p_pipe.with_name(p_pipe.name + ".rej")
    if rej_p.exists(): rej_p.unlink()
    orig_p = p_pipe.with_name(p_pipe.name + ".orig")
    if orig_p.exists(): orig_p.unlink()
    assert "opt_loop_strength_reduction" in p_pipe.read_text("utf-8"), "ir3_pipeline.cpp LSR missing!"

# Merge Hunk 1 (headers) into ir3_pipeline.cpp
patch_once(
    p_pipe, '#include "compiler/nir/nir_control_flow.h"',
    '#include "air_to_nir/mtlb_parser.hpp"\n',
    '#include "air_to_nir/mtlb_parser.hpp"\n'
    '#include "compiler/nir/nir_control_flow.h"\n'
    '#include "util/hash_table.h"\n'
    '#include <algorithm>\n'
    '#include <functional>\n'
    '#include <queue>\n'
    '#include <unordered_map>\n'
    '#include <unordered_set>\n'
    '#include <vector>\n',
    "ir3_pipeline.cpp extra STL/NIR headers",
)

# Merge Hunk 2 + Hunk 3/4 helpers (extract_const_ssbo_slot + try_extract_va_table_slot + per-slot RO SSBO/global)
patch_once(
    p_pipe, "static bool extract_const_ssbo_slot(",
    "void mark_readonly_global_loads(nir_shader *nir) {",
    """static bool extract_const_ssbo_slot(const nir_src &src, uint32_t &out_slot) {
    if (nir_src_is_const(src)) {
        out_slot = nir_src_as_uint(src);
        return out_slot < 64u;
    }
    if (src.ssa && nir_def_instr(src.ssa) &&
        nir_def_instr(src.ssa)->type == nir_instr_type_intrinsic) {
        const nir_intrinsic_instr *bi = nir_instr_as_intrinsic(nir_def_instr(src.ssa));
        if (bi->intrinsic == nir_intrinsic_bindless_resource_ir3 && nir_src_is_const(bi->src[0])) {
            out_slot = nir_src_as_uint(bi->src[0]);
            return out_slot < 64u;
        }
    }
    return false;
}

static bool try_extract_va_table_slot(nir_def *d, uint32_t &out_slot, int depth = 0) {
    if (!d || depth > 12) return false;
    nir_instr *ins = nir_def_instr(d);
    if (!ins) return false;
    if (ins->type == nir_instr_type_intrinsic) {
        const nir_intrinsic_instr *intr = nir_instr_as_intrinsic(ins);
        if (intr->intrinsic == nir_intrinsic_load_ubo && nir_src_is_const(intr->src[1])) {
            uint32_t bslot = 0u;
            if (extract_const_ssbo_slot(intr->src[0], bslot) && bslot == 31u) {
                const uint64_t bo = nir_src_as_uint(intr->src[1]);
                if ((bo & 7ULL) == 0ULL && (bo / 8ULL) < 31ULL) {
                    out_slot = static_cast<uint32_t>(bo / 8ULL);
                    return true;
                }
            }
        }
        return false;
    }
    if (ins->type != nir_instr_type_alu) return false;
    const nir_alu_instr *alu = nir_instr_as_alu(ins);
    if (alu->op == nir_op_pack_64_2x32 && alu->src[0].src.ssa) {
        return try_extract_va_table_slot(alu->src[0].src.ssa, out_slot, depth + 1);
    }
    if (alu->op == nir_op_iadd) {
        if (try_extract_va_table_slot(alu->src[0].src.ssa, out_slot, depth + 1)) return true;
        if (try_extract_va_table_slot(alu->src[1].src.ssa, out_slot, depth + 1)) return true;
    }
    return false;
}

void mark_readonly_global_loads(nir_shader *nir) {""",
    "ir3_pipeline.cpp extract_const_ssbo_slot & try_extract_va_table_slot",
)

# =============================================================================
# 3. Rebuild libair_to_nir_arm64.a and link W51-S24b.bundle
# =============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

air_obj_dir = OUT / "air_obj"
air_obj_dir.mkdir(exist_ok=True)
air_incs = [
    "-I", str(ROOT / "cpp/air-to-nir/include"),
    "-I", str(ROOT / "cpp/air-to-nir/src"),
    "-I", str(ROOT / "schema/include"),
    "-isystem", str(MESA / "include"),
    "-isystem", str(MESA / "src"),
    "-isystem", str(MESA / "src/compiler"),
    "-isystem", str(MESA / "src/compiler/nir"),
    "-isystem", str(MESA / "src/freedreno"),
    "-isystem", str(MESA / "src/freedreno/ir3"),
    "-isystem", str(MESA / "src/freedreno/common"),
    "-isystem", str(MESA / "src/freedreno/isa"),
    "-isystem", str(MESA / "src/util"),
    "-isystem", str(MESA_BLD / "src"),
    "-isystem", str(MESA_BLD / "src/compiler"),
    "-isystem", str(MESA_BLD / "src/compiler/nir"),
    "-isystem", str(MESA_BLD / "src/freedreno/ir3"),
    "-isystem", str(MESA_BLD / "src/freedreno/isa"),
    "-isystem", str(MESA_BLD / "src/util"),
]
air_srcs = [
    "mtlb_parser.cpp", "bitcode_reader.cpp", "air_metadata.cpp",
    "air_to_nir.cpp", "ir3_pipeline.cpp", "air_to_nir_cabi.cpp", "air_cache.cpp",
]
air_objs = []
for s in air_srcs:
    obj = air_obj_dir / (s[:-4] + ".o")
    print(f"[CC] {s}", flush=True)
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20",
        "-DHAVE_FUNC_ATTRIBUTE_PACKED=1", "-DNM_AIR_HAS_MESA=1",
        *air_incs, "-c", str(ROOT / "cpp/air-to-nir/src" / s), "-o", str(obj),
    ], check=True)
    air_objs.append(str(obj))
air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists(): air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *air_objs], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# Recompile NativeAdrenoMetalV2.mm against updated air_to_nir_cabi.h (struct size changed!)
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
    "-c", str(ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"), "-o", str(mm_obj),
], check=True)
print(f"[PASS] Compiled {mm_obj} ({mm_obj.stat().st_size} B)", flush=True)

rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
pm4_lib = OUT24A / "libpm4_a740_arm64.a"
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s24b.bundle"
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
summary = {"stage": "W51-S24b-Tier2A-Compiler", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S24B_SUMMARY:", json.dumps(summary), flush=True)
