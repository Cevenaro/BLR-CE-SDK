"""Compares two baked maps object by object: material ids, texture data, meshes, light maps, actors and components."""
from __future__ import annotations

import collections
import hashlib
import os
import struct

from texport import material, texture
from texport.net140 import tag_start
from texport.shadercache import value_key
from texport.upk import Package

SKIP_ACTOR_CLASSES = {'Package', 'ObjectReferencer', 'ShaderCache', 'World', 'TextBuffer'}


def _paths(p: Package) -> dict:
    own = os.path.splitext(os.path.basename(p.path))[0].lower()
    out = {}
    for i, e in enumerate(p.exports, 1):
        path = p.path_of(i).lower()
        head, _, rest = path.partition('.')
        # The level of a map can sit in a package record with the name of the map.
        if head == own and rest:
            path = rest
        out.setdefault((path, p.class_of(e)), i)
    return out


def _material_id(p: Package, i: int, kind: str):
    e = p.exports[i - 1]
    s = tag_start(p, e.data)
    _, end = p.props(e.data, s)
    if kind.startswith('MaterialInstance'):
        key = material.instance_key(p, e)
        return value_key(key) if key else None
    return material.material_resource_id(p, e.data[end:])


def _digest_texture(p: Package, e, folders) -> tuple:
    t = texture.parse(p, e)
    fmt = texture.name_value(p, t.prop('Format')) or 'PF_Unknown'
    top = None
    for k, m in enumerate(t.mips):
        try:
            data, w, h, _ = texture.mip_bytes(p, e, k, folders)
        except Exception:
            continue
        top = (w, h, hashlib.md5(data).hexdigest())
        break
    first = t.mips[0] if t.mips else None
    return fmt, (first.width, first.height) if first else None, top


def _props(p: Package, e) -> dict:
    s = tag_start(p, e.data)
    if s is None:
        return {}
    out = {}
    for q in p.props(e.data, s)[0]:
        v = q.value
        if q.type in ('ObjectProperty', 'ComponentProperty', 'ClassProperty', 'InterfaceProperty') and len(v) == 4:
            r, = struct.unpack('<i', v)
            v = p.path_of(r).lower() if r else ''
        elif q.type in ('NameProperty', 'ByteProperty') and len(v) == 8:
            v = p.fname(v, 0)[0]
        elif q.type == 'BoolProperty':
            v = q.bool
        elif q.type in ('ArrayProperty', 'StructProperty'):
            v = len(v)          # holds object and name indexes that differ between packages
        out[(q.name, q.index)] = v
    return out


def compare(a_path: str, b_path: str, a_tfc: str = '', b_tfc: str = '', log=print) -> dict:
    """`a` is the reference. Returns counts per class and the objects that differ."""
    a, b = Package.load(a_path), Package.load(b_path)
    pa, pb = _paths(a), _paths(b)
    a_tfc, b_tfc = a_tfc or os.path.dirname(a_path), b_tfc or os.path.dirname(b_path)
    rows = collections.defaultdict(collections.Counter)
    differ = collections.defaultdict(list)
    for (path, cls), i in pa.items():
        rows[cls]['reference'] += 1
        j = pb.get((path, cls))
        if not j:
            rows[cls]['missing'] += 1
            differ['missing'].append((cls, path))
            continue
        rows[cls]['shared'] += 1
        x, y = a.exports[i - 1], b.exports[j - 1]
        try:
            if cls in ('Material', 'DecalMaterial', 'MaterialInstanceConstant', 'MaterialInstanceTimeVarying'):
                same = _material_id(a, i, cls) == _material_id(b, j, cls)
            elif 'Texture2D' in cls:
                same = _digest_texture(a, x, a_tfc) == _digest_texture(b, y, b_tfc)
            elif cls in SKIP_ACTOR_CLASSES:
                same = True
            else:
                same = _props(a, x) == _props(b, y)
        except Exception as ex:
            rows[cls]['unreadable'] += 1
            differ['unreadable'].append((cls, path, str(ex)[:120]))
            continue
        rows[cls]['same' if same else 'different'] += 1
        if not same:
            differ['different'].append((cls, path))
    for (path, cls) in pb:
        if (path, cls) not in pa:
            rows[cls]['extra'] += 1
            differ['extra'].append((cls, path))
    return {'classes': {k: dict(v) for k, v in sorted(rows.items(), key=lambda kv: -kv[1]['reference'])},
            'differences': {k: v for k, v in differ.items()}}


def report(r: dict, limit: int = 45) -> str:
    out = ['%-38s %9s %7s %6s %9s %8s %6s' % ('class', 'reference', 'shared', 'same', 'different', 'missing', 'extra')]
    for k, v in list(r['classes'].items())[:limit]:
        out.append('%-38s %9d %7d %6d %9d %8d %6d' % ((k,) + tuple(v.get(x, 0) for x in (
            'reference', 'shared', 'same', 'different', 'missing', 'extra'))))
    return '\n'.join(out)
