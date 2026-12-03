/* Owned by the framebuffer until its KAPI device is safely released.
 * Caller holds the framebuffer gate. With an engine, update() also holds
 * its workloop gate: no simultaneous pixel/color KMS submissions. runAction
 * serializes the caller; it does not dispatch onto the workloop thread. */
#pragma once
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include "kms-interface.h"
#include "display_log.h"
#include "gamma-table.h"

class NvdGammaOutput {
public:
    void configure(NvKmsKapiFunctionsTable *, NvKmsKapiDevice *, unsigned, const NvKmsLUTCaps &, NvdLogRing *);
    IOReturn save(unsigned, unsigned, unsigned, const void *, bool sync, bool deferred);
    IOReturn update(NvKmsKapiDisplay, const NvKmsKapiDisplayMode &, NvKmsKapiSurface *currentSurface);
    IOReturn stage(NvKmsKapiHeadRequestedConfig &); // Modeset includes desired/replayed OLUT.
    bool submitted(bool raw, int flipResult);
    bool completed(); // Only after new primary flip completion.
    void failed(IOReturn);
    void finishRequest(IOReturn result, bool deferred) { note(NVD_GAMMA_RESULT,result,requests,lease.completedGeneration,deferred?NVD_GAMMA_DEFERRED:0); }
    bool releaseStorage(); // Never frees front, pending or uncertain LUT storage.
    void publish(IOService *);
    bool supported = false;
    NvdGammaLease lease = {};
    uint64_t requests = 0, desiredGeneration = 0, commits = 0, completions = 0, failures = 0, deferredRequests = 0;
private:
    struct Slot { NvKmsKapiMemory *memory; NvKmsKapiSurface *surface; void *map; } slots[2] = {};
    NvdGammaTable desired = {};
    NvKmsKapiFunctionsTable *kms = nullptr; NvKmsKapiDevice *device = nullptr; unsigned head = 0;
    NvdLogRing *log = nullptr;
    NvKmsKapiRequestedModeSetConfig *request = nullptr; NvKmsKapiModeSetReplyConfig *reply = nullptr;
    bool replaying = false;
    IOReturn allocate(unsigned);
    IOReturn waitForFlip();
    void note(unsigned, IOReturn = kIOReturnSuccess, uint64_t = 0, uint64_t = 0, unsigned flags = 0);
};
