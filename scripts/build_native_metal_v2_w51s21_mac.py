import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
IR3 = MESA / "src/freedreno/ir3"
OUT20 = BASE / "_out_w51s20"
OUT = BASE / "_out_w51s21"
OUT.mkdir(parents=True, exist_ok=True)

def patch_once(path: pathlib.Path, marker: str, old: str, new: str, label: str):
    txt = path.read_text("utf-8")
    if marker in txt:
        print(f"[OK] {label} already applied", flush=True)
        return False
    assert old in txt, f"Anchor missing for {label} in {path}"
    assert txt.count(old) == 1, f"Ambiguous anchor ({txt.count(old)}) for {label} in {path}"
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"[PATCHED] {label}", flush=True)
    return True

# =============================================================================
# 1. Mesa 26.2 ir3 compiler gems from nx789j-hakios-ios26 (g26, g20, g23, g19)
# =============================================================================

# 1a. g26 T26-1: A830 true 32-wave resident occupancy + FS dual wave-pair rounding
patch_once(
    IR3 / "ir3.h",
    "mesa_shader_stage stage,\n                                         unsigned reg_count,",
    "unsigned ir3_get_reg_dependent_max_waves(const struct ir3_compiler *compiler,\n"
    "                                         unsigned reg_count,\n"
    "                                         bool double_threadsize);",
    "unsigned ir3_get_reg_dependent_max_waves(const struct ir3_compiler *compiler,\n"
    "                                         mesa_shader_stage stage,\n"
    "                                         unsigned reg_count,\n"
    "                                         bool double_threadsize);",
    "ir3.h g26 T26-1 stage param",
)

patch_once(
    IR3 / "ir3.c",
    "ir3_effective_max_waves(const struct ir3_compiler *compiler)",
    "unsigned\n"
    "ir3_get_reg_independent_max_waves(struct ir3_shader_variant *v,\n"
    "                                  bool double_threadsize)\n"
    "{\n"
    "   const struct ir3_compiler *compiler = v->compiler;\n"
    "   unsigned max_waves = compiler->info->max_waves;",
    "static inline unsigned\n"
    "ir3_effective_max_waves(const struct ir3_compiler *compiler)\n"
    "{\n"
    "   static int ov = -1;\n"
    "   if (unlikely(ov < 0)) {\n"
    "      const char *e = getenv(\"TU_IR3_A830_MAX_WAVES\");\n"
    "      ov = (e && *e) ? atoi(e) : 32;\n"
    "   }\n"
    "   if (compiler->gen >= 8 && ov > 0 && ov <= 32)\n"
    "      return (unsigned)ov;\n"
    "   return compiler->info->max_waves;\n"
    "}\n\n"
    "unsigned\n"
    "ir3_get_reg_independent_max_waves(struct ir3_shader_variant *v,\n"
    "                                  bool double_threadsize)\n"
    "{\n"
    "   const struct ir3_compiler *compiler = v->compiler;\n"
    "   unsigned max_waves = ir3_effective_max_waves(compiler);",
    "ir3.c g26 T26-1 ir3_effective_max_waves",
)

patch_once(
    IR3 / "ir3.c",
    "ROUND_DOWN_TO(pairs, 2)",
    "unsigned\n"
    "ir3_get_reg_dependent_max_waves(const struct ir3_compiler *compiler,\n"
    "                                unsigned reg_count, bool double_threadsize)\n"
    "{\n"
    "   return reg_count ? (compiler->reg_size_vec4 /\n"
    "                       (reg_count * (double_threadsize ? 2 : 1)) *\n"
    "                       compiler->info->wave_granularity)\n"
    "                    : compiler->info->max_waves;\n"
    "}",
    "unsigned\n"
    "ir3_get_reg_dependent_max_waves(const struct ir3_compiler *compiler,\n"
    "                                mesa_shader_stage stage,\n"
    "                                unsigned reg_count, bool double_threadsize)\n"
    "{\n"
    "   if (!reg_count)\n"
    "      return ir3_effective_max_waves(compiler);\n\n"
    "   unsigned pairs = compiler->reg_size_vec4 /\n"
    "                    (reg_count * (double_threadsize ? 2 : 1));\n\n"
    "   if (stage == MESA_SHADER_FRAGMENT && compiler->gen >= 8 && pairs > 1)\n"
    "      pairs = ROUND_DOWN_TO(pairs, 2);\n\n"
    "   return pairs * compiler->info->wave_granularity;\n"
    "}",
    "ir3.c g26 T26-1 ir3_get_reg_dependent_max_waves",
)

patch_once(
    IR3 / "ir3.c",
    "assert(info->max_waves <= ir3_effective_max_waves(v->compiler));",
    "   unsigned reg_dependent_max_waves = ir3_get_reg_dependent_max_waves(\n"
    "      compiler, regs_count, info->double_threadsize);\n"
    "   info->max_waves = MIN2(reg_independent_max_waves, reg_dependent_max_waves);\n"
    "   assert(info->max_waves <= v->compiler->info->max_waves);",
    "   unsigned reg_dependent_max_waves = ir3_get_reg_dependent_max_waves(\n"
    "      compiler, v->type, regs_count, info->double_threadsize);\n"
    "   info->max_waves = MIN2(reg_independent_max_waves, reg_dependent_max_waves);\n"
    "   assert(info->max_waves <= ir3_effective_max_waves(v->compiler));",
    "ir3.c g26 T26-1 caller & assert",
)

patch_once(
    IR3 / "ir3_ra.c",
    "v->compiler, v->type, reg_count, double_threadsize",
    "   unsigned reg_dependent_max_waves = ir3_get_reg_dependent_max_waves(\n"
    "      v->compiler, reg_count, double_threadsize);\n"
    "   unsigned target_waves =\n"
    "      MIN2(reg_independent_max_waves, reg_dependent_max_waves);\n\n"
    "   while (target <= RA_FULL_SIZE / (2 * 4) &&\n"
    "          ir3_should_double_threadsize(v, target) == double_threadsize &&\n"
    "          ir3_get_reg_dependent_max_waves(v->compiler, target,\n"
    "                                          double_threadsize) >= target_waves)",
    "   unsigned reg_dependent_max_waves = ir3_get_reg_dependent_max_waves(\n"
    "      v->compiler, v->type, reg_count, double_threadsize);\n"
    "   unsigned target_waves =\n"
    "      MIN2(reg_independent_max_waves, reg_dependent_max_waves);\n\n"
    "   while (target <= RA_FULL_SIZE / (2 * 4) &&\n"
    "          ir3_should_double_threadsize(v, target) == double_threadsize &&\n"
    "          ir3_get_reg_dependent_max_waves(v->compiler, v->type, target,\n"
    "                                          double_threadsize) >= target_waves)",
    "ir3_ra.c g26 T26-1 callers",
)

# 1b. g26 T26-3: unsigned 12-bit immediate offset in ir3_a6xx.c (Mesa 16f569e2)
patch_once(
    IR3 / "ir3_a6xx.c",
    "uint32_t full_imm_offset = base + nir_src_as_uint(*offset_src);",
    "   int32_t base = nir_intrinsic_base(intr);\n"
    "   unsigned offset_shift = nir_intrinsic_offset_shift(intr);\n"
    "   struct ir3_builder *b = &ctx->build;\n\n"
    "   if (nir_src_is_const(*offset_src)) {\n"
    "      int32_t full_imm_offset = base + nir_src_as_int(*offset_src);\n"
    "      int32_t full_imm_offset_bytes = full_imm_offset << offset_shift;\n\n"
    "      /* ldg/stg offset immediate is 13 bits. Note that ldg/stg use byte offsets\n"
    "       * even on a6xx.\n"
    "       */\n"
    "      if (full_imm_offset_bytes < (1 << 12) &&\n"
    "          full_imm_offset_bytes >= -(1 << 12)) {",
    "   uint32_t base = nir_intrinsic_base(intr);\n"
    "   unsigned offset_shift = nir_intrinsic_offset_shift(intr);\n"
    "   struct ir3_builder *b = &ctx->build;\n\n"
    "   if (nir_src_is_const(*offset_src)) {\n"
    "      uint32_t full_imm_offset = base + nir_src_as_uint(*offset_src);\n"
    "      uint32_t full_imm_offset_bytes = full_imm_offset << offset_shift;\n\n"
    "      /* ldg/stg offset immediate is 13 bits signed; NIR gives unsigned offsets (Mesa 16f569e2). */\n"
    "      if (full_imm_offset_bytes < (1 << 12)) {",
    "ir3_a6xx.c g26 T26-3 unsigned full_imm_offset",
)

# 1c. g20 T20-3: ir3_cf.c shaderInt8 upper-8-bit corruption fix (Mesa 71b1ea63)
patch_once(
    IR3 / "ir3_cf.c",
    "type_size(instr->cat1.dst_type) != type_size(dst_type)",
    "static bool\n"
    "is_safe_conv(struct ir3_instruction *instr, type_t src_type, opc_t *src_opc,\n"
    "             struct ir3_instruction *src_instr)\n"
    "{\n"
    "   if (instr->opc != OPC_MOV)\n"
    "      return false;\n\n"
    "   /* Only allow half->full or full->half without any type conversion (like\n"
    "    * int to float).\n"
    "    */\n"
    "   if (type_size(instr->cat1.src_type) == type_size(instr->cat1.dst_type) ||\n"
    "       full_type(instr->cat1.src_type) != full_type(instr->cat1.dst_type))\n"
    "      return false;",
    "static bool\n"
    "is_safe_conv(struct ir3_instruction *instr, type_t src_type, type_t dst_type,\n"
    "             opc_t *src_opc, struct ir3_instruction *src_instr)\n"
    "{\n"
    "   if (instr->opc != OPC_MOV)\n"
    "      return false;\n\n"
    "   /* Only allow half->full or full->half without any type conversion (like\n"
    "    * int to float).\n"
    "    */\n"
    "   if (type_size(instr->cat1.src_type) == type_size(instr->cat1.dst_type) ||\n"
    "       full_type(instr->cat1.src_type) != full_type(instr->cat1.dst_type))\n"
    "      return false;\n\n"
    "   /* Mesa 71b1ea63: all uses retyped to dst_type must convert to the same size. */\n"
    "   if (type_size(instr->cat1.dst_type) != type_size(dst_type))\n"
    "      return false;",
    "ir3_cf.c g20 T20-3 is_safe_conv",
)
patch_once(
    IR3 / "ir3_cf.c",
    "all_uses_safe_conv(struct ir3_instruction *conv_src, type_t src_type,\n                   type_t dst_type)",
    "static bool\n"
    "all_uses_safe_conv(struct ir3_instruction *conv_src, type_t src_type)\n"
    "{\n"
    "   opc_t opc = conv_src->opc;\n"
    "   bool first = true;\n"
    "   foreach_ssa_use (use, conv_src) {\n"
    "      opc_t new_opc = opc;\n"
    "      if (!is_safe_conv(use, src_type, &new_opc, conv_src))",
    "static bool\n"
    "all_uses_safe_conv(struct ir3_instruction *conv_src, type_t src_type,\n"
    "                   type_t dst_type)\n"
    "{\n"
    "   opc_t opc = conv_src->opc;\n"
    "   bool first = true;\n"
    "   foreach_ssa_use (use, conv_src) {\n"
    "      opc_t new_opc = opc;\n"
    "      if (!is_safe_conv(use, src_type, dst_type, &new_opc, conv_src))",
    "ir3_cf.c g20 T20-3 all_uses_safe_conv",
)
patch_once(
    IR3 / "ir3_cf.c",
    "all_uses_safe_conv(src, src_type, conv->cat1.dst_type)",
    "   } else if (!all_uses_safe_conv(src, src_type)) {",
    "   } else if (!all_uses_safe_conv(src, src_type, conv->cat1.dst_type)) {",
    "ir3_cf.c g20 T20-3 call site",
)

# 1d. g23 T23-3: ir3_merge_regs.c separate a_dom/b_dom stacks (20x compile speedup, Mesa df4ac901)
patch_once(
    IR3 / "ir3_merge_regs.c",
    "struct merge_def a_dom[a->regs_count];",
    "   struct merge_def dom[a->regs_count + b->regs_count];\n"
    "   unsigned a_index = 0, b_index = 0;\n"
    "   int dom_index = -1;\n\n"
    "   /* Reject trying to merge the sets if the alignment doesn't work out */\n"
    "   if ((a->alignment + b_offset) % b->alignment != 0)\n"
    "      return true;\n\n"
    "   while (a_index < a->regs_count || b_index < b->regs_count) {\n"
    "      struct merge_def current;\n"
    "      if (a_index == a->regs_count) {\n"
    "         current.reg = b->regs[b_index];\n"
    "         current.offset = current.reg->merge_set_offset + b_offset;\n"
    "         b_index++;\n"
    "      } else if (b_index == b->regs_count) {\n"
    "         current.reg = a->regs[a_index];\n"
    "         current.offset = current.reg->merge_set_offset;\n"
    "         a_index++;\n"
    "      } else {\n"
    "         if (def_after(b->regs[b_index], a->regs[a_index])) {\n"
    "            current.reg = a->regs[a_index];\n"
    "            current.offset = current.reg->merge_set_offset;\n"
    "            a_index++;\n"
    "         } else {\n"
    "            current.reg = b->regs[b_index];\n"
    "            current.offset = current.reg->merge_set_offset + b_offset;\n"
    "            b_index++;\n"
    "         }\n"
    "      }\n\n"
    "      while (dom_index >= 0 &&\n"
    "             !def_dominates(dom[dom_index].reg, current.reg)) {\n"
    "         dom_index--;\n"
    "      }\n\n"
    "      /* TODO: in the original paper, just dom[dom_index] needs to be\n"
    "       * checked for interference. We implement the value-chasing extension\n"
    "       * as well as support for sub-registers, which complicates this\n"
    "       * significantly because it's no longer the case that if a dominates b\n"
    "       * dominates c and a and b don't interfere then we only need to check\n"
    "       * interference between b and c to be sure a and c don't interfere --\n"
    "       * this means we may have to check for interference against values\n"
    "       * higher in the stack then dom[dom_index]. In the paper there's a\n"
    "       * description of a way to do less interference tests with the\n"
    "       * value-chasing extension, but we'd have to come up with something\n"
    "       * ourselves for handling the similar problems that come up with\n"
    "       * allowing values to contain subregisters. For now we just test\n"
    "       * everything in the stack.\n"
    "       */\n"
    "      for (int i = 0; i <= dom_index; i++) {\n"
    "         if (can_skip_interference(&current, &dom[i]))\n"
    "            continue;\n\n"
    "         /* Ok, now we actually have to check interference. Since we know\n"
    "          * that dom[i] dominates current, this boils down to checking\n"
    "          * whether dom[i] is live after current.\n"
    "          */\n"
    "         if (ir3_def_live_after(live, dom[i].reg, current.reg->instr))\n"
    "            return true;\n"
    "      }\n\n"
    "      dom[++dom_index] = current;\n"
    "   }",
    "   struct merge_def a_dom[a->regs_count];\n"
    "   struct merge_def b_dom[b->regs_count];\n"
    "   unsigned a_index = 0, b_index = 0;\n"
    "   int a_dom_index = -1, b_dom_index = -1;\n\n"
    "   /* Reject trying to merge the sets if the alignment doesn't work out */\n"
    "   if ((a->alignment + b_offset) % b->alignment != 0)\n"
    "      return true;\n\n"
    "   while (a_index < a->regs_count || b_index < b->regs_count) {\n"
    "      struct merge_def current;\n"
    "      bool current_in_b;\n"
    "      if (a_index == a->regs_count) {\n"
    "         current.reg = b->regs[b_index];\n"
    "         current.offset = current.reg->merge_set_offset + b_offset;\n"
    "         current_in_b = true;\n"
    "         b_index++;\n"
    "      } else if (b_index == b->regs_count) {\n"
    "         current.reg = a->regs[a_index];\n"
    "         current.offset = current.reg->merge_set_offset;\n"
    "         current_in_b = false;\n"
    "         a_index++;\n"
    "      } else {\n"
    "         if (def_after(b->regs[b_index], a->regs[a_index])) {\n"
    "            current.reg = a->regs[a_index];\n"
    "            current.offset = current.reg->merge_set_offset;\n"
    "            current_in_b = false;\n"
    "            a_index++;\n"
    "         } else {\n"
    "            current.reg = b->regs[b_index];\n"
    "            current.offset = current.reg->merge_set_offset + b_offset;\n"
    "            current_in_b = true;\n"
    "            b_index++;\n"
    "         }\n"
    "      }\n\n"
    "      while (a_dom_index >= 0 &&\n"
    "             !def_dominates(a_dom[a_dom_index].reg, current.reg)) {\n"
    "         a_dom_index--;\n"
    "      }\n"
    "      while (b_dom_index >= 0 &&\n"
    "             !def_dominates(b_dom[b_dom_index].reg, current.reg)) {\n"
    "         b_dom_index--;\n"
    "      }\n\n"
    "      struct merge_def *other_dom = current_in_b ? a_dom : b_dom;\n"
    "      int other_dom_index = current_in_b ? a_dom_index : b_dom_index;\n"
    "      for (int i = 0; i <= other_dom_index; i++) {\n"
    "         if (can_skip_interference(&current, &other_dom[i]))\n"
    "            continue;\n"
    "         if (ir3_def_live_after(live, other_dom[i].reg, current.reg->instr))\n"
    "            return true;\n"
    "      }\n\n"
    "      if (current_in_b)\n"
    "         b_dom[++b_dom_index] = current;\n"
    "      else\n"
    "         a_dom[++a_dom_index] = current;\n"
    "   }",
    "ir3_merge_regs.c g23 T23-3 separate a_dom/b_dom",
)

# 1e. g19 T19-2 & T19-3: preamble constlen -10.78% & fmadz fixed-point loop
patch_once(
    IR3 / "ir3_nir_opt_preamble.c",
    "uint32_t preamble_size_vec4 = DIV_ROUND_UP(size, 4);",
    "   if (!v->binning_pass) {\n"
    "      uint32_t preamble_size_vec4 =\n"
    "         align(DIV_ROUND_UP(size, 4), v->compiler->const_upload_unit);",
    "   if (!v->binning_pass) {\n"
    "      uint32_t preamble_size_vec4 = DIV_ROUND_UP(size, 4);",
    "ir3_nir_opt_preamble.c g19 T19-2 constlen",
)
patch_once(
    IR3 / "ir3_context.c",
    "while (late_progress);",
    "   if (needs_late_alg) {\n"
    "      NIR_PASS(progress, ctx->s, nir_opt_algebraic_late);\n"
    "      NIR_PASS(progress, ctx->s, nir_opt_dce);\n"
    "   }",
    "   if (needs_late_alg) {\n"
    "      bool late_progress;\n"
    "      do {\n"
    "         late_progress = false;\n"
    "         NIR_PASS(late_progress, ctx->s, nir_opt_algebraic_late);\n"
    "      } while (late_progress);\n"
    "      NIR_PASS(progress, ctx->s, nir_opt_dce);\n"
    "   }",
    "ir3_context.c g19 T19-3 fmadz loop",
)

# Rebuild libfreedreno_ir3.a incrementally via ninja
ninja = shutil.which("ninja") or "/usr/local/bin/ninja"
env_ninja = dict(os.environ)
env_ninja["PATH"] = "/usr/local/bin:/opt/homebrew/bin:" + env_ninja.get("PATH", "")
subprocess.run([ninja, "-C", str(MESA_BLD), "src/freedreno/ir3/libfreedreno_ir3.a"], env=env_ninja, check=True)
print("[PASS] Rebuilt libfreedreno_ir3.a with 6 ir3 gems (32-wave, int8, 12b-imm, 20x-RA, constlen, fmadz)", flush=True)

# =============================================================================
# 2. NativeAdrenoMetalV2.mm W51-S21 patches:
#    - QCTDD10982019 (A830 per-wave pvtmem per_sp_size *= 2)
#    - g20r3 normalizeMetalFileURL (schemeless /System/... URLs for Espresso/CoreML)
#    - g31 CIKernelMetalLib.h (additionalCompilerArguments + CI header defines + nil macro + maxTg)
# =============================================================================
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

# 2a. QCTDD10982019: A830 per-wave pvtmem sizing
patch_once(
    mm,
    "// W51-S21 QCTDD10982019: A830 calculates per-wave pvtmem addr using wave128 -> double perSp",
    "static inline BOOL nm_v2_compute_a740_pvtmem_layout(uint32_t rawBytes,\n"
    "                                                    uint32_t *outPerItem,\n"
    "                                                    uint32_t *outPerSp,\n"
    "                                                    uint64_t *outTotalBo) {\n",
    "static inline BOOL nm_v2_compute_a740_pvtmem_layout(uint32_t rawBytes,\n"
    "                                                    BOOL perWave,\n"
    "                                                    BOOL isA830,\n"
    "                                                    uint32_t *outPerItem,\n"
    "                                                    uint32_t *outPerSp,\n"
    "                                                    uint64_t *outTotalBo) {\n",
    "NMV2 pvtmem signature QCTDD10982019",
)
patch_once(
    mm,
    "if (perWave && isA830) perSp64 *= 2ULL; // W51-S21 QCTDD10982019",
    "    const uint64_t perSp64 = (((uint64_t)perItem * 4096ULL) + 4095ULL) & ~4095ULL;\n",
    "    // W51-S21 QCTDD10982019: A830 calculates per-wave pvtmem addr using wave128 -> double perSp\n"
    "    uint64_t perSp64 = (((uint64_t)perItem * 4096ULL) + 4095ULL) & ~4095ULL;\n"
    "    if (perWave && isA830) perSp64 *= 2ULL; // W51-S21 QCTDD10982019\n",
    "NMV2 pvtmem double perSp on A830",
)
patch_once(
    mm,
    "nm_v2_compute_a740_pvtmem_layout(fn->_pvtmemSizeBytes, fn->_pvtmemPerWave,",
    "        if (!nm_v2_compute_a740_pvtmem_layout(fn->_pvtmemSizeBytes, &pvtPerItem, &pvtPerSp, &pvtTotalBo)) {",
    "        const BOOL isA830Pvt = ((st->_devInfo.chip_id >> 24) == 0x44u);\n"
    "        if (!nm_v2_compute_a740_pvtmem_layout(fn->_pvtmemSizeBytes, fn->_pvtmemPerWave, isA830Pvt, &pvtPerItem, &pvtPerSp, &pvtTotalBo)) {",
    "NMV2 compute pvtmem caller",
)
patch_once(
    mm,
    "nm_v2_compute_a740_pvtmem_layout(vsFn->_pvtmemSizeBytes, vsFn->_pvtmemPerWave,",
    "        if (!nm_v2_compute_a740_pvtmem_layout(vsFn->_pvtmemSizeBytes, &perItem, &perSp, &totalBo) ||",
    "        const BOOL isA830Vs = ((st->_devInfo.chip_id >> 24) == 0x44u);\n"
    "        if (!nm_v2_compute_a740_pvtmem_layout(vsFn->_pvtmemSizeBytes, vsFn->_pvtmemPerWave, isA830Vs, &perItem, &perSp, &totalBo) ||",
    "NMV2 VS pvtmem caller",
)
patch_once(
    mm,
    "nm_v2_compute_a740_pvtmem_layout(fsFn->_pvtmemSizeBytes, fsFn->_pvtmemPerWave,",
    "        if (!nm_v2_compute_a740_pvtmem_layout(fsFn->_pvtmemSizeBytes, &perItem, &perSp, &totalBo) ||",
    "        const BOOL isA830Fs = ((st->_devInfo.chip_id >> 24) == 0x44u);\n"
    "        if (!nm_v2_compute_a740_pvtmem_layout(fsFn->_pvtmemSizeBytes, fsFn->_pvtmemPerWave, isA830Fs, &perItem, &perSp, &totalBo) ||",
    "NMV2 FS pvtmem caller",
)

# 2b. g20r3 normalizeMetalFileURL in newLibraryWithURL:error:
patch_once(
    mm,
    "// W51-S21 g20r3: normalize schemeless /System/... URLs used by Espresso/CoreML/Vision",
    "- (id<MTLLibrary>)newLibraryWithURL:(NSURL *)url error:(NSError **)error {\n"
    "    if (!url) {\n"
    "        if (error) *error = nm_make_error(NM_V2_ERR_INVALID_ARG, @\"metallib URL is nil\");\n"
    "        return nil;\n"
    "    }\n"
    "    NSData *data = [NSData dataWithContentsOfURL:url options:NSDataReadingMappedIfSafe error:error];",
    "- (id<MTLLibrary>)newLibraryWithURL:(NSURL *)url error:(NSError **)error {\n"
    "    if (!url) {\n"
    "        if (error) *error = nm_make_error(NM_V2_ERR_INVALID_ARG, @\"metallib URL is nil\");\n"
    "        return nil;\n"
    "    }\n"
    "    // W51-S21 g20r3: normalize schemeless /System/... URLs used by Espresso/CoreML/Vision\n"
    "    if (!url.isFileURL && url.scheme.length == 0) {\n"
    "        NSString *rawPath = url.absoluteString;\n"
    "        if (rawPath.length > 0 && [rawPath hasPrefix:@\"/\"]) {\n"
    "            url = [NSURL fileURLWithPath:rawPath];\n"
    "        }\n"
    "    }\n"
    "    NSData *data = [NSData dataWithContentsOfURL:url options:NSDataReadingMappedIfSafe error:error];",
    "NMV2 g20r3 normalizeMetalFileURL",
)

# 2c. g31 CIKernelMetalLib.h + additionalCompilerArguments + nil macro + maxTg
patch_once(
    mm,
    "// W51-S21 g31: CoreImage additionalCompilerArguments & CIKernelMetalLib runtime defines",
    "static NSString *nm_v2_msl_compile_args(MTLCompileOptions *options, NSString **outCacheKeyArgs) {",
    "static NSString *nm_v2_msl_compile_args(MTLCompileOptions *options, NSString **outCacheKeyArgs, NSString *source = nil) {\n"
    "    // W51-S21 g31: CoreImage additionalCompilerArguments & CIKernelMetalLib runtime defines",
    "NMV2 g31 nm_v2_msl_compile_args signature",
)
patch_once(
    mm,
    "__BUILDING_RUNTIME_COMPILE_HEADER__",
    "        for (NSString *name in sortedKeys) {\n"
    "            NSObject *val = macros[name];\n"
    "            if (!name || !val) continue;\n"
    "            [args addObject:nm_v2_msl_quote_arg([NSString stringWithFormat:@\"-D%@=%@\", name, val])];\n"
    "        }\n"
    "    }\n"
    "    if (outCacheKeyArgs) {",
    "        for (NSString *name in sortedKeys) {\n"
    "            NSObject *val = macros[name];\n"
    "            if (!name.length) continue;\n"
    "            if (!val || [val isKindOfClass:[NSNull class]])\n"
    "                [args addObject:nm_v2_msl_quote_arg([NSString stringWithFormat:@\"-D%@\", name])];\n"
    "            else\n"
    "                [args addObject:nm_v2_msl_quote_arg([NSString stringWithFormat:@\"-D%@=%@\", name, val])];\n"
    "        }\n"
    "    }\n"
    "    if (options) {\n"
    "        const SEL visSel = sel_registerName(\"compileSymbolVisibility\");\n"
    "        if ([options respondsToSelector:visSel] && ((NSInteger (*)(id, SEL))objc_msgSend)(options, visSel) == 1)\n"
    "            [args addObject:@\"-fvisibility=hidden\"];\n"
    "        const SEL maxTgSel = sel_registerName(\"maxTotalThreadsPerThreadgroup\");\n"
    "        if ([options respondsToSelector:maxTgSel]) {\n"
    "            const NSUInteger maxTg = ((NSUInteger (*)(id, SEL))objc_msgSend)(options, maxTgSel);\n"
    "            if (maxTg > 0) [args addObject:[NSString stringWithFormat:@\"-fmax-total-threads-per-threadgroup=%lu\", (unsigned long)maxTg]];\n"
    "        }\n"
    "        const SEL extraSel = sel_registerName(\"additionalCompilerArguments\");\n"
    "        NSString *extraStr = nil;\n"
    "        if ([options respondsToSelector:extraSel]) {\n"
    "            id rawExtra = ((id (*)(id, SEL))objc_msgSend)(options, extraSel);\n"
    "            if ([rawExtra isKindOfClass:[NSString class]] && ((NSString *)rawExtra).length > 0 && ((NSString *)rawExtra).length <= 4096) {\n"
    "                extraStr = (NSString *)rawExtra;\n"
    "                [args addObject:extraStr];\n"
    "            }\n"
    "        }\n"
    "        if (source.length > 0 &&\n"
    "            (!extraStr || ![extraStr containsString:@\"__BUILDING_RUNTIME_COMPILE_HEADER__\"]) &&\n"
    "            [source containsString:@\"#define CIKERNELMETALLIB_H\"] &&\n"
    "            [source containsString:@\"#define CIKERNELMETALLIBPRIVATE_H\"] &&\n"
    "            [source containsString:@\"#ifndef __BUILDING_RUNTIME_COMPILE_HEADER__\"]) {\n"
    "            [args addObject:@\"-D_BUILDING_CORE_IMAGE_LIB_=1\"];\n"
    "            [args addObject:@\"-D__BUILDING_RUNTIME_COMPILE_HEADER__=1\"];\n"
    "        }\n"
    "    }\n"
    "    if (outCacheKeyArgs) {",
    "NMV2 g31 CoreImage compile args & defines",
)
patch_once(
    mm,
    "nm_v2_msl_compile_args(options, &cacheKeyArgs, source);",
    "        NSString *compileArgs = nm_v2_msl_compile_args(options, &cacheKeyArgs);",
    "        NSString *compileArgs = nm_v2_msl_compile_args(options, &cacheKeyArgs, source);",
    "NMV2 g31 pass source to nm_v2_msl_compile_args",
)
patch_once(
    mm,
    "// W51-S21 g31: allow maxTotalThreadsPerThreadgroup in-process",
    "    if ([options respondsToSelector:@selector(maxTotalThreadsPerThreadgroup)] &&\n"
    "        options.maxTotalThreadsPerThreadgroup != 0) {\n"
    "        return NO;\n"
    "    }",
    "    // W51-S21 g31: allow maxTotalThreadsPerThreadgroup in-process (forwarded in nm_v2_msl_compile_args)",
    "NMV2 g31 allow maxTotalThreadsPerThreadgroup in-process",
)

# =============================================================================
# 3. Compile NativeAdrenoMetalV2_arm64.o + Link + Strip + 4K Codesign W51-S21
# =============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()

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

rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
pm4_lib = OUT20 / "libpm4_a740_arm64.a"
air_lib = BASE / "_out_w51s14ab/libair_to_nir_arm64.a"
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]

bundle_dir = OUT / "NativeAdrenoMetalV2_w51s21.bundle"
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
print("W51S21_SUMMARY:", json.dumps(summary), flush=True)
