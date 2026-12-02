#include "diagnostic_abi.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

static NvdLogRing ring;
static unsigned accepted, done;
static uint64_t consumed, skipped, last_read;
static NvdLogRecord record(uint64_t frame) {
    NvdLogRecord r = {0};
    r.session = 7; r.frame = frame; r.kind = NVD_PRESENT;
    r.value0 = frame ^ UINT64_C(0x5a5aa5a5); r.value1 = ~r.value0;
    return r;
}
static void *writer(void *context) {
    uintptr_t worker = (uintptr_t)context;
    unsigned count = 0;
    for (unsigned i = 1; i <= 10000; ++i)
        count += nvd_log_write(&ring, record(((uint64_t)worker << 32) | i));
    __atomic_fetch_add(&accepted, count, __ATOMIC_RELAXED);
    return NULL;
}
static void *reader(void *unused) {
    (void)unused; uint64_t cursor = 0;
    for (;;) {
        NvdLogBatch batch;
        if (!nvd_log_read(&ring, cursor, &batch)) continue;
        if (!cursor) skipped += batch.oldest - 1;
        skipped += batch.skipped;
        for (uint64_t i = 0; i < batch.count; ++i) {
            NvdLogRecord *r = &batch.records[i];
            assert(r->id > last_read && r->session == 7 && r->kind == NVD_PRESENT);
            assert(r->value0 == (r->frame ^ UINT64_C(0x5a5aa5a5)) && r->value1 == ~r->value0);
            last_read = r->id; ++consumed;
        }
        cursor = batch.next_cursor;
        if (__atomic_load_n(&done, __ATOMIC_ACQUIRE) && cursor == batch.next) return NULL;
    }
}
static void write_fixture(const char *path) {
    FILE *file = fopen(path, "wb"); assert(file);
    NvdLogFileHeader h = {{'N','V','D','O','L','O','G','1'}, 1, 64, 1, 1, 9, 3, 5};
    assert(fwrite(&h, sizeof(h), 1, file) == 1);
    unsigned kinds[] = {NVD_SESSION_OPEN, NVD_SNAPSHOT_BEGIN, NVD_SNAPSHOT_END,
        NVD_DMA_SUBMIT, NVD_DMA_FENCE, NVD_FLIP_SUBMIT, NVD_SCANOUT_LATCHED,
        NVD_SOURCE_READY_END, NVD_TIMEOUT};
    uint64_t ticks[] = {0, 1000000, 2250000, 3000000, 5000000, 5100000, 7000000, 7500000, 8000000};
    for (unsigned i = 0; i < 9; ++i) {
        NvdLogRecord r = record(i == 7 ? 99 : 1);
        r.id = UINT64_C(9007199254740993) + i; r.tick = ticks[i]; r.kind = kinds[i];
        if (i == 8) r.result = -1;
        assert(fwrite(&r, sizeof(r), 1, file) == 1);
    }
    assert(!fclose(file));
}
int main(int argc, char **argv) {
    NvdLogBatch batch;
    nvd_log_init(&ring);
    assert(!nvd_log_write(&ring, record(1)) && ring.next == 1);
    assert(nvd_log_enable(&ring, 1));
    assert(nvd_log_lock(&ring));
    assert(!nvd_log_write(&ring, record(1)) && ring.lost == 1);
    assert(!nvd_log_read(&ring, 0, &batch));
    nvd_log_unlock(&ring);
    for (unsigned i = 1; i <= NVD_LOG_CAPACITY + 5; ++i) assert(nvd_log_write(&ring, record(i)));
    assert(nvd_log_read(&ring, 1, &batch));
    assert(batch.oldest == 6 && batch.skipped == 5 && batch.records[0].id == 6);
    assert(batch.lost == 1 && batch.count == NVD_LOG_BATCH);
    assert(!nvd_log_trigger(&ring, NVD_LOG_CAPACITY));
    assert(nvd_log_trigger(&ring, 2));
    assert(nvd_log_write(&ring, record(100)));
    assert(nvd_log_trigger(&ring, 2)); /* repeated fault must not extend capture */
    assert(nvd_log_write(&ring, record(101)));
    assert(!nvd_log_write(&ring, record(102)) && ring.frozen && ring.lost == 1);
    assert(nvd_log_read(&ring, UINT64_MAX, &batch) && !batch.count && batch.next_cursor == batch.next);
    assert(nvd_log_lock(&ring));
    assert(!nvd_log_reset(&ring, 1));
    nvd_log_unlock(&ring);
    assert(nvd_log_reset(&ring, 0));
    assert(nvd_log_read(&ring, 0, &batch) && !batch.count && batch.next == 1 && !batch.lost && !batch.state);
    assert(!nvd_log_write(&ring, record(900)));
    assert(nvd_log_reset(&ring, 1) && nvd_log_write(&ring, record(901)));
    assert(nvd_log_read(&ring, 0, &batch) && batch.count == 1 && batch.records[0].frame == 901 && batch.records[0].id == 1);
    for (int root = 0; root < 2; ++root) for (int task = 0; task < 2; ++task)
        assert(nvd_diag_authorized(root, task) == (root && task));
    NvdLogRecord user = record(1); user.kind = NVD_DMA_FENCE; user.flags = NVD_GPU_INTERVAL_VALID;
    assert(nvd_diag_user_event_valid(&user));
    user.flags |= 1; assert(!nvd_diag_user_event_valid(&user));
    user.flags = 0; user.head = 1; assert(!nvd_diag_user_event_valid(&user));
    user.head = 0; user.kind = NVD_FLIP_SUBMIT; assert(!nvd_diag_user_event_valid(&user));
    user.kind = NVD_DMA_SUBMIT; user.session = 0; assert(!nvd_diag_user_event_valid(&user));
    nvd_log_init(&ring); assert(nvd_log_enable(&ring, 1)); ring.next = UINT64_MAX;
    assert(!nvd_log_write(&ring, record(1)) && ring.next == UINT64_MAX);
    nvd_log_init(&ring); assert(nvd_log_enable(&ring, 1));
    pthread_t producers[4], consumer;
    assert(!pthread_create(&consumer, NULL, reader, NULL));
    for (uintptr_t i = 0; i < 4; ++i) assert(!pthread_create(&producers[i], NULL, writer, (void *)(i + 1)));
    for (unsigned i = 0; i < 4; ++i) pthread_join(producers[i], NULL);
    __atomic_store_n(&done, 1, __ATOMIC_RELEASE); pthread_join(consumer, NULL);
    assert(accepted + ring.lost == 40000 && ring.next == (uint64_t)accepted + 1);
    assert(consumed + skipped == accepted);
    if (argc == 2) write_fixture(argv[1]);
    puts("PASS: disabled path, contention loss, wrap/overrun, trigger freeze, ID exhaustion and 40000 concurrent write attempts");
    return 0;
}
