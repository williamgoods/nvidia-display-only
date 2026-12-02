#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "topology-wire.h"
#include "agdc-timing-wire.h"
int main(void) {
    NvdTopologyInfo topology;memset(&topology,0xa5,sizeof(topology));NvdTopologyInfo before=topology;
    assert(!nvd_topology_fill(&topology,sizeof(topology)-1,0x11110000,0x22220000));
    assert(!memcmp(&topology,&before,sizeof(topology)));
    assert(!nvd_topology_fill(&topology,sizeof(topology),0,0x22220000));
    assert(!nvd_topology_fill(&topology,sizeof(topology),0x11110000,0));
    assert(nvd_topology_fill(&topology,sizeof(topology),0x11110000,0x22220000));
    assert(topology.portMask==2 && topology.maxFramebuffers==1 && topology.countA==1 && topology.countD==1);
    assert(topology.pciDevice==0x11110000 && topology.framebuffers[0]==0x22220000);
    for(unsigned i=1;i<20;++i)assert(!topology.framebuffers[i]);
    uint32_t timing[NVK5_TIMING_WORDS]={NVK5_TIMING_TAG,241500000,2560,2608,2640,2720,1440,1443,1448,1481,60000,1,1};
    struct NVAGDCLinkConfig input={0},output={0};int why=0;
    assert(nvk5_answer(NVK5_CMD_LINKCONFIG,&input,sizeof(input),&output,sizeof(output),timing,sizeof(timing),&why)==NVK5_R_LINK);
    assert(output.id==0 && output.port==1 && output.stream==0 && output.state==1);
    assert(output.timing.pixelClock==241500000 && output.timing.hActive==2560 && output.timing.vActive==1440);
    input.id=1;
    assert(nvk5_answer(NVK5_CMD_LINKCONFIG,&input,sizeof(input),&output,sizeof(output),timing,sizeof(timing),&why)==NVK5_R_BADARG);
    input.id=0;timing[NVK5_T_PCLK]=0;
    assert(nvk5_answer(NVK5_CMD_LINKCONFIG,&input,sizeof(input),&output,sizeof(output),timing,sizeof(timing),&why)==NVK5_R_NOTFOUND);
    assert(nvk5_answer(0xffff,&input,sizeof(input),&output,sizeof(output),timing,sizeof(timing),&why)==NVK5_R_UNSUPPORTED);
    puts("PASS: AGDC real PCI/framebuffer identities, one-output map, link timing and rejection of invalid slots/geometry");
    return 0;
}
