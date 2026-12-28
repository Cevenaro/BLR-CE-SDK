"""Turns converted map files into packages that the games install: a DLC folder for 1.40, a map folder for 3.02."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import time
import uuid
import zipfile

from PIL import Image, ImageDraw, ImageFont

from gear302 import dxt
from texport.net140 import Net140
from texport.port import OBJ_FLAGS, PKG_OBJ_FLAGS, guid_cache
from texport.upk import Export, Package, Prop

from .build import DATA, MODES, PLAYLIST_NAMES, BuildError

NET140 = os.path.join(DATA, 'net140.json.gz')
REFRESH, REFRESH_NAME = os.path.join(DATA, 'refresh140.upk'), 'BlrSdkMapRefresh'
CLIENT_ONLY = {'.tfc', '.bnk', '.wem', '.pck', '.int'}
ZIP_DATE = (2026, 1, 1, 0, 0, 0)


def safe_name(s: str) -> str:
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{1,40}', s):
        raise BuildError('"%s" is not a valid name. Use letters, digits and _ only.' % s)
    return s


def suffixes(name: str, stems) -> dict:
    """{sublevel suffix in lower case: file stem}"""
    return {s[len(name) + 1:].lower(): s for s in stems if s.lower().startswith(name.lower() + '_')}


def map_info(name: str, stems, friendly: str, banner: str) -> str:
    """The [<map> FoxDataProvider_MapInfo] section of a 1.40 bundle."""
    subs = suffixes(name, stems)
    # A DLC ini replaces an array on each line without a leading +.
    lines = ['[%s FoxDataProvider_MapInfo]' % name, 'FriendlyName=%s' % friendly, 'MapName=%s' % name]
    if banner:
        lines.append('PreviewImageMarkup=%s' % banner)
    lines.append('+BaseLevelStreamNames=%s' % name)
    lines += ['+BaseLevelStreamNames=%s' % subs[k] for k in ('pathing', 'audio') if k in subs]
    modes = []
    for k, (lists, modes140, _) in MODES.items():
        if k in subs:
            lines += ['+%sStreamNames=%s' % (x, subs[k]) for x in lists]
            modes += modes140
    lines += ['+SupportedGameModes=%s' % m for m in modes or MODES['spawns'][1]]
    return '\r\n'.join(lines) + '\r\n'


def modes_of(name: str, stems, target: str = '3.02') -> list:
    """The game modes of a map, from its sublevels. A map without a mode sublevel has its player starts in the main level."""
    subs = suffixes(name, stems)
    column = 1 if target == '1.40' else 2
    modes = [m for k, row in MODES.items() if k in subs for m in row[column]] or MODES['spawns'][column]
    return ['SND' if m == 'S+D' else m for m in modes]


def banner_image(path: str | None, friendly: str) -> Image.Image:
    """600x100 menu banner: the given picture cut to size, or the map name on a plain ground."""
    if path:
        img = Image.open(path).convert('RGBA')
        k = max(600 / img.width, 100 / img.height)
        img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
        x, y = (img.width - 600) // 2, (img.height - 100) // 2
        return img.crop((x, y, x + 600, y + 100))
    img = Image.new('RGBA', (600, 100), (34, 40, 48, 255))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype('segoeuib.ttf', 44)
    except OSError:
        font = ImageFont.load_default(44)
    d.text((28, 50), friendly.upper(), font=font, fill=(226, 232, 238, 255), anchor='lm')
    return img


def content_package(package: str, name: str, img: Image.Image, guid: bytes) -> Package:
    """A plain package with the banner texture <package>.UI.t_<map>. The menu loads the texture by name."""
    p = Package()
    p.flags, p.package_source, p.guid = 0x00080009, 0x85A70CCF, guid
    fn = lambda s: struct.pack('<ii', p.name(s), 0)
    p.exports.append(Export(p.import_path('Core', 'Class', 'Core.Package'), 0, 0, 'UI', 0, 0, PKG_OBJ_FLAGS, 0, [], b'\0' * 16, 0,
                            struct.pack('<iii', 0, p.name('None'), 0)))
    w, h, payload = dxt.mips(img, 'DXT5')[0]
    size = lambda n, v: Prop(n, 'IntProperty', 0, struct.pack('<i', v))
    props = [size('SizeX', w), size('SizeY', h), size('OriginalSizeX', w), size('OriginalSizeY', h),
             Prop('Format', 'ByteProperty', 0, fn('PF_DXT5'), 'EPixelFormat'), Prop('SRGB', 'BoolProperty', 0, b'', '', False),
             Prop('LODGroup', 'ByteProperty', 0, fn('TEXTUREGROUP_UI'), 'TextureGroup'),
             Prop('NeverStream', 'BoolProperty', 0, b'', '', True)]
    data = bytearray(struct.pack('<i', 1) + p.write_props(props) + struct.pack('<Iiii', 0x20, 0, -1, -1) + struct.pack('<i', 1))
    rel = len(data)
    data += struct.pack('<Iiii', 0, len(payload), len(payload), 0) + payload + struct.pack('<ii', w, h) + b'\0' * 20
    e = Export(p.import_path('Core', 'Class', 'Engine.Texture2D'), 0, 1, 't_%s' % name.lower(), 0, 0, OBJ_FLAGS, 0, [], b'\0' * 16, 0,
               bytes(data))
    e.bulk_rels = [rel]
    p.exports.append(e)
    p.depends = [[] for _ in p.exports]
    p.net_count = len(p.exports)
    return p


def refresh_package(script: str, guid) -> Package:
    """The script package with FoxDLC_MapRefresh. 1.40 fills its map list one time at the start, before it reads the DLC
    packages. This class fills the list again."""
    p = Package.load(REFRESH)
    i = next(i for i, (n, _) in enumerate(p.names) if n == REFRESH_NAME)
    p.names[i] = script, p.names[i][1]
    root = next(e for e in p.exports if p.class_of(e) == 'Package')
    root.package_guid, p.guid = guid('logical.' + script), guid('file.' + script)
    return p


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(8 << 20), b''):
            h.update(block)
    return h.hexdigest()


def write_zip(path: str, entries: dict):
    """entries: {path in the zip: file on disk}"""
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as zf:
        for rel in sorted(entries):
            zi = zipfile.ZipInfo(rel, date_time=ZIP_DATE)
            zi.compress_type = zipfile.ZIP_DEFLATED
            with open(entries[rel], 'rb') as src, zf.open(zi, 'w', force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, 8 << 20)


def bundle_140(name: str, files: dict, out: str, bundle: str = '', friendly: str = '', banner: str | None = None,
               version: str = '1.0.0', description: str = '') -> dict:
    """Writes <out>/FoxGame/DLC/PCConsole/<bundle> and the manifest dlc.json. `files`: {stem: converted file}."""
    bundle = safe_name(bundle or name + 'DLC')
    friendly = friendly or name
    folder = os.path.join(out, 'FoxGame', 'DLC', 'PCConsole', bundle)
    if os.path.exists(folder):
        shutil.rmtree(folder)
    os.makedirs(folder)
    build = uuid.uuid4().hex
    guid = lambda s: uuid.uuid5(uuid.NAMESPACE_DNS, 'blrsdk.%s.%s.%s' % (bundle, s, build)).bytes
    script, content = bundle + 'Script', bundle + 'Content'
    guids, stems = {}, []
    stock = Net140('', NET140).guids
    for stem, path in files.items():
        bank = path.lower().endswith('.bnk')
        to = os.path.join(out, 'FoxGame', 'CookedPCConsole') if bank else folder     # the only folder with banks that the game reads
        os.makedirs(to, exist_ok=True)
        shutil.copyfile(path, os.path.join(to, os.path.basename(path)))
        if not path.lower().endswith('.upk'):
            continue
        stems.append(stem)
        p = Package.load(path, bulk=False)
        guids[stem] = p.guid
        for e in p.exports:
            # A stock package stays out: another DLC can have a newer one, and this table would hide it from the client.
            if e.outer == 0 and e.export_flags & 1 and p.class_of(e) == 'Package' and e.name.lower() not in stock:
                guids.setdefault(e.name, e.package_guid)
    content_package(content, name, banner_image(banner, friendly), guid('file.' + content)).save(os.path.join(folder, content + '.upk'))
    guids[content] = guid('file.' + content)
    refresh_package(script, guid).save(os.path.join(folder, script + '_SF.upk'))
    guids[script + '_SF'], guids[script] = guid('file.' + script), guid('logical.' + script)
    with open(os.path.join(folder, 'GuidCache_%s.upk' % bundle), 'wb') as f:
        f.write(guid_cache(guids))
    ini = {
        'FoxMapInfo.ini': map_info(name, stems, friendly, '%s.UI.t_%s' % (content, name.lower()))
        + '\r\n[MapRefresh_%s FoxDLC_MapRefresh]\r\n' % bundle,
        'PCConsole-FoxEngine.ini': '[Engine.PackagesToFullyLoadForDLC]\r\n+LoadForAllGameTypes=\r\n+Package=%s_SF\r\n' % script,
        'PCConsole-FoxGame.ini': '[FoxGame.FoxDataStore_Unlockables]\r\n+ElementProviderTypes=(ProviderTag="DLC_MapRefresh_%s",'
                                 'ProviderClassName="%s.FoxDLC_MapRefresh")\r\n' % (bundle, script),
    }
    for f, text in ini.items():
        with open(os.path.join(folder, f), 'wb') as h:
            h.write(text.encode('latin-1'))
    return manifest_140(bundle, folder, out, friendly, version, description)


def manifest_140(bundle: str, folder: str, out: str, friendly: str, version: str, description: str) -> dict:
    """dlc.json, the server pack (without client-only files) and the client zip, in the format of the BLRC launcher."""
    prefix = 'FoxGame/DLC/PCConsole/%s/' % bundle
    packages, node_files, client_files, node_entries, client_entries = [], {}, {}, {}, {}
    for f in sorted(os.listdir(folder)):
        path = os.path.join(folder, f)
        digest = sha256_file(path)
        client_entries[prefix + f], client_files[f] = path, digest
        if os.path.splitext(f)[1].lower() not in CLIENT_ONLY:
            node_entries[prefix + f], node_files[f] = path, digest
        if f.lower().endswith('.upk'):
            p = Package.load(path, bulk=False)
            stem = f[:-4]
            packages.append({'file_name': f, 'package_name': stem, 'logical_name': stem[:-3] if stem.endswith('_SF') else stem,
                             'guid': p.guid.hex(), 'net_object_count': p.net_count or 0, 'sha256': digest,
                             'size': os.path.getsize(path)})
    banks = os.path.join(out, 'FoxGame', 'CookedPCConsole')
    for f in sorted(os.listdir(banks)) if os.path.isdir(banks) else ():
        rel, path = 'FoxGame/CookedPCConsole/' + f, os.path.join(banks, f)
        client_entries[rel], client_files[rel] = path, sha256_file(path)
    node_zip, client_zip = os.path.join(out, 'node-dlc.zip'), os.path.join(out, '%s-%s-client.zip' % (bundle.lower(), version))
    write_zip(node_zip, node_entries)
    write_zip(client_zip, client_entries)
    pack = lambda f: {'file': os.path.basename(f), 'size': os.path.getsize(f), 'sha256': sha256_file(f)}
    data = {'format': 1, 'dlc_id': bundle.lower(), 'name': friendly, 'version': version, 'bundle_dir': bundle,
            'description': description or '%s, built with the BLR SDK.' % friendly,
            'built_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'packages': packages, 'career_markers': [],
            'catalog_items': [], 'store_items': [], 'node_files': node_files, 'client_files': client_files,
            'node_pack': pack(node_zip), 'client_pack': pack(client_zip)}
    with open(os.path.join(out, 'dlc.json'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(json.dumps(data, indent=2, sort_keys=True) + '\n')
    return {'bundle': bundle, 'folder': folder, 'manifest': os.path.join(out, 'dlc.json'), 'client_zip': client_zip, 'node_zip': node_zip}


def bundle_302(name: str, files: dict, out: str, friendly: str = '', version: str = '1.0.0') -> dict:
    """Writes the FoxGame tree of a 3.02 map with a server playlist, and one zip."""
    friendly = friendly or name
    tree = os.path.join(out, 'FoxGame')
    if os.path.exists(tree):
        shutil.rmtree(tree)
    cooked = os.path.join(tree, 'CookedPCConsole')
    maps = os.path.join(cooked, 'Maps', name)
    os.makedirs(maps)
    stems = []
    for stem, path in files.items():
        # The engine opens a texture file cache only from CookedPCConsole itself.
        is_tfc = path.lower().endswith('.tfc')
        shutil.copyfile(path, os.path.join(cooked if is_tfc else maps, os.path.basename(path)))
        if not is_tfc:
            stems.append(stem)
    modes = modes_of(name, stems)
    names = [PLAYLIST_NAMES.get(m, m) for m in modes]
    playlists = os.path.join(tree, 'Config', 'BLRevive', 'server_utils', 'playlists')
    os.makedirs(playlists)
    with open(os.path.join(playlists, name.lower() + '.json'), 'w', encoding='utf-8') as f:
        json.dump([{'Map': name, 'GameMode': m, 'Properties': {}} for m in names], f, indent=2)
    with open(os.path.join(out, 'blredit-map.json'), 'w', encoding='utf-8') as f:
        json.dump([{'MapDisplayName': friendly, 'MapName': name, 'MagiCowName': friendly,
                    'SupportedPlaylists': names, 'Available': ['v302']}], f, indent=2)
    entries = {os.path.relpath(os.path.join(r, f), out).replace('\\', '/'): os.path.join(r, f)
               for r, _, fs in os.walk(tree) for f in fs}
    zip_path = os.path.join(out, '%s-%s-blr302.zip' % (name.lower(), version))
    write_zip(zip_path, entries)
    return {'tree': tree, 'zip': zip_path, 'modes': modes, 'playlist': name.lower(), 'files': sorted(entries)}


RUNNING = ('foxgame-win32-shipping.exe', 'blr.exe', 'blredit.exe')


ORIGINALS = 'FoxGame/blrsdk-originals'


def install(tree: str, game: str, replace: bool = False) -> dict:
    """Copies a built FoxGame tree over a game folder and records the files, so `uninstall` removes only these. A file that
    is already there and did not come from the SDK stops the install, or with `replace` moves to blrsdk-originals until
    the uninstall."""
    if not os.path.isdir(os.path.join(game, 'FoxGame')):
        raise BuildError('%s is not a game folder' % game)
    record = os.path.join(game, 'FoxGame', 'blrsdk-installed.json')
    known = json.load(open(record, encoding='utf-8')) if os.path.exists(record) else {}
    root = os.path.dirname(tree)
    todo = []
    for r, _, fs in os.walk(tree):
        for f in fs:
            src = os.path.join(r, f)
            rel = os.path.relpath(src, root).replace('\\', '/')
            if os.path.exists(os.path.join(game, rel)) and rel not in known and not replace:
                raise BuildError('%s is already in the game and is not an SDK file' % rel)
            todo.append((src, rel))
    for src, rel in todo:
        dst = os.path.join(game, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst + '.new')
        if os.path.exists(dst) and rel not in known:
            keep = os.path.join(game, ORIGINALS, rel)
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            os.replace(dst, keep)
        os.replace(dst + '.new', dst)
        known[rel] = sha256_file(dst)
    with open(record, 'w', encoding='utf-8') as f:
        json.dump(known, f, indent=1, sort_keys=True)
    return {'installed': len(todo), 'record': record}


def uninstall(game: str, contains: str = '', only=None) -> dict:
    """Removes the files that `install` recorded and that did not change since. `contains` limits the paths, `only` is a list
    of paths."""
    record = os.path.join(game, 'FoxGame', 'blrsdk-installed.json')
    if not os.path.exists(record):
        return {'removed': 0, 'kept': []}
    known = json.load(open(record, encoding='utf-8'))
    removed, kept = 0, []
    for rel in sorted(known):
        if contains.lower() not in rel.lower() or only is not None and rel not in only:
            continue
        path = os.path.join(game, rel)
        if os.path.exists(path):
            if sha256_file(path) != known[rel]:
                kept.append(rel)
                continue
            os.remove(path)
            removed += 1
            keep = os.path.join(game, ORIGINALS, rel)
            if os.path.exists(keep):
                os.replace(keep, path)
            folder = os.path.dirname(path)
            if not os.listdir(folder):
                os.rmdir(folder)
        del known[rel]
    if known:
        with open(record, 'w', encoding='utf-8') as f:
            json.dump(known, f, indent=1, sort_keys=True)
    else:
        os.remove(record)
    for folder, _, _ in os.walk(os.path.join(game, ORIGINALS), topdown=False):
        if not os.listdir(folder):
            os.rmdir(folder)
    return {'removed': removed, 'kept': kept}
