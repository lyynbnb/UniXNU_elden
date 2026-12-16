#!/usr/bin/env python3
"""Build, verify, prelink 30/30, repack NGPUADD2 (W51-S20 + elden-appregd) + TrustCache (24 mods),
and AVB-sign [H19]-110g (120Hz pen + 165Hz full) in WSL Ubuntu-22.04."""
import gzip, hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, uuid, zlib

AGY_WT = pathlib.Path('/mnt/c/Users/Cisco He/.codex/worktrees/elden-stage7-fast-present-outside/UniXNU_elden')
sys.path[:0] = [
    str(AGY_WT / 'scripts'),
    str(AGY_WT / 'tools'),
    str(AGY_WT / 'tools/device'),
    str(AGY_WT / 'tools/legacy-workbench'),
]

from build_and_package_stage7_fullstack_wave42s1 import (
    compile_xnu_job, run, CLANG, LLVM_AR, LLVM_BIN, PRELINK_TOOL, ORIG_KC, STAGE6,
    CLEAN_BT_BASE, BASE_NATIVE, MACRO_PREFIX_FLAGS, patch_vfs_overlay, XNU_BSD_CWD,
)
from link_v91_kernel import verify_original_executables
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave28j_ux_mega_fix import assert_zero_fp_simd_obj
from build_and_package_stage7_fullstack_13p822g_m2v_pr84_wave30s1_kernel_hygiene import mod_init_size
from build_and_package_stage7_fullstack_wave51s2 import build_fat16_84m
from build_and_package_stage7_fullstack_wave45s2 import fat16_free_bytes
from avb_guard import check_image, metadata as avb_metadata
from boot_formats import Fat
from verify_v91_assets import verify_loader

WORK = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h19-110g')
XNU_DIR = WORK / 'xnu_h19'
XNU_SRC = XNU_DIR / 'source'
ASM_INC = XNU_DIR / 'asm_inc'
H18C = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18c-fix')
H18D = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-fix')
H18D_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18d-110g')
H18E_110G = pathlib.Path('/root/elden-r86-work/stage7-fullstack-h18e-110g')
W30 = pathlib.Path('/root/elden-r86-work/stage7-fullstack-13p822g-m2v-pr84-wave30s2-hotpath-debug/xnu_wave30s2')
BASE_XNU = pathlib.Path('/root/elden-r86-work/clean-bt-kernel-linux2/xnu')
OUT = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/stage7-fullstack-h19-110g')
DATA_110G = pathlib.Path('/mnt/d/Desktop/Git/Patch/Y700-Elden/edl_work/data-110g.packed')
INPUTS = pathlib.Path('/root/elden-r86-inputs')

W51S20_BIN = OUT / 'NativeAdrenoMetalV2_w51s20'
W51S20_CR = OUT / 'CodeResources_w51s20'
APPREGD_BIN = OUT / 'elden-appregd'
APPREGD_PLIST = AGY_WT / 'drivers/EldenAppRegistration/org.unixnu.elden.appregd.plist'

OLD_METAL_CDHASH = bytes.fromhex('98872732653c1c453140789001589f9ea68121a4')
NEW_METAL_CDHASH = bytes.fromhex('40284c5764c3714afd69a25a2131c797fc2e5c97')
APPREGD_CDHASH = bytes.fromhex('2364612f312395d8db1c33b5049ca10dd86f2f75')

for p in (W51S20_BIN, W51S20_CR, APPREGD_BIN, APPREGD_PLIST):
    assert p.is_file(), f'Missing artifact: {p}'

if WORK.exists():
    shutil.rmtree(WORK)
XNU_SRC.mkdir(parents=True)
(ASM_INC / 'pexpert/arm64').mkdir(parents=True)
(ASM_INC / 'arm64').mkdir(parents=True)
env = dict(os.environ, CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
env.pop('SDKROOT', None)

def rep_once(txt: str, old: str, new: str, lbl: str) -> str:
    assert txt.count(old) == 1, f'Anchor count={txt.count(old)} for {lbl}'
    return txt.replace(old, new, 1)

# ---------------------------------------------------------------------------
# 1. Prepare XNU 23.6.0 Oryon ARM64 sources (absorbed from nx789j-hakios-ios26)
#    + preserve W30 outside-RAM / CCIDX / PIPT / 16-bit ASID patches!
# ---------------------------------------------------------------------------
xres_raw = json.loads((BASE_XNU / 'build/results.json').read_text('utf-8'))
xres = {str(e['index']): e for e in xres_raw['results']} if isinstance(xres_raw, dict) and 'results' in xres_raw else xres_raw
xcap = json.loads((BASE_XNU / 'capture.json').read_text('utf-8'))
w30_ov = json.loads((W30 / 'wave30s2-xnu-overlay.json').read_text('utf-8'))

def find_in_ov(ov, suffix):
    paths = sorted({r['external-contents'] for r in ov['roots'] if r['name'].endswith(suffix)})
    assert paths, f'Not found in overlay: {suffix}'
    return pathlib.Path(paths[0])

# 1a. BCM2837.h: enable HAS_ARM_FEAT_SSBS2=1 and __ARM_RANGE_TLBI__=1 (keeping HAS_16BIT_ASID=1)
bcm_txt = (W30 / 'source/BCM2837.h').read_text('utf-8')
bcm_txt = rep_once(
    bcm_txt,
    '#define HAS_16BIT_ASID            1\n',
    '#define HAS_16BIT_ASID            1\n#define HAS_ARM_FEAT_SSBS2        1\n#define __ARM_RANGE_TLBI__        1\n',
    'BCM2837.h SSBS2+TLBIRANGE',
)
(XNU_SRC / 'BCM2837.h').write_text(bcm_txt, encoding='utf-8')
shutil.copy2(XNU_SRC / 'BCM2837.h', ASM_INC / 'pexpert/arm64/BCM2837.h')

# 1b. proc_reg.h: enable SCTLR_DSSBS_DEFAULT when HAS_ARM_FEAT_SSBS2=1
proc_reg_orig = find_in_ov(w30_ov, '/osfmk/arm64/proc_reg.h')
pr_txt = proc_reg_orig.read_text('utf-8')
pr_txt = rep_once(
    pr_txt,
    '#if __ARM_ARCH_8_5__\n#define SCTLR_CSEH_DEFAULT        (0)\n#define SCTLR_DSSBS_DEFAULT       SCTLR_DSSBS\n#else\n#define SCTLR_CSEH_DEFAULT        (SCTLR_EIS | SCTLR_EOS)\n#define SCTLR_DSSBS_DEFAULT       (0)\n#endif\n',
    '#if __ARM_ARCH_8_5__\n#define SCTLR_CSEH_DEFAULT        (0)\n#else\n#define SCTLR_CSEH_DEFAULT        (SCTLR_EIS | SCTLR_EOS)\n#endif\n\n#if __ARM_ARCH_8_5__ || HAS_ARM_FEAT_SSBS2\n#define SCTLR_DSSBS_DEFAULT       SCTLR_DSSBS\n#else\n#define SCTLR_DSSBS_DEFAULT       (0)\n#endif\n',
    'proc_reg.h SCTLR_DSSBS_DEFAULT',
)
(XNU_SRC / 'proc_reg.h').write_text(pr_txt, encoding='utf-8')
shutil.copy2(XNU_SRC / 'proc_reg.h', ASM_INC / 'arm64/proc_reg.h')

# 1c. assym.s for start.s: bump BOOTSTRAP_TABLE_BYTES from 65536 (16*4K) -> 147456 (36*4K, matching 13.822 GiB!)
assym_orig = pathlib.Path('/root/elden-r86-work/clean-bt-kernel-linux2/xnu/build/project/records/cpu-guard-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/assym.s')
assym_txt = assym_orig.read_text('utf-8')
assym_txt = rep_once(assym_txt, '#define BOOTSTRAP_TABLE_BYTES 65536\n', '#define BOOTSTRAP_TABLE_BYTES 147456\n', 'assym.s BOOTSTRAP_TABLE_BYTES')
assym_txt = rep_once(assym_txt, '#define BOOTSTRAP_TABLE_BYTES_NUM 65536\n', '#define BOOTSTRAP_TABLE_BYTES_NUM 147456\n', 'assym.s BOOTSTRAP_TABLE_BYTES_NUM')
(ASM_INC / 'assym.s').write_text(assym_txt, encoding='utf-8')

# 1d. start.s: set PSTATE.SSBS=1 immediately after MMU enable on cold boot & PSCI wake (S3_3_C4_C2_6)
start_orig = pathlib.Path(next(a for a in xres['304']['command'] if a.endswith('start.s')))
start_txt = start_orig.read_text('utf-8')
start_txt = rep_once(
    start_txt,
    '\tMOV64   x1, SCTLR_EL1_DEFAULT\n\tcmp\t\tx0, x1\n\tbne\t\t.\n#endif /* !VMAPPLE */\n',
    '\tMOV64   x1, SCTLR_EL1_DEFAULT\n\tcmp\t\tx0, x1\n\tbne\t\t.\n#endif /* !VMAPPLE */\n\n'
    '#if HAS_ARM_FEAT_SSBS2\n'
    '\t// H19 Oryon w50: enable PSTATE.SSBS=1 on cold boot & PSCI wake when FEAT_SSBS2 >= 2\n'
    '\tmrs\t\tx0, ID_AA64PFR1_EL1\n'
    '\tubfx\tx0, x0, #ID_AA64PFR1_EL1_SSBS_OFFSET, #4\n'
    '\tcmp\t\tx0, #2\n'
    '\tb.lo\t1f\n'
    '\tmov\t\tx0, #PSR64_SSBS_64\n'
    '\tmsr\t\tS3_3_C4_C2_6, x0\n'
    '\tisb\t\tsy\n'
    '1:\n'
    '#endif /* HAS_ARM_FEAT_SSBS2 */\n',
    'start.s SSBS2 boot enable',
)
(XNU_SRC / 'start.s').write_text(start_txt, encoding='utf-8')

# 1e. cswitch.s: guard save/restore on gARM_FEAT_SSBS and use architectural sysreg S3_3_C4_C2_6
csw_orig = pathlib.Path(next(a for a in xres['306']['command'] if a.endswith('cswitch.s')))
csw_txt = csw_orig.read_text('utf-8')
csw_txt = rep_once(
    csw_txt,
    '#if HAS_ARM_FEAT_SSBS2\n#if APPLEVIRTUALPLATFORM\n\tadrp\tx$1, EXT(gARM_FEAT_SSBS)@page\n\tldrh\tw$1, [x$1, EXT(gARM_FEAT_SSBS)@pageoff]\n\tcbz\t\tx$1, 1f\n#endif\n\tmrs\t\tx$1, SSBS\n',
    '#if HAS_ARM_FEAT_SSBS2\n#if APPLEVIRTUALPLATFORM || defined(ARM64_BOARD_CONFIG_BCM2837)\n\tadrp\tx$1, EXT(gARM_FEAT_SSBS)@page\n\tldrh\tw$1, [x$1, EXT(gARM_FEAT_SSBS)@pageoff]\n\tcbz\t\tx$1, 1f\n#endif\n\tmrs\t\tx$1, S3_3_C4_C2_6\n',
    'cswitch.s save SSBS',
)
csw_txt = rep_once(
    csw_txt,
    '#if HAS_ARM_FEAT_SSBS2\n#if APPLEVIRTUALPLATFORM\n\tadrp\tx$1, EXT(gARM_FEAT_SSBS)@page\n\tldrh\tw$1, [x$1, EXT(gARM_FEAT_SSBS)@pageoff]\n\tcbz\t\tx$1, 1f\n#endif // APPLEVIRTUALPLATFORM\n\tldrb\tw$1, [$0, SS64_KERNEL_SSBS]\n\tlsl     x$1, x$1, #0 + PSR64_SSBS_SHIFT_64\n\tmsr\t\tSSBS, x$1\n',
    '#if HAS_ARM_FEAT_SSBS2\n#if APPLEVIRTUALPLATFORM || defined(ARM64_BOARD_CONFIG_BCM2837)\n\tadrp\tx$1, EXT(gARM_FEAT_SSBS)@page\n\tldrh\tw$1, [x$1, EXT(gARM_FEAT_SSBS)@pageoff]\n\tcbz\t\tx$1, 1f\n#endif // APPLEVIRTUALPLATFORM\n\tldrb\tw$1, [$0, SS64_KERNEL_SSBS]\n\tlsl     x$1, x$1, #0 + PSR64_SSBS_SHIFT_64\n\tmsr\t\tS3_3_C4_C2_6, x$1\n',
    'cswitch.s restore SSBS',
)
(XNU_SRC / 'cswitch.s').write_text(csw_txt, encoding='utf-8')

# 1f. pcb.c: initialize savestate->ssbs = 1 on fresh kernel threads
pcb_orig = find_in_ov(w30_ov, '/osfmk/arm64/pcb.c')
pcb_txt = pcb_orig.read_text('utf-8')
pcb_txt = rep_once(
    pcb_txt,
    '\tsavestate->pc_was_in_userspace = false;\n',
    '\tsavestate->pc_was_in_userspace = false;\n#if HAS_ARM_FEAT_SSBS2\n\tsavestate->ssbs = 1;\n#endif\n',
    'pcb.c savestate->ssbs = 1',
)
(XNU_SRC / 'pcb.c').write_text(pcb_txt, encoding='utf-8')

# 1g. caches_asm.s (on top of W30 PIPT): add CTR_EL0.DIC (bit 29) + CTR_EL0.IDC (bit 28) fast paths
ca_txt = (W30 / 'source/caches_asm.s').read_text('utf-8')
ca_txt = rep_once(
    ca_txt,
    '\tcbz\t\tx1, L_ipui_done\n\tbl\t\tEXT(CleanPoU_DcacheRegion)\n',
    '\tcbz\t\tx1, L_ipui_done\n\tbl\t\tEXT(CleanPoU_DcacheRegion)\n\tmrs\t\tx9, CTR_EL0\n\ttbnz\tx9, #29, L_ipui_dic_done\n',
    'caches_asm.s CTR_EL0.DIC fast path',
)
ca_txt = rep_once(
    ca_txt,
    'L_ipui_done:\n\tPOP_FRAME\n',
    'L_ipui_dic_done:\n\tisb\t\tsy\nL_ipui_done:\n\tPOP_FRAME\n',
    'caches_asm.s L_ipui_dic_done',
)
ca_txt = rep_once(
    ca_txt,
    '\tcbz\t\tx1, L_cpudr_done\n\tmov\t\tx9, #((1<<MMU_CLINE)-1)\n',
    '\tcbz\t\tx1, L_cpudr_done\n\tmrs\t\tx9, CTR_EL0\n\ttbnz\tx9, #28, L_cpudr_done\n\tmov\t\tx9, #((1<<MMU_CLINE)-1)\n',
    'caches_asm.s CTR_EL0.IDC fast path',
)
(XNU_SRC / 'caches_asm.s').write_text(ca_txt, encoding='utf-8')

# 1h. pmap.c (on top of W30 outside-RAM + PIPT + 128-leaf batch): runtime gARM_FEAT_TLBIRANGE guard
pm_txt = (W30 / 'source/pmap.c').read_text('utf-8')
pm_txt = rep_once(
    pm_txt,
    'SECURITY_READ_ONLY_LATE(static bitmap_t*) asid_bitmap;\n',
    'SECURITY_READ_ONLY_LATE(static bitmap_t*) asid_bitmap;\n#if __ARM_RANGE_TLBI__\nSECURITY_READ_ONLY_LATE(bool) gARM_FEAT_TLBIRANGE = false;\n#endif /* __ARM_RANGE_TLBI__ */\n',
    'pmap.c gARM_FEAT_TLBIRANGE decl',
)
pm_txt = rep_once(
    pm_txt,
    '\tbitmap_full(&asid_bitmap[0], pmap_max_asids);\n',
    '\tbitmap_full(&asid_bitmap[0], pmap_max_asids);\n#if __ARM_RANGE_TLBI__\n\tgARM_FEAT_TLBIRANGE = (((__builtin_arm_rsr64("ID_AA64ISAR0_EL1") >> 56) & 0xfull) >= 2ull);\n#endif /* __ARM_RANGE_TLBI__ */\n',
    'pmap.c gARM_FEAT_TLBIRANGE init',
)
pm_txt = rep_once(
    pm_txt,
    '\t\tif ((npages_prev >= ARM64_TLB_RANGE_MIN_PAGES) && (npages_prev <= ARM64_TLB_RANGE_MAX_PAGES)) {\n',
    '\t\tif (gARM_FEAT_TLBIRANGE && (npages_prev >= ARM64_TLB_RANGE_MIN_PAGES) && (npages_prev <= ARM64_TLB_RANGE_MAX_PAGES)) {\n',
    'pmap.c nested range guard',
)
pm_txt = rep_once(
    pm_txt,
    '#if __ARM_RANGE_TLBI__\n\tunsigned int    bits;\n\tbits = pmap_clear_refmod_mask_to_modified_bits(mask);\n\tphys_attribute_clear_range(pmap, start, end, bits, options);\n\treturn true;\n',
    '#if __ARM_RANGE_TLBI__\n\tif (!gARM_FEAT_TLBIRANGE) {\n\t\treturn false;\n\t}\n\tunsigned int    bits;\n\tbits = pmap_clear_refmod_mask_to_modified_bits(mask);\n\tphys_attribute_clear_range(pmap, start, end, bits, options);\n\treturn true;\n',
    'pmap.c refmod range guard',
)
pm_txt = rep_once(
    pm_txt,
    '\tif (npages > ARM64_FULL_TLB_FLUSH_THRESHOLD) {\n',
    '#if __ARM_RANGE_TLBI__\n\tconst size_t full_flush_thresh = gARM_FEAT_TLBIRANGE ? ARM64_FULL_TLB_FLUSH_THRESHOLD : 256;\n\tif (npages > full_flush_thresh) {\n#else\n\tif (npages > ARM64_FULL_TLB_FLUSH_THRESHOLD) {\n#endif\n',
    'pmap.c full_flush_thresh',
)
pm_txt = rep_once(
    pm_txt,
    '#if __ARM_RANGE_TLBI__\n\tif (npages > ARM64_RANGE_TLB_FLUSH_THRESHOLD) {\n',
    '#if __ARM_RANGE_TLBI__\n\tif (gARM_FEAT_TLBIRANGE && npages > ARM64_RANGE_TLB_FLUSH_THRESHOLD) {\n',
    'pmap.c range tlb flush guard',
)
(XNU_SRC / 'pmap.c').write_text(pm_txt, encoding='utf-8')

# 1i. loose_ends.c: bcopy_phys_internal user bounce-buffer fix (nx789j t124)
le_orig = find_in_ov(w30_ov, '/osfmk/arm64/loose_ends.c')
le_txt = le_orig.read_text('utf-8')
le_txt = rep_once(
    le_txt,
    '\t\tif (use_copy_window_src || use_copy_window_dst) {\n\t\t\tmp_disable_preemption();\n\t\t\tcpu_num = cpu_number();\n\t\t}\n',
    '\t\tif (use_copy_window_dst && BCOPY_PHYS_SRC_IS_USER(flags)) {\n'
    '\t\t\tchar bounce[256];\n'
    '\t\t\tif (count > count2) { count = count2; }\n'
    '\t\t\tif (count > bytes) { count = bytes; }\n'
    '\t\t\tif (count > sizeof(bounce)) { count = sizeof(bounce); }\n'
    '\t\t\tres = copyin((user_addr_t)src, bounce, count);\n'
    '\t\t\tif (res == KERN_SUCCESS) {\n'
    '\t\t\t\tmp_disable_preemption();\n'
    '\t\t\t\tcpu_num = cpu_number();\n'
    '\t\t\t\tdst_index = pmap_map_cpu_windows_copy(pn_dst, VM_PROT_READ | VM_PROT_WRITE, wimg_bits_dst);\n'
    '\t\t\t\ttmp_dst = (char *)(pmap_cpu_windows_copy_addr(cpu_num, dst_index) + dst_offset);\n'
    '\t\t\t\tbcopy(bounce, tmp_dst, count);\n'
    '\t\t\t\tpmap_unmap_cpu_windows_copy(dst_index);\n'
    '\t\t\t\tmp_enable_preemption();\n'
    '\t\t\t}\n'
    '\t\t\tsrc += count; dst += count; bytes -= count;\n'
    '\t\t\tcontinue;\n'
    '\t\t}\n'
    '\t\tif (use_copy_window_src && BCOPY_PHYS_DST_IS_USER(flags)) {\n'
    '\t\t\tchar bounce[256];\n'
    '\t\t\tif (count > count2) { count = count2; }\n'
    '\t\t\tif (count > bytes) { count = bytes; }\n'
    '\t\t\tif (count > sizeof(bounce)) { count = sizeof(bounce); }\n'
    '\t\t\tmp_disable_preemption();\n'
    '\t\t\tcpu_num = cpu_number();\n'
    '\t\t\tsrc_index = pmap_map_cpu_windows_copy(pn_src, VM_PROT_READ, wimg_bits_src);\n'
    '\t\t\ttmp_src = (char *)(pmap_cpu_windows_copy_addr(cpu_num, src_index) + src_offset);\n'
    '\t\t\tbcopy(tmp_src, bounce, count);\n'
    '\t\t\tpmap_unmap_cpu_windows_copy(src_index);\n'
    '\t\t\tmp_enable_preemption();\n'
    '\t\t\tres = copyout(bounce, (user_addr_t)dst, count);\n'
    '\t\t\tsrc += count; dst += count; bytes -= count;\n'
    '\t\t\tcontinue;\n'
    '\t\t}\n\n'
    '\t\tif (use_copy_window_src || use_copy_window_dst) {\n\t\t\tmp_disable_preemption();\n\t\t\tcpu_num = cpu_number();\n\t\t}\n',
    'loose_ends.c bcopy_phys_internal bounce',
)
(XNU_SRC / 'loose_ends.c').write_text(le_txt, encoding='utf-8')

# 1j. vm_object.c: preheat_min_bytes 32 KiB -> 64 KiB (APFS compressed chunk align)
vmo_orig = find_in_ov(w30_ov, '/osfmk/vm/vm_object.c')
vmo_txt = vmo_orig.read_text('utf-8')
vmo_txt = rep_once(
    vmo_txt,
    'unsigned int preheat_min_bytes = (1024 * 32);\n',
    'unsigned int preheat_min_bytes = (1024 * 64);\n',
    'vm_object.c preheat_min_bytes=64KiB',
)
(XNU_SRC / 'vm_object.c').write_text(vmo_txt, encoding='utf-8')

# Build H19 XNU VFS overlay (based on W30 overlay, updating our patched files)
h19_ov = json.loads(json.dumps(w30_ov))
ov_repls = {
    '/BCM2837.h': str(XNU_SRC / 'BCM2837.h'),
    '/osfmk/arm64/proc_reg.h': str(XNU_SRC / 'proc_reg.h'),
    '/osfmk/arm64/pcb.c': str(XNU_SRC / 'pcb.c'),
    '/osfmk/arm/pmap/pmap.c': str(XNU_SRC / 'pmap.c'),
    '/osfmk/arm64/loose_ends.c': str(XNU_SRC / 'loose_ends.c'),
    '/osfmk/vm/vm_object.c': str(XNU_SRC / 'vm_object.c'),
}
for r in h19_ov['roots']:
    for suf, dst in ov_repls.items():
        if r['name'].endswith(suf):
            r['external-contents'] = dst
h19_ov_p = XNU_DIR / 'h19-xnu-overlay.json'
h19_ov_p.write_text(json.dumps(h19_ov, indent=2) + '\n', encoding='utf-8')

# Compile C targets: status.c (321), pcb.c (319), pmap.c (266), loose_ends.c (296), vm_object.c (205)
rebuilt_xnu = {}
for idx, name, extra_flags in [
    (321, 'status', []),
    (319, 'pcb', []),
    (266, 'pmap', ['-target-feature', '+tlb-rmi']),
    (296, 'loose_ends', []),
    (205, 'vm_object', []),
]:
    out_obj = XNU_DIR / f'{name}.o'
    cmd = list(xres[str(idx)]['command'])
    cmd[cmd.index('-ivfsoverlay') + 1] = str(h19_ov_p)
    cmd[cmd.index('-o') + 1] = str(out_obj)
    ins = cmd.index('-o')
    cmd = cmd[:ins] + ['-target-feature', '-neon', '-target-feature', '-fp-armv8'] + extra_flags + cmd[ins:]
    for flg in ('-dependency-file', '-serialize-diagnostic-file'):
        if flg in cmd:
            cmd[cmd.index(flg) + 1] = str(XNU_DIR / f'{name}{flg}.out')
    jdir = xcap['jobs'][idx]['directory']
    cwd = BASE_XNU / 'build/project/records' / jdir.split('/research/', 1)[1] if '/research/' in jdir else XNU_DIR
    run(cmd, f'xnu-{name}', XNU_DIR, cwd=cwd, env=env)
    assert_zero_fp_simd_obj(out_obj, f'{name}.o')
    rebuilt_xnu[idx] = out_obj
    print(f'[PASS] XNU {name}.o (job {idx}, {out_obj.stat().st_size} B, 0 FP/SIMD)', flush=True)

# Assemble S targets: start.s (304), cswitch.s (306), caches_asm.s (284)
# CRITICAL: Pass -U__ARM_ARCH_8_4__ -U__ARM_ARCH_8_5__ so clang-24 matches original XNU 23.6.0
# BCM2837 assembly baseline (SCTLR_EIS|SCTLR_EOS preserved, no DIT/CPU_SYNC_ON_CSWITCH, ONLY DSSBS added!).
for idx, name in [(304, 'start'), (306, 'cswitch'), (284, 'caches_asm')]:
    orig_s = pathlib.Path(next(a for a in xres[str(idx)]['command'] if a.endswith(f'{name}.s')))
    patched_s = XNU_SRC / f'{name}.s'
    out_obj = XNU_DIR / f'{name}.o'
    cmd = list(xres[str(idx)]['command'])
    cmd[cmd.index(str(orig_s))] = str(patched_s)
    cmd[cmd.index('-o') + 1] = str(out_obj)
    cmd = [cmd[0], '-I', str(ASM_INC), '-U__ARM_ARCH_8_4__', '-U__ARM_ARCH_8_5__', *MACRO_PREFIX_FLAGS] + cmd[1:]
    jdir = xcap['jobs'][idx]['directory']
    cwd = BASE_XNU / 'build/project/records' / jdir.split('/research/', 1)[1] if '/research/' in jdir else XNU_DIR
    run(cmd, f'xnu-{name}', XNU_DIR, cwd=cwd, env=env)
    rebuilt_xnu[idx] = out_obj
    print(f'[PASS] XNU {name}.o (job {idx}, {out_obj.stat().st_size} B)', flush=True)

# Verify start.o has 36-page bootstrap (#36 / 147456), original SCTLR lower 32 bits (#13396, #22845) + DSSBS (#4096 lsl #32), AND SSBS sysreg!
objdump = shutil.which('llvm-objdump') or '/usr/bin/llvm-objdump'
dis_start = subprocess.check_output([objdump, '-d', str(rebuilt_xnu[304])], text=True)
assert '#36, lsl #12' in dis_start and 'mov\tx2, #36' in dis_start and 's3_3_c4_c2_6' in dis_start.lower(), 'start.o missing #36 or SSBS!'
assert '#4096, lsl #32' in dis_start and '#13396, lsl #16' in dis_start and '#22845' in dis_start, 'start.o SCTLR_EL1_DEFAULT mismatch!'
dis_csw = subprocess.check_output([objdump, '-d', str(rebuilt_xnu[306])], text=True)
assert 's3_3_c4_c2_6' in dis_csw.lower(), 'cswitch.o missing SSBS!'
dis_ca = subprocess.check_output([objdump, '-d', str(rebuilt_xnu[284])], text=True)
assert dis_ca.lower().count('ctr_el0') >= 2, 'caches_asm.o missing CTR_EL0 DIC/IDC!'
dis_pmap = subprocess.check_output([objdump, '-d', str(rebuilt_xnu[266])], text=True)
assert '<_generate_rtlbi_param>' in dis_pmap and ('sys\t#0, c8, c2, #1' in dis_pmap or 'rvae1is' in dis_pmap.lower()), 'pmap.o missing TLBIRANGE!'
print('[PASS] Disassembly gates: start.o(#36+SCTLR_DSSBS+SSBS), cswitch.o(SSBS), caches_asm.o(DIC/IDC), pmap.o(TLBIRANGE)', flush=True)

# ---------------------------------------------------------------------------
# 2. Rebuild kern_exec.o with 110G LS reseed bump (.elden_ls_reseed_h19) + poster resnap bump (h19)
#    using compile_xnu_job (same proven VFS overlay recipe as H18d-110g-r2!)
# ---------------------------------------------------------------------------
ke_dir = WORK / 'ke_bsd_dir'
shutil.copytree(H18D_110G / 'ke_bsd_dir', ke_dir)
ewp = ke_dir / 'EldenWatchdogPolicy.inc'
ewp_txt = ewp.read_text('utf-8')
ewp_txt = rep_once(
    ewp_txt,
    'static const char marker_path[] = "/private/var/db/.elden_ls_reseed_v1";',
    'static const char marker_path[] = "/private/var/db/.elden_ls_reseed_h19";',
    'EldenWatchdogPolicy LS reseed marker bump',
)
ewp_txt = rep_once(
    ewp_txt,
    'static const char marker_path[] = "/private/var/mobile/Library/Caches/.elden_poster_snap_clean_w28r";',
    'static const char marker_path[] = "/private/var/mobile/Library/Caches/.elden_poster_snap_clean_h19";',
    'EldenWatchdogPolicy poster snap marker bump',
)
ewp.write_text(ewp_txt, encoding='utf-8')
ke_obj = WORK / 'kern_exec.o'
compile_xnu_job(
    xres, '584', ke_obj, WORK, 'compile-kern_exec-h19', env,
    replacements_by_basename={
        'EldenWatchdogPolicy.inc': str(ke_dir / 'EldenWatchdogPolicy.inc'),
        'EldenBtRuntime.inc': str(ke_dir / 'EldenBtRuntime.inc'),
        'EldenIconCpuStage.inc': str(ke_dir / 'EldenIconCpuStage.inc'),
    },
    extra_includes=[ke_dir, pathlib.Path('/root/elden-r86-work/UniXNU_elden/lab/wifi-service-owner-v175-20261116/core1')],
    base_overlay_path=(H18D_110G / 'kern_exec_base.overlay.json'), cwd=XNU_BSD_CWD,
)
assert_zero_fp_simd_obj(ke_obj, 'kern_exec.o')
assert mod_init_size(ke_obj) == 0
print(f'[PASS] kern_exec.o rebuilt ({ke_obj.stat().st_size} B, LS/poster H19 reseed, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 3. Rebuild NativeLegacyDisplay.late.o (PriorityHigh + 0-leeway VSync + wake_settle)
# ---------------------------------------------------------------------------
ncap = json.loads((BASE_NATIVE / 'capture.json').read_text('utf-8'))
_nr = json.loads((BASE_NATIVE / 'build/results.json').read_text('utf-8'))
nres = {str(e['index']): e for e in _nr['results']} if isinstance(_nr, dict) and 'results' in _nr else _nr
disp_idx = next(i for i, j in enumerate(ncap['jobs']) if j['file'].endswith('/NativeLegacyDisplay.cpp'))
dcmd = list(nres[str(disp_idx)]['command'])
dov = json.loads((H18C / 'disp-compile-h18c.overlay.json').read_text('utf-8'))
wt_disp = AGY_WT / 'profiles/v104-display-cache/sources/NativeLegacyDisplay.cpp'
wt_abi = AGY_WT / 'profiles/v91/native-build/extra/c03770f68027/OriginalLegacyFramebufferABI.h'
assert 'kIOTimeOptionsWithLeeway,vsyncNext,0' in wt_disp.read_text('utf-8')
patch_vfs_overlay(dov, {'NativeLegacyDisplay.cpp': str(wt_disp), 'OriginalLegacyFramebufferABI.h': str(wt_abi)})
dov_p = WORK / 'disp-h19.overlay.json'
dov_p.write_text(json.dumps(dov), encoding='utf-8')
dcmd[dcmd.index('-ivfsoverlay') + 1] = str(dov_p)
raw_disp = WORK / 'NativeLegacyDisplay.raw.o'
dcmd[dcmd.index('-o') + 1] = str(raw_disp)
ins_d = dcmd.index('-cc1') + 1
dcmd = dcmd[:ins_d] + [
    *MACRO_PREFIX_FLAGS,
    '-I', str(AGY_WT / 'profiles/v91/native-build/extra/c03770f68027'),
    '-I', str(AGY_WT / 'profiles/v104-display-cache/sources'),
    '-I', str(AGY_WT / 'profiles/v95-fbwc-pairs/sources'),
    '-I', str(AGY_WT / 'drivers/EldenDisplay'),
    '-I', str(AGY_WT / 'drivers/EldenFramebuffer'),
    '-I', str(AGY_WT / 'drivers/EldenGpu'),
    '-I', str(AGY_WT / 'scripts/driver-patches'),
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/units-failed-mdarwin2/working/EldenDisplayGlue',
    '-I', '/root/elden-r86-work/clean-bt-kernel-linux2/source/xnu/iokit',
    '-target-feature', '-neon', '-target-feature', '-fp-armv8',
] + dcmd[ins_d:]
run(dcmd, 'disp-compile-h19', WORK, cwd=WORK, env=env)
assert_zero_fp_simd_obj(raw_disp, 'NativeLegacyDisplay.raw.o')
late_disp = WORK / 'NativeLegacyDisplay.late.o'
shutil.copy2(raw_disp, late_disp)
subprocess.run([
    str(LLVM_BIN / 'llvm-objcopy'),
    '--remove-section=__DATA,__mod_init_func',
    '--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp',
    str(late_disp),
], check=True)
assert mod_init_size(late_disp) == 0
disp_ar = WORK / 'libNativeLegacyDisplay.late.a'
shutil.copy2(H18D_110G / 'libNativeLegacyDisplay.late.a', disp_ar)
subprocess.run([str(LLVM_AR), 'r', str(disp_ar), str(late_disp)], check=True)
subprocess.run([str(LLVM_BIN / 'llvm-ranlib'), str(disp_ar)], check=True)
print(f'[PASS] libNativeLegacyDisplay.late.a rebuilt (PriorityHigh+0-leeway VSync, 0 FP/SIMD)', flush=True)

# ---------------------------------------------------------------------------
# 4. Update link.filelist + link_cmd.json & Relink + Prelink 30/30
# ---------------------------------------------------------------------------
orig_fl = (H18D_110G / 'link.filelist').read_text('utf-8').splitlines()
replace_by_idx = {
    f'/{idx}-attempt1.o': str(obj) for idx, obj in rebuilt_xnu.items()
}
replace_by_name = {
    '/start.o': str(rebuilt_xnu[304]),
    '/pmap.o': str(rebuilt_xnu[266]),
    '/caches_asm.o': str(rebuilt_xnu[284]),
    '/kern_exec.o': str(ke_obj),
}
new_fl = []
replaced_set = set()
for line in orig_fl:
    hit = None
    for suf, dst in replace_by_idx.items():
        if line.endswith(suf):
            hit = dst; replaced_set.add(suf); break
    if not hit:
        for suf, dst in replace_by_name.items():
            if line.endswith(suf):
                hit = dst; replaced_set.add(suf); break
    new_fl.append(hit or line)
# Verify every single rebuilt object was substituted into link.filelist!
for idx, obj in rebuilt_xnu.items():
    assert str(obj) in new_fl, f'Missing rebuilt XNU job {idx} ({obj.name}) in link.filelist!'
assert str(ke_obj) in new_fl, 'Missing rebuilt kern_exec.o in link.filelist!'
fl_p = WORK / 'link.filelist'
fl_p.write_text('\n'.join(new_fl) + '\n', encoding='utf-8')
print(f'[PASS] link.filelist updated ({len(replaced_set)} targets swapped: {sorted(replaced_set)})', flush=True)

lc = json.loads((H18E_110G / 'link_cmd.json').read_text('utf-8'))
native_macho = WORK / 'native.macho'
new_lc = []
skip_next = False
swapped_fl = False
for i, a in enumerate(lc):
    if skip_next:
        skip_next = False; continue
    if a == '-o':
        new_lc += ['-o', str(native_macho)]; skip_next = True
    elif a == '-filelist':
        new_lc += ['-filelist', str(fl_p)]; skip_next = True; swapped_fl = True
    elif a.startswith('-Wl,-filelist,'):
        new_lc.append(f'-Wl,-filelist,{fl_p}'); swapped_fl = True
    elif 'libNativeLegacyDisplay.late.a' in a:
        new_lc.append(f'-Wl,-force_load,{disp_ar}')
    else:
        new_lc.append(a)
assert swapped_fl, 'Failed to swap -filelist in link_cmd.json!'
(WORK / 'link_cmd.json').write_text(json.dumps(new_lc, indent=2), encoding='utf-8')
run(new_lc, 'relink-h19-110g', WORK, env=env)
assert mod_init_size(native_macho) == 824
# HARD BINARY GATE: verify native.macho ACTUALLY linked our new H19 kern_exec + Oryon SSBS2 + TLBIRANGE!
nm_strings = subprocess.check_output(['strings', str(native_macho)], text=True)
assert '/private/var/db/.elden_ls_reseed_h19' in nm_strings, 'native.macho missing H19 kern_exec!'
nm_syms = subprocess.check_output([str(LLVM_BIN / 'llvm-nm'), str(native_macho)], text=True)
assert '_gARM_FEAT_TLBIRANGE' in nm_syms, 'native.macho missing _gARM_FEAT_TLBIRANGE!'
print(f'[PASS] native.macho relinked & binary-verified ({native_macho.stat().st_size} B, mod_init=824, H19 kern_exec + Oryon SSBS2/TLBIRANGE)', flush=True)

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
run(pre, 'prelink-h19-110g', WORK, cwd=WORK, env=env)
meta = json.loads(k_json.read_text('utf-8'))
assert verify_original_executables(k_macho, meta, orig_meta['original_executable_sha256']) == 30
print(f'[PASS] prelink 30/30 ({k_macho.stat().st_size} B)', flush=True)

entry_dir = WORK / 'entry'
run([
    sys.executable, str(AGY_WT / 'tools/prepare_v91_entry.py'),
    '--kernel', str(k_macho), '--plan', str(k_json),
    '--output', str(entry_dir), '--clang', str(CLANG),
], 'entry-h19-110g', WORK, cwd=WORK, env=env)
ek_b = (entry_dir / 'kernel.macho').read_bytes()

# ---------------------------------------------------------------------------
# 5. Repack NGPUADD2 with W51-S20 + bin/elden-appregd + daemons/org.unixnu.elden.appregd.plist
#    AND update StaticTrustCache (replace W51-S19c CDHash -> W51-S20 + append 1-entry module for elden-appregd)
# ---------------------------------------------------------------------------
h18d_img = (H18D / 'boot-signed-h18d-fix-120hz-pen.img').read_bytes()
ks = struct.unpack_from('<I', h18d_img, 8)[0]
decomp = gzip.decompress(h18d_img[4096:4096 + ks])
fat_off = decomp.find(b'ELDENRAM   ') - 43
fat_r = Fat(decomp[fat_off:])
adt_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.adt')
tc_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.trustcache')
gpu_b = fat_r.read('EFI/UniXNU/Payloads/kernel.macho.gpuaddon')

assert gpu_b[:8] == b'NGPUADD2'
count, zero, total = struct.unpack_from('<IIQ', gpu_b, 8)
assert zero == 0 and total == len(gpu_b)
off = 24
entries = []
w51s20_bytes = W51S20_BIN.read_bytes()
w51s20_cr_bytes = W51S20_CR.read_bytes()
appregd_bytes = APPREGD_BIN.read_bytes()
appregd_plist_bytes = APPREGD_PLIST.read_bytes()
replaced_bin = replaced_cr = False
for _ in range(count):
    pl, mode, rs, ps = struct.unpack_from('<IIQQ', gpu_b, off)
    off += 24
    rel = gpu_b[off:off + pl - 1].decode('utf-8')
    off += (pl + 7) & ~7
    packed = gpu_b[off:off + ps]
    off += (ps + 7) & ~7
    if rel == 'addons/NativeAdrenoMetalV2.bundle/NativeAdrenoMetalV2':
        packed = zlib.compress(w51s20_bytes, 9); rs = len(w51s20_bytes); replaced_bin = True
    elif rel == 'addons/NativeAdrenoMetalV2.bundle/_CodeSignature/CodeResources':
        packed = zlib.compress(w51s20_cr_bytes, 9); rs = len(w51s20_cr_bytes); replaced_cr = True
    entries.append((rel, mode, rs, packed))
assert off == len(gpu_b) and replaced_bin and replaced_cr
# Add elden-appregd binary (/usr/libexec/elden-appregd) & LaunchDaemon plist
entries.append(('bin/elden-appregd', 0o755, len(appregd_bytes), zlib.compress(appregd_bytes, 9)))
entries.append(('daemons/org.unixnu.elden.appregd.plist', 0o644, len(appregd_plist_bytes), zlib.compress(appregd_plist_bytes, 9)))
entries.sort(key=lambda x: x[0])
body = bytearray()
for rel, mode, rs, packed in entries:
    enc = rel.encode('utf-8') + b'\0'
    body += struct.pack('<IIQQ', len(enc), mode, rs, len(packed))
    body += enc + bytes(-len(enc) % 8)
    body += packed + bytes(-len(packed) % 8)
gpu_new = b'NGPUADD2' + struct.pack('<IIQ', len(entries), 0, 24 + len(body)) + bytes(body)
print(f'[PASS] NGPUADD2 repacked ({len(entries)} files, {len(gpu_new)} B, W51-S20 + elden-appregd)', flush=True)

# Rebuild multi-module TrustCache container:
# Header = uint32 count + count*uint32 offsets (padded to 16B alignment) + module blobs
assert tc_b.count(OLD_METAL_CDHASH) == 1
tc_replaced = tc_b.replace(OLD_METAL_CDHASH, NEW_METAL_CDHASH, 1)
mcnt = struct.unpack_from('<I', tc_replaced, 0)[0]
moffs = list(struct.unpack_from(f'<{mcnt}I', tc_replaced, 4))
mods = []
for i, o in enumerate(moffs):
    end = moffs[i + 1] if i + 1 < mcnt else len(tc_replaced)
    mods.append(tc_replaced[o:end])
# Build 1-entry TrustCache v2 module (48 bytes: ver=2, uuid=16B, count=1, cdhash=20B, hash_type=2, flags=0, pad=2B)
# Verify tail module format first
tail_mod = mods[-1]
assert len(tail_mod) == 48 and struct.unpack_from('<I', tail_mod, 0)[0] == 2 and struct.unpack_from('<I', tail_mod, 20)[0] == 1
tail_suffix = tail_mod[44:48]  # preserve exact hash_type/flags/pad (e.g. \x02\x00\x00\x00)
appregd_uuid = hashlib.sha256(b'org.unixnu.elden.appregd:' + APPREGD_CDHASH).digest()[:16]
appregd_mod = struct.pack('<I16sI', 2, appregd_uuid, 1) + APPREGD_CDHASH + tail_suffix
assert len(appregd_mod) == 48
mods.append(appregd_mod)
new_mcnt = len(mods)
hdr_sz = ((4 + 4 * new_mcnt) + 15) & ~15
cur_off = hdr_sz
new_offs = []
for m in mods:
    new_offs.append(cur_off)
    cur_off += len(m)
tc_hdr = bytearray(hdr_sz)
struct.pack_into('<I', tc_hdr, 0, new_mcnt)
for i, o in enumerate(new_offs):
    struct.pack_into('<I', tc_hdr, 4 + 4 * i, o)
tc_new = bytes(tc_hdr) + b''.join(mods)
assert NEW_METAL_CDHASH in tc_new and APPREGD_CDHASH in tc_new
print(f'[PASS] TrustCache rebuilt: {mcnt}->{new_mcnt} modules ({len(tc_new)} B, W51-S20 + elden-appregd)', flush=True)

# ---------------------------------------------------------------------------
# 6. Package & AVB-sign boot-signed-h19-110g-120hz-pen.img (+ 165hz-full.img)
# ---------------------------------------------------------------------------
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

def make_img(name, new_args):
    args_len = len(new_args.replace('@SESSION@', '0' * 16).encode('utf-8'))
    assert args_len <= 1023 and 'elden-audio=0' in new_args
    tpl = base_tpl.replace(f'args = "{old_args}"', f'args = "{new_args}"', 1)
    ident = (
        ek_b + tpl.encode() + adt_b
        + hashlib.sha256(tc_new).digest() + hashlib.sha256(gpu_new).digest()
        + hashlib.sha256(shim_b).digest() + hashlib.sha256(data_b).digest()
    )
    sess = hashlib.sha256(ident).hexdigest()[:16]
    menu = tpl.replace('@SESSION@', sess)
    fat_img = build_fat16_84m({
        'EFI/BOOT/BOOTAA64.EFI': loader_b,
        'EFI/UniXNU/unixnu.toml': menu.encode('utf-8'),
        'EFI/UniXNU/Payloads/kernel.macho': ek_b,
        'EFI/UniXNU/Payloads/data.packed': data_b,
        'EFI/UniXNU/Payloads/kernel.macho.trustcache': tc_new,
        'EFI/UniXNU/Payloads/kernel.macho.adt': adt_b,
        'EFI/UniXNU/Payloads/kernel.macho.gpuaddon': gpu_new,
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
    print(f'[PASS] {name} session={sess} sha256={chk.sha256} args={args_len}B fat_free={free_b/1048576:.2f}MiB AVB=OK', flush=True)

make_img('boot-signed-h19-110g-120hz-pen.img', old_args)
make_img('boot-signed-h19-110g-165hz-full.img', old_args.replace('elden-dpu-hz=120', 'elden-dpu-hz=165', 1))
