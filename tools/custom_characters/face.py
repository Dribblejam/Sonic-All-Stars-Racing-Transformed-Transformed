"""The face as the kart pose has it (eyes open): {mesh index: (moved corner points, normals, face weight)} in the rig file's space."""
import re,numpy as np,who,gltf
FACE=re.compile(who.C.get('face_bones','Eyelid|Eyelash|Lip_|Mouth|Brow|Cheek|Nose|Teeth|Tongue|HeadFacial'),re.I)
def kabsch(A,B):
    a,b=A.mean(0),B.mean(0); X,Y=A-a,B-b; u,s,v=np.linalg.svd(X.T@Y); d=np.sign(np.linalg.det(v.T@u.T)); R=v.T@np.diag([1,1,d])@u.T; k=(s*[1,1,d]).sum()/(X**2).sum(); return R,k,b-k*R@a
def opened(me):
    G=[g for g in gltf.load(who.C['kart']) if who.C['name'] in g[0]]; UV=np.concatenate([g[3][g[4]] for g in G]).reshape(-1,3,2); GP=np.concatenate([g[1][g[4]] for g in G]).reshape(-1,3,3); GN=np.concatenate([g[2][g[4]] for g in G]).reshape(-1,3,3)
    ge=np.concatenate([np.full(len(g[4]),bool(re.search('eye_',g[0],re.I))) for g in G]); fr=lambda t:t-np.floor(t.mean(1,keepdims=True)); UVf=fr(UV)
    def tri(x): u=x['uv'].copy(); u[:,1]=1-u[:,1]; return u.reshape(-1,3,2)
    def cand(u,pool,ref):     # the pool triangles (any corner order) with the same uvs
        out=[]
        rolls=[np.roll(ref,-k,1).reshape(-1,6) for k in range(3)]
        for t in u.reshape(-1,6):
            o=[]
            for k,r in enumerate(rolls): d=np.abs(r-t).max(1); o+=[(pool[i],k) for i in np.where(d<2e-3)[0]]
            out.append(o)
        return out
    A=[];B=[]; pe=np.where(ge)[0]
    for x in me:
        if not re.search('eye_[lr]',x['mat'],re.I): continue
        u=tri(x); c=cand(fr(u),pe,UVf[pe]); P=x['pos'][x['vi']].reshape(-1,3,3); eyeset=[]
        for t,o in enumerate(c):
            if len(o)==1: A.append(P[t]); B.append(np.roll(GP[o[0][0]],-o[0][1],0))
    A,B=np.concatenate(A),np.concatenate(B); R,k,t=kabsch(A,B)
    for _ in range(12): e=np.linalg.norm(k*A@R.T+t-B,axis=1); g=e<=np.quantile(e,.7); R,k,t=kabsch(A[g],B[g])
    print('  face: eye points',len(A),'scale %.5f'%k,'middle error %.4f (kart metres)'%np.median(e)); back=lambda q:(q-t)@R/k; size=.03/k; out={}
    for n,x in enumerate(me):
        fw=np.array([sum(w for b,w in f if FACE.search(b)) for f in x['infl']]) if not re.search('eye_[lr]_|Cheese|Chao',x['mat'],re.I) else np.zeros(len(x['infl'])); T=x['vi'].reshape(-1,3); s=np.where((fw[T]>.01).any(1))[0]
        if not len(s): continue
        near=np.where(~ge)[0]; u=fr(tri(x))[s]; c=cand(u,near,UVf[near]); acc=np.zeros((len(fw),3)); cnt=np.zeros(len(fw)); nn=x['n'].reshape(-1,3,3).copy(); miss=0
        for t_,o in zip(s,c):
            p=x['pos'][T[t_]]; best=min(((np.linalg.norm(back(np.roll(GP[i],-r,0))-p,axis=1).mean(),i,r) for i,r in o),default=None)
            if best is None or best[0]>6*size: miss+=1; continue
            q=back(np.roll(GP[best[1]],-best[2],0)); np.add.at(acc,T[t_],q-p); np.add.at(cnt,T[t_],1); nn[t_]=np.roll(GN[best[1]],-best[2],0)@R
        d=acc/np.maximum(cnt,1)[:,None]; f=np.clip(fw*2,0,1)*(cnt>0); out[n]=(x['pos']+d*f[:,None],nn.reshape(-1,3),f); print('   ',x['mat'],'face triangles',len(s),'unmatched',miss,'largest move %.3f of the eye spacing'%(np.linalg.norm(d,axis=1).max()/(A[:,0].max()-A[:,0].min())))
    return out
