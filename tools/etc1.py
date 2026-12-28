"""Minimal ETC1 (GL_ETC1_RGB8_OES) decoder, pure Python. For inspecting OBB textures only.

Block layout follows the OES_compressed_ETC1_RGB8_texture spec: 8 bytes, big-endian,
4x4 texels, blocks stored row-major. decode() returns RGB bytes, row-major, w*h*3.

usage (self-test): python tools/etc1.py
"""

MODIFIERS = [(2, 8), (5, 17), (9, 29), (13, 42), (18, 60), (24, 80), (33, 106), (47, 183)]


def _clamp(v):
    return 0 if v < 0 else 255 if v > 255 else v


def _ext4(v):
    return (v << 4) | v


def _ext5(v):
    return (v << 3) | (v >> 2)


def decode_block(b):
    """Return 16 (r, g, b) tuples indexed [y*4 + x]."""
    hi = int.from_bytes(b[0:4], "big")
    lo = int.from_bytes(b[4:8], "big")
    diff = (hi >> 1) & 1
    flip = hi & 1
    cw1 = (hi >> 5) & 7
    cw2 = (hi >> 2) & 7
    if diff:
        r1, g1, b1 = (hi >> 27) & 31, (hi >> 19) & 31, (hi >> 11) & 31
        dr, dg, db = (hi >> 24) & 7, (hi >> 16) & 7, (hi >> 8) & 7
        dr, dg, db = [d - 8 if d & 4 else d for d in (dr, dg, db)]
        c1 = (_ext5(r1), _ext5(g1), _ext5(b1))
        c2 = (_ext5((r1 + dr) & 31), _ext5((g1 + dg) & 31), _ext5((b1 + db) & 31))
    else:
        c1 = (_ext4((hi >> 28) & 15), _ext4((hi >> 20) & 15), _ext4((hi >> 12) & 15))
        c2 = (_ext4((hi >> 24) & 15), _ext4((hi >> 16) & 15), _ext4((hi >> 8) & 15))
    out = [None] * 16
    for x in range(4):
        for y in range(4):
            i = x * 4 + y  # pixel index bits are column-major
            msb = (lo >> (16 + i)) & 1
            lsb = (lo >> i) & 1
            second = (y >= 2) if flip else (x >= 2)
            base = c2 if second else c1
            small, big = MODIFIERS[cw2 if second else cw1]
            m = (small, big, -small, -big)[(msb << 1) | lsb]
            out[y * 4 + x] = (_clamp(base[0] + m), _clamp(base[1] + m), _clamp(base[2] + m))
    return out


def decode(data, w, h):
    import native  # (the same bytes from C, tools/native.py; None = this loop)
    return native.etc1(data, w, h) or decode_py(data, w, h)


def decode_py(data, w, h):
    bw, bh = (w + 3) // 4, (h + 3) // 4
    rgb = bytearray(w * h * 3)
    cache = {}
    for by in range(bh):
        for bx in range(bw):
            o = (by * bw + bx) * 8
            blk = bytes(data[o:o + 8])
            px = cache.get(blk)
            if px is None:
                px = decode_block(blk) if len(blk) == 8 else [(255, 0, 255)] * 16
                cache[blk] = px
            for y in range(4):
                yy = by * 4 + y
                if yy >= h:
                    break
                for x in range(4):
                    xx = bx * 4 + x
                    if xx < w:
                        p = (yy * w + xx) * 3
                        rgb[p:p + 3] = bytes(px[y * 4 + x])
    return bytes(rgb)


if __name__ == "__main__":
    # Spec examples: individual mode, solid colour, all-zero indices -> base + small modifier.
    blk = bytes([0x80, 0x80, 0x80, 0x00, 0, 0, 0, 0])  # c1=c2=0x88 grey, cw 0, idx 0 -> +2
    assert decode_block(blk)[0] == (0x8a, 0x8a, 0x8a), decode_block(blk)[0]
    # differential mode: r1=g1=b1=31 (0xff), deltas 0, idx msb=1 lsb=1 -> -big (cw 0: -8)
    blk = bytes([0xf8, 0xf8, 0xf8, 0x02, 0xff, 0xff, 0xff, 0xff])
    assert decode_block(blk)[5] == (0xf7, 0xf7, 0xf7), decode_block(blk)[5]
    print("etc1 self-test ok")
