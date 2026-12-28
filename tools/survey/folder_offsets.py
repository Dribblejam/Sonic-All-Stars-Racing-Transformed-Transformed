"""Placed models whose parent folder moves them differently in the shipped track than on the PC (a PC model swapped into a Vita slot keeps the Vita's
folder: Dream Valley's trees stood 2107 units outside the track, 2026-12-23).  usage: folder_offsets.py <out.zip> [track ...]"""
import re, struct, sys, zipfile
sys.path.insert(0, 'tools')
import saartplus_build as B, vita_convert as vc, vita_pack
INST, FOLDER = 0x0e874eed, 0x0efd30b1
u32 = lambda q, o: struct.unpack_from('<I', q, o)[0]


def placed(res):
    """model hash -> [world matrix of each instance: its own x its folder's]"""
    folder = {u32(r.payload, 20): r.payload for r in res if r.type == FOLDER and len(r.payload) >= 0x140}
    model = {u32(r.payload, 20): r for r in res if len(r.payload) >= 24}
    out = {}
    for r in res:
        q = r.payload
        if r.type != INST or len(q) < 0x184:
            continue
        p, d = u32(q, 0x40), u32(q, 0x68)
        par = u32(q, p) if 0x140 <= p <= len(q) - 4 else 0
        dh = u32(q, d) if 0x140 <= d <= len(q) - 4 else 0
        a = struct.unpack_from('<16f', q, 0x100)
        f = struct.unpack_from('<16f', folder[par], 0x100) if par in folder else None
        out.setdefault(dh, []).append((a, f, par))
    return out


def world(a, f):
    t = a[12:15]
    return t if f is None else tuple(sum(t[i] * f[4 * i + k] for i in range(3)) + f[12 + k] for k in range(3))


def main():
    z = zipfile.ZipFile(sys.argv[1])
    names = set(z.namelist())
    tracks = sys.argv[2:] or sorted({m[1] for n in names if (m := re.match(r'data/hd/data/levels/([^/]+)/\1\.etc\.cpu\.sao$', n))})
    for t in tracks:
        base = 'data/hd/data/levels/%s/%s.etc.' % (t, t)
        try:
            S = vc.read_scene(z.read(base + 'cpu.sao'), z.read(base + 'gpu.sao'))
            pc = vc.read_scene(vita_pack.read_file(B.PC, 'levels/%s/%s.cpu.spc' % (t, t)), b'')
            V = B.vita_sources(t)
        except Exception as e:
            print(t, '- skipped:', repr(e)[:90]); continue
        # a swapped-in model: its mesh sphere is the PC's and not the Vita's of the same hash
        sph = lambda r: tuple(round(x, 1) for x in struct.unpack_from('<4f', r.payload, 0x10))
        vit = {r.name_hash: sph(r) for r in V if r.type == vc.MODEL_TYPE}
        pcs = {}
        for r in pc:
            if r.type == vc.MODEL_TYPE:
                pcs.setdefault(sph(r), r.name_hash)
        P, n, bad = placed(pc), 0, 0
        Q = placed(S)
        for r in S:
            if r.type != vc.MODEL_TYPE or sph(r) not in pcs or vit.get(r.name_hash) == sph(r):
                continue
            want = [world(a, f) for a, f, _ in P.get(pcs[sph(r)], [])]
            for a, f, par in Q.get(r.name_hash, []):
                n += 1
                w = world(a, f)
                d = min((max(abs(x - y) for x, y in zip(w, v)) for v in want), default=None)
                if d is None or d > 1.0:
                    m = re.search(rb'[a-z]\w*:se_[\w.]+', r.payload)
                    bad += 1
                    print('  %s %08x %s: stands at %s, nearest PC one %s units away; folder %08x at %s' % (
                        t, r.name_hash, m[0].decode()[:80] if m else '?', [round(x, 1) for x in w], 'none' if d is None else round(d, 1), par, f and [round(x, 1) for x in f[12:15]]))
        print('%s: %d placed PC models with another mesh than the Vita\'s, %d not where the PC has one' % (t, n, bad))


if __name__ == '__main__':
    main()
