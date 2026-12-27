"""Find the v1.40 ID of a material the Community Editor saved under a newer one.

The v1.40 client draws the default checker when a material's ID is not in
RefShaderCache-PC-D3D-SM5.upk. Some editor parents (MT_Enviro_SpecA, MT_Enviro_SpecMult)
are the same material as in v1.40 with a new ID, so the stock ID finds the stock shaders.
stock-material-ids.json lists the v1.40 IDs, material names and texture names.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

TABLE = Path(__file__).resolve().parent / "stock-material-ids.json"
ID_AT = 12  # v841 material tail: 0, 0, texcoord count, Id, 1, texture count, texture refs


def object_name(pkg, index: int) -> str:
    if not index:
        return ""
    row = pkg.exports[index - 1] if index > 0 else pkg.imports[-index - 1]
    return pkg.name_str(row.object_name, row.object_name_num).lower()

def material_key(pkg, tail: bytes) -> tuple[str, list[str]] | None:
    """(Id hex, texture object names) of a v841 material tail."""
    if len(tail) < 36 or tail[:8] != bytes(8) or struct.unpack_from("<I", tail, 8)[0] > 8:
        return None
    count = struct.unpack_from("<i", tail, 32)[0]
    if not 0 <= count <= 64 or 36 + count * 4 > len(tail):
        return None
    refs = struct.unpack_from(f"<{count}i", tail, 36)
    return tail[ID_AT:ID_AT + 16].hex(), [object_name(pkg, r) for r in refs]


def load() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def stock_id(data: dict, name: str, key: tuple[str, list[str]]) -> str | None:
    """Stock Id for a material whose own Id has no v1.40 shaders. None if there is no safe match."""
    ids = {row[0] for row in data["materials"].get(name.lower(), []) if row[1] == key[1]}
    return ids.pop() if len(ids) == 1 else None

