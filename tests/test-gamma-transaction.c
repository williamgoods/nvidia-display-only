#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "gamma-transaction.h"
int main(void) {
    uint16_t out;
    assert(nvd_gamma_float16(0,&out)&&out==0);assert(nvd_gamma_float16(0x80000000,&out)&&out==0);
    assert(nvd_gamma_float16(0x3f800000,&out)&&out==65535);
    assert(nvd_gamma_float16(0x3f000000,&out)&&out==32768);
    assert(nvd_gamma_float16(0x3e800000,&out)&&out==16384);
    assert(nvd_gamma_float16(1,&out)&&out==0);
    assert(!nvd_gamma_float16(0x3f800001,&out));assert(!nvd_gamma_float16(0xbf000000,&out));
    assert(!nvd_gamma_float16(0x7f800000,&out));assert(!nvd_gamma_float16(0x7fc00000,&out));
    uint32_t wire[]={2,0,0,0x3f800000, 0,0,0,0, 0x3f800000,0x3f000000,0x3e800000,0};
    uint16_t planar[6];
    assert(nvd_gamma_transaction_planar(planar,wire,sizeof(wire),2));
    assert(planar[0]==0 && planar[1]==65535 && planar[3]==32768 && planar[5]==16384);
    assert(!nvd_gamma_transaction_planar(planar,wire,sizeof(wire)-1,2));
    assert(!nvd_gamma_transaction_planar(planar,wire,sizeof(wire),3));
    wire[2]=0x3f000000;assert(!nvd_gamma_transaction_planar(planar,wire,sizeof(wire),2));wire[2]=0;
    wire[3]=0x40000000;assert(!nvd_gamma_transaction_planar(planar,wire,sizeof(wire),2));wire[3]=0x3f800000;
    wire[9]=0x7fc00000;assert(!nvd_gamma_transaction_planar(planar,wire,sizeof(wire),2));
    /* Unaligned packed input, all entries copied before any KMS commit. */
    uint8_t unaligned[49];wire[9]=0x3f000000;memcpy(unaligned+1,wire,sizeof(wire));
    assert(nvd_gamma_transaction_planar(planar,unaligned+1,sizeof(wire),2));
    puts("PASS: bounded SDR transaction gamma, IEEE754 integer decoding, NaN/range/length rejection");
}
