"""Analyse a 16-bit PCM WAV recorded by saart_run --audio-dump (pure Python, no numpy).

Prints per-second level (RMS / peak in dBFS), clipped samples, the share of silent seconds and an
octave-band spectrum averaged over windows spread through the selected span; optionally draws the
level envelope as a PNG.

usage: python tools/audio_analyze.py file.wav [--from S] [--to S] [--png out.png] [--quiet]
"""
import argparse
import cmath
import math
import struct
import sys
import wave


def fft(x):
    n = len(x)
    if n == 1:
        return x
    even, odd = fft(x[0::2]), fft(x[1::2])
    t = [cmath.exp(-2j * math.pi * k / n) * odd[k] for k in range(n // 2)]
    return [even[k] + t[k] for k in range(n // 2)] + [even[k] - t[k] for k in range(n // 2)]


def db(v):
    return 20 * math.log10(v) if v > 0 else -120.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wav")
    ap.add_argument("--from", dest="t0", type=float, default=0)
    ap.add_argument("--to", dest="t1", type=float, default=1e9)
    ap.add_argument("--png")
    ap.add_argument("--quiet", action="store_true", help="no per-second table")
    a = ap.parse_args()
    w = wave.open(a.wav, "rb")
    rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
    if width != 2:
        sys.exit("16-bit PCM only")
    total = w.getnframes()
    f0 = int(a.t0 * rate)
    f1 = min(total, int(a.t1 * rate))
    w.setpos(f0)
    raw = w.readframes(f1 - f0)
    s = struct.unpack("<%dh" % (len(raw) // 2), raw)
    mono = [sum(s[i:i + ch]) / ch for i in range(0, len(s), ch)]
    print(f"{a.wav}: {rate} Hz, {ch} ch, {total / rate:.1f} s total; analysing {f0 / rate:.1f}-{f1 / rate:.1f} s")
    clipped = sum(1 for v in s if v in (32767, -32768))
    rows, silent = [], 0
    for sec in range(0, len(mono) // rate):
        seg = mono[sec * rate:(sec + 1) * rate]
        rms = math.sqrt(sum(v * v for v in seg) / len(seg)) / 32768
        peak = max(abs(v) for v in seg) / 32768
        rows.append((f0 / rate + sec, db(rms), db(peak)))
        silent += rms < 10 ** (-60 / 20)
    if not a.quiet:
        for t, r, p in rows:
            print(f"  {t:6.0f} s  rms {r:6.1f} dBFS  peak {p:6.1f} dBFS  {'#' * max(0, int((r + 60) / 2))}")
    if rows:
        print(f"seconds: {len(rows)}, silent (< -60 dBFS): {silent}, clipped samples: {clipped}, "
              f"mean rms {sum(r for _, r, _ in rows) / len(rows):.1f} dBFS")
    # octave-band spectrum averaged over up to 12 windows of 4096 samples
    n, bands = 4096, [(31, 63), (63, 125), (125, 250), (250, 500), (500, 1000), (1000, 2000), (2000, 4000),
                      (4000, 8000), (8000, 16000), (16000, 24000)]
    starts = [int(i * (len(mono) - n) / 11) for i in range(12)] if len(mono) > n else []
    energy = [0.0] * len(bands)
    for st in starts:
        win = [mono[st + i] / 32768 * (0.5 - 0.5 * math.cos(2 * math.pi * i / n)) for i in range(n)]
        spec = fft([complex(v) for v in win])
        for k in range(1, n // 2):
            f = k * rate / n
            for b, (lo, hi) in enumerate(bands):
                if lo <= f < hi:
                    energy[b] += abs(spec[k]) ** 2
    if starts:
        tot = sum(energy) or 1
        print("octave bands (share of energy):")
        for (lo, hi), e in zip(bands, energy):
            share = e / tot
            print(f"  {lo:5d}-{hi:5d} Hz  {100 * share:5.1f}%  {'#' * int(share * 60)}")
    if a.png and rows:
        from PIL import Image, ImageDraw
        W, H = max(200, len(rows) * 8), 200
        img = Image.new("RGB", (W, H), (255, 255, 255))
        d = ImageDraw.Draw(img)
        for i, (_, r, p) in enumerate(rows):
            x = i * W // len(rows)
            for val, col in ((p, (190, 200, 230)), (r, (40, 70, 160))):
                y = int((1 - (max(val, -60) + 60) / 60) * (H - 1))
                d.rectangle([x, y, x + max(1, W // len(rows) - 2), H - 1], fill=col)
        img.save(a.png)
        print("envelope:", a.png)


if __name__ == "__main__":
    main()
