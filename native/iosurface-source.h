#pragma once
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/c++/OSObject.h>

// Exported by the local macOS 15 IOSurface kext. lockSurface(1) waits for
// producer device caches and acquires a read-only CPU access, not a GPU fence.
class IOSurface : public OSObject {
public:
    IOMemoryDescriptor *getMemoryDescriptor() const;
    unsigned long long getWidth() const, getHeight() const, getBytesPerRow() const;
    unsigned int getPixelFormat() const, getSurfaceID() const;
    IOReturn lockSurface(unsigned int,unsigned int *);
    IOReturn unlockSurface(unsigned int,unsigned int *);
};
