"""The editor copy that this repo patches and drives."""
from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# BLR_CE_EDITOR is the editor copy. Without it, the copy must sit next to the mcp folder.
EDITOR_ROOT = Path(
    os.environ.get("BLR_CE_EDITOR") or REPO / "Blacklight Retribution Community Editor"
)
EDITOR_EXE = EDITOR_ROOT / "Binaries" / "Win64" / "FoxGame-x64-Release.exe"
MAPS_DIR = EDITOR_ROOT / "FoxGame" / "Content" / "Maps"
SDK_HOME = EDITOR_ROOT / "SDK"


def refuse_reason(path: Path) -> str | None:
    """Steam's own editor folder stays as Steam installed it, on any drive."""
    parts = [part.lower() for part in path.resolve().parts]
    if "steamapps" in parts:
        return f"refused Steam Community Editor path: {path}"
    return None
