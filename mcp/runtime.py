"""Cook, convert, map listing, and log tails for the editor copy."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from paths import (
    COOKED_PC,
    CONVERTER,
    EDITOR_EXE,
    EDITOR_LOGS,
    EDITOR_WIN64,
    MAPS_DIR,
    MCP_COOKS,
    MCP_LOGS,
    CONVERT_DIR,
    ensure_dirs,
    require_allowed_read,
    require_allowed_write,
    require_copy_exe,
)
from procs import copy_cook_procs, copy_gui_procs, gui_log

COOK_FLAGS = [
    "-platform=PC",
    "-mapsonly",
    "-full",
    "-unattended",
    "-nopause",
    "-nosplash",
]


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


def spawn_editor(cmdline: str, cwd: str) -> subprocess.Popen:
    """Start the editor without inheriting MCP stdio pipes."""
    return subprocess.Popen(
        cmdline,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=full_env(),
    )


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


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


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
        require_allowed_read(candidate)
        if not str(candidate.resolve()).lower().startswith(str(MAPS_DIR.resolve()).lower()):
            raise ValueError(f"map must live under the copy Maps folder: {candidate}")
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


def cook_command(map_name: str, log_path: Path | None = None) -> dict:
    require_copy_exe()
    fmap = find_map(map_name)
    log = log_path or (MCP_LOGS / f"{_stamp()}-cookpackages-{fmap.stem}.log")
    require_allowed_write(log)
    args = [str(EDITOR_EXE), "CookPackages", fmap.stem, *COOK_FLAGS]
    command = editor_cmdline(args, log)
    return {
        "map": fmap.stem,
        "fmap": str(fmap),
        "cwd": str(EDITOR_WIN64),
        "argv": args + [abslog_arg(log)],
        "command": command,
        "log": str(log),
        "cooked_pc": str(COOKED_PC),
        "note": "Use dashed -mapsonly. Quote -ABSLOG on a raw shell line. A later mapsonly cook deletes the previous cooked map.",
    }


def _copy_tree_files(src_dir: Path, dst_dir: Path) -> list[dict]:
    copied = []
    if not src_dir.is_dir():
        return copied
    dst_dir.mkdir(parents=True, exist_ok=True)
    for src in src_dir.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(src_dir)
        dst = dst_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(_file_info(dst))
    return copied


def _cook_signature(root: Path) -> set[tuple]:
    """Name, size and mtime of the map packages and TFC. copy2 keeps mtimes, so copies match."""
    files = list((root / "Maps").glob("*")) + [root / "BaseTextures.tfc"]
    return {
        (p.name.lower(), p.stat().st_size, int(p.stat().st_mtime)) for p in files if p.is_file()
    }


def find_same_cook() -> Path | None:
    """An earlier copy of exactly the current cook. Each copy is about 466 MB."""
    current = _cook_signature(COOKED_PC)
    for folder in MCP_COOKS.glob("native-cook*"):
        if folder.is_dir() and _cook_signature(folder) == current:
            return folder
    return None


def copy_current_cook(map_hint: str, dest: Path | None = None) -> dict:
    ensure_dirs()
    maps_dir = COOKED_PC / "Maps"
    cooked_maps = list(maps_dir.glob("*.fmap")) if maps_dir.is_dir() else []
    if not cooked_maps:
        return {"copied": False, "reason": "no cooked maps in CookedPC/Maps"}
    same = find_same_cook() if dest is None else None
    if same:
        return {
            "copied": False,
            "reason": "this cook is already kept",
            "dest": str(same),
            "source_maps": [p.name for p in cooked_maps],
        }
    hint = map_hint or cooked_maps[0].stem
    dest_dir = dest or (MCP_COOKS / f"native-cook-{hint}-{_stamp()}")
    require_allowed_write(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    files = []
    files.extend(_copy_tree_files(maps_dir, dest_dir / "Maps"))
    for name in ("GuidCache.upk", "BaseTextures.tfc", "StartupTextures.tfc"):
        src = COOKED_PC / name
        if src.is_file():
            dst = dest_dir / name
            shutil.copy2(src, dst)
            files.append(_file_info(dst))
    meta = {
        "copied": True,
        "dest": str(dest_dir),
        "hint": hint,
        "files": files,
        "source_maps": [p.name for p in cooked_maps],
    }
    (dest_dir / "copy-meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def list_cooks() -> dict:
    current = []
    maps_dir = COOKED_PC / "Maps"
    if maps_dir.is_dir():
        for path in sorted(maps_dir.glob("*")):
            if path.is_file():
                current.append(_file_info(path))
    extras = []
    for name in ("GuidCache.upk", "BaseTextures.tfc"):
        path = COOKED_PC / name
        if path.is_file():
            extras.append(_file_info(path))
    archives = []
    for root in (MCP_COOKS, CONVERT_DIR):
        if not root.is_dir():
            continue
        for folder in sorted(root.glob("native-cook*"), key=lambda p: p.stat().st_mtime, reverse=True):
            if folder.is_dir():
                archives.append(
                    {
                        "path": str(folder),
                        "mtime": datetime.fromtimestamp(folder.stat().st_mtime).isoformat(
                            timespec="seconds"
                        ),
                    }
                )
    converted = []
    if CONVERT_DIR.is_dir():
        for folder in sorted(CONVERT_DIR.glob("v841*"), key=lambda p: p.stat().st_mtime, reverse=True):
            if folder.is_dir():
                converted.append(str(folder))
    return {
        "cooked_pc": str(COOKED_PC),
        "current_maps": current,
        "current_sidecars": extras,
        "native_archives": archives[:30],
        "converted_outputs": converted[:30],
    }


def _tail_file(path: Path, lines: int, grep: str = "") -> dict:
    require_allowed_read(path)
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


def latest_cook_log() -> Path | None:
    candidates: list[Path] = []
    for folder in (MCP_LOGS, CONVERT_DIR / "logs", EDITOR_LOGS):
        if not folder.is_dir():
            continue
        for path in folder.glob("*"):
            if not path.is_file():
                continue
            name = path.name.lower()
            if "cookpackages" in name or name.startswith("launch"):
                candidates.append(path)
    cookish = [p for p in candidates if "cookpackages" in p.name.lower()]
    pool = cookish or candidates
    if not pool:
        return None
    return max(pool, key=lambda p: p.stat().st_mtime)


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
        target = latest_cook_log()
        if not target:
            return {"path": "", "exists": False, "text": "no cook log found"}
        return _tail_file(target, lines, grep)
    raise ValueError("kind must be launch or cook, or pass path")


# Printed by every cook of this copy, including good ones.
BENIGN_COOK = ("Ambiguous package name", "RefShaderCache-PC-")


def cook_problems(log: Path) -> list[str]:
    """Error, Critical and Warning lines from a cook log, without the known-harmless ones."""
    rows = []
    for line in log_since(log, 0):
        if not re.search(r"\b(Error|Critical|Warning)\b:", line):
            continue
        if not any(text in line for text in BENIGN_COOK) and line not in rows:
            rows.append(line)
    return rows


def cook_map(map_name: str, timeout_s: int = 900, preserve_previous: bool = True) -> dict:
    ensure_dirs()
    timeout_s = max(30, min(int(timeout_s), 1800))
    gui = copy_gui_procs()
    if gui:
        raise RuntimeError(
            "copy GUI editor is running; close it before CookPackages. "
            f"pids={[p['pid'] for p in gui]}"
        )
    cooks = copy_cook_procs()
    if cooks:
        raise RuntimeError(f"a CookPackages process is already running: {[p['pid'] for p in cooks]}")
    preserved = None
    if preserve_previous:
        preserved = copy_current_cook("previous")
    spec = cook_command(map_name)
    log = Path(spec["log"])
    log.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    proc = spawn_editor(spec["command"], spec["cwd"])
    try:
        code = proc.wait(timeout=timeout_s)
        timed_out = False
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)
        code = None
        timed_out = True
    elapsed = round(time.time() - started, 2)
    cooked = COOKED_PC / "Maps" / f"{spec['map']}.fmap"
    # An old cooked map can survive a failed cook, so require one written by this run.
    fresh = cooked.is_file() and cooked.stat().st_mtime >= started - 2
    ok = (not timed_out) and code == 0 and fresh
    copied = copy_current_cook(spec["map"]) if fresh else {"copied": False, "reason": "no new cook"}
    problems = cook_problems(log)
    return {
        "ok": ok,
        "exit_code": code,
        "timed_out": timed_out,
        "elapsed_s": elapsed,
        "pid": proc.pid,
        "command": spec["command"],
        "log": str(log),
        "cooked_map": str(cooked) if cooked.is_file() else "",
        "cooked_bytes": cooked.stat().st_size if cooked.is_file() else 0,
        "preserved_previous": preserved and preserved.get("dest", ""),
        "copied_aside": {k: v for k, v in copied.items() if k != "files"},
        "problems": problems[:20],
        "problem_count": len(problems),
        "log_tail": "" if ok else _tail_file(log, 40).get("text", ""),
    }


class Job:
    """One background cook, so a slow cook cannot hit the MCP client's call timeout."""

    def __init__(self, name: str, work) -> None:
        self.name = name
        self.started = time.time()
        self.result: dict | None = None
        self.thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self.thread.start()

    def _run(self, work) -> None:
        try:
            self.result = work()
        except Exception as exc:  # reported to the caller through job_status
            self.result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def report(self, wait_s: float) -> dict:
        self.thread.join(max(0.0, wait_s))
        if self.result is None:
            return {
                "job": self.name,
                "running": True,
                "elapsed_s": round(time.time() - self.started, 1),
                "next": "call job_status until running is false",
            }
        return {"job": self.name, "running": False, **self.result}


def _native_cook_dir(map_name: str, cooked_dir: str = "") -> Path:
    if cooked_dir:
        path = require_allowed_read(cooked_dir)
        if not path.is_dir():
            raise FileNotFoundError(path)
        return path
    stem = find_map(map_name).stem
    current = COOKED_PC / "Maps" / f"{stem}.fmap"
    if current.is_file():
        return COOKED_PC
    archives = []
    for root in (MCP_COOKS, CONVERT_DIR):
        if not root.is_dir():
            continue
        archives.extend(root.glob(f"native-cook-{stem}*"))
        archives.extend(root.glob(f"native-cook-{stem.lower()}*"))
    archives = [p for p in archives if p.is_dir()]
    if not archives:
        raise FileNotFoundError(
            f"no native cook found for {stem}. Cook the map first or pass cooked_dir."
        )
    return max(archives, key=lambda p: p.stat().st_mtime)


def convert_cook(
    map_name: str,
    cooked_dir: str = "",
    out_dir: str = "",
    tfc_name: str = "",
) -> dict:
    ensure_dirs()
    stem = find_map(map_name).stem
    native = _native_cook_dir(stem, cooked_dir)
    maps_dir = native / "Maps" if (native / "Maps").is_dir() else native
    cooked_map = maps_dir / f"{stem}.fmap"
    if not cooked_map.is_file():
        # native-cook folders from earlier tools stored the fmap at the folder root.
        alt = native / f"{stem}.fmap"
        cooked_map = alt if alt.is_file() else cooked_map
    if not cooked_map.is_file():
        raise FileNotFoundError(f"cooked map missing: {cooked_map}")
    tfc = tfc_name.strip() or f"BaseTextures_{stem}"
    out = Path(out_dir) if out_dir else (CONVERT_DIR / f"v841-{stem}")
    require_allowed_write(out)
    out.mkdir(parents=True, exist_ok=True)
    loc = cooked_map.with_name(f"{stem}_LOC_INT.upk")
    extras = sorted(maps_dir.glob(f"{stem}_*.fmap"))
    guid = native / "GuidCache.upk"
    if not guid.is_file() and (COOKED_PC / "GuidCache.upk").is_file() and native == COOKED_PC:
        guid = COOKED_PC / "GuidCache.upk"
    if str(CONVERT_DIR) not in sys.path:
        sys.path.insert(0, str(CONVERT_DIR))
    # stdout is the MCP channel, so anything the converter prints must go to stderr.
    with contextlib.redirect_stdout(sys.stderr):
        import convert_editor_cook as conv

    results = [conv.convert_package(cooked_map, out / f"{stem}.upk", tfc_name=tfc)]
    if loc.is_file():
        results.append(conv.convert_package(loc, out / loc.name, tfc_name=tfc))
    for extra in extras:
        results.append(conv.convert_package(extra, out / f"{extra.stem}.upk", tfc_name=tfc))
        extra_loc = extra.with_name(f"{extra.stem}_LOC_INT.upk")
        if extra_loc.is_file():
            results.append(conv.convert_package(extra_loc, out / extra_loc.name, tfc_name=tfc))
    if guid.is_file():
        results.append(conv.convert_guid_cache(guid, out / "GuidCache.upk"))
    report = out / "convert-report.json"
    report.write_text(json.dumps(results, indent=2), encoding="utf-8")
    proc_code = 1 if any(r.get("notes") for r in results) else 0
    argv = [str(CONVERTER), "--map", str(cooked_map), "--tfc-name", tfc, "--out", str(out)]
    tfc_src = native / "BaseTextures.tfc"
    if not tfc_src.is_file():
        tfc_src = COOKED_PC / "BaseTextures.tfc"
    tfc_dst = out / f"{tfc}.tfc"
    tfc_copied = False
    if tfc_src.is_file() and tfc_src.stat().st_size:
        shutil.copy2(tfc_src, tfc_dst)
        tfc_copied = True
    guid_out = out / "GuidCache.upk"
    guid_named = out / f"GuidCache_{stem}.upk"
    if guid_out.is_file():
        shutil.copy2(guid_out, guid_named)
    report = out / "convert-report.json"
    notes = []
    if report.is_file():
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
            for row in data:
                notes.extend(row.get("notes") or [])
        except json.JSONDecodeError:
            notes.append("convert-report.json was not valid JSON")
    converted_map = out / f"{stem}.upk"
    return {
        "ok": proc_code == 0 and converted_map.is_file() and not notes,
        "exit_code": proc_code,
        "map": stem,
        "native": str(native),
        "out": str(out),
        "tfc_name": tfc,
        "tfc_copied": tfc_copied,
        "converted_map": str(converted_map) if converted_map.is_file() else "",
        "converted_bytes": converted_map.stat().st_size if converted_map.is_file() else 0,
        "guid_cache": str(guid_named) if guid_named.is_file() else "",
        "notes": notes,
        "results": [
            {k: v for k, v in row.items() if k != "guids"}
            for row in results
        ],
        "command": argv,
    }


def stage_dlc(map_name: str, converted_dir: str = "", dest_dir: str = "") -> dict:
    stem = find_map(map_name).stem
    src = Path(converted_dir) if converted_dir else (CONVERT_DIR / f"v841-{stem}")
    require_allowed_read(src)
    if not src.is_dir():
        raise FileNotFoundError(src)
    dest = Path(dest_dir) if dest_dir else (CONVERT_DIR / "dlc-stage" / stem)
    require_allowed_write(dest)
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    required = [f"{stem}.upk", f"GuidCache_{stem}.upk", f"BaseTextures_{stem}.tfc"]
    missing = [name for name in required if not (src / name).is_file()]
    for path in sorted(src.iterdir()):
        if not path.is_file() or path.suffix.lower() not in {".upk", ".tfc"}:
            continue
        # The unnamed GuidCache would collide with the stock one.
        if path.name.lower() == "guidcache.upk":
            continue
        target = dest / path.name
        shutil.copy2(path, target)
        copied.append(_file_info(target))
    shaders = EDITOR_EXE.parent.parent.parent / "Engine" / "Shaders"
    return {
        "ok": bool(copied) and not missing,
        "missing": missing,
        "map": stem,
        "src": str(src),
        "dest": str(dest),
        "files": copied,
        "shader_overlay_src": str(shaders),
        "shader_overlay_note": (
            "Player load of a converted map needs the editor Engine/Shaders tree "
            "copied to <Live>/Engine/Shaders on a disposable client. "
            "This tool does not write the stock depot or start BLR.exe."
        ),
    }
