"""Copies 3.02 (893) objects into one 1.40 (841) package without changes: particle systems with the emitters and
modules, plain materials, material instances with the 3.02 parents, and textures. Materials keep the 3.02 Ids.
shaderport converts the 3.02 shader maps to 841, and ShaderCache exports in the same package hold them."""
from __future__ import annotations

import os
import struct
import uuid

from . import material, port, shaderport, texture
from .port import (OBJ_FLAGS, OBJECT_PROPS, PKG_OBJ_FLAGS, ROOT_PKG_FLAGS, SF_FLAGS, Env, _try_props,
                   guid_cache)
from .shadercache import value_key
from .upk import Export, Package, Prop

PORTABLE = ('ParticleSystem', 'Material', 'MaterialInstanceConstant', 'Texture2D')
OBJECT_ARRAYS = ('Emitters', 'LODLevels', 'Modules', 'SpawnModules', 'UpdateModules', 'Expressions', 'ReferencedTextures',
                 'Components')
# Material function list: only an editor recompile reads it. 1.40 crashes at load when the function of an entry is missing.
EDITOR_ONLY = ('MaterialFunctionInfos',)
# 1.40 always keeps these packages in memory. A reference into them stays an import.
RESIDENT = ('Core', 'Engine', 'Startup', 'FoxGame', 'GameFramework', 'FXTX', 'EngineMaterials', 'EngineResources')
CACHE_FLAGS = 0x0007000000000000
# Shaders that 1.40 never asks for: landscape decals and the SM5 one-pass point light shadow pass. A map keeps its
# other shaders when only these do not convert.
OPTIONAL_FACTORIES = {'FLandscapeDecalVertexFactory'}
OPTIONAL_TYPES = {'FOnePassPointShadowProjectionGeometryShader'}
EMPTY_SLOT = bytes(16)      # a shader that the material does not use
_loaded = {}


def target_cache(env, sm: str) -> str:
    """Shader cache of the game that the port writes for. A game with the restored maps has a changed cache; its
    backup is the stock one, which every player has."""
    if env.target == 'editor':
        folder = os.path.join(env.cfg['editor'], 'FoxGame', 'Content')
    else:
        folder = env.cfg['game302'] if env.target == '3.02' else os.path.join(env.cfg['live140'], 'FoxGame', 'CookedPCConsole')
    path = os.path.join(folder, 'RefShaderCache-PC-D3D-%s.upk' % sm)
    stock = path + '.restored-maps-backup'
    return stock if os.path.exists(stock) else path


def caches(env, sm: str) -> tuple:
    """(source cache, target cache, target layout) of one shader platform, loaded once per process."""
    source = os.path.join(env.cfg['cooked302'], 'RefShaderCache-PC-D3D-%s.upk' % sm)
    target = target_cache(env, sm)
    key = (source, os.path.getmtime(source), target, sm)
    if key not in _loaded:
        new = shaderport.CacheFile(source)
        old = shaderport.CacheFile(target)
        by_value = {}
        for m in sorted(new.maps, key=lambda m: not m['whole']):
            by_value.setdefault(value_key(m['key']), m)
        _loaded[key] = (new, old, shaderport.Layout(old, os.path.join(port.USER_DIR, 'layout%s_%s.pkl' % (env.target.replace('.', ''), sm))), by_value)
    return _loaded[key]


def other_game_maps(env, sm: str) -> tuple:
    """(cache, maps by key) of the game that is not the target, for a source cache that lacks a shader map. (None, {})
    when its folder is not set."""
    if env.target == '3.02':
        folder = os.path.join(env.cfg['live140'], 'FoxGame', 'CookedPCConsole') if env.cfg.get('live140') else ''
    else:
        folder = env.cfg.get('game302')
    path = os.path.join(folder, 'RefShaderCache-PC-D3D-%s.upk' % sm) if folder else ''
    if not os.path.exists(path) or os.path.abspath(folder) == os.path.abspath(env.cfg['cooked302']):
        return None, {}
    key = (path, os.path.getmtime(path))
    if key not in _loaded:
        env.log('%s: reading the shader cache of the other game for the missing shader maps' % sm)
        c = shaderport.CacheFile(path)
        _loaded[key] = (c, {value_key(m['key']): m for m in sorted(c.maps, key=lambda m: m['whole'])})
    return _loaded[key]


def resource_841(tail: bytes, refs) -> bytes:
    """The 841 form of an 893 FMaterialResource: no quality level in front, 4 trailing bytes instead of 16. `refs` maps
    each source texture reference to a 1.40 reference."""
    o = 4
    if struct.unpack_from('<ii', tail, o) != (0, 0):
        raise ValueError('material has compile errors or texture dependencies')
    ntex, = struct.unpack_from('<i', tail, o + 32)
    out = bytearray(tail[o:o + 36])
    for r in struct.unpack_from('<%di' % ntex, tail, o + 36):
        out += struct.pack('<i', refs(r))
    q = o + 36 + 4 * ntex
    nlook, = struct.unpack_from('<i', tail, q + 24)
    end = q + 28 + 16 * nlook
    if len(tail) != end + 16:
        raise ValueError('material resource has %d bytes after the texture lookups' % (len(tail) - end))
    return bytes(out + tail[q:end] + tail[end:end + 4])


class GraphPort:
    """Builds one 1.40 package from 3.02 objects and all dependencies of these objects."""

    def __init__(self, env: Env, bundle: str, root: str, log=print, dst: Package | None = None, root_index: int = 0):
        """`dst` and `root_index`: write into this package, under this logical package export. The copied objects
        continue the net object count of that export."""
        self.env, self.bundle, self.root, self.log = env, bundle, root, log
        self.cache_flags = CACHE_FLAGS
        self.cooked = env.cfg['cooked302']
        self.files = {f.lower()[:-4]: f for f in os.listdir(self.cooked) if f.lower().endswith('.upk')}
        self.pkgs = {}
        if dst is None:
            d = self.dst = Package()
            d.folder, d.flags, d.package_source, d.net_count = 'None', SF_FLAGS, 0x85A70CCF, 0
            d.guid = uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.%s_SF' % bundle).bytes
        else:
            self.dst = dst
        self.tfc = texture.TfcWriter('BaseTextures_' + bundle)
        self.groups, self.done, self.net = {}, {}, 0
        if root_index:
            self.groups[root] = root_index
            self.net = (dst.exports[root_index - 1].net_objects or [0])[0]
        self.keys = []          # (key, path) of every copied material resource
        self.filed = {}         # {key by value: key of the same material in the source cache}, where the two differ
        self.tops = []          # top objects. The ObjectReferencer keeps these in memory.
        self.report, self.details = [], []
        self.stats = {}

    # Sources

    def source(self, name: str) -> Package:
        n = name.lower()
        if n not in self.pkgs:
            if n not in self.files:
                raise KeyError('no 3.02 package %s' % name)
            self.pkgs[n] = Package.load(os.path.join(self.cooked, self.files[n]))
            self.pkgs[n].stem = n
        return self.pkgs[n]

    def resolve(self, src: Package, ref: int):
        """(package, export) of a 3.02 reference. The first part of an import path names the 3.02 package to search first."""
        if ref > 0:
            return src, ref
        path = src.path_of(ref)
        head = path.split('.')[0]
        cands = [head] + [c for c in ('FoxGameContent_DLC6', 'FoxGameContent_WPN', 'FoxGameContent_WPNG', 'Startup')
                          if c.lower() != head.lower()]
        for c in cands:
            if c.lower() not in self.files:
                continue
            p = self.source(c)
            for q in (path, path.split('.', 1)[1] if '.' in path and c.lower() == head.lower() else None):
                i = p.find(q) if q else 0
                if i:
                    return p, i
        return None, 0

    # Placement

    def next_net(self) -> int:
        self.net += 1
        return self.net - 1

    def group(self, path: str) -> int:
        """Package export for `root`.`path`."""
        full = self.root + ('.' + path if path else '')
        if full in self.groups:
            return self.groups[full]
        d = self.dst
        if path:
            outer = self.group(path.rsplit('.', 1)[0] if '.' in path else '')
            name = path.rsplit('.', 1)[-1]
            e = Export(d.import_path('Core', 'Class', 'Core.Package'), 0, outer, name, 0, 0, PKG_OBJ_FLAGS, 1, [],
                       b'\0' * 16, 0, struct.pack('<iii', self.next_net(), d.name('None'), 0))
        else:
            e = Export(d.import_path('Core', 'Class', 'Core.Package'), 0, 0, self.root, 0, 0, PKG_OBJ_FLAGS, 1, [],
                       uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.logical.' + self.root).bytes, ROOT_PKG_FLAGS,
                       struct.pack('<iii', -1, d.name('None'), 0))
        d.exports.append(e)
        self.groups[full] = len(d.exports)
        return self.groups[full]

    # Copying

    def copy(self, src: Package, idx: int, top: bool = True) -> int:
        """Copies a 3.02 export and the exports inside it; returns the 1.40 index."""
        key = (src.stem if hasattr(src, 'stem') else src.path, idx)
        if key in self.done:
            return self.done[key]
        d = self.dst
        unit = [idx] + self._inside(src, idx)
        path = src.path_of(idx)
        outer = self.group(path.rsplit('.', 1)[0] if '.' in path else '')
        new = {}
        for j in unit:
            x = src.exports[j - 1]
            cls = d.import_path('Core', 'Class', src.path_of(x.class_ref))
            o = outer if j == idx else None
            d.exports.append(Export(cls, 0, o or 0, x.name, x.name_num, 0, OBJ_FLAGS, 1, [], b'\0' * 16, 0, b''))
            new[j] = len(d.exports)
            self.done[(key[0], j)] = new[j]
        for j in unit[1:]:
            d.exports[new[j] - 1].outer = new[src.exports[j - 1].outer]
        if top:
            self.tops.append(new[idx])
        for j in unit:
            self._fill(src, j, new)
        return new[idx]

    def _inside(self, src: Package, idx: int) -> list:
        out, inside, changed = [], {idx}, True
        while changed:
            changed = False
            for j, x in enumerate(src.exports, 1):
                if j not in inside and x.outer in inside:
                    inside.add(j)
                    out.append(j)
                    changed = True
        return out

    def _ref(self, src: Package, r: int, new: dict, where: str) -> int:
        """1.40 reference for a 3.02 reference found in a copied object."""
        if r == 0:
            return 0
        if r > 0 and r in new:
            return new[r]
        d = self.dst
        path = src.path_of(r)
        cp, cn = src.class_package_of(r)
        if r < 0 and (cn == 'Class' or path.split('.')[0] in RESIDENT):
            return d.import_path(cp, cn, path)
        p, i = self.resolve(src, r)
        if not i:
            self.report.append('%s: %s %s is not in the 3.02 files. The port sets the reference to None.' % (where, cn, path))
            return 0
        c = p.class_of(p.exports[i - 1])
        if c not in PORTABLE:
            self.report.append('%s: the port does not copy the class %s. The port sets the reference to %s %s to None.' % (
                where, c, cn, path))
            return 0
        return self.copy(p, i, top=False)

    def _props(self, src: Package, cls: str, props: list, new: dict, where: str) -> list:
        out = []
        schema = self.env.schema
        for q in props:
            if q.name in EDITOR_ONLY:
                self.report.append('%s: %s.%s is editor data. The port removes the property.' % (where, cls, q.name))
                continue
            if schema.props(cls) is not None and not schema.has_prop(cls, q.name):
                self.report.append('%s: the target does not have %s.%s. The port removes the property.' % (where, cls, q.name))
                continue
            out.append(self._remap(src, q, new, where))
        return out

    def _remap(self, src: Package, q: Prop, new: dict, where: str) -> Prop:
        d, v = self.dst, q.value
        if q.type in OBJECT_PROPS and len(v) >= 4:
            v = struct.pack('<i', self._ref(src, struct.unpack_from('<i', v)[0], new, where)) + v[4:]
        elif q.type == 'NameProperty' or (q.type == 'ByteProperty' and len(v) == 8):
            i, n = struct.unpack_from('<ii', v)
            v = struct.pack('<ii', d.name(src.names[i][0]), n)
        elif q.type == 'StructProperty':
            sub = _try_props(src, v, 0)
            if sub is not None:
                v = d.write_props([self._remap(src, x, new, where) for x in sub])
        elif q.type == 'ArrayProperty' and q.name in OBJECT_ARRAYS and len(v) == 4 + 4 * struct.unpack_from('<i', v)[0]:
            n, = struct.unpack_from('<i', v)
            refs = struct.unpack_from('<%di' % n, v, 4)
            v = struct.pack('<%di' % (n + 1), n, *(self._ref(src, r, new, where) for r in refs))
        elif q.type == 'ArrayProperty' and len(v) >= 4:
            n, = struct.unpack_from('<i', v)
            items, o = [], 4
            for _ in range(n):
                sub = _try_props(src, v, o, partial=True)
                if sub is None:
                    items = None
                    break
                items.append(sub[0])
                o = sub[1]
            if items is not None and n and o == len(v):
                v = struct.pack('<i', n) + b''.join(d.write_props([self._remap(src, x, new, where) for x in it]) for it in items)
        return Prop(q.name, q.type, q.index, v, d.names[d.name(q.sub)][0] if q.sub else '', q.bool, q.name_num)

    def _fill(self, src: Package, j: int, new: dict):
        d = self.dst
        x = src.exports[j - 1]
        cls = src.class_of(x)
        e = d.exports[new[j] - 1]
        where = src.path_of(j)
        net = self.next_net()
        if cls == 'Texture2D':
            warnings = []
            data, rels = texture.transcode(src, x, d, self.cooked, self.tfc, self.env.schema, warnings, path=where,
                                           stock=self.env.stock_mips)
            e.data, e.bulk_rels = struct.pack('<i', net) + data[4:], rels
            self.report += warnings
            return
        start = src.prop_start(x)
        props, end = src.props(x.data, start)
        out = self._props(src, cls, props, new, where)
        tail = bytes(x.data[end:])
        if cls == 'Material':
            tail = resource_841(tail, lambda r: self._ref(src, r, new, where))
            self.keys.append(((material.material_resource_id(src, x.data[end:]), (), (), (), ()), where))
        elif cls == 'MaterialInstanceConstant' and tail:
            perm = material.parse_permutation(src, tail)
            perm.textures = [self._ref(src, r, new, where) for r in perm.textures]
            tail = material.write_permutation_841(d, perm)
            self.keys.append((perm.key, where))
        elif tail:
            self.report.append('%s: the port copies the %d bytes after the %s properties without changes.' % (where, len(tail), cls))
        e.data = struct.pack('<i', net) + bytes(x.data[4:start]) + d.write_props(out) + tail

    # Shaders and files

    def shader_caches(self, platforms=('SM3', 'SM5')) -> list:
        """ShaderCache exports with the converted 3.02 maps of every copied material resource. Each export keeps the
        relocations in `abs_rels`. A writer that moves the export must apply them at the final position."""
        out = []
        convert = shaderport.port_shader if self.env.target == '1.40' else shaderport.port_shader_302
        for sm in platforms:
            self.log('%s: reading the shader caches of the source and of %s' % (sm, self.env.target))
            new, old, lay, by_value = caches(self.env, sm)
            entries, maps = {}, []
            for key, where in self.keys:
                m, source = by_value.get(value_key(self.filed.get(value_key(key), key))), new
                if not m or not m['whole']:
                    other, others = other_game_maps(self.env, sm)
                    better = others.get(value_key(key))
                    if better and (not m or better['whole']):
                        m, source = better, other
                        self.report.append('%s %s: shader map from the %s game' % (
                            sm, where, '1.40' if source.version == 841 else '3.02'))
                if not m:
                    self.report.append('%s %s: the source cache has no shader map for this material' % (sm, where))
                    continue
                if not m['whole']:
                    self.report.append('%s %s: the source cache has no complete shader map, the game draws the default material' % (sm, where))
                r = source.map_rec(m)
                if r.key[0] != key[0]:
                    r.rekey(key[0])
                done, failed = {}, []
                for vf, t, sid in r.shaders():
                    if sid == EMPTY_SLOT:
                        continue
                    try:
                        e = source.entry(sid)
                        c, same, how = convert(e, lay, vf, True) if source.version == 841 and self.env.target != '1.40' else convert(e, lay, vf)
                    except ValueError as ex:
                        failed.append((vf, t, ex))
                        continue
                    # The editor drops the shaders of its own cache that no complete material uses.
                    if same and self.env.target == 'editor':
                        same, how = None, 'converted'
                    kind = how.split(',')[0]
                    self.stats[kind] = self.stats.get(kind, 0) + 1
                    if how.startswith('converted to the layout'):
                        self.details.append('%s %s %s %s: %s' % (sm, where, vf, t, how))
                    done[(vf, t, sid)] = (c, same)
                optional = [f for f in failed if f[0] in OPTIONAL_FACTORIES or f[1] in OPTIONAL_TYPES
                            or 'DomainShader' in f[1] or 'HullShader' in f[1]]
                if len(optional) < len(failed):
                    self.report.append('%s %s: the port leaves out the shader map. %d shaders do not convert: %s' % (
                        sm, where, len(failed), '; '.join('%s %s: %s' % f for f in failed)))
                    continue
                if optional:
                    gone = set((f[0], f[1]) for f in optional)
                    r.drop(lambda vf, t: (vf, t) in gone)
                    done = {k: v for k, v in done.items() if (k[0], k[1]) not in gone}
                    self.stats['left out, not used by the game'] = self.stats.get('left out, not used by the game', 0) + len(optional)
                for (vf, t, sid), (c, same) in done.items():
                    if same:
                        r.set_shader(vf, t, same)
                    else:
                        entries.setdefault(sid, c)
                maps.append(r)
            if not maps:
                continue
            data, rels = shaderport.cache_blob(self.dst, old.head, list(entries.values()), maps, old.version, old.licensee)
            e = Export(self.dst.import_path('Core', 'Class', 'Engine.ShaderCache'), 0, 0, 'SeekFreeShaderCache' + sm, 0, 0,
                       self.cache_flags, 0, [], b'\0' * 16, 0, data)
            e.abs_rels = rels
            self.dst.exports.append(e)
            out.append(len(self.dst.exports))
            self.report.append('%s: the package gets %d shader maps and %d shaders, %d bytes. Shaders: %s.' % (
                sm, len(maps), len(entries), len(data), ', '.join('%d %s' % (n, k) for k, n in sorted(self.stats.items()))))
            self.stats = {}
        self.tops += out
        return out

    def finish(self, out_dir: str, compress: bool = False) -> str:
        """Writes <out_dir>/<bundle>/ with the package, the texture file cache, the GuidCache and the engine settings
        that load the package."""
        d = self.dst
        refs = sorted(set(self.tops))
        body = struct.pack('<i', len(refs)) + struct.pack('<%di' % len(refs), *refs)
        d.exports.append(Export(d.import_path('Core', 'Class', 'Engine.ObjectReferencer'), 0, 0, 'ObjectReferencer', 0, 0,
                                0x0007000000000000, 0, [], b'\0' * 16, 0,
                                struct.pack('<i', -1) + d.write_props([Prop('ReferencedObjects', 'ArrayProperty', 0, body)])))
        d.exports[self.group('') - 1].net_objects = [self.net]
        d.depends = [[] for _ in d.exports]
        bundle_dir = os.path.join(out_dir, self.bundle)
        os.makedirs(bundle_dir, exist_ok=True)
        name = self.bundle + '_SF'
        d.save(os.path.join(bundle_dir, name + '.upk'), compress)
        if self.tfc.buf:
            self.tfc.save(os.path.join(bundle_dir, self.tfc.name + '.tfc'))
        guids = {name: d.guid, self.root: d.exports[self.group('') - 1].package_guid}
        open(os.path.join(bundle_dir, 'GuidCache_%s.upk' % self.bundle), 'wb').write(guid_cache(guids))
        with open(os.path.join(bundle_dir, 'PCConsole-FoxEngine.ini'), 'wb') as f:
            f.write(('[Engine.PackagesToFullyLoadForDLC]\r\n+LoadForAllGameTypes=\r\n+Package=%s\r\n' % name).encode('latin-1'))
        self.report.append('wrote %s: %d exports, %d bytes of streamed mips' % (bundle_dir, len(d.exports), len(self.tfc.buf)))
        return bundle_dir
