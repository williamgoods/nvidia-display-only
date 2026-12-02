#include <cassert>
#include <cstdarg>
#include <cstdio>
#include <string>
#include <thread>
#include <vector>
#include "boot-diagnostics.h"
static std::vector<std::string> lines;
uint64_t mach_absolute_time() { return 123; }
void IOLog(const char *format,...) {
    char line[1024];va_list args;va_start(args,format);
    int count=vsnprintf(line,sizeof(line),format,args);va_end(args);
    assert(count>=0 && unsigned(count)<sizeof(line));lines.emplace_back(line);
}
int main() {
    uint64_t identity=0;std::vector<std::thread> threads;
    for(unsigned t=0;t<4;++t)threads.emplace_back([&] {
        uint64_t first=nvd_boot_identity(&identity);
        for(unsigned i=0;i<10000;++i)assert(first==nvd_boot_identity(&identity));
    });
    for(auto &thread:threads)thread.join();assert(identity);
    uint64_t op=nvd_boot_enter(NVD_B_CLIENT,42,7,4,88);
    nvd_boot_record(op,NVD_B_CLIENT,true,NVD_D_IOR,int32_t(0xe00002be),NVD_R_DELEGATED,42,7,4,88);
    assert(lines.size()==2 && lines[1].find("domain=ior result=0xe00002be")!=std::string::npos);
    assert(lines[1].find("object=42 related=7 a=4 b=88")!=std::string::npos);
    for(unsigned i=0;i<1000000;++i)
        nvd_boot_record(op,NVD_B_CLIENT,true,NVD_D_IOR,int32_t(0xe00002be),NVD_R_DELEGATED,42);
    assert(lines.size()==13); // One entry, twelve sampled failures.
    for(unsigned s=0;s<NVD_B_STAGE_COUNT;++s)for(unsigned r=0;r<NVD_R_REASON_COUNT;++r)
        for(unsigned d=0;d<=NVD_D_PRESENCE;++d)for(unsigned n=0;n<4;++n)
            nvd_boot_record(op,NvdBootStage(s),true,NvdBootDomain(d),0,NvdBootReason(r));
    assert(lines.size()==2049);unsigned markers=0;
    for(const auto &line:lines)if(line.find("diag-limit v=1 emitted=2048")!=std::string::npos)++markers;
    assert(markers==1);
    nvd_boot_enter(NVD_B_CLIENT);assert(lines.size()==2049);
    puts("PASS: real emitter raw IOReturns, non-address identities, concurrent identity allocation and explicit global cap");
}
