"""The data that a cooked game package leaves out and that the editor needs to change an asset: the source picture of a
texture and the raw triangles of a static mesh."""
from __future__ import annotations

import struct
import zlib

import numpy as np

from . import texture

TRIANGLE = 372      # bytes of one FStaticMeshTriangle
COORDS = 8


def png(img: np.ndarray) -> bytes:
    h, w = img.shape[:2]
    rows = np.zeros((h, 1 + 4 * w), np.uint8)
    # Filter 1 stores the difference to the pixel on the left. It makes the file a lot smaller for a low price.
    rows[:, 0] = 1
    flat = img.reshape(h, 4 * w)
    rows[:, 1:5] = flat[:, :4]
    rows[:, 5:] = flat[:, 4:] - flat[:, :-4]

    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
            + part(b'IDAT', zlib.compress(rows.tobytes(), 3)) + part(b'IEND', b''))


def source_picture(data: bytes, w: int, h: int, fmt: str) -> bytes | None:
    """The first mip as a PNG file. None for a format that the editor does not compress from a picture."""
    if fmt not in ('PF_DXT1', 'PF_DXT3', 'PF_DXT5', 'PF_G8', 'PF_A8R8G8B8') or not w or not h:
        return None
    return png(np.ascontiguousarray(texture.decode(data, w, h, fmt)))


def _unpack(raw: np.ndarray) -> np.ndarray:
    return raw.astype(np.float32) / 127.5 - 1


def raw_triangles(tail: bytes, lod: dict) -> bytes:
    """The triangles that the editor builds the detail level from, with the normals of the finished mesh."""
    size, n, at = lod['positions']
    points = np.frombuffer(tail, '<f4', n * size // 4, at).reshape(n, size // 4)[:, :3]
    size, n, at = lod['vertices']
    coords, full = lod['coords'], lod['full']
    raw = np.frombuffer(tail, np.uint8, n * size, at).reshape(n, size)
    tx, tz = _unpack(raw[:, 0:3]), _unpack(raw[:, 4:7])
    ty = np.cross(tz, tx) * np.where(raw[:, 7:8] > 127, 1, -1)
    uv = np.frombuffer(raw[:, 8:].tobytes(), '<f4' if full else '<f2').reshape(n, -1)[:, :2 * coords]
    size, count, at = lod['indices']
    index = np.frombuffer(tail, '<u%d' % size, count, at).reshape(-1, 3).astype(np.int64)
    out = np.zeros((len(index), TRIANGLE // 4), '<f4')
    whole = out.view('<i4')
    out[:, 0:9] = points[index].reshape(-1, 9)
    for k in range(3):
        out[:, 9 + 2 * COORDS * k:9 + 2 * COORDS * k + 2 * coords] = uv[index[:, k]]
    whole[:, 57:60] = -1
    if lod['colours']:
        size, n, at = lod['colours']
        whole[:, 57:60] = np.frombuffer(tail, '<i4', n, at)[index]
    for first, faces, material in lod['elements']:
        whole[first // 3:first // 3 + faces, 60] = material
    whole[:, 62], whole[:, 63] = 1, coords
    for k, t in ((64, tx), (73, ty), (82, tz)):
        out[:, k:k + 9] = t[index].reshape(-1, 9)
    whole[:, 91:93] = 1
    return out.tobytes()
