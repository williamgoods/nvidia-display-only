#pragma once
#include <IOKit/IOMemoryDescriptor.h>
class IOAccelSysMemory : public OSObject {
    [[maybe_unused]] uint8_t opaque[0x198-sizeof(OSObject)]={};
public:
    unsigned prepareCalls=0,completeCalls=0;
    bool failPrepare=false;
    IOMemoryDescriptor *descriptor=nullptr;
    uint64_t getLength() const { return descriptor->getLength(); }
    bool prepare() { ++prepareCalls;return !failPrepare; }
    bool complete() { ++completeCalls;return true; }
};
