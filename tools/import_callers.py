"""List the functions that call given imports directly (A32 BL/BLX/B to the PLT stub).

usage: python tools/import_callers.py open fopen mmap ...     (no names: summary count for every import)
Addresses are ELF vaddrs (guest/Ghidra address = vaddr + 0x10000).
"""
import struct
import sys
from collections import defaultdict

from elfmap import ElfMap


def scan(m):
    text = m.sections[".text"]
    base, data = text["sh_addr"], m.read(text["sh_addr"], text["sh_size"])
    by_import = defaultdict(set)
    for off in range(0, len(data) - 3, 4):
        w = struct.unpack_from("<I", data, off)[0]
        if (w >> 28) == 0xF or ((w >> 25) & 7) != 5:  # B/BL (cond != 1111)
            continue
        imm = w & 0xFFFFFF
        if imm & 0x800000:
            imm -= 1 << 24
        tgt = base + off + 8 + imm * 4
        if tgt in m.plt:
            f = m.func_at(base + off)
            by_import[m.plt[tgt]].add(f if f is not None else f"?{base + off:x}")
    return by_import


def main():
    m = ElfMap()
    by = scan(m)
    if len(sys.argv) == 1:
        for name in sorted(by):
            print(f"{len(by[name]):5d}  {name}")
        return
    for name in sys.argv[1:]:
        fs = sorted(by.get(name, ()), key=str)
        print(f"== {name}: {len(fs)} caller functions")
        for f in fs:
            print("   ", m.name(f) if isinstance(f, int) else f)


if __name__ == "__main__":
    main()
