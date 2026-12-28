"""Shows, checks and repairs the navigation meshes of maps. Bots walk only on this mesh. A repair writes a changed copy of
the file; the server alone needs it, because clients do not use the mesh."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import time

from texport import navmesh
from texport.net140 import tag_start
from texport.upk import Package

from . import bundle
from .build import BuildError, check

FOLDER, RESULT = 'navmesh', 'navmesh.json'
STARTS = {'PlayerStart': 'start', 'FoxPlayerStart_EntryAnim': 'bot start'}
GOALS = {'FoxGameObject_ControlPointContent': 'control point', 'FoxGameObject_HillPointContent': 'hill',
         'FoxGameObject_BombTargetContent': 'bomb target', 'FoxGameObject_SpawnPoint': 'flag',
         'FoxGameObject_EOSPointContent': 'netwar point', 'FoxGameObject_OSPointContent': 'onslaught point'}
# An actor stands above the floor by about half the height of a player.
ABOVE, BELOW = 200.0, 60.0
# The engine takes the nearest floor for a player beside the mesh. An objective can stand on a prop.
NEAR_START, NEAR_GOAL = 48.0, 200.0


def maps(index) -> list:
    """[{file, pylons}] for every map with a navigation mesh."""
    count = {}
    for r in index.search('', ['Pylon'], 10 ** 6, False)['rows']:
        if not os.path.basename(r['file']).lower().startswith('engine.'):
            count[r['file']] = count.get(r['file'], 0) + 1
    return [{'file': f, 'pylons': n} for f, n in sorted(count.items(), key=lambda x: os.path.basename(x[0]).lower())]


def family(index, file: str) -> list:
    """The files with the spawns and objectives of a map: COMP_Nuken_TDM belongs to COMP_Nuken_Pathing."""
    stem = os.path.splitext(os.path.basename(file))[0]
    base = re.sub('_pathing$', '', stem, flags=re.I).lower()
    files = {r['file'] for r in index.search('', list(STARTS) + list(GOALS), 10 ** 6, False)['rows']}
    name = lambda f: os.path.splitext(os.path.basename(f))[0].lower()
    return sorted(f for f in files if name(f) == base or name(f).startswith(base + '_'))


def _points(root: str, files: list) -> list:
    out = []
    for f in files:
        p = Package.load(os.path.join(root, f), bulk=False)
        for i, e in enumerate(p.exports, 1):
            cls = p.class_of(e)
            kind = STARTS.get(cls) or GOALS.get(cls)
            if not kind or e.name.startswith('Default__') or p.path_of(i).count('.') < 2:
                continue
            props = {q.name: q for q in p.props(e.data, tag_start(p, e.data))[0]}
            if 'Location' not in props or 'bEnabled' in props and not props['bEnabled'].bool:
                continue
            out.append({'kind': kind, 'name': p.path_of(i).rpartition('.')[2], 'file': os.path.splitext(os.path.basename(f))[0],
                        'at': [round(v, 1) for v in struct.unpack('<3f', props['Location'].value)]})
    return out


class _Floor:
    """Finds the polygon under a point."""
    CELL = 512.0

    def __init__(self, polys: list):
        self.polys, self.cells = polys, {}
        for n, (_, pts) in enumerate(polys):
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            for gx in range(int(min(xs) // self.CELL), int(max(xs) // self.CELL) + 1):
                for gy in range(int(min(ys) // self.CELL), int(max(ys) // self.CELL) + 1):
                    self.cells.setdefault((gx, gy), []).append(n)

    def under(self, x: float, y: float, z: float):
        best = None
        for n in self.cells.get((int(x // self.CELL), int(y // self.CELL)), ()):
            node, pts = self.polys[n]
            inside = False
            for (x0, y0, _), (x1, y1, _) in zip(pts, pts[1:] + pts[:1]):
                if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
                    inside = not inside
            if not inside:
                continue
            nx, ny, nz = navmesh.poly_normal(pts)
            floor = pts[0][2] - ((x - pts[0][0]) * nx + (y - pts[0][1]) * ny) / nz if abs(nz) > .01 else pts[0][2]
            if -BELOW <= z - floor <= ABOVE and (best is None or abs(z - floor) < best[0]):
                best = abs(z - floor), node
        return best and best[1]

    def near(self, at: list, reach: float):
        """The polygon under a point, or one at the distance `reach` in one of eight directions."""
        x, y, z = at
        turns = [(0, 0)] + [(math.cos(math.pi * k / 4) * r, math.sin(math.pi * k / 4) * r) for r in (reach / 2, reach) for k in range(8)]
        return next((n for n in (self.under(x + dx, y + dy, z) for dx, dy in turns) if n is not None), None)


def _world(mesh) -> list:
    """The corners of every polygon in the space of the map."""
    m = mesh.m['l2w']
    move = (lambda v: v) if m == navmesh.IDENTITY else (lambda v: navmesh.transform(m, v))
    at = [move(v['pos']) for v in mesh.m['verts']]
    return [[at[v] for v in q['verts']] for q in mesh.polys]


def describe(root: str, file: str, files: list) -> dict:
    """What the SDK window draws, and the problems of the mesh. `files`: the files with spawns."""
    ps = navmesh.PylonSet(Package.load(os.path.join(root, file), bulk=False))
    if not any(p['walk'].polys for p in ps.pylons.values()):
        raise BuildError('%s has no navigation mesh. Build the paths in the editor.' % os.path.basename(file))
    isl, area = navmesh.islands(ps, include_one_way=False)
    there, back = navmesh.reach(ps)
    trip = there & back
    numbers = {idx: n for n, idx in enumerate(ps.pylons)}
    polys, flat = [], []
    for idx, p in ps.pylons.items():
        for i, pts in enumerate(_world(p['walk'])):
            node = idx, i
            flat.append((node, pts))
            polys.append([idx, i, 0 if isl[node] == 0 else 1 if node in trip else 3 if node in back else 2, [round(c, 1) for v in pts for c in v]])
    links = []
    for idx, p in ps.pylons.items():
        for e in p['walk'].edges:
            kind = 'drop' if e['cls'] == 'FNavMeshDropDownEdge' else 'jump' if e['cls'] in navmesh.SPECIAL_MOVE else ''
            if kind and e['ref1']['actor'] in ps.pylons:
                c = ps.pylons[e['ref1']['actor']]['walk'].polys[e['ref1']['poly']]['center']
                links.append([kind, [round(v, 1) for v in tuple(e['center']) + tuple(c)]])
    floor, points = _Floor(flat), _points(root, files)
    for q in points:
        node = floor.near(q['at'], NEAR_START if q['kind'] in STARTS.values() else NEAR_GOAL)
        # A bot does not return to its spawn, so a spawn needs only a way out.
        good = back if q['kind'] in STARTS.values() else trip
        q['state'] = 'off' if node is None else 'main' if isl[node] == 0 else 'loose' if node in good else 'trap'
    total, loose = sum(area.values()), sum(a for n, a in area.items() if n not in back)
    starts = [q for q in points if q['kind'] in STARTS.values()]
    report = ['%d %s, %d polygons, %.0f %% of the floor has a way to the main floor' % (len(ps.pylons), 'pylon' if len(ps.pylons) == 1 else 'pylons', len(polys), 100 * (1 - loose / total) if total else 0)]
    bad = sorted((q for q in points if q['state'] in ('off', 'trap')), key=lambda q: (q['file'], q['name']))
    if starts:
        good = sum(q['state'] not in ('off', 'trap') for q in starts)
        report.append('%d of %d spawn points have a way to the main floor' % (good, len(starts)))
    why = {'off': 'no floor of the mesh near', 'trap': 'no way to the main floor'}
    groups = {}
    for q in bad:
        groups.setdefault((q['state'], q['file']), []).append(q['name'])
    report += ['%s %s: %s' % (f, why[s], ', '.join(sorted(names))) for (s, f), names in sorted(groups.items())]
    report += ['Damaged mesh: ' + v[0] for k, v in navmesh.check(ps).items() if k not in navmesh.TOLERATED]
    return {'file': file, 'pylons': [p['name'] for p in ps.pylons.values()], 'polys': polys, 'links': links, 'points': points,
            'report': report, 'order': numbers}


def hints(files: list) -> list:
    """What the author of a map must know about spawns and bots. `files`: the baked files of the map."""
    root, names = os.path.dirname(files[0]), [os.path.basename(f) for f in files]
    out, floor = [], 0
    for n in names:
        p = Package.load(os.path.join(root, n), bulk=False)
        if any(p.class_of(e) == 'Pylon' for e in p.exports) and any(q['walk'].polys for q in navmesh.PylonSet(p).pylons.values()):
            floor += 1
            out += ['%s: %s' % (os.path.splitext(n)[0], line) for line in describe(root, n, names)['report']]
    if not floor:
        out.append('The map has no navigation mesh, so bots do not walk. Place a Pylon, select Build > AI Paths in the editor, and save all levels.')
    if not any(q['kind'] in STARTS.values() for q in _points(root, names)):
        out.append('The map has no enabled PlayerStart, so players do not spawn.')
    return out


def repair(root: str, file: str, remove: list, connect: list, out: str, target: str) -> dict:
    """Writes a copy of `file` and checks it. `remove`: [[pylon, polygon], ...]. `connect`: [[pylon, polygon, pylon,
    polygon], ...], pairs that get a link."""
    if not remove and not connect:
        raise BuildError('Choose floor to remove or to connect first.')
    p = Package.load(os.path.join(root, file))
    ps = navmesh.PylonSet(p)
    for idx, i in [tuple(x) for x in remove] + [tuple(x[k:k + 2]) for x in connect for k in (0, 2)]:
        if idx not in ps.pylons or not 0 <= i < len(ps.pylons[idx]['walk'].polys):
            raise BuildError('%s has no polygon %d in pylon %d.' % (os.path.basename(file), i, idx))
    before = {k: len(v) for k, v in navmesh.check(ps).items()}
    links = []
    for x in connect:
        try:
            links.append(navmesh.connect(ps, tuple(x[:2]), tuple(x[2:])))
        except navmesh.NoLink as ex:
            raise BuildError(str(ex)) from ex
    gone = {}
    for idx, i in remove:
        gone.setdefault(idx, set()).add(i)
    for idx, group in gone.items():
        if len(group) == len(ps.pylons[idx]['walk'].polys):
            raise BuildError('A pylon must keep some floor. Choose less.')
        ps.delete_polys(idx, group)
    ps.store()
    worse = [v[0] for k, v in navmesh.check(ps).items() if k not in navmesh.TOLERATED and len(v) > before.get(k, 0)]
    if worse:
        raise BuildError('The changed mesh has a problem: %s' % '; '.join(worse[:3]))
    stem = os.path.splitext(os.path.basename(file))[0]
    folder = os.path.join(out, stem, target)
    shutil.rmtree(folder, ignore_errors=True)
    path = os.path.join(folder, file.replace('\\', os.sep))
    os.makedirs(os.path.dirname(path))
    p.save(path)
    check(path)
    result = {'name': stem, 'target': target, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'folder': folder, 'file': path,
              'removed': sum(map(len, gone.values())), 'links': links}
    with open(os.path.join(folder, RESULT), 'w', encoding='utf-8') as f:
        json.dump(result, f, indent=1)
    return result


def install(home: str, name: str, target: str, game: str) -> dict:
    folder = os.path.join(home, FOLDER, name, target)
    if not os.path.exists(os.path.join(folder, RESULT)):
        raise BuildError('Save a repaired copy of %s for %s first.' % (name, target))
    return bundle.install(os.path.join(folder, 'FoxGame'), game, replace=True)
