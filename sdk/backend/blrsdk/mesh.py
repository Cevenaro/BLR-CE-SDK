"""Geometry of static and skeletal meshes, for the preview and for the OBJ and PSK files."""
from __future__ import annotations

import struct

import numpy as np

from texport.upk import Package


class MeshError(Exception):
    pass


class Mesh:
    """The first detail level: positions, normals, texture coordinates, triangles and sections."""

    def __init__(self):
        self.points = self.normals = self.uvs = self.faces = None
        self.sections = []      # (material path, first triangle, triangle count)
        self.bones = []         # (name, parent, position, rotation)
        self.weights = None     # (bone indices, weights) of each point

    @property
    def bounds(self):
        return self.points.min(0), self.points.max(0)


class _Tail:
    def __init__(self, data: bytes, at: int = 0):
        self.d, self.o = data, at

    def get(self, fmt: str):
        v = struct.unpack_from('<' + fmt, self.d, self.o)
        self.o += struct.calcsize('<' + fmt)
        return v if len(v) > 1 else v[0]

    def bulk(self):
        """A resource array: (element size, count, data)."""
        size, n = self.get('ii')
        if size < 0 or n < 0 or self.o + size * n > len(self.d):
            raise MeshError('bad resource array (%d elements of %d bytes)' % (n, size))
        at = self.o
        self.o += size * n
        return size, n, self.d[at:self.o]

    def array(self, size: int):
        n = self.get('i')
        if n < 0 or self.o + size * n > len(self.d):
            raise MeshError('bad array (%d elements)' % n)
        at = self.o
        self.o += size * n
        return n, self.d[at:self.o]

    def bulk_data(self):
        flags, _, size, _ = self.get('IIII')
        if not flags & 0x21:
            self.o += size


def _normals(raw: np.ndarray) -> np.ndarray:
    return raw[:, :3].astype(np.float32) / 127.5 - 1


def _uvs(raw: np.ndarray, full: bool) -> np.ndarray:
    return np.frombuffer(raw.tobytes(), '<f4' if full else '<f2').reshape(-1, 2).astype(np.float32)


def _name(p: Package, ref: int) -> str:
    return p.path_of(ref) if ref else ''


def _static_sections(p: Package, tail: bytes) -> tuple:
    """(reader behind the sections, [(material, first index, faces)]) of the first detail level"""
    t = _Tail(tail, 28 + 4 + 24)
    t.bulk()
    t.bulk()
    t.get('i')
    if p.version > 852:
        t.get('i')
    t.o += 12
    if t.get('i') < 1:
        raise MeshError('the mesh has no detail level')
    t.bulk_data()
    sections = []
    for _ in range(t.get('i')):
        mat = t.get('i')
        t.o += 12
        first, faces = t.get('ii')
        t.o += 12
        n = t.get('i')
        t.o += 8 * n + 1
        sections.append((mat, first, faces))
    return t, sections


def materials(p: Package, idx: int) -> list:
    """References of the materials that a mesh is drawn with."""
    e = p.exports[idx - 1]
    tail = p.split(e)[2]
    if p.class_of(e) == 'StaticMesh':
        return [mat for mat, _, _ in _static_sections(p, tail)[1]]
    return np.frombuffer(_Tail(tail, 28).array(4)[1], '<i4').tolist()


def static_mesh(p: Package, idx: int) -> Mesh:
    t, sections = _static_sections(p, p.split(p.exports[idx - 1])[2])
    m = Mesh()
    m.sections = [(_name(p, mat), first // 3, faces) for mat, first, faces in sections]
    t.get('ii')
    size, n, raw = t.bulk()
    m.points = np.frombuffer(raw, '<f4').reshape(n, size // 4)[:, :3].copy()
    coords, stride, _, full = t.get('iiii')
    size, n, raw = t.bulk()
    v = np.frombuffer(raw, np.uint8).reshape(n, size)
    m.normals = _normals(v[:, 4:8])
    w = 8 if full else 4
    m.uvs = _uvs(v[:, 8:8 + w], bool(full))
    if len(m.points) != n or coords < 1:
        raise MeshError('the vertex buffers do not match')
    _, colours = t.get('ii')
    if colours:
        t.bulk()
    t.get('i')
    size, n, raw = t.bulk()
    m.faces = np.frombuffer(raw, '<u2' if size == 2 else '<u4').reshape(-1, 3).astype(np.int32)
    return m


def skeletal_mesh(p: Package, idx: int) -> Mesh:
    e = p.exports[idx - 1]
    _, _, tail = p.split(e)
    t = _Tail(tail, 28)
    _, raw = t.array(4)
    materials = np.frombuffer(raw, '<i4').tolist()
    t.o += 24
    m = Mesh()
    for _ in range(t.get('i')):
        name, num, _ = t.get('iiI')
        q = t.get('4f')
        pos = t.get('3f')
        _, parent, _ = t.get('iii')
        text = p.names[name][0]
        m.bones.append((text if not num else '%s_%d' % (text, num - 1), parent, pos, q))
    t.get('i')
    if t.get('i') < 1:
        raise MeshError('the mesh has no detail level')
    sections = []
    for _ in range(t.get('i')):
        mat, chunk, first, count, _ = t.get('HHIiB')
        sections.append((mat, chunk, first, count))
    t.get('iB')
    size, n, raw = t.bulk()
    m.faces = np.frombuffer(raw, '<u2' if size == 2 else '<u4').reshape(-1, 3).astype(np.int32)
    t.array(2)
    chunks = []
    for _ in range(t.get('i')):
        base = t.get('i')
        t.array(61)     # rigid and soft vertices, which only the editor keeps
        t.array(68)
        n, raw = t.array(2)
        rigid, soft, _ = t.get('iii')
        chunks.append((base, rigid + soft, np.frombuffer(raw, '<u2')))
    _, verts = t.get('ii')
    t.array(1)
    t.bulk_data()
    t.get('i')
    coords, full, packed = t.get('iii')
    extent, origin = np.array(t.get('3f')), np.array(t.get('3f'))
    size, n, raw = t.bulk()
    if n != verts:
        raise MeshError('the vertex buffer has %d points and the mesh %d' % (n, verts))
    v = np.frombuffer(raw, np.uint8).reshape(n, size)
    m.normals = _normals(v[:, 4:8])
    bones, weights = v[:, 8:12].astype(np.int32), v[:, 12:16].astype(np.float32) / 255
    if packed:
        w = np.frombuffer(v[:, 16:20].tobytes(), '<u4')
        x, y, z = (w & 2047).astype(np.int32), (w >> 11 & 2047).astype(np.int32), (w >> 22).astype(np.int32)
        x, y, z = np.where(x > 1023, x - 2048, x), np.where(y > 1023, y - 2048, y), np.where(z > 511, z - 1024, z)
        m.points = (np.stack([x / 1023, y / 1023, z / 511], 1) * extent + origin).astype(np.float32)
        at = 20
    else:
        m.points = np.frombuffer(v[:, 16:28].tobytes(), '<f4').reshape(-1, 3).copy()
        at = 28
    m.uvs = _uvs(v[:, at:at + (8 if full else 4)], bool(full))
    for base, count, table in chunks:
        if len(table):
            bones[base:base + count] = table[np.minimum(bones[base:base + count], len(table) - 1)]
    m.weights = (bones, weights)
    for mat, _, first, count in sections:
        m.sections.append((_name(p, materials[mat]) if mat < len(materials) else '', first // 3, count))
    return m


READERS = {'StaticMesh': static_mesh, 'FracturedStaticMesh': static_mesh, 'SkeletalMesh': skeletal_mesh}


def read(p: Package, idx: int) -> Mesh:
    cls = p.class_of(p.exports[idx - 1])
    if cls not in READERS:
        raise MeshError('%s has no geometry' % cls)
    m = READERS[cls](p, idx)
    if len(m.faces) and (m.faces.max() >= len(m.points) or m.faces.min() < 0):
        raise MeshError('a triangle uses a point that does not exist')
    if not np.isfinite(m.points).all():
        raise MeshError('a point is not a number')
    return m
