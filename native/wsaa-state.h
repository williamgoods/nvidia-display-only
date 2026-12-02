/* WindowServer source-access handshake; NEVER a GPU completion or pixel-valid
 * flag. The caller must perform the real engine start/drain/handoff before ack. */
#ifndef NVD_WSAA_STATE_H
#define NVD_WSAA_STATE_H
#include <stdint.h>
enum { NVD_WSAA_CPU=0,NVD_WSAA_GPU=1,NVD_WSAA_OPEN=2,NVD_WSAA_INVALID=-1 };
static inline int nvd_wsaa_action(uint64_t value) {
    if(value>UINT32_MAX)return NVD_WSAA_INVALID;
    switch(value&15u) {
        case 0:case 2:case 4:return NVD_WSAA_CPU;
        case 1:case 3:return NVD_WSAA_GPU;
        case 5:return NVD_WSAA_OPEN;
        default:return NVD_WSAA_INVALID;
    }
}
static inline int nvd_wsaa_ack(uint32_t *state,uint64_t value,int actual_transition_succeeded) {
    if(!state || !actual_transition_succeeded || nvd_wsaa_action(value)==NVD_WSAA_INVALID)return 0;
    *state=(uint32_t)value;return 1;
}
#endif
