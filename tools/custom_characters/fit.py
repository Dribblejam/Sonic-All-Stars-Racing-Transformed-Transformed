import sys,re,struct,collections; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np
from PIL import Image
from rig import amy,rouge
import who
EPS=.05     # the shoulder offset sits on a chest entry moved 1 / EPS times as far, with EPS of the weight: the game's weights are unsigned
LID={'1':5.6,'2':6.4,'3':6.0}; HAND=1.17; ARM=1.1; SOFT='bones' in who.C; S=0.0085*who.C['cm']*(who.C['scale'] if SOFT else who.C.get('big',1)); BIG='big' in who.C and not SOFT
AX=np.eye(3) if who.CH=='cre' or 'yup' in who.C else np.array([[1,0,0],[0,0,1],[0,-1,0]],float)  # their Z up, facing -Y -> Y up, facing +Z
MAP={'Hips':'Hips','Pelvis':'Hips','Spine':'Waist','Spine1':'Chest','Neck':'Neck','Head':'Head'}
for a in ('Left','Right'):
    MAP.update({a+'Shoulder':a+'Collar',a+'Arm':a+'Shoulder',a+'ForeArm':a+'Elbow',a+'Hand':a+'Hand',a+'UpLeg':a+'Thigh',a+'Leg':a+'Knee',a+'Foot':a+'Foot',a+'ToeBase':a+'Ball'})
    for f,g in (('Thumb','Thumb'),('Index','Index'),('Middle','Middle'),('Ring','Ring'),('Pinky','Little')):
        for k in (1,2,3): MAP['%sHand%s%d'%(a,f,k)]='%s%s_%02d'%(a,g,k)
CHILD={}
for a in ('Left','Right'):
    CHILD.update({a+'Shoulder':a+'Arm',a+'Arm':a+'ForeArm',a+'ForeArm':a+'Hand',a+'Hand':a+'HandMiddle1',a+'UpLeg':a+'Leg',a+'Leg':a+'Foot',a+'Foot':a+'ToeBase'})
    for f in ('Thumb','Index','Middle','Ring','Pinky'):
        for k in (1,2): CHILD['%sHand%s%d'%(a,f,k)]='%sHand%s%d'%(a,f,k+1)
def rot(a,b):
    a=a/np.linalg.norm(a); b=b/np.linalg.norm(b); v=np.cross(a,b); c=a@b; K=np.array([[0,-v[2],v[1]],[v[2],0,-v[0]],[-v[1],v[0],0]])
    return np.eye(3)+K+K@K/(1+c)
def fit(f=None):
    pc,r,m,sk,names,bl=amy(); _,idx,ib=bl[0]
    apos={names[i]:np.linalg.inv(ib[k].T)[:3,3] for k,i in enumerate(idx)}; slot={names[i]:k for k,i in enumerate(idx)}
    if 'Head' not in slot: MAP['Head']='Neck'     # (Shadow: his head hangs on the neck bone)
    for j in('LeftToeBase','RightToeBase'):
        if MAP[j] not in slot: MAP[j]=MAP[j].replace('Ball','Toe')
    par,inv,me=rouge(f)
    if who.CH!='rou':
        import face
        for n_,(q_,nn_,f_) in face.opened(me).items(): x=me[n_]; fc=f_[x['vi']][:,None]; x['pos']=q_; m_=x['n']*(1-fc)+nn_*fc; x['n']=m_/np.maximum(np.linalg.norm(m_,axis=1,keepdims=True),1e-9)
    rp={n:AX@np.linalg.inv(x)[:3,3]*S for n,x in inv.items()}
    if 'Neck' not in rp: rp['Neck']=rp['Spine1']*.45+rp['Head']*.55 if 'Spine1' in rp else rp['Head']
    if 'Hips' not in rp: rp['Hips']=(rp['LeftUpLeg']+rp['RightUpLeg'])/2+[0,.035*max((x['pos']@AX.T)[:,1].max() for x in me)*S,0]
    M={}; ex=who.C.get('extra',{}); BU=np.array(who.C.get('up',[0,0,0]),float); TB=apos['Hips']+BU-rp['Hips']; DS={a:rp[a+'Arm']+TB-apos[a+'Shoulder'] for a in('Left','Right')} if BIG else {}
    if BIG: print('  shoulders moved',DS)
    if SOFT:     # the torso keeps the model's own shape: moved as a whole, from where the hips belong to where the shoulders do; every bone still turns about the racer's own joint
        h0=apos['Hips']-rp['Hips']; ys,yh=rp['LeftArm'][1],rp['Hips'][1]; s0={a:apos[a+'Shoulder']-rp[a+'Arm'] for a in('Left','Right')}; m0=(s0['Left']+s0['Right'])/2; nk=who.C.get('neck',.25)
        def soft(j):
            t=np.clip((rp[j][1]-yh)/(ys-yh),0,1); d=h0*(1-t)+m0*t; d[0]=0
            if j=='Head': d=d+(apos[MAP['Head']]-rp['Head']-d)*[0,nk,nk]
            return d
        print('  torso moved',h0.round(3),'->',m0.round(3),'shoulders',s0['Left'].round(3),'head',soft('Head').round(3))
    for j,a in MAP.items():
        if j not in rp: print('  no joint',j); continue
        if SOFT and j in('Hips','Pelvis','Spine','Spine1','Neck','Head'): M[j]=(np.eye(3),soft(j)); continue
        if SOFT and j in('LeftShoulder','RightShoulder'): M[j]=(np.eye(3),s0[j[:-8]]*[.6,1,1]); continue
        if BIG and j in('Hips','Pelvis','Spine','Spine1','Neck','Head','LeftShoulder','RightShoulder'): M[j]=(np.eye(3),TB); continue
        c=CHILD.get(j)
        while c and c not in rp: c=CHILD.get(c)
        L=np.eye(3)
        k=who.C.get('hand',HAND) if 'Hand' in j else who.C.get('arm',ARM) if re.search('Arm',j) else 1.0
        if c:
            d=rp[c]-rp[j]; e=apos[MAP[c]]-apos[a]; u=d/np.linalg.norm(d); st=np.linalg.norm(e)/np.linalg.norm(d)
            if j.endswith('Hand') or j.endswith('Foot'): st=k
            L=rot(d,e)@(k*np.eye(3)+(st-k)*np.outer(u,u))
        elif 'Hand' in j:  # a finger's last bone: as the one before
            L=M.get(j[:-1]+'2',M.get(j[:-1]+'1',(np.eye(3)*who.C.get('hand',HAND),)))[0]*1.0
        M[j]=(L,apos[a]-L@rp[j])
    # the source pose has the eyes shut: the upper lid's edge bones (and lashes) slid up over the eyeball
    ev=np.concatenate([x['pos'] for x in me if 'Eye_' in x['name']] or [np.zeros((1,3))]); E={}
    def front(x,z): d=((ev[:,0]-x)**2+(ev[:,2]-z)**2); i=np.argsort(d)[:4]; w=1/(d[i]+.05); return (ev[i,1]*w).sum()/w.sum()
    for b in inv if who.CH=='rou' else ():
        if re.match('EyelidA_',b):
            q=np.linalg.inv(inv[b])[:3,3]; up=LID[b[9]]; x2=q[0]*(1-.05*(b[9]=='3')); E[b]=np.array([x2-q[0],front(x2,q[2]+up)-front(q[0],q[2]),up])
    for b in inv:
        if who.CH=='rou' and b.startswith('Eyelash_'): E[b]=E[par[b]]
    def own(n):
        if n.endswith('_che'): return 'Cheese '+cheese.part(n)
        while n not in M: n=par[n]
        return n
    if 'cheese' in who.C: import cheese; c,z=who.C['cheese']; [(M.__setitem__('Cheese '+k,(np.eye(3)*z,np.array(c))),MAP.__setitem__('Cheese '+k,b)) for k,b in cheese.BONE.items()]
    if 'lower' in who.C: M['Head']=(M['Head'][0],M['Head'][1]-[0,who.C['lower'],0])     # the head nearer to the shoulders
    import wind; WJ=wind.joints(who.CH); WF=wind.FOLD.get(who.CH,{}); own_=cheese.pivots(who.C['cheese']) if 'cheese' in who.C else {}; WP=collections.defaultdict(list)
    for j,b in WJ.items(): M[j]=M['Head']; MAP[j]=b; own_.setdefault(b,M[j][0]@rp[j]+M[j][1])
    A_=np.eye(3); t_=None     # a tail that stands straight out behind goes through the seat: bent up, joint by joint
    for j,a in who.C.get('bend',{}).items():
        c_,s_=np.cos(np.radians(-a)),np.sin(np.radians(-a)); Q_=np.array([[1,0,0],[0,c_,-s_],[0,s_,c_]]); L0,t0=M[own(par[j])] if t_ is None else (B_,t_); p_=L0@rp[j]+t0; B_=Q_@L0; t_=p_-B_@rp[j]; M[j]=(B_,t_); MAP[j]='Hips'
    ck={b:re.sub('_end$','',b) for b in inv}; slot['Chest+L'],slot['Chest+R']=len(idx),len(idx)+1; sk_=who.C.get('skip')
    X=[];P=[];N=[];U=[];W=[];B=[];tri=[];seen={}
    for x in me:
        if sk_ and re.search(sk_,x['mat']): continue
        eye=re.search('Eye_[LR]',x['name']+x['mat'],re.I) is not None; vp=(x['pos']@AX.T)*S; vn=x['n']@AX.T; uv=x['uv'].copy(); uv[:,1]=1-uv[:,1]
        if not eye:
            t=uv.reshape(-1,3,2); t-=np.floor(t.mean(1,keepdims=True)); uv=t.reshape(-1,2); x['fold']=(uv.min(),uv.max()); uv=np.c_[uv[:,0]*.5,uv[:,1]] if not re.search('Cheese|Chao',x['mat']) else np.c_[.5+uv[:,0]*.25,.5+uv[:,1]*.5]
            for k_,(_c,x_) in who.C.get('flat',{}).items():
                if re.search(k_,x['mat']): uv=np.tile([x_/2048+.012,.03],(len(uv),1))
            if x['mat']=='M_Jet_Chestfur_Inst': uv=np.tile([.75,.03],(len(uv),1))
        else:
            if uv[:,0].min()<-.3: uv[:,0]=uv[:,0]
            x['fold']=(uv.min(0),uv.max(0)); e0,e1=who.C.get('eyer',(.75,2.5)); uv=np.c_[.5+.5*(uv[:,0]+e0)/e1,(uv[:,1]+e0)/e1] if 'cheese' not in who.C else np.c_[.5+.25*np.clip((uv[:,0]+.5)/2,.01,.99),.5*np.clip((uv[:,1]+.5)/2,.01,.99)]
        for c in range(len(x['vi'])):
            v=x['vi'][c]; key=(x['name'],x['mat'],v,tuple(np.round(uv[c],5)),tuple(np.round(vn[c],2)))
            if key not in seen:
                w={}
                Lm=np.zeros((3,3)); tm=np.zeros(3)
                for b,q in x['infl'][v]:
                    o=own(b); to=MAP[o] if o in WJ else WF.get(MAP[o],MAP[o]); w[to]=w.get(to,0)+q; Lm+=q*M[o][0]; tm+=q*(M[o][1]+(M[o][0]@(AX@E[b])*S if b in E else 0))
                add=None
                if BIG:
                    aw={a:sum(q for b,q in x['infl'][v] if re.match(a+'(Arm|ForeArm|Hand)',own(b))) for a in('Left','Right')}; a=max(aw,key=aw.get)
                    if aw[a]>.02:
                        xs,xh=abs(rp[a+'Arm'][0]),abs(rp[a+'Hand'][0]); t=np.clip((abs(vp[v][0])-xs)/(xh-xs),0,1); c_=aw[a]*(1-(1-who.C['reach'])*t); add=(a,c_)
                        ch=w.pop('Chest',0); top=sorted(w.items(),key=lambda t:-t[1])[:2]; s=sum(q for _,q in top); r=sum(w.values()); e_=EPS*c_; top=[(b,q) for b,q in [(b,q*r/s*(1-e_)) for b,q in top]+[('Chest',ch*(1-e_)),('Chest+'+a[0],e_)] if q>1e-5]; s=sum(q for _,q in top); assert abs(s-1)<2e-3
                if not add: top=sorted(w.items(),key=lambda t:-t[1])[:4]; s=sum(q for _,q in top); sw=sum(q for _,q in x['infl'][v]); Lm/=sw; tm/=sw
                for b,q in w.items():
                    if q>.4 and b in own_: WP[b].append(Lm@vp[v]+tm)
                n=np.linalg.inv(Lm).T@vn[c]; seen[key]=len(P); P.append(Lm@vp[v]+tm); N.append(n/np.linalg.norm(n)); U.append(uv[c]); X.append(tm*0 if not add else DS[add[0]]*add[1])
                W.append([q/s for _,q in top]+[0]*(4-len(top))); B.append([slot[b] for b,_ in top]+[-1]*(4-len(top)))
            tri.append(seen[key])
        print(x['name'],'uv after folding',x['fold'])
    P,N,U,W,B,X=[np.array(a) for a in(P,N,U,W,B,X)]; tri=np.array(tri).reshape(-1,3); tri=tri[(tri[:,0]!=tri[:,1])&(tri[:,1]!=tri[:,2])&(tri[:,0]!=tri[:,2])]; want=who.C.get('tris')
    if want and want<len(tri):     # thinned: triangles only, every kept point as it was
        import kart; out=np.zeros(tri.size,'u4'); e=np.zeros(1,'f4'); n_=kart.mo.simplify_with_attributes(out,tri.astype('u4').ravel().copy(),(P+X).astype('f4'),np.c_[N,U].astype('f4'),np.array([.3,.3,.3,1.,1.],'f4'),None,target_index_count=want*3,target_error=.02,result_error=e)
        n0=len(P); tri=out[:n_].reshape(-1,3); u,ix=np.unique(tri,return_inverse=True); tri=ix.reshape(-1,3).astype(int); P,N,U,W,B,X=[a[u] for a in(P,N,U,W,B,X)]; print('  thinned to',len(tri),'triangles, points',n0,'->',len(P),'error %.4f'%e[0])
    if 'stem' in who.C: P,N,U,W,B,X,tri=stem(P,N,U,W,B,X,tri,[names[i] for i in idx]+['Chest+L','Chest+R'],slot)
    global _last
    _last=dict(U=np.array(U),T=np.array(tri).reshape(-1,3))
    return pc,r,m,dict(P=np.array(P),N=np.array(N),U=np.array(U),W=np.array(W),B=np.array(B),T=np.array(tri).reshape(-1,3),names=[names[i] for i in idx]+['Chest+L','Chest+R'],joints=apos,rest=np.array(P)+np.array(X),own=own_,chains=[[(b,own_[b],np.mean(WP[b],axis=0)) for b,_ in ch] for ch in wind.CHAINS.get(who.CH,())],plus={'Chest+'+a[0]:d/EPS for a,d in DS.items()})
STEM=(1760,0,1810,70)     # its colour's place in the sheet
def stem(P,N,U,W,B,X,tri,names,slot):
    """a neck (owner 2026-12-26: "some of them have floating heads"). The models have none, head and body only touch; with the game's animations the head lifts off. A short stem from inside the chest
    to inside the head, its lower end held by the chest, the upper one by the head, so it closes the gap in every pose"""
    main=np.array([names[b[np.argmax(w)]] for w,b in zip(W,B)]); hd=main=='Head'; tr=np.isin(main,['Chest','Spine','Waist','Neck']); tr&=(np.abs(P[:,0])<.12)&(P[:,2]>-.075); y1=P[tr&(np.abs(P[:,0])<.05)][:,1].max(); top=P[tr&(P[:,1]>y1-.02)]; z1=(top[:,2].min()+top[:,2].max())/2
    c=hd&(np.abs(P[:,0])<.05); y2=P[c][:,1].min(); low=P[c&(P[:,1]<y2+.03)]; z2=(low[:,2].min()+low[:,2].max())/2; r=who.C.get('stem_r',.042); print('  neck from',(y1,z1),'to the head at',(y2,z2),'chest top width',np.ptp(top[:,0]),np.ptp(top[:,2]))
    a=np.linspace(0,2*np.pi,13)[:-1]; n0=len(P); R_=[(y1-.035,z1,r*1.15,0.),(y1-.005,z1,r,.0),((y1+y2)/2+.005,(z1+z2)/2,r*.95,.5),(max(y2,y1)+.02,z2,r*.95,1.),(max(y2,y1)+.055,z2,r*.9,1.)]
    p_=[];n_=[];w_=[];b_=[]
    for y,z,q,t in R_:
        for x in a: p_.append([q*np.sin(x),y,z+q*np.cos(x)]); n_.append([np.sin(x),0,np.cos(x)]); w_.append([1-t,t,0,0] if 0<t<1 else [1,0,0,0]); b_.append([slot['Chest'],slot['Head'],-1,-1] if 0<t<1 else [slot['Head' if t else 'Chest'],-1,-1,-1])
    t_=[]
    for k in range(len(R_)-1):
        for i in range(12): j=(i+1)%12; u,v,s,q=n0+12*k+i,n0+12*k+j,n0+12*k+12+i,n0+12*k+12+j; t_+=[[u,v,q],[u,q,s]]
    t_=np.array(t_); P2=np.r_[P,p_]; N2=np.r_[N,n_]; f=lambda T:np.sign((np.cross(P2[T[:,1]]-P2[T[:,0]],P2[T[:,2]]-P2[T[:,0]])*N2[T].sum(1)).sum(1)).sum()
    if f(t_)*f(tri)<0: t_=t_[:,::-1]
    # the colour of the arms' skin (or of the head's fur at the back)
    global _stem
    if isinstance(who.C['stem'],tuple): _stem=who.C['stem']
    m=np.isin(main,['LeftShoulder','RightShoulder']) if who.C['stem']=='arm' else hd&(P[:,2]<P[hd][:,2].mean()-.05); bc=np.asarray(tex(who.C['body']).convert('RGB')); h,w=bc.shape[:2]; m&=U[:,0]<.5; px=bc[np.clip(U[m][:,1]*h,0,h-1).astype(int),np.clip(U[m][:,0]*2*w,0,w-1).astype(int)]; _stem=_stem or tuple(int(v*.9) for v in np.median(px,0)); print('  neck colour',_stem)
    k=len(p_); uv=np.tile([(STEM[0]+25)/2048,35/1024],(k,1)); return P2,N2,np.r_[U,uv],np.r_[W,w_],np.r_[B,b_],np.r_[X,np.zeros((k,3))],np.r_[tri,t_]
_stem=None
def tex(n): return Image.open(who.C['tex']+n)
def eye():
    c=who.C
    if 'eye' in c: return tex(c['eye']).convert('RGB')
    e=np.asarray(tex(c['eye0']).convert('RGB').resize((256,256)),int); return Image.fromarray(np.maximum(e,np.asarray(tex(c['high']).convert('RGB').resize((256,256)),int) if c['high'] else e).astype('u1'))
def atlas():
    c=who.C; bc=np.asarray(tex(c['body']).convert('RGB'),float); a_=tex(c['ao']); ao=np.asarray(a_.convert('L') if a_.mode not in('RGB','RGBA') or c['ao'][-6:]!='RO.png' else a_.convert('RGB').getchannel('B'),float)/255; e=eye(); edge=e.getpixel((3,3))
    A=Image.new('RGB',(2048,1024),edge); A.paste(Image.fromarray((bc*(.35+.65*ao[...,None])).astype('uint8')),(0,0))
    if 'cheese' in c: A.paste(e,(1024+128,128)); A.paste(tex(c['tex2']).convert('RGB').resize((512,512),Image.LANCZOS),(1024,512))
    else: A.paste((232,236,245),(1400,0,1700,70)); [A.paste(k_,(x_,0,x_+50,70)) for k_,x_ in c.get('flat',{}).values()]; e0,e1=c.get('eyer',(.75,2.5)); z_=round(1024/e1); A.paste(e.resize((z_,z_),Image.LANCZOS),(1024+int(1024*e0/e1),int(1024*e0/e1)))
    if _stem: A.paste(_stem,STEM)
    return gutter(A,_last) if c.get('gutter') else A
def gutter(A,g):
    """the sheet's unused parts take the colour of the skin beside them: Storm's red mouth lay right against his back and showed there as a speck when he was drawn small"""
    from PIL import ImageDraw
    m=Image.new('L',A.size); d=ImageDraw.Draw(m); w,h=A.size
    for t in g['T']: d.polygon([tuple(x) for x in g['U'][t]*[w,h]],fill=255,outline=255)
    k=(np.asarray(m)>0).astype(float)[...,None]; L=[(np.asarray(A,float)*k,k)]
    while min(L[-1][0].shape[:2])>1: L.append(tuple(x.reshape(x.shape[0]//2,2,x.shape[1]//2,2,-1).sum((1,3)) for x in L[-1]))
    c=L[-1][0]/np.maximum(L[-1][1],1e-9)
    for x,k in L[-2::-1]: c=np.repeat(np.repeat(c,2,0),2,1); c=np.where(k>0,x/np.maximum(k,1e-9),c)
    return Image.fromarray(np.clip(c+.5,0,255).astype('u1'))
def draw(g,A,ax=(0,1,2),h=900,sgn=1):
    P=g['P']; lo=P.min(0); hi=P.max(0); sc=h*.94/(1.25); w=int(h*1.0); im=np.full((h,w,3),60.); zb=np.full((h,w),-1e9); T=np.asarray(A,float); H,Wd=T.shape[:2]
    X=w/2+P[:,ax[0]]*sc*sgn; Y=h*.97-P[:,1]*sc; Z=P[:,ax[2]]*sgn if ax[0]==0 else P[:,ax[2]]*-sgn
    L=np.array([.3,.6,.74]); sh=.45+.6*np.clip(g['N']@(L if sgn>0 else L*[1,1,-1]),0,1)
    for a,b,c in g['T']:
        x0,x1=int(max(0,min(X[a],X[b],X[c]))),int(min(w-1,max(X[a],X[b],X[c])))+1; y0,y1=int(max(0,min(Y[a],Y[b],Y[c]))),int(min(h-1,max(Y[a],Y[b],Y[c])))+1
        den=(Y[b]-Y[c])*(X[a]-X[c])+(X[c]-X[b])*(Y[a]-Y[c])
        if abs(den)<1e-9 or x1<=x0 or y1<=y0: continue
        yy,xx=np.mgrid[y0:y1,x0:x1]; p=((Y[b]-Y[c])*(xx-X[c])+(X[c]-X[b])*(yy-Y[c]))/den; q=((Y[c]-Y[a])*(xx-X[c])+(X[a]-X[c])*(yy-Y[c]))/den; r=1-p-q
        z=p*Z[a]+q*Z[b]+r*Z[c]; ok=(p>=-1e-6)&(q>=-1e-6)&(r>=-1e-6)&(z>zb[y0:y1,x0:x1])
        if not ok.any(): continue
        uv=p[ok][:,None]*g['U'][a]+q[ok][:,None]*g['U'][b]+r[ok][:,None]*g['U'][c]; s=p[ok]*sh[a]+q[ok]*sh[b]+r[ok]*sh[c]
        im[y0:y1,x0:x1][ok]=T[(uv[:,1]%1*H).astype(int),(uv[:,0]%1*Wd).astype(int)]*s[:,None]; zb[y0:y1,x0:x1][ok]=z[ok]
    return Image.fromarray(np.clip(im,0,255).astype('uint8'))
def amy_mesh(r,m):
    p=r.payload; P=[];N=[];T=[]
    st={}
    for k in range(m[9]):
        w=struct.unpack_from('<14I',p,m[10]+56*k)
        if not w[11] or w[13] and 0: continue
        h=struct.unpack_from('<11I',p,w[5]); d=struct.unpack_from('<7I',p,w[6]); base=len(P)
        el={}
        for i in range(d[3]):
            s,o,t,c,u,q=struct.unpack_from('<HHBBBB',p,d[4]+8*i); el[u]=(w[7+s],o,t,c)
        for u,L in ((0,P),(1,N)):
            sr=struct.unpack_from('<11I',p,el[u][0])
            for v in range(w[2],w[2]+h[9]): L.append(struct.unpack_from('<3f',p,sr[6]+sr[4]*v+el[u][1]))
        ix=struct.unpack_from('<11I',p,w[10]); I=np.frombuffer(r.gpu,'<u2',h[7],ix[6]+2*w[3]).astype(int)
        if k==0: print('first seg: decl',el,'index range',I.min(),I.max(),'first vertex',w[2],'count',h[9],'bones',struct.unpack_from('<8i',p,w[12]),'weights',struct.unpack_from('<8f',p,w[11]))
        T.append((I-(I.min()) )+base)
    return dict(P=np.array(P),N=np.array(N),U=np.zeros((len(P),2)),T=np.concatenate(T).reshape(-1,3))
if __name__=='__main__':
    pc,r,m,g=fit(); A=atlas(); A.save(who.O+'atlas.png'); c=dict(g,P=g['rest']); print('box',c['P'].min(0),c['P'].max(0),'points',len(c['P']),'triangles',len(c['T']))
    W=Image.new('RGB',(2000,700)); c['P']=(c['P']-[0,0,0])*.93
    for k,(ax,sg) in enumerate((((0,1,2),1),((2,1,0),1),((0,1,2),-1))): W.paste(draw(c,A,ax,700,sg),(k*560-(70 if k else 0),0))
    c['P']=(g['rest']-[0,g['joints'][MAP['Head']][1]+who.C.get('face',0)-.12,0])*2.2; W.paste(draw(c,A,h=440),(1560,0)); W.save(sys.argv[1])
