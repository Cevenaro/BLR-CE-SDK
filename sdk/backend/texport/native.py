"""The data after the properties of an object, moved to another package and to the layout of another version. 1.40 has the
841 layout. 3.02 (893) and the editor (864) share the 893 layout."""
from __future__ import annotations

import struct

from . import texture
from .material import read_param_set, write_param_set
from .net140 import tag_start
from .upk import Package

OLD = 852       # the last version with the 841 layout
# The mobile part of a texture that has no mobile data.
MOBILE = struct.pack('<iiIIiii', 0, 0, 0x21, 0, -1, -1, 0)
BLEND_MODES = ('BLEND_Opaque', 'BLEND_Masked', 'BLEND_Translucent', 'BLEND_Additive', 'BLEND_Modulate', 'BLEND_ModulateAndAdd',
               'BLEND_SoftMasked', 'BLEND_AlphaComposite', 'BLEND_DitheredTranslucent')
MATERIALS = ('Material', 'DecalMaterial')
INSTANCES = ('MaterialInstanceConstant', 'MaterialInstanceTimeVarying', 'LandscapeMaterialInstanceConstant')
TEXTURES = ('Texture2D', 'TextureFlipBook')
# Native data without names, references or file offsets, equal in all versions.
PLAIN = ('AnimSequence', 'Font', 'MultiFont', 'RB_BodySetup', 'PhysicsAssetInstance')
# Classes that hold only bulk data after the properties.
BULKS = {'TextureCube': 1, 'TextureRenderTarget2D': 1, 'TextureRenderTargetCube': 1, 'TextureMovie': 2, 'SoundNodeWave': 0}


def sound_bulks(version: int) -> int:
    """The number of bulk data blocks of a SoundNodeWave. Each new platform added one."""
    return 4 + sum(version >= v for v in (845, 851, 854, 868, 869))


class NativeError(ValueError):
    pass


class Cursor:
    """Walks native data and notes the names, the references and the inline bulk data."""

    def __init__(self, data: bytes, at: int = 0):
        self.d, self.o = data, at
        self.names, self.refs, self.bulks, self.unused, self.lods = [], [], [], [], []

    def get(self, fmt: str):
        v = struct.unpack_from('<' + fmt, self.d, self.o)
        self.o += struct.calcsize('<' + fmt)
        return v if len(v) > 1 else v[0]

    def count(self, size: int = 1) -> int:
        n = self.get('i')
        if n < 0 or self.o + n * size > len(self.d):
            raise NativeError('bad count %d' % n)
        return n

    def name(self):
        self.names.append(self.o)
        self.o += 8

    def ref(self):
        self.refs.append(self.o)
        self.o += 4

    def array(self, size: int):
        n = self.count(size)
        self.o += n * size

    def buffer(self) -> tuple:
        """A resource array: (element size, count, offset of the data)"""
        size, n = self.get('ii')
        if size < 0 or n < 0 or self.o + size * n > len(self.d):
            raise NativeError('bad resource array (%d elements of %d bytes)' % (n, size))
        self.o += size * n
        return size, n, self.o - size * n

    def bulk(self):
        at = self.o
        flags, _, size, _ = self.get('IIii')
        if not flags & 0x21:
            self.bulks.append(at)       # the engine checks the file position of empty data too
            self.o += max(size, 0)
        elif flags & texture.BULK_UNUSED:
            self.unused.append(at)


def static_mesh(tail: bytes, old: bool) -> tuple:
    """(cursor, offset of the 4 bytes that only the 893 layout has). `old`: the 841 layout."""
    c = Cursor(tail, 28)
    c.ref()             # body setup
    c.o += 24
    c.buffer()          # collision tree: nodes, triangles
    c.buffer()
    c.get('i')
    gap = c.o
    if not old:
        c.get('i')
    c.o += 12
    for _ in range(c.count()):
        lod = {'raw': c.o, 'elements': [], 'colours': None}
        c.bulk()
        lod['raw end'] = c.o
        for _ in range(c.count()):
            c.ref()     # material
            lod['elements'].append((*struct.unpack_from('<ii', tail, c.o + 12), struct.unpack_from('<i', tail, c.o + 28)[0]))
            c.o += 32
            c.array(8)
            c.o += 1
        c.o += 8
        lod['positions'] = c.buffer()
        lod['coords'], _, _, lod['full'] = c.get('iiii')
        lod['vertices'] = c.buffer()
        if c.get('ii')[1]:
            lod['colours'] = c.buffer()
        c.get('i')
        lod['indices'] = c.buffer()
        c.buffer()      # wireframe
        c.buffer()      # edges
        c.lods.append(lod)
    return c, gap


def skeletal_mesh(tail: bytes, colours: bool = False, zombie: bool = True) -> Cursor:
    c = Cursor(tail, 28)
    for _ in range(c.count(4)):
        c.ref()
    c.o += 24
    for _ in range(c.count(52)):
        c.name()
        c.o += 44
    c.get('i')
    for _ in range(c.count()):
        c.array(13)     # sections
        c.o += 5
        c.buffer()
        c.array(2)
        for _ in range(c.count()):
            c.get('i')
            c.array(61)
            c.array(68)
            c.array(2)
            c.o += 12
        c.get('ii')
        c.array(1)
        c.bulk()
        c.get('i')
        coords, _, _ = c.get('iii')
        c.o += 24
        c.buffer()
        if colours:
            c.buffer()
        if c.count():
            raise NativeError('the mesh has extra bone influences')
        c.o += 5
        c.buffer()      # adjacency for tessellation
    for _ in range(c.count(12)):        # bone numbers by name
        c.name()
        c.get('i')
    if any(c.get('3i')):
        raise NativeError('the mesh has collision per bone or breakable bones')
    if zombie:
        c.get('2f')
    for _ in range(c.count(4)):
        c.ref()         # clothing
    c.array(4)
    c.get('i')
    return c


def put(data: bytes, c: Cursor, name, ref) -> bytes:
    """Gives every noted name and reference the index of the new package."""
    out = bytearray(data)
    for o in c.names:
        out[o:o + 8] = name(data, o)
    for o in c.refs:
        struct.pack_into('<i', out, o, ref(struct.unpack_from('<i', data, o)[0]))
    return bytes(out)


def resource(src: Package, tail: bytes, new: bool, ref, blend: int) -> tuple:
    """(material resource for the new package, end offset in `tail`, material Id). `new`: write the 893 layout."""
    old = src.version <= OLD
    o = 0 if old else 4
    errors, deps = struct.unpack_from('<ii', tail, o)
    if errors:
        raise NativeError('the material has compile errors')
    o += 8 * deps           # the texture dependencies, which only the editor uses
    c = Cursor(tail, o + 32)
    n = c.count(4)
    textures = c.get('%di' % n) if n else ()
    middle = c.o
    c.o += 24
    c.array(16)
    c.o += 4
    out = struct.pack('<I', 1) if new else b''
    out += bytes(8) + tail[o + 8:o + 36] + b''.join(struct.pack('<i', ref(r)) for r in (textures if n != 1 else (textures,))) + tail[middle:c.o]
    if new:
        out += struct.pack('<iii', blend, 0, blend == 1) if old else tail[c.o:c.o + 12]
    if not old:
        c.o += 12
    if c.o > len(tail):
        raise NativeError('the material resource is cut off')
    return out, c.o, tail[o + 12:o + 28].hex()


def resource_textures(src: Package, tail: bytes) -> list:
    """The references to the textures that the shaders of a material use."""
    if not tail:
        return []
    o = 0 if src.version <= OLD else 4
    n, = struct.unpack_from('<i', tail, o + 32 + 8 * struct.unpack_from('<i', tail, o + 4)[0])
    return list(struct.unpack_from('<%di' % n, tail, o + 36 + 8 * struct.unpack_from('<i', tail, o + 4)[0]))


def references(src: Package, cls: str, props: list, tail: bytes) -> list:
    """The references in the native data of a mesh."""
    if cls == 'StaticMesh':
        c = static_mesh(tail, src.version <= OLD)[0]
    elif cls == 'SkeletalMesh':
        c = skeletal_mesh(tail, any(q.name == 'bHasVertexColors' and q.bool for q in props), src.licensee > 0)
    else:
        return []
    return [struct.unpack_from('<i', tail, o)[0] for o in c.refs]


def bulk_headers(cls: str, props: list, tail: bytes, version: int) -> Cursor:
    """A cursor that knows every bulk data header in the native data of an object."""
    if cls == 'StaticMesh':
        c = static_mesh(tail, version <= OLD)[0]
    elif cls == 'SkeletalMesh':
        c = skeletal_mesh(tail, any(q.name == 'bHasVertexColors' and q.bool for q in props))
    else:
        c = Cursor(tail)
        c.bulk()
        if cls in BULKS:
            while c.o < len(tail):
                c.bulk()
        else:
            def mips():
                for _ in range(c.count(24)):
                    c.bulk()
                    c.get('ii')
            mips()
            c.o += 16           # the Id of the texture file cache
            if version >= 864:
                mips()          # PVRTC
                c.get('i')
                mips()          # ATITC
                c.bulk()        # Flash
                mips()          # ETC
    return c


def has_bulks(cls: str) -> bool:
    return cls in BULKS or cls in TEXTURES + ('StaticMesh', 'SkeletalMesh', 'LightMapTexture2D', 'ShadowMapTexture2D')


def editor_bulks(cls: str, props: list, tail: bytes, rels: list) -> tuple:
    """(native data, offsets of the inline bulk data) for the editor. A game marks the data that it left out as unused. The editor
    keeps such data empty: with the mark, it saves a wrong file position and cannot load the package again."""
    if not tail or not has_bulks(cls):
        return tail, rels
    out = bytearray(tail)
    unused = bulk_headers(cls, props, tail, 864).unused
    for o in unused:
        out[o:o + 16] = bytes(16)
    return bytes(out), list(rels) + unused


def wrong_positions(src: Package, e) -> list:
    """[(offset in the data, right value)] of inline bulk data headers that name another file position. The editor stops when it
    loads such an object."""
    cls = src.class_of(e)
    start = tag_start(src, e.data) if has_bulks(cls) and not e.name.startswith('Default__') else None
    if start is None:
        return []
    props, end = src.props(e.data, start)
    return [(end + b + 12, e.old_offset + end + b + 16) for b in bulk_headers(cls, props, bytes(e.data[end:]), src.version).bulks
            if struct.unpack_from('<i', e.data, end + b + 12)[0] != e.old_offset + end + b + 16]


def with_triangles(tail: bytes) -> tuple:
    """(static mesh data of the 893 layout with the raw triangles of each detail level, offsets of the bulk data)"""
    from .editable import raw_triangles
    c = static_mesh(tail, False)[0]
    out, at, rels = bytearray(), 0, []
    for lod in c.lods:
        out += tail[at:lod['raw']]
        at = lod['raw end']
        if at - lod['raw'] > 16:
            rels.append(len(out))
            out += tail[lod['raw']:at]
            continue
        data = raw_triangles(tail, lod)
        rels.append(len(out))
        out += struct.pack('<Iiii', 0, lod['indices'][1] // 3, len(data), 0) + data
    return bytes(out + tail[at:]), rels


def convert(src: Package, cls: str, props: list, tail: bytes, dst: Package, new: bool, name, ref, blend: int = 0) -> tuple:
    """(native data for `dst`, offsets of the inline bulk data, shader map key or None). `new`: `dst` has the 893 layout.
    `name` and `ref` give the stored name and the reference of the new package, `blend` the blend mode of the material."""
    old = src.version <= OLD
    if cls in MATERIALS:
        out, end, mid = resource(src, tail, new, ref, blend)
        if end != len(tail):
            raise NativeError('%d bytes after the material resource' % (len(tail) - end))
        return out, [], (mid, (), (), (), ())
    if cls in INSTANCES:
        if not tail:
            return b'', [], None
        out, end, _ = resource(src, tail, new, ref, blend)
        key, stop = read_param_set(src, tail, end)
        if stop != len(tail):
            raise NativeError('%d bytes after the static parameters' % (len(tail) - stop))
        return out + write_param_set(dst, key), [], key
    if cls == 'StaticMesh':
        c, gap = static_mesh(tail, old)
        out = put(tail, c, name, ref)
        if old == (not new):
            return out, c.bulks, None
        if new:
            return out[:gap] + bytes(4) + out[gap:] + bytes(8), [b + 4 * (b > gap) for b in c.bulks], None
        if any(out[-8:]):
            raise NativeError('unexpected data at the end of the static mesh')
        return out[:gap] + out[gap + 4:-8], [b - 4 * (b > gap) for b in c.bulks], None
    if cls == 'SkeletalMesh':
        c = skeletal_mesh(tail, any(q.name == 'bHasVertexColors' and q.bool for q in props))
        if c.o != len(tail):
            raise NativeError('%d bytes after the skeletal mesh' % (len(tail) - c.o))
        return put(tail, c, name, ref), c.bulks, None
    if cls in BULKS:
        c, ends = Cursor(tail), []
        while c.o < len(tail):
            c.bulk()
            ends.append(c.o)
        if c.o != len(tail) or BULKS[cls] and len(ends) != BULKS[cls]:
            raise NativeError('%d bytes of bulk data in %d parts' % (len(tail), len(ends)))
        if cls == 'SoundNodeWave':
            more = sound_bulks(dst.header[0]) - len(ends)
            if more >= 0:
                c.bulks += range(len(tail), len(tail) + 16 * more, 16)
                tail += bytes(16 * more)
            else:
                tail = tail[:ends[more - 1]]
        return tail, [b for b in c.bulks if b < len(tail)], None
    if cls in PLAIN or tail in (b'', bytes(4)):
        return tail, [], None
    raise NativeError('the SDK does not know the %d bytes of native data of this class' % len(tail))


def texture_object(src: Package, e, new: bool, tfc_dir, tfc, stock=None, path: str = '', editable: bool = False) -> tuple:
    """(native data, offsets of the inline bulk data, texture file cache is used, mips left out) of a 2D texture. `tfc`:
    the new texture file cache, None to put every mip inline. `editable`: add the source picture."""
    t = texture.parse(src, e)
    cache = texture.name_value(src, t.prop('TextureFileCacheName'))
    file = lambda m: m.tfc or texture.find_tfc(tfc_dir, cache)
    dropped = 0
    if stock is not None:
        texture.complete_mips(t, path, texture.find_tfc(tfc_dir, cache) if cache else None, stock)
    if tfc is None:
        if texture.left_out_mips(t) == len(t.mips):
            raise NativeError('the texture has no mip with data')
        dropped = texture.drop_left_out_mips(t)
    out, rels, streamed = bytearray(), [], False
    if editable:
        from .editable import source_picture
        m = t.mips[0]
        data = m.payload
        if m.flags & texture.BULK_SEPARATE:
            data = texture.read_at(file(m), m.offset, m.size)
        data = texture.read_chunk_bytes(data, 0) if m.flags & texture.BULK_LZO else data
        picture = source_picture(data, m.width, m.height, texture.name_value(src, t.prop('Format')) or 'PF_A8R8G8B8')
        if picture:
            t.source_art = 0, len(picture), len(picture), 0, picture
    art = t.source_art
    out += struct.pack('<Iiii', *art[:3], 0) + (art[4] or b'')
    if art[4] is not None:
        rels.append(0)
    out += struct.pack('<i', len(t.mips))
    for m in t.mips:
        flags, size, data = m.flags, m.size, m.payload
        separate = flags & texture.BULK_SEPARATE and not flags & texture.BULK_UNUSED
        if tfc is None:
            if separate:
                data = texture.read_at(file(m), m.offset, m.size)
            if data is not None and flags & texture.BULK_LZO:
                data = texture.read_chunk_bytes(data, 0)
            flags, size = 0, len(data or b'')
            out_count = size
        else:
            out_count = m.count
        if separate and tfc is not None:
            out += struct.pack('<Iiii', flags, out_count, size, tfc.add(file(m), m.offset, m.size))
            streamed = True
        elif data is not None:
            rels.append(len(out))
            out += struct.pack('<Iiii', flags, out_count, size, 0) + data
        else:
            out += struct.pack('<Iiii', flags, out_count, size, m.offset)
        out += struct.pack('<ii', m.width, m.height)
    out += tfc.guid if streamed else t.tfc_guid
    out += t.rest[:4] + (MOBILE if new else b'')
    return bytes(out), rels, streamed, dropped, t
