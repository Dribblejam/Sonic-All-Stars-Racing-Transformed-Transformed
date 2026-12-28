import os,json,numpy as np
B=os.path.expanduser('~/Downloads/Machine/')
def load(f):
    """glTF -> [(material, P, N, UV, T)] in the game's axes: x left, y up, z forward (glTF kart: x forward, z right)."""
    j=json.load(open(B+f)); b=open((B+f).rsplit('/',1)[0]+'/'+j['buffers'][0]['uri'],'rb').read(); out=[]
    def acc(i):
        a=j['accessors'][i]; v=j['bufferViews'][a['bufferView']]; n={'SCALAR':1,'VEC2':2,'VEC3':3,'VEC4':4}[a['type']]; t={5126:'<f4',5123:'<u2',5125:'<u4',5121:'u1'}[a['componentType']]
        o=v.get('byteOffset',0)+a.get('byteOffset',0); st=v.get('byteStride') or n*np.dtype(t).itemsize
        return np.stack([np.frombuffer(b,t,a['count'],0) if 0 else np.ndarray((a['count'],),t,b,o+k*np.dtype(t).itemsize,(st,)) for k in range(n)],1)
    for m in j['meshes']:
        for p in m['primitives']:
            a=p['attributes']; R=np.array([[0,0,-1],[0,1,0],[1,0,0]],float)
            out.append((j['materials'][p['material']]['name'],acc(a['POSITION'])@R.T,acc(a['NORMAL'])@R.T,acc(a['TEXCOORD_0']).astype(float),acc(p['indices']).reshape(-1,3).astype(int)))
    return out
def islands(P,T):
    """Triangles by connected piece (points welded by position)."""
    _,w=np.unique(np.round(P,4),axis=0,return_inverse=True); w=w.ravel(); L=np.arange(w.max()+1); t=w[T]
    while True:
        m=L[t].min(1); N=L.copy(); np.minimum.at(N,t.ravel(),np.repeat(m,3)); N=N[N]
        if (N==L).all(): break
        L=N
    return L[t[:,0]]
if __name__=='__main__':
    np.set_printoptions(suppress=True,precision=3)
    for n,P,N,U,T in load('Combine/Rouge/Mesh/SM_Handlingcar_02_ALL_Rouge.gltf'):
        g=np.cross(P[T[:,1]]-P[T[:,0]],P[T[:,2]]-P[T[:,0]]); s=(g*N[T].mean(1)).sum(1); I=islands(P,T); u,c=np.unique(I,return_counts=True)
        print(n,'tris',len(T),'winding with normals %.2f'%(s>0).mean(),'uv',U.min(0),U.max(0),'pieces',len(u))
        if 'Cockpit' in n or 'Tire' in n:
            for k in u[np.argsort(-c)][:9]: q=P[T[I==k]].reshape(-1,3); print('     ',(I==k).sum(),q.min(0),q.max(0),'mid',(q.min(0)+q.max(0))/2)
