"""The tools of the SDK: assets of both games and the editor, imports, ports, materials, scripts, bakes and test runs."""
from __future__ import annotations

import time
from collections import Counter
from pathlib import Path
from typing import Any

from mcp.server.fastmcp.utilities.types import Image

from . import gui_ops as gui
from . import sdk
from .paths import CONTENT, MCP_LOGS
from .procs import copy_gui_procs

JOB: sdk.Job | None = None
ask = sdk.SHARED.call


def start(name: str, method: str, params: dict, wait_s: int, then=None) -> dict[str, Any]:
    global JOB
    if JOB and JOB.result is None:
        raise RuntimeError(f"{JOB.name} is still running; poll job_status or call stop_job")
    JOB = sdk.Job(name, method, params, then)
    return JOB.report(max(0, min(int(wait_s), 600)))


def _editor() -> int | None:
    """The process id of an editor that runs with the SDK."""
    procs = copy_gui_procs()
    return procs[0]["pid"] if procs and sdk.editor_has_sdk(procs[0]["pid"]) else None


def _show(packages: list, files: list, assets: list) -> str:
    if not packages:
        return "No new packages."
    pid = _editor()
    if not pid:
        return "The editor does not run. It lists the new packages at its next start."
    try:
        return sdk.editor_call(pid, "show_packages", packages=packages, files=files, assets=assets)
    except sdk.SdkError as ex:
        return str(ex)


def _require_saved(what: str) -> None:
    procs = copy_gui_procs()
    if procs:
        unsaved = gui.modified_packages(procs[0]["pid"])
        if unsaved:
            raise RuntimeError(f"unsaved changes in {unsaved}. {what} reads the saved files, so call save_map or save_package first")


def _short(out: dict) -> dict:
    """The part of a bake or export result that a client needs. bake_report and list_ports have the rest."""
    keep = ("folder", "zip", "problems", "hints", "failed", "counts")
    return {**{k: v for k, v in out.items() if k != "targets"},
            "targets": {t: {k: r[k] for k in keep if k in r} for t, r in out.get("targets", {}).items()}}


def register(tool) -> None:
    """Adds the tools to the server with its decorator `tool`."""

    # Folders and jobs

    @tool(read_only=True)
    def sdk_status() -> dict[str, Any]:
        """The folders of the editor and of both games, why a game is not available, and whether the running editor has the SDK."""
        return {**ask("status"), "editor_has_sdk": _editor() is not None, "job": JOB.report(0) if JOB and JOB.result is None else None}

    @tool()
    def set_folders(game140: str = "", game302: str = "", find: bool = False) -> dict[str, Any]:
        """Set the folder of Blacklight 1.40 or 3.02. find=true looks for a missing game in the Steam libraries. A game without a folder is not a target."""
        out = ask("set_folders", {k: v for k, v in (("game140", game140), ("game302", game302)) if v})
        return ask("find_folders") if find else out

    @tool(destructive=True)
    def stop_job() -> dict[str, Any]:
        """Stop the running SDK job, such as a bake, a port or an import."""
        if not JOB or JOB.result is not None:
            return {"stopped": False, "reason": "no SDK job is running"}
        JOB.stop()
        JOB.report(10)
        ask("clean_up")
        return {"stopped": True, "job": JOB.name}

    @tool(destructive=True)
    def sdk_command(name: str = "", params: dict | None = None) -> Any:
        """Run any command of the SDK service by its name. Without a name it lists every command with its parameters."""
        return ask(name, params or {}) if name else ask("commands")

    # Assets

    @tool(read_only=True)
    def list_packages(source: str, filter: str = "") -> dict[str, Any]:
        """Packages of a source: 1.40, 3.02 or editor. A package with a problem is damaged; repair_package can fix one of the editor."""
        rows = [r for r in ask("packages", {"source": source}) if filter.lower() in r["file"].lower()]
        return {"count": len(rows), "packages": rows[:400]}

    @tool(read_only=True)
    def search_assets(source: str, text: str = "", classes: list[str] | None = None, limit: int = 60) -> dict[str, Any]:
        """Find assets in 1.40, 3.02 or the editor. text: words that the path or the package file contains. Other tools take a result as "Class Path"."""
        return ask("search", {"source": source, "text": text, "classes": classes or [], "limit": max(1, min(int(limit), 1000)), "assets": True})

    @tool(read_only=True)
    def open_package(source: str, file: str, classes: list[str] | None = None) -> dict[str, Any]:
        """Every object of one package, with its index. classes keeps only these classes."""
        out = ask("open", {"source": source, "file": file})
        if classes:
            out["objects"] = [o for o in out["objects"] if o["class"] in classes]
        out["count"] = len(out["objects"])
        out["objects"] = out["objects"][:1500]
        return out

    @tool(read_only=True)
    def describe_object(source: str, file: str, path: str) -> dict[str, Any]:
        """The properties and the facts of one object. path is its path or its index in the package."""
        return ask("object", {"source": source, "file": file, "path": path})

    @tool(read_only=True)
    def asset_picture(source: str, file: str, path: str, size: int = 512) -> list:
        """Picture of a texture or of a mesh, read directly from a package file. The editor does not have to run."""
        out = MCP_LOGS / f"asset-{time.time_ns()}.png"
        facts = ask("picture", {"source": source, "file": file, "path": path, "size": size, "out": str(out)})
        return [Image(path=out), str(facts)]

    @tool()
    def export_files(source: str, file: str, paths: list[str], format: str = "", folder: str = "") -> dict[str, Any]:
        """Write objects of a package as files: textures as png, tga or dds, meshes as obj. Without a format each class uses its usual one."""
        return ask("export", {"source": source, "file": file, "paths": paths, "format": format, "folder": folder})

    @tool()
    def import_assets(source: str, assets: list[str], wait_s: int = 45) -> dict[str, Any]:
        """Copy assets of 1.40 or 3.02, with everything that they use, into packages of the editor (Content/Imported). assets: "Class Package.Path" from search_assets. An open editor shows them at once."""
        def then(r):
            return {**r, "editor": _show(r["packages"], r["files"], r["names"])}
        return start(f"import {len(assets)} assets", "import_objects", {"source": source, "objects": assets}, wait_s, then)

    @tool()
    def port_assets(source: str, target: str, name: str, assets: list[str], preview: bool = False, shaders: bool = True, wait_s: int = 45) -> dict[str, Any]:
        """Copy finished assets of one game into a new package for the other game, with converted shaders. name: the new package. preview=true writes no files. install_port copies the result into the game."""
        return start(f"port {name} to {target}", "port_analyse" if preview else "port",
                     {"source": source, "target": target, "name": name, "objects": assets, "shaders": shaders}, wait_s)

    @tool()
    def export_assets(assets: list[str], target: str, name: str, wait_s: int = 45) -> dict[str, Any]:
        """Compile assets of the editor into a new package for a game. target: 1.40, 3.02 or both. assets: "Class Package.Path". Save the packages first."""
        _require_saved("An export")
        return start(f"export {name} for {target}", "export_assets", {"assets": assets, "target": target, "name": name}, wait_s, _short)

    @tool(read_only=True)
    def list_ports() -> list:
        """The packages that port_assets and export_assets made."""
        return ask("ports")

    @tool(destructive=True)
    def install_port(name: str, target: str) -> dict[str, Any]:
        """Copy the files of a port or an export into the game folder. The game must be closed. uninstall removes them."""
        return ask("port_install", {"name": name, "target": target})

    @tool(destructive=True)
    def repair_package(file: str) -> dict[str, Any]:
        """Repair a damaged package of the editor. The old file goes into SDK/backup. Close the editor first when it has the package open."""
        return ask("repair_package", {"file": file})

    # New content

    @tool(read_only=True)
    def group_pictures(files: list[str]) -> list:
        """The materials that picture files or folders make. Wall_D, Wall_N, Wall_S and Wall_E are the colour, normal, specular and glow of one material Wall. Give the result to new_materials."""
        return ask("pictures", {"files": files})

    @tool()
    def new_materials(package: str, materials: list[dict], group: str = "Materials", blend: str = "opaque", two_sided: bool = False,
                      tiling: float = 1.0, uses: list[str] | None = None) -> dict[str, Any]:
        """Make a new editor package with textures and materials from pictures. materials: rows of group_pictures, or {name, colour, normal, specular, glow}. blend: opaque, masked, translucent or additive. uses: maps, characters, effects, decals."""
        out = ask("new_materials", {"package": package, "materials": materials, "group": group, "blend": blend, "two_sided": two_sided,
                                    "tiling": tiling, "uses": uses or ["maps", "characters"]})
        return {**out, "editor": _show([out["package"]], [out["file"]], [a for a in out["assets"] if a.startswith("Material ")])}

    @tool(gui_lock=True)
    def import_texture(file: str, package: str, name: str, group: str = "") -> dict[str, Any]:
        """Import one picture (png, tga, bmp) as a Texture2D into a package of the open editor. save_package writes the package.

        A texture with that name gets the new picture and keeps its settings."""
        from .server import _console, _require_gui
        path = Path(file)
        if not path.is_file():
            raise FileNotFoundError(path)
        proc = _require_gui()
        out = _console(proc, f'NEW TextureFactory NAME={name} PACKAGE={package}' + (f' GROUP={group}' if group else "")
                       + f' FILE="{path.resolve()}"', timeout_s=60)
        question = gui.find_window(proc["pid"], "Overwrite existing file?")
        if question:
            out["answered"] = "Overwrite existing file? " + gui.press(question, "Keep")
            gui.wait_idle(proc["pid"], 60)
            out["dialogs"] = gui.dialog_report(proc["pid"])
        return out

    @tool(destructive=True, gui_lock=True)
    def save_package(package: str) -> dict[str, Any]:
        """Save a content package that is open in the editor. A new package goes into Content/Packages. Use save_map for a level."""
        from .server import _console, _require_gui
        proc = _require_gui()
        have = [p for p in CONTENT.rglob(package + ".upk") if "autosaves" not in str(p).lower()]
        file = have[0] if have else CONTENT / "Packages" / (package + ".upk")
        before = file.stat().st_mtime_ns if file.is_file() else 0
        out = _console(proc, f'OBJ SAVEPACKAGE PACKAGE="{package}" FILE="{file}"', timeout_s=120)
        return {"ok": file.is_file() and file.stat().st_mtime_ns > before, "file": str(file), "log": out["log"], "dialogs": out["dialogs"]}

    # The SDK in the editor

    @tool(gui_lock=True)
    def open_in_editor(asset: str) -> str:
        """Open an asset "Class Package.Path" in its editor window, such as the Material Editor. screenshot_editor then takes a picture by the window title."""
        return sdk.editor_call(_need_editor(), "open_asset", asset=asset)

    @tool(read_only=True, gui_lock=True)
    def editor_asset_picture(asset: str, size: int = 512) -> list:
        """Preview of an editor asset "Class Package.Path" as the editor draws it, with its real material."""
        out = MCP_LOGS / f"thumb-{time.time_ns()}.png"
        sdk.editor_call(_need_editor(), "asset_picture", asset=asset, file=str(out), size=size)
        return [Image(path=out), asset]

    @tool()
    def open_sdk_page(page: str = "Packages") -> str:
        """Open the SDK window of the editor. page: Packages, Porter, Scripts, Maps, Navigation, Mods or Settings."""
        return sdk.editor_call(_need_editor(), "open_page", page=page)

    def _need_editor() -> int:
        pid = _editor()
        if not pid:
            raise RuntimeError("no editor with the SDK runs; call launch_editor")
        return pid

    # Scripts

    def need_scripts(source: str) -> str:
        if not ask("script_classes", {"source": source})["classes"]:
            raise RuntimeError(f"call decompile_scripts for {source} first")
        return source

    @tool()
    def decompile_scripts(source: str, all_packages: bool = False, wait_s: int = 45) -> dict[str, Any]:
        """Decompile the UnrealScript classes of 1.40, 3.02 or the editor. Do this one time before the other script tools."""
        return start(f"decompile {source}", "decompile", {"source": source, "all_packages": all_packages}, wait_s)

    @tool(read_only=True)
    def list_script_classes(source: str, filter: str = "") -> dict[str, Any]:
        """The decompiled classes whose name contains filter."""
        out = ask("script_classes", {"source": need_scripts(source)})
        rows = [c for c in out.get("classes", []) if filter.lower() in str(c).lower()]
        return {**{k: v for k, v in out.items() if k != "classes"}, "count": len(rows), "classes": rows[:500]}

    @tool(read_only=True)
    def read_script(source: str, package: str, name: str) -> dict[str, Any]:
        """The source text of one class, such as package FoxGame, name FoxPC."""
        return ask("script", {"source": need_scripts(source), "package": package, "name": name})

    @tool(read_only=True)
    def search_scripts(source: str, text: str, regex: bool = False, limit: int = 100) -> dict[str, Any]:
        """Lines of all decompiled classes that contain a text or match a regular expression."""
        return ask("script_search", {"source": need_scripts(source), "text": text, "regex": regex, "limit": limit})

    @tool(read_only=True)
    def compare_script(package: str, name: str, old: str = "1.40", new: str = "3.02") -> dict[str, Any]:
        """The difference of one class between two sources."""
        need_scripts(old), need_scripts(new)
        return ask("script_compare", {"package": package, "name": name, "old": old, "new": new})

    # Maps

    @tool(read_only=True)
    def list_game_maps(source: str, filter: str = "") -> list:
        """The finished maps of 1.40 or 3.02. level: the file of the editable level that open_game_map made, if any."""
        return [{"name": m["name"], "sublevels": len(m["files"]) - 1, "level": m["level"]}
                for m in ask("game_maps", {"source": source}) if filter.lower() in m["name"].lower()]

    @tool(destructive=True)
    def add_missing_shaders(map_name: str, wait_s: int = 90) -> dict[str, Any]:
        """Repair the look of a finished 3.02 map, such as a map from 1.40 with a pink and green road: add the DirectX 9 and DirectX 11 shaders that the game lacks. They go into small packages next to the map. The map and the shader caches of the game do not change, and uninstall removes the packages. The game must be closed."""
        return start(f"shaders of {map_name}", "add_shaders", {"name": map_name}, wait_s)

    @tool(destructive=True)
    def open_game_map(source: str, name: str, replace: bool = False, discard_changes: bool = False, wait_s: int = 90) -> dict[str, Any]:
        """Make an editable level from a finished map of 1.40 or 3.02 and open it: meshes, terrain, lights, decals, effects, sounds, volumes, spawns, objectives and Kismet. The level is named <Map>_From140 or <Map>_From302, with one file for each sublevel. replace=true makes an existing level again and keeps a copy in SDK/backup. It has no baked light and no navigation mesh: call build_lighting, and build_paths for bots, before a bake."""
        from .server import _refuse_unsaved
        pid = _need_editor()
        gui.require_ready(pid)
        _refuse_unsaved(pid, discard_changes)

        def then(r):
            sdk.editor_call(pid, "make_levels", 600, levels=r["levels"], template=r["template"], files=r["files"])
            kismet = ask("add_kismet", {"source": source, "name": name})
            done = sdk.editor_call(pid, "open_levels", 600, levels=r["levels"])
            return {"editor": done, "kismet": kismet, "levels": [{"name": x["name"], "file": x["file"], "actors": x["actors"]} for x in r["levels"]],
                    "actors": r["actors"], "new_packages": r["packages"], "report": r["report"]}
        return start(f"open {name} of {source}", "open_level", {"source": source, "name": name, "replace": replace}, wait_s, then)

    @tool()
    def bake_map(map_name: str, targets: list[str] | None = None, version: str = "1.0.0", wait_s: int = 45) -> dict[str, Any]:
        """Bake a saved map into finished files for 1.40, 3.02 or both (the default): cook, convert, check and pack. The editor can stay open. Returns running=true if it is not done after wait_s; then poll job_status."""
        _require_saved("A bake")
        ready = [t for t, v in ask("status")["targets"].items() if not v["problem"]]
        return start(f"bake {map_name}", "bake", {"map": map_name, "targets": targets or ready, "version": version}, wait_s, _short)

    @tool(read_only=True)
    def bake_report(map_name: str, target: str) -> dict[str, Any]:
        """The report of the last bake of a map for 1.40 or 3.02."""
        return ask("build", {"map": map_name, "target": target})

    @tool(read_only=True)
    def list_navigation(source: str) -> dict[str, Any]:
        """The maps of 1.40, 3.02 or the editor with a navigation mesh. Bots walk only on this mesh."""
        return {"files": [m["file"] for m in ask("nav_maps", {"source": source})]}

    @tool(read_only=True)
    def check_navigation(source: str, file: str) -> dict[str, Any]:
        """Check the navigation mesh of a map from list_navigation: connected floor, and spawns and objectives without good floor."""
        r = ask("nav_open", {"source": source, "file": file})
        states = Counter(p[2] for p in r["polys"])
        return {"file": file, "report": r["report"], "polygons": {"main floor": states[0], "with a way back": states[1], "only a way out": states[3], "loose": states[2]}}

    @tool(read_only=True)
    def list_navigation_floor(source: str, file: str, x: float, y: float, radius: float = 600) -> dict[str, Any]:
        """The polygons of a navigation mesh near a point of the map, for repair_navigation. Each line: pylon, polygon, state, center. state: main, back (with a way back), out (only a way out, normal for a spawn room) or loose (no way to the main floor)."""
        out = []
        for idx, i, state, c in ask("nav_open", {"source": source, "file": file})["polys"]:
            at = [round(sum(c[k::3]) / (len(c) // 3)) for k in range(3)]
            if abs(at[0] - x) <= radius and abs(at[1] - y) <= radius:
                out.append("%d %d %s %d,%d,%d" % (idx, i, ("main", "back", "loose", "out")[state], *at))
        return {"polygons": out}

    @tool()
    def repair_navigation(source: str, file: str, connect: list[list[int]] | None = None, remove: list[list[int]] | None = None, remove_loose: bool = False) -> dict[str, Any]:
        """Write a repaired copy of a game map. connect: [[pylon, polygon, pylon, polygon], ...] adds walk, drop or jump links. remove: [[pylon, polygon], ...]. remove_loose removes the floor without a way to the main floor. install_navigation puts the copy into the game. Test it with bots."""
        remove = list(remove or [])
        if remove_loose:
            polys = ask("nav_open", {"source": source, "file": file})["polys"]
            joined = {tuple(x[k:k + 2]) for x in connect or [] for k in (0, 2)}
            good = {p[0] for p in polys if p[2] != 2}
            remove += [p[:2] for p in polys if p[2] == 2 and p[0] in good and tuple(p[:2]) not in joined]
        return ask("nav_repair", {"source": source, "file": file, "remove": remove, "connect": connect or []})

    @tool(destructive=True)
    def install_navigation(name: str, target: str) -> dict[str, Any]:
        """Put a repaired navigation mesh into the game folder. The original file moves to blrsdk-originals, and uninstall brings it back. Only the server needs it."""
        return ask("nav_install", {"name": name, "target": target})

    @tool(destructive=True)
    def install_map(map_name: str, target: str) -> dict[str, Any]:
        """Copy a baked map into the game folder. The game must be closed."""
        return ask("install", {"map": map_name, "target": target})

    @tool(destructive=True)
    def remove_map(map_name: str, target: str) -> dict[str, Any]:
        """Take one baked map out of the game folder. The bake stays in the SDK folder. The game must be closed."""
        return ask("remove", {"map": map_name, "target": target})

    @tool()
    def make_mod_zip(map_name: str, id: str = "", name: str = "", version: str = "", author: str = "", description: str = "") -> dict[str, Any]:
        """Pack the last 1.40 bake of a map as one mod zip with mod.json, for players and servers. Empty details come from the last mod zip of the map. The id must stay the same in every version, and each new version needs a higher number. This only writes a file: the user publishes it."""
        r = ask("mod_zip", {"map": map_name, "id": id, "name": name, "version": version, "author": author, "description": description})
        return {k: v for k, v in r.items() if k != "problems"}

    @tool(read_only=True)
    def check_mod_zip(file: str) -> dict[str, Any]:
        """Test a mod zip against the rules for 1.40 map mods: its layout, mod.json, the hash of every file, and packages without script code."""
        return ask("check_mod_zip", {"file": file})

    @tool(destructive=True)
    def uninstall(target: str, contains: str = "") -> dict[str, Any]:
        """Remove the files that the SDK copied into a game folder. contains keeps this to files with that text in their path."""
        return ask("uninstall", {"target": target, "contains": contains})

    @tool(read_only=True)
    def installed_files(target: str) -> list:
        """The files of the SDK in a game folder."""
        return ask("installed", {"target": target})

    @tool(read_only=True)
    def list_mods(target: str) -> list:
        """The packages in a game folder that are not part of the released game, for each mod. conflicts: a package that another mod or the game has with another GUID. A player with the other package cannot join."""
        return [{"name": m["name"], "packages": len(m["files"]), "size_mb": round(m["size"] / 1048576, 1), "from_sdk": m["sdk"],
                 "conflicts": m["conflicts"]} for m in ask("mods", {"target": target})]

    @tool(read_only=True)
    def check_mod(target: str, name: str, wait_s: int = 90) -> dict[str, Any]:
        """Check the files of a mod from list_mods: every texture and mip, the DirectX 9 and DirectX 11 shaders of every material, and objects that no file of the game has."""
        return start(f"check {name} in {target}", "check_mod", {"target": target, "name": name}, wait_s)

    @tool(destructive=True)
    def play_map(map_name: str, target: str, mode: str = "", bots: int = 0) -> dict[str, Any]:
        """Install a baked map and open it in the game, in a window for the user.

        A bake contains every mode that has a sublevel. mode picks one of them, and empty means TDM or the first one.
        The error for a wrong mode lists the modes of the map.
        3.02 joins a local server of its own, which ends with the game."""
        return ask("play", {"map": map_name, "target": target, "mode": mode, "bots": bots})

    @tool(destructive=True)
    def test_map(map_name: str, target: str, mode: str = "", seconds: int = 60, wait_s: int = 90) -> dict[str, Any]:
        """Load a baked map in the game on a hidden desktop and tell whether the game stays alive. It takes pictures where the game allows them."""
        return start(f"test {map_name} in {target}", "test", {"map": map_name, "target": target, "mode": mode, "seconds": seconds}, wait_s)
