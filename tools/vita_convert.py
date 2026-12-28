"""Convert a Vita scene (.mux.svt, resource version 34) into an Android one (.etc.cpu.sao + .etc.gpu.sao, version 39).

A scene's CPU stream is a chain of resource chunks, each followed by its fixup chunk (analysis/p2_resources.md):
  resource chunk: 32-byte header {type, version, size, used (payload bytes), gpu size, gpu used, 0, register flag}
                  + payload
  fixup chunk:    {0x0eb411b1, 0, size, used, 0, 0, 0, 0} + {count, (offset, info) * count}
GPU data follows in chunk order in the GPU stream. Converters re-lay each payload in the version-39 layout and give
the fixups that go with it; types without a converter are reported, not guessed.

usage: python tools/vita_convert.py <vita scene path> <out base>   e.g. racers/aiai/aiai.mux.svt out/AiAi
       (writes <out base>.etc.cpu.sao and .etc.gpu.sao; prints what was converted and what was skipped)
"""
import collections
import re
import os
import math, struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import vita_pack  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..')
ANDROID_VERSION = 39
FIXUP_TYPE = 0x0eb411b1
TEXTURE_TYPE = 0x0c82d1d6


def align(n, a):
    return (n + a - 1) & ~(a - 1)


class Resource:
    """One resource: type, payload (bytes after the 32-byte header), fixups [(offset, info)], GPU bytes, header."""

    def __init__(self, rtype, version, header, payload, fixups, gpu):
        self.type, self.version, self.header, self.payload, self.fixups, self.gpu = \
            rtype, version, header, payload, fixups, gpu

    @property
    def name_hash(self):
        return struct.unpack_from('<I', self.payload, 0)[0] if len(self.payload) >= 4 else 0


def pair_keys(resources):
    """{key: resource} for pairing the same resource across the builds: the name hash (payload word 0), extended by
    the resource's name string (bytes at its first payload pointer) for types whose word 0 is not a unique hash (e.g.
    particle definitions 0454183d start with 0) only where word 0 is not unique. Keys still not unique are dropped."""
    resources = list(resources)
    hashes = collections.Counter(r.name_hash for r in resources)
    out, seen = {}, collections.Counter()
    for r in resources:
        if hashes[r.name_hash] == 1:
            out[r.name_hash] = r
            seen[r.name_hash] += 1
            continue
        name = b''
        for o, i in sorted(r.fixups):
            if i & 3 == 0 and not i >> 4 and o + 4 <= len(r.payload):
                t = struct.unpack_from('<I', r.payload, o)[0]
                if t < len(r.payload):
                    name = r.payload[t:r.payload.find(b'\0', t) if b'\0' in r.payload[t:] else len(r.payload)]
                    break
        k = (r.name_hash, name)
        seen[k] += 1
        out[k] = r
    return {k: r for k, r in out.items() if seen[k] == 1}


def read_scene(cpu, gpu):
    """[Resource] of a scene's CPU/GPU streams (either build)."""
    out = []
    chunks = list(vita_pack.scene_chunks(cpu))
    i = 0
    while i < len(chunks):
        o, t, v, size, gp, gs = chunks[i]
        header = struct.unpack_from('<8I', cpu, o)
        payload = cpu[o + 32:o + 32 + header[3]]  # "used" counts payload bytes
        fixups = []
        if i + 1 < len(chunks) and chunks[i + 1][1] == FIXUP_TYPE:
            fo = chunks[i + 1][0]
            n = struct.unpack_from('<I', cpu, fo + 32)[0]
            fixups = [struct.unpack_from('<2I', cpu, fo + 36 + 8 * k) for k in range(n)]
            fixup_size = chunks[i + 1][3]
            i += 1
        else:
            fixup_size = 0
        res = Resource(t, v, header, payload, fixups, gpu[gp:gp + header[5]] if gs else b'')
        res.fixup_size = fixup_size
        out.append(res)
        i += 1
    return out


def write_scene(resources, cpu_path, gpu_path):
    """Android .etc.cpu.sao/.etc.gpu.sao from converted resources (version 39)."""
    cpu, gpu = bytearray(), bytearray()
    for r in resources:
        payload = bytes(r.payload)
        used = len(payload)
        size = align(32 + used, 32)
        gused = len(r.gpu)
        gsize = align(gused, 32)
        if r.version == r.header[1]:  # unchanged resource: keep its original padding (some carry debug guards)
            size, gsize = max(size, r.header[2]), max(gsize, r.header[4])
        cpu += struct.pack('<8I', r.type, r.version, size, used, gsize, gused, r.header[6], r.header[7])
        cpu += payload + bytes(size - 32 - used)
        fx = struct.pack('<I', len(r.fixups)) + b''.join(struct.pack('<2I', *f) for f in r.fixups)
        fused = 32 + len(fx)
        fsize = align(fused, 32)
        if r.version == r.header[1] and getattr(r, 'fixup_size', 0) >= fsize:
            fsize = r.fixup_size
        cpu += struct.pack('<8I', FIXUP_TYPE, 0, fsize, len(fx), 0, 0, 0, 0) + fx + bytes(fsize - fused)
        gpu += r.gpu + bytes(gsize - gused)
    with open(cpu_path, 'wb') as f:
        f.write(cpu)
    with open(gpu_path, 'wb') as f:
        f.write(gpu)
    return len(cpu), len(gpu)


# ---- textures --------------------------------------------------------------------------------------------------
# Vita payload (v34): 0 hash, 1 -> name (cpu fixup), 3 w, 4 h, 7 mips, 8 cube, 9 GXM format, 13 -> payload (cpu fixup),
#                     16 -> GPU data (gpu fixup); data Morton-swizzled (DXT: 4x4 blocks), cube faces 2 KB aligned.
# Android payload (v39, SlTexture_Platform::Register 0x3569a8): 0 hash, 1 = 1, 2 -> name (+0x40), 3 w, 4 h, 5 depth = 1,
#                     6 engine format, 7 mips, 8 cube, 9 -> payload, 10 = 0xb4000017, 13 -> GPU data, 14 GPU size,
#                     name at +0x40. GPU data: per face, per mip: data + guard (>>>> 0... <<<<, 0x28 - ((size + 8) & 31) bytes).
GXM_FORMATS = {  # GXM base format -> (engine format id, bytes per 4x4 block or per pixel, compressed)
    0x85: (4, 8, True),     # UBC1 -> DXT1 (GL_COMPRESSED_RGB_S3TC_DXT1)
    0x86: (5, 16, True),    # UBC2 -> DXT3
    0x87: (6, 16, True),    # UBC3 -> DXT5
    0x0c: (1, 4, False),    # U8U8U8U8 (RGBA in memory) -> engine 1 = GL_BGRA_EXT: R and B swapped
    0x1b: (1, 8, False),    # F16F16F16F16 (HDR, Monkey Ball's sky cubemap) -> engine 1 BGRA8, clamped to 0..1 (the
                            # same sky on Afterburner is 8-bit on the Vita too)
}


def _spread(n):
    t = [0] * n
    for i in range(n):
        v = 0
        for b in range(12):
            v |= ((i >> b) & 1) << (2 * b)
        t[i] = v
    return t


def unswizzle_level(data, w, h, elem, compressed):
    """Morton order (y in the even bits) -> row-major, of pixels or 4x4 blocks; square or 2:1 power-of-two levels."""
    gw, gh = (max(w // 4, 1), max(h // 4, 1)) if compressed else (w, h)
    out = bytearray(gw * gh * elem)
    if gw == gh:
        sp = _spread(gw)
        for y in range(gh):
            for x in range(gw):
                s = (sp[y] | (sp[x] << 1)) * elem
                d = (y * gw + x) * elem
                out[d:d + elem] = data[s:s + elem]
        return bytes(out)
    # rectangular: Morton over the square part, squares stacked along the long axis (GXM layout for w != h)
    side = min(gw, gh)
    sp = _spread(side)
    per = side * side * elem
    for y in range(gh):
        for x in range(gw):
            tile = (x // side) if gw > gh else (y // side)
            lx, ly = x % side, y % side
            s = tile * per + (sp[ly] | (sp[lx] << 1)) * elem
            d = (y * gw + x) * elem
            out[d:d + elem] = data[s:s + elem]
    return bytes(out)


def level_size(w, h, elem, compressed):
    return (max(w // 4, 1) * max(h // 4, 1) if compressed else w * h) * elem


def guard(size):
    """The exporter's guard after each mip: '>>>>', zeros, '<<<<' (GetDataGuardSize 0x35695c skips it)."""
    n = 0x28 - ((size + 8) & 31)
    return b'>>>>' + bytes(n - 8) + b'<<<<'



def _dxt_colours(c0, c1, four):
    def rgb(c):
        return (((c >> 11) & 31) * 255 // 31, ((c >> 5) & 63) * 255 // 63, (c & 31) * 255 // 31)
    a, b = rgb(c0), rgb(c1)
    if four or c0 > c1:
        return [a + (255,), b + (255,), tuple((2 * x + y) // 3 for x, y in zip(a, b)) + (255,),
                tuple((x + 2 * y) // 3 for x, y in zip(a, b)) + (255,)]
    return [a + (255,), b + (255,), tuple((x + y) // 2 for x, y in zip(a, b)) + (255,), (0, 0, 0, 0)]


def dxt1_has_alpha(data):
    """True if any DXT1 block (any order: a block is self-contained) is in 3-colour mode and uses index 3 (transparent)."""
    for o in range(0, len(data) - 7, 8):
        c0, c1, idx = struct.unpack_from('<HHI', data, o)
        if c0 <= c1 and any((idx >> (2 * k)) & 3 == 3 for k in range(16)):
            return True
    return False


def dxt5_is_nm(data, blocks=256):
    """A DXT5 level in the Vita normal-map layout: red at 255 and blue at 0 in every sampled block."""
    n = len(data) // 16
    for b in range(0, n, max(1, n // blocks)):
        px = decode_dxt(data[16 * b:16 * b + 16], 4, 4, 0x87)
        if any(px[i] < 240 or px[i + 2] > 16 for i in range(0, 64, 4)):
            return False
    return n > 0


def nm_to_bgra(rgba):
    """Decoded Vita normal-map texels (x = alpha, y = green) -> BGRA8 RGB normals (B = z, G = y, R = x, A = 255)."""
    out = bytearray(len(rgba))
    for i in range(0, len(rgba), 4):
        x, y = rgba[i + 3], rgba[i + 1]
        nx, ny = x / 127.5 - 1, y / 127.5 - 1
        nz = math.sqrt(max(0.0, 1 - nx * nx - ny * ny))
        out[i], out[i + 1], out[i + 2], out[i + 3] = int(round((nz + 1) * 127.5)), y, x, 255
    return bytes(out)


def decode_dxt(data, w, h, kind):
    """DXT1 (kind 0x85) / DXT5 (0x87) linear blocks -> RGBA bytes."""
    import native  # (the same bytes from C, tools/native.py; None = the loop below)
    return (native.dxt(data, w, h, kind == 0x87) if kind in (0x85, 0x87) else None) or decode_dxt_py(data, w, h, kind)


def decode_dxt_py(data, w, h, kind):
    out = bytearray(w * h * 4)
    bs = 8 if kind == 0x85 else 16
    bw = (w + 3) // 4
    for by in range((h + 3) // 4):
        for bx in range(bw):
            o = (by * bw + bx) * bs
            alpha = None
            if kind == 0x87:
                a0, a1 = data[o], data[o + 1]
                bits = int.from_bytes(data[o + 2:o + 8], 'little')
                pal = [a0, a1] + ([((7 - k) * a0 + k * a1) // 7 for k in range(1, 7)] if a0 > a1 else
                                  [((5 - k) * a0 + k * a1) // 5 for k in range(1, 5)] + [0, 255])
                alpha = [pal[(bits >> (3 * k)) & 7] for k in range(16)]
                o += 8
            c0, c1, idx = struct.unpack_from('<HHI', data, o)
            cols = _dxt_colours(c0, c1, kind == 0x87)
            for k in range(16):
                x, y = bx * 4 + k % 4, by * 4 + k // 4
                if x < w and y < h:
                    px = list(cols[(idx >> (2 * k)) & 3])
                    if alpha is not None:
                        px[3] = alpha[k]
                    out[4 * (y * w + x):4 * (y * w + x) + 4] = bytes(px)
    return bytes(out)


def full_cube_chain(r):
    """A Vita cubemap without its full mip chain -> (BGRA8 GPU bytes with every level + guards, mip count). GLES2 treats
    a mipmapped cube with missing levels as incomplete (samples black); every Android cubemap has the full chain
    (38 of 38), the Vita ones often not (the racers' city_ref2/ristar reflection cubes have 1: black racers on Monkey
    Ball, 2026-10-21). Level 0 is decoded (RGBA8, half float clamped, DXT1/5) and box-filtered down to 1x1."""
    p = r.payload
    w32 = struct.unpack_from('<17I', p, 0)
    wdt, hgt, mips, gxm = w32[3], w32[4], w32[7], w32[9]
    base = gxm >> 24
    fmt, elem, comp = GXM_FORMATS[base]
    chain = sum(level_size(max(wdt >> m, 1), max(hgt >> m, 1), elem, comp) for m in range(mips))
    stride = align(chain, 0x800)
    n0 = level_size(wdt, hgt, elem, comp)
    full = max(wdt, hgt).bit_length()
    gpu = bytearray()
    faces = []
    for face in range(6):
        raw = unswizzle_level(r.gpu[face * stride:face * stride + n0], wdt, hgt, elem, comp)
        if base == 0x0c:
            rgba = raw
        elif base == 0x1b:
            rgba = bytes(max(0, min(255, int(round(x * 255)))) if x == x else 0
                         for x in struct.unpack('<%de' % (len(raw) // 2), raw))
        elif base in (0x85, 0x87):
            rgba = decode_dxt(raw, wdt, hgt, base)
        else:
            raise NotImplementedError('cube mip chain for GXM base %#x' % base)
        faces.append(rgba)
    for rgba in faces:
        lw, lh, cur = wdt, hgt, rgba
        for m in range(full):
            b = bytearray(len(cur))
            b[0::4], b[1::4], b[2::4], b[3::4] = cur[2::4], cur[1::4], cur[0::4], cur[3::4]
            gpu += bytes(b) + guard(len(b))
            if lw == 1 and lh == 1:
                break
            nw, nh = max(lw // 2, 1), max(lh // 2, 1)
            nxt = bytearray(nw * nh * 4)
            for y in range(nh):
                for x in range(nw):
                    for c in range(4):
                        acc = 0
                        for dy in (0, 1):
                            for dx in (0, 1):
                                sx, sy = min(2 * x + dx, lw - 1), min(2 * y + dy, lh - 1)
                                acc += cur[4 * (sy * lw + sx) + c]
                        nxt[4 * (y * nw + x) + c] = (acc + 2) // 4
            lw, lh, cur = nw, nh, bytes(nxt)
    return bytes(gpu), full


# Vita lightmap brightness -> mobile lightmap brightness (0-255, the level shaders draw albedo * lightmap * 2). The
# Vita lightmaps hold direct light only (bounce light came from GI volumes / stage lights at run time); mobile re-baked
# its lightmaps (other atlas layouts) with the dark end lifted 4-6x and highlights kept (0.8-1.0x). Medians of mobile's
# lightmap brightness at the Vita's brightness quantiles, pooled over 9 shared tracks (goldenaxe, jetsetradio, shinobi,
# starlightcarnival, panzerdragoon, skysanctuary, classic_c, outrun, afterburner), made monotonic.
# tools/tests/lightmap_curve_check.py
LIGHTMAP_CURVE = [(0, 25), (6, 28), (10, 38), (16, 46), (20, 53), (28, 64), (40, 75), (56, 84), (80, 90), (112, 94),
                  (144, 104), (176, 130), (208, 174), (240, 199), (255, 210)]


def lightmap_curve(v):
    for (x0, y0), (x1, y1) in zip(LIGHTMAP_CURVE, LIGHTMAP_CURVE[1:]):
        if v <= x1:
            return y0 + (y1 - y0) * (v - x0) / (x1 - x0)
    return LIGHTMAP_CURVE[-1][1]


# {lightmap name (bytes, e.g. b'samba_LightMap_0'): f(unswizzled DXT5 level 0, width) -> level}: run-time lights baked
# in before the curve (tools/lightbake.py, set by tools/saartplus_build.py)
LIGHTMAP_PATCHES = {}


def lift_lightmap_dxt5(lvl):
    """LIGHTMAP_CURVE on the two endpoint colours of every DXT5 block (the colour block of DXT5 is always 4-colour,
    so the interpolated texels follow): each endpoint scaled by curve(L) / L (L = mean of R, G, B: hue kept); a
    near-black endpoint becomes grey curve(L)."""
    out = bytearray(lvl)
    for o in range(8, len(out), 16):
        for e in (o, o + 2):
            c = out[e] | out[e + 1] << 8
            rgb = [((c >> 11) & 31) * 255 / 31, ((c >> 5) & 63) * 255 / 63, (c & 31) * 255 / 31]
            L = sum(rgb) / 3
            rgb = [x * lightmap_curve(L) / L for x in rgb] if L >= 4 else [lightmap_curve(L)] * 3
            r_, g_, b_ = (min(255.0, x) for x in rgb)
            c = (int(round(r_ * 31 / 255)) << 11) | (int(round(g_ * 63 / 255)) << 5) | int(round(b_ * 31 / 255))
            out[e], out[e + 1] = c & 0xff, c >> 8
    return bytes(out)


def _float_mips(rgba, w, h, levels):
    """[level0, ...] of RGBA float lists, box-filtered."""
    out, cur, lw, lh = [rgba], rgba, w, h
    for _ in range(1, levels):
        nw, nh = max(lw // 2, 1), max(lh // 2, 1)
        nxt = [0.0] * (nw * nh * 4)
        for y in range(nh):
            for x in range(nw):
                for c in range(4):
                    acc = 0.0
                    for dy in (0, 1):
                        for dx in (0, 1):
                            sx, sy = min(2 * x + dx, lw - 1), min(2 * y + dy, lh - 1)
                            acc += cur[4 * (sy * lw + sx) + c]
                    nxt[4 * (y * nw + x) + c] = acc / 4
        out.append(nxt)
        cur, lw, lh = nxt, nw, nh
    return out


def _f16_bgra(rgba):
    o = [0.0] * len(rgba)
    o[0::4], o[1::4], o[2::4], o[3::4] = rgba[2::4], rgba[1::4], rgba[0::4], rgba[3::4]
    return struct.pack('<%de' % len(o), *[0.0 if x != x else max(-60000.0, min(x, 60000.0)) for x in o])


def hdr_cube_chain(r):
    """A Vita F16 cubemap -> (half-float BGRA GPU bytes with the full mip chain + guards, mip count), engine format 13
    (owner, 2026-10-25: HDR reflection maps). Colour = min(x, 1) + HDR_TAIL * max(0, x - 1), as the HDR skies without
    a reference shot; mips box-filtered from level 0."""
    p = r.payload
    w32 = struct.unpack_from('<17I', p, 0)
    wdt, hgt, mips = w32[3], w32[4], w32[7]
    chain = sum(level_size(max(wdt >> m, 1), max(hgt >> m, 1), 8, False) for m in range(mips))
    stride = align(chain, 0x800)
    n0 = level_size(wdt, hgt, 8, False)
    full = max(wdt, hgt).bit_length()
    gpu = bytearray()
    for face in range(6):
        raw = unswizzle_level(r.gpu[face * stride:face * stride + n0], wdt, hgt, 8, False)
        h = struct.unpack('<%de' % (len(raw) // 2), raw)
        v = [x if i % 4 == 3 else (min(max(0.0, x), 1.0) + HDR_TAIL * max(0.0, x - 1)) for i, x in enumerate(h)]
        lw, lh = wdt, hgt
        for m, lvl in enumerate(_float_mips(v, wdt, hgt, full)):
            b = _f16_bgra(lvl)
            gpu += b + guard(len(b))
    return bytes(gpu), full


# Sun boost (owner, 2026-10-25: "boost the sun value above white") for skies that are 8-bit on the Vita: the sun is
# the brightest spot of the blurred picture (wrapping in u); if it reaches SUN_MIN, the colour inside a soft circle of
# SUN_RADIUS (fraction of the width) around it is multiplied by 1 + SUN_BOOST * falloff * smoothstep(0.8, 1, luma),
# so the sun's core goes up to ~(1 + SUN_BOOST) x white for the game's tone map while clouds elsewhere stay. Output:
# half-float BGRA (engine format 13) with a full mip chain. {name substring}
SUN_SKIES = (b'levels/monkeyball/sourceimages/sky_diff', b'levels/classic_b/sourceimages/sky_diff',
             b'levels/classic_d/sourceimages/skydome_diff', b'levels/houseofthedead/sourceimages/sky_diff',
             b'levels/skiesofarcadia/sourceimages/sky_diff', b'levels/samba/sourceimages/sky_diff',
             b'levels/allstarfinale/sourceimages/sky_distant_diff', b'levels/goldenaxe/sourceimages/sky_diff',
             b'levels/jetsetradio/sourceimages/sky_diff', b'levels/panzerdragoon/sourceimages/panzersky_diff',
             b'levels/nights/sourceimages/nights_sky_diff')  # burningrangers' dome: no sun (brightest at a corner)
SUN_BOOST, SUN_RADIUS, SUN_MIN = 3.0, 0.06, 0.9
SUN_REPORT = {}


def sun_boost(rgba, w, h, name):
    """rgba: floats 0..1 (RGBA) -> boosted floats, or None if the sky has no clear sun."""
    step = max(1, w // 128)
    best, bx, by = -1.0, 0, 0
    rad = max(1, w // 128)
    for y in range(0, h, step):
        for x in range(0, w, step):
            acc, n = 0.0, 0
            for dy in range(-rad, rad + 1, max(1, rad)):
                for dx in range(-rad, rad + 1, max(1, rad)):
                    xx, yy = (x + dx) % w, min(max(y + dy, 0), h - 1)
                    o = 4 * (yy * w + xx)
                    acc += 0.299 * rgba[o] + 0.587 * rgba[o + 1] + 0.114 * rgba[o + 2]
                    n += 1
            if acc / n > best:
                best, bx, by = acc / n, x, y
    SUN_REPORT[name] = (best, bx / w, by / h)
    if best < SUN_MIN:
        return None
    R = SUN_RADIUS * w
    out = list(rgba)
    for y in range(max(0, int(by - 3 * R)), min(h, int(by + 3 * R) + 1)):
        for x0 in range(int(bx - 3 * R), int(bx + 3 * R) + 1):
            x = x0 % w
            d2 = ((x0 - bx) ** 2 + (y - by) ** 2) / (R * R)
            fall = math.exp(-d2)
            o = 4 * (y * w + x)
            L = 0.299 * rgba[o] + 0.587 * rgba[o + 1] + 0.114 * rgba[o + 2]
            t = min(1.0, max(0.0, (L - 0.8) / 0.2))
            g = 1 + SUN_BOOST * fall * t * t * (3 - 2 * t)
            for c in range(3):
                out[o + c] = rgba[o + c] * g
    return out


# HDR sky textures (F16) that the Vita shows exposed: {name substring: k}, colour -> 1 - e^(-k x) instead of a clamp.
# Afterburner's sky_diff (values up to 171) came out deep navy (capture 4513 sky top 15/40/158) against the owner's
# Vita screenshot (28/91/189); k = 2.2 fits that (30/73/193).
HDR_EXPOSURE = {b'levels/afterburner/sourceimages/sky_diff': 2.2}
# HDR prototype (owner, 2026-10-25, "HDR option 1", Afterburner first): these F16 textures stay half-float (engine
# format 13 = BGRA + HALF_FLOAT_OES, the engine's own table at ELF 0x828134; runtime/gles_host.cpp uploads it as RGBA).
# Colour -> 1 - e^(-k x) + HDR_TAIL * max(0, x - 1): the HDR_EXPOSURE look below 1, while the sun and bright clouds
# (up to 171 in Afterburner's sky) keep rising for the game's tone map. With the runtime HDR target off the 8-bit scene
# texture clips them as before. {name substring: k}
# k = None (no Vita reference shot yet): the clamped look below 1 is kept (colour = min(x, 1) + tail), only the range
# above 1 is added. Owner, 2026-10-25: "tone map the others".
# k < 0: gamma -k on the range below 1 (owner, 2026-11-18: skies "too deep and saturated ... not realistic"; these F16 skies
# are linear - the PC copies decoded match the reference video only with gamma 2.2, as Shinobi's season skies), tail as before.
HDR_TEXTURES = {b'levels/afterburner/sourceimages/sky_diff': 2.2,
                b'levels/billyhatcher/sourceimages/skyblizzard_diff': -2.2,
                b'levels/outrun/sourceimages/skyblue_diff': -2.2,
                b'levels/seasidehill2/sourceimages/skyblue_diff': None,  # gamma 2.2 turned it cyan (red ~0: owner, 2026-11-19, capture 2231)
                b'levels/shinobi/sourceimages/sky_spring_diff': -2.2,
                b'levels/skysanctuary/sourceimages/sky_diff': -2.2}
HDR_TAIL = 0.12
# Cloud roll-off on an HDR sky (owner, 2026-11-19: Ocean View's distant clouds "too bright, losing detail"): the sky material
# multiplies by 8 / 8 / 12 (the Vita's own, for its tone mapper), the clouds' tops reach red 0.13 - 0.57 (top 1 %; x 8 = 1 - 4.6)
# and flatten to white. Red marks the clouds (the blue sky has almost none): above the knee it eases toward knee + span
# (knee + span x (1 - e^(-(r - knee) / span))), the pixel's three channels scaled together (hue kept). {name substring: (knee, span)}
# A third value 'max': the pixel's brightest channel instead of red (Sky Sanctuary, owner 2026-11-28: "skybox is blown out",
# option 2 - soften the brightest parts; capture 12804: the sky material x 6, its blue sky at texture 0.47 - 0.66 blue after
# the gamma (scene ~4) and its clouds no brighter in blue - only in red - so red cannot single them out there; from 0.2 the
# values ease toward 0.5: the sky about 20 - 35 % down, the brightest ~50 %, their order kept).
HDR_CLOUD_ROLLOFF = {b'levels/seasidehill2/sourceimages/skyblue_diff': (0.08, 0.08),
                     }  # (Sky Sanctuary's (0.2, 0.25, 'max') out 2026-12-21: its sky at the PC's own exposure, COLOUR_SCALE)
# Sky grade (gain, pull toward grey) on an HDR sky after the curve: Afterburner (owner, 2026-12-05: the sky "a much deeper /
# saturated blue in our build", the sea's colour "doesnt look natural"). Measured: our clear sky (taps 11515 / 11535) median
# 16-19 60-67 175-180, saturation 0.90; the PC clip's (6 frames) 41-77 91-155 185-235, saturation 0.63-0.78. The PC's own
# sky_diff is as deep (clear texels 0.002 0.014 0.044) and its material gFogMul is 0 (no fog on the sky): its lighter sky
# comes from its post (an exposure ~2.75x ours - ToneMapper key 0.55 vs the Vita's 0.2 - with our lighting boosted instead),
# not readable here. Solved through the Vita curve for the clip's median: x 2.1, 27 % toward the texel's luminance ->
# 48 94 201 (clip 44 101 196).
HDR_SKY_GRADE = {b'levels/afterburner/sourceimages/sky_diff': (2.1, 0.27)}
HALF_FLOAT_FORMAT = 13


# Water ripple maps blurred (wrapping, they tile; colour channels = the ripple normal, alpha kept): the Vita's 128 x 128
# maps are grainy, and with the mobile water shader the grain read as a fine speckle over the whole water instead of
# the console footage's broad soft swells (owner, 2026-10-27: "Wave size" up to 3x barely changed it). Value = passes of
# a 3 x 3 box filter (2 ~ a Gaussian of 1.2 px). Mobile's own smoother maps were too flat (2026-10-22).
WATER_NORMAL_SMOOTH = {b'normal_speckle_and_noise.tga': 1, b'water_normal_with_noise_in_alpha.tga': 1}  # 1 pass: grain 24.9 -> 9.3 (2: 5.9, about mobile's flat maps)


def _smooth_bgra(lvl, w, h, passes):
    px = list(lvl)
    for _ in range(passes):
        out = px[:]
        for y in range(h):
            for x in range(w):
                for c in range(3):
                    acc = 0
                    for dy in (-1, 0, 1):
                        row = ((y + dy) % h) * w
                        for dx in (-1, 0, 1):
                            acc += px[4 * (row + (x + dx) % w) + c]
                    out[4 * (y * w + x) + c] = (acc + 4) // 9
        px = out
    return bytes(px)


def convert_texture(r):
    p = r.payload
    w32 = struct.unpack_from('<17I', p, 0)
    h_, wdt, hgt, mips, cube, gxm = w32[0], w32[3], w32[4], w32[7], w32[8], w32[9]
    name = p[w32[1]:p.index(b'\0', w32[1])]
    base = gxm >> 24
    if base not in GXM_FORMATS:
        raise NotImplementedError('GXM texture format 0x%08x' % gxm)
    fmt, elem, comp = GXM_FORMATS[base]
    if cube and base == 0x1b:  # HDR reflection map: half-float, full chain
        gpu, mips = hdr_cube_chain(r)
        out = bytearray(0x40)
        struct.pack_into('<16I', out, 0, h_, 1, 0x40, wdt, hgt, 1, HALF_FLOAT_FORMAT, mips, cube, 0, 0xb4000017, 0, 0, 0,
                         len(gpu), 0)
        out += name + b'\0'
        return Resource(TEXTURE_TYPE, ANDROID_VERSION, r.header, bytes(out), [(0x8, 0), (0x24, 0), (0x34, 0x10)], gpu)
    if not cube and base in (0x0c, 0x85, 0x87) and any(k in name for k in SUN_SKIES):
        n0 = level_size(wdt, hgt, elem, comp)
        lvl = unswizzle_level(r.gpu[:n0], wdt, hgt, elem, comp)
        rgba8 = lvl if base == 0x0c else decode_dxt(lvl, wdt, hgt, base)
        boosted = sun_boost([b / 255.0 for b in rgba8], wdt, hgt, name)
        if boosted is not None:
            full = max(wdt, hgt).bit_length()
            gpu = b''.join(b + guard(len(b)) for b in map(_f16_bgra, _float_mips(boosted, wdt, hgt, full)))
            out = bytearray(0x40)
            struct.pack_into('<16I', out, 0, h_, 1, 0x40, wdt, hgt, 1, HALF_FLOAT_FORMAT, full, 0, 0, 0xb4000017, 0, 0,
                             0, len(gpu), 0)
            out += name + b'\0'
            return Resource(TEXTURE_TYPE, ANDROID_VERSION, r.header, bytes(out), [(0x8, 0), (0x24, 0), (0x34, 0x10)], gpu)
    if cube and mips != max(wdt, hgt).bit_length():
        gpu, mips = full_cube_chain(r)
        depth = 1
        out = bytearray(0x40)
        struct.pack_into('<16I', out, 0, h_, 1, 0x40, wdt, hgt, depth, 1, mips, cube, 0, 0xb4000017, 0, 0, 0, len(gpu), 0)
        out += name + b'\0'
        return Resource(TEXTURE_TYPE, ANDROID_VERSION, r.header, bytes(out), [(0x8, 0), (0x24, 0), (0x34, 0x10)], gpu)
    faces = 6 if cube else 1
    chain = sum(level_size(max(wdt >> m, 1), max(hgt >> m, 1), elem, comp) for m in range(mips))
    # DXT1 with punch-through alpha (leaves, bushes): engine format 4 is GL_COMPRESSED_RGB_S3TC_DXT1, which drops it
    # (black around Monkey Ball's leaves, 2026-10-21); such textures become BGRA8 (engine 1, as the mobile game's own
    # alpha-tested foliage). tools/tests/texture_alpha_check.py
    to_bgra = base == 0x85 and not cube and dxt1_has_alpha(r.gpu[:chain])
    # Vita normal maps are DXT5 "nm" (x in alpha, y in green, red 255, blue 0); the mobile shaders read RGB normals
    # (Android's flat normal is BGRA fe 7f 7f ff). Read as RGB they pointed sideways and lambert-lit stone came out
    # black (Monkey Ball's arches, 2026-10-21). Rebuilt as BGRA8 RGB normals, z reconstructed.
    # tools/tests/normal_map_check.py
    to_normal = base == 0x87 and not cube and b'_norm' in name and dxt5_is_nm(r.gpu[:level_size(wdt, hgt, 16, True)])
    if to_bgra or to_normal:
        fmt = 1
    hdr_key = next((key for key in HDR_TEXTURES if key in name), None) if base == 0x1b and not cube else None
    hdr_k = HDR_TEXTURES[hdr_key] if hdr_key else None
    if hdr_key:
        fmt = HALF_FLOAT_FORMAT
    lightmap = base == 0x87 and not cube and re.search(rb'_LightMap_\d+$', name) is not None
    stride = align(chain, 0x800) if cube else chain
    gpu = bytearray()
    for face in range(faces):
        pos = face * stride
        for m in range(mips):
            lw, lh = max(wdt >> m, 1), max(hgt >> m, 1)
            n = level_size(lw, lh, elem, comp)
            lvl = unswizzle_level(r.gpu[pos:pos + n], lw, lh, elem, comp)
            if lightmap and m == 0 and name in LIGHTMAP_PATCHES:
                lvl = LIGHTMAP_PATCHES[name](lvl, lw)
            if lightmap:
                lvl = lift_lightmap_dxt5(lvl)
            if to_normal:
                lvl = nm_to_bgra(decode_dxt(lvl, lw, lh, 0x87))
            elif to_bgra:
                q = decode_dxt(lvl, lw, lh, 0x85)
                b = bytearray(q)
                b[0::4], b[2::4] = q[2::4], q[0::4]
                lvl = bytes(b)
            elif base == 0x0c:  # RGBA -> BGRA
                b = bytearray(lvl)
                b[0::4], b[2::4] = lvl[2::4], lvl[0::4]
                lvl = bytes(b)
            elif hdr_key:  # half-float RGBA -> half-float BGRA, HDR range kept
                h = struct.unpack('<%de' % (len(lvl) // 2), lvl)
                low = ((lambda x: min(x, 1.0) ** (1.0 / -hdr_k)) if hdr_k and hdr_k < 0 else
                       (lambda x: 1 - math.exp(-hdr_k * x)) if hdr_k else (lambda x: min(x, 1.0)))
                q = [x if i % 4 == 3 else (low(max(0.0, x)) + HDR_TAIL * max(0.0, x - 1)) for i, x in enumerate(h)]
                q = [0.0 if x != x else min(x, 60000.0) for x in q]
                ro = next((v for key, v in HDR_CLOUD_ROLLOFF.items() if key in name), None)
                if ro:
                    kn, sp = ro[0], ro[1]
                    use_max = len(ro) > 2 and ro[2] == 'max'
                    for i in range(0, len(q) - 3, 4):
                        rr = max(q[i], q[i + 1], q[i + 2]) if use_max else q[i]
                        if rr > kn:
                            f = (kn + sp * (1 - math.exp(-(rr - kn) / sp))) / rr
                            q[i], q[i + 1], q[i + 2] = q[i] * f, q[i + 1] * f, q[i + 2] * f
                sg = next((v for key, v in HDR_SKY_GRADE.items() if key in name), None)
                if sg:
                    gn, ds = sg
                    # (faded out on the bright texels - owner, 2026-12-08, recording 22-02-19 frames 1399-1585 against PC 6608-6813: "Our
                    # sky stays too white over a wide range ... the peak white seems to increase/decrease whether the 'sun spot' is right in
                    # your face": the x2.1 also raised the sun's halo, which clipped (210 210 210 against the PC's 136 195 249) and flooded the
                    # bloom. Full lift below the clear sky (this texture's median luminance), x 1 by ~8 x it; the grey pull the same)
                    lus = sorted(0.2126 * q[i] + 0.7152 * q[i + 1] + 0.0722 * q[i + 2] for i in range(0, len(q) - 3, 4 * 7))
                    # (2 x the median, 4th power - 2026-12-08, capture 3482: the sky by the sun still 0.92 1.36 2.47 linear, clipped; the
                    # 4 x / square fade still gave 2 - 3 x-median texels most of the lift)
                    knee = 2.0 * max(lus[len(lus) // 2], 1e-4) if lus else 1.0
                    for i in range(0, len(q) - 3, 4):
                        lu = 0.2126 * q[i] + 0.7152 * q[i + 1] + 0.0722 * q[i + 2]
                        f = 1.0 / (1.0 + (lu / knee) ** 4)
                        g, d2 = 1.0 + (gn - 1.0) * f, ds * f
                        q[i], q[i + 1], q[i + 2] = (min(g * ((1 - d2) * q[i + c] + d2 * lu), 60000.0) for c in range(3))
                o = [0.0] * len(q)
                o[0::4], o[1::4], o[2::4], o[3::4] = q[2::4], q[1::4], q[0::4], q[3::4]
                lvl = struct.pack('<%de' % len(o), *o)
            elif base == 0x1b:  # half-float RGBA -> BGRA8
                h = struct.unpack('<%de' % (len(lvl) // 2), lvl)
                k = next((v for key, v in HDR_EXPOSURE.items() if key in name), None)
                if k:  # colour channels through 1 - e^(-k x), alpha as is
                    h = [x if i % 4 == 3 else (1 - math.exp(-k * max(0.0, x))) for i, x in enumerate(h)]
                q = bytes(max(0, min(255, int(round(x * 255)))) if x == x else 0 for x in h)
                b = bytearray(len(q))
                b[0::4], b[1::4], b[2::4], b[3::4] = q[2::4], q[1::4], q[0::4], q[3::4]
                lvl = bytes(b)
            wsm = next((v for k, v in WATER_NORMAL_SMOOTH.items() if k in name), 0)
            if wsm and len(lvl) == lw * lh * 4 and min(lw, lh) >= 4:
                lvl = _smooth_bgra(lvl, lw, lh, wsm)
            gpu += lvl + guard(len(lvl))
            pos += n
    # colour-grading lookup tables: Android stores depth = width (16x16 "x16"); every other texture has depth 1
    depth = wdt if b'colourgrading' in name else 1
    out = bytearray(0x40)
    struct.pack_into('<16I', out, 0, h_, 1, 0x40, wdt, hgt, depth, fmt, mips, cube, 0, 0xb4000017, 0, 0, 0, len(gpu), 0)
    out += name + b'\0'
    fixups = [(0x8, 0), (0x24, 0), (0x34, 0x10)]
    return Resource(TEXTURE_TYPE, ANDROID_VERSION, r.header, bytes(out), fixups, bytes(gpu))


CONVERTERS = {TEXTURE_TYPE: convert_texture}


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 1
    streams = vita_pack.mux_streams(vita_pack.read_file(os.path.join(ROOT, 'vita_data'), argv[1]))
    res = read_scene(streams[0], streams[1])
    out, done, skipped = [], collections.Counter(), collections.Counter()
    for r in res:
        conv = CONVERTERS.get(r.type)
        if not conv:
            skipped['%08x' % r.type] += 1
            continue
        out.append(conv(r))
        done['%08x' % r.type] += 1
    os.makedirs(os.path.dirname(argv[2]) or '.', exist_ok=True)
    n_cpu, n_gpu = write_scene(out, argv[2] + '.etc.cpu.sao', argv[2] + '.etc.gpu.sao')
    print('converted:', dict(done), '| no converter yet:', dict(skipped))
    print('wrote %s.etc.cpu.sao (%d bytes), .etc.gpu.sao (%d bytes)' % (argv[2], n_cpu, n_gpu))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))


# ---- payload builder: blocks with symbolic pointers, laid out in order, fixups generated --------------------------
class Builder:
    """Words: int (value), ('p', block id, offset), ('g', gpu offset), ('r', info, hash), ('n',)."""

    def __init__(self):
        self.blocks = []  # (id, [words], raw bytes or None)
        self.alignment = {}  # block id -> alignment (default 4)
        self.restride = {}  # block id -> (old element size, new element size): pointers into it are rescaled

    def add(self, bid, words=None, raw=None, alignment=4):
        self.blocks.append((bid, words, raw))
        if alignment != 4:
            self.alignment[bid] = alignment

    alignment = None

    def build(self):
        pos, at = 0, {}
        aligns = self.alignment or {}
        for k, (bid, words, raw) in enumerate(self.blocks):
            pos = align(pos, aligns.get(bid, 4))
            at[bid] = pos
            n = len(raw) if raw is not None else 4 * len(words)
            pos += n if k == len(self.blocks) - 1 else align(n, 4)  # last block unpadded (payloads may end mid-word)
        out, fix = bytearray(pos), []
        for bid, words, raw in self.blocks:
            b = at[bid]
            if raw is not None:
                out[b:b + len(raw)] = raw
                continue
            for k, w in enumerate(words):
                o = b + 4 * k
                if isinstance(w, int):
                    v = w
                elif w[0] == 'p':
                    off = w[2]
                    if w[1] in self.restride:
                        a, b2 = self.restride[w[1]]
                        off = off // a * b2 + off % a
                    v = at[w[1]] + off
                    fix.append((o, 0))
                elif w[0] == 'g':
                    v = w[1]
                    fix.append((o, 0x10))
                elif w[0] == 'r':
                    v = w[2]
                    fix.append((o, w[1]))
                else:  # null
                    v = 0
                    fix.append((o, 1))
                struct.pack_into('<I', out, o, v & 0xffffffff)
        return bytes(out), sorted(fix)


class VitaPayload:
    """A Vita payload as blocks (cut at pointer targets) with typed words."""

    def __init__(self, r):
        self.r, self.p = r, r.payload + bytes(-len(r.payload) % 4)  # whole words (a few payloads end mid-word)
        n = len(self.p) // 4
        self.w = list(struct.unpack_from('<%dI' % n, self.p))
        self.fix = {o: i for o, i in r.fixups}
        t = {0}
        for o, i in r.fixups:
            if i & 3 == 0 and not i >> 4:
                t.add(self.w[o // 4])
        self.starts = sorted(x for x in t if x < len(self.p))
        self.end = {s: (self.starts[k + 1] if k + 1 < len(self.starts) else len(self.p)) for k, s in enumerate(self.starts)}

    merged = ()  # (start, end) ranges rewritten as one block: pointers into them resolve to the range start

    def merge(self, start, length):
        self.merged = tuple(self.merged) + ((start, start + length),)

    def block_of(self, off):
        for a, b in self.merged:
            if a <= off < b:
                return a
        k = max(i for i, s in enumerate(self.starts) if s <= off)
        return self.starts[k]

    def inside_merged(self, s):
        return any(a < s < b for a, b in self.merged)

    def word(self, off):
        """Typed word at payload offset off (builder form; pointers name the Vita block start as id)."""
        i = self.fix.get(off)
        v = self.w[off // 4]
        if i is None:
            return v
        if i & 3 == 1:
            return ('n',)
        if i & 3 >= 2:
            return ('r', i, v)
        if i >> 4:
            return ('g', v)
        b = self.block_of(v)
        return ('p', b, v - b)

    def words(self, start, n=None):
        e = self.end[start] if n is None else start + 4 * n
        return [self.word(o) for o in range(start, e, 4)]


# ---- models (031912ca): analysis/p2_resources.md "Models" -----------------------------------------------------------
MODEL_TYPE = 0x031912ca
HALF_TYPE, FLOAT_TYPE, SHORT_NORM_TYPE = 4, 5, 3
TYPE_SIZE = {0: 1, 1: 2, 2: 1, 3: 2, 4: 2, 5: 4, 6: 4, 7: 1, 8: 1}


def _half(h):
    return struct.unpack('<e', struct.pack('<H', h))[0]


CHARACTER_STATS = collections.Counter()


def convert_model(r, drop_tangents=True, character=False):
    """Tangents/binormals (usage 4/5) are dropped like the mobile exporter did: of 1,819 Android models only 2 declare
    tangents, and the CPU skinning path takes position + normal only.
    character (racer and front-end character scenes; owner 2026-10-27: MeeMee's and Beat's bodies too dark):
    - a declaration without a vertex colour gets a white one (ubyte4, usage 2, after the stream's other elements; in
      stream 1 with the UVs when the layout has one, as MeeMee's skinned body has; skinned layouts without a stream 1
      get none): the mobile shaders the Vita materials map to multiply the albedo
      by a_color0, which otherwise read whatever array the previous draw left bound (Beat's body).
    - a grey vertex-colour stream that never passes half (max <= 160, r = g = b) is doubled: the Vita's 128 = 1.0
      shading (MeeMee's body: 95..150 where her head has none; inferred - the Vita shaders are not available)."""
    vp = VitaPayload(r)
    W = lambda off: vp.word(off)
    B = Builder()
    root = vp.words(0, 24)
    res = root[3][1]                       # model resource block
    m = vp.words(res)
    nseg, nvs, ndecl = m[9], m[18], m[20]
    segs_at, vs_at, decl_at = m[10][1], m[19][1], m[21][1]
    idx_ptrs = [x for x in (m[22], m[23]) if isinstance(x, tuple) and x[0] == 'p']
    vp.merge(segs_at, 0x38 * nseg)
    vp.merge(vs_at, 0x38 * nvs)
    vp.merge(decl_at, 0x24 * ndecl)
    segs = [vp.words(segs_at + 0x38 * k, 14) for k in range(nseg)]
    vstreams = [vp.words(vs_at + 0x38 * k, 14) for k in range(nvs)]
    decls = [vp.words(decl_at + 0x24 * k, 9) for k in range(ndecl)]
    # vertex layouts: decl element arrays (stream, offset, type, count, usage, index)
    def elements(d):
        base, n = d[4][1], d[3]
        out = []
        for k in range(n):
            a, b = vp.w[(base + 8 * k) // 4], vp.w[(base + 8 * k) // 4 + 1]
            out.append([a & 0xff, a >> 16, b & 0xff, (b >> 8) & 0xff, (b >> 16) & 0xff, b >> 24])
        return out
    # each vertex stream belongs to a segment's declaration as its stream 0 (segment +0x1c) or stream 1 (+0x20)
    stream_use = {}  # Vita stream block offset -> (decl block, stream index)
    for sg in segs:
        for si, ptr in ((0, sg[7]), (1, sg[8])):
            if isinstance(ptr, tuple) and ptr[0] == 'p':
                stream_use[ptr[1] + ptr[2]] = (sg[6][1] + sg[6][2], si)
    decl_by_block = {decl_at + 0x24 * j: d for j, d in enumerate(decls)}
    gpu = bytearray()
    new_stream = {}   # Vita stream offset -> ('g', gpu offset) | ('p', new block id), new stride, count, flags
    new_elems = {}    # Vita element-array block -> new element list
    cpu_blocks = {}   # new block id -> bytes (re-encoded CPU-side vertex data)
    lay_of = {}       # (decl block, stream index) -> layout
    def layout(els):
        lay, off = [], 0
        for e in sorted(els, key=lambda e: e[1]):
            if e[2] == HALF_TYPE:
                t = SHORT_NORM_TYPE if e[4] == 1 else FLOAT_TYPE  # half normals -> normalized shorts (as Android)
            else:
                t = e[2]
            lay.append((e, t, off))
            off += TYPE_SIZE[t] * e[3]
        return lay, align(off, 4)
    for dblock, d in decl_by_block.items():
        els = [e for e in elements(d) if not (drop_tangents and e[4] in (4, 5))]
        # the added colour goes at the end of a stream (layout() orders by source offset: 1 << 20 sorts last), never
        # into a skinned mesh's position / normal stream (half positions, read by the CPU skinning at fixed offsets:
        # Pudding's body stretched across the screen when it went first there, owner 2026-10-27)
        skinned = any(e[4] == 0 and e[2] == HALF_TYPE for e in els)
        # every model, not only characters (owner, 2026-11-29: Billy Hatcher's ice cave dark - its walls / rocks / icicles have
        # no colour and read the previous draw's colour array, the game never disables a_color0)
        if not any(e[4] == 2 for e in els) and (any(e[0] == 1 for e in els) or not skinned):
            els.append([1 if any(e[0] == 1 for e in els) else 0, 1 << 20, 2, 4, 2, 0])  # white vertex colour
            CHARACTER_STATS['declarations given a white vertex colour'] += 1
        out = []
        for si in sorted({e[0] for e in els}):
            lay, stride_n = layout([e for e in els if e[0] == si])
            lay_of[(dblock, si)] = (lay, stride_n)
            out += [(si, o, t, e[3], e[4], e[5]) for e, t, o in lay]
        new_elems[d[4][1]] = out
    for k, v in enumerate(vstreams):
        sblock = vs_at + 0x38 * k
        count, stride, data = v[3], v[4], v[7]
        use = stream_use.get(sblock)
        if use is None or use not in lay_of:
            raise ValueError('vertex stream %d has no declaration' % k)
        lay, nstride = lay_of[use]
        if data[0] == 'g':
            src, base0 = r.gpu, data[1]
        else:
            src, base0 = vp.p, data[1] + data[2]
        out = bytearray(count * nstride)
        double = set()  # colour elements (source offset) holding Vita 128 = 1.0 grey shading (character scenes)
        if character:
            for e, t, o in lay:
                if e[4] == 2 and e[2] == 2 and e[1] != 1 << 20 and count:
                    cols = [src[base0 + i * stride + e[1]:base0 + i * stride + e[1] + 3] for i in range(count)]
                    if max(max(c) for c in cols) <= 160 and all(c[0] == c[1] == c[2] for c in cols):
                        double.add(e[1])
                        CHARACTER_STATS['grey vertex-colour streams doubled'] += 1
        for i in range(count):
            base = base0 + i * stride
            for e, t, o in lay:
                q = i * nstride + o
                if e[1] == 1 << 20:  # added white vertex colour
                    out[q:q + 4] = b'\xff\xff\xff\xff'
                    continue
                if e[1] in double and e[4] == 2:
                    c = src[base + e[1]:base + e[1] + 4]
                    out[q:q + 4] = bytes((min(255, c[0] * 2), min(255, c[1] * 2), min(255, c[2] * 2), c[3]))
                    continue
                if e[2] == HALF_TYPE:
                    vals = [x if x == x and abs(x) != float('inf') else 0.0  # NaN/inf in unused lanes -> 0
                            for x in (_half(h) for h in struct.unpack_from('<%dH' % e[3], src, base + e[1]))]
                    if t == SHORT_NORM_TYPE:
                        struct.pack_into('<%dh' % e[3], out, q, *[max(-32767, min(32767, int(round(x * 32767)))) for x in vals])
                    else:
                        struct.pack_into('<%df' % e[3], out, q, *vals)
                else:
                    n = TYPE_SIZE[e[2]] * e[3]
                    out[q:q + n] = src[base + e[1]:base + e[1] + n]
        if data[0] == 'g':
            new_stream[sblock] = (('g', len(gpu)), nstride, count, 0x00f00001)
            gpu += out
        else:
            bid = 'vdata%d' % k
            cpu_blocks[bid] = bytes(out)
            new_stream[sblock] = (('p', bid, 0), nstride, count, 0x00f00000)
    # index streams: rebase each segment's range by its base vertex (GLES2 has no base vertex). A range drawn with several
    # base vertices (shared indices), or whose rebased indices would pass 16 bits (index type 2 = GL_UNSIGNED_SHORT,
    # KickDraw 0x6c4884), keeps its indices; its segments get stream records of their own that start at their base
    # vertex (same vertex data, no copy).
    new_index = {}
    own_stream = {}  # (index block, first index, base vertex) -> (base vertex, vertex count)
    # 32-bit index buffers (stride 4: the PC's Dragon Canyon environment bake, one segment of 116,178 indices over vertices
    # 0..78,805 - read as 16-bit they drew stretched / missing world, owner 2026-12-12) stay 32-bit, rebased the same way;
    # KickDraw only knows 16 / 8-bit, runtime/overrides.cpp kick_draw draws them as GL_UNSIGNED_INT
    for ip in idx_ptrs:
        ib = vp.words(ip[1], 15)
        count, goff = ib[3], ib[7][1]
        wide = ib[4] == 4
        fmt, limit = ('I', 0xffffffff) if wide else ('H', 0xffff)
        idx = list(struct.unpack_from('<%d%s' % (count, fmt), r.gpu, goff))
        bases = collections.defaultdict(set)  # first index -> base vertices of the segments drawing from it
        for sg in segs:
            if sg[10][1] == ip[1]:
                bases[sg[3]].add(sg[2])
        starts = sorted(bases)
        for j, start in enumerate(starts):
            end = starts[j + 1] if j + 1 < len(starts) else count
            top = max(idx[start:end], default=0)
            bs = bases[start]
            if len(bs) == 1 and next(iter(bs)) + top <= limit:
                base = next(iter(bs))
                for q in range(start, end):
                    idx[q] += base
            else:  # shared by several bases, or past 16 bits: own stream records from each base vertex
                for base in bs:
                    if base:
                        own_stream[(ip[1], start, base)] = (base, top + 1)
        new_index[ip[1]] = len(gpu)
        gpu += struct.pack('<%d%s' % (count, fmt), *idx)
        gpu += bytes(align(len(gpu), 4) - len(gpu))
    extra_streams = []  # (Vita stream offset, base vertex, count): records appended to the stream array
    seg_stream_ptr = {}  # (segment, 7 | 8) -> new stream index
    for k, sg in enumerate(segs):
        own = own_stream.get((sg[10][1], sg[3], sg[2]))
        if own is None:
            continue
        for si in (7, 8):
            if isinstance(sg[si], tuple) and sg[si][0] == 'p':
                seg_stream_ptr[(k, si)] = len(vstreams) + len(extra_streams)
                extra_streams.append((sg[si][1] + sg[si][2],) + own)
    def seg_stream(k):  # CPU stream 0 of segment k: (count, Vita stride, new stride)
        ptr = segs[k][7]
        v = vstreams[(ptr[1] + ptr[2] - vs_at) // 0x38]
        return v[3], v[4], new_stream[ptr[1] + ptr[2]][1]
    # ---- emit blocks in Vita order, transformed where the layout changed --------------------------------------------
    old_cpu_data = {v[7][1] for v in vstreams if v[7][0] == 'p'}
    B.restride[segs_at] = (0x38, 0x3c)
    B.restride[vs_at] = (0x38, 0x24)
    for s in vp.starts:
        if vp.inside_merged(s):
            continue  # part of a rewritten array
        if s == 0:
            x = root
            extra = x[22] if isinstance(x[22], tuple) else 0  # Android writes 0 where the Vita has no pointer
            B.add(0, [x[0], x[2], x[1], x[3]] + x[4:16] + [x[17], x[18], x[19], extra, x[16], x[20], x[21], x[23]])
        elif s == res:
            x = m
            x = list(x)
            x[18] += len(extra_streams)  # vertex stream count
            B.add(s, [x[0], x[2], x[1], x[3], x[6], x[8], x[10], x[11], x[13], x[4], x[5], x[7], x[9], x[12]] +
                  x[14:24] + [5, ('p', 'res.groups', 0)] + x[24:])
            B.add('res.groups', [0, 0])
        elif s == segs_at and nseg == 0 and isinstance(m[11], tuple) and s == m[11][1] and m[11][2] == 0:
            # an empty model (no segments: Graffiti City's se_area_jetsetradio.model) keeps its segment array and its
            # command list in one block - the list being just the end command. Handled as the (empty) segment array,
            # the block came out empty, the command pointer slid to the next block (zeros) and SlModel::InitWorkArea
            # walked "type 0, size 0" forever: Graffiti City froze on its loading screen (owner, 2026-11-01)
            B.add(s, raw=convert_cmdlist(vp.p[s:vp.end[s]], seg_stream))
        elif s == segs_at:
            out = []
            for k, g in enumerate(segs):
                w0 = (g[0] & 0xffffff00) | 0x02
                # byte 2 = CPU-skinning mode: 1 position + normal, 2 + tangent. The tangents are dropped (Android racers
                # only use 0/1), so mode 2 would make the skinning write tangents past the dynamic buffer: stretched
                # meshes and a heap crash on release (Beat and others at character select, 2026-10-22)
                if drop_tangents and (w0 >> 16) & 0xff == 2:
                    w0 = (w0 & 0xff00ffff) | 1 << 16
                st = [('p', vs_at, 0x38 * seg_stream_ptr[(k, si)]) if (k, si) in seg_stream_ptr else g[si] for si in (7, 8)]
                out += [w0, g[1], 0, g[3], g[4], g[5], g[6], st[0], st[1], g[9], g[10], g[11], g[12], g[13], 0]
            B.add(s, out)
        elif s == vs_at:
            out = []
            for k, v in enumerate(vstreams):
                ref, nstride, count, flags = new_stream[vs_at + 0x38 * k]
                out += [v[0], v[2], v[1], count, nstride, ('p', s, 0x38 * k), ref, 0, flags]
            for j, (orig, base, n) in enumerate(extra_streams):
                v = vstreams[(orig - vs_at) // 0x38]
                ref, nstride, count, flags = new_stream[orig]
                ref = (ref[0], ref[1] + base * nstride) + tuple(ref[2:]) if ref[0] == 'g' else (ref[0], ref[1], ref[2] + base * nstride)
                k = len(vstreams) + j
                out += [v[0], v[2], v[1], n, nstride, ('p', s, 0x38 * k), ref, 0, flags]
            B.add(s, out)
            for bid, data in cpu_blocks.items():
                B.add(bid, raw=data)
        elif s in old_cpu_data:
            continue  # replaced by the re-encoded copy
        elif isinstance(m[11], tuple) and s == m[11][1] and m[11][2] == 0:
            B.add(s, raw=convert_cmdlist(vp.p[s:vp.end[s]], seg_stream))
        elif s == decl_at:
            out = []
            for k, d in enumerate(decls):
                els = new_elems.get(d[4][1])
                n = len(els) if els is not None else d[3]
                out += [d[0], d[2], d[1], d[4], n, ('p', s, 0x24 * k), ('p', 'decl.extra%d' % k, 0), 0, 0x100]
            B.add(s, out)
            for k, d in enumerate(decls):  # runtime table, one word per element (SlVertexDeclaration_Platform::
                els = new_elems.get(d[4][1])  # FillInProgTable 0x356c84; Android: 2 -> 8, 3 -> 12, 4 -> 16 bytes)
                B.add('decl.extra%d' % k, [0] * (len(els) if els is not None else d[3]))
        elif s in new_elems:
            out = []
            for st, o, t, c, u, i in new_elems[s]:
                out += [st | (o << 16), t | (c << 8) | (u << 16) | (i << 24)]
            B.add(s, out)
        elif s in new_index:
            ib = vp.words(s, 15)
            B.add(s, [ib[0], ib[2], ib[1], ib[3], ib[4], ('p', s, 0), ('g', new_index[s]), 0, 1])
        else:
            B.add(s, raw=None, words=vp.words(s)) if any(o in vp.fix for o in range(s, vp.end[s], 4)) \
                else B.add(s, raw=vp.p[s:vp.end[s]])
    payload, fixups = B.build()
    return Resource(MODEL_TYPE, ANDROID_VERSION, r.header, payload, fixups, bytes(gpu))


CONVERTERS[MODEL_TYPE] = convert_model

# ---- model render command lists (SlModelResource +0x1c; SlModel::RenderInstancesCommon 0x6c157c, table 0x98fcc0) -----
# A byte block: commands {u16 type, u16 size, ...} up to type 2 (end), then data the commands point at (offsets
# relative to the block start). Both builds share the format except for CPU-skinned segments:
#   Vita 13 CmdSetDynamicVertexBuffers {hdr, 0x00030001, table, work offset} leaves the skinned vertex buffer null;
#   Android uses 17 CmdSetDynamicVertexBuffers2 {hdr, u16 segment, 0x2b, 2 buffers, 1 stream, 0x18, 0x0c, 0, table,
#   work offset} (InitWorkArea 0x6c18a4 creates the dynamic streams from it). table = per stream {u16 count, u16
#   stride}: stride of the converted CPU stream.
#   11 CmdCalcBindMatrices {hdr, bones, tag, matrices, ->bone indices, ->inverse bind matrices}: the tag word sits
#   after the dynamic-buffer header, work + 0x14 (Vita) -> work + 0x38 (Android); the matrices stay at work + 0x40.
#   10 CmdTestVisibilityNoSphere: +0x14 = command to skip to when culled (CMD_JUMP / CMD_DATA for the others).
CMD_SIZES = {0: 28, 1: 20, 2: 0, 5: None, 6: 20, 7: 8, 9: 32, 10: 24, 11: 24, 12: 28, 13: 16, 14: 24, 15: 24, 16: 24}
# 9 CmdTestVisibilityPvs (0x6c0f54; the PC's Jet Set Radio vegetation bake, 2026-11-23): {hdr, u16 sphere, s16 bone, ?,
# u16 count, ?, mask, bounds count, skip-to command, per-sector bitfield (block-relative, read with work +0xcc) or 0}
# word index of the command to skip to when culled, and of block-relative data offsets (tracks: 0 TestVisibility,
# 14/15 the PVS-sector tests with their sector data); from Vita and Android Samba (2026-10-21)
# 12 CmdTestVisibilityNoSpherePvs (0x6c0520; the PC's Ocean View vegetation bake, 2026-11-20): {hdr, -1, 0xffff, 0x12,
# count << 16 | first, skip-to command, table or 0}
CMD_JUMP = {0: 6, 9: 6, 10: 5, 12: 5, 14: 4, 15: 3, 16: 4}
CMD_DATA = {14: (5,), 15: (5,), 16: (3, 5)}
# 6 CmdSetupInstances: +0xc data (read with the list base, 0x6c0c20), +0x10 a command or 0 (mostly 0 in the data)
# 1 CmdRenderSegment: +0x10 the material animation records (block-relative, 0 = none; SlModel::SetMaterialAnim walks
# {u16 type, u16 size} to type 2). Not moved with the data before 2026-10-25: wherever a command grew (13: 16 -> 20
# bytes) the records were read from the wrong place -> a size-0 record looped forever (Casino Park freeze) or the
# animation was skipped (Starlight Carnival's dance floor not animating).
CMD_OPTIONAL = {6: ((3, 'data'), (4, 'jump')), 1: ((4, 'data'),), 9: ((7, 'data'),), 12: ((6, 'data'),)}


def convert_cmdlist(block, seg_stream):
    """block: Vita command block bytes; seg_stream(segment index) -> (vertex count, Vita stride, new stride) of its
    CPU stream. -> Android block bytes."""
    cmds, o = [], 0
    while True:
        t, sz = struct.unpack_from('<HH', block, o)
        if t not in CMD_SIZES or (CMD_SIZES[t] is not None and sz != CMD_SIZES[t]):
            raise ValueError('render command %d (size %d) at %#x not known' % (t, sz, o))
        cmds.append((o, t, bytearray(block[o:o + (sz or 4)])))
        if t == 2:
            break
        o += sz
    old_end = o + 4
    new_at, pos = {}, 0
    for o, t, c in cmds:
        new_at[o] = pos
        pos += 20 if t == 13 else len(c)
    delta = pos - old_end
    data = bytearray(block[old_end:])

    def moved(x):
        if x < old_end:
            raise ValueError('render command data offset %#x inside the command list' % x)
        return x + delta
    out = bytearray()
    work = None
    for k, (o, t, c) in enumerate(cmds):
        w = list(struct.unpack_from('<%dI' % (len(c) // 4), c))
        if t in CMD_JUMP:
            w[CMD_JUMP[t]] = new_at[w[CMD_JUMP[t]]]
        for k in CMD_DATA.get(t, ()):
            w[k] = moved(w[k])
        for k, kind in CMD_OPTIONAL.get(t, ()):
            if kind == 'data' and old_end <= w[k] < len(block):
                w[k] = moved(w[k])
            elif kind == 'jump' and w[k] in new_at and w[k] > o:
                w[k] = new_at[w[k]]
        if t == 13:
            seg = next((struct.unpack_from('<H', c2, 4)[0] for o2, t2, c2 in cmds[k + 1:] if t2 == 1), None)
            if seg is None or w[1] != 0x00030001:
                raise ValueError('dynamic vertex buffer command at %#x not understood' % o)
            count, vstride, nstride = seg_stream(seg)
            tc, ts = struct.unpack_from('<HH', block, w[2])
            if (tc, ts) != (count, vstride):
                raise ValueError('dynamic stream table %d/%d != segment %d stream %d/%d' % (tc, ts, seg, count, vstride))
            struct.pack_into('<HH', data, w[2] - old_end, count, nstride)
            work = w[3]
            w = [0x00140011, seg | 0x2b << 16 | 2 << 24, 0x01 | 0x18 << 8 | 0x0c << 16, moved(w[2]), w[3]]
        elif t == 11:
            if work is None or w[2] != work + 0x14 or w[3] != work + 0x40:
                raise ValueError('bind matrices at %#x: work area layout not understood' % o)
            w[2] = work + 0x38
            w[4], w[5] = moved(w[4]), moved(w[5])
            work = None
        out += struct.pack('<%dI' % len(w), *w)
    new = bytes(out + data)
    _check_material_anims(new)
    return new


def _check_material_anims(block):
    """Every render-segment command's material animation records must reach their end record (type 2)."""
    o = 0
    while o + 4 <= len(block):
        t, sz = struct.unpack_from('<HH', block, o)
        if t == 1:
            off = struct.unpack_from('<I', block, o + 16)[0]
            if off:
                p = off
                for _ in range(256):
                    if p + 4 > len(block):
                        raise ValueError('material animation at %#x runs past the block' % off)
                    tt, ss = struct.unpack_from('<HH', block, p)
                    if tt == 2:
                        break
                    if ss == 0:
                        raise ValueError('material animation at %#x: record of size 0' % off)
                    p += ss
                else:
                    raise ValueError('material animation at %#x has no end' % off)
        if t == 2:
            break
        o += sz or 4




# ---- materials (0109c979): rebuilt on an Android template material that uses the matching shader ------------------
MATERIAL_TYPE, SHADER_TYPE, CBDESC_TYPE, PACK_TYPE = 0x0109c979, 0x0e9b7a77, 0x0e905cf4, 0x0912f75f


def _cstr(p, ptr):
    o = ptr[1] + ptr[2]
    return p.p[o:p.p.index(b'\0', o)]


def material_parts(r, strict=False):
    """(texture slots {slot hash: (block, words)}, cbuffers {buffer suffix 'bN': (block, words, data block or None)},
    render-state block, name block) of a material in either layout (found by content, not position).
    A pointer is a name if its target starts with a letter; strict: if it is a whole name (letters, digits and _ . | :, NUL-ended).
    The loose test takes constants whose first byte is a letter for a name: that cbuffer then has no data and keeps the
    template's values (Amy's PC colours, gDiffuseColour 0.947 0.274 0.696, stayed the template's grey, 2026-11-02).
    Only the PC racer materials use strict so far: the converted tracks were tuned against the loose test."""
    p = VitaPayload(r)
    slots, cbufs = {}, {}
    def is_name(x):
        a = x[1] + x[2]
        if not p.p[a:a + 1].isalpha():
            return False
        if not strict:
            return True
        e = p.p.find(b'\0', a, a + 256)
        return e > a + 2 and re.fullmatch(rb'[A-Za-z_][\w.|:]+', p.p[a:e]) is not None
    for o, i in r.fixups:
        if i & 3 >= 2 and i >> 4 in (TEXTURE_TYPE, CBDESC_TYPE):
            b = p.block_of(o)
            w = p.words(b)
            strs = [x for x in w if isinstance(x, tuple) and x[0] == 'p' and x[1] != b and is_name(x)]
            if i >> 4 == TEXTURE_TYPE:
                slots[w[0]] = (b, w)
            else:
                nm = _cstr(p, strs[0]).decode('latin-1') if strs else ''
                data = [x for x in w if isinstance(x, tuple) and x[0] == 'p' and x[1] != b and x not in strs]
                cbufs[nm.split('.')[-2] if nm.count('.') >= 2 else nm] = (b, w, data[0][1] if data else None)
    return p, slots, cbufs


class MaterialContext:
    """Android shader catalog + template materials (tools/shader_map.py), built once. A template material and the
    shader / cbdesc / shader pack it is used with come from the SAME Android scene: a cbuffer instance refers into its
    cbdesc chunk by offset (resource + offset fixup), valid only with that scene's copy."""

    def __init__(self):
        import shader_map
        import layout_learn
        self.shader_map = shader_map
        self.cat = shader_map.android_catalog()
        self.z = layout_learn.obb()
        self.templates = {}   # android shader hash -> template material Resource
        self.shader_res = {}  # android shader hash -> [shader, cbdesc(s), shader pack] Resources (v39), same scene
        wanted = {h for (_n, _s, h) in self.cat.values()}
        for scene in [n for n in self.z.namelist() if n.endswith('.cpu.sao')]:
            if not wanted - set(self.templates):
                break
            res = read_scene(self.z.read(scene), self.z.read(scene.replace('.cpu.sao', '.gpu.sao')))
            by = {(r.type, r.name_hash): r for r in res}
            for r in res:
                if r.type != MATERIAL_TYPE:
                    continue
                for o, i in r.fixups:
                    if i & 3 >= 2 and i >> 4 == SHADER_TYPE:
                        self._add_template(r, by, struct.unpack_from('<I', r.payload, o)[0])

        self.pair_map = self._learn_pairs()

    def _template_deps(self, r, by, h):
        """[shader, cbdesc(s), pack] of material r's shader h from the same scene (by), or None if incomplete."""
        sh = by.get((SHADER_TYPE, h))
        if sh is None:
            return None
        deps = [sh]
        for o2, i2 in sh.fixups:
            if i2 & 3 >= 2 and i2 >> 4 in (CBDESC_TYPE, PACK_TYPE):
                d = by.get((i2 >> 4, struct.unpack_from('<I', sh.payload, o2)[0]))
                if d and d not in deps:
                    deps.append(d)
        for o2, i2 in r.fixups:  # cbdescs the template material refers to directly
            if i2 & 3 >= 2 and i2 >> 4 == CBDESC_TYPE:
                d = by.get((CBDESC_TYPE, struct.unpack_from('<I', r.payload, o2)[0]))
                if d is None:
                    return None  # resolved from another racer's scene at run time: not usable
                if d not in deps:
                    deps.append(d)
        return deps if any(d.type == PACK_TYPE for d in deps) else None

    def _add_template(self, r, by, h):
        """Material r (shader h) as the template of h, with the shader / cbdesc(s) / pack from the same scene (by),
        if h has none yet and that scene has them all."""
        if h in self.templates:
            return
        deps = self._template_deps(r, by, h)
        if deps:
            self.templates[h] = r
            self.shader_res[h] = deps

    # A Vita track that replaces a mobile track (tools/saartplus_build.py TRACK_REPLACES) is converted with that mobile
    # scene's shader setup: shader hashes are the same in every scene (named), but the constant-buffer layouts that
    # come with them differ, and the catalog's template for a hash is the first Android scene's. Panzer Dragoon's
    # transform-gate arrows (vp_vt_cm_sm_eat_u_cma..._f21e5b6b) got a layout with gTextureAnimationMtxU/V outside the
    # material's own buffer: the arrows scrolled with garbage matrices and drew stacked and smeared (owner,
    # 2026-10-24). prefer_scene(scene): every shader that scene uses takes that scene's template / cbdesc / pack, and
    # its materials (same name hash) take the shader the mobile exporter chose for them; prefer_scene(None) restores.
    preferred = {}  # material name hash -> Android shader hash (the mobile scene's own choice)
    _saved = None

    def prefer_scene(self, scene):
        if self._saved is not None:
            for h, (t, d) in self._saved.items():
                if t is None:
                    self.templates.pop(h, None)
                    self.shader_res.pop(h, None)
                else:
                    self.templates[h], self.shader_res[h] = t, d
            self._saved = None
        self.preferred = {}
        if not scene:
            return 0
        res = read_scene(self.z.read(scene), self.z.read(scene.replace('.cpu.sao', '.gpu.sao')))
        by = {(r.type, r.name_hash): r for r in res}
        self._saved = {}
        for r in res:
            if r.type != MATERIAL_TYPE or not r.name_hash:
                continue
            for o, i in r.fixups:
                if i & 3 >= 2 and i >> 4 == SHADER_TYPE:
                    h = struct.unpack_from('<I', r.payload, o)[0]
                    if h not in self._saved:
                        deps = self._template_deps(r, by, h)
                        if not deps:
                            continue
                        self._saved[h] = (self.templates.get(h), self.shader_res.get(h))
                        self.templates[h], self.shader_res[h] = r, deps
                    self.preferred[r.name_hash] = h
        return len(self.preferred)

    # Materials built on a given mobile material instead of the shader-name match: {Vita material hash: (Android shader
    # hash, template material, [shader, cbdesc(s), pack])} (force_material). The item capsules' glass
    # (pickupjar_glassfresnel, blinnfresnel_dne) never drew on mobile, close or far (owner, 2026-10-24; no glass draw in
    # captures 7132 / 9447); it is built on mobile's own capsule glass (pickupred_entity.mb:glass.material, one albedo
    # slot, the Vita's pickupssrglass_diff).
    forced = {}

    def force_material(self, vita_hash, scene, pattern):
        res = read_scene(self.z.read(scene), self.z.read(scene.replace('.cpu.sao', '.gpu.sao')))
        by = {(r.type, r.name_hash): r for r in res}
        for r in res:
            if r.type == MATERIAL_TYPE and re.search(pattern, r.payload):
                for o, i in r.fixups:
                    if i & 3 >= 2 and i >> 4 == SHADER_TYPE:
                        h = struct.unpack_from('<I', r.payload, o)[0]
                        deps = self._template_deps(r, by, h)
                        if deps:
                            self.forced[vita_hash] = (h, r, deps)
                            return True
        return False

    def deps_for(self, material_hash, ash):
        f = self.forced.get(material_hash)
        return f[2] if f else self.shader_res[ash]

    def _learn_pairs(self):
        """{Vita shader name: Android shader hash} from materials present in both builds (the mobile exporter's own
        choice, used before token-set matching: some Vita permutations have no exact Android counterpart)."""
        import layout_learn
        import vita_pack
        out = {}
        for label, v, a in layout_learn.asset_pairs(self.z):
            A = {r.name_hash: r for r in read_scene(a, b'') if r.type == MATERIAL_TYPE}
            for r in read_scene(v, b''):
                m = re.search(rb'([A-Za-z0-9_]+)\.b\d+\.cbuffer\0', r.payload) if r.type == MATERIAL_TYPE else None
                if not m or r.name_hash not in A:
                    continue
                for o, i in A[r.name_hash].fixups:
                    if i & 3 >= 2 and i >> 4 == SHADER_TYPE:
                        h = struct.unpack_from('<I', A[r.name_hash].payload, o)[0]
                        if h in self.templates:
                            out.setdefault(m.group(1).decode(), h)
        return out

    # Vita shaders whose nearest Android shader draws wrong, mapped by hand. metalshaderlite_de_lsr (shadow, albedo,
    # lit-sphere reflection): the nearest, metalshader_alphaunlitmask_dnse, samples normal/specular/emissive maps the
    # material does not have (filled with its shadow texture) and reads its constants in another layout: Monkey Ball's
    # golden wall tiles and statues were black (2026-10-21).
    # blinn_d was tried first: lit, not lightmapped, it stayed black where no dynamic light reaches (owner, same day);
    # the Vita shader is essentially unlit gold, so constcolour_d (unlit texture), its colour multiplier set to white
    # (the template's is 4, 1, 4, 1: a magenta boost).
    # ablightmap_blinnfresnel_dse_lsr (Shibuya's reflective roads: albedo, specular, reflection, lightmap): no mobile
    # counterpart; the nearest, ablightmap_blinnfresnel_dne, blends to a flat gFresnelColour at grazing angles with
    # nothing masking it (its fragment shaders sample only albedo + lightmap): a white sheen over the roads (owner,
    # 2026-10-26). ablightmap_blinn_dns samples albedo, specular and lightmap: the Vita's own maps, no Fresnel; the
    # faint reflection is lost (the lightmapped reflective shaders read their constants in other layouts).
    # (+ the PC's layered aircraft / ship shaders, AfterBurner's PC environment - owner, 2026-11-28: "prop planes purple": the
    # nearest match was blinnfresnel_d, whose fresnel strip tinted the bodies magenta (capture 2060, finger on a jet: prog 427
    # 0.23 0.14 0.23). Plain lit instead: layer 1 (the body diffuse) as the albedo, the material's own normal / specular maps)
    SHADER_OVERRIDES = {'metalshaderlite_de_lsr': 'constcolour_d', 'ablightmap_blinnfresnel_dse_lsr': 'ablightmap_blinn_dns',
                        'blinnthreelayer_uv3_dddns': 'blinn_dns', 'blinntwolayer_uv2_ddns': 'blinn_dns'}
    OVERRIDE_CONSTANTS = {'metalshaderlite_de_lsr': {'b2': struct.pack('<4f', 1, 1, 1, 1)}}  # gColourMul
    # gColourMul (b2, first vec4) RGB scale per material name: unlit additive beams the Vita shows through its
    # tone-mapper's exposure (max 4 on every track) and mobile draws as is. Samba Studios' stage spotlight cones
    # (warmspotlight: 0.10 / 0.06 / 0.05) were invisible on mobile (owner, 2026-10-22); mobile's own beams use
    # 0.5 (Classic A searchlight) to 40 (Starlight Carnival lightbeam). x4 (the tone-mapper's maximum exposure) was
    # still too faint (owner, same day): x8.
    # constants set by hand per material: {material name: {cbuffer: {float index: value}}}. Starlight Carnival's mirror
    # ball (blinnfresnel_dne_lsr; b0 floats 16..18 = gReflectionParams power, offset, strength = 1, 0, 1): its
    # lit-sphere reflection of the ballroom, (1 - |N.V|)^1 + 0, showed at the rim only and the ball read as a dull
    # blue sphere (owner, 2026-10-28: "not lit"); offset 0.6: the reflection over the whole ball, as a mirror ball's.
    # Starlight Carnival's light bridges (trackshader_vita, constcolour_animtiles_d: mobile's build of that shader has no
    # animation; the console builds the bridge out ahead of the race leader, owner 2026-10-28): b2 float 7 =
    # gColourAdd.w, which the shader never reads, marks the bridge's draws for the run-time reveal (gles_host.cpp
    # bridge_reveal). The hall's green circle lights share the shader and colour; only the bridge gets the mark.
    # strength 1 -> 2.5 (owner, 2026-10-28: the offset alone changed nothing visible: the ballroom lit sphere is dark)
    # The ball's b2 gColourAdd.w = 1.5/256 marks it for the run-time facets (gles_host.cpp mirror ball: one random tilt per
    # mirror tile; mobile's blinnfresnel_dne_lsr ignores the normal map, so the ball reflected as one smooth sphere).
    # The bridge's gColourMul green 2 -> 1 (mobile's own value; the console's bridge is violet-blue, about 0.4 / 0.3 / 1.0
    # on screen in the owner's footage, ours came out lavender-white 0.62 / 0.72 / 0.96).
    # AfterBurner's PC submarine (sub_diff_mat, PC skinned shader 8734003f): the PC material's 0.1 / 0.1 / 0.1 / 0.1 landed in
    # our shader's gColourMul and the sub drew almost black (owner, 2026-11-28: "a submarine that seems to be all black",
    # capture 17566, finger draw prog 482 gColourMul 0.1 with its sub_diff albedo bound): 1, as every other lit prop.
    # Billy Hatcher's ice cave (owner, 2026-11-28: "the cave is still dark" with the probe boxes - captures 4130-4385: the wall
    # draw at gColourMul 0.3 0.3 0.3, output 0.012): one icecavewall_a variant is 0.3 and icerock_a 0.4 in the Vita data (the
    # Vita's strong cave lamps - 42, range 30 - make up for it; ours add little): gColourMul 1, as the other wall variants.
    # AfterBurner's deck markings (whitecarrierdecals: the PC's white 32 x 32 texture at gColourMul 0.5, lit there by the bright PC sun;
    # ours lightmapped - owner, 2026-12-09: "decals still brown", capture 2054: prog 431, 0.36 0.33 0.26): x 2, blue x 2.6 - white on
    # the grey deck, as the deck's own blue lift
    CONSTANT_PATCHES = {'sub_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0, 3: 1.0}},
                        # Graveyard Gig's concert TVs (owner, 2026-12-23: "The tvs were just a pulsing red screen"): the template's
                        # gTextureAnimationWavesA.xy slides the UV by -0.013 a second - off the runtime's own (clamped) picture after a minute
                        'largescreen_advert.material': {'b0': {2: 0.0, 3: 0.0}},
                        # Dream Valley's rings (owner, 2026-12-24: "the rings dont have the orange texture that makes them look 3d"): the PC's
                        # orb_facecamera is unlit, the orange ball picture x 10 1 1, linear; the Vita's, lit x 2 + 0.6 0.3 0, came out flat yellow. Here all
                        # of it in the self-lit share (gUnlitAdd, b0 24 - 26), and no sway, as on the PC. The PC's 10 1 1 x 0.47: its exposure in the
                        # valley (3.3, from the owner's clip: 253 224 17 at the highlight) over ours (pinned at 7). (/ 2 ^ 2.2 in the first build was one
                        # halving too many - the shader's own LDR scale does it: "the orange consumed the yellow", 2026-12-24, capture 1880)
                        'orb_facecamera_sway.material': {'b0': {12: 0.0, 13: 0.0, 14: 0.0, 15: 0.0, 20: 0.0, 24: 4.7, 25: 0.47, 26: 0.47},
                                                         'b2': {0: 0.0, 1: 0.0, 2: 0.0, 4: 0.0, 5: 0.0, 6: 0.0, 7: 0.2}},  # (7: gl_shadows kBrakeLightMark, the self-lit tag: no shadow / AO on them)
                        'whitecarrierdecals.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.3}},
                        'central_tube_glass.material': {'b2': {3: 0.35}},  # (gColourMul.w: the tank glass 35 % opaque, above)
                        'icecavewall_a_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icerock_a_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        # the rest of the cave (owner, 2026-11-29: still dark; capture 6410 - the tapped wall is icerock_b_diff
                        # at 0.3): every cave material under 1 in the Vita data (icerock_b, icestalagmite_a / c, icicles_c 0.3,
                        # icicles_e 0.5; icecavewall_a is 1 - the 11-28 note's '0.3 variant' was icerock_b)
                        'icerock_b_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icestalagmite_a_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icestalagmite_c_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icicles_c_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icicles_e_diff_mat.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        # ... and the same surfaces as drawn: the PC vegetation bake's (2026-11-23 swap) PC materials (owner,
                        # 2026-11-29 captures 7461 / 7546: icerock_b_diff still at gColourMul 0.3, another wall at 0.2)
                        'icecavewall_a.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icerock_a.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icerock_b.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icestalagmite_a.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icicles.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        'icicles_e.material': {'b2': {0: 1.0, 1: 1.0, 2: 1.0}},
                        # the cave's riverbed (owner, 2026-11-29: "just the water is left" - capture 7356: under the water rock_a_diff,
                        # 0.012 against the walls' 0.126; the PC water only tints the bed it shows, so it read near black). The bed is
                        # cavewall_entity's (SE_ENTITY_BakedInstance_cavewall, placed at 0, 0, 0 - its probe is the track default
                        # Sh0.w 0.155 there, outside the cave's SH boxes: about half the walls'), and its vertex colours are a warm
                        # 0.56 / 0.41 / 0.32 on average under the blue cave light. Colour 2 x (1 / that): the tint and the halved
                        # probe made up on average, the vertex colours' shading kept. Only cavewall_entity uses these two names.
                        'rock_a_diff_mat.material': {'b2': {0: 3.6, 1: 4.9, 2: 6.2}},
                        'rock_b_diff_mat.material': {'b2': {0: 3.6, 1: 4.9, 2: 6.2}},
                        'discoball_vita.material': {'b0': {17: 0.6, 18: 1.5}, 'b2': {7: 0.005859375}},
                        # Ocean View's palm leaves (owner, 2026-11-19: "glossy"; capture 1935 - the palm draw wrote 1, 1, 1 on a
                        # leaf): the Vita's ablightmap_blinn_d_clip has gSpecularParams 1, 1, 64, 64 (b0 1 = strength) with no
                        # specular map; mobile's palm (ablightmap_swayingblinn_dns, the same 1 / 64) masks it with leaf_spec,
                        # mean 0.05, 0.15 over the leaves, max 0.51: that strength here
                        'slmdb_leaf_diff_vita_clip_seasidehill2_lightmap_0_set1.material': {'b0': {1: 0.15}},
                        # Ristar waving the flag at Dragon Canyon's finish (owner, 2026-11-19, capture 44350: "emissive / glowing"):
                        # his body (constcolourfresnel_dne, unlit, gColourMul 2, 1.5, 1) given an added star-yellow (b2 4..6 =
                        # gColourAdd; >= 0.5 makes gl_shadows tag the draw emissive: bloomed, unshadowed - the neon rails' path)
                        'ristarbody3.material': {'b2': {4: 0.55, 5: 0.42, 6: 0.08}},
                        'trackshader_vita.material': {'b2': {1: 1.0, 7: 0.00390625}},
                        # the bridges' other material (lit, the same tile texture; drawn with a private copy that has
                        # the build-out test: gles_host.cpp reveal_clone)
                        'pasted__tracktile_3ds_diff_mat.material': {'b2': {7: 0.00390625}},
                        # Graveyard Gig's neon rails in the electricity room (owner, 2026-11-16, PC clip 1:27: solid neon
                        # green strips; ours black - capture 5508). The Vita draws them with an untextured 'constcolour'
                        # shader (colour 1, 1, 1, 1 in its constants); mobile has only constcolour_d (texture x
                        # gColourMul + gColourAdd), whose texture slot got the material's shadow texture and whose
                        # colour came out 0. The colour as gColourAdd alone, the texture multiplied by 0.
                        # (0.2, 1.3, 0.06 first; then the Vita's own: its constcolour = b0 x b2 = 0.1, 2.0, 0.01)
                        'railslime_const.material': {'b2': {0: 0.0, 1: 0.0, 2: 0.0, 3: 1.0, 4: 0.1, 5: 2.0, 6: 0.01}},
                        # the same untextured constcolour, found by the scan (analysis/material_fallbacks.tsv, 'shadow
                        # texture'): Graveyard Gig's lamp bulbs (b0 1, 1, 0.1 x b2 10, 0.7, 0.3) and Billy Hatcher's lit
                        # windows (b2 30, 5, 0.1) - both never drawn before
                        'defaultlamp_const.material': {'b2': {0: 0.0, 1: 0.0, 2: 0.0, 3: 1.0, 4: 10.0, 5: 0.7, 6: 0.03}},
                        # (Billy Hatcher's: x0.4, owner 2026-11-29 "tone down ... the town windows"; still past gl_shadows' 0.5 tag.
                        # The 11-29 green 4 / blue 0.1 undone 11-30 - owner: the halos are motion blur, undo the halo fixes)
                        'billyhatcher_windowlight_const.material': {'b2': {0: 0.0, 1: 0.0, 2: 0.0, 3: 1.0, 4: 12.0, 5: 2.0, 6: 0.04}},
                        # Graveyard Gig's glowing windows (owner, 2026-11-17: "just an orange texture rather than glowing
                        # windows" - capture 1832, finger on windowglass_b_glow: 0.25 / 0.08 / 0.02 in the scene, below the
                        # bloom). Lightmap x 2 x texture x gColourMul 7, 2, 1; our night lighting replaced the lightmap with
                        # its dark sky term. gColourAdd.w = 2.5/256 marks them self-lit (gles_host.cpp kEmissiveMark: the
                        # light a constant 0.5, so texture x gColourMul, no sun share - no shadow).
                        'slmdb_windowglass_b_glow_vita_clip_houseofthedead_lightmap_0_set1.material': {'b2': {7: 0.009765625}},
                        'slmdb_windowglass_c_vita_clip_houseofthedead_lightmap_0_set1.material': {'b2': {7: 0.009765625}}}
    # (a key may be the full name, scene path included, where the short one is generic: Graveyard Gig's moon is
    # 'surfaceshader3_vita' - owner, 2026-11-17: the moon flat white under the track's brightness 1.6; x (1.3 / 1.6)^(1/2.2),
    # the owner's 1.3 that showed its craters. The run-time sky gain that did this set Graveyard's props flickering)
    # Galactic Parade's disco dance floor (owner, 2026-11-17: "make the floor panels emissive like the windows" - capture
    # 7739: constcolour_animtiles_d, lightpanel_blue_diff x vertex colour x 2, already unlit, 0.0 0.40 0.54 in the scene:
    # below the bloom) x2.5; x5 (owner, 2026-11-17: "not glowing enough"; gColourMul 10, 10, 10 - gles_host.cpp checker
    # '[floorglow]').
    # Roulette Road's glass floor tiles (owner, 2026-11-17: the road "still blown out", "the lighting of the floor panels" -
    # capture 7312: prog 187, 2.0 1.8 1.6 / 1.7 2.7 2.8 in the scene). The Vita's ablightmap_blinnunlit_animticker (lightmapped,
    # self-lit ticker panels) converts to mobile's flat-ambient shader: the bright blue probe ambient (0.56 0.74 1.38) x our
    # sun / lamp terms x their colour 2.2 x the tile; x0.5. (BAKE_LOCAL_LIGHT x0.6 first: the tiles take no lightmap.)
    COLOUR_SCALE = {'warmspotlight.material': 8.0, 'discodancefloor.material': 5.0,
                    # Billy Hatcher (owner, 2026-11-29: "tone down the crystal glow and the town windows"; PC clip 4u6z0ZHwSnU:
                    # orange crystals with little glow, windows lit with a mild bloom): the Vita HDR colours that drive the bloom -
                    # crystal_c 80 / 8 / 1, crystal_b 0.1 / 4 / 100 (crystal_a is 1); the window light: CONSTANT_PATCHES
                    'crystal_b.material': 0.3, 'crystal_c.material': 0.3,
                    'slmdb_glasstile_e_diff_classic_a_lightmap_0_set1.material': 0.5,
                    'slmdb_glasstile_f_diff_classic_a_lightmap_0_set1.material': 0.5,
                    'slmdb_glasstile_e_noanimation_classic_a_lightmap_0_set1.material': 0.5,
                    'assets/default/levels/houseofthedead/scenes/moon_vita_entity.mb:surfaceshader3_vita.material': 0.91,
                    # Shinobi's sky (owner, 2026-11-18: the sky too bright - the gates, rings and tree tops against it blown
                    # out; captures 3825 / 4661: the sky 1.6 2.0 3.0 in the scene near the sun). The run-time way (a sky gain
                    # per draw) flickered (2026-11-16 moon), so the material. First value, to tune by eye.
                    # Sky Sanctuary's sky and clouds (owner, 2026-12-21, PC environment: "Sky too overexposed"): the PC multiplies its linear
                    # sky by 6 and its clouds by 4, then exposes the track at 0.3 (its ToneMapper's own maximum; footage 5400 - 5550 s, tone
                    # curve undone: 0.04 0.37 0.81 overhead, 0.04 0.67 1.58 low down = its texture x 6 x 0.3). In display values under our
                    # exposure of 1.3: (6 x 0.3 / 1.3) ^ (1 / 2.2) = 1.159 and (4 x 0.3 / 1.3) ^ (1 / 2.2) = 0.964, over the 6 and 4 kept here
                    # until now. (At 6 the sky also passed the lamps' glow threshold: gl_bloom bloomed all of it as a light source.)
                    # (clouds 1.3 - owner, same day: "clouds below look overcast, lost their white highlights"; the PC's in five frames, tone curve undone:
                    # median ~1.6, bright ~2.3 linear = 1.10 / 1.30 here for texels of 230 / 238; 0.964 gave 0.87)
                    'assets/default/levels/skysanctuary/scenes/skysanctuary_sky.mb:sky_diff_mat.material': 1.159 / 6.0,
                    'materials/skysanctuary/cloudscape_a_vita_no_anim.dae:cloudscape_a_vita_no_anim.material': 1.3 / 4.0,
                    'materials/skysanctuary/cloudscape_a_below.dae:cloudscape_a_below.material': 1.3 / 4.0,
                    'materials/skysanctuary/cloudscape_b_below.dae:cloudscape_b_below.material': 1.3 / 4.0,
                    # (0.6 until 2026-12-21; PC environment: the same image on both, but the Vita multiplies it by 3.2 3.9 6 where the PC has
                    # 10 10 12 - the PC's, at its exposure 0.7 over our 1.3, ^(1 / 2.2): 2.15 2.15 2.335; (x 1.05 1.12 1.23 on 2026-12-22 only: fitted to screenshots read against a white of 181, the HDR-lifted clouds - white is 159) - owner: skies "a little too grayish"; the
                    # clear sky in the PC footage, median of 5 spring / 7 summer frames, 142 174 222 / 66 139 200 on screen, ours 135 161 204 / 61 125 175:
                    # one correction fits both; its cause in the PC's post not traced)
                    'assets/default/levels/shinobi/scenes/shinobi_sky.mb:sky_diff_mat.material': (2.15 / 3.2, 2.15 / 3.9, 2.335 / 6.0)}  # removed (owner 2026-10-27 morning), back the same day: the
                                                    # studio hangars' light shafts were missing without it
    # Texture scrolling added where the console data has none (material name regex: speed in texture widths per
    # second, -5..5): gTextureAnimationMtxU (cbuffer b3, first vec4) z = 4096 + (speed + 5) * 100, turned into the
    # scroll offset by the runtime (runtime/gles_host.cpp uv_scroll). Skies of Arcadia's flight wind wisps
    # (flightwisp_b/c/d): their idle animation is empty and no material animation is referenced, yet the texture
    # (streaks fading out to one side, alpha only) is made to flow; the owner has no console footage (2026-10-23).
    UV_SCROLL = [(r'flightwisp_\w*diff_mat', -0.6)]

    def android_shader(self, vita_name):
        if vita_name in self.SHADER_OVERRIDES:
            want = self.SHADER_OVERRIDES[vita_name]
            hit = next((h for (_k, _key), (n, _s, h) in self.cat.items() if n == want and h in self.templates), None)
            if hit is not None:
                self.fallbacks[vita_name] = want + ' (by hand)'
                return hit
        if vita_name in self.pair_map:
            return self.pair_map[vita_name]
        hit = self.cat.get(self.shader_map.shader_key(vita_name))
        if hit and hit[2] in self.templates:
            return hit[2]
        return self.nearest(vita_name)

    fallbacks = {}  # Vita shader name -> Android shader name used instead (no exact counterpart): reported

    def nearest(self, vita_name):
        """Closest Android shader with a usable template: fewest differing feature tokens (generated permutations),
        else the most similar name (hand-written shaders)."""
        import difflib
        kind, key = self.shader_map.shader_key(vita_name)
        best = None
        for (k2, key2), (name2, scene, h) in self.cat.items():
            if h not in self.templates or k2 != kind:
                continue
            d = len(key ^ key2) if kind == 'vp' else 1.0 - difflib.SequenceMatcher(None, key, key2).ratio()
            if best is None or d < best[0]:
                best = (d, name2, h)
        if best:
            self.fallbacks[vita_name] = best[1]
            return best[2]
        return None


def fnv1(s):
    """FNV-1 (multiply, then xor), 32-bit: texture slot names (and, >> 4, resource type names)."""
    h = 0x811c9dc5
    for c in s.encode():
        h = ((h * 0x01000193) & 0xffffffff) ^ c
    return h


# a template slot the Vita material does not have: the Vita slot with the same role
SLOT_ALIASES = {fnv1('gDiffuseTexture'): (fnv1('gAlbedoTexture'),), fnv1('gAlbedoTexture'): (fnv1('gDiffuseTexture'),),
                # carpaint_gradient_overlay_dnse (the stand-in for the Vita's ..._unlit_ddnse): its overlay is the Vita's
                # albedo, its specular the Vita's masks map. Unmatched, both slots took the gradient and the item
                # capsules' far LOD (pickupjar_standard: pickupssr_standard_diff / pickupssr_spec) lost its body
                # texture (owner, 2026-10-24)
                fnv1('gOverlay'): (fnv1('gAlbedoTexture'), fnv1('gDiffuseTexture')),
                fnv1('gSpecularTexture'): (fnv1('gMasksTexture'),),
                # the PC's lit-sphere / cube slots under the mobile templates' shorter names (owner, 2026-12-01: Burning
                # Rangers' PC glass "still flat", "just look like transparent pngs": blinnparallaxfresnellitsphere_dnse's
                # gLitSphere took the glass's own albedo - the PC material's is gLitSphereTexture, br_ref_light)
                fnv1('gLitSphere'): (fnv1('gLitSphereTexture'),), fnv1('gLitSphereTexture'): (fnv1('gLitSphere'),),
                fnv1('gReflection'): (fnv1('gReflectionTexture'),), fnv1('gReflectionTexture'): (fnv1('gReflection'),)}
SHADOW_SLOT = fnv1('gShadowTexture')  # the Vita's shadow-map input: never a usable texture on mobile


# PC shaders with no mobile counterpart of their own whose nearest match by tokens draws wrong, mapped by hand, the PC material's
# constants kept (unlike SHADER_OVERRIDES). metalshader_dnse (owner, 2026-12-01: Burning Rangers "has a ton of metal shader that
# is missing, and it's a big part of the tracks look"): the nearest was ablightmap_metalshader_dnse - a lightmap slot (filled with
# the albedo) and no reflection; metalshader_alphaunlitmask_dnse has the PC material's four slots (albedo, normal, specular,
# reflection cube) and adds the cube x specular x fresnel to ambient x albedo.
PC_SHADER_MAP = {'metalshader_dnse': 'metalshader_alphaunlitmask_dnse'}


def pc_shader_name(name, skinned):
    """The feature tokens of a PC racer shader (vp_<tokens>_<hash>) the mobile counterpart is chosen by. 'cat' (colour with
    alpha) wins over 'ct': the nearest shader otherwise dropped the alpha and the menu Sonic's iris overlays came out black
    (owner, 2026-11-02); a CPU-skinned segment's vertices carry no colour or tangent (pc_model.pc_to_vita), so its material
    takes no vertex colour (vc) or normal map (vtg, ttv, nt): those inputs read as zero, dark bodies on the character select."""
    if not name.startswith('vp_'):
        return name
    t = name.split('_')
    toks = t[1:-1]
    drop = {'god', 'sod'}
    if 'cat' in toks:
        drop.add('ct')
    if skinned:
        drop |= {'vc', 'vtg', 'ttv', 'nt'}
    return '_'.join(['vp'] + [x for x in toks if x not in drop] + [t[-1]])


# The render state of a PC cut-out on mobile: SlRenderStateManager_Platform::SetHighFrequencyStateBlock word 0: bit 0 blend,
# bits 4 / 8 / 15 / 19 source and destination factors of colour and alpha as indices into (ZERO, ONE, SRC_COLOR, 1-SRC_COLOR,
# SRC_ALPHA, 1-SRC_ALPHA, ...), bits 26 / 27 depth test and write, 29 culling: SRC_ALPHA, 1-SRC_ALPHA over a normal opaque
# state. (simpleglass_de's state, tried first, is SRC_COLOR, SRC_ALPHA without culling: the irises stayed black.)
PC_ALPHA_STATE = struct.pack('<2I', 0x2c000000 | 1 | 4 << 4 | 5 << 8 | 1 << 15 | 5 << 19, 0xbfffde00) + bytes(8) + b'\xff' * 16 + bytes(16)


# PC materials drawn as cut-outs by name (Burning Rangers' tank plants: kelp on swayingblinn_dns, corals on constcolour_d)
PC_CUTOUT_MATERIALS = {'kelp.material', 'coral_a.material', 'coral_b.material', 'coralgrass.material'}


# (+ Samba Studios' palms, palmtree_a / palmtree_a_diff_mat - owner, 2026-12-18: "trees at the start are still transparent", taps 7947 /
# 8059: the palm (palmtree_a_diff, runtime key 26dbd70d) drawn blended without depth writes - the PC's _cat_ cut-out, opaque there)
PC_CUTOUT_OPAQUE = ('stone_platform_b_diff_mat', 'palmtree_a.material', 'palmtree_a_diff_mat.material')  # (full names: OutRun's palmtree_alpha_diff_mat and the _shadow copies not matched)  # PC cut-out materials drawn opaque (their clear texels discarded at run time)


def pc_alpha_state(state):
    """A PC cut-out's render state, blended: an empty one becomes PC_ALPHA_STATE; one with depth / cull bits (Shadow's irises:
    0x2c000000, black on the character select, 2026-11-02) keeps them and gets the blend fields."""
    if not any(state):
        return PC_ALPHA_STATE
    w0 = struct.unpack_from('<I', state, 0)[0] & ~(0x1ff | 0x7f << 15) | 1 | 4 << 4 | 5 << 8 | 1 << 15 | 5 << 19
    return struct.pack('<I', w0) + bytes(state[4:])


# Materials converted through a substitute whose texture slot or constants did not come from the Vita material (owner,
# 2026-11-16: Graveyard Gig's neon rails drawn black that way): written to analysis/material_fallbacks.tsv by the build.
MATERIAL_ISSUES = []
# A texture for the substitute's slot where the Vita material has only its shadow-map input (a run-time target, in no
# scene): that reference made the game skip the draw entirely (owner, 2026-11-16: Graveyard Gig's rails still not green -
# captures 16650 / 16743 had no draw with the rails' constants). {material name: texture name hash in the same scene};
# only where the texture's colour does not show (railslime: gColourMul 0).
TEXTURE_FILL = {'railslime_const.material': 0x4a604b48, 'defaultlamp_const.material': 0x4a604b48,  # greenlight_diff
                'billyhatcher_windowlight_const.material': 0x9ee30152}


def hand_constants(ctx, vname):
    """CONSTANT_PATCHES of a material by name; none for the names in ctx.constant_patch_skip (they go by name alone: Graveyard Gig's riverbed
    rock_a_diff_mat x 3.6 4.9 6.2 also hit Seasonal Shrines' rocks - owner, 2026-12-22, white rocks and the bright shortcut tunnel floor)."""
    n = vname.split(b':')[-1].decode('latin-1')
    return {} if n in getattr(ctx, 'constant_patch_skip', ()) else getattr(ctx, 'CONSTANT_PATCHES', {}).get(n, {})


def colour_scale(ctx, vname):
    """COLOUR_SCALE for a material: its full name (scene path included) first, then the short one."""
    full = vname.decode('latin-1')
    # (not the PC's dance floor - Galactic Parade's PC area, 2026-12-20: its own gColourMul (saartplus_build track_pc_shine); the Vita copies keep x5)
    if getattr(ctx, 'pc_cbdescs', None) is not None and full.split(':')[-1] == 'discodancefloor.material':
        return None
    if full.split(':')[-1] in getattr(ctx, 'colour_scale_skip', ()):  # (Billy Hatcher's PC crystals, 2026-12-23: the PC's own colours)
        return None
    return ctx.COLOUR_SCALE.get(full) or ctx.COLOUR_SCALE.get(full.split(':')[-1])


def convert_material(r, ctx, stats=None):
    m = re.search(rb'([A-Za-z0-9_]+)\.b\d+\.cbuffer\0', r.payload)
    if not m:
        raise NotImplementedError('material without named cbuffers')
    if r.name_hash in ctx.forced:
        ash, tmpl = ctx.forced[r.name_hash][:2]
    else:
        sname = m.group(1).decode()
        pc_hit = None
        if getattr(ctx, 'pc_cbdescs', None) is not None:  # a PC racer material (tools/pc_model.py)
            sname = pc_shader_name(sname, r.name_hash in ctx.pc_skinned)
            _smap = dict(PC_SHADER_MAP, **getattr(ctx, 'pc_shader_map_extra', {}))  # (+ per track: saartplus_build PC_TRACK_SHADER_MAP)
            if sname in _smap:
                pc_hit = next((h for (_k, _key), (n, _s, h) in ctx.cat.items() if n == _smap[sname] and h in ctx.templates), None)
                if pc_hit is not None:
                    ctx.fallbacks[sname] = _smap[sname] + ' (by hand, PC)'
                elif stats is not None:
                    stats['*** PC shader map: template not in the scene (%s)' % _smap[sname]] += 1
        ash = ctx.preferred.get(r.name_hash) or pc_hit or ctx.android_shader(sname)
        tmpl = ctx.templates.get(ash)
    if ash is None or tmpl is None:
        raise NotImplementedError('no Android shader/template for %s' % m.group(1).decode())
    pc = getattr(ctx, 'pc_cbdescs', None) is not None
    vp, vslots, vcb = material_parts(r, strict=pc)
    tp, tslots, tcb = material_parts(tmpl, strict=pc)
    vroot = vp.words(0)
    vname = _cstr(vp, vroot[1])                      # Vita root: hash, ->name, ...
    vrs = vroot[6]                                   # Vita render state block pointer
    B = Builder()
    troot = tp.words(0)
    for s in tp.starts:
        w = tp.words(s)
        if s == 0:
            w = list(w)
            w[0] = r.name_hash
            B.add(s, w)
        elif s == troot[2][1]:                       # name string
            B.add(s, raw=vname + b'\0')
        elif s == troot[5][1]:                       # render state: the Vita one (same 48-byte layout)
            state = vp.p[vrs[1]:vrs[1] + 48]
            # (+ the PC's refraction glass, blurryglass_*: the PC draws the scene behind it blurred through it; its stand-in
            # simpleglass_dnse has no refraction, so drawn opaque it was a dark wall - owner, 2026-12-01: Burning Rangers'
            # central cylinder tank "a shutter rather than a glass tank", captures 5247 / 5265, PC clip 0:55: blended here,
            # its alpha from CONSTANT_PATCHES)
            # (+ the PC's animated fish cards, constcolour_animticker_d - owner, 2026-12-02: the fish in Burning Rangers' tanks
            # "arent transparent and show the black box of the texture", captures 5852 / 5856: a cut-out without the _cat_ token)
            # (+ the PC's tank plants by name, PC_CUTOUT_MATERIALS - owner, 2026-12-02: "The center tank has foliage that still
            # has black border", capture 1961: the plant card drawn opaque, prog 520; constcolour_d / swayingblinn_dns are also
            # opaque shaders elsewhere, so by material)
            _pn = m.group(1).decode()
            _mn = vname.split(b':')[-1].decode('latin-1')
            # (not the PC's cut-out stone kept opaque, PC_CUTOUT_OPAQUE - owner, 2026-12-10, Ocean View: "pillars that seem to be transparent":
            # stone_platform_b_diff_mat's _cat_ variant drawn blended without depth writes; the runtime discards its clear texels, kPcCutoutOpaqueKeys)
            if getattr(ctx, 'pc_cbdescs', None) is not None and not any(o in _mn for o in PC_CUTOUT_OPAQUE) and \
                    not any(o in _mn for o in getattr(ctx, 'pc_cutout_opaque_extra', ())) and (
                    '_cat_' in _pn or _pn.startswith('blurryglass') or _pn.startswith('constcolour_animticker') or _mn in PC_CUTOUT_MATERIALS
                    or _mn in getattr(ctx, 'pc_cutout_extra', ())):
                state = pc_alpha_state(state)  # the PC's cut-outs: alpha tested by the effect file, blended here
                if getattr(ctx, 'pc_cutout_no_depth', False):
                    # ... without depth writes on the PC's track models (owner, 2026-11-20: Ocean View's hanging ivy showed a
                    # rectangle and flickering shadow - capture 9250, ivy prog 462 blended with depth writes: the card's
                    # transparent texels wrote depth, so the effects shaded the wall behind at the card's plane)
                    state = struct.pack('<I', struct.unpack_from('<I', state, 0)[0] & ~(1 << 27)) + bytes(state[4:])
            # materials drawn invisible (ctx.hide_materials, by name: blend ZERO, ONE without depth writes - the draw leaves the
            # picture as it was): Afterburner's pad glow pools, boostshadow_constantd (owner, 2026-12-05: "not every boost pad has it
            # so it just looks weird"); its template has no colour constant to zero
            if _mn in getattr(ctx, 'hide_materials', ()):
                w0 = struct.unpack_from('<I', state, 0)[0] & ~(0x1ff | 0x7f << 15 | 1 << 27)
                state = struct.pack('<I', w0 | 1 | 0 << 4 | 1 << 8 | 0 << 15 | 1 << 19) + bytes(state[4:])
                if stats is not None:
                    stats['materials drawn invisible by name'] += 1
            B.add(s, raw=state)
        elif any(s == b for b, _ in tslots.values()):
            w = list(w)
            v = vslots.get(w[0])
            if v is not None:
                w[3] = v[1][3]                       # the Vita texture reference
            else:
                # the template's shader samples a texture the Vita material does not have (fallback shaders): use
                # the material's own first texture, never a texture missing from the scene
                _al = SLOT_ALIASES.get(w[0], ()) + tuple(fnv1(n) for n in getattr(ctx, 'slot_alias_extra', {}).get(w[0], ()))
                alias = next((vslots[a] for a in _al if a in vslots), None)
                pick = alias or next((v for k, v in vslots.items() if k != SHADOW_SLOT), next(iter(vslots.values())))
                w[3] = pick[1][3]
                fill = TEXTURE_FILL.get(vname.split(b':')[-1].decode('latin-1'))
                if alias is None and w[0] in getattr(ctx, 'slot_fill_extra', {}):  # (a slot the PC's shader does not have: a neutral texture)
                    w[3] = (pick[1][3][0], pick[1][3][1], ctx.slot_fill_extra[w[0]])
                if fill is not None and pick is vslots.get(SHADOW_SLOT):
                    w[3] = (pick[1][3][0], pick[1][3][1], fill)
                _names = ('gAlbedoTexture', 'gDiffuseTexture', 'gNormalTexture', 'gSpecularTexture', 'gReflection', 'gReflectionTexture',
                          'gLitSphere', 'gLitSphereTexture', 'gAfterburnerTexture', 'gMasksTexture', 'gOverlay', 'gShadowTexture',
                          'gDetailTexture', 'gEmissiveTexture', 'gGradient', 'gReflectionLitSphereTexture')
                _slot = next((n for n in _names if fnv1(n) == w[0]), '%08x' % w[0])
                if alias is None:  # (an alias is the same role under another name: not an issue)
                    MATERIAL_ISSUES.append((vname.decode('latin-1'), m.group(1).decode(), '%08x' % ash, 'texture slot',
                                            ('shadow texture' if pick is vslots.get(SHADOW_SLOT) else 'another Vita texture') + ' in ' + _slot))
                if stats is not None:
                    stats['template slot without a Vita texture'] += 1
            B.add(s, w)
        else:
            cb = next((k for k, (b, ww, d) in tcb.items() if d == s), None)
            # the PC lit-sphere materials' gParams as the template's gFresnelParams, from whichever PC cbuffer holds it (owner,
            # 2026-12-04: Burning Rangers' central panels still "go black at certain angles" - capture 5030, central_e drawn with the
            # template's 30 0.1 1.2 0: pc_model.remap_cbuffer saw only the PC cbuffer of the same key, and gParams is in another)
            pcd0 = getattr(ctx, 'pc_cbdescs', None)
            if pcd0 is not None and cb is not None:
                import pc_model
                gfix = pc_model.fresnel_from_gparams(vp, vcb, pcd0, tp.p[s:tp.end[s]], tcb[cb][1], ctx.shader_res[ash])
                if gfix is not None:
                    if vcb.get(cb, (0, 0, None))[2] is not None:
                        vd = vcb[cb][2]
                        base = pc_model.remap_cbuffer(vp.p[vd:vp.end[vd]], vcb[cb][1], pcd0, tp.p[s:tp.end[s]], tcb[cb][1], ctx.shader_res[ash])
                    else:
                        base = bytearray(tp.p[s:tp.end[s]])
                    o, vals = gfix
                    struct.pack_into('<4f', base, o, *vals)
                    ufix = pc_model.unlit_from_gparams(vp, vcb, pcd0, tcb[cb][1], ctx.shader_res[ash]) if b'blinnparallaxfresnellitsphere_dnse' in bytes(tp.p) else None
                    if ufix is not None and ufix[0] + 16 <= len(base):
                        struct.pack_into('<2f', base, ufix[0], *ufix[1][:2])
                        struct.pack_into('<f', base, ufix[0] + 12, ufix[1][2])
                    if stats is not None:
                        stats['PC gParams as gFresnelParams'] += 1
                    B.add(s, raw=bytes(base))
                    continue
            if cb is not None and vcb.get(cb, (0, 0, None))[2] is not None and m.group(1).decode() not in ctx.SHADER_OVERRIDES:
                vd = vcb[cb][2]
                data = vp.p[vd:vp.end[vd]]
                tdata = tp.p[s:tp.end[s]]
                # a PC material's cbuffer can be shorter than the template's (Amy's b0: colour + specular, 32 bytes): taken
                # by name all the same, else its colour stayed the template's grey (owner, 2026-11-02)
                if len(data) >= len(tdata) or getattr(ctx, 'pc_cbdescs', None) is not None:
                    raw = bytearray(data[:len(tdata)])  # same layout in both builds (P2 check: 7414/7510 equal)
                    pcd = getattr(ctx, 'pc_cbdescs', None)
                    if pcd is not None:  # PC materials pad every constant to 16 bytes: by name, tools/pc_model.py
                        import pc_model
                        raw = pc_model.remap_cbuffer(data, vcb[cb][1], pcd, tdata, tcb[cb][1], ctx.shader_res[ash])
                        # ... or the Vita material's own constants, where a PC material should look as the Vita one did
                        # (ctx.vita_cb_for_pc, set by the caller: Billy Hatcher's crystals - owner, 2026-11-28: they lost their
                        # glow; the PC vegetation bake (11-23) brought the PC's crystal_a-c, tuned for the PC's lighting)
                        vk = getattr(ctx, 'vita_cb_for_pc', {}).get(vname.split(b':')[-1].decode('latin-1'), {}).get(cb)
                        if vk is not None and len(vk) >= len(tdata):
                            raw = bytearray(vk[:len(tdata)])
                            if stats is not None:
                                stats['PC material given the Vita constants'] += 1
                    scroll = next((v for pat, v in ctx.UV_SCROLL if re.search(pat, vname.decode('latin-1'))), None)
                    if scroll is not None and cb == 'b3' and len(raw) >= 16:
                        struct.pack_into('<f', raw, 8, 4096.0 + (scroll + 5.0) * 100.0)
                        if stats is not None:
                            stats['materials given a texture scroll'] += 1
                    # racer / menu-character highlight strength (b0 = gSpecularColour: x strength, w power): the Vita's
                    # 0.5 (Ulala, Amigo) drawn by mobile's per-vertex highlight swept a bright light over the bodies at
                    # character select (owner, 2026-10-26); mobile's own racers use ~0.01 (Sonic). ctx.spec_scale is set
                    # by the caller for racer and front-end scenes.
                    sc = getattr(ctx, 'spec_scale', 1.0)
                    if sc != 1.0 and cb == 'b0' and len(raw) >= 16 and re.search(r'_u_[pb]_', m.group(1).decode()):
                        struct.pack_into('<f', raw, 0, struct.unpack_from('<f', raw, 0)[0] * sc)
                        if stats is not None:
                            stats['racer highlight strength scaled'] += 1
                    # a PC material without animation on the ticker stand-in (saartplus_build PC_TRACK_STILL_TICKERS): the template's
                    # gAnimParams / gAnimParamsBase (-5 1 5 0) step the glow and the albedo a fifth of the texture 5 times a second. Rates (z, w) 0
                    if cb == 'b0' and m.group(1).decode() in getattr(ctx, 'still_tickers', ()) and len(raw) >= 72:
                        for fi in (10, 11, 16, 17):
                            struct.pack_into('<f', raw, 4 * fi, 0.0)
                        if stats is not None:
                            stats['ticker stand-ins held still'] += 1
                    for fi, val in hand_constants(ctx, vname).get(cb, {}).items():
                        if 4 * fi + 4 <= len(raw):
                            struct.pack_into('<f', raw, 4 * fi, val)
                            if stats is not None:
                                stats['material constants set by hand'] += 1
                    k = colour_scale(ctx, vname)
                    if k and cb == 'b2':
                        struct.pack_into('<3f', raw, 0, *(x * (k[i] if isinstance(k, tuple) else k) for i, x in enumerate(struct.unpack_from('<3f', raw, 0))))
                        if stats is not None:
                            stats['material colour scaled by hand'] += 1
                    B.add(s, raw=bytes(raw))
                    continue
                MATERIAL_ISSUES.append((vname.decode('latin-1'), m.group(1).decode(), '%08x' % ash, 'constants ' + cb,
                                        'template defaults: ' + ' '.join('%g' % x for x in struct.unpack_from(
                                            '<%df' % min(8, len(tp.p[s:tp.end[s]]) // 4), tp.p, s))))
                if stats is not None:
                    stats['cbuffer data shorter than the template'] += 1
            patch = ctx.OVERRIDE_CONSTANTS.get(m.group(1).decode(), {}).get(cb) if cb is not None else None
            hand = hand_constants(ctx, vname).get(cb) if cb is not None else None
            if hand and not patch:  # constants set by hand on a material whose own cbuffer was not taken (railslime)
                tdata = bytearray(tp.p[s:tp.end[s]])
                for fi, val in hand.items():
                    if 4 * fi + 4 <= len(tdata):
                        struct.pack_into('<f', tdata, 4 * fi, val)
                if stats is not None:
                    stats['material constants set by hand'] += 1
                B.add(s, raw=bytes(tdata))
                continue
            if patch:
                tdata = bytearray(tp.p[s:tp.end[s]])
                tdata[:len(patch)] = patch
                B.add(s, raw=bytes(tdata))
                continue
            k = colour_scale(ctx, vname) if cb == 'b2' else None
            if k and len(tp.p[s:tp.end[s]]) >= 12:  # (a colour scaled by hand on template defaults)
                tdata = bytearray(tp.p[s:tp.end[s]])
                struct.pack_into('<3f', tdata, 0, *(x * k for x in struct.unpack_from('<3f', tdata, 0)))
                if stats is not None:
                    stats['material colour scaled by hand'] += 1
                B.add(s, raw=bytes(tdata))
                continue
            B.add(s, w)
    if stats is not None:
        stats['materials'] += 1
        stats['vita slots dropped'] += len(set(vslots) - set(tslots))
    payload, fixups = B.build()
    return Resource(MATERIAL_TYPE, ANDROID_VERSION, tmpl.header, payload, fixups, b''), ash


# ---- generic: learned per-block maps (tools/res_graph.py learn) for the remaining types -----------------------------
def is_node_header(w):
    """A scene node's first block: {.., name offset, 0x87 | 0x2187, .., hash, 0, ->name, 0, ->data, 0 (word 11), ..}.
    v34 -> v39 for these: a 0 inserted at word 7 and word 11 (0) dropped (tools/tests/node_header_check.py: the rule
    reproduces the Android header words 0-16 for 62 of the 66 paired node types; the others have learned maps)."""
    # flags: bit 0 = node switched on; switched-off nodes (0x86 / 0x2086 / 0x2186: Burning Rangers' lights, folders)
    # have the same layout
    return (len(w) >= 16 and isinstance(w[3], int) and w[3] | 1 in (0x87, 0x2087, 0x2187) and isinstance(w[7], tuple)
            and isinstance(w[9], tuple) and w[11] == 0)


class LearnedConverter:
    """Converts resources of one type with block maps learned from the resources present in both builds: for a
    Vita block with field-kind signature S, the Android signature it most often became and the word map for it
    (Android word <- Vita word j | constant). Words the map cannot explain keep the Vita word at the same index
    (or 0) and are counted in .unexplained."""

    def __init__(self, rtype):
        import pickle
        import res_graph
        self.rtype = rtype
        cache = os.path.join(ROOT, 'out', 'cache', 'learned_%08x.pickle' % rtype)  # gitignored; delete to relearn
        if os.path.exists(cache):
            with open(cache, 'rb') as f:
                npairs, kinds = pickle.load(f)
        else:
            npairs, kinds = res_graph.learn(rtype)
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache, 'wb') as f:
                pickle.dump((npairs, kinds), f)
        self.npairs = npairs
        best = {}
        for (sv, sa), k in kinds.items():
            if sv not in best or k['n'] > best[sv][1]['n']:
                best[sv] = (sa, k)
        self.best = best
        self.unexplained = collections.Counter()
        self.unknown_blocks = collections.Counter()
        self.unaligned_kept = 0  # payloads with unaligned blocks that are not a pure data tail (read as words)
        self.node_header_fallback = 0
        self.null_pointer_matches = 0  # blocks converted with a learned map whose pointer is null here  # node payloads converted by the generic node header rule (no pairs)

    @staticmethod
    def sig(words):
        return ''.join('v' if isinstance(w, int) else w[0] for w in words)

    @staticmethod
    def data_tail(vp):
        """Start of the byte-packed data at the end of a payload (names and small byte blocks; pointers into it at any
        byte offset), or None: the last word-aligned block start at or before the first unaligned one, if no fixup
        lies at or after it. Such a tail is copied byte for byte: reading it as words would misplace every block."""
        odd = [s for s in vp.starts if s % 4]
        if not odd:
            return None
        t = max(s for s in vp.starts if s % 4 == 0 and s <= odd[0])
        return t if not any(o >= t for o in vp.fix) else None

    def convert(self, r):
        vp = VitaPayload(r)
        B = Builder()
        tail = self.data_tail(vp)
        if tail is None and any(s % 4 for s in vp.starts):
            self.unaligned_kept += 1
        if tail is not None:
            vp.merge(tail, len(vp.p) - tail)  # pointers into the tail: ('p', tail, byte offset)
        for s in vp.starts:
            if tail is not None and s >= tail:
                if s == tail:
                    B.add(s, raw=r.payload[tail:])
                continue
            w = vp.words(s)
            sv = self.sig(w)
            hit = self.best.get(sv)
            if hit is None:  # a learned block that differs only by null pointers (0 where the pairs had a pointer)
                near = [k for k in self.best if len(k) == len(sv) and all(
                    a == b or (a == 'p' and b == 'v' and w[i] == 0) for i, (a, b) in enumerate(zip(k, sv)))]
                if near:
                    hit = self.best[min(near, key=lambda k: sum(a != b for a, b in zip(k, sv)))]
                    self.null_pointer_matches += 1
            if hit is None:
                self.unknown_blocks[len(w)] += 1
                if s == 0 and is_node_header(w):  # scene node without learned pairs: the generic node header change
                    w = w[:7] + [0] + w[7:11] + w[12:]
                    self.node_header_fallback += 1
                elif sv.startswith('vpv') and len(w) >= 3 and w[2] == 1:  # the common header change only
                    w = [w[0], w[2], w[1]] + w[3:]
                B.add(s, w)
                continue
            sa, k = hit
            m = k['map']
            if sa == sv and all(x == ('vita', i) for i, x in enumerate(m)) and not any(
                    o in vp.fix for o in range(s, vp.end[s], 4)):
                B.add(s, raw=vp.p[s:vp.end[s]])  # unchanged data block: exact bytes (no word re-mapping)
                continue
            out = []
            for i, m in enumerate(k['map']):
                if m is None:
                    self.unexplained[(sv, i)] += 1
                    out.append(w[i] if i < len(w) and isinstance(w[i], int) else 0)
                elif m[0] == 'vita':
                    out.append(w[m[1]])
                else:
                    out.append(m[1] if sa[i] == 'v' else (w[i] if i < len(w) else 0))
            B.add(s, out)
        payload, fixups = B.build()
        return Resource(r.type, ANDROID_VERSION, r.header, payload, fixups, r.gpu)


# ---- whole scenes ---------------------------------------------------------------------------------------------------
VITA_SHADER_TYPES = (SHADER_TYPE, CBDESC_TYPE, PACK_TYPE)
SKELETON_TYPE = 0x00b85a11  # Vita-compiled (GXM): replaced by the Android ones


class SceneConverter:
    """Converts whole Vita scenes; keeps the learned converters and the material context between scenes."""

    def __init__(self):
        self.ctx = MaterialContext()
        self.learned = {}
        self.report = collections.Counter()

    def convert(self, cpu, gpu, keep=None):
        """keep: optional set of resource positions (indices in the scene) to convert; others are left out."""
        out, deps, seen = [], [], set()
        insert_at = None
        for idx, r in enumerate(read_scene(cpu, gpu)):
            if keep is not None and idx not in keep:
                continue
            if r.type in VITA_SHADER_TYPES:
                self.report['vita shader chunks dropped'] += 1
                continue
            if r.type == TEXTURE_TYPE:
                out.append(convert_texture(r))
                continue
            if insert_at is None:
                insert_at = len(out)  # Android scenes: shaders after the textures, before the first material
            if r.type == MODEL_TYPE:
                out.append(convert_model(r, character=getattr(self.ctx, 'character', False)))
            elif r.type == SKELETON_TYPE:
                out.append(header_swap(r))  # tools/tests/header_swap_check.py: only the header changed
            elif r.type == ANIM_TYPE:
                out.append(convert_anim(r))  # tools/tests/anim_check.py
            elif r.type == WATER13_RENDERABLE:
                out.append(convert_water13_renderable(r))  # tools/tests/water13_check.py
            elif r.type == WATER13_SIMULATION:
                out.append(convert_water13_simulation(r))
            elif r.type in NODE_RULE_TYPES:
                out.append(convert_node_rule(r))
            elif r.type == LIGHT_TYPE:
                out.append(convert_light(r))  # tools/tests/light_check.py
            elif r.type == PVS_TYPE:
                out.append(convert_pvs(r))  # tools/tests/pvs_check.py
            elif r.type == COLLISION_TYPE:
                out.append(convert_collision(r))  # tools/tests/collision_check.py
            elif r.type == MATERIAL_TYPE:
                c, ash = convert_material(r, self.ctx, self.report)
                out.append(c)
                for d in self.ctx.deps_for(r.name_hash, ash):
                    if (d.type, d.name_hash) not in seen:
                        seen.add((d.type, d.name_hash))
                        deps.append(d)
            else:
                if r.type not in self.learned:
                    self.learned[r.type] = LearnedConverter(r.type)
                out.append(self.learned[r.type].convert(r))
            self.report['converted %08x' % r.type] += 1
        order = {CBDESC_TYPE: 0, PACK_TYPE: 1, SHADER_TYPE: 2}  # Android order: cbdescs, shader packs, shaders
        deps.sort(key=lambda d: order[d.type])
        at = insert_at if insert_at is not None else len(out)
        return out[:at] + deps + out[at:]


LIGHT_TYPE = 0x028a6c56  # SeDefinitionLightNode


def convert_light(r):
    """Light definitions: the generic node header change, and the Android class is 16 bytes larger: 4 zero words
    after the Vita fields, the string tail moved by 16 (word 2 = its offset). Checked on the suns of 10 tracks
    (tools/tests/light_check.py); without it the last light parameters were read from the name strings (Monkey Ball:
    every racer black, 2026-10-21)."""
    vp = VitaPayload(r)
    B = Builder()
    tail = LearnedConverter.data_tail(vp)
    if tail is not None:
        vp.merge(tail, len(vp.p) - tail)
    for s in vp.starts:
        if tail is not None and s >= tail:
            if s == tail:
                B.add(s, raw=r.payload[tail:])
            continue
        w = vp.words(s)
        if s == 0:
            if not is_node_header(w):
                raise ValueError('light without the node header')
            w = w[:7] + [0] + w[7:11] + w[12:] + [0, 0, 0, 0]
            w[2] = w[2] + 16
        B.add(s, w)
    payload, fixups = B.build()
    return Resource(r.type, ANDROID_VERSION, r.header, payload, fixups, r.gpu)


WATER13_RENDERABLE, WATER13_SIMULATION = 0x007ef20d, 0x0ebcf239
NODE_RULE_TYPES = {0x0a2fb64c, 0x0b921225, 0x0a0bfb05, 0x03b1d580}  # water13 parts / wave generators: generic node rule


def _rebuild(r, first_block, other_block=None, align=False):
    """Payload rebuilt block by block: first_block(words) for block 0, other_block(start, words) -> words for the
    rest (None = unchanged); a byte-packed tail is copied as is."""
    vp = VitaPayload(r)
    B = Builder()
    pos = 0
    tail = LearnedConverter.data_tail(vp)
    if tail is not None:
        vp.merge(tail, len(vp.p) - tail)
    for s in vp.starts:
        if tail is not None and s >= tail:
            if s == tail:
                B.add(s, raw=r.payload[tail:])
            continue
        w = vp.words(s)
        if s == 0:
            w = first_block(w)
        elif other_block is not None:
            w = other_block(s, w, vp) or w
        a = 4
        if align:  # string blocks give up zero padding so that the next block keeps its Vita offset (Android's layout)
            raw = struct.pack('<%dI' % len(w), *w) if all(isinstance(x, int) for x in w) else b''
            z = raw.find(b'\0')
            text = z > 0 and all(32 <= c < 127 for c in raw[:z]) and not any(raw[z:])
            a = 4 if text else 16 if s % 16 == 0 else 8 if s % 8 == 0 else 4
            pos = (pos + a - 1) // a * a
            nxt = vp.end[s]
            if text and nxt - pos < 4 * len(w):
                n = struct.pack('<%dI' % len(w), *w).index(b'\0') // 4 + 1
                w = w[:max(n, (nxt - pos) // 4)]
            pos += 4 * len(w)
        B.add(s, w, alignment=a)
    payload, fixups = B.build()
    return Resource(r.type, ANDROID_VERSION, r.header, payload, fixups, r.gpu)


def convert_node_rule(r):
    c = _rebuild(r, lambda w: w[:7] + [0] + w[7:11] + w[12:] if is_node_header(w) else w)
    c.payload = c.payload[:len(r.payload)]  # same size; a payload ending mid-word stays unpadded
    return c


def convert_water13_simulation(r):
    """Water13 simulation: header V {hash, ->name, 1, n, 2 matrices (32), dx, dy, 0, ->a, ->b, 0, 0, f} -> A {hash, 1,
    ->name, n, dx, dy, f, 0, matrices, 0, ->a, ->b, 0, 0}; BVH nodes (48 bytes) V {min, max, leaf, ->l, ->r, 0} ->
    A {min, max, ->l, ->r, leaf, 0} (tools/tests/water13_check.py)."""
    def head(w):
        if len(w) != 44:
            raise ValueError('water13 simulation header of %d words' % len(w))
        return [w[0], w[2], w[1], w[3], w[36], w[37], w[43], 0] + w[4:36] + w[38:43]

    def node(s, w, vp):
        if len(w) in (11, 12) and isinstance(w[8], int) and not isinstance(w[3], tuple):  # 11: the unpadded last node
            return w[:8] + [w[9], w[10], w[8]] + w[11:]
        return None
    return _rebuild(r, head, node, align=True)


# texture repeats per world unit (not in the Vita data). 1/64 first (the shared tracks' mobile values, 1/48..1/80):
# with the Vita normal maps and glint settings the glints and ripples came out tiny and repeated densely next to the
# console version's broader waves and flecks (owner + device traces, 2026-10-22): 3x larger features.
WATER13_UV_SCALE = 1 / 192
WATER13_PC_UVS = False  # set per track by saartplus_build: tracks drawn with the PC water (runtime/gl_pcwater.cpp)


# Water13 simulation vertices (80 bytes: position, two axes, +12 fill distance, +14 depth, ..., +16..19 colour rgba).
# The Vita fades each strip's edges (field 11 = 0 / 1 across the strip) to a dark, low-alpha colour (Samba Studios'
# chilli: (0.096, 0, 0, 0.3) against (4, 0.4, 0, 0.5); its canal: alpha 0.1 against 0.83). The mobile water shader draws
# the colour's alpha as opacity, so those edges came out see-through - the pit floor showing blue next to the ramp, the
# dark canal bed under the canal (owner, Vita footage: opaque to the edges, 2026-10-27). Mobile hand-retuned the same
# field on its shared tracks (alpha ~0.9-1.0, dark colours lifted ~+0.1). Here: a vertex whose alpha is below 75% of
# the surface's highest takes the colour and alpha of the nearest vertex above it, and every colour is lifted by
# WATER13_COLOUR_LIFT.
# Only on the surfaces listed (owner, 2026-10-28: Seaside Hill's sea lost the Vita's transparency - the manta rays
# under it no longer showed - when this ran on every surface): the Vita's low alpha is see-through on purpose on most
# tracks (Seaside Hill 0.2..0.9, Billy Hatcher 0..0.7, NiGHTS 0.3..0.8, ...), and field 11 does not tell faded edges
# from it (Samba's canal fades mid-strip, f11 0.38..0.60). Samba Studios' chilli c7b3cb31 and canal 5592381f only.
WATER13_EDGE_FIX = True
WATER13_EDGE_FIX_SURFACES = {0xc7b3cb31, 0x5592381f}
WATER13_COLOUR_LIFT = 0.1
# per surface (name hash): its vertex colour x this after the lift (owner, 2026-11-16: Graveyard Gig's poison water, visible
# once the black haze was off, blew out neon green - capture 6413: two water layers write green up to 1.18 at the tap)
WATER13_COLOUR_SCALE = {0xc7c751a1: 0.6, 0xe5c25df8: 0.6, 0xf6e888ab: 0.6}


def _water13_vertex_colours(w, edges=True, scale=1.0):
    n = len(w) // 20
    v = [list(struct.unpack('<20f', struct.pack('<20I', *[x if isinstance(x, int) else 0 for x in w[i * 20:(i + 1) * 20]])))
         for i in range(n)]
    if any(isinstance(x, tuple) for x in w):
        return None
    amax = max(x[19] for x in v)
    solid = [x for x in v if x[19] >= 0.75 * amax]
    if amax <= 0 or not solid:
        return None
    out = []
    for x in v:
        if edges and x[19] < 0.75 * amax:
            near = min(solid, key=lambda y: (y[0] - x[0]) ** 2 + (y[1] - x[1]) ** 2 + (y[2] - x[2]) ** 2)
            x = x[:16] + near[16:20]
        x = x[:16] + [(c + WATER13_COLOUR_LIFT) * scale for c in x[16:19]] + [x[19]]
        out += list(struct.unpack('<20I', struct.pack('<20f', *x)))
    return out


def convert_water13_renderable(r):
    """Water13 renderable (version 12 -> 13): header V {hash, ->name, 1, 12, 7 floats, 9 x 0, dx, dy, ->a, ->b, 4 x 0,
    ->c, 7 x 0} -> A {hash, 1, ->name, 0, 13, dx, dy, 0, 7 floats, 9 x 0, ->a, 0, ->b, 5 x 0, ->c, 7 x 0}; the tile
    records (block ->a) grow from 28 to 36 words: 8 floats (4 corner UVs of the flow map, which the mobile exporter
    computed per tile) are appended: corner (u, v) of fields 20-27 times (s, -s), shifted by an integer per tile;
    s is not in the Vita data, WATER13_UV_SCALE stands in (tools/tests/water13_check.py)."""
    recs = {}

    def head(w):
        if len(w) != 36:
            raise ValueError('water13 renderable header of %d words' % len(w))
        recs['at'] = w[23][1] + w[23][2] if isinstance(w[23], tuple) else None
        recs['verts'] = w[22][1] + w[22][2] if isinstance(w[22], tuple) else None
        return ([w[0], 1, w[1], 0, w[3] + 1, w[20], w[21], 0] + w[4:11] + w[11:20] + [w[22], 0, w[23]] + w[24:28] + [0]
                + [w[28]] + w[29:36])

    def other(s, w, vp):
        if s == recs.get('verts') and WATER13_EDGE_FIX and len(w) % 20 == 0:
            return _water13_vertex_colours(w, r.name_hash in WATER13_EDGE_FIX_SURFACES,  # colour lift everywhere
                                           WATER13_COLOUR_SCALE.get(r.name_hash, 1.0))
        if s == recs.get('at'):
            if len(w) % 28:
                raise ValueError('water13 tile block of %d words' % len(w))
            out = []
            if WATER13_PC_UVS:  # the surface's own UVs (vertex fields 7, 11), which the PC water's flow and ripple scales expect
                for k in range(0, len(w), 28):
                    rec = w[k:k + 28]
                    corners = struct.unpack('<4H', struct.pack('<2I', rec[0], rec[1]))
                    uvs = [c for i in corners for c in struct.unpack_from('<f', r.payload, recs['verts'] + 80 * i + 28) +
                           struct.unpack_from('<f', r.payload, recs['verts'] + 80 * i + 44)]
                    out += rec + list(struct.unpack('<8I', struct.pack('<8f', *uvs)))
                return out
            for k in range(0, len(w), 28):
                rec = w[k:k + 28]
                u = struct.unpack('<4f', struct.pack('<4I', *rec[20:24]))
                v = struct.unpack('<4f', struct.pack('<4I', *rec[24:28]))
                x = [WATER13_UV_SCALE * a for a in u]
                y = [-WATER13_UV_SCALE * b for b in v]
                ox, oy = math.floor(min(x)), math.floor(min(y))
                out += rec + list(struct.unpack('<8I', struct.pack('<8f', *[c for i in range(4) for c in (x[i] - ox, y[i] - oy)])))
            return out
        return None
    return _rebuild(r, head, other)


PVS_TYPE = 0x064ac36b  # SlPvsData: visibility volumes (GetPvsVolume 0x6c39c8, SeWindowNode::UpdatePvsVolume 0x3ad5a4)


def convert_pvs(r):
    """PVS data: only the header changes. V {hash, ->name, 1, ->tree, nvol, ->volumes, 0, n2, ->b3, n3, ->b4}
    -> A {hash, 1, ->name, ->tree, ->volumes, ->b3, ->b4, nvol, 0, n2, n3} (pointers first). The kd-tree (12-byte
    nodes, s16 children, leaf index lists) and the 64-byte volume matrices read by GetPvsVolume have the same layout in
    both builds; blocks 3 and 4 are copied (tools/tests/pvs_check.py compares the headers on 13 tracks)."""
    vp = VitaPayload(r)
    B = Builder()
    tail = LearnedConverter.data_tail(vp)
    if tail is not None:
        vp.merge(tail, len(vp.p) - tail)
    for s in vp.starts:
        if tail is not None and s >= tail:
            if s == tail:
                B.add(s, raw=r.payload[tail:])
            continue
        w = vp.words(s)
        if s == 0:
            if len(w) != 11 or w[2] != 1 or any(not isinstance(w[k], tuple) for k in (1, 3, 5, 8, 10)):
                raise ValueError('PVS header not as expected')
            w = [w[0], 1, w[1], w[3], w[5], w[8], w[10], w[4], w[6], w[7], w[9]]
        B.add(s, w)
    payload, fixups = B.build()
    return Resource(r.type, ANDROID_VERSION, r.header, payload, fixups, r.gpu)


COLLISION_TYPE = 0x0bb762d5  # collision meshes: {header, collision {materials, trees {AABB nodes, triangle list}}}


def convert_collision(r):
    """Collision mesh (0bb762d5). Vita v34 packs the tree structures from wherever the material names end (odd offsets);
    Android v39 aligns them, puts pointers first and widens the nodes:
      header   V {hash, 0, 1, 3, hash, ->name, 0, ->coll}      A {hash, 1, ->name, ->name, ->coll, 3, hash, 0 x 5}
      coll     V {nmat, ->mats, ntree, ->trees}                 A {->mats, ->trees, nmat, ntree}
      material V {a, b, colour, ->name}                         A {->name, a, b, colour}
      trees    V ntree x {t, nnodes, d, ->nodes, ntri, ->tris}; each node array is preceded by {nnodes, depth}  A ntree x {->nodes, ->tris, t', nnodes, d, ntri}; {nnodes, depth} before each node array (tree 0: right
               after the records; later trees: right after the previous tree's triangles); nodes 16-aligned;
               triangles kept in their stored order
      node     V {min xyz, max xyz, s16 a, s16 b, c, d} (36)     A {min xyz 0, max xyz 0, a, b, c, d} (48, a/b sign-extended)
      tri ref  V {k, ->tri, m}                                  A {->tri, m, k}
      triangle 40 bytes, unchanged.
    Found by comparing the same meshes in both builds (tools/tests/collision_check.py)."""
    p = r.payload
    u = lambda o: struct.unpack_from('<I', p, o)[0]
    fix = {o for o, i in r.fixups}
    W = lambda o: ('p', 'raw', u(o))  # placeholder, replaced below
    B = Builder()
    hdr = [u(4 * k) for k in range(8)]
    coll = hdr[7]
    nmat, mats, ntree, trees = u(coll), u(coll + 4), u(coll + 8), u(coll + 12)
    name = p[hdr[5]:p.index(b'\0', hdr[5]) + 1]
    B.add('R', [hdr[0], 1, ('p', 'name', 0), ('p', 'name', 0), ('p', 'coll', 0), hdr[3], hdr[4], 0, 0, 0, 0, 0])
    B.add('coll', [('p', 'mats', 0), ('p', 'trees', 0), nmat, ntree])
    B.add('mats', [('p', 'mat%d' % k, 0) for k in range(nmat)])
    for k in range(nmat):  # Android: every material record, then every name
        m = u(mats + 4 * k)
        B.add('mat%d' % k, [('p', 'matname%d' % k, 0), u(m), u(m + 4), u(m + 8)])
    for k in range(nmat):
        m = u(mats + 4 * k)
        mname = p[u(m + 12):p.index(b'\0', u(m + 12)) + 1]
        B.add('matname%d' % k, raw=mname + bytes(-len(mname) % 4))
    B.add('trees', [('p', 'treerecs', 24 * t) for t in range(ntree)])
    first = u(trees)  # Vita tree records are contiguous (6 words each), followed by 2 words for the whole collision
    recs, after = [], []
    for t in range(ntree):
        tw = [u(first + 24 * t + 4 * k) for k in range(6)]
        recs += [('p', 'nodes%d' % t, 0), ('p', 'tris%d' % t, 0), TREE_KIND.get(tw[0], tw[0]), tw[1], tw[2], tw[4]]
        after.append(tw)
    recs += [after_nodes_hdr for after_nodes_hdr in (u(first + 24 * ntree), u(first + 24 * ntree + 4))]  # tree 0 {nnodes, depth}
    B.add('treerecs', recs)
    for t, tw in enumerate(after):
        nnodes, nodes, ntri, tris = tw[1], tw[3], tw[4], tw[5]
        out = []
        if tw[0] == 2:  # a PC mesh (owner, 2026-12-01: the PC gangways converted as Vita ones - "the ramp has no collision"): its
            # trees are already the Android kind with 48-byte nodes {centre xyz 0, half xyz 0, a, b, c, d} - copied as they are
            for n in range(nnodes):
                out += list(struct.unpack_from('<12I', p, nodes + 48 * n))
        for n in range(nnodes if tw[0] != 2 else 0):
            o = nodes + 36 * n
            f = struct.unpack_from('<6I', p, o)
            ab = u(o + 24)
            sx = lambda v: v | 0xffff0000 if v & 0x8000 else v  # 16-bit child/leaf indices, -1 = none
            out += [f[0], f[1], f[2], 0, f[3], f[4], f[5], 0, sx(ab & 0xffff), sx(ab >> 16), u(o + 28), u(o + 32)]
        if t:  # node arrays start with {nnodes, depth}: tree 0's follows the tree records, later ones the previous
            B.add('nhdr%d' % t, [nnodes, tw[2]])  # tree's last triangle (2,598 Android cases)
        B.add('nodes%d' % t, out, alignment=16)  # AABB nodes 16-byte aligned (as Android)
        tri_at = [u(tris + 12 * n + 4) for n in range(ntri)]
        lo, hi = (min(tri_at), max(tri_at) + 40) if tri_at else (0, 0)
        refs = []
        for n in range(ntri):
            o = tris + 12 * n
            refs += [('p', 'trigs%d' % t, u(o + 4) - lo), u(o + 8), u(o)]
        B.add('tris%d' % t, refs)
        if ntri:
            B.add('trigs%d' % t, raw=p[lo:hi])  # the tree's triangles (40 bytes each) as stored
    B.add('name', raw=name + bytes(-len(name) % 4))
    payload, fixups = B.build()
    return Resource(r.type, ANDROID_VERSION, r.header, payload, fixups, r.gpu)


TREE_KIND = {3: 2}  # tree word 0: Vita 3 = Android 2 (tools/tests/collision_check.py)


ANIM_TYPE = 0x0a8f3129  # SlAnimDataSumo: payload {hash, ->name, 1, ->MINA blob, skeleton ref}


def convert_anim(r):
    """Animations: the common header swap, and in the MINA blob the rotation format byte (+0x2c): every Vita animation
    has 5 there but stores its rotations as half floats, which the Android decoder calls format 4
    (SumoAnimEvaluate 0x6a82d8: 4 -> *_Rotation_FastF16, else *_FastS16N = 2.14 fixed point). Found by decoding the
    same animation from both builds with the library's decoder (tools/tests/anim_check.py)."""
    c = header_swap(r)
    p = bytearray(c.payload)
    blobs = [struct.unpack_from('<I', p, o)[0] for o, i in c.fixups if i & 3 == 0 and not i >> 4]
    mina = [b for b in blobs if p[b:b + 4] == b'MINA']
    if len(mina) != 1 or p[mina[0] + 0x2c] != 5:
        raise ValueError('animation %08x: MINA blob not as expected' % r.name_hash)
    p[mina[0] + 0x2c] = 4
    return Resource(r.type, ANDROID_VERSION, r.header, bytes(p), c.fixups, c.gpu)


def header_swap(r):
    """Types whose only v34 -> v39 change is the resource header: words 1 and 2 swap ({hash, ->name, 1} ->
    {hash, 1, ->name}); the rest of the payload is kept byte for byte (tools/tests/header_swap_check.py)."""
    p = bytearray(r.payload)
    w1, w2 = p[4:8], p[8:12]
    p[4:8], p[8:12] = w2, w1
    fix = sorted(((8 if o == 4 else 4 if o == 8 else o), i) for o, i in r.fixups)
    return Resource(r.type, ANDROID_VERSION, r.header, bytes(p), fix, r.gpu)
