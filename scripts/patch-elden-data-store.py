#!/usr/bin/env python3
"""Apply exact owned edits after the existing pinned UFS patch stack."""
from pathlib import Path
import argparse,hashlib,json
def once(text,old,new,label):
    if new in text:return text
    if text.count(old)!=1:raise SystemExit('Review changed UFS/RamBlock source: '+label)
    return text.replace(old,new,1)
def patch_ufs(folder):
    p=folder/'NativeUfs.cpp';text=p.read_text();before=hashlib.sha256(p.read_bytes()).hexdigest()
    text=once(text,'#include "RootCommands.h"',
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n#include "EldenDataCommandGate.inc"\n#endif\n#include "RootCommands.h"','owner declarations')
    text=once(text,'#include "EldenSdamRecovery.inc"',
        '#include "EldenSdamRecovery.inc"\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n#include "EldenDataInspect.inc"\n#endif','read-only inspector hook')
    text=once(text,'    if (!PE_parse_boot_argn ("sheng-data-persist", &value, sizeof (value)) || value > 2) value = 0;',
        '    if ((!PE_parse_boot_argn ("sheng-data-persist", &value, sizeof (value)) && !PE_parse_boot_argn ("sdp", &value, sizeof (value))) || value > 2) value = 0;',
        'sdp short alias')
    anchor='extern "C" unsigned native_ufs_store_mode (void) { return storeMode (); }'
    text=once(text,anchor,'#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n#include "EldenDataStore.inc"\n#endif\n'+anchor,'fixed store adapter')
    text=once(text,'  if(!eldenArmSdamRecovery())panic("ELDEN_RECOVERY SDAM refused stage=%u status=%x old=%x after=%x",gEldenSdam.stage,gEldenSdam.status,gEldenSdam.before,gEldenSdam.after);',
        '  if(!eldenArmSdamRecovery())panic("ELDEN_RECOVERY SDAM refused stage=%u status=%x old=%x after=%x",gEldenSdam.stage,gEldenSdam.status,gEldenSdam.before,gEldenSdam.after);\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n  elden_data_inspect_start();\n#endif',
        'auto-start read-only inspect on sdp=1')
    for name,call in [('native_ufs_store_open','eldenDataStoreOpen(blocks,firstLba,why)'),
                      ('native_ufs_store_read','eldenDataStoreRead(rel,blocks,dst)'),
                      ('native_ufs_store_write','eldenDataStoreWrite(rel,blocks,src)'),
                      ('native_ufs_store_sync','eldenDataStoreSync()')]:
        start=text.index('extern "C" int '+name+' (');at=text.index('\n{',start)+2
        body='\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n  return '+call+';\n#endif'
        if not text[at:].startswith(body):text=text[:at]+body+text[at:]
    p.write_text(text,newline='\n')
    sdam=folder/'EldenSdamRecovery.inc'
    if sdam.is_file():
        stext=sdam.read_text()
        old_rb=('  int rebootFlags=RB_QUICK;\n'
                '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
                '  if(storeMode()==2)rebootFlags=0; // process shutdown and both VFS unmount stages\n'
                '#endif')
        new_rb=('  int rebootFlags=RB_QUICK;\n'
                '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
                '  if(storeMode()==2)eldenShutdownPersistentData();\n'
                '#endif')
        helper=('''#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
#pragma pack(4)
struct elden_vfsstatfs {
  uint32_t f_bsize; size_t f_iosize;
  uint64_t f_blocks,f_bfree,f_bavail,f_bused,f_files,f_ffree;
  struct { int32_t val[2]; } f_fsid;
  uint32_t f_owner; uint64_t f_flags;
  char f_fstypename[16]; char f_mntonname[1024]; char f_mntfromname[1024];
  uint32_t f_fssubtype; void *f_reserved[2];
};
#pragma pack()
extern "C" {
  int elden_data_reboot_fence(void);
  void *vfs_context_kernel(void);
  int vnode_lookup(const char *,int,void **,void *);
  void *vnode_mount(void *);
  int vnode_put(void *);
  struct elden_vfsstatfs *vfs_statfs(void *);
  int vfs_unmountbyfsid(void *,int,void *);
}
static int eldenUnmountMountPath(const char *path,const char *expectFs,bool writableOnly){
  void *ctx=vfs_context_kernel();if(!ctx)return 22;
  int lastErr=0;
  for(unsigned iter=0;iter<4;iter++){
    void *vp=nullptr;int err=vnode_lookup(path,0x01,&vp,ctx);
    if(err||!vp)return iter?0:err;
    void *mp=vnode_mount(vp);struct elden_vfsstatfs *sf=mp?vfs_statfs(mp):nullptr;
    bool match=sf&&!strcmp(sf->f_fstypename,expectFs)&&(!writableOnly||!(sf->f_flags&1ULL));
    struct { int32_t val[2]; } fsid={{0,0}};if(match){fsid.val[0]=sf->f_fsid.val[0];fsid.val[1]=sf->f_fsid.val[1];}
    vnode_put(vp);
    if(!match)return lastErr;
    lastErr=vfs_unmountbyfsid(&fsid,0x00080000,ctx);
    char line[160];snprintf(line,sizeof(line),"\\nELDEN_DATA UNMOUNT path=%s fs=%s err=%d\\n",path,expectFs,lastErr);eldenSdamLog(line);
    if(lastErr||writableOnly)return lastErr;
  }
  return lastErr;
}
static void eldenShutdownPersistentData(void){
  static const char *const overlays[]={"/System/Library/xpc","/usr/libexec","/usr/sbin","/System/Library/CoreServices"};
  for(unsigned i=0;i<sizeof(overlays)/sizeof(overlays[0]);i++)(void)eldenUnmountMountPath(overlays[i],"bindfs",false);
  int derr=eldenUnmountMountPath("/private/var","apfs",true);
  if(derr){char line[128];snprintf(line,sizeof(line),"\\nELDEN_DATA UNMOUNT_WARN path=/private/var err=%d\\n",derr);eldenSdamLog(line);}
  (void)elden_data_reboot_fence();
}
#endif
static void eldenRecoveryShutdown(void){''')
        stext=once(stext,'static void eldenRecoveryShutdown(void){',helper,'persistent Data unmount and reboot fence helper')
        stext=once(stext,old_rb,new_rb,'avoid vfs_unmountall(FALSE) root VBAD panic by unmounting Data and fencing before RB_QUICK')
        old_dl='  return native_data_persist_state==0&&native_owner_data_seed_size==536870912ULL&&'
        new_dl=('  bool persistOk=native_data_persist_state==0;\n'
                '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
                '  persistOk=persistOk||((native_data_persist_state==1||native_data_persist_state==2||native_data_persist_state==3)&&elden_data_rpc_ready());\n'
                '#endif\n'
                '  return persistOk&&native_owner_data_seed_size==536870912ULL&&')
        stext=once(stext,old_dl,new_dl,'allow qualified persistent Data in eldenDeadlineDataReady')
        sdam.write_text(stext,newline='\n')
    p=folder/'RootCommands.h';text=p.read_text()
    if 'NativeSlotGuard' in text:
        # v173+ UfsSlot/AH8-based RootCommands.h
        old='''  if (!cdb || !cdbLength || cdbLength > 16 || dataBytes > (prds ? kXferMax : kDataMax) || direction > 2 ||
      (dataBytes & 3) || (dataBytes ? !direction : direction)) return kIOReturnBadArgument;'''
        new=old+'''
#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  const bool scopedData=eldenDataCommandAllowed(lun,cdb,cdbLength,direction,dataBytes);
  if (!scopedData && (direction == 1 || (cdb[0] != 0 && cdb[0] != 0x12 && cdb[0] != 0x25 && cdb[0] != 0x28 &&
      !(cdbLength == 6 && cdb[0] == 0x1b && !cdb[1] && !cdb[2] && !cdb[3] && cdb[4] == 0x10 && !cdb[5]))))
    return kIOReturnBadArgument;
#endif'''
        text=once(text,old,new,'v173 command filter')
        old='''static bool hostInWindow (uint64_t lba, uint32_t blocks)
{'''
        new=old+'''\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  return eldenDataWriteRange(lba,blocks);
#endif'''
        text=once(text,old,new,'v173 WRITE range')
        old='''static bool hostStoreOpen (uint64_t first, uint64_t blocks)
{ return false; }'''
        new='''static bool hostStoreOpen (uint64_t first, uint64_t blocks)
{
#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  if (!gHost.ready || gStoreOpen || !gEldenDataLayout.valid || gEldenDataCommand.fence.mode!=2 ||
      gEldenDataCommand.fence.closed || gEldenDataCommand.fence.poisoned ||
      first!=gEldenDataCommand.fence.window.first || blocks!=gEldenDataCommand.fence.window.blocks ||
      !elden_data_contains(gEldenDataLayout.data,first,blocks)) return false;
  gStoreFirst = first; gStoreBlocks = blocks; gStoreOpen = true;
  return true;
#else
  return false;
#endif
}'''
        text=once(text,old,new,'v173 hostStoreOpen')
        old='''static IOReturn hostWrite4k (uint8_t lun, uint64_t lba, uint32_t blocks, const void *src, bool fua = false)
{ return kIOReturnNotWritable; }'''
        new='''static IOReturn hostWrite4k (uint8_t lun, uint64_t lba, uint32_t blocks, const void *src, bool fua = false)
{
#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  if (!gHost.ready || !src || !blocks || blocks > kDataMax / 4096 || lun != 0 || !hostInWindow (lba, blocks))
    return kIOReturnBadArgument;
  NativeSlotGuard guard; if (!guard.valid) return kIOReturnNotReady;
  const UfsSlot &slot = guard.slot; slot.diagnostic->lba = lba;
  memcpy (slot.data, src, blocks * 4096U);
  uint8_t cdb[10] = { 0x2a, uint8_t (fua ? 0x08 : 0), uint8_t (lba >> 24), uint8_t (lba >> 16), uint8_t (lba >> 8), uint8_t (lba),
                      0, uint8_t (blocks >> 8), uint8_t (blocks), 0 };
  uint32_t scsi = 0;
  return hostScsiDir (slot, 0, cdb, 10, 1, blocks * 4096U, 2000000, &scsi);
#else
  return kIOReturnNotWritable;
#endif
}'''
        text=once(text,old,new,'v173 hostWrite4k')
        old='''static IOReturn hostSyncCache (void)
{ return kIOReturnNotWritable; }'''
        new='''static IOReturn hostSyncCache (void)
{
#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  if (!gHost.ready || !eldenDataSyncScope ()) return kIOReturnNotReady;
  NativeSlotGuard guard; if (!guard.valid) return kIOReturnNotReady;
  const UfsSlot &slot = guard.slot;
  uint8_t cdb[10] = { 0x35 };
  uint32_t scsi = 0;
  return hostScsiDir (slot, 0, cdb, 10, 0, 0, 10000000, &scsi);
#else
  return kIOReturnNotWritable;
#endif
}'''
        text=once(text,old,new,'v173 hostSyncCache')
        p.write_text(text,newline='\n')
        return {'native_before_sha256':before,'native_after_sha256':hashlib.sha256((folder/'NativeUfs.cpp').read_bytes()).hexdigest(),
                'commands_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'original_read_only_define_retained':True,'v173_slot_mode':True}
    old='''  if (direction == 1 || (cdb[0] != 0 && cdb[0] != 0x12 && cdb[0] != 0x25 && cdb[0] != 0x28 &&
      !(cdbLength == 6 && cdb[0] == 0x1b && !cdb[1] && !cdb[2] && !cdb[3] && cdb[4] == 0x10 && !cdb[5])))
    return kIOReturnBadArgument;'''
    new='''#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  const bool scopedData=eldenDataCommandAllowed(lun,cdb,cdbLength,direction,dataBytes);
#else
  const bool scopedData=false;
#endif
  if (!scopedData && (direction == 1 || (cdb[0] != 0 && cdb[0] != 0x12 && cdb[0] != 0x25 && cdb[0] != 0x28 &&
      !(cdbLength == 6 && cdb[0] == 0x1b && !cdb[1] && !cdb[2] && !cdb[3] && cdb[4] == 0x10 && !cdb[5]))))
    return kIOReturnBadArgument;'''
    text=once(text,old,new,'read-only command filter')
    old='''static bool hostInWindow (uint64_t lba, uint32_t blocks)
{'''
    new=old+'''\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  return eldenDataWriteRange(lba,blocks);
#endif'''
    text=once(text,old,new,'every WRITE range')
    start=text.index('static bool hostStoreOpen (');end=text.index('static IOReturn hostWrite4k (',start)
    old='''#if defined(NATIVE_UFS_READ_ONLY) && NATIVE_UFS_READ_ONLY
  return false;
#endif'''
    new='''#if defined(NATIVE_UFS_READ_ONLY) && NATIVE_UFS_READ_ONLY && !(defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE)
  return false;
#endif
#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  if (!gEldenDataLayout.valid || gEldenDataCommand.fence.mode!=2 ||
      gEldenDataCommand.fence.closed || gEldenDataCommand.fence.poisoned ||
      first!=gEldenDataCommand.fence.window.first || blocks!=gEldenDataCommand.fence.window.blocks ||
      !elden_data_contains(gEldenDataLayout.data,first,blocks))return false;
#endif'''
    body=once(text[start:end],old,new,'only verified Data pool can open writes')
    text=text[:start]+body+text[end:]
    old='''  if (!gHost.ready || (!gStoreOpen && !gLogOpen)) return kIOReturnNotReady;'''
    new='''#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
  if (!gHost.ready || !eldenDataSyncScope()) return kIOReturnNotReady;
#else
  if (!gHost.ready || (!gStoreOpen && !gLogOpen)) return kIOReturnNotReady;
#endif'''
    text=once(text,old,new,'cache-sync reservation')
    start=text.index('static IOReturn hostWrite4k (');end=text.index('static IOReturn hostSyncCache (',start)
    if 'IOLockLock (gHost.lock);' not in text[start:end] or 'hostLock (' in text[start:end]:
        raise SystemExit('Review changed serialized WRITE owner')
    p.write_text(text,newline='\n')
    return {'native_before_sha256':before,'native_after_sha256':hashlib.sha256((folder/'NativeUfs.cpp').read_bytes()).hexdigest(),
            'commands_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'original_read_only_define_retained':True}
def patch_overlay(folder):
    p=folder/'PersistOverlay.h';text=p.read_text()
    anchor='''    if (header == 0 && discard && !ro) header = 3;'''
    old=anchor+'   // the caller asked to start over: handled like a stale overlay'
    new=old+'''
#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
    // A kernel/seed update must never turn an existing Data store into a fresh
    // one. Blank/foreign blocks (Android userdata) may be initialized only
    // with the explicit reviewed edi/edb boot flags; damaged or stale
    // SHNGDATA headers are preserved.
    if (header != 0) {
      if(header!=1)return Open::Failed;
      if(!ro) {
        extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak_import));
        if(!native_ufs_store_initialize_allowed || !native_ufs_store_initialize_allowed())return Open::Failed;
      }
    }
#endif'''
    # C-linkage declarations have namespace scope, not function scope.
    new=new.replace('        extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak_import));\n','')
    text=once(text,old,new,'preserve foreign/stale Data')
    anchor='namespace persist {'
    new='''#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE
extern "C" int native_ufs_store_initialize_allowed(void) __attribute__((weak));
#endif
'''+anchor
    text=once(text,anchor,new,'reviewed initialization provider')
    p.write_text(text,newline='\n')
    return {'overlay_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'stale_seed_is_refused':True}
def patch_ramblock(folder):
    p=folder/'NativeRamBlock.cpp'
    if not p.is_file():return {}
    text=p.read_text()
    text=once(text,'#include "DirectDisk.h"',
        '#include "DirectDisk.h"\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n#include "ConcurrentDirect.h"\n#endif','concurrent header')
    text=once(text,
        '                  native_data_persist_present = 0;\n}',
        '                  native_data_persist_present = 0;\n'
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        'volatile uint32_t native_data_concurrent_mode = 0, native_data_concurrent_depth = 1, native_data_concurrent_peak = 0;\n'
        'volatile uint64_t native_data_concurrent_waits = 0, native_data_concurrent_bpubs = 0;\n'
        'volatile uint64_t native_data_persist_cached_writes = 0;\n'
        'int native_ufs_store_write_cached(uint64_t, uint32_t, const void *);\n'
        'int native_ufs_store_sync(void);\n'
        'int elden_data_set_concurrent(int enable);\n'
        '#endif\n}',
        'concurrent telemetry exports')
    text=once(text,
        '  bool direct = false, directFailed = false;',
        '  bool direct = false, directFailed = false;\n'
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '  IOLock *commitGate = nullptr;\n'
        '  uint8_t *stages[DirectAdmission::kDepth] = {};\n'
        '  DirectAdmission admission;\n'
        '  DirectCommitQueue commits;\n'
        '  bool concurrentArmed = false;\n'
        '  bool writeBack = false;\n'
        '  struct DirectEnv {\n'
        '    NativeRamBlock &disk;\n'
        '    void lock() { IOLockLock(disk.gate); }\n'
        '    void unlock() { IOLockUnlock(disk.gate); }\n'
        '    void wait() { IOLockSleep(disk.gate, &disk.admission, THREAD_UNINT); }\n'
        '    void wake() { IOLockWakeup(disk.gate, &disk.admission, false); }\n'
        '    void lockCommit() { IOLockLock(disk.commitGate); }\n'
        '    void unlockCommit() { IOLockUnlock(disk.commitGate); }\n'
        '  };\n'
        '  void configureDirect();\n'
        '  int setConcurrentMode(int enable);\n'
        '  friend int elden_data_set_concurrent(int enable);\n'
        '  IOReturn serveConcurrent(IOMemoryDescriptor *buffer, uint64_t offset, uint64_t bytes, IOStorageCompletion *completion);\n'
        '#endif',
        'concurrent member fields')
    text=once(text,
        '        native_data_persist_gpt_after = native_ufs_store_gpt_check();\n      }\n    }\n    IOLockUnlock(gate);',
        '        native_data_persist_gpt_after = native_ufs_store_gpt_check();\n'
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '        configureDirect();\n'
        '#endif\n'
        '      }\n    }\n    IOLockUnlock(gate);',
        'configureDirect hook')
    text=once(text,
        '  IOReturn doSynchronizeCache() override {\n'
        '    if (!online) return kIOReturnNotReady;\n'
        '    // Every changed page is on the medium, with its bitmap bit, before its write completed (PersistOverlay.h): nothing to flush.\n'
        '    return kIOReturnSuccess;\n'
        '  }',
        '  IOReturn doSynchronizeCache() override {\n'
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '    if (gate && commitGate) {\n'
        '      DirectEnv env{*this};\n'
        '      env.lock();\n'
        '      if (!admission.beginFence(env)) { env.unlock(); return kIOReturnNotReady; }\n'
        '      bool ok = !directFailed;\n'
        '      if (ok && writeBack) {\n'
        '        ok = native_ufs_store_sync() != 0;\n'
        '        if (!ok) {\n'
        '          __atomic_store_n(&directFailed, true, __ATOMIC_RELEASE);\n'
        '          __atomic_store_n(&native_data_persist_state, 5U, __ATOMIC_RELAXED);\n'
        '          __atomic_fetch_add(&native_data_persist_errors, 1ULL, __ATOMIC_RELAXED);\n'
        '        } else {\n'
        '          __atomic_fetch_add(&native_data_persist_syncs, 1ULL, __ATOMIC_RELAXED);\n'
        '        }\n'
        '      }\n'
        '      admission.endFence(env);\n'
        '      env.unlock();\n'
        '      return ok ? kIOReturnSuccess : kIOReturnIOError;\n'
        '    }\n'
        '#endif\n'
        '    if (!online) return kIOReturnNotReady;\n'
        '    // Every changed page is on the medium, with its bitmap bit, before its write completed (PersistOverlay.h): nothing to flush.\n'
        '    return kIOReturnSuccess;\n'
        '  }',
        'concurrent doSynchronizeCache fence')
    text=once(text,
        '  IOReturn getWriteCacheState(bool *value) override { *value = false; return kIOReturnSuccess; }',
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '  IOReturn getWriteCacheState(bool *value) override { if (value) *value = writeBack; return kIOReturnSuccess; }\n'
        '#else\n'
        '  IOReturn getWriteCacheState(bool *value) override { *value = false; return kIOReturnSuccess; }\n'
        '#endif',
        'writeBack getWriteCacheState')
    text=once(text,
        '  IOLockLock(gate);\n  if (!online) { IOLockUnlock(gate); return kIOReturnNotReady; }',
        '  IOLockLock(gate);\n'
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '  if (commitGate) return serveConcurrent(buffer, block * 512, bytes, completion);\n'
        '#endif\n'
        '  if (!online) { IOLockUnlock(gate); return kIOReturnNotReady; }',
        'doAsyncReadWrite concurrent dispatch')
    text=once(text,
        'void NativeRamBlock::stop(IOService *provider)\n{\n  if (gate) { IOLockLock(gate); online = false; IOLockUnlock(gate); }\n  IOBlockStorageDevice::stop(provider);\n}',
        'void NativeRamBlock::stop(IOService *provider)\n{\n'
        '  if (gate) {\n'
        '    IOLockLock(gate);\n'
        '    online = false;\n'
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '    extern NativeRamBlock *gEldenConcurrentDisk;\n'
        '    if (gEldenConcurrentDisk == this) gEldenConcurrentDisk = nullptr;\n'
        '    if (commitGate) {\n'
        '      DirectEnv env{*this};\n'
        '      admission.stop(env);\n'
        '      if (writeBack && !directFailed && !native_ufs_store_sync()) {\n'
        '        __atomic_store_n(&directFailed, true, __ATOMIC_RELEASE);\n'
        '        __atomic_store_n(&native_data_persist_state, 5U, __ATOMIC_RELAXED);\n'
        '        __atomic_fetch_add(&native_data_persist_errors, 1ULL, __ATOMIC_RELAXED);\n'
        '      }\n'
        '    }\n'
        '#endif\n'
        '    IOLockUnlock(gate);\n'
        '  }\n'
        '  IOBlockStorageDevice::stop(provider);\n'
        '}',
        'stop concurrent drain')
    text=once(text,
        '  if (stage) { IOFree(stage, kStagePages * persist::kBlock); stage = nullptr; }',
        '#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        '  for (unsigned i = 1; i < DirectAdmission::kDepth; ++i) {\n'
        '    if (stages[i]) { IOFree(stages[i], kStagePages * persist::kBlock); stages[i] = nullptr; }\n'
        '  }\n'
        '  stages[0] = nullptr;\n'
        '  if (commitGate) { IOLockFree(commitGate); commitGate = nullptr; }\n'
        '#endif\n'
        '  if (stage) { IOFree(stage, kStagePages * persist::kBlock); stage = nullptr; }',
        'free concurrent stages')
    impl = (
        '\n#if defined(ELDEN_DATA_STORE) && ELDEN_DATA_STORE\n'
        'NativeRamBlock *gEldenConcurrentDisk = nullptr;\n'
        'void NativeRamBlock::configureDirect()\n'
        '{\n'
        '  if (!direct || !stage) return;\n'
        '  uint32_t requested = 0;\n'
        '  if (!PE_parse_boot_argn("data-store-concurrent", &requested, sizeof requested))\n'
        '    PE_parse_boot_argn("dsc", &requested, sizeof requested);\n'
        '  if (requested != 1 && requested != 2) return;\n'
        '  IOLock *lock = IOLockAlloc();\n'
        '  if (!lock) return;\n'
        '  stages[0] = stage;\n'
        '  unsigned count = 1;\n'
        '  for (; count < DirectAdmission::kDepth; ++count) {\n'
        '    stages[count] = static_cast<uint8_t *>(IOMallocZero(kStagePages * persist::kBlock));\n'
        '    if (!stages[count]) break;\n'
        '  }\n'
        '  uint32_t wbArg = 0;\n'
        '  if (PE_parse_boot_argn("data-store-write-back", &wbArg, sizeof wbArg) ||\n'
        '      PE_parse_boot_argn("dswb", &wbArg, sizeof wbArg))\n'
        '    writeBack = (wbArg == 1U);\n'
        '  else\n'
        '    writeBack = false;\n'
        '  const bool startParallel = (requested == 1);\n'
        '  admission.configure(count, startParallel);\n'
        '  concurrentArmed = true;\n'
        '  __atomic_store_n(&commitGate, lock, __ATOMIC_RELEASE);\n'
        '  gEldenConcurrentDisk = this;\n'
        '  __atomic_store_n(&native_data_concurrent_mode, startParallel ? 1U : 0U, __ATOMIC_RELEASE);\n'
        '  __atomic_store_n(&native_data_concurrent_depth, count, __ATOMIC_RELEASE);\n'
        '  IOLog("ELDEN_DATA_CONCURRENT armed=%u parallel=%u depth=%u write_back=%u\\n", 1U, startParallel ? 1U : 0U, count, writeBack ? 1U : 0U);\n'
        '}\n'
        'int NativeRamBlock::setConcurrentMode(int enable)\n'
        '{\n'
        '  if (enable != 0 && enable != 1) return 22;\n'
        '  DirectEnv env{*this};\n'
        '  env.lock();\n'
        '  int err = 0;\n'
        '  if (!concurrentArmed) err = 45;\n'
        '  else if (!admission.beginFence(env)) err = 6;\n'
        '  else {\n'
        '    const bool degraded = __atomic_load_n(&native_data_persist_state, __ATOMIC_RELAXED) == 5;\n'
        '    if (directFailed || !admission.modeChangeAllowed(enable != 0, degraded)) err = 5;\n'
        '    else if (admission.parallel != (enable != 0)) {\n'
        '      admission.parallel = (enable != 0);\n'
        '      admission.peak = 0;\n'
        '      admission.waits = 0;\n'
        '      __atomic_store_n(&native_data_concurrent_mode, enable ? 1U : 0U, __ATOMIC_RELEASE);\n'
        '      __atomic_store_n(&native_data_concurrent_peak, 0U, __ATOMIC_RELAXED);\n'
        '      __atomic_store_n(&native_data_concurrent_waits, 0ULL, __ATOMIC_RELAXED);\n'
        '      __atomic_store_n(&native_data_concurrent_bpubs, 0ULL, __ATOMIC_RELAXED);\n'
        '      IOLog("ELDEN_DATA_CONCURRENT switch parallel=%u depth=%u\\n", enable ? 1U : 0U, admission.depth);\n'
        '    }\n'
        '    admission.endFence(env);\n'
        '  }\n'
        '  env.unlock();\n'
        '  return err;\n'
        '}\n'
        'extern "C" int elden_data_set_concurrent(int enable)\n'
        '{\n'
        '  NativeRamBlock *disk = __atomic_load_n(&gEldenConcurrentDisk, __ATOMIC_ACQUIRE);\n'
        '  return disk ? disk->setConcurrentMode(enable) : 45;\n'
        '}\n'
        'IOReturn NativeRamBlock::serveConcurrent(IOMemoryDescriptor *buffer, uint64_t offset, uint64_t bytes,\n'
        '                                         IOStorageCompletion *completion)\n'
        '{\n'
        '  DirectEnv env{*this};\n'
        '  retain();\n'
        '  buffer->retain();\n'
        '  const bool write = buffer->getDirection() == kIODirectionOut;\n'
        '  DirectAdmission::Request request(offset, bytes, write);\n'
        '  const int slot = admission.take(env, request);\n'
        '  if (slot == DirectAdmission::kOffline) {\n'
        '    env.unlock();\n'
        '    buffer->release();\n'
        '    release();\n'
        '    return kIOReturnNotReady;\n'
        '  }\n'
        '  const bool serial = (slot == DirectAdmission::kSerial);\n'
        '  if (slot >= 0) env.unlock();\n'
        '  struct BufferOps {\n'
        '    IOMemoryDescriptor *buffer;\n'
        '    uint64_t read(uint64_t at, void *p, uint64_t n) { return buffer->readBytes(at, p, n); }\n'
        '    uint64_t copy(uint64_t at, const void *p, uint64_t n) { return buffer->writeBytes(at, p, n); }\n'
        '  } bops{buffer};\n'
        '  struct ConcurrentStore {\n'
        '    bool useWriteBack;\n'
        '    bool read(uint64_t b, uint32_t n, void *d) {\n'
        '      __atomic_fetch_add(&native_data_persist_loaded, n, __ATOMIC_RELAXED);\n'
        '      return native_ufs_store_read(b, n, d);\n'
        '    }\n'
        '    bool write(uint64_t b, uint32_t n, const void *s) { return native_ufs_store_write(b, n, s); }\n'
        '    bool writeCached(uint64_t b, uint32_t n, const void *s) {\n'
        '      return useWriteBack ? native_ufs_store_write_cached(b, n, s) : native_ufs_store_write(b, n, s);\n'
        '    }\n'
        '    void published(uint64_t present) {\n'
        '      __atomic_store_n(&native_data_persist_present, present, __ATOMIC_RELAXED);\n'
        '      __atomic_fetch_add(&native_data_concurrent_bpubs, 1ULL, __ATOMIC_RELAXED);\n'
        '    }\n'
        '  } store{writeBack};\n'
        '  uint64_t actual = 0;\n'
        '  bool storeError = false;\n'
        '  const bool failedWrite = __atomic_load_n(&directFailed, __ATOMIC_ACQUIRE);\n'
        '  if (slot != DirectAdmission::kNoStage && (!write || !failedWrite)) {\n'
        '    uint8_t *scratch = serial ? stage : stages[slot];\n'
        '    if (serial) {\n'
        '      actual = isBig ? directDiskIO(big, overlay, store, scratch, kStagePages, write, offset, bytes, bops, &storeError)\n'
        '                     : directDiskIO(sparse, overlay, store, scratch, kStagePages, write, offset, bytes, bops, &storeError);\n'
        '    } else {\n'
        '      ConcurrentDirect<DirectEnv, ConcurrentStore> path{overlay, commits, env, store, scratch};\n'
        '      actual = isBig ? directDiskIOWithPolicy(big, overlay, store, scratch, kStagePages, write, offset, bytes, bops, &storeError, path)\n'
        '                     : directDiskIOWithPolicy(sparse, overlay, store, scratch, kStagePages, write, offset, bytes, bops, &storeError, path);\n'
        '    }\n'
        '  }\n'
        '  if (storeError) {\n'
        '    if (write) __atomic_store_n(&directFailed, true, __ATOMIC_RELEASE);\n'
        '    __atomic_store_n(&native_data_persist_state, 5U, __ATOMIC_RELAXED);\n'
        '    __atomic_fetch_add(&native_data_persist_errors, 1ULL, __ATOMIC_RELAXED);\n'
        '  }\n'
        '  if (write && actual) {\n'
        '    __atomic_fetch_add(&native_data_persist_writes, (actual + 4095) / 4096, __ATOMIC_RELAXED);\n'
        '    __atomic_fetch_add(&native_data_persist_syncs, 1ULL, __ATOMIC_RELAXED);\n'
        '    if (serial) __atomic_store_n(&native_data_persist_present, overlay.present, __ATOMIC_RELAXED);\n'
        '  }\n'
        '  __atomic_fetch_add(write ? &native_ram_block_writes : &native_ram_block_reads, 1ULL, __ATOMIC_RELAXED);\n'
        '  const IOReturn status = (actual == bytes) ? kIOReturnSuccess : kIOReturnIOError;\n'
        '  if (status) __atomic_fetch_add(&native_ram_block_failures, 1ULL, __ATOMIC_RELAXED);\n'
        '  if (slot >= 0) {\n'
        '    env.lock();\n'
        '    admission.give(env, static_cast<unsigned>(slot), false);\n'
        '  }\n'
        '  __atomic_store_n(&native_data_concurrent_peak, admission.peak, __ATOMIC_RELAXED);\n'
        '  __atomic_store_n(&native_data_concurrent_waits, admission.waits, __ATOMIC_RELAXED);\n'
        '  env.unlock();\n'
        '  completion->action(completion->target, completion->parameter, status, actual);\n'
        '  buffer->release();\n'
        '  release();\n'
        '  return kIOReturnSuccess;\n'
        '}\n'
        '#endif\n'
    )
    text=once(text,'void NativeRamBlock::stop(IOService *provider)',impl+'\nvoid NativeRamBlock::stop(IOService *provider)','concurrent method impls')
    p.write_text(text,newline='\n')
    return {'ramblock_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'m4_concurrent_depth':8}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--ufs',type=Path);p.add_argument('--ramblock',type=Path)
    a=p.parse_args();out={}
    if a.ufs:out.update(patch_ufs(a.ufs))
    if a.ramblock:
        out.update(patch_overlay(a.ramblock))
        out.update(patch_ramblock(a.ramblock))
    print(json.dumps(out,indent=2))
if __name__=='__main__':main()
