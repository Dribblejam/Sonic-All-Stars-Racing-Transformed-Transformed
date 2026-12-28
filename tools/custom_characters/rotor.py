"""Rouge's boat: four spinning rotors. The game turns the nodes tagged Prop1 - Prop4 about their own Z (VehicleModel::UpdatePropPositions); Amy's boat has two, so the rudder bones become
the two tilted mounts (the tag gone: the game no longer steers them) and Exhaust_01 / SHIELD_LOC become Prop3 / Prop4 (test only)."""
import struct,re,numpy as np
from xf import mat,nm,skel,world
TILT=np.radians(30); C=lambda sx,z:np.array([sx*.796,-.050,z]); FRONT,REAR=.492,-.756
def mount(sx):
    z=np.array([-sx*np.sin(TILT),np.cos(TILT),0]); x=np.array([0,0,1.]); y=np.cross(z,x); return np.array([x,y,z])   # rows: where the bone's own axes point; Z = the rotor's axis
def quat(R):     # xf.mat's convention
    w=np.sqrt(max(0,1+np.trace(R)))/2
    if w>.1: q=np.array([R[1,2]-R[2,1],R[2,0]-R[0,2],R[0,1]-R[1,0]])/(4*w); q=np.r_[q,w]
    else: raise AssertionError('half turn')
    assert abs(mat(q,[0,0,0],[1,1,1])[:3,:3]-R).max()<1e-6; return q
def at(R3,t): M=np.eye(4); M[:3,:3]=R3; M[3,:3]=t; return M
def places():     # bone name -> its place in the model
    o={}
    for k,(sx,a,b) in enumerate(((1,'Prop1','Exhaust_01'),(-1,'Prop2','SHIELD_LOC'))): m=mount(sx); o['Rudder%d'%(k+1)]=at(m,C(sx,FRONT)); o[a]=at(m,C(sx,FRONT)); o[b]=at(m,C(sx,REAR))
    return {'SE_LOCATOR_'+k:v for k,v in o.items()}
def split(g,islands):
    """the water units' pieces that turn (blade rings and hubs) -> {bone: part}, the rest"""
    P,N,U,T=g; I=islands(P,T); own=np.zeros(len(T),int); names=['SE_LOCATOR_'+x for x in('Prop1','Exhaust_01','Prop2','SHIELD_LOC')]; W=places()
    for k in np.unique(I):
        s=I==k; q=P[T[s]].reshape(-1,3)
        for j,n in enumerate(names):
            d=(q-W[n][3,:3]); h=d@W[n][2,:3]; rr=np.linalg.norm(d-np.outer(h,W[n][2,:3]),axis=1)
            if (s.sum()==34 and np.linalg.norm(d,axis=1).max()<.45) or np.linalg.norm(d,axis=1).max()<.36 and h.max()<.12 and ((s.sum()>80 and rr.max()<.22) or s.sum()<=4 and rr.max()<.13 and h.max()<0): own[s]=j+1
    def sub(m): t=T[m]; u,ix=np.unique(t,return_inverse=True); return [P[u],N[u],U[u],ix.reshape(-1,3)]
    print('  rotors, triangles each:',[int((own==j+1).sum()) for j in range(4)]); return {n:sub(own==j+1) for j,n in enumerate(names)},sub(own==0)
def nodes(R):
    """the skeleton's rest places and parents, and the scene's nodes (place, parent, tag)"""
    import vita_convert as vc
    r,n,par,rest=skel(R,__import__('who').CH+'_boat.mb'); p=bytearray(r.payload); L=[mat(*[struct.unpack_from('<4f',p,rest+48*i+16*k) for k in range(3)]) for i in range(len(n))]; W=world(L,par); np_=par.copy(); ix={x:i for i,x in enumerate(n)}; new=places(); w=struct.unpack_from('<24I',p,0)
    po=0x44+struct.unpack_from('<I',p,0x44)[0]; assert np.frombuffer(p,'<i2',len(n),po).tolist()==par.tolist()
    for a,b in(('Exhaust_01','Rudder1'),('SHIELD_LOC','Rudder2')): np_[ix['SE_LOCATOR_'+a]]=ix['SE_LOCATOR_'+b]
    for x,M in new.items(): W[ix[x]]=M
    loc={}
    for x in list(new)+['SE_LOCATOR_Engine_01','SE_LOCATOR_Engine_02']:
        i=ix[x]; l=W[i]@np.linalg.inv(W[np_[i]]); s=np.linalg.norm(l[:3,:3],axis=1); q=quat(l[:3,:3]/s[:,None]); struct.pack_into('<12f',p,rest+48*i,*q,*l[3,:3],1,*s,1); struct.pack_into('<h',p,po+2*i,np_[i]); struct.pack_into('<16f',p,w[8]+64*i,*W[i].ravel()); loc[x.lower()]=mat(q,l[3,:3],s)
    # the order the poses are worked out in: (bone, parent) pairs, a parent before its children
    eo=0x48+struct.unpack_from('<I',p,0x48)[0]; E=np.frombuffer(bytes(p),'<i2',2*len(n),eo).reshape(-1,2); assert sorted(E[:,0])==list(range(len(n))) and all(par[i]==q for i,q in E)
    late=[ix['SE_LOCATOR_Exhaust_01'],ix['SE_LOCATOR_SHIELD_LOC']]; o=[i for i in E[:,0] if i not in late]+late; p[eo:eo+4*len(n)]=np.array([(i,np_[i]) for i in o],'<i2').tobytes()
    R[R.index(r)]=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu)
    tag={'rudder1':(b'Rudder1',b'Mount_1'),'rudder2':(b'Rudder2',b'Mount_2'),'exhaust_01':(b'Exhaust_01',b'Prop3\0\0\0\0\0'),'shield_loc':(b'SHIELD_LOC',b'Prop4\0\0\0\0\0')}; k=0; pid={}
    N=[(i,r) for i,r in enumerate(R) if r.type==0x0b692bdd and __import__('who').CH+'_boat.mb' in nm(r)]
    for i,r in N:
        x=nm(r).split('|')[-1]
        if x.startswith('se_locator_prop'): pid[x[-1]]=r.payload[-5:-1]     # the mounts' id, as the propellers name their parent
    for i,r in N:
        x=nm(r).split('|')[-1]; p=bytearray(r.payload)
        if x not in loc: continue
        struct.pack_into('<16f',p,128,*loc[x].ravel()); s=x[11:]
        if s in tag: a,b=tag[s]; assert p.count(a)==1; o=p.index(a); p[o:o+len(a)]=b
        if s in('exhaust_01','shield_loc'): p[-5:-1]=pid['1' if s=='exhaust_01' else '2']
        R[i]=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); k+=1
    assert k==8,k; print('rotor nodes set',k); return R
