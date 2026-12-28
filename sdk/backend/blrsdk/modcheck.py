"""Checks the mods in a game folder: textures, shaders, used objects, and packages that disagree with the game or another mod."""
from __future__ import annotations

import collections
import os
import struct

from texport.net140 import forced_root
from texport.upk import Package

from . import bundle, workflow
from .assets import Side
from .index import packages
from .objects import stem_of
from .settings import Settings

SCRIPT = {'Class', 'Function', 'State', 'ScriptStruct', 'Enum', 'Const', 'Package'}
# The DLC folders of the released 1.40.
GAME_140 = {'centre', 'characters', 'containment', 'deadlock', 'decay', 'dropzone', 'evac', 'heavymetal', 'helodeck', 'metro', 'nuken',
            'offshore', 'onslaught', 'piledriver', 'safehold', 'seaport', 'searchanddestroy', 'shelter', 'slumlord', 'training',
            'trench', 'vertigo', 'vortex', 'weapondepot', 'weapongear', 'weaponprimary', 'weaponsecondary',
            *('hero%03d' % i for i in range(1, 13)), *('weapondlc%d' % i for i in range(1, 7))}
# A game keeps the loose files of a mod in these folders, together with its own files.
LOOSE = {'cookedpcconsole', 'maps', 'packages'}


class CheckError(Exception):
    pass


def own_guid(path: str) -> bytes:
    """The GUID in the header of a package file."""
    with open(path, 'rb') as f:
        d = f.read(4096)
    n, = struct.unpack_from('<i', d, 12)
    version, = struct.unpack_from('<H', d, 4)
    o = 16 + (n if n >= 0 else -2 * n) + 32 + 12 * (version >= 623) + 4 * (version >= 584)
    return d[o:o + 16]


def mod_of(file: str) -> str:
    """The mod that a file belongs to: its folder, or the map name for a file between the files of the game."""
    folder = os.path.basename(os.path.dirname(file))
    return stem_of(file).split('_')[0] if folder.lower() in LOOSE else folder


def installed(side: Side) -> dict:
    """{mod: [files]} of the packages that are not files of the released game."""
    out = collections.defaultdict(list)
    for file, _, _ in packages(side.folder, side.name):
        parts = file.replace('\\', '/').split('/')
        if side.name == '1.40':
            mod = parts[3] if parts[1].upper() == 'DLC' and len(parts) > 4 and parts[3].lower() not in GAME_140 else ''
        else:
            known = side.net.guids.get(stem_of(file).lower())
            mod = mod_of(file) if known != own_guid(os.path.join(side.folder, file)) else ''
        if mod and not stem_of(file).lower().endswith('_loc_int'):
            out[mod].append(file)
    return dict(out)


def names(side: Side, file: str) -> dict:
    """{package name: GUID} of the packages inside a file."""
    p = side.package(file)
    return {p.obj_name(i).lower(): e.package_guid for i, e in enumerate(p.exports, 1)
            if e.outer == 0 and e.export_flags & 1 and p.class_of(e) == 'Package' and any(e.package_guid)}


def conflicts(side: Side, mods: dict, progress=print) -> list:
    """Packages with one name and more than one GUID. A client that has the other GUID cannot join a server."""
    seen, files = collections.defaultdict(lambda: collections.defaultdict(set)), collections.defaultdict(set)
    for mod, own in mods.items():
        for file in own:
            progress('Reading %s' % os.path.basename(file))
            files[os.path.basename(file).lower()].add(mod)
            for name, guid in names(side, file).items():
                seen[name][guid].add(mod)
    out = [{'kind': 'file', 'name': f, 'mods': sorted(m)} for f, m in sorted(files.items()) if len(m) > 1]
    for name, found in sorted(seen.items()):
        # The released maps already disagree about these packages.
        game = side.net.guids.get(name) if name not in side.net.ambiguous else None
        variants = {g for g, _ in side.net.records.values()}
        for guid, m in sorted(found.items()):
            if game and guid != game and guid not in variants:
                out.append({'kind': 'game', 'name': name, 'mods': sorted(m)})
        if not game and len(found) > 1:
            out.append({'kind': 'mods', 'name': name, 'mods': sorted(set().union(*found.values()))})
    return out


def size(side: Side, mod: str, files: list) -> int:
    """The bytes of a mod with its texture files."""
    if side.name == '1.40':
        folder = os.path.join(side.folder, os.path.dirname(files[0]))
        return sum(os.path.getsize(os.path.join(folder, f)) for f in os.listdir(folder))
    textures = os.path.join(side.cooked, 'BaseTextures_%s.tfc' % mod)
    return sum(os.path.getsize(f) for f in [os.path.join(side.folder, x) for x in files] + [textures] if os.path.exists(f))


def overview(s: Settings, side: Side, progress=print) -> list:
    """Every mod with its files, its size and its conflicts."""
    mods, ours = installed(side), {f.lower() for f in workflow.installed(s, side.name)}
    texts = collections.defaultdict(list)
    for c in conflicts(side, mods, progress):
        for m in c['mods']:
            others = ' and '.join(x for x in c['mods'] if x != m)
            texts[m].append({'file': 'The file %s is also in %s. The game uses one of them.' % (c['name'], others),
                             'game': 'The package %s has another GUID than in the game. A server can refuse the player.' % c['name'],
                             'mods': 'The package %s has another GUID in %s. A server can refuse the player.' % (c['name'], others)}[c['kind']])
    out = []
    for m, files in sorted(mods.items(), key=lambda x: x[0].lower()):
        folder = os.path.dirname(files[0])
        out.append({'name': m, 'files': files, 'folder': os.path.join(side.folder, folder), 'conflicts': texts[m],
                    'size': size(side, m, files),
                    'sdk': all(f.replace('\\', '/').lower() in ours for f in files)})
    return out


def remove(s: Settings, side: Side, names: list) -> dict:
    """Removes mods that the SDK installed, with their texture and sound files."""
    mods, ours, only = installed(side), workflow.installed(s, side.name), set()
    for name in names:
        if name not in mods:
            raise CheckError('Blacklight %s has no mod with the name %s.' % (side.name, name))
        own = {f.replace('\\', '/').lower() for f in mods[name]}
        stem = (name[:-3] if name.endswith('DLC') else name).lower()
        for f in ours:
            low = f.lower()
            file = low.rpartition('/')[2]
            if low in own or '/dlc/pcconsole/%s/' % name.lower() in low or file == 'basetextures_%s.tfc' % stem or file.endswith(
                    '_%s.bnk' % stem) or file.endswith('_loc_int.upk') and low[:-12] in {os.path.splitext(x)[0] for x in own}:
                only.add(f)
        if not only:
            raise CheckError('The SDK did not install %s, so it does not remove its files.' % name)
    return bundle.uninstall(side.folder, only=only)


def missing(side: Side, file: str) -> list:
    """The objects that a file uses and that no file of the game or of the mod has."""
    p, out = side.package(file), []
    for i, x in enumerate(p.imports, 1):
        if x.class_name in SCRIPT or x.class_package == 'Core':
            continue
        path = p.path_of(-i)
        if path.lower() in side.net.resolves or 'Default__' in path or path.split('.')[0] in ('Engine', 'Core'):
            continue
        rest = path.partition('.')[2]
        if side.index.named(path) or rest and side.index.named(rest):
            continue
        out.append('%s %s' % (x.class_name, path))
    return out


def check(s: Settings, side: Side, mod: str, progress=print) -> dict:
    """The problems of one mod."""
    mods = installed(side)
    if mod not in mods:
        raise CheckError('Blacklight %s has no mod with the name %s.' % (side.name, mod))
    files = [os.path.join(side.folder, f) for f in mods[mod]]
    own = sorted({os.path.dirname(f) for f in files})
    r = workflow.check_files(s, side.name, files, own, progress)
    lost = ['%s: no file of the game has %s' % (os.path.basename(f), x) for f in mods[mod] for x in missing(side, f)]
    hints = []
    if side.name == '3.02' and any(': no DirectX ' in x for x in r['problems']):
        hints.append('The page Maps can add these shaders: select Blacklight 3.02, the map, and Add missing shaders.')
    return {'mod': mod, 'hints': hints, 'files': [os.path.basename(f) for f in files], 'counts': r['counts'], 'problems': r['problems'] + lost}
