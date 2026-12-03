#include <cassert>
#include <cstdio>
#include <thread>
#include "pipeline-diagnostics.h"
int main() {
    uint32_t path=0;
    auto outer=nvd_gate_enter(&path,NVD_GATE_SERVICE);assert(!outer);
    auto inner=nvd_gate_enter(&path,NVD_GATE_CAPTURE);assert(inner==NVD_GATE_SERVICE);
    nvd_gate_leave(&path,inner);assert(path==NVD_GATE_SERVICE);
    nvd_gate_leave(&path,outer);assert(!path);
    SnapshotRing r={};snapshot_init(&r);SnapshotTicket a={},b={},c={};
    assert(snapshot_begin(&r,&a) && snapshot_publish(&r,a) && snapshot_take(&r,&a));
    assert(snapshot_begin(&r,&b) && snapshot_publish(&r,b));
    assert(snapshot_begin(&r,&c));auto before=nvd_queue_probe(r),unchanged=nvd_queue_probe(r);
    assert(before.reader==a.sequence && unchanged.dropped==before.dropped);
    assert(snapshot_publish(&r,c));uint64_t ids[SNAPSHOT_SLOTS]={};
    assert(nvd_queue_removed(before,r,ids)==1 && ids[0]==b.sequence && r.dropped==before.dropped+1);
    assert(snapshot_matches(&r,a,SNAP_READING));assert(snapshot_finish(&r,a));
    assert(snapshot_take(&r,&c) && snapshot_finish(&r,c));
    // No read can bypass a backwards or zero-origin clock.
    assert(nvd_link_sample_due(false,0,0,0,false));
    assert(!nvd_link_sample_due(true,0,0,0,true));
    assert(!nvd_link_sample_due(true,999,1000,UINT64_MAX,true));
    assert(!nvd_link_sample_due(true,1001,1000,499999999,true));
    assert(nvd_link_sample_due(true,1001,1000,500000000,true));
    assert(!nvd_link_sample_due(true,1001,1000,999999999,false));
    assert(nvd_link_sample_due(true,1001,1000,1000000000,false));
    NvdSlowLinkMailbox m={};NvdSlowLinkRequest out={};assert(!nvd_slow_link_copy(m,out));
    m.serial=1;assert(!nvd_slow_link_copy(m,out));m.serial=0;
    nvd_slow_link_publish(m,{70,10,3});assert(nvd_slow_link_copy(m,out));
    assert(out.tick==70 && out.frame==10 && out.session==3);
    bool done=false;std::thread writer([&] {
        for(uint64_t i=11;i<100000;++i)nvd_slow_link_publish(m,{i*7,i,3});
        __atomic_store_n(&done,true,__ATOMIC_RELEASE);
    });
    while(!__atomic_load_n(&done,__ATOMIC_ACQUIRE))if(nvd_slow_link_copy(m,out))
        assert(out.tick==out.frame*7 && out.session==3);
    writer.join();assert(nvd_slow_link_copy(m,out) && out.frame==99999);
    puts("PASS: observed queue IDs without ring mutation, recursive gate tags, bounded coherent mailbox and hard read rate/rollback limits");
}
