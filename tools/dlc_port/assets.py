"""Mesh and export helpers the map converter needs."""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from .upk_v841 import ExportEntry, ParsedUpk, TaggedProp, V140Schema, parse_tagged_stream, serialize_tagged_stream


@dataclass
class PatchableExport:
    """Tracks relative byte positions of inline `FUntypedBulkData.BulkDataOffsetInFile` fields inside an export."""
    base_data: bytes
    inline_bulk_offset_rels: list[int] = field(default_factory=list)

    def render_at(self, new_serial_offset: int) -> bytes:
        if not self.inline_bulk_offset_rels:
            return self.base_data
        buf = bytearray(self.base_data)
        for rel in self.inline_bulk_offset_rels:
            # `rel` is the offset of the 16-byte FUntypedBulkData header within `buf`;
            # BulkDataOffsetInFile sits at `rel + 12` and equals the uncompressed file position right after the 16B header!
            struct.pack_into("<I", buf, rel + 12, new_serial_offset + rel + 16)
        return bytes(buf)


def _filter_props(props: list[TaggedProp], schema: V140Schema | None, cls_name: str) -> list[TaggedProp]:
    if schema is None:
        return props
    allowed = schema.allowed_properties(cls_name)
    if allowed is None:
        return props
    return [p for p in props if p.name in allowed]


def _transcode_static_mesh(exp: ExportEntry, pkg: ParsedUpk, schema: V140Schema | None) -> PatchableExport:
    net_idx = exp.data[:4]
    props, tend = parse_tagged_stream(exp.data, 4, len(exp.data), pkg)
    props = _filter_props(props, schema, "StaticMesh")
    tagged_bytes = serialize_tagged_stream(props, pkg)

    tail = exp.data[tend:]
    if pkg.file_version > 841:
        # Walk Bounds(28) + BodySetup(4) + kDOP RootBound(24) + Nodes + Triangles + InternalVersion(4)
        pos = 28 + 4 + 24
        nsz, ncnt = struct.unpack_from("<ii", tail, pos)
        pos += 8 + nsz * ncnt
        tsz, tcnt = struct.unpack_from("<ii", tail, pos)
        pos += 8 + tsz * tcnt
        pos += 4  # InternalVersion (18)
        # v893 has 16 bytes of zeros before LODModels.Num; v841 has 12 bytes -> remove 4 bytes at `pos`, and 8 bytes at end!
        new_tail = bytearray(tail[:pos] + tail[pos + 4 : -8])
    else:
        new_tail = bytearray(tail)

    # Locate each LOD's RawTriangles inline BulkData header inside `new_tail`
    pos = 28 + 4 + 24
    nsz, ncnt = struct.unpack_from("<ii", new_tail, pos)
    pos += 8 + nsz * ncnt
    tsz, tcnt = struct.unpack_from("<ii", new_tail, pos)
    pos += 8 + tsz * tcnt
    pos += 4 + 12  # InternalVersion + 12B v841 pre-LOD header
    lod_cnt = struct.unpack_from("<i", new_tail, pos)[0]
    pos += 4
    inline_rels_in_tail: list[int] = []
    for _ in range(lod_cnt):
        bf, _bec, bdsz, _boff = struct.unpack_from("<IIII", new_tail, pos)
        if not (bf & 0x21):
            inline_rels_in_tail.append(pos)
            pos += 16 + bdsz
        else:
            pos += 16
        # Advance past Elements + VertexBuffers + IndexBuffers if multiple LODs exist
        ecnt = struct.unpack_from("<i", new_tail, pos)[0]
        pos += 4
        for _ in range(ecnt):
            pos += 36
            fcnt = struct.unpack_from("<i", new_tail, pos)[0]
            pos += 4 + 8 * fcnt + 1
        _vs, _vn, vesz, vcnt = struct.unpack_from("<IIII", new_tail, pos)
        pos += 16 + vesz * vcnt
        _ntc, _ts, _tn, _bfull, tesz, tvcnt = struct.unpack_from("<IIIIII", new_tail, pos)
        pos += 24 + tesz * tvcnt
        _cs, cnum = struct.unpack_from("<II", new_tail, pos)
        pos += 8
        if cnum > 0:
            cesz, ccnt = struct.unpack_from("<II", new_tail, pos)
            pos += 8 + cesz * ccnt
        pos += 4  # NumVertices
        iesz, icnt = struct.unpack_from("<II", new_tail, pos)
        pos += 8 + iesz * icnt
        wesz, wcnt = struct.unpack_from("<II", new_tail, pos)
        pos += 8 + wesz * wcnt
        aesz, acnt = struct.unpack_from("<II", new_tail, pos)
        pos += 8 + aesz * acnt

    prefix_len = 4 + len(tagged_bytes)
    full = net_idx + tagged_bytes + bytes(new_tail)
    return PatchableExport(full, [prefix_len + r for r in inline_rels_in_tail])


def _transcode_skeletal_mesh(exp: ExportEntry, pkg: ParsedUpk, schema: V140Schema | None) -> PatchableExport:
    net_idx = exp.data[:4]
    props, tend = parse_tagged_stream(exp.data, 4, len(exp.data), pkg)
    props = _filter_props(props, schema, "SkeletalMesh")
    tagged_bytes = serialize_tagged_stream(props, pkg)

    tail = exp.data[tend:]
    # Find inline BulkData headers by matching original self-offset `val == exp.serial_offset + tend + rel_tail + 16`!
    inline_rels_in_tail: list[int] = []
    for rel_t in range(0, max(0, len(tail) - 16)):
        val = struct.unpack_from("<I", tail, rel_t + 12)[0]
        if val == exp.serial_offset + tend + rel_t + 16:
            bf = struct.unpack_from("<I", tail, rel_t)[0]
            if not (bf & 0x21):
                inline_rels_in_tail.append(rel_t)

    prefix_len = 4 + len(tagged_bytes)
    full = net_idx + tagged_bytes + tail
    return PatchableExport(full, [prefix_len + r for r in inline_rels_in_tail])
