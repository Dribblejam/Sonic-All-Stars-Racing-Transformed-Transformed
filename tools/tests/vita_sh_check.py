"""The converted tracks' racer / prop lighting (tools/saartplus_build.py vita_sh_data): each Vita track's own
lighting.dat as a mobile SlShData resource, read back the way the engine reads it (GetSampleIndex): the header and hash
tables are the Vita file's, every baked cell resolves to its Vita sample with the constant term raised to at least the
default's, a position
outside every cell gets the default, and the default is the Vita default without horizontal terms (same constant and
vertical terms). Prints the light at the racing line (item boxes, cell above) and the default, by facing (shader:
dot((normal, 1), group) per channel, >= 0.1). usage: python tools/tests/vita_sh_check.py [track ...]"""
import os, struct, sys, statistics
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import saartplus_build as sb, sh_grid, vita_pack, vita_convert as vc

TRACKS = sys.argv[1:] or sorted(sb.VITA_LIGHTING)


def sides(v):
    ns = [(1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1)]
    f = [sum(max(0.1, sum(n[i] * v[4 * c + i] for i in range(3)) + v[4 * c + 3]) for c in range(3)) / 3 for n in ns]
    up = sum(max(0.1, v[4 * c + 1] + v[4 * c + 3]) for c in range(3)) / 3
    return f, up


fails = []
for t in TRACKS:
    vita = vita_pack.read_file('vita_data', 'finallevels/%s/lighting.dat' % t)
    r = sb.vita_sh_data(t)
    end = struct.unpack_from('<I', r.payload, 8)[0]
    data = r.payload[16:end]
    if r.payload[end:] != b'lighting.dat\0' or len(data) != len(vita):
        fails.append('%s: layout / name' % t)
        continue
    g, gv = sh_grid.Grid(data), sh_grid.Grid(vita)
    n = struct.unpack_from('<I', vita, 4)[0]
    if data[:sh_grid.HEAD + 8 * n] != vita[:sh_grid.HEAD + 8 * n]:
        fails.append('%s: header / hash tables changed' % t)
    floor = g.value(g.default)
    bad = 0
    for k, q in gv.cells.items():  # each baked cell: directional terms as the Vita's, constant = max(Vita's, default's)
        got = g.value(sh_grid.lookup(data, [(x + 0.5) * g.cell for x in sh_grid.cell_of(k)]))
        want = gv.value(q)
        for c in range(3):
            want[4 * c + 3] = max(want[4 * c + 3], floor[4 * c + 3])
        if any(abs(a - b) > 1.01 * max(g.sp, -g.sn) for a, b in zip(got, want)):
            bad += 1
    if bad:
        fails.append('%s: %d baked cells not the floored Vita sample' % (t, bad))
    if sh_grid.lookup(data, (1000 * g.cell, 0, 0)) != g.default:
        fails.append('%s: empty cell did not give the default' % t)
    d, dv = g.value(g.default), gv.value(gv.default)
    for c in range(3):
        if d[4 * c] or d[4 * c + 2] or abs(d[4 * c + 1] - dv[4 * c + 1]) > 2 * g.sp or abs(d[4 * c + 3] - dv[4 * c + 3]) > 2 * g.sp:
            fails.append('%s: default channel %d is not the balanced Vita default' % (t, c))
    s = vita_pack.mux_streams(vita_pack.read_file('vita_data', 'finallevels/%s/%s.mux.svt' % (t, t)))
    pk = [struct.unpack_from('<3f', x.payload, 0x130) for x in vc.read_scene(s[0], b'')
          if x.type == sb.ENTITY_INSTANCE_TYPE and len(x.payload) > 0x140 and b'pickupred' in x.payload[:0x400]]
    lit = [sides(g.value(q)) for q in (sh_grid.lookup(data, (p[0], p[1] + 1, p[2])) for p in pk if abs(p[1]) < 2000)]
    dsides, dup = sides(d)
    ovs, oup = sides(dv)
    print('%-15s racing line: side median %.2f up %.2f  | default now: sides %s up %.2f (Vita: %s)' % (
        t, statistics.median(sum(f) / 4 for f, u in lit), statistics.median(u for f, u in lit),
        '/'.join('%.2f' % x for x in dsides), dup, '/'.join('%.2f' % x for x in ovs)))
for f in fails:
    print('FAIL', f)
print('VITA SH OK' if not fails else '%d failures' % len(fails))
sys.exit(1 if fails else 0)
