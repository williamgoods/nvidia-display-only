"""Fetch fixed external source/SDK/firmware inputs outside the published source."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
URLS = {'Lilu': 'https://github.com/acidanthera/Lilu.git',
        'MacKernelSDK': 'https://github.com/Acidanthera/MacKernelSDK.git',
        'NootedRedUpstream': 'https://github.com/steve12311/NootedRed.git'}

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    out = parser.parse_args().out.resolve()
    assert not out.exists(), 'Use a new dependency directory'
    manifest = json.loads((ROOT / 'NootedRed/UPSTREAM.json').read_text())
    pins = {name: pin['commit'] for name, pin in manifest['dependencies'].items()}
    pins['NootedRedUpstream'] = manifest['commit']
    out.mkdir(parents=True)
    for name, commit in pins.items():
        dest = out / name
        subprocess.run(['git', 'clone', '--no-checkout', URLS[name], dest], check=True)
        subprocess.run(['git', '-C', dest, 'checkout', '--detach', commit], check=True)
        actual = subprocess.check_output(['git', '-C', dest, 'rev-parse', 'HEAD'], text=True).strip()
        assert actual == commit
    print('External inputs prepared. Source/firmware hashes are rechecked by build-nootedred.')
