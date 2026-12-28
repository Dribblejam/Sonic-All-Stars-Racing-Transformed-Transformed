"""Roofed areas per track (owner, 2026-11-28: Billy Hatcher's ice cave black under the full run-time lighting - the sun cannot
reach a roofed area, and full mode drops the Vita bake; "would you be able to find this issue on other courses?").

Every lightmapped texel of the Vita track (world position, normal, Vita bake colour; lightbake.texel_map / lightmap_rgb) is
marked roofed when another lightmapped surface lies above it in the same 4-unit column, between 3 and 120 units higher.
Roofed upward-facing texels are grouped into connected regions on the 4-unit grid; regions of 150+ cells are reported with
their 5-95 % box (+ margin), the share of the region's texels that are roofed, and the mean Vita bake colour there (0-1),
so caves / tunnels / interiors stand out. Usage: roofed_zones.py <vita track> [...]  (writes analysis/roofed_zones.txt)
"""
import collections
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import lightbake  # noqa: E402
import vita_convert as vc  # noqa: E402
import re  # noqa: E402

CELL = 4.0
SIZE = 1024


def pages(res):
    out = set()
    for r in res:
        if r.type == vc.TEXTURE_TYPE:
            m = re.search(rb'_LightMap_(\d+)\b', r.payload[:0x100])
            if m:
                out.add(int(m.group(1)))
    return sorted(out)


def survey(track):
    res = lightbake.scene(track)
    pts = []  # (x, y, z, ny, (r, g, b))
    for pg in pages(res):
        tm = lightbake.texel_map(res, pg, SIZE)
        lm = lightbake.lightmap_rgb(res, pg, SIZE)
        for k, (p, n) in tm.items():
            c = lm.get(k)
            if c:
                pts.append((p[0], p[1], p[2], n[1], (c[0] / 255, c[1] / 255, c[2] / 255)))
    cols = collections.defaultdict(list)
    for i, (x, y, z, ny, c) in enumerate(pts):
        cols[(int(x // CELL), int(z // CELL))].append(y)
    for k in cols:
        cols[k].sort()
    roofed = []
    for (x, y, z, ny, c) in pts:
        ys = cols[(int(x // CELL), int(z // CELL))]
        roofed.append(any(y + 3 < h < y + 120 for h in ys))
    # regions of roofed, upward-facing texels
    cells = collections.defaultdict(list)
    for i, (x, y, z, ny, c) in enumerate(pts):
        if roofed[i] and ny > 0.5:
            cells[(int(x // CELL), int(z // CELL))].append(i)
    seen, regions = set(), []
    for start in cells:
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            cx, cz = stack.pop()
            comp.append((cx, cz))
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    nb = (cx + dx, cz + dz)
                    if nb in cells and nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
        if len(comp) >= 150:
            regions.append(comp)
    out = []
    for comp in sorted(regions, key=len, reverse=True):
        idx = [i for cl in comp for i in cells[cl]]
        xs = sorted(pts[i][0] for i in idx)
        ys = sorted(pts[i][1] for i in idx)
        zs = sorted(pts[i][2] for i in idx)
        q = lambda a, f: a[min(len(a) - 1, int(f * len(a)))]
        box = (q(xs, 0.05) - 10, q(ys, 0.05) - 10, q(zs, 0.05) - 10, q(xs, 0.95) + 10, q(ys, 0.95) + 40, q(zs, 0.95) + 10)
        col = [sum(pts[i][4][k] for i in idx) / len(idx) for k in range(3)]
        # how much of all upward texels inside the box are roofed
        inb = [j for j, p in enumerate(pts) if p[3] > 0.5 and box[0] <= p[0] <= box[3] and box[1] <= p[1] <= box[4] and box[2] <= p[2] <= box[5]]
        share = sum(1 for j in inb if roofed[j]) / max(1, len(inb))
        out.append((len(comp), box, share, col))
    return out


def main(argv):
    lines = []
    for t in argv[1:]:
        regs = survey(t)
        lines.append('%s: %d roofed regions' % (t, len(regs)))
        for n, b, share, col in regs:
            lines.append('  %5d cells  box %s  roofed %.0f%%  Vita bake %.2f %.2f %.2f' %
                         (n, '(%d, %d, %d, %d, %d, %d)' % tuple(round(v) for v in b), 100 * share, *col))
        print('\n'.join(lines[-1 - len(regs):]), flush=True)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'analysis', 'roofed_zones.txt'), 'a') as f:
        f.write('\n'.join(lines) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
