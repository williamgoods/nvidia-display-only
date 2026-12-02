/* All transfers are system-memory -> private VRAM through the RM Copy Engine.
 * One private work loop owns DMA/flip state; producer threads only fill snapshots.
 * No work on the producer thread waits for GPU completion or display locks. */
#include "output-engine.h"
#include "gamma-output.h"
#include <mach/mach_time.h>
#include <mach/thread_policy.h>
#include <IOKit/IOMapper.h>
extern "C" void absolutetime_to_nanoseconds(uint64_t, uint64_t *);
extern "C" void nanoseconds_to_absolutetime(uint64_t, uint64_t *);
extern "C" kern_return_t thread_policy_set(thread_t,thread_policy_flavor_t,thread_policy_t,mach_msg_type_number_t);
OSDefineMetaClassAndStructors(NvdOutputEngine, OSObject)

void NvdOutputEngine::note(unsigned kind, uint64_t frame, uint64_t a, uint64_t b, int result) {
    if (!log) return;
    NvdLogRecord r = {}; r.tick = mach_absolute_time(); r.session = session; r.frame = frame;
    r.kind = kind; r.head = head; r.value0 = a; r.value1 = b; r.result = result;
    if(kind==NVD_DMA_FENCE)r.flags|=NVD_HOST_CPU_UNAVAILABLE;
    nvd_log_write(log, r);
}

bool NvdOutputEngine::configure(const NvdRMInterface *api, NvKmsKapiFunctionsTable *table, NvKmsKapiDevice *dev,
        unsigned outputHead, NvKmsKapiDisplay dpy, const NvKmsKapiDisplayMode *timing, unsigned row,
        uint64_t epoch, NvdLogRing *journal) {
    if (!api || api->version != NVD_RM_INTERFACE_VERSION || api->bytes != sizeof(*api) || !api->context ||
        !api->open || !api->submit || !api->readback || !api->poll || !api->close || !table || !dev || !timing || !dpy || !epoch ||
        outputHead >= 8 || !timing->timings.hVisible || !timing->timings.vVisible ||
        timing->timings.hVisible > 16384 || timing->timings.vVisible > 16384 ||
        !timing->timings.pixelClockHz || !timing->timings.hTotal || !timing->timings.vTotal ||
        timing->timings.hTotal > 65535 || timing->timings.vTotal > 65535 || (row & 3) ||
        row < (uint64_t)timing->timings.hVisible * 4 || (uint64_t)row * timing->timings.vVisible > (64ull << 20)) return false;
    // This backend describes physical RAM directly. An IOMMU requires a real
    // device DMA mapping implementation; never assume its IOVAs equal RAM pages.
    IOMapper::checkForSystemMapper();
    if(IOMapper::gSystem) { IOLog("NVDisplayOnly: system DMA mapper present; physical-page CE backend refused\n");return false; }
    rm = *api; kms = table; device = dev; head = outputHead; display = dpy; mode = *timing; pitch = row;
    bytes = (uint64_t)pitch * mode.timings.vVisible; session = epoch; log = journal;
    lock = IOLockAlloc(); if (!lock) return false;
    snapshot_init(&snapshots); nvd_targets_init(&targetSet, epoch);
    request = (NvKmsKapiRequestedModeSetConfig *)IOMalloc(sizeof(*request));
    reply = (NvKmsKapiModeSetReplyConfig *)IOMalloc(sizeof(*reply));
    if (!request || !reply) return false;
    for (unsigned s = 0; s < SNAPSHOT_SLOTS; ++s) {
        Source &source = sources[s]; source.count = (unsigned)((bytes + 4095) / 4096);
        source.pages = (NvU64 *)IOMalloc((size_t)source.count * sizeof(NvU64));
        source.memory = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut | kIOMemoryPhysicallyContiguous, (bytes + 4095) & ~4095ull, 4096);
        if(!source.memory)source.memory = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut, (bytes + 4095) & ~4095ull, 4096);
        if (!source.pages || !source.memory || source.memory->prepare(kIODirectionInOut) != kIOReturnSuccess) return false;
        source.prepared = true;
        for (unsigned i = 0; i < source.count; ++i) {
            IOByteCount length = 0;
            source.pages[i] = source.memory->getPhysicalSegment((IOByteCount)i * 4096, &length, kIOMemoryMapperNone);
            if (!source.pages[i] || (source.pages[i] & 4095) || length < 4096) return false;
        }
    }
    for (unsigned t = 0; t < NVD_TARGET_COUNT; ++t) {
        Target &target = targets[t]; NvKmsKapiAllocateMemoryParams allocation = {}; NvU8 compressed = 0;
        allocation.layout = NvKmsSurfaceMemoryLayoutPitch; allocation.type = NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT;
        allocation.size = (bytes + 65535) & ~65535ull; allocation.useVideoMemory = NV_TRUE; allocation.compressible = &compressed;
        target.memory = kms->allocateMemory(device, &allocation);
        if (!target.memory || compressed) return false;
        if (!nvd_target_bind(&targetSet, t, (uintptr_t)target.memory, ((epoch & 0x00ffffffffffffffull) << 8) | (t + 1), bytes)) return false;
        NvKmsKapiCreateSurfaceParams surface = {}; surface.planes[0].memory = target.memory; surface.planes[0].pitch = pitch;
        surface.width = mode.timings.hVisible; surface.height = mode.timings.vVisible; surface.format = NvKmsSurfaceMemoryFormatX8R8G8B8;
        target.surface = kms->createSurface(device, &surface); if (!target.surface) return false;
        for (unsigned s = 0; s < SNAPSHOT_SLOTS; ++s)
            if (rm.open(rm.context, device, target.memory, sources[s].pages, sources[s].count, bytes, &target.copies[s]) != NV_OK) return false;
    }
    if (!verifyTargets()) return false;
    loop = IOWorkLoop::workLoop(); if (!loop) return false;
    wake = IOInterruptEventSource::interruptEventSource(this, wakeAction);
    timer = IOTimerEventSource::timerEventSource(this, timerAction);
    if (!wake || !timer || loop->addEventSource(wake) != kIOReturnSuccess || loop->addEventSource(timer) != kIOReturnSuccess) return false;
    uint64_t periodNs=(uint64_t)mode.timings.hTotal*mode.timings.vTotal*1000000000ull/mode.timings.pixelClockHz;
    uint64_t period=0,budget=0;nanoseconds_to_absolutetime(periodNs,&period);
    nanoseconds_to_absolutetime(periodNs/4<1500000ull?periodNs/4:1500000ull,&budget);
    if(period && period<=UINT32_MAX && budget && budget<=UINT32_MAX) {
        thread_time_constraint_policy_data_t policy={(uint32_t)period,(uint32_t)budget,(uint32_t)period,TRUE};
        kern_return_t status=thread_policy_set(loop->getThread(),THREAD_TIME_CONSTRAINT_POLICY,(thread_policy_t)&policy,THREAD_TIME_CONSTRAINT_POLICY_COUNT);
        IOLog("NVDisplayOnly: private transfer worker policy result %d, period %llu ns\n",status,periodNs);
    }
    retain(); workerReference = true; wake->enable(); note(NVD_SESSION_OPEN, 0, bytes, pitch);
    return true;
}

bool NvdOutputEngine::waitForTest(NvdCopyChannel *channel) {
    uint64_t start=mach_absolute_time();
    for (;;) {
        NvBool completed=NV_FALSE;NvU64 ns=0;NV_STATUS status=rm.poll(channel,&completed,&ns);
        if(status!=NV_OK)break;if(completed)return true;
        uint64_t elapsed=0;absolutetime_to_nanoseconds(mach_absolute_time()-start,&elapsed);
        if(elapsed>100000000ull)break;IOSleep(1);
    }
    // A partially initialized engine with uncertain DMA also keeps every backing
    // object pinned. The controller must retain the KAPI device until reboot.
    if(!workerReference) { retain();workerReference=true; }
    fault(kIOReturnTimeout);return false;
}
bool NvdOutputEngine::verifyTargets() {
    note(NVD_GPU_INIT_BEGIN,0,bytes);
    uint32_t *data=(uint32_t *)sources[0].memory->getBytesNoCopy();
    for(unsigned target=0;target<NVD_TARGET_COUNT;++target) {
        uint32_t seed=0x6b294e31u^(target*0x10204081u);
        for(size_t i=0;i<(size_t)bytes/4;++i)data[i]=(uint32_t)i*0x9e3779b9u^seed;
        __asm__ __volatile__("sfence" ::: "memory");
        auto *channel=targets[target].copies[0];
        if(rm.submit(channel)!=NV_OK) {
            if(!workerReference) { retain();workerReference=true; }fault(kIOReturnIOError);return false;
        }
        if(!waitForTest(channel))return false;
        bzero(data,(size_t)bytes);__asm__ __volatile__("sfence" ::: "memory");
        if(rm.readback(channel)!=NV_OK) {
            if(!workerReference) { retain();workerReference=true; }fault(kIOReturnIOError);return false;
        }
        if(!waitForTest(channel))return false;
        __sync_synchronize();
        for(size_t i=0;i<(size_t)bytes/4;++i)if(data[i]!=((uint32_t)i*0x9e3779b9u^seed)) {
            note(NVD_GPU_INIT_END,0,target,i,kIOReturnIOError);
            IOLog("NVDisplayOnly: full-frame native CE integrity check failed; no private target will be displayed\n");return false;
        }
    }
    note(NVD_GPU_INIT_END,0,bytes,NVD_TARGET_COUNT);
    IOLog("NVDisplayOnly: native CE full-frame upload/readback verified for all three private targets\n");return true;
}

bool NvdOutputEngine::capture(const void *source, uint64_t length) {
    if (!source || length != bytes || !lock || !wake) return false;
    SnapshotTicket ticket = {};
    IOLockLock(lock);
    uint64_t droppedBefore=snapshots.dropped;
    bool accepted = !closing && !faulted && !capturing && snapshot_begin(&snapshots, &ticket);
    if(snapshots.dropped!=droppedBefore)note(NVD_COALESCED,ticket.sequence,snapshots.dropped-droppedBefore);
    if (accepted) capturing = true;
    IOLockUnlock(lock);
    if (!accepted) return false;
    note(NVD_PRESENT, ticket.sequence); note(NVD_SNAPSHOT_BEGIN, ticket.sequence, bytes);
    bcopy(source, sources[ticket.slot].memory->getBytesNoCopy(), (size_t)bytes);
    note(NVD_SNAPSHOT_END, ticket.sequence);
    IOLockLock(lock);
    droppedBefore=snapshots.dropped;
    bool published = snapshot_publish(&snapshots, ticket);
    if(snapshots.dropped!=droppedBefore)note(NVD_COALESCED,ticket.sequence,snapshots.dropped-droppedBefore);
    if (published) note(NVD_PUBLISH, ticket.sequence);
    if (published) wake->interruptOccurred(nullptr, nullptr, 0);
    capturing = false;
    IOLockUnlock(lock);
    return published;
}

void NvdOutputEngine::wakeAction(OSObject *owner, IOInterruptEventSource *, int) { ((NvdOutputEngine *)owner)->step(); }
void NvdOutputEngine::timerAction(OSObject *owner, IOTimerEventSource *) { ((NvdOutputEngine *)owner)->step(); }

void NvdOutputEngine::fault(int status) {
    IOLockLock(lock); faulted = true; closing = true;
    if (active) nvd_target_quarantine(&targetSet, targetTicket);
    IOLockUnlock(lock);
    note(status==(int)kIOReturnTimeout?NVD_TIMEOUT:NVD_REJECTED, active ? sourceTicket.sequence : 0, 0, 0, status);
    IOLog("NVDisplayOnly: native output stopped; pinned DMA/scanout resources retained (status %#x)\n", status);
}

void NvdOutputEngine::step() {
    // This private work loop serializes every invocation. Neither KMS calls nor RM
    // submission/polling runs while the producer's snapshot queue lock is held.
    IOLockLock(lock); bool stopped = closing, broken = faulted; IOLockUnlock(lock);
    if (broken) return;
    if (!active && !stopped) {
        IOLockLock(lock);
        bool taken = snapshot_take(&snapshots, &sourceTicket);
        unsigned target = NVD_NO_TARGET;
        for (unsigned t = 0; taken && t < NVD_TARGET_COUNT; ++t)
            if (nvd_target_begin(&targetSet, t, sourceTicket.sequence, bytes, &targetTicket)) { target = t; break; }
        if (taken && target == NVD_NO_TARGET) snapshot_finish(&snapshots, sourceTicket);
        active = taken && target != NVD_NO_TARGET;
        IOLockUnlock(lock);
        if (!active) return;
        note(NVD_WORKER_WAKE, sourceTicket.sequence); note(NVD_DMA_SUBMIT, sourceTicket.sequence, bytes);
        if (rm.submit(targets[target].copies[sourceTicket.slot]) != NV_OK) { fault(kIOReturnIOError); return; }
        copying = true; waitingSince = mach_absolute_time();
    }
    if (!active) return;
    if (copying) {
        NvBool complete = NV_FALSE; NvU64 ns = 0;
        NV_STATUS status = rm.poll(targets[targetTicket.slot].copies[sourceTicket.slot], &complete, &ns);
        if (status != NV_OK) { fault((int)status); return; }
        if (!complete) {
            uint64_t wall = 0; absolutetime_to_nanoseconds(mach_absolute_time() - waitingSince, &wall);
            if (wall > 100000000ull) { fault(kIOReturnTimeout); return; }
            timer->setTimeoutUS(100); return;
        }
        note(NVD_DMA_FENCE, sourceTicket.sequence, ns); // Host observation only: no invented GPU timestamp.
        IOLockLock(lock); bool valid = nvd_target_completed(&targetSet, targetTicket); IOLockUnlock(lock);
        if (!valid) { fault(kIOReturnNotPermitted); return; }
        copying = false;
    }
    // A previous accepted flip MUST have completed before its old front retires.
    NvBool pending = NV_TRUE;
    if (!kms->getFlipPendingStatus(device, head, NVKMS_KAPI_LAYER_PRIMARY_IDX, &pending)) { fault(kIOReturnIOError); return; }
    if (pending) {
        uint64_t wall = 0; absolutetime_to_nanoseconds(mach_absolute_time() - waitingSince, &wall);
        if (wall > 100000000ull) { fault(kIOReturnTimeout); return; }
        timer->setTimeoutUS(250); return;
    }
    IOLockLock(lock); stopped = closing;
    bool valid = nvd_target_prior_latched(&targetSet) && nvd_target_matches(&targetSet, targetTicket);
    IOLockUnlock(lock);
    if (!valid) { fault(kIOReturnNotPermitted); return; }
    if (!stopped) {
        if (!submitSurface(targets[targetTicket.slot].surface)) {
            // No assumption about a refused commit's notifier slot or accepted work.
            fault(kIOReturnIOError); return;
        }
        IOLockLock(lock); valid = nvd_target_accepted(&targetSet, targetTicket); IOLockUnlock(lock);
        if (!valid) { fault(kIOReturnNotPermitted); return; }
        note(NVD_FLIP_SUBMIT, sourceTicket.sequence);
        __atomic_fetch_add(&submittedFrames,1,__ATOMIC_RELEASE);
    }
    IOLockLock(lock);
    valid = snapshot_finish(&snapshots, sourceTicket); active = false;
    IOLockUnlock(lock);
    if (!valid) { fault(kIOReturnNotPermitted); return; }
    if (!stopped) timer->setTimeoutUS(0); // Consume the newest ready snapshot next.
}

IOReturn NvdOutputEngine::applyGamma(NvdGammaOutput *gamma, NvKmsKapiSurface *boot) {
    if (!loop || !gamma || !boot) return kIOReturnNotReady;
    return loop->runAction(gammaAction, this, gamma, boot);
}
IOReturn NvdOutputEngine::gammaAction(OSObject *owner, void *color, void *boot, void *, void *) {
    auto *me = (NvdOutputEngine *)owner; auto *gamma = (NvdGammaOutput *)color;
    IOLockLock(me->lock); bool closed = me->closing || me->faulted; IOLockUnlock(me->lock);
    if (closed) return kIOReturnNotReady;
    NvKmsKapiSurface *surface = me->targetSet.front == NVD_NO_TARGET ? (NvKmsKapiSurface *)boot : me->targets[me->targetSet.front].surface;
    IOReturn result = gamma->update(me->display, me->mode, surface);
    if (gamma->lease.uncertain) me->fault((int)result);
    return result;
}

bool NvdOutputEngine::submitSurface(NvKmsKapiSurface *surface) {
    bzero(request, sizeof(*request)); bzero(reply, sizeof(*reply));
    request->headsMask = 1u << head;
    NvKmsKapiHeadRequestedConfig &h = request->headRequestedConfig[head];
    h.modeSetConfig.bActive = NV_TRUE; h.modeSetConfig.numDisplays = 1; h.modeSetConfig.displays[0] = display;
    h.modeSetConfig.mode = mode; h.modeSetConfig.colorFormat = 3; h.modeSetConfig.olutFpNormScale = NVKMS_OLUT_FP_NORM_SCALE_DEFAULT;
    NvKmsKapiLayerRequestedConfig &layer = h.layerRequestedConfig[NVKMS_KAPI_LAYER_PRIMARY_IDX];
    layer.config.surface = surface;
    layer.config.srcWidth = layer.config.dstWidth = (NvU16)mode.timings.hVisible;
    layer.config.srcHeight = layer.config.dstHeight = (NvU16)mode.timings.vVisible;
    layer.config.compParams.compMode = NVKMS_COMPOSITION_BLENDING_MODE_OPAQUE;
    layer.config.tearing = NV_FALSE; layer.flags.surfaceChanged = NV_TRUE;
    return kms->applyModeSetConfig(device, request, reply, NV_TRUE) && reply->flipResult == NV_KMS_FLIP_RESULT_SUCCESS;
}

bool NvdOutputEngine::shutdown(NvKmsKapiSurface *retainedHandoff) {
    // Stop/remove event sources only after the currently executing action has
    // returned. active=false alone does not prove the worker stopped touching us.
    IOWorkLoop *heldLoop=loop;
    if(!heldLoop)return shutdownLocked(retainedHandoff);
    heldLoop->retain();
    IOReturn result=heldLoop->runAction(shutdownAction,this,retainedHandoff);
    heldLoop->release();return result==kIOReturnSuccess;
}
IOReturn NvdOutputEngine::shutdownAction(OSObject *owner,void *surface,void *,void *,void *) {
    return ((NvdOutputEngine *)owner)->shutdownLocked((NvKmsKapiSurface *)surface)?kIOReturnSuccess:kIOReturnBusy;
}
bool NvdOutputEngine::shutdownLocked(NvKmsKapiSurface *retainedHandoff) {
    if (!lock) return releaseStorage();
    IOLockLock(lock); closing = true; bool busy = capturing || active || faulted; IOLockUnlock(lock);
    if (busy) return false;
    if (device && kms && targetSet.front != NVD_NO_TARGET) {
        NvBool pending = NV_TRUE;
        if (!kms->getFlipPendingStatus(device, head, NVKMS_KAPI_LAYER_PRIMARY_IDX, &pending) || pending) return false;
        // The handoff surface/backing stays owned by the controller until after
        // this engine and its device have been quiesced. Never reuse a DMA target.
        if (!retainedHandoff) return false;
        for (const auto &target : targets) if (retainedHandoff == target.surface) return false;
        if (!handoff) {
            if (!submitSurface(retainedHandoff)) { fault(kIOReturnIOError); return false; }
            handoff = retainedHandoff; return false;
        }
        if (handoff != retainedHandoff) return false;
        // getFlipPendingStatus above proved the accepted handoff has completed.
        IOLockLock(lock); targetSet.front = targetSet.previous = NVD_NO_TARGET; IOLockUnlock(lock);
    }
    if (wake) wake->disable(); if (timer) timer->cancelTimeout();
    if (!releaseStorage()) return false;
    note(NVD_SESSION_CLOSE);
    if (workerReference) { workerReference = false; release(); }
    return true;
}

bool NvdOutputEngine::releaseStorage() {
    for (auto &target : targets) for (auto &channel : target.copies)
        if (channel && rm.close(&channel) != NV_OK) return false;
    if (loop && wake) loop->removeEventSource(wake);
    if (loop && timer) loop->removeEventSource(timer);
    OSSafeReleaseNULL(wake); OSSafeReleaseNULL(timer); OSSafeReleaseNULL(loop);
    for (auto &target : targets) {
        if (target.surface) { kms->destroySurface(device, target.surface); target.surface = nullptr; }
        if (target.memory) { kms->freeMemory(device, target.memory); target.memory = nullptr; }
    }
    for (auto &source : sources) {
        if (source.memory) { if(source.prepared)source.memory->complete(kIODirectionInOut); source.memory->release(); source.memory = nullptr; source.prepared = false; }
        if (source.pages) { IOFree(source.pages, (size_t)source.count * sizeof(NvU64)); source.pages = nullptr; }
    }
    if (request) { IOFree(request, sizeof(*request)); request = nullptr; }
    if (reply) { IOFree(reply, sizeof(*reply)); reply = nullptr; }
    return true;
}

void NvdOutputEngine::free() {
    // An initialized engine owns a worker reference until a successful shutdown.
    // Partial setup cannot have submitted any GPU work and can be cleaned here.
    if (!workerReference) releaseStorage();
    if (lock) IOLockFree(lock);
    OSObject::free();
}
