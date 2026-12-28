"""For resource types whose v34 and v39 payload layouts may be identical: compare the Vita payload + fixups unchanged
with the Android copies of the same resources (assets in both builds). Reports per type: identical payload and
fixups / same fixups only (value differences = content edits) / different fixups (layout change).
usage: python tools/tests/identity_check.py <type hex> [...]"""
import collections, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, layout_learn
z = layout_learn.obb()
types = [int(t, 16) for t in sys.argv[1:]]
tally = collections.defaultdict(collections.Counter)
for label, v, a in layout_learn.asset_pairs(z):
    V = {(r.type, r.name_hash): r for r in vc.read_scene(v, b'') if r.type in types}
    A = {(r.type, r.name_hash): r for r in vc.read_scene(a, b'') if r.type in types}
    for k in set(V) & set(A):
        x, y = V[k], A[k]
        if x.payload == y.payload and x.fixups == y.fixups:
            tally[k[0]]['identical'] += 1
        elif x.fixups == y.fixups and len(x.payload) == len(y.payload):
            tally[k[0]]['same layout, values differ'] += 1
        else:
            tally[k[0]]['layout differs'] += 1
for t in types:
    print('%08x %s' % (t, dict(tally[t])))
