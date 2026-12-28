import sys,re,struct; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, xml.etree.ElementTree as ET
import vita_convert as vc, pc_model
from look import load
import who
BODY=who.C.get('bones','amy'); MESH=dict(amy=b'se_entity_amyrose_meshes.model',sonic=b'se_entity_sonic_meshes.model',tails=b'se_entity_tailsmeshes.model',shadow=b'se_entity_shadowmesh.model',wreckitralph=b'|se_entity_wreckitralph.model')[BODY]     # whose skeleton and animations the driver has
def amy(base='localcharacters/%s/%s'%(BODY,BODY)):
    pc=load(base); r=next(x for x in pc if x.type==vc.MODEL_TYPE and MESH in x.payload)
    p=r.payload; res=struct.unpack_from('<I',p,12)[0]; m=struct.unpack_from('<24I',p,res)
    sh=next(struct.unpack_from('<I',p,o)[0] for o,i in r.fixups if i>>4==vc.SKELETON_TYPE)
    sk=next(x for x in pc if x.type==vc.SKELETON_TYPE and x.name_hash==sh); names=[n.decode() for n in pc_model.bone_names(sk)]
    o=m[11]; blocks=[]
    while True:
        t,s=struct.unpack_from('<HH',p,o)
        if t==2: break
        if t==11:
            w=struct.unpack_from('<5I',p,o+4); n=w[0]
            idx=struct.unpack_from('<%dH'%n,p,m[11]+w[3]); ib=np.frombuffer(p,'<f4',16*n,m[11]+w[4]).reshape(n,4,4).astype(float)
            blocks.append((o,idx,ib))
        o+=s
    blocks.sort(key=lambda b:-len(b[1])); return pc,r,m,sk,names,blocks     # (Tails' face pieces have short lists of their own)
def rouge(f=None):
    f=f or who.C['rig']
    if f.endswith('.fbx'): import fbx; return fbx.read(f)
    root=ET.parse(f).getroot(); q='{%s}'%re.match(r'\{(.*)\}',root.tag).group(1)
    fl=lambda e:np.array(e.text.split(),float)
    ids={e.get('id'):e for e in root.iter() if e.get('id')}
    parent={}
    def walk(n,par):
        nm=n.get('name') if n.get('type')=='JOINT' else par
        if n.get('type')=='JOINT': parent[nm]=par
        for c in n.findall(q+'node'): walk(c,nm)
    for v in root.iter(q+'visual_scene'):
        for n in v.findall(q+'node'): walk(n,None)
    sid={e.get('sid'):e.get('name') for e in root.iter(q+'node') if e.get('type')=='JOINT'}; sid.update({e.get('id'):e.get('name') for e in root.iter(q+'node') if e.get('type')=='JOINT'})
    inv={}; meshes=[]
    def src(u):
        s=ids[u.lstrip('#')]
        a=s.find(q+'float_array'); 
        if a is None: return [sid.get(x,x) for x in (s.find(q+'Name_array') if s.find(q+'Name_array') is not None else s.find(q+'IDREF_array')).text.split()]
        st=int(s.find('.//'+q+'accessor').get('stride','1')); d=fl(a); return d.reshape(-1,st)
    for c in root.iter(q+'controller'):
        sk=c.find(q+'skin'); g=ids[sk.get('source').lstrip('#')]; bs=fl(sk.find(q+'bind_shape_matrix')).reshape(4,4)
        J={i.get('semantic'):i.get('source') for i in sk.find(q+'joints')}; jn=src(J['JOINT']); ibm=src(J['INV_BIND_MATRIX']).reshape(-1,4,4)
        for n,mm in zip(jn,ibm): inv[n]=mm
        vw=sk.find(q+'vertex_weights'); off={i.get('semantic'):(int(i.get('offset')),i.get('source')) for i in vw.findall(q+'input')}
        W=src(off['WEIGHT'][1]).ravel(); cnt=[int(x) for x in vw.find(q+'vcount').text.split()]; v=[int(x) for x in vw.find(q+'v').text.split()]
        st=len(off); at=0; infl=[]
        for k in cnt:
            infl.append([(jn[v[at+st*i+off['JOINT'][0]]],W[v[at+st*i+off['WEIGHT'][0]]]) for i in range(k)]); at+=st*k
        me=g.find(q+'mesh'); vt=me.find(q+'vertices'); pos=src(vt.find(q+'input').get('source')); pos=(np.c_[pos,np.ones(len(pos))]@bs.T)[:,:3]
        for t in me.findall(q+'triangles'):
            ins=t.findall(q+'input'); st=max(int(i.get('offset')) for i in ins)+1; P=np.array(t.find(q+'p').text.split(),int).reshape(-1,st)
            o={}; 
            for i in ins: o.setdefault(i.get('semantic'),(int(i.get('offset')),i.get('source')))
            N=src(o['NORMAL'][1])@bs[:3,:3].T; T=src(o['TEXCOORD'][1])[:,:2]
            mt=ids.get(t.get('material') or ''); meshes.append(dict(name=g.get('name'),mat=(mt.get('name') if mt is not None else None) or t.get('material'),pos=pos,infl=infl,vi=P[:,o['VERTEX'][0]],n=N[P[:,o['NORMAL'][0]]],uv=T[P[:,o['TEXCOORD'][0]]]))
    return parent,inv,meshes
if __name__=='__main__':
    np.set_printoptions(precision=3,suppress=True,linewidth=200)
    pc,r,m,sk,names,bl=amy(); o,idx,ib=bl[0]
    print('bones equal in all blocks:',all(b[1]==idx for b in bl)); print(ib[0])
    # row-vector convention: translation in the last row?
    row=np.allclose(ib[:,:3,3],0); print('row vectors',row)
    for k,i in enumerate(idx):
        B=np.linalg.inv(ib[k] if not row else ib[k].T); print('%3d %-22s'%(i,names[i]),B[:3,3],'x axis',B[:3,0],'scale',np.linalg.norm(B[:3,:3],axis=0))
    par,inv,me=rouge(); print()
    for n,mm in inv.items():
        if re.search('Hand.*[2-9]|lip|lash|lid|Brow|Teeth|Cheek',n,re.I): continue
        B=np.linalg.inv(mm); print('%-22s <- %-16s'%(n,par.get(n)),B[:3,3],'x axis',B[:3,0])
    allp=np.concatenate([x['pos'] for x in me]); print('size',allp.min(0),allp.max(0))
    for x in me: print(x['name'],'corners',len(x['vi']),'uv',x['uv'].min(0),x['uv'].max(0),'col',x['col'].min(0),x['col'].max(0),'max infl',max(map(len,x['infl'])))
