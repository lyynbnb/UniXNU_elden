#!/usr/bin/env python3
"""Apply Round-2 Super Harvest Tier 1 (Snapdragon-Hackintosh 4 items + Red Magic RM-3 g35/g17)
to CiscoMac ~/w51-nmv2-build/NativeMetal, rebuild air-to-nir + pm4-a740 + NativeAdrenoMetalV2.mm,
and produce 4K-signed W51-S24a.bundle (zero Gen7 PM4 risk, verified before Tier 2)."""
import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_SRC = BASE / "mesa-26.2"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT = BASE / "_out_w51s24a"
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
# 1. Tier 1 Item 4: CC_SHA256 + X1EFcCache in cpp/air-to-nir/src/
# =============================================================================
air_dir = ROOT / "cpp/air-to-nir/src"
assert (air_dir / "X1EAirDigest.hpp").is_file(), "Missing X1EAirDigest.hpp"

# 1a. mtlb_parser.cpp
p_mtlb = air_dir / "mtlb_parser.cpp"
patch_once(
    p_mtlb, '#include "X1EAirDigest.hpp"',
    '#include "air_to_nir/mtlb_parser.hpp"',
    '#include "air_to_nir/mtlb_parser.hpp"\n#include "X1EAirDigest.hpp"',
    "mtlb_parser.cpp include X1EAirDigest.hpp",
)
patch_once(
    p_mtlb, "if (x1e_air::digest(data, len, nullptr, 0, out))",
    "void sha256_bytes(const uint8_t *data, size_t len, uint8_t out[32]) {",
    "void sha256_bytes(const uint8_t *data, size_t len, uint8_t out[32]) {\n"
    "    if (x1e_air::digest(data, len, nullptr, 0, out))\n"
    "        return;",
    "mtlb_parser.cpp CC_SHA256 fast path",
)

# 1b. air_cache.cpp
p_cache = air_dir / "air_cache.cpp"
patch_once(
    p_cache, '#include "X1EAirDigest.hpp"',
    '#include "air_to_nir/mtlb_parser.hpp"',
    '#include "air_to_nir/mtlb_parser.hpp"\n#include "X1EAirDigest.hpp"',
    "air_cache.cpp include X1EAirDigest.hpp",
)
for digest, header, payload, length in (
    ("file_sha", "file_buf.data()", "payload.data()", "payload.size()"),
    ("calc_sha", "raw_data", "raw_data + 128", "payload_bytes"),
):
    orig = (
        f"    std::vector<uint8_t> auth_buf;\n"
        f"    auth_buf.reserve(96 + {length});\n"
        f"    put_bytes(auth_buf, {header}, 96);\n"
        f"    put_bytes(auth_buf, {payload}, {length});\n"
        f"    uint8_t {digest}[32]{{}};\n"
        f"    nm::air::sha256_bytes(auth_buf.data(), auth_buf.size(), {digest});"
    )
    rev = (
        f"    uint8_t {digest}[32]{{}};\n"
        f"    if (!x1e_air::digest({header}, 96, {payload}, {length}, {digest}))\n"
        f"        return NM_AIR_CACHE_ERR_IO;"
    )
    patch_once(p_cache, f"x1e_air::digest({header}, 96", orig, rev, f"air_cache.cpp zero-copy {digest}")

# 1c. air_to_nir.cpp
p_a2n = air_dir / "air_to_nir.cpp"
patch_once(
    p_a2n, "const bool dynamic = raw_arg.fc_pred_global_val_id != UINT32_MAX",
    "            AirArgMeta arg = raw_arg;",
    "            const bool dynamic = raw_arg.fc_pred_global_val_id != UINT32_MAX ||\n"
    "                                 raw_arg.location_index_global_val_id != UINT32_MAX ||\n"
    "                                 raw_arg.array_length_global_val_id != UINT32_MAX;\n"
    "            AirArgMeta resolved;\n"
    "            if (dynamic)\n"
    "                resolved = raw_arg;\n"
    "            AirArgMeta &arg = resolved;",
    "air_to_nir.cpp avoid AirArgMeta copy when static",
)
patch_once(
    p_a2n, "const uint32_t vid = fn.arg_value_ids[raw_arg.arg_index];",
    "const uint32_t vid = fn.arg_value_ids[arg.arg_index];\n"
    "            const uint32_t tid = fn.arg_type_ids[arg.arg_index];",
    "const uint32_t vid = fn.arg_value_ids[raw_arg.arg_index];\n"
    "            const uint32_t tid = fn.arg_type_ids[raw_arg.arg_index];",
    "air_to_nir.cpp use raw_arg index",
)
patch_once(
    p_a2n, "bind_single_entry_arg(dynamic ? resolved : raw_arg, tid, explicit_frag_vars,",
    "bind_single_entry_arg(arg, tid, explicit_frag_vars,",
    "bind_single_entry_arg(dynamic ? resolved : raw_arg, tid, explicit_frag_vars,",
    "air_to_nir.cpp pass resolved/raw_arg",
)
patch_once(
    p_a2n, "const std::string &op = normalized.empty() ? name : normalized;",
    '        std::string op = name;\n'
    '        if (starts_with(op, "air.fast_")) {\n'
    '            op = "air." + op.substr(9);\n'
    '        }',
    '        std::string normalized;\n'
    '        if (starts_with(name, "air.fast_")) {\n'
    '            normalized.reserve(name.size() - 5);\n'
    '            normalized.assign("air.").append(name, 9, std::string::npos);\n'
    '        }\n'
    '        const std::string &op = normalized.empty() ? name : normalized;',
    "air_to_nir.cpp avoid op std::string copy",
)
patch_once(
    p_a2n, '" phase=AIR-entry kind="',
    'std::to_string(arg.arg_index) + " (" + arg.arg_name + ")");',
    'std::to_string(arg.arg_index) + " (" + arg.arg_name + ")" +\n'
    '                                " phase=AIR-entry kind=" + std::to_string(static_cast<unsigned>(arg.kind)) +\n'
    '                                " type=" + arg.type_name + " addrspace=" + std::to_string(arg.address_space) +\n'
    '                                " size=" + std::to_string(arg.type_size) + " access=" + std::to_string(arg.access));',
    "air_to_nir.cpp richer entry-arg diagnostics",
)

# 1d. air_to_nir_cabi.cpp (X1EFcCache)
p_cabi = air_dir / "air_to_nir_cabi.cpp"
patch_once(
    p_cabi, '#include "X1EAirDigest.hpp"',
    '#include "air_to_nir/mtlb_parser.hpp"',
    '#include "air_to_nir/mtlb_parser.hpp"\n#include "X1EAirDigest.hpp"\n#include <mutex>\n#include <unordered_map>\n#include <vector>',
    "air_to_nir_cabi.cpp includes for X1EFcCache",
)
patch_once(
    p_cabi, "struct X1EFcCache {",
    "    nm::air::AirModule mod;\n"
    "    if (!nm::air::parse_air_bitcode(bc_ptr, bc_size, mod, err)) {",
    "    struct X1EFcCache {\n"
    "        std::mutex mu;\n"
    "        std::unordered_map<std::string, std::vector<NmAirFuncConstInfo>> map;\n"
    "    };\n"
    "    static X1EFcCache &fc_cache = *new X1EFcCache();\n"
    "    uint8_t bc_digest[32]{};\n"
    "    (void)x1e_air::digest(bc_ptr, bc_size, nullptr, 0, bc_digest);\n"
    "    std::string fc_key;\n"
    "    fc_key.reserve(32 + sizeof(size_t) + 64);\n"
    "    fc_key.append(reinterpret_cast<const char *>(bc_digest), 32);\n"
    "    fc_key.append(reinterpret_cast<const char *>(&bc_size), sizeof(bc_size));\n"
    "    if (function_name) fc_key.append(function_name);\n"
    "    {\n"
    "        std::lock_guard<std::mutex> lk(fc_cache.mu);\n"
    "        auto it = fc_cache.map.find(fc_key);\n"
    "        if (it != fc_cache.map.end()) {\n"
    "            const auto &vec = it->second;\n"
    "            if (vec.empty()) return NM_AIR_OK;\n"
    "            auto *cached_arr = static_cast<NmAirFuncConstInfo *>(\n"
    "                std::calloc(vec.size(), sizeof(NmAirFuncConstInfo)));\n"
    "            if (!cached_arr) return NM_AIR_ERR_OUT_OF_MEMORY;\n"
    "            std::memcpy(cached_arr, vec.data(), vec.size() * sizeof(NmAirFuncConstInfo));\n"
    "            *out_fcs = cached_arr;\n"
    "            *out_count = static_cast<uint32_t>(vec.size());\n"
    "            return NM_AIR_OK;\n"
    "        }\n"
    "    }\n\n"
    "    nm::air::AirModule mod;\n"
    "    if (!nm::air::parse_air_bitcode(bc_ptr, bc_size, mod, err)) {",
    "air_to_nir_cabi.cpp X1EFcCache lookup",
)
patch_once(
    p_cabi, "if (fc_cache.map.size() >= 512u) fc_cache.map.clear();",
    """    if (mod.func_constants.empty()) {
        return NM_AIR_OK;
    }

    auto *arr = static_cast<NmAirFuncConstInfo *>(
        std::calloc(mod.func_constants.size(), sizeof(NmAirFuncConstInfo)));
    if (!arr) return NM_AIR_ERR_OUT_OF_MEMORY;

    for (size_t i = 0; i < mod.func_constants.size(); ++i) {
        const auto &fc = mod.func_constants[i];
        arr[i].index = fc.index;
        arr[i].type = nm::air::encode_air_fc_type_str(fc.type_name);
        arr[i].required = fc.required ? 1u : 0u;
        arr[i].specialized = 0u;
        std::snprintf(arr[i].name, sizeof(arr[i].name), "%s", fc.user_name.c_str());
    }

    *out_fcs = arr;
    *out_count = static_cast<uint32_t>(mod.func_constants.size());
    return NM_AIR_OK;""",
    """    std::vector<NmAirFuncConstInfo> built(mod.func_constants.size());
    for (size_t i = 0; i < mod.func_constants.size(); ++i) {
        const auto &fc = mod.func_constants[i];
        built[i].index = fc.index;
        built[i].type = nm::air::encode_air_fc_type_str(fc.type_name);
        built[i].required = fc.required ? 1u : 0u;
        built[i].specialized = 0u;
        std::snprintf(built[i].name, sizeof(built[i].name), "%s", fc.user_name.c_str());
    }
    {
        std::lock_guard<std::mutex> lk(fc_cache.mu);
        if (fc_cache.map.size() >= 512u) fc_cache.map.clear();
        fc_cache.map.emplace(std::move(fc_key), built);
    }
    if (built.empty()) {
        return NM_AIR_OK;
    }

    auto *arr = static_cast<NmAirFuncConstInfo *>(
        std::calloc(built.size(), sizeof(NmAirFuncConstInfo)));
    if (!arr) return NM_AIR_ERR_OUT_OF_MEMORY;
    std::memcpy(arr, built.data(), built.size() * sizeof(NmAirFuncConstInfo));

    *out_fcs = arr;
    *out_count = static_cast<uint32_t>(built.size());
    return NM_AIR_OK;""",
    "air_to_nir_cabi.cpp X1EFcCache store",
)

# =============================================================================
# 2. Tier 1 Item 2 (In-pass NM_CMD_BARRIER) + RM-3 g17 (A8XX SUBPASS_SLICE_FENCE)
# =============================================================================
p_emit = ROOT / "cpp/pm4-a740/src/emitter.cpp"
patch_once(
    p_emit, "// W51-S24: route in-pass NM_CMD_BARRIER through emit_render_pass_inner_cmd",
    """            case NM_CMD_BARRIER: {
                const bool flush = (cmd.flags & NM_CMD_FLAG_REQUIRES_CACHE_FLUSH) != 0;""",
    """            case NM_CMD_BARRIER: {
                // W51-S24: route in-pass NM_CMD_BARRIER through emit_render_pass_inner_cmd
                // (Snapdragon-Hackintosh v59 parity, A830 Gen8 aware).
                if (writer.in_pass()) {
                    st = emit_render_pass_inner_cmd(writer, ci, false, cur_pass_state);
                    if (st != NM_EMIT_OK) return st;
                    break;
                }
                const bool flush = (cmd.flags & NM_CMD_FLAG_REQUIRES_CACHE_FLUSH) != 0;""",
    "emitter.cpp in-pass NM_CMD_BARRIER routing",
)

p_ibw = ROOT / "cpp/pm4-a740/src/ib_writer.cpp"
patch_once(
    p_ibw, "if (is_a750() || is_a830()) { // W51-S24: A830 CACHE_CLEAN",
    """    if (is_a750()) {
        st = emit_ev(CACHE_CLEAN);
        if (st != NM_EMIT_OK) return st;
    }""",
    """    if (is_a750() || is_a830()) { // W51-S24: A830 CACHE_CLEAN
        st = emit_ev(CACHE_CLEAN);
        if (st != NM_EMIT_OK) return st;
    }""",
    "ib_writer.cpp emit_a740_fb_fetch_barrier A830 CACHE_CLEAN",
)
patch_once(
    p_ibw, "SUBPASS_SLICE_FENCE",
    """NmEmitStatus IbWriter::emit_a740_gmem_fb_fetch_barrier() {
    // OPT-NM1: On-chip GMEM RB -> TPL1/UCHE framebuffer-fetch coherency barrier
    // (Mesa tu_cmd_buffer.cc:5908-5960, 6182-6215): RB writes GMEM directly through CCU in GMEM
    // mode, so TPL1 reading TILE6_2 @ GMEM_BASE needs only WFI + UCHE invalidate + WFI (zero DDR flush!).
    NmEmitStatus st = emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
    if (st != NM_EMIT_OK) return st;
    const auto ev0 = CP_EVENT_WRITE7_0(
        .event = CACHE_INVALIDATE7,
        .write_src = EV_WRITE_USER_32B,
        .write_dst = EV_DST_RAM,
    );
    const uint32_t w0 = static_cast<uint32_t>(ev0.value);
    st = emit_pkt7(CP_EVENT_WRITE7, &w0, 1);
    if (st != NM_EMIT_OK) return st;
    return emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
}""",
    """NmEmitStatus IbWriter::emit_a740_gmem_fb_fetch_barrier() {
    // RM-3 g17 (nx789j / Mesa A8XX): on Adreno 830 Gen8, bracket GMEM FB-fetch with
    // DEBUG_LABEL -> SUBPASS_SLICE_FENCE -> DEBUG_LABEL for exact slice boundary coherency
    // (kill-switch: NM_A830_NO_SUBPASS_FENCE=1).
    const auto emit_ev = [&](enum vgt_event_type ev) -> NmEmitStatus {
        const auto ev0 = CP_EVENT_WRITE7_0(
            .event = ev,
            .write_src = EV_WRITE_USER_32B,
            .write_dst = EV_DST_RAM,
        );
        const uint32_t w0 = static_cast<uint32_t>(ev0.value);
        return emit_pkt7(CP_EVENT_WRITE7, &w0, 1);
    };
    static const bool sDisableA830SubpassFence = []() {
        const char *e = getenv("NM_A830_NO_SUBPASS_FENCE");
        return e && e[0] == '1';
    }();
    if (is_a830() && !sDisableA830SubpassFence) {
        NmEmitStatus st = emit_ev(DEBUG_LABEL);
        if (st != NM_EMIT_OK) return st;
        st = emit_ev(SUBPASS_SLICE_FENCE);
        if (st != NM_EMIT_OK) return st;
        st = emit_ev(DEBUG_LABEL);
        if (st != NM_EMIT_OK) return st;
    }
    NmEmitStatus st = emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
    if (st != NM_EMIT_OK) return st;
    st = emit_ev(CACHE_INVALIDATE7);
    if (st != NM_EMIT_OK) return st;
    return emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
}""",
    "ib_writer.cpp RM-3 g17 A8XX SUBPASS_SLICE_FENCE",
)

# =============================================================================
# 3. Tier 1 Items 1 & 3 (X1EVideoLease + X1EPendingShadowRetire + .noinlinewait
#    + 0-fn metallib) & RM-3 g35 (MPS R32Float Nearest) in NativeAdrenoMetalV2.mm
# =============================================================================
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

# 3a. X1EVideoLease ivars + retain check
patch_once(
    mm, "id _x1eVideoLease;",
    "    uintptr_t _retainedRecent[64];",
    "    uintptr_t _retainedRecent[64];\n"
    "    id _x1eVideoLease;\n"
    "    BOOL _x1eHasMultiPlane;\n"
    "    BOOL _x1eInlineSafeWaitsAtCommit;",
    "NativeAdrenoMetalV2.mm X1EVideoLease ivars",
)
patch_once(
    mm, "cb->_x1eHasMultiPlane = YES;",
    "    cb->_retainedRecent[idx] = p;\n    [cb->_retainedObjects addObject:obj];",
    """    cb->_retainedRecent[idx] = p;
    [cb->_retainedObjects addObject:obj];
    if (__builtin_expect(!cb->_x1eHasMultiPlane, 1)) {
        static Class const sTexCls = [NMV2Texture class];
        static Class const sBufCls = [NMV2Buffer class];
        const Class oCls = object_getClass(obj);
        IOSurfaceRef srf = nullptr;
        if (oCls == sTexCls) {
            __unsafe_unretained NMV2Texture *t = (NMV2Texture *)obj;
            for (unsigned d = 0; t && d < 8; ++d) {
                srf = t->_iosurface;
                if (!srf && t->_parentBuffer) srf = t->_parentBuffer->_iosurface;
                if (srf) break;
                t = t->_parentTexture;
            }
        } else if (oCls == sBufCls) {
            srf = ((NMV2Buffer *)obj)->_iosurface;
        }
        if (srf && IOSurfaceGetPlaneCount(srf) >= 2)
            cb->_x1eHasMultiPlane = YES;
    }""",
    "NativeAdrenoMetalV2.mm detect multi-plane IOSurface on retain",
)

# 3b. X1EVideoLease + X1EPendingShadowRetire helpers before @implementation NMV2CommandBuffer
patch_once(
    mm, "@interface X1EVideoLease : NSObject",
    "@implementation NMV2CommandBuffer\n",
    """
@interface X1EVideoLease : NSObject {
@public
    std::vector<IOSurfaceRef> surfaces;
}
@end

@implementation X1EVideoLease
- (void)dealloc {
    for (IOSurfaceRef surface : surfaces) {
        IOSurfaceDecrementUseCount(surface);
        CFRelease(surface);
    }
}
@end

static X1EVideoLease *x1e_video_lease(NSArray *objects) NS_RETURNS_RETAINED {
    static Class const textureClass = [NMV2Texture class];
    static Class const bufferClass = [NMV2Buffer class];
    X1EVideoLease *lease = nil;
    for (__unsafe_unretained id object in objects) {
        IOSurfaceRef surface = nullptr;
        const Class type = object_getClass(object);
        if (type == textureClass) {
            __unsafe_unretained NMV2Texture *texture = (NMV2Texture *)object;
            for (unsigned depth = 0; texture && depth < 8; ++depth) {
                surface = texture->_iosurface;
                if (!surface && texture->_parentBuffer) surface = texture->_parentBuffer->_iosurface;
                if (surface) break;
                texture = texture->_parentTexture;
            }
        } else if (type == bufferClass) {
            surface = ((NMV2Buffer *)object)->_iosurface;
        }
        if (!surface || IOSurfaceGetPlaneCount(surface) < 2) continue;
        if (!lease) lease = [X1EVideoLease new];
        if (!lease) break;
        auto &held = lease->surfaces;
        if (std::find(held.begin(), held.end(), surface) != held.end()) continue;
        held.push_back(surface);
        CFRetain(surface);
        IOSurfaceIncrementUseCount(surface);
    }
    return lease;
}

struct X1EPendingShadowRetire {
    uint64_t id;
    std::vector<NMV2PhysRange> ranges;
};
static std::atomic<uint32_t> gX1EPendingRetireCount{0u};
static NSCondition *x1e_retire_cond(void) {
    static NSCondition *cond = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ cond = [[NSCondition alloc] init]; });
    return cond;
}
static std::vector<X1EPendingShadowRetire> &x1e_retire_list(void) {
    static std::vector<X1EPendingShadowRetire> *list = new std::vector<X1EPendingShadowRetire>();
    return *list;
}
static NMV2PhysRange x1e_whole_surface_range(NMV2IoSurfaceShadowRoot *r) {
    NMV2PhysRange w = r->_physRange;
    const uint64_t rel = w.relOffset;
    uint64_t total = rel + w.byteExtent;
    if (r->_iosurface) {
        const uint64_t alloc = (uint64_t)IOSurfaceGetAllocSize(r->_iosurface);
        if (alloc > total) total = alloc;
    }
    if (w.cpuBaseAddr != 0ULL && w.cpuBaseAddr >= rel) w.cpuBaseAddr -= rel;
    if (w.vmObjectId != 0ULL) {
        if (w.vmObjectOffset >= rel) w.vmObjectOffset -= rel;
        else w.vmObjectId = 0ULL;
    }
    w.relOffset = 0ULL;
    w.byteExtent = total;
    return w;
}
static uint64_t x1e_retire_register(std::vector<NMV2PhysRange> &&ranges) {
    static uint64_t sNextId = 0ULL;
    NSCondition *cond = x1e_retire_cond();
    [cond lock];
    const uint64_t rid = ++sNextId;
    x1e_retire_list().push_back(X1EPendingShadowRetire{rid, std::move(ranges)});
    gX1EPendingRetireCount.fetch_add(1u, std::memory_order_acq_rel);
    [cond unlock];
    return rid;
}
static void x1e_retire_unregister(uint64_t rid) {
    NSCondition *cond = x1e_retire_cond();
    [cond lock];
    auto &list = x1e_retire_list();
    for (size_t i = 0; i < list.size(); ++i) {
        if (list[i].id == rid) {
            list.erase(list.begin() + (ptrdiff_t)i);
            gX1EPendingRetireCount.fetch_sub(1u, std::memory_order_acq_rel);
            break;
        }
    }
    [cond broadcast];
    [cond unlock];
}
static void x1e_retire_wait_overlapping(const std::vector<NMV2PhysRange> &mine, BOOL waitAll) {
    if (!waitAll && mine.empty()) return;
    static std::atomic<uint64_t> sWaits{0ULL};
    NSCondition *cond = x1e_retire_cond();
    BOOL waited = NO;
    [cond lock];
    for (;;) {
        BOOL hit = NO;
        for (const X1EPendingShadowRetire &p : x1e_retire_list()) {
            if (waitAll) { hit = YES; break; }
            for (const NMV2PhysRange &a : p.ranges) {
                for (const NMV2PhysRange &b : mine) {
                    if (nm_v2_phys_ranges_may_overlap(a, b)) { hit = YES; break; }
                }
                if (hit) break;
            }
            if (hit) break;
        }
        if (!hit) break;
        waited = YES;
        [cond wait];
    }
    [cond unlock];
    if (waited) sWaits.fetch_add(1ULL, std::memory_order_relaxed);
}

static std::atomic<uint64_t> gX1ERetireYields{0ULL};
static void x1e_complete_after_retire(NMV2DeviceState *st, dispatch_semaphore_t done, dispatch_block_t complete) {
    [st _dispatchCompletion:^{
        if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 250LL * NSEC_PER_MSEC)) != 0) {
            const uint64_t n = gX1ERetireYields.fetch_add(1ULL, std::memory_order_relaxed) + 1ULL;
            if (n == 1ULL || (n & 63ULL) == 0ULL) {
                nm_v2_diag_logf("x1e async shadow retire: completion yield #%llu", (unsigned long long)n);
            }
            x1e_complete_after_retire(st, done, complete);
            return;
        }
        complete();
    }];
}

@implementation NMV2CommandBuffer
""",
    "NativeAdrenoMetalV2.mm X1EVideoLease + X1EPendingShadowRetire helpers",
)

# 3c. X1EVideoLease commit & release wiring
patch_once(
    mm, "static const bool protectVideo =",
    "    _commitRegState = 1u;\n    [_waitCond unlock];",
    "    _commitRegState = 1u;\n    [_waitCond unlock];\n"
    '    static const bool protectVideo =\n'
    '        access("/Library/GPUBundles/NativeAdrenoMetal.novideolease", F_OK) != 0;',
    "NativeAdrenoMetalV2.mm protectVideo kill-switch",
)
patch_once(
    mm, "_x1eVideoLease = x1e_video_lease(_retainedObjects);",
    "        auto collectEntries = [&](NSArray<NMV2ShadowSyncEntry *> *list) {",
    "        if (protectVideo && _x1eHasMultiPlane && (_hasGpuCommands || _segments.count))\n"
    "            _x1eVideoLease = x1e_video_lease(_retainedObjects);\n"
    "        auto collectEntries = [&](NSArray<NMV2ShadowSyncEntry *> *list) {",
    "NativeAdrenoMetalV2.mm acquire _x1eVideoLease at commit",
)
patch_once(
    mm, "if (!fenceRetired && _x1eVideoLease)",
    "        _completing = YES;\n        _gpuEndTime = nowSec;",
    "        _completing = YES;\n        _gpuEndTime = nowSec;\n"
    "        if (!fenceRetired && _x1eVideoLease)\n"
    "            [_retainedObjects addObject:_x1eVideoLease];",
    "NativeAdrenoMetalV2.mm preserve _x1eVideoLease if !fenceRetired",
)
patch_once(
    mm, "_x1eVideoLease = nil;\n    // Signal encoded events",
    "    // Signal encoded events whether or not the command buffer succeeded",
    "    _x1eVideoLease = nil;\n    // Signal encoded events whether or not the command buffer succeeded",
    "NativeAdrenoMetalV2.mm release _x1eVideoLease on completion",
)

# 3d. Satisfied-wait inline fast-path
patch_once(
    mm, "static const bool allowSatisfiedWaitInline =",
    "    const BOOL hasDirectShadowOverlap = [cb _hasAnyDirectShadowOverlapForDeviceState:commitSt];\n",
    """    const BOOL hasDirectShadowOverlap = [cb _hasAnyDirectShadowOverlapForDeviceState:commitSt];
    static const bool allowSatisfiedWaitInline =
        access("/Library/GPUBundles/NativeAdrenoMetal.noinlinewait", F_OK) != 0;
    BOOL cbInlineSafeWaits = NO;
    if (allowSatisfiedWaitInline && preferInline && !hasDirectShadowOverlap &&
        ![self _isOnSubmitQueue]) {
        BOOL hasCpuBlitSeg = NO;
        BOOL hasWaits = NO;
        NMV2_LOCK(cb) {
            hasWaits = cb->_hasEventWaits;
            for (NMV2CmdSegment *seg in cb->_segments) {
                if (seg && seg->_kind == kNMV2SegCpuBlit) {
                    hasCpuBlitSeg = YES;
                    break;
                }
            }
        }
        if (hasWaits && !hasCpuBlitSeg && !nm_v2_cb_has_unsatisfied_event_wait(cb)) {
            cbInlineSafeWaits = YES;
        }
    }
""",
    "NativeAdrenoMetalV2.mm satisfied-wait inline pre-check",
)
patch_once(
    mm, "cb->_x1eInlineSafeWaitsAtCommit =",
    "            cb->_hasShadowAtCommit = hasShadow;\n",
    "            cb->_hasShadowAtCommit = hasShadow;\n"
    "            cb->_x1eInlineSafeWaitsAtCommit = (cbInlineSafeWaits && !hasShadow);\n",
    "NativeAdrenoMetalV2.mm record _x1eInlineSafeWaitsAtCommit",
)
patch_once(
    mm, "const BOOL blockedByWork =",
    "                    if (item->_waitFlagAtCommit || item->_hasSegmentsAtCommit || item->_hasShadowAtCommit) {",
    "                    const BOOL blockedByWork =\n"
    "                        item->_hasShadowAtCommit ||\n"
    "                        ((item->_waitFlagAtCommit || item->_hasSegmentsAtCommit) && !item->_x1eInlineSafeWaitsAtCommit);\n"
    "                    if (blockedByWork) {",
    "NativeAdrenoMetalV2.mm use blockedByWork",
)

# 3e. X1EPendingShadowRetire overlap wait + async retire queue (preserve W51-S20 _hasRotatedWrite sync!)
patch_once(
    mm, "if (gX1EPendingRetireCount.load(std::memory_order_acquire) != 0u)",
    "    // Share one monotonic wait budget across all segments + tail wait of this command buffer.\n",
    """    if (gX1EPendingRetireCount.load(std::memory_order_acquire) != 0u) {
        std::vector<NMV2PhysRange> x1eMine;
        BOOL x1eWaitAll = (tailDeferredUboCopies.count > 0);
        for (const NMV2DirectAccessRecord &d : tailDirectAccesses) x1eMine.push_back(d.range);
        for (NMV2ShadowSyncEntry *e in tailExplicitShadowSyncs) {
            if (e && e->_root) x1eMine.push_back(e->_root->_physRange);
        }
        for (NMV2CmdSegment *seg in segs) {
            if (!seg) continue;
            if (seg->_kind == kNMV2SegCpuBlit || seg->_deferredUboCopies.count > 0) x1eWaitAll = YES;
            for (const NMV2DirectAccessRecord &d : seg->_directAccesses) x1eMine.push_back(d.range);
            for (NMV2ShadowSyncEntry *e in seg->_shadowSyncs) {
                if (e && e->_root) x1eMine.push_back(e->_root->_physRange);
            }
        }
        NMV2_LOCK(self) {
            for (NMV2PendingPresent *p in _presentedDrawables) {
                if (!p || !p->_texture) continue;
                if (p->_texture->_iosurfaceShadowRoot) x1eMine.push_back(p->_texture->_iosurfaceShadowRoot->_physRange);
                if (p->_texture->_plane1ShadowRoot) x1eMine.push_back(p->_texture->_plane1ShadowRoot->_physRange);
            }
        }
        x1e_retire_wait_overlapping(x1eMine, x1eWaitAll);
    }
    // Share one monotonic wait budget across all segments + tail wait of this command buffer.
""",
    "NativeAdrenoMetalV2.mm X1EPendingShadowRetire overlap guard",
)
patch_once(
    mm, "static const bool x1eAsyncShadowRetire =",
    "    if (needSyncRetire) {\n        int32_t finalRc = commitRc;\n        BOOL allRetired = allSubmittedFencesRetired;\n",
    """    static const bool x1eAsyncShadowRetire =
        access("/Library/GPUBundles/NativeAdrenoMetal.noasyncshadow", F_OK) != 0;
    // Keep W51-S20 rotated scanout writes strictly synchronous (!_hasRotatedWrite) to prevent tearing.
    if (needSyncRetire && !_hasRotatedWrite && x1eAsyncShadowRetire && submittedFence != 0 && st && st->_dev &&
        st->_completionQueue) {
        static dispatch_queue_t sX1EShadowRetireQ = nil;
        static dispatch_once_t sX1EShadowRetireOnce;
        dispatch_once(&sX1EShadowRetireOnce, ^{
            dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_qos_class(
                DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INTERACTIVE, 0);
            sX1EShadowRetireQ = dispatch_queue_create("org.x1e.NativeAdrenoMetalV2.shadow-retire", attr);
        });
        static std::atomic<uint64_t> sX1EAsyncRetireCount{0ULL};
        const uint64_t asyncN = sX1EAsyncRetireCount.fetch_add(1ULL, std::memory_order_relaxed) + 1ULL;
        if (asyncN == 1ULL || asyncN == 64ULL || (asyncN & 4095ULL) == 0ULL) {
            nm_v2_diag_logf("x1e async shadow retire #%llu fence=%llu resHeld=%d shadowPresent=%d",
                            (unsigned long long)asyncN, (unsigned long long)submittedFence,
                            (int)tailReservationsHeld, (int)hasShadowedPresent);
        }
        dispatch_semaphore_t retireDone = dispatch_semaphore_create(0);
        __block int32_t asyncFinalRc = commitRc;
        __block BOOL asyncAllRetired = allSubmittedFencesRetired;
        const uint64_t asyncFence = submittedFence;
        const uint64_t asyncDeadlineNs = sharedWaitDeadlineNs;
        const uint64_t asyncLeaseId = tailDirectLeaseId;
        const BOOL asyncResHeld = tailReservationsHeld;
        const BOOL asyncAllSegRetired = allSubmittedFencesRetired;
        const int32_t asyncCommitRc = commitRc;
        NSArray<NMV2ShadowSyncEntry *> *asyncTailSyncs = mergedTailShadowSyncs;
        NMV2DeviceState *asyncSt = st;
        std::vector<NMV2PhysRange> retireRanges;
        for (NMV2ShadowSyncEntry *e in mergedTailShadowSyncs) {
            if (e && e->_root) retireRanges.push_back(x1e_whole_surface_range(e->_root));
        }
        NMV2_LOCK(self) {
            for (NMV2PendingPresent *p in _presentedDrawables) {
                if (!p || !p->_texture) continue;
                if (p->_texture->_iosurfaceShadowRoot)
                    retireRanges.push_back(x1e_whole_surface_range(p->_texture->_iosurfaceShadowRoot));
                if (p->_texture->_plane1ShadowRoot)
                    retireRanges.push_back(x1e_whole_surface_range(p->_texture->_plane1ShadowRoot));
            }
        }
        const uint64_t retireId = x1e_retire_register(std::move(retireRanges));
        tailDirectLeaseId = 0ULL;
        tailReservationsHeld = NO;
        dispatch_async(sX1EShadowRetireQ, ^{
            int32_t finalRc = asyncCommitRc;
            BOOL allRetired = asyncAllSegRetired;
            if (asyncSt->_dev) {
                const uint64_t now = nm_v2_uptime_ns();
                const uint64_t left = (now < asyncDeadlineNs) ? (asyncDeadlineNs - now) : 1ULL;
                const int32_t wrc = nm_v2_wait_fence(asyncSt->_dev, asyncFence, left);
                const BOOL tailRetired = (wrc == NM_V2_OK);
                allRetired = (asyncAllSegRetired && tailRetired);
                finalRc = (wrc == NM_V2_ERR_TIMEOUT)
                    ? NM_V2_ERR_TIMEOUT
                    : ((asyncCommitRc != NM_V2_OK) ? asyncCommitRc : wrc);
            } else {
                allRetired = NO;
                finalRc = NM_V2_ERR_BACKEND;
            }
            if (asyncLeaseId != 0ULL) {
                [asyncSt _retireOrDeferDirectLease:asyncLeaseId
                                          waitCode:finalRc
                                      fenceRetired:allRetired
                                             fence:asyncFence];
            }
            if (asyncResHeld && asyncTailSyncs.count > 0) {
                NSError *wbErr = nil;
                const BOOL wbOk = [asyncSt _finalizeShadowEntriesAfterRetire:asyncTailSyncs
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
            }
            NSArray<NMV2IoSurfaceShadowRoot *> *committedWrites = nil;
            uint64_t committedDirectWriteId = 0ULL;
            NMV2_LOCK(self) {
                committedWrites = _committedShadowWriteRoots;
                _committedShadowWriteRoots = nil;
                committedDirectWriteId = _committedDirectWriteId;
                _committedDirectWriteId = 0ULL;
            }
            if (committedWrites.count > 0 || committedDirectWriteId != 0ULL) {
                [asyncSt _finishCommittedShadowWrites:committedWrites
                               committedDirectWriteId:committedDirectWriteId];
            }
            asyncFinalRc = finalRc;
            asyncAllRetired = allRetired;
            x1e_retire_unregister(retireId);
            dispatch_semaphore_signal(retireDone);
        });
        x1e_complete_after_retire(st, retireDone, ^{
            [self _completeWithWaitCode:asyncFinalRc
                           fenceRetired:asyncAllRetired
                            deviceState:asyncSt
                        tailShadowSyncs:nil
                   tailReservationsHeld:NO
                           tailCommitOk:tailCommitOk
                      tailDirectLeaseId:0ULL];
        });
    } else if (needSyncRetire) {
        int32_t finalRc = commitRc;
        BOOL allRetired = allSubmittedFencesRetired;
""",
    "NativeAdrenoMetalV2.mm X1EPendingShadowRetire async retire queue",
)

# 3f. Allow 0-function metallib (preserving _externFunctionNames)
patch_once(
    mm, "if (st != NM_AIR_OK || (count > 0 && !funcs)) {",
    "    if (st != NM_AIR_OK || !funcs || count == 0) {",
    "    if (st != NM_AIR_OK || (count > 0 && !funcs)) {",
    "NativeAdrenoMetalV2.mm allow 0-function metallib header",
)
patch_once(
    mm, "if (funcs) nm_air_metallib_free_functions(funcs);\n    return lib; // W51-S24: allow 0-fn",
    """    nm_air_metallib_free_functions(funcs);
    if (lib->_functions.count == 0) {
        if (error) *error = nm_make_error(NM_V2_ERR_UNSUPPORTED, @"metallib contained zero valid functions");
        return nil;
    }
    return lib;""",
    """    if (funcs) nm_air_metallib_free_functions(funcs);
    return lib; // W51-S24: allow 0-fn""",
    "NativeAdrenoMetalV2.mm allow 0-function metallib tail",
)

# 3g. RM-3 g35: MPS R32Float bilinear_scale_*_fp32 forced Nearest sampler
patch_once(
    mm, "NMV2SamplerState *_nearestPixelVariant;",
    "    uint32_t _tier2SmpSlot;\n    NSString *_label;\n}",
    "    NMV2SamplerState *_nearestPixelVariant; // RM-3 g35\n    uint32_t _tier2SmpSlot;\n    NSString *_label;\n}",
    "NativeAdrenoMetalV2.mm NMV2SamplerState _nearestPixelVariant ivar",
)
patch_once(
    mm, "BOOL _m35NeedsNearestPixel;",
    "    NMV2Function *_function;\n    NSArray<NMV2Function *> *_linkedFunctions;",
    "    NMV2Function *_function;\n    BOOL _m35NeedsNearestPixel; // RM-3 g35\n    NSArray<NMV2Function *> *_linkedFunctions;",
    "NativeAdrenoMetalV2.mm NMV2ComputePipelineState _m35NeedsNearestPixel ivar",
)
patch_once(
    mm, "static inline BOOL nm_v2_m35_needs_nearest_pixel",
    "@interface NMV2DepthStencilState : NMV2Object <MTLDepthStencilState> {",
    """// RM-3 g35 (nx789j): MPSImage bilinear_scale_*_fp32 kernels sample unnormalized integer coords
// with a shared linear sampler; force Nearest filter so R32Float textures never fail hardware filter.
static inline BOOL nm_v2_m35_needs_nearest_pixel(NSString *fnName) {
    if (!fnName) return NO;
    const char *s = fnName.UTF8String;
    if (!s) return NO;
    return (strcmp(s, "bilinear_scale_r_fp32") == 0 ||
            strcmp(s, "bilinear_scale_rg_fp32") == 0 ||
            strcmp(s, "bilinear_scale_rgba_fp32") == 0) ? YES : NO;
}

static NMV2SamplerState *nm_v2_sampler_with_nearest_pixel(NMV2SamplerState *src) {
    if (!src || !src->_hasParams) return src;
    const NmA740SamplerDescParams &p = src->_params;
    if (!p.unnormalized_coords) return src;
    if (p.min_filter == 0u && p.mag_filter == 0u && p.mip_filter == 0u && p.max_anisotropy <= 1u) {
        return src;
    }
    NMV2SamplerState *cached = nil;
    NMV2_LOCK_RAW(src->_lodCacheLock) {
        cached = src->_nearestPixelVariant;
    }
    if (cached) return cached;
    NmA740SamplerDescParams sp = p;
    sp.min_filter = 0u;
    sp.mag_filter = 0u;
    sp.mip_filter = 0u;
    sp.max_anisotropy = 1u;
    NMV2SamplerState *o = [[NMV2SamplerState alloc] init];
    if (nm_a740_pack_sampler_descriptor(&sp, o->_a740Descriptor) != NM_EMIT_OK) return src;
    o->_device = src->_device;
    o->_params = sp;
    o->_hasParams = YES;
    o->_label = src->_label;
    NMV2_LOCK_RAW(src->_lodCacheLock) {
        if (!src->_nearestPixelVariant) src->_nearestPixelVariant = o;
        cached = src->_nearestPixelVariant;
    }
    return cached;
}

@interface NMV2DepthStencilState : NMV2Object <MTLDepthStencilState> {""",
    "NativeAdrenoMetalV2.mm RM-3 g35 nearest-pixel helper",
)
patch_once(
    mm, "pso->_m35NeedsNearestPixel = nm_v2_m35_needs_nearest_pixel(fn->_name);",
    "    pso->_function = fn;",
    "    pso->_function = fn;\n    pso->_m35NeedsNearestPixel = nm_v2_m35_needs_nearest_pixel(fn->_name);",
    "NativeAdrenoMetalV2.mm RM-3 g35 flag PSO",
)
patch_once(
    mm, "_lastCsBindlessPso->_m35NeedsNearestPixel != pso->_m35NeedsNearestPixel",
    "    if (!_csHasEmittedBindless || !_lastCsBindlessPso ||",
    "    if (!_csHasEmittedBindless || !_lastCsBindlessPso ||\n"
    "        _lastCsBindlessPso->_m35NeedsNearestPixel != pso->_m35NeedsNearestPixel ||",
    "NativeAdrenoMetalV2.mm RM-3 g35 invalidate bindless on MPS switch",
)
patch_once(
    mm, "if (s == 0u && _pipeline && _pipeline->_m35NeedsNearestPixel)",
    """            __unsafe_unretained NMV2SamplerState *samp = _boundSamplers[s];
            if (samp) {
                memcpy(slotPtr(NM_A740_SLOT_SAMPLER_BASE + s), samp->_a740Descriptor,
                       NM_A740_BINDLESS_DESC_BYTES);
            }""",
    """            __unsafe_unretained NMV2SamplerState *samp = _boundSamplers[s];
            if (samp) {
                if (s == 0u && _pipeline && _pipeline->_m35NeedsNearestPixel) {
                    samp = nm_v2_sampler_with_nearest_pixel(samp);
                }
                memcpy(slotPtr(NM_A740_SLOT_SAMPLER_BASE + s), samp->_a740Descriptor,
                       NM_A740_BINDLESS_DESC_BYTES);
            }""",
    "NativeAdrenoMetalV2.mm RM-3 g35 apply nearest descriptor at slot 0",
)

# =============================================================================
# 4. Build libair_to_nir_arm64.a + libpm4_a740_arm64.a + NativeAdrenoMetalV2_arm64.o + Bundle
# =============================================================================
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 4a. libair_to_nir_arm64.a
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
    "-isystem", str(MESA_SRC / "src/freedreno/isa"),
    "-isystem", str(MESA_SRC / "src/util"),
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
    subprocess.run([
        CLANGXX, *COMMON_FLAGS, "-std=c++20",
        "-DHAVE_FUNC_ATTRIBUTE_PACKED=1", "-DNM_AIR_HAS_MESA=1",
        *air_incs, "-c", str(air_dir / s), "-o", str(obj),
    ], check=True)
    air_objs.append(str(obj))
air_lib = OUT / "libair_to_nir_arm64.a"
if air_lib.exists(): air_lib.unlink()
subprocess.run([AR, "rcs", str(air_lib), *air_objs], check=True)
print(f"[PASS] Rebuilt {air_lib} ({air_lib.stat().st_size} B)", flush=True)

# 4b. libpm4_a740_arm64.a
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
pm4_srcs = [
    "descriptors_a740.cpp", "emitter.cpp", "gmem_a740.cpp",
    "ib_writer.cpp", "sysmem_3d.cpp", "ubwc_a740.cpp",
]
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
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s24a.bundle"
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
assert "IOKit" not in otool_out, f"Unexpected IOKit dep:\n{otool_out}"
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
summary = {"stage": "W51-S24a-Tier1", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S24A_SUMMARY:", json.dumps(summary), flush=True)
