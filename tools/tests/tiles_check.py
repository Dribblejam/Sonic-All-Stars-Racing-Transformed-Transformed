"""Character-select tile files in out/SAARTplus.zip (tools/ui_tiles.py) against the OBB originals, per language:
- sections other than CPU/GPU unchanged; chunks after PTEX (SCNE) byte-identical; PTEX image records sorted by hash,
  the originals unchanged, one new record per new racer;
- every original tile's pixels decode identically (the new cell's blocks touch no other tile);
- the new tile decodes close to the composed picture (ETC1: RMS < 12 per channel), its mask likewise;
- each new racer's Economy.dat ItemImageHash names its new image.
usage: python tools/tests/tiles_check.py"""
import math, os, struct, sys, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import ui_tiles, layout_learn, ssrt, etc1
from sumo_hash import sumo_hash

z = layout_learn.obb()
add = zipfile.ZipFile(os.path.join(os.path.dirname(__file__), '..', '..', 'out', 'SAARTplus.zip'))
names = [n for n in add.namelist() if os.path.basename(n).startswith(ui_tiles.SHOP + '_')]
racers = [r for r in ui_tiles.TILE_CROPS if sumo_hash(ui_tiles.TILE_HASH_FMT % r) and any(
    n.endswith('Economy.dat') for n in add.namelist())]
eco = ssrt.parse(add.read(next(n for n in add.namelist() if n.endswith('Economy.dat'))))[1][0]
fails = []
en = ui_tiles.stz_sections(z.read(next(n for n in names if n.endswith('_EN.stz'))))
tex0, _, imgs0 = ui_tiles.ptex_images(en[3])
bg = ui_tiles.tile_background(en, imgs0, tex0)
want = {}
for r in racers:
    row = next((x for x in eco.rows if x.name == r.encode()), None)
    if row is None:
        continue
    h = sumo_hash(ui_tiles.TILE_HASH_FMT % r)
    if row.get(ui_tiles.ITEM_IMAGE_HASH) != h:
        fails.append('%s: economy ItemImageHash %s, tile %08x' % (r, row.get(ui_tiles.ITEM_IMAGE_HASH), h))
    want[h] = ui_tiles.compose_tile(z, r, ui_tiles.TILE_CROPS[r], bg)


def cell_pixels(sections, tex, uv, ti):
    out = []
    for t in (ti, ti + 1):
        rgb, w, _ = ui_tiles.texture_rgb(sections[5], tex[t])
        x0, y0 = int(round(uv[0] * w)), int(round(uv[1] * w))
        out.append(b''.join(rgb[3 * ((y0 + y) * w + x0):3 * ((y0 + y) * w + x0 + ui_tiles.CELL)] for y in range(ui_tiles.CELL)))
    return out


for n in names:
    a, b = ui_tiles.stz_sections(z.read(n)), ui_tiles.stz_sections(add.read(n))
    if [a[k] for k in (0, 1, 2, 4)] != [b[k] for k in (0, 1, 2, 4)]:
        fails.append('%s: other sections changed' % n)
    pa, pb = struct.unpack_from('<I', a[3], 4)[0], struct.unpack_from('<I', b[3], 4)[0]
    if a[3][pa:] != b[3][pb:]:
        fails.append('%s: chunks after PTEX changed' % n)
    ta, _, ia = ui_tiles.ptex_images(a[3])
    tb, _, ib = ui_tiles.ptex_images(b[3])
    if [i[0] for i in ib] != sorted(i[0] for i in ib):
        fails.append('%s: image records not sorted' % n)
    old = {i[0]: i for i in ia}
    new = [i for i in ib if i[0] not in old]
    if sorted(i[0] for i in new) != sorted(want):
        fails.append('%s: new images %s' % (n, [hex(i[0]) for i in new]))
    for h, uv, ti in ia:
        if (h, uv, ti) not in ib:
            fails.append('%s: record %08x changed' % (n, h))
        elif cell_pixels(a, ta, uv, ti) != cell_pixels(b, tb, uv, ti):
            fails.append('%s: tile %08x pixels changed' % (n, h))
    for h, uv, ti in new:
        rgb, msk = cell_pixels(b, tb, uv, ti)
        wr, wa = want[h]
        e1 = math.sqrt(sum((x - y) ** 2 for x, y in zip(rgb, wr)) / len(wr))
        e2 = math.sqrt(sum((x - y) ** 2 for x, y in zip(msk[1::3], wa)) / len(wa))
        if e1 > 12 or e2 > 12:
            fails.append('%s: new tile %08x RMS colour %.1f mask %.1f' % (n, h, e1, e2))
print('%d language files, new tiles %s' % (len(names), sorted('%08x' % h for h in want)))
for f in fails[:10]:
    print('  ' + f)
print('TILES OK' if not fails and names else 'TILES FAILED')
