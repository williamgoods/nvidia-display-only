#include "display-topology.h"
#include "display-controller.h"
#include "topology-wire.h"
#include "agdc-timing-wire.h"
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Winconsistent-missing-override"
#include <IOKit/pci/IOPCIDevice.h>
#pragma clang diagnostic pop
OSDefineMetaClassAndStructors(NvdDisplayTopology,AppleGraphicsDeviceControl)

NvdDisplayTopology *NvdDisplayTopology::create(NvdFramebuffer *fb) {
    if(!fb)return nullptr;IOPCIDevice *device=nullptr;
    for(IOService *node=fb->getProvider();node && !device;node=node->getProvider())device=OSDynamicCast(IOPCIDevice,node);
    if(!device || device->configRead16(0)!=0x10de || device->getProperty("NVDCoreOwned")!=kOSBooleanTrue)return nullptr;
    auto *control=OSTypeAlloc(NvdDisplayTopology);if(!control)return nullptr;
    if(!control->init()) { control->release();return nullptr; }
    fb->retain();control->framebuffer=fb;control->pci=device;
    if(!control->attach(device)) { control->release();return nullptr; }
    if(!control->start(device)) { control->detach(device);control->release();return nullptr; }
    IOLog("NVDisplayOnly: AGDC single-output topology started; desktop mapping still requires real client queries and frames\n");
    return control;
}
void NvdDisplayTopology::free() { OSSafeReleaseNULL(framebuffer);AppleGraphicsDeviceControl::free(); }
void NvdDisplayTopology::note(unsigned long command,IOReturn status) {
    if(OSIncrementAtomic(&logged)<32)IOLog("NVDisplayOnly: AGDC query %#lx -> %#x\n",command,status);
}
IOReturn NvdDisplayTopology::vendor_doDeviceAttribute(unsigned int command,unsigned long *in,unsigned long inBytes,
        unsigned long *out,unsigned long *outBytes,IOExternalMethodArguments *) {
    IOReturn status=kIOReturnUnsupported;
    if(command==1) {
        if(!out || !outBytes || *outBytes!=sizeof(NvdVendorInfo))status=kIOReturnBadArgument;
        else { auto *v=(NvdVendorInfo *)out;bzero(v,sizeof(*v));v->version=0x30000;
            strlcpy(v->vendor,"NVIDIA",sizeof(v->vendor));v->vendorID=0x10de;v->vendorClass=2;status=kIOReturnSuccess; }
    } else if(command==0x980) {
        status=outBytes && nvd_topology_fill((NvdTopologyInfo *)out,*outBytes,(uint64_t)pci,(uint64_t)framebuffer)?kIOReturnSuccess:kIOReturnBadArgument;
    } else if(command==NVK5_CMD_LINKCONFIG || command==NVK5_CMD_FBCAPEX) {
        uint32_t timing[NVK5_TIMING_WORDS]={};
        if(!framebuffer || !framebuffer->copyLinkTiming(timing,NVK5_TIMING_WORDS))status=kIOReturnNotReady;
        else { int why=0;
            int answer=nvk5_answer(command,in,inBytes,out,outBytes?*outBytes:0,timing,sizeof(timing),&why);
            status=answer>0?kIOReturnSuccess:answer==NVK5_R_BADARG?kIOReturnBadArgument:answer==NVK5_R_NOTFOUND?kIOReturnNotFound:kIOReturnUnsupported; }
    }
    note(command,status);return status;
}
