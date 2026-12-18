#!/usr/bin/env python3
"""Fast incremental rebuild W51-S25b on CiscoMac (~20s):
  1. Revert NM_V2_WAIT_SPIN_US default 45 -> 0 in rust/native-metal-v2-ffi/src/lib.rs
     (eliminates 45 us dead spin on software-retired gStatusLine before kernel WaitFence).
  2. Add single sched_yield() before CAS in _dispatchCompletion when armedDirectWait==YES
     in NativeAdrenoMetalV2.mm so caller-thread waitUntilCompleted wins NM_V2_DIRECT_WAIT
     cleanly without losing to a warm background GCD worker.
  3. Rebuild Rust FFI + NativeAdrenoMetalV2_arm64.o -> W51-S25b.bundle (4K codesigned).
"""
import hashlib, json, os, pathlib, re, shutil, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
MESA_BLD = BASE / "mesa-build-ios17-arm64"
OUT = BASE / "_out_w51s25"

ffi_rs = ROOT / "rust/native-metal-v2-ffi/src/lib.rs"
txt = ffi_rs.read_text("utf-8")
old_spin = """                        std::env::var("NM_V2_WAIT_SPIN_US")
                            .ok()
                            .and_then(|s| s.parse::<u64>().ok())
                            .unwrap_or(45)"""
new_spin = """                        std::env::var("NM_V2_WAIT_SPIN_US")
                            .ok()
                            .and_then(|s| s.parse::<u64>().ok())
                            .unwrap_or(0)"""
if old_spin in txt:
    ffi_rs.write_text(txt.replace(old_spin, new_spin, 1), encoding="utf-8")
    print("[PATCHED] lib.rs NM_V2_WAIT_SPIN_US default 45 -> 0", flush=True)
else:
    assert new_spin in txt, "NM_V2_WAIT_SPIN_US block not found!"
    print("[OK] lib.rs NM_V2_WAIT_SPIN_US default already 0", flush=True)

mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
mtxt = mm.read_text("utf-8")
old_dw = """            [st _dispatchCompletion:^{
                if (armedDirectWait) {
                    uint8_t expected = 1u;
                    if (!self->_directWaitState.compare_exchange_strong(expected, 2u, std::memory_order_acq_rel)) {
                        return;
                    }
                }"""
new_dw = """            [st _dispatchCompletion:^{
                if (armedDirectWait) {
                    sched_yield();
                    uint8_t expected = 1u;
                    if (!self->_directWaitState.compare_exchange_strong(expected, 2u, std::memory_order_acq_rel)) {
                        return;
                    }
                }"""
if old_dw in mtxt:
    mtxt = mtxt.replace(old_dw, new_dw, 1)
    if "#include <sched.h>" not in mtxt:
        mtxt = "#include <sched.h>\n" + mtxt
    mm.write_text(mtxt, encoding="utf-8")
    print("[PATCHED] NativeAdrenoMetalV2.mm sched_yield() in armedDirectWait completion", flush=True)
else:
    assert new_dw in mtxt, "armedDirectWait block not found!"
    print("[OK] NativeAdrenoMetalV2.mm armedDirectWait yield already present", flush=True)

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "strip"], text=True).strip()
COMMON_FLAGS = [
    "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-DNDEBUG", "-fstack-protector-strong",
]

# Rebuild Rust FFI using exact CARGO_TARGET_DIR
env_cargo = dict(os.environ)
env_cargo["CARGO_TARGET_DIR"] = str(BASE / "_cargo_target_arm64")
env_cargo["PATH"] = f"{pathlib.Path.home()}/.cargo/bin:" + env_cargo.get("PATH", "")
subprocess.run(
    ["cargo", "build", "--release", "--target", "aarch64-apple-ios", "-p", "native-metal-v2-ffi"],
    cwd=str(ROOT / "rust"), env=env_cargo, check=True,
)
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
assert rust_lib.is_file()

# Compile NativeAdrenoMetalV2.mm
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

# Link + strip + 4K codesign
mesa_targets = [
    "src/freedreno/ir3/libfreedreno_ir3.a", "src/freedreno/isa/libir3encode.a",
    "src/freedreno/isa/libir3decode.a", "src/freedreno/common/libfreedreno_common.a",
    "src/compiler/nir/libnir.a", "src/compiler/isaspec/libisaspec.a",
    "src/compiler/libcompiler.a", "src/util/libmesa_util.a",
    "src/c11/impl/libmesa_util_c11.a", "src/util/libmesa_util_simd.a",
    "src/util/blake3/libblake3.a",
]
mesa_libs = [str(MESA_BLD / t) for t in mesa_targets]
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s25.bundle"
if bundle_dir.exists(): shutil.rmtree(bundle_dir)
bundle_dir.mkdir(parents=True)
bundle_bin = bundle_dir / "NativeAdrenoMetalV2"
subprocess.run([
    CLANGXX, *COMMON_FLAGS[:5], "-bundle", "-Wl,-dead_strip",
    "-o", str(bundle_bin),
    str(mm_obj), str(rust_lib), str(OUT / "libpm4_a740_arm64.a"), str(OUT / "libair_to_nir_arm64.a"),
    *mesa_libs,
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
summary = {"stage": "W51-S25b-Goal2-WaveAB", "size": bundle_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S25B_SUMMARY:", json.dumps(summary), flush=True)
