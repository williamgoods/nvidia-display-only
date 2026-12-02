/* Native desktop transfer. The caller owns the KAPI device and serializes mode
 * changes with capture. capture() accepts an already-ready, READ-ONLY mapping
 * while the producer transaction is still alive; it never retains that mapping. */
#pragma once
#include <IOKit/IOLib.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOInterruptEventSource.h>
#include <IOKit/IOTimerEventSource.h>
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wsign-conversion"
#pragma clang diagnostic ignored "-Wimplicit-int-conversion"
#pragma clang diagnostic ignored "-Wshorten-64-to-32"
#include "nvkms-kapi.h"
#pragma clang diagnostic pop
#include "rm-interface.h"
#include "target-state.h"
#include "snapshot-ring.h"
#include "display_log.h"

class NvdOutputEngine : public OSObject {
    OSDeclareDefaultStructors(NvdOutputEngine)
public:
    bool init() override { return OSObject::init(); }
    bool configure(const NvdRMInterface *, NvKmsKapiFunctionsTable *, NvKmsKapiDevice *,
        unsigned head, NvKmsKapiDisplay, const NvKmsKapiDisplayMode *, unsigned pitch,
        uint64_t epoch, NvdLogRing *);
    bool capture(const void *readySource, uint64_t bytes);
    uint64_t acceptedFrames() const { return __atomic_load_n(&submittedFrames,__ATOMIC_ACQUIRE); }
    bool accepting() { if(!lock)return false;IOLockLock(lock);bool ready=!closing && !faulted;IOLockUnlock(lock);return ready; }
    /* Returns false without freeing ANY storage if DMA or scanout is uncertain.
     * The caller must then keep the engine and its KAPI device alive. */
    bool shutdown(NvKmsKapiSurface *retainedHandoff = nullptr);
    void free() override;
private:
    struct Source { IOBufferMemoryDescriptor *memory; NvU64 *pages; unsigned count; bool prepared; } sources[SNAPSHOT_SLOTS] = {};
    struct Target { NvKmsKapiMemory *memory; NvKmsKapiSurface *surface; NvdCopyChannel *copies[SNAPSHOT_SLOTS]; } targets[NVD_TARGET_COUNT] = {};
    NvdRMInterface rm = {}; NvKmsKapiFunctionsTable *kms = nullptr; NvKmsKapiDevice *device = nullptr;
    unsigned head = 0, pitch = 0; NvKmsKapiDisplay display = 0; NvKmsKapiDisplayMode mode = {};
    uint64_t bytes = 0, session = 0, waitingSince = 0;
    uint64_t submittedFrames = 0;
    NvdLogRing *log = nullptr; NvdTargetSet targetSet = {}; SnapshotRing snapshots = {};
    SnapshotTicket sourceTicket = {}; NvdTargetTicket targetTicket = {};
    IOLock *lock = nullptr; IOWorkLoop *loop = nullptr; IOInterruptEventSource *wake = nullptr; IOTimerEventSource *timer = nullptr;
    NvKmsKapiRequestedModeSetConfig *request = nullptr; NvKmsKapiModeSetReplyConfig *reply = nullptr;
    bool closing = false, capturing = false, active = false, copying = false, faulted = false, workerReference = false;
    NvKmsKapiSurface *handoff = nullptr;
    static void wakeAction(OSObject *, IOInterruptEventSource *, int);
    static void timerAction(OSObject *, IOTimerEventSource *);
    static IOReturn shutdownAction(OSObject *,void *,void *,void *,void *);
    void step(); void fault(int status); void note(unsigned, uint64_t frame = 0, uint64_t a = 0, uint64_t b = 0, int result = 0);
    bool releaseStorage();
    bool shutdownLocked(NvKmsKapiSurface *);
    bool submitSurface(NvKmsKapiSurface *);
    bool verifyTargets(); bool waitForTest(NvdCopyChannel *);
};
