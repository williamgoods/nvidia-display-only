"""Build one source-verified AMD/NVIDIA pair. Never installs or reboots."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import shutil

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(out, ogkm, deps, firmware, reuse_native=None):
    assert not out.exists() and not out.is_symlink(), 'Preserve existing build'
    pair = json.loads((ROOT / 'joint-build.json').read_text())
    out.mkdir(parents=True)
    if reuse_native:
        state = json.loads((reuse_native / 'build-state.json').read_text())
        for parent, field in ((ROOT, 'sourceSha256'), (reuse_native / 'source', 'sourceSha256'), (reuse_native, 'sha256')):
            for name, expected in state[field].items():
                assert digest(parent / name) == expected, 'Native reuse input differs: ' + name
        assert json.loads((reuse_native / 'source/joint-build.json').read_text()) == pair
        shutil.copytree(reuse_native, out / 'nvidia')
    for name, command in [
        ('amd-host-tests', [ROOT / 'tools/verify-nootedred.py']),
        ('nootedred', [ROOT / 'tools/build-nootedred.py', '--deps', deps, '--firmware-source', firmware, '--out', out / 'nootedred']),
        *([] if reuse_native else [('nvidia', [ROOT / 'build-native.py', '--ogkm', ogkm, '--out', out / 'nvidia'])]),
    ]:
        print('BUILD', name, flush=True)
        with (out / (name + '.log')).open('w') as stream:
            subprocess.run([sys.executable, '-B', *map(str, command)], stdout=stream, stderr=subprocess.STDOUT, check=True)
    amd = json.loads((out / 'nootedred/build-state.json').read_text())
    nv = json.loads((out / 'nvidia/build-state.json').read_text())
    assert amd['version'] == pair['nootedredVersion'] and amd['pair'] == pair['pair']
    assert amd['upstreamCommit'] == pair['nootedredUpstreamCommit']
    assert not amd['installable'] and not nv['installable']
    state = dict(pair=pair, installable=False, hardwareVerified=False,
                 state='both_modules_built_offline_and_hardware_checks_pending',
                 jointManifestSha256=digest(ROOT / 'joint-build.json'),
                 nootedredBuildStateSha256=digest(out / 'nootedred/build-state.json'),
                 nvidiaBuildStateSha256=digest(out / 'nvidia/build-state.json'),
                 nootedredArtifactSha256=amd['sha256'], nvidiaArtifactSha256=nv['sha256'])
    if reuse_native:
        state['nativeReusedFrom'] = str(reuse_native)
    (out / 'joint-build-state.json').write_text(json.dumps(state, indent=2) + '\n')
    print('PASS: paired build complete, not installed:', out)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('out', 'ogkm', 'deps', 'firmware-source'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--reuse-native', type=Path)
    args = parser.parse_args()
    main(args.out.resolve(), args.ogkm.resolve(), args.deps.resolve(), args.firmware_source.resolve(), args.reuse_native.resolve() if args.reuse_native else None)
