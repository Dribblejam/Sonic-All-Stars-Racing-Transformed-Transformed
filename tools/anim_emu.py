"""The Android library's own animation decoder, SumoAnimEvaluate (ELF 0x6a82d8), run in Unicorn on a MINA blob: joint
transforms (quaternion, translation, scale: 12 floats per joint) at a frame. Used by tools/tests/anim_check.py to check
converted Vita animations against the Android copies. The library is read from original/ at run time.
SumoAnimEvaluate(out, floats, MINA, chunk, frame in chunk, t): chunk = MINA + entry[+0xc] of the chunk table at
+0x3a + u16[+0x3a] (16-byte entries {first frame, .., .., offset}); its libm imports (SetSlerp: acosf, sinf) are
answered in Python."""
import struct, sys
from elftools.elf.elffile import ELFFile
from unicorn import *
from unicorn.arm_const import *
import os
LIB=os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so')
class Emu:
    def __init__(self):
        f=open(LIB,'rb'); e=ELFFile(f)
        self.mu=mu=Uc(UC_ARCH_ARM,UC_MODE_ARM)
        top=0
        for s in e.iter_segments():
            if s['p_type']=='PT_LOAD': top=max(top,s['p_vaddr']+s['p_memsz'])
        mu.mem_map(0,(top+0xfffff)&~0xfffff)
        for s in e.iter_segments():
            if s['p_type']=='PT_LOAD':
                f.seek(s['p_offset']); mu.mem_write(s['p_vaddr'],f.read(s['p_filesz']))
        self.STACK=0x40000000; mu.mem_map(self.STACK-0x100000,0x100000)
        self.DATA=0x50000000; mu.mem_map(self.DATA,0x400000)
        self.RET=0x60000000; mu.mem_map(self.RET,0x1000)
        # enable VFP/NEON
        mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2)|(0xf<<20))
        mu.reg_write(UC_ARM_REG_FPEXC,0x40000000)
        import math, re
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
        plt=e.get_section_by_name('.plt'); rel=e.get_section_by_name('.rel.plt'); sym=e.get_section(rel['sh_link'])
        got={r['r_offset']:sym.get_symbol(r['r_info_sym']).name for r in rel.iter_relocations()}
        md=Cs(CS_ARCH_ARM,CS_MODE_ARM)
        self.plt={}
        for pa in range(plt['sh_addr']+20, plt['sh_addr']+plt['sh_size'], 12):
            f.seek(pa-plt['sh_addr']+plt['sh_offset']); v=None
            for i in md.disasm(f.read(12),pa):
                m=re.findall(r'#(0x[0-9a-f]+|\d+)',i.op_str)
                if i.mnemonic=='add' and 'pc' in i.op_str: v=pa+8+int(m[0],0)
                elif i.mnemonic=='add' and v is not None: v+=int(m[0],0)
                elif i.mnemonic.startswith('ldr') and v is not None: v+=int(m[0],0)
            if v in got: self.plt[pa]=got[v]
        F=lambda r: struct.unpack('<f',struct.pack('<I',r))[0]
        B=lambda x: struct.unpack('<I',struct.pack('<f',x))[0]
        fns={'acosf':lambda a:math.acos(max(-1,min(1,F(a)))),'sinf':lambda a:math.sin(F(a)),'cosf':lambda a:math.cos(F(a)),
             'sqrtf':lambda a:math.sqrt(max(0,F(a))),'atan2f':None}
        def hook(mu,addr,size,ud):
            name=self.plt.get(addr)
            r0,r1=mu.reg_read(UC_ARM_REG_R0),mu.reg_read(UC_ARM_REG_R1)
            if name=='atan2f': res=B(math.atan2(F(r0),F(r1)))
            elif name in fns: res=B(fns[name](r0))
            else: raise RuntimeError('unemulated import '+str(name))
            mu.reg_write(UC_ARM_REG_R0,res); mu.reg_write(UC_ARM_REG_PC,mu.reg_read(UC_ARM_REG_LR))
        for pa in self.plt: mu.hook_add(UC_HOOK_CODE,hook,begin=pa,end=pa)
    def evaluate(self, mina, frame, t, nbones, chunk=None):
        mu=self.mu
        hdr_frames=struct.unpack_from('<H',mina,0x18)[0]
        nchunks=struct.unpack_from('<H',mina,0x1a)[0]
        tab=0x3a+struct.unpack_from('<H',mina,0x3a)[0]
        ent=[struct.unpack_from('<4I',mina,tab+16*k) for k in range(nchunks)]
        k=chunk if chunk is not None else (max(i for i,e in enumerate(ent) if e[0]<=frame) if ent else 0)
        chunk_off=ent[k][3]
        mina_at=self.DATA+0x1000
        mu.mem_write(self.DATA,b'\0'*0x400000)
        mu.mem_write(mina_at,mina)
        out=self.DATA+0x300000; floats=self.DATA+0x380000  # (were +0x100000 / +0x200000: over the end of a MINA past 1 MB - Graffiti City's traffic, 1.34 MB)
        assert len(mina)<0x2ff000 if hasattr(mina,'__len__') else True
        sp=self.STACK-0x1000
        mu.mem_write(sp,struct.pack('<If',frame,t))
        mu.reg_write(UC_ARM_REG_SP,sp)
        mu.reg_write(UC_ARM_REG_R0,out); mu.reg_write(UC_ARM_REG_R1,floats)
        mu.reg_write(UC_ARM_REG_R2,mina_at); mu.reg_write(UC_ARM_REG_R3,mina_at+chunk_off)
        mu.reg_write(UC_ARM_REG_LR,self.RET)
        mu.emu_start(0x6a82d8,self.RET,count=2000000)
        o=mu.mem_read(out,0x30*nbones)
        return [struct.unpack_from('<12f',o,0x30*j) for j in range(nbones)]
