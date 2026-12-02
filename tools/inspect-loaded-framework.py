"""Save an inspection-only Mach-O from a framework loaded in this process.

Reads only this diagnostic process, not WindowServer or another task. The shared
cache's string table is compacted; the result is never suitable for installation.
"""
import argparse
import ctypes
import json
from pathlib import Path
import struct


def inspect(path, output):
    assert not output.exists()
    ctypes.CDLL(path)
    dyld = ctypes.CDLL(None)
    dyld._dyld_image_count.restype = ctypes.c_uint32
    for name, restype in (('_dyld_get_image_name', ctypes.c_char_p),
                           ('_dyld_get_image_header', ctypes.c_void_p),
                           ('_dyld_get_image_vmaddr_slide', ctypes.c_int64)):
        function = getattr(dyld, name)
        function.argtypes = [ctypes.c_uint32]
        function.restype = restype
    matches = [i for i in range(dyld._dyld_image_count())
               if Path(dyld._dyld_get_image_name(i).decode()).name == Path(path).name]
    assert len(matches) == 1
    index = matches[0]
    address = dyld._dyld_get_image_header(index)
    slide = dyld._dyld_get_image_vmaddr_slide(index)
    header = ctypes.string_at(address, 32)
    data = bytearray(header + ctypes.string_at(address + 32, struct.unpack_from('<I', header, 20)[0]))
    commands = []
    position = 32
    for _ in range(struct.unpack_from('<I', header, 16)[0]):
        kind, size = struct.unpack_from('<II', data, position)
        commands.append((kind, position, size))
        position += size
    segments = [(position, *struct.unpack_from('<QQQQ', data, position + 24))
                for kind, position, _ in commands if kind == 0x19]
    link = next(segment for segment in segments
                if data[segment[0] + 8:segment[0] + 24].split(b'\0')[0] == b'__LINKEDIT')
    link_base = link[1] + slide - link[3]
    result = bytearray(data)
    for position, vmaddr, _, fileoff, filesize in segments:
        if position == link[0]:
            continue
        assert filesize < 32 * 1024 * 1024
        start = (len(result) + 4095) & ~4095 if fileoff else 0
        payload = ctypes.string_at(vmaddr + slide, filesize)
        if start:
            result.extend(b'\0' * (start - len(result)))
            result.extend(payload)
        else:
            result = bytearray(payload)
        struct.pack_into('<Q', data, position + 40, start)
        section = position + 72
        for _ in range(struct.unpack_from('<I', data, position + 64)[0]):
            original = struct.unpack_from('<I', data, section + 48)[0]
            if original:
                assert fileoff <= original < fileoff + filesize
                struct.pack_into('<I', data, section + 48, start + original - fileoff)
            section += 80
    link_start = (len(result) + 4095) & ~4095
    result.extend(b'\0' * (link_start - len(result)))

    def append(payload):
        offset = len(result)
        result.extend(payload)
        return offset

    for kind, position, _ in commands:
        if kind == 2:
            symoff, count, stroff, _ = struct.unpack_from('<IIII', data, position + 8)
            symbols = bytearray(ctypes.string_at(link_base + symoff, count * 16))
            strings = bytearray(b'\0')
            for symbol in range(count):
                original = struct.unpack_from('<I', symbols, symbol * 16)[0]
                name = ctypes.string_at(link_base + stroff + original)
                struct.pack_into('<I', symbols, symbol * 16, len(strings))
                strings.extend(name + b'\0')
            struct.pack_into('<IIII', data, position + 8, append(symbols), count,
                             append(strings), len(strings))
        elif kind == 0xb:
            for field, width in ((32, 8), (40, 56), (48, 4), (56, 4), (64, 8), (72, 8)):
                original, count = struct.unpack_from('<II', data, position + field)
                assert count * width < 4 * 1024 * 1024
                if count:
                    struct.pack_into('<I', data, position + field,
                                     append(ctypes.string_at(link_base + original, count * width)))
                else:
                    struct.pack_into('<I', data, position + field, 0)
        elif kind in (0x26, 0x29, 0x80000033):
            original, size = struct.unpack_from('<II', data, position + 8)
            assert size < 4 * 1024 * 1024
            if size:
                struct.pack_into('<I', data, position + 8,
                                 append(ctypes.string_at(link_base + original, size)))
            else:
                struct.pack_into('<I', data, position + 8, 0)
        elif kind in (0x1d, 0x80000034):
            struct.pack_into('<II', data, position + 8, 0, 0)
        elif kind in (0x22, 0x80000022):
            for field in (8, 16, 24, 32, 40):
                original, size = struct.unpack_from('<II', data, position + field)
                assert size < 4 * 1024 * 1024
                if size:
                    struct.pack_into('<I', data, position + field,
                                     append(ctypes.string_at(link_base + original, size)))
                else:
                    struct.pack_into('<I', data, position + field, 0)
    struct.pack_into('<QQ', data, link[0] + 40, link_start, len(result) - link_start)
    result[:len(data)] = data
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('xb') as stream:
        stream.write(result)
    with output.with_suffix('.json').open('x') as stream:
        json.dump(dict(source=path, slide=slide, output=str(output),
                       note='Process-private inspection copy, not an installable dylib.'), stream, indent=2)
    print(output, 'slide', hex(slide), 'bytes', len(result))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('framework')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    inspect(args.framework, args.output)
