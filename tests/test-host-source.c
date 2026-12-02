#include <assert.h>
#include <stdio.h>
#include "host-source-state.h"

int main(void) {
    NvdHostSource source={1,2,2560,1440,10240,14745600,9,0x42475241u};
    NvdHostSourceState state={0};int row=-1;
    assert(nvd_host_source_valid(&source));
    assert(!nvd_host_source_begin(&state,&source,0) && !state.count);
    assert(nvd_host_source_begin(&state,&source,1) && state.count==1);
    assert(nvd_host_source_begin(&state,&source,0) && state.count==2);
    NvdHostSource changed=source;changed.memory=3;
    assert(!nvd_host_source_begin(&state,&changed,1) && state.count==2);
    changed=source;changed.surface=3;assert(!nvd_host_source_begin(&state,&changed,1));
    changed=source;changed.id=10;assert(!nvd_host_source_begin(&state,&changed,1));
    changed=source;changed.pitch+=64;changed.length=changed.pitch*changed.height;
    assert(nvd_host_source_valid(&changed) && !nvd_host_source_begin(&state,&changed,1));
    assert(nvd_host_source_offset(&source,0,0,&row)==0 && row==10240);
    assert(nvd_host_source_offset(&source,1,0,&row)==UINT64_MAX && row==0);
    assert(nvd_host_source_offset(&source,0,1,&row)==UINT64_MAX && row==0);
    assert(nvd_host_source_end(&state) && state.count==1);
    assert(nvd_host_source_end(&state) && !state.count && !state.source.memory);
    assert(!nvd_host_source_end(&state));
    changed=source;changed.format=0;assert(!nvd_host_source_valid(&changed));
    changed=source;changed.width=65536;assert(!nvd_host_source_valid(&changed));
    changed=source;changed.height=65536;assert(!nvd_host_source_valid(&changed));
    changed=source;changed.pitch=10239;assert(!nvd_host_source_valid(&changed));
    changed=source;changed.pitch=UINT64_MAX;assert(!nvd_host_source_valid(&changed));
    changed=source;--changed.length;assert(!nvd_host_source_valid(&changed));
    changed=source;changed.memory=0;assert(!nvd_host_source_valid(&changed));
    state.source=source;state.count=UINT32_MAX;
    assert(!nvd_host_source_begin(&state,&source,1) && state.count==UINT32_MAX);
    puts("PASS: actual host pin required, nested source identity, balanced completion, BGRA bounds and real row pitch");
    return 0;
}
