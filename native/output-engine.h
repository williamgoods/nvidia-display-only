/* Native desktop transfer. The caller owns the KAPI device and serializes mode
 * changes with capture. capture() accepts an already-ready, READ-ONLY mapping
 * while the producer transaction is still alive; it never retains that mapping. */
#pragma once
#include <IOKit/IOLib.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOInterruptEventSource.h>
#include <IOKit/IOTimerEventSource.h>
#include "kms-interface.h"
#include "rm-interface.h"
#include "target-state.h"
#include "snapshot-ring.h"
#include "display_log.h"
#include "kms-yield.h"
#include "pipeline-diagnostics.h"

class NvdGammaOutput;
class IOService;
class NvdOutputEngine : public OSObject {
    OSDeclareDefaultStructors(NvdOutputEngine)
public:
    bool init() override { return OSObject::init(); }
    bool configure(const NvdRMInterface *, NvKmsKapiFunctionsTable *, NvKmsKapiDevice *,
        unsigned head, NvKmsKapiDisplay, const NvKmsKapiDisplayMode *, unsigned pitch,
        uint64_t epoch, NvdLogRing *);
    bool capture(const void *readySource, uint64_t bytes,uint64_t sourceOperation=0,uint64_t sourceSession=0);
    void setYieldDiagnostics(const NvdYieldInterface &api) { yieldApi=api; }
    void setCeDiagnostics(const NvdCeDiagnosticInterface &api) { ceApi=api; }
    bool copySlowLinkRequest(NvdSlowLinkRequest &r) const { return nvd_slow_link_copy(slowLinkMailbox,r); }
    uint64_t acceptedFrames() const { return __atomic_load_n(&submittedFrames,__ATOMIC_ACQUIRE); }
    void publishScheduling(IOService *); // Atomic counters only; caller owns framebuffer gate.
    bool accepting() { if(!lock)return false;IOLockLock(lock);bool ready=!closing && !faulted;IOLockUnlock(lock);return ready; }
    /* Returns false without freeing ANY storage if DMA or scanout is uncertain.
     * The caller must then keep the engine and its KAPI device alive. */
    bool shutdown(NvKmsKapiSurface *retainedHandoff = nullptr);
    IOReturn applyGamma(NvdGammaOutput *, NvKmsKapiSurface *retainedBoot);
    void free() override;
private:
    struct Source { IOBufferMemoryDescriptor *memory; NvU64 *pages; unsigned count; bool prepared; } sources[SNAPSHOT_SLOTS] = {};
    struct Target { NvKmsKapiMemory *memory; NvKmsKapiSurface *surface; NvdCopyChannel *copies[SNAPSHOT_SLOTS]; } targets[NVD_TARGET_COUNT] = {};
    NvdRMInterface rm = {}; NvKmsKapiFunctionsTable *kms = nullptr; NvKmsKapiDevice *device = nullptr;
    unsigned head = 0, pitch = 0; NvKmsKapiDisplay display = 0; NvKmsKapiDisplayMode mode = {};
    uint64_t bytes = 0, session = 0, waitingSince = 0;
    uint64_t submittedFrames = 0;
    uint64_t workerPeriodNs = 0, workerBudgetNs = 0;
    int32_t workerPolicyResult = -1;
    // Timer state belongs to the workloop gate; diagnostic counters have atomic readers.
    uint64_t pollArmedAt = 0, pollDeadline = 0, pollFrame = 0;
    unsigned pollReason = 0; bool pollArmed = false;
    uint64_t pollArms = 0, pollCallbacks = 0, pollCancelled = 0, pollLateCallbacks = 0, pollMaxLatenessNs = 0, readyKicks = 0;
    uint64_t publishedScheduling[10] = {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,
        UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX};
    struct CallStats { uint64_t calls=0,totalNs=0,maxNs=0,slow=0,failures=0,invalidClocks=0; } callStats[4] = {};
    uint64_t publishedCalls[4][6] = {
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX}};
    NvdYieldInterface yieldApi={};
    uint64_t publishedYield[6]={UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX};
    NvdCeDiagnosticInterface ceApi={};uint64_t ceTraceFailures=0,publishedCeFailures=UINT64_MAX,publishedCeAvailable=UINT64_MAX;
    uint64_t tracedProgress=0;bool haveTracedProgress=false;
    // Diagnostic state only, serialized by the existing workloop gate.
    uint64_t frameStarted=0,frameDmaPolls=0,frameFlipQueries=0,frameRmNs=0,frameKmsNs=0,frameMaxCallNs=0;
    NvdSlowLinkMailbox slowLinkMailbox={};
    uint64_t lastAcceptedFrame=0,priorFlipWaitAt=0;
    bool priorFlipWaited=false;
    bool frameDiagnosticOpen=false,frameDmaObserved=false,frameClockInvalid=false;
    NvdLogRing *log = nullptr; NvdTargetSet targetSet = {}; SnapshotRing snapshots = {};
    SnapshotTicket sourceTicket = {}; NvdTargetTicket targetTicket = {};
    IOLock *lock = nullptr; IOWorkLoop *loop = nullptr; IOInterruptEventSource *wake = nullptr; IOTimerEventSource *timer = nullptr;
    NvKmsKapiRequestedModeSetConfig *request = nullptr; NvKmsKapiModeSetReplyConfig *reply = nullptr;
    bool closing = false, capturing = false, active = false, copying = false, faulted = false, workerReference = false;
    NvKmsKapiSurface *handoff = nullptr;
    static void wakeAction(OSObject *, IOInterruptEventSource *, int);
    static void timerAction(OSObject *, IOTimerEventSource *);
    static IOReturn shutdownAction(OSObject *,void *,void *,void *,void *);
    static IOReturn gammaAction(OSObject *,void *,void *,void *,void *);
    void step(); void fault(int status); void note(unsigned, uint64_t frame = 0, uint64_t a = 0, uint64_t b = 0, int result = 0, unsigned flags = 0);
    void schedulePoll(unsigned microseconds, unsigned reason);
    void cancelPoll(); bool pollExpired();
    void recordQueueDrops(const NvdQueueProbe &,uint64_t,unsigned);
    void recordCall(unsigned operation,uint64_t start,uint64_t end,int rawResult,bool ok,unsigned detail=0);
    void recordCeSubmit(bool ok);
    void recordCeProgress(bool complete,uint64_t returnedAt);
    bool copyCeTrace(NvdCeTrace &);
    void finishFrameDiagnostic(unsigned outcome);
    bool releaseStorage();
    bool shutdownLocked(NvKmsKapiSurface *);
    bool submitSurface(NvKmsKapiSurface *);
    bool verifyTargets(); bool waitForTest(NvdCopyChannel *);
};
