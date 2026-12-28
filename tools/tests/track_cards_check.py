"""Track card pictures (tools/ui_tracks.py): for every language file of iOSMainFE / iOSTrackImages the rebuilt stz keeps
every old image record (same hash, UVs, texture) and every byte of the old textures and of the chunks after PTEX, and
holds each new picture as an image record whose region decodes (ETC1) to the composed picture within a small error,
with an opaque mask. Tracks.dat as the build writes it points each new track's three columns at those hashes.
usage: python tools/tests/track_cards_check.py"""
import os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import etc1, layout_learn, ssrt, ui_tiles, ui_tracks
import saartplus_build as sb
from sumo_hash import sumo_hash

z = layout_learn.obb()
files, rows = ui_tracks.build(z)
pics = {p[0]: p for p in ui_tracks.pictures(ui_tracks.TRACKS)}
fails, checked = [], 0
for name, new in sorted(files.items()):
    old_s, new_s = ui_tiles.stz_sections(z.read(name)), ui_tiles.stz_sections(new)
    otex, obase, oimgs = ui_tiles.ptex_images(old_s[3])
    ntex, nbase, nimgs = ui_tiles.ptex_images(new_s[3])
    if ntex[:len(otex)] != otex or new_s[5][:len(old_s[5])] != old_s[5]:
        fails.append('%s: old textures changed' % name)
    nmap = {h: (uv, ti) for h, uv, ti in nimgs}
    if any(nmap.get(h) != (uv, ti) for h, uv, ti in oimgs):
        fails.append('%s: old image records changed' % name)
    if [h for h, _, _ in nimgs] != sorted(h for h, _, _ in nimgs):
        fails.append('%s: image records not in hash order' % name)
    op, np_ = struct.unpack_from('<I', old_s[3], 4)[0], struct.unpack_from('<I', new_s[3], 4)[0]
    if old_s[3][op:] != new_s[3][np_:] or old_s[4] != new_s[4]:
        fails.append('%s: chunks after PTEX / RELO changed' % name)
    want = [h for h, p in pics.items() if p[1] in ui_tracks.FILES[os.path.basename(name).rsplit('_', 1)[0]]]
    decoded = {}
    for h in want:
        if h not in nmap:
            fails.append('%s: picture %d missing' % (name, h))
            continue
        uv, ti = nmap[h]
        t = ntex[ti]
        if ti not in decoded:
            decoded[ti] = ui_tiles.texture_rgb(new_s[5], t)[0], ui_tiles.texture_rgb(new_s[5], ntex[ti + 1])[0]
        rgb, msk = decoded[ti]
        W = t[1]
        x0, y0 = round(uv[0] * W), round(uv[1] * W)
        p = pics[h]
        w, hh = p[4], p[5]
        if (round(uv[4] * W) - x0, round(uv[5] * W) - y0) != (w, hh):
            fails.append('%s: picture %d region size' % (name, h))
            continue
        err, opaque = 0, True
        for y in range(hh):
            for x in range(w):
                o = 3 * ((y0 + y) * W + x0 + x)
                err += sum(abs(rgb[o + c] - p[3][3 * (y * w + x) + c]) for c in range(3))
                opaque &= msk[o + 1] > 250
        mean = err / (w * hh * 3)
        if mean > 8 or not opaque:
            fails.append('%s: picture %d mean error %.1f, opaque %s' % (name, h, mean, opaque))
        checked += 1

dat = sb.set_column(sb.TRACKS_DAT, ['nights'], 'AvailableInFrontEnd', 1, rows)
head, tables, pool = ssrt.parse(dat)
mainfe = files[next(n for n in files if n.endswith('iOSMainFE_EN.stz'))]
have = {h for h, _, _ in ui_tiles.ptex_images(ui_tiles.stz_sections(mainfe)[3])[2]}
for t in ui_tracks.TRACKS:
    row = next(r for r in tables[0].rows if r.name == t.encode())
    for col in ui_tracks.SIZES:
        if row.get(sumo_hash(col)) not in have:
            fails.append('Tracks.dat %s %s -> no picture' % (t, col))

print('language files:', len(files), ' pictures checked:', checked, ' tracks:', ui_tracks.TRACKS)
for f in fails:
    print('FAIL', f)
print('PASS' if not fails else '%d failures' % len(fails))
sys.exit(1 if fails else 0)
