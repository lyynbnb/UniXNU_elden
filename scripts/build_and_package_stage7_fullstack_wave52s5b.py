#!/usr/bin/env python3
"""Wave 52-Sprint 5b + S7 Convergence Incremental Build on top of Wave 52-S3 (52751e7).

Rebuilds 9 patched objects across 6 archives:
  1. libEldenPcie.a: Station.o (8-slot REO pool + dsb oshst + power(1)/link-drop reset)
                     + EldenWifiNet17.late.o (elden-wifi-rejoin=1)
  2. libNativeLegacyDisplay.late.a:
       - EldenNvtRuntime.o (DT2W active-irq lift-tracking 600ms/2500 + stylus 360Hz pen_active)
       - NativeHidInput.late.o (zero-alloc 80B touchReportBuffer reuse in penMergedSend)
  3. libEldenBluetooth.a: BtBridge.o (0x2001 mask + A-03 0x2035 guard) + NativeHost.o
  4. libEldenPmicClient.a: BatteryRuntime.late.o (A-02 SlowChargingReason + AdapterDetails, 0 writes)
  5. libShengUfs.a: ShengUfs.o (A-04 slot-aware 0x58 doorbell re-check)
  6. libEldenBacklight.a: BacklightRuntime.late.o (A-06 8ms 120Hz fade cadence via SharedBusSource)

Boot-args add no-lc=1 (+7 B) for Safari WebKit Launch Constraint unblock.
Redlines locked: elden-dpu-panel-off=0u, elden-audio=0 / max_gain=0/0, efcc=0.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

WORKTREE = Path(__file__).resolve().parents[1]
REPO = Path("/mnt/d/Desktop/Git/UniXNU_elden")
PROFILE = WORKTREE / "profiles/v91/boot-build"
EDL_WORK = Path("/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work")
AG_WORK = Path("/mnt/d/Desktop/Git/Patch/Y700-Elden/antigravity_work")
PEN_PATCH_DIR = AG_WORK / "wave38-patches/01-apple-pencil-mode"
CLEAN_BT_BASE = Path("/root/elden-r86-work/clean-bt-kernel-linux2")
BASE_NATIVE = CLEAN_BT_BASE / "native"

EXPECTED_UEFI_EARLYWDT_SHA = "22f6d1dd69372c45a249e88ad90619fe43819bd6ae1376a7ac42276c6f37ebc5"
LLVM_BIN = Path("/root/llvm-20/bin")
CLANG = LLVM_BIN / "clang"
CLANGXX = LLVM_BIN / "clang++"
LLVM_AR = LLVM_BIN / "llvm-ar"
LLVM_NM = LLVM_BIN / "llvm-nm"
LLVM_OBJCOPY = LLVM_BIN / "llvm-objcopy"

WAVE45S1_WORK = Path("/root/elden-r86-work/stage7-fullstack-wave45s1")
WAVE51S2_WORK = Path("/root/elden-r86-work/stage7-fullstack-wave51s2")
BOOTSHIM_84M = WAVE51S2_WORK / "BootShim-84m.bin"
WAVE52S3_WORK = Path("/root/elden-r86-work/stage7-fullstack-wave52s3")
WAVE52S3_IMG = EDL_WORK / "stage7-fullstack-wave52s3/boot-signed-fullstack-wave52s3.img"
ACTIVE_HID_SRC = WORKTREE / "profiles/gui-build/sources/a09dd7056f4855b4/NativeHidInput.cpp"

WORK = Path("/root/elden-r86-work/stage7-fullstack-wave52s5b")
OUT_WIN = EDL_WORK / "stage7-fullstack-wave52s5b"

sys.path[:0] = [
    str(WORKTREE / "tools"),
    str(REPO / "tools"),
    str(WORKTREE / "tools/device"),
    str(WORKTREE / "tools/legacy-workbench"),
    str(WORKTREE / "scripts"),
    str(WORKTREE / "drivers/EldenPen"),
    str(PEN_PATCH_DIR),
]

from avb_guard import check_image, metadata
from boot_formats import Fat
from link_v91_kernel import verify_original_executables
from verify_v91_assets import verify_loader
from build_and_package_stage7_fullstack_12p998g_m2v_new_wave14b import (
    STAGE6, STAGE6_FILES, PRELINK_TOOL, ORIG_KC, INPUTS, COMPACT_FLAGS, TARGET_GPU_HZ,
    check_zero_fp_simd_diff, run, sections, sha_file,
)
from build_and_package_stage7_fullstack_12p998g_m2v_new_wave15_early_wdt import (
    TRIM_FLAGS, verify_earlywdt_uefi_fd,
)
from build_and_package_stage7_fullstack_12p998g_m2v_new_wave19_earlywdt_handoff import UEFI_EARLYWDT_FD
from build_and_package_stage7_fullstack_12p998g_m2v_new_wave21_p2_rotate import (
    compile_cxx_cc1, verify_scalar_no_init,
)
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28_battery import BUILTIN_BOOT_ARG_KEYS
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28b_rtc import RTC_OFFSET_SEC
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave43s2 import check_stack_warnings, compile_cxx_cc1_stack
from build_and_package_stage7_fullstack_wave44s1 import PAGANI_BT_DIR, patch_overlay_file, run_capture_stack
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from build_and_package_stage7_fullstack_wave47s4 import MACRO_PREFIX_FLAGS, patch_vfs_overlay
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave52s2 import build_wifi_net17_late
from elden_hygiene_flags import macro_prefix_flags, prune_builtin_boot_args

import TouchSource
import NativeHidInputPen80B


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise AssertionError(f"Expected 1 occurrence for {label}, found {count}")
    return text.replace(old, new, 1)


def replace_once_bytes(data: bytes, old: bytes, new: bytes, label: str) -> bytes:
    count = data.count(old)
    if count != 1:
        raise AssertionError(f"Expected 1 occurrence for {label}, found {count}")
    return data.replace(old, new, 1)


def main() -> None:
    assert UEFI_EARLYWDT_FD.is_file() and sha_file(UEFI_EARLYWDT_FD) == EXPECTED_UEFI_EARLYWDT_SHA
    assert BOOTSHIM_84M.is_file() and WAVE52S3_WORK.is_dir() and WAVE52S3_IMG.is_file()
    assert ACTIVE_HID_SRC.is_file() and (WAVE45S1_WORK / "kernel/ufs_src").is_dir()

    # Verify redlines remain strictly locked
    assert "unsigned val = 0u;" in (WORKTREE / "profiles/v104-display-cache/sources/EldenDpuPanelSleep.h").read_text(encoding="utf-8")
    assert "uint32_t panelOffArg=0u;" in (WORKTREE / "drivers/EldenGpu/RuntimeSource.py").read_text(encoding="utf-8")

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    OUT_WIN.mkdir(parents=True, exist_ok=True)
    OUT = WORK

    env = dict(os.environ, CCC_OVERRIDE_OPTIONS="+-Wno-unknown-warning-option")
    env["PATH"] = f"{LLVM_BIN}:{env.get('PATH', '')}"
    env.pop("SDKROOT", None)

    w52s3_lcmd = json.loads((WAVE52S3_WORK / "kernel/link-command.json").read_text(encoding="utf-8"))
    units_json = json.loads((CLEAN_BT_BASE / "units/result.json").read_text(encoding="utf-8"))["units"]
    ncap = json.loads((BASE_NATIVE / "capture.json").read_text(encoding="utf-8"))
    nres = json.loads((BASE_NATIVE / "build/results.json").read_text(encoding="utf-8"))
    disp_cwd = CLEAN_BT_BASE / "units/working/EldenDisplayGlue"
    if not disp_cwd.exists():
        disp_cwd = OUT

    ar_replacements: dict[str, Path] = {}
    rebuilt_objs: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Step 1: Rebuild Station.o + EldenWifiNet17.late.o -> libEldenPcie.a
    # ------------------------------------------------------------------
    pcie_arg = next(s for s in w52s3_lcmd if s.startswith("-Wl,-force_load,") and s.endswith("/libEldenPcie.a"))
    old_pcie_ar = Path(pcie_arg.split(",", 2)[2])
    sta_root = WORKTREE / "drivers/EldenWifi/portable/station"
    if str(sta_root) not in sys.path:
        sys.path.insert(0, str(sta_root))
    import StationDiagnosticSource as sta_diag
    import StationWireSource as sta_wire
    import ProfileReadySource as sta_ready
    import StationOemEapolCritical as sta_oem
    import ScanHttDrain as sta_drain

    s0 = (sta_root / "Station.cpp").read_bytes()
    assert b"elden-wifi-rejoin" in s0, "Missing W52-S5 Station.cpp rejoin patch"
    assert b"reoq_pool[8]" in s0 and b"reoq_slot++%8u" in s0, "Missing W52-S5b 8-slot REO pool in Station.cpp"
    sta_diag.EXPECTED = hashlib.sha256(s0).hexdigest()
    s1 = sta_diag.source(s0)
    sta_wire.STATION_SHA = hashlib.sha256(s1).hexdigest()
    s2 = sta_wire.station(s1)
    old_decl = b"static bool profile_pending,profile_set,profile_sent,link_sent,leave_pending,user_leave,query_pending,authorize_pending;"
    tmp_decl = b"static bool profile_pending,profile_set,profile_sent,link_sent,leave_pending,query_pending,authorize_pending;"
    assert old_decl in s2
    s2_tmp = s2.replace(old_decl, tmp_decl, 1)
    sta_ready.STATION_SHA = hashlib.sha256(s2_tmp).hexdigest()
    s3 = sta_ready.station(s2_tmp)
    s3 = s3.replace(b"leave_pending,query_pending,authorize_pending;", b"leave_pending,user_leave,query_pending,authorize_pending;", 1)

    w45_fail_hunk = (
        b"    if(staFinished(sta)&&sta.error&&!network_notified){\n"
        b"        lock();const bool suppress=user_leave||profile_pending;unlock();\n"
        b"        network_notified=1;\n"
        b"        if(!suppress){\n"
        b'            notice(sta.failedStep,"station ended with a protocol failure");\n'
        b"            if(callbacks.connect_done)callbacks.connect_done(NW_RES_FAILED);\n"
        b"        }\n"
        b"    }"
    )
    orig_fail_hunk = (
        b"    if(staFinished(sta)&&sta.error&&!network_notified){\n"
        b'        network_notified=1;notice(sta.failedStep,"station ended with a protocol failure");\n'
        b"        if(callbacks.connect_done)callbacks.connect_done(NW_RES_FAILED);\n"
        b"    }"
    )
    w45_rsnxe_line = b"    if(e.rsnxeLength&&e.rsnxeLength<=sizeof(e.rsnxe)&&n+e.rsnxeLength<=sizeof(out->ie)){for(unsigned i=0;i<e.rsnxeLength;i++)out->ie[n++]=e.rsnxe[i];}\n"
    assert w45_fail_hunk in s3 and w45_rsnxe_line in s3
    s3_tmp = s3.replace(w45_fail_hunk, orig_fail_hunk, 1).replace(w45_rsnxe_line, b"", 1)
    sta_oem.READY_SOURCE_SHA = hashlib.sha256(s3_tmp).hexdigest()
    s4 = sta_oem.station(s3_tmp, oem_target_pdev=False, oem_tcl_v1=True, shadow_v3=False, pure_piano_l45=True)
    oem_fail_tail = (
        b'        network_notified=1;notice(sta.failedStep,"station ended with a protocol failure");\n'
        b"        if(callbacks.connect_done)callbacks.connect_done((sta.badKey||bad_key)?NW_RES_BAD_KEY:NW_RES_FAILED);"
    )
    w45_oem_fail_tail = (
        b"        lock();const bool suppress=user_leave||profile_pending;unlock();\n"
        b"        network_notified=1;\n"
        b'        if(!suppress){notice(sta.failedStep,"station ended with a protocol failure");if(callbacks.connect_done)callbacks.connect_done((sta.badKey||bad_key)?NW_RES_BAD_KEY:NW_RES_FAILED);}'
    )
    s4 = replace_once_bytes(s4, oem_fail_tail, w45_oem_fail_tail, "station-oem-fail-tail")

    # Wave 52-S5b Wi-Fi OFF->ON state-reset transforms:
    # 1) Clear profile_offered & profile_ready inside elden_wifi_station_power(1)
    s4 = replace_once_bytes(
        s4,
        b"    if(rejoin_fix){\n        profile_sent=false;link_sent=false;",
        b"    if(rejoin_fix){\n        profile_sent=false;profile_offered=false;profile_ready=false;link_sent=false;",
        "station-power-on-profile-reset",
    )
    # 2) Clear TX busy slots + EAPOL/TX handshake state on link drop (!current && live) in follow()
    s4 = replace_once_bytes(
        s4,
        b"    if(!current&&live){\n        live=false;dpTxStop(dp);link_sent=false;",
        b"    if(!current&&live){\n"
        b"        live=false;dpTxStop(dp);for(uint32_t ti=0;ti<kDpTxBuffers;++ti)dp.tx[ti].busy=false;"
        b"tx_target_pdev=0;tx_ready_ms=0;m1_last_ms=0;m1_tx_seen=0;m3_seen_flag=false;link_sent=false;",
        "station-follow-link-drop-reset",
    )
    assert b"profile_sent=false;profile_offered=false;profile_ready=false;link_sent=false;" in s4
    assert b"m3_seen_flag=false;link_sent=false;" in s4

    dp_h_derived = sta_oem.dp_header(
        (sta_root / "upstream/WifiDp.h").read_bytes(),
        single_pdev_bank=True, oem_index_bank=True, shadow_v3=False, pure_piano_l45=True,
    )
    ce_h_derived = sta_oem.ce_header(
        (sta_root.parent / "upstream/WifiCe.h").read_bytes(),
        shadow_v3=False, pure_piano_l45=True,
    )

    sta_build_dir = OUT / "wifi_station"
    (sta_build_dir / "portable/station/upstream").mkdir(parents=True)
    (sta_build_dir / "portable/upstream").mkdir(parents=True)
    (sta_build_dir / "net/upstream17").mkdir(parents=True)
    shutil.copy2(sta_root / "StationApi.h", sta_build_dir / "portable/station/StationApi.h")
    shutil.copy2(sta_root / "ProfileReady.h", sta_build_dir / "portable/station/ProfileReady.h")
    shutil.copy2(WORKTREE / "drivers/EldenWifi/net/upstream17/nw_abi.h", sta_build_dir / "net/upstream17/nw_abi.h")
    for p in sta_root.parent.glob("*.h"):
        shutil.copy2(p, sta_build_dir / "portable" / p.name)
    for p in (sta_root.parent / "upstream").glob("*.h"):
        shutil.copy2(p, sta_build_dir / "portable/upstream" / p.name)
    for p in (sta_root / "upstream").glob("*.h"):
        shutil.copy2(p, sta_build_dir / "portable/station/upstream" / p.name)
    (sta_build_dir / "portable/station/upstream/WifiDp.h").write_bytes(dp_h_derived)
    (sta_build_dir / "portable/upstream/WifiCe.h").write_bytes(ce_h_derived)
    (sta_build_dir / "portable/upstream/WifiLink.h").write_bytes(
        sta_drain.link_header((sta_root.parent / "upstream/WifiLink.h").read_bytes())
    )
    (sta_build_dir / "portable/upstream/WifiHtt.h").write_bytes(
        sta_drain.oem_srng_header((sta_root.parent / "upstream/WifiHtt.h").read_bytes())
    )
    (sta_build_dir / "portable/upstream/WifiAssoc.h").write_bytes(
        sta_wire.association((sta_root.parent / "upstream/WifiAssoc.h").read_bytes())
    )
    sta_cpp = sta_build_dir / "portable/station/Station.cpp"
    sta_cpp.write_bytes(s4)

    new_sta_obj = OUT / "Station.o"
    run_capture_stack([
        str(CLANGXX), "--target=arm64-apple-ios17.0",
        "-std=c++17", "-O2", "-ffreestanding", "-nostdinc++", "-fno-builtin",
        "-fno-exceptions", "-fno-rtti", "-fno-stack-protector",
        "-fno-threadsafe-statics", "-mgeneral-regs-only", "-Wframe-larger-than=512",
        "-I", str(sta_build_dir / "portable/station"),
        "-I", str(sta_build_dir / "portable/upstream"),
        "-I", str(sta_build_dir / "portable/station/upstream"),
        "-c", str(sta_cpp), "-o", str(new_sta_obj),
    ], "wifi-station-compile-w52s5b", OUT, env=env)
    old_sta_obj = OUT / "Station.old.o"
    old_sta_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_pcie_ar), "Station.o"]))
    assert sections(new_sta_obj).get("__DATA/__mod_init_func", 0) == 0
    assert_zero_fp_simd_obj(new_sta_obj, "Station.o")
    check_zero_fp_simd_diff(old_sta_obj, new_sta_obj, "Station.o")
    rebuilt_objs["Station.o"] = sha_file(new_sta_obj)

    new_net17_obj = build_wifi_net17_late(OUT)
    old_net17_obj = OUT / "EldenWifiNet17.late.old.o"
    old_net17_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_pcie_ar), "EldenWifiNet17.late.o"]))
    assert_zero_fp_simd_obj(new_net17_obj, "EldenWifiNet17.late.o")
    check_zero_fp_simd_diff(old_net17_obj, new_net17_obj, "EldenWifiNet17.late.o")
    rebuilt_objs["EldenWifiNet17.late.o"] = sha_file(new_net17_obj)

    pcie_ar_dir = OUT / "pcie_ar"
    pcie_ar_dir.mkdir()
    run([str(LLVM_AR), "x", str(old_pcie_ar)], "pcie-extract-w52s5b", OUT, cwd=pcie_ar_dir)
    shutil.copy2(new_sta_obj, pcie_ar_dir / "Station.o")
    shutil.copy2(new_net17_obj, pcie_ar_dir / "EldenWifiNet17.late.o")
    pcie_members = sorted(p.name for p in pcie_ar_dir.iterdir() if p.is_file() and not p.name.startswith("__.SYMDEF"))
    new_pcie_ar = pcie_ar_dir / "libEldenPcie.a"
    run([str(LLVM_AR), "--format=darwin", "rcs", str(new_pcie_ar), *pcie_members], "pcie-ar-w52s5b", OUT, cwd=pcie_ar_dir)
    ar_replacements[pcie_arg] = new_pcie_ar
    print(f"[OK] Step 1: libEldenPcie.a rebuilt (sta={rebuilt_objs['Station.o'][:12]}, net17={rebuilt_objs['EldenWifiNet17.late.o'][:12]}, 0 FP/SIMD)")

    # ------------------------------------------------------------------
    # Step 2: Rebuild EldenNvtRuntime.o + NativeHidInput.late.o
    #         -> libNativeLegacyDisplay.late.a
    # ------------------------------------------------------------------
    disp_arg = next(s for s in w52s3_lcmd if s.startswith("-Wl,-force_load,") and s.endswith("/libNativeLegacyDisplay.late.a"))
    old_disp_ar = Path(disp_arg.split(",", 2)[2])
    touch_dir = WORKTREE / "drivers/EldenNvt36536"
    wake_dir = WORKTREE / "drivers/EldenWake"
    geni_dir = WORKTREE / "profiles/v91/reconstruction/cores/QcomGeniSpi"
    pen_src_dir = WORKTREE / "drivers/EldenPen"
    nvt_fw_dir = CLEAN_BT_BASE / "nvt"

    # 2a. EldenNvtRuntime.o
    TouchSource.EXPECTED = hashlib.sha256((touch_dir / "Runtime.cpp").read_bytes()).hexdigest()
    derived_rt = OUT / "EldenTouchRuntime.cpp"
    rt_bytes = TouchSource.derive()
    assert b"elden-dt2w-fix" in rt_bytes, "Missing elden-dt2w-fix"
    assert b"kDt2wActiveDoubleTapWindowMs=600u" in rt_bytes, "Missing DT2W 600ms window"
    assert b"kDt2wActiveTapSlopRaw=2500u" in rt_bytes, "Missing DT2W 2500 raw slop"
    assert b"pen_active=(packet[66]!=0u)" in rt_bytes, "Missing stylus 360Hz pen_active"
    assert b"elden_pen_native_packet" in rt_bytes, "Missing TouchSource pen hook"
    derived_rt.write_bytes(rt_bytes)
    old_rt_obj = OUT / "EldenNvtRuntime.old.o"
    old_rt_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_disp_ar), "EldenNvtRuntime.o"]))
    raw_rt_obj = OUT / "EldenNvtRuntime.raw.o"
    new_rt_obj = OUT / "EldenNvtRuntime.o"
    touch_inc = [pen_src_dir, touch_dir, wake_dir, geni_dir, WORKTREE / "package", WORKTREE / "soc/sm8750/include", nvt_fw_dir]
    compile_cxx_cc1(BASE_NATIVE, "/NativeHidInput.cpp", derived_rt, raw_rt_obj, touch_inc, OUT, "w52s5b-nvt-rt")
    if sections(raw_rt_obj).get("__DATA/__mod_init_func", 0):
        run([str(LLVM_OBJCOPY), "--remove-section=__DATA,__mod_init_func", str(raw_rt_obj), str(new_rt_obj)], "w52s5b-rt-strip", OUT)
    else:
        shutil.copy2(raw_rt_obj, new_rt_obj)
    assert sections(new_rt_obj).get("__DATA/__mod_init_func", 0) == 0
    assert_zero_fp_simd_obj(new_rt_obj, "EldenNvtRuntime.o")
    check_zero_fp_simd_diff(old_rt_obj, new_rt_obj, "EldenNvtRuntime.o")
    rt_nm = subprocess.check_output([str(LLVM_NM), str(new_rt_obj)], text=True)
    for sym in ("U _elden_nvt_set_pen_scan", "U _elden_pen_native_start", "U _elden_pen_native_packet"):
        assert sym in rt_nm, f"Missing {sym} in EldenNvtRuntime.o"
    rebuilt_objs["EldenNvtRuntime.o"] = sha_file(new_rt_obj)

    # 2b. NativeHidInput.late.o (zero-alloc penMergedSend reusing 80B touchReportBuffer)
    hid_text = NativeHidInputPen80B.derive_single_digitizer_hid_80b(ACTIVE_HID_SRC.read_text(encoding="utf-8"))
    assert "buffer->getCapacity()>=kTouchReportStylus" in hid_text, "Missing zero-alloc touchReportBuffer reuse in penMergedSend"
    new_hid_src = OUT / "NativeHidInput.cpp"
    new_hid_src.write_text(hid_text, encoding="utf-8")
    old_hid_obj = OUT / "NativeHidInput.late.old.o"
    old_hid_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_disp_ar), "NativeHidInput.late.o"]))
    hid_idx = next(i for i, j in enumerate(ncap["jobs"]) if j["file"].endswith("/NativeHidInput.cpp"))
    hcmd = list(nres[str(hid_idx)]["command"])
    if "-ivfsoverlay" in hcmd:
        hvi = hcmd.index("-ivfsoverlay") + 1
        hov = json.loads(Path(hcmd[hvi]).read_text(encoding="utf-8"))
        hov["fallthrough"] = True
        hov_p = OUT / "NativeHidInput.overlay.json"
        hov_p.write_text(json.dumps(hov), encoding="utf-8")
        hcmd[hvi] = str(hov_p)
    old_hsrc = next(x for x in hcmd if x.endswith("/NativeHidInput.cpp"))
    hcmd[hcmd.index(old_hsrc)] = str(new_hid_src)
    raw_hid_obj = OUT / "NativeHidInput.o"
    new_hid_obj = OUT / "NativeHidInput.late.o"
    hcmd[hcmd.index("-o") + 1] = str(raw_hid_obj)
    ins_h = hcmd.index("-cc1") + 1
    hcmd = hcmd[:ins_h] + ["-target-feature", "-neon", "-target-feature", "-fp-armv8"] + hcmd[ins_h:]
    run(hcmd, "w52s5b-hid-compile", OUT, cwd=disp_cwd, env=env)
    run([
        str(LLVM_OBJCOPY), "--remove-section=__DATA,__mod_init_func",
        "--globalize-symbol=__GLOBAL__sub_I_NativeHidInput.cpp",
        str(raw_hid_obj), str(new_hid_obj),
    ], "w52s5b-hid-late", OUT)
    assert sections(new_hid_obj).get("__DATA/__mod_init_func") is None
    assert_zero_fp_simd_obj(new_hid_obj, "NativeHidInput.late.o")
    check_zero_fp_simd_diff(old_hid_obj, new_hid_obj, "NativeHidInput.late.o")
    hid_nm = subprocess.check_output([str(LLVM_NM), str(new_hid_obj)], text=True)
    assert "_elden_pen_set_sink" in hid_nm and "__GLOBAL__sub_I_NativeHidInput.cpp" in hid_nm
    rebuilt_objs["NativeHidInput.late.o"] = sha_file(new_hid_obj)

    disp_ar_dir = OUT / "disp_ar"
    disp_ar_dir.mkdir()
    run([str(LLVM_AR), "x", str(old_disp_ar)], "disp-extract-w52s5b", OUT, cwd=disp_ar_dir)
    shutil.copy2(new_rt_obj, disp_ar_dir / "EldenNvtRuntime.o")
    shutil.copy2(new_hid_obj, disp_ar_dir / "NativeHidInput.late.o")
    disp_members = sorted(p.name for p in disp_ar_dir.iterdir() if p.is_file() and not p.name.startswith("__.SYMDEF"))
    new_disp_ar = disp_ar_dir / "libNativeLegacyDisplay.late.a"
    run([str(LLVM_AR), "--format=darwin", "rcs", str(new_disp_ar), *disp_members], "disp-ar-w52s5b", OUT, cwd=disp_ar_dir)
    ar_replacements[disp_arg] = new_disp_ar
    print(f"[OK] Step 2: libNativeLegacyDisplay.late.a rebuilt (rt={rebuilt_objs['EldenNvtRuntime.o'][:12]}, hid={rebuilt_objs['NativeHidInput.late.o'][:12]}, 0 FP/SIMD)")

    # ------------------------------------------------------------------
    # Step 3: Rebuild BtBridge.o (A-03 0x2035 guard) + NativeHost.o
    #         -> libEldenBluetooth.a
    # ------------------------------------------------------------------
    bt_arg = next(s for s in w52s3_lcmd if s.startswith("-Wl,-force_load,") and s.endswith("/libEldenBluetooth.a"))
    old_bt_ar = Path(bt_arg.split(",", 2)[2])
    for sub in ("drivers/EldenWifi", "drivers/EldenPcie", "drivers/EldenSmmu", "drivers/EldenBluetooth"):
        p_str = str(WORKTREE / sub)
        if p_str not in sys.path:
            sys.path.insert(0, p_str)
    import BridgeCompletion as bt_comp
    import BridgeSource as bt_bridge_src
    import DiscoverySource as bt_discovery_src
    import TransportTrace as bt_trace

    orig_complete = bt_bridge_src.complete
    def tolerant_complete(data: bytes) -> bytes:
        t = data.decode("utf-8")
        assert t.count(bt_comp.OLD) == 1
        return t.replace(bt_comp.OLD, bt_comp.NEW).encode("utf-8")
    bt_bridge_src.complete = tolerant_complete
    try:
        c_lf = (PAGANI_BT_DIR / "BtBridge.c").read_bytes().replace(b"\r\n", b"\n")
        h_lf = (PAGANI_BT_DIR / "BtBridge.h").read_bytes().replace(b"\r\n", b"\n")
        btb_prepared, btb_h_prepared = bt_bridge_src.prepare(c_lf, h_lf)
    finally:
        bt_bridge_src.complete = orig_complete

    def tolerant_native_init_bridge(original: bytes) -> bytes:
        line = b"    if (!status && f[1] == PbEvtCommandComplete && opcode == PbOpErroneousData) stack_ready(b, now);"
        assert original.count(line) == 1
        replacement = (
            b"    /* Native init completion or BLE/LE-ext scan completion (QcaBTType0) sets ready. */\n"
            b"    if (!status && f[1] == PbEvtCommandComplete &&\n"
            b"        (opcode == PbOpErroneousData || opcode == 0x2041u || opcode == 0x2042u ||\n"
            b"         opcode == 0x200bu || opcode == 0x200cu)) stack_ready(b, now);"
        )
        return original.replace(line, replacement)
    bt_discovery_src.previous_bridge = tolerant_native_init_bridge
    btb_bytes = bt_discovery_src.bridge(btb_prepared)
    assert b"le_mask_fix" in btb_bytes and b"le_mask_fix" in btb_h_prepared, "Missing W52-S5 BtBridge LE mask fix"
    assert b"cc2035" in btb_bytes, "Missing W52-S7 A-03 cc2035 guard in BtBridge.c"
    btb_c = OUT / "BtBridge.c"
    btb_c.write_bytes(btb_bytes)
    btb_h = OUT / "BtBridge.h"
    btb_h.write_bytes(btb_h_prepared)
    btb_row = units_json["BtBridge"]
    btb_cmd = list(btb_row["command"])
    btb_ov = json.loads(Path(btb_cmd[btb_cmd.index("-ivfsoverlay") + 1]).read_text())
    assert patch_overlay_file(btb_ov["roots"], "BtBridge.c", str(btb_c)) >= 1
    assert patch_overlay_file(btb_ov["roots"], "BtBridge.h", str(btb_h)) >= 1
    btb_ov_path = OUT / "BtBridge.overlay.json"
    btb_ov_path.write_text(json.dumps(btb_ov, indent=2) + "\n")
    new_btb_obj = OUT / "BtBridge.o"
    btb_cmd[btb_cmd.index("-ivfsoverlay") + 1] = str(btb_ov_path)
    btb_cmd[btb_cmd.index("-o") + 1] = str(new_btb_obj)
    ins_btb = btb_cmd.index("-cc1") + 1
    btb_cmd = btb_cmd[:ins_btb] + ["-target-feature", "-neon", "-target-feature", "-fp-armv8", "-fwarn-stack-size=512"] + btb_cmd[ins_btb:]
    run_capture_stack(btb_cmd, "bt-bridge-compile-w52s5b", OUT, cwd=CLEAN_BT_BASE / "units/working/BtBridge", env=env)
    old_btb_obj = OUT / "BtBridge.old.o"
    old_btb_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_bt_ar), "BtBridge.o"]))
    assert sections(new_btb_obj).get("__DATA/__mod_init_func", 0) == 0
    assert_zero_fp_simd_obj(new_btb_obj, "BtBridge.o")
    check_zero_fp_simd_diff(old_btb_obj, new_btb_obj, "BtBridge.o")
    rebuilt_objs["BtBridge.o"] = sha_file(new_btb_obj)

    bt_trace.HASHES["NativeHost.cpp"] = sha_file(WORKTREE / "drivers/EldenBluetooth/NativeHost.cpp")
    nh_bytes = bt_discovery_src.host()
    assert b"elden-bt-le-fix" in nh_bytes, "Missing W52-S5 elden-bt-le-fix in NativeHost.cpp"
    nh_cpp = OUT / "NativeHost.cpp"
    nh_cpp.write_bytes(nh_bytes)
    nh_row = units_json["NativeHost"]
    nh_cmd = list(nh_row["command"])
    nh_ov = json.loads(Path(nh_cmd[nh_cmd.index("-ivfsoverlay") + 1]).read_text())
    assert patch_overlay_file(nh_ov["roots"], "NativeHost.cpp", str(nh_cpp)) >= 1
    assert patch_overlay_file(nh_ov["roots"], "BtBridge.h", str(btb_h)) >= 1
    nh_ov_path = OUT / "NativeHost.overlay.json"
    nh_ov_path.write_text(json.dumps(nh_ov, indent=2) + "\n")
    new_nh_obj = OUT / "NativeHost.o"
    nh_cmd[nh_cmd.index("-ivfsoverlay") + 1] = str(nh_ov_path)
    nh_cmd[nh_cmd.index("-o") + 1] = str(new_nh_obj)
    ins_nh = nh_cmd.index("-cc1") + 1
    nh_cmd = nh_cmd[:ins_nh] + ["-target-feature", "-neon", "-target-feature", "-fp-armv8", "-fwarn-stack-size=512"] + nh_cmd[ins_nh:]
    run_capture_stack(nh_cmd, "bt-nativehost-compile-w52s5b", OUT, cwd=CLEAN_BT_BASE / "units/working/NativeHost", env=env)
    old_nh_obj = OUT / "NativeHost.old.o"
    old_nh_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_bt_ar), "NativeHost.o"]))
    assert sections(new_nh_obj).get("__DATA/__mod_init_func", 0) == 0
    assert_zero_fp_simd_obj(new_nh_obj, "NativeHost.o")
    check_zero_fp_simd_diff(old_nh_obj, new_nh_obj, "NativeHost.o")
    rebuilt_objs["NativeHost.o"] = sha_file(new_nh_obj)

    bt_ar_dir = OUT / "bt_ar"
    bt_ar_dir.mkdir()
    run([str(LLVM_AR), "x", str(old_bt_ar)], "bt-extract-w52s5b", OUT, cwd=bt_ar_dir)
    shutil.copy2(new_btb_obj, bt_ar_dir / "BtBridge.o")
    shutil.copy2(new_nh_obj, bt_ar_dir / "NativeHost.o")
    bt_members = sorted(p.name for p in bt_ar_dir.iterdir() if p.is_file() and not p.name.startswith("__.SYMDEF"))
    new_bt_ar = bt_ar_dir / "libEldenBluetooth.a"
    run([str(LLVM_AR), "--format=darwin", "rcs", str(new_bt_ar), *bt_members], "bt-ar-w52s5b", OUT, cwd=bt_ar_dir)
    ar_replacements[bt_arg] = new_bt_ar
    print(f"[OK] Step 3: libEldenBluetooth.a rebuilt (btb={rebuilt_objs['BtBridge.o'][:12]}, nh={rebuilt_objs['NativeHost.o'][:12]}, 0 FP/SIMD)")

    # ------------------------------------------------------------------
    # Step 4 (W52-S7 A-02): Rebuild BatteryRuntime.late.o -> libEldenPmicClient.a
    # ------------------------------------------------------------------
    pmic_arg = next(s for s in w52s3_lcmd if s.startswith("-Wl,-force_load,") and s.endswith("/libEldenPmicClient.a"))
    old_pmic_ar = Path(pmic_arg.split(",", 2)[2])
    bat_src = WORKTREE / "drivers/EldenPmicGlink/BatteryRuntime.cpp"
    raw_bat_obj = OUT / "BatteryRuntime.o"
    new_bat_obj = OUT / "BatteryRuntime.late.o"
    compile_cxx_cc1_stack(
        ncap, nres, "/BatteryRuntime.cpp", bat_src, raw_bat_obj,
        [bat_src.parent], OUT, "battery-runtime-compile-w52s5b", env, cwd=disp_cwd,
        allowed_funcs={"elden_battery_runtime_update"},
    )
    run([
        str(LLVM_OBJCOPY),
        "--remove-section=__DATA,__mod_init_func",
        "--globalize-symbol=__GLOBAL__sub_I_BatteryRuntime.cpp",
        str(raw_bat_obj), str(new_bat_obj),
    ], "battery-runtime-late-w52s5b", OUT)
    old_bat_obj = OUT / "BatteryRuntime.late.old.o"
    old_bat_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_pmic_ar), "BatteryRuntime.late.o"]))
    assert not any(k.endswith("/__mod_init_func") for k in sections(new_bat_obj))
    assert_zero_fp_simd_obj(new_bat_obj, "BatteryRuntime.late.o")
    check_zero_fp_simd_diff(old_bat_obj, new_bat_obj, "BatteryRuntime.late.o")
    bat_raw = new_bat_obj.read_bytes()
    assert b"ibus-ma=" in bat_raw and b"usb-mw=" in bat_raw, "Missing ibus-ma/usb-mw markers in BatteryRuntime.late.o"
    assert b"AdapterDetails" in bat_raw and b"SlowChargingReason" in bat_raw, "Missing A-02 markers in BatteryRuntime.late.o"
    rebuilt_objs["BatteryRuntime.late.o"] = sha_file(new_bat_obj)

    pmic_ar_dir = OUT / "pmic_ar"
    pmic_ar_dir.mkdir()
    run([str(LLVM_AR), "x", str(old_pmic_ar)], "pmic-extract-w52s5b", OUT, cwd=pmic_ar_dir)
    shutil.copy2(new_bat_obj, pmic_ar_dir / "BatteryRuntime.late.o")
    pmic_members = sorted(p.name for p in pmic_ar_dir.iterdir() if p.is_file() and not p.name.startswith("__.SYMDEF"))
    new_pmic_ar = pmic_ar_dir / "libEldenPmicClient.a"
    run([str(LLVM_AR), "--format=darwin", "rcs", str(new_pmic_ar), *pmic_members], "pmic-ar-w52s5b", OUT, cwd=pmic_ar_dir)
    ar_replacements[pmic_arg] = new_pmic_ar
    print(f"[OK] Step 4: libEldenPmicClient.a rebuilt (bat={rebuilt_objs['BatteryRuntime.late.o'][:12]}, 0 FP/SIMD)")

    # ------------------------------------------------------------------
    # Step 5 (W52-S7 A-04): Rebuild ShengUfs.o -> libShengUfs.a
    # ------------------------------------------------------------------
    ufs_arg = next(s for s in w52s3_lcmd if s.startswith("-Wl,-force_load,") and s.endswith("/libShengUfs.a"))
    old_ufs_ar = Path(ufs_arg.split(",", 2)[2])
    ufs_src_dir = OUT / "ufs_src"
    shutil.copytree(WAVE45S1_WORK / "kernel/ufs_src", ufs_src_dir)
    shutil.copy2(WORKTREE / "profiles/v91/sources/usb/Dwc3.h", ufs_src_dir / "Dwc3.h")
    shutil.copy2(WORKTREE / "profiles/v91/sources/usb/Dwc3.c", ufs_src_dir / "Dwc3.c")
    shutil.copy2(WORKTREE / "profiles/v91/sources/usb/EldenKdpNet.c", ufs_src_dir / "EldenKdpNet.c")
    shutil.copy2(WORKTREE / "scripts/driver-patches/EldenUsbDebugXnu.inc", ufs_src_dir / "EldenUsbDebugXnu.inc")
    assert "native_ufs_store_write_cached" in (WORKTREE / "scripts/driver-patches/EldenDataStore.inc").read_text(encoding="utf-8")

    # Apply slot-aware A-04 doorbell re-check in ufs_src/EldenUfsCompletion.inc
    ufs_comp_path = ufs_src_dir / "EldenUfsCompletion.inc"
    ufs_comp_text = ufs_comp_path.read_text(encoding="utf-8")
    ufs_comp_text = replace_once(
        ufs_comp_text,
        "    if(eldenUfsGeneration(slot)!=seen||!eldenUfsIrqRunning()){\n",
        "    if(eldenUfsGeneration(slot)!=seen||!eldenUfsIrqRunning()||!(read32(gHost.hc,0x58)&gSlotGeom[slot].bit)){\n",
        "ufs-a04-slot-aware-doorbell-recheck",
    )
    ufs_comp_path.write_text(ufs_comp_text, encoding="utf-8")

    ufs_files = {p.name: str(p) for p in ufs_src_dir.iterdir() if p.is_file()}
    ufs_cwd = CLEAN_BT_BASE / "units/working/ShengUfs"
    if not ufs_cwd.exists():
        ufs_cwd = OUT
    ufs_idx = next(i for i, j in enumerate(ncap["jobs"]) if j["file"].endswith("/NativeUfs.cpp"))
    ufs_cmd = list(nres[str(ufs_idx)]["command"])
    ufs_ov = json.loads(Path(ufs_cmd[ufs_cmd.index("-ivfsoverlay") + 1]).read_text())
    patch_vfs_overlay(ufs_ov, ufs_files)
    ufs_ov_p = OUT / "ShengUfs.overlay.json"
    ufs_ov_p.write_text(json.dumps(ufs_ov))
    new_ufs_obj = OUT / "ShengUfs.o"
    ufs_cmd[ufs_cmd.index("-ivfsoverlay") + 1] = str(ufs_ov_p)
    ufs_cmd[ufs_cmd.index("-o") + 1] = str(new_ufs_obj)
    ins_ufs = ufs_cmd.index("-cc1") + 1
    ufs_cmd = ufs_cmd[:ins_ufs] + [
        *MACRO_PREFIX_FLAGS,
        "-D", "ELDEN_DATA_STORE=1",
        "-I", str(ufs_src_dir),
        "-I", str(WORKTREE / "drivers/EldenUfsQueue"),
        "-I", str(WORKTREE / "drivers/EldenUfsQueue/upstream"),
        "-I", str(WORKTREE / "drivers/EldenUfsIdle"),
        "-I", str(WORKTREE / "drivers/EldenUfsWait"),
        "-I", str(WORKTREE / "drivers/EldenSmmu"),
        "-I", str(WORKTREE / "drivers/EldenStorageMedium"),
        "-I", str(STAGE6),
        "-I", str(WORKTREE / "scripts/driver-patches"),
        "-I", str(WORKTREE / "drivers/EldenUsbXdci"),
        *macro_prefix_flags(WORKTREE),
        "-I", str(REPO / "scripts/driver-patches"),
        "-I", str(REPO / "drivers"),
        "-I", str(REPO / "package"),
        "-target-feature", "-neon", "-target-feature", "-fp-armv8",
        "-fwarn-stack-size=512",
    ] + ufs_cmd[ins_ufs:]
    run(ufs_cmd, "shengufs-compile-w52s5b", OUT, cwd=ufs_cwd, env=env)
    PREEXISTING_UFS_STACK_FUNCS = {
        "elden_ufs_prdt_build",
        "NativeUfs::adoptAndRead(unsigned int)",
        "(anonymous namespace)::hostRead4k(unsigned char, unsigned long long, unsigned int, void*)",
        "native_ufs_progress_text",
        "formatUfsRootDiagnostics(char*, unsigned long, UfsRootDiagnostics const&, char const*, char const*)",
        "eldenUsbPump(bool)",
        "eldenUsbPump(bool, dwc3_snapshot*)",
        "NativeUfs::start(IOService*)",
        "(anonymous namespace)::nativeBuildPrds(void const*, unsigned long long, (anonymous namespace)::UfsPrd*)",
        "eldenSmpGuardWorker(void*, int)",
        "eldenSmpHoldWindow(unsigned int)",
    }
    check_stack_warnings(OUT / "shengufs-compile-w52s5b.log", "ShengUfs.o", PREEXISTING_UFS_STACK_FUNCS)
    old_ufs_obj = OUT / "ShengUfs.old.o"
    old_ufs_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_ufs_ar), "ShengUfs.o"]))
    assert sections(new_ufs_obj).get("__DATA/__mod_init_func", 0) == sections(old_ufs_obj).get("__DATA/__mod_init_func", 0)
    assert_zero_fp_simd_obj(new_ufs_obj, "ShengUfs.o")
    check_zero_fp_simd_diff(old_ufs_obj, new_ufs_obj, "ShengUfs.o")
    ufs_nm = subprocess.check_output([str(LLVM_NM), "-g", str(new_ufs_obj)], text=True)
    assert "_native_ufs_store_write_cached" in ufs_nm and "_native_data_persist_cached_writes" in ufs_nm
    rebuilt_objs["ShengUfs.o"] = sha_file(new_ufs_obj)

    ufs_ar_dir = OUT / "ufs_ar"
    ufs_ar_dir.mkdir()
    run([str(LLVM_AR), "x", str(old_ufs_ar)], "ufs-extract-w52s5b", OUT, cwd=ufs_ar_dir)
    shutil.copy2(new_ufs_obj, ufs_ar_dir / "ShengUfs.o")
    ufs_members = sorted(p.name for p in ufs_ar_dir.iterdir() if p.is_file() and not p.name.startswith("__.SYMDEF"))
    new_ufs_ar = ufs_ar_dir / "libShengUfs.a"
    run([str(LLVM_AR), "--format=darwin", "rcs", str(new_ufs_ar), *ufs_members], "ufs-ar-w52s5b", OUT, cwd=ufs_ar_dir)
    ar_replacements[ufs_arg] = new_ufs_ar
    print(f"[OK] Step 5: libShengUfs.a rebuilt (ufs={rebuilt_objs['ShengUfs.o'][:12]}, 0 FP/SIMD)")

    # ------------------------------------------------------------------
    # Step 6 (W52-S7 A-06): Rebuild BacklightRuntime.late.o (8ms 120Hz fade)
    #                       -> libEldenBacklight.a (via SharedBusSource)
    # ------------------------------------------------------------------
    bl_arg = next(s for s in w52s3_lcmd if s.startswith("-Wl,-force_load,") and s.endswith("/libEldenBacklight.a"))
    old_bl_ar = Path(bl_arg.split(",", 2)[2])
    bl_dir = OUT / "backlight"
    bl_gen = bl_dir / "gen"
    bl_gen.mkdir(parents=True)
    spec_sb = importlib.util.spec_from_file_location("cam_shared_bus", WORKTREE / "drivers/EldenCamera/SharedBusSource.py")
    sbus_mod = importlib.util.module_from_spec(spec_sb)
    assert spec_sb.loader is not None
    spec_sb.loader.exec_module(sbus_mod)
    sbus_data, _ = sbus_mod.derive("pd-power")

    bl_cpp = sbus_data["BacklightRuntime.cpp"]
    bl_cpp = replace_once(
        bl_cpp,
        "    volatile unsigned requests=0;\n    EldenBlFade fade={};",
        "    volatile unsigned requests=0;\n"
        "    unsigned transientErrors=0;\n"
        "    volatile bool closed=false;\n"
        "    volatile bool displayOff=false;\n"
        "    volatile bool displayChanged=false;\n"
        "    uint16_t savedLevel=1597;\n"
        "    EldenBlFade fade={};",
        "BacklightRuntime fields",
    )
    bl_cpp = replace_once(
        bl_cpp,
        "        if(armLock){IOSimpleLockLock(armLock);__atomic_store_n(&running,false,__ATOMIC_RELEASE);IOSimpleLockUnlock(armLock);}",
        "        if(armLock){IOSimpleLockLock(armLock);__atomic_store_n(&running,false,__ATOMIC_RELEASE);__atomic_store_n(&closed,true,__ATOMIC_RELEASE);IOSimpleLockUnlock(armLock);}",
        "BacklightRuntime cleanup closed",
    )
    bl_tick_old = (
        "    static void tick(OSObject *owner,IOTimerEventSource *){\n"
        "        auto self=static_cast<EldenBacklight *>(owner);\n"
        "        if(!__atomic_load_n(&self->running,__ATOMIC_ACQUIRE))return;\n"
        "        uint64_t r=__atomic_exchange_n(&self->request,0ull,__ATOMIC_ACQ_REL),now=now_us(nullptr)/1000;\n"
        "        if(r>>63)elden_bl_fade_begin(&self->fade,r,self->context->chip.level,now);\n"
        "        unsigned level=elden_bl_fade_level(&self->fade,now);\n"
        "        bool changed=level!=self->context->chip.level;\n"
        "        int rc=applyLevel(self->context,level);\n"
        "        if(rc){\n"
        "            __atomic_store_n(&self->running,false,__ATOMIC_RELEASE);\n"
        "            self->setProperty(\"EldenBacklightError\",(uint32_t)rc,32);\n"
        "            report(\"\\nELDEN_BACKLIGHT brightness failed=%d platform=%d quarantine=%u last-confirmed=%u\\n\",\n"
        "                rc,self->context->platform.error,self->context->platform.quarantined,self->context->chip.level);return;\n"
        "        }\n"
        "        if(changed)self->publish(self->context->chip.level);\n"
        "        if(r>>63)report(\"\\nELDEN_BACKLIGHT request=%u goal=%u fade-ms=%u actual=%u\\n\",\n"
        "            __atomic_load_n(&self->requests,__ATOMIC_RELAXED),self->fade.to,self->fade.ms,self->context->chip.level);\n"
        "        if(level!=self->fade.to)self->arm(16);\n"
        "    }"
    )
    bl_tick_new = (
        "    static void tick(OSObject *owner,IOTimerEventSource *){\n"
        "        auto self=static_cast<EldenBacklight *>(owner);\n"
        "        if(stopping()||__atomic_load_n(&self->closed,__ATOMIC_ACQUIRE)||!self->context)return;\n"
        "        bool off=__atomic_load_n(&self->displayOff,__ATOMIC_ACQUIRE);\n"
        "        bool dispEvt=__atomic_exchange_n(&self->displayChanged,false,__ATOMIC_ACQ_REL);\n"
        "        if(!__atomic_load_n(&self->running,__ATOMIC_ACQUIRE)){\n"
        "            if(off && !self->context->platform.quarantined){\n"
        "                int fb=elden_aw99706_force_blank(&self->context->chip);\n"
        "                unsigned reg0d=(unsigned)(self->context->chip.led_config|(self->context->chip.enabled?0x80u:0u));\n"
        "                report(\"\\nELDEN_BACKLIGHT display-power on=0 level=0 saved=%u reg0d=%02x rc=%d force-blank=1\\n\",\n"
        "                    self->savedLevel,reg0d,fb);\n"
        "            }\n"
        "            return;\n"
        "        }\n"
        "        uint64_t r=__atomic_exchange_n(&self->request,0ull,__ATOMIC_ACQ_REL),now=now_us(nullptr)/1000;\n"
        "        if(r>>63){\n"
        "            unsigned startLevel=off?self->savedLevel:self->context->chip.level;\n"
        "            elden_bl_fade_begin(&self->fade,r,startLevel,now);\n"
        "        }\n"
        "        unsigned logicalLevel=elden_bl_fade_level(&self->fade,now);\n"
        "        if(self->fade.to>0)self->savedLevel=(uint16_t)self->fade.to;\n"
        "        if(dispEvt && !off && logicalLevel==0){\n"
        "            unsigned restore=self->savedLevel?self->savedLevel:(self->context->original?self->context->original:1597u);\n"
        "            self->fade.from=self->fade.to=(uint16_t)restore;\n"
        "            self->fade.ms=0;\n"
        "            logicalLevel=restore;\n"
        "        }\n"
        "        unsigned level=off?0u:logicalLevel;\n"
        "        bool changed=level!=self->context->chip.level || (level==0 && self->context->chip.enabled);\n"
        "        int rc=applyLevel(self->context,level);\n"
        "        if(rc){\n"
        "            if(!self->context->platform.quarantined && (rc==EldenBlFault || rc==EldenBlVerify) && self->transientErrors<8u){\n"
        "                ++self->transientErrors;\n"
        "                self->context->chip.failed=false;\n"
        "                self->context->chip.ready=true;\n"
        "                report(\"\\nELDEN_BACKLIGHT wake-retry n=%u rc=%d level=%u last=%u\\n\",\n"
        "                    self->transientErrors,rc,level,self->context->chip.level);\n"
        "                self->arm(32);\n"
        "                return;\n"
        "            }\n"
        "            if(off && !self->context->platform.quarantined){\n"
        "                int fb=elden_aw99706_force_blank(&self->context->chip);\n"
        "                unsigned reg0d=(unsigned)(self->context->chip.led_config|(self->context->chip.enabled?0x80u:0u));\n"
        "                report(\"\\nELDEN_BACKLIGHT display-power on=0 level=0 saved=%u reg0d=%02x rc=%d force-blank=1\\n\",\n"
        "                    self->savedLevel,reg0d,fb);\n"
        "            }\n"
        "            __atomic_store_n(&self->running,false,__ATOMIC_RELEASE);\n"
        "            self->setProperty(\"EldenBacklightError\",(uint32_t)rc,32);\n"
        "            report(\"\\nELDEN_BACKLIGHT brightness failed=%d platform=%d quarantine=%u last-confirmed=%u\\n\",\n"
        "                rc,self->context->platform.error,self->context->platform.quarantined,self->context->chip.level);return;\n"
        "        }\n"
        "        self->transientErrors=0;\n"
        "        if(dispEvt){\n"
        "            unsigned reg0d=(unsigned)(self->context->chip.led_config|(self->context->chip.enabled?0x80u:0u));\n"
        "            report(\"\\nELDEN_BACKLIGHT display-power on=%u level=%u saved=%u reg0d=%02x rc=%d\\n\",\n"
        "                off?0u:1u,self->context->chip.level,self->savedLevel,reg0d,rc);\n"
        "        }\n"
        "        if(changed)self->publish(self->context->chip.level);\n"
        "        if(r>>63)report(\"\\nELDEN_BACKLIGHT request=%u goal=%u fade-ms=%u actual=%u\\n\",\n"
        "            __atomic_load_n(&self->requests,__ATOMIC_RELAXED),self->fade.to,self->fade.ms,self->context->chip.level);\n"
        "        if(!off && logicalLevel!=self->fade.to)self->arm(8);\n"
        "    }"
    )
    bl_cpp = replace_once(bl_cpp, bl_tick_old, bl_tick_new, "BacklightRuntime tick (wave41s3 + A-06 8ms fade)")
    bl_cpp = replace_once(
        bl_cpp,
        "        fade.from=fade.to=context->chip.level;\n",
        "        fade.from=fade.to=context->chip.level;\n"
        "        savedLevel=context->chip.level?context->chip.level:(uint16_t)(context->original?context->original:1597u);\n",
        "BacklightRuntime start savedLevel",
    )
    bl_cpp = replace_once(
        bl_cpp,
        "    void stop(IOService *provider) override{cleanup();IOService::stop(provider);}",
        "    IOReturn callPlatformFunction(const OSSymbol *functionName,bool waitForFunction,void *param1,void *param2,void *param3,void *param4) override{\n"
        "        if(functionName && functionName->isEqualTo(\"EldenBacklightDisplay\")){\n"
        "            if(stopping()||__atomic_load_n(&closed,__ATOMIC_ACQUIRE))return kIOReturnNotReady;\n"
        "            bool on=(uintptr_t)param1!=0;\n"
        "            bool wantOff=!on;\n"
        "            bool prevOff=__atomic_exchange_n(&displayOff,wantOff,__ATOMIC_ACQ_REL);\n"
        "            if(prevOff!=wantOff){\n"
        "                __atomic_store_n(&displayChanged,true,__ATOMIC_RELEASE);\n"
        "                if(armLock){\n"
        "                    IOSimpleLockLock(armLock);\n"
        "                    if(!__atomic_load_n(&closed,__ATOMIC_ACQUIRE) && timer && (__atomic_load_n(&running,__ATOMIC_ACQUIRE) || wantOff))timer->setTimeoutMS(1);\n"
        "                    IOSimpleLockUnlock(armLock);\n"
        "                }\n"
        "            }\n"
        "            return kIOReturnSuccess;\n"
        "        }\n"
        "        return IOService::callPlatformFunction(functionName,waitForFunction,param1,param2,param3,param4);\n"
        "    }\n"
        "    void stop(IOService *provider) override{cleanup();IOService::stop(provider);}",
        "BacklightRuntime callPlatformFunction",
    )
    bl_cpp = replace_once(
        bl_cpp,
        "        if(mode>=4)delay=5000;\n",
        "        if(mode>=4)delay=0;\n",
        "BacklightRuntime ebl=6 initial delay 5000->0",
    )
    bl_cpp = replace_once(
        bl_cpp,
        "        const unsigned times[]={100,1000,2000,4000,8000};unsigned previous=0;\n"
        "        for(unsigned n=0;n<sizeof(times)/sizeof(times[0]);++n){\n"
        "            if(!sleepChecked(times[n]-previous)){dispose(c);return;}previous=times[n];\n",
        "        const unsigned times[]={100,1000,2000,4000,8000};\n"
        "        for(unsigned n=0;n<sizeof(times)/sizeof(times[0]);++n){\n"
        "            if(!sleepChecked(50)){dispose(c);return;}\n",
        "BacklightRuntime ebl=6 settled-trial sleep 8000ms->5x50ms",
    )
    assert "if(!off && logicalLevel!=self->fade.to)self->arm(8);" in bl_cpp
    assert "self->arm(16);" not in bl_cpp

    sbus_data["BacklightRuntime.cpp"] = bl_cpp
    for fname, content in sbus_data.items():
        (bl_gen / fname).write_text(content, encoding="utf-8")

    bl_incs = [
        bl_gen,
        WORKTREE / "drivers/EldenBacklight",
        WORKTREE / "profiles/v91/sources/backlight",
        WORKTREE / "profiles/v91/sources/backlight-generated",
        WORKTREE / "drivers/EldenPmicGlink",
        WORKTREE / "drivers/EldenCamera",
        WORKTREE / "package",
        WORKTREE / "soc/sm8750/include",
    ]
    bl_raw_o = bl_dir / "BacklightRuntime.raw.o"
    bl_late_o = bl_dir / "BacklightRuntime.late.o"
    compile_cxx_cc1(
        BASE_NATIVE, "/NativeHidInput.cpp",
        bl_gen / "BacklightRuntime.cpp", bl_raw_o,
        bl_incs, bl_dir, "bl-BacklightRuntime-w52s5b",
    )
    run([
        str(LLVM_OBJCOPY),
        "--remove-section=__DATA,__mod_init_func",
        "--globalize-symbol=__GLOBAL__sub_I_BacklightRuntime.cpp",
        str(bl_raw_o), str(bl_late_o),
    ], "bl-objcopy-w52s5b", bl_dir)
    old_bl_obj = bl_dir / "BacklightRuntime.late.old.o"
    old_bl_obj.write_bytes(subprocess.check_output([str(LLVM_AR), "p", str(old_bl_ar), "BacklightRuntime.late.o"]))
    verify_scalar_no_init(bl_late_o, bl_dir, "BacklightRuntime.late.o")
    assert_zero_fp_simd_obj(bl_late_o, "BacklightRuntime.late.o")
    check_zero_fp_simd_diff(old_bl_obj, bl_late_o, "BacklightRuntime.late.o")
    bl_late_bytes = bl_late_o.read_bytes()
    assert b"EldenBacklightDisplay" in bl_late_bytes and b"ELDEN_BACKLIGHT display-power" in bl_late_bytes
    rebuilt_objs["BacklightRuntime.late.o"] = sha_file(bl_late_o)

    bl_ar_dir = bl_dir / "ar"
    bl_ar_dir.mkdir()
    run([str(LLVM_AR), "x", str(old_bl_ar)], "bl-extract-w52s5b", bl_dir, cwd=bl_ar_dir)
    shutil.copy2(bl_late_o, bl_ar_dir / "BacklightRuntime.late.o")
    bl_members = sorted(p.name for p in bl_ar_dir.iterdir() if p.is_file() and not p.name.startswith("__.SYMDEF"))
    new_bl_ar = bl_dir / "libEldenBacklight.a"
    run([str(LLVM_AR), "--format=darwin", "rcs", str(new_bl_ar), *bl_members], "bl-ar-w52s5b", bl_dir, cwd=bl_ar_dir)
    ar_replacements[bl_arg] = new_bl_ar
    print(f"[OK] Step 6: libEldenBacklight.a rebuilt (bl={rebuilt_objs['BacklightRuntime.late.o'][:12]}, 0 FP/SIMD)")

    # ------------------------------------------------------------------
    # Step 7: Relink native.macho -> Prelink 30/30 -> Entry -> FAT16 -> AVB
    # ------------------------------------------------------------------
    assert len(ar_replacements) == 6, f"Expected 6 archive replacements, got {len(ar_replacements)}"
    lcmd = [f"-Wl,-force_load,{ar_replacements[s]}" if s in ar_replacements else s for s in w52s3_lcmd]
    native_k = OUT / "native.macho"
    lcmd[lcmd.index("-o") + 1] = str(native_k)
    (OUT / "link_cmd.json").write_text(json.dumps(lcmd, indent=2) + "\n", encoding="utf-8")
    run(lcmd, "relink-w52s5b", OUT, env=env)

    new_mod_init = mod_init_size(native_k)
    assert new_mod_init == 824, f"__mod_init_func={new_mod_init} != 824"
    print(f"[OK] Relinked native.macho: __mod_init_func={new_mod_init}")

    orig_meta = json.loads((STAGE6 / "kernel.json").read_text(encoding="utf-8"))
    plan = json.loads((WORKTREE / "profiles/v91/image-build/plan.json").read_text(encoding="utf-8"))["prelink"]
    pre = [
        sys.executable, str(PRELINK_TOOL / "emit_prelink.py"),
        "--kernel", str(native_k),
        "--prelinked", str(ORIG_KC),
        "--slide=" + str(orig_meta["slide"]),
        "--output", str(OUT / "kernel.macho"),
    ]
    for n in plan["roots"]:
        pre += ["--root", n]
    for n in plan["early-security-initializers" if "early-security-initializers" in plan else "early_security_initializers"]:
        pre += ["--early-security-init", n]
    run(pre, "prelink-w52s5b", OUT, OUT)
    meta = json.loads((OUT / "kernel.json").read_text(encoding="utf-8"))
    prelink_ok = verify_original_executables(OUT / "kernel.macho", meta, orig_meta["original_executable_sha256"])
    assert prelink_ok == 30, f"prelink_ok={prelink_ok} != 30"

    entry_dir = WORK / "entry"
    run([
        sys.executable, str(WORKTREE / "tools/prepare_v91_entry.py"),
        "--kernel", str(OUT / "kernel.macho"),
        "--plan", str(OUT / "kernel.json"),
        "--output", str(entry_dir),
        "--clang", str(CLANG),
    ], "entry-w52s5b", OUT, WORK)
    entry_k = entry_dir / "kernel.macho"

    ek_bytes = entry_k.read_bytes()
    shim = BOOTSHIM_84M.read_bytes()
    uefi_bytes = UEFI_EARLYWDT_FD.read_bytes()
    w52s3_raw = WAVE52S3_IMG.read_bytes()
    w52s3_ksize = struct.unpack_from("<I", w52s3_raw, 8)[0]
    w52s3_decomp = gzip.decompress(w52s3_raw[4096:4096 + w52s3_ksize])
    w52s3_fat = Fat(w52s3_decomp[w52s3_decomp.find(b"ELDENRAM   ") - 43:])
    adt_bytes = w52s3_fat.read("EFI/UniXNU/Payloads/kernel.macho.adt")
    trust_bytes = w52s3_fat.read("EFI/UniXNU/Payloads/kernel.macho.trustcache")
    gpuaddon_bytes = w52s3_fat.read("EFI/UniXNU/Payloads/kernel.macho.gpuaddon")

    loader_path = INPUTS / "boot-assets/EldenPayloadLoader.efi"
    data_path = STAGE6_FILES / "Payloads/data.packed"
    stock_boot = INPUTS / "signing/stock-boot.img"
    avbtool = INPUTS / "signing/avbtool.py"
    key_path = INPUTS / "signing/signing-key.pem"
    verify_loader(loader_path)
    meta_avb = metadata(stock_boot)

    s6_toml = (STAGE6_FILES / "unixnu.toml").read_text(encoding="utf-8")
    s6_sessions = re.findall(r"elden-debug-session=([0-9a-f]{16})", s6_toml)
    base_template = s6_toml.replace(s6_sessions[0], "@SESSION@")
    old_args = re.search(r'^args\s*=\s*"([^"]+)"', base_template, re.M).group(1)
    old_title = re.search(r'^title\s*=\s*"([^"]+)"', base_template, re.M).group(1)
    trim_w39 = set(TRIM_FLAGS) | {"elden-battery-current", "eca", "elden-camera"} | BUILTIN_BOOT_ARG_KEYS
    kept = [t for t in old_args.split() if t.partition("=")[0] not in trim_w39]
    for i, t in enumerate(kept):
        if t == "sheng-vsync=60":
            kept[i] = "sheng-vsync=120"
        elif t in COMPACT_FLAGS:
            kept[i] = COMPACT_FLAGS[t]
    kept = [t for t in kept if t.partition("=")[0] != "eca"]

    title = "FullStack-Wave52s5b+S7 (DT2W-lift + Pen360-0alloc + WiFi-REO8 + BT2035 + UFS-A04 + Batt-A02 + BL8ms + no-lc)"
    new_args = " ".join(kept + [
        "sh=600", "elden-gpu", f"elden-gpu-hz={TARGET_GPU_HZ}",
        "sheng-gpu-addon", "ecp=4", "m2v-lazy-staging=0",
        "elden-early-wdt=1", "elden-tear-wait=1", f"erto={RTC_OFFSET_SEC}",
        "elden-ui-replay=1", "elden-frame-preview=1", "elden-buttons=1", "dsc=2",
        "elden-dt2w=1", "elden-touch-fast=1",
        "epn=1", "elden-video=1", "dswb=1",
        "elden-dt2w-fix=1", "elden-wifi-rejoin=1", "elden-bt-le-fix=1",
        "no-lc=1",
    ])
    tokens = prune_builtin_boot_args(new_args.split())
    assert "no-lc=1" in tokens, "no-lc=1 must not be pruned"
    assert not any(t.startswith("elden-audio=1") or t.startswith("efcc=1") or t.startswith("elden-dpu-panel-off=1") for t in tokens)
    new_args = " ".join(tokens)
    boot_args_bytes = len(new_args.replace("@SESSION@", "0" * 16).encode())
    assert boot_args_bytes <= 1023, f"boot_args_bytes={boot_args_bytes}"

    template = (
        base_template
        .replace(f'args = "{old_args}"', f'args = "{new_args}"', 1)
        .replace(f'title = "{old_title}"', f'title = "{title}"', 1)
    )
    identity = (
        ek_bytes + template.encode() + adt_bytes
        + hashlib.sha256(trust_bytes).digest() + hashlib.sha256(gpuaddon_bytes).digest()
        + hashlib.sha256(shim).digest()
    )
    for p in (UEFI_EARLYWDT_FD, loader_path, data_path):
        identity += bytes.fromhex(sha_file(p))
    session = hashlib.sha256(identity).hexdigest()[:16]
    menu = template.replace("@SESSION@", session)

    fat_img = build_fat16_84m({
        "EFI/UniXNU/EldenPayloadLoader.efi": loader_path.read_bytes(),
        "EFI/UniXNU/unixnu.toml": menu.encode("utf-8"),
        "EFI/UniXNU/Payloads/kernel.macho": ek_bytes,
        "EFI/UniXNU/Payloads/data.packed": data_path.read_bytes(),
        "EFI/UniXNU/Payloads/kernel.macho.trustcache": trust_bytes,
        "EFI/UniXNU/Payloads/kernel.macho.adt": adt_bytes,
        "EFI/UniXNU/Payloads/kernel.macho.gpuaddon": gpuaddon_bytes,
    })
    free_bytes, _ = fat16_free_bytes(fat_img)
    assert free_bytes >= int(1.5 * 1024 * 1024), f"FAT16 free {free_bytes} < 1.5 MiB"

    spec = json.loads((PROFILE / "android-header.json").read_text(encoding="utf-8"))
    compressed = gzip.compress(shim + uefi_bytes + fat_img, mtime=0)
    header = bytearray(4096)
    header[:8] = b"ANDROID!"
    for off, k in [(12, "ramdisk_size"), (16, "os_version"), (20, "header_size"), (40, "header_version"), (1580, "signature_size")]:
        struct.pack_into("<I", header, off, spec[k])
    struct.pack_into("<I", header, 8, len(compressed))
    header[44:44 + len(spec["cmdline"].encode())] = spec["cmdline"].encode()
    boot = bytes(header) + compressed
    boot += bytes(-len(boot) % 4096)
    signed = WORK / "boot-signed-fullstack-wave52s5b.img"
    signed.write_bytes(boot)
    cmd = [
        sys.executable, str(avbtool), "add_hash_footer",
        "--image", str(signed), "--partition_name", "boot", "--partition_size", "100663296",
        "--algorithm", "SHA256_RSA4096", "--key", str(key_path),
        "--rollback_index", "1738713600", "--salt", meta_avb["hashes"]["boot"][1].hex(),
    ]
    for k, v in meta_avb["props"].items():
        cmd += ["--prop", f"{k}:{v}"]
    subprocess.run(cmd, check=True)

    out_img = OUT_WIN / "boot-signed-fullstack-wave52s5b.img"
    shutil.copyfile(signed, out_img)
    checked = check_image(out_img, "boot_a")
    assert checked.index == 1738713600 and checked.location == 0 and checked.bytes == 100663296
    verify_earlywdt_uefi_fd(UEFI_EARLYWDT_FD)
    out_sha = sha_file(out_img)

    summary = {
        "image": str(out_img),
        "session": session,
        "sha256": out_sha,
        "boot_args_bytes": boot_args_bytes,
        "boot_args": new_args.replace("@SESSION@", session),
        "mod_init_func": new_mod_init,
        "prelink_ok": prelink_ok,
        "fat16_free_bytes": free_bytes,
        "avb": {"rollback_index": checked.index, "footer_location": checked.location, "bytes": checked.bytes},
        "rebuilt_objects": rebuilt_objs,
    }
    (OUT / "summary-wave52s5b.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"[PASS] boot-signed-fullstack-wave52s5b.img: SESSION={session} SHA256={out_sha} boot_args={boot_args_bytes}/1023B FAT16_free={free_bytes/(1024*1024):.2f}MiB __mod_init_func={new_mod_init} prelink={prelink_ok}/30")


if __name__ == "__main__":
    main()
