"""Path roots and write guards for the Community Editor MCP."""
from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WORKSPACE = REPO.parent
# BLR_CE_EDITOR is the editor copy to drive. Without it, the copy must sit next to the mcp folder.
EDITOR_ROOT = Path(
    os.environ.get("BLR_CE_EDITOR") or REPO / "Blacklight Retribution Community Editor"
)
EDITOR_EXE = EDITOR_ROOT / "Binaries" / "Win64" / "FoxGame-x64-Release.exe"
EDITOR_WIN64 = EDITOR_EXE.parent
MAPS_DIR = EDITOR_ROOT / "FoxGame" / "Content" / "Maps"
COOKED_PC = EDITOR_ROOT / "FoxGame" / "CookedPC"
EDITOR_LOGS = EDITOR_ROOT / "FoxGame" / "Logs"
LAUNCH_LOG = EDITOR_LOGS / "Launch.log"
CONVERT_DIR = REPO / "converter"
CONVERTER = CONVERT_DIR / "convert_editor_cook.py"
MCP_ROOT = REPO / "mcp"
MCP_LOGS = MCP_ROOT / "logs"
MCP_COOKS = MCP_ROOT / "cooks"
STEAM_EDITOR = Path(
    r"C:\Program Files (x86)\Steam\steamapps\common\Blacklight Retribution Community Editor"
)
STOCK_DEPOT = WORKSPACE / "game-depots" / "depot_209871"
STOCK_LIVE = STOCK_DEPOT / "Blacklight Retribution" / "Live"
STOCK_BLR = STOCK_LIVE / "Binaries" / "Win32" / "BLR.exe"

FORBIDDEN_ROOTS = (
    STEAM_EDITOR,
    STOCK_DEPOT,
    WORKSPACE / "game-depots",
)

WRITE_ROOTS = (
    EDITOR_ROOT,
    CONVERT_DIR,
    MCP_ROOT,
)


def _norm(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def refuse_reason(path: Path | str) -> str | None:
    target = Path(path)
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    text = _norm(resolved) if resolved.exists() or resolved.parent.exists() else os.path.normcase(str(resolved))
    steam = os.path.normcase(str(STEAM_EDITOR))
    depot = os.path.normcase(str(WORKSPACE / "game-depots"))
    stock_exe = os.path.normcase(str(STOCK_BLR))
    if text == steam or text.startswith(steam + os.sep):
        return f"refused Steam Community Editor path: {resolved}"
    if text == depot or text.startswith(depot + os.sep):
        return f"refused stock depot path: {resolved}"
    if text == stock_exe or resolved.name.lower() == "blr.exe" and is_under(resolved, STOCK_LIVE):
        return f"refused stock BLR.exe path: {resolved}"
    return None


def require_allowed_read(path: Path | str) -> Path:
    target = Path(path)
    reason = refuse_reason(target)
    if reason:
        raise ValueError(reason)
    return target


def require_allowed_write(path: Path | str) -> Path:
    target = Path(path)
    reason = refuse_reason(target)
    if reason:
        raise ValueError(reason)
    resolved = target if target.is_absolute() else (WORKSPACE / target)
    if not any(is_under(resolved, root) or resolved.resolve() == root.resolve() for root in WRITE_ROOTS):
        # Allow creating a new file whose parent is under an allowed root.
        parent = resolved.parent
        if not any(is_under(parent, root) or parent.resolve() == root.resolve() for root in WRITE_ROOTS):
            raise ValueError(f"refused write outside the editor copy, converter and mcp folders: {resolved}")
    return resolved


def require_copy_exe(exe: Path | None = None) -> Path:
    path = Path(exe) if exe else EDITOR_EXE
    reason = refuse_reason(path)
    if reason:
        raise ValueError(reason)
    if _norm(path) != _norm(EDITOR_EXE):
        raise ValueError(f"editor binary must be the workspace copy: {EDITOR_EXE}")
    if not path.is_file():
        raise FileNotFoundError(f"editor exe missing: {path}")
    return path


def ensure_dirs() -> None:
    MCP_LOGS.mkdir(parents=True, exist_ok=True)
    MCP_COOKS.mkdir(parents=True, exist_ok=True)
