"""Rebuilds the curves of a particle effect. The cook of a game keeps only a table of samples for each value; the effect
editor changes and shows only a distribution object."""
from __future__ import annotations

import struct

from .upk import Package, Prop
from .values import Values

RAW = {'RawDistributionFloat': 1, 'RawDistributionVector': 3}
RANDOM, EXTREME = 2, 3
VECTOR = {1: 'FloatProperty', 2: 'Vector2D', 3: 'Vector', 6: 'TwoVectors'}


def samples(props: list, width: int) -> tuple | None:
    """([(time, values)], random or extreme operation) of a table. The table starts with its two limits."""
    get = {q.name: q.value for q in props}
    table = get.get('LookupTable', bytes(4))
    n, = struct.unpack_from('<i', table)
    if n < 2 + width:
        return None
    op = get.get('Op', b'\1')[0]
    size = width * (2 if get.get('LookupTableNumElements', b'\1')[0] == 2 else 1)
    v = struct.unpack_from('<%df' % (n - 2), table, 12)
    scale, = struct.unpack('<f', get.get('LookupTableTimeScale', bytes(4)))
    start, = struct.unpack('<f', get.get('LookupTableStartTime', bytes(4)))
    out = [(start + k / scale if scale else 0.0, v[k * size:(k + 1) * size]) for k in range((n - 2) // size)]
    return (out if scale else out[:1]), op


def reduce(points: list) -> list:
    """Leaves out the samples that lie on the straight line between two others."""
    keep, start = [points[0]], 0
    while start < len(points) - 1:
        end = start + 1
        while end + 1 < len(points) and all(_on_line(points[start], points[k], points[end + 1]) for k in range(start + 1, end + 1)):
            end += 1
        keep.append(points[end])
        start = end
    return keep


def _on_line(a: tuple, p: tuple, b: tuple) -> bool:
    f = (p[0] - a[0]) / (b[0] - a[0])
    return all(abs(x + (z - x) * f - y) <= 1e-4 * max(1.0, abs(x), abs(z)) for x, y, z in zip(a[1], p[1], b[1]))


def floats(*v) -> bytes:
    return struct.pack('<%df' % len(v), *v)


def distribution(pkg: Package, points: list, op: int, width: int) -> tuple:
    """(class, properties) of the distribution object with these samples."""
    kind = 'Float' if width == 1 else 'Vector'
    size = len(points[0][1])
    value = lambda name, v: Prop(name, 'FloatProperty', 0, floats(*v)) if len(v) == 1 else Prop(name, 'StructProperty', 0, floats(*v), VECTOR[len(v)])
    clean = Prop('bIsDirty', 'BoolProperty', 0, b'', '', False)
    extreme = [Prop('bUseExtremes', 'BoolProperty', 0, b'', '', True)] if op == EXTREME and width == 3 else []
    if all(v == points[0][1] for _, v in points):
        v = points[0][1]
        if size == width:
            return 'Distribution%sConstant' % kind, [value('Constant', v), clean]
        return 'Distribution%sUniform' % kind, [value('Max', v[width:]), value('Min', v[:width])] + extreme + [clean]
    curve = {1: 'InterpCurveFloat', 2: 'InterpCurveVector2D', 3: 'InterpCurveVector', 6: 'InterpCurveTwoVectors'}[size]
    points = reduce(points)
    body = struct.pack('<i', len(points)) + b''.join(
        pkg.write_props([Prop('InVal', 'FloatProperty', 0, floats(t)), value('OutVal', v)]) for t, v in points)
    data = pkg.write_props([Prop('Points', 'ArrayProperty', 0, body)])
    return ('Distribution%s%sCurve' % (kind, 'Constant' if size == width else 'Uniform'),
            [Prop('ConstantCurve', 'StructProperty', 0, data, curve)] + extreme + [clean])


class EffectValues(Values):
    """Values for the editor. `make`: adds an object of a class with these properties and returns its reference."""

    make = None

    def prop(self, owner: str, q: Prop) -> Prop:
        if q.type == 'StructProperty' and q.sub in RAW:
            props = self.src.props(q.value, 0)[0]
            if not any(x.name == 'Distribution' and x.value != bytes(4) for x in props):
                found = samples(props, RAW[q.sub])
                if found:
                    ref = self.make(*distribution(self.dst, *found, RAW[q.sub]))
                    out = [super(EffectValues, self).prop(q.sub, x) for x in props if x.name != 'Distribution']
                    out.append(Prop('Distribution', 'ObjectProperty', 0, struct.pack('<i', ref)))
                    return Prop(q.name, q.type, q.index, self.dst.write_props(out), q.sub, q.bool, q.name_num)
        return super().prop(owner, q)
