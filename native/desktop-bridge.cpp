/* macOS 15 x86_64 display-pipe adapter. This is NOT a rendering accelerator:
 * there is no MetalPluginName, GL bundle, GPU context, GPU VA map or app RM client.
 * The family still requires vendor factory slots to obtain a desktop display pipe.
 * Unsupported factories return NULL; no fake 3D/compute/video objects are made.
 */
#include "display-controller.h"
#include <mach/mach_time.h>
extern "C" void absolutetime_to_nanoseconds(uint64_t,uint64_t *);
#include "version.h"
#include "gamma-transaction.h"
#include "IOGraphicsAccelerator2.h"
#include "IOAccelEventMachineFast2.h"
#include "IOAccelLegacyDisplayMachine.h"
#include "IOAccelLegacyDisplayPipe.h"
#include <IOKit/IORangeAllocator.h>
#include "IOAccelTask.h"
#include "IOAccelSysMemory.h"
#include "IOAccelResource2.h"
#include "IOAccelMemoryMap.h"
#include "host-resource.h"
#include <IOKit/IOUserClient.h>
#include <mach/kmod.h>
#include <sys/kauth.h>
#include "nvrm_off.h"
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Winconsistent-missing-override"
#include <IOKit/pci/IOPCIDevice.h>
#pragma clang diagnostic pop
extern "C" { extern int version_major; }
enum { NVD_NEEDS_SURFACE,NVD_NEEDS_VIDMEM,NVD_NEEDS_GL,NVD_NEEDS_CL,NVD_NEEDS_2D,NVD_NEEDS_VIDEO,NVD_NEEDS_GPUVA,NVD_NEEDS_GPUMAP };
static uint32_t unavailableRequests=0;
static void noteUnavailable(unsigned kind) {
    uint32_t bit=1u<<kind;
    if(!(__atomic_fetch_or(&unavailableRequests,bit,__ATOMIC_RELAXED)&bit))
        IOLog("NVDisplayOnly: display family requested unsupported object kind %u (surface=0 vidmem=1 GL=2 CL=3 2D=4 video=5 GPUVA=6 GPUmap=7)\n",kind);
}

class NvdFramebufferClaim : public IOService {
    OSDeclareDefaultStructors(NvdFramebufferClaim)
public:
    IOService *probe(IOService *provider,SInt32 *score) override {
        if(version_major!=24 || nvrm_driver_off())return nullptr;
        auto *pci=OSDynamicCast(IOPCIDevice,provider);
        if(!pci || pci->configRead16(0)!=0x10de || pci->configRead8(0x0b)!=3)return nullptr;
        return IOService::probe(provider,score);
    }
};
OSDefineMetaClassAndStructors(NvdFramebufferClaim,IOService)

class IOAccelDisplayPipeTransaction2 : public OSObject {
public:
    unsigned getTransactionID() const; // Verified exported Darwin 24 method.
    IOSurface *getPlaneIOSurface(unsigned,unsigned) const;
    OSObject *getPlaneResource(unsigned,unsigned) const;
    uint64_t getTransactionDirtyBits() const;
    OSObject *getPipePostGammaTable() const;
};
class NvdBridge;
class NvdHostEvents : public IOAccelEventMachineFast2 {
    OSDeclareDefaultStructors(NvdHostEvents)
public:
    NvdBridge *owner = nullptr;
    void writeStamp(int,vendevtCommandRec *,unsigned) override;
    // No vendor GPU command queues or GPU barriers are advertised/admitted.
    void prepareBarrier(vendevtBarrierRec *) override {}
    void completeBarrier(vendevtBarrierRec *) override {}
    void writeBarrierElement(vendevtBarrierRec *,int,unsigned) override {}
    bool checkGPUProgress() override { return true; } // The family has zero GPU channels on this adapter.
    bool checkChannelProgress(int) override { return true; }
    void *eventTimeout(int) override { return nullptr; }
};
OSDefineMetaClassAndStructors(NvdHostEvents,IOAccelEventMachineFast2)
class NvdHostTask : public IOAccelTask {
    OSDeclareDefaultStructors(NvdHostTask)
public:
    uint64_t diagnosticIdentity=0;
    uint64_t diagnosticId() { return nvd_boot_identity(&diagnosticIdentity); }
    bool init(IOGraphicsAccelerator2 *a,unsigned index,IORangeAllocator **ranges) override {
        uint64_t op=nvd_boot_enter(NVD_B_TASK_INIT,diagnosticId(),0,index);
        bool ok=IOAccelTask::init(a,index,ranges);
        nvd_boot_record(op,NVD_B_TASK_INIT,true,NVD_D_BOOL,ok,NVD_R_BASE_INIT,diagnosticId());return ok;
    }
    unsigned long long allocate(const IOAccelMemoryMap *) override { noteUnavailable(NVD_NEEDS_GPUVA);return 0; } // No fabricated GPU address.
    void deallocate(const IOAccelMemoryMap *,unsigned long long) override {}
};
OSDefineMetaClassAndStructors(NvdHostTask,IOAccelTask)
class NvdHostMemory : public IOAccelSysMemory { OSDeclareDefaultStructors(NvdHostMemory) };
OSDefineMetaClassAndStructors(NvdHostMemory,IOAccelSysMemory)
class NvdHostMap : public IOAccelMemoryMap {
    OSDeclareDefaultStructors(NvdHostMap)
public:
    bool commitIntoGPUPageTable() override { noteUnavailable(NVD_NEEDS_GPUMAP);return false; }
    void releaseFromGPUPageTable() override {}
    bool updateGPUPageTable() override { return false; }
};
OSDefineMetaClassAndStructors(NvdHostMap,IOAccelMemoryMap)
class NvdDisplayMachine : public IOAccelLegacyDisplayMachine {
    OSDeclareDefaultStructors(NvdDisplayMachine)
public:
    NvdBridge *owner = nullptr;
    bool displayModeWillChange() override { return true; }
    bool displayModeDidChange() override;
};
OSDefineMetaClassAndStructors(NvdDisplayMachine,IOAccelLegacyDisplayMachine)
class NvdDisplayPipe : public IOAccelLegacyDisplayPipe {
    OSDeclareDefaultStructors(NvdDisplayPipe)
public:
    NvdFramebuffer *framebuffer = nullptr;
    IOGraphicsAccelerator2 *accelerator = nullptr;
    bool consumingSource = false;
    uint64_t diagnosticIdentity=0;
    uint64_t diagnosticId() { return nvd_boot_identity(&diagnosticIdentity); }
    bool init(IOGraphicsAccelerator2 *a,IOAccelDisplayMachine *m,IOFramebuffer *f,unsigned index) override {
        uint64_t op=nvd_boot_enter(NVD_B_PIPE_INIT,diagnosticId(),0,index);
        accelerator=a;framebuffer=OSDynamicCast(NvdFramebuffer,f);
        bool ok=framebuffer && !index && IOAccelLegacyDisplayPipe::init(a,m,f,index);
        nvd_boot_record(op,NVD_B_PIPE_INIT,true,NVD_D_BOOL,ok,NVD_R_BASE_INIT,diagnosticId(),0,index);return ok;
    }
    OSObject *newDisplayPipeTransaction() override {
        uint64_t op=nvd_boot_enter(NVD_B_TRANSACTION_NEW,diagnosticId());
        OSObject *transaction=IOAccelLegacyDisplayPipe::newDisplayPipeTransaction();
        nvd_boot_record(op,NVD_B_TRANSACTION_NEW,true,NVD_D_PRESENCE,transaction!=nullptr,NVD_R_DELEGATED,diagnosticId());return transaction;
    }
    IOAccelMemory *initFramebufferResource(unsigned index,IOAccelResource2 *r) override {
        uint64_t op=nvd_boot_enter(NVD_B_FB_MEMORY_INIT,diagnosticId(),0,index,r!=nullptr);
        NvdFramebufferMemory *m=nullptr;
        if(!index && framebuffer && OSDynamicCast(NvdHostResource,r)) {
            m=OSTypeAlloc(NvdFramebufferMemory);
            if(m && !m->initBacking(accelerator,r,framebuffer)) { m->release();m=nullptr; }
        }
        nvd_boot_record(op,NVD_B_FB_MEMORY_INIT,true,NVD_D_PRESENCE,m!=nullptr,m?NVD_R_NONE:NVD_R_BACKING,diagnosticId(),m?m->diagnosticId():0);
        return m;
    }
    IOReturn validateTransaction(IOAccelDisplayPipeTransaction2 *t) override {
        uint64_t op=nvd_boot_enter(NVD_B_VALIDATE,diagnosticId(),t?t->getTransactionID():0);
        IOReturn result=t?kIOReturnSuccess:kIOReturnBadArgument;
        nvd_boot_record(op,NVD_B_VALIDATE,true,NVD_D_IOR,result,NVD_R_NONE,diagnosticId(),t?t->getTransactionID():0);return result;
    }
    IOReturn performTransaction(IOAccelDisplayPipeTransaction2 *t) override {
        uint64_t started=mach_absolute_time();
        unsigned transaction=t?t->getTransactionID():0;
        uint64_t op=nvd_boot_enter(NVD_B_PERFORM,diagnosticId(),transaction);
        if(framebuffer)framebuffer->recordPipeline(NVD_TRANSACTION_BEGIN,op,started,transaction,0,0,
            t?NVD_PIPELINE_AVAILABLE:0);
        auto finish=[&](IOReturn result,NvdBootReason reason,uint64_t resource=0,uint64_t source=0) {
            uint64_t ended=mach_absolute_time(),ns=0;bool valid=ended>=started;
            if(valid)absolutetime_to_nanoseconds(ended-started,&ns);
            if(framebuffer)framebuffer->recordPipeline(NVD_TRANSACTION_END,op,ended,ns,reason,(int)result,
                NVD_PIPELINE_AVAILABLE|(valid?0:NVD_PIPELINE_CLOCK_INVALID));
            nvd_boot_record(op,NVD_B_PERFORM,true,NVD_D_IOR,result,reason,diagnosticId(),transaction,resource,source);return result;
        };
        if(!t || !framebuffer)return finish(kIOReturnNotAttached,NVD_R_NOT_ATTACHED);
        framebuffer->transactionArrived();
        bool expected=false;
        if(!__atomic_compare_exchange_n(&consumingSource,&expected,true,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))return finish(kIOReturnBusy,NVD_R_BUSY);
        uint64_t dirty=t->getTransactionDirtyBits();
        if(dirty & (NVD_TRANSACTION_POST_GAMMA|NVD_TRANSACTION_UNSUPPORTED_GAMMA)) {
            IOReturn color=framebuffer->transactionGamma(t->getPipePostGammaTable(),dirty);
            if(color!=kIOReturnSuccess) { __atomic_store_n(&consumingSource,false,__ATOMIC_RELEASE);return finish(color,NVD_R_FORMAT); }
        }
        IOSurface *surface=t->getPlaneIOSurface(0,0);
        if(!surface && !t->getPlaneResource(0,0)) { __atomic_store_n(&consumingSource,false,__ATOMIC_RELEASE);return finish(kIOReturnSuccess,NVD_R_ABSENT); }
        auto *resource=OSDynamicCast(NvdHostResource,t->getPlaneResource(0,0));
        // capture() returns only after the immutable driver-owned snapshot is
        // complete. The producer surface is never accessed by the async worker.
        NvdHostSource source={};
        NvdBootReason reason=!surface?NVD_R_NO_SURFACE:!resource?NVD_R_NO_RESOURCE:NVD_R_NONE;
        bool copied=surface && resource && resource->sourceFor(surface,source,&reason) && framebuffer->capture(surface,source,op);
        if(!copied && reason==NVD_R_NONE)reason=NVD_R_SNAPSHOT;
        __atomic_store_n(&consumingSource,false,__ATOMIC_RELEASE);
        return finish(copied?kIOReturnSuccess:kIOReturnNotReady,reason,resource?resource->diagnosticId():0,source.id);
    }
    // This is source-consumption completion, never a GPU/scanout fence. Every
    // successful perform returns only after its owned snapshot is complete;
    // failed performs retain no source. Validation of a newer transaction must
    // never reset completion of an older one and hold its source indefinitely.
    bool isTransactionComplete(IOAccelDisplayPipeTransaction2 *t) override { return t && !__atomic_load_n(&consumingSource,__ATOMIC_ACQUIRE); }
};
OSDefineMetaClassAndStructors(NvdDisplayPipe,IOAccelLegacyDisplayPipe)

class NvdBridge : public IOGraphicsAccelerator2 {
    OSDeclareDefaultStructors(NvdBridge)
public:
    IOBufferMemoryDescriptor *stamps=nullptr;IORangeAllocator *ranges[32]={};
    NvdDisplayMachine *machine=nullptr;NvdFramebuffer *framebuffer=nullptr;
    IONotifier *notification=nullptr;IOLock *state=nullptr;IORecursiveLock *registration=nullptr;
    bool registered=false;
    uint32_t clientOpenCount=0;
    uint64_t getStampMemory(unsigned *count) override {
        IOLockLock(state);
        if(!stamps) {
            auto *memory=IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,kIODirectionInOut,16384,4096);
            if(memory && memory->prepare()==kIOReturnSuccess) { bzero(memory->getBytesNoCopy(),16384);stamps=memory; }
            else if(memory)memory->release();
        }
        if(count)*count=stamps?4096:0;uint64_t result=(uint64_t)stamps;IOLockUnlock(state);return result;
    }
    OSObject *newEventMachine() override { auto *events=OSTypeAlloc(NvdHostEvents);if(events)events->owner=this;return events; }
    OSObject *newTask() {
        uint64_t op=nvd_boot_enter(NVD_B_TASK_NEW);
        IOLockLock(state);bool ready=true;
        for(auto &range:ranges)if(!range) { range=IORangeAllocator::withRange(1ull<<40,4096);if(!range) { ready=false;break; }range->allocateRange(0,0x100000); }
        IOLockUnlock(state);if(!ready) { nvd_boot_record(op,NVD_B_TASK_NEW,true,NVD_D_PRESENCE,0,NVD_R_ABSENT);return nullptr; }
        auto *task=OSTypeAlloc(NvdHostTask);uint64_t identity=task?task->diagnosticId():0;
        if(task && !task->init(this,1,ranges)) { task->release();task=nullptr; }
        nvd_boot_record(op,NVD_B_TASK_NEW,true,NVD_D_PRESENCE,task!=nullptr,NVD_R_DELEGATED,identity);return task;
    }
    OSObject *createUserGPUTask() override { return newTask(); }
    OSObject *createKernelGPUTask() override { return newTask(); }
    void populateAccelConfig(IOAccelConfig *config) override {
        if(!config)return;uint8_t *bytes=(uint8_t *)config;
        // Known macOS 15 family layout. Preserve prefilled/unidentified fields.
        *(uint64_t *)(bytes+0x00)=(uint64_t)(uintptr_t)"NVDDesktopHandoff";
        *(uint32_t *)(bytes+0x08)=0x30844300u;
        *(uint32_t *)(bytes+0x0c)=0; // No vendor rendering capabilities.
        *(uint32_t *)(bytes+0x18)=8;*(uint32_t *)(bytes+0x28)=1;
        *(uint32_t *)(bytes+0x30)=0x40004000u;
        *(uint32_t *)(bytes+0x34)=0x8000;*(uint32_t *)(bytes+0x38)=0x8000;
        *(uint8_t *)(bytes+0x44)=0;*(uint8_t *)(bytes+0x46)=1;*(uint8_t *)(bytes+0x47)=1;
    }
    bool configureDevice(IOPCIDevice *) override { return true; } // GPU setup belongs to NVDCore, not this adapter.
    void teardownDevice(IOPCIDevice *) override {}
    OSObject *newDisplayMachine() override { machine=OSTypeAlloc(NvdDisplayMachine);if(machine)machine->owner=this;return machine; }
    OSObject *newDisplayPipe() override { return OSTypeAlloc(NvdDisplayPipe); }
    OSObject *newGLContext() override { noteUnavailable(NVD_NEEDS_GL);return nullptr; }
    OSObject *newCLContext() override { noteUnavailable(NVD_NEEDS_CL);return nullptr; }
    OSObject *newSurface() override { noteUnavailable(NVD_NEEDS_SURFACE);return nullptr; }
    OSObject *new2DContext() override { noteUnavailable(NVD_NEEDS_2D);return nullptr; }
    OSObject *newVideoContext() override { noteUnavailable(NVD_NEEDS_VIDEO);return nullptr; }
    OSObject *newSysMemory() override {
        uint64_t op=nvd_boot_enter(NVD_B_SYSMEM_NEW);auto *memory=OSTypeAlloc(NvdHostMemory);
        nvd_boot_record(op,NVD_B_SYSMEM_NEW,true,NVD_D_PRESENCE,memory!=nullptr,NVD_R_DELEGATED);return memory;
    }
    OSObject *createSysMemory() override {
        uint64_t op=nvd_boot_enter(NVD_B_SYSMEM_INIT);auto *memory=IOGraphicsAccelerator2::createSysMemory();
        nvd_boot_record(op,NVD_B_SYSMEM_INIT,true,NVD_D_PRESENCE,memory!=nullptr,NVD_R_DELEGATED);return memory;
    }
    OSObject *newVidMemory() override { noteUnavailable(NVD_NEEDS_VIDMEM);return nullptr; }
    OSObject *newResource() override {
        uint64_t op=nvd_boot_enter(NVD_B_RESOURCE_NEW);auto *resource=OSTypeAlloc(NvdHostResource);
        nvd_boot_record(op,NVD_B_RESOURCE_NEW,true,NVD_D_PRESENCE,resource!=nullptr,NVD_R_DELEGATED,resource?resource->diagnosticId():0);return resource;
    }
    OSObject *newMemoryMap() override {
        uint64_t op=nvd_boot_enter(NVD_B_MAP_NEW);auto *map=OSTypeAlloc(NvdHostMap);
        nvd_boot_record(op,NVD_B_MAP_NEW,true,NVD_D_PRESENCE,map!=nullptr,NVD_R_DELEGATED);return map;
    }
    IOReturn newUserClient(task_t task,void *security,UInt32 type,IOUserClient **out) override {
        if(out)*out=nullptr;
        // WindowServer/system clients only; never delegate an application's RM
        // escape or GPU command interface to the graphics family.
        uid_t uid=kauth_cred_getuid(kauth_cred_get());
        uint64_t op=nvd_boot_enter(NVD_B_CLIENT,0,0,type,uid);
        bool allowed=task==current_task() && uid<500 && (type&0xffff0000u)!=0x4e560000u;
        IOReturn result=allowed?IOGraphicsAccelerator2::newUserClient(task,security,type,out):kIOReturnNotPrivileged;
        nvd_boot_record(op,NVD_B_CLIENT,true,NVD_D_IOR,result,allowed?NVD_R_DELEGATED:NVD_R_DENIED,0,0,type,uid);
        if(__atomic_fetch_add(&clientOpenCount,1,__ATOMIC_RELAXED)<16)
            IOLog("NVDisplayOnly: system family client type=%u uid=%u result=0x%x\n",type,uid,result);
        return result;
    }
    static bool published(void *target,void *,IOService *service,IONotifier *) {
        auto *me=(NvdBridge *)target;auto *fb=OSDynamicCast(NvdFramebuffer,service);
        if(!fb || !me->machine)return true;
        IORecursiveLockLock(me->registration);
        if(!me->registered && me->machine->getFramebufferCount()==0) {
            me->machine->found_framebuffer(fb);
            if(me->machine->getFramebufferCount()==1) {
                fb->retain();me->framebuffer=fb;me->registered=true;
                me->machine->display_mode_will_change(0);me->machine->display_mode_did_change(0);
                me->enableAccelerator();fb->getProvider()->setProperty("NVDBridgeReady",kOSBooleanTrue);
            }
        }
        IORecursiveLockUnlock(me->registration);return true;
    }
    bool start(IOService *provider) override {
        if(!provider || provider->getProperty("NVDCoreOwned")!=kOSBooleanTrue)return false;
        state=IOLockAlloc();registration=IORecursiveLockAlloc();if(!state || !registration)return false;
        if(!IOGraphicsAccelerator2::start(provider))return false;
        removeProperty("MetalPluginName");removeProperty("IOGLBundleName");
        OSDictionary *capabilities=OSDictionary::withCapacity(2);if(!capabilities)return false;
        capabilities->setObject("DisplayPipeSupported",kOSBooleanTrue);capabilities->setObject("TransactionsSupported",kOSBooleanTrue);
        setProperty("IOAccelDisplayPipeCapabilities",capabilities);capabilities->release();
        OSDictionary *matching=serviceMatching("NvdFramebuffer");if(!matching)return false;
        notification=addMatchingNotification(gIOFirstPublishNotification,matching,published,this,nullptr,0);matching->release();
        if(!notification)return false;enableAccelerator();registerService();return true;
    }
    void stop(IOService *provider) override {
        if(notification) { notification->remove();notification=nullptr; }
        IOGraphicsAccelerator2::stop(provider);OSSafeReleaseNULL(framebuffer);
    }
    void free() override {
        if(stamps) { stamps->complete();stamps->release(); }
        for(auto &range:ranges)OSSafeReleaseNULL(range);
        if(state)IOLockFree(state);if(registration)IORecursiveLockFree(registration);
        IOGraphicsAccelerator2::free();
    }
};
OSDefineMetaClassAndStructors(NvdBridge,IOGraphicsAccelerator2)
bool NvdDisplayMachine::displayModeDidChange() { if(owner)owner->enableAccelerator();return true; }
void NvdHostEvents::writeStamp(int index,vendevtCommandRec *,unsigned value) {
    // Only CPU-side family events exist. Native CE completion is independently
    // verified in NvdOutputEngine and never completed through these stamps.
    if(owner && owner->stamps && index>=0 && index<4096)
        __atomic_store_n((uint32_t *)owner->stamps->getBytesNoCopy()+index,value,__ATOMIC_RELEASE);
}

extern "C" kern_return_t _start(kmod_info_t *,void *);
extern "C" kern_return_t _stop(kmod_info_t *,void *);
extern "C" { KMOD_EXPLICIT_DECL(local.nvdisplay.output,NVD_VERSION_STRING,_start,_stop) }
extern "C" kern_return_t _start(kmod_info_t *,void *) { return KERN_SUCCESS; }
extern "C" kern_return_t _stop(kmod_info_t *,void *) { return KERN_FAILURE; } // Reboot-only replacement while experimental.
