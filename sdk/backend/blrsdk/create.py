"""Makes new content for the editor: a package with textures and ready materials from picture files."""
from __future__ import annotations

import os
import re
import struct
import uuid

from PIL import Image

from gear302 import dxt
from texport.editable import png
from texport.port import OBJ_FLAGS, PKG_OBJ_FLAGS
from texport.upk import EDITOR, Export, Package, Prop

import numpy as np

EDITOR_FLAGS = 0x20000001
FOLDER = os.path.join('FoxGame', 'Content', 'Packages')
PICTURES = ('.png', '.tga', '.jpg', '.jpeg', '.bmp', '.dds', '.tif', '.tiff')
# The use of a picture, by the end of its file name.
ENDINGS = {'colour': ('d', 'diff', 'diffuse', 'color', 'colour', 'albedo', 'basecolor', 'col', 'c'),
           'normal': ('n', 'nrm', 'norm', 'normal', 'normals', 'nm'),
           'specular': ('s', 'spec', 'specular'),
           'glow': ('e', 'emis', 'emissive', 'glow', 'i', 'illum')}
BLENDS = {'opaque': 'BLEND_Opaque', 'masked': 'BLEND_Masked', 'translucent': 'BLEND_Translucent', 'additive': 'BLEND_Additive'}
# What the material is for: the shader kinds that the editor compiles in addition to the ones for map geometry.
USES = {'maps': ('bUsedWithStaticLighting', 'bUsedWithInstancedMeshes'),
        'characters': ('bUsedWithSkeletalMesh', 'bUsedWithMorphTargets'),
        'effects': ('bUsedWithParticleSprites', 'bUsedWithParticleSubUV', 'bUsedWithMeshParticles', 'bUsedWithBeamTrails'),
        'decals': ('bUsedWithDecals',)}
MAX_SIZE = 4096
# The editor compiles the inputs of a material in this order, and the shaders read the textures by their number in it.
INPUT_ORDER = ('Normal', 'EmissiveColor', 'DiffuseColor', 'SpecularColor')


class CreateError(Exception):
    pass


def materials_in(paths: list) -> list:
    """Groups pictures by name: Wall_D.png, Wall_N.png and Wall_S.png make one material Wall. `paths`: files and folders."""
    files, found = [], {}
    for p in paths:
        files += sorted(os.path.join(p, f) for f in os.listdir(p)) if os.path.isdir(p) else [p]
    for f in files:
        stem, ext = os.path.splitext(os.path.basename(f))
        if ext.lower() not in PICTURES:
            continue
        base, _, end = stem.rpartition('_')
        use = next((u for u, ends in ENDINGS.items() if base and end.lower() in ends), None)
        found.setdefault(base if use else stem, {}).setdefault(use or 'colour', os.path.abspath(f))
    return [dict(name=n, blend='masked' if _has_holes(p.get('colour')) else 'opaque', **p) for n, p in found.items()]


def _has_holes(path: str | None) -> bool:
    """The alpha of the picture is a cut-out: some pixels are clear, and nearly all others are solid."""
    if not path:
        return False
    alpha = np.asarray(_picture(path).getchannel('A'))
    return (alpha < 128).mean() > .01 and ((alpha < 16) | (alpha > 239)).mean() > .9


def object_name(text: str) -> str:
    out = re.sub(r'\W+', '_', text, flags=re.ASCII).strip('_')
    if not out:
        raise CreateError('"%s" is not a valid name.' % text)
    return out if out[0].isalpha() else 'M_' + out


def _picture(path: str) -> Image.Image:
    try:
        img = Image.open(path).convert('RGBA')
    except (OSError, ValueError) as ex:
        raise CreateError('Cannot read the picture %s: %s' % (path, ex)) from ex
    # The engine streams only textures with sides of a power of two.
    side = lambda n: min(MAX_SIZE, max(4, 1 << round(np.log2(n))))
    size = side(img.width), side(img.height)
    return img if size == img.size else img.resize(size, Image.LANCZOS)


class NewPackage:
    def __init__(self):
        p = self.p = Package()
        p.header, p.version = EDITOR, EDITOR[0]
        p.folder, p.flags, p.package_source, p.guid = 'None', EDITOR_FLAGS, 0, uuid.uuid4().bytes
        self.groups, self.textures = {}, {}

    def _add(self, cls: str, outer: int, name: str, data: bytes = b'', rels=(), flags: int = OBJ_FLAGS) -> int:
        p = self.p
        ref = p.name_ref(name)
        i, num = struct.unpack('<ii', ref)
        e = Export(p.import_path('Core', 'Class', cls), 0, outer, p.names[i][0], num, 0, flags, 0, [], b'\0' * 16, 0, data)
        e.bulk_rels = list(rels)
        p.exports.append(e)
        return len(p.exports)

    def group(self, name: str) -> int:
        if not name:
            return 0
        if name not in self.groups:
            self.groups[name] = self._add('Core.Package', 0, name, struct.pack('<i', -1) + self.p.name_ref('None'), flags=PKG_OBJ_FLAGS)
        return self.groups[name]

    def _enum(self, name: str, enum: str, value: str) -> Prop:
        return Prop(name, 'ByteProperty', 0, self.p.name_ref(value), enum)

    def _names(self, base: str) -> str:
        have = {e.name.lower() for e in self.p.exports}
        n, out = 2, base
        while out.lower() in have:
            out, n = '%s_v%d' % (base, n), n + 1
        return out

    def texture(self, path: str, group: str, name: str, use: str, alpha: bool) -> int:
        key = os.path.normcase(os.path.abspath(path)), use, alpha
        if key in self.textures:
            return self.textures[key]
        img = _picture(path)
        fmt = 'DXT5' if alpha else 'DXT1'
        whole = lambda n, v: Prop(n, 'IntProperty', 0, struct.pack('<i', v))
        props = [whole('SizeX', img.width), whole('SizeY', img.height), whole('OriginalSizeX', img.width), whole('OriginalSizeY', img.height),
                 self._enum('Format', 'EPixelFormat', 'PF_' + fmt)]
        if use == 'normal':
            props += [self._enum('CompressionSettings', 'TextureCompressionSettings', 'TC_Normalmap'),
                      Prop('SRGB', 'BoolProperty', 0, b'', '', False)]
            props += [Prop('UnpackMin', 'FloatProperty', k, struct.pack('<f', -1)) for k in range(3)]
            props += [self._enum('LODGroup', 'TextureGroup', 'TEXTUREGROUP_WorldNormalMap')]
        elif use == 'specular':
            props += [self._enum('LODGroup', 'TextureGroup', 'TEXTUREGROUP_WorldSpecular')]
        if not alpha and use != 'normal':
            props += [Prop('CompressionNoAlpha', 'BoolProperty', 0, b'', '', True)]
        data = bytearray(struct.pack('<i', -1) + self.p.write_props(props))
        rels = [len(data)]
        art = png(np.asarray(img, np.uint8))
        data += struct.pack('<Iiii', 0, len(art), len(art), 0) + art
        mips = dxt.mips(img, fmt)
        data += struct.pack('<i', len(mips))
        for w, h, pixels in mips:
            rels.append(len(data))
            data += struct.pack('<Iiii', 0, len(pixels), len(pixels), 0) + pixels + struct.pack('<ii', w, h)
        data += uuid.uuid4().bytes + bytes(12)
        rels.append(len(data))
        data += bytes(20)
        i = self.textures[key] = self._add('Engine.Texture2D', self.group(group), self._names(name), bytes(data), rels)
        return i

    def _input(self, name: str, kind: str, node: int, channels: str) -> Prop:
        """A connection from a node to an input of the material."""
        whole = lambda n, v: Prop(n, 'IntProperty', 0, struct.pack('<i', v))
        value = [Prop('Expression', 'ObjectProperty', 0, struct.pack('<i', node))]
        if channels:
            value += [whole('Mask', 1)] + [whole('Mask' + c, 1) for c in channels]
        return Prop(name, 'StructProperty', 0, self.p.write_props(value), kind)

    def material(self, name: str, group: str = '', colour: str = '', normal: str = '', specular: str = '', glow: str = '',
                 blend: str = 'opaque', two_sided: bool = False, tiling: float = 1.0, uses=('maps', 'characters')) -> int:
        """A material with one texture parameter for each picture. The alpha of the colour picture gives the opacity."""
        p = self.p
        if blend not in BLENDS:
            raise CreateError('The blend mode is one of %s.' % ', '.join(BLENDS))
        if not any((colour, normal, specular, glow)):
            raise CreateError('%s has no picture.' % name)
        name = object_name(name)
        clear = blend != 'opaque'
        mat = self._add('Engine.Material', self.group(group), self._names('M_' + name if not name.startswith('M_') else name))
        base = name[2:] if name.startswith('M_') else name
        nodes, props = [], []
        whole = lambda n, v: Prop(n, 'IntProperty', 0, struct.pack('<i', v))

        def node(cls: str, own: list, y: int, x: int) -> int:
            place = [whole('MaterialExpressionEditorX', x), whole('MaterialExpressionEditorY', y),
                     Prop('Material', 'ObjectProperty', 0, struct.pack('<i', mat))]
            i = self._add('Engine.' + cls, mat, '%s_%d' % (cls, len(nodes)), struct.pack('<i', -1) + p.write_props(own + place),
                          flags=0x0007000100000000)
            nodes.append(i)
            return i

        coords = 0
        if tiling != 1:
            coords = node('MaterialExpressionTextureCoordinate', [Prop('UTiling', 'FloatProperty', 0, struct.pack('<f', tiling)),
                                                                 Prop('VTiling', 'FloatProperty', 0, struct.pack('<f', tiling))], 200, 760)
        inputs = (('colour', colour, 'D', 'DiffuseColor', 'ColorMaterialInput', 'Diffuse'),
                  ('specular', specular, 'S', 'SpecularColor', 'ColorMaterialInput', 'Specular'),
                  ('normal', normal, 'N', 'Normal', 'VectorMaterialInput', 'Normal'),
                  ('glow', glow, 'E', 'EmissiveColor', 'ColorMaterialInput', 'Glow'))
        samples = []        # (input, node, texture) of each connected texture
        for k, (use, path, end, target, kind, label) in enumerate(inputs):
            if not path:
                continue
            tex = self.texture(path, group, 'T_%s_%s' % (base, end), use, clear and use == 'colour')
            own = [Prop('ParameterName', 'NameProperty', 0, p.name_ref(label)),
                   Prop('ExpressionGUID', 'StructProperty', 0, uuid.uuid4().bytes, 'Guid'),
                   Prop('Texture', 'ObjectProperty', 0, struct.pack('<i', tex))]
            if coords:
                own.append(self._input('Coordinates', 'ExpressionInput', coords, ''))
            i = node('MaterialExpressionTextureSampleParameter2D', own, 180 * k, 420)
            # An unlit material shows only its glow.
            if use == 'colour' and blend == 'additive':
                target = 'EmissiveColor'
            if target not in [q.name for q in props]:
                props.append(self._input(target, kind, i, 'RGB'))
                if blend != 'additive' or target != 'SpecularColor':
                    samples.append((target, i, tex))
            if use == 'colour' and clear:
                props.append(self._input('OpacityMask' if blend == 'masked' else 'Opacity', 'ScalarMaterialInput', i, 'A'))
        if clear:
            props.append(self._enum('BlendMode', 'EBlendMode', BLENDS[blend]))
        if blend == 'masked':
            props.append(Prop('bIsMasked', 'BoolProperty', 0, b'', '', True))
        if blend == 'additive':
            props.append(self._enum('LightingModel', 'EMaterialLightingModel', 'MLM_Unlit'))
        if two_sided:
            props.append(Prop('TwoSided', 'BoolProperty', 0, b'', '', True))
        for u in uses:
            if u not in USES:
                raise CreateError('The use is one of %s.' % ', '.join(USES))
            props += [Prop(n, 'BoolProperty', 0, b'', '', True) for n in USES[u]]
        props.append(Prop('Expressions', 'ArrayProperty', 0, struct.pack('<%di' % (len(nodes) + 1), len(nodes), *nodes)))
        # The editor compiles a material with an unknown Id when it loads the package.
        p.exports[mat - 1].data = struct.pack('<i', -1) + p.write_props(props) + self._resource(samples, coords, tiling)
        return mat

    @staticmethod
    def _resource(samples: list, coords: int, tiling: float) -> bytes:
        """The compiled data of a material: its Id, its texture list and the scale of each texture for the streaming. With an empty
        list the material is white as soon as the editor has its shaders."""
        order = sorted(samples, key=lambda s: INPUT_ORDER.index(s[0]))
        textures = list(dict.fromkeys(tex for _, _, tex in order))
        nodes = ([(coords, 0)] if coords else []) + [(node, 1) for _, node, _ in order]     # with the number of nodes below each
        out = struct.pack('<3i', 1, 0, len(nodes)) + b''.join(struct.pack('<2i', *n) for n in nodes)
        out += struct.pack('<i', 1) + uuid.uuid4().bytes + struct.pack('<2i', 1, len(textures))
        out += b''.join(struct.pack('<i', tex) for tex in textures) + bytes(24) + struct.pack('<i', len(samples))
        out += b''.join(struct.pack('<iiff', 0, textures.index(tex), tiling, tiling) for _, _, tex in samples)
        return out + bytes(16)

    def save(self, path: str) -> dict:
        p = self.p
        p.net_count = len(p.exports)
        for i, e in enumerate(p.exports):
            e.data = struct.pack('<i', i) + bytes(e.data[4:])
        p.depends = [[] for _ in p.exports]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        p.save(path)
        stem = os.path.splitext(os.path.basename(path))[0]
        rows = [(p.class_of(e), i) for i, e in enumerate(p.exports, 1) if p.class_of(e) in ('Material', 'Texture2D')]
        return {'file': path, 'package': stem, 'assets': ['%s %s.%s' % (c, stem, p.path_of(i)) for c, i in rows]}


def new_package(editor: str, name: str, materials: list, taken: set, options: dict) -> dict:
    """Writes the materials into a new package of the editor. `taken`: the lower case names of all packages."""
    if not name or re.search(r'\W', name, re.ASCII) or not name[0].isalpha():
        raise CreateError('Choose a package name with letters, numbers and _ only. The first character must be a letter.')
    if name.lower() in taken:
        raise CreateError('The editor has a package %s already. Choose another name.' % name)
    if not materials:
        raise CreateError('Choose one or more pictures.')
    new = NewPackage()
    for m in materials:
        new.material(**dict(options, **m))
    return new.save(os.path.join(editor, FOLDER, name + '.upk'))
