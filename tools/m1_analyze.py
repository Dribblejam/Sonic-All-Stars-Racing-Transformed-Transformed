"""M1: turn the Ghidra listing export into the analysis CSVs.

usage: python tools/m1_analyze.py <ghidra_export_dir>

Inputs:  <export>/functions.tsv, instructions.tsv (from tools/ghidra/ExportListing.java),
         the main library (via elfmap), analysis/code_pointers_in_data.csv (tools/data_tables.py).
Outputs (analysis/): thumb_functions.csv, unnamed_code.csv, indirect_branches.csv, asm_neon.csv,
         m1_summary.txt.

All addresses written are ELF virtual addresses. Ghidra loaded the image at base 0x10000; the
offset is detected from android_main and subtracted everywhere.
"""
import bisect
import csv
import re
import sys
from collections import Counter, defaultdict

from elfmap import R_ARM_GLOB_DAT, R_ARM_JUMP_SLOT, R_ARM_RELATIVE, ElfMap

OUT = "analysis"
csv.field_size_limit(1 << 30)


def h(a):
    return f"{a:08x}"


# ---------------------------------------------------------------- loading

class Listing:
    def __init__(self, export_dir, m):
        self.m = m
        funcs = list(csv.DictReader(open(f"{export_dir}/functions.tsv"), delimiter="\t"))
        anchor = next(f for f in funcs if f["name"].endswith("android_main"))
        self.delta = int(anchor["entry"], 16) - next(a for a, v in m.funcs.items() if v[0] == "android_main")
        d = self.delta

        self.funcs = {}
        for f in funcs:
            if f["external"] == "1":
                continue
            e = int(f["entry"], 16) - d
            ranges = []
            for r in f["ranges"].split(";"):
                lo, hi = r.split("-")
                ranges.append((int(lo, 16) - d, int(hi, 16) - d))
            self.funcs[e] = {
                "name": f["name"], "source": f["source"], "thumb": f["thumb"],
                "thunk": f["thunk"] == "1", "bytes": int(f["body_bytes"]), "ranges": ranges,
            }

        self.addr, self.len, self.thumb, self.func, self.flow = [], [], [], [], []
        self.mnem, self.text, self.refs = [], [], []
        with open(f"{export_dir}/instructions.tsv") as fh:
            next(fh)
            for line in fh:
                p = line.rstrip("\n").split("\t")
                self.addr.append(int(p[0], 16) - d)
                self.len.append(int(p[1]))
                self.thumb.append(p[2] == "1")
                self.func.append(None if p[3] == "-" else int(p[3], 16) - d)
                self.flow.append(p[4])
                self.mnem.append(p[5])
                self.text.append(p[6])
                self.refs.append(self._refs(p[7]) if len(p) > 7 and p[7] else [])
        self.index = {a: i for i, a in enumerate(self.addr)}

        # Branch targets split straight-line regions for the backward scan.
        self.block_starts = set()
        for i, rs in enumerate(self.refs):
            for t, a in rs:
                if "JUMP" in t:
                    self.block_starts.add(a)

    def _refs(self, s):
        out = []
        for r in s.split(","):
            t, _, a = r.partition("@")
            try:
                out.append((t, int(a, 16) - self.delta))
            except ValueError:
                pass  # external/stack refs
        return out

    def contiguous_prev(self, i):
        if i == 0:
            return None
        if self.addr[i - 1] + self.len[i - 1] != self.addr[i]:
            return None
        return i - 1


# ---------------------------------------------------------------- operand helpers

COND = r"(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)?"
REG = r"(r\d+|sb|sl|fp|ip|sp|lr|pc)"
ALIAS = {"sb": "r9", "sl": "r10", "fp": "r11", "ip": "r12"}
CALL_CLOBBER = {"r0", "r1", "r2", "r3", "r12", "lr"}


def reg(s):
    return ALIAS.get(s, s)


def ops(text):
    _, _, rest = text.partition(" ")
    return rest


def dest_reg(text):
    o = ops(text)
    mm = re.match(REG, o)
    return reg(mm.group(1)) if mm else None


def writes_pc(mn, text):
    """True if the instruction writes PC through a register/memory (not b/bl #imm)."""
    base = mn.lower()
    if base.startswith(("st", "push", "cmp", "cmn", "tst", "teq", "vst")):
        return False
    if re.fullmatch(r"(bx|blx)" + COND + r"(\.w)?", base):
        return not re.match(r"0x[0-9a-f]+$", ops(text))  # blx #imm is direct
    if base.startswith(("tbb", "tbh")):
        return True
    o = ops(text)
    if re.search(r"\{[^}]*\bpc\}", o) and base.startswith(("ldm", "pop")):
        return True
    if re.match(r"pc,", o):
        return True
    return False


# ---------------------------------------------------------------- value resolution

class Resolver:
    """Backward scan over straight-line code to explain where a register's value came from.

    Returns a tuple:
      ("const", value)            known 32-bit value (code address if in .text)
      ("import", name)            loaded from a GOT slot bound to an import
      ("load", base, off, addr)   loaded from base+off; base is another result; addr if Ghidra knew it
      ("unknown", why)
    """

    MAX = 24

    def __init__(self, L, m):
        self.L = L
        self.m = m

    def word(self, a):
        rel = self.m.relocs.get(a)
        if rel and rel[0] in (R_ARM_GLOB_DAT, R_ARM_JUMP_SLOT):
            return ("import", rel[1])
        if self.m.off(a) is None:
            return ("load", ("const", a), 0, a)  # .bss or out of image: runtime value
        sec = self.m.section_of(a)
        if sec in (".text", ".rodata", ".data.rel.ro", ".got", ".init_array") or (rel and rel[0] == R_ARM_RELATIVE and sec != ".data"):
            return ("const", self.m.u32(a))
        # writable .data: initial value only
        return ("load", ("const", a), 0, a)

    def resolve(self, r, i, depth=0):
        L = self.L
        if depth > 4:
            return ("unknown", "depth")
        j = i
        steps = 0
        while True:
            if L.addr[j] in L.block_starts and j != i:
                return ("unknown", "block_start")
            pj = L.contiguous_prev(j)
            if pj is None:
                return ("unknown", "start")
            j = pj
            steps += 1
            if steps > self.MAX:
                return ("unknown", "far")
            mn, tx, fl = L.mnem[j].lower(), L.text[j], L.flow[j]
            if "CALL" in fl and r in CALL_CLOBBER:
                return ("unknown", "clobbered_by_call")
            if fl in ("UNCONDITIONAL_JUMP", "TERMINATOR"):
                return ("unknown", "block_start")
            if dest_reg(tx) != r or mn.startswith(("st", "cmp", "cmn", "tst", "teq", "push", "vst")):
                continue
            # an instruction writing r: conditional writes make the value ambiguous
            if re.fullmatch(r"\w+?(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)", mn) and not mn.startswith(("bl", "teq")) and mn not in ("vcvt", "mls", "smulls", "umulls") and not L.thumb[j]:
                return ("unknown", "conditional_def")
            return self.eval_def(j, r, depth)

    def eval_def(self, j, r, depth):
        L = self.L
        mn, tx = L.mnem[j].lower(), L.text[j]
        o = ops(tx)
        reads = [a for t, a in L.refs[j] if t == "READ"]
        if mn in ("mov", "cpy", "movs") or mn.startswith(("mov", "cpy")):
            mm = re.match(REG + r",#(-?0x[0-9a-f]+|\d+)$", o)
            if mm:
                return ("const", int(mm.group(2), 0) & 0xFFFFFFFF)
            mm = re.match(REG + r"," + REG + r"$", o)
            if mm:
                return self.resolve(reg(mm.group(2)), j, depth + 1)
            return ("unknown", "mov_form")
        if mn == "adr" or mn.startswith("adr"):
            mm = re.search(r"0x([0-9a-f]+)", o)
            return ("const", int(mm.group(1), 16) - L.delta) if mm else ("unknown", "adr")
        if mn.startswith("ldr") and not mn.startswith(("ldrb", "ldrh", "ldrs", "ldrd")):
            # Ghidra shows PC-literal loads as [0xADDR]; other loads may carry a READ ref
            mm = re.match(REG + r",\[0x([0-9a-f]+)\]$", o)
            if mm:
                return self.word(int(mm.group(2), 16) - L.delta)
            if reads:
                return self.word(reads[0])
            mm = re.match(REG + r",\[" + REG + r"(?:,#(-?0x[0-9a-f]+))?\]!?$", o)
            if mm:
                base = self.resolve(reg(mm.group(2)), j, depth + 1)
                off = int(mm.group(3), 16) if mm.group(3) else 0
                if base[0] == "const":
                    return self.word((base[1] + off) & 0xFFFFFFFF)
                return ("load", base, off, None)
            mm = re.match(REG + r",\[" + REG + r"," + REG + r"\]$", o)
            if mm:
                a = self.resolve(reg(mm.group(2)), j, depth + 1)
                b = self.resolve(reg(mm.group(3)), j, depth + 1)
                if a[0] == "const" and b[0] == "const":
                    return self.word((a[1] + b[1]) & 0xFFFFFFFF)
                return ("load", ("index", a, b), 0, None)
            return ("unknown", "ldr_form")
        if mn.startswith("add") or mn.startswith("sub"):
            mm = re.match(REG + r"," + REG + r",(?:" + REG + r"|#(-?0x[0-9a-f]+|\d+))$", o)
            if not mm:
                return ("unknown", "add_form")
            def val(x):
                x = reg(x)
                if x == "pc":
                    return ("const", L.addr[j] + (4 if L.thumb[j] else 8))
                return self.resolve(x, j, depth + 1)
            a = val(mm.group(2))
            b = val(mm.group(3)) if mm.group(3) else ("const", int(mm.group(4), 0))
            if a[0] == "const" and b[0] == "const":
                v = a[1] + b[1] if mn.startswith("add") else a[1] - b[1]
                return ("const", v & 0xFFFFFFFF)
            return ("unknown", "add_nonconst")
        return ("unknown", "def:" + mn)


def describe(m, res):
    """(resolution, targets, detail) for a call/jump target expression."""
    kind = res[0]
    if kind == "const":
        v = res[1]
        if m.in_text(v & ~1):
            return "const_code", [v], ""
        return "const_noncode", [], f"value 0x{v:08x}"
    if kind == "import":
        return "import", [], res[1]
    if kind == "load":
        base, off, addr = res[1], res[2], res[3]
        if base[0] == "load" and base[2] == 0:
            return "vtable_call", [], f"slot_off=0x{off:x} slot={off // 4}"
        if base[0] == "const" or addr is not None:
            a = addr if addr is not None else (base[1] + off)
            return "global_fnptr", [], f"var 0x{a:08x} {m.name(a) or m.section_of(a) or ''}"
        if base[0] == "load" and base[3] is not None:
            nm = m.name(base[3]) or m.section_of(base[3]) or ""
            return "fnptr_field_of_global", [], f"global 0x{base[3]:08x} {nm} +0x{off:x}"
        return "fnptr_field", [], f"field_off=0x{off:x}"
    return "unknown", [], res[1]


# ---------------------------------------------------------------- per-output builders

NEON_TYPES = re.compile(r"\.(i8|i16|i32|i64|s8|s16|u8|u16|p8|p16)\b")
NEON_ONLY = re.compile(r"^v(ld[1-4]|st[1-4]|dup|ext|zip|uzp|trn|tbl|tbx|rev|padd|pmax|pmin|movl|movn|qmovn|qmovun|bsl|bit|bif|bic|orn|and|orr|eor|shl|shr|sra|rshr|qshl|qrshrn|shrn|rshrn|shll|mull|mlal|mlsl|qdmulh|qrdmulh|cnt|clz|cls|tst|ceq|cge|cgt|cle|clt|max|min|abd|aba|hadd|rhadd|qadd|qsub|addl|addw|subl|subw|recpe|recps|rsqrte|rsqrts|swp)\d*(?:\.|$)")
COND_SUFFIX = ("eq", "ne", "cs", "hs", "cc", "lo", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le")
VFP_BASES = {"vmov", "vldr", "vstr", "vadd", "vsub", "vmul", "vdiv", "vmla", "vmls", "vnmla", "vnmls",
             "vnmul", "vneg", "vabs", "vsqrt", "vcmp", "vcmpe", "vcvt", "vcvtb", "vcvtt", "vcvtr", "vmrs",
             "vmsr", "vpush", "vpop", "vldmia", "vldmdb", "vstmia", "vstmdb"}


def vfp_base(mn):
    """Mnemonic without type suffix and condition code, e.g. vmovle.f32 -> vmov."""
    b = mn.split(".")[0]
    if b not in VFP_BASES and b[-2:] in COND_SUFFIX and b[:-2] in VFP_BASES:
        b = b[:-2]
    return b
DSP = re.compile(r"^(clz|rev|rev16|revsh|uxtb16|sxtb16|smla|smul|smlal|umlal|umull|smull|usat|ssat|qadd|qsub|qdadd|qdsub|sadd|uadd|ssub|usub|shadd|uhadd|sel|pkh|usad|smmul|smmla|smuad|smusd|rbit)")


def is_simd(mn, text):
    """Classify a v* instruction as "neon" (Advanced SIMD) or "vfp" (scalar floating point).

    Scalar VFP single precision works on S registers and double precision on D registers with
    .f64. An f32 or integer element type on D/Q registers is a NEON vector op. NEON data
    processing cannot be conditional in ARM state, so a condition suffix means VFP.
    """
    if not mn.startswith("v"):
        return None
    o = ops(text)
    base = mn.split(".")[0]
    if re.search(r"\bq\d+\b", o):
        return "neon"
    if base[-2:] in COND_SUFFIX and base[:-2] in VFP_BASES:
        return "vfp"
    if NEON_ONLY.match(mn):
        return "neon"
    if base in ("vldr", "vstr", "vpush", "vpop", "vldmia", "vldmdb", "vstmia", "vstmdb", "vmrs", "vmsr"):
        return "vfp"
    regs = re.sub(r"\[[^\]]*\]", "", o)  # ignore address operands
    has_d = re.search(r"\bd\d+\b", regs) is not None
    has_core = re.search(r"\b(r\d+|sb|sl|fp|ip|lr|sp)\b", regs) is not None
    types = mn.split(".")[1:]
    if has_d and not has_core and "f64" not in types and (types or base == "vmov"):
        return "neon"  # f32 / integer lanes in D registers (or untyped D-to-D vmov)
    if NEON_TYPES.search(mn) and not has_core:
        return "neon"
    return "vfp"


def main(export_dir):
    m = ElfMap()
    L = Listing(export_dir, m)
    R = Resolver(L, m)
    summary = []
    say = summary.append
    say(f"Ghidra image delta: 0x{L.delta:x} (Ghidra address = ELF vaddr + delta)")
    say(f"Ghidra functions (non-external): {len(L.funcs)}; instructions: {len(L.addr)}")

    ins_by_func = defaultdict(list)
    for i, f in enumerate(L.func):
        ins_by_func[f].append(i)

    # data pointers: authoritative mode bits
    dptr = list(csv.DictReader(open(f"{OUT}/code_pointers_in_data.csv")))
    ptr_mode = defaultdict(set)
    ptr_refs = defaultdict(list)
    for r in dptr:
        a = int(r["target"], 16)
        ptr_mode[a].add(r["mode"])
        ptr_refs[a].append(f'{r["section"]}:{r["where"]}' + (f'({r["container"]})' if r["container"] else ""))

    # incoming direct references to each function entry (calls/jumps)
    incoming = defaultdict(list)
    for i, rs in enumerate(L.refs):
        for t, a in rs:
            if "CALL" in t or "JUMP" in t:
                incoming[a].append(i)

    def mode_of(i):
        return "T32" if L.thumb[i] else "A32"

    exidx = m.exidx_starts()

    # ---------------- 1. thumb_functions.csv
    rows = []
    dyn_t = {a for a, v in m.funcs.items() if v[2]}
    ghidra_t = {e for e, f in L.funcs.items() if f["thumb"] == "1"}
    for e in sorted(dyn_t | ghidra_t):
        f = L.funcs.get(e)
        dyn = m.funcs.get(e)
        callers = incoming.get(e, [])
        caller_modes = Counter(mode_of(i) + ("/blx" if L.mnem[i].lower().startswith("blx") and "0x" in L.text[i] else "") for i in callers)
        pm = ptr_mode.get(e, set())
        n_ins = len(ins_by_func.get(e, []))
        if dyn and dyn[2] and f and f["thumb"] == "1":
            verdict = "agree: dynsym Thumb, Ghidra Thumb"
        elif dyn and dyn[2]:
            verdict = "MISMATCH: dynsym Thumb but Ghidra not Thumb/not a function"
        elif "A32" in pm and "T32" not in pm:
            verdict = "GHIDRA WRONG: data pointer has LSB=0 (ARM); Ghidra decoded as Thumb"
        elif "T32" in pm:
            verdict = "confirmed Thumb by data pointer LSB=1 (no exported symbol)"
        elif callers and all(L.thumb[i] and not L.mnem[i].lower().startswith("blx") for i in callers):
            verdict = "Thumb by same-mode bl from Thumb code (no exported symbol)"
        elif callers and all((not L.thumb[i]) and L.mnem[i].lower().startswith("blx") for i in callers):
            verdict = "Thumb by blx-immediate from ARM code (no exported symbol)"
        elif dyn and not dyn[2]:
            verdict = "MISMATCH: dynsym ARM but Ghidra Thumb"
        elif e in exidx:
            verdict = "Ghidra Thumb; start confirmed by .ARM.exidx, mode not independently proven"
        else:
            verdict = "inferred Thumb by Ghidra only (no pointer, caller or exidx evidence)"
        rows.append({
            "entry": h(e), "ghidra_name": f["name"] if f else "", "ghidra_source": f["source"] if f else "",
            "ghidra_thumb": f["thumb"] if f else "", "body_bytes": f["bytes"] if f else "",
            "n_instructions": n_ins, "dynsym_name": dyn[0] if dyn else "",
            "dynsym_mode": ("T32" if dyn[2] else "A32") if dyn else "",
            "dynsym_size": dyn[1] if dyn else "",
            "data_ptr_modes": "/".join(sorted(pm)), "data_ptr_refs": ";".join(ptr_refs.get(e, [])[:3]),
            "direct_callers": len(callers), "caller_modes": ";".join(f"{k}={v}" for k, v in sorted(caller_modes.items())),
            "verdict": verdict,
        })
    write_csv("thumb_functions.csv", rows)
    vc = Counter(r["verdict"] for r in rows)
    say(f"\n[thumb] dynsym Thumb={len(dyn_t)} Ghidra Thumb functions={len(ghidra_t)}")
    for k, v in vc.most_common():
        say(f"  {v:5}  {k}")
    thumb_ins = sum(1 for t in L.thumb if t)
    say(f"  Thumb instructions in listing: {thumb_ins}")

    # global mode cross-check: every data code pointer vs Ghidra's mode at that address
    mode_conflicts = []
    for a, modes in ptr_mode.items():
        i = L.index.get(a)
        if i is None:
            mode_conflicts.append((a, "/".join(sorted(modes)), "no instruction at target"))
            continue
        g = mode_of(i)
        if g not in modes or len(modes) > 1:
            mode_conflicts.append((a, "/".join(sorted(modes)), f"ghidra={g}"))
    say(f"  data code pointers whose LSB-mode disagrees with Ghidra or that hit no instruction: {len(mode_conflicts)}")
    for a, md, why in sorted(mode_conflicts)[:20]:
        say(f"    {h(a)} ptr={md} {why} {m.name(a) or ''}")

    # ---------------- 2. unnamed_code.csv
    rows = []
    plt_lo = m.sections[".plt"]["sh_addr"]
    plt_hi = plt_lo + m.sections[".plt"]["sh_size"]
    for e, f in sorted(L.funcs.items()):
        if e in m.funcs or plt_lo <= e < plt_hi or not m.in_text(e):
            continue  # exported, PLT, or Ghidra's synthetic EXTERNAL block
        inside = m.func_at(e)
        if inside is not None:
            how = f"inside exported {m.funcs[inside][0]} (+0x{e - inside:x})"
        else:
            how = "outside every exported symbol extent"
        callers = incoming.get(e, [])
        caller_funcs = {L.func[i] for i in callers if L.func[i] is not None}
        rows.append({
            "start": h(e), "end": h(max(hi for _, hi in f["ranges"]) + 1), "kind": "ghidra_function",
            "ghidra_name": f["name"], "thumb": f["thumb"], "bytes": f["bytes"],
            "n_instructions": len(ins_by_func.get(e, [])),
            "location": how,
            "data_ptr_refs": len(ptr_refs.get(e, [])), "data_ptr_sample": ";".join(ptr_refs.get(e, [])[:2]),
            "direct_callers": len(callers),
            "caller_sample": ";".join(sorted({(m.name(c) or h(c)) for c in caller_funcs})[:3]),
            "exidx_start": int(e in exidx),
        })
    # instructions outside any Ghidra function, coalesced
    orphan = [i for i in ins_by_func.get(None, []) if not (plt_lo <= L.addr[i] < plt_hi)]
    runs = []
    for i in orphan:
        if runs and L.addr[runs[-1][-1]] + L.len[runs[-1][-1]] == L.addr[i]:
            runs[-1].append(i)
        else:
            runs.append([i])
    for run in runs:
        s = L.addr[run[0]]
        e = L.addr[run[-1]] + L.len[run[-1]]
        inside = m.func_at(s)
        how = f"inside exported {m.funcs[inside][0]} (+0x{s - inside:x})" if inside is not None else "outside every exported symbol extent"
        rows.append({
            "start": h(s), "end": h(e), "kind": "orphan_instructions", "ghidra_name": "",
            "thumb": "1" if L.thumb[run[0]] else "0", "bytes": e - s, "n_instructions": len(run),
            "location": how, "data_ptr_refs": len(ptr_refs.get(s, [])),
            "data_ptr_sample": ";".join(ptr_refs.get(s, [])[:2]),
            "direct_callers": len(incoming.get(s, [])), "caller_sample": "",
            "exidx_start": sum(1 for x in exidx if s <= x < e),
        })
    # address-taken code with no symbol and no Ghidra function/instruction at all
    for a in sorted(ptr_mode):
        if a in m.funcs or a in L.funcs:
            continue
        if any(r["start"] == h(a) for r in rows[-len(runs):]):
            continue
        if a in L.index:
            continue
        rows.append({"start": h(a), "end": "", "kind": "data_ptr_target_not_disassembled", "ghidra_name": "",
                     "thumb": "", "bytes": "", "n_instructions": 0, "location": "",
                     "data_ptr_refs": len(ptr_refs[a]), "data_ptr_sample": ";".join(ptr_refs[a][:2]),
                     "direct_callers": 0, "caller_sample": "", "exidx_start": int(a in exidx)})
    listed = {int(r["start"], 16) for r in rows}
    orphan_spans = [(L.addr[r[0]], L.addr[r[-1]] + L.len[r[-1]]) for r in runs]
    for a in sorted(exidx):
        if a in m.funcs or a in L.funcs or a in listed or not m.in_text(a):
            continue
        if any(lo <= a < hi for lo, hi in orphan_spans):
            continue  # already reported inside an orphan run (exidx_start counts it)
        i = L.index.get(a)
        if i is None:
            status = "no instruction decoded at this address"
        elif L.func[i] is not None:
            status = f"absorbed into Ghidra function {h(L.func[i])} {m.name(L.func[i]) or L.funcs[L.func[i]]['name']}"
        else:
            status = "instruction exists, no function"
        rows.append({"start": h(a), "end": "", "kind": "exidx_start_without_function", "ghidra_name": "",
                     "thumb": ("1" if L.thumb[i] else "0") if i is not None else "", "bytes": "",
                     "n_instructions": 0, "location": status,
                     "data_ptr_refs": len(ptr_refs.get(a, [])), "data_ptr_sample": ";".join(ptr_refs.get(a, [])[:2]),
                     "direct_callers": len(incoming.get(a, [])), "caller_sample": "", "exidx_start": 1})
    pcrel = defaultdict(list)
    for r in csv.DictReader(open(f"{OUT}/pcrel_code_addrs.csv")):
        pcrel[int(r["target"], 16)].append(r["site"])

    # computed jumps that are not switch tables: code near them may be reached only through them
    cjumps = [L.addr[i] for i in range(len(L.addr))
              if L.flow[i] in ("COMPUTED_JUMP", "CONDITIONAL_COMPUTED_JUMP")
              and not L.mnem[i].lower().startswith(("addls", "tbb", "tbh"))]
    for r in rows:
        ev = []
        if str(r["exidx_start"]) not in ("0", ""):
            ev.append("exidx")
        if str(r["data_ptr_refs"]) != "0":
            ev.append("data_ptr")
        if str(r["direct_callers"]) != "0":
            ev.append("direct_branch")
        if int(r["start"], 16) in pcrel:
            ev.append("pcrel_address_taken")
        if r["kind"] == "ghidra_function" and r["ghidra_name"].startswith("_INIT_"):
            ev.append("init_array")
        st = int(r["start"], 16)
        en = int(r["end"], 16) if r["end"] else st + 4
        if any(st - 0x100 <= x < en for x in cjumps):
            ev.append("near_unresolved_computed_jump")
        r["evidence"] = "+".join(ev) if ev else "none_found(no b/bl, reloc, pc-relative, exidx or pointer reference: dead code or reached by an unresolved jump)"
    write_csv("unnamed_code.csv", rows)

    say("  evidence: " + ", ".join(f"{k}={v}" for k, v in Counter(r["evidence"].split("(")[0] for r in rows).most_common()))
    # indirect-target universe: everything the guest->host function table must contain
    direct_t = {a for a, srcs in incoming.items() if m.in_text(a)}
    universe = {
        "dynsym FUNC": {a for a in m.funcs if m.in_text(a)},
        "data relocated code ptrs": set(ptr_mode),
        "pc-relative computed": set(pcrel),
        ".ARM.exidx starts": {a for a in exidx if m.in_text(a)},
    }
    allu = set().union(*universe.values())
    say(f"  address-taken / entry universe: {len(allu)} distinct addresses; " +
        "; ".join(f"{k}={len(v)} (only here: {len(v - set().union(*(w for kk, w in universe.items() if kk != k)))})"
                  for k, v in universe.items()))
    missing = [a for a in set(ptr_mode) | set(pcrel) if a not in L.index]
    say(f"  address-taken targets (data or pc-relative) with no Ghidra instruction: {len(missing)}")

    # how much of .text did nothing decode?
    seen = bytearray(text_sz := m.sections[".text"]["sh_size"])
    tbase = m.sections[".text"]["sh_addr"]
    for i in range(len(L.addr)):
        o = L.addr[i] - tbase
        if 0 <= o < text_sz:
            seen[o:o + L.len[i]] = b"" * L.len[i]
    with open(f"{export_dir}/data_in_text.tsv") as fh:
        next(fh)
        for line in fh:
            a, n, _ = line.split("	")
            o = int(a, 16) - L.delta - tbase
            if 0 <= o < text_sz:
                seen[o:o + int(n)] = b"" * int(n)
    gaps, start = [], None
    for o in range(text_sz + 1):
        z = o < text_sz and seen[o] == 0
        if z and start is None:
            start = o
        elif not z and start is not None:
            gaps.append((start, o))
            start = None
    say(f"  .text bytes: instructions={seen.count(1)} defined data(literal pools)={seen.count(2)} "
        f"undecoded={seen.count(0)} in {len(gaps)} gaps (>=16 bytes: {sum(1 for a, b in gaps if b - a >= 16)})")
    with open(f"{OUT}/text_gaps.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["start", "end", "bytes", "exidx_starts_inside", "data_ptrs_inside", "near"])
        for a, b in gaps:
            a += tbase
            b += tbase
            w.writerow([h(a), h(b), b - a, sum(1 for x in exidx if a <= x < b),
                        sum(1 for x in ptr_mode if a <= x < b), m.name(a) or m.name(a - 4) or ""])
    ex_rows = [r for r in rows if r["kind"] == "exidx_start_without_function"]
    kc = Counter((r["kind"], r["location"].split(" (")[0].startswith("inside")) for r in rows if r not in ex_rows)
    say(f"\n[unnamed] rows={len(rows)}")
    for (k, inside), v in sorted(kc.items()):
        say(f"  {v:6}  {k:34} {'inside an exported extent' if inside else 'outside exported extents'}")
    for k, v in Counter(r["location"].split(" 0")[0] for r in ex_rows).most_common():
        say(f"  {v:6}  exidx_start_without_function: {k}")
    nd = [a for a in exidx if a not in m.funcs and m.in_text(a)]
    say(f"  .ARM.exidx entries: {len(exidx)}; starts without exported symbol: {len(nd)}; "
        f"of those Ghidra has a function at: {sum(1 for a in nd if a in L.funcs)}")
    say(f"  bytes in unnamed Ghidra functions outside exported extents: "
        f"{sum(int(r['bytes']) for r in rows if r['kind'] == 'ghidra_function' and r['location'].startswith('outside'))}")

    # coverage of .text by exported symbols vs Ghidra instructions
    text = m.sections[".text"]
    covered = bytearray(text["sh_size"])
    for a, (n, sz, t) in m.funcs.items():
        if m.in_text(a):
            lo = a - text["sh_addr"]
            covered[lo:lo + sz] = b"\1" * min(sz, len(covered) - lo)
    ins_bytes_outside = sum(L.len[i] for i in range(len(L.addr))
                            if m.in_text(L.addr[i]) and not covered[L.addr[i] - text["sh_addr"]])
    say(f"  .text bytes: {text['sh_size']}; covered by exported symbol extents: {sum(covered)}; "
        f"Ghidra instruction bytes outside those extents: {ins_bytes_outside}")

    # ---------------- 3. indirect_branches.csv
    rows = []
    for i in range(len(L.addr)):
        mn, tx = L.mnem[i], L.text[i]
        if not writes_pc(mn, tx):
            continue
        a = L.addr[i]
        low = mn.lower()
        o = ops(tx)
        fl = L.flow[i]
        cond = "1" if fl.startswith("CONDITIONAL") else "0"
        prev = L.contiguous_prev(i)
        prev_movlr = prev is not None and re.match(r"mov lr,pc$", L.text[prev]) is not None
        targets, resolution, detail = [], "", ""
        jump_refs = [t for k, t in L.refs[i] if "COMPUTED" in k]
        if plt_lo <= a < plt_hi:
            kind = "plt_stub"
            got = [t for k, t in L.refs[i] if k == "READ"]
            resolution = "plt"
            detail = (m.relocs.get(got[0], (None, ""))[1] or "") if got else ""
            stub = next((s for s in m.plt if s <= a < s + 16), None)
            detail = m.plt.get(stub, detail)
        elif re.match(r"bx" + COND + r"$", low) and o == "lr":
            kind, resolution = "return", "return"
        elif low.startswith(("ldm", "pop")) and re.search(r"\{[^}]*\bpc\}", o) and (low.startswith("pop") or o.startswith("sp")):
            kind, resolution = "return", "return"
        elif re.match(r"ldr" + COND + r"$", low) and o.startswith("pc,[sp],"):
            kind, resolution = "return", "return"
        elif re.match(r"(mov|cpy)" + COND + r"$", low) and o == "pc,lr":
            kind, resolution = "return", "return"
        elif low.startswith(("tbb", "tbh")) or (low.startswith(("add", "ldr")) and re.match(r"pc,(pc|\[pc)", o)):
            kind = "switch_table"
            # Own derivation for the GCC ARM form:
            #   cmp rI,#N ; addls pc,pc,rI,lsl #2 ; b default ; b case0 ; ... ; b caseN
            # -> N+1 entries starting at addr+8. Ghidra is only a cross-check: it sometimes adds
            # the default branch, and sometimes over-extends the table by one slot.
            ghidra_set = sorted({t for t in jump_refs if t != a + 4})
            mi = re.match(r"pc,pc,(r\d+|ip|lr), lsl #0x2$", o)
            bound = None
            j = prev
            for _ in range(4):
                if j is None or mi is None:
                    break
                mm = re.match(r"cmp (r\d+|ip|lr),#(0x[0-9a-f]+|\d+)$", L.text[j])
                if mm:
                    if mm.group(1) == mi.group(1):
                        bound = int(mm.group(2), 0) + 1
                    break
                j = L.contiguous_prev(j)
            if bound is not None and low == "addls" and not L.thumb[i]:
                targets = [a + 8 + 4 * k for k in range(bound)]
                resolution = "switch_cmp_bound"
                if ghidra_set == targets:
                    detail = f"cases={bound} ghidra=agree"
                elif ghidra_set[:bound] == targets and len(ghidra_set) == bound + 1:
                    detail = f"cases={bound} ghidra=one_extra_entry_{h(ghidra_set[-1])}"
                else:
                    detail = f"cases={bound} ghidra=DIFFERENT({len(ghidra_set)})"
            else:
                targets = ghidra_set
                resolution = "ghidra_switch" if targets else "unresolved"
                detail = "cases=? (no matching cmp bound)"
        elif low == "bx" and o == "pc":
            kind, resolution = "mode_switch_veneer", "const_code"
            targets = [a + 4]
        else:
            reg_m = re.match(REG + r"$", o)
            is_call = low.startswith("blx") or prev_movlr or "CALL" in fl
            kind = "indirect_call" if is_call else "indirect_jump"
            if reg_m:
                res = R.resolve(reg(reg_m.group(1)), i)
            else:
                # ldr pc,[rB,#off] / [rB,rX]: evaluate as if it were "ldr rT, ..."
                res = R.eval_def(i, "pc", 0) if low.startswith("ldr") else ("unknown", "form:" + low)
            resolution, targets, detail = describe(m, res)
            ghidra_t = sorted(set(jump_refs) - {a})
            if resolution == "unknown" and ghidra_t:
                # Ghidra constant propagation; not re-derived by our scan
                targets, resolution = ghidra_t, "ghidra_ref"
                detail = "our scan: " + detail
            elif ghidra_t and not targets:
                # e.g. initial value of a mutable function-pointer global: not a proof
                detail += " ghidra_suggests=" + ";".join(h(t) for t in ghidra_t[:4])
        unresolved = resolution not in ("return", "plt", "ghidra_switch", "switch_cmp_bound", "const_code", "import", "ghidra_ref")
        fe = L.func[i]
        rows.append({
            "addr": h(a), "mode": mode_of(i), "func": h(fe) if fe is not None else "",
            "func_name": (m.name(fe) or (L.funcs[fe]["name"] if fe in L.funcs else "")) if fe is not None else (m.name(a) or ""),
            "text": tx, "ghidra_flow": fl, "kind": kind, "conditional": cond,
            "via_mov_lr_pc": "1" if prev_movlr else "0",
            "resolution": resolution, "n_targets": len(targets),
            "targets": ";".join(h(t) for t in targets[:64]) + (";..." if len(targets) > 64 else ""),
            "target_names": ";".join((m.name(t) or "") for t in targets[:4]),
            "detail": detail, "unresolved": "1" if unresolved else "0",
        })
    write_csv("indirect_branches.csv", rows)
    say(f"\n[indirect] sites={len(rows)}")
    for (k, r), v in sorted(Counter((r["kind"], r["resolution"]) for r in rows).items()):
        say(f"  {v:6}  {k:20} {r}")
    say(f"  unresolved (needs runtime table / class analysis): {sum(r['unresolved'] == '1' for r in rows)}")
    mism = [r for r in rows if r["kind"] == "switch_table" and "agree" not in r["detail"]]
    say(f"  switch tables: {sum(r['kind'] == 'switch_table' for r in rows)}; not agreeing with Ghidra: {len(mism)}")
    for r in mism[:10]:
        say(f"    {r['addr']} {r['text']} {r['detail']}")

    # ---------------- 5. asm_neon.csv
    rows = []
    groups = dict(ins_by_func)
    groups.pop(None, None)
    for run in runs:
        groups[("orphan", L.addr[run[0]])] = run
    known_asm = re.compile(r"^(memcpy|memmove|memset|__aeabi_|__udivsi3|__divsi3|__umodsi3|__modsi3|__gnu_|__restore_core_regs|restore_core_regs|__adddf3|__muldf3|__divdf3|__floatsidf|__fixdfsi|__aeabi_l|_Unwind_|___Unwind_|__clzsi2|__ctzsi2)")
    for key, idx in groups.items():
        if isinstance(key, tuple):
            e = key[1]
            name = m.name(e) or ""
        else:
            e = key
            name = m.name(e) or L.funcs.get(e, {}).get("name", "")
            if plt_lo <= e < plt_hi:
                continue
        c = Counter()
        mn_set = Counter()
        for i in idx:
            mn = L.mnem[i].lower()
            k = is_simd(mn, L.text[i])
            if k:
                c[k] += 1
                mn_set[mn.split(".")[0]] += 1
            if mn.startswith("pld"):
                c["pld"] += 1
            if DSP.match(mn):
                c["dsp"] += 1
            o = ops(L.text[i])
            if mn.startswith(("ldm", "stm")) and not o.startswith("sp") and o.count(",") >= 3:
                c["block_ldm_stm"] += 1
        n = len(idx)
        first = L.text[idx[0]] if idx else ""
        std_prologue = bool(re.match(r"(stmdb sp!,\{|push \{|push\.w \{|sub sp,sp|vpush|str lr,\[sp|mov r12,sp)", first))
        simd = c["neon"] + c["vfp"]
        reasons = []
        if c["neon"]:
            reasons.append(f"neon={c['neon']}")
        if n and simd / n >= 0.30 and simd >= 8:
            reasons.append("simd_dense")
        if c["pld"]:
            reasons.append("pld")
        if c["block_ldm_stm"] >= 2 and (c["neon"] or c["pld"]):
            reasons.append("block_ldm_stm")
        if c["dsp"] >= 3:
            reasons.append("dsp_ops")
        if known_asm.match(name or ""):
            reasons.append("known_runtime_asm_name")
        if isinstance(key, tuple) and (c["neon"] or c["vfp"] or c["pld"]):
            reasons.append("no_function_no_symbol")
        if not reasons:
            continue
        is_label = e in m.labels or (isinstance(key, tuple) and any(lo <= x < e + 4 * n for x in m.labels for lo in [e]))
        if is_label:
            reasons.append("asm_label_symbol")
        # Strong signals only. Multi-register ldm/stm alone is ordinary GCC struct copying,
        # and unreferenced orphan code is mostly dead compiled code.
        handwritten = bool("known_runtime_asm_name" in reasons or is_label or
                       (isinstance(key, tuple) and (c["neon"] or c["pld"])) or
                       (c["pld"] and not std_prologue))
        rows.append({
            "entry": h(e), "name": name, "n_instructions": n, "vfp": c["vfp"], "neon": c["neon"],
            "simd_pct": round(100 * simd / n, 1) if n else 0, "pld": c["pld"], "dsp": c["dsp"],
            "block_ldm_stm": c["block_ldm_stm"], "std_prologue": int(std_prologue),
            "handwritten_suspect": int(handwritten), "reasons": ";".join(reasons),
            "top_simd_ops": ";".join(f"{k}={v}" for k, v in mn_set.most_common(6)),
        })
    rows.sort(key=lambda r: (-r["handwritten_suspect"], -r["neon"], -r["simd_pct"]))
    write_csv("asm_neon.csv", rows)
    tot = Counter()
    for i in range(len(L.addr)):
        k = is_simd(L.mnem[i].lower(), L.text[i])
        if k:
            tot[k] += 1
    funcs_neon = sum(1 for r in rows if r["neon"])
    say(f"\n[simd] instructions: vfp={tot['vfp']} neon={tot['neon']} of {len(L.addr)}; "
        f"functions with any NEON: {funcs_neon}; rows flagged: {len(rows)}; "
        f"handwritten suspects: {sum(r['handwritten_suspect'] for r in rows)}")
    ops_n, ops_v = Counter(), Counter()
    for i in range(len(L.addr)):
        k = is_simd(L.mnem[i].lower(), L.text[i])
        if k == "neon":
            ops_n[L.mnem[i].lower()] += 1
        elif k == "vfp":
            ops_v[vfp_base(L.mnem[i].lower())] += 1
    say("  NEON mnemonics (%d distinct): %s" % (len(ops_n), ", ".join(f"{k}={v}" for k, v in ops_n.most_common())))
    say("  VFP mnemonic bases (%d distinct): %s" % (len(ops_v), ", ".join(f"{k}={v}" for k, v in ops_v.most_common())))
    fn_vfp = sum(1 for k, idx in groups.items() if any(is_simd(L.mnem[i].lower(), L.text[i]) for i in idx))
    say(f"  functions using any VFP/NEON instruction: {fn_vfp} of {len(groups)}")

    with open(f"{OUT}/m1_summary.txt", "w") as fh:
        fh.write("\n".join(summary) + "\n")
    print("\n".join(summary))


def write_csv(name, rows):
    with open(f"{OUT}/{name}", "w", newline="") as fh:
        if not rows:
            fh.write("")
            return
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main(sys.argv[1])
