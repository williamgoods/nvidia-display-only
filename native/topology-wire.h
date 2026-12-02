/* Minimal single-output AGDC topology wire layout, matching the existing
 * working AGDC bridge. Values are kernel IOService identities, never DMA VAs. */
#ifndef NVD_TOPOLOGY_WIRE_H
#define NVD_TOPOLOGY_WIRE_H
#include <stdint.h>
#include <stddef.h>
#pragma pack(push,1)
typedef struct { uint32_t version;char vendor[32];uint32_t vendorID,vendorClass; } NvdVendorInfo;
typedef struct {
    uint64_t portMask,portFeatureA,portFeatureB,portFeatureC;
    uint32_t countA,countB,countC,countD,maxFramebuffers;
    uint64_t pciDevice,framebuffers[20];
} NvdTopologyInfo;
#pragma pack(pop)
#ifdef __cplusplus
static_assert(sizeof(NvdVendorInfo)==0x2c && sizeof(NvdTopologyInfo)==0xdc,"AGDC wire size");
static_assert(offsetof(NvdTopologyInfo,pciDevice)==0x34,"AGDC identity offset");
#else
_Static_assert(sizeof(NvdVendorInfo)==0x2c && sizeof(NvdTopologyInfo)==0xdc,"AGDC wire size");
#endif
static inline int nvd_topology_fill(NvdTopologyInfo *out,uint64_t bytes,uint64_t pci,uint64_t framebuffer) {
    if(!out || bytes!=sizeof(*out) || !pci || !framebuffer)return 0;
#ifdef __cplusplus
    NvdTopologyInfo empty={};
#else
    NvdTopologyInfo empty={0};
#endif
    *out=empty;
    out->portMask=2;out->countA=out->countB=out->countC=out->countD=out->maxFramebuffers=1;
    out->pciDevice=pci;out->framebuffers[0]=framebuffer;return 1;
}
#endif
