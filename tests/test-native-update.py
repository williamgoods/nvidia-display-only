import hashlib
import importlib.util
import json
import plistlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent.parent
spec=importlib.util.spec_from_file_location('native_update',HERE/'tools/update-native.py')
update=importlib.util.module_from_spec(spec);spec.loader.exec_module(update)


class UpdateRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir='/private/tmp');self.root=Path(self.temp.name)
        self.saved={name:getattr(update,name) for name in ('BASE','UPDATE','EXT','KC','STATE')}
        update.BASE=self.root/'Library/NullMoth/native-output-trial';update.UPDATE=update.BASE/'updates/0.1.1'
        update.EXT=self.root/'Library/Extensions';update.KC=self.root/'Library/KernelCollections/AuxiliaryKernelExtensions.kc';update.STATE=update.BASE/'state.json'
        self.record={};self.operations=[]
        for side in ('backup','backup-mirror'):(update.UPDATE/side).mkdir(parents=True)
        for index,name in enumerate(sorted(update.mutable_paths())):
            path=Path(name);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'candidate')
            data=('original '+name).encode();key=f'file-{index:02d}'
            self.record[name]=dict(key=key,mode=0o744 if path==update.KC else 0o644,sha256=hashlib.sha256(data).hexdigest())
            for side in ('backup','backup-mirror'):(update.UPDATE/side/key).write_bytes(data)
        def atomic(path,data,mode):
            self.operations.append(str(path));pending=path.with_suffix('.pending');pending.write_bytes(data);pending.chmod(mode);pending.replace(path)
        self.legacy=SimpleNamespace(atomic=atomic)
        self.sync=patch.object(update.subprocess,'run',side_effect=lambda *args,**kwargs:self.operations.append('sync'))
        self.sync.start()
    def tearDown(self):
        self.sync.stop()
        for name,value in self.saved.items():setattr(update,name,value)
        self.temp.cleanup()
    def test_restore_all_files_before_cache_then_matching_state(self):
        update.restore_immediate(self.record,self.legacy)
        for name,row in self.record.items():
            self.assertEqual(update.sha(Path(name)),row['sha256']);self.assertEqual(Path(name).stat().st_mode&0o777,row['mode'])
        self.assertEqual(self.operations[-2:],[str(update.KC),str(update.STATE)])
        self.assertEqual(self.operations[-3],'sync')
        self.assertEqual(set(self.operations[:-3]),update.mutable_paths()-{str(update.KC),str(update.STATE)})
    def assert_no_writes(self):
        with self.assertRaises(AssertionError):update.restore_immediate(self.record,self.legacy)
        self.assertEqual(self.operations,[])
        for name in update.mutable_paths():self.assertEqual(Path(name).read_bytes(),b'candidate')
    def test_both_copies_corrupted_before_first_write(self):
        key=next(iter(self.record.values()))['key']
        for side in ('backup','backup-mirror'):(update.UPDATE/side/key).write_bytes(b'corrupted')
        self.assert_no_writes()
    def test_changed_mirror_refused(self):
        key=next(iter(self.record.values()))['key'];(update.UPDATE/'backup-mirror'/key).write_bytes(b'changed')
        self.assert_no_writes()
    def test_backup_symlink_refused(self):
        key=next(iter(self.record.values()))['key'];path=update.UPDATE/'backup'/key;data=path.read_bytes();path.unlink()
        outside=self.root/'outside';outside.write_bytes(data);path.symlink_to(outside)
        self.assert_no_writes()
    def test_unexpected_destination_refused(self):
        self.record[str(self.root/'unexpected')]=dict(next(iter(self.record.values())))
        self.assert_no_writes()
    def test_unsafe_backup_mode_refused(self):
        next(iter(self.record.values()))['mode']=0o777;self.assert_no_writes()


class PackageTransitionTests(unittest.TestCase):
    target_version='0.1.3'
    baseline_version='0.1.2'

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir='/private/tmp');self.root=Path(self.temp.name)
        self.saved={name:getattr(update,name) for name in ('BASE','UPDATE','EXT','KC','STATE','TARGET_VERSION','BASELINE_VERSION')}
        update.BASE=self.root/'Library/NullMoth/native-output-trial';update.UPDATE=update.BASE/'updates'/self.target_version
        update.EXT=self.root/'Library/Extensions';update.KC=self.root/'Library/KernelCollections/AuxiliaryKernelExtensions.kc';update.STATE=update.BASE/'state.json'
        update.TARGET_VERSION=self.target_version;update.BASELINE_VERSION=self.baseline_version
        self.package=self.root/'package';self.package.mkdir()
        files={};candidate={}
        for name,bundle in zip(update.NAMES,update.IDS):
            relative=Path(name+'.kext')/'Contents'
            info=dict(CFBundleIdentifier=bundle,CFBundleVersion=self.target_version,OSBundleLibraries={'com.apple.AppleGraphicsDeviceControl':'1.0.0'})
            self.save(relative/'Info.plist',info,plist=True)
            path=self.package/relative/'MacOS'/name;path.parent.mkdir();path.write_bytes(b'candidate '+name.encode())
            for suffix in ('Info.plist','MacOS/'+name):
                relative_file=relative/suffix;files[str(relative_file)]=update.sha(self.package/relative_file)
                baseline_file=update.EXT/relative_file;baseline_file.parent.mkdir(parents=True,exist_ok=True)
                if suffix=='Info.plist':
                    old=dict(info,CFBundleVersion=self.baseline_version);baseline_file.write_bytes(plistlib.dumps(old))
                else:baseline_file.write_bytes(b'baseline '+name.encode())
                candidate[str(baseline_file)]=update.sha(baseline_file)
        self.save('build-state.json',dict(nativeCopyEngine=True,removedApplicationRMClients=True,sha256=files))
        self.save('preflight-evidence.json',dict(result='passed',actual={b:dict(version=self.target_version) for b in update.IDS}))
        self.save('update-contract.json',dict(targetVersion=self.target_version,baselineVersion=self.baseline_version))
        update.STATE.parent.mkdir(parents=True);update.KC.parent.mkdir(parents=True);update.KC.write_bytes(b'baseline kc')
        update.STATE.write_text(json.dumps(dict(status='native_installed_restart_required',candidateFiles=candidate,
            loadedAfterRestart={b:dict(version=self.baseline_version) for b in update.IDS})))
        self.seal_baseline();self.seal()
    def tearDown(self):
        for name,value in self.saved.items():setattr(update,name,value)
        self.temp.cleanup()
    def save(self,name,value,plist=False):
        path=self.package/name;path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(plistlib.dumps(value) if plist else json.dumps(value).encode())
    def seal(self):
        pins={str(p.relative_to(self.package)):update.sha(p) for p in self.package.rglob('*') if p.is_file() and p.name!='update-pins.json'}
        self.save('update-pins.json',pins)
    def seal_baseline(self):
        record={name:dict(key=f'file-{index:02d}',sha256=update.sha(Path(name)),mode=0o644)
            for index,name in enumerate(sorted(update.mutable_paths()))}
        self.save('baseline-current.json',record)
    def test_package_and_exact_baseline(self):
        update.package(self.package);update.baseline(self.package)
    def test_unknown_transition_refused(self):
        for pair in [('0.1.5','0.1.3'),('0.1.6','0.1.4'),('0.1.7','0.1.5'),('0.1.8','0.1.6'),('0.1.9','0.1.7'),('0.1.4','0.1.2'),('0.1.3','0.1.1'),('../outside','0.1.2')]:
            with self.assertRaises(AssertionError):update.contract_versions(dict(targetVersion=pair[0],baselineVersion=pair[1]))
    def test_resealed_wrong_contract_refused(self):
        self.save('update-contract.json',dict(targetVersion='0.1.2',baselineVersion='0.1.1'));self.seal()
        with self.assertRaises(AssertionError):update.package(self.package)
    def test_resealed_wrong_disk_baseline_version_refused(self):
        path=update.EXT/'NVDCore.kext/Contents/Info.plist';info=plistlib.loads(path.read_bytes());info['CFBundleVersion']='0.1.1';path.write_bytes(plistlib.dumps(info))
        state=update.read(update.STATE);state['candidateFiles'][str(path)]=update.sha(path);update.STATE.write_text(json.dumps(state));self.seal_baseline()
        with self.assertRaises(AssertionError):update.baseline(self.package)
    def test_resealed_current_file_not_matching_state_refused(self):
        path=update.EXT/'NVDCore.kext/Contents/MacOS/NVDCore';path.write_bytes(b'unrecorded binary');self.seal_baseline()
        with self.assertRaises(AssertionError):update.baseline(self.package)
    def test_changed_package_binary_refused(self):
        (self.package/'NVDCore.kext/Contents/MacOS/NVDCore').write_bytes(b'changed')
        with self.assertRaises(AssertionError):update.package(self.package)
    def test_wrong_recorded_baseline_version_refused(self):
        state=update.read(update.STATE);state['loadedAfterRestart'][update.IDS[0]]['version']='0.1.1';update.STATE.write_text(json.dumps(state));self.seal_baseline()
        with self.assertRaises(AssertionError):update.baseline(self.package)


class DiagnosticPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.4'
    baseline_version='0.1.3'

class FramebufferPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.5'
    baseline_version='0.1.4'

class GammaPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.6'
    baseline_version='0.1.5'

    def test_explicit_latest_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.6',baselineVersion='0.1.5')),('0.1.6','0.1.5'))


class SchedulingPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.7'
    baseline_version='0.1.6'

    def test_explicit_scheduling_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.7',baselineVersion='0.1.6')),('0.1.7','0.1.6'))


class CallTimingPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.8'
    baseline_version='0.1.7'

    def test_explicit_call_timing_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.8',baselineVersion='0.1.7')),('0.1.8','0.1.7'))
        for target,baseline in [('0.1.8','0.1.6'),('0.1.7','0.1.8'),('0.1.13','0.1.12')]:
            with self.assertRaises(AssertionError):
                update.contract_versions(dict(targetVersion=target,baselineVersion=baseline))


class BoundaryPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.9'
    baseline_version='0.1.8'

    def test_explicit_boundary_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.9',baselineVersion='0.1.8')),('0.1.9','0.1.8'))
        for baseline in ('0.1.7','0.1.9'):
            with self.assertRaises(AssertionError):update.contract_versions(dict(targetVersion='0.1.9',baselineVersion=baseline))

class CePackageTransitionTests(PackageTransitionTests):
    target_version='0.1.10'
    baseline_version='0.1.9'

    def test_explicit_ce_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.10',baselineVersion='0.1.9')),('0.1.10','0.1.9'))
        for baseline in ('0.1.8','0.1.10'):
            with self.assertRaises(AssertionError):update.contract_versions(dict(targetVersion='0.1.10',baselineVersion=baseline))

class JointPackageTransitionTests(PackageTransitionTests):
    target_version='0.1.11'
    baseline_version='0.1.10'

    def test_explicit_joint_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.11',baselineVersion='0.1.10')),('0.1.11','0.1.10'))
        for baseline in ('0.1.9','0.1.11'):
            with self.assertRaises(AssertionError):update.contract_versions(dict(targetVersion='0.1.11',baselineVersion=baseline))

class PipelinePackageTransitionTests(PackageTransitionTests):
    target_version='0.1.12'
    baseline_version='0.1.11'

    def test_explicit_pipeline_pair_only(self):
        self.assertEqual(update.contract_versions(dict(targetVersion='0.1.12',baselineVersion='0.1.11')),('0.1.12','0.1.11'))
        for baseline in ('0.1.10','0.1.12','../outside'):
            with self.assertRaises(AssertionError):update.contract_versions(dict(targetVersion='0.1.12',baselineVersion=baseline))

if __name__=='__main__':unittest.main()
