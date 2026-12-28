"""The generic scene-node header rule (tools/vita_convert.py is_node_header + LearnedConverter fallback for node types
without pairs): for every node type in both builds, Android header words 0-16 = Vita words with a 0 inserted at 7 and
word 11 dropped; words 16-40 then equal. Prints per type; types where it fails need (and have) learned maps.
usage: python tools/tests/node_header_check.py"""
import collections, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, res_graph as rg

st = collections.defaultdict(collections.Counter)
for label, V, A in rg.parsed_pairs():
    ak = collections.defaultdict(list)
    for r in A:
        ak[r.type].append(r)
    vk = collections.defaultdict(list)
    for r in V:
        if len(r.payload) >= 64 and vc.is_node_header(vc.VitaPayload(r).words(0, 16)):
            vk[r.type].append(r)
    for t in vk:
        VV, AA = vc.pair_keys(vk[t]), vc.pair_keys(ak.get(t, []))
        for k in set(VV) & set(AA):
            n = min(len(VV[k].payload), len(AA[k].payload), 0xa0) // 4
            v = list(struct.unpack_from('<%dI' % n, VV[k].payload))
            a = list(struct.unpack_from('<%dI' % n, AA[k].payload))
            pv = v[:7] + [0] + v[7:11] + v[12:]
            st[t]['header ok' if pv[:16] == a[:16] else 'header differs'] += 1
ok = [t for t, c in st.items() if c['header ok'] >= 0.95 * sum(c.values())]
print('%d node types paired, rule holds (>= 95%% of pairs) for %d' % (len(st), len(ok)))
for t, c in sorted(st.items(), key=lambda kv: -sum(kv[1].values())):
    if t not in ok:
        print('  %08x %s' % (t, dict(c)))
