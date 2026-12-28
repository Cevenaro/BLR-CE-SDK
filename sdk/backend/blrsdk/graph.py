"""Connects the textures of an imported material again. A game keeps the parameters of a material, but not the graph. The
cooker and the light build follow the graph: without it the cooker removes the textures from every material instance."""
from __future__ import annotations

import re
import struct

from texport.net140 import tag_start
from texport.upk import Prop

# The first word that a parameter name contains tells the use of the texture.
WORDS = (('normal', r'nor(?![a-z]*th)|nrm|bump'), ('colour', r'dif|albedo|colou?r|base'), ('specular', r'spec|spc|gloss'),
         ('glow', r'emis|ems|glow'), ('other', r'mask|msk|reflect|cube|noise|camo|grime|dirt|detail|overlay|distort'))
NO_COLOUR = 'mask|msk|noise|cube|reflect|distort|flow|lut|ramp|gradient'
INPUTS = {'colour': ('DiffuseColor', 'ColorMaterialInput'), 'specular': ('SpecularColor', 'ColorMaterialInput'),
          'normal': ('Normal', 'VectorMaterialInput'), 'glow': ('EmissiveColor', 'ColorMaterialInput')}
NOTE = 'The game does not keep the graph of a material. The SDK connected these textures by the names of the parameters. ' \
       'The game shaders draw the material until you change it.'
FLAGS = 0x0007000100000000
LAYER = 'MaterialExpressionTerrainLayerWeight'


def use_of(name: str) -> str:
    found = [(m.start(), use) for use, words in WORDS for m in [re.search(words, name, re.I)] if m]
    return min(found)[1] if found else 'other'


def use_of_texture(name: str) -> str:
    """The use by the name of a texture: dirtroad_norm, TX_Sand_A_DIF, Wall_N. The end of the name decides."""
    end = re.search(r'_([dnse])\d*$', name, re.I)
    if end:
        return {'d': 'colour', 'n': 'normal', 's': 'specular', 'e': 'glow'}[end[1].lower()]
    found = [(m.start(), use) for use, words in WORDS for m in re.finditer(words, name, re.I)]
    return max(found)[1] if found else 'other'


def _number(name: str, value: int) -> Prop:
    return Prop(name, 'IntProperty', 0, struct.pack('<i', value))


def place(cls: str, nth: int) -> list:
    """The place of a node on the canvas: textures next to the material, other parameters in a second column."""
    return [_number('MaterialExpressionEditorX', 420 if 'Texture' in cls else 760), _number('MaterialExpressionEditorY', 170 * nth)]


def wire(d, name: str, kind: str, node: int, channels: str = '') -> Prop:
    value = [Prop('Expression', 'ObjectProperty', 0, struct.pack('<i', node))]
    if channels:
        value += [_number('Mask', 1)] + [_number('Mask' + c, 1) for c in channels]
    return Prop(name, 'StructProperty', 0, d.write_props(value), kind)


def _target(p, q: Prop) -> int:
    """The node behind an input, 0 for an input without a connection."""
    if q.type != 'StructProperty' or not q.sub.endswith('Input'):
        return 0
    return next((struct.unpack('<i', x.value)[0] for x in p.props(q.value, 0)[0] if x.name == 'Expression'), 0)


def _open_layers(p, nodes: dict, seen: set) -> dict:
    """The connected layers of a landscape that have no texture, the lowest layer first."""
    below = {i: {q.name: _target(p, q) for q in own} for i, (cls, own) in nodes.items() if cls == LAYER and i in seen}

    def depth(i: int) -> int:
        return 1 + depth(below[i].get('Base', 0)) if i in below else 0
    return {i: 0 for i in sorted(below, key=depth) if not below[i].get('Layer')}


def connect(p, j: int, d, props: list, new: dict, add, fixed: list = ()) -> dict:
    """Adds connections to `props`, the properties of the copy in `d` of material `j` of `p`. `new`: {source index: index in d}.
    `add(class, props)` puts a node into the material and returns its index. `fixed`: [(path, reference in d)], the textures
    that the material uses without a parameter. Returns {source index of a landscape layer: its texture node}."""
    nodes = {}
    for i, e in enumerate(p.exports, 1):
        if e.outer == j and i in new and p.class_of(e).startswith('MaterialExpression'):
            nodes[i] = p.class_of(e), p.props(e.data, tag_start(p, e.data))[0]
    source = {q.name: q for q in p.props(p.exports[j - 1].data, tag_start(p, p.exports[j - 1].data))[0]}
    todo, seen = [_target(p, q) for q in source.values()], set()
    while todo:
        i = todo.pop()
        if i in nodes and i not in seen:
            seen.add(i)
            todo += [_target(p, q) for q in nodes[i][1]]
    free, plain = {}, []
    for i, (cls, own) in nodes.items():
        name = next((p.fname(q.value, 0)[0] for q in own if q.name == 'ParameterName'), None)
        if 'Texture' in cls and name and i not in seen:
            free.setdefault('other' if 'Cube' in cls else use_of(name), []).append((bool(re.search('detail|tile|_b$|_c$', name, re.I)), new[i]))
    known = {p.path_of(struct.unpack('<i', q.value)[0]) for _, own in nodes.values() for q in own if q.name == 'Texture'}
    fixed, layers = [f for f in fixed if f[0] not in known], _open_layers(p, nodes, seen)
    if len(layers) != len(fixed):
        layers = {}
    for n, i in enumerate(layers):      # the game lists the textures in the order of the layers
        layers[i] = add('MaterialExpressionTextureSample', [Prop('Texture', 'ObjectProperty', 0, struct.pack('<i', fixed[n][1]))]
                        + place('Texture', len(nodes) + n))
    for n, (path, r) in enumerate(() if layers else fixed):
        name = path.rpartition('.')[2]
        node = add('MaterialExpressionTextureSample', [Prop('Texture', 'ObjectProperty', 0, struct.pack('<i', r))] + place('Texture', len(nodes) + n))
        # A parameter tells its use better than the name of a texture.
        use = use_of_texture(name)
        free.setdefault(use, []).append((2 + bool(re.search('detail|tile', name, re.I)), node))
        if use == 'other' and not re.search(NO_COLOUR, name, re.I):
            plain.append(free[use][-1])
    if not free:
        return layers
    colour = next((q for q in props if q.name == 'DiffuseColor'), None)
    if plain and 'colour' not in free and not (colour and _target(d, colour)):
        # T_Snow01, Grass_TX: a terrain has no other input for such a texture, and the cooker removes a texture without use.
        first = min(plain)
        free['other'].remove(first)
        free['colour'] = [first]
    model = source.get('LightingModel')
    model = p.fname(model.value, 0)[0] if model else ''
    rest = []
    for use, found in free.items():
        found = [i for _, i in sorted(found)]
        name, kind = INPUTS.get(use, ('', ''))
        if use == 'colour' and model == 'MLM_Unlit':
            name = 'EmissiveColor'
        taken = next((q for q in props if q.name == name), None)
        if name and not (taken and _target(d, taken)):
            if taken:
                props.remove(taken)
            props.append(wire(d, name, kind, found.pop(0), 'RGB'))
        rest += found
    if rest:
        # The lighting model of the material does not read this input.
        name, kind = ('AnisotropicDirection', 'VectorMaterialInput') if model == 'MLM_Custom' else ('CustomLighting', 'ColorMaterialInput')
        node = rest[0]
        for n, i in enumerate(rest[1:]):
            node = add('MaterialExpressionAdd', [wire(d, 'A', 'ExpressionInput', node, 'RGB'), wire(d, 'B', 'ExpressionInput', i, 'RGB'),
                                                 _number('MaterialExpressionEditorX', 200), _number('MaterialExpressionEditorY', 700 + 110 * n)])
        props[:] = [q for q in props if q.name != name] + [wire(d, name, kind, node, 'RGB')]
    text = NOTE.encode('latin-1') + b'\0'
    note = add('MaterialExpressionComment', [_number('MaterialExpressionEditorX', 420), _number('MaterialExpressionEditorY', -170),
                                             _number('SizeX', 700), _number('SizeY', 90),
                                             Prop('Text', 'StrProperty', 0, struct.pack('<i', len(text)) + text)])
    props[:] = [q for q in props if q.name != 'EditorComments'] + [Prop('EditorComments', 'ArrayProperty', 0, struct.pack('<ii', 1, note))]
    return layers
