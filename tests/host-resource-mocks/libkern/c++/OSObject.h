#pragma once
#include <cstdint>
#include <cassert>
#define OSDeclareDefaultStructors(T)
#define OSDefineMetaClassAndStructors(T,B)
#define OSDynamicCast(T,p) dynamic_cast<T *>(p)
class OSObject {
public:
    uint32_t references=1,pad=0;
    virtual ~OSObject()=default;
    virtual void free() {}
    void retain() { ++references; }
    void release() { assert(references);--references; }
};
static_assert(sizeof(OSObject)==16,"mock retains native object header size");
inline void IOLog(const char *,...) {}
