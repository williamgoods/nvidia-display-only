"""Run an explicit supported preflight/update, independently checking disk state.

This is a local installation entry point. It never loads drivers or reboots.
Existing update attempts are left intact for inspection, not retried or deleted.
"""
import hashlib
import argparse
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / 'out/native-rewrite-14-wsaa'
PACKAGE = ROOT / 'out/native-update-0.1.2'
BASE = Path('/Library/NullMoth/native-output-trial')
UPDATE = BASE / 'updates/0.1.2'
KC = Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc')
IDS = ('local.nvdisplay.core', 'local.nvdisplay.output')
TARGET_VERSION = '0.1.2'
BASELINE_VERSION = '0.1.1'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(args, log):
    log.write('RUN: ' + repr(list(map(str, args))) + '\n')
    log.flush()
    result = subprocess.run(list(map(str, args)), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=1200)
    log.write(result.stdout)
    log.flush()
    result.check_returncode()
    return result.stdout


def main():
    assert os.geteuid() == 0, 'Use local administrator authentication'
    contract_helper=load(ROOT/'tools/update-native.py','deployment_contract')
    contract_helper.contract_versions(dict(targetVersion=TARGET_VERSION,baselineVersion=BASELINE_VERSION))
    for path in (PACKAGE, UPDATE, BUILD / 'root-preflight.log', BUILD / ('deploy-'+TARGET_VERSION+'.log')):
        assert not path.exists() and not path.is_symlink(), 'Inspect existing attempt: ' + str(path)
    if BASELINE_VERSION in ('0.1.2','0.1.3','0.1.4','0.1.5','0.1.6','0.1.7','0.1.8','0.1.9','0.1.10','0.1.11'):
        prior=BASE/'updates'/BASELINE_VERSION
        prior_updater=load(prior/'staged/update-native.py','prior_native_update')
        prior_updater.package(prior/'staged')
        prior_updater.verify_copies(read(prior/'backup/record.json'))
        prior_report=read(prior/'post-install-verification.json')
        assert prior_report['result']=='passed' and prior_report['diskVersion']==BASELINE_VERSION
        assert sha(KC)==prior_report['kcSha256'],'Formal baseline KC changed since verification'
    build = read(BUILD / 'build-state.json')
    for parent, field in ((ROOT, 'sourceSha256'), (BUILD / 'source', 'sourceSha256'), (BUILD, 'sha256')):
        for name, digest in build[field].items():
            relative = Path(name)
            assert not relative.is_absolute() and '..' not in relative.parts
            path = parent / relative
            assert path.is_file() and not path.is_symlink()
            assert all(not ancestor.is_symlink() for ancestor in path.parents)
            assert sha(path) == digest, 'Changed build input/output: ' + name
    with (BUILD / ('deploy-'+TARGET_VERSION+'.log')).open('x') as log:
        proof = run(['/usr/bin/python3', ROOT / 'tools/preflight-native.py',
                     BUILD, '--replace-native'], log)
        with (BUILD / 'root-preflight.log').open('x') as output:
            output.write(proof)
        run(['/usr/bin/python3', ROOT / 'tools/package-native-update.py', BUILD, PACKAGE,
             '--target-version',TARGET_VERSION,'--baseline-version',BASELINE_VERSION], log)
        run(['/usr/bin/python3', PACKAGE / 'update-native.py', '--check'], log)
        run(['/usr/bin/python3', PACKAGE / 'update-native.py', '--install'], log)

        staged = UPDATE / 'staged'
        updater = load(staged / 'update-native.py', 'installed_native_update')
        preflight = load(staged / 'preflight-native.py', 'installed_native_preflight')
        legacy = load(BASE / 'staged/install-native.py', 'original_native_installer')
        updater.package(staged)
        state = read(BASE / 'state.json')
        update_state = read(UPDATE / 'update-state.json')
        assert update_state['status'] == 'installed_restart_required'
        assert update_state['version']==TARGET_VERSION and update_state['baselineVersion']==BASELINE_VERSION
        assert state['lastNativeUpdate'] == str(UPDATE) and not state['hardwareVerified']
        expected = state['loadedAfterRestart']
        assert preflight.entries(KC) == expected == update_state['expected']
        assert sha(KC) == sha(UPDATE / 'next.kc')
        for name, digest in state['candidateFiles'].items():
            path = Path(name)
            updater.regular(path)
            relative = path.relative_to('/Library/Extensions').as_posix()
            assert sha(path) == digest == build['sha256'][relative]
        for name, bundle in zip(('NVDCore', 'NVDisplayOnly'), IDS):
            folder = Path('/Library/Extensions') / (name + '.kext')
            info = plistlib.loads((folder / 'Contents/Info.plist').read_bytes())
            uuid_text = preflight.run(['/usr/bin/dwarfdump', '--uuid', folder / 'Contents/MacOS' / name])
            uuid = re.search(r'UUID:\s+([A-F0-9-]+)', uuid_text, re.I)[1].upper()
            assert info['CFBundleIdentifier'] == bundle and info['CFBundleVersion'] == TARGET_VERSION
            assert expected[bundle] == dict(version=TARGET_VERSION, path=str(folder), uuid=uuid)
        backup_record=read(UPDATE / 'backup/record.json')
        assert backup_record==read(staged/'baseline-current.json'),'Immediate backup pins differ from sealed baseline'
        updater.verify_copies(backup_record)
        for name in ('NVDCore','NVDisplayOnly'):
            key=backup_record[str(Path('/Library/Extensions')/(name+'.kext')/'Contents/Info.plist')]['key']
            for side in ('backup','backup-mirror'):
                assert plistlib.loads((UPDATE/side/key).read_bytes())['CFBundleVersion']==BASELINE_VERSION
        legacy.backups()
        run(['/bin/sh', BASE / 'recover.sh', '--volume', '/', '--check'], log)
        loaded = run(['/usr/bin/kmutil', 'showloaded', '--list-only'], log)
        report = dict(result='passed', diskVersion=TARGET_VERSION, baselineVersion=BASELINE_VERSION,hardwareVerified=False,
                      expected=expected, kcSha256=sha(KC),
                      immediateBackupCopiesVerified=2, workingBackupCopiesVerified=2,
                      nativeLoadedNow=any(bundle in loaded for bundle in IDS),
                      currentLoadedNativeLines=[line for line in loaded.splitlines()
                                               if any(bundle in line for bundle in IDS)],
                      noHotLoadOrRebootPerformed=True)
        legacy.save(UPDATE / 'post-install-verification.json', report)
        log.write(json.dumps(report, indent=2) + '\n')
        log.flush()
    print('PASS: '+TARGET_VERSION+' disk files, exact KC entries, both backup pairs and Recovery checked.')
    print('No hot load or reboot performed. Hardware output remains unverified.')
    print(str(UPDATE / 'post-install-verification.json'))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target-version',default='0.1.2');parser.add_argument('--baseline-version',default='0.1.1')
    parser.add_argument('--build',type=Path,default=BUILD);parser.add_argument('--package',type=Path,default=PACKAGE)
    args=parser.parse_args()
    TARGET_VERSION=args.target_version;BASELINE_VERSION=args.baseline_version
    BUILD=args.build.resolve();PACKAGE=args.package.resolve();UPDATE=BASE/'updates'/TARGET_VERSION
    main()
