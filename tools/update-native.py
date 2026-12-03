"""Install a sealed, explicitly supported native update over its pinned baseline.

Preserves the original two 3.1.907 recovery backups and old rollback entrance.
Also makes two immediate baseline backups. No hot load/unload or reboot.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
sys.dont_write_bytecode=True

HERE=Path(__file__).resolve().parent
BASE=Path('/Library/NullMoth/native-output-trial')


def contract_versions(value):
    assert isinstance(value,dict) and set(value)=={'targetVersion','baselineVersion'},'Invalid update contract'
    pair=(value['targetVersion'],value['baselineVersion'])
    assert pair in (('0.1.2','0.1.1'),('0.1.3','0.1.2'),('0.1.4','0.1.3'),('0.1.5','0.1.4'),('0.1.6','0.1.5'),('0.1.7','0.1.6'),('0.1.8','0.1.7'),('0.1.9','0.1.8'),('0.1.10','0.1.9'),('0.1.11','0.1.10'),('0.1.12','0.1.11')),'Unsupported native update transition'
    return pair


contract_path=HERE/'update-contract.json'
TARGET_VERSION,BASELINE_VERSION=contract_versions(json.loads(contract_path.read_text())) if contract_path.exists() else ('0.1.2','0.1.1')
UPDATE=BASE/'updates'/TARGET_VERSION
EXT=Path('/Library/Extensions')
KC=Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc')
STATE=BASE/'state.json'
NAMES=('NVDCore','NVDisplayOnly')
IDS=('local.nvdisplay.core','local.nvdisplay.output')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def read(path):return json.loads(path.read_text())


def regular(path):
    assert path.is_file() and not path.is_symlink(),'Unsafe file: '+str(path)
    for parent in path.parents:assert not parent.is_symlink(),'Symlink parent: '+str(parent)


def load(path,name):
    regular(path);spec=importlib.util.spec_from_file_location(name,path)
    result=importlib.util.module_from_spec(spec);spec.loader.exec_module(result);return result


def mutable_paths():
    return {str(STATE),str(KC)}|{str(EXT/(name+'.kext')/suffix) for name in NAMES for suffix in ('Contents/Info.plist','Contents/MacOS/'+name)}


def package(folder):
    pins=read(folder/'update-pins.json')
    assert all(not p.is_symlink() for p in folder.rglob('*'))
    actual={str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file()}
    assert actual==set(pins)|{'update-pins.json'},'Unexpected package files'
    for name,digest in pins.items():
        path=Path(name);assert not path.is_absolute() and '..' not in path.parts
        regular(folder/path);assert sha(folder/path)==digest,'Changed update package: '+name
    assert contract_versions(read(folder/'update-contract.json'))==(TARGET_VERSION,BASELINE_VERSION),'Package transition differs from updater'
    build=read(folder/'build-state.json');proof=read(folder/'preflight-evidence.json')
    assert build['nativeCopyEngine'] and build['removedApplicationRMClients'] and proof['result']=='passed'
    for relative,digest in build['sha256'].items():regular(folder/relative);assert sha(folder/relative)==digest
    for name,bundle in zip(NAMES,IDS):
        info=plistlib.loads((folder/(name+'.kext')/'Contents/Info.plist').read_bytes())
        assert info['CFBundleIdentifier']==bundle and info['CFBundleVersion']==TARGET_VERSION
        assert proof['actual'][bundle]['version']==TARGET_VERSION
        if name=='NVDisplayOnly':assert info['OSBundleLibraries']['com.apple.AppleGraphicsDeviceControl']=='1.0.0'
    return build


def baseline(folder):
    record=read(folder/'baseline-current.json');assert set(record)==mutable_paths()
    for name,row in record.items():regular(Path(name));assert sha(Path(name))==row['sha256'],'Installed baseline changed: '+name
    original=read(STATE);assert original['status']=='native_installed_restart_required'
    assert set(original['candidateFiles'])==mutable_paths()-{str(KC),str(STATE)}
    for bundle in IDS:assert original['loadedAfterRestart'][bundle]['version']==BASELINE_VERSION
    for name,digest in original['candidateFiles'].items():assert sha(Path(name))==digest,'State/file baseline mismatch'
    for name in NAMES:
        info=plistlib.loads((EXT/(name+'.kext')/'Contents/Info.plist').read_bytes())
        assert info['CFBundleVersion']==BASELINE_VERSION,'Disk baseline version differs'
    return record,original


def verify_copies(record):
    assert set(record)==mutable_paths()
    for name,row in record.items():
        assert re.fullmatch(r'file-[0-9]{2}',row['key']) and row['mode'] in (0o600,0o644,0o744,0o755)
        for side in ('backup','backup-mirror'):
            path=UPDATE/side/row['key'];regular(path);assert sha(path)==row['sha256'],'Damaged immediate update backup'


def restore_immediate(record,legacy):
    verify_copies(record)
    # Restore code/plists before the old KC, then its matching state record.
    order=sorted(record,key=lambda name:2 if name==str(STATE) else 1 if name==str(KC) else 0)
    for name in order:
        if name==str(KC):subprocess.run(['/bin/sync'],check=True)
        row=record[name];legacy.atomic(Path(name),(UPDATE/'backup'/row['key']).read_bytes(),row['mode'])


def install():
    package(HERE);record,previous=baseline(HERE);assert not UPDATE.exists(),'Inspect the previous update attempt before retrying'
    legacy_path=BASE/'staged/install-native.py';regular(legacy_path)
    assert legacy_path.stat().st_uid==0 and not legacy_path.stat().st_mode&0o022
    legacy=load(legacy_path,'original_native_installer')
    legacy.package(BASE/'staged')
    assert sha(BASE/'recover.sh')==sha(BASE/'staged/recover-native.sh'),'Original Recovery script changed'
    legacy.backups() # Full verification of BOTH original known-working 3.1.907 backups.
    subprocess.run(['/bin/sh',BASE/'recover.sh','--volume','/','--check'],check=True)
    UPDATE.mkdir(parents=True,mode=0o755);staged=UPDATE/'staged';staged.mkdir(mode=0o755)
    for name in [*read(HERE/'update-pins.json'),'update-pins.json']:
        source=HERE/name;target=staged/name;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,target);target.chmod(0o755 if name=='collect-native-log' else 0o644)
    package(staged);baseline(staged)
    preflight=load(staged/'preflight-native.py','update_preflight');before=preflight.entries(KC)
    assert before==previous['loadedAfterRestart'],'Current KC differs from recorded native baseline'
    for side in ('backup','backup-mirror'):
        (UPDATE/side).mkdir(mode=0o700)
        for name,row in record.items():legacy.atomic(UPDATE/side/row['key'],Path(name).read_bytes(),row['mode'])
    legacy.save(UPDATE/'backup/record.json',record);legacy.save(UPDATE/'before-kc.json',before)
    verify_copies(record)
    legacy.save(UPDATE/'update-state.json',dict(status='backup_ready',targetVersion=TARGET_VERSION,baselineVersion=BASELINE_VERSION))
    preflight.check(staged,replace_native=True)
    try:
        baseline(staged);expected={key:row for key,row in before.items() if key not in IDS}
        for name,bundle in zip(NAMES,IDS):
            for suffix in ('Contents/Info.plist','Contents/MacOS/'+name):
                relative=Path(name+'.kext')/suffix;target=EXT/relative
                legacy.atomic(target,(staged/relative).read_bytes(),0o755 if suffix.startswith('Contents/MacOS/') else 0o644)
            uuid=re.search(r'UUID:\s+([A-F0-9-]+)',preflight.run(['/usr/bin/dwarfdump','--uuid',EXT/(name+'.kext')/'Contents/MacOS'/name]),re.I)[1].upper()
            expected[bundle]=dict(version=TARGET_VERSION,path=str(EXT/(name+'.kext')),uuid=uuid)
        args=['/usr/bin/kmutil','create','--new','aux','--arch','x86_64','--explicit-only',
            '--boot-path','/System/Library/KernelCollections/BootKernelExtensions.kc',
            '--system-path','/System/Library/KernelCollections/SystemKernelExtensions.kc',
            '--auxiliary-path',UPDATE/'next.kc','--allow-missing-kdk','--no-authorization']
        for row in expected.values():args+=['--bundle-path',row['path']]
        output=preflight.run(args);legacy.atomic(UPDATE/'link.log',output.encode())
        assert preflight.entries(UPDATE/'next.kc')==expected,'Exact installed-path KC differs'
        subprocess.run(['/bin/sync'],check=True)
        legacy.atomic(KC,(UPDATE/'next.kc').read_bytes(),record[str(KC)]['mode'])
        assert preflight.entries(KC)==expected
        previous.update(loadedAfterRestart=expected,candidateFiles={name:sha(Path(name)) for name in previous['candidateFiles']},
            lastNativeUpdate=str(UPDATE),updatedAt=datetime.datetime.now().astimezone().isoformat(),hardwareVerified=False)
        legacy.save(STATE,previous)
        legacy.save(UPDATE/'update-state.json',dict(status='installed_restart_required',version=TARGET_VERSION,baselineVersion=BASELINE_VERSION,expected=expected))
    except BaseException:
        restore_immediate(record,legacy)
        assert preflight.entries(KC)==before
        legacy.save(UPDATE/'update-state.json',dict(status='failed_immediate_'+BASELINE_VERSION+'_restored'))
        raise
    print(TARGET_VERSION+' 试验版已安装，磁盘文件和正式缓存 UUID 均已核对。当前会话未热加载 NVIDIA；请保存工作后手动重启。')
    print('恢复已验证的 3.1.907：sudo /usr/bin/python3 /Library/NullMoth/native-output-trial/staged/install-native.py --rollback')
    print('Recovery 入口不变：/Library/NullMoth/native-output-trial/recover.sh')


def capture():
    assert HERE==UPDATE/'staged','Use the root-owned staged capture script'
    package(HERE);state=read(STATE);assert state['status']=='native_installed_restart_required'
    for name,digest in state['candidateFiles'].items():regular(Path(name));assert sha(Path(name))==digest
    preflight=load(HERE/'preflight-native.py','capture_preflight');loaded=preflight.run(['/usr/bin/kmutil','showloaded','--list-only'])
    for bundle in IDS:
        row=state['loadedAfterRestart'][bundle];assert row['version']==TARGET_VERSION
        assert re.search(re.escape(bundle)+r' \('+re.escape(row['version'])+r'\) '+re.escape(row['uuid']),loaded),'Loaded native version differs; restart first'
    assert not any(bundle in loaded for bundle in preflight.OLD)
    logs=BASE/'logs';logs.mkdir(mode=0o755,exist_ok=True)
    folder=logs/('capture-'+TARGET_VERSION+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
    subprocess.run([HERE/'collect-native-log','60',folder],check=True)
    for script,input_path,output_path in [('decode-log.py',folder,folder/'events.jsonl'),('analyze-log.py',folder/'events.jsonl',folder/'analysis.json')]:
        with output_path.open('w') as output:subprocess.run(['/usr/bin/python3',HERE/script,input_path],stdout=output,check=True)
    (folder/'loaded-kexts.txt').write_text(loaded)
    uid=int(os.environ.get('SUDO_UID','0'));gid=int(os.environ.get('SUDO_GID','0'))
    if uid>0:
        for path in folder.iterdir():regular(path);os.chown(path,uid,gid);path.chmod(0o600)
        os.chown(folder,uid,gid);folder.chmod(0o700)
    print('日志和分析：'+str(folder))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check',action='store_true');group.add_argument('--install',action='store_true');group.add_argument('--capture',action='store_true')
    args=parser.parse_args()
    if args.check:package(HERE);baseline(HERE);print('PASS: '+TARGET_VERSION+' package and exact '+BASELINE_VERSION+' baseline pins; no changes made.')
    else:
        assert os.geteuid()==0,'Use local sudo authentication'
        capture() if args.capture else install()
