/* Root-only log access. This user client has no mapping, DMA, frame submission,
 * register access or mode-setting selectors. It never owns the display pipeline. */
#include "display-controller.h"
#include "diagnostic_abi.h"
#include <IOKit/IOUserClient.h>
#include <sys/kauth.h>
#include <mach/mach_time.h>
class NvdDiagnosticClient : public IOUserClient {
    OSDeclareDefaultStructors(NvdDiagnosticClient)
public:
    NvdFramebuffer *framebuffer=nullptr;task_t task=nullptr;
    IOReturn clientClose() override {
        if(framebuffer && framebuffer->diagnosticControl) {
            IOLockLock(framebuffer->diagnosticControl);
            if(framebuffer->diagnosticOwner==this) {
                __atomic_store_n(&framebuffer->events.enabled,0,__ATOMIC_RELEASE);framebuffer->diagnosticOwner=nullptr;
            }
            IOLockUnlock(framebuffer->diagnosticControl);
        }
        terminate();return kIOReturnSuccess;
    }
    IOReturn externalMethod(uint32_t selector,IOExternalMethodArguments *args,IOExternalMethodDispatch *,OSObject *,void *) override {
        if(!framebuffer || !args || current_task()!=task || kauth_cred_getuid(kauth_cred_get())!=0)return kIOReturnNotPrivileged;
        NvdLogRing *ring=&framebuffer->events;
        if(selector==NVD_DIAG_STATUS) {
            if(args->scalarInputCount || args->structureInputSize || args->structureOutputSize || args->scalarOutputCount!=2 || !args->scalarOutput)return kIOReturnBadArgument;
            args->scalarOutput[0]=NVD_DIAG_ABI;args->scalarOutput[1]=__atomic_load_n(&ring->enabled,__ATOMIC_ACQUIRE) && !__atomic_load_n(&ring->frozen,__ATOMIC_ACQUIRE);return kIOReturnSuccess;
        }
        if(selector==NVD_DIAG_READ) {
            if(args->scalarInputCount!=1 || args->scalarOutputCount || args->structureInputSize || !args->structureOutput || args->structureOutputSize!=sizeof(NvdLogBatch))return kIOReturnBadArgument;
            return nvd_log_read(ring,args->scalarInput[0],(NvdLogBatch *)args->structureOutput)?kIOReturnSuccess:kIOReturnBusy;
        }
        if(selector!=NVD_DIAG_CONTROL || args->scalarInputCount!=2 || args->scalarOutputCount || args->structureInputSize || args->structureOutputSize || args->scalarInput[0]>NVD_DIAG_MARK)return kIOReturnUnsupported;
        IOLockLock(framebuffer->diagnosticControl);IOReturn result=kIOReturnSuccess;
        unsigned command=(unsigned)args->scalarInput[0];
        if(command==NVD_DIAG_BEGIN) {
            if(framebuffer->diagnosticOwner && framebuffer->diagnosticOwner!=this)result=kIOReturnExclusiveAccess;
            else if(!nvd_log_reset(ring,1))result=kIOReturnBusy;
            else framebuffer->diagnosticOwner=this;
        } else if(framebuffer->diagnosticOwner!=this)result=kIOReturnNotPermitted;
        else if(command==NVD_DIAG_END) {
            __atomic_store_n(&ring->enabled,0,__ATOMIC_RELEASE);framebuffer->diagnosticOwner=nullptr;
        } else if(command==NVD_DIAG_ENABLE) {
            if(!nvd_log_enable(ring,args->scalarInput[1]!=0))result=kIOReturnBusy;
        } else if(command==NVD_DIAG_FREEZE) {
            if(!nvd_log_trigger(ring,args->scalarInput[1]))result=kIOReturnBusy;
        } else {
            NvdLogRecord record={};record.tick=mach_absolute_time();record.kind=NVD_TRIGGER;record.value0=args->scalarInput[1];nvd_log_write(ring,record);
        }
        IOLockUnlock(framebuffer->diagnosticControl);return result;
    }
};
OSDefineMetaClassAndStructors(NvdDiagnosticClient,IOUserClient)
IOReturn NvdFramebuffer::newUserClient(task_t task,void *security,UInt32 type,IOUserClient **out) {
    if(type!=NVD_DIAG_CLIENT)return IOFramebuffer::newUserClient(task,security,type,out);
    if(!out || !diagnosticControl || current_task()!=task || kauth_cred_getuid(kauth_cred_get())!=0)return kIOReturnNotPrivileged;
    *out=nullptr;auto *client=OSTypeAlloc(NvdDiagnosticClient);if(!client)return kIOReturnNoMemory;
    if(!client->initWithTask(task,security,type)) { client->release();return kIOReturnNoResources; }
    client->task=task;client->framebuffer=this;client->setProperty("IOUserClientDefaultLocking",kOSBooleanFalse);
    if(!client->attach(this)) { client->release();return kIOReturnNotAttached; }
    if(!client->start(this)) { client->detach(this);client->release();return kIOReturnNotAttached; }
    *out=client;return kIOReturnSuccess;
}
