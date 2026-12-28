"""Binary FBX -> the same (parent, inverse binds, meshes) as rig.py's DAE reader, in the file's world space."""
import struct,zlib,re,numpy as np
def parse(b):
    v=struct.unpack_from('<I',b,23)[0]; big=v>=7500; hs=25 if big else 13
    def node(o):
        e,n,l=struct.unpack_from('<QQQ' if big else '<III',b,o); k=b[o+hs-1]
        if e==0: return None,o+hs
        name=b[o+hs:o+hs+k].decode(); p=o+hs+k; P=[]
        for _ in range(n):
            t=chr(b[p]); p+=1
            if t in 'YCIFDL': f={'Y':'<h','C':'<b','I':'<i','F':'<f','D':'<d','L':'<q'}[t]; P.append(struct.unpack_from(f,b,p)[0]); p+=struct.calcsize(f)
            elif t in 'SR': z=struct.unpack_from('<I',b,p)[0]; P.append(b[p+4:p+4+z]); p+=4+z
            else:
                c,en,z=struct.unpack_from('<III',b,p); d=b[p+12:p+12+z]; p+=12+z; d=zlib.decompress(d) if en else d; P.append(np.frombuffer(d,{'f':'<f4','d':'<f8','l':'<i8','i':'<i4','b':'i1'}[t],c))
        K=[]
        while p<e:
            q,p=node(p)
            if q: K.append(q)
        return (name,P,K),e
    o=27; R=[]
    while o<len(b)-200:
        q,o2=node(o)
        if q is None: break
        R.append(q); o=o2
    return R
def kid(n,k): return next((c for c in n[2] if c[0]==k),None)
def read(f):
    R=parse(open(f,'rb').read()); ob=next(r for r in R if r[0]=='Objects'); cn=[c[1] for c in next(r for r in R if r[0]=='Connections')[2]]; X={n[1][0]:n for n in ob[2]}
    nm=lambda n:n[1][1].split(b'\0')[0].decode(); up={}; dn={}
    for c in cn:
        if c[0]==b'OO': up.setdefault(c[1],[]).append(c[2]); dn.setdefault(c[2],[]).append(c[1])
    par={}; inv={}; me=[]
    for i,n in X.items():
        if n[0]=='Model' and n[1][2]==b'LimbNode': u=[X[q] for q in up.get(i,[]) if q in X and X[q][0]=='Model']; par[nm(n)]=nm(u[0]) if u and u[0][1][2]==b'LimbNode' else None
    for i,g in X.items():
        if g[0]!='Geometry' or g[1][2]!=b'Mesh': continue
        V=kid(g,'Vertices')[1][0].reshape(-1,3); ix=kid(g,'PolygonVertexIndex')[1][0].copy(); mod=next(X[q] for q in up[i] if q in X and X[q][0]=='Model'); infl=[[] for _ in V]; G=None
        for d in dn.get(i,[]):
            if X[d][0]!='Deformer' or X[d][1][2]!=b'Skin': continue
            for c in dn.get(d,[]):
                cl=X[c]; b=next((X[q] for q in dn.get(c,[]) if q in X and X[q][0]=='Model'),None)
                if b is None or not kid(cl,'TransformLink'): continue
                TL=kid(cl,'TransformLink')[1][0].reshape(4,4).T; TR=kid(cl,'Transform')[1][0].reshape(4,4).T; inv[nm(b)]=np.linalg.inv(TL); G=TL@TR
                if kid(cl,'Indexes'):
                    for v,w in zip(kid(cl,'Indexes')[1][0],kid(cl,'Weights')[1][0]): infl[v].append((nm(b),float(w)))
        G=np.eye(4) if G is None else G; pos=(np.c_[V,np.ones(len(V))]@G.T)[:,:3]
        def layer(n,data,index,w):
            e=kid(g,n); a=kid(e,data)[1][0].reshape(-1,w); m=kid(e,'MappingInformationType')[1][0]; r=kid(e,'ReferenceInformationType')[1][0]; vi=np.where(ix<0,-ix-1,ix)
            k=np.arange(len(ix)) if m==b'ByPolygonVertex' else vi; assert m in(b'ByPolygonVertex',b'ByVertice',b'ByVertex'),m
            return a[kid(e,index)[1][0][k]] if r==b'IndexToDirect' else a[k]
        N=layer('LayerElementNormal','Normals','NormalsIndex',3)@np.linalg.inv(G[:3,:3]); N=N/np.maximum(np.linalg.norm(N,axis=1,keepdims=True),1e-9); U=layer('LayerElementUV','UV','UVIndex',2)
        ends=np.where(ix<0)[0]; vi=np.where(ix<0,-ix-1,ix); s=0; tri=[]; pi=[]
        for q,e in enumerate(ends):
            for k in range(s+1,e): tri.append((s,k,k+1)); pi.append(q)
            s=e+1
        tri=np.array(tri); pi=np.array(pi); ma=[nm(X[q]) for q in dn.get(mod[1][0],[]) if q in X and X[q][0]=='Material']; lm=kid(g,'LayerElementMaterial'); mk=kid(lm,'Materials')[1][0] if lm else np.zeros(1,int); mk=mk[pi] if len(mk)>1 else np.full(len(pi),mk[0])
        for k in np.unique(mk):
            t=tri[mk==k].ravel(); me.append(dict(name=nm(mod),mat=ma[k] if k<len(ma) else '?',pos=pos,infl=infl,vi=vi[t],n=N[t],uv=U[t]))
    return par,inv,me
