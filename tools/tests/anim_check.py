"""Animations (tools/vita_convert.py convert_anim), decoded by the Android library's own decoder (tools/anim_emu.py):
1. every animation of the shared racers whose Android copy has the same bone and frame count: converted Vita vs
   Android joint transforms at 4 frames (rotation and translation; the mobile build re-encoded its rotations in 2.14
   fixed point, so small differences are expected; large ones are content edits);
2. every animation of the new racers: all rotations unit length and all values finite at 4 frames (joints or
   rotations the animation does not drive stay zero in the output and are skipped: the game keeps the bind pose).
usage: python tools/tests/anim_check.py [racer ...]"""
import collections, math, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack, layout_learn, anim_emu

NEW = ['aiai', 'alexkidd', 'beat', 'danicapatrick', 'gilius', 'meemee', 'nights', 'pudding', 'reala', 'vyse']


def mina(r):
    for o, i in r.fixups:
        if i & 3 == 0 and not i >> 4:
            b = struct.unpack_from('<I', r.payload, o)[0]
            if r.payload[b:b + 4] == b'MINA':
                return r.payload[b:]
    return None


def frames(m):
    n = struct.unpack_from('<H', m, 0x18)[0]
    return sorted({0, n // 3, n // 2, max(n - 2, 0)})


em = anim_emu.Emu()
only = sys.argv[1:]
z = layout_learn.obb()
cmp = collections.Counter()
worst = []
for label, v, a in layout_learn.asset_pairs(z):
    if only and label.split()[-1] not in only:
        continue
    V = vc.pair_keys(r for r in vc.read_scene(v, b'') if r.type == vc.ANIM_TYPE)
    A = vc.pair_keys(r for r in vc.read_scene(a, b'') if r.type == vc.ANIM_TYPE)
    for k in set(V) & set(A):
        mv, ma = mina(vc.convert_anim(V[k])), mina(A[k])
        nb = struct.unpack_from('<H', ma, 0x16)[0]
        if struct.unpack_from('<2H', mv, 0x16) != struct.unpack_from('<2H', ma, 0x16):
            cmp['different bone/frame count (mobile re-export)'] += 1
            continue
        d = 0
        for fr in frames(ma):
            for jv, ja in zip(em.evaluate(mv, fr, 0.5, nb), em.evaluate(ma, fr, 0.5, nb)):
                dq = min(max(abs(x - y) for x, y in zip(jv[:4], ja[:4])), max(abs(x + y) for x, y in zip(jv[:4], ja[:4])))
                dt = max(abs(x - y) for x, y in zip(jv[4:7], ja[4:7])) / max(1.0, max(abs(y) for y in ja[4:7]))
                d = max(d, dq, dt)
        cmp['within 1e-3' if d < 1e-3 else 'within 1e-2' if d < 1e-2 else 'within 5e-2' if d < 5e-2 else 'over 5e-2'] += 1
        worst.append(d)
print('shared racers, converted Vita vs Android:', dict(cmp), 'median %.2g' % sorted(worst)[len(worst) // 2] if worst else '')
san = collections.Counter()
for racer in NEW:
    if only and racer not in only:
        continue
    for path in ('racers/%s/%s.mux.svt' % (racer, racer), 'fecharacters/%s_fe/%s_fe.mux.svt' % (racer, racer)):
        try:
            vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', path))
        except FileNotFoundError:
            continue
        for r in vc.read_scene(vs[0], b''):
            if r.type != vc.ANIM_TYPE:
                continue
            m = mina(vc.convert_anim(r))
            nb = struct.unpack_from('<H', m, 0x16)[0]
            ok = True
            for fr in frames(m):
                for j in em.evaluate(m, fr, 0.5, nb):
                    if not any(j[:7]):
                        continue  # joint not in this animation (the game keeps the bind pose)
                    if not all(math.isfinite(x) for x in j[:7]) or (any(j[:4]) and abs(math.sqrt(sum(x * x for x in j[:4])) - 1) > 1e-2):
                        ok = False
            san['ok' if ok else 'BAD'] += 1
print('new racers, decoded sanity:', dict(san))
# Differences over 5e-2 on shared racers are mobile content edits (2026-10-21 survey: Android drops nearly still tracks to
# the bind pose, or re-authored the motion; the five tracks' animations all match within 1e-2): reported, not failed.
print('ANIMATIONS OK' if san['ok'] and not san['BAD'] else 'CHECK FAILED')
