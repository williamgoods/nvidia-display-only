"""Temporary diagnostic upgrade with an independent immediate-baseline backup.

--check is read only. Other actions require a local sudo authentication.
Never unloads a kext or reboots the computer.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
TRIAL = Path('/Library/NullMoth/display-only-trial')
RELAY = Path('/Library/NullMoth/amd-relay')
LABEL = 'com.nullmoth.amd-display-relay'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path = Path(path)
    pending = path.with_suffix('.pending')
    with pending.open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
    pending.replace(path)


def run(args):
    return subprocess.check_output(list(map(str, args)), text=True, timeout=300)


def regular(path):
    path = Path(path)
    assert path.is_file() and not path.is_symlink(), 'Not a regular file: ' + str(path)
    for parent in path.parents:
        assert not parent.is_symlink(), 'Symlink parent: ' + str(parent)


def verify_package(folder):
    pins = read(folder / 'trial-package.json')
    for name, digest in pins.items():
        assert not Path(name).is_absolute() and '..' not in Path(name).parts
        regular(folder / name)
        assert sha(folder / name) == digest, 'Package changed: ' + name
    manifest = read(folder / 'manifest.json')
    assert manifest['variant'] == 'diagnostic_transition_existing_backend' and manifest['nativeCEBackend'] is False
    assert manifest['built']['NVAccel']['version'] == '3.1.907'
    return manifest


def verify_baseline(folder):
    baseline = read(folder / 'baseline.json')
    assert not baseline.get('fixtureOnly'), 'The public baseline is a test fixture, not an installation baseline'
    assert read(RELAY / 'installed.json')['revision'] == baseline['revision'], 'Installed revision changed'
    for row in baseline['targets'].values():
        regular(row['path'])
        assert sha(row['path']) == row['sha256'], 'Baseline changed: ' + row['path']
    state = read(RELAY / 'installed.json')
    for path, digest in state['files'].items():
        regular(path)
        assert sha(path) == digest, 'Installed pin differs: ' + path
    for path, digest in verify_package(folder)['requiredUpstream'].items():
        assert sha(path) == digest, 'Upstream pin differs: ' + path
    return baseline


def verify_backup(base):
    record = read(base / 'backup/record.json')
    for key, row in record.items():
        assert key and '/' not in key and key not in ('.', '..')
        for copy in ('backup', 'backup-mirror'):
            regular(base / copy / key)
            assert sha(base / copy / key) == row['sha256'], 'Backup damaged: ' + key
    expected = ''.join(key + '\t' + row['path'] + '\t' + format(row['mode'], 'o') + '\n' for key, row in record.items())
    assert (base / 'backup/restore.list').read_text() == expected, 'Restore list changed'
    assert (base / 'backup-mirror/restore.list').read_text() == expected, 'Mirror restore list changed'
    return record


def restore_files(record, base):
    # Validation of ALL files must precede the first write.
    assert record == verify_backup(base)
    for key, row in record.items():
        target = Path(row['path']); regular(target)
        pending = target.with_name('.' + target.name + '.nvd-trial-restore')
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, row['mode'])
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write((base / 'backup' / key).read_bytes()); stream.flush(); os.fsync(stream.fileno())
                os.fchown(stream.fileno(), 0, 0); os.fchmod(stream.fileno(), row['mode'])
            assert sha(pending) == row['sha256']
            pending.replace(target)
        finally:
            if pending.exists(): pending.unlink()


def install():
    manifest = verify_package(HERE)
    baseline = verify_baseline(HERE)
    assert not TRIAL.exists(), 'A trial already exists; inspect it before another upgrade: ' + str(TRIAL)
    assert int(run(['/usr/sbin/sysctl', '-n', 'debug.nvaccel_relay_mode'])) == 4
    assert int(run(['/usr/sbin/sysctl', '-n', 'debug.nvrmfb_flip_latch'])) == 2
    # Freeze the package in a root-owned directory before using any executable.
    TRIAL.mkdir(mode=0o755)
    staged = TRIAL / 'staged'
    staged.mkdir(mode=0o755)
    for name in [*read(HERE / 'trial-package.json'), 'trial-package.json']:
        source, target = HERE / name, staged / name
        regular(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(stat.S_IMODE(source.stat().st_mode))
    for path in [staged, *staged.rglob('*')]:
        assert not path.is_symlink()
        os.chown(path, 0, 0)
        path.chmod(0o755 if path.is_dir() or (path.stat().st_mode & 0o111) else 0o644)
    verify_package(staged); verify_baseline(staged)
    for name in ('backup', 'backup-mirror'): (TRIAL / name).mkdir(mode=0o700)
    record = baseline['targets']
    for key, row in record.items():
        for copy in ('backup', 'backup-mirror'):
            shutil.copyfile(row['path'], TRIAL / copy / key)
            (TRIAL / copy / key).chmod(row['mode'])
    save(TRIAL / 'backup/record.json', record)
    (TRIAL / 'backup/restore.list').write_text(''.join(
        key + '\t' + row['path'] + '\t' + format(row['mode'], 'o') + '\n' for key, row in record.items()))
    shutil.copyfile(TRIAL / 'backup/restore.list', TRIAL / 'backup-mirror/restore.list')
    shutil.copyfile(staged / 'recover-trial.sh', TRIAL / 'recover.sh'); (TRIAL / 'recover.sh').chmod(0o755)
    verify_backup(TRIAL)
    print(run(['/bin/sh', TRIAL / 'recover.sh', '--volume', '/', '--check']), flush=True)
    trial = dict(status='backup_ready', baseline=baseline['revision'], candidate=manifest['revision'],
                 bootSession=run(['/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid']).strip(),
                 expectedLoaded={b: dict(version=manifest['built'][n]['version'], uuid=manifest['built'][n]['uuid'])
                     for n, b in [('NVAccel', 'com.nullmoth.NVAccel'), ('NVRMFB', 'com.nullmoth.NVRMFB')]})
    save(TRIAL / 'trial-state.json', trial)
    try:
        # Existing installer performs root offline linking and exact KC-entry validation.
        subprocess.run(['/usr/bin/python3', str(staged / 'install.py'), '--update'], check=True)
    except BaseException:
        restore_files(record, TRIAL)
        trial['status'] = 'install_failed_baseline_restored'; save(TRIAL / 'trial-state.json', trial)
        raise
    trial.update(status='installed_restart_required', candidateFiles={row['path']: sha(row['path']) for row in record.values()})
    save(TRIAL / 'trial-state.json', trial)
    print('\n临时诊断版已写入磁盘，正在运行的仍是旧版。请保存工作后手动重启。')
    print('回退到本次试验前版本：sudo /usr/bin/python3 ' + str(staged / 'install-trial.py') + ' --rollback')
    print('无法进入桌面时，在恢复模式的数据卷中运行：')
    print('sh "/Volumes/<数据卷>/Library/NullMoth/display-only-trial/recover.sh" --volume "/Volumes/<数据卷>"')


def manager_module():
    spec = importlib.util.spec_from_file_location('relay_manager', RELAY / 'manage-display-relay.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def candidate():
    assert HERE == TRIAL / 'staged', 'Use the root-owned staged copy for capture or rollback'
    verify_package(HERE)
    trial = read(TRIAL / 'trial-state.json')
    assert trial['status'] == 'installed_restart_required', 'Trial is not installed: ' + trial['status']
    for path, digest in trial['candidateFiles'].items():
        regular(path)
        assert sha(path) == digest, 'Trial file changed independently: ' + path
    return trial


def rollback():
    candidate()
    record = verify_backup(TRIAL)
    manager = manager_module()
    manager.stop(manager.installed())  # Waits for actual mode 0 and service disappearance.
    restore_files(record, TRIAL)
    subprocess.run(['/bin/launchctl', 'enable', 'system/' + LABEL], check=True)
    trial = read(TRIAL / 'trial-state.json'); trial['status'] = 'baseline_restored_restart_required'
    save(TRIAL / 'trial-state.json', trial)
    print('已恢复试验前的驱动、内核缓存和助手。请手动重启；重启前不启动助手。')


def capture(seconds):
    trial = candidate()
    assert run(['/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid']).strip() != trial['bootSession'], 'Restart before capture'
    manager = manager_module(); state = manager.installed(); manager.check(state)
    assert state['loaded'] == trial['expectedLoaded']
    assert manager.kernel_mode() == 4, 'Expected GPU relay mode 4'
    assert int(run(['/usr/sbin/sysctl', '-n', 'debug.nvrmfb_flip_latch'])) == 2
    logs = TRIAL / 'logs'; logs.mkdir(mode=0o755, exist_ok=True)
    folder = logs / datetime.datetime.now().strftime('capture-%Y%m%d-%H%M%S')
    print('接下来请回到原 B 站页面，连续滚动并触发原来会迟钝的页面加载。', flush=True)
    result = subprocess.run([str(HERE / 'collect-log'), str(seconds), str(folder)])
    if list(folder.glob('trace-*.bin')):
        with (folder / 'events.jsonl').open('x') as output:
            subprocess.run(['/usr/bin/python3', str(HERE / 'decode-log.py'), str(folder)], stdout=output, check=True)
        with (folder / 'analysis.json').open('x') as output:
            subprocess.run(['/usr/bin/python3', str(HERE / 'analyze-log.py'), str(folder / 'events.jsonl')], stdout=output, check=True)
    # Only completed, non-executable logs are handed back to the requesting local user.
    uid = read(HERE / 'baseline.json')['testUid']
    if uid > 0:
        import pwd
        gid = pwd.getpwuid(uid).pw_gid
        for path in [*folder.iterdir(), folder]:
            assert not path.is_symlink()
            os.chown(path, uid, gid)
            path.chmod(0o700 if path.is_dir() else 0o600)
    print('日志和分析：' + str(folder))
    assert result.returncode == 0, 'Capture incomplete; inspect metadata.json and available journal parts'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check', action='store_true')
    group.add_argument('--install', action='store_true')
    group.add_argument('--rollback', action='store_true')
    group.add_argument('--capture', action='store_true')
    parser.add_argument('--seconds', type=int, default=60, choices=range(5, 121), metavar='5..120')
    args = parser.parse_args()
    if args.check:
        verify_package(HERE); baseline = verify_baseline(HERE)
        print('Read-only preflight passed: baseline ' + baseline['revision'] + '; diagnostic candidate 3.1.907.')
        return
    assert os.geteuid() == 0, 'Run using sudo in a local Terminal'
    install() if args.install else rollback() if args.rollback else capture(args.seconds)


if __name__ == '__main__': main()
