"""Character-select tile art for new racers (SAART+).

The character select draws each racer's tile from the economy row's ItemImageHash (EconomyInfo +0x34, set by
EconomyInfo::Populate 0x4bcfc8; ciOSCharacterSelect::PreUpdate 0x4b8a20 passes it to ciOSMenuHelper::SetupTiles),
looked up in the UI file ui/felores/iOSShopCharacters/iOSShopCharacters_<LANG>.stz. That file (see
analysis/obb_survey.md "stz") is 6 zlib sections; section 3 = CPU chunks (0x40-aligned {tag, size, used, 0x11223344}):
  PTEX {.., ntex, nimg, ntex x 0x20 texture records {0, w, h, bpp, type, gpu offset, 0, 0}, nimg x 56-byte images
       {name hash, 4 x (u, v), texture, 0 x 4}} (images sorted by hash), then SCNE; section 4 = RELO per chunk
       (chunk-relative, unaffected); section 5 = GPU texels (ETC1, colour atlases at even indices, silhouette masks
       in the green channel at the odd index after).
A new racer gets a tile cut from the mobile build's own results-screen art for it (iOSRaceResults<Name>_EN.stz:
full-body picture + mask), placed in a free 170 x 170 cell (block-aligned, empty neighbours) of a colour atlas and
its mask atlas, and an image record with a new name hash. Nothing from the game is written into the repo.

usage: python tools/ui_tiles.py preview <Name> <out.png>     (the composed tile, for checking by eye)
"""
import hashlib
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(__file__))
import etc1  # noqa: E402
from sumo_hash import sumo_hash  # noqa: E402

SHOP = 'iOSShopCharacters'
CELL = 170                     # 512 * 0.332
TILE_HASH_FMT = 'saartplus_tile_%s'
ITEM_IMAGE_HASH = 2104918661  # Economy.dat column 'ItemImageHash' (sumo_hash)


# ---- stz container ------------------------------------------------------------------------------------------------
def stz_sections(b):
    out = []
    for k in range(6):
        off, us, cs = struct.unpack_from('<3I', b, 12 * k)
        out.append(zlib.decompress(b[off:off + cs]) if cs else b'')
    return out


STZ_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'cache', 'stz')


def _deflate9(s):
    """zlib.compress(s, 9), kept by the content's hash (2026-12-21: the same pages were recompressed on every build)."""
    if len(s) < 1 << 14:
        return zlib.compress(s, 9)
    path = os.path.join(STZ_CACHE, hashlib.sha1(s).hexdigest())
    try:
        with open(path, 'rb') as f:
            c = f.read()
        os.utime(path)  # (stz_prune: by last use)
        return c
    except OSError:
        pass
    c = zlib.compress(s, 9)
    os.makedirs(STZ_CACHE, exist_ok=True)
    tmp = '%s.tmp%d' % (path, os.getpid())
    with open(tmp, 'wb') as f:
        f.write(c)
    os.replace(tmp, path)
    return c


def stz_prune(days=14):
    """Entries no build used for `days` removed; -> how many."""
    import time
    old = [e.path for e in os.scandir(STZ_CACHE) if e.stat().st_mtime < time.time() - 86400 * days] if os.path.isdir(STZ_CACHE) else []
    for p in old:
        os.remove(p)
    return len(old)


def stz_pack(sections):
    head, body = bytearray(72), bytearray()
    for k, s in enumerate(sections):
        c = _deflate9(bytes(s)) if s else b''
        struct.pack_into('<3I', head, 12 * k, 72 + len(body), len(s), len(c))
        body += c
    return bytes(head + body)


def ptex_images(cpu):
    ntex, nimg = struct.unpack_from('<2I', cpu, 0x10)
    tex = [struct.unpack_from('<8I', cpu, 0x18 + 0x20 * k) for k in range(ntex)]
    base = 0x18 + 0x20 * ntex
    imgs = [(struct.unpack_from('<I', cpu, base + 56 * k)[0], struct.unpack_from('<8f', cpu, base + 56 * k + 4),
             struct.unpack_from('<I', cpu, base + 56 * k + 36)[0]) for k in range(nimg)]
    return tex, base, imgs


# ---- ETC1 encoder (individual + differential modes, exhaustive tables, flip both ways) -------------------------------
def _q4(v):
    return max(0, min(15, int(round(v / 17.0))))


def _q5(v):
    return max(0, min(31, int(round(v * 31 / 255.0))))


def _sub_error(px, base, table):
    small, big = etc1.MODIFIERS[table]
    mods = (small, big, -small, -big)
    err, sel = 0, []
    for p in px:
        best = None
        for k, m in enumerate(mods):
            e = sum((min(255, max(0, base[c] + m)) - p[c]) ** 2 for c in range(3))
            if best is None or e < best[0]:
                best = (e, k)
        err += best[0]
        sel.append(best[1])
    return err, sel


def _best_sub(px, base):
    return min((_sub_error(px, base, t) + (t,) for t in range(8)), key=lambda x: x[0])


def encode_block(pixels):
    """pixels: 16 (r, g, b) indexed [y*4 + x] -> 8 bytes ETC1."""
    best = None
    for flip in (0, 1):
        subs = []
        for half in (0, 1):
            idx = [y * 4 + x for y in range(4) for x in range(4) if ((y >= 2) if flip else (x >= 2)) == half]
            subs.append(idx)
        avgs = [[sum(pixels[i][c] for i in s) / 8.0 for c in range(3)] for s in subs]
        cands = []
        c4 = [[_q4(v) for v in a] for a in avgs]  # individual: 4 bits each
        cands.append((0, c4, [[_ext(v, 4) for v in c] for c in c4]))
        c5 = [[_q5(v) for v in a] for a in avgs]  # differential: 5 bits + 3-bit delta
        if all(-4 <= c5[1][c] - c5[0][c] <= 3 for c in range(3)):
            cands.append((1, c5, [[_ext(v, 5) for v in c] for c in c5]))
        for diff, raw, bases in cands:
            tot, parts = 0, []
            for half in (0, 1):
                e, sel, t = _best_sub([pixels[i] for i in subs[half]], bases[half])
                tot += e
                parts.append((sel, t))
            if best is None or tot < best[0]:
                best = (tot, flip, diff, raw, parts, subs)
    _, flip, diff, raw, parts, subs = best
    if diff:
        hi = (raw[0][0] << 27) | (raw[0][1] << 19) | (raw[0][2] << 11)
        for c, sh in enumerate((24, 16, 8)):
            hi |= ((raw[1][c] - raw[0][c]) & 7) << sh
    else:
        hi = (raw[0][0] << 28) | (raw[1][0] << 24) | (raw[0][1] << 20) | (raw[1][1] << 16) | (raw[0][2] << 12) | (raw[1][2] << 8)
    hi |= (parts[0][1] << 5) | (parts[1][1] << 2) | (diff << 1) | flip
    lo = 0
    for half in (0, 1):
        for n, i in enumerate(subs[half]):
            y, x = divmod(i, 4)
            k = parts[half][0][n]
            bit = x * 4 + y
            msb, lsb = (k >> 1) & 1, k & 1
            lo |= (msb << (16 + bit)) | (lsb << bit)
    return hi.to_bytes(4, 'big') + lo.to_bytes(4, 'big')


def _ext(v, bits):
    return (v << 4) | v if bits == 4 else (v << 3) | (v >> 2)


# ---- pictures --------------------------------------------------------------------------------------------------------
def texture_rgb(gpu, t):
    _, w, h, bpp, typ, off, _, _ = t
    if typ != 2:
        raise ValueError('only ETC1 textures handled')
    return etc1.decode(gpu[off:off + w * h // 2], w, h), w, h


def results_art(obb, name):
    """(rgb, alpha, w, h) of the mobile results-screen picture of racer <Name> (colour atlas 0, mask atlas 1)."""
    path = [n for n in obb.namelist() if n.lower().endswith(('iOSRaceResults%s_EN.stz' % name).lower())]
    if not path:
        raise SystemExit('no results-screen art for %s in the OBB' % name)
    s = stz_sections(obb.read(path[0]))
    tex, base, imgs = ptex_images(s[3])
    h0, uv, ti = imgs[0]
    rgb, w, h = texture_rgb(s[5], tex[ti])
    msk, _, _ = texture_rgb(s[5], tex[ti + 1])
    return rgb, bytes(msk[1::3]), w, h


def compose_tile(obb, name, crop, background):
    """170 x 170 tile: results art cropped to crop = (x, y, size) and box-resampled, over background rows."""
    rgb, a, w, h = results_art(obb, name)
    cx, cy, size = crop
    out, alpha = bytearray(CELL * CELL * 3), bytearray(CELL * CELL)
    for ty in range(CELL):
        for tx in range(CELL):
            x0, x1 = cx + tx * size // CELL, cx + (tx + 1) * size // CELL
            y0, y1 = cy + ty * size // CELL, cy + (ty + 1) * size // CELL
            acc, aa, n = [0, 0, 0], 0, 0
            for y in range(y0, max(y1, y0 + 1)):
                for x in range(x0, max(x1, x0 + 1)):
                    o = y * w + x
                    al = a[o] / 255.0
                    for c in range(3):
                        acc[c] += rgb[3 * o + c] * al
                    aa += al
                    n += 1
            al = aa / n
            bg = background[ty]
            for c in range(3):
                fg = acc[c] / aa if aa else 0
                out[3 * (ty * CELL + tx) + c] = int(round(fg * al + bg[c] * (1 - al)))
            alpha[ty * CELL + tx] = int(round(al * 255))
    return bytes(out), bytes(alpha)


def tile_background(sections, imgs, tex):
    """Per-row background colour of the tiles: median over every tile of the pixels its mask marks empty."""
    rows = [[] for _ in range(CELL)]
    cache = {}
    for h, uv, ti in imgs:
        if ti not in cache:
            cache[ti] = (texture_rgb(sections[5], tex[ti]), texture_rgb(sections[5], tex[ti + 1])[0])
        (rgb, w, _), msk = cache[ti]
        x0, y0 = int(round(uv[0] * w)), int(round(uv[1] * w))
        for ty in range(CELL):
            for tx in list(range(0, 12)) + list(range(CELL - 12, CELL)):
                o = (y0 + ty) * w + x0 + tx
                if msk[3 * o + 1] < 8:
                    rows[ty].append(tuple(rgb[3 * o:3 * o + 3]))
    out, last = [], (40, 44, 46)
    for r in rows:
        if r:
            last = tuple(sorted(p[c] for p in r)[len(r) // 2] for c in range(3))
        out.append(last)
    return out


# ---- writing the tile into iOSShopCharacters ------------------------------------------------------------------------
def free_cell(imgs, tex):
    """(colour atlas index, cell x, cell y) of a cell with no image in it or in the cells right/below (block edges)."""
    used = {(ti, int(round(uv[0] * 3)), int(round(uv[1] * 3))) for h, uv, ti in imgs}
    for ti in range(0, len(tex) - 1, 2):
        if tex[ti][1] != 512 or tex[ti][2] != 512:
            continue
        for cy in (2, 1, 0):
            for cx in (0, 1, 2):
                if (ti, cx, cy) in used:
                    continue
                if (ti, cx + 1, cy) in used or (ti, cx, cy + 1) in used:
                    continue  # its edge blocks would also hold a neighbour's pixels
                return ti, cx, cy
    raise SystemExit('no free tile cell')


def write_cell(gpu, t, x0, y0, pixels):
    """Re-encode the ETC1 blocks covering a CELL x CELL picture at (x0, y0) of texture t (other pixels kept)."""
    _, w, h, bpp, typ, off, _, _ = t
    bw = w // 4
    for by in range(y0 // 4, (y0 + CELL + 3) // 4):
        for bx in range(x0 // 4, (x0 + CELL + 3) // 4):
            o = off + (by * bw + bx) * 8
            px = etc1.decode_block(bytes(gpu[o:o + 8]))
            for y in range(4):
                for x in range(4):
                    X, Y = bx * 4 + x - x0, by * 4 + y - y0
                    if 0 <= X < CELL and 0 <= Y < CELL:
                        px[y * 4 + x] = pixels(X, Y)
            gpu[o:o + 8] = encode_block(px)


def add_tile(stz, image_hash, rgb, alpha, cell=None):
    """iOSShopCharacters stz bytes + a CELL x CELL tile (rgb, alpha) -> new stz bytes, (atlas, cx, cy)."""
    s = [bytearray(x) for x in stz_sections(stz)]
    cpu, gpu = s[3], s[5]
    tex, base, imgs = ptex_images(cpu)
    if any(h == image_hash for h, uv, ti in imgs):
        raise ValueError('image hash already present')
    ti, cx, cy = cell or free_cell(imgs, tex)
    x0, y0 = cx * CELL, cy * CELL
    if x0 % 4 or y0 % 4:
        raise ValueError('cell (%d, %d) is not block aligned' % (cx, cy))
    write_cell(gpu, tex[ti], x0, y0, lambda X, Y: tuple(rgb[3 * (Y * CELL + X):3 * (Y * CELL + X) + 3]))
    write_cell(gpu, tex[ti + 1], x0, y0, lambda X, Y: (0, alpha[Y * CELL + X], 0))
    u0, v0, u1, v1 = cx * 0.332, cy * 0.332, cx * 0.332 + 0.332, cy * 0.332 + 0.332
    rec = struct.pack('<I8f5I', image_hash, u0, v0, u1, v0, u1, v1, u0, v1, ti, 0, 0, 0, 0)
    nimg = len(imgs)
    at = base + 56 * sum(1 for h, uv, t in imgs if h < image_hash)
    ptex_size, used = struct.unpack_from('<2I', cpu, 4)
    rest = cpu[ptex_size:]                       # the chunks after PTEX (SCNE)
    body = cpu[:at] + rec + cpu[at:0x10 + used]  # PTEX header + payload with the new record
    used += 56
    size = (0x10 + used + 0x3f) & ~0x3f
    body = body + bytes(size - len(body))
    struct.pack_into('<2I', body, 4, size, used)
    struct.pack_into('<I', body, 0x14, nimg + 1)
    s[3] = body + rest
    return stz_pack(s), (ti, cx, cy)


ATLAS = 512           # new atlas pages: 512 x 512 ETC1 colour + mask, like the shop's own
PER_PAGE = 9          # 3 x 3 cells of CELL pixels (UV step 0.332, as the original records)


def new_pages(tiles):
    """[(colour GPU bytes, mask GPU bytes, [(image hash, cx, cy)])] holding every new tile. The shop's own atlases have
    no free block-aligned cells left (2 of 6 free cells in atlas 8), so new racers get pages of their own; a block
    straddling two cells there only touches new tiles. Language independent: built once."""
    pages = []
    items = list(tiles.values())
    blank = bytes(ATLAS * ATLAS // 2)
    for p0 in range(0, len(items), PER_PAGE):
        colour, mask, recs = bytearray(blank), bytearray(blank), []
        t = (0, ATLAS, ATLAS, 4, 2, 0, 0, 0)
        for k, (h, rgb, alpha) in enumerate(items[p0:p0 + PER_PAGE]):
            cx, cy = k % 3, k // 3
            write_cell(colour, t, cx * CELL, cy * CELL, lambda X, Y, rgb=rgb: tuple(rgb[3 * (Y * CELL + X):3 * (Y * CELL + X) + 3]))
            write_cell(mask, t, cx * CELL, cy * CELL, lambda X, Y, alpha=alpha: (0, alpha[Y * CELL + X], 0))
            recs.append((h, cx, cy))
        pages.append((bytes(colour), bytes(mask), recs))
    return pages


def add_pages(stz, pages):
    """iOSShopCharacters stz + new atlas pages: texture entries appended (GPU data at the end of section 5), one image
    record per tile inserted in hash order. PTEX has no relocations (RELO lists none), so nothing else moves."""
    s = [bytearray(x) for x in stz_sections(stz)]
    cpu, gpu = s[3], s[5]
    tex, base, imgs = ptex_images(cpu)
    ntex, nimg = len(tex), len(imgs)
    entries, recs = b'', []
    for page in pages:
        colour, mask, cells = page[0], page[1], page[-1]
        size = page[2] if len(page) == 4 else ATLAS  # (colour, mask, [size,] cells): render tiles use 1024 pages
        ti = ntex + len(entries) // 32
        for data in (colour, mask):
            entries += struct.pack('<8I', 0, size, size, 4, 2, len(gpu), 0, 0)
            gpu += data
        for cell in cells:
            h = cell[0]
            if any(h == x[0] for x in imgs):
                raise ValueError('image hash already present')
            if len(cell) == 5:  # (hash, u0, v0, u1, v1): a sprite of its own shape
                u0, v0, u1, v1 = cell[1:]
            else:
                cx, cy = cell[1:]
                u0, v0, u1, v1 = cx * 0.332, cy * 0.332, cx * 0.332 + 0.332, cy * 0.332 + 0.332
            recs.append((h, struct.pack('<I8f5I', h, u0, v0, u1, v0, u1, v1, u0, v1, ti, 0, 0, 0, 0)))
    old = [bytes(cpu[base + 56 * k:base + 56 * k + 56]) for k in range(nimg)]
    allrecs = sorted([(struct.unpack_from('<I', r)[0], r) for r in old] + recs)
    ptex_size, used = struct.unpack_from('<2I', cpu, 4)
    rest = cpu[ptex_size:]                       # the chunks after PTEX (SCNE)
    head = bytes(cpu[:base]) + entries
    body = bytearray(head + b''.join(r for _, r in allrecs) + bytes(cpu[base + 56 * nimg:0x10 + used]))
    used = len(body) - 0x10
    size = (0x10 + used + 0x3f) & ~0x3f
    body += bytes(size - len(body))
    struct.pack_into('<2I', body, 4, size, used)
    struct.pack_into('<2I', body, 0x10, ntex + len(entries) // 32, len(allrecs))
    s[3] = body + rest
    s[5] = gpu
    return stz_pack(s)


def build_tiles(obb, racers, render_names=None):
    """-> ({OBB entry name: new iOSShopCharacters stz} for every language, {racer: tile image hash}). With
    render_names, those characters' tiles come from the owner's HD renders (tools/render_art.py) instead."""
    entries = sorted(n for n in obb.namelist() if os.path.basename(n).startswith(SHOP + '_') and n.endswith('.stz'))
    en = obb.read(next(n for n in entries if n.endswith('_EN.stz')))
    s = stz_sections(en)
    tex, base, imgs = ptex_images(s[3])
    bg = tile_background(s, imgs, tex)
    if render_names:
        import render_art
        pages = render_art.tile_pages(list(render_names), bg)
        out = {n: add_pages(obb.read(n), pages) for n in entries}
        return out, {n: h for n, (h, cx, cy) in zip(render_names, [r for p in pages for r in p[-1]])}
    tiles = {}
    for r in racers:
        if r not in TILE_CROPS:
            raise SystemExit('no tile crop for %s (TILE_CROPS)' % r)
        tiles[r] = (sumo_hash(TILE_HASH_FMT % r),) + compose_tile(obb, r, TILE_CROPS[r], bg)
    pages = new_pages(tiles)
    out = {n: add_pages(obb.read(n), pages) for n in entries}
    return out, {r: t[0] for r, t in tiles.items()}


def main(argv):
    if len(argv) == 4 and argv[1] == 'preview':
        import layout_learn
        z = layout_learn.obb()
        name = argv[2]
        shop = z.read([n for n in z.namelist() if n.endswith(SHOP + '_EN.stz')][0])
        s = stz_sections(shop)
        tex, base, imgs = ptex_images(s[3])
        bg = tile_background(s, imgs, tex)
        rgb, alpha = compose_tile(z, name, TILE_CROPS[name.lower()], bg)
        write_png(argv[3], rgb, CELL, CELL)
        return 0
    print(__doc__)
    return 1


TILE_CROPS = {'aiai': (125, 175, 230),  # (x, y, size) in the results picture: face filling the tile, top of the head
              'alexkidd': (62, 70, 112), 'beat': (52, 40, 80),  # slightly cut, like the stock tiles (owner, 2026-10-22)
              'gilius': (103, 92, 108), 'meemee': (52, 62, 130), 'nights': (98, 38, 92), 'pudding': (58, 8, 72),
              'reala': (92, 40, 100), 'vyse': (62, 12, 78)}


def sumo_hash_image(racer, obb):
    """ItemImageHash of a racer's economy row."""
    import ssrt
    head, tables, pool = ssrt.parse(obb.read('data/common/data/Gamedata/Economy.dat'))
    row = next(r for r in tables[0].rows if r.name == racer.encode())
    return row.get(ITEM_IMAGE_HASH)


def write_png(path, rgb, w, h):
    raw = b''.join(b'\0' + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


if __name__ == '__main__':
    sys.exit(main(sys.argv))
