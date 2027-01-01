"""The functions that the editor window, the command line and the MCP server share. As a program it reads one JSON request
for each line from the standard input and writes one JSON answer for each line."""
from __future__ import annotations

import inspect
import json
import os
import re
import sys
import threading
import traceback

from texport import port

from . import cooker, create, levels, navigation, objects, props, repair, scripts, shaders, transfer, workflow
from .build import BuildError, editor_paths
from .index import Index
from .settings import GAMES, Settings, SettingsError

SOURCES = ('1.40', '3.02', 'editor')
SCRIPT_PACKAGES = ('Core', 'Engine', 'GameFramework', 'AkAudio', 'GFxUI', 'FoxGame')


class Service:
    """Every public method is a command. `progress` receives the lines for the log."""

    def __init__(self, home: str, progress=lambda s: None):
        self.settings = Settings(os.path.join(home, 'settings.json'))
        self.home, self.progress = self.settings.home, progress
        port.USER_DIR = self._path('cache')
        os.makedirs(port.USER_DIR, exist_ok=True)
        self._packages, self._index = objects.Packages(), {}
        self._reader = None
        self._sides = transfer.Sides(self.settings, self._db)

    # Shared parts

    def _path(self, *parts) -> str:
        return os.path.join(self.home, *parts)

    def _folder(self, source: str) -> str:
        if source not in SOURCES:
            raise SettingsError('The source is 1.40, 3.02 or editor.')
        return self.settings.editor if source == 'editor' else self.settings.game(source)

    def _file(self, source: str, file: str) -> str:
        """Full path of a package. `file` is a path below the folder of the source, or a full path."""
        p = file if os.path.isabs(file) else os.path.join(self._folder(source), file)
        if not os.path.exists(p):
            raise objects.ObjectError('There is no package %s.' % p)
        return p

    def _db(self, source: str) -> Index:
        if source not in self._index:
            self._index[source] = Index(self._path('cache', 'objects-%s.db' % source))
        return self._index[source]

    def _open(self, source: str, file: str):
        return self._packages.open(self._file(source, file))

    @property
    def reader(self) -> props.Reader:
        if self._reader is None:
            self._reader = props.Reader()
        return self._reader

    def _object(self, source: str, file: str, path):
        """(package, export index) of an object, by its index or its path."""
        p = self._open(source, file)
        idx = path if isinstance(path, int) else int(path) if str(path).isdigit() else (
            p.find(path) or p.find(path[len(objects.stem_of(p.path)) + 1:]))
        if not idx or not 0 < idx <= len(p.exports):
            raise objects.ObjectError('%s has no object %s.' % (os.path.basename(p.path), path))
        return p, idx

    def _dirs(self, source: str) -> list:
        return [] if source == 'editor' else workflow.tfc_folders(self.settings, source)

    # Folders

    def clean_up(self) -> bool:
        """Removes what a stopped export left in the editor. False: another job still cooks."""
        try:
            with cooker.only_one(self.home):
                level = os.path.join(self.settings.editor, 'FoxGame', 'Content', 'Maps', transfer.HELPER + '.fmap')
                if os.path.exists(level):
                    os.remove(level)
            return True
        except (cooker.CookerError, OSError):
            return False

    def status(self) -> dict:
        """The folders of the editor and the games, and why a game is not available."""
        return dict(self.settings.status(), home=self.home)

    def set_folders(self, editor: str | None = None, game140: str | None = None, game302: str | None = None) -> dict:
        """Stores the folders. An empty text removes a game."""
        self.settings.set(**{k: v for k, v in (('editor', editor), ('game140', game140), ('game302', game302)) if v is not None})
        self._index.clear()
        return self.status()

    def find_folders(self) -> dict:
        """Looks for the games that have no folder yet."""
        from .settings import find_game
        found = {k: find_game(t, self.settings.data['editor']) for t, (k, _) in GAMES.items() if self.settings.problem(t)}
        self.settings.set(**{k: v for k, v in found.items() if v})
        return self.status()

    # Packages

    def index(self, source: str) -> dict:
        """Reads new and changed packages into the search index."""
        return self._db(source).refresh(self._folder(source), source, self.progress)

    def packages(self, source: str) -> list:
        """The packages of a game or of the editor."""
        db = self._db(source)
        if not db.packages():
            self.index(source)
        return db.packages()

    def classes(self, source: str) -> list:
        """The object classes in the packages, with the number of objects."""
        return self._db(source).classes()

    def search(self, source: str, text: str = '', classes: list = (), limit: int = 500, assets: bool = False) -> dict:
        """Objects whose path or package matches every word. `assets`: no inner objects, and each asset one time."""
        self.packages(source)
        return self._db(source).search(text, classes, limit, assets)

    def open(self, source: str, file: str) -> dict:
        """Every object of one package."""
        p = self._open(source, file)
        return {'file': p.path, 'version': p.version, 'objects': objects.rows(p)}

    def object(self, source: str, file: str, path) -> dict:
        """The properties and the facts of one object."""
        p, i = self._object(source, file, path)
        return objects.describe(p, i, self.reader)

    def picture(self, source: str, file: str, path, size: int = 512, mip: int | None = None, channel: str = 'rgb',
                out: str = '') -> dict:
        """A PNG picture of a texture or a mesh."""
        p, i = self._object(source, file, path)
        out = out or self._path('cache', 'preview-%d.png' % os.getpid())
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        return objects.preview(p, i, out, size, mip, channel, self._dirs(source))

    def geometry(self, source: str, file: str, path) -> dict:
        """The mesh for the 3D view."""
        p, i = self._object(source, file, path)
        return objects.geometry(p, i, self._path('cache', 'preview-%d.mesh' % os.getpid()))

    def export(self, source: str, file: str, paths: list, format: str = '', folder: str = '') -> dict:
        """Writes objects as files. Without a format each object gets the first format of its class."""
        folder = folder or self._path('exports', source, os.path.splitext(os.path.basename(file))[0])
        done, failed = [], []
        for n, x in enumerate(paths, 1):
            try:
                p, i = self._object(source, file, x)
                fmt = format or objects.formats(p.class_of(p.exports[i - 1]))[0]
                done.append(objects.export(p, i, folder, fmt, self.reader, self._dirs(source)))
            except Exception as ex:  # One bad object does not stop the others.
                failed.append('%s: %s' % (x, ex))
            if n % 25 == 0:
                self.progress('Exported %d of %d' % (n, len(paths)))
        return {'folder': folder, 'files': done, 'failed': failed}

    # Assets

    def import_objects(self, source: str, objects: list) -> dict:
        """Copies assets of a game into packages of the editor. Each object: [file, index] or 'Class Package.Path'."""
        return transfer.import_objects(self.settings, self._sides, source, objects, self.progress)

    def repair_package(self, file: str) -> dict:
        """Repairs a package of the editor that `packages` lists with a problem. The old file goes into the backup folder."""
        out = repair.repair(self._file('editor', file), self._path('backup'))
        self.index('editor')
        return out

    def port_analyse(self, source: str, target: str, name: str, objects: list, shaders: bool = True) -> dict:
        """What a port of assets to the other game would copy."""
        return transfer.analyse(self._sides, source, target, name, objects, shaders, self.progress)

    def port(self, source: str, target: str, name: str, objects: list, shaders: bool = True) -> dict:
        """Copies assets with everything that they use into one new package for the other game. Each object: [file, index]
        or 'Class Package.Path'."""
        return transfer.port(self.settings, self._sides, source, target, name, objects, shaders, self.progress)

    def export_assets(self, assets: list, target: str, name: str) -> dict:
        """Compiles assets of the editor, ['Class Package.Path', ...], into one new package for a game. `target`: 1.40, 3.02
        or both."""
        return transfer.export(self.settings, self._sides, assets, workflow.TARGETS if target == 'both' else [target], name, self.progress)

    def pictures(self, files: list) -> list:
        """The materials that pictures make. `files`: picture files and folders. Wall_D, Wall_N, Wall_S and Wall_E are one
        material Wall."""
        return create.materials_in(files)

    def new_materials(self, package: str, materials: list, group: str = '', blend: str = 'opaque', two_sided: bool = False,
                      tiling: float = 1.0, uses: list = ('maps', 'characters')) -> dict:
        """Makes a new package for the editor with textures and materials from pictures. Each material: {name, colour, normal,
        specular, glow} with picture files, and its own blend, two_sided, tiling and uses if they are different."""
        have = {objects.stem_of(r['file']).lower() for r in self.packages('editor')}
        out = create.new_package(self._folder('editor'), package, materials, have,
                                 dict(group=group, blend=blend, two_sided=two_sided, tiling=tiling, uses=uses))
        self.index('editor')
        return out

    def nav_maps(self, source: str) -> list:
        """The maps with a navigation mesh. Bots walk only on this mesh."""
        self.index(source)
        return navigation.maps(self._db(source))

    def nav_open(self, source: str, file: str) -> dict:
        """The navigation mesh of a map, with the spawn points and objectives, and a report of the problems."""
        self.index(source)
        return navigation.describe(self._folder(source), file, navigation.family(self._db(source), file))

    def nav_repair(self, source: str, file: str, remove: list = (), connect: list = ()) -> dict:
        """Writes a repaired copy of a game map. `remove`: polygons of the mesh, [[pylon, polygon], ...] from `nav_open`.
        `connect`: pairs that get a walk, drop or jump link, [[pylon, polygon, pylon, polygon], ...]."""
        if source == 'editor':
            raise BuildError('Change a map of the editor in the editor, and build its paths there.')
        self.index(source)
        return navigation.repair(self._folder(source), file, list(remove), list(connect), self._path(navigation.FOLDER), source)

    def nav_install(self, name: str, target: str) -> dict:
        """Puts a repaired mesh into the game. The original file moves to blrsdk-originals, and `uninstall` brings it back."""
        return navigation.install(self.home, name, target, self._folder(target))

    def ports(self) -> list:
        """The packages of earlier ports."""
        return transfer.ports(self.settings)

    def port_install(self, name: str, target: str) -> dict:
        """Copies the files of a port into the game folder."""
        return transfer.install(self.settings, name, target)

    # Scripts

    def decompile(self, source: str, all_packages: bool = False) -> dict:
        """Decompiles the script classes. `all_packages` also reads the classes in the content packages."""
        base = self._folder(source)
        cooked = os.path.join(base, 'FoxGame', 'Script' if source == 'editor' else 'CookedPCConsole')
        ext = '.u' if source == 'editor' else '.upk'
        files = [os.path.join(cooked, n + ext) for n in SCRIPT_PACKAGES]
        if all_packages:
            self.packages(source)
            have = {os.path.normcase(f) for f in files}
            more = [os.path.join(base, r['file']) for r in self._db(source).with_class('Class')]
            files += [f for f in more if os.path.normcase(f) not in have and '.fmap' not in f.lower()]
        return scripts.decompile([f for f in files if os.path.exists(f)], self._scripts(source), self.progress)

    def _scripts(self, source: str) -> str:
        if source not in SOURCES:
            raise SettingsError('The source is 1.40, 3.02 or editor.')
        return self._path('cache', 'scripts-' + source)

    def script_classes(self, source: str) -> dict:
        """The decompiled classes. Empty before the first `decompile`."""
        return scripts.listing(self._scripts(source))

    def script(self, source: str, package: str, name: str) -> dict:
        """The source text of one class."""
        return {'text': scripts.source(self._scripts(source), package, name),
                'file': os.path.join(self._scripts(source), package, name + '.uc')}

    def script_search(self, source: str, text: str, regex: bool = False, limit: int = 300) -> dict:
        """The lines of all classes that contain a text."""
        return scripts.search(self._scripts(source), text, limit, regex)

    def script_compare(self, package: str, name: str, old: str = '1.40', new: str = '3.02') -> dict:
        """The difference of one class between two versions."""
        return {'text': scripts.compare(self._scripts(old), self._scripts(new), package, name)}

    # Maps

    def maps(self) -> list:
        """The maps of the editor, with the last bake for each game. `in_game` for each game: yes, old or empty."""
        from . import bundle
        out = workflow.maps(self.settings.editor)
        games = {t: self.settings.game(t) for t in workflow.TARGETS if not self.settings.problem(t)}
        known = {t: bundle.read_record(g) for t, g in games.items()}
        for m in out:
            m['builds'], m['in_game'] = {}, {t: workflow.in_game(self.settings, m['name'], t, g, known[t]) for t, g in games.items()}
            for t in workflow.TARGETS:
                b = workflow.last_build(self.settings, m['name'], t)
                if b:
                    done = os.path.getmtime(os.path.join(b['folder'], workflow.RESULT))
                    m['builds'][t] = {'time': b['time'], 'problems': len(b['problems']), 'old': done < m['time'], 'folder': b['folder'],
                                      'zip': workflow.zip_of(b)}
        return out

    def game_maps(self, source: str) -> list:
        """The maps of a game, [{name, files, level}]. The first file is the main level, and `level` is the file of the map that
        open_level made in the editor, if any."""
        self.index(source)
        maps = editor_paths(self.settings.editor)['maps']
        out = levels.game_maps(self._db(source))
        for m in out:
            new = levels.new_name(source, m['name'])
            level = os.path.join(maps, new, new + '.fmap')
            m['level'] = level if os.path.isfile(level) else ''
        return out

    def add_shaders(self, name: str) -> dict:
        """Gives a finished 3.02 map the DirectX 9 and DirectX 11 shaders that the game lacks, from the 1.40 game. The game loads them
        from small packages next to the map. The map and the shader caches of the game do not change, and `uninstall` removes
        the packages."""
        found = {}
        for source in ('3.02', '1.40'):
            self.index(source)
            found[source] = next((m['files'] for m in levels.game_maps(self._db(source)) if m['name'].lower() == name.lower()), [])
        if not found['3.02']:
            raise BuildError('Blacklight 3.02 has no map %s.' % name)
        full = {k: [os.path.join(self._folder(k), f) for f in v] for k, v in found.items()}
        return shaders.add(self.settings, name, full['3.02'], full['1.40'], self.progress)

    def open_level(self, source: str, name: str, replace: bool = False) -> dict:
        """Turns a finished map of a game into levels for the editor: a text with the actors of each level, and the assets that
        the editor does not have. The editor window makes the levels from the texts."""
        return levels.open_level(self.settings, self._sides, source, name, replace, self.progress)

    def add_kismet(self, source: str, name: str) -> dict:
        """Puts the Kismet of the game map into the levels, after the editor saved them and before it opens them again."""
        return levels.add_kismet(self.settings, self._sides, source, name, self.progress)

    def opened_level(self, source: str, name: str) -> dict:
        """The result of the last open_level for a map."""
        return levels.opened(self.settings, source, name)

    def bake(self, map: str, targets: list, name: str = '', version: str = '1.0.0', banner: str = '') -> dict:
        """Bakes a map for 1.40, 3.02 or both, checks the result and packs it."""
        return workflow.bake(self.settings, map, targets, name, version, banner, self.progress)

    def build(self, map: str, target: str) -> dict:
        """The report of the last bake."""
        b = workflow.last_build(self.settings, map, target)
        if not b:
            raise SettingsError('%s has no bake for %s.' % (map, target))
        return b

    def install(self, map: str, target: str) -> dict:
        """Copies a baked map into the game folder."""
        return workflow.install(self.settings, map, target)

    def remove(self, map: str, target: str) -> dict:
        """Takes one baked map out of the game folder."""
        return workflow.remove(self.settings, map, target)

    def mod_details(self, map: str) -> dict:
        """The id, name, version, author and description that the mod zip of a map had last, or a proposal."""
        return workflow.mod_details(self.settings, map)

    def mod_zip(self, map: str, id: str = '', name: str = '', version: str = '', author: str = '', description: str = '') -> dict:
        """Packs the last 1.40 bake of a map as one mod zip for players and servers, and checks it."""
        return workflow.mod_zip(self.settings, map, id, name, version, author, description, self.progress)

    def check_mod_zip(self, file: str) -> dict:
        """Tests a mod zip against the rules for map mods. Without problems it is ready for an upload."""
        from . import modzip
        return modzip.check(file)

    def uninstall(self, target: str, contains: str = '') -> dict:
        """Removes the files that the SDK copied into the game folder."""
        from . import bundle, play
        if not contains:
            play.remove_old_files(self.settings.game(target))
        return bundle.uninstall(self.settings.game(target), contains)

    def installed(self, target: str) -> list:
        """The files of the SDK in the game folder."""
        return workflow.installed(self.settings, target)

    def mods(self, target: str) -> list:
        """The packages in the game folder that are not part of the released game, for each mod, with conflicts."""
        from . import modcheck
        return modcheck.overview(self.settings, self._sides.get(target, self.progress), self.progress)

    def check_mod(self, target: str, name: str) -> dict:
        """Reads every texture of a mod, and looks for the shaders and the objects that the mod uses."""
        from . import modcheck
        return modcheck.check(self.settings, self._sides.get(target, self.progress), name, self.progress)

    def remove_mods(self, target: str, names: list) -> dict:
        """Removes mods that the SDK copied into the game folder."""
        from . import modcheck
        return modcheck.remove(self.settings, self._sides.get(target, self.progress), names)

    def play(self, map: str, target: str, mode: str = '', bots: int = 0) -> dict:
        """Installs a baked map and opens it in the game."""
        return workflow.play_map(self.settings, map, target, mode, bots)

    def test(self, map: str, target: str, mode: str = '', seconds: int = 60) -> dict:
        """Loads a baked map in the game without a window and takes pictures."""
        return workflow.test_map(self.settings, map, target, mode, seconds, self.progress)

    def commands(self) -> list:
        """Every command with its parameters."""
        out = []
        for n, f in inspect.getmembers(type(self), inspect.isfunction):
            if not n.startswith('_'):
                sig = inspect.signature(f)
                out.append({'name': n, 'help': (inspect.getdoc(f) or '').split('\n')[0],
                            'params': [str(p) for k, p in sig.parameters.items() if k != 'self']})
        return out


def call(service: Service, name: str, params: dict):
    f = getattr(service, name, None)
    if name.startswith('_') or not callable(f) or not inspect.ismethod(f):
        raise ValueError('There is no command %s.' % name)
    return f(**params)


def message(ex: Exception) -> str:
    text = str(ex) or type(ex).__name__
    plain = isinstance(ex, (OSError, ValueError)) or type(ex).__module__.startswith('blrsdk')
    return text if plain else '%s: %s' % (type(ex).__name__, text)


def serve(home: str):
    """Answers requests until the input ends. Each request: {"id", "method", "params"}."""
    out = sys.stdout
    sys.stdout = sys.stderr
    lock, now = threading.Lock(), {'id': None}

    def send(d):
        with lock:
            out.write(json.dumps(d) + '\n')
            out.flush()
    service = Service(home, lambda s: send({'id': now['id'], 'log': str(s)}))
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        now['id'] = req.get('id')
        try:
            send({'id': now['id'], 'result': call(service, req['method'], req.get('params') or {})})
        except Exception as ex:
            traceback.print_exc()
            send({'id': now['id'], 'error': message(ex)})


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    home = os.environ.get('BLRSDK_HOME') or os.path.dirname(os.path.dirname(
        sys.executable if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))))
    if argv[:1] == ['--home']:
        home = argv[1]
        del argv[:2]
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stdin.reconfigure(encoding='utf-8')
    if argv[:1] == ['serve']:
        serve(home)
        return 0
    if argv[:1] == ['mcp']:
        os.environ.setdefault('BLRSDK_HOME', home)
        from cemcp.server import main as run
        run()
        return 0
    s = Service(home, lambda x: print(x, file=sys.stderr))
    if not argv or argv[0] in ('help', '--help', '-h'):
        print('blrsdk <command> [name=value ...]\n')
        for c in s.commands():
            print('  %-16s %s\n  %-16s   %s' % (c['name'], c['help'], '', ', '.join(c['params'])))
        return 0
    try:
        params = {}
        for a in argv[1:]:
            k, eq, v = a.partition('=')
            if not eq:
                raise ValueError('Write each parameter as name=value. "%s" has no name.' % a)
            params[k] = json.loads(v) if re.match(r'^(\[.*\]|\{.*\}|-?\d+|true|false|null)$', v) else v
        print(json.dumps(call(s, argv[0], params), indent=1, ensure_ascii=False))
        return 0
    except Exception as ex:
        print('ERROR: %s' % message(ex), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
