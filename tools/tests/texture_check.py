"""tools/vita_convert.py convert_texture against the Android copies of the same textures (assets in both builds).
- RGBA8 on both sides at the same size: the payload, fixups and the first mip + its guard (unswizzle, R/B swap,
  guard) must equal the Android ones. Smaller mips are not compared: the mobile build regenerated them.
- Other formats: the payload fields other than format and GPU size, and the name, must match.
usage: python tools/tests/texture_check.py"""
import collections, os, struct, sys, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc, vita_pack
root = os.path.join(os.path.dirname(__file__), '..', '..')
z = zipfile.ZipFile(os.path.join(root, 'original/obb', [f for f in os.listdir(os.path.join(root, 'original/obb')) if f.endswith('.obb')][0]))
pairs = [('finallevels/seasidehill2/seasidehill2.mux.svt', 'data/hd/data/levels/seasidehill2/SeasideHill2'),
         ('finallevels/panzerdragoon/panzerdragoon.mux.svt', 'data/hd/data/levels/panzerdragoon/PanzerDragoon'),
         ('racers/sonic/sonic.mux.svt', 'data/hd/data/characters/Sonic/Sonic')]
tally = collections.Counter()
for vp, ab in pairs:
    vs = vita_pack.mux_streams(vita_pack.read_file(os.path.join(root, 'vita_data'), vp))
    V = {r.name_hash: r for r in vc.read_scene(vs[0], vs[1]) if r.type == vc.TEXTURE_TYPE}
    A = {r.name_hash: r for r in vc.read_scene(z.read(ab + '.etc.cpu.sao'), z.read(ab + '.etc.gpu.sao')) if r.type == vc.TEXTURE_TYPE}
    for h in set(V) & set(A):
        try:
            c = vc.convert_texture(V[h])
        except NotImplementedError as e:
            tally['unsupported: %s' % e] += 1
            continue
        a = A[h]
        cw, aw = struct.unpack_from('<16I', c.payload), struct.unpack_from('<16I', a.payload)
        same_fields = all(cw[i] == aw[i] for i in (0, 1, 2, 5, 9, 10, 11, 12, 13, 15)) and c.payload[0x40:] == a.payload[0x40:] \
            and c.fixups == a.fixups
        if aw[6] == 1 and cw[6] == 1 and cw[3:5] == aw[3:5] and cw[7] == aw[7]:
            n = aw[3] * aw[4] * 4
            n += len(vc.guard(n))
            ok = c.payload == a.payload and c.gpu[:n] == a.gpu[:n] and c.fixups == a.fixups and len(c.gpu) == len(a.gpu)
            tally['RGBA8 same size: %s' % ('IDENTICAL' if ok else 'DIFFERENT')] += 1
            if not ok and tally['shown'] < 3:
                tally['shown'] += 1
                d = next((i for i in range(min(len(c.gpu), len(a.gpu))) if c.gpu[i] != a.gpu[i]), None)
                print('  differs:', a.payload[0x40:].split(b'\0')[0][-40:], 'payload eq', c.payload == a.payload,
                      'gpu len', len(c.gpu), len(a.gpu), 'first gpu diff', d)
        else:
            tally['other formats/sizes: fields %s' % ('match' if same_fields else 'DIFFER')] += 1
print(dict(tally))
