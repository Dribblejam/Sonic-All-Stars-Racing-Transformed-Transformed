"""Check the addresses hard-coded in runtime/overrides.cpp against the library's symbols.

Every `constexpr uint32_t kName = 0x...;  // Symbol::name` and every `fn_XXXXXXXX` used there must match
the exported symbol at that address (guest address = ELF vaddr + 0x10000), and each override address must be
listed in tools/lift_overrides.txt.

usage: python tools/check_overrides.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from elfmap import ElfMap  # noqa: E402

IMAGE_BASE = 0x10000


def main():
    m = ElfMap()
    src = open(os.path.join("runtime", "overrides.cpp"), encoding="utf-8").read()
    listed = {int(line.split()[0], 16): line.split()[1] for line in open(os.path.join("tools", "lift_overrides.txt"))
              if line.split("#")[0].strip()}
    bad = 0
    for addr, comment in re.findall(r"constexpr uint32_t k\w+ = (0x[0-9a-fA-F]+);\s*//\s*([\w:]+)", src):
        va = int(addr, 16) - IMAGE_BASE
        name = m.name(va) or ""
        want = comment.split("::")[-1]
        ok = want in name
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {addr} = {name or '?'} (expected {comment})")
    for fn in sorted(set(re.findall(r"fn_([0-9a-f]{8})_orig", src))):
        ga = int(fn, 16)
        name = m.name(ga - IMAGE_BASE) or "?"
        ok = ga in listed and listed[ga] in name
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} fn_{fn} = {name} (lift_overrides.txt: {listed.get(ga, 'missing')})")
    print("PASS" if not bad else f"FAIL ({bad})")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
