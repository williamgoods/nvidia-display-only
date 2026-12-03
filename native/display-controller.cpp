/* A new output frontend using the vendor's display interface only. */
#include "display-controller.h"
#include "gamma-output.h"
#include "gamma-transaction.h"
#include "core-display-interface.h"
#include "display-topology.h"
#include "agdc-timing-wire.h"
#include "wsaa-state.h"
#include "iosurface-source.h"
#include "host-source-state.h"
#include "boot-diagnostics.h"
#include "version.h"
static_assert(kIOWSAA_StateMask==15 && kIOWSAA_Transactional==0x10 && kIOWSAA_DriverOpen==5,"WindowServer handshake ABI");
#include "nvrm_off.h"
#include <IOKit/IOPlatformExpert.h>
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Winconsistent-missing-override"
#include <IOKit/pci/IOPCIDevice.h>
#pragma clang diagnostic pop
#include <mach/mach_time.h>
extern "C" void absolutetime_to_nanoseconds(uint64_t, uint64_t *);
OSDefineMetaClassAndStructors(NvdFramebuffer, IOFramebuffer)

void NvdFramebuffer::note(unsigned kind, int result, uint64_t detail) {
    NvdLogRecord record = {}; record.tick = mach_absolute_time(); record.kind = kind; record.head = head;
    record.session = epoch; record.result = result; record.value0 = detail; nvd_log_write(&events, record);
}
void NvdFramebuffer::quarantineDevice() {
    if(!quarantine) { quarantine=true;retain(); }
}
unsigned NvdFramebuffer::rowBytes(unsigned index) const {
    return (modes[index].timings.hVisible * 4 + alignment - 1) & ~(alignment - 1);
}

bool NvdFramebuffer::initialize(IOService *provider) {
    setProperty("NVDJointPair",NVD_JOINT_PAIR);
    NvdDisplayInterface pointers = {}; pointers.version = NVD_DISPLAY_INTERFACE_VERSION;
    const OSSymbol *name = OSSymbol::withCStringNoCopy(NVD_DISPLAY_INTERFACE_NAME);
    IOReturn result = name ? provider->callPlatformFunction(name,false,&pointers,nullptr,nullptr,nullptr) : kIOReturnNoMemory;
    OSSafeReleaseNULL(name);
    if (result || !pointers.kapi || !pointers.physicalForVA) return false;
    kms = (NvKmsKapiFunctionsTable *)pointers.kapi; physicalForVA = (uint64_t (*)(const void *))pointers.physicalForVA;
    rm.version = NVD_RM_INTERFACE_VERSION; rm.bytes = sizeof(rm);
    name = OSSymbol::withCStringNoCopy(NVD_RM_INTERFACE_NAME);
    result = name ? provider->callPlatformFunction(name,false,&rm,nullptr,nullptr,nullptr) : kIOReturnNoMemory;
    OSSafeReleaseNULL(name); if (result) return false;
    yieldApi.version=NVD_YIELD_INTERFACE_VERSION;yieldApi.bytes=sizeof(yieldApi);
    name=OSSymbol::withCStringNoCopy(NVD_YIELD_INTERFACE_NAME);
    result=name?provider->callPlatformFunction(name,false,&yieldApi,nullptr,nullptr,nullptr):kIOReturnNoMemory;
    OSSafeReleaseNULL(name);
    if(result || !yieldApi.begin || !yieldApi.end || !yieldApi.totals)yieldApi={};
    ceApi.version=NVD_CE_DIAGNOSTIC_VERSION;ceApi.bytes=sizeof(ceApi);
    name=OSSymbol::withCStringNoCopy(NVD_CE_DIAGNOSTIC_NAME);
    result=name?provider->callPlatformFunction(name,false,&ceApi,nullptr,nullptr,nullptr):kIOReturnNoMemory;
    OSSafeReleaseNULL(name);
    if(result || !ceApi.copyState || !ceApi.readLink)ceApi={};
    // Diagnostic capability refusal never changes display admission.
    boundarySession=nvd_boot_id();setProperty("NVDBoundaryEpoch",boundarySession,64);
    OSNumber *gpu = OSDynamicCast(OSNumber,provider->getProperty("gpu-id")); if (!gpu) return false;
    NvKmsKapiAllocateDeviceParams params = {}; params.gpuId = gpu->unsigned32BitValue(); params.privateData = this; params.eventCallback = event;
    device = kms->allocateDevice(&params); if (!device || !kms->grabOwnership(device)) return false;
    NvKmsKapiDeviceResourcesInfo *resources = (NvKmsKapiDeviceResourcesInfo *)IOMalloc(sizeof(*resources));
    if (!resources) return false; bzero(resources,sizeof(*resources));
    bool ok = kms->getDeviceResourcesInfo(device,resources);NvKmsLUTCaps olutCaps={};
    if (ok) {
        alignment = resources->caps.pitchAlignment; heads = resources->numHeads;
        olutCaps=resources->lutCaps.olut;
    }
    IOFree(resources,sizeof(*resources));
    if (!ok || !heads || heads > 8 || !alignment || alignment > 4096 || (alignment & (alignment-1))) return false;
    if (!chooseExternal() || !listModes()) return false;
    gamma = new NvdGammaOutput;
    if(!gamma)return false;
    gamma->configure(kms,device,head,olutCaps,&events);
    // Firmware console writes can otherwise race RM's BAR1 mappings and corrupt
    // private VRAM. This is console handoff, never PCI aperture relocation.
    if(!getPlatform())return false;
    getPlatform()->setConsoleInfo(nullptr,kPEDisableScreen);
    if(!allocateBoot())return false;
    request = (NvKmsKapiRequestedModeSetConfig *)IOMalloc(sizeof(*request));
    reply = (NvKmsKapiModeSetReplyConfig *)IOMalloc(sizeof(*reply));
    return request && reply && applyBoot(current);
}

bool NvdFramebuffer::chooseExternal() {
    NvU32 count = 0; NvKmsKapiDisplay handles[NVKMS_KAPI_MAX_CONNECTORS*2] = {};
    if (!kms->getDisplays(device,&count,nullptr) || !count || count > sizeof(handles)/sizeof(handles[0]) ||
        !kms->getDisplays(device,&count,handles)) return false;
    NvKmsKapiDynamicDisplayParams *dynamic = (NvKmsKapiDynamicDisplayParams *)IOMalloc(sizeof(*dynamic));
    if (!dynamic) return false;
    bool found = false;
    for (unsigned i = 0; i < count && !found; ++i) {
        bzero(dynamic,sizeof(*dynamic)); dynamic->handle = handles[i];
        NvKmsKapiStaticDisplayInfo info = {}; NvKmsKapiConnectorInfo connector = {};
        if (!kms->getDynamicDisplayInfo(device,dynamic) || !dynamic->connected ||
            !kms->getStaticDisplayInfo(device,handles[i],&info) || info.internal || info.isDpMST || !info.headMask ||
            !kms->getConnectorInfo(device,info.connectorHandle,&connector)) continue;
        if (connector.type != NVKMS_CONNECTOR_TYPE_HDMI && connector.type != NVKMS_CONNECTOR_TYPE_DP &&
            connector.type != NVKMS_CONNECTOR_TYPE_USBC) continue;
        for (head = 0; head < heads && !(info.headMask & (1u<<head)); ++head) {}
        if (head >= heads) continue;
        display = handles[i]; connected = true;
        edidBytes = dynamic->edid.bufferSize;
        if (edidBytes > sizeof(edid)) edidBytes = sizeof(edid);
        bcopy(dynamic->edid.buffer,edid,edidBytes); found = true;
    }
    IOFree(dynamic,sizeof(*dynamic));
    if (found) { setProperty("IODisplayEDID",edid,edidBytes); note(NVD_DISPLAY_FOUND); }
    return found;
}

bool NvdFramebuffer::listModes() {
    modeCount = 0; current = 0; bool preferredSeen = false;
    for (unsigned i = 0; i < 256 && modeCount < MAX_MODES; ++i) {
        NvKmsKapiDisplayMode mode = {}; NvBool valid = NV_FALSE, preferred = NV_FALSE;
        int result = kms->getDisplayMode(device,display,i,&mode,&valid,&preferred); if (result < 0) break;
        const auto &t = mode.timings;
        if (!result || !valid || t.flags.interlaced || t.flags.doubleScan || !t.hVisible || !t.vVisible ||
            t.hVisible > 16384 || t.vVisible > 16384 || !t.pixelClockHz || !t.hTotal || !t.vTotal ||
            (uint64_t)((t.hVisible*4+alignment-1)&~(alignment-1))*t.vVisible > (64ull<<20)) continue;
        modes[modeCount] = mode;
        if (preferred && !preferredSeen) { current=modeCount; nativeW=t.hVisible; nativeH=t.vVisible; preferredSeen=true; }
        ++modeCount;
    }
    if (modeCount && !preferredSeen) { nativeW=modes[0].timings.hVisible; nativeH=modes[0].timings.vVisible; }
    return modeCount != 0;
}

bool NvdFramebuffer::allocateBoot() {
    for (unsigned i=0;i<modeCount;++i) {
        uint64_t size=(uint64_t)rowBytes(i)*modes[i].timings.vVisible; if(size>bootBytes)bootBytes=size;
    }
    NvKmsKapiAllocateMemoryParams params = {}; NvU8 compressed=0;
    params.layout=NvKmsSurfaceMemoryLayoutPitch;params.type=NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT;
    params.size=(bootBytes+65535)&~65535ull;params.useVideoMemory=NV_TRUE;params.compressible=&compressed;
    bootBytes=params.size;bootMemory=kms->allocateMemory(device,&params);
    if(!bootMemory || compressed || !kms->isContiguous(bootMemory) ||
        !kms->mapMemory(device,bootMemory,NVKMS_KAPI_MAPPING_TYPE_KERNEL,&bootMap) || !bootMap) return false;
    bootPhysical=physicalForVA(bootMap);if(!bootPhysical)return false;
    bool withinBar=false;
    for(IOService *node=getProvider();node;node=node->getProvider()) {
        IOPCIDevice *pci=OSDynamicCast(IOPCIDevice,node);if(!pci)continue;
        for(unsigned i=1;i<pci->getDeviceMemoryCount();++i) {
            IOMemoryDescriptor *range=pci->getDeviceMemoryWithIndex(i);if(!range)continue;
            uint64_t address=range->getPhysicalSegment(0,nullptr,kIOMemoryMapperNone),length=range->getLength();
            if(bootPhysical>=address && bootBytes<=length && bootPhysical-address<=length-bootBytes)withinBar=true;
        }
        break;
    }
    if(!withinBar)return false;
    // Verify the actual mapped allocation, rather than publishing a guessed BAR address.
    volatile uint32_t *word=(volatile uint32_t *)bootMap;uint32_t saved=*word;*word=0x72a53bc1;
    __asm__ __volatile__("sfence" ::: "memory");bool mapped=*word==0x72a53bc1;*word=saved;
    __asm__ __volatile__("sfence" ::: "memory");
    if(mapped) { bzero(bootMap,(size_t)bootBytes);__asm__ __volatile__("sfence" ::: "memory"); }
    return mapped;
}

bool NvdFramebuffer::start(IOService *provider) {
    if(!provider || provider->getProperty("fb-index")==nullptr)return false;
    OSNumber *index=OSDynamicCast(OSNumber,provider->getProperty("fb-index"));if(!index || index->unsigned32BitValue())return false;
    gate=IORecursiveLockAlloc();callbackLock=IOSimpleLockAlloc();callbackControl=IOLockAlloc();diagnosticControl=IOLockAlloc();
    if(!gate || !callbackLock || !callbackControl || !diagnosticControl)return false;
    nvd_log_init(&events);nvd_log_enable(&events,1);note(NVD_GPU_INIT_BEGIN);
    // Used only for parent/property discovery before IOService::start attaches us.
    if(!initialize(provider)) { IOLog("NVDisplayOnly: native HDMI/DP initialization failed; not registering framebuffer\n");return false; }
    setName("NVDisplayOnlyFramebuffer");setProperty("IOFBDependentID",0x4e56444f00000001ull,64);
    setProperty("IOFBDependentIndex",0ull,32);setProperty("IOFBMemorySize",bootBytes,64);
    if(!IOFramebuffer::start(provider)) { quarantineDevice();return false; }
    vblDelivery=IOInterruptEventSource::interruptEventSource(this,deliverVblank);
    if(!vblDelivery || !getWorkLoop() || getWorkLoop()->addEventSource(vblDelivery)!=kIOReturnSuccess) { quarantineDevice();return false; }
    vblDelivery->enable();
    serviceTimer=IOTimerEventSource::timerEventSource(this,service);
    if(!serviceTimer || !getWorkLoop() || getWorkLoop()->addEventSource(serviceTimer)!=kIOReturnSuccess) { quarantineDevice();return false; }
    kms->declareEventInterest(device,(1u<<NVKMS_EVENT_TYPE_DPY_CHANGED)|(1u<<NVKMS_EVENT_TYPE_DYNAMIC_DPY_CONNECTED));
    topology=NvdDisplayTopology::create(this);
    if(!topology) { IOLog("NVDisplayOnly: AGDC topology failed; refusing to advertise output services as ready\n");quarantineDevice();return false; }
    provider->setProperty("NVDTopologyReady",kOSBooleanTrue);
    serviceTimer->setTimeoutMS(100);provider->setProperty("NVDOutputReady",kOSBooleanTrue);
    note(NVD_GPU_INIT_END);return true;
}

bool NvdFramebuffer::stopEngine() {
    if(!engine)return true;
    for(unsigned i=0;i<120;++i) { if(engine->shutdown(bootSurface)) { engine->release();engine=nullptr;return true; } IOSleep(1); }
    quarantineDevice();IOLog("NVDisplayOnly: uncertain transfer/scanout; retaining all engine/device storage until reboot\n");return false;
}

bool NvdFramebuffer::applyBoot(unsigned index) {
    if(index>=modeCount || !stopEngine())return false;
    note(NVD_MODE_BEGIN,0,index+1);
    NvKmsKapiSurface *prior=bootSurface;NvKmsKapiCreateSurfaceParams params={};
    params.planes[0].memory=bootMemory;params.planes[0].pitch=rowBytes(index);
    params.width=modes[index].timings.hVisible;params.height=modes[index].timings.vVisible;params.format=NvKmsSurfaceMemoryFormatX8R8G8B8;
    NvKmsKapiSurface *surface=kms->createSurface(device,&params);if(!surface)return false;
    bzero(request,sizeof(*request));bzero(reply,sizeof(*reply));
    for(unsigned h=0;h<heads;++h) {
        request->headsMask|=1u<<h;auto &r=request->headRequestedConfig[h];
        r.flags.activeChanged=r.flags.displaysChanged=NV_TRUE;
        if(h!=head)continue;
        r.flags.modeChanged=NV_TRUE;r.modeSetConfig.bActive=NV_TRUE;r.modeSetConfig.numDisplays=1;
        r.modeSetConfig.displays[0]=display;r.modeSetConfig.mode=modes[index];r.modeSetConfig.colorFormat=3;
        r.modeSetConfig.olutFpNormScale=NVKMS_OLUT_FP_NORM_SCALE_DEFAULT;r.flags.olutFpNormScaleChanged=NV_TRUE;
        for(unsigned l=0;l<NVKMS_KAPI_LAYER_MAX;++l) { auto &layer=r.layerRequestedConfig[l];
            layer.config.csc.m[0][0]=layer.config.csc.m[1][1]=layer.config.csc.m[2][2]=0x10000;layer.flags.cscChanged=NV_TRUE;
        }
        auto &l=r.layerRequestedConfig[NVKMS_KAPI_LAYER_PRIMARY_IDX];l.config.surface=surface;
        l.config.srcWidth=l.config.dstWidth=(NvU16)params.width;l.config.srcHeight=l.config.dstHeight=(NvU16)params.height;
        l.config.compParams.compMode=NVKMS_COMPOSITION_BLENDING_MODE_OPAQUE;l.config.tearing=NV_FALSE;
        l.flags.surfaceChanged=l.flags.srcXYChanged=l.flags.srcWHChanged=l.flags.dstXYChanged=l.flags.dstWHChanged=NV_TRUE;
    }
    IOReturn colorResult = gamma ? gamma->stage(request->headRequestedConfig[head]) : kIOReturnSuccess;
    if(colorResult != kIOReturnSuccess) {
        kms->destroySurface(device,surface);note(NVD_MODE_END,colorResult);return false;
    }
    bool raw = kms->applyModeSetConfig(device,request,reply,NV_TRUE);
    bool accepted = gamma ? gamma->submitted(raw,(int)reply->flipResult) : raw && reply->flipResult==NV_KMS_FLIP_RESULT_SUCCESS;
    if(!accepted) {
        // A failed request is not treated as proof that the new surface is unused.
        quarantineDevice();note(NVD_MODE_END,kIOReturnIOError);return false;
    }
    bool latched=false;
    for(unsigned i=0;i<100;++i) { NvBool pending=NV_TRUE;
        if(!kms->getFlipPendingStatus(device,head,NVKMS_KAPI_LAYER_PRIMARY_IDX,&pending))break;
        if(!pending) { latched=true;break; }IOSleep(1);
    }
    if(!latched) { if(gamma)gamma->failed(kIOReturnTimeout);quarantineDevice();note(NVD_MODE_END,kIOReturnTimeout);return false; }
    if(gamma && !gamma->completed()) { quarantineDevice();note(NVD_MODE_END,kIOReturnIOError);return false; }
    if(gamma)gamma->publish(this);
    if(kms->framebufferConsoleDisabled)kms->framebufferConsoleDisabled(device);
    bootSurface=surface;if(prior)kms->destroySurface(device,prior);
    // Same-mode CPU/GPU handoff and resume keep the SAME aperture allocation
    // and geometry. Do not confuse the CE session epoch with its resource lease.
    if(!bootGeneration || current!=index)++bootGeneration;
    current=index;++epoch;
    dropSourceMaps();
    if(vblank)kms->unregisterVblankIntrCallback(device,head,vblank);
    vblank=kms->registerVblankIntrCallback(device,head,hardwareVblank,(NvU64)(uintptr_t)this);
    if(!vblank) { quarantineDevice();note(NVD_MODE_END,kIOReturnUnsupported);IOLog("NVDisplayOnly: hardware VBL callback unavailable; refusing this mode\n");return false; }
    engine=OSTypeAlloc(NvdOutputEngine);
    if(engine)engine->setYieldDiagnostics(yieldApi);
    if(engine)engine->setCeDiagnostics(ceApi);
    if(!engine || !engine->init() || !engine->configure(&rm,kms,device,head,display,&modes[current],rowBytes(current),epoch,&events)) {
        quarantineDevice();if(engine)engine->release();engine=nullptr;note(NVD_MODE_END,kIOReturnNoResources);return false;
    }
    OSDictionary *timing=OSDictionary::withCapacity(8);
    if(timing) {
        const auto &t=modes[current].timings;
        const char *keys[]={"width","height","pitch","pixelClockHz","hTotal","vTotal","epoch"};
        uint64_t values[]={t.hVisible,t.vVisible,rowBytes(current),t.pixelClockHz,t.hTotal,t.vTotal,epoch};
        for(unsigned i=0;i<7;++i) { OSNumber *value=OSNumber::withNumber(values[i],64);if(value) { timing->setObject(keys[i],value);value->release(); } }
        setProperty("NVDTiming",timing);timing->release();
    }
    note(NVD_MODE_END);return true;
}

IOReturn NvdFramebuffer::enableController() { return device && bootSurface && modeCount && !quarantine?kIOReturnSuccess:kIOReturnNotReady; }
IOReturn NvdFramebuffer::setDisplayMode(IODisplayModeID mode,IOIndex depth) {
    if(mode<=0 || (unsigned)mode>modeCount || depth)return kIOReturnUnsupportedMode;
    uint32_t gatePrior=lockGate(NVD_GATE_MODE);bool ok=powered && connected && !quarantine &&
        (((unsigned)mode-1==current && engine) || applyBoot((unsigned)mode-1));unlockGate(gatePrior);return ok?kIOReturnSuccess:kIOReturnError;
}
IOReturn NvdFramebuffer::getDisplayModes(IODisplayModeID *out) { if(!out)return kIOReturnBadArgument;for(unsigned i=0;i<modeCount;++i)out[i]=(IODisplayModeID)(i+1);return kIOReturnSuccess; }
IOReturn NvdFramebuffer::getCurrentDisplayMode(IODisplayModeID *mode,IOIndex *depth) { if(mode)*mode=(IODisplayModeID)(current+1);if(depth)*depth=0;return modeCount?kIOReturnSuccess:kIOReturnNotReady; }
IOReturn NvdFramebuffer::setStartupDisplayMode(IODisplayModeID mode,IOIndex depth) {
    return !depth && mode>0 && (unsigned)mode<=modeCount?kIOReturnSuccess:kIOReturnUnsupportedMode;
}
IOReturn NvdFramebuffer::connectFlags(IOIndex index,IODisplayModeID mode,IOOptionBits *out) {
    if(index || mode<=0 || (unsigned)mode>modeCount || !out)return kIOReturnBadArgument;
    IODisplayModeInformation info={};IOReturn status=getInformationForDisplayMode(mode,&info);
    if(status==kIOReturnSuccess)*out=info.flags;return status;
}
IOReturn NvdFramebuffer::setApertureEnable(IOPixelAperture aperture,IOOptionBits) {
    return aperture==kIOFBSystemAperture && bootMap && bootPhysical?kIOReturnSuccess:kIOReturnUnsupported;
}
bool NvdFramebuffer::copyLinkTiming(uint32_t *out,unsigned count) {
    uint32_t gatePrior=0;
    if(!out || count!=NVK5_TIMING_WORDS || !gate || !tryGate(NVD_GATE_TIMING,gatePrior))return false;
    bool valid=!__atomic_load_n(&stopping,__ATOMIC_ACQUIRE) && connected && powered && !quarantine && bootSurface && current<modeCount;
    if(valid) { const auto &t=modes[current].timings;
        uint32_t words[NVK5_TIMING_WORDS]={NVK5_TIMING_TAG,t.pixelClockHz,t.hVisible,t.hSyncStart,t.hSyncEnd,t.hTotal,
            t.vVisible,t.vSyncStart,t.vSyncEnd,t.vTotal,t.refreshRate,(uint32_t)t.flags.hSyncPos,(uint32_t)t.flags.vSyncPos};
        bcopy(words,out,sizeof(words)); }
    unlockGate(gatePrior);return valid;
}
IOReturn NvdFramebuffer::getInformationForDisplayMode(IODisplayModeID id,IODisplayModeInformation *out) {
    if(!out || id<=0 || (unsigned)id>modeCount)return kIOReturnUnsupportedMode;const auto &t=modes[(unsigned)id-1].timings;bzero(out,sizeof(*out));
    out->nominalWidth=t.hVisible;out->nominalHeight=t.vVisible;out->refreshRate=(UInt32)(((uint64_t)t.pixelClockHz<<16)/((uint64_t)t.hTotal*t.vTotal));
    out->maxDepthIndex=0;out->flags=kDisplayModeValidFlag|kDisplayModeSafeFlag|kDisplayModeAcceleratorBackedFlag;
    if((unsigned)id==current+1)out->flags|=kDisplayModeDefaultFlag;
    if(edidBytes>=128 && t.hVisible==nativeW && t.vVisible==nativeH)out->flags|=kDisplayModeValidForHiResFlag;
    return kIOReturnSuccess;
}
IOReturn NvdFramebuffer::getTimingInfoForDisplayMode(IODisplayModeID id,IOTimingInformation *out) {
    if(!out || id<=0 || (unsigned)id>modeCount)return kIOReturnUnsupportedMode;const auto &t=modes[(unsigned)id-1].timings;bzero(out,sizeof(*out));
    out->appleTimingID=kIOTimingIDInvalid;out->flags=kIODetailedTimingValid;auto &d=out->detailedInfo.v2;
    d.pixelClock=d.minPixelClock=d.maxPixelClock=t.pixelClockHz;
    d.horizontalActive=t.hVisible;d.horizontalBlanking=t.hTotal-t.hVisible;d.horizontalSyncOffset=t.hSyncStart-t.hVisible;d.horizontalSyncPulseWidth=t.hSyncEnd-t.hSyncStart;
    d.verticalActive=t.vVisible;d.verticalBlanking=t.vTotal-t.vVisible;d.verticalSyncOffset=t.vSyncStart-t.vVisible;d.verticalSyncPulseWidth=t.vSyncEnd-t.vSyncStart;
    d.horizontalSyncConfig=t.flags.hSyncPos?1:0;d.verticalSyncConfig=t.flags.vSyncPos?1:0;return kIOReturnSuccess;
}
IOReturn NvdFramebuffer::getPixelInformation(IODisplayModeID id,IOIndex depth,IOPixelAperture aperture,IOPixelInformation *out) {
    if(!out || id<=0 || (unsigned)id>modeCount || depth || aperture!=kIOFBSystemAperture)return kIOReturnUnsupportedMode;
    bzero(out,sizeof(*out));out->activeWidth=modes[(unsigned)id-1].timings.hVisible;out->activeHeight=modes[(unsigned)id-1].timings.vVisible;out->bytesPerRow=rowBytes((unsigned)id-1);
    out->bitsPerPixel=32;out->pixelType=kIORGBDirectPixels;out->componentCount=3;out->bitsPerComponent=8;
    out->componentMasks[0]=0xff0000;out->componentMasks[1]=0xff00;out->componentMasks[2]=0xff;strlcpy(out->pixelFormat,IO32BitDirectPixels,sizeof(out->pixelFormat));return kIOReturnSuccess;
}
IODeviceMemory *NvdFramebuffer::getApertureRange(IOPixelAperture aperture) { return aperture==kIOFBSystemAperture && bootPhysical ? IODeviceMemory::withRange(bootPhysical,bootBytes):nullptr; }
bool nvd_framebuffer_acquire(NvdFramebuffer *f,NvdFramebufferBacking &out) {
    out={};uint32_t gatePrior=0;
    if(!f || !f->gate || !f->tryGate(NVD_GATE_BACKING_ACQUIRE,gatePrior))return false;
    bool ok=!__atomic_load_n(&f->stopping,__ATOMIC_ACQUIRE) && f->powered && f->connected && !f->quarantine &&
        f->device && f->bootMemory && f->bootSurface && f->bootMap && f->bootGeneration &&
        f->current<f->modeCount && f->bootLeases!=UINT32_MAX;
    IODeviceMemory *d=ok?IODeviceMemory::withRange(f->bootPhysical,f->bootBytes):nullptr;
    if(d) {
        const auto &t=f->modes[f->current].timings;
        NvdFramebufferBacking s={(uintptr_t)f->bootMemory,(uintptr_t)d,f->bootGeneration,f->bootPhysical,f->bootBytes,t.hVisible,t.vVisible,f->rowBytes(f->current)};
        ok=nvd_framebuffer_backing_geometry(s) && d->getLength()==s.length;
        if(ok) { ++f->bootLeases;f->retain();out=s; }else d->release();
    }else ok=false;
    f->unlockGate(gatePrior);return ok;
}
bool nvd_framebuffer_valid(NvdFramebuffer *f,const NvdFramebufferBacking &s) {
    uint32_t gatePrior=0;
    if(!f || !f->gate || !f->tryGate(NVD_GATE_BACKING_VALID,gatePrior))return false;
    bool ok=nvd_framebuffer_backing_geometry(s) && f->bootLeases &&
        !__atomic_load_n(&f->stopping,__ATOMIC_ACQUIRE) && !f->quarantine && f->powered && f->connected &&
        s.allocation==(uintptr_t)f->bootMemory && s.physical==f->bootPhysical && s.length==f->bootBytes &&
        s.generation==f->bootGeneration && f->bootSurface && f->current<f->modeCount &&
        s.width==f->modes[f->current].timings.hVisible && s.height==f->modes[f->current].timings.vVisible && s.pitch==f->rowBytes(f->current);
    f->unlockGate(gatePrior);return ok;
}
void nvd_framebuffer_release(NvdFramebuffer *f,const NvdFramebufferBacking &s) {
    if(!f || !f->gate)return;
    uint32_t gatePrior=f->lockGate(NVD_GATE_BACKING_RELEASE);
    bool ok=f->bootLeases && s.allocation==(uintptr_t)f->bootMemory && s.physical==f->bootPhysical && s.length==f->bootBytes;
    if(ok)--f->bootLeases;else f->quarantineDevice();
    f->unlockGate(gatePrior);
    if(ok) { ((IOMemoryDescriptor *)s.descriptor)->release();f->release(); }
    else IOLog("NVDisplayOnly: framebuffer lease identity mismatch; retaining allocation until reboot\n");
}
IOReturn NvdFramebuffer::getAttribute(IOSelect selector,uintptr_t *value) {
    if(selector==kIOFBRedGammaScaleAttribute || selector==kIOFBGreenGammaScaleAttribute || selector==kIOFBBlueGammaScaleAttribute) {
        if(!value || !gate)return kIOReturnBadArgument;
        unsigned c=selector==kIOFBRedGammaScaleAttribute?0:selector==kIOFBGreenGammaScaleAttribute?1:2;
        uint32_t gatePrior=lockGate(NVD_GATE_GAMMA_GET);*value=gammaScale[c];unlockGate(gatePrior);return kIOReturnSuccess;
    }
    if(selector==kIOWindowServerActiveAttribute) {
        if(!value)return kIOReturnBadArgument;
        *value=__atomic_load_n(&windowServerState,__ATOMIC_ACQUIRE);return kIOReturnSuccess;
    }
    if(selector==kIOHardwareCursorAttribute) { if(value)*value=0;return kIOReturnSuccess; } // Software cursor is part of AMD's completed desktop frame.
    return IOFramebuffer::getAttribute(selector,value);
}
IOReturn NvdFramebuffer::setAttribute(IOSelect selector,uintptr_t value) {
    if(selector==kIOFBRedGammaScaleAttribute || selector==kIOFBGreenGammaScaleAttribute || selector==kIOFBBlueGammaScaleAttribute) {
        if(!gate || value>UINT32_MAX)return kIOReturnBadArgument;
        unsigned c=selector==kIOFBRedGammaScaleAttribute?0:selector==kIOFBGreenGammaScaleAttribute?1:2;
        uint32_t gatePrior=lockGate(NVD_GATE_GAMMA_SET);gammaScale[c]=value;
        NvdLogRecord r={};r.tick=mach_absolute_time();r.kind=NVD_GAMMA_SCALE;r.head=head;r.value0=c;r.value1=value;nvd_log_write(&events,r);
        unlockGate(gatePrior);return kIOReturnSuccess; // Remember, don't multiply already-scaled tables.
    }
    if(selector!=kIOWindowServerActiveAttribute)return IOFramebuffer::setAttribute(selector,value);
    int action=nvd_wsaa_action(value);IOReturn result=kIOReturnBadArgument;
    if(action!=NVD_WSAA_INVALID && gate) {
        uint32_t gatePrior=lockGate(NVD_GATE_WSAA);
        bool ready=!__atomic_load_n(&stopping,__ATOMIC_ACQUIRE) && !quarantine;
        if(ready) {
            if(action==NVD_WSAA_GPU)ready=powered && connected && topology &&
                ((engine && engine->accepting()) || (!engine && applyBoot(current)));
            else if(action==NVD_WSAA_CPU)ready=stopEngine(); // Real DMA drain and accepted boot-surface handoff.
        }
        uint32_t accepted=__atomic_load_n(&windowServerState,__ATOMIC_RELAXED);
        if(nvd_wsaa_ack(&accepted,value,ready)) {
            __atomic_store_n(&windowServerState,accepted,__ATOMIC_RELEASE);result=kIOReturnSuccess;
        } else result=kIOReturnNotReady;
        unlockGate(gatePrior);
    }
    // Called for access-state transitions, not on the frame producer hot path.
    IOLog("NVDisplayOnly: WindowServer access request %#lx -> %#x; accepted %#x\n",(unsigned long)value,result,__atomic_load_n(&windowServerState,__ATOMIC_ACQUIRE));
    note(NVD_WINDOWSERVER_STATE,result,value);return result;
}
IOReturn NvdFramebuffer::setGammaTable(UInt32 channels,UInt32 count,UInt32 width,void *data) {
    return setGammaTable(channels,count,width,data,true);
}
IOReturn NvdFramebuffer::setGammaTable(UInt32 channels,UInt32 count,UInt32 width,void *data,bool sync) {
    if(!gate)return kIOReturnNotReady;
    uint32_t gatePrior=lockGate(NVD_GATE_GAMMA_TRANSACTION);IOReturn result=kIOReturnNotReady;
    if(gamma && device && !quarantine && !__atomic_load_n(&stopping,__ATOMIC_ACQUIRE)) {
        result=gamma->save(channels,count,width,data,sync,!powered);
        if(result==kIOReturnSuccess && powered) {
            result=!connected?kIOReturnNotReady:engine?engine->applyGamma(gamma,bootSurface):gamma->update(display,modes[current],bootSurface);
            if(gamma->lease.uncertain)quarantineDevice();
        }
        gamma->finishRequest(result,!powered);gamma->publish(this);
        if(gamma->requests<=3 || result!=kIOReturnSuccess)
            IOLog("NVDisplayOnly: gamma request %llu: %u channels x %u entries x %u bits -> %#x; saved %llu, completed %llu, deferred %u, uncertain %u\n",
                gamma->requests,channels,count,width,result,gamma->desiredGeneration,gamma->lease.completedGeneration,!powered,gamma->lease.uncertain);
    }
    unlockGate(gatePrior);return result;
}
class IOAccelDisplayPipeGammaTable2 : public OSObject {
public:
    unsigned getTableCount() const; // Exported Darwin 24 integer getter, no FPU.
};
IOReturn NvdFramebuffer::transactionGamma(OSObject *object,uint64_t dirty) {
    IOReturn result=kIOReturnSuccess;unsigned count=0;size_t length=0;uint16_t *planar=nullptr;
    if(dirty & NVD_TRANSACTION_UNSUPPORTED_GAMMA)result=kIOReturnUnsupported; // Never claim unsupported pre/HDR stages applied.
    else if(!object) {
        uint16_t linear[2]={0,65535};result=setGammaTable(1,2,16,linear,true); // Explicit table removal restores identity.
    } else if(!object->metaCast("IOAccelDisplayPipeGammaTable2"))result=kIOReturnBadArgument;
    else {
        const void *data=nullptr;
        // Verified init/free/getTableCount/getTableEntry: data+0x10, byte length+0x18.
        // Transaction owns the immutable object for this entire synchronous call.
        bcopy((const uint8_t *)object+0x10,&data,sizeof(data));
        bcopy((const uint8_t *)object+0x18,&length,sizeof(length));
        if(data && length>=48 && length<=16+4096*16) {
            count=((IOAccelDisplayPipeGammaTable2 *)object)->getTableCount();
            if(count>=2 && count<=4096 && length==16+(size_t)count*16) {
                planar=(uint16_t *)IOMalloc((size_t)count*3*sizeof(*planar));
                result=!planar?kIOReturnNoMemory:!nvd_gamma_transaction_planar(planar,data,length,count)?kIOReturnBadArgument:
                    setGammaTable(3,count,16,planar,true);
            }else result=kIOReturnBadArgument;
        }else result=kIOReturnBadArgument;
    }
    if(planar)IOFree(planar,(size_t)count*3*sizeof(*planar));
    NvdLogRecord r={};r.tick=mach_absolute_time();r.kind=NVD_GAMMA_TRANSACTION;r.head=head;r.result=(int32_t)result;
    r.value0=dirty;r.value1=count;nvd_log_write(&events,r);return result;
}
IOReturn NvdFramebuffer::getAttributeForConnection(IOIndex index,IOSelect selector,uintptr_t *value) {
    if(index)return kIOReturnBadArgument;
    switch(selector) {
        case kConnectionEnable:case kConnectionCheckEnable:if(value)*value=connected;return kIOReturnSuccess;
        case kConnectionFlags:case kConnectionDisplayFlags:case kConnectionDisplayParameterCount:if(value)*value=0;return kIOReturnSuccess;
        case kConnectionColorModesSupported:case kConnectionColorMode:if(value)*value=1;return kIOReturnSuccess;
        case kConnectionColorDepthsSupported:case kConnectionControllerColorDepth:case kConnectionControllerDepthsSupported:if(value)*value=2;return kIOReturnSuccess;
        case kConnectionSupportsHLDDCSense:return edidBytes>=128?kIOReturnSuccess:kIOReturnUnsupported;
        default:return IOFramebuffer::getAttributeForConnection(index,selector,value);
    }
}
IOReturn NvdFramebuffer::getDDCBlock(IOIndex index,UInt32 block,IOSelect type,IOOptionBits,UInt8 *out,IOByteCount *size) {
    if(index || !connected || !out || !size || !block || type!=kIODDCBlockTypeEDID || block>edidBytes/128)return kIOReturnUnsupported;
    if(*size<128)return kIOReturnNoSpace;bcopy(edid+(block-1)*128,out,128);*size=128;return kIOReturnSuccess;
}

IOReturn NvdFramebuffer::registerForInterruptType(IOSelect type,IOFBInterruptProc proc,OSObject *target,void *ref,void **out) {
    Interrupt *entry=type==kIOFBVBLInterruptType?&vbl:type==kIOFBConnectInterruptType?&connect:nullptr;
    if(!entry || !out)return kIOReturnUnsupported;
    if(unregisterInterrupt(entry)!=kIOReturnSuccess)return kIOReturnBusy;
    IOLockLock(callbackControl);if(target)target->retain();
    IOInterruptState flags=IOSimpleLockLockDisableInterrupt(callbackLock);*entry={proc,target,ref,true,0};
    IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);IOLockUnlock(callbackControl);*out=entry;return kIOReturnSuccess;
}
IOReturn NvdFramebuffer::unregisterInterrupt(void *opaque) {
    if(opaque!=&vbl && opaque!=&connect)return kIOReturnBadArgument;auto *entry=(Interrupt *)opaque;
    IOLockLock(callbackControl);IOInterruptState flags=IOSimpleLockLockDisableInterrupt(callbackLock);
    entry->enabled=false;IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);
    for(unsigned i=0;i<1000;++i) {
        flags=IOSimpleLockLockDisableInterrupt(callbackLock);unsigned active=entry->active;
        if(!active) { OSObject *target=entry->target;*entry={};IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);
            IOLockUnlock(callbackControl);if(target)target->release();return kIOReturnSuccess; }
        IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);IOSleep(1);
    }
    IOLockUnlock(callbackControl);return kIOReturnBusy; // Keep the target reference while its callback still runs.
}
IOReturn NvdFramebuffer::setInterruptState(void *entry,UInt32 enabled) {
    if(entry!=&vbl && entry!=&connect)return kIOReturnBadArgument;
    IOInterruptState flags=IOSimpleLockLockDisableInterrupt(callbackLock);((Interrupt *)entry)->enabled=enabled!=0;
    IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);return kIOReturnSuccess;
}
bool NvdFramebuffer::deliver(Interrupt &entry,uint64_t *started) {
    IOInterruptState flags=IOSimpleLockLockDisableInterrupt(callbackLock);
    Interrupt callback=entry;bool call=!__atomic_load_n(&stopping,__ATOMIC_ACQUIRE) && entry.enabled && entry.proc;
    if(call)++entry.active;IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);
    if(call) { if(started)*started=mach_absolute_time();callback.proc(callback.target,callback.ref);flags=IOSimpleLockLockDisableInterrupt(callbackLock);
        --entry.active;IOSimpleLockUnlockEnableInterrupt(callbackLock,flags); }
    return call;
}
void NvdFramebuffer::hardwareVblank(NvU64 opaque,NvU64) {
    auto *me=(NvdFramebuffer *)(uintptr_t)opaque;
    IOInterruptState flags=IOSimpleLockLockDisableInterrupt(me->callbackLock);
    IOInterruptEventSource *delivery=__atomic_load_n(&me->stopping,__ATOMIC_ACQUIRE)?nullptr:me->vblDelivery;
    if(delivery) {
        uint64_t now=mach_absolute_time();if(!me->pendingVbl)me->firstVblTick=now;
        me->lastVblTick=now;++me->pendingVbl;++me->nativeCallbacks;
        __atomic_fetch_add(&me->vblObserved,1,__ATOMIC_RELAXED);
    }
    IOSimpleLockUnlockEnableInterrupt(me->callbackLock,flags);
    // Only enqueue from NVKMS. Never invoke the graphics family under an RM/KMS callback lock.
    if(delivery) { delivery->interruptOccurred(nullptr,nullptr,0);flags=IOSimpleLockLockDisableInterrupt(me->callbackLock);
        --me->nativeCallbacks;IOSimpleLockUnlockEnableInterrupt(me->callbackLock,flags); }
}
void NvdFramebuffer::deliverVblank(OSObject *owner,IOInterruptEventSource *,int count) {
    auto *me=(NvdFramebuffer *)owner;
    IOInterruptState state=IOSimpleLockLockDisableInterrupt(me->callbackLock);
    uint64_t pending=me->pendingVbl,first=me->firstVblTick,last=me->lastVblTick;
    me->pendingVbl=0;me->firstVblTick=me->lastVblTick=0;
    IOSimpleLockUnlockEnableInterrupt(me->callbackLock,state);
    uint64_t action=__atomic_add_fetch(&me->vblActions,1,__ATOMIC_RELAXED),started=0;
    bool delivered=me->deliver(me->vbl,&started);
    bool available=delivered && pending,valid=available && last>=first && started>=first && started>=last;
    uint64_t oldest=0,newest=0;
    if(valid) { absolutetime_to_nanoseconds(started-first,&oldest);absolutetime_to_nanoseconds(started-last,&newest); }
    if(available)nvd_timing_record(me->vblTiming,oldest,valid,true);
    if(!delivered)__atomic_fetch_add(&me->vblUndelivered,1,__ATOMIC_RELAXED);
    if(count>0)__atomic_fetch_add(&me->vblSignals,(uint64_t)count,__ATOMIC_RELAXED);
    bool skew=count<=0 || (uint64_t)count!=pending,batched=pending>1 || count>1;
    if(skew)__atomic_fetch_add(&me->vblSkew,1,__ATOMIC_RELAXED);
    if(batched)__atomic_fetch_add(&me->vblBatched,1,__ATOMIC_RELAXED);
    bool late=valid && oldest>=250000ull,sampled=!(action&31u);
    if(sampled || late || batched || skew || !available || !valid) {
        NvdLogRecord r={};r.tick=delivered?started:mach_absolute_time();r.session=me->boundarySession;
        r.head=me->head;r.frame=action;r.kind=NVD_VBL_DELIVERY;r.value0=oldest;r.value1=pending;
        r.flags=(available?NVD_BOUNDARY_AVAILABLE:0)|(available && !valid?NVD_BOUNDARY_CLOCK_INVALID:0)|
            (batched?NVD_BOUNDARY_BATCHED:0)|(skew?NVD_BOUNDARY_COUNT_SKEW:0)|
            (sampled?NVD_BOUNDARY_SAMPLED:0)|(late?NVD_BOUNDARY_LATE:0);
        nvd_log_write(&me->events,r);r.kind=NVD_VBL_SIGNALS;r.value0=(uint64_t)(int64_t)count;r.value1=newest;
        nvd_log_write(&me->events,r);
    }
}
void NvdFramebuffer::event(const NvKmsKapiEvent *event) { if(!event || !event->privateData)return;auto *me=(NvdFramebuffer *)event->privateData;__atomic_store_n(&me->changed,1,__ATOMIC_RELEASE); }
void NvdFramebuffer::service(OSObject *owner,IOTimerEventSource *timer) {
    auto *me=(NvdFramebuffer *)owner;if(__atomic_load_n(&me->stopping,__ATOMIC_ACQUIRE))return;
    me->sampleDeviceLink(); // No framebuffer capture gate held across the PCI config read.
    uint32_t gatePrior=0;
    if(me->tryGate(NVD_GATE_SERVICE,gatePrior)) {
        uint64_t frames=me->engine?me->engine->acceptedFrames():0;
        uint64_t transactions=__atomic_load_n(&me->displayTransactions,__ATOMIC_RELAXED);
        uint64_t now=mach_absolute_time(),elapsed=0;
        absolutetime_to_nanoseconds(now-me->publishedWorkerTick,&elapsed);
        if(me->engine && (!me->publishedWorkerTick || elapsed>=1000000000ull)) {
            me->engine->publishScheduling(me);me->publishBoundaries();me->publishedWorkerTick=now;
        }
        // Copy only under the real framebuffer gate: engine may be replaced.
        NvdSlowLinkRequest slow={};
        if(me->engine && __atomic_load_n(&me->events.enabled,__ATOMIC_ACQUIRE) && me->engine->copySlowLinkRequest(slow) &&
            (slow.frame!=me->seenSlowFrame || slow.session!=me->seenSlowSession)) {
            me->pendingLinkRequest=slow;me->seenSlowFrame=slow.frame;me->seenSlowSession=slow.session;
        }
        me->unlockGate(gatePrior);
        if(transactions!=me->publishedTransactions) {
            if(transactions && (!me->publishedTransactions || me->publishedTransactions==UINT64_MAX))IOLog("NVDisplayOnly: first desktop transaction reached native framebuffer\n");
            me->setProperty("NVDTransactions",transactions,64);me->publishedTransactions=transactions;
        }
        if(frames!=me->publishedFrames) { me->setProperty("NVDAcceptedFrames",frames,64);me->publishedFrames=frames; }
        if(frames && !me->guardCleared) {
            nvrm_guard_display_up("first native desktop frame accepted after full CE image validation");me->guardCleared=true;
            me->getProvider()->setProperty("NVDDesktopReady",kOSBooleanTrue);
            IOLog("NVDisplayOnly: first native desktop flip accepted (not a physical scanout timestamp)\n");
        }
    }
    if(__atomic_exchange_n(&me->changed,0,__ATOMIC_ACQ_REL)) {
        // No allocation, mode set or compositor callback executes in the NVKMS event callback.
        me->deliver(me->connect);
    }
    timer->setTimeoutMS(100);
}

void NvdFramebuffer::recordPipeline(unsigned kind,uint64_t operation,uint64_t tick,uint64_t a,uint64_t b,int result,unsigned flags) {
    NvdLogRecord r={};r.tick=tick;r.session=boundarySession;r.head=head;r.frame=operation;
    r.kind=kind;r.value0=a;r.value1=b;r.result=result;r.flags=flags;nvd_log_write(&events,r);
}
uint32_t NvdFramebuffer::lockGate(unsigned path) {
    IORecursiveLockLock(gate);return nvd_gate_enter(&gatePath,path);
}
bool NvdFramebuffer::tryGate(unsigned path,uint32_t &prior) {
    if(!IORecursiveLockTryLock(gate))return false;
    prior=nvd_gate_enter(&gatePath,path);return true;
}
void NvdFramebuffer::unlockGate(uint32_t prior) {
    nvd_gate_leave(&gatePath,prior);IORecursiveLockUnlock(gate);
}
void NvdFramebuffer::sampleDeviceLink() {
    uint64_t start=mach_absolute_time(),elapsed=0,requestAge=0;
    bool requested=pendingLinkRequest.frame && __atomic_load_n(&events.enabled,__ATOMIC_ACQUIRE);
    if(requested) {
        if(start<pendingLinkRequest.tick)requested=false;
        else { absolutetime_to_nanoseconds(start-pendingLinkRequest.tick,&requestAge);requested=requestAge<=1000000000ull; }
    }
    if(!requested)pendingLinkRequest={};
    if(linkHasSample && start>=linkSampleAt)absolutetime_to_nanoseconds(start-linkSampleAt,&elapsed);
    if(!nvd_link_sample_due(linkHasSample,start,linkSampleAt,elapsed,requested))return;
    linkSampleAt=start;linkHasSample=true;uint32_t raw=0;
    uint32_t result=ceApi.readLink?ceApi.readLink(ceApi.deviceContext,&raw):(uint32_t)NVD_LINK_NO_INTERFACE;
    uint64_t end=mach_absolute_time(),ns=0;bool valid=end>=start;
    if(valid)absolutetime_to_nanoseconds(end-start,&ns);
    nvd_timing_record(linkTiming,ns,valid,result==NVD_LINK_OK);
    linkResult=result;linkRaw=result==NVD_LINK_OK?raw:0;linkSampleTick=end;
    NvdLogRecord r={};r.tick=end;r.session=boundarySession;r.head=head;r.kind=NVD_DEVICE_LINK;
    r.value0=linkRaw;r.value1=ns;r.result=(int)result;
    r.flags=(result==NVD_LINK_OK?NVD_BOUNDARY_AVAILABLE:0)|(valid?0:NVD_BOUNDARY_CLOCK_INVALID);
    nvd_log_write(&events,r);
    if(requested) {
        bool ageValid=end>=pendingLinkRequest.tick;
        if(ageValid)absolutetime_to_nanoseconds(end-pendingLinkRequest.tick,&requestAge);
        r.session=pendingLinkRequest.session;r.frame=pendingLinkRequest.frame;r.kind=NVD_LINK_SAMPLE_CONTEXT;
        r.value0=boundarySession;r.value1=ageValid?requestAge:0;
        if(!ageValid)r.flags|=NVD_PIPELINE_CLOCK_INVALID;
        nvd_log_write(&events,r);pendingLinkRequest={};
    }
}
void NvdFramebuffer::recordSource(unsigned kind,uint64_t operation,uint64_t start,uint64_t end,int result) {
    uint64_t ns=0;bool valid=end>=start;if(valid)absolutetime_to_nanoseconds(end-start,&ns);
    nvd_timing_record(sourceTiming[kind==NVD_SOURCE_LOCK_CALL?0:1],ns,valid,result==0);
    NvdLogRecord r={};r.tick=end;r.session=boundarySession;r.head=head;r.frame=operation;r.kind=kind;
    r.value0=ns;r.result=result;r.flags=NVD_BOUNDARY_AVAILABLE|(valid?0:NVD_BOUNDARY_CLOCK_INVALID);
    nvd_log_write(&events,r);
}
void NvdFramebuffer::publishBoundaries() {
    const char *linkKeys[]={"NVDLinkReadCalls","NVDLinkReadTotalNs","NVDLinkReadMaxNs","NVDLinkReadSlowCalls",
        "NVDLinkReadFailures","NVDLinkReadInvalidClocks","NVDLinkLastResult","NVDLinkStatusRaw","NVDLinkAvailable","NVDLinkSampleTick"};
    uint64_t linkValues[]={linkTiming.calls,linkTiming.totalNs,linkTiming.maxNs,linkTiming.slow,
        linkTiming.failures,linkTiming.invalidClocks,linkResult,linkRaw,linkResult==NVD_LINK_OK,linkSampleTick};
    for(unsigned i=0;i<10;++i)if(linkValues[i]!=publishedLink[i] && setProperty(linkKeys[i],linkValues[i],64))publishedLink[i]=linkValues[i];
    const char *prefixes[]={"NVDSourceLock","NVDSourceCapture"};
    const char *suffixes[]={"Calls","TotalNs","MaxNs","SlowCalls","Failures","InvalidClocks"};
    for(unsigned i=0;i<2;++i) {
        auto &s=sourceTiming[i];uint64_t values[]={__atomic_load_n(&s.calls,__ATOMIC_RELAXED),__atomic_load_n(&s.totalNs,__ATOMIC_RELAXED),
            __atomic_load_n(&s.maxNs,__ATOMIC_RELAXED),__atomic_load_n(&s.slow,__ATOMIC_RELAXED),
            __atomic_load_n(&s.failures,__ATOMIC_RELAXED),__atomic_load_n(&s.invalidClocks,__ATOMIC_RELAXED)};
        for(unsigned j=0;j<6;++j)if(values[j]!=publishedSource[i][j]) {
            char key[64];snprintf(key,sizeof(key),"%s%s",prefixes[i],suffixes[j]);
            if(setProperty(key,values[j],64))publishedSource[i][j]=values[j];
        }
    }
    const char *keys[]={"NVDVblObserved","NVDVblActions","NVDVblSignals","NVDVblBatchedActions","NVDVblCountSkew",
        "NVDVblUndelivered","NVDVblTimedDeliveries","NVDVblTotalDelayNs","NVDVblMaxDelayNs","NVDVblLateDeliveries","NVDVblInvalidClocks"};
    uint64_t values[]={__atomic_load_n(&vblObserved,__ATOMIC_RELAXED),__atomic_load_n(&vblActions,__ATOMIC_RELAXED),
        __atomic_load_n(&vblSignals,__ATOMIC_RELAXED),__atomic_load_n(&vblBatched,__ATOMIC_RELAXED),
        __atomic_load_n(&vblSkew,__ATOMIC_RELAXED),__atomic_load_n(&vblUndelivered,__ATOMIC_RELAXED),
        __atomic_load_n(&vblTiming.calls,__ATOMIC_RELAXED),__atomic_load_n(&vblTiming.totalNs,__ATOMIC_RELAXED),
        __atomic_load_n(&vblTiming.maxNs,__ATOMIC_RELAXED),__atomic_load_n(&vblTiming.slow,__ATOMIC_RELAXED),
        __atomic_load_n(&vblTiming.invalidClocks,__ATOMIC_RELAXED)};
    for(unsigned i=0;i<11;++i)if(values[i]!=publishedVbl[i] && setProperty(keys[i],values[i],64))publishedVbl[i]=values[i];
}
bool NvdFramebuffer::capture(IOSurface *surface,const NvdHostSource &preparedSource,uint64_t transactionOperation) {
    uint64_t captureStart=mach_absolute_time();
    uint64_t op=nvd_boot_enter(NVD_B_CAPTURE,0,preparedSource.id,preparedSource.width,preparedSource.height);
    if(transactionOperation)recordPipeline(NVD_TRANSACTION_SOURCE,transactionOperation,captureStart,op,0);
    auto finish=[&](bool ok,NvdBootReason reason,uint64_t a=0,uint64_t b=0) {
        recordSource(NVD_SOURCE_CAPTURE,op,captureStart,mach_absolute_time(),ok?0:(int)reason);
        nvd_boot_record(op,NVD_B_CAPTURE,true,NVD_D_BOOL,ok,reason,0,preparedSource.id,a,b);return ok;
    };
    if(!surface || surface->getPixelFormat()!=0x42475241u)return finish(false,NVD_R_FORMAT);
    // The family has waited its producer barrier by performTransaction. CPU
    // access still needs IOSurface cache synchronization; IOMD::prepare alone
    // pins pages and does not wait for AMD to finish writing them.
    unsigned seed=0;
    uint64_t lockStart=mach_absolute_time();
    IOReturn lockResult=surface->lockSurface(1,&seed);
    uint64_t lockEnd=mach_absolute_time();recordSource(NVD_SOURCE_LOCK_CALL,op,lockStart,lockEnd,(int)lockResult);
    nvd_boot_record(op,NVD_B_SURFACE_LOCK,true,NVD_D_IOR,lockResult,NVD_R_SURFACE_LOCK,0,preparedSource.id,seed);
    if(lockResult!=kIOReturnSuccess)return finish(false,NVD_R_SURFACE_LOCK);
    auto unlock=[&]() {
        IOReturn result=surface->unlockSurface(1,nullptr);
        nvd_boot_record(op,NVD_B_SURFACE_UNLOCK,true,NVD_D_IOR,result,NVD_R_SURFACE_UNLOCK,0,preparedSource.id);return result;
    };
    auto *descriptor=surface->getMemoryDescriptor();
    NvdHostSource actual={(uintptr_t)surface,(uintptr_t)descriptor,surface->getWidth(),surface->getHeight(),
        surface->getBytesPerRow(),descriptor?descriptor->getLength():0,surface->getSurfaceID(),surface->getPixelFormat()};
    if(!nvd_host_source_valid(&actual) || !nvd_host_source_same(&actual,&preparedSource)) {
        unlock();return finish(false,NVD_R_IDENTITY,actual.id,actual.pitch);
    }
    uint32_t gatePrior=0;
    if(!tryGate(NVD_GATE_CAPTURE,gatePrior)) {
        uint32_t observed=__atomic_load_n(&gatePath,__ATOMIC_ACQUIRE);
        recordPipeline(NVD_CAPTURE_GATE_BUSY,op,mach_absolute_time(),observed,0,NVD_R_GATE_BUSY,
            observed?NVD_PIPELINE_AVAILABLE:0);
        unlock();return finish(false,NVD_R_GATE_BUSY);
    }bool ok=false;
    NvdBootReason reason=NVD_R_OUTPUT_STATE;
    const auto &timing=modes[current].timings;uint64_t bytes=(uint64_t)rowBytes(current)*timing.vVisible;
    if(!__atomic_load_n(&stopping,__ATOMIC_ACQUIRE) && powered && connected && !quarantine && engine && surface->getWidth()==timing.hVisible &&
        surface->getHeight()==timing.vVisible && surface->getBytesPerRow()==rowBytes(current)) {
        IOMemoryDescriptor *memory=surface->getMemoryDescriptor();IOMemoryMap *map=nullptr;unsigned id=surface->getSurfaceID();
        reason=NVD_R_MAP;
        for(auto &source:sourceMaps)if(source.memory==memory && source.id==id)map=source.map;
        if(!map && memory && memory->getLength()>=bytes) {
            IOReturn prepareResult=memory->prepare(kIODirectionOut);
            nvd_boot_record(op,NVD_B_SOURCE_MAP,true,NVD_D_IOR,prepareResult,NVD_R_MEMORY_PREPARE,0,id,bytes);
            if(prepareResult==kIOReturnSuccess) {
                map=memory->map(kIOMapReadOnly);
                nvd_boot_record(op,NVD_B_SOURCE_MAP,true,NVD_D_PRESENCE,map!=nullptr,NVD_R_MAP,0,id,bytes);
                if(map) { auto &source=sourceMaps[nextMap++%4];
                    if(source.map)source.map->release();if(source.memory) { source.memory->complete(kIODirectionOut);source.memory->release(); }
                    memory->retain();source={id,memory,map};
                } else memory->complete(kIODirectionOut);
            } else reason=NVD_R_MEMORY_PREPARE;
        } else if(!map)reason=NVD_R_MEMORY_LENGTH;
        if(map) {
            if(map->getLength()>=bytes) { ok=engine->capture((const void *)map->getVirtualAddress(),bytes,op,boundarySession);reason=ok?NVD_R_NONE:NVD_R_SNAPSHOT; }
            else reason=NVD_R_MAP_LENGTH;
        }
    } else if(!__atomic_load_n(&stopping,__ATOMIC_ACQUIRE) && powered && connected && !quarantine && engine)reason=NVD_R_MODE;
    unlockGate(gatePrior);
    IOReturn unlockResult=unlock();
    return finish(unlockResult==kIOReturnSuccess && ok,unlockResult==kIOReturnSuccess?reason:NVD_R_SURFACE_UNLOCK,bytes,actual.pitch);
}
void NvdFramebuffer::dropSourceMaps() { for(auto &source:sourceMaps) { if(source.map)source.map->release();if(source.memory) { source.memory->complete(kIODirectionOut);source.memory->release(); }source={}; } }
IOReturn NvdFramebuffer::callPlatformFunction(const OSSymbol *name,bool wait,void *a,void *b,void *c,void *d) {
    if(name && name->isEqualTo("NVRMGpuPower")) {
        uint32_t gatePrior=lockGate(NVD_GATE_POWER);powered=(uintptr_t)a==1;bool ok=true;
        if(!powered) { note(NVD_SLEEP);ok=stopEngine();dropSourceMaps(); }
        else { note(NVD_WAKE);ok=applyBoot(current); }
        unlockGate(gatePrior);return ok?kIOReturnSuccess:kIOReturnBusy;
    }
    return IOFramebuffer::callPlatformFunction(name,wait,a,b,c,d);
}
void NvdFramebuffer::releaseBoot() {
    if(bootLeases) { quarantineDevice();return; }
    if(bootSurface) { kms->destroySurface(device,bootSurface);bootSurface=nullptr; }
    if(bootMap) { kms->unmapMemory(device,bootMemory,NVKMS_KAPI_MAPPING_TYPE_KERNEL,bootMap);bootMap=nullptr; }
    if(bootMemory) { kms->freeMemory(device,bootMemory);bootMemory=nullptr; }
}
void NvdFramebuffer::stop(IOService *provider) {
    __atomic_store_n(&stopping,true,__ATOMIC_RELEASE);if(serviceTimer) { serviceTimer->cancelTimeout();getWorkLoop()->removeEventSource(serviceTimer);OSSafeReleaseNULL(serviceTimer); }
    if(topology) {
        if(topology->terminate(kIOServiceRequired|kIOServiceSynchronous))OSSafeReleaseNULL(topology);
        else quarantineDevice();
    }
    if(vblank) { kms->unregisterVblankIntrCallback(device,head,vblank);vblank=nullptr; }
    for(unsigned i=0;i<1000;++i) { IOInterruptState flags=IOSimpleLockLockDisableInterrupt(callbackLock);unsigned active=nativeCallbacks;
        IOSimpleLockUnlockEnableInterrupt(callbackLock,flags);if(!active)break;if(i==999) { quarantineDevice();return; }IOSleep(1); }
    if(vblDelivery) { vblDelivery->disable();getWorkLoop()->removeEventSource(vblDelivery);OSSafeReleaseNULL(vblDelivery); }
    if(device)kms->declareEventInterest(device,0);
    uint32_t gatePrior=lockGate(NVD_GATE_STOP);bool safe=stopEngine();dropSourceMaps();unlockGate(gatePrior);
    unregisterInterrupt(&vbl);unregisterInterrupt(&connect);
    if(!safe || bootSurface || bootLeases)quarantineDevice(); // Active console scanout / retained lease is never freed during stop.
    IOFramebuffer::stop(provider);
}
void NvdFramebuffer::free() {
    if(bootLeases) { quarantineDevice();return; }
    if(!quarantine && gamma && !gamma->releaseStorage()) { quarantineDevice();return; }
    if(!quarantine) { if(device) { releaseBoot();kms->releaseOwnership(device);kms->freeDevice(device);device=nullptr; }delete gamma;gamma=nullptr; }
    if(request)IOFree(request,sizeof(*request));if(reply)IOFree(reply,sizeof(*reply));if(gate)IORecursiveLockFree(gate);
    if(callbackLock)IOSimpleLockFree(callbackLock);if(callbackControl)IOLockFree(callbackControl);
    if(diagnosticControl)IOLockFree(diagnosticControl);
    IOFramebuffer::free();
}
