"""Run the actual submit/poll/cache methods; diagnostics cannot complete DMA."""
from pathlib import Path
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
text=(ROOT/'native/ce-upload.c').read_text()
state=text[text.index('enum { NVD_CE_READY'):text.index('/* Every entry')]
methods=text[text.index('int nvd_ce_upload_trace('):text.index('NV_STATUS nvd_ce_upload_close(')]
prefix=r'''
#include <cassert>
#include <cstdio>
#include <cstring>
#include "ce-diagnostics.h"
using NvU64=uint64_t;using NvU32=uint32_t;using NvBool=int;using NV_STATUS=int;
constexpr int NV_FALSE=0,NV_TRUE=1,NV_OK=0,NV_ERR_INVALID_STATE=9,NV_ERR_INVALID_ARGUMENT=10;
constexpr unsigned NV0050_CTRL_MEMSET_FLAGS_ASYNC=1;
struct OBJGPU {};struct MEMORY_DESCRIPTOR {};
struct CeUtils { uint64_t lastSubmittedPayload=100,lastCompletedPayload=90; };
typedef struct NvdCeUpload NvdCeUpload;
struct NvdRmScope {};
struct CEUTILS_MEMCOPY_PARAMS { MEMORY_DESCRIPTOR *pSrcMemDesc=nullptr,*pDstMemDesc=nullptr;
    uint64_t srcOffset=0,dstOffset=0,length=0,submittedWorkId=0;unsigned flags=0; };
static bool held=false,zeroWork=false;static unsigned copies=0,queries=0,failureAt=0;
static int enterStatus=0;static uint64_t hardware=90,now=1000;
static void portMemSet(void *p,int v,size_t n) { memset(p,v,n); }
static NV_STATUS enter(NvdRmScope *,OBJGPU *) { assert(!held);held=enterStatus==0;return enterStatus; }
static void leave(NvdRmScope *) { held=false; }
static uint64_t osGetMonotonicTimeNs() { return now; }
static int ceutilsMemcopy(CeUtils *ce,CEUTILS_MEMCOPY_PARAMS *p) {
    assert(held && p->pSrcMemDesc && p->pDstMemDesc && p->length && p->flags==NV0050_CTRL_MEMSET_FLAGS_ASYNC);
    ++copies;++ce->lastSubmittedPayload;
    if(copies==failureAt)return 17;
    p->submittedWorkId=zeroWork?0:ce->lastSubmittedPayload;return 0;
}
static uint64_t ceutilsUpdateProgress(CeUtils *ce) {
    assert(held);++queries;ce->lastCompletedPayload=hardware;return hardware;
}
'''
suffix=r'''
int main() {
    OBJGPU gpu;CeUtils ce;MEMORY_DESCRIPTOR src[2],dst;NvdCeRun runs[2]={{&src[0],0,64},{&src[1],64,64}};
    NvdCeUpload u={};u.gpu=&gpu;u.ce=&ce;u.destination=&dst;u.runs=runs;u.runCount=2;u.bytes=128;
    NvdCeTrace t={};t.version=NVD_CE_DIAGNOSTIC_VERSION;t.bytes=sizeof(t);
    assert(!nvd_ce_upload_trace(&u,&t));assert(nvd_ce_upload_submit(&u)==NV_OK);
    assert(u.state==NVD_CE_IN_FLIGHT && u.work==102 && copies==2 && queries==0);
    assert(nvd_ce_upload_trace(&u,&t));assert(t.runs==2 && t.bytesTotal==128);
    assert(t.submittedBefore==100 && t.completedBefore==90 && t.targetWork==102 && t.submittedAfter==102);
    assert((t.flags&(NVD_CE_TRACE_BASE|NVD_CE_TRACE_SUBMITTED))==(NVD_CE_TRACE_BASE|NVD_CE_TRACE_SUBMITTED));
    auto saved=t;t.version=0;assert(!nvd_ce_upload_trace(&u,&t));t=saved;
    for(unsigned i=0;i<3;++i)assert(nvd_ce_upload_trace(&u,&t));assert(!queries && copies==2);
    NvBool complete=NV_TRUE;uint64_t ns=999;
    hardware=101;now+=100;
    assert(nvd_ce_upload_poll(&u,&complete,&ns)==0 && !complete && !ns && queries==1);
    ce.lastSubmittedPayload=105;hardware=101;now+=100;
    assert(nvd_ce_upload_poll(&u,&complete,&ns)==0 && !complete && queries==2);
    assert(nvd_ce_upload_trace(&u,&t) && t.pollCount==2 && t.observedCompleted==101 && t.sharedSubmitted==105);
    assert(!(t.flags&NVD_CE_TRACE_COMPLETE));
    enterStatus=19;assert(nvd_ce_upload_poll(&u,&complete,&ns)==19 && !complete && !ns && queries==2);
    assert(u.state==NVD_CE_IN_FLIGHT);enterStatus=0;
    hardware=102;now+=100;assert(nvd_ce_upload_poll(&u,&complete,&ns)==0 && complete && ns==300 && queries==3);
    assert(u.state==NVD_CE_READY && nvd_ce_upload_trace(&u,&t) && t.pollCount==3 && (t.flags&NVD_CE_TRACE_COMPLETE));
    // Partial submission retains the original uncertain state, not a false completion.
    failureAt=copies+2;assert(nvd_ce_upload_submit(&u)==17 && u.state==NVD_CE_UNCERTAIN);
    assert(nvd_ce_upload_trace(&u,&t) && (t.flags&NVD_CE_TRACE_PARTIAL) && !(t.flags&NVD_CE_TRACE_SUBMITTED));
    assert(!t.pollCount && t.targetWork==106 && t.submittedAfter==107);
    unsigned prior=queries;assert(nvd_ce_upload_poll(&u,&complete,&ns)==NV_ERR_INVALID_STATE && !complete && queries==prior);
    // A successful API return without a real work ID is still rejected.
    u.state=NVD_CE_READY;failureAt=0;zeroWork=true;
    assert(nvd_ce_upload_readback(&u)==NV_ERR_INVALID_STATE && u.state==NVD_CE_UNCERTAIN);
    assert(nvd_ce_upload_trace(&u,&t) && !(t.flags&NVD_CE_TRACE_PARTIAL) && !t.targetWork);
    u.state=NVD_CE_READY;zeroWork=false;enterStatus=23;prior=copies;
    assert(nvd_ce_upload_submit(&u)==23 && copies==prior && u.state==NVD_CE_READY);
    assert(nvd_ce_upload_trace(&u,&t) && t.flags==NVD_CE_TRACE_PLAN);
    puts("PASS: actual CE submit/poll/cache, one original progress read, cached/fresh distinction, shared work, partial failure and no invented completion");
}
'''
with tempfile.TemporaryDirectory(prefix='nvd-ce-progress-',dir='/private/tmp') as folder:
    path=Path(folder);cpp=path/'test.cpp';cpp.write_text(prefix+state+methods+suffix)
    binary=path/'test'
    subprocess.run(['xcrun','clang++','-std=c++17','-O1','-g','-Wall','-Wextra','-Werror',
                    '-fsanitize=address,undefined','-I'+str(ROOT/'native'),cpp,'-o',binary],check=True)
    subprocess.run([binary],check=True)
