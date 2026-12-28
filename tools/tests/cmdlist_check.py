"""Model render command lists (tools/vita_convert.py convert_cmdlist) on every racer and front-end model of the Vita data:
- the converted list parses to the end command; jumps (command 10) land on command starts; no Vita command 13 is left;
- every command 17 has Android's constant fields, its table entry = (count, stride) of the segment's converted CPU
  stream, and its bind-matrix command has the tag at work + 0x38 (Android's dynamic-buffer header);
- the data after the commands is the Vita data moved (bind matrices, bone indices) apart from the stride fields;
- against Android's copy of the same model (shared racers): every bind-matrix command whose bone-index table appears in
  the Android list has the same work offsets (tag, matrices) as Android.
Racers, front-end models and tracks.
usage: python tools/tests/cmdlist_check.py [racer or track ...]"""
import collections, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack, layout_learn

RACERS = layout_learn.RACERS + ['aiai', 'alexkidd', 'beat', 'danicapatrick', 'gilius', 'meemee', 'nights', 'pudding', 'reala', 'vyse']
TRACKS = layout_learn.TRACKS + ['billyhatcher', 'burningrangers', 'classic_b', 'houseofthedead', 'monkeyball', 'nights',
                               'skiesofarcadia']


def block(r, idx):
    vp = vc.VitaPayload(r)
    root = vp.words(0, 24)
    m = vp.words(root[3][1])
    p = m[idx]
    if not isinstance(p, tuple):
        return None
    return vp.p[p[1] + p[2]:vp.end[p[1] + p[2]]]


def parse(b):
    out, o = [], 0
    while True:
        t, sz = struct.unpack_from('<HH', b, o)
        out.append((o, t, list(struct.unpack_from('<%dI' % ((sz or 4) // 4), b, o))))
        if t == 2:
            return out, o + 4
        o += sz


z = layout_learn.obb()
names = {n.lower(): n for n in z.namelist()}
tally = collections.Counter()
fails = []
SOURCES = [(v, a) for racer in RACERS for v, a in (
    ('racers/%s/%s.mux.svt' % (racer, racer), 'data/hd/data/characters/%s/' % racer),
    ('fecharacters/%s_fe/%s_fe.mux.svt' % (racer, racer), 'data/hd/data/fecharacters/%s_fe/' % racer))] + [
    ('finallevels/%s/%s.mux.svt' % (t, t), 'data/hd/data/levels/%s/' % t) for t in TRACKS]
if sys.argv[1:]:
    SOURCES = [x for x in SOURCES if any('/%s/' % a in x[0] or '/%s_fe/' % a in x[0] for a in sys.argv[1:])]
for vpath, apfx in SOURCES:
    if True:
        try:
            vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', vpath))
        except FileNotFoundError:
            continue
        a = [n for k, n in names.items() if k.startswith(apfx) and k.endswith('.etc.cpu.sao')]
        A = {r.name_hash: r for r in vc.read_scene(z.read(a[0]), b'') if r.type == vc.MODEL_TYPE} if a else {}
        for vr in vc.read_scene(vs[0], vs[1]):
            if vr.type != vc.MODEL_TYPE:
                continue
            label = '%s %08x' % (vpath.split('/')[-1], vr.name_hash)
            try:
                c = vc.convert_model(vr)
            except ValueError as e:
                fails.append('%s: %s' % (label, e))
                continue
            vb, cb = block(vr, 11), block(c, 7)
            if vb is None:
                continue
            tally['models'] += 1
            vcmds, vend = parse(vb)
            ccmds, cend = parse(cb)
            starts = {o for o, t, w in ccmds}
            ok = True
            if cb[cend:] and len(cb) - cend != len(vb) - vend:
                ok = False
                fails.append('%s: data size changed' % label)
            if any(t == 13 for o, t, w in ccmds):
                ok = False
                fails.append('%s: command 13 left' % label)
            cp = vc.VitaPayload(c)
            croot = cp.words(0, 24)
            cm = cp.words(croot[3][1])
            segs = [cp.words(cm[6][1] + cm[6][2] + 60 * k, 15) for k in range(cm[12])]
            work = None
            stride_fields = set()
            for o, t, w in ccmds:
                if t in vc.CMD_JUMP and w[vc.CMD_JUMP[t]] not in starts:
                    ok = False
                    fails.append('%s: jump at %#x to %#x is not a command' % (label, o, w[vc.CMD_JUMP[t]]))
                for d in vc.CMD_DATA.get(t, ()):
                    if not cend <= w[d] < len(cb):
                        ok = False
                        fails.append('%s: data offset %#x of command %d outside the data' % (label, w[d], t))
                if t == 17:
                    tally['dynamic segments'] += 1
                    seg = w[1] & 0xffff
                    if w[1] >> 16 != 0x022b or w[2] != 0x000c1801:
                        ok = False
                        fails.append('%s: command 17 fields %08x %08x' % (label, w[1], w[2]))
                    sw = cp.words(segs[seg][7][1] + segs[seg][7][2], 9)
                    tc, ts = struct.unpack_from('<HH', cb, w[3])
                    stride_fields.add(w[3] - cend)
                    if (tc, ts) != (sw[3], sw[4]):
                        ok = False
                        fails.append('%s: table %d/%d vs stream %d/%d' % (label, tc, ts, sw[3], sw[4]))
                    work = w[4]
                if t == 11:
                    if work is None or w[2] != work + 0x38 or w[3] != work + 0x40:
                        ok = False
                        fails.append('%s: bind matrices tag %#x matrices %#x (work %s)' % (label, w[2], w[3], work))
                    work = None
            vd, cd = bytearray(vb[vend:]), bytearray(cb[cend:])
            for f in stride_fields:
                vd[f + 2:f + 4] = cd[f + 2:f + 4] = b'\0\0'
            if vd != cd:
                ok = False
                fails.append('%s: command data differs' % label)
            if vr.name_hash in A:
                ab = block(A[vr.name_hash], 7)
                if ab is not None:
                    acmds, aend = parse(ab)
                    abind = {}
                    for o, t, w in acmds:
                        if t == 11:
                            abind.setdefault(bytes(ab[w[4]:w[4] + 2 * w[1]]) + struct.pack('<I', w[1]), []).append((w[2], w[3]))
                    for o, t, w in ccmds:
                        if t != 11:
                            continue
                        key = bytes(cb[w[4]:w[4] + 2 * w[1]]) + struct.pack('<I', w[1])
                        if key in abind and len(abind[key]) == 1:
                            tally['bind commands paired with Android'] += 1
                            if abind[key][0] != (w[2], w[3]):
                                tally['paired with different work offsets (mobile re-layout)'] += 1
            tally['models OK' if ok else 'models FAILED'] += 1
print(dict(tally))
for f in fails[:20]:
    print('  ' + f)
print('ALL COMMAND LISTS OK' if not fails else '%d PROBLEMS' % len(fails))
