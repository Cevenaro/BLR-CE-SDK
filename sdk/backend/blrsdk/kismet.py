"""Puts the Kismet of a finished game map into the level that the editor made from this map."""
from __future__ import annotations

import collections
import struct

from texport.net140 import tag_start
from texport.types import Types
from texport.upk import Export, Package, Prop, fstring
from texport.values import Unread, Values
from texport.versions import Version

from .assets import AssetError, Side, without_empty
from .leveltext import LEVEL, MATERIAL_IN_MAP, LevelText, level_parts

FLAGS = 0x0007000100000000          # the editor stores these object flags for each Kismet object
# A finished map has no positions, so a comment box has no nodes around it.
FRAMES = {'SequenceFrame', 'SequenceFrameWrapped'}
GROUPS = {'PrefabSequence', 'PrefabSequenceContainer'}      # these need the prefab, which a finished map does not have
SPACE = 60
VIEW = 'DefaultViewX', 'DefaultViewY', 'DefaultViewZoom'     # the view belongs to the old positions


def sequences(p: Package) -> tuple:
    """(export index of the level, offset of its list of sequences, references in the list)"""
    i = next((i for i, e in enumerate(p.exports, 1) if p.class_of(e) == 'Level'), 0)
    if not i:
        raise AssetError('%s has no level.' % p.path)
    d = p.exports[i - 1].data

    def skip(o: int, count: int) -> int:
        for _ in range(count):
            n, = struct.unpack_from('<i', d, o)
            o += 4 + (n if n >= 0 else -2 * n)
        return o
    _, o = p.props(d, tag_start(p, d))
    o += 8 + 4 * struct.unpack_from('<i', d, o + 4)[0]      # the owner and the actors
    o = skip(o, 4)                                          # the address of the map
    o = skip(o + 4, struct.unpack_from('<i', d, o)[0]) + 8  # its options, the port and a flag
    o += 8 + 4 * struct.unpack_from('<i', d, o + 4)[0]      # the model and its components
    n, = struct.unpack_from('<i', d, o)
    refs = struct.unpack_from('<%di' % n, d, o + 4)
    if any(not 0 < r <= len(p.exports) for r in refs):
        raise AssetError('%s: the list of Kismet sequences is not readable.' % p.path)
    return i, o, refs


class Kismet:
    def __init__(self, side: Side, file: str, types: Types | None = None):
        self.text = LevelText(side, file, self._asset, types)
        self.p, self.types, self.version = self.text.p, self.text.types, Version('editor')
        self.count, self.lost = {}, collections.Counter()
        self.items, todo = [], list(sequences(self.p)[2])
        while todo:
            i = todo.pop(0)
            cls = self.p.class_of(self.p.exports[i - 1])
            if cls in FRAMES:
                continue
            if not self.version.has_class(cls):
                self.lost['The editor has no Kismet class %s.' % cls] += 1
                continue
            self.items.append(i)
            todo += self.p.inside.get(i, ())
        self.values = {i: self.text._values(self.text._chain(self.p, i)[0]) for i in self.items}
        # A value of a prefab names an object of the prefab. The level has its own copy of this object.
        self.twins = {self.p.path_of(e.archetype): i for i in self.items for e in [self.p.exports[i - 1]] if e.archetype}
        self.found = {}

    def _class(self, i: int) -> str:
        cls = self.p.class_of(self.p.exports[i - 1])
        return 'Sequence' if cls in GROUPS else cls

    def _asset(self, p: Package, r: int) -> str:
        self.found[p.path_of(r)] = p, r
        return ''

    def _references(self, props) -> list:
        """The references in some properties, [(package, reference)]."""
        out = []
        for p, owner, q in props:
            try:
                Values(self.types, p, Package(), lambda r: out.append((p, r)) or 0, False).prop(owner, q)
            except (Unread, struct.error, IndexError):
                pass
        return out

    def _item(self, p: Package, r: int) -> int:
        if p is self.p and r in self.values:
            return r
        return self.twins.get(p.path_of(r), 0) if r else 0

    def assets(self) -> dict:
        """{path: (package, reference)} of the assets of the game that the Kismet uses."""
        self.found = {}
        for i in self.items:
            for p, r in self._references([x for entries in self.values[i].values() for x in entries]):
                if r and not self._item(p, r):
                    self.text.ref(p, r)
        return self.found

    # Positions

    def _layout(self) -> dict:
        """{object: (x, y)}. The events are on the left, each action is on the right of its cause, and the variables are below."""
        out, children = {}, collections.defaultdict(list)
        for i in self.items:
            children[self.p.exports[i - 1].outer].append(i)
        for nodes in children.values():
            out.update(self._place([i for i in nodes if self.types.is_a(self._class(i), 'SequenceObject')]))
        return out

    def _place(self, nodes: list) -> dict:
        def size(i):
            # MaxWidth is the width of the title of an event.
            got = {k: struct.unpack('<i', self.values[i][k, 0][-1][2].value)[0] for k in ('DrawWidth', 'MaxWidth', 'DrawHeight') if (k, 0) in self.values[i]}
            return max(70, got.get('DrawWidth', 130), got.get('MaxWidth', 0)), max(70, got.get('DrawHeight', 0))

        def linked(i, *names):
            found = [self._item(*x) for x in self._references([x for (n, _), e in self.values[i].items() if n in names for x in e[-1:]])]
            return [k for k in dict.fromkeys(found) if k in inside and k != i]
        inside = set(nodes)
        ops = [i for i in nodes if not self.types.is_a(self._class(i), 'SequenceVariable')]
        after = {i: [k for k in linked(i, 'OutputLinks') if k in ops] for i in ops}
        below, placed = {}, set()
        for i in ops:
            below[i] = [k for k in linked(i, 'VariableLinks', 'EventLinks') if k not in ops and k not in placed]
            placed.update(below[i])
        out, y, seen = {}, 0, set()
        targets = {k for v in after.values() for k in v}
        for start in [i for i in ops if i not in targets] + ops:
            if start in seen:
                continue
            seen.add(start)
            row, x, bottom = [start], 0, y
            while row:
                width, at, following = 0, y, []
                for i in row:
                    w, h = size(i)
                    out[i] = x, at
                    across, tall = x, 0
                    for k in below[i]:
                        vw, vh = size(k)
                        out[k] = across, at + h + SPACE
                        across, tall = across + vw + 20, max(tall, vh + SPACE)
                    width, at = max(width, w, across - x), at + h + tall + SPACE
                    for k in after[i]:
                        if k not in seen:
                            seen.add(k)
                            following.append(k)
                bottom, x, row = max(bottom, at), x + width + 2 * SPACE, following
            y = bottom
        x = 0
        for i in nodes:
            if i not in out:
                out[i] = x, y
                x += size(i)[0] + 20
        return out

    # Writing

    def add(self, file: str, assets: dict) -> int:
        """Adds the Kismet to a level that the editor saved. `assets`: {path in the game: [class package, class, path in the editor]}.
        The number of new objects."""
        d = Package.load(file)
        d.header = d.version, d.licensee, d.engine, d.cooker
        level, at, old = sequences(d)
        if len(old) > 1 or any(e.outer in old for e in d.exports):
            raise AssetError('%s has Kismet already.' % file)
        if not self.items:
            return 0
        where = {d.path_of(i): i for i in range(1, len(d.exports) + 1)}
        # The editor adds an empty main sequence when its Kismet window is open.
        new = dict(zip(self.items, [*old, *range(len(d.exports) + 1, len(d.exports) + 1 + len(self.items))]))
        world = next((i for path, i in where.items() if path.startswith(LEVEL + 'WorldInfo_') and path.count('.') == 2), 0)
        package = {}

        def ref(p: Package, r: int) -> int:
            if not r:
                return 0
            item, path = self._item(p, r), p.path_of(r)
            if item:
                return new[item]
            word, cls = p.class_package_of(r)
            if cls == 'Class':
                return d.import_path('Core', 'Class', path) if self.version.has_class(path.rpartition('.')[2]) else 0
            if path in assets:
                return d.import_path(*assets[path])
            if cls in FRAMES:
                return 0
            if cls in MATERIAL_IN_MAP and r > 0:
                parent = next((q for q in level_parts(p, r)[0] if q.name == 'Parent'), None)
                return ref(p, struct.unpack('<i', parent.value)[0]) if parent else 0
            hit = world if cls == 'WorldInfo' else where.get(path, 0)
            if not hit:
                self.lost['The Kismet uses %s %s, which the level does not have.' % (cls, path.replace(LEVEL, ''))] += 1
            return hit
        places = self._layout()
        self.count = collections.Counter(map(self._class, self.items))
        for i in self.items:
            e, cls = self.p.exports[i - 1], self._class(i)
            word = package[cls] = package.get(cls) or self.p.class_package_of(i)[0]
            props = []
            for (name, _), entries in self.values[i].items():
                if name in VIEW or not self.version.has_prop(cls, name):
                    continue
                for p, owner, q in entries:
                    try:
                        q = Values(self.types, p, d, lambda r: ref(p, r), False).prop(owner, q)
                    except (Unread, struct.error, IndexError) as ex:
                        self.lost['%s.%s is not readable: %s' % (cls, name, ex)] += 1
                        continue
                    if name == 'SequenceObjects':
                        q.value = without_empty(q.value)
                    props.append(q)
            numbers = list(zip(('ObjPosX', 'ObjPosY'), places.get(i, ()))) + [(k, SPACE) for k in VIEW[:2] if cls == 'Sequence']
            props += [Prop(k, 'IntProperty', 0, struct.pack('<i', v)) for k, v in numbers if v]
            if self.p.class_of(e) in GROUPS:
                props = [q for q in props if q.name != 'ObjName'] + [Prop('ObjName', 'StrProperty', 0, fstring(self.p.obj_name(i)))]
            native = level_parts(self.p, i)[1]
            data = struct.pack('<i', d.net_count) + d.write_props(props) + bytes(len(native))
            d.net_count += 1
            made = Export(d.import_path('Core', 'Class', word + '.' + cls), 0, new.get(e.outer, level), e.name, e.name_num,
                          d.import_path(word, cls, word + '.Default__' + cls), FLAGS, 0, [], bytes(16), 0, data)
            if new[i] <= len(d.exports):
                d.exports[new[i] - 1] = made
                continue
            d.exports.append(made)
            if d.depends:
                d.depends.append([])
        x, roots = d.exports[level - 1], [new[i] for i in sequences(self.p)[2] if i in new]
        x.data = bytes(x.data[:at]) + struct.pack('<%di' % (len(roots) + 1), len(roots), *roots) + bytes(
            x.data[at + 4 + 4 * len(old):])
        if x.bulk_rels or x.abs_rels:
            raise AssetError('%s: the level holds data with fixed positions.' % file)
        d.save(file)
        return len(self.items)
