"""Compile and exercise the actual controller lease functions with host mocks."""
from pathlib import Path
import subprocess
import tempfile

HERE=Path(__file__).resolve().parent.parent
text=(HERE/'native/display-controller.cpp').read_text()
start=text.index('bool nvd_framebuffer_acquire(')
end=text.index('\nIOReturn NvdFramebuffer::',start)
functions=text[start:end]
assert functions.count('bool nvd_framebuffer_')==2 and functions.count('void nvd_framebuffer_release(')==1
prefix=r'''
#include <cassert>
#include "pipeline-diagnostics.h"
#include <cstdio>
#include "framebuffer-backing.h"
#include <libkern/c++/OSObject.h>
struct Lock { bool available=true; };
bool IORecursiveLockTryLock(Lock *l) { return l->available; }
void IORecursiveLockLock(Lock *) {}
void IORecursiveLockUnlock(Lock *) {}
struct IODeviceMemory : OSObject {
    uint64_t length=0;static inline IODeviceMemory storage;
    static inline bool available=true,badLength=false;
    static IODeviceMemory *withRange(uint64_t,uint64_t bytes);
    uint64_t getLength() const { return length; }
};
IODeviceMemory *IODeviceMemory::withRange(uint64_t,uint64_t bytes) {
    if(!available)return nullptr;
    storage.length=bytes-(badLength?1:0);storage.retain();return &storage;
}
using IOMemoryDescriptor=IODeviceMemory;
class NvdFramebuffer : public OSObject {
public:
    uint32_t gatePath=0;
    uint32_t lockGate(unsigned path) { IORecursiveLockLock(gate);return nvd_gate_enter(&gatePath,path); }
    bool tryGate(unsigned path,uint32_t &prior) { if(!IORecursiveLockTryLock(gate))return false;prior=nvd_gate_enter(&gatePath,path);return true; }
    void unlockGate(uint32_t prior) { nvd_gate_leave(&gatePath,prior);IORecursiveLockUnlock(gate); }

    Lock held;Lock *gate=&held;bool stopping=false,powered=true,connected=true,quarantine=false;
    void *device=this,*bootMemory=this,*bootSurface=this,*bootMap=this;
    uint64_t bootGeneration=1,bootPhysical=0x80000000,bootBytes=14745600;
    uint32_t bootLeases=0;unsigned current=0,modeCount=1;
    struct Mode { struct { uint32_t hVisible=2560,vVisible=1440; } timings; } modes[1];
    unsigned rowBytes(unsigned) { return 10240; }
    void quarantineDevice() { if(!quarantine) { quarantine=true;retain(); } }
};
'''
# C++ cannot define a static object of its incomplete containing type inline.
prefix=prefix.replace('static inline IODeviceMemory storage;','static IODeviceMemory storage;')
prefix=prefix.replace('IODeviceMemory *IODeviceMemory::withRange','IODeviceMemory IODeviceMemory::storage;\nIODeviceMemory *IODeviceMemory::withRange')
suffix=r'''
int main() {
    NvdFramebuffer f;NvdFramebufferBacking s={};
    assert(nvd_framebuffer_acquire(&f,s) && f.bootLeases==1 && f.references==2);
    assert(nvd_framebuffer_valid(&f,s));
    ++f.bootGeneration;assert(!nvd_framebuffer_valid(&f,s));
    nvd_framebuffer_release(&f,s);assert(!f.bootLeases && f.references==1);
    assert(IODeviceMemory::storage.references==1);
    for(unsigned reason=0;reason<8;++reason) {
        NvdFramebuffer g;
        switch(reason) {
            case 0:g.held.available=false;break;case 1:g.stopping=true;break;
            case 2:g.powered=false;break;case 3:g.connected=false;break;
            case 4:g.quarantine=true;break;case 5:g.bootSurface=nullptr;break;
            case 6:g.bootLeases=UINT32_MAX;break;case 7:g.current=1;break;
        }
        assert(!nvd_framebuffer_acquire(&g,s) && g.references==1 && !s.descriptor);
    }
    IODeviceMemory::available=false;assert(!nvd_framebuffer_acquire(&f,s));IODeviceMemory::available=true;
    IODeviceMemory::badLength=true;assert(!nvd_framebuffer_acquire(&f,s));IODeviceMemory::badLength=false;
    assert(IODeviceMemory::storage.references==1);
    assert(nvd_framebuffer_acquire(&f,s));
    NvdFramebufferBacking wrong=s;++wrong.physical;
    assert(!nvd_framebuffer_valid(&f,wrong));
    ++f.modes[0].timings.hVisible;assert(!nvd_framebuffer_valid(&f,s));
    nvd_framebuffer_release(&f,s);assert(!f.bootLeases && f.references==1);
    assert(IODeviceMemory::storage.references==1);
    puts("PASS: actual controller lease acquisition/identity/geometry, stale-generation release, state/overflow/descriptor refusal and balanced retains");
}
'''
with tempfile.TemporaryDirectory(prefix='nvd-fb-controller-',dir='/private/tmp') as folder:
    path=Path(folder);source=path/'test.cpp';source.write_text(prefix+functions+suffix)
    binary=path/'test'
    subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror',
                    '-fsanitize=address,undefined','-I'+str(HERE/'upstream/kexts/NVRM/accel'),'-I'+str(HERE/'native'),
                    '-I'+str(HERE/'tests/host-resource-mocks'),source,'-o',binary],check=True)
    subprocess.run([binary],check=True)
