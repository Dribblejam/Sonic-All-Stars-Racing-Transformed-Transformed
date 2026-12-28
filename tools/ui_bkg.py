"""NOT USED (2026-10-22): nothing loads iOSBkg (no reference by name or hash in the library or any data file), so
the menus never showed it. Kept for reference.

Menu background (iOSBkg): the mobile game's 2D cloud layer behind the front-end menus.

The owner's (modded) OBB has it emptied: every language file holds one 32 x 32 white ETC1 texture + mask, one image
record covering it (UV 0..1), one object with one key whose colour has alpha 0, so the 3D SpaceSky shows through.
The object's KFRM entry still carries the two floats 1/32 and 1/24 (1.0, 1.0 on ordinary objects): read as the
layer's scroll / repeat rates, which a tiling texture needs. The original cloud picture is not in the owner's files
(the Vita has no 2D menu background), so a tiling cloud picture is composed from the owner's Sky Sanctuary art (the
same game's clouds, Fe3d): the sky gradient of sky_diff, the cloudscape layers over it.

Format notes (stz section 3, chunks PTEX / KFRM / OBJS / SCNE, see tools/ui_tiles.py for PTEX):
  KFRM body: count, then per object {hash, key offset, key count, float, float}; keys of 40 bytes
  {curve id, frame, colour RGBA bytes, x, y, scale x, scale y, flags 0x00010000, 0, 0}.
usage: python tools/ui_bkg.py preview out.png"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import etc1  # noqa: E402
import ui_tiles  # noqa: E402
import vita_convert as vc  # noqa: E402

BKG = 'iOSBkg'
SIZE = 512
FE3D = 'data/hd/data/frontend/Fe3d/Fe3d.etc.%s.sao'
CACHE = os.path.join(os.path.dirname(__file__), '..', 'out', 'cache', 'menu_clouds_%s.bin')


def _fe3d_textures(obb):
    res = vc.read_scene(obb.read(FE3D % 'cpu'), obb.read(FE3D % 'gpu'))
    out = {}
    for r in res:
        if r.type != vc.TEXTURE_TYPE:
            continue
        name = r.payload[0x40:].split(b'\0')[0].split(b'/')[-1].decode()
        if '/android_ld/' in r.payload[0x40:0x100].decode('latin-1'):
            continue
        w = struct.unpack_from('<16I', r.payload, 0)
        W, H, fmt = w[3], w[4], w[6]
        if fmt == 1:
            px = [(r.gpu[i + 2], r.gpu[i + 1], r.gpu[i], r.gpu[i + 3]) for i in range(0, W * H * 4, 4)]
        elif fmt == 25:
            d = etc1.decode(r.gpu[:W * H // 2], W, H)
            px = [tuple(d[3 * i:3 * i + 3]) + (255,) for i in range(W * H)]
        else:
            continue
        out[name] = (px, W, H)
    return out


def _sample(tex, u, v):
    """Bilinear sample with horizontal wrap (u, v in 0..1)."""
    px, W, H = tex
    x, y = (u % 1.0) * W - 0.5, min(max(v * H - 0.5, 0), H - 1)
    x0, y0 = int(x // 1), int(y)
    fx, fy = x - x0, y - y0
    y1 = min(y0 + 1, H - 1)
    out = []
    for c in range(4):
        a = px[y0 * W + x0 % W][c] * (1 - fx) + px[y0 * W + (x0 + 1) % W][c] * fx
        b = px[y1 * W + x0 % W][c] * (1 - fx) + px[y1 * W + (x0 + 1) % W][c] * fx
        out.append(a * (1 - fy) + b * fy)
    return out


def _smooth(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def compose(obb):
    """SIZE x SIZE RGB bytes of tiling clouds: sky_diff's gradient (centre column, sun avoided) as the sky, then the
    cloudscape layers (alpha) over it at two scales, all wrapping horizontally."""
    t = _fe3d_textures(obb)
    sky = t['sky_diff.tga.texture']
    layers = [(t['cloudscapebelow_c_diff.tga.texture'], 2.0, 0.37, 0.12, 0.50),  # (texture, u repeats, u shift, v top, v span)
              (t['cloudscape_a_diff.tga.texture'], 1.0, 0.00, 0.40, 0.75),
              (t['cloudscapebelow_b_diff.tga.texture'], 2.0, 0.11, 0.50, 0.50)]
    out = bytearray(SIZE * SIZE * 3)
    for y in range(SIZE):
        v = y / SIZE
        base = [c * 1.15 + 12 for c in _sample(sky, 0.08, 0.15 + 0.6 * v)]  # gradient away from the sun, lifted
        for x in range(SIZE):
            u = x / SIZE
            col = base[:3]
            for tex, rep, shift, top, span in layers:
                lv = (v - top) / span
                if 0 <= lv <= 1:
                    s = _sample(tex, u * rep + shift, lv)
                    fade = _smooth(min(lv, 1 - lv) / 0.3)  # soft top and bottom edges of each layer
                    a = s[3] / 255 * 0.9 * fade
                    col = [c * (1 - a) + sc * a for c, sc in zip(col, s[:3])]
            out[3 * (y * SIZE + x):3 * (y * SIZE + x) + 3] = bytes(max(0, min(255, int(round(c)))) for c in col)
    return bytes(out)


def encode(rgb):
    """-> (colour ETC1, mask ETC1) of SIZE x SIZE; mask fully opaque. Cached (the pure-Python encoder is slow)."""
    import hashlib
    cache = CACHE % hashlib.sha1(rgb).hexdigest()[:16]
    if os.path.exists(cache):
        d = open(cache, 'rb').read()
        return d[:SIZE * SIZE // 2], d[SIZE * SIZE // 2:]
    t = (0, SIZE, SIZE, 4, 2, 0, 0, 0)
    colour, mask = bytearray(SIZE * SIZE // 2), bytearray(SIZE * SIZE // 2)
    for by in range(0, SIZE, 4):
        for bx in range(0, SIZE, 4):
            o = ((by // 4) * (SIZE // 4) + bx // 4) * 8
            colour[o:o + 8] = ui_tiles.encode_block([tuple(rgb[3 * ((by + y) * SIZE + bx + x):3 * ((by + y) * SIZE + bx + x) + 3])
                                                     for y in range(4) for x in range(4)])
            mask[o:o + 8] = ui_tiles.encode_block([(0, 255, 0)] * 16)
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    open(cache, 'wb').write(bytes(colour) + bytes(mask))
    return bytes(colour), bytes(mask)


def chunks(cpu):
    o, out = 0, {}
    while o + 16 <= len(cpu):
        tag = bytes(cpu[o:o + 4])
        size, used = struct.unpack_from('<2I', cpu, o + 4)
        if size == 0:
            break
        out[tag] = (o, size, used)
        o += size
    return out


def rebuild(stz, colour, mask):
    """The emptied iOSBkg stz with its texture pair replaced (SIZE x SIZE) and the layer's key made opaque."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu = s[3]
    tex, base, imgs = ui_tiles.ptex_images(cpu)
    if len(tex) != 2 or len(imgs) != 1 or tex[0][1] != 32:
        raise SystemExit('%s: not the emptied 32x32 background this rebuild expects' % BKG)
    for k, data_off in ((0, 0), (1, len(colour))):
        struct.pack_into('<8I', cpu, 0x18 + 0x20 * k, 0, SIZE, SIZE, 4, 2, data_off, 0, 0)
    s[5] = bytearray(colour + mask)
    c = chunks(cpu)
    o, size, used = c[b'KFRM']
    body = o + 16
    n = struct.unpack_from('<I', cpu, body)[0]
    for k in range(n):
        h, koff, nk = struct.unpack_from('<3I', cpu, body + 4 + 20 * k)
        for j in range(nk):
            key = body + koff + 40 * j
            cpu[key + 8:key + 12] = b'\xff\xff\xff\xff'  # colour: opaque white (was alpha 0)
    s[3] = cpu
    return ui_tiles.stz_pack(s)


def build(obb):
    """{OBB entry name: rebuilt iOSBkg stz} for every language."""
    entries = [n for n in obb.namelist() if os.path.basename(n).startswith(BKG + '_') and n.endswith('.stz')]
    colour, mask = encode(compose(obb))
    return {n: rebuild(obb.read(n), colour, mask) for n in entries}


def main(argv):
    if len(argv) == 3 and argv[1] == 'preview':
        import layout_learn
        ui_tiles.write_png(argv[2], compose(layout_learn.obb()), SIZE, SIZE)
        return 0
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
