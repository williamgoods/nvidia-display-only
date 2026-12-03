#pragma once
#include <stdint.h>
#include "timing-stats.h"

// Separate kernel-private diagnostic ABI; no change to the RM or KMS tables.
#define NVD_YIELD_INTERFACE_NAME "NVDKmsYieldDiagnostics"
#define NVD_YIELD_INTERFACE_VERSION 1u
struct NvdYieldProbe { uint64_t calls=0,totalNs=0,invalidClocks=0; };
struct NvdYieldTotals { NvdTimingStats timing;uint64_t scopeRefusals=0; };
struct NvdYieldInterface {
    uint32_t version=0,bytes=0;
    bool (*begin)(NvdYieldProbe *)=nullptr;
    bool (*end)(NvdYieldProbe *)=nullptr;
    void (*totals)(NvdYieldTotals *)=nullptr;
};
extern "C" void nvd_kms_yield(void);
extern "C" bool nvd_kms_yield_interface(NvdYieldInterface *);
