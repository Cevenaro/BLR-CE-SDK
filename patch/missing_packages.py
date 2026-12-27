"""Rebuild the three editor packages whose absence causes Load Errors.

HeloDeck_Optimization_2, Shelter_Optimization, and HeavyMetal_Opt are missing
from the Community Editor tree. Industrial.upk and Water.upk still import four
objects from those packages. install.py calls build(), which makes replacements
from files already in the editor copy.
"""
from __future__ import annotations

import struct
import uuid
from pathlib import Path

from dlc_port.upk_v841 import (
    ExportEntry,
    ImportEntry,
    NameEntry,
    ParsedUpk,
    TextureAllocType,
    read_upk,
)
from paths import EDITOR_ROOT

CONTENT = EDITOR_ROOT / "FoxGame" / "Content" / "Packages"
ENV = CONTENT / "Environment"
MT_PARENTS = CONTENT / "Materials" / "MT_Parents.upk"
INDUSTRIAL = ENV / "Industrial.upk"
WATER = ENV / "Water.upk"

NAME_FLAGS = 0x0007001000000000
PKG_FLAGS = 0x20000001
TEXTURE_FLAGS = 0x000F000400000000
PACKAGE_FLAGS_OBJ = 0x0007000400000000


def pack_fstring(s: str) -> bytes:
    enc = s.encode("ascii") + b"\x00"
    return struct.pack("<i", len(enc)) + enc


def write_upk_864(pkg: ParsedUpk) -> bytes:
    names_buf = bytearray()
    for n in pkg.names:
        names_buf += pack_fstring(n.name)
        names_buf += struct.pack("<Q", n.flags)

    imports_buf = bytearray()
    for imp in pkg.imports:
        imports_buf += struct.pack(
            "<7i",
            imp.class_package,
            imp.class_package_num,
            imp.class_name,
            imp.class_name_num,
            imp.outer,
            imp.object_name,
            imp.object_name_num,
        )

    depends_list = pkg.depends if len(pkg.depends) == len(pkg.exports) else [[] for _ in pkg.exports]
    depends_buf = bytearray()
    for dep in depends_list:
        depends_buf += struct.pack("<i", len(dep))
        if dep:
            depends_buf += struct.pack(f"<{len(dep)}i", *dep)

    def pack_exports(exps: list[ExportEntry]) -> bytes:
        eb = bytearray()
        for e in exps:
            eb += struct.pack(
                "<6iQiiII",
                e.class_idx,
                e.super_idx,
                e.outer_idx,
                e.object_name,
                e.object_name_num,
                e.archetype_idx,
                e.object_flags,
                e.serial_size,
                e.serial_offset,
                e.export_flags,
                len(e.net_objects),
            )
            if e.net_objects:
                eb += struct.pack(f"<{len(e.net_objects)}i", *e.net_objects)
            eb += (e.package_guid or b"\x00" * 16)[:16]
            eb += struct.pack("<I", e.package_flags)
        return bytes(eb)

    folder_bytes = pack_fstring(pkg.folder_name or "None")
    tex_alloc_bytes = struct.pack("<I", 0)
    summary_len = (
        4 + 2 + 2 + 4 + len(folder_bytes) + 4 + 8 + 8 + 8 + 4 + 12 + 4 + 16 + 4 + 12 + 4 + 4 + 4 + 4 + 4 + 4
        + len(tex_alloc_bytes)
    )
    name_off = summary_len
    imp_off = name_off + len(names_buf)
    exp_off = imp_off + len(imports_buf)
    # First pack with placeholder offsets so table size is known.
    for e in pkg.exports:
        e.serial_size = len(e.data)
        e.serial_offset = 0
    exp_table = pack_exports(pkg.exports)
    dep_off = exp_off + len(exp_table)
    header_size = dep_off + len(depends_buf)

    serial = bytearray()
    cursor = header_size
    for e in pkg.exports:
        e.serial_offset = cursor
        e.serial_size = len(e.data)
        serial += e.data
        cursor += len(e.data)
    exp_table = pack_exports(pkg.exports)

    summary = bytearray()
    summary += struct.pack("<IHH", 0x9E2A83C1, 864, 2)
    summary += struct.pack("<I", header_size)
    summary += folder_bytes
    summary += struct.pack("<I", pkg.package_flags or PKG_FLAGS)
    summary += struct.pack("<II", len(pkg.names), name_off)
    summary += struct.pack("<II", len(pkg.exports), exp_off)
    summary += struct.pack("<II", len(pkg.imports), imp_off)
    summary += struct.pack("<I", dep_off)
    summary += struct.pack("<III", header_size, 0, 0)
    summary += struct.pack("<I", 0)
    summary += pkg.guid[:16]
    summary += struct.pack("<I", 1)
    summary += struct.pack("<III", len(pkg.exports), len(pkg.names), len(pkg.exports))
    summary += struct.pack("<II", 10499, 0)
    summary += struct.pack("<II", 0, 0)
    summary += struct.pack("<I", pkg.package_source or 1)
    summary += struct.pack("<I", 0)
    summary += tex_alloc_bytes
    if len(summary) != summary_len:
        raise RuntimeError(f"summary size {len(summary)} != {summary_len}")
    return bytes(summary + names_buf + imports_buf + exp_table + depends_buf + serial)


def find_export(pkg: ParsedUpk, cls: str, name: str) -> ExportEntry:
    for exp in pkg.exports:
        if pkg.obj_class_name(exp) == cls and pkg.name_str(exp.object_name, exp.object_name_num) == name:
            return exp
    raise KeyError(f"{cls} {name}")


def find_import(pkg: ParsedUpk, cls: str, name: str) -> int:
    for i, imp in enumerate(pkg.imports):
        if pkg.name_str(imp.class_name, imp.class_name_num) == cls and pkg.name_str(imp.object_name, imp.object_name_num) == name:
            return i
    raise KeyError(f"import {cls} {name}")


def add_name(names: list[NameEntry], text: str) -> int:
    for i, n in enumerate(names):
        if n.name == text:
            return i
    names.append(NameEntry(text, NAME_FLAGS))
    return len(names) - 1


def patch_bulk_offsets(data: bytes, old_serial: int, new_serial: int) -> bytes:
    buf = bytearray(data)
    for rel in range(0, max(0, len(buf) - 16)):
        flags, count, size, offset = struct.unpack_from("<IIII", buf, rel)
        if size > 0 and offset == old_serial + rel + 16 and count == size:
            struct.pack_into("<I", buf, rel + 12, new_serial + rel + 16)
    return bytes(buf)


def remap_object_index(idx: int, export_map: dict[int, int], import_map: dict[int, int]) -> int:
    if idx == 0:
        return 0
    if idx > 0:
        old = idx - 1
        if old not in export_map:
            raise KeyError(f"unmapped export ref {idx}")
        return export_map[old] + 1
    old = -idx - 1
    if old not in import_map:
        raise KeyError(f"unmapped import ref {idx}")
    return -(import_map[old] + 1)


def rewrite_props(
    data: bytes,
    src: ParsedUpk,
    export_map: dict[int, int],
    import_map: dict[int, int],
    start: int,
) -> bytes:
    buf = bytearray(data)
    p = start
    names = src.names

    def i32(off: int) -> int:
        return struct.unpack_from("<i", buf, off)[0]

    while p + 8 <= len(buf):
        ni = i32(p)
        pname = names[ni].name
        p += 8
        if pname == "None":
            return bytes(buf)
        ti = i32(p)
        ptype = names[ti].name
        size = i32(p + 8)
        p += 16
        if ptype == "BoolProperty":
            p += 1
            continue
        extra = ""
        if ptype in ("StructProperty", "ByteProperty"):
            extra = names[i32(p)].name
            p += 8
        payload = p
        if ptype == "ObjectProperty" and size == 4:
            old = i32(payload)
            struct.pack_into("<i", buf, payload, remap_object_index(old, export_map, import_map))
        elif ptype == "ArrayProperty" and size >= 4:
            count = i32(payload)
            if count > 0 and size == 4 + 4 * count:
                vals = [i32(payload + 4 + 4 * i) for i in range(count)]
                if all(v == 0 or v > 0 and (v - 1) in export_map or v < 0 and (-v - 1) in import_map for v in vals):
                    for i, v in enumerate(vals):
                        struct.pack_into("<i", buf, payload + 4 + 4 * i, remap_object_index(v, export_map, import_map))
        elif ptype == "StructProperty" and extra not in {"Guid", "Vector", "Rotator", "LinearColor", "Color", "Vector2D"}:
            nested = rewrite_props(bytes(buf[payload : payload + size]), src, export_map, import_map, 0)
            buf[payload : payload + size] = nested
        p += size
    raise RuntimeError("property stream missing None terminator")


def collect_imports(src: ParsedUpk, seeds: list[int]) -> list[int]:
    needed: set[int] = set()

    def add_imp(idx: int) -> None:
        if idx in needed:
            return
        needed.add(idx)
        outer = src.imports[idx].outer
        if outer < 0:
            add_imp(-outer - 1)

    for idx in seeds:
        add_imp(idx)
    return sorted(needed)


def build_package(
    src: ParsedUpk,
    export_specs: list[tuple[str, str, str | None, int | None]],
    extra_import_seeds: list[int],
    extra_names: list[str],
) -> ParsedUpk:
    """export_specs: (class, source_name or '', new_name, outer_export_index or None)."""
    names = [NameEntry(n.name, n.flags) for n in src.names]
    for text in extra_names:
        add_name(names, text)

    source_exports: list[ExportEntry | None] = []
    for cls, source_name, _new_name, _outer in export_specs:
        if source_name:
            source_exports.append(find_export(src, cls, source_name))
        else:
            source_exports.append(None)

    import_seeds = list(extra_import_seeds)
    for exp in source_exports:
        if exp is None:
            continue
        if exp.class_idx < 0:
            import_seeds.append(-exp.class_idx - 1)
        if exp.super_idx < 0:
            import_seeds.append(-exp.super_idx - 1)
        if exp.archetype_idx < 0:
            import_seeds.append(-exp.archetype_idx - 1)
    # Class imports for generated Package exports.
    import_seeds.append(find_import(src, "Class", "Package"))
    import_seeds.append(find_import(src, "Class", "Texture2D") if any(s[0] == "Texture2D" for s in export_specs) else find_import(src, "Class", "Package"))
    if any(s[0] == "TextureCube" for s in export_specs):
        import_seeds.append(find_import(src, "Class", "TextureCube"))

    old_imports = collect_imports(src, import_seeds)
    import_map = {old: new for new, old in enumerate(old_imports)}
    imports: list[ImportEntry] = []
    for old in old_imports:
        imp = src.imports[old]
        outer = imp.outer
        if outer < 0:
            outer = -(import_map[-outer - 1] + 1)
        imports.append(
            ImportEntry(
                imp.class_package,
                imp.class_package_num,
                imp.class_name,
                imp.class_name_num,
                outer,
                imp.object_name,
                imp.object_name_num,
            )
        )

    export_map: dict[int, int] = {}
    for new_i, exp in enumerate(source_exports):
        if exp is not None:
            export_map[src.exports.index(exp)] = new_i

    exports: list[ExportEntry] = []
    depends: list[list[int]] = []
    for new_i, ((cls, source_name, new_name, outer_new), src_exp) in enumerate(zip(export_specs, source_exports)):
        class_imp = find_import(src, "Class", cls)
        class_idx = -(import_map[class_imp] + 1)
        outer_idx = 0 if outer_new is None else outer_new + 1
        if src_exp is None:
            none_idx = add_name(names, "None")
            data = struct.pack("<iii", new_i, none_idx, 0)
            flags = PACKAGE_FLAGS_OBJ
            old_serial = 0
        else:
            data = src_exp.data
            flags = src_exp.object_flags
            old_serial = src_exp.serial_offset
            data = rewrite_props(data, src, export_map, import_map, 4)
            data = struct.pack("<i", new_i) + data[4:]
        exports.append(
            ExportEntry(
                class_idx=class_idx,
                super_idx=0,
                outer_idx=outer_idx,
                object_name=add_name(names, new_name),
                object_name_num=0,
                archetype_idx=0,
                object_flags=flags,
                serial_size=len(data),
                serial_offset=old_serial,
                export_flags=0,
                net_objects=[],
                package_guid=b"\x00" * 16,
                package_flags=0,
                data=data,
            )
        )
        depends.append([class_idx])

    return ParsedUpk(
        file_version=864,
        licensee_version=2,
        folder_name="None",
        package_flags=PKG_FLAGS,
        guid=uuid.uuid4().bytes,
        generations=[(len(exports), len(names), len(exports))],
        engine_version=10499,
        cooker_version=0,
        compression_flags=0,
        package_source=uuid.uuid4().int & 0xFFFFFFFF,
        texture_allocs=[],
        names=names,
        imports=imports,
        exports=exports,
        depends=depends,
    )


def finalize_package(pkg: ParsedUpk, source_serials: list[int | None]) -> bytes:
    raw = write_upk_864(pkg)
    written = read_upk(raw)
    for i, exp in enumerate(written.exports):
        old_serial = source_serials[i]
        if old_serial is None:
            continue
        written.exports[i].data = patch_bulk_offsets(exp.data, old_serial, exp.serial_offset)
    return write_upk_864(written)


def write_heavymetal() -> Path:
    src = read_upk(INDUSTRIAL.read_bytes())
    src_exp = find_export(src, "Texture2D", "TX_Factory_Supports_AO")
    pkg = build_package(
        src,
        export_specs=[("Texture2D", "TX_Factory_Supports_AO", "TX_Factory_Supports_AO", None)],
        extra_import_seeds=[],
        extra_names=["TX_Factory_Supports_AO"],
    )
    out = ENV / "HeavyMetal_Opt.upk"
    out.write_bytes(finalize_package(pkg, [src_exp.serial_offset]))
    return out


def write_shelter() -> Path:
    src = read_upk(WATER.read_bytes())
    cube_tex_imp = find_import(src, "Texture2D", "T_Cubemap_01_tex")
    serials = [
        None,
        find_export(src, "Texture2D", "TX_Piledriver_Cube_1").serial_offset,
        find_export(src, "TextureCube", "T_Cubemap_01").serial_offset,
    ]
    pkg = build_package(
        src,
        export_specs=[
            ("Package", "", "Materials", None),
            ("Texture2D", "TX_Piledriver_Cube_1", "T_Shelter_reflect_A", 0),
            ("TextureCube", "T_Cubemap_01", "T_Shelter_Cube_Tex_B", 0),
        ],
        extra_import_seeds=[cube_tex_imp],
        extra_names=["Materials", "T_Shelter_reflect_A", "T_Shelter_Cube_Tex_B"],
    )
    out = ENV / "Shelter_Optimization.upk"
    out.write_bytes(finalize_package(pkg, serials))
    return out


def write_helodeck() -> Path:
    raw = bytearray(MT_PARENTS.read_bytes())
    pkg = read_upk(bytes(raw))
    # Locate the unique name-table FString for MT_SpecDifA and rename it in place.
    # MT_SpecDifA and MT_SpecDifB are the same length, so no offsets change.
    needle = pack_fstring("MT_SpecDifA")
    repl = pack_fstring("MT_SpecDifB")
    # Name table starts after the summary; restrict the search to the name table.
    name_off = None
    # Re-read offsets from the header.
    from dlc_port.upk_v841 import BinReader

    r = BinReader(bytes(raw), 0)
    r.u32(); r.u16(); r.u16(); r.u32(); r.fstring(); r.u32()
    name_count, name_off = r.u32(), r.u32()
    exp_count, exp_off = r.u32(), r.u32()
    imp_count, imp_off = r.u32(), r.u32()
    table = bytes(raw[name_off:imp_off])
    hits = table.count(needle)
    if hits != 1:
        raise RuntimeError(f"expected one MT_SpecDifA name entry, found {hits}")
    at = raw.find(needle, name_off, imp_off)
    raw[at : at + len(needle)] = repl
    out = ENV / "HeloDeck_Optimization_2.upk"
    out.write_bytes(raw)
    check = read_upk(out.read_bytes())
    names = [n.name for n in check.names]
    if "MT_SpecDifB" not in names or "MT_SpecDifA" in names:
        raise RuntimeError("HeloDeck rename failed")
    found = False
    for exp in check.exports:
        if check.obj_class_name(exp) == "Material" and check.name_str(exp.object_name) == "MT_SpecDifB":
            outer = check.exports[exp.outer_idx - 1]
            if check.name_str(outer.object_name) != "Materials":
                raise RuntimeError("MT_SpecDifB is not under Materials")
            found = True
    if not found:
        raise RuntimeError("MT_SpecDifB export missing")
    return out


def verify(path: Path, expect: list[tuple[str, str]]) -> None:
    pkg = read_upk(path.read_bytes())
    if pkg.file_version != 864 or pkg.engine_version != 10499:
        raise RuntimeError(f"{path.name} version {pkg.file_version}/{pkg.engine_version}")
    have = {(pkg.obj_class_name(e), pkg.name_str(e.object_name, e.object_name_num)) for e in pkg.exports}
    for item in expect:
        if item not in have:
            raise RuntimeError(f"{path.name} missing {item}")


def build() -> list[str]:
    """Write the packages that are missing and return their names."""
    jobs = {
        "HeavyMetal_Opt": (write_heavymetal, [("Texture2D", "TX_Factory_Supports_AO")]),
        "Shelter_Optimization": (
            write_shelter,
            [("Texture2D", "T_Shelter_reflect_A"), ("TextureCube", "T_Shelter_Cube_Tex_B"), ("Package", "Materials")],
        ),
        "HeloDeck_Optimization_2": (write_helodeck, [("Material", "MT_SpecDifB")]),
    }
    made = []
    for name, (write, expect) in jobs.items():
        path = ENV / f"{name}.upk"
        if path.exists():
            continue
        try:
            write()
            verify(path, expect)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        made.append(name)
    return made
