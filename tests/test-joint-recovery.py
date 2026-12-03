"""Exercise the actual generated shell recovery against temporary volumes."""
import hashlib
import importlib.util
import json
import plistlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('joint_installer', ROOT / 'tools/deploy-joint-update.py')
joint = importlib.util.module_from_spec(spec); spec.loader.exec_module(joint)


class RecoveryTests(unittest.TestCase):
    def fixture(self, root):
        root = root.resolve()
        volume = root / 'Data Volume'; efi = root / 'EFI Volume'; folder = root / 'sealed'
        folder.mkdir(); targets = {}; rows = []
        for i, (domain, relative) in enumerate([('nv', f) for f in sorted(joint.NV_FILES)] + [('efi', f) for f in sorted(joint.EFI_FILES)]):
            key = 'file-%02d' % i; data = ('old-%d' % i).encode(); digest = hashlib.sha256(data).hexdigest()
            for side in ('backup', 'backup-mirror'):
                (folder / side).mkdir(exist_ok=True); (folder / side / key).write_bytes(data)
            target = (volume if domain == 'nv' else efi) / relative
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'new')
            targets[target] = data; rows.append(f'{key}\t{domain}\t{relative}\t644\t{digest}\n')
        for side in ('backup', 'backup-mirror'):
            (folder / side / 'restore.list').write_text(''.join(rows))
        config = efi / 'EFI/OC/config.plist'; config.write_bytes(b'unchanged-config')
        (folder / 'config.sha256').write_text(hashlib.sha256(config.read_bytes()).hexdigest() + '\n')
        script = folder / 'recover-joint.sh'; script.write_text(joint.recovery_script())
        return script, volume, efi, targets

    def run_script(self, fixture, check=True):
        script, volume, efi, _ = fixture
        return subprocess.run(['/bin/sh', str(script), '--volume', str(volume), '--efi', str(efi), *(['--check'] if check else [])], capture_output=True)

    def test_check_then_restore_exactly_both_domains(self):
        with tempfile.TemporaryDirectory() as name:
            f = self.fixture(Path(name))
            self.assertEqual(self.run_script(f).returncode, 0)
            self.assertTrue(all(p.read_bytes() == b'new' for p in f[3]))
            self.assertEqual(self.run_script(f, check=False).returncode, 0)
            for path, old in f[3].items(): self.assertEqual(path.read_bytes(), old)
            self.assertEqual((f[2] / 'EFI/OC/config.plist').read_bytes(), b'unchanged-config')

    def test_damaged_mirror_or_configuration_refuses_before_any_write(self):
        with tempfile.TemporaryDirectory() as name:
            f = self.fixture(Path(name)); mirror = f[0].parent / 'backup-mirror/file-00'; old = mirror.read_bytes()
            mirror.write_bytes(b'bad'); self.assertNotEqual(self.run_script(f, False).returncode, 0)
            self.assertTrue(all(p.read_bytes() == b'new' for p in f[3]))
            mirror.write_bytes(old); (f[2] / 'EFI/OC/config.plist').write_bytes(b'changed-config')
            self.assertNotEqual(self.run_script(f, False).returncode, 0)
            self.assertTrue(all(p.read_bytes() == b'new' for p in f[3]))

    def test_symlink_target_and_extra_target_are_refused(self):
        with tempfile.TemporaryDirectory() as name:
            f = self.fixture(Path(name)); target = next(iter(f[3])); target.unlink(); target.symlink_to(f[2] / 'EFI/OC/config.plist')
            self.assertNotEqual(self.run_script(f, False).returncode, 0)
            target.unlink(); target.write_bytes(b'new')
            for side in ('backup', 'backup-mirror'):
                p = f[0].parent / side / 'restore.list'; p.write_text(p.read_text() + 'file-99\tnv\tLibrary/Unexpected\t644\t' + '0' * 64 + '\n')
            self.assertNotEqual(self.run_script(f, False).returncode, 0)
            self.assertTrue(all(p.read_bytes() == b'new' for p in f[3]))

    def test_efi_root_mount_mode_700_is_preserved(self):
        with tempfile.TemporaryDirectory() as name:
            f = self.fixture(Path(name))
            for side in ('backup', 'backup-mirror'):
                p = f[0].parent / side / 'restore.list'
                lines = p.read_text().splitlines()
                p.write_text('\n'.join(line.replace('\t644\t', '\t700\t') if '\tefi\t' in line else line for line in lines) + '\n')
            self.assertEqual(self.run_script(f).returncode, 0)
            self.assertEqual(self.run_script(f, False).returncode, 0)
            for path, old in f[3].items(): self.assertEqual(path.read_bytes(), old)


class JointTransitionTests(unittest.TestCase):
    def pair(self, target='0.1.12'):
        return dict(nvidiaVersion=target, nootedredVersion='1.0.1', pair='joint-'+target+'-nr1.0.1')

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir='/private/tmp');self.root=Path(self.temp.name)
        self.base=self.root/'baseline';self.prior=self.base/'joint-updates/joint-0.1.11-nr1.0.1'
        self.prior.mkdir(parents=True)
        self.bundle=self.root/'efi/EFI/OC/Kexts/NootedRed.kext'
        (self.bundle/'Contents/MacOS').mkdir(parents=True)
        (self.bundle/'Contents/MacOS/NootedRed').write_bytes(b'fixture old AMD')
        (self.bundle/'Contents/Info.plist').write_bytes(plistlib.dumps(dict(CFBundleVersion='1.0.1',JointOutputBuild=self.pair('0.1.11')['pair'])))
        self.efi=dict(partitionUuid='fixture-partition',configSha256='c'*64,uuid='fixture-amd')
        backups=[]
        for domain,names in [('nv',sorted(joint.NV_FILES)),('efi',sorted(joint.EFI_FILES))]:
            for name in names:
                key='file-%02d'%len(backups);data=('fixture backup '+key).encode()
                for side in ('backup','backup-mirror'):
                    folder=self.prior/side;folder.mkdir(exist_ok=True);(folder/key).write_bytes(data)
                backups.append(dict(domain=domain,relative=name,key=key,sha256=hashlib.sha256(data).hexdigest()))
        self.state=dict(status='installed_restart_required',pair=self.pair('0.1.11'),efi=dict(self.efi),amdUuid=self.efi['uuid'],
                        backups=backups,candidateAmdFiles=joint.bundle_files(self.bundle))
        self.save();self.base_patch=patch.object(joint,'BASE',self.base);self.base_patch.start()

    def tearDown(self):
        self.base_patch.stop();self.temp.cleanup()

    def save(self):
        (self.prior/'state.json').write_text(json.dumps(self.state))

    def verify(self):
        joint.verify_prior_joint('0.1.12','0.1.11',self.efi,self.bundle)

    def test_explicit_pair_contract(self):
        self.assertEqual(joint.joint_transition(self.pair()),('0.1.12','0.1.11','1.0.1'))
        self.assertEqual(joint.joint_transition(self.pair('0.1.11')),('0.1.11','0.1.10','0.9.0'))
        for target in ('0.1.10','0.1.13','../outside'):
            with self.assertRaises(AssertionError):joint.joint_transition(self.pair(target))
        for field,value in [('pair','joint-0.1.11-nr1.0.1'),('nootedredVersion','0.9.0')]:
            bad=self.pair();bad[field]=value
            with self.assertRaises(AssertionError):joint.joint_transition(bad)

    def test_exact_prior_pair_and_two_backup_copies(self):
        self.verify()
        (self.prior/'backup-mirror/file-00').write_bytes(b'bad')
        with self.assertRaises(AssertionError):self.verify()

    def test_stale_partition_configuration_or_loaded_identity_refused(self):
        for field in ('partitionUuid','configSha256','uuid'):
            original=self.efi[field];self.efi[field]='changed'
            with self.assertRaises(AssertionError):self.verify()
            self.efi[field]=original
        self.state['status']='paired_baseline_restored_restart_required';self.save()
        with self.assertRaises(AssertionError):self.verify()

    def test_changed_efi_files_and_resealed_wrong_pair_refused(self):
        (self.bundle/'Contents/MacOS/NootedRed').write_bytes(b'changed')
        with self.assertRaises(AssertionError):self.verify()
        self.state['candidateAmdFiles']=joint.bundle_files(self.bundle)
        info=self.bundle/'Contents/Info.plist'
        info.write_bytes(plistlib.dumps(dict(CFBundleVersion='1.0.1',JointOutputBuild='wrong-pair')))
        self.state['candidateAmdFiles']=joint.bundle_files(self.bundle);self.save()
        with self.assertRaises(AssertionError):self.verify()

    def test_capture_dispatches_to_sealed_target_version(self):
        new=self.prior.with_name(self.pair()['pair']);new.mkdir()
        state=dict(self.state,pair=self.pair());path=new/'state.json';path.write_text(json.dumps(state))
        mount=self.root/'efi'
        with patch.object(joint,'verify_backups'),patch.object(joint,'mounted',return_value=('fixture-device',mount)), \
             patch.object(joint,'run',return_value='org.ChefKiss.NootedRed (1.0.1) fixture-amd'),patch.object(joint.subprocess,'run') as run:
            joint.operate(path,'capture')
            self.assertEqual(run.call_args.args[0][2],self.base/'updates/0.1.12/staged/update-native.py')
            self.assertEqual(run.call_args.args[0][-1],'--capture')


if __name__ == '__main__': unittest.main()
