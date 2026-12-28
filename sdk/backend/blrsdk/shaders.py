"""Gives a finished level of the 3.02 game the shaders that the shader caches of the game lack. The game loads the package
<level>_LOC_INT before the level itself, so the level and the shader caches of the game stay as they are."""
from __future__ import annotations

import os
import shutil
import uuid

from texport import material, port, terrain
from texport.net140 import tag_start
from texport.objport import GraphPort
from texport.shadercache import value_key
from texport.upk import Package

from . import bundle, play
from .assets import FLAGS_302, HEADERS
from .build import BuildError
from .settings import COOKED, Settings
from .validate import embedded_caches

SUFFIX = '_LOC_INT.upk'
FOLDER = 'shaders'
PLATFORMS = ('SM3', 'SM5')
DIRECTX = {'SM3': 'DirectX 9', 'SM5': 'DirectX 11'}
MATERIALS = ('Material', 'DecalMaterial')


def needed(p: Package) -> dict:
    """{path: [shader map keys]} of the materials, the instances with own shaders and the terrains of a level."""
    out = {}
    for i, e in enumerate(p.exports, 1):
        cls = p.class_of(e)
        if cls not in MATERIALS + ('Terrain',) and not cls.startswith('MaterialInstance'):
            continue
        if e.name.startswith('Default__') or e.outer > 0 and p.obj_name(e.outer).startswith('Default__'):
            continue
        end = p.props(e.data, tag_start(p, e.data))[1]
        if cls == 'Terrain':
            keys = [(rid, (), (), (), ()) for rid in [r.id for r in terrain.resources(p, i, e, end)]]
        elif cls in MATERIALS:
            keys = [(material.material_resource_id(p, e.data[end:]), (), (), (), ())]
        else:
            key = material.instance_key(p, e)
            keys = [key] if key else []
        if keys:
            out[p.path_of(i)] = keys
    return out


def environment(s: Settings, progress=print) -> port.Env:
    cfg = s.build_config()
    for game in ('1.40', '3.02'):
        s.game(game)            # raises when the folder is not set
    return port.Env(dict(port.DEFAULTS, live140=cfg['live140'], game302=cfg['cooked302'], target='3.02',
                         cooked302=os.path.join(cfg['live140'], COOKED)), log=progress)


def missing(level: str, env) -> dict:
    """{'SM3': [(key, path, number)], 'SM5': [...]} of the shader maps that a level needs and that neither the 3.02 game
    nor the level has. `number` counts the keys of one object."""
    p = Package.load(level)
    # The game reads the shader cache inside a package only from this version on.
    own = embedded_caches(p) if p.version >= HEADERS['3.02'][0] else {}
    keys = [(key, path, n) for path, ks in needed(p).items() for n, key in enumerate(ks)]
    return {sm: [x for x in keys if not cache.find(x[0]) and not (sm in own and own[sm].find(x[0]))]
            for sm, cache in zip(PLATFORMS, env.target_caches())}


def companion(env, level: str, original: str, out: str, progress=print) -> dict:
    """Writes <level>_LOC_INT.upk into `out` with the shaders that the level lacks, from the 1.40 game. `original`: the
    1.40 file of the level, for materials that have another Id there."""
    stem = os.path.splitext(os.path.basename(level))[0]
    todo = missing(level, env)
    result = {'level': stem, 'missing': {DIRECTX[sm]: len(todo[sm]) for sm in PLATFORMS},
              'objects': sorted({path for sm in PLATFORMS for _, path, _ in todo[sm]}), 'file': '', 'report': []}
    if not any(todo.values()):
        return result
    old = needed(Package.load(original, False)) if original else {}
    d = Package()
    d.folder, d.package_source, d.net_count = 'None', 0x85A70CCF, 0
    d.header, d.version, d.flags = HEADERS['3.02'], HEADERS['3.02'][0], FLAGS_302
    d.guid = uuid.uuid4().bytes
    for sm in PLATFORMS:
        g = GraphPort(env, stem, stem, progress, d)
        for key, path, n in todo[sm]:
            g.keys.append((key, path))
            if n < len(old.get(path, ())) and old[path][n] != key:
                g.filed[value_key(key)] = old[path][n]
        if g.keys:
            g.shader_caches((sm,))
        result['report'] += ['%s %s' % (stem, x) for x in g.report]
    if d.exports:
        d.net_count = len(d.exports)
        d.depends = [[] for _ in d.exports]
        os.makedirs(out, exist_ok=True)
        result['file'] = os.path.join(out, stem + SUFFIX)
        d.save(result['file'])
    return result


def add(s: Settings, name: str, files: list, originals: list, progress=print) -> dict:
    """Writes the companion packages of a 3.02 map into SDK\\shaders\\<map> and copies them into the game folder. `files`:
    the level files of the map. `originals`: those of the same map in 1.40."""
    env, game = environment(s, progress), s.game('3.02')
    if play.is_running(game):
        raise BuildError('Close Blacklight 3.02 first. The game keeps its files open.')
    old = {os.path.splitext(os.path.basename(f))[0].lower(): f for f in originals}
    folder = os.path.join(s.home, FOLDER, name)
    shutil.rmtree(folder, ignore_errors=True)
    levels = []
    for f in files:
        progress('Reading %s' % os.path.basename(f))
        stem = os.path.splitext(os.path.basename(f))[0].lower()
        levels.append(companion(env, f, old.get(stem, ''), os.path.join(folder, os.path.relpath(os.path.dirname(f), game)), progress))
    levels = [x for x in levels if x['objects']]
    out = {'map': name, 'levels': levels, 'installed': 0, 'folder': folder if levels else ''}
    if any(x['file'] for x in levels):
        out['installed'] = bundle.install(os.path.join(folder, 'FoxGame'), game)['installed']
    return out
