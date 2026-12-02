#pragma once
#include <libkern/c++/OSObject.h>
typedef int IOReturn;
enum { kIOReturnSuccess=0,kIODirectionOut=1,kIODirectionInOut=2 };
class IOMemoryDescriptor : public OSObject {
public:
    uint64_t length=14745600;
    unsigned prepareCalls=0,completeCalls=0;
    bool failPrepare=false;
    bool failComplete=false;
    int expectedDirection=kIODirectionOut;
    uint64_t getLength() const { return length; }
    int prepare(int direction) { assert(direction==expectedDirection);++prepareCalls;return failPrepare?-1:0; }
    int complete(int direction) { assert(direction==expectedDirection);++completeCalls;return failComplete?-1:0; }
};
