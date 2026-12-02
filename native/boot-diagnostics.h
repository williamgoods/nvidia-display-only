#pragma once
#include <stdint.h>

// Boot breadcrumbs complement the volatile event ring. Never log kernel
// addresses or claim a bool/presence result is a framework IOReturn.
enum NvdBootStage : unsigned {
    NVD_B_CLIENT, NVD_B_PIPE_INIT, NVD_B_TRANSACTION_NEW, NVD_B_VALIDATE,
    NVD_B_PERFORM, NVD_B_RESOURCE_NEW, NVD_B_RESOURCE_INIT,
    NVD_B_RESOURCE_INITIALIZE, NVD_B_BACKING, NVD_B_PREPARE, NVD_B_COMPLETE,
    NVD_B_SYSMEM_NEW, NVD_B_SYSMEM_INIT, NVD_B_TASK_NEW, NVD_B_TASK_INIT,
    NVD_B_MAP_NEW, NVD_B_CAPTURE, NVD_B_SURFACE_LOCK, NVD_B_SURFACE_UNLOCK,
    NVD_B_SOURCE_MAP, NVD_B_FB_MEMORY_INIT, NVD_B_FB_MEMORY_PREPARE,
    NVD_B_FB_MEMORY_COMPLETE, NVD_B_FB_RESOURCE_PREPARE, NVD_B_FB_RESOURCE_COMPLETE,
    NVD_B_STAGE_COUNT
};
enum NvdBootReason : unsigned {
    NVD_R_NONE, NVD_R_DELEGATED, NVD_R_ABSENT, NVD_R_BASE_INIT,
    NVD_R_NO_CACHE, NVD_R_BACKING, NVD_R_ALIAS, NVD_R_TYPE,
    NVD_R_GEOMETRY, NVD_R_IDENTITY, NVD_R_OVERFLOW, NVD_R_BACKING_PREPARE,
    NVD_R_MEMORY_PREPARE, NVD_R_BEGIN_STATE, NVD_R_END_STATE,
    NVD_R_FORMAT, NVD_R_SURFACE_LOCK, NVD_R_GATE_BUSY, NVD_R_OUTPUT_STATE,
    NVD_R_MODE, NVD_R_MEMORY_LENGTH, NVD_R_MAP, NVD_R_MAP_LENGTH,
    NVD_R_SNAPSHOT, NVD_R_SURFACE_UNLOCK, NVD_R_NOT_ATTACHED, NVD_R_BUSY,
    NVD_R_NO_SURFACE, NVD_R_NO_RESOURCE, NVD_R_NOT_PREPARED, NVD_R_DENIED,
    NVD_R_REASON_COUNT
};
enum NvdBootDomain : unsigned { NVD_D_NONE, NVD_D_BOOL, NVD_D_IOR, NVD_D_PRESENCE };
struct NvdBootLimit { uint64_t seen; uint32_t changes; int32_t last; };

// Fixed work, no locks/allocations. Repeats are sampled only through occurrence
// 1024; up to eight later result changes per bucket remain observable.
static inline bool nvd_boot_admit(NvdBootLimit *limit,int32_t result,bool failed) {
    uint64_t seen=__atomic_add_fetch(&limit->seen,1,__ATOMIC_RELAXED);
    int32_t previous=__atomic_exchange_n(&limit->last,result,__ATOMIC_RELAXED);
    bool changed=failed && seen>1 && previous!=result &&
        __atomic_add_fetch(&limit->changes,1,__ATOMIC_RELAXED)<=8;
    return seen<=4 || (failed && seen<=1024 && !(seen&(seen-1))) || changed;
}
uint64_t nvd_boot_id();
uint64_t nvd_boot_identity(uint64_t *slot);
void nvd_boot_record(uint64_t operation,NvdBootStage stage,bool returning,
    NvdBootDomain domain,int32_t result,NvdBootReason reason,uint64_t object=0,
    uint64_t related=0,uint64_t a=0,uint64_t b=0);
static inline uint64_t nvd_boot_enter(NvdBootStage stage,uint64_t object=0,
    uint64_t related=0,uint64_t a=0,uint64_t b=0) {
    uint64_t operation=nvd_boot_id();
    nvd_boot_record(operation,stage,false,NVD_D_NONE,0,NVD_R_NONE,object,related,a,b);
    return operation;
}
