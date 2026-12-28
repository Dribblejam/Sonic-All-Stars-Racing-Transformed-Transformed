"""Replace one picture of a UI stz atlas with an RGBA image (owner, 2026-10-25: the title-screen logo from renders/).

The menus' atlas pages are ETC1 pairs: colour page ti and its mask page ti + 1 (alpha in the green channel). The
image's rectangle (its UV record) is filled with the new picture, fitted inside it with its aspect kept and centred;
pixels of the rectangle outside the fitted picture become transparent. Only the ETC1 blocks covering the rectangle are
decoded and re-encoded (tools/etc1enc.c through ui_upscale). Use it on the already upscaled stz, so the new picture is
resampled once, at the final resolution.
"""
import struct

import pngio
import ui_tiles
import ui_upscale


def _region_blocks(gpu, t, bx0, by0, bx1, by1):
    _, w, h, bpp, typ, off, _, _ = t
    bw = w // 4
    out = bytearray()
    for by in range(by0, by1):
        o = off + (by * bw + bx0) * 8
        out += gpu[o:o + (bx1 - bx0) * 8]
    return bytes(out)


def _put_region_blocks(gpu, t, bx0, by0, bx1, by1, blocks):
    _, w, h, bpp, typ, off, _, _ = t
    bw, row = w // 4, (bx1 - bx0) * 8
    for i, by in enumerate(range(by0, by1)):
        o = off + (by * bw + bx0) * 8
        gpu[o:o + row] = blocks[i * row:(i + 1) * row]


def _sample(img, iw, ih, fx, fy):
    """Bilinear RGBA sample (premultiplied by alpha for the colour)."""
    fx, fy = min(max(fx, 0.0), iw - 1.001), min(max(fy, 0.0), ih - 1.001)
    x, y = int(fx), int(fy)
    ax, ay = fx - x, fy - y
    acc = [0.0] * 4
    for dx, dy, wgt in ((0, 0, (1 - ax) * (1 - ay)), (1, 0, ax * (1 - ay)), (0, 1, (1 - ax) * ay), (1, 1, ax * ay)):
        o = 4 * ((y + dy) * iw + x + dx)
        a = img[o + 3] / 255.0
        for c in range(3):
            acc[c] += img[o + c] * a * wgt
        acc[3] += a * wgt
    return acc


def replace_image(stz, image_hash, png_path, fit=1.0, top=False):
    """stz bytes -> stz bytes with image `image_hash` drawn from the PNG (RGBA). top: the picture against the top of
    its rectangle instead of centred (with fit < 1 its bottom moves up)."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    tex, base, imgs = ui_tiles.ptex_images(bytes(s[3]))
    h_, uv, ti = next(i for i in imgs if i[0] == image_hash)
    t, tm = tex[ti], tex[ti + 1]
    W, H = t[1], t[2]
    x0, y0, x1, y1 = uv[0] * W, uv[1] * H, uv[4] * W, uv[5] * H
    bx0, by0, bx1, by1 = int(x0) // 4, int(y0) // 4, (int(x1) + 3) // 4, (int(y1) + 3) // 4
    rw, rh = (bx1 - bx0) * 4, (by1 - by0) * 4
    rgb = bytearray(ui_upscale.etc1_decode(_region_blocks(s[5], t, bx0, by0, bx1, by1), rw, rh))
    msk = bytearray(ui_upscale.etc1_decode(_region_blocks(s[5], tm, bx0, by0, bx1, by1), rw, rh))
    img, iw, ih = pngio.read_png(png_path)
    sc = min((x1 - x0) / iw, (y1 - y0) / ih) * fit  # fit < 1: a margin around the picture
    fw, fh = iw * sc, ih * sc
    ox, oy = x0 + ((x1 - x0) - fw) / 2, (y0 if top else y0 + ((y1 - y0) - fh) / 2)
    for py in range(rh):
        Y = by0 * 4 + py + 0.5
        for px in range(rw):
            X = bx0 * 4 + px + 0.5
            if not (x0 <= X < x1 and y0 <= Y < y1):
                continue  # block pixels outside the rectangle: other pictures, kept
            o = 3 * (py * rw + px)
            if ox <= X < ox + fw and oy <= Y < oy + fh:
                r, g, b, a = _sample(img, iw, ih, (X - ox) / sc - 0.5, (Y - oy) / sc - 0.5)
                if a > 1e-3:
                    rgb[o:o + 3] = bytes(max(0, min(255, int(round(v / a)))) for v in (r, g, b))
                msk[o:o + 3] = bytes((0, max(0, min(255, int(round(a * 255)))), 0))
            else:
                msk[o:o + 3] = b'\0\0\0'
    _put_region_blocks(s[5], t, bx0, by0, bx1, by1, ui_upscale.etc1_encode(bytes(rgb), rw, rh))
    _put_region_blocks(s[5], tm, bx0, by0, bx1, by1, ui_upscale.etc1_encode(bytes(msk), rw, rh))
    return ui_tiles.stz_pack(s)


def _free_square(imgs, tex, pages, sw, sh, margin=4):
    """(page, x0, y0): a block-aligned sw x sh rectangle on one of `pages` that no image rectangle (+ margin) touches."""
    for ti in pages:
        W, H = tex[ti][1], tex[ti][2]
        rects = [(uv[0] * W - margin, uv[1] * H - margin, uv[4] * W + margin, uv[5] * H + margin)
                 for h, uv, t in imgs if t == ti]
        for y0 in range(0, H - sh + 1, 4):
            for x0 in range(0, W - sw + 1, 4):
                if not any(x0 < r[2] and x0 + sw > r[0] and y0 < r[3] and y0 + sh > r[1] for r in rects):
                    return ti, x0, y0
    return None


def add_image(stz, image_hash, png_path, like, fit=1.0):
    """stz bytes -> stz bytes with a NEW image `image_hash` (the PNG, fitted and centred) in a free square of the size of
    image `like`, on a page that already holds images. The record goes in hash order (the game looks images up by
    hash); the PTEX chunk grows by one 56-byte record (ui_tiles.add_tile does the same for the shop tiles)."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = s[3]
    tex, base, imgs = ui_tiles.ptex_images(bytes(cpu))
    if any(h == image_hash for h, uv, ti in imgs):
        raise ValueError('image hash already present')
    h_, uv, ti_like = next(i for i in imgs if i[0] == like)
    # the rectangle of `like` (width x height): the HUD draws an image into a quad of that shape
    sw = int(round((uv[4] - uv[0]) * tex[ti_like][1])) // 4 * 4
    sh = int(round((uv[5] - uv[1]) * tex[ti_like][2])) // 4 * 4
    pages = [ti_like] + sorted({ti for h, uv, ti in imgs} - {ti_like})
    spot = _free_square(imgs, tex, pages, sw, sh)
    if spot is None:
        raise ValueError('no free %dx%d rectangle' % (sw, sh))
    ti, x0, y0 = spot
    W, H = tex[ti][1], tex[ti][2]
    u0, v0, u1, v1 = x0 / W, y0 / H, (x0 + sw) / W, (y0 + sh) / H
    rec = struct.pack('<I8f5I', image_hash, u0, v0, u1, v0, u1, v1, u0, v1, ti, 0, 0, 0, 0)
    at = base + 56 * sum(1 for h, uv, t in imgs if h < image_hash)
    ptex_size, used = struct.unpack_from('<2I', cpu, 4)
    rest = cpu[ptex_size:]
    body = cpu[:at] + rec + cpu[at:0x10 + used]
    used += 56
    total = (0x10 + used + 0x3f) & ~0x3f
    body = body + bytes(total - len(body))
    struct.pack_into('<2I', body, 4, total, used)
    struct.pack_into('<I', body, 0x14, len(imgs) + 1)
    s[3] = body + rest
    return replace_image(ui_tiles.stz_pack(s), image_hash, png_path, fit), (ti, x0, y0, sw, sh)


def _cubic(x):
    x = abs(x)
    return 1.5 * x ** 3 - 2.5 * x * x + 1 if x < 1 else -0.5 * x ** 3 + 2.5 * x * x - 4 * x + 2 if x < 2 else 0.0


def resize_rgba(px, w, h, ow, oh):
    """RGBA bytes enlarged to ow x oh (Catmull-Rom on premultiplied colour); (rgb bytes, alpha list)."""
    def taps(n, o):
        r = []
        for i in range(o):
            c = (i + 0.5) * n / o - 0.5
            b = int(c // 1)
            r.append([(min(max(b + k, 0), n - 1), _cubic(c - b - k)) for k in range(-1, 3)])
        return r
    rows = []
    tx = taps(w, ow)
    for y in range(h):
        src = [(px[o] * px[o + 3] / 255.0, px[o + 1] * px[o + 3] / 255.0, px[o + 2] * px[o + 3] / 255.0, px[o + 3]) for o in range(4 * w * y, 4 * w * (y + 1), 4)]
        rows.append([[sum(src[i][c] * k for i, k in t) for c in range(4)] for t in tx])
    rgb, alpha = bytearray(3 * ow * oh), bytearray(ow * oh)
    for y, t in enumerate(taps(h, oh)):
        for x in range(ow):
            v = [sum(rows[i][x][c] * k for i, k in t) for c in range(4)]
            a = min(max(v[3], 0.0), 255.0)
            if a >= 1.0:  # (transparent pixels stay black, the icons' own outline colour)
                rgb[3 * (y * ow + x):3 * (y * ow + x) + 3] = bytes(min(255, max(0, int(round(c * 255.0 / a)))) for c in v[:3])
            alpha[y * ow + x] = int(round(a))
    return rgb, alpha


def fill_images(stz, pictures):
    """stz bytes -> stz bytes with each image {hash: (rgba, w, h)} drawn over the whole of its rectangle."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    tex, base, imgs = ui_tiles.ptex_images(bytes(s[3]))
    at, sized = {h: (uv, ti) for h, uv, ti in imgs}, {}
    for image, (px, w, h) in pictures.items():
        uv, ti = at[image]
        t, tm = tex[ti], tex[ti + 1]
        x0, y0, x1, y1 = (int(round(v)) for v in (uv[0] * t[1], uv[1] * t[2], uv[4] * t[1], uv[5] * t[2]))
        ow, oh = x1 - x0, y1 - y0
        rgb, alpha = resize_rgba(px, w, h, ow, oh)
        bx0, by0, bx1, by1 = x0 // 4, y0 // 4, (x1 + 3) // 4, (y1 + 3) // 4
        rw, rh = (bx1 - bx0) * 4, (by1 - by0) * 4
        col = bytearray(ui_upscale.etc1_decode(_region_blocks(s[5], t, bx0, by0, bx1, by1), rw, rh))
        msk = bytearray(ui_upscale.etc1_decode(_region_blocks(s[5], tm, bx0, by0, bx1, by1), rw, rh))
        for y in range(oh):  # (block pixels outside the rectangle: other pictures, kept)
            o = 3 * ((y0 - 4 * by0 + y) * rw + x0 - 4 * bx0)
            col[o:o + 3 * ow] = rgb[3 * ow * y:3 * ow * (y + 1)]
            msk[o:o + 3 * ow] = bytes(v for a in alpha[ow * y:ow * (y + 1)] for v in (a, a, a))
        _put_region_blocks(s[5], t, bx0, by0, bx1, by1, ui_upscale.etc1_encode(bytes(col), rw, rh))
        _put_region_blocks(s[5], tm, bx0, by0, bx1, by1, ui_upscale.etc1_encode(bytes(msk), rw, rh))
    return ui_tiles.stz_pack(s)
