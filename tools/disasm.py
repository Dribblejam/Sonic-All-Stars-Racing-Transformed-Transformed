"""Disassemble one function (by name or 0xaddr) from the main library with symbolized targets.

usage: python tools/disasm.py android_main [more names...]
"""
import sys

from capstone import CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB, Cs

from elfmap import ElfMap


def disasm(m, key):
    if key.startswith("0x"):
        addr = int(key, 16)
        if addr in m.funcs:
            name, size, thumb = m.funcs[addr]
        else:  # unnamed (static) function: A32 up to the next symbol start
            nxt = min(a for a in m.funcs if a > addr)
            name, size, thumb = f"sub_{addr:x}", nxt - addr, False
    else:
        hits = [a for a, v in m.funcs.items() if v[0] == key]
        if not hits:
            print(f"no symbol {key}")
            return
        addr = hits[0]
        name, size, thumb = m.funcs[addr]
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB if thumb else CS_MODE_ARM)
    print(f"; {name} @ {addr:08x} size {size} {'T32' if thumb else 'A32'}")
    for ins in cs.disasm(m.read(addr, size), addr):
        note = ""
        if ins.mnemonic.startswith(("bl", "b")) and ins.op_str.startswith("#"):
            t = int(ins.op_str[1:], 16)
            note = m.name(t) or ""
        elif "[pc" in ins.op_str and ins.mnemonic.startswith("ldr"):
            # literal pool load
            try:
                disp = int(ins.op_str.split("#")[1].rstrip("]!"), 16) if "#" in ins.op_str else 0
                pc = (ins.address + (4 if thumb else 8)) & ~3
                lit = pc + disp
                v = m.u32(lit)
                note = f"=0x{v:08x}"
            except ValueError:
                pass
        print(f"{ins.address:08x}  {ins.mnemonic:8} {ins.op_str:36} {note}")
    print()


if __name__ == "__main__":
    m = ElfMap()
    for k in sys.argv[1:]:
        disasm(m, k)
