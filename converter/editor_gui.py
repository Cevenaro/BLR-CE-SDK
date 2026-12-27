"""Win32 helpers for a Community Editor copy."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.EnumChildWindows.argtypes = [wt.HWND, WNDENUMPROC, wt.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.FindWindowExW.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowExW.restype = wt.HWND
user32.GetDlgItem.argtypes = [wt.HWND, ctypes.c_int]
user32.GetDlgItem.restype = wt.HWND
user32.SetFocus.argtypes = [wt.HWND]
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.GetForegroundWindow.restype = wt.HWND
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.SetActiveWindow.argtypes = [wt.HWND]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.mouse_event.argtypes = [wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_ulong]
kernel32.GetCurrentThreadId.restype = wt.DWORD
user32.GetWindowThreadProcessId.restype = wt.DWORD

BM_CLICK = 0x00F5
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
IDOK = 1
SW_RESTORE = 9
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_MENU = 0x12
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_TAB = 0x09
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_BACK = 0x08
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010

DIALOG_TITLES = {
    "Startup Tip",
    "Load Errors",
    "Welcome",
    "Message",
    "Warning",
    "Error",
    "Save",
    "Confirm",
}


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

    def _cb(hwnd, _lp):
        proc_id = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value != pid:
            return True
        if visible_only and not user32.IsWindowVisible(hwnd):
            return True
        found.append((int(hwnd), _text(int(hwnd)), _cls(int(hwnd))))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found


def children(hwnd: int) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def _cb(child, _lp):
        found.append((int(child), _text(int(child)), _cls(int(child))))
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(_cb), 0)
    return found


def focus(hwnd: int) -> None:
    fg = user32.GetForegroundWindow()
    cur = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    target = user32.GetWindowThreadProcessId(hwnd, None)
    if other:
        user32.AttachThreadInput(cur, other, True)
    user32.AttachThreadInput(cur, target, True)
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.SetActiveWindow(hwnd)
    user32.SetFocus(hwnd)
    if other:
        user32.AttachThreadInput(cur, other, False)
    user32.AttachThreadInput(cur, target, False)


def send_key(vk: int, down: bool = True) -> None:
    user32.keybd_event(vk, 0, 0 if down else KEYEVENTF_KEYUP, 0)


def tap(vk: int) -> None:
    send_key(vk, True)
    time.sleep(0.05)
    send_key(vk, False)


def chord(mod: int, vk: int) -> None:
    send_key(mod, True)
    time.sleep(0.04)
    tap(vk)
    send_key(mod, False)


def type_text(text: str) -> None:
    extra = ctypes.c_ulong(0)

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("ki", KEYBDINPUT), ("pad", ctypes.c_ubyte * 8)]

    send = user32.SendInput
    send.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    send.restype = wt.UINT
    for ch in text:
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = INPUT()
            inp.type = 1
            inp.ki = KEYBDINPUT(0, ord(ch), flags, 0, ctypes.pointer(extra))
            send(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.01)


def click_xy(x: int, y: int, right: bool = False) -> None:
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    down = MOUSEEVENTF_RIGHTDOWN if right else MOUSEEVENTF_LEFTDOWN
    up = MOUSEEVENTF_RIGHTUP if right else MOUSEEVENTF_LEFTUP
    user32.mouse_event(down, 0, 0, 0, 0)
    time.sleep(0.04)
    user32.mouse_event(up, 0, 0, 0, 0)


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def click_named_button(hwnd: int, names: tuple[str, ...]) -> str:
    for child, text, cls in children(hwnd):
        if cls.lower() == "button" and text.replace("&", "") in names:
            user32.SendMessageW(child, BM_CLICK, 0, 0)
            return text
    ok = user32.GetDlgItem(hwnd, IDOK)
    if ok:
        user32.SendMessageW(ok, BM_CLICK, 0, 0)
        return "IDOK"
    return ""


def dismiss_dialogs(pid: int) -> list[str]:
    actions: list[str] = []
    for hwnd, title, cls in windows_for_pid(pid):
        if title not in DIALOG_TITLES and "Tip" not in title and "Error" not in title and "Welcome" not in title:
            continue
        focus(hwnd)
        time.sleep(0.15)
        clicked = click_named_button(hwnd, ("OK", "Close", "Yes", "Continue"))
        if clicked:
            actions.append(f"{title}:click:{clicked}")
        else:
            tap(VK_RETURN)
            actions.append(f"{title}:enter")
        time.sleep(0.2)
        if user32.IsWindowVisible(hwnd):
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            actions.append(f"{title}:wm_close")
        time.sleep(0.2)
        if user32.IsWindowVisible(hwnd):
            focus(hwnd)
            tap(VK_ESCAPE)
            actions.append(f"{title}:escape")
    return actions


def screenshot(pid: int, dest: Path) -> str:
    hwnd = 0
    for cand, title, _cls_name in windows_for_pid(pid):
        if "Unreal Editor" in title or "Blacklight" in title:
            hwnd = cand
            break
    if not hwnd:
        wins = windows_for_pid(pid)
        hwnd = wins[0][0] if wins else 0
    if not hwnd:
        return ""
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    from PIL import ImageGrab

    img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest)
    return str(dest)


def editor_hwnd(pid: int) -> int:
    for hwnd, title, _cls_name in windows_for_pid(pid):
        if "Unreal Editor" in title:
            return hwnd
    return 0
