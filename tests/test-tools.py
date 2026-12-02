import importlib.util
import io
import json
import pathlib
import struct
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
fixture = pathlib.Path(sys.argv.pop(1))
def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / (name + '.py'))
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result); return result
decoder, analyzer = module('decode-log'), module('analyze-log')
class LogTests(unittest.TestCase):
    def decoded(self):
        stream = io.StringIO(); decoder.decode(fixture, stream); stream.seek(0); return stream
    def test_large_ids_remain_exact_strings(self):
        rows = [json.loads(line) for line in self.decoded()]
        self.assertEqual(rows[1]['id'], '9007199254740993')
    def test_known_spans_and_missing_data(self):
        r = analyzer.analyze(self.decoded())
        self.assertAlmostEqual(r['spans']['cpu_snapshot']['p50_ms'], 1.25)
        self.assertAlmostEqual(r['spans']['dma_completion']['p50_ms'], 2)
        self.assertAlmostEqual(r['spans']['fence_to_flip']['p50_ms'], .1)
        self.assertAlmostEqual(r['spans']['submit_to_scanout']['p50_ms'], 1.9)
        self.assertNotIn('source_ready', r['spans'])
        self.assertEqual(r['unmatched_ends']['source_ready'], 1)
        self.assertEqual((r['metadata']['lost'], r['metadata']['overwritten']), (3, 5))
        self.assertEqual(r['faults'][0]['event'], 'timeout')
        self.assertIsInstance(r['unmatched_start_events'], dict)
    def test_reserved_scanout_events_are_not_reported_as_lost_frames(self):
        rows = [json.loads(line) for line in self.decoded()]
        rows = [r for r in rows if r.get('event') != 'scanout_latched']
        r = analyzer.analyze(io.StringIO('\n'.join(map(json.dumps, rows))))
        self.assertIn('scanout_latched', r['unobserved_end_events'])
        self.assertEqual(r['unmatched_start_events']['flip_submit'], 1)
        self.assertNotIn('submit_to_scanout', r['spans'])
    def test_different_session_cannot_complete_span(self):
        rows = [json.loads(line) for line in self.decoded()]
        for row in rows:
            if row.get('event') == 'snapshot_end': row['session'] = '8'
        r = analyzer.analyze(io.StringIO('\n'.join(map(json.dumps, rows))))
        self.assertNotIn('cpu_snapshot', r['spans'])
    def test_truncated_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'bad'; p.write_bytes(fixture.read_bytes()[:-1])
            with self.assertRaises(ValueError): decoder.decode(p, io.StringIO())
    def test_invalid_timebase_rejected(self):
        data = bytearray(fixture.read_bytes()); struct.pack_into('<I', data, 20, 0)
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'bad'; p.write_bytes(data)
            with self.assertRaises(ValueError): decoder.decode(p, io.StringIO())
    def test_backwards_clock_rejected(self):
        rows = [json.loads(line) for line in self.decoded()]
        for row in rows:
            if row.get('event') == 'snapshot_end': row['tick'] = '1'
        with self.assertRaises(ValueError): analyzer.analyze(io.StringIO('\n'.join(map(json.dumps, rows))))
    def test_gpu_interval_requires_valid_flag(self):
        rows = [json.loads(line) for line in self.decoded()]
        fence = next(r for r in rows if r.get('event') == 'dma_fence')
        fence.update(value0='800000', value1='400000', flags=0)
        r = analyzer.analyze(io.StringIO('\n'.join(map(json.dumps, rows))))
        self.assertNotIn('gpu_device_interval', r['spans'])
        self.assertAlmostEqual(r['spans']['transfer_host_thread_cpu']['p50_ms'], .4)
        fence['flags'] = 1 << 16
        r = analyzer.analyze(io.StringIO('\n'.join(map(json.dumps, rows))))
        self.assertAlmostEqual(r['spans']['gpu_device_interval']['p50_ms'], .8)
    def test_rotated_parts_sort_by_record_id(self):
        raw = fixture.read_bytes(); fields = list(decoder.HEADER.unpack(raw[:decoder.HEADER.size]))
        records = raw[decoder.HEADER.size:]
        with tempfile.TemporaryDirectory() as d:
            folder = pathlib.Path(d)
            for name, start, end in [('trace-3.bin', 0, 4), ('trace-0.bin', 4, 9)]:
                fields[5] = end - start
                (folder / name).write_bytes(decoder.HEADER.pack(*fields) + records[start*64:end*64])
            output = io.StringIO(); decoder.decode_directory(folder, output)
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(rows[0]['parts'], 2)
            expected = list(map(json.loads, self.decoded()))[1:]
            self.assertEqual([r['id'] for r in rows[1:]], [r['id'] for r in expected])
    def test_native_dma_accounting_is_not_reported_as_zero_cpu(self):
        rows = [json.loads(line) for line in self.decoded()]
        fence = next(r for r in rows if r.get('event') == 'dma_fence')
        fence.update(value0='2000000', value1='0', flags=1 << 17)
        result = analyzer.analyze(io.StringIO('\n'.join(map(json.dumps, rows))))
        self.assertNotIn('transfer_host_thread_cpu', result['spans'])
        self.assertNotIn('gpu_device_interval', result['spans'])
        self.assertIn('dma_completion', result['spans'])
if __name__ == '__main__': unittest.main()
