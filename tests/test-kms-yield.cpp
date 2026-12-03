#include <cassert>
#include <atomic>
#include <thread>
#include <cstdio>
#include "kms-yield.h"
static thread_local char threadKey;
static thread_local uint64_t tick=1000;
static thread_local bool backwards=false;
static thread_local unsigned sleeps=0;
uint64_t mach_absolute_time() { return tick; }
extern "C" void *current_thread() { return &threadKey; }
extern "C" void absolutetime_to_nanoseconds(uint64_t value,uint64_t *out) { *out=value*4; }
void IOSleep(unsigned ms) { assert(ms==1);++sleeps;if(backwards)--tick;else tick+=250000; }
int main() {
    NvdYieldInterface api={};assert(!nvd_kms_yield_interface(&api));
    api.version=NVD_YIELD_INTERFACE_VERSION;api.bytes=sizeof(api);assert(nvd_kms_yield_interface(&api));
    NvdYieldProbe p={},nested={},wrong={};assert(api.begin(&p));assert(!api.begin(&nested));
    nvd_kms_yield();nvd_kms_yield();assert(!api.end(&wrong));assert(api.end(&p));
    assert(p.calls==2 && p.totalNs==2000000 && !p.invalidClocks && sleeps==2);
    nvd_kms_yield();assert(p.calls==2);assert(!api.end(&p));
    assert(api.begin(&p));backwards=true;nvd_kms_yield();backwards=false;
    assert(api.end(&p) && p.calls==1 && p.invalidClocks==1 && !p.totalNs);
    std::atomic<unsigned> ready{0};std::atomic<bool> release{false};std::thread threads[16];
    NvdYieldProbe probes[16];
    for(unsigned i=0;i<16;++i)threads[i]=std::thread([&,i] {
        assert(api.begin(&probes[i]));ready.fetch_add(1);
        while(!release.load())std::this_thread::yield();
        nvd_kms_yield();assert(api.end(&probes[i]));
    });
    while(ready.load()!=16)std::this_thread::yield();
    assert(!api.begin(&p));assert(!api.end(&probes[0]));
    nvd_kms_yield();release.store(true);
    for(auto &thread:threads)thread.join();
    for(auto &probe:probes)assert(probe.calls==1 && probe.totalNs==1000000 && !probe.invalidClocks);
    assert(api.begin(&p));nvd_kms_yield();assert(api.end(&p) && p.calls==1);
    NvdYieldTotals totals={};api.totals(&totals);
    assert(totals.timing.calls==22 && totals.timing.invalidClocks==1 && totals.scopeRefusals==2);
    assert(totals.timing.totalNs==21000000 && totals.timing.maxNs==1000000);
    puts("PASS: original sleep, non-unit clock, invalid clock, nested/full scope refusal, cross-thread isolation and safe probe retirement");
}
