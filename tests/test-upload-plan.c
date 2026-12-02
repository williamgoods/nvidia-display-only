#include "upload-plan.h"
#include <assert.h>
#include <stdio.h>
int main(void) {
    uint64_t pages[]={0x1000,0x2000,0x3000,0x9000,0xa000,0x7000};NvdPageRun run;
    assert(nvd_pages_valid(pages,6,5*4096+7));
    assert(nvd_page_run(pages,6,5*4096+7,0,&run) && run.address==0x1000 && run.count==3 && run.offset==0 && run.bytes==12288);
    assert(nvd_page_run(pages,6,5*4096+7,3,&run) && run.count==2 && run.offset==12288 && run.bytes==8192);
    assert(nvd_page_run(pages,6,5*4096+7,5,&run) && run.count==1 && run.bytes==7 && run.offset==20480);
    assert(!nvd_page_run(pages,6,5*4096+7,6,&run));
    assert(!nvd_pages_valid(pages,5,5*4096+7));
    assert(!nvd_pages_valid(pages,6,UINT64_MAX));
    pages[1]=0x2001;assert(!nvd_pages_valid(pages,6,6*4096));
    pages[1]=0;assert(!nvd_pages_valid(pages,6,6*4096));
    pages[1]=1ull<<52;assert(!nvd_pages_valid(pages,6,6*4096));
    puts("PASS native DMA run coalescing, offsets, partial final page and physical/length bounds");
}
