"""Root-only scratch KC link. Writes only a new temporary directory; never installs.

The resulting KC deliberately excludes the four old NVIDIA frontends. Other
auxiliary entries are preserved and checked by exact path/version/UUID equality.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile

OLD = {'com.nullmoth.NVRM', 'com.nullmoth.NVRMFB', 'com.nullmoth.NVAccel', 'com.nullmoth.NVRMAGDC'}
CURRENT = Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc')


class ToolFailure(RuntimeError):
    def __init__(self, output):
        self.output=output
        symbols=sorted(set(re.findall(r"Failed to bind '([^']+)'",output)))
        message=('Unresolved KC imports: '+', '.join(symbols)) if symbols else output[:4000]
        super().__init__(message)


def run(args):
    result = subprocess.run(list(map(str, args)), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    if result.returncode:
        raise ToolFailure(result.stdout)
    return result.stdout


def entries(path):
    result = {}
    for line in run(['/usr/bin/kmutil', 'inspect', '-a', 'x86_64', '-A', path, '--show-kext-uuids']).splitlines():
        cols = line.split('\t')
        if len(cols) == 4 and re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_.-]+', cols[0]):
            assert cols[0] not in result, 'Duplicate bundle ID'
            result[cols[0]] = dict(version=cols[1], path=cols[2], uuid=cols[3].strip('()').upper())
    assert result, 'No KC entries inspected'
    return result


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(build, replace_native=False):
    assert os.geteuid() == 0, 'A non-root kmutil link can falsely succeed while omitting modules'
    state = json.loads((build / 'build-state.json').read_text())
    assert state['nativeCopyEngine'] and state['removedApplicationRMClients']
    work = Path(tempfile.mkdtemp(prefix='nvdisplay-kc-', dir='/private/tmp'))
    report = dict(build=str(build), work=str(work), installsNothing=True, result='checking')
    try:
        before = entries(CURRENT)
        native={'local.nvdisplay.core','local.nvdisplay.output'}
        if replace_native:assert native.issubset(before),'No complete native installation to replace'
        expected = {key: row for key, row in before.items() if key not in OLD and (not replace_native or key not in native)}
        for name in ('NVDCore', 'NVDisplayOnly'):
            source = build / (name + '.kext')
            for path in [source, *source.rglob('*')]:
                assert not path.is_symlink(), 'Symlink in candidate bundle'
                if path.is_file():
                    assert path.relative_to(build).as_posix() in state['sha256'], 'Unpinned candidate file'
                    assert sha(path) == state['sha256'][path.relative_to(build).as_posix()], 'Candidate changed'
            staged = work / source.name
            shutil.copytree(source, staged)
            for path in [staged, *staged.rglob('*')]:
                os.chown(path, 0, 0);path.chmod(0o755 if path.is_dir() or path.name == name else 0o644)
                if path.is_file():
                    assert sha(path) == state['sha256'][path.relative_to(work).as_posix()]
            info = plistlib.loads((staged / 'Contents/Info.plist').read_bytes())
            uuid = re.search(r'UUID:\s+([A-F0-9-]+)', run(['/usr/bin/dwarfdump', '--uuid', staged / 'Contents/MacOS' / name]), re.I)
            assert uuid, 'No Mach-O UUID'
            bundle = info['CFBundleIdentifier']
            assert replace_native or bundle not in before, 'Native bundle already installed; use --replace-native for scratch upgrade validation'
            expected[bundle] = dict(version=info['CFBundleVersion'], path=str(staged), uuid=uuid[1].upper())
        args = ['/usr/bin/kmutil', 'create', '--new', 'aux', '--arch', 'x86_64', '--explicit-only',
            '--boot-path', '/System/Library/KernelCollections/BootKernelExtensions.kc',
            '--system-path', '/System/Library/KernelCollections/SystemKernelExtensions.kc',
            '--auxiliary-path', work / 'test.kc', '--allow-missing-kdk', '--no-authorization']
        for row in expected.values():
            args += ['--bundle-path', row['path']]
        output = run(args);(work / 'link.log').write_text(output)
        actual = entries(work / 'test.kc')
        assert actual == expected, 'KC differs from exact expected dependencies/versions/paths/UUIDs: ' + repr(actual)
        report.update(result='passed', expected=expected, actual=actual, kcSha256=sha(work / 'test.kc'),
            limitation='Offline dependency resolution only. No driver was loaded and no display operation was tested.')
    except BaseException as error:
        if isinstance(error,ToolFailure):(work/'link.log').write_text(error.output)
        report.update(result='failed', error=str(error))
        raise
    finally:
        (work / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report, indent=2), flush=True)
        print(str(work / 'report.json'), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path)
    parser.add_argument('--replace-native',action='store_true',help='Replace existing native entries in the scratch KC only')
    args=parser.parse_args();check(args.build.resolve(),args.replace_native)
