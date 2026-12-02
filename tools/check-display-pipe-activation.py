"""Read-only structural verification of the local macOS 15 pipe activation contract.

Uses a frozen native build and the already normalized IOAccelerator inspection
copy. Does not execute kernel code or claim an observed transactionEnd result.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
PIPE_TABLE = '__ZTV18IOAccelDisplayPipe'
RESOURCE_TABLE = '__ZTV16IOAccelResource2'
FRAME_INIT = '__ZN18IOAccelDisplayPipe25init_framebuffer_resourceEP16IOAccelResource2'
ACTIVE = '__ZNK18IOAccelDisplayPipe8isActiveEv'
END = '__ZN29IOAccelDisplayPipeUserClient214transactionEndEP33IOAccelDisplayPipeTransactionArgs'


def functions(text):
    result, name = {}, None
    for line in text.splitlines():
        if line.startswith('__Z') and line.endswith(':'):
            name = line[:-1]
            result[name] = []
        elif name and re.match(r'^[0-9a-f]+\s', line):
            result[name].append(line)
    return {name: '\n'.join(lines) for name, lines in result.items()}


def verify(native, bodies, slots, fixed=False):
    if fixed:
        assert 'm->initBacking(accelerator,r,framebuffer)' in native and 'return m;' in native
        assert '0x298' not in native, 'Driver must not force active'
    else:
        assert re.search(r'IOAccelMemory\s*\*initFramebufferResource\(unsigned,IOAccelResource2\s*\*\)\s*override\s*\{\s*return nullptr;\s*\}', native), 'Candidate no longer unconditionally returns NULL'
    assert slots[(PIPE_TABLE, 0x858)] == '__ZN18IOAccelDisplayPipe23initFramebufferResourceEjP16IOAccelResource2'
    assert slots[(RESOURCE_TABLE, 0x170)] == '__ZN16IOAccelResource27prepareEv'
    frame = bodies[FRAME_INIT]
    call = re.search(r'callq\s+\*0x858\(%rax\)\n[^\n]*testq\s+%rax, %rax\n[^\n]*je\s+(0x[0-9a-f]+)', frame)
    assert call, 'Missing NULL-memory refusal'
    refusal = re.search(r'^0*' + call[1][2:] + r'\s+.*$', frame, re.M)
    assert refusal and refusal.start() < call.start(), 'Refusal branch differs'
    assert 'xorl\t%r15d, %r15d' in frame[:refusal.start()]
    assert 'movl\t%r15d, %eax' in frame[refusal.start():call.start()]
    prepare = re.search(r'callq\s+\*0x170\(%rax\)\n[^\n]*testb\s+%al, %al\n[^\n]*je\s+0x[0-9a-f]+\n[^\n]*movb\s+\$0x1, 0x298\(%r14\)', frame)
    assert prepare and prepare.start() > call.end(), 'Missing real preparation before active flag'
    assert re.search(r'cmpb\s+\$0x0, 0x298\(%rdi\)\n[^\n]*setne\s+%al', bodies[ACTIVE])
    end = bodies[END]
    gate = re.search(r'callq\s+[^\n]*' + re.escape(ACTIVE) + r'[^\n]*\n[^\n]*\n[^\n]*testb\s+%al, %al\n[^\n]*je\s+(0x[0-9a-f]+)', end)
    assert gate and 'movl\t$0xe00002d8, %r13d' in end[:gate.start()], 'Missing inactive/NotReady gate'
    abort = re.search(r'^0*' + gate[1][2:] + r'\s+.*?transaction_abort', end, re.M | re.S)
    assert abort and 'transaction_endEP' not in abort[0], 'Inactive branch does not abort before core end'
    assert end.index('transaction_endEP') > end.index('transaction_abort')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('framework', type=Path)
    parser.add_argument('build', type=Path)
    parser.add_argument('--expect-fixed',action='store_true',help='Check the explicit real-memory/resource implementation, without claiming a hardware fix')
    args = parser.parse_args()
    source = args.build / 'source/native/desktop-bridge.cpp'
    pins = json.loads((args.build / 'build-state.json').read_text())
    for parent, field in ((args.build / 'source', 'sourceSha256'), (args.build, 'sha256')):
        for name, expected in pins[field].items():
            assert hashlib.sha256((parent / name).read_bytes()).hexdigest() == expected, f'Frozen input differs: {field}/{name}'
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert digest == pins['sourceSha256']['native/desktop-bridge.cpp']
    spec = importlib.util.spec_from_file_location('inspection_macho', ROOT / 'build/legacy/userland/machofn.py')
    macho = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(macho)
    image = macho.Img(args.framework)
    symbols = {}
    for line in subprocess.check_output(['xcrun', 'nm', args.framework], text=True).splitlines():
        cols = line.split()
        if len(cols) == 3 and re.fullmatch('[0-9a-f]+', cols[0]):
            symbols[int(cols[0], 16)] = cols[2]
    addresses = {name: address for address, name in symbols.items()}
    slots = {}
    for table, offset in ((PIPE_TABLE, 0x858), (RESOURCE_TABLE, 0x170)):
        raw = struct.unpack('<Q', image.rd(addresses[table] + 16 + offset, 8))[0]
        # The local System KC uses kernel-cache chained rebases (SDK fixup-chains.h):
        # target:30, cacheLevel:2. This inspection copy's symbols are normalized.
        assert (raw >> 30) & 3 == 1
        slots[(table, offset)] = symbols[raw & ((1 << 30) - 1)]
    bodies = functions(subprocess.check_output(['xcrun', 'otool', '-tvV', args.framework], text=True))
    native = source.read_text()
    verify(native, bodies, slots,args.expect_fixed)
    if args.expect_fixed:
        resource=(args.build/'source/native/host-resource.h').read_text()
        memory=(args.build/'source/native/framebuffer-memory.h').read_text()
        assert 'if(isFramebuffer())return prepareFramebuffer();' in resource
        assert 'm->matches(this)' in resource and 'ok=m->prepare()' in resource
        assert 'nvd_framebuffer_acquire(f,backing)' in memory and 'nvd_framebuffer_valid(owner,backing)' in memory
        assert '->prepare(kIODirectionInOut)' in memory and '->complete(kIODirectionInOut)' in memory
        assert 'this+0xc8' in memory and 'this+0xb8' not in memory
        for symbol in ('__ZN16IOAccelResource24freeEv','__ZN16IOAccelVidMemory4freeEv'):
            assert symbol in addresses, 'Missing actual family cleanup export'
        physical=bodies['__ZN16IOAccelVidMemory19withPhysicalAddressEP22IOGraphicsAccelerator2yy']
        assert re.search(r'movq\s+%r14, 0xc8\(%r15\)',physical)
    mutations = [
        (native.replace('m->initBacking(', 'fakeBacking(') if args.expect_fixed else native.replace('return nullptr; }', 'return (IOAccelMemory *)1; }'), bodies, slots),
        (native, dict(bodies, **{ACTIVE: bodies[ACTIVE].replace('0x298', '0x299')}), slots),
        (native, dict(bodies, **{END: bodies[END].replace('0xe00002d8', '0xe00002be')}), slots),
        (native, dict(bodies, **{FRAME_INIT: bodies[FRAME_INIT].replace('*0x170', '*0x178')}), slots),
        (native, bodies, slots | {(PIPE_TABLE, 0x858): 'wrong_slot'}),
    ]
    for candidate in mutations:
        try:
            verify(*candidate,args.expect_fixed)
        except AssertionError:
            continue
        raise AssertionError('Structural negative check unexpectedly passed')
    print(json.dumps(dict(result='static_activation_prerequisites_implemented_not_hardware_verified' if args.expect_fixed else 'confirmed_static_activation_blocker',
        frozenNativeSourceSha256=digest,
        frozenHostResourceSha256=pins['sourceSha256']['native/host-resource.h'],
        frozenSourcePinsVerified=len(pins['sourceSha256']),
        frozenBundlePinsVerified=len(pins['sha256']),
        frameworkSha256=hashlib.sha256(args.framework.read_bytes()).hexdigest(),
        negativeChecksPassed=len(mutations),
        framebufferMemoryRequired=True, framebufferPrepareRequired=True,
        activeRequiredBeforeDesktopArgumentParsing=True,
        inferredInactiveGateResult='0xe00002d8', observedTransactionEndResult=None,
        limitation='Static local-framework/source contract, not a hardware test or proof of the only failure.'), indent=2))


if __name__ == '__main__':
    main()
