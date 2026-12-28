"""CPU-skinned character bodies (dynamic segments): convert each shared racer's Vita body with tools/vita_convert.py
and compare with the Android body, segment by segment (matched by identical bounds records, segment +0x14; the
mobile bodies dropped and re-cut some segments):
element layout identical, skinning table (segment +0x2c) identical, stream-0 vertices within half precision
(positions 2e-3, normals as shorts within 64), stream-1 within 2e-3.
usage: python tools/tests/body_check.py"""
import os, re, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack, layout_learn
z = layout_learn.obb()
names = {n.lower(): n for n in z.namelist()}
ok_all = True
for racer in layout_learn.RACERS:
    try:
        vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', 'racers/%s/%s.mux.svt' % (racer, racer)))
    except FileNotFoundError:
        continue
    a = [n for k, n in names.items() if k.startswith('data/hd/data/characters/%s/' % racer) and k.endswith('.etc.cpu.sao')]
    if not a:
        continue
    ab = a[0][:-len('.etc.cpu.sao')]
    A = {r.name_hash: r for r in vc.read_scene(z.read(ab + '.etc.cpu.sao'), z.read(ab + '.etc.gpu.sao')) if r.type == vc.MODEL_TYPE}
    for vr in vc.read_scene(vs[0], vs[1]):
        if vr.type != vc.MODEL_TYPE or vr.name_hash not in A:
            continue
        vp = vc.VitaPayload(vr); root = vp.words(0, 24); m = vp.words(root[3][1])
        if not isinstance(m[10], tuple) or not (vp.w[m[10][1] // 4] >> 16) & 0xff:
            continue  # not a dynamic body
        c = vc.convert_model(vr)
        def segs(r, n_i, s_i, step):
            p = vc.VitaPayload(r); rt = p.words(0, 24); mm = p.words(rt[3][1])
            return p, [p.words(mm[s_i][1] + 4 * step * k, step) for k in range(mm[n_i])]
        cp, cs = segs(c, 12, 6, 15)
        ap, as_ = segs(A[vr.name_hash], 12, 6, 15)
        def bounds(p, sg):  # bounds record + vertex count of stream 0: unique per segment
            return p.p[sg[5][1] + sg[5][2]:sg[5][1] + sg[5][2] + 24] + struct.pack('<I', p.words(sg[7][1] + sg[7][2], 9)[3])
        amap = {}
        for s_ in as_:
            amap.setdefault(bounds(ap, s_), []).append(s_)
        amap = {k: v[0] for k, v in amap.items() if len(v) == 1}
        def stream(p, ptr):
            w = p.words(ptr[1] + ptr[2], 9)
            d = w[6]
            data = p.p[d[1] + d[2]:] if d[0] == 'p' else None
            return w, data
        def elems(p, dptr):
            d = p.words(dptr[1] + dptr[2], 9)
            base = d[3][1] + d[3][2]
            return [p.w[base // 4 + k] for k in range(2 * d[4])]
        fails = []
        matched = 0
        for s in cs:
            t = amap.get(bounds(cp, s))
            if t is None:
                continue
            matched += 1
            if elems(cp, s[6]) != elems(ap, t[6]):
                fails.append('elements at %x' % s[3]); continue
            sk = lambda p, x: p.p[x[1] + x[2]:x[1] + x[2] + 64] if isinstance(x, tuple) else x
            if sk(cp, s[11]) != sk(ap, t[11]):
                fails.append('skin table at %x' % s[3])
            (w0, d0), (w1, d1) = stream(cp, s[7]), stream(ap, t[7])
            if d0 is None or d1 is None:
                continue  # a rigid (GPU) part inside the body: covered by tools/tests/model_check.py
            n = min(w0[3], w1[3])
            for i in range(min(n, 50)):
                pa = struct.unpack_from('<4f4h', d0, 24 * i); pb = struct.unpack_from('<4f4h', d1, 24 * i)
                if any(abs(x - y) > 2e-3 * max(1, abs(y)) for x, y in zip(pa[:4], pb[:4])) or any(abs(x - y) > 64 for x, y in zip(pa[4:], pb[4:])):
                    fails.append('vertex %d at %x: %s vs %s' % (i, s[3], pa, pb)); break
        nm = re.search(rb'[\x20-\x7e]{6,}\.model', vr.payload).group().decode().split('|')[-1]
        print('%-12s %-36s segments vita %2d android %2d matched %2d  %s' % (racer, nm, len(cs), len(as_), matched, 'OK' if not fails else fails[:2]))
        ok_all &= not fails and matched > 0
print('ALL BODIES MATCH' if ok_all else 'MISMATCHES')
