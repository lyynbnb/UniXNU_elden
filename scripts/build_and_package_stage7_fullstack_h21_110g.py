#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S22 + elden-appregd + boot-arg-gated elden-gpu-bench)
+ StaticTrustCache (25 mods), and AVB-sign [H21]-110g (120Hz pen, 165Hz full, and 120Hz bench) in WSL Ubuntu-22.04.

Integrates ALL H20 + Weekly Harvest (2026-12-17) Gems:
  1. GopFramebuffer-official PR #16 (33e1ccb): NativeLegacyDisplay retirementEnabled() + finishTransfer()
     anti-wedge fix (clears transferred & re-kicks queue if retireSwap fails when retirement enabled).
  2. RamBlock PR #7 (31f8c6a): NativeRamBlock::start() publishes 4 MiB transfer limits
     (kIOMaximumBlockCount/ByteCount/SegmentCount Read/Write) to IOBlockStorageDriver (removes 128 KiB split cap).
  3. NativeMetal PR #74/#75 (W51-S22, CDHash=8c986ed45843a483e4fcef1cac6138e9fb9e69d3):
     - Fixed-priority PRI 48R non-decaying _rtSubmitExecutor for client app queues (NM_V2_GCD_SUBMIT=1 opt-out)
     - CB-reused NMV2BindlessRefStorage _cbBlRefs[2] + lazy _parallelBlRefs (removes 5 std::vector per-draw stack allocs)
  4. elden-gpu-bench (CDHash=bc3719716208066268d6a7ac6dbd5a531f588568):
     - Strictly inert (exits 0 immediately) unless boot-arg `elden-gpu-bench=1` is set!
     - Exact Metal workload twin of Android Vulkan Adreno 830 baseline (FP32/FP16 FMA, 64 MiB Copy,
       65536 Particles, 1080p GGX PBR + fBm, Submit+Fence Latency).
"""
import gzip, hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
SCRATCH = pathlib.Path('/mnt/c/Users/Cisco He/.gemini/antigravity/brain/271dab9e-f899-4113-aba8-7c4f8c7ad143/scratch')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6,
    CLEAN_BT_BASE, BASE_NATIVE, MACRO_PREFIX_FLAGS, patch_vfs_overlay,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h21-110g')
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H20 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h20-110g')
S15D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-wave51s15d')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h21-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S22_BIN = OUT / 'NativeAdrenoMetalV2_w51s22'
W51S22_CR = OUT / 'CodeResources_w51s22'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'
BENCH_BIN = OUT / 'elden-gpu-bench'
BENCH_PLIST = SCRATCH / 'org.unixnu.elden.gpu-bench.plist'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('8c986ed45843a483e4fcef1cac6138e9fb9e69d3')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')
BENCH_CDHASH = bytes.fromhex('bc3719716208066268d6a7ac6dbd5a531f588568')

for p in (W51S22_BIN, W51S22_CR, APPREGD_BIN, APPREGD_PLIST, BENCH_BIN, BENCH_PLIST):
    assert p.is_file(), f'Missing artifact: {p}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"

def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]

ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_cwd = CLEAN_BT_BASE / 'native/build/project/records/cpu-guard-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'

# ---------------------------------------------------------------------------
# 1. Rebuild NativeLegacyDisplay.late.o (GopFramebuffer PR #16 33e1ccb + 0-UBSAN + 0 FP/SIMD)
# ---------------------------------------------------------------------------
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
dcmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
dov = json.loads((H18C / 'disp-compile-h18c.overlay.json').read_text('utf-8'))
wt_disp = AGY_WT / 'profiles/v104-display-cache/sources/NativeLegacyDisplay.cpp'
wt_abi = AGY_WT / 'profiles/v91/native-build/extra/c03770f68027/OriginalLegacyFramebufferABI.h'
assert 'bool retirementEnabled(bool force) const' in wt_disp.read_text('utf-8')
assert 'kIOTimeOptionsWithLeeway,vsyncNext,0' in wt_disp.read_text('utf-8')
patch_vfs_overlay(dov, {'NativeLegacyDisplay.cpp': str(wt_disp), 'OriginalLegacyFramebufferABI.h': str(wt_abi)})
dov_p = WORK / 'disp-h21.overlay.json'
dov_p.write_text(json.dumps(dov), encoding='utf-8')
dcmd[dcmd.index('-ivfsoverlay') + 1] = str(dov_p)
raw_disp = WORK / 'NativeLegacyDisplay.raw.o'
dcmd[dcmd.index('-o') + 1] = str(raw_disp)
ins_d = dcmd.index('-cc1') + 1
dcmd = dcmd[:ins_d] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(AGY_WT / 'profiles/v91/native-build/extra/c03770f68027'),
    '-I', str(AGY_WT / 'profiles/v104-display-cache/sources'),
    '-I', str(AGY_WT / 'profiles/v95-fbwc-pairs/sources'),
    '-I', str(AGY_WT / 'drivers/EldenDisplay'),
    '-I', str(AGY_WT / 'drivers/EldenFramebuffer'),
    '-I', str(AGY_WT / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/units-failed-mdarwin2/working/EldenDisplayGlue',
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + dcmd[ins_d:]
run(dcmd, 'disp-compile-h21', WORK, cwd=WORK, env=env)
assert_zero_fp_simd_obj(raw_disp, 'NativeLegacyDisplay.raw.o')
late_disp = WORK / 'NativeLegacyDisplay.late.o'
shutil.copy2(raw_disp, late_disp)
subprocess.run([
    str(LLVM_BIN / 'llvm-objcopy'),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp',
    str(late_disp),
], check=True)
assert mod_init_size(late_disp) == 0
disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H20 / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(late_disp)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] libNativeLegacyDisplay.late.a rebuilt (GopFramebuffer PR #16 33e1ccb + 0-UBSAN + 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 2. Rebuild NativeRamBlock.o -> libRamBlock.a (RamBlock PR #7 31f8c6a 4 MiB transfer limits)
# ---------------------------------------------------------------------------
ram_src_dir = WORK / 'ram_src'
shutil.copytree(S15D / 'ram_src', ram_src_dir)
ram_cpp = ram_src_dir / 'NativeRamBlock.cpp'
rt = ram_cpp.read_text('utf-8')

limit_anchor = '  bool solid=elden_storage_solid_state(this);\n  IOLog("ELDEN_STORAGE medium=ram solid=%u bytes=%llu\\n",solid?1u:0u,logical);\n  online = true;'
limit_patch = (
    '  bool solid=elden_storage_solid_state(this);\n'
    '  // H21 (RamBlock PR #7 31f8c6a): publish 4 MiB transfer limits to IOBlockStorageDriver\n'
    '  // so 110 GiB Data volume requests are not split into 128 KiB pieces.\n'
    '  static constexpr uint64_t kMaxTransferBytes = 4ull << 20;\n'
    '  static const struct { const char *key; uint64_t value; } kLimits[] = {\n'
    '    {"IOMaximumBlockCountRead", kMaxTransferBytes / 512}, {"IOMaximumBlockCountWrite", kMaxTransferBytes / 512},\n'
    '    {"IOMaximumByteCountRead", kMaxTransferBytes}, {"IOMaximumByteCountWrite", kMaxTransferBytes},\n'
    '    {"IOMaximumSegmentCountRead", kMaxTransferBytes / 4096}, {"IOMaximumSegmentCountWrite", kMaxTransferBytes / 4096},\n'
    '  };\n'
    '  for (const auto &limit : kLimits) {\n'
    '    if (OSNumber *number = OSNumber::withNumber(limit.value, 64)) { setProperty(limit.key, number); number->release(); }\n'
    '  }\n'
    '  IOLog("ELDEN_STORAGE medium=ram solid=%u max_xfer=%llu bytes=%llu\\n",solid?1u:0u,(unsigned long long)kMaxTransferBytes,logical);\n'
    '  online = true;'
)
assert rt.count(limit_anchor) == 1, f'RamBlock anchor count={rt.count(limit_anchor)}'
rt = rt.replace(limit_anchor, limit_patch, 1)
ram_cpp.write_text(rt, encoding='utf-8', newline='\n')

ram_job = nres['543']
ram_ov = json.loads((S15D / 'NativeRamBlock.overlay.json').read_text('utf-8'))
for item in ram_ov['roots']:
    if item['name'].endswith('/NativeRamBlock.cpp'):
        item['external-contents'] = str(ram_cpp)
    elif item['name'].endswith('/PersistOverlay.h'):
        item['external-contents'] = str(ram_src_dir / 'PersistOverlay.h')
ram_ov_p = WORK / 'NativeRamBlock.overlay.json'
ram_ov_p.write_text(json.dumps(ram_ov, indent=2) + '\n', encoding='utf-8')

new_ram_obj = WORK / 'NativeRamBlock.o'
ram_cmd = strip_ubsan(list(ram_job['command']))
ram_cmd[ram_cmd.index('-ivfsoverlay') + 1] = str(ram_ov_p)
ram_cmd[ram_cmd.index('-o') + 1] = str(new_ram_obj)
ins_ram = ram_cmd.index('-cc1') + 1
ram_cmd = ram_cmd[:ins_ram] + [
    *MACRO_PREFIX_FLAGS,
    '-D', 'ELDEN_DATA_STORE=1',
    '-I', str(AGY_WT / 'drivers/EldenStorageMedium'),
    '-I', str(AGY_WT / 'drivers/EldenPersistentData'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + ram_cmd[ins_ram:]
run(ram_cmd, 'ramblock-compile-h21', WORK, cwd=disp_cwd, env=env)
assert_zero_fp_simd_obj(new_ram_obj, 'NativeRamBlock.o')
assert mod_init_size(new_ram_obj) == mod_init_size(S15D / 'NativeRamBlock.o')
ram_raw = new_ram_obj.read_bytes()
assert b'IOMaximumByteCountRead' in ram_raw and b'max_xfer=' in ram_raw and b'Apple Fabric' in ram_raw
ram_ar_dir = WORK / 'ram_ar'
ram_ar_dir.mkdir()
shutil.copy2(new_ram_obj, ram_ar_dir / 'NativeRamBlock.o')
ram_ar = ram_ar_dir / 'libRamBlock.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(ram_ar), 'NativeRamBlock.o'], 'ram-ar-h21', WORK, cwd=ram_ar_dir)
print(f'[PASS] libRamBlock.a rebuilt (4 MiB transfer limits + 0-UBSAN + 0 FP/SIMD, {new_ram_obj.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 3. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
fl_p = WORK / 'link.filelist'
shutil.copy2(H20 / 'link.filelist', fl_p)
lc = json.loads((H20 / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swapped_disp = swapped_ram = False
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}'); swapped_disp = True
    elif 'libRamBlock.a' in a:
        new_lc.append(f'-Wl,-force_load,{ram_ar}'); swapped_ram = True
    else:
        new_lc.append(a)
assert swapped_disp and swapped_ram
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h21-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
assert 'ELDEN_PM quiesce timed out after 2s' in nm_strings
assert 'ELDEN_STORAGE medium=ram solid=%u max_xfer=%llu bytes=%llu' in nm_strings
assert 'IOMaximumByteCountRead' in nm_strings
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
run(pre, 'prelink-h21-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h21-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 4. Repack NGPUADD2 (W51-S22 + elden-appregd + boot-arg-gated elden-gpu-bench)
#    and StaticTrustCache (25 modules)
# ---------------------------------------------------------------------------
h18d_img = (H18D / 'boot-signed-h18d-fix-120hz-pen.img').read_bytes()
ks = struct.unpack_from('<I', h18d_img, 8)[0]
decomp = gzip.decompress(h18d_img[4096:4096 + ks])
fat_off = decomp.find(b'ELDENRAM   ') - 43
fat_r = Fat(decomp[fat_off:])
adt_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.adt')
tc_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
gpu_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon')

def build_gpuaddon(include_bench: bool):
    assert gpu_b[:8] == b'NGPUADD2'
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    assert zero == 0 and total == len(gpu_b)
    off = 24
    entries = []
    w51s22_bytes = W51S22_BIN.read_bytes()
    w51s22_cr_bytes = W51S22_CR.read_bytes()
    appregd_bytes = APPREGD_BIN.read_bytes()
    appregd_plist_bytes = APPREGD_PLIST.read_bytes()
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off)
        off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8')
        off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]
        off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s22_bytes, 9); rs = len(w51s22_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s22_cr_bytes, 9); rs = len(w51s22_cr_bytes); replaced_cr = True
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
    entries.append(('bin/elden-appregd', 0o755, len(appregd_bytes), zlib.compress(appregd_bytes, 9)))
    entries.append(('daemons/org.unixnu.elden.appregd.plist', 0o644, len(appregd_plist_bytes), zlib.compress(appregd_plist_bytes, 9)))
    if include_bench:
        bench_bytes = BENCH_BIN.read_bytes()
        bench_plist_bytes = BENCH_PLIST.read_bytes()
        entries.append(('bin/elden-gpu-bench', 0o755, len(bench_bytes), zlib.compress(bench_bytes, 9)))
        entries.append(('daemons/org.unixnu.elden.gpu-bench.plist', 0o644, len(bench_plist_bytes), zlib.compress(bench_plist_bytes, 9)))
    entries.sort(key=lambda x: x[0])
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body), len(entries)

def build_trustcache(include_bench: bool):
    assert tc_b.count(OLD_METAL_CDHASH) == 1
    tc_replaced = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
    moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
    mods = [tc_replaced[o:(moffs[i + 1] if i + 1 < mcnt else len(tc_replaced))] for i, o in enumerate(moffs)]
    tail_mod = mods[-1]
    assert len(tail_mod) == 48 and struct.unpack_from('<I', tail_mod, 0)[0] == 2 and struct.unpack_from('<I', tail_mod, 20)[0] == 1
    appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
    mods.append(struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_mod[44:48])
    if include_bench:
        bench_uuid = hashlib.sha256(b'org.unixnu.elden.gpu-bench:' + BENCH_CDHASH).digest()[:16]
        mods.append(struct.pack('<I16sI', 2, bench_uuid, 1) + BENCH_CDHASH + tail_mod[44:48])
    new_mcnt = len(mods)
    hdr_sz = ((4 + 4 * new_mcnt) + 15) & ~15
    cur_off = hdr_sz
    tc_hdr = bytearray(hdr_sz)
    struct.pack_into('<I', tc_hdr, 0, new_mcnt)
    for i, m in enumerate(mods):
        struct.pack_into('<I', tc_hdr, 4 + 4 * i, cur_off)
        cur_off += len(m)
    tc_new = bytes(tc_hdr) + b''.join(mods)
    assert NEW_METAL_CDHASH in tc_new and APPREGD_CDHASH in tc_new
    if include_bench:
        assert BENCH_CDHASH in tc_new
    return tc_new, new_mcnt

gpu_prod, cnt_prod = build_gpuaddon(False)
tc_prod, mc_prod = build_trustcache(False)
gpu_bench, cnt_bench = build_gpuaddon(True)
tc_bench, mc_bench = build_trustcache(True)
print(f'[PASS] NGPUADD2 + TrustCache ready: prod=({cnt_prod} files, {mc_prod} mods) bench=({cnt_bench} files, {mc_bench} mods)', flush=True)

# ---------------------------------------------------------------------------
# 5. Package & AVB-sign 3 images:
#    - boot-signed-h21-110g-120hz-pen.img (clean production daily driver)
#    - boot-signed-h21-110g-165hz-full.img (clean production 165Hz)
#    - boot-signed-h21-110g-120hz-bench.img (unattended GPU benchmark image with elden-gpu-bench=1)
# ---------------------------------------------------------------------------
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
    assert args_len <= 1023 and 'elden-audio=0' in new_args, f'bad args len={args_len}'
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
    print(f'[PASS] {name} session={sess} sha256={chk.sha256} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)

make_img('boot-signed-h21-110g-120hz-pen.img', old_args, tc_prod, gpu_prod)
make_img('boot-signed-h21-110g-165hz-full.img', old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165', 1), tc_prod, gpu_prod)
make_img('boot-signed-h21-110g-120hz-bench.img', old_args + ' elden-gpu-bench=1', tc_bench, gpu_bench)
