import sys,re,struct; sys.path[:0]=['tools','out/tmp/rouge']
import numpy as np
from PIL import Image
from rig import amy,rouge
LID={'1':5.6,'2':6.4,'3':6.0}; S=0.0085; HAND=1.17; ARM=1.1
D='/path/to/your/models/Rouge the Bat/'
AX=np.array([[1,0,0],[0,0,1],[0,-1,0]],float)  # their Z up, facing -Y -> Y up, facing +Z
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
def fit(f='SK_Rouge'):
    pc,r,m,sk,names,bl=amy(); _,idx,ib=bl[0]
    apos={names[i]:np.linalg.inv(ib[k].T)[:3,3] for k,i in enumerate(idx)}; slot={names[i]:k for k,i in enumerate(idx)}
    par,inv,me=rouge(f); rp={n:AX@np.linalg.inv(x)[:3,3]*S for n,x in inv.items()}
    M={}
    for j,a in MAP.items():
        c=CHILD.get(j); L=np.eye(3)
        k=HAND if 'Hand' in j else ARM if re.search('Arm',j) else 1.0
        if c:
            d=rp[c]-rp[j]; e=apos[MAP[c]]-apos[a]; u=d/np.linalg.norm(d); st=np.linalg.norm(e)/np.linalg.norm(d)
            if j.endswith('Hand') or j.endswith('Foot'): st=k
            L=rot(d,e)@(k*np.eye(3)+(st-k)*np.outer(u,u))
        elif 'Hand' in j:  # a finger's last bone: as the one before
            L=M[j[:-1]+'2'][0]*1.0
        M[j]=(L,apos[a]-L@rp[j])
    # the source pose has the eyes shut: the upper lid's edge bones (and lashes) slid up over the eyeball
    ev=np.concatenate([x['pos'] for x in me if 'Eye_' in x['name']]); E={}
    def front(x,z): d=((ev[:,0]-x)**2+(ev[:,2]-z)**2); i=np.argsort(d)[:4]; w=1/(d[i]+.05); return (ev[i,1]*w).sum()/w.sum()
    for b in inv:
        if re.match('EyelidA_',b):
            q=np.linalg.inv(inv[b])[:3,3]; up=LID[b[9]]; x2=q[0]*(1-.05*(b[9]=='3')); E[b]=np.array([x2-q[0],front(x2,q[2]+up)-front(q[0],q[2]),up])
    for b in inv:
        if b.startswith('Eyelash_'): E[b]=E[par[b]]
    def own(n):
        while n not in MAP: n=par[n]
        return n
    P=[];N=[];U=[];W=[];B=[];tri=[];seen={}
    for x in me:
        eye='Eye_' in x['name']; vp=(x['pos']@AX.T)*S; vn=x['n']@AX.T; uv=x['uv'].copy(); uv[:,1]=1-uv[:,1]
        if not eye:
            t=uv.reshape(-1,3,2); t-=np.floor(t.mean(1,keepdims=True)); uv=t.reshape(-1,2); x['fold']=(uv.min(),uv.max()); uv=np.c_[uv[:,0]*.5,uv[:,1]]
        else:
            if uv[:,0].min()<-.3: uv[:,0]=uv[:,0]
            x['fold']=(uv.min(0),uv.max(0)); uv=np.c_[.5+.5*(uv[:,0]+.75)/2.5,(uv[:,1]+.75)/2.5]
        for c in range(len(x['vi'])):
            v=x['vi'][c]; key=(x['name'],v,tuple(np.round(uv[c],5)),tuple(np.round(vn[c],2)))
            if key not in seen:
                w={}
                Lm=np.zeros((3,3)); tm=np.zeros(3)
                for b,q in x['infl'][v]:
                    o=own(b); w[MAP[o]]=w.get(MAP[o],0)+q; Lm+=q*M[o][0]; tm+=q*(M[o][1]+(M[o][0]@(AX@E[b])*S if b in E else 0))
                top=sorted(w.items(),key=lambda t:-t[1])[:4]; s=sum(q for _,q in top); sw=sum(q for _,q in x['infl'][v]); Lm/=sw; tm/=sw
                n=np.linalg.inv(Lm).T@vn[c]; seen[key]=len(P); P.append(Lm@vp[v]+tm); N.append(n/np.linalg.norm(n)); U.append(uv[c])
                W.append([q/s for _,q in top]+[0]*(4-len(top))); B.append([slot[b] for b,_ in top]+[-1]*(4-len(top)))
            tri.append(seen[key])
        print(x['name'],'uv after folding',x['fold'])
    return pc,r,m,dict(P=np.array(P),N=np.array(N),U=np.array(U),W=np.array(W),B=np.array(B),T=np.array(tri).reshape(-1,3),names=[names[i] for i in idx],joints=apos)
def atlas():
    bc=np.asarray(Image.open(D+'T_Rouge_body_L_Bc.png').convert('RGB'),float); ao=np.asarray(Image.open(D+'T_Rouge_body_L_O.png').convert('L'),float)/255
    A=Image.new('RGB',(2048,1024),(205,205,205)); A.paste(Image.fromarray((bc*(.35+.65*ao[...,None])).astype('uint8')),(0,0))
    e=Image.open(D+'T_Rouge_eye_Bc_Composite.png').convert('RGB').resize((410,410),Image.LANCZOS); A.paste(e,(1024+307,307)); return A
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
    pc,r,m,g=fit(); A=atlas(); A.save('out/tmp/rouge/atlas.png')
    c=dict(g); c['P']=(g['P']-[0,.62,0])*2.6; W=Image.new('RGB',(1800,900)); W.paste(draw(c,A),(0,0)); W.paste(draw(c,A,(2,1,0)),(900,0)); W.save('/private/tmp/claude-501/s/063511418000/scratchpad/face.png')
