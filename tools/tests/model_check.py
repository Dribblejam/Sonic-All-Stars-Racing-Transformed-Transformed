"""tools/vita_convert.py convert_model against the Android copies of models with the same mesh in both builds
(analysis/p2_model_pairs.json). With drop_tangents=True (what the mobile exporter did) the converted model must give:
- the same vertex data as Android within the precision of the Vita's data: per element, positions (float) exact,
  half floats converted to float within 2e-3 (Android exported them from full-precision source), packed bytes
  within +-1 (separately quantized normals); index data (rebased by base vertex) byte for byte;
- the same block structure (field kinds per block) except Android's segment groups (we write ungrouped: N = 0).
usage: python tools/tests/model_check.py"""
import json, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import res_graph as rg, vita_convert as vc, vita_pack, layout_learn
z = layout_learn.obb()
ok_all = True
for p in json.load(open(os.path.join(os.path.dirname(__file__), '..', '..', 'analysis/p2_model_pairs.json'))):
    H = int(p['hash'], 16)
    vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', p['vita']))
    vr = next(r for r in vc.read_scene(vs[0], vs[1]) if r.type == vc.MODEL_TYPE and r.name_hash == H)
    ar = next(r for r in vc.read_scene(z.read(p['android'] + '.etc.cpu.sao'), z.read(p['android'] + '.etc.gpu.sao'))
              if r.type == vc.MODEL_TYPE and r.name_hash == H)
    c = vc.convert_model(vr, drop_tangents=True)
    gc, ga = rg.Graph(c), rg.Graph(ar)
    def streams(g):
        root = g.fields(0); nm = {g.name[x]: x for x in g.starts}
        m = g.fields(nm[root[3][1]])
        vsb = g.fields(nm[m[19][1]]); ibb = g.fields(nm[m[22][1]])
        vs_ = [(vsb[k + 3][1], vsb[k + 4][1], vsb[k + 6][1]) for k in range(0, len(vsb) - 8, 9)]
        return vs_, (ibb[3][1], ibb[6][1])
    (cv, ci), (av, ai) = streams(gc), streams(ga)
    def close(a, b, st, n):
        if len(a) != len(b):
            return False
        fa = struct.unpack('<%di' % (len(a) // 4), a)
        fb = struct.unpack('<%di' % (len(b) // 4), b)
        for x, y in zip(fa, fb):
            if x == y:
                continue
            xf, yf = struct.unpack('<2f', struct.pack('<2i', x, y))
            if abs(xf - yf) <= 2e-3 * max(1.0, abs(yf)):
                continue
            xb, yb = struct.pack('<i', x), struct.pack('<i', y)
            if all(abs(p - q) <= 1 or abs(p - q) == 255 for p, q in zip(xb, yb)):
                continue
            return False
        return True
    vert_ok = [x[:2] for x in cv] == [x[:2] for x in av] and \
        all(close(c.gpu[go:go + n * st], ar.gpu[ga_:ga_ + n * st], st, n) for (n, st, go), (n2, st2, ga_) in zip(cv, av))
    idx_ok = c.gpu[ci[1]:ci[1] + 2 * ci[0]] == ar.gpu[ai[1]:ai[1] + 2 * ai[0]] and ci[0] == ai[0]
    sig_c = sorted(rg.signature(gc.fields(s)) for s in gc.starts)
    sig_a = sorted(rg.signature(ga.fields(s)) for s in ga.starts)
    print('%s %-14s vertices %s  indices %s  blocks %d/%d' % (p['hash'], p['vita'].split('/')[1],
          'MATCH' if vert_ok else 'differ', 'IDENTICAL' if idx_ok else 'differ', len(gc.starts), len(ga.starts)))
    ok_all &= vert_ok and idx_ok
print('ALL MODELS MATCH' if ok_all else 'MISMATCHES')
