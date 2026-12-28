"""Skeleton rest pose, parents and the game's own animation decoder for one scene (test only)."""
import sys,struct,re; sys.path[:0]=['tools','out/tmp/rouge']
import vita_convert as vc,pc_model,numpy as np
nm=lambda r:next((m.group().decode('latin1') for m in re.finditer(rb'assets/[\x20-\x7e]{10,}',r.payload)),'')
def skel(R,part):
    r=next(x for x in R if x.type==vc.SKELETON_TYPE and part in nm(x)); p=r.payload; n=[b.decode() for b in pc_model.bone_names(r)]; k=len(n)
    f=lambda o:o+struct.unpack_from('<I',p,o)[0]
    par=np.frombuffer(p,'<i2',k,f(0x44)); rest=f(0x4c); return r,n,par,rest
def mat(q,t,s):
    x,y,z,w=q[:4]; R=np.array([[1-2*(y*y+z*z),2*(x*y+z*w),2*(x*z-y*w)],[2*(x*y-z*w),1-2*(x*x+z*z),2*(y*z+x*w)],[2*(x*z+y*w),2*(y*z-x*w),1-2*(x*x+y*y)]])
    M=np.eye(4); M[:3,:3]=R*np.array(s[:3])[:,None]; M[3,:3]=t[:3]; return M      # row vectors: v' = v M
def world(L,par):
    W=[None]*len(L)
    def g(i):
        if W[i] is None: W[i]=L[i] if par[i]<0 else L[i]@g(par[i])
        return W[i]
    return [g(i) for i in range(len(L))]
