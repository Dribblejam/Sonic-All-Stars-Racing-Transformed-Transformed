"""Minimal PNG reader / writer (8-bit RGB / RGBA / grey, non-interlaced) for the render tools; no PIL in the venv."""
import struct
import zlib


def read_png(path):
    """-> (rgba bytes, w, h)."""
    d = open(path, 'rb').read()
    if d[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('%s: not a PNG' % path)
    o, idat, w = 8, b'', None
    while o < len(d):
        n, typ = struct.unpack_from('>I4s', d, o)
        body = d[o + 8:o + 8 + n]
        if typ == b'IHDR':
            w, h, depth, ctype, _, _, inter = struct.unpack('>2I5B', body)
            if depth != 8 or inter:
                raise ValueError('%s: only 8-bit non-interlaced PNG' % path)
        elif typ == b'IDAT':
            idat += body
        o += 12 + n
    ch = {0: 1, 2: 3, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(idat)
    import native  # (the same bytes from C, tools/native.py; None = the loop below)
    return native.png_rgba(raw, w, h, ch) or unfilter_py(raw, w, h, ch), w, h


def unfilter_py(raw, w, h, ch):
    """The rows of a decompressed PNG with their filters undone -> RGBA bytes."""
    stride = w * ch
    out, prev = bytearray(), bytearray(stride)
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - ch] if i >= ch else 0
            b = prev[i]
            c = prev[i - ch] if i >= ch else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out += line
        prev = line
    if ch == 4:
        return bytes(out)
    rgba = bytearray(w * h * 4)
    for i in range(w * h):
        px = out[i * ch:(i + 1) * ch]
        rgba[4 * i:4 * i + 4] = (bytes(px[:3]) if ch >= 3 else bytes(px[:1]) * 3) + (bytes(px[3:4]) if ch in (2, 4) and ch == 4 else bytes(px[1:2]) if ch == 2 else b'\xff')
    return bytes(rgba)


def write_png(path, data, w, h, channels=3):
    raw = b''.join(b'\0' + data[y * w * channels:(y + 1) * w * channels] for y in range(h))
    ctype = {1: 0, 3: 2, 4: 6}[channels]
    chunk = lambda t, b: struct.pack('>I', len(b)) + t + b + struct.pack('>I', zlib.crc32(t + b) & 0xffffffff)
    open(path, 'wb').write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', w, h, 8, ctype, 0, 0, 0)) +
                           chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))
