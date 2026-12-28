"""Opens packages, shows their objects, and exports objects to files that other programs read."""
from __future__ import annotations

import collections
import os
import re
import struct

import numpy as np
from PIL import Image, ImageDraw

from texport import texture
from texport.net140 import forced_root
from texport.upk import Package

from . import mesh, props

TEXTURES = ('Texture2D', 'LightMapTexture2D', 'ShadowMapTexture2D', 'TerrainWeightMapTexture', 'TextureFlipBook')
MATERIALS = ('Material', 'DecalMaterial', 'MaterialInstanceConstant', 'MaterialInstanceTimeVarying')
FORMATS = {'texture': ('png', 'tga', 'dds'), 'mesh': ('obj', 'psk'), 'sound': ('ogg',), 'text': ('t3d', 'bin')}
DDS_FOURCC = {'PF_DXT1': b'DXT1', 'PF_DXT3': b'DXT3', 'PF_DXT5': b'DXT5'}

SCRIPT = {'Class', 'Function', 'ScriptStruct', 'Enum', 'Const', 'State', 'Package', 'MetaData', 'TextBuffer'}
# Objects that only work inside a map, and tables of the engine.
MAP_ONLY = {'Level', 'World', 'Model', 'Polys', 'ModelComponent', 'Terrain', 'TerrainComponent', 'TerrainWeightMapTexture',
            'LightMapTexture2D', 'ShadowMapTexture2D', 'ShadowMap1D', 'ShadowMap2D', 'NavigationMeshBase', 'Landscape',
            'LandscapeComponent', 'ShaderCache', 'PersistentCookerData', 'GuidCache', 'ObjectReferencer', 'ObjectRedirector'}


class ObjectError(Exception):
    pass


class Packages:
    """Keeps the last opened packages in memory."""

    def __init__(self, keep: int = 4):
        self.keep, self.open_ = keep, collections.OrderedDict()

    def open(self, path: str) -> Package:
        key = (os.path.normcase(os.path.abspath(path)), os.path.getmtime(path))
        if key not in self.open_:
            self.open_[key] = Package.load(path, bulk=False)
            while len(self.open_) > self.keep:
                self.open_.popitem(last=False)
        self.open_.move_to_end(key)
        return self.open_[key]


def kind(cls: str) -> str:
    if cls in TEXTURES:
        return 'texture'
    if cls in mesh.READERS:
        return 'mesh'
    if cls in MATERIALS:
        return 'material'
    return 'sound' if cls == 'SoundNodeWave' else ''


def formats(cls: str) -> list:
    k = kind(cls)
    return list(FORMATS.get(k, ())) + list(FORMATS['text'])


def stem_of(file: str) -> str:
    """The name of a package file, without the ending of the seek-free copy."""
    s = os.path.splitext(os.path.basename(file))[0]
    return s[:-3] if s.lower().endswith('_sf') else s


def full_path(p: Package, i: int, file: str) -> str:
    """The path of an object with its package. A game file also holds copies of objects of other packages."""
    path = p.path_of(i)
    return path if forced_root(p, i) else stem_of(file) + '.' + path


def outermost(p: Package, i: int) -> int:
    """The outermost object around an object, below the groups of the package."""
    while p.exports[i - 1].outer > 0 and p.class_of(p.exports[p.exports[i - 1].outer - 1]) != 'Package':
        i = p.exports[i - 1].outer
    return i


def is_asset(p: Package, i: int) -> bool:
    """An object that the Content Browser of the editor can show: not a part of another object, a script or a map."""
    e = p.exports[i - 1]
    return (p.class_of(e) not in SCRIPT | MAP_ONLY and outermost(p, i) == i and not e.name.startswith('Default__'))


def rows(p: Package) -> list:
    return [{'index': i, 'path': full_path(p, i, p.path), 'class': p.class_of(e), 'size': len(e.data), 'asset': is_asset(p, i)}
            for i, e in enumerate(p.exports, 1)]


def tfc_dirs(p: Package, extra=()) -> list:
    """Folders that can hold the texture cache files of a package."""
    out, d = [os.path.dirname(p.path)], os.path.dirname(p.path)
    for _ in range(4):
        d = os.path.dirname(d)
        for sub in ('CookedPCConsole', ''):
            out.append(os.path.join(d, sub) if sub else d)
    return [x for x in dict.fromkeys(list(extra) + out) if os.path.isdir(x)]


def mip_image(p: Package, idx: int, mip: int | None = None, max_size: int = 1024, dirs=()) -> tuple:
    """(RGBA image, mip) of a texture. Without `mip`: the largest mip at most `max_size` wide that has data."""
    e = p.exports[idx - 1]
    t = texture.parse(p, e)
    order = [mip] if mip is not None else [k for k, m in enumerate(t.mips) if max(m.width, m.height) <= max_size] + list(
        range(len(t.mips)))
    last = 'the texture has no mips'
    for k in order:
        try:
            data, w, h, fmt = mip_data(p, idx, k, dirs)
            return texture.decode(data, w, h, fmt), k
        except (OSError, ValueError) as ex:
            last = str(ex)
    raise ObjectError('No mip has a preview: %s' % last)


def mip_data(p: Package, idx: int, mip: int, dirs=()) -> tuple:
    e = p.exports[idx - 1]
    t = texture.parse(p, e)
    m = t.mips[mip]
    if m.flags & texture.BULK_UNUSED:
        raise ValueError('mip %d is not in the game files' % mip)
    if m.payload is None and m.flags & texture.BULK_SEPARATE:
        name = texture.name_value(p, t.prop('TextureFileCacheName'))
        for d in tfc_dirs(p, dirs):
            if os.path.exists(os.path.join(d, '%s.tfc' % name)):
                return texture.mip_bytes(p, e, mip, d)
        raise ValueError('%s.tfc is not in the folders of the game' % name)
    return texture.mip_bytes(p, e, mip, '')


def describe(p: Package, idx: int, reader: props.Reader) -> dict:
    e = p.exports[idx - 1]
    cls = p.class_of(e)
    out = {'index': idx, 'path': p.path_of(idx), 'class': cls, 'size': len(e.data), 'kind': kind(cls), 'formats': formats(cls),
           'archetype': reader.ref(p, e.archetype), 'outer': reader.ref(p, e.outer), 'package': p.path, 'version': p.version,
           'info': []}
    out.update(reader.object(p, idx))
    try:
        if out['kind'] == 'texture':
            t = texture.parse(p, e)
            out['mips'] = [{'width': m.width, 'height': m.height, 'where': _where(m)} for m in t.mips]
            i = texture.info(p, e)
            out['info'] = ['%s, %d x %d, %d mips' % (i['format'], i['size'][0], i['size'][1], i['mips']),
                           'Texture cache file: %s' % (i['tfc'] or 'none')]
        elif out['kind'] == 'mesh':
            m = mesh.read(p, idx)
            lo, hi = m.bounds
            out['info'] = ['%d points, %d triangles, %d bones' % (len(m.points), len(m.faces), len(m.bones)),
                           'Size: %.0f x %.0f x %.0f units' % tuple(hi - lo)]
            out['materials'] = [s[0] for s in m.sections]
    except (mesh.MeshError, ValueError, struct.error, IndexError) as ex:
        out['info'] = ['The %s does not read: %s' % (out['kind'], ex)]
    return out


def _where(m) -> str:
    if m.flags & texture.BULK_UNUSED:
        return 'not in the game files'
    return 'texture cache file' if m.flags & texture.BULK_SEPARATE else 'package'


def draw(m: mesh.Mesh, size: int = 512, yaw: float = 35, pitch: float = 20) -> Image.Image:
    """A shaded picture of a mesh."""
    a, b = np.radians(yaw), np.radians(pitch)
    fwd = np.array([-np.cos(b) * np.cos(a), -np.cos(b) * np.sin(a), -np.sin(b)])
    right = np.array([-np.sin(a), np.cos(a), 0])
    up = np.cross(right, fwd)
    lo, hi = m.bounds
    pts = m.points - (lo + hi) / 2
    x, y, z = pts @ right, pts @ up, pts @ fwd
    scale = size * 0.46 / max(np.abs(x).max(), np.abs(y).max(), 1e-3)
    sx, sy = size / 2 + x * scale, size / 2 - y * scale
    f = m.faces
    n = np.cross(pts[f[:, 1]] - pts[f[:, 0]], pts[f[:, 2]] - pts[f[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-9)[:, None]
    light = np.array([0.35, 0.25, 0.9]) @ np.array([right, -fwd, up])
    shade = 0.25 + 0.75 * np.abs(n @ (light / np.linalg.norm(light)))
    img = Image.new('RGB', (size, size), (46, 46, 46))
    d = ImageDraw.Draw(img)
    for i in np.argsort(-z[f].mean(1)):
        c = int(70 + 150 * shade[i])
        d.polygon([(sx[j], sy[j]) for j in f[i]], fill=(c, c, c))
    return img


def preview(p: Package, idx: int, out: str, size: int = 512, mip: int | None = None, channel: str = 'rgb', dirs=()) -> dict:
    """Writes a PNG picture of a texture or a mesh."""
    k = kind(p.class_of(p.exports[idx - 1]))
    if k == 'texture':
        img, used = mip_image(p, idx, mip, size, dirs)
        full = Image.fromarray(img, 'RGBA')
        pic = {'rgb': lambda: full.convert('RGB'), 'alpha': lambda: full.getchannel('A'), 'rgba': lambda: full}[channel]()
        pic.save(out)
        return {'picture': out, 'mip': used, 'width': pic.width, 'height': pic.height}
    if k == 'mesh':
        pic = draw(mesh.read(p, idx), size)
        pic.save(out)
        return {'picture': out, 'width': pic.width, 'height': pic.height}
    raise ObjectError('%s has no picture.' % p.class_of(p.exports[idx - 1]))


def geometry(p: Package, idx: int, out: str) -> dict:
    """Writes the mesh for the 3D view: counts, then points, normals, texture coordinates and triangles."""
    m = mesh.read(p, idx)
    with open(out, 'wb') as f:
        f.write(struct.pack('<ii', len(m.points), len(m.faces)))
        for a, t in ((m.points, '<f4'), (m.normals, '<f4'), (m.uvs, '<f4'), (m.faces, '<i4')):
            f.write(a.astype(t).tobytes())
    return {'file': out, 'sections': [{'material': a, 'first': b, 'count': c} for a, b, c in m.sections]}


def dds(data: bytes, w: int, h: int, fmt: str) -> bytes:
    if fmt in DDS_FOURCC:
        pf = struct.pack('<II4s5I', 32, 4, DDS_FOURCC[fmt], 0, 0, 0, 0, 0)
    elif fmt == 'PF_A8R8G8B8':
        pf = struct.pack('<II4s5I', 32, 0x41, b'\0' * 4, 32, 0xff0000, 0xff00, 0xff, 0xff000000)
    elif fmt == 'PF_G8':
        pf = struct.pack('<II4s5I', 32, 0x20000, b'\0' * 4, 8, 0xff, 0, 0, 0)
    else:
        raise ObjectError('A DDS file of %s is not supported.' % fmt)
    return b'DDS ' + struct.pack('<7I44x', 124, 0x1007, h, w, 0, 0, 1) + pf + struct.pack('<5I', 0x1000, 0, 0, 0, 0) + data


def obj_text(m: mesh.Mesh, name: str) -> str:
    out = ['# %s' % name, 'o %s' % name]
    out += ['v %.5f %.5f %.5f' % (x, z, y) for x, y, z in m.points]
    out += ['vt %.6f %.6f' % (u, 1 - v) for u, v in m.uvs]
    out += ['vn %.4f %.4f %.4f' % (x, z, y) for x, y, z in m.normals]
    for mat, first, count in m.sections:
        out.append('usemtl %s' % (mat.rsplit('.', 1)[-1] or 'None'))
        out += ['f %d/%d/%d %d/%d/%d %d/%d/%d' % ((a,) * 3 + (c,) * 3 + (b,) * 3) for a, b, c in m.faces[first:first + count] + 1]
    return '\n'.join(out) + '\n'


def psk(m: mesh.Mesh) -> bytes:
    """An ActorX file, which the import plug-ins of 3D programs read. Y is mirrored, as the editor expects."""
    def chunk(tag, size, items):
        return struct.pack('<20siii', tag, 1999801, size, len(items)) + b''.join(items)
    mat = np.zeros(len(m.points), np.int32)
    face_mat = np.zeros(len(m.faces), np.int32)
    for k, (_, first, count) in enumerate(m.sections):
        face_mat[first:first + count] = k
        mat[m.faces[first:first + count].ravel()] = k
    bones = m.bones or [('Root', 0, (0, 0, 0), (0, 0, 0, 1))]
    kids = collections.Counter(b[1] for i, b in enumerate(bones) if i)
    items = [struct.pack('<64siii4f3f4f', b[0].encode('cp1252', 'replace'), 0, kids[i], b[1], b[3][0], -b[3][1], b[3][2],
                         b[3][3] if i else -b[3][3], b[2][0], -b[2][1], b[2][2], 0, 0, 0, 0) for i, b in enumerate(bones)]
    weights = []
    if m.weights is not None:
        for i, (bs, ws) in enumerate(zip(*m.weights)):
            weights += [struct.pack('<fii', w, i, b) for b, w in zip(bs, ws) if w > 0]
    else:
        weights = [struct.pack('<fii', 1, i, 0) for i in range(len(m.points))]
    wide = len(m.points) > 65535
    if wide:
        raise ObjectError('The PSK format holds 65535 points. The mesh has %d.' % len(m.points))
    return b''.join((
        chunk(b'ACTRHEAD', 0, []),
        chunk(b'PNTS0000', 12, [struct.pack('<3f', x, -y, z) for x, y, z in m.points]),
        chunk(b'VTXW0000', 16, [struct.pack('<HHffBBH', i, 0, u, v, int(k), 0, 0) for i, ((u, v), k) in enumerate(zip(m.uvs, mat))]),
        chunk(b'FACE0000', 12, [struct.pack('<3HBBI', a, b, c, int(k), 0, 1) for (a, b, c), k in zip(m.faces, face_mat)]),
        chunk(b'MATT0000', 88, [struct.pack('<64s6i', (s[0].rsplit('.', 1)[-1] or 'None').encode()[:63], i, 0, 0, 0, 0, 0)
                                for i, s in enumerate(m.sections)]),
        chunk(b'REFSKELT', 120, items),
        chunk(b'RAWWEIGHTS', 12, weights)))


def t3d(p: Package, idx: int, reader: props.Reader) -> str:
    e = p.exports[idx - 1]
    d = reader.object(p, idx)
    head = 'Begin Object Class=%s Name=%s' % (p.class_of(e), p.obj_name(idx))
    if e.archetype:
        head += ' ObjectArchetype=%s' % reader.ref(p, e.archetype)
    return '\n'.join(['// %s' % p.path_of(idx), head] + props.text(d['props']) + (
        ['   // and %d bytes that have no properties' % d['native']] if d['native'] else []) + ['End Object', ''])


def file_name(p: Package, idx: int, ext: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', '_', p.path_of(idx)) + '.' + ext


def export(p: Package, idx: int, folder: str, fmt: str, reader: props.Reader, dirs=()) -> str:
    """Writes one object as a file and returns the path."""
    cls = p.class_of(p.exports[idx - 1])
    if fmt not in formats(cls):
        raise ObjectError('%s exports as %s.' % (cls, ', '.join(formats(cls))))
    os.makedirs(folder, exist_ok=True)
    out = os.path.join(folder, file_name(p, idx, fmt))
    if fmt in ('png', 'tga'):
        Image.fromarray(mip_image(p, idx, None, 1 << 16, dirs)[0], 'RGBA').save(out)
    elif fmt == 'dds':
        for k in range(len(texture.parse(p, p.exports[idx - 1]).mips)):
            try:
                data = dds(*mip_data(p, idx, k, dirs))
                break
            except ValueError:
                continue
        else:
            raise ObjectError('The texture has no mip with data.')
        _write(out, data)
    elif fmt == 'obj':
        _write(out, obj_text(mesh.read(p, idx), p.obj_name(idx)).encode())
    elif fmt == 'psk':
        _write(out, psk(mesh.read(p, idx)))
    elif fmt == 'ogg':
        at = p.exports[idx - 1].data.find(b'OggS')
        if at < 0:
            raise ObjectError('The sound has no Ogg data.')
        _write(out, p.exports[idx - 1].data[at:])
    elif fmt == 't3d':
        _write(out, t3d(p, idx, reader).encode('utf-8'))
    else:
        _write(out, p.exports[idx - 1].data)
    return out


def _write(path: str, data: bytes):
    with open(path, 'wb') as f:
        f.write(data)
