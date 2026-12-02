"""Compile both real capture methods against one test fixture; install nothing."""
import argparse
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def capture(path, name):
    source = path.read_text()
    start = source.index('bool NvdFramebuffer::capture(')
    end = source.index('void NvdFramebuffer::dropSourceMaps(', start)
    return source[start:end].replace('NvdFramebuffer::capture(', name + '::capture(', 1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--candidate', type=Path, default=ROOT/'native/display-controller.cpp')
    args = parser.parse_args()
    fixture = (ROOT/'tests/capture-diagnostic-fixture.cpp').read_text()
    methods = capture(args.baseline, 'BaselineFramebuffer') + capture(args.candidate, 'CandidateFramebuffer')
    with tempfile.TemporaryDirectory(prefix='nvd-capture-diff-', dir='/private/tmp') as temporary:
        folder = Path(temporary)
        source = folder/'capture.cpp'
        source.write_text(fixture.replace('// CAPTURE_METHODS', methods))
        subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror',
                        '-fsanitize=address,undefined','-I'+str(ROOT/'native'),str(source),
                        '-o',str(folder/'test')], check=True)
        subprocess.run([str(folder/'test')], check=True)
