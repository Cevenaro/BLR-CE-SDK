"""Starts a game on a map, in a window or on a hidden desktop, takes pictures and reads the log."""
from __future__ import annotations

import ctypes as C
import ctypes.wintypes as W
import json
import os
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

    def keep_server(self):
        """Ends the server when the player closes the game. The thread keeps this process alive until then."""
        def wait():
            k.WaitForSingleObject(self.handle, 0xFFFFFFFF)
            self.stop()
        if self.server:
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
PLAYLIST = 'blrsdk-play'


def has_blrevive(game: str) -> bool:
    return all(os.path.isfile(os.path.join(game, 'Binaries', 'Win32', f)) for f in ('DINPUT8.dll', os.path.join('Modules', 'server-utils.dll')))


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
    """Starts a 3.02 server on the hidden desktop and waits until it answers. Returns (server, port)."""
    config = os.path.join(game, 'FoxGame', 'Config', 'BLRevive')
    lists = os.path.join(config, 'server_utils', 'playlists')
    os.makedirs(lists, exist_ok=True)
    with open(os.path.join(lists, PLAYLIST + '.json'), 'w', encoding='utf-8') as f:
        json.dump([{'Map': name, 'GameMode': PLAYLIST_NAMES.get(mode, mode), 'Properties': {'NumBots': bots, 'MaxBotCount': bots}}], f)
    port = free_port()
    url = 'server %s?Game=FoxGame.FoxGameMP_%s?ServerName=BLR_SDK?Port=%d?NumBots=%d?MaxPlayers=16?Playlist=%s' % (
        name, mode, port, bots, PLAYLIST)
    if os.path.isfile(os.path.join(config, 'default-Server.json')):
        url += '?config=default-Server'
    server, end = Game(exe_of(game, '3.02'), url, True), time.time() + 90
    end_with_this_process(k, server.handle)
    while server.alive() and time.time() < end:
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(('127.0.0.1', port)) == 0:
                return server, port
        time.sleep(.5)
    server.stop()
    raise BuildError('The local server of Blacklight 3.02 did not start with the map %s.' % name)


def start_map(game: str, target: str, name: str, mode: str = 'TDM', hidden: bool = False, width: int = 1280, height: int = 720,
              bots: int = 0, extra: str = '') -> Game:
    """Opens a map without a login. In 3.02, BLRevive loads the mode sublevels of a new map only on a server, so the game joins a
    local server."""
    if target == '3.02' and has_blrevive(game):
        server, port = start_server(game, name, mode, bots)
        try:
            g_ = Game(exe_of(game, target), '127.0.0.1:%d?Name=Player? -windowed -ResX=%d -ResY=%d %s%s' % (
                port, width, height, extra, ' -nosound' if hidden else ''), hidden)
        except BaseException:
            server.stop()
            raise
        g_.server = server
        return g_
    # BLRevive reads the player name up to the next question mark.
    url = '%s?Game=FoxGame.FoxGameMP_%s?Name=Player%s' % (name, mode, '?' if target == '3.02' else '')
    if bots:
        url = url.rstrip('?') + '?NumBots=%d' % bots
    args = '-windowed -ResX=%d -ResY=%d %s' % (width, height, extra)
    if target == '1.40':
        # 1.40 ignores a map on the command line, but it runs a file of console commands.
        with open(os.path.join(game, 'Binaries', START_FILE), 'w', encoding='latin-1') as f:
            f.write('open %s\n' % url)
        args += ' EXEC=' + START_FILE
    else:
        args = url + ' ' + args
    if hidden:
        args += ' -nosound'
    return Game(exe_of(game, target), args, hidden)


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


def remove_start_file(game: str):
    """Removes the console commands that start_map wrote into the 1.40 game."""
    path = os.path.join(game, 'Binaries', START_FILE)
    if os.path.exists(path):
        os.remove(path)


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
        remove_start_file(game)
    word = name.lower()
    return {'alive': alive, 'map_loaded': word in map(str.lower, levels),
            'levels': [n for n in levels if n.lower() == word or n.lower().startswith(word + '_')], 'exit_code': None if alive else code, 'windows': titles, 'pictures': pics,
            'crash_files': [os.path.join(game, 'FoxGame', 'Logs', f) for f in sorted(crash_files(game) - before)]}
