"""The folders of the editor and of the two games. A game without a folder is not available as a target."""
from __future__ import annotations

import ctypes
import json
import os
import re
import string

EDITOR_EXE = os.path.join('Binaries', 'Win64', 'FoxGame-x64-Release.exe')
GAMES = {'1.40': ('game140', os.path.join('Binaries', 'Win32', 'BLR.exe')),
         '3.02': ('game302', os.path.join('Binaries', 'Win32', 'FoxGame-win32-Shipping.exe'))}
COOKED = os.path.join('FoxGame', 'CookedPCConsole')
SHADER_CACHES = ('RefShaderCache-PC-D3D-SM3.upk', 'RefShaderCache-PC-D3D-SM5.upk')


class SettingsError(Exception):
    pass


def problem(folder: str, target: str) -> str:
    """Why `folder` is not a game of version `target`. Empty when it is."""
    if not folder:
        return 'The folder of Blacklight %s is not set.' % target
    if not os.path.isdir(folder):
        return 'The folder %s does not exist.' % folder
    exe = GAMES[target][1]
    if not os.path.exists(os.path.join(folder, exe)):
        return ('%s has no %s, so it is not a Blacklight %s folder. Select the folder that contains Binaries and FoxGame.'
                % (folder, exe, target))
    for n in SHADER_CACHES:
        if not os.path.exists(os.path.join(folder, COOKED, n)):
            return '%s has no %s. Repair the game first.' % (folder, os.path.join(COOKED, n))
    return ''


def root_of(folder: str, exe: str) -> str:
    """The folder that contains `exe`, for a selected folder that is up to three levels too deep or one level too high."""
    if not folder or not os.path.isdir(folder):
        return folder
    near, d = [folder], os.path.normpath(folder)
    for _ in range(3):
        d = os.path.dirname(d)
        near.append(d)
    try:
        near += sorted(e.path for e in os.scandir(folder) if e.is_dir())
    except OSError:
        pass
    return next((os.path.normpath(n) for n in near if os.path.isfile(os.path.join(n, exe))), folder)


def steam_libraries() -> list:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam') as k:
            root = winreg.QueryValueEx(k, 'InstallPath')[0]
    except (ImportError, OSError):
        return []
    out = [root]
    try:
        with open(os.path.join(root, 'steamapps', 'libraryfolders.vdf'), encoding='utf-8') as f:
            out += [p.replace('\\\\', '\\') for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except OSError:
        pass
    return list(dict.fromkeys(os.path.normpath(p) for p in out))


def fixed_drives() -> list:
    k, fixed = ctypes.windll.kernel32, 3
    return [d for d in ('%s:\\' % c for c in string.ascii_uppercase) if k.GetDriveTypeW(d) == fixed]


def find_game(target: str, near: str = '') -> str:
    """Looks for a game in the Steam libraries, next to the editor, and in the usual folders of each drive."""
    roots = [os.path.join(p, 'steamapps', 'common') for p in steam_libraries()]
    d = os.path.abspath(near) if near else ''
    for _ in range(3):
        if d and os.path.dirname(d) != d:
            d = os.path.dirname(d)
            roots.append(d)
    roots += [os.path.join(d, n) for d in fixed_drives() for n in (
        'Games', '', 'Program Files (x86)', 'Program Files', r'SteamLibrary\steamapps\common')]
    for r in dict.fromkeys(roots):
        try:
            names = sorted(n for n in os.listdir(r) if re.search(r'black\s*light|blr', n, re.I))
        except OSError:
            continue
        for n in names:
            if not problem(os.path.join(r, n), target):
                return os.path.join(r, n)
    return ''


class Settings:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self.home = os.path.dirname(self.path)      # builds, logs, exports and the search index
        self.data = {'editor': '', 'game140': '', 'game302': ''}
        try:
            with open(self.path, encoding='utf-8') as f:
                self.data.update({k: v for k, v in json.load(f).items() if isinstance(v, (str, bool, int, dict, list))})
            self._correct()
        except FileNotFoundError:
            self._detect()
            self.save()
        except ValueError as ex:
            raise SettingsError('%s is damaged: %s' % (self.path, ex)) from ex

    def _correct(self):
        for key, exe in (('editor', EDITOR_EXE), *GAMES.values()):
            self.data[key] = root_of(self.data[key], exe)

    def _detect(self):
        # The SDK folder is inside the editor folder.
        d = os.path.dirname(self.path)
        while not self.data['editor'] and os.path.dirname(d) != d:
            d = os.path.dirname(d)
            if os.path.exists(os.path.join(d, EDITOR_EXE)):
                self.data['editor'] = d
        for t, (key, _) in GAMES.items():
            self.data[key] = find_game(t, self.data['editor'])

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + '.new', 'w', encoding='utf-8') as f:
            json.dump(self.data, f, indent=2)
        os.replace(self.path + '.new', self.path)

    def set(self, **values):
        for k, v in values.items():
            if k not in self.data:
                raise SettingsError('There is no setting %s' % k)
            self.data[k] = os.path.normpath(v) if v and isinstance(v, str) else v
        self._correct()
        self.save()

    @property
    def editor(self) -> str:
        e = self.data['editor']
        if not e or not os.path.exists(os.path.join(e, EDITOR_EXE)):
            raise SettingsError('Set the folder of the community editor first. It contains %s.' % EDITOR_EXE)
        return e

    def problem(self, target: str) -> str:
        return problem(self.data[GAMES[target][0]], target)

    def game(self, target: str) -> str:
        why = self.problem(target)
        if why:
            raise SettingsError(why)
        return self.data[GAMES[target][0]]

    def status(self) -> dict:
        """The state of each target, for the menu: a target with a problem is disabled."""
        return {'editor': self.data['editor'],
                'targets': {t: {'folder': self.data[k], 'problem': self.problem(t)} for t, (k, _) in GAMES.items()}}

    def build_config(self) -> dict:
        """The folders for a conversion. A game that is not available has an empty folder."""
        g = {t: '' if self.problem(t) else self.data[k] for t, (k, _) in GAMES.items()}
        return {'editor': self.editor, 'live140': g['1.40'], 'cooked302': os.path.join(g['3.02'], COOKED) if g['3.02'] else ''}
