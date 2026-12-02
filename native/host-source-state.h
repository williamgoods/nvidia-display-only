#pragma once
#include <stdint.h>

typedef struct NvdHostSource {
    uintptr_t surface, memory;
    uint64_t width, height, pitch, length;
    uint32_t id, format;
} NvdHostSource;
typedef struct { NvdHostSource source; uint32_t count; } NvdHostSourceState;

static inline int nvd_host_source_valid(const NvdHostSource *s) {
    return s && s->surface && s->memory && s->id && s->format==0x42475241u &&
        s->width && s->width<=UINT16_MAX && s->height && s->height<=UINT16_MAX &&
        s->pitch>=s->width*4 && s->pitch<=INT32_MAX && s->length>=s->pitch*s->height;
}
static inline int nvd_host_source_same(const NvdHostSource *a,const NvdHostSource *b) {
    return a->surface==b->surface && a->memory==b->memory && a->id==b->id &&
        a->width==b->width && a->height==b->height && a->pitch==b->pitch &&
        a->length==b->length && a->format==b->format;
}
// The caller must really pin the memory before first admission. Nested
// prepares may only reuse the exact same source; retain alone is not a pin.
static inline int nvd_host_source_begin(NvdHostSourceState *s,const NvdHostSource *source,int pinned) {
    if(!s || !nvd_host_source_valid(source) || s->count==UINT32_MAX)return 0;
    if(s->count) { if(!nvd_host_source_same(&s->source,source))return 0; }
    else { if(!pinned)return 0;s->source=*source; }
    ++s->count;return 1;
}
static inline int nvd_host_source_end(NvdHostSourceState *s) {
    if(!s || !s->count)return 0;
    if(!--s->count)s->source=(NvdHostSource){};
    return 1;
}
static inline uint64_t nvd_host_source_offset(const NvdHostSource *s,unsigned face,unsigned level,int *row) {
    if(row)*row=0;
    if(!nvd_host_source_valid(s) || face || level)return UINT64_MAX;
    if(row)*row=(int)s->pitch;
    return 0;
}
