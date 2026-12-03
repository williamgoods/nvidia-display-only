/* Fixed-size, allocation-free event recording. Diagnostic integration lives in
 * kernel/diagnostic-client.h; hardware use still requires a reboot test. */
#ifndef NVD_DISPLAY_LOG_H
#define NVD_DISPLAY_LOG_H
#include <stdint.h>
#ifdef KERNEL
#include <libkern/libkern.h>
#else
#include <string.h>
#endif

#ifndef NVD_LOG_CAPACITY
#define NVD_LOG_CAPACITY 16384u
#endif
#define NVD_LOG_VERSION 1u
#define NVD_LOG_BATCH 60u
/* Native kernel copy path has no host thread CPU accounting. Distinguish
 * unavailable accounting from a measured zero without changing record layout. */
#define NVD_HOST_CPU_UNAVAILABLE (1u << 17)
#if NVD_LOG_CAPACITY < 4 || (NVD_LOG_CAPACITY & (NVD_LOG_CAPACITY - 1))
#error NVD_LOG_CAPACITY must be a power of two, at least four
#endif

enum NvdEvent {
    NVD_SESSION_OPEN = 1, NVD_GPU_INIT_BEGIN, NVD_GPU_INIT_END,
    NVD_DISPLAY_FOUND, NVD_MODE_BEGIN, NVD_MODE_END,
    NVD_PRESENT, NVD_SOURCE_READY_BEGIN, NVD_SOURCE_READY_END,
    NVD_SNAPSHOT_BEGIN, NVD_SNAPSHOT_END, NVD_PUBLISH,
    NVD_WORKER_WAKE, NVD_DMA_SUBMIT, NVD_DMA_FENCE,
    NVD_FLIP_SUBMIT, NVD_SCANOUT_LATCHED, NVD_COALESCED,
    NVD_REJECTED, NVD_TIMEOUT, NVD_RECOVERY_BEGIN, NVD_RECOVERY_END,
    NVD_SLEEP, NVD_WAKE, NVD_SESSION_CLOSE, NVD_TRIGGER,NVD_WINDOWSERVER_STATE,
    NVD_GAMMA_CAPS, NVD_GAMMA_REQUEST, NVD_GAMMA_SAVED, NVD_GAMMA_SUBMIT,
    NVD_GAMMA_LATCHED, NVD_GAMMA_FAILED, NVD_GAMMA_SCALE, NVD_GAMMA_TRANSACTION, NVD_GAMMA_RESULT,
    NVD_WORKER_POLICY, NVD_WORKER_POLL,
    NVD_OUTPUT_CALL, NVD_FRAME_CALLS, NVD_FRAME_CALL_TIME, NVD_FRAME_WORKER_TIME,
    NVD_FLIP_YIELD, NVD_SOURCE_LOCK_CALL, NVD_SOURCE_CAPTURE, NVD_SOURCE_LINK,
    NVD_VBL_DELIVERY, NVD_VBL_SIGNALS,
    NVD_CE_PLAN,NVD_CE_SUBMIT_WORK,NVD_CE_SUBMIT_BASE,NVD_CE_PROGRESS,NVD_DEVICE_LINK,
    NVD_TRANSACTION_BEGIN,NVD_TRANSACTION_END,NVD_TRANSACTION_SOURCE,
    NVD_QUEUE_PUBLISH,NVD_QUEUE_COALESCED,NVD_PRIOR_FLIP_PENDING,NVD_PRIOR_FLIP_WAIT,
    NVD_CAPTURE_GATE_BUSY,NVD_LINK_SAMPLE_CONTEXT
};
enum { NVD_GAMMA_SYNC = 1u, NVD_GAMMA_DEFERRED = 2u, NVD_GAMMA_REPLAY = 4u, NVD_GAMMA_SLOT_SHIFT = 8u };
enum { NVD_POLL_DMA = 1u, NVD_POLL_FLIP = 2u, NVD_POLL_LATE = 4u, NVD_POLL_SAMPLED = 8u, NVD_POLL_ARM_FAILED = 16u };
enum { NVD_CALL_RM_SUBMIT = 1u, NVD_CALL_RM_POLL = 2u, NVD_CALL_FLIP_QUERY = 3u, NVD_CALL_FLIP_APPLY = 4u,
    NVD_CALL_OK = 1u << 8, NVD_CALL_PENDING = 1u << 9, NVD_CALL_TERMINAL = 1u << 10,
    NVD_CALL_SAMPLED = 1u << 11, NVD_CALL_SLOW = 1u << 12, NVD_CALL_API_TRUE = 1u << 13,
    NVD_CALL_CONTROL = 1u << 14, NVD_CALL_CLOCK_INVALID = 1u << 15 };
enum { NVD_FRAME_ACCEPTED = 1u, NVD_FRAME_DRAINED = 2u, NVD_FRAME_FAULTED = 4u,
    NVD_FRAME_DMA_OBSERVED = 8u, NVD_FRAME_CLOCK_INVALID = 16u };
enum { NVD_BOUNDARY_AVAILABLE=1u, NVD_BOUNDARY_CLOCK_INVALID=2u, NVD_BOUNDARY_CONTROL=4u,
    NVD_BOUNDARY_BATCHED=8u, NVD_BOUNDARY_COUNT_SKEW=16u, NVD_BOUNDARY_SAMPLED=32u,
    NVD_BOUNDARY_LATE=64u };
enum { NVD_CE_AVAILABLE=1u,NVD_CE_SUBMIT_OK=2u,NVD_CE_POLL_VALID=4u,NVD_CE_COMPLETE=8u,
    NVD_CE_SAMPLED=16u,NVD_CE_CHANGED=32u,NVD_CE_CACHED_BASE=64u,NVD_CE_PARTIAL=128u,
    NVD_CE_SOURCE_SHIFT=8u,NVD_CE_TARGET_SHIFT=10u };
enum { NVD_PIPELINE_AVAILABLE=1u,NVD_PIPELINE_CLOCK_INVALID=2u,
    NVD_PIPELINE_BEGIN_DROP=4u,NVD_PIPELINE_PUBLISH_DROP=8u,
    NVD_PIPELINE_PRIOR_KNOWN=16u,NVD_PIPELINE_WAITED=32u };
enum { NVD_LOG_ENABLED = 1u, NVD_LOG_TRIGGERED = 2u, NVD_LOG_FROZEN = 4u };

typedef struct {
    uint64_t id, tick, session, frame, value0, value1;
    uint32_t kind, head;
    int32_t result;
    uint32_t flags;
} NvdLogRecord;
typedef struct {
    uint64_t version, state, oldest, next, next_cursor, lost, skipped, count;
    NvdLogRecord records[NVD_LOG_BATCH];
} NvdLogBatch;
typedef struct {
    uint32_t lock, enabled, frozen, triggered;
    uint64_t next, lost, post_remaining;
    NvdLogRecord records[NVD_LOG_CAPACITY];
} NvdLogRing;

/* A file begins with this header, followed by record_count little-endian records.
 * The eventual collector must encode explicitly if ported to a big-endian host. */
typedef struct {
    char magic[8]; /* NVDOLOG1 */
    uint32_t version, record_bytes, timebase_numer, timebase_denom;
    uint64_t record_count, lost, overwritten;
} NvdLogFileHeader;
#ifdef __cplusplus
static_assert(sizeof(NvdLogRecord) == 64 && sizeof(NvdLogBatch) <= 4096 && sizeof(NvdLogFileHeader) == 48, "log layout");
#else
_Static_assert(sizeof(NvdLogRecord) == 64 && sizeof(NvdLogBatch) <= 4096 && sizeof(NvdLogFileHeader) == 48, "log layout");
#endif

/* Initialization requires exclusive ownership, before publication to writers. */
static inline void nvd_log_init(NvdLogRing *ring) {
    memset(ring, 0, sizeof(*ring)); ring->next = 1;
}
static inline int nvd_log_lock(NvdLogRing *ring) {
    uint32_t expected = 0;
    return __atomic_compare_exchange_n(&ring->lock, &expected, 1, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED);
}
static inline void nvd_log_unlock(NvdLogRing *ring) {
    __atomic_store_n(&ring->lock, 0, __ATOMIC_RELEASE);
}
static inline int nvd_log_enable(NvdLogRing *ring, int enabled) {
    if (!nvd_log_lock(ring)) return 0;
    __atomic_store_n(&ring->enabled, !!enabled, __ATOMIC_RELEASE);
    nvd_log_unlock(ring); return 1;
}
/* Reset under the ring lock; unlike init, this is safe with active producers.
 * Old storage is not exported because the published ID range becomes empty. */
static inline int nvd_log_reset(NvdLogRing *ring, int enabled) {
    if (!nvd_log_lock(ring)) return 0;
    ring->next = 1; ring->triggered = 0; ring->post_remaining = 0;
    __atomic_store_n(&ring->lost, 0, __ATOMIC_RELAXED);
    __atomic_store_n(&ring->frozen, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&ring->enabled, !!enabled, __ATOMIC_RELEASE);
    nvd_log_unlock(ring); return 1;
}
/* Capture a bounded post-fault window without allowing repeated errors to keep
 * extending it. At most half the ring is post-trigger, retaining earlier context. */
static inline int nvd_log_trigger(NvdLogRing *ring, uint64_t post_events) {
    if (post_events > NVD_LOG_CAPACITY / 2 || !nvd_log_lock(ring)) return 0;
    if (!ring->triggered) {
        ring->triggered = 1; ring->post_remaining = post_events;
        if (!post_events) __atomic_store_n(&ring->frozen, 1, __ATOMIC_RELEASE);
    }
    nvd_log_unlock(ring); return 1;
}
static inline int nvd_log_write(NvdLogRing *ring, NvdLogRecord record) {
    if (!__atomic_load_n(&ring->enabled, __ATOMIC_ACQUIRE) || __atomic_load_n(&ring->frozen, __ATOMIC_ACQUIRE)) return 0;
    if (!nvd_log_lock(ring)) {
        __atomic_fetch_add(&ring->lost, 1, __ATOMIC_RELAXED); return 0;
    }
    int written = 0;
    if (__atomic_load_n(&ring->enabled, __ATOMIC_RELAXED) && !ring->frozen && ring->next != UINT64_MAX) {
        record.id = ring->next++;
        ring->records[(record.id - 1) & (NVD_LOG_CAPACITY - 1)] = record;
        written = 1;
        if (ring->triggered && ring->post_remaining && !--ring->post_remaining)
            __atomic_store_n(&ring->frozen, 1, __ATOMIC_RELEASE);
    }
    nvd_log_unlock(ring); return written;
}
/* Only a trusted collector may expose this batch through the future kernel ABI.
 * No pointers or pixel contents are part of a record. Failed reads do not spin. */
static inline int nvd_log_read(NvdLogRing *ring, uint64_t cursor, NvdLogBatch *out) {
    if (!out || !nvd_log_lock(ring)) return 0;
    uint64_t oldest = ring->next > NVD_LOG_CAPACITY ? ring->next - NVD_LOG_CAPACITY : 1;
    uint64_t from = cursor ? cursor : oldest;
    memset(out, 0, sizeof(*out));
    out->version = NVD_LOG_VERSION;
    out->state = (__atomic_load_n(&ring->enabled, __ATOMIC_RELAXED) ? NVD_LOG_ENABLED : 0) | (ring->triggered ? NVD_LOG_TRIGGERED : 0) | (ring->frozen ? NVD_LOG_FROZEN : 0);
    out->oldest = oldest; out->next = ring->next;
    out->lost = __atomic_load_n(&ring->lost, __ATOMIC_RELAXED);
    if (from < oldest) { out->skipped = oldest - from; from = oldest; }
    if (from > ring->next) from = ring->next;
    while (from < ring->next && out->count < NVD_LOG_BATCH)
        out->records[out->count++] = ring->records[(from++ - 1) & (NVD_LOG_CAPACITY - 1)];
    out->next_cursor = from;
    nvd_log_unlock(ring); return 1;
}
#endif
