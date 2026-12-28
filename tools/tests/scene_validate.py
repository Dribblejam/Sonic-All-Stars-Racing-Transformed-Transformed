"""Static checks of a converted Android scene (.etc.cpu.sao + .etc.gpu.sao):
- every fixup inside its payload; payload pointers inside the payload; GPU pointers inside the chunk's GPU data;
- every resource reference (fixup kind 2/3) resolves to a resource registered EARLIER in the same scene (the loader
  resolves references while registering), or is listed as external with its type (must come from another scene
  that is loaded first: compare with what the Android scenes reference externally).
usage: python tools/tests/scene_validate.py <cpu.sao> <gpu.sao>   or   --zip out/SAARTplus.zip"""
import collections, os, struct, sys, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import vita_convert as vc

def validate(cpu, gpu, label):
    res = vc.read_scene(cpu, gpu)
    seen, problems, external = set(), collections.Counter(), collections.Counter()
    for r in res:
        n = len(r.payload)
        for o, i in r.fixups:
            if o + 4 > n:
                problems['fixup outside payload'] += 1
                continue
            v = struct.unpack_from('<I', r.payload, o)[0]
            k = i & 3
            if k == 0 and not i >> 4 and v >= n:
                problems['payload pointer out of range (%08x)' % r.type] += 1
            elif k == 0 and i >> 4 and v > len(r.gpu):
                problems['gpu pointer out of range (%08x)' % r.type] += 1
            elif k >= 2 and (i >> 4, v) not in seen:
                external['%08x' % (i >> 4)] += 1
        seen.add((r.type, r.name_hash))
        if r.version != 39:
            problems['version %d' % r.version] += 1
    print('%-40s resources %5d  problems %s  external refs by type %s' % (label, len(res), dict(problems) or 'none', dict(external)))

if sys.argv[1] == '--zip':
    z = zipfile.ZipFile(sys.argv[2])
    for n in z.namelist():
        if n.endswith('.cpu.sao'):
            validate(z.read(n), z.read(n.replace('.cpu.sao', '.gpu.sao')), n.split('/')[-1])
else:
    validate(open(sys.argv[1], 'rb').read(), open(sys.argv[2], 'rb').read(), sys.argv[1])
