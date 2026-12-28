"""The generated racer lighting (tools/saartplus_build.py sh_lighting_resource) read the way the engine reads it
(SlRuntimeShData::SetData / GetSampleIndex / GetUnQuantizedSample): the header parses, the sizes add up, every cell of
the key space a track position can produce resolves to the default sample, and that sample dequantizes to Seaside
Hill's average without its horizontal x / z terms, within quantization error. Also: Seaside Hill's own lighting.dat parsed the same way finds each of its
keys at its own index (the reading of the hash is right).
usage: python tools/tests/sh_check.py"""
import os, random, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import saartplus_build as sb, vita_convert as vc, layout_learn


def parse(p):
    D = 16
    ver, n = struct.unpack_from('<2I', p, D)
    sp, sn, clamp, cell = struct.unpack_from('<4f', p, D + 8)
    one, groups = struct.unpack_from('<2I', p, D + 0x18)
    A, B = D + 0x30, D + 0x30 + 4 * n
    C = B + 4 * n
    a = lambda i: struct.unpack_from('<I', p, A + 4 * i)[0]
    b = lambda i: struct.unpack_from('<I', p, B + 4 * i)[0]
    def index(key):
        h = (key ^ a(key % n)) % n
        return h if b(h) == key else n
    def sample(i):
        return [v * (sp if v >= 0 else sn) for v in struct.unpack_from('<12b', p, C + 12 * i)]
    return dict(ver=ver, n=n, cell=cell, groups=groups, end=C + 12 * (n + 1), index=index, sample=sample, b=b)


fails = []
ref = next(x for x in vc.read_scene(layout_learn.obb().read(sb.SH_TEMPLATE), b'') if x.type == sb.SH_DATA_TYPE)
R = parse(ref.payload)
for i in random.Random(1).sample(range(R['n']), 2000):
    if R['index'](R['b'](i)) != i:
        fails.append('Seaside Hill key %d not found at its index' % i)
        break
mean = [sum(R['sample'](i)[k] for i in range(R['n'])) / R['n'] for k in range(12)]
for c in range(3):  # horizontal (sun direction) terms dropped by the generator
    mean[4 * c] = mean[4 * c + 2] = 0.0
r = sb.sh_lighting_resource()
G = parse(r.payload)
if G['ver'] != 1 or G['groups'] != 3 or r.payload[G['end']:] != b'lighting.dat\0':
    fails.append('header/sizes: version %d groups %d tail %r' % (G['ver'], G['groups'], r.payload[G['end']:]))
if struct.unpack_from('<I', r.payload, 8)[0] != G['end'] or r.fixups != [(8, 0)]:
    fails.append('name pointer')
rng = random.Random(2)
for _ in range(20000):
    x, y, z = rng.randrange(2048), rng.randrange(1024), rng.randrange(2048)
    if (x, y, z) == (2047, 1023, 2047):
        continue
    if G['index'](x | y << 11 | z << 21) != G['n']:
        fails.append('cell %s does not use the default sample' % ((x, y, z),))
        break
d = G['sample'](G['n'])
err = max(abs(u - v) for u, v in zip(d, mean))
if err > 0.02:
    fails.append('default sample %s vs Seaside Hill mean %s' % ([round(v, 3) for v in d], [round(v, 3) for v in mean]))
print('default sample', [round(v, 3) for v in d], 'max error %.4f' % err)
for f in fails:
    print('  ' + f)
print('SH DATA OK' if not fails else 'SH DATA FAILED')
