/* All transfers are system-memory -> private VRAM through the RM Copy Engine.
 * The private workloop gate serializes DMA/flip state; frame producers fill snapshots.
 * capture() does not wait for GPU completion. Synchronous Gamma uses this same gate. */
#include "output-engine.h"
#include "gamma-output.h"
#include <mach/mach_time.h>
#include <mach/thread_policy.h>
#include <IOKit/IOMapper.h>
#include <IOKit/IOService.h>
extern "C" void absolutetime_to_nanoseconds(uint64_t, uint64_t *);
extern "C" void nanoseconds_to_absolutetime(uint64_t, uint64_t *);
extern "C" kern_return_t thread_policy_set(thread_t,thread_policy_flavor_t,thread_policy_t,mach_msg_type_number_t);
OSDefineMetaClassAndStructors(NvdOutputEngine, OSObject)

void NvdOutputEngine::note(unsigned kind, uint64_t frame, uint64_t a, uint64_t b, int result, unsigned flags) {
    if (!log) return;
    NvdLogRecord r = {}; r.tick = mach_absolute_time(); r.session = session; r.frame = frame;
    r.kind = kind; r.head = head; r.value0 = a; r.value1 = b; r.result = result; r.flags = flags;
    if(kind==NVD_DMA_FENCE)r.flags|=NVD_HOST_CPU_UNAVAILABLE;
    nvd_log_write(log, r);
}

void NvdOutputEngine::recordQueueDrops(const NvdQueueProbe &before,uint64_t replacement,unsigned phase) {
    uint64_t ids[SNAPSHOT_SLOTS]={};unsigned count=nvd_queue_removed(before,snapshots,ids);
    // Only identities actually removed AND counted by the original ring qualify.
    bool consistent=snapshots.dropped>=before.dropped && snapshots.dropped-before.dropped==count;
    if(!consistent) { note(NVD_QUEUE_COALESCED,replacement,0,before.reader,0,phase);return; }
    for(unsigned i=0;i<count;++i)note(NVD_QUEUE_COALESCED,replacement,ids[i],before.reader,0,phase|NVD_PIPELINE_AVAILABLE);
}

bool NvdOutputEngine::configure(const NvdRMInterface *api, NvKmsKapiFunctionsTable *table, NvKmsKapiDevice *dev,
        unsigned outputHead, NvKmsKapiDisplay dpy, const NvKmsKapiDisplayMode *timing, unsigned row,
        uint64_t epoch, NvdLogRing *journal) {
    if (!api || api->version != NVD_RM_INTERFACE_VERSION || api->bytes != sizeof(*api) || !api->context ||
        !api->open || !api->submit || !api->readback || !api->poll || !api->close || !table || !dev || !timing || !dpy || !epoch ||
        outputHead >= 8 || !timing->timings.hVisible || !timing->timings.vVisible ||
        timing->timings.hVisible > 16384 || timing->timings.vVisible > 16384 ||
        !timing->timings.pixelClockHz || !timing->timings.hTotal || !timing->timings.vTotal ||
        timing->timings.hTotal > 65535 || timing->timings.vTotal > 65535 || (row & 3) ||
        row < (uint64_t)timing->timings.hVisible * 4 || (uint64_t)row * timing->timings.vVisible > (64ull << 20)) return false;
    // This backend describes physical RAM directly. An IOMMU requires a real
    // device DMA mapping implementation; never assume its IOVAs equal RAM pages.
    IOMapper::checkForSystemMapper();
    if(IOMapper::gSystem) { IOLog("NVDisplayOnly: system DMA mapper present; physical-page CE backend refused\n");return false; }
    rm = *api; kms = table; device = dev; head = outputHead; display = dpy; mode = *timing; pitch = row;
    bytes = (uint64_t)pitch * mode.timings.vVisible; session = epoch; log = journal;
    lock = IOLockAlloc(); if (!lock) return false;
    snapshot_init(&snapshots); nvd_targets_init(&targetSet, epoch);
    request = (NvKmsKapiRequestedModeSetConfig *)IOMalloc(sizeof(*request));
    reply = (NvKmsKapiModeSetReplyConfig *)IOMalloc(sizeof(*reply));
    if (!request || !reply) return false;
    for (unsigned s = 0; s < SNAPSHOT_SLOTS; ++s) {
        Source &source = sources[s]; source.count = (unsigned)((bytes + 4095) / 4096);
        source.pages = (NvU64 *)IOMalloc((size_t)source.count * sizeof(NvU64));
        source.memory = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut | kIOMemoryPhysicallyContiguous, (bytes + 4095) & ~4095ull, 4096);
        if(!source.memory)source.memory = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut, (bytes + 4095) & ~4095ull, 4096);
        if (!source.pages || !source.memory || source.memory->prepare(kIODirectionInOut) != kIOReturnSuccess) return false;
        source.prepared = true;
        for (unsigned i = 0; i < source.count; ++i) {
            IOByteCount length = 0;
            source.pages[i] = source.memory->getPhysicalSegment((IOByteCount)i * 4096, &length, kIOMemoryMapperNone);
            if (!source.pages[i] || (source.pages[i] & 4095) || length < 4096) return false;
        }
    }
    for (unsigned t = 0; t < NVD_TARGET_COUNT; ++t) {
        Target &target = targets[t]; NvKmsKapiAllocateMemoryParams allocation = {}; NvU8 compressed = 0;
        allocation.layout = NvKmsSurfaceMemoryLayoutPitch; allocation.type = NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT;
        allocation.size = (bytes + 65535) & ~65535ull; allocation.useVideoMemory = NV_TRUE; allocation.compressible = &compressed;
        target.memory = kms->allocateMemory(device, &allocation);
        if (!target.memory || compressed) return false;
        if (!nvd_target_bind(&targetSet, t, (uintptr_t)target.memory, ((epoch & 0x00ffffffffffffffull) << 8) | (t + 1), bytes)) return false;
        NvKmsKapiCreateSurfaceParams surface = {}; surface.planes[0].memory = target.memory; surface.planes[0].pitch = pitch;
        surface.width = mode.timings.hVisible; surface.height = mode.timings.vVisible; surface.format = NvKmsSurfaceMemoryFormatX8R8G8B8;
        target.surface = kms->createSurface(device, &surface); if (!target.surface) return false;
        for (unsigned s = 0; s < SNAPSHOT_SLOTS; ++s)
            if (rm.open(rm.context, device, target.memory, sources[s].pages, sources[s].count, bytes, &target.copies[s]) != NV_OK) return false;
    }
    if (!verifyTargets()) return false;
    loop = IOWorkLoop::workLoop(); if (!loop) return false;
    wake = IOInterruptEventSource::interruptEventSource(this, wakeAction);
    // Default timers call their action on a shared kernel callout thread. Signal
    // this workloop instead, so completion polls use its configured thread policy.
    timer = IOTimerEventSource::timerEventSource(kIOTimerEventSourceOptionsPriorityWorkLoop, this, timerAction);
    if (!wake || !timer || loop->addEventSource(wake) != kIOReturnSuccess || loop->addEventSource(timer) != kIOReturnSuccess) return false;
    workerPeriodNs=(uint64_t)mode.timings.hTotal*mode.timings.vTotal*1000000000ull/mode.timings.pixelClockHz;
    workerBudgetNs=workerPeriodNs/4<1500000ull?workerPeriodNs/4:1500000ull;
    uint64_t period=0,budget=0;nanoseconds_to_absolutetime(workerPeriodNs,&period);
    nanoseconds_to_absolutetime(workerBudgetNs,&budget);
    workerPolicyResult=KERN_INVALID_ARGUMENT;
    if(period && period<=UINT32_MAX && budget && budget<=UINT32_MAX) {
        thread_time_constraint_policy_data_t policy={(uint32_t)period,(uint32_t)budget,(uint32_t)period,TRUE};
        workerPolicyResult=thread_policy_set(loop->getThread(),THREAD_TIME_CONSTRAINT_POLICY,(thread_policy_t)&policy,THREAD_TIME_CONSTRAINT_POLICY_COUNT);
    }
    note(NVD_WORKER_POLICY,0,workerPeriodNs,workerBudgetNs,workerPolicyResult);
    IOLog("NVDisplayOnly: private transfer worker policy result %d, period %llu ns, budget %llu ns; workloop timers\n",
        workerPolicyResult,workerPeriodNs,workerBudgetNs);
    retain(); workerReference = true; wake->enable(); note(NVD_SESSION_OPEN, 0, bytes, pitch);
    return true;
}

bool NvdOutputEngine::waitForTest(NvdCopyChannel *channel) {
    uint64_t start=mach_absolute_time();
    for (;;) {
        NvBool completed=NV_FALSE;NvU64 ns=0;NV_STATUS status=rm.poll(channel,&completed,&ns);
        if(status!=NV_OK)break;if(completed)return true;
        uint64_t elapsed=0;absolutetime_to_nanoseconds(mach_absolute_time()-start,&elapsed);
        if(elapsed>100000000ull)break;IOSleep(1);
    }
    // A partially initialized engine with uncertain DMA also keeps every backing
    // object pinned. The controller must retain the KAPI device until reboot.
    if(!workerReference) { retain();workerReference=true; }
    fault(kIOReturnTimeout);return false;
}
bool NvdOutputEngine::verifyTargets() {
    note(NVD_GPU_INIT_BEGIN,0,bytes);
    uint32_t *data=(uint32_t *)sources[0].memory->getBytesNoCopy();
    for(unsigned target=0;target<NVD_TARGET_COUNT;++target) {
        uint32_t seed=0x6b294e31u^(target*0x10204081u);
        for(size_t i=0;i<(size_t)bytes/4;++i)data[i]=(uint32_t)i*0x9e3779b9u^seed;
        __asm__ __volatile__("sfence" ::: "memory");
        auto *channel=targets[target].copies[0];
        if(rm.submit(channel)!=NV_OK) {
            if(!workerReference) { retain();workerReference=true; }fault(kIOReturnIOError);return false;
        }
        if(!waitForTest(channel))return false;
        bzero(data,(size_t)bytes);__asm__ __volatile__("sfence" ::: "memory");
        if(rm.readback(channel)!=NV_OK) {
            if(!workerReference) { retain();workerReference=true; }fault(kIOReturnIOError);return false;
        }
        if(!waitForTest(channel))return false;
        __sync_synchronize();
        for(size_t i=0;i<(size_t)bytes/4;++i)if(data[i]!=((uint32_t)i*0x9e3779b9u^seed)) {
            note(NVD_GPU_INIT_END,0,target,i,kIOReturnIOError);
            IOLog("NVDisplayOnly: full-frame native CE integrity check failed; no private target will be displayed\n");return false;
        }
    }
    note(NVD_GPU_INIT_END,0,bytes,NVD_TARGET_COUNT);
    IOLog("NVDisplayOnly: native CE full-frame upload/readback verified for all three private targets\n");return true;
}

bool NvdOutputEngine::capture(const void *source, uint64_t length,uint64_t sourceOperation,uint64_t sourceSession) {
    if (!source || length != bytes || !lock || !wake) return false;
    SnapshotTicket ticket = {};
    IOLockLock(lock);
    NvdQueueProbe queueBefore=nvd_queue_probe(snapshots);
    uint64_t droppedBefore=snapshots.dropped;
    bool accepted = !closing && !faulted && !capturing && snapshot_begin(&snapshots, &ticket);
    if(snapshots.dropped!=droppedBefore)note(NVD_COALESCED,ticket.sequence,snapshots.dropped-droppedBefore);
    if(snapshots.dropped!=droppedBefore)recordQueueDrops(queueBefore,ticket.sequence,NVD_PIPELINE_BEGIN_DROP);
    if (accepted) capturing = true;
    IOLockUnlock(lock);
    if (!accepted) return false;
    note(NVD_PRESENT, ticket.sequence); note(NVD_SNAPSHOT_BEGIN, ticket.sequence, bytes);
    if(sourceOperation)note(NVD_SOURCE_LINK,ticket.sequence,sourceOperation,sourceSession);
    bcopy(source, sources[ticket.slot].memory->getBytesNoCopy(), (size_t)bytes);
    note(NVD_SNAPSHOT_END, ticket.sequence);
    IOLockLock(lock);
    queueBefore=nvd_queue_probe(snapshots);
    droppedBefore=snapshots.dropped;
    bool published = snapshot_publish(&snapshots, ticket);
    if(snapshots.dropped!=droppedBefore)note(NVD_COALESCED,ticket.sequence,snapshots.dropped-droppedBefore);
    if(snapshots.dropped!=droppedBefore)recordQueueDrops(queueBefore,ticket.sequence,NVD_PIPELINE_PUBLISH_DROP);
    if(published)note(NVD_QUEUE_PUBLISH,ticket.sequence,queueBefore.reader,0,0,NVD_PIPELINE_AVAILABLE);
    if (published) note(NVD_PUBLISH, ticket.sequence);
    if (published) wake->interruptOccurred(nullptr, nullptr, 0);
    capturing = false;
    IOLockUnlock(lock);
    return published;
}

void NvdOutputEngine::wakeAction(OSObject *owner, IOInterruptEventSource *, int) {
    auto *me=(NvdOutputEngine *)owner;me->cancelPoll();me->step();
}
void NvdOutputEngine::timerAction(OSObject *owner, IOTimerEventSource *) {
    auto *me=(NvdOutputEngine *)owner;if(me->pollExpired())me->step();
}
void NvdOutputEngine::cancelPoll() {
    if(!pollArmed)return;
    pollArmed=false;__atomic_fetch_add(&pollCancelled,1,__ATOMIC_RELAXED);
    if(timer)timer->cancelTimeout();
}
void NvdOutputEngine::schedulePoll(unsigned microseconds, unsigned reason) {
    cancelPoll();uint64_t interval=0,now=mach_absolute_time(),requested=(uint64_t)microseconds*1000;
    nanoseconds_to_absolutetime(requested,&interval);
    IOReturn result=kIOReturnBadArgument;
    if(timer && interval && now<=UINT64_MAX-interval && (reason==NVD_POLL_DMA || reason==NVD_POLL_FLIP)) {
        pollArmedAt=now;pollDeadline=now+interval;pollFrame=sourceTicket.sequence;pollReason=reason;pollArmed=true;
        result=timer->wakeAtTime(pollDeadline);
    }
    if(result!=kIOReturnSuccess) {
        pollArmed=false;
        note(NVD_WORKER_POLL,sourceTicket.sequence,requested,0,(int)result,reason|NVD_POLL_ARM_FAILED);
        fault((int)result);return;
    }
    __atomic_fetch_add(&pollArms,1,__ATOMIC_RELAXED);
}
bool NvdOutputEngine::pollExpired() {
    // A producer wake can cancel a timer whose signal is already queued. Never
    // attribute that stale callback to a different frame or execute extra work.
    if(!pollArmed)return false;
    pollArmed=false;uint64_t now=mach_absolute_time(),elapsed=0,requested=0,late=0;
    absolutetime_to_nanoseconds(now>=pollArmedAt?now-pollArmedAt:0,&elapsed);
    absolutetime_to_nanoseconds(pollDeadline-pollArmedAt,&requested);
    absolutetime_to_nanoseconds(now>pollDeadline?now-pollDeadline:0,&late);
    uint64_t count=__atomic_add_fetch(&pollCallbacks,1,__ATOMIC_RELAXED);
    if(late>__atomic_load_n(&pollMaxLatenessNs,__ATOMIC_RELAXED))__atomic_store_n(&pollMaxLatenessNs,late,__ATOMIC_RELAXED);
    bool delayed=late>=250000ull;
    if(delayed)__atomic_fetch_add(&pollLateCallbacks,1,__ATOMIC_RELAXED);
    // Log 1/32 ordinary callbacks, plus >=250us lateness and all arm failures.
    // Counters include every callback; logged percentiles are not population percentiles.
    if(delayed || !(count&31u))note(NVD_WORKER_POLL,pollFrame,requested,elapsed,0,
        pollReason|(delayed?NVD_POLL_LATE:0)|(!(count&31u)?NVD_POLL_SAMPLED:0));
    return true;
}
void NvdOutputEngine::recordCall(unsigned operation,uint64_t start,uint64_t end,int rawResult,bool ok,unsigned detail) {
    uint64_t ns=0;
    if(operation<NVD_CALL_RM_SUBMIT || operation>NVD_CALL_FLIP_APPLY)return;
    bool clockValid=end>=start;
    if(clockValid)absolutetime_to_nanoseconds(end-start,&ns);
    CallStats &stats=callStats[operation-1];
    uint64_t count=__atomic_add_fetch(&stats.calls,1,__ATOMIC_RELAXED),ordinal=count;
    if(clockValid) {
        __atomic_fetch_add(&stats.totalNs,ns,__ATOMIC_RELAXED);
        if(ns>__atomic_load_n(&stats.maxNs,__ATOMIC_RELAXED))__atomic_store_n(&stats.maxNs,ns,__ATOMIC_RELAXED);
    } else __atomic_fetch_add(&stats.invalidClocks,1,__ATOMIC_RELAXED);
    bool slow=clockValid && ns>=250000ull;
    if(slow)__atomic_fetch_add(&stats.slow,1,__ATOMIC_RELAXED);
    if(!ok)__atomic_fetch_add(&stats.failures,1,__ATOMIC_RELAXED);
    bool desktop=frameDiagnosticOpen && !(detail&NVD_CALL_CONTROL);
    if(desktop) {
        if(operation==NVD_CALL_RM_POLL)ordinal=++frameDmaPolls;
        else if(operation==NVD_CALL_FLIP_QUERY)ordinal=++frameFlipQueries;
        else ordinal=1;
        if(operation==NVD_CALL_RM_POLL && ok && (detail&NVD_CALL_TERMINAL))frameDmaObserved=true;
        if(!clockValid)frameClockInvalid=true;
        else {
            if(operation<=NVD_CALL_RM_POLL)frameRmNs+=ns;else frameKmsNs+=ns;
            if(ns>frameMaxCallNs)frameMaxCallNs=ns;
        }
    }
    bool repeated=operation==NVD_CALL_RM_POLL || operation==NVD_CALL_FLIP_QUERY;
    bool sampled=repeated && !(count&31u);
    if(log && (!repeated || sampled || slow || !ok || !clockValid || (detail&NVD_CALL_TERMINAL))) {
        // Use the captured API-return tick, not the later diagnostic publication time.
        NvdLogRecord r={};r.tick=end;r.session=session;r.head=head;r.frame=desktop?sourceTicket.sequence:0;
        r.kind=NVD_OUTPUT_CALL;r.value0=ns;r.value1=ordinal;r.result=rawResult;
        r.flags=operation|detail|(ok?NVD_CALL_OK:0)|(sampled?NVD_CALL_SAMPLED:0)|
            (slow?NVD_CALL_SLOW:0)|(!clockValid?NVD_CALL_CLOCK_INVALID:0);
        nvd_log_write(log,r);
    }
}
void NvdOutputEngine::finishFrameDiagnostic(unsigned outcome) {
    if(!frameDiagnosticOpen)return;
    uint64_t end=mach_absolute_time(),wall=0;
    if(end>=frameStarted)absolutetime_to_nanoseconds(end-frameStarted,&wall);else frameClockInvalid=true;
    unsigned flags=outcome|(frameDmaObserved?NVD_FRAME_DMA_OBSERVED:0)|(frameClockInvalid?NVD_FRAME_CLOCK_INVALID:0);
    note(NVD_FRAME_CALLS,sourceTicket.sequence,frameDmaPolls,frameFlipQueries,0,flags);
    note(NVD_FRAME_CALL_TIME,sourceTicket.sequence,frameRmNs,frameKmsNs,0,flags);
    note(NVD_FRAME_WORKER_TIME,sourceTicket.sequence,wall,frameMaxCallNs,0,flags);
    frameDiagnosticOpen=false;
}
bool NvdOutputEngine::copyCeTrace(NvdCeTrace &trace) {
    trace={};trace.version=NVD_CE_DIAGNOSTIC_VERSION;trace.bytes=sizeof(trace);
    bool ok=ceApi.copyState && ceApi.copyState(targets[targetTicket.slot].copies[sourceTicket.slot],&trace) &&
        trace.version==NVD_CE_DIAGNOSTIC_VERSION && trace.bytes==sizeof(trace) && (trace.flags&NVD_CE_TRACE_PLAN);
    if(!ok)__atomic_fetch_add(&ceTraceFailures,1,__ATOMIC_RELAXED);
    return ok;
}
void NvdOutputEngine::recordCeSubmit(bool ok) {
    haveTracedProgress=false;NvdCeTrace trace={};
    unsigned slots=(sourceTicket.slot<<NVD_CE_SOURCE_SHIFT)|(targetTicket.slot<<NVD_CE_TARGET_SHIFT);
    if(!copyCeTrace(trace)) { note(NVD_CE_PLAN,sourceTicket.sequence,0,0,0,slots);return; }
    unsigned flags=slots|NVD_CE_AVAILABLE|
        (ok && (trace.flags&NVD_CE_TRACE_SUBMITTED)?NVD_CE_SUBMIT_OK:0)|
        (trace.flags&NVD_CE_TRACE_BASE?NVD_CE_CACHED_BASE:0)|
        (trace.flags&NVD_CE_TRACE_PARTIAL?NVD_CE_PARTIAL:0);
    note(NVD_CE_PLAN,sourceTicket.sequence,trace.bytesTotal,trace.runs,0,flags);
    note(NVD_CE_SUBMIT_WORK,sourceTicket.sequence,trace.targetWork,trace.submittedBefore,0,flags);
    note(NVD_CE_SUBMIT_BASE,sourceTicket.sequence,trace.completedBefore,trace.submittedAfter,0,flags);
}
void NvdOutputEngine::recordCeProgress(bool complete,uint64_t returnedAt) {
    NvdCeTrace trace={};if(!copyCeTrace(trace) || !(trace.flags&NVD_CE_TRACE_POLL))return;
    bool changed=haveTracedProgress && tracedProgress!=trace.observedCompleted;
    haveTracedProgress=true;tracedProgress=trace.observedCompleted;
    bool sampled=!(trace.pollCount&31u);
    if(trace.pollCount!=1 && !sampled && !changed && !complete)return;
    if(!log)return;
    NvdLogRecord r={};r.tick=returnedAt;r.session=session;r.head=head;r.frame=sourceTicket.sequence;
    r.kind=NVD_CE_PROGRESS;r.value0=trace.observedCompleted;r.value1=trace.sharedSubmitted;
    r.result=trace.pollCount && trace.pollCount<=INT32_MAX?(int)trace.pollCount:-1;
    r.flags=NVD_CE_AVAILABLE|NVD_CE_POLL_VALID|(complete && (trace.flags&NVD_CE_TRACE_COMPLETE)?NVD_CE_COMPLETE:0)|
        (sampled?NVD_CE_SAMPLED:0)|(changed?NVD_CE_CHANGED:0);
    nvd_log_write(log,r);
}
void NvdOutputEngine::publishScheduling(IOService *owner) {
    const char *keys[]={"NVDWorkerPolicyResult","NVDWorkerPeriodNs","NVDWorkerBudgetNs","NVDWorkerTimerWorkLoop",
        "NVDPollArms","NVDPollCallbacks","NVDPollCancelled","NVDPollLateCallbacks","NVDPollMaxLatenessNs","NVDReadyKicks"};
    uint64_t values[]={(uint32_t)workerPolicyResult,workerPeriodNs,workerBudgetNs,1,
        __atomic_load_n(&pollArms,__ATOMIC_RELAXED),__atomic_load_n(&pollCallbacks,__ATOMIC_RELAXED),
        __atomic_load_n(&pollCancelled,__ATOMIC_RELAXED),__atomic_load_n(&pollLateCallbacks,__ATOMIC_RELAXED),
        __atomic_load_n(&pollMaxLatenessNs,__ATOMIC_RELAXED),__atomic_load_n(&readyKicks,__ATOMIC_RELAXED)};
    for(unsigned i=0;i<10;++i)if(values[i]!=publishedScheduling[i] && owner->setProperty(keys[i],values[i],64))publishedScheduling[i]=values[i];
    const char *callKeys[4][6]={
        {"NVDRmSubmitCalls","NVDRmSubmitTotalNs","NVDRmSubmitMaxNs","NVDRmSubmitSlowCalls","NVDRmSubmitFailures","NVDRmSubmitInvalidClocks"},
        {"NVDRmPollCalls","NVDRmPollTotalNs","NVDRmPollMaxNs","NVDRmPollSlowCalls","NVDRmPollFailures","NVDRmPollInvalidClocks"},
        {"NVDFlipQueryCalls","NVDFlipQueryTotalNs","NVDFlipQueryMaxNs","NVDFlipQuerySlowCalls","NVDFlipQueryFailures","NVDFlipQueryInvalidClocks"},
        {"NVDFlipApplyCalls","NVDFlipApplyTotalNs","NVDFlipApplyMaxNs","NVDFlipApplySlowCalls","NVDFlipApplyFailures","NVDFlipApplyInvalidClocks"}};
    for(unsigned i=0;i<4;++i) {
        CallStats &s=callStats[i];uint64_t fields[]={__atomic_load_n(&s.calls,__ATOMIC_RELAXED),__atomic_load_n(&s.totalNs,__ATOMIC_RELAXED),
            __atomic_load_n(&s.maxNs,__ATOMIC_RELAXED),__atomic_load_n(&s.slow,__ATOMIC_RELAXED),
            __atomic_load_n(&s.failures,__ATOMIC_RELAXED),__atomic_load_n(&s.invalidClocks,__ATOMIC_RELAXED)};
        for(unsigned j=0;j<6;++j)if(fields[j]!=publishedCalls[i][j] && owner->setProperty(callKeys[i][j],fields[j],64))publishedCalls[i][j]=fields[j];
    }
    if(yieldApi.totals) {
        NvdYieldTotals totals={};yieldApi.totals(&totals);
        const char *yieldKeys[]={"NVDKmsYieldCalls","NVDKmsYieldTotalNs","NVDKmsYieldMaxNs",
            "NVDKmsYieldSlowCalls","NVDKmsYieldInvalidClocks","NVDKmsYieldScopeRefusals"};
        uint64_t yieldValues[]={totals.timing.calls,totals.timing.totalNs,totals.timing.maxNs,
            totals.timing.slow,totals.timing.invalidClocks,totals.scopeRefusals};
        for(unsigned i=0;i<6;++i)if(yieldValues[i]!=publishedYield[i] && owner->setProperty(yieldKeys[i],yieldValues[i],64))publishedYield[i]=yieldValues[i];
    }
    uint64_t ceFailures=__atomic_load_n(&ceTraceFailures,__ATOMIC_RELAXED),ceAvailable=ceApi.copyState!=nullptr;
    if(ceFailures!=publishedCeFailures && owner->setProperty("NVDCeTraceFailures",ceFailures,64))publishedCeFailures=ceFailures;
    if(ceAvailable!=publishedCeAvailable && owner->setProperty("NVDCeTraceAvailable",ceAvailable,64))publishedCeAvailable=ceAvailable;
}

void NvdOutputEngine::fault(int status) {
    cancelPoll();
    IOLockLock(lock); faulted = true; closing = true;
    if (active) nvd_target_quarantine(&targetSet, targetTicket);
    IOLockUnlock(lock);
    note(status==(int)kIOReturnTimeout?NVD_TIMEOUT:NVD_REJECTED, active ? sourceTicket.sequence : 0, 0, 0, status);
    finishFrameDiagnostic(NVD_FRAME_FAULTED);
    IOLog("NVDisplayOnly: native output stopped; pinned DMA/scanout resources retained (status %#x)\n", status);
}

void NvdOutputEngine::step() {
    // This private work loop serializes every invocation. Neither KMS calls nor RM
    // submission/polling runs while the producer's snapshot queue lock is held.
    IOLockLock(lock); bool stopped = closing, broken = faulted; IOLockUnlock(lock);
    if (broken) return;
    if (!active && !stopped) {
        IOLockLock(lock);
        bool taken = snapshot_take(&snapshots, &sourceTicket);
        unsigned target = NVD_NO_TARGET;
        for (unsigned t = 0; taken && t < NVD_TARGET_COUNT; ++t)
            if (nvd_target_begin(&targetSet, t, sourceTicket.sequence, bytes, &targetTicket)) { target = t; break; }
        if (taken && target == NVD_NO_TARGET) snapshot_finish(&snapshots, sourceTicket);
        active = taken && target != NVD_NO_TARGET;
        IOLockUnlock(lock);
        if (!active) return;
        frameStarted=mach_absolute_time();frameDmaPolls=frameFlipQueries=frameRmNs=frameKmsNs=frameMaxCallNs=0;
        frameDiagnosticOpen=true;frameDmaObserved=frameClockInvalid=false;
        priorFlipWaitAt=0;priorFlipWaited=false;
        note(NVD_WORKER_WAKE, sourceTicket.sequence); note(NVD_DMA_SUBMIT, sourceTicket.sequence, bytes);
        uint64_t callStart=mach_absolute_time();NV_STATUS status=rm.submit(targets[target].copies[sourceTicket.slot]);
        uint64_t callEnd=mach_absolute_time();
        if(status==NV_OK) { copying=true;waitingSince=callEnd; }
        recordCall(NVD_CALL_RM_SUBMIT,callStart,callEnd,(int)status,status==NV_OK);
        recordCeSubmit(status==NV_OK);
        if (status != NV_OK) { fault(kIOReturnIOError); return; }
    }
    if (!active) return;
    if (copying) {
        NvBool complete = NV_FALSE; NvU64 ns = 0;
        uint64_t callStart=mach_absolute_time();
        NV_STATUS status = rm.poll(targets[targetTicket.slot].copies[sourceTicket.slot], &complete, &ns);
        uint64_t callEnd=mach_absolute_time();
        recordCall(NVD_CALL_RM_POLL,callStart,callEnd,(int)status,status==NV_OK,status==NV_OK && complete?NVD_CALL_TERMINAL:0);
        if (status != NV_OK) { fault((int)status); return; }
        recordCeProgress(complete,callEnd);
        if (!complete) {
            uint64_t wall = 0; absolutetime_to_nanoseconds(mach_absolute_time() - waitingSince, &wall);
            if (wall > 100000000ull) { fault(kIOReturnTimeout); return; }
            schedulePoll(100,NVD_POLL_DMA); return;
        }
        uint64_t observedAt=mach_absolute_time(),observedNs=0;
        if(observedAt>=frameStarted)absolutetime_to_nanoseconds(observedAt-frameStarted,&observedNs);
        if(log && __atomic_load_n(&log->enabled,__ATOMIC_ACQUIRE) && observedNs>=7000000ull)
            nvd_slow_link_publish(slowLinkMailbox,{observedAt,sourceTicket.sequence,session});
        note(NVD_DMA_FENCE, sourceTicket.sequence, ns); // Host observation only: no invented GPU timestamp.
        IOLockLock(lock); bool valid = nvd_target_completed(&targetSet, targetTicket); IOLockUnlock(lock);
        if (!valid) { fault(kIOReturnNotPermitted); return; }
        copying = false;
    }
    // A previous accepted flip MUST have completed before its old front retires.
    NvBool pending = NV_TRUE;
    uint64_t queryStart=mach_absolute_time();bool queried=kms->getFlipPendingStatus(device, head, NVKMS_KAPI_LAYER_PRIMARY_IDX, &pending);
    uint64_t queryEnd=mach_absolute_time();
    recordCall(NVD_CALL_FLIP_QUERY,queryStart,queryEnd,(int)queried,queried,queried?(pending?NVD_CALL_PENDING:NVD_CALL_TERMINAL):0);
    if (!queried) { fault(kIOReturnIOError); return; }
    if (pending) {
        if(!priorFlipWaited) {
            priorFlipWaited=true;priorFlipWaitAt=queryEnd;
            note(NVD_PRIOR_FLIP_PENDING,sourceTicket.sequence,lastAcceptedFrame,0,0,
                NVD_PIPELINE_AVAILABLE|(lastAcceptedFrame?NVD_PIPELINE_PRIOR_KNOWN:0));
        }
        uint64_t wall = 0; absolutetime_to_nanoseconds(mach_absolute_time() - waitingSince, &wall);
        if (wall > 100000000ull) { fault(kIOReturnTimeout); return; }
        schedulePoll(250,NVD_POLL_FLIP); return;
    }
    uint64_t priorWaitNs=0;bool priorClockValid=!priorFlipWaited || queryEnd>=priorFlipWaitAt;
    if(priorFlipWaited && priorClockValid)absolutetime_to_nanoseconds(queryEnd-priorFlipWaitAt,&priorWaitNs);
    note(NVD_PRIOR_FLIP_WAIT,sourceTicket.sequence,priorWaitNs,lastAcceptedFrame,0,
        NVD_PIPELINE_AVAILABLE|(priorClockValid?0:NVD_PIPELINE_CLOCK_INVALID)|
        (priorFlipWaited?NVD_PIPELINE_WAITED:0)|(lastAcceptedFrame?NVD_PIPELINE_PRIOR_KNOWN:0));
    IOLockLock(lock); stopped = closing;
    bool valid = nvd_target_prior_latched(&targetSet) && nvd_target_matches(&targetSet, targetTicket);
    IOLockUnlock(lock);
    if (!valid) { fault(kIOReturnNotPermitted); return; }
    if (!stopped) {
        if (!submitSurface(targets[targetTicket.slot].surface)) {
            // No assumption about a refused commit's notifier slot or accepted work.
            fault(kIOReturnIOError); return;
        }
        IOLockLock(lock); valid = nvd_target_accepted(&targetSet, targetTicket); IOLockUnlock(lock);
        if (!valid) { fault(kIOReturnNotPermitted); return; }
        note(NVD_FLIP_SUBMIT, sourceTicket.sequence);
        lastAcceptedFrame=sourceTicket.sequence;
        __atomic_fetch_add(&submittedFrames,1,__ATOMIC_RELEASE);
    }
    IOLockLock(lock);
    valid = snapshot_finish(&snapshots, sourceTicket); active = false;
    bool ready=false;for(unsigned s=0;s<SNAPSHOT_SLOTS;++s)if(snapshots.state[s]==SNAP_READY)ready=true;
    IOLockUnlock(lock);
    if (!valid) { fault(kIOReturnNotPermitted); return; }
    finishFrameDiagnostic(stopped?NVD_FRAME_DRAINED:NVD_FRAME_ACCEPTED);
    // No timer/thread-pool detour for ready work. A producer racing after this
    // locked check signals its own wake, so an empty queue does not need polling.
    if (!stopped && ready) { __atomic_fetch_add(&readyKicks,1,__ATOMIC_RELAXED);wake->interruptOccurred(nullptr,nullptr,0); }
}

IOReturn NvdOutputEngine::applyGamma(NvdGammaOutput *gamma, NvKmsKapiSurface *boot) {
    if (!loop || !gamma || !boot) return kIOReturnNotReady;
    return loop->runAction(gammaAction, this, gamma, boot);
}
IOReturn NvdOutputEngine::gammaAction(OSObject *owner, void *color, void *boot, void *, void *) {
    auto *me = (NvdOutputEngine *)owner; auto *gamma = (NvdGammaOutput *)color;
    IOLockLock(me->lock); bool closed = me->closing || me->faulted; IOLockUnlock(me->lock);
    if (closed) return kIOReturnNotReady;
    NvKmsKapiSurface *surface = me->targetSet.front == NVD_NO_TARGET ? (NvKmsKapiSurface *)boot : me->targets[me->targetSet.front].surface;
    // A control/Gamma commit may become the actual prior primary flip. Do not
    // attribute its notifier to the last desktop frame merely by proximity.
    me->lastAcceptedFrame=0;
    IOReturn result = gamma->update(me->display, me->mode, surface);
    if (gamma->lease.uncertain) me->fault((int)result);
    return result;
}

bool NvdOutputEngine::submitSurface(NvKmsKapiSurface *surface) {
    bzero(request, sizeof(*request)); bzero(reply, sizeof(*reply));
    request->headsMask = 1u << head;
    NvKmsKapiHeadRequestedConfig &h = request->headRequestedConfig[head];
    h.modeSetConfig.bActive = NV_TRUE; h.modeSetConfig.numDisplays = 1; h.modeSetConfig.displays[0] = display;
    h.modeSetConfig.mode = mode; h.modeSetConfig.colorFormat = 3; h.modeSetConfig.olutFpNormScale = NVKMS_OLUT_FP_NORM_SCALE_DEFAULT;
    NvKmsKapiLayerRequestedConfig &layer = h.layerRequestedConfig[NVKMS_KAPI_LAYER_PRIMARY_IDX];
    layer.config.surface = surface;
    layer.config.srcWidth = layer.config.dstWidth = (NvU16)mode.timings.hVisible;
    layer.config.srcHeight = layer.config.dstHeight = (NvU16)mode.timings.vVisible;
    layer.config.compParams.compMode = NVKMS_COMPOSITION_BLENDING_MODE_OPAQUE;
    layer.config.tearing = NV_FALSE; layer.flags.surfaceChanged = NV_TRUE;
    NvdYieldProbe probe={};bool scoped=yieldApi.begin && yieldApi.end && yieldApi.begin(&probe);
    uint64_t callStart=mach_absolute_time();bool applied=kms->applyModeSetConfig(device, request, reply, NV_TRUE);
    uint64_t callEnd=mach_absolute_time();
    bool measured=scoped && yieldApi.end(&probe);
    bool accepted=applied && reply->flipResult == NV_KMS_FLIP_RESULT_SUCCESS;
    bool control=!active || surface!=targets[targetTicket.slot].surface;
    // The reply result is only meaningful when applied=true; the log flags retain that fact.
    recordCall(NVD_CALL_FLIP_APPLY,callStart,callEnd,(int)reply->flipResult,accepted,
        (applied?NVD_CALL_API_TRUE:0)|(control?NVD_CALL_CONTROL:0));
    if(log) {
        NvdLogRecord r={};r.tick=callEnd;r.session=session;r.head=head;r.frame=control?0:sourceTicket.sequence;
        r.kind=NVD_FLIP_YIELD;r.value0=probe.totalNs;r.value1=probe.calls;
        r.flags=(measured?NVD_BOUNDARY_AVAILABLE:0)|(probe.invalidClocks?NVD_BOUNDARY_CLOCK_INVALID:0)|
            (control?NVD_BOUNDARY_CONTROL:0);nvd_log_write(log,r);
    }
    return accepted;
}

bool NvdOutputEngine::shutdown(NvKmsKapiSurface *retainedHandoff) {
    // Stop/remove event sources only after the currently executing action has
    // returned. active=false alone does not prove the worker stopped touching us.
    IOWorkLoop *heldLoop=loop;
    if(!heldLoop)return shutdownLocked(retainedHandoff);
    heldLoop->retain();
    IOReturn result=heldLoop->runAction(shutdownAction,this,retainedHandoff);
    heldLoop->release();return result==kIOReturnSuccess;
}
IOReturn NvdOutputEngine::shutdownAction(OSObject *owner,void *surface,void *,void *,void *) {
    return ((NvdOutputEngine *)owner)->shutdownLocked((NvKmsKapiSurface *)surface)?kIOReturnSuccess:kIOReturnBusy;
}
bool NvdOutputEngine::shutdownLocked(NvKmsKapiSurface *retainedHandoff) {
    if (!lock) return releaseStorage();
    IOLockLock(lock); closing = true; bool busy = capturing || active || faulted; IOLockUnlock(lock);
    if (busy) return false;
    if (device && kms && targetSet.front != NVD_NO_TARGET) {
        NvBool pending = NV_TRUE;
        uint64_t queryStart=mach_absolute_time();bool queried=kms->getFlipPendingStatus(device, head, NVKMS_KAPI_LAYER_PRIMARY_IDX, &pending);
        uint64_t queryEnd=mach_absolute_time();
        recordCall(NVD_CALL_FLIP_QUERY,queryStart,queryEnd,(int)queried,queried,NVD_CALL_CONTROL|(queried?(pending?NVD_CALL_PENDING:NVD_CALL_TERMINAL):0));
        if (!queried || pending) return false;
        // The handoff surface/backing stays owned by the controller until after
        // this engine and its device have been quiesced. Never reuse a DMA target.
        if (!retainedHandoff) return false;
        for (const auto &target : targets) if (retainedHandoff == target.surface) return false;
        if (!handoff) {
            if (!submitSurface(retainedHandoff)) { fault(kIOReturnIOError); return false; }
            handoff = retainedHandoff; return false;
        }
        if (handoff != retainedHandoff) return false;
        // getFlipPendingStatus above proved the accepted handoff has completed.
        IOLockLock(lock); targetSet.front = targetSet.previous = NVD_NO_TARGET; IOLockUnlock(lock);
    }
    if (wake) wake->disable(); cancelPoll();if(timer)timer->cancelTimeout();
    if (!releaseStorage()) return false;
    note(NVD_SESSION_CLOSE);
    if (workerReference) { workerReference = false; release(); }
    return true;
}

bool NvdOutputEngine::releaseStorage() {
    for (auto &target : targets) for (auto &channel : target.copies)
        if (channel && rm.close(&channel) != NV_OK) return false;
    if (loop && wake) loop->removeEventSource(wake);
    if (loop && timer) loop->removeEventSource(timer);
    OSSafeReleaseNULL(wake); OSSafeReleaseNULL(timer); OSSafeReleaseNULL(loop);
    for (auto &target : targets) {
        if (target.surface) { kms->destroySurface(device, target.surface); target.surface = nullptr; }
        if (target.memory) { kms->freeMemory(device, target.memory); target.memory = nullptr; }
    }
    for (auto &source : sources) {
        if (source.memory) { if(source.prepared)source.memory->complete(kIODirectionInOut); source.memory->release(); source.memory = nullptr; source.prepared = false; }
        if (source.pages) { IOFree(source.pages, (size_t)source.count * sizeof(NvU64)); source.pages = nullptr; }
    }
    if (request) { IOFree(request, sizeof(*request)); request = nullptr; }
    if (reply) { IOFree(reply, sizeof(*reply)); reply = nullptr; }
    return true;
}

void NvdOutputEngine::free() {
    // An initialized engine owns a worker reference until a successful shutdown.
    // Partial setup cannot have submitted any GPU work and can be cleaned here.
    if (!workerReference) releaseStorage();
    if (lock) IOLockFree(lock);
    OSObject::free();
}
