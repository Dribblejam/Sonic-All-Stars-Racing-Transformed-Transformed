"""Vita sky reflection for mobile water shaders that sample a 2D "sphere" map (sSphereEnv).

Mobile's Afterburner water (AfterburnerWaterShaderDefinitionNode, capture 8614 program 79) looks the reflection up in
afterburnersky.tga at uv = 0.5 + 0.45 * (horizontal part of the reflected view ray): a dome picture, zenith in the
centre, horizon at radius 0.45 (the picture reaches 0.5). The Vita water reflects the track's sky cubemap
(hdr_skycubemap.dds, 128x128 RGBA8) instead; the owner wants that sky in the water (2026-10-25). This renders the Vita
cubemap into mobile's dome layout:
  - orientation: of the 8 axis swaps / flips, the one under which mobile's own reflection cube
    (afterburner_envcube_ref.dds) projected the same way best matches mobile's afterburnersky.tga (correlation)
  - brightness: the Vita cube is stored dark (HDR scaled into 8 bits); each channel is scaled so the dome's mean
    matches mobile's afterburnersky.tga mean (the level the mobile shader was tuned for), clamped
The result is a BGRA8 texture resource with a full mip chain, under the name (hash) of afterburnersky.tga.

usage: python tools/sky_sphere.py [out.png]   writes a preview and prints the orientation scores
"""
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import etc1  # noqa: E402
import vita_convert as vc  # noqa: E402

SIZE = 512
RADIUS = 0.45  # shader: env * 0.45 + 0.5
EXPOSURE_BOOST = 1.5
GAIN = 3.70


def cube_faces_vita(r):
    """Vita RGBA8 (GXM 0x0c) cubemap level 0 -> (size, [6 x RGBA bytes]) in GL face order (+X -X +Y -Y +Z -Z)."""
    w = struct.unpack_from('<17I', r.payload, 0)
    W, H, gxm = w[3], w[4], w[9]
    assert gxm >> 24 == 0x0c and W == H, hex(gxm)
    n0 = W * H * 4
    chain = sum(vc.level_size(max(W >> m, 1), max(H >> m, 1), 4, False) for m in range(w[7]))
    stride = vc.align(chain, 0x800)
    return W, [vc.unswizzle_level(r.gpu[f * stride:f * stride + n0], W, H, 4, False) for f in range(6)]


def cube_faces_mobile(r):
    """Mobile ETC1 (engine format 25) cubemap level 0 -> (size, [6 x RGB bytes])."""
    w = struct.unpack_from('<16I', r.payload, 0)
    W, H, fmt, mips = w[3], w[4], w[6], w[7]
    assert fmt == 25 and W == H
    faces, pos = [], 0
    for f in range(6):
        faces.append(etc1.decode(r.gpu[pos:pos + W * H // 2], W, H))
        for m in range(mips):  # skip this face's chain (each level + its guard)
            n = max(1, (max(W >> m, 1) + 3) // 4) * max(1, (max(H >> m, 1) + 3) // 4) * 8
            pos += n + len(vc.guard(n))
    return W, faces


def sample_cube(size, faces, ch, x, y, z):
    """GL cube map lookup, bilinear within the face (owner, 2026-10-25: nearest sampling of the 128-pixel cube made
    stepped columns in the far water's reflection at the horizon), returns 3 floats."""
    ax, ay, az = abs(x), abs(y), abs(z)
    if ax >= ay and ax >= az:
        f, ma, sc, tc = (0, ax, -z, -y) if x > 0 else (1, ax, z, -y)
    elif ay >= az:
        f, ma, sc, tc = (2, ay, x, z) if y > 0 else (3, ay, x, -z)
    else:
        f, ma, sc, tc = (4, az, x, -y) if z > 0 else (5, az, -x, -y)
    fs = (sc / ma + 1) * 0.5 * size - 0.5
    ft = (tc / ma + 1) * 0.5 * size - 0.5
    fs, ft = min(max(fs, 0.0), size - 1.001), min(max(ft, 0.0), size - 1.001)
    i, j = int(fs), int(ft)
    a, b = fs - i, ft - j
    face = faces[f]
    out = [0.0, 0.0, 0.0]
    for di, dj, w in ((0, 0, (1 - a) * (1 - b)), (1, 0, a * (1 - b)), (0, 1, (1 - a) * b), (1, 1, a * b)):
        o = ((j + dj) * size + i + di) * ch
        for c in range(3):
            out[c] += face[o + c] * w
    return out


ORIENTS = [(swap, sx, sz) for swap in (False, True) for sx in (1, -1) for sz in (1, -1)]


def dome(size, faces, ch, orient, out_size, ss=1):
    """Dome picture (RGB floats, row-major) of a cubemap: zenith in the centre, horizon at RADIUS; ss x ss samples
    per pixel."""
    swap, sx, sz = orient
    # beyond the horizon circle the lookup would repeat the horizon ring outwards (radial streaks, seen in the far
    # water's reflection): it fades into the average horizon colour instead
    ring = [sample_cube(size, faces, ch, math.cos(a), 0.02, math.sin(a)) for a in (i * math.pi / 64 for i in range(128))]
    avg = [sum(c[i] for c in ring) / len(ring) for i in range(3)]
    px = []
    for v in range(out_size):
        for u in range(out_size):
            acc = [0.0, 0.0, 0.0]
            for k in range(ss * ss):
                du, dv = (k % ss + 0.5) / ss, (k // ss + 0.5) / ss
                dx = ((u + du) / out_size - 0.5) / RADIUS
                dy = ((v + dv) / out_size - 0.5) / RADIUS
                h = math.hypot(dx, dy)
                out = min(1.0, max(0.0, (h - 1) / 0.08))
                if h > 1:
                    dx, dy, h = dx / h, dy / h, 1.0
                up = math.sqrt(max(0.0, 1 - h * h))
                a, b = (dy, dx) if swap else (dx, dy)
                c = sample_cube(size, faces, ch, sx * a, up, sz * b)
                if out > 0:
                    c = [c[i] * (1 - out) + avg[i] * out for i in range(3)]
                for i in range(3):
                    acc[i] += c[i] / (ss * ss)
            px.append(acc)
    return px


def corr(a, b):
    n = len(a)
    ma = [sum(p[c] for p in a) / n for c in range(3)]
    mb = [sum(p[c] for p in b) / n for c in range(3)]
    sab = saa = sbb = 0.0
    for p, q in zip(a, b):
        for c in range(3):
            x, y = p[c] - ma[c], q[c] - mb[c]
            sab += x * y
            saa += x * x
            sbb += y * y
    return sab / math.sqrt(saa * sbb) if saa and sbb else 0.0


def downsample_rgb(rgb, w, n):
    """RGB(A) bytes w x w -> list of n x n (r, g, b) floats (box filter)."""
    ch = len(rgb) // (w * w)
    k = w // n
    out = []
    for y in range(n):
        for x in range(n):
            acc = [0, 0, 0]
            for yy in range(y * k, y * k + k):
                for xx in range(x * k, x * k + k):
                    o = (yy * w + xx) * ch
                    for c in range(3):
                        acc[c] += rgb[o + c]
            out.append(tuple(a / (k * k) for a in acc))
    return out


def build(vita_cube, mobile_cube, mobile_sky, report=None):
    """-> (BGRA8 level 0 bytes SIZE x SIZE, orientation, scores)."""
    w = struct.unpack_from('<16I', mobile_sky.payload, 0)
    W = w[3]
    msky = etc1.decode(mobile_sky.gpu[:W * W // 2], W, W)
    n = 32
    target = downsample_rgb(msky, W, n)
    ms, mfaces = cube_faces_mobile(mobile_cube)
    mch = len(mfaces[0]) // (ms * ms)
    scores = {o: corr(dome(ms, mfaces, mch, o, n), target) for o in ORIENTS}
    best = max(scores, key=scores.get)
    vs, vfaces = cube_faces_vita(vita_cube)
    img = dome(vs, vfaces, 4, best, SIZE, ss=2)
    mean_t = [sum(p[c] for p in target) / len(target) for c in range(3)]
    mean_v = [sum(p[c] for p in img) / len(img) for c in range(3)]
    gain = [mean_t[c] / mean_v[c] if mean_v[c] > 0 else 1.0 for c in range(3)]
    # one gain for all channels (the Vita sky's hue kept): the luminance ratio
    g = (0.299 * mean_t[0] + 0.587 * mean_t[1] + 0.114 * mean_t[2]) / max(
        1e-6, 0.299 * mean_v[0] + 0.587 * mean_v[1] + 0.114 * mean_v[2])
    # exposure curve rather than a straight gain (owner, 2026-10-25: water darker than the Vita's): colour ->
    # 1 - e^(-k x), k = EXPOSURE_BOOST x the mean-matching gain (lifts the dark zenith more than the bright horizon)
    g = GAIN  # pinned to the gain the owner approved (2026-10-25); the computed one moves with the border fill
    k = g * EXPOSURE_BOOST
    out = bytearray(SIZE * SIZE * 4)
    for i, p in enumerate(img):
        r_, g_, b_ = (min(255, int(round(255 * (1 - math.exp(-k * p[c] / 255))))) for c in range(3))
        out[4 * i:4 * i + 4] = bytes((b_, g_, r_, 255))  # BGRA
    if report is not None:
        report['sky sphere map: orientation %s corr %.3f, gain %.2f' % (best, scores[best], g)] += 1
    return bytes(out), best, scores, g


def mips_bgra(level0, w):
    out, cur, lw = [], level0, w
    while True:
        out.append(cur)
        if lw == 1:
            break
        nw = lw // 2
        nxt = bytearray(nw * nw * 4)
        for y in range(nw):
            for x in range(nw):
                for c in range(4):
                    s = (cur[4 * ((2 * y) * lw + 2 * x) + c] + cur[4 * ((2 * y) * lw + 2 * x + 1) + c] +
                         cur[4 * ((2 * y + 1) * lw + 2 * x) + c] + cur[4 * ((2 * y + 1) * lw + 2 * x + 1) + c])
                    nxt[4 * (y * nw + x) + c] = (s + 2) // 4
        cur, lw = bytes(nxt), nw
    return out


def texture_resource(mobile_sky, level0):
    """afterburnersky.tga's resource (hash, name, header) with our BGRA8 picture and mips."""
    levels = mips_bgra(level0, SIZE)
    gpu = b''.join(l + vc.guard(len(l)) for l in levels)
    w = list(struct.unpack_from('<16I', mobile_sky.payload, 0))
    w[3], w[4], w[5], w[6], w[7], w[8], w[14] = SIZE, SIZE, 1, 1, len(levels), 0, len(gpu)
    payload = struct.pack('<16I', *w) + mobile_sky.payload[0x40:]
    return vc.Resource(mobile_sky.type, mobile_sky.version, mobile_sky.header, payload, mobile_sky.fixups, gpu)


def main(argv):
    import collections
    import pngio
    import saartplus_build as sb
    import vita_pack
    s = vita_pack.mux_streams(vita_pack.read_file(sb.VITA, 'finallevels/afterburner/afterburner.mux.svt'))
    res = vc.read_scene(s[0], s[1])
    vcube = next(r for r in res if r.type == vc.TEXTURE_TYPE and b'/hdr_skycubemap.dds' in r.payload)
    rep = collections.Counter()
    img, best, scores, g = build(vcube, sb.mobile_texture('afterburner', b'afterburner_envcube_ref.dds'),
                                 sb.mobile_texture('afterburner', b'afterburnersky.tga'), rep)
    for o, sc in sorted(scores.items(), key=lambda kv: -kv[1]):
        print('orientation %-22s corr %.3f' % (o, sc))
    print('gain %.2f' % g)
    if len(argv) > 1:
        rgb = bytearray(len(img))
        rgb[0::4], rgb[1::4], rgb[2::4], rgb[3::4] = img[2::4], img[1::4], img[0::4], img[3::4]
        pngio.write_png(argv[1], bytes(rgb), SIZE, SIZE, 4)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
