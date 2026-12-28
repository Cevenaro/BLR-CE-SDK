"""The shader resources of a terrain, one for each group of layers that some part of the terrain shows.

The editor compiles new shaders for each terrain. The graph of a layer material from a game is not complete, so these shaders
can look different. A resource with the layer materials of a game gets the shaders of the game."""
from __future__ import annotations

import functools
import gzip
import json
import os
import struct
from dataclasses import dataclass

from .net140 import tag_start
from .upk import Export, Package

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'terrain.json.gz')


@dataclass
class Resource:
    id: str
    at: int             # offset of the Id in the export
    textures: tuple     # references, in the order of the shader
    layers: str         # the used layers of the terrain and the Ids of their materials


def resources(pkg: Package, idx: int, e: Export, end: int) -> list[Resource]:
    """The resources of a Terrain export with the native data at `end`: heights, info data, alpha maps, weight maps, then the
    resources. A resource ends with a reference to the terrain itself."""
    dat, o = e.data, end

    def i32():
        nonlocal o
        v, = struct.unpack_from('<i', dat, o)
        o += 4
        return v
    o += 4 + 2 * struct.unpack_from('<i', dat, o)[0]
    o += 4 + struct.unpack_from('<i', dat, o)[0]
    for _ in range(i32()):
        o += 4 + struct.unpack_from('<i', dat, o)[0]
    o += 4 + 4 * struct.unpack_from('<i', dat, o)[0]
    out = []
    while o < len(dat):
        for _ in range(i32()):
            if struct.unpack_from('<ii', dat, o) != (0, 0):
                raise ValueError('terrain material resource with compile errors')
            at = o + 12
            o += 32
            n = i32()
            textures = struct.unpack_from('<%di' % n, dat, o)
            o += 4 * n
            start = o
            while struct.unpack_from('<i', dat, o)[0] != idx:
                o += 4
                if o - start > 200:
                    raise ValueError('no terrain reference in a terrain material resource')
            n, = struct.unpack_from('<i', dat, o + 16)
            out.append(Resource(dat[at:at + 16].hex(), at, textures, dat[o + 4:o + 20 + 16 * n].hex()))
            o += 20 + 16 * n + 20
    return out


def texture_names(pkg: Package, r: Resource) -> list:
    return [pkg.obj_name(t) for t in r.textures]


def read(files) -> dict:
    """{layers: [[Id, names of the textures]]} of finished maps"""
    out = {}
    for f in files:
        p = Package.load(f, bulk=False)
        for i, e in enumerate(p.exports, 1):
            if p.class_of(e) == 'Terrain' and e.outer:
                for r in resources(p, i, e, p.props(e.data, tag_start(p, e.data))[1]):
                    row = [r.id, texture_names(p, r)]
                    if row not in out.setdefault(r.layers, []):
                        out[r.layers].append(row)
    return out


def build(files_of: dict, path: str = DATA) -> dict:
    d = {v: read(files) for v, files in files_of.items()}
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(d, f, separators=(',', ':'), sort_keys=True)
    return {v: sum(map(len, x.values())) for v, x in d.items()}


@functools.lru_cache(maxsize=1)
def stock(path: str = DATA) -> dict:
    """{layers: [[Id, names of the textures]]} of the maps of both games"""
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        d = json.load(f)
    out = {}
    for rows in d.values():
        for k, v in rows.items():
            out.setdefault(k, []).extend(v)
    return out
