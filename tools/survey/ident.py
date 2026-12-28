# P1 survey script (analysis/p1_survey.md); run from the repo root with .venv/bin/python.
import sys,os,struct,collections,zipfile
sys.path.insert(0,'tools')
import vita_pack, scene_survey as ss
obb=zipfile.ZipFile('original/obb/'+[f for f in os.listdir('original/obb') if f.endswith('.obb')][0])
def chunks(cpu):
    d={}
    for o,t,v,size,gp,gs in vita_pack.scene_chunks(cpu):
        key=(t,struct.unpack_from('<I',cpu,o+32)[0] if size>36 else 0)
        d.setdefault(key,[]).append((o,size,gs))
    return d
for vp,ap in [(sys.argv[1],sys.argv[2])]:
    vc=vita_pack.mux_streams(vita_pack.read_file('vita_data',vp))[0]; ac=obb.read(ap)
    V,A=chunks(vc),chunks(ac)
    res=collections.defaultdict(collections.Counter)
    for k in set(V)|set(A):
        t=k[0]
        if k not in V: res[t]['android only']+=len(A[k]); continue
        if k not in A: res[t]['vita only']+=len(V[k]); continue
        for (vo,vs,vg),(ao,as_,ag) in zip(V[k],A[k]):
            vb,ab=vc[vo+8:vo+vs],ac[ao+8:ao+as_]
            if vb==ab: res[t]['identical']+=1
            elif vs==as_: res[t]['same size']+=1
            else: res[t]['different size']+=1
    inv=ss.inventory(vc); inva=ss.inventory(ac)
    for t,c in sorted(res.items(), key=lambda x:-sum(x[1].values())):
        print('%08x %-18s %s' % (t, ss.label(inv.get(t),inva.get(t)), dict(c)))
