import os, subprocess

mm_path = os.path.expanduser("~/w51-nmv2-build/NativeMetal/objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm")
txt = open(mm_path, "r", encoding="utf-8").read()

# Backup before W51-S22
bak_path = mm_path + ".w51s21.bak"
if not os.path.exists(bak_path):
    open(bak_path, "w", encoding="utf-8").write(txt)
else:
    # Start cleanly from W51-S21 backup so script is idempotent
    txt = open(bak_path, "r", encoding="utf-8").read()

def replace_once(s, old, new, label):
    cnt = s.count(old)
    assert cnt == 1, f"{label}: expected 1 match, got {cnt}"
    return s.replace(old, new, 1)

# 1. P1-1: Fixed-priority PRI 48R RealtimeExecutor (NativeMetal ade6b0b)
txt = replace_once(
    txt,
"""    static std::shared_ptr<RealtimeExecutor> create(
        const char *name,
        bool adoptRtPolicy = true,
        qos_class_t qos = QOS_CLASS_USER_INTERACTIVE) {
        std::shared_ptr<RealtimeExecutor> e(new RealtimeExecutor(name, adoptRtPolicy, qos));
        if (!e->start()) return nullptr;
        return e;
    }""",
"""    static std::shared_ptr<RealtimeExecutor> create(
        const char *name,
        bool adoptRtPolicy = true,
        qos_class_t qos = QOS_CLASS_USER_INTERACTIVE,
        int32_t fixedImportance = -1) {
        std::shared_ptr<RealtimeExecutor> e(new RealtimeExecutor(name, adoptRtPolicy, qos, fixedImportance));
        if (!e->start()) return nullptr;
        return e;
    }""",
    "RealtimeExecutor::create"
)

txt = replace_once(
    txt,
"""    explicit RealtimeExecutor(const char *name, bool adoptRtPolicy, qos_class_t qos)
        : name_(name ? name : "nmv2-realtime-executor"),
          adoptRtPolicy_(adoptRtPolicy),
          qos_(qos) {}""",
"""    explicit RealtimeExecutor(const char *name, bool adoptRtPolicy, qos_class_t qos, int32_t fixedImportance)
        : name_(name ? name : "nmv2-realtime-executor"),
          adoptRtPolicy_(adoptRtPolicy),
          qos_(qos),
          fixedImportance_(fixedImportance) {}""",
    "RealtimeExecutor ctor"
)

txt = replace_once(
    txt,
"""    static void *threadMain(void *arg) {
        std::shared_ptr<RealtimeExecutor> self = std::move(*static_cast<std::shared_ptr<RealtimeExecutor> *>(arg));
        delete static_cast<std::shared_ptr<RealtimeExecutor> *>(arg);
        pthread_setname_np(self->name_.c_str());
        self->run();
        return nullptr;
    }""",
"""    static void *threadMain(void *arg) {
        std::shared_ptr<RealtimeExecutor> self = std::move(*static_cast<std::shared_ptr<RealtimeExecutor> *>(arg));
        delete static_cast<std::shared_ptr<RealtimeExecutor> *>(arg);
        pthread_setname_np(self->name_.c_str());
        if (self->fixedImportance_ >= 0) {
            ThreadRtPolicy fp{};
            fp.kind = ThreadRtPolicy::kFixed;
            // Clamp importance <= 32 (base 31 + 32 = PRI 63R), strictly below WindowServer (79R) / CoreAudio (97R).
            fp.precedence.importance = self->fixedImportance_ > 32 ? 32 : self->fixedImportance_;
            if (applyToCurrentThread(fp)) {
                self->adoptedKind_.store(ThreadRtPolicy::kFixed, std::memory_order_release);
            }
        }
        self->run();
        return nullptr;
    }""",
    "RealtimeExecutor threadMain"
)

txt = replace_once(
    txt,
"""    std::string name_;
    bool adoptRtPolicy_{true};
    qos_class_t qos_{QOS_CLASS_USER_INTERACTIVE};
    pthread_t thread_{};""",
"""    std::string name_;
    bool adoptRtPolicy_{true};
    qos_class_t qos_{QOS_CLASS_USER_INTERACTIVE};
    int32_t fixedImportance_{-1};
    pthread_t thread_{};""",
    "RealtimeExecutor fixedImportance member"
)

txt = replace_once(
    txt,
"""    if (st && st->_useRealtimeExecutors) {
        q->_rtSubmitExecutor = nm_v2_rt_sync::RealtimeExecutor::create("org.blu-sharky.NativeAdrenoMetalV2.rt-submit");
        q->_rtCallbackExecutor = nm_v2_rt_sync::RealtimeExecutor::create("org.blu-sharky.NativeAdrenoMetalV2.rt-callback");
    }""",
"""    if (st && st->_useRealtimeExecutors) {
        q->_rtSubmitExecutor = nm_v2_rt_sync::RealtimeExecutor::create("org.blu-sharky.NativeAdrenoMetalV2.rt-submit");
        q->_rtCallbackExecutor = nm_v2_rt_sync::RealtimeExecutor::create("org.blu-sharky.NativeAdrenoMetalV2.rt-callback");
    } else {
        // W51-S22 (NativeMetal ade6b0b): Fixed-priority PRI 48R non-decaying submit executor
        // for client app queues so heavy GPU submit loops stay on big cores (NM_V2_GCD_SUBMIT=1 opt-out).
        static const BOOL sGcdSubmitOptOut = []() {
            const char *e = getenv("NM_V2_GCD_SUBMIT");
            return (e && e[0] != '\\0' && e[0] != '0') ? YES : NO;
        }();
        if (!sGcdSubmitOptOut) {
            q->_rtSubmitExecutor = nm_v2_rt_sync::RealtimeExecutor::create(
                "org.blu-sharky.NativeAdrenoMetalV2.app-submit",
                false, QOS_CLASS_USER_INTERACTIVE, 17); // base 31 + 17 = PRI 48R
        }
    }""",
    "newCommandQueue PRI 48R submit executor"
)

# 2. P0-6: CB-reused NMV2BindlessRefStorage _cbBlRefs[2] + _parallelBlRefs (NativeMetal 3706d81)
txt = replace_once(
    txt,
"""struct NMV2RenderSlotTable {""",
"""struct NMV2BindlessRefStorage {
    uint64_t stackIds[64];
    uint32_t stackGens[64];
    uint16_t stackKinds[64];
    uint16_t stackFlags[64];
    uint8_t stackWrites[64];
    uint32_t stackCount = 0u;
    std::vector<uint64_t> heapIds;
    std::vector<uint32_t> heapGens;
    std::vector<uint16_t> heapKinds;
    std::vector<uint16_t> heapFlags;
    std::vector<uint8_t> heapWrites;
    inline void reset() noexcept {
        stackCount = 0u;
        if (__builtin_expect(!heapIds.empty(), 0)) {
            heapIds.clear();
            heapGens.clear();
            heapKinds.clear();
            heapFlags.clear();
            heapWrites.clear();
        }
    }
};

struct NMV2RenderSlotTable {""",
    "Hoist NMV2BindlessRefStorage struct"
)

txt = replace_once(
    txt,
"""    BOOL _hasRotatedWrite; // W51-S20""",
"""    BOOL _hasRotatedWrite; // W51-S20
    NMV2BindlessRefStorage _cbBlRefs[2]; // W51-S22 (NativeMetal 3706d81)""",
    "Add _cbBlRefs[2] to NMV2CommandBuffer"
)

txt = replace_once(
    txt,
"""    __unsafe_unretained NMV2RenderPipelineState *_lastFsBindlessPso;
    std::vector<NMV2CmdPhysAccess> _scratchPhysAcc;""",
"""    __unsafe_unretained NMV2RenderPipelineState *_lastFsBindlessPso;
    std::vector<NMV2CmdPhysAccess> _scratchPhysAcc;
    std::unique_ptr<NMV2BindlessRefStorage[]> _parallelBlRefs; // W51-S22""",
    "Add _parallelBlRefs to NMV2RenderCommandEncoder"
)

txt = replace_once(
    txt,
"""    struct NMV2BindlessRefStorage {
        uint64_t stackIds[64];
        uint32_t stackGens[64];
        uint16_t stackKinds[64];
        uint16_t stackFlags[64];
        uint8_t stackWrites[64];
        uint32_t stackCount = 0u;
        std::vector<uint64_t> heapIds;
        std::vector<uint32_t> heapGens;
        std::vector<uint16_t> heapKinds;
        std::vector<uint16_t> heapFlags;
        std::vector<uint8_t> heapWrites;
    };
    NMV2BindlessRefStorage blRefs[2];""",
"""    NMV2BindlessRefStorage *blRefs = nullptr;
    if (__builtin_expect(!_ownsSlots, 1)) {
        blRefs = _cmdBuf->_cbBlRefs;
    } else {
        if (!_parallelBlRefs) {
            _parallelBlRefs = std::make_unique<NMV2BindlessRefStorage[]>(2);
        }
        blRefs = _parallelBlRefs.get();
    }""",
    "Replace per-draw stack blRefs with CB-reused _cbBlRefs"
)

txt = replace_once(
    txt,
"""            if (blCount >= 2u) return NO;
            NMV2BindlessRefStorage &rs = blRefs[blCount];""",
"""            if (blCount >= 2u) return NO;
            NMV2BindlessRefStorage &rs = blRefs[blCount];
            rs.reset();""",
    "Reset rs before use"
)

# 3. Also inspect & bump version tag string for W51-S22 if present
if "W51-S21" in txt:
    txt = txt.replace("W51-S21", "W51-S22")

open(mm_path, "w", encoding="utf-8").write(txt)
print("Patched NativeAdrenoMetalV2.mm for W51-S22 successfully!")
