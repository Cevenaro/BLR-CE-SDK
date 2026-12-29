"""Starts a game on a map, in a window or on a hidden desktop, takes pictures and reads the log."""
from __future__ import annotations

import ctypes as C
import ctypes.wintypes as W
import json
import os
import re
import socket
import struct
import threading
import subprocess
import time

import psutil
from PIL import Image

from .build import PLAYLIST_NAMES, BuildError
from .cooker import end_with_this_process

u = C.WinDLL('user32', use_last_error=True)
k = C.WinDLL('kernel32', use_last_error=True)
g = C.WinDLL('gdi32')
ps = C.WinDLL('psapi')
for f in (u.CreateDesktopW, u.GetDC, g.CreateCompatibleDC, g.CreateCompatibleBitmap, g.SelectObject, k.OpenProcess):
    f.restype = C.c_void_p
DESKTOP = 'BlrSdk'


class STARTUPINFO(C.Structure):
    _fields_ = [('cb', W.DWORD), ('r', W.LPWSTR), ('desk', W.LPWSTR), ('title', W.LPWSTR)] + [
        ('d%d' % i, W.DWORD) for i in range(8)] + [('sw', W.WORD), ('cr', W.WORD), ('lp', C.c_void_p), ('i', W.HANDLE),
                                                  ('o', W.HANDLE), ('e', W.HANDLE)]


class PROCESSINFO(C.Structure):
    _fields_ = [('p', W.HANDLE), ('t', W.HANDLE), ('pid', W.DWORD), ('tid', W.DWORD)]


class BITMAPINFO(C.Structure):
    _fields_ = [('a', W.DWORD), ('w', C.c_long), ('h', C.c_long), ('p', W.WORD), ('bc', W.WORD), ('c', W.DWORD), ('s', W.DWORD),
                ('x', C.c_long), ('y', C.c_long), ('u', W.DWORD), ('i', W.DWORD)]


def exports(path: str) -> dict:
    d = open(path, 'rb').read()
    pe, = struct.unpack_from('<I', d, 0x3c)
    n, = struct.unpack_from('<H', d, pe + 6)
    o = pe + 24 + struct.unpack_from('<H', d, pe + 20)[0]
    sec = [struct.unpack_from('<4I', d, o + 40 * i + 8) for i in range(n)]
    off = lambda r: next(r - v + a for s, v, z, a in sec if v <= r < v + max(s, z))
    e = off(struct.unpack_from('<I', d, pe + 24 + 96)[0])
    cnt, fa, na, oa = struct.unpack_from('<4I', d, e + 24)
    out = {}
    for i in range(cnt):
        s = off(struct.unpack_from('<I', d, off(na) + 4 * i)[0])
        slot = struct.unpack_from('<H', d, off(oa) + 2 * i)[0]
        out[d[s:d.index(b'\0', s)].decode()] = struct.unpack_from('<I', d, off(fa) + 4 * slot)[0]
    return out


def free_mouse(pid: int):
    """Makes the calls that lock or move the mouse do nothing in a hidden test game: the mouse belongs to the user."""
    h = C.c_void_p(k.OpenProcess(0x1F0FFF, False, pid))
    dll = os.path.join(os.environ['SystemRoot'], 'SysWOW64', 'user32.dll')
    table, base, end = exports(dll), 0, time.time() + 10
    while not base and time.time() < end:
        mods, need = (C.c_void_p * 512)(), W.DWORD()
        if ps.EnumProcessModulesEx(h, mods, C.sizeof(mods), C.byref(need), 1):
            for m in mods[:need.value // C.sizeof(C.c_void_p)]:
                b = C.create_unicode_buffer(300)
                ps.GetModuleFileNameExW(h, C.c_void_p(m), b, 300)
                if b.value.lower().endswith('user32.dll'):
                    base = m
        time.sleep(.01)
    if not base:
        raise BuildError('The test game did not load user32.dll')
    for name, args in {'ClipCursor': 4, 'SetCursorPos': 8, 'SetPhysicalCursorPos': 8, 'mouse_event': 20, 'SendInput': 12,
                       'SetForegroundWindow': 4}.items():
        code = b'\xb8\x01\0\0\0\xc2' + struct.pack('<H', args)      # mov eax, 1; ret args
        at, old, done = C.c_void_p(base + table[name]), W.DWORD(), C.c_size_t()
        if not (k.VirtualProtectEx(h, at, C.c_size_t(8), 0x40, C.byref(old))
                and k.WriteProcessMemory(h, at, code, C.c_size_t(8), C.byref(done))):
            raise BuildError('Cannot free the mouse in the test game')


class Game:
    server = None       # the local server of this game
    start_file = ''     # a file for this run only

    def __init__(self, exe: str, args: str, hidden: bool = False):
        self.exe, self.hidden = os.path.abspath(exe), hidden
        if not os.path.exists(self.exe):
            raise BuildError('There is no %s' % self.exe)
        self.desktop = u.CreateDesktopW(DESKTOP, None, None, 0, 0x10000000, None) if hidden else None
        si, pi = STARTUPINFO(), PROCESSINFO()
        si.cb, si.desk = C.sizeof(si), 'WinSta0\\' + (DESKTOP if hidden else 'Default')
        cmd = C.create_unicode_buffer('"%s" %s' % (self.exe, args))
        if not k.CreateProcessW(None, cmd, None, None, False, 0, None, os.path.dirname(self.exe), C.byref(si), C.byref(pi)):
            raise C.WinError(C.get_last_error())
        self.handle, self.pid = pi.p, pi.pid
        if hidden:
            try:
                free_mouse(self.pid)
            except Exception:
                self.stop()
                raise

    def alive(self) -> bool:
        return k.WaitForSingleObject(self.handle, 0) == 258

    def exit_code(self) -> int:
        c = W.DWORD()
        k.GetExitCodeProcess(self.handle, C.byref(c))
        return c.value

    def windows(self) -> list:
        out = []

        def visit(h, _):
            q = W.DWORD()
            u.GetWindowThreadProcessId(h, C.byref(q))
            if q.value == self.pid and u.IsWindowVisible(h):
                t, c, r = C.create_unicode_buffer(300), C.create_unicode_buffer(200), W.RECT()
                u.GetWindowTextW(h, t, 300)
                u.GetClassNameW(h, c, 200)
                u.GetClientRect(h, C.byref(r))
                out.append((h, t.value, c.value, r.right, r.bottom))
            return True
        cb = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)(visit)
        if self.hidden:
            u.EnumDesktopWindows(C.c_void_p(self.desktop), cb, 0)
        else:
            u.EnumWindows(cb, 0)
        return out

    def shot(self, path: str) -> str | None:
        """Saves a picture of the largest window; returns its title."""
        ws = [w for w in self.windows() if w[3] > 200 and w[4] > 100]
        if not ws:
            return None
        h, title, _, w, hh = max(ws, key=lambda x: x[3] * x[4])
        out = {}

        def grab():
            s = C.c_void_p(u.GetDC(h))
            d = C.c_void_p(g.CreateCompatibleDC(s))
            b = C.c_void_p(g.CreateCompatibleBitmap(s, w, hh))
            g.SelectObject(d, b)
            u.PrintWindow(h, d, 3)
            bi, buf = BITMAPINFO(40, w, -hh, 1, 32), C.create_string_buffer(w * hh * 4)
            g.GetDIBits(d, b, 0, hh, buf, C.byref(bi), 0)
            g.DeleteObject(b)
            g.DeleteDC(d)
            u.ReleaseDC(h, s)
            out['img'] = Image.frombuffer('RGB', (w, hh), buf, 'raw', 'BGRX', 0, 1)
        self._on_desktop(grab)
        if 'img' not in out:
            return None
        if out['img'].getbbox() is None:
            return None         # the hidden 1.40 game gives no picture
        out['img'].save(path)
        return title

    def _on_desktop(self, work):
        """Runs `work` on the desktop of the game. A thread can only change its desktop before it owns a window."""
        def run():
            if self.hidden:
                u.SetThreadDesktop(C.c_void_p(self.desktop))
            work()
        t = threading.Thread(target=run)
        t.start()
        t.join(20)

    def stop(self):
        if self.alive():
            k.TerminateProcess(self.handle, 0)
            k.WaitForSingleObject(self.handle, 10000)
        if self.server:
            self.server.stop()
        if self.start_file and os.path.exists(self.start_file):
            os.remove(self.start_file)

    def stop_when_closed(self):
        """Ends the server and removes the start file when the player closes the game. The thread keeps this process alive until then."""
        def wait():
            k.WaitForSingleObject(self.handle, 0xFFFFFFFF)
            self.stop()
        threading.Thread(target=wait).start()


def is_running(folder: str) -> list:
    """Process ids of games that run from `folder`."""
    import psutil
    out = []
    for p in psutil.process_iter(['pid', 'name', 'exe']):
        exe = p.info['exe'] or ''
        if exe.lower().startswith(os.path.abspath(folder).lower() + os.sep) and exe.lower().endswith('.exe'):
            out.append(p.info['pid'])
    return out


def exe_of(game: str, target: str) -> str:
    return os.path.join(game, 'Binaries', 'Win32', 'BLR.exe' if target == '1.40' else 'FoxGame-win32-Shipping.exe')


START_FILE = 'blrsdk-play.txt'
PLAY = 'blrsdk-play'


BLREVIVE = ('BLRevive.dll', 'DINPUT8.dll', os.path.join('Modules', 'server-utils.dll'))
SERVER_SECONDS = 180


def missing_blrevive(game: str) -> list:
    return [f for f in BLREVIVE if not os.path.isfile(os.path.join(game, 'Binaries', 'Win32', f))]


def server_settings(config: str) -> dict:
    """The server settings of the player for one run. BLRevive loads only the modules in its settings file, and server-utils opens
    the port of the server. `config`: the settings folder of BLRevive."""
    modules = {}
    for name in ('default-Server.json', 'default.json'):
        try:
            with open(os.path.join(config, name), encoding='utf-8-sig') as f:
                found = json.load(f)['Modules']
            if 'server-utils' in found:
                modules = dict(found)
                break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    modules['server-utils'] = {}
    return {'Logger': {'FilePath': PLAY + '.log', 'Level': 'info', 'Target': 'file'}, 'Modules': modules,
            'Server': {'Enable': True, 'AuthenticateUsers': False}}


def log_lines(log: str) -> tuple:
    """(all lines, texts of the errors) of a BLRevive log."""
    if not os.path.isfile(log):
        return [], []
    with open(log, encoding='utf-8', errors='replace') as f:
        lines = f.read().splitlines()
    return lines, [line.split(']', 3)[-1].strip() for line in lines if re.search(r'\[ *(error|critical) *\]', line)]


def server_problem(log: str, ended: bool, seconds: float) -> str:
    """Why the local 3.02 server did not answer, from its log."""
    lines, errors = log_lines(log)
    if ended:
        why = 'The server closed after %d s.' % seconds
    elif not lines:
        why = 'BLRevive did not start. Install BLRevive again with BLREdit.'
    elif not any('loaded module server-utils' in line for line in lines):
        why = 'BLRevive did not load its module server-utils. Install the module again with BLREdit.'
    else:
        why = 'The server did not answer in %d s.' % seconds
    return ' '.join([why] + [e.rstrip('.') + '.' for e in errors[-2:]] + (['The log is %s.' % log] if lines else []))


def free_port() -> int:
    for port in range(7790, 7890):
        try:
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                with socket.socket(socket.AF_INET, kind) as s:
                    s.bind(('0.0.0.0', port))
            return port
        except OSError:
            pass
    raise BuildError('There is no free port for the local server.')


def start_server(game: str, name: str, mode: str, bots: int) -> tuple:
    """Starts a 3.02 server on the hidden desktop and waits until it answers. Its settings and its playlist are files for this run
    only. Returns (server, port)."""
    config = os.path.join(game, 'FoxGame', 'Config', 'BLRevive')
    log = os.path.join(game, 'FoxGame', 'Logs', PLAY + '.log')
    files = {os.path.join(config, PLAY + '.json'): server_settings(config),
             os.path.join(config, 'server_utils', 'playlists', PLAY + '.json'):
                 [{'Map': name, 'GameMode': PLAYLIST_NAMES.get(mode, mode), 'Properties': {'NumBots': bots, 'MaxBotCount': bots}}]}
    port = free_port()
    url = ('server %s?Game=FoxGame.FoxGameMP_%s?ServerName=BLR_SDK?Port=%d?NumBots=%d?MaxPlayers=16?Playlist=%s?config=%s'
           '?blre.server.webserver.enable=true') % (name, mode, port, bots, PLAY, PLAY)
    try:
        for path, data in files.items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f)
        if os.path.exists(log):
            os.remove(log)
        server, start = Game(exe_of(game, '3.02'), url, True), time.time()
        end_with_this_process(k, server.handle)
        while server.alive() and time.time() - start < SERVER_SECONDS:
            with socket.socket() as s:
                s.settimeout(1)
                # The port opens after BLRevive read both files.
                if s.connect_ex(('127.0.0.1', port)) == 0:
                    return server, port
            if any('server-utils' in e for e in log_lines(log)[1]):
                break
            time.sleep(.5)
        ended = not server.alive()
        server.stop()
    finally:
        for path in files:
            if os.path.exists(path):
                os.remove(path)
    raise BuildError('The local server of Blacklight 3.02 did not start with the map %s. %s' % (
        name, server_problem(log, ended, time.time() - start)))


def start_map(game: str, target: str, name: str, mode: str = 'TDM', hidden: bool = False, width: int = 1280, height: int = 720,
              bots: int = 0, extra: str = '') -> Game:
    """Opens a map without a login. In 3.02, BLRevive loads the mode sublevels of a new map only on a server, so the game joins a
    local server."""
    if target == '3.02':
        missing = missing_blrevive(game)
        if missing:
            raise BuildError('Blacklight 3.02 needs BLRevive to open a map. These files are not in %s: %s. Install BLRevive with BLREdit.' % (
                os.path.join(game, 'Binaries', 'Win32'), ', '.join(missing)))
        server, port = start_server(game, name, mode, bots)
        try:
            # BLRevive reads the player name up to the next question mark.
            g_ = Game(exe_of(game, target), '127.0.0.1:%d?Name=Player? -windowed -ResX=%d -ResY=%d %s%s' % (
                port, width, height, extra, ' -nosound' if hidden else ''), hidden)
        except BaseException:
            server.stop()
            raise
        g_.server = server
        return g_
    url = '%s?Game=FoxGame.FoxGameMP_%s?Name=Player' % (name, mode)
    if bots:
        url += '?NumBots=%d' % bots
    # 1.40 ignores a map on the command line, but it runs a file of console commands.
    start_file = os.path.join(game, 'Binaries', START_FILE)
    with open(start_file, 'w', encoding='latin-1') as f:
        f.write('open %s\n' % url)
    g_ = Game(exe_of(game, target), '-windowed -ResX=%d -ResY=%d %s EXEC=%s%s' % (
        width, height, extra, START_FILE, ' -nosound' if hidden else ''), hidden)
    g_.start_file = start_file
    return g_


def remove_old_files(game: str):
    """Removes the files that Play of version 1.1.1 and older left in a game."""
    for path in (os.path.join(game, 'Binaries', START_FILE),
                 os.path.join(game, 'FoxGame', 'Config', 'BLRevive', 'server_utils', 'playlists', PLAY + '.json')):
        if os.path.exists(path):
            os.remove(path)


def crash_files(game: str) -> set:
    folder = os.path.join(game, 'FoxGame', 'Logs')
    return {f for f in os.listdir(folder) if f.lower().endswith('.dmp')} if os.path.isdir(folder) else set()


def open_levels(pid: int) -> list:
    """The map files that a game holds open. It opens a map file only when it loads the map."""
    try:
        files = [f.path for f in psutil.Process(pid).open_files()]
    except psutil.Error:
        return []
    return sorted({os.path.splitext(os.path.basename(f))[0] for f in files if f.lower().endswith(('.upk', '.fmap'))}, key=str.lower)


def test_map(game: str, target: str, name: str, mode: str = 'TDM', seconds: int = 60, shots: str = '', bots: int = 0,
             progress=print, extra: str = '') -> dict:
    """Loads a map on a hidden desktop and reports if the game stays up, with a picture every 10 seconds at the end."""
    before = crash_files(game)
    g_ = start_map(game, target, name, mode, True, bots=bots, extra=extra)
    pics, t = [], time.time()
    try:
        while time.time() - t < seconds and g_.alive():
            time.sleep(1)
            passed = int(time.time() - t)
            if shots and passed >= seconds - 25 and passed % 10 == 0:
                f = '%s_%d.png' % (shots, passed)
                if g_.shot(f):
                    pics.append(f)
                    progress('%d s: the game runs, picture %s' % (passed, os.path.basename(f)))
                else:
                    progress('%d s: the game runs' % passed)
        alive, code = g_.alive(), g_.exit_code()
        titles = [w[1] for w in g_.windows()] if alive else []
        levels = open_levels(g_.pid) if alive else []
    finally:
        g_.stop()
    word = name.lower()
    return {'alive': alive, 'map_loaded': word in map(str.lower, levels),
            'levels': [n for n in levels if n.lower() == word or n.lower().startswith(word + '_')], 'exit_code': None if alive else code, 'windows': titles, 'pictures': pics,
            'crash_files': [os.path.join(game, 'FoxGame', 'Logs', f) for f in sorted(crash_files(game) - before)]}
