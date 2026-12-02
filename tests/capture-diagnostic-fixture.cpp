// Test-only kernel API stand-ins; real capture methods are inserted by the
// differential runner without changing their control flow or return values.
#include <array>
#include <cassert>
#include <cstdio>
#include "host-source-state.h"
#include "boot-diagnostics.h"
using IOReturn=int;
enum { kIOReturnSuccess=0,kIODirectionOut=1,kIOMapReadOnly=1 };
static uint64_t sequence=0;
uint64_t nvd_boot_id() { return ++sequence; }
void nvd_boot_record(uint64_t,NvdBootStage,bool,NvdBootDomain,int32_t,NvdBootReason,uint64_t,uint64_t,uint64_t,uint64_t) {}
struct IOMemoryMap {
    uint64_t length=14745600;unsigned releases=0;
    uint64_t getLength() const { return length; }
    uintptr_t getVirtualAddress() const { return 1; }
    void release() { ++releases; }
};
struct IOMemoryDescriptor {
    uint64_t length=14745600;unsigned prepares=0,completes=0,maps=0,retains=0,releases=0;
    IOReturn prepareResult=0;bool failMap=false;IOMemoryMap mapObject;
    uint64_t getLength() const { return length; }
    IOReturn prepare(int direction) { assert(direction==kIODirectionOut);++prepares;return prepareResult; }
    IOReturn complete(int direction) { assert(direction==kIODirectionOut);++completes;return 0; }
    IOMemoryMap *map(int flags) { assert(flags==kIOMapReadOnly);++maps;return failMap?nullptr:&mapObject; }
    void retain() { ++retains; }
    void release() { ++releases; }
};
struct IOSurface {
    IOMemoryDescriptor *memory=nullptr;unsigned format=0x42475241u,id=7,locks=0,unlocks=0;
    uint64_t width=2560,height=1440,pitch=10240;IOReturn lockResult=0,unlockResult=0;
    unsigned getPixelFormat() const { return format; }
    IOReturn lockSurface(unsigned flags,unsigned *seed) { assert(flags==1);++locks;*seed=12;return lockResult; }
    IOReturn unlockSurface(unsigned flags,unsigned *seed) { assert(flags==1 && !seed);++unlocks;return unlockResult; }
    IOMemoryDescriptor *getMemoryDescriptor() const { return memory; }
    uint64_t getWidth() const { return width; }
    uint64_t getHeight() const { return height; }
    uint64_t getBytesPerRow() const { return pitch; }
    unsigned getSurfaceID() const { return id; }
};
struct Gate { unsigned tries=0,unlocks=0;bool busy=false; };
static bool IORecursiveLockTryLock(Gate *gate) { ++gate->tries;return !gate->busy; }
static void IORecursiveLockUnlock(Gate *gate) { ++gate->unlocks; }
struct Engine { bool ok=true;unsigned captures=0;bool capture(const void *,uint64_t) { ++captures;return ok; } };
struct FramebufferFixture {
    struct Timing { uint64_t hVisible=2560,vVisible=1440; };
    struct Mode { Timing timings; } modes[1];
    unsigned current=0,nextMap=0;bool stopping=false,powered=true,connected=true,quarantine=false;
    Engine engineObject;Engine *engine=&engineObject;Gate gateObject;Gate *gate=&gateObject;
    struct Source { unsigned id=0;IOMemoryDescriptor *memory=nullptr;IOMemoryMap *map=nullptr; } sourceMaps[4];
    unsigned rowBytes(unsigned) const { return 10240; }
};
struct BaselineFramebuffer : FramebufferFixture { bool capture(IOSurface *,const NvdHostSource &); };
struct CandidateFramebuffer : FramebufferFixture { bool capture(IOSurface *,const NvdHostSource &); };

// CAPTURE_METHODS

using Outcome=std::array<uint64_t,14>;
template<class Framebuffer> static Outcome run(unsigned scenario) {
    Framebuffer fb;IOMemoryDescriptor memory;IOSurface surface;surface.memory=&memory;
    IOSurface *input=&surface;
    switch(scenario) {
        case 1:input=nullptr;break;
        case 2:surface.format=0;break;
        case 3:surface.lockResult=-3;break;
        case 5:surface.width=2559;break;
        case 6:fb.stopping=true;break;
        case 7:fb.powered=false;break;
        case 8:fb.connected=false;break;
        case 9:fb.quarantine=true;break;
        case 10:fb.engine=nullptr;break;
        case 11:surface.memory=nullptr;break;
        case 12:memory.length=1;break;
        case 13:memory.prepareResult=-7;break;
        case 14:memory.failMap=true;break;
        case 15:memory.mapObject.length=1;break;
        case 16:fb.engineObject.ok=false;break;
        case 17:surface.unlockResult=-9;break;
        case 18:fb.gateObject.busy=true;break;
        case 19:fb.sourceMaps[0]={7,&memory,&memory.mapObject};break;
        case 21:surface.pitch=1;break;
    }
    NvdHostSource source={(uintptr_t)&surface,(uintptr_t)surface.memory,surface.width,surface.height,
        surface.pitch,memory.length,surface.id,surface.format};
    if(scenario==4)++source.id;
    if(scenario==20)++source.memory;
    bool result=fb.capture(input,source);
    for(auto &cached:fb.sourceMaps) {
        if(cached.map)cached.map->release();
        if(cached.memory) { cached.memory->complete(kIODirectionOut);cached.memory->release(); }
    }
    return {result,surface.locks,surface.unlocks,memory.prepares,memory.completes,memory.maps,
        memory.retains,memory.releases,memory.mapObject.releases,fb.engineObject.captures,
        fb.gateObject.tries,fb.gateObject.unlocks,fb.nextMap,surface.id};
}
int main() {
    for(unsigned scenario=0;scenario<22;++scenario) {
        Outcome before=run<BaselineFramebuffer>(scenario),after=run<CandidateFramebuffer>(scenario);
        assert(before==after);
        assert(bool(after[0])==(scenario==0 || scenario==19));
    }
    puts("PASS: 22 capture paths match frozen 0.1.3 return values, locking, pin/map cleanup and snapshot calls");
}
