"""Vita normal maps (DXT5, x in alpha, y in green) become RGB normals (tools/vita_convert.py convert_texture): for every
"_norm" texture of the given scenes, level 0 of the output is BGRA8 with R = Vita alpha, G = Vita green, B = the
reconstructed z, and the flat Vita normal maps to Android's flat normal (BGRA fe 7f 7f ff within 1).
usage: python tools/tests/normal_map_check.py [vita scene path ...]"""
import collections, math, os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack

PATHS = sys.argv[1:] or ['finallevels/monkeyball/monkeyball.mux.svt', 'racers/aiai/aiai.mux.svt']
tally, fails = collections.Counter(), []
for path in PATHS:
    vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', path))
    for r in vc.read_scene(vs[0], vs[1]):
        if r.type != vc.TEXTURE_TYPE or b'_norm' not in r.payload[:0x200]:
            continue
        w = struct.unpack_from('<17I', r.payload, 0)
        if w[9] >> 24 != 0x87 or w[8]:
            tally['other format'] += 1
            continue
        c = vc.convert_texture(r)
        fmt = struct.unpack_from('<I', c.payload, 24)[0]
        W, H = w[3], w[4]
        src = vc.decode_dxt(vc.unswizzle_level(r.gpu[:vc.level_size(W, H, 16, True)], W, H, 16, True), W, H, 0x87)
        if not vc.dxt5_is_nm(vc.unswizzle_level(r.gpu[:vc.level_size(W, H, 16, True)], W, H, 16, True)):
            tally['DXT5 not in nm layout (kept)'] += 1
            continue
        tally['normal maps rebuilt'] += 1
        out = c.gpu[:4 * W * H]
        bad = 0
        for i in range(0, 4 * W * H, 4 * max(1, W * H // 4096)):
            x, y = src[i + 3], src[i + 1]
            nx, ny = x / 127.5 - 1, y / 127.5 - 1
            z = round((math.sqrt(max(0, 1 - nx * nx - ny * ny)) + 1) * 127.5)
            if fmt != 1 or out[i + 2] != x or out[i + 1] != y or abs(out[i] - z) > 1 or out[i + 3] != 255:
                bad += 1
        if bad:
            fails.append('%s %08x: %d texels wrong (format %d)' % (path, r.name_hash, bad, fmt))
flat = vc.nm_to_bgra(bytes([255, 127, 0, 127]))
if any(abs(a - b) > 1 for a, b in zip(flat, bytes.fromhex('fe7f7fff'))):
    fails.append('flat normal -> %s' % flat.hex())
print(dict(tally))
for f in fails[:10]:
    print('  ' + f)
print('NORMAL MAPS OK' if not fails else 'NORMAL MAPS FAILED')
