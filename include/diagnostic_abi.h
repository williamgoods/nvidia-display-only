#ifndef NVD_DIAGNOSTIC_ABI_H
#define NVD_DIAGNOSTIC_ABI_H
#include "display_log.h"
#define NVD_DIAG_ABI 1u
#define NVD_DIAG_CLIENT 0x4e56444cu
enum { NVD_DIAG_STATUS, NVD_DIAG_READ, NVD_DIAG_CONTROL, NVD_DIAG_EVENT };
enum { NVD_DIAG_BEGIN, NVD_DIAG_ENABLE, NVD_DIAG_END, NVD_DIAG_FREEZE, NVD_DIAG_MARK };
#define NVD_GPU_INTERVAL_VALID (1u << 16)
static inline int nvd_diag_authorized(int is_root, int current_task_matches) {
    return is_root && current_task_matches;
}
static inline int nvd_diag_user_event_valid(const NvdLogRecord *record) {
    return record && record->session && record->frame && !record->head &&
        (record->kind == NVD_DMA_SUBMIT || record->kind == NVD_DMA_FENCE) &&
        !(record->flags & ~NVD_GPU_INTERVAL_VALID);
}
#endif
