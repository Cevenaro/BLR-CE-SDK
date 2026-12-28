"""Compares every placed mesh and light of the game maps with the level text that the SDK writes.

    python tools/check_levels.py --home "<editor>/SDK" [--game 3.02|1.40] [map ...]

A wrong result means that an opened map does not match the original."""
import argparse
import collections
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'backend'))
from blrsdk import leveltext
from blrsdk.assets import AssetError
from blrsdk.service import Service

ACTOR = re.compile(r'      Begin Actor .*?\r\n      End Actor', re.S)
COMPONENT = re.compile(r"\r\n         (?:StaticMesh|Light)Component=\w+'(\w+)'")
PLACE = re.compile(r'\r\n         (Location|Rotation|DrawScale3D)=([^\r]*)')
INNER = re.compile(r'\r\n            Rotation=([^\r]*)')
LIMIT = 0.004       # for one axis of the matrix, or 0.2 units of the position


def times(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)] for r in range(4)]


def matrix(place=(0, 0, 0), turn=(0, 0, 0), size=(1, 1, 1)):
    p, y, r = (v * math.pi / 32768 for v in turn)
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(r), math.cos(r)
    rows = ((cp * cy, cp * sy, sp), (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp),
            (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp))
    return [[c * s for c in row] + [0.0] for row, s in zip(rows, size)] + [[*place, 1.0]]


def difference(a, b):
    return max(abs(x - y) / (50 if r == 3 else 1) for r in range(4) for x, y in zip(a[r], b[r]))


def numbers(text):
    return [float(x) for x in re.findall(r'=(-?[\d.]+)', text)]


def expected(p, i):
    """{component: matrix} of a collection in the game file"""
    props, tail = leveltext.parts(p, i)
    q = next((q for q in props if q.name in ('StaticMeshComponents', 'LightComponents')), None)
    out = {}
    for k, r in enumerate(struct.unpack_from('<%di' % struct.unpack_from('<i', q.value)[0], q.value, 4) if q else ()):
        if r > 0:
            own = {x.name: x.value for x in leveltext.level_parts(p, r)[0]}
            read = lambda name, form, default: struct.unpack(form, own[name]) if name in own else default
            scale, = read('Scale', '<f', (1.0,))
            m = matrix(read('Translation', '<3f', (0, 0, 0)), read('Rotation', '<3i', (0, 0, 0)),
                       [s * scale for s in read('Scale3D', '<3f', (1, 1, 1))])
            if len(tail) >= 64 * (k + 1):
                m = times(m, [struct.unpack_from('<4f', tail, 64 * k + 16 * n) for n in range(4)])
            out[r] = m
    return out


def written(text):
    """{component name: [matrix]} of the level text"""
    out = collections.defaultdict(list)
    for a in ACTOR.findall(text):
        name = COMPONENT.search(a)
        if name:
            v = {k: numbers(s) for k, s in PLACE.findall(a)}
            m = matrix(v.get('Location', (0, 0, 0)), v.get('Rotation', (0, 0, 0)), v.get('DrawScale3D', (1, 1, 1)))
            inner = INNER.search(a) if 'LightComponent=' in name[0] else None
            out[name[1]].append(times(matrix(turn=numbers(inner[1])), m) if inner else m)
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('--home', required=True)
    a.add_argument('--game', choices=('3.02', '1.40'), action='append')
    a.add_argument('maps', nargs='*')
    a = a.parse_args()
    service, wrong = Service(a.home, lambda s: None), 0
    for game in a.game or ('3.02', '1.40'):
        side, total = service._sides.get(game, lambda s: None), collections.Counter()
        for row in side.index.packages():
            stem = os.path.splitext(os.path.basename(row['file']))[0]
            if a.maps and stem.lower() not in map(str.lower, a.maps):
                continue
            try:
                p = side.package(row['file'])
            except (AssetError, ValueError, OSError, struct.error):
                continue
            found = [i for i, e in enumerate(p.exports, 1) if p.class_of(e) in (leveltext.MESHES, leveltext.LIGHTS)]
            if not found:
                continue
            got = written(leveltext.LevelText(side, row['file'], lambda p, r: "Object'None'").write())
            for i in found:
                for r, m in expected(p, i).items():
                    kind = 'lights' if 'Light' in p.class_of(p.exports[r - 1]) else 'meshes'
                    name = p.obj_name(r)
                    if name not in got:
                        total[kind + ' left out'] += 1
                    elif min(difference(m, n) for n in got[name]) < LIMIT:
                        total[kind + ' right'] += 1
                    else:
                        total[kind + ' wrong'] += 1
                        wrong += 1
                        print('wrong: %s %s' % (stem, name))
        print(game, ', '.join('%d %s' % (n, k) for k, n in sorted(total.items())))
    return 1 if wrong else 0


if __name__ == '__main__':
    sys.exit(main())
