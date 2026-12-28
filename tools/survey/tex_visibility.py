"""Which track textures are seen most while racing, and what their PC versions would cost (owner, 2026-11-08: upgrade the
most visible textures from the PC build, leave the rest).

Visibility: every triangle of the Vita track (tools/lightbake.py segments / placements) adds its world area to the
textures of its material, weighted by its distance to the camera path: 1 within NEAR units of a camera position, falling
to 0 at FAR. The camera path is the gCameraPositionTime of every capture (out/device_logs/*/gltrace/frame_*.txt) taken in
a session that loaded only this track. PC counterpart: the same name hash in the PC scene.

usage: python tools/survey/tex_visibility.py <track> [top N]"""
import collections
import glob
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import lightbake as lb  # noqa: E402
import saartplus_build as sb  # noqa: E402
import vita_convert as vc  # noqa: E402
import vita_pack  # noqa: E402

NEAR, FAR, CELL = 30.0, 200.0, 50.0
ROOT = os.path.join(os.path.dirname(__file__), '..', '..')


def camera_points(track):
    pts = []
    for sess in glob.glob(os.path.join(ROOT, 'out', 'device_logs', '*', 'session*.txt')):
        tracks = set(re.findall(r'\[lights\] track (\w+):', open(sess, errors='replace').read()))
        if tracks != {track}:
            continue
        for f in glob.glob(os.path.join(os.path.dirname(sess), 'gltrace', 'frame_*.txt')):
            for m in re.finditer(r'gCameraPositionTime loc=\d+ n=1: (\S+) (\S+) (\S+)', open(f, errors='replace').read()):
                pts.append(tuple(float(x) for x in m.groups()))
    return sorted(set((round(p[0]), round(p[1]), round(p[2])) for p in pts))


def weight_fn(points):
    grid = collections.defaultdict(list)
    for p in points:
        grid[(int(p[0] // CELL), int(p[2] // CELL))].append(p)
    reach = int(math.ceil(FAR / CELL))

    def w(c):
        gx, gz = int(c[0] // CELL), int(c[2] // CELL)
        best = FAR
        for dx in range(-reach, reach + 1):
            for dz in range(-reach, reach + 1):
                for p in grid.get((gx + dx, gz + dz), ()):
                    d = math.dist(p, c)
                    if d < best:
                        best = d
        return 1.0 if best <= NEAR else max(0.0, 1.0 - (best - NEAR) / (FAR - NEAR))
    return w


def material_textures(res):
    tex = {r.name_hash for r in res if r.type == vc.TEXTURE_TYPE}
    out = {}
    for r in res:
        if r.type != vc.MATERIAL_TYPE:
            continue
        hs = []
        for o, i in r.fixups:
            if i & 3 >= 2 and i >> 4 == vc.TEXTURE_TYPE:
                h = struct.unpack_from('<I', r.payload, o)[0]
                if h in tex:
                    hs.append(h)
        out[r.name_hash] = hs
    return out


def texture_names(res):
    out = {}
    for r in res:
        if r.type == vc.TEXTURE_TYPE:
            m = re.search(rb'([\w\-]+)\.(?:tga|dds)', bytes(r.payload))
            w = struct.unpack_from('<17I', r.payload, 0)
            out[r.name_hash] = (m.group(1).decode() if m else '%08x' % r.name_hash, w[3], w[4])
    return out


def main(argv):
    track = argv[1]
    top = int(argv[2]) if len(argv) > 2 else 40
    pts = camera_points(track)
    print('%s: %d camera positions from captures' % (track, len(pts)))
    if not pts:
        raise SystemExit('no captures for this track')
    w = weight_fn(pts)
    res = lb.scene(track)
    mats = {r.name_hash: r for r in res if r.type == vc.MATERIAL_TYPE}
    mtex = material_textures(res)
    names = texture_names(res)
    place = lb.placements(res)
    seen, total = collections.Counter(), collections.Counter()
    for r in res:
        if r.type != vc.MODEL_TYPE or r.name_hash not in place:
            continue
        mlist = lb.model_materials(r, mats)
        for (mi, els, count, stride, src, base, gpu, ioff, first, basev, runs) in lb.segments(r):
            mat = mlist[mi] if mi is not None and mi < len(mlist) else None
            if mat is None:
                continue
            texs = mtex.get(mat.name_hash, [])
            pe = next((e for e in els if e[4] == 0 and e[5] == 0), None)
            if not texs or pe is None or pe[2] != 5:
                continue
            for rows in place[r.name_hash]:
                cache = {}
                for a, n in runs:
                    for t in range(first + a, first + a + n - 2, 3):
                        ids = [struct.unpack_from('<H', gpu, ioff + 2 * (t + k))[0] + basev for k in range(3)]
                        if max(ids) >= count:
                            continue
                        vs = []
                        for i in ids:
                            if i not in cache:
                                cache[i] = lb.transform(rows, struct.unpack_from('<3f', src, base + i * stride + pe[1]))
                            vs.append(cache[i])
                        e1 = [vs[1][k] - vs[0][k] for k in range(3)]
                        e2 = [vs[2][k] - vs[0][k] for k in range(3)]
                        cr = (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])
                        area = 0.5 * math.sqrt(sum(x * x for x in cr))
                        c = [sum(v[k] for v in vs) / 3 for k in range(3)]
                        wt = w(c) * area
                        for h in texs:
                            seen[h] += wt
                            total[h] += area
    pc = {r.name_hash: r for r in vc.read_scene(vita_pack.read_file(sb.PC, 'levels/%s/%s.cpu.spc' % (track, track)),
                                               vita_pack.read_file(sb.PC, 'levels/%s/%s.gpu.spc' % (track, track)))
          if r.type == vc.TEXTURE_TYPE}
    print('%-44s %10s %9s  %-11s %-11s %8s' % ('texture', 'seen area', 'all area', 'ours', 'PC', 'PC MB'))
    tot_mb = 0.0
    for h, a in seen.most_common(top):
        n, tw, th = names.get(h, ('?', 0, 0))
        p = pc.get(h)
        if p is not None and p.gpu[:4] == b'DDS ':
            ph, pw = struct.unpack_from('<2I', p.gpu, 12)
            pcs = '%dx%d' % (pw, ph)
            mb = len(p.gpu) / 1e6
            if pw * ph > tw * th:
                tot_mb += mb
        else:
            pcs, mb = '-', 0.0
        print('%-44s %10.0f %9.0f  %-11s %-11s %8.2f' % (n[:44], a, total[h], '%dx%d' % (tw, th), pcs, mb))
    print('PC data for the larger ones above: %.1f MB' % tot_mb)


if __name__ == '__main__':
    main(sys.argv)
