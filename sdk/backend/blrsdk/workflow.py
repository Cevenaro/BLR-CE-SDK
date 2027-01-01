"""The bake of a map from the editor sources to a tested and packed bundle for each game."""
from __future__ import annotations

import collections
import json
import os
import shutil
import time

from texport import port

from . import build, bundle, cooker, modzip, navigation, play, validate
from .settings import COOKED, Settings

TARGETS = ('1.40', '3.02')
RESULT = 'build.json'
DETAILS = 'mod-details.json'        # the last id, name, version and author of a mod zip, next to the bakes of the map


def maps(editor: str) -> list:
    """Every map of the editor with its sublevels."""
    out = []
    for root, dirs, files in os.walk(build.editor_paths(editor)['maps']):
        dirs[:] = sorted(d for d in dirs if d.lower() != 'autosaves')
        own = sorted((f for f in files if f.lower().endswith('.fmap')), key=lambda f: (len(f), f.lower()))
        stems = {os.path.splitext(f)[0].lower() for f in own}
        for f in own:
            stem = os.path.splitext(f)[0]
            parts = stem.lower().split('_')
            if any('_'.join(parts[:k]) in stems for k in range(1, len(parts))):
                continue        # a sublevel
            subs = [os.path.splitext(x)[0] for x in own if x.lower().startswith(stem.lower() + '_')]
            out.append({'name': stem, 'file': os.path.join(root, f), 'sublevels': subs, 'modes': {t: bundle.modes_of(stem, subs, t) for t in TARGETS},
                        'time': max(os.path.getmtime(os.path.join(root, x + '.fmap')) for x in [stem] + subs)})
    return sorted(out, key=lambda m: m['name'].lower())


def folder_of(s: Settings, name: str, target: str = '') -> str:
    return os.path.join(s.home, 'builds', name, target) if target else os.path.join(s.home, 'builds', name)


def last_build(s: Settings, name: str, target: str) -> dict | None:
    folder = folder_of(s, name, target)
    try:
        with open(os.path.join(folder, RESULT), encoding='utf-8') as f:
            b = json.load(f)
    except (OSError, ValueError):
        return None
    # The editor folder can have another place since the bake.
    b['packed'] = {k: v.replace(b['folder'], folder) if isinstance(v, str) else v for k, v in b['packed'].items()}
    b.update(folder=folder, tree=os.path.join(folder, 'FoxGame'))
    return b


def ready_build(s: Settings, name: str, target: str) -> dict:
    """The last bake of a map for a game. Stops when this game cannot use it."""
    b = last_build(s, name, target)
    if not b:
        raise build.BuildError('Bake %s for %s first.' % (name, target))
    if b['target'] != target:
        raise build.BuildError('This bake of %s is for Blacklight %s and does not work in %s.' % (name, b['target'], target))
    if not os.path.isdir(os.path.join(b['folder'], bundle.map_folder(name, target))):
        raise build.BuildError('The bake of %s for %s is not complete. Bake the map again.' % (name, target))
    return b


def zip_of(b: dict) -> str:
    """The zip of a bake for other players."""
    path = b['packed'].get('client_zip' if b['target'] == '1.40' else 'zip', '')
    return path if os.path.isfile(path) else ''


def in_game(s: Settings, name: str, target: str, game: str, known: dict) -> str:
    """'yes', 'old' when the files are not those of the last bake, or '' when the game does not have the map."""
    folder = folder_of(s, name, target)
    tree, result = os.path.join(folder, 'FoxGame'), os.path.join(folder, RESULT)
    ours = bundle.map_files(name, target, known, tree)
    there = [os.path.join(game, f) for f in ours if os.path.exists(os.path.join(game, f))]
    if not there:
        return ''
    whole = len(there) == len(ours) and ours == set(bundle.tree_files(tree)) and os.path.exists(result)
    return 'yes' if whole and min(map(os.path.getmtime, there)) >= os.path.getmtime(result) else 'old'


def environment(s: Settings, target: str, progress=print) -> port.Env:
    cfg = s.build_config()
    return port.Env(dict(port.DEFAULTS, live140=cfg['live140'], game302=cfg['cooked302'],
                         cooked302=build.editor_paths(cfg['editor'])['cooked'], target=target), log=progress)


def tfc_folders(s: Settings, target: str, *own) -> list:
    cooked = os.path.join(s.game(target), COOKED)
    out = list(own) + [cooked]
    if target == '1.40':
        dlc = os.path.join(s.game(target), 'FoxGame', 'DLC', 'PCConsole')
        out += [os.path.join(dlc, d) for d in sorted(os.listdir(dlc))] if os.path.isdir(dlc) else []
    return out


def check_files(s: Settings, target: str, files, folders: list, progress=print) -> dict:
    """Validates written packages against the shader caches and texture caches of the game."""
    env, dirs = environment(s, target, progress), tfc_folders(s, target, *folders)
    counts, problems = collections.Counter(), []
    for f in files:
        progress('Checking %s' % os.path.basename(f))
        r = validate.validate(f, env, dirs)
        counts.update(r['counts'])
        problems += ['%s: %s' % (os.path.basename(f), x) for x in r['problems']]
    return {'counts': dict(counts), 'problems': problems}


def bake(s: Settings, name: str, targets, friendly: str = '', version: str = '1.0.0', banner: str = '', progress=print) -> dict:
    """Cooks a map once, then converts, checks and packs it for each target."""
    targets = [t for t in TARGETS if t in targets]
    if not targets:
        raise build.BuildError('Choose 1.40, 3.02 or both.')
    for t in targets:
        s.game(t)
    cfg = s.build_config()
    free = shutil.disk_usage(s.home).free
    if free < 6 << 30:
        raise build.BuildError('The disk has %.1f GB free. A bake needs 6 GB.' % (free / 2 ** 30))
    t0 = time.time()
    with cooker.only_one(s.home):
        progress('Cooking %s' % name)
        log = os.path.join(s.home, 'logs', 'cook-%s.log' % name)
        cooked = build.cook(cfg['editor'], name, log, progress)
        progress('The cook took %d s and made %d levels' % (cooked['seconds'], len(cooked['files'])))
        out = {'map': name, 'cook_seconds': cooked['seconds'], 'cook_log': log, 'cook_errors': cooked['errors'], 'targets': {}}
        for t in targets:
            out['targets'][t] = _finish(s, cfg, cooked, name, t, friendly, version, banner, progress)
    out['seconds'] = round(time.time() - t0)
    return out


def _finish(s, cfg, cooked, name, target, friendly, version, banner, progress) -> dict:
    final = folder_of(s, name, target)
    work = final + '.new'
    shutil.rmtree(work, ignore_errors=True)
    raw = os.path.join(work, 'packages')
    made = build.convert(cfg, cooked['files'], name, target, raw, progress, cooked['ready'])
    packages = [f for f in made['files'].values() if not f.endswith(('.tfc', '.bnk'))]
    checked = check_files(s, target, packages, [raw], progress)
    problems = made['left_out'] + checked['problems'] + ['%s: the largest mip is missing' % m for m in made['lost_mips']] + [
        'The object %s is in no file of the game' % u for u in made['unresolved']]
    hints = navigation.hints(packages) + made['hints']
    if target == '3.02' and name.lower() in build.BLOCKED_302:
        hints.insert(0, '3.02 skips the map name %s in the playlist of a server. Save the map under another name for a server with a playlist.' % name)
    progress('Packing %s for %s' % (name, target))
    if target == '1.40':
        packed = bundle.bundle_140(name, made['files'], work, friendly=friendly, banner=banner or None, version=version)
    else:
        packed = bundle.bundle_302(name, made['files'], work, friendly=friendly, version=version)
    shutil.rmtree(raw)
    packed = {k: v.replace(work, final) if isinstance(v, str) else v for k, v in packed.items()}
    result = {'map': name, 'target': target, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'version': version, 'folder': final,
              'tree': os.path.join(final, 'FoxGame'), 'problems': problems, 'counts': checked['counts'],
              'hints': hints, 'report': made['report'], 'details': made['details'], 'packed': packed}
    with open(os.path.join(work, RESULT), 'w', encoding='utf-8') as f:
        json.dump(result, f, indent=1)
    if os.path.exists(final):
        shutil.rmtree(final)
    os.makedirs(os.path.dirname(final), exist_ok=True)
    os.replace(work, final)
    progress('%s for %s is ready, with %d problems' % (name, target, len(problems)))
    return {k: result[k] for k in ('folder', 'problems', 'hints', 'counts', 'packed', 'report')}


def installed(s: Settings, target: str) -> list:
    """The maps of the SDK that are in the game folder."""
    return sorted(bundle.read_record(s.game(target)))


def closed_game(s: Settings, target: str) -> str:
    game = s.game(target)
    if play.is_running(game):
        raise build.BuildError('Close Blacklight %s first. The game keeps its files open.' % target)
    return game


def install(s: Settings, name: str, target: str) -> dict:
    b, game = ready_build(s, name, target), closed_game(s, target)
    r = bundle.install(b['tree'], game)
    # An earlier bake can have a sublevel that the map no longer has.
    old = bundle.map_files(name, target, bundle.read_record(game), b['tree']) - set(bundle.tree_files(b['tree']))
    if old:
        bundle.uninstall(game, only=old)
    return r


def remove(s: Settings, name: str, target: str) -> dict:
    game = closed_game(s, target)
    ours = bundle.map_files(name, target, bundle.read_record(game), os.path.join(folder_of(s, name, target), 'FoxGame'))
    if not ours:
        raise build.BuildError('The SDK did not add %s to Blacklight %s.' % (name, target))
    return bundle.uninstall(game, only=ours)


def mod_details(s: Settings, name: str) -> dict:
    """The details for the mod zip of a map: those of its last mod zip, or a first proposal with the author of the newest one."""
    def read(m: str) -> dict:
        try:
            with open(os.path.join(folder_of(s, m), DETAILS), encoding='utf-8') as f:
                d = json.load(f)
            return {k: v for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}
    out = {'id': name.lower(), 'name': name, 'version': '1.0.0', 'author': '', 'description': ''}
    known = read(name)
    if not known.get('author'):
        root = os.path.join(s.home, 'builds')
        others = [m for m in (os.listdir(root) if os.path.isdir(root) else ()) if os.path.isfile(os.path.join(root, m, DETAILS))]
        newest = max(others, key=lambda m: os.path.getmtime(os.path.join(root, m, DETAILS)), default='')
        known['author'] = read(newest).get('author', '') if newest else ''
    return {k: known.get(k, v) for k, v in out.items()}


def mod_zip(s: Settings, name: str, id: str = '', title: str = '', version: str = '', author: str = '', description: str = '',
            progress=print) -> dict:
    """Packs the last 1.40 bake of a map as one mod zip for players and servers. Empty details come from mod_details."""
    b = ready_build(s, name, '1.40')
    given = {'id': id, 'name': title, 'version': version, 'author': author, 'description': description}
    d = dict(mod_details(s, name), **{k: v.strip() for k, v in given.items() if v.strip()})
    progress('Packing the mod %s %s' % (d['id'], d['version']))
    r = modzip.make(os.path.join(b['folder'], bundle.map_folder(name, '1.40')), os.path.join(folder_of(s, name), 'mod'), **d)
    path = os.path.join(folder_of(s, name), DETAILS)
    with open(path + '.new', 'w', encoding='utf-8') as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    os.replace(path + '.new', path)
    notes = []
    banks = [f for f in bundle.tree_files(b['tree']) if f.lower().endswith('.bnk')]
    if banks:
        notes.append('The mod zip has no sound banks, so the sounds of these banks are missing: %s.' % ', '.join(map(os.path.basename, banks)))
    if b['problems']:
        notes.append('The bake has %d problems. Read its report before you publish the mod.' % len(b['problems']))
    source = next((m for m in maps(s.editor) if m['name'].lower() == name.lower()), None)
    if source and source['time'] > os.path.getmtime(os.path.join(b['folder'], RESULT)):
        notes.append('The map changed after the bake. Bake it again to have the changes in the mod.')
    return dict(r, notes=notes)


def play_mode(s: Settings, name: str, target: str, mode: str) -> str:
    """Checks the mode against the sublevels of the last bake. Without a mode, it is TDM or the first mode of the map."""
    b = ready_build(s, name, target)
    stems = [os.path.splitext(f)[0] for _, _, files in os.walk(b['tree']) for f in files if f.lower().endswith(('.fmap', '.upk'))]
    modes = bundle.modes_of(name, stems, target)
    if mode and mode not in modes:
        raise build.BuildError('The map %s has no %s in Blacklight %s. Its modes: %s.' % (name, mode, target, ', '.join(modes)))
    return mode or ('TDM' if 'TDM' in modes else modes[0])


def play_map(s: Settings, name: str, target: str, mode: str = '', bots: int = 0, width: int = 1280, height: int = 720) -> dict:
    mode = play_mode(s, name, target, mode)
    r = install(s, name, target)
    g = play.start_map(s.game(target), target, name, mode, width=width, height=height, bots=bots)
    g.stop_when_closed()
    return dict(r, pid=g.pid, map=name, target=target, mode=mode)


def test_map(s: Settings, name: str, target: str, mode: str = '', seconds: int = 60, progress=print) -> dict:
    """Loads the baked map in the game on a hidden desktop, with pictures."""
    mode = play_mode(s, name, target, mode)
    install(s, name, target)
    shots = os.path.join(folder_of(s, name, target), 'test')
    # DirectX 9 of the 3.02 game has no floating point targets on a hidden desktop.
    return play.test_map(s.game(target), target, name, mode, seconds, shots, progress=progress,
                         extra='-d3d11' if target == '3.02' else '')
