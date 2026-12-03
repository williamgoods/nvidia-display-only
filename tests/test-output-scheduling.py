"""Run the production worker actions/step with deterministic timer and CE faults."""
from pathlib import Path
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
text=(ROOT/'native/output-engine.cpp').read_text()
assert 'timerEventSource(kIOTimerEventSourceOptionsPriorityWorkLoop, this, timerAction)' in text
assert 'timer->setTimeoutUS(0)' not in text
assert 'workerPolicyResult=thread_policy_set(' in text
assert 'note(NVD_WORKER_POLICY,0,workerPeriodNs,workerBudgetNs,workerPolicyResult)' in text
note=text[text.index('void NvdOutputEngine::note('):text.index('bool NvdOutputEngine::configure(')]
worker=text[text.index('void NvdOutputEngine::wakeAction('):text.index('IOReturn NvdOutputEngine::applyGamma(')]
submit=text[text.index('bool NvdOutputEngine::submitSurface('):text.index('bool NvdOutputEngine::shutdown(')]
controller=(ROOT/'native/display-controller.cpp').read_text()
assert 'elapsed>=1000000000ull' in controller and 'engine->publishScheduling(me)' in controller

prefix=r'''
#include <cassert>
#include <cstdio>
#include <map>
#include <string>
#include <strings.h>
#include <type_traits>
#include "IOKit/IOLib.h"
#include "nvkms-kapi.h"
#include "target-state.h"
#include "snapshot-ring.h"
#include "display_log.h"
#include "kms-yield.h"
#include "ce-diagnostics.h"
#include "pipeline-diagnostics.h"
constexpr IOReturn kIOReturnNotPermitted=0xe00002e2;
using NV_STATUS=int;constexpr int NV_OK=0;
static uint64_t tick=1000;
static uint64_t submitTicks=0,pollTicks=0,queryTicks=0,applyTicks=0;
static bool onLoop=false, gpuDone=false, flipPending=false, flipQueryFails=false;
static NvdLogRing journal;
uint64_t mach_absolute_time() { return tick; }
// Non-unit timebase catches accidental comparisons of ns with absolute ticks.
extern "C" void nanoseconds_to_absolutetime(uint64_t ns,uint64_t *out) { *out=ns/4; }
extern "C" void absolutetime_to_nanoseconds(uint64_t t,uint64_t *out) { *out=t*4; }
void IOLog(const char *,...) {}
struct OSObject {};
struct IOLock { bool held=false; };
void IOLockLock(IOLock *l) { assert(!l->held);l->held=true; }
void IOLockUnlock(IOLock *l) { assert(l->held);l->held=false; }
struct IOService {
    std::map<std::string,uint64_t> properties;unsigned writes=0;bool fail=false;
    bool setProperty(const char *key,uint64_t value,unsigned bits) {
        assert(bits==64);++writes;if(fail)return false;properties[key]=value;return true;
    }
};
struct IOInterruptEventSource {
    unsigned wakes=0;
    void interruptOccurred(void *,void *,int) { assert(onLoop);++wakes; }
};
struct IOTimerEventSource {
    unsigned arms=0,cancels=0,generation=0;uint64_t deadline=0;IOReturn result=0;
    IOReturn wakeAtTime(uint64_t time) { assert(onLoop);++arms;++generation;deadline=time;return result; }
    void cancelTimeout() { assert(onLoop);++cancels; }
};
struct Channel { NvdCeTrace trace={}; };
static bool ceTraceFail=false;
static int readCeState(const void *opaque,NvdCeTrace *out) {
    if(ceTraceFail)return 0;*out=((const Channel *)opaque)->trace;return 1;
}
using NvKmsKapiLayerRequestedConfig=std::remove_reference_t<decltype(NvKmsKapiHeadRequestedConfig{}.layerRequestedConfig[0])>;
struct NvdOutputEngine;static NvdOutputEngine *currentEngine=nullptr;
static NvdYieldProbe *yieldProbe=nullptr;static unsigned yieldEnds=0;
static bool yieldBeginOk=true,yieldEndOk=true;
static bool beginYield(NvdYieldProbe *p) { if(!yieldBeginOk)return false;*p={};yieldProbe=p;return true; }
static bool endYield(NvdYieldProbe *p) { assert(p==yieldProbe);++yieldEnds;yieldProbe=nullptr;return yieldEndOk; }
static bool applyQuery(NvKmsKapiDevice *,NvKmsKapiRequestedModeSetConfig *,NvKmsKapiModeSetReplyConfig *,bool);
struct FakeRM {
    unsigned submits=0,polls=0;int submitResult=0,pollResult=0;
    int submit(Channel *c) {
        assert(onLoop);++submits;tick+=submitTicks;c->trace={};
        auto &t=c->trace;t.version=1;t.bytes=sizeof(t);t.flags=1|2|4|16;t.runs=1;t.bytesTotal=4096;
        t.submittedBefore=40;t.completedBefore=39;t.submittedAfter=t.targetWork=41;return submitResult;
    }
    int poll(Channel *c,NvBool *done,NvU64 *ns) {
        assert(onLoop);++polls;tick+=pollTicks;*done=gpuDone;*ns=4321;
        auto &t=c->trace;++t.pollCount;t.flags|=8;if(gpuDone)t.flags|=32;
        t.observedCompleted=gpuDone?41:39;t.sharedSubmitted=41;return pollResult;
    }
};
static unsigned flipQueries=0;
static bool pendingQuery(NvKmsKapiDevice *,unsigned,unsigned,NvBool *out) {
    assert(onLoop);++flipQueries;tick+=queryTicks;*out=flipPending;return !flipQueryFails;
}
struct NvdOutputEngine : OSObject {
    IOLock storage;IOLock *lock=&storage;IOInterruptEventSource events;IOInterruptEventSource *wake=&events;
    IOTimerEventSource deadlines;IOTimerEventSource *timer=&deadlines;FakeRM rm;
    NvKmsKapiFunctionsTable table={};NvKmsKapiFunctionsTable *kms=&table;NvKmsKapiDevice object;NvKmsKapiDevice *device=&object;
    NvKmsKapiSurface surfaces[3]={};Channel channels[3][3];
    struct Target { NvKmsKapiSurface *surface;Channel *copies[3]; } targets[3];
    unsigned head=2;uint64_t bytes=4096,session=7,waitingSince=0,submittedFrames=0;
    NvdLogRing *log=&journal;NvdTargetSet targetSet={};SnapshotRing snapshots={};
    SnapshotTicket sourceTicket={};NvdTargetTicket targetTicket={};
    bool closing=false,capturing=false,active=false,copying=false,faulted=false;
    uint64_t workerPeriodNs=6944700,workerBudgetNs=1500000;int32_t workerPolicyResult=0;
    uint64_t pollArmedAt=0,pollDeadline=0,pollFrame=0;unsigned pollReason=0;bool pollArmed=false;
    uint64_t pollArms=0,pollCallbacks=0,pollCancelled=0,pollLateCallbacks=0,pollMaxLatenessNs=0,readyKicks=0;
    uint64_t publishedScheduling[10]={UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,
        UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX};
    struct CallStats { uint64_t calls=0,totalNs=0,maxNs=0,slow=0,failures=0,invalidClocks=0; } callStats[4]={};
    uint64_t publishedCalls[4][6]={
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX}};
    uint64_t frameStarted=0,frameDmaPolls=0,frameFlipQueries=0,frameRmNs=0,frameKmsNs=0,frameMaxCallNs=0;
    bool frameDiagnosticOpen=false,frameDmaObserved=false,frameClockInvalid=false;
    NvdYieldInterface yieldApi={};
    uint64_t publishedYield[6]={UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX};
    NvdCeDiagnosticInterface ceApi={};uint64_t ceTraceFailures=0,publishedCeFailures=UINT64_MAX,publishedCeAvailable=UINT64_MAX;
    uint64_t tracedProgress=0;bool haveTracedProgress=false;
    NvdSlowLinkMailbox slowLinkMailbox={};uint64_t lastAcceptedFrame=0,priorFlipWaitAt=0;bool priorFlipWaited=false;
    NvKmsKapiRequestedModeSetConfig requestStorage={};NvKmsKapiRequestedModeSetConfig *request=&requestStorage;
    NvKmsKapiModeSetReplyConfig replyStorage={};NvKmsKapiModeSetReplyConfig *reply=&replyStorage;
    NvKmsKapiDisplay display=9;NvKmsKapiDisplayMode mode={};
    unsigned flips=0;bool submitFlipFails=false,applyApiFails=false;
    NvdOutputEngine() {
        tick=1000;gpuDone=flipPending=flipQueryFails=false;flipQueries=0;
        submitTicks=pollTicks=queryTicks=applyTicks=0;currentEngine=this;
        nvd_log_init(log);assert(nvd_log_enable(log,1));snapshot_init(&snapshots);nvd_targets_init(&targetSet,session);
        table.getFlipPendingStatus=pendingQuery;table.applyModeSetConfig=applyQuery;
        mode.timings.hVisible=16;mode.timings.vVisible=64;
        for(unsigned i=0;i<3;++i) {
            assert(nvd_target_bind(&targetSet,i,i+1,i+11,bytes));targets[i].surface=&surfaces[i];
            for(unsigned j=0;j<3;++j)targets[i].copies[j]=&channels[i][j];
        }
    }
    static void wakeAction(OSObject *,IOInterruptEventSource *,int);
    static void timerAction(OSObject *,IOTimerEventSource *);
    void schedulePoll(unsigned,unsigned);void cancelPoll();bool pollExpired();void publishScheduling(IOService *);
    void recordQueueDrops(const NvdQueueProbe &,uint64_t,unsigned);
    void step();void fault(int);void note(unsigned,uint64_t=0,uint64_t=0,uint64_t=0,int=0,unsigned=0);
    void recordCall(unsigned,uint64_t,uint64_t,int,bool,unsigned=0);void finishFrameDiagnostic(unsigned);
    bool copyCeTrace(NvdCeTrace &);void recordCeSubmit(bool);void recordCeProgress(bool,uint64_t);
    bool submitSurface(NvKmsKapiSurface *);
};
static bool applyQuery(NvKmsKapiDevice *,NvKmsKapiRequestedModeSetConfig *request,NvKmsKapiModeSetReplyConfig *reply,bool) {
    auto &e=*currentEngine;assert(onLoop);tick+=applyTicks;
    if(yieldProbe) { yieldProbe->calls=2;yieldProbe->totalNs=applyTicks*4; }
    if(e.active) {
        assert(flipQueries && !e.copying && e.frameDiagnosticOpen);
        assert(request->headRequestedConfig[e.head].layerRequestedConfig[0].config.surface==e.targets[e.targetTicket.slot].surface);
        assert(e.targetSet.targets[e.targetTicket.slot].state==NVD_TARGET_READY);
        assert(e.targetTicket.slot!=e.targetSet.front && e.targetTicket.slot!=e.targetSet.previous);
    }
    ++e.flips;reply->flipResult=e.submitFlipFails?NV_KMS_FLIP_RESULT_ERROR:NV_KMS_FLIP_RESULT_SUCCESS;
    return !e.applyApiFails;
}
static void publish(NvdOutputEngine &e) {
    SnapshotTicket ticket={};assert(snapshot_begin(&e.snapshots,&ticket));assert(snapshot_publish(&e.snapshots,ticket));
}
static NvdLogRecord lastRecord() {
    NvdLogBatch batch={};assert(nvd_log_read(&journal,0,&batch) && batch.count);return batch.records[batch.count-1];
}
static NvdLogRecord kindRecord(unsigned kind) {
    NvdLogBatch batch={};assert(nvd_log_read(&journal,0,&batch));
    for(unsigned i=0;i<batch.count;++i)if(batch.records[i].kind==kind)return batch.records[i];
    assert(false);return {};
}
static NvdLogRecord lastKindRecord(unsigned kind) {
    NvdLogBatch batch={};assert(nvd_log_read(&journal,0,&batch));
    for(unsigned i=batch.count;i>0;--i)if(batch.records[i-1].kind==kind)return batch.records[i-1];
    assert(false);return {};
}
static void fire(NvdOutputEngine &e,uint64_t lateNs=0) {
    assert(e.pollArmed);tick=e.pollDeadline+lateNs/4;NvdOutputEngine::timerAction(&e,e.timer);
}
'''

suffix=r'''
int main() {
    onLoop=true;
    { NvdOutputEngine e;e.ceApi.copyState=readCeState;ceTraceFail=false;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(kindRecord(NVD_CE_PLAN).value0==4096 && kindRecord(NVD_CE_SUBMIT_WORK).value0==41);
      assert(kindRecord(NVD_CE_PROGRESS).value0==39 && kindRecord(NVD_CE_PROGRESS).result==1);
      fire(e);gpuDone=true;fire(e);assert(e.rm.polls==3 && e.flips==1 && !e.ceTraceFailures); }
    { NvdOutputEngine e;e.ceApi.copyState=readCeState;ceTraceFail=true;gpuDone=true;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.flips==1 && !e.faulted && e.ceTraceFailures==2 && !(kindRecord(NVD_CE_PLAN).flags&NVD_CE_AVAILABLE));
      ceTraceFail=false; }
    { NvdOutputEngine e;e.yieldApi.begin=beginYield;e.yieldApi.end=endYield;
      yieldEnds=0;yieldBeginOk=yieldEndOk=true;applyTicks=250000;gpuDone=true;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      auto r=kindRecord(NVD_FLIP_YIELD);assert((r.flags&NVD_BOUNDARY_AVAILABLE) && r.value0==1000000 && r.value1==2);
      assert(yieldEnds==1 && !yieldProbe && e.flips==1); }
    { NvdOutputEngine e;e.yieldApi.begin=beginYield;e.yieldApi.end=endYield;
      yieldBeginOk=false;yieldEnds=0;gpuDone=true;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(!(kindRecord(NVD_FLIP_YIELD).flags&NVD_BOUNDARY_AVAILABLE) && !yieldEnds && e.flips==1);
      yieldBeginOk=true; }
    { NvdOutputEngine e;e.yieldApi.begin=beginYield;e.yieldApi.end=endYield;
      yieldEnds=0;gpuDone=true;e.applyApiFails=true;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(yieldEnds==1 && !yieldProbe && e.faulted && (kindRecord(NVD_FLIP_YIELD).flags&NVD_BOUNDARY_AVAILABLE)); }
    { NvdOutputEngine e;NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(!e.rm.submits && !e.timer->arms && !e.wake->wakes); }
    { NvdOutputEngine e;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.active && e.copying && !e.flips && e.pollArmed);
      assert(e.pollDeadline==tick+25000 && e.pollReason==NVD_POLL_DMA);
      assert(e.targetSet.targets[e.targetTicket.slot].state==NVD_TARGET_COPYING);
      fire(e);assert(e.rm.polls==2 && !e.flips && e.pollCallbacks==1 && e.pollArms==2);
      gpuDone=true;flipPending=true;fire(e);
      assert(!e.copying && e.active && !e.flips && e.pollReason==NVD_POLL_FLIP);
      assert(e.pollDeadline==tick+62500);
      flipPending=false;fire(e);
      assert(e.submittedFrames==1 && !e.active && !e.pollArmed && !e.wake->wakes);
      assert(e.targetSet.front!=NVD_NO_TARGET); }
    { NvdOutputEngine e;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      unsigned oldGeneration=e.timer->generation;unsigned polls=e.rm.polls;
      NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.pollCancelled==1 && e.timer->generation!=oldGeneration && e.rm.polls==polls+1);
      e.cancelPoll();polls=e.rm.polls;NvdOutputEngine::timerAction(&e,e.timer);
      assert(e.rm.polls==polls && !e.pollCallbacks && !e.pollArmed); }
    { NvdOutputEngine e;e.sourceTicket.sequence=99;e.schedulePoll(100,NVD_POLL_DMA);
      tick=e.pollDeadline+9000000/4;assert(e.pollExpired());
      auto r=lastRecord();assert(r.kind==NVD_WORKER_POLL && r.frame==99 && r.result==0);
      assert(r.value0==100000 && r.value1==9100000 && r.flags==(NVD_POLL_DMA|NVD_POLL_LATE));
      assert(e.pollLateCallbacks==1 && e.pollMaxLatenessNs==9000000);
      e.pollCallbacks=31;e.schedulePoll(250,NVD_POLL_FLIP);tick=e.pollDeadline;
      assert(e.pollExpired());r=lastRecord();assert(r.flags==(NVD_POLL_FLIP|NVD_POLL_SAMPLED)); }
    { NvdOutputEngine e;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);publish(e);
      gpuDone=true;fire(e);assert(e.readyKicks==1 && e.wake->wakes==1 && !e.pollArmed);
      unsigned front=e.targetSet.front;NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.submittedFrames==2 && e.targetSet.front!=front && e.targetSet.previous==front);
      assert(e.wake->wakes==1 && e.readyKicks==1); }
    { NvdOutputEngine e;e.timer->result=kIOReturnIOError;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.faulted && e.closing && !e.pollArmed && !e.pollArms && !e.flips);
      assert(e.targetSet.targets[e.targetTicket.slot].state==NVD_TARGET_QUARANTINED);
      NvdLogBatch b={};assert(nvd_log_read(&journal,0,&b));bool raw=false;
      for(unsigned i=0;i<b.count;++i)if(b.records[i].kind==NVD_WORKER_POLL) {
          raw=true;assert(b.records[i].result==(int32_t)kIOReturnIOError && (b.records[i].flags&NVD_POLL_ARM_FAILED));
      }assert(raw);unsigned polls=e.rm.polls;NvdOutputEngine::timerAction(&e,e.timer);assert(e.rm.polls==polls); }
    { NvdOutputEngine e;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      tick+=100000001/4+1;NvdOutputEngine::timerAction(&e,e.timer);
      assert(e.faulted && !e.flips && e.targetSet.targets[e.targetTicket.slot].state==NVD_TARGET_QUARANTINED); }
    { NvdOutputEngine e;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);e.rm.pollResult=17;fire(e);
      assert(e.faulted && !e.flips && !e.pollArmed); }
    { NvdOutputEngine e;gpuDone=true;flipQueryFails=true;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.faulted && !e.flips && !e.submittedFrames); }
    { NvdOutputEngine e;gpuDone=true;e.submitFlipFails=true;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.faulted && !e.submittedFrames && !e.pollArmed); }
    { NvdOutputEngine e;tick=UINT64_MAX-1;e.schedulePoll(100,NVD_POLL_DMA);assert(e.faulted && !e.timer->arms); }
    { NvdOutputEngine e;e.schedulePoll(0,NVD_POLL_DMA);assert(e.faulted && !e.timer->arms); }
    { NvdOutputEngine e;e.schedulePoll(100,7);assert(e.faulted && !e.timer->arms); }
    { NvdOutputEngine e;IOService owner;e.publishScheduling(&owner);assert(owner.writes==36);
      e.publishScheduling(&owner);assert(owner.writes==36);
      assert(owner.properties["NVDWorkerTimerWorkLoop"]==1 && owner.properties["NVDWorkerPolicyResult"]==0);
      assert(owner.properties["NVDWorkerPeriodNs"]==6944700);
      e.readyKicks=7;e.workerPolicyResult=4;owner.fail=true;e.publishScheduling(&owner);
      owner.fail=false;e.publishScheduling(&owner);
      assert(owner.properties["NVDReadyKicks"]==7 && owner.properties["NVDWorkerPolicyResult"]==4); }
    { NvdOutputEngine e;submitTicks=10;pollTicks=20;queryTicks=30;applyTicks=40;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);fire(e);gpuDone=true;flipPending=true;fire(e);
      flipPending=false;fire(e);
      auto counts=kindRecord(NVD_FRAME_CALLS),times=kindRecord(NVD_FRAME_CALL_TIME),wall=kindRecord(NVD_FRAME_WORKER_TIME);
      assert(counts.value0==3 && counts.value1==2 && counts.flags==(NVD_FRAME_ACCEPTED|NVD_FRAME_DMA_OBSERVED));
      assert(times.value0==280 && times.value1==400 && wall.value1==160 && !e.frameDiagnosticOpen);
      assert(e.callStats[0].calls==1 && e.callStats[1].calls==3 && e.callStats[2].calls==2 && e.callStats[3].calls==1);
      assert(e.callStats[1].totalNs==240 && e.callStats[3].maxNs==160);
      IOService owner;e.publishScheduling(&owner);assert(owner.properties["NVDRmPollCalls"]==3); }
    { NvdOutputEngine e;e.rm.submitResult=17;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      auto call=kindRecord(NVD_OUTPUT_CALL),frame=kindRecord(NVD_FRAME_CALLS);
      assert(call.result==17 && !(call.flags&NVD_CALL_OK) && frame.flags==NVD_FRAME_FAULTED);
      assert(!e.frameDmaObserved && !e.frameDiagnosticOpen && e.callStats[0].failures==1); }
    { NvdOutputEngine e;gpuDone=true;e.applyApiFails=true;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.faulted && !e.submittedFrames && e.callStats[3].failures==1);
      assert(kindRecord(NVD_FRAME_CALLS).flags==(NVD_FRAME_FAULTED|NVD_FRAME_DMA_OBSERVED)); }
    { NvdOutputEngine e;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);e.closing=true;gpuDone=true;fire(e);
      assert(!e.flips && kindRecord(NVD_FRAME_CALLS).flags==(NVD_FRAME_DRAINED|NVD_FRAME_DMA_OBSERVED)); }
    { NvdOutputEngine e;uint64_t start=tick;tick+=62500;e.recordCall(NVD_CALL_RM_POLL,start,tick,0,true);
      auto call=lastRecord();assert(call.value0==250000 && (call.flags&NVD_CALL_SLOW));
      assert(e.callStats[1].slow==1 && e.callStats[1].maxNs==250000);
      for(unsigned i=1;i<32;++i)e.recordCall(NVD_CALL_RM_POLL,tick,tick,0,true);
      call=lastRecord();assert(call.flags&NVD_CALL_SAMPLED);
      e.recordCall(NVD_CALL_RM_POLL,tick+1,tick,0,true);call=lastRecord();
      assert(call.flags&NVD_CALL_CLOCK_INVALID);assert(e.callStats[1].invalidClocks==1 && !e.faulted); }
    { NvdOutputEngine e;e.frameDiagnosticOpen=true;e.sourceTicket.sequence=77;
      e.recordCall(NVD_CALL_FLIP_QUERY,tick,tick,1,true,NVD_CALL_CONTROL|NVD_CALL_TERMINAL);
      auto call=lastRecord();assert(call.frame==0 && (call.flags&NVD_CALL_CONTROL) && !e.frameFlipQueries); }
    { NvdOutputEngine e;uint64_t end=tick;tick+=1000;
      e.recordCall(NVD_CALL_RM_SUBMIT,end-10,end,0,true);
      auto call=lastRecord();assert(call.tick==end && call.value0==40); }
    { NvdOutputEngine e;gpuDone=true;journal.lock=1;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);journal.lock=0;
      assert(e.submittedFrames==1 && !e.faulted && !e.frameDiagnosticOpen && journal.lost>0); }
    { NvdOutputEngine e;e.log=nullptr;gpuDone=true;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      assert(e.submittedFrames==1 && e.callStats[0].calls==1 && e.callStats[1].calls==1 && !e.faulted); }
    { NvdOutputEngine e;gpuDone=true;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      auto r=lastKindRecord(NVD_PRIOR_FLIP_WAIT);
      assert(r.value0==0 && r.value1==0 && r.flags==NVD_PIPELINE_AVAILABLE);
      assert(e.lastAcceptedFrame==1);
      publish(e);flipPending=true;NvdOutputEngine::wakeAction(&e,e.wake,1);
      r=lastKindRecord(NVD_PRIOR_FLIP_PENDING);
      assert(r.frame==2 && r.value0==1 && r.flags==(NVD_PIPELINE_AVAILABLE|NVD_PIPELINE_PRIOR_KNOWN));
      flipPending=false;fire(e);r=lastKindRecord(NVD_PRIOR_FLIP_WAIT);
      assert(r.frame==2 && r.value0==250000 && r.value1==1);
      assert(r.flags==(NVD_PIPELINE_AVAILABLE|NVD_PIPELINE_PRIOR_KNOWN|NVD_PIPELINE_WAITED));
      assert(e.lastAcceptedFrame==2 && e.submittedFrames==2 && !e.faulted); }
    { NvdOutputEngine e;gpuDone=flipPending=true;publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);
      tick=e.priorFlipWaitAt-1;flipPending=false;e.step();auto r=lastKindRecord(NVD_PRIOR_FLIP_WAIT);
      assert(r.value0==0 && r.flags==(NVD_PIPELINE_AVAILABLE|NVD_PIPELINE_CLOCK_INVALID|NVD_PIPELINE_WAITED));
      assert(e.submittedFrames==1 && !e.faulted); }
    { NvdOutputEngine e;gpuDone=true;submitTicks=1750000;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);NvdSlowLinkRequest r={};
      assert(nvd_slow_link_copy(e.slowLinkMailbox,r));
      assert(r.tick==tick && r.frame==1 && r.session==e.session && e.submittedFrames==1); }
    { NvdOutputEngine e;gpuDone=true;submitTicks=1749999;
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);NvdSlowLinkRequest r={};
      assert(!nvd_slow_link_copy(e.slowLinkMailbox,r) && e.submittedFrames==1); }
    { NvdOutputEngine e;gpuDone=true;submitTicks=2000000;assert(nvd_log_enable(e.log,0));
      publish(e);NvdOutputEngine::wakeAction(&e,e.wake,1);NvdSlowLinkRequest r={};
      assert(!nvd_slow_link_copy(e.slowLinkMailbox,r) && e.submittedFrames==1 && !e.faulted); }
    puts("PASS: actual worker scheduling, timer cancellation/latency, direct ready wake, measured prior flip waits, slow-CE requests, real completion/retirement and fault quarantine");
}
'''

with tempfile.TemporaryDirectory(prefix='nvd-worker-test-',dir='/private/tmp') as folder:
    source=Path(folder)/'worker.cpp';source.write_text(prefix+note+worker+submit+suffix)
    binary=Path(folder)/'worker'
    subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
                    '-I'+str(ROOT/'tests/gamma-mocks'),'-I'+str(ROOT/'native'),'-I'+str(ROOT/'include'),
                    '-I'+str(ROOT/'upstream/kexts/NVRM/accel'),source,'-o',binary],check=True)
    subprocess.run([binary],check=True)
