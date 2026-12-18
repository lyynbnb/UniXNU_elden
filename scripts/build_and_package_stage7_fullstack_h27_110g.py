#!/usr/bin/env python3
"""Repack NGPUADD2 & TrustCache (W51-S29 + elden-gpu-bench-s29) and AVB-sign
[H27]-110g (Goal 4 Grand Finale: Fresh Research Harvest + Screen-ON Bench +
4x Opt-In Toggle Silicon A/B) on top of silicon-verified [H26b]-110g kernel.

Net Deltas stacked cleanly on top of silicon-verified [H26b]-110g:
  1. Userspace Metal — CiscoMac W51-S29 (CDHash=b0346034ed310576e267656bcd753dd4e78db3e4):
     - NativeMetal PR #76 (`c546e5d`): WFI deduplication (`last_pkt_was_wfi_`) in
       `IbWriter` & `sysmem_3d.cpp` (eliminates redundant back-to-back `CP_WAIT_FOR_IDLE`).
     - NativeMetal PR #78 (`4e2c112`):
       * SYSMEM MRT dirty mask (`sysmem_mrt_dirty_mask_`, opt-out
         `NATIVE_METAL_DISABLE_MRT_SKIP=1`): skips zeroing clean inactive MRT slots
         (saves up to 63 reg writes / 126 dwords per 1-MRT UI pass).
       * Unified 1-WFI dirty-gated `emit_a740_fb_fetch_barrier()` with
         `((is_a750() || is_a830()) && clean_uche)` split guard.
       * `emitter.cpp` in-pass `NM_CMD_BARRIER` budget `32 -> 80` + GMEM mask reset.
     - Snapdragon-Hackintosh PR #20 (`f22a67c` + `7a26f74`):
       * Ordered adjacent IOSurface writes (`_surfaceWriterSeq`/`_surfaceWriterFence`)
         and fence-ordered scheduled callbacks (`_runScheduledDrainerOnQueue:afterFence:`)
         with direct-wait serialization guard.
     - Preserves 100% of W51-S28/W51-S27 fixes (unified aligned + unaligned-pitch rotated
       IOSurface shadow BO, `supportsExtendedXR10Formats=NO`, YCbCr `{Z,X,Y,ONE}`,
       `ChronoCore` 1x single-sample, `NM_AIR_MAX_BRANCHSTACK=64`).
  2. Test-Image-Only Benchmark — CiscoMac `elden-gpu-bench-s29`
     (CDHash=5364f907f86293e7360c80f825fdc2aa6291625d):
     - Shortens post-boot wait `20s -> 10s` so full 21/21 PIXREG + 6-metric GPU bench
       + UFS seq bench executes while Display is ON (`state=8 level=750`).
     - Adds single-boot `posix_spawn` `--ab-child` A/B sweep for all 4 non-GMEM opt-in
       toggles (`G1-03a` `NM_A830_LDG_A=1`, `G1-03b` `NM_A830_MUTABLE_UBWC=1`,
       `G1-03d` `NM_V2_BIG_SLAB_ARENA=1`, `G1-03e` `NM_V2_RING0_ISOLATION=1`).
     - Production images (`120hz-pen`, `165hz-full`) ship WITHOUT bench binary or boot-arg.
  3. Kernel: Reuses silicon-verified [H26b]-110g `kernel.macho` verbatim (Prelink 30/30,
     mod_init=824 B, 0 FP/SIMD, 0-UBSAN, #0 boot-auto-wake, elden-appregd, Frame-1 OPP 8
     DCVS, fast WMI scan + KEV_DL_IF_ATTACHED, elden-audio=0).
"""
import gzip, hashlib, json, pathlib, re, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

H26B_OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h26b-110g')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h27-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S29_BIN = OUT / 'w51s29/NativeAdrenoMetalV2'
W51S29_CR = OUT / 'w51s29/CodeResources'
W51S29_SUMMARY = OUT / 'w51s29/summary.json'
BENCH_S29_BIN = OUT / 'w51s29/elden-gpu-bench-s29'
BENCH_S29_SUMMARY = OUT / 'w51s29/bench_summary.json'

H26B_IMG = H26B_OUT / 'boot-signed-h26b-110g-120hz-pen.img'
H26B_BENCH_IMG = H26B_OUT / 'boot-signed-h26b-110g-120hz-pixreg-bench.img'
H26B_MANIFEST = json.loads((H26B_OUT / 'manifest-h26b-110g.json').read_text('utf-8'))

OLD_METAL_CDHASH = bytes.fromhex(H26B_MANIFEST['metal_cdhash'])
NEW_METAL_CDHASH = bytes.fromhex(json.loads(W51S29_SUMMARY.read_text('utf-8'))['cdhash'])
OLD_BENCH_CDHASH = bytes.fromhex(H26B_MANIFEST['bench_cdhash'])
NEW_BENCH_CDHASH = bytes.fromhex(json.loads(BENCH_S29_SUMMARY.read_text('utf-8'))['cdhash'])

assert len(OLD_METAL_CDHASH) == 20 and len(NEW_METAL_CDHASH) == 20 and OLD_METAL_CDHASH != NEW_METAL_CDHASH
assert len(OLD_BENCH_CDHASH) == 20 and len(NEW_BENCH_CDHASH) == 20 and OLD_BENCH_CDHASH != NEW_BENCH_CDHASH

for req in (W51S29_BIN, W51S29_CR, BENCH_S29_BIN, H26B_IMG, H26B_BENCH_IMG, DATA_110G):
    assert req.is_file(), f'Missing required input: {req}'


def extract_fat(img_path: pathlib.Path):
    raw = img_path.read_bytes()
    ks = struct.unpack_from('<I', raw, 8)[0]
    decomp = gzip.decompress(raw[4096:4096 + ks])
    fat_off = decomp.find(b'ELDENRAM   ') - 43
    return raw, decomp, fat_off, Fat(decomp[fat_off:])


h26b_raw, decomp_prod, fat_off, fat_prod = extract_fat(H26B_IMG)
_, _, _, fat_bench = extract_fat(H26B_BENCH_IMG)

ek_b = fat_prod.read('EFI/UniXNU/Payloads/kernel.macho')
adt_b = fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.adt')
w51s29_bytes = W51S29_BIN.read_bytes()
w51s29_cr_bytes = W51S29_CR.read_bytes()
bench_s29_bytes = BENCH_S29_BIN.read_bytes()


def swap_in_gpuaddon(gpu_b: bytes, swap_bench: bool) -> bytes:
    assert gpu_b[:8] == b'NGPUADD2'
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    replaced_bin = replaced_cr = replaced_bench = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s29_bytes, 9); rs = len(w51s29_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s29_cr_bytes, 9); rs = len(w51s29_cr_bytes); replaced_cr = True
        elif swap_bench and rel == 'bin/adrenoprobed':
            packed = zlib.compress(bench_s29_bytes, 9); rs = len(bench_s29_bytes); replaced_bench = True
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
    assert (not swap_bench) or replaced_bench
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)


def swap_in_tc(tc_b: bytes, swap_bench: bool) -> bytes:
    assert tc_b.count(OLD_METAL_CDHASH) == 1
    out_tc = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    assert NEW_METAL_CDHASH in out_tc and OLD_METAL_CDHASH not in out_tc
    if swap_bench:
        assert out_tc.count(OLD_BENCH_CDHASH) == 1
        out_tc = out_tc.replace(OLD_BENCH_CDHASH, NEW_BENCH_CDHASH, 1)
        assert NEW_BENCH_CDHASH in out_tc and OLD_BENCH_CDHASH not in out_tc
    return out_tc


gpu_prod = swap_in_gpuaddon(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'), False)
tc_prod = swap_in_tc(fat_prod.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'), False)
gpu_bench = swap_in_gpuaddon(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon'), True)
tc_bench = swap_in_tc(fat_bench.read('EFI/UniXNU/Payloads/kernel.macho.trustcache'), True)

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


def make_img(name: str, new_args: str, tc_blob: bytes, gpu_blob: bytes):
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
    hdr = bytearray(h26b_raw[:4096])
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
    'wave': 'H27-110g',
    'kernel_source': 'H26b-110g (verified Prelink 30/30, mod_init=824B, 0 FP/SIMD, 0-UBSAN)',
    'metal_bundle': 'W51-S29',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'launchd_cdhash': H26B_MANIFEST['launchd_cdhash'],
    'appregd_cdhash': H26B_MANIFEST['appregd_cdhash'],
    'bench_bin': 'elden-gpu-bench-s29',
    'bench_cdhash': NEW_BENCH_CDHASH.hex(),
    'images': [
        make_img('boot-signed-h27-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h27-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h27-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h27-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H27-110g NGPUADD2/TrustCache repack & AVB signing complete!', flush=True)
