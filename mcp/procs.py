"""Find Community Editor and related processes by executable path."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import psutil

from paths import (
    EDITOR_EXE,
    EDITOR_LOGS,
    EDITOR_ROOT,
    LAUNCH_LOG,
    MCP_LOGS,
    STEAM_EDITOR,
    is_under,
)

# Remembers which editor we launched, so a reloaded server may still close it.
STARTED_FILE = MCP_LOGS / "started-editor.json"

EDITOR_NAME = "foxgame-x64-release.exe"
BAKE_NAMES = {"unreallightmass.exe", "swarmagent.exe"}
WATCH_NAMES = {EDITOR_NAME, *BAKE_NAMES, "blr.exe", "foxgameserver-win32-release.exe"}


def classify(name: str, exe: str) -> str:
    name = name.lower()
    if name == "blr.exe":
        return "player_or_stock"
    if name == "foxgameserver-win32-release.exe":
        return "dedicated"
    path = Path(exe) if exe else None
    if path and is_under(path, STEAM_EDITOR):
        return "steam_editor"
    if name == EDITOR_NAME:
        same = path and os.path.normcase(str(path)) == os.path.normcase(str(EDITOR_EXE))
        return "copy_editor" if same else "other_editor"
    if name in BAKE_NAMES:
        # Swarm also runs Lightmass from its own cache folder, so other_bake can still be ours.
        return "copy_bake" if path and is_under(path, EDITOR_ROOT) else "other_bake"
    return "other"


def list_watched() -> list[dict]:
    found: list[dict] = []
    for proc in psutil.process_iter(["name"]):
        name = proc.info["name"] or ""
        if name.lower() not in WATCH_NAMES:
            continue
        try:
            exe = proc.exe()
            command = " ".join(proc.cmdline())
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            exe = command = ""
        found.append(
            {
                "pid": proc.pid,
                "name": name,
                "exe": exe,
                "command_line": command,
                "role": classify(name, exe),
            }
        )
    return found


def copy_editor_procs(watched: list[dict] | None = None) -> list[dict]:
    rows = list_watched() if watched is None else watched
    return [p for p in rows if p["role"] == "copy_editor"]


def _is_cook(proc: dict) -> bool:
    return "cookpackages" in proc["command_line"].lower()


def copy_gui_procs(watched: list[dict] | None = None) -> list[dict]:
    return [p for p in copy_editor_procs(watched) if not _is_cook(p)]


def copy_cook_procs(watched: list[dict] | None = None) -> list[dict]:
    return [p for p in copy_editor_procs(watched) if _is_cook(p)]


def mark_started(pid: int) -> None:
    created = psutil.Process(pid).create_time()
    STARTED_FILE.write_text(json.dumps({"pid": pid, "created": created}), encoding="utf-8")


def started_by_us(pid: int | None) -> bool:
    """Match the start time as well, because Windows reuses pids."""
    if pid is None:
        return False
    try:
        saved = json.loads(STARTED_FILE.read_text(encoding="utf-8"))
        return saved["pid"] == pid and abs(saved["created"] - psutil.Process(pid).create_time()) < 1
    except (OSError, ValueError, KeyError, psutil.Error):
        return False


def gui_log(proc: dict) -> Path:
    """The log this editor process writes: its -ABSLOG path, or the default Launch.log."""
    match = re.search(r'-abslog="?(.+?\.log)', proc["command_line"], re.IGNORECASE)
    if match:
        return Path(match.group(1))
    logs = [p for p in EDITOR_LOGS.glob("Launch*.log") if "backup" not in p.name.lower()]
    return max(logs, key=lambda p: p.stat().st_mtime) if logs else LAUNCH_LOG
