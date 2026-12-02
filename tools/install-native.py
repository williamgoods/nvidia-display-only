"""First-boot experiment only. No hot unload, reboot, EFI, SIP, PAT or BAR change.

--check is read-only. --install creates two verified immediate-baseline backups,
validates Recovery, root-links a scratch KC and then stages the next boot.
--rollback restores the current native experiment's immediate baseline.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
sys.dont_write_bytecode=True

HERE=Path(__file__).resolve().parent
BASE=Path('/Library/NullMoth/native-output-trial')
EXT=Path('/Library/Extensions')
KC=Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc')
DAEMON=Path('/Library/LaunchDaemons/com.nullmoth.amd-display-relay.plist')
OLD=('NVRM','NVRMFB','NVAccel','NVRMAGDC')
NEW=('NVDCore','NVDisplayOnly')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def read(path):return json.loads(path.read_text())


def regular(path):
    assert path.is_file() and not path.is_symlink(),'Not a regular file: '+str(path)
    for parent in path.parents:assert not parent.is_symlink(),'Symlink parent: '+str(parent)


def atomic(path,data,mode=0o644):
    assert not path.is_symlink()
    for parent in path.parents:assert not parent.is_symlink()
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.nvd-native-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data);stream.flush();os.fchmod(stream.fileno(),mode);os.fchown(stream.fileno(),0,0);os.fsync(stream.fileno())
        Path(name).replace(path)
        directory=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if Path(name).exists():Path(name).unlink()


def save(path,value):atomic(path,(json.dumps(value,indent=2)+'\n').encode())


def package(folder):
    pins=read(folder/'package-pins.json')
    assert all(not p.is_symlink() for p in folder.rglob('*')),'Symlink in package'
    actual={str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file()}
    assert actual==set(pins)|{'package-pins.json'},'Unexpected package files'
    for name,digest in pins.items():
        relative=Path(name);assert not relative.is_absolute() and '..' not in relative.parts
        path=folder/relative;regular(path);assert sha(path)==digest,'Package changed: '+name
    state=read(folder/'build-state.json');assert state['nativeCopyEngine'] and state['removedApplicationRMClients']
    assert read(folder/'preflight-evidence.json')['result']=='passed'
    return state


def allowed():
    paths={str(KC),str(DAEMON)}
    for name in OLD:
        paths.update(str(EXT/(name+'.kext')/suffix) for suffix in ('Contents/Info.plist','Contents/MacOS/'+name))
    paths.add(str(EXT/'NVRM.kext/Contents/_CodeSignature/CodeResources'))
    return paths


def baseline(folder):
    rows=read(folder/'baseline.json')
    assert len(rows)==11 and {row['path'] for row in rows.values()}==allowed()
    for key,row in rows.items():
        assert key and all(c.isalnum() or c=='-' for c in key)
        assert row['mode'] in (0o600,0o644,0o700,0o744,0o755)
        path=Path(row['path']);regular(path);assert sha(path)==row['sha256'],'Baseline changed: '+str(path)
    return rows


def manifest(rows):
    return ''.join(f"{key}\t{row['path']}\t{row['mode']:o}\t{row['sha256']}\n" for key,row in rows.items())


def backups():
    rows=read(BASE/'backup/record.json')
    assert len(rows)==11 and {row['path'] for row in rows.values()}==allowed()
    for side in ('backup','backup-mirror'):
        assert (BASE/side/'restore.list').read_text()==manifest(rows),'Changed restore list'
        for key,row in rows.items():
            assert key and all(c.isalnum() or c=='-' for c in key)
            source=BASE/side/key;regular(source);assert sha(source)==row['sha256'],'Damaged backup: '+key
    return rows


def module(folder):
    spec=importlib.util.spec_from_file_location('native_preflight',folder/'preflight-native.py')
    result=importlib.util.module_from_spec(spec);spec.loader.exec_module(result);return result


def restore():
    rows=backups() # Validate every backup and destination BEFORE moving anything.
    for row in rows.values():
        path=Path(row['path']);assert not path.is_symlink()
        for parent in path.parents:assert not parent.is_symlink()
    for name in NEW:
        path=EXT/(name+'.kext');retired=BASE/('retired-'+name+'.kext')
        assert not path.is_symlink() and not retired.exists() and not retired.is_symlink()
    ordered=sorted(rows.items(),key=lambda item:item[1]['path']==str(KC))
    for key,row in ordered:
        if row['path']==str(KC):subprocess.run(['/bin/sync'],check=True)
        atomic(Path(row['path']),(BASE/'backup'/key).read_bytes(),row['mode'])
    assert all(sha(Path(row['path']))==row['sha256'] for row in rows.values())
    assert module(BASE/'staged').entries(KC)==read(BASE/'baseline-kc.json')
    for name in NEW:
        path=EXT/(name+'.kext')
        if path.exists():path.rename(BASE/('retired-'+name+'.kext'))
    save(BASE/'state.json',dict(status='baseline_restored_restart_required'))


def install():
    package(HERE);rows=baseline(HERE);assert not BASE.exists(),'Inspect existing native experiment first'
    for name in NEW:assert not (EXT/(name+'.kext')).exists()
    BASE.mkdir(mode=0o755);staged=BASE/'staged';staged.mkdir(mode=0o755)
    # Root-owned copy, verified a second time, before executing its preflight.
    for name in [*read(HERE/'package-pins.json'),'package-pins.json']:
        path=Path(name);target=staged/path;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(HERE/path,target);target.chmod(0o755 if name=='collect-native-log' else 0o644)
    package(staged);baseline(staged);check=module(staged)
    before=check.entries(KC);save(BASE/'baseline-kc.json',before)
    import re
    loaded=check.run(['/usr/bin/kmutil','showloaded','--list-only'])
    for name in check.OLD:
        row=before[name]
        assert re.search(re.escape(name)+r' \('+re.escape(row['version'])+r'\) '+re.escape(row['uuid']),loaded),'Loaded baseline differs; inspect before replacing'
    assert 'local.nvdisplay.core' not in loaded and 'local.nvdisplay.output' not in loaded
    for side in ('backup','backup-mirror'):
        (BASE/side).mkdir(mode=0o700)
        for key,row in rows.items():atomic(BASE/side/key,Path(row['path']).read_bytes(),row['mode'])
        atomic(BASE/side/'restore.list',manifest(rows).encode(),0o600)
    save(BASE/'backup/record.json',rows);atomic(BASE/'recover.sh',(staged/'recover-native.sh').read_bytes(),0o755)
    backups()
    subprocess.run(['/bin/sh',BASE/'recover.sh','--volume','/','--check'],check=True)
    save(BASE/'state.json',dict(status='backup_ready',installed=False,hardwareVerified=False))
    check.check(staged) # Root offline link with ALL old NVIDIA modules excluded.
    try:
        baseline(staged)
        expected={key:row for key,row in before.items() if key not in check.OLD}
        for name in NEW:
            source=staged/(name+'.kext');target=EXT/source.name;shutil.copytree(source,target)
            for path in [target,*target.rglob('*')]:os.chown(path,0,0);path.chmod(0o755 if path.is_dir() or path.name==name else 0o644)
            import plistlib,re
            info=plistlib.loads((target/'Contents/Info.plist').read_bytes())
            uuid=re.search(r'UUID:\s+([A-F0-9-]+)',check.run(['/usr/bin/dwarfdump','--uuid',target/'Contents/MacOS'/name]),re.I)[1]
            expected[info['CFBundleIdentifier']]=dict(version=info['CFBundleVersion'],path=str(target),uuid=uuid.upper())
        args=['/usr/bin/kmutil','create','--new','aux','--arch','x86_64','--explicit-only',
            '--boot-path','/System/Library/KernelCollections/BootKernelExtensions.kc',
            '--system-path','/System/Library/KernelCollections/SystemKernelExtensions.kc',
            '--auxiliary-path',BASE/'next.kc','--allow-missing-kdk','--no-authorization']
        for row in expected.values():args+=['--bundle-path',row['path']]
        output=check.run(args);atomic(BASE/'link.log',output.encode())
        assert check.entries(BASE/'next.kc')==expected,'Installed-path KC dependencies or UUIDs differ'
        # Keep the active old service running until reboot; remove only its
        # on-disk launch entry. No hot unload, helper stop or display interruption.
        # Commit the new KC while BOTH bundle sets still exist. A power loss
        # before this atomic rename boots the old complete set; afterwards it
        # boots the new complete set. Retire old disk bundles only after commit.
        subprocess.run(['/bin/sync'],check=True)
        atomic(KC,(BASE/'next.kc').read_bytes(),stat.S_IMODE(KC.stat().st_mode));assert check.entries(KC)==expected
        (BASE/'retained-old-bundles').mkdir(mode=0o700)
        for name in OLD:(EXT/(name+'.kext')).rename(BASE/'retained-old-bundles'/(name+'.kext'))
        DAEMON.unlink()
        save(BASE/'state.json',dict(status='native_installed_restart_required',installed=True,hardwareVerified=False,
            loadedAfterRestart=expected,candidateFiles={str(p):sha(p) for name in NEW for p in (EXT/(name+'.kext')).rglob('*') if p.is_file()}))
    except BaseException:
        restore();raise
    print('原生首次开机试验版已写入磁盘；当前内存中仍是旧驱动。保存工作后手动重启。')
    print('Recovery: sh "/Volumes/<数据卷>/Library/NullMoth/native-output-trial/recover.sh" --volume "/Volumes/<数据卷>" --check')
    print('去掉 --check 可恢复此次安装前的完整工作状态。')


def main():
    parser=argparse.ArgumentParser(description=__doc__);group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check',action='store_true');group.add_argument('--install',action='store_true');group.add_argument('--rollback',action='store_true');group.add_argument('--capture',action='store_true')
    args=parser.parse_args()
    if args.check:
        package(HERE);baseline(HERE);assert not BASE.exists();print('PASS: package and immediate baseline pins. No files changed.');return
    assert os.geteuid()==0,'Use local sudo authentication'
    if args.capture:
        capture()
    elif args.rollback:
        assert HERE==BASE/'staged','Use the root-owned staged rollback script'
        assert read(BASE/'state.json')['status']=='native_installed_restart_required'
        restore();print('已恢复本次原生试验前的驱动、助手服务和内核缓存；手动重启后生效。')
    else:install()


def capture():
    import datetime,re
    assert HERE==BASE/'staged','Use the root-owned staged capture script'
    package(HERE);state=read(BASE/'state.json');assert state['status']=='native_installed_restart_required'
    for name,digest in state['candidateFiles'].items():regular(Path(name));assert sha(Path(name))==digest
    check=module(HERE);loaded=check.run(['/usr/bin/kmutil','showloaded','--list-only'])
    for name in ('local.nvdisplay.core','local.nvdisplay.output'):
        row=state['loadedAfterRestart'][name]
        assert re.search(re.escape(name)+r' \('+re.escape(row['version'])+r'\) '+re.escape(row['uuid']),loaded),'Loaded native version/UUID differs; restart first'
    assert not any(name in loaded for name in check.OLD),'Old NVIDIA module still loaded'
    logs=BASE/'logs';logs.mkdir(mode=0o755,exist_ok=True)
    folder=logs/('capture-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    subprocess.run([HERE/'collect-native-log','60',folder],check=True)
    with (folder/'events.jsonl').open('w') as output:subprocess.run(['/usr/bin/python3',HERE/'decode-log.py',folder],stdout=output,check=True)
    with (folder/'analysis.json').open('w') as output:subprocess.run(['/usr/bin/python3',HERE/'analyze-log.py',folder/'events.jsonl'],stdout=output,check=True)
    atomic(folder/'loaded-kexts.txt',loaded.encode())
    uid=int(os.environ.get('SUDO_UID','0'));gid=int(os.environ.get('SUDO_GID','0'))
    if uid>0:
        for path in folder.iterdir():
            regular(path);os.chown(path,uid,gid);path.chmod(0o600)
        os.chown(folder,uid,gid);folder.chmod(0o700)
    print('日志和分析：'+str(folder))


if __name__=='__main__':main()
