"""Cooks editor maps and converts the cook for the 1.40 and 3.02 games."""
from __future__ import annotations

import os
import re
import shutil
import struct
import time
import uuid

from texport import port, texture
from texport.mapport import MapConverter
from texport.net140 import Net140, tag_start
from texport.sound import Sounds
from texport.upk import V140, V302, Package

from . import cooker
from .settings import COOKED

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), 'texport')
MODES = {
    # sublevel suffix: (stream list in the map info, 1.40 modes, 3.02 modes)
    'spawns': (('DM', 'TDM'), ('DM', 'TDM', 'CTDM', 'KC', 'LTS', 'LMS'), ('TDM', 'DM', 'KC', 'LTS')),
    'lms': ((), (), ('LMS',)),
    'domination': (('Dom',), ('CP',), ('CP',)),
    'tkoth': (('KOTH',), ('TKOTH',), ('TKOTH',)),
    'ctf': (('CTF',), ('CTF',), ('CTF',)),
    'snd': (('SND',), ('S+D',), ('SND',)),
    # 3.02 has these two switched off, and a server with a new map ends in them.
    'netwar': (('EOTS',), ('EOTS',), ()),
    'pl': (('PL',), ('PL',), ()),
}
# 3.02 rejects a playlist with an unknown mode. These modes have another name there than their game class.
PLAYLIST_NAMES = {'CP': 'DOM', 'TKOTH': 'KOTH'}
# 3.02 skips a playlist entry with one of these maps.
BLOCKED_302 = {'alley', 'comp_heavymetal', 'comp_nuken', 'comp_piledriver', 'comp_vortex', 'dropzone', 'dropzone2', 'nuken', 'offshore', 'slumlord'}
BASE = ('pathing', 'audio')
COOKED_FLAG = 8
HIDDEN = '.blrsdk-hidden'


class BuildError(Exception):
    pass


def editor_paths(editor: str) -> dict:
    return {'exe': os.path.join(editor, 'Binaries', 'Win64', 'FoxGame-x64-Release.exe'),
            'win64': os.path.join(editor, 'Binaries', 'Win64'),
            'maps': os.path.join(editor, 'FoxGame', 'Content', 'Maps'),
            'cooked': os.path.join(editor, 'FoxGame', 'Cooked' + cooker.PLATFORM)}


def find_map(editor: str, name: str) -> list:
    """Source files of a map and its sublevels, the persistent level first."""
    for root, _, files in os.walk(editor_paths(editor)['maps']):
        own = {f.lower(): f for f in files if f.lower().endswith('.fmap')}
        if name.lower() + '.fmap' in own:
            subs = sorted(f for k, f in own.items() if k.startswith(name.lower() + '_'))
            return [os.path.join(root, own[name.lower() + '.fmap'])] + [os.path.join(root, f) for f in subs]
    raise BuildError('There is no map %s.fmap in %s' % (name, editor_paths(editor)['maps']))


def cook(editor: str, name: str, log_path: str, progress=print) -> dict:
    """Cooks a map with its sublevels. `ready` of the result: sublevels that are cooked files already."""
    _show_all(editor)
    levels = {os.path.splitext(os.path.basename(f))[0]: f for f in find_map(editor, name)}
    ready = {s: f for s, f in levels.items() if header(f)[1] & COOKED_FLAG}
    if next(iter(levels)) in ready:
        raise BuildError('%s is a finished game file. A bake needs the source of the map.' % levels[next(iter(levels))])
    for s in ready:
        progress('%s is a finished game file already. The bake copies it without changes.' % s)
    # The cooker also loads the sublevels that the main level names, and it stops at a cooked file.
    try:
        for f in ready.values():
            os.rename(f, f + HIDDEN)
        out = cook_levels(editor, [s for s in levels if s not in ready], log_path, progress)
    except PermissionError as ex:
        raise BuildError('Another program uses %s. Close the map in the editor.' % ex.filename)
    finally:
        _show_all(editor)
    return dict(out, ready=ready)


def _show_all(editor: str) -> None:
    """Gives the files that a cook hid their names back. A stopped cook can leave them hidden."""
    for folder, _, files in os.walk(editor_paths(editor)['maps']):
        for f in files:
            if f.endswith(HIDDEN):
                os.rename(os.path.join(folder, f), os.path.join(folder, f[:-len(HIDDEN)]))


def header(path: str) -> tuple:
    """(version, flags) of a package file"""
    with open(path, 'rb') as f:
        d = f.read(4096)
    n, = struct.unpack_from('<i', d, 12)
    return struct.unpack_from('<H', d, 4)[0], struct.unpack_from('<I', d, 16 + (n if n >= 0 else -2 * n))[0]


def cook_levels(editor: str, stems: list, log_path: str, progress=print) -> dict:
    """Cooks level files. The cooker deletes the result of the cook before."""
    paths = editor_paths(editor)
    settings = cooker.write_config(editor)
    # With more than one process the cooker of this build exits before its child processes end.
    cmd = '"%s" CookPackages %s -platform=%s -mapsonly -full -Processes=1 -unattended -nopause -nosplash %s -ABSLOG="%s"' % (
        paths['exe'], ' '.join(stems), cooker.PLATFORM, settings, log_path)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    if os.path.exists(log_path):
        os.remove(log_path)
    t = time.time()
    proc = cooker.Cooker(cmd, paths['win64'])
    seen = 0
    while proc.poll() is None:
        time.sleep(1)
        seen = _follow(log_path, seen, progress)
    _follow(log_path, seen, progress)
    text = open(log_path, encoding='latin-1').read() if os.path.exists(log_path) else ''
    errors = [ln for ln in re.findall(r'\] (?:Error|Critical): (.*)', text) if 'Ambiguous package name' not in ln]
    if proc.returncode:
        raise BuildError('The cooker stopped with code %d. %s' % (proc.returncode, '; '.join(errors[-3:]) or 'See %s' % log_path))
    files = {}
    for s in stems:
        f = os.path.join(paths['cooked'], s + '.upk')
        if not os.path.exists(f) or os.path.getmtime(f) < t - 2:
            raise BuildError('The cooker made no %s.upk. See %s' % (s, log_path))
        files[s] = f
    return {'files': files, 'seconds': round(time.time() - t), 'errors': errors, 'log': log_path}


# The cooker always writes the first two when the editor is open. The third names its own output of the cook before.
HARMLESS = re.compile(r'Failed to bind listen socket|Skipping saving the shader cache|Ambiguous package name: Using .*, not .*\\CookedPCConsole\\')


def _follow(path: str, seen: int, progress) -> int:
    if not os.path.exists(path):
        return seen
    with open(path, encoding='latin-1') as f:
        f.seek(seen)
        text = f.read()
    end = text.rfind('\n') + 1
    for ln in text[:end].splitlines():
        m = re.match(r'\[\d+\] Log: (Cooking \[.*|Adding level.*|Missing cached shader map.*)', ln)
        if m:
            progress(m.group(1))
        elif re.match(r'\[\d+\] (Error|Warning)', ln) and not HARMLESS.search(ln):
            progress(ln.split('] ', 1)[1])
    return seen + len(text[:end].encode('latin-1'))


def check(path: str):
    """Reads a written package again and parses the properties of every export."""
    p = Package.load(path, bulk=False)
    for i, e in enumerate(p.exports, 1):
        s = tag_start(p, e.data)
        if s is not None:
            try:
                p.props(e.data, s)
            except Exception as ex:
                raise BuildError('%s: %s: %s' % (os.path.basename(path), p.path_of(i), ex)) from ex
    return p


def convert(cfg: dict, files: dict, name: str, target: str, out: str, progress=print, ready: dict | None = None) -> dict:
    """Converts the cooked files {name: path} of one map for `target` ('1.40' or '3.02'). `ready`: files that need no
    conversion."""
    if not cfg['live140' if target == '1.40' else 'cooked302']:
        raise BuildError('Set the folder of Blacklight %s first.' % target)
    cooked = editor_paths(cfg['editor'])['cooked']
    env = port.Env(dict(port.DEFAULTS, live140=cfg['live140'], game302=cfg['cooked302'], cooked302=cooked, target=target),
                   log=progress)
    net = Net140(cfg['live140'] if target == '1.40' else os.path.dirname(os.path.dirname(cfg['cooked302'])),
                 os.path.join(DATA, 'net140.json.gz' if target == '1.40' else 'net302.json.gz'), progress)
    tfc = texture.TfcWriter('BaseTextures_' + name)
    conv = MapConverter(env, net, tfc, log=progress)
    conv.owner, conv.build = name, uuid.uuid4().hex
    os.makedirs(out, exist_ok=True)
    ext = '.upk' if target == '1.40' else '.fmap'
    sounds = Sounds(target, os.path.join(cfg['live140'], COOKED) if cfg['live140'] else '', cfg['cooked302'], name, progress)
    made = {}
    for stem, path in files.items():
        progress('%s: converting for %s' % (stem, target))
        # A new build gets a new package GUID, so a server refuses a player who has another build of the map.
        dst = conv.convert(path, '.%s.%s' % (target, conv.build))
        conv.add_shader_caches(dst, conv.keys, stem)
        sounds.fix(dst, stem)
        f = os.path.join(out, stem + ext)
        dst.save(f, True)
        check(f)
        made[stem] = f
    for stem, path in (ready or {}).items():
        version = header(path)[0]
        if version > V302[0] or target == '1.40' and version != V140[0]:
            raise BuildError('%s is cooked for another game, so Blacklight %s cannot load it.' % (path, target))
        made[stem] = os.path.join(out, stem + ext)
        shutil.copyfile(path, made[stem])
        conv.report.append('%s: copied without changes, because it was a finished game file already' % stem)
    if tfc.buf:
        made[tfc.name] = os.path.join(out, tfc.name + '.tfc')
        tfc.save(made[tfc.name])
    made.update(sounds.write(out))
    return {'files': made, 'report': conv.report + sounds.report, 'hints': sounds.hints(), 'details': conv.details, 'unresolved': ['%s %s' % (k[1], k[2]) for k in conv.unresolved],
            'unknown_packages': sorted(conv.unknown_packages), 'lost_mips': sorted(conv.lost_mips), 'left_out': conv.left_out}
