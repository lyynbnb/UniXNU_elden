#!/usr/bin/env python3
"""Build NativeAdrenoMetalV2 W51-S33 (Goal 9: G7-02 21H461 /usr/lib/libLLVM.dylib GLIR
pairing on top of W51-S32 Codex 5-Part Rotation Overhaul + 32 KiB Ring + FoXLinne YCbCr)
on CiscoMac.

Inherits the W51-S32 source tree on CiscoMac (backs up `NativeAdrenoMetalV2.mm` to
`_backup_w51s32/` first) and links against W51-S31's `libair_to_nir_arm64.a`,
`libpm4_a740_arm64.a`, and `libnative_metal_v2_ffi.a` into a 4K-signed iOS 17 arm64
bundle `NativeAdrenoMetalV2_w51s33.bundle`.

Net delta on top of W51-S32:
  - G7-02 (`mediaserverd` GLIR `rdy=0 v=none lv=0 gd=0 gl=0`): Add `/usr/lib/libLLVM.dylib`
    (verified in 21H461 `iPhoneOS.sdk/usr/lib/libLLVM.tbd` exporting all 11 LLVM C API
    symbols including `LLVMContextCreate` / `LLVMWriteBitcodeToMemoryBuffer`) to `llvmCands`
    in the unversioned `21H461` branch so it pairs cleanly with
    `/System/Library/Frameworks/OpenGLES.framework/libGLVMPlugin.dylib`
    (`oglCodeGenServiceInitialize` / `oglCodeGenServiceGenerateIR`).
  - Preserves 100% of W51-S32 (`W51S32-*` ring buffer & anomaly telemetry, Fix A/B/C/D/P1,
    FoXLinne YCbCr converted shadow).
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
S31_OUT = BASE / "_out_w51s31"
OUT = BASE / "_out_w51s33"
BAK = BASE / "_backup_w51s32"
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


mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
backup_once(mm)

# G7-02: Add verified 21H461 /usr/lib/libLLVM.dylib to unversioned llvmCands
rep_once(
    mm,
    """            if (v.empty()) {
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/Libraries/libLLVM.dylib");
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/libLLVM.dylib");
                llvmCands.push_back("/System/Library/Frameworks/OpenGLES.framework/libLLVM.dylib");
            } else {""",
    """            if (v.empty()) {
                llvmCands.push_back("/usr/lib/libLLVM.dylib");
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/Libraries/libLLVM.dylib");
                llvmCands.push_back("/System/Library/PrivateFrameworks/GPUCompiler.framework/libLLVM.dylib");
                llvmCands.push_back("/System/Library/Frameworks/OpenGLES.framework/libLLVM.dylib");
            } else {""",
    "MM W51-S33 G7-02 probe /usr/lib/libLLVM.dylib for 21H461 GLIR",
)

# Also tag matchedVer clearly when unversioned /usr/lib/libLLVM.dylib succeeds
rep_once(
    mm,
    """        nm_v2_oslog_err("GLIR init rdy=%d v=%s lv=%d gd=%d gl=%d",
                        (int)sApi.llvmReady, matchedVer.empty() ? "none" : matchedVer.c_str(),
                        hLlvm ? 1 : 0, hGld ? 1 : 0, hGles ? 1 : 0);""",
    """        nm_v2_oslog_err("GLIR init rdy=%d v=%s lv=%d gd=%d gl=%d",
                        (int)sApi.llvmReady, matchedVer.empty() ? (sApi.llvmReady ? "unver" : "none") : matchedVer.c_str(),
                        hLlvm ? 1 : 0, hGld ? 1 : 0, hGles ? 1 : 0);""",
    "MM W51-S33 G7-02 distinguish unversioned ready vs none in GLIR init log",
)

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

air_lib = S31_OUT / "libair_to_nir_arm64.a"
pm4_lib = S31_OUT / "libpm4_a740_arm64.a"
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert air_lib.is_file(), f"Missing {air_lib}"
assert pm4_lib.is_file(), f"Missing {pm4_lib}"
assert rust_lib.is_file(), f"Missing {rust_lib}"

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
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s33.bundle"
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
assert "IOKit" not in otool_out, f"Unexpected IOKit link: {otool_out}"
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
raw_bin = bundle_bin.read_bytes()
assert b"/usr/lib/libLLVM.dylib" in raw_bin, "Missing /usr/lib/libLLVM.dylib in W51-S33 binary!"
assert b"W51S32" in raw_bin, "Missing W51S32 ring telemetry in W51-S33 binary!"
summary = {
    "stage": "W51-S33-Goal9-GLIR-libLLVM-CodexRot5-YCbCrConv",
    "size": bundle_bin.stat().st_size,
    "sha256": sha,
    "cdhash": cdhash,
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S33_SUMMARY:", json.dumps(summary), flush=True)
