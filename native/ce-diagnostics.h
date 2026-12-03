#ifndef NVD_CE_DIAGNOSTICS_H
#define NVD_CE_DIAGNOSTICS_H
#include <stdint.h>
#define NVD_CE_DIAGNOSTIC_VERSION 1u
#define NVD_CE_DIAGNOSTIC_NAME "NVDNativeCopyDiagnostics"
enum { NVD_CE_TRACE_PLAN=1u,NVD_CE_TRACE_BASE=2u,NVD_CE_TRACE_SUBMITTED=4u,
    NVD_CE_TRACE_POLL=8u,NVD_CE_TRACE_PARTIAL=16u,NVD_CE_TRACE_COMPLETE=32u };
typedef struct {
    uint32_t version,bytes,flags,runs;
    uint64_t bytesTotal,submittedBefore,completedBefore,submittedAfter,targetWork;
    uint64_t observedCompleted,sharedSubmitted,pollCount;
} NvdCeTrace;
// Diagnostic result domain, not an IOReturn or a fabricated RM status.
enum { NVD_LINK_OK=0u,NVD_LINK_NO_DEVICE=1u,NVD_LINK_PM_UNAVAILABLE=2u,
    NVD_LINK_NO_CAPABILITY=3u,NVD_LINK_INVALID_READ=4u,NVD_LINK_NO_INTERFACE=5u };
typedef struct {
    uint32_t version,bytes;
    int (*copyState)(const void *,NvdCeTrace *);
    void *deviceContext;
    uint32_t (*readLink)(void *,uint32_t *);
} NvdCeDiagnosticInterface;
#endif
