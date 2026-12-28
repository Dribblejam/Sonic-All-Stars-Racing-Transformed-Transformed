"""Cheese flies (owner 2026-12-25: "Cheese kinda just statically hovers above Cream. Can we give him a flight animation?").
Its file holds one still pose, so the movement is made here: Cheese's body, wings, feet and the ball over its head ride on five bones of Amy's skirt and tail, which nothing of Cream uses, and every
animation of the driver gets tracks for them. All five hang from the hips, so where the game mixes two animations the parts stay together."""
import sys,struct,collections; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, vita_convert as vc, mix, mina
from pose import Rig,quat
from arms import driver
from xf import mat
BONE=dict(body='SkirtBack',left='SkirtLeft',right='SkirtRight',feet='SkirtFront',ball='Tail1')
JOINT=dict(body=(0,.144,0),left=(.017,.124,-.04),right=(-.017,.124,-.04),feet=(0,.066,-.009),ball=(0,.421,0))     # in Cheese's own file (fit.py's units)
def part(n): return 'left' if n.startswith('LeftWing') else 'right' if n.startswith('RightWing') else 'feet' if 'Foot' in n or 'Toe' in n else 'ball' if n.startswith('Hair') else 'body'
def pivots(c): return {BONE[k]:np.array(v)*c[1]+c[0] for k,v in JOINT.items()}
def turn(x=0,y=0,z=0):
    """radians about X, then Z, then Y; row vectors"""
    f=lambda a,i:mat(np.r_[np.eye(3)[i]*np.sin(a/2),np.cos(a/2)],[0,0,0],[1,1,1]); return f(x,0)@f(z,2)@f(y,1)
def at(p): M=np.eye(4); M[3,:3]=p; return M
def follow(v,k,loop):
    """v late and softened (k: how much of the way a frame)"""
    o=np.array(v,float); s=o[0].copy()
    for _ in range(4 if loop else 1):
        for i in range(len(o)): s=s+(v[i]-s)*k; o[i]=s
    if not loop: w=np.minimum(np.arange(len(o))/8,1)[:,None]; o=v*(1-w)+o*w
    return o
def fly(R,c,cheese,every=1.55,beat=5.):
    r0=driver(R,c); rig=Rig(r0); ix=rig.ix; P=pivots(cheese); body=P[BONE['body']]; k0=ix['SE_LOCATOR_Root']; hips=ix['Hips']; files=collections.Counter(); o=[]; far=0
    assert all(rig.par[ix[b]]==hips for b in P)
    # where nothing plays: Cheese at its place
    W=rig.world(rig.rest); inv=np.linalg.inv(W[hips]@np.linalg.inv(W[k0])); p=bytearray(r0.payload); at_=0x4c+struct.unpack_from('<I',p,0x4c)[0]
    for b,q in P.items(): M=at(q)@inv; struct.pack_into('<12f',p,at_+48*ix[b],*quat(M[:3,:3]),*M[3,:3],rig.rest[ix[b],1,3],1,1,1,rig.rest[ix[b],2,3])
    new=vc.Resource(r0.type,r0.version,r0.header,bytes(p),r0.fixups,r0.gpu); chest0=(W[ix['Chest']]@np.linalg.inv(W[k0]))[3,:3]
    for r in R:
        if r is r0: o.append(new); continue
        if r.type!=mix.STREAM or not mix.stream(r) or mix.stream(r)[0]!=c+'rose' or mix.stream(r)[1].startswith('camera'): o.append(r); continue
        A=mina.read(mina.of(r)); n=A['frames']; L=mina.poses(A,rig.rest); L[:,k0]=[[0,0,0,1],[0,0,0,0],[1,1,1,0]]; w=rig.worlds(L); C=w[:,ix['Chest']]; H=w[:,hips]
        loop=np.abs(C[0]-C[-1]).max()<.02; d=follow(C[:,3,:3]-chest0,.22,loop); f=follow(C[:,2,:3],.15,loop); yaw=np.arctan2(f[:,0],f[:,2]); vel=np.gradient(d,axis=0) if n>1 else d*0
        T=n/30; a=2*np.pi*np.arange(n)/max(n-1,1); s=a*round(T/every); q=a*max(1,round(T*beat)); far=max(far,np.abs(d).max())
        B={b:[] for b in P}
        for i in range(n):
            bob=np.sin(s[i]); pos=body+d[i]*[.75,.75,.75]+[.045*np.sin(s[i]+.9)-.045*np.sin(.9),.012+.046*bob+.006*np.sin(q[i]),.018*np.sin(2*s[i])]
            X=turn(x=.13+.07*np.sin(s[i]+2.2)-.07*np.sin(2.2),y=.5*yaw[i]+.10*np.sin(s[i]),z=np.clip(-.13*np.sin(s[i]+1.9)+.13*np.sin(1.9)-9*vel[i,0],-.4,.4))@at(pos)
            for b,(k,v) in zip(P,BONE.items()):
                rel=at(P[v]-body); z=np.sin(q[i])
                if k in('left','right'): g=1 if k=='left' else -1; M=turn(y=g*(.18+.22*np.cos(q[i])),z=g*(.12+.62*z))@rel
                elif k=='feet': M=turn(x=.30+.22*np.sin(s[i]-1.1)+.22*np.sin(1.1))@rel
                elif k=='ball': M=at([-.012*np.sin(s[i]),.014*np.sin(s[i]-1.2)+.014*np.sin(1.2),-.008])@rel
                else: M=rel
                B[v].append(M@X@np.linalg.inv(H[i]))
        for b,v in B.items(): v=np.array(v); mina.set_track(A,0,ix[b],unflip(np.array([quat(m[:3,:3]/np.linalg.norm(m[:3,:3],axis=1)[:,None]) for m in v]))); mina.set_track(A,1,ix[b],v[:,3,:3])
        o.append(mina.put(r,mina.write(A))); files[mix.file(r)]+=1
    print('  Cheese flies in',dict(files),'chest moves by up to %.3f'%far); return o
def unflip(q):
    for i in range(1,len(q)):
        if q[i]@q[i-1]<0: q[i]=-q[i]
    return q
