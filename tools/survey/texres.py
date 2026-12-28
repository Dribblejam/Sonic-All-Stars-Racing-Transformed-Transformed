# Compare texture resolution and format per texture (matched by name hash) between a Vita scene and its Android
# counterpart. usage: python tools/survey/texres.py <vita path> <android OBB path> [...pairs]
import sys,os,struct,zipfile,collections
sys.path.insert(0,'tools')
import vita_pack
obb=zipfile.ZipFile('original/obb/'+[f for f in os.listdir('original/obb') if f.endswith('.obb')][0])
VF={0x0c:'RGBA8',0x85:'DXT1',0x86:'DXT3',0x87:'DXT5',0x1b:'F16'}
AF={1:'RGBA8',2:'L8',4:'DXT1',5:'DXT3',6:'DXT5',25:'ETC1'}
def tex_vita(cpu):
    d={}
    for o,t,v,size,gp,gs in vita_pack.scene_chunks(cpu):
        if t==0x0c82d1d6:
            w=struct.unpack_from('<18I',cpu,o); d[w[8]]=(w[11],w[12],w[15],VF.get(w[17]>>24,hex(w[17])), cpu[o+0x78:cpu.index(b'\0',o+0x78)].decode('latin-1'))
    return d
def tex_android(cpu):
    d={}
    for o,t,v,size,gp,gs in vita_pack.scene_chunks(cpu):
        if t==0x0c82d1d6:
            w=struct.unpack_from('<16I',cpu,o); d[w[8]]=(w[11],w[12],w[15],AF.get(w[14],str(w[14])))
    return d
for vp,ap in zip(sys.argv[1::2],sys.argv[2::2]):
    V=tex_vita(vita_pack.mux_streams(vita_pack.read_file('vita_data',vp))[0]); A=tex_android(obb.read(ap))
    c=collections.Counter(); ex=[]
    for h in set(V)&set(A):
        (vw,vh,vm,vf,nm),(aw,ah,am,af)=V[h],A[h]
        k='vita larger' if vw*vh>aw*ah else 'android larger' if vw*vh<aw*ah else 'same size'
        c[k]+=1; c[f'{vf}->{af}']+=0
        if k=='vita larger' and len(ex)<6: ex.append(f'{nm.split("/")[-1]}: vita {vw}x{vh} {vf}, android {aw}x{ah} {af}')
    fm=collections.Counter((V[h][3],A[h][3]) for h in set(V)&set(A))
    print(vp, '| matched', len(set(V)&set(A)), dict((k,v) for k,v in c.items() if v), '| vita-only', len(set(V)-set(A)), 'android-only', len(set(A)-set(V)))
    print('   formats vita->android:', dict(fm.most_common(6)))
    for e in ex: print('   ', e)
