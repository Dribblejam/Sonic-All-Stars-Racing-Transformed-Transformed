"""Hair and ears in the wind (owner 2026-12-25: "Can we also have Creams ears, waves hair, jets hair, and storms hair react to the 'wind' like sonics quills?").
Sonic's quills are plain animation: six bones with tracks in every driver animation, about 12 degrees (rms) of swing at 2.3, 2.8 and 5.1 Hz while driving, nearly still at the start line, thrown about
in shunts and gestures. The same is made here for the custom characters: the hair leans back, flutters, and follows the head like a spring. It rides on bones the character's body does not use."""
import sys,struct,collections; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, vita_convert as vc, mix, mina
from pose import Rig,quat
from arms import driver
from cheese import at,unflip
# chains, root first: (bone, the source file's joints it carries)
CHAINS={'cre':[[('HairLeft',('LeftEar1_cre',)),('HairLeftEnd',('LeftEar2_cre',))],[('HairRight',('RightEar1_cre',)),('HairRightEnd',('RightEar2_cre',))]],
 'sil':[[('SpikeTopMid',('CenterHairA0_sil',))],[('SpikeTopLeft',('LeftHairA0_sil','LeftHairB0_sil'))],[('SpikeTopRight',('RightHairA0_sil','RightHairB0_sil'))],[('SpikeBotLeft',('LeftHairC0_sil','LeftHairC1_sil'))],[('Spike_BotRight',('RightHairC0_sil','RightHairC1_sil'))]],
 'bla':[[('HairLeft',('CenterHairA0_bla','LeftHairA0_bla'))],[('HairRight',('CenterHairB0_bla','RightHairA0_bla'))]],
 'jet':[[('SpikeTopMid',('CenterHairA0_jet',))],[('SpikeTopLeft',('CenterHairB0_jet',))],[('SpikeTopRight',('CenterHairC0_jet',))],[('Spike_BotMid',('CenterHairD0_jet','CenterHairD1_jet'))],[('SpikeBotLeft',('CenterHairE0_jet',)),('Spike_BotRight',('CenterHairE1_jet',))]],
 'wav':[[('TailL_01',('LeftHair0_wav',)),('TailL_02',('LeftHair1_wav',)),('TailL_03',('LeftHair2_wav',))],[('TailR_01',('RightHair0_wav',)),('TailR_02',('RightHair1_wav',)),('TailR_03',('RightHair2_wav',))]],
 'sto':[[('LeftToe',('CenterHair1_sto',)),('RightToe',('CenterHair2_sto',))],[('LeftRing_03',('LeftHair1_sto',)),('LeftLittle_03',('LeftHair2_sto',))],[('RightRing_03',('RightHair1_sto',)),('RightLittle_03',('RightHair2_sto',))]]}
# Ralph has no bone to spare: the last joints of two fingers and the toes give theirs up (what they carried goes to the joint before) and hang from the head
FOLD={'sto':{'LeftRing_03':'LeftRing_02','RightRing_03':'RightRing_02','LeftLittle_03':'LeftLittle_02','RightLittle_03':'RightLittle_02','LeftToe':'LeftFoot','RightToe':'RightFoot'}}
FEEL={'sil':(10,7),'bla':(14,8),'cre':(26,9),'wav':(20,8),'jet':(13,11.5),'sto':(7,6)}      # degrees a joint: lean in full wind, flutter (rms) of the first; the next ones move more
STILL={'startline':.15,'reverse':.15,'intoreverse':.4,'outofreverse':.4,'raceendidle':.35,'raceendanim':.6,'win':.6,'lose':.5,'squash':.1,'ice':0.,'intoice':.4,'outofice':.4,'boost':1.35,'podium':.15}
def joints(ch): return {j:b for c in CHAINS.get(ch,()) for b,js in c for j in js}
def strength(a): return next((v for k,v in STILL.items() if a==k or k in('startline','podium') and a.startswith(k)),1.)
def rod(a,t):
    """turn by t about the unit axis a (n, 3), row vectors"""
    K=np.zeros((len(a),3,3)); K[:,0,1],K[:,0,2],K[:,1,0],K[:,1,2],K[:,2,0],K[:,2,1]=-a[:,2],a[:,1],a[:,2],-a[:,0],-a[:,1],a[:,0]; t=np.broadcast_to(t,len(a))[:,None,None]
    return (np.eye(3)+np.sin(t)*K+(1-np.cos(t))*K@K).transpose(0,2,1)
unit=lambda v:v/np.maximum(np.linalg.norm(v,axis=-1,keepdims=True),1e-9)
def spring(goal,push,loop,hz=2.4,damp=.38,cap=np.radians(38)):
    """a direction that chases `goal` (n, 3); push: the root's acceleration"""
    k=(2*np.pi*hz)**2; c=2*damp*2*np.pi*hz; x=goal[0].copy(); v=x*0; o=goal.copy(); n=len(goal); sub=6; h=1/30/sub
    for _ in range(4 if loop else 1):
        for i in range(n):
            if i:
                for s in range(sub): g=goal[i-1]+(goal[i]-goal[i-1])*(s+1)/sub; v=v+h*(k*(g-x)-c*v-push[i]); x=unit(x+h*v)
            d=np.arccos(np.clip(x@goal[i],-1,1))
            if d>cap: x=unit(goal[i]*np.sin(d-cap)+x*np.sin(cap)) if d<3 else goal[i].copy()
            o[i]=x
    return o
def reparent(p,at_,n,j,new):
    """the game works the skeleton out from a second list, (joint, parent) pairs with every parent before its children, four at a time"""
    q=[struct.unpack_from('<2h',p,at_+4*i) for i in range(n)]; i,k=[next(i for i,x in enumerate(q) if x[0]==b) for b in(j,new)]; assert i//4>k//4,(i,k); struct.pack_into('<h',p,at_+4*i+2,new)
def blow(R,ch,c,chains):
    """R: the scene of driver c; chains (from fit.py): [[(bone, joint's place, middle of what it carries)]]"""
    r0=driver(R,c); rig=Rig(r0); ix=rig.ix; p=bytearray(r0.payload); f=lambda o:o+struct.unpack_from('<I',p,o)[0]; pa,ra=f(0x44),f(0x4c); head=ix['Head']; W0=rig.world(rig.rest); lean,flut=FEEL[ch]
    for b in FOLD.get(ch,()): assert ix[b]>head; struct.pack_into('<h',p,pa+2*ix[b],head); rig.par[ix[b]]=head; reparent(p,f(0x48),len(rig.n),ix[b],head)
    Wr=dict(enumerate(W0)); B=[(b,ix[b],np.array(q),np.array(m)) for ch_ in chains for b,q,m in ch_]
    for b,j,q,m in B: Wr[j]=at(q)
    for b,j,q,m in B: M=Wr[j]@np.linalg.inv(Wr[rig.par[j]]); struct.pack_into('<12f',p,ra+48*j,*quat(M[:3,:3]),*M[3,:3],rig.rest[j,1,3],1,1,1,rig.rest[j,2,3])
    new=vc.Resource(r0.type,r0.version,r0.header,bytes(p),r0.fixups,r0.gpu); who_={mix.stream(r)[0] for r in R if r.type==mix.STREAM and mix.stream(r)}; tag=c+'rose' if c+'rose' in who_ else c; iH=np.linalg.inv(W0[head]); o=[]; files=collections.Counter(); sw=[]
    for r in R:
        if r is r0: o.append(new); continue
        if r.type!=mix.STREAM or not mix.stream(r) or mix.stream(r)[0]!=tag or mix.stream(r)[1].startswith('camera'): o.append(r); continue
        a=mix.stream(r)[1]; A=mina.read(mina.of(r)); n=A['frames']; L=mina.poses(A,rig.rest); L[:,0]=[[0,0,0,1],[0,0,0,0],[1,1,1,0]]; w=rig.worlds(L); X=iH@w[:,head]; X[:,:3,:3]=unit(X[:,:3,:3]); g=strength(a)
        loop=np.abs(w[0,head]-w[-1,head]).max()<.03; T=max(n-1,1)/30; t=2*np.pi*np.arange(n)/max(n-1,1); cyc=[max(1,round(T*h)) for h in(2.3,2.8,5.1)]; back=np.tile([0,0,-1.],(n,1)); N={}
        for ci,chain in enumerate(chains):
            par_R=X[:,:3,:3]; org=None; prev=None
            for si,(b,q,m) in enumerate(chain):
                q,m=np.array(q),np.array(m); j=ix[b]; P=(np.c_[q[None],1]@X)[:,0,:3] if org is None else org+np.einsum('i,nij->nj',q-prev,par_R)
                d=np.einsum('i,nij->nj',unit(m-q),par_R); ph=1.7*ci-.9*si; e=np.radians
                axis=np.cross(d,back); d1=np.einsum('ni,nij->nj',d,rod(unit(axis),e(lean)*g*(1+.25*si)*np.linalg.norm(axis,axis=1)))
                acc=np.zeros((n,3)) if n<4 else np.gradient(np.gradient(P,axis=0),axis=0)*900; acc=np.clip(acc,-25,25)*1.2
                d2=spring(d1,acc,loop) if si==0 else d1; sway=np.arccos(np.clip((d2*d1).sum(1),-1,1)); sw.append(np.degrees(sway).max())
                R1=rod(unit(np.cross(d,d2)),np.arccos(np.clip((d*d2).sum(1),-1,1))); fx=unit(np.array([1.,0,0])-d2*d2[:,:1]); fy=np.cross(fx,d2); amp=e(flut)*1.414*(min(g,1.15)+.0)*(1+.35*si)
                s=.62*np.sin(cyc[0]*t+ph)+.45*np.sin(cyc[1]*t+2.1*ph+1)+.62*np.sin(cyc[2]*t+1.4*ph+.5); u=.6*np.sin(cyc[1]*t+ph+2)+.5*np.sin(cyc[2]*t-ph)
                RR=par_R@R1@rod(fx,amp*s)@rod(fy,.55*amp*u); M=np.zeros((n,4,4)); M[:,:3,:3]=RR; M[:,3,:3]=P; M[:,3,3]=1; N[j]=M; org,prev,par_R=P,q,RR
        mine=set(N); A['tracks']=[k for k in A['tracks'] if not(k.kind==2 and k.joint in mine)]
        for j,M in N.items():
            pw=N.get(rig.par[j],w[:,rig.par[j]]); l=M@np.linalg.inv(pw); mina.set_track(A,0,j,unflip(np.array([quat(unit(x[:3,:3])) for x in l]))); mina.set_track(A,1,j,l[:,3,:3])
        o.append(mina.put(r,mina.write(A))); files[mix.file(r)]+=1
    print('  hair in the wind: %d bones, %s, thrown by the head up to %.0f degrees'%(len(B),dict(files),max(sw))); return o
