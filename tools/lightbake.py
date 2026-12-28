"""Stage lights into a Vita track's lightmaps (SAART+).

The Vita lightmaps hold the baked light only; lights the Vita adds at run time (Samba Studios' stage lights) are
missing on mobile, which draws albedo * lightmap * 2 with no per-pixel lights. This tool finds, for every lightmap
texel, the world position and normal of the surface it covers, so that light can be added to it.

Data (Vita scenes, tools/vita_convert.py readers):
  model (031912ca): segments with vertex declarations {stream, offset, type, count, usage, index} (usage 0 position
    float3, 1 normal 4 signed bytes / 127, 3 texcoord half2: index 1 = the lightmap coordinates), 16-bit indices,
    sectors {first index, count}; material references at the model root, a segment's material index in the
    model's render commands (RenderSegment {type, size, segment, lod, material}); a segment
    is lightmapped when its material's name ends _se_ab_tpage_<page> or contains _lightmap_<page>_set (page =
    lightmap index)
  entity instance (0e874eed): the model's placement, world matrix rows at +0x100 (x, y, z axes, translation; row
    vectors: world = x * R0 + y * R1 + z * R2 + T)
  light instance (028a6c56): world matrix as above; +0x160 flags (low byte: 0 ambient, 1 sun, 2 point, 3 spot),
    +0x164 intensity, +0x168 falloff exponent, +0x16c range, +0x170 RGB, +0x180 / +0x184 spot cone angles (degrees)

usage: python tools/lightbake.py preview <track> <out prefix>   (texel coverage + lightmap at the bake resolution)
"""
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import vita_convert as vc  # noqa: E402
import vita_pack  # noqa: E402

VITA = os.path.join(os.path.dirname(__file__), '..', 'vita_data')
ENTITY_INSTANCE_TYPE = 0x0e874eed
ENTITY_DEFINITION_TYPE = 0x0941231b  # SeDefinitionEntityNode
LIGHT_INSTANCE_TYPE = 0x028a6c56
SIZE = {0: 1, 1: 2, 2: 1, 3: 2, 4: 2, 5: 4, 6: 4, 7: 1, 8: 1}


def scene(track):
    s = vita_pack.mux_streams(vita_pack.read_file(VITA, 'finallevels/%s/%s.mux.svt' % (track, track)))
    return vc.read_scene(s[0], s[1])


def segments(r):
    """[(material index (render command list), elements, vertex count, stride, vertex source, vertex base, index data, index offset,
    first index, base vertex, [(first, count)] sector runs)] of a Vita model (layout as tools/tests/decl_check.py)."""
    vp = vc.VitaPayload(r)
    root = vp.words(0, 24)
    m = vp.words(root[3][1])
    nseg, seg_at = m[9], m[10]
    seg_mat = segment_materials(vp, m)
    out = []
    for k in range(nseg):
        s = vp.words(seg_at[1] + seg_at[2] + 0x38 * k, 14)
        dw = vp.words(s[6][1] + s[6][2], 9)
        ep, n = dw[4], dw[3]
        els = []
        for i in range(n):
            a = vp.w[(ep[1] + ep[2]) // 4 + 2 * i]
            b = vp.w[(ep[1] + ep[2]) // 4 + 2 * i + 1]
            els.append((a & 0xff, a >> 16, b & 0xff, (b >> 8) & 0xff, (b >> 16) & 0xff, b >> 24))
        sw = vp.words(s[7][1] + s[7][2], 14)
        count, stride, data = sw[3], sw[4], sw[7]
        src, base = (r.gpu, data[1]) if data[0] == 'g' else (vp.p, data[1] + data[2])
        ib = vp.words(s[10][1] + s[10][2], 15)
        sb = s[5][1] + s[5][2]
        runs = [struct.unpack_from('<2I', vp.p, sb + 0x2c * j + 0x18) for j in range(s[4])]
        out.append((seg_mat.get(k), els, count, stride, src, base, r.gpu, ib[7][1], s[3], s[2], runs))
    return out


def index_sizes(r):
    """Bytes per index (2 or 4) of each of segments(r): the PC's shadow copies of large scenery use 32-bit indices."""
    vp = vc.VitaPayload(r)
    m = vp.words(vp.words(0, 24)[3][1])
    return [vp.words(q[1] + q[2], 15)[4] for q in (vp.words(m[10][1] + m[10][2] + 0x38 * k, 14)[10] for k in range(m[9]))]


def segment_materials(vp, m):
    """{segment: material index} from the model's render command list (model block word 11; command 1
    RenderSegment = {u16 type, u16 size, u16 segment, u16 lod, u16 material, ...})."""
    out = {}
    if not (isinstance(m[11], tuple) and m[11][0] == 'p'):
        return out
    o, n = m[11][1] + m[11][2], 0
    while n < 4096:
        t, sz = struct.unpack_from('<HH', vp.p, o)
        if t == 1:
            seg, lod, mat = struct.unpack_from('<3H', vp.p, o + 4)
            out.setdefault(seg, mat)
        if t == 2 or t not in vc.CMD_SIZES:
            break
        o += sz or 4
        n += 1
    return out


def model_materials(r, mats):
    """Material names referenced by the model root, in order (segment word 1 indexes this list)."""
    vp = vc.VitaPayload(r)
    out = []
    root = vp.words(0, 24 + 64)
    for w in root:
        if isinstance(w, tuple) and w[0] == 'r' and w[1] >> 4 == vc.MATERIAL_TYPE:
            m = mats.get(w[2])
            out.append(m)
    return out


def material_name(r):
    vp = vc.VitaPayload(r)
    return vc._cstr(vp, vp.words(0)[1]).decode('latin-1')


def matrix(p):
    rows = [struct.unpack_from('<3f', p, 0x100 + 16 * k) for k in range(4)]
    return rows


def transform(rows, v, w=1.0):
    return [v[0] * rows[0][a] + v[1] * rows[1][a] + v[2] * rows[2][a] + w * rows[3][a] for a in range(3)]


def lights(res):
    out = []
    for r in res:
        if r.type != LIGHT_INSTANCE_TYPE or len(r.payload) < 0x1a0:
            continue
        p = r.payload
        rows = matrix(p)
        flags = struct.unpack_from('<I', p, 0x160)[0]
        inten, falloff, rng = struct.unpack_from('<3f', p, 0x164)
        col = struct.unpack_from('<3f', p, 0x170)
        cone = struct.unpack_from('<2f', p, 0x180)
        m = re.match(rb'[A-Za-z]+', p[0x1a0:])
        out.append(dict(kind=flags & 0xff, flags=flags, pos=rows[3], axes=rows[:3], intensity=inten, falloff=falloff,
                        range=rng, colour=col, cone=cone, name=m.group(0).decode() if m else '?', res=r))
    return out


FOLDER_TYPE = 0x0efd30b1  # SeInstanceFolderNode


TRIGGER_TYPE = 0x01947262  # TriggerPhantomInstanceNode


def switch_groups(res):
    """({id(resource): folder hash}, {folder hash: (name, header flags)}) for the nodes inside a folder that a trigger
    switches (its hash anywhere in a TriggerPhantomInstanceNode): Samba Studios' Lap_1-3, House of the Dead's
    LapLighting_01 / 02, ... - the nearest such folder above the node. A node names its parent folder by hash (word 5 of
    the folder's header) somewhere in its payload, at any byte offset."""
    folders = {}
    for r in res:
        if r.type == FOLDER_TYPE and len(r.payload) >= 24:
            m = re.match(rb'[A-Za-z0-9_]+', r.payload[0x160:]) if len(r.payload) > 0x160 else None
            folders[struct.unpack_from('<I', r.payload, 20)[0]] = (m.group(0).decode() if m else '',
                                                                  struct.unpack_from('<I', r.payload, 12)[0])
    hashes = set(folders)
    switched = set()
    for r in res:
        if r.type == TRIGGER_TYPE:
            switched |= _hashes_in(r.payload, hashes)
    parent = {}
    for r in res:
        own = struct.unpack_from('<I', r.payload, 20)[0] if len(r.payload) >= 24 else None
        found = _hashes_in(r.payload, hashes) - {own}
        if len(found) == 1:
            parent[id(r)] = found.pop()
            if r.type == FOLDER_TYPE:
                parent[own] = parent[id(r)]
    out = {}
    for r in res:
        h, seen = parent.get(id(r)), set()
        while h is not None and h not in seen:
            seen.add(h)
            if h in switched:
                out[id(r)] = h
                break
            h = parent.get(h)
    return out, {h: folders[h] for h in switched}


IDENTITY = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 0.0)]


def _hashes_in(p, wanted):
    """The hashes of `wanted` that occur in p at any byte offset (references can be unaligned)."""
    out = set()
    for phase in range(4):  # the four byte phases, each read as aligned words
        n = (len(p) - phase) // 4
        if n > 0:
            out.update(wanted.intersection(struct.unpack_from('<%dI' % n, p, phase)))
    return out


def placements(res):
    """{model name hash: [world matrix rows]}. An entity instance names models directly (its definition's hash = the
    model's) or through an entity definition (SeDefinitionEntityNode naming the model) that it names; every model
    so reached gets the instance's matrix. A model no instance reaches is world-space geometry (identity)."""
    models = {r.name_hash for r in res if r.type == vc.MODEL_TYPE}
    via = {}  # non-instance resource hash -> models it names
    for r in res:
        if r.type != ENTITY_DEFINITION_TYPE:  # only entity definitions: area / locator / sky nodes name whole groups
            continue
        hs = _hashes_in(r.payload, models) - {r.name_hash}
        if hs:
            via.setdefault(r.name_hash, set()).update(hs)
    direct, indirect = {}, {}
    for r in res:
        if r.type != ENTITY_INSTANCE_TYPE or len(r.payload) < 0x140:
            continue
        rows = matrix(r.payload)
        for h in _hashes_in(r.payload, models):
            direct.setdefault(h, []).append(rows)
        for d in _hashes_in(r.payload, set(via)):
            for h in via[d]:
                indirect.setdefault(h, []).append(rows)
    # a direct reference wins (Samba Studios: the definition route also reaches models through unrelated instances
    # and moved their texels); the definition route only for models nothing names directly; else world space
    out = {}
    for h in models:
        out[h] = direct.get(h) or indirect.get(h, [])[:1] or [IDENTITY]  # indirect: copies share their lightmap UVs
    return out


def _half(src, o):
    return struct.unpack_from('<e', src, o)[0]


def texel_map(res, page, size):
    """{(tx, ty): (position, normal)} for the lightmap `page` at size x size texels: every lightmapped triangle
    rasterized in its lightmap coordinates (texel centres inside the triangle), position and normal interpolated."""
    mats = {r.name_hash: r for r in res if r.type == vc.MATERIAL_TYPE}
    place = placements(res)
    out = {}
    tags = ('_se_ab_tpage_%d.material' % page, '_lightmap_%d_set' % page)
    for r in res:
        if r.type != vc.MODEL_TYPE or r.name_hash not in place:
            continue
        mlist = model_materials(r, mats)
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in segments(r):
            mat = mlist[mi] if mi is not None and mi < len(mlist) else None
            mname = material_name(mat) if mat is not None else ''
            if not (mname.endswith(tags[0]) or tags[1] in mname):
                continue
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            ne = next((e for e in els if e[4] == 1 and e[5] == 0), None)
            ue = next((e for e in els if e[4] == 3 and e[5] == 1), None)
            if pe is None or ue is None or pe[2] != 5 or ue[2] != 4:
                continue

            def vert(i):
                o = base + i * stride
                pos = struct.unpack_from('<3f', src, o + pe[1])
                uv = (_half(src, o + ue[1]), _half(src, o + ue[1] + 2))
                if ne is not None and ne[2] == 8:
                    nb = struct.unpack_from('<3b', src, o + ne[1])
                    nrm = [x / 127 for x in nb]
                else:
                    nrm = [0.0, 1.0, 0.0]
                return pos, nrm, uv
            for rows in place[r.name_hash]:
                cache = {}
                for a, n in runs:
                    for t in range(first + a, first + a + n - 2, 3):
                        ids = [struct.unpack_from('<H', gpu, ioff + 2 * (t + k))[0] + basev for k in range(3)]
                        if max(ids) >= count:
                            continue
                        vs = []
                        for i in ids:
                            if i not in cache:
                                pos, nrm, uv = vert(i)
                                wp = transform(rows, pos)
                                wn = transform(rows, nrm, 0.0)
                                ln = math.sqrt(sum(x * x for x in wn)) or 1.0
                                cache[i] = (wp, [x / ln for x in wn], (uv[0] * size, uv[1] * size))
                            vs.append(cache[i])
                        _raster(vs, size, out)
    return out


def _raster(vs, size, out):
    (p0, n0, a), (p1, n1, b), (p2, n2, c) = vs
    xs, ys = (a[0], b[0], c[0]), (a[1], b[1], c[1])
    x0, x1 = max(0, int(math.floor(min(xs)))), min(size - 1, int(math.ceil(max(xs))))
    y0, y1 = max(0, int(math.floor(min(ys)))), min(size - 1, int(math.ceil(max(ys))))
    den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
    if abs(den) < 1e-12:
        return
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            px, py = tx + 0.5, ty + 0.5
            w0 = ((b[1] - c[1]) * (px - c[0]) + (c[0] - b[0]) * (py - c[1])) / den
            w1 = ((c[1] - a[1]) * (px - c[0]) + (a[0] - c[0]) * (py - c[1])) / den
            w2 = 1 - w0 - w1
            if w0 < -0.01 or w1 < -0.01 or w2 < -0.01:
                continue
            pos = [w0 * p0[k] + w1 * p1[k] + w2 * p2[k] for k in range(3)]
            nrm = [w0 * n0[k] + w1 * n1[k] + w2 * n2[k] for k in range(3)]
            out[(tx, ty)] = (pos, nrm)


def lightmap_rgb(res, page, size):
    """The Vita lightmap `page` box-filtered down to size x size (RGB 0-255 floats)."""
    lm = [r for r in res if r.type == vc.TEXTURE_TYPE and re.search(rb'_LightMap_%d\b' % page, r.payload[:0x100])]
    r = lm[0]
    w = struct.unpack_from('<17I', r.payload, 0)
    W, H = w[3], w[4]
    px = vc.decode_dxt(vc.unswizzle_level(r.gpu[:vc.level_size(W, H, 16, True)], W, H, 16, True), W, H, 0x87)
    f = W // size
    out = {}
    for ty in range(size):
        for tx in range(size):
            acc = [0, 0, 0]
            for y in range(ty * f, ty * f + f):
                o = 4 * (y * W + tx * f)
                for x in range(f):
                    acc[0] += px[o]; acc[1] += px[o + 1]; acc[2] += px[o + 2]
                    o += 4
            out[(tx, ty)] = [a / (f * f) for a in acc]
    return out


def main(argv):
    if len(argv) == 4 and argv[1] == 'preview':
        import ui_tiles
        res = scene(argv[2])
        size = 256
        tm = texel_map(res, 0, size)
        lm = lightmap_rgb(res, 0, size)
        cov = bytearray(size * size * 3)
        for (x, y), (p, n) in tm.items():
            o = 3 * (y * size + x)
            cov[o:o + 3] = bytes(int(127.5 + 127 * c) for c in n)
        ui_tiles.write_png(argv[3] + '_normals.png', bytes(cov), size, size)
        img = bytearray(size * size * 3)
        for (x, y), c in lm.items():
            o = 3 * (y * size + x)
            img[o:o + 3] = bytes(int(min(255, v)) for v in c)
        ui_tiles.write_png(argv[3] + '_lightmap.png', bytes(img), size, size)
        print('texels covered', len(tm), 'of', size * size)
        return 0
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))


# ---- light model, classification, bake --------------------------------------------------------------------------
class TexelGrid:
    """Spatial hash of mapped texels: {(cx, cy, cz): [texel keys]} with cell size `cell`."""

    def __init__(self, tm, cell=16.0):
        self.tm, self.cell, self.cells = tm, cell, {}
        for k, (p, n) in tm.items():
            self.cells.setdefault(tuple(int(math.floor(c / cell)) for c in p), []).append(k)

    def near(self, pos, r):
        c = self.cell
        lo = [int(math.floor((pos[a] - r) / c)) for a in range(3)]
        hi = [int(math.floor((pos[a] + r) / c)) for a in range(3)]
        for x in range(lo[0], hi[0] + 1):
            for y in range(lo[1], hi[1] + 1):
                for z in range(lo[2], hi[2] + 1):
                    yield from self.cells.get((x, y, z), ())


def spot_axis(light):
    """Spot direction: the light's local +Y axis (footprint test on Samba Studios: +Y matched best)."""
    ax = light['axes'][1]
    n = math.sqrt(sum(x * x for x in ax)) or 1.0
    return [x / n for x in ax]


def footprint(light, grid):
    """{texel: weight}: (1 - d / range) ^ falloff x max(0, N.L), times the cone falloff for spots."""
    out = {}
    rng = light['range']
    if rng <= 0:
        return out
    axis = spot_axis(light) if light['kind'] == 3 else None
    if axis is not None:
        outer = math.cos(math.radians(light['cone'][1] / 2))
        inner = math.cos(math.radians(light['cone'][0] / 2))
    for k in grid.near(light['pos'], rng):
        p, n = grid.tm[k]
        d = [light['pos'][a] - p[a] for a in range(3)]
        dist = math.sqrt(sum(x * x for x in d)) or 1e-6
        if dist > rng:
            continue
        ld = [x / dist for x in d]
        ndl = sum(a * b for a, b in zip(n, ld))
        if ndl <= 0:
            continue
        w = (1 - dist / rng) ** max(light['falloff'], 0.01) * ndl
        if axis is not None:
            cosang = -sum(a * b for a, b in zip(axis, ld))
            if cosang <= outer:
                continue
            w *= min(1.0, (cosang - outer) / max(1e-3, inner - outer))
        if w > 0:
            out[k] = w
    return out


def classify(lights_, grid, lm, min_texels=60):
    """[(light, footprint, correlation, slope)] for point / spot lights: the footprint against the lightmap luminance
    at the same texels. A baked light shows up in the lightmap where it reaches (correlation well above 0); a light the
    Vita adds at run time does not."""
    out = []
    for l in lights_:
        if l['kind'] not in (2, 3):
            continue
        fp = footprint(l, grid)
        corr = slope = None
        if len(fp) >= min_texels:
            ks = list(fp)
            xs = [fp[k] * l['intensity'] for k in ks]
            ys = [sum(lm[k]) / 3 for k in ks]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
            sxx = sum((a - mx) ** 2 for a in xs)
            syy = sum((b - my) ** 2 for b in ys)
            if sxx > 0 and syy > 0:
                corr = sxy / math.sqrt(sxx * syy)
                slope = sxy / sxx
        out.append((l, fp, corr, slope))
    return out


def calibrate(cls):
    """Lightmap units (0-255) per unit of intensity x colour x footprint weight, from the clearly baked lights
    (correlation >= 0.6): the median of their slopes, luminance against intensity x weight x mean colour."""
    ks = sorted(s / max(1e-3, sum(l['colour']) / 3) for l, fp, c, s in cls if c is not None and c >= 0.6 and s)
    return ks[len(ks) // 2] if ks else None


RUNTIME_CORR = 0.2   # a light whose footprint correlates below this with the lightmap was not baked into it
# Calibration: a track's own unit only when at least MIN_CALIB clearly baked lights measure it (NiGHTS' 47 gave 1921,
# Sunshine Tour has none); else the median of the tracks that have enough (Samba 147, House of the Dead 126,
# Billy Hatcher 136, Burning Rangers 171: ~150).
MIN_CALIB = 20
POOLED_UNIT = 150.0
# Soft cap on the light added per texel (lightmap units): added = ADD_CAP x (1 - exp(-raw / ADD_CAP)). Typical additions
# (tens) pass nearly unchanged; House of the Dead's blue intensity-30 cluster (raw up to ~3000) levels off instead of
# burning to white.
ADD_CAP = 96.0


UNBAKE_FLOOR = 0.25  # a texel keeps at least this share of its baked light when switched lights are taken out


def runtime_light(res, page, size=2048, unbake=False):
    """{texel (x, y) at `size`: [r, g, b] lightmap units} added by the lights the Vita applies at run time (point and
    spot lights with a measurable footprint that does not show up in the lightmap), and (k, [lights]).
    unbake (Samba Studios, owner 2026-11-12: "PC style" lap lighting): lights inside a folder a trigger switches
    (switch_groups: Lap_1-3) are lit at run time instead (runtime/gl_ssao.cpp, following the switch) - not added here,
    and the ones the Vita baked (correlation >= RUNTIME_CORR) taken out: their modelled share subtracted (the light's
    own fitted slope, else the track's unit k; x intensity x footprint, in the light's colour), down to UNBAKE_FLOOR of
    the texel (patch_level)."""
    tm = texel_map(res, page, size)
    lm = lightmap_rgb(res, page, size)
    grid = TexelGrid(tm)
    cls = classify(lights(res), grid, lm)
    strong = sum(1 for l, fp, c, s in cls if c is not None and c >= 0.6 and s)
    k = calibrate(cls) if strong >= MIN_CALIB else POOLED_UNIT
    if not k or k > 4 * POOLED_UNIT or k < POOLED_UNIT / 4:
        k = POOLED_UNIT
    switched = set(switch_groups(res)[0]) if unbake else set()
    run = [(l, fp) for l, fp, c, s in cls if c is not None and c < RUNTIME_CORR and id(l['res']) not in switched]
    add = {}
    for l, fp in run:
        col = [k * l['intensity'] * c for c in l['colour']]
        for t, w in fp.items():
            a = add.setdefault(t, [0.0, 0.0, 0.0])
            a[0] += col[0] * w; a[1] += col[1] * w; a[2] += col[2] * w
    for t, a in add.items():
        add[t] = [ADD_CAP * (1 - math.exp(-x / ADD_CAP)) if x > 0 else x for x in a]
    for l, fp, c, s in cls:  # the switched lights the Vita baked: taken out
        if id(l['res']) not in switched or c is None or c < RUNTIME_CORR:
            continue
        mc = max(1e-3, sum(l['colour']) / 3)
        unit = s / mc if s and s > 0 else k
        unit = min(unit, 3 * k)
        col = [unit * l['intensity'] * x for x in l['colour']]
        for t, w in fp.items():
            a = add.setdefault(t, [0.0, 0.0, 0.0])
            a[0] -= col[0] * w; a[1] -= col[1] * w; a[2] -= col[2] * w
    # chart padding: unmapped texels next to lit ones take their light (no dark seams at chart edges)
    for _ in range(2):
        grow = {}
        for (x, y), v in add.items():
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                q = (x + dx, y + dy)
                if q not in add and q not in tm and 0 <= q[0] < size and 0 <= q[1] < size:
                    grow.setdefault(q, v)
        add.update(grow)
    return add, k, [l for l, fp in run]


def _encode_colour_block(px):
    """16 RGB (0-255 floats) -> the 8-byte 4-colour block of DXT5: endpoints along the colours' principal axis
    (power iteration on the covariance), then two least-squares refinements of the endpoints for the chosen indices;
    each texel takes the nearest of the 4 palette colours of the quantized endpoints."""
    mean = [sum(p[c] for p in px) / 16 for c in range(3)]
    cov = [[sum((p[i] - mean[i]) * (p[j] - mean[j]) for p in px) for j in range(3)] for i in range(3)]
    axis = [1.0, 1.0, 1.0]
    for _ in range(8):
        v = [sum(cov[i][j] * axis[j] for j in range(3)) for i in range(3)]
        n = math.sqrt(sum(x * x for x in v))
        if n < 1e-9:
            break
        axis = [x / n for x in v]
    proj = [sum((p[c] - mean[c]) * axis[c] for c in range(3)) for p in px]
    lo, hi = min(proj), max(proj)
    a_ = [mean[c] + hi * axis[c] for c in range(3)]
    b_ = [mean[c] + lo * axis[c] for c in range(3)]

    def q565(c):
        r, g, b = (max(0, min(255, v)) for v in c)
        return (int(round(r * 31 / 255)) << 11) | (int(round(g * 63 / 255)) << 5) | int(round(b * 31 / 255))

    def assign(c0, c1):
        pal = vc._dxt_colours(c0, c1, True)
        idx, err = [], 0.0
        for p in px:
            d = [sum((pal[i][c] - p[c]) ** 2 for c in range(3)) for i in range(4)]
            k = d.index(min(d))
            idx.append(k)
            err += d[k]
        return idx, err
    weights = {0: (1.0, 0.0), 1: (0.0, 1.0), 2: (2 / 3, 1 / 3), 3: (1 / 3, 2 / 3)}  # palette i = w0 * c0 + w1 * c1
    best = None
    for it in range(3):
        c0, c1 = q565(a_), q565(b_)
        if c0 < c1:
            c0, c1, a_, b_ = c1, c0, b_, a_
        idx, err = assign(c0, c1)
        if best is None or err < best[0]:
            best = (err, c0, c1, idx)
        if it == 2:
            break
        # least squares for the endpoints given the indices: minimise sum |w0 a + w1 b - p|^2
        s00 = s01 = s11 = 0.0
        r0 = [0.0, 0.0, 0.0]; r1 = [0.0, 0.0, 0.0]
        for p, k in zip(px, idx):
            w0, w1 = weights[k]
            s00 += w0 * w0; s01 += w0 * w1; s11 += w1 * w1
            for c in range(3):
                r0[c] += w0 * p[c]; r1[c] += w1 * p[c]
        det = s00 * s11 - s01 * s01
        if abs(det) < 1e-9:
            break
        a_ = [(s11 * r0[c] - s01 * r1[c]) / det for c in range(3)]
        b_ = [(s00 * r1[c] - s01 * r0[c]) / det for c in range(3)]
    err, c0, c1, idx = best
    word = 0
    for k, i in enumerate(idx):
        word |= i << (2 * k)
    return struct.pack('<HHI', c0, c1, word)


def patch_level(lvl, W, add, size):
    """A Vita lightmap level 0 (unswizzled DXT5, W x W) with `add` (texels at `size`) added: touched blocks decoded,
    light added, colour block re-encoded (alpha block kept)."""
    f = W // size
    blocks = {}
    for (x, y), v in add.items():
        for yy in range(y * f, y * f + f):
            for xx in range(x * f, x * f + f):
                blocks.setdefault((xx // 4, yy // 4), {})[(xx % 4, yy % 4)] = v
    out = bytearray(lvl)
    bw = W // 4
    for (bx, by), texels in blocks.items():
        o = (by * bw + bx) * 16
        px = vc.decode_dxt(bytes(out[o:o + 16]), 4, 4, 0x87)
        cols = []
        for k in range(16):
            c = [float(px[4 * k + i]) for i in range(3)]
            v = texels.get((k % 4, k // 4))
            if v:  # (a negative share - a light taken out - keeps UNBAKE_FLOOR of the texel)
                c = [min(255.0, max(c[i] * UNBAKE_FLOOR, c[i] + v[i]) if v[i] < 0 else c[i] + v[i]) for i in range(3)]
            cols.append(c)
        out[o + 8:o + 16] = _encode_colour_block(cols)
    return bytes(out)
