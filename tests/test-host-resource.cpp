#include <cassert>
#include <cstdio>
#include <unordered_map>
#include <array>
#include <vector>
#include "host-resource.h"
// Source-only fixtures never acquire a framebuffer lease.
bool nvd_framebuffer_acquire(NvdFramebuffer *,NvdFramebufferBacking &) { assert(false);return false; }
bool nvd_framebuffer_valid(NvdFramebuffer *,const NvdFramebufferBacking &) { assert(false);return false; }
void nvd_framebuffer_release(NvdFramebuffer *,const NvdFramebufferBacking &) { assert(false); }

static uint64_t diagnosticNext=0;
struct Breadcrumb { NvdBootStage stage; NvdBootDomain domain; int32_t result; NvdBootReason reason; };
static std::vector<Breadcrumb> breadcrumbs;
uint64_t nvd_boot_id() { return ++diagnosticNext; }
uint64_t nvd_boot_identity(uint64_t *slot) { if(!*slot)*slot=nvd_boot_id();return *slot; }
void nvd_boot_record(uint64_t,NvdBootStage stage,bool returning,NvdBootDomain domain,int32_t result,
    NvdBootReason reason,uint64_t,uint64_t,uint64_t,uint64_t) {
    if(returning)breadcrumbs.push_back({stage,domain,result,reason});
}

struct SurfaceData { IOMemoryDescriptor *memory;uint64_t width=2560,height=1440,pitch=10240;unsigned id=7,format=0x42475241u; };
static std::unordered_map<const IOSurface *,SurfaceData> surfaces;
IOMemoryDescriptor *IOSurface::getMemoryDescriptor() const { return surfaces.at(this).memory; }
unsigned long long IOSurface::getWidth() const { return surfaces.at(this).width; }
unsigned long long IOSurface::getHeight() const { return surfaces.at(this).height; }
unsigned long long IOSurface::getBytesPerRow() const { return surfaces.at(this).pitch; }
unsigned IOSurface::getSurfaceID() const { return surfaces.at(this).id; }
unsigned IOSurface::getPixelFormat() const { return surfaces.at(this).format; }
template<class T> static T &field(void *object,unsigned offset) { return *(T *)((uint8_t *)object+offset); }
struct Fixture {
    IOMemoryDescriptor memory;
    IOAccelSysMemory backing;
    IOSurface surface;
    alignas(8) std::array<uint8_t,0x60> cache={};
    NvdHostResource resource;
    Fixture() {
        surfaces[&surface]={&memory};backing.descriptor=&memory;
        field<IOMemoryDescriptor *>(&backing,0xd0)=&memory;
        field<IOSurface *>(cache.data(),0x10)=&surface;
        field<uint8_t>(&resource,0x14)=0xc0;
        field<OSObject *>(&resource,0x80)=&backing;
        field<void *>(&resource,0xe0)=cache.data();
    }
    ~Fixture() { resource.free();surfaces.erase(&surface); }
    void unchangedGPU() {
        assert(!field<uint8_t>(&resource,0xe));
        assert(!field<void *>(&resource,0x40));
        assert(!field<void *>(&resource,0x88));
    }
    void balanced() {
        assert(memory.references==1 && backing.references==1 && surface.references==1);
        assert(!field<uint32_t>(&resource,0x28));unchangedGPU();
    }
};
int main() {
    {
        Fixture f;uint64_t id=f.resource.diagnosticId();assert(id && f.resource.diagnosticId()==id);
        mockResourceInitOK=false;unsigned calls=mockResourceInitCalls;
        assert(!f.resource.init(nullptr,nullptr,0xc0) && mockResourceInitCalls==calls+1);
        assert(breadcrumbs.back().stage==NVD_B_RESOURCE_INIT && !breadcrumbs.back().result && breadcrumbs.back().reason==NVD_R_BASE_INIT);
        mockResourceInitOK=true;mockResourceInitializeOK=false;calls=mockResourceInitializeCalls;
        assert(!f.resource.initialize(nullptr,0) && mockResourceInitializeCalls==calls+1);
        assert(breadcrumbs.back().stage==NVD_B_RESOURCE_INITIALIZE && !breadcrumbs.back().result);
        mockResourceInitializeOK=true;
    }
    {
        Fixture f;int row=0;assert(f.resource.initialize(nullptr,0));assert(f.resource.allocMemory(nullptr));
        assert(field<uint64_t>(&f.resource,0xb8)==10240);
        assert(f.resource.getBackingLevelOffset(0,0,&row)==0 && row==10240);
        assert(f.resource.getLevelOffset(1,0,&row)==UINT64_MAX && row==0);
        unsigned long long bytes=42,count=42;assert(!f.resource.calculateIOSurfaceDeviceCacheVRAMBytes(&bytes,&count) && !bytes && !count);
        assert(!f.resource.addToAperture() && !f.resource.getApertureMemoryDescriptor(&bytes));
        assert(f.resource.prepare() && f.resource.owns(&f.surface));f.unchangedGPU();
        assert(f.resource.prepare() && field<uint32_t>(&f.resource,0x28)==2);
        assert(f.memory.prepareCalls==1 && f.backing.prepareCalls==1);
        ++surfaces[&f.surface].id;assert(!f.resource.prepare() && !f.resource.owns(&f.surface));
        --surfaces[&f.surface].id;
        assert(f.resource.complete() && !f.memory.completeCalls);
        assert(f.resource.complete() && f.memory.completeCalls==1 && f.backing.completeCalls==1);
        assert(!f.resource.complete() && !f.resource.owns(&f.surface));f.balanced();
    }
    { Fixture f;f.backing.failPrepare=true;assert(!f.resource.prepare());assert(!f.memory.prepareCalls && !f.backing.completeCalls);assert(breadcrumbs.back().reason==NVD_R_BACKING_PREPARE);f.balanced(); }
    {
        Fixture f;f.memory.failPrepare=true;breadcrumbs.clear();assert(!f.resource.prepare());
        assert(f.backing.completeCalls==1 && !f.memory.completeCalls);
        assert(breadcrumbs.size()==2 && breadcrumbs[0].domain==NVD_D_IOR && breadcrumbs[0].result==-1);
        assert(breadcrumbs.back().domain==NVD_D_BOOL && !breadcrumbs.back().result && breadcrumbs.back().reason==NVD_R_MEMORY_PREPARE);f.balanced();
    }
    { Fixture f;--f.memory.length;assert(!f.resource.allocMemory(nullptr) && !f.resource.prepare());f.balanced(); }
    { Fixture f;field<IOMemoryDescriptor *>(&f.backing,0xd0)=nullptr;assert(!f.resource.prepare());assert(breadcrumbs.back().reason==NVD_R_BACKING);f.balanced(); }
    { Fixture f;field<uint8_t>(&f.resource,0x14)=3;assert(!f.resource.prepare());f.balanced(); }
    { Fixture f;assert(f.resource.prepare() && f.resource.prepare());f.resource.free();assert(f.memory.completeCalls==1 && f.backing.completeCalls==1);f.balanced(); }
    {
        Fixture f;NvdHostResource alias;
        field<uint8_t>(&alias,0x14)=0x82;field<OSObject *>(&alias,0xe0)=&f.resource;
        assert(alias.prepare() && alias.owns(&f.surface));assert(alias.complete());f.balanced();
        field<OSObject *>(&alias,0xe0)=&alias;assert(!alias.prepare());
    }
    puts("PASS: real resource methods, source wrapper identity, pin fault cleanup, nested lifecycle, aliases, zero GPU mappings/VRAM flags");
}
