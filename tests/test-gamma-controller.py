"""Exercise the actual controller setters and engine gamma workloop routing."""
from pathlib import Path
import subprocess
import tempfile
ROOT=Path(__file__).resolve().parents[1]
engine=(ROOT/'native/output-engine.cpp').read_text()
engine=engine[engine.index('IOReturn NvdOutputEngine::applyGamma('):engine.index('bool NvdOutputEngine::submitSurface(')]
controller=(ROOT/'native/display-controller.cpp').read_text()
setters=controller[controller.index('IOReturn NvdFramebuffer::setGammaTable('):controller.index('class IOAccelDisplayPipeGammaTable2')]
transaction=controller[controller.index('class IOAccelDisplayPipeGammaTable2'):controller.index('IOReturn NvdFramebuffer::getAttributeForConnection(')]
# Full modesets stage before submit and complete only after the fresh notifier.
mode=controller[controller.index('bool NvdFramebuffer::applyBoot('):controller.index('IOReturn NvdFramebuffer::enableController(')]
assert mode.index('gamma->stage(')<mode.index('kms->applyModeSetConfig(')<mode.index('gamma->submitted(')<mode.index('kms->getFlipPendingStatus(')<mode.index('gamma->completed(')
bridge=(ROOT/'native/desktop-bridge.cpp').read_text()
perform=bridge[bridge.index('IOReturn performTransaction('):bridge.index('bool isTransactionComplete(')]
assert perform.index('framebuffer->transactionGamma(')<perform.index('if(!surface && !t->getPlaneResource(')
prefix=r'''
#include <cassert>
#include "pipeline-diagnostics.h"
#include <cstdio>
#include "IOKit/IOLib.h"
#include "nvkms-kapi.h"
#include "gamma-table.h"
#include "gamma-transaction.h"
#include "display_log.h"
#define NVD_NO_TARGET 3u
static bool gammaClassValid=true;
bool nvd_test_nomemory=false;
struct OSObject { uint64_t objectHeader[2]={};bool metaCast(const char *) { return gammaClassValid; } };
struct Lock { bool held=false; };
static bool gateHeld=false,loopHeld=false,expectLoop=true;
void IORecursiveLockLock(Lock *l) { assert(!l->held);l->held=gateHeld=true; }
void IORecursiveLockUnlock(Lock *l) { assert(l->held);l->held=gateHeld=false; }
void IOLockLock(Lock *) {}
void IOLockUnlock(Lock *) {}
void IOLog(const char *,...) {}
uint64_t mach_absolute_time() { return 1; }
struct Loop {
    using Action=IOReturn (*)(OSObject *,void *,void *,void *,void *);
    IOReturn runAction(Action a,OSObject *owner,void *p,void *q) {
        assert(gateHeld && !loopHeld);loopHeld=true;IOReturn r=a(owner,p,q,nullptr,nullptr);loopHeld=false;return r;
    }
};
struct NvdGammaOutput {
    NvdGammaLease lease={};uint64_t requests=0,desiredGeneration=0;unsigned updates=0;bool deferred=false,makeUncertain=false;
    IOReturn saveResult=0,updateResult=0;NvKmsKapiSurface *seen=nullptr;
    IOReturn save(unsigned,unsigned,unsigned,const void *,bool,bool d) {
        assert(gateHeld);++requests;deferred=d;if(!saveResult)++desiredGeneration;return saveResult;
    }
    IOReturn update(NvKmsKapiDisplay,const NvKmsKapiDisplayMode &,NvKmsKapiSurface *s) {
        assert(gateHeld && loopHeld==expectLoop);++updates;seen=s;if(makeUncertain)lease.uncertain=true;
        if(!updateResult)lease.completedGeneration=desiredGeneration;return updateResult;
    }
    void publish(OSObject *) { assert(gateHeld); }
    void finishRequest(IOReturn,bool) { assert(gateHeld); }
};
struct NvdOutputEngine : OSObject {
    Lock storage;Lock *lock=&storage;Loop worker;Loop *loop=&worker;
    uint64_t lastAcceptedFrame=37;
    bool closing=false,faulted=false;unsigned head=3;NvKmsKapiDisplay display=7;NvKmsKapiDisplayMode mode={};
    struct { unsigned front=NVD_NO_TARGET; } targetSet;struct { NvKmsKapiSurface *surface=nullptr; } targets[3];
    IOReturn applyGamma(NvdGammaOutput *,NvKmsKapiSurface *);
    static IOReturn gammaAction(OSObject *,void *,void *,void *,void *);
    void fault(int) { faulted=closing=true; }
};
struct NvdFramebuffer : OSObject {
    uint32_t gatePath=0;
    uint32_t lockGate(unsigned path) { IORecursiveLockLock(gate);return nvd_gate_enter(&gatePath,path); }
    void unlockGate(uint32_t prior) { nvd_gate_leave(&gatePath,prior);IORecursiveLockUnlock(gate); }

    Lock storage;Lock *gate=&storage;bool stopping=false,powered=true,connected=true,quarantine=false;
    void *device=this;NvdGammaOutput color;NvdGammaOutput *gamma=&color;NvdOutputEngine worker;NvdOutputEngine *engine=&worker;
    NvKmsKapiSurface boot={};NvKmsKapiSurface *bootSurface=&boot;NvKmsKapiDisplay display=7;NvKmsKapiDisplayMode modes[1]={};unsigned current=0,head=3;
    NvdLogRing events={};
    void quarantineDevice() { quarantine=true; }
    IOReturn setGammaTable(uint32_t,uint32_t,uint32_t,void *);
    IOReturn setGammaTable(uint32_t,uint32_t,uint32_t,void *,bool);
    IOReturn transactionGamma(OSObject *,uint64_t);
};
using UInt32=uint32_t;
'''
suffix=r'''
unsigned IOAccelDisplayPipeGammaTable2::getTableCount() const {
    const void *p=nullptr;bcopy((const uint8_t *)this+0x10,&p,sizeof(p));return nvd_gamma_u32((const uint8_t *)p);
}
struct GammaStorage : IOAccelDisplayPipeGammaTable2 { const void *data;size_t length; };
int main() {
    uint16_t ramp[]={0,65535};NvdFramebuffer f;
    assert(!f.setGammaTable(1,2,16,ramp));assert(f.color.updates==1 && f.color.seen==f.bootSurface && !f.worker.lastAcceptedFrame);
    NvKmsKapiSurface front={};f.worker.targets[1].surface=&front;f.worker.targetSet.front=1;
    assert(!f.setGammaTable(1,2,16,ramp,false));assert(f.color.seen==&front && f.worker.targetSet.front==1);
    f.powered=false;assert(!f.setGammaTable(1,2,16,ramp));assert(f.color.deferred && f.color.updates==2 && f.color.lease.completedGeneration==2);
    f.powered=true;f.engine=nullptr;expectLoop=false;assert(!f.setGammaTable(1,2,16,ramp));assert(f.color.seen==f.bootSurface);
    f.stopping=true;assert(f.setGammaTable(1,2,16,ramp)==kIOReturnNotReady);assert(f.color.requests==4);f.stopping=false;
    f.color.saveResult=kIOReturnBadArgument;assert(f.setGammaTable(1,2,16,ramp)==kIOReturnBadArgument);assert(f.color.updates==3);
    f.color.saveResult=0;f.engine=&f.worker;expectLoop=true;f.worker.closing=true;
    assert(f.setGammaTable(1,2,16,ramp)==kIOReturnNotReady);assert(f.color.updates==3 && !f.quarantine);
    f.worker.closing=false;f.color.makeUncertain=true;f.color.updateResult=kIOReturnIOError;
    assert(f.setGammaTable(1,2,16,ramp)==kIOReturnIOError);assert(f.quarantine && f.worker.faulted && f.worker.closing);
    unsigned before=f.color.updates;assert(f.setGammaTable(1,2,16,ramp)==kIOReturnNotReady && f.color.updates==before);
    f.gate=nullptr;assert(f.setGammaTable(1,2,16,ramp)==kIOReturnNotReady);
    NvdFramebuffer t;expectLoop=true;
    uint32_t table[]={2,0,0,0x3f800000, 0,0,0,0, 0x3f800000,0x3f000000,0x3e800000,0};
    GammaStorage object;object.data=table;object.length=sizeof(table);
    assert(!t.transactionGamma(&object,NVD_TRANSACTION_POST_GAMMA) && t.color.updates==1);
    gammaClassValid=false;assert(t.transactionGamma(&object,NVD_TRANSACTION_POST_GAMMA)==kIOReturnBadArgument);gammaClassValid=true;
    ++object.length;assert(t.transactionGamma(&object,NVD_TRANSACTION_POST_GAMMA)==kIOReturnBadArgument);--object.length;
    table[0]=4097;assert(t.transactionGamma(&object,NVD_TRANSACTION_POST_GAMMA)==kIOReturnBadArgument);table[0]=2;
    table[9]=0x7fc00000;assert(t.transactionGamma(&object,NVD_TRANSACTION_POST_GAMMA)==kIOReturnBadArgument);table[9]=0x3f000000;
    nvd_test_nomemory=true;assert(t.transactionGamma(&object,NVD_TRANSACTION_POST_GAMMA)==kIOReturnNoMemory);nvd_test_nomemory=false;
    assert(t.color.updates==1);
    assert(t.transactionGamma(&object,NVD_TRANSACTION_UNSUPPORTED_GAMMA)==kIOReturnUnsupported && t.color.updates==1);
    assert(!t.transactionGamma(nullptr,NVD_TRANSACTION_POST_GAMMA) && t.color.updates==2);
    puts("PASS: actual Gamma workloop serialization, retained front/boot identity, CPU/sleep paths and controller/engine quarantine");
}
'''
with tempfile.TemporaryDirectory(prefix='nvd-gamma-controller-',dir='/private/tmp') as folder:
    root=Path(folder);source=root/'test.cpp';source.write_text(prefix+engine+setters+transaction+suffix)
    binary=root/'test'
    subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
                    '-I'+str(ROOT/'upstream/kexts/NVRM/accel'),'-I'+str(ROOT/'native'),'-I'+str(ROOT/'include'),'-I'+str(ROOT/'tests/gamma-mocks'),source,'-o',binary],check=True)
    subprocess.run([binary],check=True)
