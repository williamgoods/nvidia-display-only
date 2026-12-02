/* Apple planar 1/3-channel integer ramps -> NVIDIA non-VSS UNORM16 OLUT.
 * No gamma-scale multiplication here: IOGraphics applies connection scales
 * before calling setGammaTable. Keep this converter usable by host tests. */
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#define NVD_GAMMA_ENTRIES 1024u
#define NVD_GAMMA_HEADER_BYTES 32u
#define NVD_GAMMA_LUT_BYTES 8448u /* (32 + 1025 * 8), aligned to 256 */
typedef struct { uint16_t channel[3][NVD_GAMMA_ENTRIES]; } NvdGammaTable;

static inline uint32_t nvd_gamma_sample(const void *data, size_t index, unsigned width) {
    const uint8_t *p = (const uint8_t *)data;
    if (width <= 8) return p[index];
    /* Apple x86_64 words may be unaligned. Do not cast to uint16_t*. */
    return (uint32_t)p[index * 2] | ((uint32_t)p[index * 2 + 1] << 8);
}
static inline bool nvd_gamma_convert(NvdGammaTable *out, unsigned channels,
    unsigned count, unsigned width, const void *data) {
    if (!out || !data || (channels != 1 && channels != 3) || count < 2 || count > 4096 || !width || width > 16) return false;
    uint32_t maximum = (1u << width) - 1u;
    /* Validate before writing even one output entry. No partially valid ramp. */
    for (size_t i = 0; i < (size_t)channels * count; ++i)
        if (nvd_gamma_sample(data, i, width) > maximum) return false;
    for (unsigned c = 0; c < 3; ++c) for (unsigned i = 0; i < NVD_GAMMA_ENTRIES; ++i) {
        unsigned denominatorIndex = NVD_GAMMA_ENTRIES - 1;
        unsigned position = i * (count - 1);
        unsigned k = position / denominatorIndex, fraction = position % denominatorIndex;
        size_t base = (size_t)(channels == 3 ? c : 0) * count;
        uint32_t a = nvd_gamma_sample(data, base + k, width);
        uint32_t b = nvd_gamma_sample(data, base + (k + 1 < count ? k + 1 : k), width);
        uint64_t weighted = (uint64_t)a * (denominatorIndex - fraction) + (uint64_t)b * fraction;
        uint64_t denominator = (uint64_t)maximum * denominatorIndex;
        out->channel[c][i] = (uint16_t)((weighted * 65535u + denominator / 2) / denominator);
    }
    return true;
}
static inline bool nvd_gamma_pack(volatile uint16_t *dst, size_t bytes, const NvdGammaTable *table) {
    if (!dst || !table || bytes < NVD_GAMMA_LUT_BYTES) return false;
    for (size_t i = 0; i < NVD_GAMMA_LUT_BYTES / 2; ++i) dst[i] = 0;
    for (unsigned i = 0; i <= NVD_GAMMA_ENTRIES; ++i) {
        size_t offset = NVD_GAMMA_HEADER_BYTES / 2 + (size_t)i * 4;
        unsigned source = i < NVD_GAMMA_ENTRIES ? i : NVD_GAMMA_ENTRIES - 1;
        for (unsigned c = 0; c < 3; ++c) dst[offset + c] = table->channel[c][source];
    }
    return true;
}

#define NVD_GAMMA_NO_SLOT 2u
typedef struct { unsigned front, pending; uint64_t completedGeneration, pendingGeneration; bool uncertain, accepted; } NvdGammaLease;
static inline void nvd_gamma_lease_init(NvdGammaLease *s) {
    *s = (NvdGammaLease){NVD_GAMMA_NO_SLOT, NVD_GAMMA_NO_SLOT, 0, 0, false, false};
}
static inline unsigned nvd_gamma_writable(const NvdGammaLease *s) {
    if (s->uncertain || s->pending != NVD_GAMMA_NO_SLOT) return NVD_GAMMA_NO_SLOT;
    return s->front == 0 ? 1u : 0u;
}
static inline bool nvd_gamma_begin(NvdGammaLease *s, unsigned slot, uint64_t generation, bool replay) {
    if (!generation || s->uncertain || s->pending != NVD_GAMMA_NO_SLOT || slot >= NVD_GAMMA_NO_SLOT) return false;
    if (replay ? (slot != s->front || generation != s->completedGeneration) : slot != nvd_gamma_writable(s)) return false;
    s->pending = slot; s->pendingGeneration = generation; s->accepted = false; return true;
}
static inline bool nvd_gamma_accepted(NvdGammaLease *s) {
    if(s->uncertain || s->accepted || s->pending>=NVD_GAMMA_NO_SLOT || !s->pendingGeneration)return false;
    s->accepted=true;return true;
}
/* The caller must have observed the fresh, coupled primary flip notifier. */
static inline bool nvd_gamma_latched(NvdGammaLease *s) {
    if (s->uncertain || !s->accepted || s->pending >= NVD_GAMMA_NO_SLOT || !s->pendingGeneration) return false;
    s->front = s->pending; s->completedGeneration = s->pendingGeneration;
    s->pending = NVD_GAMMA_NO_SLOT; s->pendingGeneration = 0; s->accepted = false; return true;
}
