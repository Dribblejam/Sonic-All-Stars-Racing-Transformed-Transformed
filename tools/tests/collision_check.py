"""Collision meshes (tools/vita_convert.py convert_collision) against the Android copies of the same meshes (name hash) on
every track in both builds: payload and fixups byte-identical, or (mobile content edits) the same structure with
different values; reports the field differences when not identical.
usage: python tools/tests/collision_check.py [track ...]"""
import collections, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack, layout_learn

z = layout_learn.obb()
names = {n.lower(): n for n in z.namelist()}
tally = collections.Counter()
ex = []
for t in (sys.argv[1:] or layout_learn.TRACKS):
    vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', 'finallevels/%s/%s.mux.svt' % (t, t)))
    an = [n for k, n in names.items() if k.startswith('data/hd/data/levels/%s/' % t) and k.endswith('.etc.cpu.sao')][0]
    A = {}
    for r in vc.read_scene(z.read(an), b''):
        if r.type == vc.COLLISION_TYPE:
            A.setdefault(r.name_hash, []).append(r)
    for r in vc.read_scene(vs[0], b''):
        if r.type != vc.COLLISION_TYPE:
            continue
        try:
            c = vc.convert_collision(r)
        except Exception as e:
            tally['conversion error'] += 1
            ex.append('%s %08x: %r' % (t, r.name_hash, e))
            continue
        tally['converted'] += 1
        cands = A.get(r.name_hash, [])
        if not cands:
            continue
        best = min(cands, key=lambda a: (len(a.payload) != len(c.payload), a.payload != c.payload))
        if best.payload == c.payload and best.fixups == c.fixups:
            tally['identical to Android'] += 1
        elif len(best.payload) == len(c.payload) and best.fixups == c.fixups:
            tally['same layout, values differ'] += 1
            if len(ex) < 12:
                d = [i for i in range(0, len(c.payload), 4) if c.payload[i:i + 4] != best.payload[i:i + 4]]
                ex.append('%s %08x: %d words differ, first %s' % (t, r.name_hash, len(d), [hex(x) for x in d[:6]]))
        else:
            tally['layout differs'] += 1
            if len(ex) < 12:
                ex.append('%s %08x: size %d vs Android %d, fixups %d vs %d' % (t, r.name_hash, len(c.payload), len(best.payload),
                                                                      len(c.fixups), len(best.fixups)))
print(dict(tally))
for e in ex:
    print('  ' + e)
