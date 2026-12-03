/* Native system-memory -> VRAM Copy Engine upload, using NVIDIA RM CeUtils.
 * No application rendering API, Metal, Vulkan, shader compiler or user helper.
 * RM/API/GPU locks are held for a single operation, NEVER for completion waits.
 * The caller supplies only its own pinned pages and keeps BOTH backing objects
 * alive. A submit error can follow a partial DMA: never pretend it queued nothing.
 */
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wsign-conversion"
#pragma clang diagnostic ignored "-Wimplicit-int-conversion"
#pragma clang diagnostic ignored "-Wshorten-64-to-32"
#include <nv.h>
#include <nv-priv.h>
#include <os/os.h>
#include <osapi.h>
#include "gpu/gpu.h"
#include <core/thread_state.h>
#include <core/locks.h>
#include <mem_mgr/mem.h>
#include "kernel/gpu/mem_mgr/mem_mgr.h"
#include "kernel/gpu/mem_mgr/ce_utils.h"
#include "ctrl/ctrl0050.h"
#include "resserv/rs_server.h"
#include "resserv/rs_client.h"
#pragma clang diagnostic pop
#include "ce-upload.h"
#include "upload-plan.h"

enum { NVD_CE_READY, NVD_CE_IN_FLIGHT, NVD_CE_UNCERTAIN };
typedef struct { MEMORY_DESCRIPTOR *memory; NvU64 offset, bytes; } NvdCeRun;
struct NvdCeUpload {
    OBJGPU *gpu;
    CeUtils *ce;
    MEMORY_DESCRIPTOR *destination;
    NvdCeRun *runs; NvU32 runCount;
    NvU64 bytes, work, started;
    NvU32 state;
    NvdCeTrace trace;
};

/* Every entry has its own RM thread state. The caller may sleep between polls;
 * this helper has no sleep/delay, busy loop or timeout disguised as completion. */
typedef struct { THREAD_STATE_NODE thread; void *fp; nvidia_stack_t *stack; OBJGPU *gpu; NvBool api, gpuLock; } NvdRmScope;
static NV_STATUS enter(NvdRmScope *scope, OBJGPU *gpu) {
    NV_STATUS result;
    portMemSet(scope, 0, sizeof(*scope)); scope->gpu = gpu;
    NV_ENTER_RM_RUNTIME(scope->stack, scope->fp);
    threadStateInit(&scope->thread, THREAD_STATE_FLAGS_NONE);
    result = rmapiLockAcquire(API_LOCK_FLAGS_NONE, RM_LOCK_MODULES_OSAPI);
    if (result != NV_OK) return result;
    scope->api = NV_TRUE;
    result = rmDeviceGpuLocksAcquire(gpu, GPUS_LOCK_FLAGS_NONE, RM_LOCK_MODULES_OSAPI);
    if (result == NV_OK) scope->gpuLock = NV_TRUE;
    return result;
}
static void leave(NvdRmScope *scope) {
    if (scope->gpuLock) rmDeviceGpuLocksRelease(scope->gpu, GPUS_LOCK_FLAGS_NONE, NULL);
    if (scope->api) rmapiLockRelease();
    threadStateFree(&scope->thread, THREAD_STATE_FLAGS_NONE);
    NV_EXIT_RM_RUNTIME(scope->stack, scope->fp);
}

NV_STATUS nvd_ce_upload_open(void *opaque, NvU32 client, NvU32 memory,
        const NvU64 *pages, NvU32 pageCount, NvU64 bytes, NvdCeUpload **out) {
    nv_state_t *nv = opaque;
    OBJGPU *gpu;
    NvdCeUpload *upload;
    NvdRmScope scope;
    NV_STATUS status;
    RsClient *rmClient = NULL; Memory *rmMemory = NULL;
    if (!out) return NV_ERR_INVALID_ARGUMENT;
    *out = NULL;
    if (!nv || !nvd_pages_valid((const uint64_t *)pages,pageCount,bytes) || !client || !memory)
        return NV_ERR_INVALID_ARGUMENT;
    gpu = NV_GET_NV_PRIV_PGPU(nv);
    if (!gpu) return NV_ERR_INVALID_STATE;
    upload = portMemAllocNonPaged(sizeof(*upload));
    if (!upload) return NV_ERR_NO_MEMORY;
    portMemSet(upload, 0, sizeof(*upload)); upload->gpu = gpu; upload->bytes = bytes;
    for(NvU32 first=0;first<pageCount;) {
        NvdPageRun run; if(!nvd_page_run((const uint64_t *)pages,pageCount,bytes,first,&run)) { portMemFree(upload);return NV_ERR_INVALID_ARGUMENT; }
        ++upload->runCount;first+=run.count;
    }
    upload->runs=portMemAllocNonPaged((NvLength)upload->runCount*sizeof(NvdCeRun));
    if(!upload->runs) { portMemFree(upload);return NV_ERR_NO_MEMORY; }
    portMemSet(upload->runs,0,(NvLength)upload->runCount*sizeof(NvdCeRun));
    status = enter(&scope, gpu);
    if (status == NV_OK) {
        MemoryManager *manager = GPU_GET_MEMORY_MANAGER(gpu);
        if (!manager) status = NV_ERR_INVALID_STATE;
        else if (!manager->pCeUtils) status = memmgrInitCeUtils(manager, NV_FALSE, NV_TRUE);
        if (status == NV_OK) status = serverGetClientUnderLock(&g_resServ, client, &rmClient);
        if (status == NV_OK) status = memGetByHandle(rmClient, memory, &rmMemory);
        if (status == NV_OK && (!rmMemory->pMemDesc || rmMemory->pMemDesc->pGpu != gpu ||
                memdescGetAddressSpace(rmMemory->pMemDesc) != ADDR_FBMEM ||
                memdescGetSize(rmMemory->pMemDesc) < bytes)) status = NV_ERR_INVALID_ARGUMENT;
        if (status == NV_OK) {
            upload->destination = rmMemory->pMemDesc;
            memdescAddRef(upload->destination);
            NvU32 first=0;
            for(NvU32 i=0;i<upload->runCount && status==NV_OK;++i) {
                NvdPageRun run; nvd_page_run((const uint64_t *)pages,pageCount,bytes,first,&run);
                NvU64 mappedBytes=(run.bytes+4095)&~4095ull;
                status=memdescCreate(&upload->runs[i].memory,gpu,mappedBytes,0,NV_TRUE,ADDR_SYSMEM,NV_MEMORY_CACHED,MEMDESC_FLAGS_NONE);
                if(status==NV_OK)memdescDescribe(upload->runs[i].memory,ADDR_SYSMEM,run.address,mappedBytes);
                upload->runs[i].offset=run.offset;upload->runs[i].bytes=run.bytes;first+=run.count;
            }
        }
        if (status == NV_OK) {
            upload->ce = manager->pCeUtils;
        } else {
            for(NvU32 i=0;i<upload->runCount;++i)if(upload->runs[i].memory)memdescDestroy(upload->runs[i].memory);
            if (upload->destination) memdescDestroy(upload->destination);
        }
    }
    leave(&scope);
    if (status != NV_OK) { portMemFree(upload->runs);portMemFree(upload); return status; }
    *out = upload; return NV_OK;
}

int nvd_ce_upload_trace(const NvdCeUpload *upload,NvdCeTrace *out) {
    if(!upload || !out || out->version!=NVD_CE_DIAGNOSTIC_VERSION || out->bytes!=sizeof(*out) ||
        !(upload->trace.flags&NVD_CE_TRACE_PLAN))return 0;
    *out=upload->trace;return 1;
}
static NV_STATUS transfer(NvdCeUpload *upload, NvBool readback) {
    NvdRmScope scope; NV_STATUS status;
    CEUTILS_MEMCOPY_PARAMS params = {0};
    if (!upload || upload->state != NVD_CE_READY) return NV_ERR_INVALID_STATE;
    portMemSet(&upload->trace,0,sizeof(upload->trace));
    upload->trace.version=NVD_CE_DIAGNOSTIC_VERSION;upload->trace.bytes=sizeof(upload->trace);
    upload->trace.flags=NVD_CE_TRACE_PLAN;upload->trace.runs=upload->runCount;upload->trace.bytesTotal=upload->bytes;
    status = enter(&scope, upload->gpu);
    if (status == NV_OK) {
        upload->trace.submittedBefore=upload->ce->lastSubmittedPayload;
        // Cached vendor value; do not add a hardware completion read at submit.
        upload->trace.completedBefore=upload->ce->lastCompletedPayload;
        upload->trace.flags|=NVD_CE_TRACE_BASE;
        upload->state = NVD_CE_UNCERTAIN; upload->started = osGetMonotonicTimeNs();
        for(NvU32 i=0;i<upload->runCount && status==NV_OK;++i) {
            portMemSet(&params,0,sizeof(params));NvdCeRun *run=&upload->runs[i];
            params.pSrcMemDesc=readback?upload->destination:run->memory;
            params.pDstMemDesc=readback?run->memory:upload->destination;
            params.srcOffset=readback?run->offset:0;params.dstOffset=readback?0:run->offset;
            params.length=run->bytes;params.flags=NV0050_CTRL_MEMSET_FLAGS_ASYNC;
            status=ceutilsMemcopy(upload->ce,&params);
            if(status==NV_OK && params.submittedWorkId) {
                upload->work=params.submittedWorkId;upload->trace.targetWork=params.submittedWorkId;
                upload->trace.flags|=NVD_CE_TRACE_PARTIAL;
            }
            else if(status==NV_OK)status=NV_ERR_INVALID_STATE;
        }
        upload->trace.submittedAfter=upload->ce->lastSubmittedPayload;
        if(status==NV_OK) { upload->state=NVD_CE_IN_FLIGHT;upload->trace.flags|=NVD_CE_TRACE_SUBMITTED; }
        /* On ANY failed submission retain descriptors and backing allocations.
         * CeUtils may already have queued part of the copy before failing. */
    }
    leave(&scope); return status;
}
NV_STATUS nvd_ce_upload_submit(NvdCeUpload *upload) { return transfer(upload, NV_FALSE); }
NV_STATUS nvd_ce_upload_readback(NvdCeUpload *upload) { return transfer(upload, NV_TRUE); }

NV_STATUS nvd_ce_upload_poll(NvdCeUpload *upload, NvBool *completed, NvU64 *wallNs) {
    NvdRmScope scope; NV_STATUS status;
    if (!completed || !upload) return NV_ERR_INVALID_ARGUMENT;
    *completed = NV_FALSE; if (wallNs) *wallNs = 0;
    if (upload->state != NVD_CE_IN_FLIGHT) return NV_ERR_INVALID_STATE;
    status = enter(&scope, upload->gpu);
    if (status == NV_OK) {
        NvU64 progress=ceutilsUpdateProgress(upload->ce);
        upload->trace.observedCompleted=progress;upload->trace.sharedSubmitted=upload->ce->lastSubmittedPayload;
        ++upload->trace.pollCount;upload->trace.flags|=NVD_CE_TRACE_POLL;
        if(progress>=upload->work) {
            upload->state = NVD_CE_READY; *completed = NV_TRUE;upload->trace.flags|=NVD_CE_TRACE_COMPLETE;
            if (wallNs) *wallNs = osGetMonotonicTimeNs() - upload->started;
        }
    }
    leave(&scope); return status;
}

NV_STATUS nvd_ce_upload_close(NvdCeUpload **pointer) {
    NvdRmScope scope; NV_STATUS status;
    if (!pointer || !*pointer) return NV_ERR_INVALID_ARGUMENT;
    NvdCeUpload *upload = *pointer;
    if (upload->state != NVD_CE_READY) return NV_ERR_BUSY_RETRY;
    status = enter(&scope, upload->gpu);
    if (status == NV_OK) {
        for(NvU32 i=0;i<upload->runCount;++i)memdescDestroy(upload->runs[i].memory);
        memdescDestroy(upload->destination);
    }
    leave(&scope);
    if (status == NV_OK) { portMemFree(upload->runs);portMemFree(upload); *pointer = NULL; }
    return status;
}
