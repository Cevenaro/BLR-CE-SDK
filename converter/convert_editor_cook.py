"""Rewrite a Community Editor cook (864/2/10499/136) into v1.40 packages (841/2/8788/135).

Measured 864 -> 841 deltas:
- UTexture2D / LightMapTexture2D / ShadowMapTexture2D / TerrainWeightMapTexture: strip the 28-byte mobile tail
- UStaticMesh: strip 4 pre-LOD bytes and 8 trailing bytes
- Cooked UMaterial / UDecalMaterial:
    864: u32=1, u32=0, qualityCount, qualityCount*(id,flag), then the v841 body, plus 12 trailing bytes
    841: u32=0, u32=0, then that body without the 12 trailing bytes
- Cooked UMaterialInstanceConstant:
    lead DWORD 1 (no static permutation): strip the extra DWORD, replace the 16-byte 864 clip
    block with a float
    lead DWORD 3 (static permutation): strip the leading DWORD, replace the 16-byte clip block
    with a float, keep the first quality resource, drop the second copy
- Cooked USoundNodeWave: strip 48 trailing bytes (three extra empty FByteBulkData headers)
- Optional TextureFileCacheName rewrite, e.g. BaseTextures -> BaseTextures_Vortex
- Inline FUntypedBulkData offsets are patched after the v841 writer relocates serial data
- GuidCache is rewritten as uncompressed 841
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from dlc_port.assets import (  # noqa: E402
    PatchableExport,
    _transcode_skeletal_mesh,
    _transcode_static_mesh,
)
from dlc_port.upk_v841 import (  # noqa: E402
    COMPRESS_LZO,
    PKG_FLAGS_GUIDCACHE,
    ExportEntry,
    ImportEntry,
    NameEntry,
    ParsedUpk,
    V841_COOKER_VERSION,
    V841_ENGINE_VERSION,
    V841_FILE_VERSION,
    V841_LICENSEE_VERSION,
    parse_tagged_stream,
    read_upk,
    serialize_tagged_stream,
    write_upk_v841,
)

TEXTURE_CLASSES = {
    "Texture2D",
    "LightMapTexture2D",
    "ShadowMapTexture2D",
    "TerrainWeightMapTexture",
}
MATERIAL_CLASSES = {"Material", "DecalMaterial"}
TEX_TAIL_864 = 28
SOUND_WAVE_EXTRA_864 = 48  # three extra empty FByteBulkData headers
PKG_CONTAINS_INLINE_SHADERS = 0x20000000
MIC_CLIP_FLOAT = 0.0


def _patch_summary_flags(upk_bytes: bytes, flags: int) -> bytes:
    """write_upk_v841 strips PKG_ContainsInlineShaders; restore the requested flags."""
    buf = bytearray(upk_bytes)
    folder_len = struct.unpack_from("<i", buf, 12)[0]
    folder_bytes = 4 + (folder_len if folder_len >= 0 else (-folder_len * 2))
    flags_off = 12 + folder_bytes
    struct.pack_into("<I", buf, flags_off, flags)
    return bytes(buf)


def _find_inline_bulk_rels(data: bytes, serial_offset: int) -> list[int]:
    rels: list[int] = []
    end = max(0, len(data) - 16)
    for rel in range(0, end):
        flags, _elem, disk_sz, file_off = struct.unpack_from("<IIII", data, rel)
        if flags & 0x21:
            continue
        if disk_sz <= 0 or disk_sz > len(data):
            continue
        if file_off == serial_offset + rel + 16 and rel + 16 + disk_sz <= len(data):
            rels.append(rel)
    rels.sort()
    kept: list[int] = []
    next_ok = 0
    for rel in rels:
        if rel < next_ok:
            continue
        _flags, _elem, disk_sz, _off = struct.unpack_from("<IIII", data, rel)
        kept.append(rel)
        next_ok = rel + 16 + disk_sz
    return kept


def _strip_texture_tail(exp: ExportEntry, pkg: ParsedUpk) -> PatchableExport:
    if pkg.file_version >= 864:
        if len(exp.data) < TEX_TAIL_864:
            raise ValueError(f"Texture {pkg.name_str(exp.object_name)} serial too short ({len(exp.data)})")
        full = exp.data[:-TEX_TAIL_864]
    else:
        full = exp.data
    rels = _find_inline_bulk_rels(exp.data, exp.serial_offset)
    rels = [r for r in rels if r + 16 <= len(full)]
    return PatchableExport(full, rels)


def convert_material_tail_864(tail: bytes) -> bytes:
    if len(tail) < 24:
        raise ValueError(f"material tail too short ({len(tail)})")
    flag, unk, qcnt = struct.unpack_from("<III", tail, 0)
    if flag != 1 or unk != 0 or qcnt > 4096:
        raise ValueError(f"unexpected material header flag={flag} unk={unk} qcnt={qcnt}")
    pos = 12 + qcnt * 8
    if pos + 12 > len(tail):
        raise ValueError(f"material quality table overruns tail pos={pos} len={len(tail)}")
    return struct.pack("<II", 0, 0) + tail[pos:-12]


def _mic_clip_ok(clip: bytes) -> bool:
    if len(clip) != 16:
        return False
    a, b, c, d = struct.unpack_from("<IIII", clip, 0)
    # 864 cooked maps store OpacityMaskClipValue as a 16-byte block:
    #   f37f0000 + DWORD + 8 zero bytes, or 01000000 + 12 zero bytes,
    #   or the older 1,0,0,0 / 32756,n,0,0 forms seen on Startup.
    if clip[:4] in (b"\xf3\x7f\x00\x00", b"\xf4\x7f\x00\x00"):
        return True
    if clip == b"\x01\x00\x00\x00" + b"\x00" * 12:
        return True
    if c or d or a not in (1, 32756):
        return False
    if a == 1:
        return b == 0
    return b <= 8


def _mic_guid_ok(guid: bytes) -> bool:
    return len(guid) == 16 and guid != b"\x00" * 16 and guid[:4] != b"\x00" * 4


def _find_mic_clip(body: bytes, start: int = 0) -> int | None:
    for p in range(start, max(0, len(body) - 32), 4):
        if not _mic_clip_ok(body[p : p + 16]):
            continue
        if _mic_guid_ok(body[p + 16 : p + 32]):
            return p
    return None


def _mic_resource_end(body: bytes, guid_at: int) -> int | None:
    if guid_at + 20 > len(body):
        return None
    count = struct.unpack_from("<i", body, guid_at + 16)[0]
    if not (0 <= count <= 64):
        return None
    end = guid_at + 20 + count * 32 + 12
    if end > len(body):
        return None
    if body[end - 12 : end] != b"\x00" * 12:
        return None
    return end


def convert_mic_tail_864(tail: bytes, clip_float: float = MIC_CLIP_FLOAT) -> bytes:
    if not tail:
        return tail
    if len(tail) < 20:
        raise ValueError(f"MIC tail too short ({len(tail)})")
    lead = struct.unpack_from("<I", tail, 0)[0]
    if lead == 1:
        # No static permutation: strip the extra leading DWORD, then replace the
        # 16-byte 864 clip block with the v841 float.
        body = tail[4:]
        clip_at = _find_mic_clip(body, 0)
        if clip_at is None:
            raise ValueError("could not find MIC clip block")
        return body[:clip_at] + struct.pack("<f", clip_float) + body[clip_at + 16 :]
    if lead != 3:
        raise ValueError(f"unexpected MIC lead {tail[:4].hex()} len={len(tail)}")
    body = tail[4:]
    ntex = struct.unpack_from("<i", body, 32)[0]
    if ntex < 0 or ntex > 256:
        raise ValueError(f"bad MIC texture count {ntex}")
    start = 36 + ntex * 8
    found = None
    for p in range(start + 16, len(body) - 32, 4):
        if not _mic_clip_ok(body[p - 16 : p]):
            continue
        guid = body[p : p + 16]
        if not _mic_guid_ok(guid):
            continue
        end = _mic_resource_end(body, p)
        if end is None:
            continue
        found = (p, end)
        break
    if found is None:
        raise ValueError("could not find MIC parent GUID / shader map")
    guid_at, end = found
    clip_at = guid_at - 16
    return body[:clip_at] + struct.pack("<f", clip_float) + body[guid_at:end]


def _convert_material(exp: ExportEntry, pkg: ParsedUpk) -> PatchableExport:
    _props, tend = parse_tagged_stream(exp.data, 4, len(exp.data), pkg)
    new_tail = convert_material_tail_864(exp.data[tend:])
    return PatchableExport(exp.data[:tend] + new_tail, [])


def _convert_mic(exp: ExportEntry, pkg: ParsedUpk) -> PatchableExport:
    _props, tend = parse_tagged_stream(exp.data, 4, len(exp.data), pkg)
    tail = exp.data[tend:]
    if not tail:
        rels = _find_inline_bulk_rels(exp.data, exp.serial_offset)
        return PatchableExport(exp.data, rels)
    new_tail = convert_mic_tail_864(tail)
    return PatchableExport(exp.data[:tend] + new_tail, [])


def _convert_sound_wave(exp: ExportEntry, pkg: ParsedUpk) -> PatchableExport:
    if pkg.file_version >= 864:
        if len(exp.data) < SOUND_WAVE_EXTRA_864:
            raise ValueError(f"SoundNodeWave serial too short ({len(exp.data)})")
        full = exp.data[:-SOUND_WAVE_EXTRA_864]
    else:
        full = exp.data
    rels = _find_inline_bulk_rels(exp.data, exp.serial_offset)
    rels = [r for r in rels if r + 16 <= len(full)]
    return PatchableExport(full, rels)


def _texture_cache_name(pkg: ParsedUpk, raw_value: bytes) -> str:
    if len(raw_value) != 8:
        return ""
    ni, nn = struct.unpack_from("<ii", raw_value, 0)
    return pkg.name_str(ni, nn)


def retarget_texture_caches(pkg: ParsedUpk, new_name: str, old_names: set[str] | None = None) -> int:
    """Point external texture mips at a DLC TFC name such as BaseTextures_Vortex.

    Editor cooks write TextureFileCacheName=BaseTextures. Stock v1.40 already has
    CookedPCConsole\\BaseTextures.tfc, so a player client would stream the wrong cache
    unless the converted map uses a unique DLC cache name.
    """
    if not new_name:
        return 0
    old_names = old_names or {"BaseTextures"}
    new_idx = pkg.find_or_add_name(new_name)
    changed = 0
    for exp in pkg.exports:
        if pkg.obj_class_name(exp) not in TEXTURE_CLASSES:
            continue
        try:
            props, tend = parse_tagged_stream(exp.data, 4, len(exp.data), pkg)
        except Exception:
            continue
        dirty = False
        for prop in props:
            if prop.name != "TextureFileCacheName":
                continue
            current = _texture_cache_name(pkg, prop.raw_value)
            if current in old_names and current != new_name:
                prop.raw_value = struct.pack("<ii", new_idx, 0)
                dirty = True
        if not dirty:
            continue
        tagged = serialize_tagged_stream(props, pkg)
        exp.data = exp.data[:4] + tagged + exp.data[tend:]
        changed += 1
    return changed


def use_stock_material_ids(pkg: ParsedUpk) -> dict:
    """Give converted materials the v1.40 ID where only the ID changed.

    v1.40 has no shaders for the editor's newer IDs and draws the default checker.
    Material instances without a static permutation use the parent's shaders, and
    ones with a permutation name the parent ID in their tail.
    """
    from stock_material_ids import load, material_key, stock_id

    data = load()
    cached = set(data["cached"])
    swaps: dict[bytes, bytes] = {}
    changed, unmatched = [], []
    for exp in pkg.exports:
        if pkg.obj_class_name(exp) not in MATERIAL_CLASSES or not exp.data:
            continue
        name = pkg.name_str(exp.object_name, exp.object_name_num)
        _p, tend = parse_tagged_stream(exp.data, 4, len(exp.data), pkg)
        key = material_key(pkg, exp.data[tend:])
        if key and key[0] in cached:
            continue
        new = stock_id(data, name, key) if key else None
        if new is None:
            unmatched.append(name)
            continue
        swaps[bytes.fromhex(key[0])] = bytes.fromhex(new)
        changed.append(name)
    for exp in pkg.exports:
        if pkg.obj_class_name(exp) not in MATERIAL_CLASSES | {"MaterialInstanceConstant"}:
            continue
        for old_id, new_id in swaps.items():
            if old_id in exp.data:
                exp.data = exp.data.replace(old_id, new_id)
    return {"changed": changed, "no_v140_shaders": unmatched}


def convert_package(
    src: Path,
    dst: Path,
    keep_inline_shader_flag: bool = True,
    tfc_name: str = "",
) -> dict:
    raw = src.read_bytes()
    pkg = read_upk(raw)
    if pkg.file_version != 864:
        raise ValueError(f"{src.name} is version {pkg.file_version}, expected 864")

    patchables: list[PatchableExport] = []
    notes: list[str] = []
    converted_counts = {"texture": 0, "mesh": 0, "material": 0, "mic": 0, "sound": 0}
    for exp in pkg.exports:
        cls = pkg.obj_class_name(exp)
        name = pkg.name_str(exp.object_name, exp.object_name_num)
        try:
            if cls in TEXTURE_CLASSES:
                pe = _strip_texture_tail(exp, pkg)
                converted_counts["texture"] += 1
            elif cls == "StaticMesh":
                pe = _transcode_static_mesh(exp, pkg, None)
                converted_counts["mesh"] += 1
            elif cls == "SkeletalMesh":
                pe = _transcode_skeletal_mesh(exp, pkg, None)
                converted_counts["mesh"] += 1
            elif cls in MATERIAL_CLASSES:
                pe = _convert_material(exp, pkg)
                converted_counts["material"] += 1
            elif cls == "MaterialInstanceConstant":
                pe = _convert_mic(exp, pkg)
                converted_counts["mic"] += 1
            elif cls == "SoundNodeWave":
                pe = _convert_sound_wave(exp, pkg)
                converted_counts["sound"] = converted_counts.get("sound", 0) + 1
            else:
                rels = _find_inline_bulk_rels(exp.data, exp.serial_offset)
                pe = PatchableExport(exp.data, rels)
        except Exception as exc:
            notes.append(f"{cls} {name}: {type(exc).__name__}: {exc}")
            rels = _find_inline_bulk_rels(exp.data, exp.serial_offset)
            pe = PatchableExport(exp.data, rels)
        exp.data = pe.base_data
        patchables.append(pe)

    stock_ids = use_stock_material_ids(pkg)
    if stock_ids["changed"]:
        for idx, exp in enumerate(pkg.exports):
            patchables[idx] = PatchableExport(exp.data, patchables[idx].inline_bulk_offset_rels)

    tfc_retargeted = retarget_texture_caches(pkg, tfc_name) if tfc_name else 0
    if tfc_retargeted:
        for idx, exp in enumerate(pkg.exports):
            patchables[idx] = PatchableExport(exp.data, patchables[idx].inline_bulk_offset_rels)

    orig_flags = pkg.package_flags
    pkg.texture_allocs = list(pkg.texture_allocs)

    def _transform(idx: int, _e: ExportEntry, new_off: int) -> bytes:
        return patchables[idx].render_at(new_off)

    compress = bool(pkg.compression_flags & COMPRESS_LZO) or bool(orig_flags & 0x02000000)
    out = write_upk_v841(pkg, compress=compress, export_transform=_transform)
    flags = orig_flags
    if compress:
        flags |= 0x02000000
    if not keep_inline_shader_flag:
        flags &= ~PKG_CONTAINS_INLINE_SHADERS
    out = _patch_summary_flags(out, flags)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out)

    check = read_upk(out)
    return {
        "src": str(src),
        "dst": str(dst),
        "src_ver": [864, pkg.licensee_version, pkg.engine_version, pkg.cooker_version],
        "dst_ver": [check.file_version, check.licensee_version, check.engine_version, check.cooker_version],
        "dst_flags": hex(check.package_flags),
        "dst_comp": check.compression_flags,
        "exports": len(check.exports),
        "bytes": len(out),
        "converted": converted_counts,
        "tfc_name": tfc_name,
        "tfc_retargeted": tfc_retargeted,
        "stock_material_ids": stock_ids,
        "notes": notes,
        "parsed": True,
    }


def retarget_converted_package(src: Path, dst: Path, tfc_name: str) -> dict:
    raw = src.read_bytes()
    pkg = read_upk(raw)
    if pkg.file_version != 841:
        raise ValueError(f"{src.name} is version {pkg.file_version}, expected 841")
    changed = retarget_texture_caches(pkg, tfc_name)
    patchables = []
    for exp in pkg.exports:
        rels = _find_inline_bulk_rels(exp.data, exp.serial_offset)
        patchables.append(PatchableExport(exp.data, rels))
    orig_flags = pkg.package_flags

    def _transform(idx: int, _e: ExportEntry, new_off: int) -> bytes:
        return patchables[idx].render_at(new_off)

    compress = bool(pkg.compression_flags & COMPRESS_LZO) or bool(orig_flags & 0x02000000)
    out = write_upk_v841(pkg, compress=compress, export_transform=_transform)
    flags = orig_flags
    if compress:
        flags |= 0x02000000
    out = _patch_summary_flags(out, flags)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out)
    check = read_upk(out)
    return {
        "src": str(src),
        "dst": str(dst),
        "dst_ver": [check.file_version, check.licensee_version, check.engine_version, check.cooker_version],
        "dst_flags": hex(check.package_flags),
        "guid": check.guid.hex(),
        "bytes": len(out),
        "tfc_name": tfc_name,
        "tfc_retargeted": changed,
        "parsed": True,
    }


def parse_guid_cache(pkg: ParsedUpk) -> dict[str, bytes]:
    data = pkg.exports[0].data
    pos = 12
    count = struct.unpack_from("<i", data, pos)[0]
    pos = 16
    out: dict[str, bytes] = {}
    for _ in range(count):
        ni, nn = struct.unpack_from("<ii", data, pos)
        pos += 8
        guid = data[pos : pos + 16]
        pos += 16
        out[pkg.name_str(ni, nn)] = guid
    if pos != len(data):
        raise ValueError(f"GuidCache parse leftover {len(data) - pos} bytes")
    return out


def write_stock_guid_cache_v841(package_guids: dict[str, bytes], cache_guid: bytes) -> bytes:
    names_list = ["Class", "Core", "Engine", "GuidCache", "None", "Package"]
    for pname in sorted(package_guids):
        if pname not in names_list:
            names_list.append(pname)
    names = [NameEntry(n) for n in names_list]
    ni = {n: i for i, n in enumerate(names_list)}
    imports = [
        ImportEntry(ni["Core"], 0, ni["Class"], 0, -2, ni["GuidCache"], 0),
        ImportEntry(ni["Core"], 0, ni["Package"], 0, 0, ni["Engine"], 0),
    ]
    items = sorted(package_guids.items())
    body = bytearray(struct.pack("<iii", -1, ni["None"], 0))
    body += struct.pack("<i", len(items))
    for pname, pguid in items:
        body += struct.pack("<ii", ni[pname], 0)
        body += pguid[:16]
    exp = ExportEntry(
        class_idx=-1,
        super_idx=0,
        outer_idx=0,
        object_name=ni["GuidCache"],
        object_name_num=0,
        archetype_idx=0,
        object_flags=0x0007000000000000,
        data=bytes(body),
    )
    pkg = ParsedUpk(
        file_version=V841_FILE_VERSION,
        licensee_version=V841_LICENSEE_VERSION,
        folder_name="None",
        package_flags=PKG_FLAGS_GUIDCACHE,
        guid=cache_guid,
        generations=[(1, len(names), 0)],
        engine_version=V841_ENGINE_VERSION,
        cooker_version=V841_COOKER_VERSION,
        compression_flags=0,
        package_source=0x85A70CCF,
        texture_allocs=[],
        names=names,
        imports=imports,
        exports=[exp],
        depends=[[]],
    )
    return write_upk_v841(pkg, compress=False)


def convert_guid_cache(src: Path, dst: Path) -> dict:
    pkg = read_upk(src.read_bytes())
    mapping = parse_guid_cache(pkg)
    out = write_stock_guid_cache_v841(mapping, pkg.guid if any(pkg.guid) else b"\x00" * 16)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(out)
    check = read_upk(out)
    parsed = parse_guid_cache(check)
    return {
        "src": str(src),
        "dst": str(dst),
        "entries": len(parsed),
        "dst_ver": [check.file_version, check.licensee_version, check.engine_version, check.cooker_version],
        "bytes": len(out),
        "parsed": True,
        "guids": {k: v.hex() for k, v in parsed.items()},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cooked-pc", default="")
    ap.add_argument("--startup-upk", default="")
    ap.add_argument("--map", action="append", default=[], help="Cooked 864 map .fmap to convert")
    ap.add_argument("--guid-cache", default="")
    ap.add_argument("--tfc-name", default="", help="Rewrite TextureFileCacheName to this DLC cache, e.g. BaseTextures_Vortex")
    ap.add_argument("--retarget-upk", action="append", default=[], help="Already converted 841 package to retarget")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    results = []
    cooked = Path(args.cooked_pc) if args.cooked_pc else None
    if cooked:
        fox = cooked / "Maps" / "FoxEntry.fmap"
        if fox.is_file():
            results.append(convert_package(fox, out / "FoxEntry.upk", tfc_name=args.tfc_name))
        loc = cooked / "Maps" / "FoxEntry_LOC_INT.upk"
        if loc.is_file():
            results.append(convert_package(loc, out / "FoxEntry_LOC_INT.upk", tfc_name=args.tfc_name))
        if (cooked / "GuidCache.upk").is_file() and not args.guid_cache:
            results.append(convert_guid_cache(cooked / "GuidCache.upk", out / "GuidCache.upk"))
        tfc = cooked / "BaseTextures.tfc"
        if tfc.is_file() and tfc.stat().st_size:
            dest_name = f"{args.tfc_name}.tfc" if args.tfc_name else "BaseTextures.tfc"
            (out / dest_name).write_bytes(tfc.read_bytes())
            results.append({"copied": str(tfc), "as": dest_name, "bytes": tfc.stat().st_size})

    for raw_map in args.map:
        src = Path(raw_map)
        dst_name = src.stem + ".upk" if src.suffix.lower() == ".fmap" else src.name
        results.append(convert_package(src, out / dst_name, tfc_name=args.tfc_name))

    for raw_upk in args.retarget_upk:
        src = Path(raw_upk)
        results.append(retarget_converted_package(src, out / src.name, args.tfc_name or "BaseTextures_Vortex"))

    if args.guid_cache:
        results.append(convert_guid_cache(Path(args.guid_cache), out / "GuidCache.upk"))

    if args.startup_upk:
        startup = Path(args.startup_upk)
        results.append(convert_package(startup, out / "Startup.upk", tfc_name=args.tfc_name))
        stfc = startup.parent / "StartupTextures.tfc"
        if stfc.is_file() and stfc.stat().st_size:
            (out / "StartupTextures.tfc").write_bytes(stfc.read_bytes())
            results.append({"copied": str(stfc), "bytes": stfc.stat().st_size})

    report = out / "convert-report.json"
    report.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    failed = [r for r in results if r.get("notes")]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
