"""Rouge's lines (the owner's files) in Amy's voice bank slots (test only; nothing here is committed)."""
import sys,re,struct,os,wave,array,ctypes,subprocess; sys.path.insert(0,'tools')
import vita_audio as A
D='/path/to/your/models/Rouge/'
def fnv(s):
    h=2166136261
    for c in s.lower().encode(): h=(h*16777619)&0xffffffff; h^=c
    return h
GROUP={'Race_Win':0x2b04153f,'Race_Lose':0,'Taunt':0}
# the lines for each moment, best first; a slot past the end repeats from the start
WANT={'Race_Win':'goal_top_1 goal_top_2 goal_high_1 goal_high_2 common_elated common_happy','Race_Lose':'goal_low_1 goal_low_2 goal_middle_1 common_regretable common_discontent',
 'Taunt':'characterselect common_incite startboost_1 startboost_3 use_item_attack_1 use_item_attack_2','React_Postitive':'common_happy common_elated boost_high_1 boost_high_2 hit_item_1 hit_item_2 boost_mid_1 stunt_second',
 'Overtake':'overtake_1 overtake_2 overtake_rival push_1 push_2 common_incite','React_Negative':'fail_item_damage_1 fail_item_damage_2 fail_damage_1 fail_damage_2 fail_spin_1 fail_spin_2 fail_wall_1 fail_push_1 courseout_1'}
WANT={k:v.split() for k,v in WANT.items()}
STEP=[7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,107,118,130,143,157,173,190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,876,963,1060,1166,1282,1411,1552,1707,1878,2066,2272,2499,2749,3024,3327,3660,4026,4428,4871,5358,5894,6484,7132,7845,8630,9493,10442,11487,12635,13899,15289,16818,18500,20350,22385,24623,27086,29794,32767]
ADJ=[-1,-1,-1,-1,2,4,6,8]
def ima(x):
    # Wwise IMA, mono: 36-byte blocks of 64 samples (layout: tools/wem_transcode.c)
    x=list(x); x+=[x[-1]]*(-len(x)%64); i=0; out=bytearray()
    for b in range(0,len(x),64):
        h=x[b]; out+=struct.pack('<hBB',h,i,0); n=[]
        for s in x[b+1:b+64]:
            st=STEP[i]; d=s-h; c=min(7,abs(d)*4//st); e=((c*2+1)*st)>>3; h=max(-32768,min(32767,h-e if d<0 else h+e)); n.append(c|(8 if d<0 else 0)); i=max(0,min(88,i+ADJ[c]))
        n.append(0); out+=bytes(n[k]|n[k+1]<<4 for k in range(0,64,2))
    return bytes(out)
def wem(like,x):
    f=A.riff_chunks(like)[b'fmt ']; d=ima(x); b=b'fmt '+struct.pack('<I',24)+f; j=(64-(12+len(b)+16)%64)%64; b+=b'JUNK'+struct.pack('<I',j)+bytes(j)+b'data'+struct.pack('<I',len(d))+d
    return b'RIFF'+struct.pack('<I',4+len(b))+b'WAVE'+b
def loud(x):
    # level of the voiced parts: rms of the louder half of its 20 ms pieces
    r=sorted(sum(v*v for v in x[i:i+960])/960 for i in range(0,len(x)-960,960)); r=r[len(r)//2:]; return (sum(r)/len(r))**.5
def own_bank(z='out/SAARTplus.zip'):
    """Rouge's own bank and streams beside Amy's: every id defined in Amy's bank renumbered."""
    import zipfile
    zf=zipfile.ZipFile(z); rd=lambda n:A.read_pck(zf.read('data/common/data/sound/%s.pck'%n)); B=rd('SoundBanks'); S=rd('StreamsMulti'); L=lines(); G=groups()
    i,l,b=next(x for x in B['banks'] if x[0]==fnv('Cvo_Amy')); O=A.hirc_objects(A.bank_chunks_dict(b)[b'HIRC']); st={q:(l2,w) for q,l2,w in S['streams']}
    ids={o for t,o,x in O}; ids|={q for v in G.values() for q in v}; ids-={fnv('CHVO_Amy')}; M={o:fnv('rouge_%08x'%o) for o in ids}; M[fnv('Cvo_Amy')]=fnv('Cvo_Rouge'); M[fnv('CHVO_Amy')]=fnv('CHVO_Rouge')
    used={x[0] for x in B['banks']}|set(st); assert not used&set(M.values()) and len(set(M.values()))==len(M)
    nb=bytearray(b); n=0; o=0
    while o<len(nb)-3:
        v=struct.unpack_from('<I',b,o)[0]
        if v in M: struct.pack_into('<I',nb,o,M[v]); n+=1; o+=4
        else: o+=1
    new=[]
    for g,q in G.items():
        ref=sorted(loud(A.ima_decode(st[x][1])[2]) for x in q)[len(q)//2]
        for x,k in zip(q,WANT[g]):
            w=wave.open(L[k][0]); p=array.array('h',w.readframes(w.getnframes())); f=min(ref/loud(p),32000/max(map(abs,p))); new.append((M[x],st[x][0],wem(st[x][1],[int(v*f) for v in p])))
    print('  own voice bank: %d ids changed in %d places, %d lines'%(len(M),n,len(new)))
    return {'data/common/data/sound/SoundBanks.pck':A.write_pck(B['langmap'],B['banks']+[(fnv('Cvo_Rouge'),l,bytes(nb))],B['streams']),'data/common/data/sound/StreamsMulti.pck':A.write_pck(S['langmap'],S['banks'],S['streams']+new)}
def lines():
    L={}
    for f in sorted(os.listdir(D)):
        m=re.search(r'voice_rou_(\w+)',f)
        if m: L.setdefault(m.group(1),[]).append(D+f)
    return L
def groups():
    P=A.read_pck(open('out/audio/SoundBanks.pck','rb').read()); b=next(b for i,l,b in P['banks'] if i==fnv('Cvo_Amy')); O=A.hirc_objects(A.bank_chunks_dict(b)[b'HIRC'])
    src={i:[(q,s) for o,pl,s,q in A.sources(t,x)][0][0] for t,i,x in O if t==2}; dlg=next(x for t,i,x in O if t==15); con={i:x for t,i,x in O if t==5}; out={}
    for n in WANT:
        o=dlg.find(struct.pack('<I',fnv(n))); c=struct.unpack_from('<I',dlg,o+4)[0]; x=con[c]
        out[n]=sorted({q for k,q in src.items() if struct.pack('<I',k) in x})
    return out
if __name__=='__main__': own_bank()
