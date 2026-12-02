#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "gamma-table.h"
static NvdGammaTable table, saved;
int main(void) {
    uint8_t ramp[] = {0, 255};
    assert(nvd_gamma_convert(&table,1,2,8,ramp));
    for(unsigned i=0;i<NVD_GAMMA_ENTRIES;++i) {
        unsigned expected=(i*65535u+511u)/1023u;
        assert(table.channel[0][i]==expected);
        assert(table.channel[1][i]==expected && table.channel[2][i]==expected);
    }
    uint8_t warm[]={0,255,0,191,0,127};
    assert(nvd_gamma_convert(&table,3,2,8,warm));
    assert(table.channel[0][1023]==65535 && table.channel[1][1023]==49087 && table.channel[2][1023]==32639);
    saved=table; // Already non-unit channel scaling must not be multiplied again.
    assert(!nvd_gamma_convert(&table,0,2,8,warm));
    assert(!nvd_gamma_convert(&table,2,2,8,warm));
    assert(!nvd_gamma_convert(&table,1,1,8,warm));
    assert(!nvd_gamma_convert(&table,1,4097,8,warm));
    assert(!nvd_gamma_convert(&table,1,2,0,warm));
    assert(!nvd_gamma_convert(&table,1,2,17,warm));
    assert(!nvd_gamma_convert(&table,1,2,8,NULL));
    uint8_t invalid[]={0,128};assert(!nvd_gamma_convert(&table,1,2,7,invalid));
    assert(!memcmp(&table,&saved,sizeof(table)));
    uint8_t unaligned[]={99,0,0,255,255};
    assert(nvd_gamma_convert(&table,1,2,16,unaligned+1));assert(table.channel[0][1023]==65535);
    uint8_t descend[]={255,0};assert(nvd_gamma_convert(&table,1,2,8,descend));assert(table.channel[2][1023]==0);
    uint8_t narrow[]={0,1};assert(nvd_gamma_convert(&table,1,2,1,narrow));assert(table.channel[0][1023]==65535);
    uint16_t longRamp[3*4096];
    for(unsigned i=0;i<3*4096;++i)longRamp[i]=(uint16_t)(i%4096*16);
    assert(nvd_gamma_convert(&table,3,4096,16,longRamp));
    uint16_t packed[NVD_GAMMA_LUT_BYTES/2+2];memset(packed,0xcc,sizeof(packed));
    assert(!nvd_gamma_pack(packed,NVD_GAMMA_LUT_BYTES-1,&table));
    assert(nvd_gamma_pack(packed,NVD_GAMMA_LUT_BYTES,&table));
    for(unsigned i=0;i<16;++i)assert(!packed[i]);
    for(unsigned i=0;i<1025;++i) {
        assert(packed[16+i*4]==table.channel[0][i<1024?i:1023]);assert(!packed[16+i*4+3]);
    }
    assert(packed[NVD_GAMMA_LUT_BYTES/2]==0xcccc);
    NvdGammaLease s;nvd_gamma_lease_init(&s);
    assert(!nvd_gamma_latched(&s));assert(nvd_gamma_writable(&s)==0);
    assert(!nvd_gamma_begin(&s,0,0,false));assert(nvd_gamma_begin(&s,0,1,false));
    assert(nvd_gamma_writable(&s)==NVD_GAMMA_NO_SLOT);assert(!nvd_gamma_begin(&s,1,2,false));
    assert(!nvd_gamma_latched(&s));assert(nvd_gamma_accepted(&s));assert(!nvd_gamma_accepted(&s));
    assert(nvd_gamma_latched(&s));assert(s.front==0 && s.completedGeneration==1);
    assert(!nvd_gamma_begin(&s,0,2,false));assert(nvd_gamma_begin(&s,1,2,false));
    assert(nvd_gamma_accepted(&s));assert(nvd_gamma_latched(&s));assert(nvd_gamma_writable(&s)==0);
    assert(nvd_gamma_begin(&s,1,2,true));assert(nvd_gamma_accepted(&s));assert(nvd_gamma_latched(&s));
    assert(!nvd_gamma_begin(&s,1,3,true));assert(nvd_gamma_begin(&s,0,3,false));
    s.uncertain=true;assert(!nvd_gamma_latched(&s));assert(nvd_gamma_writable(&s)==NVD_GAMMA_NO_SLOT);
    puts("PASS: gamma planar conversion, UNORM16 layout, unaligned/bounded input and immutable LUT retirement");
}
