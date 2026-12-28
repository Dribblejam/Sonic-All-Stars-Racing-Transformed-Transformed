"""World Tour / Grand Prix card and difficulty-screen pictures for the new tracks (SAART+).

The mobile screens take a track's pictures from Tracks.dat (TrackInfo::Populate 0x4dec2c):
  GPAccordionCardRef      -> TrackInfo +0x15c  Grand Prix card       (306 x 329)
  WTAccordionCardRef      -> TrackInfo +0x160  World Tour event card (306 x 274; SetupAccordionForWorldTour 0x4adcb0
                                               copies it to the card, +0xd30)
  DiffSelectScreenshotRef -> TrackInfo +0x164  difficulty screen     (366 x 274)
looked up as image name hashes in ui/felores/iOSMainFE (the difficulty pictures also in iOSTrackImages). Mobile's
leftover rows for Monkey Ball, Samba (now Sunshine Tour), Skies of Arcadia, Billy Hatcher and Classic D (now Samba
Studios) still have their pictures; NiGHTS, Burning Rangers, Classic B and House of the Dead have hashes with no image,
so the card kept whatever picture its slot showed last and the difficulty screen showed Seaside Hill (owner, 2026-10-22).

Those four get pictures cut from the Vita's own "next race" art (ui/frontend/gp_next_race/gp_next_race_<track>_en.stz:
one GXT texture, DXT3 512 x 256, swizzled; the picture is its top-left 384 x 216), scaled to fill each size and
centre-cropped, placed on new 1024 x 1024 ETC1 atlas pages (opaque masks, like the cards') and given new image hashes,
which the build writes into the rows. Nothing from the game is written into the repo.

usage: python tools/ui_tracks.py preview <track> <out.png>     (the three pictures side by side)
"""
import hashlib
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import ui_tiles  # noqa: E402
from sumo_hash import sumo_hash  # noqa: E402

VITA_DATA = os.path.join(os.path.dirname(__file__), '..', 'vita_data')
CACHE = os.path.join(os.path.dirname(__file__), '..', 'out', 'cache', 'track_cards_%s.bin')
ART = 'ui/frontend/gp_next_race/gp_next_race_%s_en.stz'
ART_W, ART_H = 384, 216
SIZES = {'GPAccordionCardRef': (306, 329), 'WTAccordionCardRef': (306, 274), 'DiffSelectScreenshotRef': (366, 274)}
HASH_FMT = 'saartplus_%s_%s'      # (column, track)
TRACKS = ['nights', 'burningrangers', 'classic_b', 'houseofthedead']
PAGE = 1024
FILES = {'iOSMainFE': list(SIZES) + ['AltTrackImageHash'], 'iOSTrackImages': ['DiffSelectScreenshotRef']}
# Grand Prix cup cards' small square track pictures (Tracks.dat AltTrackImageHash, 256 x 256 in iOSMainFE; mobile has
# them only for its own cup tracks): made for the console cups' other tracks (saartplus_build.console_gp_cups).
ALT_SIZE = (256, 256)


def _unswizzle(data, w, h, elem):
    import vita_convert as vc
    return vc.unswizzle_level(data, w, h, elem, True)


def vita_art(track):
    """(rgb, ART_W, ART_H) of the Vita's next-race picture of a track."""
    import vita_convert as vc
    import vita_pack as vp
    s = ui_tiles.stz_sections(vp.read_file(VITA_DATA, ART % track))
    c = s[3]
    g = c.find(b'GXT\0')
    off, size, pal, flags, typ, fmt, w, h = struct.unpack_from('<6I2H', c, g + 0x20)
    if fmt >> 24 != 0x86 or typ != 0:
        raise SystemExit('%s: expected a swizzled DXT3 texture, got format %08x type %d' % (ART % track, fmt, typ))
    raw = _unswizzle(s[5][:size], w, h, 16)  # the stz's GPU section holds the GXT's texture data alone
    out = bytearray(ART_W * ART_H * 3)
    bw = w // 4
    for by in range(ART_H // 4):
        for bx in range(ART_W // 4):
            o = (by * bw + bx) * 16 + 8   # DXT3: 8 bytes explicit alpha (unused: opaque), then a 4-colour block
            c0, c1, idx = struct.unpack_from('<HHI', raw, o)
            cols = vc._dxt_colours(c0, c1, True)
            for k in range(16):
                x, y = bx * 4 + k % 4, by * 4 + k // 4
                out[3 * (y * ART_W + x):3 * (y * ART_W + x) + 3] = bytes(cols[(idx >> (2 * k)) & 3][:3])
    return bytes(out), ART_W, ART_H


def fit(src, sw, sh, w, h):
    """Scale to cover w x h (bilinear) and centre-crop."""
    import native  # (the same bytes from C, tools/native.py; None = the loop below)
    return native.fit(src, sw, sh, w, h) or fit_py(src, sw, sh, w, h)


def fit_py(src, sw, sh, w, h):
    k = max(w / sw, h / sh)
    ox, oy = (sw * k - w) / 2, (sh * k - h) / 2
    out = bytearray(w * h * 3)
    for y in range(h):
        fy = min(max((y + 0.5 + oy) / k - 0.5, 0), sh - 1)
        y0 = int(fy)
        y1, ty = min(y0 + 1, sh - 1), fy - y0
        for x in range(w):
            fx = min(max((x + 0.5 + ox) / k - 0.5, 0), sw - 1)
            x0 = int(fx)
            x1, tx = min(x0 + 1, sw - 1), fx - x0
            for c in range(3):
                a = src[3 * (y0 * sw + x0) + c] * (1 - tx) + src[3 * (y0 * sw + x1) + c] * tx
                b = src[3 * (y1 * sw + x0) + c] * (1 - tx) + src[3 * (y1 * sw + x1) + c] * tx
                out[3 * (y * w + x) + c] = int(round(a * (1 - ty) + b * ty))
    return bytes(out)


def pictures(tracks, alt=None):
    """[(image hash, column, row, rgb, w, h)] for every track and size; alt = {Tracks.dat row: Vita art track} also
    gets the square AltTrackImageHash picture."""
    out = []
    for t in tracks:
        src, sw, sh = vita_art(t)
        for col, (w, h) in SIZES.items():
            out.append((sumo_hash(HASH_FMT % (col, t)), col, t, fit(src, sw, sh, w, h), w, h))
    for row, art in (alt or {}).items():
        src, sw, sh = vita_art(art)
        w, h = ALT_SIZE
        out.append((sumo_hash(HASH_FMT % ('AltTrackImageHash', row)), 'AltTrackImageHash', row, fit(src, sw, sh, w, h), w, h))
    return out


def pack(pics):
    """Shelf-pack pictures onto PAGE x PAGE pages; 4-pixel aligned with a block of space between pictures (no ETC1
    block holds two pictures). -> [[(picture, x, y)]] per page."""
    pages, cur, x, y, shelf = [], [], 0, 0, 0
    for p in sorted(pics, key=lambda p: -p[5]):
        w, h = p[4], p[5]
        if x + w > PAGE:
            x, y, shelf = 0, y + shelf + 4, 0
        if y + h > PAGE:
            pages.append(cur)
            cur, x, y, shelf = [], 0, 0, 0
        cur.append((p, x, y))
        x = (x + w + 4 + 3) & ~3
        shelf = max(shelf, (h + 3) & ~3)
    if cur:
        pages.append(cur)
    return pages


def encode_page(placed):
    """-> (colour ETC1, mask ETC1) of one PAGE x PAGE page; blocks outside the pictures stay zero. Cached (slow)."""
    key = hashlib.sha1(b''.join(p[3] + struct.pack('<4I', x, y, p[4], p[5]) for p, x, y in placed)).hexdigest()[:16]
    cache = CACHE % key
    n = PAGE * PAGE // 2
    if os.path.exists(cache):
        d = open(cache, 'rb').read()
        return d[:n], d[n:]
    colour, mask = bytearray(n), bytearray(n)
    opaque = ui_tiles.encode_block([(0, 255, 0)] * 16)
    for p, x0, y0 in placed:
        rgb, w, h = p[3], p[4], p[5]
        for by in range(y0 // 4, (y0 + h + 3) // 4):
            for bx in range(x0 // 4, (x0 + w + 3) // 4):
                px = []
                for k in range(16):
                    X = min(bx * 4 + k % 4 - x0, w - 1)  # edge blocks: repeat the last row / column
                    Y = min(by * 4 + k // 4 - y0, h - 1)
                    px.append(tuple(rgb[3 * (Y * w + X):3 * (Y * w + X) + 3]))
                o = (by * (PAGE // 4) + bx) * 8
                colour[o:o + 8] = ui_tiles.encode_block(px)
                mask[o:o + 8] = opaque
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    open(cache, 'wb').write(bytes(colour) + bytes(mask))
    return bytes(colour), bytes(mask)


def add_pages(stz, pages):
    """A felores stz + pages [(colour, mask, [(hash, x, y, w, h)])] -> new stz: texture pairs appended (GPU data at the
    end of section 5), image records inserted in hash order (PTEX has no relocations; the chunks after it are
    chunk-relative, as in ui_tiles.add_pages)."""
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu, gpu = s[3], s[5]
    tex, base, imgs = ui_tiles.ptex_images(cpu)
    ntex, nimg = len(tex), len(imgs)
    have = {h for h, uv, ti in imgs}
    entries, recs = b'', []
    for colour, mask, cells in pages:
        ti = ntex + len(entries) // 32
        for data in (colour, mask):
            entries += struct.pack('<8I', 0, PAGE, PAGE, 4, 2, len(gpu), 0, 0)
            gpu += data
        for h, x, y, w, hh in cells:
            if h in have:
                raise ValueError('image hash %d already present' % h)
            u0, v0, u1, v1 = x / PAGE, y / PAGE, (x + w) / PAGE, (y + hh) / PAGE
            recs.append((h, struct.pack('<I8f5I', h, u0, v0, u1, v0, u1, v1, u0, v1, ti, 0, 0, 0, 0)))
    old = [bytes(cpu[base + 56 * k:base + 56 * k + 56]) for k in range(nimg)]
    allrecs = sorted([(struct.unpack_from('<I', r)[0], r) for r in old] + recs)
    ptex_size, used = struct.unpack_from('<2I', cpu, 4)
    rest = cpu[ptex_size:]
    body = bytearray(bytes(cpu[:base]) + entries + b''.join(r for _, r in allrecs) + bytes(cpu[base + 56 * nimg:0x10 + used]))
    used = len(body) - 0x10
    size = (0x10 + used + 0x3f) & ~0x3f
    body += bytes(size - len(body))
    struct.pack_into('<2I', body, 4, size, used)
    struct.pack_into('<2I', body, 0x10, ntex + len(entries) // 32, len(allrecs))
    s[3] = body + rest
    s[5] = gpu
    return ui_tiles.stz_pack(s)


def build(obb, tracks=TRACKS, alt=None):
    """-> ({OBB entry name: new stz} for every language of iOSMainFE / iOSTrackImages,
           {track: {column: image hash}})."""
    pics = pictures(tracks, alt)
    files, rows = {}, {}
    for p in pics:
        rows.setdefault(p[2], {})[p[1]] = p[0]
    for name, cols in FILES.items():
        pages = []
        for placed in pack([p for p in pics if p[1] in cols]):
            colour, mask = encode_page(placed)
            pages.append((colour, mask, [(p[0], x, y, p[4], p[5]) for p, x, y in placed]))
        for n in sorted(n for n in obb.namelist() if re.fullmatch(re.escape(name) + r'_[A-Z]{2}\.stz', os.path.basename(n))):
            files[n] = add_pages(obb.read(n), pages)
    return files, rows


def main(argv):
    if len(argv) == 4 and argv[1] == 'preview':
        pics = [p for p in pictures([argv[2]])]
        W, H = sum(p[4] for p in pics) + 8 * len(pics), max(p[5] for p in pics)
        out, x = bytearray(W * H * 3), 0
        for p in pics:
            for y in range(p[5]):
                out[3 * (y * W + x):3 * (y * W + x + p[4])] = p[3][3 * y * p[4]:3 * (y + 1) * p[4]]
            x += p[4] + 8
        ui_tiles.write_png(argv[3], bytes(out), W, H)
        return 0
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
