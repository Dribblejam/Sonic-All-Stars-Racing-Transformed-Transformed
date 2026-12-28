# P1 survey script (analysis/p1_survey.md); run from the repo root with .venv/bin/python.
import sys,os,re,zipfile,json,collections
sys.path.insert(0,'tools')
import vita_pack
obb=zipfile.ZipFile('original/obb/'+[f for f in os.listdir('original/obb') if f.endswith('.obb')][0])
pat=re.compile(rb'([a-z0-9_]+)\.shader\0')
A=set(); Aprog=set()
for n in obb.namelist():
    if n.endswith('.cpu.sao'):
        for m in pat.findall(obb.read(n)):
            s=m.decode(); (Aprog if s.startswith('vp_') else A).add(s)
_paths=[e[0] for e in vita_pack.entries(vita_pack.load_toc('vita_data/GameAssets.toc',*vita_pack.key_and_magic())) if not e[1]]
new=[p for p in _paths
     if p.endswith('.mux.svt') and any(k in p for k in ['racers/aiai/','racers/alexkidd/','racers/beat/','racers/danicapatrick/','racers/gilius/','racers/meemee/','racers/nights/','racers/pudding/','racers/reala/','racers/vyse/',
       'finallevels/billyhatcher/','finallevels/burningrangers/','finallevels/classic_b/','finallevels/houseofthedead/','finallevels/monkeyball/','finallevels/nights/','finallevels/skiesofarcadia/','finallevels/arena_'])
     and p.count('/')==2]
V=collections.defaultdict(set); Vprog=collections.defaultdict(set)
for p in new:
    cpu=vita_pack.mux_streams(vita_pack.read_file('vita_data',p))[0]
    for m in pat.findall(cpu):
        s=m.decode(); (Vprog if s.startswith('vp_') else V)[s].add(p.split('/')[1])
def norm(s):  # permutation tokens, order-independent, hash dropped
    t=s.split('_'); return frozenset(t[:-1])
An={norm(s) for s in Aprog}
print('new content files', len(new))
print('material shader types: vita new', len(V), 'android all', len(A), 'missing on android:', sorted(set(V)-A))
miss=[s for s in Vprog if norm(s) not in An]
print('vertex-program permutations: vita new', len(Vprog), 'android all', len(Aprog), 'vita perms with no android match (by token set):', len(miss))
for s in sorted(miss)[:30]: print('   ', s, sorted(Vprog[s])[:3])

