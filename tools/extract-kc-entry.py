"""Extract a read-only inspection copy of one local kernel-collection entry."""
import argparse
import hashlib
import json
from pathlib import Path
import struct


def commands(data, base=0):
    assert struct.unpack_from('<I', data, base)[0] == 0xfeedfacf
    offset = base + 32
    for _ in range(struct.unpack_from('<I', data, base + 16)[0]):
        kind, size = struct.unpack_from('<II', data, offset)
        assert size >= 8
        yield kind, offset, size
        offset += size


def extract(source, entry, destination):
    assert not destination.exists()
    data = source.read_bytes()
    offset = None
    for kind, position, size in commands(data):
        if kind == 0x80000035 and data[position + 32:position + size].split(b'\0')[0].decode() == entry:
            offset = struct.unpack_from('<Q', data, position + 16)[0]
    assert offset is not None, 'No matching fileset entry'
    end = offset
    for kind, position, _ in commands(data, offset):
        if kind == 0x19:
            fileoff, filesize = struct.unpack_from('<QQ', data, position + 40)
            if filesize:
                assert fileoff >= offset
                end = max(end, fileoff + filesize)
        elif kind in (0x1d, 0x26, 0x29, 0x2b, 0x2e, 0x80000034):
            fileoff, filesize = struct.unpack_from('<II', data, position + 8)
            if filesize:
                assert fileoff >= offset
                end = max(end, fileoff + filesize)
    result = bytearray(data[offset:end])
    for kind, position, _ in commands(result):
        if kind == 0x19:
            fileoff, filesize = struct.unpack_from('<QQ', result, position + 40)
            if filesize:
                struct.pack_into('<Q', result, position + 40, fileoff - offset)
            section = position + 72
            for _ in range(struct.unpack_from('<I', result, position + 64)[0]):
                fileoff = struct.unpack_from('<I', result, section + 48)[0]
                if fileoff:
                    assert fileoff >= offset
                    struct.pack_into('<I', result, section + 48, fileoff - offset)
                section += 80
        elif kind == 2:
            for field in (8, 16):
                value = struct.unpack_from('<I', result, position + field)[0]
                assert value >= offset
                struct.pack_into('<I', result, position + field, value - offset)
        elif kind == 0xb:
            for field in (32, 40, 48, 56, 64, 72):
                value = struct.unpack_from('<I', result, position + field)[0]
                if value:
                    assert value >= offset
                    struct.pack_into('<I', result, position + field, value - offset)
        elif kind in (0x1d, 0x26, 0x29, 0x2b, 0x2e, 0x80000034):
            value = struct.unpack_from('<I', result, position + 8)[0]
            if value:
                assert value >= offset
                struct.pack_into('<I', result, position + 8, value - offset)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb') as output:
        output.write(result)
    print(json.dumps(dict(source=str(source), sourceSha256=hashlib.sha256(data).hexdigest(),
                          entry=entry, output=str(destination),
                          note='File offsets rebased for inspection only; never install this copy.'), indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('entry')
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    extract(args.source, args.entry, args.destination)
