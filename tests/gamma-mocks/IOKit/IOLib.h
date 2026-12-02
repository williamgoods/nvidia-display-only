#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
using IOReturn = uint32_t;
constexpr IOReturn kIOReturnSuccess=0, kIOReturnUnsupported=0xe00002c7, kIOReturnBadArgument=0xe00002c2,
    kIOReturnNoMemory=0xe00002bd, kIOReturnNoResources=0xe00002be, kIOReturnNotReady=0xe00002d8,
    kIOReturnIOError=0xe00002ca, kIOReturnTimeout=0xe00002d6;
extern bool nvd_test_nomemory;
inline void *IOMalloc(size_t n) { return nvd_test_nomemory?nullptr:malloc(n); }
inline void IOFree(void *p,size_t) { free(p); }
void IOSleep(unsigned);
