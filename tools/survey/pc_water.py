"""PC water survey: water resources per PC track, and the D3D9 shaders that use water constants (output in out/)."""
import collections, os, re, struct, sys
sys.path[:0] = ['tools']
import vita_pack, vita_convert as vc
PC = os.path.expanduser('~/SAART/PC/Sonic & All-Stars Racing Transformed/Data')
WS5 = 0x0b5f60fb
tracks = sys.argv[1:] or ['seasidehill2']
for t in tracks:
    res = vc.read_scene(vita_pack.read_file(PC, 'levels/%s/%s.cpu.spc' % (t, t)),
                        vita_pack.read_file(PC, 'levels/%s/%s.gpu.spc' % (t, t)))
    types = collections.Counter(r.type for r in res)
    print(t, len(res), 'resources')
    for r in res:
        if r.type == WS5:
            names = re.findall(rb'[A-Za-z_][\w./\\:-]{3,}', bytes(r.payload))
            print(' WS5 %08x len %d' % (r.name_hash, len(r.payload)), [n.decode() for n in names][:14])
            print('   floats b0..130', ['%.4g' % f for f in struct.unpack_from('<32f', r.payload, 0xb0)])
    print(' types', [('%08x' % k, v, getattr(next(r for r in res if r.type == k), 'version')) for k, v in types.most_common(60)])
