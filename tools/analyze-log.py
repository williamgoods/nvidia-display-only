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
    worker_policy = None; poll_observations = 0; poll_late = 0; poll_sampled = 0; poll_failures = 0
    calls = {}; frame_records = {}; timing_errors = 0
    yield_records={};apply_records={};source_records={};source_links={};vbl_records={}
    ce_records={};ce_progress={};link_samples=[];pipeline_rows=[]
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
        if event in PIPELINE_EVENTS or event in ('source_link','worker_wake','device_link'):pipeline_rows.append(row)
        counts[event] = counts.get(event, 0) + 1
        if event == 'gamma_saved':
            last_gamma_saved = row['frame']; gamma_deferred += bool(row['flags'] & 2)
        if event == 'gamma_latched': last_gamma_completed = row['frame']
        if event == 'worker_policy':
            worker_policy = dict(raw_result=row['result'], requested_period_ns=row['value0'], requested_budget_ns=row['value1'])
        if event == 'worker_poll':
            if row['flags'] & 16:
                poll_failures += 1
            elif row['result'] == 0:
                poll_observations += 1; poll_late += bool(row['flags'] & 4); poll_sampled += bool(row['flags'] & 8)
                delay, requested = int(row['value1']), int(row['value0'])
                spans.setdefault('recorded_worker_poll_delay', []).append(delay / 1e6)
                spans.setdefault('recorded_worker_poll_lateness', []).append(max(0, delay - requested) / 1e6)
        if event == 'output_call':
            operation={1:'rm_submit',2:'rm_poll',3:'flip_query',4:'flip_apply'}.get(row['flags']&255,'unknown')
            stats=calls.setdefault(operation,dict(recorded_calls=0,recorded_failures=0,recorded_slow_calls=0,
                sampled_calls=0,terminal_observations=0,control_calls=0,invalid_clocks=0))
            stats['recorded_calls']+=1;stats['recorded_failures']+=not bool(row['flags']&(1<<8))
            stats['recorded_slow_calls']+=bool(row['flags']&(1<<12));stats['sampled_calls']+=bool(row['flags']&(1<<11))
            stats['terminal_observations']+=bool(row['flags']&(1<<10));stats['control_calls']+=bool(row['flags']&(1<<14))
            if row['flags']&(1<<15):stats['invalid_clocks']+=1;timing_errors+=1
            else:spans.setdefault('recorded_'+operation+'_call',[]).append(int(row['value0'])/1e6)
            if not row['flags']&(1<<8):faults.append(row)
            if operation=='flip_apply':apply_records[(*key,row['tick'])]=row
        if event=='flip_yield':yield_records[(*key,row['tick'])]=row
        if event in ('source_lock_call','source_capture'):
            source_records.setdefault(key,{})[event]=row
            if row['flags']&1 and not row['flags']&2:
                spans.setdefault(event+'_wall',[]).append(int(row['value0'])/1e6)
        if event=='source_link':source_links[key]=(str(row['value1']),row['head'],str(row['value0']))
        if event in ('vbl_delivery','vbl_signals'):vbl_records.setdefault(key,{})[event]=row
        if event in ('ce_plan','ce_submit_work','ce_submit_base'):ce_records.setdefault(key,{})[event]=row
        if event=='ce_progress':ce_progress.setdefault(key,[]).append(row)
        if event=='device_link':
            available=bool(row['flags']&1) and row['result']==0
            raw=int(row['value0']) if available else None
            link_samples.append(dict(tick=row['tick'],session=row['session'],head=row['head'],result=row['result'],
                available=available,raw_link_status=raw,link_speed_code=raw&15 if available else None,
                negotiated_width=(raw>>4)&63 if available else None))
            if not row['flags']&2:spans.setdefault('device_link_read_wall',[]).append(int(row['value1'])/1e6)
        if event in ('frame_calls','frame_call_time','frame_worker_time'):
            records=frame_records.setdefault(key,{})
            if event in records:raise ValueError('duplicate per-frame diagnostic record')
            records[event]=row
        if event == 'trigger': markers.append(row)
        if event == 'dma_fence' and row['result'] == 0:
            if not row['flags'] & (1 << 17):
                spans.setdefault('transfer_host_thread_cpu', []).append(int(row['value1']) / 1e6)
            if row['flags'] & (1 << 16):
                spans.setdefault('gpu_device_interval', []).append(int(row['value0']) / 1e6)
        if event in ('rejected', 'timeout') or (row['result'] and event not in ('worker_policy','output_call','ce_progress','device_link','transaction_end','capture_gate_busy','link_sample_context')):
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
    complete_frames=0;inconsistent_frames=0;outcomes=Counter();dma_counts=[];flip_counts=[]
    for records in frame_records.values():
        if len(records)!=3:continue
        flags={row['flags'] for row in records.values()}
        if len(flags)!=1:inconsistent_frames+=1;continue
        flags=flags.pop();complete_frames+=1
        outcomes[{1:'flip_accepted',2:'drained_without_submit',4:'faulted'}.get(flags&7,'unknown')]+=1
        dma_counts.append(int(records['frame_calls']['value0']));flip_counts.append(int(records['frame_calls']['value1']))
        if not flags&16:
            for event,field,label in [('frame_call_time','value0','frame_rm_call_wall'),('frame_call_time','value1','frame_kms_call_wall'),
                                     ('frame_worker_time','value0','frame_worker_wall'),('frame_worker_time','value1','frame_max_call_wall')]:
                spans.setdefault(label,[]).append(int(records[event][field])/1e6)
    def count_summary(values):
        if not values:return None
        values=sorted(values)
        return dict(count=len(values),p50=statistics.median(values),p95=values[int(.95*(len(values)-1))],p99=values[int(.99*(len(values)-1))],max=values[-1])
    yield_summary=Counter();yield_counts=[]
    for key,apply in apply_records.items():
        probe=yield_records.get(key)
        if probe is None:yield_summary['missing']+=1;continue
        if not probe['flags']&1:yield_summary['unavailable']+=1;continue
        yield_summary['available']+=1;yield_counts.append(int(probe['value1']))
        if probe['flags']&2 or apply['flags']&(1<<15):yield_summary['invalid_clocks']+=1;continue
        ns=int(probe['value0']);call_ns=int(apply['value0']);n=int(probe['value1'])
        if ns>call_ns or (not n and ns):yield_summary['inconsistent']+=1;continue
        spans.setdefault('flip_yield_wall',[]).append(ns/1e6)
        yield_summary['with_yield' if n else 'without_yield']+=1
        if call_ns>=250000:yield_summary['slow_apply_with_yield' if n else 'slow_apply_without_yield']+=1
    vbl_summary=Counter()
    for records in vbl_records.values():
        if len(records)!=2:vbl_summary['partial_actions']+=1;continue
        delivery=records['vbl_delivery'];signals=records['vbl_signals'];flags=delivery['flags']
        if flags!=signals['flags'] or delivery['tick']!=signals['tick']:
            vbl_summary['inconsistent_actions']+=1;continue
        vbl_summary['recorded_actions']+=1
        for bit,name in [(8,'batched_actions'),(16,'count_skew_actions'),(32,'sampled_actions'),(64,'late_actions')]:
            vbl_summary[name]+=bool(flags&bit)
        if not flags&1:vbl_summary['unavailable_anchors']+=1;continue
        if flags&2:vbl_summary['invalid_clocks']+=1;continue
        spans.setdefault('recorded_vbl_oldest_callback_to_family',[]).append(int(delivery['value0'])/1e6)
        spans.setdefault('recorded_vbl_newest_callback_to_family',[]).append(int(signals['value1'])/1e6)
    linked_complete=sum(all(name in source_records.get(source,{}) for name in ('source_lock_call','source_capture'))
                        for source in source_links.values())
    ce_summary=Counter();ce_runs=[];ce_cached_gap=[]
    for key,records in ce_records.items():
        plan=records.get('ce_plan')
        if plan is not None and not plan['flags']&1:ce_summary['unavailable_plans']+=1;continue
        if len(records)!=3:ce_summary['partial_frames']+=1;continue
        work=records['ce_submit_work'];base=records['ce_submit_base'];flags=plan['flags']
        if len({r['flags'] for r in records.values()})!=1:ce_summary['inconsistent_frames']+=1;continue
        ce_summary['complete_records']+=1
        if not flags&1:continue
        ce_runs.append(int(plan['value1']))
        if flags&2:ce_summary['fully_submitted_frames']+=1
        if flags&64:
            before=int(work['value1']);cached=int(base['value0']);after=int(base['value1'])
            if cached<=before:ce_cached_gap.append(before-cached)
            else:ce_summary['inconsistent_cached_base']+=1
            if flags&128 and not before<int(work['value0'])<=after:ce_summary['inconsistent_work_span']+=1
        points=ce_progress.get(key,[]);previous=None;shared_after=False
        for point in points:
            if not point['flags']&1 or not point['flags']&4:ce_summary['unavailable_progress_records']+=1;continue
            ce_summary['progress_records']+=1
            observed=int(point['value0']);submitted=int(point['value1'])
            if flags&128 and submitted>int(work['value0']):shared_after=True
            if point['flags']&8:ce_summary['terminal_observations']+=1
            if previous is not None:
                old=int(previous['value0'])
                if observed<old:ce_summary['progress_regressions']+=1
                if observed==old:
                    delta=int(point['tick'])-int(previous['tick'])
                    if delta>=0:spans.setdefault('ce_recorded_unchanged_progress_span',[]).append(delta*metadata['timebase_numer']/metadata['timebase_denom']/1e6)
            previous=point
        if shared_after:ce_summary['frames_with_shared_submissions_after_target']+=1
    summary = {}
    for name, values in spans.items():
        values.sort()
        summary[name] = dict(count=len(values), p50_ms=statistics.median(values),
            p95_ms=values[int(.95 * (len(values) - 1))], p99_ms=values[int(.99 * (len(values) - 1))], max_ms=values[-1])
    result=dict(metadata=metadata, spans=summary, event_counts=counts, manual_markers=markers,
        slowest_stages=sorted(slow, key=lambda row: row['ms'], reverse=True)[:30],
        unmatched_ends=missing, unmatched_starts=len(begins),
        unmatched_start_events=dict(Counter(key[-1] for key in begins)),
        unobserved_end_events=[end for end, (start, _) in PAIRS.items() if not counts.get(end) and counts.get(start)],
        record_id_gaps=gaps, faults=faults,
        boundary_diagnostics=dict(
            flip_yield=dict(counts=dict(yield_summary),yield_calls=count_summary(yield_counts),
                unmatched_probe_records=sum(key not in apply_records for key in yield_records),
                limitation='Synchronous engine flip scopes only; zero is measured only when available. Missing/unavailable probes are not zero. Wall time includes scheduling. Correlation proves a yield occurred inside the call, not that it caused perceived stutter.'),
            source=dict(operations=len(source_records),linked_frames=len(source_links),complete_linked_sources=linked_complete,
                incomplete_linked_sources=len(source_links)-linked_complete,
                limitation='Source operation IDs use a separate boundary epoch and explicit source_link to desktop frames. Source lock is CPU access synchronization, not AMD GPU execution time. Capture wall includes lock, mapping, CPU snapshot and unlock. Unlinked operations may be refused or have missing logs.'),
            vbl=dict(counts=dict(vbl_summary),
                limitation='Ordinary delivery actions sampled 1/32; late/batched/count-skew/unavailable actions recorded. Delays are host hardware-callback observation to actual family callback entry, not physical scanout. Event-source count may race pending callback accounting; count skew and batching are not dropped-VBL counts. Missing pairs excluded.')),
        ce_diagnostics=dict(counts=dict(ce_summary),run_count=count_summary(ce_runs),cached_work_gap_before=count_summary(ce_cached_gap),
            unmatched_progress_frames=sum(key not in ce_records for key in ce_progress),device_link_samples=link_samples,
            limitation='CE observations reuse the original submission and completion poll; no second GPU progress query. Submit completed_before is cached, not a fresh fence. Payload IDs/counts are not elapsed GPU time. Progress logs include first/terminal/change and 1/32 ordinary polls; unchanged spans are recorded host-observation intervals, not execution duration. Incomplete triples excluded. PCIe status is a low-frequency read, not a GPU clock, memory load or throughput measurement; diagnostic read failure is not a display fault.'),
        output_calls=dict(operations=calls,timing_errors=timing_errors,
            limitation='RM submit and flip apply log every attempt. Poll/query calls log 1/32 ordinary calls plus terminal, >=250us, failed and invalid-clock calls. Recorded poll/query percentiles are biased. Durations include descheduling and internal lock waits, not isolated lock wait or GPU device time. Counters are lifetime totals, including control/handoff calls; compare same-epoch deltas.'),
        frame_diagnostics=dict(frames_detected=len(frame_records),complete_frames=complete_frames,
            partial_frames=len(frame_records)-complete_frames-inconsistent_frames,inconsistent_frames=inconsistent_frames,
            outcomes=dict(outcomes),dma_poll_calls=count_summary(dma_counts),flip_query_calls=count_summary(flip_counts),
            limitation='Only complete, flag-consistent triples contribute. Worker wall starts at snapshot selection and includes waits, not producer snapshot time or physical scanout. Summed API wall time is not CPU time; subtracting it does not yield GPU device time. Faulted/drained frames are not displayed-frame completions.'),
        worker_scheduling=dict(last_policy=worker_policy, recorded_callbacks=poll_observations,
            recorded_late_callbacks=poll_late, recorded_sampled_callbacks=poll_sampled, timer_arm_failures=poll_failures,
            limitation='Ordinary callbacks are sampled 1/32; >=250us lateness and arm failures are logged. Recorded delay percentiles are biased, not population percentiles. Use same-epoch IORegistry counter deltas for callback rates. Policy errors are reported separately, not GPU failures. These are host callback observations, not GPU or scanout timestamps.'),
        gamma=dict(last_observed_saved_generation=last_gamma_saved, last_observed_completed_generation=last_gamma_completed,
                   deferred_requests=gamma_deferred, requests=counts.get('gamma_request',0),
                   submissions=counts.get('gamma_submit',0), completions=counts.get('gamma_latched',0),
                   failures=counts.get('gamma_failed',0), transaction_updates=counts.get('gamma_transaction',0),
                   limitation='Generations are not desktop frame IDs. Completed means the coupled primary flip notifier was observed, not a colorimeter or physical scanout timestamp. Capture boundaries may omit requests/completions.'),
        limitation='Same-session/head/frame boundaries. DMA wall time includes scheduling/fence visibility; GPU device interval requires valid flag. Transfer host thread CPU includes command encoding. Snapshot wall time includes descheduling. Flip return is not physical scanout. No input-to-display latency measurement.')
    if any(counts.get(name,0) for name in PIPELINE_EVENTS):result['pipeline_diagnostics']=analyze_pipeline(pipeline_rows,metadata)
    return result

PIPELINE_EVENTS={'transaction_begin','transaction_end','transaction_source','queue_publish','queue_coalesced',
                 'prior_flip_pending','prior_flip_wait','capture_gate_busy','link_sample_context'}
GATE_PATHS={0:'unknown',1:'mode',2:'timing',3:'backing_acquire',4:'backing_valid',5:'backing_release',
            6:'gamma_get',7:'gamma_set',8:'wsaa',9:'gamma_transaction',10:'service',11:'capture',12:'power',13:'stop'}

def analyze_pipeline(rows, metadata):
    records={}; links={}; samples={}; drops=[]; busy=[]; contexts=[]; wait_rows=[]
    for r in rows:
        k=(r['session'],r['head'],r['frame']);records.setdefault(k,{})[r['event']]=r
        if r['event']=='source_link':links[(str(r['value1']),r['head'],str(r['value0']))]=k
        if r['event']=='device_link':samples[(r['session'],r['head'],r['tick'])]=r
        if r['event']=='queue_coalesced':drops.append(r)
        if r['event']=='capture_gate_busy':busy.append(r)
        if r['event']=='link_sample_context':contexts.append(r)
        if r['event']=='prior_flip_wait':wait_rows.append(r)
    def stats(values):
        if not values:return None
        v=sorted(values)
        return dict(count=len(v),p50_ms=statistics.median(v),p95_ms=v[int(.95*(len(v)-1))],p99_ms=v[int(.99*(len(v)-1))],max_ms=v[-1])
    def wall(begin,end):
        delta=int(end['tick'])-int(begin['tick'])
        return delta*metadata['timebase_numer']/metadata['timebase_denom']/1e6 if delta>=0 else None
    transactions=[];txn_wall=[];to_capture=[];queue_wall=[];blockers=[];wait_wall=[];errors=0
    for k,rs in records.items():
        begin=rs.get('transaction_begin');end=rs.get('transaction_end');source=rs.get('transaction_source')
        if source and (not source['flags']&1 or not int(source['value0'])):source=None
        if begin or end:
            valid=begin is not None and end is not None and bool(end['flags']&1) and not end['flags']&2
            ms=wall(begin,end) if valid else None
            if valid and ms is None:errors+=1
            capture_ms=wall(begin,source) if begin and source else None
            source_key=(k[0],k[1],source['value0']) if source else None
            frame_key=links.get(source_key)
            transactions.append(dict(session=k[0],head=k[1],operation=k[2],transaction_id=begin['value0'] if begin and begin['flags']&1 else None,
                wall_ms=ms,entry_to_capture_ms=capture_ms,source_operation=source['value0'] if source else None,
                frame=None if frame_key is None else dict(session=frame_key[0],head=frame_key[1],frame=frame_key[2]),
                raw_result=end['result'] if end else None,reason=int(end['value1']) if end else None,complete=ms is not None))
            if ms is not None:txn_wall.append(ms)
            if capture_ms is not None:to_capture.append(capture_ms)
        publish=rs.get('queue_publish');selected=rs.get('worker_wake')
        if publish:
            ms=wall(publish,selected) if selected and publish['flags']&1 else None
            if ms is not None:queue_wall.append(ms)
            if publish['flags']&1 and int(publish['value0']):blockers.append(dict(session=k[0],head=k[1],frame=k[2],observed_reader=publish['value0'],residence_ms=ms))
    decoded_drops=[]
    for r in drops:
        available=bool(r['flags']&1) and int(r['value0'])>0
        decoded_drops.append(dict(session=r['session'],head=r['head'],replacement_frame=r['frame'],tick=r['tick'],
            dropped_frame=r['value0'] if available else None,observed_reader=r['value1'] if int(r['value1']) else None,
            phase='begin' if r['flags']&4 else 'publish' if r['flags']&8 else 'unknown',available=available))
    waits=[]
    for r in wait_rows:
        valid=bool(r['flags']&1) and not r['flags']&2
        waited=bool(r['flags']&32)
        if not waited and int(r['value0']):valid=False;errors+=1
        ms=int(r['value0'])/1e6 if valid else None
        if ms is not None:wait_wall.append(ms)
        if waited:waits.append(dict(session=r['session'],head=r['head'],frame=r['frame'],wall_ms=ms,
            prior_accepted_frame=r['value1'] if r['flags']&16 and int(r['value1']) else None,
            begin_recorded='prior_flip_pending' in records[(r['session'],r['head'],r['frame'])]))
    decoded_contexts=[]
    for r in contexts:
        sample=samples.get((r['value0'],r['head'],r['tick']))
        available=sample is not None and bool(sample['flags']&1) and sample['result']==0
        valid=not r['flags']&2
        decoded_contexts.append(dict(session=r['session'],head=r['head'],requesting_frame=r['frame'],sample_tick=r['tick'],
            sample_boundary_epoch=r['value0'],request_age_ms=int(r['value1'])/1e6 if valid else None,
            link_available=available,link_speed_code=int(sample['value0'])&15 if available else None,
            negotiated_width=(int(sample['value0'])>>4)&63 if available else None,pair_complete=sample is not None))
    return dict(transactions=dict(recorded_operations=len(transactions),complete_operations=sum(x['complete'] for x in transactions),
                    wall=stats(txn_wall),entry_to_capture=stats(to_capture),
                    slowest=sorted(transactions,key=lambda x:x['wall_ms'] if x['wall_ms'] is not None else -1,reverse=True)[:30],
                    failures=[x for x in transactions if x['raw_result'] is not None and x['raw_result']!=0]),
                queue=dict(residence=stats(queue_wall),observed_blockers=blockers,coalesced=decoded_drops),
                prior_flip=dict(terminal_checks=len(wait_rows),wall=stats(wait_wall),waited_frames=waits,
                    unterminated=sum('prior_flip_pending' in rs and 'prior_flip_wait' not in rs for rs in records.values())),
                gate_busy=[dict(session=r['session'],head=r['head'],source_operation=r['frame'],raw_reason=r['result'],
                    observed_path=GATE_PATHS.get(int(r['value0']),'unknown') if r['flags']&1 else None) for r in busy],
                link_requests=decoded_contexts,timing_errors=errors,
                limitation='Host diagnostic observations only. Transaction completion is source consumption, not GPU/scanout. '
                    'Reader observed at queue publication is not an isolated scheduler delay. Gate tag may change after failed try-lock. '
                    'Link reads are >=500ms apart (normal >=1s); context age is explicit, not frame-time state. Missing data stays null.')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('jsonl', type=pathlib.Path)
    args = parser.parse_args()
    with args.jsonl.open() as stream: result = analyze(stream)
    print(json.dumps(result, indent=2))

if __name__ == '__main__':
    main()
