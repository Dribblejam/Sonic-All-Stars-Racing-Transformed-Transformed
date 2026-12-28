"""tools/vita_convert.py convert_material against the Android copies of the same materials (racers in both builds):
the texture references must equal the Android ones; and every cbuffer instance must point (resource + offset) at a
buffer description that exists in the cbdesc chunk shipped with it (the template's scene).
usage: python tools/tests/material_check.py"""
import collections, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack, layout_learn
ctx = vc.MaterialContext()
z = ctx.z
names = {n.lower(): n for n in z.namelist()}
tally = collections.Counter()
for racer in layout_learn.RACERS:
    a = [n for k, n in names.items() if k.startswith('data/hd/data/characters/%s/' % racer) and k.endswith('.etc.cpu.sao')]
    if not a:
        continue
    A = {r.name_hash: r for r in vc.read_scene(z.read(a[0]), b'') if r.type == vc.MATERIAL_TYPE}
    for r in vc.read_scene(vita_pack.mux_streams(vita_pack.read_file('vita_data', 'racers/%s/%s.mux.svt' % (racer, racer)))[0], b''):
        if r.type != vc.MATERIAL_TYPE or r.name_hash not in A:
            continue
        try:
            c, ash = vc.convert_material(r, ctx)
        except NotImplementedError as e:
            tally['not converted'] += 1
            continue
        a_ = A[r.name_hash]
        if c.payload == a_.payload and c.fixups == a_.fixups:
            tally['identical'] += 1
            continue
        _, cs, cc = vc.material_parts(c)
        _, as_, ac = vc.material_parts(a_)
        same_tex = {k: v[1][3] for k, v in cs.items()} == {k: v[1][3] for k, v in as_.items()}
        cbd = [d for d in ctx.shader_res[ash] if d.type == vc.CBDESC_TYPE]
        ok_cb = True
        for k, (b, w, d) in cc.items():
            ref, off = w[3], w[4]
            desc = next((x for x in cbd if x.name_hash == ref[2]), None)
            if desc is None or not (0 <= off < len(desc.payload)) or not any(o == off for o, i in desc.fixups) and off % 4:
                ok_cb = False
        tally['textures %s, cbuffer descriptions %s' % ('match Android' if same_tex else 'DIFFER',
                                                          'present' if ok_cb else 'MISSING')] += 1
print(dict(tally))
