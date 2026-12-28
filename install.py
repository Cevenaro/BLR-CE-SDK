"""Patch your own copy of the Blacklight: Retribution Community Editor 1.26 and install the BLR SDK with its MCP server.

Copy the "Blacklight Retribution Community Editor" folder from Steam into this folder, then run
install.bat. Running it again is safe: finished steps are skipped.

THIS MATERIAL IS NOT MADE OR SUPPORTED BY HARDSUIT LABS.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "mcp"), str(ROOT / "patch"), str(ROOT / "tools")]

from paths import EDITOR_EXE, EDITOR_ROOT, MAPS_DIR, SDK_HOME, refuse_reason  # noqa: E402

QUIET_INI = {
    "[WelcomeScreen]": "bShowAtStartup=False",
    "[StartupTipDialog]": "ShowAtStartup=False",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_editor() -> None:
    reason = refuse_reason(EDITOR_ROOT)
    if reason:
        raise SystemExit(f"{reason}\nUse a copy, so Steam keeps its original.")
    if not EDITOR_EXE.is_file():
        raise SystemExit(
            f"Editor not found: {EDITOR_EXE}\n\n"
            'Copy the "Blacklight Retribution Community Editor" folder from\n'
            f"steamapps\\common into {ROOT}\nand run this again."
        )


def patched_exe(patch: dict) -> bytes | None:
    """The patched exe, or None if it is already patched. Stops on any other version."""
    data = EDITOR_EXE.read_bytes()
    if sha256(data) == patch["patched_sha256"]:
        return None
    if sha256(data) != patch["stock_sha256"]:
        raise SystemExit(
            "This is not the stock 1.26 editor exe, so nothing was changed.\n"
            "Use a fresh copy of the editor from Steam."
        )
    out = bytearray(data)
    for edit in patch["edits"]:
        at, old, new = int(edit["offset"], 16), bytes.fromhex(edit["old"]), bytes.fromhex(edit["new"])
        if out[at : at + len(old)] != old:
            raise SystemExit(f"unexpected bytes at {edit['offset']}; nothing was changed")
        out[at : at + len(new)] = new
    insert = patch["insert"]
    at = int(insert["offset"], 16)
    out[at:at] = bytes.fromhex(insert["bytes"]).ljust(insert["pad_to"], b"\0")
    if sha256(out) != patch["patched_sha256"]:
        raise SystemExit("the patched exe does not match its expected hash; nothing was changed")
    return bytes(out)


def install_exe(data: bytes) -> None:
    backup = EDITOR_EXE.with_name(EDITOR_EXE.name + ".stock")
    fresh = EDITOR_EXE.with_name(EDITOR_EXE.name + ".new")
    shutil.copy2(EDITOR_EXE, backup)
    fresh.write_bytes(data)
    try:
        os.replace(fresh, EDITOR_EXE)
    except PermissionError:
        fresh.unlink()
        raise SystemExit("The editor exe is in use. Close the editor and run this again.") from None


def quiet_startup() -> bool:
    ini = EDITOR_ROOT / "FoxGame" / "Config" / "DefaultEditorUserSettings.ini"
    text = ini.read_bytes().decode("latin-1")
    missing = [f"\r\n{head}\r\n{row}\r\n" for head, row in QUIET_INI.items() if head not in text]
    if missing:
        ini.write_bytes((text.rstrip() + "\r\n" + "".join(missing)).encode("latin-1"))
    return bool(missing)


def install_maps() -> list[str]:
    added = []
    for src in sorted((ROOT / "maps").glob("*.fmap")):
        dest = MAPS_DIR / src.name
        if not dest.exists():
            shutil.copy2(src, dest)
            added.append(src.name)
    return added


def sdk_zip(pack: dict, folder: Path) -> Path:
    """The SDK pack: a file that is already in this folder, or a download. Its hash must match."""
    name = pack["url"].rsplit("/", 1)[1]
    path = ROOT / name
    if not path.is_file():
        path = folder / name
        print("Downloading", pack["url"], flush=True)
        try:
            urllib.request.urlretrieve(pack["url"], path)
        except OSError as ex:
            raise SystemExit(f"The download failed: {ex}\nPut {name} into {ROOT} and run this again.") from None
    if sha256(path.read_bytes()) != pack["sha256"]:
        raise SystemExit(f"{path} is not the expected SDK pack; the SDK was not installed.")
    return path


def install_sdk(pack: dict) -> bool:
    """Replaces the programs of the SDK. Its settings, bakes, ports and backups stay."""
    marker = SDK_HOME / "installed-pack.txt"
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == pack["sha256"]:
        return False
    with tempfile.TemporaryDirectory() as temp:
        with zipfile.ZipFile(sdk_zip(pack, Path(temp))) as pack_file:
            try:
                marker.unlink(missing_ok=True)
                for part in ("backend", "bin", "scripts"):
                    if (SDK_HOME / part).is_dir():
                        shutil.rmtree(SDK_HOME / part)
                pack_file.extractall(EDITOR_ROOT)
            except PermissionError:
                raise SystemExit(
                    "The SDK is in use. Close the editor and turn off the blr-ce MCP server, then run this again."
                ) from None
    marker.write_text(pack["sha256"] + "\n", encoding="utf-8")
    return True


def main() -> None:
    check_editor()
    exe = patched_exe(json.loads((ROOT / "patch" / "editor_exe.json").read_text(encoding="utf-8")))

    print("Python packages...", flush=True)
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
         "-r", str(ROOT / "requirements.txt")],
        check=True,
    )
    if exe:
        install_exe(exe)
    print("Editor exe:", "patched (original kept as .stock)" if exe else "already patched")

    import missing_packages

    print("Missing packages:", ", ".join(missing_packages.build()) or "already there")
    sdk = json.loads((ROOT / "patch" / "sdk.json").read_text(encoding="utf-8"))
    print("BLR SDK:", f"{sdk['version']} installed" if install_sdk(sdk) else "already installed")
    print("Startup popups:", "turned off" if quiet_startup() else "already off")
    print("Maps:", ", ".join(install_maps()) or "already there")
    print(f"\nDone. Open {ROOT} as the project folder and enable the blr-ce MCP server.")


if __name__ == "__main__":
    main()
