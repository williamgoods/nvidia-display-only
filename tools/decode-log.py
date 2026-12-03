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
         'gamma_caps', 'gamma_request', 'gamma_saved', 'gamma_submit', 'gamma_latched', 'gamma_failed', 'gamma_scale', 'gamma_transaction', 'gamma_result',
         'worker_policy', 'worker_poll', 'output_call', 'frame_calls', 'frame_call_time', 'frame_worker_time',
         'flip_yield','source_lock_call','source_capture','source_link','vbl_delivery','vbl_signals',
         'ce_plan','ce_submit_work','ce_submit_base','ce_progress','device_link',
         'transaction_begin','transaction_end','transaction_source','queue_publish','queue_coalesced',
         'prior_flip_pending','prior_flip_wait','capture_gate_busy','link_sample_context']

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
            if row['event'] == 'worker_policy':
                row.update(requested_period_ns=str(value0), requested_budget_ns=str(value1), policy_accepted=result == 0)
            if row['event'] == 'worker_poll':
                failed = bool(flags & 16)
                row.update(poll_reason={1:'dma', 2:'flip'}.get(flags & 3, 'unknown'), arm_failed=failed,
                           requested_delay_ns=str(value0), observed_delay_ns=None if failed else str(value1),
                           lateness_ns=None if failed else str(max(0, value1 - value0)),
                           late=bool(flags & 4), sampled=bool(flags & 8))
            if row['event'] == 'output_call':
                operation = {1:'rm_submit', 2:'rm_poll', 3:'flip_query', 4:'flip_apply'}.get(flags & 255, 'unknown')
                row.update(operation=operation, duration_ns=None if flags & (1 << 15) else str(value0),
                           call_index=str(value1), call_succeeded=bool(flags & (1 << 8)),
                           sampled=bool(flags & (1 << 11)), slow=bool(flags & (1 << 12)),
                           terminal_observation=bool(flags & (1 << 10)), control_call=bool(flags & (1 << 14)),
                           clock_invalid=bool(flags & (1 << 15)),
                           raw_result_domain={'rm_submit':'NV_STATUS','rm_poll':'NV_STATUS','flip_query':'boolean','flip_apply':'NvKmsFlipResult'}.get(operation, 'unknown'))
                if operation == 'rm_poll': row['dma_completion_observed'] = bool(flags & (1 << 8) and flags & (1 << 10))
                if operation == 'flip_query': row['flip_pending'] = bool(flags & (1 << 9)) if result else None
                if operation == 'flip_apply':
                    row.update(raw_apply_ok=bool(flags & (1 << 13)), raw_flip_result=result if flags & (1 << 13) else None)
            if row['event'] in ('frame_calls', 'frame_call_time', 'frame_worker_time'):
                row.update(frame_outcome={1:'flip_accepted',2:'drained_without_submit',4:'faulted'}.get(flags & 7, 'unknown'),
                           dma_completion_observed=bool(flags & 8), clock_invalid=bool(flags & 16))
                if row['event'] == 'frame_calls':row.update(dma_poll_calls=str(value0),flip_query_calls=str(value1))
                if row['event'] == 'frame_call_time':
                    row.update(rm_call_wall_ns=None if flags & 16 else str(value0),kms_call_wall_ns=None if flags & 16 else str(value1))
                if row['event'] == 'frame_worker_time':
                    row.update(worker_wall_ns=None if flags & 16 else str(value0),max_call_wall_ns=None if flags & 16 else str(value1))
            if row['event'] in ('flip_yield','source_lock_call','source_capture','vbl_delivery','vbl_signals'):
                available=bool(flags&1);valid=available and not flags&2
                row.update(boundary_available=available,clock_invalid=bool(flags&2))
                if row['event']=='flip_yield':
                    row.update(yield_calls=str(value1) if available else None,
                               yield_wall_ns=str(value0) if valid else None,control_call=bool(flags&4))
                elif row['event'].startswith('source_'):
                    row.update(source_operation=str(frame),duration_ns=str(value0) if valid else None,
                               raw_result_domain='IOReturn' if row['event']=='source_lock_call' else 'NvdBootReason')
                else:
                    row.update(vbl_action=str(frame),batched=bool(flags&8),count_skew=bool(flags&16),
                               sampled=bool(flags&32),late=bool(flags&64))
                    if row['event']=='vbl_delivery':
                        row.update(oldest_callback_to_family_ns=str(value0) if valid else None,observed_callbacks=str(value1))
                    else:row.update(event_source_count=str(value0 if value0<(1<<63) else value0-(1<<64)),
                                    newest_callback_to_family_ns=str(value1) if valid else None)
            if row['event']=='source_link':
                row.update(source_operation=str(value0),source_session=str(value1))
            if row['event'].startswith('ce_'):
                available=bool(flags&1);base=available and bool(flags&64)
                row.update(ce_available=available,fully_submitted=bool(flags&2),partial_work_observed=bool(flags&128))
                if row['event']=='ce_plan':
                    row.update(transfer_bytes=str(value0) if available else None,runs=str(value1) if available else None,
                               source_slot=(flags>>8)&3,target_slot=(flags>>10)&3)
                elif row['event']=='ce_submit_work':
                    row.update(target_work=str(value0) if available and flags&128 else None,
                               submitted_before=str(value1) if base else None)
                elif row['event']=='ce_submit_base':
                    row.update(cached_completed_before=str(value0) if base else None,submitted_after=str(value1) if base else None)
                else:
                    valid=available and bool(flags&4)
                    row.update(observed_completed=str(value0) if valid else None,shared_submitted=str(value1) if valid else None,
                               poll_ordinal=result if result>0 else None,raw_result_domain='poll ordinal',
                               completion_observed=bool(flags&8),sampled=bool(flags&16),progress_changed=bool(flags&32))
            if row['event'] in ('transaction_end','prior_flip_wait'):
                row.update(duration_ns=str(value0) if flags&1 and not flags&2 else None,
                           raw_result_domain='IOReturn' if row['event']=='transaction_end' else 'diagnostic observation')
            if row['event']=='transaction_begin':row['transaction_id']=str(value0) if flags&1 else None
            if row['event']=='transaction_source':row['source_operation']=str(value0) if flags&1 else None
            if row['event']=='queue_publish':row['observed_reader']=str(value0) if value0 and flags&1 else None
            if row['event']=='queue_coalesced':
                row.update(dropped_frame=str(value0) if flags&1 and value0 else None,
                           replacement_frame=str(frame),observed_reader=str(value1) if value1 else None)
            if row['event']=='capture_gate_busy':
                row.update(observed_gate_path=value0 if flags&1 else None,raw_result_domain='NvdBootReason')
            if row['event']=='link_sample_context':
                row.update(sample_boundary_epoch=str(value0),request_age_ns=str(value1) if not flags&2 else None)
            if row['event']=='device_link':
                available=bool(flags&1) and result==0
                row.update(raw_result_domain='NvdLinkResult',link_available=available,
                           raw_link_status=value0 if available else None,link_speed_code=(value0&15) if available else None,
                           negotiated_width=((value0>>4)&63) if available else None,
                           sample_duration_ns=None if flags&2 else str(value1),clock_invalid=bool(flags&2))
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
