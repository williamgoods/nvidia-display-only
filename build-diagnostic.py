"""One isolated diagnostic build. Does not install, stop services, or alter EFI."""
import argparse
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('prepare', HERE / 'prepare-diagnostic.py')
prepare = importlib.util.module_from_spec(spec); spec.loader.exec_module(prepare)
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--ogkm', type=pathlib.Path, required=True)
parser.add_argument('--out', type=pathlib.Path, default=HERE / 'out/diagnostic')
args = parser.parse_args(); output = args.out.resolve()
assert not output.exists(), str(output) + ' already exists'
output.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(['bash', str(HERE / 'verify.sh')], check=True)
with tempfile.TemporaryDirectory(dir=output.parent, prefix='source-') as work:
    source = prepare.prepare(pathlib.Path(work) / 'driver')
    subprocess.run(['bash', str(source / 'amd-relay/build.sh'), str(output)],
        env=dict(os.environ, OGKM=str(args.ogkm.resolve())), check=True)
    subprocess.run(['xcrun', 'clang', '-fobjc-arc', '-O2', '-Wall', '-Wextra', '-Werror',
        '-Wno-deprecated-declarations', '-I' + str(HERE / 'include'), '-framework', 'Foundation',
        '-framework', 'IOKit', str(HERE / 'tools/collect-log.m'), '-o', str(output / 'collect-log')], check=True)
manifest = json.loads((output / 'manifest.json').read_text())
manifest.update(revision=prepare.BASELINE + '+diag-' + prepare.source_digest()[:12],
    variant='diagnostic_transition_existing_backend', nativeCEBackend=False,
    diagnosticSourceSha256=prepare.source_digest(), diagnosticABI=1)
import hashlib
manifest['built']['collector'] = {'sha256': hashlib.sha256((output / 'collect-log').read_bytes()).hexdigest()}
(output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
subprocess.run(['/usr/bin/python3', str(HERE / 'tools/package-diagnostic.py'), str(output)], check=True)
print('Built diagnostic transition: ' + str(output))
