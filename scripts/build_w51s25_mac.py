#!/usr/bin/env python3
"""Build W51-S25 on CiscoMac (Goal 2 Wave A + Wave B Metal/Mesa deltas on top of W51-S24):
  1. Mesa 26.2 IR3:
     - ir3_nir.c: cap nm_hoist_one_imul_group 24u -> 8u (Redline #3 / 02-* Risk #4)
     - ir3_ra.c: g16 ALIGN_POT(limit->full, 2 * 4) (Mesa 93cf589e)
     - ir3.h: g16 is_ss_producer / is_sy_producer (!is_local_atomic)
     - ir3_sched.c: g19 T19-1 a0.x/a1.x write splitting (LF-normalized, clean apply only)
  2. cpp/air-to-nir/src/ir3_pipeline.cpp:
     - Tighten A830 wide-FP32 unroll_k=2 brake 14u -> 10u (keeps NM_AIR_OPT_UNROLL4=0 / UNROLL4_RO=0)
  3. cpp/pm4-a740/src/ib_writer.cpp:
     - Fix L1033 (is_a750() || is_a830()) && want_uche_clean
  4. rust/metal-plan/src/batch_builder.rs + rust/native-metal-v2-ffi/src/lib.rs:
     - Narrow use_resource hazard stage from COMPUTE|ALL_COMMANDS -> VERTEX|FRAGMENT|COMPUTE
     - Coalesce per-resource compute hazards in DispatchCompute into <= 1 NM_CMD_BARRIER
     - NM_V2_WAIT_SPIN_US default 45 us (opt-out =0) with 8-iter elapsed check (kills +97 us PSCI c4 wake!)
  5. objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm:
     - NM_V2_DIRECT_WAIT (default ON, opt-out =0): bypass _rtCompletionExecutor thread hop + _waitCond
     - NM_V2_INLINE_COMPUTE_MAX_OPS=128 (pure compute inline threshold; strictly NO X1E_WS_ASYNC_COMMIT!)
     - Hoist cbInlineSafeWaits lock: skip NMV2_LOCK(cb) when !cb->_hasEventWaits
     - Wave B Widget 4-corner bleed fix: nm_v2_single_sample_enabled honors NB_SINGLE_SAMPLE + auto-YES for WidgetRenderer*/*Widget*
     - simdgroup_matrix_8x8 TEW: (_reflectFlags & NM_AIR_REFL_USES_SIMDGROUP_MATRIX) ? 32 : (_threadsizeMode ? 128 : 64)
     - Expose _nmv2StatsString on NMV2ComputePipelineState for real-time fullRegs/halfRegs/maxWaves/threadsizeMode logging!
"""
import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
TP = BASE / "tier2_patches"
OUT24B = BASE / "_out_w51s24b"
OUT = BASE / "_out_w51s25"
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


# Backup W51-S24 diffs first
bak24 = BASE / "_backup_w51s24"
bak24.mkdir(exist_ok=True)
if not (bak24 / "NativeMetal_w51s24.diff").exists():
    (bak24 / "NativeMetal_w51s24.diff").write_text(
        subprocess.check_output(["git", "-C", str(ROOT), "diff"], text=True), encoding="utf-8"
    )
    (bak24 / "mesa262_w51s24.diff").write_text(
        subprocess.check_output(["git", "-C", str(MESA), "diff"], text=True), encoding="utf-8"
    )

# =============================================================================
# 1. Mesa 26.2 IR3 (Redline #3 imul cap + g16 RA/SS/SY + g19 T19-1 ir3_sched.c)
# =============================================================================
ir3_dir = MESA / "src/freedreno/ir3"
patch_once(
    ir3_dir / "ir3_nir.c",
    "for (unsigned iter = 0; iter < 8u; iter++)",
    "         for (unsigned iter = 0; iter < 24u; iter++) {",
    "         for (unsigned iter = 0; iter < 8u; iter++) {",
    "ir3_nir.c cap nm_hoist_one_imul_group 24u -> 8u (Redline #3)",
)
patch_once(
    ir3_dir / "ir3_ra.c",
    "limit->full = ALIGN_POT(limit->full, 2 * 4);",
    "   /* Account for the base register, which needs to be available everywhere. */\n"
    "   limit->full += 2;",
    "   /* Account for the base register, which needs to be available everywhere. */\n"
    "   limit->full += 2;\n"
    "   /* g16 / Mesa 93cf589e: align full register limit to 2 vec4 granularity */\n"
    "   limit->full = ALIGN_POT(limit->full, 2 * 4);",
    "ir3_ra.c g16 ALIGN_POT(limit->full, 8)",
)
patch_once(
    ir3_dir / "ir3.h",
    "is_local_atomic(instr->opc);",
    """static inline bool
is_ss_producer(struct ir3_instruction *instr)
{
   foreach_dst (dst, instr) {
      if (dst->flags & (IR3_REG_SHARED | IR3_REG_UNIFORM))
         return true;
   }

   if (instr->block->in_early_preamble && writes_addr1(instr))
      return true;

   return is_sfu(instr) || is_local_mem_load(instr) || instr->opc == OPC_SHFL;
}""",
    """static inline bool
is_ss_producer(struct ir3_instruction *instr)
{
   if (is_alu(instr)) {
      foreach_dst (dst, instr) {
         if (dst->flags & (IR3_REG_SHARED | IR3_REG_UNIFORM))
            return true;
      }
   }

   if (instr->block->in_early_preamble && writes_addr1(instr))
      return true;

   return is_sfu(instr) || is_local_mem_load(instr) || instr->opc == OPC_SHFL ||
          ((instr->opc == OPC_RESINFO || instr->opc == OPC_RESBASE) &&
           !(instr->dsts_count > 0 && (instr->dsts[0]->flags & IR3_REG_DUMMY))) ||
          is_local_atomic(instr->opc);
}""",
    "ir3.h g16 is_ss_producer (local_atomic + resinfo + alu-gated shared)",
)
patch_once(
    ir3_dir / "ir3.h",
    "(is_atomic(instr->opc) && !is_local_atomic(instr->opc));",
    """static inline bool
is_sy_producer(struct ir3_instruction *instr)
{
   return is_tex_or_prefetch(instr) ||
      (is_load(instr) && !is_local_mem_load(instr)) ||
      is_atomic(instr->opc);
}""",
    """static inline bool
is_sy_producer(struct ir3_instruction *instr)
{
   return is_tex_or_prefetch(instr) ||
      (is_load(instr) && !is_local_mem_load(instr)) ||
      (is_atomic(instr->opc) && !is_local_atomic(instr->opc));
}""",
    "ir3.h g16 is_sy_producer (!is_local_atomic)",
)

# g19 T19-1: apply ONLY the ir3_sched.c part of g19 (LF-normalized) if dry-run passes!
g19_p = TP / "g19-v58-turnip-ir3-sched-preamble.patch"
if g19_p.is_file() and "addr0_scheduled_uses" not in (ir3_dir / "ir3_sched.c").read_text("utf-8"):
    g19_txt = g19_p.read_text("utf-8").replace("\r\n", "\n")
    sched_part = g19_txt.split("\n--- a/src/freedreno/ir3/ir3_nir_opt_preamble.c")[0] + "\n"
    sched_patch = TP / "_g19_ir3_sched_only.patch"
    sched_patch.write_text(sched_part, encoding="utf-8")
    r_chk = subprocess.run(["patch", "-p1", "--dry-run", "--fuzz=3", "-i", str(sched_patch)], cwd=str(MESA), capture_output=True, text=True)
    if r_chk.returncode == 0:
        subprocess.run(["patch", "-p1", "--fuzz=3", "-N", "-i", str(sched_patch)], cwd=str(MESA), check=True)
        print("[PATCHED] ir3_sched.c g19 T19-1 a0.x/a1.x write splitting", flush=True)
    else:
        print(f"[SKIP-NOTE] ir3_sched.c g19 T19-1 dry-run rc={r_chk.returncode} (logged for Goal 4)", flush=True)
else:
    print("[OK] ir3_sched.c g19 check complete", flush=True)

print("[BUILD] Rebuilding Mesa 26.2 IR3 libs via ninja...", flush=True)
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
# 2. cpp/air-to-nir/src/ir3_pipeline.cpp: A830 wide-FP32 unroll_k=2 brake 14u -> 10u
# =============================================================================
patch_once(
    ROOT / "cpp/air-to-nir/src/ir3_pipeline.cpp",
    "if (has_wide_ro_load && loop_nonconst_cnt >= 10u && s_wide_factor == 2u)",
    "                if (has_wide_ro_load && loop_nonconst_cnt >= 14u && s_wide_factor == 2u) {",
    "                if (has_wide_ro_load && loop_nonconst_cnt >= 10u && s_wide_factor == 2u) {",
    "ir3_pipeline.cpp tighten wide-FP32 unroll_k=2 brake 14u -> 10u (Redline #3)",
)

# =============================================================================
# 3. cpp/pm4-a740/src/ib_writer.cpp: L1033 (is_a750() || is_a830())
# =============================================================================
patch_once(
    ROOT / "cpp/pm4-a740/src/ib_writer.cpp",
    "(invalidate_reads || ((is_a750() || is_a830()) && want_uche_clean))",
    "        (invalidate_reads || (is_a750() && want_uche_clean)) &&",
    "        (invalidate_reads || ((is_a750() || is_a830()) && want_uche_clean)) &&",
    "ib_writer.cpp L1033 A830 UCHE invalidate parity",
)

# =============================================================================
# 4. Rust: batch_builder.rs (stage narrow + coalesced compute hazard) + lib.rs (WAIT_SPIN=45 us)
# =============================================================================
bb_rs = ROOT / "rust/metal-plan/src/batch_builder.rs"
patch_once(
    bb_rs,
    "stage_mask::VERTEX | stage_mask::FRAGMENT | stage_mask::COMPUTE, // W51-S25",
    "                        stage_mask::COMPUTE | stage_mask::ALL_COMMANDS,\n"
    "                        access_mask,",
    "                        stage_mask::VERTEX | stage_mask::FRAGMENT | stage_mask::COMPUTE, // W51-S25\n"
    "                        access_mask,",
    "batch_builder.rs narrow use_resource hazard stage",
)
# Replace BOTH DispatchCompute & DispatchComputeIndirect (2 identical blocks)
bb_txt = bb_rs.read_text("utf-8")
old_cs_blk = """                    if let Some(pool) = bindless_pool {
                        let idx = ensure_res(pool, &mut resources, res_index_by_id)?;
                        bindless_va = resources[idx as usize].gpu_addr.va;
                        bindless_ridx = Some(idx);
                        emit_barrier_if_needed(
                            hazards,
                            &mut commands,
                            cur_pass_id,
                            cur_pass_unsplittable,
                            pool,
                            stage_mask::COMPUTE,
                            ACCESS_READ,
                        );
                    }
                    bound_indices.clear();
                    for &(tok, mask) in bound_resources {
                        let ridx = ensure_res(tok, &mut resources, res_index_by_id)?;
                        bound_indices.push((ridx, mask));
                        emit_barrier_if_needed(
                            hazards,
                            &mut commands,
                            cur_pass_id,
                            cur_pass_unsplittable,
                            tok,
                            stage_mask::COMPUTE,
                            mask,
                        );
                    }"""
new_cs_blk = """                    // W51-S25: coalesce per-resource compute hazards into <= 1 NM_CMD_BARRIER
                    let mut coal_need = false;
                    let mut coal_flush = false;
                    let mut coal_inv = false;
                    let mut coal_src: u32 = 0;
                    let mut coal_dst: u32 = 0;
                    let mut coal_hints: u64 = 4u64;
                    let mut accum_cs = |haz: &mut HazardTracker, tok: NmResourceToken, acc: u32| {
                        if let Some(req) = haz.record_access(registry, tok, stage_mask::COMPUTE, acc) {
                            coal_need = true;
                            coal_flush |= req.flush_gpu_writes;
                            coal_inv |= req.invalidate_gpu_reads;
                            coal_src |= req.src_stages;
                            coal_dst |= req.dst_stages;
                            if let Ok(m) = registry.get_live(tok) {
                                let is_buf = tok.kind == native_metal_schema::ResourceKind::Buffer as u16
                                    && m.root_token.kind == native_metal_schema::ResourceKind::Buffer as u16
                                    && !m.root_is_heap;
                                if !is_buf {
                                    coal_hints = (coal_hints & !4u64) | 1u64;
                                    if m.descriptor.layout == native_metal_schema::ResourceLayout::Ubwc4 as u16 {
                                        coal_hints |= 2u64;
                                    }
                                }
                            } else {
                                coal_hints = (coal_hints & !4u64) | 1u64;
                            }
                        }
                    };
                    if let Some(pool) = bindless_pool {
                        let idx = ensure_res(pool, &mut resources, res_index_by_id)?;
                        bindless_va = resources[idx as usize].gpu_addr.va;
                        bindless_ridx = Some(idx);
                        accum_cs(hazards, pool, ACCESS_READ);
                    }
                    bound_indices.clear();
                    for &(tok, mask) in bound_resources {
                        let ridx = ensure_res(tok, &mut resources, res_index_by_id)?;
                        bound_indices.push((ridx, mask));
                        accum_cs(hazards, tok, mask);
                    }
                    if coal_need {
                        let mut flg = if cur_pass_unsplittable {
                            command_flags::IN_UNSPLITTABLE_PASS
                        } else {
                            command_flags::SAFE_SPLIT_POINT
                        };
                        if coal_flush { flg |= command_flags::REQUIRES_CACHE_FLUSH; }
                        if coal_inv { flg |= command_flags::REQUIRES_CACHE_INVALIDATE; }
                        commands.push(NmCommandRecord {
                            opcode: CommandOpcode::Barrier as u16,
                            flags: flg,
                            pass_id: cur_pass_id,
                            resource_start: 0,
                            resource_count: 0,
                            payload_offset: 0,
                            payload_bytes: 0,
                            inline_args: [u64::from(coal_src), u64::from(coal_dst), coal_hints, 0, 0],
                        });
                    }"""
if "// W51-S25: coalesce per-resource compute hazards into <= 1 NM_CMD_BARRIER" not in bb_txt:
    assert bb_txt.count(old_cs_blk) == 2, f"Expected 2 CS blocks, got {bb_txt.count(old_cs_blk)}"
    bb_rs.write_text(bb_txt.replace(old_cs_blk, new_cs_blk), encoding="utf-8")
    print("[PATCHED] batch_builder.rs coalesce DispatchCompute & DispatchComputeIndirect barriers (2/2)", flush=True)
else:
    print("[OK] batch_builder.rs coalesce compute barriers already applied", flush=True)

ffi_rs = ROOT / "rust/native-metal-v2-ffi/src/lib.rs"
patch_once(
    ffi_rs,
    ".unwrap_or(45)",
    """                    let spin_us = *SPIN_US.get_or_init(|| {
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
                    }""",
    """                    let spin_us = *SPIN_US.get_or_init(|| {
                        std::env::var("NM_V2_WAIT_SPIN_US")
                            .ok()
                            .and_then(|s| s.parse::<u64>().ok())
                            .unwrap_or(45)
                            .min(500)
                    });
                    if spin_us > 0 {
                        if let Some(sp_ptr) = d.status_page_ptr {
                            let f32v = fence_value as u32;
                            let budget = std::time::Duration::from_micros(spin_us.min(timeout_ns / 1000).max(1));
                            let t0 = std::time::Instant::now();
                            let mut spin_it: u32 = 0;
                            loop {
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
                                spin_it = spin_it.wrapping_add(1);
                                if (spin_it & 7u32) == 0u32 && t0.elapsed() >= budget {
                                    break;
                                }
                                std::hint::spin_loop();
                            }
                        }
                    }""",
    "lib.rs NM_V2_WAIT_SPIN_US=45 default + 8-iter elapsed check",
)

# =============================================================================
# 5. NativeAdrenoMetalV2.mm (NM_V2_DIRECT_WAIT + INLINE_COMPUTE=128 + Widget 1x + TEW + stats)
# =============================================================================
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

# 5a. Wave B Widget 4-corner bleed fix: NB_SINGLE_SAMPLE + auto-YES for WidgetRenderer*/*Widget*
patch_once(
    mm,
    'getenv("NB_SINGLE_SAMPLE")',
    """static inline BOOL nm_v2_single_sample_enabled(void) {
    const char *env = getenv("NATIVE_METAL_SINGLE_SAMPLE");
    return (env != nullptr && env[0] != '\\0' && strcmp(env, "0") != 0) ? YES : NO;
}""",
    """static inline BOOL nm_v2_single_sample_enabled(void) {
    static int sCached = -1;
    if (__builtin_expect(sCached >= 0, 1)) return sCached != 0;
    const char *env = getenv("NATIVE_METAL_SINGLE_SAMPLE");
    if (env != nullptr && env[0] != '\\0') {
        sCached = (strcmp(env, "0") != 0) ? 1 : 0;
        return sCached != 0;
    }
    // Wave B (nx789j t57): honor NB_SINGLE_SAMPLE and auto-enable 1x for WidgetRenderer* / *Widget*
    // to eliminate MSAA resolve 4-corner bleed on rounded widget masks.
    const char *nb = getenv("NB_SINGLE_SAMPLE");
    if (nb != nullptr && nb[0] != '\\0') {
        sCached = (strcmp(nb, "0") != 0) ? 1 : 0;
        return sCached != 0;
    }
    const char *prog = getprogname();
    if (prog && (strncmp(prog, "WidgetRenderer", 14) == 0 || strstr(prog, "Widget") != nullptr)) {
        sCached = 1;
        return YES;
    }
    sCached = 0;
    return NO;
}""",
    "NativeAdrenoMetalV2.mm WidgetRenderer* 1x single-sample (4-corner bleed fix)",
)

# 5b. simdgroup_matrix_8x8 TEW + _nmv2StatsString introspection
patch_once(
    mm,
    "NM_AIR_REFL_USES_SIMDGROUP_MATRIX",
    "- (NSUInteger)threadExecutionWidth { return _threadsizeMode ? 128 : 64; }",
    "- (NSUInteger)threadExecutionWidth {\n"
    "    if (_reflectFlags & NM_AIR_REFL_USES_SIMDGROUP_MATRIX) return 32;\n"
    "    return _threadsizeMode ? 128 : 64;\n"
    "}\n"
    "- (NSString *)_nmv2StatsString {\n"
    "    return [NSString stringWithFormat:@\"full=%u half=%u waves=%u mode=%u pvt=%u instr=%u\",\n"
    "            _fullRegs, _halfRegs, _maxWaves, _threadsizeMode, _pvtmemSizePerItem, _instrlenBlocks];\n"
    "}",
    "NativeAdrenoMetalV2.mm simdgroup_matrix TEW + _nmv2StatsString",
)

# 5c. Direct-wait ivars on NMV2CommandBuffer
patch_once(
    mm,
    "std::atomic<uint8_t> _directWaitState;",
    "    BOOL _x1eInlineSafeWaitsAtCommit;",
    "    BOOL _x1eInlineSafeWaitsAtCommit;\n"
    "    std::atomic<uint8_t> _directWaitState;\n"
    "    uint64_t _directWaitFence;\n"
    "    int32_t _directWaitCommitRc;\n"
    "    BOOL _directWaitAllRetired;\n"
    "    BOOL _directWaitTailCommitOk;\n"
    "    uint64_t _directWaitTailDirectLeaseId;\n"
    "    uint64_t _directWaitTimeoutNs;",
    "NativeAdrenoMetalV2.mm _directWait* ivars",
)

# 5d. Hoist cbInlineSafeWaits lock: skip NMV2_LOCK(cb) when !cb->_hasEventWaits
patch_once(
    mm,
    "if (allowSatisfiedWaitInline && preferInline && !hasDirectShadowOverlap &&\n        ![self _isOnSubmitQueue] && cb->_hasEventWaits) {",
    """    if (allowSatisfiedWaitInline && preferInline && !hasDirectShadowOverlap &&
        ![self _isOnSubmitQueue]) {""",
    """    if (allowSatisfiedWaitInline && preferInline && !hasDirectShadowOverlap &&
        ![self _isOnSubmitQueue] && cb->_hasEventWaits) {""",
    "NativeAdrenoMetalV2.mm skip cbInlineSafeWaits lock when !_hasEventWaits",
)

# 5e. NM_V2_DIRECT_WAIT arming in _executeCommitOnSubmitQueue (else if submittedFence != 0)
patch_once(
    mm,
    "static const BOOL sDirectWaitEnabled =",
    """    } else if (submittedFence != 0 && st && st->_dev) {
        if (st->_completionQueue) {
            [st _dispatchCompletion:^{""",
    """    } else if (submittedFence != 0 && st && st->_dev) {
        if (st->_completionQueue) {
            static const BOOL sDirectWaitEnabled = []() -> BOOL {
                const char *e = getenv("NM_V2_DIRECT_WAIT");
                return !e || !e[0] || e[0] != '0';
            }();
            BOOL canDirectWait = NO;
            if (sDirectWaitEnabled && !hasAnyPresent &&
                st->_pendingDeferredPresents.load(std::memory_order_acquire) == 0u) {
                NMV2_LOCK(self) {
                    canDirectWait =
                        (_completedHandlers.count == 0 &&
                         _scheduledHandlers.count == 0 &&
                         _pendingEventSignals.count == 0 &&
                         _presentedDrawables.count == 0);
                }
            }
            if (canDirectWait) {
                _directWaitFence = submittedFence;
                _directWaitCommitRc = commitRc;
                _directWaitAllRetired = allSubmittedFencesRetired;
                _directWaitTailCommitOk = tailCommitOk;
                _directWaitTailDirectLeaseId = tailDirectLeaseId;
                _directWaitTimeoutNs = remainingWaitNs();
                _directWaitState.store(1u, std::memory_order_release);
            }
            const BOOL armedDirectWait = canDirectWait;
            [st _dispatchCompletion:^{
                if (armedDirectWait) {
                    uint8_t expected = 1u;
                    if (!self->_directWaitState.compare_exchange_strong(expected, 2u, std::memory_order_acq_rel)) {
                        return;
                    }
                }""",
    "NativeAdrenoMetalV2.mm NM_V2_DIRECT_WAIT arming",
)

# 5f. NM_V2_DIRECT_WAIT inline caller-thread wait in waitUntilCompleted
patch_once(
    mm,
    "if (_directWaitState.compare_exchange_strong(expected, 2u, std::memory_order_acq_rel)) {",
    """- (void)waitUntilCompleted {
    if ([self status] < MTLCommandBufferStatusCommitted) {
        if (_queue) {
            [_queue _commitBuffer:self preferInline:YES];
        } else {
            [self commit];
        }
    }
    [self _ensureSubmittedIfOnSubmitQueue];
    NMV2DeviceState *st = nm_v2_state(_device);
    const BOOL onPresentQ = (st && dispatch_get_specific(&kNMV2PresentQueueKey) == (__bridge void *)st);""",
    """- (void)waitUntilCompleted {
    if ([self status] < MTLCommandBufferStatusCommitted) {
        if (_queue) {
            [_queue _commitBuffer:self preferInline:YES];
        } else {
            [self commit];
        }
    }
    [self _ensureSubmittedIfOnSubmitQueue];
    NMV2DeviceState *st = nm_v2_state(_device);
    if (st && st->_dev) {
        uint8_t expected = 1u;
        if (_directWaitState.compare_exchange_strong(expected, 2u, std::memory_order_acq_rel)) {
            const int32_t wrc = nm_v2_wait_fence(st->_dev, _directWaitFence, _directWaitTimeoutNs);
            const BOOL tailRetired = (wrc == NM_V2_OK);
            const int32_t finalRc = (wrc == NM_V2_ERR_TIMEOUT)
                ? NM_V2_ERR_TIMEOUT
                : ((_directWaitCommitRc != NM_V2_OK) ? _directWaitCommitRc : wrc);
            [self _completeWithWaitCode:finalRc
                           fenceRetired:(_directWaitAllRetired && tailRetired)
                            deviceState:st
                        tailShadowSyncs:nil
                   tailReservationsHeld:NO
                           tailCommitOk:_directWaitTailCommitOk
                      tailDirectLeaseId:_directWaitTailDirectLeaseId];
            return;
        }
    }
    const BOOL onPresentQ = (st && dispatch_get_specific(&kNMV2PresentQueueKey) == (__bridge void *)st);""",
    "NativeAdrenoMetalV2.mm NM_V2_DIRECT_WAIT caller-thread fast path",
)

# 5g. NM_V2_INLINE_COMPUTE_MAX_OPS=128 (strictly NO X1E_WS_ASYNC_COMMIT!)
patch_once(
    mm,
    "NM_V2_INLINE_COMPUTE_MAX_OPS",
    """        static const uint32_t sInlineMaxOps = []() -> uint32_t {
            const char *e = getenv("NM_V2_INLINE_COMMIT_MAX_OPS");
            return (e && e[0] != '\\0') ? (uint32_t)strtoul(e, nullptr, 10) : 16u;
        }();
        const BOOL isGlQueue = (_queue->_isOpenGLQueue || _queue->_openGLModeEnabled);
        const BOOL hasRotOrShadow = (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);
        const BOOL shouldOffloadAsync =
            _hasGpuCommands && !nm_v2_is_window_server_proc() && !hasRotOrShadow &&
            ((isGlQueue && sGlAsyncCommit) ||
             (!isGlQueue && (_diagDispatchCount + _diagDrawCount) >= sInlineMaxOps));""",
    """        static const uint32_t sInlineMaxOps = []() -> uint32_t {
            const char *e = getenv("NM_V2_INLINE_COMMIT_MAX_OPS");
            return (e && e[0] != '\\0') ? (uint32_t)strtoul(e, nullptr, 10) : 16u;
        }();
        static const uint32_t sInlineComputeMaxOps = []() -> uint32_t {
            const char *e = getenv("NM_V2_INLINE_COMPUTE_MAX_OPS");
            return (e && e[0] != '\\0') ? (uint32_t)strtoul(e, nullptr, 10) : 128u;
        }();
        const BOOL isGlQueue = (_queue->_isOpenGLQueue || _queue->_openGLModeEnabled);
        const BOOL isPureCompute = (_diagDrawCount == 0u && !isGlQueue);
        const uint32_t inlineLimit = isPureCompute ? sInlineComputeMaxOps : sInlineMaxOps;
        const BOOL hasRotOrShadow = (_rotDirtyTextures && _rotDirtyTextures.count > 0) ||
            (_committedShadowWriteRoots && _committedShadowWriteRoots.count > 0);
        const BOOL shouldOffloadAsync =
            _hasGpuCommands && !nm_v2_is_window_server_proc() && !hasRotOrShadow &&
            ((isGlQueue && sGlAsyncCommit) ||
             (!isGlQueue && (_diagDispatchCount + _diagDrawCount) >= inlineLimit));""",
    "NativeAdrenoMetalV2.mm NM_V2_INLINE_COMPUTE_MAX_OPS=128",
)

# Tag version W51-S25
txt = mm.read_text("utf-8")
if "W51-S24" in txt:
    mm.write_text(txt.replace("W51-S24", "W51-S25"), encoding="utf-8")

# =============================================================================
# 6. Rebuild air-to-nir + pm4-a740 + Rust FFI + NativeAdrenoMetalV2.mm -> W51-S25.bundle
# =============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 6a. Rebuild ir3_pipeline.o and repack libair_to_nir_arm64.a
air_obj_dir = OUT / "air_obj"
air_obj_dir.mkdir(exist_ok=True)
for o in (OUT24B / "air_obj").glob("*.o"):
    shutil.copy2(o, air_obj_dir / o.name)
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
subprocess.run([
    CLANGXX, *COMMON_FLAGS, "-std=c++20",
    "-DHAVE_FUNC_ATTRIBUTE_PACKED=1", "-DNM_AIR_HAS_MESA=1",
    *air_incs, "-c", str(ROOT / "cpp/air-to-nir/src/ir3_pipeline.cpp"),
    "-o", str(air_obj_dir / "ir3_pipeline.o"),
], check=True)
air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists(): air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *map(str, sorted(air_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# 6b. Rebuild Rust FFI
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

# 6c. Rebuild pm4-a740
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

# 6d. Compile NativeAdrenoMetalV2.mm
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

# 6e. Link + strip + 4K codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s25.bundle"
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
summary = {"stage": "W51-S25-Goal2-WaveAB", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S25_SUMMARY:", json.dumps(summary), flush=True)
