"""Amy's PC scene with Rouge's mesh in Amy's body model (test only; nothing here is committed)."""
import sys,re,struct,io,os; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np
from PIL import Image
import vita_convert as vc, who, rig
if not (who.C.get('stock') or who.C.get('driver')): import fit
_g=None
def dds(im):
    w,h=im.size; n=0; data=b''; W,H=w,h
    while True:
        b=io.BytesIO(); im.resize((max(w,4),max(h,4)),Image.LANCZOS).save(b,'DDS',pixel_format='DXT1'); data+=b.getvalue()[128:128+((w+3)//4)*((h+3)//4)*8]; n+=1
        if w==1 and h==1: break
        w=max(w//2,1);h=max(h//2,1)
    hd=bytearray(128); hd[:4]=b'DDS '; struct.pack_into('<7I',hd,4,124,0xa1007,H,W,W*H//2,0,n); struct.pack_into('<2I4s',hd,76,32,4,b'DXT1'); struct.pack_into('<I',hd,108,0x401008); return bytes(hd)+data
def inject(pc):
    global _g
    if _g is None: _g=fit.fit()[3]
    g=_g
    if os.environ.get('V')=='up': g=dict(g,N=np.tile([0.,1.,0.],(len(g['P']),1)))
    mats={r.name_hash:r for r in pc if r.type==vc.MATERIAL_TYPE}; done=0
    for ri,r in enumerate(pc):
        if r.type!=vc.MODEL_TYPE or rig.MESH not in r.payload: continue
        p=bytearray(r.payload); res=struct.unpack_from('<I',p,12)[0]; m=struct.unpack_from('<24I',p,res); gpu=bytearray(r.gpu)
        segs=[struct.unpack_from('<14I',p,m[10]+56*k) for k in range(m[9])]; ml=[struct.unpack_from('<I',p,o)[0] for o,i in sorted(r.fixups) if i>>4==vc.MATERIAL_TYPE]
        def els(w):
            d=struct.unpack_from('<7I',p,w[6]); return {u:(w[7+s],o,t,c) for s,o,t,c,u,q in (struct.unpack_from('<HHBBBB',p,d[4]+8*i) for i in range(d[3])) if q==0}
        ok=[k for k,w in enumerate(segs) if w[11] and 3 in els(w) and b'gAlbedoTexture' in mats[ml[w[1]]].payload]
        name=re.search(rb'se_entity_\w+\.model',r.payload).group().decode(); print(name,'textured skinned pieces',ok)
        if not ok: continue
        K=ok[0] if rig.BODY=='amy' else max(ok,key=lambda k:struct.unpack_from('<11I',p,segs[k][5])[7]); w=segs[K]; E=els(w)
        def add(b):
            p.extend(bytes(-len(p)%16)); o=len(p); p.extend(b); return o
        # its bone list: where each of Amy's bones (by the race body's order) sits in this piece's list
        import pc_model
        sh=next(struct.unpack_from('<I',p,o)[0] for o,i in r.fixups if i>>4==vc.SKELETON_TYPE); names=[n.decode() for n in pc_model.bone_names(next(x for x in pc if x.type==vc.SKELETON_TYPE and x.name_hash==sh))]
        o=m[11]; blocks=[];vis=[];cur=[];of={}; dyn=blk=None
        while True:
            t,s=struct.unpack_from('<HH',p,o)
            if t==2: break
            if t==10: cur=o
            if t==11: blk=o
            if t==13: dyn=o
            if t==1: of[struct.unpack_from('<H',p,o+4)[0]]=(cur,blk if segs[struct.unpack_from('<H',p,o+4)[0]][11] else None,dyn)
            o+=s
        bw=struct.unpack_from('<5I',p,of[K][1]+4); idx=struct.unpack_from('<%dH'%bw[0],p,m[11]+bw[3]); ibm=np.frombuffer(bytes(p),'<f4',16*bw[0],m[11]+bw[4]).reshape(-1,4,4)
        slot={names[i]:k for k,i in enumerate(idx)}
        if g['plus'] or g.get('own'):     # two more entries for the chest bone, each moved sideways. They TAKE OVER two entries the mesh never uses: the model's work memory has room for exactly the list's own number of matrices (two appended ones ran into the next piece's stream pointers: crash when the model is freed, 2026-12-25)
            used={g['names'][b] for b in np.unique(g['B']) if b>=0}|{'Chest'}; free=[n_ for n_,k_ in sorted(slot.items(),key=lambda q:-q[1]) if n_ not in used]; I2=list(idx); M2=[ibm[k] for k in range(len(idx))]
            for n_,d_ in g['plus'].items(): f_=free.pop(0); c_=slot['Chest']; t_=np.eye(4); t_[3,:3]=d_; k_=slot.pop(f_); slot[n_]=k_; I2[k_]=idx[c_]; M2[k_]=t_@ibm[c_]; print('  chest entry',n_,'in place of',f_,k_)
            for n_,q_ in g.get('own',{}).items(): t_=np.eye(4); t_[3,:3]=-q_; M2[slot[n_]]=t_     # (Cheese's bones: each at its own joint)
            assert len(I2)==len(idx)==bw[0]; o1=add(struct.pack('<%dH'%len(I2),*I2)); o2=add(np.array(M2,'<f4').tobytes()); struct.pack_into('<2I',p,of[K][1]+4+12,o1-m[11],o2-m[11])
        rn=g['names']; miss={rn[b] for b in np.unique(g['B']) if b>=0 and rn[b] not in slot}; print('  bones in list',len(idx),'missing',miss)
        assert not miss
        d=max(np.abs(np.linalg.inv(ibm[slot[n]].T)[:3,3]-q).max() for n,q in g['joints'].items() if n in slot); print('  joints differ from the race body by at most %.4f'%d)
        n=len(g['P']); first={}
        for ptr in {e[0] for e in E.values()}:
            x=struct.unpack_from('<11I',p,ptr); old=bytes(p[x[6]:x[6]+x[3]*x[4]]); new=np.zeros((n,x[4]),'u1'); first[ptr]=x[3]
            for u,(q,o,t,c) in E.items():
                if q!=ptr: continue
                a={0:np.c_[g['P'],np.ones(n)],1:np.c_[g['N'],np.ones(n)],3:g['U']}.get(u)
                if a is None:
                    if c==4 and t not in(4,5): new[:,o:o+4]=255
                    continue
                b=a[:,:c].astype('<f4' if t==5 else '<f2').tobytes(); sz=len(b)//n; new[:,o:o+sz]=np.frombuffer(b,'u1').reshape(n,sz)
            at=add(old+new.tobytes()); struct.pack_into('<I',p,ptr+12,x[3]+n); struct.pack_into('<I',p,ptr+24,at)
        assert len(set(first.values()))==1
        x=struct.unpack_from('<11I',p,w[10]); gpu.extend(bytes(-len(gpu)%16)); at=ib_at=len(gpu); gpu.extend(r.gpu[x[6]:x[6]+x[3]*2]+g['T'].astype('<u2').tobytes()); nt=g['T'].size
        struct.pack_into('<I',p,w[10]+12,x[3]+nt); struct.pack_into('<I',p,w[10]+24,at)
        B=np.array([[slot[rn[b]] if b>=0 else -1 for b in q] for q in g['B']],'<i4'); lo,hi=g['rest'].min(0),g['rest'].max(0); h=list(struct.unpack_from('<11I',p,w[5]))
        w_count=h[9]; h[:6]=struct.unpack('<6I',struct.pack('<6f',*((lo+hi)/2),*((hi-lo)/2))); h[7]=nt; h[9]=n
        a=add(struct.pack('<11I',*h)); wa=add(g['W'].astype('<f4').tobytes()); ba=add(B.tobytes()); so=m[10]+56*K
        struct.pack_into('<2I',p,so+8,next(iter(first.values())),x[3]); struct.pack_into('<I',p,so+20,a); struct.pack_into('<3I',p,so+44,wa,ba,0)
        tb=struct.unpack_from('<4I',p,of[K][2]); at=m[11]+tb[2]
        for q in range(tb[1]&0xffff):
            e_=struct.unpack_from('<2H',p,at+4*q); assert e_[0]==w_count and e_[1] in(16,32),e_; print('  skinned stream: points %d -> %d, %d bytes each'%(w_count,n,e_[1])); struct.pack_into('<H',p,at+4*q,n)
        for k,(v,_,_) in of.items():
            if k!=K: struct.pack_into('<H',p,v+6,0xffff); struct.pack_into('<I',p,v+12,0)
        # Amy's own pieces: every triangle collapsed (a test, V=eye / V=skin: only those), no face shapes
        gone=set()
        for k,wk in enumerate(segs):
            if k==K: continue
            sel=os.environ.get('V'); rigid=not wk[11]
            if sel=='eye' and not rigid or sel=='skin' and rigid: continue
            if rigid: cnt=struct.unpack_from('<11I',p,wk[10]); lo_=[(j,struct.unpack_from('<14I',p,m[10]+56*j)[3]) for j in range(m[9])]; nxt=min([f for _,f in lo_ if f>wk[3]] or [x[3]]); q=nxt-wk[3]; hw=None
            else: q=struct.unpack_from('<11I',p,wk[5])[7]
            gpu[ib_at+2*wk[3]:ib_at+2*(wk[3]+q)]=bytes(2*q)
            print('   gone: piece',k,'rigid' if rigid else 'skinned',q//3,'triangles')
        fx=[f for f in r.fixups if f[0]!=so+52]; pc[ri]=vc.Resource(r.type,r.version,r.header,bytes(p),fx,bytes(gpu)); done+=1
        mt=mats[ml[w[1]]]; tx={x.name_hash:i for i,x in enumerate(pc) if x.type==vc.TEXTURE_TYPE}; pat=[tx[struct.unpack_from('<I',mt.payload,f)[0]] for f,t in mt.fixups if struct.unpack_from('<I',mt.payload,f)[0] in tx]
        if os.environ.get('V')=='spec':
            mi=next(i for i,x in enumerate(pc) if x is mt); q=bytearray(mt.payload); _,_,cbs=vc.material_parts(mt,strict=True); d=min(d for _,_,d in cbs.values() if d); print('  shine was',struct.unpack_from('<4f',q,d)); struct.pack_into('<f',q,d,0.0); pc[mi]=vc.Resource(mt.type,mt.version,mt.header,bytes(q),mt.fixups,mt.gpu)
        pat=[i for i in pat if pc[i].gpu[:4]==b'DDS ' and re.search(rb'_diff',pc[i].payload)]; print('  picture',[re.search(rb'[\w]+\.tga',pc[i].payload).group() for i in pat]); i=pat[0]; q=pc[i]
        pc[i]=vc.Resource(q.type,q.version,q.header,q.payload,q.fixups,dds(Image.new('RGB',(2048,1024),(60,60,60)) if os.environ.get('V')=='grey' else Image.open(who.O+'atlas.png')))
    print('bodies replaced:',done); return pc
def skull(res,PC):
    # Amy's electric-shock skeleton (the Vita scene's) is drawn hidden inside her, also in the countdown, with a blue of 1000: her bones stick
    # out of Rouge's slimmer head, neck and chest as a white / blue glare. Blanked for the test (every triangle collapsed: no X-ray flash)
    for ri,r in enumerate(res):
        if r.type!=vc.MODEL_TYPE or b'se_entity_%s_skeleton.model'%rig.BODY.encode() not in r.payload: continue
        res[ri]=vc.Resource(r.type,r.version,r.header,r.payload,r.fixups,bytes(len(r.gpu))); print('  skeleton blanked',len(r.gpu))
if __name__=="__main__":
    import saartplus_build as SB,pc_model,zipfile,subprocess,kart,voice
    real=pc_model.upgrade_scene
    def up(res,pc,conv,names,report,*a,**k): inject(pc); kart.build(pc); skull(res,pc); return real(res,pc,conv,names,report,*a,**k)
    pc_model.upgrade_scene=up; conv=vc.SceneConverter(); out={}; paths=SB.stock_racer_paths('amy')
    for kind,v,names in (('local','racers/amy/amy.mux.svt',[n for n in paths['race'] if '/localcharacters/' in n.lower()]),('fe','fecharacters/amy_fe/amy_fe.mux.svt',paths['fe'])):
        print('==',kind,names); c,gp=SB.scene_files(conv,v,'amy',kind); print('  sizes',len(c),len(gp))
        for n in names: out[n]=c; out[n.replace('.etc.cpu.sao','.etc.gpu.sao')]=gp
    for k,v in conv.report.items():
        if '***' in k: print(k,v)
    if os.environ.get('V')=='dry': sys.exit()
    out.update(voice.packs())
    Z='out/tmp/rouge/addon%s.zip'%os.environ.get('V',''); subprocess.check_call(['cp','-c','out/SAARTplus.zip',Z])
    with zipfile.ZipFile(Z,'a') as z:
        typ={i.filename:i.compress_type for i in z.filelist}
        z.filelist=[i for i in z.filelist if i.filename not in out]; [z.NameToInfo.pop(n,None) for n in out]
        for n,d in out.items(): z.writestr(n,d,compress_type=typ.get(n,0))
    os.path.lexists(Z[:-4]+'_tune.zip') or os.symlink(os.path.abspath('out/SAARTplus_tune.zip'),Z[:-4]+'_tune.zip')
    print('test zip ready', {n:typ.get(n) for n in out})
