"""Call/frame diagnostics retain real result domains and incomplete-log boundaries."""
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
OK=1<<8;PENDING=1<<9;TERMINAL=1<<10;SAMPLED=1<<11;SLOW=1<<12;API_TRUE=1<<13;CONTROL=1<<14;CLOCK_INVALID=1<<15

def decoded(events):
    records=[decoder.RECORD.pack(i,i*1000,3,frame,a,b,decoder.NAMES.index(name)+1,0,result,flags)
             for i,(name,frame,a,b,result,flags) in enumerate(events,1)]
    with tempfile.TemporaryDirectory(prefix='nvd-call-log-',dir='/private/tmp') as folder:
        path=Path(folder)/'fixture.bin'
        path.write_bytes(decoder.HEADER.pack(b'NVDOLOG1',1,64,4,1,len(records),3,0)+b''.join(records))
        stream=io.StringIO();decoder.decode(path,stream)
    return stream.getvalue()

class CallTimingTests(unittest.TestCase):
    def test_result_domains_sampling_and_already_ns_durations(self):
        events=[('output_call',17,100000,1,0,1|OK),
                ('output_call',17,4000,9007199254740993,0,2|OK|SAMPLED),
                ('output_call',17,5000,2,0,2|OK|TERMINAL),
                ('output_call',17,6000,1,1,3|OK|PENDING),
                ('output_call',17,7000,2,1,3|OK|TERMINAL),
                ('output_call',17,200000,1,7,4|OK|API_TRUE),
                ('output_call',18,300000,1,17,1|SLOW),
                ('output_call',18,4000,1,0,3),
                ('output_call',18,4000,1,0,4),
                ('output_call',18,4000,1,123,4|API_TRUE),
                ('output_call',0,0,1,0,2|OK|CLOCK_INVALID|CONTROL)]
        text=decoded(events);rows=[json.loads(line) for line in text.splitlines()][1:]
        self.assertEqual(rows[1]['call_index'],'9007199254740993')
        self.assertEqual(rows[1]['raw_result_domain'],'NV_STATUS')
        self.assertTrue(rows[2]['dma_completion_observed']);self.assertFalse(rows[1]['dma_completion_observed'])
        self.assertTrue(rows[3]['flip_pending']);self.assertFalse(rows[4]['flip_pending'])
        self.assertEqual(rows[5]['raw_flip_result'],7);self.assertTrue(rows[5]['call_succeeded'])
        self.assertIsNone(rows[7]['flip_pending']);self.assertIsNone(rows[8]['raw_flip_result'])
        self.assertEqual(rows[9]['raw_flip_result'],123)
        self.assertIsNone(rows[10]['duration_ns']);self.assertTrue(rows[10]['clock_invalid'])
        report=analyzer.analyze(io.StringIO(text))
        self.assertEqual(len(report['faults']),4)
        self.assertEqual(report['output_calls']['timing_errors'],1)
        self.assertEqual(report['output_calls']['operations']['flip_query']['recorded_failures'],1)
        self.assertEqual(report['output_calls']['operations']['rm_poll']['recorded_calls'],3)
        self.assertEqual(report['spans']['recorded_rm_submit_call']['max_ms'],.3)
        self.assertNotIn('gpu_device_interval',report['spans'])
        self.assertIn('biased',report['output_calls']['limitation'])

    def test_complete_partial_inconsistent_and_invalid_clock_frames(self):
        events=[]
        def triple(frame,flags):
            events.extend([('frame_calls',frame,30,2,0,flags),('frame_call_time',frame,200000,300000,0,flags),
                           ('frame_worker_time',frame,3000000,200000,0,flags)])
        triple(1,1|8)
        events.append(('frame_calls',2,40,3,0,1|8))
        triple(3,1|8);events[-2]=('frame_call_time',3,200000,300000,0,4)
        triple(4,4)
        triple(5,1|8|16)
        text=decoded(events);report=analyzer.analyze(io.StringIO(text));frames=report['frame_diagnostics']
        self.assertEqual((frames['frames_detected'],frames['complete_frames'],frames['partial_frames'],frames['inconsistent_frames']),(5,3,1,1))
        self.assertEqual(frames['outcomes'],{'flip_accepted':2,'faulted':1})
        self.assertEqual(frames['dma_poll_calls']['max'],30)
        self.assertEqual(report['spans']['frame_worker_wall']['count'],2)
        self.assertEqual(report['spans']['frame_rm_call_wall']['max_ms'],.2)
        self.assertEqual(report['spans']['frame_kms_call_wall']['max_ms'],.3)
        rows=[json.loads(line) for line in text.splitlines()]
        self.assertIsNone(rows[-1]['worker_wall_ns'])
        self.assertIn('not CPU time',frames['limitation'])

    def test_duplicate_frame_summary_refused(self):
        text=decoded([('frame_calls',1,2,3,0,1),('frame_calls',1,2,3,0,1)])
        with self.assertRaises(ValueError):analyzer.analyze(io.StringIO(text))

    def test_old_events_and_enum_ids_remain_compatible(self):
        self.assertEqual(decoder.NAMES[35:42],['gamma_result','worker_policy','worker_poll','output_call','frame_calls','frame_call_time','frame_worker_time'])
        text=decoded([('worker_policy',0,6944700,1500000,4,0),('worker_poll',1,100000,100000,0,1|8)])
        report=analyzer.analyze(io.StringIO(text))
        self.assertEqual(report['faults'],[]);self.assertEqual(report['frame_diagnostics']['complete_frames'],0)

    def test_counter_keys_and_frame_outcomes_are_instrumented(self):
        engine=(ROOT/'native/output-engine.cpp').read_text();collector=(ROOT/'tools/collect-log.m').read_text()
        for prefix in ['NVDRmSubmit','NVDRmPoll','NVDFlipQuery','NVDFlipApply']:
            self.assertIn('@"'+prefix+'"',collector)
            for suffix in ['Calls','TotalNs','MaxNs','SlowCalls','Failures','InvalidClocks']:
                self.assertIn('"'+prefix+suffix+'"',engine);self.assertIn('@"'+suffix+'"',collector)
        step=engine[engine.index('void NvdOutputEngine::step('):engine.index('IOReturn NvdOutputEngine::applyGamma(')]
        self.assertLess(step.index('submitSurface('),step.index('finishFrameDiagnostic('))
        self.assertLess(step.index('snapshot_finish(&snapshots, sourceTicket); active = false'),step.index('finishFrameDiagnostic('))
        self.assertIn('finishFrameDiagnostic(NVD_FRAME_FAULTED)',engine)

unittest.main()
