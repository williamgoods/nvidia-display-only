"""Exercise the actual generated shell recovery against temporary volumes."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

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


if __name__ == '__main__': unittest.main()
