/* Physical run planning only. Pages must belong to the caller's prepared kernel
 * buffers; this validation is NOT authority to access arbitrary physical memory. */
#ifndef NVD_UPLOAD_PLAN_H
#define NVD_UPLOAD_PLAN_H
#include <stdint.h>
#define NVD_PAGE_BYTES 4096ull
#define NVD_UPLOAD_MAX_BYTES (64ull * 1024 * 1024)
typedef struct { uint64_t address, offset, bytes; uint32_t first, count; } NvdPageRun;
static inline int nvd_pages_valid(const uint64_t *pages, uint32_t count, uint64_t bytes) {
    if(!pages || !count || !bytes || bytes>NVD_UPLOAD_MAX_BYTES || count!=(bytes+4095)/4096)return 0;
    for(uint32_t i=0;i<count;++i)if(!pages[i] || (pages[i]&4095) || pages[i]>(1ull<<52)-4096)return 0;
    return 1;
}
static inline int nvd_page_run(const uint64_t *pages,uint32_t count,uint64_t bytes,uint32_t first,NvdPageRun *out) {
    if(!pages || !out || first>=count || (uint64_t)first*4096>=bytes)return 0;
    uint32_t n=1;
    while(first+n<count && pages[first+n]==pages[first]+(uint64_t)n*4096)++n;
    out->first=first;out->count=n;out->address=pages[first];out->offset=(uint64_t)first*4096;
    out->bytes=(uint64_t)n*4096;if(out->bytes>bytes-out->offset)out->bytes=bytes-out->offset;
    return 1;
}
#endif
