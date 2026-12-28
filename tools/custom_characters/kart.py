"""Rouge's kart (the owner's CrossWorlds files) in Amy's car / boat / plane / transform models (test only; nothing here is committed)."""
import sys,re,struct,os; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, meshoptimizer as mo
from PIL import Image
import vita_convert as vc, pc_model, gltf, who
S,UP,TIRE=who.C['S'],who.C['UP'],who.C['TIRE']      # the kart's wheelbase = Amy's; its wheel centres raised to hers; the tyres near her radius (0.28): they must reach the road
MB=gltf.B
import ctypes as _c, importlib
_L=importlib.import_module('meshoptimizer.simplifier').lib.meshopt_simplifyWithAttributes   # the wrapper declares no argument types
_L.restype=_c.c_size_t; _L.argtypes=[_c.c_void_p,_c.c_void_p,_c.c_size_t,_c.c_void_p,_c.c_size_t,_c.c_size_t,_c.c_void_p,_c.c_size_t,_c.c_void_p,_c.c_size_t,_c.c_void_p,_c.c_size_t,_c.c_float,_c.c_uint,_c.c_void_p]
PAINTS=who.C['paint']; SHEET=who.C['sheet']   # the materials' own paints (linear); name: (texture base, place in the 2048 x 2048 sheet)
lin=lambda a:np.where(a<=.04045,a/12.92,((a+.055)/1.055)**2.4); srgb=lambda a:np.where(a<=.0031308,a*12.92,1.055*np.clip(a,1e-9,None)**(1/2.4)-.055)
TINT=who.C['tint']
RED=5.; FIN=.45              # the red lenses (map 0.05 linear; the tail lamps are driven brighter in the game) and the fins' painted teal (not in the glow map; the owner's render shows them bright)
GLOW='amylod_mainbody_diff'  # the brake-light material's picture: ours in its place
def glow(k,size=None):
    """A part's light, linear: (the glow map tinted, where it is lit)"""
    if k=='Anim': a=lin(np.asarray(Image.open(MB+SHEET[k][0]+'_E.png').convert('RGB').resize(size or (512,512))).astype(float)/255); return a,np.ones(a.shape[:2],bool),np.zeros(a.shape[:2],bool)
    f=MB+SHEET[k][0]; g=lambda s:lin(np.asarray((lambda i:i.resize(size,Image.LANCZOS) if size else i)(Image.open(f+'_%s.png'%s).convert('RGB'))).astype(float)/255)
    if not os.path.exists(f+'_E.png'): b=g('BC')*0; return b,b[...,0]>0,b[...,0]>0     # (Blaze's tyres have no lights)
    e=g('E'); lit=e.max(2)>.02
    if k in TINT: e=e*TINT[k]
    if k=='Rear':
        red=(e[...,0]>who.C.get('red',4)*e[...,1])[...,None]; e=np.where(red,np.clip(e*RED,0,1),e)
        b=g('BC'); fin=(b[...,2]>.12)&(b[...,0]<.35*b[...,2])&(who.CH=='rou'); e=np.where((fin&~lit)[...,None],b*FIN,e); lit=lit|fin
    return e,lit,(red[...,0]&(e[...,0]>.02) if k=='Rear' else lit&False)
def sheet():
    A=np.zeros((2048,2048,3)); G=np.zeros((2048,2048,3)); L=np.zeros((2048,2048,3))
    for k,(f,(x,y,w,h)) in SHEET.items():
        if k=='Anim': e,_a,_b=glow(k,(w,h)); L[y:y+h,x:x+w]=srgb(e); A[y:y+h,x:x+w]=srgb(e); continue
        C1,C2,C3=who.C['tyre'] if k=='Tire' and 'tyre' in who.C else PAINTS
        if k in('Flight','Aqua') and 'unit_paint' in who.C: C1,C2,C3=who.C['unit_paint']
        g=lambda s:np.asarray(Image.open(MB+f+'_%s.png'%s).convert('RGB').resize((w,h),Image.LANCZOS)).astype(float)/255
        bc,m=lin(g('BC')),g('MRO'); i=g('ID') if os.path.exists(MB+f+'_ID.png') else bc*0; t=i.sum(2,keepdims=True); i=i/np.maximum(t,1)
        paint=i[...,:1]*C1+i[...,1:2]*C2+i[...,2:]*C3+np.clip(1-t,0,1)
        c=bc*paint
        if k in LIT: e,m_,_x=glow(k,(w,h)); L[y:y+h,x:x+w]=srgb(np.clip(e,0,1)); c=np.where(m_[...,None],np.maximum(c*(k!='Front' and k!='Tire'),e),c)
        elif os.path.exists(MB+f+'_E.png') and not who.C.get('stock'): c=np.maximum(c,lin(g('E')))
        A[y:y+h,x:x+w]=srgb(np.clip(c*(0.6+0.4*m[...,2:]),0,1))
        gloss=1-m[...,1]; G[y:y+h,x:x+w]=np.stack([gloss*.8,np.full_like(gloss,.19),gloss**2*(.12+.3*np.clip(t[...,0],0,1))],2)
    f=lambda a:Image.fromarray((np.clip(a,0,1)*255).astype('u1')); return f(A),f(G),f(L)
LIT=('Front','Rear','Tire','Flight','Anim')
def slim(P,N,U,T,want):
    v,ix=np.unique(np.c_[P,N,U].astype('f4').round(5),axis=0,return_inverse=True); T=ix.ravel()[T].astype('u4'); v=np.ascontiguousarray(v)
    if want<len(T):
        out=np.zeros(T.size,'u4'); e=np.zeros(1,'f4'); n=mo.simplify_with_attributes(out,T.ravel().copy(),np.ascontiguousarray(v[:,:3]),np.ascontiguousarray(v[:,3:8]),np.array([.35,.35,.35,.6,.6],'f4'),None,target_index_count=want*3,target_error=.05,result_error=e)
        T=out[:n].reshape(-1,3)
    u,ix=np.unique(T,return_inverse=True); v=v[u]; return v[:,:3].astype(float),v[:,3:6].astype(float),v[:,6:].astype(float),ix.reshape(-1,3)
_p=None
def parts():
    """{name: [P (model space, on Amy's wheelbase), N, UV in the sheet, T]}"""
    global _p
    if _p: return _p
    raw={}
    src=gltf.load(who.C['kart'])
    if 'units' in who.C: f_=.904/S; src=[g for g in src if 'Unit' not in g[0]]+[(n,P*f_+[0,(.032-UP)/S,0],N,U,T) for n,P,N,U,T in gltf.load(who.T[who.C['units']]['kart']) if 'Unit' in n]     # flight and water units at Rouge's size and place
    hy,hz=who.C['handle']
    for n,P,N,U,T in src:
        if who.C['name'] in n or 'Cheese' in n: continue
        n=n.replace('UVAnim3','Anim').replace('glass','Glass')
        key=next(k for k in ('Anim','Glass','Engraving','Front','Rear','Side','Cockpit','Flight','Aqua','Tire') if k in n)
        f=np.floor(U[T].mean(1)); P,N,U=P[T].reshape(-1,3),N[T].reshape(-1,3),(U[T]-f[:,None]).reshape(-1,2); T=np.arange(len(P)).reshape(-1,3)
        lit=np.zeros(len(T),bool); lens=lit
        if key in LIT:     # triangles that lie in the glow map's lit areas
            _x,m,m2=glow(key); hh,ww=m.shape; q=U[T]; w_=np.array([[1,1,1],[4,1,1],[1,4,1],[1,1,4]],float); w_/=w_.sum(1,keepdims=True); s=np.einsum('kc,tcx->tkx',w_,q); ix_=(np.clip((s[...,1]*hh).astype(int),0,hh-1),np.clip((s[...,0]*ww).astype(int),0,ww-1)); lens=m2[ix_].sum(1)>=3; lit=(m[ix_].sum(1)>=3)&~lens
        if key!='Glass': x,y,w,h=SHEET[key][1]; U=np.clip(U,.002,.998)*[w/2048,h/2048]+[x/2048,y/2048]
        else: U=U*0+.5
        if key=='Tire':
            I=P[T].mean(1)
            for a,sx in (('L',1),('R',-1)):
                for b,sz in (('F',1),('R',-1)):
                    c=(I[:,0]*sx>0)&(I[:,2]*sz>0)
                    for m,g in ((~lit,''),(lit,'Glow')):
                        if (c&m).any(): raw['Tire'+b+a+g]=[(P,N,U,T[c&m])]
            continue
        if key=='Cockpit':
            I=gltf.islands(P,T); hw=np.zeros(len(T),bool)
            for k in np.unique(I):
                q=P[T[I==k]].reshape(-1,3); m=(q.min(0)+q.max(0))/2
                if abs(m[0])<.02 and abs(m[1]-hy)<.03 and abs(m[2]-hz)<.03 and q.max(0)[2]-q.min(0)[2]<.22: hw|=I==k
            if hw.any(): raw.setdefault('Handle',[]).append((P,N,U,T[hw]))
            T=T[~hw]
        if lens.any(): raw.setdefault('LensGlow',[]).append((P,N,U,T[lens]))
        if lit.any(): raw.setdefault(key+'Glow',[]).append((P,N,U,T[lit]))
        if key in LIT: T=T[~lit&~lens]
        raw.setdefault(key,[]).append((P,N,U,T))
    # the headlights' clear covers go: Amy's windscreen glass, much darker than the kart's (opacity 0.2), hid the lamps behind them
    L=[]
    for P,N,U,T in raw.get('Glass',[]): L.append((P,N,U,T[P[T].mean(1)[:,2]<.8]))
    raw['Glass']=L
    raw={k:[g for g in v if len(g[3])] for k,v in raw.items()}; raw={k:v for k,v in raw.items() if v}
    want={'Front':3000,'Rear':3800,'Side':1300,'Engraving':900,'Cockpit':3200,'Flight':3400,'Aqua':4800,'Glass':414,**who.C.get('want',{})}; _p={}
    for k,L in raw.items():
        P=np.concatenate([a[0] for a in L]); N=np.concatenate([a[1] for a in L]); U=np.concatenate([a[2] for a in L]); o=np.cumsum([0]+[len(a[0]) for a in L]); T=np.concatenate([a[3]+o[i] for i,a in enumerate(L)])
        q=slim(P,N,U,T,10**9 if k.endswith('Glow') or k[:4] in('Tire','Hand') else want.get(k,700))     # (the lit pieces whole: thinned, the fins' two sides crossed; the wheels whole too: at 700 triangles their outline had straight runs of up to 30 degrees, owner 2026-12-26)
        print('  kart part %-8s %5d -> %5d triangles, %5d points'%(k,len(T),len(q[3]),len(q[0]))); _p[k]=[q[0]*S+[0,UP,0],q[1],q[2],q[3]]
    return _p
def skel(pc,h):
    r=next(x for x in pc if x.type==vc.SKELETON_TYPE and x.name_hash==h); n=[b.decode() for b in pc_model.bone_names(r)]; w=struct.unpack_from('<24I',r.payload,0)
    return n,np.frombuffer(r.payload,'<f4',16*len(n),w[8]).reshape(-1,4,4).astype(float)
join=lambda *L:[np.concatenate([a[0] for a in L]),np.concatenate([a[1] for a in L]),np.concatenate([a[2] for a in L]),np.concatenate([a[3]+o for a,o in zip(L,np.cumsum([0]+[len(a[0]) for a in L]))])]
WH={'FL':'TireFL','FR':'TireFR','RL':'TireRL','RR':'TireRR'}
WING={('L','F'):'LF_Wing',('R','F'):'RF_Wing',('L','R'):'LB_Wing',('R','R'):'RB_Wing'}; ARCH={('L','F'):'ArchCover_FL',('R','F'):'ArchCover_FR',('L','R'):'ArchCover_RL',('R','R'):'ArchCover_RR'}
def quarters(g):
    """A part's loose pieces shared out to the four corners of the car (by each piece's middle)"""
    P,N,U,T=g; I=gltf.islands(P,T); side=np.zeros(len(T),int)
    for k in np.unique(I): q=P[T[I==k]].reshape(-1,3); c=(q.min(0)+q.max(0))/2; side[I==k]=(c[0]<0)+2*(c[2]<KZ)
    o={}
    for k in range(4):
        t=T[side==k]; u,ix=np.unique(t,return_inverse=True); o[('LR'[k&1],'FR'[k>>1])]=[P[u],N[u],U[u],ix.reshape(-1,3)]
    return o
KZ=-0.03   # between the front and the rear units
def build(pc):
    END=np.load('out/tmp/cc/trans_end.npz'); en=[x.replace('Rou','Amy') for x in END['names'].tolist()]
    K=parts(); PAINT=0x80c79c27; GLASS=0x92f28c35; LAMP=0xf15e6093; UNLIT=(0xdae021df,0x5cd8ef57); SPARE=0x8ec70119
    # two glowing materials: Amy's brake lights (the game finds them by name and colours them - red braking, white reversing) for the tail lenses, and a
    # copy under another name, that the game leaves alone, for every other light
    OLD,NEW=b'brakelights_amy',b'glowlights__amy'; full=b'materials/vehicles/amy/%s.dae:%s.material'; assert vc.fnv1((full%(OLD,OLD)).decode())==LAMP; GLOWM=vc.fnv1((full%(NEW,NEW)).decode())
    body=join(*[K[q] for q in('Front','Rear','Side','Engraving','Cockpit') if q in K])
    D={r.name_hash:r for r in pc if r.type==vc.CBDESC_TYPE}     # Amy's brake-light material adds her red at grazing angles: off
    for ri,r in enumerate(pc):
        if r.type==vc.MATERIAL_TYPE and r.name_hash==LAMP: pc[ri]=pc_model.scale_constants(r,D,{'gFresnelColour':{0:0,1:0,2:0},'gFresnelParams':{1:0}}); assert pc[ri].payload!=r.payload; base=pc[ri]
    q=bytearray(base.payload.replace(OLD,NEW)); struct.pack_into('<I',q,0,GLOWM); c=vc.Resource(base.type,base.version,base.header,bytes(q),base.fixups,base.gpu); c=pc_model.scale_constants(c,D,{'gColourMul':{0:2.5,1:2.5,2:2.5},'gColourAdd':{3:('=',.2)}}); pc.append(c)
    for ri,r in enumerate(pc):
        kind=re.search(rb'se_entity_amy(car|boat|plane|transform_meshes)\.model',r.payload) if r.type==vc.MODEL_TYPE else None
        if not kind: continue
        kind=kind.group(1).decode()[:5]; p=bytearray(r.payload); gpu=bytearray(r.gpu); m=struct.unpack_from('<24I',p,struct.unpack_from('<I',p,12)[0])
        
        for o,i in r.fixups:     # the boat / plane: Amy's brake-light material in place of her unlit one
            if i>>4==vc.MATERIAL_TYPE and struct.unpack_from('<I',p,o)[0] in UNLIT: struct.pack_into('<I',p,o,LAMP)
            if i>>4==vc.MATERIAL_TYPE and struct.unpack_from('<I',p,o)[0]==SPARE: struct.pack_into('<I',p,o,GLOWM)
        ml=[struct.unpack_from('<I',p,o)[0] for o,i in sorted(r.fixups) if i>>4==vc.MATERIAL_TYPE]; lamp,brake=ml.index(GLOWM),ml.index(LAMP); bn,M=skel(pc,next(struct.unpack_from('<I',p,o)[0] for o,i in r.fixups if i>>4==vc.SKELETON_TYPE))
        segs=[list(struct.unpack_from('<14I',p,m[10]+56*k)) for k in range(m[9])]; o=m[11]; cmd={}; vis=None
        while True:
            t,z=struct.unpack_from('<HH',p,o)
            if t==2: break
            if t==10: vis=o
            if t==1: cmd[struct.unpack_from('<H',p,o+4)[0]]=(o,vis)
            o+=z
        bone=lambda k:struct.unpack_from('<H',p,cmd[k][0]+6)[0]
        steer=next(k for k in range(m[9]) if 'Steering' in bn[bone(k)]); model=segs[steer]     # Amy's cockpit paint: the vertex layout everything here takes
        assert ml[model[1]]==PAINT,'%08x'%ml[model[1]]
        jobs=[]; used=set()
        def pick(cond,what):
            c=[k for k in range(m[9]) if k not in used and cond(k)]; k=max(c,key=lambda k:struct.unpack_from('<11I',p,segs[k][5])[7]) if c else None
            assert c,(kind,what); used.add(k); return k
        isbody=lambda k:bn[bone(k)]=='SE_LOCATOR_VehicleBody'
        jobs.append((steer,'handle',None)); used.add(steer)
        g=pick(lambda k:isbody(k) and ml[segs[k][1]]==GLASS,'glass') if 'Glass' in K else None; g is None or jobs.append((g,'glass',K['Glass']))
        b=pick(lambda k:isbody(k) and ml[segs[k][1]]==PAINT,'body'); rot={}
        if kind=='boat': import rotor; rot,still=rotor.split(K['Aqua'],gltf.islands)
        jobs.append((b,'body',join(body,*({'boat':[still] if rot else [],'plane':[K['Flight']]}.get(kind,[])))))
        if kind in('car','trans'):
            for a,(q,z) in WH.items() if 0 else [(a,(q,None)) for a,q in WH.items()]:
                pat={'car':'Wheel'+a+'$','trans':'Strutl?_'+{'RL':'BL','RR':'BR'}.get(a,a)+'$'}[kind]; jobs.append((pick(lambda k:re.search(pat,bn[bone(k)]) is not None,q),'tyre',K[q]))
        ends_at={}
        for x,g in rot.items():     # each rotor on its own turning bone (a spare piece given to that bone, always shown as the body is)
            x0=x.replace('SHIELD_LOC','SHIELD_LOC'); bi=[i for i,q in enumerate(bn) if q.lower()==x0.lower()][0]; k=pick(lambda k:True,'rotor'); vb_=cmd[b][1]; p[cmd[k][1]:cmd[k][1]+16]=p[vb_:vb_+16]; struct.pack_into('<H',p,cmd[k][1]+4,bi); struct.pack_into('<H',p,cmd[k][0]+6,bi)
            jobs.append((k,'rotor',g)); ends_at[k]=rotor.places()[x]
        if kind=='trans':     # flight units on Amy's unfolding wings, water units on her arch covers: in place on the animation's last frame
            assert [x.lower() for x in en]==[x.lower() for x in bn],[(a,b) for a,b in zip(en,bn) if a!=b][:5]
            for part,bones,end in (('Flight',WING,'plane'),('Aqua',ARCH,'boat')):
                for c,g in quarters(join(K['Flight'],K['FlightGlow']) if part=='Flight' else K[part]).items(): k=pick(lambda k:bn[bone(k)]=='LOCATOR_'+bones[c],part+c[0]+c[1]); jobs.append((k,part+'_'+c[0]+c[1],g)); ends_at[k]=END[end][bone(k)]
        # the lights: spare pieces on their part's own bone, shown when it is
        def light(host,g,what):
            k=pick(lambda k:True,what); a_,b_=cmd[k][1],cmd[host][1]; p[a_:a_+16]=p[b_:b_+16]; struct.pack_into('<H',p,cmd[k][0]+6,bone(host)); jobs.append((k,what,g))
        light(b,join(*[K[q] for q in('FrontGlow','RearGlow','SideGlow','AnimGlow') if q in K],*([K['FlightGlow']] if kind=='plane' else [])),'lamps')
        if 'LensGlow' in K: light(b,K['LensGlow'],'brake')
        if kind in('car','trans'):
            for k,what,g in list(jobs):
                if what=='tyre' and next(q for q in WH.values() if K[q] is g)+'Glow' in K: q=next(q for q in WH.values() if K[q] is g); light(k,K[q+'Glow'],'ring')
        # Amy's steering wheel: the kart's takes its place (its own vertices: the box on that bone)
        vb=struct.unpack_from('<11I',p,model[7]); old=np.frombuffer(bytes(gpu),'<f4',vb[3]*3,vb[6]).reshape(-1,3); x=struct.unpack_from('<11I',p,model[10])
        ends=[s[3] for s in segs if s[3]>model[3]]; ix=np.frombuffer(bytes(gpu),'<u2',min(ends or [x[3]])-model[3],x[6]+2*model[3]); q=old[ix.astype(int)+model[2]]; lo,hi=q.min(0),q.max(0)
        VP,VN,VU,IX=[],[],[],[]; nv=ni=0; newseg={}
        for k,what,g in jobs:
            if what=='handle':
                P,N,U,T=K['Handle']; c=(P.min(0)+P.max(0))/2; f=(hi-lo)[0]/(P.max(0)-P.min(0))[0]; P=(P-c)*f+(lo+hi)/2+[0,0,.0]
            else:
                P,N,U,T=g; I=np.linalg.inv(ends_at.get(k,M[bone(k)])); 
                if what=='ring': g0=K[next(q for q in WH.values() if K[q+'Glow'] is g)][0]; g0=np.concatenate([g0,P])
                elif what=='tyre': q_=next(q for q in WH.values() if K[q] is g)+'Glow'; g0=np.concatenate([P,K[q_][0]]) if q_ in K else P
                if what in('tyre','ring'): c=(g0.min(0)+g0.max(0))/2; P=(P-c)*[1,TIRE,TIRE]+c; g0=(g0-c)*[1,TIRE,TIRE]+c; g0=(np.c_[g0,np.ones(len(g0))]@I)[:,:3]
                P=(np.c_[P,np.ones(len(P))]@I)[:,:3]; N=N@(np.linalg.inv(I[:3,:3]).T if k in ends_at else I[:3,:3])
                if what in('tyre','ring'): c=(g0.min(0)+g0.max(0))/2; P=P-[0,c[1],c[2]] if kind=='car' or abs(c[1])<.15 else P   # centred on the axle
            N=N/np.maximum(np.linalg.norm(N,axis=1,keepdims=True),1e-9); newseg[k]=(nv,ni,len(P),T.size,P.min(0),P.max(0),what); VP.append(P);VN.append(N);VU.append(U);IX.append(T.ravel()); nv+=len(P); ni+=T.size
        def put(b):
            gpu.extend(bytes(-len(gpu)%16)); o=len(gpu); gpu.extend(b); return o
        P,N,U=np.concatenate(VP),np.concatenate(VN),np.concatenate(VU); col=np.zeros(nv,dtype=[('c','4u1'),('u','<f2',2)]); col['c']=255; col['u']=U
        for ptr,b in ((model[7],P.astype('<f4').tobytes()),(model[8],np.c_[N,np.ones(nv)].astype('<f2').tobytes()),(model[9],col.tobytes())):
            assert len(b)==nv*struct.unpack_from('<11I',p,ptr)[4]; struct.pack_into('<I',p,ptr+12,nv); struct.pack_into('<I',p,ptr+24,put(b))
        # index buffer: three zeros (the pieces no longer drawn), then ours
        ibuf=np.concatenate([np.zeros(6,'<u2')]+[i.astype('<u2') for i in IX]); assert max(i.max() for i in IX)<65536; struct.pack_into('<I',p,model[10]+12,len(ibuf)); struct.pack_into('<I',p,model[10]+24,put(ibuf.tobytes()))
        for k,w in enumerate(segs):
            a=m[10]+56*k; h=list(struct.unpack_from('<11I',p,w[5]))
            if k in newseg:
                v0,i0,n,c,lo_,hi_,what=newseg[k]; w[2],w[3]=v0,i0+6; w[6:11]=model[6:11]
                if what!='glass': w[1]=lamp if what in('lamps','ring') else brake if what=='brake' else model[1]; struct.pack_into('<H',p,cmd[k][0]+8,w[1])
                h[:6]=struct.unpack('<6I',struct.pack('<6f',*((lo_+hi_)/2),*((hi_-lo_)/2))); h[7]=c
                if k!=steer or 1: h[9]=n if h[9] else h[9]
            else:
                w[2],w[3]=0,0; w[6:11]=model[6:11]; w[1]=model[1]; struct.pack_into('<H',p,cmd[k][0]+8,model[1]); h[7]=3; struct.pack_into('<H',p,cmd[k][1]+6,0xffff); struct.pack_into('<I',p,cmd[k][1]+12,0)
            struct.pack_into('<11I',p,w[5],*h); struct.pack_into('<14I',p,a,*w)
        print('  %-6s %5d triangles, %5d points, pieces %s'%(kind,ni//3,nv,[(k,v[-1],bn[bone(k)]) for k,v in newseg.items()]))
        pc[ri]=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,bytes(gpu))
    from inject import dds
    A,G,L=sheet(); A.save(who.O+'kart_paint.png'); L.save(who.O+'kart_glow.png'); n=0
    for i,t in enumerate(pc):
        if t.type!=vc.TEXTURE_TYPE: continue
        q=re.search(rb'amy_cockpit_(diff|spec)\.tga',t.payload)
        if GLOW.encode()+b'.tga' in t.payload: pc[i]=vc.Resource(t.type,t.version,t.header,t.payload,t.fixups,dds(L.resize((1024,1024),Image.LANCZOS))); n+=1
        if q: pc[i]=vc.Resource(t.type,t.version,t.header,t.payload,t.fixups,dds(A if q.group(1)==b'diff' else G.resize((1024,1024)))); n+=1
    print('  kart pictures',n); return pc
if __name__=='__main__':
    from look import load
    pc=load('localcharacters/amy/amy'); r=next(x for x in pc if x.type==vc.MODEL_TYPE and b'se_entity_amycar.model' in x.payload); p=r.payload; m=struct.unpack_from('<24I',p,struct.unpack_from('<I',p,12)[0])
    for k in (5,11,12,20): w=struct.unpack_from('<14I',p,m[10]+56*k); print(k,struct.unpack_from('<11I',p,w[5]),struct.unpack_from('<6f',p,w[5]))
    n,M=skel(pc,0xe6d84b75); print(M[5][3],M[15][3],M[6]); build(pc)
