#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S26 + elden-appregd + bench-s25),
and AVB-sign [H25]-110g (Goal 3 Wave A+ & Wave B+ Community Unmerged Gems) in WSL Ubuntu-22.04.

Net Deltas stacked cleanly on top of [H24]-110g r2 (main @ f3ecfff):
  1. Wave A+ — CiscoMac W51-S26 (CDHash=3c3e395ff0d64e6fee990f64367f8130c49fa95c):
     - FoXLinne 04ad3d3: flat iOS/iPadOS /System/Library/Frameworks/CoreImage.framework/Headers first
     - Allenwdk bff85b2d: nir_opt_large_constants(nir, glsl_get_vec4_size_align_bytes, 32) before nir_opt_copy_prop_vars
     - FoXLinne e907ca74: _prepareTier2ForShader: pre-init Tier-2 indirect texture heaps + rc-checked bindless bind
     - FoXLinne f9f22527 + 68a1d622: CoreImage stitched destination argument (18/29) + NMV2Function bindings API
     - FoXLinne f3cfc3ec: upgrade newLibraryWithURL: schemeless absolute path via url.path
     - Allenwdk e6776b40: prune_unwritten_device_buffer_access() + disjoint slab subrange tracking in nm_v2_batch_has_write_to
     - FoXLinne 6c3758dd: describe_failed_operation() + nm_pm4_a740_last_error_detail() in pm4-a740 emitter
     (Step 0 confirmed already in W51-S25b: Allenwdk 88bbbe42 GL [-1,1] Z-clip & f385ebe0 Tier-2 default ON.)
  2. Wave B+ — libEldenPcie.a (EldenWifiNet17.late.o, 0-UBSAN, 0 FP/SIMD):
     - UniXNU-caihong 9d3d6d3 (v117): post KEV_DL_IF_ATTACHED via sheng_kev_post() after publish_registry("en0")
       in elden_wifi_net_start() so late WCN7850 bringup/recovery re-binds airportd to en0 cleanly.
     - Preserves H24 PR #14 multi-UPL smmu_DmaMemory.o (kIOMapUnique | kIOMapPrefault).
  3. Wave B+ — libEldenGpu.a (EldenGpuRuntime.o, 0-UBSAN, 0 FP/SIMD):
     - UniXNU-caihong b8519d5 (v421-v423) compliant cold-wake DCVS trigger (elden-gpu-dcvs-coldwake=1 default,
       0 disables): when waking from idle (cur <= 2) with interactive submits >= 2, lift directly to OPP 6
       (reason=5) to eliminate Frame-1 window-zoom/app-launch lag while strictly preserving 100% thermal safety
       and 400 ms idle drop to OPP 1 + IFPC (ZERO thermal bypass!).
     - Preserves H24 PR #38 NativeAdrenoVm.o + L727 / 2us WaitFence NativeAdrenoPublish.o + H22 IO-Coherency.
"""
import gzip, hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    run, CLANG, LLVM_AR, LLVM_BIN, LLVM_NM, PRELINK_TOOL, ORIG_KC, STAGE6,
    CLEAN_BT_BASE, BASE_NATIVE, MACRO_PREFIX_FLAGS,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h25-110g')
H16S = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h16-super')
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H22 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h22-110g')
H24 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h24-110g')
W37 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave37s1-human-feedback')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h25-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S26_BIN = OUT / 'NativeAdrenoMetalV2_w51s26'
W51S26_CR = OUT / 'CodeResources_w51s26'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'
BENCH_BIN = OUT / 'elden-gpu-bench-s25'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('3c3e395ff0d64e6fee990f64367f8130c49fa95c')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')
BENCH_CDHASH = bytes.fromhex('1cc118e1b030bd52af26cb42bca703c04f759c15')

for p in (W51S26_BIN, W51S26_CR, APPREGD_BIN, APPREGD_PLIST, BENCH_BIN):
    assert p.is_file(), f'Missing artifact: {p}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"

def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]

def rep_once(txt: str, old: str, new: str, lbl: str) -> str:
    cnt = txt.count(old)
    assert cnt == 1, f'{lbl}: expected 1 match, got {cnt}'
    return txt.replace(old, new, 1)

ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
gpu_iokit_cwd = BASE_NATIVE / 'build/project/records/cpu-full-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'

# ---------------------------------------------------------------------------
# 1. Wave B+ — libEldenGpu.a: EldenGpuRuntime.o (compliant cold-wake DCVS boost, 0 thermal bypass!)
# ---------------------------------------------------------------------------
gpu_rt_src = (H22 / 'EldenGpuRuntime.cpp').read_text('utf-8')
assert 'thermal_bypass' not in gpu_rt_src.lower()
gpu_rt_src = rep_once(
    gpu_rt_src,
    """    } else if(submits>0u) {
        if(want<actMin) {want=actMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}""",
    """    } else if(submits>0u) {
        /* H25 (UniXNU-caihong b8519d5 compliant cold-wake trigger, ZERO thermal bypass):
         * when waking from idle (cur<=2) with an interactive UI burst (submits>=2), lift directly
         * to OPP 6 (reason=5) so Frame-1 window-zoom/app-launch animations never stall at idle OPP 1. */
        static int32_t sColdWakeEn=-1;
        if(__atomic_load_n(&sColdWakeEn,__ATOMIC_RELAXED)<0) {
            uint32_t v=1u;(void)PE_parse_boot_argn("elden-gpu-dcvs-coldwake",&v,sizeof(v));
            __atomic_store_n(&sColdWakeEn,v?1:0,__ATOMIC_RELAXED);
        }
        const uint32_t coldWakeOpp=(topOpp>=6u)?6u:topOpp;
        if(__atomic_load_n(&sColdWakeEn,__ATOMIC_RELAXED)!=0 && cur<=2u && submits>=2u && want<coldWakeOpp) {
            want=coldWakeOpp;reason=5u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);
        } else if(want<actMin) {want=actMin;reason=2u;__atomic_store_n(&dcvsDownStreak,0u,__ATOMIC_RELEASE);}""",
    'EldenGpuRuntime.cpp b8519d5 compliant cold-wake DCVS boost',
)
gpu_rt_cpp = WORK / 'EldenGpuRuntime.cpp'
gpu_rt_cpp.write_text(gpu_rt_src, encoding='utf-8')

gcmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
gov = json.loads((H16S / 'gpu-runtime-compile-h16s.overlay.json').read_text('utf-8'))
for r in gov['roots']:
    if r['name'].endswith('/NativeLegacyDisplay.cpp') or r['external-contents'].endswith('/EldenGpuRuntime.cpp'):
        r['external-contents'] = str(gpu_rt_cpp)
gov_p = WORK / 'gpu-rt-h25.overlay.json'
gov_p.write_text(json.dumps(gov), encoding='utf-8')
gpu_rt_obj = WORK / 'EldenGpuRuntime.o'
gcmd[gcmd.index('-ivfsoverlay') + 1] = str(gov_p)
gcmd[gcmd.index('-o') + 1] = str(gpu_rt_obj)
for i in range(len(gcmd) - 1, -1, -1):
    if gcmd[i].endswith('.cpp'):
        gcmd[i] = str(gpu_rt_cpp)
        break
ins_g = gcmd.index('-cc1') + 1
gcmd = gcmd[:ins_g] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(H24 / 'gpu_hdrs'),
    '-I', str(W37 / 'kernel/gpu_src'),
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/smmu',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/soc',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/soc/kits/Sm8750Platform',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/gpu',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/pm4',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/firmware',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_fw',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/metal',
    '-I', str(AGY_WT / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'drivers/EldenGpu/upstream'),
    '-I', str(AGY_WT / 'soc/sm8750/include'),
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + gcmd[ins_g:]
run(gcmd, 'gpu-rt-compile-h25', WORK, cwd=gpu_iokit_cwd, env=env)
assert_zero_fp_simd_obj(gpu_rt_obj, 'EldenGpuRuntime.o')
assert mod_init_size(gpu_rt_obj) == mod_init_size(H24 / 'gpu_ar/EldenGpuRuntime.o')
assert b'elden-gpu-dcvs-coldwake' in gpu_rt_obj.read_bytes()

gpu_ar_dir = WORK / 'gpu_ar'
gpu_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H24 / 'gpu_ar/libEldenGpu.a')], 'gpu-extract-h25', WORK, cwd=gpu_ar_dir)
shutil.copy2(gpu_rt_obj, gpu_ar_dir / 'EldenGpuRuntime.o')
gpu_members = sorted(p.name for p in gpu_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_gpu_ar = gpu_ar_dir / 'libEldenGpu.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_gpu_ar), *gpu_members], 'gpu-ar-h25', WORK, cwd=gpu_ar_dir)
print(f'[PASS] Wave B+ libEldenGpu.a rebuilt (b8519d5 compliant cold-wake DCVS + H24 PR#38/L727/2us + H22 IO-Coherency, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 2. Wave B+ — libEldenPcie.a: EldenWifiNet17.late.o (UniXNU-caihong 9d3d6d3 KEV_DL_IF_ATTACHED late airportd attach)
# ---------------------------------------------------------------------------
wifi_dir = WORK / 'wifi_net17'
wifi_dir.mkdir()
net17_src = (H18C / 'wifi_net17/EldenWifiNet17.cpp').read_text('utf-8')
net17_src = rep_once(
    net17_src,
    """  publish_registry("en0");
  log(6,"wifi-net: en0 attached; original factory identity supplied; capabilities 0x%x",ifnet_capabilities_enabled(ifp));""",
    """  publish_registry("en0");
  /* H25 (UniXNU-caihong 9d3d6d3 v117): post KEV_DL_IF_ATTACHED so airportd re-binds en0
   * cleanly even if WCN7850 bringup or recovery completes after initial airportd startup. */
  {
    struct { struct net_event_data data; } ap; memset(&ap, 0, sizeof ap);
    ap.data.if_family = IFNET_FAMILY_ETHERNET; ap.data.if_unit = 0;
    snprintf(ap.data.if_name, sizeof ap.data.if_name, "en");
    struct kev_msg amsg; memset(&amsg, 0, sizeof amsg);
    amsg.vendor_code = KEV_VENDOR_APPLE; amsg.kev_class = KEV_NETWORK_CLASS;
    amsg.kev_subclass = KEV_DL_SUBCLASS; amsg.event_code = KEV_DL_IF_ATTACHED;
    amsg.dv[0].data_length = sizeof ap; amsg.dv[0].data_ptr = &ap;
    const int krc = sheng_kev_post(&amsg);
    log(6, "wifi-net: en0 late-attach KEV_DL_IF_ATTACHED posted rc=%d", krc);
  }
  log(6,"wifi-net: en0 attached; original factory identity supplied; capabilities 0x%x",ifnet_capabilities_enabled(ifp));""",
    'EldenWifiNet17.cpp caihong 9d3d6d3 KEV_DL_IF_ATTACHED late airportd attach',
)
net17_cpp = wifi_dir / 'EldenWifiNet17.cpp'
net17_cpp.write_text(net17_src, encoding='utf-8')

wcn_row = json.loads((CLEAN_BT_BASE / 'units/result.json').read_text('utf-8'))['units']['WcnPowerNative']
wcmd = strip_ubsan(list(wcn_row['command']))
wov = json.loads((H18C / 'wifi_net17/net17.overlay.json').read_text('utf-8'))
for r in wov['roots']:
    if r['name'].endswith('/WcnPowerNative.cpp') or r['external-contents'].endswith('/EldenWifiNet17.cpp'):
        r['external-contents'] = str(net17_cpp)
wov_p = wifi_dir / 'net17.overlay.json'
wov_p.write_text(json.dumps(wov), encoding='utf-8')
raw_net17 = wifi_dir / 'EldenWifiNet17.o'
wcmd[wcmd.index('-ivfsoverlay') + 1] = str(wov_p)
wcmd[wcmd.index('-main-file-name') + 1] = 'EldenWifiNet17.cpp'
wcmd[wcmd.index('-o') + 1] = str(raw_net17)
ins_w = wcmd.index('-cc1') + 1
wcmd = wcmd[:ins_w] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + wcmd[ins_w:]
run(wcmd, 'wifi-net17-compile-h25', wifi_dir, cwd=CLEAN_BT_BASE / 'units/working/WcnPowerNative', env=env)
listed = subprocess.check_output([str(LLVM_NM), str(raw_net17)], text=True)
inits = re.findall(r'\b[ts] (__GLOBAL__sub_I_[^\s]+)$', listed, re.M)
assert len(inits) == 1, f'Expected 1 init, got {inits}'
late_net17 = wifi_dir / 'EldenWifiNet17.late.o'
run([
    str(LLVM_BIN / 'llvm-objcopy'),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=' + inits[0],
    '--redefine-sym=' + inits[0] + '=_elden_wifi_net_static_init',
    str(raw_net17), str(late_net17),
], 'wifi-net17-late-h25', wifi_dir)
assert mod_init_size(late_net17) == 0
assert_zero_fp_simd_obj(late_net17, 'EldenWifiNet17.late.o')
assert b'late-attach KEV_DL_IF_ATTACHED' in late_net17.read_bytes()

pcie_ar_dir = WORK / 'pcie_ar'
pcie_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H24 / 'pcie_ar/libEldenPcie.a')], 'pcie-extract-h25', WORK, cwd=pcie_ar_dir)
shutil.copy2(late_net17, pcie_ar_dir / 'EldenWifiNet17.late.o')
pcie_members = sorted(p.name for p in pcie_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_pcie_ar = pcie_ar_dir / 'libEldenPcie.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_pcie_ar), *pcie_members], 'pcie-ar-h25', WORK, cwd=pcie_ar_dir)
print(f'[PASS] Wave B+ libEldenPcie.a rebuilt (caihong 9d3d6d3 KEV_DL_IF_ATTACHED + H24 PR#14 DmaMemory, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 3. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
shutil.copy2(H24 / 'link.filelist', WORK / 'link.filelist')
lc = json.loads((H24 / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'gpu': False, 'pcie': False}
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif 'libEldenGpu.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_gpu_ar}'); swaps['gpu'] = True
    elif 'libEldenPcie.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_pcie_ar}'); swaps['pcie'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h25-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in ('ELDEN_GPU_IOCOHER pass=1', 'elden-gpu-dcvs-coldwake', 'late-attach KEV_DL_IF_ATTACHED', 'locationd-state-fix', 'elden-ufs-readv'):
    assert tok in nm_strings, f'Missing string in native.macho: {tok}'
print(f'[PASS] native.macho relinked & verified ({native_macho.stat().st_size} B, mod_init=824)', flush=True)

k_macho = WORK / 'kernel.macho'
k_json = WORK / 'kernel.json'
orig_meta = json.loads((STAGE6 / 'kernel.json').read_text('utf-8'))
pplan = json.loads((AGY_WT / 'profiles/v91/image-build/plan.json').read_text('utf-8'))['prelink']
pre = [
    sys.executable, str(PRELINK_TOOL / 'emit_prelink.py'),
    '--kernel', str(native_macho),
    '--prelinked', str(ORIG_KC),
    '--slide=' + str(orig_meta['slide']),
    '--output', str(k_macho),
]
for n in pplan['roots']:
    pre += ['--root', n]
for n in pplan['early-security-initializers' if 'early-security-initializers' in pplan else 'early_security_initializers']:
    pre += ['--early-security-init', n]
run(pre, 'prelink-h25-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h25-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 4. Repack NGPUADD2 & TrustCache (W51-S26 + elden-appregd + bench-s25) & AVB-sign
# ---------------------------------------------------------------------------
h18d_img = (H18D / 'boot-signed-h18d-fix-120hz-pen.img').read_bytes()
ks = struct.unpack_from('<I', h18d_img, 8)[0]
decomp = gzip.decompress(h18d_img[4096:4096 + ks])
fat_off = decomp.find(b'ELDENRAM   ') - 43
fat_r = Fat(decomp[fat_off:])
adt_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.adt')
tc_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
gpu_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon')

def build_gpuaddon(bench_mode: bool):
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    w51s26_bytes = W51S26_BIN.read_bytes()
    w51s26_cr_bytes = W51S26_CR.read_bytes()
    appregd_bytes = APPREGD_BIN.read_bytes()
    appregd_plist_bytes = APPREGD_PLIST.read_bytes()
    bench_bytes = BENCH_BIN.read_bytes()
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s26_bytes, 9); rs = len(w51s26_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s26_cr_bytes, 9); rs = len(w51s26_cr_bytes); replaced_cr = True
        elif bench_mode and rel == 'bin/adrenoprobed':
            packed = zlib.compress(bench_bytes, 9); rs = len(bench_bytes)
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
    entries.append(('bin/elden-appregd', 0o755, len(appregd_bytes), zlib.compress(appregd_bytes, 9)))
    entries.append(('daemons/org.unixnu.elden.appregd.plist', 0o644, len(appregd_plist_bytes), zlib.compress(appregd_plist_bytes, 9)))
    entries.sort(key=lambda x: x[0])
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)

def build_trustcache(bench_mode: bool):
    tc_replaced = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    assert NEW_METAL_CDHASH in tc_replaced
    mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
    moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
    mods = [tc_replaced[o:(moffs[i + 1] if i + 1 < mcnt else len(tc_replaced))] for i, o in enumerate(moffs)]
    tail_mod = mods[-1]
    appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
    mods.append(struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_mod[44:48])
    if bench_mode:
        bench_uuid = hashlib.sha256(b'org.elden.gpu-bench-s25:' + BENCH_CDHASH).digest()[:16]
        mods.append(struct.pack('<I16sI', 2, bench_uuid, 1) + BENCH_CDHASH + tail_mod[44:48])
    new_mcnt = len(mods)
    hdr_sz = ((4 + 4 * new_mcnt) + 15) & ~15
    cur_off = hdr_sz
    tc_hdr = bytearray(hdr_sz)
    struct.pack_into('<I', tc_hdr, 0, new_mcnt)
    for i, m in enumerate(mods):
        struct.pack_into('<I', tc_hdr, 4 + 4 * i, cur_off)
        cur_off += len(m)
    return bytes(tc_hdr) + b''.join(mods)

gpu_prod, tc_prod = build_gpuaddon(False), build_trustcache(False)
gpu_bench, tc_bench = build_gpuaddon(True), build_trustcache(True)

shim_b = decomp[:128]
uefi_b = decomp[128:fat_off]
loader_p = INPUTS / 'boot-assets/EldenPayloadLoader.efi'
verify_loader(loader_p)
loader_b = loader_p.read_bytes()
data_b = DATA_110G.read_bytes()
orig_toml = fat_r.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
old_sess = re.findall(r'elden-debug-session=([0-9a-f]{16})', orig_toml)[0]
base_tpl = orig_toml.replace(old_sess, '@SESSION@')
old_args = re.search(r'^args\s*=\s*"([^"]+)"', base_tpl, re.M).group(1)

stock_boot = INPUTS / 'signing/stock-boot.img'
avbtool = [sys.executable, str(INPUTS / 'signing/avbtool.py')]
avb_key = INPUTS / 'signing/signing-key.pem'
stock_meta = avb_metadata(stock_boot)
prop_args = []
for pk, pv in stock_meta['props'].items():
    prop_args += ['--prop', f'{pk}:{pv}']

def make_img(name, new_args, tc_blob, gpu_blob):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args
    tpl = base_tpl.replace(f'args = "{old_args}"', f'args = "{new_args}"', 1)
    ident = (
        ek_b + tpl.encode() + adt_b
        + hashlib.sha256(tc_blob).digest() + hashlib.sha256(gpu_blob).digest()
        + hashlib.sha256(shim_b).digest() + hashlib.sha256(data_b).digest()
    )
    sess = hashlib.sha256(ident).hexdigest()[:16]
    menu = tpl.replace('@SESSION@', sess)
    fat_img = build_fat16_84m({
        'EFI/BOOT/BOOTAA64.EFI': loader_b,
        'EFI/UniXNU/unixnu.toml': menu.encode('utf-8'),
        'EFI/UniXNU/Payloads/kernel.macho': ek_b,
        'EFI/UniXNU/Payloads/data.packed': data_b,
        'EFI/UniXNU/Payloads/kernel.macho.trustcache': tc_blob,
        'EFI/UniXNU/Payloads/kernel.macho.adt': adt_b,
        'EFI/UniXNU/Payloads/kernel.macho.gpuaddon': gpu_blob,
    })
    fr = fat16_free_bytes(fat_img)
    free_b = fr[0] if isinstance(fr, tuple) else fr
    assert free_b > 1048576
    payload = gzip.compress(shim_b + uefi_b + fat_img, compresslevel=6, mtime=0)
    hdr = bytearray(h18d_img[:4096])
    struct.pack_into('<I', hdr, 8, len(payload))
    kpad = (len(payload) + 4095) & ~4095
    out_p = OUT / name
    out_p.write_bytes(bytes(hdr) + payload + bytes(kpad - len(payload)))
    subprocess.run(
        avbtool + [
            'add_hash_footer', '--image', str(out_p),
            '--partition_size', '100663296',
            '--partition_name', 'boot', '--algorithm', 'SHA256_RSA4096',
            '--key', str(avb_key),
            '--rollback_index', '1738713600',
            '--rollback_index_location', '0',
            '--salt', stock_meta['hashes']['boot'][1].hex(),
        ] + prop_args,
        check=True,
    )
    chk = check_image(out_p, 'boot_a')
    assert dict(chk.props) == stock_meta['props']
    sha = chk.sha256
    print(f'[PASS] {name} session={sess} sha256={sha} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'fat_free_bytes': free_b}

args_120 = old_args
args_165 = old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
args_bench = old_args + ' elden-gpu-bench=1'

manifest = {
    'wave': 'H25-110g',
    'metal_bundle': 'W51-S26',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'bench_cdhash': BENCH_CDHASH.hex(),
    'images': [
        make_img('boot-signed-h25-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h25-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h25-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h25-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
