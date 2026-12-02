"""Exercise native rollback layout, including removed bundles and refused writes."""
import hashlib
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE=Path(__file__).resolve().parent.parent
spec=importlib.util.spec_from_file_location('native_installer',HERE/'tools/install-native.py')
installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir='/private/tmp');self.root=Path(self.temp.name)
        self.base=self.root/'Library/NullMoth/native-output-trial'
        self.rows={}
        for side in ('backup','backup-mirror'):(self.base/side).mkdir(parents=True)
        for index,path in enumerate(sorted(installer.allowed())):
            key=f'file-{index:02d}';data=('original '+path).encode()
            self.rows[key]=dict(path=path,mode=0o744 if path.endswith('.kc') else 0o644,sha256=hashlib.sha256(data).hexdigest())
            for side in ('backup','backup-mirror'):(self.base/side/key).write_bytes(data)
        for side in ('backup','backup-mirror'):(self.base/side/'restore.list').write_text(installer.manifest(self.rows))
        for name in installer.NEW:
            path=self.root/'Library/Extensions'/(name+'.kext');path.mkdir(parents=True)
            (path/'native').write_text('failed native experiment')
    def tearDown(self):self.temp.cleanup()
    def run_recovery(self,check=False):
        return subprocess.run(['/bin/sh',str(HERE/'tools/recover-native.sh'),'--volume',str(self.root),*(['--check'] if check else [])],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    def test_check_writes_nothing_and_restore_recovers_all_removed_bundles(self):
        self.assertEqual(self.run_recovery(True).returncode,0)
        for row in self.rows.values():self.assertFalse((self.root/row['path'].lstrip('/')).exists())
        result=self.run_recovery();self.assertEqual(result.returncode,0,result.stdout)
        for key,row in self.rows.items():
            self.assertEqual((self.root/row['path'].lstrip('/')).read_bytes(),(self.base/'backup'/key).read_bytes())
            self.assertEqual((self.root/row['path'].lstrip('/')).stat().st_mode&0o777,row['mode'])
        for name in installer.NEW:
            self.assertFalse((self.root/'Library/Extensions'/(name+'.kext')).exists())
            self.assertTrue((self.base/('retired-'+name+'.kext')/'native').exists())
    def assert_refused_without_writes(self):
        result=self.run_recovery();self.assertNotEqual(result.returncode,0)
        for row in self.rows.values():self.assertFalse((self.root/row['path'].lstrip('/')).exists())
        self.assertTrue((self.root/'Library/Extensions/NVDCore.kext/native').exists())
    def test_both_backup_copies_corrupted_identically(self):
        for side in ('backup','backup-mirror'):(self.base/side/'file-10').write_bytes(b'corrupt')
        self.assert_refused_without_writes()
    def test_duplicate_restore_path_refused(self):
        self.rows['file-10']=dict(self.rows['file-09'])
        for side in ('backup','backup-mirror'):
            shutil.copyfile(self.base/side/'file-09',self.base/side/'file-10')
            (self.base/side/'restore.list').write_text(installer.manifest(self.rows))
        self.assert_refused_without_writes()
    def test_destination_parent_symlink_refused(self):
        outside=self.root/'outside';outside.mkdir()
        path=self.root/'Library/KernelCollections';path.symlink_to(outside,target_is_directory=True)
        self.assert_refused_without_writes();self.assertEqual(list(outside.iterdir()),[])
    def test_backup_directory_symlink_refused(self):
        path=self.base/'backup';path.rename(self.base/'real-backup');path.symlink_to(self.base/'real-backup',target_is_directory=True)
        self.assert_refused_without_writes()
    def test_failed_restore_keeps_native_boot_files_until_old_KC_commit(self):
        parent=self.root/'Library/Extensions/NVRM.kext/Contents';parent.mkdir(parents=True)
        parent.chmod(0o500)
        try:
            result=self.run_recovery();self.assertNotEqual(result.returncode,0)
            self.assertFalse((self.root/'Library/KernelCollections/AuxiliaryKernelExtensions.kc').exists())
            for name in installer.NEW:self.assertTrue((self.root/'Library/Extensions'/(name+'.kext')/'native').exists())
        finally:parent.chmod(0o700)


if __name__=='__main__':unittest.main()
