"""One racer's driver (body, skeleton, animations) with another's vehicles (car, boat, plane, transformation), in one scene (test only; nothing here is committed).
Every driver hangs on its vehicle's body bone and only moves against it, and the animation names are the same for all racers, so any driver fits any vehicle set."""
import sys,re,struct,collections; sys.path[:0]=['tools','out/tmp/cc']
import numpy as np, vita_convert as vc
from xf import nm
STREAM,ANIM=0x0a8f3129,0x09830022; NODES=(0x07e3f80a,0x0941231b,0x0b692bdd,0x095ed9fa); MODES=('car','boat','plane','transform')
def file(r): m=re.search(r'([^/]+)\.mb:',nm(r)); return m.group(1).lower() if m else None
def stream(r): m=re.search(r'\|se_anim_stream_(\w+)\|(\w+)\.anim$',nm(r),re.I); return (m.group(1).lower(),m.group(2).lower()) if m else None
class Scene:
    def __init__(s,R,c):
        s.R,s.c=R,c; s.skel={}                                  # mode -> the vehicle's skeleton
        for r in R:
            f=file(r)
            if r.type==vc.SKELETON_TYPE and f and f.startswith(c+'_') and f[len(c)+1:] in MODES: s.skel[f[len(c)+1:]]=r
        s.byskel={r.name_hash:m for m,r in s.skel.items()}
    def mode(s,r):
        """the vehicle a resource belongs to (None: the driver, the camera, effects)"""
        f=file(r)
        if not f or not f.startswith(s.c+'_'): return None
        q=f[len(s.c)+1:]
        if r.type in(STREAM,ANIM):          # (by name: the skeleton id in the records of most racers leads nowhere)
            m=re.search(r'\|se_anim_stream_(\w+)\|',nm(r),re.I).group(1).lower(); q=q.replace('_anims','')
            return q if q in MODES and re.search('(car|boat|plane|transform|transformer|transformation)$',m) else None
        return q.replace('_shadow','') if q.replace('_shadow','') in MODES else None
def tag(s): return vc.fnv1(s.lower())
def path(r):     # the node's / resource's own long name: (start, end) in the payload
    m=max(re.finditer(rb'(?i)assets/[\x20-\x7e]{10,}',r.payload),key=lambda m:m.start(),default=None); return (m.start(),m.end()) if m else None
def restring(r,new):
    """the long name replaced: the new one goes to the end of the record and the pointer follows it, so nothing else moves (a model keeps its mesh table behind the name)"""
    a,b=path(r); p=bytearray(r.payload); n=0; at=len(p)
    for o,i in r.fixups:
        assert not a<=o<b
        if i==0:
            v=struct.unpack_from('<I',p,o)[0]; assert not a<v<b,('pointer into the name',hex(o))
            if v==a: struct.pack_into('<I',p,o,at); n+=1
    assert n==1,('pointers to the name',n,'%08x'%r.type); p[a:b]=bytes(b-a); p+=new.encode()+b'\0'
    q=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); q.fixup_size=0; return q
def ids(names,f):
    M={}
    for s in names:
        t=f(s)
        for x,y in ((s,t),(s.rsplit('.',1)[0],t.rsplit('.',1)[0])): M[tag(x)]=tag(y)
    return M
def swap_ids(r,M,every):
    """ids of the table replaced: own id, links, and (nodes) ids that follow the names"""
    p=bytearray(r.payload); n=0; at={o for o,i in r.fixups if i>>4}|{0}
    if r.type in NODES or r.type==ANIM: at|={0x14}|{struct.unpack_from('<I',p,o)[0] for o,i in r.fixups if i==0 and o==0x40}
    for o in at:
        if o+4<=len(p):
            v=struct.unpack_from('<I',p,o)[0]
            if v in M: struct.pack_into('<I',p,o,M[v]); n+=1
    q=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); q.fixup_size=getattr(r,'fixup_size',0); return q
links=lambda r:[(i>>4,struct.unpack_from('<I',r.payload,o)[0]) for o,i in r.fixups if i>>4>1]
def closure(R,G):
    """the resources the group G links to (materials, pictures, shaders ...), in the scene's order"""
    by={}
    for r in R:
        if r.name_hash: by.setdefault((r.type,r.name_hash),r)
    seen={id(r) for r in G}; todo=list(G); out=set()
    while todo:
        for k in links(todo.pop()):
            x=by.get(k)
            if x is not None and id(x) not in seen: seen.add(id(x)); out.add(id(x)); todo.append(x)
    return [r for r in R if id(r) in out]
NEAR=dict(startlineidle_01='startlineidle',startlineidle_02='startlineidle',startlineidle_03='startlineidle',startlineidle='driveidle',applause='driveidle',raceendanim='driveidle',raceendidle='driveidle',cameraraceendidle='driveidle')
def vehicles(X,V):
    """scene X with V's vehicles in the place of its own, under X's names"""
    out=[]; new={}; pair={}
    for m in X.skel:
        A,B=[nm(s.skel[m]).rsplit('.',1)[0] for s in(V,X)]; fa,fb=A.split(':')[0],B.split(':')[0]
        same={}
        for blob in(0,1):     # the model (and the blob shadow's) under the very name of the one it replaces
            a_,b_=[next((nm(r) for r in S.R if r.type==vc.MODEL_TYPE and S.mode(r)==m and ('_shadow.mb' in nm(r).lower().replace(S.c+'_%s_shadow'%m,'_shadow') if blob else '%s_%s.mb'%(S.c,m) in nm(r).lower())),None) for S in(V,X)]
            if a_ and b_: same[a_.lower()]=b_
        def f(s,A=A,B=B,fa=fa,fb=fb,same=same):
            l=s.lower()
            if l in same: return same[l]
            if l.startswith(A.lower()): return B+s[len(A):]
            if l.startswith(fa.lower()): return fb+s[len(fa):]
            a,b=fa[:-3],fb[:-3]     # the blob shadow's own file
            return b+s[len(a):] if l.startswith(a.lower()) else s
        G=[r for r in V.R if V.mode(r)==m and r.type not in(STREAM,ANIM)]; M=ids([nm(r) for r in G],f); pair[m]=(f,M); new[m]=[]
        for r in G:
            q=swap_ids(r,M,True); q=restring(q,f(nm(r))); new[m].append(q)
        assert len({n for n in M.values()})==len(M)
    # animations: X's records (names, ids, which there are) with V's movement
    vs={}; 
    for r in V.R:
        if r.type==STREAM and V.mode(r): vs[(V.mode(r),stream(r)[1])]=r
    miss=collections.Counter(); drop=set(); rep={}
    for r in X.R:
        if r.type!=STREAM or not X.mode(r): continue
        m,a=X.mode(r),stream(r)[1]; s=vs.get((m,a))
        if s is None and NEAR.get(a): miss[(m,a,NEAR[a])]+=1; s=vs.get((m,NEAR[a])) or vs[(m,'driveidle')]
        if s is None: s=vs[(m,'driveidle')]; miss[(m,a,'?')]+=1
        o,z=struct.unpack_from('<I',s.payload,12)[0],path(s)[0]; h=bytearray(r.payload[:o]); assert o==struct.unpack_from('<I',r.payload,12)[0]==0x20
        body=bytes(s.payload[o:z]); struct.pack_into('<I',h,8,z); name=r.payload[path(r)[0]:path(r)[1]]+b'\0'; q=vc.Resource(r.type,r.version,r.header,bytes(h)+body+name,r.fixups,b''); q.fixup_size=0; rep[id(r)]=q
    gone={id(r) for r in X.R if X.mode(r) and r.type not in(STREAM,ANIM)}
    dep=closure(V.R,[r for r in V.R if V.mode(r) and r.type not in(STREAM,ANIM)]); have={(r.type,r.name_hash) for r in X.R if r.name_hash and id(r) not in gone}
    # what only the old vehicles needed goes too
    keep=[r for r in X.R if id(r) not in gone]; old=closure(X.R,[r for r in X.R if id(r) in gone]); need={id(r) for r in closure(X.R,[r for r in keep if id(r) not in {id(q) for q in old}])}; gone2={id(r) for r in old if id(r) not in need}
    dep=[r for r in dep if (r.type,r.name_hash) not in have or any((r.type,r.name_hash)==(q.type,q.name_hash) for q in old if id(q) in gone2)]
    same=[(q,next(r for r in X.R if (r.type,r.name_hash)==(q.type,q.name_hash) and id(r) not in gone)) for q in closure(V.R,[r for r in V.R if V.mode(r) and r.type not in(STREAM,ANIM)]) if q not in dep]; other=[nm(a)[-60:] for a,b in same if ('/%s'%X.c in nm(a).lower() or '_%s'%X.c in nm(a).lower()) and (a.payload!=b.payload or a.gpu!=b.gpu)]; assert not other,('same name, other content',other)
    print('  vehicles from %s: %d resources + %d they link to; %d + %d of its own out; animations %d, stand-ins %s'%(V.c,sum(map(len,new.values())),len(dep),len(gone),len(gone2),len(rep),sorted(miss)))
    done=set(); first=True
    order={}     # pictures, shaders, materials: each after the last of X's own kind
    kinds=collections.defaultdict(list); [kinds[r.type].append(r) for r in dep]
    lastof={}
    for i,r in enumerate(X.R):
        if r.type in kinds and r.type!=vc.MATERIAL_TYPE and id(r) not in gone2 : lastof[r.type]=i
    firstskel=next(i for i,r in enumerate(X.R) if r.type==vc.SKELETON_TYPE)
    # (in one block before the first skeleton: links only look ids up)
    for i,r in enumerate(X.R):
        if i==firstskel: out+=dep
        m=X.mode(r) if id(r) in gone else None
        if m:
            if m not in done: out+=new[m]; done.add(m)
            continue
        if id(r) in gone2: continue
        out.append(rep.get(id(r),r))
    assert done==set(new); n0,n1=len(forward(X.R)),len(forward(out)); out=ordered(out); print('  links ahead of their target: %d in the original, %d here, %d after sorting'%(n0,n1,len(forward(out)))); return out
def forward(R):
    """links to something that only comes later in the file: the game resolves them while it loads, so they stay empty"""
    at={}; [at.setdefault((r.type,r.name_hash),i) for i,r in enumerate(R) if r.name_hash]
    return [(i,k) for i,r in enumerate(R) for k in links(r) if at.get(k,-1)>i]
def ordered(R):
    """the same list with every linked resource before its first user"""
    by={}; [by.setdefault((r.type,r.name_hash),r) for r in R if r.name_hash]; out=[]; done=set()
    def put(r):
        if id(r) in done: return
        done.add(id(r)); [put(by[k]) for k in links(r) if k in by]; out.append(r)
    for r in R: put(r)
    assert len(out)==len(R); return out
def seat(R,c,d,small=1.):
    """the driver moved in the vehicle: its root bone's rest place (no animation moves that bone)"""
    r=next(x for x in R if x.type==vc.SKELETON_TYPE and file(x)==c and 'camera' not in nm(x).lower()); p=bytearray(r.payload); o=0x4c+struct.unpack_from('<I',p,0x4c)[0]+16
    v=np.array(struct.unpack_from('<3f',p,o))+d; struct.pack_into('<3f',p,o,*v); z=struct.unpack_from('<3f',p,o+16); struct.pack_into('<3f',p,o+16,*[small*q for q in z]); R[R.index(r)]=q=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); q.fixup_size=getattr(r,'fixup_size',0); print('  driver at',v.round(3)); return R
def check(R):
    """no link into nothing, no id twice"""
    H=collections.Counter((r.type,r.name_hash) for r in R if r.name_hash); d=[k for k,n in H.items() if n>1]; have=set(H); bad=collections.Counter()
    for r in R:
        for k in links(r):
            if k not in have: bad[('%08x'%r.type,'%08x %08x'%k)]+=1
    return d,bad
