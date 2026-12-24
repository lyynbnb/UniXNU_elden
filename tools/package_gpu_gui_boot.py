#!/usr/bin/env python3
"""Package a bootable GUI iPadOS image from the clean GUI+UFS-wait-trial base
and a complete public GPU build (entry kernel + NativeAdrenoMetal userland).

This follows the verified Stage 7 GPU packaging recipe: 80 MiB FAT16 payload,
8 GiB ADT with GpuAddon placeholder, trust-cache extension, NGPUADD2 addon with
publish marker/backboardd prefs, and testkey AVB signing.
"""
from pathlib import Path
import argparse, gzip, hashlib, json, plistlib, re, struct, subprocess, sys, tempfile, tomllib, zlib

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "tools/device"),
                str(REPO / "tools/legacy-workbench"), str(REPO / "scripts"),
                str(REPO / "drivers/EldenGpu")]
from avb_guard import check_image, metadata
from boot_formats import Fat
from darwinboot_preflight import adt_walk
from fat16_payload import PayloadFat
from icon_cpu_trust import parts as trust_parts
from Phase15LaunchSource import normalize_adrenoprobed_job_plist, build_backboardd_prefs_plist

PAYLOAD_SECTORS = 163840  # 80 MiB
PAYLOAD_BYTES = PAYLOAD_SECTORS * 512
DEFAULT_BASE_ARGS = None  # read from base toml; fail clearly if absent


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path) -> str:
    return sha_bytes(p.read_bytes())


class PayloadFat80M(PayloadFat):
    def __init__(self):
        from make_payload import Fat16Builder
        Fat16Builder.__init__(self, PAYLOAD_SECTORS)
        self.aliases = {0: set()}
        self.append_rows(0, self.entry(b"ELDENRAM   ", 8, 0, 0))

    def _choose_geometry(self):
        return 4, 160


def build_fat16_80m(files: dict[str, bytes]) -> bytes:
    volume = PayloadFat80M()
    dirs = {"": 0}
    for name, data in sorted(files.items()):
        parent = ""
        parts = name.split("/")
        for part in parts[:-1]:
            key = (parent + "/" if parent else "") + part
            if key not in dirs:
                dirs[key] = volume.directory(dirs[parent], part)
            parent = key
        volume.file(dirs[parent], parts[-1], data)
    if volume.next_cluster > len(volume.fat):
        raise ValueError("FAT entries exhausted")
    return volume.finish()


def append_cdhashes(trust: bytes, hex_hashes) -> bytes:
    old = trust_parts(trust)
    digests = sorted(bytes.fromhex(h) for h in hex_hashes)
    for d in digests:
        assert len(d) == 20
        assert not any(p[i:i + 20] == d for p in old for i in range(24, len(p), 24)), f"Duplicate CDHash {d.hex()}"
    uuid = hashlib.sha256(trust + b"".join(digests)).digest()[:16]
    module = struct.pack("<I16sI", 2, uuid, len(digests)) + b"".join(d + bytes([2, 0, 0, 0]) for d in digests)
    values = old + [module]
    pos = 4 * (len(values) + 1)
    offsets = []
    for v in values:
        offsets.append(pos)
        pos += len(v)
    return struct.pack("<I", len(values)) + struct.pack("<" + "I" * len(offsets), *offsets) + b"".join(values)


def patch_adt_gpuaddon_ram8g(adt: bytes) -> bytes:
    # Expand 6 GiB darwinboot-memory-size to 8 GiB when a 6 GiB base is supplied.
    needle = b"darwinboot-memory-size" + bytes(32 - len("darwinboot-memory-size")) + struct.pack("<IQ", 8, 0x180000000)
    repl = b"darwinboot-memory-size" + bytes(32 - len("darwinboot-memory-size")) + struct.pack("<IQ", 8, 0x200000000)
    if adt.count(needle) == 1:
        adt = adt.replace(needle, repl, 1)
    assert adt.count(repl) == 1, "Expected single 8 GiB darwinboot-memory-size"

    size = len(adt)
    target = {}
    def walk(offset: int, depth: int, parent_path: int) -> int:
        props = struct.unpack_from("<I", adt, offset)[0]
        children = struct.unpack_from("<I", adt, offset + 4)[0]
        hdr_off = offset
        offset += 8
        name = None
        props_list = []
        for _ in range(props):
            key = adt[offset:offset + 32].split(b"\0", 1)[0]
            length = struct.unpack_from("<I", adt, offset + 32)[0]
            offset += 36
            val = adt[offset:offset + length]
            props_list.append((key, length, val))
            if key == b"name":
                name = val
            offset = (offset + length + 3) & ~3
        props_end = offset
        path = 3
        if depth == 0:
            path = 0
        elif depth == 1 and parent_path == 0 and name == b"chosen\0":
            path = 1
        elif depth == 2 and parent_path == 1 and name == b"memory-map\0":
            path = 2
            target["hdr_off"] = hdr_off
            target["props"] = props
            target["props_end"] = props_end
            target["has_gpuaddon"] = any(k == b"GpuAddon" for k, _, _ in props_list)
        for _ in range(children):
            offset = walk(offset, depth + 1, path)
        return offset
    assert walk(0, 0, 3) == size
    assert "hdr_off" in target
    if target["has_gpuaddon"]:
        return adt
    prop_blob = b"GpuAddon".ljust(32, b"\0") + struct.pack("<I", 16) + bytes(16)
    out = bytearray(adt[:target["props_end"]])
    struct.pack_into("<I", out, target["hdr_off"], target["props"] + 1)
    out += prop_blob
    out += adt[target["props_end"]:]
    res = bytes(out)
    assert len(res) == size + 52
    return res


def patch_adt_packed_ramdisk(adt: bytes) -> bytes:
    """Use DarwinBoot's PackedRAMDisk handoff for the sparse 206 GiB seed."""
    if adt.count(b'RAMDisk\x00') != 1 or adt.count(b'PackedRAMDisk\x00') != 0:
        raise ValueError('Unexpected ADT RAMDisk property count')
    i = adt.find(b'RAMDisk\x00')
    if struct.unpack_from('<I', adt, i + 32)[0] != 16 or b'memory-map' not in adt[max(0, i - 80):i]:
        raise ValueError('Unexpected ADT RAMDisk property location')
    return adt[:i] + b'PackedRAMDisk'.ljust(32, b'\0') + adt[i + 32:]


def pad8(data: bytes) -> bytes:
    return data + bytes(-len(data) % 8)


def build_gpuaddon(metal: Path) -> tuple[bytes, dict]:
    report = json.loads((metal / 'result.json').read_text())
    bundle = metal / 'NativeAdrenoMetal.bundle'
    assert bundle.is_dir(), bundle
    files = []
    for p in sorted(bundle.rglob('*')):
        if p.is_file():
            files.append(('addons/NativeAdrenoMetal.bundle/' + p.relative_to(bundle).as_posix(), p.read_bytes(), p.name in ('NativeAdrenoMetal', 'libvulkan_freedreno.dylib')))
    for name, p in [('bin/adrenoprobed', metal / 'adrenoprobed'),
                    ('daemons/org.blu-sharky.adrenoprobed.plist', metal / 'org.blu-sharky.adrenoprobed.plist')]:
        assert p.is_file(), p
        files.append((name, p.read_bytes(), True))
    # Normalize the daemon job to the /usr/libexec path exposed by the addon overlay.
    files = [(name, normalize_adrenoprobed_job_plist(data) if name.startswith('daemons/') else data, exe) for name, data, exe in files]
    files.append(('prefs/com.apple.backboardd.plist', build_backboardd_prefs_plist(), False))
    files.append(('tu_debug', b'sysmem,nocb\n', False))
    files.append(('addons/NativeAdrenoMetal.publish', b'1\n', False))
    files.sort(key=lambda x: x[0])
    body = b''
    manifest = {}
    for name, data, exe in files:
        encoded = name.encode() + b'\0'
        assert len(encoded) <= 160 and '..' not in name.split('/') and not name.startswith('/')
        packed = zlib.compress(data, 9)
        mode = 0o755 if exe else 0o644
        body += struct.pack('<IIQQ', len(encoded), mode, len(data), len(packed)) + pad8(encoded) + pad8(packed)
        manifest[name] = {'mode': oct(mode), 'bytes': len(data), 'sha256': sha_bytes(data)}
    blob = b'NGPUADD2' + struct.pack('<IIQ', len(files), 0, 24 + len(body)) + body
    return blob, manifest


def make_menu(base_args: str, fallback_t1: str, fallback_t2: str, fallback_t3: str, data_206g: bool = False) -> tuple[str, dict]:
    # Build the compact touch7-equivalent token set from the clean baseline's
    # basic-off args (same recipe that produced the known-good v7 boot image).
    spic = ' elden-touch=7 elden-touch-hid=1 elden-touch-helper=1 elden-touch-id-base=1'
    batt = ' elden-battery=1 elden-battery-profile=1 elden-battery-current=-1'
    smp = ' elden-autoreturn=900 cpus=8 sheng-smp=1 armcpu-self-ipi=1 smp-hold=600 vdog=2'
    extra = ' fbwc elden-icon-cpu=1'
    seed = base_args
    if 'elden-touch=' not in seed:
        seed += spic
    if 'elden-battery=' not in seed:
        seed += batt
    if 'fbwc' not in seed.split():
        seed += extra
    if 'sheng-smp' not in seed:
        seed += smp
    # Tokens adapted for GPU: drop framebuffer sampling preview and kprintf
    # spam, raise vsync to 120, enable the GPU driver and addon mount helper.
    tokens = seed.split()
    gpu_tokens = []
    for t in tokens:
        if t in ('elden-frame-preview=1', 'elden-frame-preview', '-enable_kprintf_spam'):
            continue
        if t.startswith('sheng-vsync='):
            t = 'sheng-vsync=120'
        if t.startswith(('elden-gpu=', 'elden-gpu', 'sheng-gpu-addon')):
            continue
        gpu_tokens.append(t)
    gpu_tokens += ['sheng-early-retire=0', 'elden-gpu=1', 'elden-gpu-hz=1050000000', 'sheng-gpu-addon=1']
    if data_206g:
        # Keep the GPU entry under the 1023-byte boot-arg cap: the two verbose
        # battery-profile tokens are dropped only from the GPU entry, while the
        # CPU fallbacks retain them; every entry gets the 206 GiB Data tokens.
        gpu_tokens = [x for x in gpu_tokens if x not in ('elden-battery-profile=1', 'elden-battery-current=-1')]
        for tok in ('sdp=2', 'edw=1', 'edi=1', 'edb=1'):
            if tok not in gpu_tokens:
                gpu_tokens.append(tok)
        def add_206(tokens):
            out = list(tokens)
            for tok in ('sdp=2', 'edw=1', 'edi=1', 'edb=1'):
                if tok not in out:
                    out.append(tok)
            return out
        fallback_t1 = ' '.join(add_206(fallback_t1.split()))
        fallback_t2 = ' '.join(add_206(fallback_t2.split()))
        fallback_t3 = ' '.join(add_206(fallback_t3.split()))
    gpu_args = ' '.join(gpu_tokens)
    if len(gpu_args.encode()) > 1023:
        raise RuntimeError(f'GPU boot args overflow: {len(gpu_args.encode())} bytes')
    for nm, val in [('fallback_t1', fallback_t1), ('fallback_t2', fallback_t2), ('fallback_t3', fallback_t3), ('base_args', base_args)]:
        if len(val.encode()) > 1023:
            raise RuntimeError(f'{nm} boot args overflow: {len(val.encode())} bytes')

    def entry(eid, title, args):
        return '[[entry]]\nid = "%s"\ntitle = "%s"\ntype = "xnu"\npath = "Payloads/kernel.macho"\ninitrd = "Payloads/data.packed"\nargs = %s\n' % (
            eid, title, json.dumps(args, ensure_ascii=False))
    text = ('version = 1\n[boot]\ntimeout = 8\nfallback_timeout = 120\ndefault = "xnu"\n'
            '[kits]\nautoload = false\n[ui]\nscale = 4\n')
    text += entry('xnu', 'iPadOS GPU 120Hz - 1', gpu_args)
    text += entry('touch-batt', 'iPadOS CPU fallback - 2', fallback_t1)
    text += entry('touch-only', 'iPadOS touch only - 3', fallback_t2)
    text += entry('basic-off', 'iPadOS basic drivers - OFF', base_args)
    text += '[[entry]]\nid = "reset"\ntitle = "Restart"\ntype = "action"\naction = "reset"\n'
    chk = tomllib.loads(text)
    assert [e['title'] for e in chk['entry']] == ['iPadOS GPU 120Hz - 1', 'iPadOS CPU fallback - 2', 'iPadOS touch only - 3', 'iPadOS basic drivers - OFF', 'Restart']
    assert chk['entry'][0]['args'] == gpu_args
    return text, {'gpu_args': gpu_args, 'gpu_args_bytes': len(gpu_args.encode()), 'titles': [e['title'] for e in chk['entry']]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ('boot-image', 'gpu', 'inputs', 'output'):
        p.add_argument('--' + key, type=Path, required=True)
    p.add_argument('--data-206g', type=Path, help='206 GiB packed Data seed (data.packed)')
    a = p.parse_args()
    boot_image, gpu, out = a.boot_image.resolve(), a.gpu.resolve(), a.output.resolve()
    inputs = json.loads(a.inputs.read_text())
    out.mkdir(parents=True, exist_ok=False)
    report = json.loads((gpu / 'result.json').read_text())
    if not report.get('complete_offline_build') or not report.get('gpu_specific_abi', {}).get('gpu_specific_abi_checks_passed'):
        raise ValueError('GPU build missing complete/ABI evidence')
    entry = gpu / 'entry/kernel.macho'
    if sha_file(entry) != report['artifacts']['entry/kernel.macho']['sha256']:
        raise ValueError('Entry kernel hash differs from result.json')
    entry_report = json.loads((gpu / 'entry/result.json').read_text())
    if sha_file(entry) != entry_report['derivative_sha256'] or entry_report.get('stub_bytes') != 104:
        raise ValueError('Entry transform evidence mismatch')

    # Extract the known-good boot payload assets from the v7 touch7 boot image
    # (4 MiB UEFI.fd + 56 MiB FAT16). This keeps the v91 loader, menu,
    # data seed, icon trust entries and 8 GiB ADT template byte-identical to v7.
    img = boot_image.read_bytes()
    assert img[:8] == b'ANDROID!', 'boot-image must be an Android boot v4 image'
    raw = gzip.decompress(img[4096:4096 + struct.unpack_from('<I', img, 8)[0]])
    fd = raw[128:128 + 4194304]
    fat_img_src = raw[128 + 4194304:128 + 4194304 + 58720256]
    assert len(raw) == 128 + 4194304 + 58720256
    assert len(fd) == 4194304 and len(fat_img_src) == 58720256
    # The v7 shim is compiled for a 56 MiB embedded FAT. Rebuild it for the
    # 80 MiB frame here so UEFI sees the full FAT and reads EFI/UniXNU/unixnu.toml.
    clang = Path(inputs['llvm']) / 'clang'
    if not clang.is_file():
        raise ValueError(f'BootShim clang missing: {clang}')
    shim_path = out / 'BootShim-80m.bin'
    subprocess.run([sys.executable, str(REPO / 'scripts/build_boot_shim.py'),
                    '--clang', str(clang), '--payload-bytes', str(PAYLOAD_BYTES),
                    '--output', str(shim_path)], check=True)
    shim = shim_path.read_bytes()
    assert len(shim) == 128
    assert struct.unpack_from('<Q', shim, 0x10)[0] == 0x00400000 + PAYLOAD_BYTES
    movz = struct.unpack_from('<I', shim, 0x6c)[0]
    assert movz & 0xFF800000 == 0xD2800000, 'BootShim payload size must be a single MOVZ'
    payload_imm = ((movz >> 5) & 0xFFFF) << (16 * ((movz >> 21) & 3))
    assert payload_imm == PAYLOAD_BYTES, f'BootShim payload {payload_imm:#x} != {PAYLOAD_BYTES:#x}'
    fat = Fat(fat_img_src)
    base_adt = fat.read('EFI/UniXNU/Payloads/kernel.macho.adt')
    base_trust = fat.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
    base_toml = fat.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
    loader = fat.read('EFI/UniXNU/EldenPayloadLoader.efi')
    data = fat.read('EFI/UniXNU/Payloads/data.packed')
    data_206g = False
    if a.data_206g is not None:
        data = a.data_206g.read_bytes()
        if len(data) != 1183872 or sha_bytes(data) != '02cd2508b9ec6949ddcfdce220ab7989a36786482f39955ac9004e5b2e71c955':
            raise ValueError(f'Unexpected 206 GiB data seed: bytes={len(data)} sha256={sha_bytes(data)}')
        data_206g = True

    # Baseline menu entries provide the exact v91 default args for this kernel;
    # fall back to v7's known-good tokens if the baseline menu is shaped differently.
    cfg = tomllib.loads(base_toml)
    by_id = {e.get('id'): e for e in cfg.get('entry', [])}
    if 'basic-off' in by_id and 'xnu' in by_id:
        base_args = by_id['basic-off']['args']
        # The base xnu entry is touch + battery default (possibly with extra display args);
        # use it directly as CPU fallback, since it was generated for this exact kernel.
        fallback_t1 = by_id['xnu']['args']
    else:
        raise ValueError('Baseline unixnu.toml lacks expected xnu/basic-off entries')
    # Stage7/v7 compact fallbacks: build touch-only variants from basic-off if present.
    fallback_t2 = by_id.get('touch-batt', {}).get('args') or fallback_t1
    fallback_t3 = by_id.get('basic-off', {}).get('args') or base_args
    menu_text, menu_info = make_menu(base_args, fallback_t1, fallback_t2, fallback_t3, data_206g=data_206g)

    adt_bytes = patch_adt_gpuaddon_ram8g(base_adt)
    if data_206g:
        adt_bytes = patch_adt_packed_ramdisk(adt_bytes)
    tree = adt_walk(adt_bytes)
    assert tree['window'] == 0x200000000, hex(tree['window'])
    assert tree['gpuaddon'] is not None

    metal_report = json.loads((gpu / 'metal/result.json').read_text())
    cdhashes = metal_report['cdhashes']
    assert set(('plugin', 'turnip', 'probe')) <= set(cdhashes)
    trust_bytes = append_cdhashes(base_trust, [cdhashes['plugin'], cdhashes['turnip'], cdhashes['probe']])
    gpuaddon_bytes, addon_manifest = build_gpuaddon(gpu / 'metal')

    # darwinboot preflight on the assembled payload files.
    with tempfile.TemporaryDirectory() as td:
        pf = Path(td)
        (pf / 'kernel.macho').write_bytes(entry.read_bytes())
        (pf / 'kernel.macho.adt').write_bytes(adt_bytes)
        (pf / 'kernel.macho.trustcache').write_bytes(trust_bytes)
        (pf / 'kernel.macho.gpuaddon').write_bytes(gpuaddon_bytes)
        r = subprocess.run([sys.executable, str(REPO / 'scripts/darwinboot_preflight.py'),
                            '--kernel', str(pf / 'kernel.macho'), '--adt', str(pf / 'kernel.macho.adt')],
                           capture_output=True, text=True)
        if r.returncode or 'darwinboot preflight: OK' not in r.stdout:
            raise RuntimeError('darwinboot_preflight failed:\n' + r.stdout[-3000:] + r.stderr[-3000:])

    fat_files = {
        'EFI/UniXNU/EldenPayloadLoader.efi': loader,
        'EFI/UniXNU/unixnu.toml': menu_text.encode('utf-8'),
        'EFI/UniXNU/Payloads/kernel.macho': entry.read_bytes(),
        'EFI/UniXNU/Payloads/data.packed': data,
        'EFI/UniXNU/Payloads/kernel.macho.trustcache': trust_bytes,
        'EFI/UniXNU/Payloads/kernel.macho.adt': adt_bytes,
        'EFI/UniXNU/Payloads/kernel.macho.gpuaddon': gpuaddon_bytes,
    }
    fat_img = build_fat16_80m(fat_files)
    assert len(fat_img) == PAYLOAD_BYTES
    assert Fat(fat_img).read('EFI/UniXNU/unixnu.toml') == menu_text.encode('utf-8')
    raw = shim + fd + fat_img
    assert len(raw) == 128 + 4194304 + PAYLOAD_BYTES
    compressed = gzip.compress(raw, mtime=0)
    assert len(compressed) + 4096 + 65536 < 100663296, len(compressed)

    stock_boot = Path(inputs['stock_boot'])
    avbtool = Path(inputs['avbtool'])
    key = Path(inputs['signing_key'])
    spec = json.loads((REPO / 'profiles/v91/boot-build/android-header.json').read_text())
    header = bytearray(4096)
    header[:8] = b'ANDROID!'
    for off, k in [(12, 'ramdisk_size'), (16, 'os_version'), (20, 'header_size'), (40, 'header_version'), (1580, 'signature_size')]:
        struct.pack_into('<I', header, off, spec[k])
    struct.pack_into('<I', header, 8, len(compressed))
    header[44:44 + len(spec['cmdline'].encode())] = spec['cmdline'].encode()
    boot = bytes(header) + compressed
    boot += bytes(-len(boot) % 4096)
    signed = out / 'boot-signed-gpu-gui.img'
    signed.write_bytes(boot)
    meta_avb = metadata(stock_boot)
    cmd = [sys.executable, str(avbtool), 'add_hash_footer',
           '--image', str(signed), '--partition_name', 'boot', '--partition_size', '100663296',
           '--algorithm', 'SHA256_RSA4096', '--key', str(key),
           '--rollback_index', '1738713600', '--salt', meta_avb['hashes']['boot'][1].hex()]
    for k, v in meta_avb['props'].items():
        cmd += ['--prop', f'{k}:{v}']
    r = subprocess.run(cmd, capture_output=True, text=True)
    (out / 'avb.log').write_text(r.stdout + r.stderr)
    if r.returncode:
        raise RuntimeError('avbtool failed:\n' + r.stderr[-3000:])

    checked = check_image(signed, 'boot_a')
    assert checked.location == 0 and checked.bytes == 100663296 and checked.index == 1738713600
    assert metadata(signed)['props'] == meta_avb['props']
    # Final readback: signed image decompresses byte-identically to the raw
    # payload assembled above (shim + 4 MiB UEFI.fd + 80 MiB FAT16).
    b = signed.read_bytes()
    assert b[:8] == b'ANDROID!'
    raw2 = gzip.decompress(b[4096:4096 + struct.unpack_from('<I', b, 8)[0]])
    assert raw2 == raw, 'compressed payload readback differs'

    report_out = {
        'passed': True,
        'image': signed.name,
        'image_sha256': sha_file(signed),
        'image_bytes': signed.stat().st_size,
        'compressed_bytes': len(compressed),
        'entry_kernel_sha256': sha_file(entry),
        'entry_stub_bytes': entry_report['stub_bytes'],
        'adt_window': hex(tree['window']),
        'gpuaddon': {'sha256': sha_bytes(gpuaddon_bytes), 'bytes': len(gpuaddon_bytes), 'files': addon_manifest},
        'trust_cdhashes': sorted([cdhashes['plugin'], cdhashes['turnip'], cdhashes['probe']]),
        'menu': menu_info,
        'boot_asset_source': {'image_sha256': sha_file(boot_image),
                              'shim_sha256': sha_bytes(shim), 'shim_payload_bytes': PAYLOAD_BYTES,
                              'fd_sha256': sha_bytes(fd), 'loader_sha256': sha_bytes(loader),
                              'data_sha256': sha_bytes(data), 'data_206g': data_206g, 'trust_base_sha256': sha_bytes(base_trust),
                              'adt_base_sha256': sha_bytes(base_adt)},
        'device_access': False,
        'hardware_qualified': False,
    }
    (out / 'result.json').write_text(json.dumps(report_out, indent=2) + '\n')
    print(json.dumps({'passed': True, 'image': str(signed), 'sha256': report_out['image_sha256'],
                      'compressed_bytes': len(compressed), 'gpuaddon_bytes': len(gpuaddon_bytes),
                      'gpu_args_bytes': menu_info['gpu_args_bytes']}, indent=2))


if __name__ == '__main__':
    main()
