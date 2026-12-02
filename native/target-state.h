/* Three private scanout allocations. The owner calls completed ONLY after a real
 * successful CE poll and accepted ONLY after NVKMS accepted the same allocation.
 * Caller holds its queue lock. No plugin "pixels valid" marker is fabricated. */
#ifndef NVD_TARGET_STATE_H
#define NVD_TARGET_STATE_H
#include <stdint.h>
#define NVD_TARGET_COUNT 3u
#define NVD_NO_TARGET UINT32_MAX
enum { NVD_TARGET_FREE, NVD_TARGET_COPYING, NVD_TARGET_READY, NVD_TARGET_FRONT, NVD_TARGET_PREVIOUS, NVD_TARGET_QUARANTINED };
typedef struct { uintptr_t allocation; uint64_t cookie, epoch, bytes, sequence; unsigned state; } NvdTarget;
typedef struct { NvdTarget targets[NVD_TARGET_COUNT]; unsigned front, previous; uint64_t epoch; } NvdTargetSet;
typedef struct { unsigned slot; uintptr_t allocation; uint64_t cookie, epoch, sequence; } NvdTargetTicket;
static inline void nvd_targets_init(NvdTargetSet *set, uint64_t epoch) {
#ifdef __cplusplus
    *set = NvdTargetSet{};
#else
    *set = (NvdTargetSet){0};
#endif
    set->front = set->previous = NVD_NO_TARGET; set->epoch = epoch;
}
static inline int nvd_target_bind(NvdTargetSet *set, unsigned slot, uintptr_t allocation, uint64_t cookie, uint64_t bytes) {
    if (slot >= NVD_TARGET_COUNT || !allocation || !cookie || !bytes || !set->epoch || set->targets[slot].allocation) return 0;
    for (unsigned i = 0; i < NVD_TARGET_COUNT; ++i)
        if (set->targets[i].allocation == allocation || set->targets[i].cookie == cookie) return 0;
    set->targets[slot] = (NvdTarget){allocation, cookie, set->epoch, bytes, 0, NVD_TARGET_FREE}; return 1;
}
static inline int nvd_target_matches(const NvdTargetSet *set, NvdTargetTicket ticket) {
    if (ticket.slot >= NVD_TARGET_COUNT) return 0;
    const NvdTarget *t = &set->targets[ticket.slot];
    return t->allocation && t->allocation == ticket.allocation && t->cookie == ticket.cookie &&
        t->epoch == ticket.epoch && set->epoch == ticket.epoch && t->sequence == ticket.sequence && ticket.sequence;
}
static inline int nvd_target_begin(NvdTargetSet *set, unsigned slot, uint64_t sequence, uint64_t bytes, NvdTargetTicket *out) {
    if (!out || slot >= NVD_TARGET_COUNT || !sequence || !bytes || slot == set->front || slot == set->previous) return 0;
    NvdTarget *t = &set->targets[slot];
    if (!t->allocation || t->state != NVD_TARGET_FREE || t->bytes < bytes || t->epoch != set->epoch) return 0;
    t->state = NVD_TARGET_COPYING; t->sequence = sequence;
    *out = (NvdTargetTicket){slot, t->allocation, t->cookie, t->epoch, sequence}; return 1;
}
static inline int nvd_target_completed(NvdTargetSet *set, NvdTargetTicket ticket) {
    if (!nvd_target_matches(set, ticket) || set->targets[ticket.slot].state != NVD_TARGET_COPYING) return 0;
    set->targets[ticket.slot].state = NVD_TARGET_READY; return 1;
}
static inline int nvd_target_prior_latched(NvdTargetSet *set) {
    if (set->previous != NVD_NO_TARGET) {
        if (set->previous >= NVD_TARGET_COUNT || set->targets[set->previous].state != NVD_TARGET_PREVIOUS) return 0;
        set->targets[set->previous].state = NVD_TARGET_FREE; set->previous = NVD_NO_TARGET;
    }
    return 1;
}
static inline int nvd_target_accepted(NvdTargetSet *set, NvdTargetTicket ticket) {
    if (!nvd_target_matches(set, ticket) || set->targets[ticket.slot].state != NVD_TARGET_READY ||
        set->previous != NVD_NO_TARGET || ticket.slot == set->front) return 0;
    if (set->front != NVD_NO_TARGET) {
        set->previous = set->front; set->targets[set->previous].state = NVD_TARGET_PREVIOUS;
    }
    set->front = ticket.slot; set->targets[ticket.slot].state = NVD_TARGET_FRONT; return 1;
}
static inline int nvd_target_quarantine(NvdTargetSet *set, NvdTargetTicket ticket) {
    if (!nvd_target_matches(set, ticket)) return 0;
    unsigned state = set->targets[ticket.slot].state;
    if (state != NVD_TARGET_COPYING && state != NVD_TARGET_READY) return 0;
    set->targets[ticket.slot].state = NVD_TARGET_QUARANTINED; return 1;
}
#endif
