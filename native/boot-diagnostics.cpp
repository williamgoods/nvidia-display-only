#include "boot-diagnostics.h"
#include <IOKit/IOLib.h>
#include <mach/mach_time.h>

static uint64_t nextIdentity=0,suppressed=0,emitted=0;
static NvdBootLimit limits[NVD_B_STAGE_COUNT][NVD_R_REASON_COUNT][2][4]={};
static const char *const stages[]={"client","pipe-init","transaction-new","validate",
    "perform","resource-new","resource-init","resource-initialize","backing",
    "prepare","complete","sysmem-new","sysmem-init","task-new","task-init",
    "map-new","capture","surface-lock","surface-unlock","source-map",
    "fb-memory-init","fb-memory-prepare","fb-memory-complete","fb-resource-prepare","fb-resource-complete"};
static const char *const reasons[]={"none","delegated","absent","base-init","no-cache",
    "backing","alias","type","geometry","identity","overflow","backing-prepare",
    "memory-prepare","begin-state","end-state","format","surface-lock","gate-busy",
    "output-state","mode","memory-length","map","map-length","snapshot",
    "surface-unlock","not-attached","busy","no-surface","no-resource","not-prepared","denied"};
static const char *const domains[]={"none","bool","ior","presence"};
static_assert(sizeof(stages)/sizeof(*stages)==NVD_B_STAGE_COUNT,"stage names");
static_assert(sizeof(reasons)/sizeof(*reasons)==NVD_R_REASON_COUNT,"reason names");
uint64_t nvd_boot_id() { return __atomic_add_fetch(&nextIdentity,1,__ATOMIC_RELAXED); }
uint64_t nvd_boot_identity(uint64_t *slot) {
    uint64_t value=__atomic_load_n(slot,__ATOMIC_RELAXED);
    if(!value) { uint64_t expected=0,candidate=nvd_boot_id();
        if(__atomic_compare_exchange_n(slot,&expected,candidate,false,__ATOMIC_RELAXED,__ATOMIC_RELAXED))value=candidate;
        else value=expected;
    }
    return value;
}
void nvd_boot_record(uint64_t op,NvdBootStage stage,bool returning,NvdBootDomain domain,
    int32_t result,NvdBootReason reason,uint64_t object,uint64_t related,uint64_t a,uint64_t b) {
    if(stage>=NVD_B_STAGE_COUNT || reason>=NVD_R_REASON_COUNT || domain>NVD_D_PRESENCE)return;
    bool failed=returning && ((domain==NVD_D_IOR && result!=0) ||
        ((domain==NVD_D_BOOL || domain==NVD_D_PRESENCE) && result==0));
    if(!nvd_boot_admit(&limits[stage][reason][returning][domain],result,failed)) {
        __atomic_fetch_add(&suppressed,1,__ATOMIC_RELAXED);return;
    }
    // A global ceiling also bounds pathological alternation among reasons.
    uint64_t position=__atomic_fetch_add(&emitted,1,__ATOMIC_RELAXED);
    if(position>=2048) {
        __atomic_fetch_add(&suppressed,1,__ATOMIC_RELAXED);return;
    }
    IOLog("NVDisplayOnly: diag v=1 op=%llu tick=%llu stage=%s phase=%s domain=%s result=0x%x reason=%s object=%llu related=%llu a=%llu b=%llu suppressed=%llu\n",
        op,mach_absolute_time(),stages[stage],returning?"return":"enter",domains[domain],
        (uint32_t)result,reasons[reason],object,related,a,b,__atomic_load_n(&suppressed,__ATOMIC_RELAXED));
    if(position==2047)IOLog("NVDisplayOnly: diag-limit v=1 emitted=2048; subsequent boot breadcrumbs suppressed\n");
}
