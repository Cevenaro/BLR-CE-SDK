"""Writes a finished game map as the text that the editor imports as a level with separate actors."""
from __future__ import annotations

import collections
import math
import os
import struct

from texport import texture
from texport.types import Types
from texport.upk import Package, Prop
from texport.values import Unread, Values
from texport.versions import Version

from .assets import AssetError, Side, parts

LEVEL = 'TheWorld.PersistentLevel.'
MESHES, LIGHTS = 'StaticMeshCollectionActor', 'StaticLightCollectionActor'
# The editor makes these again, or they have no use in a level that somebody edits.
SKIPPED = {MESHES, LIGHTS, 'WorldInfo', 'PrefabInstance', 'DefaultPhysicsVolume', 'GeneratedMeshAreaLight'}
MATERIAL_IN_MAP = {'MaterialInstanceConstant', 'MaterialInstanceTimeVarying'}
# Results of a light, path or cook step of the finished map.
RESULTS = {
    'Components', 'CachedParentToWorld', 'LightGuid', 'LightmapGuid', 'IrrelevantLights', 'VisibilityId', 'PreviewEnvironmentShadowing',
    'NextTraceTime', 'CachedPhysBrushDataVersion', 'VertexPositionVersionNumber', 'DecalReceivers', 'StaticReceivers', 'SavedSelections',
    'bHasLightEverBeenBuiltIntoLightMap', 'bPrecomputedLightingIsValid', 'nextNavigationPoint', 'PathList', 'NetworkID',
    'nextOrdered', 'prevOrdered', 'previousPath', 'NavMeshPtr', 'ObstacleMesh', 'DynamicObstacleMesh', 'NextPylon', 'ImposterPylons',
    'LODData', 'StreamingLevels', 'NavigationPointList', 'NavigationPointListEnd', 'CoverList', 'CoverListEnd', 'PylonList',
    'PylonListEnd', 'NetObjects', 'ClientDestroyedActorContent', 'PrecomputedLightVolumeData', 'ObjectArchetype', 'Brush',
    'TemplateInstance', 'bPathsRebuilt', 'CrossLevelCoverGuidRefs', 'CoverGuidRefs', 'CoverIndexPairs', 'CoverIndexIdx',
    'PersistentMapForcedObjects', 'CollisionComponents', 'bHasPathNodes', 'Attached', 'Touching', 'PackedGuid', 'LevelStreamingPersistent'}
PLACEMENT = {'Translation', 'Rotation', 'Scale', 'Scale3D', 'AbsoluteTranslation', 'AbsoluteRotation', 'AbsoluteScale'}
INNER = {'LightFunction', 'AnimNodeSequence'}       # objects of a component that the text can hold
# Values of an instanced mesh that a single mesh does not have.
INSTANCED = {'InstancingRandomSeed', 'bDontResolveInstancedLightmaps', 'bUsePerInstanceHitProxies', 'InstanceStartCullDistance',
             'InstanceEndCullDistance'}
TURN = 32768 / math.pi
# The editor reads these from the block TerrainActorMembers.
TERRAIN = ('MaxTesselationLevel', 'TesselationDistanceScale', 'CollisionTesselationLevel', 'NumPatchesX', 'NumPatchesY', 'MaxComponentSize',
           'StaticLightingResolution', 'bIsOverridingLightResolution', 'bCastShadow', 'bForceDirectLightMap', 'bCastDynamicShadow',
           'bBlockRigidBody', 'bAcceptsDynamicLights')
TERRAIN_PARTS = TERRAIN + ('Layers', 'DecoLayers', 'TerrainComponents', 'NumSectionsX', 'NumSectionsY', 'NumVerticesX', 'NumVerticesY',
                           'LightingChannels')
# The import makes these from the data of the component.
LANDSCAPE = ('HeightmapTexture', 'WeightmapTextures', 'WeightmapLayerAllocations', 'MaterialInstance')
HIDDEN = 'EngineMaterials.RemoveSurfaceMaterial'     # the build leaves out a surface with this material


def number(v: float) -> str:
    return '%.6f' % (v if math.isfinite(v) else 0)


def vector(v) -> str:
    return '(X=%s,Y=%s,Z=%s)' % tuple(map(number, v))


def rotator(v) -> str:
    return '(Pitch=%d,Yaw=%d,Roll=%d)' % tuple(v)


def turn_of(rows) -> tuple:
    """(rotation, scale) of the three axes of a matrix."""
    size = [math.sqrt(sum(c * c for c in r)) or 1.0 for r in rows]
    x, y, z = ([c / s for c in r] for r, s in zip(rows, size))
    if x[0] * (y[1] * z[2] - y[2] * z[1]) - x[1] * (y[0] * z[2] - y[2] * z[0]) + x[2] * (y[0] * z[1] - y[1] * z[0]) < 0:
        # A mirrored spotlight keeps its direction, because the direction is the first axis.
        size[1], y = -size[1], [-c for c in y]
    pitch, yaw = math.atan2(x[2], math.hypot(x[0], x[1])), math.atan2(x[1], x[0])
    side = (-math.sin(yaw), math.cos(yaw), 0.0)
    roll = math.atan2(sum(a * b for a, b in zip(z, side)), sum(a * b for a, b in zip(y, side)))
    return [round(a * TURN) for a in (pitch, yaw, roll)], size


def plain(q: Prop):
    """The value of a bool, float or integer property"""
    return int(q.bool) if q.type == 'BoolProperty' else struct.unpack('<f' if q.type == 'FloatProperty' else '<i', q.value)[0]


def level_parts(p: Package, i: int) -> tuple:
    """(properties, native data) of an object in a level. A dominant light has its shadow map in front of the properties."""
    try:
        return parts(p, i)
    except AssetError:
        data = p.exports[i - 1].data
        for s in range(20, len(data) - 8):
            name, = struct.unpack_from('<i', data, s)
            if 0 < name < len(p.names):
                try:
                    props, end = p.props(data, s)
                except (ValueError, IndexError, struct.error):
                    continue
                if props and end == len(data):
                    return props, b''
        raise


class Text(Values):
    """Property values in the text form of the editor. `ref` gives the text of an object reference, '' to leave it out."""

    def __init__(self, types: Types, p: Package, ref):
        super().__init__(types, p, p, None)
        self.ref_text = ref

    def lines(self, owner: str, q: Prop) -> list:
        """[(name, text)] of a property."""
        t, v = q.type, q.value
        name = q.name + ('_%d' % (q.name_num - 1) if q.name_num else '')
        at = '%s(%d)' % (name, q.index) if q.index else name
        if t == 'ArrayProperty':
            typ = self.types.of(owner, q.name)
            if not typ.startswith('array ') or typ == 'array ':
                raise Unread('the type of the array %s.%s is not known' % (owner, q.name))
            return [('%s(%d)' % (name, i), s) for i, s in enumerate(self._items(typ[6:], v, 0)[0]) if s]
        if t == 'BoolProperty':
            s = str(bool(q.bool))
        elif t == 'ByteProperty':
            s = self.src.fname(v, 0)[0] if len(v) == 8 else str(v[0])
        elif t == 'StructProperty':
            s = self.value('struct ' + q.sub, v, 0)[0]
        elif t in ('IntProperty', 'FloatProperty', 'StrProperty', 'NameProperty', 'ObjectProperty', 'ComponentProperty', 'ClassProperty'):
            s = self.value({'StrProperty': 'string', 'NameProperty': 'name', 'IntProperty': 'int', 'FloatProperty': 'float'}.get(t, 'object '), v, 0)[0]
        else:
            s = ''
        return [(at, s)] if s else []

    def _items(self, inner: str, v: bytes, o: int) -> tuple:
        n, = struct.unpack_from('<i', v, o)
        if n < 0 or n > len(v):
            raise Unread('bad array count %d' % n)
        if inner.startswith('enum') and o == 0 and len(v) == 4 + n:
            inner = 'byte'
        out, o = [], o + 4
        for _ in range(n):
            s, o = self.value(inner, v, o)
            out.append(s)
        return out, o

    def value(self, typ: str, v: bytes, o: int) -> tuple:
        """(text, offset after the value)"""
        kind, _, inner = typ.partition(' ')
        if kind == 'int':
            return str(struct.unpack_from('<i', v, o)[0]), o + 4
        if kind == 'float':
            return number(struct.unpack_from('<f', v, o)[0]), o + 4
        if kind == 'byte':
            return str(v[o]), o + 1
        if kind == 'bool':
            return str(bool(v[o])), o + 1
        if kind == 'enum':
            return self.src.fname(v, o)[0], o + 8
        if kind == 'name':
            i, n = struct.unpack_from('<ii', v, o)
            return '"%s%s"' % (self.src.names[i][0], '_%d' % (n - 1) if n else ''), o + 8
        if kind in ('object', 'class'):
            r, = struct.unpack_from('<i', v, o)
            return self.ref_text(self.src, r), o + 4
        if kind == 'delegate':
            return '', o + 12
        if kind == 'string':
            n, = struct.unpack_from('<i', v, o)
            end = o + 4 + (n if n >= 0 else -2 * n)
            s = v[o + 4:end].decode('latin-1' if n >= 0 else 'utf-16le').rstrip('\0')
            return '"%s"' % s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', ''), end
        if kind == 'array':
            out, o = self._items(inner, v, o)
            return '(%s)' % ','.join(s or 'None' for s in out), o
        if kind == 'struct':
            return self._struct(inner, v, o)
        raise Unread('a value of the type "%s"' % typ)

    def _struct(self, name: str, v: bytes, o: int) -> tuple:
        members, out = self.types.plain(name, self.src_cooked), []
        if members is None:
            props, o = self.src.props(v, o)
            for q in props:
                if q.type == 'ArrayProperty':
                    out.append('%s=(%s)' % (q.name, ','.join(s for _, s in self.lines(name, q))))
                else:
                    out += ['%s=%s' % x for x in self.lines(name, q)]
            return '(%s)' % ','.join(out), o
        for member, typ, dim in members:
            for i in range(dim):
                s, o = self.value(typ, v, o)
                out.append('%s=%s' % (member if dim == 1 else '%s(%d)' % (member, i), s or 'None'))
        return '(%s)' % ','.join(out), o


def convex_faces(shape: dict) -> list:
    """The faces of one convex shape: [(normal, corner points)]"""
    points, out = shape['points'], []
    for w, x, y, z in shape['planes']:
        on = [p for p in points if abs(p[0] * x + p[1] * y + p[2] * z - w) < 0.6]
        if len(on) < 3:
            continue
        c = [sum(p[k] for p in on) / len(on) for k in range(3)]
        u = max(([p[k] - c[k] for k in range(3)] for p in on), key=lambda d: sum(a * a for a in d))
        t = (y * u[2] - z * u[1], z * u[0] - x * u[2], x * u[1] - y * u[0])
        on.sort(key=lambda p: math.atan2(sum((p[k] - c[k]) * t[k] for k in range(3)), sum((p[k] - c[k]) * u[k] for k in range(3))))
        out.append(((x, y, z), on))
    return out


class Model:
    """The polygons of the level geometry of a finished map."""

    def __init__(self, data: bytes):
        self.o, self.data = 28, data
        vectors, points, nodes = self._bulk(12), self._bulk(12), self._bulk(64)
        _, n = self._ints(2)
        surfaces = []
        for _ in range(n):
            surfaces.append(self._ints(8))
            self.o += 28
        size = self._ints(1)[0]
        self.o -= 4
        verts = self._bulk(size)
        vec = lambda b: struct.unpack('<3f', b)
        self.faces = []         # (material, flags, base, normal, u, v, points, surface)
        for b in nodes:
            first, surface = struct.unpack_from('<ii', b, 16)
            count = b[54]
            if count < 3 or not 0 <= surface < len(surfaces):
                continue
            material, flags, base, normal, u, v = surfaces[surface][:6]
            corners = [vec(points[struct.unpack_from('<i', verts[first + k])[0]]) for k in range(count)]
            self.faces.append((material, flags, vec(points[base]), vec(vectors[normal]), vec(vectors[u]), vec(vectors[v]), corners, surface))

    def _ints(self, n: int) -> tuple:
        out = struct.unpack_from('<%di' % n, self.data, self.o)
        self.o += 4 * n
        return out

    def _bulk(self, size: int) -> list:
        got, n = self._ints(2)
        if got != size or n < 0:
            raise Unread('the level geometry has an unknown layout')
        out = [self.data[self.o + k * size:self.o + k * size + size] for k in range(n)]
        self.o += n * size
        return out


class Terrain:
    """The native data of a terrain: the heights, one byte for each point with the hidden quads, and the weights of the layers."""

    def __init__(self, data: bytes):
        n, = struct.unpack_from('<i', data)
        self.heights = struct.unpack_from('<%dH' % n, data, 4)
        o = 4 + 2 * n
        self.info, o = self._bytes(data, o)
        n, = struct.unpack_from('<i', data, o)
        o += 4
        self.alphas = []
        for _ in range(n):
            a, o = self._bytes(data, o)
            self.alphas.append(a)

    @staticmethod
    def _bytes(data: bytes, o: int) -> tuple:
        n, = struct.unpack_from('<i', data, o)
        return data[o + 4:o + 4 + n], o + 4 + n


class LevelText:
    """The actors of one map file as text."""

    def __init__(self, side: Side, file: str, asset, types: Types | None = None):
        """`asset(package, reference)`: the text of an asset of the game in the editor, '' without one."""
        self.side, self.p, self.asset = side, side.package(file), asset
        self.types, self.version = types or Types(), Version('editor')
        self.out, self.names, self.count = [], {}, collections.Counter()
        self.lost, self.world = collections.Counter(), ''
        self.actors = [i for i, e in enumerate(self.p.exports, 1) if self.p.path_of(i) == LEVEL + self.p.obj_name(i)
                       and self.types.is_a(self.p.class_of(e), 'Actor')]
        self.written = {i for i in self.actors if self._wanted(self.p.class_of(self.p.exports[i - 1])) and not self._collected(i)}
        self.names = {self.p.obj_name(i).lower() for i in self.written}
        self.inside, self.twins = (), {}

    def _wanted(self, cls: str) -> bool:
        return cls not in SKIPPED and self.version.has_class(cls)

    def _collected(self, i: int) -> bool:
        """The component of the actor is in a collection, which writes the actor."""
        for q in level_parts(self.p, i)[0]:
            if q.name in ('StaticMeshComponent', 'LightComponent'):
                r, = struct.unpack('<i', q.value)
                return r > 0 and self.p.class_of(self.p.exports[self.p.exports[r - 1].outer - 1]) in (MESHES, LIGHTS)
        return False

    # References

    def ref(self, p: Package, r: int) -> str:
        if r == 0:
            return ''
        if r > 0:
            path, cls = p.path_of(r), p.class_of(p.exports[r - 1])
        else:
            path, cls = p.path_of(r), p.class_package_of(r)[1]
        if cls == 'Class':
            return "Class'%s'" % path if self.version.has_class(path.rpartition('.')[2]) else ''
        if path in self.twins:
            return self.twins[path]
        if path.startswith('TheWorld.'):
            if p is self.p and (r in self.written or r in self.inside):
                return "%s'%s'" % (cls, p.obj_name(r))
            if r > 0 and cls in MATERIAL_IN_MAP:
                q = next((q for q in parts(p, r)[0] if q.name == 'Parent'), None)
                return self.ref(p, struct.unpack('<i', q.value)[0]) if q else ''
            return ''
        if cls.endswith('Component') or 'Default__' in path or r > 0 and p.class_of(p.exports[r - 1]) == 'Package':
            return ''
        return self.asset(p, r)

    # Values

    def _chain(self, p: Package, i: int) -> tuple:
        """([(package, index)] from the first template to the object, path of the default object). An object of a prefab takes
        the values of the prefab."""
        out, r = [(p, i)], p.exports[i - 1].archetype
        for _ in range(12):
            if not r:
                return out, ''
            path = p.path_of(r)
            if 'Default__' in path:
                return out, path
            if r < 0:
                at = self.side.locate(path, p.imports[-r - 1].class_name)
                if not at:
                    return out, ''
                p, r = self.side.package(at[0]), at[1]
            out.insert(0, (p, r))
            r = p.exports[r - 1].archetype
        return out, ''

    def _values(self, chain: list) -> dict:
        """{(property, index): [(package, class, property)]}. A struct with tags holds only the members that differ from the
        template, so the values of the template stay in front."""
        out = {}
        for p, i in chain:
            cls = p.class_of(p.exports[i - 1])
            for q in level_parts(p, i)[0]:
                key = q.name, q.index
                more = q.type == 'StructProperty' and self.types.plain(q.sub, True) is None
                out[key] = (out.get(key, []) if more else []) + [(p, cls, q)]
        return out

    def _write(self, depth: int, cls: str, values: dict, skip=()):
        for (name, _), entries in values.items():
            if name in RESULTS or name in skip or name.startswith('Preview'):
                continue
            if not self.version.has_prop(cls, name):
                self.lost['The editor has no property %s.%s.' % (cls, name)] += 1
                continue
            for p, owner, q in entries:
                if q.type in ('ObjectProperty', 'ComponentProperty') and q.value == bytes(4):
                    continue
                try:
                    for at, s in Text(self.types, p, self.ref).lines(owner, q):
                        self.line(depth, '%s=%s' % (at, s))
                except (Unread, struct.error, IndexError) as ex:
                    self.lost['%s.%s is not readable: %s' % (cls, name, ex)] += 1

    def line(self, depth: int, s: str):
        self.out.append('   ' * depth + s)

    # Objects

    @staticmethod
    def _template(path: str) -> str:
        """Engine.Default__SpotLight.SpotLightComponent0 in the form of the editor"""
        head, _, rest = path.partition('Default__')
        cls, _, inner = rest.partition('.')
        return head + 'Default__' + cls + (':' + inner if inner else '')

    def _object(self, depth: int, i: int, default: str = '', skip=(), extra=()):
        """An object inside an actor, with the objects inside it."""
        p, cls = self.p, self.p.class_of(self.p.exports[i - 1])
        chain, found = self._chain(p, i)
        default = found or default
        name = p.obj_name(i)
        if default:
            self.line(depth, "Begin Object Class=%s Name=%s ObjName=%s Archetype=%s'%s'" % (
                cls, default.rpartition('.')[2], name, cls, self._template(default)))
        else:
            self.line(depth, 'Begin Object Class=%s Name=%s ObjName=%s' % (cls, name, name))
        for k in p.inside.get(i, ()):
            self._child(depth + 1, k)
        self._write(depth + 1, cls, self._values(chain), skip)
        for s in extra:
            self.line(depth + 1, s)
        self.line(depth, 'End Object')

    def _child(self, depth: int, i: int, extra=()):
        cls = self.p.class_of(self.p.exports[i - 1])
        if i not in self.inside:
            return
        if cls == 'LandscapeComponent':
            self._object(depth, i, skip=LANDSCAPE, extra=[self._landscape(i)])
        elif cls != 'LandscapeHeightfieldCollisionComponent':       # the editor makes it from the heights
            self._object(depth, i, extra=extra)

    # Landscapes

    def _landscape(self, i: int) -> str:
        """The heights, the normals and the layer weights of a landscape component."""
        values = self._values([(self.p, i)])
        one = lambda key: values[key, 0][-1][2]
        side = plain(one('NumSubsections')) * (plain(one('SubsectionSizeQuads')) + 1)

        def pixels(ref: int, shift: float) -> list:
            raw, wide, tall, _ = texture.mip_bytes(self.p, self.p.exports[ref - 1], 0, os.path.dirname(self.p.path))
            data = struct.unpack('<%dI' % (wide * tall), raw)
            x, y = (int(wide * s + 0.5) for s in shift)
            return [data[(y + k) * wide + x + n] for k in range(side) for n in range(side)]

        heights = pixels(struct.unpack('<i', one('HeightmapTexture').value)[0], struct.unpack_from('<2f', one('HeightmapScaleBias').value, 8))
        out = ['CustomProperties LandscapeHeightData', *('%x' % v for v in heights)]
        q = one('WeightmapTextures')
        maps = [pixels(r, (0, 0)) for r in struct.unpack_from('<%di' % struct.unpack_from('<i', q.value), q.value, 4)]
        layers, o = [], 4
        for _ in range(struct.unpack_from('<i', one('WeightmapLayerAllocations').value)[0]):
            sub, o = self.p.props(one('WeightmapLayerAllocations').value, o)
            got = {x.name: x for x in sub}
            index, channel = (got[k].value[0] if k in got else 0 for k in ('WeightmapTextureIndex', 'WeightmapTextureChannel'))
            layers.append((texture.name_value(self.p, got['LayerName']), index, channel))
        out.append('LayerNum=%d' % len(layers))
        for name, index, channel in layers:
            out.append('LayerName=%s' % name)
            out += ['%x' % (v >> (16, 8, 0, 24)[channel] & 255) for v in maps[index]]
        return ' '.join(out)

    def _below(self, i: int) -> set:
        """The objects inside an actor that the text can hold."""
        out, todo = set(), list(self.p.inside.get(i, ()))
        while todo:
            k = todo.pop()
            cls = self.p.class_of(self.p.exports[k - 1])
            if (cls.endswith('Component') or cls.startswith('Distribution') or cls in INNER) and self.version.has_class(cls):
                out.add(k)
                todo += self.p.inside.get(k, ())
        return out

    def _begin(self, cls: str, name: str, package: str):
        self.count[cls] += 1
        self.line(2, "Begin Actor Class=%s Name=%s Archetype=%s'%s.Default__%s'" % (cls, name, cls, package, cls))

    def _actor(self, i: int):
        p, e = self.p, self.p.exports[i - 1]
        cls = p.class_of(e)
        self.inside = self._below(i)
        # A value of a prefab names a component of the prefab. The actor has its own copy of this component.
        self.twins = {p.path_of(p.exports[k - 1].archetype): "%s'%s'" % (p.class_of(p.exports[k - 1]), p.obj_name(k))
                      for k in self.inside if p.exports[k - 1].archetype}
        chain, _ = self._chain(p, i)
        values = self._values(chain)
        # The import calculates the positions when it reads the sound, so the markers are in front of it.
        marks = self._sound_marks(p.obj_name(i), values) if cls == 'AkAmbientSound' else []
        for name, at, turn in marks:
            self._begin('Note', name, 'Engine')
            self.line(3, 'Location=' + vector(at))
            self.line(3, 'Rotation=' + rotator(turn))
            self.line(3, 'Text="A position of %s"' % p.obj_name(i))
            self.line(2, 'End Actor')
        self._begin(cls, p.obj_name(i), p.path_of(e.class_ref).partition('.')[0])
        faces = self._brush_faces(values) if self.types.is_a(cls, 'Brush') else []
        model = 'Model_%d' % i
        for k in p.inside.get(i, ()):
            self._child(3, k)
        if faces:
            self._polygons(model, faces)
            self.line(3, "Brush=Model'%s'" % model)
        elif self.types.is_a(cls, 'Brush'):
            self.lost['%s: a volume without a shape' % p.obj_name(i)] += 1
        got = values.get(('CollisionComponent', 0))
        r = struct.unpack('<i', got[-1][2].value)[0] if got else 0
        solid = self._solid(self._values(self._chain(p, r)[0])) if r > 0 else ''
        self._write(3, cls, values, ('BlockRigidBody',) if solid else ('MultiPositions',))
        for k, (name, _, _) in enumerate(marks):
            self.line(3, "PositionActors(%d)=Note'%s'" % (k, name))
        if solid:
            self.line(3, solid)
        self.line(2, 'End Actor')
        self.twins = {}

    @staticmethod
    def _sound_marks(owner: str, values: dict) -> list:
        """[(name, location, rotation)] of the actors that give a sound its positions. The editor calculates MultiPositions from
        these actors, in the axes of the sound engine: -X, Z, Y."""
        if ('MultiPositions', 0) not in values:
            return []
        p, _, q = values['MultiPositions', 0][-1]
        out, o = [], 4
        for k in range(struct.unpack_from('<i', q.value)[0]):
            props, o = p.props(q.value, o)
            (x, z, y), (a, c, b) = ([*struct.unpack('<3f', v)] for v in (
                next((s.value for s in props if s.name == name), bytes(12)) for name in ('Position', 'Direction')))
            out.append(('%s_Position_%d' % (owner, k), (-x, y, z),
                        (round(math.atan2(c, math.hypot(a, b)) * TURN), round(math.atan2(b, -a) * TURN), 0)))
        return out

    # Terrain

    def _terrain(self, i: int):
        p, name = self.p, self.p.obj_name(i)
        self.inside = set()
        values, native = self._values([(p, i)]), Terrain(parts(p, i)[1])
        one = lambda key: values[key, 0][-1][2] if (key, 0) in values else None
        size = [plain(one(k)) for k in ('NumVerticesX', 'NumVerticesY')]
        if size[0] * size[1] != len(native.heights):
            raise Unread('%s has %d heights for %d x %d points' % (name, len(native.heights), *size))
        self.count['Terrain'] += 1
        self.line(2, 'Begin Terrain Class=Terrain Name=' + name)
        self.line(3, 'Begin TerrainActor Class=Terrain Name=' + name)
        self._write(4, 'Terrain', values, TERRAIN_PARTS)
        self.line(3, 'End TerrainActor')
        self.line(3, 'Begin TerrainActorMembers')
        for k in TERRAIN:
            q = one(k)
            if q:
                self.line(4, '%s=%s' % (k, number(plain(q)) if q.type == 'FloatProperty' else plain(q)))
        self.line(3, 'End TerrainActorMembers')
        self.line(3, 'Begin TerrainHeight\tExporter=TerrainHeightMapExporterTextT3D')
        self.line(4, 'Count=%d\tWidth=%d\tHeight=%d' % (len(native.heights), *size))
        self._table(4, native.heights)
        self.line(3, 'End TerrainHeight')
        self.line(3, 'Begin TerrainInfoData')
        self.line(4, 'Count=%d' % len(native.info))
        self._table(4, native.info)
        self.line(3, 'End TerrainInfoData')
        layers = self._layers(p, one('Layers'))
        self.line(3, 'Begin TerrainLayerData')
        self.line(4, 'Count=%d' % len(layers))
        for k, (setup, alpha, hidden) in enumerate(layers):
            self.line(4, 'Begin TerrainLayer Index=%d Name=' % k)
            self.line(5, 'Begin TerrainLayerSetup Name=' + setup)
            self.line(5, 'End TerrainLayerSetup')
            self.line(5, 'AlphaMapIndex=%d' % alpha)
            self.line(5, 'Highlighted=0')
            self.line(5, 'Hidden=%d' % hidden)
            self.line(4, 'End TerrainLayer')
        self.line(3, 'End TerrainLayerData')
        self.line(3, 'Begin TerrainAlphaMapData')
        self.line(4, 'Count=%d' % len(native.alphas))
        for k, a in enumerate(native.alphas):
            self.line(4, 'Begin AlphaMap Index=%d Count=%d' % (k, len(a)))
            self._table(5, a)
            self.line(4, 'End AlphaMap')
        self.line(3, 'End TerrainAlphaMapData')
        self.line(2, 'End Terrain')

    def _layers(self, p: Package, q) -> list:
        """[(layer setup in the editor, alpha map, hidden)]"""
        out = []
        n, o = (struct.unpack_from('<i', q.value)[0], 4) if q else (0, 0)
        for _ in range(n):
            sub, o = p.props(q.value, o)
            got = {x.name: x for x in sub}
            setup = self.ref(p, struct.unpack('<i', got['Setup'].value)[0]) if 'Setup' in got else ''
            if setup:
                out.append((setup.split("'")[1], plain(got['AlphaMapIndex']) if 'AlphaMapIndex' in got else -1,
                            plain(got['Hidden']) if 'Hidden' in got else 0))
            else:
                self.lost['A terrain layer left out'] += 1
        return out

    def _table(self, depth: int, values):
        for k in range(0, len(values), 8):
            self.line(depth, '\t'.join('%d' % v for v in values[k:k + 8]))

    @staticmethod
    def _solid(component: dict) -> str:
        """The import copies BlockRigidBody of the actor to its collision component."""
        got = component.get(('BlockRigidBody', 0))
        return 'BlockRigidBody=%s' % got[-1][2].bool if got else ''

    # Brushes

    def _brush_faces(self, values: dict) -> list:
        """[(material, flags, base, normal, u, v, points, surface)] of a volume. A finished map keeps only the collision shape
        of most volumes."""
        got = values.get(('BrushComponent', 0))
        r = struct.unpack('<i', got[-1][2].value)[0] if got else 0
        out = []
        if r > 0:
            shape = self._values(self._chain(self.p, r)[0]).get(('BrushAggGeom', 0))
            for convex in self._convex(shape[-1][2].value) if shape else ():
                out += [(0, 0, pts[0], n, None, None, pts, len(out) + k) for k, (n, pts) in enumerate(convex_faces(convex))]
        got = values.get(('Brush', 0))
        r = struct.unpack('<i', got[-1][2].value)[0] if got else 0
        if not out and r > 0:
            out = Model(parts(self.p, r)[1]).faces
        return out

    def _convex(self, value: bytes):
        """The convex shapes of a KAggregateGeom."""
        p, types = self.p, self.types
        for q in p.props(value, 0)[0]:
            if q.name != 'ConvexElems':
                continue
            n, = struct.unpack_from('<i', q.value)
            at = 4
            for _ in range(n):
                props, at = p.props(q.value, at)
                d = {x.name: x.value for x in props}
                read = lambda key, form: [struct.unpack_from(form, d[key], 4 + k * struct.calcsize(form))
                                          for k in range(struct.unpack_from('<i', d[key])[0])] if key in d else []
                # A plane is stored as W, X, Y, Z.
                yield {'points': read('VertexData', '<3f'), 'planes': read('FacePlaneData', '<4f')}

    def _polygons(self, name: str, faces: list):
        self.line(3, 'Begin Brush Name=%s' % name)
        self.line(4, 'Begin PolyList')
        point = lambda key, v: self.line(6, '%-8s ' % key + ','.join('%+013.6f' % c for c in v))
        for material, flags, base, normal, u, v, corners, surface in faces:
            texture = self.ref(self.p, material)
            texture = ' Texture=' + (texture.split("'")[1] if texture else HIDDEN)
            self.line(5, 'Begin Polygon%s Flags=%d Link=%d' % (texture, flags, surface))
            # All corners count, because the first three can lie on one line.
            sides = [[x[k] - corners[0][k] for k in range(3)] for x in corners[1:]]
            turn = sum((e[1] * f[2] - e[2] * f[1]) * normal[0] + (e[2] * f[0] - e[0] * f[2]) * normal[1] + (e[0] * f[1] - e[1] * f[0]) * normal[2]
                       for e, f in zip(sides, sides[1:]))
            if u is None:
                axis = max(range(3), key=lambda k: abs(normal[k]))
                u, v = [(0, 1, 0), (1, 0, 0), (1, 0, 0)][axis], [(0, 0, -1), (0, 0, -1), (0, 1, 0)][axis]
            for key, x in (('Origin', base), ('Normal', normal), ('TextureU', u), ('TextureV', v)):
                point(key, x)
            for x in corners if turn >= 0 else reversed(corners):
                point('Vertex', x)
            self.line(5, 'End Polygon')
        self.line(4, 'End PolyList')
        self.line(3, 'End Brush')

    def _geometry(self):
        """The level geometry as one brush. The finished map does not have the single brushes."""
        p = self.p
        best = None
        for i, e in enumerate(p.exports, 1):
            if p.class_of(e) == 'Model' and p.path_of(i) == LEVEL + p.obj_name(i):
                try:
                    faces = Model(parts(p, i)[1]).faces
                except (Unread, struct.error) as ex:
                    self.lost['Level geometry: %s' % ex] += 1
                    continue
                if faces and (not best or len(faces) > len(best)):
                    best = faces
        if not best:
            return
        self._begin('Brush', 'Brush_SdkGeometry', 'Engine')
        self.line(3, "Begin Object Class=BrushComponent Name=BrushComponent0 ObjName=BrushComponent_SdkGeometry Archetype=BrushComponent'Engine.Default__Brush:BrushComponent0'")
        self.line(3, 'End Object')
        self._polygons('Model_SdkGeometry', best)
        for s in ('CsgOper=CSG_Add', "Brush=Model'Model_SdkGeometry'", "BrushComponent=BrushComponent'BrushComponent_SdkGeometry'",
                  'Tag="Brush"', "CollisionComponent=BrushComponent'BrushComponent_SdkGeometry'"):
            self.line(3, s)
        self.line(2, 'End Actor')
        self.count['Polygons of the level geometry'] = len(best)

    # Collections

    def _collection(self, i: int):
        """The cook moves the components of the meshes and lights into collections. Each becomes an actor again."""
        p = self.p
        props, tail = parts(p, i)
        q = next((q for q in props if q.name in ('StaticMeshComponents', 'LightComponents')), None)
        if not q:
            return
        n, = struct.unpack_from('<i', q.value)
        for k, r in enumerate(struct.unpack_from('<%di' % n, q.value, 4)):
            if r <= 0:
                continue
            chain, default = self._chain(p, r)
            values = self._values(chain)
            cls = p.class_of(p.exports[r - 1])
            default = default or 'Engine.Default__StaticMeshActor.StaticMeshComponent0'
            owner = default.partition('Default__')[2].partition('.')[0]
            if owner in SKIPPED or not self.version.has_class(owner):
                self.lost['%s left out' % owner] += 1
                continue
            if cls == 'StaticMeshComponent' and ('StaticMesh', 0) not in values:
                self.lost['A mesh actor without a mesh'] += 1
                continue
            last = lambda name: values[name, 0][-1][2].value if (name, 0) in values else None
            if len(tail) >= 64 * (k + 1):
                m = struct.unpack_from('<16f', tail, 64 * k)
                place, (turn, size) = m[12:15], turn_of((m[:3], m[4:7], m[8:11]))
            else:
                place = struct.unpack('<3f', last('Translation') or bytes(12))
                turn, size = struct.unpack('<3i', last('Rotation') or bytes(12)), (1.0, 1.0, 1.0)
            light = cls != 'StaticMeshComponent'
            if not light:
                own = struct.unpack('<f', last('Scale') or struct.pack('<f', 1))[0]
                size = [a * b * own for a, b in zip(struct.unpack('<3f', last('Scale3D') or struct.pack('<3f', 1, 1, 1)), size)]
            name = self._name(p.obj_name(r), owner)
            self._begin(owner, name, default.partition('.')[0])
            self.inside = {r} | self._below(r)
            kind = 'LightComponent' if light else 'StaticMeshComponent'
            # The matrix of a light is the matrix of its actor, so the component keeps its own placement.
            self._object(3, r, default, () if light else PLACEMENT)
            self.line(3, "%s=%s'%s'" % (kind, cls, p.obj_name(r)))
            if not light:
                self.line(3, "CollisionComponent=%s'%s'" % (cls, p.obj_name(r)))
                if self._solid(values):
                    self.line(3, self._solid(values))
            self.line(3, 'Location=' + vector(place))
            if any(turn) or light:      # a spotlight without a rotation points down
                self.line(3, 'Rotation=' + rotator(turn))
            if any(abs(s - 1) > 1e-5 for s in size):
                self.line(3, 'DrawScale3D=' + vector(size))
            self.line(3, 'Tag="%s"' % owner)
            self.line(2, 'End Actor')

    def _foliage(self, i: int):
        """The text has no form for painted plants, so each plant becomes a mesh actor."""
        p = self.p
        for r in p.inside.get(i, ()):
            if p.class_of(p.exports[r - 1]) != 'InstancedStaticMeshComponent':
                continue
            values, tail = self._values([(p, r)]), parts(p, r)[1]
            # The list is the last block. Each instance has 80 bytes: the matrix and two lightmap positions.
            at = next((o for o in range(len(tail) - 8) if struct.unpack_from('<ii', tail, o) == (80, (len(tail) - o - 8) / 80)), -1)
            if at < 0 or ('StaticMesh', 0) not in values:
                self.lost['Plants that are not readable'] += 1
                continue
            for k in range((len(tail) - at - 8) // 80):
                m = struct.unpack_from('<16f', tail, at + 8 + 80 * k)
                turn, size = turn_of((m[:3], m[4:7], m[8:11]))
                name = self._name('Plant_%d' % self.count['Painted plants'], 'Plant')
                self.count['Painted plants'] += 1
                self._begin('StaticMeshActor', name, 'Engine')
                self.line(3, "Begin Object Class=StaticMeshComponent Name=StaticMeshComponent0 ObjName=%s_SMC "
                             "Archetype=StaticMeshComponent'Engine.Default__StaticMeshActor:StaticMeshComponent0'" % name)
                self._write(4, 'StaticMeshComponent', values, INSTANCED)
                self.line(3, 'End Object')
                for s in ("StaticMeshComponent=StaticMeshComponent'%s_SMC'" % name, "CollisionComponent=StaticMeshComponent'%s_SMC'" % name,
                          'Location=' + vector(m[12:15]), 'Rotation=' + rotator(turn), 'DrawScale3D=' + vector(size), 'Tag="Plant"',
                          'Group="Plants"'):
                    self.line(3, s)
                self.line(2, 'End Actor')

    def _name(self, component: str, owner: str) -> str:
        name = component.replace('_SMC', '').replace('_LC', '')
        if not name.lower().startswith(owner.lower()):
            name = owner
        base, n = name, 0
        while name.lower() in self.names:
            n += 1
            name = '%s_%d' % (base.rstrip('0123456789').rstrip('_') or base, 5000 + n)
        self.names.add(name.lower())
        return name

    # The level

    def write(self, name: str = 'Level') -> str:
        p = self.p
        self.line(0, 'Begin Map')
        self.line(1, 'Begin Level')
        # The editor needs the WorldInfo as the first actor.
        for i in sorted(self.actors, key=lambda i: p.class_of(p.exports[i - 1]) != 'WorldInfo'):
            cls = p.class_of(p.exports[i - 1])
            if cls == 'WorldInfo':
                self.inside = {k for k in p.inside.get(i, ()) if p.class_of(p.exports[k - 1]).endswith('MapInfo')}
                # The import gives this name to the package of the level.
                self._begin(cls, name, 'Engine')
                start = len(self.out)
                for k in self.inside:
                    self._child(3, k)
                self._write(3, cls, self._values([(p, i)]))
                self.world = '\r\n'.join(self.out[start:]) + '\r\n'
                self.line(2, 'End Actor')
                # The import ignores the first two actors: it expects the WorldInfo and the builder brush there.
                self._begin('Brush', 'SdkBuilderBrush', 'Engine')
                self.line(2, 'End Actor')
            elif cls in (MESHES, LIGHTS):
                self._collection(i)
            elif cls == 'InstancedFoliageActor':
                self._foliage(i)
            elif i in self.written:
                self._terrain(i) if cls == 'Terrain' else self._actor(i)
            elif cls != 'PrefabInstance' and not self._collected(i):
                self.lost['%s left out' % cls] += 1
        self._geometry()
        self.line(1, 'End Level')
        for s in ('Begin Surface', 'End Surface', 'End Map'):
            self.line(0, s)
        return '\r\n'.join(self.out) + '\r\n'
