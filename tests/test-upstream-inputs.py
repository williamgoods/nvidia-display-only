"""Verify source pins fail closed without touching real source inputs."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_native', ROOT / 'prepare-native-core.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class SourcePinTests(unittest.TestCase):
    def fixture(self, root):
        (root / 'source.c').write_bytes(b'int example;\n')
        (root / 'inputs.json').write_text(json.dumps({
            'revision': prepare.BASELINE,
            'sha256': {'source.c': hashlib.sha256((root / 'source.c').read_bytes()).hexdigest()},
        }))

    def test_real_source_snapshot(self):
        self.assertGreater(len(prepare.check_upstream(ROOT / 'upstream')['sha256']), 100)

    def test_content_change_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); self.fixture(root)
            (root / 'source.c').write_bytes(b'int changed;\n')
            with self.assertRaisesRegex(AssertionError, 'input changed'):
                prepare.check_upstream(root)

    def test_missing_or_extra_file_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); self.fixture(root)
            (root / 'extra.h').write_bytes(b'new')
            with self.assertRaisesRegex(AssertionError, 'file set differs'):
                prepare.check_upstream(root)
            (root / 'extra.h').unlink(); (root / 'source.c').unlink()
            with self.assertRaisesRegex(AssertionError, 'file set differs'):
                prepare.check_upstream(root)

    def test_source_symlink_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); self.fixture(root)
            (root / 'alias.c').symlink_to(root / 'source.c')
            with self.assertRaisesRegex(AssertionError, 'Symlinked'):
                prepare.check_upstream(root)

    def test_revision_change_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); self.fixture(root)
            record = json.loads((root / 'inputs.json').read_text()); record['revision'] = 'different'
            (root / 'inputs.json').write_text(json.dumps(record))
            with self.assertRaisesRegex(AssertionError, 'revision differs'):
                prepare.check_upstream(root)


if __name__ == '__main__':
    unittest.main()
