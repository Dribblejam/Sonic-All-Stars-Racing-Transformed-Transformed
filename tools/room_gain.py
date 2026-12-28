#!/usr/bin/env python3
"""Per-location brightness corrections for a track from one recorded race (owner, 2026-12-03: "create a tool that will tell you
whats need to achieve brightness in the various rooms similar to pc" - Burning Rangers).

Inputs: room_match.py --race's race_pairs.tsv (every matched frame pair: our time, the reference time, match quality, luminance
p25 / p50 / p75 of each), the race's session log with '[campos] t x y z' lines (gles_host campos_frame, every ~0.5 s), and the
offset between the log clock and the video (log t = video t + offset; read off the start line: the race start and each lap).

Per pair: the reference / ours median luminance (display values); smoothed over +-SMOOTH s of our time (the mean of the log
ratios, weighted by match quality); to a scene-light gain: ratio ^ GAMMA x DAMP (the display is ~ scene ^ 1 / 2.2, and only part of
the gap is closed per pass - the rooms are matched by video, not pixel for pixel), clamped to [GMIN, GMAX]. Each camera
position of the race then takes the gain at its video time. Output: a C++ include, {x, y, z, gain} rows, for gles_host's
room gain (exposure x the inverse-distance mean of the rows near the camera).

usage: room_gain.py race_pairs.tsv session.txt OFFSET|V:L,V:L,... VIDEO_START VIDEO_END OUT.inc
"""
import math
import re
import sys

SMOOTH = 3.0
GAMMA = 2.2
DAMP = 0.7   # (0.4 for build 215814: too little to see; 1.0 for 220255 over the old, too dark base - blew out the lit car and floor)
GMIN, GMAX = 0.6, 1.5


def main():
    pairs_p, log_p, off_s, v0, v1, out = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5]), sys.argv[6]
    # OFFSET: one number (log t = video t + it) or video:log anchors, piecewise linear (owner's race 17-18-20: the recording lost
    # ~4 s against the log around a 1.6 s hitch in lap 1)
    if ':' in off_s:
        anchors = sorted(tuple(map(float, a.split(':'))) for a in off_s.split(','))
    else:
        anchors = [(0.0, float(off_s)), (1000.0, 1000.0 + float(off_s))]

    def log_to_video(lt):
        for (va, la), (vb, lb) in zip(anchors, anchors[1:]):
            if lt <= lb or (vb, lb) == anchors[-1]:
                return va + (lt - la) * (vb - va) / (lb - la)
        return lt
    pairs = []
    for line in open(pairs_p).read().splitlines()[1:]:
        t, rt, q, o25, o50, o75, r25, r50, r75 = map(float, line.split('\t'))
        if o50 > 0.01 and r50 > 0.01:
            pairs.append((t, q, r50 / o50))
    cam = [tuple(map(float, m.groups())) for m in re.finditer(r'\[campos\] ([\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)', open(log_p).read())]

    def gain_at(t):
        near = [(r, q) for (pt, q, r) in pairs if abs(pt - t) <= SMOOTH]
        if len(near) < 4:
            return None
        tot = sum(q for _, q in near)
        if tot <= 0:
            return None
        lr = sum(q * math.log(r) for r, q in near) / tot  # quality-weighted mean of the log ratios
        return max(GMIN, min(GMAX, math.exp(lr * GAMMA * DAMP)))

    rows = []
    for lt, x, y, z in cam:
        vt = log_to_video(lt)
        if vt < v0 or vt > v1:
            continue
        g = gain_at(vt)
        if g is not None:
            rows.append((x, y, z, g, vt))
    with open(out, 'w') as f:
        f.write('// tools/room_gain.py (%d positions): x, y, z, scene-light gain - generated, do not edit\n' % len(rows))
        for x, y, z, g, vt in rows:
            f.write('{%.1ff, %.1ff, %.1ff, %.3ff},  // video %.1f s\n' % (x, y, z, g, vt))
    gs = sorted(r[3] for r in rows)
    print('%d positions; gain p10 %.2f p50 %.2f p90 %.2f; below 0.8: %d, above 1.25: %d' % (
        len(rows), gs[len(gs) // 10], gs[len(gs) // 2], gs[len(gs) * 9 // 10], sum(g < 0.8 for g in gs), sum(g > 1.25 for g in gs)))
    for x, y, z, g, vt in rows[::10]:
        print('  video %6.1f s  pos %7.1f %6.1f %7.1f  gain %.2f' % (vt, x, y, z, g))


if __name__ == '__main__':
    main()
