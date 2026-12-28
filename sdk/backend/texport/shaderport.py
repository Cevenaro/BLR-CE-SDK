"""Material shader maps between 1.40 (841) and 3.02 (893) RefShaderCache packages, and the ShaderCache export that
carries them inside a content package.

Entry: type name, shader Id, type source hash (20 bytes), absolute end offset, record. Record: a size log (count, one
u16 per primitive) and the primitives. The type name sits before primitive 9, the vertex factory name before the
vertex factory hash. Primitive 3 is the bytecode, 5..8 the shader Id, 9 the type hash, 10 the instruction count. The
parameters follow as 3 x u16 blocks (base index, byte count, buffer index), counted arrays and 4-byte absolute skip
offsets. 893 inserts unbound parameter blocks at fixed places per shader type.
"""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import struct
from dataclasses import dataclass, field

from .upk import Export, Package

HEAD = 11
_HERE = os.path.dirname(os.path.abspath(__file__))
RULES = json.load(open(os.path.join(_HERE, 'shaderrules.json')))
UNARY = ('FMaterialUniformExpressionAbs', 'FMaterialUniformExpressionCeil', 'FMaterialUniformExpressionFloor',
         'FMaterialUniformExpressionFrac', 'FMaterialUniformExpressionPeriodic',
         'FMaterialUniformExpressionSquareRoot', 'FMaterialUniformExpressionLength')
BINARY = ('FMaterialUniformExpressionMax', 'FMaterialUniformExpressionMin', 'FMaterialUniformExpressionFmod')
UNIFORM_SETS = 13
PLATFORMS = {0: 'SM3', 4: 'SM5'}
ENTRY_HEAD = 8 + 16 + 20 + 4


def _i32(d, o):
    return struct.unpack_from('<i', d, o)[0]


@dataclass
class Record:
    type_name: tuple
    vf_name: tuple | None
    vf: int | None
    prims: list
    skips: dict = field(default_factory=dict)   # index of an offset primitive -> index of the target primitive

    @property
    def code(self) -> bytes:
        return self.prims[3]

    @property
    def sizes(self) -> list:
        return [len(x) for x in self.prims]

    def u16(self, i: int) -> int:
        return struct.unpack('<H', self.prims[i])[0]

    def boundaries(self) -> list:
        """Offset of each primitive from the record start, after a name that precedes it; [-1] is the record end."""
        o = 4 + 2 * len(self.prims)
        out = []
        for i, x in enumerate(self.prims):
            if i == 9 or i == self.vf:
                o += 8
            out.append(o)
            o += len(x)
        out.append(o)
        return out

    def to_bytes(self, name_index) -> tuple:
        """Record bytes and [(offset, target offset)] of the skip offsets in the record, both from the record start."""
        sizes = self.sizes
        out = bytearray(struct.pack('<i', len(sizes)) + struct.pack('<%dH' % len(sizes), *sizes))
        for i, x in enumerate(self.prims):
            if i == 9:
                out += struct.pack('<ii', name_index(self.type_name[0]), self.type_name[1])
            elif i == self.vf:
                out += struct.pack('<ii', name_index(self.vf_name[0]), self.vf_name[1])
            out += x
        b = self.boundaries()
        return bytes(out), [(b[i], b[t]) for i, t in self.skips.items()]


@dataclass
class Entry:
    type_name: tuple
    sid: bytes
    source_hash: bytes
    rec: Record

    @property
    def type(self) -> str:
        return self.type_name[0]

    def to_bytes(self, name_index) -> tuple:
        """Entry bytes and [(offset, target offset)] relocations, both from the entry start."""
        rb, rel = self.rec.to_bytes(name_index)
        head = struct.pack('<ii', name_index(self.type_name[0]), self.type_name[1]) + self.sid + self.source_hash
        return head + b'\0\0\0\0' + rb, [(44, ENTRY_HEAD + len(rb))] + [(ENTRY_HEAD + a, ENTRY_HEAD + t) for a, t in rel]


@dataclass
class MapRec:
    key: tuple                  # (base Id hex, switches, masks, normals, terrain layers), names as strings
    data: bytearray             # from the key start to the map end
    names: list                 # [(offset, (name, number))]
    refs: list                  # [(offset of the shader Id, vertex factory or None, shader type)]
    ver_at: int
    end_at: int
    copy: tuple                 # span of the key copy inside the body

    def shaders(self) -> list:
        return [(vf, t, bytes(self.data[o:o + 16])) for o, vf, t in self.refs]

    def set_shader(self, vf, t, sid: bytes):
        for o, v, tt in self.refs:
            if v == vf and tt == t:
                self.data[o:o + 16] = sid

    def drop(self, unwanted) -> list:
        """Removes the shaders for which `unwanted(vf, type)` is true and returns their (vf, type) pairs."""
        gone = sorted(((s, e, vf, t, c) for c, entries in self.groups for s, e, vf, t in entries if unwanted(vf, t)),
                      reverse=True)
        for start, end, vf, t, count_at in gone:
            size = end - start
            del self.data[start:end]
            n, = struct.unpack_from('<i', self.data, count_at)
            struct.pack_into('<i', self.data, count_at, n - 1)

            def shift(o):
                return o - size if o >= end else o
            self.names = [(shift(o), nm) for o, nm in self.names if not start <= o < end]
            self.refs = [(shift(o), v, tt) for o, v, tt in self.refs if not start <= o < end]
            self.copy = (shift(self.copy[0]), shift(self.copy[1]))
            self.refs_end = shift(self.refs_end)
            self.groups = [(shift(c), [(shift(s), shift(e), v, tt) for s, e, v, tt in entries if s != start])
                           for c, entries in self.groups]
        return [(vf, t) for _, _, vf, t, _ in gone]

    def rekey(self, base_hex: str):
        """Files the map under another base material Id."""
        b = bytes.fromhex(base_hex)
        self.data[0:16] = b
        self.data[self.copy[0]:self.copy[0] + 16] = b
        self.key = (base_hex,) + tuple(self.key[1:])

    @property
    def material_id(self) -> bytes:
        o = self.refs_end
        return bytes(self.data[o:o + 16])

    def to_bytes(self, name_index, version: int, licensee: int) -> tuple:
        out = bytearray(self.data)
        for o, (s, n) in self.names:
            struct.pack_into('<ii', out, o, name_index(s), n)
        struct.pack_into('<ii', out, self.ver_at, version, licensee)
        return bytes(out), [(self.end_at, len(out))]


class _Walker:
    def __init__(self, pkg: Package, d, o: int):
        self.p, self.d, self.o, self.start = pkg, d, o, o
        self.names = []

    def i32(self):
        v = _i32(self.d, self.o)
        self.o += 4
        return v

    def fname(self):
        i, n = struct.unpack_from('<ii', self.d, self.o)
        s = self.p.names[i][0]
        self.names.append((self.o - self.start, (s, n)))
        self.o += 8
        return s

    def param_set(self):
        base = bytes(self.d[self.o:self.o + 16]).hex()
        self.o += 16
        parts = [base]
        for size, kind in ((24, 'sw'), (36, 'mk'), (21, 'no'), (24, 'tl')):
            items = []
            for _ in range(self.i32()):
                nm, num = self.fname(), self.names[-1][1][1]
                nm = '%s_%d' % (nm, num - 1) if num else nm
                raw = bytes(self.d[self.o:self.o + size])
                self.o += size
                if kind == 'sw':
                    v, ov = struct.unpack_from('<ii', raw)
                    items.append((nm, v, ov, raw[8:24].hex()))
                elif kind == 'mk':
                    items.append((nm, struct.unpack_from('<5i', raw), raw[20:36].hex()))
                elif kind == 'no':
                    items.append((nm, raw[0], struct.unpack_from('<i', raw, 1)[0], raw[5:21].hex()))
                else:
                    idx, ov = struct.unpack_from('<ii', raw)
                    items.append((nm, idx, ov, raw[8:24].hex()))
            parts.append(tuple(items))
        return tuple(parts)

    def expr(self):
        t = self.fname()
        if t == 'FMaterialUniformExpressionVectorParameter':
            self.fname()
            self.o += 16
        elif t in ('FMaterialUniformExpressionScalarParameter', 'FMaterialUniformExpressionTextureParameter'):
            self.fname()
            self.o += 4
        elif t in ('FMaterialUniformExpressionFlipBookTextureParameter', 'FMaterialUniformExpressionTexture'):
            self.o += 4
        elif t == 'FMaterialUniformExpressionConstant':
            self.o += 17
        elif t in ('FMaterialUniformExpressionTime', 'FMaterialUniformExpressionRealTime'):
            pass
        elif t in UNARY:
            self.expr()
        elif t == 'FMaterialUniformExpressionSine':
            self.expr()
            self.o += 4
        elif t in BINARY:
            self.expr()
            self.expr()
        elif t == 'FMaterialUniformExpressionFoldedMath':
            self.expr()
            self.expr()
            self.o += 1
        elif t == 'FMaterialUniformExpressionAppendVector':
            self.expr()
            self.expr()
            self.o += 4
        elif t == 'FMaterialUniformExpressionClamp':
            self.expr()
            self.expr()
            self.expr()
        else:
            raise ValueError('unknown uniform expression %s' % t)


class CacheFile:
    """One RefShaderCache package: the shader entries and the material shader maps."""

    def __init__(self, path: str):
        self.path = path
        p = self.p = Package.load(path, bulk=False)
        self.version, self.licensee = p.version, p.licensee
        d = self.d = p.data
        e = p.exports[0]
        o = e.old_offset + 12
        self.head = bytes(d[o:o + 9])
        self.platform = _i32(d, o + 4)
        self.label = PLATFORMS.get(self.platform, str(self.platform))
        n = _i32(d, o + 9)
        q = o + 13
        self.entries = {}
        for _ in range(n):
            i, num = struct.unpack_from('<ii', d, q)
            sid = bytes(d[q + 8:q + 24])
            self.entries[sid] = ((p.names[i][0], num), q, q + ENTRY_HEAD, _i32(d, q + 44), bytes(d[q + 24:q + 44]))
            q = _i32(d, q + 44)
        n = _i32(d, q)
        q += 4
        self.maps = []
        for _ in range(n):
            w = _Walker(p, d, q)
            key = w.param_set()
            ver, lic, end = struct.unpack_from('<iii', d, w.o)
            self.maps.append({'key': key, 'base': key[0], 'at': q, 'end': end, 'version': ver})
            q = end
        self.end = q
        self.maps = [m for m in self.maps if self.has_shaders(m)]
        for m in self.maps:
            m['whole'] = all(sid in self.entries for _, _, sid in self.map_rec(m).shaders())

    def has_shaders(self, m: dict) -> bool:
        """The caches of 3.02 and of the editor keep the maps of old materials without the shaders."""
        return any(sid in self.entries for _, _, sid in self.map_rec(m).shaders())

    def maps_of(self, base: str) -> list:
        return [m for m in self.maps if m['base'] == base]

    def entry(self, sid: bytes) -> Entry:
        t, at, rs, end, h = self.entries[sid]
        d, p = self.d, self.p
        n = _i32(d, rs)
        sizes = list(struct.unpack_from('<%dH' % n, d, rs + 4))
        vf = next((i for i in range(HEAD, n) if sizes[i] == 20), None)
        o = rs + 4 + 2 * n
        prims, names, bounds = [], {}, {}
        for i, s in enumerate(sizes):
            if i == 9 or i == vf:
                k, num = struct.unpack_from('<ii', d, o)
                names[i] = (p.names[k][0], num)
                o += 8
            bounds[o] = i
            prims.append(bytes(d[o:o + s]))
            o += s
        bounds[o] = n
        if o != end:
            raise ValueError('the record of %s does not end at the skip offset of the record' % t[0])
        skips = {}
        for i in range(HEAD, n):
            if sizes[i] == 4:
                v, = struct.unpack('<I', prims[i])
                if v and bounds.get(v, -1) > i:
                    skips[i] = bounds[v]
        rec = Record(names[9], names.get(vf), vf, prims, skips)
        if self.version == 864 and t[0] == 'FReflectionMaskPixelShader':
            # 893 has one more parameter block in front of the last three. The block is not bound.
            rec.prims[-9:-9] = [b'\0\0'] * 3
        return Entry(t, sid, h, rec)

    def map_rec(self, m: dict) -> MapRec:
        p, d = self.p, self.d
        w = _Walker(p, d, m['at'])
        key = w.param_set()
        ver_at = w.o - w.start
        w.o += 8
        end_at = w.o - w.start
        w.o += 4
        refs, groups = [], []
        count_at = w.o - w.start
        entries = []
        for _ in range(w.i32()):
            s = w.o - w.start
            t = w.fname()
            refs.append((w.o - w.start, None, t))
            w.o += 16
            w.fname()
            entries.append((s, w.o - w.start, None, t))
        groups.append((count_at, entries))
        for _ in range(w.i32()):
            tmp = []
            count_at = w.o - w.start
            for _ in range(w.i32()):
                s = w.o - w.start
                t = w.fname()
                tmp.append((w.o - w.start, t, s))
                w.o += 16
                w.fname()
                tmp[-1] += (w.o - w.start,)
            vf = w.fname()
            refs += [(o, vf, t) for o, t, _, _ in tmp]
            groups.append((count_at, [(s, e, vf, t) for _, t, s, e in tmp]))
        refs_end = w.o - w.start
        w.o += 16
        n = w.i32()
        w.o += n if n >= 0 else -2 * n
        copy_at = w.o - w.start
        w.param_set()
        copy = (copy_at, w.o - w.start)
        for _ in range(UNIFORM_SETS):
            for _ in range(w.i32()):
                w.expr()
        platform = w.i32()
        if platform != self.platform:
            raise ValueError('the shader map of %s is for platform %d, but the cache is for platform %d' % (
                m['base'], platform, self.platform))
        if w.o != m['end']:
            raise ValueError('the shader map of %s has %d bytes after the uniform expressions' % (m['base'], m['end'] - w.o))
        r = MapRec(key, bytearray(d[m['at']:m['end']]), w.names, refs, ver_at, end_at, copy)
        r.refs_end = refs_end
        r.groups = groups
        return r

    def uniform_sets(self, m: dict) -> list:
        """The uniform expression lists of a map as nested tuples, for comparing two maps."""
        from .shadercache import _Reader

        class _C:
            pass
        c = _C()
        c.p, c.d = self.p, self.d
        r = self.map_rec(m)
        o = m['at'] + r.copy[1]
        rd = _Reader(c, o)
        out = []
        for _ in range(UNIFORM_SETS):
            s = []
            for _ in range(rd.i32()):
                rd.expr(s)
            out.append(s)
        return out


class Layout:
    """Per type and per vertex factory constants of one cache, and the cache shaders by type, vertex factory and bytecode."""

    def __init__(self, cache: CacheFile, store: str | None = None):
        st = os.stat(cache.path)
        tag = 'v4|%s|%d|%d' % (os.path.abspath(cache.path).lower(), st.st_size, int(st.st_mtime))
        if store and os.path.exists(store):
            data = pickle.load(open(store, 'rb'))
            if data.get('tag') == tag:
                self.__dict__.update(data)
                return
        self.tag = tag
        self.type_hash, self.source_hash, self.vf_hash, self.by_code, self.samples = {}, {}, {}, {}, {}
        self.by_outputs = {}
        for sid in cache.entries:
            e = cache.entry(sid)
            t = e.type
            self.type_hash.setdefault(t, e.rec.prims[9])
            self.source_hash.setdefault(t, e.source_hash)
            vf = e.rec.vf_name[0] if e.rec.vf is not None else None
            if vf:
                self.vf_hash.setdefault(vf, e.rec.prims[e.rec.vf])
            self.by_code.setdefault((t, vf, hashlib.sha1(e.rec.code).digest()), sid)
            if 'VertexShader' in t:
                self.by_outputs.setdefault((t, vf, output_signature(e.rec.code)), sid)
            got = self.samples.setdefault((t, vf), {})
            log = _log(e.rec)
            if len(got) < 24 and log not in got:
                got[log] = [x for i, x in enumerate(e.rec.prims) if i >= HEAD]
        if store:
            pickle.dump(self.__dict__, open(store, 'wb'))

    def same_outputs(self, e: Entry) -> bytes | None:
        """Id of a vertex shader of this cache with the same type, vertex factory and outputs."""
        vf = e.rec.vf_name[0] if e.rec.vf is not None else None
        return self.by_outputs.get((e.type, vf, output_signature(e.rec.code)))

    def same_code(self, e: Entry) -> bytes | None:
        """Id of a shader of this cache with the same type, vertex factory and bytecode."""
        vf = e.rec.vf_name[0] if e.rec.vf is not None else None
        return self.by_code.get((e.type, vf, hashlib.sha1(e.rec.code).digest()))


def output_signature(code: bytes) -> tuple:
    """Outputs of a vertex shader: (semantic, index, register, mask) from a DXBC OSGN chunk, or from the dcl
    instructions of D3D9 bytecode."""
    out = []
    if code[:4] == b'DXBC':
        n, = struct.unpack_from('<I', code, 28)
        for i in range(n):
            o, = struct.unpack_from('<I', code, 32 + 4 * i)
            if code[o:o + 4] == b'OSGN':
                c = code[o + 8:]
                for k in range(struct.unpack_from('<I', c, 0)[0]):
                    name_at, idx, _sv, _ct, reg, mask = struct.unpack_from('<IIIIIB', c, 8 + 24 * k)
                    out.append((c[name_at:c.index(b'\0', name_at)].decode(), idx, reg, mask))
        return tuple(out)
    toks = struct.unpack_from('<%dI' % (len(code) // 4), code)
    i = 1
    while i < len(toks):
        t = toks[i]
        op = t & 0xFFFF
        if op == 0xFFFF:
            break
        if op == 0xFFFE:
            i += 1 + ((t >> 16) & 0x7FFF)
            continue
        size = (t >> 24) & 0xF
        if op == 0x1F and i + 2 < len(toks):
            usage, dst = toks[i + 1], toks[i + 2]
            regtype = ((dst >> 28) & 7) | ((dst >> 8) & 0x18)
            if regtype == 6:
                out.append((usage & 0x1F, (usage >> 16) & 0xF, dst & 0x7FF, (dst >> 16) & 0xF))
        i += 1 + size
    return tuple(sorted(out))


# 893 -> 841

def _u16_run(sizes, q, n):
    return q + n if q is not None and sizes[q:q + n] == [2] * n else None


def _array(sizes, prims, q):
    if q is None or q >= len(sizes) or sizes[q] != 4:
        return None
    n, = struct.unpack('<i', prims[q])
    if n < 0 or n > 64:
        return None
    q += 1
    for _ in range(n):
        if sizes[q:q + 4] != [4, 2, 2, 2]:
            return None
        q += 4
    return q


def _material_ps_893(sizes, prims, p):
    """(first, second, end) of the material parameters of an 893 material pixel shader starting at p, or None.
    841 does not have the parameter blocks `first` and `second`."""
    q = _u16_run(sizes, p, 21)
    for _ in range(3):
        q = _array(sizes, prims, q)
    q = _u16_run(sizes, q, 18)
    if q is None:
        return None
    first = q
    q = _array(sizes, prims, _u16_run(sizes, q, 3))
    q = _u16_run(sizes, q, 15)
    if q is None:
        return None
    second = q
    q = _u16_run(sizes, _u16_run(sizes, q, 3), 51)
    if q is None:
        return None
    return first, second, q


def inserted_blocks(e: Entry) -> list:
    """Indices of the 893 primitives that start a parameter block not in 841."""
    t, r = e.type, e.rec
    sizes = r.sizes
    if 'PixelShader' in t and t in RULES['ps_extra']:
        hits = [h for h in (_material_ps_893(sizes, r.prims, p) for p in range(HEAD, len(sizes) - 60)) if h]
        if len(hits) != 1:
            raise ValueError('the search finds the material parameters of %s %d times' % (t, len(hits)))
        extra = RULES['ps_extra'][t] // 3
        return [hits[0][0], hits[0][1]] + [len(sizes) - 3 * (extra - k) for k in range(extra)]
    rule = RULES['rules'].get(t)
    if not rule:
        raise ValueError('no layout rule for %s' % t)
    n_old = len(sizes) - HEAD - 3 * len(rule['pos'])
    at = sorted(rule['pos'] if rule['from'] == 'start' else [n_old - x for x in rule['pos']])
    return [HEAD + a + 3 * k for k, a in enumerate(at)]


def _landscape_841(e: Entry) -> tuple:
    """(primitives to remove, place of 3 new blocks or None) in the landscape part of an 893 record."""
    r = e.rec
    vf = r.vf_name[0] if r.vf is not None else ''
    if not vf.startswith('FLandscape'):
        return set(), None
    first = r.vf + 2
    if 'PixelShader' in e.type:
        # 1.40 has no landscape, so it does not use the parameters that go.
        return set(range(first + 3, first + 6)) | (set(range(first + 15, first + 21)) if 'Decal' in vf else set()), None
    return set(), first + 27


def to_841(e: Entry, layout: Layout, blocks: list | None = None) -> Entry:
    """The 841 form of an 893 shader entry: inserted blocks removed, the type and vertex factory hashes of `layout`."""
    r = e.rec
    drop, more = _landscape_841(e)
    for a in inserted_blocks(e) if blocks is None else blocks:
        if r.sizes[a:a + 3] != [2, 2, 2]:
            raise ValueError('%s: no parameter block at %d' % (e.type, a))
        if r.u16(a + 1):
            raise ValueError('%s: the block at %d is bound (%d bytes)' % (e.type, a, r.u16(a + 1)))
        drop.update((a, a + 1, a + 2))
    keep = [i for i in range(len(r.prims)) if i not in drop]
    new = {old: k + (9 if more and old >= more else 0) for k, old in enumerate(keep)}
    new[len(r.prims)] = len(keep) + (9 if more else 0)

    def target(i):
        while i not in new:
            i += 1
        return new[i]
    prims = [b'\0\0'] * new[len(r.prims)]
    for i in keep:
        prims[new[i]] = r.prims[i]
    if e.type not in layout.type_hash:
        raise ValueError('the target cache has no shader of type %s' % e.type)
    prims[9] = layout.type_hash[e.type]
    vf = new[r.vf] if r.vf is not None else None
    if vf is not None:
        prims[vf] = layout.vf_hash[r.vf_name[0]]
    skips = {new[i]: target(t) for i, t in r.skips.items() if i in new}
    return Entry(e.type_name, e.sid, layout.source_hash[e.type], Record(r.type_name, r.vf_name, vf, prims, skips))


SPRITE_FACTORIES = ('FParticleVertexFactory', 'FParticlePointSpriteVertexFactory', 'FParticleSubUVVertexFactory',
                    'FParticleDynamicParameterVertexFactory', 'FParticleSubUVDynamicParameterVertexFactory')


def _factory_blocks(e: Entry) -> tuple:
    """(places of new blocks, first primitives of removed blocks) in the vertex factory part of an 841 record. 893 has one more
    parameter for sprites, other parameters for landscapes."""
    r = e.rec
    vf = r.vf_name[0] if r.vf is not None else ''
    first = (r.vf or 0) + 2     # behind the hash and the skip offset
    if vf in SPRITE_FACTORIES and 'PixelShader' not in e.type:
        return [first + 33], []
    if not vf.startswith('FLandscape'):
        return [], []
    if 'PixelShader' in e.type:
        return [first + 3] + ([first + 12] * 2 if 'Decal' in vf else []), []
    gone = [a for a in range(first + 27, first + 42, 3) if r.sizes[a:a + 3] == [2, 2, 2] and not r.u16(a + 1)][:3]
    if len(gone) < 3:
        raise ValueError('%s: 893 has no place for the landscape parameters' % e.type)
    return [], gone


def to_893(e: Entry) -> Entry:
    """The 893 form of an 841 shader entry: the parameter blocks that 893 adds are there and not bound."""
    t, r = e.type, e.rec
    sizes = r.sizes
    n = len(sizes)
    if 'PixelShader' in t and t in RULES['ps_extra']:
        hits = [h for h in (_material_841(sizes, r.prims, p) for p in range(HEAD, n - 60)) if h]
        if len(hits) != 1:
            raise ValueError('the search finds the material parameters of %s %d times' % (t, len(hits)))
        at = list(hits[0][:2]) + [n] * (RULES['ps_extra'][t] // 3)
    else:
        rule = RULES['rules'].get(t)
        if not rule:
            raise ValueError('no layout rule for %s' % t)
        at = [HEAD + x if rule['from'] == 'start' else n - x for x in rule['pos']]
    more, gone = _factory_blocks(e)
    at += more
    new = {i: i + 3 * sum(a <= i for a in at) - sum(min(3, i - a) for a in gone if a < i) for i in range(n + 1)}
    prims = [b'\0\0'] * new[n]
    for i, x in enumerate(r.prims):
        if not any(a <= i < a + 3 for a in gone):
            prims[new[i]] = x
    skips = {new[i]: new[to] for i, to in r.skips.items()}
    return Entry(e.type_name, e.sid, e.source_hash,
                 Record(r.type_name, r.vf_name, new[r.vf] if r.vf is not None else None, prims, skips))


def _align(params, sample, k):
    """Primitive indices (in `params`) of `k` unbound 3 x u16 blocks to remove, and the count of equal primitives. After
    the removal, `params` has the layout of `sample` with the most equal primitives. None when no removal fits."""
    n, m = len(sample), len(params)
    unbound = [i + 3 <= m and all(len(params[i + t]) == 2 for t in range(3)) and params[i + 1] == b'\0\0'
               for i in range(m)]
    NEG = -1
    dp = [[NEG] * (k + 1) for _ in range(n + 1)]
    back = {}
    dp[0][0] = 0
    for i in range(n + 1):
        for b in range(k + 1):
            v = dp[i][b]
            if v < 0:
                continue
            j = i + 3 * b
            if b < k and j < m and unbound[j] and v > dp[i][b + 1]:
                dp[i][b + 1] = v
                back[(i, b + 1)] = ('drop', i, b)
            if i < n and j < m and len(sample[i]) == len(params[j]):
                s = v + (sample[i] == params[j])
                if s > dp[i + 1][b]:
                    dp[i + 1][b] = s
                    back[(i + 1, b)] = ('keep', i, b)
    if dp[n][k] < 0:
        return None
    out, state = [], (n, k)
    while state != (0, 0):
        op, i, b = back[state]
        if op == 'drop':
            out.append(i + 3 * b)
        state = (i, b)
    return sorted(out), dp[n][k]


def _log(rec: Record) -> tuple:
    """Size log without the bytecode size."""
    s = rec.sizes
    s[3] = 0
    return tuple(s)


def _material_841(sizes, prims, p):
    """(first, second, end) of the material parameters of an 841 material pixel shader starting at p, or None. 893 has
    one more parameter block in front of `first` and of `second`."""
    q = _u16_run(sizes, p, 21)
    for _ in range(3):
        q = _array(sizes, prims, q)
    first = _u16_run(sizes, q, 18)
    second = _u16_run(sizes, _array(sizes, prims, first), 15)
    end = _u16_run(sizes, second, 51)
    return (first, second, end) if end else None


def _material_ps_841(sizes, prims, p):
    return _material_841(sizes, prims, p) is not None


def _factories(e: Entry, slot: str | None) -> list:
    """Vertex factories whose 1.40 layouts a record may take: its own and the one of the shader map slot. 3.02 shares
    one record between factories with the same bytecode, so the record can name another factory than the slot."""
    own = e.rec.vf_name[0] if e.rec.vf is not None else None
    return [own] + ([slot] if slot and slot != own else [])


def layout_ok(c: Entry, layout: Layout, slot: str | None = None) -> bool:
    """A material pixel shader parses as the 841 layout; any other record has the size log of a 1.40 record of the
    same type and vertex factory."""
    if 'PixelShader' in c.type and c.type in RULES['ps_extra']:
        sizes = c.rec.sizes
        return sum(1 for p in range(HEAD, len(sizes) - 60) if _material_ps_841(sizes, c.rec.prims, p)) == 1
    return any(_log(c.rec) in layout.samples.get((c.type, vf), {}) for vf in _factories(c, slot))


def convert(e: Entry, layout: Layout, slot: str | None = None) -> tuple:
    """(841 entry, how). Tries the insert rule of the type first. When the result is not a 1.40 layout, removes unbound
    blocks to get the layout of a 1.40 record of the same type and vertex factory, with the most equal parameters."""
    ruled = None
    try:
        c = to_841(e, layout)
        if layout_ok(c, layout, slot):
            return c, 'rule'
        ruled = c
        first = 'the target does not have the layout from the insert rule'
    except ValueError as ex:
        first = str(ex)
        if 'VertexShader' in e.type and 'is bound' in first:
            ruled = _near_unbound(e, layout)
        if first.startswith('no layout rule'):
            # Types that only SM5 compiles have no learnt rule. Their 893 records can already have a 1.40 layout.
            c = to_841(e, layout, [])
            if layout_ok(c, layout, slot):
                return c, 'converted, the layout is the same in both versions'
    params = e.rec.prims[HEAD:]
    best = None
    samples = {}
    for vf in _factories(e, slot):
        samples.update(layout.samples.get((e.type, vf), {}))
    for log, sample in samples.items():
        extra = len(params) - len(sample)
        if extra <= 0 or extra % 3:
            continue
        r = _align(params, sample, extra // 3)
        if r and (best is None or r[1] / len(sample) > best[1] / best[2]):
            c = to_841(e, layout, [HEAD + i for i in r[0]])
            if _log(c.rec) == log:
                best = (c, r[1], len(sample))
    if not best and ruled is not None and 'VertexShader' in e.type and not os.environ.get('SHADERPORT_STRICT'):
        # Material parameters such as a world position offset give layouts that no 1.40 material has.
        return ruled, 'converted by the insert rule to a layout that no record of the target has'
    if not best:
        raise ValueError('%s. No record of the target of this type and vertex factory matches.' % first)
    return best[0], 'converted to the layout of a record of the target, %d of %d parameters are equal' % (best[1], best[2])


def _near_unbound(e: Entry, layout: Layout) -> Entry | None:
    """The entry with each bound block of the insert rule replaced by the nearest unbound block within 6
    primitives. Extra material parameters can move the inserted block by a few primitives."""
    r, blocks = e.rec, []
    try:
        rule = inserted_blocks(e)
    except ValueError:
        return None
    for a in rule:
        free = [b for b in range(max(HEAD, a - 6), a + 7)
                if r.sizes[b:b + 3] == [2, 2, 2] and not r.u16(b + 1) and b not in blocks]
        if not free:
            return None
        blocks.append(min(free, key=lambda b: abs(b - a)))
    try:
        return to_841(e, layout, sorted(blocks))
    except ValueError:
        return None


def port_shader(e: Entry, layout: Layout, slot: str | None = None) -> tuple:
    """(841 entry to embed or None, Id of a 1.40 shader to use or None, how). A 1.40 shader with the same bytecode
    first, then the converted record when the insert rule gives a 1.40 layout, then a 1.40 vertex shader with the
    same outputs, then the record with the layout of a 1.40 record."""
    c, how = convert(e, layout, slot)
    same = layout.same_code(c)
    if same:
        return None, same, 'replaced by a shader of the target with the same bytecode'
    if how == 'rule':
        return c, None, 'converted'
    if 'VertexShader' in e.type:
        twin = layout.same_outputs(e)
        if twin:
            return None, twin, 'replaced by a vertex shader of the target with the same outputs'
    return c, None, how


def port_shader_302(e: Entry, layout: Layout, slot: str | None = None, old: bool = False) -> tuple:
    """Like `port_shader`, for 3.02 and the editor: the type and vertex factory hashes change. Only a shader of the 1.40 game
    (`old`) needs another layout. Gives the entry also when the target has a shader with the same bytecode."""
    if e.type not in layout.type_hash:
        raise ValueError('the target has no shader of type %s' % e.type)
    if old:
        try:
            e = to_893(e)
        except ValueError:
            if not any(_log(e.rec) in layout.samples.get((e.type, vf), {}) for vf in _factories(e, slot)):
                raise
    r = e.rec
    prims = list(r.prims)
    prims[9] = layout.type_hash[e.type]
    if r.vf is not None:
        if r.vf_name[0] not in layout.vf_hash:
            raise ValueError('the target has no vertex factory %s' % r.vf_name[0])
        prims[r.vf] = layout.vf_hash[r.vf_name[0]]
    c = Entry(e.type_name, e.sid, layout.source_hash[e.type], Record(r.type_name, r.vf_name, r.vf, prims, r.skips))
    same = layout.same_code(c)
    if same:
        return c, same, 'replaced by a shader of the target with the same bytecode'
    return c, None, 'converted'


def same_layout(a: Entry, b: Entry) -> bool:
    """True when two records have the same size log apart from the bytecode."""
    sa, sb = a.rec.sizes, b.rec.sizes
    return len(sa) == len(sb) and all(x == y for i, (x, y) in enumerate(zip(sa, sb)) if i != 3)


# The ShaderCache export

def cache_blob(pkg: Package, head: bytes, entries: list, maps: list, version: int, licensee: int) -> tuple:
    """Export data of a ShaderCache, and the [(offset, target offset)] relocations of the data."""
    data = bytearray(struct.pack('<iii', -1, pkg.name('None'), 0) + head + struct.pack('<i', len(entries)))
    rels = []
    for e in entries:
        b, r = e.to_bytes(pkg.name)
        rels += [(len(data) + a, len(data) + t) for a, t in r]
        data += b
    data += struct.pack('<i', len(maps))
    for m in maps:
        b, r = m.to_bytes(pkg.name, version, licensee)
        rels += [(len(data) + a, len(data) + t) for a, t in r]
        data += b
    return bytes(data), rels


def add_cache_export(pkg: Package, name: str, head: bytes, entries: list, maps: list, version: int = 841,
                     licensee: int = 2) -> int:
    """Appends a ShaderCache export with these shaders and maps. Returns the export index."""
    data, rels = cache_blob(pkg, head, entries, maps, version, licensee)
    cls = pkg.import_path('Core', 'Class', 'Engine.ShaderCache')
    pkg.exports.append(Export(cls, 0, 0, name, 0, 0, 0x0007000000000000, 0, [], b'\0' * 16, 0, data))
    pkg.exports[-1].abs_rels = rels
    if len(pkg.depends) == len(pkg.exports) - 1:
        pkg.depends.append([])
    return len(pkg.exports)


def cache_rels(pkg: Package, e: Export) -> list:
    """The [(offset, target offset)] relocations of a loaded ShaderCache export, both from the export start."""
    d, base = e.data, e.old_offset
    rels = []

    def rel(at, target):
        if not at < target <= len(d) or _i32(d, at) != base + target:
            raise ValueError('%s: no skip offset at %d' % (e.name, at))
        rels.append((at, target))
    q = 25
    for _ in range(_i32(d, 21)):
        rec = q + ENTRY_HEAD
        end = _i32(d, q + 44) - base
        rel(q + 44, end)
        n = _i32(d, rec)
        sizes = struct.unpack_from('<%dH' % n, d, rec + 4)
        vf = next((i for i in range(HEAD, n) if sizes[i] == 20), None)
        o = rec + 4 + 2 * n
        starts = []
        for i, s in enumerate(sizes):
            o += 8 if i in (9, vf) else 0
            starts.append(o)
            o += s
        if o != end:
            raise ValueError('%s: the record at %d does not end at its skip offset' % (e.name, q))
        starts.append(o)
        for i in range(HEAD, n):
            if sizes[i] == 4 and _i32(d, starts[i]) - base in starts[i + 1:]:
                rel(starts[i], _i32(d, starts[i]) - base)
        q = end
    maps = _i32(d, q)
    q += 4
    for _ in range(maps):
        w = _Walker(pkg, d, q)
        w.param_set()
        q = _i32(d, w.o + 8) - base
        rel(w.o + 8, q)
    if q != len(d):
        raise ValueError('%s: %d bytes after the last map' % (e.name, len(d) - q))
    return rels


def read_cache_export(pkg: Package, idx: int, data: bytes | None = None) -> dict:
    """Parses a ShaderCache export of a saved package: {'shaders': [(type, Id)], 'maps': [base]}; checks every offset."""
    e = pkg.exports[idx - 1]
    d = pkg.data
    o = e.old_offset + 12
    n = _i32(d, o + 9)
    q = o + 13
    out = {'platform': _i32(d, o + 4), 'shaders': [], 'maps': []}
    for _ in range(n):
        i, num = struct.unpack_from('<ii', d, q)
        out['shaders'].append((pkg.names[i][0], bytes(d[q + 8:q + 24]).hex()))
        q = _i32(d, q + 44)
    n = _i32(d, q)
    q += 4
    for _ in range(n):
        w = _Walker(pkg, d, q)
        key = w.param_set()
        ver, lic, end = struct.unpack_from('<iii', d, w.o)
        out['maps'].append((key[0], ver, lic))
        q = end
    if q != e.old_offset + len(e.data):
        raise ValueError('the ShaderCache export ends at %d, but the export data ends at %d' % (q, e.old_offset + len(e.data)))
    return out
