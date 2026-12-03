"""Exercise the actual source-access and VBL methods, including signal races."""
from pathlib import Path
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
text=(ROOT/'native/display-controller.cpp').read_text()
delivery=text[text.index('bool NvdFramebuffer::deliver('):text.index('void NvdFramebuffer::event(')]
source=text[text.index('void NvdFramebuffer::recordSource('):text.index('void NvdFramebuffer::dropSourceMaps(')]
link=text[text.index('void NvdFramebuffer::sampleDeviceLink('):text.index('void NvdFramebuffer::recordSource(')]
service=text[text.index('void NvdFramebuffer::service('):text.index('void NvdFramebuffer::sampleDeviceLink(')]
assert service.index('sampleDeviceLink()')<service.index('tryGate(NVD_GATE_SERVICE')
helpers=text[text.index('void NvdFramebuffer::recordPipeline('):text.index('void NvdFramebuffer::sampleDeviceLink(')]
prefix=r'''
#include <cassert>
#include <cstdio>
#include <map>
#include <string>
#include "display_log.h"
#include "timing-stats.h"
#include "boot-diagnostics.h"
#include "host-source-state.h"
#include "ce-diagnostics.h"
#include "pipeline-diagnostics.h"
static uint64_t tick=1000,operation=0;
uint64_t mach_absolute_time() { return tick; }
extern "C" void absolutetime_to_nanoseconds(uint64_t value,uint64_t *ns) { *ns=value*4; }
uint64_t nvd_boot_id() { return ++operation; }
void nvd_boot_record(uint64_t,NvdBootStage,bool,NvdBootDomain,int32_t,NvdBootReason,uint64_t,uint64_t,uint64_t,uint64_t) {}
using IOReturn=int32_t;constexpr IOReturn kIOReturnSuccess=0;
struct OSObject {};
struct Lock { bool held=false,available=true; };
using IOInterruptState=unsigned;
IOInterruptState IOSimpleLockLockDisableInterrupt(Lock *l) { assert(!l->held);l->held=true;return 0; }
void IOSimpleLockUnlockEnableInterrupt(Lock *l,IOInterruptState) { assert(l->held);l->held=false; }
bool IORecursiveLockTryLock(Lock *l) { if(!l->available)return false;assert(!l->held);l->held=true;return true; }
void IORecursiveLockLock(Lock *l) { assert(!l->held);l->held=true; }
void IORecursiveLockUnlock(Lock *l) { assert(l->held);l->held=false; }
constexpr unsigned kIODirectionOut=1,kIOMapReadOnly=2;
struct Map {
    char bytes[1024];uint64_t length=1024;
    uint64_t getLength() { return length; }uintptr_t getVirtualAddress() { return (uintptr_t)bytes; }
    void release() {}
};
struct IOMemoryDescriptor {
    Map mapping;unsigned pins=0,refs=0;bool prepareFails=false,mapFails=false;
    uint64_t getLength() { return 1024; }
    IOReturn prepare(unsigned dir) { assert(dir==kIODirectionOut);if(prepareFails)return -5;++pins;return 0; }
    void complete(unsigned dir) { assert(dir==kIODirectionOut && pins);--pins; }
    Map *map(unsigned options) { assert(options==kIOMapReadOnly);return mapFails?nullptr:&mapping; }
    void retain() { ++refs; }void release() { assert(refs);--refs; }
};
using IOMemoryMap=Map;
struct IOSurface {
    IOMemoryDescriptor memory;bool locked=false;int lockResult=0,unlockResult=0;unsigned unlocks=0;
    unsigned format=0x42475241u,id=7;bool reverseClock=false;
    unsigned getPixelFormat() { return format; }unsigned getSurfaceID() { return id; }
    uint64_t getWidth() { return 16; }uint64_t getHeight() { return 16; }uint64_t getBytesPerRow() { return 64; }
    IOMemoryDescriptor *getMemoryDescriptor() { return &memory; }
    IOReturn lockSurface(unsigned options,unsigned *) {
        assert(options==1 && !locked);if(reverseClock)tick-=100;else tick+=100;
        if(!lockResult)locked=true;return lockResult;
    }
    IOReturn unlockSurface(unsigned options,unsigned *) {
        assert(options==1 && locked);locked=false;++unlocks;tick+=5;return unlockResult;
    }
};
struct Engine {
    IOSurface *source=nullptr;bool ok=true;uint64_t op=0,epoch=0;unsigned captures=0;
    bool capture(const void *p,uint64_t bytes,uint64_t operation,uint64_t session) {
        assert(p && bytes==1024 && source->locked);++captures;op=operation;epoch=session;tick+=20;return ok;
    }
};
struct IOInterruptEventSource { unsigned signals=0;void interruptOccurred(void *,void *,int) { ++signals; } };
using IOFBInterruptProc=void (*)(OSObject *,void *);
struct NvdFramebuffer : OSObject {
    struct Interrupt { IOFBInterruptProc proc=nullptr;OSObject *target=nullptr;void *ref=nullptr;bool enabled=true;unsigned active=0; } vbl;
    Lock cb,fb;Lock *callbackLock=&cb,*gate=&fb;
    IOInterruptEventSource wake;IOInterruptEventSource *vblDelivery=&wake;unsigned nativeCallbacks=0;
    bool stopping=false,powered=true,connected=true,quarantine=false;unsigned head=0,current=0;
    uint64_t boundarySession=11,pendingVbl=0,firstVblTick=0,lastVblTick=0;
    uint64_t vblObserved=0,vblActions=0,vblSignals=0,vblBatched=0,vblSkew=0,vblUndelivered=0;
    NvdTimingStats vblTiming={},sourceTiming[2]={};
    NvdCeDiagnosticInterface ceApi={};
    NvdSlowLinkRequest pendingLinkRequest={};bool linkHasSample=false;uint32_t gatePath=0;
    uint64_t linkSampleAt=0,linkSampleTick=0;uint32_t linkResult=NVD_LINK_NO_INTERFACE,linkRaw=0;
    NvdTimingStats linkTiming={};uint64_t publishedLink[10];
    uint64_t publishedVbl[11];uint64_t publishedSource[2][6];
    NvdLogRing events={};Engine output;Engine *engine=&output;
    struct Mode { struct { uint64_t hVisible=16,vVisible=16; } timings; } modes[1];
    struct SourceMap { unsigned id=0;IOMemoryDescriptor *memory=nullptr;IOMemoryMap *map=nullptr; } sourceMaps[4];
    unsigned nextMap=0;std::map<std::string,uint64_t> properties;unsigned propertyWrites=0;bool propertyFail=false;
    NvdFramebuffer() {
        for(auto &v:publishedVbl)v=UINT64_MAX;
        for(auto &v:publishedLink)v=UINT64_MAX;
        for(auto &a:publishedSource)for(auto &v:a)v=UINT64_MAX;
        nvd_log_init(&events);assert(nvd_log_enable(&events,1));
    }
    unsigned rowBytes(unsigned) { return 64; }
    bool setProperty(const char *key,uint64_t value,unsigned bits) {
        assert(bits==64);++propertyWrites;if(propertyFail)return false;properties[key]=value;return true;
    }
    bool deliver(Interrupt &,uint64_t *started=nullptr);
    static void hardwareVblank(uint64_t,uint64_t);static void deliverVblank(OSObject *,IOInterruptEventSource *,int);
    void recordSource(unsigned,uint64_t,uint64_t,uint64_t,int);void publishBoundaries();
    void sampleDeviceLink();
    bool capture(IOSurface *,const NvdHostSource &,uint64_t transactionOperation=0);
    void recordPipeline(unsigned,uint64_t,uint64_t,uint64_t,uint64_t,int=0,unsigned=NVD_PIPELINE_AVAILABLE);
    uint32_t lockGate(unsigned);bool tryGate(unsigned,uint32_t &);void unlockGate(uint32_t);
};
using NvU64=uint64_t;
static unsigned familyCalls=0;
static void family(OSObject *,void *) { ++familyCalls;tick+=500; }
static bool linkReverse=false;static uint32_t linkStatus=NVD_LINK_OK;
static uint32_t readLink(void *opaque,uint32_t *raw) {
    auto &f=*(NvdFramebuffer *)opaque;assert(!f.fb.held);
    if(linkReverse)--tick;else tick+=25;*raw=0x2083;return linkStatus;
}
static NvdHostSource describe(IOSurface &s) {
    return {(uintptr_t)&s,(uintptr_t)&s.memory,16,16,64,1024,s.id,s.format};
}
static NvdLogRecord lastKind(NvdFramebuffer &f,unsigned kind) {
    NvdLogBatch b={};assert(nvd_log_read(&f.events,0,&b));
    for(unsigned i=(unsigned)b.count;i;--i)if(b.records[i-1].kind==kind)return b.records[i-1];
    assert(false);return {};
}
'''
suffix=r'''
int main() {
    { NvdFramebuffer f;tick=1000;f.ceApi.readLink=readLink;f.ceApi.deviceContext=&f;
      f.sampleDeviceLink();assert(f.linkTiming.calls==1 && f.linkTiming.totalNs==100 && f.linkRaw==0x2083);
      f.sampleDeviceLink();assert(f.linkTiming.calls==1);
      tick+=250000000;linkStatus=NVD_LINK_PM_UNAVAILABLE;f.sampleDeviceLink();
      assert(f.linkTiming.calls==2 && f.linkTiming.failures==1 && !f.linkRaw);
      auto r=lastKind(f,NVD_DEVICE_LINK);assert(r.result==NVD_LINK_PM_UNAVAILABLE && !(r.flags&NVD_BOUNDARY_AVAILABLE));
      tick+=250000000;linkStatus=NVD_LINK_OK;linkReverse=true;f.sampleDeviceLink();linkReverse=false;
      assert(f.linkTiming.invalidClocks==1 && (lastKind(f,NVD_DEVICE_LINK).flags&NVD_BOUNDARY_CLOCK_INVALID)); }
    { NvdFramebuffer f;IOSurface s;f.output.source=&s;auto source=describe(s);
      assert(f.capture(&s,source,77));assert(lastKind(f,NVD_TRANSACTION_SOURCE).frame==77 && lastKind(f,NVD_TRANSACTION_SOURCE).value0==f.output.op);assert(!s.locked && s.unlocks==1 && f.output.captures==1);
      assert(f.output.op && f.output.epoch==f.boundarySession);
      auto lock=lastKind(f,NVD_SOURCE_LOCK_CALL);assert(lock.value0==400 && lock.result==0);
      auto total=lastKind(f,NVD_SOURCE_CAPTURE);assert(total.frame==lock.frame && total.value0==500);
      assert(f.sourceTiming[0].calls==1 && f.sourceTiming[0].totalNs==400);
      f.propertyFail=true;f.publishBoundaries();assert(f.publishedSource[0][0]==UINT64_MAX);
      f.propertyFail=false;f.publishBoundaries();assert(f.properties["NVDSourceLockCalls"]==1);
      unsigned writes=f.propertyWrites;f.publishBoundaries();assert(f.propertyWrites==writes); }
    { NvdFramebuffer f;tick=1000;f.ceApi.readLink=readLink;f.ceApi.deviceContext=&f;
      f.sampleDeviceLink();uint64_t last=f.linkSampleAt;
      tick=last+124999999;f.pendingLinkRequest={tick-10,42,9};f.sampleDeviceLink();assert(f.linkTiming.calls==1);
      tick=last+125000000;f.sampleDeviceLink();assert(f.linkTiming.calls==2 && !f.pendingLinkRequest.frame);
      auto context=lastKind(f,NVD_LINK_SAMPLE_CONTEXT);assert(context.frame==42 && context.session==9 && context.value0==11);
      assert(context.value1==144 && !(context.flags&NVD_PIPELINE_CLOCK_INVALID));
      last=f.linkSampleAt;tick=last+125000000;f.sampleDeviceLink();assert(f.linkTiming.calls==2);
      f.pendingLinkRequest={tick-10,43,9};assert(nvd_log_enable(&f.events,0));f.sampleDeviceLink();assert(f.linkTiming.calls==2);
      tick=last-1;f.sampleDeviceLink();assert(f.linkTiming.calls==2); }
    { NvdFramebuffer f;IOSurface s;f.output.source=&s;auto source=describe(s);f.fb.available=false;f.gatePath=NVD_GATE_SERVICE;
      assert(!f.capture(&s,source));auto busy=lastKind(f,NVD_CAPTURE_GATE_BUSY);
      assert(busy.result==NVD_R_GATE_BUSY && busy.value0==NVD_GATE_SERVICE && busy.flags&NVD_PIPELINE_AVAILABLE);
      assert(!s.locked && s.unlocks==1); }
    for(unsigned reason=0;reason<8;++reason) {
      NvdFramebuffer f;IOSurface s;f.output.source=&s;auto source=describe(s);
      switch(reason) {
        case 0:s.format=0;break;case 1:s.lockResult=-9;break;case 2:++source.id;break;
        case 3:f.fb.available=false;break;case 4:s.memory.prepareFails=true;break;
        case 5:s.memory.mapFails=true;break;case 6:f.output.ok=false;break;case 7:s.unlockResult=-8;break;
      }
      assert(!f.capture(&s,source) && !s.locked);
      assert(s.unlocks==(reason<2?0u:1u));
      if(reason==5)assert(!s.memory.pins);
      assert(lastKind(f,NVD_SOURCE_CAPTURE).result!=0);
    }
    { NvdFramebuffer f;IOSurface s;f.output.source=&s;s.reverseClock=true;auto source=describe(s);
      assert(f.capture(&s,source));assert(f.sourceTiming[0].invalidClocks==1);
      assert(lastKind(f,NVD_SOURCE_LOCK_CALL).flags&NVD_BOUNDARY_CLOCK_INVALID); }
    { NvdFramebuffer f;f.vbl.proc=family;familyCalls=0;tick=1000;
      NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);tick+=50;
      NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);tick+=100000;
      uint64_t familyEntry=tick;NvdFramebuffer::deliverVblank(&f,&f.wake,2);
      assert(familyCalls==1 && !f.nativeCallbacks && !f.pendingVbl);
      auto r=lastKind(f,NVD_VBL_DELIVERY);assert(r.tick==familyEntry && r.value0==400200 && r.value1==2);
      assert((r.flags&(NVD_BOUNDARY_AVAILABLE|NVD_BOUNDARY_BATCHED|NVD_BOUNDARY_LATE))==
          (NVD_BOUNDARY_AVAILABLE|NVD_BOUNDARY_BATCHED|NVD_BOUNDARY_LATE));
      assert(!(r.flags&NVD_BOUNDARY_COUNT_SKEW));assert(f.vblTiming.slow==1);
      assert(f.vblObserved==2 && f.vblSignals==2 && f.vblBatched==1);
      // Residual event-source signal can arrive after pending accounting drained.
      NvdFramebuffer::deliverVblank(&f,&f.wake,1);r=lastKind(f,NVD_VBL_DELIVERY);
      assert(familyCalls==2 && !(r.flags&NVD_BOUNDARY_AVAILABLE) && (r.flags&NVD_BOUNDARY_COUNT_SKEW));
      f.vbl.enabled=false;NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);
      NvdFramebuffer::deliverVblank(&f,&f.wake,1);assert(familyCalls==2 && f.vblUndelivered==1);
      assert(!(lastKind(f,NVD_VBL_DELIVERY).flags&NVD_BOUNDARY_AVAILABLE));
      f.stopping=true;auto observed=f.vblObserved;NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);
      assert(f.vblObserved==observed && !f.nativeCallbacks); }
    { NvdFramebuffer f;f.vbl.proc=family;tick=1000;
      NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);tick=900;
      NvdFramebuffer::deliverVblank(&f,&f.wake,1);
      assert(f.vblTiming.invalidClocks==1 && !f.vblTiming.totalNs);
      assert(lastKind(f,NVD_VBL_DELIVERY).flags&NVD_BOUNDARY_CLOCK_INVALID);
      f.events.lock=1;NvdFramebuffer::deliverVblank(&f,&f.wake,1);f.events.lock=0;
      assert(f.events.lost>=2); }
    { NvdFramebuffer f;f.vbl.proc=family;tick=1000;
      NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);tick=900;
      NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);tick=1100;
      NvdFramebuffer::deliverVblank(&f,&f.wake,2);
      assert(f.vblTiming.invalidClocks==1 && (lastKind(f,NVD_VBL_DELIVERY).flags&NVD_BOUNDARY_CLOCK_INVALID));
      NvdFramebuffer::hardwareVblank((uintptr_t)&f,0);tick+=100;
      NvdFramebuffer::deliverVblank(&f,&f.wake,-1);
      assert(lastKind(f,NVD_VBL_SIGNALS).value0==UINT64_MAX);
      assert(lastKind(f,NVD_VBL_SIGNALS).flags&NVD_BOUNDARY_COUNT_SKEW); }
    puts("PASS: actual source lock/capture boundaries, balanced read-only access on errors, source links, actual family entry, VBL batching/races, unavailable clocks, nonblocking logs and property retries");
}
'''
with tempfile.TemporaryDirectory(prefix='nvd-boundary-',dir='/private/tmp') as folder:
    path=Path(folder);cpp=path/'test.cpp';cpp.write_text(prefix+helpers+delivery+link+source+suffix)
    binary=path/'test'
    subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror',
                    '-fsanitize=address,undefined','-DNVD_LOG_CAPACITY=256','-I'+str(ROOT/'native'),'-I'+str(ROOT/'include'),'-I'+str(ROOT/'upstream/kexts/NVRM/accel'),cpp,'-o',binary],check=True)
    subprocess.run([binary],check=True)
