#pragma once
#include <stdint.h>
using NvU8=uint8_t;using NvU16=uint16_t;using NvU32=uint32_t;using NvU64=uint64_t;using NvBool=bool;
using NvKmsKapiDisplay=uint32_t;
constexpr bool NV_TRUE=true,NV_FALSE=false;
constexpr unsigned NVKMS_LUT_ARRAY_SIZE=1024, NVKMS_LUT_VSS_HEADER_SIZE=32, NVKMS_LUT_CAPS_LUT_ENTRY_SIZE=8,
    NVKMS_KAPI_LAYER_PRIMARY_IDX=0,NVKMS_KAPI_LAYER_MAX=2,NVKMS_OLUT_FP_NORM_SCALE_DEFAULT=65536;
enum { NVKMS_LUT_FORMAT_UNORM16, NVKMS_LUT_FORMAT_OTHER, NvKmsSurfaceMemoryLayoutPitch,
    NVKMS_KAPI_ALLOCATION_TYPE_SCANOUT,NVKMS_KAPI_MAPPING_TYPE_KERNEL,NvKmsSurfaceMemoryFormatR16G16B16A16,
    NVKMS_COMPOSITION_BLENDING_MODE_OPAQUE };
enum { NV_KMS_FLIP_RESULT_SUCCESS, NV_KMS_FLIP_RESULT_ERROR };
struct NvKmsLUTCaps { bool supported;unsigned entryFormat,lutEntries; };
struct NvKmsKapiDevice {};
struct NvKmsKapiMemory { unsigned id;uint16_t *data; };
struct NvKmsKapiSurface { NvKmsKapiMemory *memory; };
struct NvKmsKapiDisplayMode { struct { unsigned hVisible,vVisible; } timings; };
struct NvKmsKapiAllocateMemoryParams { unsigned layout,type,size;bool useVideoMemory;NvU8 *compressible; };
struct NvKmsKapiCreateSurfaceParams { unsigned format,width,height;struct { NvKmsKapiMemory *memory;unsigned pitch; } planes[1]; };
struct NvKmsKapiHeadRequestedConfig {
    struct {
        bool bActive;unsigned numDisplays;NvKmsKapiDisplay displays[1];NvKmsKapiDisplayMode mode;unsigned colorFormat,olutFpNormScale;
        struct { bool enabled;NvKmsKapiSurface *lutSurface;unsigned offset,vssSegments,lutEntries; } olut;
    } modeSetConfig;
    struct { bool olutChanged,olutFpNormScaleChanged,modeChanged,activeChanged; } flags;
    struct { struct {
        NvKmsKapiSurface *surface;NvU16 srcWidth,dstWidth,srcHeight,dstHeight;
        struct { unsigned compMode; } compParams;bool tearing;
    } config;struct { bool surfaceChanged; } flags; } layerRequestedConfig[2];
};
struct NvKmsKapiRequestedModeSetConfig { unsigned headsMask;NvKmsKapiHeadRequestedConfig headRequestedConfig[8]; };
struct NvKmsKapiModeSetReplyConfig { unsigned flipResult; };
struct NvKmsKapiFunctionsTable {
    NvKmsKapiMemory *(*allocateMemory)(NvKmsKapiDevice *,NvKmsKapiAllocateMemoryParams *);
    bool (*mapMemory)(NvKmsKapiDevice *,NvKmsKapiMemory *,unsigned,void **);
    NvKmsKapiSurface *(*createSurface)(NvKmsKapiDevice *,NvKmsKapiCreateSurfaceParams *);
    void (*unmapMemory)(NvKmsKapiDevice *,NvKmsKapiMemory *,unsigned,void *);
    void (*freeMemory)(NvKmsKapiDevice *,NvKmsKapiMemory *);
    void (*destroySurface)(NvKmsKapiDevice *,NvKmsKapiSurface *);
    bool (*getFlipPendingStatus)(NvKmsKapiDevice *,unsigned,unsigned,NvBool *);
    bool (*applyModeSetConfig)(NvKmsKapiDevice *,NvKmsKapiRequestedModeSetConfig *,NvKmsKapiModeSetReplyConfig *,bool);
};
