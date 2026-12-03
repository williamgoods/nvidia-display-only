"""Extract the GPU/firmware foundation, deleting its application RM client path.

The NVIDIA RM/NVKMS archives remain vendor dependencies. This is not a from-scratch
implementation of undocumented GPU initialization or firmware.
"""
import json
import hashlib
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE / 'upstream'
BASELINE = '40336497f31bc7a1b03e3df1709747932e93b140'


def check_upstream(root):
    root = Path(root)
    manifest = root / 'inputs.json'
    assert not root.is_symlink() and not manifest.is_symlink(), 'Symlinked upstream inputs refused'
    record = json.loads(manifest.read_text())
    assert record['revision'] == BASELINE, 'Upstream revision differs'
    assert all(not p.is_symlink() for p in root.rglob('*')), 'Symlinked upstream inputs refused'
    actual = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file() and p != manifest}
    assert actual == set(record['sha256']), 'Upstream file set differs'
    for name, digest in record['sha256'].items():
        relative = Path(name)
        assert not relative.is_absolute() and '..' not in relative.parts, 'Unsafe upstream manifest path'
        assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == digest, 'Upstream input changed: ' + name
    return record


def brace_end(text, start):
    # The anchors below are function/block declarations, not initializer strings.
    # Lex comments and strings so braces in log messages never affect extraction.
    depth = 0
    pattern = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|[{}]')
    for match in pattern.finditer(text, text.index('{', start)):
        if match[0] == '{': depth += 1
        elif match[0] == '}':
            depth -= 1
            if not depth: return match.end()
    raise ValueError('Unclosed source block')


def block(text, anchor, replacement=''):
    assert text.count(anchor) == 1, anchor
    start = text.index(anchor)
    return text[:start] + replacement + text[brace_end(text, start):]


def prepare(out):
    version=re.search(r'#define NVD_VERSION_STRING "([0-9.]+)"',(HERE/'native/version.h').read_text())[1]
    check_upstream(ROOT)
    assert not out.exists()
    shutil.copytree(ROOT / 'kexts/NVRM', out)
    path = out / 'NVRM.cpp'; text = path.read_text(); original_lines = len(text.splitlines())
    # These two OS adaptation hooks happen to sit between old user-client
    # methods, but NVKMS discovery and DMA mapping still require real GPU state.
    gpu_hooks='\n'.join(re.findall(r'^extern "C" (?:nv_state_t \*|void \*)nv_xnu_gpu_(?:state|os_device)\(void\) \{[^\n]*\}',text,re.M))
    assert len(gpu_hooks.splitlines())==2
    text = text[:text.index('bool NVRMUserClient::start(IOService *provider)')]
    text += '\n'+gpu_hooks+'\n'
    a, b = text.index('#define NV_XNU_MAX_CLIENTS'), text.index('#define super IOService')
    text = text[:a] + '''// No application RM clients, file descriptors or user mapping registry.
static IOLock *gNvClientsLock;
extern "C" nv_file_private_t *nv_xnu_lookup_fd(NvS32, void **priv, NvBool *ctl) {
    if(priv)*priv=nullptr; if(ctl)*ctl=NV_FALSE; return nullptr;
}
extern "C" void nv_xnu_put_client(void *) {}
extern "C" void nv_xnu_mmap_lock(void *) {}
extern "C" void nv_xnu_mmap_unlock(void *) {}
extern "C" nv_alloc_mapping_list_node_t **NV_API_CALL nv_acquire_file_va(nv_file_private_t *, NvBool) { return nullptr; }
extern "C" void NV_API_CALL nv_release_file_va(nv_file_private_t *, NvBool) {}
extern "C" void nv_xnu_note_map_len(NvU64) {}
extern "C" nv_state_t *NV_API_CALL nv_get_state_ptr_from_nvfp(nv_file_private_t *) { return nullptr; }
extern "C" int nv_xnu_pmap_owner(uint64_t, char *name, size_t cap, uint64_t *closed) {
    if(name && cap)name[0]=0; if(closed)*closed=0; return -1;
}
extern "C" void NV_API_CALL nv_post_event(nv_event_t *, NvHandle, NvU32, NvU32, NvU16, NvBool) {
    // This OS hook addressed user file-descriptor events only. NVKMS has its own event callbacks.
}

''' + text[b:]
    a = text.index('#undef super\n#define super IOUserClient')
    b = text.index('IOReturn NVRM::callPlatformFunction', a)
    text = text[:a] + text[b:]
    text = block(text, '    if (fn && fn->isEqualTo("nvNewAccelClient"))')
    text = block(text, '    if (fn && p1)')
    for name in ('NVRMBacklight', 'NVRMDdcTransfer', 'NVRMDpAux'):
        text = block(text, '    if (fn && fn->isEqualTo("' + name + '"))')
    text = block(text, '    if (fn && fn->isEqualTo(NVRM_UTILIZATION_FN))')
    for function in ('void NVRM::stop(IOService *provider)', 'void NVRM::free()'):
        start=text.index(function);end=brace_end(text,start)
        text=text[:start]+block(text[start:end],'    if (fUtilizationLock)')+text[end:]
    text=re.sub(r'^.*\bfUtilization(?:Lock|State|Stopping)\b.*\n','',text,flags=re.M)
    text=re.sub(r'^static const uint64_t kUtilHangNs.*\n','',text,flags=re.M)
    text=text.replace('#include "nvrm_utilization.h"\n','')
    text=block(text,'void NVRM::publishGpuProfile()')
    text=text.replace('    void publishGpuProfile();\n','').replace('        publishGpuProfile();','')
    for name in ('nvrm_surfshare_rm','nvrm_surfshare_pageoff','nvrm_gpuva_alloc','nvrm_gpuva_map','nvrm_gpuva_free','nvrm_query_gpu_profile'):
        text=re.sub(r'extern "C" [^;\n]*\b'+name+r'\([^;]*;\n','',text)
    text=text.replace('#include "nvrm_gpuva_abi.h"','#include "core-display-interface.h"')
    text=text.replace('NVRMDisplayPointers','NvdDisplayInterface').replace('NVRM_DISPLAY_PTRS_ABI_VERSION','NVD_DISPLAY_INTERFACE_VERSION').replace('NVRM_DISPLAY_PTRS_FN','NVD_DISPLAY_INTERFACE_NAME')
    text=text.replace('ptrs->physForVa','ptrs->physicalForVA')
    for function in ('static IOACPIPlatformDevice *rtd3Acpi(NVRM *n)','static int rtd3Heads(void *)',
                     'static int rtd3Clients(void *ctx)','void NVRM::rtd3Arm()'):
        text=block(text,function)
    text=re.sub(r'^.*void rtd3Arm\(\);.*\n','',text,flags=re.M)
    text=text.replace('        rtd3Arm();','').replace('nv_rtd3_before_system_resume();','')
    text = text.replace('    friend class NVRMUserClient;\n', '')
    text = text.replace('return version_major == 24 || version_major == 25;', 'return version_major == 24;')
    text = block(text, 'bool NVRM::placeLargeBar1()', '''bool NVRM::placeLargeBar1() {
    // Use only the aperture IOPCIFamily/firmware supplied. No BAR resize,
    // relocation, root-port window programming or PCIe link-power tuning.
    if(!fPCI)return false;
    UInt32 low=fPCI->configRead32(0x14),high=fPCI->configRead32(0x18);
    UInt64 address=((UInt64)high<<32)|(low&~15u);
    if(!address || address==0xfffffffffffffff0ull)return false;
    for(IOItemCount i=1;i<fPCI->getDeviceMemoryCount();++i) {
        IOMemoryDescriptor *memory=fPCI->getDeviceMemoryWithIndex(i);
        if(memory && memory->getPhysicalSegment(0,nullptr,kIOMemoryMapperNone)==address && memory->getLength()>=(32ull<<20))return true;
    }
    return false;
}''')
    text = re.sub(r'\bplaceLargeBar1\b', 'firmwareApertureReady', text)
    text = re.sub(r'\bfBar1Placed\b', 'fFirmwareApertureReady', text)
    text = re.sub(r'^.*static (?:const|constexpr).*kIntel39Max.*\n', '', text, flags=re.M)
    text = block(text, 'static const char *nvrmIntel39Window(unsigned physBits, UInt64 fwBar1)')
    text = block(text, '    if (nvrm_driver_off()) {', '    if (nvrm_driver_off()) return false;')
    text = text.replace('if (nvrm_driver_off()) return nvrmOffBarWanted(provider) ? super::probe(provider, score) : NULL;',
                        'if (nvrm_driver_off()) return NULL;')
    text = block(text, 'static bool nvrmOffBarWanted(IOService *provider)')
    text = block(text, 'void NVRM::enableAspmL1()')
    text = block(text, 'void NVRM::restoreAspm()')
    text = text.replace('    void enableAspmL1();\n', '').replace('    void restoreAspm();\n', '')
    text = text.replace('if (ok) enableAspmL1();', '').replace('        enableAspmL1();', '').replace('restoreAspm();', '')
    anchor='IOService *NVRM::probe(IOService *provider, SInt32 *score)\n{'
    text=text.replace(anchor,anchor+'\n    if(provider && provider->getProperty("nvrm-claimed")==kOSBooleanTrue)return nullptr;')
    text=text.replace('fPCI->setProperty("nvrm-claimed", kOSBooleanTrue);',
        'fPCI->setProperty("nvrm-claimed", kOSBooleanTrue);\n    fPCI->setProperty("NVDCoreOwned", kOSBooleanTrue);\n    fPCI->registerService(kIOServiceAsynchronous);')
    text = text.replace('KMOD_EXPLICIT_DECL(com.nullmoth.NVRM, "0.1", _start, _stop)',
                        'KMOD_EXPLICIT_DECL(local.nvdisplay.core, "'+version+'", _start, _stop)')
    text += '''
extern "C" kern_return_t _start(kmod_info_t *, void *) { return KERN_SUCCESS; }
extern "C" kern_return_t _stop(kmod_info_t *, void *) { return KERN_FAILURE; } // Reboot-only experimental core.
'''
    text = text.replace('            for (int i = 0; i < NV_XNU_MAX_CLIENTS; i++) if (gNvClients[i]) open++;',
                        '            // No application RM clients exist in this build.')
    text = re.sub(r'^static volatile SInt64 gNvEvtPosts.*?\n', '', text, flags=re.M)
    text = re.sub(r'^SYSCTL_QUAD\(_debug, OID_AUTO, nvrm_evt_.*?\n', '', text, flags=re.M)
    text = re.sub(r'sysctl_(?:un)?register_oid\(&sysctl__debug_nvrm_evt_\w+\);', '', text)
    anchor = '    virtual IOService *probe(IOService *provider, SInt32 *score) override;'
    assert text.count(anchor) == 1
    text = text.replace(anchor, anchor + '''
    IOReturn newUserClient(task_t, void *, UInt32, IOUserClient **out) override {
        if(out)*out=nullptr; return kIOReturnUnsupported;
    }
''')
    anchor = 'IOReturn NVRM::callPlatformFunction(const OSSymbol *fn, bool wait, void *p1, void *p2, void *p3, void *p4)\n{'
    assert text.count(anchor) == 1
    text = text.replace(anchor, '''struct NvdCopyChannel { NvdCeUpload *upload; int power; };
static NV_STATUS nvdOpen(void *nv, void *device, void *memory,
        const NvU64 *pages, NvU32 count, NvU64 bytes, NvdCopyChannel **out) {
    unsigned client=0, dev=0, sub=0;
    if(!out)return NV_ERR_INVALID_ARGUMENT; *out=nullptr;
    if(!nvrm_kapi_dev_handles(device,&client,&dev,&sub))return NV_ERR_INVALID_ARGUMENT;
    unsigned handle=nvrm_kapi_mem_handle(memory);
    if(!handle)return NV_ERR_INVALID_ARGUMENT;
    NvdCopyChannel *channel=(NvdCopyChannel *)IOMalloc(sizeof(*channel));
    if(!channel)return NV_ERR_NO_MEMORY;
    channel->upload=nullptr; channel->power=nv_xnu_pm_enter();
    // Every persistent copy channel holds a real PM admission until fully drained.
    // Opening recursively from the PM owner would not acquire such an admission.
    if(channel->power<=0) { IOFree(channel,sizeof(*channel)); return NV_ERR_INVALID_STATE; }
    NV_STATUS result=nvd_ce_upload_open(nv,client,handle,pages,count,bytes,&channel->upload);
    if(result!=NV_OK) { nv_xnu_pm_exit(channel->power); IOFree(channel,sizeof(*channel)); return result; }
    *out=channel; return NV_OK;
}
static NV_STATUS nvdSubmit(NvdCopyChannel *channel) { return channel ? nvd_ce_upload_submit(channel->upload) : NV_ERR_INVALID_ARGUMENT; }
static NV_STATUS nvdReadback(NvdCopyChannel *channel) { return channel ? nvd_ce_upload_readback(channel->upload) : NV_ERR_INVALID_ARGUMENT; }
static NV_STATUS nvdPoll(NvdCopyChannel *channel,NvBool *done,NvU64 *ns) { return channel ? nvd_ce_upload_poll(channel->upload,done,ns) : NV_ERR_INVALID_ARGUMENT; }
static NV_STATUS nvdClose(NvdCopyChannel **pointer) {
    if(!pointer || !*pointer)return NV_ERR_INVALID_ARGUMENT;
    NvdCopyChannel *channel=*pointer;
    NV_STATUS status=nvd_ce_upload_close(&channel->upload);
    if(status==NV_OK) { nv_xnu_pm_exit(channel->power); IOFree(channel,sizeof(*channel)); *pointer=nullptr; }
    return status;
}
''' + anchor + '''
    if(fn && fn->isEqualTo(NVD_RM_INTERFACE_NAME)) {
        NvdRMInterface *api=(NvdRMInterface *)p1;
        if(!api || api->version!=NVD_RM_INTERFACE_VERSION || api->bytes!=sizeof(*api))return kIOReturnBadArgument;
        if(!fAdapter || OSAddAtomic(0,&fGpuPm)!=kGpuPmRunning)return kIOReturnNotReady;
        api->context=&fNv; api->open=nvdOpen; api->submit=nvdSubmit; api->readback=nvdReadback; api->poll=nvdPoll; api->close=nvdClose;
        return kIOReturnSuccess;
    }
''')
    text = text.replace('#include "nv-xnu.h"', '''#include "nv-xnu.h"
#include "rm-interface.h"
extern "C" unsigned int nvrm_kapi_mem_handle(const void *);
extern "C" int nvrm_kapi_dev_handles(const void *,unsigned int *,unsigned int *,unsigned int *);''', 1)
    auto_start = text.index('void NVRM::autoGo(void *p0, wait_result_t)')
    settle = text[text.index('{', auto_start)+1:text.index('    s->measureBootRaster();', auto_start)]
    settle = settle.replace('    char nb[8] = { 0 };\n', '')
    text = block(text, 'void NVRM::autoGo(void *p0, wait_result_t)', 'void NVRM::autoGo(void *p0, wait_result_t) {' + settle + '''
    s->measureBootRaster();
    uint64_t tick; clock_get_uptime(&tick); absolutetime_to_nanoseconds(tick,&s->fBringUpStartNs);
    s->fBringUp=1;
    IOReturn result=s->go(2);
    s->setProperty("NVDCoreReady", result==kIOReturnSuccess ? kOSBooleanTrue : kOSBooleanFalse);
    // Keep registry startup busy until both the framebuffer and desktop bridge
    // have actually published, rather than releasing it as soon as RM starts.
    bool ready=false;
    for(unsigned attempt=0;result==kIOReturnSuccess && attempt<1000 && !ready;++attempt) {
        OSIterator *children=s->getChildIterator(gIOServicePlane);
        while(children) {
            IOService *child=OSDynamicCast(IOService,children->getNextObject());if(!child)break;
            if(child->getProperty("NVDOutputReady")==kOSBooleanTrue && child->getProperty("NVDBridgeReady")==kOSBooleanTrue && child->getProperty("NVDTopologyReady")==kOSBooleanTrue) { ready=true;break; }
        }
        OSSafeReleaseNULL(children);if(!ready)IOSleep(10);
    }
    s->setProperty("NVDServicesReady",ready ? kOSBooleanTrue : kOSBooleanFalse);
    LOG("native display startup: RM result %#x; output/bridge/topology services %s (desktop frame not yet verified)",result,ready ? "ready" : "not ready");
    // A display owns its own bridge; no legacy accelerator, Metal, AGDC debug switches or helper.
    s->fBringUp=0; s->releaseBootHold(result==kIOReturnSuccess ? "native display foundation ready" : "native display foundation failed");
    s->release(); thread_terminate(current_thread());
}''')
    # Keep startup/power/interrupt code recognizable, but give this separately loaded
    # foundation different IOKit classes so it cannot silently replace the baseline.
    text = re.sub(r'\bNVRM\b', 'NVDCore', text)
    text = re.sub(r'\bNVRMDisplay\b', 'NVDCoreDisplay', text)
    assert 'NVRMUserClient' not in text and 'IOAccelNVRMBridge' not in text
    path.write_text(text)
    for name in ('ce-upload.c', 'ce-upload.h', 'rm-interface.h', 'upload-plan.h', 'core-display-interface.h',
                 'kms-yield.cpp', 'kms-yield.h', 'timing-stats.h','ce-diagnostics.h','pcie-link.h'):
        shutil.copyfile(HERE / 'native' / name, out / name)
    # Instrument only the generated adaptation, preserving the pinned input and
    # the original one-millisecond sleep. Fail closed if its anchor changes.
    adaptation=out/'os-nvkms-xnu.cpp';adapted=adaptation.read_text()
    anchor='void nvkms_yield(void) { IOSleep(1); }'
    assert adapted.count(anchor)==1
    adapted=adapted.replace(anchor,'extern "C" void nvd_kms_yield(void);\nvoid nvkms_yield(void) { nvd_kms_yield(); }')
    adaptation.write_text(adapted)
    text=text.replace('#include "rm-interface.h"','#include "rm-interface.h"\n#include "kms-yield.h"\n#include "pcie-link.h"',1)
    anchor='IOReturn NVRM::callPlatformFunction(const OSSymbol *fn, bool wait, void *p1, void *p2, void *p3, void *p4)\n{'
    # The class rename above has already run.
    anchor=anchor.replace('NVRM::','NVDCore::')
    assert text.count(anchor)==1
    text=text.replace(anchor,anchor+'''
    if(fn && fn->isEqualTo(NVD_CE_DIAGNOSTIC_NAME)) {
        auto *api=(NvdCeDiagnosticInterface *)p1;
        if(!api || api->version!=NVD_CE_DIAGNOSTIC_VERSION || api->bytes!=sizeof(*api))return kIOReturnBadArgument;
        api->copyState=[](const void *opaque,NvdCeTrace *out)->int {
            auto *channel=(const NvdCopyChannel *)opaque;
            return channel ? nvd_ce_upload_trace(channel->upload,out) : 0;
        };
        api->deviceContext=this;
        api->readLink=[](void *opaque,uint32_t *raw)->uint32_t {
            auto *owner=(NVDCore *)opaque;
            return nvd_read_pcie_link(owner?owner->fPCI:nullptr,
                owner && OSAddAtomic(0,&owner->fGpuPm)==kGpuPmRunning,raw);
        };
        return kIOReturnSuccess;
    }
    if(fn && fn->isEqualTo(NVD_YIELD_INTERFACE_NAME))
        return nvd_kms_yield_interface((NvdYieldInterface *)p1) ? kIOReturnSuccess : kIOReturnBadArgument;
''')
    # The optional notebook TGP override is not required for display output.
    for call in ('nvrm_power_start(&fNv);', 'nvrm_power_stop();', 'nvrm_power_suspend();'):
        text = text.replace(call, '')
    text = text.replace('if (ok) nvrm_power_resume();', '')
    path.write_text(text)
    info_source=out/'nvrm_fbinfo.cpp';fbi=info_source.read_text()
    for anchor in ('struct NvrmUtilizationState','static void utilizationClose(NvrmUtilizationState *state)',
                   'extern "C" void nvrm_free_utilization(void **opaque)',
                   'extern "C" bool nvrm_query_utilization(unsigned int gpuId, void **opaque, struct NVRMUtilization *sample)',
                   'extern "C" bool nvrm_query_gpu_profile('):
        fbi=block(fbi,anchor)
    fbi=fbi.replace('#include "nvrm_utilization.h"\n','').replace('};\n;','};')
    info_source.write_text(fbi)
    for name in ('nvrm_gpuva.cpp', 'nvrm_surfshare.cpp', 'nvrm_ddc.cpp', 'nvrm_power.cpp', 'nv_rtd3.cpp'):
        (out / name).unlink()
    shutil.rmtree(out/'accel')
    for name in ('nvrm_pageoff.c','nvrm_pmgr.c'):
        (out/name).unlink()
    # The wrapper no longer compiles these optional monitor frontends either.
    # Keep extraction output free of declarations suggesting they remain usable.
    text=path.read_text().replace('#include "nv_rtd3_policy.h"\n','')
    text=re.sub(r'^extern "C" [^\n]*\b(?:nv_rtd3_\w+|nvrm_power_\w+)\([^\n]*\n','',text,flags=re.M)
    path.write_text(text)
    info = plistlib.loads((out / 'Info.plist').read_bytes())
    info.update(CFBundleIdentifier='local.nvdisplay.core', CFBundleVersion=version, CFBundleShortVersionString=version, OSBundleCompatibleVersion='0.1.0')
    persona = info['IOKitPersonalities']['NVRM']; persona.pop('IOUserClientClass', None)
    persona.update(IOClass='NVDCore', CFBundleIdentifier='local.nvdisplay.core')
    (out / 'Info.plist').write_bytes(plistlib.dumps(info))
    script = (ROOT / 'build/build_nvrm.sh').read_text()
    import shlex
    script = script.replace('HERE=$(cd "$(dirname "$0")" && pwd)', 'HERE=' + shlex.quote(str(ROOT / 'build')))
    script = script.replace(' nvrm_gpuva.cpp', '').replace(' nvrm_surfshare.cpp', '')
    assert script.count(' os-nvkms-xnu.cpp')==1
    script = script.replace(' os-nvkms-xnu.cpp',' kms-yield.cpp os-nvkms-xnu.cpp')
    script = script.replace('nvrm_power.cpp ', '')
    begin=script.index('for s in nv_rtd3.cpp nvrm_ddc.cpp;')
    end=script.index('\n',begin)
    script=script[:begin]+script[end:]
    assert 'for f in "$SRC"/*.cpp; do' in script
    script = script.replace('nvrm_pageoff.c', 'ce-upload.c')
    begin = script.index('# nvrm_pmgr.c ')
    end = script.index('bash "$HERE/warn_ceiling.sh"', begin)
    script = script[:begin] + script[end:]
    script = script.replace(' "$OUT/pmgr.err"', '')
    script = script.replace('-mmacosx-version-min=15.0', '-mmacosx-version-min=15.5')
    # Place the wrapper beside the original builder: it retains its relative tools.
    (out / 'native-build.txt').write_text(script)
    (out / 'extraction.json').write_text(json.dumps(dict(baseline=BASELINE, originalCoreLines=original_lines,
        extractedCoreLines=len(text.splitlines()), removed=['application RM user clients','ioctl/escape/fd/mapping token transport',
        'application GPU-VA allocation','surface sharing/pageoff bridge','DDC/backlight frontend','legacy accelerator auto-arming',
        'BAR relocation/resizing and ASPM tuning','utilization sampling and engine profiling','optional runtime D3cold monitor'],
        retained=['RM/GSP initialization','OS DMA and interrupt adaptation','NVKMS foundation','power/boot recovery']),indent=2)+'\n')
    return script


if __name__ == '__main__':
    if sys.argv[1:] == ['--check-upstream']:
        record = check_upstream(ROOT)
        print('PASS: ' + str(len(record['sha256'])) + ' pinned upstream source inputs')
    else:
        prepare(Path(sys.argv[1]).resolve())
