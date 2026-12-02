import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('trial', ROOT / 'tools/trial.py')
trial = importlib.util.module_from_spec(spec); spec.loader.exec_module(trial)


class TrialTests(unittest.TestCase):
    def fixture(self, volume):
        base = volume / 'Library/NullMoth/display-only-trial'
        (base / 'backup').mkdir(parents=True)
        (base / 'backup-mirror').mkdir()
        record = json.loads((ROOT / 'baseline.json').read_text())['targets']
        for key, row in record.items():
            data = ('original:' + key).encode()
            row['sha256'] = hashlib.sha256(data).hexdigest()
            for copy in ('backup', 'backup-mirror'): (base / copy / key).write_bytes(data)
            target = volume / row['path'].lstrip('/')
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'candidate')
        text = ''.join(key + '\t' + row['path'] + '\t' + format(row['mode'], 'o') + '\n' for key, row in record.items())
        for copy in ('backup', 'backup-mirror'): (base / copy / 'restore.list').write_text(text)
        (base / 'backup/record.json').write_text(json.dumps(record))
        return base, record

    def recovery(self, volume, check=False):
        return subprocess.run(['/bin/sh', str(ROOT / 'tools/recover-trial.sh'), '--volume', str(volume),
                               *(['--check'] if check else [])], capture_output=True, text=True)

    def test_offline_preflight_is_readonly_then_restores_all_14(self):
        with tempfile.TemporaryDirectory() as folder:
            volume = Path(folder).resolve(); base, record = self.fixture(volume)
            self.assertEqual(trial.verify_backup(base), record)
            r = self.recovery(volume, True); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(all((volume / r['path'].lstrip('/')).read_bytes() == b'candidate' for r in record.values()))
            r = self.recovery(volume); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            for key, row in record.items():
                target = volume / row['path'].lstrip('/')
                self.assertEqual(target.read_bytes(), (base / 'backup' / key).read_bytes())
                self.assertEqual(target.stat().st_mode & 0o777, row['mode'])

    def test_damage_late_in_backup_prevents_any_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            volume = Path(folder).resolve(); base, record = self.fixture(volume)
            key = list(record)[-1]; (base / 'backup-mirror' / key).write_bytes(b'damaged')
            with self.assertRaises(AssertionError): trial.verify_backup(base)
            with patch.object(trial.os, 'open', side_effect=AssertionError('write attempted')):
                with self.assertRaisesRegex(AssertionError, 'Backup damaged'): trial.restore_files(record, base)
            self.assertNotEqual(self.recovery(volume).returncode, 0)
            self.assertTrue(all((volume / r['path'].lstrip('/')).read_bytes() == b'candidate' for r in record.values()))

    def test_symlink_destination_parent_refused_before_any_write(self):
        with tempfile.TemporaryDirectory() as folder:
            volume = Path(folder).resolve(); _, record = self.fixture(volume)
            parent = volume / 'Library/NullMoth/amd-relay'
            other = volume / 'other'; parent.rename(other); parent.symlink_to(other, target_is_directory=True)
            self.assertNotEqual(self.recovery(volume).returncode, 0)
            self.assertTrue(all((volume / r['path'].lstrip('/')).read_bytes() == b'candidate' for r in record.values()))

    def test_altered_restore_list_and_missing_file_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            volume = Path(folder).resolve(); base, record = self.fixture(volume)
            path = base / 'backup/restore.list'; path.write_text(path.read_text().replace('NVAccel.kext', 'NVRM.kext'))
            with self.assertRaises(AssertionError): trial.verify_backup(base)
            self.assertNotEqual(self.recovery(volume, True).returncode, 0)
            (base / 'backup' / list(record)[0]).unlink()
            with self.assertRaises(AssertionError): trial.verify_backup(base)

    def test_package_hash_drift_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            manifest = dict(variant='diagnostic_transition_existing_backend', nativeCEBackend=False,
                            built={'NVAccel': {'version': '3.1.907'}})
            (base / 'manifest.json').write_text(json.dumps(manifest))
            (base / 'trial-package.json').write_text(json.dumps({'manifest.json': trial.sha(base / 'manifest.json')}))
            self.assertEqual(trial.verify_package(base), manifest)
            (base / 'manifest.json').write_text('{}')
            with self.assertRaisesRegex(AssertionError, 'Package changed'): trial.verify_package(base)


if __name__ == '__main__': unittest.main()
