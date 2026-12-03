"""Build the independent native modules. Does not install or unload any driver."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import plistlib
import re
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE / 'upstream'


def run(args, log=None):
    if log:
        with log.open('w') as output: subprocess.run(list(map(str,args)), stdout=output, stderr=subprocess.STDOUT, check=True)
    else: subprocess.run(list(map(str,args)), check=True)


def flags(ogkm, source):
    sdk = subprocess.check_output(['xcrun','--show-sdk-path'],text=True).strip()
    include = [Path(sdk)/'System/Library/Frameworks/Kernel.framework/Headers', source/'native', source/'include',
               ROOT/'kexts/NVRM', ROOT/'kexts/NVRM/accel', ROOT/'kexts/NVRM/accel/re', ROOT/'kexts/NVRM/accel/iofam']
    include += [ogkm/p for p in ['src/nvidia/arch/nvalloc/unix/include','src/common/sdk/nvidia/inc','src/common/inc',
        'src/common/shared/inc','src/common/unix/common/inc','src/common/modeset','src/nvidia-modeset/kapi/interface',
        'src/nvidia-modeset/kapi/include','src/nvidia-modeset/interface','src/nvidia-modeset/include',
        'src/nvidia-modeset/os-interface/include','src/common/unix/nvidia-push/interface']]
    return ['-arch','x86_64','-mmacosx-version-min=15.5','-fapple-kext','-mkernel','-nostdinc',
        '-DKERNEL','-DKERNEL_PRIVATE','-DDRIVER_PRIVATE','-DAPPLE','-DNeXT','-std=c++17',
        '-fno-rtti','-fno-exceptions','-fno-builtin','-fno-common','-Wall','-Wextra','-Werror',
        '-Wno-unused-parameter','-Wno-deprecated-declarations','-g0','-ffile-prefix-map='+str(source)+'=nvdisplay',
        '-ffile-prefix-map='+str(ogkm)+'=nvidia','-O2', *['-I'+str(p) for p in include]]


def build(ogkm, out):
    version=re.search(r'#define NVD_VERSION_STRING "([0-9.]+)"',(HERE/'native/version.h').read_text())[1]
    assert not out.exists(), str(out)+' already exists'
    assert (ogkm/'src/nvidia/_out/Darwin_x86_64/libnvkernel.a').is_file()
    assert (ogkm/'src/nvidia-modeset/_out/Darwin_x86_64/libnvkms.a').is_file()
    out.mkdir(parents=True)
    run(['bash',HERE/'verify.sh'],out/'host-tests.log')
    source=out/'source';source.mkdir()
    for name in ('native','include'):shutil.copytree(HERE/name,source/name)
    (source/'tools').mkdir();shutil.copyfile(HERE/'tools/collect-log.m',source/'tools/collect-log.m')
    for name in ('prepare-native-core.py','build-native.py','joint-build.json'):shutil.copyfile(HERE/name,source/name)
    joint=json.loads((source/'joint-build.json').read_text());assert joint['nvidiaVersion']==version
    assert '#define NVD_JOINT_PAIR "'+joint['pair']+'"' in (source/'native/version.h').read_text()
    spec=importlib.util.spec_from_file_location('extract_core',source/'prepare-native-core.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    module.HERE=source;module.ROOT=ROOT
    module.prepare(out/'core-source')
    native_kms=ogkm/'src/nvidia-modeset/_out/NVDarwin_x86_64/libnvkms.a'
    assert native_kms.is_file(), 'Run rebuild-native-kms.py first (Darwin must not import Linux return thunks)'
    import os
    os.environ['KMS_ARCHIVE']=str(native_kms)
    run(['bash',out/'core-source/native-build.txt',out/'core-source',ogkm,out/'core-build'],out/'core-build.log')
    kext=out/'NVDCore.kext';shutil.copytree(out/'core-build/NVRM.kext',kext)
    (kext/'Contents/MacOS/NVRM').rename(kext/'Contents/MacOS/NVDCore')
    info=plistlib.loads((kext/'Contents/Info.plist').read_bytes());info.update(CFBundleExecutable='NVDCore',CFBundleName='NVDCore',JointOutputBuild=joint['pair'])
    (kext/'Contents/Info.plist').write_bytes(plistlib.dumps(info))
    core_symbols=subprocess.check_output(['xcrun','nm',str(kext/'Contents/MacOS/NVDCore')],text=True)
    for unwanted in ('NVRMUserClient','IOAccelNVRMBridge','nvrm_gpuva_alloc','nvrm_surfshare_rm','nvrm_pmgr_configure_tgp'):
        assert unwanted not in core_symbols,'Unwanted interface still linked: '+unwanted
    objects=[]
    for name in ['output-engine','gamma-output','display-controller','desktop-bridge','display-topology','diagnostics','boot-diagnostics']:
        run(['xcrun','clang++',*flags(ogkm,source),'-c',source/'native'/f'{name}.cpp','-o',out/f'{name}.o'],out/f'{name}-compile.log')
        assert not (out/f'{name}-compile.log').read_text().strip(), 'Native compile emitted diagnostics: '+name
        objects.append(out/f'{name}.o')
    output=out/'NVDisplayOnly.kext';(output/'Contents/MacOS').mkdir(parents=True)
    run(['xcrun','clang++','-arch','x86_64','-mmacosx-version-min=15.5','-fapple-kext','-nostdlib',
        '-Xlinker','-kext','-lkmodc++','-lkmod','-lcc_kext',*objects,'-o',output/'Contents/MacOS/NVDisplayOnly'],out/'output-link.log')
    assert not (out/'output-link.log').read_text().strip(), 'Native link emitted diagnostics'
    info=dict(CFBundleIdentifier='local.nvdisplay.output',CFBundleExecutable='NVDisplayOnly',CFBundleName='NVDisplayOnly',
        CFBundlePackageType='KEXT',CFBundleInfoDictionaryVersion='6.0',CFBundleVersion=version,CFBundleShortVersionString=version,
        OSBundleLibraries=plistlib.loads((ROOT/'kexts/NVRM/accel/Info.plist').read_bytes())['OSBundleLibraries'],
        IOKitPersonalities={
            'NvdFramebufferClaim':dict(CFBundleIdentifier='local.nvdisplay.output',IOClass='NvdFramebufferClaim',IOProviderClass='IOPCIDevice',
                IOPCIPrimaryMatch='0x000010de&0x0000ffff',IOPCIClassMatch='0x03000000&0xff000000',IOMatchCategory='IOFramebuffer',IOProbeScore=30000),
            'NvdFramebuffer':dict(CFBundleIdentifier='local.nvdisplay.output',IOClass='NvdFramebuffer',IOProviderClass='NVDCoreDisplay',IOProbeScore=1000),
            'NvdDesktopBridge':dict(CFBundleIdentifier='local.nvdisplay.output',IOClass='NvdBridge',IOProviderClass='IOPCIDevice',
                IOPCIPrimaryMatch='0x000010de&0x0000ffff',IOPCIClassMatch='0x03000000&0xff000000',IOMatchCategory='IOAccelerator',IOProbeScore=2000)})
    info['OSBundleLibraries']['local.nvdisplay.core']=version
    info['JointOutputBuild']=joint['pair']
    info['OSBundleLibraries']['com.apple.AppleGraphicsDeviceControl']='1.0.0'
    (output/'Contents/Info.plist').write_bytes(plistlib.dumps(info))
    run(['xcrun','clang','-DNVD_NATIVE_ONLY=1','-I'+str(source/'include'),'-fobjc-arc','-Wall','-Wextra','-Werror',
        '-Wno-deprecated-declarations',source/'tools/collect-log.m','-framework','Foundation','-framework','IOKit',
        '-o',out/'collect-native-log'],out/'collector-build.log')
    assert not (out/'collector-build.log').read_text().strip(), 'Collector compile emitted diagnostics'
    imports={name:subprocess.check_output(['xcrun','nm','-u',str(path)],text=True) for name,path in {
        'NVDCore':kext/'Contents/MacOS/NVDCore','NVDisplayOnly':output/'Contents/MacOS/NVDisplayOnly'}.items()}
    for name,text in imports.items():
        (out/f'{name}-imports.txt').write_text(text)
        for forbidden in ['NVMTLDriver','vulkan','nvmtl_vk_']:
            assert forbidden not in text,'Unwanted or unresolved entry point: '+name+' '+forbidden
        assert not {'_start','_stop'}.intersection(text.splitlines()),'Unresolved module entry point: '+name
    record=dict(stage='native_modules_linked_hardware_validation_pending',installable=False,
        upstreamInputManifestSha256=hashlib.sha256((ROOT/'inputs.json').read_bytes()).hexdigest(),
        removedApplicationRMClients=True,nativeCopyEngine=True,hardwareUploadVerified=False,
        sourceReadyFrontendImplemented=True,sourceReadyFrontendVerified=False,
        externalFramebufferImplemented=True,externalFramebufferVerified=False,
        requires=['root offline KC link and exact dependency/UUID verification','native CE full-frame upload/readback on hardware',
                  'first AMD desktop transaction and private scanout verification','mode/HiDPI/VBL and power lifetime verification','new backup and recovery before installation'],
        sourceSha256={str(p.relative_to(source)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in source.rglob('*') if p.is_file() and '__pycache__' not in p.parts},
        vendorArchives={str(p.relative_to(ogkm)):hashlib.sha256(p.read_bytes()).hexdigest() for p in [
            ogkm/'src/nvidia/_out/Darwin_x86_64/libnvkernel.a',native_kms]},
        compiler=subprocess.check_output(['xcrun','clang++','--version'],text=True),
        sha256={str(p.relative_to(out)):hashlib.sha256(p.read_bytes()).hexdigest()
            for bundle in (kext,output) for p in bundle.rglob('*') if p.is_file()})
    (out/'build-state.json').write_text(json.dumps(record,indent=2)+'\n')
    print('Built native core and output kexts (not installed or hardware validated): '+str(out))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ogkm',type=Path,required=True)
    parser.add_argument('--out',type=Path,default=HERE/'out/native-build')
    args=parser.parse_args();build(args.ogkm.resolve(),args.out.resolve())
