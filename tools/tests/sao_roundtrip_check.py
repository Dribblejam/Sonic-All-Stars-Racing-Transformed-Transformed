"""tools/vita_convert.py reader + writer: an Android scene read and written back unchanged must be byte-identical.
usage: python tools/tests/sao_roundtrip_check.py"""
import os, sys, tempfile, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc
root = os.path.join(os.path.dirname(__file__), '..', '..')
z = zipfile.ZipFile(os.path.join(root, 'original/obb', [f for f in os.listdir(os.path.join(root, 'original/obb')) if f.endswith('.obb')][0]))
tmp = tempfile.mkdtemp()
for base in ['data/hd/data/characters/Sonic/Sonic', 'data/hd/data/levels/seasidehill2/SeasideHill2',
             'data/hd/data/fecharacters/Sonic_Fe/Sonic_Fe']:
    cpu, gpu = z.read(base + '.etc.cpu.sao'), z.read(base + '.etc.gpu.sao')
    res = vc.read_scene(cpu, gpu)
    vc.write_scene(res, os.path.join(tmp, 'c'), os.path.join(tmp, 'g'))
    c2, g2 = open(os.path.join(tmp, 'c'), 'rb').read(), open(os.path.join(tmp, 'g'), 'rb').read()
    first = next((i for i in range(min(len(cpu), len(c2))) if cpu[i] != c2[i]), None)
    print('%-50s resources %5d  cpu %s  gpu %s' % (base.split('/')[-1], len(res), 'identical' if c2 == cpu else 'DIFFERS at %s (%d vs %d)' % (first, len(c2), len(cpu)),
          'identical' if g2 == gpu else 'DIFFERS (%d vs %d)' % (len(g2), len(gpu))))
