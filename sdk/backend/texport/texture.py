"""Texture2D exports: parse (841 and 893), transcode 893 to 841, copy streamed mips into a new .tfc, and decode mips
for a preview."""
from __future__ import annotations

import gzip
import hashlib
import json
import mmap
import os
import struct
import uuid
from dataclasses import dataclass

try:
    import numpy as np
except ImportError:
    np = None

from .upk import Export, Package, Prop, read_chunk_bytes

# 893 appends cached mobile mips (ATITC, ETC, Flash) after CachedPVRTCMips.
MOBILE_TAIL_893 = 28
BULK_SEPARATE, BULK_LZO, BULK_UNUSED = 0x01, 0x10, 0x20
# The LODBias of the 1.40 texture groups at the highest texture quality. The 1.40 cooker leaves out LODBias - 1 mips,
# the 3.02 cooker LODBias mips. The engine draws a requested mip that has no data in black.
MAX_QUALITY_LOD_BIAS = -1
MIPS_DROPPED = 'first mips dropped'
STOCK_MIPS_NAME = 'mips140.json.gz'


@dataclass
class Mip:
    flags: int
    count: int
    size: int
    offset: int
    width: int
    height: int
    payload: bytes | None     # inline payload, None when stored in a .tfc or unused
    tfc: str | None = None    # path of the .tfc, None for the .tfc of the texture


@dataclass
class Texture:
    props: list
    source_art: tuple          # (flags, count, size, offset, payload or None)
    mips: list
    tfc_guid: bytes
    rest: bytes                # CachedPVRTCMips count (841), plus the mobile tail in 893

    def prop(self, name):
        return next((p for p in self.props if p.name == name), None)


def parse(pkg: Package, e: Export) -> Texture:
    prefix, props, tail = pkg.split(e)
    o = 0

    def bulk():
        nonlocal o
        f, c, s, off = struct.unpack_from('<Iiii', tail, o)
        o += 16
        payload = None
        if not f & (BULK_SEPARATE | BULK_UNUSED):
            payload = tail[o:o + max(s, 0)]
            o += len(payload)
        return f, c, s, off, payload
    src = bulk()
    n, = struct.unpack_from('<i', tail, o)
    o += 4
    mips = []
    for _ in range(n):
        f, c, s, off, payload = bulk()
        w, h = struct.unpack_from('<ii', tail, o)
        o += 8
        mips.append(Mip(f, c, s, off, w, h, payload))
    guid = tail[o:o + 16]
    o += 16
    return Texture(props, src, mips, guid, tail[o:])


def name_value(pkg: Package, prop: Prop | None) -> str | None:
    if prop is None:
        return None
    if prop.type == 'NameProperty' or (prop.type == 'ByteProperty' and len(prop.value) == 8):
        return pkg.fname(prop.value, 0)[0]
    return None


def info(pkg: Package, e: Export) -> dict:
    t = parse(pkg, e)
    out = {'format': name_value(pkg, t.prop('Format')) or 'PF_A8R8G8B8',
           'tfc': name_value(pkg, t.prop('TextureFileCacheName')),
           'mips': len(t.mips), 'size': (t.mips[0].width, t.mips[0].height) if t.mips else (0, 0),
           'streamed': sum(1 for m in t.mips if m.flags & BULK_SEPARATE),
           'lod_group': name_value(pkg, t.prop('LODGroup')),
           'compression': name_value(pkg, t.prop('CompressionSettings')),
           'srgb': next((p.bool for p in t.props if p.name == 'SRGB'), True)}
    return out


def drop_large_mips(t: Texture, max_size: int):
    n = 0
    while n < len(t.mips) - 1 and max(t.mips[n].width, t.mips[n].height) > max_size:
        n += 1
    if n:
        drop_mips(t, n)


def drop_mips(t: Texture, n: int):
    t.mips = t.mips[n:]
    for p in t.props:
        if p.name in ('SizeX', 'SizeY'):
            p.value = struct.pack('<i', t.mips[0].width if p.name == 'SizeX' else t.mips[0].height)
        elif p.name in ('MipTailBaseIdx', 'FirstResourceMemMip'):
            p.value = struct.pack('<i', max(0, struct.unpack('<i', p.value)[0] - n))


def int_prop(t: Texture, name: str) -> int:
    p = t.prop(name)
    return struct.unpack('<i', p.value)[0] if p else 0


def left_out_mips(t: Texture) -> int:
    n = 0
    while n < len(t.mips) and t.mips[n].flags & BULK_UNUSED:
        n += 1
    return n


def inline_digest(t: Texture) -> str:
    return hashlib.md5(b''.join(bytes(m.payload) for m in t.mips if m.payload is not None)).hexdigest()


class StockMips:
    """The mips of the stock 1.40 textures that have an LODBias, by texture path."""

    def __init__(self, live_dir: str, path: str):
        self.live = live_dir
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            self.index = json.load(f)

    @staticmethod
    def build(live_dir: str, path: str, log=print):
        index = {}
        for root in ('CookedPCConsole', os.path.join('DLC', 'PCConsole')):
            for folder, _, names in os.walk(os.path.join(live_dir, 'FoxGame', root)):
                for f in sorted(names):
                    if not f.lower().endswith('.upk') or 'ShaderCache' in f or f.startswith('GuidCache'):
                        continue
                    try:
                        pkg = Package.load(os.path.join(folder, f), bulk=False)
                    except Exception as ex:  # noqa: BLE001
                        log('skip %s: %s' % (f, ex))
                        continue
                    for i, e in enumerate(pkg.exports, 1):
                        if pkg.class_of(e) == 'Texture2D' and not e.name.startswith('Default__'):
                            StockMips._add(index, live_dir, folder, pkg, i, e)
        with gzip.open(path, 'wt', encoding='utf-8') as f:
            json.dump(index, f)

    @staticmethod
    def _add(index, live_dir, folder, pkg, i, e):
        t = parse(pkg, e)
        name = name_value(pkg, t.prop('TextureFileCacheName'))
        # Ported bundles name their caches *_V302.
        if int_prop(t, 'LODBias') <= 0 or not name or name.endswith('_V302'):
            return
        tfc = next((p for p in (os.path.join(folder, name + '.tfc'),
                                os.path.join(live_dir, 'FoxGame', 'CookedPCConsole', name + '.tfc')) if os.path.exists(p)), None)
        old = index.get(pkg.path_of(i))
        if tfc and (old is None or left_out_mips(t) < old['left_out']):
            index[pkg.path_of(i)] = {'tfc': os.path.relpath(tfc, live_dir), 'left_out': left_out_mips(t),
                                     'inline': inline_digest(t),
                                     'mips': [[m.flags, m.count, m.size, m.offset, m.width, m.height] for m in t.mips]}

    def fill(self, t: Texture, path: str, tfc_path: str | None) -> bool:
        """Points the left out mips of `t` at the stock copy of the same texture. False: no stock copy has the same
        image with more mips."""
        row = self.index.get(path)
        n = left_out_mips(t)
        if row is None or row['left_out'] >= n or len(row['mips']) != len(t.mips) or row['inline'] != inline_digest(t):
            return False
        stock = os.path.join(self.live, row['tfc'])
        for m, (flags, count, size, offset, w, h) in zip(t.mips[n:], row['mips'][n:]):
            if (m.flags, m.count, m.size, m.width, m.height) != (flags, count, size, w, h):
                return False
            if m.flags & BULK_SEPARATE and read_at(tfc_path, m.offset, m.size) != read_at(stock, offset, size):
                return False
        for k in range(row['left_out'], n):
            flags, count, size, offset, w, h = row['mips'][k]
            t.mips[k] = Mip(flags, count, size, offset, w, h, None, stock)
        return True


def find_tfc(folders, name: str) -> str:
    """The file of a texture file cache in one folder or in the first of several folders that has it."""
    folders = [folders] if isinstance(folders, str) else folders
    for d in folders:
        path = os.path.join(d, name + '.tfc')
        if os.path.exists(path):
            return path
    raise ValueError('there is no texture file cache %s.tfc' % name)


def read_at(path: str, offset: int, size: int) -> bytes:
    with open(path, 'rb') as f:
        f.seek(offset)
        return f.read(size)


def complete_mips(t: Texture, path: str, tfc_path: str | None, stock: StockMips | None) -> str | None:
    """Gives `t` every mip that the highest 1.40 texture quality requests: from the stock copy of the texture, or else
    by making the largest mip with data the first one, with the same mip at each lower quality."""
    n = left_out_mips(t)
    allowed = max(0, int_prop(t, 'LODBias') + MAX_QUALITY_LOD_BIAS)
    if n <= allowed or n == len(t.mips):
        return None
    if stock is not None and stock.fill(t, path, tfc_path) and left_out_mips(t) <= allowed:
        return 'mips from 1.40'
    drop_left_out_mips(t)
    return MIPS_DROPPED


def drop_left_out_mips(t: Texture) -> int:
    """Makes the largest mip with data the first one, with the same mip at each quality. Returns the number of dropped mips."""
    n = left_out_mips(t)
    if n:
        drop_mips(t, n)
        bias = int_prop(t, 'LODBias') - n
        p = t.prop('LODBias')
        if p:
            p.value = struct.pack('<i', bias)
        else:
            t.props.append(Prop('LODBias', 'IntProperty', 0, struct.pack('<i', bias)))
    return n


class TfcWriter:
    """Collects streamed mip payloads, still LZO compressed, into one new .tfc."""

    def __init__(self, name: str):
        self.name = name
        self.guid = uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.tfc.' + name).bytes
        self.buf = bytearray()
        self._seen = {}
        self._sources = {}

    def _source(self, path: str) -> mmap.mmap:
        if path not in self._sources:
            with open(path, 'rb') as f:
                self._sources[path] = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        return self._sources[path]

    def add(self, src_path: str, offset: int, size: int) -> int:
        key = (src_path, offset, size)
        if key in self._seen:
            return self._seen[key]
        data = self._source(src_path)
        if offset < 0 or offset + size > len(data):
            raise ValueError('%s holds no %d bytes at %d' % (src_path, size, offset))
        while len(self.buf) % 4:
            self.buf.append(0)
        at = len(self.buf)
        self.buf += data[offset:offset + size]
        self._seen[key] = at
        return at

    def save(self, path: str):
        with open(path, 'wb') as f:
            f.write(self.buf)


def transcode(src: Package, e: Export, dst: Package, tfc_dir: str, tfc: TfcWriter | None, schema=None,
              warnings: list | None = None, max_size: int = 0, path: str = '',
              stock: StockMips | None = None) -> tuple[bytes, list[int]]:
    """841 data and inline bulk header offsets for a Texture2D of `src` (841 or 893), written into `dst`'s names.
    `max_size` leaves out the mips that are larger. `path` and `stock`: see complete_mips."""
    t = parse(src, e)
    warnings = warnings if warnings is not None else []
    tfc_name = name_value(src, t.prop('TextureFileCacheName'))
    tfc_path = os.path.join(tfc_dir, tfc_name + '.tfc') if tfc_name else None
    complete_mips(t, path, tfc_path, stock)
    if max_size:
        drop_large_mips(t, max_size)
    props = []
    for p in t.props:
        if schema is not None and not schema.has_prop('Texture2D', p.name):
            warnings.append('%s: 1.40 does not have the property %s. The port removes the property.' % (e.name, p.name))
            continue
        if p.type == 'ByteProperty' and len(p.value) == 8:
            val = src.fname(p.value, 0)[0]
            if schema is not None and not schema.has_enum_value(val):
                warnings.append('%s: %s = %s is not a 1.40 enum value' % (e.name, p.name, val))
            p = Prop(p.name, p.type, p.index, struct.pack('<ii', dst.name(val), 0), p.sub)
        elif p.type == 'NameProperty':
            val = src.fname(p.value, 0)[0]
            p = Prop(p.name, p.type, p.index, struct.pack('<ii', dst.name(val), 0), p.sub)
        elif p.type in ('ObjectProperty', 'ComponentProperty', 'ClassProperty'):
            warnings.append('%s: the port removes the object property %s.' % (e.name, p.name))
            continue
        props.append(p)
    streamed = any(m.flags & BULK_SEPARATE and not m.flags & BULK_UNUSED for m in t.mips)
    if streamed:
        if tfc is None or not (tfc_name or any(m.tfc for m in t.mips)):
            raise ValueError('%s has streamed mips but no texture file cache' % e.name)
        props = [p for p in props if p.name != 'TextureFileCacheName']
        props.append(Prop('TextureFileCacheName', 'NameProperty', 0, struct.pack('<ii', dst.name(tfc.name), 0)))
    tagged = dst.write_props(props)
    head = e.data[:src.prop_start(e)]
    out = bytearray(head + tagged)
    rels = []

    def put(f, c, s, off, payload, source=None):
        if f & BULK_SEPARATE and not f & BULK_UNUSED:
            off = tfc.add(source or tfc_path, off, s)
            out.extend(struct.pack('<Iiii', f, c, s, off))
        elif payload is not None:
            rels.append(len(out))
            out.extend(struct.pack('<Iiii', f, c, s, 0))
            out.extend(payload)
        else:
            out.extend(struct.pack('<Iiii', f, c, s, off))
    put(*t.source_art)
    out += struct.pack('<i', len(t.mips))
    for m in t.mips:
        put(m.flags, m.count, m.size, m.offset, m.payload, m.tfc)
        out += struct.pack('<ii', m.width, m.height)
    out += (tfc.guid if streamed else t.tfc_guid)
    rest = t.rest
    if src.version >= 864:
        if len(rest) != 4 + MOBILE_TAIL_893:
            raise ValueError('%s: unexpected 893 texture tail of %d bytes' % (e.name, len(rest)))
        rest = rest[:4]
    out += rest
    return bytes(out), rels


def mip_bytes(pkg: Package, e: Export, mip: int, tfc_dir: str) -> tuple[bytes, int, int, str]:
    """(raw pixel data, width, height, format) of one mip, read from the package or its .tfc."""
    t = parse(pkg, e)
    m = t.mips[mip]
    fmt = name_value(pkg, t.prop('Format')) or 'PF_A8R8G8B8'
    if m.payload is not None:
        data = m.payload
        if m.flags & BULK_LZO:
            data = read_chunk_bytes(data, 0)
    elif m.flags & BULK_SEPARATE:
        tfc = name_value(pkg, t.prop('TextureFileCacheName'))
        with open(os.path.join(tfc_dir, tfc + '.tfc'), 'rb') as f:
            f.seek(m.offset)
            raw = f.read(m.size)
        data = read_chunk_bytes(raw, 0) if m.flags & BULK_LZO else raw
    else:
        raise ValueError('mip %d has no data' % mip)
    return data, m.width, m.height, fmt


# DXT decoding for previews

def _rgb565(c):
    r = ((c >> 11) & 31) * 255 // 31
    g = ((c >> 5) & 63) * 255 // 63
    b = (c & 31) * 255 // 31
    return np.stack([r, g, b], -1).astype(np.int32)


def _colour_blocks(b, dxt1):
    c0 = b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8)
    c1 = b[:, 2].astype(np.int32) | (b[:, 3].astype(np.int32) << 8)
    p0, p1 = _rgb565(c0), _rgb565(c1)
    four = (c0 > c1) if dxt1 else np.ones(len(b), bool)
    p2 = np.where(four[:, None], (2 * p0 + p1) // 3, (p0 + p1) // 2)
    p3 = np.where(four[:, None], (p0 + 2 * p1) // 3, 0)
    pal = np.stack([p0, p1, p2, p3], 1)
    bits = b[:, 4:8].astype(np.uint32)
    bits = bits[:, 0] | (bits[:, 1] << 8) | (bits[:, 2] << 16) | (bits[:, 3] << 24)
    idx = np.stack([(bits >> (2 * i)) & 3 for i in range(16)], 1).astype(np.int64)
    rgb = np.take_along_axis(pal, idx[:, :, None], 1)
    alpha = np.where((~four[:, None]) & (idx == 3), 0, 255) if dxt1 else None
    return rgb, alpha


def _alpha_blocks(b):
    a0, a1 = b[:, 0].astype(np.int32), b[:, 1].astype(np.int32)
    eight = a0 > a1
    pal = [a0, a1]
    for i in range(1, 7):
        pal.append(np.where(eight, ((7 - i) * a0 + i * a1) // 7, ((5 - i) * a0 + i * a1) // 5 if i < 5 else (0 if i == 5 else 255)))
    pal = np.stack(pal, 1)
    bits = np.zeros(len(b), np.uint64)
    for i in range(6):
        bits |= b[:, 2 + i].astype(np.uint64) << np.uint64(8 * i)
    idx = np.stack([(bits >> np.uint64(3 * i)) & np.uint64(7) for i in range(16)], 1).astype(np.int64)
    return np.take_along_axis(pal, idx, 1)


def decode(data: bytes, w: int, h: int, fmt: str) -> np.ndarray:
    """RGBA uint8 image of one mip; formats other than DXT1/3/5, G8 and A8R8G8B8 raise."""
    if np is None:
        raise ValueError('previews need numpy (pip install numpy)')
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    if fmt in ('PF_DXT1', 'PF_DXT3', 'PF_DXT5'):
        bs = 8 if fmt == 'PF_DXT1' else 16
        b = np.frombuffer(data[:bw * bh * bs], np.uint8).reshape(-1, bs)
        if fmt == 'PF_DXT1':
            rgb, a = _colour_blocks(b, True)
        else:
            rgb, _ = _colour_blocks(b[:, 8:], False)
            if fmt == 'PF_DXT5':
                a = _alpha_blocks(b[:, :8])
            else:
                nib = np.unpackbits(b[:, :8], axis=1, bitorder='little').reshape(-1, 16, 4)
                a = (nib * (1 << np.arange(4))).sum(2) * 17
        img = np.concatenate([rgb, a[:, :, None]], 2).astype(np.uint8)
        img = img.reshape(bh, bw, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)
        return img[:h, :w]
    if fmt == 'PF_G8':
        g = np.frombuffer(data[:w * h], np.uint8).reshape(h, w)
        return np.dstack([g, g, g, np.full_like(g, 255)])
    if fmt == 'PF_A8R8G8B8':
        bgra = np.frombuffer(data[:w * h * 4], np.uint8).reshape(h, w, 4)
        return bgra[:, :, [2, 1, 0, 3]].copy()
    raise ValueError('no preview for %s' % fmt)
