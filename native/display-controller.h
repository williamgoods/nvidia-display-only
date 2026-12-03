/* Single external HDMI/DP framebuffer. AMD owns rendering. No video, HDR/VRR,
 * internal panel, audio, OpenGL/Vulkan/Metal device or legacy OS compatibility. */
#pragma once
#include <IOKit/graphics/IOFramebuffer.h>
#include <IOKit/IOSubMemoryDescriptor.h>
#include "output-engine.h"
#include "framebuffer-backing.h"

class IOSurface;
class NvdDiagnosticClient;
class NvdDisplayTopology;
class NvdGammaOutput;
class NvdFramebuffer : public IOFramebuffer {
    OSDeclareDefaultStructors(NvdFramebuffer)
public:
    friend class NvdDiagnosticClient;
    friend bool nvd_framebuffer_acquire(NvdFramebuffer *,NvdFramebufferBacking &);
    friend bool nvd_framebuffer_valid(NvdFramebuffer *,const NvdFramebufferBacking &);
    friend void nvd_framebuffer_release(NvdFramebuffer *,const NvdFramebufferBacking &);
    IOReturn newUserClient(task_t,void *,UInt32,IOUserClient **) override;
    bool start(IOService *) override;
    void stop(IOService *) override;
    void free() override;
    IOReturn enableController() override;
    const char *getPixelFormats() override { return IO32BitDirectPixels "\0"; }
    UInt64 getPixelFormatsForDisplayMode(IODisplayModeID, IOIndex) override { return 0; } // Obsolete API, per IOFramebuffer contract.
    IOItemCount getDisplayModeCount() override { return modeCount; }
    IOReturn getDisplayModes(IODisplayModeID *) override;
    IOReturn getInformationForDisplayMode(IODisplayModeID, IODisplayModeInformation *) override;
    IOReturn getTimingInfoForDisplayMode(IODisplayModeID, IOTimingInformation *) override;
    IOReturn getPixelInformation(IODisplayModeID, IOIndex, IOPixelAperture, IOPixelInformation *) override;
    IOReturn getCurrentDisplayMode(IODisplayModeID *, IOIndex *) override;
    IOReturn getStartupDisplayMode(IODisplayModeID *m, IOIndex *d) override { return getCurrentDisplayMode(m,d); }
    IOReturn setStartupDisplayMode(IODisplayModeID m,IOIndex d) override;
    IOReturn connectFlags(IOIndex,IODisplayModeID,IOOptionBits *) override;
    IOReturn setApertureEnable(IOPixelAperture,IOOptionBits) override;
    IOReturn setDisplayMode(IODisplayModeID, IOIndex) override;
    IODeviceMemory *getApertureRange(IOPixelAperture) override;
    IOItemCount getConnectionCount() override { return 1; }
    IOReturn getAttribute(IOSelect, uintptr_t *) override;
    IOReturn setAttribute(IOSelect,uintptr_t) override;
    IOReturn setGammaTable(UInt32, UInt32, UInt32, void *) override;
    IOReturn setGammaTable(UInt32, UInt32, UInt32, void *, bool) override;
    IOReturn getAttributeForConnection(IOIndex, IOSelect, uintptr_t *) override;
    IOReturn getDDCBlock(IOIndex, UInt32, IOSelect, IOOptionBits, UInt8 *, IOByteCount *) override;
    bool hasDDCConnect(IOIndex index) override { return !index && connected && edidBytes>=128; }
    IOReturn registerForInterruptType(IOSelect, IOFBInterruptProc, OSObject *, void *, void **) override;
    IOReturn unregisterInterrupt(void *) override;
    IOReturn setInterruptState(void *, UInt32) override;
    IOReturn callPlatformFunction(const OSSymbol *, bool, void *, void *, void *, void *) override;
    bool capture(IOSurface *,const struct NvdHostSource &,uint64_t transactionOperation=0);
    IOReturn transactionGamma(OSObject *, uint64_t dirtyBits);
    void recordPipeline(unsigned,uint64_t,uint64_t,uint64_t,uint64_t,int=0,unsigned=NVD_PIPELINE_AVAILABLE);
    void transactionArrived() { __atomic_fetch_add(&displayTransactions,1,__ATOMIC_RELAXED); }
    bool copyLinkTiming(uint32_t *,unsigned);
    NvdLogRing *journal() { return &events; }
private:
    enum { MAX_MODES = 128 };
    NvKmsKapiFunctionsTable *kms = nullptr; NvKmsKapiDevice *device = nullptr; NvdRMInterface rm = {};
    NvKmsKapiDisplay display = 0; unsigned head = 0, heads = 0, alignment = 256, modeCount = 0, current = 0;
    NvKmsKapiDisplayMode modes[MAX_MODES] = {}; unsigned nativeW = 0, nativeH = 0;
    unsigned edidBytes = 0; uint8_t edid[NVKMS_KAPI_EDID_BUFFER_SIZE] = {};
    bool connected = false, stopping = false, powered = true, quarantine = false, guardCleared = false;
    NvKmsKapiMemory *bootMemory = nullptr; NvKmsKapiSurface *bootSurface = nullptr;
    void *bootMap = nullptr; uint64_t bootPhysical = 0, bootBytes = 0;
    uint64_t bootGeneration=0;uint32_t bootLeases=0;
    uint64_t (*physicalForVA)(const void *) = nullptr;
    NvdOutputEngine *engine = nullptr; uint64_t epoch = 0;
    NvdGammaOutput *gamma = nullptr;
    uintptr_t gammaScale[3] = {0x10000, 0x10000, 0x10000};
    NvdDisplayTopology *topology=nullptr;
    uint64_t displayTransactions=0,publishedTransactions=UINT64_MAX,publishedFrames=UINT64_MAX;
    uint64_t publishedWorkerTick=0;
    NvdYieldInterface yieldApi={};
    NvdCeDiagnosticInterface ceApi={};
    NvdSlowLinkRequest pendingLinkRequest={};
    uint64_t seenSlowFrame=0,seenSlowSession=0;bool linkHasSample=false;
    uint32_t gatePath=NVD_GATE_UNKNOWN;
    uint64_t linkSampleAt=0,linkSampleTick=0;uint32_t linkResult=NVD_LINK_NO_INTERFACE,linkRaw=0;
    NvdTimingStats linkTiming={};
    uint64_t publishedLink[10]={UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,
        UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX};
    uint64_t boundarySession=0;
    NvdTimingStats sourceTiming[2]={};
    uint64_t publishedSource[2][6]={{UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX},
        {UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX}};
    // Pending VBL anchors belong to callbackLock; cumulative stats are atomic.
    uint64_t pendingVbl=0,firstVblTick=0,lastVblTick=0;
    uint64_t vblObserved=0,vblActions=0,vblSignals=0,vblBatched=0,vblSkew=0,vblUndelivered=0;
    NvdTimingStats vblTiming={};
    uint64_t publishedVbl[11]={UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,
        UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX,UINT64_MAX};
    uint32_t windowServerState=kIOWSAA_DriverOpen;
    IORecursiveLock *gate = nullptr; IOTimerEventSource *serviceTimer = nullptr;
    IOInterruptEventSource *vblDelivery = nullptr; unsigned nativeCallbacks = 0;
    NvKmsKapiRequestedModeSetConfig *request = nullptr; NvKmsKapiModeSetReplyConfig *reply = nullptr;
    struct Interrupt { IOFBInterruptProc proc; OSObject *target; void *ref; bool enabled; unsigned active; } vbl = {}, connect = {};
    IOSimpleLock *callbackLock = nullptr; IOLock *callbackControl = nullptr;
    IOLock *diagnosticControl = nullptr; NvdDiagnosticClient *diagnosticOwner = nullptr;
    NvKmsKapiVblankIntrCallback *vblank = nullptr; volatile uint32_t changed = 0;
    NvdLogRing events = {};
    struct SourceMap { unsigned id; IOMemoryDescriptor *memory; IOMemoryMap *map; } sourceMaps[4] = {};
    unsigned nextMap = 0;
    bool initialize(IOService *);
    bool chooseExternal(); bool listModes(); bool allocateBoot(); bool applyBoot(unsigned);
    bool stopEngine(); void releaseBoot(); void dropSourceMaps();
    void quarantineDevice(); bool deliver(Interrupt &,uint64_t *started=nullptr);
    void recordSource(unsigned,uint64_t,uint64_t,uint64_t,int);
    void publishBoundaries();
    void sampleDeviceLink();
    uint32_t lockGate(unsigned);
    bool tryGate(unsigned,uint32_t &);
    void unlockGate(uint32_t);
    unsigned rowBytes(unsigned index) const;
    void note(unsigned kind, int result = 0, uint64_t detail = 0);
    static void event(const NvKmsKapiEvent *);
    static void hardwareVblank(NvU64, NvU64);
    static void deliverVblank(OSObject *, IOInterruptEventSource *, int);
    static void service(OSObject *, IOTimerEventSource *);
};
