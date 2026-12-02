#include "gamma-output.h"
#include <mach/mach_time.h>
extern "C" void absolutetime_to_nanoseconds(uint64_t, uint64_t *);
static_assert(NVD_GAMMA_ENTRIES == NVKMS_LUT_ARRAY_SIZE && NVD_GAMMA_HEADER_BYTES == NVKMS_LUT_VSS_HEADER_SIZE, "OLUT ABI");
static_assert(NVKMS_LUT_CAPS_LUT_ENTRY_SIZE == 8, "UNORM16 OLUT entry ABI");

void NvdGammaOutput::note(unsigned kind, IOReturn result, uint64_t a, uint64_t b, unsigned flags) {
    NvdLogRecord r = {}; r.tick = mach_absolute_time(); r.kind = kind; r.head = head;
    r.frame = desiredGeneration; r.result = (int32_t)result; r.value0 = a; r.value1 = b; r.flags = flags;
    nvd_log_write(log, r);
}
void NvdGammaOutput::configure(NvKmsKapiFunctionsTable *k, NvKmsKapiDevice *d, unsigned h, const NvKmsLUTCaps &caps, NvdLogRing *l) {
    kms = k; device = d; head = h; log = l; nvd_gamma_lease_init(&lease);
    supported = caps.supported && caps.entryFormat == NVKMS_LUT_FORMAT_UNORM16 && caps.lutEntries == NVD_GAMMA_ENTRIES + 1;
    note(NVD_GAMMA_CAPS, supported ? kIOReturnSuccess : kIOReturnUnsupported, caps.supported,
        (uint64_t)caps.lutEntries | ((uint64_t)caps.entryFormat << 32));
}
IOReturn NvdGammaOutput::save(unsigned channels, unsigned count, unsigned width, const void *data, bool sync, bool deferred) {
    ++requests;
    IOReturn result = !supported ? kIOReturnUnsupported : lease.uncertain ? kIOReturnNotReady : kIOReturnSuccess;
    NvdGammaTable *next = nullptr;
    if (result == kIOReturnSuccess) {
        next = (NvdGammaTable *)IOMalloc(sizeof(*next));
        result = !next ? kIOReturnNoMemory : !nvd_gamma_convert(next, channels, count, width, data) ? kIOReturnBadArgument : kIOReturnSuccess;
    }
    note(NVD_GAMMA_REQUEST, result, (uint64_t)channels | ((uint64_t)width << 32), count, sync ? NVD_GAMMA_SYNC : 0);
    if (result == kIOReturnSuccess && desiredGeneration == UINT64_MAX) result = kIOReturnNoResources;
    if (result == kIOReturnSuccess) {
        desired = *next; ++desiredGeneration;
        if (deferred) ++deferredRequests;
        note(NVD_GAMMA_SAVED, result, 0, 0, deferred ? NVD_GAMMA_DEFERRED : 0);
    } else { ++failures; note(NVD_GAMMA_FAILED, result); }
    if (next) IOFree(next, sizeof(*next));
    return result;
}
IOReturn NvdGammaOutput::allocate(unsigned index) {
    Slot &s = slots[index]; if (s.surface) return kIOReturnSuccess;
    /* Allocate immutable-front/pending resources only; no writes to live LUTs.
     * Matching vendor DRM allocation: pitch-linear, VRAM first, system fallback. */
    for (unsigned attempt = 0; attempt < 2; ++attempt) {
        NvKmsKapiAllocateMemoryParams a = {}; NvU8 compressed = 0;
        a.layout = NvKmsSurfaceMemoryLayoutPitch; a.type = NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT;
        a.size = NVD_GAMMA_LUT_BYTES; a.useVideoMemory = attempt == 0; a.compressible = &compressed;
        s.memory = kms->allocateMemory(device, &a);
        if (!s.memory) continue;
        if (!compressed && kms->mapMemory(device, s.memory, NVKMS_KAPI_MAPPING_TYPE_KERNEL, &s.map) && s.map) {
            NvKmsKapiCreateSurfaceParams p = {}; p.format = NvKmsSurfaceMemoryFormatR16G16B16A16;
            p.width = NVD_GAMMA_HEADER_BYTES / 8 + NVD_GAMMA_ENTRIES + 1; p.height = 1;
            p.planes[0].memory = s.memory; p.planes[0].pitch = NVD_GAMMA_LUT_BYTES;
            s.surface = kms->createSurface(device, &p);
            if (s.surface) return kIOReturnSuccess;
        }
        if (s.map) kms->unmapMemory(device, s.memory, NVKMS_KAPI_MAPPING_TYPE_KERNEL, s.map);
        kms->freeMemory(device, s.memory); s = {};
    }
    return kIOReturnNoMemory;
}
IOReturn NvdGammaOutput::stage(NvKmsKapiHeadRequestedConfig &h) {
    if (!desiredGeneration) return kIOReturnSuccess; // Initial boot uses disabled OLUT.
    if (lease.uncertain || lease.pending != NVD_GAMMA_NO_SLOT) return kIOReturnNotReady;
    replaying = desiredGeneration == lease.completedGeneration;
    unsigned slot = replaying ? lease.front : nvd_gamma_writable(&lease);
    if (slot >= 2) return kIOReturnNotReady;
    IOReturn result = allocate(slot);
    if (result != kIOReturnSuccess) { ++failures; note(NVD_GAMMA_FAILED, result); return result; }
    if (!replaying) {
        if (!nvd_gamma_pack((volatile uint16_t *)slots[slot].map, NVD_GAMMA_LUT_BYTES, &desired)) return kIOReturnBadArgument;
        __asm__ __volatile__("sfence" ::: "memory"); // CPU/WC stores visible before KMS consumes the table.
    }
    if (!nvd_gamma_begin(&lease, slot, desiredGeneration, replaying)) return kIOReturnNotReady;
    h.modeSetConfig.olut.enabled = NV_TRUE; h.modeSetConfig.olut.lutSurface = slots[slot].surface;
    h.modeSetConfig.olut.offset = 0; h.modeSetConfig.olut.vssSegments = 0;
    h.modeSetConfig.olut.lutEntries = NVD_GAMMA_ENTRIES + 1; h.flags.olutChanged = NV_TRUE;
    h.modeSetConfig.olutFpNormScale = NVKMS_OLUT_FP_NORM_SCALE_DEFAULT; h.flags.olutFpNormScaleChanged = NV_TRUE;
    return kIOReturnSuccess;
}
bool NvdGammaOutput::submitted(bool raw, int flipResult) {
    if (lease.pending == NVD_GAMMA_NO_SLOT) return raw && flipResult == NV_KMS_FLIP_RESULT_SUCCESS;
    bool ok = raw && flipResult == NV_KMS_FLIP_RESULT_SUCCESS;
    note(NVD_GAMMA_SUBMIT, ok ? kIOReturnSuccess : kIOReturnIOError, raw, (uint64_t)(int64_t)flipResult,
        (lease.pending << NVD_GAMMA_SLOT_SHIFT) | (replaying ? NVD_GAMMA_REPLAY : 0));
    if (ok) ok=nvd_gamma_accepted(&lease);
    if (ok) ++commits; else failed(kIOReturnIOError);
    return ok;
}
bool NvdGammaOutput::completed() {
    if (lease.pending == NVD_GAMMA_NO_SLOT) return !lease.uncertain;
    if (!nvd_gamma_latched(&lease)) return false;
    ++completions; note(NVD_GAMMA_LATCHED, kIOReturnSuccess, completions, lease.front); return true;
}
void NvdGammaOutput::failed(IOReturn result) {
    lease.uncertain = true; ++failures; note(NVD_GAMMA_FAILED, result, lease.pending, lease.front);
}
IOReturn NvdGammaOutput::waitForFlip() {
    uint64_t start = mach_absolute_time();
    for (;;) {
        NvBool pending = NV_TRUE;
        if (!kms->getFlipPendingStatus(device, head, NVKMS_KAPI_LAYER_PRIMARY_IDX, &pending)) return kIOReturnIOError;
        if (!pending) return kIOReturnSuccess;
        uint64_t elapsed = 0; absolutetime_to_nanoseconds(mach_absolute_time() - start, &elapsed);
        if (elapsed >= 100000000ull) return kIOReturnTimeout;
        IOSleep(1);
    }
}
IOReturn NvdGammaOutput::update(NvKmsKapiDisplay display, const NvKmsKapiDisplayMode &mode, NvKmsKapiSurface *surface) {
    if (!supported) return kIOReturnUnsupported;
    if (!surface || lease.uncertain) return kIOReturnNotReady;
    if (!request) request = (NvKmsKapiRequestedModeSetConfig *)IOMalloc(sizeof(*request));
    if (!reply) reply = (NvKmsKapiModeSetReplyConfig *)IOMalloc(sizeof(*reply));
    if (!request || !reply) { ++failures; note(NVD_GAMMA_FAILED, kIOReturnNoMemory); return kIOReturnNoMemory; }
    IOReturn result = waitForFlip(); // Drain prior accepted pixel commit before changing notifier slots.
    if (result != kIOReturnSuccess) { failed(result); return result; }
    bzero(request, sizeof(*request)); bzero(reply, sizeof(*reply));
    request->headsMask = 1u << head; auto &h = request->headRequestedConfig[head];
    h.modeSetConfig.bActive = NV_TRUE; h.modeSetConfig.numDisplays = 1; h.modeSetConfig.displays[0] = display;
    h.modeSetConfig.mode = mode; h.modeSetConfig.colorFormat = 3;
    result = stage(h); if (result != kIOReturnSuccess) return result;
    /* A LUT-only flip can leave the primary notifier unchanged. Reflip the SAME
     * retained current surface to arm a fresh completion for this atomic OLUT.
     * No mode/geometry changes and no target identity/retirement shortcuts. */
    auto &layer = h.layerRequestedConfig[NVKMS_KAPI_LAYER_PRIMARY_IDX];
    layer.config.surface = surface; layer.flags.surfaceChanged = NV_TRUE;
    layer.config.srcWidth = layer.config.dstWidth = (NvU16)mode.timings.hVisible;
    layer.config.srcHeight = layer.config.dstHeight = (NvU16)mode.timings.vVisible;
    layer.config.compParams.compMode = NVKMS_COMPOSITION_BLENDING_MODE_OPAQUE; layer.config.tearing = NV_FALSE;
    bool raw = kms->applyModeSetConfig(device, request, reply, NV_TRUE);
    if (!submitted(raw, (int)reply->flipResult)) return kIOReturnIOError;
    result = waitForFlip();
    if (result != kIOReturnSuccess) { failed(result); return result; }
    if (!completed()) { failed(kIOReturnIOError); return kIOReturnIOError; }
    return kIOReturnSuccess;
}
bool NvdGammaOutput::releaseStorage() {
    if (lease.uncertain || lease.front != NVD_GAMMA_NO_SLOT || lease.pending != NVD_GAMMA_NO_SLOT) return false;
    for (auto &s : slots) {
        if (s.surface) kms->destroySurface(device, s.surface);
        if (s.map) kms->unmapMemory(device, s.memory, NVKMS_KAPI_MAPPING_TYPE_KERNEL, s.map);
        if (s.memory) kms->freeMemory(device, s.memory); s = {};
    }
    if (request) { IOFree(request, sizeof(*request)); request = nullptr; }
    if (reply) { IOFree(reply, sizeof(*reply)); reply = nullptr; }
    return true;
}
void NvdGammaOutput::publish(IOService *owner) {
    const char *keys[] = {"NVDGammaRequests", "NVDGammaSavedGeneration", "NVDGammaAppliedGeneration", "NVDGammaCommits",
        "NVDGammaCompletions", "NVDGammaFailures", "NVDGammaDeferred", "NVDGammaUncertain"};
    uint64_t values[] = {requests, desiredGeneration, lease.completedGeneration, commits, completions, failures, deferredRequests, lease.uncertain};
    for (unsigned i = 0; i < 8; ++i) owner->setProperty(keys[i], values[i], 64);
}
