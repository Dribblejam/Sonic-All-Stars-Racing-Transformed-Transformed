"""Water normal maps of the converted tracks (tools/saartplus_build.py swap_water_normals): in the built add-on every
texture named like a Vita water normal map in WATER_NORMAL_SWAPS carries the mobile replacement's data (same
dimensions, format and GPU bytes as the mobile texture) under its own name, and its hash is the Vita texture's.
usage: python tools/tests/water_normal_check.py [out/SAARTplus.zip]"""
import os, re, struct, sys, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import saartplus_build as sb, vita_convert as vc

z = zipfile.ZipFile(sys.argv[1] if len(sys.argv) > 1 else os.path.join(sb.ROOT, 'out', 'SAARTplus.zip'))
fails, seen = [], 0
for n in sorted(z.namelist()):
    if not re.match(r'data/hd/data/levels/[^/]+/[^/]+\.etc\.cpu\.sao$', n):
        continue
    res = vc.read_scene(z.read(n), z.read(n.replace('.cpu.', '.gpu.')))
    for r in res:
        if r.type != vc.TEXTURE_TYPE:
            continue
        for vita_name, (level, mob_name) in sb.WATER_NORMAL_SWAPS.items():
            if re.search(rb'/' + re.escape(vita_name) + rb'\.texture', r.payload):
                m = sb.mobile_texture(level, mob_name)
                seen += 1
                w, mw = struct.unpack_from('<9I', r.payload, 0), struct.unpack_from('<9I', m.payload, 0)
                ok = w[3:9] == mw[3:9] and r.gpu == m.gpu
                print('%-40s %s %dx%d fmt %d mips %d  %s' % (n.split('/')[-2], vita_name.decode(), w[3], w[4], w[6], w[7], 'mobile data' if ok else 'NOT SWAPPED'))
                if not ok:
                    fails.append(n)
if not seen and sb.WATER_NORMAL_SWAPS:
    fails.append('no water normal maps found')
# glint thresholds: every WaterShader5 node of a converted level has B / A = 1 - WATER_GLINT_GAP x (1 - Vita B / A)
import lightbake
for n in sorted(z.namelist()):
    m = re.match(r'data/hd/data/levels/([^/]+)/[^/]+\.etc\.cpu\.sao$', n)
    if not m:
        continue
    vt = {v: k for k, v in sb.TRACK_RENAMES.items()}.get(m.group(1), m.group(1))
    vt = next((k for k, v in sb.TRACK_REPLACES.items() if v[0] == m.group(1)), vt)
    try:
        vres = lightbake.scene(vt)
    except Exception:
        continue
    def ab(r):
        return struct.unpack_from('<2f', r.payload, 0xc0)
    def tuned(r):  # the nodes retune_water_glints changes (A > 0, 0 < B < A); others keep their values
        return r.type == sb.WATER_SHADER5 and len(r.payload) >= 0x130 and ab(r)[0] > 0 and 0 < ab(r)[1] < ab(r)[0]
    gap = sb.WATER_GLINT_GAP_TRACK.get(vt, sb.WATER_GLINT_GAP)
    want = sorted(1 - gap * (1 - ab(r)[1] / ab(r)[0]) for r in vres if tuned(r))
    got = sorted(ab(r)[1] / ab(r)[0] for r in vc.read_scene(z.read(n), b'') if tuned(r))
    if want or got:
        ok = len(want) == len(got) and all(abs(a - b) < 1e-4 for a, b in zip(want, got))
        print('%-16s glint thresholds %s  %s' % (m.group(1), ['%.4f' % x for x in got], 'ok' if ok else 'WANT %s' % ['%.4f' % x for x in want]))
        if not ok:
            fails.append(n)
# ripple scale: every converted WaterShader5 node's larger scale is at most WATER_SCALE_MAX
for n in sorted(z.namelist()):
    if re.match(r'data/hd/data/levels/[^/]+/[^/]+\.etc\.cpu\.sao$', n):
        for r in vc.read_scene(z.read(n), b''):
            if r.type == sb.WATER_SHADER5 and len(r.payload) >= 0x130:
                sx, sy = struct.unpack_from('<2f', r.payload, 0xb0)
                if max(abs(sx), abs(sy)) > sb.WATER_SCALE_MAX + 1e-3:
                    fails.append('%s: ripple scale %.1f x %.1f above the cap' % (n.split('/')[-2], sx, sy))
print('WATER OK' if not fails else 'FAILED: %s' % fails)
sys.exit(1 if fails else 0)
