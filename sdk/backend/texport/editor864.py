"""Cooked Community Editor packages (864) to the 893 layout. Every other cooked layout is the same in both versions."""
from __future__ import annotations

import struct

VERSION = 864
PKG_COOKED = 8
MATERIALS = ('Material', 'DecalMaterial')
INSTANCES = ('MaterialInstanceConstant', 'MaterialInstanceTimeVarying', 'LandscapeMaterialInstanceConstant')


def _resource(tail: bytes, o: int) -> tuple:
    """(893 form, end) of the FMaterialResource at `o`. The editor keeps a texture dependency length for each expression."""
    u = struct.unpack_from
    errors, deps = u('<ii', tail, o)
    if errors:
        raise ValueError('the material has %d compile errors' % errors)
    if not 0 <= deps <= 65536:
        raise ValueError('bad texture dependency count %d' % deps)
    body = o + 8 + 8 * deps
    textures, = u('<i', tail, body + 24)
    q = body + 28 + 4 * textures + 24
    lookups, = u('<i', tail, q)
    end = q + 4 + 16 * lookups + 16
    if textures < 0 or lookups < 0 or end > len(tail):
        raise ValueError('bad material resource')
    return struct.pack('<ii', 0, 0) + tail[body:end], end


def material_tail(tail: bytes) -> bytes:
    """Keeps the high quality resource."""
    quality, = struct.unpack_from('<I', tail, 0)
    if not quality & 1:
        raise ValueError('the material has no high quality resource')
    res, _ = _resource(tail, 4)
    return struct.pack('<I', 1) + res


def instance_tail(pkg, tail: bytes) -> bytes:
    from .material import read_param_set
    quality, = struct.unpack_from('<I', tail, 0)
    if not quality & 1:
        raise ValueError('the material instance has no high quality resource')
    res, o = _resource(tail, 4)
    _, end = read_param_set(pkg, tail, o)
    return struct.pack('<I', 1) + res + tail[o:end]


def normalise(pkg):
    """Rewrites the material resources of a cooked 864 package in place."""
    pkg.problems = []
    for i, e in enumerate(pkg.exports, 1):
        cls = pkg.class_of(e)
        if cls not in MATERIALS and cls not in INSTANCES:
            continue
        start = pkg.prop_start(e)
        if start is None:
            continue
        _, end = pkg.props(e.data, start)
        tail = e.data[end:]
        if not tail:
            continue
        try:
            new = material_tail(tail) if cls in MATERIALS else instance_tail(pkg, tail)
        except (ValueError, struct.error) as ex:
            pkg.problems.append('%s: %s' % (pkg.path_of(i), ex))
            continue
        e.data = e.data[:end] + new
