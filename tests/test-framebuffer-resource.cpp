#include <cassert>
#include <cstdio>
#include <unordered_map>
#include "host-resource.h"
uint64_t nvd_boot_id() { static uint64_t n=0;return ++n; }
uint64_t nvd_boot_identity(uint64_t *p) { if(!*p)*p=nvd_boot_id();return *p; }
void nvd_boot_record(uint64_t,NvdBootStage,bool,NvdBootDomain,int32_t,NvdBootReason,uint64_t,uint64_t,uint64_t,uint64_t) {}
// This fixture exercises the actual memory + resource methods. The controller
// lease boundary is mocked; no pretend GPU completion or pixels are supplied.
class NvdFramebuffer : public OSObject {
public:
    IOMemoryDescriptor descriptor;
    uint64_t generation=1;unsigned leases=0;
    bool ready=true,acquireOK=true;
    NvdFramebuffer() { descriptor.expectedDirection=kIODirectionInOut; }
};
bool nvd_framebuffer_acquire(NvdFramebuffer *f,NvdFramebufferBacking &s) {
    if(!f->ready || !f->acquireOK)return false;
    s={(uintptr_t)f,(uintptr_t)&f->descriptor,f->generation,0x80000000,f->descriptor.length,2560,1440,10240};
    ++f->leases;f->retain();f->descriptor.retain();return true;
}
bool nvd_framebuffer_valid(NvdFramebuffer *f,const NvdFramebufferBacking &s) {
    return f->ready && f->leases && s.allocation==(uintptr_t)f && s.descriptor==(uintptr_t)&f->descriptor && s.generation==f->generation;
}
void nvd_framebuffer_release(NvdFramebuffer *f,const NvdFramebufferBacking &s) {
    assert(f->leases && s.allocation==(uintptr_t)f && s.descriptor==(uintptr_t)&f->descriptor);
    --f->leases;f->descriptor.release();f->release();
}
IOMemoryDescriptor *IOSurface::getMemoryDescriptor() const { assert(false);return nullptr; }
unsigned long long IOSurface::getWidth() const { assert(false);return 0; }
unsigned long long IOSurface::getHeight() const { assert(false);return 0; }
unsigned long long IOSurface::getBytesPerRow() const { assert(false);return 0; }
unsigned IOSurface::getSurfaceID() const { assert(false);return 0; }
unsigned IOSurface::getPixelFormat() const { assert(false);return 0; }
template<class T> T &field(void *p,unsigned off) { return *(T *)((uint8_t *)p+off); }
struct Fixture {
    NvdFramebuffer f;IOGraphicsAccelerator2 a;NvdHostResource r;NvdFramebufferMemory m;
    Fixture() {
        field<uint8_t>(&r,0x14)=0x40;field<uint16_t>(&r,0xb0)=2560;field<uint16_t>(&r,0xb2)=1440;
        field<uint64_t>(&r,0xb8)=10240;field<uint64_t>(&r,0xc8)=10240*1440;
        assert(m.initBacking(&a,&r,&f));field<OSObject *>(&r,0x88)=&m;
    }
    void balanced() { assert(f.leases==0 && f.references==1 && f.descriptor.references==1 && m.references==1 && r.references==1); }
    ~Fixture() { r.free();m.free();balanced(); }
};
int main() {
    {
        Fixture t;assert(t.m.getLength()==t.f.descriptor.length && t.m.matches(&t.r));
        assert(t.m.getResidentSize()==t.f.descriptor.length);
        assert(field<uint64_t>(&t.m,0xc8)==0x80000000 && !field<uint64_t>(&t.m,0xb8));
        unsigned long long n=0;assert(t.m.getPhysicalSegment(16,&n)==0x80000010 && n==t.f.descriptor.length-16);
        assert(!t.m.getPhysicalSegment(t.f.descriptor.length,&n) && !n);
        assert(!t.m.createMappingInTask(nullptr,0) && !t.m.createMappingInTaskAtAddressLength(nullptr,0,0,0));
        assert(t.r.addToAperture() && t.r.getApertureMemoryDescriptor(&n)==&t.f.descriptor && !n);
        assert(t.r.prepare() && t.r.prepare() && field<uint32_t>(&t.r,0x28)==2);
        assert(t.f.descriptor.prepareCalls==1 && t.m.references==3 && t.r.references==2);
        IOSurface surface;NvdHostSource source={};assert(!t.r.owns(&surface) && !t.r.sourceFor(&surface,source));
        assert(t.r.complete() && !t.f.descriptor.completeCalls);
        ++t.f.generation;assert(!t.r.prepare() && !t.r.addToAperture() && !t.r.getApertureMemoryDescriptor(&n));
        assert(t.r.complete() && t.f.descriptor.completeCalls==1);assert(!t.r.complete());
        assert(!field<void *>(&t.r,0x40) && !field<uint8_t>(&t.r,0xe));
    }
    { Fixture t;t.f.descriptor.failPrepare=true;assert(!t.r.prepare() && t.m.references==1 && !field<uint32_t>(&t.r,0x28)); }
    { Fixture t;++field<uint64_t>(&t.r,0xb8);assert(!t.r.prepare() && !t.f.descriptor.prepareCalls); }
    { Fixture t;field<uint8_t>(&t.r,0x14)=0xc0;assert(!t.r.prepare()); }
    { Fixture t;t.f.ready=false;assert(!t.r.prepare() && !t.m.allocPhysical()); }
    { Fixture t;assert(t.r.prepare() && t.r.prepare());t.r.free();assert(t.f.descriptor.completeCalls==1 && t.m.references==1); }
    {
        Fixture t;assert(t.r.prepare());t.f.descriptor.failComplete=true;assert(!t.r.complete());
        assert(field<uint32_t>(&t.r,0x28)==1 && t.m.references==3 && t.r.references==2 && t.f.leases==1);
        t.f.descriptor.failComplete=false;assert(t.r.complete());
    }
    { Fixture t;assert(t.r.prepare());t.f.descriptor.failComplete=true;
      t.r.free();assert(t.r.references==2 && t.m.references==3 && t.f.leases==1);
      t.f.descriptor.failComplete=false; }
    { Fixture t;assert(t.m.prepare() && t.m.prepare());assert(t.m.complete());
      ++t.f.generation;assert(!t.m.prepare());assert(t.m.complete()); }
    { NvdFramebuffer f;IOGraphicsAccelerator2 a;NvdHostResource r;NvdFramebufferMemory m;
      mockVidInitOK=false;assert(!m.initBacking(&a,&r,&f));m.free();mockVidInitOK=true;
      assert(!f.leases && f.references==1 && f.descriptor.references==1); }
    { NvdFramebuffer f;IOGraphicsAccelerator2 a;NvdHostResource r;NvdFramebufferMemory m;
      f.acquireOK=false;assert(!m.initBacking(&a,&r,&f));m.free();assert(!f.leases && f.references==1); }
    { NvdFramebufferBacking s={1,1,1,UINT64_MAX,4096,1,1,4};assert(!nvd_framebuffer_backing_geometry(s)); }
    assert(mockVidFreeCalls && mockResourceFreeCalls);
    puts("PASS: actual framebuffer memory/resource methods, real descriptor pin pairing, stale generation/geometry rejection, no GPU VA/source alias, failure cleanup");
}
