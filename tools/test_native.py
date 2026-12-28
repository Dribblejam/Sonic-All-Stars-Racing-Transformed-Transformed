"""tools/native.py against the Python loops it replaces: random data in every shape, then real pages of the owner's OBB.
usage: .venv/bin/python tools/test_native.py"""
import math
import os
import random
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import etc1, layout_learn, lightbake, native, pngio, sh_grid, ui_tiles, ui_tracks  # noqa: E401,E402
import vita_convert as vc  # noqa: E402

R = random.Random(5)
rnd = lambda n: R.randbytes(n)
if not native._lib():
    raise SystemExit('native library not available')
n = 0


def same(a, b, what):
    global n
    n += 1
    if a is None or a != b:
        raise SystemExit('DIFFERENT: ' + what)


for _ in range(400):
    w, h = R.randint(1, 40), R.randint(1, 40)
    blocks = ((w + 3) // 4) * ((h + 3) // 4)
    d = rnd(blocks * 8)
    same(native.etc1(d, w, h), etc1.decode_py(d, w, h), 'etc1 %dx%d' % (w, h))
    for kind in (0x85, 0x87):
        d = rnd(blocks * (8 if kind == 0x85 else 16))
        same(native.dxt(d, w, h, kind == 0x87), vc.decode_dxt_py(d, w, h, kind), 'dxt %x %dx%d' % (kind, w, h))
    for ch in (1, 2, 3, 4):
        raw = b''.join(bytes([R.randint(0, 4)]) + rnd(w * ch) for _ in range(h))
        same(native.png_rgba(raw, w, h, ch), pngio.unfilter_py(raw, w, h, ch), 'png %d ch %dx%d' % (ch, w, h))
    a, b = R.randint(1, 60), R.randint(1, 60)
    s = rnd(3 * w * h)
    same(native.fit(s, w, h, a, b), ui_tracks.fit_py(s, w, h, a, b), 'fit %dx%d -> %dx%d' % (w, h, a, b))
for _ in range(150):
    m = R.randint(1, 400)
    buckets = {}
    for k in {R.getrandbits(32) for _ in range(m)}:
        buckets.setdefault(k % m, []).append(k)
    size = sum(map(len, buckets.values()))
    buckets = {}
    for k in {R.getrandbits(32) for _ in range(size)}:
        buckets.setdefault(k % size, []).append(k)
    order = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    if sum(map(len, buckets.values())) != size:
        continue
    res = []
    for f in (native.displace, sh_grid.Grid.displace_py):
        try:
            res.append(tuple(map(list, f(order, size))))
        except RuntimeError as e:
            res.append(str(e))
    same(res[0], res[1], 'displacement table of %d keys' % size)
for _ in range(200):
    count, stride, off = R.randint(1, 200), R.randint(12, 40), R.randint(0, 9)
    src = bytearray(rnd(off + count * stride + 12))
    for i in range(count):
        struct.pack_into('<3f', src, off + i * stride, *[R.uniform(-60, 60) for _ in range(3)])
    rows = [struct.unpack('<3f', struct.pack('<3f', *[R.uniform(-2, 2) * (30 if r == 3 else 1) for _ in range(3)])) for r in range(4)]
    boxes = [tuple([R.uniform(-90, 0) for _ in range(3)] + [R.uniform(0, 90) for _ in range(3)]) for _ in range(R.randint(1, 3))]
    want = set()
    for i in range(count):
        p = lightbake.transform(rows, struct.unpack_from('<3f', src, off + i * stride))
        if any(b[0] <= p[0] <= b[3] and b[1] <= p[1] <= b[4] and b[2] <= p[2] <= b[5] for b in boxes):
            want.add(tuple(math.floor(v / 4.0) for v in p))
    same(native.near_cells(src, off, count, stride, rows, boxes, 4.0), want, 'cells near geometry')
print('random:', n, 'cases equal')
for v in (native.etc1(b'', 4, 4), native.dxt(b'1234567', 4, 4, False), native.png_rgba(b'', 1, 1, 3), native.fit(b'', 1, 1, 2, 2)):
    assert v is None  # short input: left to the Python loop
z, pages, tn, tp = layout_learn.obb(), 0, 0.0, 0.0
names = [x for x in z.namelist() if x.endswith('_EN.stz')]
for name in R.sample(names, min(12, len(names))):
    s = ui_tiles.stz_sections(z.read(name))
    for t in ui_tiles.ptex_images(s[3])[0][:2]:
        if t[4] != 2:
            continue
        w, h = t[1], t[2]
        d = s[5][t[6 - 1]:t[5] + w * h // 2]
        t0 = time.time(); a = native.etc1(d, w, h); t1 = time.time(); b = etc1.decode_py(d, w, h); t2 = time.time()
        same(a, b, name)
        tn, tp, pages = tn + t1 - t0, tp + t2 - t1, pages + 1
print('real pages: %d equal, %.2f s -> %.3f s' % (pages, tp, tn))
