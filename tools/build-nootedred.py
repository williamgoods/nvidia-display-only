"""Build the pinned NootedRed source with CLT through the repository Nix app.

No installation, EFI writes or driver loading. External SDK/firmware stay in out/.
"""
import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'NootedRed'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(args, log=None):
    if log is None:
        return subprocess.check_output(list(map(str, args)), text=True)
    with log.open('w') as stream:
        subprocess.run(list(map(str, args)), stdout=stream, stderr=subprocess.STDOUT, check=True)


def dependency(path, commit):
    assert path.is_dir() and not path.is_symlink(), str(path)
    assert run(['git', '-C', path, 'rev-parse', 'HEAD']).strip() == commit
    assert not run(['git', '-C', path, 'status', '--porcelain', '--untracked-files=no']).strip(), 'Modified dependency: ' + str(path)


def snapshot_files(source, manifest):
    # Upstream host tests leave ignored probes in build/. They are not source
    # inputs and must never enter a frozen kernel-source snapshot.
    names = set(manifest['sourceFiles']) | {'UPSTREAM.json', 'LOCAL-CHANGES.txt'}
    for name in names:
        relative = Path(name)
        assert not relative.is_absolute() and '..' not in relative.parts
        path = source / relative
        assert path.is_file() and not path.is_symlink(), name
        path.read_bytes().decode('utf-8')
    return sorted(names)


def project_sources(project, root):
    objects = project['objects']
    parents = {child: key for key, value in objects.items() if value['isa'] in ('PBXGroup', 'PBXVariantGroup')
               for child in value.get('children', [])}

    def relative(key):
        value = objects[key]
        assert value.get('sourceTree', '<group>') in ('<group>', 'SOURCE_ROOT')
        base = relative(parents[key]) if value.get('sourceTree', '<group>') == '<group>' and key in parents else Path()
        path = base / value.get('path', '')
        assert not path.is_absolute() and '..' not in path.parts
        return path

    phases = [value for value in objects.values() if value['isa'] == 'PBXSourcesBuildPhase']
    assert len(phases) == 1
    result = [relative(objects[item]['fileRef']) for item in phases[0]['files']]
    assert len(result) == len(set(result))
    # Xcode ignores the header accidentally listed in its Sources phase too.
    assert [str(path) for path in result if path.suffix == '.hpp'] == ['NootedRed/GPUDriversAMD/FB/SurfaceInfo.hpp']
    return [path for path in result if path.suffix in ('.cpp', '.c', '.s')]


def build(out, deps, firmware):
    assert not out.exists() and not out.is_symlink(), 'Preserve existing build: ' + str(out)
    manifest = json.loads((SOURCE / 'UPSTREAM.json').read_text())
    joint = json.loads((ROOT / 'joint-build.json').read_text())
    version = joint['nootedredVersion']
    assert re.fullmatch(r'\d+\.\d+\.\d+', version)
    assert re.fullmatch(r'[a-zA-Z0-9._+-]+', joint['pair'])
    for name, pin in manifest['dependencies'].items():
        dependency(deps / name, pin['commit'])
    for name, pin in manifest['externalFirmware'].items():
        path = firmware / name
        assert path.is_file() and not path.is_symlink() and sha(path) == pin['sha256'], 'Firmware differs: ' + name
    out.mkdir(parents=True)
    stage = out / 'source'
    source_names = snapshot_files(SOURCE, manifest)
    stage.mkdir()
    for name in source_names:
        path = stage / name; path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SOURCE / name, path)
    for name in manifest['externalFirmware']:
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(firmware / name, path)
    project = json.loads(run(['/usr/bin/plutil', '-convert', 'json', '-o', '-', stage / 'NootedRed.xcodeproj/project.pbxproj']))
    sources = project_sources(project, stage)
    sdk = deps / 'MacKernelSDK'
    lilu = deps / 'Lilu'
    flags = ['-arch', 'x86_64', '-mmacosx-version-min=10.14', '-mkernel', '-fapple-kext', '-fno-rtti',
             '-fno-exceptions', '-fno-common', '-fno-builtin', '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
             '-fvisibility=hidden', '-fvisibility-inlines-hidden', '-mno-red-zone', '-nostdinc', '-nostdlib',
             '-DKERNEL', '-DKERNEL_PRIVATE', '-DDRIVER_PRIVATE', '-DAPPLE_KEXT_ASSERTIONS=1', '-DMACH_ASSERT=1', '-DDEBUG=1',
             '-DPRODUCT_NAME=NootedRed', '-DMODULE_VERSION=' + version,
             '-DNRED_JOINT_PAIR="' + joint['pair'] + '"', '-O3', '-g0',
             '-mmmx', '-msse', '-msse2', '-msse3', '-mssse3', '-mfpmath=sse', '-ftree-vectorize',
             '-Wall', '-Wextra', '-Werror', '-Wno-c23-extensions', '-Wno-unused-parameter', '-Wno-deprecated-declarations',
             '-I' + str(sdk / 'Headers'), '-I' + str(sdk / 'Headers/i386'),
             '-isystem', str(lilu / 'Lilu'), '-I' + str(stage / 'NootedRed'),
             '-ffile-prefix-map=' + str(out) + '=joint-build', '-ffile-prefix-map=' + str(deps) + '=joint-deps']
    objects = []
    (out / 'objects').mkdir()
    (out / 'logs').mkdir()
    for index, relative in enumerate(sources):
        path = lilu / Path(*relative.parts[1:]) if relative.parts[0] == 'Lilu' else stage / relative
        obj = out / 'objects' / (str(index) + '.o')
        extra = ['-std=c++23'] if path.suffix == '.cpp' else []
        compile_flags = flags if path.suffix == '.cpp' else [f for f in flags if f not in ('-fapple-kext', '-fvisibility-inlines-hidden', '-fno-rtti')]
        print('Compile', relative, flush=True)
        run(['/usr/bin/xcrun', 'clang++' if path.suffix == '.cpp' else 'clang', *compile_flags, *extra,
             '-c', path, '-o', obj], out / 'logs' / (str(index) + '.log'))
        objects.append(obj)
    entry = out / 'kmod-entry.c'
    entry.write_text('#include <mach/kmod.h>\n'
        'extern kern_return_t _start(kmod_info_t *, void *);\n'
        'extern kern_return_t _stop(kmod_info_t *, void *);\n'
        'extern kern_return_t NootedRed_kern_start(kmod_info_t *, void *);\n'
        'extern kern_return_t NootedRed_kern_stop(kmod_info_t *, void *);\n'
        'KMOD_EXPLICIT_DECL(org.ChefKiss.NootedRed,"' + version + '",_start,_stop)\n'
        '__private_extern__ kmod_start_func_t *_realmain=NootedRed_kern_start;\n'
        '__private_extern__ kmod_stop_func_t *_antimain=NootedRed_kern_stop;\n'
        '__private_extern__ int _kext_apple_cc=__APPLE_CC__;\n')
    entry_obj = out / 'objects/kmod-entry.o'
    cflags = [f for f in flags if f not in ('-fapple-kext', '-fvisibility-inlines-hidden', '-fno-rtti')]
    run(['/usr/bin/xcrun', 'clang', *cflags, '-c', entry, '-o', entry_obj], out / 'logs/kmod-entry.log')
    objects.append(entry_obj)
    kext = out / 'NootedRed.kext'
    binary = kext / 'Contents/MacOS/NootedRed'
    binary.parent.mkdir(parents=True)
    run(['/usr/bin/xcrun', 'clang++', '-arch', 'x86_64', '-mkernel', '-nostdlib', '-mmacosx-version-min=10.14',
         '-Wl,-kext', '-Wl,-undefined,dynamic_lookup', '-Wl,-no_fixup_chains',
         *objects, sdk / 'Library/x86_64/libkmod.a', '-o', binary], out / 'logs/link.log')
    info = (stage / 'NootedRed/Info.plist').read_text()
    values = {'EXECUTABLE_NAME': 'NootedRed', 'PRODUCT_BUNDLE_IDENTIFIER': 'org.ChefKiss.NootedRed',
              'PRODUCT_NAME:rfc1034identifier': 'NootedRed', 'PRODUCT_NAME': 'NootedRed', 'MODULE_VERSION': version}
    for key, value in values.items():
        info = info.replace('$(' + key + ')', value)
    assert '$(' not in info
    parsed = plistlib.loads(info.encode())
    parsed['JointOutputBuild'] = joint['pair']
    (kext / 'Contents/Info.plist').write_bytes(plistlib.dumps(parsed))
    run([sys.executable, '-B', SOURCE / 'tools/test_ec_backlight_binary.py', kext], out / 'logs/iokit-binary-check.log')
    symbols = run(['/usr/bin/xcrun', 'nm', binary])
    for symbol in ('_kmod_info', '_NootedRed_kern_start', '_NootedRed_kern_stop'):
        assert any(line.endswith(' ' + symbol) and ' U ' not in line for line in symbols.splitlines()), symbol
    assert not any(' U ' in line and line.endswith(('___stack_chk_fail', '___cxa_throw', '___gxx_personality_v0')) for line in symbols.splitlines())
    uuid = re.search(r'UUID:\s+([A-F0-9-]+)', run(['/usr/bin/xcrun', 'dwarfdump', '--uuid', binary]), re.I)[1].upper()
    state = dict(stage='linked_offline_dependency_and_hardware_validation_pending', installable=False,
                 signing='unsigned EFI-injected bundle; requires hash and root offline dependency verification',
                 version=version, pair=joint['pair'], uuid=uuid, configuration='Research Release macros; standalone CLT kernel build',
                 compilerFlags=flags,
                 buildScriptSha256=sha(Path(__file__)),jointManifestSha256=sha(ROOT/'joint-build.json'),
                 compiler=run(['/usr/bin/xcrun', 'clang', '--version']).splitlines()[0],
                 upstreamCommit=manifest['commit'], dependencies=manifest['dependencies'],
                 sourceSha256={name: sha(SOURCE / name) for name in source_names},
                 firmwareSha256={name: pin['sha256'] for name, pin in manifest['externalFirmware'].items()},
                 sha256={str(p.relative_to(out)): sha(p) for p in kext.rglob('*') if p.is_file()})
    (out / 'build-state.json').write_text(json.dumps(state, indent=2) + '\n')
    print('Built NootedRed; not installed or hardware validated:', out)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--deps', type=Path, required=True)
    parser.add_argument('--firmware-source', type=Path, required=True)
    args = parser.parse_args()
    build(args.out.resolve(), args.deps.resolve(), args.firmware_source.resolve())
