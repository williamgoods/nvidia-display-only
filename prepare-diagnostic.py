"""Apply the diagnostic-only overlay to an isolated, pinned source snapshot."""
import hashlib
import pathlib
import shutil
import subprocess
import tarfile
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
BASELINE = '40336497f31bc7a1b03e3df1709747932e93b140'

def replace(path, old, new):
    data = path.read_text()
    assert data.count(old) == 1, 'unexpected source anchor: ' + str(path) + ': ' + old[:60]
    path.write_text(data.replace(old, new))

def prepare(output):
    assert subprocess.check_output(['git', '-C', str(REPO), 'rev-parse', 'HEAD'], text=True).strip() == BASELINE
    subprocess.run(['git', '-C', str(REPO), 'diff', '--exit-code', BASELINE, '--', 'kexts', 'amd-relay', 'build', 'plugin'], check=True)
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryFile() as archive:
        subprocess.run(['git', '-C', str(REPO), 'archive', BASELINE, 'kexts', 'amd-relay', 'build', 'plugin'], stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            assert all(not pathlib.PurePosixPath(x.name).is_absolute() and '..' not in pathlib.PurePosixPath(x.name).parts for x in tar)
            tar.members = []
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar: tar.extractall(output)
    accel = output / 'kexts/NVRM/accel'
    helper = output / 'amd-relay/helper'
    for name in ['display_log.h', 'diagnostic_abi.h']:
        shutil.copyfile(HERE / 'include' / name, accel / name)
    shutil.copyfile(HERE / 'kernel/diagnostic-client.h', accel / 'diagnostic-client.h')
    shutil.copyfile(HERE / 'helper/diagnostic-helper.h', helper / 'diagnostic-helper.h')
    cpp = accel / 'nvrm-accel.cpp'
    replace(cpp, '#include "nv_iop_relay_abi.h"', '#include "nv_iop_relay_abi.h"\n#include "diagnostic_abi.h"')
    old = 'static IOReturn nvRelayOpen(NVAccel *, task_t, void *, IOUserClient **);'
    replace(cpp, old, old + '\nstatic IOReturn nvDisplayDiagnosticOpen(NVAccel *, task_t, void *, IOUserClient **);\nstatic bool nvDisplayLogEnabled(void);\nstatic void nvDisplayLogLegacy(unsigned, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, unsigned, unsigned, unsigned);')
    old = 'if (type == NVRELAY_CLIENT_TYPE) return nvRelayOpen(this, owningTask, securityID, handler);'
    replace(cpp, old, old + '\n        if (type == NVD_DIAG_CLIENT) return nvDisplayDiagnosticOpen(this, owningTask, securityID, handler);')
    replace(cpp, '#include "nv_iop_relay_impl.h"', '#include "nv_iop_relay_impl.h"\n#include "diagnostic-client.h"')
    trace = accel / 'trace-kernel.h'
    replace(trace, '    if(!__atomic_load_n(&gNvTrace.enabled,__ATOMIC_RELAXED))return;\n    NVTraceRecord record={0};',
        '    bool legacy=__atomic_load_n(&gNvTrace.enabled,__ATOMIC_RELAXED);\n    bool diagnostic=nvDisplayLogEnabled();\n    if(!legacy && !diagnostic)return;\n    NVTraceRecord record={0};')
    # The same guard appears in nvTraceSlow too; only nvTraceEvent is changed.
    replace(trace, '    nvt_write(&gNvTrace,record);', '    if(legacy)nvt_write(&gNvTrace,record);\n    if(diagnostic)nvDisplayLogLegacy(kind,record.tick,session,sequence,a,b,status,slot,target);')
    pipeline = helper / 'gpu-display-pipeline.m'
    replace(pipeline, '#include "relay-runtime.h"', '#include "relay-runtime.h"\n#include "diagnostic-helper.h"')
    old = '    if(service)IOObjectRelease(service);'
    replace(pipeline, old, '    if(!kr && !nvdHelperOpen(service)) { IOServiceClose(connection); connection=IO_OBJECT_NULL; kr=kIOReturnUnsupported; }\n' + old)
    old = '    IOServiceClose(connection); /* Keeps busy leases quarantined; homes output on clean drain. */'
    replace(pipeline, old, old + '\n    if(gNvdDiagnostic)IOServiceClose(gNvdDiagnostic);')
    replace(pipeline, '@"revision":@"owned-kernel-snapshot-refresh-pacing-1"', '@"revision":@"owned-kernel-snapshot-diagnostic-1",@"displayOnlyStage":@"diagnostic_transition_existing_backend"')
    transfer = helper / 'gpu-transfer.h'
    old = '    result=a->submitBegin(&command,a->inflight,"amd-desktop-display-transfer");double submitted=nowSeconds();'
    replace(transfer, old, '    nvdHelperEvent(NVD_DMA_SUBMIT,session,sequence,bytes,0,0,0);\n' + old)
    replace(transfer, '    return result;\n}', '    nvdHelperEvent(NVD_DMA_FENCE,session,sequence,trace->durationValid ? (uint64_t)llround(trace->deviceMs*1e6) : 0,\n        (uint64_t)llround((threadCpuSeconds()-cpuStart)*1e9),result,trace->durationValid ? NVD_GPU_INTERVAL_VALID : 0);\n    return result;\n}')
    replace(output / 'amd-relay/build.sh', 'ACCEL_VERSION=3.1.906', 'ACCEL_VERSION=3.1.907')
    return output

def source_digest():
    h = hashlib.sha256()
    files = [HERE / 'prepare-diagnostic.py', *sorted((HERE / 'include').glob('*.h')),
             *sorted((HERE / 'kernel').glob('*.h')), *sorted((HERE / 'helper').glob('*.h'))]
    for path in files:
        h.update(str(path.relative_to(HERE)).encode()); h.update(b'\0'); h.update(path.read_bytes())
    return h.hexdigest()

if __name__ == '__main__':
    import sys
    prepare(pathlib.Path(sys.argv[1]).resolve())
