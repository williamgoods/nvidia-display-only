"""CE payloads retain exact integers and incomplete/unavailable observations."""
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
decoder=load('decode-log');analyzer=load('analyze-log')

def fixture(entries):
    data=decoder.HEADER.pack(b'NVDOLOG1',1,64,4,1,len(entries),0,0)
    for ident,(event,frame,a,b,flags,result,tick) in enumerate(entries,1):
        data+=decoder.RECORD.pack(ident,tick,3,frame,a,b,decoder.NAMES.index(event)+1,0,result,flags)
    with tempfile.TemporaryDirectory() as folder:
        p=Path(folder)/'trace.bin';p.write_bytes(data);stream=io.StringIO();decoder.decode(p,stream)
    text=stream.getvalue();return [json.loads(line) for line in text.splitlines()],analyzer.analyze(io.StringIO(text))

class CeLogTests(unittest.TestCase):
    def test_original_poll_ordinals_are_not_faults_or_gpu_timestamps(self):
        flags=1|2|64|128|(1<<8)|(2<<10)
        rows,result=fixture([
            ('ce_plan',10,14745600,3,flags,0,10),('ce_submit_work',10,105,100,flags,0,20),
            ('ce_submit_base',10,95,105,flags,0,30),('ce_progress',10,99,105,1|4,1,1000),
            ('ce_progress',10,99,106,1|4|16,32,2000),('ce_progress',10,105,106,1|4|8|32,33,3000)])
        ce=result['ce_diagnostics'];counts=ce['counts']
        self.assertEqual(result['faults'],[]);self.assertEqual(counts['fully_submitted_frames'],1)
        self.assertEqual(counts['terminal_observations'],1);self.assertEqual(counts['frames_with_shared_submissions_after_target'],1)
        self.assertEqual(ce['cached_work_gap_before']['max'],5);self.assertEqual(ce['run_count']['max'],3)
        self.assertAlmostEqual(result['spans']['ce_recorded_unchanged_progress_span']['max_ms'],.004)
        self.assertEqual(rows[1]['source_slot'],1);self.assertEqual(rows[1]['target_slot'],2)
        self.assertTrue(rows[-1]['completion_observed']);self.assertEqual(rows[-1]['poll_ordinal'],33)
        self.assertNotIn('gpu_device_interval',result['spans'])

    def test_unavailable_partial_and_large_payload_are_not_filled(self):
        rows,result=fixture([
            ('ce_plan',1,0,0,0,0,1),('ce_plan',2,4096,1,1,0,2),
            ('ce_submit_work',2,9007199254740993,0,1|128,0,3),
            ('ce_progress',9,9007199254740993,9007199254740994,1|4,1,4)])
        self.assertIsNone(rows[1]['transfer_bytes']);self.assertIsNone(rows[1]['runs'])
        self.assertIsNone(rows[3]['submitted_before']);self.assertEqual(rows[3]['target_work'],'9007199254740993')
        self.assertEqual(result['ce_diagnostics']['counts']['unavailable_plans'],1)
        self.assertEqual(result['ce_diagnostics']['counts']['partial_frames'],1)
        self.assertEqual(result['ce_diagnostics']['unmatched_progress_frames'],1)

    def test_link_read_status_and_already_ns_timing(self):
        rows,result=fixture([
            ('device_link',0,0x2083,5000,1,0,100),('device_link',0,0,100,0,2,200),
            ('device_link',0,0,0,1|2,0,300)])
        self.assertEqual(result['faults'],[]);self.assertEqual(rows[1]['link_speed_code'],3)
        self.assertEqual(rows[1]['negotiated_width'],8);self.assertIsNone(rows[2]['raw_link_status'])
        self.assertIsNone(rows[3]['sample_duration_ns']);self.assertEqual(rows[3]['raw_link_status'],0)
        self.assertEqual(result['spans']['device_link_read_wall']['max_ms'],.005)
        self.assertEqual(result['ce_diagnostics']['device_link_samples'][1]['result'],2)

    def test_old_event_ids_and_record_bytes(self):
        self.assertEqual(decoder.NAMES.index('vbl_signals')+1,48)
        self.assertEqual(decoder.NAMES.index('ce_plan')+1,49)
        self.assertEqual(decoder.RECORD.size,64)

if __name__=='__main__':unittest.main()
