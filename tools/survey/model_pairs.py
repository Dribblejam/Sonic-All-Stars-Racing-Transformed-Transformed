# Models (031912ca) present in both builds whose GPU data has the same length (likely the same mesh): the test set
# for the model converter. usage: python tools/survey/model_pairs.py
import os, struct, sys, zipfile, re, json
sys.path.insert(0, 'tools')
import vita_convert as vc, vita_pack, layout_learn
z = layout_learn.obb()
names = {n.lower(): n for n in z.namelist()}
out = []
for label, vp, ap in [(l, v, a) for l, v, a in [
        (lab, vp, ap) for lab, vp, ap in [('x', 'x', 'x')]]][:0]:
    pass
pairs = []
for r in layout_learn.RACERS:
    a = [n for k, n in names.items() if k.startswith('data/hd/data/characters/%s/' % r) and k.endswith('.etc.cpu.sao')]
    if a: pairs.append(('racers/%s/%s.mux.svt' % (r, r), a[0][:-len('.etc.cpu.sao')]))
for t in layout_learn.TRACKS:
    a = [n for k, n in names.items() if k.startswith('data/hd/data/levels/%s/' % t) and k.endswith('.etc.cpu.sao')]
    if a: pairs.append(('finallevels/%s/%s.mux.svt' % (t, t), a[0][:-len('.etc.cpu.sao')]))
for vp, ab in pairs:
    try:
        vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', vp))
    except FileNotFoundError:
        continue
    V = {r.name_hash: r for r in vc.read_scene(vs[0], vs[1]) if r.type == 0x031912ca}
    A = {r.name_hash: r for r in vc.read_scene(z.read(ab + '.etc.cpu.sao'), z.read(ab + '.etc.gpu.sao')) if r.type == 0x031912ca}
    for h in set(V) & set(A):
        if len(V[h].gpu) == len(A[h].gpu):
            out.append({'vita': vp, 'android': ab, 'hash': '%08x' % h, 'gpu': len(A[h].gpu),
                        'gpu_identical': V[h].gpu == A[h].gpu, 'payload': [len(V[h].payload), len(A[h].payload)]})
print(len(out), 'models with equal GPU length;', sum(o['gpu_identical'] for o in out), 'with identical GPU bytes')
json.dump(out, open('analysis/p2_model_pairs.json', 'w'), indent=1)
