"""Reads the material shader map keys of a RefShaderCache package (841 or 893) and the textures each map samples."""
from __future__ import annotations

import struct
from dataclasses import dataclass

from .upk import Package


@dataclass
class ShaderMap:
    key: tuple          # (base, switches, masks, normals, terrain layers); see Cache.param_set
    body: int
    end: int

    @property
    def base(self) -> str:
        return self.key[0]


def value_key(key) -> tuple:
    """Key compared the way the cache lookup matches it: names, values and expression GUIDs, without override flags."""
    base, sw, mk, no, tl = key
    return (base, tuple((s[0], s[1], s[3]) for s in sw), tuple((m[0], tuple(m[1][:4]), m[2]) for m in mk),
            tuple((n[0], n[1], n[3]) for n in no), tuple((t[0], t[1], t[3]) for t in tl))


def switch_values(key) -> dict:
    return {s[0]: s[1] for s in key[1]}


class Cache:
    def __init__(self, path: str, package: Package | None = None, export=None):
        """The shader cache file at `path`, or the cache `export` inside a loaded map or asset package."""
        self.label = 'SM5 (DX11)' if 'SM5' in path.upper() else 'SM3 (DX9)'
        self.p = p = package or Package.load(path, bulk=False)
        d = self.d = p.data
        e = export or p.exports[0]
        o = e.old_offset + 12
        self.platform = d[o + 8]
        n, = struct.unpack_from('<i', d, o + 9)
        q = o + 13
        for _ in range(n):
            _, q2 = p.fname(d, q)
            q, = struct.unpack_from('<i', d, q2 + 36)
        self.maps: list[ShaderMap] = []
        n, = struct.unpack_from('<i', d, q)
        q += 4
        for _ in range(n):
            key, q = self.param_set(q)
            _ver, _lic, end = struct.unpack_from('<iii', d, q)
            self.maps.append(ShaderMap(key, q + 12, end))
            q = end
        self.maps = [m for m in self.maps if self.has_shaders(m)]
        self.by_value: dict[tuple, list[ShaderMap]] = {}
        self.by_base: dict[str, list[ShaderMap]] = {}
        for m in self.maps:
            self.by_value.setdefault(value_key(m.key), []).append(m)
            self.by_base.setdefault(m.base, []).append(m)

    def param_set(self, q: int):
        p, d = self.p, self.d
        base = bytes(d[q:q + 16]).hex()
        q += 16
        n, = struct.unpack_from('<i', d, q)
        q += 4
        sw = []
        for _ in range(n):
            nm, q = p.fname(d, q)
            v, ov = struct.unpack_from('<ii', d, q)
            sw.append((nm, v, ov, bytes(d[q + 8:q + 24]).hex()))
            q += 24
        n, = struct.unpack_from('<i', d, q)
        q += 4
        mk = []
        for _ in range(n):
            nm, q = p.fname(d, q)
            vals = struct.unpack_from('<5i', d, q)
            mk.append((nm, vals, bytes(d[q + 20:q + 36]).hex()))
            q += 36
        n, = struct.unpack_from('<i', d, q)
        q += 4
        no = []
        for _ in range(n):
            nm, q = p.fname(d, q)
            no.append((nm, d[q], struct.unpack_from('<i', d, q + 1)[0], bytes(d[q + 5:q + 21]).hex()))
            q += 21
        n, = struct.unpack_from('<i', d, q)
        q += 4
        tl = []
        for _ in range(n):
            nm, q = p.fname(d, q)
            idx, ov = struct.unpack_from('<ii', d, q)
            tl.append((nm, idx, ov, bytes(d[q + 8:q + 24]).hex()))
            q += 24
        return (base, tuple(sw), tuple(mk), tuple(no), tuple(tl)), q

    def find(self, key) -> ShaderMap | None:
        """A complete shader map. The 1.40 caches hold some maps without all shaders, and the game draws a material with such
        a map as the default material."""
        return next((m for m in self.by_value.get(value_key(key), ()) if all(any(i) for i in self.body(m)['shaders'])), None)

    def has_shaders(self, m: ShaderMap) -> bool:
        """The caches of 3.02 and of the editor keep the maps of old materials without the shaders."""
        return any(any(i) for i in self.body(m)['shaders'])

    def body(self, m: ShaderMap) -> dict:
        p, d = self.p, self.d
        o = m.body

        def i32():
            nonlocal o
            v, = struct.unpack_from('<i', d, o)
            o += 4
            return v

        def fn():
            nonlocal o
            s, o = p.fname(d, o)
            return s
        material, shaders = [], []
        for _ in range(i32()):
            t = fn()
            shaders.append(d[o:o + 16])
            o += 16
            fn()
            material.append(t)
        mesh = {}
        for _ in range(i32()):
            types = []
            for _ in range(i32()):
                t = fn()
                shaders.append(d[o:o + 16])
                o += 16
                fn()
                types.append(t)
            mesh[fn()] = types
        mid = bytes(d[o:o + 16]).hex()
        o += 16
        n = i32()
        name = bytes(d[o:o + n - 1]).decode('latin-1') if n > 0 else ''
        o += max(n, 0)
        return {'material': material, 'mesh': mesh, 'shaders': shaders, 'id': mid, 'name': name, 'after_name': o}

    def uniforms(self, m: ShaderMap) -> list[list[tuple]]:
        """Four uniform expression lists (pixel vectors, pixel scalars, pixel textures, vertex)."""
        b = self.body(m)
        _, at = self.param_set(b['after_name'])
        r = _Reader(self, at)
        sets = []
        for _ in range(4):
            out = []
            for _ in range(r.i32()):
                r.expr(out)
            sets.append(out)
        return sets

    def texture_slots(self, m: ShaderMap) -> dict[int, str | None]:
        """Texture index -> parameter name (None for a constant texture) for every texture the map samples."""
        slots = {}
        for s in self.uniforms(m):
            for x in s:
                if x[0] == 'textureparam':
                    slots[x[2]] = x[1]
                elif x[0] in ('texture', 'flipbook'):
                    slots.setdefault(x[1], None)
        return slots


class _Reader:
    def __init__(self, cache: Cache, o: int):
        self.c, self.d, self.o = cache, cache.d, o

    def i32(self):
        v, = struct.unpack_from('<i', self.d, self.o)
        self.o += 4
        return v

    def fname(self):
        s, self.o = self.c.p.fname(self.d, self.o)
        return s

    def expr(self, out):
        t = self.fname()
        if t == 'FMaterialUniformExpressionVectorParameter':
            out.append(('vector', self.fname()))
            self.o += 16
        elif t == 'FMaterialUniformExpressionScalarParameter':
            out.append(('scalar', self.fname()))
            self.o += 4
        elif t == 'FMaterialUniformExpressionTextureParameter':
            out.append(('textureparam', self.fname(), self.i32()))
        elif t == 'FMaterialUniformExpressionFlipBookTextureParameter':
            out.append(('flipbook', self.i32()))
        elif t == 'FMaterialUniformExpressionTexture':
            out.append(('texture', self.i32()))
        elif t == 'FMaterialUniformExpressionConstant':
            self.o += 17
        elif t in ('FMaterialUniformExpressionTime', 'FMaterialUniformExpressionRealTime'):
            pass
        elif t in ('FMaterialUniformExpressionAbs', 'FMaterialUniformExpressionCeil', 'FMaterialUniformExpressionFloor',
                   'FMaterialUniformExpressionFrac', 'FMaterialUniformExpressionPeriodic',
                   'FMaterialUniformExpressionSquareRoot', 'FMaterialUniformExpressionLength'):
            self.expr(out)
        elif t == 'FMaterialUniformExpressionSine':
            self.expr(out)
            self.o += 4
        elif t in ('FMaterialUniformExpressionMax', 'FMaterialUniformExpressionMin', 'FMaterialUniformExpressionFmod'):
            self.expr(out)
            self.expr(out)
        elif t == 'FMaterialUniformExpressionFoldedMath':
            self.expr(out)
            self.expr(out)
            self.o += 1
        elif t == 'FMaterialUniformExpressionAppendVector':
            self.expr(out)
            self.expr(out)
            self.o += 4
        elif t == 'FMaterialUniformExpressionClamp':
            self.expr(out)
            self.expr(out)
            self.expr(out)
        else:
            raise ValueError('unknown uniform expression %s' % t)
