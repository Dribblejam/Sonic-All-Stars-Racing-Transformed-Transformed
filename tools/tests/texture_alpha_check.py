"""Punch-through alpha of the Vita's DXT1 textures survives conversion (tools/vita_convert.py convert_texture): for
every DXT1 texture of the converted tracks, if any block is transparent the output is BGRA8 (engine format 1) and its
level 0 alpha equals the DXT1 decode of the Vita level 0 (texel for texel); otherwise it stays DXT1 (engine 4).
usage: python tools/tests/texture_alpha_check.py [track ...]"""
import collections, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack

TRACKS = sys.argv[1:] or ['monkeyball']
tally, fails = collections.Counter(), []
for t in TRACKS:
    vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', 'finallevels/%s/%s.mux.svt' % (t, t)))
    for r in vc.read_scene(vs[0], vs[1]):
        if r.type != vc.TEXTURE_TYPE:
            continue
        w = struct.unpack_from('<17I', r.payload, 0)
        if w[9] >> 24 != 0x85 or w[8]:
            continue
        c = vc.convert_texture(r)
        fmt = struct.unpack_from('<I', c.payload, 24)[0]
        wd, ht = w[3], w[4]
        n0 = vc.level_size(wd, ht, 8, True)
        lvl = vc.unswizzle_level(r.gpu[:n0], wd, ht, 8, True)
        want = vc.decode_dxt(lvl, wd, ht, 0x85)[3::4]
        transparent = any(a == 0 for a in want)
        if transparent:
            tally['DXT1 with alpha -> BGRA8'] += 1
            got = c.gpu[3:4 * wd * ht:4]
            if fmt != 1 or got != want:
                fails.append('%s %08x: format %d, alpha %s' % (t, r.name_hash, fmt, 'same' if got == want else 'differs'))
        else:
            tally['opaque DXT1 kept'] += 1
            if fmt != 4:
                fails.append('%s %08x: opaque DXT1 became format %d' % (t, r.name_hash, fmt))
print(dict(tally))
for f in fails[:10]:
    print('  ' + f)
print('TEXTURE ALPHA OK' if not fails else 'TEXTURE ALPHA FAILED')
