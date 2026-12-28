"""Learn, per resource chunk type, how a Vita (version 34) chunk maps onto the Android (version 39) one, from assets that
exist in both builds (the racers and tracks the mobile game shipped). The Android chunks are the answer key.

For each type: chunks are paired per asset: by the payload's first word (the name hash) when it is unique on both sides, else in
order when the asset has the same number of that type on both sides,
then for every 32-bit word i of the Android chunk we look for the Vita word j (|i - j| <= 16 words) that equals it in
every pair. The result is a word map {android i: vita j or a constant}; applying it to each Vita chunk and comparing with
the real Android chunk gives the exact-match rate, the test of the map. Types whose chunks change size between the
builds (or whose content differs) get no full map: they need a real converter.

usage: python tools/layout_learn.py [--types t1,t2] [--out analysis/p2_layouts.json]
"""
import collections
import json
import os
import struct
import sys
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import vita_pack  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..')
RACERS = ['amigo', 'amy', 'bdjoe', 'eggman', 'gum', 'joemusashi', 'knuckles', 'metalsonic', 'segabot', 'shadow',
          'sonic', 'tails', 'ulala', 'wreckitralph']
TRACKS = ['seasidehill2', 'panzerdragoon', 'samba', 'shinobi', 'outrun', 'afterburner', 'allstarfinale', 'classic_a', 'classic_c',
          'goldenaxe', 'jetsetradio', 'skysanctuary', 'starlightcarnival']  # every track in both builds


def obb():
    d = os.path.join(ROOT, 'original', 'obb')
    return zipfile.ZipFile(os.path.join(d, [f for f in os.listdir(d) if f.endswith('.obb')][0]))


def asset_pairs(z):
    """[(label, vita cpu bytes, android cpu bytes)] for every asset in both builds."""
    names = {n.lower(): n for n in z.namelist()}
    out = []
    for r in RACERS:
        a = [n for k, n in names.items() if k.startswith('data/hd/data/characters/%s/' % r) and k.endswith('.etc.cpu.sao')]
        if a:
            out.append(('racer ' + r, 'racers/%s/%s.mux.svt' % (r, r), a[0]))
        f = [n for k, n in names.items() if k.startswith('data/hd/data/fecharacters/%s_fe/' % r) and k.endswith('.etc.cpu.sao')]
        if f:
            out.append(('fe ' + r, 'fecharacters/%s_fe/%s_fe.mux.svt' % (r, r), f[0]))
    for t in TRACKS:
        a = [n for k, n in names.items() if k.startswith('data/hd/data/levels/%s/' % t) and k.endswith('.etc.cpu.sao')]
        if a:
            out.append(('track ' + t, 'finallevels/%s/%s.mux.svt' % (t, t), a[0]))
    res = []
    for label, vp, ap in out:
        try:
            v = vita_pack.mux_streams(vita_pack.read_file(os.path.join(ROOT, 'vita_data'), vp))[0]
        except FileNotFoundError:
            continue
        res.append((label, v, z.read(ap)))
    return res


def by_type(cpu):
    d = collections.defaultdict(list)
    for o, t, v, size, gp, gs in vita_pack.scene_chunks(cpu):
        d[t].append(cpu[o:o + size])
    return d


def learn(pairs):
    """pairs: [(vita chunk, android chunk)] of one type, all with the same Android size. -> (word map, exact rate)"""
    n = len(pairs[0][1]) // 4
    vw = [struct.unpack('<%dI' % (len(v) // 4), v) for v, a in pairs]
    aw = [struct.unpack('<%dI' % n, a) for v, a in pairs]
    m = []
    for i in range(n):
        vals = [a[i] for a in aw]
        best = None
        for d in sorted(range(-16, 17), key=abs):
            j = i + d
            if all(j < len(v) and v[j] == x for v, x in zip(vw, vals)):
                best = j
                break
        if best is None:
            m.append(('const', vals[0]) if len(set(vals)) == 1 else ('?', None))
        else:
            m.append(('vita', best))
    exact = 0
    for v, a in zip(vw, aw):
        out = [v[x] if k == 'vita' else (x if k == 'const' else None) for k, x in m]
        exact += out == list(a)
    return m, exact


def main(argv):
    only = None
    out_path = os.path.join(ROOT, 'analysis', 'p2_layouts.json')
    for i, a in enumerate(argv):
        if a == '--types':
            only = {int(x, 16) for x in argv[i + 1].split(',')}
        if a == '--out':
            out_path = argv[i + 1]
    z = obb()
    per_type = collections.defaultdict(list)  # type -> [(vita chunk, android chunk)]
    unmatched = collections.Counter()
    for label, v, a in asset_pairs(z):
        V, A = by_type(v), by_type(a)
        for t in set(V) | set(A):
            if only and t not in only:
                continue
            vk = {c[32:36]: c for c in V.get(t, []) if len(c) >= 36}
            ak = {c[32:36]: c for c in A.get(t, []) if len(c) >= 36}
            if len(vk) == len(V.get(t, [])) and len(ak) == len(A.get(t, [])) and len(vk) > 1:
                both = set(vk) & set(ak)  # unique name hashes (payload word 0) on both sides: pair by hash
                per_type[t].extend((vk[k], ak[k]) for k in both)
            elif len(V.get(t, [])) == len(A.get(t, [])):
                per_type[t].extend(zip(V[t], A[t]))
            else:
                unmatched[t] += 1
    report = {}
    for t, pairs in sorted(per_type.items(), key=lambda kv: -len(kv[1])):
        sizes = collections.Counter((len(v), len(a)) for v, a in pairs)
        same_hdr = [p for p in pairs if p[0][8:12] == p[1][8:12]]  # same size fields
        groups = collections.defaultdict(list)
        for v, a in pairs:
            groups[len(a)].append((v, a))
        exact = total = 0
        unknown = 0
        maps = {}
        for size, g in groups.items():
            m, e = learn(g)
            exact += e
            total += len(g)
            unknown = max(unknown, sum(1 for k, _ in m if k == '?'))
            maps[size] = m
        sz_changes = sum(c for (vs, as_), c in sizes.items() if vs != as_)
        report['%08x' % t] = {'pairs': total, 'exact': exact, 'size_changed': sz_changes,
                              'assets_with_count_mismatch': unmatched.get(t, 0), 'max_unknown_words': unknown}
        print('%08x pairs %5d  exact %5d (%3.0f%%)  size changed %5d  unknown words <= %3d  count-mismatch assets %d'
              % (t, total, exact, 100.0 * exact / max(total, 1), sz_changes, unknown, unmatched.get(t, 0)))
    with open(out_path, 'w') as f:
        json.dump(report, f, indent=1, sort_keys=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
