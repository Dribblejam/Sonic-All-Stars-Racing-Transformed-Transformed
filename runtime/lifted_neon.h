/* Advanced SIMD (NEON) helpers for lifted code. Included by lifted_rt.h.
 *
 * Registers are accessed through CPUState: D[i] = c->d[i], Q[i] = D[2i]:D[2i+1], 32-bit lane k of
 * D[i] = c->s[2i + k]. Every helper reads all operands before writing, so overlapping registers
 * behave like the hardware.
 *
 * NEON floating point always uses the ARM "standard FPSCR value": flush-to-zero on inputs and
 * outputs (decided on the unrounded result), default NaN, round to nearest; it ignores FPSCR.
 */
#ifndef LIFTED_NEON_H
#define LIFTED_NEON_H

/* ---- standard-FPSCR single precision ---- */
RT uint32_t nf_in(uint32_t a) { return ((a & 0x7f800000u) == 0) ? (a & 0x80000000u) : a; }
RT uint32_t nf_round(double r) {
    if (r != r) return F32_DEFAULT_NAN;
    if (r != 0.0 && fabs(r) < 0x1p-126) return signbit(r) ? 0x80000000u : 0; /* FZ on the unrounded value */
    uint32_t b = bits_f32((float)r);
    if ((b & 0x7f800000u) == 0) b &= 0x80000000u; /* rounded into the denormal range: still flushed */
    return b;
}
RT uint32_t nf_add(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    if (nan32(a) || nan32(b)) return F32_DEFAULT_NAN;
    return nf_round((double)f32_of(a) + (double)f32_of(b));
}
RT uint32_t nf_sub(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    if (nan32(a) || nan32(b)) return F32_DEFAULT_NAN;
    return nf_round((double)f32_of(a) - (double)f32_of(b));
}
RT uint32_t nf_mul(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    if (nan32(a) || nan32(b)) return F32_DEFAULT_NAN;
    return nf_round((double)f32_of(a) * (double)f32_of(b)); /* exact in double */
}
RT uint32_t nf_mla(uint32_t d, uint32_t n, uint32_t m) { return nf_add(d, nf_mul(n, m)); }
RT uint32_t nf_mls(uint32_t d, uint32_t n, uint32_t m) { return nf_sub(d, nf_mul(n, m)); }
RT uint32_t nf_abd(uint32_t a, uint32_t b) { return nf_sub(a, b) & 0x7fffffffu; }
RT uint32_t nf_max(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    if (nan32(a) || nan32(b)) return F32_DEFAULT_NAN;
    float x = f32_of(a), y = f32_of(b);
    if (x == y) return (x == 0.0f) ? (a & b) : a; /* +0 wins */
    return x > y ? a : b;
}
RT uint32_t nf_min(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    if (nan32(a) || nan32(b)) return F32_DEFAULT_NAN;
    float x = f32_of(a), y = f32_of(b);
    if (x == y) return (x == 0.0f) ? (a | b) : a; /* -0 wins */
    return x < y ? a : b;
}
RT uint32_t nf_ceq(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    return (!nan32(a) && !nan32(b) && f32_of(a) == f32_of(b)) ? 0xffffffffu : 0;
}
RT uint32_t nf_cge(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    return (!nan32(a) && !nan32(b) && f32_of(a) >= f32_of(b)) ? 0xffffffffu : 0;
}
RT uint32_t nf_cgt(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    return (!nan32(a) && !nan32(b) && f32_of(a) > f32_of(b)) ? 0xffffffffu : 0;
}
RT uint32_t nf_acge(uint32_t a, uint32_t b) { return nf_cge(a & 0x7fffffffu, b & 0x7fffffffu); }
RT uint32_t nf_acgt(uint32_t a, uint32_t b) { return nf_cgt(a & 0x7fffffffu, b & 0x7fffffffu); }

/* VRECPS / VRSQRTS (AArch32: separate multiply and subtract, each rounded) */
RT int nf_inf_times_zero(uint32_t a, uint32_t b) {
    a = nf_in(a); b = nf_in(b);
    int ia = (a & 0x7fffffffu) == 0x7f800000u, ib = (b & 0x7fffffffu) == 0x7f800000u;
    int za = (a & 0x7fffffffu) == 0, zb = (b & 0x7fffffffu) == 0;
    return (ia && zb) || (za && ib);
}
RT uint32_t nf_recps(uint32_t a, uint32_t b) {
    if (nan32(nf_in(a)) || nan32(nf_in(b))) return F32_DEFAULT_NAN;
    if (nf_inf_times_zero(a, b)) return 0x40000000u; /* 2.0 */
    return nf_sub(0x40000000u, nf_mul(a, b));
}
RT uint32_t nf_rsqrts(uint32_t a, uint32_t b) {
    if (nan32(nf_in(a)) || nan32(nf_in(b))) return F32_DEFAULT_NAN;
    if (nf_inf_times_zero(a, b)) return 0x3fc00000u; /* 1.5 */
    uint32_t t = nf_sub(0x40400000u, nf_mul(a, b)); /* 3 - a*b */
    if (nan32(t)) return t;
    return nf_round((double)f32_of(t) / 2.0);
}

/* VRECPE / VRSQRTE (ARMv7 pseudocode: recip_estimate / recip_sqrt_estimate) */
RT double recip_estimate(double a) {
    int q = (int)(a * 512.0);
    double r = 1.0 / (((double)q + 0.5) / 512.0);
    int s = (int)(256.0 * r + 0.5);
    return (double)s / 256.0;
}
RT double recip_sqrt_estimate(double a) {
    double r;
    if (a < 0.5) {
        int q0 = (int)(a * 512.0);
        r = 1.0 / sqrt(((double)q0 + 0.5) / 512.0);
    } else {
        int q1 = (int)(a * 256.0);
        r = 1.0 / sqrt(((double)q1 + 0.5) / 256.0);
    }
    int s = (int)(256.0 * r + 0.5);
    return (double)s / 256.0;
}
RT uint32_t nf_recpe(uint32_t a) {
    a = nf_in(a);
    uint32_t sign = a & 0x80000000u, exp = (a >> 23) & 0xff;
    if (nan32(a)) return F32_DEFAULT_NAN;
    if ((a & 0x7fffffffu) == 0x7f800000u) return sign;
    if ((a & 0x7fffffffu) == 0) return sign | 0x7f800000u;
    if (exp >= 253) return sign; /* |a| >= 2^126: result underflows, flushed */
    double scaled = f64_of(0x3fe0000000000000ull | ((uint64_t)(a & 0x7fffff) << 29));
    uint64_t est = bits_f64(recip_estimate(scaled));
    uint32_t rexp = 253 - exp;
    return sign | ((rexp & 0xff) << 23) | (uint32_t)((est >> 29) & 0x7fffff);
}
RT uint32_t nf_rsqrte(uint32_t a) {
    a = nf_in(a);
    uint32_t exp = (a >> 23) & 0xff;
    if (nan32(a)) return F32_DEFAULT_NAN;
    if ((a & 0x7fffffffu) == 0) return (a & 0x80000000u) | 0x7f800000u;
    if (a & 0x80000000u) return F32_DEFAULT_NAN;
    if (a == 0x7f800000u) return 0;
    uint64_t hi = (exp & 1) ? 0x3fd0000000000000ull : 0x3fe0000000000000ull;
    double scaled = f64_of(hi | ((uint64_t)(a & 0x7fffff) << 29));
    uint64_t est = bits_f64(recip_sqrt_estimate(scaled));
    uint32_t rexp = (380 - exp) / 2;
    return ((rexp & 0xff) << 23) | (uint32_t)((est >> 29) & 0x7fffff);
}

/* VCVT (NEON): float->int round toward zero, saturate; int->float round to nearest */
RT uint32_t nf_to_s32(uint32_t a) { return sat_s32((double)f32_of(nf_in(a))); }
RT uint32_t nf_to_u32(uint32_t a) { return sat_u32((double)f32_of(nf_in(a))); }
RT uint32_t nf_from_s32(uint32_t a) { return nf_round((double)(int32_t)a); }
RT uint32_t nf_from_u32(uint32_t a) { return nf_round((double)a); }

/* compare with zero (VCGT/VCGE/VCEQ/VCLE/VCLT #0) */
RT uint32_t nf_cgt0(uint32_t a) { return nf_cgt(a, 0); }
RT uint32_t nf_cge0(uint32_t a) { return nf_cge(a, 0); }
RT uint32_t nf_ceq0(uint32_t a) { return nf_ceq(a, 0); }
RT uint32_t nf_cle0(uint32_t a) { return nf_cge(0, a); }
RT uint32_t nf_clt0(uint32_t a) { return nf_cgt(0, a); }

/* ---- lane-wise drivers over 32-bit lanes: nreg = 1 (D) or 2 (Q) ---- */
typedef uint32_t (*nf_bin_t)(uint32_t, uint32_t);
typedef uint32_t (*nf_un_t)(uint32_t);

/* Fast path on an AArch64 host (owner, 2026-11-11, profile: SlMatrix4::SetMul 7% of the game's CPU, each NEON float op done
 * lane by lane through nf_*): the host's own vector add / sub / mul (IEEE, round to nearest, no flush) give the standard-FPSCR
 * result bit for bit unless an input is a denormal or a NaN, or a result is a denormal, a NaN or exactly +-2^-126 (a value
 * just below the normal range rounded up to it, which FZ flushes on the unrounded value). Those cases - checked for all
 * lanes at once - take the exact per-lane path. Unused lanes of a D operation are zero (no effect on the check). */
#if defined(__aarch64__)  /* (arm_neon.h: lifted_rt.h, outside its extern "C") */
RT uint32x4_t nfv_bad_in(uint32x4_t x) {  /* lanes that are denormal or NaN */
    const uint32x4_t e = vandq_u32(x, vdupq_n_u32(0x7f800000u)), mt = vandq_u32(x, vdupq_n_u32(0x007fffffu));
    const uint32x4_t has_m = vtstq_u32(mt, mt);
    const uint32x4_t den = vandq_u32(vceqq_u32(e, vdupq_n_u32(0)), has_m);
    const uint32x4_t nan = vandq_u32(vceqq_u32(e, vdupq_n_u32(0x7f800000u)), has_m);
    return vorrq_u32(den, nan);
}
RT uint32x4_t nfv_bad_out(uint32x4_t r) {  /* lanes that are denormal, NaN or +-2^-126 */
    const uint32x4_t mag = vandq_u32(r, vdupq_n_u32(0x7fffffffu));
    return vorrq_u32(nfv_bad_in(r), vceqq_u32(mag, vdupq_n_u32(0x00800000u)));
}
RT int nfv_any(uint32x4_t m) { return vmaxvq_u32(m) != 0; }
RT uint32x4_t nfv_load(const uint32_t* p, int nreg) {
    uint32_t t[4] = {0, 0, 0, 0};
    memcpy(t, p, 8 * nreg);
    return vld1q_u32(t);
}
RT void nfv_store(uint32_t* p, uint32x4_t v, int nreg) {
    uint32_t t[4];
    vst1q_u32(t, v);
    memcpy(p, t, 8 * nreg);
}
/* r = a op b for op add / sub / mul (0 / 1 / 2); 0 when a lane needs the exact path */
RT int nfv_op(uint32x4_t a, uint32x4_t b, int op, uint32x4_t* r) {
    if (nfv_any(vorrq_u32(nfv_bad_in(a), nfv_bad_in(b)))) return 0;
    const float32x4_t fa = vreinterpretq_f32_u32(a), fb = vreinterpretq_f32_u32(b);
    const float32x4_t f = op == 0 ? vaddq_f32(fa, fb) : op == 1 ? vsubq_f32(fa, fb) : vmulq_f32(fa, fb);
    *r = vreinterpretq_u32_f32(f);
    return !nfv_any(nfv_bad_out(*r));
}
/* x = x +- a * b (VMLA / VMLS: product rounded and flushed, then the sum) */
RT int nfv_mac(uint32x4_t x, uint32x4_t a, uint32x4_t b, int sub, uint32x4_t* r) {
    uint32x4_t p;
    if (nfv_any(nfv_bad_in(x)) || !nfv_op(a, b, 2, &p)) return 0;
    return nfv_op(x, p, sub ? 1 : 0, r);
}
#define NFV_OPCODE(op) ((op) == nf_add ? 0 : (op) == nf_sub ? 1 : (op) == nf_mul ? 2 : -1)
#endif
RT void n_bin32(NeonRegs* c, int d, int n, int m, int nreg, nf_bin_t op) {
#if defined(__aarch64__)
    if (NFV_OPCODE(op) >= 0) {
        uint32x4_t r;
        if (nfv_op(nfv_load(&c->s[2 * n], nreg), nfv_load(&c->s[2 * m], nreg), NFV_OPCODE(op), &r)) {
            nfv_store(&c->s[2 * d], r, nreg);
            return;
        }
    }
#endif
    uint32_t a[4], b[4];
    memcpy(a, &c->s[2 * n], 8 * nreg);
    memcpy(b, &c->s[2 * m], 8 * nreg);
    for (int i = 0; i < 2 * nreg; ++i) a[i] = op(a[i], b[i]);
    memcpy(&c->s[2 * d], a, 8 * nreg);
}
RT void n_bin32_scalar(NeonRegs* c, int d, int n, uint32_t sc, int nreg, nf_bin_t op) {
#if defined(__aarch64__)
    if (NFV_OPCODE(op) >= 0) {
        uint32x4_t r;
        if (nfv_op(nfv_load(&c->s[2 * n], nreg), vdupq_n_u32(sc), NFV_OPCODE(op), &r)) {
            nfv_store(&c->s[2 * d], r, nreg);
            return;
        }
    }
#endif
    uint32_t a[4];
    memcpy(a, &c->s[2 * n], 8 * nreg);
    for (int i = 0; i < 2 * nreg; ++i) a[i] = op(a[i], sc);
    memcpy(&c->s[2 * d], a, 8 * nreg);
}
RT void n_un32(NeonRegs* c, int d, int m, int nreg, nf_un_t op) {
    uint32_t a[4];
    memcpy(a, &c->s[2 * m], 8 * nreg);
    for (int i = 0; i < 2 * nreg; ++i) a[i] = op(a[i]);
    memcpy(&c->s[2 * d], a, 8 * nreg);
}
/* multiply-accumulate: Vd = op(Vd, Vn, Vm|scalar) */
RT void n_mac32(NeonRegs* c, int d, int n, int m, int nreg, int sub) {
#if defined(__aarch64__)
    {
        uint32x4_t r;
        if (nfv_mac(nfv_load(&c->s[2 * d], nreg), nfv_load(&c->s[2 * n], nreg), nfv_load(&c->s[2 * m], nreg), sub, &r)) {
            nfv_store(&c->s[2 * d], r, nreg);
            return;
        }
    }
#endif
    uint32_t x[4], a[4], b[4];
    memcpy(x, &c->s[2 * d], 8 * nreg);
    memcpy(a, &c->s[2 * n], 8 * nreg);
    memcpy(b, &c->s[2 * m], 8 * nreg);
    for (int i = 0; i < 2 * nreg; ++i) x[i] = sub ? nf_mls(x[i], a[i], b[i]) : nf_mla(x[i], a[i], b[i]);
    memcpy(&c->s[2 * d], x, 8 * nreg);
}
RT void n_mac32_scalar(NeonRegs* c, int d, int n, uint32_t sc, int nreg, int sub) {
#if defined(__aarch64__)
    {
        uint32x4_t r;
        if (nfv_mac(nfv_load(&c->s[2 * d], nreg), nfv_load(&c->s[2 * n], nreg), vdupq_n_u32(sc), sub, &r)) {
            nfv_store(&c->s[2 * d], r, nreg);
            return;
        }
    }
#endif
    uint32_t x[4], a[4];
    memcpy(x, &c->s[2 * d], 8 * nreg);
    memcpy(a, &c->s[2 * n], 8 * nreg);
    for (int i = 0; i < 2 * nreg; ++i) x[i] = sub ? nf_mls(x[i], a[i], sc) : nf_mla(x[i], a[i], sc);
    memcpy(&c->s[2 * d], x, 8 * nreg);
}
RT void n_padd32(NeonRegs* c, int d, int n, int m) { /* VPADD.F32 Dd, Dn, Dm */
    uint32_t a0 = c->s[2 * n], a1 = c->s[2 * n + 1], b0 = c->s[2 * m], b1 = c->s[2 * m + 1];
    c->s[2 * d] = nf_add(a0, a1);
    c->s[2 * d + 1] = nf_add(b0, b1);
}

/* VCVT (NEON) between f32 and 32-bit fixed point with fbits fraction bits */
RT void n_cvt_fixed(NeonRegs* c, int d, int m, int nreg, int fbits, int is_unsigned, int to_float) {
    uint32_t a[4];
    memcpy(a, &c->s[2 * m], 8 * nreg);
    for (int i = 0; i < 2 * nreg; ++i) {
        if (to_float)
            a[i] = nf_round((is_unsigned ? (double)a[i] : (double)(int32_t)a[i]) / ldexp(1.0, fbits));
        else
            a[i] = (uint32_t)cvt_fixed((double)f32_of(nf_in(a[i])), fbits, 32, is_unsigned);
    }
    memcpy(&c->s[2 * d], a, 8 * nreg);
}

/* ---- integer element helpers (esize in bits: 8, 16, 32, 64) ---- */
RT uint64_t n_lane(const uint64_t* v, int esize, int i) {
    if (esize == 64) return v[i];
    int per = 64 / esize;
    uint64_t w = v[i / per] >> ((i % per) * esize);
    return esize == 64 ? w : (w & ((1ull << esize) - 1));
}
RT void n_set_lane(uint64_t* v, int esize, int i, uint64_t x) {
    if (esize == 64) { v[i] = x; return; }
    int per = 64 / esize, sh = (i % per) * esize;
    uint64_t mask = ((1ull << esize) - 1) << sh;
    v[i / per] = (v[i / per] & ~mask) | ((x << sh) & mask);
}
RT int64_t n_sext(uint64_t x, int esize) { return esize == 64 ? (int64_t)x : (int64_t)(x << (64 - esize)) >> (64 - esize); }

/* VSHL (register): shift each element of Vm by the signed low byte of the matching Vn element */
RT void n_shl_reg(NeonRegs* c, int d, int m, int n, int nreg, int esize, int is_unsigned) {
    uint64_t a[2], s[2], r[2] = {0, 0};
    memcpy(a, &c->d[m], 8 * nreg);
    memcpy(s, &c->d[n], 8 * nreg);
    int lanes = nreg * 64 / esize;
    for (int i = 0; i < lanes; ++i) {
        int sh = (int8_t)(n_lane(s, esize, i) & 0xff);
        uint64_t x = n_lane(a, esize, i), y;
        if (sh >= 0) y = sh >= esize ? 0 : (x << sh);
        else if (is_unsigned) y = -sh >= esize ? 0 : (x >> -sh);
        else y = (uint64_t)(n_sext(x, esize) >> (-sh >= esize ? esize - 1 : -sh));
        n_set_lane(r, esize, i, y);
    }
    memcpy(&c->d[d], r, 8 * nreg);
}
/* VSHR / VSHL (immediate) */
RT void n_shift_imm(NeonRegs* c, int d, int m, int nreg, int esize, int shift, int right, int is_unsigned) {
    uint64_t a[2], r[2] = {0, 0};
    memcpy(a, &c->d[m], 8 * nreg);
    int lanes = nreg * 64 / esize;
    for (int i = 0; i < lanes; ++i) {
        uint64_t x = n_lane(a, esize, i), y;
        if (!right) y = shift >= esize ? 0 : x << shift;
        else if (is_unsigned) y = shift >= esize ? 0 : x >> shift;
        else y = (uint64_t)(n_sext(x, esize) >> (shift >= esize ? esize - 1 : shift));
        n_set_lane(r, esize, i, y);
    }
    memcpy(&c->d[d], r, 8 * nreg);
}
/* VMOVL: widen the elements of Dm into Qd */
RT void n_movl(NeonRegs* c, int d, int m, int esize, int is_unsigned) {
    uint64_t a = c->d[m], r[2] = {0, 0};
    int lanes = 64 / esize;
    for (int i = 0; i < lanes; ++i) {
        uint64_t x = n_lane(&a, esize, i);
        n_set_lane(r, esize * 2, i, is_unsigned ? x : (uint64_t)n_sext(x, esize));
    }
    c->d[d] = r[0];
    c->d[d + 1] = r[1];
}
/* VMOVN / VQMOVN / VQMOVUN: narrow Qm into Dd (esize = destination element size). mode: 0 plain,
 * 1 signed->signed sat, 2 unsigned->unsigned sat, 3 signed->unsigned sat. Saturation sets FPSCR.QC. */
RT void n_movn(NeonRegs* c, int d, int m, int esize, int mode) {
    uint64_t a[2] = {c->d[m], c->d[m + 1]}, r = 0;
    int lanes = 64 / esize;
    for (int i = 0; i < lanes; ++i) {
        uint64_t x = n_lane(a, esize * 2, i), y = x;
        if (mode == 1) {
            int64_t sx = n_sext(x, esize * 2), hi = (1ll << (esize - 1)) - 1, lo = -(1ll << (esize - 1));
            if (sx > hi) { y = (uint64_t)hi; c->fpscr |= 1u << 27; }
            else if (sx < lo) { y = (uint64_t)lo; c->fpscr |= 1u << 27; }
        } else if (mode == 2) {
            uint64_t hi = (1ull << esize) - 1;
            if (x > hi) { y = hi; c->fpscr |= 1u << 27; }
        } else if (mode == 3) {
            int64_t sx = n_sext(x, esize * 2), hi = (int64_t)((1ull << esize) - 1);
            if (sx > hi) { y = (uint64_t)hi; c->fpscr |= 1u << 27; }
            else if (sx < 0) { y = 0; c->fpscr |= 1u << 27; }
        }
        n_set_lane(&r, esize, i, y);
    }
    c->d[d] = r;
}
/* VREV16/32/64: reverse esize-bit elements within each `group`-bit container */
RT void n_rev(NeonRegs* c, int d, int m, int nreg, int esize, int group) {
    uint64_t a[2], r[2] = {0, 0};
    memcpy(a, &c->d[m], 8 * nreg);
    int lanes = nreg * 64 / esize, per = group / esize;
    for (int i = 0; i < lanes; ++i) {
        int base = i - i % per, j = base + (per - 1 - i % per);
        n_set_lane(r, esize, j, n_lane(a, esize, i));
    }
    memcpy(&c->d[d], r, 8 * nreg);
}
/* VEXT: bytes imm.. of the concatenation Vm:Vn (Vn is the low part) */
RT void n_ext(NeonRegs* c, int d, int n, int m, int nreg, int imm) {
    uint8_t buf[32], out[16];
    memcpy(buf, &c->d[n], 8 * nreg);
    memcpy(buf + 8 * nreg, &c->d[m], 8 * nreg);
    memcpy(out, buf + imm, 8 * nreg);
    memcpy(&c->d[d], out, 8 * nreg);
}
RT void n_dup(NeonRegs* c, int d, int nreg, int esize, uint64_t x) {
    uint64_t v = 0;
    for (int i = 0; i < 64 / esize; ++i) n_set_lane(&v, esize, i, x);
    for (int r = 0; r < nreg; ++r) c->d[d + r] = v;
}
/* integer VADD/VSUB, VCEQ/VTST, VMUL (low half), VMLA/VMLS */
RT void n_intop(NeonRegs* c, int d, int n, int m, int nreg, int esize, int op) {
    uint64_t a[2], b[2], x[2], r[2] = {0, 0};
    memcpy(a, &c->d[n], 8 * nreg);
    memcpy(b, &c->d[m], 8 * nreg);
    memcpy(x, &c->d[d], 8 * nreg);
    uint64_t mask = esize == 64 ? ~0ull : ((1ull << esize) - 1);
    int lanes = nreg * 64 / esize;
    for (int i = 0; i < lanes; ++i) {
        uint64_t p = n_lane(a, esize, i), q = n_lane(b, esize, i), y;
        switch (op) {
        case 0: y = p + q; break;
        case 1: y = p - q; break;
        case 2: y = (p & q) ? mask : 0; break;
        case 3: y = (p == q) ? mask : 0; break;
        case 4: y = p * q; break;
        case 5: y = n_lane(x, esize, i) + p * q; break;
        default: y = n_lane(x, esize, i) - p * q; break;
        }
        n_set_lane(r, esize, i, y & mask);
    }
    memcpy(&c->d[d], r, 8 * nreg);
}

/* AdvSIMDExpandImm */
RT uint64_t n_expand_imm(int op, int cmode, uint32_t imm8) {
    uint64_t i = imm8;
    switch (cmode >> 1) {
    case 0: return (i << 32) | i;
    case 1: return (i << 40) | (i << 8);
    case 2: return (i << 48) | (i << 16);
    case 3: return (i << 56) | (i << 24);
    case 4: return (i << 48) | (i << 32) | (i << 16) | i;
    case 5: return (i << 56) | (i << 40) | (i << 24) | (i << 8);
    case 6:
        if (!(cmode & 1)) { uint64_t w = (i << 8) | 0xff; return (w << 32) | w; }
        { uint64_t w = (i << 16) | 0xffff; return (w << 32) | w; }
    default:
        if (!(cmode & 1) && !op) { uint64_t r = 0; for (int k = 0; k < 8; ++k) r |= i << (8 * k); return r; }
        if (!(cmode & 1) && op) {
            uint64_t r = 0;
            for (int k = 0; k < 8; ++k) if ((imm8 >> k) & 1) r |= 0xffull << (8 * k);
            return r;
        }
        { uint64_t f = vfp_imm32(imm8); return (f << 32) | f; } /* cmode 1111, op 0 */
    }
}

/* VLDn / VSTn (multiple structures): `regs` registers starting at d with stride `inc`,
 * interleave factor `n` (1-4), element size esize. */
RT void n_ldst_multi(NeonRegs* c, uint32_t addr, int d, int regs, int inc, int n, int esize, int load) {
    int eb = esize / 8, per = 8 / eb;
    if (n == 1) {
        for (int r = 0; r < regs; ++r) {
            if (load) c->d[d + r] = ld64(addr + 8 * r);
            else st64(addr + 8 * r, c->d[d + r]);
        }
        return;
    }
    /* regs counts registers per structure member; n members of `regs/n`... callers pass regs = n */
    for (int e = 0; e < per; ++e) {
        for (int k = 0; k < n; ++k) {
            uint32_t a = addr + (uint32_t)((e * n + k) * eb);
            int reg = d + k * inc;
            if (load) {
                uint64_t v = eb == 1 ? ld8(a) : eb == 2 ? ld16(a) : eb == 4 ? ld32(a) : ld64(a);
                n_set_lane(&c->d[reg], esize, e, v);
            } else {
                uint64_t v = n_lane(&c->d[reg], esize, e);
                if (eb == 1) st8(a, (uint32_t)v); else if (eb == 2) st16(a, (uint32_t)v);
                else if (eb == 4) st32(a, (uint32_t)v); else st64(a, v);
            }
        }
    }
}

#endif /* LIFTED_NEON_H */
