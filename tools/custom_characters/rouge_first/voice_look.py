import sys,struct,re,collections; sys.path.insert(0,'tools')
import vita_audio as A
P={k:A.read_pck(open('out/audio/%s.pck'%k,'rb').read()) for k in ('SoundBanks','StreamsEng','StreamsMulti')}
def fnv(s):
    h=2166136261
    for c in s.lower().encode(): h=(h*16777619)&0xffffffff; h^=c
    return h
b=next(b for i,l,b in P['SoundBanks']['banks'] if i==fnv('Cvo_Amy')); O=A.hirc_objects(A.bank_chunks_dict(b)[b'HIRC'])
where={k:{s:(l,w) for s,l,w in P[k]['streams']} for k in ('StreamsEng','StreamsMulti')}
src={i:[(q,s,pl) for o,pl,s,q in A.sources(t,body)][0] for t,i,body in O if t==2}
print('in Eng',sum(q in where['StreamsEng'] for q,_,_ in src.values()),'in Multi',sum(q in where['StreamsMulti'] for q,_,_ in src.values()),'st',collections.Counter(s for _,s,_ in src.values()))
q=next(iter(src.values()))[0]; k=next((k for k in where if q in where[k]),None); 
if k:
    w=where[k][q][1]; print(k,'lang',P[k]['langs'],where[k][q][0],{t:(v.hex() if len(v)<70 else len(v)) for t,v in A.riff_chunks(w).items()},len(w))
for t,i,body in O:
    if t==5: print('container',hex(i),'kids',sum(struct.pack('<I',x) in body for x in src))
    if t==15: print('dialogue',hex(i),len(body),body.hex())
    if t==7: print('mixer',hex(i),body.hex()[:80])
# names: every string in the binaries / data hashed
txt=set()
import glob,zipfile
for f in ['original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so','original/lib/armeabi-v7a/libJavaToNative_Android_10.so']:
    try: txt|=set(re.findall(rb'[A-Za-z][A-Za-z0-9_]{1,50}',open(f,'rb').read()))
    except Exception as e: print(e)
N={fnv(s.decode()):s.decode() for s in txt}
for t,i,body in O:
    if t==15:
        for o in range(0,len(body)-3):
            v=struct.unpack_from('<I',body,o)[0]
            if v in N and v>65536: print(o,hex(v),N[v])
