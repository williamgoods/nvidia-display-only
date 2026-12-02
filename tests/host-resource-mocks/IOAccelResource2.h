#pragma once
#include <libkern/c++/OSObject.h>
class IOAccelNewResourceArgs {};
class IOAccelShared2 {};
class IOGraphicsAccelerator2 {};
inline bool mockResourceInitOK=true,mockResourceInitializeOK=true;
inline unsigned mockResourceInitCalls=0,mockResourceInitializeCalls=0;
class IOAccelResource2 : public OSObject {
    [[maybe_unused]] uint8_t opaque[0x180-sizeof(OSObject)]={};
public:
    virtual bool init(IOGraphicsAccelerator2 *,IOAccelShared2 *,unsigned) { ++mockResourceInitCalls;return mockResourceInitOK; }
    virtual bool initialize(IOAccelNewResourceArgs *,unsigned long long) { ++mockResourceInitializeCalls;return mockResourceInitializeOK; }
    virtual bool allocMemory(IOAccelShared2 *) { assert(false);return false; }
    virtual bool prepare() { assert(false);return false; }
    virtual bool complete() { assert(false);return false; }
    virtual void rebuildPagingBuffer()=0;
    virtual uint64_t getLevelOffset(unsigned char,unsigned char,int *)=0;
    virtual uint64_t getBackingLevelOffset(unsigned char,unsigned char,int *)=0;
    virtual uint64_t calculateIOSurfaceDeviceCacheVRAMBytes(unsigned long long *,unsigned long long *)=0;
    virtual bool addToAperture()=0;
    virtual void removeFromAperture()=0;
    virtual void *getApertureMemoryDescriptor(unsigned long long *)=0;
};
static_assert(sizeof(IOAccelResource2)==0x180,"mock resource storage matches verified offsets");
