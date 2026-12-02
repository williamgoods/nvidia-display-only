#include "diagnostic_abi.h"
static io_connect_t gNvdDiagnostic;
static uint64_t gNvdChecked;
static int gNvdActive;
static mach_timebase_info_data_t gNvdTimebase;
static BOOL nvdHelperOpen(io_service_t service) {
    return IOServiceOpen(service, mach_task_self(), NVD_DIAG_CLIENT, &gNvdDiagnostic) == KERN_SUCCESS;
}
static void nvdHelperEvent(unsigned kind, uint64_t session, uint64_t frame,
        uint64_t value0, uint64_t value1, int result, unsigned flags) {
    if (!gNvdDiagnostic) return;
    if (!gNvdTimebase.denom) mach_timebase_info(&gNvdTimebase);
    uint64_t tick = mach_absolute_time();
    uint64_t elapsed = (tick - gNvdChecked) * gNvdTimebase.numer / gNvdTimebase.denom;
    if (!gNvdChecked || elapsed >= 250000000ull) {
        uint64_t state[2] = {0}; uint32_t count = 2;
        gNvdActive = !IOConnectCallScalarMethod(gNvdDiagnostic, NVD_DIAG_STATUS, NULL, 0, state, &count) &&
            count == 2 && state[0] == NVD_DIAG_ABI && state[1];
        gNvdChecked = tick;
    }
    if (!gNvdActive) return;
    NvdLogRecord record = {0}; record.session = session; record.frame = frame;
    record.kind = kind; record.value0 = value0; record.value1 = value1; record.result = result; record.flags = flags;
    (void)IOConnectCallStructMethod(gNvdDiagnostic, NVD_DIAG_EVENT, &record, sizeof(record), NULL, NULL);
}
