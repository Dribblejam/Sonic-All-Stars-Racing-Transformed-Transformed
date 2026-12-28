"""Lifter equivalence test: lifted C vs. the original ARM code in Unicorn.

For each selected function, every case:
  - random inputs: r0-r12 (typed from the demangled signature where possible, AAPCS softfp),
    NZCVQ/GE, D0-D31, FPSCR.NZCV, a 64 KiB pointer-rich scratch region and the stack;
    edge values (0, 0xFFFFFFFF, 0x80000000, NaNs, denormals, infinities, ...) are mixed in;
  - the original runs first in Unicorn (image mapped exactly like the runtime loader, same
    protections). Cases where it faults or doesn't return within the step budget are skipped and
    counted by reason; the lifted code is not run on them;
  - the lifted code runs in build/m4/equiv.dll (runtime loader image, same regions);
  - compared: r0-r15, N Z C V Q GE, D0-D31, FPSCR (minus cumulative exception bits), and every
    byte of the scratch and stack regions.
After each function the whole guest image (all regions) is compared as well.

The whole lifted library is linked into the test DLL, so callees run lifted too. Imports are replaced
on both sides by the same deterministic fake (fake_imports.c / fake_import()).

usage: python tools/equiv.py [--n 150] [--neon 60] [--switch 30] [--calls 120] [--leaf 40] [--cases 500]
                             [--mutate NAME] [0xguestaddr ...]
writes recomp/status.json and build/m5/equiv_report.txt
"""
import argparse
import collections
import csv
import ctypes
import json
import os
import random
import re
import struct
import subprocess
import sys
import time

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UcError
from unicorn import arm_const as A
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_FPEXC, UC_ARM_REG_FPSCR, UC_ARM_REG_PC

sys.path.insert(0, os.path.dirname(__file__))
import lift  # noqa: E402
from elfmap import MAIN_LIB  # noqa: E402

SCRATCH, SCRATCH_SIZE = 0x20000000, 0x10000
STACK, STACK_SIZE = 0x30000000, 0x10000
SP_INIT = STACK + 0x8000
RET = 0x00C0FFF0            # in the import trampoline region: never a real import
STEP_BUDGET = 2000000
FPSCR_MASK = 0xFFFFFF60     # cumulative exception flags (bits 7, 4:0) are not modeled
OUT = os.path.join("build", "m4")
RX_END = lift.IMAGE_BASE + 0x903000
RELRO = (0x918000, 0x948000)  # guest, page-aligned, read-only after load (M3)
# Unicorn register ids are not contiguous (SP/LR are separate constants), so list them explicitly.
UC_R = [getattr(A, f"UC_ARM_REG_R{i}") for i in range(13)] + [A.UC_ARM_REG_SP, A.UC_ARM_REG_LR]
UC_D = [getattr(A, f"UC_ARM_REG_D{i}") for i in range(32)]


class CPUState(ctypes.Structure):
    _fields_ = [("r", ctypes.c_uint32 * 16), ("n", ctypes.c_uint32), ("z", ctypes.c_uint32),
                ("c", ctypes.c_uint32), ("v", ctypes.c_uint32), ("q", ctypes.c_uint32),
                ("ge", ctypes.c_uint32), ("fpscr", ctypes.c_uint32), ("pad_", ctypes.c_uint32),
                ("d", ctypes.c_uint64 * 32)]


# ---- input pools ---------------------------------------------------------------------------
INT_EDGE = [0, 1, 2, 3, 0xFFFFFFFF, 0xFFFFFFFE, 0x80000000, 0x7FFFFFFF, 0x80000001, 0xFFFF, 0x10000,
            0x8000, 0x7FFF, 0xFF, 0x100, 0x7F, 0x80, 31, 32, 33, 63, 64, 0xAAAAAAAA, 0x55555555]
F32_EDGE = [0x00000000, 0x80000000, 0x3F800000, 0xBF800000, 0x3F000000, 0x40490FDB, 0x7F800000,
            0xFF800000, 0x7FC00000, 0xFFC00001, 0x7F800001, 0x7FA00000, 0xFF812345, 0x00000001,
            0x007FFFFF, 0x80000001, 0x00800000, 0x7F7FFFFF, 0xFF7FFFFF, 0x4F000000, 0xCF000000,
            0x4F800000, 0x5F000000, 0x3EFFFFFF, 0x3F7FFFFF, 0x4B000000, 0x34000000]
F64_EDGE = [0x0, 0x8000000000000000, 0x3FF0000000000000, 0xBFF0000000000000, 0x7FF0000000000000,
            0xFFF0000000000000, 0x7FF8000000000000, 0xFFF8000000000001, 0x7FF0000000000001,
            0x7FF4000000000000, 0x0000000000000001, 0x000FFFFFFFFFFFFF, 0x8000000000000001,
            0x0010000000000000, 0x7FEFFFFFFFFFFFFF, 0x41E0000000000000, 0xC1E0000000000000,
            0x41F0000000000000, 0x3FE0000000000000, 0x47EFFFFFE0000000, 0x36A0000000000000]


def rnd_int(r, edge):
    k = r.random()
    if k < edge:
        return r.choice(INT_EDGE)
    if k < edge + 0.35:
        return r.randrange(0, 256)
    return r.getrandbits(32)


def rnd_f32(r, edge):
    k = r.random()
    if k < edge:
        return r.choice(F32_EDGE)
    if k < edge + 0.5:
        return struct.unpack("<I", struct.pack("<f", r.uniform(-1000, 1000)))[0]
    return r.getrandbits(32)


def rnd_f64(r, edge):
    k = r.random()
    if k < edge:
        return r.choice(F64_EDGE)
    if k < edge + 0.5:
        return struct.unpack("<Q", struct.pack("<d", r.uniform(-1e6, 1e6)))[0]
    return r.getrandbits(64)


def scratch_ptr(r):
    off = r.randrange(0x400, SCRATCH_SIZE - 0x2000)
    k = r.random()
    return SCRATCH + (off & ~3 if k < 0.85 else off & ~1 if k < 0.93 else off)


def scratch_bytes(r, edge):
    words = []
    for _ in range(SCRATCH_SIZE // 4):
        k = r.random()
        if k < 0.30:
            words.append(scratch_ptr(r) & ~3)
        elif k < 0.45:
            words.append(rnd_f32(r, edge))
        elif k < 0.55:
            words.append(0)
        else:
            w = rnd_int(r, edge)
            # sprinkle NUL bytes so string scans terminate
            for b in range(4):
                if r.random() < 0.06:
                    w &= ~(0xFF << (8 * b))
            words.append(w)
    return struct.pack(f"<{len(words)}I", *words)


# ---- signatures ----------------------------------------------------------------------------
def param_kinds(demangled):
    """Rough AAPCS classes for the parameters: 'p' pointer/int-ish, 'i' integer, 'f' float,
    'd' double/64-bit. A leading 'p' is added for an implicit this."""
    if not demangled or "(" not in demangled:
        return None
    depth, start = 0, None
    # find the parameter list: the last top-level '(' ... ')'
    for i, ch in enumerate(demangled):
        if ch in "<":
            depth += 1
        elif ch in ">":
            depth -= 1
        elif ch == "(" and depth == 0 and start is None:
            start = i
    if start is None:
        return None
    head, params = demangled[:start], demangled[start + 1:demangled.rfind(")")]
    parts, depth, cur = [], 0, ""
    for ch in params:
        if ch in "<(":
            depth += 1
        elif ch in ">)":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip() and cur.strip() != "void":
        parts.append(cur.strip())
    kinds = []
    member = "::" in head and not head.startswith(("std::", "__"))
    if member:
        kinds.append("p")
    for p in parts:
        if "*" in p or "&" in p:
            kinds.append("p")
        elif p == "float":
            kinds.append("f")
        elif p in ("double", "long long", "unsigned long long"):
            kinds.append("d")
        elif p in ("int", "unsigned int", "bool", "char", "unsigned char", "short", "unsigned short",
                   "long", "unsigned long", "signed char", "wchar_t"):
            kinds.append("i")
        else:
            kinds.append("p")  # enums, structs by value, unknown: pointer values are valid ints too
    return kinds


def is_member(demangled):
    head = demangled.split("(")[0]
    return "::" in head and not head.startswith(("std::", "__"))


def make_inputs(r, kinds, edge, scratch_pool):
    regs = [rnd_int(r, edge) if r.random() < 0.5 else scratch_ptr(r) for _ in range(13)]
    stack_words = [rnd_int(r, edge) if r.random() < 0.5 else scratch_ptr(r) for _ in range(64)]
    slot, stack_slot = 0, 0
    for k in (kinds if kinds is not None else ["x", "x", "x", "x"]):
        if k == "x":  # unknown signature: any of int / float bits / pointer
            k = r.choice("ifp")
        if k == "d":
            slot += slot & 1
            val = rnd_f64(r, edge)
            lo, hi = val & 0xFFFFFFFF, val >> 32
            if slot <= 2:
                regs[slot], regs[slot + 1] = lo, hi
                slot += 2
            else:
                slot = 4
                stack_slot += stack_slot & 1
                if stack_slot < 62:
                    stack_words[stack_slot], stack_words[stack_slot + 1] = lo, hi
                stack_slot += 2
            continue
        val = scratch_ptr(r) if k == "p" else rnd_f32(r, edge) if k == "f" else rnd_int(r, edge)
        if slot < 4:
            regs[slot] = val
            slot += 1
        elif stack_slot < 64:
            stack_words[stack_slot] = val
            stack_slot += 1
    st = CPUState()
    for i in range(13):
        st.r[i] = regs[i]
    st.r[13], st.r[14], st.r[15] = SP_INIT, RET, 0
    st.n, st.z, st.c, st.v, st.q = (r.getrandbits(1) for _ in range(5))
    st.ge = r.getrandbits(4)
    st.fpscr = r.getrandbits(4) << 28
    for i in range(32):
        st.d[i] = rnd_f64(r, edge) if r.random() < 0.5 else (rnd_f32(r, edge) | (rnd_f32(r, edge) << 32))
    stack = bytearray(r.randbytes(STACK_SIZE))
    stack[SP_INIT - STACK:SP_INIT - STACK + 256] = struct.pack("<64I", *stack_words)
    # scratch: one of a few pre-generated pointer-rich images, with 64 fresh words
    scr = bytearray(r.choice(scratch_pool))
    for _ in range(64):
        o = r.randrange(0, SCRATCH_SIZE // 4) * 4
        w = r.choice((scratch_ptr(r) & ~3, rnd_int(r, edge), rnd_f32(r, edge), 0))
        scr[o:o + 4] = struct.pack("<I", w)
    return st, bytes(scr), bytes(stack)


# ---- the two machines ----------------------------------------------------------------------
class Lifted:
    def __init__(self, dll):
        self.dll = ctypes.CDLL(os.path.abspath(dll))
        self.dll.h_mem.restype = ctypes.c_void_p
        self.dll.h_call.restype = ctypes.c_uint32
        self.dll.h_call.argtypes = [ctypes.c_uint32, ctypes.POINTER(CPUState)]
        self.dll.h_last_error.restype = ctypes.c_char_p
        err = ctypes.create_string_buffer(512)
        if not self.dll.h_init(MAIN_LIB.encode(), err, 512):
            raise RuntimeError(err.value.decode())
        for a, s in ((SCRATCH, SCRATCH_SIZE), (STACK, STACK_SIZE)):
            assert self.dll.h_map(a, s)
        self.base = self.dll.h_mem()

    def write(self, a, data):
        ctypes.memmove(self.base + a, data, len(data))

    def read(self, a, n):
        return ctypes.string_at(self.base + a, n)

    def call(self, addr, st):
        return self.dll.h_call(addr, ctypes.byref(st))

    def last_error(self):
        return self.dll.h_last_error().decode(errors="replace")


def fake_import(index, r0, r1, r2, r3):
    rotl = lambda x, k: ((x << k) | (x >> (32 - k))) & 0xFFFFFFFF  # noqa: E731
    x = (index * 0x9E3779B1 & 0xFFFFFFFF) ^ r0 ^ rotl(r1, 7) ^ rotl(r2, 13) ^ rotl(r3, 19)
    x ^= x >> 16
    x = x * 0x85EBCA6B & 0xFFFFFFFF
    x ^= x >> 13
    x = x * 0xC2B2AE35 & 0xFFFFFFFF
    x ^= x >> 16
    return x, (x * 3 + index) & 0xFFFFFFFF


class Original:
    def __init__(self):
        from loader_check import build_unicorn
        self.uc, self.regions, _, self.imports, _ = build_unicorn(MAIN_LIB)
        uc = self.uc
        uc.mem_map(SCRATCH, SCRATCH_SIZE)
        uc.mem_map(STACK, STACK_SIZE)
        # Same protections as the runtime loader: text R-X, RELRO read-only.
        uc.mem_protect(lift.IMAGE_BASE, RX_END - lift.IMAGE_BASE, UC_PROT_READ | UC_PROT_EXEC)
        uc.mem_protect(RELRO[0], RELRO[1] - RELRO[0], UC_PROT_READ)
        uc.mem_protect(0x00C00000, 0x10000, UC_PROT_READ | UC_PROT_EXEC)
        uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        # imports: the same deterministic fake as platform/desktop/tests/fake_imports.c
        self.import_names = {e["addr"]: e["name"] for e in self.imports.values() if e["kind"] == "code"}
        self.stopped_in = None
        uc.hook_add(UC_HOOK_CODE, self._import_hook, begin=0x00C00000, end=RET - 1)

    NORETURN = {"abort", "__stack_chk_fail", "__assert2", "_ZSt24__stl_throw_length_errorPKc",
                "_ZSt24__stl_throw_out_of_rangePKc"}

    def _import_hook(self, uc, addr, size, ud):
        name = self.import_names.get(addr)
        if name in self.NORETURN:  # the original stops here; the lifted code traps after the call
            self.stopped_in = name
            uc.emu_stop()
            return
        r0, r1, r2, r3 = (uc.reg_read(UC_R[i]) for i in range(4))
        r0, r1 = fake_import((addr - 0x00C00000) // 4, r0, r1, r2, r3)
        uc.reg_write(UC_R[0], r0)
        uc.reg_write(UC_R[1], r1)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_R[14]))

    def run(self, addr, st):
        uc = self.uc
        for i in range(15):
            uc.reg_write(UC_R[i], st.r[i])
        cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        cpsr = (cpsr & ~0xF80F0000) | (st.n << 31) | (st.z << 30) | (st.c << 29) | (st.v << 28) | (st.q << 27) | (st.ge << 16)
        uc.reg_write(UC_ARM_REG_CPSR, cpsr)
        uc.reg_write(UC_ARM_REG_FPSCR, st.fpscr)
        for i in range(32):
            uc.reg_write(UC_D[i], st.d[i])
        self.stopped_in = None
        try:
            uc.emu_start(addr, RET, count=self.budget)
        except UcError as e:
            return f"fault: {e}"
        if self.stopped_in:
            return f"original called noreturn import {self.stopped_in}"
        pc = uc.reg_read(UC_ARM_REG_PC)
        if pc != RET:
            return "no return within step budget"
        return None

    def state(self):
        uc = self.uc
        st = CPUState()
        for i in range(15):
            st.r[i] = uc.reg_read(UC_R[i])
        st.r[15] = uc.reg_read(UC_ARM_REG_PC)
        cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        st.n, st.z, st.c, st.v, st.q = ((cpsr >> b) & 1 for b in (31, 30, 29, 28, 27))
        st.ge = (cpsr >> 16) & 0xF
        st.fpscr = uc.reg_read(UC_ARM_REG_FPSCR)
        for i in range(32):
            st.d[i] = uc.reg_read(UC_D[i])
        return st


def diff_state(a, b):
    out = []
    for i in range(16):
        if a.r[i] != b.r[i]:
            out.append(f"r{i} orig={a.r[i]:#x} lifted={b.r[i]:#x}")
    for f in ("n", "z", "c", "v", "q", "ge"):
        if getattr(a, f) != getattr(b, f):
            out.append(f"{f} orig={getattr(a, f)} lifted={getattr(b, f)}")
    if (a.fpscr & FPSCR_MASK) != (b.fpscr & FPSCR_MASK):
        out.append(f"fpscr orig={a.fpscr:#x} lifted={b.fpscr:#x}")
    for i in range(32):
        if a.d[i] != b.d[i]:
            out.append(f"d{i} orig={a.d[i]:#018x} lifted={b.d[i]:#018x}")
    return out


def diff_mem(orig, lifted, start, size, label):
    a, b = bytes(orig.uc.mem_read(start, size)), lifted.read(start, size)
    if a == b:
        return []
    first = next(i for i in range(size) if a[i] != b[i])
    count = sum(1 for i in range(size) if a[i] != b[i])
    return [f"{label}: {count} bytes differ, first at {start + first:#x} orig={a[first]:#04x} lifted={b[first]:#04x}"]


# ---- selection, build -----------------------------------------------------------------------
FEATURE_RE = re.compile(r"\b(add_c|lsl_c|lsr_c|asr_c|ror_c|rrx_c|lsl_r|lsr_r|asr_r|ror_r|clz32|rbit32|rev32|rev16|revsh|"
                        r"ssat|usat|ld8|ld16|ld32|ld64|st8|st16|st32|st64|f\w+32|f\w+64|cvt_\w+|vfp_imm\d+|"
                        r"n_\w+|nf_\w+|f16_to_f32|f32_to_f16|guest_call|guest_bad_return|switch)\b")


def features(csrc):
    f = set(re.findall(r"/\* [0-9a-f]{8}: [0-9a-f]{8}  (\S+)", csrc))
    f |= set(FEATURE_RE.findall(csrc))
    if re.search(r"fn_[0-9a-f]{8}\(c\); if \(c->r\[15\]", csrc):
        f.add("<direct call>")
    if re.search(r"SYNC_OUT\(\); fn_[0-9a-f]{8}\(c\); return;", csrc):
        f.add("<tail call>")
    return f


def category(src, info):
    if re.search(r"\bn_\w+\(|nf_\w+", src):
        return "neon"
    if "switch (" in src:
        return "switch"
    if info["calls"]:
        return "calls"
    return "leaf"


def select(prog, results, n, quotas, max_size=2000, seed=5):
    """Greedy feature coverage first, then random functions per category up to the quotas."""
    rng = random.Random(seed)
    cands = {}
    for (a, mode), (src, info) in results.items():
        if mode != "A" or info["traps"] or not (8 <= info["end"] - a <= max_size):
            continue
        cands[a] = (features(src), category(src, info), info)
    chosen, covered = [], set()
    pool = dict(cands)
    while len(chosen) < n and pool:
        best = max(pool, key=lambda a: (len(pool[a][0] - covered), -(cands[a][2]["end"] - a)))
        if not pool[best][0] - covered:
            break
        chosen.append(best)
        covered |= pool.pop(best)[0]
    by_cat = collections.defaultdict(list)
    for a, (f, cat, info) in pool.items():
        by_cat[cat].append(a)
    have = collections.Counter(cands[a][1] for a in chosen)
    for cat, want in quotas.items():
        lst = sorted(by_cat[cat])
        rng.shuffle(lst)
        chosen += lst[:max(0, want - have[cat])]
    chosen = list(dict.fromkeys(chosen))  # no duplicates
    return chosen, covered, {a: cands[a][1] for a in chosen}


def build_dll(prog, results):
    gen = os.path.join(OUT, "gen")
    # EQUIV_REUSE=1: the library already built in OUT (one process per function on macOS, where a function that traps
    # kills the harness - 2026-11-11); EQUIV_OPT: the lifted code's -O level (the app builds it at 2)
    if os.environ.get("EQUIV_REUSE") == "1" and os.path.exists(os.path.join(OUT, "equiv.dll")):
        return os.path.join(OUT, "equiv.dll")
    lift.write_output(prog, results, gen)
    subprocess.run([sys.executable, os.path.join("tools", "build_lifted.py"), "-O", os.environ.get("EQUIV_OPT", "1"), "--src", gen,
                    "--out", os.path.join(OUT, "obj")], check=True)
    dll = os.path.join(OUT, "equiv.dll")
    subprocess.run(["clang", "-std=c11", "-O1", "-Iruntime", "-c", "platform/desktop/tests/fake_imports.c",
                    "-o", os.path.join(OUT, "fake_imports.o")], check=True)
    subprocess.run(["clang++", "-std=c++17", "-O1", "-shared", "-D_CRT_SECURE_NO_WARNINGS", "-Iruntime", "-o", dll,
                    "platform/desktop/tests/equiv_harness.cpp", "runtime/guest_memory.cpp", "runtime/elf_loader.cpp",
                    "runtime/guest_dispatch.cpp", "runtime/fast_math.cpp", "-I" + gen, "platform/desktop/host_vmem.cpp", os.path.join(OUT, "fake_imports.o"),
                    os.path.join(OUT, "obj", "liblifted.a")], check=True)
    return dll


# ---- main ------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=150, help="functions picked by greedy feature coverage")
    ap.add_argument("--neon", type=int, default=60)
    ap.add_argument("--switch", type=int, default=30)
    ap.add_argument("--calls", type=int, default=120)
    ap.add_argument("--leaf", type=int, default=40)
    ap.add_argument("--cases", type=int, default=500)
    ap.add_argument("--budget", type=int, default=STEP_BUDGET, help="Unicorn step budget per case")
    ap.add_argument("--mutate", choices=sorted(MUTATIONS), help="break the lifter on purpose; expect failures")
    ap.add_argument("--out", default=os.path.join("build", "m5"), help="build/log directory")
    ap.add_argument("only", nargs="*", help="guest addresses (0x..., 0x..._t for Thumb) instead of a selection")
    args = ap.parse_args()
    global OUT
    OUT = args.out
    if args.mutate:
        MUTATIONS[args.mutate]()
        OUT = os.path.join("build", "m5", "mutation")
    os.makedirs(OUT, exist_ok=True)

    prog = lift.Program()
    results = lift.lift_all(prog)
    if args.only:
        chosen = [(int(x[:-2], 16), "T") if x.endswith("_t") else (int(x, 16), "A") for x in args.only]
        covered, cats = set(), {k: "thumb" if k[1] == "T" else "?" for k in chosen}
    else:
        chosen, covered, cats = select(prog, results, args.n,
                                       {"neon": args.neon, "switch": args.switch, "calls": args.calls, "leaf": args.leaf})
        cats = {(a, "A"): c for a, c in cats.items()}
        chosen = [(a, "A") for a in chosen]
    dll = build_dll(prog, results)
    demangled = {int(r["addr"], 16) + lift.IMAGE_BASE: r["demangled"]
                 for r in csv.DictReader(open(os.path.join("analysis", "ASN_functions.csv")))}

    lifted, orig = Lifted(dll), Original()
    orig.budget = args.budget
    regions = list(orig.regions)  # scratch/stack are compared per case
    out, report, member_guess = {}, [], {}
    t0 = time.time()
    for a, mode in chosen:
        src, info = results[(a, mode)]
        call_addr = a | (mode == "T")
        end, name = info["end"], prog.names.get(a, "")
        r = random.Random(a)
        kinds = param_kinds(demangled.get(a, ""))
        member_guess[a] = is_member(demangled.get(a, ""))
        passed, skipped, fails, attempts = 0, collections.Counter(), [], 0
        pool = [scratch_bytes(r, e) for e in (0.6, 0.6, 0.15, 0.15)]
        executed, case_exec = set(), set()  # coverage counts only cases that passed the comparison
        hook = orig.uc.hook_add(UC_HOOK_CODE, lambda uc, addr, sz, ud: case_exec.add(addr), begin=a, end=end - 1)
        while passed + len(fails) < args.cases and attempts < args.cases * 6 and len(fails) < 5:
            attempts += 1
            edge = 0.6 if attempts <= args.cases // 5 else 0.15
            # a qualified name may be a static member: try both with and without an implicit this
            k = kinds[1:] if kinds and kinds[0] == "p" and member_guess.get(a) and r.random() < 0.5 else kinds
            st, scr, stk = make_inputs(r, k, edge, pool)
            orig.uc.mem_write(SCRATCH, scr)
            orig.uc.mem_write(STACK, stk)
            case_exec.clear()
            why = orig.run(call_addr, st)
            if why:
                skipped[why.split(" (")[0]] += 1
                # resync the writable image state in case the faulting run wrote before faulting
                for s, z, nm in orig.regions:
                    if nm == "import_data" or nm.startswith("PT_LOAD@0x908"):
                        lo = max(s, RELRO[1])
                        lifted.write(lo, bytes(orig.uc.mem_read(lo, s + z - lo)))
                continue
            lifted.write(SCRATCH, scr)
            lifted.write(STACK, stk)
            lst = CPUState.from_buffer_copy(st)
            rc = lifted.call(call_addr, lst)
            if rc:
                err = lifted.last_error()
                m = re.search(r"guest trap at 0x([0-9a-f]+): indirect branch to an address with no lifted function", err)
                if m and (int(m.group(1), 16) & ~1, "A") not in prog.entries and (int(m.group(1), 16) & ~1, "T") not in prog.entries:
                    # random register contents made the original jump into the middle of code; the lifted
                    # runtime refuses non-entry targets by design. Not counted as a pass.
                    skipped["random input: indirect branch to a non-entry address"] += 1
                    for s_, z_, nm_ in orig.regions:
                        if nm_ == "import_data" or nm_.startswith("PT_LOAD@0x908"):
                            lo_ = max(s_, RELRO[1])
                            lifted.write(lo_, bytes(orig.uc.mem_read(lo_, s_ + z_ - lo_)))
                    continue
                fails.append(f"case {attempts}: lifted code stopped with {rc:#x} {err}")
                continue
            d = diff_state(orig.state(), lst)
            d += diff_mem(orig, lifted, SCRATCH, SCRATCH_SIZE, "scratch")
            d += diff_mem(orig, lifted, STACK, STACK_SIZE, "stack")
            if d:
                fails.append(f"case {attempts}: " + "; ".join(d[:6]))
            else:
                passed += 1
                executed |= case_exec
        orig.uc.hook_del(hook)
        img_diff = []
        for s, z, nm in regions:
            img_diff += diff_mem(orig, lifted, s, z, nm)
        if img_diff:  # resync so one function's divergence doesn't fail the next
            for s, z, nm in regions:
                if nm == "import_data" or nm.startswith("PT_LOAD@0x908"):
                    lo = max(s, RELRO[1])
                    lifted.write(lo, bytes(orig.uc.mem_read(lo, s + z - lo)))
        ok_fn = not fails and not img_diff and passed >= args.cases
        status = "pass" if ok_fn else ("fail" if fails or img_diff else "insufficient-cases")
        out[(a, mode)] = {"tested": True, "cases": passed, "attempts": attempts, "skipped": dict(skipped),
                  "result": status, "category": cats.get((a, mode), "?"),
                  "signature": "".join(kinds) if kinds is not None else "?",
                  "insn_coverage": f"{len(executed)}/{info['insns']}", "test_notes": (fails + img_diff)[:5]}
        line = (f"{status:18} {cats.get((a, mode), '?'):6} {a:#010x}{'t' if mode == 'T' else ' '} {end - a:5}B cases {passed:5} "
                f"skipped {sum(skipped.values()):5} insns {len(executed):4}/{info['insns']:<4}  {name}")
        print(line, flush=True)
        report.append(line)
        for x in (fails + img_diff)[:5]:
            print("     ", x)
            report.append("      " + x)
    elapsed = time.time() - t0

    if args.mutate:
        print(f"\nmutation {args.mutate}: {sum(1 for x in out.values() if x['result'] == 'fail')} functions FAIL "
              f"(expected > 0); status.json not written")
        return
    write_status(prog, results, out, covered)
    with open(os.path.join(OUT, "equiv_report.txt"), "w") as f:
        f.write("\n".join(report) + "\n")
    res = collections.Counter(x["result"] for x in out.values())
    print(f"\nthis run: {dict(res)}, {sum(x['cases'] for x in out.values())} cases, {elapsed:.0f}s")


def write_status(prog, results, tested, covered):
    """recomp/status.json: every lifted entry with its traps; tested ones carry results.
    Results of earlier runs are kept for entries not re-tested now."""
    path = os.path.join("recomp", "status.json")
    old = json.load(open(path)) if os.path.exists(path) else {"functions": {}, "summary": {}}
    allfn = {}
    for (a, mode), (src, info) in results.items():
        key = f"0x{a:08x}" + ("_t" if mode == "T" else "")
        e = {"name": prog.names.get(a, ""), "mode": mode, "source": prog.entries[(a, mode)],
             "lifted": not info["traps"], "insns": info["insns"], "tested": False, "cases": 0}
        if info["traps"]:
            e["traps"] = sorted({f for _, f in info["traps"]})
        prev = old["functions"].get(key)
        if prev and prev.get("tested") and (a, mode) not in tested:
            for k in ("tested", "cases", "attempts", "skipped", "result", "category", "signature",
                      "insn_coverage", "test_notes", "notes"):
                if k in prev:
                    e[k] = prev[k]
        if (a, mode) in tested:
            e.update(tested[(a, mode)])
        allfn[key] = e
    covered |= set(old["summary"].get("features_covered", []))
    t = [v for v in allfn.values() if v.get("tested")]
    summary = {"entries": len(allfn), "fully_lifted": sum(1 for v in allfn.values() if v["lifted"]),
               "with_traps": sum(1 for v in allfn.values() if not v["lifted"]),
               "instructions": sum(v["insns"] for v in allfn.values()),
               "tested": len(t), "passed": sum(1 for v in t if v.get("result") == "pass"),
               "failed": sum(1 for v in t if v.get("result") == "fail"),
               "insufficient_cases": sum(1 for v in t if v.get("result") == "insufficient-cases"),
               "total_cases": sum(v["cases"] for v in t), "features_covered": sorted(covered)}
    with open(path, "w") as f:  # one entry per line keeps diffs readable
        f.write('{"summary": ' + json.dumps(summary, sort_keys=True) + ',\n"functions": {\n')
        f.write(",\n".join(json.dumps(k) + ": " + json.dumps(v, sort_keys=True, separators=(",", ":"))
                           for k, v in sorted(allfn.items())))
        f.write("\n}}\n")


def _mut_cond():
    lift.COND[8], lift.COND[9] = lift.COND[9], lift.COND[8]   # swap HI / LS


def _mut_shift_carry():
    lift.SHIFT_C[1], lift.SHIFT_C[2] = lift.SHIFT_C[2], lift.SHIFT_C[1]  # LSR <-> ASR with carry


def _mut_vfp():
    orig = lift.vfp_dp

    def bad(cx, w):  # VADD becomes VSUB
        if (lift.bits(w, 23, 23) << 2 | lift.bits(w, 21, 20)) == 3 and not lift.bits(w, 6, 6):
            w |= 1 << 6
        return orig(cx, w)
    lift.vfp_dp = bad


def _mut_ldm_order():
    orig = lift.ldm_stm

    def bad(cx, w):  # load registers of an LDM in reverse address order
        orig(cx, w)
        if lift.bits(w, 20, 20) and len(cx.lines) > 2:
            loads = [i for i, l in enumerate(cx.lines) if "= ld32(ba_ +" in l]
            if len(loads) > 1:
                vals = [cx.lines[i].split(" = ")[1] for i in loads]
                for i, v in zip(loads, reversed(vals)):
                    cx.lines[i] = cx.lines[i].split(" = ")[0] + " = " + v
    lift.ldm_stm = bad


def _mut_neon_mla():
    orig = lift.neon_dp

    def bad(cx, w):  # NEON VMLA.F32 becomes VMLS.F32
        if lift.bits(w, 23, 23) == 0 and lift.bits(w, 11, 8) == 13 and lift.bits(w, 4, 4) and not lift.bits(w, 24, 24):
            w |= 1 << 21
        return orig(cx, w)
    lift.neon_dp = bad


def _mut_call_return():
    orig = lift.Ctx.call

    def bad(self, target, thumb=False):  # callers lose the caller-saved r0 result
        orig(self, target, thumb)
        self.lines[-1] = self.lines[-1].replace("SYNC_IN();", "{ uint32_t keep_ = r0; SYNC_IN(); r0 = keep_; }")
    lift.Ctx.call = bad


MUTATIONS = {"cond_hi_ls": _mut_cond, "shift_carry": _mut_shift_carry, "vadd_vsub": _mut_vfp,
             "ldm_order": _mut_ldm_order, "neon_mla": _mut_neon_mla, "call_return": _mut_call_return}


if __name__ == "__main__":
    main()
