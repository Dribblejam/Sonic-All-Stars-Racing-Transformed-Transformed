"""Find code addresses computed PC-relatively (ldr rS,=lit ; add rD,pc,rS) in the main library.

These are address-taken functions (pthread start routines, callbacks, static thunks) that have
no relocation, so a data-section scan cannot see them. The guest->host function table must
include them. Writes analysis/pcrel_code_addrs.csv.

usage: python tools/pcrel_code_addrs.py <ghidra_export_dir>
"""
import csv
import re
import sys

from elfmap import ElfMap

csv.field_size_limit(1 << 30)


def main(export):
    m = ElfMap()
    d = 0x10000
    rows = []
    window = []  # last few (addr, text, thumb)
    data_ptrs = {int(r["target"], 16) for r in csv.DictReader(open("analysis/code_pointers_in_data.csv"))}
    with open(f"{export}/instructions.tsv") as fh:
        next(fh)
        for line in fh:
            p = line.rstrip("\n").split("\t")
            a = int(p[0], 16) - d
            tx = p[6]
            thumb = p[2] == "1"
            mm = re.match(r"add (r\d+),pc,(r\d+)$", tx) or re.match(r"add (r\d+),(r\d+),pc$", tx)
            if mm is None and thumb:
                mm2 = re.match(r"add (r\d+),pc$", tx)
                if mm2:
                    mm = mm2
            if mm:
                src = mm.group(2) if mm.lastindex >= 2 else mm.group(1)
                for wa, wt, _ in reversed(window):
                    lm = re.match(r"ldr " + src + r",\[0x([0-9a-f]+)\]$", wt)
                    if lm:
                        lit = m.u32(int(lm.group(1), 16) - d)
                        v = (a + (4 if thumb else 8) + lit) & 0xFFFFFFFF
                        if m.in_text(v & ~1):
                            rows.append({
                                "site": f"{a:08x}", "func": m.name(a) or "", "target": f"{v & ~1:08x}",
                                "target_mode_bit": v & 1, "target_name": m.name(v) or "",
                                "target_is_dynsym": int((v & ~1) in m.funcs),
                                "also_in_data_ptrs": int((v & ~1) in data_ptrs),
                            })
                        break
                    if re.match(src + r"\b", wt.partition(" ")[2]):
                        break  # src redefined by something else
            window.append((a, tx, thumb))
            if len(window) > 8:
                window.pop(0)
    with open("analysis/pcrel_code_addrs.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    t = {r["target"] for r in rows}
    hidden = {r["target"] for r in rows if r["target_is_dynsym"] == 0 and r["also_in_data_ptrs"] == 0}
    print(f"pc-relative code address computations: {len(rows)} sites, {len(t)} distinct targets; "
          f"not exported and not in any data pointer: {len(hidden)}")
    for x in sorted(hidden)[:12]:
        print("  ", x, m.name(int(x, 16)) or "")


if __name__ == "__main__":
    main(sys.argv[1])
