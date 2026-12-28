/* NEON fast paths (runtime/lifted_neon.h nfv_*) against the exact per-lane routines (nf_*): 4M random operations,
 * edge-weighted (denormals, NaN / inf, zeros, values near 2^-126, near-1 x 2^-126). Build (arm64):
 *   clang -std=c11 -O2 -ffp-contract=off -fno-strict-aliasing -Iruntime platform/desktop/tests/nfv_test.c -lm
 * 2026-11-11: 0 mismatches; a mutant without the +-2^-126 output check: 58. */
#include "lifted_rt.h"
#include <stdio.h>
#include <stdlib.h>
static uint64_t st = 88172645463325252ull;
static uint32_t rnd(void) { st ^= st << 13; st ^= st >> 7; st ^= st << 17; return (uint32_t)st; }
static uint32_t val(void) {
    uint32_t r = rnd(), s = (rnd() & 1) << 31;
    switch (r % 12) {
    case 0: return s | (rnd() & 0x007fffffu);                 /* denormal or zero */
    case 1: return s | 0x7f800000u | (rnd() % 3 ? (rnd() & 0x7fffffu) : 0); /* NaN / inf */
    case 2: return s;                                          /* zero */
    case 3: return s | ((1u + rnd() % 3) << 23) | (rnd() & 0x7fffffu);  /* just above 2^-126 */
    case 4: return s | ((60u + rnd() % 8) << 23) | (rnd() & 0x7fffffu); /* ~2^-63: products near 2^-126 */
    case 5: return s | (0x00800000u - 1 - (rnd() % 4));        /* largest denormals */
    case 6: return s | 0x00800000u;                            /* exactly 2^-126 */
    case 7: return s | (0x3f7fff00u + rnd() % 0x200);          /* near 1: x 2^-126 lands at the edge */
    default: return s | ((1u + rnd() % 253) << 23) | (rnd() & 0x7fffffu); /* normal */
    }
}
int main(void) {
    long bad = 0, n = 0, fast = 0;
    for (int it = 0; it < 4000000; ++it) {
        VRegs v, w;
        for (int i = 0; i < 64; ++i) v.s[i] = val();
        v.fpscr = 0;
        int nreg = 1 + (rnd() & 1), kind = rnd() % 6, sub = rnd() & 1;
        uint32_t sc = val();
        w = v;
        /* fast (as compiled for aarch64) */
        switch (kind) {
        case 0: n_bin32(&v, 0, 4, 8, nreg, nf_add); break;
        case 1: n_bin32(&v, 0, 4, 8, nreg, nf_sub); break;
        case 2: n_bin32(&v, 0, 4, 8, nreg, nf_mul); break;
        case 3: n_bin32_scalar(&v, 0, 4, sc, nreg, nf_mul); break;
        case 4: n_mac32(&v, 0, 4, 8, nreg, sub); break;
        case 5: n_mac32_scalar(&v, 0, 4, sc, nreg, sub); break;
        }
        /* reference: the per-lane routines */
        for (int i = 0; i < 2 * nreg; ++i) {
            uint32_t x = w.s[i], a = w.s[8 + i], b = w.s[16 + i], r;
            switch (kind) {
            case 0: r = nf_add(a, b); break;
            case 1: r = nf_sub(a, b); break;
            case 2: r = nf_mul(a, b); break;
            case 3: r = nf_mul(a, sc); break;
            case 4: r = sub ? nf_mls(x, a, b) : nf_mla(x, a, b); break;
            default: r = sub ? nf_mls(x, a, sc) : nf_mla(x, a, sc); break;
            }
            w.s[i] = r;
        }
        ++n;
        if (memcmp(&v, &w, sizeof v) != 0) {
            if (bad++ < 5) printf("MISMATCH kind %d nreg %d lane0 fast %08x ref %08x\n", kind, nreg, v.s[0], w.s[0]);
        }
    }
    printf("%ld cases, %ld mismatches\n", n, bad);
    return bad != 0;
}
