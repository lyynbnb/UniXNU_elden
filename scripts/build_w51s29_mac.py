#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S29 (Goal 4 Grand Finale) on CiscoMac:

Net deltas on top of W51-S28 (all 100% A830/iPadOS-safe, zero Gen7 quirk, zero thermal bypass):
  1. pm4-a740 WFI dedup (NativeMetal PR #76 c546e5d):
     - Track `last_pkt_was_wfi_` in IbWriter (`emit_pkt7`, `claim_ib1_words`, `emit_context_reg_bunch_raw`,
       `reset_barrier_state`) and skip redundant back-to-back CP_WAIT_FOR_IDLE before RB_CCU_CNTL in
       `emit_sysmem_render_pass_begin_mrt`.
  2. pm4-a740 SYSMEM MRT dirty mask (NativeMetal PR #78 4e2c112):
     - Track `sysmem_mrt_dirty_mask_` in IbWriter (reset on segment open/close, IB2 call, GMEM pass)
       and skip re-zeroing already-zero inactive RB_MRT[1..7] slots (saves 63 reg writes / 126 dwords
       per 1-MRT UI pass; opt-out `NATIVE_METAL_DISABLE_MRT_SKIP=1`).
  3. pm4-a740 unified 1-WFI dirty-gated `emit_a740_fb_fetch_barrier()` (NativeMetal PR #78 4e2c112):
     - Upgrade SYSMEM FB-fetch barrier from legacy 2-WFI to dirty-gated 1-WFI for A740+A750+A830,
       preserving the split clean/invalidate boundary when `((is_a750() || is_a830()) && clean_uche)`
       or `NATIVE_METAL_SPLIT_ALL_BARRIERS=1` for A830 UCHE coherency.
  4. pm4-a740 emitter.cpp (NativeMetal PR #78 4e2c112):
     - Raise in-pass NM_CMD_BARRIER budget reserve from 32 -> 80 dwords; reset MRT dirty mask on GMEM.
  5. NativeAdrenoMetalV2.mm adjacent IOSurface write->callback fence ordering (Snapdragon-Hackintosh
     PR #20 f22a67c + 7a26f74):
     - Carry one producer fence (`_surfaceWriterSeq` / `_surfaceWriterFence`) across consecutive
       submissions on the same queue so an empty scheduled-handler notification CB waits for the
       preceding direct IOSurface write fence before publishing (opt-out `NATIVE_METAL_SURFACE_CALLBACK=0`),
       and guard direct wait with `!_schedDispatchInFlight && !_schedDrainerActive`.
"""
import hashlib, json, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT27 = BASE / "_out_w51s27"
OUT28 = BASE / "_out_w51s28"
OUT = BASE / "_out_w51s29"
BAK = BASE / "_backup_w51s28"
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


ib_hpp = ROOT / "cpp/pm4-a740/include/pm4_a740/ib_writer.hpp"
ib_cpp = ROOT / "cpp/pm4-a740/src/ib_writer.cpp"
sys_cpp = ROOT / "cpp/pm4-a740/src/sysmem_3d.cpp"
em_cpp = ROOT / "cpp/pm4-a740/src/emitter.cpp"
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"

for p in (ib_hpp, ib_cpp, sys_cpp, em_cpp, mm):
    backup_once(p)

# ---------------------------------------------------------------------------
# 1. ib_writer.hpp: WFI dedup + SYSMEM MRT dirty mask
# ---------------------------------------------------------------------------
rep_once(
    ib_hpp,
    "    [[nodiscard]] bool hw_3d_init_emitted() const { return hw_3d_init_emitted_; }",
    """    [[nodiscard]] bool hw_3d_init_emitted() const { return hw_3d_init_emitted_; }
    [[nodiscard]] bool last_pkt_was_wfi() const { return last_pkt_was_wfi_; }
    [[nodiscard]] uint8_t sysmem_mrt_dirty_mask() const { return sysmem_mrt_dirty_mask_; }
    void set_sysmem_mrt_dirty_mask(uint8_t mask) { sysmem_mrt_dirty_mask_ = mask; }
    void reset_sysmem_mrt_dirty_mask() { sysmem_mrt_dirty_mask_ = 0xFFu; }""",
    "ib_writer.hpp WFI dedup & MRT dirty mask accessors",
)

rep_once(
    ib_hpp,
    """        barrier_cche_invalidated_ = false;
        barrier_wfi_done_ = false;
    }""",
    """        barrier_cche_invalidated_ = false;
        barrier_wfi_done_ = false;
        last_pkt_was_wfi_ = false;
    }""",
    "ib_writer.hpp reset_barrier_state clears last_pkt_was_wfi_",
)

rep_once(
    ib_hpp,
    """    bool hw_3d_init_emitted_ = false;
    uint32_t a8_sideband_cnt_ = 0u;""",
    """    bool hw_3d_init_emitted_ = false;
    bool last_pkt_was_wfi_ = false;
    uint8_t sysmem_mrt_dirty_mask_ = 0xFFu;
    uint32_t a8_sideband_cnt_ = 0u;""",
    "ib_writer.hpp fields",
)

# ---------------------------------------------------------------------------
# 2. ib_writer.cpp: track last_pkt_was_wfi_, reset sysmem_mrt_dirty_mask_,
#    unified 1-WFI dirty-gated emit_a740_fb_fetch_barrier()
# ---------------------------------------------------------------------------
rep_once(
    ib_cpp,
    """    seg.word_count += count;
    return NM_EMIT_OK;
}

void IbWriter::append_claimed_words""",
    """    seg.word_count += count;
    last_pkt_was_wfi_ = false;
    return NM_EMIT_OK;
}

void IbWriter::append_claimed_words""",
    "ib_writer.cpp claim_ib1_words clears last_pkt_was_wfi_",
)

rep_once(
    ib_cpp,
    """    segment_open_ = true;
    hw_3d_init_emitted_ = false;
    reset_barrier_state();""",
    """    segment_open_ = true;
    hw_3d_init_emitted_ = false;
    sysmem_mrt_dirty_mask_ = 0xFFu;
    reset_barrier_state();""",
    "ib_writer.cpp open_segment resets sysmem_mrt_dirty_mask_",
)

rep_once(
    ib_cpp,
    """    segment_open_ = false;
    return NM_EMIT_OK;
}

NmEmitStatus IbWriter::begin_pass""",
    """    segment_open_ = false;
    sysmem_mrt_dirty_mask_ = 0xFFu;
    last_pkt_was_wfi_ = false;
    return NM_EMIT_OK;
}

NmEmitStatus IbWriter::begin_pass""",
    "ib_writer.cpp close_current_segment resets MRT mask & WFI flag",
)

rep_once(
    ib_cpp,
    """    const uint32_t payload[3] = {0u, 0u, ib2_word_count};
    NmEmitStatus st = emit_pkt7(CP_INDIRECT_BUFFER, payload, 3);""",
    """    const uint32_t payload[3] = {0u, 0u, ib2_word_count};
    sysmem_mrt_dirty_mask_ = 0xFFu;
    NmEmitStatus st = emit_pkt7(CP_INDIRECT_BUFFER, payload, 3);""",
    "ib_writer.cpp emit_ib2_call resets sysmem_mrt_dirty_mask_",
)

rep_once(
    ib_cpp,
    """    batch_.words.push_back(pm4_pkt7_hdr(static_cast<uint8_t>(opcode), static_cast<uint16_t>(count)));
    if (count > 0u) append_claimed_words(eff_payload, count);
    return NM_EMIT_OK;
}

NmEmitStatus IbWriter::emit_context_reg_bunch_raw""",
    """    batch_.words.push_back(pm4_pkt7_hdr(static_cast<uint8_t>(opcode), static_cast<uint16_t>(count)));
    if (count > 0u) append_claimed_words(eff_payload, count);
    last_pkt_was_wfi_ = (opcode == CP_WAIT_FOR_IDLE && count == 0u);
    return NM_EMIT_OK;
}

NmEmitStatus IbWriter::emit_context_reg_bunch_raw""",
    "ib_writer.cpp emit_pkt7 updates last_pkt_was_wfi_",
)

rep_once(
    ib_cpp,
    """    const uint32_t hdr = pm4_pkt7_hdr(static_cast<uint8_t>(CP_CONTEXT_REG_BUNCH),
                                      static_cast<uint16_t>(count * 2u));""",
    """    last_pkt_was_wfi_ = false;
    const uint32_t hdr = pm4_pkt7_hdr(static_cast<uint8_t>(CP_CONTEXT_REG_BUNCH),
                                      static_cast<uint16_t>(count * 2u));""",
    "ib_writer.cpp emit_context_reg_bunch_raw clears last_pkt_was_wfi_",
)

rep_once(
    ib_cpp,
    """NmEmitStatus IbWriter::emit_a740_fb_fetch_barrier() {
    // SYSMEM RB-color -> TPL1 framebuffer-fetch barrier (Mesa tu_cmd_buffer.cc:374-398, 10283-10310):
    // 1. Clean color CCU + A7XX blit/resolve cache (+ A750 CACHE_CLEAN for ubwc_coherency_quirk).
    // 2. Drain via CP_WAIT_MEM_WRITES + CP_WAIT_FOR_IDLE before any invalidation.
    // 3. Invalidate color CCU + CACHE_INVALIDATE7 + CP_WAIT_FOR_IDLE.
    const auto emit_ev = [&](enum vgt_event_type ev) -> NmEmitStatus {
        const auto ev0 = CP_EVENT_WRITE7_0(
            .event = ev,
            .write_src = EV_WRITE_USER_32B,
            .write_dst = EV_DST_RAM,
        );
        const uint32_t w0 = static_cast<uint32_t>(ev0.value);
        return emit_pkt7(CP_EVENT_WRITE7, &w0, 1);
    };

    NmEmitStatus st = emit_ev(CCU_CLEAN_COLOR);
    if (st != NM_EMIT_OK) return st;
    st = emit_ev(CCU_RESOLVE_CLEAN);
    if (st != NM_EMIT_OK) return st;
    if (is_a750() || is_a830()) { // W51-S24: A830 CACHE_CLEAN
        st = emit_ev(CACHE_CLEAN);
        if (st != NM_EMIT_OK) return st;
    }

    st = emit_pkt7(CP_WAIT_MEM_WRITES, nullptr, 0);
    if (st != NM_EMIT_OK) return st;
    st = emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
    if (st != NM_EMIT_OK) return st;

    st = emit_ev(CCU_INVALIDATE_COLOR);
    if (st != NM_EMIT_OK) return st;
    st = emit_ev(CACHE_INVALIDATE7);
    if (st != NM_EMIT_OK) return st;

    return emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
}""",
    """NmEmitStatus IbWriter::emit_a740_fb_fetch_barrier() {
    // W51-S29 (NativeMetal PR #78 4e2c112): unified A740+A750+A830 dirty-gated 1-WFI SYSMEM
    // RB-color -> TPL1 framebuffer-fetch barrier, preserving A750/A830 UCHE clean->inv split.
    struct ScopedBarrierEmit {
        bool &flag;
        explicit ScopedBarrierEmit(bool &f) : flag(f) { flag = true; }
        ~ScopedBarrierEmit() { flag = false; }
    } scope(in_barrier_emit_);

    const auto emit_ev = [&](enum vgt_event_type ev) -> NmEmitStatus {
        const auto ev0 = CP_EVENT_WRITE7_0(
            .event = ev,
            .write_src = EV_WRITE_USER_32B,
            .write_dst = EV_DST_RAM,
        );
        const uint32_t w0 = static_cast<uint32_t>(ev0.value);
        return emit_pkt7(CP_EVENT_WRITE7, &w0, 1);
    };

    if (!fast_sync_disabled()) {
        const bool clean_color = (dirty_domains_ & NM_DIRTY_CCU_COLOR) != 0u;
        const bool clean_blit = (dirty_domains_ & NM_DIRTY_BLIT_CACHE) != 0u;
        const bool clean_uche = (dirty_domains_ & (NM_DIRTY_UCHE_WRITE | NM_DIRTY_IMAGE_WRITE)) != 0u;
        const bool need_cp_mem = (dirty_domains_ & NM_DIRTY_CP_MEM_WRITE) != 0u;
        const bool need_clean = clean_color || clean_blit || clean_uche;
        const bool need_uche_inv = need_clean || need_cp_mem || !barrier_uche_invalidated_;
        if (!need_clean && !need_uche_inv && barrier_wfi_done_) {
            return NM_EMIT_OK;
        }
        static const bool sSplitAllBarriers = []() {
            const char *e = getenv("NATIVE_METAL_SPLIT_ALL_BARRIERS");
            return e && e[0] != '\\0' && e[0] != '0';
        }();
        const bool split_clean_inv =
            need_clean && need_uche_inv && (sSplitAllBarriers || ((is_a750() || is_a830()) && clean_uche));

        NmEmitStatus st = NM_EMIT_OK;
        if (clean_color) {
            st = emit_ev(CCU_CLEAN_COLOR);
            if (st != NM_EMIT_OK) return st;
        }
        if (clean_blit) {
            st = emit_ev(CCU_RESOLVE_CLEAN);
            if (st != NM_EMIT_OK) return st;
        }
        if (clean_uche) {
            st = emit_ev(CACHE_CLEAN);
            if (st != NM_EMIT_OK) return st;
        }
        if (split_clean_inv) {
            st = emit_pkt7(CP_WAIT_MEM_WRITES, nullptr, 0);
            if (st != NM_EMIT_OK) return st;
            st = emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
            if (st != NM_EMIT_OK) return st;
        }
        if (need_uche_inv) {
            st = emit_ev(CACHE_INVALIDATE7);
            if (st != NM_EMIT_OK) return st;
        }
        if (need_clean || need_cp_mem) {
            st = emit_pkt7(CP_WAIT_MEM_WRITES, nullptr, 0);
            if (st != NM_EMIT_OK) return st;
        }
        st = emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
        if (st != NM_EMIT_OK) return st;
        if (clean_color) {
            dirty_domains_ &= ~NM_DIRTY_CCU_COLOR;
            barrier_ccu_flushed_ = true;
        }
        if (clean_blit) dirty_domains_ &= ~NM_DIRTY_BLIT_CACHE;
        if (clean_uche) {
            dirty_domains_ &= ~(NM_DIRTY_UCHE_WRITE | NM_DIRTY_IMAGE_WRITE);
            barrier_uche_flushed_ = true;
        }
        if (need_cp_mem) dirty_domains_ &= ~NM_DIRTY_CP_MEM_WRITE;
        if (need_uche_inv) barrier_uche_invalidated_ = true;
        barrier_wfi_done_ = true;
        return NM_EMIT_OK;
    }

    NmEmitStatus st = emit_ev(CCU_CLEAN_COLOR);
    if (st != NM_EMIT_OK) return st;
    st = emit_ev(CCU_RESOLVE_CLEAN);
    if (st != NM_EMIT_OK) return st;
    if (is_a750() || is_a830()) { // W51-S24: A830 CACHE_CLEAN
        st = emit_ev(CACHE_CLEAN);
        if (st != NM_EMIT_OK) return st;
    }

    st = emit_pkt7(CP_WAIT_MEM_WRITES, nullptr, 0);
    if (st != NM_EMIT_OK) return st;
    st = emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
    if (st != NM_EMIT_OK) return st;

    st = emit_ev(CCU_INVALIDATE_COLOR);
    if (st != NM_EMIT_OK) return st;
    st = emit_ev(CACHE_INVALIDATE7);
    if (st != NM_EMIT_OK) return st;

    return emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
}""",
    "ib_writer.cpp unified 1-WFI dirty-gated emit_a740_fb_fetch_barrier",
)

# ---------------------------------------------------------------------------
# 3. sysmem_3d.cpp: WFI dedup before RB_CCU_CNTL + SYSMEM MRT dirty mask skip
# ---------------------------------------------------------------------------
rep_once(
    sys_cpp,
    """uint32_t sysmem_color_bpp(uint16_t fmt) {""",
    """static bool mrt_skip_disabled() {
    static const bool sDisabled = []() {
        const char *e = getenv("NATIVE_METAL_DISABLE_MRT_SKIP");
        return e && e[0] != '\\0' && e[0] != '0';
    }();
    return sDisabled;
}

uint32_t sysmem_color_bpp(uint16_t fmt) {""",
    "sysmem_3d.cpp mrt_skip_disabled helper",
)

rep_once(
    sys_cpp,
    """    // A7XX RB_CCU_CNTL (0x8e07) is a non-context static reg requiring WFI + PKT4, NEVER CRB
    // (Mesa tu_cmd_buffer.cc:2169-2189, golden sub1.txt:500, #214.1).
    NmEmitStatus st = writer.emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
    if (st != NM_EMIT_OK) return st;
    st = writer.emit_reg32(ccu_cntl);""",
    """    // A7XX RB_CCU_CNTL (0x8e07) is a non-context static reg requiring WFI + PKT4, NEVER CRB
    // (Mesa tu_cmd_buffer.cc:2169-2189, golden sub1.txt:500, #214.1).
    // W51-S29 (NativeMetal PR #76 c546e5d): skip duplicate back-to-back WFI.
    NmEmitStatus st = NM_EMIT_OK;
    if (!writer.last_pkt_was_wfi()) {
        st = writer.emit_pkt7(CP_WAIT_FOR_IDLE, nullptr, 0);
        if (st != NM_EMIT_OK) return st;
    }
    st = writer.emit_reg32(ccu_cntl);""",
    "sysmem_3d.cpp WFI dedup before RB_CCU_CNTL",
)

rep_once(
    sys_cpp,
    """    // Program active RB_MRT[0..7] Sysmem buffers and explicitly zero inactive/sparse MRTs (#225.2).
    enum a6xx_format mrt0_hw_fmt = FMT6_NONE;
    for (uint32_t i = 0; i < 8u; ++i) {
        const bool active = (i < pl.color_count && pl.colors[i].pixel_format != NM_FMT_NONE);
        if (active) {""",
    """    // Program active RB_MRT[0..7] Sysmem buffers and zero inactive/sparse MRTs that may be dirty (#225.2 / W51-S29).
    const bool disable_mrt_skip = mrt_skip_disabled();
    const uint8_t prev_mrt_dirty_mask = writer.sysmem_mrt_dirty_mask();
    uint8_t active_mrt_mask = 0u;
    enum a6xx_format mrt0_hw_fmt = FMT6_NONE;
    for (uint32_t i = 0; i < 8u; ++i) {
        const bool active = (i < pl.color_count && pl.colors[i].pixel_format != NM_FMT_NONE);
        if (active) {
            active_mrt_mask |= static_cast<uint8_t>(1u << i);""",
    "sysmem_3d.cpp MRT dirty mask begin",
)

rep_once(
    sys_cpp,
    """            bunch.push_back({cflag_pitch.reg, static_cast<uint32_t>(cflag_pitch.value)});
        } else {
            const auto info = RB_MRT_BUF_INFO(A7XX, i, .dword = 0u);""",
    """            bunch.push_back({cflag_pitch.reg, static_cast<uint32_t>(cflag_pitch.value)});
        } else if (disable_mrt_skip || (prev_mrt_dirty_mask & (1u << i)) != 0u) {
            const auto info = RB_MRT_BUF_INFO(A7XX, i, .dword = 0u);""",
    "sysmem_3d.cpp MRT dirty mask skip clean inactive slots",
)

rep_once(
    sys_cpp,
    """    st = writer.emit_context_reg_bunch(bunch);
    if (st != NM_EMIT_OK) return st;

    // Reset full Metal default dynamic render-encoder state at every Sysmem pass begin""",
    """    st = writer.emit_context_reg_bunch(bunch);
    if (st != NM_EMIT_OK) return st;

    if (!disable_mrt_skip) {
        writer.set_sysmem_mrt_dirty_mask(active_mrt_mask);
    }

    // Reset full Metal default dynamic render-encoder state at every Sysmem pass begin""",
    "sysmem_3d.cpp update sysmem_mrt_dirty_mask",
)

# ---------------------------------------------------------------------------
# 4. emitter.cpp: in-pass barrier budget 32 -> 80 + GMEM MRT mask reset
# ---------------------------------------------------------------------------
rep_once(
    em_cpp,
    """                if (!record_only) {
                    if (fb_fetch_only) {
                        rs = dst_writer.ensure_budget(32, 0, 0, NM_IB_SEG_HAS_POST_BARRIER);
                        if (rs != NM_EMIT_OK) return rs;
                        return dst_writer.emit_a740_fb_fetch_barrier();
                    }
                    rs = dst_writer.ensure_budget(32, 0, 0, NM_IB_SEG_HAS_POST_BARRIER);""",
    """                if (!record_only) {
                    if (fb_fetch_only) {
                        rs = dst_writer.ensure_budget(80, 0, 0, NM_IB_SEG_HAS_POST_BARRIER);
                        if (rs != NM_EMIT_OK) return rs;
                        return dst_writer.emit_a740_fb_fetch_barrier();
                    }
                    rs = dst_writer.ensure_budget(80, 0, 0, NM_IB_SEG_HAS_POST_BARRIER);""",
    "emitter.cpp in-pass NM_CMD_BARRIER budget 32->80",
)

rep_once(
    em_cpp,
    """                    if (rp.render_mode == NM_RENDER_MODE_GMEM) {
                        // Locate matching NM_CMD_END_PASS.""",
    """                    if (rp.render_mode == NM_RENDER_MODE_GMEM) {
                        writer.reset_sysmem_mrt_dirty_mask();
                        // Locate matching NM_CMD_END_PASS.""",
    "emitter.cpp reset MRT dirty mask on GMEM pass",
)

# ---------------------------------------------------------------------------
# 5. NativeAdrenoMetalV2.mm: Snapdragon-Hackintosh PR #20 f22a67c + 7a26f74
#    Order adjacent direct IOSurface writes and scheduled notification callbacks
# ---------------------------------------------------------------------------
rep_once(
    mm,
    "    uint64_t _issuedSubmitSeq;",
    """    uint64_t _surfaceWriterSeq;
    uint64_t _surfaceWriterFence;
    uint64_t _issuedSubmitSeq;""",
    "MM _surfaceWriterSeq/_surfaceWriterFence ivars",
)

rep_once(
    mm,
    "    uint64_t _committedDirectWriteId;",
    """    BOOL _writesDirectSurface;
    uint64_t _committedDirectWriteId;""",
    "MM _writesDirectSurface ivar",
)

rep_once(
    mm,
    """        collectEntries(_curBatchShadowSyncs);
        for (const NMV2DirectAccessRecord &d : _curBatchDirectAccesses) {
            if (d.isWrite && d.range.byteExtent > 0ULL) writeRanges.push_back(d.range);
        }""",
    """        collectEntries(_curBatchShadowSyncs);
        for (const NMV2DirectAccessRecord &d : _curBatchDirectAccesses) {
            if (!d.isWrite || !d.range.byteExtent) continue;
            writeRanges.push_back(d.range);
            if (d.range.iosurfaceId || d.range.fallbackSurfPtr) _writesDirectSurface = YES;
        }""",
    "MM detect _writesDirectSurface on commit",
)

rep_once(
    mm,
    "- (void)_executeCommitOnSubmitQueue {",
    """- (void)_executeCommitOnSubmitQueue {
    // W51-S29 (Snapdragon-Hackintosh PR #20 f22a67c+7a26f74):
    // Carry one producer fence across consecutive submissions on the same queue.
    uint64_t precedingFence = 0;
    if (_queue && _queue->_surfaceWriterFence) {
        if (_submitSeq > 1 && _queue->_surfaceWriterSeq == _submitSeq - 1)
            precedingFence = _queue->_surfaceWriterFence;
        _queue->_surfaceWriterSeq = 0;
        _queue->_surfaceWriterFence = 0;
    }""",
    "MM consume preceding _surfaceWriterFence",
)

rep_once(
    mm,
    """    BOOL needSchedDrainer = NO;
    NMV2_LOCK(self) {
        _resolvedCallbackQueue = cbQ;""",
    """    static const bool orderSurfaces = [] {
        const char *opt = getenv("NATIVE_METAL_SURFACE_CALLBACK");
        return !opt || *opt != '0';
    }();
    uint64_t callbackFence = 0;
    BOOL needSchedDrainer = NO;
    NMV2_LOCK(self) {
        _resolvedCallbackQueue = cbQ;
        // A separate empty CB can publish the preceding direct IOSurface from a scheduled handler.
        if ((_writesDirectSurface || precedingFence) && orderSurfaces &&
            _queue && _submitSeq && cbQ && cbQ == _queue->_callbackQueue &&
            !_queue->_rtCallbackExecutor && !hasAnyPresent && !hasExistingError &&
            commitRc == NM_V2_OK && st && st->_dev && submittedFence &&
            !tailReservationsHeld && !tailExplicitShadowSyncs.count && !segs.count &&
            !_hasEventWaits && !_pendingEventSignals.count && !waits.count) {
            if (!_scheduledHandlers.count && _writesDirectSurface) {
                _queue->_surfaceWriterSeq = _submitSeq;
                _queue->_surfaceWriterFence = submittedFence;
            } else if (_scheduledHandlers.count && precedingFence && !_hasGpuCommands &&
                       tailDirectAccesses.empty() && !tailDeferredUboCopies.count &&
                       !_diagDrawCount && !_diagDispatchCount) {
                callbackFence = precedingFence;
            }
        }""",
    "MM track/consume callbackFence for adjacent IOSurface callbacks",
)

rep_once(
    mm,
    """        [self _markSubmitDoneWithQueue:cbQ];
        [self _runScheduledDrainerOnQueue:cbQ];""",
    """        [self _markSubmitDoneWithQueue:cbQ];
        [self _runScheduledDrainerOnQueue:cbQ afterFence:callbackFence];""",
    "MM pass callbackFence to _runScheduledDrainerOnQueue:afterFence:",
)

rep_once(
    mm,
    """    if (launchDrainer) {
        [self _runScheduledDrainerOnQueue:cbQ];
    }""",
    """    if (launchDrainer) {
        [self _runScheduledDrainerOnQueue:cbQ afterFence:0];
    }""",
    "MM pass afterFence:0 on late addScheduledHandler",
)

rep_once(
    mm,
    """- (void)_runScheduledDrainerOnQueue:(dispatch_queue_t)cbQ {
    void (^runBlock)(void) = ^{""",
    """- (void)_runScheduledDrainerOnQueue:(dispatch_queue_t)cbQ afterFence:(uint64_t)producer {
    void (^runBlock)(void) = ^{
        if (producer) {
            NMV2DeviceState *state = self->_deviceState ?: nm_v2_state(self->_device);
            const int32_t rc = state && state->_dev
                ? nm_v2_wait_fence(state->_dev, producer, nm_v2_fence_wait_timeout_ns())
                : NM_V2_ERR_BACKEND;
            static const bool trace = [] {
                const char *opt = getenv("NATIVE_METAL_SURFACE_TRACE");
                return opt && *opt == '1';
            }();
            if (rc != NM_V2_OK || trace) {
                nm_v2_oslog_err("W51S29-SURFWAIT f=%llu rc=%d", (unsigned long long)producer, (int)rc);
            }
        }""",
    "MM _runScheduledDrainerOnQueue:afterFence: implementation",
)

rep_once(
    mm,
    """                         _scheduledHandlers.count == 0 &&
                         _pendingEventSignals.count == 0 &&""",
    """                         _scheduledHandlers.count == 0 &&
                         !_schedDispatchInFlight && !_schedDrainerActive &&
                         _pendingEventSignals.count == 0 &&""",
    "MM guard direct wait while scheduled callback delivery is in flight",
)

# Tag version W51-S29
mtxt = mm.read_text("utf-8")
if "W51-S28" in mtxt:
    mm.write_text(mtxt.replace("W51-S28", "W51-S29"), encoding="utf-8")
    print("[OK] tagged W51-S29", flush=True)

# ---------------------------------------------------------------------------
# 6. Build arm64 iOS W51-S29.bundle
# ---------------------------------------------------------------------------
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
AR = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "ar"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# 6a. Rebuild modified pm4-a740 objs -> libpm4_a740_arm64.a
pm4_obj_dir = OUT / "pm4_obj"
pm4_obj_dir.mkdir(exist_ok=True)
for o in (OUT27 / "pm4_obj").glob("*.o"):
    shutil.copyfile(o, pm4_obj_dir / o.name)

pm4_incs = [
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/src"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "schema/include"),
]
for src_p, obj_name in [
    (ib_cpp, "ib_writer.cpp.o"),
    (sys_cpp, "sysmem_3d.cpp.o"),
    (em_cpp, "emitter.cpp.o"),
]:
    subprocess.run(
        [CLANGXX, *COMMON_FLAGS, "-std=c++20", *pm4_incs, "-c", str(src_p), "-o", str(pm4_obj_dir / obj_name)],
        check=True,
    )
    print(f"[PASS] Compiled {obj_name}", flush=True)

pm4_lib = OUT / "libpm4_a740_arm64.a"
if pm4_lib.exists():
    pm4_lib.unlink()
subprocess.run([AR, "rcs", str(pm4_lib), *map(str, sorted(pm4_obj_dir.glob("*.o")))], check=True)
print(f"[PASS] Rebuilt {pm4_lib} ({pm4_lib.stat().st_size} B)", flush=True)

# 6b. Compile NativeAdrenoMetalV2.mm
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
air_lib = OUT27 / "libair_to_nir_arm64.a"
assert rust_lib.is_file() and air_lib.is_file()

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

# 6c. Link + strip + 4K ad-hoc codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s29.bundle"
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
summary = {"stage": "W51-S29-Goal4-Finale", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S29_SUMMARY:", json.dumps(summary), flush=True)
