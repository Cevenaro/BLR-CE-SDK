"""Opens the finished maps of a game as levels that the editor can change."""
from __future__ import annotations

import collections
import json
import os
import shutil
import time

from texport.types import Types

from . import build, leveltext, transfer
from .kismet import Kismet
from .assets import AssetError, EditorImport, Side
from .objects import outermost, stem_of
from .settings import Settings

FOLDER, RESULT = 'levels', 'level.json'


class LevelError(build.BuildError):
    pass


def game_maps(index) -> list:
    """[{name, files}] of the maps of a game. The first file is the main level. COMP_Nuken_CTF in the same folder is a sublevel of COMP_Nuken.
    The game has two other main names: Piledriver_CTF belongs to Piledriver1, and GunRange_Audio to GunRange_Persistent."""
    files = {}
    for r in index.with_class('World'):
        files.setdefault(stem_of(r['file']).lower(), r['file'])
    out = {}
    for stem in sorted(files, key=lambda s: (len(s), s)):
        words = stem.split('_')
        heads = ['_'.join(words[:k]) for k in range(1, len(words))]
        folder = os.path.dirname(files[stem]).lower()
        main = next((h + end for h in heads for end in ('', '1', '_persistent')
                     if h + end in files and os.path.dirname(files[h + end]).lower() == folder), stem)
        out.setdefault(main, []).append(files[stem])
    return [{'name': stem_of(files[main]), 'files': sorted(f, key=lambda x: stem_of(x).lower() != main)} for main, f in sorted(out.items())]


def new_name(source: str, name: str) -> str:
    """The name in the editor. It differs from COMP_Nuken_V140, the package with the own assets of the map."""
    return '%s_From%s' % (name, source.replace('.', ''))


def level_name(new: str, main: str, stem: str) -> str:
    """The name of a sublevel: the name of the new map and the last word of the old file."""
    if stem.lower() == main.lower():
        return new
    words, old = stem.split('_'), main.split('_')
    while words and old and words[0].lower() in (old[0].lower(), old[0].lower().rstrip('1')):
        words, old = words[1:], old[1:]
    return '_'.join([new] + words)


def _keep(folder: str, name: str, backup: str):
    """A copy of the levels that a new conversion replaces."""
    files = [f for f in os.listdir(folder) if f.lower().endswith('.fmap')]
    if files:
        to = os.path.join(backup, '%s-%s' % (name, time.strftime('%Y%m%d-%H%M%S')))
        os.makedirs(to)
        for f in files:
            shutil.copy2(os.path.join(folder, f), to)


class _Assets:
    """The assets that the levels use, and their names in the editor."""

    def __init__(self, side: Side):
        self.side, self.rows, self.names, self.missing = side, {}, {}, collections.Counter()

    def _row(self, p, r: int) -> tuple | None:
        if r > 0:
            return p.file, r
        cls = p.imports[-r - 1].class_name
        at = self.side.locate(p.path_of(r), cls)
        if not at:
            self.missing['Blacklight %s has no %s %s.' % (self.side.name, cls, p.path_of(r))] += 1
        return at

    def want(self, p, r: int) -> str:
        at = self._row(p, r)
        if at:
            q = self.side.package(at[0])
            top = outermost(q, at[1])
            self.rows.setdefault((q.class_of(q.exports[top - 1]), self.side.full_path(q, top).lower()), (at[0], top))
        return ''

    def give(self, p, r: int) -> str:
        at = self._row(p, r)
        if not at:
            return ''
        q = self.side.package(at[0])
        top = outermost(q, at[1])
        full, path = self.side.full_path(q, top), self.side.full_path(q, at[1])
        row = self.rows.get((q.class_of(q.exports[top - 1]), full.lower()))
        name = self.names.get(row)
        if not name:
            return ''
        # The editor writes ':' in front of an object inside an asset.
        return "%s'%s%s'" % (q.class_of(q.exports[at[1] - 1]), name, path[len(full):].replace('.', ':', 1))


def open_level(s: Settings, sides: transfer.Sides, source: str, name: str, replace: bool = False, progress=print) -> dict:
    """Writes the text of each level of a game map and copies the missing assets into the editor. The editor makes the levels
    from the texts."""
    side = sides.get(source, progress)
    found = next((m for m in game_maps(side.index) if m['name'].lower() == name.lower()), None)
    if not found:
        raise LevelError('Blacklight %s has no map %s.' % (source, name))
    new = new_name(source, found['name'])
    maps = os.path.join(build.editor_paths(s.editor)['maps'], new)
    if os.path.exists(maps) and not replace:
        raise LevelError('The editor has the map %s already. Open it with File > Open, or delete the folder %s first.' % (new, maps))
    editor, other = sides.get('editor', progress), sides.other(source, progress)
    types, assets = Types(), _Assets(side)
    for f in found['files']:
        progress('Reading ' + stem_of(f))
        leveltext.LevelText(side, f, assets.want, types).write()
        for p, r in Kismet(side, f, types).assets().values():
            assets.want(p, r)
    progress('Copying the assets that the editor does not have')
    job, failed = transfer.copy(lambda: EditorImport(side, editor, os.path.join(s.home, transfer.RECORD), other, progress),
                                list(assets.rows.values()), progress)
    if job.ports:
        progress('Writing %d packages' % len(job.ports))
    out = job.write()
    sides.index('editor').refresh(s.editor, 'editor', lambda x: None)
    assets.names, assets.missing = job.where, collections.Counter()
    texts = os.path.join(s.home, FOLDER, new)
    shutil.rmtree(texts, ignore_errors=True)
    os.makedirs(texts, exist_ok=True)
    os.makedirs(maps, exist_ok=True)
    _keep(maps, new, os.path.join(s.home, 'backup'))
    template = os.path.join(texts, 'BlrSdkBlank.fmap')
    if not os.path.exists(template):         # the editor can hold the file of the last time open
        shutil.copyfile(transfer.BLANK, template)
    levels, count, lost = [], collections.Counter(), collections.Counter()
    for f in found['files']:
        level = level_name(new, found['name'], stem_of(f))
        package = '%s_%x' % (level, int(time.time()))       # the import needs a name that no open package has
        progress('Writing ' + level)
        text = leveltext.LevelText(side, f, assets.give, types)
        t3d, fmap = os.path.join(texts, level + '.t3d'), os.path.join(maps, level + '.fmap')
        with open(t3d, 'w', encoding='utf-16', newline='') as h:
            h.write(text.write(package))
        kismet = {path: _named(p, r, assets.give(p, r)) for path, (p, r) in Kismet(side, f, types).assets().items()}
        levels.append({'name': level, 'source': f, 'kismet': {k: v for k, v in kismet.items() if v}, 'package': package, 'text': t3d, 'world': text.world, 'file': fmap, 'actors': sum(n for c, n in text.count.items() if ' ' not in c)})
        count.update(text.count)
        lost.update(text.lost)
    result = {'name': new, 'source': source, 'map': found['name'], 'levels': levels, 'template': template, 'actors': dict(count.most_common()),
              'packages': out['packages'], 'files': out['files'], 'copied': len(out['objects']), 'have': len(out['already']),
              'report': _report(count, lost, assets.missing, failed)}
    with open(os.path.join(texts, RESULT), 'w', encoding='utf-8') as h:
        json.dump(result, h, indent=1)
    return result


def _named(p, r: int, text: str) -> list:
    """[class package, class, path] of the text of an asset in the editor"""
    return [*p.class_package_of(r), text.split("'")[1].replace(':', '.')] if text else []


def add_kismet(s: Settings, sides: transfer.Sides, source: str, name: str, progress=print) -> dict:
    """Puts the Kismet of the game map into the levels that the editor saved after open_level."""
    side, result, types = sides.get(source, progress), opened(s, source, name), Types()
    if 'levels' not in result:
        raise LevelError('The editor has no levels of the map %s yet.' % name)
    count, lost = collections.Counter(), collections.Counter()
    for level in result['levels']:
        progress('Adding the Kismet of ' + level['name'])
        k = Kismet(side, level['source'], types)
        k.add(level['file'], level['kismet'])
        count.update(k.count)
        lost.update(k.lost)
    return {'objects': sum(count.values()), 'classes': dict(count.most_common()), 'report': _times(lost)}


def opened(s: Settings, source: str, name: str) -> dict:
    file = os.path.join(s.home, FOLDER, new_name(source, name), RESULT)
    if not os.path.isfile(file):
        return {'report': [], 'actors': {}}
    with open(file, encoding='utf-8') as h:
        return json.load(h)


def _report(count, lost, missing, failed) -> list:
    out = ['A finished map has no prefab links and no single brushes. The level geometry is one brush.'] if count['Brush'] else [
        'A finished map has no prefab links.']
    out.append('The Kismet has all its nodes and links. A finished map has no node positions, so the SDK places the nodes and leaves out the comment boxes.')
    out.append('The new level has no baked light and no navigation mesh. Before a bake, build the lighting, and build the AI paths for bots.')
    return out + _times(lost) + _times(missing) + failed


def _times(rows) -> list:
    return ['%s (%d times)' % (k, n) if n > 1 else k for k, n in rows.most_common()]
