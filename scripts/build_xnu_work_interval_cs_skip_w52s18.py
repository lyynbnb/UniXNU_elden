#!/usr/bin/env python3
"""Wave 52-S18 XNU P0-1 + P0-4 + P1-1 helper: incremental pure-scalar rebuild of 4 XNU objects.

Follows scripts/build_xnu_uipc_socket_a05.py (A-05 job 650) BASE_XNU incremental rebuild pattern.

Exact plan.json job IDs (profiles/v91/object-build/plan.json):
  - Job 133: osfmk/kern/work_interval.c   -> work_interval.o    (P0-1 kern_work_interval_instance_check)
  - Job 198: osfmk/vm/vm_fault.c          -> vm_fault.o         (P1-1 vmtc_revalidate_lookup abort bound)
  - Job 612: bsd/kern/kern_codesigning.c  -> kern_codesigning.o (P0-4 opt-in elden-cs-skip=1)
  - Job 635: bsd/kern/sys_work_interval.c -> sys_work_interval.o (P0-1 Ops 6/7/8 + elden-work-interval fuse)
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable

WORK_INTERVAL_JOB_ID = "133"
VM_FAULT_JOB_ID = "198"
KERN_CODESIGNING_JOB_ID = "612"
SYS_WORK_INTERVAL_JOB_ID = "635"

PATCH_REL_PATH = Path("patches/xnu/06-w52s18-work-interval-cs-skip-vmtc.patch")
BASE_XNU_TREE_REL = Path("build/project/records/cpu-guard-20261111/tree/.cache/xnu-work")

XNU_TARGETS = (
    ("133", "osfmk/kern/work_interval.c", "work_interval.o", b"kern_work_interval_instance_check"),
    ("198", "osfmk/vm/vm_fault.c", "vm_fault.o", None),
    ("612", "bsd/kern/kern_codesigning.c", "kern_codesigning.o", b"elden-cs-skip"),
    ("635", "bsd/kern/sys_work_interval.c", "sys_work_interval.o", b"elden-work-interval"),
)
HEADER_REL = "osfmk/kern/work_interval.h"


def stage_patched_w52s18_sources(
    worktree: Path,
    base_xnu: Path,
    out_dir: Path,
    work_interval_pre_patch_fn: Callable[[bytes], bytes] | None = None,
) -> dict[str, Path]:
    """Copy BASE_XNU target files into out_dir, optionally chain Wave 30-S2, and apply 06-w52s18 patch."""
    patch = worktree / PATCH_REL_PATH
    assert patch.is_file(), f"Missing W52-S18 XNU patch: {patch}"

    stage_root = out_dir / "xnu_w52s18_p0_gems"
    if stage_root.exists():
        shutil.rmtree(stage_root)

    staged: dict[str, Path] = {}
    for rel in [r for _, r, _, _ in XNU_TARGETS] + [HEADER_REL]:
        src = base_xnu / BASE_XNU_TREE_REL / rel
        assert src.is_file(), f"Missing BASE_XNU source: {src}"
        dst = stage_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        if rel == "osfmk/kern/work_interval.c" and work_interval_pre_patch_fn is not None:
            dst.write_bytes(work_interval_pre_patch_fn(dst.read_bytes()))
        staged[rel] = dst

    subprocess.run(
        ["patch", "-p1", "--batch", "--forward", "-i", str(patch)],
        cwd=stage_root,
        check=True,
    )

    assert "elden_work_interval_instance_enabled" in staged["bsd/kern/sys_work_interval.c"].read_text(encoding="utf-8")
    assert "kern_work_interval_instance_check" in staged["osfmk/kern/work_interval.c"].read_text(encoding="utf-8")
    assert "elden-cs-skip" in staged["bsd/kern/kern_codesigning.c"].read_text(encoding="utf-8")
    assert "wait_result != THREAD_AWAKENED" in staged["osfmk/vm/vm_fault.c"].read_text(encoding="utf-8")
    return staged


def build_w52s18_xnu_objects(
    worktree: Path,
    base_xnu: Path,
    xres: dict,
    old_objs: dict[str, Path],
    out_dir: Path,
    env: dict[str, str],
    compile_xnu_job_fn,
    sections_fn,
    assert_zero_fp_simd_obj_fn,
    check_zero_fp_simd_diff_fn,
    work_interval_pre_patch_fn: Callable[[bytes], bytes] | None = None,
) -> dict[str, Path]:
    """Compile jobs 133, 198, 612, 635 with hard scalar/mod_init/symbol gates."""
    staged = stage_patched_w52s18_sources(
        worktree, base_xnu, out_dir, work_interval_pre_patch_fn=work_interval_pre_patch_fn
    )
    built: dict[str, Path] = {}
    for job_id, rel_src, obj_name, required_sym in XNU_TARGETS:
        new_obj = out_dir / obj_name
        old_obj = old_objs[obj_name]
        compile_xnu_job_fn(
            xres,
            job_id,
            new_obj,
            out_dir,
            f"compile-{obj_name[:-2]}-w52s18",
            env,
            replacements_by_suffix={rel_src: str(staged[rel_src])},
        )
        assert sections_fn(new_obj).get("__DATA/__mod_init_func", 0) == sections_fn(old_obj).get(
            "__DATA/__mod_init_func", 0
        ), f"{obj_name} changed __DATA,__mod_init_func size"
        assert_zero_fp_simd_obj_fn(new_obj, obj_name)
        check_zero_fp_simd_diff_fn(old_obj, new_obj, obj_name)
        if required_sym is not None:
            raw = new_obj.read_bytes()
            assert required_sym in raw, f"Required symbol {required_sym!r} missing in {obj_name}"
        built[obj_name] = new_obj
    return built


def replace_w52s18_objects_in_filelist(fl_lines: list[str], built_objs: dict[str, Path]) -> list[str]:
    """Return a copy of link.filelist lines with the 4 W52-S18 objects replaced."""
    counts = {name: 0 for name in built_objs}
    out: list[str] = []
    for line in fl_lines:
        stripped = line.strip()
        replaced = False
        for obj_name, new_path in built_objs.items():
            if stripped.endswith(f"/{obj_name}"):
                out.append(str(new_path))
                counts[obj_name] += 1
                replaced = True
                break
        if not replaced:
            out.append(line)
    for obj_name, cnt in counts.items():
        assert cnt == 1, f"Expected 1 /{obj_name} entry in link.filelist, got {cnt}"
    return out
