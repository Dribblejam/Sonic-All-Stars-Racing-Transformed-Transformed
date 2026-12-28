"""The game's animations (SlAnimDataSumo's MINA blob) read into tracks and written back. The layout as SumoAnimEvaluate (ELF 0x6a82d8) reads it:
header: +0x14 floats, +0x16 joints, +0x18 frames, +0x1a chunks, +0x1c.. constant tracks (rotations, translations, scales, floats), +0x24.. animated ones, +0x2c rotation
format (4: half floats); offsets from their own field: +0x30.. constant values per kind, +0x38 the tracks' joints, +0x3a chunk table, +0x3e value descriptors.
chunk: first frame, frames, first keys per kind +4, inner keys +0xc, key masks +0x14, inner keys' flags +0x16, first keys' flags +0x1e, length +0x20; the keys after a
chunk's last frame are the next chunk's first ones. A flag = the value is held until the next key. Packed numbers: least significant bit first."""
import struct,numpy as np
H=struct.unpack_from
RAW=(1<<9|8<<5|23)          # one component: sign, 8 exponent bits, 23 mantissa bits = a float as it is
DESC3=RAW<<22|RAW<<12|RAW<<2; KINDS=range(4)
def comps(d,k): return [(d>>22&31)+(d>>27&15)+(d>>31),(d>>12&31)+(d>>17&15)+(d>>21&1),(d>>2&31)+(d>>7&15)+(d>>11&1)][:3 if k<3 else 1]
def width(d,k): return 64 if k==0 else sum(comps(d,k))
class Bits:
    def __init__(s,b): s.v=int.from_bytes(b,'little')
    def get(s,o,n): return s.v>>o&((1<<n)-1)
def pack(L,align=1):
    """[(value, bits)] -> bytes"""
    v=o=0
    for x,n in L: v|=x<<o; o+=n
    return v.to_bytes((o+7)//8,'little')
class Track:
    __slots__=('kind','joint','desc','const','keys')     # keys: frame -> (packed value, flag bits)
    def __init__(s,kind,joint,desc,const=None,keys=None): s.kind,s.joint,s.desc,s.const,s.keys=kind,joint,desc,const,keys
def read(m):
    m=bytes(m); h=lambda o:H('<H',m,o)[0]; assert m[:4]==b'MINA' and m[0x2c]==4,m[0x2c]
    nc=[h(0x1c+2*k) for k in KINDS]; na=[h(0x24+2*k) for k in KINDS]; J=0x38+h(0x38); D=0x3e+h(0x3e); T=[]; j=J; d=D
    for k in KINDS:
        b=Bits(m[0x30+2*k+h(0x30+2*k):0x30+2*k+h(0x30+2*k)+12*nc[k]+16]) if nc[k] else None; o=0
        for _ in range(nc[k]):
            q=0
            if k: q=H('<I',m,d)[0]; d+=4
            n=width(q,k); T.append(Track(k,H('<H',m,j)[0],q,const=b.get(o,n))); o+=n; j+=2
    A=[]
    for k in KINDS:
        for _ in range(na[k]):
            q=0
            if k: q=H('<I',m,d)[0]; d+=4
            A.append(Track(k,H('<H',m,j)[0],q,keys={})); j+=2
    t=0x3a+h(0x3a); C=[H('<4I',m,t+16*i) for i in range(h(0x1a))]
    for f0,n,_,c in C:
        st=(n+7)>>3; mk=c+h(c+0x14); ff=8*(c+h(c+0x1e)); i=0; whole=Bits(m); assert (f0,n)==(h(c),h(c+2))
        for k in KINDS:
            fk=8*(c+h(c+4+2*k)); ik=8*(c+h(c+0xc+2*k)); fl=8*(c+h(c+0x16+2*k)); nb=3 if k in(1,2) else 1
            for r in range(na[k]):
                a=A[i]; i+=1; w=width(a.desc,k); a.keys[f0]=(whole.get(fk,w),whole.get(ff+nb*r,nb)); fk+=w
                for q in range(n):
                    if m[mk+(q>>3)]>>(7-(q&7))&1: a.keys[f0+1+q]=(whole.get(ik,w),whole.get(fl,nb)); ik+=w; fl+=nb
                mk+=st
            ff+=8*((na[k]+7)>>3)
    return dict(head=m[:0x40],frames=h(0x18),chunks=[(a,b) for a,b,_,_ in C],tracks=T+A)
def write(A):
    """-> MINA blob; the chunks' first frames are kept (an animated track needs a key on each of them)"""
    T=A['tracks']; cs=[[t for t in T if t.const is not None and t.kind==k] for k in KINDS]; an=[[t for t in T if t.const is None and t.kind==k] for k in KINDS]; out=bytearray(A['head']); P=struct.pack_into
    for k in KINDS: P('<H',out,0x1c+2*k,len(cs[k])); P('<H',out,0x24+2*k,len(an[k]))
    P('<H',out,0x18,A['frames']); P('<H',out,0x1a,len(A['chunks'])); P('<H',out,0x3e,2)
    for g in(cs,an): out+=b''.join(struct.pack('<I',t.desc) for k in(1,2,3) for t in g[k])
    P('<H',out,0x38,len(out)-0x38); out+=b''.join(struct.pack('<H',t.joint) for g in(cs,an) for k in KINDS for t in g[k]); out+=bytes(-len(out)%8)
    for k in KINDS: P('<H',out,0x30+2*k,len(out)-0x30-2*k); out+=pack([(t.const,width(t.desc,k)) for t in cs[k]])
    out+=bytes(4+(-len(out)%4)); P('<I',out,4,len(out)); out+=bytes(-(len(out)+0x3a-0x3a)%16); tab=len(out); P('<H',out,0x3a,tab-0x3a); out+=bytes(16*len(A['chunks'])); out+=bytes(-len(out)%16); P('<I',out,8,len(out)); P('<H',out,0x3c,len(out)); at=[]
    for f0,n in A['chunks']:
        c=len(out); at.append(c); b=bytearray(40); st=(n+7)>>3; P('<2H',b,0,f0,n)
        inner=[[ [f for f in range(f0+1,f0+n+1) if f in t.keys] for t in an[k]] for k in KINDS]
        def al(z): b.extend(bytes(-len(b)%z))
        for k in KINDS: al(8 if k==0 else 1); P('<H',b,4+2*k,len(b)); b.extend(pack([(t.keys[f0][0],width(t.desc,k)) for t in an[k]]))
        ff=[]; o=0; v=0
        for k in KINDS:
            nb=3 if k in(1,2) else 1
            for r,t in enumerate(an[k]): v|=t.keys[f0][1]<<(o+nb*r)
            o+=8*((len(an[k])+7)>>3)
        P('<H',b,0x1e,len(b)); b.extend(v.to_bytes(o//8+4,'little')); P('<H',b,0x14,len(b))
        for k in KINDS:
            for fs in inner[k]:
                x=bytearray(st)
                for f in fs: q=f-f0-1; x[q>>3]|=128>>(q&7)
                b.extend(x)
        b.extend(bytes(8))
        for k in KINDS: al(8 if k==0 else 1); P('<H',b,0xc+2*k,len(b)); b.extend(pack([(t.keys[f][0],width(t.desc,k)) for t,fs in zip(an[k],inner[k]) for f in fs]))
        for k in KINDS: P('<H',b,0x16+2*k,len(b)); b.extend(pack([(t.keys[f][1],3 if k in(1,2) else 1) for t,fs in zip(an[k],inner[k]) for f in fs]))
        b.extend(bytes(8)); al(16); assert len(b)<65536,len(b); P('<H',b,0x20,len(b)); out+=b
    for i,((f0,n),c) in enumerate(zip(A['chunks'],at)):
        # (the extent a chunk's reading reaches: into the first keys and flags of the next)
        e=(at[i+1]+H('<H',out,at[i+1]+0x1e)[0]+8 if i+1<len(at) else c+H('<H',out,c+0x20)[0])-c; P('<4I',out,tab+16*i,f0,n,e,c)
    return bytes(out)
f16=lambda q:int.from_bytes(np.asarray(q,'<f2').tobytes(),'little')
def q16(v): return np.frombuffer(int(v).to_bytes(8,'little'),'<f2').astype(float)
def num(v,d,k):
    """packed value -> numbers"""
    r=[]
    for i,n in enumerate(comps(d,k)):
        s=22-10*i; mb,eb,sb=d>>s&31,d>>(s+5)&15,d>>(s+9)&1; x=v&((1<<n)-1); v>>=n
        if eb==0: r.append((x-(2<<mb) if sb and x>>mb&1 else x)/((1<<mb)-1) if mb else 0.); continue      # fixed point
        m=x&((1<<mb)-1); e=x>>mb&((1<<eb)-1); g=x>>(mb+eb)&1 if sb else 0; e+=127-((1<<(eb-1))-1) if eb<8 else 0; r.append((-1)**g*(1+m/2**mb)*2.**(e-127) if e>0 else 0.)
    return r
def f32x3(v): return int.from_bytes(np.asarray(v,'<f4').tobytes(),'little')
def slerp(a,b,t):
    d=float(a@b)
    if d<0: b,d=-b,-d
    if d>.9999: q=a+(b-a)*t
    else: w=np.arccos(d); q=(a*np.sin((1-t)*w)+b*np.sin(t*w))/np.sin(w)
    return q/np.linalg.norm(q)
def rotations(A,j):
    """joint j's rotation at every frame (n, 4), or None without a track"""
    t=next((t for t in A['tracks'] if t.kind==0 and t.joint==j),None); n=A['frames']
    if t is None: return None
    if t.const is not None: return np.tile(q16(t.const),(n,1))
    F=sorted(t.keys); o=np.zeros((n,4))
    for a,b in zip(F,F[1:]+[F[-1]]):
        qa,qb=q16(t.keys[a][0]),q16(t.keys[b][0])
        for f in range(a,max(b,a+1)): o[f]=qa/np.linalg.norm(qa) if t.keys[a][1] or f==a else slerp(qa,qb,(f-a)/(b-a))
    if F[-1]<n-1: o[F[-1]:]=o[F[-1]]
    return o
def poses(A,rest):
    """every joint at every frame (n, joints, 3, 4): rotation, translation, scale; `rest` (joints, 3, 4) where there is no track"""
    n=A['frames']; o=np.tile(rest,(n,1,1,1)).astype(float)
    for t in A['tracks']:
        if t.kind==0: o[:,t.joint,0]=rotations(A,t.joint)
        elif t.kind<3:
            if t.const is not None: o[:,t.joint,t.kind,:3]=num(t.const,t.desc,t.kind); continue
            F=sorted(t.keys); V=np.array([num(t.keys[f][0],t.desc,t.kind) for f in F]); 
            for i in range(3):
                x=np.interp(np.arange(n),F,V[:,i])
                for a,b,v in zip(F,F[1:],V[:,i]):
                    if t.keys[a][1]>>i&1: x[a:b]=v
                o[:,t.joint,t.kind,i]=x
    return o
def set_track(A,kind,j,vals):
    """a joint's movement replaced: one value a frame (few keys where little happens), constant when nothing does"""
    A['tracks']=[t for t in A['tracks'] if not(t.kind==kind and t.joint==j)]; vals=np.asarray(vals,float).copy(); n=len(vals); assert n==A['frames']
    if kind==0:
        for f in range(1,n):
            if vals[f]@vals[f-1]<0: vals[f]*=-1
    enc=f16 if kind==0 else f32x3; d=0 if kind==0 else DESC3
    if np.abs(vals-vals[0]).max()<2e-4: A['tracks'].append(Track(kind,j,d,const=enc(vals[0]))); return
    must={0,n-1}|{f for f,_ in A['chunks']}; K=sorted(must)
    def ok(a,b):
        for f in range(a+1,b):
            t=(f-a)/(b-a); q=slerp(vals[a],vals[b],t) if kind==0 else vals[a]*(1-t)+vals[b]*t
            if np.abs(q-vals[f]).max()>(1.5e-3 if kind==0 else 6e-4): return False
        return True
    out=set(must)
    for a,b in zip(K,K[1:]):
        s=a
        while s<b:
            e=s+1
            while e<b and ok(s,e+1): e+=1
            out.add(e); s=e
    A['tracks'].append(Track(kind,j,d,keys={f:(enc(vals[f]),0) for f in sorted(out)}))
def of(r): o=H('<I',r.payload,12)[0]; return bytes(r.payload[o:H('<I',r.payload,8)[0]])
def put(r,m):
    """the stream resource with another blob"""
    import vita_convert as vc
    o,z=H('<I',r.payload,12)[0],H('<I',r.payload,8)[0]; m+=bytes(-len(m)%16); h=bytearray(r.payload[:o]); struct.pack_into('<I',h,8,o+len(m)); q=vc.Resource(r.type,r.version,r.header,bytes(h)+m+r.payload[z:],r.fixups,r.gpu); q.fixup_size=getattr(r,'fixup_size',0); return q
