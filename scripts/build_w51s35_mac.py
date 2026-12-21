#!/usr/bin/env python3
"""Goal 11 W51-S35 NativeAdrenoMetalV2 + elden-appregd build script for CiscoMac.

Builds on top of the live W51-S34 tree on CiscoMac (~/w51-nmv2-build/NativeMetal):
  - Saves clean backup of W51-S34 NativeAdrenoMetalV2.mm to _backup_w51s34/
  - G11-PEN: Adds MobileNotes & Freeform to nm_v2_single_sample_enabled() so
    PencilKit's 4x MSAA R8Unorm highlighter mask lowers cleanly to 1x (same
    battle-tested path as WidgetRenderer / ChronoCore, bypassing A830's
    dropped TPL1 MSAA regs 0xb304..0xb306 while leaving 21/21 PIXREG,
    backboardd, Safari, and normal pen 1x passes 100% untouched; opt-out via
    NATIVE_METAL_SINGLE_SAMPLE=0).
  - Rebuilds NativeAdrenoMetalV2_w51s35.bundle (NO_IOKIT_LINK, strip -x,
    4096-byte page codesign, strict verify) reusing W51-S34 Rust/PM4/AIR/Mesa libs.
  - Rebuilds elden-appregd (G11-APPREGD-WIDGET: adds concise 1-line /dev/console
    steady-state proof log) with exact original entitlements + 4096-byte codesign.
"""
import hashlib
import json
import pathlib
import re
import shutil
import subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
ROOT = BASE / "NativeMetal"
S34_OUT = BASE / "_out_w51s34"
OUT = BASE / "_out_w51s35"
BAK = BASE / "_backup_w51s34"
MESA_BLD = BASE / "mesa-build-ios17-arm64"

CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "clang++"], text=True).strip()
STRIP = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--find", "strip"], text=True).strip()
SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()

COMMON_FLAGS = [
    "-arch", "arm64", "-isysroot", SDK,
    "-miphoneos-version-min=17.0",
    "-O2", "-fPIC", "-fno-exceptions", "-fno-rtti",
]

def replace_once(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    assert n == 1, f"{label}: expected 1 match, got {n}"
    return text.replace(old, new, 1)

# 1. Backup W51-S34 NativeAdrenoMetalV2.mm once
mm = ROOT / "objc/NativeAdrenoMetalV2/NativeAdrenoMetalV2.mm"
BAK.mkdir(parents=True, exist_ok=True)
bak_mm = BAK / "NativeAdrenoMetalV2.mm"
if not bak_mm.exists():
    shutil.copy2(mm, bak_mm)
    print(f"[PASS] Backed up W51-S34 NativeAdrenoMetalV2.mm -> {bak_mm}", flush=True)
else:
    # Always start idempotently from W51-S34 clean snapshot
    shutil.copy2(bak_mm, mm)
    print(f"[PASS] Restored clean W51-S34 baseline from {bak_mm}", flush=True)

# 2. Apply G11-PEN surgical single-sample lowering for MobileNotes / Freeform highlighter (4x MSAA R8Unorm)
src = mm.read_text("utf-8")
src = replace_once(
    src,
    '    if (prog && (strncmp(prog, "WidgetRenderer", 14) == 0 || strstr(prog, "Widget") != nullptr || strcmp(prog, "ChronoCore") == 0)) {',
    '    // G11-PEN: Also auto-enable 1x single-sample lowering for MobileNotes & Freeform\n'
    '    // so PencilKit highlighter 4x MSAA R8Unorm passes render/resolve cleanly on A830\n'
    '    // (TPL1 MSAA regs 0xb304..0xb306 are dropped on Gen8). Override via NATIVE_METAL_SINGLE_SAMPLE=0.\n'
    '    if (prog && (strncmp(prog, "WidgetRenderer", 14) == 0 || strstr(prog, "Widget") != nullptr ||\n'
    '                 strcmp(prog, "ChronoCore") == 0 || strcmp(prog, "MobileNotes") == 0 ||\n'
    '                 strcmp(prog, "Freeform") == 0)) {',
    "G11-PEN MobileNotes/Freeform single-sample lowering",
)
mm.write_text(src, "utf-8")
print("[PASS] Applied G11-PEN patch to NativeAdrenoMetalV2.mm", flush=True)

# 3. Compile NativeAdrenoMetalV2_arm64.o and link W51-S35 bundle (reusing S34 air/pm4/rust/mesa archives)
OUT.mkdir(parents=True, exist_ok=True)
rust_lib = BASE / "_cargo_target_arm64/aarch64-apple-ios/release/libnative_metal_v2_ffi.a"
pm4_lib = S34_OUT / "libpm4_a740_arm64.a"
air_lib = S34_OUT / "libair_to_nir_arm64.a"
for req in (rust_lib, pm4_lib, air_lib):
    assert req.is_file(), f"Missing {req}"

mm_obj = OUT / "NativeAdrenoMetalV2_arm64.o"
mm_hash_p = OUT / "NativeAdrenoMetalV2.mm.sha256"
mm_sha = hashlib.sha256(mm.read_bytes()).hexdigest()
if mm_obj.is_file() and mm_hash_p.is_file() and mm_hash_p.read_text().strip() == mm_sha:
    print(f"[PASS] Reusing cached {mm_obj} ({mm_obj.stat().st_size} B)", flush=True)
else:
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
    mm_hash_p.write_text(mm_sha + "\n")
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
bundle_dir = OUT / "NativeAdrenoMetalV2_w51s35.bundle"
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
raw_bin = bundle_bin.read_bytes()
sha = hashlib.sha256(raw_bin).hexdigest()
assert b"/usr/lib/libLLVM.dylib" in raw_bin, "Missing /usr/lib/libLLVM.dylib in W51-S35!"
assert b"W51S32" in raw_bin, "Missing W51S32 ring telemetry in W51-S35!"
assert b"MobileNotes" in raw_bin, "Missing MobileNotes G11-PEN single-sample lowering in W51-S35!"

summary = {
    "stage": "W51-S35-Goal11-PenHighlighter1x",
    "size": bundle_bin.stat().st_size,
    "sha256": sha,
    "cdhash": cdhash,
}

# 4. Build updated elden-appregd (G11-APPREGD-WIDGET: 1-line /dev/console proof log + original entitlements)
appregd_src_dir = BASE / "elden-appregd-g11"
assert appregd_src_dir.is_dir(), f"Missing {appregd_src_dir}"
appregd_bin = appregd_src_dir / "elden-appregd"
appregd_ent = appregd_src_dir / "elden-appregd.entitlements"
assert appregd_ent.is_file(), f"Missing {appregd_ent}"
mm_files = sorted(str(p) for p in appregd_src_dir.glob("*.mm"))
subprocess.run([
    CLANGXX, "-arch", "arm64", "-isysroot", SDK, "-miphoneos-version-min=17.0",
    "-O2", "-fobjc-arc", "-std=c++17",
    "-I", str(appregd_src_dir),
    *mm_files,
    "-framework", "Foundation",
    "-framework", "Security",
    "-framework", "CoreFoundation",
    "-framework", "MobileCoreServices",
    "-Wl,-undefined,dynamic_lookup",
    "-o", str(appregd_bin),
], check=True)
subprocess.run([STRIP, "-x", str(appregd_bin)], check=True)
subprocess.run([
    "codesign", "--force", "--sign", "-", "--pagesize", "4096",
    "--identifier", "org.unixnu.elden.appregd",
    "--entitlements", str(appregd_ent),
    str(appregd_bin),
], check=True)
subprocess.run(["codesign", "--verify", "--strict", str(appregd_bin)], check=True)
app_cs = subprocess.check_output(["codesign", "-dvvv", str(appregd_bin)], stderr=subprocess.STDOUT, text=True)
app_cdhash = re.search(r"CDHash=([0-9a-f]{40})", app_cs).group(1)
app_raw = appregd_bin.read_bytes()
assert b"ELDEN_APPREGD steady-state=" in app_raw, "Missing G11 console log in elden-appregd!"
app_sha = hashlib.sha256(app_raw).hexdigest()

summary["appregd"] = {
    "size": len(app_raw),
    "sha256": app_sha,
    "cdhash": app_cdhash,
}
(OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("W51S35_SUMMARY:", json.dumps(summary), flush=True)
