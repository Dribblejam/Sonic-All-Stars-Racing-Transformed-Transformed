"""The driver's hands on the steering wheel of Amy's models (owner 2026-12-25: "Storm and Vector hands not on the wheel. Its moreso through the windshield").
Wreck-It Ralph drives with one hand high on a wide wheel of his own and the other over the side of his car, so no seat can bring both to the wheel: the arms are worked out again,
frame by frame, to hold it where Amy's hands do in the same animation. A hand that leaves its place for a gesture keeps his movement."""
import sys,re,collections,os,pickle,hashlib; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, vita_convert as vc, mix, mina
from pose import Rig,quat,rotm
from xf import nm,mat
SIDES=('Left','Right'); FING=[f+'_0%d'%k for f in('Thumb','Index','Middle','Ring','Little') for k in(1,2,3)]
STEER=('driveidle','turnleft','turnright','driftleft','driftright')
def unit(v): return v/np.linalg.norm(v)
def frame(W,ix,s):
    """the hand's own axes (along, normal, across), wrist, length, the middle of the grip"""
    w,m,m2,m3,i,l=[W[ix[s+x]][3,:3] for x in('Hand','Middle_01','Middle_02','Middle_03','Index_01','Little_01')]; x=unit(m-w); y=unit(np.cross(i-l,x)); return np.array([x,y,np.cross(x,y)]),w,np.linalg.norm(m-w),(m+m2+m3)/3
def driver(R,c): return next(r for r in R if r.type==vc.SKELETON_TYPE and mix.file(r)==c and 'camera' not in nm(r).lower())
def streams(R,c):
    """{(car / boat / plane, animation): resource}"""
    o={}
    for r in R:
        if r.type!=mix.STREAM or not mix.stream(r) or mix.stream(r)[0] not in(c,c+'rose'): continue
        m=re.fullmatch(re.escape(c)+r'_(car|boat|plane)_anims',mix.file(r) or '')
        if m: o[m.group(1),mix.stream(r)[1]]=r
    return o
def grips(R,c):
    """Amy's hands on the wheel: {(mode, animation): {side: [(axes, middle of the grip) a frame]}}; a hand that leaves the wheel in an animation has none there"""
    rig=Rig(driver(R,c)); S=streams(R,c); G={}; P={}; key=hashlib.sha1(b''.join(mina.of(S[k]) for k in sorted(S))+open(__file__,'rb').read()).hexdigest()[:16]; f_='out/tmp/cc/grips_%s.pkl'%key
    if os.path.exists(f_): return pickle.load(open(f_,'rb'))
    for (m,a),r in S.items():
        b=mina.of(r); W=rig.worlds(rig.all(b)); G[m,a]={s:[(lambda q:(q[0],q[3]))(frame(w,rig.ix,s)) for w in W] for s in SIDES}
    for m in('car','boat','plane'):
        for s in SIDES: P[m,s]=np.array([g for a in STEER for _,g in (G.get((m,a)) or {s:[]})[s]])
    for (m,a),g in G.items():
        for s in SIDES:
            if a not in STEER and max(np.linalg.norm(P[m,s]-p,axis=1).min() for _,p in g[s])>.03: g[s]=None
    pickle.dump(G,open(f_+'.%d'%os.getpid(),'wb')); os.replace(f_+'.%d'%os.getpid(),f_); return G
def smooth(x,a,b): t=np.clip((x-a)/(b-a),0,1); return 1-t*t*(3-2*t)
def tuck(R,c,at):
    """the shoulders moved in to where the character's own body has them (`at`: the left one, resting): Ralph is broader, and Vector's arms stood beside his body with the caps of their open ends in sight"""
    rig=Rig(driver(R,c)); ix=rig.ix; B=rig.world(rig.rest)[ix['Chest']]; k=streams(R,c)['car','driveidle']; W=rig.worlds(rig.all(mina.of(k)))[0]; o=[]; files=collections.Counter(); at=np.array(at)
    T={s:(np.r_[at*[1 if s=='Left' else -1,1,1],1]@np.linalg.inv(B)@W[ix['Chest']]@np.linalg.inv(W[ix[s+'Collar']]))[:3] for s in SIDES}
    for r in R:
        f=mix.file(r) or ''
        if r.type==mix.STREAM and mix.stream(r) and mix.stream(r)[0]==c and re.fullmatch(re.escape(c)+r'_(car|boat|plane|podium|fe\w*)_anims',f):
            A=mina.read(mina.of(r)); assert not any(t.kind==1 and t.joint in(ix['LeftShoulder'],ix['RightShoulder']) for t in A['tracks'])
            for s in SIDES: mina.set_track(A,1,ix[s+'Shoulder'],np.tile(T[s],(A['frames'],1)))
            r=mina.put(r,mina.write(A)); files[f]+=1
        o.append(r)
    print('  shoulders in: %s -> %s, %s'%(rig.rest[ix['LeftShoulder'],1,:3].round(3),T['Left'].round(3),dict(files))); return o
def hold(R,c,G,seat,small,twist=.5):
    """the driver c of scene R (before mix.seat) takes hold of the wheel -> R"""
    rig=Rig(driver(R,c)); ix=rig.ix; S=streams(R,c); seat=np.array(seat); L={}; W={}; rep={}; err=[]; far=collections.Counter()
    for k,r in S.items(): L[k]=rig.all(mina.of(r)); W[k]=rig.worlds(L[k])
    wrist={}
    for m in('car','boat','plane'):
        for s in SIDES: v=[w[ix[s+'Hand']][3,:3] for a in STEER for w in W.get((m,a),())]; wrist[m,s]=np.array(v) if v else None
    fist=[L['car','driveidle'][0][ix['Right'+f]][0] for f in FING]     # his closed right hand; the left one's bones turn the same way round
    fist[12:15]=[L['car','driveidle'][0][ix['RightRing_0%d'%k]][0] for k in(1,2,3)]      # (he holds the little finger out straight)
    for (m,a),r in S.items():
        A=mina.read(mina.of(r)); n=A['frames']; T=collections.defaultdict(lambda:np.zeros((n,4))); any_=False
        for s in SIDES:
            g=(G.get((m,a)) or {}).get(s) or G[m,'driveidle'][s]; steady=(G.get((m,a)) or {}).get(s) is None
            J=[ix[s+x] for x in('Shoulder','Elbow','Hand')]; F=[ix[s+x] for x in FING]; side=1 if s=='Left' else -1
            for f in range(n):
                l,w=L[m,a][f],W[m,a][f]; d=np.linalg.norm(wrist[m,s]-w[J[2]][3,:3],axis=1).min(); k=float(smooth(d,.10,.34)); any_|=k>0; old=[l[j][0] for j in J+F]; new=old
                if k>0:
                    ax,p=g[0 if steady else min(f,len(g)-1)]; p=(p-seat)/small
                    # the hand as it closes round the wheel: its own axes and the middle of its grip, from his right hand's fingers
                    l2=l.copy(); 
                    for j,q in zip(F,fist): l2[j][0]=q
                    w2=dict(zip([J[2]]+F,[w[J[2]]]*16)); [w2.__setitem__(j,mat(*l2[j])@w2[rig.par[j]]) for j in F]; fr,w0,_,mid=frame(w2,ix,s); H=w2[J[2]][:3,:3]; loc=fr@H.T; HN=loc.T@ax; tip=(mid-w0)@H.T; tw=p-tip@HN      # where the wrist goes
                    sh=w[J[0]][3,:3]; u,v=l[J[1]][1,:3],l[J[2]][1,:3]; a1,a2=np.linalg.norm(u),np.linalg.norm(v); assert abs(u[0])>.98*a1 and abs(v[0])>.98*a2,(u,v); sg=np.sign(u[0])
                    D=tw-sh; dist=np.linalg.norm(D); far[s,m,a]=max(far[s,m,a],dist/(a1+a2)*(k>.9)); bad_=not np.isfinite(l).all() or not np.isfinite(D).all(); assert not bad_,(m,a,f,s); k*=float(smooth(dist/(a1+a2),1.,1.12)); dd=min(dist,.995*(a1+a2)); e=D/dist; pole=np.array([side*.75,-.62,-.25]); pole=unit(pole-(pole@e)*e)
                    h=(a1*a1-a2*a2+dd*dd)/(2*dd); el=sh+e*h+pole*np.sqrt(max(a1*a1-h*h,0)); wr=sh+e*dd; x1,x2=sg*unit(el-sh),sg*unit(wr-el)
                    # the elbow is a hinge about its own Y
                    y=unit(np.cross(x1,x2)); o1,o2=[l[J[1]][0][1]*l[J[1]][0][3],1]; y=y*(-1 if o1>0 else 1)*1.
                    # (xf.mat: a positive turn about Y takes X towards -Z; the sign so that the bend is the same way round as his)
                    y=-y if (rotm(np.r_[0,np.sign(o1)*.5,0,.866])[0]@np.array([0,0,1.]))*(x2@np.cross(x1,y))<0 else y
                    M1=np.array([x1,y,np.cross(x1,y)]); M2=np.array([x2,y,np.cross(x2,y)])
                    # part of the hand's turn about the forearm taken by the forearm
                    hq=quat(HN@M2.T); hr=quat(rotm(l[J[2]][0])); t=2*np.arctan2(hq[0],hq[3]); t=(t+np.pi)%(2*np.pi)-np.pi; q=np.array([np.sin(t*twist/2),0,0,np.cos(t*twist/2)]); M2=rotm(q)@M2
                    up=w[rig.par[J[0]]][:3,:3]; new=[quat(M1@up.T),quat(M2@M1.T),quat(HN@M2.T)]+fist
                    if k>.999 and f%10==0:
                        l3=l2.copy(); [l3[j].__setitem__(0,q) for j,q in zip(J,new)]; err.append(np.linalg.norm(frame(rig.world(l3),ix,s)[3]-p)*small)
                for j,q0,q1 in zip(J+F,old,new): T[j][f]=mina.slerp(q0/np.linalg.norm(q0),np.asarray(q1),k) if k>0 else q0/np.linalg.norm(q0)
        if any_:
            for j,v in T.items(): mina.set_track(A,0,j,v)
            rep[id(r)]=mina.put(r,mina.write(A))
    print('  hands on the wheel: %d of %d animations, grip off by at most %.4f (mean %.4f), arms stretched to %s'%(len(rep),len(S),max(err),np.mean(err),[(q,round(float(v),2)) for q,v in far.most_common(6)])); return [rep.get(id(r),r) for r in R]
