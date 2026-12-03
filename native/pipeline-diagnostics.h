/* Diagnostic observations only. Call queue probes under the existing snapshot
 * lock; they never change source bytes, tickets, completion or retirement. */
#pragma once
#include <stdint.h>
#include "snapshot-ring.h"

enum NvdGatePath : uint32_t {
    NVD_GATE_UNKNOWN=0,NVD_GATE_MODE,NVD_GATE_TIMING,NVD_GATE_BACKING_ACQUIRE,
    NVD_GATE_BACKING_VALID,NVD_GATE_BACKING_RELEASE,NVD_GATE_GAMMA_GET,
    NVD_GATE_GAMMA_SET,NVD_GATE_WSAA,NVD_GATE_GAMMA_TRANSACTION,NVD_GATE_SERVICE,
    NVD_GATE_CAPTURE,NVD_GATE_POWER,NVD_GATE_STOP
};
/* Serialized by the real recursive gate. Restoring the prior tag preserves
 * nested ownership. A concurrent busy observation is a tag sample, not proof
 * that the same owner still holds the lock when the record is written. */
static inline uint32_t nvd_gate_enter(uint32_t *tag,uint32_t path) {
    return __atomic_exchange_n(tag,path,__ATOMIC_ACQ_REL);
}
static inline void nvd_gate_leave(uint32_t *tag,uint32_t prior) {
    __atomic_store_n(tag,prior,__ATOMIC_RELEASE);
}
struct NvdQueueProbe { uint64_t ready[SNAPSHOT_SLOTS],reader,dropped; };
static inline NvdQueueProbe nvd_queue_probe(const SnapshotRing &r) {
    NvdQueueProbe p={};p.dropped=r.dropped;
    for(unsigned i=0;i<SNAPSHOT_SLOTS;++i) {
        if(r.state[i]==SNAP_READY)p.ready[i]=r.sequence[i];
        if(r.state[i]==SNAP_READING)p.reader=r.sequence[i];
    }
    return p;
}
static inline unsigned nvd_queue_removed(const NvdQueueProbe &p,const SnapshotRing &r,uint64_t *ids) {
    unsigned count=0;
    for(unsigned i=0;i<SNAPSHOT_SLOTS;++i)if(p.ready[i] &&
        (r.sequence[i]!=p.ready[i] || r.state[i]!=SNAP_READY))ids[count++]=p.ready[i];
    return count;
}
struct NvdSlowLinkRequest { uint64_t tick,frame,session; };
struct NvdSlowLinkMailbox { uint64_t serial=0,tick=0,frame=0,session=0; };
/* One workloop writer, bounded readers; every shared field is atomic. No
 * unbounded retry or new GPU query. The mailbox intentionally keeps latest. */
static inline void nvd_slow_link_publish(NvdSlowLinkMailbox &m,const NvdSlowLinkRequest &r) {
    __atomic_add_fetch(&m.serial,1,__ATOMIC_ACQ_REL);
    __atomic_store_n(&m.tick,r.tick,__ATOMIC_RELAXED);
    __atomic_store_n(&m.frame,r.frame,__ATOMIC_RELAXED);
    __atomic_store_n(&m.session,r.session,__ATOMIC_RELAXED);
    __atomic_add_fetch(&m.serial,1,__ATOMIC_RELEASE);
}
static inline bool nvd_slow_link_copy(const NvdSlowLinkMailbox &m,NvdSlowLinkRequest &r) {
    for(unsigned attempt=0;attempt<2;++attempt) {
        uint64_t before=__atomic_load_n(&m.serial,__ATOMIC_ACQUIRE);
        if(!before || (before&1))continue;
        NvdSlowLinkRequest p={__atomic_load_n(&m.tick,__ATOMIC_RELAXED),
            __atomic_load_n(&m.frame,__ATOMIC_RELAXED),__atomic_load_n(&m.session,__ATOMIC_RELAXED)};
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if(before==__atomic_load_n(&m.serial,__ATOMIC_RELAXED) && p.frame && p.session) { r=p;return true; }
    }
    return false;
}
/* Normal sampling remains <=1Hz. A diagnostic slow-frame request may use the
 * second slot: all actual reads are >=500ms apart, hence <=2 in any [t,t+1s).
 * Clock rollback never bypasses the limit. elapsedNs is converted by caller. */
static inline bool nvd_link_sample_due(bool sampled,uint64_t now,uint64_t last,uint64_t elapsedNs,bool requested) {
    if(!sampled)return true;
    return now>=last && elapsedNs>=(requested?500000000ull:1000000000ull);
}
