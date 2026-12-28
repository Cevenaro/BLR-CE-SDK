"""Copies single assets: from a game into the editor, from one game to the other, and from the editor into a game."""
from __future__ import annotations

import collections
import json
import os
import shutil
import struct
import time
import uuid

from texport.upk import Package

from . import build, bundle, cooker, play, workflow
from .assets import AssetError, AssetPort, BrokenObject, EditorImport, Side
from .bundle import safe_name
from .index import MEMORY, Index
from .settings import COOKED, Settings

RECORD, RESULT = 'imports.json', 'port.json'
HELPER = 'BlrSdkExport'         # the map that makes the cooker compile the chosen assets
BLANK = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'blank.fmap')
TABLES = {'1.40': 'net140.json.gz', '3.02': 'net302.json.gz', 'editor': ''}


class Sides:
    """The two games and the editor. A game without a folder has no side."""

    def __init__(self, settings: Settings, index):
        """`index`: gives the search index of a source."""
        self.settings, self.index, self.sides = settings, index, {}

    def get(self, name: str, progress=print) -> Side:
        folder = self.settings.editor if name == 'editor' else self.settings.game(name)
        db = self.index(name)
        db.refresh(folder, name, progress)
        old = self.sides.get(name)
        if not old or old.folder != folder or old.index is not db:
            old = self.sides[name] = Side(name, folder, db, os.path.join(build.DATA, TABLES[name]) if TABLES[name] else '')
        old.packages.clear()
        old.damaged = {r['file'] for r in db.packages() if r['problem']}
        return old

    def other(self, name: str, progress=print) -> Side | None:
        """The second game. Its shaders fill the gaps of the first game."""
        rest = [t for t in workflow.TARGETS if t != name and not self.settings.problem(t)]
        return self.get(rest[0], progress) if rest else None


def rows(side: Side, chosen: list) -> list:
    """[(file, export index)] of the chosen objects. Each is [file, index], 'Class Package.Path' or 'Package.Path'."""
    out = []
    for x in chosen:
        if not isinstance(x, str):
            out.append((x[0], int(x[1])))
            continue
        cls, _, name = x.rpartition(' ')
        found = side.index.named(name, cls)
        if not found:
            raise AssetError('%s has no %s.' % ('The editor' if side.name == 'editor' else 'Blacklight ' + side.name, x))
        if len({r[2] for r in found}) > 1:
            raise AssetError('%s is the name of more than one object. Write the class in front, such as "%s %s".' % (name, found[0][2], name))
        out.append(found[0][:2])
    return out


def import_objects(s: Settings, sides: Sides, source: str, objects: list, progress=print) -> dict:
    """Copies assets of a game into the content of the editor."""
    src, editor = sides.get(source, progress), sides.get('editor', progress)
    other = sides.other(source, progress)
    job, failed = copy(lambda: EditorImport(src, editor, os.path.join(s.home, RECORD), other, progress), rows(src, objects), progress)
    if job.ports:
        progress('Writing %d packages' % len(job.ports))
    out = job.write()
    sides.index('editor').refresh(s.editor, 'editor', lambda x: None)
    return dict(out, failed=failed, file=', '.join(out['packages']))


def copy(start, objects: list, progress) -> tuple:
    """(the job from `start` with a copy of each [file, index], texts about the objects without a copy)"""
    job, failed, broken, t = start(), [], set(), time.time()
    # Sorted by package: the big packages of the editor load one time only.
    # The package of the first object stays first, because its paths are short in a port.
    name = {tuple(r): job.src.index.name(*r).lower() for r in objects}
    first = name[tuple(objects[0])].split('.')[0] if objects else ''
    objects, n = sorted(objects, key=lambda r: (name[tuple(r)].split('.')[0] != first, name[tuple(r)])), 0
    while n < len(objects):
        file, index = objects[n]
        n += 1
        if (file, index) in broken:
            continue
        try:
            job.add(file, index)
        except BrokenObject as ex:
            # The job holds a part of this object. A new job copies all the others.
            broken.add((file, index))
            failed, job, n = [f for f in failed if f[1]] + [(str(ex), True)], start(), 0
        except AssetError as ex:
            failed.append((str(ex), False))
        if time.time() - t > 2:
            t = time.time()
            progress('Copied %d of %d' % (n, len(objects)))
    return job, [f[0] for f in failed]


def _port(sides: Sides, source: str, target: str, name: str, objects: list, shaders: bool, progress) -> tuple:
    if source == target:
        raise AssetError('Choose two different games.')
    if not objects:
        raise AssetError('Choose one or more objects.')
    src = sides.get(source, progress)
    return _port_from(src, sides.get(target, progress), None, name, rows(src, objects), shaders, progress)


def _port_from(src: Side, dst: Side, other: Side | None, name: str, objects: list, shaders: bool, progress) -> tuple:
    port, failed = copy(lambda: AssetPort(src, dst, safe_name(name), other, progress), objects, progress)
    if not port.counts:
        raise AssetError('Nothing to copy. ' + ' '.join(failed[:3]))
    port.sounds.fix(port.dst, port.root)
    materials = port.shader_state()
    if not shaders:
        port.keys = []
    return port, failed, materials


def _facts(port: AssetPort, failed: list, materials: list) -> dict:
    kept = sorted(p for p, k in port.kept.items() if k)
    return {'name': port.root, 'classes': dict(port.counts.most_common()), 'materials': materials, 'failed': failed,
            'uses': kept, 'report': port.lines()}


def analyse(sides: Sides, source: str, target: str, name: str, objects: list, shaders: bool = True, progress=print) -> dict:
    """What a port would copy. It writes no files."""
    return _facts(*_port(sides, source, target, name, objects, shaders, progress))


def port_folder(s: Settings, name: str, target: str) -> str:
    return os.path.join(s.home, 'ports', name, target)


def port(s: Settings, sides: Sides, source: str, target: str, name: str, objects: list, shaders: bool = True, progress=print) -> dict:
    """Copies assets with everything that they use into one new package for the other game."""
    return _write(s, name, target, *_port(sides, source, target, name, objects, shaders, progress), progress)


def _write(s: Settings, name: str, target: str, made: AssetPort, failed: list, materials: list, progress) -> dict:
    final = port_folder(s, name, target)
    work = final + '.new'
    shutil.rmtree(work, ignore_errors=True)
    tree = os.path.join(work, 'FoxGame')
    out = os.path.join(tree, 'DLC', 'PCConsole', name) if target == '1.40' else os.path.join(tree, 'CookedPCConsole')
    progress('Writing %s for %s' % (name, target))
    files = made.write(out)['files']
    made.sounds.write(os.path.join(tree, 'CookedPCConsole'))
    result = _facts(made, failed, materials)
    return _pack(s, result, name, target, [f for f in files if f.endswith('.upk') and 'GuidCache' not in f], work, final, progress)


def _pack(s: Settings, result: dict, name: str, target: str, packages: list, work: str, final: str, progress) -> dict:
    checked = workflow.check_files(s, target, packages, [os.path.dirname(packages[0])], progress)
    entries = {os.path.relpath(os.path.join(r, f), work).replace('\\', '/'): os.path.join(r, f)
               for r, _, fs in os.walk(work) for f in fs}
    pack = os.path.join(work, '%s-%s.zip' % (name, target))
    bundle.write_zip(pack, entries)
    result = dict(result, target=target, time=time.strftime('%Y-%m-%d %H:%M:%S'), folder=final, tree=os.path.join(final, 'FoxGame'),
                  zip=os.path.join(final, os.path.basename(pack)), files=sorted(entries), problems=checked['problems'],
                  counts=checked['counts'])
    with open(os.path.join(work, RESULT), 'w', encoding='utf-8') as f:
        json.dump(result, f, indent=1)
    shutil.rmtree(final, ignore_errors=True)
    os.makedirs(os.path.dirname(final), exist_ok=True)
    os.replace(work, final)
    progress('%s for %s is ready, with %d problems' % (name, target, len(result['problems'])))
    return result


def export(s: Settings, sides: Sides, assets: list, targets: list, name: str, progress=print) -> dict:
    """Cooks assets of the editor, ['Class Package.Path', ...], and writes them into one new package for each target."""
    targets = [t for t in workflow.TARGETS if t in targets]
    if not targets:
        raise AssetError('Choose 1.40, 3.02 or both.')
    if not assets:
        raise AssetError('Choose one or more assets.')
    for t in targets:
        s.game(t)
    if not name or safe_name(name) != name:
        raise AssetError('Choose a package name with letters, numbers and _ only.')
    editor = sides.get('editor', progress)
    level = os.path.join(build.editor_paths(s.editor)['maps'], HELPER + '.fmap')
    with cooker.only_one(s.home):
        try:
            _helper_map(editor, assets, level)
            progress('Cooking %d assets' % len(assets))
            cooked = build.cook_levels(s.editor, [HELPER], os.path.join(s.home, 'logs', 'cook-export.log'), progress)
        finally:
            if os.path.exists(level):
                os.remove(level)
        file = os.path.relpath(cooked['files'][HELPER], s.editor)
        index = Index(MEMORY)
        index.add(s.editor, file)
        src = Side('the cook', s.editor, index)
        found, failed = [], []
        for a in assets:
            cls, _, path = a.partition(' ')
            at = src.locate(path, cls)
            if at:
                found.append(list(at))
            else:
                failed.append('%s: the cooker left it out. See %s' % (a, cooked['log']))
        if not found:
            raise AssetError(' '.join(failed[:3]))
        out = {'name': name, 'cook_seconds': cooked['seconds'], 'cook_errors': cooked['errors'], 'failed': failed, 'targets': {}}
        for t in targets:
            made, lost, materials = _port_from(src, sides.get(t, progress), sides.other(t, progress), name, found, True, progress)
            out['targets'][t] = _write(s, name, t, made, failed + lost, materials, progress)
    return out


def _helper_map(editor: Side, assets: list, path: str):
    """An empty map that holds a reference to each asset."""
    p, refs = Package.load(BLANK), []
    for a in assets:
        cls, _, name = a.partition(' ')
        at = editor.locate(name, cls)
        if not at:
            raise AssetError('%s is in no saved package of the editor. Save its package first.' % a)
        q, i = editor.package(at[0]), at[1]
        refs.append(p.import_path(*q.class_package_of(i), name, q.outer_classes(i)))
    world = next(e for e in p.exports if p.class_of(e) == 'World')
    # The last part of a World is a list of extra objects that the level keeps loaded.
    world.data = bytes(world.data[:-4]) + struct.pack('<%di' % (len(refs) + 1), len(refs), *refs)
    p.guid = uuid.uuid4().bytes
    p.save(path)


def ports(s: Settings) -> list:
    """The packages of earlier ports and exports."""
    out, base = [], os.path.join(s.home, 'ports')
    for name in sorted(os.listdir(base), key=str.lower) if os.path.isdir(base) else []:
        for t in workflow.TARGETS:
            try:
                with open(os.path.join(base, name, t, RESULT), encoding='utf-8') as f:
                    r = json.load(f)
            except (OSError, ValueError):
                continue
            out.append({'name': name, 'target': t, 'time': r['time'], 'folder': r['folder'], 'problems': len(r['problems']),
                        'classes': r['classes']})
    return out


def install(s: Settings, name: str, target: str) -> dict:
    """Copies the files of a port into the game folder."""
    game, tree = s.game(target), os.path.join(port_folder(s, name, target), 'FoxGame')
    if not os.path.isdir(tree):
        raise AssetError('There is no port %s for %s.' % (name, target))
    if play.is_running(game):
        raise AssetError('Close Blacklight %s first. The game keeps its files open.' % target)
    return bundle.install(tree, game)
