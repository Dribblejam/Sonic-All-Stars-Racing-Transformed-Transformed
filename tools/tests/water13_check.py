"""Water13 surfaces (tools/vita_convert.py convert_water13_renderable / _simulation, convert_node_rule for the other
water and wave types) against the Android copies on every shared track: same size and fixups; differing words only
where the mobile build has data the Vita lacks (the renderable's per-tile flow UVs) or retuned values.
usage: python tools/tests/water13_check.py"""
import collections, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, res_graph as rg

conv = {vc.WATER13_RENDERABLE: vc.convert_water13_renderable, vc.WATER13_SIMULATION: vc.convert_water13_simulation}
for t in vc.NODE_RULE_TYPES:
    conv[t] = vc.convert_node_rule
for t, f in conv.items():
    tally = collections.Counter()
    for label, V, A in rg.parsed_pairs():
        vv = vc.pair_keys(r for r in V if r.type == t)
        aa = vc.pair_keys(r for r in A if r.type == t)
        for k in set(vv) & set(aa):
            c, a = f(vv[k]), aa[k]
            if c.payload == a.payload and sorted(c.fixups) == sorted(a.fixups):
                tally['identical'] += 1
            elif len(c.payload) == len(a.payload) and sorted(c.fixups) == sorted(a.fixups):
                d = [i for i in range(0, len(c.payload) - 3, 4) if c.payload[i:i + 4] != a.payload[i:i + 4]]
                if t == vc.WATER13_RENDERABLE:  # discount the per-tile flow UVs the Vita lacks
                    g = rg.Graph(a)
                    s0 = {g.name[x]: x for x in g.starts}['R.p2']
                    d = [i for i in d if not (s0 <= i < g.block_of[s0][1] and (i - s0) % 144 >= 112)]
                tally['same layout, %s' % ('only flow UVs differ' if not d else 'values differ')] += 1
            else:
                tally['LAYOUT DIFFERS'] += 1
    print('%08x %s' % (t, dict(tally)))
