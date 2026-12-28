"""Folders of the community editor, and the rule for the files that a tool may write."""
from __future__ import annotations

import os
import sys
from pathlib import Path

EDITOR_EXE_NAME = Path("Binaries") / "Win64" / "FoxGame-x64-Release.exe"


def _editor_root() -> Path:
    """BLR_CE_EDITOR, or the folder of the editor that contains the SDK."""
    if os.environ.get("BLR_CE_EDITOR"):
        return Path(os.environ["BLR_CE_EDITOR"])
    start = Path(os.environ.get("BLRSDK_HOME") or (sys.executable if getattr(sys, "frozen", False) else __file__))
    for folder in (start, *start.resolve().parents):
        if (folder / EDITOR_EXE_NAME).is_file():
            return folder
    raise RuntimeError(f"set BLR_CE_EDITOR to the folder of the community editor, which contains {EDITOR_EXE_NAME}")


EDITOR_ROOT = _editor_root()
EDITOR_EXE = EDITOR_ROOT / EDITOR_EXE_NAME
EDITOR_WIN64 = EDITOR_EXE.parent
CONTENT = EDITOR_ROOT / "FoxGame" / "Content"
MAPS_DIR = CONTENT / "Maps"
EDITOR_LOGS = EDITOR_ROOT / "FoxGame" / "Logs"
SDK_HOME = Path(os.environ.get("BLRSDK_HOME") or EDITOR_ROOT / "SDK")
SDK_LOGS = SDK_HOME / "logs"
MCP_LOGS = SDK_LOGS / "mcp"


def is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def require_allowed_write(path: Path | str) -> Path:
    target = Path(path)
    if not is_under(target, EDITOR_ROOT):
        raise ValueError(f"refused to write outside the editor folder: {target}")
    return target


def require_editor_exe() -> Path:
    if not EDITOR_EXE.is_file():
        raise FileNotFoundError(f"the editor program is missing: {EDITOR_EXE}")
    return EDITOR_EXE


def ensure_dirs() -> None:
    MCP_LOGS.mkdir(parents=True, exist_ok=True)
