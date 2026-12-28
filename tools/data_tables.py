"""Survey pointer tables in the main library's data sections (M1 item 4).

Every R_ARM_RELATIVE relocation in .data.rel.ro / .data / .got / .init_array / .fini_array
stores its target in place (REL, implicit addend). We classify each target and group
relocated words into tables:
  - a table covered by an exported OBJECT symbol (vtables _ZTV*, typeinfo _ZTI*, others)
    is reported as one row under that symbol;
  - everything else is grouped into runs of consecutive relocated words (stride 4).

Outputs:
  analysis/data_pointer_tables.csv   one row per table
  analysis/code_pointers_in_data.csv every data word that points into .text (address-taken code)
"""
import csv
import subprocess
import sys
from collections import Counter, defaultdict

from elfmap import R_ARM_ABS32, R_ARM_GLOB_DAT, R_ARM_RELATIVE, ElfMap

SECTIONS = (".data.rel.ro", ".data", ".got", ".init_array", ".fini_array")


def demangle_all(names):
    names = list(names)
    if not names:
        return {}
    try:
        out = subprocess.run(["llvm-cxxfilt"], input="\n".join(names), capture_output=True,
                             text=True, check=True).stdout.splitlines()
        return dict(zip(names, out))
    except (OSError, subprocess.CalledProcessError):
        return {}


def classify(m, v):
    if m.in_text(v & ~1):
        return "code_t32" if v & 1 else "code_a32"
    sec = m.section_of(v)
    return {".rodata": "rodata", ".data": "data", ".bss": "bss", ".data.rel.ro": "relro",
            ".got": "got", ".plt": "plt"}.get(sec, sec or "other")


def table_kind(name, kinds):
    if name and name.startswith("_ZTV"):
        return "vtable"
    if name and name.startswith(("_ZTI", "_ZTS")):
        return "typeinfo"
    code = kinds["code_a32"] + kinds["code_t32"]
    total = sum(kinds.values())
    if code and code == total:
        return "fnptr_table"
    if code:
        return "mixed_table"
    return "data_ptr_table"


def main(out_dir="analysis"):
    m = ElfMap()
    secs = {n: m.sections[n] for n in SECTIONS}

    # word address -> (target value, reloc type, symbol)
    words = {}
    for off, (t, sym) in m.relocs.items():
        sec = m.section_of(off)
        if sec not in secs:
            continue
        if t == R_ARM_RELATIVE:
            words[off] = (m.u32(off), t, None)
        elif t in (R_ARM_GLOB_DAT, R_ARM_ABS32):
            words[off] = (None, t, sym)

    # code pointer list
    code_rows = []
    for off in sorted(words):
        v, t, sym = words[off]
        if v is None or not m.in_text(v & ~1):
            continue
        obj = m.obj_at(off)
        code_rows.append({
            "where": f"{off:08x}",
            "section": m.section_of(off),
            "container": m.objects[obj][0] if obj is not None else "",
            "container_off": f"{off - obj:x}" if obj is not None else "",
            "target": f"{v & ~1:08x}",
            "mode": "T32" if v & 1 else "A32",
            "target_is_func_start": int((v & ~1) in m.funcs),
            "target_name": m.name(v) or "",
        })

    # group into tables
    tables = []
    seen = set()
    for a in m.obj_addrs:
        name, size = m.objects[a]
        if m.section_of(a) not in secs or size < 4:
            continue
        rel = [w for w in range(a, a + size, 4) if w in words]
        if not rel:
            continue
        seen.update(rel)
        tables.append((a, size, name, rel))
    rest = sorted(w for w in words if w not in seen)
    run = []
    for w in rest + [None]:
        if run and (w is None or w != run[-1] + 4 or m.obj_at(w) is not None):
            tables.append((run[0], run[-1] + 4 - run[0], "", run))
            run = []
        if w is not None:
            run.append(w)
    tables.sort()

    dem = demangle_all({t[2] for t in tables if t[2]})
    rows = []
    for a, size, name, rel in tables:
        kinds = Counter()
        targets = []
        for w in rel:
            v, t, sym = words[w]
            if v is None:
                kinds["import:" + (sym or "?")] += 1
                targets.append(sym or "?")
            else:
                kinds[classify(m, v)] += 1
                if m.in_text(v & ~1):
                    targets.append(m.name(v) or f"{v:08x}")
        rows.append({
            "start": f"{a:08x}",
            "section": m.section_of(a),
            "size": size,
            "kind": table_kind(name, kinds),
            "symbol": name,
            "demangled": dem.get(name, ""),
            "relocated_words": len(rel),
            "code_ptrs": kinds["code_a32"] + kinds["code_t32"],
            "thumb_ptrs": kinds["code_t32"],
            "target_kinds": ";".join(f"{k}={n}" for k, n in sorted(kinds.items())),
            "first_targets": ";".join(targets[:4]),
        })

    with open(f"{out_dir}/data_pointer_tables.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with open(f"{out_dir}/code_pointers_in_data.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(code_rows[0]))
        w.writeheader()
        w.writerows(code_rows)

    # summary to stdout
    by_kind = defaultdict(lambda: [0, 0, 0])
    for r in rows:
        k = by_kind[(r["section"], r["kind"])]
        k[0] += 1
        k[1] += r["relocated_words"]
        k[2] += r["code_ptrs"]
    print(f"relocated data words: {len(words)}  tables: {len(rows)}  code pointers: {len(code_rows)}")
    for (sec, kind), (n, wds, cp) in sorted(by_kind.items()):
        print(f"  {sec:13} {kind:15} tables={n:6} words={wds:6} code_ptrs={cp:6}")
    targets = {r["target"] for r in code_rows}
    starts = sum(1 for r in code_rows if r["target_is_func_start"] == 1)
    print(f"distinct code targets: {len(targets)}; pointers at symbol starts: {starts}/{len(code_rows)}")
    off = [r for r in code_rows if not r["target_is_func_start"]]
    for r in off[:15]:
        print("  not a func start:", r["where"], r["section"], r["container"], "->", r["target"], r["target_name"])
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
