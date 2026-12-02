/* macOS display identity and link timing only. No rendering or GPU commands. */
#pragma once
#include "agdc-family.h"
class NvdFramebuffer;
class NvdDisplayTopology : public AppleGraphicsDeviceControl {
    OSDeclareDefaultStructors(NvdDisplayTopology)
public:
    static NvdDisplayTopology *create(NvdFramebuffer *);
    void free() override;
    using AppleGraphicsDeviceControl::vendor_doDeviceAttribute;
    IOReturn vendor_doDeviceAttribute(unsigned int,unsigned long *,unsigned long,unsigned long *,unsigned long *,IOExternalMethodArguments *) override;
private:
    NvdFramebuffer *framebuffer=nullptr;IOService *pci=nullptr;volatile SInt32 logged=0;
    void note(unsigned long command,IOReturn status);
};
