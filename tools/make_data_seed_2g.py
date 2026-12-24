#!/usr/bin/env python3
"""Grow the known-good 512 MiB APFS Data seed to 2 GiB on macOS, then re-pack it as DBRDISK1.

Only a fresh owned sparse file is modified, through hdiutil/diskutil.  The packed representation holds only non-zero 4 KiB blocks,
so the 2 GiB image remains about the same size as the 512 MiB one.
"""
from pathlib import Path
import argparse, hashlib, json, os, plistlib, shutil, struct, subprocess, sys

def blocks(path):
    out=[]; off=0
    with path.open('rb') as f:
        while chunk:=f.read(4096):
            if len(chunk)!=4096: raise RuntimeError('partial image block')
            if chunk!=bytes(4096):
                if out and out[-1][0]+out[-1][1]==off: out[-1][1]+=4096
                else: out.append([off,4096])
            off+=4096
    return out,off

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--input',type=Path,required=True);ap.add_argument('--output',type=Path,required=True);a=ap.parse_args()
    if sys.platform!='darwin': raise SystemExit('macOS hdiutil/diskutil required')
    inp=a.input.resolve();out=a.output.resolve()
    if out.exists(): raise SystemExit('output must be new')
    out.mkdir(parents=True)
    data=inp.read_bytes()
    magic,ver,bs,logical,n=struct.unpack_from('<8sIIQQ',data,0)
    if magic!=b'DBRDISK1' or ver!=1 or bs!=4096 or logical!=536870912: raise SystemExit('unexpected 512MiB seed header')
    ext=[struct.unpack_from('<QQ',data,32+i*16) for i in range(n)]
    if 32+16*n>len(data): raise SystemExit('truncated extent table')
    raw=out/'data512.raw'
    raw.touch(); raw.chmod(0o600)
    with raw.open('r+b') as f:
        f.truncate(logical); pos=32+16*n
        for start,count in ext:
            if start%4096 or count%4096 or start+count>logical: raise SystemExit('bad extent')
            chunk=data[pos:pos+count]
            if len(chunk)!=count: raise SystemExit('truncated extent payload')
            pos+=count; f.seek(start); f.write(chunk)
        if pos!=len(data): raise SystemExit('trailing data')
    if raw.read_bytes()[32:36]!=b'NXSB': raise SystemExit('not an APFS container')
    newraw=out/'data2g.raw'
    newraw.touch(); newraw.chmod(0o600)
    with newraw.open('r+b') as dst,raw.open('rb') as src:
        dst.truncate(2147483648)
        for start,count in ext:
            src.seek(start); chunk=src.read(count); dst.seek(start); dst.write(chunk)
    info=plistlib.loads(subprocess.check_output(['hdiutil','attach','-readwrite','-nobrowse','-owners','off','-imagekey','diskimage-class=CRawDiskImage','-plist',str(newraw)]))
    devs=[e['dev-entry'] for e in info.get('system-entities',[]) if e.get('dev-entry')]
    print('attached',devs,flush=True)
    ok=False;last=''
    try:
        for dev in devs:
            for target in devs:
                r=subprocess.run(['diskutil','apfs','resizeContainer',target,'2048m'],capture_output=True,text=True)
                last=r.stdout+r.stderr
                print('resize',target,'rc',r.returncode,last[-400:],flush=True)
                if r.returncode==0: ok=True;break
            if ok:break
        if not ok: raise SystemExit('resizeContainer failed: '+last)
        # Verify the container reports the larger store, then detach every attached entity.
        listed=subprocess.run(['diskutil','apfs','list','-plist'],capture_output=True,text=True)
        (out/'apfs-list.plist').write_text(listed.stdout if listed.returncode==0 else listed.stderr)
        # Prefer Data-seed copies of backboardd's AnyUser prefs over a kernel mount overlay, so the
        # third addon mount slot can stay the iPadOS 17 wallpaper PNG overlay.  The owner Data mount
        # is at /private/var, hence mobile/... and root/... under the APFS volume root.
        mount=next((Path(e['mount-point']) for e in info.get('system-entities',[]) if e.get('mount-point')), None)
        if mount is None:
            mounted=subprocess.run(['hdiutil','mount','-plist',devs[0]],capture_output=True,text=True)
            if mounted.returncode==0:
                mp=plistlib.loads(mounted.stdout.encode())
                mount=next((Path(e['mount-point']) for e in mp.get('system-entities',[]) if e.get('mount-point')), None)
        print('mount point', mount, 'root entries', sorted(x.name for x in mount.iterdir()) if mount else None, flush=True)
        if mount is None: raise SystemExit('APFS seed volume did not mount')
        prefs=plistlib.dumps({'CAEnableDeepFramebuffer':False,'CAEnableFramebufferCompression':False,'CAEnableIOSurfaceCompression':False},fmt=plistlib.FMT_BINARY)
        for rel,uid,gid in [('Library/Preferences/com.apple.backboardd.plist',0,0),
                            ('Library/Preferences/backboardd.plist',0,0),
                            ('mobile/Library/Preferences/com.apple.backboardd.plist',501,20),
                            ('mobile/Library/Preferences/backboardd.plist',501,20),
                            ('root/Library/Preferences/com.apple.backboardd.plist',0,0),
                            ('root/Library/Preferences/backboardd.plist',0,0)]:
            dest=mount/rel; dest.parent.mkdir(parents=True,exist_ok=True); dest.write_bytes(prefs); dest.chmod(0o644)
            subprocess.run(['sudo','chown',f'{uid}:{gid}',str(dest)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            print('wrote',rel,len(prefs),flush=True)
        subprocess.run(['sync'])
    finally:
        for dev in reversed(devs):
            subprocess.run(['hdiutil','detach',dev],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            subprocess.run(['hdiutil','detach','-force',dev],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if newraw.stat().st_size!=2147483648: raise SystemExit('grown image size differs')
    if newraw.read_bytes()[32:36]!=b'NXSB': raise SystemExit('grown image lost APFS container')
    # APFS container superblock: nx_block_count at offset 40. diskutil's "2048m" is
    # 2,048,000,000 bytes (500000 blocks), slightly below the 2 GiB RAWDISK size;
    # the DBRDISK logical size still covers the full file. Accept either exact 2 GiB
    # or the 2.048 GB decimal container as long as it grew well past the 512 MiB seed.
    with newraw.open('rb') as f: head=f.read(4096)
    nx_blocks=struct.unpack_from('<Q',head,40)[0]
    if not (500000 <= nx_blocks <= 524288): raise SystemExit(f'unexpected grown container block count {nx_blocks}')
    packed=out/'data2g.packed'
    ext2,total=blocks(newraw)
    with packed.open('wb') as f:
        f.write(struct.pack('<8sIIQQ',b'DBRDISK1',1,4096,total,len(ext2)))
        for start,count in ext2: f.write(struct.pack('<QQ',start,count))
        for start,count in ext2:
            with newraw.open('rb') as src: src.seek(start); f.write(src.read(count))
    report={'input_sha256':hashlib.sha256(data).hexdigest(),'logical_bytes':total,'nx_block_count':nx_blocks,'extents':len(ext2),
            'packed_bytes':packed.stat().st_size,'packed_sha256':hashlib.sha256(packed.read_bytes()).hexdigest(),'resize_ok':ok}
    (out/'result.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))

if __name__=='__main__':main()
