"""Navigation meshes of both games and of the editor (NavigationMeshBase exports, navmesh version 43): reads and writes
them byte for byte, removes floor, and checks a mesh. The loader builds everything else from these fields."""
from __future__ import annotations

import collections
import math
import struct

from .upk import Package

IDENTITY = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
CROSS_PYLON = ('FNavMeshCrossPylonEdge', 'FNavMeshDropDownEdge', 'FNavMeshOneWayBackRefEdge')
SPECIAL_MOVE = ('FNavMeshSpecialMoveEdge', 'FNavMeshMantleEdge', 'FNavMeshCoverSlipEdge')
BASE_EDGES = ('FNavMeshEdgeBase', 'FNavMeshBasicOneWayEdge')
# ENavMeshEdgeType
NAVEDGE_NORMAL, NAVEDGE_MANTLE, NAVEDGE_DROPDOWN, NAVEDGE_BACKREF, NAVEDGE_JUMP = 0, 1, 4, 6, 7
NO_SUBPOLY = 0xFFFF


class Reader:
    def __init__(self, data, offset):
        self.d = data
        self.p = offset

    def u(self, fmt):
        v = struct.unpack_from('<' + fmt, self.d, self.p)
        self.p += struct.calcsize('<' + fmt)
        return v if len(v) > 1 else v[0]

    def count(self):
        n = self.u('i')
        if not 0 <= n < 2_000_000:
            raise ValueError('bad count %d at %#x' % (n, self.p - 4))
        return n


class Writer:
    def __init__(self):
        self.b = bytearray()

    def w(self, fmt, *v):
        self.b += struct.pack('<' + fmt, *v)


def read_ref(r):
    """FPolyReference: FActorReference (object, Guid) and a poly id (low word poly, high word sub-poly)."""
    actor = r.u('i')
    guid = r.u('4I')
    pid = r.u('I')
    return {'actor': actor, 'guid': guid, 'poly': pid & 0xFFFF, 'sub': pid >> 16}


def write_ref(w, ref):
    w.w('i', ref['actor'])
    w.w('4I', *ref['guid'])
    w.w('I', ref['poly'] | (ref['sub'] << 16))


def parse(data, offset, size, names):
    """Parses one NavigationMeshBase export. names: the package name table."""
    r = Reader(data, offset)
    mesh = {'net_index': r.u('i'), 'none': r.u('ii')}
    if names[mesh['none'][0]] != 'None':
        raise ValueError('no property terminator')
    mesh['version'], mesh['generation_version'] = r.u('II')
    if mesh['version'] != 43:
        raise ValueError('navmesh version %d' % mesh['version'])
    mesh['verts'] = []
    for _ in range(r.count()):
        pos = r.u('fff')
        polys = [r.u('H') for _ in range(r.count())]
        mesh['verts'].append({'pos': pos, 'polys': polys})
    mesh['storage'] = []
    for _ in range(r.count()):
        off, size_ = r.u('IH')
        name = r.u('ii')
        mesh['storage'].append({'offset': off, 'size': size_, 'name': name, 'cls': names[name[0]]})
    mesh['polys'] = []
    for _ in range(r.count()):
        verts = [r.u('H') for _ in range(r.count())]
        edges = [r.u('H') for _ in range(r.count())]
        poly = {'verts': verts, 'edges': edges, 'center': r.u('fff'), 'normal': r.u('fff'),
                'box': (r.u('fff'), r.u('fff'), r.u('B'))}
        poly['cover'] = [bytes(r.d[r.p + 24 * i:r.p + 24 * i + 24]) for i in range(r.count())]
        r.p += 24 * len(poly['cover'])
        poly['height'] = r.u('f')
        mesh['polys'].append(poly)
    mesh['l2w'] = r.u('16f')
    mesh['w2l'] = r.u('16f')
    mesh['border'] = [r.u('HHH') for _ in range(r.count())]
    mesh['box'] = (r.u('fff'), r.u('fff'), r.u('B'))
    mesh['edges'] = []
    for st in mesh['storage']:
        mesh['edges'].append(read_edge(r, st['cls']))
    if r.p != offset + size:
        raise ValueError('%d bytes left' % (offset + size - r.p))
    return mesh


def read_edge(r, cls):
    e = {'cls': cls}
    e['v0'], e['v1'] = r.u('HH')
    if cls not in BASE_EDGES:
        e['ov0'], e['ov1'] = r.u('HH')
    e['p0'], e['p1'] = r.u('HH')
    e['len'] = r.u('f')
    e['center'] = r.u('fff')
    e['type'], e['group'] = r.u('BB')
    e['perp'] = r.u('fff')
    if cls in BASE_EDGES:
        return e
    if cls not in CROSS_PYLON + SPECIAL_MOVE:
        raise ValueError('unknown edge class ' + cls)
    e['ref0'] = read_ref(r)
    e['ref1'] = read_ref(r)
    e['obstacle_poly'] = r.u('H')
    if cls == 'FNavMeshDropDownEdge':
        e['drop'] = r.u('f')
    elif cls in SPECIAL_MOVE:
        e['rel_actor'] = r.u('i')
        e['rel_guid'] = r.u('4I')
        e['rel_item'] = r.u('i')
        e['dest_base'] = r.u('i')
        e['dest'] = r.u('fff')
        e['move_dir'] = r.u('i')
    return e


def write_edge(w, e):
    cls = e['cls']
    w.w('HH', e['v0'], e['v1'])
    if cls not in BASE_EDGES:
        w.w('HH', e['ov0'], e['ov1'])
    w.w('HH', e['p0'], e['p1'])
    w.w('f', e['len'])
    w.w('3f', *e['center'])
    w.w('BB', e['type'], e['group'])
    w.w('3f', *e['perp'])
    if cls in BASE_EDGES:
        return
    write_ref(w, e['ref0'])
    write_ref(w, e['ref1'])
    w.w('H', e['obstacle_poly'])
    if cls == 'FNavMeshDropDownEdge':
        w.w('f', e['drop'])
    elif cls in SPECIAL_MOVE:
        w.w('i', e['rel_actor'])
        w.w('4I', *e['rel_guid'])
        w.w('i', e['rel_item'])
        w.w('i', e['dest_base'])
        w.w('3f', *e['dest'])
        w.w('i', e['move_dir'])


def serialize(mesh):
    w = Writer()
    w.w('i', mesh['net_index'])
    w.w('ii', *mesh['none'])
    w.w('II', mesh['version'], mesh['generation_version'])
    w.w('i', len(mesh['verts']))
    for v in mesh['verts']:
        w.w('3f', *v['pos'])
        w.w('i', len(v['polys']))
        w.w('%dH' % len(v['polys']), *v['polys'])
    w.w('i', len(mesh['storage']))
    for st in mesh['storage']:
        w.w('IH', st['offset'], st['size'])
        w.w('ii', *st['name'])
    w.w('i', len(mesh['polys']))
    for p in mesh['polys']:
        w.w('i', len(p['verts']))
        w.w('%dH' % len(p['verts']), *p['verts'])
        w.w('i', len(p['edges']))
        w.w('%dH' % len(p['edges']), *p['edges'])
        w.w('3f', *p['center'])
        w.w('3f', *p['normal'])
        w.w('3f', *p['box'][0])
        w.w('3f', *p['box'][1])
        w.w('B', p['box'][2])
        w.w('i', len(p['cover']))
        for c in p['cover']:
            w.b += c
        w.w('f', p['height'])
    w.w('16f', *mesh['l2w'])
    w.w('16f', *mesh['w2l'])
    w.w('i', len(mesh['border']))
    for b in mesh['border']:
        w.w('HHH', *b)
    w.w('3f', *mesh['box'][0])
    w.w('3f', *mesh['box'][1])
    w.w('B', mesh['box'][2])
    for e in mesh['edges']:
        write_edge(w, e)
    return bytes(w.b)


def transform(m: tuple, v: tuple) -> tuple:
    x, y, z = v
    return (x * m[0] + y * m[4] + z * m[8] + m[12], x * m[1] + y * m[5] + z * m[9] + m[13],
            x * m[2] + y * m[6] + z * m[10] + m[14])


# Bytes each edge class takes in the engine's edge buffer. The loader rebuilds the buffer, so only the order matters.
STORAGE_SIZE = {893: {'FNavMeshEdgeBase': 136, 'FNavMeshCrossPylonEdge': 216, 'FNavMeshDropDownEdge': 220,
                      'FNavMeshOneWayBackRefEdge': 216, 'FNavMeshBasicOneWayEdge': 136,
                      'FNavMeshSpecialMoveEdge': 256, 'FNavMeshMantleEdge': 256, 'FNavMeshCoverSlipEdge': 256},
                841: {'FNavMeshEdgeBase': 112, 'FNavMeshCrossPylonEdge': 176, 'FNavMeshDropDownEdge': 180,
                      'FNavMeshOneWayBackRefEdge': 176, 'FNavMeshBasicOneWayEdge': 112,
                      'FNavMeshSpecialMoveEdge': 216, 'FNavMeshMantleEdge': 216, 'FNavMeshCoverSlipEdge': 216}}
# FoxScout.PathSizes radii: an edge carries the radius of the widest pawn that fits through it.
PATH_SIZES = (40.0, 80.0, 120.0, 260.0)
WALL_HEIGHT = 260.0
WALL_POLY_HEIGHT = 200.0
WALL_BOX_BEHIND = 15.0
POLY_BOX_BELOW = 80.0
SIDE_TOLERANCE = 1.0
NO_WALL = 0xFFFF


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def norm(v):
    n = math.sqrt(dot(v, v))
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-9 else (0.0, 0.0, 0.0)


def f32(v):
    return struct.unpack('<f', struct.pack('<f', v))[0]


def vec32(v):
    return tuple(f32(x) for x in v)


def poly_normal(pts):
    """Newell normal of a poly loop."""
    nx = ny = nz = 0.0
    for i, a in enumerate(pts):
        b = pts[(i + 1) % len(pts)]
        nx += (a[1] - b[1]) * (a[2] + b[2])
        ny += (a[2] - b[2]) * (a[0] + b[0])
        nz += (a[0] - b[0]) * (a[1] + b[1])
    n = norm((nx, ny, nz))
    return n if n[2] >= 0 else (-n[0], -n[1], -n[2])


def side_overlap(a, b, c, d, tol=SIDE_TOLERANCE):
    """Overlap of side c-d along side a-b in the XY plane: (t0, t1) distances from a, or None."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return None
    ux, uy = dx / length, dy / length
    oc = abs((c[0] - a[0]) * uy - (c[1] - a[1]) * ux)
    od = abs((d[0] - a[0]) * uy - (d[1] - a[1]) * ux)
    if oc > tol or od > tol:
        return None
    tc = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
    td = (d[0] - a[0]) * ux + (d[1] - a[1]) * uy
    t0, t1 = max(0.0, min(tc, td)), min(length, max(tc, td))
    return (t0, t1) if t1 - t0 > tol else None


class Mesh:
    """One NavigationMeshBase in the parsed form of navmodel, with helpers."""

    def __init__(self, model):
        self.m = model

    @property
    def polys(self):
        return self.m['polys']

    @property
    def edges(self):
        return self.m['edges']

    def pos(self, vi):
        return self.m['verts'][vi]['pos']

    def poly_points(self, pi):
        return [self.pos(v) for v in self.polys[pi]['verts']]

    def sides(self, pi):
        vs = self.polys[pi]['verts']
        return [(vs[i], vs[(i + 1) % len(vs)]) for i in range(len(vs))]


class SideGrid:
    """Finds the poly sides of a mesh that lie along a segment and at its height."""
    CELL = 256.0
    Z_MATCH = 64.0

    def __init__(self, mesh):
        self.mesh = mesh
        self.cells = collections.defaultdict(list)
        for pi in range(len(mesh.polys)):
            for a, b in mesh.sides(pi):
                for key in self.keys(mesh.pos(a), mesh.pos(b)):
                    self.cells[key].append((pi, a, b))

    def keys(self, a, b):
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for gx in range(math.floor((x0 - 2) / self.CELL), math.floor((x1 + 2) / self.CELL) + 1):
            for gy in range(math.floor((y0 - 2) / self.CELL), math.floor((y1 + 2) / self.CELL) + 1):
                yield gx, gy

    def touching(self, c, d):
        return self.touching_points(self.mesh.pos(c), self.mesh.pos(d))

    def touching_points(self, pc, pd):
        mesh = self.mesh
        seen = set()
        for key in self.keys(pc, pd):
            for side in self.cells.get(key, ()):
                if side in seen:
                    continue
                seen.add(side)
                pa, pb = mesh.pos(side[1]), mesh.pos(side[2])
                ov = side_overlap(pa, pb, pc, pd)
                if not ov:
                    continue
                t = (ov[0] + ov[1]) / 2
                length = math.dist(pa[:2], pb[:2])
                za = pa[2] + (pb[2] - pa[2]) * t / length
                lc = math.dist(pc[:2], pd[:2])
                tc = math.dist(pc[:2], (pa[0] + (pb[0] - pa[0]) * t / length, pa[1] + (pb[1] - pa[1]) * t / length))
                zc = pc[2] + (pd[2] - pc[2]) * min(1.0, tc / lc) if lc > 1e-6 else pc[2]
                if abs(za - zc) <= self.Z_MATCH:
                    yield side


class PylonSet:
    """Every Pylon of a package with its walk mesh and its obstacle (wall) mesh. Edits keep each mesh consistent: poly and
    vertex lists, edges in both polys, references from other pylons, border segments, walls and bounds."""

    def __init__(self, pkg: Package):
        self.pkg = pkg
        self.size_of = STORAGE_SIZE[841 if pkg.version <= 841 else 893]
        self.pylons = collections.OrderedDict()
        for i, e in enumerate(pkg.exports, 1):
            if pkg.class_of(e) != 'Pylon' or e.name.startswith('Default__'):
                continue
            walk, obstacle = struct.unpack_from('<ii', e.data, len(e.data) - 8)
            if not walk or not obstacle:
                continue
            self.pylons[i] = {'name': pkg.path_of(i).rpartition('.')[2],
                              'walk_export': walk, 'obstacle_export': obstacle,
                              'walk': Mesh(self.load(walk)), 'obstacle': Mesh(self.load(obstacle))}
        self.changed = set()

    def load(self, index: int) -> dict:
        e = self.pkg.exports[index - 1]
        if self.pkg.class_of(e) != 'NavigationMeshBase':
            raise ValueError('%s: no mesh references at the end of the export' % e.name)
        return parse(e.data, 0, len(e.data), [n[0] for n in self.pkg.names])


    def delete_edges(self, doomed):
        """doomed: {pylon index: set of edge indices}. Removes the edges from their meshes and from the polys'
        edge lists. Returns {pylon index: old edge index -> new index}."""
        maps = {}
        for idx, gone in doomed.items():
            if not gone:
                continue
            mesh = self.pylons[idx]['walk']
            remap = {}
            kept = []
            kept_storage = []
            for i, e in enumerate(mesh.edges):
                if i in gone:
                    continue
                remap[i] = len(kept)
                kept.append(e)
                kept_storage.append(mesh.m['storage'][i])
            mesh.m['edges'] = kept
            mesh.m['storage'] = kept_storage
            for poly in mesh.polys:
                poly['edges'] = [remap[i] for i in poly['edges'] if i in remap]
            maps[idx] = remap
            self.changed.add(idx)
        return maps

    def edges_touching(self, idx, polys):
        """Edges anywhere in the set that touch the given polys of pylon idx: {pylon: set of edge indices}."""
        out = collections.defaultdict(set)
        for other, p in self.pylons.items():
            for i, e in enumerate(p['walk'].edges):
                if e['cls'] in BASE_EDGES:
                    if other == idx and (e['p0'] in polys or e['p1'] in polys):
                        out[other].add(i)
                    continue
                for ref in (e['ref0'], e['ref1']):
                    if ref['actor'] == idx and ref['poly'] in polys:
                        out[other].add(i)
        return out

    def delete_polys(self, idx, polys, forced_border=()):
        """Removes polys from the walk mesh of pylon idx with every edge that touches them, and the walls that stand
        on their sides. A side of a kept poly that faced a removed poly becomes border and gets a wall.
        forced_border: (poly, vert, vert) sides that become border too."""
        polys = set(polys)
        p = self.pylons[idx]
        mesh, obstacle = p['walk'], p['obstacle']
        self.delete_edges(self.edges_touching(idx, polys))
        grid = SideGrid(mesh)
        new_border = set(forced_border)
        for g in polys:
            for c, d in mesh.sides(g):
                for pi, a, b in grid.touching(c, d):
                    if pi in polys or (pi, a, b) in new_border:
                        continue
                    if not any(q not in polys and q != pi for q, _, _ in grid.touching(a, b)):
                        new_border.add((pi, a, b))
        # A wall belongs to the polys whose side it stands on; it goes when all of them go.
        kept_walls = []
        for wi, wall in enumerate(obstacle.polys):
            pts = [obstacle.pos(v) for v in wall['verts']]
            owners = {q for q, _, _ in grid.touching_points(pts[1], pts[2])}
            if not owners or owners - polys:
                kept_walls.append(wi)
        have = set((b[2], b[0], b[1]) for b in mesh.m['border'])
        border = [tuple(b) for b in mesh.m['border'] if b[2] not in polys]
        added = [(a, b, pi) for pi, a, b in sorted(new_border) if (pi, a, b) not in have and pi not in polys]
        new_walls = [(self.wall_for(mesh, a, b, pi), WALL_POLY_HEIGHT) for a, b, pi in added]
        border += added
        self.renumber(idx, polys)
        poly_map, vert_map = self._last_poly_map, self._last_vert_map
        mesh.m['border'] = [(vert_map[a], vert_map[b], poly_map[pi]) for a, b, pi in border]
        self.replace_walls(idx, kept_walls, new_walls)
        self.changed.add(idx)
        return len(added), len(obstacle.polys)

    def renumber(self, idx, removed):
        """Drops removed polys and every vertex no poly or edge uses from pylon idx, and remaps all references."""
        mesh = self.pylons[idx]['walk']
        poly_map = {}
        kept = []
        for i, poly in enumerate(mesh.polys):
            if i not in removed:
                poly_map[i] = len(kept)
                kept.append(poly)
        used = set()
        for poly in kept:
            used.update(poly['verts'])
        for e in mesh.edges:
            used.update((e['v0'], e['v1']))
            if e['cls'] not in BASE_EDGES and e['ref1']['actor'] == idx:
                used.update((e['ov0'], e['ov1']))
        for other, p in self.pylons.items():
            if other == idx:
                continue
            for e in p['walk'].edges:
                if e['cls'] not in BASE_EDGES and e['ref1']['actor'] == idx:
                    used.update((e['ov0'], e['ov1']))
        vert_map = {}
        verts = []
        for i, v in enumerate(mesh.m['verts']):
            if i in used:
                vert_map[i] = len(verts)
                verts.append(v)
        for v in verts:
            v['polys'] = [poly_map[q] for q in v['polys'] if q in poly_map]
        for poly in kept:
            poly['verts'] = [vert_map[v] for v in poly['verts']]
        for e in mesh.edges:
            e['v0'], e['v1'] = vert_map[e['v0']], vert_map[e['v1']]
            if e['cls'] in BASE_EDGES:
                e['p0'], e['p1'] = poly_map[e['p0']], poly_map[e['p1']]
            else:
                e['ref0']['poly'] = poly_map[e['ref0']['poly']]
                if e['ref1']['actor'] == idx:
                    e['ref1']['poly'] = poly_map[e['ref1']['poly']]
                    e['ov0'], e['ov1'] = vert_map[e['ov0']], vert_map[e['ov1']]
        for other, p in self.pylons.items():
            if other == idx:
                continue
            touched = False
            for e in p['walk'].edges:
                if e['cls'] in BASE_EDGES or e['ref1']['actor'] != idx:
                    continue
                e['ref1']['poly'] = poly_map[e['ref1']['poly']]
                e['ov0'], e['ov1'] = vert_map[e['ov0']], vert_map[e['ov1']]
                touched = True
            if touched:
                self.changed.add(other)
        mesh.m['polys'] = kept
        mesh.m['verts'] = verts
        self._last_poly_map = poly_map
        self._last_vert_map = vert_map

    def replace_walls(self, idx, kept, new_walls):
        """Rebuilds the obstacle mesh of pylon idx from the old walls listed in kept and the new walls, and points
        the cross-pylon edges at the new wall indices."""
        p = self.pylons[idx]
        walk, obstacle = p['walk'], p['obstacle']
        walls = [([obstacle.pos(v) for v in obstacle.polys[wi]['verts']], obstacle.polys[wi]) for wi in kept]
        wall_map = {wi: n for n, wi in enumerate(kept)}
        self.write_walls(obstacle, walls + [(pts, height) for pts, height in new_walls])
        for e in walk.edges:
            if e['cls'] not in BASE_EDGES and e['obstacle_poly'] != NO_WALL:
                e['obstacle_poly'] = wall_map.get(e['obstacle_poly'], NO_WALL)

    def wall_for(self, walk, a, b, pi):
        pa, pb = walk.pos(a), walk.pos(b)
        return [(pb[0], pb[1], pb[2] + WALL_HEIGHT), pb, pa, (pa[0], pa[1], pa[2] + WALL_HEIGHT)]

    def write_walls(self, obstacle, walls):
        """walls: [(points, old wall poly or new poly height)]."""
        verts = []
        at = {}
        polys = []
        for pts, height in walls:
            ids = []
            for pt in pts:
                key = vec32(pt)
                if key not in at:
                    at[key] = len(verts)
                    verts.append({'pos': key, 'polys': []})
                ids.append(at[key])
            for i in ids:
                verts[i]['polys'].append(len(polys))
            if isinstance(height, dict):
                kept = dict(height)
                kept['verts'] = ids
                polys.append(kept)
            else:
                polys.append(self.wall_poly(pts, ids, height))
        obstacle.m['verts'] = verts
        obstacle.m['polys'] = polys
        obstacle.m['box'] = self.union_box(polys)

    @staticmethod
    def wall_poly(pts, ids, height):
        n = norm(cross(sub(pts[1], pts[0]), sub(pts[2], pts[1])))
        n = vec32((n[0], n[1], 0.0))
        lo = [min(p[i] for p in pts) for i in range(3)]
        hi = [max(p[i] for p in pts) for i in range(3)]
        for i in range(3):
            ext = n[i] * height
            back = -n[i] * WALL_BOX_BEHIND
            lo[i] += min(0.0, ext, back)
            hi[i] += max(0.0, ext, back)
        centre = tuple(sum(p[i] for p in pts) / len(pts) for i in range(3))
        return {'verts': ids, 'edges': [], 'center': vec32(centre), 'normal': n,
                'box': (vec32(lo), vec32(hi), 1), 'cover': [], 'height': f32(height)}

    @staticmethod
    def union_box(polys):
        if not polys:
            return ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0)
        lo = tuple(min(q['box'][0][i] for q in polys) for i in range(3))
        hi = tuple(max(q['box'][1][i] for q in polys) for i in range(3))
        return (lo, hi, 1)

    def finish(self, idx):
        """Recomputes the storage list and the mesh box of a changed walk mesh."""
        mesh = self.pylons[idx]['walk']
        storage = []
        offset = 0
        name_of = {s['cls']: s['name'] for s in mesh.m['storage'] if s['name'] is not None}
        for e in mesh.edges:
            size = self.size_of[e['cls']]
            storage.append({'offset': offset, 'size': size, 'name': name_of.get(e['cls']) or self.fname(e['cls']),
                            'cls': e['cls']})
            offset += size
        mesh.m['storage'] = storage
        mesh.m['box'] = self.union_box(mesh.polys)

    def fname(self, s: str) -> tuple:
        return struct.unpack('<ii', self.pkg.name_ref(s))

    def store(self):
        """Puts the changed meshes into the package."""
        for idx in sorted(self.changed):
            self.finish(idx)
            p = self.pylons[idx]
            self.pkg.exports[p['walk_export'] - 1].data = serialize(p['walk'].m)
            self.pkg.exports[p['obstacle_export'] - 1].data = serialize(p['obstacle'].m)


# A walk link follows a shared side with at most this step. A pawn jumps about 150 up, and a gap jump must stay short,
# because a jump fires anywhere in its polygon.
STEP, JUMP_UP, REACH = 35.0, 140.0, 150.0
TAKE_OFF, LANDING, LINK_WIDTH = 60.0, 48.0, 80.0
NO_GUID = (0, 0, 0, 0)


class NoLink(ValueError):
    """The two polygons do not fit together."""


def height_at(pts: list, x: float, y: float) -> float:
    nx, ny, nz = poly_normal(pts)
    return pts[0][2] - ((x - pts[0][0]) * nx + (y - pts[0][1]) * ny) / nz if abs(nz) > .01 else pts[0][2]


def inside(pts: list, x: float, y: float) -> bool:
    on = False
    for (x0, y0, _), (x1, y1, _) in zip(pts, pts[1:] + pts[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            on = not on
    return on


def _nearest(pts: list, x: float, y: float) -> tuple:
    """The point of a polygon that is nearest to (x, y), from above."""
    if inside(pts, x, y):
        return x, y
    best = None
    for (x0, y0, _), (x1, y1, _) in zip(pts, pts[1:] + pts[:1]):
        d = (x1 - x0) ** 2 + (y1 - y0) ** 2
        t = max(0.0, min(1.0, ((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / d)) if d else 0.0
        q = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
        if best is None or math.dist(q, (x, y)) < math.dist(best, (x, y)):
            best = q
    return best


def _new_verts(mesh: Mesh, *points) -> list:
    first = len(mesh.m['verts'])
    mesh.m['verts'] += [{'pos': vec32(p), 'polys': []} for p in points]
    return list(range(first, len(mesh.m['verts'])))


def _turn(target: Mesh, poly: int, a: tuple, b: tuple, towards: bool) -> tuple:
    """The two points in the order that makes the edge normal point into the polygon, or away from it, and that normal."""
    q = target.polys[poly]
    for _ in range(2):
        perp = norm(cross(q['normal'], norm(sub(b, a))))
        mid = tuple((x + y) / 2 for x, y in zip(a, b))
        if (dot(perp, sub(q['center'], mid)) >= 0) == towards:
            break
        a, b = b, a
    return a, b, perp


def _put(ps: PylonSet, idx: int, poly: int, edge: dict):
    mesh = ps.pylons[idx]['walk']
    mesh.polys[poly]['edges'].append(len(mesh.edges))
    mesh.edges.append(edge)
    mesh.m['storage'].append({'offset': 0, 'size': 0, 'name': None, 'cls': edge['cls']})
    ps.changed.add(idx)


def _ref(idx: int, poly: int) -> dict:
    return {'actor': idx, 'guid': NO_GUID, 'poly': poly, 'sub': NO_SUBPOLY}


def _pair(ps: PylonSet, a: tuple, b: tuple, points: tuple, perp: tuple, cls: str, kind: int, extra: dict, length: float):
    """A one way link from polygon a to polygon b, and the entry in b that points back."""
    here = _new_verts(ps.pylons[a[0]]['walk'], *points)
    there = here if a[0] == b[0] else _new_verts(ps.pylons[b[0]]['walk'], *points)
    centre = vec32(tuple((x + y) / 2 for x, y in zip(*points)))
    flat = norm((perp[0], perp[1], 0.0))
    for own, far, v, ov, c, k, n, more in ((a, b, here, there, cls, kind, perp, extra),
                                           (b, a, there, here, 'FNavMeshOneWayBackRefEdge', NAVEDGE_BACKREF, flat, {})):
        _put(ps, own[0], own[1], dict({
            'cls': c, 'v0': v[0], 'v1': v[1], 'ov0': ov[0], 'ov1': ov[1], 'p0': own[1], 'p1': far[1], 'len': f32(length), 'center': centre,
            'type': k, 'group': 255, 'perp': vec32(n), 'ref0': _ref(*own), 'ref1': _ref(*far), 'obstacle_poly': NO_WALL}, **more))


def _walk(ps: PylonSet, a: tuple, b: tuple) -> bool:
    """A two way link along a side that both polygons share."""
    ma, mb = ps.pylons[a[0]]['walk'], ps.pylons[b[0]]['walk']
    best = None
    for s0, s1 in ma.sides(a[1]):
        pa, pb = ma.pos(s0), ma.pos(s1)
        for t0, t1 in mb.sides(b[1]):
            over = side_overlap(pa, pb, mb.pos(t0), mb.pos(t1))
            if not over or over[1] - over[0] < 8:
                continue
            length = math.dist(pa[:2], pb[:2])
            ends = [tuple(pa[i] + (pb[i] - pa[i]) * t / length for i in range(3)) for t in over]
            step = max(abs(height_at(mb.poly_points(b[1]), *e[:2]) - e[2]) for e in ends)
            if step <= STEP and (best is None or over[1] - over[0] > best[0]):
                best = over[1] - over[0], ends
    if not best:
        return False
    if a[0] != b[0]:
        raise NoLink('The two polygons belong to different pylons. Only a drop can connect them.')
    p0, p1, perp = _turn(mb, b[1], *best[1], True)
    v0, v1 = _new_verts(ma, p0, p1)
    edge = {'cls': 'FNavMeshEdgeBase', 'v0': v0, 'v1': v1, 'p0': a[1], 'p1': b[1], 'len': f32(PATH_SIZES[0]),
            'center': vec32(tuple((x + y) / 2 for x, y in zip(p0, p1))), 'type': NAVEDGE_NORMAL, 'group': 1, 'perp': vec32(perp)}
    _put(ps, a[0], a[1], edge)
    mb.polys[b[1]]['edges'].append(len(mb.edges) - 1)
    _open(ps, a[0], (a[1], b[1]), p0, p1)
    return True


def _open(ps: PylonSet, idx: int, polys: tuple, p0: tuple, p1: tuple):
    """Removes the border and the walls on a new walk link. A wall that is mostly beside the link stays."""
    mesh, obstacle = ps.pylons[idx]['walk'], ps.pylons[idx]['obstacle']

    def covered(a, b):
        over = side_overlap(a, b, p0, p1)
        return over and abs((a[2] + b[2]) / 2 - (p0[2] + p1[2]) / 2) < SideGrid.Z_MATCH and over[1] - over[0] > .5 * math.dist(a[:2], b[:2])
    mesh.m['border'] = [x for x in mesh.m['border'] if x[2] not in polys or not covered(mesh.pos(x[0]), mesh.pos(x[1]))]
    keep = [i for i, w in enumerate(obstacle.polys) if len(w['verts']) < 3 or not covered(obstacle.pos(w['verts'][1]), obstacle.pos(w['verts'][2]))]
    if len(keep) < len(obstacle.polys):
        ps.replace_walls(idx, keep, [])


def connect(ps: PylonSet, a: tuple, b: tuple) -> str:
    """Links two polygons, (pylon, polygon) each, so that a bot can go from one to the other. Two polygons with a shared side
    get a walk link. A higher one gets a drop, and a jump back up when the height allows it. A gap gets a jump each way."""
    for idx, _ in (a, b):
        if ps.pylons[idx]['walk'].m['l2w'] != IDENTITY:
            raise NoLink('This pylon turns or moves. The SDK does not connect its floor.')
    if a == b:
        raise NoLink('Choose two different polygons.')
    if _walk(ps, a, b):
        return 'walk'
    pa, pb = (ps.pylons[i]['walk'].poly_points(q) for i, q in (a, b))
    best = None
    # The side of one polygon that is nearest to the other polygon. The higher polygon gives the side.
    for hi, lo, ph, pl in ((a, b, pa, pb), (b, a, pb, pa)):
        for q0, q1 in zip(ph, ph[1:] + ph[:1]):
            length = math.dist(q0[:2], q1[:2])
            for k in range(1, 20):
                p = tuple(q0[i] + (q1[i] - q0[i]) * k / 20 for i in range(3))
                n = _nearest(pl, *p[:2])
                rise = p[2] - height_at(pl, *n)
                if rise >= -1 and (best is None or math.dist(p[:2], n) < best[0]):
                    best = math.dist(p[:2], n), hi, lo, p, n, rise, tuple((v1 - v0) / (length or 1) for v0, v1 in zip(q0, q1)), length, k
    if not best or best[0] > REACH:
        raise NoLink('The two polygons are %s apart. A link spans at most %d units.' % ('%d units' % best[0] if best else 'too far', REACH))
    gap, hi, lo, p, n, rise, along, length, k = best
    half = min(LINK_WIDTH / 2, length * min(k, 20 - k) / 20)
    side = tuple(tuple(p[i] + along[i] * h for i in range(3)) for h in (-half, half))
    top, low = ps.pylons[hi[0]]['walk'], ps.pylons[lo[0]]['walk']
    out, made = _outward(top, hi[1], side), []
    if rise > STEP:
        q0, q1, perp = _turn(top, hi[1], *side, False)
        _pair(ps, hi, lo, (q0, q1), perp, 'FNavMeshDropDownEdge', NAVEDGE_DROPDOWN, {'drop': 0.0}, math.dist(q0, q1))
        made.append('drop')
    if rise <= JUMP_UP:
        if hi[0] != lo[0]:
            if made:
                return made[0]
            raise NoLink('The two polygons belong to different pylons. Only a drop can connect them.')
        ways = [(lo, hi, n, p, -1)] + ([] if made else [(hi, lo, p, n, 1)])
        for start, end, leave, land, way in ways:
            sp, ep = (ps.pylons[x[0]]['walk'].poly_points(x[1]) for x in (start, end))
            back = tuple(leave[i] - way * out[i] * (TAKE_OFF if rise > STEP else 20.0) for i in range(2))
            back = back if inside(sp, *back) else _nearest(sp, *back)
            goal = tuple(land[i] + way * out[i] * LANDING for i in range(2))
            goal = goal if inside(ep, *goal) else tuple((g + c) / 2 for g, c in zip(_nearest(ep, *goal), ps.pylons[end[0]]['walk'].polys[end[1]]['center']))
            line = [(back[0] + along[0] * h, back[1] + along[1] * h) for h in (-half, half)]
            points = [(x, y, height_at(sp, x, y)) for x, y in line]
            q0, q1, perp = _turn(ps.pylons[end[0]]['walk'], end[1], *points, True)
            dest = vec32((goal[0], goal[1], height_at(ep, *goal)))
            _pair(ps, start, end, (q0, q1), perp, 'FNavMeshSpecialMoveEdge', NAVEDGE_JUMP,
                  {'rel_actor': 0, 'rel_guid': NO_GUID, 'rel_item': 0, 'dest_base': 0, 'dest': dest, 'move_dir': 1}, PATH_SIZES[0])
        made.append('jump')
    if not made:
        raise NoLink('The two polygons do not fit together.')
    return ' and '.join(made)


def _outward(mesh: Mesh, poly: int, side: tuple) -> tuple:
    """The flat direction from a polygon out over one of its sides."""
    (x0, y0, _), (x1, y1, _) = side
    d = math.hypot(x1 - x0, y1 - y0) or 1.0
    out = (y1 - y0) / d, (x0 - x1) / d
    c = mesh.polys[poly]['center']
    return out if out[0] * (c[0] - x0) + out[1] * (c[1] - y0) < 0 else (-out[0], -out[1])


def reach(pylon_set) -> tuple:
    """Two sets of (pylon, poly) nodes: those a bot can reach from the main two-way island, and those with a way to it. A
    drop-down leads only down and a special move only from its first poly to its second."""
    forward = collections.defaultdict(set)
    backward = collections.defaultdict(set)
    for idx, p in pylon_set.pylons.items():
        for e in p['walk'].edges:
            if e['len'] <= 0.0 or e['cls'] == 'FNavMeshOneWayBackRefEdge':
                continue
            if e['cls'] in BASE_EDGES:
                a, b = (idx, e['p0']), (idx, e['p1'])
            else:
                a, b = (e['ref0']['actor'], e['ref0']['poly']), (e['ref1']['actor'], e['ref1']['poly'])
            pairs = [(a, b)]
            if e['cls'] != 'FNavMeshDropDownEdge' and e['cls'] not in SPECIAL_MOVE:
                pairs.append((b, a))
            for x, y in pairs:
                forward[x].add(y)
                backward[y].add(x)
    isl, _ = islands(pylon_set, include_one_way=False)
    main = {n for n, i in isl.items() if i == 0}

    def walk(graph):
        seen = set(main)
        stack = list(main)
        while stack:
            for y in graph[stack.pop()]:
                if y not in seen:
                    seen.add(y)
                    stack.append(y)
        return seen
    return walk(forward), walk(backward)


def round_trip(pylon_set) -> set:
    """The (pylon, poly) nodes a bot can reach from the main two-way island and leave again back to it."""
    there, back = reach(pylon_set)
    return there & back


def islands(pylon_set, include_one_way=True):
    """Connected parts over every pylon: {(pylon, poly): island id}, island 0 the largest by area."""
    adj = collections.defaultdict(set)
    nodes = []
    area = {}
    for idx, p in pylon_set.pylons.items():
        mesh = p['walk']
        for pi in range(len(mesh.polys)):
            nodes.append((idx, pi))
            pts = mesh.poly_points(pi)
            a = 0.0
            for i in range(len(pts)):
                x1, y1 = pts[i][0], pts[i][1]
                x2, y2 = pts[(i + 1) % len(pts)][0], pts[(i + 1) % len(pts)][1]
                a += x1 * y2 - x2 * y1
            area[(idx, pi)] = abs(a) / 2
        for e in mesh.edges:
            if e['len'] <= 0.0:
                continue
            if e['cls'] in BASE_EDGES:
                a, b = (idx, e['p0']), (idx, e['p1'])
            elif e['cls'] == 'FNavMeshOneWayBackRefEdge':
                continue
            else:
                a, b = (e['ref0']['actor'], e['ref0']['poly']), (e['ref1']['actor'], e['ref1']['poly'])
                if e['cls'] == 'FNavMeshDropDownEdge' and not include_one_way:
                    continue
            adj[a].add(b)
            adj[b].add(a)
    comp = {}
    groups = []
    for n in nodes:
        if n in comp:
            continue
        stack = [n]
        comp[n] = len(groups)
        members = []
        while stack:
            x = stack.pop()
            members.append(x)
            for y in adj[x]:
                if y not in comp:
                    comp[y] = comp[n]
                    stack.append(y)
        groups.append(members)
    order = sorted(range(len(groups)), key=lambda g: -sum(area[n] for n in groups[g]))
    rank = {g: r for r, g in enumerate(order)}
    return {n: rank[g] for n, g in comp.items()}, area


# Shipped meshes already show these; an edit must not add more of them.
TOLERATED = ('vert outside the poly box', 'cross edge verts differ from the other mesh', 'more walls than border segments')


def check(ps):
    """Returns {problem kind: [messages]}."""
    errors = collections.defaultdict(list)

    def bad(msg, kind=None):
        errors[kind or msg.split(': ', 1)[-1]].append(msg)

    for idx, p in ps.pylons.items():
        name = p['name']
        walk, obstacle = p['walk'], p['obstacle']
        nv, npoly, ne = len(walk.m['verts']), len(walk.polys), len(walk.edges)
        if nv > 0xFFFF or npoly > 0xFFFF or ne > 0xFFFF:
            bad('%s: %d verts, %d polys, %d edges: over the WORD limit' % (name, nv, npoly, ne))
        if len(walk.m['storage']) != ne:
            bad('%s: storage list %d, edges %d' % (name, len(walk.m['storage']), ne))
        lists = [set() for _ in range(nv)]
        for pi, poly in enumerate(walk.polys):
            if len(poly['verts']) < 3:
                bad('%s: poly %d has %d verts' % (name, pi, len(poly['verts'])))
            for v in poly['verts']:
                if v >= nv:
                    bad('%s: poly %d vert %d out of range' % (name, pi, v))
                else:
                    lists[v].add(pi)
            for ei in poly['edges']:
                if ei >= ne:
                    bad('%s: poly %d edge %d out of range' % (name, pi, ei))
            lo, hi, _ = poly['box']
            for v in poly['verts']:
                if v < nv:
                    x = walk.pos(v)
                    if any(x[i] < lo[i] - 0.5 or x[i] > hi[i] + 0.5 for i in range(3)):
                        bad('%s: poly %d vert %d' % (name, pi, v), 'vert outside the poly box')
                        break
            if poly['height'] <= 0:
                bad('%s: poly %d height %.1f' % (name, pi, poly['height']))
        for vi, v in enumerate(walk.m['verts']):
            if set(v['polys']) != lists[vi]:
                bad('%s: vert %d lists polys %s, polys using it %s' % (name, vi, sorted(v['polys'])[:6], sorted(lists[vi])[:6]))
        for ei, e in enumerate(walk.edges):
            if e['v0'] >= nv or e['v1'] >= nv:
                bad('%s: edge %d vert out of range' % (name, ei))
                continue
            if e['cls'] in BASE_EDGES:
                for pi in (e['p0'], e['p1']):
                    if pi >= npoly:
                        bad('%s: edge %d poly %d out of range' % (name, ei, pi))
                    elif ei not in walk.polys[pi]['edges']:
                        bad('%s: edge %d not listed in poly %d' % (name, ei, pi))
                continue
            r0, r1 = e['ref0'], e['ref1']
            if r0['actor'] != idx:
                bad('%s: cross edge %d ref0 is pylon %d' % (name, ei, r0['actor']))
            elif r0['poly'] >= npoly:
                bad('%s: cross edge %d ref0 poly out of range' % (name, ei))
            elif ei not in walk.polys[r0['poly']]['edges']:
                bad('%s: cross edge %d not listed in poly %d' % (name, ei, r0['poly']))
            other = ps.pylons.get(r1['actor'])
            if other is None:
                bad('%s: cross edge %d ref1 actor %d is no pylon of this package' % (name, ei, r1['actor']))
                continue
            om = other['walk']
            if r1['poly'] >= len(om.polys):
                bad('%s: cross edge %d ref1 poly %d out of range in %s' % (name, ei, r1['poly'], other['name']))
            if e['ov0'] >= len(om.m['verts']) or e['ov1'] >= len(om.m['verts']):
                bad('%s: cross edge %d other verts out of range in %s' % (name, ei, other['name']))
            elif max(math.dist(walk.pos(e['v0']), om.pos(e['ov0'])), math.dist(walk.pos(e['v1']), om.pos(e['ov1']))) > 1.0:
                if e['cls'] == 'FNavMeshCrossPylonEdge':
                    bad('%s: cross edge %d' % (name, ei), 'cross edge verts differ from the other mesh')
            if e['obstacle_poly'] != NO_WALL and e['obstacle_poly'] >= len(obstacle.polys):
                bad('%s: cross edge %d wall %d out of range' % (name, ei, e['obstacle_poly']))
        if len(walk.m['border']) > len(obstacle.polys):
            bad('%s: %d border segments, %d walls' % (name, len(walk.m['border']), len(obstacle.polys)), 'fewer walls than border segments')
        elif len(walk.m['border']) < len(obstacle.polys):
            bad('%s: %d border segments, %d walls' % (name, len(walk.m['border']), len(obstacle.polys)), 'more walls than border segments')
        for bi, (a, b, pi) in enumerate(walk.m['border']):
            if pi >= npoly or a >= nv or b >= nv:
                bad('%s: border %d out of range' % (name, bi))
                continue
            vs = walk.polys[pi]['verts']
            if a not in vs or b not in vs or vs[(vs.index(a) + 1) % len(vs)] != b:
                bad('%s: border %d is not a side of poly %d' % (name, bi, pi))
        if walk.polys:
            box = PylonSet.union_box(walk.polys)
            if any(abs(box[k][i] - walk.m['box'][k][i]) > 0.01 for k in (0, 1) for i in range(3)):
                bad('%s: mesh box is not the union of the poly boxes' % name)
    return errors


