#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S28 + elden-appregd H26 + bench-s25),
and AVB-sign [H26b]-110g (Goal 4 Smoking-Gun Closure: W51-S28 Unaligned Rotated IOSurface
Shadow BO + #0 Boot Lock Screen Auto-Wake) in WSL Ubuntu-22.04.

Net Deltas stacked cleanly on top of silicon-verified [H26]-110g:
  1. Userspace Metal — CiscoMac W51-S28 (CDHash=bf6236602f4578f379fd5eae8e64619e41c47f70):
     - Unifies rotated IOSurface creation (`reqRot != 0 && !bindBiPlanarYCbCr`) for BOTH
       64B-aligned (`!p0NeedsShadow`) AND unaligned-pitch (`p0NeedsShadow`) surfaces!
       Fixes the exact H26 silicon smoking gun:
         `W51S27-ROT unaligned_shadow r=3 log=476x760 phys=760x476 bpr=3040`
         -> `backboardd submit rc=-3 prepare_inprocess failed: Emit(BoundsOverflow)`
       which caused landscape App Switcher black wallpaper, 90-deg portrait frame flashes,
       and landscape top-bar/widget glitches (#2/#3/#4).
     - Records `p0ShadowRoot` read/write accesses before A2D read-sync and write-flush, and
       guards CPU-direct `_iosurfaceShadowRoot` layout paths when `_iosRotation != 0u`.
     - Preserves all W51-S27 fixes (`supportsExtendedXR10Formats=NO`, YCbCr swizzle `{Z,X,Y,ONE}`,
       canonical rotated view tracking, `ChronoCore` 1x single-sample, `NM_AIR_MAX_BRANCHSTACK=64`).
  2. Kernel libNativeLegacyDisplay.late.a — EldenHidGlue.o (0-UBSAN, 0 FP/SIMD, mod_init=0):
     - Adds one-shot `btnBootAutoWakeTick()` (`ELDEN_HID boot-auto-wake gen=7 rc=0`, kill-switch
       `elden-boot-wake=0`, 0 B default boot-args): detects SpringBoard's immediate post-boot
       sleep (`state=4 -> state=7` before any user button input), settles 240 ms, and invokes
       `elden_hid_request_wake_only(offState)` once so Lock Screen stays lit cleanly (#0).
"""
import gzip, hashlib, json, os, pathlib, plistlib, re, shutil, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6, CLEAN_BT_BASE, BASE_NATIVE,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26b-110g')
H26_WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26-110g')
H26_OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h26-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h26b-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S28_BIN = OUT / 'w51s28/NativeAdrenoMetalV2'
W51S28_CR = OUT / 'w51s28/CodeResources'
W51S28_SUMMARY = OUT / 'w51s28/summary.json'
H26_IMG = H26_OUT / 'boot-signed-h26-110g-120hz-pen.img'
H26_BENCH_IMG = H26_OUT / 'boot-signed-h26-110g-120hz-pixreg-bench.img'
H26_MANIFEST = json.loads((H26_OUT / 'manifest-h26-110g.json').read_text('utf-8'))

OLD_METAL_CDHASH = bytes.fromhex(H26_MANIFEST['metal_cdhash'])
NEW_METAL_CDHASH = bytes.fromhex(json.loads(W51S28_SUMMARY.read_text('utf-8'))['cdhash'])
assert len(OLD_METAL_CDHASH) == 20 and len(NEW_METAL_CDHASH) == 20 and OLD_METAL_CDHASH != NEW_METAL_CDHASH

for req in (W51S28_BIN, W51S28_CR, H26_IMG, H26_BENCH_IMG, H26_WORK / 'libNativeLegacyDisplay.late.a'):
    assert req.is_file(), f'Missing required input: {req}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"


def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]


# ---------------------------------------------------------------------------
# 1. Rebuild EldenHidGlue.o (H26b #0 boot-auto-wake) -> libNativeLegacyDisplay.late.a
# ---------------------------------------------------------------------------
ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr

hg_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/EldenHidGlue.cpp'))
hg_src = AGY_WT / 'scripts/driver-patches/EldenHidGlue.cpp'
hg_cmd = strip_ubsan(list(nres[str(hg_idx)]['command']))
if '-ivfsoverlay' in hg_cmd:
    vi = hg_cmd.index('-ivfsoverlay') + 1
    ov = json.loads(pathlib.Path(hg_cmd[vi]).read_text('utf-8'))
    ov['fallthrough'] = True
    ov_p = WORK / 'EldenHidGlue.overlay.json'
    ov_p.write_text(json.dumps(ov), encoding='utf-8')
    hg_cmd[vi] = str(ov_p)
old_src = next(x for x in hg_cmd if x.endswith('/EldenHidGlue.cpp'))
hg_cmd[hg_cmd.index(old_src)] = str(hg_src)
new_hg_obj = WORK / 'EldenHidGlue.o'
hg_cmd[hg_cmd.index('-o') + 1] = str(new_hg_obj)
ins = hg_cmd.index('-cc1') + 1
hg_cmd = hg_cmd[:ins] + [
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
    '-fwarn-stack-size=512',
] + hg_cmd[ins:]
disp_cwd = CLEAN_BT_BASE / 'units/working/EldenDisplayGlue'
if not disp_cwd.exists():
    disp_cwd = WORK
run(hg_cmd, 'hid-glue-compile-h26b', WORK, cwd=disp_cwd, env=env)
assert mod_init_size(new_hg_obj) == 0, f'Unexpected mod_init in EldenHidGlue.o: {mod_init_size(new_hg_obj)}'
assert_zero_fp_simd_obj(new_hg_obj, 'EldenHidGlue.o')
hg_bytes = new_hg_obj.read_bytes()
for tok in (b'ELDEN_HID boot-auto-wake', b'elden-boot-wake', b'ELDEN_HID virtual-power'):
    assert tok in hg_bytes, f'Missing token in EldenHidGlue.o: {tok}'
hg_log = (WORK / 'hid-glue-compile-h26b.log').read_text('utf-8', errors='replace')
for line in hg_log.splitlines():
    if 'stack frame size' in line and 'rpcTouchWorker' not in line:
        raise AssertionError(f'Unexpected stack frame warning in EldenHidGlue.o: {line}')
print(f'[PASS] EldenHidGlue.o rebuilt (H26b boot-auto-wake, 0-UBSAN, 0 FP/SIMD, mod_init=0, {new_hg_obj.stat().st_size} B)', flush=True)

disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H26_WORK / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(new_hg_obj)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] libNativeLegacyDisplay.late.a updated with H26b EldenHidGlue.o', flush=True)

# ---------------------------------------------------------------------------
# 2. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
lc = json.loads((H26_WORK / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swapped_disp = False
for a in lc:
    if skip_next:
        skip_next = False
        continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]
        skip_next = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}')
        swapped_disp = True
    else:
        new_lc.append(a)
assert swapped_disp, 'libNativeLegacyDisplay.late.a not found in H26 link_cmd.json'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h26b-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in (
    'ELDEN_GPU_IOCOHER pass=1',
    'elden-gpu-dcvs-coldwake',
    'late-attach KEV_DL_IF_ATTACHED',
    'locationd-state-fix',
    'elden-ufs-readv',
    '.elden_ls_reseed_h26',
    'ELDEN_APPREGD_LAUNCH',
    'elden-touch-landscape-edge',
    'ELDEN_HID boot-auto-wake',
    'elden-boot-wake',
):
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
run(pre, 'prelink-h26b-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h26b-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 3. Repack NGPUADD2 & TrustCache from H26 (swap W51-S27 -> W51-S28) & AVB-sign
# ---------------------------------------------------------------------------
def extract_h26_fat(img_path: pathlib.Path):
    raw = img_path.read_bytes()
    ks = struct.unpack_from('<I', raw, 8)[0]
    decomp = gzip.decompress(raw[4096:4096 + ks])
    fat_off = decomp.find(b'ELDENRAM   ') - 43
    return raw, decomp, fat_off, Fat(decomp[fat_off:])


h26_raw, decomp_prod, fat_off, fat_prod = extract_h26_fat(H26_IMG)
_, _, _, fat_bench = extract_h26_fat(H26_BENCH_IMG)

adt_b = fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.adt')
w51s28_bytes = W51S28_BIN.read_bytes()
w51s28_cr_bytes = W51S28_CR.read_bytes()


def swap_metal_in_gpuaddon(gpu_b: bytes) -> bytes:
    assert gpu_b[:8] == b'NGPUADD2'
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s28_bytes, 9); rs = len(w51s28_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s28_cr_bytes, 9); rs = len(w51s28_cr_bytes); replaced_cr = True
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)


def swap_metal_in_tc(tc_b: bytes) -> bytes:
    assert tc_b.count(OLD_METAL_CDHASH) == 1
    out_tc = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    assert NEW_METAL_CDHASH in out_tc and OLD_METAL_CDHASH not in out_tc
    return out_tc


gpu_prod = swap_metal_in_gpuaddon(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'))
tc_prod = swap_metal_in_tc(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))
gpu_bench = swap_metal_in_gpuaddon(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'))
tc_bench = swap_metal_in_tc(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'))

shim_b = decomp_prod[:128]
uefi_b = decomp_prod[128:fat_off]
loader_p = INPUTS / 'boot-assets/EldenPayloadLoader.efi'
verify_loader(loader_p)
loader_b = loader_p.read_bytes()
data_b = DATA_110G.read_bytes()
orig_toml = fat_prod.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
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
    hdr = bytearray(h26_raw[:4096])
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
    'wave': 'H26b-110g',
    'metal_bundle': 'W51-S28',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'launchd_cdhash': H26_MANIFEST['launchd_cdhash'],
    'appregd_cdhash': H26_MANIFEST['appregd_cdhash'],
    'bench_cdhash': H26_MANIFEST['bench_cdhash'],
    'images': [
        make_img('boot-signed-h26b-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h26b-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h26b-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h26b-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H26b-110g build, 30/30 prelink, NGPUADD2/TrustCache repack & AVB signing complete!', flush=True)
