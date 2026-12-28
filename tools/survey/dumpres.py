# Annotated dump of one resource in both builds (matched by name hash): words, pointer fields (-> payload offset,
# G-> GPU offset, R-> resource reference), and the GPU data head.
# usage: python tools/survey/dumpres.py <type hex> <name hash hex> <vita scene path> <android base path>
import os, struct, sys, zipfile
sys.path.insert(0, 'tools')
import vita_convert as vc, vita_pack
z = zipfile.ZipFile('original/obb/' + [f for f in os.listdir('original/obb') if f.endswith('.obb')][0])
T, H, vp, ab = int(sys.argv[1], 16), int(sys.argv[2], 16), sys.argv[3], sys.argv[4]
vs = vita_pack.mux_streams(vita_pack.read_file('vita_data', vp))
for label, res in [('VITA', vc.read_scene(vs[0], vs[1])), ('ANDROID', vc.read_scene(z.read(ab + '.etc.cpu.sao'), z.read(ab + '.etc.gpu.sao')))]:
    r = next(r for r in res if r.type == T and r.name_hash == H)
    fx = {o: i for o, i in r.fixups}
    print('==== %s payload %d, gpu %d, %d fixups' % (label, len(r.payload), len(r.gpu), len(r.fixups)))
    n = len(r.payload) // 4
    w = struct.unpack_from('<%dI' % n, r.payload)
    line = []
    for k in range(n):
        o = 4 * k
        if o in fx:
            i = fx[o]
            kind = i & 3
            s = ('G->%x' if i >> 4 else '->%x') % w[k] if kind == 0 else 'NULL' if kind == 1 else 'R%x:%08x' % (i >> 4, w[k])
        else:
            v = w[k]
            s = '%08x' % v
        line.append('%-14s' % s)
        if len(line) == 8:
            print('  +%04x %s' % (o - 28, ' '.join(line)))
            line = []
    if line:
        print('  +%04x %s' % (4 * (n - len(line)), ' '.join(line)))
    print('  gpu head:', r.gpu[:64].hex(' ', 4))
