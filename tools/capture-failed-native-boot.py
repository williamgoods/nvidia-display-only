"""Save scoped historical display logs and read-only current-state diagnostics.

Never loads/unloads a driver, changes a setting, or starts a frame producer.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    assert os.geteuid() == 0, 'Use local administrator authentication'
    out = args.out.absolute()
    assert not out.exists() and not out.is_symlink(), 'Keep existing evidence intact'
    assert all(not parent.is_symlink() for parent in out.parents)
    out.mkdir(mode=0o755)
    common = ['/usr/bin/log', 'show', '--style', 'compact', '--info', '--debug',
              '--start', args.start, '--end', args.end, '--predicate']
    commands = {
        'native-kernel.log': common + [
            '(process == "kernel") AND (senderImagePath CONTAINS[c] "NVDCore" OR '
            'senderImagePath CONTAINS[c] "NVDisplayOnly" OR '
            'eventMessage CONTAINS[c] "NVDisplayOnly" OR eventMessage CONTAINS[c] "NVDCore")'],
        'display.log': common + [
            'process == "WindowServer" OR subsystem CONTAINS[c] "CoreDisplay" OR '
            'subsystem CONTAINS[c] "GPUWrangler" OR '
            '(process == "kernel" AND (senderImagePath CONTAINS[c] "IOAccelerator" OR '
            'senderImagePath CONTAINS[c] "IOGraphics" OR '
            'senderImagePath CONTAINS[c] "NVDisplayOnly"))'],
        'current-loaded-kexts.txt': ['/usr/bin/kmutil', 'showloaded', '--list-only'],
        'current-boottime.txt': ['/usr/sbin/sysctl', 'kern.boottime'],
        'current-native-framebuffer.txt': ['/usr/sbin/ioreg', '-r', '-c', 'NvdFramebuffer', '-l'],
        'current-native-bridge.txt': ['/usr/sbin/ioreg', '-r', '-c', 'NvdBridge', '-l'],
    }
    report = dict(start=args.start, end=args.end, output=str(out),
                  currentSnapshotsAreNotFailedBootSnapshots=True,
                  changedSystemSettings=False, commands={})
    for name, command in commands.items():
        result = subprocess.run(command, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=300)
        path = out / name
        with path.open('x') as stream:
            stream.write(result.stdout)
        path.chmod(0o644)
        report['commands'][name] = dict(args=command, returncode=result.returncode,
                                       sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    state = Path('/Library/NullMoth/native-output-trial/state.json')
    report['installedStateAtCapture'] = json.loads(state.read_text())
    with (out / 'capture-report.json').open('x') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
    (out / 'capture-report.json').chmod(0o644)
    print(str(out))
    for name, row in report['commands'].items():
        print(name + ': exit ' + str(row['returncode']))
    if any(row['returncode'] for row in report['commands'].values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
