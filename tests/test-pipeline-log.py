"""Offline fixture: truthful identities, unavailable data and old-log compatibility."""
import importlib.util
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[1]
def module(name,path):
    spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
analyzer=module('pipeline_analyzer',ROOT/'tools/analyze-log.py')
decoder=module('pipeline_decoder',ROOT/'tools/decode-log.py')
class PipelineTests(unittest.TestCase):
    def rows(self):
        meta=dict(type='metadata',version=1,clock='mach_absolute_time',timebase_numer=1,timebase_denom=1,lost=0,overwritten=0)
        rows=[]
        def add(name,session,frame,tick,a=0,b=0,flags=1,result=0):
            rows.append(dict(type='event',id=str(len(rows)+1),event=name,session=str(session),head=0,frame=str(frame),tick=str(tick),value0=str(a),value1=str(b),flags=flags,result=result))
        add('transaction_begin',4,100,1000,77)
        add('transaction_source',4,100,2000,200)
        add('source_link',3,5,2500,200,4,0)
        add('transaction_end',4,100,4000,3000,0)
        add('queue_publish',3,5,5000,4)
        add('queue_coalesced',3,6,5500,5,4,9)
        add('worker_wake',3,5,6000,flags=0)
        add('prior_flip_pending',3,5,6100,4,0,17)
        add('prior_flip_wait',3,5,7100,1000,4,49)
        add('capture_gate_busy',4,201,7200,10,0,1,17)
        add('device_link',4,0,8000,0x2081,12)
        add('link_sample_context',3,5,8000,4,900)
        return meta,rows
    def run_rows(self,rows=None):
        meta,base=self.rows();return analyzer.analyze(io.StringIO('\n'.join(json.dumps(x) for x in [meta,*(base if rows is None else rows)])))
    def test_actual_links_and_domains(self):
        x=self.run_rows()['pipeline_diagnostics']
        t=x['transactions']['slowest'][0]
        self.assertEqual(t['operation'],'100');self.assertEqual(t['frame'],dict(session='3',head=0,frame='5'))
        self.assertEqual(t['wall_ms'],.003);self.assertEqual(t['entry_to_capture_ms'],.001)
        self.assertEqual(x['queue']['coalesced'][0]['dropped_frame'],'5')
        self.assertEqual(x['queue']['observed_blockers'][0]['observed_reader'],'4')
        self.assertEqual(x['prior_flip']['waited_frames'][0]['prior_accepted_frame'],'4')
        self.assertEqual(x['gate_busy'][0]['observed_path'],'service')
        self.assertEqual(x['link_requests'][0]['link_speed_code'],1)
        self.assertEqual(x['link_requests'][0]['request_age_ms'],.0009)
        self.assertEqual(self.run_rows()['faults'],[])
    def test_missing_is_not_zero(self):
        _,rows=self.rows();rows=[r for r in rows if r['event'] not in ('transaction_source','device_link','prior_flip_wait')]
        for r in rows:
            if r['event']=='capture_gate_busy':r['flags']=0
            if r['event']=='link_sample_context':r['flags']=2
            if r['event']=='queue_coalesced':r['flags']=8
        x=self.run_rows(rows)['pipeline_diagnostics']
        self.assertIsNone(x['transactions']['slowest'][0]['frame'])
        self.assertIsNone(x['queue']['coalesced'][0]['dropped_frame'])
        self.assertIsNone(x['gate_busy'][0]['observed_path'])
        self.assertIsNone(x['link_requests'][0]['request_age_ms'])
        self.assertFalse(x['link_requests'][0]['pair_complete'])
        self.assertIsNone(x['prior_flip']['wall']);self.assertEqual(x['prior_flip']['unterminated'],1)
    def test_unavailable_source_and_queue_tags_are_not_claims(self):
        _,rows=self.rows()
        for r in rows:
            if r['event'] in ('transaction_source','queue_publish'):r['flags']=0
            if r['event']=='transaction_begin':r['value0']='0'
        x=self.run_rows(rows)['pipeline_diagnostics'];t=x['transactions']['slowest'][0]
        self.assertEqual(t['transaction_id'],'0')
        self.assertIsNone(t['source_operation']);self.assertIsNone(t['frame'])
        self.assertIsNone(t['entry_to_capture_ms'])
        self.assertIsNone(x['queue']['residence']);self.assertEqual(x['queue']['observed_blockers'],[])
    def test_old_records_have_no_new_claims(self):
        self.assertNotIn('pipeline_diagnostics',self.run_rows([]))
    def test_zero_wait_requires_valid_observation(self):
        _,rows=self.rows();rows=[r for r in rows if r['event']!='prior_flip_pending']
        for r in rows:
            if r['event']=='prior_flip_wait':r.update(flags=17,value0='0')
        x=self.run_rows(rows)['pipeline_diagnostics'];self.assertEqual(x['prior_flip']['wall']['p50_ms'],0)
        self.assertEqual(x['prior_flip']['waited_frames'],[])
    def test_decoder_keeps_fixed_abi(self):
        meta,rows=self.rows()
        with tempfile.TemporaryDirectory(dir='/private/tmp') as name:
            p=Path(name)/'fixture.bin'
            data=decoder.HEADER.pack(b'NVDOLOG1',1,64,1,1,len(rows),0,0)
            for r in rows:data+=decoder.RECORD.pack(int(r['id']),int(r['tick']),int(r['session']),int(r['frame']),int(r['value0']),int(r['value1']),decoder.NAMES.index(r['event'])+1,0,r['result'],r['flags'])
            p.write_bytes(data);output=io.StringIO();decoder.decode(p,output)
            decoded=[json.loads(l) for l in output.getvalue().splitlines()][1:]
            self.assertEqual(decoded[-1]['request_age_ns'],'900')
            self.assertEqual(decoded[-3]['raw_result_domain'],'NvdBootReason')
            self.assertEqual(decoder.RECORD.size,64)
if __name__=='__main__':unittest.main()
