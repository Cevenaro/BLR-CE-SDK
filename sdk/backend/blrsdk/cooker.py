"""Runs the cooker of the editor for the retail platform."""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as W
import msvcrt
import os
import re
import shutil

PLATFORM = 'PCConsole'
BASE = 0x140000000
# Changes in the memory of the cooker: (address, old bytes, new bytes). Windows can load the program at another place than BASE.
PATCHES = (
    # This editor build never sets the flag that tells a commandlet from the editor. Two tests of that flag must take the
    # commandlet branch.
    (0x1410174A8, bytes.fromhex('743d833ddbbf2004007534'), b'\xeb'),       # AllocateScene: no render scene
    # Loading a GroupActor: the editor list of groups keeps the level in memory, and the cooker stops.
    (0x14172F7B9, bytes.fromhex('7526833dc23caf0300741d'), b'\xeb'),
    # Materials, their instances and terrains ask for DirectX 9, DirectX 11 and OpenGL shaders. The games have no OpenGL.
    # A material from a game would compile for it from its empty graph and lose its textures, so ask for DirectX 11 again.
    (0x140418FFE, bytes.fromhex('ba06000000eb18'), b'\xba\x04'),
    (0x14045EA72, bytes.fromhex('ba06000000eb19'), b'\xba\x04'),
    (0x1412542EA, bytes.fromhex('ba06000000eb19'), b'\xba\x04'),
)


class CookerError(Exception):
    pass


class _Startup(ctypes.Structure):
    _fields_ = [('cb', W.DWORD), ('r', W.LPWSTR), ('desktop', W.LPWSTR), ('title', W.LPWSTR)] + \
               [('d%d' % i, W.DWORD) for i in range(8)] + [('show', W.WORD), ('cr', W.WORD), ('lp', ctypes.c_void_p),
                                                        ('i', W.HANDLE), ('o', W.HANDLE), ('e', W.HANDLE)]


class _Process(ctypes.Structure):
    _fields_ = [('process', W.HANDLE), ('thread', W.HANDLE), ('pid', W.DWORD), ('tid', W.DWORD)]


class _Limits(ctypes.Structure):
    _fields_ = [('times', ctypes.c_int64 * 2), ('flags', W.DWORD), ('sizes', ctypes.c_size_t * 2), ('active', W.DWORD),
                ('affinity', ctypes.c_size_t), ('classes', W.DWORD * 2), ('io', ctypes.c_uint64 * 6), ('memory', ctypes.c_size_t * 4)]


def end_with_this_process(k, handle):
    """Windows ends the program when it closes the last handle of this job object, so a stopped service leaves no program."""
    k.CreateJobObjectW.restype = W.HANDLE
    k.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    k.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
    job = k.CreateJobObjectW(None, None)
    kill_on_close, extended = 0x2000, 9
    limits = _Limits(flags=kill_on_close)
    k.SetInformationJobObject(job, extended, ctypes.byref(limits), ctypes.sizeof(limits))
    k.AssignProcessToJobObject(job, handle)


class Cooker:
    """The cooker process. `poll` returns None while it runs, then its exit code."""

    def __init__(self, cmd: str, cwd: str):
        k = self._k = ctypes.WinDLL('kernel32', use_last_error=True)
        for n in ('ReadProcessMemory', 'WriteProcessMemory'):
            getattr(k, n).argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p]
        k.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
        k.ResumeThread.argtypes = k.CloseHandle.argtypes = [W.HANDLE]
        k.GetExitCodeProcess.argtypes = [W.HANDLE, ctypes.POINTER(W.DWORD)]
        k.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
        si, pi = _Startup(), _Process()
        si.cb = ctypes.sizeof(si)
        create_suspended, no_window = 0x4, 0x08000000
        if not k.CreateProcessW(None, ctypes.create_unicode_buffer(cmd), None, None, False,
                                create_suspended | no_window, None, cwd, ctypes.byref(si), ctypes.byref(pi)):
            raise CookerError('Cannot start the cooker: %s' % ctypes.WinError(ctypes.get_last_error()))
        self.pid, self._h = pi.pid, pi.process
        end_with_this_process(k, self._h)
        try:
            move = self._load_address() - BASE
            for address, old, new in PATCHES:
                self._patch(address + move, old, new)
        except CookerError:
            k.TerminateProcess(pi.process, 1)
            raise
        finally:
            k.ResumeThread(pi.thread)
            k.CloseHandle(pi.thread)

    def _load_address(self) -> int:
        query = ctypes.WinDLL('ntdll').NtQueryInformationProcess
        query.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.ULONG, ctypes.c_void_p]
        info, base = (ctypes.c_uint64 * 6)(), ctypes.create_string_buffer(8)
        # The second value is the address of the process block. The block holds the load address at 16.
        if query(self._h, 0, info, ctypes.sizeof(info), None) or not self._k.ReadProcessMemory(self._h, info[1] + 16, base, 8, None):
            raise CookerError('Cannot find the cooker in memory.')
        return int.from_bytes(base.raw, 'little')

    def _patch(self, address: int, old: bytes, new: bytes):
        buf = ctypes.create_string_buffer(len(old))
        if not self._k.ReadProcessMemory(self._h, address, buf, len(old), None) or buf.raw != old:
            raise CookerError('This is another build of the editor; the cooker does not know it.')
        if not self._k.WriteProcessMemory(self._h, address, new, len(new), None):
            raise CookerError('Cannot prepare the cooker: %s' % ctypes.WinError(ctypes.get_last_error()))

    def poll(self):
        if self._h is None:
            return self.returncode
        if self._k.WaitForSingleObject(self._h, 0):
            return None
        code = W.DWORD()
        self._k.GetExitCodeProcess(self._h, ctypes.byref(code))
        self._k.CloseHandle(self._h)
        self._h, self.returncode = None, code.value
        return code.value

    def stop(self):
        if self._h is not None:
            self._k.TerminateProcess(self._h, 1)


@contextlib.contextmanager
def only_one(home: str):
    """Holds the cooked folder of the editor. Every cook deletes the files of the cook before."""
    path = os.path.join(home, 'cache', 'cook.lock')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a+b') as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise CookerError('Another bake or export runs. Wait until it ends.') from None
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


COOK_SETTINGS = 'BlrSdkCookSystemSettings.ini'


def write_config(editor: str) -> str:
    """Writes the settings files of a retail cook and returns the option that selects the texture settings. The editor
    has no files for the retail platform."""
    cfg = os.path.join(editor, 'FoxGame', 'Config')
    out = os.path.join(cfg, PLATFORM, 'Cooked')
    os.makedirs(out, exist_ok=True)
    for n in ('FoxEngine.ini', 'FoxSystemSettings.ini'):
        src = os.path.join(cfg, n)
        if not os.path.exists(src):
            raise CookerError('Start the editor one time first; it writes %s.' % src)
        shutil.copyfile(src, os.path.join(out, '%s-%s' % (PLATFORM, n)))
    # For the retail platform the cooker takes the texture groups from its own process settings.
    with open(os.path.join(cfg, 'FoxSystemSettings.ini'), encoding='latin-1', newline='') as f:
        text = f.read()
    with open(os.path.join(cfg, COOK_SETTINGS), 'w', encoding='latin-1', newline='') as f:
        f.write(keep_maximum_mips(text))
    return '-SYSTEMSETTINGSINI=..\\..\\FoxGame\\Config\\%s' % COOK_SETTINGS


def keep_maximum_mips(text: str) -> str:
    """Lowers LODBias of the texture groups by one. The texture quality Maximum of both games asks for this extra mip,
    and the game draws a mip without data black. The lightmap group has no extra mip in the games."""
    return re.sub(r'(?m)^(TEXTUREGROUP_(?!Lightmap=)\w+=\([^\r\n]*?LODBias=)(-?\d+)',
                  lambda m: '%s%d' % (m.group(1), min(-1, int(m.group(2)) - 1)), text)
