#!/usr/bin/env python3
"""Whole-race picture statistics of a screen recording against a reference clip (owner, 2026-12-03: "compare the entire race to
the pc clip for lighting"). Two samples a second, the centre 80 % (HUD edges out), black fades skipped: mean / median / p10 / p90
luminance and blue / red, overall and per quarter.

usage: race_compare.py OURS.mp4 REFERENCE.mp4
"""
import statistics
import subprocess
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hdr_decode import ffmpeg_rgb24  # noqa: E402  (the owner's recordings are HDR PQ)


def series(path):
    w, h = 160, 100
    raw = ffmpeg_rgb24(path, 'fps=2,crop=iw*0.8:ih*0.8,scale=%d:%d' % (w, h))
    out = []
    for k in range(len(raw) // (w * h * 3)):
        f = raw[k * w * h * 3:(k + 1) * w * h * 3]
        L = sorted(0.2126 * f[i] + 0.7152 * f[i + 1] + 0.0722 * f[i + 2] for i in range(0, len(f), 3))
        n = len(L)
        br = sum(f[i + 2] for i in range(0, len(f), 3)) / max(1, sum(f[i] for i in range(0, len(f), 3)))
        out.append((sum(L) / n / 255, L[n // 2] / 255, L[n // 10] / 255, L[n * 9 // 10] / 255, br))
    return [x for x in out if x[0] > 0.03]


def main():
    for name, path in (('ours', sys.argv[1]), ('reference', sys.argv[2])):
        s = series(path)
        print('%-9s samples %3d  mean %.3f  median %.3f  p10 %.3f  p90 %.3f  blue/red %.2f' % (
            name, len(s), statistics.mean(x[0] for x in s), statistics.median(x[1] for x in s), statistics.median(x[2] for x in s),
            statistics.median(x[3] for x in s), statistics.median(x[4] for x in s)))
        q = len(s) // 4
        print('          quarters mean', ' '.join('%.3f' % statistics.mean(x[0] for x in s[i * q:(i + 1) * q]) for i in range(4)))


if __name__ == '__main__':
    main()
