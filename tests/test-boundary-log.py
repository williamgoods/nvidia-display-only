"""Check boundary decoding/correlation without converting missing probes to zero."""
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/'tools'/(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
decode=load('decode-log');analyze=load('analyze-log')

class BoundaryLogTests(unittest.TestCase):
    def fixture(self,entries):
        data=decode.HEADER.pack(b'NVDOLOG1',1,64,4,1,len(entries),2,0)
        for ident,entry in enumerate(entries,1):
            name,frame,v0,v1,flags,result,tick,session=entry
            data+=decode.RECORD.pack(ident,tick,session,frame,v0,v1,decode.NAMES.index(name)+1,0,result,flags)
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'trace.bin';p.write_bytes(data);out=io.StringIO();decode.decode(p,out)
        lines=out.getvalue();return [json.loads(l) for l in lines.splitlines()],analyze.analyze(io.StringIO(lines))

    def test_yield_missing_unavailable_and_clock_errors(self):
        entries=[]
        for frame in range(1,7):
            entries.append(('output_call',frame,1500000,1,4|256|8192,0,2000+frame,1))
        for frame,ns,n,flags in [(1,1000000,1,1),(2,0,0,1),(3,0,0,0),(4,0,1,3),(6,1600000,2,1)]:
            entries.append(('flip_yield',frame,ns,n,flags,0,2000+frame,1))
        rows,result=self.fixture(entries)
        counts=result['boundary_diagnostics']['flip_yield']['counts']
        self.assertEqual(counts['available'],4);self.assertEqual(counts['unavailable'],1)
        self.assertEqual(counts['missing'],1);self.assertEqual(counts['invalid_clocks'],1)
        self.assertEqual(counts['inconsistent'],1)
        self.assertEqual(counts['slow_apply_with_yield'],1);self.assertEqual(counts['slow_apply_without_yield'],1)
        self.assertEqual(result['spans']['flip_yield_wall']['count'],2)
        # Values are already ns, independent of the metadata timebase of 4.
        self.assertEqual(result['spans']['flip_yield_wall']['max_ms'],1)
        unavailable=next(r for r in rows if r.get('event')=='flip_yield' and r['frame']=='3')
        self.assertIsNone(unavailable['yield_calls']);self.assertIsNone(unavailable['yield_wall_ns'])

    def test_source_operations_use_explicit_separate_epoch(self):
        rows,result=self.fixture([
            ('source_lock_call',5,800000,0,1,0,100,17),
            ('source_link',5,5,17,0,0,200,1),
            ('source_capture',5,1600000,0,1,0,300,17),
            ('source_capture',6,0,0,3,16,400,17),
            ('source_link',6,99,18,0,0,500,1)])
        source=result['boundary_diagnostics']['source']
        self.assertEqual(source['linked_frames'],2);self.assertEqual(source['complete_linked_sources'],1)
        self.assertEqual(source['incomplete_linked_sources'],1)
        self.assertEqual(result['spans']['source_lock_call_wall']['p50_ms'],.8)
        invalid=next(r for r in rows if r.get('event')=='source_capture' and r['frame']=='6')
        self.assertIsNone(invalid['duration_ns'])

    def test_vbl_sampling_skew_and_partial_records(self):
        rows,result=self.fixture([
            ('vbl_delivery',1,1500000,3,1|8|16|64,0,100,17),
            ('vbl_signals',1,2,500000,1|8|16|64,0,100,17),
            ('vbl_delivery',2,999,0,16,0,200,17),
            ('vbl_signals',2,1,999,16,0,200,17),
            ('vbl_delivery',3,100,1,1,0,300,17),
            ('vbl_delivery',4,100,1,1,0,400,17),
            ('vbl_signals',4,1,100,3,0,400,17)])
        counts=result['boundary_diagnostics']['vbl']['counts']
        self.assertEqual(counts['recorded_actions'],2);self.assertEqual(counts['partial_actions'],1)
        self.assertEqual(counts['inconsistent_actions'],1);self.assertEqual(counts['count_skew_actions'],2)
        self.assertEqual(counts['unavailable_anchors'],1)
        self.assertEqual(result['spans']['recorded_vbl_oldest_callback_to_family']['p50_ms'],1.5)
        self.assertEqual(result['spans']['recorded_vbl_newest_callback_to_family']['p50_ms'],.5)
        row=next(r for r in rows if r.get('event')=='vbl_delivery' and r['frame']=='2')
        self.assertIsNone(row['oldest_callback_to_family_ns'])

    def test_old_event_ids_and_record_layout(self):
        self.assertEqual(decode.NAMES.index('frame_worker_time')+1,42)
        self.assertEqual(decode.RECORD.size,64)

    def test_signed_event_source_count_preserved(self):
        rows,_=self.fixture([('vbl_signals',1,(1<<64)-1,0,16,0,100,17)])
        self.assertEqual(rows[1]['event_source_count'],'-1')

if __name__=='__main__':unittest.main()
