"""What 1.40 knows about embedded (forced export) packages: the GUID of each package, its net object count, the NetIndex
and class of each object inside it, and every object path that 1.40 resolves at map load. Built once from the 1.40
install and cached as JSON."""
from __future__ import annotations

import glob
import gzip
import json
import os
import re
import struct

from .upk import Package

TAG_TYPES = ('Property',)


def tag_start(pkg: Package, data: bytes, limit: int = 64) -> int | None:
    """Offset of the first property tag: 4 after a NetIndex, 16 after a component template prefix, 26 after a state
    frame; else the first offset from which the tags parse up to the None terminator."""
    none = pkg._name_index.get('None')

    def parses(s):
        o = s
        try:
            for _ in range(4096):
                i, n = struct.unpack_from('<ii', data, o)
                if not 0 <= i < len(pkg.names) or n < 0:
                    return False
                if i == none:
                    return n == 0
                t, tn = struct.unpack_from('<ii', data, o + 8)
                if not 0 <= t < len(pkg.names) or tn or not pkg.names[t][0].endswith(TAG_TYPES):
                    return False
                size, _ = struct.unpack_from('<ii', data, o + 16)
                typ = pkg.names[t][0]
                o += 24
                if typ == 'BoolProperty':
                    o += 1
                    continue
                if typ in ('StructProperty', 'ByteProperty'):
                    o += 8
                if size < 0 or o + size > len(data):
                    return False
                o += size
        except struct.error:
            return False
        return False

    for s in (4, 16, 26, 0, 8, 12, 20):
        if s + 8 <= len(data) and parses(s):
            return s
    for s in range(0, min(limit, len(data) - 8)):
        if parses(s):
            return s
    return None


def net_index_offset(pkg: Package, e) -> int | None:
    """Offset of the NetIndex in an export: 0 for script objects (classes, functions, structs, properties), which
    have no property tags; else 4 before the first property tag."""
    cls = pkg.class_of(e)
    if cls in ('Class', 'Function', 'State', 'ScriptStruct', 'Struct', 'Enum', 'Const') or cls.endswith('Property'):
        return 0 if len(e.data) >= 4 else None
    s = tag_start(pkg, e.data)
    return s - 4 if s is not None and s >= 4 else None


def read_guidcache(path: str) -> dict:
    p = Package.load(path, bulk=False)
    e = next(x for x in p.exports if p.class_of(x) == 'GuidCache')
    d = e.data
    o = 4 + 8
    n, = struct.unpack_from('<i', d, o)
    o += 4
    out = {}
    for _ in range(n):
        name, o = p.fname(d, o)
        out[name.lower()] = d[o:o + 16].hex()
        o += 16
    return out


def ambiguous_packages(live: str, guids: dict) -> set:
    """Adds the DLC packages to `guids`. Returns the packages that have more than one GUID in the game: a client that
    loads such a package from a map refuses a server that has the other GUID."""
    out = set()
    for f in glob.glob(os.path.join(live, 'FoxGame', 'DLC', 'PCConsole', '*', 'GuidCache_*.upk')):
        for k, v in read_guidcache(f).items():
            if guids.setdefault(k, v) != v:
                out.add(k)
    return out - {'startup'}


def forced_root(pkg: Package, idx: int) -> int:
    """Index of the outermost export above `idx` when that export is a forced export package, else 0."""
    top = idx
    while pkg.exports[top - 1].outer > 0:
        top = pkg.exports[top - 1].outer
    e = pkg.exports[top - 1]
    return top if e.export_flags & 1 and pkg.class_of(e) == 'Package' else 0


def build(live: str, log=print, dlc: bool = True) -> dict:
    """`dlc` false leaves the DLC folder out."""
    fox = os.path.join(live, 'FoxGame')
    guids = read_guidcache(os.path.join(fox, 'CookedPCConsole', 'GuidCache.upk'))
    ambiguous = ambiguous_packages(live, guids)
    files = [f for f in glob.glob(os.path.join(fox, 'CookedPCConsole', '*.upk'))
             if not re.search(r'(RefShaderCache|GuidCache)', f)]
    files += [f for f in glob.glob(os.path.join(fox, 'DLC', 'PCConsole', '*', '*.upk')) if 'GuidCache' not in f]
    loaded = {os.path.normcase(f) for f in files if os.path.dirname(f).endswith('CookedPCConsole')}
    for ini in glob.glob(os.path.join(fox, 'DLC', 'PCConsole', '*', 'PCConsole-FoxEngine.ini')):
        for line in open(ini, encoding='latin-1'):
            m = re.match(r'\+?Package=(\S+)', line.strip())
            if m:
                loaded.add(os.path.normcase(os.path.join(os.path.dirname(ini), m.group(1) + '.upk')))
    counts, objects, records, resolves = {}, {}, {}, set()
    for f in sorted(files):
        p = Package.load(f, bulk=False)
        stem = os.path.basename(f)[:-4].lower()
        sf = stem.endswith('_sf')
        resident = os.path.normcase(f) in loaded
        for i, e in enumerate(p.exports, 1):
            path = p.path_of(i)
            top = forced_root(p, i)
            if top == i:
                counts.setdefault(e.name.lower(), e.net_objects[0] if e.net_objects else 0)
                # A second cooked variant of a package (Industrial_2) has its own GUID and object count.
                if e.name_num:
                    records.setdefault(p.obj_name(i).lower(), (e.package_guid[:16].hex(), e.net_objects[0] if e.net_objects else 0))
            if top and top != i:
                at = net_index_offset(p, e)
                if at is not None:
                    net, = struct.unpack_from('<i', e.data, at)
                    objects.setdefault(path.lower(), (net, p.class_of(e)))
            if resident:
                resolves.add(path.lower() if top or sf else stem + '.' + path.lower())
        if not sf:
            for i in range(1, len(p.imports) + 1):
                resolves.add(p.path_of(-i).lower())
        log('net140: %s' % os.path.basename(f))
    return {'ambiguous': sorted(ambiguous), 'guids': guids, 'counts': counts, 'objects': objects, 'records': records, 'resolves': sorted(resolves)}


class Net140:
    def __init__(self, live: str, cache: str, log=print):
        data = None
        if os.path.exists(cache):
            with gzip.open(cache, 'rt') as f:
                data = json.load(f)
        if data is None or 'ambiguous' not in data:
            data = build(live, log)
            with gzip.open(cache, 'wt') as f:
                json.dump(data, f)
        self.guids = {k: bytes.fromhex(v) for k, v in data['guids'].items()}
        self.counts = data['counts']
        self.objects = {k: tuple(v) for k, v in data['objects'].items()}
        self.records = {k: (bytes.fromhex(g), c) for k, (g, c) in data['records'].items()}
        self.resolves = set(data['resolves'])
        self.ambiguous = set(data['ambiguous'])
