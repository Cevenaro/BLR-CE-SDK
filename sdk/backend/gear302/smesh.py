"""Static mesh data: 893 to 841, and the material reference of every element."""
import struct


def convert(tail, version):
    """(841 data, [offset of each element's material reference], [inline bulk headers])."""
    u = struct.unpack_from
    pos = 28 + 4 + 24
    for _ in range(2):
        size, count = u('<ii', tail, pos)
        pos += 8 + size * count
    pos += 4
    data = bytearray(tail[:pos] + tail[pos + 4:-8]) if version > 841 else bytearray(tail)
    pos += 12
    lods, = u('<i', data, pos)
    pos += 4
    mats, rels = [], []
    for _ in range(lods):
        flags, _, size, _ = u('<IIII', data, pos)
        if not flags & 0x21:
            rels.append(pos)
            pos += size
        pos += 16
        count, = u('<i', data, pos)
        pos += 4
        for _ in range(count):
            mats.append(pos)
            pos += 36
            n, = u('<i', data, pos)
            pos += 4 + 8 * n + 1
        size, count = u('<II', data, pos + 8)
        pos += 16 + size * count
        size, count = u('<II', data, pos + 16)
        pos += 24 + size * count
        colours, = u('<I', data, pos + 4)
        pos += 8
        if colours:
            size, count = u('<II', data, pos)
            pos += 8 + size * count
        pos += 4
        for _ in range(3):
            size, count = u('<II', data, pos)
            pos += 8 + size * count
    return data, mats, rels
