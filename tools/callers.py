"""Print the caller tree (direct calls/jumps + data pointers) of a symbol, from the Ghidra export.

usage: python tools/callers.py <ghidra_export_dir> <symbol|0xaddr> [depth]
"""
import csv
import sys
from collections import defaultdict

from elfmap import ElfMap

csv.field_size_limit(1 << 30)


def main(export, key, depth=3):
    m = ElfMap()
    delta = 0x10000
    callers = defaultdict(set)
    with open(f"{export}/instructions.tsv") as fh:
        next(fh)
        for line in fh:
            p = line.rstrip("\n").split("\t")
            if len(p) < 8 or not p[7] or p[3] == "-":
                continue
            for r in p[7].split(","):
                t, _, a = r.partition("@")
                if ("CALL" in t or "JUMP" in t) and a[:1].isdigit():
                    try:
                        callers[int(a, 16) - delta].add(int(p[3], 16) - delta)
                    except ValueError:
                        pass
    for r in csv.DictReader(open("analysis/code_pointers_in_data.csv")):
        callers[int(r["target"], 16)].add(("data", r["where"], r["container"]))
    if key.startswith("0x"):
        roots = [int(key, 16)]
    else:
        roots = [a for a, v in m.funcs.items() if v[0] == key]
    seen = set()

    def walk(a, d):
        for c in sorted(callers.get(a, ()), key=str):
            if isinstance(c, tuple):
                print("  " * d + f"<- data {c[1]} {c[2]}")
                continue
            print("  " * d + f"<- {c:08x} {m.name(c) or ''}")
            if d < depth and c not in seen:
                seen.add(c)
                walk(c, d + 1)

    for r in roots:
        print(f"{r:08x} {m.name(r)}")
        walk(r, 1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 3)
