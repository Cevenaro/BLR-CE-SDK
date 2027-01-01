"""Checks a converted map without the game: properties, shader maps and the data of every texture."""
from __future__ import annotations

import collections
import os
import struct

from texport import material, native, terrain, texture
from texport.net140 import tag_start
from texport.shadercache import Cache
from texport.upk import Package

from . import mesh

BLOCK = {'PF_DXT1': 8, 'PF_DXT3': 16, 'PF_DXT5': 16, 'PF_BC5': 16}
DIRECTX = {'SM3': 'DirectX 9', 'SM5': 'DirectX 11'}
HOLDERS = ('ObjectProperty', 'ComponentProperty', 'InterfaceProperty', 'ArrayProperty', 'StructProperty', 'MapProperty')     # can hold an object
PIXEL = {'PF_A8R8G8B8': 4, 'PF_G8': 1, 'PF_V8U8': 2, 'PF_FloatRGBA': 8, 'PF_A1': 0}


def embedded_caches(p: Package) -> dict:
    """{'SM3': cache, 'SM5': cache} of the shader caches inside a package."""
    return {'SM5' if 'SM5' in e.name.upper() else 'SM3': Cache(e.name, p, e) for e in p.exports
            if p.class_of(e) == 'ShaderCache' and e.name.startswith('SeekFreeShaderCache')}


def early_caches(path: str) -> list:
    """The shader caches in <level>_LOC_INT.upk, which the 3.02 game loads before the level."""
    first = os.path.splitext(path)[0] + '_LOC_INT.upk'
    return [embedded_caches(Package.load(first))] if os.path.exists(first) else []


def mip_size(fmt: str, w: int, h: int):
    if fmt in BLOCK:
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * BLOCK[fmt]
    if PIXEL.get(fmt):
        return w * h * PIXEL[fmt]
    return None


def only_parent(p: Package, idx: int) -> bool:
    """A material instance that other instances are made from, and that nothing in the package is drawn with."""
    ref, child = struct.pack('<i', idx), False
    for i, e in enumerate(p.exports, 1):
        if i == idx or ref not in e.data:
            continue
        cls, s = p.class_of(e), tag_start(p, e.data)
        if s is None:
            continue
        props, end = p.props(e.data, s)
        if cls.startswith('MaterialInstance') and any(q.name == 'Parent' and q.value == ref for q in props):
            child = True
            props = [q for q in props if q.name != 'Parent']
        if any(ref in q.value for q in props if q.type in HOLDERS):
            return False
        # Only these classes keep materials behind their properties. In other data the number is there by chance.
        if cls == 'ModelComponent' and ref in e.data[end:]:
            return False
        if cls in ('StaticMesh', 'SkeletalMesh'):
            try:
                if idx in mesh.materials(p, i):
                    return False
            except (mesh.MeshError, struct.error, ValueError):
                return False
    return child


def validate(path: str, env, tfc_dirs) -> dict:
    """Problems of one written package. `tfc_dirs`: folders that hold the texture caches the package names."""
    p = Package.load(path)
    count, bad = collections.Counter(), []
    own = [embedded_caches(p)] + early_caches(path)
    caches = dict(zip(('SM3', 'SM5'), env.target_caches()))
    tfcs = {}

    def folder(name):
        if name not in tfcs:
            tfcs[name] = next((d for d in tfc_dirs if os.path.exists(os.path.join(d, name + '.tfc'))), None)
        return tfcs[name]

    for i, e in enumerate(p.exports, 1):
        cls, where = p.class_of(e), p.path_of(i)
        s = tag_start(p, e.data)
        if s is None:
            continue
        try:
            props, end = p.props(e.data, s)
        except Exception as ex:
            bad.append('%s: properties do not read: %s' % (where, ex))
            continue
        count['objects'] += 1
        if cls in ('Material', 'DecalMaterial', 'MaterialInstanceConstant', 'MaterialInstanceTimeVarying'):
            if p.obj_name(e.outer).startswith('Default__') or e.name.startswith('Default__'):
                continue
            if cls.startswith('MaterialInstance'):
                key = material.instance_key(p, e)
            else:
                key = (material.material_resource_id(p, e.data[end:]), (), (), (), ())
            if not key:
                continue
            count['materials with shaders'] += 1
            found = None
            for sm in ('SM3', 'SM5'):
                cache = next((o[sm] for o in own if sm in o and o[sm].find(key)), None)
                inside = cache is not None
                cache = cache or caches[sm]
                shaders = cache.find(key)
                if shaders:
                    count['%s shaders from the %s' % (DIRECTX[sm], 'package' if inside else 'game')] += 1
                    found = cache, shaders
                else:
                    bad.append('%s %s: no %s shaders' % (cls, where, DIRECTX[sm]))
            if found and not cls.startswith('MaterialInstance'):
                slots = found[0].texture_slots(found[1])
                if slots and max(slots) >= len(native.resource_textures(p, e.data[end:])):
                    bad.append('%s %s: no texture list, so it is white in the game' % (cls, where))
            values = material.texture_params(p, props) if found else {}
            if not all(values.values()):
                used = set(found[0].texture_slots(found[1]).values()) & set(values)
                # Stock files have a few instances with one empty texture, but none without any.
                if used and not any(values[n] for n in used) and not only_parent(p, i):
                    bad.append('%s %s: no texture for %s' % (cls, where, ', '.join(sorted(used))))
        elif cls == 'Terrain':
            try:
                ids = [r.id for r in terrain.resources(p, i, e, end)]
            except (ValueError, struct.error) as ex:
                bad.append('Terrain %s: %s' % (where, ex))
                continue
            for rid in ids:
                count['materials with shaders'] += 1
                for sm in ('SM3', 'SM5'):
                    inside = any(sm in o and rid in o[sm].by_base for o in own)
                    if inside or rid in caches[sm].by_base:
                        count['%s shaders from the %s' % (DIRECTX[sm], 'package' if inside else 'game')] += 1
                    else:
                        bad.append('Terrain %s: no %s shaders for %s' % (where, DIRECTX[sm], rid[:8]))
        elif 'Texture2D' in cls and cls != 'Texture2DDynamic':
            try:
                t = texture.parse(p, e)
            except Exception as ex:
                bad.append('%s: %s' % (where, ex))
                continue
            fmt = texture.name_value(p, t.prop('Format')) or 'PF_A8R8G8B8'
            cache = texture.name_value(p, t.prop('TextureFileCacheName'))
            count['textures'] += 1
            asked = max(0, texture.int_prop(t, 'LODBias') + texture.MAX_QUALITY_LOD_BIAS)
            if asked < texture.left_out_mips(t) < len(t.mips):
                bad.append('%s: no data for mip %d, which the texture quality Maximum draws' % (where, asked))
            for n, m in enumerate(t.mips):
                if m.flags & texture.BULK_UNUSED or (m.payload is None and not m.flags & texture.BULK_SEPARATE):
                    continue
                try:
                    data, w, h, _ = texture.mip_bytes(p, e, n, folder(cache) if m.payload is None else '')
                except Exception as ex:
                    bad.append('%s mip %d: %s: %s' % (where, n, type(ex).__name__, str(ex)[:90]))
                    break
                size = mip_size(fmt, w, h)
                count['mips read'] += 1
                if size is not None and len(data) != size:
                    bad.append('%s mip %d: %d bytes, %s %dx%d needs %d' % (where, n, len(data), fmt, w, h, size))
    return {'counts': dict(count), 'problems': bad}
