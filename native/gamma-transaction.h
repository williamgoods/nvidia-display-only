/* Darwin 24 x86_64 IOAccelDisplayPipeGammaTable2 read-only SDR adapter.
 * Integer IEEE754 decoding avoids invoking the framework's SSE float getters
 * from a kernel driver. Object layout is verified locally; runtime class,
 * allocation length, header/count and [0,1] range must all agree. */
#pragma once
#include "gamma-table.h"
#define NVD_TRANSACTION_POST_GAMMA 0x80ull
#define NVD_TRANSACTION_UNSUPPORTED_GAMMA 0x420ull /* pre-gamma / post-CSC VID */
static inline uint32_t nvd_gamma_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1]<<8) | ((uint32_t)p[2]<<16) | ((uint32_t)p[3]<<24);
}
static inline bool nvd_gamma_float16(uint32_t bits, uint16_t *out) {
    if (!(bits & 0x7fffffffu)) { *out=0;return true; } // +/-0
    if ((bits & 0x80000000u) || bits>0x3f800000u) return false; // negative, >1, NaN, infinity
    unsigned exponent=(bits>>23)&255u;
    if (!exponent) { *out=0;return true; } // Subnormals round to zero at UNORM16.
    uint64_t product=(uint64_t)((bits&0x7fffffu)|0x800000u)*65535u;
    unsigned shift=150u-exponent;
    *out=shift>=64?0:(uint16_t)((product+(1ull<<(shift-1)))>>shift);
    return true;
}
static inline bool nvd_gamma_transaction_planar(uint16_t *out, const void *raw, size_t bytes, unsigned count) {
    if (!out || !raw || count<2 || count>4096 || bytes!=16u+(size_t)count*16u) return false;
    const uint8_t *p=(const uint8_t *)raw;
    if (nvd_gamma_u32(p)!=count || (nvd_gamma_u32(p+8)&0x7fffffffu) || nvd_gamma_u32(p+12)!=0x3f800000u) return false;
    for(unsigned i=0;i<count;++i) for(unsigned c=0;c<3;++c) {
        uint16_t value;
        if(!nvd_gamma_float16(nvd_gamma_u32(p+16+(size_t)i*16+c*4),&value)) return false;
        out[(size_t)c*count+i]=value;
    }
    return true;
}
