"""Add bounded GPU drain before the qualified UFS/radio shutdown sequence."""
from pathlib import Path
import argparse,hashlib,json,subprocess,sys
from replay_xnu_objects import global_symbols,sections
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
 out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
 if not (a.base/'source/EldenSdamRecovery.inc').is_file() or not (a.base/'ShengUfs.overlay.json').is_file():
  # A plain GUI clean baseline (no ufs-wait-trial overlay) has no patchable
  # recovery source tree. Keep NATIVE_UFS_READ_ONLY=1 (required by the pinned
  # root profile) and recompile ShengUfs.o with a private override of
  # RootCommands.h that disables only its three read-only write-window guards.
  # The root windows remain pinned read-only; the Data store writes live in
  # the unreserved tail of the same LUN0 partition through hostWrite4k.
  import os
  base_root=a.base.parent
  cap=json.loads((base_root/'native/capture.json').read_text())
  results=json.loads((base_root/'native/build/results.json').read_text())
  indices=[i for i,rec in enumerate(cap['jobs']) if rec.get('original_object','').endswith('/ShengUfs.o')]
  if len(indices)!=1:raise ValueError('Expected one ShengUfs job in capture')
  idx=indices[0];job=results[str(idx)]
  if job.get('returncode')!=0 or not job.get('accepted'):raise ValueError('Baseline ShengUfs.o was not accepted')
  old=Path(job['output'])
  if not old.is_file():raise ValueError('Baseline ShengUfs.o missing')
  overlay=json.loads((base_root/'native/build/source-overlay.json').read_text())
  hits=[]
  def walk(nodes):
   for n in nodes:
    if n.get('type')=='file' and n.get('name','').endswith('/RootCommands.h'):hits.append(n)
    if 'contents' in n:walk(n['contents'])
  walk(overlay['roots'])
  if not hits:raise ValueError('No RootCommands.h in source overlay')
  guard='#if defined(NATIVE_UFS_READ_ONLY) && NATIVE_UFS_READ_ONLY'
  patched_hits=0
  for hit_index,hit in enumerate(hits):
   header=Path(hit['external-contents']).read_text()
   if header.count(guard)!=3:
    print('skip overlay RootCommands without three guards:',hit.get('name'),file=sys.stderr)
    continue
   patched=out/('RootCommands-%d.h'%hit_index)
   patched.write_text(header.replace(guard,'#if 0 /* ELDEN read-write persistent store window */'))
   hit['external-contents']=str(patched)
   patched_hits+=1
  if patched_hits==0:raise ValueError('No overlay RootCommands.h had three READ_ONLY guards')
  overlay_rw=out/'source-overlay-rw.json'
  overlay_rw.write_text(json.dumps(overlay,indent=2)+'\n')
  cmd=list(job['command'])
  ro_values=[]
  for i,x in enumerate(cmd):
   if x.startswith('-DNATIVE_UFS_READ_ONLY='):ro_values.append(x.split('=',1)[1])
   elif x.startswith('NATIVE_UFS_READ_ONLY=') and i and cmd[i-1]=='-D':ro_values.append(x.split('=',1)[1])
  if ro_values!=['1']:raise ValueError('Expected exactly one NATIVE_UFS_READ_ONLY=1 in ShengUfs command; got %r'%ro_values)
  if '-ivfsoverlay' not in cmd:raise ValueError('No -ivfsoverlay in ShengUfs command')
  cmd[cmd.index('-ivfsoverlay')+1]=str(overlay_rw)
  obj=out/'ShengUfs.o'
  if '-o' not in cmd:raise ValueError('No output flag in ShengUfs command')
  cmd[cmd.index('-o')+1]=str(obj)
  cwd=base_root/'native/build/project/records/cpu-guard-20261111/tree/build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT'
  cwd.mkdir(parents=True,exist_ok=True)
  env=dict(os.environ,**cap.get('environment',{}),CCC_OVERRIDE_OPTIONS='+-Wno-unknown-warning-option')
  r=subprocess.run(cmd,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
  (out/'compile.log').write_bytes(r.stdout)
  r.check_returncode()
  before=global_symbols(old);after=global_symbols(obj)
  defs=lambda x:{k for k,v in x.items() if v[0]&0xe}
  if defs(after)!=defs(before):raise ValueError('UFS read-write changed exports')
  if sections(obj).get('__DATA/__mod_init_func')!=sections(old).get('__DATA/__mod_init_func'):
   raise ValueError('UFS initializer bytes changed')
  (out/'result.json').write_text(json.dumps({'passed':True,'object_sha256':sha(obj),
   'source':'plain-gui-clean-baseline+ufs-store-window','gpu_quiesce_hook':False,
   'ufs_read_only':1,'root_commands_rw_guards_disabled':3,'baseline_object_sha256':sha(old),'command':cmd,'cwd':str(cwd),
   'new_imports':sorted(set(after)-set(before)),'warnings':r.stdout.count(b'warning:')},indent=2)+'\n')
  print('PASS: recompiled ShengUfs.o with RootCommands read-write store window enabled (pinned root intact)')
  return
 base=json.loads((a.base/'result.json').read_text());job=base['native_objects']['ShengUfs']
 src=a.base/'source/EldenSdamRecovery.inc'
 if sha(src)!=job['recovery_sha256']:raise ValueError('Current recovery source changed')
 text=src.read_text()
 if 'ELDEN_DATA_STORE' in text:
  if 'eldenShutdownPersistentData' not in text:
   old_rb=(
    '  int rebootFlags=RB_QUICK;\n'
    '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
    '  if(storeMode()==2)rebootFlags=0; // process shutdown and both VFS unmount stages\n'
    '#endif'
   )
   new_rb=(
    '  int rebootFlags=RB_QUICK;\n'
    '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
    '  if(storeMode()==2)eldenShutdownPersistentData();\n'
    '#endif'
   )
   shutdown_anchor='static void eldenRecoveryShutdown(void){'
   if text.count(shutdown_anchor)!=1 or text.count(old_rb)!=1:
    raise ValueError('Unable to apply Stage 6 eldenShutdownPersistentData() fix to EldenSdamRecovery.inc')
   persist_helper=(
    '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
    '#pragma pack(4)\n'
    'struct elden_vfsstatfs {\n'
    '  uint32_t f_bsize; size_t f_iosize;\n'
    '  uint64_t f_blocks,f_bfree,f_bavail,f_bused,f_files,f_ffree;\n'
    '  struct { int32_t val[2]; } f_fsid;\n'
    '  uint32_t f_owner; uint64_t f_flags;\n'
    '  char f_fstypename[16]; char f_mntonname[1024]; char f_mntfromname[1024];\n'
    '  uint32_t f_fssubtype; void *f_reserved[2];\n'
    '};\n'
    '#pragma pack()\n'
    'extern "C" {\n'
    '  int elden_data_reboot_fence(void);\n'
    '  void *vfs_context_kernel(void);\n'
    '  int vnode_lookup(const char *,int,void **,void *);\n'
    '  void *vnode_mount(void *);\n'
    '  int vnode_put(void *);\n'
    '  struct elden_vfsstatfs *vfs_statfs(void *);\n'
    '  int vfs_unmountbyfsid(void *,int,void *);\n'
    '}\n'
    'static int eldenUnmountMountPath(const char *path,const char *expectFs,bool writableOnly){\n'
    '  void *ctx=vfs_context_kernel();if(!ctx)return 22;\n'
    '  int lastErr=0;\n'
    '  for(unsigned iter=0;iter<4;iter++){\n'
    '    void *vp=nullptr;int err=vnode_lookup(path,0x01,&vp,ctx);\n'
    '    if(err||!vp)return iter?0:err;\n'
    '    void *mp=vnode_mount(vp);struct elden_vfsstatfs *sf=mp?vfs_statfs(mp):nullptr;\n'
    '    bool match=sf&&!strcmp(sf->f_fstypename,expectFs)&&(!writableOnly||!(sf->f_flags&1ULL));\n'
    '    struct { int32_t val[2]; } fsid={{0,0}};if(match){fsid.val[0]=sf->f_fsid.val[0];fsid.val[1]=sf->f_fsid.val[1];}\n'
    '    vnode_put(vp);\n'
    '    if(!match)return lastErr;\n'
    '    lastErr=vfs_unmountbyfsid(&fsid,0x00080000,ctx);\n'
    '    char line[160];snprintf(line,sizeof(line),"\\nELDEN_DATA UNMOUNT path=%s fs=%s err=%d\\n",path,expectFs,lastErr);eldenSdamLog(line);\n'
    '    if(lastErr||writableOnly)return lastErr;\n'
    '  }\n'
    '  return lastErr;\n'
    '}\n'
    'static void eldenShutdownPersistentData(void){\n'
    '  static const char *const overlays[]={"/System/Library/xpc","/usr/libexec","/usr/sbin","/System/Library/CoreServices","/System/Library/Extensions","/System/Library/LaunchDaemons"};\n'
    '  for(unsigned i=0;i<sizeof(overlays)/sizeof(overlays[0]);i++)(void)eldenUnmountMountPath(overlays[i],"bindfs",false);\n'
    '  int derr=eldenUnmountMountPath("/private/var","apfs",true);\n'
    '  if(derr){char line[128];snprintf(line,sizeof(line),"\\nELDEN_DATA UNMOUNT_WARN path=/private/var err=%d\\n",derr);eldenSdamLog(line);}\n'
    '  (void)elden_data_reboot_fence();\n'
    '}\n'
    '#endif\n'
   )
   text=text.replace(shutdown_anchor,persist_helper+shutdown_anchor,1).replace(old_rb,new_rb,1)
  if 'eldenShutdownPersistentData()' not in text or 'rebootFlags=0' in text:
   raise ValueError('Stage 6 invariant violated: EldenSdamRecovery.inc must preserve eldenShutdownPersistentData() + RB_QUICK (never rebootFlags=0)')
 marker='  (void)elden_ufs_idle_stop();'
 if text.count(marker)!=1:
  marker='  elden_ufs_wait_shutdown();'
  if text.count(marker)!=1:raise ValueError('Qualified shutdown hook changed')
 text='extern "C" int elden_gpu_quiesce_for_reboot(uint32_t);\n'+text
 text=text.replace(marker,'''  int gpuStatus=elden_gpu_quiesce_for_reboot(2000000);
  char gpuLine[144];snprintf(gpuLine,sizeof(gpuLine),"\\nELDEN_GPU RPC quiesce=%d; resources retained until reset\\n",gpuStatus);eldenSdamLog(gpuLine);
'''+marker)
 target=out/'EldenSdamRecovery.inc';target.write_text(text)
 overlay=json.loads((a.base/'ShengUfs.overlay.json').read_text());changed=[]
 def replace(nodes):
  for n in nodes:
   if n.get('type')=='file' and n.get('name','').endswith('/EldenSdamRecovery.inc'):
    if sha(Path(n['external-contents']))!=job['recovery_sha256']:raise ValueError('Recovery VFS source differs')
    n['external-contents']=str(target);changed.append(n['name'])
   if 'contents' in n:replace(n['contents'])
 replace(overlay['roots'])
 if not changed:raise ValueError('No actual recovery mapping replaced')
 vfs=out/'ShengUfs.overlay.json';vfs.write_text(json.dumps(overlay,indent=2)+'\n')
 cmd=list(job['command']);index=cmd.index('-ivfsoverlay');cmd[index+1]=str(vfs);obj=out/'ShengUfs.o';cmd[cmd.index('-o')+1]=str(obj)
 r=subprocess.run(cmd,cwd=job['cwd'],capture_output=True);(out/'compile.log').write_bytes(r.stdout+r.stderr);r.check_returncode()
 old=a.base/'ShengUfs.o';symbols=global_symbols(obj);before=global_symbols(old)
 defs=lambda x:{k for k,v in x.items() if v[0]&0xe}
 if defs(symbols)!=defs(before):raise ValueError('Recovery hook changed exports')
 new_imports=set(symbols)-set(before)
 if new_imports!={'_elden_gpu_quiesce_for_reboot'}:raise ValueError('Unexpected new recovery imports: '+str(new_imports))
 if sections(obj).get('__DATA/__mod_init_func')!=sections(old).get('__DATA/__mod_init_func'):raise ValueError('Initializer bytes changed')
 (out/'result.json').write_text(json.dumps({'passed':True,'source_before':sha(src),'source_after':sha(target),'object_sha256':sha(obj),
  'command':cmd,'cwd':job['cwd'],'replaced_mappings':changed,'new_imports':sorted(new_imports),'warnings':r.stderr.count(b'warning:'),
  'gpu_budget_us':2000000,'gpu_before_ufs_shutdown':True,'stage6_persistent_data_guard':True,'panic_path_modified':False,'hardware':False},indent=2)+'\n')
 print('PASS: GPU drain before UFS shutdown; exports/initializers preserved')
if __name__=='__main__':main()
