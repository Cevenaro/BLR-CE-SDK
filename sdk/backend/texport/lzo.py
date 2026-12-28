"""LZO1X block decompression for Unreal Engine 3 compressed chunks.

Uses lzallright or python-lzo when one is installed, else a pure Python decoder (slower, same result).
"""
from __future__ import annotations

_fast = None
_compressor = None
BACKEND = 'pure Python'
try:
    import lzallright as _lzallright

    def _fast(src: bytes, out_len: int) -> bytes:
        return _lzallright.LZOCompressor.decompress(src, output_size_hint=out_len)

    _compressor = _lzallright.LZOCompressor()
    BACKEND = 'lzallright'
except ImportError:
    try:
        import lzo as _pylzo

        def _fast(src: bytes, out_len: int) -> bytes:
            return _pylzo.decompress(src, False, out_len)

        class _PyLzoCompressor:
            @staticmethod
            def compress(data: bytes) -> bytes:
                return _pylzo.compress(data, 1, False)

        _compressor = _PyLzoCompressor()
        BACKEND = 'python-lzo'
    except ImportError:
        pass


def _run(src: bytes, ip: int) -> tuple[int, int]:
    """Extended length: each zero byte adds 255, the first non-zero byte ends the run."""
    extra = 0
    while src[ip] == 0:
        extra += 255
        ip += 1
    return extra + src[ip], ip + 1


def decompress_py(src: bytes, out_len: int) -> bytes:
    dst = bytearray()
    ip = 0
    state = 0
    t = src[0]
    if t > 17:
        t -= 17
        ip = 1
        dst += src[ip:ip + t]
        ip += t
        state = t if t < 4 else 4
    while True:
        t = src[ip]
        ip += 1
        if t < 16:
            if state == 0:
                length = t
                if length == 0:
                    length, ip = _run(src, ip)
                    length += 15
                length += 3
                dst += src[ip:ip + length]
                ip += length
                state = 4
                continue
            h = src[ip]
            ip += 1
            if state < 4:
                dist, length = (h << 2) + (t >> 2) + 1, 2
            else:
                dist, length = (h << 2) + (t >> 2) + 2049, 3
            s = t & 3
        elif t < 32:
            length = t & 7
            if length == 0:
                length, ip = _run(src, ip)
                length += 7
            length += 2
            d = src[ip] | (src[ip + 1] << 8)
            ip += 2
            dist = 16384 + ((t & 8) << 11) + (d >> 2)
            s = d & 3
            if dist == 16384:
                break
        elif t < 64:
            length = t & 31
            if length == 0:
                length, ip = _run(src, ip)
                length += 31
            length += 2
            d = src[ip] | (src[ip + 1] << 8)
            ip += 2
            dist = (d >> 2) + 1
            s = d & 3
        elif t < 128:
            length = 3 + ((t >> 5) & 1)
            dist = (src[ip] << 3) + ((t >> 2) & 7) + 1
            ip += 1
            s = t & 3
        else:
            length = 5 + ((t >> 5) & 3)
            dist = (src[ip] << 3) + ((t >> 2) & 7) + 1
            ip += 1
            s = t & 3
        start = len(dst) - dist
        if start < 0:
            raise ValueError('LZO match before the start of the output')
        if dist >= length:
            dst += dst[start:start + length]
        else:
            dst += (dst[start:] * (length // dist + 1))[:length]
        if s:
            dst += src[ip:ip + s]
            ip += s
        state = s
    if len(dst) != out_len:
        raise ValueError('LZO block gave %d bytes, expected %d' % (len(dst), out_len))
    return bytes(dst)


def decompress(src: bytes, out_len: int) -> bytes:
    if _fast is not None:
        return _fast(src, out_len)
    return decompress_py(src, out_len)


def can_compress() -> bool:
    return _compressor is not None


def compress(data: bytes) -> bytes:
    """LZO1X-1 compression; needs lzallright. The result is checked by decompressing it again."""
    if _compressor is None:
        raise RuntimeError('LZO compression needs the lzallright module (pip install lzallright)')
    out = _compressor.compress(data)
    if decompress(out, len(data)) != data:
        raise RuntimeError('LZO round trip failed')
    return out
