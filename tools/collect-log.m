/* Background collector for the diagnostic transition, not a transfer executor. */
#import <Foundation/Foundation.h>
#import <CommonCrypto/CommonDigest.h>
#include <IOKit/IOKitLib.h>
#include <mach/mach_time.h>
#include <mach/mach_host.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/select.h>
#include <fcntl.h>
#include <signal.h>
#include <unistd.h>
#include <errno.h>
#include <limits.h>
#include <math.h>
#include "diagnostic_abi.h"
#ifndef NVD_NATIVE_ONLY
#define NVD_NATIVE_ONLY 0
#endif

static volatile sig_atomic_t stopped;
static FILE *journal;
static NvdLogFileHeader header;
static char directory[PATH_MAX];
static uint64_t totalRecords, totalSkipped, lastLost, discardedJournal;
static uint64_t fileCounts[4];
static unsigned part;
static FILE *cpuJournal;
static mach_port_t hostPort;
static host_cpu_load_info_data_t previousCpu;
static uint64_t previousCpuTick;
static BOOL haveCpu;
static void sampleCpu(void) {
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    uint64_t tick = mach_absolute_time();
    if (previousCpuTick && (tick - previousCpuTick) * tb.numer / tb.denom < 250000000ull) return;
    host_cpu_load_info_data_t current; mach_msg_type_number_t count = HOST_CPU_LOAD_INFO_COUNT;
    if (host_statistics(hostPort, HOST_CPU_LOAD_INFO, (host_info_t)&current, &count) || count != HOST_CPU_LOAD_INFO_COUNT) return;
    if (haveCpu) {
        uint64_t total = 0, idle = 0;
        for (unsigned i = 0; i < CPU_STATE_MAX; ++i) {
            uint32_t delta = current.cpu_ticks[i] - previousCpu.cpu_ticks[i];
            total += delta; if (i == CPU_STATE_IDLE) idle = delta;
        }
        char percentage[32] = "null";
        if (total) snprintf(percentage, sizeof(percentage), "%.3f", 100.0 * (total - idle) / total);
        fprintf(cpuJournal, "{\"tick\":\"%llu\",\"from_tick\":\"%llu\",\"delta_ticks\":%llu,\"valid\":%s,\"busy_percent_all_cores\":%s}\n",
            (unsigned long long)tick, (unsigned long long)previousCpuTick,
            (unsigned long long)total, total ? "true" : "false", percentage);
    }
    previousCpu = current; previousCpuTick = tick; haveCpu = YES;
}
static void signalStop(int sig) { (void)sig; stopped = 1; }
static BOOL finishPart(void) {
    if (!journal) return YES;
    header.lost = lastLost; header.overwritten = totalSkipped + discardedJournal;
    BOOL ok = !fseek(journal, 0, SEEK_SET) && fwrite(&header, sizeof(header), 1, journal) == 1;
    if (fflush(journal) || fsync(fileno(journal))) ok = NO;
    if (fclose(journal)) ok = NO;
    journal = NULL; fileCounts[part % 4] = header.record_count; return ok;
}
static BOOL startPart(void) {
    char path[PATH_MAX];
    if (snprintf(path, sizeof(path), "%s/trace-%u.bin", directory, part % 4) >= (int)sizeof(path)) return NO;
    discardedJournal += fileCounts[part % 4];
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0600);
    if (fd < 0) return NO;
    journal = fdopen(fd, "wb"); if (!journal) { close(fd); return NO; }
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    memset(&header, 0, sizeof(header)); memcpy(header.magic, "NVDOLOG1", 8);
    header.version = NVD_LOG_VERSION; header.record_bytes = sizeof(NvdLogRecord);
    header.timebase_numer = tb.numer; header.timebase_denom = tb.denom;
    return fwrite(&header, sizeof(header), 1, journal) == 1;
}
static BOOL appendBatch(const NvdLogBatch *batch) {
    lastLost = batch->lost; totalSkipped += batch->skipped;
    if (!journal && !startPart()) return NO;
    if (sizeof(header) + (header.record_count + batch->count) * sizeof(NvdLogRecord) > (16ull << 20)) {
        if (!finishPart()) return NO;
        ++part; if (!startPart()) return NO;
    }
    if (fwrite(batch->records, sizeof(NvdLogRecord), batch->count, journal) != batch->count) return NO;
    header.record_count += batch->count; totalRecords += batch->count; return YES;
}
static IOReturn control(io_connect_t connection, uint64_t command, uint64_t value) {
    uint64_t args[] = {command, value};
    return IOConnectCallScalarMethod(connection, NVD_DIAG_CONTROL, args, 2, NULL, NULL);
}
static IOReturn retryControl(io_connect_t connection, uint64_t command, uint64_t value) {
    IOReturn result;
    for (unsigned i = 0; i < 100; ++i) {
        result = control(connection, command, value);
        if (result != kIOReturnBusy) return result;
        usleep(1000);
    }
    return result;
}
static NSString *sha(NSString *path) {
    NSData *data = [NSData dataWithContentsOfFile:path];
    if (!data || data.length > UINT32_MAX) return @"unavailable";
    unsigned char digest[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
    char hex[65]; for (unsigned i = 0; i < sizeof(digest); ++i) snprintf(hex + 2 * i, 3, "%02x", digest[i]);
    return [NSString stringWithUTF8String:hex];
}
static NSDictionary *counters(void) {
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    if(NVD_NATIVE_ONLY)return result; // Legacy relay sysctls do not describe this driver.
    const char *names[] = {"nvaccel_iop_ok", "nvaccel_pipe_snapshots", "nvaccel_pipe_outputs", "nvaccel_relay_flips",
        "nvaccel_pipe_snapshot_ns", "nvaccel_pipe_coalesced", "nvaccel_pipe_rejected", "nvaccel_relay_failures",
        "nvaccel_relay_timeouts", "nvrmfb_flip_latch_timeouts", "nvrmfb_flip_to_panel_ns", "nvrmfb_flip_to_panel_n"};
    for (unsigned i = 0; i < sizeof(names) / sizeof(names[0]); ++i) {
        char key[128]; snprintf(key, sizeof(key), "debug.%s", names[i]); int64_t value = 0; size_t size = sizeof(value);
        if (!sysctlbyname(key, &value, &size, NULL, 0)) result[[NSString stringWithUTF8String:names[i]]] = @(value);
    }
    return result;
}
static NSArray *displayTiming(void) {
    NSMutableArray *timings = [NSMutableArray array]; io_iterator_t iterator = IO_OBJECT_NULL;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching(NVD_NATIVE_ONLY ? "NvdFramebuffer" : "NVRMNVDAFramebuffer"), &iterator)) return timings;
    io_service_t fb;
    while ((fb = IOIteratorNext(iterator))) {
        NSMutableDictionary *row = [NSMutableDictionary dictionary];
        NSArray *keys=NVD_NATIVE_ONLY ? @[@"NVDJointPair",@"NVDTiming",@"NVDTransactions",@"NVDAcceptedFrames",
            @"NVDWorkerPolicyResult",@"NVDWorkerPeriodNs",@"NVDWorkerBudgetNs",@"NVDWorkerTimerWorkLoop",
            @"NVDPollArms",@"NVDPollCallbacks",@"NVDPollCancelled",@"NVDPollLateCallbacks",@"NVDPollMaxLatenessNs",@"NVDReadyKicks"] :
            @[@"NVRMFlipWaitUs", @"NVRMTiming", @"NVRMModeSwitches", @"NVRMRotation"];
        if(NVD_NATIVE_ONLY)for(NSString *prefix in @[@"NVDRmSubmit",@"NVDRmPoll",@"NVDFlipQuery",@"NVDFlipApply"])
            for(NSString *suffix in @[@"Calls",@"TotalNs",@"MaxNs",@"SlowCalls",@"Failures",@"InvalidClocks"])
                keys=[keys arrayByAddingObject:[prefix stringByAppendingString:suffix]];
        if(NVD_NATIVE_ONLY) {
            keys=[keys arrayByAddingObjectsFromArray:@[@"NVDBoundaryEpoch",@"NVDKmsYieldCalls",@"NVDKmsYieldTotalNs",
                @"NVDKmsYieldMaxNs",@"NVDKmsYieldSlowCalls",@"NVDKmsYieldInvalidClocks",@"NVDKmsYieldScopeRefusals",
                @"NVDVblObserved",@"NVDVblActions",@"NVDVblSignals",@"NVDVblBatchedActions",@"NVDVblCountSkew",
                @"NVDVblUndelivered",@"NVDVblTimedDeliveries",@"NVDVblTotalDelayNs",@"NVDVblMaxDelayNs",
                @"NVDVblLateDeliveries",@"NVDVblInvalidClocks"]];
            keys=[keys arrayByAddingObjectsFromArray:@[@"NVDCeTraceAvailable",@"NVDCeTraceFailures",@"NVDLinkReadCalls",
                @"NVDLinkReadTotalNs",@"NVDLinkReadMaxNs",@"NVDLinkReadSlowCalls",@"NVDLinkReadFailures",
                @"NVDLinkReadInvalidClocks",@"NVDLinkLastResult",@"NVDLinkStatusRaw",@"NVDLinkAvailable",@"NVDLinkSampleTick"]];
            for(NSString *prefix in @[@"NVDSourceLock",@"NVDSourceCapture"])
                for(NSString *suffix in @[@"Calls",@"TotalNs",@"MaxNs",@"SlowCalls",@"Failures",@"InvalidClocks"])
                    keys=[keys arrayByAddingObject:[prefix stringByAppendingString:suffix]];
        }
        for (NSString *key in keys) {
            id value = CFBridgingRelease(IORegistryEntryCreateCFProperty(fb, (__bridge CFStringRef)key, kCFAllocatorDefault, 0));
            if (value && [NSJSONSerialization isValidJSONObject:@[value]]) row[key] = value;
        }
        [timings addObject:row]; IOObjectRelease(fb);
    }
    IOObjectRelease(iterator); return timings;
}
static BOOL trustedParents(const char *path) {
    char copy[PATH_MAX]; if (strlcpy(copy, path, sizeof(copy)) >= sizeof(copy) || copy[0] != '/') return NO;
    char *last = strrchr(copy, '/'); if (!last || last == copy) return NO; *last = 0;
    for (char *p = copy + 1;; ++p) {
        if (*p && *p != '/') continue;
        char saved = *p; *p = 0; struct stat st;
        BOOL ok = !lstat(copy, &st) && S_ISDIR(st.st_mode) && !S_ISLNK(st.st_mode) && st.st_uid == 0 && !(st.st_mode & 0022);
        *p = saved; if (!ok) return NO; if (!saved) break;
    }
    return YES;
}
static NSArray *amdSourceState(void) {
    NSMutableArray *rows=[NSMutableArray array];io_iterator_t iterator=IO_OBJECT_NULL;
    if(IOServiceGetMatchingServices(kIOMainPortDefault,IOServiceMatching("IOPCIDevice"),&iterator))return rows;
    NSArray *keys=@[@"NRedJointPair",@"NRedJointBuildRevision",@"NRedDisplayFixEnabled",@"NRedDisplayFixVersion",
        @"NRedSrdSharedEnabled",@"NRedSrdSharedDynamicApplied",@"NRedSrdSharedWindowServerApplied",
        @"NRedMetalTopologyEnabled",@"NRedMetalTopologyApplied",@"NRedKernelFlipWaitCount",@"NRedKernelFlipWaitMax",@"NRedKernelFlipWaitTotal"];
    io_service_t service;
    while((service=IOIteratorNext(iterator))) {
        NSMutableDictionary *row=[NSMutableDictionary dictionary];
        for(NSString *key in keys) {
            CFTypeRef value=IORegistryEntryCreateCFProperty(service,(__bridge CFStringRef)key,kCFAllocatorDefault,0);
            if(value) {
                if(CFGetTypeID(value)==CFStringGetTypeID() || CFGetTypeID(value)==CFNumberGetTypeID())row[key]=(__bridge id)value;
                CFRelease(value);
            }
        }
        if(row.count) { row[@"observedTick"]=[NSString stringWithFormat:@"%llu",(unsigned long long)mach_absolute_time()];[rows addObject:row]; }
        IOObjectRelease(service);
    }
    IOObjectRelease(iterator);return rows;
}
int main(int argc, char **argv) { @autoreleasepool {
    if (geteuid() || argc != 3) { fprintf(stderr, "usage: sudo collect-log <5..120 seconds> <new root-owned log directory>\n"); return 2; }
    char *end = NULL; double seconds = strtod(argv[1], &end);
    if (!end || *end || !isfinite(seconds) || seconds < 5 || seconds > 120 ||
        strlcpy(directory, argv[2], sizeof(directory)) >= sizeof(directory) || !trustedParents(directory) || mkdir(directory, 0700)) return 2;
    signal(SIGTERM, signalStop); signal(SIGINT, signalStop);
    io_service_t service = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching(NVD_NATIVE_ONLY ? "NvdFramebuffer" : "NVAccel"));
    io_connect_t connection = IO_OBJECT_NULL;
    IOReturn result = service ? IOServiceOpen(service, mach_task_self(), NVD_DIAG_CLIENT, &connection) : kIOReturnNotFound;
    if (service) IOObjectRelease(service);
    if (result) { fprintf(stderr, "Diagnostic driver is not loaded: 0x%x\n", result); return 3; }
    uint64_t state[2] = {0}; uint32_t count = 2;
    result = IOConnectCallScalarMethod(connection, NVD_DIAG_STATUS, NULL, 0, state, &count);
    if (result || count != 2 || state[0] != NVD_DIAG_ABI) { IOServiceClose(connection); return 3; }
    NSString *folder = [NSString stringWithUTF8String:directory];
    NSMutableDictionary *metadata = [@{@"variant":@"diagnostic_transition_existing_backend", @"nativeCEBackend":@NO,
        @"started":[[NSISO8601DateFormatter new] stringFromDate:NSDate.date],
        @"os":NSProcessInfo.processInfo.operatingSystemVersionString, @"before":counters(), @"displayTiming":displayTiming(),
        @"kernelSha256":sha(@"/Library/Extensions/NVAccel.kext/Contents/MacOS/NVAccel"),
        @"helperSha256":sha(@"/Library/NullMoth/amd-relay/nvmtltest"),
        @"limitations":@[@"Snapshot wall time includes descheduling; kernel thread CPU time is unavailable.",
            @"DMA markers bound host submit/completion observation, not pure GPU execution.",
            @"GPU duration is available only with NVD_GPU_INTERVAL_VALID; value0 on dma_fence is device interval ns, value1 is host thread CPU ns.",
            @"flip_submit marks accepted submission return, not physical scanout; per-frame scanout events are not integrated.",
            @"The helper refreshes logging state every 250 ms; initial DMA spans can be missing."]} mutableCopy];
    if(NVD_NATIVE_ONLY) {
        metadata[@"amdSourceState"]=amdSourceState();
        metadata[@"pipelineDiagnostics"]=@{@"revision":@1,@"linkNormalMinIntervalNs":@1000000000,
            @"linkRequestedMinIntervalNs":@500000000,@"slowCeThresholdNs":@7000000};
        metadata[@"variant"]=@"native_display_only";metadata[@"nativeCEBackend"]=@YES;
        metadata[@"kernelSha256"]=sha(@"/Library/Extensions/NVDisplayOnly.kext/Contents/MacOS/NVDisplayOnly");
        metadata[@"coreSha256"]=sha(@"/Library/Extensions/NVDCore.kext/Contents/MacOS/NVDCore");
        [metadata removeObjectForKey:@"helperSha256"];
        metadata[@"limitations"]=@[@"Snapshot wall time includes descheduling; kernel thread CPU time is unavailable.",
            @"Native CE fence value0 is host elapsed time; value1 is unavailable with NVD_HOST_CPU_UNAVAILABLE. No GPU device interval is measured.",
            @"flip_submit marks accepted submission return, not physical scanout. No input-to-display measurement.",
            @"Native backend has no transfer helper or legacy relay sysctls. Mode timing is recorded at capture start.",
            @"Worker callback logs sample 1/32 ordinary waits plus >=250us lateness; logged percentiles are biased. Counter snapshots update about once per second and require the same engine epoch.",
            @"API call timing includes descheduling and internal locks, not isolated lock wait or GPU time. Repeated query logs sample 1/32 ordinary calls plus terminal/slow/failure observations; per-frame summaries are attempted for every selected frame. Call counters include control/handoff work.",
            @"Yield scopes cover synchronous engine flips only; unavailable/missing is not zero. Source operation IDs link explicitly to desktop frames and use NVDBoundaryEpoch. Source lock time is CPU access synchronization, not AMD GPU execution time.",
            @"VBL action logs sample 1/32 ordinary deliveries plus late/batched/skew/unavailable cases. Callback-to-family delay is a host observation, not physical scanout. Batching/count skew is not a dropped-VBL count. Yield totals have core lifetime; source/VBL totals have framebuffer lifetime. Counter snapshots are not atomic transactions.",
            @"CE work/progress diagnostics copy cached results from original submissions/polls, without a second hardware completion read. Pre-submit completion is cached. Progress samples include first/terminal/change and 1/32 ordinary polls; payload gaps are not GPU time.",
            @"Transaction timing starts at performTransaction, after unmeasured producer preparation. Queue reader tags are observations, not isolated scheduler waits. Capture gate tags may change after a failed try-lock. Missing records do not imply zero.",
            @"PCIe Link Status is read outside the capture gate: normal reads >=1s apart; logging-enabled >=7ms CE observations may request an extra read, with every read >=500ms apart. Request age is logged; the bounded mailbox keeps latest and may miss short episodes. It is not a GPU clock or memory/PCIe throughput measurement. Unavailable/read failure does not stop display output."];
    }
    [[NSJSONSerialization dataWithJSONObject:metadata options:NSJSONWritingPrettyPrinted error:NULL]
        writeToFile:[folder stringByAppendingPathComponent:@"metadata.json"] atomically:YES];
    NSDictionary *before = metadata[@"before"];
    char cpuPath[PATH_MAX];
    if (snprintf(cpuPath, sizeof(cpuPath), "%s/cpu.jsonl", directory) >= (int)sizeof(cpuPath)) { IOServiceClose(connection); return 4; }
    int cpuFd = open(cpuPath, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
    cpuJournal = cpuFd < 0 ? NULL : fdopen(cpuFd, "w");
    if (!cpuJournal) { if(cpuFd >= 0)close(cpuFd); IOServiceClose(connection); return 4; }
    hostPort = mach_host_self(); sampleCpu();
    result = retryControl(connection, NVD_DIAG_BEGIN, 0);
    BOOL begun = result == KERN_SUCCESS, clean = begun;
    uint64_t cursor = 0, lastID = 0, markers = 0;
    double start = NSProcessInfo.processInfo.systemUptime;
    fprintf(stderr, "Recording %.0f seconds. Reproduce the original browser workload; Return optionally marks a perceived stutter.\n", seconds);
    while (begun) {
        sampleCpu();
        BOOL ending = stopped || NSProcessInfo.processInfo.systemUptime - start >= seconds;
        if (ending && retryControl(connection, NVD_DIAG_ENABLE, 0)) { clean = NO; break; }
        NvdLogBatch batch; size_t bytes = sizeof(batch);
        result = IOConnectCallMethod(connection, NVD_DIAG_READ, &cursor, 1, NULL, 0, NULL, NULL, &batch, &bytes);
        if (result == kIOReturnBusy) { usleep(1000); continue; }
        if (result || bytes != sizeof(batch) || batch.version != NVD_LOG_VERSION || batch.count > NVD_LOG_BATCH ||
            batch.next_cursor < cursor || batch.next_cursor > batch.next) { clean = NO; break; }
        if (!cursor && batch.oldest > 1) totalSkipped += batch.oldest - 1;
        for (uint64_t i = 0; i < batch.count; ++i) {
            if (batch.records[i].id <= lastID) clean = NO;
            lastID = batch.records[i].id;
        }
        if (!clean || !appendBatch(&batch)) { clean = NO; break; }
        cursor = batch.next_cursor;
        if (ending && cursor == batch.next) break;
        if (cursor == batch.next) {
            fd_set fds; FD_ZERO(&fds); FD_SET(STDIN_FILENO, &fds); struct timeval zero = {0};
            if (isatty(STDIN_FILENO) && select(STDIN_FILENO + 1, &fds, NULL, NULL, &zero) > 0) {
                char buffer[128]; ssize_t n = read(STDIN_FILENO, buffer, sizeof(buffer));
                for (ssize_t i = 0; i < n; ++i) if (buffer[i] == '\n') (void)retryControl(connection, NVD_DIAG_MARK, ++markers);
            }
            usleep(100000);
        }
    }
    if (begun && retryControl(connection, NVD_DIAG_END, 0)) clean = NO;
    IOServiceClose(connection);
    if (!finishPart()) clean = NO;
    if (fclose(cpuJournal)) clean = NO;
    mach_port_deallocate(mach_task_self(), hostPort);
    metadata[@"after"] = counters(); metadata[@"before"] = before; metadata[@"complete"] = @(clean);
    if(NVD_NATIVE_ONLY) { metadata[@"displayTimingAfter"] = displayTiming();metadata[@"amdSourceStateAfter"]=amdSourceState(); }
    metadata[@"records"] = @(totalRecords); metadata[@"lost"] = @(lastLost);
    metadata[@"overwritten"] = @(totalSkipped + discardedJournal); metadata[@"manualMarkers"] = @(markers);
    metadata[@"seconds"] = @(NSProcessInfo.processInfo.systemUptime - start);
    [[NSJSONSerialization dataWithJSONObject:metadata options:NSJSONWritingPrettyPrinted error:NULL]
        writeToFile:[folder stringByAppendingPathComponent:@"metadata.json"] atomically:YES];
    printf("%s\n", directory);
    return clean ? 0 : 4;
} }
