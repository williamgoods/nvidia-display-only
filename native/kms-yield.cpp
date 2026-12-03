/* Observe the original IOSleep(1); never change its scheduling semantics.
 * Probes are synchronous, stack-owned, and may only be ended by their thread.
 * Other threads never dereference a probe belonging to a different thread. */
#include "kms-yield.h"
#include <IOKit/IOLib.h>
#include <mach/mach_time.h>
extern "C" void absolutetime_to_nanoseconds(uint64_t,uint64_t *);
extern "C" thread_t current_thread(void);

namespace {
struct Slot { uintptr_t owner=0;NvdYieldProbe *probe=nullptr; };
Slot slots[16];
NvdTimingStats timing;
uint64_t refusals=0;

bool begin(NvdYieldProbe *probe) {
    if(!probe)return false;
    uintptr_t thread=(uintptr_t)current_thread();
    if(!thread)return false;
    for(auto &slot:slots)if(__atomic_load_n(&slot.owner,__ATOMIC_ACQUIRE)==thread) {
        __atomic_fetch_add(&refusals,1,__ATOMIC_RELAXED);return false;
    }
    for(auto &slot:slots) {
        uintptr_t empty=0;
        if(__atomic_compare_exchange_n(&slot.owner,&empty,thread,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {
            *probe={};slot.probe=probe;return true;
        }
    }
    __atomic_fetch_add(&refusals,1,__ATOMIC_RELAXED);return false;
}
bool end(NvdYieldProbe *probe) {
    uintptr_t thread=(uintptr_t)current_thread();
    if(!thread || !probe)return false;
    for(auto &slot:slots)if(__atomic_load_n(&slot.owner,__ATOMIC_ACQUIRE)==thread && slot.probe==probe) {
        slot.probe=nullptr;__atomic_store_n(&slot.owner,0,__ATOMIC_RELEASE);return true;
    }
    return false;
}
void totals(NvdYieldTotals *out) {
    if(!out)return;
    out->timing.calls=__atomic_load_n(&timing.calls,__ATOMIC_RELAXED);
    out->timing.totalNs=__atomic_load_n(&timing.totalNs,__ATOMIC_RELAXED);
    out->timing.maxNs=__atomic_load_n(&timing.maxNs,__ATOMIC_RELAXED);
    out->timing.slow=__atomic_load_n(&timing.slow,__ATOMIC_RELAXED);
    out->timing.failures=0;
    out->timing.invalidClocks=__atomic_load_n(&timing.invalidClocks,__ATOMIC_RELAXED);
    out->scopeRefusals=__atomic_load_n(&refusals,__ATOMIC_RELAXED);
}
}
extern "C" void nvd_kms_yield(void) {
    uint64_t start=mach_absolute_time();
    IOSleep(1);
    uint64_t finish=mach_absolute_time(),ns=0;bool valid=finish>=start;
    if(valid)absolutetime_to_nanoseconds(finish-start,&ns);
    nvd_timing_record(timing,ns,valid,true);
    uintptr_t thread=(uintptr_t)current_thread();
    for(auto &slot:slots)if(__atomic_load_n(&slot.owner,__ATOMIC_ACQUIRE)==thread) {
        // Only this same thread can be executing or unregistering its probe.
        if(auto *p=slot.probe) { ++p->calls;if(valid)p->totalNs+=ns;else ++p->invalidClocks; }
        break;
    }
}
extern "C" bool nvd_kms_yield_interface(NvdYieldInterface *out) {
    if(!out || out->version!=NVD_YIELD_INTERFACE_VERSION || out->bytes!=sizeof(*out))return false;
    out->begin=begin;out->end=end;out->totals=totals;return true;
}
