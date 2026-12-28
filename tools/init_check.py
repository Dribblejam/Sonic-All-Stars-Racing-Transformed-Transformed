"""M6: run the init_array constructors in lifted code and, in lockstep, the original code in Unicorn.

Two copies of build/process_dll.dll are loaded (separate globals):
  A runs the lifted constructors;
  B provides guest memory + the import layer for Unicorn, which maps B's memory directly and runs the
    original ARM/Thumb code; import trampolines call B's import layer.
After every constructor: registers, every guest memory region, and the import-call trace must match.
Also reported per constructor: imports called, heap growth, atexit registrations, changed data objects.

usage: python tools/init_check.py [--limit N]
writes analysis/m6_constructors.md and build/m6/*
"""
import argparse
import collections
import ctypes
import os
import shutil
import sys

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, UC_PROT_EXEC, UC_PROT_READ, Uc, UcError
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_FPEXC, UC_ARM_REG_FPSCR, UC_ARM_REG_PC

sys.path.insert(0, os.path.dirname(__file__))
from elfmap import MAIN_LIB, ElfMap  # noqa: E402
from equiv import CPUState, FPSCR_MASK, UC_D, UC_R, diff_state  # noqa: E402

OUT = os.path.join("build", "m6")
HOST_RETURN = 0x00C0FFFC
IMPORT_CODE = (0x00C00000, 0x00C0FFF0)
TEXT = (0x10000, 0x913000)
RELRO = (0x918000, 0x948000)
DATA = (0x948000, 0xAA3000)  # writable part of the image (.data, .bss)
BUDGET = 200_000_000


class Proc:
    def __init__(self, tag):
        path = os.path.abspath(os.path.join(OUT, f"proc_{tag}.dll"))
        shutil.copy(os.path.join("build", "process_dll.dll"), path)
        d = self.d = ctypes.CDLL(path)
        d.p_mem.restype = ctypes.c_void_p
        d.p_cpu.restype = ctypes.POINTER(CPUState)
        d.p_last_error.restype = ctypes.c_char_p
        d.p_call.restype = d.p_import.restype = ctypes.c_uint32
        d.p_call.argtypes = [ctypes.c_uint32]
        d.p_import.argtypes = [ctypes.POINTER(CPUState), ctypes.c_uint32]
        d.p_invoke_count.restype = ctypes.c_uint64
        err = ctypes.create_string_buffer(512)
        if not d.p_start(MAIN_LIB.encode(), err, 512):
            raise RuntimeError(err.value.decode())
        self.base = d.p_mem()
        self.trace_path = os.path.abspath(os.path.join(OUT, f"trace_{tag}.txt"))
        d.p_trace(self.trace_path.encode())
        self.trace_pos = 0

    def regions(self):
        buf = (ctypes.c_uint32 * 512)()
        n = self.d.p_regions(buf, 256)
        return [(buf[2 * i], buf[2 * i + 1]) for i in range(n)]

    def read(self, a, n):
        return ctypes.string_at(self.base + a, n)

    def new_trace(self):
        self.d.p_flush()
        with open(self.trace_path) as f:
            f.seek(self.trace_pos)
            s = f.read()
            self.trace_pos = f.tell()
        return s

    def error(self):
        return self.d.p_last_error().decode(errors="replace")


class Original:
    """Unicorn running the original code on B's memory."""

    def __init__(self, b):
        self.b = b
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.mapped = set()
        self.sync_regions()
        self.uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        st = b.d.p_cpu().contents
        for i in range(15):
            self.uc.reg_write(UC_R[i], st.r[i])
        self.uc.hook_add(UC_HOOK_CODE, self._import, begin=IMPORT_CODE[0], end=IMPORT_CODE[1] - 1)
        self.error = None

    def sync_regions(self):
        for s, z in self.b.regions():
            if (s, z) in self.mapped:
                continue
            self.uc.mem_map_ptr(s, z, UC_PROT_ALL, self.b.base + s)
            self.mapped.add((s, z))
            if s == TEXT[0]:
                self.uc.mem_protect(TEXT[0], TEXT[1] - TEXT[0], UC_PROT_READ | UC_PROT_EXEC)
            if s <= RELRO[0] < s + z:
                self.uc.mem_protect(RELRO[0], RELRO[1] - RELRO[0], UC_PROT_READ)
            if s == IMPORT_CODE[0]:
                self.uc.mem_protect(s, z, UC_PROT_READ | UC_PROT_EXEC)

    def state(self):
        uc = self.uc
        st = CPUState()
        for i in range(15):
            st.r[i] = uc.reg_read(UC_R[i])
        st.r[15] = uc.reg_read(UC_ARM_REG_PC)
        cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        st.n, st.z, st.c, st.v, st.q = ((cpsr >> k) & 1 for k in (31, 30, 29, 28, 27))
        st.ge = (cpsr >> 16) & 0xF
        st.fpscr = uc.reg_read(UC_ARM_REG_FPSCR)
        for i in range(32):
            st.d[i] = uc.reg_read(UC_D[i])
        return st, cpsr

    def _import(self, uc, addr, size, ud):
        st, cpsr = self.state()
        st.r[15] = addr
        rc = self.b.d.p_import(ctypes.byref(st), (addr - IMPORT_CODE[0]) // 4)
        if rc:
            self.error = f"import at {addr:#x} stopped: {self.b.error()}"
            uc.emu_stop()
            return
        for i in range(15):
            uc.reg_write(UC_R[i], st.r[i])
        cpsr = (cpsr & ~0xF80F0000) | (st.n << 31) | (st.z << 30) | (st.c << 29) | (st.v << 28) | (st.q << 27) | (st.ge << 16)
        uc.reg_write(UC_ARM_REG_CPSR, cpsr)
        uc.reg_write(UC_ARM_REG_FPSCR, st.fpscr)
        for i in range(32):
            uc.reg_write(UC_D[i], st.d[i])
        self.sync_regions()  # the heap may have grown
        uc.reg_write(UC_ARM_REG_PC, st.r[15])  # bit0 selects Thumb

    def call(self, target):
        self.error = None
        self.uc.reg_write(UC_R[14], HOST_RETURN)
        try:
            self.uc.emu_start(target, HOST_RETURN, count=BUDGET)
        except UcError as e:
            return f"fault: {e} at pc={self.uc.reg_read(UC_ARM_REG_PC):#x}"
        if self.error:
            return self.error
        if self.uc.reg_read(UC_ARM_REG_PC) != HOST_RETURN:
            return f"stopped at {self.uc.reg_read(UC_ARM_REG_PC):#x} (step budget?)"
        return None


def changed_objects(m, before, after, base):
    """Names of data symbols whose bytes changed (falls back to section+offset)."""
    names = collections.OrderedDict()
    blk = 4096
    for off in range(0, len(before), blk):
        if before[off:off + blk] == after[off:off + blk]:
            continue
        for i in range(off, min(off + blk, len(before))):
            if before[i] != after[i]:
                a = base + i - 0x10000  # ELF vaddr
                o = m.obj_at(a)
                key = m.objects[o][0] if o is not None else f"{m.section_of(a)}+{a:#x}"
                names[key] = names.get(key, 0) + 1
    return names


def demangle_list(names):
    try:
        import cxxfilt  # optional
        return [cxxfilt.demangle(x) for x in names]
    except Exception:
        return list(names)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    a, b = Proc("A"), Proc("B")
    orig = Original(b)
    m = ElfMap()
    buf = (ctypes.c_uint32 * 256)()
    ctors = [buf[i] for i in range(a.d.p_constructors(buf, 256))]
    if args.limit:
        ctors = ctors[:args.limit]
    rows, first_bad = [], None
    for i, f in enumerate(ctors):
        data_before = a.read(DATA[0], DATA[1] - DATA[0])
        inv_a, inv_b = a.d.p_invoke_count(), b.d.p_invoke_count()
        rc = a.d.p_call(f)
        lifted_err = a.error() if rc else None
        orig_err = orig.call(f)
        ta, tb = a.new_trace(), b.new_trace()
        problems = []
        if lifted_err:
            problems.append(f"lifted stopped: {lifted_err}")
        if orig_err:
            problems.append(f"original stopped: {orig_err}")
        st_o, _ = orig.state()
        st_o.r[15] = HOST_RETURN
        d = diff_state(st_o, a.d.p_cpu().contents)
        if d:
            problems.append("registers: " + "; ".join(d[:6]))
        ra, rb = a.regions(), b.regions()
        if ra != rb:
            problems.append(f"region lists differ ({len(ra)} vs {len(rb)})")
        for s, z in ra:
            if (s, z) in rb and a.read(s, z) != b.read(s, z):
                x, y = a.read(s, z), b.read(s, z)
                k = next(j for j in range(z) if x[j] != y[j])
                cnt = sum(1 for j in range(z) if x[j] != y[j])
                problems.append(f"memory {s:#x}+{z:#x}: {cnt} bytes differ, first at {s + k:#x}")
        if ta != tb:
            la, lb = ta.splitlines(), tb.splitlines()
            k = next((j for j in range(min(len(la), len(lb))) if la[j] != lb[j]), min(len(la), len(lb)))
            problems.append(f"import traces differ at call {k}: lifted '{la[k] if k < len(la) else '<end>'}' "
                            f"vs original '{lb[k] if k < len(lb) else '<end>'}'")
        data_after = a.read(DATA[0], DATA[1] - DATA[0])
        objs = changed_objects(m, data_before, data_after, DATA[0])
        imports = collections.Counter(l.split("(")[0][len("import "):] for l in ta.splitlines() if l.startswith("import "))
        row = {"i": i, "addr": f, "ok": not problems, "problems": problems, "imports": imports, "objects": objs,
               "invokes_a": a.d.p_invoke_count() - inv_a, "invokes_b": b.d.p_invoke_count() - inv_b,
               "atexit": [l for l in ta.splitlines() if l.startswith("import __cxa_atexit") or l.startswith("import __aeabi_atexit")]}
        rows.append(row)
        status = "MATCH" if not problems else "MISMATCH"
        print(f"[{i:3}] {f:#010x} {status:8} imports={sum(imports.values()):3} objects={len(objs):3} "
              f"{', '.join(list(objs)[:3])}", flush=True)
        for p in problems:
            print("      ", p)
        if problems and first_bad is None:
            first_bad = i
            if lifted_err or orig_err:
                break  # states can no longer be compared meaningfully
    write_report(rows, first_bad)


def write_report(rows, first_bad):
    ok = sum(1 for r in rows if r["ok"])
    lines = ["# M6: init_array constructors, lifted vs original (lockstep)", "",
             "Generated by `python tools/init_check.py` (raw logs: build/m6/). Each constructor ran once in lifted "
             "code (process A) and once as original ARM/Thumb code in Unicorn (process B's memory and import layer). "
             "After each: registers, every guest memory region and the import-call trace were compared.", "",
             f"**{ok} / {len(rows)} constructors match exactly.**" +
             (f" First mismatch: constructor {first_bad}." if first_bad is not None else ""), "",
             "| # | address | result | imports called | heap/registrations | data objects written (count of bytes) |",
             "|---:|---|---|---|---|---|"]
    for r in rows:
        imps = ", ".join(f"{k} x{v}" if v > 1 else k for k, v in r["imports"].most_common())
        regs = []
        if r["atexit"]:
            regs.append(f"{len(r['atexit'])} atexit")
        if r["invokes_a"]:
            regs.append(f"{r['invokes_a']} host->guest callbacks")
        objs = list(r["objects"].items())
        shown = ", ".join(f"`{k}` ({v})" for k, v in objs[:6]) + (f", +{len(objs) - 6} more" if len(objs) > 6 else "")
        lines.append(f"| {r['i']} | {r['addr']:#010x} | {'match' if r['ok'] else 'MISMATCH'} | {imps or '-'} | "
                     f"{', '.join(regs) or '-'} | {shown or '-'} |")
    bad = [r for r in rows if not r["ok"]]
    if bad:
        lines += ["", "## Mismatches", ""]
        for r in bad:
            lines.append(f"- constructor {r['i']} ({r['addr']:#x}):")
            lines += [f"  - {p}" for p in r["problems"]]
    lines += ["", "Callbacks from host imports into guest code (pthread_once, qsort, atexit) run lifted code on "
              "both sides, because Unicorn cannot be re-entered from an import hook. Their count per "
              "constructor is shown above; they are covered by the lifted side's own equivalence tests."]
    with open(os.path.join("analysis", "m6_constructors.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\n{ok}/{len(rows)} constructors match; report: analysis/m6_constructors.md")


if __name__ == "__main__":
    main()
