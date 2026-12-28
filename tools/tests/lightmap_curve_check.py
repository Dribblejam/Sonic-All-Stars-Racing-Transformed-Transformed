"""Vita lightmaps through convert_texture (tools/vita_convert.py LIGHTMAP_CURVE): on the tracks both builds have, the
converted lightmap's brightness percentiles against mobile's own re-baked lightmap (other atlas layout, so compared
by distribution, not texel by texel, over the texels lit in the Vita original); before the curve the Vita's dark
end is 4-6x darker. Each mobile re-bake differs, so one curve cannot match every track. Pass: at the 10th, 25th, 50th
and 75th percentiles the median converted / mobile ratio over the tracks is within 0.8-1.25, and on every track the
converted lightmap is closer to mobile's than the raw Vita one (mean |log ratio| over the percentiles).
Also: the converted tracks' lightmaps are recognised (name *_LightMap_<n>, DXT5).
usage: python tools/tests/lightmap_curve_check.py"""
import math, os, re, struct, sys, random
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_pack, vita_convert as vc, layout_learn, etc1

SHARED = ['goldenaxe', 'jetsetradio', 'shinobi', 'starlightcarnival', 'panzerdragoon', 'skysanctuary', 'classic_c',
          'outrun', 'afterburner']
NEW = ['samba', 'houseofthedead', 'burningrangers', 'nights', 'monkeyball', 'billyhatcher', 'classic_b', 'skiesofarcadia']
QS = (0.10, 0.25, 0.50, 0.75)
z = layout_learn.obb()


def lums(px, W, H, step, rng):
    out = []
    for _ in range(40000):
        i = rng.randrange(W * H)
        L = (px[step * i] + px[step * i + 1] + px[step * i + 2]) / 3
        if L > 3:
            out.append(L)
    return sorted(out)


def vita_lightmaps(t):
    s = vita_pack.mux_streams(vita_pack.read_file('vita_data', 'finallevels/%s/%s.mux.svt' % (t, t)))
    return [r for r in vc.read_scene(s[0], s[1]) if r.type == vc.TEXTURE_TYPE and re.search(rb'_LightMap_\d', r.payload[:0x100])]


def decoded(r, converted):
    w = struct.unpack_from('<17I', r.payload, 0)
    W, H = w[3], w[4]
    n = vc.level_size(W, H, 16, True)
    lvl = r.gpu[:n] if converted else vc.unswizzle_level(r.gpu[:n], W, H, 16, True)
    return vc.decode_dxt(lvl, W, H, 0x87), W, H


fails, ratios = [], []
q = lambda L, f: L[int(f * (len(L) - 1))]
for t in SHARED:
    rng = random.Random(0)
    V, C = [], []
    for r in vita_lightmaps(t):
        (a, W, H), (b, _, _) = decoded(r, False), decoded(vc.convert_texture(r), True)
        for _ in range(40000):  # the same texels in both: those lit in the Vita original (empty atlas space excluded)
            i = rng.randrange(W * H)
            la = (a[4 * i] + a[4 * i + 1] + a[4 * i + 2]) / 3
            if la > 3:
                V.append(la)
                C.append((b[4 * i] + b[4 * i + 1] + b[4 * i + 2]) / 3)
    V, C = sorted(V), sorted(C)
    n = [x for x in z.namelist() if re.match(r'data/hd/data/levels/%s/[^/]+\.etc\.cpu\.sao$' % t, x)][0]
    M = []
    for r in vc.read_scene(z.read(n), z.read(n.replace('cpu', 'gpu'))):
        if r.type == vc.TEXTURE_TYPE and re.search(rb'lightmap_\d+\.tga', r.payload[:0x200]):
            w = struct.unpack_from('<16I', r.payload, 0)
            M += lums(etc1.decode(r.gpu[:w[3] * w[4] // 2], w[3], w[4]), w[3], w[4], 3, rng)
    M = sorted(M)
    rv = [q(V, f) / q(M, f) for f in QS]
    rc = [q(C, f) / q(M, f) for f in QS]
    dist = lambda rs: sum(abs(math.log(x)) for x in rs) / len(rs)
    ok = dist(rc) < dist(rv)
    ratios.append(rc)
    print('%-18s vita/mobile %s  ->  converted/mobile %s  %s' % (t, ' '.join('%.2f' % x for x in rv),
                                                              ' '.join('%.2f' % x for x in rc), 'closer' if ok else 'NOT CLOSER'))
    if not ok:
        fails.append(t)
med = [sorted(r[k] for r in ratios)[len(ratios) // 2] for k in range(len(QS))]
print('median converted / mobile over the tracks:', ' '.join('p%d %.2f' % (100 * f, m) for f, m in zip(QS, med)))
if not all(0.8 <= m <= 1.25 for m in med):
    fails.append('median ratio')
for t in NEW:
    if not vita_lightmaps(t):
        fails.append('%s: no lightmap recognised' % t)
print('lightmaps recognised on the converted tracks:', {t: len(vita_lightmaps(t)) for t in NEW})
print('LIGHTMAP CURVE OK' if not fails else 'FAILED: %s' % fails)
sys.exit(1 if fails else 0)
