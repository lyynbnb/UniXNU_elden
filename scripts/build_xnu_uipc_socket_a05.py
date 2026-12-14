#!/usr/bin/env python3
"""Wave 52-S10 A-05 helper: incremental pure-scalar rebuild of XNU uipc_socket.o (job 650).

Root cause fixed by patches/xnu/05-w52s10-a05-necp-connectx-domain-attr.patch:
  In XNU 10063.141.1 (iPadOS 17.7 21H461), tracker_lookup() returns 0 (success) with an
  all-zero tracker_metadata_t when g_tracker_db.tracker_count > 0 and foundentry == NULL.
  soconnectlock() and soconnectxlocked() then call necp_set_socket_domain_attributes() with
  domain == "", which returns EINVAL and prints "connectx() - failed necp_set_socket_domain_attributes"
  (without a trailing newline). This matches Apple's upstream XNU 12377.121.6 fix
  (guarding on metadata.domain[0] != '\\0') plus a boot-arg rollback fuse:
    - default / elden-necp-domain-guard=1 : skip empty domain/owner calls
    - elden-necp-domain-guard=0           : restore stock 21H461 behavior
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

UIPC_SOCKET_JOB_ID = "650"
PATCH_REL_PATH = Path("patches/xnu/05-w52s10-a05-necp-connectx-domain-attr.patch")
BASE_XNU_UIPC_REL = Path(
    "build/project/records/cpu-guard-20261111/tree/.cache/xnu-work/bsd/kern/uipc_socket.c"
)


def stage_patched_uipc_socket(
    worktree: Path,
    base_xnu: Path,
    out_dir: Path,
) -> Path:
    """Copy BASE_XNU bsd/kern/uipc_socket.c into out_dir and apply the A-05 patch."""
    src = base_xnu / BASE_XNU_UIPC_REL
    patch = worktree / PATCH_REL_PATH
    assert src.is_file(), f"Missing BASE_XNU uipc_socket.c: {src}"
    assert patch.is_file(), f"Missing A-05 patch: {patch}"

    stage_root = out_dir / "xnu_uipc_socket_a05"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    dst = stage_root / "bsd/kern/uipc_socket.c"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)

    subprocess.run(
        ["patch", "-p1", "--batch", "--forward", "-i", str(patch)],
        cwd=stage_root,
        check=True,
    )
    patched_txt = dst.read_text(encoding="utf-8")
    assert "elden_necp_domain_guard_enabled" in patched_txt
    assert "elden-necp-domain-guard" in patched_txt
    return dst


def build_uipc_socket_a05(
    worktree: Path,
    base_xnu: Path,
    xres: dict,
    old_obj: Path,
    out_dir: Path,
    env: dict[str, str],
    compile_xnu_job_fn,
    sections_fn,
    assert_zero_fp_simd_obj_fn,
    check_zero_fp_simd_diff_fn,
) -> Path:
    """Compile patched uipc_socket.o (job 650) with hard scalar/mod_init gates."""
    patched_src = stage_patched_uipc_socket(worktree, base_xnu, out_dir)
    new_obj = out_dir / "uipc_socket.o"
    compile_xnu_job_fn(
        xres,
        UIPC_SOCKET_JOB_ID,
        new_obj,
        out_dir,
        "compile-uipc_socket-a05",
        env,
        replacements_by_suffix={"bsd/kern/uipc_socket.c": str(patched_src)},
    )
    assert sections_fn(new_obj).get("__DATA/__mod_init_func", 0) == sections_fn(old_obj).get(
        "__DATA/__mod_init_func", 0
    ), "uipc_socket.o changed __DATA,__mod_init_func size"
    assert_zero_fp_simd_obj_fn(new_obj, "uipc_socket.o")
    check_zero_fp_simd_diff_fn(old_obj, new_obj, "uipc_socket.o")
    raw = new_obj.read_bytes()
    assert b"elden-necp-domain-guard" in raw, "Boot-arg symbol missing in uipc_socket.o"
    return new_obj


def replace_uipc_socket_in_filelist(fl_lines: list[str], new_obj: Path) -> list[str]:
    """Return a copy of link.filelist lines with /uipc_socket.o replaced by new_obj."""
    replaced = 0
    out: list[str] = []
    for line in fl_lines:
        if line.strip().endswith("/uipc_socket.o"):
            out.append(str(new_obj))
            replaced += 1
        else:
            out.append(line)
    assert replaced == 1, f"Expected 1 /uipc_socket.o entry in link.filelist, got {replaced}"
    return out
