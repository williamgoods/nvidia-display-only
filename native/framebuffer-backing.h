#pragma once
#include <stdint.h>
class NvdFramebuffer;
// The controller's existing console/handoff allocation, NOT a private DMA
// target and NOT an AMD source. A lease keeps the allocation/device alive.
struct NvdFramebufferBacking {
    uintptr_t allocation, descriptor;
    uint64_t generation, physical, length, width, height, pitch;
};
static inline bool nvd_framebuffer_backing_geometry(const NvdFramebufferBacking &s) {
    return s.allocation && s.descriptor && s.generation && s.physical && s.length &&
        s.length<=UINT64_MAX-s.physical && s.width && s.width<=UINT16_MAX &&
        s.height && s.height<=UINT16_MAX && s.pitch>=s.width*4 && s.pitch<=INT32_MAX &&
        s.height<=s.length/s.pitch;
}
bool nvd_framebuffer_acquire(NvdFramebuffer *,NvdFramebufferBacking &);
bool nvd_framebuffer_valid(NvdFramebuffer *,const NvdFramebufferBacking &);
void nvd_framebuffer_release(NvdFramebuffer *,const NvdFramebufferBacking &);
