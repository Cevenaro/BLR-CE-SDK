"""The mod zip of a map for 1.40: <id>-<version>.zip with mod.json and the folder files. Players and servers use the same zip.

mod.json has the fields of the mod list of the launcher and the main server, without a signature. The rules here are the same
as in the launcher (ModDescriptor.cs, ModPackage.cs) and in the main server (blr/mods.py). `mod-push` of the launcher also
checks the kinds of the objects in each package, before it signs a mod."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import zipfile
import zlib

from texport.net140 import Net140
from texport.upk import Package

from .build import BuildError
from .bundle import NET140, ZIP_DATE, sha256_file

FORMAT, KIND, GAME = 1, 'map', 'v1.40'
MOD, README, FILES, MAP_INFO = 'mod.json', 'README.txt', 'files/', 'FoxMapInfo.ini'
SECTION = 'FoxDataProvider_MapInfo'
KEYS = {'FriendlyName', 'MapName', 'PreviewImageMarkup', '+SupportedGameModes'}
GAME_MODES = {'DM', 'TDM', 'KC', 'CP', 'TKOTH', 'CTF', 'CTDM', 'SND', 'LTS', 'LMS', 'EOTS', 'PL', 'OS'}
SCRIPT_KINDS = {'Function', 'State', 'ScriptStruct', 'Enum', 'Const', 'TextBuffer'}
MAX_FILE, MAX_TOTAL, MAX_ZIP, MAX_MOD, MAX_FILES, MAX_MAPS = 512 << 20, 3 << 30, 2 << 30, 1 << 20, 100, 10
PACKAGE_VERSION = 841

ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,47}')
VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
MAP = re.compile(r'[A-Za-z][A-Za-z0-9_]{2,39}')
FILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*\.(upk|tfc|ini)', re.I)
SHA = re.compile(r'[0-9a-f]{64}')


def is_text(s, limit: int) -> bool:
    return (isinstance(s, str) and 0 < len(s.encode('utf-16-le', 'replace')) // 2 <= limit and s.strip() == s
            and not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in s))


def clean_map_info(text: str, name: str = '') -> tuple[bytes, list]:
    """(FoxMapInfo.ini with only the map sections, the maps in it). `name` replaces the display name of the map."""
    maps, lines, inside = [], [], False
    for line in (x.strip() for x in re.split('\r\n|\r|\n', text)):
        if not line or line[0] == ';':
            continue
        if line[0] == '[':
            entry, _, kind = line.strip('[]').partition(' ')
            inside = kind == SECTION
            if inside:
                maps.append({'map': '', 'entry': entry, 'name': entry, 'modes': []})
                lines.append(line)
            continue
        if not inside:
            continue
        key, eq, value = line.partition('=')
        if not eq or not (key in KEYS or key[:1] == '+' and key.endswith('StreamNames')):
            raise BuildError('%s: the line "%s" is not allowed.' % (MAP_INFO, line))
        if key == 'FriendlyName':
            value = name or value
            maps[-1]['name'] = value
        elif key == 'MapName':
            maps[-1]['map'] = value
        elif key == '+SupportedGameModes':
            maps[-1]['modes'].append('SND' if value == 'S+D' else value)
        lines.append('%s=%s' % (key, value))
    return ''.join(x + '\r\n' for x in lines).encode('utf-8'), maps


def mod_problems(mod) -> list:
    """What is wrong with the content of a mod.json."""
    if not isinstance(mod, dict) or not isinstance(mod.get('maps'), list) or not isinstance(mod.get('files'), list) \
            or not all(isinstance(x, dict) for x in mod['maps'] + mod['files']):
        return ['%s is not complete.' % MOD]
    out = []

    def need(ok, text):
        if not ok:
            out.append(text)
    need((mod.get('format'), mod.get('kind'), mod.get('game')) == (FORMAT, KIND, GAME), 'This is not a map mod for Blacklight 1.40.')
    need(ID.fullmatch(str(mod.get('id'))), 'The id must have 1-48 lowercase letters, digits, "-" and "_", and start with a letter or a digit.')
    need(VERSION.fullmatch(str(mod.get('version'))) and len(str(mod['version'])) <= 20, 'The version must have three numbers, for example 1.0.0.')
    need(is_text(mod.get('name'), 40), 'The name must have 1-40 characters.')
    need(is_text(mod.get('author'), 40), 'The author must have 1-40 characters.')
    need(mod.get('description') == '' or is_text(mod.get('description'), 300), 'The description must be one line with at most 300 characters.')
    need(0 < len(mod['maps']) <= MAX_MAPS, 'A mod has 1-%d maps.' % MAX_MAPS)
    names, stock = set(), Net140('', NET140).guids
    for m in mod['maps']:
        n, modes = str(m.get('map')), m.get('modes')
        need(MAP.fullmatch(n) and MAP.fullmatch(str(m.get('entry'))), '%s: a map name has 3-40 letters, digits and "_".' % n)
        need(n.lower() not in stock and str(m.get('entry')).lower() not in stock, '%s is a map of the game. Save your map under another name.' % n)
        need(is_text(m.get('name'), 40) and m['name'].isascii(), '%s: the name of a map must have 1-40 plain English letters, digits and signs.' % n)
        need(isinstance(modes, list) and modes and all(isinstance(x, str) and x in GAME_MODES for x in modes), '%s has no game modes, or an unknown one. Bake the map again.' % n)
        need(n.lower() not in names, '%s is in the mod two times.' % n)
        names.add(n.lower())
    paths = set()
    for f in mod['files']:
        path, size = str(f.get('path')), f.get('size')
        stem, ext = os.path.splitext(path.lower())
        if not FILE.fullmatch(path) or path.lower() in paths:
            out.append('The file "%s" is not allowed.' % path)
            continue
        paths.add(path.lower())
        if ext == '.ini':
            need(path == MAP_INFO, '%s: a map cannot change the settings of the game.' % path)
        else:
            need(any(n in stem for n in names), '%s: the file name must contain the name of the map.' % path)
        need(not stem.endswith('_sf'), '%s: a map cannot contain a script package.' % path)
        need(type(size) is int and 0 < size <= MAX_FILE, '%s is empty or larger than 512 MB.' % path)
        need(SHA.fullmatch(str(f.get('sha256'))), '%s has no valid SHA-256.' % path)
    need(MAP_INFO.lower() in paths and any(p.endswith('.upk') for p in paths), 'A map needs %s and at least one package.' % MAP_INFO)
    return out


def package_problem(data: bytes, name: str) -> str:
    """Why a package cannot be in a map mod: it is not for 1.40, or it has script code."""
    p = Package()
    p.path = name
    try:
        p._parse(data, False)
        if p.version != PACKAGE_VERSION:
            return '%s is not a package for Blacklight 1.40.' % name
        for i, e in enumerate(p.exports, 1):
            kind = p.class_of(e)
            # A map can bring a class of the game along. Its record then has no members and no code.
            record = struct.unpack_from('<10i', e.data) if kind == 'Class' else ()
            if kind in SCRIPT_KINDS or kind == 'Class' and (record[4] or record[8] or record[9]):
                return '%s contains script code (%s).' % (name, p.path_of(i))
    except (ValueError, IndexError, struct.error, NotImplementedError, MemoryError, UnicodeDecodeError, AttributeError):
        return '%s is not a valid package.' % name
    return ''


def _has_zip64(f, info) -> bool:
    """True when the entry has the large size fields of ZIP64 in front of its data."""
    f.seek(info.header_offset)
    head = f.read(30)
    packed, size, name, extra = struct.unpack_from('<IIHH', head, 18)
    f.seek(name, 1)
    data, o = f.read(extra), 0
    while o + 4 <= len(data):
        tag, n = struct.unpack_from('<HH', data, o)
        if tag == 1:
            return True
        o += 4 + n
    return 0xFFFFFFFF in (packed, size)


def check(path: str) -> dict:
    """Reads a mod zip and tests it against every rule, before an upload: {mod, size, sha256, problems}."""
    out = {'file': path, 'size': os.path.getsize(path), 'sha256': sha256_file(path), 'mod': None, 'problems': []}
    bad = out['problems'].append
    try:
        with open(path, 'rb') as raw, zipfile.ZipFile(raw) as zf:
            _check(raw, zf, out, bad)
    except (zipfile.BadZipFile, EOFError, struct.error, OSError, NotImplementedError, ValueError, RuntimeError,
            zlib.error) as ex:
        bad('The zip is damaged: %s' % ex)
    return out


def _check(raw, zf, out: dict, bad):
    infos = zf.infolist()
    raw.seek(0)
    if raw.read(4) != b'PK\3\4':
        bad('The file does not start as a zip.')
    raw.seek(max(0, out['size'] - (66 << 10)))
    if b'PK\6\7' in raw.read() or out['size'] > MAX_ZIP:
        bad('The zip is larger than 2 GB or has the ZIP64 format.')
    if len(infos) > MAX_FILES:
        bad('The zip has more than %d files.' % MAX_FILES)
        return
    if sum(i.file_size for i in infos) > MAX_TOTAL:
        bad('The files are larger than 3 GB.')
        return
    seen, files = set(), {}
    for i in infos:
        n = i.orig_filename
        if n == FILES:
            continue
        if n.lower() in seen:
            bad('%s is in the zip two times.' % n)
        seen.add(n.lower())
        if i.flag_bits & 1 or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            bad('%s is encrypted or has an unknown compression.' % n)
        elif _has_zip64(raw, i):
            bad('%s has the ZIP64 format.' % n)
        elif n.startswith(FILES) and FILE.fullmatch(n[len(FILES):]):
            files[n[len(FILES):]] = i
        elif n not in (MOD, README):
            bad('%s does not belong in a mod zip.' % n)
    if MOD not in zf.namelist():
        bad('The zip has no %s.' % MOD)
    if out['problems']:
        return
    if zf.getinfo(MOD).file_size > MAX_MOD:
        bad('%s is larger than 1 MB.' % MOD)
        return
    try:
        mod = json.loads(zf.read(MOD).decode('utf-8'))
    except (ValueError, RecursionError):
        bad('%s is not valid JSON.' % MOD)
        return
    out['problems'] += mod_problems(mod)
    if out['problems']:
        return
    out['mod'] = mod
    listed = {f['path']: f for f in mod['files']}
    for n in sorted(set(listed) ^ set(files)):
        bad('%s is %s.' % (n, 'in the zip, but not in ' + MOD if n in files else 'in %s, but not in the zip' % MOD))
    for n in sorted(set(listed) & set(files)):
        data = b'' if files[n].file_size != listed[n]['size'] else zf.read(files[n])
        if len(data) != listed[n]['size'] or hashlib.sha256(data).hexdigest() != listed[n]['sha256']:
            bad('%s is not the file that %s names.' % (n, MOD))
        elif n == MAP_INFO:
            try:
                same = clean_map_info(data.decode('utf-8')) == (data, mod['maps'])
            except (BuildError, UnicodeDecodeError):
                same = False
            if not same:
                bad('%s has other lines than the map needs, or differs from %s.' % (MAP_INFO, MOD))
        elif n.lower().endswith('.upk'):
            why = package_problem(data, n)
            if why:
                bad(why)


def make(folder: str, out: str, id: str, name: str, version: str, author: str, description: str = '') -> dict:
    """Writes <out>/<id>-<version>.zip from the folder of a baked map for 1.40. The settings files and the script package of
    the bake stay out: the game gets a mod map from the clean FoxMapInfo.ini alone."""
    with open(os.path.join(folder, MAP_INFO), encoding='latin-1') as f:
        text = f.read()
    info, maps = clean_map_info(text, name if text.count(SECTION) == 1 else '')
    sources = {f: os.path.join(folder, f) for f in sorted(os.listdir(folder), key=str.upper)
               if not f.lower().endswith(('.ini', 'script_sf.upk'))}
    files = [{'path': MAP_INFO, 'size': len(info), 'sha256': hashlib.sha256(info).hexdigest()}]
    files += [{'path': f, 'size': os.path.getsize(p), 'sha256': sha256_file(p)} for f, p in sources.items()]
    mod = {'format': FORMAT, 'kind': KIND, 'game': GAME, 'id': id, 'name': name, 'version': version, 'author': author,
           'description': description, 'maps': maps, 'files': files}
    problems = mod_problems(mod)
    if problems:        # also keeps a bad id out of the file name
        raise BuildError('\n'.join(problems))
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, '%s-%s.zip' % (id, version))
    new = path + '.new'
    try:
        with zipfile.ZipFile(new, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=False) as zf:
            for n, source in [(MOD, json.dumps(mod, indent=2, ensure_ascii=False).encode('utf-8') + b'\n'), (FILES + MAP_INFO, info),
                              *((FILES + f, p) for f, p in sources.items())]:
                zi = zipfile.ZipInfo(n, date_time=ZIP_DATE)
                zi.compress_type = zipfile.ZIP_DEFLATED
                if isinstance(source, str):
                    with open(source, 'rb') as f:
                        source = f.read()
                zf.writestr(zi, source)
        checked = check(new)
        if checked['problems']:
            raise BuildError('\n'.join(checked['problems']))
        os.replace(new, path)
    except zipfile.LargeZipFile as ex:
        raise BuildError('The zip is larger than 2 GB.') from ex
    finally:
        if os.path.exists(new):
            os.remove(new)
    return dict(checked, file=path)
