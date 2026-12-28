"""Win32 control of the editor copy: native menu, command bar, dialogs, window capture.

Everything here posts messages to the editor's own windows. It does not move the mouse,
send keystrokes, or need the editor in front. Do not add Ctrl+S: in this editor it is
Brush > CSG Subtract, not Save.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from pathlib import Path
from typing import Callable

from .windows import children, window_rect, windows_for_pid

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


def _bind(func, restype, *argtypes) -> None:
    func.restype = restype
    func.argtypes = list(argtypes)


_bind(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_bind(
    user32.SendMessageTimeoutW,
    ctypes.c_ssize_t,
    wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_void_p, wt.UINT, wt.UINT,
    ctypes.POINTER(ctypes.c_size_t),
)
_bind(user32.IsWindow, wt.BOOL, wt.HWND)
_bind(user32.IsWindowVisible, wt.BOOL, wt.HWND)
_bind(user32.IsWindowEnabled, wt.BOOL, wt.HWND)
_bind(user32.IsIconic, wt.BOOL, wt.HWND)
_bind(user32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
_bind(user32.GetParent, wt.HWND, wt.HWND)
_bind(user32.GetClassNameW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_bind(user32.GetMenu, wt.HMENU, wt.HWND)
_bind(user32.GetSubMenu, wt.HMENU, wt.HMENU, ctypes.c_int)
_bind(user32.GetMenuItemCount, ctypes.c_int, wt.HMENU)
_bind(user32.GetMenuItemID, wt.UINT, wt.HMENU, ctypes.c_int)
_bind(user32.GetMenuStringW, ctypes.c_int, wt.HMENU, wt.UINT, wt.LPWSTR, ctypes.c_int, wt.UINT)
_bind(user32.GetWindowDC, wt.HDC, wt.HWND)
_bind(user32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HDC)
_bind(user32.PrintWindow, wt.BOOL, wt.HWND, wt.HDC, wt.UINT)
_bind(gdi32.CreateCompatibleDC, wt.HDC, wt.HDC)
_bind(gdi32.CreateCompatibleBitmap, wt.HBITMAP, wt.HDC, ctypes.c_int, ctypes.c_int)
_bind(gdi32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_bind(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_bind(gdi32.DeleteDC, wt.BOOL, wt.HDC)
_bind(
    gdi32.GetDIBits,
    ctypes.c_int,
    wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
)

WM_SETTEXT = 0x000C
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_COMMAND = 0x0111
BM_CLICK = 0x00F5
CB_GETCURSEL = 0x0147
CB_SETCURSEL = 0x014E
CBN_SELCHANGE = 1
VK_RETURN = 0x0D
MF_BYPOSITION = 0x0400
SMTO_ABORTIFHUNG = 0x0002
SW_SHOWNOACTIVATE = 4
PW_RENDERFULLCONTENT = 2

BUILD_DIALOG = "Building Map..."
LIGHTING_DIALOG = "Lighting Build Options"
SAVE_PACKAGES_DIALOG = "Save Packages"
PROGRESS_DIALOGS = (BUILD_DIALOG, "Please Wait...")

DIALOG_TITLES = (
    "Startup Tip",
    "Load Errors",
    "Welcome",
    "Message",
    "Map Check",
    BUILD_DIALOG,
    LIGHTING_DIALOG,
    SAVE_PACKAGES_DIALOG,
    "Save As",
    "Open",
)

# Safe to close without losing work. BUILD_DIALOG must stay out: its button is Stop Build.
DISMISSIBLE = {
    "Load Errors": ("OK", "Close"),
    "Startup Tip": ("OK", "Close"),
    "Welcome": ("OK", "Close"),
    "Map Check": ("Close",),
    "Updating Changed Materials": ("Cancel",),
    "Message": ("OK", "Close"),
}

LIGHTING_QUALITY = ("preview", "medium", "high", "production")


def ensure_dpi() -> None:
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()


def wait_for(check: Callable[[], object], timeout_s: float, interval: float = 0.2):
    """Return the first truthy result of check(), or its last result at the deadline."""
    deadline = time.monotonic() + timeout_s
    while True:
        result = check()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(interval)


def _send(hwnd: int, msg: int, wparam: int = 0, lparam=None) -> int:
    """SendMessage that cannot hang this server when the editor is busy."""
    out = ctypes.c_size_t()
    if not user32.SendMessageTimeoutW(
        hwnd, msg, wparam, lparam, SMTO_ABORTIFHUNG, 5000, ctypes.byref(out)
    ):
        raise RuntimeError("the editor did not respond within 5s; it may be busy or hung")
    return out.value


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


# --- windows and dialogs ---------------------------------------------------------------


def visible_windows(pid: int) -> list[dict]:
    return [
        {"hwnd": hwnd, "title": title, "class": cls}
        for hwnd, title, cls in windows_for_pid(pid, True)
    ]


def editor_frame(pid: int) -> dict | None:
    for item in visible_windows(pid):
        if "Unreal Editor" in item["title"] and item["class"] != "SplashScreenClass":
            return item
    return None


def splash_visible(pid: int) -> bool:
    return any("Splash" in item["class"] for item in visible_windows(pid))


def frame_hwnd(pid: int) -> int:
    frame = editor_frame(pid)
    return int(frame["hwnd"]) if frame else 0


def _require_frame(pid: int) -> int:
    hwnd = frame_hwnd(pid)
    if not hwnd:
        raise RuntimeError("editor window not found; it may still be loading")
    return hwnd


def editor_title(pid: int) -> str:
    frame = editor_frame(pid)
    return frame["title"] if frame else ""


def current_map_from_title(title: str) -> str | None:
    marker = " - Unreal Editor"
    if marker in title:
        return title.split(marker, 1)[0].strip() or None
    return "Untitled" if title.startswith("Unreal Editor") else None


def frame_enabled(pid: int) -> bool:
    """False while a modal dialog or a build owns the editor."""
    hwnd = frame_hwnd(pid)
    return bool(hwnd and user32.IsWindowEnabled(hwnd))


def is_busy(pid: int) -> bool:
    """The editor is loading or building, as opposed to waiting for an answer."""
    return any(title in PROGRESS_DIALOGS for _h, title, _c in windows_for_pid(pid, True))


def confirm_notes(pid: int) -> None:
    """Confirms a message with only an OK button that stops a running step, such as the size note of a save."""
    note = find_window(pid, "Message") if is_busy(pid) else 0
    if note:
        press(note, "OK")


def wait_idle(pid: int, timeout_s: float) -> bool:
    """Wait until the editor accepts input or a dialog needs an answer. False on timeout."""

    def settled() -> bool:
        confirm_notes(pid)
        if is_busy(pid):
            return False
        return frame_enabled(pid) or bool(dialog_report(pid)["dialogs"])

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        # Progress windows open and close between load steps, so ask twice.
        if settled():
            time.sleep(0.4)
            if settled():
                return True
        time.sleep(0.2)
    return False


def find_window(pid: int, title: str) -> int:
    for hwnd, text, _cls in windows_for_pid(pid, True):
        if text == title:
            return hwnd
    return 0


def dialog_text(hwnd: int) -> str:
    """Static text of a dialog, which is where the editor puts the actual message."""
    parts = [text for _h, text, cls in children(hwnd) if cls == "Static" and text]
    return " ".join(parts)[:600]


def dialog_report(pid: int) -> dict:
    dialogs = []
    for hwnd, title, cls in windows_for_pid(pid, True):
        if title in DIALOG_TITLES or cls == "#32770":
            dialogs.append({"title": title, "text": dialog_text(hwnd)})
    return {
        "blocked": bool(frame_hwnd(pid)) and not frame_enabled(pid),
        "building": bool(find_window(pid, BUILD_DIALOG)),
        "dialogs": dialogs,
    }


def press(hwnd: int, *labels: str) -> str:
    """Post a click to an exactly named button. No default-button fallback, on purpose."""
    for child, text, cls in children(hwnd):
        if cls.lower() == "button" and text.replace("&", "") in labels:
            user32.PostMessageW(child, BM_CLICK, 0, 0)
            return text.replace("&", "")
    return ""


def dismiss_known_dialogs(pid: int) -> list[str]:
    """Close informational dialogs only. Never stops a build and never answers a save prompt."""
    actions: list[str] = []
    for _ in range(8):
        hit = False
        for hwnd, title, _cls in windows_for_pid(pid, True):
            labels = DISMISSIBLE.get(title)
            if not labels:
                continue
            text = dialog_text(hwnd) if title == "Message" else ""
            clicked = press(hwnd, *labels)
            if not clicked:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                clicked = "close"
            actions.append(f"{title}: {clicked}" + (f" ({text})" if text else ""))
            wait_for(lambda h=hwnd: not user32.IsWindowVisible(h), 2)
            hit = True
        if not hit:
            break
    return actions


def require_ready(pid: int) -> int:
    """Return the frame hwnd, or explain which dialog or build is in the way."""
    hwnd = _require_frame(pid)
    if find_window(pid, BUILD_DIALOG):
        raise RuntimeError("a build is running; poll job_status until it finishes")
    if not wait_idle(pid, 30):
        raise RuntimeError("the editor is still loading; try again shortly")
    dismiss_known_dialogs(pid)
    if not wait_for(lambda: frame_enabled(pid), 3):
        names = [d["title"] for d in dialog_report(pid)["dialogs"]]
        raise RuntimeError(f"the editor is blocked by a dialog: {names}; see screenshot_editor")
    return hwnd


# --- native menu -----------------------------------------------------------------------


def _clean_label(text: str) -> str:
    label = text.split("\t", 1)[0].replace("&", "").strip()
    return label[:-3].rstrip() if label.endswith("...") else label


def menu_items(pid: int) -> list[dict]:
    """Every menu command as {'path': 'Build > Lighting', 'id': 6685, 'shortcut': ...}."""
    rows: list[dict] = []

    def walk(menu: int, prefix: tuple[str, ...]) -> None:
        for index in range(user32.GetMenuItemCount(menu)):
            buf = ctypes.create_unicode_buffer(512)
            user32.GetMenuStringW(menu, index, buf, 512, MF_BYPOSITION)
            if not buf.value:
                continue
            path = (*prefix, _clean_label(buf.value))
            sub = user32.GetSubMenu(menu, index)
            if sub:
                walk(sub, path)
                continue
            row = {"path": " > ".join(path), "id": user32.GetMenuItemID(menu, index)}
            if "\t" in buf.value:
                row["shortcut"] = buf.value.split("\t", 1)[1]
            rows.append(row)

    menu = user32.GetMenu(_require_frame(pid))
    if menu:
        walk(menu, ())
    return rows


def find_menu_item(pid: int, path: str) -> dict:
    want = " > ".join(_clean_label(part) for part in path.split(">")).lower()
    items = menu_items(pid)
    for item in items:
        if item["path"].lower() == want:
            return item
    leaf = want.rsplit(" > ", 1)[-1]
    near = [item["path"] for item in items if leaf in item["path"].lower()][:8]
    raise ValueError(f"no menu item {path!r}. Close matches: {near}")


def menu_command(pid: int, path: str) -> dict:
    """Run a menu item by path. Returns at once; the caller waits for the effect."""
    hwnd = require_ready(pid)
    item = find_menu_item(pid, path)
    user32.PostMessageW(hwnd, WM_COMMAND, item["id"], 0)
    return item


# --- command bar -----------------------------------------------------------------------


def find_command_edit(pid: int) -> int:
    hwnd = frame_hwnd(pid)
    if not hwnd:
        return 0
    left, _top, _right, bottom = window_rect(hwnd)
    found = []
    for child, text, cls in children(hwnd):
        if cls.lower() != "edit" or text.startswith("DrawScale"):
            continue
        c_left, c_top, _r, _b = window_rect(child)
        # The Command bar sits on the bottom-left edge of the editor frame.
        if c_top >= bottom - 80 and c_left <= left + 200:
            found.append((c_top, c_left, child))
    return max(found)[2] if found else 0


def exec_command(pid: int, command: str) -> dict:
    """Run a console command through the Command bar."""
    command = command.strip()
    if not command:
        raise ValueError("command is empty")
    hwnd = require_ready(pid)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        time.sleep(0.3)
    edit = find_command_edit(pid)
    if not edit:
        raise RuntimeError("Command bar not found in the editor window")
    _send(edit, WM_SETTEXT, 0, command)
    user32.PostMessageW(edit, WM_KEYDOWN, VK_RETURN, 0x001C0001)
    user32.PostMessageW(edit, WM_KEYUP, VK_RETURN, 0xC01C0001 - (1 << 32))
    time.sleep(0.3)
    return {
        "command": command,
        "editor_title": editor_title(pid),
        "dialogs": dialog_report(pid),
    }


# --- saving ----------------------------------------------------------------------------


def modified_packages(pid: int) -> list[str]:
    """Names of packages with unsaved changes, read from File > Save Modified, then cancelled."""
    menu_command(pid, "File > Save Modified")
    hwnd = wait_for(lambda: find_window(pid, SAVE_PACKAGES_DIALOG), 2.5)
    if not hwnd:
        return []
    names = [
        text
        for _h, text, cls in children(hwnd)
        if cls == "Static" and text and not text.startswith("Select Packages")
    ]
    if not press(hwnd, "Cancel"):
        raise RuntimeError("Save Packages dialog has no Cancel button")
    wait_for(lambda: not find_window(pid, SAVE_PACKAGES_DIALOG), 5)
    return names or ["(unnamed package)"]


def _mtime(path: Path) -> int:
    return path.stat().st_mtime_ns if path.is_file() else 0


def _wait_saved(pid: int, dest: Path, before: int, timeout_s: float) -> bool:
    return bool(
        wait_for(lambda: _mtime(dest) > before and frame_enabled(pid), timeout_s, 0.3)
    )


def save_current(pid: int, dest: Path, timeout_s: float = 60) -> bool:
    """Save the open level to the file it came from.

    MAP IMPORTADD detaches the level from its file, and Save Current Level then opens Save As.
    Answer that dialog with the same path.
    """
    before = _mtime(dest)
    menu_command(pid, "File > Save Current Level")
    wait_for(
        lambda: confirm_notes(pid) or find_window(pid, "Save As") or (_mtime(dest) > before and frame_enabled(pid)),
        timeout_s,
        0.3,
    )
    dialog = find_window(pid, "Save As")
    if dialog:
        return _finish_save_as(pid, dialog, dest, before, timeout_s)
    return _mtime(dest) > before


def save_all(pid: int, dest: Path, timeout_s: float = 120) -> list[str]:
    """Save the open level `dest` and its loaded sublevels. Returns the changed files of the folder."""
    before = {f: _mtime(f) for f in dest.parent.glob("*.fmap")}
    menu_command(pid, "File > Save All Levels (Force)")
    wait_for(lambda: confirm_notes(pid) or _mtime(dest) > before[dest], timeout_s, 0.1)
    # The progress window closes for a moment between two levels, so the files must stay the same for two seconds.
    last, since, end = {}, time.monotonic(), time.monotonic() + timeout_s
    while time.monotonic() < end:
        confirm_notes(pid)
        now = {f: _mtime(f) for f in before}
        if now != last or not frame_enabled(pid) or is_busy(pid):
            last, since = now, time.monotonic()
        elif time.monotonic() - since > 2:
            break
        time.sleep(0.2)
    return sorted(f.name for f, t in before.items() if last.get(f, t) > t)


def _file_name_edit(dialog: int) -> int:
    for child, _text, cls in children(dialog):
        if cls != "Edit":
            continue
        combo = user32.GetParent(child)
        holder = user32.GetParent(combo)
        if _class_name(combo) != "ComboBox":
            continue
        # Save As uses the first shape, Open the second. The address bar matches neither.
        if _class_name(holder) == "FloatNotifySink" or (
            _class_name(holder) == "ComboBoxEx32" and user32.GetParent(holder) == dialog
        ):
            return child
    return 0


def _finish_save_as(pid: int, dialog: int, dest: Path, before: int, timeout_s: float) -> bool:
    edit = wait_for(lambda: _file_name_edit(dialog), 5)
    if not edit:
        press(dialog, "Cancel")
        raise RuntimeError("Save As file name box not found")
    _send(edit, WM_SETTEXT, 0, str(dest))
    press(dialog, "Save")
    confirm = wait_for(
        lambda: find_window(pid, "Confirm Save As") or not user32.IsWindow(dialog), 5
    )
    if confirm is not True and confirm:
        press(confirm, "Yes")
    return _wait_saved(pid, dest, before, timeout_s)


def save_as(pid: int, dest: Path, timeout_s: float = 60) -> bool:
    before = _mtime(dest)
    menu_command(pid, "File > Save As")
    dialog = wait_for(lambda: find_window(pid, "Save As"), 8)
    if not dialog:
        raise RuntimeError("the Save As dialog did not open")
    return _finish_save_as(pid, dialog, dest, before, timeout_s)


def open_file(pid: int, path: Path, discard_changes: bool, timeout_s: float) -> bool:
    """Open a map with File > Open. A console MAP LOAD works too but leaves the old window title."""
    if not path.is_file():
        raise FileNotFoundError(f"{path} does not exist")
    menu_command(pid, "File > Open")

    def next_step():
        return find_window(pid, "Open") or find_window(pid, SAVE_PACKAGES_DIALOG)

    dialog = wait_for(next_step, 8)
    if not dialog:
        raise RuntimeError("the Open dialog did not appear")
    edit = 0
    if find_window(pid, "Open"):
        edit = wait_for(lambda: _file_name_edit(dialog), 5)
        if not edit:
            press(dialog, "Cancel")
            raise RuntimeError("Open file name box not found")
        _send(edit, WM_SETTEXT, 0, str(path))
        press(dialog, "Open")
        wait_for(lambda: not user32.IsWindow(dialog), 5)
    prompt = wait_for(lambda: find_window(pid, SAVE_PACKAGES_DIALOG), 1.5)
    if prompt:
        press(prompt, "Don't Save" if discard_changes else "Cancel")
        if not discard_changes:
            raise RuntimeError("the editor asked to save changes; the open was cancelled")
    return bool(edit) and wait_idle(pid, timeout_s)


# --- lighting --------------------------------------------------------------------------


def start_lighting(pid: int, quality: str) -> str:
    """Open Build > Lighting, set the quality, and press OK."""
    level = quality.strip().lower()
    if level not in LIGHTING_QUALITY:
        raise ValueError(f"quality must be one of {LIGHTING_QUALITY}")
    menu_command(pid, "Build > Lighting")
    dialog = wait_for(lambda: find_window(pid, LIGHTING_DIALOG), 8)
    if not dialog:
        raise RuntimeError("Lighting Build Options did not open")
    combo = next((h for h, _t, cls in children(dialog) if cls == "ComboBox"), 0)
    if not combo:
        press(dialog, "Cancel")
        raise RuntimeError("Build Quality list not found")
    index = LIGHTING_QUALITY.index(level)
    _send(combo, CB_SETCURSEL, index)
    # Setting the selection does not notify the dialog, so send the change event too.
    control_id = user32.GetDlgCtrlID(wt.HWND(combo)) & 0xFFFF
    _send(user32.GetParent(combo), WM_COMMAND, (CBN_SELCHANGE << 16) | control_id, combo)
    if _send(combo, CB_GETCURSEL) != index:
        press(dialog, "Cancel")
        raise RuntimeError(f"could not select {level} quality")
    press(dialog, "OK")
    return level


# --- capture ---------------------------------------------------------------------------


def capture_window(hwnd: int, dest: Path) -> tuple[int, int]:
    """Save a window as PNG, including when other windows cover it."""
    from PIL import Image

    ensure_dpi()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        time.sleep(0.5)
    left, top, right, bottom = window_rect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise RuntimeError("window has no visible area")
    window_dc = user32.GetWindowDC(hwnd)
    memory_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    previous = gdi32.SelectObject(memory_dc, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory_dc, PW_RENDERFULLCONTENT):
            raise RuntimeError("PrintWindow failed")
        gdi32.SelectObject(memory_dc, previous)
        header = wt.DWORD * 10
        # BITMAPINFOHEADER: 40 bytes, top-down 32-bit BGRX.
        info = header(40, width, (-height) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(memory_dc, bitmap, 0, height, pixels, info, 0)
    finally:
        gdi32.DeleteDC(memory_dc)
        gdi32.DeleteObject(bitmap)
        user32.ReleaseDC(hwnd, window_dc)
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1).save(dest)
    return width, height


def take_screenshot(pid: int, dest: Path, window: str = "") -> str:
    """Capture the editor frame, or the first visible window whose title contains `window`."""
    if window:
        want = window.lower()
        titles = visible_windows(pid)
        hwnd = next((w["hwnd"] for w in titles if want in w["title"].lower()), 0)
        if not hwnd:
            raise RuntimeError(f"no window titled {window!r}; open: {[w['title'] for w in titles]}")
    else:
        hwnd = _require_frame(pid)
    capture_window(hwnd, dest)
    return str(dest)


# --- closing ---------------------------------------------------------------------------


def close_editor_window(pid: int) -> None:
    hwnd = frame_hwnd(pid)
    if hwnd:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def click_dont_save(pid: int) -> str:
    """Discard unsaved changes on a save prompt. Callers must have asked for that."""
    for hwnd, title, _cls in windows_for_pid(pid, True):
        clicked = press(hwnd, "Don't Save", "No") if title else ""
        if clicked:
            return f"{title}: {clicked}"
    return ""
