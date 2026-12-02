"""Resolve call/string references in the process-private framework inspection copy."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('machofn', ROOT / 'build/legacy/userland/machofn.py')
machofn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(machofn)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('pattern')
    args = parser.parse_args()
    slide = json.loads(args.binary.with_suffix('.json').read_text())['slide']

    class Image(machofn.Img):
        def ptr(self, address):
            raw = self.rd(address, 8)
            return struct.unpack('<Q', raw)[0] - slide if raw else None

    image = Image(args.binary)
    listing = args.binary.with_suffix('.disasm.txt')
    if not listing.exists():
        text = subprocess.check_output(['xcrun', 'otool', '-tvV', args.binary], text=True)
        with listing.open('x') as stream:
            stream.write(text)
    rx = re.compile(args.pattern)
    for name, body in machofn.functions(listing):
        if rx.search(name):
            print(name, 'instructions', len(body))
            for note in machofn.notes(image, body):
                print(' ', note)
