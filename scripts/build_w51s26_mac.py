#!/usr/bin/env python3
"""Build W51-S26 (Goal 3 Wave A+ Community Unmerged Gems) on CiscoMac:
  1. FoXLinne 04ad3d3: flat iOS/iPadOS /System/Library/Frameworks/CoreImage.framework/Headers first
  2. Allenwdk bff85b2d: nir_opt_large_constants(nir, glsl_get_vec4_size_align_bytes, 32) before nir_opt_copy_prop_vars
  3. FoXLinne e907ca74: _prepareTier2ForShader: pre-init Tier-2 indirect texture heaps + error-checked bindless bind
  4. FoXLinne f9f22527 + 68a1d622: CoreImage stitched destination argument (18/29) + NMV2Function bindings API
  5. FoXLinne f3cfc3ec: upgrade newLibraryWithURL: schemeless absolute path normalization via url.path
  6. Allenwdk e6776b40: prune_unwritten_device_buffer_access() in air_to_nir.cpp + disjoint slab subrange
     tracking in rust/metal-plan/src/resource.rs (get_any_by_id) & native-metal-v2-ffi/src/lib.rs (nm_v2_batch_has_write_to)
  7. FoXLinne 6c3758dd: describe_failed_operation() + nm_pm4_a740_last_error_detail() in pm4-a740 emitter
  (Step 0 confirmed already present in W51-S25b: Allenwdk 88bbbe42 GL [-1,1] Z-clip & f385ebe0 Tier-2 default ON.)
"""
import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_SRC = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT25 = BASE / "_out_w51s25"
OUT = BASE / "_out_w51s26"
OUT.mkdir(parents=True, exist_ok=True)

def patch_once(path: pathlib.Path, marker: str, old: str, new: str, label: str):
    txt = path.read_text("utf-8")
    if marker in txt:
        print(f"[OK] {label} already applied", flush=True)
        return
    cnt = txt.count(old)
    assert cnt == 1, f"{label}: expected 1 match in {path.name}, got {cnt}"
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"[PATCHED] {label}", flush=True)

# =============================================================================
# 1. Allenwdk bff85b2d: nir_opt_large_constants before nir_opt_copy_prop_vars
# =============================================================================
ir3_pipe = ROOT / "cpp/air-to-nir/src/ir3_pipeline.cpp"
patch_once(
    ir3_pipe,
    "nir_opt_large_constants(nir, glsl_get_vec4_size_align_bytes, 32)",
    """    nir_opt_deref(nir);
    nir_opt_find_array_copies(nir);
    nir_opt_copy_prop_vars(nir);
    nir_opt_dead_write_vars(nir);
    nir_split_var_copies(nir);
    nir_lower_var_copies(nir);
    nir_opt_copy_prop_vars(nir);
    nir_opt_combine_stores(nir, nir_var_all);
    nir_lower_vars_to_ssa(nir);
    nir_remove_dead_variables(nir, nir_var_function_temp, nullptr);""",
    """    nir_opt_deref(nir);
    nir_lower_vars_to_ssa(nir);
    nir_remove_dead_variables(nir, nir_var_function_temp, nullptr);
    if (!exec_list_is_empty(&nir_shader_get_entrypoint(nir)->locals)) {
        // W51-S26 (Allenwdk bff85b2d): lift large constant locals before quadratic nir_opt_copy_prop_vars
        if (nir_opt_large_constants(nir, glsl_get_vec4_size_align_bytes, 32)) {
            nir_remove_dead_variables(nir, nir_var_function_temp, nullptr);
        }
    }
    if (!exec_list_is_empty(&nir_shader_get_entrypoint(nir)->locals)) {
        nir_opt_find_array_copies(nir);
        nir_opt_copy_prop_vars(nir);
        nir_opt_dead_write_vars(nir);
        nir_split_var_copies(nir);
        nir_lower_var_copies(nir);
        nir_opt_copy_prop_vars(nir);
        nir_opt_combine_stores(nir, nir_var_all);
        nir_lower_vars_to_ssa(nir);
        nir_remove_dead_variables(nir, nir_var_function_temp, nullptr);
    }""",
    "ir3_pipeline.cpp Allenwdk bff85b2d nir_opt_large_constants",
)

# =============================================================================
# 2. Allenwdk e6776b40 (Part 1): prune_unwritten_device_buffer_access in air_to_nir.cpp
# =============================================================================
air_cpp = ROOT / "cpp/air-to-nir/src/air_to_nir.cpp"
atxt = air_cpp.read_text("utf-8")
if "prune_unwritten_device_buffer_access()" not in atxt:
    old_member = "    std::unordered_set<uint64_t> recorded_bindings_;"
    new_member = """    std::unordered_set<uint64_t> recorded_bindings_;
    std::unordered_set<uint32_t> written_ssbo_slots_;
    bool has_global_store_ = false;

    void prune_unwritten_device_buffer_access() {
        // W51-S26 (Allenwdk e6776b40): strip unwritten NM_AIR_ACCESS_WRITE from read-only device buffers
        if (has_global_store_) return;
        for (auto &b : meta_.bindings) {
            if (b.kind == NM_AIR_BIND_BUFFER_DEVICE &&
                (b.access & NM_AIR_ACCESS_WRITE) != 0u &&
                written_ssbo_slots_.count(b.desc_slot) == 0u) {
                b.access = (b.access & ~static_cast<uint32_t>(NM_AIR_ACCESS_WRITE)) |
                           static_cast<uint32_t>(NM_AIR_ACCESS_READ);
            }
        }
    }"""
    assert atxt.count(old_member) == 1
    atxt = atxt.replace(old_member, new_member, 1)

    # Call prune_unwritten_device_buffer_access() right before both out.status = NM_AIR_OK;
    assert atxt.count("        out.status = NM_AIR_OK;\n") == 2
    atxt = atxt.replace(
        "        out.status = NM_AIR_OK;\n",
        "        prune_unwritten_device_buffer_access();\n        out.status = NM_AIR_OK;\n",
    )

    # Mark global stores / global atomics
    for pat in (
        "_nir_build_store_global(&b_,",
        "_nir_build_global_atomic(&b_,",
        "_nir_build_global_atomic_swap(&b_,",
    ):
        lines = atxt.splitlines(keepends=True)
        out_lines = []
        hits = 0
        for line in lines:
            if pat in line:
                indent = line[:len(line) - len(line.lstrip())]
                out_lines.append(f"{indent}has_global_store_ = true;\n")
                hits += 1
            out_lines.append(line)
        assert hits >= 1, f"Expected >=1 hits for {pat}"
        atxt = "".join(out_lines)

    # Mark SSBO stores / SSBO atomics (check ptr.desc_slot in scope)
    for pat in (
        "_nir_build_store_ssbo(&b_,",
        "_nir_build_ssbo_atomic(&b_,",
        "_nir_build_ssbo_atomic_swap(&b_,",
    ):
        lines = atxt.splitlines(keepends=True)
        out_lines = []
        hits = 0
        for line in lines:
            if pat in line:
                indent = line[:len(line) - len(line.lstrip())]
                out_lines.append(f"{indent}written_ssbo_slots_.insert(ptr.desc_slot);\n")
                hits += 1
            out_lines.append(line)
        assert hits >= 1, f"Expected >=1 hits for {pat}"
        atxt = "".join(out_lines)

    air_cpp.write_text(atxt, encoding="utf-8")
    print("[PATCHED] air_to_nir.cpp Allenwdk e6776b40 prune_unwritten_device_buffer_access", flush=True)
else:
    print("[OK] air_to_nir.cpp prune_unwritten_device_buffer_access already applied", flush=True)

# =============================================================================
# 3. Allenwdk e6776b40 (Part 2): disjoint slab subranges in Rust resource.rs + lib.rs
# =============================================================================
res_rs = ROOT / "rust/metal-plan/src/resource.rs"
patch_once(
    res_rs,
    "pub fn get_any_by_id(",
    """    #[inline]
    pub fn get_any(&self, token: NmResourceToken) -> Option<&ManagedResource> {
        self.resources
            .get(&token.id)
            .filter(|r| r.descriptor.token == token)
    }""",
    """    #[inline]
    pub fn get_any(&self, token: NmResourceToken) -> Option<&ManagedResource> {
        self.resources
            .get(&token.id)
            .filter(|r| r.descriptor.token == token)
    }

    #[inline]
    pub fn get_any_by_id(&self, token_id: u64) -> Option<&ManagedResource> {
        self.resources.get(&token_id)
    }""",
    "resource.rs Allenwdk e6776b40 get_any_by_id",
)

ffi_rs = ROOT / "rust/native-metal-v2-ffi/src/lib.rs"
patch_once(
    ffi_rs,
    "g.registry.resources_alias(t, tok)",
    """        let target_root_id = g
            .view_to_root
            .get(&token_id)
            .map(|r| r.id)
            .unwrap_or(token_id);
        let b = unsafe { &*batch };
        let Ok(p) = b.plan.lock() else {
            return 0;
        };
        if p.has_write_matching(|tok| {
            let root_id = g.view_to_root.get(&tok.id).map(|r| r.id).unwrap_or(tok.id);
            tok.id == token_id || root_id == target_root_id
        }) {""",
    """        let target_tok = g.registry.get_any_by_id(token_id).map(|r| r.descriptor.token);
        let target_root_id = g
            .view_to_root
            .get(&token_id)
            .map(|r| r.id)
            .unwrap_or(token_id);
        let b = unsafe { &*batch };
        let Ok(p) = b.plan.lock() else {
            return 0;
        };
        if p.has_write_matching(|tok| {
            if tok.id == token_id {
                return true;
            }
            if let Some(t) = target_tok {
                if g.registry.get_any(tok).is_some() {
                    return g.registry.resources_alias(t, tok);
                }
            }
            let root_id = g.view_to_root.get(&tok.id).map(|r| r.id).unwrap_or(tok.id);
            root_id == target_root_id
        }) {""",
    "lib.rs Allenwdk e6776b40 disjoint slab subranges in nm_v2_batch_has_write_to",
)

# =============================================================================
# 4. FoXLinne 6c3758dd: describe_failed_operation + nm_pm4_a740_last_error_detail
# =============================================================================
pm4_h = ROOT / "cpp/pm4-a740/include/pm4_a740/pm4_a740_cabi.h"
patch_once(
    pm4_h,
    "nm_pm4_a740_last_error_detail",
    """int nm_pm4_a740_take_last_failure(char *site_out, size_t site_cap, uint32_t *cmd_index_out,
                                  uint32_t *opcode_out);""",
    """/* Bounded, thread-local description of the preceding emit failure. */
const char *nm_pm4_a740_last_error_detail(void);

int nm_pm4_a740_take_last_failure(char *site_out, size_t site_cap, uint32_t *cmd_index_out,
                                  uint32_t *opcode_out);""",
    "pm4_a740_cabi.h FoXLinne 6c3758dd nm_pm4_a740_last_error_detail decl",
)

pm4_emit = ROOT / "cpp/pm4-a740/src/emitter.cpp"
patch_once(
    pm4_emit,
    "bool describe_failed_operation(",
    """thread_local NmRenderPassBeginPayload g_pm4_last_rp{};
thread_local bool g_pm4_has_rp = false;
} // namespace""",
    """thread_local NmRenderPassBeginPayload g_pm4_last_rp{};
thread_local bool g_pm4_has_rp = false;

// W51-S26 (FoXLinne 6c3758dd): decode geometry only on failure (no client pointers/data).
bool describe_failed_operation(const uint8_t *bytes, size_t len) {
    if (!bytes || len < sizeof(NmCommandBatchHeader)) return false;
    NmCommandBatchHeader hdr{};
    std::memcpy(&hdr, bytes, sizeof(hdr));
    const uint64_t off = uint64_t(hdr.commands_offset) + uint64_t(g_pm4_last_ci) * sizeof(NmCommandRecord);
    if (g_pm4_last_ci >= hdr.command_count || off + sizeof(NmCommandRecord) > len) return false;
    NmCommandRecord cmd{};
    std::memcpy(&cmd, bytes + off, sizeof(cmd));
    const auto *a = cmd.inline_args;
    if (cmd.opcode == NM_CMD_DISPATCH_COMPUTE) {
        std::snprintf(g_pm4_err_detail, sizeof(g_pm4_err_detail),
            "ci=%u op=%u tag=%s groups=%ux%ux%u local=%ux%ux%u last=%ux%ux%u",
            g_pm4_last_ci, cmd.opcode, g_pm4_last_tag,
            uint32_t(a[0]), uint32_t(a[0] >> 32), uint32_t(a[1]),
            uint32_t(a[2]), uint32_t(a[2] >> 32), uint32_t(a[3]),
            uint32_t(a[1] >> 32) & 0xffffu, uint32_t(a[1] >> 48), uint32_t(a[3] >> 32));
        return true;
    }
    if (cmd.opcode == NM_CMD_BLIT_COPY_TEXTURE_TO_BUFFER || cmd.opcode == NM_CMD_BLIT_COPY_BUFFER_TO_TEXTURE) {
        const uint64_t cp_off = uint64_t(hdr.payload_offset) + cmd.payload_offset;
        if (cmd.payload_bytes < sizeof(NmBufferTextureCopyPayload) ||
            cp_off + sizeof(NmBufferTextureCopyPayload) > len) return false;
        NmBufferTextureCopyPayload cp{};
        std::memcpy(&cp, bytes + cp_off, sizeof(cp));
        std::snprintf(g_pm4_err_detail, sizeof(g_pm4_err_detail),
            "ci=%u op=%u tag=%s tex=%ux%u fmt=%u lay=%u origin=%u,%u copy=%ux%u pitch=%u/%u flags=%u",
            g_pm4_last_ci, cmd.opcode, g_pm4_last_tag, cp.tex_width, cp.tex_height,
            cp.pixel_format, cp.tex_layout, cp.origin_x, cp.origin_y, cp.copy_width, cp.copy_height,
            cp.buf_bytes_per_row, cp.tex_bytes_per_row, cp.flags);
        return true;
    }
    return false;
}
} // namespace""",
    "emitter.cpp FoXLinne 6c3758dd describe_failed_operation",
)
patch_once(
    pm4_emit,
    "if (describe_failed_operation(batch_bytes, batch_len))",
    """        if (st != NM_EMIT_OK) {
            if (g_pm4_has_rp) {""",
    """        if (st != NM_EMIT_OK) {
            if (describe_failed_operation(batch_bytes, batch_len)) {
                // Compute or blit failure detail takes precedence over earlier render pass.
            } else if (g_pm4_has_rp) {""",
    "emitter.cpp FoXLinne 6c3758dd wire describe_failed_operation",
)

# =============================================================================
# 5. NativeAdrenoMetalV2.mm: FoXLinne 04ad3d3 + e907ca74 + f9f22527 + 68a1d622 + f3cfc3ec
# =============================================================================
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

# 5a. FoXLinne 04ad3d3: flat iOS/iPadOS CoreImage.framework/Headers first
patch_once(
    mm,
    "/System/Library/Frameworks/CoreImage.framework/Headers/CIKernelMetalLib.h",
    """        if (source.length > 0 &&
            (!extraStr || ![extraStr containsString:@"__BUILDING_RUNTIME_COMPILE_HEADER__"]) &&
            [source containsString:@"#define CIKERNELMETALLIB_H"] &&
            [source containsString:@"#define CIKERNELMETALLIBPRIVATE_H"] &&
            [source containsString:@"#ifndef __BUILDING_RUNTIME_COMPILE_HEADER__"]) {
            [args addObject:@"-D_BUILDING_CORE_IMAGE_LIB_=1"];
            [args addObject:@"-D__BUILDING_RUNTIME_COMPILE_HEADER__=1"];
        }
    }""",
    """        if (source.length > 0 &&
            (!extraStr || ![extraStr containsString:@"__BUILDING_RUNTIME_COMPILE_HEADER__"]) &&
            [source containsString:@"#define CIKERNELMETALLIB_H"] &&
            [source containsString:@"#define CIKERNELMETALLIBPRIVATE_H"] &&
            [source containsString:@"#ifndef __BUILDING_RUNTIME_COMPILE_HEADER__"]) {
            [args addObject:@"-D_BUILDING_CORE_IMAGE_LIB_=1"];
            [args addObject:@"-D__BUILDING_RUNTIME_COMPILE_HEADER__=1"];
        }
        // W51-S26 (FoXLinne 04ad3d3): iOS/iPadOS ships a flat CoreImage.framework/Headers layout.
        const BOOL needsCoreImageHeaders =
            (extraStr && [extraStr containsString:@"_BUILDING_CORE_IMAGE_LIB_"]) ||
            (source && [source containsString:@"CIKernelMetalLib.h"]);
        if (needsCoreImageHeaders) {
            static NSString *sCiInclude = nil;
            static dispatch_once_t sCiOnce;
            dispatch_once(&sCiOnce, ^{
                if (access("/System/Library/Frameworks/CoreImage.framework/Headers/CIKernelMetalLib.h", R_OK) == 0) {
                    sCiInclude = @"-I/System/Library/Frameworks/CoreImage.framework/Headers";
                } else if (access("/System/Library/Frameworks/CoreImage.framework/Versions/A/Headers/CIKernelMetalLib.h", R_OK) == 0) {
                    sCiInclude = @"-I/System/Library/Frameworks/CoreImage.framework/Versions/A/Headers";
                }
            });
            if (sCiInclude) [args addObject:sCiInclude];
        }
    }""",
    "NativeAdrenoMetalV2.mm FoXLinne 04ad3d3 flat CoreImage.framework/Headers",
)

# 5b. FoXLinne f3cfc3ec: upgrade schemeless absolute path normalization to url.path
patch_once(
    mm,
    "[NSURL fileURLWithPath:url.path isDirectory:NO]",
    """    // W51-S25 g20r3: normalize schemeless /System/... URLs used by Espresso/CoreML/Vision
    if (!url.isFileURL && url.scheme.length == 0) {
        NSString *rawPath = url.absoluteString;
        if (rawPath.length > 0 && [rawPath hasPrefix:@"/"]) {
            url = [NSURL fileURLWithPath:rawPath];
        }
    }""",
    """    // W51-S26 (FoXLinne f3cfc3ec + g20r3): normalize schemeless absolute paths (including %20 spaces)
    if (!url.scheme && !url.host && !url.baseURL && [url.path hasPrefix:@"/"]) {
        url = [NSURL fileURLWithPath:url.path isDirectory:NO];
    }""",
    "NativeAdrenoMetalV2.mm FoXLinne f3cfc3ec url.path schemeless metallib",
)

# 5c. FoXLinne f9f22527 + 68a1d622: CoreImage stitched destination argument (18/29) + bindings API
patch_once(
    mm,
    "constexpr NSUInteger valueArgument = 18, structArgument = 29;",
    """                // CoreImage CIKernelReflection::reflect checks arg.type == 28 (or 18) for non-struct
                // value parameters (float/float2/float4/etc.) and drops type == 0 (MTLBindingTypeBuffer),
                // causing CIKernelReflection::consolidate to overflow when consolidating multi-param CIKernels.
                const NSUInteger btype = [mtype isKindOfClass:structCls] ? 0u : 28u;
                id binding = [[bindCls alloc] initWithName:pname ?: @"" type:btype access:0 index:i active:YES arrayLength:1 typeDescription:mtype];""",
    """                // W51-S26 (FoXLinne f9f22527): AIRR function arguments are positional values, not pipeline resources.
                // Match Metal value (18) and struct (29) binding types so CoreImage includes implicit coreimage::Destination.
                constexpr NSUInteger valueArgument = 18, structArgument = 29;
                const NSUInteger btype = [mtype isKindOfClass:structCls] ? structArgument : valueArgument;
                id binding = [[bindCls alloc] initWithName:pname ?: @"" type:btype access:0 index:0 active:NO arrayLength:0 typeDescription:mtype];""",
    "NativeAdrenoMetalV2.mm FoXLinne f9f22527 CoreImage stitch destination (18/29)",
)

patch_once(
    mm,
    "- (NSArray *)bindings { return [self arguments]; }",
    """- (NSArray *)arguments {
    [self _ensureStitchReflection];
    return _stitchArguments ?: @[];
}
- (NSArray *)bindings { return @[]; }""",
    """- (NSArray *)arguments {
    [self _ensureStitchReflection];
    return _stitchArguments ?: @[];
}
- (NSArray *)bindings { return [self arguments]; }""",
    "NativeAdrenoMetalV2.mm FoXLinne 68a1d622 expose stitch params via bindings API",
)

# 5d. FoXLinne e907ca74: _prepareTier2ForShader: pre-init Tier-2 indirect texture heaps
patch_once(
    mm,
    "- (BOOL)_prepareTier2ForShader:",
    """- (void)_freeTier2SmpSlot:(uint32_t)slot;
- (BOOL)_getTier2HeapTokensTex:(NmV2ResourceInfo *)outTex smp:(NmV2ResourceInfo *)outSmp;""",
    """- (void)_freeTier2SmpSlot:(uint32_t)slot;
- (BOOL)_prepareTier2ForShader:(NSData *)code constantOffset:(uint32_t)offsetBytes error:(NSError **)error;
- (BOOL)_getTier2HeapTokensTex:(NmV2ResourceInfo *)outTex smp:(NmV2ResourceInfo *)outSmp;""",
    "NativeAdrenoMetalV2.mm FoXLinne e907ca74 _prepareTier2ForShader decl",
)

# Dedup guard if earlier run inserted _prepareTier2ForShader twice
_t2_blk = """- (BOOL)_prepareTier2ForShader:(NSData *)code constantOffset:(uint32_t)offsetBytes error:(NSError **)error {
    if (_tier2HeapsReady.load(std::memory_order_acquire)) return YES;
    // W51-S26 (FoXLinne e907ca74): Cached AIR reflection omits indirect texture handles.
    // Decode CAT5 bindless descriptor mode and split BASE field once at pipeline creation.
    const uint8_t *bytes = (const uint8_t *)code.bytes;
    const NSUInteger size = offsetBytes ? MIN(code.length, (NSUInteger)offsetBytes) : code.length;
    for (NSUInteger offset = 0; offset + 8 <= size; offset += 8) {
        uint64_t instr;
        memcpy(&instr, bytes + offset, sizeof(instr));
        if ((instr >> 61) != 5u || !(instr & (1ULL << 51))) continue;
        const uint32_t mode = (instr >> 29) & 7u;
        if (mode == 0u || mode == 4u) continue;
        const uint32_t base = (((instr >> 19) & 3u) << 1) | ((instr >> 47) & 1u);
        if (base != 2u && base != 3u) continue;
        NMV2_LOCK_RAW(_tier2HeapLock) {
            if ([self _ensureTier2HeapsLocked]) return YES;
        }
        if (error) *error = nm_make_error(NM_V2_ERR_BACKEND, @"Tier 2 descriptor heap allocation failed");
        return NO;
    }
    return YES;
}
"""
_mm_cur = mm.read_text("utf-8")
while _mm_cur.count(_t2_blk) > 1:
    _mm_cur = _mm_cur.replace(_t2_blk, "", 1)
    mm.write_text(_mm_cur, encoding="utf-8")
    print("[CLEAN] Deduplicated _prepareTier2ForShader impl", flush=True)

patch_once(
    mm,
    "// W51-S26 (FoXLinne e907ca74): Cached AIR reflection omits indirect texture handles.",
    """- (BOOL)_getTier2HeapTokensTex:(NmV2ResourceInfo *)outTex smp:(NmV2ResourceInfo *)outSmp {
    if (!_tier2HeapsReady.load(std::memory_order_acquire)) {""",
    """- (BOOL)_prepareTier2ForShader:(NSData *)code constantOffset:(uint32_t)offsetBytes error:(NSError **)error {
    if (_tier2HeapsReady.load(std::memory_order_acquire)) return YES;
    // W51-S26 (FoXLinne e907ca74): Cached AIR reflection omits indirect texture handles.
    // Decode CAT5 bindless descriptor mode and split BASE field once at pipeline creation.
    const uint8_t *bytes = (const uint8_t *)code.bytes;
    const NSUInteger size = offsetBytes ? MIN(code.length, (NSUInteger)offsetBytes) : code.length;
    for (NSUInteger offset = 0; offset + 8 <= size; offset += 8) {
        uint64_t instr;
        memcpy(&instr, bytes + offset, sizeof(instr));
        if ((instr >> 61) != 5u || !(instr & (1ULL << 51))) continue;
        const uint32_t mode = (instr >> 29) & 7u;
        if (mode == 0u || mode == 4u) continue;
        const uint32_t base = (((instr >> 19) & 3u) << 1) | ((instr >> 47) & 1u);
        if (base != 2u && base != 3u) continue;
        NMV2_LOCK_RAW(_tier2HeapLock) {
            if ([self _ensureTier2HeapsLocked]) return YES;
        }
        if (error) *error = nm_make_error(NM_V2_ERR_BACKEND, @"Tier 2 descriptor heap allocation failed");
        return NO;
    }
    return YES;
}
- (BOOL)_getTier2HeapTokensTex:(NmV2ResourceInfo *)outTex smp:(NmV2ResourceInfo *)outSmp {
    if (!_tier2HeapsReady.load(std::memory_order_acquire)) {""",
    "NativeAdrenoMetalV2.mm FoXLinne e907ca74 _prepareTier2ForShader impl",
)

patch_once(
    mm,
    "compute Tier 2 descriptor binding failed",
    """        if (devSt && [devSt _getTier2HeapTokensTex:&t2Tex smp:&t2Smp]) {
            (void)nm_v2_batch_set_compute_bindless(_cmdBuf->_batch, 2u, t2Tex.token_id,
                                                   t2Tex.token_generation, t2Tex.token_kind, t2Tex.token_flags);
            (void)nm_v2_batch_set_compute_bindless(_cmdBuf->_batch, 3u, t2Smp.token_id,
                                                   t2Smp.token_generation, t2Smp.token_kind, t2Smp.token_flags);
            _tier2HeapsBound = YES;
        }""",
    """        if (devSt && [devSt _getTier2HeapTokensTex:&t2Tex smp:&t2Smp]) {
            int32_t rc = nm_v2_batch_set_compute_bindless(_cmdBuf->_batch, 2u, t2Tex.token_id,
                                                          t2Tex.token_generation, t2Tex.token_kind, t2Tex.token_flags);
            if (rc == NM_V2_OK) {
                rc = nm_v2_batch_set_compute_bindless(_cmdBuf->_batch, 3u, t2Smp.token_id,
                                                      t2Smp.token_generation, t2Smp.token_kind, t2Smp.token_flags);
            }
            if (rc != NM_V2_OK) {
                NMV2_LOCK(_cmdBuf) {
                    _cmdBuf->_error = nm_make_error(rc, @"compute Tier 2 descriptor binding failed");
                }
                return;
            }
            _tier2HeapsBound = YES;
        }""",
    "NativeAdrenoMetalV2.mm FoXLinne e907ca74 compute bindless rc check",
)

patch_once(
    mm,
    "graphics Tier 2 descriptor binding failed",
    """        if (devSt && [devSt _getTier2HeapTokensTex:&t2Tex smp:&t2Smp]) {
            (void)nm_v2_batch_set_graphics_bindless(_cmdBuf->_batch, 2u, t2Tex.token_id,
                                                    t2Tex.token_generation, t2Tex.token_kind, t2Tex.token_flags);
            (void)nm_v2_batch_set_graphics_bindless(_cmdBuf->_batch, 3u, t2Smp.token_id,
                                                    t2Smp.token_generation, t2Smp.token_kind, t2Smp.token_flags);
            _tier2HeapsBound = YES;
            tier2JustBound = YES;
        }""",
    """        if (devSt && [devSt _getTier2HeapTokensTex:&t2Tex smp:&t2Smp]) {
            int32_t rc = nm_v2_batch_set_graphics_bindless(_cmdBuf->_batch, 2u, t2Tex.token_id,
                                                           t2Tex.token_generation, t2Tex.token_kind, t2Tex.token_flags);
            if (rc == NM_V2_OK) {
                rc = nm_v2_batch_set_graphics_bindless(_cmdBuf->_batch, 3u, t2Smp.token_id,
                                                       t2Smp.token_generation, t2Smp.token_kind, t2Smp.token_flags);
            }
            if (rc != NM_V2_OK) {
                [self _recordError:rc message:@"graphics Tier 2 descriptor binding failed"];
                return NO;
            }
            _tier2HeapsBound = YES;
            tier2JustBound = YES;
        }""",
    "NativeAdrenoMetalV2.mm FoXLinne e907ca74 graphics bindless rc check",
)

patch_once(
    mm,
    "[st _prepareTier2ForShader:fn->_ir3Bytecode",
    """        return nil;
    }

    // 10-dimensional PipelineCacheKey (Contract 7 rejects unresolved linked functions).
    uint8_t layoutHash[32]{};
    {
        const uint32_t layoutWords[4] = {
            (uint32_t)fn->_constsUboIdx""",
    """        return nil;
    }

    if (![st _prepareTier2ForShader:fn->_ir3Bytecode constantOffset:fn->_constantDataOffset error:error]) return nil;

    // 10-dimensional PipelineCacheKey (Contract 7 rejects unresolved linked functions).
    uint8_t layoutHash[32]{};
    {
        const uint32_t layoutWords[4] = {
            (uint32_t)fn->_constsUboIdx""",
    "NativeAdrenoMetalV2.mm FoXLinne e907ca74 compute PSO _prepareTier2ForShader",
)

patch_once(
    mm,
    "[st _prepareTier2ForShader:vsFn->_ir3Bytecode",
    """        return nil;
    }

    // Parse optional MTLVertexDescriptor before allocating shader BOs so errors fail cleanly.""",
    """        return nil;
    }

    if (![st _prepareTier2ForShader:vsFn->_ir3Bytecode constantOffset:vsFn->_constantDataOffset error:error] ||
        ![st _prepareTier2ForShader:fsFn->_ir3Bytecode constantOffset:fsFn->_constantDataOffset error:error]) return nil;

    // Parse optional MTLVertexDescriptor before allocating shader BOs so errors fail cleanly.""",
    "NativeAdrenoMetalV2.mm FoXLinne e907ca74 render PSO _prepareTier2ForShader",
)

# Tag version W51-S26
mtxt = mm.read_text("utf-8")
if "W51-S25" in mtxt:
    mm.write_text(mtxt.replace("W51-S25", "W51-S26"), encoding="utf-8")

# =============================================================================
# 6. Rebuild air-to-nir + pm4-a740 + Rust FFI + NativeAdrenoMetalV2.mm -> W51-S26.bundle
# =============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 6a. Rebuild air_to_nir.o & ir3_pipeline.o and repack libair_to_nir_arm64.a
air_obj_dir = OUT / "air_obj"
air_obj_dir.mkdir(exist_ok=True)
for o in (OUT25 / "air_obj").glob("*.o"):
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
for src_name in ("air_to_nir.cpp", "ir3_pipeline.cpp"):
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20",
        "-DHAVE_FUNC_ATTRIBUTE_PACKED=1", "-DNM_AIR_HAS_MESA=1",
        *air_incs, "-c", str(ROOT / "cpp/air-to-nir/src" / src_name),
        "-o", str(air_obj_dir / (src_name[:-4] + ".o")),
    ], check=True)
air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists(): air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *map(str, sorted(air_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# 6b. Rebuild Rust FFI
env_cargo = dict(os.environ)
env_cargo["CARGO_TARGET_DIR"] = str(BASE / "_cargo_target_arm64")
env_cargo["PATH"] = f"{pathlib.Path.home()}/.cargo/bin:" + env_cargo.get("PATH", "")
subprocess.run(
    ["cargo", "build", "--release", "--target", "aarch64-apple-ios", "-p", "native-metal-v2-ffi"],
    cwd=str(ROOT / "rust"), env=env_cargo, check=True,
)
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert rust_lib.is_file()
print(f"[PASS] Rebuilt {rust_lib} ({rust_lib.stat().st_size} B)", flush=True)

# 6c. Rebuild pm4-a740 (emitter.cpp changed)
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
for o in (OUT25 / "pm4_obj").glob("*.o"):
    shutil.copyfile(o, pm4_obj_dir / o.name)
subprocess.run([
    CLANGXX, *COMMON_FLAGS, "-std=c++20",
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/src"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "schema/include"),
    "-c", str(ROOT / "cpp/pm4-a740/src/emitter.cpp"), "-o", str(pm4_obj_dir / "emitter.cpp.o"),
], check=True)
pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists(): pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *map(str, sorted(pm4_obj_dir.glob("*.o")))], check=True)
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
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s26.bundle"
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
summary = {"stage": "W51-S26-Goal3-WaveAPlus", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S26_SUMMARY:", json.dumps(summary), flush=True)
