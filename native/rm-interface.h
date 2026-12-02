/* Kernel-to-kernel only. No function table/pointer is returned by a user client. */
#ifndef NVD_RM_INTERFACE_H
#define NVD_RM_INTERFACE_H
#include "ce-upload.h"
#define NVD_RM_INTERFACE_VERSION 1u
#define NVD_RM_INTERFACE_NAME "NVDNativeCopyInterface"
typedef struct NvdCopyChannel NvdCopyChannel;
typedef struct {
    NvU32 version, bytes;
    void *context;
    NV_STATUS (*open)(void *, void *kapiDevice, void *kapiMemory, const NvU64 *, NvU32, NvU64, NvdCopyChannel **);
    NV_STATUS (*submit)(NvdCopyChannel *);
    NV_STATUS (*readback)(NvdCopyChannel *);
    NV_STATUS (*poll)(NvdCopyChannel *, NvBool *, NvU64 *);
    NV_STATUS (*close)(NvdCopyChannel **);
} NvdRMInterface;
#endif
