#pragma once
#include <stdint.h>

// Host wall-clock diagnostics only. Readers get independent atomic snapshots.
struct NvdTimingStats {
    uint64_t calls=0,totalNs=0,maxNs=0,slow=0,failures=0,invalidClocks=0;
};
static inline void nvd_timing_max(uint64_t *value,uint64_t next) {
    uint64_t prior=__atomic_load_n(value,__ATOMIC_RELAXED);
    while(next>prior && !__atomic_compare_exchange_n(value,&prior,next,false,__ATOMIC_RELAXED,__ATOMIC_RELAXED)) {}
}
static inline void nvd_timing_record(NvdTimingStats &s,uint64_t ns,bool valid,bool ok) {
    __atomic_fetch_add(&s.calls,1,__ATOMIC_RELAXED);
    if(!ok)__atomic_fetch_add(&s.failures,1,__ATOMIC_RELAXED);
    if(!valid) { __atomic_fetch_add(&s.invalidClocks,1,__ATOMIC_RELAXED);return; }
    __atomic_fetch_add(&s.totalNs,ns,__ATOMIC_RELAXED);nvd_timing_max(&s.maxNs,ns);
    if(ns>=250000ull)__atomic_fetch_add(&s.slow,1,__ATOMIC_RELAXED);
}
