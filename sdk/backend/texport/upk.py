"""Reads Blacklight: Retribution packages (1.40 = 841/2, 3.02 = 893/2, compressed or not) and writes 841/2 packages."""
from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass, field

try:
    import numpy as np
except ImportError:
    np = None

from . import lzo

TAG = 0x9E2A83C1
V140 = (841, 2, 8788, 135)
EDITOR = (864, 2, 10499, 136)
V302 = (893, 2, 10897, 142)
PKG_STORE_COMPRESSED = 0x02000000
PKG_INLINE_SHADERS = 0x20000000
COMPRESS_LZO = 2
BLOCK = 0x20000
CHUNK_TARGET = 0x100000
NAME_FLAGS = 0x0007001000000000
# Bulk data flags: separate file, unused. Neither has a payload inside the export.
BULK_SEPARATE, BULK_UNUSED = 0x01, 0x20


def fstring(s: str) -> bytes:
    if not s:
        return struct.pack('<i', 0)
    try:
        b = s.encode('ascii') + b'\0'
        return struct.pack('<i', len(b)) + b
    except UnicodeEncodeError:
        b = s.encode('utf-16-le') + b'\0\0'
        return struct.pack('<i', -(len(b) // 2)) + b


@dataclass
class Import:
    class_package: str
    class_name: str
    outer: int
    name: str
    name_num: int = 0


@dataclass
class Export:
    class_ref: int
    super_ref: int
    outer: int
    name: str
    name_num: int
    archetype: int
    object_flags: int
    export_flags: int
    net_objects: list
    package_guid: bytes
    package_flags: int
    data: bytes
    old_offset: int = 0
    # Offsets in `data` of inline bulk data headers; the writer points each at its payload's new file position.
    bulk_rels: list = field(default_factory=list)
    # (offset in `data`, offset in `data`) pairs: the writer stores the file position of the second at the first.
    abs_rels: list = field(default_factory=list)


def split_name(s: str) -> tuple[str, int]:
    """(word, stored number) of a name. The engine keeps `_7` at the end of a name as the number 8, and does not find an
    object by a name that has the number inside the word."""
    word, _, digits = s.rpartition('_')
    if word and digits.isdecimal() and digits.isascii() and len(digits) < 10 and (digits == '0' or digits[0] != '0'):
        return word, int(digits) + 1
    return s, 0


@dataclass
class Prop:
    name: str
    type: str
    index: int = 0
    value: bytes = b''
    sub: str = ''
    bool: bool = False
    name_num: int = 0


class Package:
    """One package with its name, import and export tables resolved to strings and its export data in memory."""

    def __init__(self):
        self.version, self.licensee = V140[0], V140[1]
        self.engine, self.cooker = V140[2], V140[3]
        self.folder = 'None'
        self.flags = 0
        self.guid = uuid.uuid4().bytes
        self.package_source = 0
        self.names: list[tuple[str, int]] = []
        self.imports: list[Import] = []
        self.exports: list[Export] = []
        self.depends: list[list[int]] = []
        self.path = ''
        self.header = V140     # versions that the writer stores
        self.net_count: int | None = None
        self._name_index: dict[str, int] = {}

    # Loading

    @classmethod
    def load(cls, path: str, bulk: bool = True) -> 'Package':
        raw = open(path, 'rb').read()
        p = cls()
        p.path = path
        p._parse(raw, bulk)
        return p

    def _parse(self, raw: bytes, bulk: bool):
        tag, self.version, self.licensee, _hs = struct.unpack_from('<IHHi', raw, 0)
        if tag != TAG:
            raise ValueError('%s is not an Unreal package' % self.path)
        o = 12
        n, = struct.unpack_from('<i', raw, o)
        o += 4
        if n >= 0:
            self.folder = raw[o:o + n].rstrip(b'\0').decode('latin-1')
            o += n
        else:
            self.folder = raw[o:o - 2 * n].decode('utf-16-le').rstrip('\0')
            o += -2 * n
        self.flags, name_count, name_off, exp_count, exp_off, imp_count, imp_off, dep_off = struct.unpack_from('<8I', raw, o)
        o += 32
        if self.version >= 623:
            o += 12
        if self.version >= 584:
            o += 4
        self.guid = raw[o:o + 16]
        o += 16
        gens, = struct.unpack_from('<i', raw, o)
        if gens:
            self.net_count = struct.unpack_from('<3i', raw, o + 4 + 12 * (gens - 1))[2]
        o += 4 + 12 * gens
        self.engine, self.cooker, comp, nchunks = struct.unpack_from('<4I', raw, o)
        o += 16
        chunks = [struct.unpack_from('<4I', raw, o + 16 * i) for i in range(nchunks)]
        o += 16 * nchunks
        self.package_source, = struct.unpack_from('<I', raw, o)
        data = self._image(raw, o, chunks, comp) if chunks else raw
        self.data = data

        q = name_off
        for _ in range(name_count):
            n, = struct.unpack_from('<i', data, q)
            q += 4
            if n >= 0:
                s = data[q:q + n].rstrip(b'\0').decode('latin-1')
                q += n
            else:
                s = data[q:q - 2 * n].decode('utf-16-le').rstrip('\0')
                q += -2 * n
            f, = struct.unpack_from('<Q', data, q)
            q += 8
            self.names.append((s, f))
        self._name_index = {}
        for i, (s, _) in enumerate(self.names):
            self._name_index.setdefault(s, i)

        def nm(i, num=0):
            s = self.names[i][0]
            return s

        q = imp_off
        for _ in range(imp_count):
            cp, _cpn, cn, _cnn, outer, on, onn = struct.unpack_from('<7i', data, q)
            self.imports.append(Import(nm(cp), nm(cn), outer, nm(on), onn))
            q += 28
        q = exp_off
        for _ in range(exp_count):
            cl, su, ou, on, onn, ar = struct.unpack_from('<6i', data, q)
            of, = struct.unpack_from('<Q', data, q + 24)
            size, off, ef, netn = struct.unpack_from('<iiIi', data, q + 32)
            q += 48
            net = list(struct.unpack_from('<%di' % netn, data, q))
            q += 4 * netn
            pg = bytes(data[q:q + 16])
            pf, = struct.unpack_from('<I', data, q + 16)
            q += 20
            blob = bytes(data[off:off + size]) if size > 0 else b''
            self.exports.append(Export(cl, su, ou, nm(on), onn, ar, of, ef, net, pg, pf, blob, off))
        if 0 < dep_off < len(data):
            q = dep_off
            for _ in range(exp_count):
                n, = struct.unpack_from('<i', data, q)
                self.depends.append(list(struct.unpack_from('<%di' % n, data, q + 4)))
                q += 4 + 4 * n
        else:
            self.depends = [[] for _ in self.exports]
        if bulk:
            for e in self.exports:
                e.bulk_rels = find_inline_bulk(e.data, e.old_offset)
        if self.version == 864 and self.flags & 8:
            from .editor864 import normalise
            normalise(self)

    @staticmethod
    def _image(raw: bytes, head_end: int, chunks, comp) -> bytes:
        if comp != COMPRESS_LZO:
            raise NotImplementedError('compression %d' % comp)
        total = max(u + s for u, s, _, _ in chunks)
        image = bytearray(total)
        image[:head_end] = raw[:head_end]
        for u_off, _u_size, c_off, _c_size in chunks:
            for at, piece in read_chunk(raw, c_off):
                image[u_off + at:u_off + at + len(piece)] = piece
        return bytes(image)

    # Names and objects

    def name(self, s: str) -> int:
        i = self._name_index.get(s)
        if i is None:
            self.names.append((s, NAME_FLAGS))
            i = len(self.names) - 1
            self._name_index[s] = i
        return i

    def name_ref(self, s: str) -> bytes:
        """The stored form of a name: name table index and number."""
        word, number = split_name(s)
        return struct.pack('<ii', self.name(word), number)

    def obj(self, ref: int):
        if ref > 0:
            return self.exports[ref - 1]
        if ref < 0:
            return self.imports[-ref - 1]
        return None

    def obj_name(self, ref: int) -> str:
        o = self.obj(ref)
        if o is None:
            return 'None'
        return o.name + ('_%d' % (o.name_num - 1) if o.name_num else '')

    def path_of(self, ref: int) -> str:
        parts = []
        guard = 0
        while ref and guard < 32:
            parts.append(self.obj_name(ref))
            ref = self.obj(ref).outer
            guard += 1
        return '.'.join(reversed(parts))

    def class_of(self, e: Export) -> str:
        return self.obj_name(e.class_ref) if e.class_ref else 'Class'

    def find(self, path: str, cls: str | None = None) -> int:
        for i, e in enumerate(self.exports, 1):
            if self.path_of(i) == path and (cls is None or self.class_of(e) == cls):
                return i
        return 0

    def find_import(self, class_package: str, class_name: str, outer: int, name: str) -> int:
        want = (class_package, class_name, outer) + split_name(name)
        for i, im in enumerate(self.imports, 1):
            if (im.class_package, im.class_name, im.outer, im.name, im.name_num) == want:
                return -i
        return 0

    def add_import(self, class_package: str, class_name: str, outer: int, name: str) -> int:
        hit = self.find_import(class_package, class_name, outer, name)
        if hit:
            return hit
        word, number = split_name(name)
        for s in (class_package, class_name, word):
            self.name(s)
        self.imports.append(Import(class_package, class_name, outer, word, number))
        return -len(self.imports)

    def import_path(self, class_package: str, class_name: str, path: str, outers: list = ()) -> int:
        """Import of an object by full path. `outers`: (class package, class name) of the objects around it, the nearest
        first. The others become packages."""
        parts = path.split('.')
        outer = 0
        for left, part in zip(range(len(parts) - 2, -1, -1), parts):
            outer = self.add_import(*(outers[left] if left < len(outers) else ('Core', 'Package')), outer, part)
        return self.add_import(class_package, class_name, outer, parts[-1])

    def outer_classes(self, ref: int) -> list:
        """(class package, class name) of the objects around an object, the nearest first."""
        out = []
        while True:
            ref = self.imports[-ref - 1].outer if ref < 0 else self.exports[ref - 1].outer
            if not ref:
                return out
            out.append(self.class_package_of(ref))

    def class_package_of(self, ref: int) -> tuple[str, str]:
        """(class package, class name) of an object, as an import of it would need."""
        if ref < 0:
            im = self.imports[-ref - 1]
            return im.class_package, im.class_name
        e = self.exports[ref - 1]
        if e.class_ref < 0:
            ci = self.imports[-e.class_ref - 1]
            return self.obj_name(ci.outer) if ci.outer else 'Core', ci.name
        return 'Core', self.class_of(e)

    # Tagged properties

    def fname(self, data: bytes, o: int) -> tuple[str, int]:
        i, n = struct.unpack_from('<ii', data, o)
        if not 0 <= i < len(self.names):
            raise ValueError('name index %d out of range' % i)
        s = self.names[i][0]
        return (s + '_%d' % (n - 1) if n else s), o + 8

    def props(self, data: bytes, start: int) -> tuple[list[Prop], int]:
        out = []
        o = start
        while True:
            name, o = self.fname(data, o)
            if name == 'None':
                return out, o
            typ, o = self.fname(data, o)
            size, index = struct.unpack_from('<ii', data, o)
            o += 8
            if typ == 'BoolProperty':
                out.append(Prop(name, typ, index, b'', '', bool(data[o])))
                o += 1
                continue
            sub = ''
            if typ in ('StructProperty', 'ByteProperty'):
                sub, o = self.fname(data, o)
            out.append(Prop(name, typ, index, bytes(data[o:o + size]), sub))
            o += size
            if o > len(data):
                raise ValueError('property %s runs past the export' % name)

    def write_props(self, props: list[Prop]) -> bytes:
        out = bytearray()
        for p in props:
            out += struct.pack('<ii', self.name(p.name), p.name_num) if p.name_num else self.name_ref(p.name)
            out += struct.pack('<ii', self.name(p.type), 0)
            if p.type == 'BoolProperty':
                out += struct.pack('<iiB', 0, p.index, 1 if p.bool else 0)
                continue
            out += struct.pack('<ii', len(p.value), p.index)
            if p.type in ('StructProperty', 'ByteProperty'):
                out += self.name_ref(p.sub or 'None')
            out += p.value
        out += struct.pack('<ii', self.name('None'), 0)
        return bytes(out)

    def prop_start(self, e: Export) -> int | None:
        """Offset of the first property tag: after NetIndex, and after the template prefix of a component."""
        for skip in (4, 16, 0, 8, 12, 20):
            try:
                name, o = self.fname(e.data, skip)
                if name == 'None':
                    return skip
                typ, _ = self.fname(e.data, o)
                if typ.endswith('Property'):
                    return skip
            except (ValueError, struct.error):
                continue
        return None

    def split(self, e: Export) -> tuple[bytes, list[Prop], bytes]:
        """(prefix, properties, native tail) of an export."""
        ps = self.prop_start(e)
        if ps is None:
            raise ValueError('no properties found in %s' % e.name)
        props, end = self.props(e.data, ps)
        return e.data[:ps], props, e.data[end:]

    # Writing

    def save(self, path: str, compress: bool = False) -> bytes:
        blob = self.to_bytes(compress)
        with open(path, 'wb') as f:
            f.write(blob)
        return blob

    def to_bytes(self, compress: bool = False) -> bytes:
        for e in self.exports:
            self.name(e.name)
            if e.old_offset > 0 and not e.abs_rels and self.class_of(e) == 'ShaderCache':
                from .shaderport import cache_rels
                e.abs_rels = cache_rels(self, e)
        for im in self.imports:
            for s in (im.class_package, im.class_name, im.name):
                self.name(s)
        self.name('None')
        names = bytearray()
        for s, f in self.names:
            names += fstring(s) + struct.pack('<Q', f)
        imports = bytearray()
        for im in self.imports:
            imports += struct.pack('<7i', self.name(im.class_package), 0, self.name(im.class_name), 0, im.outer,
                                   self.name(im.name), im.name_num)
        depends = bytearray()
        deps = self.depends if len(self.depends) == len(self.exports) else [[] for _ in self.exports]
        for dl in deps:
            depends += struct.pack('<i', len(dl)) + (struct.pack('<%di' % len(dl), *dl) if dl else b'')

        def export_table(offsets):
            eb = bytearray()
            for e, (off, size) in zip(self.exports, offsets):
                eb += struct.pack('<6iQiiIi', e.class_ref, e.super_ref, e.outer, self.name(e.name), e.name_num,
                                  e.archetype, e.object_flags, size, off, e.export_flags, len(e.net_objects))
                if e.net_objects:
                    eb += struct.pack('<%di' % len(e.net_objects), *e.net_objects)
                eb += e.package_guid[:16].ljust(16, b'\0') + struct.pack('<I', e.package_flags)
            return eb

        folder = fstring(self.folder or 'None')
        flags = self.flags & ~PKG_INLINE_SHADERS
        flags = (flags | PKG_STORE_COMPRESSED) if compress else (flags & ~PKG_STORE_COMPRESSED)
        has_forced = any(e.outer == 0 and e.export_flags & 1 and e.net_objects for e in self.exports)
        net_count = self.net_count if self.net_count is not None else (0 if has_forced else len(self.exports))
        est = 0
        while True:
            summary_len = 12 + len(folder) + 4 + 28 + 12 + 4 + 16 + 4 + 12 + 16 + 16 * est + 4 + 4 + 4
            name_off = summary_len
            imp_off = name_off + len(names)
            exp_off = imp_off + len(imports)
            dep_off = exp_off + len(export_table([(0, 0)] * len(self.exports)))
            header = dep_off + len(depends)
            offsets = []
            cur = header
            for e in self.exports:
                offsets.append((cur, len(e.data)))
                cur += len(e.data)
            spans = []
            if compress:
                start, length = 0, header - name_off
                for e in self.exports:
                    if length and length + len(e.data) > CHUNK_TARGET:
                        spans.append((start, length))
                        start, length = start + length, 0
                    length += len(e.data)
                if length:
                    spans.append((start, length))
            if len(spans) == est:
                break
            est = len(spans)
        body = bytearray(names + imports + export_table(offsets) + depends)
        for e, (off, size) in zip(self.exports, offsets):
            data = bytearray(e.data)
            for rel in e.bulk_rels:
                struct.pack_into('<I', data, rel + 12, off + rel + 16)
            for at, to in e.abs_rels:
                struct.pack_into('<I', data, at, off + to)
            body += data
        chunk_meta, blobs = [], []
        if compress:
            c_cur = summary_len
            for s, length in spans:
                blob = write_chunk(bytes(body[s:s + length]))
                chunk_meta.append((name_off + s, length, c_cur, len(blob)))
                blobs.append(blob)
                c_cur += len(blob)
        out = bytearray(struct.pack('<IHHI', TAG, self.header[0], self.header[1], header))
        out += folder + struct.pack('<I', flags)
        out += struct.pack('<7I', len(self.names), name_off, len(self.exports), exp_off, len(self.imports), imp_off, dep_off)
        out += struct.pack('<3I', header, 0, 0) + struct.pack('<I', 0)
        out += self.guid[:16]
        out += struct.pack('<I3I', 1, len(self.exports), len(self.names), net_count)
        out += struct.pack('<4I', self.header[2], self.header[3], COMPRESS_LZO if compress else 0, len(chunk_meta))
        for c in chunk_meta:
            out += struct.pack('<4I', *c)
        out += struct.pack('<3I', self.package_source, 0, 0)
        if len(out) != summary_len:
            raise AssertionError('summary is %d bytes, expected %d' % (len(out), summary_len))
        if compress:
            return bytes(out) + b''.join(blobs)
        return bytes(out) + bytes(body)


def read_chunk(raw: bytes, c_off: int):
    """Yields (offset in the chunk, bytes) for each block of one compressed chunk."""
    tag, block, _csize, usize = struct.unpack_from('<4I', raw, c_off)
    if tag != TAG:
        raise ValueError('bad chunk tag at %d' % c_off)
    nblocks = (usize + block - 1) // block
    sizes = [struct.unpack_from('<II', raw, c_off + 16 + 8 * i) for i in range(nblocks)]
    q = c_off + 16 + 8 * nblocks
    at = 0
    for csize, bsize in sizes:
        yield at, lzo.decompress(bytes(raw[q:q + csize]), bsize)
        q += csize
        at += bsize


def read_chunk_bytes(raw: bytes, c_off: int) -> bytes:
    return b''.join(piece for _, piece in read_chunk(raw, c_off))


def write_chunk(data: bytes) -> bytes:
    pieces = [lzo.compress(data[i:i + BLOCK]) for i in range(0, len(data), BLOCK)]
    head = bytearray(struct.pack('<4I', TAG, BLOCK, sum(len(p) for p in pieces), len(data)))
    for i, p in enumerate(pieces):
        head += struct.pack('<II', len(p), len(data[i * BLOCK:(i + 1) * BLOCK]))
    return bytes(head) + b''.join(pieces)


def find_inline_bulk(data: bytes, serial_offset: int) -> list[int]:
    """Offsets of inline bulk data headers: the stored file offset equals the position right after the header.

    A random 4-byte value can equal its own position, so the flags, sizes and payload bounds must also fit.
    """
    out = []
    if serial_offset <= 0 or len(data) < 16:
        return out
    candidates = []
    if np is not None:
        for k in range(4):
            n = (len(data) - k) // 4
            if n <= 0:
                continue
            words = np.frombuffer(data, '<u4', n, k)
            expect = (serial_offset + k + 4 + 4 * np.arange(n, dtype=np.int64)) & 0xFFFFFFFF
            candidates += [k + 4 * int(i) - 12 for i in np.nonzero(words == expect)[0]]
    else:
        unpack = struct.Struct('<I').unpack_from
        candidates = [p - 12 for p in range(12, len(data) - 3) if unpack(data, p)[0] == serial_offset + p + 4]
    end = 0
    for rel in sorted(c for c in candidates if c >= 0):
        if rel < end:
            continue
        flags, count, size = struct.unpack_from('<Iii', data, rel)
        if (flags & ~0x1FF) == 0 and not flags & (BULK_SEPARATE | BULK_UNUSED) and 0 <= size <= len(data) - rel - 16 \
                and count >= 0 and (count == 0) == (size == 0):
            out.append(rel)
            end = rel + 16 + size
    return out
