"""Starts the MCP server of the BLR SDK in the editor copy, so a client that names this file continues to work."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from paths import EDITOR_ROOT, SDK_HOME, refuse_reason


def command() -> tuple[list[str], Path]:
    reason = refuse_reason(EDITOR_ROOT)
    if reason:
        sys.exit(reason)
    program = SDK_HOME / "backend" / "blrsdk.exe"
    if program.is_file():
        return [str(program), "--home", str(SDK_HOME), "mcp"], SDK_HOME
    # A developer can run the Python source: the first line names the python.exe of its virtual environment.
    source = SDK_HOME / "bin" / "backend-command.txt"
    if source.is_file():
        python = source.read_text(encoding="utf-8").splitlines()[0].strip()
        return [python, "-X", "utf8", "-m", "blrsdk", "--home", str(SDK_HOME), "mcp"], Path(python).parents[2] / "backend"
    sys.exit(f"The BLR SDK is not in {EDITOR_ROOT}. Run install.bat, or set BLR_CE_EDITOR to your editor copy.")


if __name__ == "__main__":
    args, folder = command()
    sys.exit(subprocess.call(args, cwd=folder, env={**os.environ, "BLR_CE_EDITOR": str(EDITOR_ROOT)}))
