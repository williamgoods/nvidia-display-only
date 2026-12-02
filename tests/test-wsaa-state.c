#include <assert.h>
#include <stdio.h>
#include "wsaa-state.h"
int main(void) {
    uint32_t state=5;
    assert(nvd_wsaa_action(0x413)==NVD_WSAA_GPU);
    assert(nvd_wsaa_action(0x411)==NVD_WSAA_GPU);
    assert(nvd_wsaa_action(0x412)==NVD_WSAA_CPU);
    assert(nvd_wsaa_action(0x410)==NVD_WSAA_CPU);
    assert(nvd_wsaa_action(4)==NVD_WSAA_CPU);
    assert(nvd_wsaa_action(5)==NVD_WSAA_OPEN);
    assert(nvd_wsaa_ack(&state,0x413,1) && state==0x413);
    assert(!nvd_wsaa_ack(&state,0x412,0) && state==0x413); // Failed real handoff cannot advance state.
    assert(nvd_wsaa_ack(&state,0x412,1) && state==0x412);
    assert(nvd_wsaa_ack(&state,0x410,1) && state==0x410);
    assert(!nvd_wsaa_ack(&state,6,1) && state==0x410);
    assert(!nvd_wsaa_ack(&state,1ull<<32,1) && state==0x410);
    assert(!nvd_wsaa_ack(0,1,1));
    puts("PASS: WindowServer transition actions, transactional/non-console flags, real-handoff refusal and unchanged state on failure");
    return 0;
}
