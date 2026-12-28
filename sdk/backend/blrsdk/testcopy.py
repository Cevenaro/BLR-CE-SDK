"""Keeps the test copies of a game (one client, one server) on the version of the installed game."""
from __future__ import annotations

import hashlib
import json
import os
import shutil

from .build import BuildError
from .play import is_running

# Files that belong to one copy and not to a release.
OWN = ('launcher.json', '.log', 'blrsdk-installed.json', 'do_not_delete.txt')
OWN_DIRS = {'logs', 'screenshots', 'pb', 'dumps', 'cooked', '.patch'}
SERVER_SKIP = ('binaries/win32/dinput8.dll',)       # the client mod


def release_of(game: str) -> str:
    try:
        with open(os.path.join(game, 'launcher.json'), encoding='utf-8-sig') as f:
            return json.load(f).get('installed_release', '')
    except (OSError, ValueError):
        return ''


def _files(root: str) -> dict:
    out = {}
    for d, dirs, fs in os.walk(root):
        top = d == root
        dirs[:] = [x for x in dirs if x.lower() not in OWN_DIRS and not (top and x.startswith('_'))]
        for f in fs:
            low = f.lower()
            if low.endswith(OWN) or (top and low.endswith('.exe')):
                continue
            p = os.path.join(d, f)
            out[os.path.relpath(p, root).replace('\\', '/').lower()] = p
    return out


def _digest(path: str) -> str:
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _same(a: str, b: str) -> bool:
    s, t = os.stat(a), os.stat(b)
    if (s.st_dev, s.st_ino) == (t.st_dev, t.st_ino):
        return True
    return s.st_size == t.st_size and _digest(a) == _digest(b)


def compare(game: str, copy: str, server: bool = False, ignore=()) -> dict:
    """Lists the files that differ between a game and a test copy. `ignore`: DLC folders that only the copy has."""
    a, b = _files(game), _files(copy)
    if server:
        a = {k: v for k, v in a.items() if k not in SERVER_SKIP}
    skip = tuple('foxgame/dlc/pcconsole/%s/' % x.lower() for x in ignore)
    return {'missing': sorted(set(a) - set(b)), 'different': sorted(k for k in set(a) & set(b) if not _same(a[k], b[k])),
            'extra': sorted(k for k in set(b) - set(a) if not k.startswith(skip) or not skip), 'source': a, 'copy': b}


def sync(game: str, copy: str, parked: str, server: bool = False, ignore=(), progress=print) -> dict:
    """Brings a test copy to the version of the game. Replaced and extra files move to `parked`. The files of the copy can
    be hard links to another copy, so no file is written in place."""
    if os.path.normcase(os.path.abspath(game)) == os.path.normcase(os.path.abspath(copy)):
        raise BuildError('The test copy is the game folder itself')
    if is_running(copy):
        raise BuildError('A game runs from %s. Stop it first.' % copy)
    d = compare(game, copy, server, ignore)
    for rel in d['different'] + d['extra']:
        to = os.path.join(parked, rel)
        os.makedirs(os.path.dirname(to), exist_ok=True)
        if os.path.exists(to):
            raise BuildError('%s is already there. Choose an empty folder for the replaced files.' % to)
        shutil.move(d['copy'][rel], to)
    for rel in d['missing'] + d['different']:
        src = d['source'][rel]
        to = os.path.join(copy, os.path.relpath(src, game))
        os.makedirs(os.path.dirname(to), exist_ok=True)
        shutil.copy2(src, to + '.new')
        os.replace(to + '.new', to)
        progress('updated %s' % rel)
    left = compare(game, copy, server, ignore)
    return {'release': release_of(game), 'added': len(d['missing']), 'replaced': len(d['different']), 'moved_aside': len(d['extra']),
            'left': {k: left[k] for k in ('missing', 'different', 'extra')}}


# The game only reads these files, so a test copy can share them with the installed game.
SHARED = ('.upk', '.fmap', '.tfc', '.pck', '.bik', '.umap')


def is_shared(rel: str) -> bool:
    low = rel.lower()
    return low.endswith(SHARED) and 'shadercache' not in low


def make(game: str, copy: str, progress=print) -> dict:
    """Makes a test copy of a game. The large read-only packages are hard links. The programs, the settings and the shader
    caches are real copies, so a test cannot change the installed game."""
    game, copy = os.path.abspath(game), os.path.abspath(copy)
    if os.path.exists(copy) and os.listdir(copy):
        raise BuildError('%s is not empty' % copy)
    if os.path.normcase(copy).startswith(os.path.normcase(game) + os.sep):
        raise BuildError('Choose a folder outside the game folder')
    linked = copied = size = 0
    for d, dirs, fs in os.walk(game):
        dirs[:] = [x for x in dirs if x.lower() not in OWN_DIRS or x.lower() == 'cooked']
        to = os.path.join(copy, os.path.relpath(d, game))
        os.makedirs(to, exist_ok=True)
        for f in fs:
            src, dst = os.path.join(d, f), os.path.join(to, f)
            if is_shared(f):
                try:
                    os.link(src, dst)
                    linked += 1
                    continue
                except OSError:
                    pass
            shutil.copy2(src, dst)
            copied += 1
            size += os.path.getsize(dst)
    os.makedirs(os.path.join(copy, 'FoxGame', 'Logs'), exist_ok=True)
    progress('%d files shared, %d files copied (%d MB)' % (linked, copied, size / 1e6))
    return {'copy': copy, 'shared': linked, 'copied': copied, 'copied_bytes': size}


def unshare(copy: str) -> list:
    """Gives a test copy its own shader caches."""
    out = []
    cooked = os.path.join(copy, 'FoxGame', 'CookedPCConsole')
    for f in sorted(os.listdir(cooked)):
        p = os.path.join(cooked, f)
        if 'shadercache' in f.lower() and os.path.isfile(p) and os.stat(p).st_nlink > 1:
            shutil.copy2(p, p + '.own')
            os.replace(p + '.own', p)
            out.append(f)
    return out
