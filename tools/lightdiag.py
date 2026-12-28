#!/usr/bin/env python3
"""Light breakdown report (runtime/gles_host.cpp lightdiag_*; owner, 2026-12-02).

The app writes, for one view on Burning Rangers, six frames in a row:
  lightdiag_<start>_<k>.png  the final screen    k: 0 as played, 1 no lamps, 2 no ambient,
  lightdiag_<start>_<k>.txt  HDR scene grid          3 neither, 4 surface colour (ambient 1, no lamps),
                                                     5 as played again (camera drift check)
This splits each screen cell's HDR light into lamps / ambient / the rest (emissive, unlit, lightmaps), shows the
surface colour, and compares the final picture with a PC frame (alignment-free: brightness histogram, colour balance,
and the same 4 x 3 regions).

usage: lightdiag.py DIR [--start N] [--pc PC_FRAME.png]
"""
import argparse
import glob
import os
import re
import subprocess
import sys

MODES = ['as played', 'no lamps', 'no ambient', 'neither', 'surface colour', 'ambient x1.5', 'ambient x2', 'ambient x2.86',
         'ambient grey', 'grey x2', 'grey x2.86', 'no emissive', 'no sun', 'as played (drift)']
MODES12 = MODES[:11] + ['as played (drift)']  # (round 3: before the LED mode)
MODES13 = MODES[:12] + ['as played (drift)']  # (round 4: before the sun mode)
MODES9 = ['as played', 'no lamps', 'no ambient', 'neither', 'surface colour', 'ambient x2', 'ambient x2.86', 'ambient grey',
          'as played (drift)']  # (round 2: its modes 5-8 are invalid - the scaling compounded per draw)
OLD_MODES = ['as played', 'no lamps', 'no ambient', 'neither', 'surface colour', 'as played (drift)']  # (first version: 6 frames)


def lum(c):
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def read_grid(path):
    rows = []
    for line in open(path):
        if line.startswith('#') or not line.strip():
            continue
        rows.append([tuple(float(v) for v in cell.split()) for cell in line.split('|')])
    return rows


def read_png(path, w, h):
    """The image scaled (area average) to w x h, as rows of (r, g, b) 0..1, via ffmpeg."""
    raw = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', path, '-vf', 'scale=%d:%d:flags=area' % (w, h),
                          '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
    return [[tuple(raw[(y * w + x) * 3 + c] / 255.0 for c in range(3)) for x in range(w)] for y in range(h)]


def stats(img):
    px = [p for row in img for p in row]
    L = sorted(lum(p) for p in px)
    n = len(L)
    mean = [sum(p[c] for p in px) / n for c in range(3)]
    sat = sum((max(p) - min(p)) / max(max(p), 1e-3) for p in px) / n
    return {'mean': mean, 'lum': sum(L) / n, 'p10': L[n // 10], 'p50': L[n // 2], 'p90': L[n * 9 // 10],
            'dark': sum(1 for v in L if v < 0.1) / n, 'bright': sum(1 for v in L if v > 0.7) / n, 'sat': sat,
            'blue_red': mean[2] / max(mean[0], 1e-3)}


def table(title, grid, fn, fmt='%5.2f'):
    print('\n' + title)
    for row in grid:
        print('  ' + ' '.join(fmt % fn(c) if fn(c) is not None else '    -' for c in row))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dir')
    ap.add_argument('--start', type=int)
    ap.add_argument('--pc')
    a = ap.parse_args()
    starts = sorted({int(m.group(1)) for f in glob.glob(os.path.join(a.dir, 'lightdiag_*_0.*'))
                     for m in [re.search(r'lightdiag_(\d+)_0\.', f)] if m})
    if not starts:
        sys.exit('no lightdiag_* files in ' + a.dir)
    s = a.start or starts[-1]
    print('light breakdown %d (sequences here: %s)' % (s, ', '.join(map(str, starts))))
    base = os.path.join(a.dir, 'lightdiag_%d_' % s)
    global MODES
    nmodes = len([k for k in range(14) if os.path.exists(base + '%d.txt' % k) or os.path.exists(base + '%d.png' % k)])
    if nmodes == 6:
        MODES = OLD_MODES
    elif nmodes == 9:
        MODES = MODES9
    elif nmodes == 12:
        MODES = MODES12
    elif nmodes == 13:
        MODES = MODES13
    DRIFT = len(MODES) - 1

    # --- HDR grid: where the light comes from (before tone map / bloom / grading) ---
    g = {k: read_grid(base + '%d.txt' % k) for k in range(len(MODES)) if os.path.exists(base + '%d.txt' % k)}
    if 0 in g:
        P = g[0]
        H, W = len(P), len(P[0])
        cell = lambda k, y, x: g[k][y][x] if k in g else None
        drift = max(abs(lum(cell(DRIFT, y, x)) - lum(P[y][x])) for y in range(H) for x in range(W)) if DRIFT in g else None
        print('camera drift (largest cell change, last mode vs 0): %s' % ('%.3f' % drift if drift is not None else 'n/a'))
        table('HDR scene luminance, as played (1.0 = white before the tone map):', P, lum)
        rows_l, rows_a, rows_r, rows_s = [], [], [], []
        tot = {'lamps': 0.0, 'ambient': 0.0, 'rest': 0.0, 'all': 0.0}
        for y in range(H):
            rl, ra, rr, rs = [], [], [], []
            for x in range(W):
                p = lum(P[y][x])
                nl = lum(g[1][y][x]) if 1 in g else p
                na = lum(g[2][y][x]) if 2 in g else p
                ne = lum(g[3][y][x]) if 3 in g else 0.0
                lamps, amb = max(0.0, p - nl), max(0.0, p - na)
                tot['lamps'] += lamps; tot['ambient'] += amb; tot['rest'] += ne; tot['all'] += p
                rl.append(lamps / p if p > 1e-3 else 0.0)
                ra.append(amb / p if p > 1e-3 else 0.0)
                rr.append(ne / p if p > 1e-3 else 0.0)
                rs.append(lum(g[4][y][x]) if 4 in g else None)
            rows_l.append(rl), rows_a.append(ra), rows_r.append(rr), rows_s.append(rs)
        table('share from lamps (as played - no lamps) / as played:', rows_l, lambda v: v)
        table('share from ambient (as played - no ambient) / as played:', rows_a, lambda v: v)
        table('share from the rest (emissive / unlit / lightmaps: no lamps, no ambient) / as played:', rows_r, lambda v: v)
        table('surface colour luminance (ambient 1, no lamps):', rows_s, lambda v: v)
        t = tot['all'] or 1.0
        print('\nwhole frame HDR: lamps %.0f%%, ambient %.0f%%, rest %.0f%% (overlap / tone-free sums; > 100%% = terms not additive)'
              % (100 * tot['lamps'] / t, 100 * tot['ambient'] / t, 100 * tot['rest'] / t))
        means = {k: [sum(c[i] for row in g[k] for c in row) / (H * W) for i in range(3)] for k in g}
        for k in sorted(means):
            print('  mode %d %-20s mean HDR rgb %.3f %.3f %.3f' % (k, MODES[k], *means[k]))

    # --- final picture vs the PC ---
    if os.path.exists(base + '0.png'):
        ours = read_png(base + '0.png', 160, 100)
        so = stats(ours)
        print('\nfinal screen, as played:  mean rgb %.2f %.2f %.2f  luminance %.2f  p10 %.2f p50 %.2f p90 %.2f  dark %.0f%% bright %.0f%%  saturation %.2f  blue/red %.2f'
              % (*so['mean'], so['lum'], so['p10'], so['p50'], so['p90'], 100 * so['dark'], 100 * so['bright'], so['sat'], so['blue_red']))
        allst = {0: so}
        for k in range(1, len(MODES)):
            if os.path.exists(base + '%d.png' % k):
                sk = allst[k] = stats(read_png(base + '%d.png' % k, 160, 100))
                print('final screen, %-19s luminance %.2f  p10 %.2f p50 %.2f p90 %.2f  dark %.0f%%  blue/red %.2f'
                      % (MODES[k] + ':', sk['lum'], sk['p10'], sk['p50'], sk['p90'], 100 * sk['dark'], sk['blue_red']))
        if a.pc:
            pc = read_png(a.pc, 160, 100)
            sp = stats(pc)
            # which frame's picture is closest to the PC's (alignment-free: tone distribution and colour balance)
            dist = lambda st: (abs(st['p10'] - sp['p10']) + abs(st['p50'] - sp['p50']) + abs(st['p90'] - sp['p90'])
                               + abs(st['dark'] - sp['dark']) + 0.2 * abs(st['blue_red'] - sp['blue_red']))
            print('\ncloseness to the PC frame (lower is closer):')
            for k, st in sorted(allst.items(), key=lambda kv: dist(kv[1])):
                print('  %5.3f  mode %d %s' % (dist(st), k, MODES[k]))
            print('PC frame:                 mean rgb %.2f %.2f %.2f  luminance %.2f  p10 %.2f p50 %.2f p90 %.2f  dark %.0f%% bright %.0f%%  saturation %.2f  blue/red %.2f'
                  % (*sp['mean'], sp['lum'], sp['p10'], sp['p50'], sp['p90'], 100 * sp['dark'], 100 * sp['bright'], sp['sat'], sp['blue_red']))
            print('\n4 x 3 regions, luminance ours / PC (and blue/red ours / PC):')
            for ry in range(3):
                line = []
                for rx in range(4):
                    cells = lambda img: [img[y][x] for y in range(ry * 100 // 3, (ry + 1) * 100 // 3) for x in range(rx * 40, rx * 40 + 40)]
                    o, q = cells(ours), cells(pc)
                    lo = sum(lum(p) for p in o) / len(o)
                    lq = sum(lum(p) for p in q) / len(q)
                    bo = sum(p[2] for p in o) / max(1e-3, sum(p[0] for p in o))
                    bq = sum(p[2] for p in q) / max(1e-3, sum(p[0] for p in q))
                    line.append('%.2f/%.2f (%.1f/%.1f)' % (lo, lq, bo, bq))
                print('  ' + '   '.join(line))
    led_report(base, a.pc)
    strip_report(base)


def strip_report(base):
    """Strip shimmer (gles_host kLdLook..): 24 frames, k = 14 + 3 i + g. Round 1 (.em only): g 0 as played, 1 TAA jitter held,
    2 strips' polygon offset x 64 - the scene's cores. Round 2 (+ screenshots): g 0 as played, 1 bloom off, 2 TAA history off -
    the final screen around the strips."""
    ems = {k: base + '%d.em' % k for k in range(14, 38) if os.path.exists(base + '%d.em' % k)}
    if not ems:
        return
    shots = all(os.path.exists(base + '%d.png' % k) for k in ems)
    names = {0: 'as played', 1: 'bloom off', 2: 'TAA history off'} if shots else {0: 'as played', 1: 'TAA jitter held', 2: 'strips offset x 64'}
    hdr = open(base + '0.txt').read().split('\n')[0] if os.path.exists(base + '0.txt') else ''
    m = re.search(r'scene (\d+)x(\d+)', hdr)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (1328, 912)
    flip = float(re.search(r'flip (-?[\d.]+)', hdr).group(1)) if 'flip' in hdr else -1.0
    print('\n--- strip shimmer: %s ---' % ', '.join('%d %s' % kv for kv in names.items()))
    import statistics
    rows = {0: [], 1: [], 2: []}
    for k in sorted(ems):
        d = open(ems[k], 'rb').read()
        g = (k - 14) % 3
        cores = sum(1 for b in d if b >= 50)
        row = [k, cores]
        if shots:
            # strip pixels (the mask, rows as read) and a 1-6 px ring around them, on the final screen at the scene's size
            img = read_png(base + '%d.png' % k, w, h)
            core_l = ring_l = 0.0
            nc = nr = 0
            for y in range(0, h, 2):
                yy = y if flip < 0 else h - 1 - y
                for x in range(0, w, 2):
                    if d[y * w + x] >= 50:
                        core_l += lum(img[yy][x]); nc += 1
                    elif any(d[min(h - 1, max(0, y + dy)) * w + min(w - 1, max(0, x + dx))] >= 50 for dx, dy in ((4, 0), (-4, 0), (0, 4), (0, -4))):
                        ring_l += lum(img[yy][x]); nr += 1
            row += [core_l / max(nc, 1), ring_l / max(nr, 1)]
        rows[g].append(row)
    for g in (0, 1, 2):
        r = rows[g]
        if len(r) < 3:
            continue
        def jit(col):
            v = [x[col] for x in r]
            j = [abs(v[i] - (v[i - 1] + v[i + 1]) / 2) for i in range(1, len(v) - 1)]
            return statistics.mean(v), statistics.mean(j)
        mc, jc = jit(1)
        line = '  %-18s scene cores %6.0f (frame-to-frame change %.1f%%)' % (names[g], mc, 100 * jc / max(mc, 1))
        if shots:
            a, ja = jit(2)
            b, jb = jit(3)
            line += '; final screen on the strips %.3f (change %.4f, %.1f%%), around them %.3f (change %.4f, %.1f%%)' % (
                a, ja, 100 * ja / max(a, 1e-3), b, jb, 100 * jb / max(b, 1e-3))
        print(line)

if __name__ == '__main__':
    main()
