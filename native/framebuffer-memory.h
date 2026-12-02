#pragma once
#include "IOAccelVidMemory.h"
#include <IOKit/IOMemoryDescriptor.h>
#include "framebuffer-backing.h"
#include "boot-diagnostics.h"
// These exported Darwin 24 destructors override OSObject::free in the real
// family, but the repository's private declarations omit them. Call the actual
// family cleanup, without changing/reordering any virtual slots.
extern "C" void _ZN16IOAccelVidMemory4freeEv(IOAccelVidMemory *);
extern "C" void _ZN16IOAccelResource24freeEv(IOAccelResource2 *);
class NvdFramebufferMemory : public IOAccelVidMemory {
    OSDeclareDefaultStructors(NvdFramebufferMemory)
    NvdFramebuffer *owner=nullptr;
    IOAccelResource2 *resourceIdentity=nullptr; // Non-owning; no resource/memory cycle.
    NvdFramebufferBacking backing={};
    uint32_t preparations=0;
    uint64_t identity=0;
    bool familyAttempted=false;
    // Local Darwin 24 withPhysicalAddress/getPhysicalSegment use +0xc8.
    void physicalField(uint64_t address) { *(uint64_t *)((uint8_t *)this+0xc8)=address; }
public:
    uint64_t diagnosticId() { return nvd_boot_identity(&identity); }
    bool initBacking(IOGraphicsAccelerator2 *a,IOAccelResource2 *r,NvdFramebuffer *f) {
        if(!a || !r || !f || owner || !nvd_framebuffer_acquire(f,backing))return false;
        owner=f;resourceIdentity=r;
        if(!nvd_framebuffer_backing_geometry(backing))return false;
        familyAttempted=true;if(!IOAccelVidMemory::init(a,nullptr,r,backing.length,nullptr))return false;
        physicalField(backing.physical);return true; // Already backed by the real controller allocation.
    }
    bool valid() const { return owner && nvd_framebuffer_backing_geometry(backing) && nvd_framebuffer_valid(owner,backing); }
    bool matches(const IOAccelResource2 *r) const {
        const uint8_t *p=(const uint8_t *)r;
        return r==resourceIdentity && valid() && p[0x14]==0x40 &&
            *(const uint16_t *)(p+0xb0)==backing.width && *(const uint16_t *)(p+0xb2)==backing.height &&
            *(const uint64_t *)(p+0xb8)==backing.pitch && *(const uint64_t *)(p+0xc8)==backing.pitch*backing.height;
    }
    uint64_t pitch() const { return backing.pitch; }
    // Residency is established by the retained KAPI allocation, not by a
    // fabricated family GPU-mapping/wired flag. Even an old-mode lease stays
    // physically allocated until it is released.
    uint64_t getResidentSize() const override { return owner?backing.length:0; }
    IOMemoryDescriptor *aperture() const { return valid()?(IOMemoryDescriptor *)backing.descriptor:nullptr; }
    bool allocPhysical() override { if(!valid())return false;physicalField(backing.physical);return true; }
    void deallocPhysical() override { physicalField(0); } // Never free or replace somebody else's scanout.
    uint64_t getPhysicalSegment(unsigned long long offset,unsigned long long *length) override {
        if(length)*length=0;if(!valid() || offset>=backing.length)return 0;
        if(length)*length=backing.length-offset;return backing.physical+offset;
    }
    OSObject *createMappingInTask(IOAccelTask *,unsigned) override { return nullptr; }
    OSObject *createMappingInTaskAtAddressLength(IOAccelTask *,unsigned,unsigned long long,unsigned long long) override { return nullptr; }
    bool prepare() override {
        uint64_t op=nvd_boot_enter(NVD_B_FB_MEMORY_PREPARE,diagnosticId(),backing.generation,preparations);
        bool ok=valid() && preparations!=UINT32_MAX;
        if(ok && !preparations) {
            IOReturn status=((IOMemoryDescriptor *)backing.descriptor)->prepare(kIODirectionInOut);
            nvd_boot_record(op,NVD_B_FB_MEMORY_PREPARE,true,NVD_D_IOR,status,NVD_R_MEMORY_PREPARE,diagnosticId(),backing.generation);
            ok=status==kIOReturnSuccess;
        }
        // A real outstanding pin owns a self-reference. Failed completion can
        // never let the last outside release reach free() on a still-pinned
        // object; do not attempt to resurrect an object from its destructor.
        if(ok) { if(!preparations)retain();++preparations;physicalField(backing.physical); }
        nvd_boot_record(op,NVD_B_FB_MEMORY_PREPARE,true,NVD_D_BOOL,ok,ok?NVD_R_NONE:NVD_R_OUTPUT_STATE,diagnosticId(),backing.generation,preparations);return ok;
    }
    bool complete() override {
        uint64_t op=nvd_boot_enter(NVD_B_FB_MEMORY_COMPLETE,diagnosticId(),backing.generation,preparations);
        bool ok=preparations!=0;
        if(ok && preparations==1) {
            IOReturn status=((IOMemoryDescriptor *)backing.descriptor)->complete(kIODirectionInOut);
            nvd_boot_record(op,NVD_B_FB_MEMORY_COMPLETE,true,NVD_D_IOR,status,NVD_R_MEMORY_PREPARE,diagnosticId(),backing.generation);
            ok=status==kIOReturnSuccess;
        }
        bool dropSelf=ok && preparations==1;if(ok)--preparations;
        nvd_boot_record(op,NVD_B_FB_MEMORY_COMPLETE,true,NVD_D_BOOL,ok,ok?NVD_R_NONE:NVD_R_END_STATE,diagnosticId(),backing.generation,preparations);
        if(dropSelf)release();return ok;
    }
    void free() override {
        if(preparations) {
            if(((IOMemoryDescriptor *)backing.descriptor)->complete(kIODirectionInOut)!=kIOReturnSuccess) {
                IOLog("NVDisplayOnly: framebuffer pin completion uncertain; retaining lease until reboot\n");return;
            }
            preparations=0;release();
        }
        physicalField(0);
        if(owner) { nvd_framebuffer_release(owner,backing);owner=nullptr; }
        backing={};resourceIdentity=nullptr;
        if(familyAttempted)_ZN16IOAccelVidMemory4freeEv(this);else OSObject::free();
    }
};
OSDefineMetaClassAndStructors(NvdFramebufferMemory,IOAccelVidMemory)
