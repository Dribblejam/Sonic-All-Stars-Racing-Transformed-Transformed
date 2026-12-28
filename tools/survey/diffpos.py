# P1 survey script (analysis/p1_survey.md); run from the repo root with .venv/bin/python.
import sys,os,struct,collections,zipfile
sys.path.insert(0,'tools')
import vita_pack
obb=zipfile.ZipFile('original/obb/'+[f for f in os.listdir('original/obb') if f.endswith('.obb')][0])
vp,ap=sys.argv[1],sys.argv[2]; types=[int(x,16) for x in sys.argv[3:]]
vc=vita_pack.mux_streams(vita_pack.read_file('vita_data',vp))[0]; ac=obb.read(ap)
def chunks(cpu):
    d={}
    for o,t,v,size,gp,gs in vita_pack.scene_chunks(cpu):
        d.setdefault((t,struct.unpack_from('<I',cpu,o+32)[0]),[]).append((o,size))
    return d
V,A=chunks(vc),chunks(ac)
for T in types:
    pos=collections.Counter(); n=0; ex=None; ndiff=[]
    for k in V:
        if k[0]!=T or k not in A: continue
        for (vo,vs),(ao,as_) in zip(V[k],A[k]):
            if vs!=as_: continue
            n+=1
            d=[i for i in range(0,vs,4) if vc[vo+i:vo+i+4]!=ac[ao+i:ao+i+4]]
            ndiff.append(len(d)); pos.update(d)
            if ex is None and len(d)>1: ex=(vo,ao,vs,d[:12])
    print('%08x same-size chunks %d; differing words per chunk: min %s max %s; most common offsets %s' % (T,n,min(ndiff) if ndiff else '-',max(ndiff) if ndiff else '-',[(hex(p),c) for p,c in pos.most_common(8)]))
    if ex:
        vo,ao,vs,d=ex
        for i in d[:6]: print('    +%#x vita %08x android %08x' % (i, struct.unpack_from('<I',vc,vo+i)[0], struct.unpack_from('<I',ac,ao+i)[0]))
