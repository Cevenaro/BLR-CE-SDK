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
INPUTS = {'colour': ('DiffuseColor', 'ColorMaterialInput'), 'specular': ('SpecularColor', 'ColorMaterialInput'),
          'normal': ('Normal', 'VectorMaterialInput'), 'glow': ('EmissiveColor', 'ColorMaterialInput')}
NOTE = 'The game does not keep the graph of a material. The SDK connected these textures by the names of the parameters. ' \
       'The game shaders draw the material until you change it.'
FLAGS = 0x0007000100000000


def use_of(name: str) -> str:
    found = [(m.start(), use) for use, words in WORDS for m in [re.search(words, name, re.I)] if m]
    return min(found)[1] if found else 'other'


def _number(name: str, value: int) -> Prop:
    return Prop(name, 'IntProperty', 0, struct.pack('<i', value))


def place(cls: str, nth: int) -> list:
    """The place of a node on the canvas: textures next to the material, other parameters in a second column."""
    return [_number('MaterialExpressionEditorX', 420 if 'Texture' in cls else 760), _number('MaterialExpressionEditorY', 170 * nth)]


def _wire(d, name: str, kind: str, node: int, channels: str = '') -> Prop:
    value = [Prop('Expression', 'ObjectProperty', 0, struct.pack('<i', node))]
    if channels:
        value += [_number('Mask', 1)] + [_number('Mask' + c, 1) for c in channels]
    return Prop(name, 'StructProperty', 0, d.write_props(value), kind)


def _target(p, q: Prop) -> int:
    """The node behind an input, 0 for an input without a connection."""
    if q.type != 'StructProperty' or not q.sub.endswith('Input'):
        return 0
    return next((struct.unpack('<i', x.value)[0] for x in p.props(q.value, 0)[0] if x.name == 'Expression'), 0)


def connect(p, j: int, d, props: list, new: dict, add) -> None:
    """Adds connections to `props`, the properties of the copy in `d` of material `j` of `p`. `new`: {source index: index in d}.
    `add(class, props)` puts a node into the material and returns its index."""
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
    free = {}
    for i, (cls, own) in nodes.items():
        name = next((p.fname(q.value, 0)[0] for q in own if q.name == 'ParameterName'), None)
        if 'Texture' in cls and name and i not in seen:
            free.setdefault('other' if 'Cube' in cls else use_of(name), []).append((bool(re.search('detail|tile|_b$|_c$', name, re.I)), i))
    if not free:
        return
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
            props.append(_wire(d, name, kind, new[found.pop(0)], 'RGB'))
        rest += found
    if rest:
        # The lighting model of the material does not read this input.
        name, kind = ('AnisotropicDirection', 'VectorMaterialInput') if model == 'MLM_Custom' else ('CustomLighting', 'ColorMaterialInput')
        node = new[rest[0]]
        for n, i in enumerate(rest[1:]):
            node = add('MaterialExpressionAdd', [_wire(d, 'A', 'ExpressionInput', node, 'RGB'), _wire(d, 'B', 'ExpressionInput', new[i], 'RGB'),
                                                 _number('MaterialExpressionEditorX', 200), _number('MaterialExpressionEditorY', 700 + 110 * n)])
        props[:] = [q for q in props if q.name != name] + [_wire(d, name, kind, node, 'RGB')]
    text = NOTE.encode('latin-1') + b'\0'
    note = add('MaterialExpressionComment', [_number('MaterialExpressionEditorX', 420), _number('MaterialExpressionEditorY', -170),
                                             _number('SizeX', 700), _number('SizeY', 90),
                                             Prop('Text', 'StrProperty', 0, struct.pack('<i', len(text)) + text)])
    props[:] = [q for q in props if q.name != 'EditorComments'] + [Prop('EditorComments', 'ArrayProperty', 0, struct.pack('<ii', 1, note))]
