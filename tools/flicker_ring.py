"""Reads gltrace/ring_<frame>.txt (runtime/gles_host.cpp, the flicker recorder): draws that blink for up to two frames, draws
whose textures or vertex setup change for up to two frames, static draws whose object matrix jumps away and back, and jumps in lights, cached casters or frame time.
usage: python tools/flicker_ring.py <ring file>"""
import collections
import sys

frames = []
for line in open(sys.argv[1]):
    w = line.split()
    if w[0] == 'F':
        frames.append({'n': int(w[1]), 'ms': float(w[2]), 'lights': int(w[3]), 'cached': int(w[4]), 'draws': [],
                       'casters': int(w[6]) if len(w) > 7 else None, 'cset': int(w[7]) if len(w) > 7 else None})
    else:
        frames[-1]['draws'].append(tuple(int(x) for x in w[:9]))
        frames[-1].setdefault('pos', []).append(tuple(float(x) for x in w[9:12]) if len(w) >= 12 else None)
        frames[-1].setdefault('rot', []).append(tuple(float(x) for x in w[12:21]) if len(w) >= 21 else None)
print('%d frames, %d .. %d' % (len(frames), frames[0]['n'], frames[-1]['n']))
geo = [collections.Counter(d[:5] for d in f['draws']) for f in frames]
full = [collections.Counter(d[:8] for d in f['draws']) for f in frames]
world = [collections.Counter(d[:5] + (d[8],) for d in f['draws']) for f in frames]
has_rot = any(r for f in frames for r in f.get('rot', []))  # rings with whole matrices: tested by value below
out = []
for w in (1, 2):
    for t in range(1, len(frames) - w):
        a, b = geo[t - 1], geo[t + w]
        for k in set(a) & set(b):
            n = min(a[k], b[k])
            m = max(geo[t + j][k] for j in range(w))
            if m < n:
                out.append(('gone', w, frames[t]['n'], k, n - m))
        for j in range(w):
            for k, c in geo[t + j].items():
                if c > max(a[k], b[k]):
                    out.append(('extra', w, frames[t]['n'], k, c - max(a[k], b[k])))
        fa, fb = full[t - 1], full[t + w]
        for k in set(fa) & set(fb):
            if min(fa[k], fb[k]) > max(full[t + j][k] for j in range(w)) and geo[t][k[:5]] >= min(a[k[:5]], b[k[:5]]):
                out.append(('texture/vao', w, frames[t]['n'], k, 1))
        wa, wb = world[t - 1], world[t + w]
        for k in (set(wa) & set(wb)) if not has_rot else ():
            if min(wa[k], wb[k]) > max(world[t + j][k] for j in range(w)) and geo[t][k[:5]] >= min(a[k[:5]], b[k[:5]]):
                out.append(('matrix', w, frames[t]['n'], k, 1))
out.sort(key=lambda e: -e[3][2])
kinds = collections.Counter(e[0] for e in out)
print('events', dict(kinds))
print('kind frames from frame | prog mode count ibo first [tex0 tex1 vao | matrix hash] x n')
for e in out[:40]:
    print(e[0], e[1], e[2], '|', *e[3], 'x', e[4])
# position jumps (rings written since 2026-11-07 carry each draw's own gWorld translation): a draw that appears once per
# frame and is, for one frame, far from the midpoint of its neighbours (more than 3 units and half their spread)
pos = []
for f in frames:
    c = collections.Counter(d[:5] for d in f['draws'])
    pos.append({d[:5]: p for d, p in zip(f['draws'], f.get('pos', [])) if p and c[d[:5]] == 1})
jumps = []
for t in range(1, len(frames) - 1):
    for k, p in pos[t].items():
        a, b = pos[t - 1].get(k), pos[t + 1].get(k)
        if not a or not b:
            continue
        mid = [(x + y) / 2 for x, y in zip(a, b)]
        off = sum((x - y) ** 2 for x, y in zip(p, mid)) ** 0.5
        spread = sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5
        if off > max(3.0, 0.5 * spread):
            jumps.append((round(off, 1), frames[t]['n'], k, a, p, b))
jumps.sort(reverse=True)
# rotation / scale jumps (2026-11-08: hash and rounded-value tests flagged last-bit noise and the turning points of smooth
# swings): a draw drawn once per frame whose 3x3 is, for one frame, more than 0.05 away from both neighbours while the
# neighbours agree within a quarter of that
rots = []
for f in frames:
    c = collections.Counter(d[:5] for d in f['draws'])
    rots.append({d[:5]: r for d, r in zip(f['draws'], f.get('rot', [])) if r and c[d[:5]] == 1})
for t in range(1, len(frames) - 1):
    for k, r in rots[t].items():
        a, b = rots[t - 1].get(k), rots[t + 1].get(k)
        if not a or not b:
            continue
        da = max(abs(x - y) for x, y in zip(r, a))
        db = max(abs(x - y) for x, y in zip(r, b))
        dab = max(abs(x - y) for x, y in zip(a, b))
        if min(da, db) > 0.05 and dab < 0.0125:
            out.append(('matrix', 1, frames[t]['n'], k + (round(min(da, db), 3),), 1))
print('position jumps (one frame away from its neighbours): %d' % len(jumps))
for j in jumps[:20]:
    print('  %.1f units at frame %d | %s | before %s, at %s, after %s' % j)
for kind in ('matrix', 'texture/vao'):
    ev = [e for e in out if e[0] == kind]
    print('%s events: %d' % (kind, len(ev)))
    for e in ev[:20]:
        print('  ', e[1], e[2], '|', *e[3], 'x', e[4])
print('per frame: most events')
per = collections.Counter(e[2] for e in out)
print(per.most_common(12))
print('frame time over 25 ms', [(f['n'], f['ms']) for f in frames if f['ms'] > 25][:20])
print('light count changes', [(f['n'], f['lights']) for p, f in zip(frames, frames[1:]) if p['lights'] != f['lights']][:30])
print('cached caster jumps', [(f['n'], p['cached'], f['cached']) for p, f in zip(frames, frames[1:]) if abs(p['cached'] - f['cached']) > 25][:30])
# shadow casters (rings since 2026-11-07): the set in the maps changing for one or two frames and coming back
blinks = []
for w in (1, 2):
    for t in range(1, len(frames) - w):
        a, b = frames[t - 1], frames[t + w]
        if a['cset'] is None or a['cset'] != b['cset']:
            continue
        if all(frames[t + j]['cset'] != a['cset'] for j in range(w)):
            blinks.append((frames[t]['n'], w, a['casters'], [frames[t + j]['casters'] for j in range(w)]))
print('shadow caster set blinks (frame, frames, casters before, during):', blinks[:30])
# matrix events with the rotations (rings since 2026-11-07, 21 fields): the usual 3x3 and the one-frame one
by_n = {f['n']: f for f in frames}
shown = 0
for e in out:
    if e[0] != 'matrix' or e[1] != 1 or shown >= 6:
        continue
    k, n = e[3], e[2]
    def rot(fn):
        f = by_n.get(fn)
        if not f or 'rot' not in f:
            return None
        for d, r in zip(f['draws'], f['rot']):
            if d[:5] == k[:5] and d[8] == k[5]:
                return r
        for d, r in zip(f['draws'], f['rot']):
            if d[:5] == k[:5]:
                return r
        return None
    a, b = rot(n - 1), rot(n)
    # objects drawn more than once a frame (copies of the same geometry) are skipped: the pairing could mix the copies up
    # (ring 7840: a '180 degree flip' that was two different copies)
    many = any(sum(1 for d in by_n[fn]['draws'] if d[:5] == k[:5]) > 1 for fn in (n - 1, n) if fn in by_n)
    if a and b and not many:
        shown += 1
        print('rotation at frame %d for %s:' % (n, k[:5]))
        print('   usual   ', ' '.join('%7.3f' % x for x in a))
        print('   one frame', ' '.join('%7.3f' % x for x in b))

