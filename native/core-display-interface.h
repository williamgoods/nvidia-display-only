/* Kernel-private display discovery, without the old application GPU-VA ABI. */
#ifndef NVD_CORE_DISPLAY_INTERFACE_H
#define NVD_CORE_DISPLAY_INTERFACE_H
#define NVD_DISPLAY_INTERFACE_VERSION 1u
#define NVD_DISPLAY_INTERFACE_NAME "NVDDisplayInterface"
typedef struct { unsigned version; void *kapi; void *physicalForVA; } NvdDisplayInterface;
#endif
