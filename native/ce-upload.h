/* Private kernel interface. Never expose handles, pages or this pointer to user space.
 * The caller serializes each channel and owns prepared source pages and a pinned
 * KAPI VRAM allocation until close succeeds. A memdesc reference alone is NOT a
 * reference to the allocation's backing storage. */
#ifndef NVD_CE_UPLOAD_H
#define NVD_CE_UPLOAD_H
#include <nvtypes.h>
#include <nvstatus.h>
#include "ce-diagnostics.h"
typedef struct NvdCeUpload NvdCeUpload;
#ifdef __cplusplus
extern "C" {
#endif
NV_STATUS nvd_ce_upload_open(void *nv, NvU32 client, NvU32 memory,
    const NvU64 *ownedPages, NvU32 pageCount, NvU64 bytes, NvdCeUpload **out);
NV_STATUS nvd_ce_upload_submit(NvdCeUpload *upload);
/* Initialization-only image-integrity check, not an application readback API. */
NV_STATUS nvd_ce_upload_readback(NvdCeUpload *upload);
/* A successful poll with completed=false does not release any ownership. */
NV_STATUS nvd_ce_upload_poll(NvdCeUpload *upload, NvBool *completed, NvU64 *wallNs);
/* Cached observations only; same serialized channel owner, no extra RM/GPU read. */
int nvd_ce_upload_trace(const NvdCeUpload *upload,NvdCeTrace *out);
/* Refuses in-flight or uncertain submissions. On success consumes *upload. */
NV_STATUS nvd_ce_upload_close(NvdCeUpload **upload);
#ifdef __cplusplus
}
#endif
#endif
