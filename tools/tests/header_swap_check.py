"""For types whose v34 -> v39 change may be only the resource header ({hash, ->name, 1} -> {hash, 1, ->name}):
apply exactly that (payload words 1 and 2 swapped, their fixups moved) to the Vita copy and compare with the
Android copy of the same resource (assets in both builds).
usage: python tools/tests/header_swap_check.py <type hex> [...]"""
import collections, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, layout_learn
z = layout_learn.obb()
pairs = list(layout_learn.asset_pairs(z))
for t in [int(x, 16) for x in sys.argv[1:]]:
    tally = collections.Counter()
    for label, v, a in pairs:
        V = {r.name_hash: r for r in vc.read_scene(v, b'') if r.type == t}
        A = {r.name_hash: r for r in vc.read_scene(a, b'') if r.type == t}
        for h in set(V) & set(A):
            c = vc.header_swap(V[h])
            y = A[h]
            if c.payload == y.payload and c.fixups == y.fixups:
                tally['identical'] += 1
            elif c.fixups == y.fixups and len(c.payload) == len(y.payload):
                tally['same layout, values differ'] += 1
            else:
                tally['layout differs'] += 1
    print('%08x %s' % (t, dict(tally)))
