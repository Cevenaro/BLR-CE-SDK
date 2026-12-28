"""Encodes images as DXT mip chains."""
import io

from PIL import Image


def mips(img, fmt):
    """[(width, height, bytes)] from the full size down to 1x1. `fmt` is DXT1 or DXT5."""
    out = []
    block = 8 if fmt == 'DXT1' else 16
    while True:
        w, h = img.size
        pad = Image.new(img.mode, (max(4, w), max(4, h)))
        for x in range(0, pad.width, w):
            for y in range(0, pad.height, h):
                pad.paste(img, (x, y))
        b = io.BytesIO()
        (pad.convert('RGB') if fmt == 'DXT1' else pad).save(b, 'DDS', pixel_format=fmt)
        data = b.getvalue()[128:]
        assert len(data) == ((w + 3) // 4) * ((h + 3) // 4) * block
        out.append((w, h, data))
        if w == h == 1:
            return out
        # One channel at a time: a resize of the whole picture clears the colours where alpha is 0.
        half = (max(1, w // 2), max(1, h // 2))
        img = Image.merge(img.mode, [c.resize(half, Image.BOX) for c in img.split()])
