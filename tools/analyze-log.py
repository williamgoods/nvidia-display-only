"""Summarize matched event spans without treating missing events as zero time."""
import argparse
import json
import pathlib
import statistics
from collections import Counter

PAIRS = {
    'source_ready_end': ('source_ready_begin', 'source_ready'),
    'snapshot_end': ('snapshot_begin', 'cpu_snapshot'),
    'worker_wake': ('publish', 'worker_wakeup'),
    'dma_fence': ('dma_submit', 'dma_completion'),
    'flip_submit': ('dma_fence', 'fence_to_flip'),
    'scanout_latched': ('flip_submit', 'submit_to_scanout'),
    'recovery_end': ('recovery_begin', 'recovery'),
    'gamma_latched': ('gamma_submit', 'gamma_commit_to_latch_observation')
}
STARTS = {start for start, _ in PAIRS.values()} | {'present'}

def analyze(stream):
    metadata = None; begins = {}; spans = {}; missing = {}; faults = []; counts = {}; slow = []; markers = []
    last_id = 0; gaps = 0; last_gamma_saved = None; last_gamma_completed = None; gamma_deferred = 0
    for line in stream:
        row = json.loads(line)
        if row['type'] == 'metadata':
            if metadata is not None or row['version'] != 1 or row['clock'] != 'mach_absolute_time':
                raise ValueError('duplicate metadata or incompatible log')
            if row['timebase_numer'] <= 0 or row['timebase_denom'] <= 0:
                raise ValueError('invalid timebase')
            metadata = row; continue
        if metadata is None or row['type'] != 'event':
            raise ValueError('metadata must precede events')
        ident = int(row['id'])
        if ident <= last_id:
            raise ValueError('event IDs must increase')
        if last_id: gaps += ident - last_id - 1
        last_id = ident
        key = (row['session'], row['head'], row['frame'])
        event = row['event']
        counts[event] = counts.get(event, 0) + 1
        if event == 'gamma_saved':
            last_gamma_saved = row['frame']; gamma_deferred += bool(row['flags'] & 2)
        if event == 'gamma_latched': last_gamma_completed = row['frame']
        if event == 'trigger': markers.append(row)
        if event == 'dma_fence' and row['result'] == 0:
            if not row['flags'] & (1 << 17):
                spans.setdefault('transfer_host_thread_cpu', []).append(int(row['value1']) / 1e6)
            if row['flags'] & (1 << 16):
                spans.setdefault('gpu_device_interval', []).append(int(row['value0']) / 1e6)
        if event in ('rejected', 'timeout') or row['result']:
            faults.append(row)
        if event in PAIRS:
            start, label = PAIRS[event]
            begin = begins.pop((*key, start), None)
            if begin is None:
                missing[label] = missing.get(label, 0) + 1
            elif begin['result'] == 0 and row['result'] == 0:
                delta = int(row['tick']) - int(begin['tick'])
                if delta < 0: raise ValueError('matched event clock moved backwards')
                ms = delta * metadata['timebase_numer'] / metadata['timebase_denom'] / 1e6
                spans.setdefault(label, []).append(ms)
                if label in ('cpu_snapshot', 'worker_wakeup', 'dma_completion', 'fence_to_flip'):
                    slow.append(dict(stage=label, ms=ms, frame=row['frame'], session=row['session'], end_tick=row['tick']))
        if event == 'flip_submit':
            begin = begins.pop((*key, 'present'), None)
            if begin is not None and not row['result'] and not begin['result']:
                ms = (int(row['tick']) - int(begin['tick'])) * metadata['timebase_numer'] / metadata['timebase_denom'] / 1e6
                if ms < 0: raise ValueError('matched event clock moved backwards')
                spans.setdefault('admit_to_flip_return', []).append(ms)
        if event in STARTS:
            begins[(*key, event)] = row
    if metadata is None: raise ValueError('missing metadata')
    summary = {}
    for name, values in spans.items():
        values.sort()
        summary[name] = dict(count=len(values), p50_ms=statistics.median(values),
            p95_ms=values[int(.95 * (len(values) - 1))], p99_ms=values[int(.99 * (len(values) - 1))], max_ms=values[-1])
    return dict(metadata=metadata, spans=summary, event_counts=counts, manual_markers=markers,
        slowest_stages=sorted(slow, key=lambda row: row['ms'], reverse=True)[:30],
        unmatched_ends=missing, unmatched_starts=len(begins),
        unmatched_start_events=dict(Counter(key[-1] for key in begins)),
        unobserved_end_events=[end for end, (start, _) in PAIRS.items() if not counts.get(end) and counts.get(start)],
        record_id_gaps=gaps, faults=faults,
        gamma=dict(last_observed_saved_generation=last_gamma_saved, last_observed_completed_generation=last_gamma_completed,
                   deferred_requests=gamma_deferred, requests=counts.get('gamma_request',0),
                   submissions=counts.get('gamma_submit',0), completions=counts.get('gamma_latched',0),
                   failures=counts.get('gamma_failed',0), transaction_updates=counts.get('gamma_transaction',0),
                   limitation='Generations are not desktop frame IDs. Completed means the coupled primary flip notifier was observed, not a colorimeter or physical scanout timestamp. Capture boundaries may omit requests/completions.'),
        limitation='Same-session/head/frame boundaries. DMA wall time includes scheduling/fence visibility; GPU device interval requires valid flag. Transfer host thread CPU includes command encoding. Snapshot wall time includes descheduling. Flip return is not physical scanout. No input-to-display latency measurement.')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('jsonl', type=pathlib.Path)
    args = parser.parse_args()
    with args.jsonl.open() as stream: result = analyze(stream)
    print(json.dumps(result, indent=2))

if __name__ == '__main__':
    main()
