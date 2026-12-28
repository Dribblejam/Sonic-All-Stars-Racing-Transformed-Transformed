"""M3 verification: compare the runtime loader's guest image with an independent Unicorn mapping.

1. Builds the guest image in Unicorn from scratch with the same rules as runtime/elf_loader.cpp,
   but through a separate implementation (pyelftools section headers instead of PT_DYNAMIC,
   Unicorn mem_read/mem_write instead of host memory).
2. Compares the region list, the import table and every byte of every region with the dump
   written by build/loader_dump.exe. Prints SHA-256 per segment / region for both sides.
3. Executes every PLT stub in Unicorn and checks it traps on the UDF trampoline of the import
   that the stub's GOT slot belongs to.

usage: python tools/loader_check.py <dump_dir>    (dump_dir from: loader_dump <lib.so> <dump_dir>)
"""
import csv
import hashlib
import os
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_MODE_ARM, Uc, UcError
from unicorn.arm_const import UC_ARM_REG_PC

sys.path.insert(0, os.path.dirname(__file__))
from elfmap import MAIN_LIB, ElfMap  # noqa: E402  (PLT stub decoding from M1)

# Layout: mirrors runtime/guest_layout.h; checked against the dump's layout.txt below.
PAGE = 0x1000
IMAGE_BASE = 0x00010000
IMPORT_CODE_BASE, IMPORT_CODE_STRIDE, IMPORT_CODE_SIZE = 0x00C00000, 4, 0x10000
IMPORT_DATA_BASE, IMPORT_DATA_STRIDE, IMPORT_DATA_SIZE = 0x00C10000, 0x1000, 0x40000

R_ARM_GLOB_DAT, R_ARM_JUMP_SLOT, R_ARM_RELATIVE = 21, 22, 23


def udf(imm):
    return 0xE7F000F0 | ((imm & 0xFFF0) << 4) | (imm & 0xF)


def down(v):
    return v & ~(PAGE - 1)


def up(v):
    return (v + PAGE - 1) & ~(PAGE - 1)


def build_unicorn(path):
    raw = open(path, "rb").read()
    elf = ELFFile(open(path, "rb"))
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    regions, segs = [], []
    for seg in elf.iter_segments():
        h = seg.header
        if h.p_type != "PT_LOAD":
            continue
        start = down(IMAGE_BASE + h.p_vaddr)
        size = up(IMAGE_BASE + h.p_vaddr + h.p_memsz) - start
        uc.mem_map(start, size)  # Unicorn zero-fills new mappings
        uc.mem_write(IMAGE_BASE + h.p_vaddr, raw[h.p_offset:h.p_offset + h.p_filesz])
        regions.append((start, size, f"PT_LOAD@{h.p_vaddr:#x}"))
        segs.append(h)

    dynsym = elf.get_section_by_name(".dynsym")
    syms = list(dynsym.iter_symbols())
    rels = []
    for name in (".rel.dyn", ".rel.plt"):
        rels += [(r["r_offset"], r["r_info_type"], r["r_info_sym"])
                 for r in elf.get_section_by_name(name).iter_relocations()]

    # Imports: undefined symbols referenced by GLOB_DAT/JUMP_SLOT, by dynsym index.
    used = {}
    for off, t, si in rels:
        if t == R_ARM_RELATIVE:
            continue
        assert t in (R_ARM_GLOB_DAT, R_ARM_JUMP_SLOT), f"reloc type {t}"
        s = syms[si]
        assert s["st_shndx"] == "SHN_UNDEF", s.name
        kind = "code" if t == R_ARM_JUMP_SLOT or s["st_info"]["type"] == "STT_FUNC" else "data"
        assert kind == "code" or s["st_info"]["type"] == "STT_OBJECT", s.name
        e = used.setdefault(si, {"name": s.name, "kind": kind, "weak": int(s["st_info"]["bind"] == "STB_WEAK"),
                                 "relocs": 0})
        assert e["kind"] == kind
        e["relocs"] += 1
    nc = nd = 0
    for si in sorted(used):
        e = used[si]
        if e["kind"] == "code":
            e["addr"] = IMPORT_CODE_BASE + nc * IMPORT_CODE_STRIDE
            nc += 1
        else:
            e["addr"] = IMPORT_DATA_BASE + nd * IMPORT_DATA_STRIDE
            nd += 1
    uc.mem_map(IMPORT_CODE_BASE, IMPORT_CODE_SIZE)
    uc.mem_map(IMPORT_DATA_BASE, IMPORT_DATA_SIZE)
    regions += [(IMPORT_CODE_BASE, IMPORT_CODE_SIZE, "import_code"), (IMPORT_DATA_BASE, IMPORT_DATA_SIZE, "import_data")]
    tramp = b"".join(struct.pack("<I", udf(i if i < nc else 0xFFFF)) for i in range(IMPORT_CODE_SIZE // 4))
    uc.mem_write(IMPORT_CODE_BASE, tramp)

    counts = {R_ARM_RELATIVE: 0, R_ARM_JUMP_SLOT: 0, R_ARM_GLOB_DAT: 0}
    for off, t, si in rels:
        p = IMAGE_BASE + off
        if t == R_ARM_RELATIVE:
            v = struct.unpack("<I", uc.mem_read(p, 4))[0]
            uc.mem_write(p, struct.pack("<I", (v + IMAGE_BASE) & 0xFFFFFFFF))
        else:
            uc.mem_write(p, struct.pack("<I", used[si]["addr"]))
        counts[t] += 1
    return uc, regions, segs, used, counts


def sha(b):
    return hashlib.sha256(b).hexdigest()


def main(dump):
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + msg)
        ok &= bool(cond)

    layout = dict(l.split() for l in open(os.path.join(dump, "layout.txt")))
    mine = {"page_size": PAGE, "image_base": IMAGE_BASE, "import_code_base": IMPORT_CODE_BASE,
            "import_code_stride": IMPORT_CODE_STRIDE, "import_code_size": IMPORT_CODE_SIZE,
            "import_data_base": IMPORT_DATA_BASE, "import_data_stride": IMPORT_DATA_STRIDE,
            "import_data_size": IMPORT_DATA_SIZE}
    check(all(int(layout[k], 16) == v for k, v in mine.items()) and len(layout) == len(mine),
          "layout constants identical")

    uc, regions, segs, used, counts = build_unicorn(MAIN_LIB)
    print(f"unicorn: RELATIVE {counts[R_ARM_RELATIVE]}, JUMP_SLOT {counts[R_ARM_JUMP_SLOT]}, "
          f"GLOB_DAT {counts[R_ARM_GLOB_DAT]}, imports {len(used)}")

    theirs = []
    for line in open(os.path.join(dump, "regions.txt")):
        a, s, n = line.split()
        theirs.append((int(a, 16), int(s, 16), n))
    check(sorted(theirs) == sorted(regions), f"region list identical ({len(regions)} regions)")

    print(f"\n{'region':22} {'start':>10} {'size':>10}  sha256 (runtime loader) / (unicorn)")
    total = 0
    for start, size, name in sorted(regions):
        a = open(os.path.join(dump, f"region_{start:08x}.bin"), "rb").read()
        b = bytes(uc.mem_read(start, size))
        same = a == b
        total += size
        print(f"{name:22} {start:#010x} {size:#010x}  {sha(a)}\n{'':45}{sha(b)}  {'IDENTICAL' if same else 'DIFFERENT'}")
        if not same:
            diffs = [i for i in range(0, size, 4) if a[i:i + 4] != b[i:i + 4]]
            print(f"   {len(diffs)} differing words, first at {[hex(start + i) for i in diffs[:8]]}")
        check(same, f"{name} byte-identical ({size} bytes)")
    print(f"total compared: {total} bytes")

    print("\nper ELF segment, exact [vaddr, vaddr+memsz) at guest base:")
    for h in segs:
        g = IMAGE_BASE + h.p_vaddr
        r = next(r for r in sorted(theirs) if r[0] <= g < r[0] + r[1])
        a = open(os.path.join(dump, f"region_{r[0]:08x}.bin"), "rb").read()[g - r[0]:g - r[0] + h.p_memsz]
        b = bytes(uc.mem_read(g, h.p_memsz))
        print(f"  PT_LOAD vaddr {h.p_vaddr:#x} memsz {h.p_memsz:#x} flags {h.p_flags}: {sha(a)} {'==' if a == b else '!='} {sha(b)}")
        check(a == b, f"segment {h.p_vaddr:#x} identical")

    rows = list(csv.DictReader(open(os.path.join(dump, "imports.csv"))))
    theirs_imp = {(int(r["sym_index"]), r["name"], r["kind"], int(r["weak"]), int(r["guest_addr"], 16), int(r["relocs"]))
                  for r in rows}
    mine_imp = {(si, e["name"], e["kind"], e["weak"], e["addr"], e["relocs"]) for si, e in used.items()}
    check(theirs_imp == mine_imp and len(rows) == len(used), f"import table identical ({len(used)} entries)")

    # End-to-end: every PLT stub, executed in Unicorn, must trap on its own import's UDF.
    m = ElfMap()
    by_name = {e["name"]: e for e in used.values()}
    bad = []
    for stub, name in sorted(m.plt.items()):
        try:
            uc.emu_start(IMAGE_BASE + stub, 0xFFFFFFFF, count=8)
            pc = uc.reg_read(UC_ARM_REG_PC)
            bad.append((hex(stub), name, "no trap", hex(pc)))
            continue
        except UcError:
            pc = uc.reg_read(UC_ARM_REG_PC)
        e = by_name.get(name)
        insn = struct.unpack("<I", uc.mem_read(pc, 4))[0]
        idx = (e["addr"] - IMPORT_CODE_BASE) // 4 if e else None
        if not e or pc != e["addr"] or insn != udf(idx):
            bad.append((hex(stub), name, hex(pc)))
    check(len(m.plt) == 321 and not bad, f"all {len(m.plt)} PLT stubs trap on their own import trampoline {bad[:5]}")

    # Sanity: relocated .init_array entries point at known function starts.
    init = [struct.unpack("<I", uc.mem_read(IMAGE_BASE + 0x908f28 + 4 * i, 4))[0] for i in range(0x1e8 // 4)]
    nonzero = [v for v in init if v]
    # Known starts = exported FUNC symbols, exidx starts, and M1's unexported code starts
    # (static constructors such as _INIT_3 have no dynsym entry).
    starts = set(m.funcs) | set(m.exidx_starts())
    starts |= {int(r["start"], 16) for r in csv.DictReader(open(os.path.join("analysis", "unnamed_code.csv")))}
    known = sum(1 for v in nonzero if (v - IMAGE_BASE) & ~1 in starts)
    check(len(init) == 122 and init[-1] == 0 and len(nonzero) == 121 and known == 121,
          f".init_array: {len(nonzero)} constructors + NULL, {known} at known function starts")

    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else os.path.join("build", "m3")))
