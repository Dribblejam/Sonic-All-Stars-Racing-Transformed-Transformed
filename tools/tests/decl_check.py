"""Vertex declarations against their converted streams, on every model of every racer and front-end scene:
for each segment, every element of its declaration lies inside the stream it reads (offset + size <= stride), and the
converted values of that element equal the Vita values of the same element for the first vertices (positions and
texture coordinates within half precision, colours exact). Catches a stream encoded with another declaration's layout
(2026-10-21: every stream used declaration 0's layout; AiAi's kart drew with wrong texture coordinates).
Also: each declaration's runtime table (FillInProgTable) has a word per element (it was 12 bytes: kart lost its UVs).
Geometry: for the first indices of every segment, the converted index (+ base) reaches the same position as the Vita
index + base vertex (covers the rebased indices and the own-stream records of ranges past 16 bits). Racers and tracks.
usage: python tools/tests/decl_check.py [racer or track ...]"""
import collections, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack, layout_learn

RACERS = layout_learn.RACERS + ['aiai', 'alexkidd', 'beat', 'danicapatrick', 'gilius', 'meemee', 'nights', 'pudding', 'reala', 'vyse']
TRACKS = layout_learn.TRACKS + ['billyhatcher', 'burningrangers', 'classic_b', 'houseofthedead', 'monkeyball', 'nights',
                               'skiesofarcadia']
SIZE = {0: 1, 1: 2, 2: 1, 3: 2, 4: 2, 5: 4, 6: 4, 7: 1, 8: 1}


def model(r, android):
    vp = vc.VitaPayload(r)
    root = vp.words(0, 24)
    m = vp.words(root[3][1])
    if android:
        nseg, seg_at, seg_sz, nd, d_at = m[12], m[6], 60, m[20], m[21]
        nvs, vs_at, vs_sz = m[18], m[19], 0x24
    else:
        nseg, seg_at, seg_sz, nd, d_at = m[9], m[10], 0x38, m[20], m[21]
        nvs, vs_at, vs_sz = m[18], m[19], 0x38
    segs = [vp.words(seg_at[1] + seg_at[2] + seg_sz * k, seg_sz // 4) for k in range(nseg)]
    out = []
    for s in segs:
        d = s[6]
        dw = vp.words(d[1] + d[2], 9)
        ep = dw[3] if android else dw[4]
        n = dw[4] if android else dw[3]
        els = []
        for i in range(n):
            a = vp.w[(ep[1] + ep[2]) // 4 + 2 * i]
            b = vp.w[(ep[1] + ep[2]) // 4 + 2 * i + 1]
            els.append((a & 0xff, a >> 16, b & 0xff, (b >> 8) & 0xff, (b >> 16) & 0xff, b >> 24))
        st = s[7]
        sw = vp.words(st[1] + st[2], 9 if android else 14)
        count, stride = sw[3], sw[4]
        data = sw[6] if android else sw[7]
        if data[0] == 'g':
            src, base = r.gpu, data[1]
        else:
            src, base = vp.p, data[1] + data[2]
        if android:  # runtime table of the declaration: one word per element
            ex = dw[6]
            nxt = min([x for x in vp.starts if x > ex[1]] + [len(vp.p)])
            if ex[2] or nxt - ex[1] < 4 * n:
                raise ValueError('declaration table of %d bytes for %d elements' % (nxt - ex[1], n))
        ib = vp.words(s[10][1] + s[10][2], 9 if android else 15)
        icount, ioff = ib[3], (ib[6] if android else ib[7])[1]
        sb = s[5][1] + s[5][2]  # sectors {bounds, first index (relative), index count}: the indices the segment draws
        runs = [struct.unpack_from('<2I', vp.p, sb + 0x2c * j + 0x18) for j in range(s[4])]
        sidx = (st[1] + st[2] - (vs_at[1] + vs_at[2])) // vs_sz  # stream record index (own records come after the Vita ones)
        out.append((els, count, stride, src, base, (r.gpu, ioff, icount, s[3], s[2], runs, sidx, nvs)))
    return out


def value(src, base, i, stride, e):
    st, off, t, cnt, usage, idx = e
    o = base + i * stride + off
    if t == 5:
        return struct.unpack_from('<%df' % cnt, src, o)
    if t == 4:
        return struct.unpack_from('<%de' % cnt, src, o)
    if t == 3:
        return tuple(x / 32767 for x in struct.unpack_from('<%dh' % cnt, src, o))
    return tuple(src[o:o + SIZE[t] * cnt])


tally = collections.Counter()
fails = []
only = sys.argv[1:]
SOURCES = [p for racer in RACERS for p in ('racers/%s/%s.mux.svt' % (racer, racer), 'fecharacters/%s_fe/%s_fe.mux.svt' % (racer, racer))]
SOURCES += ['finallevels/%s/%s.mux.svt' % (t, t) for t in TRACKS]
for path in SOURCES:
    if only and not any('/%s/' % a in path or '/%s_fe/' % a in path for a in only):
        continue
    if True:
        try:
            vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', path))
        except FileNotFoundError:
            continue
        for vr in vc.read_scene(vs[0], vs[1]):
            if vr.type != vc.MODEL_TYPE:
                continue
            c = vc.convert_model(vr)
            try:
                vm, cm = model(vr, False), model(c, True)
            except ValueError as e:
                fails.append('%s: %s' % (path, e))
                continue
            cp = vc.VitaPayload(c)
            cmm = cp.words(cp.words(0, 24)[3][1])
            for k in range(cmm[12]):  # CPU-skinning mode (segment byte 2) must match the converted stream: 0 or 1
                if (cp.words(cmm[6][1] + cmm[6][2] + 60 * k, 15)[0] >> 16) & 0xff > 1:
                    fails.append('%s seg %d: skinning mode %d (tangents dropped)' % (path, k, (cp.words(cmm[6][1] + cmm[6][2] + 60 * k, 15)[0] >> 16) & 0xff))
            for k, ((vel, vn, vstr, vsrc, vb, vix), (cel, cn, cstr, csrc, cb, cix)) in enumerate(zip(vm, cm)):
                tally['segments'] += 1
                ok = True
                for e in cel:
                    if e[0] == 0 and e[1] + SIZE[e[2]] * e[3] > cstr:
                        ok = False
                        fails.append('%s seg %d: element %s outside stride %d' % (path, k, e, cstr))
                vby = {(e[4], e[5]): e for e in vel if e[0] == 0}
                shift = vix[4] if cix[6] >= vix[7] else 0  # own stream record: its vertex 0 is the Vita base vertex
                for e in cel:
                    ve = vby.get((e[4], e[5]))
                    if e[0] != 0 or ve is None or e[4] == 1:
                        continue  # normals: re-quantized, covered by model_check/body_check
                    for i in range(min(cn, vn - shift, 8)):
                        a, b = value(csrc, cb, i, cstr, e), value(vsrc, vb, i + shift, vstr, ve)
                        if len(a) != len(b) or any(abs(x - y) > 2e-3 * max(1, abs(y)) for x, y in zip(a, b)):
                            ok = False
                            fails.append('%s seg %d usage %d vertex %d: %s vs Vita %s' % (path, k, e[4], i, a, b))
                            break
                # geometry: the vertex each converted index reaches = the Vita vertex (index + base vertex)
                vpos = next((e for e in vel if e[0] == 0 and e[4] == 0), None)
                cpos = next((e for e in cel if e[0] == 0 and e[4] == 0), None)
                if vpos and cpos:
                    (vg, vio, vic, vfirst, vbase, vruns, _, _), (cg, cio, cic, cfirst, cbase, cruns, _, _) = vix, cix
                    qs = [vfirst + a + i for a, n_ in vruns for i in range(min(n_, 24))]
                    for q in [q for q in qs if q < vic]:
                        vi = struct.unpack_from('<H', vg, vio + 2 * q)[0] + vbase
                        ci = struct.unpack_from('<H', cg, cio + 2 * q)[0] + cbase
                        if ci >= cn or vi >= vn:
                            ok = False
                            fails.append('%s seg %d index %d: vertex %d of %d (Vita %d of %d)' % (path, k, q, ci, cn, vi, vn))
                            break
                        a, b = value(csrc, cb, ci, cstr, cpos), value(vsrc, vb, vi, vstr, vpos)
                        if any(abs(x - y) > 2e-3 * max(1, abs(y)) for x, y in zip(a, b)):
                            ok = False
                            fails.append('%s seg %d index %d: position %s vs Vita %s' % (path, k, q, a, b))
                            break
                tally['segments OK' if ok else 'segments FAILED'] += 1
print(dict(tally))
for f in fails[:10]:
    print('  ' + f)
print('ALL DECLARATIONS MATCH THEIR STREAMS' if not fails else '%d PROBLEMS' % len(fails))
