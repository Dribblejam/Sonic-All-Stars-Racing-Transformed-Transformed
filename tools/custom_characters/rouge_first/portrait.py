"""Rouge's menu pictures, drawn from the owner's own model (test only; nothing here is committed)."""
import sys,re; sys.path[:0]=['tools','out/tmp/rouge']
import numpy as np; from PIL import Image,ImageFilter
import fit as F
def R(ax,deg):
    a=np.radians(deg); c,s=np.cos(a),np.sin(a); return {'x':np.array([[1,0,0],[0,c,-s],[0,s,c]]),'y':np.array([[c,0,s],[0,1,0],[-s,0,c]]),'z':np.array([[c,-s,0],[s,c,0],[0,0,1]])}[ax]
def pose(g):
    """Skinned to a standing pose: {bone: rotation about its own joint}, children follow."""
    J=g['joints']; par={}
    ch=[('Hips','Waist'),('Waist','Chest'),('Chest','Neck'),('Neck','Head')]
    for a in('Left','Right'):
        ch+=[('Chest',a+'Collar'),(a+'Collar',a+'Shoulder'),(a+'Shoulder',a+'Elbow'),(a+'Elbow',a+'Hand'),('Hips',a+'Thigh'),(a+'Thigh',a+'Knee'),(a+'Knee',a+'Foot'),(a+'Foot',a+'Ball')]
        for f in('Thumb','Index','Middle','Ring','Little'):
            ch+=[(a+'Hand',a+f+'_01'),(a+f+'_01',a+f+'_02'),(a+f+'_02',a+f+'_03')]
    # the left arm (picture's right) on her hip, the other relaxed; weight on one leg
    def aim(j,c,d): v=J[c]-J[j]; return F.rot(v,np.array(d,float))
    A={'LeftShoulder':aim('LeftShoulder','LeftElbow',[.52,-.85,-.05]),'RightShoulder':aim('RightShoulder','RightElbow',[-.52,-.85,-.05]),'Head':R('y',-10)@R('z',5),'Chest':R('z',-3),'Hips':R('z',3)}
    glob={'LeftElbow':aim('LeftElbow','LeftHand',[.38,-.80,.45]),'RightElbow':aim('RightElbow','RightHand',[-.38,-.80,.45])}
    M={}
    def go(b,L,t):
        r=A.get(b,np.eye(3)); L2=glob[b] if b in glob else L@r if b not in('LeftShoulder','RightShoulder') else r; t2=t+L@J[b]-L2@J[b]; M[b]=(L2,t2)
        for p,c in ch:
            if p==b and c in J: go(c,L2,t2)
    go('Hips',np.eye(3),np.zeros(3))
    n=g['names']; V=np.zeros_like(g['P']); N=np.zeros_like(g['N'])
    for k in range(4):
        for b in np.unique(g['B'][:,k]):
            if b<0: continue
            m=g['B'][:,k]==b; L,t=M.get(n[b],(np.eye(3),np.zeros(3))); w=g['W'][m,k][:,None]; V[m]+=w*(g['P'][m]@L.T+t); N[m]+=w*(g['N'][m]@L.T)
    return V,N/np.maximum(np.linalg.norm(N,axis=1,keepdims=True),1e-9),M
def render(P,N,U,T,tex,cam,w,h,c,sc,ss=2):
    """Orthographic-ish picture: cam rotation, centre c (after it), sc pixels per metre; RGBA."""
    W,H=w*ss,h*ss; sc=sc*ss; Q=P@cam.T; M=N@cam.T; persp=1/(1-(Q[:,2]-c[2])*.18); X=W/2+(Q[:,0]-c[0])*sc*persp; Y=H/2-(Q[:,1]-c[1])*sc*persp; Z=Q[:,2]
    im=np.zeros((H,W,3)); al=np.zeros((H,W)); zb=np.full((H,W),-1e9); th,tw=tex.shape[:2]
    L1=np.array([-.45,.55,.70]); L1/=np.linalg.norm(L1); L2=np.array([.9,.2,-.25]); L2/=np.linalg.norm(L2); H1=L1+[0,0,1]; H1/=np.linalg.norm(H1)
    for a,b,d in T:
        x0,x1=int(max(0,min(X[a],X[b],X[d]))),int(min(W-1,max(X[a],X[b],X[d])))+1; y0,y1=int(max(0,min(Y[a],Y[b],Y[d]))),int(min(H-1,max(Y[a],Y[b],Y[d])))+1
        den=(Y[b]-Y[d])*(X[a]-X[d])+(X[d]-X[b])*(Y[a]-Y[d])
        if abs(den)<1e-9 or x1<=x0 or y1<=y0: continue
        yy,xx=np.mgrid[y0:y1,x0:x1]; p=((Y[b]-Y[d])*(xx-X[d])+(X[d]-X[b])*(yy-Y[d]))/den; q=((Y[d]-Y[a])*(xx-X[d])+(X[a]-X[d])*(yy-Y[d]))/den; r=1-p-q; z=p*Z[a]+q*Z[b]+r*Z[d]
        ok=(p>=-1e-6)&(q>=-1e-6)&(r>=-1e-6)&(z>zb[y0:y1,x0:x1])
        if not ok.any(): continue
        g3=lambda A:p[ok][:,None]*A[a]+q[ok][:,None]*A[b]+r[ok][:,None]*A[d]; n=g3(M); n/=np.maximum(np.linalg.norm(n,axis=1,keepdims=True),1e-9); n=np.where(n[:,2:]<0,-n*[1,1,1],n); uv=g3(U)
        t=tex[np.clip((uv[:,1]%1*th).astype(int),0,th-1),np.clip((uv[:,0]%1*tw).astype(int),0,tw-1)]
        k=.60+.60*np.clip(n@L1,0,1)+.10*n[:,1]; rim=np.clip(1-n[:,2],0,1)**3*.35*np.clip(n@L2+.35,0,1); sp=np.clip(n@H1,0,1)**40*.18
        im[y0:y1,x0:x1][ok]=t*k[:,None]+(rim+sp)[:,None]; al[y0:y1,x0:x1][ok]=1; zb[y0:y1,x0:x1][ok]=z[ok]
    f=np.dstack([np.clip(im,0,1),al]).reshape(h,ss,w,ss,4).mean((1,3)); f[...,:3]=np.where(f[...,3:]>0,f[...,:3]/np.maximum(f[...,3:],1e-6),0)
    return Image.fromarray((np.clip(f,0,1)*255).astype('uint8'),'RGBA')
def make():
    import pickle,os
    c='out/tmp/rouge/fit.pkl'
    if not os.path.exists(c): pickle.dump({k:v for k,v in F.fit()[3].items()},open(c,'wb'))
    g=pickle.load(open(c,'rb')); tex=np.asarray(Image.open('out/tmp/rouge/atlas.png').convert('RGB'),float)/255; P,N,M=pose(g); cam=R('x',4)@R('y',18)
    Q=P@cam.T; head=np.array([M['Head'][0]@g['joints']['Head']+M['Head'][1]])@cam.T; lo,hi=Q.min(0),Q.max(0); print('box',lo,hi,'head joint',head)
    full=render(P,N,g['U'],g['T'],tex,cam,1000,1360,(lo+hi)/2*[1,1,1],1360*.95/(hi[1]-lo[1])); full.save('out/tmp/rouge/full.png')
    face=render(P,N,g['U'],g['T'],tex,cam,1000,1000,head[0]+[0,.13,0],700/.62); face.save('out/tmp/rouge/face.png')
    hb=[i for i,n in enumerate(g['names']) if n=='Head'][0]; hw=(g['W']*(g['B']==hb)).sum(1)>.5; T=g['T'][hw[g['T']].all(1)]
    hd=render(P,N,g['U'],T,tex,R('x',4),1000,1000,head[0]+[0,.13,0],1000/.62); hd.save('out/tmp/rouge/head.png')
if __name__=='__main__':
    make(); W=Image.new('RGB',(1400,900),(90,110,130)); 
    for f,x in(('full',0),('face',690)): i=Image.open('out/tmp/rouge/%s.png'%f); i.thumbnail((690,890)); W.paste(i,(x,0),i)
    W.save('/private/tmp/claude-501/s/063511418000/scratchpad/p.png')
