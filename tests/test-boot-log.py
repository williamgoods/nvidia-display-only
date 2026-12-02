import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('boot_log', ROOT / 'tools/analyze-boot-log.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def row(**values):
    fields = dict(op='9007199254740993', tick='11', stage='prepare', phase='return', domain='ior',
                  result='0xe00002be', reason='memory-prepare', object='42', related='7', a='0', b='0', suppressed='0')
    fields.update(values)
    return '2026-12-02 14:00:00.001 kernel: NVDisplayOnly: diag v=1 ' + ' '.join(k+'='+v for k,v in fields.items())


class BootLogTests(unittest.TestCase):
    def test_real_result_and_large_identity(self):
        report = module.analyze([row()])
        self.assertEqual(report['observedFailures'][0]['result'], '0xe00002be')
        self.assertEqual(report['observedFailures'][0]['op'], '9007199254740993')
        self.assertFalse(report['internalTransactionBeginEndReturnCodesCovered'])

    def test_bool_presence_are_not_ioreturn(self):
        report = module.analyze([row(domain='bool', result='0x0'), row(domain='presence', result='0x0')])
        self.assertEqual([r['domain'] for r in report['observedFailures']], ['bool', 'presence'])

    def test_success_and_enter_not_failure(self):
        report = module.analyze([row(result='0x0'), row(phase='enter', domain='none', result='0x0'), row(domain='bool', result='0x1')])
        self.assertEqual(report['observedFailures'], [])

    def test_missing_records_and_cap_are_explicit(self):
        report = module.analyze(['NVDisplayOnly: diag-limit v=1 emitted=2048', row(suppressed='400')])
        self.assertTrue(report['globalLimitReached'])
        self.assertTrue(report['logAbsenceIsNotProofOfNonExecution'])
        self.assertEqual(report['maxReportedSuppressed'], 400)

    def test_old_log_is_not_enhanced_coverage(self):
        report = module.analyze(['Fallback GPU Display Pipe transaction submission failed'])
        self.assertFalse(report['hasEnhancedBreadcrumbs'])
        self.assertEqual(report['legacyObservations']['fallbackSubmissionFailures'], 1)

    def test_duplicate_breadcrumbs_are_not_double_counted(self):
        self.assertEqual(module.analyze([row(), row()])['observedBreadcrumbs'], 1)

    def test_malformed_record_rejected(self):
        for line in [row(domain='bool', result='0xe00002be'), row(op='-1'), row(result='0x100000000'), row()+' extra=1']:
            with self.assertRaises(ValueError):
                module.analyze([line])


if __name__ == '__main__':
    unittest.main()
