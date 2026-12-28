"""Operations: analyse a package, fix the material instances of a ported package, port textures and material
instances from a 3.02 package into a new 1.40 DLC bundle, decode a texture for a preview."""
from __future__ import annotations

import json
import os
import struct
import uuid

from . import material, texture
from .material import INSTANCE_CLASSES, MATERIAL_CLASSES
from .schema import Schema
from .shadercache import Cache
from .upk import Export, Package, Prop

HERE = os.path.dirname(os.path.abspath(__file__))
USER_DIR = HERE     # the SDK service puts its cache folder here
CONFIG = os.path.join(USER_DIR, 'config.json')
DEFAULTS = {
    'live140': '',
    'cooked302': '',     # source of a port
    'game302': '',       # the 3.02 game itself
    'target': '1.40',
}
IMMUTABLE_STRUCTS = ('Vector', 'Vector2D', 'Vector4', 'Rotator', 'Color', 'LinearColor', 'Guid', 'Quat', 'Plane',
                     'Box', 'Matrix', 'IntPoint', 'TwoVectors', 'BoxSphereBounds')
OBJECT_PROPS = ('ObjectProperty', 'ComponentProperty', 'ClassProperty', 'InterfaceProperty')
OBJ_FLAGS = 0x000F000400000000
PKG_OBJ_FLAGS = 0x0007000400000000
SF_FLAGS = 0x00880009
ROOT_PKG_FLAGS = 0x20000001


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG):
        cfg.update(json.load(open(CONFIG)))
    return cfg


def save_config(cfg: dict):
    json.dump(cfg, open(CONFIG, 'w'), indent=1)


class Env:
    """The 1.40 install, its shader cache, the donor index and the 1.40 schema, loaded once."""

    def __init__(self, cfg: dict | None = None, log=print):
        self.cfg = cfg or load_config()
        self.log = log
        self._cache = self._index = None
        self._others = self._stock_mips = None
        self.target = self.cfg.get('target', '1.40')
        self.schema = Schema()

    @property
    def cache(self) -> Cache:
        if self._cache is None:
            path = os.path.join(self.cfg['live140'], 'FoxGame', 'CookedPCConsole', 'RefShaderCache-PC-D3D-SM3.upk')
            self.log('reading the 1.40 shader cache %s' % path)
            self._cache = Cache(path)
        return self._cache

    @property
    def others(self) -> list:
        """The SM5 cache (DX11, the default renderer); every key a port uses must be in it too."""
        if self._others is None:
            path = os.path.join(self.cfg['live140'], 'FoxGame', 'CookedPCConsole', 'RefShaderCache-PC-D3D-SM5.upk')
            self._others = []
            if os.path.exists(path):
                self.log('reading the 1.40 shader cache %s' % path)
                self._others.append(Cache(path))
        return self._others

    def target_caches(self) -> list:
        """SM3 and SM5 cache of the game that the port writes for."""
        if self.target != '3.02':
            return [self.cache] + list(self.others)
        if not hasattr(self, '_caches302'):
            from .objport import target_cache
            self._caches302 = [Cache(target_cache(self, sm)) for sm in ('SM3', 'SM5')]
        return self._caches302

    @property
    def index(self) -> dict:
        if self._index is None:
            path = os.path.join(USER_DIR, material.INDEX_NAME)
            if not os.path.exists(path):
                path = os.path.join(HERE, material.INDEX_NAME)
            if not os.path.exists(path):
                self.rebuild_index()
                path = os.path.join(USER_DIR, material.INDEX_NAME)
            self._index = material.load_index(path)
        return self._index

    @property
    def stock_mips(self) -> texture.StockMips:
        if self._stock_mips is None:
            path = os.path.join(USER_DIR, texture.STOCK_MIPS_NAME)
            if not os.path.exists(path):
                path = os.path.join(HERE, texture.STOCK_MIPS_NAME)
            self._stock_mips = texture.StockMips(self.cfg['live140'], path)
        return self._stock_mips

    def rebuild_index(self):
        idx = material.build_index(self.cfg['live140'], self.cache, self.log)
        material.save_index(idx, os.path.join(USER_DIR, material.INDEX_NAME))
        texture.StockMips.build(self.cfg['live140'], os.path.join(USER_DIR, texture.STOCK_MIPS_NAME), self.log)
        self._index = self._stock_mips = None


# Analysis

def analyse(env: Env, pkg: Package, prefix: str = '') -> list[dict]:
    rows = []
    for i, e in enumerate(pkg.exports, 1):
        cls = pkg.class_of(e)
        path = pkg.path_of(i)
        if prefix and not (path == prefix or path.startswith(prefix + '.')):
            continue
        try:
            if cls == 'Texture2D':
                rows.append(_texture_row(env, pkg, i, e, path))
            elif cls in INSTANCE_CLASSES:
                rows.append(_instance_row(env, pkg, i, e, path))
            elif cls in MATERIAL_CLASSES:
                rows.append(_material_row(env, pkg, i, e, path))
        except Exception as ex:  # noqa: BLE001
            rows.append({'index': i, 'path': path, 'class': cls, 'status': 'error', 'summary': 'cannot read',
                         'notes': [repr(ex)]})
    return rows


def _texture_row(env, pkg, i, e, path):
    inf = texture.info(pkg, e)
    notes = []
    for key in ('format', 'lod_group', 'compression'):
        if inf[key] and not env.schema.has_enum_value(inf[key]):
            notes.append('%s %s does not exist in 1.40' % (key, inf[key]))
    _, props, _ = pkg.split(e)
    extra = [p.name for p in props if not env.schema.has_prop('Texture2D', p.name)]
    if extra:
        notes.append('properties 1.40 does not have (dropped on port): ' + ', '.join(extra))
    if pkg.version > 841:
        notes.append('3.02 layout: the 28-byte mobile mip tail is removed on port')
    if inf['streamed']:
        tfc = inf['tfc']
        where = env.cfg['cooked302'] if pkg.version > 841 else os.path.dirname(pkg.path)
        if tfc and not os.path.exists(os.path.join(where, tfc + '.tfc')):
            notes.append('streamed mips are in %s.tfc, which is not in %s' % (tfc, where))
    in140 = path in env.index.get('textures', {})
    if in140 and pkg.version > 841:
        notes.append('1.40 already has a texture at this path')
    status = 'error' if any('does not exist' in n for n in notes) else 'ok'
    summary = '%s %dx%d, %d mips (%d streamed%s)' % (inf['format'], inf['size'][0], inf['size'][1], inf['mips'],
                                                    inf['streamed'], ', ' + inf['tfc'] if inf['tfc'] else '')
    return {'index': i, 'path': path, 'class': 'Texture2D', 'status': status, 'summary': summary, 'notes': notes}


def _instance_row(env, pkg, i, e, path):
    _, props, tail = pkg.split(e)
    has_perm = any(p.name == 'bHasStaticPermutationResource' and p.bool for p in props) and tail
    root_ref, root = material.root_parent(pkg, i)
    key = material.parse_permutation(pkg, tail).key if has_perm else None
    own = material.texture_params(pkg, props)
    notes = []
    if pkg.version <= 841 and key is not None:
        m = env.cache.find(key)
        missing = [c.label for c in [env.cache] + env.others if c.find(key) is None]
        status = 'error' if missing else 'ok'
        notes.append('its shader key is NOT in the %s cache' % ', '.join(missing) if missing else
                     'its shader key is in the 1.40 caches (%s)' % ', '.join(c.label for c in [env.cache] + env.others))
        plan = material.Plan(path, root, 'exact' if m else 'missing', {s[0]: s[1] for s in key[1]}, m)
        if m:
            plan.samples = env.cache.texture_slots(m)
    else:
        plan = material.plan_instance(key, root, env.index, env.cache, path, env.others)
        status = {'exact': 'ok', 'nearest': 'warn'}.get(plan.status, 'error')
        if plan.status == 'parent-only' and plan.samples:
            status = 'ok'
        if plan.missing_in:
            status = 'error'
        if plan.status == 'nearest':
            notes.append('no 1.40 shader with the same switches; nearest differs in: ' + ', '.join(plan.differs))
        if plan.note:
            notes.append(plan.note)
        if plan.donor:
            notes.append('1.40 donor: %s (%s)' % (plan.donor['path'], plan.donor['package']))
    if plan.samples:
        chain = _chain_params(pkg, i)
        parent = env.index['parents'].get(root, {})
        generic = material.generic_textures(env.index)
        for slot, name in sorted(plan.samples.items()):
            if name and name not in chain and name in parent.get('defaults', {}):
                default = parent['defaults'][name][2]
                if default in generic:
                    notes.append('info: %s is not set; the shared default %s is used, as in stock' % (name, default))
                    continue
                status = 'warn' if status == 'ok' else status
                notes.append('the 1.40 shader samples %s, which this instance does not set: it shows the parent '
                             'default %s, made for another asset' % (name, default))
        defaults = parent.get('defaults', {})
        shared = {n for n, t in defaults.items() if t[2] in generic}
        rename = material.param_renames(set(own), set(chain), plan.samples, set(defaults), shared) \
            if plan.status == 'exact' else {}
        unused = sorted(n for n in own if n not in plan.samples.values() and not n.startswith('Mobile'))
        if unused:
            known = [n for n in unused if n in defaults]
            if known:
                notes.append('info: set but not sampled with these switches (as in 3.02): ' + ', '.join(known))
            other = [n for n in unused if n not in defaults and n not in rename]
            if other:
                status = 'warn' if status == 'ok' else status
                notes.append('the 1.40 parent has no parameter named ' + ', '.join(other))
        for a, b in rename.items():
            status = 'warn' if status == 'ok' else status
            notes.append('%s is renamed to %s on port (the 1.40 parent names that parameter %s)' % (a, b, b))
    on = [n for n, v in (plan.source_switches or {}).items() if v]
    summary = 'parent %s; switches on: %s; 1.40: %s' % (root, ', '.join(on) or '-', plan.status)
    return {'index': i, 'path': path, 'class': pkg.class_of(e), 'status': status, 'summary': summary, 'notes': notes,
            'plan': plan}


def _chain_params(pkg: Package, idx: int) -> set:
    out = set()
    ref = idx
    for _ in range(16):
        if ref <= 0:
            break
        e = pkg.exports[ref - 1]
        if pkg.class_of(e) not in INSTANCE_CLASSES:
            break
        _, props, _ = pkg.split(e)
        out |= set(material.texture_params(pkg, props))
        ref = material.obj_ref(pkg, props, 'Parent')
    return out


def _material_row(env, pkg, i, e, path):
    _, _, tail = pkg.split(e)
    mid = material.material_resource_id(pkg, tail)
    notes = []
    parent = env.index['parents'].get(path)
    if pkg.version > 841:
        if parent:
            status = 'ok'
            notes.append('1.40 has this material (%s); instances use it as their parent' % parent['package'])
        else:
            status = 'error'
            notes.append('1.40 has no material at this path and no shader map for it: a port needs a 1.40 parent')
    else:
        missing = [c.label for c in [env.cache] + env.others if c.find((mid, (), (), (), ())) is None]
        status = 'error' if missing else 'ok'
        notes.append('its own shader key is NOT in the %s cache' % ', '.join(missing) if missing else
                     'its own shader key is in the 1.40 caches')
    return {'index': i, 'path': path, 'class': pkg.class_of(e), 'status': status, 'summary': 'material Id ' + mid[:8],
            'notes': notes}


# Fix a ported package

def fix(env: Env, target_path: str, source_path: str, out_path: str, compress: bool = False,
        only: list[str] | None = None) -> list[str]:
    """Rebuilds the static permutations of every material instance of a ported 1.40 package from the switches its 3.02
    source has, against the 1.40 shader cache. Instances that stand for a 3.02 plain material point at the 1.40
    material of the same path. `only` limits the fix to the instances with these names."""
    tgt = Package.load(target_path)
    src = Package.load(source_path, bulk=False)
    if tgt.version != 841:
        raise ValueError('%s is not a 1.40 package' % target_path)
    by_name = {}
    for j, e in enumerate(src.exports, 1):
        if src.class_of(e) in INSTANCE_CLASSES + MATERIAL_CLASSES:
            by_name.setdefault(e.name, []).append(j)
    report = []
    for i, e in enumerate(tgt.exports, 1):
        if tgt.class_of(e) not in INSTANCE_CLASSES:
            continue
        path = tgt.path_of(i)
        if only and e.name not in only:
            continue
        j = src.find(path)
        if not j and len(by_name.get(e.name, [])) == 1:
            j = by_name[e.name][0]
        if not j:
            report.append('%s: no 3.02 source, left as it is' % path)
            continue
        se = src.exports[j - 1]
        if src.class_of(se) in MATERIAL_CLASSES:
            spath = src.path_of(j)
            if spath in env.index['parents']:
                plan = material.Plan(path, spath, 'parent-only')
                report.append(material.rebuild_instance(tgt, i, plan, env.index, env.cache, env.schema) +
                              ' (the 3.02 material %s becomes the 1.40 one)' % spath)
            else:
                report.append('%s: the 3.02 material %s has no 1.40 counterpart, left as it is' % (path, spath))
            continue
        _, sprops, stail = src.split(se)
        has_perm = any(p.name == 'bHasStaticPermutationResource' and p.bool for p in sprops) and stail
        key = material.parse_permutation(src, stail).key if has_perm else None
        _, root = material.root_parent(src, j)
        plan = material.plan_instance(key, root, env.index, env.cache, path, env.others)
        if plan.status == 'no-parent':
            report.append('%s: %s, left as it is' % (path, plan.note))
            continue
        if plan.status == 'parent-only' and key is None:
            plan.note = 'the 3.02 instance has no static permutation'
        report.append(material.rebuild_instance(tgt, i, plan, env.index, env.cache, env.schema) +
                      (' (%s)' % plan.note if plan.note else ''))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tgt.save(out_path, compress)
    return report


# Port into a new bundle

def port(env: Env, source_path: str, roots: list[str], out_dir: str, bundle: str, compress: bool = False,
         paths: list[str] | None = None) -> list[str]:
    """Writes FoxGame/DLC/PCConsole/<bundle>/ with <bundle>_SF.upk, BaseTextures_<bundle>.tfc, GuidCache_<bundle>.upk
    and PCConsole-FoxEngine.ini: the Texture2D and material instance exports under `roots` (or the `paths` listed),
    plus the source textures those instances use. Plain materials are not ported; instances use the 1.40 material
    of the same path."""
    src = Package.load(source_path)
    paths = set(paths or ())
    report = []
    wanted = []
    for i, e in enumerate(src.exports, 1):
        cls = src.class_of(e)
        if cls not in ('Texture2D',) + INSTANCE_CLASSES + MATERIAL_CLASSES:
            continue
        p = src.path_of(i)
        if (paths and p in paths) or any(p == r or p.startswith(r + '.') for r in roots):
            wanted.append(i)
    for i in list(wanted):
        if src.class_of(src.exports[i - 1]) in INSTANCE_CLASSES:
            _, props, _ = src.split(src.exports[i - 1])
            for t in material.texture_params(src, props).values():
                if t > 0 and t not in wanted and src.path_of(t) not in env.index.get('textures', {}):
                    wanted.append(t)
                    report.append('also ports %s (used by %s)' % (src.path_of(t), src.path_of(i)))
    keep = []
    for i in wanted:
        e = src.exports[i - 1]
        p = src.path_of(i)
        cls = src.class_of(e)
        if cls in MATERIAL_CLASSES:
            report.append('%s: plain material, not ported (%s)' % (
                p, 'instances use the 1.40 material' if p in env.index['parents'] else 'NO 1.40 material at this path'))
            continue
        if cls == 'Texture2D' and p in env.index.get('textures', {}) and src.version > 841:
            report.append('%s: 1.40 has this texture already; it is ported as a copy anyway' % p)
        keep.append(i)
    bundle_dir = os.path.join(out_dir, bundle)
    os.makedirs(bundle_dir, exist_ok=True)
    dst = Package()
    dst.folder = 'None'
    dst.flags = SF_FLAGS
    dst.package_source = 0x85A70CCF
    dst.guid = uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.%s_SF' % bundle).bytes
    dst.net_count = 0
    tfc = texture.TfcWriter('BaseTextures_' + bundle)
    pkg_cls = dst.import_path('Core', 'Class', 'Core.Package')
    tex_cls = dst.import_path('Core', 'Class', 'Engine.Texture2D')
    mic_cls = dst.import_path('Core', 'Class', 'Engine.MaterialInstanceConstant')
    groups = {}
    net = {}

    def group(path):
        if path in groups:
            return groups[path]
        outer = group(path.rsplit('.', 1)[0]) if '.' in path else 0
        root = '.' not in path
        e = Export(pkg_cls, 0, outer, path.rsplit('.', 1)[-1], 0, 0, PKG_OBJ_FLAGS, 1, [], b'\0' * 16, 0,
                   struct.pack('<i', -1) + struct.pack('<ii', dst.name('None'), 0))
        if root:
            e.package_flags = ROOT_PKG_FLAGS
            e.package_guid = uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.logical.' + path).bytes
        dst.exports.append(e)
        groups[path] = len(dst.exports)
        return groups[path]
    new_index = {}
    for i in keep:
        p = src.path_of(i)
        outer = group(p.rsplit('.', 1)[0])
        e = src.exports[i - 1]
        cls = tex_cls if src.class_of(e) == 'Texture2D' else mic_cls
        dst.exports.append(Export(cls, 0, outer, e.name, e.name_num, 0, OBJ_FLAGS, 1, [], b'\0' * 16, 0, b''))
        new_index[i] = len(dst.exports)
    plans = []
    for i in keep:
        e = src.exports[i - 1]
        d = dst.exports[new_index[i] - 1]
        root = src.path_of(i).split('.')[0]
        netidx = net.setdefault(root, 0)
        net[root] = netidx + 1
        if src.class_of(e) == 'Texture2D':
            warnings = []
            data, rels = texture.transcode(src, e, dst, env.cfg['cooked302'] if src.version > 841 else
                                           os.path.dirname(src.path), tfc, env.schema, warnings, path=src.path_of(i),
                                           stock=env.stock_mips)
            d.data = struct.pack('<i', netidx) + data[4:]
            d.bulk_rels = rels
            report += warnings
            continue
        _, props, tail = src.split(e)
        props = [_remap_prop(src, dst, p, new_index) for p in props if p.name != 'Parent']
        d.data = struct.pack('<i', netidx) + dst.write_props(props)
        has_perm = any(p.name == 'bHasStaticPermutationResource' and p.bool for p in props) and tail
        key = material.parse_permutation(src, tail).key if has_perm else None
        _, rootp = material.root_parent(src, i)
        plans.append((new_index[i], material.plan_instance(key, rootp, env.index, env.cache, src.path_of(i), env.others)))
    for idx, plan in plans:
        report.append(material.rebuild_instance(dst, idx, plan, env.index, env.cache, env.schema) +
                      (' (%s)' % plan.note if plan.note else ''))
    for path, idx in groups.items():
        if '.' not in path:
            dst.exports[idx - 1].net_objects = [net.get(path, 0)]
    dst.depends = [[] for _ in dst.exports]
    name = bundle + '_SF'
    dst.save(os.path.join(bundle_dir, name + '.upk'), compress)
    if tfc.buf:
        tfc.save(os.path.join(bundle_dir, tfc.name + '.tfc'))
    guids = {name: dst.guid}
    for path, idx in groups.items():
        if '.' not in path:
            guids[path] = dst.exports[idx - 1].package_guid
    open(os.path.join(bundle_dir, 'GuidCache_%s.upk' % bundle), 'wb').write(guid_cache(guids))
    with open(os.path.join(bundle_dir, 'PCConsole-FoxEngine.ini'), 'wb') as f:
        f.write(('[Engine.PackagesToFullyLoadForDLC]\r\n+LoadForAllGameTypes=\r\n+Package=%s\r\n' % name).encode('latin-1'))
    report.append('wrote %s (%d exports, %d bytes of streamed mips)' % (bundle_dir, len(dst.exports), len(tfc.buf)))
    return report


def _remap_prop(src: Package, dst: Package, p: Prop, new_index: dict) -> Prop:
    def ref(r):
        if r == 0:
            return 0
        if r > 0 and r in new_index:
            return new_index[r]
        cp, cn = src.class_package_of(r)
        return dst.import_path(cp, cn, src.path_of(r))
    v = p.value
    if p.type in OBJECT_PROPS and len(v) >= 4:
        v = struct.pack('<i', ref(struct.unpack_from('<i', v)[0])) + v[4:]
    elif p.type == 'NameProperty' or (p.type == 'ByteProperty' and len(v) == 8):
        i, n = struct.unpack_from('<ii', v)
        v = struct.pack('<ii', dst.name(src.names[i][0]), n)
    elif p.type == 'StructProperty' and p.sub not in IMMUTABLE_STRUCTS:
        sub = _try_props(src, v, 0)
        if sub is not None:
            v = dst.write_props([_remap_prop(src, dst, x, new_index) for x in sub])
    elif p.type == 'ArrayProperty' and len(v) >= 4:
        n, = struct.unpack_from('<i', v)
        items, o = [], 4
        for _ in range(n):
            sub = _try_props(src, v, o, partial=True)
            if sub is None:
                items = None
                break
            props, o = sub
            items.append(props)
        if items is not None and o == len(v):
            v = struct.pack('<i', n) + b''.join(dst.write_props([_remap_prop(src, dst, x, new_index) for x in it])
                                                for it in items)
    return Prop(p.name, p.type, p.index, v, dst.names[dst.name(p.sub)][0] if p.sub else '', p.bool, p.name_num)


def _try_props(pkg: Package, data: bytes, o: int, partial: bool = False):
    try:
        props, end = pkg.props(data, o)
    except (ValueError, struct.error, IndexError):
        return None
    if partial:
        return props, end
    return props if end == len(data) else None


def guid_cache(package_guids: dict) -> bytes:
    """GuidCache_<bundle>.upk: package name -> GUID, so the linker finds the logical packages of a seekfree file."""
    g = Package()
    g.flags = 0x0000000C
    g.package_source = 0x85A70CCF
    g.guid = uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.guidcache.' + '.'.join(sorted(package_guids))).bytes
    g.net_count = 0
    cls = g.import_path('Core', 'Class', 'Engine.GuidCache')
    body = bytearray(struct.pack('<iii', -1, g.name('None'), 0))
    body += struct.pack('<i', len(package_guids))
    for name, guid in sorted(package_guids.items()):
        body += struct.pack('<ii', g.name(name), 0) + guid[:16]
    g.exports.append(Export(cls, 0, 0, 'GuidCache', 0, 0, 0x0007000000000000, 0, [], b'\0' * 16, 0, bytes(body)))
    g.depends = [[]]
    return g.to_bytes(False)


# Preview

def preview(env: Env, pkg: Package, idx: int, mip: int | None = None, max_size: int = 1024):
    """(RGBA array, mip used) of a Texture2D; picks the largest mip at most `max_size` wide that has data."""
    e = pkg.exports[idx - 1]
    t = texture.parse(pkg, e)
    tfc_dir = env.cfg['cooked302'] if pkg.version > 841 else os.path.dirname(pkg.path)
    order = [mip] if mip is not None else [k for k, m in enumerate(t.mips) if m.width <= max_size] + list(range(len(t.mips)))
    last = None
    for k in order:
        m = t.mips[k]
        if m.flags & texture.BULK_UNUSED or (m.payload is None and not m.flags & texture.BULK_SEPARATE):
            continue
        try:
            data, w, h, fmt = texture.mip_bytes(pkg, e, k, tfc_dir)
            return texture.decode(data, w, h, fmt), k
        except (OSError, ValueError) as ex:
            last = ex
    raise ValueError('no mip could be decoded: %s' % last)


# Material render with the 1.40 shader

def _param_values(pkg: Package, props: list, name: str) -> dict:
    out = {}
    for p in props:
        if p.name != name:
            continue
        for item in material.param_array(pkg, p):
            nm = next((pkg.fname(x.value, 0)[0] for x in item if x.name == 'ParameterName'), '')
            val = next((x.value for x in item if x.name == 'ParameterValue'), None)
            if not nm or val is None:
                continue
            if name == 'ScalarParameterValues':
                out[nm] = struct.unpack_from('<f', val)[0]
            elif name == 'VectorParameterValues':
                out[nm] = struct.unpack_from('<4f', val)
            else:
                out[nm] = struct.unpack_from('<i', val)[0]
    return out


def render_instance(env: Env, pkg: Package, idx: int, camo: str | None = None, tfc_dir: str | None = None,
                    size: int = 512, ambient: float = 0.3):
    """(RGB uint8 image, list of the textures used) of a 1.40 material instance drawn by its 1.40 base pass shader in
    texture space. Every sampled texture resolves as in the engine: the instance's parameter, else its permutation
    slot. `camo` is the texture path FoxWeapon sets as Camo; streamed mips of the package's own textures are read
    from `tfc_dir` (default: the package's folder)."""
    from . import shaderemu
    _, props, tail = pkg.split(pkg.exports[idx - 1])
    if not any(p.name == 'bHasStaticPermutationResource' and p.bool for p in props):
        raise ValueError('the instance has no static permutation; it draws with its parent')
    perm = material.parse_permutation(pkg, tail)
    m = env.cache.find(perm.key)
    if m is None:
        raise ValueError('its shader key is not in the 1.40 SM3 cache')
    tex = _param_values(pkg, props, 'TextureParameterValues')
    if camo:
        tex['Camo'] = pkg.import_path('Engine', 'Texture2D', camo)
    scalars = _param_values(pkg, props, 'ScalarParameterValues')
    scalars.update({'Use_SolidCamo': 0.0, 'Use_MetallicCamo': 0.0, 'Defocus': 0.0})
    cache_pkgs: dict = {}
    textures, used = {}, []
    for slot, pname in sorted(env.cache.texture_slots(m).items()):
        ref = tex.get(pname) if pname else None
        source = 'parameter' if ref else 'permutation slot'
        ref = ref or perm.textures[slot]
        img, srgb, tpath = _load_texture(env, pkg, ref, tfc_dir, cache_pkgs)
        textures[slot] = (img, srgb)
        used.append('slot %d %s <- %s (%s)' % (slot, pname or 'constant', tpath, source))
    rgb = shaderemu.render(env.cache, m, textures, _param_values(pkg, props, 'VectorParameterValues'), scalars, size,
                           ambient=(ambient, ambient, ambient, 1))
    return shaderemu.to_png(rgb), used


def _load_texture(env: Env, pkg: Package, ref: int, tfc_dir, cache_pkgs: dict):
    if ref > 0:
        p, idx, where = pkg, ref, tfc_dir or os.path.dirname(pkg.path)
    else:
        path = pkg.path_of(ref)
        hit = env.index.get('textures', {}).get(path)
        if not hit:
            raise ValueError('no 1.40 texture %s' % path)
        full = os.path.join(env.cfg['live140'], hit[1])
        if full not in cache_pkgs:
            cache_pkgs[full] = Package.load(full, bulk=False)
        p = cache_pkgs[full]
        idx = p.find(path, 'Texture2D')
        where = os.path.dirname(full)
    e = p.exports[idx - 1]
    t = texture.parse(p, e)
    srgb = next((x.bool for x in t.props if x.name == 'SRGB'), True)
    for k, m in enumerate(t.mips):
        if m.width > 1024:
            continue
        try:
            data, w, h, fmt = texture.mip_bytes(p, e, k, where)
            return texture.decode(data, w, h, fmt), srgb, p.path_of(idx)
        except (OSError, ValueError):
            continue
    raise ValueError('no mip of %s decodes (streamed mips need the .tfc in %s)' % (p.path_of(idx), where))
