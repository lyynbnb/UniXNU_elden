#!/usr/bin/env python3
"""Wave 52-S6 B-01 helper: compile, verify, and archive libEldenVideo.a (Iris VPU 3.5).

Hard gates enforced on every object:
  - Pure scalar ARM64 (-mgeneral-regs-only, -fno-stack-protector, 0 FP/SIMD).
  - Zero new __DATA,__mod_init_func entries (PianoVideoVTParavirt.o and PianoVideo.o
    have their static class initializers stripped & globalized via llvm-objcopy).
  - Default-off boot-arg gate: elden-video=0 (absent) is completely inert;
    elden-video=1 selects level 1 read-only survey; elden-video=6 selects V6+VT.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

LLVM_BIN = Path("/root/llvm-20/bin")
CLANG = LLVM_BIN / "clang"
LLVM_AR = LLVM_BIN / "llvm-ar"
LLVM_NM = LLVM_BIN / "llvm-nm"
LLVM_OBJCOPY = LLVM_BIN / "llvm-objcopy"

RESEARCH_PIANO = Path("/mnt/d/Desktop/Git/Patch/Y700-Elden/research/UniXNU-xiaomipad8pro-lenzhang")

C_SOURCES_LOCAL = (
    "FatVolume.c",
    "QcomMdt.c",
    "Sm8750Scm.c",
    "PianoVideoFirmware.c",
)

C_SOURCES_COMMON = (
    "PianoFirmwareCore.c",
    "PianoFirmwareZlib.c",
)

CXX_SOURCES = (
    ("PianoVideo.cpp", "PianoVideo.late.o", "__GLOBAL__sub_I_PianoVideo.cpp"),
    ("PianoVideoExtraRam.cpp", "PianoVideoExtraRam.o", None),
    ("vt/PianoVideoVTHost.cpp", "PianoVideoVTHost.o", None),
    ("vt/PianoVideoVTParavirt.cpp", "PianoVideoVTParavirt.late.o", "__GLOBAL__sub_I_PianoVideoVTParavirt.cpp"),
)

REQUIRED_SYMBOLS = (
    "_piano_video_native_ready",
    "_piano_video_vt_attach",
)


def build_lib_elden_video(
    worktree: Path,
    base_native: Path,
    out_dir: Path,
    env: dict[str, str],
    run_fn,
    compile_cxx_cc1_fn,
    verify_scalar_no_init_fn,
    assert_zero_fp_simd_obj_fn,
    sections_fn,
) -> Path:
    """Compile all EldenVideo C/C++ objects, enforce hard gates, and archive libEldenVideo.a."""
    video_dir = worktree / "drivers/EldenVideo"
    ar_dir = out_dir / "video_ar"
    if ar_dir.exists():
        shutil.rmtree(ar_dir)
    ar_dir.mkdir(parents=True)

    # Stage shared PianoFirmware & PianoExtraRamKernel/Sysctl helpers from research repo if not local
    stage_inc = ar_dir / "stage_inc"
    stage_common = ar_dir / "stage_common"
    stage_inc.mkdir()
    stage_common.mkdir()
    for hdr in ("PianoFirmware.h", "PianoExtraRamKernel.h", "PianoExtraRamSysctl.h"):
        local = video_dir / "include" / hdr
        src = local if local.is_file() else (RESEARCH_PIANO / "package/include" / hdr)
        assert src.is_file(), f"Missing required header: {src}"
        shutil.copy2(src, stage_inc / hdr)
    for fname in ("PianoFirmware.cpp", "PianoFirmwareCore.c", "PianoFirmwareCore.h", "PianoFirmwareZlib.c"):
        local = video_dir / "common" / fname
        src = local if local.is_file() else (RESEARCH_PIANO / "package/common" / fname)
        assert src.is_file(), f"Missing required common source: {src}"
        shutil.copy2(src, stage_common / fname)

    resource_dir = subprocess.check_output([str(CLANG), "-print-resource-dir"], text=True).strip()
    cshim_dir = ar_dir / "cshim"
    cshim_dir.mkdir()
    (cshim_dir / "string.h").write_text(
        "#pragma once\n#include <stddef.h>\n"
        "void *memset(void *, int, size_t);\n"
        "void *memcpy(void *, const void *, size_t);\n"
        "int memcmp(const void *, const void *, size_t);\n",
        encoding="utf-8",
    )

    members: list[str] = []

    # 1. Pure-scalar C11 objects
    for cname in C_SOURCES_LOCAL:
        src = video_dir / cname
        obj = ar_dir / f"{Path(cname).stem}.o"
        run_fn([
            str(CLANG), "-target", "arm64-apple-ios17.0", "-std=c11", "-O2",
            "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
            "-mgeneral-regs-only", "-nostdinc",
            "-isystem", str(Path(resource_dir) / "include"),
            "-isystem", str(cshim_dir),
            "-I", str(video_dir),
            "-I", str(video_dir / "include"),
            "-I", str(stage_inc),
            "-Wall", "-Wextra",
            "-c", str(src), "-o", str(obj),
        ], f"w52s6-video-{Path(cname).stem}", ar_dir, env=env)
        verify_scalar_no_init_fn(obj, ar_dir, obj.name)
        assert_zero_fp_simd_obj_fn(obj, obj.name)
        members.append(obj.name)

    for cname in C_SOURCES_COMMON:
        src = stage_common / cname
        obj = ar_dir / f"{Path(cname).stem}.o"
        run_fn([
            str(CLANG), "-target", "arm64-apple-ios17.0", "-std=c11", "-O2",
            "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
            "-mgeneral-regs-only", "-nostdinc",
            "-isystem", str(Path(resource_dir) / "include"),
            "-isystem", str(cshim_dir),
            "-I", str(video_dir),
            "-I", str(video_dir / "include"),
            "-I", str(stage_inc),
            "-I", str(stage_common),
            "-I", "/root/xnu-tree/libkern/libkern",
            "-I", "/root/xnu-tree/bsd",
            "-Wall", "-Wextra",
            "-c", str(src), "-o", str(obj),
        ], f"w52s6-video-{Path(cname).stem}", ar_dir, env=env)
        verify_scalar_no_init_fn(obj, ar_dir, obj.name)
        assert_zero_fp_simd_obj_fn(obj, obj.name)
        members.append(obj.name)

    # 2. C++20 kernel objects (IOKit / VT / Firmware loader)
    cxx_incs = [
        video_dir,
        video_dir / "include",
        video_dir / "common",
        video_dir / "vt",
        stage_inc,
        stage_common,
        Path("/root/xnu-tree/iokit"),
        Path("/root/xnu-tree/bsd"),
    ]
    all_cxx = [
        (video_dir / rel, out_name, init_sym) for (rel, out_name, init_sym) in CXX_SOURCES
    ] + [
        (stage_common / "PianoFirmware.cpp", "PianoFirmware.o", None),
    ]
    for src_path, out_name, init_sym in all_cxx:
        raw_obj = ar_dir / f"{Path(out_name).stem}.raw.o"
        final_obj = ar_dir / out_name
        compile_cxx_cc1_fn(
            base_native, "/NativeHidInput.cpp",
            src_path, raw_obj,
            cxx_incs, ar_dir, f"w52s6-video-{Path(out_name).stem}",
        )
        if init_sym and sections_fn(raw_obj).get("__DATA/__mod_init_func"):
            run_fn([
                str(LLVM_OBJCOPY),
                "--remove-section=__DATA,__mod_init_func",
                f"--globalize-symbol={init_sym}",
                str(raw_obj), str(final_obj),
            ], f"w52s6-video-objcopy-{Path(out_name).stem}", ar_dir)
        else:
            shutil.copy2(raw_obj, final_obj)
        assert sections_fn(final_obj).get("__DATA/__mod_init_func") is None, (
            f"{out_name} unexpectedly retains __DATA,__mod_init_func"
        )
        verify_scalar_no_init_fn(final_obj, ar_dir, out_name)
        assert_zero_fp_simd_obj_fn(final_obj, out_name)
        members.append(out_name)

    # 3. Archive libEldenVideo.a & verify exported symbols
    lib_path = ar_dir / "libEldenVideo.a"
    run_fn([str(LLVM_AR), "--format=darwin", "rcs", str(lib_path), *members],
           "w52s6-video-ar", ar_dir, cwd=ar_dir)
    nm_out = subprocess.check_output([str(LLVM_NM), "-g", str(lib_path)], text=True)
    for sym in REQUIRED_SYMBOLS:
        assert sym in nm_out, f"Missing expected symbol {sym} in libEldenVideo.a"
    return lib_path


def append_lib_elden_video(lcmd: list[str], lib_path: Path) -> list[str]:
    """Return a copy of lcmd with -Wl,-force_load,<libEldenVideo.a> linked cleanly."""
    flag = f"-Wl,-force_load,{lib_path}"
    out = [s for s in lcmd if not (s.startswith("-Wl,-force_load,") and s.endswith("/libEldenVideo.a"))]
    # Insert right after libEldenRtc.a (or before -o) so shared lock symbols resolve cleanly.
    insert_at = next(
        (i + 1 for i, s in enumerate(out) if s.endswith("/libEldenRtc.a")),
        out.index("-o"),
    )
    out.insert(insert_at, flag)
    return out
