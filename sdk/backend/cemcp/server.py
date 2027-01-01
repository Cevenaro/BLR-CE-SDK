"""Local stdio MCP server for the community editor and the BLR SDK."""
from __future__ import annotations

import functools
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import anyio.to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Image
from mcp.types import ToolAnnotations

from . import gui_ops as gui
from . import runtime, sdk, tools
from .paths import EDITOR_EXE, EDITOR_ROOT, EDITOR_WIN64, MAPS_DIR, MCP_LOGS, ensure_dirs, is_under, require_allowed_write, require_editor_exe
from .procs import copy_cook_procs, copy_editor_procs, copy_gui_procs, gui_log, list_watched, mark_started, started_by_us

gui.ensure_dpi()
ensure_dirs()

mcp = FastMCP(
    "blr-ce",
    instructions=(
        f"Drives the Blacklight: Retribution community editor at {EDITOR_ROOT} and its SDK for the games 1.40 and 3.02. "
        "Start with editor_status and sdk_status. "
        "Maps: launch_editor, new_level, open_map or open_game_map (a finished map of a game), import_t3d, build_geometry, build_paths, build_lighting, map_check, save_map, "
        "bake_map, then install_map with play_map or test_map. make_mod_zip packs a 1.40 bake for the community site. "
        "Assets: search_assets finds objects in 1.40, 3.02 and the editor. import_assets copies them into the editor, port_assets "
        "makes a package for the other game, export_assets compiles editor assets for a game, new_materials makes materials from pictures. "
        "Scripts: decompile_scripts one time, then search_scripts and read_script. "
        "A bake and an export read the saved files, so save first. The editor can stay open. "
        "build_lighting and the SDK jobs can return running=true: poll job_status. "
        "launch_editor attaches to an editor that is already open. close_editor refuses one that the user opened. "
        "The shader caches and the packages of the games never change; the SDK only adds files, and uninstall removes them."
    ),
)

GUI_LOCK = threading.RLock()
LIGHTING: dict[str, Any] | None = None

# Menu items that publish, submit, or quit around the save checks.
REFUSED_MENU = re.compile(r"steam workshop|source control|^file > (exit|recent|favorites)", re.I)


def tool(read_only: bool = False, destructive: bool = False, gui_lock: bool = False):
    """Register a tool that runs in a worker thread, so a slow one does not freeze the server."""

    def register(func):
        def call(args, kwargs):
            if gui_lock:
                with GUI_LOCK:
                    return func(*args, **kwargs)
            return func(*args, **kwargs)

        @functools.wraps(func)
        async def run(*args, **kwargs):
            return await anyio.to_thread.run_sync(call, args, kwargs)

        mcp.tool(
            annotations=ToolAnnotations(
                readOnlyHint=read_only, destructiveHint=destructive, openWorldHint=False
            )
        )(run)
        return func

    return register


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _require_gui() -> dict:
    procs = copy_gui_procs()
    if not procs:
        raise RuntimeError("the editor is not running; call launch_editor")
    return procs[0]


def _flush(pid: int, log: Path) -> None:
    """The editor buffers its log, so ask it to write before reading."""
    before = runtime.log_size(log)
    gui.exec_command(pid, "FLUSHLOG")
    gui.wait_for(lambda: runtime.log_size(log) > before, 2)


def _console(proc: dict, command: str, timeout_s: float = 30) -> dict:
    """Run a Command bar line, wait for the editor to be idle, and return what it logged."""
    pid, log = proc["pid"], gui_log(proc)
    _flush(pid, log)
    offset = runtime.log_size(log)
    result = gui.exec_command(pid, command)
    result["finished"] = gui.wait_idle(pid, timeout_s)
    result["dialogs"] = gui.dialog_report(pid)
    dismissed = gui.dismiss_known_dialogs(pid)
    if dismissed:
        result["dismissed"] = dismissed
    if any("deprecated" in text for text in dismissed):
        result["deprecated"] = True
    if gui.frame_enabled(pid):
        _flush(pid, log)
    result["log"] = [
        row for row in runtime.log_since(log, offset) if row.strip() and "FLUSHLOG" not in row
    ][-60:]
    result["editor_title"] = gui.editor_title(pid)
    return result


def _levels_from_log(log: Path) -> list[Path]:
    """The file the open level came from, and the files that the editor wrote since then. Empty for a new level."""
    files = []
    for row in runtime.log_since(log, 0):
        if "New File, Existing Package" in row or "TEMPLATE=1" in row:
            files = []
            continue
        load = re.search(r'MAP LOAD FILE="?([^"]+\.fmap)', row, re.I)
        match = load or re.search(r"Moving '[^']+' to '([^']+\.fmap)'", row, re.I)
        if match and "autosaves" not in match.group(1).lower():
            files = ([] if load else files) + [(EDITOR_WIN64 / match.group(1)).resolve()]
    return files


def _current_map_path(proc: dict) -> Path | None:
    """The open level's file, or None if it has none or the title and log disagree.

    The title alone is not safe: a console MAP LOAD leaves the previous map's name in it, and
    saving by that name would write one map over another.
    """
    title = (gui.current_map_from_title(gui.editor_title(proc["pid"])) or "").lower()
    return next((f for f in reversed(_levels_from_log(gui_log(proc))) if f.stem.lower() == title), None)


def _refuse_unsaved(pid: int, discard_changes: bool) -> None:
    if discard_changes:
        return
    unsaved = gui.modified_packages(pid)
    if unsaved:
        raise RuntimeError(
            f"unsaved changes in {unsaved}. Call save_map first, or pass discard_changes=true "
            "if the user agreed to lose them"
        )


# --- status and logs -------------------------------------------------------------------


@tool(read_only=True)
def editor_status(verbose: bool = False) -> dict[str, Any]:
    """Is the editor running, which map is open, what is blocking it, is a job running. Start here."""
    watched = list_watched()
    procs = copy_gui_procs(watched)
    pid = procs[0]["pid"] if procs else None
    title = gui.editor_title(pid) if pid else ""
    current = _current_map_path(procs[0]) if title else None
    status: dict[str, Any] = {
        "process_running": bool(procs),
        "gui_ready": bool(title),
        "pid": pid,
        "started_by_mcp": started_by_us(pid),
        "current_map": current.stem if current else ("Untitled" if title else None),
        "cook_running": bool(copy_cook_procs(watched)),
        "lightmass_running": any(p["name"].lower() == "unreallightmass.exe" for p in watched),
        "other_editor_running": any(p["role"] == "other_editor" for p in watched),
        "log": str(gui_log(procs[0])) if procs else str(runtime.latest_launch_log()),
    }
    if pid:
        status.update(gui.dialog_report(pid))
    if verbose:
        status["window_title"] = title
        status["windows"] = gui.visible_windows(pid) if pid else []
        status["processes"] = watched
        status["newest_crash_dump"] = runtime.newest_crash_dump()
        status["editor_exe"] = str(EDITOR_EXE)
    return status


@tool(read_only=True, gui_lock=True)
def read_log(kind: str = "launch", lines: int = 80, path: str = "", grep: str = "") -> dict[str, Any]:
    """Tail the editor log (kind=launch) or newest cook log (kind=cook), or pass a path. grep is a case-insensitive regex."""
    if not path and kind.lower() in {"launch", "editor"}:
        procs = copy_gui_procs()
        if procs and gui.frame_enabled(procs[0]["pid"]):
            _flush(procs[0]["pid"], gui_log(procs[0]))
    return runtime.read_log(kind=kind, lines=lines, path=path, grep=grep)


@tool(read_only=True)
def screenshot_editor(window: str = "", max_width: int = 1600) -> list:
    """Picture of the editor, even when other windows cover it. window picks another window by title, such as 'Content Browser' or 'Map Check'."""
    proc = _require_gui()
    dest = MCP_LOGS / f"{_stamp()}-editor.png"
    gui.take_screenshot(proc["pid"], dest, window)
    from PIL import Image as Pillow

    with Pillow.open(dest) as img:
        if img.width <= max_width:
            return [Image(path=dest), f"saved: {dest}"]
        small = MCP_LOGS / "last-screenshot-small.png"
        img.resize((max_width, round(img.height * max_width / img.width))).save(small)
    return [Image(path=small), f"full size: {dest}"]


@tool(read_only=True)
def report_dialogs() -> dict[str, Any]:
    """Open editor dialogs with their message text, and whether they block the editor."""
    return gui.dialog_report(_require_gui()["pid"])


@tool(gui_lock=True)
def dismiss_dialogs() -> dict[str, Any]:
    """Close Startup Tip, Load Errors, Welcome, Map Check and Message. Never stops a build or answers a save prompt."""
    pid = _require_gui()["pid"]
    return {"actions": gui.dismiss_known_dialogs(pid), **gui.dialog_report(pid)}


# --- launch and close ------------------------------------------------------------------


@tool(gui_lock=True)
def launch_editor(map_name: str = "", timeout_s: int = 90) -> dict[str, Any]:
    """Start the editor, optionally on a map. If it is already open, attach to it instead."""
    require_editor_exe()
    if copy_gui_procs():
        return {"launched": False, "attached": True, **editor_status()}
    if copy_cook_procs():
        raise RuntimeError("a cook is running; wait for job_status before you open the editor")
    timeout_s = max(15, min(int(timeout_s), 300))
    log = MCP_LOGS / f"{_stamp()}-gui-launch.log"
    args = [str(EDITOR_EXE), "editor", "-nosplash", "-nopause"]
    fmap = runtime.find_map(map_name) if map_name.strip() else None
    started = time.time()
    pid = runtime.spawn_editor_detached(runtime.editor_cmdline(args, log), str(EDITOR_WIN64))
    mark_started(pid)
    while time.time() < started + timeout_s:
        if gui.editor_frame(pid):
            break
        if not copy_gui_procs():
            raise RuntimeError(f"editor exited during launch; see {log}")
        dump = runtime.newest_crash_dump()
        if dump and Path(dump["path"]).stat().st_mtime >= started:
            raise RuntimeError(f"editor crashed during launch; dump {dump['path']}, log {log}")
        time.sleep(0.4)
    if not gui.editor_frame(pid):
        raise RuntimeError(f"editor window did not appear within {timeout_s}s; see {log}")
    # Startup dialogs arrive a moment after the frame does.
    time.sleep(1.5)
    result: dict[str, Any] = {"launched": True, "dismissed": gui.dismiss_known_dialogs(pid)}
    result["editor_has_sdk"] = bool(gui.wait_for(lambda: sdk.editor_has_sdk(pid), 20))
    if fmap:
        # The editor ignores a map name on its command line, so open it from the menu.
        result["open_map"] = open_map(str(fmap))
    return {**result, **editor_status()}


@tool(destructive=True, gui_lock=True)
def close_editor(discard_changes: bool = False, timeout_s: int = 30) -> dict[str, Any]:
    """Close the editor if this MCP launched it, including before a reload. Refuses when there are unsaved changes unless discard_changes is true."""
    running = copy_editor_procs()
    started = [p for p in running if started_by_us(p["pid"])]
    if not started:
        if running:
            raise RuntimeError(
                f"refusing to close editor pid {running[0]['pid']}: this MCP did not launch it"
            )
        return {"closed": False, "reason": "the editor is not running"}
    pid = started[0]["pid"]
    gui.require_ready(pid)
    _refuse_unsaved(pid, discard_changes)
    gui.close_editor_window(pid)
    deadline = time.time() + max(5, min(int(timeout_s), 120))
    while time.time() < deadline:
        if not any(p["pid"] == pid for p in copy_editor_procs()):
            return {"closed": True, "pid": pid}
        if discard_changes:
            gui.click_dont_save(pid)
        time.sleep(0.4)
    return {"closed": False, "pid": pid, **gui.dialog_report(pid)}


# --- editing a level -------------------------------------------------------------------


@tool(read_only=True)
def list_maps(filter: str = "", include_autosaves: bool = False) -> dict[str, Any]:
    """List .fmap maps of the editor, optionally only names containing filter."""
    rows = [
        row
        for row in runtime.list_maps(include_autosaves=include_autosaves)
        if filter.lower() in row["relative"].lower()
    ]
    return {"root": str(MAPS_DIR), "count": len(rows), "maps": rows}


@tool(destructive=True, gui_lock=True)
def new_level(template: str = "midday", discard_changes: bool = False) -> dict[str, Any]:
    """Start a level from a lighting template: midday, afternoon, morning or night. It is Untitled until save_map(path)."""
    name = template.lower().replace("lighting", "").strip()
    folder = EDITOR_ROOT / "Engine" / "Content" / "Maps" / "Templates"
    files = {p.stem.lower().removeprefix("template_"): p for p in folder.glob("*.umap")}
    if name not in files:
        raise ValueError(f"template must be one of {sorted(files)}")
    proc = _require_gui()
    gui.require_ready(proc["pid"])
    _refuse_unsaved(proc["pid"], discard_changes)
    result = _console(proc, f'MAP LOAD FILE="{files[name]}" TEMPLATE=1', timeout_s=60)
    result.pop("editor_title")
    result["ok"] = result["finished"] and any("New File" in row for row in result["log"])
    start = {
        "midday": "(-96, -1152, 80)",
        "afternoon": "(-800, -336, 80)",
        "morning": "(-1104, -288, 80)",
        "night": "(160, -1248, 80)",
    }.get(name, "an unknown position")
    result["warning"] = (
        f"The template has its own PlayerStart at {start}, a floor mesh at Z=0 and a cube at (0, 0, 128). "
        "Keep geometry clear of them, or remove each one with exec_command: SELECTNAME NAME=<actor>, then DELETE."
    )
    return result


@tool(destructive=True, gui_lock=True)
def open_map(map_name: str, discard_changes: bool = False, timeout_s: int = 120) -> dict[str, Any]:
    """Open a map from the Maps folder and confirm it loaded."""
    proc = _require_gui()
    fmap = runtime.find_map(map_name)
    gui.require_ready(proc["pid"])
    _refuse_unsaved(proc["pid"], discard_changes)
    loaded = gui.open_file(proc["pid"], fmap, discard_changes, max(10, min(int(timeout_s), 600)))
    dialogs = gui.dialog_report(proc["pid"])
    dismissed = gui.dismiss_known_dialogs(proc["pid"])
    if gui.frame_enabled(proc["pid"]):
        _flush(proc["pid"], gui_log(proc))
    return {
        "ok": loaded and _current_map_path(proc) == fmap.resolve(),
        "path": str(fmap),
        "dismissed": dismissed,
        **dialogs,
    }


@tool(destructive=True, gui_lock=True)
def save_map(path: str = "", overwrite: bool = False) -> dict[str, Any]:
    """Save the open level and its loaded sublevels, and confirm that the file changed. path is a map name or a .fmap under the Maps folder, for Save As."""
    proc = _require_gui()
    pid = proc["pid"]
    gui.require_ready(pid)
    _flush(pid, gui_log(proc))
    current = _current_map_path(proc)
    if path.strip():
        raw = Path(path.strip().strip('"'))
        dest = raw if raw.is_absolute() else MAPS_DIR / raw
        if dest.suffix.lower() != ".fmap":
            dest = dest.with_name(dest.name + ".fmap")
        dest = require_allowed_write(dest).resolve()
        if not is_under(dest, MAPS_DIR):
            raise ValueError(f"maps must be saved under {MAPS_DIR}")
        if dest.exists() and dest != current and not overwrite:
            raise ValueError(f"{dest.name} already exists; pass overwrite=true to replace it")
        dest.parent.mkdir(parents=True, exist_ok=True)
        saved = gui.save_as(pid, dest)
    else:
        if current is None:
            raise ValueError("this level has no file yet; pass a path")
        dest = require_allowed_write(current)
        saved = gui.save_current(pid, dest)
    levels = gui.save_all(pid, dest) if saved else []
    return {
        "ok": saved,
        "levels": levels or [dest.name],
        "path": str(dest),
        "bytes": dest.stat().st_size if dest.is_file() else 0,
        **gui.dialog_report(pid),
    }


@tool(gui_lock=True)
def import_t3d(path: str) -> dict[str, Any]:
    """Add the actors and brushes in a .t3d file to the open level. Run build_geometry afterwards."""
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError(src)
    proc = _require_gui()
    raw = src.read_bytes()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace").lstrip("\ufeff")
    level = gui.current_map_from_title(gui.editor_title(proc["pid"])) or "Untitled"
    # The editor renames the open level to the first Name= of the text.
    text, found = re.subn(r"^\s*Begin Map\b[^\r\n]*", lambda _: f"Begin Map Name={level}", text, count=1, flags=re.I)
    if not found:
        raise ValueError("a .t3d file with a level starts with the line Begin Map")
    copy = Path(tempfile.mkdtemp(prefix="blrsdk-")) / src.name
    try:
        copy.write_bytes(text.encode("utf-16"))
        return _console(proc, f'MAP IMPORTADD FILE="{copy}"', timeout_s=60)
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)


@tool(destructive=True, gui_lock=True)
def exec_command(command: str) -> dict[str, Any]:
    """Run an editor console command and return the log lines it produced. MAP NEW, MAP SAVE and MAP EXPORT are deprecated here and do nothing."""
    if re.search(r"\bMAP\s+(LOAD|SAVE)\b", command, re.I):
        raise ValueError("use open_map, new_level or save_map; they check for unsaved work")
    return _console(_require_gui(), command)


@tool(read_only=True)
def list_menu(filter: str = "") -> dict[str, Any]:
    """List editor menu commands for run_menu_command, optionally only paths containing filter."""
    rows = [
        row
        for row in gui.menu_items(_require_gui()["pid"])
        if filter.lower() in row["path"].lower()
    ]
    return {"count": len(rows), "items": rows}


@tool(destructive=True, gui_lock=True)
def run_menu_command(path: str) -> dict[str, Any]:
    """Run an editor menu item by path, such as 'Tools > Clean BSP Materials'. Use the dedicated tools for open, save, build and exit."""
    pid = _require_gui()["pid"]
    gui.require_ready(pid)
    item = gui.find_menu_item(pid, path)
    if REFUSED_MENU.search(item["path"]):
        raise ValueError(f"refused menu item: {item['path']}")
    gui.menu_command(pid, path)
    time.sleep(1.5)
    return {"ran": item, "editor_title": gui.editor_title(pid), **gui.dialog_report(pid)}


# --- building --------------------------------------------------------------------------


def _parse_map_check(rows: list[str]) -> list[str]:
    return [row.split("MapCheckForError:", 1)[1].strip() for row in rows if "MapCheckForError:" in row]


@tool(gui_lock=True)
def build_geometry() -> dict[str, Any]:
    """Rebuild BSP geometry. Needed after import_t3d."""
    return _console(_require_gui(), "MAP REBUILD", timeout_s=120)


@tool(gui_lock=True)
def build_paths(timeout_s: int = 120) -> dict[str, Any]:
    """Build AI paths, which puts PlayerStarts on the navigation list. Returns any map check findings."""
    proc = _require_gui()
    pid, log = proc["pid"], gui_log(proc)
    gui.require_ready(pid)
    _flush(pid, log)
    offset = runtime.log_size(log)
    gui.menu_command(pid, "Build > AI Paths")
    time.sleep(1)
    gui.wait_idle(pid, timeout_s)
    gui.dismiss_known_dialogs(pid)
    _flush(pid, log)
    rows = runtime.log_since(log, offset)
    text = "\n".join(rows)
    built = re.search(r"Built mesh for (\d+) out of (\d+) pylons", text)
    polygons = re.search(r"TotalPolys: (\d+)", text)
    return {
        "ok": bool(built and built[1] == built[2] != "0"),
        "pylons": f"{built[1]} of {built[2]}" if built else "no Pylon in the level, so bots do not walk",
        "polygons": int(polygons[1]) if polygons else 0,
        "map_check": _parse_map_check(rows),
        "next": "save_map, or the cook will not see the new paths",
    }


@tool(read_only=True, gui_lock=True)
def map_check() -> dict[str, Any]:
    """Run the editor's map check and return its errors and warnings as text."""
    result = _console(_require_gui(), "MAP CHECK DONTDISPLAYDIALOG", timeout_s=60)
    rows = _parse_map_check(result["log"])
    current = _current_map_path(_require_gui())
    return {"map": current.stem if current else "Untitled", "count": len(rows), "findings": rows}


def _is_idle(pid: int, log: Path) -> bool:
    if not gui.frame_enabled(pid) or gui.find_window(pid, gui.BUILD_DIALOG):
        return False
    try:
        with GUI_LOCK:
            gui.dismiss_known_dialogs(pid)
            _flush(pid, log)
    except RuntimeError:        # the build dialog of a big map opens late
        return False
    return True


def _lighting_report(wait_s: float) -> dict[str, Any]:
    global LIGHTING
    job = LIGHTING
    assert job is not None
    pid, log = job["pid"], job["log"]
    deadline = time.time() + wait_s

    def report(**extra) -> dict[str, Any]:
        elapsed = round(time.time() - job["started"], 1)
        return {"job": "lighting", "quality": job["quality"], "elapsed_s": elapsed, **extra}

    while True:
        if not any(p["pid"] == pid for p in copy_gui_procs()):
            LIGHTING = None
            return report(running=False, ok=False, error=f"the editor exited; see {log}")
        if _is_idle(pid, log):
            rows = runtime.log_since(log, job["offset"])
            done = [row for row in rows if "Illumination:" in row or "Lightmass on" in row]
            # The build dialog takes a moment to appear after OK, so do not give up at once.
            if done or time.time() - job["started"] > 20:
                LIGHTING = None
                return report(
                    running=False,
                    ok=bool(done),
                    summary=done,
                    map_check=_parse_map_check(rows),
                    log_tail=[] if done else rows[-30:],
                    next="save_map, or the cook will not see the new lighting",
                )
        if time.time() >= deadline:
            return report(
                running=True,
                dialogs=gui.dialog_report(pid)["dialogs"],
                next="call job_status until running is false",
            )
        time.sleep(1)


@tool(gui_lock=True)
def build_lighting(quality: str = "preview", wait_s: int = 45) -> dict[str, Any]:
    """Bake lighting with Lightmass. quality: preview, medium, high or production. Returns running=true if not done after wait_s; then poll job_status."""
    global LIGHTING
    if LIGHTING:
        return _lighting_report(0)
    proc = _require_gui()
    pid, log = proc["pid"], gui_log(proc)
    gui.require_ready(pid)
    _flush(pid, log)
    offset = runtime.log_size(log)
    level = gui.start_lighting(pid, quality)
    LIGHTING = {
        "pid": pid, "log": log, "offset": offset, "quality": level, "started": time.time(),
    }
    return _lighting_report(max(0, min(int(wait_s), 600)))


# --- jobs and the SDK --------------------------------------------------------------------


@tool(read_only=True)
def job_status(wait_s: int = 30) -> dict[str, Any]:
    """Progress or result of the running lighting build or SDK job: a bake, a port, an import, an export, a test. Waits up to wait_s for it to finish."""
    wait_s = max(0, min(int(wait_s), 600))
    if LIGHTING:
        return _lighting_report(wait_s)
    if tools.JOB:
        return tools.JOB.report(wait_s)
    for proc in copy_gui_procs():
        if gui.find_window(proc["pid"], gui.BUILD_DIALOG):
            return {"running": True, "job": "a build that this server did not start", "dialogs": gui.dialog_report(proc["pid"])["dialogs"]}
    return {"running": False, "note": "this server started no lighting build and no SDK job"}


tools.register(tool)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
