"""Converts 3.02 (version 893) map packages into map packages that 1.40 (version 841) loads.

Native layouts that differ between the two versions, found by pairing the exports of the maps both games ship:
textures carry a 28-byte mobile tail in 893, static meshes 12 more bytes, material resources 16 more bytes, a static
mesh collection places its components from their Translation and Rotation in 893 and from a matrix list in 841, and
an 841 level holds 16 more bytes before CachedPhysBSPData. Every other layout of a map is the same.

Embedded packages that 1.40 knows get the 1.40 GUID, object count and NetIndex. Imports that 1.40 does not resolve are
pointed at a 1.40 object of the same class and name, or listed for the shared content package."""
from __future__ import annotations

import collections
import hashlib
import os
import struct
import uuid

from . import material, native, objport, terrain, texture
from .net140 import Net140, forced_root, net_index_offset, tag_start
from .shadercache import value_key
from .upk import V302, Export, Import, Package, Prop, find_inline_bulk, split_name

LEVEL_GAP_841 = struct.pack('<4i', 16, 0, 0, 11)
TEXTURES = {'Texture2D', 'LightMapTexture2D', 'ShadowMapTexture2D', 'TerrainWeightMapTexture', 'TextureFlipBook'}
MATERIALS = {'Material', 'DecalMaterial'}
INSTANCES = {'MaterialInstanceConstant', 'LandscapeMaterialInstanceConstant'}
LANDSCAPES = {'Landscape', 'LandscapeProxy'}
# Classes whose unchanged data can hold inline bulk data (light map samples, mesh index buffers).
BULK_CLASSES = {'StaticMeshComponent', 'DecalComponent', 'TerrainComponent', 'ModelComponent', 'SkeletalMesh',
                'InstancedStaticMeshComponent', 'SplineMeshComponent', 'LandscapeComponent',
                'FracturedStaticMeshComponent', 'Terrain'}
# Packages that only the editor loads. A map package needs each import in memory, so imports from these point at a
# harmless engine object.
# The game streams these sublevels by the map info. An entry in the level hides the sublevel or loads it twice.
GAME_STREAMED = {'pathing', 'spawns', 'audio', 'ctf', 'domination', 'snd', 'tkoth', 'lms', 'pl', 'netwar', 'eos'}
EDITOR_PACKAGES = {'unrealed', 'foxeditor', 'gfxuieditor', 'editor', 'unrealedcsharp'}
# 3.02 objects that 1.40 lacks, with the 1.40 object that takes their place.
REDIRECTS = {
    'foxgame.foxmapinfo_os': 'FoxGame.FoxMapInfo',
    # The hardsuit freeze overlay is new in 3.02. Black adds nothing to the overlay.
    'hard_suit.materials.tx_hs_freeze1st': 'EngineResources.Black',
}


class Level:
    """Walks a ULevel export up to the 841 gap: actors, URL, model, model components, sequences, texture instances."""

    def __init__(self, data: bytes, start: int):
        self.d, self.o = data, start

    def i32(self):
        v, = struct.unpack_from('<i', self.d, self.o)
        self.o += 4
        return v

    def skip(self, width):
        n = self.i32()
        self.o += width * n

    def fstring(self):
        n = self.i32()
        self.o += n if n >= 0 else -2 * n

    def gap_offset(self) -> int:
        self.i32()
        self.skip(4)
        for _ in range(4):
            self.fstring()
        for _ in range(self.i32()):
            self.fstring()
        self.o += 8
        self.i32()
        self.skip(4)
        self.skip(4)
        for _ in range(self.i32()):
            self.i32()
            self.skip(20)
        for _ in range(self.i32()):
            self.i32()
            self.skip(32)
        return self.o


class MapConverter:
    def __init__(self, env, net: Net140, tfc: texture.TfcWriter, log=print, bank_names: dict | None = None,
                 disabled_starts: set | None = None):
        """`bank_names`: new names for AkBank objects whose bank file the port renames. `disabled_starts`: player
        starts (map name, start name) that stand off the navigation mesh."""
        self.env, self.net, self.tfc, self.log = env, net, tfc, log
        self.bank_names = bank_names or {}
        self.disabled_starts = {(m.lower(), s) for m, s in (disabled_starts or ())}
        self.cooked = env.cfg['cooked302']
        self.to302 = env.target == '3.02'
        self.report, self.details = [], []
        self.unresolved = collections.Counter()
        self.unknown_packages = {}
        self.owner = ''         # map name; packages that the game lacks get it as a suffix
        self.build = ''
        self.lost_mips = set()  # textures without the mip that the highest quality requests
        self.left_out = []      # parts of the map that the target game cannot show

    # Helpers

    def props_at(self, src: Package, e: Export):
        s = tag_start(src, e.data)
        if s is None:
            raise ValueError('%s: no property tags' % e.name)
        props, end = src.props(e.data, s)
        return s, props, end

    # Exports

    def convert(self, src_path: str, tag: str = '.r1') -> Package:
        src = Package.load(src_path, bulk=False)
        stem = os.path.splitext(os.path.basename(src_path))[0]
        if src.version <= 841:
            raise ValueError('%s is version %d, not a 3.02 package' % (stem, src.version))
        dst = Package()
        dst.names = list(src.names)
        dst._name_index = dict(src._name_index)
        dst.imports = [Import(i.class_package, i.class_name, i.outer, i.name, i.name_num) for i in src.imports]
        dst.exports = [Export(e.class_ref, e.super_ref, e.outer, e.name, e.name_num, e.archetype, e.object_flags,
                              e.export_flags, list(e.net_objects), e.package_guid, e.package_flags, e.data, e.old_offset)
                       for e in src.exports]
        dst.folder, dst.flags, dst.package_source = src.folder, src.flags, src.package_source
        dst.net_count = src.net_count
        if self.to302:
            # 3.02 ignores the shader caches in a package of an older version.
            dst.header = V302
        dst.guid = uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.map.%s%s' % (stem.lower(), tag)).bytes
        dst.depends = [[] for _ in dst.exports]
        stats = collections.Counter()
        keys = []
        collections_done = set() if self.to302 else self._collections(src, dst, stats)
        for i, e in enumerate(src.exports, 1):
            cls = src.class_of(e)
            d = dst.exports[i - 1]
            where = src.path_of(i)
            try:
                if i in collections_done:
                    pass
                elif cls in TEXTURES:
                    d.data, d.bulk_rels = self._texture(src, e, dst, where, stats)
                    stats['textures'] += 1
                elif cls == 'StaticMesh' and self.to302:
                    d.bulk_rels = find_inline_bulk(e.data, e.old_offset)
                    stats['static meshes'] += 1
                elif cls == 'StaticMesh':
                    d.data, d.bulk_rels = self._static_mesh(src, e)
                    stats['static meshes'] += 1
                elif cls in MATERIALS:
                    d.data, key = self._material(src, e, dst)
                    keys.append((key, where))
                    stats['materials'] += 1
                elif cls in INSTANCES:
                    d.data, key = self._instance(src, e, dst)
                    if key:
                        keys.append((key, where))
                    stats['material instances'] += 1
                elif cls in native.BULKS:
                    d.data, d.bulk_rels = self._bulks(src, e, dst, cls)
                elif cls == 'WorldInfo':
                    d.data = self._streaming(src, e, dst, stats)
                elif cls == 'Level':
                    d.data = self._level(src, e, stem)
                    stats['levels'] += 1
                elif cls == 'Terrain':
                    d.data, ids = self._terrain(src, i, e, stats)
                    keys += [((rid, (), (), (), ()), where) for rid in ids]
                    d.bulk_rels = find_inline_bulk(e.data, e.old_offset)
                elif cls in BULK_CLASSES:
                    d.bulk_rels = find_inline_bulk(e.data, e.old_offset)
                elif cls == 'PlayerStart' and (stem.split('_')[0].lower(), src.obj_name(i)) in self.disabled_starts:
                    d.data = self._disable_start(src, e, dst)
                    stats['player starts disabled'] += 1
                elif cls == 'SpotLightComponent' and self._has_true(src, e, 'bRenderLightShafts'):
                    # 1.40 draws spot light shafts as hard polygons. No 1.40 map has a spot light with light shafts.
                    d.data = self._set_false(src, e, dst, 'bRenderLightShafts')
                    stats['spot light shafts turned off'] += 1
                elif cls == 'AkBank' and e.name in self.bank_names:
                    d.name = self.bank_names[e.name]
                    dst.name(d.name)
                    stats['sound banks renamed'] += 1
            except Exception as ex:
                raise ValueError('%s (%s): %s' % (where, cls, ex)) from ex
        self._embedded(src, dst, stats)
        missing = self._imports(src, dst, stats)
        if missing:
            keys += self._embed_missing(src, dst, missing, stats)
        if not self.to302:
            keys = self._decals_on_140(src, dst, keys, stats)
        self.keys = keys
        self.report.append('%s: %s' % (stem, ', '.join('%s %d' % kv for kv in sorted(stats.items()))))
        return dst

    def _terrain(self, src: Package, i: int, e: Export, stats) -> tuple:
        """(data, Ids of the shader maps) of a terrain. Unchanged layers of a game get the shaders of the game."""
        data, ids = bytearray(e.data), []
        for r in terrain.resources(src, i, e, self.props_at(src, e)[2]):
            stats['terrain materials'] += 1
            names = terrain.texture_names(src, r)
            rows = [rid for rid, textures in terrain.stock().get(r.layers, ()) if textures == names]
            hit = next((rid for has in (self._target_has, self._other_has) for rid in rows if has((rid, (), (), (), ()))), None)
            if hit and hit != r.id:
                data[r.at:r.at + 16] = bytes.fromhex(hit)
                stats['terrain materials drawn by shaders of the game'] += 1
            ids.append(hit or r.id)
        return bytes(data), ids

    def _target_has(self, key) -> bool:
        return all(c.find(key) is not None for c in self.env.target_caches())

    def _other_has(self, key) -> bool:
        maps = [objport.other_game_maps(self.env, sm)[1].get(value_key(key)) for sm in ('SM3', 'SM5')]
        return all(m and m['whole'] for m in maps)

    def _texture(self, src: Package, e: Export, dst: Package, path: str, stats):
        t = texture.parse(src, e)
        rest = t.rest
        if len(rest) < 4 + texture.MOBILE_TAIL_893:
            raise ValueError('texture tail of %d bytes' % len(rest))
        if not self.to302:
            rest = rest[:4] + rest[4 + texture.MOBILE_TAIL_893:]
        tfc_name = texture.name_value(src, t.prop('TextureFileCacheName'))
        tfc_path = os.path.join(self.cooked, tfc_name + '.tfc') if tfc_name else None
        how = texture.complete_mips(t, path, tfc_path, None if self.to302 else self.env.stock_mips)
        if how:
            stats['textures, ' + how] += 1
        if how == texture.MIPS_DROPPED:
            self.lost_mips.add(path)
        streamed = any(m.flags & texture.BULK_SEPARATE and not m.flags & texture.BULK_UNUSED for m in t.mips)
        props = list(t.props)
        if streamed:
            if not (tfc_name or any(m.tfc for m in t.mips)):
                raise ValueError('streamed mips without a texture file cache')
            props = [p for p in props if p.name != 'TextureFileCacheName']
            props.append(Prop('TextureFileCacheName', 'NameProperty', 0, struct.pack('<ii', dst.name(self.tfc.name), 0)))
        head = e.data[:src.prop_start(e)]
        out = bytearray(head + dst.write_props(props))
        rels = []

        def put(f, c, s, off, payload, source=None):
            if f & texture.BULK_SEPARATE and not f & texture.BULK_UNUSED:
                off = self.tfc.add(source or tfc_path, off, s)
                out.extend(struct.pack('<Iiii', f, c, s, off))
            elif payload is not None:
                rels.append(len(out))
                out.extend(struct.pack('<Iiii', f, c, s, 0))
                out.extend(payload)
            else:
                out.extend(struct.pack('<Iiii', f, c, s, off))
        put(*t.source_art)
        out += struct.pack('<i', len(t.mips))
        for m in t.mips:
            put(m.flags, m.count, m.size, m.offset, m.payload, m.tfc)
            out += struct.pack('<ii', m.width, m.height)
        out += self.tfc.guid if streamed else t.tfc_guid
        out += rest
        return bytes(out), rels

    def _bulks(self, src: Package, e: Export, dst: Package, cls: str):
        if e.name.startswith('Default__'):
            return e.data, []
        s, props, end = self.props_at(src, e)
        tail, rels, _ = native.convert(src, cls, props, bytes(e.data[end:]), dst, self.to302, None, None)
        return bytes(e.data[:end]) + tail, [end + r for r in rels]

    def _static_mesh(self, src: Package, e: Export):
        from gear302 import smesh
        s = src.prop_start(e)
        _, end = src.props(e.data, s)
        tail, _, rels = smesh.convert(e.data[end:], src.version)
        if len(tail) != len(e.data) - end - 12:
            raise ValueError('static mesh tail %d -> %d' % (len(e.data) - end, len(tail)))
        return bytes(e.data[:end]) + bytes(tail), [r + end for r in rels]

    def _material(self, src: Package, e: Export, dst: Package):
        s = src.prop_start(e)
        props, end = src.props(e.data, s)
        tail = bytes(e.data[end:])
        key = (material.material_resource_id(src, tail), (), (), (), ())
        drop = [p for p in props if p.name in objport.EDITOR_ONLY]
        head = bytes(e.data[:end])
        if drop:
            head = bytes(e.data[:s]) + dst.write_props([p for p in props if p.name not in objport.EDITOR_ONLY])
        if self.to302:
            return head + tail, key
        return head + objport.resource_841(tail, lambda r: r), key

    def _instance(self, src: Package, e: Export, dst: Package):
        s = src.prop_start(e)
        _, end = src.props(e.data, s)
        tail = bytes(e.data[end:])
        if not tail:
            return e.data, None
        perm = material.parse_permutation(src, tail)
        if self.to302:
            return e.data, perm.key
        return bytes(e.data[:end]) + material.write_permutation_841(dst, perm), perm.key

    def _disable_start(self, src: Package, e: Export, dst: Package) -> bytes:
        return self._set_false(src, e, dst, 'bEnabled')

    def _has_true(self, src: Package, e: Export, name: str) -> bool:
        _, props, _ = self.props_at(src, e)
        return any(p.name == name and p.bool for p in props)

    def _set_false(self, src: Package, e: Export, dst: Package, name: str) -> bytes:
        s, props, end = self.props_at(src, e)
        props = [p for p in props if p.name != name] + [Prop(name, 'BoolProperty', 0, b'', '', False)]
        return bytes(e.data[:s]) + dst.write_props(props) + bytes(e.data[end:])

    def _streaming(self, src: Package, e: Export, dst: Package, stats) -> bytes:
        """Drops the streaming entries of sublevels that the game loads by the map info."""
        s, props, end = self.props_at(src, e)
        out = []
        for p in props:
            if p.name == 'StreamingLevels':
                n, = struct.unpack_from('<i', p.value)
                keep = []
                for r in struct.unpack_from('<%di' % n, p.value, 4):
                    if r > 0:
                        _, lp, _ = self.props_at(src, src.exports[r - 1])
                        name = next((src.fname(q.value, 0)[0] for q in lp if q.name == 'PackageName'), '')
                        if name.rsplit('_', 1)[-1].lower() in GAME_STREAMED:
                            stats['streaming entries left to the game'] += 1
                            continue
                    keep.append(r)
                if not keep:
                    continue
                p = Prop(p.name, p.type, p.index, struct.pack('<%di' % (len(keep) + 1), len(keep), *keep), p.sub, p.bool, p.name_num)
            out.append(p)
        return bytes(e.data[:s]) + dst.write_props(out) + bytes(e.data[end:])

    def _level(self, src: Package, e: Export, stem: str):
        s, _, end = self.props_at(src, e)
        if self.to302:
            return e.data
        at = Level(e.data, end).gap_offset()
        data = bytearray(e.data)
        # 1.40 stops in the graphics driver when it draws a landscape.
        for k in range(struct.unpack_from('<i', data, end + 4)[0]):
            r, = struct.unpack_from('<i', data, end + 8 + 4 * k)
            if r > 0 and src.class_of(src.exports[r - 1]) in LANDSCAPES:
                struct.pack_into('<i', data, end + 8 + 4 * k, 0)
                self.left_out.append('%s: 1.40 cannot show a landscape, so %s and its ground are left out. A Terrain works in '
                                     'both games.' % (stem, src.obj_name(r)))
        return bytes(data[:at]) + LEVEL_GAP_841 + bytes(data[at:])

    def _collections(self, src: Package, dst: Package, stats) -> set:
        """Writes the 841 matrix list of each StaticMeshCollectionActor from the Translation and Rotation of its
        components, and removes those two properties from the components."""
        import math
        done = set()
        for i, e in enumerate(src.exports, 1):
            if src.class_of(e) != 'StaticMeshCollectionActor':
                continue
            s, props, end = self.props_at(src, e)
            if len(e.data) != end:
                raise ValueError('%s: StaticMeshCollectionActor has a native tail' % e.name)
            arr = next((p for p in props if p.name == 'StaticMeshComponents'), None)
            refs = []
            if arr is not None:
                n, = struct.unpack_from('<i', arr.value)
                refs = struct.unpack_from('<%di' % n, arr.value, 4)
            mats = bytearray()
            for ref in refs:
                t, r = (0.0, 0.0, 0.0), (0, 0, 0)
                if ref > 0:
                    c = src.exports[ref - 1]
                    cs, cprops, cend = self.props_at(src, c)
                    keep = []
                    for p in cprops:
                        if p.name == 'Translation':
                            t = struct.unpack_from('<3f', p.value)
                        elif p.name == 'Rotation':
                            r = struct.unpack_from('<3i', p.value)
                        else:
                            keep.append(p)
                    if len(keep) != len(cprops):
                        head = bytes(c.data[:cs]) + dst.write_props(keep)
                        rels = find_inline_bulk(c.data, c.old_offset)
                        if any(r < cend for r in rels):
                            raise ValueError('%s: inline bulk data inside the properties' % c.name)
                        dst.exports[ref - 1].data = head + bytes(c.data[cend:])
                        dst.exports[ref - 1].bulk_rels = [r - cend + len(head) for r in rels]
                        done.add(ref)
                mats += struct.pack('<16f', *_matrix(t, r))
            dst.exports[i - 1].data = bytes(e.data) + bytes(mats)
            done.add(i)
            stats['collections'] += 1
        return done

    # Shaders

    def add_shader_caches(self, dst: Package, keys: list, name: str) -> list:
        """Appends SeekFreeShaderCacheSM3 and SM5 exports with the converted 3.02 shader maps of `keys`. A key that both
        1.40 caches hold keeps the 1.40 shader map: the same key is the same material version."""
        own = [(k, w) for k, w in keys if not self._target_has(k)]
        if len(own) < len(keys):
            self.report.append('%s: %d shader maps come from the caches of the %s game' % (name, len(keys) - len(own), self.env.target))
        keys = own
        if not keys:
            return []
        g = objport.GraphPort(self.env, name, name, log=self.log, dst=dst)
        g.keys = keys
        out = g.shader_caches()
        self.report += g.report
        return out

    # Packages and imports

    def _embedded(self, src: Package, dst: Package, stats):
        """Gives each embedded package that 1.40 knows the 1.40 GUID and object count, and each object inside it the
        1.40 NetIndex (-1 when 1.40 lacks the object). Unknown packages keep their 3.02 GUID and numbering."""
        known = {}
        stem = os.path.splitext(os.path.basename(src.path))[0].lower()
        for i, e in enumerate(src.exports, 1):
            if e.outer == 0 and e.export_flags & 1 and src.class_of(e) == 'Package':
                n = e.name.lower()
                if n == stem:
                    # The package of the file itself: GUID and object count equal the file's own.
                    dst.exports[i - 1].package_guid = dst.guid
                    stats['own package records'] += 1
                elif e.name_num and src.obj_name(i).lower() in self.net.records:
                    # A second variant (Industrial_2) gets its own 1.40 GUID. With the GUID of the first variant, client and
                    # server number the packages after it differently.
                    d = dst.exports[i - 1]
                    d.package_guid, count = self.net.records[src.obj_name(i).lower()]
                    d.net_objects = [count]
                    known[i] = n
                    stats['package variants given the GUID of the game'] += 1
                elif not e.name_num and n in self.net.guids and n in self.net.counts and n not in self.net.ambiguous:
                    d = dst.exports[i - 1]
                    d.package_guid = self.net.guids[n]
                    d.net_objects = [self.net.counts[n]]
                    known[i] = n
                    stats['packages given the GUID of the game'] += 1
                else:
                    self.unknown_packages[src.obj_name(i)] = e.package_guid
                    if self.owner:
                        self._own_package(src, dst, i)
                    stats['packages the game lacks'] += 1
        for i, e in enumerate(src.exports, 1):
            top = forced_root(src, i)
            if top == i or top not in known:
                continue
            d = dst.exports[i - 1]
            at = net_index_offset(src, e)
            if at is None:
                stats['embedded objects without a NetIndex'] += 1
                continue
            hit = self.net.objects.get(src.path_of(i).lower())
            net = hit[0] if hit and hit[1] == src.class_of(e) else -1
            stats['objects the game has' if net >= 0 else 'objects the game lacks'] += 1
            data = bytearray(d.data)
            struct.pack_into('<i', data, at, net)
            d.data = bytes(data)

    def _own_package(self, src: Package, dst: Package, idx: int):
        """Renames an embedded package that the game lacks. A client that has two maps with one package name and two
        GUIDs refuses the server with a version mismatch."""
        e = src.exports[idx - 1]
        name = '%s_%s' % (e.name, self.owner)
        dst.name(name)
        d = dst.exports[idx - 1]
        d.name = name
        d.package_guid = hashlib.md5(('%s.%d.%s' % (name, e.name_num, self.build)).encode()).digest()
        for a, b in zip(src.imports, dst.imports):
            if a.outer == 0 and a.class_name == 'Package' and a.name.lower() == e.name.lower() and a.name_num == e.name_num:
                b.name = name

    def _imports(self, src: Package, dst: Package, stats):
        """Points each import that 1.40 does not resolve at a 1.40 object of the same class and name."""
        by_name = collections.defaultdict(list)
        for path in self.net.resolves:
            by_name[path.rsplit('.', 1)[-1]].append(path)
        missing = []
        for i in range(1, len(src.imports) + 1):
            im = src.imports[i - 1]
            path = src.path_of(-i)
            low = path.lower()
            if low.split('.')[0] in EDITOR_PACKAGES:
                if im.class_name == 'Package' and im.class_package == 'Core':
                    if im.outer == 0:
                        dst.imports[i - 1].name = 'Engine'
                        dst.name('Engine')
                    continue
                self._repoint(dst, i, 'Engine.Default__Note')
                dst.imports[i - 1].class_package, dst.imports[i - 1].class_name = 'Engine', 'Note'
                dst.name('Note')
                stats['editor imports pointed at Engine.Default__Note'] += 1
                self.report.append('import %s -> Engine.Default__Note' % path)
                continue
            if im.class_name == 'Package' and im.class_package == 'Core':
                continue
            if low in self.net.resolves:
                continue
            target = None
            if low in REDIRECTS:
                target = REDIRECTS[low]
            elif '.default__' in low:
                target = '%s.Default__%s' % ('Engine', im.class_name)
                if target.lower() not in self.net.resolves:
                    target = None
            else:
                cands = [c for c in by_name.get(low.rsplit('.', 1)[-1], [])]
                if len(cands) == 1:
                    target = cands[0]
            if target and target.lower() in self.net.resolves:
                self._repoint(dst, i, target)
                stats['imports pointed at an object of the game'] += 1
                self.report.append('import %s -> %s' % (path, target))
            else:
                missing.append(i)
        return missing

    def _decals_on_140(self, src: Package, dst: Package, keys: list, stats) -> list:
        """Gives the 1.40 material Id to each material that 1.40 keeps resident (the game uses the resident object, not
        the copy in the map) and to each decal material that 1.40 also has. The static parameter sets of the instances of
        these materials move onto the same Id. Only when both 1.40 shader caches hold the key and the texture slots of
        the 1.40 shader map match those of the 3.02 map. Returns the keys that still need converted shader maps."""
        parents = self.env.index['parents']
        caches = [self.env.cache] + list(self.env.others)
        if not hasattr(self, '_c302'):
            from .shadercache import Cache
            self._c302 = Cache(os.path.join(self.cooked, 'RefShaderCache-PC-D3D-SM5.upk'))

        def usable(old_key, new_key):
            hits = [c.find(new_key) for c in caches]
            if any(h is None for h in hits):
                return False
            m302 = self._c302.find(old_key)
            return m302 is None or self._c302.texture_slots(m302) == caches[-1].texture_slots(hits[-1])
        ids, done, decals = {}, set(), set()
        for i, e in enumerate(src.exports, 1):
            cls = src.class_of(e)
            if cls not in ('DecalMaterial', 'Material'):
                continue
            path = src.path_of(i)
            p140 = parents.get(path)
            if not p140 or p140.get('class') != cls:
                continue
            _, props, tail = src.split(e)
            decal = cls == 'DecalMaterial' or any(p.name == 'bUsedWithDecals' and p.bool for p in props)
            if not decal and path.lower() not in self.net.resolves:
                continue
            old = (material.material_resource_id(src, tail), (), (), (), ())
            if not usable(old, (p140['id'], (), (), (), ())):
                continue
            d = dst.exports[i - 1]
            _, _, dtail = dst.split(d)
            at = len(d.data) - len(dtail) + 12
            d.data = d.data[:at] + bytes.fromhex(p140['id']) + d.data[at + 16:]
            ids[i] = p140['id']
            if decal:
                decals.add(i)
            done.add(path)
            stats['materials drawn by shaders of the game'] += 1
        for i, e in enumerate(src.exports, 1):
            if src.class_of(e) not in material.INSTANCE_CLASSES:
                continue
            root, root_path = material.root_parent(src, i)
            base = ids.get(root)
            if base is None and root < 0 and root_path.lower() in self.net.resolves:
                base = (parents.get(root_path) or {}).get('id')
            if base is None:
                continue
            d = dst.exports[i - 1]
            prefix, props, tail = dst.split(d)
            if not any(p.name == 'bHasStaticPermutationResource' and p.bool for p in props) or not tail:
                continue
            perm = material.parse_permutation(dst, tail)
            key = (base,) + tuple(perm.key[1:])
            if not usable(perm.key, key):
                # 1.40 draws a decal with a converted 3.02 shader as a flat colour. A permutation that only repeats the
                # parent's defaults is dropped, so the decal uses the 1.40 shader of the parent.
                if root in decals and self._default_permutation(src, root, perm):
                    d.data = prefix + dst.write_props([p for p in props if p.name != 'bHasStaticPermutationResource'])
                    done.add(src.path_of(i))
                    stats['decal instances given the shader of the parent'] += 1
                continue
            perm.key = key
            d.data = d.data[:len(d.data) - len(tail)] + material.write_permutation_841(dst, perm)
            done.add(src.path_of(i))
            stats['material instances drawn by shaders of the game'] += 1
        return [(k, w) for k, w in keys if w not in done]

    @staticmethod
    def _default_permutation(src: Package, root: int, perm) -> bool:
        """True when every static switch of `perm` has the default value of the switch in the material `root` and the
        permutation sets nothing else."""
        if any(perm.key[2:]):
            return False
        defaults = {}
        for e in src.exports:
            if e.outer != root or src.class_of(e) != 'MaterialExpressionStaticSwitchParameter':
                continue
            guid, value = None, False
            for p in src.split(e)[1]:
                if p.name == 'ExpressionGUID':
                    guid = p.value[:16].hex()
                elif p.name == 'DefaultValue':
                    value = p.bool
            if guid:
                defaults[guid] = value
        return bool(perm.key[1]) and all(s[3] in defaults and bool(s[1]) == defaults[s[3]] for s in perm.key[1])

    def _embed_missing(self, src: Package, dst: Package, missing: list, stats) -> list:
        """Copies each import that 1.40 lacks from the 3.02 packages into the map, under an embedded package named after
        the map, and points the object properties that name the import at the copy. Returns the copied material keys."""
        stem = os.path.splitext(os.path.basename(src.path))[0]
        g = objport.GraphPort(self.env, stem, stem + '_302', log=self.log, dst=dst)
        g.tfc = self.tfc
        copies = {}
        for i in missing:
            im = src.imports[i - 1]
            path = src.path_of(-i)
            pkg, idx = g.resolve(src, -i)
            if not idx:
                if not (self.left_out and path.lower() == 'engine.landscapelayerinfoobject'):
                    self.unresolved[(im.class_package, im.class_name, path)] += 1
                stats['imports the game lacks'] += 1
                continue
            copies[-i] = g.copy(pkg, idx)
            stats['imports copied from 3.02'] += 1
            self.report.append('import %s copied into the map' % path)
        if not copies:
            return []
        root = g.groups[g.root]
        dst.exports[root - 1].net_objects = [g.net]
        while len(dst.depends) < len(dst.exports):
            dst.depends.append([])
        for e in dst.exports:
            s = tag_start(dst, e.data) if e.data else None
            if s is None:
                continue
            data, o, changed = bytearray(e.data), s, False
            while True:
                name, o = dst.fname(data, o)
                if name == 'None':
                    break
                typ, o = dst.fname(data, o)
                size, _ = struct.unpack_from('<ii', data, o)
                o += 8
                if typ == 'BoolProperty':
                    o += 1
                    continue
                if typ in ('StructProperty', 'ByteProperty'):
                    _, o = dst.fname(data, o)
                if typ == 'ObjectProperty' and struct.unpack_from('<i', data, o)[0] in copies:
                    struct.pack_into('<i', data, o, copies[struct.unpack_from('<i', data, o)[0]])
                    changed = True
                    stats['references pointed at a copied import'] += 1
                o += size
            if changed:
                e.data = bytes(data)
        return list(g.keys)

    def _repoint(self, dst: Package, i: int, target: str):
        parts = target.split('.')
        outer = 0
        for part in parts[:-1]:
            outer = dst.add_import('Core', 'Package', outer, part)
        im = dst.imports[i - 1]
        im.outer = outer
        im.name, im.name_num = split_name(parts[-1])
        dst.name(im.name)


def _matrix(t, r):
    import math
    u = math.pi / 32768
    p, y, ro = (v * u for v in r)
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(ro), math.cos(ro)
    rows = [[cp * cy, cp * sy, sp],
            [sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp],
            [-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp]]
    out = []
    for row in rows:
        out += row + [0.0]
    return out + list(t) + [1.0]
