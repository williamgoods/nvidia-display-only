#include <cassert>
#include <cstdio>
#include <thread>
#include <vector>
#include "boot-diagnostics.h"
int main() {
    NvdBootLimit success={},failure={},changes={};unsigned a=0,b=0,c=0;
    for(unsigned i=0;i<1000000;++i) {
        a+=nvd_boot_admit(&success,1,false);
        b+=nvd_boot_admit(&failure,-1,true);
        c+=nvd_boot_admit(&changes,i&1?-2:-1,true);
    }
    assert(a==4 && b==12 && c<=20);
    NvdBootLimit concurrent={};unsigned admitted=0;
    std::vector<std::thread> threads;
    for(unsigned t=0;t<4;++t)threads.emplace_back([&] {
        for(unsigned i=0;i<10000;++i)if(nvd_boot_admit(&concurrent,-1,true))
            __atomic_fetch_add(&admitted,1,__ATOMIC_RELAXED);
    });
    for(auto &thread:threads)thread.join();
    assert(concurrent.seen==40000 && admitted==12);
    puts("PASS: boot breadcrumb success/failure sampling, result-change bound, concurrent accounting");
}
