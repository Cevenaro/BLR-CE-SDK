"""UE3 v841 (BLR v1.40) and v893 (BLR v3.02) UPK container reader, tagged-property codec, LZO chunk writer, and GuidCache builder."""
from __future__ import annotations

import gzip
import json
import struct
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import lzallright

UPK_TAG = 0x9E2A83C1
V841_FILE_VERSION = 841
V841_LICENSEE_VERSION = 2
V841_ENGINE_VERSION = 8788
V841_COOKER_VERSION = 135
COMPRESS_LZO = 0x02
LZO_BLOCK_SIZE = 0x20000  # 128 KB uncompressed per sub-block (UE3 standard)
CHUNK_TARGET_SIZE = 0x100000  # ~1 MB uncompressed per chunk

# Package flags: SeekFree | Cooked | StoreCompressed (without PKG_ContainsInlinedShaders 0x20000000)
PKG_FLAGS_SF_V841 = 0x02880009
PKG_FLAGS_GUIDCACHE = 0x0000000C

# Default name flags on UE3 v841 cooked names (RF_TagExp | RF_LoadForClient | RF_LoadForServer | RF_LoadForEdit)
DEFAULT_NAME_FLAGS = 0x0007001000000000


class BinReader:
    def __init__(self, data: bytes | bytearray | memoryview, pos: int = 0):
        self.d = data
        self.p = pos

    def i32(self) -> int:
        v = struct.unpack_from("<i", self.d, self.p)[0]
        self.p += 4
        return v

    def u32(self) -> int:
        v = struct.unpack_from("<I", self.d, self.p)[0]
        self.p += 4
        return v

    def u16(self) -> int:
        v = struct.unpack_from("<H", self.d, self.p)[0]
        self.p += 2
        return v

    def u64(self) -> int:
        v = struct.unpack_from("<Q", self.d, self.p)[0]
        self.p += 8
        return v

    def f32(self) -> float:
        v = struct.unpack_from("<f", self.d, self.p)[0]
        self.p += 4
        return v

    def bytes(self, n: int) -> bytes:
        b = bytes(self.d[self.p : self.p + n])
        self.p += n
        return b

    def fstring(self) -> str:
        n = self.i32()
        if n == 0:
            return ""
        if n < 0:
            byte_len = -n * 2
            s = bytes(self.d[self.p : self.p + byte_len]).decode("utf-16-le", "replace")
            self.p += byte_len
        else:
            s = bytes(self.d[self.p : self.p + n]).decode("latin-1")
            self.p += n
        return s.rstrip("\x00")


def pack_fstring(s: str, force_unicode: bool = False) -> bytes:
    if not s:
        return struct.pack("<i", 0)
    if not force_unicode:
        try:
            enc = s.encode("ascii") + b"\x00"
            return struct.pack("<i", len(enc)) + enc
        except UnicodeEncodeError:
            pass
    enc = (s + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(enc) // 2)) + enc


@dataclass
class NameEntry:
    name: str
    flags: int = DEFAULT_NAME_FLAGS


@dataclass
class ImportEntry:
    class_package: int
    class_package_num: int
    class_name: int
    class_name_num: int
    outer: int
    object_name: int
    object_name_num: int = 0


@dataclass
class ExportEntry:
    class_idx: int
    super_idx: int
    outer_idx: int
    object_name: int
    object_name_num: int
    archetype_idx: int
    object_flags: int
    serial_size: int = 0
    serial_offset: int = 0
    export_flags: int = 0
    net_objects: list[int] = field(default_factory=list)
    package_guid: bytes = b"\x00" * 16
    package_flags: int = 0
    data: bytes = b""


@dataclass
class TextureAllocType:
    size_x: int
    size_y: int
    num_mips: int
    tex_format: int
    tex_create_flags: int
    export_indices: list[int] = field(default_factory=list)


@dataclass
class ParsedUpk:
    file_version: int
    licensee_version: int
    folder_name: str
    package_flags: int
    guid: bytes
    generations: list[tuple[int, int, int]]
    engine_version: int
    cooker_version: int
    compression_flags: int
    package_source: int
    texture_allocs: list[TextureAllocType]
    names: list[NameEntry]
    imports: list[ImportEntry]
    exports: list[ExportEntry]
    depends: list[list[int]]

    def name_str(self, idx: int, num: int = 0) -> str:
        base = self.names[idx].name if 0 <= idx < len(self.names) else f"?name_{idx}"
        return f"{base}_{num - 1}" if num > 0 else base

    def find_or_add_name(self, text: str, flags: int = DEFAULT_NAME_FLAGS) -> int:
        for i, n in enumerate(self.names):
            if n.name == text:
                return i
        self.names.append(NameEntry(text, flags))
        return len(self.names) - 1

    def obj_class_name(self, exp: ExportEntry) -> str:
        if exp.class_idx == 0:
            return "Class"
        if exp.class_idx < 0:
            imp = self.imports[-exp.class_idx - 1]
            return self.name_str(imp.object_name, imp.object_name_num)
        return self.name_str(self.exports[exp.class_idx - 1].object_name, self.exports[exp.class_idx - 1].object_name_num)


def read_upk(raw: bytes) -> ParsedUpk:
    r = BinReader(raw, 0)
    tag = r.u32()
    if tag != UPK_TAG:
        raise ValueError(f"Not a UE3 package (tag={tag:#x})")
    ver = r.u16()
    lic = r.u16()
    _header_size = r.u32()
    folder = r.fstring()
    pkg_flags = r.u32()
    name_count, name_off = r.u32(), r.u32()
    exp_count, exp_off = r.u32(), r.u32()
    imp_count, imp_off = r.u32(), r.u32()
    dep_off = r.u32()
    if ver >= 623:
        _ie_guids = (r.u32(), r.u32(), r.u32())
    if ver >= 584:
        _thumb = r.u32()
    guid = r.bytes(16)
    gen_cnt = r.u32()
    gens = [(r.u32(), r.u32(), r.u32()) for _ in range(gen_cnt)]
    engine_ver, cooker_ver = r.u32(), r.u32()
    comp_flags = r.u32()
    chunk_cnt = r.u32()
    chunks = [(r.u32(), r.u32(), r.u32(), r.u32()) for _ in range(chunk_cnt)]
    pkg_source = r.u32()
    add_pkg_cnt = r.u32()
    for _ in range(add_pkg_cnt):
        r.fstring()
    tex_allocs: list[TextureAllocType] = []
    if ver >= 767:
        ta_cnt = r.u32()
        for _ in range(ta_cnt):
            sx, sy, nmips, tfmt, tflags, e_cnt = struct.unpack_from("<iiiiii", raw, r.p)
            r.p += 24
            e_idxs = list(struct.unpack_from(f"<{e_cnt}i", raw, r.p)) if e_cnt > 0 else []
            r.p += 4 * e_cnt
            tex_allocs.append(TextureAllocType(sx, sy, nmips, tfmt, tflags, e_idxs))

    # Decompress chunks if compressed
    if chunks:
        total_uncomp = max(u_off + u_sz for u_off, u_sz, _, _ in chunks)
        image = bytearray(total_uncomp)
        image[: r.p] = raw[: r.p]
        for u_off, _u_sz, c_off, _c_sz in chunks:
            cr = BinReader(raw, c_off)
            ctag = cr.u32()
            if ctag != UPK_TAG:
                raise ValueError(f"Bad LZO chunk tag {ctag:#x} at {c_off}")
            blk_sz, _comp_tot, uncomp_tot = cr.u32(), cr.u32(), cr.u32()
            n_blocks = (uncomp_tot + blk_sz - 1) // blk_sz
            blocks = [(cr.u32(), cr.u32()) for _ in range(n_blocks)]
            pos = cr.p
            opos = u_off
            for csize, usize in blocks:
                if comp_flags & 1:
                    dec = zlib.decompress(raw[pos : pos + csize])
                elif comp_flags & 2:
                    dec = lzallright.LZOCompressor.decompress(raw[pos : pos + csize], output_size_hint=usize)
                else:
                    raise NotImplementedError(f"Unsupported compression {comp_flags:#x}")
                image[opos : opos + len(dec)] = dec
                pos += csize
                opos += usize
        data = bytes(image)
    else:
        data = raw

    nr = BinReader(data, name_off)
    names = [NameEntry(nr.fstring(), nr.u64()) for _ in range(name_count)]

    ir = BinReader(data, imp_off)
    imports = [
        ImportEntry(ir.i32(), ir.i32(), ir.i32(), ir.i32(), ir.i32(), ir.i32(), ir.i32())
        for _ in range(imp_count)
    ]

    er = BinReader(data, exp_off)
    exports: list[ExportEntry] = []
    for _ in range(exp_count):
        cls_i = er.i32()
        sup_i = er.i32()
        out_i = er.i32()
        obj_n = er.i32()
        obj_num = er.i32()
        arch_i = er.i32()
        oflags = er.u64()
        ssize = er.i32()
        soff = er.i32()
        eflags = er.u32()
        net_cnt = er.u32()
        net_objs = [er.i32() for _ in range(net_cnt)]
        pguid = er.bytes(16)
        pflags = er.u32()
        edata = data[soff : soff + ssize] if ssize > 0 else b""
        exports.append(
            ExportEntry(
                cls_i, sup_i, out_i, obj_n, obj_num, arch_i, oflags, ssize, soff, eflags, net_objs, pguid, pflags, edata
            )
        )

    depends: list[list[int]] = []
    if dep_off > 0 and dep_off < len(data):
        dr = BinReader(data, dep_off)
        for _ in range(exp_count):
            cnt = dr.i32()
            depends.append([dr.i32() for _ in range(cnt)] if cnt > 0 else [])
    else:
        depends = [[] for _ in range(exp_count)]

    return ParsedUpk(
        file_version=ver,
        licensee_version=lic,
        folder_name=folder,
        package_flags=pkg_flags,
        guid=guid,
        generations=gens,
        engine_version=engine_ver,
        cooker_version=cooker_ver,
        compression_flags=comp_flags,
        package_source=pkg_source,
        texture_allocs=tex_allocs,
        names=names,
        imports=imports,
        exports=exports,
        depends=depends,
    )


def lzo_compress_block(uncomp: bytes) -> bytes:
    """Compress <=128KB block with LZO1X-1 so BLR.exe's LZO decompressor accepts it."""
    comp = lzallright.LZOCompressor().compress(uncomp)
    # Verify round-trip immediately so a corrupt block can never be written
    check = lzallright.LZOCompressor.decompress(comp, output_size_hint=len(uncomp))
    if check != uncomp:
        raise RuntimeError("LZO round-trip mismatch")
    return comp


def _build_chunk_blob(uncomp_slice: bytes) -> bytes:
    blocks_raw: list[tuple[bytes, int]] = []
    for pos in range(0, len(uncomp_slice), LZO_BLOCK_SIZE):
        piece = uncomp_slice[pos : pos + LZO_BLOCK_SIZE]
        c = lzo_compress_block(piece)
        blocks_raw.append((c, len(piece)))
    comp_total = sum(len(c) for c, _ in blocks_raw)
    head = bytearray(struct.pack("<IIII", UPK_TAG, LZO_BLOCK_SIZE, comp_total, len(uncomp_slice)))
    for c, ulen in blocks_raw:
        head += struct.pack("<II", len(c), ulen)
    for c, _ in blocks_raw:
        head += c
    return bytes(head)


def compute_net_object_count(exports: list[ExportEntry], pkg: ParsedUpk | None = None) -> int:
    """Count exports that have a valid NetIndex (>= 0) so GenerationNetObjectCounts matches UPackageMap::Compute."""
    max_net = -1
    for e in exports:
        is_comp = pkg is not None and pkg.obj_class_name(e).endswith("Component")
        net_off = 12 if is_comp else 0
        if len(e.data) >= net_off + 4:
            has_stack = bool(e.object_flags & 0x0000000002000000) or bool(e.object_flags & 0x0200000000000000)
            if not has_stack:
                ni = struct.unpack_from("<i", e.data, net_off)[0]
                if 0 <= ni < 1_000_000 and ni > max_net:
                    max_net = ni
    return max_net + 1 if max_net >= 0 else 0


def write_upk_v841(
    pkg: ParsedUpk,
    compress: bool = True,
    export_transform=None,
) -> bytes:
    """Serialize `pkg` as a strict BLR v1.40 (`ver=841, lic=2, engine=8788, cooker=135`) `.upk`.

    `export_transform(idx, export, new_serial_offset) -> bytes` (optional) is invoked once each export's exact
    `new_serial_offset` in the uncompressed stream is known, allowing inline `FUntypedBulkData.BulkDataOffsetInFile`
    fields to be patched to the exact final file offset before writing!
    """
    # Build serialized tables (NameMap, ImportMap, ExportMap placeholder, DependsMap)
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

    def _pack_exports(exps: list[ExportEntry]) -> bytes:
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

    def _pack_tex_allocs(allocs: list[TextureAllocType]) -> bytes:
        tb = bytearray(struct.pack("<I", len(allocs)))
        for a in allocs:
            tb += struct.pack(
                "<iiiiii", a.size_x, a.size_y, a.num_mips, a.tex_format, a.tex_create_flags, len(a.export_indices)
            )
            if a.export_indices:
                tb += struct.pack(f"<{len(a.export_indices)}i", *a.export_indices)
        return bytes(tb)

    tex_alloc_bytes = _pack_tex_allocs(pkg.texture_allocs)
    folder_bytes = pack_fstring(pkg.folder_name or "None")

    # Estimate chunk count first (iterate until stable so name_offset right after summary is exact)
    est_chunks = 0
    while True:
        # Summary size:
        # tag(4)+ver(2)+lic(2)+header_sz(4)+folder+flags(4)+name_cnt/off(8)+exp_cnt/off(8)+imp_cnt/off(8)+dep_off(4)
        # + ie_guids(12)+thumb(4)+guid(16)+gen_cnt(4)+1*12+engine(4)+cooker(4)+comp_flags(4)+chunk_cnt(4)+est_chunks*16
        # + pkg_source(4)+add_pkgs(4)+tex_alloc_bytes
        summary_len = (
            4 + 2 + 2 + 4 + len(folder_bytes) + 4 + 8 + 8 + 8 + 4 + 12 + 4 + 16 + 4 + 12 + 4 + 4 + 4 + 4
            + est_chunks * 16 + 4 + 4 + len(tex_alloc_bytes)
        )
        name_off = summary_len
        imp_off = name_off + len(names_buf)
        exp_off = imp_off + len(imports_buf)
        exp_table_len = len(_pack_exports(pkg.exports))
        dep_off = exp_off + exp_table_len
        header_size = dep_off + len(depends_buf)  # ie_guids[0] == header_size when no import/export guid table

        # Lay out export serial data sequentially starting at header_size
        cur_off = header_size
        for idx, e in enumerate(pkg.exports):
            if export_transform is not None:
                #Note: if transform only patches offsets in-place, length stays constant; if length changes on pass 0,
                # cur_off adjusts cleanly!
                e.data = export_transform(idx, e, cur_off)
            e.serial_offset = cur_off
            e.serial_size = len(e.data)
            cur_off += e.serial_size

        tables_len = header_size - name_off
        chunk_spans: list[tuple[int, int]] = []
        if compress:
            # UE3 FArchiveAsync::Precache (0x00428970) requires every FCompressedChunk to end on an exact export boundary!
            c_start = 0
            c_len = tables_len
            for e in pkg.exports:
                esz = len(e.data)
                if c_len > 0 and c_len + esz > CHUNK_TARGET_SIZE:
                    chunk_spans.append((c_start, c_len))
                    c_start += c_len
                    c_len = esz
                else:
                    c_len += esz
            if c_len > 0:
                chunk_spans.append((c_start, c_len))
        needed_chunks = len(chunk_spans)
        if needed_chunks == est_chunks:
            break
        est_chunks = needed_chunks

    # Final pass on export_transform so every offset matches final `est_chunks`
    if export_transform is not None:
        cur_off = header_size
        for idx, e in enumerate(pkg.exports):
            new_d = export_transform(idx, e, cur_off)
            if len(new_d) != len(e.data):
                raise RuntimeError(f"Export {idx} changed size on final offset pass")
            e.data = new_d
            e.serial_offset = cur_off
            e.serial_size = len(e.data)
            cur_off += e.serial_size

    exports_buf = _pack_exports(pkg.exports)
    uncomp_body = bytearray()
    uncomp_body += names_buf
    uncomp_body += imports_buf
    uncomp_body += exports_buf
    uncomp_body += depends_buf
    for e in pkg.exports:
        uncomp_body += e.data

    # In SeekFree `_SF.upk` packages that wrap all addressable exports under EF_ForcedExport root `Core.Package`
    # exports (each carrying its own `net_objects` count), the outer `_SF` summary has `NetObjectCount = 0`
    # (matching stock `FoxGameContent_DLC4_SF.upk` and `FoxGameContent_DLC6_SF.upk`).
    has_forced_net_pkgs = any(
        e.outer_idx == 0 and (e.export_flags & 1) and bool(e.net_objects) for e in pkg.exports
    )
    net_obj_cnt = 0 if has_forced_net_pkgs else compute_net_object_count(pkg.exports, pkg)
    flags_v841 = (pkg.package_flags & ~0x20000000)
    if compress:
        flags_v841 |= 0x02000000  # PKG_StoreCompressed
    else:
        flags_v841 &= ~0x02000000

    chunks_meta: list[tuple[int, int, int, int]] = []
    comp_blobs: list[bytes] = []
    if compress:
        comp_cursor = summary_len
        for b_start, b_len in chunk_spans:
            u_slice = bytes(uncomp_body[b_start : b_start + b_len])
            c_blob = _build_chunk_blob(u_slice)
            chunks_meta.append((name_off + b_start, len(u_slice), comp_cursor, len(c_blob)))
            comp_blobs.append(c_blob)
            comp_cursor += len(c_blob)

    summary = bytearray()
    summary += struct.pack("<IHH", UPK_TAG, V841_FILE_VERSION, V841_LICENSEE_VERSION)
    summary += struct.pack("<I", header_size)
    summary += folder_bytes
    summary += struct.pack("<I", flags_v841)
    summary += struct.pack("<II", len(pkg.names), name_off)
    summary += struct.pack("<II", len(pkg.exports), exp_off)
    summary += struct.pack("<II", len(pkg.imports), imp_off)
    summary += struct.pack("<I", dep_off)
    summary += struct.pack("<III", header_size, 0, 0)  # ImportExportGuidsOffset, ImportGuidsCount, ExportGuidsCount
    summary += struct.pack("<I", 0)  # ThumbnailTableOffset
    summary += (pkg.guid or uuid.uuid4().bytes)[:16]
    summary += struct.pack("<I", 1)  # Generations.Num = 1
    summary += struct.pack("<III", len(pkg.exports), len(pkg.names), net_obj_cnt)
    summary += struct.pack("<II", V841_ENGINE_VERSION, V841_COOKER_VERSION)
    summary += struct.pack("<I", COMPRESS_LZO if compress else 0)
    summary += struct.pack("<I", len(chunks_meta))
    for uo, us, co, cs in chunks_meta:
        summary += struct.pack("<IIII", uo, us, co, cs)
    summary += struct.pack("<II", pkg.package_source, 0)  # PackageSource, AdditionalPackagesToCook.Num=0
    summary += tex_alloc_bytes

    if len(summary) != summary_len:
        raise AssertionError(f"Summary size mismatch: {len(summary)} != {summary_len}")

    if compress:
        return bytes(summary) + b"".join(comp_blobs)
    return bytes(summary) + bytes(uncomp_body)


def write_guid_cache_v841(package_guids: dict[str, bytes], cache_guid: bytes | None = None) -> bytes:
    """Build an uncompressed `GuidCache_<DLC>.upk` (`ver=841, lic=2`) mapping package names to 16-byte GUIDs."""
    names_list = ["Class", "Core", "Engine", "GuidCache", "None", "Package"]
    for pname in sorted(package_guids.keys()):
        if pname not in names_list:
            names_list.append(pname)
    names = [NameEntry(n, DEFAULT_NAME_FLAGS) for n in names_list]
    ni = {n: i for i, n in enumerate(names_list)}

    # Import 0 (-1): Core.Class'Engine.GuidCache' -> outer=-2 (Package'Engine')
    # Import 1 (-2): Core.Package'Engine' -> outer=0
    imports = [
        ImportEntry(ni["Core"], 0, ni["Class"], 0, -2, ni["GuidCache"], 0),
        ImportEntry(ni["Core"], 0, ni["Package"], 0, 0, ni["Engine"], 0),
    ]

    # Export 0 (+1): GuidCache'GuidCache'
    # Body: NetIndex(-1) + FName('None', 0) + int32(count) + count * (FName(pkg, 0) + 16B guid)
    body = bytearray(struct.pack("<iii", -1, ni["None"], 0))
    items = sorted(package_guids.items())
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
        guid=cache_guid or uuid.uuid4().bytes,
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


# --- Tagged Properties Codec & Schema Filter ---


@dataclass
class TaggedProp:
    name: str
    name_num: int
    prop_type: str
    array_index: int
    struct_or_enum_name: str = ""
    struct_or_enum_num: int = 0
    bool_val: bool = False
    raw_value: bytes = b""


def parse_tagged_stream(data: bytes, start: int, end: int, pkg: ParsedUpk) -> tuple[list[TaggedProp], int]:
    """Losslessly parse UE3 tagged properties starting at `start` up to `None` terminator, returning `(props, end_pos)`."""
    r = BinReader(data, start)
    out: list[TaggedProp] = []
    while r.p + 8 <= end:
        ni, nnum = r.i32(), r.i32()
        if not (0 <= ni < len(pkg.names)):
            raise ValueError(f"Invalid property FName index {ni} at {r.p - 8}")
        pname = pkg.names[ni].name
        if pname == "None":
            return out, r.p
        ti, tnum = r.i32(), r.i32()
        if tnum != 0 or not (0 <= ti < len(pkg.names)):
            raise ValueError(f"Invalid property type index {ti}:{tnum} for {pname}")
        ptype = pkg.names[ti].name
        size = r.i32()
        arr_idx = r.i32()
        if ptype == "BoolProperty":
            bval = bool(data[r.p])
            r.p += 1
            out.append(TaggedProp(pname, nnum, ptype, arr_idx, bool_val=bval))
            continue
        sub_name, sub_num = "", 0
        if ptype in ("StructProperty", "ByteProperty"):
            sni, snnum = r.i32(), r.i32()
            sub_name = pkg.names[sni].name if 0 <= sni < len(pkg.names) else ""
            sub_num = snnum
        raw_val = r.bytes(size)
        out.append(TaggedProp(pname, nnum, ptype, arr_idx, sub_name, sub_num, False, raw_val))
    return out, r.p


def serialize_tagged_stream(props: list[TaggedProp], pkg: ParsedUpk) -> bytes:
    out = bytearray()
    for p in props:
        ni = pkg.find_or_add_name(p.name)
        ti = pkg.find_or_add_name(p.prop_type)
        if p.prop_type == "BoolProperty":
            out += struct.pack("<iiiiiiB", ni, p.name_num, ti, 0, 0, p.array_index, 1 if p.bool_val else 0)
            continue
        out += struct.pack("<iiiiii", ni, p.name_num, ti, 0, len(p.raw_value), p.array_index)
        if p.prop_type in ("StructProperty", "ByteProperty"):
            sni = pkg.find_or_add_name(p.struct_or_enum_name or "None")
            out += struct.pack("<ii", sni, p.struct_or_enum_num)
        out += p.raw_value
    none_i = pkg.find_or_add_name("None")
    out += struct.pack("<ii", none_i, 0)
    return bytes(out)


class V140Schema:
    """Reflection schema loaded from `reverse-engineering/re/ue3dump.json.gz` to validate classes and filter v3.02-only properties."""

    def __init__(self, dump_gz_path: Path):
        with gzip.open(dump_gz_path, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        self.by_short: dict[str, dict[str, Any]] = {}
        self.by_full: dict[str, dict[str, Any]] = {}
        for s in raw.get("structs", []):
            self.by_full[s["full"]] = s
            # Prefer Engine / FoxGame / Core on short-name lookup
            if s["name"] not in self.by_short or s["full"].startswith(("Core.", "Engine.", "FoxGame.")):
                self.by_short[s["name"]] = s
        self._valid_props_cache: dict[str, set[str]] = {}

    def has_class(self, short_or_full: str) -> bool:
        return short_or_full in self.by_full or short_or_full in self.by_short

    def allowed_properties(self, class_name: str) -> set[str] | None:
        if class_name in self._valid_props_cache:
            return self._valid_props_cache[class_name]
        s = self.by_full.get(class_name) or self.by_short.get(class_name)
        if s is None:
            return None
        allowed: set[str] = set()
        cur = s
        visited = set()
        while cur is not None and cur["full"] not in visited:
            visited.add(cur["full"])
            for p in cur.get("properties", []):
                allowed.add(p["name"])
            sup_name = cur.get("super")
            cur = (self.by_full.get(sup_name) or self.by_short.get(sup_name)) if sup_name else None
        self._valid_props_cache[class_name] = allowed
        return allowed
