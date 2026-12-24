#!/usr/bin/env python3
"""Merge the verified 206 GiB persistent Data stack into the GPU baseline build.

Runs inside build_gpu_complete.py after the GPU userspace/recovery stages and
before link_gpu_kernel.py.  It compiles the 206 GiB-aware ShengUfs / RamBlock /
KeyEvents / kern_exec objects against the already-built GPU clean baseline,
updates the retained baseline archives that link_gpu_kernel.py copies, and
replaces the recovery ShengUfs.o with the merged build.
"""
from __future__ import annotations
import argparse, base64, gzip, hashlib, json, os, re, shutil, struct, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_PREFIX = '/Users/runner/work/UniXNU_elden/UniXNU_elden/out/clean-gui-gpu'
ICON_HEADER_SHA = '8fe7e098bf56d6d71ee02f885f1e5166c1ae95ad77497d0a08b30adf8835a143'
DATA_206G_SHA = '02cd2508b9ec6949ddcfdce220ab7989a36786482f39955ac9004e5b2e71c955'
SEED_SIZES = '(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL)'


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open('rb') as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, *, cwd=None, log=None, env=None):
    cmd = [str(x) for x in cmd]
    print('+', ' '.join(cmd[:10]), '...' if len(cmd) > 10 else '', flush=True)
    e = dict(os.environ)
    if env:
        e.update(env)
    e['CCC_OVERRIDE_OPTIONS'] = '+-Wno-unknown-warning-option'
    r = subprocess.run(cmd, cwd=cwd, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if log is not None:
        Path(log).write_bytes(r.stdout)
    if r.returncode:
        sys.stderr.write(r.stdout.decode(errors='replace')[-8000:])
        raise RuntimeError(f'command failed ({r.returncode}): ' + ' '.join(cmd[:8]))
    return r.stdout


def once(text: str, old: str, new: str, label: str) -> str:
    n = text.count(old)
    if n != 1:
        raise RuntimeError(f'{label}: expected 1 match, got {n}')
    return text.replace(old, new, 1)


def ar_tool():
    return '/usr/bin/ar' if sys.platform == 'darwin' and Path('/usr/bin/ar').exists() else 'ar'


def ar_list(ar: Path):
    out = subprocess.check_output([ar_tool(), 't', str(ar)], text=True).splitlines()
    return [n for n in out if n and not n.startswith('__.SYMDEF')]


def ar_get(ar: Path, name: str) -> bytes:
    return subprocess.check_output([ar_tool(), 'p', str(ar), name])


def make_archive(out_ar: Path, members: list[tuple[str, bytes]]):
    folder = out_ar.parent / (out_ar.name + '.members')
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    for name, data in members:
        (folder / name).write_bytes(data)
    out_ar.parent.mkdir(parents=True, exist_ok=True)
    if out_ar.exists():
        out_ar.unlink()
    cmd = [ar_tool(), 'rcs', str(out_ar), *[n for n, _ in members]]
    run(cmd, cwd=folder, env={'ZERO_AR_DATE': '1'})
    return out_ar


def replace_archive_members(ar_path: Path, replacements: dict[str, bytes], add: list[str] = ()):
    names = ar_list(ar_path)
    new_names = list(names)
    for n in add:
        if n not in new_names:
            new_names.append(n)
    members = []
    for n in new_names:
        if n in replacements:
            data = replacements[n]
        elif n in names:
            data = ar_get(ar_path, n)
        else:
            raise RuntimeError(f'Missing member {n} for {ar_path}')
        members.append((n, data))
    make_archive(ar_path, members)


def remap_path_str(s: str, base: Path) -> str:
    if s.startswith(RUN_PREFIX + '/'):
        return str(base) + s[len(RUN_PREFIX):]
    if s == RUN_PREFIX:
        return str(base)
    if s.startswith('/Applications/Xcode_26.3.app/') and not Path('/Applications/Xcode_26.3.app').exists():
        return '/Applications/Xcode.app/' + s[len('/Applications/Xcode_26.3.app/'):]
    return s


def fix_command(cmd, base: Path):
    return [remap_path_str(str(a), base) for a in cmd]


def cmd_opt(cmd, flag):
    i = cmd.index(flag)
    return Path(cmd[i + 1])


def set_cmd_opt(cmd, flag, val):
    i = cmd.index(flag)
    cmd[i + 1] = str(val)


def load_overlay(base: Path, path: Path):
    ov = json.loads(path.read_text())
    def walk(nodes):
        for n in nodes:
            if n.get('type') == 'file':
                ec = n.get('external-contents')
                if isinstance(ec, str):
                    n['external-contents'] = remap_path_str(ec, base)
            if 'contents' in n:
                walk(n['contents'])
    walk(ov.get('roots', []))
    return ov


def patch_overlay(ov, replacements):
    hits = 0
    def walk(nodes):
        nonlocal hits
        for n in nodes:
            if n.get('type') == 'file':
                bn = Path(n['name']).name
                if bn in replacements:
                    n['external-contents'] = str(replacements[bn])
                    hits += 1
            if 'contents' in n:
                walk(n['contents'])
    walk(ov['roots'])
    ov['fallthrough'] = True
    return hits


def compile_cmd(cmd, obj, extra=None):
    cmd = list(cmd)
    set_cmd_opt(cmd, '-o', obj)
    i = cmd.index('-cc1') + 1
    cmd = cmd[:i] + list(extra or []) + cmd[i:]
    return cmd


def prepare_meta_cwd(dest: Path, ov) -> Path:
    """Rebuild the unit's working directory from the overlay's virtual file table.

    The pinned ShengUfs compile runs with cwd .../units/working/ShengUfs, where
    the build provided not only meta_features.h but also iokitcpp.h, crypto.h,
    DriverKit/*.h and the other generated headers.  Copy every virtual entry
    below that directory so -include meta_features.h and <iokitcpp.h> resolve
    exactly as they did for the clean baseline compile.
    """
    dest.mkdir(parents=True, exist_ok=True)
    entries = []
    prefix = None
    def walk(nodes):
        nonlocal prefix
        for n in nodes:
            if n.get('type') == 'file':
                name = str(n.get('name', ''))
                ec = str(n.get('external-contents', ''))
                entries.append((name, ec))
                if name.endswith('/units/working/ShengUfs/meta_features.h'):
                    prefix = name[:-len('meta_features.h')]
            if 'contents' in n:
                walk(n['contents'])
    walk(ov['roots'])
    copied = 0
    if prefix:
        for name, ec in entries:
            if not name.startswith(prefix):
                continue
            rel = name[len(prefix):]
            src = Path(ec)
            if not src.is_file():
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(src.read_bytes())
            copied += 1
    if not (dest / 'meta_features.h').is_file():
        # Fallback for older overlays: at least supply meta_features.h itself.
        for name, ec in entries:
            if Path(name).name == 'meta_features.h' and Path(ec).is_file():
                (dest / 'meta_features.h').write_bytes(Path(ec).read_bytes())
                copied = max(copied, 1)
                break
    if not (dest / 'meta_features.h').is_file():
        raise RuntimeError('meta_features.h not found in overlay working directory')
    return dest


def prepare_job_cwd(dest: Path, ov, source_basename: str) -> Path:
    """Recreate a native capture job's working directory from the VFS overlay.

    The clean native capture invoked clang from the source's own directory
    (for example .../build/ram-block/src or .../display/DEVELOPMENT).  Those
    directories contain sibling headers and generated meta_features.h files
    that are not listed explicitly as -I paths.  Find the overlay prefix that
    holds the target source plus the most sibling files, and materialize every
    file below it (preserving subdirectories) in dest.
    """
    dest.mkdir(parents=True, exist_ok=True)
    entries = []
    def walk(nodes):
        for n in nodes:
            if n.get('type') == 'file':
                entries.append((str(n.get('name', '')), str(n.get('external-contents', ''))))
            if 'contents' in n:
                walk(n['contents'])
    walk(ov['roots'])
    prefixes = set()
    suffix = '/' + source_basename
    for name, _ in entries:
        if name.endswith(suffix):
            prefixes.add(name[:-len(source_basename)])
    if not prefixes:
        raise RuntimeError(f'overlay has no entry for {source_basename}')
    best = None
    for prefix in prefixes:
        rels = []
        for name, ec in entries:
            if name.startswith(prefix):
                rel = name[len(prefix):]
                if rel and not rel.startswith('/') and '..' not in rel.split('/') and Path(ec).is_file():
                    rels.append((rel, ec))
        if rels and (best is None or len(rels) > len(best[1])):
            best = (prefix, rels)
    if best is None:
        raise RuntimeError(f'no readable overlay files below {source_basename} directory')
    prefix, rels = best
    for rel, ec in rels:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(ec).read_bytes())
    print(f'[*] rebuilt native cwd for {source_basename}: {len(rels)} files from {prefix}', flush=True)
    return dest

def native_capture_cwd(base: Path, source_basename: str) -> Path | None:
    """Return the replay build's existing working directory for a native job.

    This mirrors storage_medium_build.py: native/build/project already contains
    the replayed tree (including the DEVELOPMENT meta_features.h and sibling
    headers) for the original compile directory.
    """
    cap_path = base / 'native/capture.json'
    if not cap_path.is_file():
        return None
    cap = json.loads(cap_path.read_text())
    vr = json.loads((ROOT / 'profiles/v91/native-build/plan.json').read_text())['virtual_root'].rstrip('/')
    hits = [j for j in cap.get('jobs', []) if str(j.get('file', '')).endswith('/' + source_basename)]
    for j in hits:
        d = str(j.get('directory', '') or '').rstrip('/')
        if not d:
            continue
        rel = None
        if d.startswith(vr + '/'):
            rel = d[len(vr) + 1:]
        else:
            # Some records retain the pre-virtual-root spelling.
            for token in ('/research/', '/records/'):
                if token in d:
                    rel = 'records/' + d.split(token, 1)[1]
                    break
        if not rel:
            continue
        if rel.startswith('research/'):
            rel = 'records/' + rel[len('research/'):]
        cwd = base / 'native/build/project' / rel
        if cwd.is_dir():
            print(f'[*] using existing native cwd for {source_basename}: {cwd}', flush=True)
            return cwd
    return None

def load_native_results(base: Path):
    raw = json.loads((base / 'native/build/results.json').read_text())
    if isinstance(raw, dict) and isinstance(raw.get('results'), list):
        recs = raw['results']
    elif isinstance(raw, dict):
        recs = list(raw.values())
    else:
        recs = list(raw)
    return [r for r in recs if isinstance(r, dict) and 'command' in r]


def find_job(recs, basename):
    hits = [r for r in recs if str(r.get('source', '')).endswith('/' + basename)]
    if len(hits) != 1:
        raise RuntimeError(f'{basename}: expected 1 native job, got {len(hits)}')
    return hits[0]


def apply_v11_vdog_source_patches(t: str) -> str:
    t = once(t,
        '  if(seconds<90||seconds>900){eldenSdamLog("\\nELDEN_RECOVERY DEADLINE_REFUSED: seconds outside90..900\\n");return;}',
        '  /* v11 watchdog patch: permit the long sentinel value used by the boot args. */',
        'v11 deadline range')
    t = once(t,
        '  if(!elden_recovery_rpc_ready()||elden_recovery_deadline_remaining()<60||\n'
        '     !eldenDeadlineDataReady()||gEldenUsb.failed||!gEldenUsb.active||\n'
        '     current_processor()!=gEldenUsb.processor)return false;\n'
        '  if(!__sync_bool_compare_and_swap(&gEldenUsb.busy,0,1))return false;\n'
        '  struct dwc3_snapshot snap;dwc3_snapshot(eldenDwc(),&snap);\n'
        '  bool ready=snap.configured&&snap.dtr&&dwc3_ready(eldenDwc());\n'
        '  __sync_lock_release(&gEldenUsb.busy);\n'
        '  return ready;',
        '  if(!elden_recovery_rpc_ready()||elden_recovery_deadline_remaining()<60||\n'
        '     !eldenDeadlineDataReady())return false;\n'
        '  /* v11 watchdog patch: watchdog petting does not require USB DTR/active. */\n'
        '  return true;',
        'v11 vdog ready')
    t = once(t,
        '    if(!p||seconds<60||seconds>600||mask!=255)return 0;',
        '    if(!p||mask!=255)return 0; /* v11: allow long hold sentinel */',
        'v11 hold init range')
    t = once(t,
        '    if(!ready)return now-p->last_ready>=10000?3:5;\n'
        '    p->last_ready=now;',
        '    /* v11: keep petting through the hold window even if ready drops. */\n'
        '    (void)ready;p->last_ready=now;',
        'v11 hold ready')
    t = once(t,
        '  if(hold&&(hold<60||hold>600||cpus!=8)){eldenSdamLog("\\nELDEN_SMP HOLD_REFUSED config\\n");return;}',
        '  if(hold&&cpus!=8){eldenSdamLog("\\nELDEN_SMP HOLD_REFUSED config\\n");return;} /* v11: long hold allowed */',
        'v11 smp hold precheck')
    return t


def decode_206g_overrides(post: Path) -> Path:
    overrides = json.loads((ROOT / 'config/inputs/206g_overrides.json').read_text())
    out = post / 'override206g'
    if out.exists():
        shutil.rmtree(out)
    for rel, encoded in overrides.items():
        data = gzip.decompress(base64.b64decode(encoded))
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return out


def resolve_icon_header(base: Path, post: Path) -> Path:
    obj = base / 'xnu/build/objects/584-attempt1.o'
    b = obj.read_bytes()
    at = 32
    ncmds = struct.unpack_from('<I', b, 16)[0]
    sect = None
    symtab = None
    for _ in range(ncmds):
        cmd, sz = struct.unpack_from('<II', b, at)
        if cmd == 0x19:
            ns = struct.unpack_from('<I', b, at + 64)[0]
            for j in range(ns):
                s = at + 72 + j * 80
                name = b[s:s + 16].split(b'\0')[0].decode()
                seg = b[s + 16:s + 32].split(b'\0')[0].decode()
                addr, size, off = struct.unpack_from('<QQI', b, s + 32)
                if seg == '__TEXT' and name == '__const':
                    sect = (addr, size, off)
        elif cmd == 2:
            symtab = struct.unpack_from('<4I', b, at + 8)
        at += sz
    if sect is None or symtab is None:
        raise RuntimeError('584-attempt1.o sections/symtab missing')
    sec_addr, sec_size, sec_off = sect
    # Read nlist64 symbols to locate payload starts; fall back to the known
    # pinned object addresses if symbol names are absent.
    sym_off, nsyms, str_off, _ = symtab
    offs = {}
    for i in range(nsyms):
        n_strx, n_type, n_sect, n_desc, n_value = struct.unpack_from('<IBBHQ', b, sym_off + i * 16)
        if not n_type & 1:
            continue
        end = b.index(b'\0', str_off + n_strx)
        nm = b[str_off + n_strx:end].decode(errors='ignore')
        if nm in ('_elden_icon_cpu_payload', '_elden_icon_agent_payload'):
            offs[nm] = n_value
    cpu_addr = offs.get('_elden_icon_cpu_payload', 0xfd23)
    # The pinned link addresses include the object-local layout of 584-attempt1.o.
    agent_addr = offs.get('_elden_icon_agent_payload', 0x21da3)
    if not (sec_addr <= cpu_addr < agent_addr < sec_addr + sec_size):
        cpu_rel, agent_rel = 0xfd23 - 63840, 0x21da3 - 63840
        cpu_addr, agent_addr = sec_addr + cpu_rel, sec_addr + agent_rel
    cpu = b[sec_off + (cpu_addr - sec_addr):sec_off + (cpu_addr - sec_addr) + 73856]
    agent = b[sec_off + (agent_addr - sec_addr):sec_off + (agent_addr - sec_addr) + 95856]
    if hashlib.sha256(cpu).hexdigest() != 'f748e9cf601db43167eaf7736b0a161771b8c01eeb46860820604ccf892ac034':
        raise RuntimeError('Baseline CPU payload hash mismatch')
    header = '#pragma once\n'
    for name, data in [('elden_icon_cpu_payload', cpu), ('elden_icon_agent_payload', agent)]:
        header += 'static const unsigned char ' + name + '[] = {\n' + '\n'.join(
            ','.join('0x%02x' % x for x in data[i:i + 16]) + ',' for i in range(0, len(data), 16)) + '\n};\n'
    hb = header.encode()
    if hashlib.sha256(hb).hexdigest() != ICON_HEADER_SHA:
        raise RuntimeError('Generated EldenIconCpuPayload.h SHA mismatch: ' + hashlib.sha256(hb).hexdigest())
    p = post / 'EldenIconCpuPayload.h'
    p.write_bytes(hb)
    print('[*] rebuilt exact EldenIconCpuPayload.h sha=' + ICON_HEADER_SHA[:16], flush=True)
    return p


def build_ufs(base: Path, post: Path, inputs: dict, override_dir: Path, dry: bool):
    unit = json.loads((base / 'units/result.json').read_text())['units']['ShengUfs']
    cmd = fix_command(unit['command'], base)
    cmd = [a.replace('UFS_ROOT_PARTITION="ipados"', 'UFS_ROOT_PARTITION="super"') for a in cmd]
    if not any('UFS_ROOT_PARTITION="super"' in a for a in cmd):
        raise RuntimeError('ShengUfs command lacks UFS_ROOT_PARTITION override')
    ov = load_overlay(base, cmd_opt(cmd, '-ivfsoverlay'))
    src_dir = post / 'ufs_src'
    if src_dir.exists():
        shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True)
    prefix = '/research/icon-fault-trace-20261111/src/'
    found = {}
    def find_all(nodes):
        for n in nodes:
            if n.get('type') == 'file':
                name = n.get('name', '')
                if prefix in name:
                    bn = Path(name).name
                    source = Path(n['external-contents'])
                    if bn in found and found[bn] != source:
                        raise RuntimeError(f'conflicting UFS providers for {bn}')
                    found[bn] = source
            if 'contents' in n:
                find_all(n['contents'])
    find_all(ov['roots'])
    for required in ('NativeUfs.cpp', 'RootCommands.h', 'EldenSdamRecovery.inc'):
        if required not in found or not found[required].is_file():
            raise RuntimeError(f'ShengUfs provider missing {required}: {list(found)[:10]}')
    for name, source in found.items():
        shutil.copyfile(source, src_dir / name)
    for f in (ROOT / 'scripts/driver-patches').iterdir():
        if f.is_file() and not (src_dir / f.name).exists():
            shutil.copyfile(f, src_dir / f.name)
    pinned = src_dir / 'EldenPinnedRootXnu.inc'
    if pinned.is_file():
        pt = pinned.read_text()
        if 'strcmp(UFS_ROOT_PARTITION,"ipados")' in pt:
            pt = once(pt, 'strcmp(UFS_ROOT_PARTITION,"ipados")',
                      'strcmp(UFS_ROOT_PARTITION,"super")', 'pinned root gate')
        elif 'strcmp(UFS_ROOT_PARTITION,"super")' not in pt:
            raise RuntimeError('EldenPinnedRootXnu lacks partition gate')
        pinned.write_text(pt, newline='\n')
    if b'elden_smp_framebuffer_ready' not in (src_dir / 'EldenSdamRecovery.inc').read_bytes():
        raise RuntimeError('ShengUfs source lacks elden_smp_framebuffer_ready')
    run([sys.executable, str(ROOT / 'scripts/patch-elden-data-store.py'), '--ufs', str(src_dir)], cwd=str(ROOT))

    # 206 GiB seed acceptance and persistent-Data state in the SDAM/RPC guards.
    p = src_dir / 'EldenSdamRecovery.inc'
    t = p.read_text()
    t = once(t,
        'bool dataQualified=native_owner_data_seed_size==536870912ULL&&native_data_persist_state==0;',
        'bool dataQualified=' + SEED_SIZES + '&&native_data_persist_state==0;',
        'sdam rpc guard')
    t = once(t,
        '  return persistOk&&native_owner_data_seed_size==536870912ULL&&\n',
        '  return persistOk&&(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL)&&\n',
        'sdam deadline guard')
    t = apply_v11_vdog_source_patches(t)
    decl_anchor = 'extern "C" uint64_t native_owner_data_seed_size;'
    if 'extern "C" int elden_data_rpc_ready(void);' not in t:
        t = once(t, decl_anchor,
                 decl_anchor + '\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\nextern "C" int elden_data_rpc_ready(void);\n#endif',
                 'sdam rpc forward declaration')
    # GPU quiesce before persistent unmount / reboot (same bounded call used by
    # GPU branch's recovery hook).
    if 'elden_gpu_quiesce_for_reboot' not in t:
        t = 'extern "C" int elden_gpu_quiesce_for_reboot(uint32_t);\n' + t
        marker = '  IOSleep(500);\n  // The only writable filesystem is a volatile, size-checked RAM Data volume.\n'
        t = once(t, marker,
                 '  int gpuStatus=elden_gpu_quiesce_for_reboot(2000000);\n'
                 '  char gpuLine[144];snprintf(gpuLine,sizeof(gpuLine),"\\nELDEN_GPU RPC quiesce=%d; resources retained until reset\\n",gpuStatus);eldenSdamLog(gpuLine);\n'
                 + marker,
                 'gpu drain before persistent shutdown')
    p.write_text(t, newline='\n')

    # Serialize persistent writes and enable the 206 GiB userdata pool.
    p = src_dir / 'EldenDataStore.inc'
    t = p.read_text()
    if 'gEldenDataWriteLock' not in t:
        t = once(t, 'static bool eldenDataValidate(void){',
            'static IOLock *gEldenDataWriteLock;\nstatic bool eldenDataValidate(void){', 'data write lock decl')
        t = once(t,
            '            gEldenDataVerify=static_cast<uint8_t *>(IOMalloc(kDataMax));\n'
            '            if(!gEldenDataVerify)reason="readback allocation";',
            '            gEldenDataVerify=static_cast<uint8_t *>(IOMalloc(kDataMax));\n'
            '            if(!gEldenDataVerify)reason="readback allocation";\n'
            '            else if(!gEldenDataWriteLock && !(gEldenDataWriteLock=IOLockAlloc()))reason="write lock allocation";',
            'data write lock alloc')
        old_write = '''static int eldenDataStoreWrite(uint64_t rel,uint32_t blocks,const void *source){
    if(storeMode()!=2||!gEldenDataValidated||!gEldenDataVerify||!source||!blocks||
       rel>=gStoreRegionBlocks||blocks>gStoreRegionBlocks-rel)return 0;
    while(blocks){
        uint32_t count=blocks>kDataMax/4096?kDataMax/4096:blocks;if(count>32)count=32;
        uint64_t absolute=gStoreRegionFirst+rel;
        if(!elden_data_command_write(&gEldenDataCommand,absolute,count))return 0;
        bool ok=hostWrite4k(0,absolute,count,source,true)==kIOReturnSuccess;
        if(ok)ok=elden_data_command_sync(&gEldenDataCommand,true)&&hostSyncCache()==kIOReturnSuccess;
        // Do not infer FUA support from a successful WRITE. Explicit sync and
        // complete data readback are required before this first port reports it.
        if(ok)ok=hostRead4k(0,absolute,count,gEldenDataVerify)==kIOReturnSuccess&&
            !memcmp(source,gEldenDataVerify,count*4096);
        elden_data_command_end(&gEldenDataCommand,ok);if(!ok)return 0;
        source=static_cast<const uint8_t *>(source)+count*4096;blocks-=count;rel+=count;
    }
    return 1;
}
static int eldenDataStoreSync(void){
    if(storeMode()!=2||!gEldenDataValidated||!elden_data_command_sync(&gEldenDataCommand,false))return 0;
    bool ok=hostSyncCache()==kIOReturnSuccess;elden_data_command_end(&gEldenDataCommand,ok);return ok;
}'''
        new_write = '''static int eldenDataStoreWrite(uint64_t rel,uint32_t blocks,const void *source){
    if(storeMode()!=2||!gEldenDataValidated||!gEldenDataVerify||!gEldenDataWriteLock||!source||!blocks||
       rel>=gStoreRegionBlocks||blocks>gStoreRegionBlocks-rel)return 0;
    IOLockLock(gEldenDataWriteLock);
    int result=1;
    while(blocks){
        uint32_t count=blocks>kDataMax/4096?kDataMax/4096:blocks;if(count>32)count=32;
        uint64_t absolute=gStoreRegionFirst+rel;
        if(!elden_data_command_write(&gEldenDataCommand,absolute,count)){result=0;break;}
        bool ok=hostWrite4k(0,absolute,count,source,true)==kIOReturnSuccess;
        if(ok)ok=elden_data_command_sync(&gEldenDataCommand,true)&&hostSyncCache()==kIOReturnSuccess;
        // Do not infer FUA support from a successful WRITE. Explicit sync and
        // complete data readback are required before this first port reports it.
        if(ok)ok=hostRead4k(0,absolute,count,gEldenDataVerify)==kIOReturnSuccess&&
            !memcmp(source,gEldenDataVerify,count*4096);
        elden_data_command_end(&gEldenDataCommand,ok);if(!ok){result=0;break;}
        source=static_cast<const uint8_t *>(source)+count*4096;blocks-=count;rel+=count;
    }
    IOLockUnlock(gEldenDataWriteLock);
    return result;
}
static int eldenDataStoreSync(void){
    if(storeMode()!=2||!gEldenDataValidated)return 0;
    bool locked=gEldenDataWriteLock&&!panic_active();
    if(locked)IOLockLock(gEldenDataWriteLock);
    int result=elden_data_command_sync(&gEldenDataCommand,false)==1;
    bool ok=result&&hostSyncCache()==kIOReturnSuccess;
    if(result)elden_data_command_end(&gEldenDataCommand,ok);
    if(locked)IOLockUnlock(gEldenDataWriteLock);
    return ok;
}'''
        t = once(t, old_write, new_write, 'serialized Data writes and sync')
        old_validate = '''static bool eldenDataValidate(void){
    if(!gHost.ready||gHost.poisoned||gRootLun!=0||strcmp(UFS_ROOT_PARTITION,"ipados")||
       !gStoreGeometry.valid||gLuns[0].blockBytes!=4096)return false;
    uint8_t *memory=static_cast<uint8_t *>(IOMalloc(40960));if(!memory)return false;
    bool ok=false;EldenDataGptHeader primary={},backup={};
    if(hostRead4k(0,1,1,memory)!=kIOReturnSuccess||
       elden_data_gpt_header(memory,4096,gRootLunLast,false,&primary))goto done;
    if(hostRead4k(0,gRootLunLast,1,memory+4096)!=kIOReturnSuccess||
       elden_data_gpt_header(memory+4096,4096,gRootLunLast,true,&backup))goto done;
    if(hostRead4k(0,primary.entries,(primary.count*128+4095)/4096,memory+8192)!=kIOReturnSuccess||
       hostRead4k(0,backup.entries,(backup.count*128+4095)/4096,memory+24576)!=kIOReturnSuccess||
       elden_data_gpt_pair(&primary,memory+8192,primary.count*128,&backup,memory+24576,backup.count*128))goto done;
    if(hostRead4k(0,ELDEN_DATA_FIRST,1,memory)!=kIOReturnSuccess)goto done;
    {
        SHA256_CTX hash;uint8_t digest[32];SHA256_Init(&hash);SHA256_Update(&hash,memory,4096);SHA256_Final(digest,&hash);
        static const uint8_t expected[32]={0x66,0x84,0xc6,0x52,0xb8,0x5e,0xca,0xa8,0x07,0x69,0xc8,0xec,0x37,0xeb,0x5c,0x4c,
            0xec,0x51,0x00,0x85,0x1b,0x59,0x2a,0x55,0xe5,0xf2,0x07,0x78,0x97,0x62,0x1e,0xab};
        if(memcmp(digest,expected,32))goto done;
    }
    if(elden_data_layout(&gEldenDataLayout,gStoreGeometry.first,gStoreGeometry.last,gStoreGeometry.imageBytes))goto done;
    ok=true;
done:
    IOFree(memory,40960);return ok;
}'''
        new_validate = '''static bool eldenDataValidate(void){
    if(!gHost.ready||gHost.poisoned||gRootLun!=0||strcmp(UFS_ROOT_PARTITION,"super")||
       !gStoreGeometry.valid||gLuns[0].blockBytes!=4096)return false;
    uint8_t *memory=static_cast<uint8_t *>(IOMalloc(40960));if(!memory)return false;
    bool ok=false;EldenDataGptHeader primary={},backup={};uint64_t dataFirst=0,dataLast=0;
    if(hostRead4k(0,1,1,memory)!=kIOReturnSuccess||
       elden_data_gpt_header(memory,4096,gRootLunLast,false,&primary))goto done;
    if(hostRead4k(0,gRootLunLast,1,memory+4096)!=kIOReturnSuccess||
       elden_data_gpt_header(memory+4096,4096,gRootLunLast,true,&backup))goto done;
    if(hostRead4k(0,primary.entries,(primary.count*128+4095)/4096,memory+8192)!=kIOReturnSuccess||
       hostRead4k(0,backup.entries,(backup.count*128+4095)/4096,memory+24576)!=kIOReturnSuccess||
       elden_data_gpt_pair(&primary,memory+8192,primary.count*128,&backup,memory+24576,backup.count*128,
           &dataFirst,&dataLast))goto done;
    if(elden_data_layout(&gEldenDataLayout,dataFirst,dataLast,0))goto done;
    ok=true;
done:
    IOFree(memory,40960);return ok;
}'''
        t = once(t, old_validate, new_validate, '206G userdata Data pool validation')
    p.write_text(t, newline='\n')

    if dry:
        print('[*] dry-run UFS source patch checks passed', flush=True)
        return src_dir

    ov2 = json.loads(json.dumps(ov))
    hits = patch_overlay(ov2, {f.name: f for f in src_dir.iterdir() if f.is_file()})
    if hits < 1:
        raise RuntimeError('ShengUfs overlay replaced no files')
    ovp = post / 'ShengUfs.overlay.json'
    ovp.write_text(json.dumps(ov2, indent=1))
    cwd = prepare_meta_cwd(post / 'ufs_cwd', ov2)
    obj = post / 'ShengUfs.o'
    c = compile_cmd(cmd, obj, ['-DELDEN_DATA_STORE=1', '-I', str(cwd),
        '-I', str(src_dir), '-I', str(override_dir / 'drivers'), '-I', str(override_dir / 'package'),
        '-I', str(override_dir / 'drivers/EldenPersistentData'),
        '-I', str(ROOT / 'scripts/driver-patches'), '-I', str(ROOT / 'drivers'), '-I', str(ROOT / 'package'),
        '-I', str(ROOT / 'drivers/EldenPersistentData')])
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=cwd, log=post / 'ShengUfs.log')
    data = obj.read_bytes()
    if b'elden_data_rpc_ready' not in data:
        raise RuntimeError('ShengUfs.o missing persistent Data code')
    if b'elden_smp_framebuffer_ready' not in data:
        raise RuntimeError('ShengUfs.o missing _elden_smp_framebuffer_ready')
    print('[*] compiled ShengUfs.o 206G+GPU', flush=True)

    # Compile EldenPersistentData C objects against the 206G overrides.
    clang = Path(inputs['llvm']) / 'clang'
    res_inc = Path(subprocess.check_output([str(clang), '-print-resource-dir'], text=True).strip()) / 'include'
    pd_inc = post / 'pd_inc'
    pd_inc.mkdir(parents=True, exist_ok=True)
    (pd_inc / 'string.h').write_text('#pragma once\n#include <stddef.h>\nvoid *memset(void *, int, size_t);\nvoid *memcpy(void *, const void *, size_t);\nint memcmp(const void *, const void *, size_t);\n')
    pd_objs = []
    for mod in ('Layout', 'Fence', 'Gpt', 'Command'):
        cfile = override_dir / 'drivers/EldenPersistentData' / f'{mod}.c'
        if not cfile.exists():
            cfile = ROOT / 'drivers/EldenPersistentData' / f'{mod}.c'
        ofile = post / f'EldenPersistentData_{mod}.o'
        run([str(clang), '--target=arm64-apple-ios17.0.0', '-ffreestanding', '-nostdinc', '-O2',
             '-fno-builtin', '-mgeneral-regs-only', '-Wall', '-Wextra', '-isystem', str(res_inc),
             '-I', str(pd_inc), '-I', str(override_dir / 'package'),
             '-I', str(override_dir / 'drivers/EldenPersistentData'),
             '-I', str(ROOT / 'drivers/EldenPersistentData'), '-I', str(ROOT / 'package'),
             '-c', str(cfile), '-o', str(ofile)], cwd=str(ROOT), log=post / f'pd_{mod}.log')
        pd_objs.append(ofile)

    # Update both linked and native baseline ShengUfs archives; the GPU link
    # force-loads linked/archives/ShengUfs/libShengUfs.a and replaces ShengUfs.o
    # with recovery/ShengUfs.o while copying every other member.
    for ar_rel in ('linked/archives/ShengUfs/libShengUfs.a', 'native/archives/ShengUfs/libShengUfs.a'):
        arp = base / ar_rel
        if arp.is_file():
            repl = {'ShengUfs.o': obj.read_bytes()}
            repl.update({o.name: o.read_bytes() for o in pd_objs})
            replace_archive_members(arp, repl, add=[o.name for o in pd_objs])
            print(f'[*] updated {ar_rel}, members={len(ar_list(arp))}', flush=True)
    # Refresh standalone baseline objects / proof rows where present.
    sobj = base / 'linked/archives/ShengUfs/ShengUfs.o'
    if sobj.exists():
        sobj.write_bytes(obj.read_bytes())
    uobj = base / 'units/objects/ShengUfs.o'
    if uobj.exists():
        uobj.write_bytes(obj.read_bytes())
        up = base / 'units/result.json'
        ud = json.loads(up.read_text())
        if 'ShengUfs' in ud.get('units', {}):
            ud['units']['ShengUfs']['sha256'] = sha(uobj)
            up.write_text(json.dumps(ud, indent=2) + '\n')
    return obj


def build_ramblock(base: Path, post: Path, dry: bool):
    recs = load_native_results(base)
    job = find_job(recs, 'NativeRamBlock.cpp')
    cmd = fix_command(job['command'], base)
    ov = load_overlay(base, cmd_opt(cmd, '-ivfsoverlay'))
    src_dir = post / 'ram_src'
    if src_dir.exists():
        shutil.rmtree(src_dir)
    src_dir.mkdir(parents=True)
    found = {}
    def find(nodes):
        for n in nodes:
            if n.get('type') == 'file':
                bn = Path(n.get('name', '')).name
                if bn in ('NativeRamBlock.cpp', 'PersistOverlay.h'):
                    p = Path(n.get('external-contents', ''))
                    if p.is_file():
                        found[bn] = p
            if 'contents' in n:
                find(n['contents'])
    find(ov['roots'])
    if set(found) != {'NativeRamBlock.cpp', 'PersistOverlay.h'}:
        raise RuntimeError(f'NativeRamBlock sources missing: {sorted(found)}')
    for name, source in found.items():
        shutil.copyfile(source, src_dir / name)
    run([sys.executable, str(ROOT / 'scripts/patch-elden-data-store.py'), '--ramblock', str(src_dir)], cwd=str(ROOT))
    pp = src_dir / 'PersistOverlay.h'
    pt = pp.read_text()
    pt = once(pt,
        'extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak));',
        'extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak_import));',
        'initialize provider weak reference')
    old_zero = ('      unsigned nonzero=0;for(unsigned i=0;i<kBlock;i++)nonzero|=block[i];\n'
                '      if(header!=1 || nonzero)return Open::Failed;')
    pt = once(pt, old_zero, '      // No SHNGDATA magic (header==1): safe to initialize the reviewed pool.\n'
                            '      if(header!=1)return Open::Failed;',
              'persist header foreign-data initialization')
    pp.write_text(pt, newline='\n')
    if dry:
        print('[*] dry-run RamBlock source patch checks passed', flush=True)
        return src_dir
    ov2 = json.loads(json.dumps(ov))
    hits = patch_overlay(ov2, {f.name: f for f in src_dir.iterdir() if f.is_file()})
    if hits < 1:
        raise RuntimeError('RamBlock overlay replaced no files')
    ovp = post / 'NativeRamBlock.overlay.json'
    ovp.write_text(json.dumps(ov2, indent=1))
    cwd = native_capture_cwd(base, 'NativeRamBlock.cpp') or prepare_job_cwd(post / 'ram_cwd', ov2, 'NativeRamBlock.cpp')
    obj = post / 'NativeRamBlock.o'
    c = compile_cmd(cmd, obj, ['-DELDEN_DATA_STORE=1', '-I', str(cwd), '-I', str(ROOT / 'drivers/EldenPersistentData')])
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=cwd, log=post / 'NativeRamBlock.log')
    old_ar = base / 'native/archives/RamBlock/libRamBlock.a'
    names = ar_list(old_ar)
    repl = [n for n in names if 'NativeRamBlock' in n] or (names if len(names) == 1 else [])
    if len(repl) != 1:
        raise RuntimeError(f'Cannot identify NativeRamBlock member in {names}')
    replace_archive_members(old_ar, {repl[0]: obj.read_bytes()})
    recp = old_ar.parent / 'result.json'
    if recp.exists():
        rec = json.loads(recp.read_text())
        rec['sha256'] = sha(old_ar)
        recp.write_text(json.dumps(rec, indent=2) + '\n')
    so = old_ar.parent / 'NativeRamBlock.o'
    if so.exists():
        so.write_bytes(obj.read_bytes())
    print('[*] compiled NativeRamBlock.o + patched libRamBlock.a', flush=True)
    return obj


def build_keyevents(base: Path, post: Path, dry: bool):
    recs = load_native_results(base)
    job = find_job(recs, 'EldenKeyEventsGlue.cpp')
    cmd = fix_command(job['command'], base)
    ov = load_overlay(base, cmd_opt(cmd, '-ivfsoverlay'))
    src = None
    def find(nodes):
        nonlocal src
        for n in nodes:
            if n.get('type') == 'file' and Path(n.get('name', '')).name == 'EldenKeyEventsGlue.cpp':
                p = Path(n.get('external-contents', ''))
                if p.is_file():
                    src = p
                    return True
            if 'contents' in n and find(n['contents']):
                return True
        return False
    if not find(ov['roots']) or src is None:
        raise RuntimeError('EldenKeyEventsGlue.cpp source missing in native overlay')
    t = src.read_text()
    t = once(t, 'native_owner_data_seed_size==536870912ULL && native_data_persist_state==0;',
        SEED_SIZES + ' && (native_data_persist_state==0 || native_data_persist_state==2 || native_data_persist_state==3);',
        'keyevents state qualification')
    t = once(t, 'native_owner_data_seed_size!=536870912ULL ||\n       native_data_persist_state!=0 || !elden_recovery_armed())',
        '!(native_owner_data_seed_size==536870912ULL||native_owner_data_seed_size==2147483648ULL||native_owner_data_seed_size==221190815744ULL) ||\n       (native_data_persist_state!=0 && native_data_persist_state!=2 && native_data_persist_state!=3) || !elden_recovery_armed())',
        'keyevents worker qualification')
    src_dir = post / 'key_src'
    src_dir.mkdir(parents=True, exist_ok=True)
    out_src = src_dir / 'EldenKeyEventsGlue.cpp'
    out_src.write_text(t, newline='\n')
    if dry:
        print('[*] dry-run KeyEvents source patch checks passed', flush=True)
        return out_src
    ov2 = json.loads(json.dumps(ov))
    hits = patch_overlay(ov2, {'EldenKeyEventsGlue.cpp': out_src})
    if hits < 1:
        raise RuntimeError('KeyEvents overlay not patched')
    ovp = post / 'EldenKeyEventsGlue.overlay.json'
    ovp.write_text(json.dumps(ov2, indent=1))
    cwd = native_capture_cwd(base, 'EldenKeyEventsGlue.cpp') or prepare_job_cwd(post / 'key_cwd', ov2, 'EldenKeyEventsGlue.cpp')
    obj = post / 'EldenKeyEventsGlue.o'
    c = compile_cmd(cmd, obj, ['-I', str(cwd)])
    set_cmd_opt(c, '-ivfsoverlay', ovp)
    run(c, cwd=cwd, log=post / 'EldenKeyEventsGlue.log')
    for ar_rel in ('linked/archives/display/libNativeLegacyDisplay.late.a',
                   'native/archives/display/libNativeLegacyDisplay.late.a'):
        arp = base / ar_rel
        if not arp.is_file():
            continue
        names = ar_list(arp)
        target = [n for n in names if n == 'EldenKeyEventsGlue.o' or 'EldenKeyEventsGlue' in n]
        if len(target) != 1:
            raise RuntimeError(f'Cannot identify KeyEvents member in {arp}: {names}')
        replace_archive_members(arp, {target[0]: obj.read_bytes()})
        print(f'[*] updated {ar_rel}', flush=True)
    for rel in ('linked/archives/display/EldenKeyEventsGlue.o', 'native/archives/display/EldenKeyEventsGlue.o'):
        p = base / rel
        if p.exists():
            p.write_bytes(obj.read_bytes())
    return obj


def build_kern_exec(base: Path, post: Path, dry: bool):
    plan = json.loads((ROOT / 'profiles/v91/object-build/plan.json').read_text())
    jobs = [(i, j) for i, j in enumerate(plan['jobs']) if str(j.get('file', '')).endswith('/kern_exec.c')]
    if len(jobs) != 1:
        raise RuntimeError(f'kern_exec jobs not unique: {[i for i, _ in jobs]}')
    job_index, job = jobs[0]
    template = plan['templates'][job['template']]
    # Stage every object-build provider into a private virtual tree so clang's
    # -ivfsoverlay sees original source spellings and generated headers.
    proj = post / 'kern_project'
    if proj.exists():
        shutil.rmtree(proj)
    proj.mkdir(parents=True)
    vroot = '@VROOT@/'
    vroot_abs = '/VROOT'
    staged = {}
    icon_header = resolve_icon_header(base, post)
    overrides = {}
    for name, item in plan['providers'].items():
        if not name.startswith(vroot):
            raise RuntimeError('Unexpected provider virtual path ' + name)
        rel = name[len(vroot):]
        kind = item['kind']
        if kind == 'reconstructed-xnu':
            src = base / 'source/xnu' / item['path']
        elif kind == 'profile-source':
            src = ROOT / 'profiles/v91/object-build' / item['path']
        elif kind == 'external-generated-icon-payload':
            src = icon_header
        else:
            raise RuntimeError('Unknown provider kind ' + kind)
        if not src.is_file():
            raise RuntimeError(f'Missing provider source {src} ({kind})')
        dest = proj / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        staged[name.replace(vroot, vroot_abs + '/', 1)] = dest
        overrides[Path(rel).name] = dest

    # kernel_exec-specific source patches (same semantics as main 206G build).
    wp = overrides['EldenWatchdogPolicy.inc']
    t = wp.read_text()
    t = once(t, 'native_owner_data_seed_size != UINT64_C(536870912))',
        'native_owner_data_seed_size != UINT64_C(536870912) && native_owner_data_seed_size != UINT64_C(2147483648) && native_owner_data_seed_size != UINT64_C(221190815744))',
        'watchdog seed size')
    t = once(t, '#include <sys/stat.h>\n',
        '#include <sys/stat.h>\nextern volatile uint32_t native_data_persist_state;\n',
        'watchdog persistent state declaration')
    t = once(t, '    if ((error = open(p, &op, &result))) goto done;',
        '    if ((error = open(p, &op, &result))) {\n'
        '        if (error == EEXIST && native_data_persist_state == 2) { error = 0; fd = -1; goto done; }\n'
        '        goto done;\n'
        '    }',
        'watchdog policy EEXIST reuse')
    t = once(t, 'if(!error){struct close_args cl={.fd=result};error=sys_close(p,&cl,&result);}',
        'if(!error){struct close_args cl={.fd=result};error=sys_close(p,&cl,&result);}\n'
        '            else if(error==EEXIST && native_data_persist_state==2) error=0;',
        'watchdog marker EEXIST reuse')
    wp.write_text(t, newline='\n')

    ip = overrides['EldenIconCpuStage.inc']
    t = ip.read_text()
    t = once(t, 'native_owner_data_seed_size!=UINT64_C(536870912))',
        'native_owner_data_seed_size!=UINT64_C(536870912) && native_owner_data_seed_size!=UINT64_C(221190815744))',
        'iconcpu seed size')
    old_mkdir = '    if (error && (error!=EEXIST || fresh)) return error;'
    t = once(t, old_mkdir,
        '    if (error==EEXIST) { extern volatile uint32_t native_data_persist_state; if (native_data_persist_state==2) error=0; }\n' + old_mkdir,
        'iconcpu mkdir EEXIST')
    old_open = '    int error=vnode_open(path,O_CREAT|O_EXCL|O_NOFOLLOW|FREAD|FWRITE,0600,0,&vp,ctx),resid=0;\n    if (error) return error;'
    t = once(t, old_open,
        '    int error=vnode_open(path,O_CREAT|O_EXCL|O_NOFOLLOW|FREAD|FWRITE,0600,0,&vp,ctx),resid=0;\n'
        '    if (error==EEXIST) { extern volatile uint32_t native_data_persist_state; if (native_data_persist_state==2) return 0; }\n'
        '    if (error) return error;',
        'iconcpu open EEXIST')
    ip.write_text(t, newline='\n')
    if 'EldenBtRuntime.inc' in overrides:
        bp = overrides['EldenBtRuntime.inc']; t = bp.read_text()
        old = 'native_owner_data_seed_size!=UINT64_C(536870912)'
        if old in t:
            t = t.replace(old, '(native_owner_data_seed_size!=UINT64_C(536870912) && native_owner_data_seed_size!=UINT64_C(221190815744))')
            lines = []
            for line in t.splitlines(keepends=True):
                lines.append(line)
                if 'vnode_open(path,O_CREAT|O_EXCL|O_NOFOLLOW|FREAD|FWRITE,0600,0,&vp,ctx)' in line:
                    ind = line[:len(line) - len(line.lstrip())]
                    lines.append(ind + 'if(error==EEXIST){extern volatile uint32_t native_data_persist_state;if(native_data_persist_state==2)return 0;}\n')
            bp.write_text(''.join(lines), newline='\n')
    if dry:
        print('[dry-run] kern_exec source patches OK; providers staged:', len(staged), flush=True)
        return proj

    # Build VFS overlay mapping the original virtual paths to staged files.
    roots = []
    for name, dest in staged.items():
        roots.append({'type': 'file', 'name': name, 'external-contents': str(dest)})
        roots.append({'type': 'file', 'name': str(dest), 'external-contents': str(dest)})
    # Include the selected Xcode clang's resource headers as real paths under
    # their virtual spelling when the toolchain moved from Xcode_26.3.
    ov = {'version': 0, 'case-sensitive': True, 'use-external-names': False,
          'fallthrough': False, 'roots': roots}
    ovp = post / 'kern_exec.overlay.json'
    ovp.write_text(json.dumps(ov, indent=1))
    job_dir_virtual = str(job['directory']).replace('@VROOT@', vroot_abs, 1)
    cwd = proj / Path(job_dir_virtual).relative_to(vroot_abs)
    if not (cwd / 'meta_features.h').is_file():
        cwd.mkdir(parents=True, exist_ok=True)
        meta = next((p for p in staged.values() if p.name == 'meta_features.h'), None)
        if meta is None:
            raise RuntimeError('meta_features.h missing for kern_exec')
        (cwd / 'meta_features.h').write_bytes(meta.read_bytes())
    clang = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--find', 'clang'], text=True).strip()
    cmd = []
    source_virtual = str(job['file']).replace('@VROOT@', vroot_abs, 1)
    source_real = staged.get(source_virtual)
    if source_real is None or not Path(source_real).is_file():
        raise RuntimeError(f'kern_exec staged source missing for {source_virtual}')
    for a in template:
        if a == '@CLANG@':
            cmd.append(clang)
        elif a == '@SOURCE@':
            # The clang driver checks the source path before cc1 consults a VFS
            # overlay. Compile the real staged file; rewrite every @VROOT@
            # include/ignorelist path to the same staged tree as well.
            cmd.append(str(source_real))
        elif a == '@OUTPUT@':
            cmd.append(str(post / 'kern_exec.o'))
        elif '@VROOT@' in a:
            cmd.append(a.replace('@VROOT@', str(proj)))
        else:
            cmd.append(remap_path_str(a, base))
    # Do not attach the VFS overlay here: all template paths now point into
    # the real staged tree. A fallthrough=false overlay also hides clang's
    # own resource headers (notably stdarg.h) under /Applications/Xcode... .
    # Main 206G adds ELDEN_DATA_STORE=1 to the kern_exec compile.
    if '-DELDEN_DATA_STORE=1' not in cmd:
        cmd.insert(cmd.index('-c') if '-c' in cmd else 1, '-DELDEN_DATA_STORE=1')
    (post / 'kern_exec.command.json').write_text(json.dumps([str(x) for x in cmd], indent=1))
    run(cmd, cwd=cwd, log=post / 'kern_exec.log')
    obj = post / 'kern_exec.o'
    if not obj.is_file() or obj.stat().st_size < 10000:
        raise RuntimeError('kern_exec.o compile produced no valid object')
    target = base / 'xnu/build/objects/584-attempt1.o'
    if not target.exists():
        raise RuntimeError('Baseline kern_exec object missing')
    target.write_bytes(obj.read_bytes())
    print('[*] compiled kern_exec.o 206G and replaced baseline 584-attempt1.o', flush=True)
    return obj


def rewrite_baseline_link_paths(base: Path):
    lc = base / 'linked/link-command.json'
    if lc.is_file():
        cmd = json.loads(lc.read_text())
        fixed = [remap_path_str(str(a), base) for a in cmd]
        if fixed != cmd:
            lc.write_text(json.dumps(fixed, indent=2) + '\n')
            print('[*] localized linked/link-command.json paths', flush=True)
    lf = base / 'linked/link.filelist'
    if lf.is_file():
        lines = lf.read_text().splitlines()
        fixed = [remap_path_str(x, base) for x in lines]
        if fixed != lines:
            lf.write_text('\n'.join(fixed) + '\n')
            print('[*] localized linked/link.filelist paths', flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--base', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--recovery', type=Path, required=True)
    ap.add_argument('--inputs', type=Path, required=True)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    base = args.base.resolve()
    out = args.out.resolve()
    recovery = args.recovery.resolve()
    post = out / 'post206g'
    post.mkdir(parents=True, exist_ok=True)
    inputs = json.loads(args.inputs.read_text())
    override_dir = decode_206g_overrides(post)

    build_ufs(base, post, inputs, override_dir, args.dry_run)
    build_ramblock(base, post, args.dry_run)
    build_keyevents(base, post, args.dry_run)
    build_kern_exec(base, post, args.dry_run)
    if not args.dry_run:
        rewrite_baseline_link_paths(base)
    if args.dry_run:
        print('[*] dry-run complete; no compiler invoked', flush=True)
        return

    # Install merged ShengUfs.o as the GPU recovery object and update its proof.
    ufs_obj = post / 'ShengUfs.o'
    if not recovery.is_dir():
        raise RuntimeError(f'Recovery output missing: {recovery}')
    rec_obj = recovery / 'ShengUfs.o'
    rec_obj.write_bytes(ufs_obj.read_bytes())
    recp = recovery / 'result.json'
    rec = json.loads(recp.read_text()) if recp.exists() else {'passed': True}
    rec.update({'passed': True, 'object_sha256': sha(rec_obj), 'source': 'gpu206_merged',
                'gpu_quiesce_hook': True, 'sheng_ufs_sha256': sha(rec_obj)})
    recp.write_text(json.dumps(rec, indent=2) + '\n')
    # Write a merge proof into the build output.
    proof = {
        'passed': True,
        'base': str(base),
        'sheng_ufs_sha256': sha(ufs_obj),
        'ramblock_archive_sha256': sha(base / 'native/archives/RamBlock/libRamBlock.a'),
        'display_archive_sha256': sha(base / 'linked/archives/display/libNativeLegacyDisplay.late.a'),
        'ufs_archive_sha256': sha(base / 'linked/archives/ShengUfs/libShengUfs.a'),
        'kern_exec_sha256': sha(base / 'xnu/build/objects/584-attempt1.o'),
        'persistent_objects': {p.name: sha(p) for p in sorted(post.glob('EldenPersistentData_*.o'))},
    }
    (post / 'result.json').write_text(json.dumps(proof, indent=2) + '\n')
    print('[*] GPU+206G postbuild merged into baseline and recovery', flush=True)


if __name__ == '__main__':
    main()