#!/usr/bin/env python3
"""Room-by-room brightness / colour match of a race recording against a reference clip (owner, 2026-12-03: "create a tool that
will tell you whats need to achieve brightness in the various rooms similar to pc").

1. Samples both videos (2 a second), centre crop (HUDs differ; their corners and the touch controls left out).
2. Matches places: each frame's edge map (Sobel of luminance at 32 x 18, zero mean, unit length - brightness hardly changes it);
   a dynamic time warping path over the two sequences (both drive the same course forward) pairs ours with the reference.
3. Splits the path into segments ("rooms": runs of matched pairs, a new one where the reference changes scene) and for each
   compares the pictures: p10 / p50 / p90 luminance, mean r g b, blue / red.
4. Fits what turns ours into the reference there: out = gain x in ^ contrast (on luminance, from p10 / p90 and p50), and per channel
   colour gains after that. contrast > 1: our darks too light against our lights; gain < 1: ours too bright; colour gains:
   the tint needed.
5. Writes OUT/room_match.txt and OUT/pairs_<n>.png (ours | reference for each segment's best pair) to check the matching.

usage: room_match.py OURS.mp4 REFERENCE.mp4 OUT_DIR [--fps 2]
"""
import math
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hdr_decode import ffmpeg_rgb24  # noqa: E402  (the owner's recordings are HDR PQ)

W, H = 160, 90          # stats size
DW, DH = 32, 18          # descriptor size
CROP = 'crop=iw*0.7:ih*0.62:iw*0.15:ih*0.1'  # centre: no HUD corners, no touch controls at the bottom


def frames(path, fps):
    raw = ffmpeg_rgb24(path, 'fps=%g,%s,scale=%d:%d' % (fps, CROP, W, H))
    n = len(raw) // (W * H * 3)
    return [raw[k * W * H * 3:(k + 1) * W * H * 3] for k in range(n)]


def lum_list(f):
    return [0.2126 * f[i] + 0.7152 * f[i + 1] + 0.0722 * f[i + 2] for i in range(0, len(f), 3)]


def descriptor(f):
    L = lum_list(f)
    # box-downscale to DW x DH
    sx, sy = W // DW, H // DH
    g = [[sum(L[(y * sy + j) * W + x * sx + i] for j in range(sy) for i in range(sx)) / (sx * sy) for x in range(DW)] for y in range(DH)]
    # gradient magnitude (log luminance: brightness changes scale, the log turns them into offsets the gradient removes)
    lg = [[math.log(1.0 + v) for v in row] for row in g]
    d = []
    for y in range(1, DH - 1):
        for x in range(1, DW - 1):
            gx = lg[y][x + 1] - lg[y][x - 1]
            gy = lg[y + 1][x] - lg[y - 1][x]
            d.append(math.sqrt(gx * gx + gy * gy))
    m = sum(d) / len(d)
    d = [v - m for v in d]
    n = math.sqrt(sum(v * v for v in d)) or 1.0
    d = [v / n for v in d]
    # + the coarse light / dark layout (8 x 4, log luminance, zero mean, unit length): windows, floors, tunnels - big shapes the
    # karts and the racing line change less than the edges
    c = [sum(lg[y][x] for y in range(yy * DH // 4, (yy + 1) * DH // 4) for x in range(xx * DW // 8, (xx + 1) * DW // 8)) for yy in range(4) for xx in range(8)]
    mc = sum(c) / len(c)
    c = [v - mc for v in c]
    nc = math.sqrt(sum(v * v for v in c)) or 1.0
    return [v * 0.6 for v in d] + [v / nc * 0.8 for v in c]  # (weights: the layout counts more; total length 1)


def stats(f):
    L = sorted(lum_list(f))
    n = len(L)
    r = sum(f[0::3]) / n
    gch = sum(f[1::3]) / n
    b = sum(f[2::3]) / n
    return {'p10': L[n // 10] / 255, 'p50': L[n // 2] / 255, 'p90': L[n * 9 // 10] / 255, 'mean': sum(L) / n / 255,
            'rgb': (r / 255, gch / 255, b / 255)}


def dtw(A, B, band=0.15):
    """Monotonic alignment of descriptor sequences A, B (cost 1 - cosine), within +- band (share of the length) of proportional
    progress (both run intro to finish). Returns the path [(i, j)] and the cost table."""
    na, nb = len(A), len(B)
    INF = float('inf')
    cost = [[2.0] * nb for _ in range(na)]
    w = max(3, int(band * nb))
    for i in range(na):
        a = A[i]
        jc = int(i * (nb - 1) / max(na - 1, 1))
        for j in range(max(0, jc - w), min(nb, jc + w + 1)):
            b = B[j]
            cost[i][j] = 1.0 - sum(x * y for x, y in zip(a, b))
    D = [[INF] * (nb + 1) for _ in range(na + 1)]
    D[0][0] = 0.0
    for i in range(1, na + 1):
        Di, Dp, ci = D[i], D[i - 1], cost[i - 1]
        for j in range(1, nb + 1):
            Di[j] = ci[j - 1] + min(Dp[j], Di[j - 1], Dp[j - 1])
    i, j, path = na, nb, []
    while i > 0 and j > 0:
        path.append((i - 1, j - 1))
        c = min((D[i - 1][j - 1], 0), (D[i - 1][j], 1), (D[i][j - 1], 2))
        if c[1] == 0:
            i, j = i - 1, j - 1
        elif c[1] == 1:
            i -= 1
        else:
            j -= 1
    path.reverse()
    return path, cost


def fit(o, r):
    """out = gain x in ^ k on luminance (k from the p10 / p90 spread, gain from the medians), then channel gains."""
    eps = 1e-3
    lo, hi = max(o['p10'], eps), max(o['p90'], eps)
    rlo, rhi = max(r['p10'], eps), max(r['p90'], eps)
    k = math.log(rhi / rlo) / math.log(hi / lo) if hi / lo > 1.05 else 1.0
    gain = max(r['p50'], eps) / max(o['p50'], eps) ** k
    # colour: our mean after the luminance map, against the reference's mean, per channel (normalized to green)
    oc = [max(c, eps) for c in o['rgb']]
    rc = [max(c, eps) for c in r['rgb']]
    cg = [(rc[c] / rc[1]) / (oc[c] / oc[1]) for c in range(3)]
    return k, gain, cg


def save_pair(path, fo, fr):
    both = bytearray()
    for y in range(H):
        both += fo[y * W * 3:(y + 1) * W * 3] + fr[y * W * 3:(y + 1) * W * 3]
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (2 * W, H), '-i', '-',
                    '-vf', 'scale=%d:%d:flags=neighbor' % (4 * W, 2 * H), path], input=bytes(both), check=True)


def main():
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    fps = 2.0
    for x in sys.argv[1:]:
        if x.startswith('--fps='):
            fps = float(x.split('=')[1])
    ours_p, ref_p, out = a[0], a[1], a[2]
    os.makedirs(out, exist_ok=True)
    print('reading ...', file=sys.stderr)
    O, R = frames(ours_p, fps), frames(ref_p, fps)
    keep_o = [k for k, f in enumerate(O) if stats(f)['mean'] > 0.03]
    keep_r = [k for k, f in enumerate(R) if stats(f)['mean'] > 0.03]
    print('descriptors (%d ours, %d reference) ...' % (len(keep_o), len(keep_r)), file=sys.stderr)
    DO = [descriptor(O[k]) for k in keep_o]
    DR = [descriptor(R[k]) for k in keep_r]
    print('aligning ...', file=sys.stderr)
    path, cost = dtw(DO, DR)
    # segments: a new one when the reference index has advanced ~6 s or the match changes a lot
    seg_len = int(6 * fps)
    segs, cur = [], []
    for i, j in path:
        if cur and (j - cur[0][1] >= seg_len):
            segs.append(cur)
            cur = []
        cur.append((i, j))
    if cur:
        segs.append(cur)
    lines = ['room match: %s vs %s, %g samples / s' % (os.path.basename(ours_p), os.path.basename(ref_p), fps),
             'per segment: reference time, our time, match quality (cosine of edge maps, 1 = same layout), luminance p10 / p50 / p90 ours -> reference,',
             'blue / red ours -> reference, and what turns ours into the reference: contrast k (out ~ gain x in ^ k on luminance; > 1 = darken our',
             'darks against our lights), gain (overall, after k), colour gains r g b (relative to green).', '']
    tot = []
    for n, sg in enumerate(segs):
        good = [(i, j) for i, j in sg if 1.0 - cost[i][j] > 0.35]
        if len(good) < 2:
            continue
        so = [stats(O[keep_o[i]]) for i, j in good]
        sr = [stats(R[keep_r[j]]) for i, j in good]
        avg = lambda L, key: sum(s[key] for s in L) / len(L)
        o = {k: avg(so, k) for k in ('p10', 'p50', 'p90', 'mean')}
        r = {k: avg(sr, k) for k in ('p10', 'p50', 'p90', 'mean')}
        o['rgb'] = tuple(sum(s['rgb'][c] for s in so) / len(so) for c in range(3))
        r['rgb'] = tuple(sum(s['rgb'][c] for s in sr) / len(sr) for c in range(3))
        k, gain, cg = fit(o, r)
        q = sum(1.0 - cost[i][j] for i, j in good) / len(good)
        bi, bj = max(good, key=lambda p: 1.0 - cost[p[0]][p[1]])
        save_pair(os.path.join(out, 'pairs_%02d.png' % n), O[keep_o[bi]], R[keep_r[bj]])
        t_r = keep_r[good[0][1]] / fps
        t_o = keep_o[good[0][0]] / fps
        lines.append('%2d  ref %5.1fs  ours %5.1fs  match %.2f  lum %.3f/%.3f/%.3f -> %.3f/%.3f/%.3f  b/r %.2f -> %.2f   k %.2f  gain %.2f  colour %.2f %.2f %.2f'
                     % (n, t_r, t_o, q, o['p10'], o['p50'], o['p90'], r['p10'], r['p50'], r['p90'],
                        o['rgb'][2] / max(o['rgb'][0], 1e-3), r['rgb'][2] / max(r['rgb'][0], 1e-3), k, gain, cg[0], cg[1], cg[2]))
        tot.append((len(good), k, gain, cg, q))
    if tot:
        wsum = sum(t[0] for t in tot)
        k = sum(t[0] * t[1] for t in tot) / wsum
        gain = sum(t[0] * t[2] for t in tot) / wsum
        cg = [sum(t[0] * t[3][c] for t in tot) / wsum for c in range(3)]
        lines += ['', 'whole race (weighted by matched samples): contrast k %.2f, gain %.2f, colour %.2f %.2f %.2f' % (k, gain, *cg),
                  'segments %d, mean match %.2f' % (len(tot), sum(t[4] for t in tot) / len(tot))]
    open(os.path.join(out, 'room_match.txt'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))


def main_pairs():
    """room_match.py OURS.mp4 REFERENCE.mp4 OUT_DIR --pair=OURS_FRAME:REF_FRAME [--pair=...]"""
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    ours_p, ref_p, out = a[0], a[1], a[2]
    os.makedirs(out, exist_ok=True)
    rep = []
    for x in sys.argv[1:]:
        if x.startswith('--pair='):
            on, rn = (int(v) for v in x.split('=')[1].split(':'))
            text, img, w, h = pair_report(ours_p, on, ref_p, rn)
            rep.append(text)
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (2 * w, h), '-i', '-',
                            os.path.join(out, 'pair_%d_%d.png' % (on, rn))], input=img, check=True)
    open(os.path.join(out, 'pairs.txt'), 'w').write('\n\n'.join(rep) + '\n')
    print('\n\n'.join(rep))



# ---- pair mode: frames picked by hand (the automatic match is weak: the camera, field of view and racing line differ) ----
def frame_at(path, n, w=320, h=180):
    raw = ffmpeg_rgb24(path, "select=eq(n\\,%d),%s,scale=%d:%d" % (n, CROP, w, h), post=('-fps_mode', 'passthrough', '-frames:v', '1'))
    return raw, w, h


def pair_report(ours_p, on, ref_p, rn):
    """Lit and shadowed parts compared separately: the brightest third of each picture (lit: lamps / sun) and the darkest third
    (shadow: ambient). For each, the mean colour ours / reference and the light needed (reference / ours per channel), and the
    whole picture's spread (p10 / p50 / p90) and contrast fit."""
    fo, w, h = frame_at(ours_p, on)
    fr, _, _ = frame_at(ref_p, rn)
    def parts(f):
        px = [(f[i], f[i + 1], f[i + 2]) for i in range(0, len(f), 3)]
        L = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in px]
        idx = sorted(range(len(px)), key=lambda k: L[k])
        n = len(idx)
        def mean(sel):
            return tuple(sum(px[k][c] for k in sel) / len(sel) / 255 for c in range(3))
        return {'dark': mean(idx[:n // 3]), 'mid': mean(idx[n // 3:2 * n // 3]), 'lit': mean(idx[2 * n // 3:]), 'rgb': mean(idx),
                'p10': L[idx[n // 10]] / 255, 'p50': L[idx[n // 2]] / 255, 'p90': L[idx[n * 9 // 10]] / 255}
    o, r = parts(fo), parts(fr)
    out = ['pair: ours frame %d  /  reference frame %d' % (on, rn),
           '  luminance p10 / p50 / p90: ours %.3f / %.3f / %.3f, reference %.3f / %.3f / %.3f' % (o['p10'], o['p50'], o['p90'], r['p10'], r['p50'], r['p90'])]
    for part, what in (('lit', 'lit third (lamps / sun)'), ('mid', 'middle third'), ('dark', 'shadowed third (ambient)')):
        a, b = o[part], r[part]
        need = tuple(b[c] / max(a[c], 1e-3) for c in range(3))
        out.append('  %-26s ours rgb %.3f %.3f %.3f  reference %.3f %.3f %.3f  -> needs x %.2f %.2f %.2f (blue/red ours %.2f, reference %.2f)'
                   % (what, *a, *b, *need, a[2] / max(a[0], 1e-3), b[2] / max(b[0], 1e-3)))
    k, gain, cg = fit(o, r) if o['p90'] > o['p10'] else (1.0, 1.0, [1, 1, 1])
    out.append('  contrast k %.2f (> 1: our shadows too light against our lights), gain %.2f' % (k, gain))
    both = bytearray()
    for y in range(h):
        both += fo[y * w * 3:(y + 1) * w * 3] + fr[y * w * 3:(y + 1) * w * 3]
    return '\n'.join(out), bytes(both), w, h



# ---- grading curve: per-channel histogram match over the pairs (the PC's colour grade differs by tone: red crushed in the
# shadows, blue lifted - no light colour gives that; owner pair 5391 / 2835: lit x 0.68 1.44 1.74, shadows x 0.00 0.48 0.91) ----
def image_crop(path, w=320, h=180):
    raw = ffmpeg_rgb24(path, '%s,scale=%d:%d' % (CROP, w, h), post=('-frames:v', '1'))
    return raw


def channel_curve(fo, fr, c, knots=17):
    """The curve mapping ours to the reference on channel c by quantiles: at each knot x (0..1) the reference value at the quantile
    our value x has."""
    a = sorted(fo[c::3])
    b = sorted(fr[c::3])
    na, nb = len(a), len(b)
    import bisect
    out = []
    for k in range(knots):
        x = k / (knots - 1) * 255
        q = bisect.bisect_left(a, x) / na
        out.append(b[min(nb - 1, int(q * nb))] / 255)
    for k in range(1, knots):  # monotonic
        out[k] = max(out[k], out[k - 1])
    return out


def main_curve():
    """room_match.py --curve OUT.txt OURS_SPEC=REF_SPEC ...  (a spec: video.mp4@frame or image.png): the per-channel grading curve,
    averaged over the pairs, 17 knots each; written as three lines of numbers for the app (gles_host kBrGrade)."""
    args = [x for x in sys.argv[1:] if not x.startswith('--')]
    out = args[0]
    curves = [[0.0] * 17 for _ in range(3)]
    n = 0
    for spec in args[1:]:
        o, r = spec.split('=')
        def grab(sp):
            if '@' in sp:
                path, f = sp.rsplit('@', 1)
                return frame_at(path, int(f))[0]
            return image_crop(sp)
        fo, fr = grab(o), grab(r)
        for c in range(3):
            cv = channel_curve(fo, fr, c)
            for k in range(17):
                curves[c][k] += cv[k]
        n += 1
        print('pair %s: r %s' % (spec.split('/')[-1][:60], ' '.join('%.2f' % v for v in channel_curve(fo, fr, 0)[::4])))
    curves = [[v / n for v in cv] for cv in curves]
    with open(out, 'w') as f:
        for c, name in enumerate('rgb'):
            f.write('%s %s\n' % (name, ' '.join('%.4f' % v for v in curves[c])))
    print(open(out).read())


# ---- race mode: lap anchors (ours_time:reference_time, start .. finish), a banded alignment inside each lap ----
def parts3(f):
    px = [(f[i], f[i + 1], f[i + 2]) for i in range(0, len(f), 3)]
    L = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in px]
    idx = sorted(range(len(px)), key=lambda k: L[k])
    n = len(idx)
    mean = lambda sel: tuple(sum(px[k][c] for k in sel) / len(sel) / 255 for c in range(3))
    return {'dark': mean(idx[:n // 3]), 'mid': mean(idx[n // 3:2 * n // 3]), 'lit': mean(idx[2 * n // 3:]),
            'p10': L[idx[n // 10]] / 255, 'p50': L[idx[n // 2]] / 255, 'p90': L[idx[n * 9 // 10]] / 255}


def main_race():
    """room_match.py --race OURS.mp4 REFERENCE.mp4 OUT_DIR --anchors=o0:r0,o1:r1,...  (seconds: race start, lap starts, finish)"""
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    ours_p, ref_p, out = a[0], a[1], a[2]
    anchors = [tuple(float(v) for v in pr.split(':')) for x in sys.argv if x.startswith('--anchors=') for pr in x.split('=')[1].split(',')]
    fps = 2.0
    os.makedirs(out, exist_ok=True)
    O, R = frames(ours_p, fps), frames(ref_p, fps)
    pairs = []
    for (o0, r0), (o1, r1) in zip(anchors, anchors[1:]):
        io = list(range(int(o0 * fps), min(len(O), int(o1 * fps))))
        ir = list(range(int(r0 * fps), min(len(R), int(r1 * fps))))
        io = [k for k in io if stats(O[k])['mean'] > 0.03]
        ir = [k for k in ir if stats(R[k])['mean'] > 0.03]
        if len(io) < 3 or len(ir) < 3:
            continue
        DO = [descriptor(O[k]) for k in io]
        DR = [descriptor(R[k]) for k in ir]
        path, cost = dtw(DO, DR, band=0.25)
        best = {}
        for i, j in path:  # one reference frame per frame of ours: the most similar on the path
            q = 1.0 - cost[i][j]
            if i not in best or q > best[i][1]:
                best[i] = (j, q)
        for i, (j, q) in sorted(best.items()):
            pairs.append((io[i], ir[j], q))
    # segments of ~6 s of ours
    seg, segs = [], []
    for pr in pairs:
        if seg and pr[0] - seg[0][0] >= 6 * fps:
            segs.append(seg)
            seg = []
        seg.append(pr)
    if seg:
        segs.append(seg)
    lines = ['race match %s vs %s; anchors %s' % (os.path.basename(ours_p), os.path.basename(ref_p), anchors),
             'per segment (6 s of ours): times ours / reference, match quality, luminance p10 / p50 / p90 ours -> reference,',
             'the correction each part needs (reference / ours per channel): lit third, middle third, shadowed third', '']
    sheet = []
    for n, sg in enumerate(segs):
        po = [parts3(O[i]) for i, j, q in sg]
        pr_ = [parts3(R[j]) for i, j, q in sg]
        av = lambda L, k: tuple(sum(x[k][c] for x in L) / len(L) for c in range(3)) if isinstance(L[0][k], tuple) else sum(x[k] for x in L) / len(L)
        o = {k: av(po, k) for k in ('dark', 'mid', 'lit', 'p10', 'p50', 'p90')}
        r = {k: av(pr_, k) for k in ('dark', 'mid', 'lit', 'p10', 'p50', 'p90')}
        need = lambda part: tuple(r[part][c] / max(o[part][c], 1e-3) for c in range(3))
        q = sum(x[2] for x in sg) / len(sg)
        mi = sg[len(sg) // 2]
        sheet.append((n, mi[0], mi[1]))
        lines.append('%2d  ours %5.1fs ref %5.1fs  match %.2f  lum %.2f/%.2f/%.2f -> %.2f/%.2f/%.2f  lit x %.2f %.2f %.2f  mid x %.2f %.2f %.2f  shadow x %.2f %.2f %.2f'
                     % (n, sg[0][0] / fps, sg[0][1] / fps, q, o['p10'], o['p50'], o['p90'], r['p10'], r['p50'], r['p90'],
                        *need('lit'), *need('mid'), *need('dark')))
    # every matched pair: ours / reference time, match quality, luminance p25 / p50 / p75 each (race_pairs.tsv; tools/room_gain.py)
    with open(os.path.join(out, 'race_pairs.tsv'), 'w') as f:
        f.write('ours_t\tref_t\tq\to25\to50\to75\tr25\tr50\tr75\n')
        for i, j, q in pairs:
            lo, lr = sorted(lum_list(O[i])), sorted(lum_list(R[j]))
            qs = lambda L: [L[int(len(L) * k)] / 255 for k in (0.25, 0.5, 0.75)]
            f.write('%.2f\t%.2f\t%.3f\t%s\t%s\n' % (i / fps, j / fps, q, '\t'.join('%.4f' % v for v in qs(lo)), '\t'.join('%.4f' % v for v in qs(lr))))
    # the whole race's grading curve: every matched pair pooled (ours' pixels against the reference's), one quantile map per
    # channel - written like --curve (three lines of 17 knots) for gles_host kBrGrade
    po = b''.join(O[i] for i, j, q in pairs)
    pr = b''.join(R[j] for i, j, q in pairs)
    curve = [channel_curve(po, pr, c) for c in range(3)]
    with open(os.path.join(out, 'race_curve.txt'), 'w') as f:
        for c, name in enumerate('rgb'):
            f.write('%s %s\n' % (name, ' '.join('%.4f' % v for v in curve[c])))
    lines += ['', 'whole-race curve (%d pairs; input 0, 1/16 .. 1):' % len(pairs)] + open(os.path.join(out, 'race_curve.txt')).read().splitlines()
    open(os.path.join(out, 'race_match.txt'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    # the matched pairs (ours | reference), one per segment, to check the matching by eye
    rows = []
    for n, i, j in sheet:
        both = bytearray()
        for y in range(H):
            both += O[i][y * W * 3:(y + 1) * W * 3] + R[j][y * W * 3:(y + 1) * W * 3]
        rows.append(bytes(both))
    img = b''.join(rows)
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (2 * W, H * len(rows)), '-i', '-',
                    '-vf', 'scale=%d:-2' % (4 * W), os.path.join(out, 'race_pairs.png')], input=img, check=True)


if __name__ == '__main__':
    if '--race' in sys.argv:
        main_race()
    elif '--curve' in sys.argv:
        main_curve()
    elif any(x.startswith('--pair=') for x in sys.argv):
        main_pairs()
    else:
        main()
