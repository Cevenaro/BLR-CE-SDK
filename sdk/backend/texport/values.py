"""Moves property values from one package to another. Names and object references get the index of the new package, and a
struct that only a cooked package stores as plain values gets the form of the new package."""
from __future__ import annotations

import struct

from .types import OBJECTS, Types
from .upk import Package, Prop

PKG_COOKED = 8
PROPERTY = {'int': 'IntProperty', 'float': 'FloatProperty', 'bool': 'BoolProperty', 'string': 'StrProperty', 'name': 'NameProperty',
            'byte': 'ByteProperty', 'enum': 'ByteProperty', 'object': 'ObjectProperty', 'class': 'ClassProperty',
            'delegate': 'DelegateProperty', 'struct': 'StructProperty', 'array': 'ArrayProperty'}


class Unread(ValueError):
    pass


class Values:
    def __init__(self, types: Types, src: Package, dst: Package, ref, cooked: bool = True):
        """`ref`: gives the new reference for a reference of `src`. `cooked`: the new package is a cooked one."""
        self.types, self.src, self.dst, self.ref = types, src, dst, ref
        self.src_cooked, self.dst_cooked = bool(src.flags & PKG_COOKED), cooked

    def name(self, v: bytes, o: int) -> bytes:
        i, n = struct.unpack_from('<ii', v, o)
        if not 0 <= i < len(self.src.names):
            raise Unread('bad name index %d' % i)
        return struct.pack('<ii', self.dst.name(self.src.names[i][0]), n)

    def _ref(self, v: bytes, o: int) -> bytes:
        r, = struct.unpack_from('<i', v, o)
        if r > len(self.src.exports) or -r > len(self.src.imports):
            raise Unread('bad object reference %d' % r)
        return struct.pack('<i', self.ref(r))

    def prop(self, owner: str, q: Prop) -> Prop:
        """A tagged property for the new package."""
        t, v = q.type, q.value
        if t == 'NameProperty' or t == 'ByteProperty' and len(v) == 8:
            v = self.name(v, 0)
        elif t in OBJECTS:
            v = self._ref(v, 0) + v[4:]
        elif t == 'DelegateProperty':
            v = self._ref(v, 0) + self.name(v, 4)
        elif t == 'StructProperty':
            v, end = self.item('struct ' + q.sub, v, 0)
            self._whole(end, q)
        elif t == 'ArrayProperty':
            typ = self.types.of(owner, q.name)
            if not typ.startswith('array ') or typ == 'array ':
                if v[:4] != b'\0\0\0\0':
                    raise Unread('the type of the array %s.%s is not known' % (owner, q.name))
            else:
                v, end = self.item(typ, v, 0)
                self._whole(end, q)
        return Prop(q.name, t, q.index, bytes(v), self.dst.names[self.dst.name(q.sub)][0] if q.sub else '', q.bool, q.name_num)

    @staticmethod
    def _whole(end: int, q: Prop):
        if end != len(q.value):
            raise Unread('%s has %d bytes after its value' % (q.name, len(q.value) - end))

    def item(self, typ: str, v: bytes, o: int) -> tuple:
        """(new bytes, offset after the value) of one stored value."""
        kind, _, inner = typ.partition(' ')
        if kind in ('int', 'float'):
            return v[o:o + 4], o + 4
        if kind in ('byte', 'bool'):
            return v[o:o + 1], o + 1
        if kind in ('name', 'enum'):
            return self.name(v, o), o + 8
        if kind in ('object', 'class'):
            return self._ref(v, o), o + 4
        if kind == 'delegate':
            return self._ref(v, o) + self.name(v, o + 4), o + 12
        if kind == 'string':
            n, = struct.unpack_from('<i', v, o)
            end = o + 4 + (n if n >= 0 else -2 * n)
            return v[o:end], end
        if kind == 'array':
            n, = struct.unpack_from('<i', v, o)
            if n < 0 or n > len(v):
                raise Unread('bad array count %d' % n)
            # The stored size tells whether an array of bytes holds enum names.
            if inner.startswith('enum') and o == 0 and len(v) == 4 + n:
                inner = 'byte'
            if inner in ('int', 'float', 'byte', 'bool'):
                end = o + 4 + n * (4 if inner in ('int', 'float') else 1)
                return v[o:end], end
            out, o = [v[o:o + 4]], o + 4
            for _ in range(n):
                b, o = self.item(inner, v, o)
                out.append(b)
            return b''.join(out), o
        if kind == 'struct':
            return self.struct(inner, v, o)
        raise Unread('a value of the type "%s"' % typ)

    def struct(self, name: str, v: bytes, o: int) -> tuple:
        members = self.types.plain(name, self.src_cooked)
        if members is None:
            props, o = self.src.props(v, o)
            return self.dst.write_props([self.prop(name, q) for q in props]), o
        plain = self.types.plain(name, self.dst_cooked) is not None
        out, tags = [], []
        for member, typ, dim in members:
            for i in range(dim):
                b, o = self.item(typ, v, o)
                out.append(b)
                if not plain:
                    kind, _, inner = typ.partition(' ')
                    sub = inner.split(' ')[0] if kind == 'struct' else 'None' if kind == 'byte' else inner if kind == 'enum' else ''
                    tags.append(Prop(member, PROPERTY[kind], i, b if kind != 'bool' else b'', sub, b != b'\0'))
        if o > len(v):
            raise Unread('the struct %s is cut off' % name)
        return b''.join(out) if plain else self.dst.write_props(tags), o
