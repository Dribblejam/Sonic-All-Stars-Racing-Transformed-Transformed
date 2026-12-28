"""Poses of a scene's skeleton through the game's own decoder (SumoAnimEvaluate in Unicorn), rest pose where an animation has no track."""
import sys,struct; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, vita_convert as vc, pc_model
from xf import nm,mat,world
from anim_emu import Emu
_E=None
class Fast:
    """anim_emu's evaluate without clearing 4 MB a call"""
    def __init__(s): s.e=Emu(); s.m=None
    def __call__(s,m,frame,n):
        from unicorn.arm_const import UC_ARM_REG_SP,UC_ARM_REG_R0,UC_ARM_REG_R1,UC_ARM_REG_R2,UC_ARM_REG_R3,UC_ARM_REG_LR
        e=s.e; u=e.mu; at=e.DATA+0x1000; h=struct.unpack_from('<H',m,0x1a)[0]; tab=0x3a+struct.unpack_from('<H',m,0x3a)[0]; C=[struct.unpack_from('<4I',m,tab+16*k) for k in range(h)]; c=max((x for x in C if x[0]<=frame),key=lambda x:x[0])
        if m is not s.m: u.mem_write(at,bytes(m)); s.m=m
        out=e.DATA+0x300000; u.mem_write(out,b'\0\0\xc0\x7f'*(12*n)); sp=e.STACK-0x1000; u.mem_write(sp,struct.pack('<If',frame,0.))
        for r,v in((UC_ARM_REG_SP,sp),(UC_ARM_REG_R0,out),(UC_ARM_REG_R1,e.DATA+0x380000),(UC_ARM_REG_R2,at),(UC_ARM_REG_R3,at+c[3]),(UC_ARM_REG_LR,e.RET)): u.reg_write(r,v)
        u.emu_start(0x6a82d8,e.RET,count=2000000); return np.frombuffer(bytes(u.mem_read(out,48*n)),'<f4').reshape(n,3,4).astype(float)
class Rig:
    def __init__(s,r):
        p=r.payload; s.n=[b.decode() for b in pc_model.bone_names(r)]; k=len(s.n); f=lambda o:o+struct.unpack_from('<I',p,o)[0]; s.par=np.frombuffer(p,'<i2',k,f(0x44)).copy(); s.rest=np.frombuffer(bytes(p),'<f4',12*k,f(0x4c)).reshape(k,3,4).astype(float); s.ix={x:i for i,x in enumerate(s.n)}
        q=np.frombuffer(p,'<i2',2*k,f(0x48)).reshape(k,2); assert all(s.par[j]==u for j,u in q) and sorted(q[:,0])==list(range(k)),'the two parent lists differ'
    def all(s,m):
        """every frame at once, by mina.py's own reading (checked against the game's decoder)"""
        import mina; return mina.poses(mina.read(m),s.rest)
    def local(s,m,frame):
        """(joints, 3, 4): rotation, translation, scale"""
        global _E
        _E=_E or Fast(); v=_E(m,frame,len(s.n)); return np.where(np.isnan(v[:,:,:1]),s.rest,v)
    def world(s,L): return s.worlds(L[None])[0]
    def worlds(s,L):
        """(frames, joints, 3, 4) -> (frames, joints, 4, 4)"""
        x,y,z,w=np.moveaxis(L[:,:,0],-1,0); M=np.zeros(L.shape[:2]+(4,4)); M[...,3,3]=1; M[...,3,:3]=L[:,:,1,:3]
        M[...,0,:3]=np.stack([1-2*(y*y+z*z),2*(x*y+z*w),2*(x*z-y*w)],-1); M[...,1,:3]=np.stack([2*(x*y-z*w),1-2*(x*x+z*z),2*(y*z+x*w)],-1); M[...,2,:3]=np.stack([2*(x*z+y*w),2*(y*z-x*w),1-2*(x*x+y*y)],-1)
        M[...,:3,:3]*=L[:,:,2,:3,None]; o=[None]*len(s.par)
        def g(i):
            if o[i] is None: o[i]=M[:,i] if s.par[i]<0 else M[:,i]@g(s.par[i])
            return o[i]
        return np.stack([g(i) for i in range(len(s.par))],1)
def quat(R):
    """rotation matrix (xf.mat's convention) -> x y z w"""
    R=R.T; t=np.trace(R)
    if t>0: k=np.sqrt(t+1)*2; q=[(R[2,1]-R[1,2])/k,(R[0,2]-R[2,0])/k,(R[1,0]-R[0,1])/k,k/4]
    else:
        i=int(np.argmax(np.diag(R))); j,l=(i+1)%3,(i+2)%3; k=np.sqrt(max(1+R[i,i]-R[j,j]-R[l,l],1e-12))*2; q=[0]*4; q[i]=k/4; q[j]=(R[j,i]+R[i,j])/k; q[l]=(R[l,i]+R[i,l])/k; q[3]=(R[l,j]-R[j,l])/k
    return np.array(q)/np.linalg.norm(q)
rotm=lambda q:mat(q,[0,0,0],[1,1,1])[:3,:3]
