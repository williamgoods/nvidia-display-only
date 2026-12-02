#pragma once
#include "IOAccelResource2.h"
#include <IOKit/IOMemoryDescriptor.h>
class IOAccelTask {};
inline bool mockVidInitOK=true;
inline unsigned mockVidFreeCalls=0,mockResourceFreeCalls=0;
class IOAccelVidMemory : public OSObject {
    [[maybe_unused]] uint8_t opaque[0x110-sizeof(OSObject)]={};
public:
    virtual bool init(IOGraphicsAccelerator2 *,IOAccelShared2 *,IOAccelResource2 *,unsigned long long bytes,void *) {
        *(uint64_t *)((uint8_t *)this+0x40)=bytes;return mockVidInitOK;
    }
    uint64_t getLength() const { return *(const uint64_t *)((const uint8_t *)this+0x40); }
    virtual uint64_t getResidentSize() const { return 0; }
    virtual bool allocPhysical()=0;
    virtual void deallocPhysical()=0;
    virtual uint64_t getPhysicalSegment(unsigned long long,unsigned long long *)=0;
    virtual OSObject *createMappingInTask(IOAccelTask *,unsigned)=0;
    virtual OSObject *createMappingInTaskAtAddressLength(IOAccelTask *,unsigned,unsigned long long,unsigned long long)=0;
    virtual bool prepare()=0;
    virtual bool complete()=0;
};
extern "C" inline void _ZN16IOAccelVidMemory4freeEv(IOAccelVidMemory *m) { ++mockVidFreeCalls;m->OSObject::free(); }
extern "C" inline void _ZN16IOAccelResource24freeEv(IOAccelResource2 *r) { ++mockResourceFreeCalls;r->OSObject::free(); }
