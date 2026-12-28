"""Copies assets of a game, with everything that they use, into a new package for the other game or for the editor.
Materials keep their Id, so a game finds its own shaders again. The new package brings the shaders that the target lacks."""
from __future__ import annotations

import collections
import json
import os
import struct
import uuid

from texport import native, objport, port, texture
from texport.net140 import Net140, forced_root, tag_start
from texport.objport import CACHE_FLAGS, EDITOR_ONLY, GraphPort
from texport.port import OBJ_FLAGS, PKG_OBJ_FLAGS, ROOT_PKG_FLAGS, SF_FLAGS, guid_cache
from texport.material import read_param_set
from texport.shadercache import value_key
from texport.sound import Sounds
from texport.curves import EffectValues
from texport.types import Types
from texport.upk import EDITOR, V140, V302, Export, Package, Prop
from texport.values import Unread, Values
from texport.versions import Version

from . import graph
from .build import BuildError, check
from .bundle import safe_name, sha256_file
from .objects import MAP_ONLY, SCRIPT, full_path, outermost, stem_of
from .settings import COOKED

# A sound plays from a sound bank file. The object alone works only when the target has the same bank.
SOUNDS = {'AkEvent', 'AkBank'}
LOOKS = {'StaticMesh', 'SkeletalMesh', 'AnimSet', 'ParticleSystem', 'PhysicsAsset', 'MorphTargetSet', 'Font'}.union(
    native.MATERIALS, native.INSTANCES, native.TEXTURES)
ENGINE_CONTENT = {'enginematerials', 'engineresources', 'enginemeshes', 'enginedebugmaterials', 'enginefonts', 'enginesounds',
                  'enginevolumetrics', 'enginebuildings', 'nodebuddies', 'editormaterials', 'editormeshes', 'editorresources'}
STANDALONE = 0x0008000000000000
CACHE_BYTES = 700 << 20
OTHER_REF = 0x60000000      # higher than every reference in a package
EDITOR_FLAGS, FLAGS_302 = 0x20000001, 0x22880009
HEADERS = {'1.40': V140, '3.02': V302, 'editor': EDITOR}
STARTUP_302 = ('core', 'engine', 'gameframework', 'akaudio', 'gfxui', 'ipdrv', 'foxgame', 'startup')
CONTENT = os.path.join('FoxGame', 'Content', 'Imported')


class AssetError(BuildError):
    pass


class BrokenObject(AssetError):
    """The copy of an object stopped in the middle. The new package holds an empty object."""


class Side:
    """A game or the editor, as the source or as the target of a copy."""

    def __init__(self, name: str, folder: str, index, net: str = ''):
        self.name, self.folder, self.index = name, folder, index
        self.cooked = os.path.join(folder, COOKED)
        self.net = Net140('', net) if net else None
        self.packages = collections.OrderedDict()
        self.damaged = {r['file'] for r in index.packages() if r['problem']}

    def tfc_dirs(self) -> list:
        dlc = os.path.join(self.folder, 'FoxGame', 'DLC', 'PCConsole')
        return [self.cooked] + (sorted(os.path.join(dlc, d) for d in os.listdir(dlc)) if os.path.isdir(dlc) else [])

    def package(self, file: str) -> Package:
        key = os.path.normcase(file)
        if key in self.packages:
            self.packages.move_to_end(key)
            return self.packages[key]
        p = self.packages[key] = Package.load(os.path.join(self.folder, file), bulk=False)
        p.file, p.inside = file, collections.defaultdict(list)
        for i, e in enumerate(p.exports, 1):
            if e.outer > 0:
                p.inside[e.outer].append(i)
        p.weight = os.path.getsize(os.path.join(self.folder, file))
        while len(self.packages) > 4 and sum(q.weight for q in self.packages.values()) > CACHE_BYTES:
            self.packages.popitem(last=False)
        return p

    def full_path(self, p: Package, i: int) -> str:
        return full_path(p, i, p.file)

    def copies(self, path: str, cls: str, file: str) -> list:
        """[(file, export index)] of the copies of an object in up to 6 other packages."""
        return [r for r in self.index.at(path, cls) if r[0] != file][:6]

    def locate(self, path: str, cls: str) -> tuple | None:
        """(file, export index) of an object by its full path. The package of that name first, then a copy inside
        another package, then one inside a map."""
        head, _, rest = path.partition('.')
        rows = self.index.at(path, cls)
        if self.name == 'editor':
            # No other package can use an object inside a map.
            rows = [r for r in rows if not r[0].lower().endswith('.fmap')]
        own = [r for r in rows + (self.index.at(rest, cls) if rest else []) if stem_of(r[0]).lower() == head.lower()
               and not (self.name == 'editor' and r[0].lower().endswith('.fmap'))]
        for f, i in own:
            if f not in self.damaged:
                return f, i
        for f, i in sorted(rows, key=lambda r: (not r[0].lower().endswith('.upk'), r[0].lower())):
            if self.name != 'editor' and forced_root(self.package(f), i):
                return f, i
        return None

    def always_loaded(self, path: str, cls: str) -> bool:
        """The target can use the object with a plain reference."""
        if self.name == 'editor':
            return self.locate(path, cls) is not None
        if self.name == '1.40':
            return path.lower() in self.net.resolves
        return any(stem_of(f).lower() in STARTUP_302 for f, _ in self.index.at(path, cls)) or any(
            stem_of(f).lower() == path.split('.')[0].lower() for f, _ in self.index.at(path.partition('.')[2], cls)
            if stem_of(f).lower() in STARTUP_302)


def placed_materials(p: Package) -> dict:
    """{static mesh: Counter of the material lists that its placed copies in the package have}"""
    if not hasattr(p, 'placed'):
        p.placed = collections.defaultdict(collections.Counter)
        for i, e in enumerate(p.exports, 1):
            if not p.class_of(e).endswith('StaticMeshComponent') or e.name.startswith('Default__'):
                continue
            props = {q.name: q.value for q in parts(p, i)[0] if q.name in ('StaticMesh', 'Materials')}
            if len(props) == 2:
                mesh, = struct.unpack('<i', props['StaticMesh'])
                n, = struct.unpack_from('<i', props['Materials'])
                p.placed[mesh][struct.unpack_from('<%di' % n, props['Materials'], 4)] += 1
    return p.placed


def parts(p: Package, i: int) -> tuple:
    """(properties, native data) of an object."""
    data = p.exports[i - 1].data
    start = tag_start(p, data)
    if start is None:
        raise AssetError('%s: the properties are not readable.' % p.path_of(i))
    props, end = p.props(data, start)
    return props, bytes(data[end:])


def ident(p: Package, i: int) -> str:
    """The Id of a material. For an instance the Id of the material that its own shaders belong to, '' without own shaders."""
    cls, tail = p.class_of(p.exports[i - 1]), parts(p, i)[1]
    if cls in native.INSTANCES and tail:
        try:
            return read_param_set(p, tail, native.resource(p, tail, True, lambda r: 0, 0)[1])[0][0]
        except native.NativeError:
            return ''
    if cls in native.MATERIALS and tail:
        o = 0 if p.version <= native.OLD else 4
        _, deps = struct.unpack_from('<ii', tail, o)
        # The editor keeps a list of texture dependencies in front of the Id.
        return tail[o + 12 + 8 * deps:o + 28 + 8 * deps].hex()
    return ''


def holds(side: Side, path: str, cls: str, mid: str) -> bool:
    """The side has the material in the version with this Id. The game files hold some materials in two versions."""
    at = side.locate(path, cls) if mid else None
    return bool(at) and ident(side.package(at[0]), at[1]) == mid


class _Compared(Values):
    """Values without the parts that only one side stores."""

    def prop(self, owner: str, q: Prop) -> Prop:
        return Prop(q.name, q.type, q.index) if q.name in Same.IGNORED else super().prop(owner, q)


class Same:
    """Tells whether two sides have the same version of an object, with everything that it uses."""

    # Only one side stores these, or the value depends on the cook.
    IGNORED = {'PreviewMesh', 'EditorComments', 'SourceFilePath', 'SourceFileTimestamp', 'LightingGuid', 'TextureFileCacheName',
               'FirstResourceMemMip', 'LODBias', 'CompressionScheme', 'NeverStream', 'MipTailBaseIdx', 'ParentLightingGuid',
               'ReferencedTextureGuids', 'LODValidity', 'Comment', 'PeakActiveParticles',
               'PreCachedPhysDataVersion', 'PreCachedPhysScale'} | set(EDITOR_ONLY)
    NOTHING = 0x7FFFFFF1

    def __init__(self, a: Side, b: Side, types: Types):
        self.a, self.b, self.types = a, b, types
        self.words, self.known = Package(), {}

    def path(self, path: str, cls: str) -> bool:
        """True also when one side has no file with the object: the engine makes some objects itself."""
        if path not in self.known:
            self.known[path] = True         # an object can use itself through others
            x, y = self.a.locate(path, cls), self.b.locate(path, cls)
            self.known[path] = not (x and y) or self.objects(self.a.package(x[0]), x[1], self.b.package(y[0]), y[1])
        return self.known[path]

    def objects(self, p: Package, i: int, q: Package, j: int) -> bool:
        cls = p.class_of(p.exports[i - 1])
        if cls in native.MATERIALS:
            return ident(p, i) == ident(q, j)
        if cls in native.TEXTURES:
            return self.pixels(p, i, q, j)
        x, used = self._values(self.a, p, i)
        y, _ = self._values(self.b, q, j)
        if not all(self.equal(x[k], y[k]) for k in set(x) & set(y)):
            return False
        if cls in ('StaticMesh', 'SkeletalMesh') and parts(p, i)[1][:28] != parts(q, j)[1][:28]:
            return False
        inner = {q.exports[n - 1].name + str(q.exports[n - 1].name_num): n for n in q.inside.get(j, ())}
        for n in p.inside.get(i, ()):
            m = inner.get(p.exports[n - 1].name + str(p.exports[n - 1].name_num))
            if m and not self.objects(p, n, q, m):
                return False
        return all(self.path(path, c) or holds(self.b, path, c, mid) for path, c, mid in used)

    def equal(self, x: tuple, y: tuple) -> bool:
        """The cook of a game also removes references that a material or an effect does not use."""
        (a, x), (b, y) = x, y
        if a != b or len(x) != len(y):
            return False
        at = 0
        for part in x.split(struct.pack('<I', self.NOTHING)):
            if y[at:at + len(part)] != part:
                return False
            at += len(part) + 4
        return True

    def _values(self, side: Side, p: Package, i: int) -> tuple:
        """({property: value with the same names and paths on both sides}, [(path, class, material Id)] of the used assets)"""
        used, own = [], ident(p, i)

        def ref(r):
            if not r:
                return self.NOTHING
            path, cls = p.path_of(r) if r < 0 else side.full_path(p, r), p.class_package_of(r)[1]
            # The cook of a game removes the curves of an effect and renames inner objects.
            if cls.startswith('Distribution'):
                return 0
            if r > 0 and outermost(p, r) == outermost(p, i):
                return self.words.name(cls)
            if cls in ('Texture2D', 'TextureFlipBook', 'TextureCube') + native.MATERIALS + native.INSTANCES:
                used.append((path, cls, (own or (ident(p, r) if r > 0 else '')) if cls in native.MATERIALS else ''))
            return self.words.name(path.lower())
        values = _Compared(self.types, p, self.words, ref)
        cls, out = p.class_of(p.exports[i - 1]), {}
        props, tail = parts(p, i)
        for r in native.references(p, cls, props, tail):
            ref(r)
        for q in self._parameters(p, props):
            if q.name not in self.IGNORED:
                try:
                    v = values.prop(cls, q)
                    out[q.name, q.index] = v.bool, v.value
                except (Unread, struct.error):
                    pass
        return out, used

    @staticmethod
    def _parameters(p: Package, props: list):
        """Each value of a material instance alone. The cook of 1.40 removes the values that the material does not use."""
        for q in props:
            if q.type != 'ArrayProperty' or not q.name.endswith('ParameterValues'):
                yield q
                continue
            n, = struct.unpack_from('<i', q.value)
            at = 4
            for _ in range(n):
                item, end = p.props(q.value, at)
                name = next((p.fname(x.value, 0) for x in item if x.name == 'ParameterName'), None)
                yield Prop(q.name, q.type, name, struct.pack('<i', 1) + q.value[at:end])
                at = end

    @classmethod
    def pixels(cls, p: Package, i: int, q: Package, j: int) -> bool:
        a, b = cls._pixels(p, i), cls._pixels(q, j)
        return a[:3] == b[:3] and all(a[3][k] == b[3][k] for k in set(a[3]) & set(b[3]))

    @staticmethod
    def _pixels(p: Package, i: int) -> tuple:
        """Format, size and the small mips, which every package holds without compression."""
        t = texture.parse(p, p.exports[i - 1])
        small = {(m.width, m.height): bytes(m.payload) for m in t.mips if m.payload is not None and m.flags == 0 and max(m.width, m.height) <= 32}
        return texture.name_value(p, t.prop('Format')), t.mips[0].width if t.mips else 0, t.mips[0].height if t.mips else 0, small


class AssetPort(GraphPort):
    """Copies objects of `source` into one new package for `target`."""

    def __init__(self, source: Side, target: Side, root: str, other: Side | None = None, log=print, job=None):
        """`other`: the second game, for shaders that the source game lacks. `job`: the import that keeps the objects of
        each game package in an editor package of their own."""
        live = next((s.folder for s in (source, target, other) if s and s.name == '1.40'), '')
        game302 = next((s.cooked for s in (source, target, other) if s and s.name == '3.02'), '')
        editor = target.folder if target.name == 'editor' else ''
        env = port.Env(dict(port.DEFAULTS, live140=live, game302=game302, cooked302=source.cooked, target=target.name,
                            editor=editor), log)
        d = Package()
        d.folder, d.package_source, d.net_count = 'None', 0x85A70CCF, 0
        d.header, d.version = HEADERS[target.name], HEADERS[target.name][0]
        d.flags = {'1.40': SF_FLAGS, '3.02': FLAGS_302, 'editor': EDITOR_FLAGS}[target.name]
        d.guid = uuid.uuid4().bytes
        super().__init__(env, root, root, log, d)
        self.src, self.to, self.job = source, target, job
        self.new = target.name != '1.40'        # the target has the 893 layout
        self.rooted = target.name == '1.40'     # the package holds a logical package of the same name
        self.types, self.version = Types(), Version(target.name)
        self.main, self.queue, self.ignored = '', [], collections.Counter()
        self.counts, self.kept, self.lost = collections.Counter(), {}, {}
        self.resources = []                     # (export, start of the native data, shader map key) of every material
        self.placed = {}                        # {full path: class} of every copied top object
        self.base = ''                          # the Id of the parent that the instance in work was built with
        self.columns = collections.Counter()    # {(package, material, is a texture): nodes so far}
        self.layers = {}                        # {landscape layer: its texture node}
        self.dirs, self.inner = source.tfc_dirs(), 100000
        self.same = job.same if job else Same(source, target, self.types)
        self.sounds = None if job else Sounds(target.name, os.path.join(live, COOKED) if live else '', game302, root, log)
        if target.name == 'editor':
            self.tfc = None
            self.cache_flags = OBJ_FLAGS        # the editor saves only the objects that it has to keep

    # Placement

    def group(self, path: str) -> int:
        if self.rooted:
            return super().group(path)
        if not path:
            return 0
        if path not in self.groups:
            d = self.dst
            outer, name = self.group(path.rpartition('.')[0]), path.rpartition('.')[2]
            e = Export(d.import_path('Core', 'Class', 'Core.Package'), 0, outer, '', 0, 0, PKG_OBJ_FLAGS, 0, [], b'\0' * 16, 0,
                       struct.pack('<i', self.next_net()) + d.name_ref('None'))
            self._name(e, name)
            d.exports.append(e)
            self.groups[path] = len(d.exports)
        return self.groups[path]

    def _name(self, e: Export, name: str):
        ref = self.dst.name_ref(name)
        i, e.name_num = struct.unpack('<ii', ref)
        e.name = self.dst.names[i][0]

    def place(self, full: str) -> str:
        """The path in the new package. The objects of the first package keep their short path."""
        head, _, rest = full.partition('.')
        return rest if head.lower() == self.main.lower() and rest else full

    # Copying

    def add(self, file: str, index: int):
        """Copies one object and everything that it uses."""
        p = self.src.package(file)
        self.main = self.main or self.src.full_path(p, index).split('.')[0]
        cls = p.class_of(p.exports[index - 1])
        why = self._blocked(cls)
        if why:
            raise AssetError('%s: %s' % (p.path_of(index), why))
        i = self._copy(p, index)
        self.tops.append(i)
        self.fill()
        return i

    def fill(self):
        self._fill_queue()
        for i, node in self.layers.items():     # the nodes of a material can come before the material
            e = self.dst.exports[i - 1]
            start = tag_start(self.dst, e.data)
            props, end = self.dst.props(e.data, start)
            props = [q for q in props if q.name != 'Layer'] + [graph.wire(self.dst, 'Layer', 'ExpressionInput', node, 'RGB')]
            e.data = e.data[:start] + self.dst.write_props(props) + e.data[end:]
        self.layers.clear()

    def _fill_queue(self):
        while self.queue:
            p, j, new, full = self.queue.pop()
            try:
                self._fill_object(p, j, new, full)
            except (ValueError, struct.error) as ex:
                raise BrokenObject('%s: %s' % (self.src.full_path(p, j), ex))

    def _blocked(self, cls: str) -> str:
        if cls in SCRIPT:
            return 'The SDK does not copy script objects (%s).' % cls
        if cls in MAP_ONLY:
            return 'A %s works only inside its map.' % cls
        if not self.version.has_class(cls):
            return '%s has no class %s.' % (self._target_name(), cls)
        return ''

    def _target_name(self) -> str:
        return 'The editor' if self.to.name == 'editor' else self.to.name

    def _copy(self, p: Package, index: int, loose: bool = False) -> int:
        """Reserves the exports for an object with the objects around and inside it. `add` fills them later."""
        top = outermost(p, index)
        full = self.src.full_path(p, top)
        # Many files of a game hold a copy of the same object.
        if full not in self.placed:
            unit, todo = [], [top]
            while todo:
                j = todo.pop()
                unit.append(j)
                todo += reversed(p.inside.get(j, ()))
            path = self.place(full)
            outer = self.group(path.rpartition('.')[0])
            new = {}
            for j in unit:
                x = p.exports[j - 1]
                cls = p.class_of(x)
                if j != top and (not self.version.has_class(cls) or x.outer not in new):
                    self.lose(p, j, cls, self._blocked(cls) or 'The object around it is missing.')
                    continue
                at = outer if j == top else new[x.outer]
                flags = x.object_flags
                if j == top:
                    flags |= OBJ_FLAGS      # a map keeps some of its assets private
                elif self.to.name == 'editor':
                    flags &= ~STANDALONE
                e = Export(0, 0, at, self.dst.names[self.dst.name(x.name)][0], x.name_num, 0, flags, 1 if self.rooted else 0, [],
                           b'\0' * 16, 0, b'')
                self.dst.exports.append(e)
                new[j] = self.done[self.src.full_path(p, j).lower()] = len(self.dst.exports)
            self.placed[full] = p.class_of(p.exports[top - 1])
            made = list(new)
            new['loose'] = loose
            for j in made:
                self.queue.append((p, j, new, full))
        return self.done.get(self.src.full_path(p, index).lower(), 0)

    def lose(self, p: Package, i: int, cls: str, why: str):
        self.lost.setdefault((cls, p.path_of(i)), why)

    def _import(self, cp: str, cn: str, path: str, outers: list = ()) -> int:
        return self.dst.import_path(cp, cn, path, outers)

    def _class(self, p: Package, r: int) -> int:
        """Reference to a class of the target, 0 when the target lacks it."""
        path = p.path_of(r) if r < 0 else self.src.full_path(p, r)
        return self._import('Core', 'Class', path) if self.version.has_class(path.rpartition('.')[2]) else 0

    def reference(self, p: Package, r: int, new: dict, where: str) -> int:
        if r == 0:
            return 0
        if r in new:
            return new[r]
        if r > 0:
            cp, cn = p.class_package_of(r)
            path = self.src.full_path(p, r)
        else:
            cp, cn = p.class_package_of(r)
            path = p.path_of(r)
        if cn == 'Class':
            i = self._class(p, r)
            if not i:
                self.lost.setdefault((cn, path), '%s has no class %s.' % (self._target_name(), path))
            return i
        if cn == 'Package':
            return 0
        default = next((x for x in path.split('.') if x.startswith('Default__')), '')
        if default:
            return self._import(cp, cn, path, p.outer_classes(r)) if self.version.has_class(default[9:]) else 0
        why = self._blocked(cn)
        if why:
            self.lost.setdefault((cn, path), why)
            return 0
        if self.job and cn in native.MATERIALS and holds(self.to, path, cn, self.base or (ident(p, r) if r > 0 else '')):
            return self._import(cp, cn, path, p.outer_classes(r))
        # A look that only game data uses, such as an impact effect, is good in the version of the target.
        loose = new.get('loose', False) or cn not in LOOKS
        if not self.kept.get(path):
            self.kept[path] = self._usable(p, r, path, cn, loose)
        if self.kept[path]:
            return self._import(cp, cn, path, p.outer_classes(r))
        if cn in SOUNDS and not self.job and not self.to.locate(path, cn) and not self.sounds.can(cn, path):
            self.lost.setdefault((cn, path), '%s has no such sound.%s' % (
                self._target_name(), ' The SDK builds sound banks only for 1.40.' if self.to.name == '3.02' else ''))
            return 0
        outers = p.outer_classes(r)
        if r < 0:
            at = self.src.locate(path, cn)
            if not at:
                self.lost.setdefault((cn, path), 'The files of %s do not have it.' % self.src.name)
                return 0
            p, r = self.src.package(at[0]), at[1]
        if self.job:
            other = self.job.need(self, p, r, path)
            if other:
                return self._import(cp, cn, other, outers)
        return self._copy(p, r, loose)

    def _other(self, p: Package, at: tuple, new: dict, where: str) -> int:
        """A reference that comes from a copy of the object in the package at[0]."""
        return self.reference(at[0], at[1], new if at[0] is p else {}, where)

    def _usable(self, p: Package, r: int, path: str, cls: str, loose: bool) -> bool:
        """The target has the object already. A look must also be the same version. The target always uses its own engine
        content and its own game data, such as the impact effects of a physical material."""
        if not self.to.always_loaded(path, cls):
            return False
        return loose or path.split('.')[0].lower() in ENGINE_CONTENT or self.same.path(path, cls)

    def blend(self, p: Package, i: int) -> int:
        """The blend mode of a material, or of the material at the root of an instance."""
        for _ in range(16):
            props = parts(p, i)[0]
            if p.class_of(p.exports[i - 1]) in native.MATERIALS:
                q = next((q for q in props if q.name == 'BlendMode'), None)
                name = texture.name_value(p, q)
                return native.BLEND_MODES.index(name) if name in native.BLEND_MODES else 0
            q = next((q for q in props if q.name == 'Parent'), None)
            r = struct.unpack('<i', q.value)[0] if q else 0
            if r < 0:
                at = self.src.locate(p.path_of(r), p.imports[-r - 1].class_name)
                if not at:
                    return 0
                p, r = self.src.package(at[0]), at[1]
            if not r:
                return 0
            i = r
        return 0

    def _empty_materials(self, p: Package, j: int, path: str, tail: bytes) -> dict:
        """{offset in `tail`: (package, reference)} for the material slots of a static mesh that the game leaves empty. The cook
        moves the materials of a mesh to the placed copies, so the copies in the same package give them back."""
        c = native.static_mesh(tail, p.version <= native.OLD)[0]
        slots = [n for lod in c.lods for n in range(len(lod['elements']))]
        empty = [(o, n) for o, n in zip(c.refs[1:], slots) if tail[o:o + 4] == bytes(4)]
        if not empty:
            return {}
        for file, index in [(p.file, j)] + self.src.copies(path, 'StaticMesh', p.file):
            q = self.src.package(file)
            found = placed_materials(q).get(index)
            if found:
                best = found.most_common(1)[0][0]
                return {o: (q, best[n]) for o, n in empty if n < len(best) and best[n]}
        return {}

    def _fill_object(self, p: Package, j: int, new: dict, full: str):
        d = self.dst
        x, e = p.exports[j - 1], d.exports[new[j] - 1]
        cls, where = p.class_of(x), self.src.full_path(p, j)
        e.class_ref = self._class(p, x.class_ref)
        ref = lambda r: self.reference(p, r, new, where)
        if x.archetype:
            e.archetype = ref(x.archetype)
        self.counts[cls] += 1
        start = tag_start(p, x.data)
        if start is None:
            raise ValueError('the properties of this %s are not readable' % cls)
        values = (EffectValues if self.job else Values)(self.types, p, d, ref, self.to.name != 'editor')
        values.make = lambda c, q: self._inner(new[j], c, q)
        props, end = p.props(x.data, start)
        tail = bytes(x.data[end:])
        rels, key = [], None
        self.base = ident(p, j) if cls in native.INSTANCES else ''
        if cls in native.TEXTURES:
            tail, rels, streamed, _, t = native.texture_object(
                p, x, self.new, self.dirs, self.tfc, self.env.stock_mips if self.to.name == '1.40' else None, where, self.job is not None)
            props = [q for q in t.props if q.name not in ('TextureFileCacheName', 'FirstResourceMemMip')]
            if streamed:
                props += [q for q in t.props if q.name == 'FirstResourceMemMip']
        else:
            if cls == 'StaticMesh' and tail:
                extra = list(self._empty_materials(p, j, where, tail).items())
                data = bytearray(tail)
                for n, (o, _) in enumerate(extra):
                    struct.pack_into('<i', data, o, OTHER_REF + n)
                tail, plain = bytes(data), ref
                ref = lambda r: plain(r) if r < OTHER_REF else self._other(p, extra[r - OTHER_REF][1], new, where)
            old_material = self.new and p.version <= native.OLD and cls in native.MATERIALS + native.INSTANCES and tail
            tail, rels, key = native.convert(p, cls, props, tail, d, self.new, values.name, ref, self.blend(p, j) if old_material else 0)
            streamed = False
            if cls == 'StaticMesh' and self.job:
                tail, rels = native.with_triangles(tail)
        if self.job:
            tail, rels = native.editor_bulks(cls, props, tail, rels)
        out = []
        for q in props:
            if q.name in EDITOR_ONLY or self.job and q.name == 'MaterialFunctionInfos':
                continue
            if not self.version.has_prop(cls, q.name):
                self.ignored['%s has no property %s.%s.' % (self._target_name(), cls, q.name)] += 1
                continue
            try:
                q = values.prop(cls, q)
            except (Unread, struct.error) as ex:
                self.report.append('%s: the value of %s is not readable, so the copy has the default. %s' % (where, q.name, ex))
                continue
            if q.type == 'ByteProperty' and len(q.value) == 8 and not self.version.has_enum_value(d.fname(q.value, 0)[0]):
                self.ignored['%s has no value %s for %s.%s.' % (self._target_name(), d.fname(q.value, 0)[0], cls, q.name)] += 1
                continue
            if self.job and cls in native.MATERIALS and q.name == 'Expressions':
                q.value = without_empty(q.value)
            out.append(q)
        if self.job and cls in native.MATERIALS:
            self._connect(p, j, new, out, [(p.path_of(r), ref(r)) for r in dict.fromkeys(native.resource_textures(p, x.data[end:]))
                                           if r and p.class_package_of(r)[1] == 'Texture2D'])
        elif self.job and cls.startswith('MaterialExpression') and not any(q.name == 'MaterialExpressionEditorX' for q in out):
            column = id(p), x.outer, 'Texture' in cls
            self.columns[column] += 1
            out += graph.place(cls, self.columns[column] - 1)
        if streamed:
            out.append(Prop('TextureFileCacheName', 'NameProperty', 0, d.name_ref(self.tfc.name)))
        head = self._prefix(x.data[:start], values, ref, where) + d.write_props(out)
        e.data, e.bulk_rels = head + tail, [len(head) + r for r in rels]
        if key:
            self.keys.append((key, where))
            self.resources.append((e, len(head), value_key(key)))

    def _connect(self, p: Package, j: int, new: dict, props: list, textures: list):
        d, nodes = self.dst, []

        def add(cls: str, own: list) -> int:
            own = own + [Prop('Material', 'ObjectProperty', 0, struct.pack('<i', new[j]))]
            have = {e.name_num for e in d.exports if e.outer == new[j]}
            number = next(n for n in range(1001, 1 << 30) if n not in have)
            d.exports.append(Export(self._import('Core', 'Class', 'Engine.' + cls), 0, new[j], d.names[d.name(cls)][0], number, 0,
                                    graph.FLAGS, 0, [], b'\0' * 16, 0, struct.pack('<i', self.next_net()) + d.write_props(own)))
            if cls != 'MaterialExpressionComment':
                nodes.append(len(d.exports))
            return len(d.exports)
        self.layers.update({new[i]: node for i, node in graph.connect(p, j, d, props, new, add, textures).items()})
        if nodes:
            q = next(q for q in props if q.name == 'Expressions')
            n, = struct.unpack_from('<i', q.value)
            q.value = struct.pack('<i', n + len(nodes)) + bytes(q.value[4:]) + struct.pack('<%di' % len(nodes), *nodes)

    def _inner(self, outer: int, cls: str, props: list) -> int:
        """Adds an object of the engine inside another object."""
        self.inner += 1
        d = self.dst
        d.exports.append(Export(self._import('Core', 'Class', 'Engine.' + cls), 0, outer, d.names[d.name(cls)][0], self.inner, 0,
                                0x0004000100000000, 0, [], b'\0' * 16, 0, struct.pack('<ii', 0, self.next_net()) + d.write_props(props)))
        self.counts[cls] += 1
        return len(d.exports)

    def _prefix(self, data: bytes, values: Values, ref, where: str) -> bytes:
        """The bytes before the properties: the template of a component, the state of an actor, and the net index."""
        n, net = len(data), struct.pack('<i', self.next_net())
        first = lambda: struct.pack('<i', ref(struct.unpack_from('<i', data)[0]))
        if n == 4:
            return net
        if n == 8:
            return first() + net
        if n == 16:
            return first() + values.name(data, 4) + net
        if n == 26:
            return first() + struct.pack('<i', ref(struct.unpack_from('<i', data, 4)[0])) + bytes(data[8:22]) + net
        raise AssetError('%s: unknown data of %d bytes before the properties.' % (where, n))

    # Shaders

    def shader_state(self) -> list:
        """For each material: where its shaders come from. Leaves only the keys that need shaders of the source."""
        targets = self._target_keys()
        out, need, seen = [], [], set()
        for key, where in self.keys:
            k = value_key(key)
            if k in seen:
                continue
            seen.add(k)
            if all(k in t for t in targets):
                out.append({'path': where, 'shaders': 'target'})
                continue
            need.append((key, where))
            has = [any(k in s for s in self._source_keys(sm)) for sm in ('SM3', 'SM5')]
            out.append({'path': where, 'shaders': 'source' if all(has) else 'SM3 only' if has[0] else 'SM5 only' if has[1] else 'missing'})
        self.keys = need
        return out

    def _target_keys(self) -> list:
        return [cache_keys(objport.target_cache(self.env, sm)) for sm in ('SM3', 'SM5')]

    def _source_keys(self, sm: str) -> list:
        name = 'RefShaderCache-PC-D3D-%s.upk' % sm
        folders = [self.env.cfg['cooked302'], self.env.cfg['game302'],
                   os.path.join(self.env.cfg['live140'], COOKED) if self.env.cfg['live140'] else '']
        return [cache_keys(os.path.join(f, name)) for f in dict.fromkeys(folders) if f and os.path.exists(os.path.join(f, name))]

    # Files

    def lines(self) -> list:
        """The report, without the same line twice."""
        out = ['%s (%d times)' % (s, n) if n > 1 else s for s, n in sorted(self.ignored.items())]
        out += ['Not copied: %s %s. %s' % (c, p, why) for (c, p), why in sorted(self.lost.items())]
        if self.sounds:
            out += self.sounds.report + self.sounds.hints()
        return out + list(dict.fromkeys(self.report))

    def _load_with_materials(self, caches):
        """Adds the shader caches to the texture dependencies of the materials. The editor loads only the objects that a map
        uses, and a material without its shaders compiles again."""
        keys = {value_key(k) for k, _ in self.keys}
        for e, at, key in self.resources:
            if key in keys:
                if e.data[at + 4:at + 12] != bytes(8):
                    raise AssetError('%s: the material resource already has texture dependencies.' % e.name)
                e.data = e.data[:at + 8] + struct.pack('<i', len(caches)) + b''.join(struct.pack('<ii', c, 0) for c in caches) + e.data[at + 12:]

    def write(self, out: str) -> dict:
        """Writes the package with the files that the target needs. `out`: a folder of a game, or the content folder."""
        d = self.dst
        if self.keys:
            first = len(d.exports)
            self.shader_caches()
            if self.job:
                self._load_with_materials(range(first + 1, len(d.exports) + 1))
        if self.to.name != 'editor':
            refs = sorted(set(self.tops))
            body = struct.pack('<%di' % (len(refs) + 1), len(refs), *refs)
            d.exports.append(Export(d.import_path('Core', 'Class', 'Engine.ObjectReferencer'), 0, 0, 'ObjectReferencer', 0, 0,
                                    CACHE_FLAGS, 0, [], b'\0' * 16, 0, struct.pack('<i', -1 if self.rooted else self.next_net())
                                    + d.write_props([Prop('ReferencedObjects', 'ArrayProperty', 0, body)])))
        if self.rooted:
            root = d.exports[self.group('') - 1]
            root.net_objects = [self.net]
            root.package_guid = uuid.uuid4().bytes
        else:
            d.net_count = len(d.exports)
        d.depends = [[] for _ in d.exports]
        os.makedirs(out, exist_ok=True)
        name = self.root + ('_SF' if self.rooted else '')
        path = os.path.join(out, name + '.upk')
        d.save(path)
        files = [path]
        if self.tfc is not None and self.tfc.buf:
            files.append(os.path.join(out, self.tfc.name + '.tfc'))
            self.tfc.save(files[-1])
        if self.rooted:
            files.append(os.path.join(out, 'GuidCache_%s.upk' % self.root))
            with open(files[-1], 'wb') as f:
                f.write(guid_cache({name: d.guid, self.root: root.package_guid}))
            files.append(os.path.join(out, 'PCConsole-FoxEngine.ini'))
            with open(files[-1], 'wb') as f:
                f.write(('[Engine.PackagesToFullyLoadForDLC]\r\n+LoadForAllGameTypes=\r\n+Package=%s\r\n' % name).encode('latin-1'))
        check(path)
        return {'file': path, 'files': files}


def without_empty(refs: bytes) -> bytes:
    """An array of references without the empty ones. The editor gives a material with an empty expression a new Id and
    compiles it again, but the game has no material graph to compile."""
    keep = [r for r, in struct.iter_unpack('<i', refs[4:]) if r]
    return struct.pack('<%di' % (len(keep) + 1), len(keep), *keep)


_keys = {}


def cache_keys(path: str) -> set:
    """The keys of every complete shader map in a shader cache file."""
    stamp = (path, os.path.getmtime(path))
    if stamp not in _keys:
        _keys[stamp] = {value_key(m['key']) for m in objport.shaderport.CacheFile(path).maps if m['whole']}
    return _keys[stamp]


def new_name(folder: str, name: str, rooted: bool) -> str:
    """`name`, with a number when the folder has a package of this name."""
    out, n = name, 2
    while os.path.exists(os.path.join(folder, out + ('_SF' if rooted else '') + '.upk')):
        out, n = '%s_v%d' % (name, n), n + 1
    return out


def default_name(source: str, file: str) -> str:
    return safe_name('%s_V%s' % (stem_of(file)[:34], source.replace('.', '')))



class EditorImport:
    """Copies assets of a game into the content of the editor. The objects of each game package go into an editor package
    with the same name and the same groups. An asset that the editor has in the same version stays a reference."""

    def __init__(self, source: Side, editor: Side, record: str, other: Side | None = None, log=print):
        """`record`: a file that lists the packages of earlier imports."""
        self.src, self.to, self.other, self.record = source, editor, other, record
        said = set()
        self.log = lambda text: text in said or said.add(text) or log(text)     # each package would repeat the same lines
        self.same = Same(source, editor, Types())
        self.folder = os.path.join(editor.folder, CONTENT)
        self.ports, self.already, self.added = {}, [], []
        self.names = []                     # 'Class path' of every chosen object in the editor
        self.where = {}                     # {(file, export index): path in the editor} of every chosen object
        try:
            with open(record, encoding='utf-8') as f:
                self.known = json.load(f)
        except FileNotFoundError:
            self.known = {}
        self.known = {n: r for n, r in self.known.items() if os.path.exists(self._file(n))}
        self.stock = {stem_of(r['file']).lower() for r in editor.index.packages()} - {n.lower() for n in self.known}

    def _file(self, name: str) -> str:
        return os.path.join(self.folder, name + '.upk')

    def _open(self, name: str) -> bool:
        """The SDK can write the package again: nobody changed it, and the editor does not hold it open."""
        path = self._file(name)
        if not os.path.exists(path):
            return name not in self.known and name.lower() not in self.stock
        r = self.known.get(name)
        if not r or r['source'] != self.src.name or r['sha256'] != sha256_file(path):
            return False
        try:
            os.replace(path, path)
            return True
        except OSError:
            return False

    def add(self, file: str, index: int):
        p = self.src.package(file)
        cls, path = p.class_of(p.exports[index - 1]), self.src.full_path(p, index)
        if cls in SCRIPT | MAP_ONLY:
            raise AssetError('%s: %s' % (path, 'The SDK does not copy script objects.' if cls in SCRIPT else 'A %s works only inside its map.' % cls))
        have = self._earlier(path)
        if not have and self.to.locate(path, cls) and self.same.path(path, cls):
            have = path
        if have:
            self.where[file, index] = have
            if have not in self.already:
                self.already.append(have)
                self.names.append(cls + ' ' + have)
            return
        port = self._port(path.split('.')[0])
        port._copy(p, index)
        new = self.where[file, index] = port.root + '.' + path.partition('.')[2]
        if new not in self.added:
            self.added.append(new)
            self.names.append(cls + ' ' + new)
        self._run()

    def _run(self):
        while any(x.queue for x in self.ports.values()):
            for x in list(self.ports.values()):
                x.fill()

    def _earlier(self, path: str) -> str:
        """The path of an object in a package of an earlier import, '' when no import has it."""
        head, _, rest = path.partition('.')
        for n, r in self.known.items():
            if r['source'] == self.src.name and r['package'].lower() == head.lower() and path in r['objects']:
                return n + '.' + rest
        return ''

    def _port(self, package: str) -> AssetPort:
        key = package.lower()
        if key not in self.ports:
            tries = [package] if key not in self.stock else []
            base = '%s_V%s' % (package, self.src.name.replace('.', ''))
            tries += [base] + ['%s_%s' % (base, chr(98 + n)) for n in range(24)]
            name = next(n for n in tries if self._open(n))
            port = self.ports[key] = AssetPort(self.src, self.to, name, self.other, self.log, self)
            port.main = package
            for path, cls in self.known.get(name, {}).get('objects', {}).items():
                at = self.src.locate(path, cls)
                if at:
                    port._copy(self.src.package(at[0]), at[1])
        return self.ports[key]

    def need(self, port: AssetPort, p: Package, i: int, path: str) -> str:
        """The path in the editor of an object that another package uses. '' when it is for the same package."""
        head, _, rest = path.partition('.')
        if head.lower() == port.main.lower():
            return ''
        have = self._earlier(self.src.full_path(p, outermost(p, i)))
        if have:
            return have.split('.')[0] + '.' + rest
        other = self._port(head)
        other._copy(p, i)
        return other.root + '.' + rest

    def write(self) -> dict:
        self._run()
        out = {'files': [], 'packages': [], 'objects': self.added, 'already': self.already, 'names': self.names,
               'materials': [], 'report': [], 'classes': {}}
        classes = collections.Counter()
        for x in self.ports.values():
            out['materials'] += x.shader_state()
            old = self.known.get(x.root, {}).get('objects', {})
            r = x.write(self.folder)
            out['files'] += r['files']
            out['packages'].append(x.root)
            out['report'] += x.lines()
            classes.update({c: n for c, n in x.counts.items() if not c.startswith('MaterialExpression')})
            objects = dict(old)
            for i, e in x.placed.items():
                objects[i] = e
            self.known[x.root] = {'source': self.src.name, 'package': x.main, 'objects': objects, 'sha256': sha256_file(r['file'])}
        out['classes'] = dict(classes.most_common())
        os.makedirs(os.path.dirname(self.record), exist_ok=True)
        with open(self.record + '.new', 'w', encoding='utf-8') as f:
            json.dump(self.known, f, indent=1, sort_keys=True)
        os.replace(self.record + '.new', self.record)
        return out
