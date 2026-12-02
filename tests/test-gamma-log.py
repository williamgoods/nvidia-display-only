"""Keep Gamma event ABI append-only and raw result domains distinct."""
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[1]
def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/'tools'/(name+'.py'))
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod
decoder=load('decode-log');analyzer=load('analyze-log')
class GammaLogTests(unittest.TestCase):
    def test_enum_names_append_only(self):
        text=(ROOT/'include/display_log.h').read_text().split('enum NvdEvent {',1)[1].split('};',1)[0]
        names=re.findall(r'NVD_[A-Z_]+',text)
        self.assertEqual([n[4:].lower() for n in names],decoder.NAMES)
        self.assertEqual(decoder.NAMES[26],'windowserver_state')
    def test_color_schema_and_completion_span(self):
        events=[('gamma_request',1,3|(16<<32),256,0,1),('gamma_saved',1,0,0,0,2),
                ('gamma_submit',1,1,0,0,256),('gamma_latched',1,1,1,0,0),
                ('gamma_submit',2,0,(1<<64)-1,-536870198,0)]
        rows=[]
        for i,(name,gen,a,b,result,flags) in enumerate(events,1):
            rows.append(decoder.RECORD.pack(i,i*1000000,0,gen,a,b,decoder.NAMES.index(name)+1,3,result,flags))
        with tempfile.TemporaryDirectory(prefix='nvd-gamma-log-',dir='/private/tmp') as d:
            path=Path(d)/'fixture.bin';path.write_bytes(decoder.HEADER.pack(b'NVDOLOG1',1,64,1,1,len(rows),0,0)+b''.join(rows))
            stream=io.StringIO();decoder.decode(path,stream)
            decoded=[json.loads(x) for x in stream.getvalue().splitlines()]
        self.assertEqual((decoded[1]['channels'],decoded[1]['width'],decoded[1]['entries']),(3,16,256))
        self.assertTrue(decoded[2]['deferred']);self.assertTrue(decoded[3]['raw_apply_ok'])
        self.assertFalse(decoded[5]['raw_apply_ok']);self.assertEqual(decoded[5]['raw_flip_result'],-1)
        result=analyzer.analyze(io.StringIO(stream.getvalue()))
        self.assertEqual(result['gamma']['last_observed_completed_generation'],'1')
        self.assertEqual(result['gamma']['deferred_requests'],1)
        self.assertEqual(result['spans']['gamma_commit_to_latch_observation']['p50_ms'],1)
        self.assertEqual(len(result['faults']),1) # True KAPI bool is NOT an IOReturn failure.
unittest.main()
