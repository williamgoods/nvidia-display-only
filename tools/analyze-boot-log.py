"""Summarize sampled native boot breadcrumbs; absence is never proof of execution failure.

Use logs scoped to one boot. Bool/presence failures are not converted to IOReturns.
This tool never accesses a driver, changes settings, or writes an input file.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

PATTERN = re.compile(r'NVDisplayOnly: diag v=1 (.*)$')
REQUIRED = {'op', 'tick', 'stage', 'phase', 'domain', 'result', 'reason',
            'object', 'related', 'a', 'b', 'suppressed'}


def analyze(lines):
    rows, failures, stages, seen = [], [], Counter(), set()
    cap = False
    legacy = Counter()
    for line in lines:
        if 'diag-limit v=1 emitted=2048' in line:
            cap = True
        for label, text in [('fallbackSubmissionFailures', 'Fallback GPU Display Pipe transaction submission failed'),
                            ('firstDesktopTransaction', 'first desktop transaction reached native framebuffer'),
                            ('firstDesktopFlip', 'first native desktop flip accepted')]:
            if text in line:
                legacy[label] += 1
        match = PATTERN.search(line.rstrip())
        if not match:
            continue
        fields = dict(re.findall(r'(\w+)=([^\s]+)', match[1]))
        if set(fields) != REQUIRED:
            raise ValueError('Malformed breadcrumb fields')
        if fields['domain'] not in ('none', 'bool', 'ior', 'presence') or fields['phase'] not in ('enter', 'return'):
            raise ValueError('Unknown breadcrumb result domain/phase')
        for key in ('op', 'tick', 'object', 'related', 'a', 'b', 'suppressed'):
            if not fields[key].isdecimal():
                raise ValueError('Invalid unsigned integer: ' + key)
        if not re.fullmatch(r'0x[0-9a-fA-F]{1,8}', fields['result']):
            raise ValueError('Invalid raw result')
        # Preserve 64-bit identifiers as strings, including in JSON consumers.
        identity = tuple(fields[key] for key in sorted(REQUIRED))
        if identity in seen:
            continue
        seen.add(identity)
        result = int(fields['result'], 16)
        if fields['domain'] in ('bool', 'presence') and result not in (0, 1):
            raise ValueError('Non-boolean result in boolean domain')
        fields['failed'] = fields['phase'] == 'return' and (
            (fields['domain'] == 'ior' and result != 0) or
            (fields['domain'] in ('bool', 'presence') and result == 0))
        rows.append(fields)
        stages[fields['stage'] + ':' + fields['phase']] += 1
        if fields['failed']:
            failures.append(fields)
    return dict(hasEnhancedBreadcrumbs=bool(rows), observedBreadcrumbs=len(rows),
                sampledRecordsAreNotCallCounts=True, logAbsenceIsNotProofOfNonExecution=True,
                internalTransactionBeginEndReturnCodesCovered=False,
                requiresSingleBootInput=True, globalLimitReached=cap,
                maxReportedSuppressed=max((int(r['suppressed']) for r in rows), default=0),
                observedStages=dict(stages), observedFailures=failures,
                legacyObservations=dict(legacy))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    args = parser.parse_args()
    try:
        with args.log.open() as stream:
            json.dump(analyze(stream), sys.stdout, indent=2)
        print()
    except ValueError as error:
        parser.error(str(error))
