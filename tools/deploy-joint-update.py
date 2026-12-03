"""Explicit paired installation over a verified native baseline and EFI bundle.

Never hot-loads, unloads, edits OpenCore configuration or reboots. Both filesystem
domains have two verified backups before the native installer can change files.
"""
import argparse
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
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
BASE = Path('/Library/NullMoth/native-output-trial')
KC = Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc')
NV_FILES = {'Library/Extensions/' + name + '.kext/' + tail for name in ('NVDCore', 'NVDisplayOnly')
            for tail in ('Contents/Info.plist', 'Contents/MacOS/' + name)} | {
                'Library/KernelCollections/AuxiliaryKernelExtensions.kc', 'Library/NullMoth/native-output-trial/state.json'}
EFI_PREFIX = 'EFI/OC/Kexts/NootedRed.kext/'
EFI_FILES = {EFI_PREFIX + tail for tail in ('Contents/Info.plist', 'Contents/MacOS/NootedRed')}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    atomic(path, (json.dumps(value, indent=2) + '\n').encode(), 0o600)


def regular(path):
    assert path.is_file() and not path.is_symlink(), str(path)
    for parent in path.parents:
        assert not parent.is_symlink(), str(parent)


def atomic(path, data, mode):
    assert not path.is_symlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.nvd-joint-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.chmod(name, mode); os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run(args):
    result = subprocess.run(list(map(str, args)), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
    if result.returncode:
        raise RuntimeError(result.stdout[-6000:])
    return result.stdout


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def disk_info(device):
    return plistlib.loads(subprocess.check_output(['/usr/sbin/diskutil', 'info', '-plist', device]))


def locate_disk(partition_uuid):
    listing = plistlib.loads(subprocess.check_output(['/usr/sbin/diskutil', 'list', '-plist']))
    matches = []
    for disk in listing['AllDisksAndPartitions']:
        for part in disk.get('Partitions', []):
            if part.get('Content') == 'EFI':
                info = disk_info(part['DeviceIdentifier'])
                if info.get('DiskUUID') == partition_uuid:
                    matches.append(info)
    assert len(matches) == 1, 'EFI partition identity is not unique'
    return matches[0]


def mounted(record, writable=False):
    info = locate_disk(record['partitionUuid']); device = info['DeviceIdentifier']
    assert not info.get('MountPoint'), 'Unmount the inspected EFI before paired deployment'
    run(['/usr/sbin/diskutil', 'mount', *([] if writable else ['readOnly']), device])
    try:
        mount = Path(disk_info(device)['MountPoint'])
        assert sha(mount / 'EFI/OC/config.plist') == record['configSha256'], 'OpenCore configuration changed'
    except BaseException:
        run(['/usr/sbin/diskutil', 'unmount', device])
        raise
    return device, mount


def bundle_files(folder):
    assert folder.is_dir() and not folder.is_symlink()
    result = {}
    for path in folder.rglob('*'):
        assert not path.is_symlink()
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = sha(path)
    return result


def recovery_script():
    # Lists are root-sealed at install time; the script still validates all paths,
    # counts, mirrors, digests and destination parents before writing anything.
    return r'''#!/bin/sh
set -eu
volume='';efi='';check=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --volume) volume=$2;shift 2;;
    --efi) efi=$2;shift 2;;
    --check) check=1;shift;;
    *) exit 2;;
  esac
done
[ -d "$volume" ] && [ -d "$efi" ] || exit 2
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
for side in backup backup-mirror;do
  [ -d "$base/$side" ] && [ ! -L "$base/$side" ] || exit 3
done
cmp -s "$base/backup/restore.list" "$base/backup-mirror/restore.list" || exit 3
cfg=$(/usr/bin/openssl dgst -sha256 "$efi/EFI/OC/config.plist" | awk '{print $NF}')
[ "$cfg" = "$(cat "$base/config.sha256")" ] || exit 3
tab=$(printf '\t');count=0
while IFS="$tab" read -r key domain path mode digest;do
  case "$key" in file-[0-9][0-9]) ;; *) exit 3;;esac
  case "$domain:$path" in
    nv:Library/Extensions/NVDCore.kext/Contents/Info.plist|nv:Library/Extensions/NVDCore.kext/Contents/MacOS/NVDCore|\
    nv:Library/Extensions/NVDisplayOnly.kext/Contents/Info.plist|nv:Library/Extensions/NVDisplayOnly.kext/Contents/MacOS/NVDisplayOnly|\
    nv:Library/KernelCollections/AuxiliaryKernelExtensions.kc|nv:Library/NullMoth/native-output-trial/state.json) target="$volume/$path";;
    efi:EFI/OC/Kexts/NootedRed.kext/Contents/Info.plist|efi:EFI/OC/Kexts/NootedRed.kext/Contents/MacOS/NootedRed) target="$efi/$path";;
    *) exit 3;;
  esac
  case "$mode" in 600|644|700|744|755|777) ;; *) exit 3;;esac
  case "$digest" in *[!a-f0-9]*) exit 3;;esac
  [ "${#digest}" -eq 64 ] || exit 3
  for side in backup backup-mirror;do
    [ -f "$base/$side/$key" ] && [ ! -L "$base/$side/$key" ] || exit 3
  done
  cmp -s "$base/backup/$key" "$base/backup-mirror/$key" || exit 3
  actual=$(/usr/bin/openssl dgst -sha256 "$base/backup/$key" | awk '{print $NF}')
  [ "$actual" = "$digest" ] || exit 3
  [ ! -L "$target" ] || exit 3
  parent=$(dirname "$target")
  while :;do
    [ ! -L "$parent" ] && { [ ! -e "$parent" ] || [ -d "$parent" ]; } || exit 3
    [ "$parent" = / ] && break
    parent=$(dirname "$parent")
  done
  count=$((count+1))
done < "$base/backup/restore.list"
[ "$count" -eq 8 ] || exit 3
[ "$(cut -f1 "$base/backup/restore.list" | sort -u | wc -l | tr -d ' ')" -eq 8 ] || exit 3
[ "$(cut -f2,3 "$base/backup/restore.list" | sort -u | wc -l | tr -d ' ')" -eq 8 ] || exit 3
echo 'PASS: both paired baseline backups, all eight targets and OpenCore config checked.'
[ "$check" -eq 1 ] && exit 0
# EFI and driver files first, then the matching native KC and state. No hot load.
for pass in files kc state;do
  while IFS="$tab" read -r key domain path mode digest;do
    phase=files
    case "$path" in Library/KernelCollections/*) phase=kc;;Library/NullMoth/*) phase=state;;esac
    [ "$phase" = "$pass" ] || continue
    if [ "$domain" = efi ];then target="$efi/$path";else target="$volume/$path";fi
    temp="$target.nvd-joint-restore"
    [ ! -e "$temp" ] && [ ! -L "$temp" ] || exit 3
    cp -p "$base/backup/$key" "$temp";chmod "$mode" "$temp"
    cmp -s "$base/backup/$key" "$temp" || exit 3
    /bin/sync;mv -f "$temp" "$target"
  done < "$base/backup/restore.list"
  /bin/sync
done
echo 'Paired baseline restored. Save work and restart manually.'
'''


def verify_backups(folder, record):
    assert {r['relative'] for r in record if r['domain'] == 'nv'} == NV_FILES
    assert {r['relative'] for r in record if r['domain'] == 'efi'} == EFI_FILES
    assert len(record) == 8 and len({r['key'] for r in record}) == 8
    for row in record:
        assert re.fullmatch(r'file-\d{2}', row['key'])
        for side in ('backup', 'backup-mirror'):
            path = folder / side / row['key']; regular(path)
            assert sha(path) == row['sha256']


def offline_amd(build, mount, folder):
    preflight = load(ROOT / 'tools/preflight-native.py', 'joint_preflight')
    before = preflight.entries(KC)
    assert 'org.ChefKiss.NootedRed' not in before and 'as.vit9696.Lilu' not in before, 'Unexpected duplicate injected bundles in current AuxKC'
    work = folder / 'offline'; work.mkdir()
    expected = dict(before)
    for source in (build / 'nootedred/NootedRed.kext', mount / 'EFI/OC/Kexts/Lilu.kext'):
        target = work / source.name; shutil.copytree(source, target)
        for path in (target, *target.rglob('*')):
            assert not path.is_symlink(); os.chown(path, 0, 0)
            path.chmod(0o755 if path.is_dir() or path.parent.name == 'MacOS' else 0o644)
        info = plistlib.loads((target / 'Contents/Info.plist').read_bytes())
        uuid = re.search(r'UUID:\s+([A-F0-9-]+)', run(['/usr/bin/dwarfdump', '--uuid', target / 'Contents/MacOS' / info['CFBundleExecutable']]), re.I)[1].upper()
        expected[info['CFBundleIdentifier']] = dict(version=info['CFBundleVersion'], path=str(target), uuid=uuid)
        if info['CFBundleIdentifier'] == 'as.vit9696.Lilu':
            loaded = run(['/usr/bin/kmutil', 'showloaded', '--list-only'])
            assert re.search(r'as\.vit9696\.Lilu \(' + re.escape(info['CFBundleVersion']) + r'\) ' + uuid, loaded), 'EFI Lilu does not match loaded dependency'
    args = ['/usr/bin/kmutil', 'create', '--new', 'aux', '--arch', 'x86_64', '--explicit-only',
            '--boot-path', '/System/Library/KernelCollections/BootKernelExtensions.kc',
            '--system-path', '/System/Library/KernelCollections/SystemKernelExtensions.kc',
            '--auxiliary-path', work / 'test.kc', '--allow-missing-kdk', '--no-authorization']
    for row in expected.values():
        args += ['--bundle-path', row['path']]
    atomic(work / 'link.log', run(args).encode(), 0o600)
    assert preflight.entries(work / 'test.kc') == expected
    save(work / 'report.json', dict(result='passed', installsNothing=True, expected=expected))


def joint_transition(pair):
    # Only the two reviewed transitions are supported; never infer or skip a baseline.
    supported = {'0.1.11': ('0.1.10', '0.9.0'), '0.1.12': ('0.1.11', '1.0.1')}
    target = pair.get('nvidiaVersion')
    assert target in supported and pair.get('nootedredVersion') == '1.0.1', 'Unsupported paired transition'
    assert pair.get('pair') == 'joint-' + target + '-nr1.0.1', 'Paired identity differs'
    baseline, amd_baseline = supported[target]
    return target, baseline, amd_baseline


def verify_prior_joint(target, baseline, efi, bundle):
    if target == '0.1.11':
        return
    assert (target, baseline) == ('0.1.12', '0.1.11')
    prior_folder = BASE / 'joint-updates/joint-0.1.11-nr1.0.1'
    regular(prior_folder / 'state.json')
    prior = read(prior_folder / 'state.json')
    assert prior['status'] == 'installed_restart_required', 'Previous pair is not an installed baseline'
    assert joint_transition(prior['pair'])[0] == baseline
    verify_backups(prior_folder, prior['backups'])
    assert prior['efi']['partitionUuid'] == efi['partitionUuid'], 'EFI partition differs from prior paired baseline'
    assert prior['efi']['configSha256'] == efi['configSha256'], 'OpenCore configuration differs from prior baseline'
    assert prior['amdUuid'] == efi['uuid'], 'Loaded/inspected AMD UUID differs from prior pair'
    assert bundle_files(bundle) == prior['candidateAmdFiles'], 'EFI AMD files differ from prior installed pair'
    info = plistlib.loads((bundle / 'Contents/Info.plist').read_bytes())
    assert info['CFBundleVersion'] == '1.0.1' and info['JointOutputBuild'] == prior['pair']['pair']


def install(build, package, inspection):
    assert not package.exists(), 'Preserve existing paired package'
    joint = read(build / 'joint-build-state.json'); pair = joint['pair']
    target, baseline, amd_baseline = joint_transition(pair)
    assert pair == read(ROOT / 'joint-build.json')
    assert sha(ROOT / 'joint-build.json') == joint['jointManifestSha256']
    assert sha(build / 'nvidia/build-state.json') == joint['nvidiaBuildStateSha256']
    assert sha(build / 'nootedred/build-state.json') == joint['nootedredBuildStateSha256']
    amd = read(build / 'nootedred/build-state.json')
    for name, digest in amd['sourceSha256'].items():
        assert sha(ROOT / 'NootedRed' / name) == digest == sha(build / 'nootedred/source' / name)
    assert sha(ROOT / 'tools/build-nootedred.py') == amd['buildScriptSha256']
    for name, digest in amd['sha256'].items():
        regular(build / 'nootedred' / name); assert sha(build / 'nootedred' / name) == digest
    receipt = read(inspection); matches = [r for r in receipt['candidates'] if r.get('matchesLoaded') and r.get('entryEnabled')]
    assert len(matches) == 1 and matches[0]['bundlePath'] == 'NootedRed.kext'
    efi = matches[0]
    folder = BASE / 'joint-updates' / pair['pair']; assert not folder.exists()
    folder.mkdir(parents=True, mode=0o700)
    atomic(folder / 'joint-update.py', Path(__file__).read_bytes(), 0o700)
    device, mount = mounted(efi, writable=True)
    record = []; native_done = False; efi_changed = False
    try:
        bundle = mount / 'EFI/OC/Kexts/NootedRed.kext'
        assert sha(bundle / 'Contents/MacOS/NootedRed') == efi['binarySha256']
        assert {EFI_PREFIX + p for p in bundle_files(bundle)} == EFI_FILES, 'Review unexpected old EFI bundle contents'
        assert {EFI_PREFIX + p for p in bundle_files(build / 'nootedred/NootedRed.kext')} == EFI_FILES
        staged_amd = folder / 'candidate/nootedred/NootedRed.kext'
        shutil.copytree(build / 'nootedred/NootedRed.kext', staged_amd)
        expected_amd = {str(Path(name).relative_to('NootedRed.kext')): digest for name, digest in amd['sha256'].items()}
        assert bundle_files(staged_amd) == expected_amd, 'AMD candidate changed while staging'
        loaded = run(['/usr/bin/kmutil', 'showloaded', '--list-only'])
        assert efi['version'] == amd_baseline
        assert re.search(r'org\.ChefKiss\.NootedRed \(' + re.escape(amd_baseline) + r'\) ' + re.escape(efi['uuid']), loaded), 'Loaded AMD baseline differs'
        verify_prior_joint(target, baseline, efi, bundle)
        prior = read(BASE / 'updates' / baseline / 'post-install-verification.json')
        assert prior['result'] == 'passed' and prior['diskVersion'] == baseline and sha(KC) == prior['kcSha256']
        for ident in ('local.nvdisplay.core', 'local.nvdisplay.output'):
            expected = prior['expected'][ident]
            assert expected['version'] == baseline
            assert re.search(re.escape(ident) + r' \(' + re.escape(baseline) + r'\) ' + re.escape(expected['uuid']), loaded), 'Restart into the verified native baseline first'
        for domain, names, base in [('nv', sorted(NV_FILES), Path('/')), ('efi', sorted(EFI_FILES), mount)]:
            for relative in names:
                path = base / relative; regular(path)
                row = dict(key='file-%02d' % len(record), domain=domain, relative=relative,
                           mode=stat.S_IMODE(path.stat().st_mode), sha256=sha(path))
                for side in ('backup', 'backup-mirror'):
                    atomic(folder / side / row['key'], path.read_bytes(), 0o600)
                record.append(row)
        verify_backups(folder, record)
        listing = ''.join('{key}\t{domain}\t{relative}\t{mode:o}\t{sha256}\n'.format(**r) for r in record)
        for side in ('backup', 'backup-mirror'):
            atomic(folder / side / 'restore.list', listing.encode(), 0o600)
        atomic(folder / 'config.sha256', (efi['configSha256'] + '\n').encode(), 0o600)
        atomic(folder / 'recover-joint.sh', recovery_script().encode(), 0o700)
        save(folder / 'backup-record.json', record)
        state = dict(status='backups_verified', pair=pair, baselineVersion=baseline, efi=efi, backups=record,
                     candidateAmdFiles=expected_amd, amdUuid=amd['uuid'])
        save(folder / 'state.json', state)
        run(['/bin/sh', folder / 'recover-joint.sh', '--volume', '/', '--efi', mount, '--check'])
        offline_amd(folder / 'candidate', mount, folder)
        # The child may commit files and then fail its final verification. Treat
        # entry into that phase as potentially mutating, not only a zero exit.
        native_done = True
        output = run(['/usr/bin/python3', '-B', ROOT / 'tools/deploy-native-update.py', '--target-version', target,
                      '--baseline-version', baseline, '--build', build / 'nvidia', '--package', package / 'native'])
        atomic(folder / 'native-install.log', output.encode(), 0o600)
        efi_changed = True
        for relative in sorted(state['candidateAmdFiles'], key=lambda p: p.endswith('Info.plist')):
            source = staged_amd / relative
            atomic(bundle / relative, source.read_bytes(), 0o755 if relative.startswith('Contents/MacOS/') else 0o644)
        run(['/bin/sync'])
        assert bundle_files(bundle) == state['candidateAmdFiles']
        assert sha(mount / 'EFI/OC/config.plist') == efi['configSha256']
        verify_backups(folder, record)
        state.update(status='installed_restart_required', hardwareVerified=False, noHotLoadOrRebootPerformed=True,
                     nativeReport=read(BASE / 'updates' / target / 'post-install-verification.json'))
        assert state['nativeReport']['result'] == 'passed'
        save(folder / 'state.json', state)
        package.mkdir(parents=True, exist_ok=True)
        # These scripts address the root-sealed installer, never the user-writable checkout.
        for name, action in [('2-Capture-Joint-60s.command', 'capture'), ('4-Restore-Joint-Baseline.command', 'restore')]:
            command = '#!/bin/sh\nsudo /usr/bin/python3 -B "' + str(folder / 'joint-update.py') + '" --' + action + ' --state "' + str(folder / 'state.json') + '"\ns=$?\necho "Exit status: $s"\nread -r _\nexit "$s"\n'
            atomic(package / name, command.encode(), 0o755)
        print('PASS: paired EFI NootedRed and native modules installed; config unchanged; both backup domains verified. Restart manually.')
        print(folder / 'state.json')
    except BaseException:
        if native_done or efi_changed:
            run(['/bin/sh', folder / 'recover-joint.sh', '--volume', '/', '--efi', mount])
            save(folder / 'failure.json', dict(status='failed_paired_baseline_restored'))
        raise
    finally:
        run(['/usr/sbin/diskutil', 'unmount', device])


def operate(state_path, action):
    regular(state_path); folder = state_path.parent
    state = read(state_path); target, _, _ = joint_transition(state['pair']); verify_backups(folder, state['backups'])
    device, mount = mounted(state['efi'], writable=action == 'restore')
    try:
        if action == 'restore':
            print(run(['/bin/sh', folder / 'recover-joint.sh', '--volume', '/', '--efi', mount]))
            state['status'] = 'paired_baseline_restored_restart_required'; save(state_path, state)
        else:
            assert state['status'] == 'installed_restart_required'
            assert bundle_files(mount / 'EFI/OC/Kexts/NootedRed.kext') == state['candidateAmdFiles']
            loaded = run(['/usr/bin/kmutil', 'showloaded', '--list-only'])
            assert re.search(r'org\.ChefKiss\.NootedRed \(' + re.escape(state['pair']['nootedredVersion']) + r'\) ' + state['amdUuid'], loaded), 'Restart into the matched AMD build first'
            subprocess.run(['/usr/bin/python3', '-B', BASE / 'updates' / target / 'staged/update-native.py', '--capture'], check=True)
    finally:
        run(['/usr/sbin/diskutil', 'unmount', device])


if __name__ == '__main__':
    assert os.geteuid() == 0, 'Use local administrator authentication'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path); parser.add_argument('--package', type=Path)
    parser.add_argument('--efi-inspection', type=Path); parser.add_argument('--state', type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--install', action='store_true'); group.add_argument('--capture', action='store_true'); group.add_argument('--restore', action='store_true')
    args = parser.parse_args()
    if args.install:
        assert args.build and args.package and args.efi_inspection
        install(args.build.resolve(), args.package.resolve(), args.efi_inspection.resolve())
    else:
        assert args.state
        operate(args.state.resolve(), 'capture' if args.capture else 'restore')
