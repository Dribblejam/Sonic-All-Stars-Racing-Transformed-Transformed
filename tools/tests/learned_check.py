"""LearnedConverter per type against the Android copies of the same resources (assets in both builds).
Training and test use the same pairs here: this checks that the learned maps reproduce the Android layout (fixups
identical, payload identical or differing only in unexplained words), not generalisation; new content is checked
for unknown block shapes separately.
usage: python tools/tests/learned_check.py <type hex> [...]"""
import collections, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, layout_learn
z = layout_learn.obb()
pairs = list(layout_learn.asset_pairs(z))
for t in [int(x, 16) for x in sys.argv[1:]]:
    conv = vc.LearnedConverter(t)
    tally = collections.Counter()
    for label, v, a in pairs:
        V = vc.pair_keys(r for r in vc.read_scene(v, b'') if r.type == t)
        A = vc.pair_keys(r for r in vc.read_scene(a, b'') if r.type == t)
        for h in set(V) & set(A):
            c = conv.convert(V[h])
            y = A[h]
            if c.payload == y.payload and c.fixups == y.fixups:
                tally['identical'] += 1
            elif c.fixups == y.fixups:
                tally['same layout + fixups, values differ'] += 1
            else:
                tally['layout differs'] += 1
    print('%08x pairs %d: %s  unexplained words %d, unknown blocks %d' % (t, conv.npairs, dict(tally),
          sum(conv.unexplained.values()), sum(conv.unknown_blocks.values())))
