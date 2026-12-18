#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S27 + elden-appregd H26 + bench-s25),
and AVB-sign [H26]-110g (Goal 4 Final Outstanding Sweep + Human Feedback Fixes) in WSL Ubuntu-22.04.

Net Deltas stacked cleanly on top of [H25]-110g:
  1. Userspace Metal — CiscoMac W51-S27 (CDHash=a733333db15a5b697a7ae8c9addd41e2c7533f1a):
     - supportsExtendedXR10Formats = NO -> eliminates 61x AegirPoster unmapped_fmt mtlFmt=555 crashes
       (fixes #0 boot Lock Screen blank-flash stall, #3 Settings/Safari black top-bar rectangles & App
       Switcher black wallpaper).
     - descriptors_a740.cpp format_default_swizzle: add NM_FMT_YCBCR_420V/420F/P010 -> {Z, X, Y, ONE}
       (fixes #8 YouTube/WebKit video wrong colors).
     - NativeAdrenoMetalV2.mm: copy _rot* shadow state in newTextureView + canonicalize rotation read-sync,
       write-dirty, and flush on root texture + add ChronoCore to 1x single-sample list (fixes #2/#4
       landscape widget 4-corner bleed & 90-deg portrait frame flashes).
     - air_to_nir_cabi.h / air_cache.cpp: NM_AIR_MAX_BRANCHSTACK=64 guard (FoXLinne 34db8dff / G3-01).
  2. Userspace App Registration — CiscoMac elden-appregd H26 (CDHash=0f46197dd6f241e633f639e326cfea104fa490ae):
     - Adds /Applications direct repair scan so built-in apps unioned by ELDEN_STAGED_UNION register
       with lsd even when Data hides /private/var/staged_system_apps.
  3. Kernel XNU kern_exec.o (Job 584, 0-UBSAN, 0 FP/SIMD, mod_init_size=0):
     - Merge org.unixnu.elden.appregd into signed /System/Library/xpc/launchd.plist (ProcessType=Background,
       UserName=mobile, RunAtLoad=true) via bit-exact Phase15LaunchSource.sign_detached_adhoc and update
       EldenWifiServiceAssets.h + kernel.macho.trustcache (fixes #1/#7 built-in apps & widgets!).
     - Add /usr/libexec/elden-appregd (exact CDHash) to elden_gpu_owner_launch in EldenIconCpuCommon.inc
       and emit one-line ELDEN_APPREGD_LAUNCH pid=%d telemetry in kern_exec.c.
     - Bump ELDEN_LS_RESEED marker from .elden_ls_reseed_h19 -> .elden_ls_reseed_h26 in
       EldenWatchdogPolicy.inc to rebuild stale LaunchServices .csstore once cleanly.
  4. Kernel libEldenGpu.a (EldenGpuRuntime.o, 0-UBSAN, 0 FP/SIMD):
     - Upgrade compliant cold-wake DCVS (elden-gpu-dcvs-coldwake=1, ZERO thermal bypass): trigger on
       cur <= 2 && submits >= 1 -> OPP 8 (with full DDR bw) so Frame-1 unlock/scroll is instant 120Hz,
       still dropping cleanly to OPP 1 + IFPC after 400 ms idle (fixes #0 unlock sluggishness).
  5. Kernel libEldenPcie.a (Station.o, 0-UBSAN, 0 FP/SIMD, mod_init_size=0):
     - Tighten WMI scan dwell/rest in WifiHw.h (30/105/25/100 ms, kAssocScanDwellMs=120 ms) while
       preserving W52-S5b 8-slot REO pool + OFF->ON reset + H25 KEV_DL_IF_ATTACHED + H24 PR #14 DmaMemory
       (fixes #5/#6 slow Wi-Fi boot & OFF->ON reconnect).
  6. Kernel libNativeLegacyDisplay.late.a (NativeHidInput.late.o, 0-UBSAN, 0 FP/SIMD, mod_init_size=0):
     - Integrate Wave 52-S19 MOBA landscape edge threshold swap (opt-in elden-touch-landscape-edge=1,
       default 0), preserving zero-alloc 80B stylus penMergedSend + H24 NativeLegacyDisplay.late.o wake fence.
"""
import copy, gzip, hashlib, json, os, pathlib, plistlib, re, shutil, struct, subprocess, sys, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
PEN_PATCH_DIR = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/antigravity_work/wave38-patches/01-apple-pencil-mode')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
    str(AGY_WT / 'drivers/EldenGpu'),
    str(PEN_PATCH_DIR),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    compile_xnu_job, run, CLANG, LLVM_AR, LLVM_BIN, LLVM_NM, PRELINK_TOOL, ORIG_KC, STAGE6,
    CLEAN_BT_BASE, BASE_NATIVE, MACRO_PREFIX_FLAGS, XNU_BSD_CWD,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader
import Phase15LaunchSource as p15
import NativeHidInputPen80B

CLANGXX = LLVM_BIN / 'clang++'
LLVM_OBJCOPY = LLVM_BIN / 'llvm-objcopy'

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h26-110g')
H16S = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h16-super')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H24 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h24-110g')
H25 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h25-110g')
W37 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave37s1-human-feedback')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h26-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')
ACTIVE_HID_SRC = AGY_WT / 'profiles/gui-build/sources/a09dd7056f4855b4/NativeHidInput.cpp'

W51S27_BIN = OUT / 'NativeAdrenoMetalV2_w51s27'
W51S27_CR = OUT / 'CodeResources_w51s27'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'
BENCH_BIN = OUT / 'elden-gpu-bench-s25'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('a733333db15a5b697a7ae8c9addd41e2c7533f1a')
OLD_LAUNCHD_CDHASH = bytes.fromhex('7e5f514c289eb115a73479c1639871a4b7a3c67c')
APPREGD_CDHASH = bytes.fromhex('0f46197dd6f241e633f639e326cfea104fa490ae')
BENCH_CDHASH = bytes.fromhex('1cc118e1b030bd52af26cb42bca703c04f759c15')
LAUNCHD_SIGN_IDENT = 'org.unixnu.elden.p2.wireless.launchd-cache'
APPREGD_JOB_KEY = '/System/Library/LaunchDaemons/org.unixnu.elden.appregd.plist'

for p in (W51S27_BIN, W51S27_CR, APPREGD_BIN, APPREGD_PLIST, BENCH_BIN, ACTIVE_HID_SRC):
    assert p.is_file(), f'Missing artifact: {p}'

if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)
env['PATH'] = f"{LLVM_BIN}:{env.get('PATH', '')}"

def strip_ubsan(cmd: list[str]) -> list[str]:
    return [a for a in cmd if not a.startswith('-fsanitize') and not a.startswith('-fno-sanitize')]

def rep_once(txt: str, old: str, new: str, lbl: str) -> str:
    cnt = txt.count(old)
    assert cnt == 1, f'{lbl}: expected 1 match, got {cnt}'
    return txt.replace(old, new, 1)

def rep_once_bytes(data: bytes, old: bytes, new: bytes, lbl: str) -> bytes:
    cnt = data.count(old)
    assert cnt == 1, f'{lbl}: expected 1 match, got {cnt}'
    return data.replace(old, new, 1)

def format_c_array(name: str, data: bytes) -> str:
    lines = [f'static const uint8_t {name}[{len(data)}] = {{']
    for i in range(0, len(data), 16):
        chunk = ','.join(f'0x{b:02x}' for b in data[i:i + 16])
        lines.append(f'    {chunk},')
    lines.append('};')
    return '\n'.join(lines)

ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
gpu_iokit_cwd = BASE_NATIVE / 'build/project/records/cpu-full-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'

# ---------------------------------------------------------------------------
# 1. XNU kern_exec.o (Job 584):
#    - Merge org.unixnu.elden.appregd into signed launchd.plist (EldenWifiServiceAssets.h)
#    - Add /usr/libexec/elden-appregd exact CDHash to elden_gpu_owner_launch
#    - Bump ELDEN_LS_RESEED marker .elden_ls_reseed_h19 -> .elden_ls_reseed_h26
#    - Emit ELDEN_APPREGD_LAUNCH pid=%d serial telemetry on exec
# ---------------------------------------------------------------------------
ke_dir = WORK / 'ke_bsd_dir'
shutil.copytree(H24 / 'ke_bsd_dir', ke_dir)

# 1a. Extract, patch, and bit-exact re-sign launchd.plist inside EldenWifiServiceAssets.h
wsa_p = ke_dir / 'EldenWifiServiceAssets.h'
wsa_txt = wsa_p.read_text('utf-8')

def extract_c_arr(txt: str, name: str) -> tuple[bytes, int, int]:
    m = re.search(rf'(?:static\s+)?const\s+uint8_t\s+{name}\s*\[\s*\d*\s*\]\s*=\s*\{{([^}}]+)\}};', txt, re.S)
    assert m, f'missing array {name}'
    return bytes(int(x, 0) for x in re.findall(r'0x[0-9a-fA-F]+|\d+', m.group(1))), m.start(), m.end()

old_cache_b, _, _ = extract_c_arr(wsa_txt, 'elden_wifi_launch_cache')
old_sig_b, _, _ = extract_c_arr(wsa_txt, 'elden_wifi_launch_cache_signature')
check_sb, check_cdh = p15.sign_detached_adhoc(old_cache_b, LAUNCHD_SIGN_IDENT)
assert check_sb == old_sig_b and bytes.fromhex(check_cdh) == OLD_LAUNCHD_CDHASH, 'Base launchd.plist sig mismatch!'

ld_before = plistlib.loads(old_cache_b)
assert APPREGD_JOB_KEY not in ld_before['LaunchDaemons'], 'appregd already in launchd.plist'
appregd_job = plistlib.loads(APPREGD_PLIST.read_bytes())
assert appregd_job.get('Label') == 'org.unixnu.elden.appregd'
appregd_job['ProcessType'] = 'Background'
ld_after = copy.deepcopy(ld_before)
ld_after['LaunchDaemons'][APPREGD_JOB_KEY] = appregd_job
new_cache_b = plistlib.dumps(ld_after, fmt=plistlib.FMT_BINARY)
assert len(new_cache_b) < 1048576, f'launchd.plist too large: {len(new_cache_b)}'
ld_check = plistlib.loads(new_cache_b)
assert ld_check['LaunchDaemons'].pop(APPREGD_JOB_KEY) == appregd_job and ld_check == ld_before

new_sig_b, new_launchd_cdh_hex = p15.sign_detached_adhoc(new_cache_b, LAUNCHD_SIGN_IDENT)
NEW_LAUNCHD_CDHASH = bytes.fromhex(new_launchd_cdh_hex)

def replace_c_arr(txt: str, name: str, data: bytes) -> str:
    m = re.search(rf'(?:static\s+)?const\s+uint8_t\s+{name}\s*\[\s*\d*\s*\]\s*=\s*\{{[^}}]+\}};', txt, re.S)
    assert m, f'missing array {name}'
    return txt[:m.start()] + format_c_array(name, data) + txt[m.end():]

wsa_txt = replace_c_arr(wsa_txt, 'elden_wifi_launch_cache', new_cache_b)
wsa_txt = replace_c_arr(wsa_txt, 'elden_wifi_launch_cache_signature', new_sig_b)
wsa_p.write_text(wsa_txt, encoding='utf-8')
print(f'[PASS] launchd.plist updated with org.unixnu.elden.appregd ({len(old_cache_b)} -> {len(new_cache_b)} B, cdhash={new_launchd_cdh_hex})', flush=True)

# 1b. Update EldenIconCpuCommon.inc: accept /usr/libexec/elden-appregd with exact APPREGD_CDHASH
icc_p = ke_dir / 'EldenIconCpuCommon.inc'
icc_txt = icc_p.read_text('utf-8')
appregd_cd_c = ','.join(f'0x{b:02x}' for b in APPREGD_CDHASH)
icc_txt = rep_once(
    icc_txt,
    """    char path[128];int length=sizeof(path);
    if(vn_getpath(imgp->ip_vp,path,&length) || strcmp(path,"/usr/libexec/adrenoprobed"))return 0;
    static const unsigned char expected_new[20]={0xb7,0xa4,0xd2,0x7c,0xd8,0x8f,0xf3,0xb6,0x3f,0x18,0x0a,0x7c,0x20,0x4f,0x9f,0x85,0xee,0x16,0xcc,0x29};
    static const unsigned char expected_old[20]={0x20,0xb6,0xec,0xc7,0x9b,0x11,0x40,0x1c,0x77,0xd3,0xf7,0xcf,0x7c,0x83,0x62,0xf9,0xd5,0xe7,0xb4,0x2e};
    unsigned char actual[20];
    if(proc_getcdhash(p,actual) ||
       (memcmp(actual,expected_new,sizeof(expected_new)) && memcmp(actual,expected_old,sizeof(expected_old))))return 0;""",
    f"""    char path[128];int length=sizeof(path);
    if(vn_getpath(imgp->ip_vp,path,&length))return 0;
    const int is_probe=!strcmp(path,"/usr/libexec/adrenoprobed");
    const int is_appregd=!strcmp(path,"/usr/libexec/elden-appregd");
    if(!is_probe && !is_appregd)return 0;
    static const unsigned char expected_new[20]={{0xb7,0xa4,0xd2,0x7c,0xd8,0x8f,0xf3,0xb6,0x3f,0x18,0x0a,0x7c,0x20,0x4f,0x9f,0x85,0xee,0x16,0xcc,0x29}};
    static const unsigned char expected_old[20]={{0x20,0xb6,0xec,0xc7,0x9b,0x11,0x40,0x1c,0x77,0xd3,0xf7,0xcf,0x7c,0x83,0x62,0xf9,0xd5,0xe7,0xb4,0x2e}};
    static const unsigned char expected_appregd[20]={{{appregd_cd_c}}};
    unsigned char actual[20];
    if(proc_getcdhash(p,actual))return 0;
    if(is_probe && memcmp(actual,expected_new,sizeof(expected_new)) && memcmp(actual,expected_old,sizeof(expected_old)))return 0;
    if(is_appregd && memcmp(actual,expected_appregd,sizeof(expected_appregd)))return 0;""",
    'EldenIconCpuCommon.inc allow /usr/libexec/elden-appregd',
)
icc_p.write_text(icc_txt, encoding='utf-8')

# 1c. Bump ELDEN_LS_RESEED marker to .elden_ls_reseed_h26 in EldenWatchdogPolicy.inc
wd_p = ke_dir / 'EldenWatchdogPolicy.inc'
wd_txt = wd_p.read_text('utf-8')
wd_txt = rep_once(
    wd_txt,
    'static const char marker_path[] = "/private/var/db/.elden_ls_reseed_h19";',
    'static const char marker_path[] = "/private/var/db/.elden_ls_reseed_h26";',
    'EldenWatchdogPolicy.inc bump LS reseed marker to h26',
)
wd_p.write_text(wd_txt, encoding='utf-8')

# 1d. Emit ELDEN_APPREGD_LAUNCH telemetry in kern_exec.c when /usr/libexec/elden-appregd execs
ke_c = ke_dir / 'kern_exec.c'
ke_txt = ke_c.read_text('utf-8')
ke_txt = rep_once(
    ke_txt,
    '\t\tconst char *exec_path = imgp->ip_strings + strlen(EXECUTABLE_KEY);\n\t\tif (strcmp(exec_path, kLocdPath) == 0) {',
    '\t\tconst char *exec_path = imgp->ip_strings + strlen(EXECUTABLE_KEY);\n'
    '\t\tif (strcmp(exec_path, "/usr/libexec/elden-appregd") == 0) {\n'
    '\t\t\tproc_t ap = current_proc();\n'
    '\t\t\tprintf("ELDEN_APPREGD_LAUNCH pid=%d\\n", ap ? proc_pid(ap) : -1);\n'
    '\t\t}\n'
    '\t\tif (strcmp(exec_path, kLocdPath) == 0) {',
    'kern_exec.c ELDEN_APPREGD_LAUNCH telemetry',
)
ke_c.write_text(ke_txt, encoding='utf-8')

xres_raw = json.loads((CLEAN_BT_BASE / 'xnu/build/results.json').read_text('utf-8'))
xres = xres_raw['results'] if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
xres_h26 = dict(xres)
j584_entry = dict(xres['584'])
j584_entry['command'] = strip_ubsan(list(xres['584']['command']))
xres_h26['584'] = j584_entry

ke_obj = WORK / 'kern_exec.o'
compile_xnu_job(
    xres_h26, '584', ke_obj, WORK, 'compile-kern_exec-h26', env,
    replacements_by_basename={
        'kern_exec.c': str(ke_c),
        'EldenWatchdogPolicy.inc': str(wd_p),
        'EldenBtRuntime.inc': str(ke_dir / 'EldenBtRuntime.inc'),
        'EldenIconCpuStage.inc': str(ke_dir / 'EldenIconCpuStage.inc'),
        'EldenIconCpuCommon.inc': str(icc_p),
        'EldenWifiServiceAssets.h': str(wsa_p),
    },
    extra_includes=[ke_dir, pathlib.Path('/root/elden-r86-work/UniXNU_elden/lab/wifi-service-owner-v175-20261116/core1')],
    base_overlay_path=(H18D_110G / 'kern_exec_base.overlay.json'), cwd=XNU_BSD_CWD,
)
assert_zero_fp_simd_obj(ke_obj, 'kern_exec.o')
assert mod_init_size(ke_obj) == 0
ke_b = ke_obj.read_bytes()
for tok in (b'locationd-state-fix', b'.elden_ls_reseed_h26', b'ELDEN_APPREGD_LAUNCH', b'org.unixnu.elden.appregd'):
    assert tok in ke_b, f'Missing token in kern_exec.o: {tok}'
print(f'[PASS] kern_exec.o rebuilt (launchd.plist+appregd + LS reseed h26 + PR#366, 0-UBSAN, 0 FP/SIMD, {ke_obj.stat().st_size} B)', flush=True)

# ---------------------------------------------------------------------------
# 2. libEldenGpu.a: EldenGpuRuntime.o (Frame-1 cold-wake OPP 8 + full DDR bw, ZERO thermal bypass!)
# ---------------------------------------------------------------------------
gpu_rt_src = (H25 / 'EldenGpuRuntime.cpp').read_text('utf-8')
assert 'thermal_bypass' not in gpu_rt_src.lower()
gpu_rt_src = rep_once(
    gpu_rt_src,
    """        const uint32_t coldWakeOpp=(topOpp>=6u)?6u:topOpp;
        if(__atomic_load_n(&sColdWakeEn,__ATOMIC_RELAXED)!=0 && cur<=2u && submits>=2u && want<coldWakeOpp) {""",
    """        /* H26: lift on Frame-1 (submits>=1) to OPP 8 (which also selects full DDR bandwidth)
         * so the first unlock/home swipe hits 120Hz immediately; still drops to OPP 1 + IFPC at 400ms idle. */
        const uint32_t coldWakeOpp=(topOpp>=8u)?8u:topOpp;
        if(__atomic_load_n(&sColdWakeEn,__ATOMIC_RELAXED)!=0 && cur<=2u && submits>=1u && want<coldWakeOpp) {""",
    'EldenGpuRuntime.cpp H26 Frame-1 OPP 8 cold-wake DCVS',
)
gpu_rt_cpp = WORK / 'EldenGpuRuntime.cpp'
gpu_rt_cpp.write_text(gpu_rt_src, encoding='utf-8')

gcmd = strip_ubsan(list(nres[str(disp_idx)]['command']))
gov = json.loads((H16S / 'gpu-runtime-compile-h16s.overlay.json').read_text('utf-8'))
for r in gov['roots']:
    if r['name'].endswith('/NativeLegacyDisplay.cpp') or r['external-contents'].endswith('/EldenGpuRuntime.cpp'):
        r['external-contents'] = str(gpu_rt_cpp)
gov_p = WORK / 'gpu-rt-h26.overlay.json'
gov_p.write_text(json.dumps(gov), encoding='utf-8')
gpu_rt_obj = WORK / 'EldenGpuRuntime.o'
gcmd[gcmd.index('-ivfsoverlay') + 1] = str(gov_p)
gcmd[gcmd.index('-o') + 1] = str(gpu_rt_obj)
for i in range(len(gcmd) - 1, -1, -1):
    if gcmd[i].endswith('.cpp'):
        gcmd[i] = str(gpu_rt_cpp)
        break
ins_g = gcmd.index('-cc1') + 1
gcmd = gcmd[:ins_g] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(H24 / 'gpu_hdrs'),
    '-I', str(W37 / 'kernel/gpu_src'),
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/smmu',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/soc',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/soc/kits/Sm8750Platform',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/gpu',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/pm4',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/firmware',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_fw',
    '-I', '/root/elden-r86-work/stage7-fullstack-wave46s1/kernel/gpu_pinned/sources/metal',
    '-I', str(AGY_WT / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'drivers/EldenGpu/upstream'),
    '-I', str(AGY_WT / 'soc/sm8750/include'),
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + gcmd[ins_g:]
run(gcmd, 'gpu-rt-compile-h26', WORK, cwd=gpu_iokit_cwd, env=env)
assert_zero_fp_simd_obj(gpu_rt_obj, 'EldenGpuRuntime.o')
assert mod_init_size(gpu_rt_obj) == mod_init_size(H25 / 'gpu_ar/EldenGpuRuntime.o')

gpu_ar_dir = WORK / 'gpu_ar'
gpu_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H25 / 'gpu_ar/libEldenGpu.a')], 'gpu-extract-h26', WORK, cwd=gpu_ar_dir)
shutil.copy2(gpu_rt_obj, gpu_ar_dir / 'EldenGpuRuntime.o')
gpu_members = sorted(p.name for p in gpu_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_gpu_ar = gpu_ar_dir / 'libEldenGpu.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_gpu_ar), *gpu_members], 'gpu-ar-h26', WORK, cwd=gpu_ar_dir)
print('[PASS] libEldenGpu.a rebuilt (H26 Frame-1 OPP 8 cold-wake DCVS + H24 PR#38/L727/2us + H22 IO-Coherency, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 3. libEldenPcie.a: Station.o (fast WMI scan dwell/rest 30/105/25/100 ms + assoc 120 ms)
#    Derived directly from H16S/wifi_station (bit-exact source of H25/pcie_ar/Station.o) so
#    all H16-super + W52-S5b + H14-S12 fixes are 100% preserved alongside H25 KEV_DL_IF_ATTACHED
#    and H24 PR #14 DmaMemory.o!
# ---------------------------------------------------------------------------
sta_build_dir = WORK / 'wifi_station'
shutil.copytree(H16S / 'wifi_station', sta_build_dir)

# H26: Tighten WMI scan dwell/rest & targeted assoc dwell in WifiHw.h (>2.5x faster boot & OFF->ON rejoin)
hw_h_p = sta_build_dir / 'portable/upstream/WifiHw.h'
hw_h_txt = hw_h_p.read_text('utf-8')
hw_h_txt = rep_once(
    hw_h_txt,
    'constexpr uint32_t kWmiScanDwellActiveMs = 50, kWmiScanDwellPassiveMs = 150, kWmiScanMinRestMs = 50,\n'
    '                   kWmiScanMaxRestMs = 500, kWmiScanProbeDelayMs = 5, kWmiScanMaxTimeMs = 20000;',
    'constexpr uint32_t kWmiScanDwellActiveMs = 30, kWmiScanDwellPassiveMs = 105, kWmiScanMinRestMs = 25,\n'
    '                   kWmiScanMaxRestMs = 100, kWmiScanProbeDelayMs = 5, kWmiScanMaxTimeMs = 20000;',
    'WifiHw.h H26 fast scan dwell/rest',
)
hw_h_txt = rep_once(
    hw_h_txt,
    'constexpr uint32_t kAssocScanDwellMs = 300;',
    'constexpr uint32_t kAssocScanDwellMs = 120;',
    'WifiHw.h H26 fast assoc scan dwell',
)
hw_h_p.write_text(hw_h_txt, encoding='utf-8')
sta_cpp = sta_build_dir / 'portable/station/Station.cpp'

new_sta_obj = WORK / 'Station.o'
run([
    str(CLANGXX), '--target=arm64-apple-ios17.0',
    '-std=c++17', '-O2', '-ffreestanding', '-nostdinc++', '-fno-builtin',
    '-fno-exceptions', '-fno-rtti', '-fno-stack-protector',
    '-fno-threadsafe-statics', '-mgeneral-regs-only', '-Wframe-larger-than=512',
    '-I', str(sta_build_dir / 'portable/station'),
    '-I', str(sta_build_dir / 'portable/upstream'),
    '-I', str(sta_build_dir / 'portable/station/upstream'),
    '-c', str(sta_cpp), '-o', str(new_sta_obj),
], 'wifi-station-compile-h26', WORK, env=env)
assert mod_init_size(new_sta_obj) == 0
assert_zero_fp_simd_obj(new_sta_obj, 'Station.o')

pcie_ar_dir = WORK / 'pcie_ar'
pcie_ar_dir.mkdir()
run([str(LLVM_AR), 'x', str(H25 / 'pcie_ar/libEldenPcie.a')], 'pcie-extract-h26', WORK, cwd=pcie_ar_dir)
shutil.copy2(new_sta_obj, pcie_ar_dir / 'Station.o')
pcie_members = sorted(p.name for p in pcie_ar_dir.iterdir() if p.is_file() and not p.name.startswith('__.SYMDEF'))
new_pcie_ar = pcie_ar_dir / 'libEldenPcie.a'
run([str(LLVM_AR), '--format=darwin', 'rcs', str(new_pcie_ar), *pcie_members], 'pcie-ar-h26', WORK, cwd=pcie_ar_dir)
print(f'[PASS] libEldenPcie.a rebuilt (H26 fast scan 30/105/25/100ms + H25 KEV_DL_IF_ATTACHED + H24 PR#14, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 4. libNativeLegacyDisplay.late.a: NativeHidInput.late.o (Wave 52-S19 MOBA landscape edge opt-in, default 0)
#    Preserves H24 NativeLegacyDisplay.late.o (ac8a31a wake fence) & W52-S5b 80B stylus penMergedSend!
# ---------------------------------------------------------------------------
hid_text = NativeHidInputPen80B.derive_single_digitizer_hid_80b(ACTIVE_HID_SRC.read_text('utf-8'))
assert 'buffer->getCapacity()>=kTouchReportStylus' in hid_text
hid_text = rep_once(
    hid_text,
    'static const int32_t kEdgeX=48*65536/1904,kEdgeY=48*65536/3040;',
    'static const int32_t kEdgeX=48*65536/1904,kEdgeY=48*65536/3040;\n'
    '// H26 (Wave 52-S19, opt-in elden-touch-landscape-edge=1, default 0): active thresholds in IOFixed.\n'
    'static int32_t activeEdgeX=kEdgeX,activeEdgeY=kEdgeY;',
    'NativeHidInput.cpp S19 activeEdge decl',
)
hid_text = rep_once(
    hid_text,
    'fromEdge[index]=x<kEdgeX || x>65536-kEdgeX || y<kEdgeY || y>65536-kEdgeY;',
    'fromEdge[index]=x<activeEdgeX || x>65536-activeEdgeX || y<activeEdgeY || y>65536-activeEdgeY;',
    'NativeHidInput.cpp S19 activeEdge compare',
)
hid_text = rep_once(
    hid_text,
    '    memcpy(copy,table,kSlots*sizeof(uintptr_t));\n    originalDispatch=copy[kDispatch];',
    '    memcpy(copy,table,kSlots*sizeof(uintptr_t));\n'
    '    unsigned landscapeEdge=0;\n'
    '    if(PE_parse_boot_argn("elden-touch-landscape-edge",&landscapeEdge,sizeof(landscapeEdge)) && landscapeEdge==1) {\n'
    '        unsigned rot=0;\n'
    '        if(!PE_parse_boot_argn("sheng-fb-rotate",&rot,sizeof(rot)))PE_parse_boot_argn("sfr",&rot,sizeof(rot));\n'
    '        rot&=3u;\n'
    '        if(rot==1u || rot==3u){activeEdgeX=kEdgeY;activeEdgeY=kEdgeX;}\n'
    '        else{activeEdgeX=kEdgeX;activeEdgeY=kEdgeY;}\n'
    '    } else {\n'
    '        activeEdgeX=kEdgeX;activeEdgeY=kEdgeY;\n'
    '    }\n'
    '    originalDispatch=copy[kDispatch];',
    'NativeHidInput.cpp S19 landscape edge boot-arg',
)
new_hid_src = WORK / 'NativeHidInput.cpp'
new_hid_src.write_text(hid_text, encoding='utf-8')
hid_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeHidInput.cpp'))
hcmd = strip_ubsan(list(nres[str(hid_idx)]['command']))
if '-ivfsoverlay' in hcmd:
    hvi = hcmd.index('-ivfsoverlay') + 1
    hov = json.loads(pathlib.Path(hcmd[hvi]).read_text('utf-8'))
    hov['fallthrough'] = True
    hov_p = WORK / 'NativeHidInput.overlay.json'
    hov_p.write_text(json.dumps(hov), encoding='utf-8')
    hcmd[hvi] = str(hov_p)
old_hsrc = next(x for x in hcmd if x.endswith('/NativeHidInput.cpp'))
hcmd[hcmd.index(old_hsrc)] = str(new_hid_src)
raw_hid_obj = WORK / 'NativeHidInput.o'
new_hid_obj = WORK / 'NativeHidInput.late.o'
hcmd[hcmd.index('-o') + 1] = str(raw_hid_obj)
ins_h = hcmd.index('-cc1') + 1
hcmd = hcmd[:ins_h] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + hcmd[ins_h:]
disp_cwd = CLEAN_BT_BASE / 'units/working/EldenDisplayGlue'
if not disp_cwd.exists():
    disp_cwd = WORK
run(hcmd, 'hid-compile-h26', WORK, cwd=disp_cwd, env=env)
run([
    str(LLVM_OBJCOPY), '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeHidInput.cpp',
    str(raw_hid_obj), str(new_hid_obj),
], 'hid-late-h26', WORK)
assert mod_init_size(new_hid_obj) == 0
assert_zero_fp_simd_obj(new_hid_obj, 'NativeHidInput.late.o')
assert b'elden-touch-landscape-edge' in new_hid_obj.read_bytes()

disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H24 / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(new_hid_obj)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print('[PASS] libNativeLegacyDisplay.late.a rebuilt (H26 S19 MOBA landscape edge opt-in + H24 wake fence, 0-UBSAN, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 5. Relink native.macho + Prelink 30/30 + Prepare Entry
# ---------------------------------------------------------------------------
fl_lines = (H25 / 'link.filelist').read_text('utf-8').splitlines()
swapped_ke = False
new_fl = []
for line in fl_lines:
    if line.endswith('/kern_exec.o'):
        new_fl.append(str(ke_obj))
        swapped_ke = True
    else:
        new_fl.append(line)
assert swapped_ke, 'kern_exec.o not found in link.filelist'
fl_p = WORK / 'link.filelist'
fl_p.write_text('\n'.join(new_fl) + '\n', encoding='utf-8')

lc = json.loads((H25 / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swaps = {'gpu': False, 'pcie': False, 'disp': False}
for a in lc:
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True
    elif 'libEldenGpu.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_gpu_ar}'); swaps['gpu'] = True
    elif 'libEldenPcie.a' in a:
        new_lc.append(f'-Wl,-force_load,{new_pcie_ar}'); swaps['pcie'] = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}'); swaps['disp'] = True
    else:
        new_lc.append(a)
assert all(swaps.values()), f'Missing swaps: {swaps}'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h26-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
for tok in (
    'ELDEN_GPU_IOCOHER pass=1',
    'elden-gpu-dcvs-coldwake',
    'late-attach KEV_DL_IF_ATTACHED',
    'locationd-state-fix',
    'elden-ufs-readv',
    '.elden_ls_reseed_h26',
    'ELDEN_APPREGD_LAUNCH',
    'elden-touch-landscape-edge',
):
    assert tok in nm_strings, f'Missing string in native.macho: {tok}'
print(f'[PASS] native.macho relinked & verified ({native_macho.stat().st_size} B, mod_init=824)', flush=True)

k_macho = WORK / 'kernel.macho'
k_json = WORK / 'kernel.json'
orig_meta = json.loads((STAGE6 / 'kernel.json').read_text('utf-8'))
pplan = json.loads((AGY_WT / 'profiles/v91/image-build/plan.json').read_text('utf-8'))['prelink']
pre = [
    sys.executable, str(PRELINK_TOOL / 'emit_prelink.py'),
    '--kernel', str(native_macho),
    '--prelinked', str(ORIG_KC),
    '--slide=' + str(orig_meta['slide']),
    '--output', str(k_macho),
]
for n in pplan['roots']:
    pre += ['--root', n]
for n in pplan['early-security-initializers' if 'early-security-initializers' in pplan else 'early_security_initializers']:
    pre += ['--early-security-init', n]
run(pre, 'prelink-h26-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h26-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 6. Repack NGPUADD2 & TrustCache (W51-S27 + launchd.plist H26 + elden-appregd H26 + bench-s25) & AVB-sign
# ---------------------------------------------------------------------------
h18d_img = (H18D / 'boot-signed-h18d-fix-120hz-pen.img').read_bytes()
ks = struct.unpack_from('<I', h18d_img, 8)[0]
decomp = gzip.decompress(h18d_img[4096:4096 + ks])
fat_off = decomp.find(b'ELDENRAM   ') - 43
fat_r = Fat(decomp[fat_off:])
adt_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.adt')
tc_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
gpu_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon')

def build_gpuaddon(bench_mode: bool):
    count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
    off = 24
    entries = []
    w51s27_bytes = W51S27_BIN.read_bytes()
    w51s27_cr_bytes = W51S27_CR.read_bytes()
    appregd_bytes = APPREGD_BIN.read_bytes()
    appregd_plist_bytes = plistlib.dumps(appregd_job, fmt=plistlib.FMT_XML)
    bench_bytes = BENCH_BIN.read_bytes()
    replaced_bin = replaced_cr = False
    for _ in range(count):
        pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off); off += 24
        rel = gpu_b[off:off + pl - 1].decode('utf-8'); off += (pl + 7) & ~7
        packed = gpu_b[off:off + ps]; off += (ps + 7) & ~7
        if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
            packed = zlib.compress(w51s27_bytes, 9); rs = len(w51s27_bytes); replaced_bin = True
        elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
            packed = zlib.compress(w51s27_cr_bytes, 9); rs = len(w51s27_cr_bytes); replaced_cr = True
        elif bench_mode and rel == 'bin/adrenoprobed':
            packed = zlib.compress(bench_bytes, 9); rs = len(bench_bytes)
        entries.append((rel, mode, rs, packed))
    assert off == len(gpu_b) and replaced_bin and replaced_cr
    entries.append(('bin/elden-appregd', 0o755, len(appregd_bytes), zlib.compress(appregd_bytes, 9)))
    entries.append(('daemons/org.unixnu.elden.appregd.plist', 0o644, len(appregd_plist_bytes), zlib.compress(appregd_plist_bytes, 9)))
    entries.sort(key=lambda x: x[0])
    body = bytearray()
    for rel, mode, rs, packed in entries:
        enc = rel.encode('utf-8') + b'\0'
        body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
        body += enc + bytes(-len(enc) % 8)
        body += packed + bytes(-len(packed) % 8)
    return b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)

def build_trustcache(bench_mode: bool):
    assert tc_b.count(OLD_METAL_CDHASH) == 1
    assert tc_b.count(OLD_LAUNCHD_CDHASH) == 1
    tc_replaced = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
    tc_replaced = tc_replaced.replace(OLD_LAUNCHD_CDHASH, NEW_LAUNCHD_CDHASH, 1)
    assert NEW_METAL_CDHASH in tc_replaced and NEW_LAUNCHD_CDHASH in tc_replaced
    mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
    moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
    mods = [tc_replaced[o:(moffs[i + 1] if i + 1 < mcnt else len(tc_replaced))] for i, o in enumerate(moffs)]
    tail_mod = mods[-1]
    appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
    mods.append(struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_mod[44:48])
    if bench_mode:
        bench_uuid = hashlib.sha256(b'org.elden.gpu-bench-s25:' + BENCH_CDHASH).digest()[:16]
        mods.append(struct.pack('<I16sI', 2, bench_uuid, 1) + BENCH_CDHASH + tail_mod[44:48])
    new_mcnt = len(mods)
    hdr_sz = ((4 + 4 * new_mcnt) + 15) & ~15
    cur_off = hdr_sz
    tc_hdr = bytearray(hdr_sz)
    struct.pack_into('<I', tc_hdr, 0, new_mcnt)
    for i, m in enumerate(mods):
        struct.pack_into('<I', tc_hdr, 4 + 4 * i, cur_off)
        cur_off += len(m)
    return bytes(tc_hdr) + b''.join(mods)

gpu_prod, tc_prod = build_gpuaddon(False), build_trustcache(False)
gpu_bench, tc_bench = build_gpuaddon(True), build_trustcache(True)

shim_b = decomp[:128]
uefi_b = decomp[128:fat_off]
loader_p = INPUTS / 'boot-assets/EldenPayloadLoader.efi'
verify_loader(loader_p)
loader_b = loader_p.read_bytes()
data_b = DATA_110G.read_bytes()
orig_toml = fat_r.read('EFI/UniXNU/unixnu.toml').decode('utf-8')
old_sess = re.findall(r'elden-debug-session=([0-9a-f]{16})', orig_toml)[0]
base_tpl = orig_toml.replace(old_sess, '@SESSION@')
old_args = re.search(r'^args\s*=\s*"([^"]+)"', base_tpl, re.M).group(1)

stock_boot = INPUTS / 'signing/stock-boot.img'
avbtool = [sys.executable, str(INPUTS / 'signing/avbtool.py')]
avb_key = INPUTS / 'signing/signing-key.pem'
stock_meta = avb_metadata(stock_boot)
prop_args = []
for pk, pv in stock_meta['props'].items():
    prop_args += ['--prop', f'{pk}:{pv}']

def make_img(name, new_args, tc_blob, gpu_blob):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args
    tpl = base_tpl.replace(f'args = "{old_args}"', f'args = "{new_args}"', 1)
    ident = (
        ek_b + tpl.encode() + adt_b
        + hashlib.sha256(tc_blob).digest() + hashlib.sha256(gpu_blob).digest()
        + hashlib.sha256(shim_b).digest() + hashlib.sha256(data_b).digest()
    )
    sess = hashlib.sha256(ident).hexdigest()[:16]
    menu = tpl.replace('@SESSION@', sess)
    fat_img = build_fat16_84m({
        'EFI/BOOT/BOOTAA64.EFI': loader_b,
        'EFI/UniXNU/unixnu.toml': menu.encode('utf-8'),
        'EFI/UniXNU/Payloads/kernel.macho': ek_b,
        'EFI/UniXNU/Payloads/data.packed': data_b,
        'EFI/UniXNU/Payloads/kernel.macho.trustcache': tc_blob,
        'EFI/UniXNU/Payloads/kernel.macho.adt': adt_b,
        'EFI/UniXNU/Payloads/kernel.macho.gpuaddon': gpu_blob,
    })
    fr = fat16_free_bytes(fat_img)
    free_b = fr[0] if isinstance(fr, tuple) else fr
    assert free_b > 1048576
    payload = gzip.compress(shim_b + uefi_b + fat_img, compresslevel=6, mtime=0)
    hdr = bytearray(h18d_img[:4096])
    struct.pack_into('<I', hdr, 8, len(payload))
    kpad = (len(payload) + 4095) & ~4095
    out_p = OUT / name
    out_p.write_bytes(bytes(hdr) + payload + bytes(kpad - len(payload)))
    subprocess.run(
        avbtool + [
            'add_hash_footer', '--image', str(out_p),
            '--partition_size', '100663296',
            '--partition_name', 'boot', '--algorithm', 'SHA256_RSA4096',
            '--key', str(avb_key),
            '--rollback_index', '1738713600',
            '--rollback_index_location', '0',
            '--salt', stock_meta['hashes']['boot'][1].hex(),
        ] + prop_args,
        check=True,
    )
    chk = check_image(out_p, 'boot_a')
    assert dict(chk.props) == stock_meta['props']
    sha = chk.sha256
    print(f'[PASS] {name} session={sess} sha256={sha} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)
    return {'file': name, 'session': sess, 'sha256': sha, 'args_len': args_len, 'fat_free_bytes': free_b}

args_120 = old_args
args_165 = old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165')
args_bench = old_args + ' elden-gpu-bench=1'

manifest = {
    'wave': 'H26-110g',
    'metal_bundle': 'W51-S27',
    'metal_cdhash': NEW_METAL_CDHASH.hex(),
    'launchd_cdhash': NEW_LAUNCHD_CDHASH.hex(),
    'appregd_cdhash': APPREGD_CDHASH.hex(),
    'bench_cdhash': BENCH_CDHASH.hex(),
    'images': [
        make_img('boot-signed-h26-110g-120hz-pen.img', args_120, tc_prod, gpu_prod),
        make_img('boot-signed-h26-110g-165hz-full.img', args_165, tc_prod, gpu_prod),
        make_img('boot-signed-h26-110g-120hz-pixreg-bench.img', args_bench, tc_bench, gpu_bench),
    ],
}
(OUT / 'manifest-h26-110g.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
print('[ALL PASS] H26-110g build, 30/30 prelink, NGPUADD2/TrustCache repack & AVB signing complete!', flush=True)
