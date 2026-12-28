"""The type of every script property, read from the script packages of the editor or of a game."""
from __future__ import annotations

import gzip
import json
import os
import struct

from .upk import Package

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'types.json.gz')
SHORT = {'IntProperty': 'int', 'FloatProperty': 'float', 'BoolProperty': 'bool', 'StrProperty': 'string', 'NameProperty': 'name',
         'DelegateProperty': 'delegate', 'MapProperty': 'map'}
OBJECTS = ('ObjectProperty', 'ComponentProperty', 'ClassProperty', 'InterfaceProperty')
# Struct flags: the engine stores the struct as plain values, always or only in a cooked package.
IMMUTABLE, IMMUTABLE_WHEN_COOKED = 0x20, 0x80
# Property flags of values that the engine does not store: native, transient, deprecated.
NOT_STORED = 0x1000 | 0x2000 | 0x20000000


def _last_ref(p: Package, e) -> int:
    return struct.unpack_from('<i', e.data, len(e.data) - 4)[0]


def _type(p: Package, i: int) -> str:
    e = p.exports[i - 1]
    cls = p.class_of(e)
    if cls in SHORT:
        return SHORT[cls]
    if cls == 'ClassProperty':
        return 'class'
    ref = _last_ref(p, e)
    if not -len(p.imports) <= ref <= len(p.exports):
        ref = 0
    name = p.obj_name(ref) if ref else ''
    if cls == 'ByteProperty':
        return 'enum ' + name if name else 'byte'
    if cls == 'StructProperty':
        return 'struct ' + name
    if cls in OBJECTS:
        return 'object ' + name
    if cls == 'ArrayProperty':
        return 'array ' + (_type(p, ref) if ref > 0 else '')
    return cls


def _members(p: Package, e) -> list:
    """[name, type, array size, flags] of the members of a struct, in the order of the engine."""
    out = []
    at, = struct.unpack_from('<i', e.data, 24)
    while at > 0:
        x, here = p.exports[at - 1], at
        at, dim, flags = struct.unpack_from('<iiI', x.data, 12)
        if p.class_of(x).endswith('Property'):
            out.append([p.obj_name(here), _type(p, here), dim & 0xFFFF, flags])
    return out


def read(files) -> dict:
    """{class or struct: {'super': name, 'props': {property: type}}}. The first file that has a property gives its type.
    A struct that the engine can store as plain values also has 'flags' and 'members'."""
    out = {}
    for f in files:
        p = Package.load(f, bulk=False)
        for i, e in enumerate(p.exports, 1):
            cls = p.class_of(e)
            if cls in ('Class', 'ScriptStruct'):
                own = out.setdefault(p.obj_name(i), {'super': '', 'props': {}})
                own['super'] = own['super'] or (p.obj_name(e.super_ref) if e.super_ref else '')
                if cls == 'ScriptStruct' and 'flags' not in own:
                    script, stored, flags = struct.unpack_from('<iiI', e.data, 40)
                    if not script and not stored and flags & (IMMUTABLE | IMMUTABLE_WHEN_COOKED):
                        own['flags'], own['members'] = flags, _members(p, e)
            elif cls.endswith('Property') and e.outer > 0:
                owner = p.exports[e.outer - 1]
                if p.class_of(owner) in ('Class', 'ScriptStruct'):
                    out.setdefault(p.obj_name(e.outer), {'super': '', 'props': {}})['props'].setdefault(p.obj_name(i), _type(p, i))
    return out


def build(files, path: str = DATA) -> int:
    d = read(files)
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(d, f, separators=(',', ':'), sort_keys=True)
    return len(d)


class Types:
    def __init__(self, path: str = DATA):
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            self.owners = json.load(f)
        self._plain = {}

    def of(self, owner: str, prop: str) -> str:
        """The type of a property of a class or struct, '' when it is unknown."""
        for _ in range(40):
            d = self.owners.get(owner)
            if not d:
                return ''
            if prop in d['props']:
                return d['props'][prop]
            owner = d['super']
        return ''

    def plain(self, name: str, cooked: bool) -> list | None:
        """(name, type, array size) of the members of a struct that a package stores as plain values, the own members
        before those of the parent. None for a struct with property tags."""
        key = (name, cooked)
        if key not in self._plain:
            d, out = self.owners.get(name, {}), None
            if d.get('flags', 0) & (IMMUTABLE | (IMMUTABLE_WHEN_COOKED if cooked else 0)):
                out = []
                while d:
                    out += [tuple(m[:3]) for m in d.get('members', []) if not m[3] & NOT_STORED]
                    d = self.owners.get(d.get('super'), {})
            self._plain[key] = out
        return self._plain[key]

    def is_a(self, cls: str, base: str) -> bool:
        for _ in range(40):
            if cls == base:
                return True
            cls = self.owners.get(cls, {}).get('super', '')
        return False
