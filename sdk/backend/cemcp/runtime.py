"""Map listing, log tails and the start of the editor."""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

from .paths import EDITOR_LOGS, MAPS_DIR, MCP_LOGS, SDK_LOGS, is_under
from .procs import copy_gui_procs, gui_log


def abslog_arg(path: Path) -> str:
    """UE3 needs the path quoted inside -ABSLOG=."""
    return f'-ABSLOG="{path}"'


def editor_cmdline(args: list[str], log: Path | None = None) -> str:
    """Build a Windows command line. Pass this string to Popen so -ABSLOG keeps its quotes."""
    cmd = subprocess.list2cmdline(args)
    if log is not None:
        cmd = f"{cmd} {abslog_arg(log)}"
    return cmd


def full_env() -> dict[str, str]:
    """This process's environment plus the Windows variables MCP clients strip.

    Without windir and friends the editor's WPF code dies with `Invalid URI` at launch.
    """
    env = os.environ.copy()
    have = {key.upper() for key in env}
    root = env.get("SYSTEMROOT") or r"C:\Windows"
    drive = env.get("SYSTEMDRIVE") or "C:"
    defaults = {
        "SystemRoot": root,
        "windir": root,
        "SystemDrive": drive,
        "ComSpec": rf"{root}\System32\cmd.exe",
        "ProgramFiles": rf"{drive}\Program Files",
        "ProgramFiles(x86)": rf"{drive}\Program Files (x86)",
        "ProgramW6432": rf"{drive}\Program Files",
        "CommonProgramFiles": rf"{drive}\Program Files\Common Files",
        "CommonProgramFiles(x86)": rf"{drive}\Program Files (x86)\Common Files",
        "ProgramData": rf"{drive}\ProgramData",
        "ALLUSERSPROFILE": rf"{drive}\ProgramData",
        "PUBLIC": rf"{drive}\Users\Public",
        "OS": "Windows_NT",
        "NUMBER_OF_PROCESSORS": str(os.cpu_count() or 1),
    }
    if "TEMP" in have:
        defaults["TMP"] = env.get("TEMP", "")
    for key, value in defaults.items():
        if key.upper() not in have:
            env[key] = value
    return env


def spawn_editor_detached(cmdline: str, cwd: str) -> int:
    """Start the GUI through WMI and return its pid.

    MCP clients put this server in a job object that kills every child when the session ends
    or reloads. A WMI process is outside that job, so an open editor and its unsaved work survive.
    """
    script = (
        "$r = Invoke-CimMethod Win32_Process -MethodName Create -Arguments "
        "@{CommandLine=$env:BLRCE_CMD; CurrentDirectory=$env:BLRCE_CWD}; "
        "if ($r.ReturnValue) { throw \"Win32_Process.Create returned $($r.ReturnValue)\" }; "
        "$r.ProcessId"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**full_env(), "BLRCE_CMD": cmdline, "BLRCE_CWD": cwd},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if done.returncode or not done.stdout.strip().isdigit():
        raise RuntimeError(f"could not start the editor: {done.stderr.strip()[:400]}")
    return int(done.stdout.strip())


def _file_info(path: Path) -> dict:
    st = path.stat()
    return {
        "path": str(path),
        "name": path.name,
        "bytes": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
    }


def list_maps(include_autosaves: bool = False) -> list[dict]:
    rows = []
    for path in sorted(MAPS_DIR.rglob("*.fmap")):
        rel = path.relative_to(MAPS_DIR).as_posix()
        if not include_autosaves and rel.lower().startswith("autosaves/"):
            continue
        info = _file_info(path)
        info["relative"] = rel
        info["map"] = path.stem
        rows.append(info)
    return rows


def find_map(name: str) -> Path:
    raw = name.strip().strip('"')
    if not raw:
        raise ValueError("map name is empty")
    candidate = Path(raw)
    if candidate.suffix.lower() == ".fmap" and candidate.is_file():
        if not is_under(candidate, MAPS_DIR):
            raise ValueError(f"the map must be in {MAPS_DIR}: {candidate}")
        return candidate.resolve()
    stem = candidate.stem if candidate.suffix else raw
    matches = [p for p in MAPS_DIR.rglob("*.fmap") if p.stem.lower() == stem.lower()]
    matches = [p for p in matches if "autosaves" not in {part.lower() for part in p.parts}]
    if not matches:
        raise FileNotFoundError(f"no .fmap named {stem} under {MAPS_DIR}")
    if len(matches) > 1:
        rels = [str(p.relative_to(MAPS_DIR)) for p in matches]
        raise ValueError(f"map name {stem} is ambiguous: {rels}")
    return matches[0]


def _tail_file(path: Path, lines: int, grep: str = "") -> dict:
    if not path.is_file():
        return {"path": str(path), "exists": False, "text": ""}
    rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if grep:
        pattern = re.compile(grep, re.IGNORECASE)
        rows = [row for row in rows if pattern.search(row)]
    chunk = rows[-max(1, min(int(lines), 2000)) :]
    return {
        "path": str(path),
        "exists": True,
        "bytes": path.stat().st_size,
        "mtime": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
        "lines": len(chunk),
        "text": "\n".join(chunk),
    }


def latest_launch_log() -> Path:
    """The running editor's own log, otherwise the newest GUI log."""
    gui = copy_gui_procs()
    if gui:
        return gui_log(gui[0])
    files = [
        p
        for folder in (EDITOR_LOGS, MCP_LOGS)
        for p in folder.glob("*launch*.log")
        if p.is_file() and "backup" not in p.name.lower()
    ]
    return max(files, key=lambda p: p.stat().st_mtime) if files else EDITOR_LOGS / "Launch.log"


def log_size(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0


def log_since(path: Path, offset: int) -> list[str]:
    if not path.is_file():
        return []
    with path.open("rb") as handle:
        handle.seek(offset)
        return handle.read().decode("utf-8", errors="replace").splitlines()


def newest_crash_dump() -> dict | None:
    if not EDITOR_LOGS.is_dir():
        return None
    dumps = list(EDITOR_LOGS.glob("unreal-v*.dmp"))
    if not dumps:
        return None
    newest = max(dumps, key=lambda p: p.stat().st_mtime)
    return _file_info(newest)


def read_log(kind: str = "launch", lines: int = 80, path: str = "", grep: str = "") -> dict:
    if path:
        return _tail_file(Path(path), lines, grep)
    kind = (kind or "launch").lower()
    if kind in {"launch", "editor"}:
        return _tail_file(latest_launch_log(), lines, grep)
    if kind in {"cook", "cookpackages"}:
        logs = sorted(SDK_LOGS.glob("cook-*.log"), key=lambda p: p.stat().st_mtime)
        if not logs:
            return {"path": "", "exists": False, "text": "no cook log found"}
        return _tail_file(logs[-1], lines, grep)
    raise ValueError("kind must be launch or cook, or pass path")
