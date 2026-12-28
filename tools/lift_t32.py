"""T32 (Thumb / Thumb-2) lifting, used by lift.py for the library's Thumb entries.

Same contract as the A32 lifter: `void fn_<addr>_t(CPUState* c)`, registers and flags in locals,
every instruction conditional (IT blocks and conditional branches), unsupported encodings become
loud guest_trap() calls. Semantics follow the ARMv7-A ARM pseudocode for the T32 encodings.
Differences from A32 that matter here: PC reads as addr + 4 (Align(PC, 4) for literal/ADR forms),
16-bit data-processing sets flags only outside an IT block, Thumb return addresses carry bit 0.
"""
from lift import (COND, IMAGE_BASE, SHIFT_C, Ctx, Function, Unsupported, _Synthetic, bits, fn_name, h,
                  shift_imm_carry, shift_imm_pure)
from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

_cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

LOGIC = {"and": "{a} & {b}", "eor": "{a} ^ {b}", "orr": "{a} | {b}", "orn": "{a} | ~{b}", "bic": "{a} & ~{b}",
         "mov": "{b}", "mvn": "~{b}", "tst": "{a} & {b}", "teq": "{a} ^ {b}"}
NOWRITE = {"tst", "teq", "cmp", "cmn"}


class TCtx(Ctx):
    def __init__(self, fn, addr, size, hw1, hw2, cond, in_it):
        super().__init__(fn, addr, (hw1 << 16) | hw2 if size == 4 else hw1, None)
        self.size, self.hw1, self.hw2, self.cond, self.in_it = size, hw1, hw2, cond, in_it

    def R(self, n):
        return h(self.addr + 4) if n == 15 else f"r{n}"

    def pc_align(self):
        return (self.addr + 4) & ~3

    def ret_addr(self):
        return (self.addr + self.size) | 1

    def call(self, target, thumb=True):
        ret = self.ret_addr()
        self.calls.append(("call", target))
        self.emit(f"r14 = {h(ret)}; SYNC_OUT(); {self.direct(target, thumb)}; "
                  f"if (c->r[15] != {h(ret)}) guest_bad_return(c, {h(ret)}, {h(self.addr)}); SYNC_IN();")
        self.noreturn_check(target)

    def indirect_call(self, expr):
        ret = self.ret_addr()
        self.calls.append(("icall", None))
        self.emit(f"uint32_t j_ = {expr}; r14 = {h(ret)}; SYNC_OUT(); guest_call(c, j_); "
                  f"if (c->r[15] != {h(ret)}) guest_bad_return(c, {h(ret)}, {h(self.addr)}); SYNC_IN();")

    def indirect_jump(self, expr):
        self.calls.append(("ijump", None))
        self.emit(f"uint32_t j_ = {expr}; SYNC_OUT(); guest_call(c, j_); return;")
        self.falls = False

    def branch_t(self, target):
        """Thumb branch to a Thumb address."""
        if self.fn.start <= target < self.fn.end:
            self.succ.append(target)
            self.emit(f"goto L_{target:08x};")
        else:
            self.calls.append(("tail", target))
            self.emit(f"SYNC_OUT(); {self.direct(target, True)}; return;")


def write_pc_or_reg(cx, rd, expr):
    """Write a result; an ALU write to pc in Thumb is BranchWritePC (stays in Thumb)."""
    if rd == 15:
        cx.indirect_jump(f"({expr}) | 1u")
    else:
        cx.emit(f"r{rd} = {expr};")


def dp(cx, op, s, rd, a, b, carry):
    if op in LOGIC:
        cx.emit(f"uint32_t res_ = {LOGIC[op].format(a=a, b=b)};")
        if s:
            cx.emit("n = res_ >> 31; z = res_ == 0;")
            if carry not in (None, "cf"):
                cx.emit(f"cf = {carry};")
    else:
        x, y, ci = {"add": (a, b, "0"), "adc": (a, b, "cf"), "sub": (a, f"~{b}", "1"), "sbc": (a, f"~{b}", "cf"),
                    "rsb": (b, f"~{a}", "1"), "cmp": (a, f"~{b}", "1"), "cmn": (a, b, "0")}[op]
        if s:
            cx.emit(f"uint32_t res_ = add_c({x}, {y}, {ci}, &n, &z, &cf, &v);")
        else:
            cx.emit(f"uint32_t res_ = {x} + ({y}) + {ci};")
    if op not in NOWRITE:
        write_pc_or_reg(cx, rd, "res_")


def thumb_expand_imm(imm12):
    """ThumbExpandImm_C -> (value, carry expr)"""
    if (imm12 >> 10) == 0:
        imm8, kind = imm12 & 0xFF, (imm12 >> 8) & 3
        v = [imm8, (imm8 << 16) | imm8, (imm8 << 24) | (imm8 << 8), imm8 * 0x01010101][kind]
        return v, "cf"
    unrot = 0x80 | (imm12 & 0x7F)
    rot = imm12 >> 7
    v = ((unrot >> rot) | (unrot << (32 - rot))) & 0xFFFFFFFF
    return v, str(v >> 31)


def load(cx, size, signed, addr):
    if size == 4:
        return f"ld32({addr})"
    if size == 2:
        return f"(uint32_t)(int32_t)(int16_t)ld16({addr})" if signed else f"ld16({addr})"
    return f"(uint32_t)(int32_t)(int8_t)ld8({addr})" if signed else f"ld8({addr})"


def store(size, addr, val):
    return {4: f"st32({addr}, {val});", 2: f"st16({addr}, {val});", 1: f"st8({addr}, {val});"}[size]


def ldst(cx, l, size, signed, rt, rn, off, p=1, u=1, w=0):
    """Generic single load/store: off is a C expression; p/u/w as in A32."""
    sign = "+" if u else "-"
    if rn == 15:
        if w or not p:
            raise Unsupported("t32 pc-relative with writeback")
        cx.emit(f"uint32_t ea_ = {h(cx.pc_align())} {sign} {off};")
    else:
        cx.emit(f"uint32_t ea_ = r{rn} {sign} {off};")
    addr = "ea_" if p else f"r{rn}"
    wb = (not p) or w
    if wb and rn == rt:
        raise Unsupported("t32 load/store writeback with rn == rt")
    if l:
        cx.emit(f"uint32_t t_ = {load(cx, size, signed, addr)};")
        if wb:
            cx.emit(f"r{rn} = ea_;")
        if rt == 15:
            if size != 4:
                raise Unsupported("t32 narrow load to pc")
            if rn == 13 and not p and u and wb:
                cx.ret("t_")
                cx.falls = False
            else:
                cx.indirect_jump("t_")
        else:
            cx.emit(f"r{rt} = t_;")
    else:
        if rt == 15:
            raise Unsupported("t32 store pc")
        cx.emit(store(size, addr, f"r{rt}"))
        if wb:
            cx.emit(f"r{rn} = ea_;")


def ldm_stm(cx, l, rn, regs, wb, increment=True):
    if not regs:
        raise Unsupported("t32 ldm/stm empty list")
    cnt = len(regs)
    base = "0u" if increment else f"-{4 * cnt}u"
    cx.emit(f"uint32_t ba_ = r{rn} + {base};")
    step = f"{'+' if increment else '-'} {4 * cnt}u"
    if l:
        if wb and rn in regs:
            wb = False  # 16-bit LDM: no writeback when the base is loaded
        for i, r in enumerate(regs):
            cx.emit(f"uint32_t t{r}_ = ld32(ba_ + {4 * i}u);")
        if wb:
            cx.emit(f"r{rn} = r{rn} {step};")
        for r in regs:
            if r != 15:
                cx.emit(f"r{r} = t{r}_;")
        if 15 in regs:
            if rn == 13:
                cx.ret("t15_")
                cx.falls = False
            else:
                cx.indirect_jump("t15_")
    else:
        if 15 in regs:
            raise Unsupported("t32 stm with pc")
        for i, r in enumerate(regs):
            cx.emit(f"st32(ba_ + {4 * i}u, r{r});")
        if wb:
            cx.emit(f"r{rn} = r{rn} {step};")


def sext(v, nbits):
    return v - (1 << nbits) if v & (1 << (nbits - 1)) else v


# ---- 16-bit -------------------------------------------------------------------------------------

def t16(cx, hw):
    S = not cx.in_it  # 16-bit data-processing sets flags only outside IT blocks
    top5, top6 = hw >> 11, hw >> 10
    if (hw >> 14) == 0:  # shift (imm), add, sub, mov, compare
        op = (hw >> 9) & 0x1F
        if op < 0x0C:  # LSL/LSR/ASR #imm
            typ, imm5, rm, rd = (hw >> 11) & 3, (hw >> 6) & 0x1F, (hw >> 3) & 7, hw & 7
            if S:
                if typ == 0 and imm5 == 0:  # MOVS Rd, Rm
                    dp(cx, "mov", True, rd, "0", f"r{rm}", "cf")
                else:
                    v, cy = shift_imm_carry(cx, rm, typ, imm5)
                    dp(cx, "mov", True, rd, "0", v, cy)
            else:
                dp(cx, "mov", False, rd, "0", shift_imm_pure(cx, rm, typ, imm5), None)
            return
        if op in (0x0C, 0x0D, 0x0E, 0x0F):  # ADD/SUB reg / imm3
            rd, rn, x = hw & 7, (hw >> 3) & 7, (hw >> 6) & 7
            b = h(x) if op & 2 else f"r{x}"
            dp(cx, "sub" if op & 1 else "add", S, rd, f"r{rn}", b, None)
            return
        opc, rdn, imm8 = (hw >> 11) & 3, (hw >> 8) & 7, hw & 0xFF
        name = ["mov", "cmp", "add", "sub"][opc]
        dp(cx, name, S or name == "cmp", rdn, f"r{rdn}", h(imm8), "cf")
        return
    if top6 == 0x10:  # data processing (register)
        opc, rm, rdn = (hw >> 6) & 0xF, (hw >> 3) & 7, hw & 7
        a, b = f"r{rdn}", f"r{rm}"
        if opc in (2, 3, 4, 7):  # LSL/LSR/ASR/ROR by register
            typ = {2: 0, 3: 1, 4: 2, 7: 3}[opc]
            if S:
                cx.emit("uint32_t sc_;")
                cx.emit(f"uint32_t sv_ = {SHIFT_C[typ]}({a}, ({b} & 0xffu), cf, &sc_);")
                dp(cx, "mov", True, rdn, "0", "sv_", "sc_")
            else:
                dp(cx, "mov", False, rdn, "0", f"{['lsl_r', 'lsr_r', 'asr_r', 'ror_r'][typ]}({a}, ({b} & 0xffu))", None)
            return
        if opc == 9:  # RSB Rd, Rn, #0 (NEG)
            dp(cx, "rsb", S, rdn, b, "0u", None)
            return
        if opc == 13:  # MUL
            cx.emit(f"uint32_t res_ = {a} * {b};")
            if S:
                cx.emit("n = res_ >> 31; z = res_ == 0;")
            cx.emit(f"r{rdn} = res_;")
            return
        name = {0: "and", 1: "eor", 5: "adc", 6: "sbc", 8: "tst", 10: "cmp", 11: "cmn", 12: "orr", 14: "bic",
                15: "mvn"}[opc]
        dp(cx, name, S or name in NOWRITE, rdn, a, b, "cf")
        return
    if top6 == 0x11:  # special data / branch and exchange
        opc = (hw >> 8) & 3
        rm = (hw >> 3) & 0xF
        rdn = ((hw >> 4) & 8) | (hw & 7)
        if opc == 0:  # ADD (no flags)
            if rdn == 15:  # BranchWritePC: stays in Thumb
                cx.indirect_jump(f"({cx.R(15)} + {cx.R(rm)}) | 1u")
                return
            cx.emit(f"r{rdn} = {cx.R(rdn)} + {cx.R(rm)};")
            return
        if opc == 1:
            dp(cx, "cmp", True, rdn, cx.R(rdn), cx.R(rm), None)
            return
        if opc == 2:  # MOV (no flags)
            if rdn == 15:  # BranchWritePC: stays in Thumb
                cx.indirect_jump(f"{cx.R(rm)} | 1u")
                return
            cx.emit(f"r{rdn} = {cx.R(rm)};")
            return
        if (hw >> 7) & 1:  # BLX Rm
            cx.indirect_call(f"r{rm}")
            return
        if rm == 14:  # BX LR
            cx.ret("r14")
            cx.falls = False
            return
        if rm == 15:  # BX PC: switch to ARM at Align(PC, 4)
            target = cx.pc_align()
            cx.calls.append(("tail", target))
            cx.emit(f"SYNC_OUT(); {cx.direct(target, False)}; return;")
            cx.falls = False
            return
        cx.indirect_jump(f"r{rm}")
        return
    if top5 == 0x09:  # LDR literal
        rt, imm = (hw >> 8) & 7, (hw & 0xFF) * 4
        ldst(cx, 1, 4, False, rt, 15, h(imm))
        return
    if (hw >> 12) == 0x5:  # load/store register offset
        opb, rm, rn, rt = (hw >> 9) & 7, (hw >> 6) & 7, (hw >> 3) & 7, hw & 7
        l, size, signed = [(0, 4, 0), (0, 2, 0), (0, 1, 0), (1, 1, 1), (1, 4, 0), (1, 2, 0), (1, 1, 0), (1, 2, 1)][opb]
        ldst(cx, l, size, signed, rt, rn, f"r{rm}")
        return
    if (hw >> 13) == 0x3 or (hw >> 12) == 0x8:  # load/store immediate
        imm5, rn, rt = (hw >> 6) & 0x1F, (hw >> 3) & 7, hw & 7
        if (hw >> 13) == 0x3:
            size = 1 if (hw >> 12) & 1 else 4
        else:
            size = 2
        ldst(cx, (hw >> 11) & 1, size, False, rt, rn, h(imm5 * size))
        return
    if (hw >> 12) == 0x9:  # SP-relative load/store
        rt, imm = (hw >> 8) & 7, (hw & 0xFF) * 4
        ldst(cx, (hw >> 11) & 1, 4, False, rt, 13, h(imm))
        return
    if top5 == 0x14:  # ADR
        cx.emit(f"r{(hw >> 8) & 7} = {h(cx.pc_align() + (hw & 0xFF) * 4)};")
        return
    if top5 == 0x15:  # ADD Rd, SP, #imm
        cx.emit(f"r{(hw >> 8) & 7} = r13 + {h((hw & 0xFF) * 4)};")
        return
    if (hw >> 12) == 0xB:  # miscellaneous 16-bit
        if (hw >> 8) == 0xB0:  # ADD/SUB SP, SP, #imm7*4
            imm = (hw & 0x7F) * 4
            cx.emit(f"r13 = r13 {'-' if (hw >> 7) & 1 else '+'} {h(imm)};")
            return
        if ((hw >> 8) & 0xF5) == 0xB1:  # CBZ / CBNZ
            imm = (((hw >> 9) & 1) << 6) | (((hw >> 3) & 0x1F) << 1)
            rn, nz = hw & 7, (hw >> 11) & 1
            target = cx.addr + 4 + imm
            cx.succ.append(target)
            cx.emit(f"if ({'r%d != 0' % rn if nz else 'r%d == 0' % rn}) goto L_{target:08x};")
            return
        if (hw >> 8) == 0xB2:  # SXTH/SXTB/UXTH/UXTB
            rm, rd = (hw >> 3) & 7, hw & 7
            ex = [f"(uint32_t)(int32_t)(int16_t)r{rm}", f"(uint32_t)(int32_t)(int8_t)r{rm}", f"(r{rm} & 0xffffu)",
                  f"(r{rm} & 0xffu)"][(hw >> 6) & 3]
            cx.emit(f"r{rd} = {ex};")
            return
        if (hw >> 9) == 0x5A:  # PUSH
            regs = [i for i in range(8) if hw >> i & 1] + ([14] if hw >> 8 & 1 else [])
            ldm_stm(cx, 0, 13, regs, True, increment=False)
            return
        if (hw >> 9) == 0x5E:  # POP
            regs = [i for i in range(8) if hw >> i & 1] + ([15] if hw >> 8 & 1 else [])
            ldm_stm(cx, 1, 13, regs, True)
            return
        if (hw >> 8) == 0xBA:  # REV / REV16 / REVSH
            rm, rd, o = (hw >> 3) & 7, hw & 7, (hw >> 6) & 3
            if o == 2:
                raise Unsupported("t16 rev form")
            cx.emit(f"r{rd} = {['rev32', 'rev16', '', 'revsh'][o]}(r{rm});")
            return
        if (hw >> 8) == 0xBE:
            raise Unsupported("bkpt")
        if (hw >> 8) == 0xBF:  # IT / hints (IT handled by the driver)
            if hw & 0xF:
                cx.emit("/* it */")
            else:
                cx.emit("/* hint */")
            return
        raise Unsupported(f"t16 misc {hw:04x}")
    if (hw >> 12) == 0xC:  # STM / LDM
        l, rn = (hw >> 11) & 1, (hw >> 8) & 7
        regs = [i for i in range(8) if hw >> i & 1]
        ldm_stm(cx, l, rn, regs, True)
        return
    if (hw >> 12) == 0xD:  # conditional branch / SVC / UDF
        cond = (hw >> 8) & 0xF
        if cond == 0xF:
            raise Unsupported("svc")
        if cond == 0xE:
            raise Unsupported("udf")
        target = cx.addr + 4 + sext(hw & 0xFF, 8) * 2
        cx.branch_t(target & 0xFFFFFFFF)
        return
    if top5 == 0x1C:  # unconditional branch
        target = cx.addr + 4 + sext(hw & 0x7FF, 11) * 2
        cx.branch_t(target & 0xFFFFFFFF)
        cx.falls = False
        return
    raise Unsupported(f"t16 {hw:04x}")


# ---- 32-bit -------------------------------------------------------------------------------------

def t32(cx, hw1, hw2):
    op1, op2 = (hw1 >> 11) & 3, (hw1 >> 4) & 0x7F
    rn = hw1 & 0xF
    if op1 == 1:
        if (op2 & 0x64) == 0x00:  # load/store multiple
            op, wb, l = (hw1 >> 7) & 3, (hw1 >> 5) & 1, (hw1 >> 4) & 1
            regs = [i for i in range(16) if hw2 >> i & 1]
            if op not in (1, 2):
                raise Unsupported("t32 srs/rfe")
            ldm_stm(cx, l, rn, regs, bool(wb), increment=(op == 1))
            return
        if (op2 & 0x64) == 0x04:  # load/store dual, exclusive, table branch
            o1, o2, o3 = (hw1 >> 7) & 3, (hw1 >> 4) & 3, (hw2 >> 4) & 0xF
            rt, rt2 = (hw2 >> 12) & 0xF, (hw2 >> 8) & 0xF
            if o1 == 0 and o2 == 0:  # STREX Rd(rt2), Rt, [Rn, #imm]
                cx.emit(f"r{rt2} = strex32(r{rn} + {h((hw2 & 0xFF) * 4)}, r{rt});")
                return
            if o1 == 0 and o2 == 1:  # LDREX
                cx.emit(f"r{rt} = ldrex32(r{rn} + {h((hw2 & 0xFF) * 4)});")
                return
            if o1 == 1 and o2 == 0 and o3 == 7:  # STREXD Rd, Rt, Rt2, [Rn]
                rd = hw2 & 0xF
                cx.emit(f"r{rd} = strex64(r{rn}, ((uint64_t)r{rt2} << 32) | r{rt});")
                return
            if o1 == 1 and o2 == 1 and o3 == 7:  # LDREXD Rt, Rt2, [Rn]
                cx.emit(f"{{ uint64_t x_ = ldrex64(r{rn}); r{rt} = (uint32_t)x_; r{rt2} = (uint32_t)(x_ >> 32); }}")
                return
            if o1 == 1 and o2 == 1 and o3 in (0, 1):  # TBB / TBH [pc, Rm]
                rm = hw2 & 0xF
                if rn != 15:
                    raise Unsupported("t32 tbb/tbh with a non-pc table")
                # bound from a preceding 16-bit `cmp Rm, #imm8` (followed by a bhi to the default case)
                bound = None
                for back in range(2, 14, 2):
                    prev = int.from_bytes(cx.fn.img.read(cx.addr - back, 2), "little")
                    if (prev >> 8) == (0x28 | rm):
                        bound = prev & 0xFF
                        break
                if bound is None:
                    raise Unsupported("t32 tbb/tbh without a recognisable bound")
                half = o3 & 1
                table = cx.addr + 4
                targets = []
                for k in range(bound + 1):
                    e = int.from_bytes(cx.fn.img.read(table + (2 * k if half else k), 2 if half else 1), "little")
                    targets.append(cx.addr + 4 + 2 * e)
                cases = " ".join(f"case {k}: goto L_{t:08x};" for k, t in enumerate(targets))
                cx.succ.extend(targets)
                cx.emit(f"switch (r{rm}) {{ {cases} default: guest_trap(c, {h(cx.addr | 1)}, \"tbb index out of range\"); }}")
                cx.falls = False
                return
            if o1 == 1 and o2 in (0, 1) and o3 in (4, 5):  # STREXB/H, LDREXB/H
                sz = 1 if o3 == 4 else 2
                if o2:
                    cx.emit(f"r{rt} = {'ldrex8' if sz == 1 else 'ldrex16'}(r{rn});")
                else:
                    rd = hw2 & 0xF
                    cx.emit(f"r{rd} = {'strex8' if sz == 1 else 'strex16'}(r{rn}, r{rt});")
                return
            if (o1 & 2) or (o1 == 0 and o2 in (2, 3)) or (o1 == 1 and o2 in (2, 3)):  # LDRD / STRD
                p, u, w, l = (hw1 >> 8) & 1, (hw1 >> 7) & 1, (hw1 >> 5) & 1, (hw1 >> 4) & 1
                imm = (hw2 & 0xFF) * 4
                sign = "+" if u else "-"
                base = h(cx.pc_align()) if rn == 15 else f"r{rn}"
                cx.emit(f"uint32_t ea_ = {base} {sign} {h(imm)};")
                addr = "ea_" if p else f"r{rn}"
                if l:
                    cx.emit(f"uint32_t t_ = ld32({addr}); uint32_t t2_ = ld32({addr} + 4u);")
                else:
                    cx.emit(f"st32({addr}, r{rt}); st32({addr} + 4u, r{rt2});")
                if w:
                    if rn == 15:
                        raise Unsupported("t32 ldrd literal writeback")
                    cx.emit(f"r{rn} = ea_;")
                if l:
                    cx.emit(f"r{rt} = t_; r{rt2} = t2_;")
                return
            raise Unsupported("t32 load/store dual/exclusive form")
        if (op2 & 0x60) == 0x20:  # data processing (shifted register)
            op, s = (hw1 >> 5) & 0xF, (hw1 >> 4) & 1
            rd, rm = (hw2 >> 8) & 0xF, hw2 & 0xF
            typ, imm5 = (hw2 >> 4) & 3, (((hw2 >> 12) & 7) << 2) | ((hw2 >> 6) & 3)
            names = {0: "and", 1: "bic", 2: "orr", 3: "orn", 4: "eor", 8: "add", 10: "adc", 11: "sbc", 13: "sub",
                     14: "rsb"}
            if op not in names:
                raise Unsupported(f"t32 dp-shifted op {op}")
            name = names[op]
            if rd == 15 and s:
                name = {"and": "tst", "eor": "teq", "add": "cmn", "sub": "cmp"}.get(name, name)
            if op == 2 and rn == 15:
                name = "mov"
            if op == 3 and rn == 15:
                name = "mvn"
            logical = name in LOGIC
            if s and logical:
                b, cy = shift_imm_carry(cx, rm, typ, imm5)
            else:
                b, cy = shift_imm_pure(cx, rm, typ, imm5), None
            dp(cx, name, bool(s), rd, f"r{rn}" if rn != 15 else "0u", b, cy)
            return
        if (op2 & 0x40) == 0x40:  # coprocessor / VFP / NEON
            raise Unsupported("t32 coprocessor/simd")
    if op1 == 2:
        if not (hw2 >> 15):
            rd = (hw2 >> 8) & 0xF
            if not ((hw1 >> 9) & 1):  # data processing (modified immediate)
                op, s = (hw1 >> 5) & 0xF, (hw1 >> 4) & 1
                imm12 = (((hw1 >> 10) & 1) << 11) | (((hw2 >> 12) & 7) << 8) | (hw2 & 0xFF)
                v, cy = thumb_expand_imm(imm12)
                names = {0: "and", 1: "bic", 2: "orr", 3: "orn", 4: "eor", 8: "add", 10: "adc", 11: "sbc", 13: "sub",
                         14: "rsb"}
                if op not in names:
                    raise Unsupported(f"t32 dp-imm op {op}")
                name = names[op]
                if rd == 15 and s:
                    name = {"and": "tst", "eor": "teq", "add": "cmn", "sub": "cmp"}.get(name, name)
                if op == 2 and rn == 15:
                    name = "mov"
                if op == 3 and rn == 15:
                    name = "mvn"
                dp(cx, name, bool(s), rd, f"r{rn}" if rn != 15 else "0u", h(v), cy)
                return
            op = (hw1 >> 4) & 0x1F  # plain binary immediate
            imm12 = (((hw1 >> 10) & 1) << 11) | (((hw2 >> 12) & 7) << 8) | (hw2 & 0xFF)
            if op in (0, 0xA):  # ADDW / SUBW (ADR when rn == pc)
                base = h(cx.pc_align()) if rn == 15 else f"r{rn}"
                cx.emit(f"r{rd} = {base} {'-' if op == 0xA else '+'} {h(imm12)};")
                return
            if op in (4, 0xC):  # MOVW / MOVT
                imm16 = (rn << 12) | imm12
                if op == 4:
                    cx.emit(f"r{rd} = {h(imm16)};")
                else:
                    cx.emit(f"r{rd} = (r{rd} & 0xffffu) | {h(imm16 << 16)};")
                return
            if op in (0x14, 0x1C):  # SBFX / UBFX
                lsb = (((hw2 >> 12) & 7) << 2) | ((hw2 >> 6) & 3)
                width = (hw2 & 0x1F) + 1
                if op == 0x1C:
                    cx.emit(f"r{rd} = (r{rn} >> {lsb}) & {h((1 << width) - 1)};")
                else:
                    cx.emit(f"r{rd} = (uint32_t)((int32_t)(r{rn} << {32 - lsb - width}) >> {32 - width});")
                return
            if op == 0x16:  # BFI / BFC
                lsb = (((hw2 >> 12) & 7) << 2) | ((hw2 >> 6) & 3)
                msb = hw2 & 0x1F
                mask = ((1 << (msb - lsb + 1)) - 1) << lsb
                if rn == 15:
                    cx.emit(f"r{rd} &= {h(~mask)};")
                else:
                    cx.emit(f"r{rd} = (r{rd} & {h(~mask)}) | ((r{rn} << {lsb}) & {h(mask)});")
                return
            raise Unsupported(f"t32 plain imm op {op:#x}")
        # branches and miscellaneous control
        o1, op = (hw2 >> 12) & 7, (hw1 >> 4) & 0x7F
        S = (hw1 >> 10) & 1
        j1, j2 = (hw2 >> 13) & 1, (hw2 >> 11) & 1
        if (o1 & 5) == 0:
            if (op & 0x38) != 0x38:  # B<c>.W (T3)
                imm = (S << 20) | (j2 << 19) | (j1 << 18) | ((hw1 & 0x3F) << 12) | ((hw2 & 0x7FF) << 1)
                target = (cx.addr + 4 + sext(imm, 21)) & 0xFFFFFFFF
                cond = (hw1 >> 6) & 0xF
                cx.cond = cond
                cx.branch_t(target)
                return
            if op == 0x3A:  # hints: NOP, YIELD, ...
                cx.emit("/* hint */")
                return
            if op == 0x3B:  # misc control: CLREX (opc 2) / DSB, DMB, ISB (opc 4-6)
                cx.emit("clrex_rt();" if ((hw2 >> 4) & 0xF) == 2 else "barrier_rt();")
                return
            raise Unsupported(f"t32 misc control op {op:#x}")
        i1, i2 = 1 - (j1 ^ S), 1 - (j2 ^ S)
        imm = (S << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
        off = sext(imm, 25)
        if (o1 & 5) == 1:  # B.W (T4)
            cx.branch_t((cx.addr + 4 + off) & 0xFFFFFFFF)
            cx.falls = False
            return
        if (o1 & 5) == 5:  # BL
            cx.call((cx.addr + 4 + off) & 0xFFFFFFFF, thumb=True)
            return
        if (o1 & 5) == 4:  # BLX (to ARM)
            cx.call((cx.pc_align() + off) & 0xFFFFFFFC, thumb=False)
            return
        raise Unsupported("t32 branch form")
    if op1 == 3:
        if (op2 & 0x71) == 0x00 or (op2 & 0x67) in (0x01, 0x03, 0x05):  # single stores / loads
            sz = (hw1 >> 5) & 3
            l = (hw1 >> 4) & 1
            signed = (hw1 >> 8) & 1
            rt = (hw2 >> 12) & 0xF
            size = [1, 2, 4][sz] if sz < 3 else None
            if size is None:
                raise Unsupported("t32 load/store size")
            if l == 0 and signed:
                raise Unsupported("t32 store signed form")
            if rn == 15:  # literal
                u = (hw1 >> 7) & 1
                if not l:
                    raise Unsupported("t32 store literal")
                if rt == 15 and size == 4:
                    cx.indirect_jump(f"ld32({h(cx.pc_align())} {'+' if u else '-'} {h(hw2 & 0xFFF)})")
                    return
                ldst(cx, 1, size, signed, rt, 15, h(hw2 & 0xFFF), 1, u, 0)
                return
            if (hw1 >> 7) & 1:  # imm12
                if rt == 15 and l and size != 4:
                    cx.emit("/* pld/pli: no-op */")
                    return
                ldst(cx, l, size, signed, rt, rn, h(hw2 & 0xFFF))
                return
            if (hw2 >> 11) & 1:  # imm8 with P/U/W
                p, u, w = (hw2 >> 10) & 1, (hw2 >> 9) & 1, (hw2 >> 8) & 1
                if p and u and not w:
                    raise Unsupported("t32 ldrt/strt")
                if rt == 15 and l and size != 4:
                    cx.emit("/* pld: no-op */")
                    return
                ldst(cx, l, size, signed, rt, rn, h(hw2 & 0xFF), p, u, w)
                return
            if (hw2 >> 6) & 0x3F == 0:  # register offset, LSL #imm2
                rm, sh = hw2 & 0xF, (hw2 >> 4) & 3
                if rt == 15 and l and size != 4:
                    cx.emit("/* pld: no-op */")
                    return
                ldst(cx, l, size, signed, rt, rn, f"(r{rm} << {sh})")
                return
            raise Unsupported("t32 load/store form")
        if (op2 & 0x70) == 0x20:  # data processing (register)
            rd, rm = (hw2 >> 8) & 0xF, hw2 & 0xF
            o1b, o2b = (hw1 >> 4) & 0xF, (hw2 >> 4) & 0xF
            if (o1b & 0x8) == 0 and o2b == 0:  # LSL/LSR/ASR/ROR register
                typ, s = (o1b >> 1) & 3, o1b & 1
                if s:
                    cx.emit("uint32_t sc_;")
                    cx.emit(f"uint32_t sv_ = {SHIFT_C[typ]}(r{rn}, (r{rm} & 0xffu), cf, &sc_);")
                    dp(cx, "mov", True, rd, "0", "sv_", "sc_")
                else:
                    dp(cx, "mov", False, rd, "0", f"{['lsl_r', 'lsr_r', 'asr_r', 'ror_r'][typ]}(r{rn}, (r{rm} & 0xffu))", None)
                return
            if (o1b & 0x8) == 0 and (o2b & 0x8):  # extend (and add)
                rot = ((hw2 >> 4) & 3) * 8
                x = f"ror_r(r{rm}, {rot})" if rot else f"r{rm}"
                ex = {0: f"(uint32_t)(int32_t)(int16_t){x}", 1: f"({x} & 0xffffu)", 4: f"(uint32_t)(int32_t)(int8_t){x}",
                      5: f"({x} & 0xffu)"}.get(o1b)
                if ex is None:
                    raise Unsupported("t32 extend16")
                cx.emit(f"r{rd} = {ex};" if rn == 15 else f"r{rd} = r{rn} + {ex};")
                return
            if o1b == 0x9 and o2b in (8, 9, 0xA, 0xB):  # REV / REV16 / RBIT / REVSH
                cx.emit(f"r{rd} = {['rev32', 'rev16', 'rbit32', 'revsh'][o2b - 8]}(r{rm});")
                return
            if o1b == 0xB and o2b == 8:  # CLZ
                cx.emit(f"r{rd} = clz32(r{rm});")
                return
            raise Unsupported("t32 data processing (register) form")
        if (op2 & 0x78) == 0x30:  # multiply, multiply-accumulate
            rd, ra, rm = (hw2 >> 8) & 0xF, (hw2 >> 12) & 0xF, hw2 & 0xF
            o, o2b = (hw1 >> 4) & 7, (hw2 >> 4) & 3
            if o == 0 and o2b == 0:
                cx.emit(f"r{rd} = r{rn} * r{rm};" if ra == 15 else f"r{rd} = r{rn} * r{rm} + r{ra};")
                return
            if o == 0 and o2b == 1:
                cx.emit(f"r{rd} = r{ra} - r{rn} * r{rm};")
                return
            raise Unsupported("t32 multiply form")
        if (op2 & 0x78) == 0x38:  # long multiply, divide
            rdlo, rdhi, rm = (hw2 >> 12) & 0xF, (hw2 >> 8) & 0xF, hw2 & 0xF
            o, o2b = (hw1 >> 4) & 7, (hw2 >> 4) & 0xF
            if o2b == 0 and o in (0, 2, 4, 6):
                signed, acc = o in (0, 4), o in (4, 6)
                if signed:
                    cx.emit(f"int64_t p_ = (int64_t)(int32_t)r{rn} * (int32_t)r{rm};")
                else:
                    cx.emit(f"uint64_t p_ = (uint64_t)r{rn} * r{rm};")
                if acc:
                    cx.emit(f"p_ += (({'int64_t' if signed else 'uint64_t'})(((uint64_t)r{rdhi} << 32) | r{rdlo}));")
                cx.emit(f"r{rdlo} = (uint32_t)(uint64_t)p_; r{rdhi} = (uint32_t)((uint64_t)p_ >> 32);")
                return
            raise Unsupported("t32 long multiply / divide form")
        raise Unsupported("t32 coprocessor/simd (op1=3)")
    raise Unsupported(f"t32 {hw1:04x} {hw2:04x}")


def it_block(firstcond, mask):
    conds = [firstcond]
    tz = (mask & -mask).bit_length() - 1  # trailing zeros
    count = 4 - tz
    for k in range(1, count):
        bit = (mask >> (4 - k)) & 1
        conds.append((firstcond & 0xE) | bit)
    return conds


def lift_function_t32(prog, start):
    name = prog.names.get(start, "")
    end = prog.end_of(start)
    fn = Function(prog, start, end, name, thumb=True)
    fname = fn_name(start, "T")
    img = prog.img
    seen, order, out, targets = set(), [start], {}, set()
    it_cond = {}  # addr -> condition imposed by an IT block
    ncalls = 0
    while order:
        a = order.pop()
        if a in seen:
            continue
        seen.add(a)
        if not (fn.start <= a < fn.end):
            if prog.valid(a, "T"):
                prog.note_entry(a, "T")
                out[a] = _Synthetic([f"SYNC_OUT(); {fn_name(a, 'T')}(c); return; /* falls into next entry */"])
            else:
                fn.traps.append((a, "falls off the end of .text"))
                out[a] = _Synthetic([f'guest_trap(c, {h(a | 1)}, "falls off the end of .text");'])
            targets.add(a)
            continue
        hw1 = int.from_bytes(img.read(a, 2), "little")
        size = 4 if (hw1 >> 11) in (0x1D, 0x1E, 0x1F) else 2
        hw2 = int.from_bytes(img.read(a + 2, 2), "little") if size == 4 else 0
        cond = it_cond.get(a, 0xE)
        cx = TCtx(fn, a, size, hw1, hw2, cond, a in it_cond)
        try:
            if size == 2:
                t16(cx, hw1)
                if (hw1 >> 8) == 0xBF and hw1 & 0xF:  # IT: record the conditions of the next instructions
                    conds = it_block((hw1 >> 4) & 0xF, hw1 & 0xF)
                    p = a + 2
                    for cnd in conds:
                        it_cond[p] = cnd
                        h1 = int.from_bytes(img.read(p, 2), "little")
                        p += 4 if (h1 >> 11) in (0x1D, 0x1E, 0x1F) else 2
                if (hw1 >> 12) == 0xD and ((hw1 >> 8) & 0xF) < 0xE:
                    cx.cond = (hw1 >> 8) & 0xF  # B<c> T1
            else:
                t32(cx, hw1, hw2)
        except Unsupported as e:
            fn.traps.append((a, e.form))
            cx.lines, cx.succ, cx.falls = [f'guest_trap(c, {h(a | 1)}, "{e.form}");'], [], False
        if cx.cond != 0xE:
            cx.falls = True
        ncalls += len(cx.calls)
        out[a] = cx
        targets.update(cx.succ)
        order.extend(cx.succ)
        if cx.falls:
            order.append(a + size)
    lines = [f"/* {name} (Thumb) */", f"void {fname}(CPUState* c) {{"]
    lines.append("    uint32_t " + ", ".join(f"r{i} = c->r[{i}]" for i in range(15)) + ";")
    lines.append("    uint32_t n = c->n, z = c->z, cf = c->c, v = c->v, q = c->q, ge = c->ge;")
    for a in sorted(out):
        cx = out[a]
        if a in targets:
            lines.append(f"L_{a:08x}:;")
        if getattr(cx, "w", None) is None and isinstance(cx, _Synthetic):
            lines.append("    { " + " ".join(cx.lines) + " }")
            continue
        raw = img.read(a, cx.size)
        dis = next(_cs.disasm(raw, a), None)
        text = f"{dis.mnemonic} {dis.op_str}" if dis else "?"
        lines.append(f"    /* {a:08x}: {raw.hex()}  {text.replace('*/', '* /')} */")
        cc = COND[cx.cond] if cx.cond != 0xE else None
        body = " ".join(cx.lines)
        lines.append(f"    if ({cc}) {{ {body} }}" if cc else f"    {{ {body} }}")
    lines.append("L_exit:")
    lines.append("    SYNC_OUT();")
    lines.append("}")
    real = [c for c in out.values() if not isinstance(c, _Synthetic)]
    info = {"insns": len(real), "traps": fn.traps, "calls": ncalls, "end": end,
            "uses_vfp": False, "loops": any(t <= a for a, c in out.items() for t in c.succ), "mem": True}
    return "\n".join(lines) + "\n", info
