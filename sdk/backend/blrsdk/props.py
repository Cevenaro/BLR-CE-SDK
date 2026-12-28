"""Reads the properties of an object into a tree of names, types and values, and writes that tree as text."""
from __future__ import annotations

import struct

from texport.net140 import tag_start
from texport.upk import Package

from texport.types import OBJECTS, Types

# Structs that the engine stores as plain values, without property tags.
BINARY = {
    'Vector': ('f', 'XYZ'), 'Vector2D': ('f', 'XY'), 'Vector4': ('f', 'XYZW'), 'Quat': ('f', 'XYZW'), 'Plane': ('f', 'XYZW'),
    'Rotator': ('i', ('Pitch', 'Yaw', 'Roll')), 'LinearColor': ('f', 'RGBA'), 'Color': ('B', 'BGRA'), 'IntPoint': ('i', 'XY'),
    'TwoVectors': ('f', ('X1', 'Y1', 'Z1', 'X2', 'Y2', 'Z2')),
    'BoxSphereBounds': ('f', ('OriginX', 'OriginY', 'OriginZ', 'ExtentX', 'ExtentY', 'ExtentZ', 'Radius')),
    'Box': ('f', ('MinX', 'MinY', 'MinZ', 'MaxX', 'MaxY', 'MaxZ')),
    'Matrix': ('f', ['%s%s' % (r, c) for r in 'XYZW' for c in 'XYZW']),
}
MAX_ITEMS = 2000


def _num(v):
    return round(v, 6) if isinstance(v, float) else v


class Reader:
    def __init__(self, types: Types | None = None):
        self.types = types or Types()

    def name(self, p: Package, data: bytes, o: int) -> str:
        return p.fname(data, o)[0]

    def ref(self, p: Package, r: int) -> str:
        """Class'Package.Group.Name', the form that the editor uses."""
        if not r or r > len(p.exports) or -r > len(p.imports):
            return 'None'
        cls = p.class_of(p.exports[r - 1]) if r > 0 else p.imports[-r - 1].class_name
        return "%s'%s'" % (cls, p.path_of(r))

    def object(self, p: Package, idx: int) -> dict:
        """{'props': tree, 'native': bytes after the properties} of an export."""
        e = p.exports[idx - 1]
        start = tag_start(p, e.data)
        if start is None:
            return {'props': [], 'native': len(e.data)}
        props, end = p.props(e.data, start)
        return {'props': self.tree(p, props, p.class_of(e)), 'native': len(e.data) - end}

    def tree(self, p: Package, props: list, owner: str) -> list:
        out = []
        for q in props:
            name = q.name if not q.name_num else '%s_%d' % (q.name, q.name_num - 1)
            row = {'name': name + ('[%d]' % q.index if q.index else '')}
            row.update(self.value(p, q, owner))
            out.append(row)
        return out

    def value(self, p: Package, q, owner: str) -> dict:
        t, v = q.type, q.value
        try:
            if t == 'BoolProperty':
                return {'type': 'bool', 'value': q.bool}
            if t == 'IntProperty':
                return {'type': 'int', 'value': struct.unpack('<i', v)[0]}
            if t == 'FloatProperty':
                return {'type': 'float', 'value': _num(struct.unpack('<f', v)[0])}
            if t == 'StrProperty':
                return {'type': 'string', 'value': self._string(v, 0)[0]}
            if t == 'NameProperty':
                return {'type': 'name', 'value': self.name(p, v, 0)}
            if t == 'ByteProperty':
                return {'type': 'enum' if len(v) == 8 else 'byte', 'value': self.name(p, v, 0) if len(v) == 8 else v[0]}
            if t in OBJECTS:
                return {'type': 'object', 'value': self.ref(p, struct.unpack_from('<i', v)[0])}
            if t == 'DelegateProperty':
                return {'type': 'delegate', 'value': self.name(p, v, 4)}
            if t == 'StructProperty':
                return self._struct(p, q.sub, v, 0, len(v))[0]
            if t == 'ArrayProperty':
                return self._array(p, self.types.of(owner, q.name), v)
        except (struct.error, ValueError, IndexError, UnicodeDecodeError):
            pass
        return {'type': t, 'value': '%d bytes' % len(v)}

    @staticmethod
    def _string(v: bytes, o: int) -> tuple:
        n, = struct.unpack_from('<i', v, o)
        o += 4
        if n >= 0:
            return v[o:o + n].rstrip(b'\0').decode('cp1252', 'replace'), o + n
        return v[o:o - 2 * n].decode('utf-16-le').rstrip('\0'), o - 2 * n

    def _struct(self, p: Package, name: str, v: bytes, o: int, end: int) -> tuple:
        """({type, value or items}, offset after the struct)."""
        if name == 'Guid':
            return {'type': name, 'value': v[o:o + 16].hex()}, o + 16
        if name == 'ActorReference':
            return {'type': name, 'value': self.ref(p, struct.unpack_from('<i', v, o)[0])}, o + 20
        if name in BINARY:
            code, fields = BINARY[name]
            size = struct.calcsize('<%d%s' % (len(fields), code))
            vals = struct.unpack_from('<%d%s' % (len(fields), code), v, o)
            # A box has a last byte that tells if it is valid.
            return {'type': name, 'value': '(%s)' % ','.join('%s=%s' % (f, _num(x)) for f, x in zip(fields, vals))}, o + size + (name == 'Box')
        props, o = p.props(v, o)
        if o > end:
            raise ValueError('the struct %s runs past the property' % name)
        return {'type': name, 'items': self.tree(p, props, name)}, o

    def _array(self, p: Package, typ: str, v: bytes) -> dict:
        n, = struct.unpack_from('<i', v)
        inner = typ[6:] if typ.startswith('array ') else ''
        head = {'type': 'array of %s' % (inner or 'unknown'), 'count': n}
        rows, o = [], 4
        for i in range(min(n, MAX_ITEMS)):
            kind = inner.split(' ')[0]
            if kind == 'struct':
                row, o = self._struct(p, inner.split(' ')[1], v, o, len(v))
            elif kind in ('object', 'class', 'int', 'float'):
                x, = struct.unpack_from('<f' if kind == 'float' else '<i', v, o)
                row, o = {'type': kind, 'value': _num(x) if kind in ('int', 'float') else self.ref(p, x)}, o + 4
            elif kind == 'name':
                row, o = {'type': kind, 'value': self.name(p, v, o)}, o + 8
            elif kind == 'string':
                s, o = self._string(v, o)
                row = {'type': kind, 'value': s}
            elif kind in ('byte', 'enum') and n and (len(v) - 4) % n == 0 and (len(v) - 4) // n in (1, 8):
                wide = (len(v) - 4) // n == 8
                row, o = {'type': kind, 'value': self.name(p, v, o) if wide else v[o]}, o + (8 if wide else 1)
            elif kind == 'bool':
                wide = len(v) - 4 == 4 * n
                row, o = {'type': kind, 'value': bool(v[o])}, o + (4 if wide else 1)
            else:
                return dict(head, value='%d elements, %d bytes' % (n, len(v) - 4))
            rows.append(dict(name='[%d]' % i, **row))
        return dict(head, items=rows)


def text(tree: list, indent: str = '   ') -> list:
    """Lines of the tree in the form of the editor's T3D files."""
    out = []
    for r in tree:
        if 'items' in r:
            out.append('%s%s=(  // %s' % (indent, r['name'], r['type']))
            out += text(r['items'], indent + '   ')
            out.append(indent + ')')
        else:
            v = r['value']
            out.append('%s%s=%s' % (indent, r['name'], '"%s"' % v if r['type'] == 'string' else v))
    return out
