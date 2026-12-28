import sys,re,struct; sys.path.insert(0,'tools')
import vita_pack,pc_model,vita_convert as vc,saartplus_build as B
def load(base): return vc.read_scene(vita_pack.read_file(B.PC,base+'.cpu.spc'),vita_pack.read_file(B.PC,base+'.gpu.spc'))
if __name__=='__main__':
    for base in ('localcharacters/amy/amy','characters/amy/amy','fecharacters/amy_fe/amy_fe'):
        if not vita_pack.find(B.PC,base+'.cpu.spc'): print(base,'none'); continue
        pc=load(base); print('=====',base,len(pc),pc_model.racer_models(pc))
        mats={r.name_hash:r for r in pc if r.type==vc.MATERIAL_TYPE}; texs={r.name_hash:r for r in pc if r.type==vc.TEXTURE_TYPE}
        nm=lambda r: (re.findall(rb'[\w./\\|:-]{6,}',r.payload) or [b'?'])
        for r in pc:
            if r.type!=vc.MODEL_TYPE: continue
            n=re.search(rb'se_entity_\w+\.model',r.payload); n=n.group().decode() if n else '?'
            p=r.payload; res=struct.unpack_from('<I',p,12)[0]; m=struct.unpack_from('<24I',p,res); fix=dict(r.fixups)
            segs=[struct.unpack_from('<14I',p,m[10]+56*k) for k in range(m[9])]
            sk=[k for k,w in enumerate(segs) if w[11]]
            print('--',n,'segs',m[9],'skinned',len(sk),'hdr',m)
            if not sk or re.search('car|boat|plane|transf',n): continue
            ml=[struct.unpack_from('<I',p,o)[0] for o,i in sorted(r.fixups) if i>>4==vc.MATERIAL_TYPE]
            for k,w in enumerate(segs):
                h=struct.unpack_from('<11I',p,w[5]) if w[11] else ()
                ix=struct.unpack_from('<11I',p,w[10])
                mt=mats.get(ml[w[1]]) if w[1]<len(ml) else None
                print('  seg',k,w,'head',h,'ix',ix[3:7],nm(mt)[-1:] if mt else None)
            o=m[11]
            while True:
                t,s=struct.unpack_from('<HH',p,o); print('   cmd',t,s,struct.unpack_from('<%dH'%((s-4)//2),p,o+4) if s>4 else '')
                if t==2 or not s: break
                o+=s
            for h in ml:
                mt=mats.get(h)
                if not mt: print('  mat %08x missing'%h); continue
                print('  mat %08x'%h,[x.decode('latin1') for x in nm(mt)][:6])
                for f,t in mt.fixups:
                    v=struct.unpack_from('<I',mt.payload,f)[0]
                    if v in texs: 
                        x=texs[v]; print('      tex %08x'%v,nm(x)[-1:],len(x.gpu),x.payload[:0],struct.unpack_from('<16I',x.payload,0))
