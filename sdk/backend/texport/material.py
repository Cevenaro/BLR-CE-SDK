"""Static permutation resources of material instances: parse (841 and 893), the 1.40 donor index, and the rebuild
that points a 3.02 material instance at a shader map the 1.40 RefShaderCache holds."""
from __future__ import annotations

import gzip
import json
import os
import struct
import uuid
from dataclasses import dataclass, field

from .shadercache import Cache, ShaderMap, switch_values, value_key
from .upk import Export, Package, Prop

MATERIAL_CLASSES = ('Material', 'DecalMaterial')
INSTANCE_CLASSES = ('MaterialInstanceConstant', 'MaterialInstanceTimeVarying')
PARAM_EXPRESSIONS = ('MaterialExpressionTextureSampleParameter2D', 'MaterialExpressionTextureSampleParameterCube',
                     'MaterialExpressionTextureSampleParameterNormal', 'MaterialExpressionTextureSampleParameterMovie',
                     'MaterialExpressionTextureSampleParameterSubUV', 'MaterialExpressionTextureSampleParameterFlipbook')


@dataclass
class Permutation:
    max_dep: int
    material_id: bytes
    user_tex: int
    textures: list            # object references in the owning package
    flags: bytes              # five UBOOLs (scene colour, scene depth, dynamic parameter, lightmap UVs, vertex offset)
    using_transforms: int
    lookups: list             # (texcoord index, texture index, u scale, v scale)
    extra: bytes              # 4 bytes; 893 adds 12 more
    key: tuple                # (base, switches, masks, normals, terrain layers) as in shadercache
    quality: int | None = None


def parse_permutation(pkg: Package, tail: bytes) -> Permutation:
    o = 0
    quality = None
    if pkg.version >= 858:
        quality, = struct.unpack_from('<I', tail, 0)
        o = 4
    errors, deps = struct.unpack_from('<ii', tail, o)
    if errors or deps:
        raise ValueError('permutation has compile errors or texture dependencies')
    max_dep, = struct.unpack_from('<i', tail, o + 8)
    mid = tail[o + 12:o + 28]
    user_tex, ntex = struct.unpack_from('<ii', tail, o + 28)
    o += 36
    textures = list(struct.unpack_from('<%di' % ntex, tail, o))
    o += 4 * ntex
    flags = tail[o:o + 20]
    using, nlook = struct.unpack_from('<ii', tail, o + 20)
    o += 28
    lookups = [struct.unpack_from('<iiff', tail, o + 16 * i) for i in range(nlook)]
    o += 16 * nlook
    extra_len = 16 if pkg.version >= 858 else 4
    extra = tail[o:o + extra_len]
    o += extra_len
    key, o = read_param_set(pkg, tail, o)
    if o != len(tail):
        raise ValueError('permutation tail has %d bytes after the static parameters' % (len(tail) - o))
    return Permutation(max_dep, mid, user_tex, textures, flags, using, lookups, extra, key, quality)


def read_param_set(pkg: Package, d: bytes, q: int):
    base = d[q:q + 16].hex()
    q += 16
    out = [base]
    n, = struct.unpack_from('<i', d, q)
    q += 4
    sw = []
    for _ in range(n):
        nm, q = pkg.fname(d, q)
        v, ov = struct.unpack_from('<ii', d, q)
        sw.append((nm, v, ov, d[q + 8:q + 24].hex()))
        q += 24
    n, = struct.unpack_from('<i', d, q)
    q += 4
    mk = []
    for _ in range(n):
        nm, q = pkg.fname(d, q)
        mk.append((nm, struct.unpack_from('<5i', d, q), d[q + 20:q + 36].hex()))
        q += 36
    n, = struct.unpack_from('<i', d, q)
    q += 4
    no = []
    for _ in range(n):
        nm, q = pkg.fname(d, q)
        no.append((nm, d[q], struct.unpack_from('<i', d, q + 1)[0], d[q + 5:q + 21].hex()))
        q += 21
    n, = struct.unpack_from('<i', d, q)
    q += 4
    tl = []
    for _ in range(n):
        nm, q = pkg.fname(d, q)
        idx, ov = struct.unpack_from('<ii', d, q)
        tl.append((nm, idx, ov, d[q + 8:q + 24].hex()))
        q += 24
    return (base, tuple(sw), tuple(mk), tuple(no), tuple(tl)), q


def write_param_set(pkg: Package, key) -> bytes:
    base, sw, mk, no, tl = key
    out = bytearray(bytes.fromhex(base))
    out += struct.pack('<i', len(sw))
    for nm, v, ov, g in sw:
        out += pkg.name_ref(nm) + struct.pack('<ii', v, ov) + bytes.fromhex(g)
    out += struct.pack('<i', len(mk))
    for nm, vals, g in mk:
        out += pkg.name_ref(nm) + struct.pack('<5i', *vals) + bytes.fromhex(g)
    out += struct.pack('<i', len(no))
    for nm, comp, ov, g in no:
        out += pkg.name_ref(nm) + struct.pack('<Bi', comp, ov) + bytes.fromhex(g)
    out += struct.pack('<i', len(tl))
    for nm, idx, ov, g in tl:
        out += pkg.name_ref(nm) + struct.pack('<ii', idx, ov) + bytes.fromhex(g)
    return bytes(out)


def write_permutation_841(pkg: Package, perm: Permutation) -> bytes:
    out = bytearray(struct.pack('<iii', 0, 0, perm.max_dep))
    out += perm.material_id + struct.pack('<ii', perm.user_tex, len(perm.textures))
    out += struct.pack('<%di' % len(perm.textures), *perm.textures)
    out += perm.flags + struct.pack('<ii', perm.using_transforms, len(perm.lookups))
    for lk in perm.lookups:
        out += struct.pack('<iiff', *lk)
    out += perm.extra[:4]
    out += write_param_set(pkg, perm.key)
    return bytes(out)


def material_resource_id(pkg: Package, tail: bytes) -> str:
    o = 4 if pkg.version >= 858 else 0
    if struct.unpack_from('<ii', tail, o) != (0, 0):
        raise ValueError('material has compile errors or texture dependencies')
    return tail[o + 12:o + 28].hex()


def terrain_ids(pkg: Package, idx: int, e: Export, end: int) -> list[str]:
    """Ids of the cached terrain material resources of a Terrain export with the native data at `end`: heights, info
    data, alpha maps, weight maps, then the resources. A resource ends with a reference to the terrain itself."""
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
    ids = []
    while o < len(dat):
        for _ in range(i32()):
            if struct.unpack_from('<ii', dat, o) != (0, 0):
                raise ValueError('terrain material resource with compile errors')
            o += 12
            ids.append(dat[o:o + 16].hex())
            o += 20
            o += 4 + 4 * struct.unpack_from('<i', dat, o)[0]
            start = o
            while struct.unpack_from('<i', dat, o)[0] != idx:
                o += 4
                if o - start > 200:
                    raise ValueError('no terrain reference in a terrain material resource')
            o += 4 + 4 + 8
            o += 4 + 16 * struct.unpack_from('<i', dat, o)[0]
            o += 20
    return ids


def obj_ref(pkg: Package, props: list[Prop], name: str) -> int:
    for p in props:
        if p.name == name and len(p.value) >= 4:
            return struct.unpack_from('<i', p.value)[0]
    return 0


def param_array(pkg: Package, prop: Prop) -> list[list[Prop]]:
    n, = struct.unpack_from('<i', prop.value, 0)
    items, o = [], 4
    for _ in range(n):
        sub, o = pkg.props(prop.value, o)
        items.append(sub)
    return items


def texture_params(pkg: Package, props: list[Prop]) -> dict[str, int]:
    out = {}
    for p in props:
        if p.name == 'TextureParameterValues':
            for item in param_array(pkg, p):
                nm = next((pkg.fname(x.value, 0)[0] for x in item if x.name == 'ParameterName'), '')
                val = next((struct.unpack_from('<i', x.value)[0] for x in item if x.name == 'ParameterValue'), 0)
                if nm:
                    out[nm] = val
    return out


def root_parent(pkg: Package, idx: int) -> tuple[int, str]:
    """(reference, full path) of the plain Material at the top of a material instance's parent chain."""
    ref = idx
    for _ in range(16):
        if ref <= 0:
            break
        e = pkg.exports[ref - 1]
        if pkg.class_of(e) not in INSTANCE_CLASSES:
            break
        _, props, _ = pkg.split(e)
        ref = obj_ref(pkg, props, 'Parent')
    return ref, pkg.path_of(ref)


def instance_key(pkg: Package, e: Export) -> tuple | None:
    _, props, tail = pkg.split(e)
    if not any(p.name == 'bHasStaticPermutationResource' and p.bool for p in props) or not tail:
        return None
    return parse_permutation(pkg, tail).key


# Donor index

INDEX_NAME = 'donors140.json.gz'


def build_index(live_dir: str, cache: Cache, log=print) -> dict:
    """Scans every 1.40 package for plain materials (Id and default textures) and static-permutation instances."""
    roots = [os.path.join(live_dir, 'FoxGame', 'CookedPCConsole'), os.path.join(live_dir, 'FoxGame', 'DLC', 'PCConsole')]
    files = []
    for r in roots:
        for dirpath, _, names in os.walk(r):
            for f in names:
                if f.lower().endswith('.upk') and not f.startswith(('RefShaderCache', 'GlobalShaderCache', 'GuidCache',
                                                                     'LocalShaderCache')):
                    files.append(os.path.join(dirpath, f))
    parents, donors, textures = {}, {}, {}
    for i, path in enumerate(sorted(files)):
        rel = os.path.relpath(path, live_dir)
        try:
            pkg = Package.load(path, bulk=False)
        except Exception as ex:  # noqa: BLE001
            log('skip %s: %s' % (rel, ex))
            continue
        n_mat = n_inst = 0
        children: dict[int, list[int]] = {}
        for j, x in enumerate(pkg.exports, 1):
            children.setdefault(x.outer, []).append(j)
        for idx, e in enumerate(pkg.exports, 1):
            cls = pkg.class_of(e)
            if cls in ('Texture2D', 'TextureCube', 'TextureMovie'):
                textures.setdefault(pkg.path_of(idx), [cls, rel])
                continue
            if cls not in MATERIAL_CLASSES + INSTANCE_CLASSES:
                continue
            try:
                _, props, tail = pkg.split(e)
            except Exception:  # noqa: BLE001
                continue
            path_ = pkg.path_of(idx)
            if cls in MATERIAL_CLASSES:
                if path_ in parents:
                    continue
                try:
                    mid = material_resource_id(pkg, tail)
                except Exception:  # noqa: BLE001
                    continue
                defaults = {}
                for j in children.get(idx, []):
                    x = pkg.exports[j - 1]
                    if pkg.class_of(x) in PARAM_EXPRESSIONS:
                        try:
                            _, xp, _ = pkg.split(x)
                        except Exception:  # noqa: BLE001
                            continue
                        pn = next((pkg.fname(p.value, 0)[0] for p in xp if p.name == 'ParameterName'), None)
                        tex = obj_ref(pkg, xp, 'Texture')
                        if pn and tex:
                            defaults[pn] = list(pkg.class_package_of(tex)) + [pkg.path_of(tex)]
                parents[path_] = {'id': mid, 'class': cls, 'package': rel, 'defaults': defaults}
                n_mat += 1
                continue
            if not any(p.name == 'bHasStaticPermutationResource' and p.bool for p in props) or not tail:
                continue
            try:
                perm = parse_permutation(pkg, tail)
            except Exception:  # noqa: BLE001
                continue
            vk = json.dumps(value_key(perm.key))
            if vk in donors:
                continue
            donors[vk] = {
                'path': path_, 'package': rel, 'parent': root_parent(pkg, idx)[1],
                'max_dep': perm.max_dep, 'material_id': perm.material_id.hex(), 'user_tex': perm.user_tex,
                'textures': [list(pkg.class_package_of(t)) + [pkg.path_of(t)] if t else None for t in perm.textures],
                'flags': perm.flags.hex(), 'using_transforms': perm.using_transforms,
                'lookups': [list(x) for x in perm.lookups], 'extra': perm.extra.hex(),
                'key': perm.key, 'in_cache': cache.find(perm.key) is not None,
                'ref_guids': next((p.value.hex() for p in props if p.name == 'ReferencedTextureGuids'), None),
                'parent_lighting': next((p.value.hex() for p in props if p.name == 'ParentLightingGuid'), None),
            }
            n_inst += 1
        log('[%d/%d] %s: %d materials, %d new instance keys' % (i + 1, len(files), rel, n_mat, n_inst))
    return {'parents': parents, 'donors': donors, 'textures': textures}


def save_index(index: dict, path: str):
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(index, f)


def load_index(path: str) -> dict:
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        idx = json.load(f)
    for d in idx['donors'].values():
        d['key'] = _tuplify(d['key'])
    return idx


def _tuplify(x):
    if isinstance(x, list):
        return tuple(_tuplify(v) for v in x)
    return x


# Rebuild

@dataclass
class Plan:
    """What a 3.02 material instance becomes in 1.40."""
    path: str
    parent: str
    status: str                       # exact, nearest, parent-only, no-parent
    source_switches: dict = field(default_factory=dict)
    target: ShaderMap | None = None
    donor: dict | None = None
    differs: list = field(default_factory=list)
    samples: dict = field(default_factory=dict)   # texture slot -> parameter name (None: constant)
    note: str = ''
    missing_in: list = field(default_factory=list)


def plan_instance(source_key, parent_path: str, index: dict, cache: Cache, path: str = '', others=()) -> Plan:
    """Rebases the source key onto the 1.40 parent and picks the 1.40 shader map and donor to use.

    `cache` is the SM3 (DX9) cache; `others` are further caches the key must also be in (the SM5 cache that DX11
    uses holds a subset of the SM3 keys)."""
    plan = _plan(source_key, parent_path, index, cache, path, others)
    key = plan.target.key if plan.target is not None else None
    if key is None and plan.status == 'parent-only' and parent_path in index['parents']:
        key = (index['parents'][parent_path]['id'], (), (), (), ())
    missing = [c.label for c in others if key is not None and c.find(key) is None]
    if missing:
        plan.note = (plan.note + '; ' if plan.note else '') + 'shader NOT in the %s cache' % ', '.join(missing)
        plan.missing_in = missing
    return plan


def _plan(source_key, parent_path: str, index: dict, cache: Cache, path: str, others) -> Plan:
    parent = index['parents'].get(parent_path)
    sw = {s[0]: s[1] for s in source_key[1]} if source_key else {}
    if parent is None:
        return Plan(path, parent_path, 'no-parent', sw, note='the parent material is not in the 1.40 packages')
    base = parent['id']
    if source_key is None:
        # Without a static permutation an instance draws with its parent's own shader map.
        m = cache.find((base, (), (), (), ()))
        plan = Plan(path, parent_path, 'parent-only', {}, None, None, [], cache.texture_slots(m) if m else {})
        plan.note = 'no static permutation: draws with the parent material' + ('' if m else ', whose shader map is NOT in the 1.40 cache')
        return plan
    best = None
    for m in cache.by_base.get(base, []):
        have = switch_values(m.key)
        if source_key and (len(m.key[2]) != len(source_key[2]) or len(m.key[3]) != len(source_key[3])):
            continue
        missing = [n for n in sw if n not in have]
        differs = sorted(n for n in have if n in sw and have[n] != sw[n]) + missing
        extra_on = sorted(n for n in have if n not in sw and have[n])
        absent = sum(1 for c in others if c.find(m.key) is None)
        score = (len(differs) + len(extra_on), absent, 0 if json.dumps(value_key(m.key)) in index['donors'] else 1)
        if best is None or score < best[0]:
            best = (score, m, differs + extra_on)
    if best is None:
        return Plan(path, parent_path, 'parent-only', sw, note='the 1.40 cache has no permutation of this parent')
    _, m, differs = best
    if not any(m.key[1:]):
        plan = Plan(path, parent_path, 'parent-only', sw, None, None, differs, cache.texture_slots(m))
        plan.note = ('no 1.40 permutation keeps %s; draws with the parent material' % ', '.join(differs)) if differs \
            else 'the switches match the parent defaults; draws with the parent material'
        return plan
    donor = index['donors'].get(json.dumps(value_key(m.key)))
    plan = Plan(path, parent_path, 'exact' if not differs else 'nearest', sw, m, donor, differs, cache.texture_slots(m))
    if donor is None:
        plan.note = 'no 1.40 instance uses this key; the texture list is built from the parent defaults'
    return plan


def rebuild_instance(pkg: Package, idx: int, plan: Plan, index: dict, cache: Cache, schema=None, parent_ref: int = 0) -> str:
    """Rewrites export `idx` of a package that is being written as 841 so that it uses `plan`. Returns a summary.
    `parent_ref` is the package's own copy of the parent material, else the parent is an import."""
    e = pkg.exports[idx - 1]
    prefix, props, _tail = pkg.split(e)
    parent = index['parents'].get(plan.parent)
    keep = []
    for p in props:
        if p.name in ('bHasStaticPermutationResource', 'Parent'):
            continue
        if p.name == 'TextureParameterValues':
            p = _drop_params(pkg, p, ('MobileBaseTexture', 'MobileNormalTexture', 'MobileEmissiveTexture',
                                      'MobileMaskTexture', 'MobileDetailTexture', 'MobileEnvironmentTexture'))
        if schema is not None and not schema.has_prop('MaterialInstanceConstant', p.name):
            continue
        keep.append(p)
    if parent is not None:
        cls_pkg = 'Engine'
        pref = parent_ref or pkg.import_path(cls_pkg, parent['class'], plan.parent)
        keep.insert(0, Prop('Parent', 'ObjectProperty', 0, struct.pack('<i', pref)))
    if plan.status in ('no-parent', 'parent-only') or plan.target is None:
        e.data = prefix + pkg.write_props(keep)
        return '%s: %s, no static permutation' % (plan.path, plan.status)
    renamed = ''
    if plan.status == 'exact':
        names_set = set(texture_params(pkg, keep))
        defaults = parent['defaults'] if parent else {}
        shared = {n for n, t in defaults.items() if t[2] in generic_textures(index)}
        renames = param_renames(names_set, names_set, plan.samples, set(defaults), shared)
        if renames:
            keep = [_rename_params(pkg, p, renames) if p.name == 'TextureParameterValues' else p for p in keep]
            renamed = '; renamed ' + ', '.join('%s to %s' % kv for kv in renames.items())
    own = [t for t in texture_params(pkg, keep).values() if t]
    perm = _permutation_for(pkg, plan, parent, own, cache)
    keep.append(Prop('bHasStaticPermutationResource', 'BoolProperty', 0, b'', '', True))
    names = {p.name for p in keep}
    if plan.donor:
        for nm, field_ in (('ReferencedTextureGuids', 'ref_guids'), ('ParentLightingGuid', 'parent_lighting')):
            if nm not in names and plan.donor.get(field_):
                typ, sub = ('ArrayProperty', '') if nm == 'ReferencedTextureGuids' else ('StructProperty', 'Guid')
                keep.append(Prop(nm, typ, 0, bytes.fromhex(plan.donor[field_]), sub))
    if 'LightingGuid' not in names:
        keep.append(Prop('LightingGuid', 'StructProperty', 0, uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.' + plan.path).bytes, 'Guid'))
    e.data = prefix + pkg.write_props(keep) + write_permutation_841(pkg, perm)
    sw = ' '.join('%s=%d' % (s[0], s[1]) for s in plan.target.key[1] if s[1])
    donor = ', donor %s' % plan.donor['path'] if plan.donor else ''
    return '%s: %s key [%s]%s%s%s' % (plan.path, plan.status, sw,
                                      (' differs in ' + ', '.join(plan.differs)) if plan.differs else '', donor, renamed)


def param_renames(own: set, chain: set, samples: dict, parent_params: set, generic: set = frozenset()) -> dict:
    """{old: new} when exactly one set texture parameter is unknown to the 1.40 parent and exactly one sampled
    parameter is unset and has no shared default: the parent renamed it between the versions (MT_MF_Fingers: FingerTX
    in 3.02, Texture in 1.40). `generic` holds the parameters whose 1.40 default is a shared texture."""
    set_unsampled = {n for n in own if n not in samples.values() and not n.startswith('Mobile') and n not in parent_params}
    sampled_unset = {n for n in samples.values() if n and n not in chain and n not in generic}
    if len(set_unsampled) == 1 and len(sampled_unset) == 1:
        return {set_unsampled.pop(): sampled_unset.pop()}
    return {}


_GENERIC: dict = {}


def generic_textures(index: dict) -> set:
    """Default textures that several 1.40 parents share or that live in the shared parent packages."""
    key = id(index)
    if key not in _GENERIC:
        count: dict = {}
        for p in index['parents'].values():
            for t in set(x[2] for x in p['defaults'].values()):
                count[t] = count.get(t, 0) + 1
        _GENERIC[key] = {t for t, n in count.items() if n >= 2 or t.split('.')[0] in
                         ('MT_Parents', 'FXTX', 'EngineMaterials', 'EngineResources')}
    return _GENERIC[key]


def _rename_params(pkg: Package, prop: Prop, renames: dict) -> Prop:
    items = []
    for item in param_array(pkg, prop):
        out = []
        for x in item:
            if x.name == 'ParameterName':
                nm = pkg.fname(x.value, 0)[0]
                if nm in renames:
                    x = Prop(x.name, x.type, x.index, struct.pack('<ii', pkg.name(renames[nm]), 0), x.sub)
            out.append(x)
        items.append(pkg.write_props(out))
    return Prop(prop.name, prop.type, prop.index, struct.pack('<i', len(items)) + b''.join(items), prop.sub)


def _drop_params(pkg: Package, prop: Prop, names) -> Prop:
    kept = []
    for item in param_array(pkg, prop):
        nm = next((pkg.fname(x.value, 0)[0] for x in item if x.name == 'ParameterName'), '')
        if nm not in names:
            kept.append(pkg.write_props(item))
    return Prop(prop.name, prop.type, prop.index, struct.pack('<i', len(kept)) + b''.join(kept), prop.sub)


def _permutation_for(pkg: Package, plan: Plan, parent: dict, own: list[int], cache: Cache) -> Permutation:
    slots = plan.samples
    top = max(slots) + 1 if slots else 0
    textures = []
    if plan.donor:
        for t in plan.donor['textures'][:top]:
            textures.append(pkg.import_path(t[0], t[1], t[2]) if t else 0)
        d = plan.donor
        perm = Permutation(d['max_dep'], bytes.fromhex(d['material_id']), d['user_tex'], textures,
                           bytes.fromhex(d['flags']), d['using_transforms'], [tuple(x) for x in d['lookups']],
                           bytes.fromhex(d['extra']), plan.target.key)
    else:
        for i in range(top):
            pn = slots.get(i)
            t = parent['defaults'].get(pn) if pn else None
            textures.append(pkg.import_path(t[0], t[1], t[2]) if t else 0)
        lookups = [(0, i, 1.0, 1.0) for i in range(top) if slots.get(i)]
        perm = Permutation(1, uuid.uuid5(uuid.NAMESPACE_DNS, 'texport.id.' + plan.path).bytes, 1, textures,
                           b'\0' * 20, 0, lookups, b'\0' * 4, plan.target.key)
    for t in own:
        if t not in perm.textures:
            perm.textures.append(t)
    if any(t == 0 for t in perm.textures[:top]):
        plan.note = (plan.note + '; ' if plan.note else '') + 'a sampled texture slot has no 1.40 texture'
    return perm
