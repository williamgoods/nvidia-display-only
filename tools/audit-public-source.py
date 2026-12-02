"""Scan exactly the Git index without printing matched secrets or private values.

This is a bounded pre-publication check, not proof that no sensitive data exists.
Review provenance, licensing and any flagged content separately before pushing.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    'private-key': r'-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----',
    'github-token': r'(?:github_pat_[A-Za-z0-9_]{30,}|gh[pousr]_[A-Za-z0-9]{30,})',
    'cloud-access-key': r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b',
    'slack-token': r'xox[baprs]-[A-Za-z0-9-]{20,}',
    'api-secret': r'\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}',
    'credential-url': r'https?://[^\s/:]+:[^\s/@]+@',
    'secret-assignment': r'''(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|client[_-]?secret)\b\s*[:=]\s*["'][A-Za-z0-9_+/=-]{20,}["']''',
    'user-home-path': r'/Users/(?!Shared(?:/|\b))[A-Za-z0-9_.-]+(?:/|\b)',
    'linux-user-home-path': r'/home/[A-Za-z0-9_.-]+(?:/|\b)',
    'hardware-uuid': r'''IOPlatformUUID["'\s:=]+[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}''',
    'hardware-serial': r'''IOPlatformSerialNumber["'\s:=]+[A-Za-z0-9]{8,}''',
}
FORBIDDEN_SUFFIXES = {'.log', '.jsonl', '.bin', '.kc', '.a', '.o', '.dylib', '.zip', '.dmg', '.pyc', '.command'}


def audit(private_terms=()):
    names = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '-z']).split(b'\0')
    findings, reviewed, total_bytes, largest = [], 0, 0, 0
    for raw in names:
        if not raw:
            continue
        name = raw.decode('utf-8')
        path = Path(name)
        row = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '-s', '--', name], text=True)
        if not row.startswith(('100644 ', '100755 ')):
            findings.append(dict(file=name, rule='non-regular-index-entry'))
            continue
        data = subprocess.check_output(['git', '-C', str(ROOT), 'show', ':' + name])
        reviewed += 1; total_bytes += len(data); largest = max(largest, len(data))
        if len(data) >= 100_000_000:
            findings.append(dict(file=name, rule='github-file-size-limit'))
        if path.suffix.lower() in FORBIDDEN_SUFFIXES or any(p in ('out', '__pycache__', '.DS_Store') or p.endswith('.kext') for p in path.parts):
            findings.append(dict(file=name, rule='non-source-or-private-artifact'))
        if b'\0' in data:
            findings.append(dict(file=name, rule='binary-content'))
            continue
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            findings.append(dict(file=name, rule='non-utf8-review-required'))
            continue
        for label, pattern in PATTERNS.items():
            for match in re.finditer(pattern, text):
                findings.append(dict(file=name, line=text.count('\n', 0, match.start()) + 1, rule=label))
        for term in private_terms:
            if term and term.casefold() in text.casefold():
                findings.append(dict(file=name, rule='private-term'))
        if name == 'baseline.json':
            baseline = json.loads(text)
            if not baseline.get('fixtureOnly') or baseline.get('testUid') != 0 or any(r.get('sha256') != 'fixture-only' for r in baseline['targets'].values()):
                findings.append(dict(file=name, rule='real-machine-baseline'))
    return dict(scope='staged/index blobs only; no original history imported', files=reviewed,
                bytes=total_bytes, largestFileBytes=largest, findings=findings,
                limitations='Pattern checks do not prove absence of all secrets or establish licensing rights.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-term', action='append', default=[], help='local-only term; not printed or saved')
    args = parser.parse_args()
    result = audit(args.private_term)
    print(json.dumps(result, indent=2))
    sys.exit(bool(result['findings']))
