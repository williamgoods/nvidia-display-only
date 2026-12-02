/* Included after nv_iop_relay_impl.h, only in the isolated diagnostic build. */
#ifndef NMX_ACCEL
#include "diagnostic_abi.h"
static NvdLogRing gNvdOutputLog;
static IOLock *gNvdControlLock;
class NVDisplayLogClient;
static NVDisplayLogClient *gNvdController;

static bool nvDisplayLogEnabled(void) {
    return __atomic_load_n(&gNvdOutputLog.enabled, __ATOMIC_ACQUIRE) &&
        !__atomic_load_n(&gNvdOutputLog.frozen, __ATOMIC_ACQUIRE);
}
static void nvDisplayLogLegacy(unsigned kind, uint64_t tick, uint64_t session, uint64_t frame,
        uint64_t a, uint64_t b, unsigned status, unsigned slot, unsigned target) {
    if (!nvDisplayLogEnabled()) return;
    unsigned mapped = 0;
    switch (kind) {
        case NVT_ADMIT: mapped = NVD_PRESENT; break;
        case NVT_READY_BEGIN: mapped = NVD_SOURCE_READY_BEGIN; break;
        case NVT_READY_END: mapped = NVD_SOURCE_READY_END; break;
        case NVT_COPY_BEGIN: mapped = NVD_SNAPSHOT_BEGIN; break;
        case NVT_COPY_END: mapped = NVD_SNAPSHOT_END; break;
        case NVT_PUBLISH: mapped = NVD_PUBLISH; break;
        case NVT_LEASE: if (frame && !status) mapped = NVD_WORKER_WAKE; break;
        case NVT_FLIP_END: mapped = NVD_FLIP_SUBMIT; break;
        case NVT_TARGET_CHECK: if (a || status) mapped = NVD_REJECTED; break;
        case NVT_SOURCE_CHECK: if (status) mapped = NVD_REJECTED; break;
        case NVT_CLOSE: mapped = NVD_SESSION_CLOSE; break;
        default: break;
    }
    if (!mapped) return;
    NvdLogRecord record = {};
    record.tick = tick; record.session = session; record.frame = frame;
    record.value0 = a; record.value1 = b; record.kind = mapped; record.result = (int32_t)status;
    record.flags = (slot < 256 ? slot : 255) | ((target < 256 ? target : 255) << 8);
    nvd_log_write(&gNvdOutputLog, record);
}

class NVDisplayLogClient : public IOUserClient {
    OSDeclareDefaultStructors(NVDisplayLogClient)
public:
    task_t task = nullptr;
    IOReturn clientClose(void) override {
        if (gNvdControlLock) {
            IOLockLock(gNvdControlLock);
            if (gNvdController == this) {
                __atomic_store_n(&gNvdOutputLog.enabled, 0, __ATOMIC_RELEASE);
                gNvdController = nullptr;
            }
            IOLockUnlock(gNvdControlLock);
        }
        terminate(); return kIOReturnSuccess;
    }
    IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args,
            IOExternalMethodDispatch *, OSObject *, void *) override {
        if (!args || !nvd_diag_authorized(kauth_cred_getuid(kauth_cred_get()) == 0, current_task() == task))
            return kIOReturnNotPrivileged;
        if (selector == NVD_DIAG_STATUS) {
            if (args->scalarInputCount || args->structureInputSize || args->structureOutputSize ||
                args->scalarOutputCount != 2 || !args->scalarOutput) return kIOReturnBadArgument;
            args->scalarOutput[0] = NVD_DIAG_ABI;
            args->scalarOutput[1] = nvDisplayLogEnabled(); return kIOReturnSuccess;
        }
        if (selector == NVD_DIAG_READ) {
            if (args->scalarInputCount != 1 || args->structureInputSize || args->scalarOutputCount ||
                args->structureOutputSize != sizeof(NvdLogBatch) || !args->structureOutput) return kIOReturnBadArgument;
            return nvd_log_read(&gNvdOutputLog, args->scalarInput[0], (NvdLogBatch *)args->structureOutput) ? kIOReturnSuccess : kIOReturnBusy;
        }
        if (selector == NVD_DIAG_EVENT) {
            if (args->scalarInputCount || args->scalarOutputCount || args->structureOutputSize ||
                args->structureInputSize != sizeof(NvdLogRecord) || !args->structureInput) return kIOReturnBadArgument;
            NvdLogRecord record = *(const NvdLogRecord *)args->structureInput;
            if (!nvd_diag_user_event_valid(&record)) return kIOReturnBadArgument;
            IOLockLock(gRelayLock);
            bool permitted = gRelayClient && gRelayClient->task == task && gPipeOutputBusy &&
                record.session == gPipeSession && record.frame == gPipeOutput.sequence;
            IOLockUnlock(gRelayLock);
            if (!permitted) return kIOReturnNotPermitted;
            record.id = 0; record.tick = mach_absolute_time();
            nvd_log_write(&gNvdOutputLog, record); return kIOReturnSuccess;
        }
        if (selector != NVD_DIAG_CONTROL || args->scalarInputCount != 2 || args->scalarOutputCount ||
            args->structureInputSize || args->structureOutputSize || args->scalarInput[0] > NVD_DIAG_MARK) return kIOReturnBadArgument;
        IOLockLock(gNvdControlLock);
        IOReturn result = kIOReturnSuccess;
        unsigned command = (unsigned)args->scalarInput[0];
        if (command == NVD_DIAG_BEGIN) {
            if (gNvdController && gNvdController != this) result = kIOReturnExclusiveAccess;
            else if (!nvd_log_reset(&gNvdOutputLog, 1)) result = kIOReturnBusy;
            else gNvdController = this;
        } else if (gNvdController != this) result = kIOReturnNotPermitted;
        else if (command == NVD_DIAG_END) {
            __atomic_store_n(&gNvdOutputLog.enabled, 0, __ATOMIC_RELEASE); gNvdController = nullptr;
        } else if (command == NVD_DIAG_ENABLE) {
            if (!nvd_log_enable(&gNvdOutputLog, args->scalarInput[1] != 0)) result = kIOReturnBusy;
        } else if (command == NVD_DIAG_FREEZE) {
            if (!nvd_log_trigger(&gNvdOutputLog, args->scalarInput[1])) result = kIOReturnBusy;
        } else {
            NvdLogRecord record = {}; record.kind = NVD_TRIGGER; record.tick = mach_absolute_time();
            record.value0 = args->scalarInput[1]; nvd_log_write(&gNvdOutputLog, record);
        }
        IOLockUnlock(gNvdControlLock); return result;
    }
};
OSDefineMetaClassAndStructors(NVDisplayLogClient, IOUserClient)
static IOReturn nvDisplayDiagnosticOpen(NVAccel *owner, task_t task, void *security, IOUserClient **handler) {
    if (!owner || !task || !handler || kauth_cred_getuid(kauth_cred_get()) != 0) return kIOReturnNotPrivileged;
    *handler = nullptr;
    NVRelayAction action; if (!action.lock) return kIOReturnNoMemory;
    if (!nvRelayLock()) return kIOReturnNoMemory;
    if (!gNvdControlLock) gNvdControlLock = IOLockAlloc();
    if (!gNvdControlLock) return kIOReturnNoMemory;
    NVDisplayLogClient *client = OSTypeAlloc(NVDisplayLogClient);
    if (!client) return kIOReturnNoMemory;
    if (!client->initWithTask(task, security, NVD_DIAG_CLIENT)) { client->release(); return kIOReturnNoResources; }
    client->task = task;
    client->setProperty("IOUserClientDefaultLocking", kOSBooleanFalse);
    if (!client->attach(owner)) { client->release(); return kIOReturnNotAttached; }
    if (!client->start(owner)) { client->detach(owner); client->release(); return kIOReturnNotAttached; }
    *handler = client; return kIOReturnSuccess;
}
#endif
