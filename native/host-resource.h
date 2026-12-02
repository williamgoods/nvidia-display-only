#pragma once
#include "IOAccelResource2.h"
#include "IOAccelSysMemory.h"
#include "iosurface-source.h"
#include "host-source-state.h"
#include "nvres_fields.h"
#include "boot-diagnostics.h"
#include "framebuffer-memory.h"

class NvdHostResource : public IOAccelResource2 {
    OSDeclareDefaultStructors(NvdHostResource)
    NvdHostSourceState host={};
    IOMemoryDescriptor *pinnedMemory=nullptr;
    IOAccelSysMemory *pinnedBacking=nullptr;
    IOSurface *pinnedSurface=nullptr;
    uint64_t diagnosticIdentity=0;
    NvdFramebufferMemory *pinnedFramebuffer=nullptr;
    uint32_t framebufferPreparations=0;
    bool isFramebuffer() const { return ((const uint8_t *)this)[kNvResType]==0x40; }
    NvdFramebufferMemory *framebufferMemory() const {
        return isFramebuffer()?OSDynamicCast(NvdFramebufferMemory,*(OSObject *const *)((const uint8_t *)this+0x88)):nullptr;
    }
    bool prepareFramebuffer() {
        uint64_t op=nvd_boot_enter(NVD_B_FB_RESOURCE_PREPARE,diagnosticId(),0,framebufferPreparations);
        auto *m=framebufferMemory();bool ok=m && !host.count && framebufferPreparations!=UINT32_MAX && m->matches(this);
        if(ok && framebufferPreparations)ok=m==pinnedFramebuffer;
        if(ok && !framebufferPreparations) {
            m->retain();ok=m->prepare();if(ok)pinnedFramebuffer=m;else m->release();
        }
        if(ok) { if(!framebufferPreparations)retain();++framebufferPreparations;*(uint32_t *)((uint8_t *)this+0x28)=framebufferPreparations; }
        nvd_boot_record(op,NVD_B_FB_RESOURCE_PREPARE,true,NVD_D_BOOL,ok,ok?NVD_R_NONE:NVD_R_BACKING_PREPARE,diagnosticId(),m?m->diagnosticId():0,framebufferPreparations);return ok;
    }
    bool completeFramebuffer() {
        uint64_t op=nvd_boot_enter(NVD_B_FB_RESOURCE_COMPLETE,diagnosticId(),0,framebufferPreparations);
        bool ok=pinnedFramebuffer && framebufferPreparations;
        if(ok && framebufferPreparations==1)ok=pinnedFramebuffer->complete();
        bool dropSelf=ok && framebufferPreparations==1;
        if(ok) {
            --framebufferPreparations;*(uint32_t *)((uint8_t *)this+0x28)=framebufferPreparations;
            if(!framebufferPreparations) { pinnedFramebuffer->release();pinnedFramebuffer=nullptr; }
        }
        nvd_boot_record(op,NVD_B_FB_RESOURCE_COMPLETE,true,NVD_D_BOOL,ok,ok?NVD_R_NONE:NVD_R_END_STATE,diagnosticId(),0,framebufferPreparations);
        if(dropSelf)release();return ok;
    }
    bool traced(uint64_t op,NvdBootStage stage,bool ok,NvdBootReason reason) {
        nvd_boot_record(op,stage,true,NVD_D_BOOL,ok,reason,diagnosticId(),host.source.id,
            ((const uint8_t *)this)[kNvResType],host.count);
        return ok;
    }
    static bool refused(NvdBootReason *reason,NvdBootReason value) {
        if(reason)*reason=value;return false;
    }
    bool describe(NvdHostSource &source,IOAccelSysMemory **backing=nullptr,NvdBootReason *reason=nullptr) const {
        const uint8_t *r=(const uint8_t *)this;
        // 0x82 is the family's retained alias of an IOSurface cache resource,
        // not a cache itself. Never interpret its resource pointer as a cache.
        if(r[kNvResType]==0x82) {
            auto *storage=OSDynamicCast(NvdHostResource,*(OSObject *const *)(r+kNvResCache));
            if(!storage || storage==this || (((const uint8_t *)storage)[kNvResType]&0xf))return refused(reason,NVD_R_ALIAS);
            return storage->describe(source,backing,reason);
        }
        if(r[kNvResType]&0xf)return refused(reason,NVD_R_TYPE);
        const uint8_t *cache=*(const uint8_t *const *)(r+kNvResCache);
        auto *memory=OSDynamicCast(IOAccelSysMemory,*(OSObject *const *)(r+0x80));
        auto *surface=cache?*(IOSurface *const *)(cache+0x10):nullptr;
        auto *descriptor=surface?surface->getMemoryDescriptor():nullptr;
        // The family constructs this wrapper from the actual surface IOMD.
        if(!cache || !surface)return refused(reason,NVD_R_NO_CACHE);
        if(!memory || !descriptor || *(IOMemoryDescriptor *const *)((const uint8_t *)memory+0xd0)!=descriptor)return refused(reason,NVD_R_BACKING);
        source={(uintptr_t)surface,(uintptr_t)descriptor,surface->getWidth(),surface->getHeight(),
                surface->getBytesPerRow(),descriptor->getLength(),surface->getSurfaceID(),surface->getPixelFormat()};
        if(backing)*backing=memory;
        if(!nvd_host_source_valid(&source))return refused(reason,source.format!=0x42475241u?NVD_R_FORMAT:NVD_R_GEOMETRY);
        if(memory->getLength()!=source.length)return refused(reason,NVD_R_MEMORY_LENGTH);
        return true;
    }
    void unpin() {
        if(pinnedMemory) { pinnedMemory->complete(kIODirectionOut);pinnedMemory->release();pinnedMemory=nullptr; }
        if(pinnedBacking) { pinnedBacking->complete();pinnedBacking->release();pinnedBacking=nullptr; }
        if(pinnedSurface) { ((OSObject *)pinnedSurface)->release();pinnedSurface=nullptr; }
    }
public:
    uint64_t diagnosticId() { return nvd_boot_identity(&diagnosticIdentity); }
    bool init(IOGraphicsAccelerator2 *accelerator,IOAccelShared2 *shared,unsigned type) override {
        uint64_t op=nvd_boot_enter(NVD_B_RESOURCE_INIT,diagnosticId(),0,type,shared!=nullptr);
        return traced(op,NVD_B_RESOURCE_INIT,IOAccelResource2::init(accelerator,shared,type),NVD_R_BASE_INIT);
    }
    bool initialize(IOAccelNewResourceArgs *args,unsigned long long length) override {
        uint64_t op=nvd_boot_enter(NVD_B_RESOURCE_INITIALIZE,diagnosticId(),0,args!=nullptr,length);
        bool ok=IOAccelResource2::initialize(args,length);NvdHostSource source={};
        if(ok && !args && describe(source)) {
            // The primary representation is the real CPU backing; no unrelated
            // VRAM allocation or "GPU newest"/map-ready flag is introduced.
            *(uint64_t *)((uint8_t *)this+0xb8)=source.pitch;
            *(uint64_t *)((uint8_t *)this+0xc0)=source.pitch;
        }
        return traced(op,NVD_B_RESOURCE_INITIALIZE,ok,NVD_R_BASE_INIT);
    }
    bool allocMemory(IOAccelShared2 *) override {
        uint64_t op=nvd_boot_enter(NVD_B_BACKING,diagnosticId());
        NvdHostSource source={};NvdBootReason reason=NVD_R_NONE;bool ok=describe(source,nullptr,&reason);
        // newResourceWithIOSurfaceDeviceCache has already supplied the real
        // backing at +0x80. A display source needs no second GPU representation.
        nvd_boot_record(op,NVD_B_BACKING,true,NVD_D_BOOL,ok,reason,diagnosticId(),source.id,source.pitch,source.length);return ok;
    }
    bool prepare() override {
        if(isFramebuffer())return prepareFramebuffer();
        if(framebufferPreparations)return false;
        uint64_t op=nvd_boot_enter(NVD_B_PREPARE,diagnosticId(),host.source.id,host.count);
        NvdHostSource source={};IOAccelSysMemory *backing=nullptr;NvdBootReason reason=NVD_R_NONE;
        if(!describe(source,&backing,&reason))return traced(op,NVD_B_PREPARE,false,reason);
        if(host.count==UINT32_MAX)return traced(op,NVD_B_PREPARE,false,NVD_R_OVERFLOW);
        if(host.count && (!nvd_host_source_same(&host.source,&source) || backing!=pinnedBacking))return traced(op,NVD_B_PREPARE,false,NVD_R_IDENTITY);
        if(!host.count) {
            auto *memory=(IOMemoryDescriptor *)source.memory;auto *surface=(IOSurface *)source.surface;
            backing->retain();memory->retain();((OSObject *)surface)->retain();
            if(!backing->prepare()) { backing->release();memory->release();((OSObject *)surface)->release();return traced(op,NVD_B_PREPARE,false,NVD_R_BACKING_PREPARE); }
            IOReturn result=memory->prepare(kIODirectionOut);
            nvd_boot_record(op,NVD_B_PREPARE,true,NVD_D_IOR,result,NVD_R_MEMORY_PREPARE,diagnosticId(),source.id);
            if(result!=kIOReturnSuccess) {
                backing->complete();backing->release();memory->release();((OSObject *)surface)->release();return traced(op,NVD_B_PREPARE,false,NVD_R_MEMORY_PREPARE);
            }
            pinnedMemory=memory;pinnedBacking=backing;pinnedSurface=surface;
        }
        if(!nvd_host_source_begin(&host,&source,pinnedMemory!=nullptr)) { if(!host.count)unpin();return traced(op,NVD_B_PREPARE,false,NVD_R_BEGIN_STATE); }
        // +0x28 is the local family's prepare count, not a GPU mapping flag.
        // Mirror only successfully pinned, balanced host preparations.
        *(uint32_t *)((uint8_t *)this+0x28)=host.count;
        return traced(op,NVD_B_PREPARE,true,NVD_R_NONE);
    }
    bool complete() override {
        if(isFramebuffer() || framebufferPreparations)return completeFramebuffer();
        uint64_t op=nvd_boot_enter(NVD_B_COMPLETE,diagnosticId(),host.source.id,host.count);
        if(!nvd_host_source_end(&host))return traced(op,NVD_B_COMPLETE,false,NVD_R_END_STATE);
        *(uint32_t *)((uint8_t *)this+0x28)=host.count;
        if(!host.count)unpin();return traced(op,NVD_B_COMPLETE,true,NVD_R_NONE);
    }
    bool owns(IOSurface *surface,NvdBootReason *reason=nullptr) const {
        NvdHostSource source={};
        if(!host.count)return refused(reason,NVD_R_NOT_PREPARED);
        if(surface!=pinnedSurface)return refused(reason,NVD_R_IDENTITY);
        if(!describe(source,nullptr,reason))return false;
        return nvd_host_source_same(&host.source,&source) || refused(reason,NVD_R_IDENTITY);
    }
    bool sourceFor(IOSurface *surface,NvdHostSource &source,NvdBootReason *reason=nullptr) const {
        if(!owns(surface,reason))return false;source=host.source;return true;
    }
    void rebuildPagingBuffer() override {}
    uint64_t getLevelOffset(unsigned char face,unsigned char level,int *row) override {
        if(isFramebuffer()) { auto *m=framebufferMemory();if(row)*row=m && !face && !level && m->matches(this)?(int)m->pitch():0;return 0; }
        NvdHostSource source={};describe(source);return nvd_host_source_offset(&source,face,level,row);
    }
    uint64_t getBackingLevelOffset(unsigned char face,unsigned char level,int *row) override { return getLevelOffset(face,level,row); }
    uint64_t calculateIOSurfaceDeviceCacheVRAMBytes(unsigned long long *bytes,unsigned long long *count) override {
        if(bytes)*bytes=0;if(count)*count=0;return 0; // No GPU copy exists for the source resource.
    }
    bool addToAperture() override { auto *m=framebufferMemory();return m && m->matches(this); }
    void removeFromAperture() override {}
    void *getApertureMemoryDescriptor(unsigned long long *offset) override { if(offset)*offset=0;auto *m=framebufferMemory();return m && m->matches(this)?m->aperture():nullptr; }
    void free() override {
        if(pinnedFramebuffer) {
            if(!pinnedFramebuffer->complete()) { IOLog("NVDisplayOnly: framebuffer resource completion uncertain; retaining resource until reboot\n");return; }
            pinnedFramebuffer->release();pinnedFramebuffer=nullptr;
            framebufferPreparations=0;release();
        }
        framebufferPreparations=0;unpin();host={};*(uint32_t *)((uint8_t *)this+0x28)=0;_ZN16IOAccelResource24freeEv(this);
    }
};
OSDefineMetaClassAndStructors(NvdHostResource,IOAccelResource2)
