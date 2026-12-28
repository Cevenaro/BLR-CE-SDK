"""Lists windows of a process."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt

user32 = ctypes.WinDLL("user32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _text(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _cls(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def windows_for_pid(pid: int, visible_only: bool = True) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def add(hwnd, _):
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and (not visible_only or user32.IsWindowVisible(hwnd)):
            found.append((int(hwnd), _text(int(hwnd)), _cls(int(hwnd))))
        return True

    user32.EnumWindows(WNDENUMPROC(add), 0)
    return found


def children(hwnd: int) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def add(child, _):
        found.append((int(child), _text(int(child)), _cls(int(child))))
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(add), 0)
    return found


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom
