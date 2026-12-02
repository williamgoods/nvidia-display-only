"""Decode output-only log snapshots; does not connect to an installed driver."""
import argparse
import json
import pathlib
import struct
import sys

HEADER = struct.Struct('<8sIIIIQQQ')
RECORD = struct.Struct('<QQQQQQIIiI')
NAMES = ['session_open', 'gpu_init_begin', 'gpu_init_end', 'display_found', 'mode_begin', 'mode_end',
         'present', 'source_ready_begin', 'source_ready_end', 'snapshot_begin', 'snapshot_end', 'publish',
         'worker_wake', 'dma_submit', 'dma_fence', 'flip_submit', 'scanout_latched', 'coalesced',
         'rejected', 'timeout', 'recovery_begin', 'recovery_end', 'sleep', 'wake', 'session_close', 'trigger','windowserver_state',
         'gamma_caps', 'gamma_request', 'gamma_saved', 'gamma_submit', 'gamma_latched', 'gamma_failed', 'gamma_scale', 'gamma_transaction', 'gamma_result']

def inspect(path):
    data = path.read_bytes()
    if len(data) < HEADER.size: raise ValueError('truncated log header')
    fields = HEADER.unpack(data[:HEADER.size])
    magic, version, size, numer, denom, count, lost, overwritten = fields
    if magic != b'NVDOLOG1' or version != 1 or size != RECORD.size or not numer or not denom:
        raise ValueError('unsupported log format or invalid clock')
    if len(data) != HEADER.size + count * RECORD.size:
        raise ValueError('record count does not match file length; capture may not have closed cleanly')
    first = RECORD.unpack_from(data, HEADER.size)[0] if count else 0
    return fields, first


def decode(path, output, emit_metadata=True, previous=0):
    with path.open('rb') as stream:
        header = stream.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError('truncated log header')
        magic, version, size, numer, denom, count, lost, overwritten = HEADER.unpack(header)
        if magic != b'NVDOLOG1' or version != 1 or size != RECORD.size or not numer or not denom:
            raise ValueError('unsupported log format or invalid clock')
        if path.stat().st_size != HEADER.size + count * RECORD.size:
            raise ValueError('record count does not match file length')
        if emit_metadata:
            output.write(json.dumps(dict(type='metadata', version=version, clock='mach_absolute_time',
                timebase_numer=numer, timebase_denom=denom, lost=lost, overwritten=overwritten)) + '\n')
        for _ in range(count):
            ident, tick, session, frame, value0, value1, kind, head, result, flags = RECORD.unpack(stream.read(RECORD.size))
            if ident <= previous or not 1 <= kind <= len(NAMES):
                raise ValueError('invalid event ordering or kind')
            previous = ident
            # IDs remain decimal strings so JavaScript viewers cannot round them.
            row = dict(type='event', id=str(ident), tick=str(tick), session=str(session),
                frame=str(frame), event=NAMES[kind - 1], head=head, result=result, flags=flags,
                value0=str(value0), value1=str(value1))
            if row['event'].startswith('gamma_'):
                row['gamma_generation'] = str(frame)  # Independent of desktop frame/session epochs.
            if row['event'] == 'gamma_request':
                row.update(channels=value0 & 0xffffffff, width=value0 >> 32, entries=value1, sync_requested=bool(flags & 1))
            if row['event'] == 'gamma_saved': row['deferred'] = bool(flags & 2)
            if row['event'] == 'gamma_submit':
                row.update(raw_apply_ok=bool(value0), raw_flip_result=value1 if value1 < (1 << 63) else value1 - (1 << 64),
                           lut_slot=flags >> 8, replay=bool(flags & 4))
            output.write(json.dumps(row) + '\n')
    return previous


def decode_directory(folder, output):
    parts = [(path, *inspect(path)) for path in folder.glob('trace-*.bin')]
    if not parts: raise ValueError('no journal parts')
    parts.sort(key=lambda item: item[2])  # File names wrap at the bounded rotation limit.
    fields = parts[-1][1]
    if any(part[1][1:5] != fields[1:5] for part in parts): raise ValueError('incompatible journal parts')
    _, version, _, numer, denom, _, _, _ = fields
    output.write(json.dumps(dict(type='metadata', version=version, clock='mach_absolute_time',
        timebase_numer=numer, timebase_denom=denom, lost=max(p[1][6] for p in parts),
        overwritten=max(p[1][7] for p in parts), parts=len(parts))) + '\n')
    previous = 0
    for path, _, _ in parts:
        previous = decode(path, output, emit_metadata=False, previous=previous)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=pathlib.Path)
    args = parser.parse_args()
    (decode_directory if args.capture.is_dir() else decode)(args.capture, sys.stdout)

if __name__ == '__main__':
    main()
