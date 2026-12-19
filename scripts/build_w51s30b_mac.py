#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S30b (Goal 6 Enhanced Complete: W51-S30
Rotation State-Machine + G6-5/G6-6 + G6-7 YCbCr 500..508 & compact YCBCR_IOS
probe) on CiscoMac.

Inherits the already-built W51-S30 artifacts on CiscoMac (`_out_w51s30/libpm4_a740_arm64.a`,
`_out_w51s27/libair_to_nir_arm64.a`, `_cargo_target_arm64/.../libnative_metal_v2_ffi.a`,
and `mesa-build-ios17-arm64/`).
"""
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT27 = BASE / "_out_w51s27"
OUT30 = BASE / "_out_w51s30"
OUT = BASE / "_out_w51s30b"
OUT.mkdir(exist_ok=True)


def rep_once(path: pathlib.Path, old: str, new: str, label: str):
    txt = path.read_text("utf-8")
    if new in txt:
        print(f"[SKIP] already applied: {label}", flush=True)
        return
    cnt = txt.count(old)
    assert cnt == 1, f"{label}: expected 1 match in {path.name}, got {cnt}"
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print(f"[OK] applied: {label}", flush=True)


mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
assert (OUT30 / "libpm4_a740_arm64.a").is_file(), "Missing W51-S30 libpm4_a740_arm64.a"

# 1. Widen bindBiPlanarYCbCr to include Apple private 506..508 + compact 1-shot YCBCR_IOS probe
rep_once(
    mm,
    """    // Detect explicit bi-planar YCbCr request (invalid/Apple private YCbCr 500..505) vs explicit
    // single-plane R8/RG8 views (which AVFoundation/CoreAnimation also use on '420v' IOSurfaces).
    const BOOL bindBiPlanarYCbCr =
        (ycbcrFmt != NM_FMT_NONE) &&
        (rawMtlFmt == (uint64_t)MTLPixelFormatInvalid || (rawMtlFmt >= 500u && rawMtlFmt <= 505u));""",
    """    // Detect explicit bi-planar YCbCr request (invalid/Apple private YCbCr 500..508) vs explicit
    // single-plane R8/RG8 views (which AVFoundation/CoreAnimation also use on '420v' IOSurfaces).
    const BOOL bindBiPlanarYCbCr =
        (ycbcrFmt != NM_FMT_NONE) &&
        (rawMtlFmt == (uint64_t)MTLPixelFormatInvalid || (rawMtlFmt >= 500u && rawMtlFmt <= 508u));
    if (ycbcrFmt != NM_FMT_NONE) {
        static std::atomic<uint32_t> sYcbcrLog{0};
        const uint32_t yc = sYcbcrLog.fetch_add(1u, std::memory_order_relaxed);
        if (yc < 8u) {
            nm_v2_oslog_err("YCBCR_IOS f=%lu 4cc=%08x p=%lu/%lu bi=%d %lux%lu",
                            (unsigned long)rawMtlFmt, (unsigned)surfFourCC,
                            (unsigned long)plane, (unsigned long)planeCount,
                            bindBiPlanarYCbCr ? 1 : 0,
                            (unsigned long)desc.width, (unsigned long)desc.height);
        }
    }""",
    "MM G6-7 widen bindBiPlanarYCbCr 500..508 + compact YCBCR_IOS probe",
)

# 2. Tag version W51-S30 -> W51-S30b
mtxt = mm.read_text("utf-8")
if "W51-S30b" not in mtxt:
    assert "W51-S30" in mtxt, "Expected W51-S30 tag in NativeAdrenoMetalV2.mm"
    mm.write_text(mtxt.replace("W51-S30", "W51-S30b"), encoding="utf-8")
    print("[OK] tagged W51-S30b", flush=True)

# 3. Compile NativeAdrenoMetalV2.mm -> link -> strip -> 4K ad-hoc codesign
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

pm4_lib = OUT30 / "libpm4_a740_arm64.a"
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
air_lib = OUT27 / "libair_to_nir_arm64.a"
assert pm4_lib.is_file() and rust_lib.is_file() and air_lib.is_file()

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

mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s30b.bundle"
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
summary = {"stage": "W51-S30b-Goal6-Enhanced", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S30B_SUMMARY:", json.dumps(summary), flush=True)
