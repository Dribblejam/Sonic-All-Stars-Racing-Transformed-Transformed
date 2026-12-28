"""A resource payload as a graph of blocks, and per-block field maps learned between the Vita (v34) and Android (v39)
layouts of resources present in both builds.

A payload is cut into blocks at its pointer targets (fixup kind 0 into the payload; resource references and GPU
pointers are leaves). Each block is named by the pointer path that first reaches it from the payload start, each step being the
ordinal of the pointer field in its block (field offsets differ between the versions, pointer order does not).
Pairs of the same resource in both builds are aligned block by block on these paths; for every block "kind" (path
with indices removed) each Android word is explained by a Vita word of the same block (equal in all pairs) or a
constant. The loader only follows fixups, so a converter can rebuild a payload from these maps in any block order.

usage: python tools/res_graph.py learn <type hex> [--max N]    (prints per-kind map quality)
       python tools/res_graph.py dump <type hex> <name hash hex> <vita scene> <android base>
"""
import collections
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import layout_learn  # noqa: E402
import vita_convert as vc  # noqa: E402
import vita_pack  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..')


class Graph:
    def __init__(self, res):
        self.res = res
        p = res.payload
        self.n = len(p)
        self.words = struct.unpack_from('<%dI' % (self.n // 4), p) if self.n >= 4 else ()
        self.fix = {o: i for o, i in res.fixups}
        targets = {0}
        for o, i in res.fixups:
            if i & 3 == 0 and i >> 4 == 0 and o + 4 <= self.n:
                t = self.words[o // 4]
                if t < self.n:
                    targets.add(t)
        self.starts = sorted(targets)
        self.block_of = {}
        for k, s in enumerate(self.starts):
            e = self.starts[k + 1] if k + 1 < len(self.starts) else self.n
            self.block_of[s] = (s, e)
        # name blocks by BFS over pointer fields
        self.name = {0: 'R'}
        queue = collections.deque([0])
        while queue:
            s = queue.popleft()
            b, e = self.block_of[s]
            ordinal = 0
            for o in range(b, e, 4):
                i = self.fix.get(o)
                if i is None or i & 3 or i >> 4:
                    continue
                t = self.words[o // 4]
                if t in self.block_of and t not in self.name:  # named by pointer ordinal: offsets differ by version
                    self.name[t] = '%s.p%d' % (self.name[s], ordinal)
                    queue.append(t)
                ordinal += 1
        for s in self.starts:
            self.name.setdefault(s, '?%x' % s)

    def fields(self, s):
        """[(kind, value)] per word of block s: ('p', target block name) for payload pointers, ('g', value) GPU,
        ('r', (type, hash)) references, ('n', 0) null, ('v', word) plain values."""
        b, e = self.block_of[s]
        out = []
        for o in range(b, e - 3, 4):
            i = self.fix.get(o)
            w = self.words[o // 4]
            if i is None:
                out.append(('v', w))
            elif i & 3 == 1:
                out.append(('n', 0))
            elif i & 3 >= 2:
                out.append(('r', (i >> 4, w)))
            elif i >> 4:
                out.append(('g', w))
            else:
                out.append(('p', self.name.get(w, '?') if w in self.name else 'in:%x' % w))
        return out


def kind(name):
    return re.sub(r'\.[0-9a-f]+', lambda m: m.group(), name)


_PARSED = []  # [(label, Vita resources, Android resources)], read once per process (learning many types)


def parsed_pairs():
    if not _PARSED:
        z = layout_learn.obb()
        for label, v, a in layout_learn.asset_pairs(z):
            _PARSED.append((label, read_cpu(v), read_cpu(a)))
    return _PARSED


def scene_pairs(rtype, limit=None):
    for label, V, A in parsed_pairs():
        vr = vc.pair_keys(r for r in V if r.type == rtype)
        ar = vc.pair_keys(r for r in A if r.type == rtype)
        for h in set(vr) & set(ar):
            yield label, vr[h], ar[h]


def read_cpu(cpu):
    """Resources of a CPU stream without GPU data (enough for structure)."""
    return vc.read_scene(cpu, b'')


def signature(fields):
    return ''.join(k for k, v in fields)


def learn(rtype, limit=None, agree=0.9):
    """Block kinds = (Vita field-kind signature, Android signature) of blocks aligned by path. Per kind and Android
    word: the Vita word index that equals it in >= `agree` of the pairs (same field kind), else a constant if one value
    covers >= `agree`. Returns (pairs, {kind: {'n', 'map': [(i, ('vita', j) | ('const', v) | None)], ...}})."""
    groups = collections.defaultdict(list)
    npairs = 0
    for label, vr, ar in scene_pairs(rtype):
        gv, ga = Graph(vr), Graph(ar)
        vn = {gv.name[s]: s for s in gv.starts}
        an = {ga.name[s]: s for s in ga.starts}
        for nm in set(vn) & set(an):
            fv, fa = gv.fields(vn[nm]), ga.fields(an[nm])
            groups[(signature(fv), signature(fa))].append((fv, fa, nm))
        npairs += 1
        if limit and npairs >= limit:
            break
    kinds = {}
    for key, items in groups.items():
        sv, sa = key
        mp = []
        for i in range(len(sa)):
            best = None
            for j in range(max(0, i - 16), min(len(sv), i + 17)):  # fields move by a few words at most
                if sv[j] != sa[i]:
                    continue
                hits = sum(1 for fv, fa, nm in items if fv[j][1] == fa[i][1]) if sa[i] != 'p' else len(items)
                if hits >= agree * len(items) and (best is None or hits > best[1] or (hits == best[1] and abs(j - i) < abs(best[0] - i))):
                    best = (j, hits)
            if best:
                mp.append(('vita', best[0]))
                continue
            c = collections.Counter(fa[i][1] for fv, fa, nm in items)
            v, cnt = c.most_common(1)[0]
            mp.append(('const', v) if cnt >= agree * len(items) else None)
        kinds[key] = {'n': len(items), 'map': mp, 'example': items[0][2]}
    return npairs, kinds


def main(argv):
    if len(argv) >= 3 and argv[1] == 'learn':
        t = int(argv[2], 16)
        limit = int(argv[argv.index('--max') + 1]) if '--max' in argv else None
        npairs, kinds = learn(t, limit)
        print('%d resource pairs of type %08x, %d block kinds' % (npairs, t, len(kinds)))
        for (sv, sa), k in sorted(kinds.items(), key=lambda kv: -kv[1]['n'])[:50]:
            unk = [4 * i for i, m in enumerate(k['map']) if m is None]
            print('  %5d x  vita %-3d android %-3d words  e.g. %-22s %s' % (k['n'], len(sv), len(sa), k['example'][:22],
                  ('unexplained +' + ' +'.join('%x' % u for u in unk[:10])) if unk else 'complete'))
        return 0
    if len(argv) == 6 and argv[1] == 'dump':
        t, h = int(argv[2], 16), int(argv[3], 16)
        z = layout_learn.obb()
        vs = vita_pack.mux_streams(vita_pack.read_file(os.path.join(ROOT, 'vita_data'), argv[4]))
        for label, cpu in [('VITA', vs[0]), ('ANDROID', z.read(argv[5] + '.etc.cpu.sao'))]:
            r = next(r for r in read_cpu(cpu) if r.type == t and r.name_hash == h)
            g = Graph(r)
            print('==== %s (%d bytes, %d blocks)' % (label, g.n, len(g.starts)))
            for s in g.starts:
                f = g.fields(s)
                txt = ' '.join(('%08x' % v if k == 'v' else '->' + v if k == 'p' else 'G%x' % v if k == 'g' else
                                'R%x:%08x' % v if k == 'r' else 'NULL') for k, v in f[:24])
                print('  %-28s +%04x %4d  %s%s' % (g.name[s][:28], s, g.block_of[s][1] - s, txt, ' ...' if len(f) > 24 else ''))
        return 0
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
