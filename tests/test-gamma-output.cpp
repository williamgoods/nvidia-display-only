/* Runs the production gamma-output.cpp with fault-injecting KAPI mocks. */
#include <cassert>
#include <cstdio>
#include <vector>
#include <array>
#include "gamma-output.h"
bool nvd_test_nomemory=false;uint64_t nvd_test_tick=0;
void IOSleep(unsigned ms) { nvd_test_tick+=(uint64_t)ms*1000000; }
extern "C" void absolutetime_to_nanoseconds(uint64_t t,uint64_t *ns) { *ns=t; }
static bool allocationFail=false,mapFail=false,surfaceFail=false,rawFail=false,replyFail=false,pollFail=false,stuck=false,postFail=false,postStuck=false;
static bool pending=false;static unsigned ids=0,freed=0,applies=0,queries=0,lastHead=0;
static NvKmsKapiSurface *live=nullptr,*next=nullptr,*scanout=nullptr;
static std::array<uint16_t,NVD_GAMMA_LUT_BYTES/2> liveCopy;
static std::vector<NvKmsKapiMemory *> allocations;
static NvKmsKapiMemory *allocate(NvKmsKapiDevice *,NvKmsKapiAllocateMemoryParams *p) {
    if(allocationFail)return nullptr;
    assert(p->layout==NvKmsSurfaceMemoryLayoutPitch && p->type==NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT && p->size==NVD_GAMMA_LUT_BYTES);
    auto *m=new NvKmsKapiMemory{++ids,(uint16_t *)calloc(1,p->size)};allocations.push_back(m);*p->compressible=0;return m;
}
static bool map(NvKmsKapiDevice *,NvKmsKapiMemory *m,unsigned,void **p) { if(mapFail)return false;*p=m->data;return true; }
static NvKmsKapiSurface *create(NvKmsKapiDevice *,NvKmsKapiCreateSurfaceParams *p) {
    assert(p->format==NvKmsSurfaceMemoryFormatR16G16B16A16 && p->width==1029 && p->height==1 && p->planes[0].pitch==8448);
    return surfaceFail?nullptr:new NvKmsKapiSurface{p->planes[0].memory};
}
static void unmap(NvKmsKapiDevice *,NvKmsKapiMemory *,unsigned,void *) {}
static void freeMemory(NvKmsKapiDevice *,NvKmsKapiMemory *m) { ++freed;free(m->data);m->data=nullptr; }
static void destroy(NvKmsKapiDevice *,NvKmsKapiSurface *s) { assert(s!=live && s!=next);delete s; }
static bool poll(NvKmsKapiDevice *,unsigned head,unsigned,NvBool *out) {
    ++queries;lastHead=head;
    if(live)assert(!memcmp(liveCopy.data(),live->memory->data,NVD_GAMMA_LUT_BYTES));
    if(pollFail || (postFail && pending))return false;
    if(pending && !stuck && !postStuck) { pending=false;live=next;next=nullptr;memcpy(liveCopy.data(),live->memory->data,NVD_GAMMA_LUT_BYTES); }
    *out=pending||stuck;return true;
}
static bool apply(NvKmsKapiDevice *,NvKmsKapiRequestedModeSetConfig *r,NvKmsKapiModeSetReplyConfig *reply,bool commit) {
    assert(commit && !pending && !stuck);++applies;
    unsigned head=0;while(!(r->headsMask&(1u<<head)))++head;auto &h=r->headRequestedConfig[head];
    assert(head==3 && !h.flags.modeChanged && !h.flags.activeChanged);
    assert(h.flags.olutChanged && h.flags.olutFpNormScaleChanged && h.modeSetConfig.olut.enabled);
    assert(h.modeSetConfig.olut.lutEntries==1025 && !h.modeSetConfig.olut.vssSegments);
    assert(h.layerRequestedConfig[0].flags.surfaceChanged && h.layerRequestedConfig[0].config.surface==scanout);
    assert(!h.layerRequestedConfig[0].config.tearing);
    if(live)assert(!memcmp(liveCopy.data(),live->memory->data,NVD_GAMMA_LUT_BYTES));
    next=h.modeSetConfig.olut.lutSurface;pending=true;reply->flipResult=replyFail?NV_KMS_FLIP_RESULT_ERROR:NV_KMS_FLIP_RESULT_SUCCESS;
    return !rawFail; // May execute even if API says false. Must quarantine, never reuse.
}
static NvKmsKapiFunctionsTable kms={allocate,map,create,unmap,freeMemory,destroy,poll,apply};
static NvKmsKapiDevice device;static NvKmsKapiDisplayMode mode={{2560,1440}};
static std::vector<NvdGammaOutput *> colors;
static NvdLogRing gammaJournal;
static NvdGammaOutput *fresh() {
    live=next=nullptr;pending=stuck=pollFail=postFail=postStuck=rawFail=replyFail=mapFail=surfaceFail=allocationFail=false;nvd_test_nomemory=false;
    auto *g=new NvdGammaOutput;g->configure(&kms,&device,3,{true,NVKMS_LUT_FORMAT_UNORM16,1025},&gammaJournal);colors.push_back(g);return g;
}
static void save(NvdGammaOutput *g,bool deferred=false) { uint8_t warm[]={0,255,0,191,0,127};assert(!g->save(3,2,8,warm,true,deferred)); }
int main() {
    nvd_log_init(&gammaJournal);nvd_log_enable(&gammaJournal,1);NvKmsKapiSurface boot={};scanout=&boot;
    auto *g=fresh();save(g);assert(!g->update(7,mode,scanout));assert(g->completions==1 && g->commits==1 && lastHead==3);
    assert(g->lease.front==0);auto *first=live;
    save(g);assert(!g->update(7,mode,scanout));assert(g->lease.front==1 && live!=first);
    save(g);assert(!g->update(7,mode,scanout));assert(g->lease.front==0 && live==first);
    assert(!g->releaseStorage()); // Even completed front is still in use.
    // Modeset/resume includes the exact desired table, no rewrites to live LUT.
    NvKmsKapiHeadRequestedConfig h={};assert(!g->stage(h));assert(h.modeSetConfig.olut.lutSurface==live);
    assert(g->submitted(true,0));assert(g->completed());assert(g->completions==4);
    save(g,true);assert(g->deferredRequests==1 && g->lease.completedGeneration==3 && g->desiredGeneration==4);
    h={};assert(!g->stage(h));assert(h.modeSetConfig.olut.lutSurface!=live);assert(g->submitted(true,0));assert(g->completed());
    g=fresh();save(g);allocationFail=true;unsigned before=applies;assert(g->update(7,mode,scanout)==kIOReturnNoMemory);assert(applies==before && !g->lease.uncertain);assert(g->releaseStorage());
    g=fresh();save(g);mapFail=true;before=freed;assert(g->update(7,mode,scanout)==kIOReturnNoMemory);assert(freed==before+2 && g->releaseStorage());
    g=fresh();save(g);surfaceFail=true;before=freed;assert(g->update(7,mode,scanout)==kIOReturnNoMemory);assert(freed==before+2 && g->releaseStorage());
    g=fresh();save(g);rawFail=true;assert(g->update(7,mode,scanout)==kIOReturnIOError);assert(g->lease.uncertain && !g->releaseStorage());
    assert(g->lease.completedGeneration==0 && !g->completions && !g->commits);
    g=fresh();save(g);replyFail=true;assert(g->update(7,mode,scanout)==kIOReturnIOError);assert(g->lease.uncertain && !g->releaseStorage());
    g=fresh();save(g);postFail=true;assert(g->update(7,mode,scanout)==kIOReturnIOError);assert(g->commits==1 && !g->completions && g->lease.uncertain);
    g=fresh();save(g);postStuck=true;assert(g->update(7,mode,scanout)==kIOReturnTimeout);assert(g->commits==1 && !g->completions && g->lease.uncertain && !g->releaseStorage());
    g=fresh();save(g);stuck=true;before=applies;assert(g->update(7,mode,scanout)==kIOReturnTimeout);assert(applies==before && g->lease.uncertain);
    g=fresh();save(g);pollFail=true;assert(g->update(7,mode,scanout)==kIOReturnIOError);assert(g->lease.uncertain);
    g=fresh();nvd_test_nomemory=true;uint8_t data[]={0,255};assert(g->save(1,2,8,data,true,false)==kIOReturnNoMemory);assert(!g->desiredGeneration);nvd_test_nomemory=false;
    g=fresh();g->supported=false;assert(g->save(1,2,8,data,true,false)==kIOReturnUnsupported);assert(!g->desiredGeneration);
    // Raw bool and flip enum survive in journal; normalized IOReturn is separate.
    NvdLogBatch batch={};uint64_t cursor=0;bool found=false;
    do {
        assert(nvd_log_read(&gammaJournal,cursor,&batch));cursor=batch.next_cursor;
        for(unsigned i=0;i<batch.count;++i)if(batch.records[i].kind==NVD_GAMMA_SUBMIT && batch.records[i].result==(int32_t)kIOReturnIOError) {
            if(batch.records[i].value0==0 && batch.records[i].value1==0)found=true;
        }
    }while(batch.count);
    assert(found && queries>10);
    // Tests explicitly reap mocks after the hardware/device simulation has ended.
    live=next=nullptr;
    // Production intentionally retains active/uncertain resources. Avoid LSAN
    // confusing that policy with a leak in this stand-alone hardware simulation.
    for(auto *color:colors) { color->lease.uncertain=false;color->lease.front=color->lease.pending=NVD_GAMMA_NO_SLOT;assert(color->releaseStorage());delete color; }
    for(auto *m:allocations) { assert(!m->data);delete m; }
    puts("PASS: production OLUT KAPI, immutable front, fresh notifier, replay/defer, raw failures and resource quarantine");
}
