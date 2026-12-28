"""Character art from the owner's HD renders (~/SAART/renders/<name>.webp, owner-supplied 2026-10-24; never copied
into the repo or the .ipa: read at build time, results go only into the add-on).

Character-select tiles: a square crop of the render scaled to the 170 x 170 tile. Owner's framing rule (2026-10-24):
the face takes most of the tile, the top of the head slightly cut, the chin slightly below the tile's middle. Per
render, FACES holds (head top y, chin y, face centre x) as fractions of the render, read off grid overlays; the crop
size follows: the tile's top sits TILE_CUT tiles below the head top and the chin TILE_CHIN tiles below the tile's top.

Decoding uses macOS sips (webp -> scaled PNG, cached in out/tmp/render_art) and tools/pngio.py.

usage: python tools/render_art.py sheet <out.png>     -> every tile side by side, for checking by eye"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
import pngio  # noqa: E402

RENDERS = os.path.expanduser('~/SAART/renders')
TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'tmp', 'render_art')
RENDER_FILES = {'sonic': 'sonic', 'tails': 'tails', 'knuckles': 'knuckles', 'amy': 'amy', 'aiai': 'aiai',
                'meemee': 'meemee', 'beat': 'beat', 'gum': 'gum', 'bdjoe': 'bd joe', 'dragon': 'ryo', 'ulala': 'ulala',
                'pudding': 'pudding', 'amigo': 'amigo', 'nights': 'nights', 'reala': 'reala',
                'joemusashi': 'joe musashi', 'alexkidd': 'alex kidd', 'vyse': 'vyse', 'gilius': 'gilliard',
                'wreckitralph': 'wreck it ralph', 'shadow': 'shadow', 'metalsonic': 'metal sonic', 'eggman': 'eggman',
                'segabot': 'ages'}
TILE_CUT, TILE_CHIN = 0.06, 0.57
# per-character zoom-out (crop size factor), the chin kept TILE_CHIN down the tile (owner, 2026-10-24)
# per-character shift of the picture down the tile, in tiles (owner, 2026-10-24: lower AiAi and MeeMee slightly)
TILE_DOWN = {'aiai': 0.07, 'meemee': 0.07}
TILE_ZOOM = {'amigo': 1.3, 'nights': 2.3, 'reala': 2.3, 'ulala': 1.3, 'gilius': 1.3}
# (head top, chin, face centre x): fractions of the render's height, height, width. Head top = top of the skull or
# hair (ears, spikes and hat crowns left out), chin = bottom of the face.
FACES = {'sonic': (0.125, 0.385, 0.49), 'tails': (0.105, 0.348, 0.675), 'knuckles': (0.05, 0.325, 0.50),
         'amy': (0.16, 0.41, 0.47), 'aiai': (0.16, 0.53, 0.50), 'meemee': (0.21, 0.50, 0.495),
         'beat': (0.047, 0.183, 0.47), 'gum': (0.005, 0.133, 0.6), 'bdjoe': (0.067, 0.20, 0.52),
         'dragon': (0.035, 0.145, 0.45), 'ulala': (0.025, 0.117, 0.43), 'pudding': (0.04, 0.172, 0.34),
         'amigo': (0.31, 0.51, 0.49), 'nights': (0.123, 0.227, 0.575), 'reala': (0.152, 0.237, 0.56),
         'joemusashi': (0.028, 0.178, 0.44), 'alexkidd': (0.033, 0.41, 0.50), 'vyse': (0.017, 0.158, 0.40),
         'gilius': (0.22, 0.40, 0.665), 'wreckitralph': (0.02, 0.234, 0.56), 'shadow': (0.10, 0.342, 0.45),
         'metalsonic': (0.075, 0.325, 0.50), 'eggman': (0.092, 0.208, 0.545)}
# renders without a face: (centre x, centre y, size), fractions of width, height, height
FIXED_CROPS = {'segabot': (0.58, 0.68, 0.62)}  # AGES: the car (the plane and boat above it left out)
# characters that keep the game's own art (owner, 2026-10-24: Alex Kidd back to his old portrait): the select tile is
# cut from the game's results picture, framed by the head rule (old_tile_rgba), and his results picture is not replaced
OLD_ART = {'alexkidd'}
OPAQUE_KEY = {'alexkidd'}  # no alpha channel: colour keyed (scaled_render)
CELL = 170


def render_path(name):
    return os.path.join(RENDERS, RENDER_FILES[name] + '.webp')


def size_of(path):
    out = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', path], check=True, capture_output=True,
                         text=True).stdout.split()
    return int(out[out.index('pixelWidth:') + 1]), int(out[out.index('pixelHeight:') + 1])


def tile_crop(name):
    """(x0, y0, size) in render pixels (may reach outside the render)."""
    w, h = size_of(render_path(name))
    if name in FIXED_CROPS:
        cx, cy, s = FIXED_CROPS[name]
        s = s * h
        return cx * w - s / 2, cy * h - s / 2, s
    top, chin, cx = FACES[name]
    s = (chin - top) * h / (TILE_CUT + TILE_CHIN) * TILE_ZOOM.get(name, 1.0)
    return cx * w - s / 2, chin * h - (TILE_CHIN + TILE_DOWN.get(name, 0.0)) * s, s


def scaled_render(name, scale, game_mask=True):
    """(rgba, w, h) of the whole render scaled by `scale` (sips; cached per scale). A render without alpha
    (OPAQUE_KEY) is colour keyed: Alex Kidd's background is exactly white (255) and his gloves reach 252, so the key
    is tight (tol 4; owner, 2026-10-24: 'still not properly cut out'; the game's own mask of that pose is too soft and
    a little off at the fists to help). game_mask=False: the looser key used to line the render up with the old
    results picture."""
    path = render_path(name)
    w, h = size_of(path)
    ow, oh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    os.makedirs(TMP, exist_ok=True)
    out = os.path.join(TMP, '%s_%dx%d.png' % (RENDER_FILES[name].replace(' ', '_'), ow, oh))
    if not os.path.exists(out):
        subprocess.run(['sips', '-s', 'format', 'png', '-z', str(oh), str(ow), path, '--out', out], check=True,
                       capture_output=True)
    px, pw, ph = pngio.read_png(out)
    if name in OPAQUE_KEY:
        px = _key_background(px, pw, ph, tol=4, edge=3, soft=60, holes=max(6, int(400 * scale * scale))) if game_mask else _key_background(px, pw, ph)
    return px, pw, ph


def crop_rgba(name, x0, y0, s, out_size):
    """RGBA out_size x out_size of the square (x0, y0, s) of the render; outside the render = transparent."""
    scale = out_size / s
    px, pw, ph = scaled_render(name, scale)
    ox, oy = int(round(x0 * scale)), int(round(y0 * scale))
    out = bytearray(out_size * out_size * 4)
    for ty in range(out_size):
        y = ty + oy
        if not 0 <= y < ph:
            continue
        xa, xb = max(0, -ox), min(out_size, pw - ox)
        if xa < xb:
            out[4 * (ty * out_size + xa):4 * (ty * out_size + xb)] = px[4 * (y * pw + ox + xa):4 * (y * pw + ox + xb)]
    return bytes(out)


def _key_background(px, w, h, tol=18, edge=3, soft=90, holes=0):
    """Alpha for a render without one: the flat background colour connected to the picture's edges (flood fill from
    the border) becomes transparent; pixels within `edge` px of it get a soft alpha from their colour distance to the
    background and are un-mixed from it (removes the light fringe a hard key leaves, owner 2026-10-24)."""
    px = bytearray(px)
    bg = px[0:3]
    dist = lambda i: max(abs(px[4 * i + c] - bg[c]) for c in range(3))
    seen = bytearray(w * h)
    stack = list(range(w)) + list(range(w * (h - 1), w * h)) + list(range(0, w * h, w)) + list(range(w - 1, w * h, w))
    while stack:
        i = stack.pop()
        if seen[i] or dist(i) > tol:
            continue
        seen[i] = 1
        x, y = i % w, i // w
        if x > 0: stack.append(i - 1)
        if x < w - 1: stack.append(i + 1)
        if y > 0: stack.append(i - w)
        if y < h - 1: stack.append(i + w)
    if holes:  # enclosed background (between hair and arm): pure background-coloured patches of `holes`+ px
        for start in range(w * h):
            if seen[start] or dist(start) > 1:
                continue
            region, stack = [], [start]
            seen[start] = 2
            while stack:
                i = stack.pop()
                region.append(i)
                x, y = i % w, i // w
                for j in ((i - 1) if x > 0 else -1, (i + 1) if x < w - 1 else -1, (i - w) if y > 0 else -1,
                          (i + w) if y < h - 1 else -1):
                    if j >= 0 and not seen[j] and dist(j) <= 1:
                        seen[j] = 2
                        stack.append(j)
            keep = len(region) >= holes
            for i in region:
                seen[i] = 1 if keep else 0
    near = bytearray(seen)  # grow the background region by `edge` px: the band to soften
    for _ in range(edge):
        grown = bytearray(near)
        for i in range(w * h):
            if not near[i]:
                x, y = i % w, i // w
                if (x > 0 and near[i - 1]) or (x < w - 1 and near[i + 1]) or (y > 0 and near[i - w]) or (y < h - 1 and near[i + w]):
                    grown[i] = 2
        near = grown
    for i in range(w * h):
        if seen[i]:
            px[4 * i + 3] = 0
        elif near[i]:
            a = min(1.0, dist(i) / soft)
            px[4 * i + 3] = int(round(a * 255))
            if a > 0:
                for c in range(3):
                    px[4 * i + c] = max(0, min(255, int(round((px[4 * i + c] - bg[c] * (1 - a)) / a))))
    return bytes(px)


def tile_rgba(name, cell=CELL):
    x0, y0, s = tile_crop(name)
    return crop_rgba(name, x0, y0, s, cell)


# ---- results-screen pictures (iOSRaceResults<Name>_<LANG>.stz: one image record over colour atlas 0 + mask atlas 1) --
# The mobile pictures are these same renders, each framed its own way (Sonic whole, Ulala cut at the knees). The
# framing is recovered by matching the render's silhouette to the old picture's mask (scale + offset), then the
# picture is redrawn from the render at RESULTS_ATLAS resolution (same UVs, so the same size on screen).
RESULTS_FILES = {'sonic': 'Sonic', 'tails': 'Tails', 'knuckles': 'Knuckles', 'amy': 'Amy', 'aiai': 'AiAi',
                 'meemee': 'MeeMee', 'beat': 'Beat', 'gum': 'Gum', 'bdjoe': 'Bdjoe', 'dragon': 'Dragon',
                 'ulala': 'Ulala', 'pudding': 'Pudding', 'amigo': 'Amigo', 'nights': 'Nights', 'reala': 'Reala',
                 'joemusashi': 'JoeMusashi', 'alexkidd': 'AlexKidd', 'vyse': 'Vyse', 'gilius': 'Gilius',
                 'wreckitralph': 'WreckItRalph', 'shadow': 'Shadow', 'metalsonic': 'MetalSonic', 'eggman': 'Eggman',
                 'segabot': 'Segabot'}


def _bbox(alpha, w, h, thr=128):
    xs = [x for y in range(h) for x in range(w) if alpha[y * w + x] >= thr]
    ys = [y for y in range(h) for x in range(w) if alpha[y * w + x] >= thr]
    return min(xs), min(ys), max(xs) + 1, max(ys) + 1


def match_frame(name, old_alpha, W, H, game_mask=True):
    """_match_frame through out/cache/render_art, keyed by the render, this code and the old mask (2026-12-21: build times)."""
    import hashlib
    import json
    path = os.path.join(CACHE, 'match_%s.json' % _render_key(name, 'match', hashlib.sha1(old_alpha).hexdigest(), W, H))
    try:
        return tuple(json.load(open(path)))
    except (OSError, ValueError):
        pass
    r = _match_frame(name, old_alpha, W, H, game_mask)
    os.makedirs(CACHE, exist_ok=True)
    with open(path + '.tmp', 'w') as f:
        json.dump(r, f)  # (json keeps a float's exact value)
    os.replace(path + '.tmp', path)
    return r


def _match_frame(name, old_alpha, W, H, game_mask=True):
    """(scale, dx, dy): picture pixel = render pixel * scale + (dx, dy), from the old picture's mask (W x H)."""
    rw, rh = size_of(render_path(name))
    probe = 300 / max(rw, rh)
    px, pw, ph = scaled_render(name, probe, game_mask=False)
    ra = bytes(px[3::4])
    rx0, ry0, rx1, ry1 = [v / probe for v in _bbox(ra, pw, ph)]
    ox0, oy0, ox1, oy1 = _bbox(old_alpha, W, H)
    clip_l, clip_r, clip_t, clip_b = ox0 <= 1, ox1 >= W - 1, oy0 <= 1, oy1 >= H - 1
    if not (clip_l or clip_r):
        scale = (ox1 - ox0) / (rx1 - rx0)
    elif not (clip_t or clip_b):
        scale = (oy1 - oy0) / (ry1 - ry0)
    else:
        scale = (oy1 - oy0) / (ry1 - ry0) if not clip_t else (ox1 - ox0) / (rx1 - rx0)
    dx = ox0 - rx0 * scale if not clip_l else ox1 - rx1 * scale
    dy = oy0 - ry0 * scale if not clip_t else oy1 - ry1 * scale

    def score(sc, x, y):  # mask agreement on a coarse grid
        q, qw, qh = scaled_render(name, sc / 4, game_mask=False)  # quarter of the picture's resolution
        qa = q[3::4]
        agree = n = 0
        for py in range(0, H, 4):
            for pxx in range(0, W, 4):
                u, v = int((pxx - x) / 4), int((py - y) / 4)
                r = qa[v * qw + u] >= 128 if 0 <= u < qw and 0 <= v < qh else False
                o = old_alpha[py * W + pxx] >= 128
                agree += r == o
                n += 1
        return agree / n

    best = (score(scale, dx, dy), scale, dx, dy)
    for step in (8, 4, 2):
        improved = True
        while improved:
            improved = False
            _, sc, x, y = best
            for cand in ((sc * 1.01, x, y), (sc / 1.01, x, y), (sc, x + step, y), (sc, x - step, y),
                         (sc, x, y + step), (sc, x, y - step)):
                v = score(*cand)
                if v > best[0] + 1e-4:
                    best, improved = (v,) + cand, True
    return best[1], best[2], best[3], best[0]


def results_picture(name, scale, dx, dy, W, H, k):
    """RGBA of the picture at k x the old resolution (k*W x k*H) drawn from the render with the matched frame."""
    px, pw, ph = scaled_render(name, scale * k)
    out = bytearray(k * W * k * H * 4)
    ox, oy = int(round(dx * k)), int(round(dy * k))
    OW, OH = k * W, k * H
    for ty in range(OH):
        y = ty - oy
        if not 0 <= y < ph:
            continue
        xa, xb = max(0, ox), min(OW, ox + pw)
        if xa < xb:
            out[4 * (ty * OW + xa):4 * (ty * OW + xb)] = px[4 * (y * pw + xa - ox):4 * (y * pw + xb - ox)]
    return bytes(out)


# ---- build: character-select tile pages and results-screen pictures ------------------------------------------------
TILE_SCALE = 2  # tiles at 2x the shop's own texel density (340 px cells on 1024 pages, same UVs: same size on screen)
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'cache', 'render_art')


def _code_key():
    """Hash of the code that draws the art (this file, the PNG reader, the ETC1 encoder): any change rebuilds the
    cached tiles and pictures. (The key once missed TILE_ZOOM and the new key edge, so a build reused old tiles,
    2026-10-24.)"""
    import hashlib
    here = os.path.dirname(os.path.abspath(__file__))
    return hashlib.sha1(b''.join(open(os.path.join(here, f), 'rb').read()
                                 for f in ('render_art.py', 'pngio.py', 'etc1enc.c'))).hexdigest()[:12]


def _render_key(name, *extra):
    import hashlib
    st = os.stat(render_path(name))
    return hashlib.sha1(repr((RENDER_FILES[name], st.st_size, int(st.st_mtime), FACES.get(name), FIXED_CROPS.get(name),
                              TILE_ZOOM.get(name), TILE_DOWN.get(name), TILE_CUT, TILE_CHIN, _code_key()) + extra).encode()).hexdigest()[:20]


def _split(rgba):
    """RGBA -> (colour RGB, black where fully transparent; mask RGB = alpha in every channel)."""
    rgb, mask = bytearray(len(rgba) // 4 * 3), bytearray(len(rgba) // 4 * 3)
    for c in range(3):
        rgb[c::3] = rgba[c::4]
        mask[c::3] = rgba[3::4]
    return bytes(rgb), bytes(mask)


_OLD_PICTURE = {}


def old_picture(name):
    """(rgba, W, H, scale, dx, dy) of the game's own results picture of a character (iOSRaceResults<Name>_EN,
    colour + mask) and the frame that maps render pixels onto it (match_frame)."""
    import layout_learn
    import ui_tiles
    if name not in _OLD_PICTURE:
        obb = layout_learn.obb()
        stz = obb.read(next(n for n in obb.namelist() if n.endswith('iOSRaceResults%s_EN.stz' % RESULTS_FILES[name])))
        sec = ui_tiles.stz_sections(stz)
        tex, base, imgs = ui_tiles.ptex_images(sec[3])
        aw = tex[0][1]
        rgb, _, _ = ui_tiles.texture_rgb(sec[5], tex[0])
        m, _, _ = ui_tiles.texture_rgb(sec[5], tex[1])
        uv = imgs[0][1]
        W, H = int(round(uv[2] * aw)), int(round(uv[5] * aw))
        rgba = bytearray(W * H * 4)
        for y in range(H):
            for x in range(W):
                o = 3 * (y * aw + x)
                rgba[4 * (y * W + x):4 * (y * W + x) + 4] = rgb[o:o + 3] + m[o + 1:o + 2]
        old_alpha = bytes(rgba[3::4])
        sc, dx, dy, agree = match_frame(name, old_alpha, W, H, game_mask=False)
        _OLD_PICTURE[name] = (bytes(rgba), W, H, sc, dx, dy)
    return _OLD_PICTURE[name]


def old_tile_rgba(name, cell, background=None):
    """RGBA cell x cell tile cut from the game's own results picture (OLD_ART), framed by the same head rule as the
    render tiles: the render's crop (tile_crop, from FACES) mapped onto the old picture with the silhouette match,
    sampled bilinearly (owner, 2026-10-24: old portrait, but zoomed out per the head rule)."""
    rgba, W, H, sc, dx, dy = old_picture(name)
    x0, y0, s = tile_crop(name)
    x0, y0, s = x0 * sc + dx, y0 * sc + dy, s * sc
    out = bytearray(cell * cell * 4)
    for ty in range(cell):
        fy = y0 + (ty + 0.5) * s / cell - 0.5
        iy = int(fy // 1)
        wy = fy - iy
        for tx in range(cell):
            fx = x0 + (tx + 0.5) * s / cell - 0.5
            ix = int(fx // 1)
            wx = fx - ix
            acc = [0.0, 0.0, 0.0, 0.0]
            for yy, wyy in ((iy, 1 - wy), (iy + 1, wy)):
                for xx, wxx in ((ix, 1 - wx), (ix + 1, wx)):
                    if 0 <= xx < W and 0 <= yy < H:
                        wgt = wxx * wyy
                        o = 4 * (yy * W + xx)
                        a = rgba[o + 3] * wgt
                        for ch in range(3):
                            acc[ch] += rgba[o + ch] * a  # alpha-weighted colour
                        acc[3] += a
            o = 4 * (ty * cell + tx)
            if acc[3] > 0:
                out[o:o + 3] = bytes(max(0, min(255, int(round(acc[ch] / acc[3])))) for ch in range(3))
            out[o + 3] = max(0, min(255, int(round(acc[3]))))
    return bytes(out)


def tile_hash(name):
    from sumo_hash import sumo_hash
    return sumo_hash('saartplus_render_tile_%s' % name)


def locked_tile_hash(h):
    """Image hash of the black-silhouette copy of tile image h, shown while the character is locked. The runtime
    derives it the same way (runtime/overrides.cpp, charselect_setup_tiles), so no table is needed."""
    from sumo_hash import sumo_hash
    return sumo_hash('saartplus_render_tile_locked_%08x' % h)


def silhouette(t):
    """RGBA tile -> the same tile with the character filled black (alpha kept; owner, 2026-10-24)."""
    out = bytearray(t)
    for i in range(0, len(out), 4):
        out[i:i + 3] = b'\0\0\0'
    return bytes(out)


def tile_pages(names, background, silhouettes=True):
    """[(colour ETC1, mask ETC1, size, [(image hash, cx, cy)])]: 3 x 3 tiles per page, each composed over the shop's
    per-row tile background (as tools/ui_tiles.compose_tile does), mask = alpha. With silhouettes, every name's
    black-silhouette tile (locked_tile_hash) follows the normal ones, in the same order, so the first len(names)
    records are still the normal tiles (ui_tiles.build_tiles maps them to the economy rows). The runtime swaps a
    locked character's tile for its silhouette (runtime/overrides.cpp, charselect_setup_tiles)."""
    import ui_upscale
    cell, size = CELL * TILE_SCALE, 512 * TILE_SCALE
    items = [(n, False) for n in names] + ([(n, True) for n in names] if silhouettes else [])
    pages = []
    for p0 in range(0, len(items), 9):
        key = _render_key('sonic', tuple((n, _render_key(n), n in OLD_ART, dark) for n, dark in items[p0:p0 + 9]),
                          tuple(background), 'tiles')
        cache = os.path.join(CACHE, 'tiles_%s.bin' % key)
        recs = [(locked_tile_hash(tile_hash(n)) if dark else tile_hash(n), k % 3, k // 3)
                for k, (n, dark) in enumerate(items[p0:p0 + 9])]
        if os.path.exists(cache):
            d = open(cache, 'rb').read()
            pages.append((d[:len(d) // 2], d[len(d) // 2:], size, recs))
            continue
        colour, mask = bytearray(size * size * 3), bytearray(size * size * 3)
        for k, (n, dark) in enumerate(items[p0:p0 + 9]):
            t = old_tile_rgba(n, cell, background) if n in OLD_ART else tile_rgba(n, cell)
            if dark:
                t = silhouette(t)
            ox, oy = (k % 3) * cell, (k // 3) * cell
            for y in range(cell):
                bg = background[y // TILE_SCALE]
                row = bytearray(cell * 3)
                for x in range(cell):
                    r, g, b, a = t[4 * (y * cell + x):4 * (y * cell + x) + 4]
                    al = a / 255
                    row[3 * x:3 * x + 3] = bytes(int(round(v * al + bv * (1 - al))) for v, bv in zip((r, g, b), bg))
                o = 3 * ((oy + y) * size + ox)
                colour[o:o + 3 * cell] = row
                mask[o:o + 3 * cell] = bytes(v for a in t[4 * y * cell + 3:4 * (y + 1) * cell:4] for v in (a, a, a))
        c, m = ui_upscale.etc1_encode(bytes(colour), size, size), ui_upscale.etc1_encode(bytes(mask), size, size)
        os.makedirs(CACHE, exist_ok=True)
        open(cache, 'wb').write(c + m)
        pages.append((c, m, size, recs))
    return pages


def results_images(name, stz_en):
    """(colour ETC1, mask ETC1, atlas size, match agreement) of the new results picture for one character."""
    import struct
    import ui_tiles
    import ui_upscale
    s = ui_tiles.stz_sections(stz_en)
    tex, base, imgs = ui_tiles.ptex_images(s[3])
    if len(imgs) != 1 or len(tex) != 2:
        raise SystemExit('%s: results picture is not one image over two textures' % name)
    aw = tex[0][1]
    m, _, _ = ui_tiles.texture_rgb(s[5], tex[1])
    uv = imgs[0][1]
    W, H = int(round(uv[2] * aw)), int(round(uv[5] * aw))
    old = bytes(m[3 * (y * aw + x) + 1] for y in range(H) for x in range(W))
    sc, dx, dy, agree = match_frame(name, old, W, H)
    k = max(kk for kk in (1, 2, 4) if kk == 1 or (sc * kk <= 1.1 and aw * kk <= 2048))
    key = _render_key(name, 'results', round(sc, 5), round(dx, 2), round(dy, 2), k, aw)
    cache = os.path.join(CACHE, 'results_%s.bin' % key)
    if not os.path.exists(cache):
        pic = results_picture(name, sc, dx, dy, W, H, k)
        size = aw * k
        rgba = bytearray(size * size * 4)
        for y in range(k * H):
            rgba[4 * y * size:4 * (y * size + k * W)] = pic[4 * y * k * W:4 * (y + 1) * k * W]
        rgb, mask = _split(bytes(rgba))
        c, mm = ui_upscale.etc1_encode(rgb, size, size), ui_upscale.etc1_encode(mask, size, size)
        os.makedirs(CACHE, exist_ok=True)
        open(cache, 'wb').write(struct.pack('<I', size) + c + mm)
    d = open(cache, 'rb').read()
    size = struct.unpack_from('<I', d)[0]
    half = (len(d) - 4) // 2
    return d[4:4 + half], d[4 + half:], size, agree


def replace_results_textures(stz, colour, mask, size):
    """A results stz whose picture uses a new size x size colour / mask pair. Same layout as tools/ui_upscale.py
    (proven on the phone): the original two textures stay, the new pair is appended (GPU data at the end of section
    5), and the image record points at it; UVs unchanged. (Resizing the textures in place gave a black results
    screen, 2026-10-24.)"""
    import struct
    import ui_tiles
    s = [bytearray(x) for x in ui_tiles.stz_sections(stz)]
    cpu, gpu = s[3], s[5]
    tex, base, imgs = ui_tiles.ptex_images(cpu)
    ntex, nimg = len(tex), len(imgs)
    entries = b''
    for data in (colour, mask):
        entries += struct.pack('<8I', 0, size, size, tex[0][3], tex[0][4], len(gpu), 0, 0)
        gpu += data
    recs = []
    for k in range(nimg):
        r = bytearray(cpu[base + 56 * k:base + 56 * k + 56])
        if struct.unpack_from('<I', r, 36)[0] == 0:
            struct.pack_into('<I', r, 36, ntex)
        recs.append(bytes(r))
    ptex_size, used = struct.unpack_from('<2I', cpu, 4)
    rest = cpu[ptex_size:]
    body = bytearray(bytes(cpu[:base]) + entries + b''.join(recs) + bytes(cpu[base + 56 * nimg:0x10 + used]))
    used = len(body) - 0x10
    psize = (0x10 + used + 0x3f) & ~0x3f
    body += bytes(psize - len(body))
    struct.pack_into('<2I', body, 4, psize, used)
    struct.pack_into('<2I', body, 0x10, ntex + 2, nimg)
    s[3] = body + rest
    s[5] = gpu
    return ui_tiles.stz_pack(s)

def main(argv):
    if len(argv) == 3 and argv[1] == 'sheet':
        names = list(RENDER_FILES)
        cols = 6
        rows = (len(names) + cols - 1) // cols
        W, H = cols * (CELL + 6), rows * (CELL + 6)
        sheet = bytearray(b'\x30\x34\x36' * (W * H))
        for k, n in enumerate(names):
            t = tile_rgba(n)
            ox, oy = (k % cols) * (CELL + 6), (k // cols) * (CELL + 6)
            for y in range(CELL):
                for x in range(CELL):
                    r, g, b, a = t[4 * (y * CELL + x):4 * (y * CELL + x) + 4]
                    o = 3 * ((oy + y) * W + ox + x)
                    al = a / 255
                    sheet[o:o + 3] = bytes(int(v * al + bgv * (1 - al)) for v, bgv in zip((r, g, b), (60, 66, 70)))
            # tile midline marker (left edge) for the chin check
            for x in range(6):
                sheet[3 * ((oy + CELL // 2) * W + ox + x):3 * ((oy + CELL // 2) * W + ox + x) + 3] = b'\xff\x00\x00'
        pngio.write_png(argv[2], bytes(sheet), W, H)
        print('wrote', argv[2])
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
