import os, subprocess, shutil, re, hashlib, json
from pathlib import Path

BASE = Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
OUT20 = BASE / "_out_w51s20"
OUT23 = BASE / "_out_w51s23"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT23.mkdir(parents=True, exist_ok=True)

mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
txt = mm.read_text("utf-8")

# Upgrade client _rtCompletionExecutor from decaying QOS_CLASS_USER_INITIATED to fixed-priority PRI 48R (importance 17)
old_comp = '''        if (!(gcdComp && gcdComp[0] == '1')) {
            _rtCompletionExecutor = nm_v2_rt_sync::RealtimeExecutor::create(
                "org.blu-sharky.NativeAdrenoMetalV2.completion", false, QOS_CLASS_USER_INITIATED);
        }'''
new_comp = '''        if (!(gcdComp && gcdComp[0] == '1')) {
            // W51-S23: Fixed-priority PRI 48R non-decaying completion executor so fence retirements
            // and waitUntilCompleted wakeups never stall on E-cores (NM_V2_GCD_COMPLETION=1 opt-out).
            _rtCompletionExecutor = nm_v2_rt_sync::RealtimeExecutor::create(
                "org.blu-sharky.NativeAdrenoMetalV2.completion", false, QOS_CLASS_USER_INTERACTIVE, 17);
        }'''
if new_comp not in txt:
    assert txt.count(old_comp) == 1, f"old_comp count={txt.count(old_comp)}"
    txt = txt.replace(old_comp, new_comp, 1)

# Also add MPS R32Float nearest-filter workaround (nx789j g35 M35-3) if clean; skip if not needed for bench
if "W51-S22" in txt:
    txt = txt.replace("W51-S22", "W51-S23")
mm.write_text(txt, "utf-8")
print("[1/2] Patched NativeAdrenoMetalV2.mm for W51-S23 (PRI 48R completion executor)!", flush=True)

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()

mm_obj = OUT23 / "NativeAdrenoMetalV2_arm64.o"
subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
    "-fobjc-arc", "-std=c++20",
    "-DNATIVE_METAL_IOKIT_DLOPEN=1",
    "-I", str(ROOT / "objc/NativeAdrenoMetalV2"),
    "-I", str(ROOT / "cpp/pm4-a740/include"),
    "-I", str(ROOT / "cpp/pm4-a740/third_party/mesa-registers/generated"),
    "-I", str(ROOT / "cpp/air-to-nir/include"),
    "-I", str(ROOT / "schema/include"),
    "-I", str(ROOT / "rust/metal-plan/include"),
    "-c", str(mm), "-o", str(mm_obj),
], check=True)
print(f"[PASS] Compiled NativeAdrenoMetalV2_arm64.o ({mm_obj.stat().st_size} B)", flush=True)

rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
pm4_lib = OUT20 / "libpm4_a740_arm64.a"
air_lib = BASE / "_out_w51s14ab/libair_to_nir_arm64.a"
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]

bundle_dir = OUT23 / "NativeAdrenoMetalV2_w51s23.bundle"
if bundle_dir.exists(): shutil.rmtree(bundle_dir)
bundle_dir.mkdir(parents=True)
bundle_bin = bundle_dir / "NativeAdrenoMetalV2"
print("[2/2] Linking, stripping, and 4K-signing NativeAdrenoMetalV2_w51s23.bundle...", flush=True)
subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-bundle", "-Wl,-dead_strip",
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
summary = {"w51s23_size": bundle_bin.stat().st_size, "w51s23_sha256": sha, "w51s23_cdhash": cdhash}
(OUT23 / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S23_SUMMARY:", json.dumps(summary), flush=True)
