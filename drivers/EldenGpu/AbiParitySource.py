"""Post-derivation overlay for M3.1 A830 Kext ABI Parity (UniXNU/Adreno740#32).

Chained strictly AFTER RuntimeSource, MaintenanceSource, and SubmitSource in
tools/prepare_gpu_runtime.py so existing pins, hashes, and 30-phase offline
gates remain intact. Every anchor must match exactly once; drift fails loudly.

Aligned upgrades from UniXNU/Adreno740#32 (merge 18384cb4f5):
  1. Method 19 (SubmitManifest, 4080 B) 16B legacy vs 24B HasCpuTags dual-ABI
     dispatch + Method 20 (GetSurfaceGen, 8B/8B) + native_adreno_method_stats[24][4]
     + all 7 ABI static_asserts.
  2. NativeAdrenoGlobalImportIndex.h + NativeAdrenoPhysPageIndex.h + 256-slot
     SurfaceGenTable keyed by 4-tuple (first_pa, mid_pa, last_pa, byte_len) +
     hasPartialAlias() conservative overflow guard.
  3. Wave 3 R2-1 'STAT' 4 KiB RO shared status page + 64 B NativeAdrenoSharedStatus
     seqlock snapshot + A830 single-ring parity (ring_retired[1] == ring_retired[0])
     + 67b1f32640 preemptDead keep-alive semantics.
  4. 1876c27c67 Job::reset() + static_assert(__is_trivially_copyable(Job))
     eliminating 12 KiB kernel stack temporaries in submit/release/submitManifest.
  5. a79222db38 honest Qualcomm vendor-id (0x5143u) + A830 device-id fallback
     (NativeAdrenoChipA830 = 0x44050001u, never A740 0x43050a01u).
  6. R1-1 bool coherent=false zero-fill clean skip on descriptor path only
     (respecting A830's no-page-pool model).
  7. a5304def45 M4.6 OPT-E1 per-surface producer fence query
     (NativeAdrenoSurfaceFenceInfo, surfaceFenceProgress, native_adreno_surface_fence).
  8. e1cca22db7 M4.8 Component C lock-free one-shot DisplayFenceWatch hooks
     (native_adreno_{register_display_wake,arm_display_watch,disarm_display_watch}).

Explicitly skipped: 0da84071a6d0 (A740 dual-ring preemption idleStuck fix).
"""
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(source, anchor, replacement, label):
    count = source.count(anchor)
    if count != 1:
        raise ValueError(label + ' anchor count ' + str(count))
    return source.replace(anchor, replacement)


def pin():
    return json.loads((HERE / 'upstream/abi-parity-source.json').read_text())


def copy_additive_headers(out_dir):
    """Copy additive headers into derived dir and verify their pinned SHA-256."""
    out = Path(out_dir)
    spec = pin()
    copied = {}
    for name, expected_sha in spec['additive_headers'].items():
        src = HERE / 'upstream' / name
        data = src.read_bytes()
        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != expected_sha:
            raise ValueError('Additive header differs from pin: ' + name)
        (out / name).write_bytes(data)
        copied[name] = actual_sha
    return copied


def abi_h(text):
    text = once(text,
        '    uint32_t shareability;        /* 2 outer, 3 inner */\n'
        '    uint32_t reserved;            /* zero */\n',
        '    uint32_t shareability;        /* 2 outer, 3 inner */\n'
        '    uint32_t reserved;            /* NativeAdrenoMapFlag* (0 = default) */\n',
        'abi_h map reserved comment')
    text = once(text,
        '    NativeAdrenoMethodNote = 18,\n',
        '    NativeAdrenoMethodNote = 18,\n'
        '    NativeAdrenoMethodSubmitManifest = 19,\n'
        '    NativeAdrenoMethodGetSurfaceGen = 20,\n'
        '    NativeAdrenoMethodSubmitManifestFlex = 21,\n'
        '    NativeAdrenoAbiMaxManifestAccesses = 40,\n'
        '    NativeAdrenoAbiMaxManifestLegacyAccesses = 60,\n'
        '    NativeAdrenoAbiMaxManifestFlexBuffers = 32,\n'
        '    NativeAdrenoAbiMaxManifestFlexAccesses = 160,\n'
        '    NativeAdrenoAbiMaxManifestFlexEntries = 168,\n'
        '    NativeAdrenoAbiMaxManifestFlexWireBytes = 4080,\n',
        'abi method enums')
    text = once(text,
        '    NativeAdrenoParamsMemoryPressure = 4   /* now: the system could not give the last user BO its memory; give cached BOs back */\n'
        '};\n',
        '    NativeAdrenoParamsMemoryPressure = 4,  /* now: the system could not give the last user BO its memory; give cached BOs back */\n'
        '    NativeAdrenoParamsSubmitManifest = 8,      /* Method 19 accepted for OBS-3 / OPT-A1 */\n'
        '    NativeAdrenoParamsSubmitManifestSeed = 16, /* Method 19 24 B cpu_tag (P0-B1) + Method 20 GetSurfaceGen (3D-4) */\n'
        '    NativeAdrenoParamsStatusPage = 32,          /* M4.9 R2-1: RO shared fence/status page (\'STAT\') */\n'
        '    NativeAdrenoParamsSubmitManifestFlex = 64,  /* Method 21 variable-split manifest (0 until wired) */\n'
        '    NativeAdrenoParamsImportRwCoherent = 128,   /* PR #37 Fix A: opt-in WB-IS RW import coherent (elden-gpu-impw-coherent=1) */\n'
        '    NativeAdrenoParamsImportUncachedProbe = 256 /* PR #37 BoMap RequireUncached WC probe */\n'
        '};\n',
        'abi params flags')
    text = once(text,
        '#if defined(__cplusplus)\n',
        'enum {\n'
        '    NativeAdrenoMapFlagRequireUncached = 1u << 0,\n'
        '};\n'
        'enum {\n'
        '    NativeAdrenoManifestFlagHasManifest   = 1u << 0,\n'
        '    NativeAdrenoManifestFlagComplete      = 1u << 1,\n'
        '    NativeAdrenoManifestFlagHasCpuTags    = 1u << 2,\n'
        '    NativeAdrenoManifestFlagKnownMask     = 0x0000ff07u,\n'
        '    NativeAdrenoManifestReasonShift       = 8,\n'
        '    NativeAdrenoManifestReasonMask        = 0xffu,\n'
        '    NativeAdrenoAccessFlagRead            = 1u << 30,\n'
        '    NativeAdrenoAccessFlagWrite           = 1u << 31,\n'
        '    NativeAdrenoAccessPageCountMask       = 0x3fffffffu\n'
        '};\n'
        'struct NativeAdrenoAbiSubmitAccessLegacy {\n'
        '    uint64_t handle;          /* client BO handle from BoImport / BoAlloc */\n'
        '    uint32_t offset_pages;    /* 4 KiB page offset into BO */\n'
        '    uint32_t pages_and_flags; /* bits [29:0] page_count (>0), bit 30 READ, bit 31 WRITE */\n'
        '};\n'
        'struct NativeAdrenoAbiSubmitAccess {\n'
        '    uint64_t handle;          /* client BO handle from BoImport / BoAlloc */\n'
        '    uint32_t offset_pages;    /* 4 KiB page offset into BO */\n'
        '    uint32_t pages_and_flags; /* bits [29:0] page_count (>0), bit 30 READ, bit 31 WRITE */\n'
        '    uint64_t cpu_tag;         /* M4.8 P0-B1: 0 = untracked/no-skip; bit63=1 | ((cpu_gen & 0x7fffffff)<<32) | seed */\n'
        '};\n'
        'struct NativeAdrenoAbiSubmitManifest {\n'
        '    struct NativeAdrenoAbiSubmit       base;            /* 3,104 B (exact prefix) */\n'
        '    uint32_t                           manifest_flags;  /* bit0 HAS, bit1 COMPLETE, bit2 HAS_CPU_TAGS, bits[15:8] reasons */\n'
        '    uint32_t                           access_count;    /* 0..40 (HasCpuTags=1) or 0..60 (HasCpuTags=0) */\n'
        '    uint64_t                           manifest_seq;    /* monotonic per-client sequence */\n'
        '    struct NativeAdrenoAbiSubmitAccess accesses[NativeAdrenoAbiMaxManifestAccesses]; /* 40 * 24 = 960 B */\n'
        '};\n'
        'struct NativeAdrenoAbiSubmitManifestFlexHdr {\n'
        '    uint32_t buffer_count;\n'
        '    uint32_t access_count;\n'
        '    uint32_t manifest_flags;\n'
        '    uint32_t reserved;\n'
        '    uint64_t queue;\n'
        '    uint64_t wait_fence;\n'
        '    uint64_t wait_timeout_ns;\n'
        '    uint64_t manifest_seq;\n'
        '};\n'
        'struct NativeAdrenoAbiSurfaceGenQuery {\n'
        '    uint64_t handle;          /* client BO handle from BoImport */\n'
        '};\n'
        'struct NativeAdrenoAbiSurfaceGenReply {\n'
        '    uint64_t gen;             /* ((uint64_t)overflow_gen << 32) | entry_gen; 0 if untracked/unmapped */\n'
        '};\n'
        'enum {\n'
        '    NativeAdrenoStatusPageType   = 0x53544154u, /* \'STAT\' for IOConnectMapMemory64 */\n'
        '    NativeAdrenoStatusPageMagic  = 0x41445253u, /* \'ADRS\' */\n'
        '    NativeAdrenoStatusPageVer    = 1u,\n'
        '    NativeAdrenoStatusIrqRetire  = 1u << 0,     /* GPU fence IRQ retirement active & !poisoned */\n'
        '    NativeAdrenoStatusPoisoned   = 1u << 1,     /* submit poisoned */\n'
        '    NativeAdrenoStatusPreemption = 1u << 2      /* dual-ring preemption enabled & !preemptDead */\n'
        '};\n'
        'struct NativeAdrenoSharedStatus {\n'
        '    uint32_t magic;           /* +0x00: NativeAdrenoStatusPageMagic (\'ADRS\') */\n'
        '    uint32_t version;         /* +0x04: NativeAdrenoStatusPageVer (1) */\n'
        '    uint32_t seq;             /* +0x08: seqlock (even=stable, odd=updating) */\n'
        '    uint32_t flags;           /* +0x0C: NativeAdrenoStatus* bits */\n'
        '    uint32_t submitted;       /* +0x10: latest issued fence */\n'
        '    uint32_t global_retired;  /* +0x14: max fence with ZERO active jobs <= global_retired */\n'
        '    uint32_t ring_retired[2]; /* +0x18: per-ring max fence; A830 single-ring ring_retired[1] == ring_retired[0] */\n'
        '    uint32_t fault_epoch;     /* +0x20: increments on ANY global OR per-VM fault */\n'
        '    uint32_t suspends;        /* +0x24: mirrors NativeAdrenoStatus::suspends() (low 32b) */\n'
        '    uint32_t recovery_epoch;  /* +0x28: mirrors NativeAdrenoSubmit::recovery_epoch_ */\n'
        '    uint32_t reserved[5];     /* +0x2C..0x3F: pad to 64 B */\n'
        '};\n'
        '#if defined(__cplusplus)\n',
        'abi structs')
    text = once(text,
        'static_assert(sizeof(NativeAdrenoAbiStatus) == 16, "ABI status layout");\n'
        '#endif\n',
        'static_assert(sizeof(NativeAdrenoAbiStatus) == 16, "ABI status layout");\n'
        'static_assert(sizeof(NativeAdrenoAbiSubmitAccess) == 24, "ABI manifest access layout");\n'
        'static_assert(sizeof(NativeAdrenoAbiSubmitManifest) == 4080, "ABI submit manifest layout");\n'
        'static_assert(sizeof(NativeAdrenoAbiSurfaceGenQuery) == 8, "ABI surface gen query layout");\n'
        'static_assert(sizeof(NativeAdrenoAbiSurfaceGenReply) == 8, "ABI surface gen reply layout");\n'
        'static_assert(sizeof(NativeAdrenoAbiSubmitAccessLegacy) == 16, "ABI legacy manifest access layout");\n'
        'static_assert(sizeof(NativeAdrenoAbiSubmitAccessLegacy) * NativeAdrenoAbiMaxManifestLegacyAccesses ==\n'
        '              sizeof(NativeAdrenoAbiSubmitAccess) * NativeAdrenoAbiMaxManifestAccesses, "manifest payload parity");\n'
        'static_assert(sizeof(NativeAdrenoSharedStatus) == 64, "ABI shared status line layout");\n'
        '#endif\n',
        'abi static_asserts')
    return text


def memory_h(text):
    text = once(text,
        '    IOReturn allocateSystem(size_t bytes,unsigned output_bits,size_t byte_budget,bool write_combined,\n'
        '        struct NativeAdrenoSystemPages *prepared=nullptr);\n',
        '    IOReturn allocateSystem(size_t bytes,unsigned output_bits,size_t byte_budget,bool write_combined,\n'
        '        struct NativeAdrenoSystemPages *prepared=nullptr,bool coherent=false);\n',
        'memory_h allocateSystem')
    text = once(text,
        '    static IOReturn prepareSystem(size_t bytes,bool write_combined,struct NativeAdrenoSystemPages *out);\n',
        '    static IOReturn prepareSystem(size_t bytes,bool write_combined,struct NativeAdrenoSystemPages *out,bool coherent=false);\n',
        'memory_h prepareSystem')
    text = once(text,
        'struct NativeAdrenoPhysicalSpan {uint64_t offset,physical,bytes;};\n',
        'struct NativeAdrenoPhysicalSpan {uint64_t offset,physical,bytes;};\n'
        '/* Imported task pages pinned and walked outside the driver\'s lock (NativeAdrenoMemory::prepareImport). */\n'
        'struct NativeAdrenoImportedPages {\n'
        '    IOMemoryDescriptor *descriptor=nullptr;\n'
        '    NativeAdrenoPhysicalSpan *spans=nullptr;\n'
        '    void *task=nullptr;\n'
        '    uint64_t address=0;\n'
        '    size_t bytes=0,span_count=0,span_capacity=0;\n'
        '    unsigned output_bits=0;\n'
        '    bool read_only=false,owner_uncached=false;\n'
        '    uint32_t fail_stage=0;\n'
        '    uint64_t fail_pa=0,fail_offset=0;\n'
        '};\n',
        'memory_h NativeAdrenoImportedPages')
    text = once(text,
        '    IOReturn importTask(void *task,uint64_t address,size_t bytes,unsigned output_bits,size_t byte_budget);\n',
        '    IOReturn importTask(void *task,uint64_t address,size_t bytes,unsigned output_bits,size_t byte_budget);\n'
        '    static IOReturn prepareImport(void *task,uint64_t address,size_t bytes,unsigned output_bits,size_t byte_budget,\n'
        '        struct NativeAdrenoImportedPages *out);\n'
        '    static void discardImport(struct NativeAdrenoImportedPages *);\n'
        '    IOReturn adoptImport(struct NativeAdrenoImportedPages *prepared,void *task,uint64_t address,size_t bytes,\n'
        '        unsigned output_bits,size_t byte_budget);\n',
        'memory_h import outside lock decls')
    text = once(text,
        '    bool writeCombined() const {return write_combined_;}\n',
        '    bool writeCombined() const {return write_combined_;}\n'
        '    bool needsAcquireDeviceWrites() const\n'
        '    {return backed() && prepared_ && !quarantined_ && !(imported_ && owner_uncached_) && (!write_combined_ || imported_);}\n',
        'memory_h needsAcquireDeviceWrites')
    text = once(text,
        'IOReturn NativeAdrenoMaintainPhysicalPages(uint64_t physical,size_t bytes,NativeAdrenoCacheOperation);\n',
        'IOReturn NativeAdrenoMaintainPhysicalPages(uint64_t physical,size_t bytes,NativeAdrenoCacheOperation);\n'
        'IOReturn NativeAdrenoMaintainPhysicalSpans(const struct NativeAdrenoPhysicalSpan *spans,size_t count,\n'
        '    size_t offset,size_t bytes,NativeAdrenoCacheOperation);\n',
        'memory_h maintain spans decl')
    return text


def memory_cpp(text):
    text = once(text,
        'IOReturn NativeAdrenoMemory::prepareSystem(size_t bytes,bool write_combined,NativeAdrenoSystemPages *out)\n',
        'IOReturn NativeAdrenoMemory::prepareSystem(size_t bytes,bool write_combined,NativeAdrenoSystemPages *out,bool coherent)\n',
        'memory_cpp prepareSystem sig')
    text = once(text,
        '    /* Default-attribute pages may still hold the zero fill in a CPU\'s cache: written back here, by physical runs, as allocateSystem would. */\n'
        '    if(!write_combined) {\n',
        '    /* Default-attribute pages may still hold the zero fill in a CPU\'s cache: written back here unless IO-coherent (R1-1). */\n'
        '    if(!write_combined && !coherent) {\n',
        'memory_cpp prepareSystem coherent')
    text = once(text,
        'IOReturn NativeAdrenoMemory::allocateSystem(size_t bytes,unsigned bits,size_t budget,bool write_combined,NativeAdrenoSystemPages *prepared)\n',
        'IOReturn NativeAdrenoMemory::allocateSystem(size_t bytes,unsigned bits,size_t budget,bool write_combined,NativeAdrenoSystemPages *prepared,bool coherent)\n',
        'memory_cpp allocateSystem sig')
    text = once(text,
        '        /* Default-attribute pages may still hold the zero fill in this CPU\'s cache: written back before the GPU reads them. */\n'
        '        if(status==kIOReturnSuccess && !write_combined && !cleaned) {\n',
        '        /* Default-attribute pages may still hold the zero fill in this CPU\'s cache: written back unless IO-coherent (R1-1). */\n'
        '        if(status==kIOReturnSuccess && !write_combined && !coherent && !cleaned) {\n',
        'memory_cpp allocateSystem coherent')
    text = once(text,
        '    if(range) {native_adreno_import_persistent[0]=native_adreno_import_persistent[0]+1;return range;}\n'
        '    range=IOMemoryDescriptor::withAddressRange(address,bytes,options,static_cast<task_t>(task));\n'
        '    if(range)native_adreno_import_persistent[1]=native_adreno_import_persistent[1]+1;\n',
        '    if(range) {__atomic_fetch_add(&native_adreno_import_persistent[0],1u,__ATOMIC_RELAXED);return range;}\n'
        '    range=IOMemoryDescriptor::withAddressRange(address,bytes,options,static_cast<task_t>(task));\n'
        '    if(range)__atomic_fetch_add(&native_adreno_import_persistent[1],1u,__ATOMIC_RELAXED);\n',
        'memory_cpp importRange atomic counters')
    text = once(text,
        'IOReturn NativeAdrenoMemory::maintainImported(size_t offset,size_t bytes,NativeAdrenoCacheOperation op)\n'
        '{\n'
        '    for(size_t i=0;i<span_count_;++i) {\n'
        '        const NativeAdrenoPhysicalSpan &span=spans_[i];\n'
        '        const size_t begin=offset>span.offset?offset:span.offset;\n'
        '        const size_t end=offset+bytes<span.offset+span.bytes?offset+bytes:span.offset+span.bytes;\n'
        '        if(begin>=end)continue;\n'
        '        const IOReturn status=NativeAdrenoMaintainPhysicalPages(span.physical+(begin-span.offset),end-begin,op);\n'
        '        if(status)return status;\n'
        '    }\n'
        '    return kIOReturnSuccess;\n'
        '}\n',
        'IOReturn NativeAdrenoMemory::maintainImported(size_t offset,size_t bytes,NativeAdrenoCacheOperation op)\n'
        '{\n'
        '    return NativeAdrenoMaintainPhysicalSpans(spans_,span_count_,offset,bytes,op);\n'
        '}\n',
        'memory_cpp maintainImported span batching (PR #37)')
    text = once(text,
        'failed:\n'
        '    (void)release();return status;\n'
        '}\n'
        'IOReturn NativeAdrenoMemory::borrow(',
        'failed:\n'
        '    (void)release();return status;\n'
        '}\n'
        'IOReturn NativeAdrenoMemory::prepareImport(void *task,uint64_t address,size_t bytes,unsigned bits,size_t budget,\n'
        '    NativeAdrenoImportedPages *out)\n'
        '{\n'
        '    if(!out || out->descriptor || out->spans)return kIOReturnBusy;\n'
        '    *out=NativeAdrenoImportedPages{};\n'
        '    out->fail_stage=11;\n'
        '    if(!task || !address || (address&4095) || !bytes || (bytes&4095) || address>UINT64_MAX-bytes || !outputWidth(bits) ||\n'
        '        !budget)return kIOReturnBadArgument;\n'
        '    out->fail_stage=12;\n'
        '    if(bytes>budget)return kIOReturnNoResources;\n'
        '    NativeAdrenoCpuState cpu{};\n'
        '    out->fail_stage=13;\n'
        '    IOReturn status=NativeAdrenoQueryCpu4K(&cpu);if(status!=kIOReturnSuccess)return status;\n'
        '    const uint64_t limit=UINT64_C(1)<<bits;\n'
        '    IOMemoryDescriptor *desc=importRange(address,bytes,kIODirectionInOut,task);\n'
        '    out->fail_stage=14;\n'
        '    if(!desc)return kIOReturnNoMemory;\n'
        '    bool read_only=false;\n'
        '    out->fail_stage=15;\n'
        '    status=desc->prepare();\n'
        '    if(status==kNativeAdrenoProtectionFailure) {\n'
        '        desc->release();desc=nullptr;\n'
        '        desc=importRange(address,bytes,kIODirectionOut,task);\n'
        '        if(!desc)return kIOReturnNoMemory;\n'
        '        status=desc->prepare();\n'
        '        if(status==kIOReturnSuccess)read_only=true;\n'
        '    }\n'
        '    if(status!=kIOReturnSuccess) {desc->release();return status;}\n'
        '    out->fail_stage=16;\n'
        '    if(desc->getLength()!=bytes) {\n'
        '        if(desc->complete()==kIOReturnSuccess)desc->release();\n'
        '        return kIOReturnUnsupported;\n'
        '    }\n'
        '    out->fail_stage=17;\n'
        '    const size_t span_capacity=bytes/4096;\n'
        '    NativeAdrenoPhysicalSpan *spans=IONewData(NativeAdrenoPhysicalSpan,span_capacity);\n'
        '    if(!spans) {\n'
        '        if(desc->complete()==kIOReturnSuccess)desc->release();\n'
        '        return kIOReturnNoMemory;\n'
        '    }\n'
        '    size_t span_count=0;\n'
        '    for(size_t offset=0;offset<bytes;offset+=4096) {\n'
        '        IOByteCount length=0;\n'
        '        addr64_t physical=desc->getPhysicalSegment(offset,&length,kIOMemoryMapperNone);\n'
        '        if(!physical || (physical&4095) || length<4096 || physical>=limit || 4096>limit-physical) {\n'
        '            out->fail_stage=18;out->fail_pa=physical;out->fail_offset=offset;\n'
        '            IODeleteData(spans,NativeAdrenoPhysicalSpan,span_capacity);\n'
        '            if(desc->complete()==kIOReturnSuccess)desc->release();\n'
        '            return kIOReturnUnsupported;\n'
        '        }\n'
        '        if(span_count && physical==spans[span_count-1].physical+spans[span_count-1].bytes)\n'
        '            spans[span_count-1].bytes+=4096;\n'
        '        else spans[span_count++]={offset,physical,4096};\n'
        '    }\n'
        '    out->fail_stage=19;\n'
        '    const bool owner_uncached=NativeAdrenoPagesUncached(spans,span_count);\n'
        '    out->descriptor=desc;out->spans=spans;out->task=task;out->address=address;\n'
        '    out->bytes=bytes;out->span_count=span_count;out->span_capacity=span_capacity;\n'
        '    out->output_bits=bits;out->read_only=read_only;out->owner_uncached=owner_uncached;\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'void NativeAdrenoMemory::discardImport(NativeAdrenoImportedPages *pages)\n'
        '{\n'
        '    if(!pages)return;\n'
        '    if(pages->descriptor) {\n'
        '        if(pages->descriptor->complete()==kIOReturnSuccess)pages->descriptor->release();\n'
        '        pages->descriptor=nullptr;\n'
        '    }\n'
        '    if(pages->spans) {\n'
        '        IODeleteData(pages->spans,NativeAdrenoPhysicalSpan,pages->span_capacity);\n'
        '        pages->spans=nullptr;\n'
        '    }\n'
        '    *pages=NativeAdrenoImportedPages{};\n'
        '}\n'
        'IOReturn NativeAdrenoMemory::adoptImport(NativeAdrenoImportedPages *prepared,void *task,uint64_t address,size_t bytes,\n'
        '    unsigned bits,size_t budget)\n'
        '{\n'
        '    native_adreno_import_stage=10;\n'
        '    if(descriptor_ || imported_ || spans_ || quarantined_)return kIOReturnBusy;\n'
        '    native_adreno_import_stage=11;\n'
        '    if(!prepared || !prepared->descriptor || !prepared->spans || !prepared->span_count ||\n'
        '        prepared->task!=task || prepared->address!=address || prepared->bytes!=bytes ||\n'
        '        prepared->output_bits!=bits || !outputWidth(bits) || !budget)return kIOReturnBadArgument;\n'
        '    native_adreno_import_stage=12;\n'
        '    if(bytes>budget)return kIOReturnNoResources;\n'
        '    imported_=prepared->descriptor;spans_=prepared->spans;bytes_=prepared->bytes;\n'
        '    span_count_=prepared->span_count;span_capacity_=prepared->span_capacity;\n'
        '    read_only_=prepared->read_only;owner_uncached_=prepared->owner_uncached;\n'
        '    prepared_=true;\n'
        '    *prepared=NativeAdrenoImportedPages{};\n'
        '    native_adreno_import_stage=19;\n'
        '    native_adreno_pool_stats_uncached[owner_uncached_]=native_adreno_pool_stats_uncached[owner_uncached_]+1;\n'
        '    native_adreno_bo_memory[7]=native_adreno_bo_memory[7]+(uint32_t)span_count_;\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoMemory::borrow(',
        'memory_cpp prepareImport/discardImport/adoptImport')
    return text


def cpu_cpp(text):
    text = once(text,
        'IOReturn NativeAdrenoSetPagesCacheMode(',
        'IOReturn NativeAdrenoMaintainPhysicalSpans(const NativeAdrenoPhysicalSpan *spans,size_t count,\n'
        '    size_t offset,size_t bytes,NativeAdrenoCacheOperation op)\n'
        '{\n'
        '    if(!spans || !count || !bytes || ((offset|bytes)&4095) || offset>SIZE_MAX-bytes ||\n'
        '        op>NativeAdrenoInvalidate || op<NativeAdrenoClean)return kIOReturnBadArgument;\n'
        '    const uint64_t began=mach_absolute_time();\n'
        '    uint64_t ctr=0;__asm__ volatile("mrs %0, ctr_el0":"=r"(ctr));\n'
        '    const size_t line=(size_t)4<<((ctr>>16)&15);\n'
        '    if(line>4096)return kIOReturnUnsupported;\n'
        '    size_t i=0,span_off=0;\n'
        '    unsigned run=0;\n'
        '    bool preempt_off=false;\n'
        '    const size_t range_end=offset+bytes;\n'
        '    while(i<count) {\n'
        '        const NativeAdrenoPhysicalSpan &span=spans[i];\n'
        '        const size_t begin=offset>span.offset?offset:span.offset;\n'
        '        const size_t end=range_end<span.offset+span.bytes?range_end:span.offset+span.bytes;\n'
        '        if(begin>=end){++i;span_off=0;continue;}\n'
        '        const size_t cur_off=begin+span_off;\n'
        '        if(cur_off>=end){++i;span_off=0;continue;}\n'
        '        if(!preempt_off){disable_preemption();__asm__ volatile("dsb sy":::"memory");preempt_off=true;run=0;}\n'
        '        const uint64_t page=span.physical+(cur_off-span.offset);\n'
        '        if(page>=gPhysBase && page-gPhysBase<gPhysSize) {\n'
        '            const vm_offset_t alias=phystokv(page);\n'
        '            if(!alias){__asm__ volatile("dsb sy":::"memory");enable_preemption();return kIOReturnUnsupported;}\n'
        '            for(uintptr_t address=alias,pend=alias+4096;address<pend;address+=line) {\n'
        '                if(op==NativeAdrenoClean)__asm__ volatile("dc cvac, %0"::"r"(address):"memory");\n'
        '                else if(op==NativeAdrenoCleanInvalidate)__asm__ volatile("dc civac, %0"::"r"(address):"memory");\n'
        '                else __asm__ volatile("dc ivac, %0"::"r"(address):"memory");\n'
        '            }\n'
        '        }\n'
        '        span_off+=4096;\n'
        '        if(++run>=64){__asm__ volatile("dsb sy":::"memory");enable_preemption();preempt_off=false;}\n'
        '    }\n'
        '    if(preempt_off){__asm__ volatile("dsb sy":::"memory");enable_preemption();}\n'
        '    noteMaintenance(began,bytes);\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoSetPagesCacheMode(',
        'cpu_cpp NativeAdrenoMaintainPhysicalSpans (PR #37)')
    return text


def vm_h(text):
    text = once(text,
        '#include "NativeAdrenoHandleIndex.h"\n',
        '#include "NativeAdrenoHandleIndex.h"\n'
        '#include "NativeAdrenoABI.h"\n'
        '#include "NativeAdrenoPhysPageIndex.h"\n',
        'vm_h includes')
    text = once(text,
        'extern "C" volatile uint32_t native_adreno_maint_all;\n',
        'extern "C" volatile uint32_t native_adreno_maint_all;\n'
        'extern "C" volatile uint32_t native_adreno_maint_scoped;\n'
        'extern "C" volatile uint32_t native_adreno_impw_seed_skip;\n'
        'extern "C" volatile uint64_t native_adreno_obs3_stats[2][26];\n'
        'struct NativeAdrenoManifestEntry {\n'
        '    uint64_t vm_handle;\n'
        '    uint32_t offset_pages;\n'
        '    uint32_t pages_and_flags;\n'
        '    uint64_t cpu_tag;\n'
        '};\n'
        'struct NativeAdrenoSubmitManifest {\n'
        '    uint32_t flags;\n'
        '    uint32_t count;\n'
        '    uint64_t seq;\n'
        '    bool kernel_invalid_handle;\n'
        '    NativeAdrenoManifestEntry entries[NativeAdrenoAbiMaxManifestLegacyAccesses];\n'
        '};\n'
        'struct NativeAdrenoWriteTarget {\n'
        '    uint64_t first_pa;\n'
        '    uint64_t mid_pa;\n'
        '    uint64_t last_pa;\n'
        '    uint64_t byte_len;\n'
        '};\n',
        'vm_h manifest structs')
    text = once(text,
        '        uint8_t kind=0,work=0;      /* NativeAdrenoMappingKind, and the Work bits it was counted with */\n'
        '    };\n',
        '        uint8_t kind=0,work=0;      /* NativeAdrenoMappingKind, and the Work bits it was counted with */\n'
        '        uint8_t alias_flags=0;\n'
        '        uint32_t alias_peers=0;\n'
        '        uint64_t phys_min=0,phys_max=0;\n'
        '        uint64_t last_cleaned_cpu_tag=0;\n'
        '        uint32_t retire_leases=0;\n'
        '    };\n',
        'vm_h mapping fields')
    text = once(text,
        '    IOReturn acquireImported();\n',
        '    IOReturn acquireImported();\n'
        '    IOReturn publishMappedScoped(const NativeAdrenoSubmitManifest &manifest,uint32_t stats_slot);\n'
        '    IOReturn acquireImportedScoped(const NativeAdrenoSubmitManifest &manifest,uint32_t stats_slot);\n'
        '    struct AcquireItem {\n'
        '        NativeAdrenoVm *vm=nullptr;\n'
        '        uint64_t vm_handle=0;\n'
        '        NativeAdrenoMemory *memory=nullptr;\n'
        '        size_t offset=0,bytes=0;\n'
        '    };\n'
        '    enum class AcquireCollect : uint8_t { DoneInline, Collected, Overflow, Error };\n'
        '    AcquireCollect collectAcquireScoped(const NativeAdrenoSubmitManifest &manifest,uint32_t stats_slot,\n'
        '        AcquireItem *out,size_t capacity,size_t *count);\n'
        '    AcquireCollect collectAcquireFallback(AcquireItem *out,size_t capacity,size_t *count);\n'
        '    IOReturn finishAcquireItem(uint64_t vm_handle,IOReturn item_status);\n'
        '    bool collectWriteTargets(const NativeAdrenoSubmitManifest &manifest,NativeAdrenoWriteTarget *out,uint8_t max_out,uint8_t *out_count) const;\n'
        '    bool describeSurfaceTarget(uint64_t handle,NativeAdrenoWriteTarget *out) const;\n'
        '    static bool extractSurfaceTarget(const NativeAdrenoMemory *memory,NativeAdrenoWriteTarget *out);\n',
        'vm_h scoped and target decls')
    return text


def vm_cpp(text):
    text = once(text,
        '    volatile uint32_t native_adreno_global_fault[4];}\n',
        '    volatile uint32_t native_adreno_global_fault[4];\n'
        '    volatile uint32_t native_adreno_maint_scoped=~0u;\n'
        '    volatile uint32_t native_adreno_impw_seed_skip=~0u;\n'
        '    volatile uint64_t native_adreno_obs3_stats[2][26];}\n',
        'vm_cpp scoped globals')
    text = once(text,
        'static bool synchronizedTrusted()',
        'static bool maintainScoped()\n'
        '{\n'
        '    if(maintainAll())return false;\n'
        '    if(native_adreno_maint_scoped==~0u) {\n'
        '        uint32_t on=1;PE_parse_boot_argn("gpu-maint-scoped",&on,sizeof on);\n'
        '        native_adreno_maint_scoped=on?1:0;\n'
        '    }\n'
        '    return native_adreno_maint_scoped!=0;\n'
        '}\n'
        'static bool impwSeedSkipEnabled()\n'
        '{\n'
        '    if(native_adreno_impw_seed_skip==~0u) {\n'
        '        uint32_t on=1;PE_parse_boot_argn("gpu-impw-seed-skip",&on,sizeof on);\n'
        '        native_adreno_impw_seed_skip=on?1:0;\n'
        '    }\n'
        '    return native_adreno_impw_seed_skip!=0;\n'
        '}\n'
        'static bool synchronizedTrusted()',
        'vm_cpp scoped helpers')
    text = once(text,
        'IOReturn NativeAdrenoVm::reassertWriteCombined(uint32_t *reset) const\n',
        'bool NativeAdrenoVm::extractSurfaceTarget(const NativeAdrenoMemory *memory,NativeAdrenoWriteTarget *out)\n'
        '{\n'
        '    if(!memory || !out)return false;\n'
        '    const size_t n=memory->spanCount();\n'
        '    const size_t bytes=memory->bytes();\n'
        '    if(!n || !bytes)return false;\n'
        '    const NativeAdrenoPhysicalSpan *spans=memory->spans();\n'
        '    const uint64_t first_pa=spans[0].physical;\n'
        '    const uint64_t mid_off=(bytes/2)&~size_t(4095);\n'
        '    const uint64_t last_off=bytes>=4096?(bytes-4096):0;\n'
        '    uint64_t mid_pa=first_pa,last_pa=first_pa;\n'
        '    for(size_t i=0;i<n;++i) {\n'
        '        const uint64_t lo=spans[i].offset,hi=lo+spans[i].bytes;\n'
        '        if(mid_off>=lo && mid_off<hi)mid_pa=spans[i].physical+(mid_off-lo);\n'
        '        if(last_off>=lo && last_off<hi)last_pa=spans[i].physical+(last_off-lo);\n'
        '    }\n'
        '    out->first_pa=first_pa;out->mid_pa=mid_pa;out->last_pa=last_pa;out->byte_len=bytes;\n'
        '    return true;\n'
        '}\n'
        'bool NativeAdrenoVm::describeSurfaceTarget(uint64_t handle,NativeAdrenoWriteTarget *out) const\n'
        '{\n'
        '    if(!out || !attached_ || poisoned_)return false;\n'
        '    const Mapping *m=find(handle);\n'
        '    if(!m || !m->memory || m->mapped_spans!=m->spans)return false;\n'
        '    return extractSurfaceTarget(m->memory,out);\n'
        '}\n'
        'bool NativeAdrenoVm::collectWriteTargets(const NativeAdrenoSubmitManifest &manifest,NativeAdrenoWriteTarget *out,uint8_t max_out,uint8_t *out_count) const\n'
        '{\n'
        '    if(out_count)*out_count=0;\n'
        '    if(!attached_ || poisoned_)return false;\n'
        '    if(!(manifest.flags&NativeAdrenoManifestFlagHasManifest) ||\n'
        '       !(manifest.flags&NativeAdrenoManifestFlagComplete) ||\n'
        '       manifest.kernel_invalid_handle)return false;\n'
        '    uint8_t count=0;\n'
        '    const uint32_t n=manifest.count<=NativeAdrenoAbiMaxManifestLegacyAccesses?manifest.count:NativeAdrenoAbiMaxManifestLegacyAccesses;\n'
        '    for(uint32_t i=0;i<n;++i) {\n'
        '        const NativeAdrenoManifestEntry &e=manifest.entries[i];\n'
        '        if(!(e.pages_and_flags&NativeAdrenoAccessFlagWrite))continue;\n'
        '        const Mapping *m=find(e.vm_handle);\n'
        '        if(!m || !m->memory)return false;\n'
        '        if(!m->memory->imported())continue;\n'
        '        NativeAdrenoWriteTarget t{};\n'
        '        if(!extractSurfaceTarget(m->memory,&t))return false;\n'
        '        bool dup=false;\n'
        '        for(uint8_t k=0;k<count;++k) {\n'
        '            if(out[k].first_pa==t.first_pa && out[k].mid_pa==t.mid_pa &&\n'
        '               out[k].last_pa==t.last_pa && out[k].byte_len==t.byte_len) {dup=true;break;}\n'
        '        }\n'
        '        if(dup)continue;\n'
        '        if(count>=max_out)return false;\n'
        '        out[count++]=t;\n'
        '    }\n'
        '    if(out_count)*out_count=count;\n'
        '    return true;\n'
        '}\n'
        'IOReturn NativeAdrenoVm::publishMappedScoped(const NativeAdrenoSubmitManifest &manifest,uint32_t stats_slot)\n'
        '{\n'
        '    const uint32_t row=stats_slot==0?0u:1u;\n'
        '    native_adreno_obs3_stats[row][0]=native_adreno_obs3_stats[row][0]+1;\n'
        '    const bool usable=(manifest.flags&NativeAdrenoManifestFlagHasManifest) &&\n'
        '                      (manifest.flags&NativeAdrenoManifestFlagComplete) &&\n'
        '                      !manifest.kernel_invalid_handle;\n'
        '    if(!usable || !maintainScoped()) {\n'
        '        if(manifest.kernel_invalid_handle)native_adreno_obs3_stats[row][2]=native_adreno_obs3_stats[row][2]+1;\n'
        '        return publishMapped();\n'
        '    }\n'
        '    if(!attached_ || poisoned_)return kIOReturnNotReady;\n'
        '    sync();\n'
        '    native_adreno_obs3_stats[row][1]=native_adreno_obs3_stats[row][1]+1;\n'
        '    const bool seed_skip=impwSeedSkipEnabled();\n'
        '    const uint32_t n=manifest.count<=NativeAdrenoAbiMaxManifestLegacyAccesses?manifest.count:NativeAdrenoAbiMaxManifestLegacyAccesses;\n'
        '    for(uint32_t i=0;i<n;++i) {\n'
        '        const NativeAdrenoManifestEntry &e=manifest.entries[i];\n'
        '        Mapping *m=find(e.vm_handle);\n'
        '        if(!m || !m->memory)continue;\n'
        '        if(!(m->work&WorkSubmit))continue;\n'
        '        if(seed_skip && e.cpu_tag && m->last_cleaned_cpu_tag==e.cpu_tag) {\n'
        '            native_adreno_obs3_stats[row][3]=native_adreno_obs3_stats[row][3]+1;\n'
        '            continue;\n'
        '        }\n'
        '        if(m->memory->publishForDevice(0,m->memory->bytes(),true,distrust_write_combined_,NativeAdrenoPhaseSubmit))\n'
        '            return fail(ArmSmmu4KIoError);\n'
        '        if(e.cpu_tag)m->last_cleaned_cpu_tag=e.cpu_tag;\n'
        '        noteKind(m->kind,m->memory->bytes());\n'
        '    }\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoVm::acquireImportedScoped(const NativeAdrenoSubmitManifest &manifest,uint32_t stats_slot)\n'
        '{\n'
        '    const uint32_t row=stats_slot==0?0u:1u;\n'
        '    const bool usable=(manifest.flags&NativeAdrenoManifestFlagHasManifest) &&\n'
        '                      (manifest.flags&NativeAdrenoManifestFlagComplete) &&\n'
        '                      !manifest.kernel_invalid_handle;\n'
        '    if(!usable || !maintainScoped())return acquireImported();\n'
        '    if(!attached_ || poisoned_)return kIOReturnNotReady;\n'
        '    sync();\n'
        '    native_adreno_obs3_stats[row][4]=native_adreno_obs3_stats[row][4]+1;\n'
        '    const uint32_t n=manifest.count<=NativeAdrenoAbiMaxManifestLegacyAccesses?manifest.count:NativeAdrenoAbiMaxManifestLegacyAccesses;\n'
        '    for(uint32_t i=0;i<n;++i) {\n'
        '        const NativeAdrenoManifestEntry &e=manifest.entries[i];\n'
        '        if(!(e.pages_and_flags&NativeAdrenoAccessFlagWrite))continue;\n'
        '        const Mapping *m=find(e.vm_handle);\n'
        '        if(!m || !m->memory || !(m->work&WorkComplete))continue;\n'
        '        if(m->memory->acquireDeviceWrites(0,m->memory->bytes(),NativeAdrenoPhaseComplete))\n'
        '            return fail(ArmSmmu4KIoError);\n'
        '    }\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoVm::reassertWriteCombined(uint32_t *reset) const\n',
        'vm_cpp scoped and targets')
    text = once(text,
        'IOReturn NativeAdrenoVm::reassertWriteCombined(uint32_t *reset) const\n',
        'NativeAdrenoVm::AcquireCollect NativeAdrenoVm::collectAcquireScoped(const NativeAdrenoSubmitManifest &manifest,uint32_t stats_slot,\n'
        '    AcquireItem *out,size_t capacity,size_t *count)\n'
        '{\n'
        '    if(!out || !count || *count>capacity)return AcquireCollect::Error;\n'
        '    if(!attached_ || poisoned_)return AcquireCollect::Error;\n'
        '    const uint32_t row=stats_slot==0?0u:1u;\n'
        '    const bool usable=(manifest.flags&NativeAdrenoManifestFlagHasManifest) &&\n'
        '                      (manifest.flags&NativeAdrenoManifestFlagComplete) &&\n'
        '                      !manifest.kernel_invalid_handle;\n'
        '    if(!usable || !maintainScoped())return collectAcquireFallback(out,capacity,count);\n'
        '    sync();\n'
        '    native_adreno_obs3_stats[row][4]=native_adreno_obs3_stats[row][4]+1;\n'
        '    const uint32_t n=manifest.count<=NativeAdrenoAbiMaxManifestLegacyAccesses?manifest.count:NativeAdrenoAbiMaxManifestLegacyAccesses;\n'
        '    size_t added=0;\n'
        '    for(uint32_t i=0;i<n;++i) {\n'
        '        const NativeAdrenoManifestEntry &e=manifest.entries[i];\n'
        '        if(!(e.pages_and_flags&NativeAdrenoAccessFlagWrite))continue;\n'
        '        Mapping *m=find(e.vm_handle);\n'
        '        if(!m || !m->memory || !(m->work&WorkComplete))continue;\n'
        '        if(!m->memory->needsAcquireDeviceWrites())continue;\n'
        '        if(*count+added>=capacity)return AcquireCollect::Overflow;\n'
        '        out[(*count)+added]={this,m->handle,m->memory,0,m->memory->bytes()};\n'
        '        ++added;\n'
        '    }\n'
        '    for(size_t k=0;k<added;++k){Mapping *m=find(out[*count+k].vm_handle);if(m)++m->retire_leases;}\n'
        '    *count+=added;\n'
        '    return added?AcquireCollect::Collected:AcquireCollect::DoneInline;\n'
        '}\n'
        'NativeAdrenoVm::AcquireCollect NativeAdrenoVm::collectAcquireFallback(AcquireItem *out,size_t capacity,size_t *count)\n'
        '{\n'
        '    if(!out || !count || *count>capacity)return AcquireCollect::Error;\n'
        '    if(!attached_ || poisoned_)return AcquireCollect::Error;\n'
        '    sync();\n'
        '    size_t added=0;\n'
        '    for(size_t i=0;i<care_count_;++i) {\n'
        '        Mapping &m=mappings_[care_[i]];\n'
        '        if(!(m.work&WorkComplete) || !m.memory)continue;\n'
        '        if(!m.memory->needsAcquireDeviceWrites())continue;\n'
        '        if(*count+added>=capacity)return AcquireCollect::Overflow;\n'
        '        out[(*count)+added]={this,m.handle,m.memory,0,m.memory->bytes()};\n'
        '        ++added;\n'
        '    }\n'
        '    for(size_t k=0;k<added;++k){Mapping *m=find(out[*count+k].vm_handle);if(m)++m->retire_leases;}\n'
        '    *count+=added;\n'
        '    return added?AcquireCollect::Collected:AcquireCollect::DoneInline;\n'
        '}\n'
        'IOReturn NativeAdrenoVm::finishAcquireItem(uint64_t vm_handle,IOReturn item_status)\n'
        '{\n'
        '    Mapping *m=find(vm_handle);\n'
        '    if(m && m->retire_leases)--m->retire_leases;\n'
        '    if(item_status!=kIOReturnSuccess)return fail(ArmSmmu4KIoError);\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoVm::reassertWriteCombined(uint32_t *reset) const\n',
        'vm_cpp collectAcquire + finishAcquireItem')
    text = once(text,
        '    if(record->jobs)return kIOReturnBusy;\n',
        '    if(record->jobs || record->retire_leases)return kIOReturnBusy;\n',
        'vm_cpp unmap retire_leases guard')
    # NativeAdreno PR #34 (8afde5b): O(S+N) span cursor in peekWords() for unmapped BOs
    # so snapshot() IB scanning never rescans all spans per dword and avoids elden-early-wdt.
    text = once(text,
        '        if(!m.memory->mapping()) {\n'
        '            for(size_t k=0;k<count && offset+4*k+4<=m.memory->bytes();++k)\n'
        '                if(!dramWord(*m.memory,offset+4*k,&out[k]))return kIOReturnUnsupported;\n'
        '            return kIOReturnSuccess;\n'
        '        }\n',
        '        if(!m.memory->mapping()) {\n'
        '            if(!native_adreno_dram_read32)return kIOReturnUnsupported;\n'
        '            const auto *spans=m.memory->spans();\n'
        '            const size_t nspans=m.memory->spanCount();\n'
        '            size_t sj=0;\n'
        '            for(size_t k=0;k<count && offset+4*k+4<=m.memory->bytes();++k) {\n'
        '                const size_t pos=offset+4*k;\n'
        '                while(sj<nspans && pos>=spans[sj].offset+spans[sj].bytes)++sj;\n'
        '                if(sj>=nspans || pos<spans[sj].offset)return kIOReturnUnsupported;\n'
        '                if(native_adreno_dram_read32(spans[sj].physical+(pos-spans[sj].offset),&out[k]))return kIOReturnUnsupported;\n'
        '            }\n'
        '            return kIOReturnSuccess;\n'
        '        }\n',
        'vm_cpp peekWords O(S+N) span cursor (PR #34)')
    return text


def submit_h(text):
    text = once(text,
        '#include "NativeAdrenoVm.h"\n',
        '#include "NativeAdrenoVm.h"\n'
        '#include "NativeAdrenoGlobalImportIndex.h"\n'
        '#include <string.h>\n',
        'submit_h includes')
    text = once(text,
        '    size_t bytes;      /* Complete indirect-buffer range in bytes. */\n'
        '};\n',
        '    size_t bytes;      /* Complete indirect-buffer range in bytes. */\n'
        '};\n'
        '/* OPT-E1: per-surface producer fence query result for GopFramebuffer direct scanout. */\n'
        'struct NativeAdrenoSurfaceFenceInfo {\n'
        '    uint32_t global_submitted;\n'
        '    uint32_t global_retired;\n'
        '    uint32_t ring_done[2];\n'
        '    uint32_t surf_target[2];   /* highest pending fence per ring that may write surface (0 = none) */\n'
        '    uint32_t recovery_epoch;   /* increments on recover()/markPreemptDead() -> fallback to global */\n'
        '    uint32_t detail_state;     /* 0=notpub, 1=trylock_busy, 2=ok, 3=unknown */\n'
        '    uint32_t flags;            /* bit0=fallback_job, bit1=matched_r0, bit2=matched_r1, bit3=preemption_on */\n'
        '};\n'
        '/* M4.8 Component C: lock-free GPU fence-completion watch hooks for GopFramebuffer direct scanout. */\n'
        'extern "C" void native_adreno_register_display_wake(void (*cb)(void *ctx),void *ctx);\n'
        'extern "C" void native_adreno_arm_display_watch(uint32_t r0Target,uint32_t r1Target,uint32_t globalTarget,bool useSurface);\n'
        'extern "C" void native_adreno_disarm_display_watch(void);\n',
        'submit_h opt-e1 and display watch decls')
    text = once(text,
        '        uint32_t ib_bytes=0;          /* the bytes of its IBs (UINT32_MAX at most) */\n'
        '    };\n',
        '        uint32_t ib_bytes=0;          /* the bytes of its IBs (UINT32_MAX at most) */\n'
        '        NativeAdrenoSubmitManifest manifest{};\n'
        '        enum : uint8_t { JobWriteMax = 16 };\n'
        '        NativeAdrenoWriteTarget writes[JobWriteMax]{};\n'
        '        uint8_t write_count=0;\n'
        '        bool writes_complete=false;\n'
        '        uint32_t stats_slot=4;\n'
        '        bool retiring=false;\n'
        '        void reset() { memset(this, 0, sizeof(*this)); priority = -1; }\n'
        '    };\n'
        '    static_assert(__is_trivially_copyable(Job), "Job::reset uses memset");\n',
        'submit_h job reset')
    text = once(text,
        '    IOReturn release(Job &);\n',
        '    IOReturn release(Job &job,bool acquire_imported=true);\n',
        'submit_h release signature')
    text = once(text,
        '    IOReturn retireCompleted();\n',
        '    IOReturn retireCompleted(IOLock *lock=nullptr);\n',
        'submit_h retireCompleted signature')
    text = once(text,
        '    void markPreemptDead(uint32_t reason);\n',
        '    void markPreemptDead(uint32_t reason);\n'
        '    void checkDisplayWatch(bool forceWake=false);\n',
        'submit_h checkDisplayWatch')
    text = once(text,
        '    NativeAdrenoRing *ring(unsigned index=0) {return index<ring_count_?rings_[index]:ring_;}\n',
        '    NativeAdrenoRing *ring(unsigned index=0) {return index<ring_count_?rings_[index]:ring_;}\n'
        '    const NativeAdrenoRing *ring(unsigned index=0) const {return index<ring_count_?rings_[index]:ring_;}\n'
        '    struct SurfaceGenEntry {\n'
        '        uint64_t first_pa=0,mid_pa=0,last_pa=0,byte_len=0;\n'
        '        uint32_t gen=0,lru=0;\n'
        '    };\n'
        '    enum : size_t { SurfaceGenSlots = 256 };\n'
        '    SurfaceGenEntry surface_gen_[SurfaceGenSlots]{};\n'
        '    uint32_t surface_gen_overflow_=1,surface_gen_lru_=0;\n'
        '    uint32_t recovery_epoch_=0;\n'
        '    NativeAdrenoGlobalImportIndex global_imports_{};\n'
        '    bool retire_in_flight_=false;\n'
        '    NativeAdrenoSubmitManifest pending_manifest_{};\n'
        '    uint32_t pending_stats_slot_=4;\n'
        '    void bumpSurfaceGenOverflow();\n'
        '    void resetSurfaceGenTable();\n'
        '    void recordSurfaceWrites(const NativeAdrenoWriteTarget *writes,uint8_t count,bool complete);\n',
        'submit_h surface gen members')
    text = once(text,
        '    ~NativeAdrenoSubmit()=default;\n',
        '    ~NativeAdrenoSubmit() { global_imports_.release(); }\n',
        'submit_h dtor')
    text = once(text,
        '    bool fenceProgress(uint32_t *submitted,uint32_t *retired,uint32_t *rings=nullptr);\n',
        '    bool fenceProgress(uint32_t *submitted,uint32_t *retired,uint32_t *rings=nullptr);\n'
        '    bool surfaceFenceProgress(uint64_t first_pa,uint64_t mid_pa,uint64_t last_pa,NativeAdrenoSurfaceFenceInfo *info);\n',
        'submit_h surfaceFenceProgress')
    text = once(text,
        '    NativeAdrenoSubmitStats stats() const {return stats_;}\n'
        '};\n',
        '    NativeAdrenoSubmitStats stats() const {return stats_;}\n'
        '    void setPendingManifest(const NativeAdrenoSubmitManifest *manifest,uint32_t stats_slot=4);\n'
        '    uint64_t querySurfaceGen(uint64_t first_pa,uint64_t mid_pa,uint64_t last_pa,uint64_t byte_len=0) const;\n'
        '    void trackImportedSurfaceMap(const NativeAdrenoMemory *memory) { global_imports_.trackMap(memory); }\n'
        '    void trackImportedSurfaceUnmap(const NativeAdrenoMemory *memory) { global_imports_.trackUnmap(memory); }\n'
        '    bool hasPartialImportedAlias() const { return global_imports_.hasPartialAlias(); }\n'
        '    size_t partialImportedAliasPages() const { return global_imports_.partialAliasPages(); }\n'
        '    bool softwareFenceStatus(uint32_t *submitted,uint32_t *global_retired,uint32_t ring_retired[2]) const;\n'
        '    uint32_t recoveryEpoch() const { return recovery_epoch_; }\n'
        '    bool preemptDead() const { return preempt_dead_; }\n'
        '};\n',
        'submit_h public api')
    return text


def submit_cpp(text):
    text = once(text,
        'IOReturn NativeAdrenoSubmit::attach(NativeAdrenoVm *vm,NativeAdrenoRing *ring)\n',
        '/* M4.8 Component C: lock-free one-shot display fence watch (GopFramebuffer <-> Adreno740/A830). */\n'
        'namespace {\n'
        'struct DisplayWatch {\n'
        '    void (*cb)(void *);\n'
        '    void *ctx;\n'
        '    uint32_t r0Target;\n'
        '    uint32_t r1Target;\n'
        '    uint32_t globalTarget;\n'
        '    uint32_t useSurface;\n'
        '    uint32_t armed;\n'
        '    uint32_t seq;\n'
        '    uint32_t inFlight;\n'
        '    uint32_t lastSeq;\n'
        '    uint32_t lastValid;\n'
        '    uint32_t lastRingDone[2];\n'
        '    uint32_t lastGlobalRetired;\n'
        '};\n'
        'DisplayWatch gDisplayWatch={};\n'
        '\n'
        'bool displayWatchReached(uint32_t r0Target,uint32_t r1Target,uint32_t globalTarget,bool useSurface,\n'
        '    const uint32_t ringDone[2],uint32_t globalRetired)\n'
        '{\n'
        '    if(useSurface) {\n'
        '        const bool r0=(r0Target==0) || (int32_t(ringDone[0]-r0Target)>=0);\n'
        '        const bool r1=(r1Target==0) || (int32_t(ringDone[1]-r1Target)>=0);\n'
        '        return r0 && r1;\n'
        '    }\n'
        '    return int32_t(globalRetired-globalTarget)>=0;\n'
        '}\n'
        '\n'
        'void publishDisplayProgress(const uint32_t ringDone[2],uint32_t globalRetired)\n'
        '{\n'
        '    __atomic_fetch_add(&gDisplayWatch.lastSeq,1u,__ATOMIC_ACQ_REL);\n'
        '    __atomic_store_n(&gDisplayWatch.lastRingDone[0],ringDone[0],__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.lastRingDone[1],ringDone[1],__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.lastGlobalRetired,globalRetired,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.lastValid,1u,__ATOMIC_RELAXED);\n'
        '    __atomic_fetch_add(&gDisplayWatch.lastSeq,1u,__ATOMIC_RELEASE);\n'
        '}\n'
        '\n'
        'void resetDisplayProgress()\n'
        '{\n'
        '    __atomic_fetch_add(&gDisplayWatch.lastSeq,1u,__ATOMIC_ACQ_REL);\n'
        '    __atomic_store_n(&gDisplayWatch.lastValid,0u,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.lastRingDone[0],0u,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.lastRingDone[1],0u,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.lastGlobalRetired,0u,__ATOMIC_RELAXED);\n'
        '    __atomic_fetch_add(&gDisplayWatch.lastSeq,1u,__ATOMIC_RELEASE);\n'
        '}\n'
        '\n'
        'void fireDisplayWatchIfClaimed()\n'
        '{\n'
        '    uint32_t expected=1u;\n'
        '    if(!__atomic_compare_exchange_n(&gDisplayWatch.armed,&expected,0u,false,__ATOMIC_ACQ_REL,__ATOMIC_RELAXED))\n'
        '        return;\n'
        '    __atomic_fetch_add(&gDisplayWatch.inFlight,1u,__ATOMIC_SEQ_CST);\n'
        '    void (*cb)(void *)=__atomic_load_n(&gDisplayWatch.cb,__ATOMIC_SEQ_CST);\n'
        '    void *ctx=__atomic_load_n(&gDisplayWatch.ctx,__ATOMIC_ACQUIRE);\n'
        '    if(cb)cb(ctx);\n'
        '    __atomic_fetch_sub(&gDisplayWatch.inFlight,1u,__ATOMIC_RELEASE);\n'
        '}\n'
        '}\n'
        'extern "C" void native_adreno_register_display_wake(void (*cb)(void *ctx),void *ctx)\n'
        '{\n'
        '    if(!cb) {\n'
        '        __atomic_store_n(&gDisplayWatch.armed,0u,__ATOMIC_SEQ_CST);\n'
        '        __atomic_store_n(&gDisplayWatch.cb,static_cast<void (*)(void *)>(nullptr),__ATOMIC_SEQ_CST);\n'
        '        while(__atomic_load_n(&gDisplayWatch.inFlight,__ATOMIC_SEQ_CST)!=0u) {}\n'
        '        __atomic_store_n(&gDisplayWatch.ctx,static_cast<void *>(nullptr),__ATOMIC_RELEASE);\n'
        '        return;\n'
        '    }\n'
        '    __atomic_store_n(&gDisplayWatch.armed,0u,__ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gDisplayWatch.ctx,ctx,__ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gDisplayWatch.cb,cb,__ATOMIC_RELEASE);\n'
        '}\n'
        'extern "C" void native_adreno_disarm_display_watch(void)\n'
        '{\n'
        '    __atomic_store_n(&gDisplayWatch.armed,0u,__ATOMIC_RELEASE);\n'
        '}\n'
        'extern "C" void native_adreno_gpu_fence_irq(uint32_t hwDone)\n'
        '{\n'
        '    const uint32_t done[2]={hwDone,hwDone};\n'
        '    publishDisplayProgress(done,hwDone);\n'
        '    __atomic_thread_fence(__ATOMIC_SEQ_CST);\n'
        '    if(!__atomic_load_n(&gDisplayWatch.armed,__ATOMIC_ACQUIRE))return;\n'
        '    const uint32_t s1=__atomic_load_n(&gDisplayWatch.seq,__ATOMIC_ACQUIRE);\n'
        '    if(s1&1u)return;\n'
        '    const uint32_t r0Target=__atomic_load_n(&gDisplayWatch.r0Target,__ATOMIC_RELAXED);\n'
        '    const uint32_t r1Target=__atomic_load_n(&gDisplayWatch.r1Target,__ATOMIC_RELAXED);\n'
        '    const uint32_t globalTarget=__atomic_load_n(&gDisplayWatch.globalTarget,__ATOMIC_RELAXED);\n'
        '    const bool useSurface=__atomic_load_n(&gDisplayWatch.useSurface,__ATOMIC_RELAXED)!=0u;\n'
        '    __atomic_thread_fence(__ATOMIC_ACQUIRE);\n'
        '    if(__atomic_load_n(&gDisplayWatch.seq,__ATOMIC_ACQUIRE)!=s1)return;\n'
        '    if(displayWatchReached(r0Target,r1Target,globalTarget,useSurface,done,hwDone))\n'
        '        fireDisplayWatchIfClaimed();\n'
        '}\n'
        'extern "C" void native_adreno_arm_display_watch(uint32_t r0Target,uint32_t r1Target,uint32_t globalTarget,bool useSurface)\n'
        '{\n'
        '    __atomic_store_n(&gDisplayWatch.armed,0u,__ATOMIC_RELEASE);\n'
        '    __atomic_fetch_add(&gDisplayWatch.seq,1u,__ATOMIC_ACQ_REL);\n'
        '    __atomic_store_n(&gDisplayWatch.r0Target,r0Target,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.r1Target,r1Target,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.globalTarget,globalTarget,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&gDisplayWatch.useSurface,useSurface?1u:0u,__ATOMIC_RELAXED);\n'
        '    __atomic_fetch_add(&gDisplayWatch.seq,1u,__ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&gDisplayWatch.armed,1u,__ATOMIC_RELEASE);\n'
        '    __atomic_thread_fence(__ATOMIC_SEQ_CST);\n'
        '    for(unsigned attempt=0;attempt<4;++attempt) {\n'
        '        const uint32_t ls1=__atomic_load_n(&gDisplayWatch.lastSeq,__ATOMIC_ACQUIRE);\n'
        '        if(ls1&1u)continue;\n'
        '        if(!__atomic_load_n(&gDisplayWatch.lastValid,__ATOMIC_RELAXED))break;\n'
        '        const uint32_t done[2]={\n'
        '            __atomic_load_n(&gDisplayWatch.lastRingDone[0],__ATOMIC_RELAXED),\n'
        '            __atomic_load_n(&gDisplayWatch.lastRingDone[1],__ATOMIC_RELAXED),\n'
        '        };\n'
        '        const uint32_t retired=__atomic_load_n(&gDisplayWatch.lastGlobalRetired,__ATOMIC_RELAXED);\n'
        '        __atomic_thread_fence(__ATOMIC_ACQUIRE);\n'
        '        if(__atomic_load_n(&gDisplayWatch.lastSeq,__ATOMIC_ACQUIRE)!=ls1)continue;\n'
        '        if(displayWatchReached(r0Target,r1Target,globalTarget,useSurface,done,retired))\n'
        '            fireDisplayWatchIfClaimed();\n'
        '        break;\n'
        '    }\n'
        '}\n'
        'void NativeAdrenoSubmit::checkDisplayWatch(bool forceWake)\n'
        '{\n'
        '    if(!__atomic_load_n(&gDisplayWatch.cb,__ATOMIC_ACQUIRE))return;\n'
        '    uint32_t submitted=0,retired=0,done[2]={0,0};\n'
        '    const bool known=fenceProgress(&submitted,&retired,done);\n'
        '    if(known)publishDisplayProgress(done,retired);\n'
        '    __atomic_thread_fence(__ATOMIC_SEQ_CST);\n'
        '    if(!__atomic_load_n(&gDisplayWatch.armed,__ATOMIC_ACQUIRE))return;\n'
        '    if(forceWake) {\n'
        '        fireDisplayWatchIfClaimed();\n'
        '        return;\n'
        '    }\n'
        '    if(!known)return;\n'
        '    const uint32_t s1=__atomic_load_n(&gDisplayWatch.seq,__ATOMIC_ACQUIRE);\n'
        '    if(s1&1u)return;\n'
        '    const uint32_t r0Target=__atomic_load_n(&gDisplayWatch.r0Target,__ATOMIC_RELAXED);\n'
        '    const uint32_t r1Target=__atomic_load_n(&gDisplayWatch.r1Target,__ATOMIC_RELAXED);\n'
        '    const uint32_t globalTarget=__atomic_load_n(&gDisplayWatch.globalTarget,__ATOMIC_RELAXED);\n'
        '    const bool useSurface=__atomic_load_n(&gDisplayWatch.useSurface,__ATOMIC_RELAXED)!=0u;\n'
        '    __atomic_thread_fence(__ATOMIC_ACQUIRE);\n'
        '    if(__atomic_load_n(&gDisplayWatch.seq,__ATOMIC_ACQUIRE)!=s1)return;\n'
        '    if(displayWatchReached(r0Target,r1Target,globalTarget,useSurface,done,retired))\n'
        '        fireDisplayWatchIfClaimed();\n'
        '}\n'
        'IOReturn NativeAdrenoSubmit::attach(NativeAdrenoVm *vm,NativeAdrenoRing *ring)\n',
        'submit_cpp display watch impl')
    text = once(text,
        '    vm_=vm;ring_=ring;rings_[0]=ring;ring_count_=1;attached_=true;stats_={};table_vm_=vm;\n',
        '    vm_=vm;ring_=ring;rings_[0]=ring;ring_count_=1;attached_=true;stats_={};table_vm_=vm;\n'
        '    resetDisplayProgress();\n',
        'submit_cpp attach resetDisplayProgress')
    text = once(text,
        '    if(rings){rings[0]=done[0];rings[1]=done[1];}\n'
        '    *submitted=issued;*retired=prefix;return true;\n'
        '}\n',
        '    if(rings){rings[0]=done[0];rings[1]=done[1];}\n'
        '    *submitted=issued;*retired=prefix;return true;\n'
        '}\n'
        'bool NativeAdrenoSubmit::surfaceFenceProgress(uint64_t first_pa,uint64_t mid_pa,uint64_t last_pa,NativeAdrenoSurfaceFenceInfo *info)\n'
        '{\n'
        '    if(!info)return false;\n'
        '    *info={};\n'
        '    if(!fenceProgress(&info->global_submitted,&info->global_retired,info->ring_done))return false;\n'
        '    publishDisplayProgress(info->ring_done,info->global_retired);\n'
        '    info->recovery_epoch=recovery_epoch_;\n'
        '    if(preemption())info->flags|=(1u<<3);\n'
        '    for(const auto &job:jobs_) {\n'
        '        if(!job.active || job.ring>=2)continue;\n'
        '        if((int32_t)(job.fence-info->ring_done[job.ring])<=0)continue;\n'
        '        bool match=false;\n'
        '        if(!job.writes_complete || !first_pa) {\n'
        '            match=true;\n'
        '            info->flags|=(1u<<0);\n'
        '        } else {\n'
        '            for(uint8_t k=0;k<job.write_count;++k) {\n'
        '                const NativeAdrenoWriteTarget &w=job.writes[k];\n'
        '                if(w.first_pa==first_pa || (mid_pa && w.mid_pa==mid_pa) || (last_pa && w.last_pa==last_pa)) {\n'
        '                    match=true;\n'
        '                    break;\n'
        '                }\n'
        '            }\n'
        '        }\n'
        '        if(match) {\n'
        '            info->flags|=(job.ring==0?(1u<<1):(1u<<2));\n'
        '            uint32_t &t=info->surf_target[job.ring];\n'
        '            if(!t || (int32_t)(job.fence-t)>0)t=job.fence;\n'
        '        }\n'
        '    }\n'
        '    return true;\n'
        '}\n'
        'bool NativeAdrenoSubmit::softwareFenceStatus(uint32_t *submitted,uint32_t *global_retired,uint32_t ring_retired[2]) const\n'
        '{\n'
        '    if(!attached_ || !submitted || !global_retired || !ring_retired)return false;\n'
        '    uint32_t issued=fence_issued_;\n'
        '    const uint32_t r0=ring(0)?ring(0)->lastSubmitted():0;\n'
        '    const uint32_t r1=(ring_count_>1 && ring(1))?ring(1)->lastSubmitted():0;\n'
        '    if((int32_t)(r0-issued)>0)issued=r0;\n'
        '    if(ring_count_>1 && (int32_t)(r1-issued)>0)issued=r1;\n'
        '    uint32_t g_ret=issued;\n'
        '    uint32_t r_ret[2]={r0,ring_count_>1?r1:r0};\n'
        '    for(const auto &job:jobs_) {\n'
        '        if(!job.active)continue;\n'
        '        if((int32_t)((job.fence-1)-g_ret)<0)g_ret=job.fence-1;\n'
        '        const unsigned ri=job.ring<2?job.ring:0;\n'
        '        if((int32_t)((job.fence-1)-r_ret[ri])<0)r_ret[ri]=job.fence-1;\n'
        '    }\n'
        '    if(ring_count_<=1 || (ring_count_>1 && !r1))r_ret[1]=r_ret[0];\n'
        '    *submitted=issued;*global_retired=g_ret;ring_retired[0]=r_ret[0];ring_retired[1]=r_ret[1];\n'
        '    return true;\n'
        '}\n'
        'void NativeAdrenoSubmit::setPendingManifest(const NativeAdrenoSubmitManifest *manifest,uint32_t stats_slot)\n'
        '{\n'
        '    if(manifest) {\n'
        '        memcpy(&pending_manifest_,manifest,sizeof(pending_manifest_));\n'
        '        pending_stats_slot_=stats_slot;\n'
        '    } else {\n'
        '        memset(&pending_manifest_,0,sizeof(pending_manifest_));\n'
        '        pending_stats_slot_=4;\n'
        '    }\n'
        '}\n'
        'void NativeAdrenoSubmit::bumpSurfaceGenOverflow()\n'
        '{\n'
        '    ++surface_gen_overflow_;\n'
        '    if(!surface_gen_overflow_)surface_gen_overflow_=1;\n'
        '}\n'
        'void NativeAdrenoSubmit::resetSurfaceGenTable()\n'
        '{\n'
        '    memset(surface_gen_,0,sizeof(surface_gen_));\n'
        '    surface_gen_overflow_=1;surface_gen_lru_=0;\n'
        '}\n'
        'void NativeAdrenoSubmit::recordSurfaceWrites(const NativeAdrenoWriteTarget *writes,uint8_t count,bool complete)\n'
        '{\n'
        '    if(!complete || global_imports_.hasPartialAlias()) {\n'
        '        bumpSurfaceGenOverflow();\n'
        '        return;\n'
        '    }\n'
        '    for(uint8_t i=0;i<count;++i) {\n'
        '        const NativeAdrenoWriteTarget &t=writes[i];\n'
        '        if(!t.first_pa && !t.byte_len)continue;\n'
        '        size_t slot=SurfaceGenSlots,empty=SurfaceGenSlots,victim=0;\n'
        '        uint32_t oldest_lru=UINT32_MAX;\n'
        '        for(size_t k=0;k<SurfaceGenSlots;++k) {\n'
        '            const SurfaceGenEntry &e=surface_gen_[k];\n'
        '            if(e.gen && e.first_pa==t.first_pa && e.mid_pa==t.mid_pa && e.last_pa==t.last_pa && e.byte_len==t.byte_len) {\n'
        '                slot=k;break;\n'
        '            }\n'
        '            if(!e.gen && empty==SurfaceGenSlots)empty=k;\n'
        '            if(e.gen && e.lru<oldest_lru) {oldest_lru=e.lru;victim=k;}\n'
        '        }\n'
        '        const uint32_t tick=++surface_gen_lru_;\n'
        '        if(slot<SurfaceGenSlots) {\n'
        '            surface_gen_[slot].gen=surface_gen_[slot].gen+1;\n'
        '            if(!surface_gen_[slot].gen) {surface_gen_[slot].gen=1;bumpSurfaceGenOverflow();}\n'
        '            surface_gen_[slot].lru=tick;\n'
        '        } else if(empty<SurfaceGenSlots) {\n'
        '            surface_gen_[empty]={t.first_pa,t.mid_pa,t.last_pa,t.byte_len,1u,tick};\n'
        '        } else {\n'
        '            surface_gen_[victim]={t.first_pa,t.mid_pa,t.last_pa,t.byte_len,1u,tick};\n'
        '            bumpSurfaceGenOverflow();\n'
        '        }\n'
        '    }\n'
        '}\n'
        'uint64_t NativeAdrenoSubmit::querySurfaceGen(uint64_t first_pa,uint64_t mid_pa,uint64_t last_pa,uint64_t byte_len) const\n'
        '{\n'
        '    uint32_t entry_gen=0;\n'
        '    for(size_t k=0;k<SurfaceGenSlots;++k) {\n'
        '        const SurfaceGenEntry &e=surface_gen_[k];\n'
        '        if(e.gen && e.first_pa==first_pa && e.mid_pa==mid_pa && e.last_pa==last_pa &&\n'
        '           (byte_len==0 || e.byte_len==byte_len)) {\n'
        '            entry_gen=e.gen;break;\n'
        '        }\n'
        '    }\n'
        '    return (static_cast<uint64_t>(surface_gen_overflow_)<<32)|static_cast<uint64_t>(entry_gen);\n'
        '}\n',
        'submit_cpp softwareFenceStatus + SurfaceGen')
    text = once(text,
        'IOReturn NativeAdrenoSubmit::release(Job &job)\n',
        'IOReturn NativeAdrenoSubmit::release(Job &job,bool acquire_imported)\n',
        'submit_cpp release sig')
    text = once(text,
        '    if(vm->acquireImported())return poison();\n',
        '    if(acquire_imported && vm->acquireImportedScoped(job.manifest,job.stats_slot))return poison();\n',
        'submit_cpp acquireImportedScoped')
    text = once(text,
        '    IOReturn swept=retireCompleted();\n',
        '    if(retire_in_flight_)return kIOReturnBusy;\n'
        '    IOReturn swept=retireCompleted();\n',
        'submit_cpp retire_in_flight_ guard in submit')
    text = once(text,
        '    job={};return kIOReturnSuccess;\n',
        '    job.reset();return kIOReturnSuccess;\n',
        'submit_cpp release job.reset')
    text = once(text,
        '    attached_=false;vm_=nullptr;ring_=nullptr;return kIOReturnSuccess;\n',
        '    resetSurfaceGenTable();global_imports_.release();\n'
        '    resetDisplayProgress();\n'
        '    memset(&pending_manifest_,0,sizeof(pending_manifest_));pending_stats_slot_=4;\n'
        '    attached_=false;vm_=nullptr;ring_=nullptr;return kIOReturnSuccess;\n',
        'submit_cpp detach cleanup')
    text = once(text,
        '    IOReturn status=vm_->publishMapped();\n',
        '    IOReturn status=vm_->publishMappedScoped(pending_manifest_,pending_stats_slot_);\n',
        'submit_cpp publishMappedScoped')
    text = once(text,
        '        if(target->poisoned()) {\n'
        '            *job=Job{};++stats_.poisoned_jobs;\n',
        '        memset(&pending_manifest_,0,sizeof(pending_manifest_));pending_stats_slot_=4;\n'
        '        if(target->poisoned()) {\n'
        '            job->reset();++stats_.poisoned_jobs;\n',
        'submit_cpp submit job->reset')
    text = once(text,
        '    if(preemption()) {fence_issued_=value;noteFence(value,uint8_t(index));}\n',
        '    fence_issued_=value;\n'
        '    if(preemption()) {noteFence(value,uint8_t(index));}\n'
        '    memcpy(&job->manifest,&pending_manifest_,sizeof(job->manifest));\n'
        '    job->stats_slot=pending_stats_slot_;\n'
        '    memset(&pending_manifest_,0,sizeof(pending_manifest_));pending_stats_slot_=4;\n'
        '    job->writes_complete=vm_->collectWriteTargets(job->manifest,job->writes,Job::JobWriteMax,&job->write_count);\n'
        '    recordSurfaceWrites(job->writes,job->write_count,job->writes_complete);\n',
        'submit_cpp commit manifest and writes')
    text = once(text,
        '    IOReturn status=release(*job);\n'
        '    if(status)return status;\n'
        '    ++stats_.completed;\n'
        '    return kIOReturnSuccess;\n',
        '    IOReturn status=release(*job);\n'
        '    if(status)return status;\n'
        '    ++stats_.completed;\n'
        '    checkDisplayWatch(false);\n'
        '    return kIOReturnSuccess;\n',
        'submit_cpp wait checkDisplayWatch')
    text = once(text,
        'IOReturn NativeAdrenoSubmit::retireCompleted()\n'
        '{\n'
        '    if(!attached_ || poisoned_)return kIOReturnNotReady;\n'
        '    for(auto &job:jobs_) {\n'
        '        if(!job.active)continue;\n'
        '        NativeAdrenoRing *const r=ringOfFence(job.fence);\n'
        '    const NativeAdrenoRingFence state=r?r->observeFence(job.fence,nullptr,0,nullptr):NativeAdrenoRingFenceArgument;\n'
        '        if(state==NativeAdrenoRingFencePoisoned)return poison();\n'
        '        if(state!=NativeAdrenoRingFenceComplete)continue;\n'
        '        const IOReturn status=release(job);\n'
        '        if(status)return status;\n'
        '        ++stats_.completed;\n'
        '    }\n'
        '    /* A ring that went idle leaves the CP to the other ring\'s queued work (driveSwitch decides by priority). */\n'
        '    driveSwitch(nullptr);\n'
        '    return kIOReturnSuccess;\n'
        '}\n',
        'IOReturn NativeAdrenoSubmit::retireCompleted(IOLock *lock)\n'
        '{\n'
        '    if(!attached_ || poisoned_)return kIOReturnNotReady;\n'
        '    if(!lock) {\n'
        '        for(auto &job:jobs_) {\n'
        '            if(!job.active || job.retiring)continue;\n'
        '            NativeAdrenoRing *const r=ringOfFence(job.fence);\n'
        '            const NativeAdrenoRingFence state=r?r->observeFence(job.fence,nullptr,0,nullptr):NativeAdrenoRingFenceArgument;\n'
        '            if(state==NativeAdrenoRingFencePoisoned)return poison();\n'
        '            if(state!=NativeAdrenoRingFenceComplete)continue;\n'
        '            const IOReturn status=release(job,true);\n'
        '            if(status)return status;\n'
        '            ++stats_.completed;\n'
        '        }\n'
        '        driveSwitch(nullptr);\n'
        '        checkDisplayWatch(false);\n'
        '        return kIOReturnSuccess;\n'
        '    }\n'
        '    if(retire_in_flight_)return kIOReturnSuccess;\n'
        '    enum : size_t { kMaxBatchJobs = 16, kMaxAcquireItems = 64 };\n'
        '    Job *batch_jobs[kMaxBatchJobs]{};\n'
        '    size_t batch_count=0;\n'
        '    NativeAdrenoVm::AcquireItem items[kMaxAcquireItems]{};\n'
        '    IOReturn item_status[kMaxAcquireItems]{};\n'
        '    size_t item_count=0;\n'
        '    for(auto &job:jobs_) {\n'
        '        if(!job.active || job.retiring)continue;\n'
        '        NativeAdrenoRing *const r=ringOfFence(job.fence);\n'
        '        const NativeAdrenoRingFence state=r?r->observeFence(job.fence,nullptr,0,nullptr):NativeAdrenoRingFenceArgument;\n'
        '        if(state==NativeAdrenoRingFencePoisoned)return poison();\n'
        '        if(state!=NativeAdrenoRingFenceComplete)continue;\n'
        '        NativeAdrenoVm *vm=job.vm?job.vm:vm_;\n'
        '        size_t before=item_count;\n'
        '        const auto col=vm->collectAcquireScoped(job.manifest,job.stats_slot,items,kMaxAcquireItems,&item_count);\n'
        '        if(col==NativeAdrenoVm::AcquireCollect::Collected && batch_count<kMaxBatchJobs) {\n'
        '            job.retiring=true;\n'
        '            batch_jobs[batch_count++]=&job;\n'
        '        } else {\n'
        '            for(size_t k=before;k<item_count;++k)(void)items[k].vm->finishAcquireItem(items[k].vm_handle,kIOReturnSuccess);\n'
        '            item_count=before;\n'
        '            const IOReturn st=release(job,true);\n'
        '            if(st)return st;\n'
        '            ++stats_.completed;\n'
        '        }\n'
        '    }\n'
        '    bool any_err=false;\n'
        '    IOReturn result=kIOReturnSuccess;\n'
        '    if(item_count) {\n'
        '        retire_in_flight_=true;\n'
        '        IOLockUnlock(lock);\n'
        '        for(size_t i=0;i<item_count;++i) {\n'
        '            item_status[i]=items[i].memory->acquireDeviceWrites(items[i].offset,items[i].bytes,NativeAdrenoPhaseComplete);\n'
        '        }\n'
        '        IOLockLock(lock);\n'
        '        retire_in_flight_=false;\n'
        '        for(size_t i=0;i<item_count;++i) {\n'
        '            const IOReturn st=items[i].vm->finishAcquireItem(items[i].vm_handle,item_status[i]);\n'
        '            if(st){any_err=true;if(!result)result=st;}\n'
        '        }\n'
        '    }\n'
        '    for(size_t i=0;i<batch_count;++i) {\n'
        '        Job *job=batch_jobs[i];\n'
        '        if(!job)continue;\n'
        '        job->retiring=false;\n'
        '        if(!any_err && !poisoned_) {\n'
        '            const IOReturn st=release(*job,false);\n'
        '            if(st){any_err=true;if(!result)result=st;}\n'
        '            else ++stats_.completed;\n'
        '        }\n'
        '    }\n'
        '    if(any_err && !poisoned_)result=poison();\n'
        '    else if(poisoned_ && !result)result=kIOReturnNotReady;\n'
        '    if(!poisoned_) {\n'
        '        driveSwitch(nullptr);\n'
        '        checkDisplayWatch(false);\n'
        '    }\n'
        '    return result;\n'
        '}\n',
        'submit_cpp two-phase unlocked retireCompleted (Fix B)')
    text = once(text,
        '        for(auto &job:jobs_)if(job.active && job.ring==1 && job.ring!=preempt_.loaded()) {\n',
        '        for(auto &job:jobs_)if(job.active && !job.retiring && job.ring==1 && job.ring!=preempt_.loaded()) {\n',
        'submit_cpp hangCheck skip retiring')
    text = once(text,
        '    ++stats_.restarts;\n'
        '    return kIOReturnSuccess;\n',
        '    ++stats_.restarts;\n'
        '    ++recovery_epoch_;bumpSurfaceGenOverflow();\n'
        '    checkDisplayWatch(true);\n'
        '    return kIOReturnSuccess;\n',
        'submit_cpp recover epoch')
    text = once(text,
        '    if(!preempt_dead_) {gpuTraceEvent(GpuTraceRecovery,0,1,reason,preempt_.loaded(),fence_issued_);preempt_dead_=true;dead_reason_=reason;}\n',
        '    if(!preempt_dead_) {gpuTraceEvent(GpuTraceRecovery,0,1,reason,preempt_.loaded(),fence_issued_);preempt_dead_=true;dead_reason_=reason;++recovery_epoch_;checkDisplayWatch(true);}\n',
        'submit_cpp markPreemptDead epoch and watch')
    return text


def userclient_h(text):
    text = once(text,
        '    NativeAdrenoAbiSubmit submit_request_{};   /* the submit request as copied in, for the same reason */\n',
        '    NativeAdrenoAbiSubmit submit_request_{};   /* the submit request as copied in, for the same reason */\n'
        '    NativeAdrenoAbiSubmitManifest submit_manifest_request_{};\n'
        '    NativeAdrenoSubmitManifest submit_manifest_snapshot_{};\n'
        '    bool render_server_=false;\n',
        'userclient_h manifest members')
    text = once(text,
        '    static bool systemWriteCombined();\n',
        '    void setRenderServer(bool on) {render_server_=on;}\n'
        '    bool isRenderServer() const {return render_server_;}\n'
        '    bool importRwCoherentAllowed() const {return ownedCoherent() && importRwCoherentEnabled() && !render_server_;}\n'
        '    static bool systemWriteCombined();\n'
        '    static bool ownedCoherent();\n'
        '    static bool importRwCoherentEnabled();\n'
        '    static bool statusPageEnabled();\n'
        '    static void setStatusPageEnabled(bool enabled);\n',
        'userclient_h static helpers')
    text = once(text,
        '    IOReturn submit(const NativeAdrenoAbiSubmit *,NativeAdrenoAbiSubmitReply *,\n'
        '        const NativeAdrenoRingClock *);\n',
        '    IOReturn submit(const NativeAdrenoAbiSubmit *,NativeAdrenoAbiSubmitReply *,\n'
        '        const NativeAdrenoRingClock *);\n'
        '    IOReturn submitManifest(const NativeAdrenoAbiSubmitManifest *,NativeAdrenoAbiSubmitReply *,\n'
        '        const NativeAdrenoRingClock *);\n'
        '    IOReturn getSurfaceGen(const NativeAdrenoAbiSurfaceGenQuery *,NativeAdrenoAbiSurfaceGenReply *);\n'
        '    IOReturn importBoPrepared(const NativeAdrenoAbiBoImport *,void *task,struct NativeAdrenoImportedPages *prepared,\n'
        '        NativeAdrenoAbiBoAllocReply *);\n'
        '    IOReturn recordImportFailure(const NativeAdrenoAbiBoImport *,IOReturn status,const struct NativeAdrenoImportedPages *failed);\n',
        'userclient_h method decls')
    return text


def userclient_cpp(text):
    text = once(text,
        'static bool ownedCoherent() {return native_adreno_owned_coherent && native_adreno_io_coherent;}\n'
        'bool NativeAdrenoUserClient::systemWriteCombined() {return native_adreno_wc_enabled && !ownedCoherent();}\n',
        'extern "C" boolean_t PE_parse_boot_argn(const char *,void *,int);\n'
        'extern "C" {volatile uint32_t native_adreno_import_rw_coherent=~0u;}\n'
        'static volatile uint32_t g_status_page_enabled=0;\n'
        'bool NativeAdrenoUserClient::ownedCoherent() {return native_adreno_owned_coherent && native_adreno_io_coherent;}\n'
        'bool NativeAdrenoUserClient::importRwCoherentEnabled()\n'
        '{\n'
        '    if(native_adreno_import_rw_coherent==~0u) {\n'
        '        uint32_t on=0;\n'
        '        PE_parse_boot_argn("elden-gpu-impw-coherent",&on,sizeof on);\n'
        '        native_adreno_import_rw_coherent=on?1u:0u;\n'
        '    }\n'
        '    return native_adreno_import_rw_coherent!=0;\n'
        '}\n'
        'bool NativeAdrenoUserClient::statusPageEnabled() {return __atomic_load_n(&g_status_page_enabled,__ATOMIC_ACQUIRE)!=0;}\n'
        'void NativeAdrenoUserClient::setStatusPageEnabled(bool enabled) {__atomic_store_n(&g_status_page_enabled,enabled?1u:0u,__ATOMIC_RELEASE);}\n'
        'bool NativeAdrenoUserClient::systemWriteCombined() {return native_adreno_wc_enabled && !ownedCoherent();}\n',
        'userclient_cpp static helpers')
    text = once(text,
        'extern "C" {extern uint64_t (*native_adreno_vm_now_us)(void);volatile uint32_t native_adreno_method_stats[20][4];volatile uint32_t native_adreno_map_fail[7][2];}\n',
        'extern "C" {extern uint64_t (*native_adreno_vm_now_us)(void);volatile uint32_t native_adreno_method_stats[24][4];volatile uint32_t native_adreno_map_fail[7][2];}\n',
        'userclient_cpp method stats 24')
    text = once(text,
        '    params->flags=NativeAdrenoParamsHostImport|(ownedCoherent()?uint32_t(NativeAdrenoParamsOwnedCoherent):0u)|\n'
        '        (NativeAdrenoMemory::memoryPressure()?uint32_t(NativeAdrenoParamsMemoryPressure):0u);params->max_bo_bytes=maxBoBytes();\n',
        '    params->flags=NativeAdrenoParamsHostImport|(ownedCoherent()?uint32_t(NativeAdrenoParamsOwnedCoherent):0u)|\n'
        '        (NativeAdrenoMemory::memoryPressure()?uint32_t(NativeAdrenoParamsMemoryPressure):0u)|\n'
        '        uint32_t(NativeAdrenoParamsSubmitManifest)|uint32_t(NativeAdrenoParamsSubmitManifestSeed)|\n'
        '        (statusPageEnabled()?uint32_t(NativeAdrenoParamsStatusPage):0u)|\n'
        '        (importRwCoherentAllowed()?uint32_t(NativeAdrenoParamsImportRwCoherent):0u)|\n'
        '        uint32_t(NativeAdrenoParamsImportUncachedProbe);params->max_bo_bytes=maxBoBytes();\n',
        'userclient_cpp query flags')
    text = once(text,
        '    else status=entry->memory.allocateSystem((size_t)request->bytes,output_bits_,(size_t)request->bytes,write_combined,offered_pages_);\n',
        '    else status=entry->memory.allocateSystem((size_t)request->bytes,output_bits_,(size_t)request->bytes,write_combined,offered_pages_,ownedCoherent());\n',
        'userclient_cpp allocateSystem coherent')
    text = once(text,
        'extern "C" volatile uint32_t native_adreno_import_stage;\n',
        'extern "C" {extern volatile uint32_t native_adreno_import_stage;extern volatile uint64_t native_adreno_import_fail_pa,native_adreno_import_fail_offset;}\n',
        'userclient_cpp import fail externs')
    text = once(text,
        'IOReturn NativeAdrenoUserClient::mapBo(',
        'IOReturn NativeAdrenoUserClient::recordImportFailure(const NativeAdrenoAbiBoImport *request,IOReturn status,\n'
        '    const NativeAdrenoImportedPages *failed)\n'
        '{\n'
        '    if(!open_)return kIOReturnNotReady;\n'
        '    native_adreno_import_diag[0]=native_adreno_import_diag[0]+1;\n'
        '    if(failed) {\n'
        '        native_adreno_import_stage=failed->fail_stage;\n'
        '        if(failed->fail_stage==18) {\n'
        '            native_adreno_import_fail_pa=failed->fail_pa;\n'
        '            native_adreno_import_fail_offset=failed->fail_offset;\n'
        '        }\n'
        '    }\n'
        '    noteImport(status,failed?failed->fail_stage:native_adreno_import_stage,\n'
        '        request?request->bytes:0,request?request->address:0);\n'
        '    return status;\n'
        '}\n'
        'IOReturn NativeAdrenoUserClient::importBoPrepared(const NativeAdrenoAbiBoImport *request,void *task,\n'
        '    NativeAdrenoImportedPages *prepared,NativeAdrenoAbiBoAllocReply *reply)\n'
        '{\n'
        '    if(!request || !reply)return kIOReturnBadArgument;reply->handle=0;\n'
        '    if(!open_)return kIOReturnNotReady;\n'
        '    native_adreno_import_diag[0]=native_adreno_import_diag[0]+1;\n'
        '    const uint64_t limit=maxBoBytes();\n'
        '    if(!task || !request->address || ((request->address|request->bytes)&4095) || !request->bytes || request->bytes>limit) {\n'
        '        noteImport(kIOReturnBadArgument,1,request->bytes,request->address);\n'
        '        return kIOReturnBadArgument;\n'
        '    }\n'
        '    Entry *entry=free();\n'
        '    if(!entry) {noteImport(kIOReturnNoResources,2,request->bytes,request->address);return kIOReturnNoResources;}\n'
        '    const IOReturn status=entry->memory.adoptImport(prepared,task,request->address,(size_t)request->bytes,output_bits_,(size_t)request->bytes);\n'
        '    if(status) {\n'
        '        noteImport(status,native_adreno_import_stage,request->bytes,request->address);\n'
        '        clear(*entry);\n'
        '        return status;\n'
        '    }\n'
        '    publish(*entry);\n'
        '    const uint32_t pid=static_cast<uint32_t>(proc_selfpid());\n'
        '    entry->mapped=0;entry->iova=0;entry->mapped_state=false;entry->imported=true;entry->imported_pid=pid;\n'
        '    reply->handle=entry->handle;\n'
        '    gpuTraceEvent(GpuTraceImport,proc_selfpid(),1,request->address,request->bytes,entry->handle,entry->memory.spanCount()?entry->memory.spans()[0].physical:0);\n'
        '    native_adreno_import_live[0]=native_adreno_import_live[0]+1;\n'
        '    {\n'
        '        const unsigned slot=3+(gImportNext++%8)*4;\n'
        '        native_adreno_import_live[slot]=request->address;native_adreno_import_live[slot+1]=(static_cast<uint64_t>(pid)<<40)|request->bytes;\n'
        '        native_adreno_import_live[slot+2]=entry->handle;native_adreno_import_live[slot+3]=1;\n'
        '    }\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoUserClient::mapBo(',
        'userclient_cpp importBoPrepared + recordImportFailure')
    text = once(text,
        '    if(!(request->permissions&1) || (request->permissions&~3u) || request->writeback>1 ||\n'
        '        (request->shareability!=2 && request->shareability!=3) || request->reserved ||\n'
        '        (request->iova&4095))return kIOReturnBadArgument;\n',
        '    const bool require_uncached=(request->reserved==NativeAdrenoMapFlagRequireUncached);\n'
        '    if(!(request->permissions&1) || (request->permissions&~3u) || request->writeback>1 ||\n'
        '        (request->shareability!=2 && request->shareability!=3) ||\n'
        '        (request->reserved && !require_uncached) ||\n'
        '        (request->iova&4095))return kIOReturnBadArgument;\n',
        'userclient_cpp mapBo require_uncached check')
    text = once(text,
        '    const unsigned permissions=entry->memory.readOnly()?(request->permissions&~2u):request->permissions;\n',
        '    const unsigned permissions=entry->memory.readOnly()?(request->permissions&~2u):request->permissions;\n'
        '    if(require_uncached) {\n'
        '        if(!entry->memory.imported() || !(permissions&2u) || request->writeback || request->shareability!=2u)\n'
        '            return kIOReturnBadArgument;\n'
        '        if(!entry->memory.ownerUncached())\n'
        '            return kIOReturnUnsupported;\n'
        '    }\n'
        '    /* PR #37 Fix A: opt-in WB-IS coherence for non-compositor VM_WIMG_DEFAULT RW imports.\n'
        '     * Reject if IO coherence/boot-arg is off, caller is render server (non-coherent DPU scanout),\n'
        '     * backing pages are WC/uncached (ownerUncached), or shareability is not inner-shareable (3). */\n'
        '    if(entry->memory.imported() && (permissions&2u) && request->writeback) {\n'
        '        if(!importRwCoherentAllowed() || entry->memory.ownerUncached() || request->shareability!=3u)\n'
        '            return kIOReturnBadArgument;\n'
        '    }\n',
        'userclient_cpp mapBo require_uncached + importRwCoherent gate')
    text = once(text,
        '    if(status)return status;\n'
        '    entry->mapped=handle;entry->iova=request->iova;entry->mapped_state=true;\n',
        '    if(status)return status;\n'
        '    if(entry->memory.imported())submit_->trackImportedSurfaceMap(&entry->memory);\n'
        '    entry->mapped=handle;entry->iova=request->iova;entry->mapped_state=true;\n',
        'userclient_cpp mapBo track')
    text = once(text,
        '        if(unmap) {noteFreeRefused(entry->imported,entry->handle,unmap);return unmap;}\n'
        '        entry->mapped_state=false;entry->mapped=0;entry->iova=0;\n',
        '        if(unmap) {noteFreeRefused(entry->imported,entry->handle,unmap);return unmap;}\n'
        '        if(entry->memory.imported())submit_->trackImportedSurfaceUnmap(&entry->memory);\n'
        '        entry->mapped_state=false;entry->mapped=0;entry->iova=0;\n',
        'userclient_cpp freeBo untrack')
    text = once(text,
        'IOReturn NativeAdrenoUserClient::attachTimer(const NativeAdrenoTimer *timer)\n',
        'IOReturn NativeAdrenoUserClient::submitManifest(const NativeAdrenoAbiSubmitManifest *request,\n'
        '    NativeAdrenoAbiSubmitReply *reply,const NativeAdrenoRingClock *clock)\n'
        '{\n'
        '    if(!request || !reply)return kIOReturnBadArgument;reply->fence=0;\n'
        '    if(!open_)return kIOReturnNotReady;\n'
        '    if(request->base.reserved)return kIOReturnBadArgument;\n'
        '    if(request->manifest_flags & ~uint32_t(NativeAdrenoManifestFlagKnownMask))return kIOReturnBadArgument;\n'
        '    const bool has_cpu_tags=(request->manifest_flags & NativeAdrenoManifestFlagHasCpuTags)!=0;\n'
        '    const uint32_t max_entries=has_cpu_tags?uint32_t(NativeAdrenoAbiMaxManifestAccesses):uint32_t(NativeAdrenoAbiMaxManifestLegacyAccesses);\n'
        '    if(request->access_count>max_entries)return kIOReturnBadArgument;\n'
        '    NativeAdrenoSubmitManifest &snap=submit_manifest_snapshot_;\n'
        '    memset(&snap,0,sizeof(snap));\n'
        '    snap.flags=request->manifest_flags;snap.seq=request->manifest_seq;\n'
        '    const uint8_t *raw_accesses=reinterpret_cast<const uint8_t *>(request->accesses);\n'
        '    for(uint32_t i=0;i<request->access_count;++i) {\n'
        '        uint64_t handle=0,cpu_tag=0;\n'
        '        uint32_t offset_pages=0,pages_and_flags=0;\n'
        '        if(has_cpu_tags) {\n'
        '            const NativeAdrenoAbiSubmitAccess &a=request->accesses[i];\n'
        '            handle=a.handle;offset_pages=a.offset_pages;pages_and_flags=a.pages_and_flags;cpu_tag=a.cpu_tag;\n'
        '        } else {\n'
        '            NativeAdrenoAbiSubmitAccessLegacy a{};\n'
        '            memcpy(&a,raw_accesses+size_t(i)*sizeof(a),sizeof(a));\n'
        '            handle=a.handle;offset_pages=a.offset_pages;pages_and_flags=a.pages_and_flags;cpu_tag=0;\n'
        '        }\n'
        '        const uint32_t page_count=pages_and_flags & NativeAdrenoAccessPageCountMask;\n'
        '        if(!page_count || !(pages_and_flags & (NativeAdrenoAccessFlagRead|NativeAdrenoAccessFlagWrite)))\n'
        '            return kIOReturnBadArgument;\n'
        '        Entry *e=find(handle);\n'
        '        if(!e || !e->mapped_state) {\n'
        '            snap.kernel_invalid_handle=true;\n'
        '            continue;\n'
        '        }\n'
        '        snap.entries[snap.count++]={e->mapped,offset_pages,pages_and_flags,cpu_tag};\n'
        '    }\n'
        '    submit_->setPendingManifest(&snap,stats_slot_);\n'
        '    const IOReturn st=submit(&request->base,reply,clock);\n'
        '    submit_->setPendingManifest(nullptr,4);\n'
        '    return st;\n'
        '}\n'
        'IOReturn NativeAdrenoUserClient::getSurfaceGen(const NativeAdrenoAbiSurfaceGenQuery *request,\n'
        '    NativeAdrenoAbiSurfaceGenReply *reply)\n'
        '{\n'
        '    if(!request || !reply)return kIOReturnBadArgument;reply->gen=0;\n'
        '    if(!open_)return kIOReturnNotReady;\n'
        '    Entry *e=find(request->handle);\n'
        '    if(!e || !e->mapped_state || !e->memory.imported())return kIOReturnSuccess;\n'
        '    NativeAdrenoWriteTarget target{};\n'
        '    if(!vm_->describeSurfaceTarget(e->mapped,&target))return kIOReturnSuccess;\n'
        '    reply->gen=submit_->querySurfaceGen(target.first_pa,target.mid_pa,target.last_pa,target.byte_len);\n'
        '    return kIOReturnSuccess;\n'
        '}\n'
        'IOReturn NativeAdrenoUserClient::attachTimer(const NativeAdrenoTimer *timer)\n',
        'userclient_cpp submitManifest + getSurfaceGen')
    text = once(text,
        '    case NativeAdrenoMethodWaitFence:return sizeof(NativeAdrenoAbiWaitFence);\n'
        '    default:return SIZE_MAX;\n',
        '    case NativeAdrenoMethodWaitFence:return sizeof(NativeAdrenoAbiWaitFence);\n'
        '    case NativeAdrenoMethodSubmitManifest:return sizeof(NativeAdrenoAbiSubmitManifest);\n'
        '    case NativeAdrenoMethodGetSurfaceGen:return sizeof(NativeAdrenoAbiSurfaceGenQuery);\n'
        '    default:return SIZE_MAX;\n',
        'userclient_cpp inputSize')
    text = once(text,
        '    case NativeAdrenoMethodBoImport:return sizeof(NativeAdrenoAbiBoAllocReply);\n'
        '    default:return SIZE_MAX;\n',
        '    case NativeAdrenoMethodBoImport:return sizeof(NativeAdrenoAbiBoAllocReply);\n'
        '    case NativeAdrenoMethodSubmitManifest:return sizeof(NativeAdrenoAbiSubmitReply);\n'
        '    case NativeAdrenoMethodGetSurfaceGen:return sizeof(NativeAdrenoAbiSurfaceGenReply);\n'
        '    default:return SIZE_MAX;\n',
        'userclient_cpp outputSize')
    text = once(text,
        '            if(method>=20)return;\n',
        '            if(method>=24)return;\n',
        'userclient_cpp tally bound 24')
    text = once(text,
        '    case NativeAdrenoMethodSubmit: {\n'
        '        NativeAdrenoAbiSubmit &request=submit_request_;\n'
        '        memcpy(&request,input,sizeof(request));\n'
        '        NativeAdrenoAbiSubmitReply reply{};\n'
        '        status=submit(&request,&reply,clock);\n'
        '        if(!status)memcpy(output,&reply,sizeof(reply));\n'
        '        break;\n'
        '    }\n',
        '    case NativeAdrenoMethodSubmit: {\n'
        '        NativeAdrenoAbiSubmit &request=submit_request_;\n'
        '        memcpy(&request,input,sizeof(request));\n'
        '        NativeAdrenoAbiSubmitReply reply{};\n'
        '        status=submit(&request,&reply,clock);\n'
        '        if(!status)memcpy(output,&reply,sizeof(reply));\n'
        '        break;\n'
        '    }\n'
        '    case NativeAdrenoMethodSubmitManifest: {\n'
        '        NativeAdrenoAbiSubmitManifest &request=submit_manifest_request_;\n'
        '        memcpy(&request,input,sizeof(request));\n'
        '        NativeAdrenoAbiSubmitReply reply{};\n'
        '        status=submitManifest(&request,&reply,clock);\n'
        '        if(!status)memcpy(output,&reply,sizeof(reply));\n'
        '        break;\n'
        '    }\n'
        '    case NativeAdrenoMethodGetSurfaceGen: {\n'
        '        NativeAdrenoAbiSurfaceGenQuery request{};\n'
        '        memcpy(&request,input,sizeof(request));\n'
        '        NativeAdrenoAbiSurfaceGenReply reply{};\n'
        '        status=getSurfaceGen(&request,&reply);\n'
        '        if(!status)memcpy(output,&reply,sizeof(reply));\n'
        '        break;\n'
        '    }\n',
        'userclient_cpp dispatch cases')
    return text


def publish_cpp(text):
    text = once(text,
        '#include <IOKit/IOUserClient.h>\n',
        '#include <IOKit/IOUserClient.h>\n'
        '#include <libkern/c++/OSData.h>\n',
        'publish_cpp OSData include')
    # NativeAdreno PR #35 (6ef4b94): Fix 100% IOMemoryMap* leak in AGXDeviceUserClient::dropViews().
    # IOUserClient::removeMappingForDescriptor(view) returns a +1 retained IOMemoryMap* that
    # MUST be released unconditionally so user vm_map/pmap/ASID references are torn down.
    text = once(text,
        '        while(removeMappingForDescriptor(view))native_adreno_metal_diag.forced_unmaps=native_adreno_metal_diag.forced_unmaps+1;\n',
        '        while(IOMemoryMap *map=removeMappingForDescriptor(view)) {\n'
        '            map->release();\n'
        '            native_adreno_metal_diag.forced_unmaps=native_adreno_metal_diag.forced_unmaps+1;\n'
        '        }\n',
        'publish_cpp dropViews IOMemoryMap release (PR #35)')
    text = once(text,
        'volatile bool gPollerStarted=false;\n'
        '}\n',
        'volatile bool gPollerStarted=false;\n'
        'IOBufferMemoryDescriptor *gStatusPage=nullptr;\n'
        'NativeAdrenoSharedStatus *gStatusLine=nullptr;\n'
        'bool gStatusPageEnabled=false;\n'
        '}\n',
        'publish_cpp status page globals')
    text = once(text,
        '    NativeAdrenoRestart restart=nullptr;\n'
        '    void *restart_cookie=nullptr;\n'
        '} g;\n'
        '}\n',
        '    NativeAdrenoRestart restart=nullptr;\n'
        '    void *restart_cookie=nullptr;\n'
        '    uint32_t fault_epoch=0;\n'
        '    bool interrupts=false,wake_by_interrupt=false;\n'
        '} g;\n'
        'static void publishSharedStatus()\n'
        '{\n'
        '    if(!gStatusPageEnabled || !gStatusLine || !g.submit)return;\n'
        '    uint32_t submitted=0,global_retired=0,ring_retired[2]={0,0};\n'
        '    const bool ok=g.submit->softwareFenceStatus(&submitted,&global_retired,ring_retired);\n'
        '    const bool poisoned=!ok || g.submit->poisoned();\n'
        '    uint32_t flags=0;\n'
        '    if(poisoned)flags|=NativeAdrenoStatusPoisoned;\n'
        '    else if(g.interrupts && g.wake_by_interrupt)flags|=NativeAdrenoStatusIrqRetire;\n'
        '    if(g.submit->preemption() && !g.submit->preemptDead())flags|=NativeAdrenoStatusPreemption;\n'
        '    NativeAdrenoSharedStatus *p=gStatusLine;\n'
        '    const uint32_t s=__atomic_load_n(&p->seq,__ATOMIC_RELAXED);\n'
        '    __atomic_store_n(&p->seq,s+1u,__ATOMIC_RELAXED);\n'
        '    __atomic_thread_fence(__ATOMIC_RELEASE);\n'
        '    p->magic=NativeAdrenoStatusPageMagic;\n'
        '    p->version=NativeAdrenoStatusPageVer;\n'
        '    p->flags=flags;\n'
        '    p->submitted=submitted;\n'
        '    p->global_retired=global_retired;\n'
        '    p->ring_retired[0]=ring_retired[0];\n'
        '    p->ring_retired[1]=ring_retired[1];\n'
        '    p->fault_epoch=g.fault_epoch;\n'
        '    p->suspends=uint32_t(g.status.counts().suspends);\n'
        '    p->recovery_epoch=g.submit->recoveryEpoch();\n'
        '    __atomic_store_n(&p->seq,s+2u,__ATOMIC_RELEASE);\n'
        '}\n'
        '}\n',
        'publish_cpp publishSharedStatus')
    text = once(text,
        '                if(status)g.status.noteFault();\n'
        '                if(!status)g.status.noteSuspend();\n',
        '                if(status)g.status.noteFault();\n'
        '                if(!status)g.status.noteSuspend();\n'
        '                if(status || result.guilty)++g.fault_epoch;\n'
        '                publishSharedStatus();\n',
        'publish_cpp hangcheck publishSharedStatus')
    text = once(text,
        '        if(in_size<=0x700 && out_size<=0x700) {\n'
        '            uint8_t input[0x700],output[0x700];\n',
        '        if(in_size<=0x700 && out_size<=0x700) {\n'
        '            static uint8_t input[0x700],output[0x700];\n',
        'publish_cpp mailbox poller static buffers (<=2048B kernel stack frame)')
    text = once(text,
        '    if(type==NativeAdrenoMailboxType) {\n',
        '    if(type==NativeAdrenoStatusPageType) {\n'
        '        if(live_ && gStatusPageEnabled && gStatusPage) {\n'
        '            gStatusPage->retain();\n'
        '            *memory=gStatusPage;\n'
        '            *options=kIOMapAnywhere|kIOMapReadOnly;\n'
        '            return kIOReturnSuccess;\n'
        '        }\n'
        '        return kIOReturnNotReady;\n'
        '    }\n'
        '    if(type==NativeAdrenoMailboxType) {\n',
        'publish_cpp clientMemoryForType STAT')
    text = once(text,
        '            if(!request.contiguous && request.bytes && !(request.bytes&4095) && request.bytes<=limit)\n'
        '                (void)NativeAdrenoMemory::prepareSystem((size_t)request.bytes,NativeAdrenoUserClient::systemWriteCombined(),&pages);\n',
        '            if(!request.contiguous && request.bytes && !(request.bytes&4095) && request.bytes<=limit)\n'
        '                (void)NativeAdrenoMemory::prepareSystem((size_t)request.bytes,NativeAdrenoUserClient::systemWriteCombined(),&pages,NativeAdrenoUserClient::ownedCoherent());\n',
        'publish_cpp runCore prepareSystem coherent')
    text = once(text,
        '        spans=native_adreno_bo_memory[1]-spans;\n'
        '        dispatched=mach_absolute_time();\n'
        '        unlockTimed(lockWait);\n',
        '        publishSharedStatus();\n'
        '        spans=native_adreno_bo_memory[1]-spans;\n'
        '        dispatched=mach_absolute_time();\n'
        '        unlockTimed(lockWait);\n',
        'publish_cpp runCore publishSharedStatus')
    text = once(text,
        '        {&action,0,sizeof(NativeAdrenoAbiPriority),0,0},\n'
        '        {&action,0,sizeof(NativeAdrenoAbiNote),0,0}};\n',
        '        {&action,0,sizeof(NativeAdrenoAbiPriority),0,0},\n'
        '        {&action,0,sizeof(NativeAdrenoAbiNote),0,0},\n'
        '        {&action,0,sizeof(NativeAdrenoAbiSubmitManifest),0,sizeof(NativeAdrenoAbiSubmitReply)},\n'
        '        {&action,0,sizeof(NativeAdrenoAbiSurfaceGenQuery),0,sizeof(NativeAdrenoAbiSurfaceGenReply)}};\n',
        'publish_cpp externalMethod table 19/20')
    text = once(text,
        '    const bool done=g.submit->preemptIrq();\n'
        '    IOLockUnlock(g.lock);\n',
        '    const bool done=g.submit->preemptIrq();\n'
        '    publishSharedStatus();\n'
        '    IOLockUnlock(g.lock);\n',
        'publish_cpp preemptIrq publishSharedStatus')
    text = once(text,
        'extern "C" bool native_adreno_fences(uint32_t *submitted,uint32_t *retired)\n'
        '{\n'
        '    return native_adreno_fences_detail(submitted,retired,nullptr);\n'
        '}\n',
        'extern "C" bool native_adreno_fences(uint32_t *submitted,uint32_t *retired)\n'
        '{\n'
        '    return native_adreno_fences_detail(submitted,retired,nullptr);\n'
        '}\n'
        '/* OPT-E1: non-blocking per-surface producer fence query for GopFramebuffer direct scanout. */\n'
        'extern "C" bool native_adreno_surface_fence(uint64_t first_pa,uint64_t mid_pa,uint64_t last_pa,NativeAdrenoSurfaceFenceInfo *info)\n'
        '{\n'
        '    if(info)*info={};\n'
        '    if(!g.published || !g.submit || !info)return false;\n'
        '    if(!IOLockTryLock(g.lock)) {\n'
        '        info->detail_state=1;\n'
        '        return false;\n'
        '    }\n'
        '    const bool known=g.submit->surfaceFenceProgress(first_pa,mid_pa,last_pa,info);\n'
        '    info->detail_state=known?2u:3u;\n'
        '    IOLockUnlock(g.lock);\n'
        '    return known;\n'
        '}\n',
        'publish_cpp native_adreno_surface_fence')
    text = once(text,
        '    service->setName("NativeAdrenoGpu");\n'
        '    service->registerService();\n',
        '    {\n'
        '        uint32_t wantStatusPage=1;\n'
        '        PE_parse_boot_argn("gpu-status-page",&wantStatusPage,sizeof wantStatusPage);\n'
        '        if(wantStatusPage) {\n'
        '            IOBufferMemoryDescriptor *page=IOBufferMemoryDescriptor::inTaskWithOptions(\n'
        '                kernel_task,static_cast<IOOptionBits>(kIODirectionInOut)|static_cast<IOOptionBits>(kIOMemoryMapperNone),4096,4096);\n'
        '            if(page && page->prepare()==kIOReturnSuccess && page->getBytesNoCopy()) {\n'
        '                bzero(page->getBytesNoCopy(),4096);\n'
        '                gStatusPage=page;\n'
        '                gStatusLine=static_cast<NativeAdrenoSharedStatus *>(page->getBytesNoCopy());\n'
        '                gStatusLine->magic=NativeAdrenoStatusPageMagic;\n'
        '                gStatusLine->version=NativeAdrenoStatusPageVer;\n'
        '                gStatusPageEnabled=true;\n'
        '            } else if(page) {\n'
        '                page->release();\n'
        '            }\n'
        '        }\n'
        '        NativeAdrenoUserClient::setStatusPageEnabled(gStatusPageEnabled);\n'
        '        IOLockLock(g.lock);\n'
        '        publishSharedStatus();\n'
        '        IOLockUnlock(g.lock);\n'
        '    }\n'
        '    {\n'
        '        static constexpr uint32_t kQualcommVendorId=0x5143u;\n'
        '        const uint32_t deviceId=(info && info->chip_id)?info->chip_id:NativeAdrenoChipA830;\n'
        '        if(OSData *vd=OSData::withBytes(&kQualcommVendorId,sizeof(kQualcommVendorId))) {\n'
        '            service->setProperty("vendor-id",vd);vd->release();\n'
        '        }\n'
        '        if(OSData *dd=OSData::withBytes(&deviceId,sizeof(deviceId))) {\n'
        '            service->setProperty("device-id",dd);dd->release();\n'
        '        }\n'
        '    }\n'
        '    service->setName("NativeAdrenoGpu");\n'
        '    service->registerService();\n',
        'publish_cpp status page init + vendor-id/device-id')
    # W49-A5 / NativeAdreno PR #36 (cecd849): IOAccelSurface + IOSurfaceSendRight GL Drawable Broker (selectors 20/21/22)
    text = once(text,
        'enum : UInt32 {NativeAdrenoHandoffBase=0x7000,NativeAdrenoHandoffLast=0x7004,NativeAdrenoScanoutType=0x5343,\n'
        '               NativeAdrenoHandoffOpenType=0x4148};\n',
        'enum : UInt32 {NativeAdrenoHandoffBase=0x7000,NativeAdrenoHandoffLast=0x7004,NativeAdrenoScanoutType=0x5343,\n'
        '               NativeAdrenoHandoffOpenType=0x4148};\n' + '/* OpenGL-over-Metal (AppleMetalOpenGLRenderer) surface broker. IOAccelCreateSurface opens the accelerator with type 0\n * or 0x20 ((flags >> 9) & 0x20) and issues IOAccelSurface selectors (2, 6, 7, 8, 9, 10, 16, 17). NativeAdrenoMetalV2\n * NMV2GLDrawable opens type 0 on the same process and atomically registers both backing IOSurfaceSendRight Mach ports\n * via broker selector 21 (returning a monotonic generation token required by selector 22) so IOAccelSurfaceControl(0x14,\n * bufIdx) exports a fresh verified +1 send right via IOUserClient::copyPortNameForObjectInTask. */\nenum : UInt32 {\n    NativeAdrenoGlSurfaceOpenType0=0,\n    NativeAdrenoGlSurfaceOpenType2=0x20,\n    NativeAdrenoGlSelGetState=2,\n    NativeAdrenoGlSelSetShapeBacking=6,\n    NativeAdrenoGlSelSetIdMode=7,\n    NativeAdrenoGlSelSetScale=8,\n    NativeAdrenoGlSelSetShape=9,\n    NativeAdrenoGlSelFlush=10,\n    NativeAdrenoGlSelControl=16,\n    NativeAdrenoGlSelSetShapeBackingLen=17,\n    NativeAdrenoGlSelBrokerQuery=20,\n    NativeAdrenoGlSelBrokerRegPorts=21,\n    NativeAdrenoGlSelBrokerUnreg=22,\n    NativeAdrenoGlControlGetIOSurfacePort=0x14,\n};\n',
        'publish_cpp PR36 GL surface enums')
    text = once(text,
        'IOBufferMemoryDescriptor *gStatusPage=nullptr;\n',
        'IOBufferMemoryDescriptor *gStatusPage=nullptr;\n' + 'struct GlSurfaceEntry {\n    bool inUse;\n    task_t task;\n    uint32_t sid;\n    uint32_t width;\n    uint32_t height;\n    uint32_t flags;\n    uint64_t drawableMode;\n    uint32_t accelRefs;\n    bool drawableReg;\n    uint64_t regGen;\n    const void *brokerClient;\n    OSObject *bufObjs[2];\n};\nenum { kMaxGlSurfaces = 64, kMaxGlSurfacesPerTask = 16 };\nIOLock *gGlSurfaceLock=nullptr;\nuint64_t gGlSurfaceNextGen=1;\nGlSurfaceEntry gGlSurfaces[kMaxGlSurfaces]={};\nstatic GlSurfaceEntry *glFindEntryLocked(task_t task,uint32_t sid,bool create)\n{\n    GlSurfaceEntry *freeSlot=nullptr;\n    unsigned taskCount=0;\n    for(unsigned i=0;i<kMaxGlSurfaces;++i) {\n        GlSurfaceEntry &e=gGlSurfaces[i];\n        if(e.inUse) {\n            if(e.task==task) {\n                if(e.sid==sid)return &e;\n                ++taskCount;\n            }\n        } else if(!freeSlot) {\n            freeSlot=&e;\n        }\n    }\n    if(create && freeSlot && taskCount<kMaxGlSurfacesPerTask) {\n        memset(freeSlot,0,sizeof(*freeSlot));\n        freeSlot->inUse=true;\n        freeSlot->task=task;\n        freeSlot->sid=sid;\n        return freeSlot;\n    }\n    return nullptr;\n}\n',
        'publish_cpp PR36 GlSurfaceEntry table')
    text = once(text,
        '    bool handoffOnly_=false;\n'
        '    task_t handoffTask_=TASK_NULL;\n',
        '    bool handoffOnly_=false;\n'
        '    task_t handoffTask_=TASK_NULL;\n' + '    bool glSurfaceOnly_=false;\n    bool glBrokerUsed_=false;\n    bool glClosed_=false;\n    task_t owningTask_=nullptr;\n    uint32_t surfaceSid_=0;\n',
        'publish_cpp PR36 AGXDeviceUserClient GL fields')
    text = once(text,
        '    void setHandoffOnly(task_t task) {handoffOnly_=true;handoffTask_=task;task_reference(task);}\n',
        '    void setHandoffOnly(task_t task) {handoffOnly_=true;handoffTask_=task;task_reference(task);}\n' + '    void setGlSurfaceOnly(task_t task) {glSurfaceOnly_=true;owningTask_=task;}\n    void releaseGlSurfaceState();\n    IOReturn handleGlSurfaceMethod(uint32_t selector,IOExternalMethodArguments *arguments);\n',
        'publish_cpp PR36 setGlSurface')
    text = once(text,
        'IOReturn AGXDeviceUserClient::clientClose()\n'
        '{\n'
        '    if(handoffOnly_ && native_gop_handoff_close)native_gop_handoff_close(handoffTask_);\n',
        'IOReturn AGXDeviceUserClient::clientClose()\n'
        '{\n'
        '    if(handoffOnly_ && native_gop_handoff_close)native_gop_handoff_close(handoffTask_);\n' + '    if(glSurfaceOnly_)releaseGlSurfaceState();\n',
        'publish_cpp PR36 clientClose GL release')
    text = once(text,
        'void AGXDeviceUserClient::free()\n'
        '{\n'
        '    if(handoffOnly_ && native_gop_handoff_close)native_gop_handoff_close(handoffTask_);\n',
        'void AGXDeviceUserClient::free()\n'
        '{\n'
        '    if(handoffOnly_ && native_gop_handoff_close)native_gop_handoff_close(handoffTask_);\n' + '    if(glSurfaceOnly_)releaseGlSurfaceState();\n',
        'publish_cpp PR36 free GL release')
    text = once(text,
        'IOReturn AGXDeviceUserClient::clientMemoryForType(UInt32 type,IOOptionBits *options,IOMemoryDescriptor **memory)\n'
        '{\n'
        '    if(memory)*memory=nullptr;\n'
        '    EldenGpuCallLease lease(&eldenGate);if(!lease)return kIOReturnNotReady;\n',
        'IOReturn AGXDeviceUserClient::clientMemoryForType(UInt32 type,IOOptionBits *options,IOMemoryDescriptor **memory)\n'
        '{\n'
        '    if(memory)*memory=nullptr;\n'
        '    EldenGpuCallLease lease(&eldenGate);if(!lease)return kIOReturnNotReady;\n' + '    if(glSurfaceOnly_)return kIOReturnUnsupported;\n',
        'publish_cpp PR36 clientMemoryForType GL guard')
    text = once(text,
        'IOReturn AGXDeviceUserClient::externalMethod(uint32_t selector,IOExternalMethodArguments *arguments,\n'
        '    IOExternalMethodDispatch *,OSObject *target,void *reference)\n'
        '{\n'
        '    EldenGpuCallLease lease(&eldenGate);if(!lease)return kIOReturnNotReady;\n',
        'IOReturn AGXDeviceUserClient::externalMethod(uint32_t selector,IOExternalMethodArguments *arguments,\n'
        '    IOExternalMethodDispatch *,OSObject *target,void *reference)\n'
        '{\n'
        '    EldenGpuCallLease lease(&eldenGate);if(!lease)return kIOReturnNotReady;\n' + '    if(glSurfaceOnly_)return handleGlSurfaceMethod(selector,arguments);\n',
        'publish_cpp PR36 externalMethod GL dispatch')
    text = once(text,
        '    native_adreno_metal_diag.ext_status=uint32_t(result);\n'
        '    return result;\n'
        '}\n',
        '    native_adreno_metal_diag.ext_status=uint32_t(result);\n'
        '    return result;\n'
        '}\n' + 'void AGXDeviceUserClient::releaseGlSurfaceState()\n{\n    if(!gGlSurfaceLock || !owningTask_)return;\n    IOLockLock(gGlSurfaceLock);\n    glClosed_=true;\n    if(surfaceSid_) {\n        GlSurfaceEntry *e=glFindEntryLocked(owningTask_,surfaceSid_,false);\n        if(e) {\n            if(e->accelRefs>0)--e->accelRefs;\n            if(e->accelRefs==0 && !e->drawableReg)memset(e,0,sizeof(*e));\n        }\n        surfaceSid_=0;\n    }\n    const bool hadBroker=glBrokerUsed_;\n    glBrokerUsed_=false;\n    IOLockUnlock(gGlSurfaceLock);\n    if(!hadBroker)return;\n    for(;;) {\n        OSObject *toDrop[16];\n        unsigned dropCount=0;\n        bool more=false;\n        IOLockLock(gGlSurfaceLock);\n        for(unsigned i=0;i<kMaxGlSurfaces;++i) {\n            GlSurfaceEntry &e=gGlSurfaces[i];\n            if(!e.inUse || e.task!=owningTask_ || e.brokerClient!=this)continue;\n            if(dropCount+2>16) {more=true;break;}\n            for(unsigned b=0;b<2;++b) {\n                if(e.bufObjs[b])toDrop[dropCount++]=e.bufObjs[b];\n                e.bufObjs[b]=nullptr;\n            }\n            e.drawableReg=false;\n            e.regGen=0;\n            e.drawableMode=0;\n            e.brokerClient=nullptr;\n            if(e.accelRefs==0)memset(&e,0,sizeof(e));\n        }\n        IOLockUnlock(gGlSurfaceLock);\n        for(unsigned i=0;i<dropCount;++i)toDrop[i]->release();\n        if(!more)break;\n    }\n}\nIOReturn AGXDeviceUserClient::handleGlSurfaceMethod(uint32_t selector,IOExternalMethodArguments *arguments)\n{\n    if(!arguments || !gGlSurfaceLock)return kIOReturnNotReady;\n    if(!owningTask_ || current_task()!=owningTask_)return kIOReturnNotPrivileged;\n    switch(selector) {\n    case NativeAdrenoGlSelGetState:\n        if(arguments->scalarOutput && arguments->scalarOutputCount>=1) {\n            arguments->scalarOutput[0]=1; /* kIOAccelSurfaceStateIdleBit */\n            arguments->scalarOutputCount=1;\n        }\n        return kIOReturnSuccess;\n    case NativeAdrenoGlSelSetIdMode: {\n        if(!arguments->scalarInput || arguments->scalarInputCount<2)return kIOReturnBadArgument;\n        const uint32_t sid=uint32_t(arguments->scalarInput[0]);\n        const uint32_t flags=uint32_t(arguments->scalarInput[1]);\n        if(!sid)return kIOReturnBadArgument;\n        IOLockLock(gGlSurfaceLock);\n        if(glClosed_) {\n            IOLockUnlock(gGlSurfaceLock);\n            return kIOReturnNotOpen;\n        }\n        if(surfaceSid_==sid) {\n            GlSurfaceEntry *cur=glFindEntryLocked(owningTask_,sid,false);\n            if(cur)cur->flags=flags;\n            IOLockUnlock(gGlSurfaceLock);\n            return cur?kIOReturnSuccess:kIOReturnNotFound;\n        }\n        /* Find or allocate the new slot BEFORE releasing any prior sid so a full table never drops the old binding. */\n        GlSurfaceEntry *e=glFindEntryLocked(owningTask_,sid,true);\n        if(!e) {\n            IOLockUnlock(gGlSurfaceLock);\n            return kIOReturnNoResources;\n        }\n        if(surfaceSid_) {\n            GlSurfaceEntry *prev=glFindEntryLocked(owningTask_,surfaceSid_,false);\n            if(prev) {\n                if(prev->accelRefs>0)--prev->accelRefs;\n                if(prev->accelRefs==0 && !prev->drawableReg)memset(prev,0,sizeof(*prev));\n            }\n        }\n        ++e->accelRefs;\n        surfaceSid_=sid;\n        e->flags=flags;\n        IOLockUnlock(gGlSurfaceLock);\n        return kIOReturnSuccess;\n    }\n    case NativeAdrenoGlSelSetScale:\n    case NativeAdrenoGlSelFlush:\n        return kIOReturnSuccess;\n    case NativeAdrenoGlSelSetShapeBacking:\n    case NativeAdrenoGlSelSetShape:\n    case NativeAdrenoGlSelSetShapeBackingLen: {\n        int16_t bounds[4]={};\n        const bool haveBounds=(arguments->structureInput && arguments->structureInputSize>=12);\n        if(haveBounds)memcpy(bounds,static_cast<const uint8_t *>(arguments->structureInput)+4,sizeof(bounds));\n        IOLockLock(gGlSurfaceLock);\n        if(glClosed_) {\n            IOLockUnlock(gGlSurfaceLock);\n            return kIOReturnNotOpen;\n        }\n        const uint32_t sid=surfaceSid_;\n        if(!sid) {\n            IOLockUnlock(gGlSurfaceLock);\n            return kIOReturnNotReady;\n        }\n        if(haveBounds && bounds[2]>0 && bounds[3]>0) {\n            GlSurfaceEntry *e=glFindEntryLocked(owningTask_,sid,false);\n            if(e) {\n                e->width=uint32_t(bounds[2]);\n                e->height=uint32_t(bounds[3]);\n            }\n        }\n        IOLockUnlock(gGlSurfaceLock);\n        return kIOReturnSuccess;\n    }\n    case NativeAdrenoGlSelControl: {\n        if(!arguments->scalarInput || arguments->scalarInputCount<2)return kIOReturnBadArgument;\n        const uint32_t param=uint32_t(arguments->scalarInput[0]);\n        const uint32_t data=uint32_t(arguments->scalarInput[1]);\n        if(param!=NativeAdrenoGlControlGetIOSurfacePort) {\n            if(arguments->scalarOutput && arguments->scalarOutputCount>=1) {\n                arguments->scalarOutput[0]=0;\n                arguments->scalarOutputCount=1;\n            }\n            return kIOReturnSuccess;\n        }\n        if(!arguments->scalarOutput || arguments->scalarOutputCount<1 || data>=2)return kIOReturnBadArgument;\n        OSObject *obj=nullptr;\n        IOLockLock(gGlSurfaceLock);\n        const bool closed=glClosed_;\n        if(!closed && surfaceSid_) {\n            GlSurfaceEntry *e=glFindEntryLocked(owningTask_,surfaceSid_,false);\n            if(e && e->drawableReg && e->bufObjs[data]) {\n                obj=e->bufObjs[data];\n                obj->retain();\n            }\n        }\n        IOLockUnlock(gGlSurfaceLock);\n        if(closed)return kIOReturnNotOpen;\n        if(!obj)return kIOReturnNotFound;\n        mach_port_name_t outPort=0;\n        const IOReturn kr=IOUserClient::copyPortNameForObjectInTask(owningTask_,obj,&outPort);\n        obj->release();\n        if(kr!=kIOReturnSuccess || outPort==0)return kr?kr:kIOReturnError;\n        arguments->scalarOutput[0]=outPort;\n        arguments->scalarOutputCount=1;\n        return kIOReturnSuccess;\n    }\n    case NativeAdrenoGlSelBrokerQuery: {\n        if(!arguments->scalarInput || arguments->scalarInputCount<1 ||\n           !arguments->scalarOutput || arguments->scalarOutputCount<4)return kIOReturnBadArgument;\n        const uint32_t sid=uint32_t(arguments->scalarInput[0]);\n        IOLockLock(gGlSurfaceLock);\n        if(glClosed_) {\n            IOLockUnlock(gGlSurfaceLock);\n            return kIOReturnNotOpen;\n        }\n        GlSurfaceEntry *e=sid?glFindEntryLocked(owningTask_,sid,false):nullptr;\n        if(e) {\n            arguments->scalarOutput[0]=1;\n            arguments->scalarOutput[1]=e->width;\n            arguments->scalarOutput[2]=e->height;\n            arguments->scalarOutput[3]=e->drawableMode?e->drawableMode:e->flags;\n        } else {\n            arguments->scalarOutput[0]=0;\n            arguments->scalarOutput[1]=0;\n            arguments->scalarOutput[2]=0;\n            arguments->scalarOutput[3]=0;\n        }\n        IOLockUnlock(gGlSurfaceLock);\n        arguments->scalarOutputCount=4;\n        return kIOReturnSuccess;\n    }\n    case NativeAdrenoGlSelBrokerRegPorts: {\n        if(!arguments->scalarInput || arguments->scalarInputCount<4 ||\n           !arguments->scalarOutput || arguments->scalarOutputCount<1)return kIOReturnBadArgument;\n        const uint32_t sid=uint32_t(arguments->scalarInput[0]);\n        const mach_port_name_t port0=mach_port_name_t(arguments->scalarInput[1]);\n        const mach_port_name_t port1=mach_port_name_t(arguments->scalarInput[2]);\n        const uint64_t drawableMode=arguments->scalarInput[3];\n        if(!sid || !port0 || !port1)return kIOReturnBadArgument;\n        OSObject *obj0=nullptr;\n        OSObject *obj1=nullptr;\n        const IOReturn kr0=IOUserClient::copyObjectForPortNameInTask(owningTask_,port0,&obj0);\n        const IOReturn kr1=IOUserClient::copyObjectForPortNameInTask(owningTask_,port1,&obj1);\n        if(kr0!=kIOReturnSuccess || kr1!=kIOReturnSuccess ||\n           !obj0 || !obj1 ||\n           !obj0->metaCast("IOSurfaceSendRight") || !obj1->metaCast("IOSurfaceSendRight")) {\n            if(obj0)obj0->release();\n            if(obj1)obj1->release();\n            return kIOReturnBadArgument;\n        }\n        OSObject *oldObjs[2]={nullptr,nullptr};\n        uint64_t outGen=0;\n        IOReturn st=kIOReturnSuccess;\n        IOLockLock(gGlSurfaceLock);\n        if(glClosed_) {\n            st=kIOReturnNotOpen;\n        } else {\n            GlSurfaceEntry *e=glFindEntryLocked(owningTask_,sid,true);\n            if(!e) {\n                st=kIOReturnNoResources;\n            } else {\n                oldObjs[0]=e->bufObjs[0];\n                oldObjs[1]=e->bufObjs[1];\n                e->bufObjs[0]=obj0;\n                e->bufObjs[1]=obj1;\n                e->drawableReg=true;\n                e->brokerClient=this;\n                e->drawableMode=drawableMode;\n                outGen=gGlSurfaceNextGen++;\n                if(gGlSurfaceNextGen==0)gGlSurfaceNextGen=1;\n                e->regGen=outGen;\n                glBrokerUsed_=true;\n            }\n        }\n        IOLockUnlock(gGlSurfaceLock);\n        if(st!=kIOReturnSuccess) {\n            obj0->release();\n            obj1->release();\n            return st;\n        }\n        for(unsigned i=0;i<2;++i)if(oldObjs[i])oldObjs[i]->release();\n        arguments->scalarOutput[0]=outGen;\n        arguments->scalarOutputCount=1;\n        return kIOReturnSuccess;\n    }\n    case NativeAdrenoGlSelBrokerUnreg: {\n        if(!arguments->scalarInput || arguments->scalarInputCount<2)return kIOReturnBadArgument;\n        const uint32_t sid=uint32_t(arguments->scalarInput[0]);\n        const uint64_t gen=arguments->scalarInput[1];\n        if(!sid || !gen)return kIOReturnBadArgument;\n        OSObject *drop[2]={nullptr,nullptr};\n        IOLockLock(gGlSurfaceLock);\n        GlSurfaceEntry *e=glFindEntryLocked(owningTask_,sid,false);\n        if(e && e->drawableReg && e->regGen==gen) {\n            drop[0]=e->bufObjs[0];drop[1]=e->bufObjs[1];\n            e->bufObjs[0]=nullptr;e->bufObjs[1]=nullptr;\n            e->drawableReg=false;\n            e->regGen=0;\n            e->drawableMode=0;\n            e->brokerClient=nullptr;\n            if(e->accelRefs==0)memset(e,0,sizeof(*e));\n        }\n        IOLockUnlock(gGlSurfaceLock);\n        for(unsigned i=0;i<2;++i)if(drop[i])drop[i]->release();\n        return kIOReturnSuccess;\n    }\n    default:\n        return kIOReturnUnsupported;\n    }\n}\n',
        'publish_cpp PR36 handleGlSurfaceMethod body')
    text = once(text,
        '    if(type==NativeAdrenoHandoffOpenType) {\n',
        '    if(owningTask!=kernel_task && (type==NativeAdrenoGlSurfaceOpenType0 || type==NativeAdrenoGlSurfaceOpenType2)) {\n        if(macf || resolver!=uint32_t(kIOReturnSuccess)) {\n            connection->setProperty("NativeSandboxGrant",kOSBooleanTrue);\n            native_adreno_metal_diag.grants=native_adreno_metal_diag.grants+1;\n        }\n        connection->setGlSurfaceOnly(owningTask);\n        *handler=connection;\n        return kIOReturnSuccess;\n    }\n' + '    if(type==NativeAdrenoHandoffOpenType) {\n',
        'publish_cpp PR36 newUserClient GL open types 0/0x20')
    text = once(text,
        '            core->setStatsSlot(row);\n',
        '            core->setStatsSlot(row);\n'
        '            core->setRenderServer(server);\n',
        'publish_cpp setRenderServer (PR #37 Fix A)')
    text = once(text,
        '    g.lock=IOLockAlloc();\n'
        '    NativeAdrenoGpuPublished *service=new NativeAdrenoGpuPublished;\n'
        '    if(!g.lock || !service || !service->init() || !service->attach(IOService::getPlatform())) {\n',
        '    g.lock=IOLockAlloc();\n'
        '    gGlSurfaceLock=IOLockAlloc();\n'
        '    NativeAdrenoGpuPublished *service=new NativeAdrenoGpuPublished;\n'
        '    if(!g.lock || !gGlSurfaceLock || !service || !service->init() || !service->attach(IOService::getPlatform())) {\n',
        'publish_cpp PR36 gGlSurfaceLock init')
    return text


def client_cpp(text):
    text = once(text,
        '#include <IOKit/IOReturn.h>\n'
        '#include <string.h>\n',
        '#include <IOKit/IOReturn.h>\n'
        '#if defined(KERNEL) || defined(NATIVE_ADRENO_HOST_TEST)\n'
        '#include <IOKit/IOLib.h>\n'
        '#else\n'
        '#include <stdlib.h>\n'
        '#endif\n'
        '#include <string.h>\n',
        'client_cpp allocator header')
    text = once(text,
        '    NativeAdrenoAbiSubmit request{};\n'
        '    request.buffer_count=(uint32_t)count;\n'
        '    request.queue=queue;\n'
        '    request.wait_fence=wait_fence;\n'
        '    request.wait_timeout_ns=wait_timeout_ns;\n'
        '    for(size_t i=0;i<count;++i)request.buffers[i]=buffers[i];\n'
        '    NativeAdrenoAbiSubmitReply reply{};\n'
        '    const IOReturn status=transport_.call(transport_.cookie,NativeAdrenoMethodSubmit,\n'
        '        &request,sizeof(request),&reply,sizeof(reply));\n'
        '    if(!status)*fence=reply.fence;\n'
        '    return status;\n',
        '#if defined(KERNEL) || defined(NATIVE_ADRENO_HOST_TEST)\n'
        '    NativeAdrenoAbiSubmit *request=static_cast<NativeAdrenoAbiSubmit *>(IOMallocZero(sizeof(*request)));\n'
        '#else\n'
        '    NativeAdrenoAbiSubmit *request=static_cast<NativeAdrenoAbiSubmit *>(calloc(1,sizeof(*request)));\n'
        '#endif\n'
        '    if(!request)return kIOReturnNoMemory;\n'
        '    request->buffer_count=(uint32_t)count;\n'
        '    request->queue=queue;\n'
        '    request->wait_fence=wait_fence;\n'
        '    request->wait_timeout_ns=wait_timeout_ns;\n'
        '    for(size_t i=0;i<count;++i)request->buffers[i]=buffers[i];\n'
        '    NativeAdrenoAbiSubmitReply reply{};\n'
        '    const IOReturn status=transport_.call(transport_.cookie,NativeAdrenoMethodSubmit,\n'
        '        request,sizeof(*request),&reply,sizeof(reply));\n'
        '#if defined(KERNEL) || defined(NATIVE_ADRENO_HOST_TEST)\n'
        '    IOFree(request,sizeof(*request));\n'
        '#else\n'
        '    free(request);\n'
        '#endif\n'
        '    if(!status)*fence=reply.fence;\n'
        '    return status;\n',
        'client_cpp submit heap request')
    return text


def hwinit_cpp(text):
    text = once(text,
        'IOReturn NativeAdrenoA830HwInit::restoreList(uint8_t *out,size_t capacity,size_t *written)\n'
        '{\n'
        '    constexpr size_t ni=sizeof(NativeAdrenoA830Ifpc)/sizeof(uint32_t);\n'
        '    constexpr size_t np=sizeof(NativeAdrenoA830Pwrup)/sizeof(uint32_t);\n'
        '    uint32_t ifpc[ni],preempt[np],dynamic[28*7*3];unsigned count=0;\n'
        '    if(!aperture(0))return kIOReturnIOError;\n'
        '    for(size_t i=0;i<ni;++i)if(!read(NativeAdrenoA830Ifpc[i],&ifpc[i]))return kIOReturnIOError;\n'
        '    for(size_t i=0;i<np;++i)if(!read(NativeAdrenoA830Pwrup[i],&preempt[i]))return kIOReturnIOError;\n'
        '    for(unsigned pipe=1;pipe<8;++pipe) {\n'
        '        if(!aperture(pipe))return kIOReturnIOError;\n'
        '        for(const auto &row:NativeAdrenoA830Dynamic)if(row[2]&(1u<<pipe)) {\n'
        '            dynamic[count*3]=pipe<<12;dynamic[count*3+1]=row[0];\n'
        '            if(!read(row[0],&dynamic[count*3+2]))return kIOReturnIOError;\n'
        '            ++count;\n'
        '        }\n'
        '    }\n'
        '    if(!aperture(0))return kIOReturnIOError;\n'
        '    const NativeAdrenoPwrupCounts counts={ni,np,count};\n'
        '    return NativeAdrenoPwrupList::pack(counts,NativeAdrenoA830Ifpc,ifpc,NativeAdrenoA830Pwrup,preempt,\n'
        '        dynamic,out,capacity,written);\n'
        '}\n',
        'IOReturn NativeAdrenoA830HwInit::restoreList(uint8_t *out,size_t capacity,size_t *written)\n'
        '{\n'
        '    if(!out || !written)return kIOReturnBadArgument;\n'
        '    *written=0;\n'
        '    constexpr size_t ni=sizeof(NativeAdrenoA830Ifpc)/sizeof(uint32_t);\n'
        '    constexpr size_t np=sizeof(NativeAdrenoA830Pwrup)/sizeof(uint32_t);\n'
        '    uint32_t count=0;\n'
        '    for(unsigned pipe=1;pipe<8;++pipe)\n'
        '        for(const auto &row:NativeAdrenoA830Dynamic)if(row[2]&(1u<<pipe))++count;\n'
        '    if(ni>0xff || np>0xff || count>0xffff)return kIOReturnBadArgument;\n'
        '    const NativeAdrenoPwrupCounts counts={static_cast<uint32_t>(ni),static_cast<uint32_t>(np),count};\n'
        '    const size_t needed=NativeAdrenoPwrupList::requiredBytes(counts);\n'
        '    if(capacity<needed)return kIOReturnNoResources;\n'
        '    uint32_t *hdr=reinterpret_cast<uint32_t *>(out);\n'
        '    hdr[0]=0;hdr[1]=0;hdr[2]=0;hdr[3]=0;\n'
        '    uint32_t *cursor=hdr+4;\n'
        '    auto clearOut=[&]() {for(size_t i=0;i<needed;++i)out[i]=0;};\n'
        '    if(!aperture(0)) {clearOut();return kIOReturnIOError;}\n'
        '    for(size_t i=0;i<ni;++i) {\n'
        '        uint32_t val=0;\n'
        '        if(!read(NativeAdrenoA830Ifpc[i],&val)) {clearOut();return kIOReturnIOError;}\n'
        '        *cursor++=NativeAdrenoA830Ifpc[i];*cursor++=val;\n'
        '    }\n'
        '    for(size_t i=0;i<np;++i) {\n'
        '        uint32_t val=0;\n'
        '        if(!read(NativeAdrenoA830Pwrup[i],&val)) {clearOut();return kIOReturnIOError;}\n'
        '        *cursor++=NativeAdrenoA830Pwrup[i];*cursor++=val;\n'
        '    }\n'
        '    for(unsigned pipe=1;pipe<8;++pipe) {\n'
        '        if(!aperture(pipe)) {clearOut();return kIOReturnIOError;}\n'
        '        for(const auto &row:NativeAdrenoA830Dynamic)if(row[2]&(1u<<pipe)) {\n'
        '            uint32_t val=0;\n'
        '            if(!read(row[0],&val)) {clearOut();return kIOReturnIOError;}\n'
        '            *cursor++=pipe<<12;*cursor++=row[0];*cursor++=val;\n'
        '        }\n'
        '    }\n'
        '    if(!aperture(0)) {clearOut();return kIOReturnIOError;}\n'
        '    out[12]=static_cast<uint8_t>(counts.ifpc);\n'
        '    out[13]=static_cast<uint8_t>(counts.preemption);\n'
        '    out[14]=static_cast<uint8_t>(counts.dynamic&0xff);\n'
        '    out[15]=static_cast<uint8_t>((counts.dynamic>>8)&0xff);\n'
        '    *written=needed;\n'
        '    return kIOReturnSuccess;\n'
        '}\n',
        'hwinit_cpp restoreList direct pack')
    return text


def derive(file, raw):
    text = raw.decode('utf-8').replace('\r\n', '\n')
    if file == 'NativeAdrenoABI.h':
        text = abi_h(text)
    elif file == 'NativeAdrenoMemory.h':
        text = memory_h(text)
    elif file == 'NativeAdrenoMemory.cpp':
        text = memory_cpp(text)
    elif file == 'NativeAdrenoCpu.cpp':
        text = cpu_cpp(text)
    elif file == 'NativeAdrenoVm.h':
        text = vm_h(text)
    elif file == 'NativeAdrenoVm.cpp':
        text = vm_cpp(text)
    elif file == 'NativeAdrenoSubmit.h':
        text = submit_h(text)
    elif file == 'NativeAdrenoSubmit.cpp':
        text = submit_cpp(text)
    elif file == 'NativeAdrenoUserClient.h':
        text = userclient_h(text)
    elif file == 'NativeAdrenoUserClient.cpp':
        text = userclient_cpp(text)
    elif file == 'NativeAdrenoPublish.cpp':
        text = publish_cpp(text)
    elif file == 'NativeAdrenoClient.cpp':
        text = client_cpp(text)
    elif file == 'NativeAdrenoA830HwInit.cpp':
        text = hwinit_cpp(text)
    else:
        raise ValueError('no ABI parity derivation for ' + file)
    return text.encode('utf-8')
