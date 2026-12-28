"""Read-only view of an ARM ELF shared object: bytes by vaddr, symbols, PLT and relocations.

Used by the analysis scripts. Reads only from the path given; never writes next to it.
"""
import bisect
import struct

from elftools.elf.elffile import ELFFile

MAIN_LIB = "original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so"

R_ARM_ABS32 = 2
R_ARM_GLOB_DAT = 21
R_ARM_JUMP_SLOT = 22
R_ARM_RELATIVE = 23


class ElfMap:
    def __init__(self, path=MAIN_LIB):
        self.path = path
        with open(path, "rb") as fh:
            self.raw = fh.read()
        self.elf = ELFFile(open(path, "rb"))
        self.sections = {s.name: s for s in self.elf.iter_sections() if s.name}
        self.segments = [s for s in self.elf.iter_segments() if s["p_type"] == "PT_LOAD"]

        # Symbols. Low bit of a FUNC value marks Thumb.
        self.funcs = {}      # addr (even) -> (name, size, thumb)
        self.objects = {}    # addr -> (name, size)
        self.imports = []    # names of undefined symbols, in dynsym order
        self.labels = {}     # addr -> name for untyped symbols inside .text
        dynsym = self.sections[".dynsym"]
        self.dynsym = list(dynsym.iter_symbols())
        for s in self.dynsym:
            t = s["st_info"]["type"]
            if s["st_shndx"] == "SHN_UNDEF":
                if s.name:
                    self.imports.append(s.name)
                continue
            v = s["st_value"]
            if t == "STT_FUNC":
                a = v & ~1
                # Keep the first name seen for aliased addresses (D1/D2 etc.).
                self.funcs.setdefault(a, (s.name, s["st_size"], bool(v & 1)))
            elif t == "STT_NOTYPE" and s["st_shndx"] == self._text_index():
                # hand-written assembly labels exported without a type (e.g. skinning3_dmr)
                self.labels[v & ~1] = s.name
            elif t == "STT_OBJECT":
                self.objects.setdefault(v, (s.name, s["st_size"]))
        self.func_addrs = sorted(self.funcs)
        self.obj_addrs = sorted(self.objects)

        # Relocations: offset -> (type, symbol name or None).
        self.relocs = {}
        for name in (".rel.dyn", ".rel.plt"):
            sec = self.sections.get(name)
            if sec is None:
                continue
            for r in sec.iter_relocations():
                t = r["r_info_type"]
                si = r["r_info_sym"]
                sym = self.dynsym[si].name if si else None
                self.relocs[r["r_offset"]] = (t, sym)

        # PLT stub address -> import name, by decoding each 12-byte stub:
        #   add ip, pc, #X ; add ip, ip, #Y ; ldr pc, [ip, #Z]!
        # Stubs called from Thumb carry a 4-byte "bx pc; nop" prefix, so the
        # stride is not fixed: scan every word for the first instruction.
        self.plt = {}
        plt = self.sections[".plt"]
        base = plt["sh_addr"]
        for off in range(20, plt["sh_size"] - 8, 4):
            stub = base + off
            w = [self.u32(stub + 4 * i) for i in range(3)]
            if (w[0] & 0xFFFFF000) != 0xE28FC000:
                continue
            got = stub + 8
            got += _arm_imm(w[0] & 0xFFF)
            got += _arm_imm(w[1] & 0xFFF)
            got += w[2] & 0xFFF
            rel = self.relocs.get(got)
            if rel:
                self.plt[stub] = rel[1]

    def exidx_starts(self):
        """Function start addresses from .ARM.exidx (prel31), with the entry's second word.

        EHABI records one entry per unwindable function, named or not; it proves a start
        address, not the instruction set.
        """
        s = self.sections[".ARM.exidx"]
        out = {}
        for k in range(s["sh_size"] // 8):
            a = s["sh_addr"] + 8 * k
            off = self.u32(a) & 0x7FFFFFFF
            if off & 0x40000000:
                off -= 0x80000000
            out[(a + off) & 0xFFFFFFFF] = self.u32(a + 4)
        return out

    def _text_index(self):
        for i, s in enumerate(self.elf.iter_sections()):
            if s.name == ".text":
                return i
        return None

    # ---- memory ----
    def off(self, vaddr):
        for seg in self.segments:
            if seg["p_vaddr"] <= vaddr < seg["p_vaddr"] + seg["p_filesz"]:
                return seg["p_offset"] + vaddr - seg["p_vaddr"]
        return None

    def read(self, vaddr, n):
        o = self.off(vaddr)
        if o is None:
            return b"\0" * n
        return self.raw[o:o + n]

    def u32(self, vaddr):
        return struct.unpack("<I", self.read(vaddr, 4))[0]

    def section_of(self, vaddr):
        for name, s in self.sections.items():
            if s["sh_addr"] and s["sh_addr"] <= vaddr < s["sh_addr"] + s["sh_size"]:
                return name
        return None

    def in_text(self, vaddr):
        t = self.sections[".text"]
        return t["sh_addr"] <= vaddr < t["sh_addr"] + t["sh_size"]

    # ---- naming ----
    def func_at(self, addr):
        """Containing function start (by symbol extent), or None."""
        i = bisect.bisect_right(self.func_addrs, addr) - 1
        if i < 0:
            return None
        a = self.func_addrs[i]
        size = self.funcs[a][1]
        return a if addr < a + max(size, 1) else None

    def obj_at(self, addr):
        i = bisect.bisect_right(self.obj_addrs, addr) - 1
        if i < 0:
            return None
        a = self.obj_addrs[i]
        return a if addr < a + max(self.objects[a][1], 1) else None

    def name(self, addr):
        addr &= ~1
        if addr in self.plt:
            return self.plt[addr] + "@plt"
        if addr in self.funcs:
            return self.funcs[addr][0]
        if addr in self.labels:
            return self.labels[addr]
        f = self.func_at(addr)
        if f is not None:
            return f"{self.funcs[f][0]}+0x{addr - f:x}"
        o = self.obj_at(addr)
        if o is not None:
            return f"{self.objects[o][0]}+0x{addr - o:x}"
        return None


def _arm_imm(imm12):
    rot = (imm12 >> 8) * 2
    v = imm12 & 0xFF
    return ((v >> rot) | (v << (32 - rot))) & 0xFFFFFFFF if rot else v
