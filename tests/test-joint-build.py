"""Reject modified external inputs before creating a driver build directory."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('amd_build', ROOT / 'tools/build-nootedred.py')
amd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(amd)


class JointBuildTests(unittest.TestCase):
    def test_host_probe_outputs_are_not_source_snapshot_inputs(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            for f in ('source.cpp', 'UPSTREAM.json', 'LOCAL-CHANGES.txt'):
                (root / f).write_text('source\n')
            (root / 'build').mkdir(); (root / 'build/probe').write_bytes(b'\x00binary')
            selected = amd.snapshot_files(root, dict(sourceFiles={'source.cpp': {}}))
            self.assertEqual(set(selected), {'source.cpp', 'UPSTREAM.json', 'LOCAL-CHANGES.txt'})

    def test_dependency_change_refused(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            def git(*args):
                return subprocess.check_output(['git', '-C', str(path), *args], stderr=subprocess.DEVNULL, text=True).strip()
            git('init', '-q'); (path / 'header.h').write_text('original\n')
            git('add', 'header.h')
            git('-c', 'user.name=Build Test', '-c', 'user.email=build-test@example.invalid', 'commit', '-qm', 'fixture')
            commit = git('rev-parse', 'HEAD')
            amd.dependency(path, commit)
            with self.assertRaises(AssertionError):
                amd.dependency(path, '0' * 40)
            (path / 'header.h').write_text('modified\n')
            with self.assertRaises(AssertionError):
                amd.dependency(path, commit)

    def test_bad_firmware_never_creates_build(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name); source = root / 'source'; source.mkdir()
            fw = root / 'external'; fw.mkdir(); (fw / 'fw.bin').write_bytes(b'changed')
            (source / 'UPSTREAM.json').write_text(json.dumps(dict(dependencies={}, externalFirmware={'fw.bin': dict(sha256=hashlib.sha256(b'original').hexdigest())})))
            (root / 'joint-build.json').write_text(json.dumps(dict(pair='test', nootedredVersion='1.0.1')))
            with patch.object(amd, 'ROOT', root), patch.object(amd, 'SOURCE', source):
                with self.assertRaisesRegex(AssertionError, 'Firmware differs'):
                    amd.build(root / 'out', root, fw)
            self.assertFalse((root / 'out').exists())

    def test_import_omits_firmware_and_sdk(self):
        source = ROOT / 'NootedRed'
        manifest = json.loads((source / 'UPSTREAM.json').read_text())
        for folder in ('Lilu', 'MacKernelSDK', '.git'):
            self.assertFalse((source / folder).exists())
        for name in manifest['externalFirmware']:
            self.assertFalse((source / name).exists())
        changes = {'NootedRed/NRed.cpp', 'NootedRed/X6000FB.cpp'}
        for name, expected in manifest['sourceFiles'].items():
            path = source / name
            self.assertTrue(path.is_file() and not path.is_symlink())
            if name not in changes:
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected['sha256'], name)


if __name__ == '__main__':
    unittest.main()
