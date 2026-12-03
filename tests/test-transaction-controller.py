"""Exercise the actual performTransaction body; diagnostics cannot change returns."""
from pathlib import Path
import subprocess
import tempfile
ROOT=Path(__file__).resolve().parents[1]
text=(ROOT/'native/desktop-bridge.cpp').read_text()
body=text[text.index('    IOReturn performTransaction('):text.index('    // This is source-consumption completion')].replace(' override','')
prefix=r'''
#include <cassert>
#include <cstdio>
#include <vector>
#include "display_log.h"
#include "boot-diagnostics.h"
#include "gamma-transaction.h"
using IOReturn=int;constexpr int kIOReturnSuccess=0,kIOReturnNotAttached=-1,kIOReturnBusy=-2,kIOReturnNotReady=-3;
static uint64_t tick=1000,op=0;
uint64_t mach_absolute_time() { return tick; }
extern "C" void absolutetime_to_nanoseconds(uint64_t ticks,uint64_t *ns) { *ns=ticks*4; }
uint64_t nvd_boot_id() { return ++op; }
void nvd_boot_record(uint64_t,NvdBootStage,bool,NvdBootDomain,int32_t,NvdBootReason,uint64_t,uint64_t,uint64_t,uint64_t) {}
struct OSObject {};struct IOSurface : OSObject {};
struct NvdHostSource { uint64_t id=0; };
struct NvdHostResource : OSObject {
    bool valid=true;
    bool sourceFor(IOSurface *,NvdHostSource &s,NvdBootReason *reason) { tick+=5;s.id=10;if(!valid)*reason=NVD_R_IDENTITY;return valid; }
    uint64_t diagnosticId() { return 8; }
};
#define OSDynamicCast(type,object) static_cast<type *>(object)
struct IOAccelDisplayPipeTransaction2 {
    unsigned id=7;uint64_t dirty=0;IOSurface surface;NvdHostResource resource;bool empty=false;
    unsigned getTransactionID() { return id; }
    uint64_t getTransactionDirtyBits() { return dirty; }
    OSObject *getPipePostGammaTable() { return nullptr; }
    IOSurface *getPlaneIOSurface(unsigned,unsigned) { return empty?nullptr:&surface; }
    OSObject *getPlaneResource(unsigned,unsigned) { return empty?nullptr:&resource; }
};
struct NvdFramebuffer {
    unsigned arrivals=0,captures=0;int gammaResult=0;bool copied=true,reverse=false;
    uint64_t transactionOperation=0;std::vector<NvdLogRecord> records;
    void transactionArrived() { ++arrivals; }
    IOReturn transactionGamma(OSObject *,uint64_t) { tick+=3;return gammaResult; }
    bool capture(IOSurface *,const NvdHostSource &,uint64_t transaction) {
        ++captures;transactionOperation=transaction;tick=reverse?tick-50:tick+10;return copied;
    }
    void recordPipeline(unsigned kind,uint64_t operation,uint64_t at,uint64_t a,uint64_t b,int result=0,unsigned flags=1) {
        NvdLogRecord r={};r.kind=kind;r.frame=operation;r.tick=at;r.value0=a;r.value1=b;r.result=result;r.flags=flags;records.push_back(r);
    }
};
struct Pipe {
    NvdFramebuffer storage;NvdFramebuffer *framebuffer=&storage;bool consumingSource=false;
    unsigned diagnosticId() { return 9; }
'''
suffix=r'''
};
int main() {
    for(unsigned scenario=0;scenario<7;++scenario) {
        Pipe p;IOAccelDisplayPipeTransaction2 t;tick=1000;
        switch(scenario) {
          case 1:t.empty=true;break;case 2:p.consumingSource=true;break;
          case 3:t.resource.valid=false;break;case 4:p.storage.copied=false;break;
          case 5:t.dirty=NVD_TRANSACTION_POST_GAMMA;p.storage.gammaResult=-8;break;
          case 6:p.storage.reverse=true;break;
        }
        int result=p.performTransaction(&t);
        assert(p.storage.records.size()==2 && p.storage.records[0].kind==NVD_TRANSACTION_BEGIN);
        auto end=p.storage.records.back();assert(end.kind==NVD_TRANSACTION_END && end.result==result);
        assert(p.storage.arrivals==1 && p.consumingSource==(scenario==2));
        if(scenario==0 || scenario==6) {
            assert(result==0 && p.storage.captures==1 && p.storage.transactionOperation==end.frame);
        } else if(scenario==1)assert(result==0 && p.storage.captures==0);
        else assert(result!=0);
        if(scenario==6)assert(end.flags&NVD_PIPELINE_CLOCK_INVALID);
        else assert(!(end.flags&NVD_PIPELINE_CLOCK_INVALID));
    }
    Pipe p;assert(p.performTransaction(nullptr)==kIOReturnNotAttached);
    assert(!(p.storage.records.front().flags&1) && !p.storage.arrivals);
    p.framebuffer=nullptr;assert(p.performTransaction(nullptr)==kIOReturnNotAttached);
    puts("PASS: actual transaction entry/exit, source operation provenance, unchanged empty/busy/error returns and no fake completion on invalid clocks");
}
'''
with tempfile.TemporaryDirectory(prefix='nvd-transaction-',dir='/private/tmp') as folder:
    source=Path(folder)/'test.cpp';source.write_text(prefix+body+suffix);binary=Path(folder)/'test'
    subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
                    '-I'+str(ROOT/'include'),'-I'+str(ROOT/'native'),source,'-o',binary],check=True)
    subprocess.run([binary],check=True)
