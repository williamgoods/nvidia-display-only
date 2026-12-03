#include <cassert>
#include <cstdio>
#include "pcie-link.h"
struct Device {
    unsigned finds=0,reads=0;bool capability=true;uint8_t offset=0x80;uint16_t status=0x2083;
    uint32_t findPCICapability(uint8_t kind,uint8_t *out) { assert(kind==0x10);++finds;*out=offset;return capability?0x10:0; }
    uint16_t configRead16(uint8_t where) { assert(where==(uint8_t)(offset+0x12));++reads;return status; }
};
int main() {
    uint32_t raw=99;Device d;
    assert(nvd_read_pcie_link((Device *)nullptr,true,&raw)==NVD_LINK_NO_DEVICE && !raw);
    assert(nvd_read_pcie_link(&d,false,&raw)==NVD_LINK_PM_UNAVAILABLE && !d.finds && !d.reads);
    assert(nvd_read_pcie_link(&d,true,nullptr)==NVD_LINK_INVALID_READ && !d.finds);
    d.capability=false;assert(nvd_read_pcie_link(&d,true,&raw)==NVD_LINK_NO_CAPABILITY && !d.reads);
    d.capability=true;
    const uint8_t bads[]={0x20,0x43,0xf0};
    for(uint8_t bad:bads) { d.offset=bad;assert(nvd_read_pcie_link(&d,true,&raw)==NVD_LINK_INVALID_READ && !d.reads); }
    d.offset=0x80;assert(nvd_read_pcie_link(&d,true,&raw)==NVD_LINK_OK && raw==0x2083 && d.reads==1);
    d.status=0xffff;assert(nvd_read_pcie_link(&d,true,&raw)==NVD_LINK_INVALID_READ && !raw);
    d.status=0;assert(nvd_read_pcie_link(&d,true,&raw)==NVD_LINK_OK && !raw);
    puts("PASS: read-only PCIe link status, powered-off/no-capability/invalid read and preserved zero state");
}
