#pragma once
#include "ce-diagnostics.h"

// Read-only PCIe Link Status (capability + 0x12); no link control/BAR writes.
// Called at most once per second, outside the framebuffer capture gate.
template<class Device> static uint32_t nvd_read_pcie_link(Device *device,bool running,uint32_t *raw) {
    if(!raw)return NVD_LINK_INVALID_READ;
    *raw=0;
    if(!device)return NVD_LINK_NO_DEVICE;
    if(!running)return NVD_LINK_PM_UNAVAILABLE;
    uint8_t offset=0;
    if(!device->findPCICapability(0x10,&offset))return NVD_LINK_NO_CAPABILITY;
    if(offset<0x40 || offset>0xec || (offset&3))return NVD_LINK_INVALID_READ;
    uint16_t status=device->configRead16((uint8_t)(offset+0x12));
    if(status==0xffffu)return NVD_LINK_INVALID_READ;
    *raw=status;return NVD_LINK_OK;
}
