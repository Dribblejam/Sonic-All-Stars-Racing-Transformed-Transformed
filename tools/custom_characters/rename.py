"""A racer's scene under another name: every 'amy' becomes 'rou' (same length), every id made from such a name recomputed (test only)."""
import sys,re,struct,collections; sys.path.insert(0,'tools')
import vita_convert as vc; sys.path.insert(0,'out/tmp/cc'); import who
KEEP=re.compile(rb'(?i)asm_|_missile|genericfx|weapons/|all_star')     # her all-star attack: found by Amy's own effect table
STR=re.compile(rb'[\x20-\x7e]{3,}')
OLD,NEW='amy',who.CH     # (or another racer's name -> the driver's, one.py)
WORD=lambda:'(?i)'+(OLD if OLD!='shadow' else '(?<!car_)(?<!boat_)(?<!plane_)shadow(?!point|absorb|_fire|map)')     # (Shadow: not the word where it means a shadow)
def new(s): return re.sub(WORD().encode(),lambda m:bytes(n if m.group()[min(k,len(OLD)-1)]>=97 else n-32 for k,n in enumerate(NEW.encode())),s)     # (NEW may be shorter: the rest of the string's place stays zero)
def names(s):
    s=s.lower(); out={s}; 
    for sep in(b':',b'|'):
        for i in[m.start() for m in re.finditer(re.escape(sep),s)]: out|={s[i+1:],s[:i]}
    out|={x.rsplit(b'.',1)[0] for x in list(out)}; out|={x.lstrip(b'|:') for x in list(out)}; return {x for x in out if OLD.encode() in x and len(x)>5}
def table(R):
    M={}
    for r in R:
        for m in STR.finditer(r.payload):
            s=m.group()
            if OLD.encode() not in s.lower() or KEEP.search(s): continue
            i=0
            for st in {0,1,2}|{m2.start() for m2 in re.finditer(rb'(?i)assets/|materials/|se_|'+OLD.encode(),s)}:   # printable bytes of the block before may be glued in front
                for x in names(s[st:]): M[vc.fnv1(x.decode('latin1'))]=vc.fnv1(new(x).decode('latin1'))
    return M
def rename(R,verbose=True):
    M=table(R); out=[]; T=collections.Counter(); own=0; miss=collections.Counter(); where=collections.defaultdict(collections.Counter)
    for r in R:
        p=bytearray(r.payload); fx={o for o,i in r.fixups}
        for m in STR.finditer(r.payload):
            s=m.group()
            if OLD.encode() in s.lower() and not KEEP.search(s): assert len(NEW)<=len(OLD); p[m.start():m.end()]=new(s).ljust(len(s),b'\0'); T['strings']+=1
        for o in sorted(set(range(0,len(p)-3,4))|{t for t in (struct.unpack_from('<I',r.payload,f_)[0] for f_ in fx if f_+4<=len(p)) if t%4 and t+4<=len(p)}):   # a node's parent id sits right after its name, at any address a pointer leads to
            v=struct.unpack_from('<I',r.payload,o)[0]
            if v in M:
                kind='link' if o in fx else 'plain';
                if kind=='plain' and o and r.type in(vc.MODEL_TYPE,vc.SKELETON_TYPE,0x0a8f3129): T['number that only looks like an id']+=1; continue     # (a point's height once matched: Cheese, 2026-12-25)
                where['%08x'%r.type][(kind,o if kind=='plain' and o<400 else -1)]+=1
                struct.pack_into('<I',p,o,M[v]); T[kind]+=1
        h=r.header; nh=r.name_hash
        if nh in M: own+=1; nh2=M[nh]
        else:
            nh2=nh
            if nh and any(OLD.encode() in s.lower() and not KEEP.search(s) for s in STR.findall(r.payload)[-1:]): miss['%08x'%r.type]+=1
        q=vc.Resource(r.type,r.version,r.header,bytes(p),r.fixups,r.gpu); q.fixup_size=getattr(r,'fixup_size',0); assert q.name_hash==nh2 or not nh; out.append(q)
    if verbose:
        print('  left alone %d  renamed: %d ids in the table; resources %d, links %d, other ids %d, strings %d; named after her but id not found: %s'%(T['number that only looks like an id'],len(M),own,T['link'],T['plain'],T['strings'],dict(miss)))
        for k,v in where.items(): print('    ',k,v.most_common(6))
    return out
if __name__=='__main__':
    import zipfile; z=zipfile.ZipFile('out/tmp/rouge/addon.zip')
    for b in('data/hd/data/localcharacters/Amy/Amy','data/hd/data/fecharacters/Amy_Fe/Amy_Fe'):
        print(b); R=vc.read_scene(z.read(b+'.etc.cpu.sao'),z.read(b+'.etc.gpu.sao')); Q=rename(R); a={}
        for r in R: a.setdefault((r.type,r.name_hash),r) if r.name_hash else 0
        dif=[(('%08x'%q.type),'%08x'%q.name_hash,[x for x in STR.findall(q.payload)][-1][-70:]) for q in Q if q.name_hash and (q.type,q.name_hash) in a and (a[(q.type,q.name_hash)].payload!=q.payload or a[(q.type,q.name_hash)].gpu!=q.gpu)]; print('  same id as Amy but not the same content:',len(dif),dif)
