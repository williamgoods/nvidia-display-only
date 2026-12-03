"""Worker diagnostics preserve raw errors and identify biased callback samples."""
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

class SchedulingLogTests(unittest.TestCase):
    def test_fields_failure_domain_and_sampling(self):
        events=[('worker_policy',6944700,1500000,4,0),
                ('worker_poll',100000,9100000,0,1|4),
                ('worker_poll',250000,250000,0,2|8),
                ('worker_poll',100000,0,-536870198,1|16)]
        records=[decoder.RECORD.pack(i,i*1000,3,17,a,b,decoder.NAMES.index(name)+1,0,result,flags)
                 for i,(name,a,b,result,flags) in enumerate(events,1)]
        with tempfile.TemporaryDirectory(prefix='nvd-worker-log-',dir='/private/tmp') as folder:
            path=Path(folder)/'fixture.bin'
            path.write_bytes(decoder.HEADER.pack(b'NVDOLOG1',1,64,4,1,len(records),0,0)+b''.join(records))
            stream=io.StringIO();decoder.decode(path,stream)
        rows=[json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertFalse(rows[1]['policy_accepted']);self.assertEqual(rows[1]['requested_period_ns'],'6944700')
        self.assertEqual(rows[2]['lateness_ns'],'9000000');self.assertTrue(rows[2]['late'])
        self.assertEqual(rows[3]['poll_reason'],'flip');self.assertTrue(rows[3]['sampled'])
        self.assertIsNone(rows[4]['observed_delay_ns']);self.assertIsNone(rows[4]['lateness_ns'])
        report=analyzer.analyze(io.StringIO(stream.getvalue()));worker=report['worker_scheduling']
        self.assertEqual(worker['last_policy']['raw_result'],4)
        self.assertEqual((worker['recorded_callbacks'],worker['recorded_late_callbacks'],worker['recorded_sampled_callbacks'],worker['timer_arm_failures']),(2,1,1,1))
        self.assertIn('biased',worker['limitation']);self.assertEqual(len(report['faults']),1)
        self.assertEqual(report['spans']['recorded_worker_poll_lateness']['max_ms'],9)
        self.assertNotIn('gpu_device_interval',report['spans'])

    def test_collector_records_counter_snapshots_and_old_enum_ids(self):
        engine=(ROOT/'native/output-engine.cpp').read_text()
        collector=(ROOT/'tools/collect-log.m').read_text()
        for key in ('NVDWorkerPolicyResult','NVDWorkerPeriodNs','NVDWorkerBudgetNs','NVDWorkerTimerWorkLoop',
                    'NVDPollArms','NVDPollCallbacks','NVDPollCancelled','NVDPollLateCallbacks','NVDPollMaxLatenessNs','NVDReadyKicks'):
            self.assertIn('"'+key+'"',engine);self.assertIn('@"'+key+'"',collector)
        self.assertIn('metadata[@"displayTimingAfter"] = displayTiming()',collector)
        self.assertEqual(decoder.NAMES[26],'windowserver_state');self.assertEqual(decoder.NAMES[35],'gamma_result')
        self.assertEqual(decoder.NAMES[36:38],['worker_policy','worker_poll'])
        self.assertEqual(decoder.NAMES[38:42],['output_call','frame_calls','frame_call_time','frame_worker_time'])

unittest.main()
