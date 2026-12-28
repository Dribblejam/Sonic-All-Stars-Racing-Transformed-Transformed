#include <cstdint>
#include <string>
// Hand-written versions of the game's hottest SIMD maths helpers (owner, 2026-11-11; the in-app profile: SlMatrix4::SetMul
// 3.8% of the game threads' time after the NEON fast path, SlVector4::Normalize3 2.6%, the water thread's vector lerp
// 0x40875c). Each does the whole function on the host's vector unit and leaves exactly the original's state: the same
// memory writes and the same final r / d registers (the equivalence harness compares all of them). Where a value takes
// an ARM standard-FPSCR edge case (denormal or NaN input, denormal / NaN / +-2^-126 result: lifted_neon.h nfv_*), or a
// special input the fast path does not model, the recompiled original runs instead (fn_<addr>_orig), from the start:
// nothing has been written before that decision. Installed by overrides_install (and by the equivalence harness).
#include "fast_math.h"
#include "fast_clock.h"
#include <chrono>
#include <cmath>
#include <unordered_map>
#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <mutex>
#include <thread>

#include <cstring>
#include <vector>

extern "C" {  // (the generated declarations are C; lifted_rt.h is already in through fast_math.h)
#include "lifted_decls.h"
}

#if defined(FAST_MATH_TEST)
extern "C" unsigned long fast_math_fast_hits;  // test builds: how often the hand-written path completed (not the original)
unsigned long fast_math_fast_hits = 0;
#define FM_HIT() (++fast_math_fast_hits)
#else
#define FM_HIT() ((void)0)
#endif
// (skin_vertices: vertex counts from which a call is split over the worker pool, and the smallest run - the test harness lowers both)
unsigned fast_math_skin_par_min = 768, fast_math_skin_chunk_min = 256, fast_math_skin_alone_min = 4000;
// (a distant houses' lower skinning rate was tried 2026-12-19 and removed - owner: "they looked choppy and I'm not sure the gains is worth it")
#if defined(__aarch64__)
namespace {

inline uint32x4_t ld4(uint32_t a) { return vld1q_u32(reinterpret_cast<const uint32_t*>(g_guest_mem + a)); }
inline void st4(uint32_t a, uint32x4_t v) { vst1q_u32(reinterpret_cast<uint32_t*>(g_guest_mem + a), v); }
inline void set_q(CPUState* c, int q, uint32x4_t v) { vst1q_u64(&c->d[2 * q], vreinterpretq_u64_u32(v)); }
inline float32x4_t f(uint32x4_t v) { return vreinterpretq_f32_u32(v); }
inline uint32x4_t u(float32x4_t v) { return vreinterpretq_u32_f32(v); }
// a lane in an edge case, as nfv_bad_in / nfv_bad_out (lifted_neon.h)
inline bool bad_in(uint32x4_t v) { return nfv_any(nfv_bad_in(v)); }
inline bool bad_out(float32x4_t v) { return nfv_any(nfv_bad_out(u(v))); }

// _ZN10SlSimdMath9SlMatrix46SetMulERKS0_S2_ (0x3736f8): out (r0) row i = sum_k B[i][k] * A row k, A = r1, B = r2;
// per row: B[i][0] * A0, then + B[i][1] * A1, + B[i][2] * A2, + B[i][3] * A3 (VMUL, then VMLA: product rounded, then the sum).
// Final state: q11..q8 = out rows 0..3, q12 = A row 3, q13 = B[3][3] in every lane, r3 = B[3][3] (bits), pc = lr.
void set_mul(CPUState* c) {
    const uint32_t out = c->r[0], a = c->r[1], b = c->r[2];
    const uint32x4_t A[4] = {ld4(a), ld4(a + 16), ld4(a + 32), ld4(a + 48)};
    const uint32x4_t B[4] = {ld4(b), ld4(b + 16), ld4(b + 32), ld4(b + 48)};
    // every edge-case test folded into one mask, one reduction at the end (nothing is written before it)
    uint32x4_t bad = vorrq_u32(vorrq_u32(nfv_bad_in(A[0]), nfv_bad_in(A[1])), vorrq_u32(nfv_bad_in(A[2]), nfv_bad_in(A[3])));
    bad = vorrq_u32(bad, vorrq_u32(vorrq_u32(nfv_bad_in(B[0]), nfv_bad_in(B[1])), vorrq_u32(nfv_bad_in(B[2]), nfv_bad_in(B[3]))));
    float32x4_t row[4];
    for (int i = 0; i < 4; ++i) {
        const float32x4_t bi = f(B[i]);
        float32x4_t acc = vmulq_laneq_f32(f(A[0]), bi, 0);
        bad = vorrq_u32(bad, nfv_bad_out(u(acc)));
        const float32x4_t p1 = vmulq_laneq_f32(f(A[1]), bi, 1);
        acc = vaddq_f32(acc, p1);
        bad = vorrq_u32(bad, vorrq_u32(nfv_bad_out(u(p1)), nfv_bad_out(u(acc))));
        const float32x4_t p2 = vmulq_laneq_f32(f(A[2]), bi, 2);
        acc = vaddq_f32(acc, p2);
        bad = vorrq_u32(bad, vorrq_u32(nfv_bad_out(u(p2)), nfv_bad_out(u(acc))));
        const float32x4_t p3 = vmulq_laneq_f32(f(A[3]), bi, 3);
        acc = vaddq_f32(acc, p3);
        bad = vorrq_u32(bad, vorrq_u32(nfv_bad_out(u(p3)), nfv_bad_out(u(acc))));
        row[i] = acc;
    }
    if (nfv_any(bad)) return fn_003736f8_orig(c);
    for (int i = 0; i < 4; ++i) st4(out + 16 * i, u(row[i]));
    set_q(c, 11, u(row[0])), set_q(c, 10, u(row[1])), set_q(c, 9, u(row[2])), set_q(c, 8, u(row[3]));
    set_q(c, 12, A[3]);
    const uint32_t b33 = vgetq_lane_u32(B[3], 3);
    set_q(c, 13, vdupq_n_u32(b33));
    c->r[3] = b33;
    c->r[15] = c->r[14];
    FM_HIT();
}

// _ZN10SlSimdMath9SlVector410Normalize3Ev (0x38e820): v (r0) *= 1 / sqrt(x*x + y*y + z*z), two Newton steps from VRSQRTE
// (the host's FRSQRTE equals ARMv7's VRSQRTE on every positive normal float - checked exhaustively; VRSQRTS is not fused
// on ARMv7: (3 - a*b) / 2 with the product and the difference each rounded, done here as such). Only a normal positive
// sum takes this path (a zero, infinite, NaN or denormal one: the original). Final state: q9 = the result, q10 = the
// refined estimate, q11 = the second step's factor, q8 = the estimate masked by (sum != 0) = q10 here.
void normalize3(CPUState* c) {
    const uint32_t p = c->r[0];
    const uint32x4_t v = ld4(p);
    if (bad_in(v)) return fn_0038e820_orig(c);
    const float32x4_t q9 = f(v);
    const float32x4_t q10a = vmulq_f32(q9, q9);  // x2 y2 z2 w2
    if (bad_out(q10a)) return fn_0038e820_orig(c);
    // vpadd d16 = (x2 + y2, x2 + y2); d16 + d21 -> lane 0 = (x2 + y2) + z2; dup lane 0
    const float32x2_t lo = vget_low_f32(q10a), hi = vget_high_f32(q10a);
    const float32x2_t pr = vpadd_f32(lo, lo);
    const float32x2_t s2 = vadd_f32(pr, hi);
    const float32x4_t check = vcombine_f32(pr, s2);
    if (bad_out(check)) return fn_0038e820_orig(c);
    const float s = vget_lane_f32(s2, 0);
    const uint32_t sb = vgetq_lane_u32(u(vdupq_n_f32(s)), 0);
    if ((sb & 0x7fffffffu) == 0 || (sb & 0x7f800000u) == 0x7f800000u || (sb >> 31)) return fn_0038e820_orig(c);
    const float32x4_t q8 = vdupq_n_f32(s);
    const float32x4_t q11 = vrsqrteq_f32(q8);
    const float32x4_t three = vdupq_n_f32(3.0f), half = vdupq_n_f32(0.5f);
    auto rsqrts = [&](float32x4_t x, float32x4_t y, bool* bad) {  // (3 - x*y) / 2, ARMv7 rounding
        const float32x4_t m = vmulq_f32(x, y);
        const float32x4_t t = vsubq_f32(three, m);
        const float32x4_t r = vmulq_f32(t, half);
        *bad = *bad || bad_out(m) || bad_out(t) || bad_out(r);
        return r;
    };
    bool bad = bad_out(q11);
    float32x4_t q10 = vmulq_f32(q11, q11);
    bad = bad || bad_out(q10);
    q10 = rsqrts(q10, q8, &bad);
    q10 = vmulq_f32(q11, q10);
    bad = bad || bad_out(q10);
    float32x4_t q11b = vmulq_f32(q10, q10);
    bad = bad || bad_out(q11b);
    q11b = rsqrts(q11b, q8, &bad);
    q10 = vmulq_f32(q10, q11b);
    bad = bad || bad_out(q10);
    const float32x4_t res = vmulq_f32(q9, q10);  // q8 = q10 & ~(s == 0) = q10 (s is not zero here)
    if (bad || bad_out(res)) return fn_0038e820_orig(c);
    st4(p, u(res));
    set_q(c, 9, u(res));
    set_q(c, 10, u(q10));
    set_q(c, 11, u(q11b));
    set_q(c, 8, u(q10));
    c->r[15] = c->r[14];
    FM_HIT();
}

// 0x40875c (water thread, after WaterSeaRenderable::OnUnRegister): out (r0) = a (r1) + (b (r2) - a) * t (s0), VSUB then VMLA.
// Final state: q8 = the result, q9 = b - a, d0 = d1 = (t, t), pc = lr.
void vector_lerp(CPUState* c) {
    const uint32x4_t a = ld4(c->r[1]), b = ld4(c->r[2]);
    const uint32_t t = c->s[0];
    const uint32x4_t tv = vdupq_n_u32(t);
    if (bad_in(a) || bad_in(b) || bad_in(tv)) return fn_0040875c_orig(c);
    const float32x4_t d = vsubq_f32(f(b), f(a));
    if (bad_out(d)) return fn_0040875c_orig(c);
    const float32x4_t pr = vmulq_f32(d, f(tv));
    if (bad_out(pr)) return fn_0040875c_orig(c);
    const float32x4_t r = vaddq_f32(f(a), pr);
    if (bad_out(r)) return fn_0040875c_orig(c);
    st4(c->r[0], u(r));
    set_q(c, 8, u(r));
    set_q(c, 9, u(d));
    set_q(c, 0, tv);
    c->r[15] = c->r[14];
    FM_HIT();
}

// (VRSQRTS as ARMv7 does it: (3 - x*y) / 2, the product and the difference each rounded; flags any edge lane in *bad)
inline float32x4_t rsqrts_v(float32x4_t x, float32x4_t y, uint32x4_t* bad) {
    const float32x4_t m = vmulq_f32(x, y);
    const float32x4_t t = vsubq_f32(vdupq_n_f32(3.0f), m);
    const float32x4_t r = vmulq_f32(t, vdupq_n_f32(0.5f));
    *bad = vorrq_u32(*bad, vorrq_u32(nfv_bad_out(u(m)), vorrq_u32(nfv_bad_out(u(t)), nfv_bad_out(u(r)))));
    return r;
}
// a lane that is not a positive normal float (where host FRSQRTE = ARMv7 VRSQRTE is only checked for those)
inline uint32x4_t not_pos_normal(uint32x4_t x) {
    const uint32x4_t e = vandq_u32(x, vdupq_n_u32(0x7f800000u));
    return vorrq_u32(vorrq_u32(vceqq_u32(e, vdupq_n_u32(0)), vceqq_u32(e, vdupq_n_u32(0x7f800000u))), vtstq_u32(x, vdupq_n_u32(0x80000000u)));
}
inline uint32x4_t badv(float32x4_t v) { return nfv_bad_out(u(v)); }

// _ZNK10SlSimdMath9SlVector47Length3Ev (0x3f3d6c): r0 = out (8 bytes: the length in both lanes), r1 = v. q8 = v * v;
// d18 = vpadd(d16, d16); d16 = d18 + d17; dup lane 0 = s; estimate, two Newton steps; s * 1/sqrt(s), masked by s != 0.
// Final: d16 = (len, len), d17 = the refined 1/sqrt(s), d18 = (s == 0) mask = 0 here.
void length3(CPUState* c) {
    const uint32x4_t v = ld4(c->r[1]);
    uint32x4_t bad = nfv_bad_in(v);
    const float32x4_t sq = vmulq_f32(f(v), f(v));
    bad = vorrq_u32(bad, badv(sq));
    const float32x2_t pr = vpadd_f32(vget_low_f32(sq), vget_low_f32(sq));
    const float32x2_t s2 = vadd_f32(pr, vget_high_f32(sq));
    bad = vorrq_u32(bad, badv(vcombine_f32(pr, s2)));
    const float32x4_t s4 = vdupq_lane_f32(s2, 0);
    bad = vorrq_u32(bad, not_pos_normal(u(s4)));
    const float32x4_t e = vrsqrteq_f32(s4);
    bad = vorrq_u32(bad, badv(e));
    float32x4_t r = vmulq_f32(e, e);
    bad = vorrq_u32(bad, badv(r));
    r = vmulq_f32(e, rsqrts_v(r, s4, &bad));
    bad = vorrq_u32(bad, badv(r));
    float32x4_t r2 = vmulq_f32(r, r);
    bad = vorrq_u32(bad, badv(r2));
    r = vmulq_f32(r, rsqrts_v(r2, s4, &bad));
    bad = vorrq_u32(bad, badv(r));
    const float32x4_t len = vmulq_f32(s4, r);
    bad = vorrq_u32(bad, badv(len));
    if (nfv_any(bad)) return fn_003f3d6c_orig(c);
    const uint64_t lv = vgetq_lane_u64(vreinterpretq_u64_f32(len), 0);
    std::memcpy(g_guest_mem + c->r[0], &lv, 8);
    c->d[16] = lv;
    c->d[17] = vgetq_lane_u64(vreinterpretq_u64_f32(r), 0);
    c->d[18] = 0;
    c->r[15] = c->r[14];
    FM_HIT();
}

// _ZNK10SlSimdMath9SlVector414LengthInverse3Ev (0x3b8708): r0 = out (8 bytes: 1 / length in both lanes), r1 = v. As Length3 without the last product;
// the result is cleared where s == 0 (never here). Final: d16 = d17 = the refined 1/sqrt(s), d18 = the second step's factor.
void length_inverse3(CPUState* c) {
    const uint32x4_t v = ld4(c->r[1]);
    uint32x4_t bad = nfv_bad_in(v);
    const float32x4_t sq = vmulq_f32(f(v), f(v));
    bad = vorrq_u32(bad, badv(sq));
    const float32x2_t pr = vpadd_f32(vget_low_f32(sq), vget_low_f32(sq));
    const float32x2_t s2 = vadd_f32(pr, vget_high_f32(sq));
    bad = vorrq_u32(bad, badv(vcombine_f32(pr, s2)));
    const float32x4_t s4 = vdupq_lane_f32(s2, 0);
    bad = vorrq_u32(bad, not_pos_normal(u(s4)));
    const float32x4_t e = vrsqrteq_f32(s4);
    bad = vorrq_u32(bad, badv(e));
    float32x4_t r = vmulq_f32(e, e);
    bad = vorrq_u32(bad, badv(r));
    r = vmulq_f32(e, rsqrts_v(r, s4, &bad));
    bad = vorrq_u32(bad, badv(r));
    const float32x4_t r2 = vmulq_f32(r, r);
    bad = vorrq_u32(bad, badv(r2));
    const float32x4_t k = rsqrts_v(r2, s4, &bad);
    r = vmulq_f32(r, k);
    bad = vorrq_u32(bad, badv(r));
    if (nfv_any(bad)) return fn_003b8708_orig(c);
    const uint64_t rv = vgetq_lane_u64(vreinterpretq_u64_f32(r), 0);
    std::memcpy(g_guest_mem + c->r[0], &rv, 8);
    c->d[16] = c->d[17] = rv;
    c->d[18] = vgetq_lane_u64(vreinterpretq_u64_f32(k), 0);
    c->r[15] = c->r[14];
    FM_HIT();
}

// _ZN10SlSimdMath9SlVector415SetSqrtInverse4ES0_ (0x409e70): r0 = out, r1 = v; per lane 1/sqrt(v) by the estimate and two
// Newton steps, storing to out after each step and re-reading v from r1 (so out == v reads the stored values, as on ARM).
// Final: q8 = the result, q9 = the second step's factor, q10 = v as read the second time.
void set_sqrt_inverse4(CPUState* c) {
    const uint32_t out = c->r[0], in = c->r[1];
    const bool same = out == in;
    if (!same && (out < in + 16 && in < out + 16)) return fn_00409e70_orig(c);  // a partial overlap: the original
    const uint32x4_t v = ld4(in);
    uint32x4_t bad = vorrq_u32(nfv_bad_in(v), not_pos_normal(v));
    const float32x4_t q9a = vrsqrteq_f32(f(v));
    bad = vorrq_u32(bad, vorrq_u32(badv(q9a), not_pos_normal(u(q9a))));  // (it is an input of the next estimate step when out == in)
    const float32x4_t v2 = same ? q9a : f(v);                            // second read of r1
    const float32x4_t q10 = vmulq_f32(q9a, q9a);
    bad = vorrq_u32(bad, badv(q10));
    float32x4_t q8 = vmulq_f32(q9a, rsqrts_v(q10, v2, &bad));
    bad = vorrq_u32(bad, badv(q8));
    const float32x4_t v3 = same ? q8 : f(v);                             // third read
    const float32x4_t sq = vmulq_f32(q8, q8);
    bad = vorrq_u32(bad, badv(sq));
    const float32x4_t q9 = rsqrts_v(sq, v3, &bad);
    q8 = vmulq_f32(q8, q9);
    bad = vorrq_u32(bad, badv(q8));
    if (nfv_any(bad)) return fn_00409e70_orig(c);
    st4(out, u(q8));
    set_q(c, 8, u(q8));
    set_q(c, 9, u(q9));
    set_q(c, 10, u(v3));
    c->r[15] = c->r[14];
    FM_HIT();
}

// _ZN10SlSimdMath9SlVector48SetCrossES0_S0_ (0x38ff2c): r0 = out, r1 = a, r2 = b (vectors by pointer; softfp).
// out = (a1 b2 - a2 b1, a2 b0 - a0 b2, a0 b1 - a1 b0, a1 b3 - a3 b3) via VMUL then VMLS (product rounded, then the
// difference). The original shuffles through 0x44 bytes of stack after pushing r4-r7, lr: those writes are reproduced.
// Final: r1 = a3, r2 = b3, r3 = a1, r12 = b0, q8 = out, q9 = (a2 a0 a1 a3), q10 = (b1 b2 b0 b3).
void set_cross(CPUState* c) {
    const uint32x4_t A = ld4(c->r[1]), B = ld4(c->r[2]);
    uint32_t a[4], b[4];
    vst1q_u32(a, A), vst1q_u32(b, B);
    const uint32_t l1[4] = {a[1], a[2], a[0], a[1]}, r1v[4] = {b[2], b[0], b[1], b[3]};
    const uint32_t l2[4] = {a[2], a[0], a[1], a[3]}, r2v[4] = {b[1], b[2], b[0], b[3]};
    const uint32x4_t L1 = vld1q_u32(l1), R1 = vld1q_u32(r1v), L2 = vld1q_u32(l2), R2 = vld1q_u32(r2v);
    uint32x4_t bad = vorrq_u32(vorrq_u32(nfv_bad_in(L1), nfv_bad_in(R1)), vorrq_u32(nfv_bad_in(L2), nfv_bad_in(R2)));
    const float32x4_t p1 = vmulq_f32(f(L1), f(R1)), p2 = vmulq_f32(f(L2), f(R2));
    const float32x4_t res = vsubq_f32(p1, p2);
    bad = vorrq_u32(bad, vorrq_u32(badv(p1), vorrq_u32(badv(p2), badv(res))));
    if (nfv_any(bad)) return fn_0038ff2c_orig(c);
    // the stack as the original leaves it: push {r4, r5, r6, r7, lr}, then 0x44 bytes of scratch
    const uint32_t sp0 = c->r[13], S = sp0 - 20 - 0x44;
    const uint32_t pushed[5] = {c->r[4], c->r[5], c->r[6], c->r[7], c->r[14]};
    std::memcpy(g_guest_mem + sp0 - 20, pushed, 20);
    const uint32_t scratch[16] = {b[1], b[2], b[0], b[3], b[2], b[0], b[1], b[3], a[1], a[2], a[0], a[1], a[2], a[0], a[1], a[3]};
    std::memcpy(g_guest_mem + S, scratch, 64);
    st4(c->r[0], u(res));
    c->r[1] = a[3], c->r[2] = b[3], c->r[3] = a[1], c->r[12] = b[0];
    set_q(c, 8, u(res)), set_q(c, 9, L2), set_q(c, 10, R2);
    c->r[15] = c->r[14];
    FM_HIT();
}

// _ZN13SlSceneEntity16UpdateCullSphereEv (0x39a638): this = r0. The cull sphere (local centre + radius at +0xc0) through
// the world matrix (rows +0x80 +0x90 +0xa0, translation +0xb0): centre = T + cx R0 + cy R1 + cz R2 (VMLA in that order);
// scale = |K R0 + K R1 + K R2| (K = the literal at 0x39a728: (1,1,1,0)-like, read from guest memory) as s * 1/sqrt(s);
// radius = cw * scale. Stored at +0xd0, and at [this+0x18] if that is not 0. The original pushes fp, lr, keeps the local
// sphere in a 16-byte aligned stack slot and sets the flags with cmp [this+0x18], #0: all reproduced.
void update_cull_sphere(CPUState* c) {
    const uint32_t t = c->r[0];
    const uint32x4_t R0 = ld4(t + 0x80), R1 = ld4(t + 0x90), R2 = ld4(t + 0xa0), T = ld4(t + 0xb0), C = ld4(t + 0xc0);
    const uint32x4_t K = ld4(0x39a728);
    uint32_t cc[4];
    vst1q_u32(cc, C);
    uint32x4_t bad = vorrq_u32(vorrq_u32(nfv_bad_in(R0), nfv_bad_in(R1)), vorrq_u32(nfv_bad_in(R2), nfv_bad_in(T)));
    bad = vorrq_u32(bad, vorrq_u32(nfv_bad_in(C), nfv_bad_in(K)));
    // centre: q8 = T; q8 += dup(cx) * R0; += dup(cy) * R1; += dup(cz) * R2
    float32x4_t q8 = f(T);
    const float32x4_t pcs[3] = {vmulq_n_f32(f(R0), vgetq_lane_f32(f(C), 0)), vmulq_n_f32(f(R1), vgetq_lane_f32(f(C), 1)),
                                vmulq_n_f32(f(R2), vgetq_lane_f32(f(C), 2))};
    for (int k = 0; k < 3; ++k) {
        q8 = vaddq_f32(q8, pcs[k]);
        bad = vorrq_u32(bad, vorrq_u32(badv(pcs[k]), badv(q8)));
    }
    // scale: q9 = K R0; q9 += K R1; q9 += K R2; q9 = q9 * q9; s = (q9[0] + q9[1]) + q9[2]
    float32x4_t q9 = vmulq_f32(f(K), f(R0));
    bad = vorrq_u32(bad, badv(q9));
    const float32x4_t k1 = vmulq_f32(f(K), f(R1));
    q9 = vaddq_f32(q9, k1);
    bad = vorrq_u32(bad, vorrq_u32(badv(k1), badv(q9)));
    const float32x4_t k2 = vmulq_f32(f(K), f(R2));
    q9 = vaddq_f32(q9, k2);
    bad = vorrq_u32(bad, vorrq_u32(badv(k2), badv(q9)));
    q9 = vmulq_f32(q9, q9);
    bad = vorrq_u32(bad, badv(q9));
    const float32x2_t d20 = vpadd_f32(vget_low_f32(q9), vget_low_f32(q9));
    const float32x2_t d19a = vadd_f32(d20, vget_high_f32(q9));
    bad = vorrq_u32(bad, badv(vcombine_f32(d20, d19a)));
    const float32x4_t s4 = vdupq_lane_f32(d19a, 0);
    bad = vorrq_u32(bad, not_pos_normal(u(s4)));
    const float32x4_t e = vrsqrteq_f32(s4);
    bad = vorrq_u32(bad, badv(e));
    float32x4_t r = vmulq_f32(e, e);
    bad = vorrq_u32(bad, badv(r));
    r = vmulq_f32(e, rsqrts_v(r, s4, &bad));
    bad = vorrq_u32(bad, badv(r));
    float32x4_t r2 = vmulq_f32(r, r);
    bad = vorrq_u32(bad, badv(r2));
    r = vmulq_f32(r, rsqrts_v(r2, s4, &bad));
    bad = vorrq_u32(bad, badv(r));
    const float32x4_t len = vmulq_f32(s4, r);
    bad = vorrq_u32(bad, badv(len));
    const float32x4_t wl = vmulq_n_f32(len, vgetq_lane_f32(f(C), 3));
    bad = vorrq_u32(bad, badv(wl));
    if (nfv_any(bad)) return fn_0039a638_orig(c);
    const uint32_t sp0 = c->r[13], sp1 = sp0 - 8, sp2 = sp1 - 0x20, slot = (sp2 + 0xf) & ~0xfu;
    const uint32_t pushed[2] = {c->r[11], c->r[14]};
    std::memcpy(g_guest_mem + sp1, pushed, 8);
    st4(slot, C);
    const float32x4_t out = vsetq_lane_f32(vgetq_lane_f32(wl, 0), q8, 3);  // (cx', cy', cz', radius)
    st4(t + 0xd0, u(out));
    const uint32_t dst = ld32(t + 0x18);
    if (dst) st4(dst, u(out));
    // registers as the original leaves them
    c->r[2] = cc[2], c->r[3] = dst;
    c->n = dst >> 31, c->z = dst == 0, c->c = 1, c->v = 0;
    set_q(c, 8, u(out));
    const uint32_t wlb = vgetq_lane_u32(u(wl), 0), czb = vgetq_lane_u32(u(q8), 2);
    c->d[18] = (uint64_t)wlb << 32 | czb;   // vext + vrev64: (q8.z, w * len)
    c->d[19] = (uint64_t)wlb << 32 | wlb;
    c->d[20] = 0;                           // (s == 0) mask
    c->d[21] = vgetq_lane_u64(vreinterpretq_u64_u32(K), 1);
    set_q(c, 11, R2), set_q(c, 12, R1), set_q(c, 13, vdupq_n_u32(cc[3]));
    c->r[15] = c->r[14];
    FM_HIT();
}

// _ZNK10SlSimdMath9SlVector44Dot4ES0_ (0x409ea8): r0 = out (8 bytes: the dot product twice), r1 = a, r2 = b.
// q8 = a * b; d18 = vpadd(d16, d16); d16 = vpadd(d17, d17); d16 = d18 + d16. Final: d16 = (dot, dot), d17 = the products
// 2 and 3, d18 = (p0 + p1) twice, d19 = b's lanes 2 and 3.
void dot4(CPUState* c) {
    const uint32x4_t A = ld4(c->r[1]), B = ld4(c->r[2]);
    uint32x4_t bad = vorrq_u32(nfv_bad_in(A), nfv_bad_in(B));
    const float32x4_t p = vmulq_f32(f(A), f(B));
    const float32x2_t lo = vpadd_f32(vget_low_f32(p), vget_low_f32(p)), hi = vpadd_f32(vget_high_f32(p), vget_high_f32(p));
    const float32x2_t dot = vadd_f32(lo, hi);
    bad = vorrq_u32(bad, vorrq_u32(badv(p), vorrq_u32(badv(vcombine_f32(lo, hi)), badv(vcombine_f32(dot, dot)))));
    if (nfv_any(bad)) return fn_00409ea8_orig(c);
    const uint64_t d = vget_lane_u64(vreinterpret_u64_f32(dot), 0);
    std::memcpy(g_guest_mem + c->r[0], &d, 8);
    c->d[16] = d;
    c->d[17] = vgetq_lane_u64(vreinterpretq_u64_f32(p), 1);
    c->d[18] = vget_lane_u64(vreinterpret_u64_f32(lo), 0);
    c->d[19] = vgetq_lane_u64(vreinterpretq_u64_u32(B), 1);
    c->r[15] = c->r[14];
    FM_HIT();
}

// SlMatrix4::TransformDirection (0x3a1314) / TransformPosition (0x38deb8): r0 = the matrix, r1 = v, r2 = out.
// Direction: v0 R0, then + v1 R1, + v2 R2 (VMUL, VMLA, VMLA). Position: R3 + v0 R0 + v1 R1 + v2 R2 (VMLA from R3).
// Final: r3 = v2 (bits), q8 = the result, q9 = v2 in every lane, q10 = R2.
inline void transform(CPUState* c, bool position) {
    const uint32_t m = c->r[0];
    const uint32x4_t R0 = ld4(m), R1 = ld4(m + 16), R2 = ld4(m + 32), V = ld4(c->r[1]);
    const uint32x4_t R3 = position ? ld4(m + 48) : vdupq_n_u32(0);
    uint32x4_t bad = vorrq_u32(vorrq_u32(nfv_bad_in(R0), nfv_bad_in(R1)), vorrq_u32(nfv_bad_in(R2), nfv_bad_in(R3)));
    bad = vorrq_u32(bad, nfv_bad_in(vdupq_n_u32(vgetq_lane_u32(V, 0))));
    bad = vorrq_u32(bad, nfv_bad_in(vdupq_n_u32(vgetq_lane_u32(V, 1))));
    bad = vorrq_u32(bad, nfv_bad_in(vdupq_n_u32(vgetq_lane_u32(V, 2))));
    const float32x4_t p0 = vmulq_laneq_f32(f(R0), f(V), 0);
    float32x4_t acc;
    if (position) {
        acc = vaddq_f32(f(R3), p0);
        bad = vorrq_u32(bad, vorrq_u32(badv(p0), badv(acc)));
    } else {
        acc = p0;
        bad = vorrq_u32(bad, badv(p0));
    }
    const float32x4_t p1 = vmulq_laneq_f32(f(R1), f(V), 1);
    acc = vaddq_f32(acc, p1);
    bad = vorrq_u32(bad, vorrq_u32(badv(p1), badv(acc)));
    const float32x4_t p2 = vmulq_laneq_f32(f(R2), f(V), 2);
    acc = vaddq_f32(acc, p2);
    bad = vorrq_u32(bad, vorrq_u32(badv(p2), badv(acc)));
    if (nfv_any(bad)) return position ? fn_0038deb8_orig(c) : fn_003a1314_orig(c);
    st4(c->r[2], u(acc));
    const uint32_t v2 = vgetq_lane_u32(V, 2);
    c->r[3] = v2;
    set_q(c, 8, u(acc)), set_q(c, 9, vdupq_n_u32(v2)), set_q(c, 10, R2);
    c->r[15] = c->r[14];
    FM_HIT();
}
void transform_direction(CPUState* c) { transform(c, false); }
void transform_position(CPUState* c) { transform(c, true); }

// SlVector4::SetXYZ0 (0x409e38): out (r0) = (v0, v1, v2, 0), v = r1. SetXYZW (0x409e54): out = (v0, v1, v2, w3), w = r2.
// Moves only (no float arithmetic, no edge cases). Final: q8 = out, d18 = (v2, 0) / (v2, w3).
void set_xyz0(CPUState* c) {
    uint32x4_t v = ld4(c->r[1]);
    v = vsetq_lane_u32(0, v, 3);
    st4(c->r[0], v);
    set_q(c, 8, v);
    c->d[18] = (uint64_t)vgetq_lane_u32(v, 2);
    c->r[15] = c->r[14];
    FM_HIT();
}
void set_xyzw(CPUState* c) {
    const uint32_t w3 = ld32(c->r[2] + 12);
    uint32x4_t v = ld4(c->r[1]);
    v = vsetq_lane_u32(w3, v, 3);
    st4(c->r[0], v);
    set_q(c, 8, v);
    c->d[18] = (uint64_t)w3 << 32 | vgetq_lane_u32(v, 2);
    c->r[15] = c->r[14];
    FM_HIT();
}

// (owner, 2026-12-11, "do 1 and 2" - analysis/perf_deep_dive.md: NormalizeWithLength4 7.6 % of the water thread, ...3 2.4 % of the game
// thread.) The shared tail of both: from q8 = s in every lane, the estimate and two Newton steps, masked by (s != 0); q8 = s * that
// (the length), q9 = v * that (stored to r1), the length's lane 0 stored to r0. Fast path only for a positive normal s (zero / inf /
// NaN / denormal: the original). Final: q8 = length x4, q9 = result, q11 = the (s == 0) mask = 0, q10 / the estimate per caller.
inline bool nwl_tail(float32x4_t q8, float32x4_t v, float32x4_t* inv, float32x4_t* len, float32x4_t* res) {
    uint32x4_t bad = vorrq_u32(not_pos_normal(u(q8)), badv(q8));
    const float32x4_t q11 = vrsqrteq_f32(q8);
    bad = vorrq_u32(bad, badv(q11));
    float32x4_t t = vmulq_f32(q11, q11);
    bad = vorrq_u32(bad, badv(t));
    t = rsqrts_v(t, q8, &bad);
    float32x4_t e = vmulq_f32(q11, t);
    bad = vorrq_u32(bad, badv(e));
    float32x4_t t2 = vmulq_f32(e, e);
    bad = vorrq_u32(bad, badv(t2));
    t2 = rsqrts_v(t2, q8, &bad);
    e = vmulq_f32(e, t2);
    bad = vorrq_u32(bad, badv(e));
    *len = vmulq_f32(q8, e);
    *res = vmulq_f32(v, e);
    bad = vorrq_u32(bad, vorrq_u32(badv(*len), badv(*res)));
    *inv = e;
    return !nfv_any(bad);
}
// _ZN10SlSimdMath9SlVector420NormalizeWithLength4Ev (0x40a12c): r0 = out length (4 bytes), r1 = v (normalised in place).
// q9 = v*v; d17 = vpadd(d19, d19), d16 = vpadd(d18, d18); d16 += d17 (s = (x2 + y2) + (z2 + w2)); d17 = d16. Final: q10 = v.
void normalize_with_length4(CPUState* c) {
    const uint32x4_t v = ld4(c->r[1]);
    if (bad_in(v)) return fn_0040a12c_orig(c);
    const float32x4_t sq = vmulq_f32(f(v), f(v));
    const float32x2_t hi = vpadd_f32(vget_high_f32(sq), vget_high_f32(sq)), lo = vpadd_f32(vget_low_f32(sq), vget_low_f32(sq));
    const float32x2_t s2 = vadd_f32(lo, hi);
    if (bad_out(sq) || bad_out(vcombine_f32(hi, lo)) || bad_out(vcombine_f32(s2, s2))) return fn_0040a12c_orig(c);
    const float32x4_t q8 = vcombine_f32(s2, s2);
    float32x4_t inv, len, res;
    if (!nwl_tail(q8, f(v), &inv, &len, &res)) return fn_0040a12c_orig(c);
    st4(c->r[1], u(res));
    std::memcpy(g_guest_mem + c->r[0], &len, 4);
    set_q(c, 8, u(len)), set_q(c, 9, u(res)), set_q(c, 10, v), set_q(c, 11, vdupq_n_u32(0));
    c->r[15] = c->r[14];
    FM_HIT();
}
// _ZN10SlSimdMath9SlVector420NormalizeWithLength3Ev (0x38b438): r0 = out length, r1 = v. q10 = v*v; d16 = vpadd(d20, d20) + d21 (lane 0
// (x2 + y2) + z2, lane 1 (x2 + y2) + w2 - dropped by the dup, but checked); q8 = dup lane 0. Final: q10 = the masked estimate.
void normalize_with_length3(CPUState* c) {
    const uint32x4_t v = ld4(c->r[1]);
    if (bad_in(v)) return fn_0038b438_orig(c);
    const float32x4_t sq = vmulq_f32(f(v), f(v));
    const float32x2_t pr = vpadd_f32(vget_low_f32(sq), vget_low_f32(sq));
    const float32x2_t s2 = vadd_f32(pr, vget_high_f32(sq));
    if (bad_out(sq) || bad_out(vcombine_f32(pr, s2))) return fn_0038b438_orig(c);
    const float32x4_t q8 = vdupq_lane_f32(s2, 0);
    float32x4_t inv, len, res;
    if (!nwl_tail(q8, f(v), &inv, &len, &res)) return fn_0038b438_orig(c);
    st4(c->r[1], u(res));
    std::memcpy(g_guest_mem + c->r[0], &len, 4);
    set_q(c, 8, u(len)), set_q(c, 9, u(res)), set_q(c, 10, u(inv)), set_q(c, 11, vdupq_n_u32(0));
    c->r[15] = c->r[14];
    FM_HIT();
}


// ---- the vertex skinning routine (guest 0x6d6850, hand-written ARM asm; owner, 2026-12-11, "do 1 and 2" - its fragments were ~19 % of the
// render thread: each `bx sb` / `bx r5` between them synced the whole register file out and back in through guest_call) ----
// Entry: r0 -> {r0, r1 out, r2 vertex records, r3 position / normal stream, r4 bone matrices (64 bytes: three columns + translation),
// r5 normal format 0-3}. Per vertex: word0 bits 29-31 = the bone code (table 0x6d6c10: 0 exit, 1 two bones, 2 three, 3 four, 4 one, 5
// bkpt; 6 / 7 run past the table); word bits 13-28 = bone index, bits 0-12 = weight (x 2^19, as u32 fixed point / 2^31). The blended
// columns q12-q14 and translation q15, q2 = q15 + q12 px + q13 py + q14 pz; the normal fragment (table 0x6d6c28 by r5): 0-3 int16x4
// normals x the columns, truncated, saturated to int16; out: q2 with w = 1.0 (vbit d5, d22, d23), then the normals. Every VMLA unfused
// (product, then sum, each rounded), as ARMv7. All of it into a buffer first; any float edge case (lifted_neon.h nfv_*) or a bone code
// 5-7 or a normal format > 3: the original from the start. Final state as the original: r0 = the first parameter, r1-r3 advanced,
// r4-r12 / lr / sp / d8-d15 as on entry (pop / vldmia), d0-d7 / d16-d31 as the last fragments left them, the stack's push / vpush
// bytes written, pc = lr.
struct SkinRegs { float32x4_t q[16]; };
// One run of vertices (2026-12-19, owner: "huge FPS drops when leaving the first studio" - the canal's pirate houses' skinning the top CPU
// cost; owner chose "2": spread it over the spare cores). Each vertex reads only its own records, stream and bone matrices (all its
// matrix registers loaded afresh), so a run can start anywhere; J.Q enters as the registers before its first vertex and leaves as after
// its last; output to J.dst.
struct SkinJob { SkinRegs Q; uint32_t r2, r3, R4, R5, n; uint8_t* dst; uint32x4_t bad; bool qc, fallback; };
void skin_chunk(SkinJob& J) {
    // (2026-12-19, owner "Do all": the per-operation edge-case checks were ~5x the arithmetic - bench 32 ns a vertex serial. ARMv7's
    // Advanced SIMD always runs flush-to-zero (inputs and unrounded results) with the default NaN; AArch64's FPCR.FZ / DN give the same
    // (the shared FPUnpack / FPRound pseudocode), so for the run the host flushes as the original did and no lane needs checking.
    // Verified in the harness against the lifted original, edge values included)
    uint64_t fpcr0;
    __asm__ volatile("mrs %0, fpcr" : "=r"(fpcr0));
    __asm__ volatile("msr fpcr, %0" : : "r"(fpcr0 | (1ull << 24) | (1ull << 25)));
    struct FpcrRestore { uint64_t v; ~FpcrRestore() { __asm__ volatile("msr fpcr, %0" : : "r"(v)); } } fpcr_restore_{fpcr0};
    SkinRegs& Q = J.Q;
    uint32_t& r2 = J.r2;
    uint32_t& r3 = J.r3;
    const uint32_t R4 = J.R4, R5 = J.R5;
    bool& qc = J.qc;
    uint8_t* dst = J.dst;
    auto D = [&](int d) -> float32x2_t { return (d & 1) ? vget_high_f32(Q.q[d >> 1]) : vget_low_f32(Q.q[d >> 1]); };
    const uint32_t ip = 0x1fffe000u;
    auto bone = [&](uint32_t w) { return R4 + ((w & ip) >> 7); };
    auto ldq = [&](uint32_t a) { return f(ld4(a)); };
    auto chk_in = [&](float32x4_t) {};  // (FZ / DN set: the ARMv7 vector unit's flushing done by the hardware)
    auto mul_l = [&](float32x4_t a, float32x2_t s, int lane) {  // VMUL.F32 qd, qn, dm[lane]
        const float32x4_t r = lane ? vmulq_lane_f32(a, s, 1) : vmulq_lane_f32(a, s, 0);
        return r;
    };
    auto mla_l = [&](float32x4_t acc, float32x4_t a, float32x2_t s, int lane) {  // VMLA.F32: product rounded, then the sum
        const float32x4_t p = lane ? vmulq_lane_f32(a, s, 1) : vmulq_lane_f32(a, s, 0);
        const float32x4_t r = vaddq_f32(acc, p);
        return r;
    };
    auto weights = [&](uint32x4_t w) { return vcvtq_n_f32_u32(vshlq_n_u32(w, 19), 31); };  // vshl #19, vcvt.f32.u32 #31
    auto weights2 = [&](uint32x2_t w) { return vcvt_n_f32_u32(vshl_n_u32(w, 19), 31); };
    auto load_mat = [&](uint32_t b, int c0, int t) {  // q[c0], q[c0+1], q[c0+2] = columns, q[t] = translation
        Q.q[c0] = ldq(b), Q.q[c0 + 1] = ldq(b + 16), Q.q[c0 + 2] = ldq(b + 32), Q.q[t] = ldq(b + 48);
        chk_in(Q.q[c0]), chk_in(Q.q[c0 + 1]), chk_in(Q.q[c0 + 2]), chk_in(Q.q[t]);
    };
    auto position = [&](int pd) {  // q2 = q15 + q12 * d[pd][0] + q13 * d[pd][1] + q14 * d[pd+1][0]
        chk_in(Q.q[pd >> 1]);
        float32x4_t a = Q.q[15];
        a = mla_l(a, Q.q[12], D(pd), 0);
        a = mla_l(a, Q.q[13], D(pd), 1);
        a = mla_l(a, Q.q[14], D(pd + 1), 0);
        Q.q[2] = a;
    };
    auto normal = [&](float32x4_t n) {  // q12 * n.x + q13 * n.y + q14 * n.z
        float32x4_t a = mul_l(Q.q[12], vget_low_f32(n), 0);
        a = mla_l(a, Q.q[13], vget_low_f32(n), 1);
        a = mla_l(a, Q.q[14], vget_high_f32(n), 0);
        return a;
    };
    auto put = [&](const void* p, size_t n) { std::memcpy(dst, p, n), dst += n; };
    auto set_d = [&](int d, float32x2_t v) {
        Q.q[d >> 1] = (d & 1) ? vcombine_f32(vget_low_f32(Q.q[d >> 1]), v) : vcombine_f32(v, vget_high_f32(Q.q[d >> 1]));
    };
    for (uint32_t vtx = 0; vtx < J.n; ++vtx) {
        const uint32_t w0 = ld32(r2), code = w0 >> 29;
        if (code == 0 || code > 4) { J.fallback = true; return; }  // (the pre-pass counted J.n vertices of codes 1-4: never)
        int pd;  // the d register holding the position
        if (code == 4) {  // one bone: its matrix as it is
            const uint32_t b = bone(w0);
            r2 += 4;
            Q.q[3] = ldq(r3), r3 += 16;
            Q.q[15] = ldq(b + 48), Q.q[12] = ldq(b), Q.q[13] = ldq(b + 16), Q.q[14] = ldq(b + 32);
            chk_in(Q.q[15]), chk_in(Q.q[12]), chk_in(Q.q[13]), chk_in(Q.q[14]);
            pd = 6;
        } else if (code == 1) {  // two bones: d0 = their weights
            const uint32_t w1 = ld32(r2 + 4);
            const uint32x2_t wv = vcreate_u32((uint64_t)w1 << 32 | w0);
            set_d(0, weights2(wv));
            load_mat(bone(w0), 4, 7);   // q4-q6, q7
            load_mat(bone(w1), 8, 2);   // q8-q10, q2
            const float32x2_t d0 = D(0);
            Q.q[15] = mul_l(Q.q[7], d0, 0), Q.q[12] = mul_l(Q.q[4], d0, 0), Q.q[13] = mul_l(Q.q[5], d0, 0), Q.q[14] = mul_l(Q.q[6], d0, 0);
            Q.q[3] = ldq(r3), r3 += 16, r2 += 8;
            Q.q[15] = mla_l(Q.q[15], Q.q[2], d0, 1), Q.q[12] = mla_l(Q.q[12], Q.q[8], d0, 1);
            Q.q[13] = mla_l(Q.q[13], Q.q[9], d0, 1), Q.q[14] = mla_l(Q.q[14], Q.q[10], d0, 1);
            pd = 6;
        } else {  // three (2) or four (3) bones: q0 = the four words' weights (three bones: the 4th word read too, unused)
            const uint32_t w1 = ld32(r2 + 4), w2 = ld32(r2 + 8);
            Q.q[0] = weights(ld4(r2));
            load_mat(bone(w0), 4, 7);
            load_mat(bone(w1), 8, 2);
            const float32x2_t d0 = D(0), d1 = D(1);
            Q.q[15] = mul_l(Q.q[7], d0, 0), Q.q[12] = mul_l(Q.q[4], d0, 0), Q.q[13] = mul_l(Q.q[5], d0, 0), Q.q[14] = mul_l(Q.q[6], d0, 0);
            load_mat(bone(w2), 4, 7);
            Q.q[15] = mla_l(Q.q[15], Q.q[2], d0, 1), Q.q[12] = mla_l(Q.q[12], Q.q[8], d0, 1);
            Q.q[13] = mla_l(Q.q[13], Q.q[9], d0, 1), Q.q[14] = mla_l(Q.q[14], Q.q[10], d0, 1);
            if (code == 3) load_mat(bone(ld32(r2 + 12)), 8, 2);
            else Q.q[1] = ldq(r3), r3 += 16, r2 += 12;
            Q.q[15] = mla_l(Q.q[15], Q.q[7], d1, 0), Q.q[12] = mla_l(Q.q[12], Q.q[4], d1, 0);
            Q.q[13] = mla_l(Q.q[13], Q.q[5], d1, 0), Q.q[14] = mla_l(Q.q[14], Q.q[6], d1, 0);
            if (code == 3) {
                Q.q[1] = ldq(r3), r3 += 16, r2 += 16;
                Q.q[15] = mla_l(Q.q[15], Q.q[2], d1, 1), Q.q[12] = mla_l(Q.q[12], Q.q[8], d1, 1);
                Q.q[13] = mla_l(Q.q[13], Q.q[9], d1, 1), Q.q[14] = mla_l(Q.q[14], Q.q[10], d1, 1);
            }
            pd = 2;
        }
        position(pd);
        // the normal fragment
        auto conv16 = [&](float32x4_t v) {  // vcvt.s32.f32 (toward zero, saturating), vqmovn.s32 (a lane clipped: FPSCR.QC, as the lifter)
            const int32x4_t i = vcvtq_s32_f32(v);
            qc = qc || nfv_any(vorrq_u32(vcgtq_s32(i, vdupq_n_s32(32767)), vcltq_s32(i, vdupq_n_s32(-32768))));
            return vqmovn_s32(i);
        };
        auto wpos = [&]() {  // vbit d5, d22, d23: w = 1.0
            const uint32x2_t m = vreinterpret_u32_f32(D(23)), a = vreinterpret_u32_f32(D(5)), b = vreinterpret_u32_f32(D(22));
            set_d(5, vreinterpret_f32_u32(vbsl_u32(m, b, a)));
            put(&Q.q[2], 16);
        };
        if (R5 == 0) {
            wpos();
        } else if (R5 == 1) {
            const int16x4_t n = vld1_s16(reinterpret_cast<const int16_t*>(g_guest_mem + r3));
            r3 += 8;
            set_d(12, vreinterpret_f32_s16(n));
            Q.q[0] = vcvtq_f32_s32(vmovl_s16(n));
            Q.q[8] = normal(Q.q[0]);
            wpos();
            const int16x4_t o = conv16(Q.q[8]);
            Q.q[8] = vreinterpretq_f32_s32(vcvtq_s32_f32(Q.q[8]));
            set_d(12, vreinterpret_f32_s16(o));
            put(&o, 8);
        } else if (R5 == 2) {
            const int16x4_t n0 = vld1_s16(reinterpret_cast<const int16_t*>(g_guest_mem + r3)), n1 = vld1_s16(reinterpret_cast<const int16_t*>(g_guest_mem + r3 + 8));
            r3 += 16;
            Q.q[0] = vcvtq_f32_s32(vmovl_s16(n0)), Q.q[1] = vcvtq_f32_s32(vmovl_s16(n1));
            Q.q[8] = normal(Q.q[0]), Q.q[9] = normal(Q.q[1]);
            wpos();
            const int16x4_t o0 = conv16(Q.q[8]), o1 = conv16(Q.q[9]);
            Q.q[8] = vreinterpretq_f32_s32(vcvtq_s32_f32(Q.q[8])), Q.q[9] = vreinterpretq_f32_s32(vcvtq_s32_f32(Q.q[9]));
            set_d(12, vreinterpret_f32_s16(o0)), set_d(13, vreinterpret_f32_s16(o1));
            put(&o0, 8), put(&o1, 8);
        } else {
            const int16_t* np = reinterpret_cast<const int16_t*>(g_guest_mem + r3);
            const int16x4_t n0 = vld1_s16(np), n1 = vld1_s16(np + 4), n2 = vld1_s16(np + 8);
            r3 += 24;
            Q.q[0] = vcvtq_f32_s32(vmovl_s16(n0)), Q.q[1] = vcvtq_f32_s32(vmovl_s16(n1)), Q.q[3] = vcvtq_f32_s32(vmovl_s16(n2));
            Q.q[8] = normal(Q.q[0]), Q.q[9] = normal(Q.q[1]), Q.q[10] = normal(Q.q[3]);
            wpos();
            const int16x4_t o0 = conv16(Q.q[8]), o1 = conv16(Q.q[9]), o2 = conv16(Q.q[10]);
            Q.q[8] = vreinterpretq_f32_s32(vcvtq_s32_f32(Q.q[8])), Q.q[9] = vreinterpretq_f32_s32(vcvtq_s32_f32(Q.q[9]));
            Q.q[10] = vreinterpretq_f32_s32(vcvtq_s32_f32(Q.q[10]));
            set_d(13, vreinterpret_f32_s16(o0)), set_d(14, vreinterpret_f32_s16(o1)), set_d(15, vreinterpret_f32_s16(o2));
            put(&o0, 8), put(&o1, 8), put(&o2, 8);
        }
    }
}

// The worker pool: up to 3 threads (the phone: 2 performance + 4 efficiency cores; the render thread is the caller). A call's runs are
// taken by compare-and-swap on one word (generation, run count, next run), so a late worker never takes a run of a later call; the caller
// takes runs too and does them all itself when no worker woke in time - never slower than one thread, bar the wake.
struct SkinPool {
    static constexpr int kMaxJobs = 8;
    SkinJob jobs[kMaxJobs];
    // generation (24 bits) << 40 | runs << 32 | next run: one word, published in one store - with the run count apart, a worker still in the
    // last call's loop could read the new count against the old word and take a run before its call began (found in the harness: 1 in
    // 300k, the run done twice at once)
    std::atomic<uint64_t> state{0};
    std::atomic<uint32_t> done{0};
    std::mutex mu, call_mu;
    std::condition_variable cv;
    uint64_t gen = 0;
    int sleeping = 0;  // (workers in cv.wait; under mu)
    int nthreads = 0;
    bool take_and_run(uint64_t g) {  // one run of generation g; false when none is left
        uint64_t t = state.load(std::memory_order_acquire);
        for (;;) {
            if ((t >> 40) != (g & 0xffffffu) || (uint32_t)t >= ((t >> 32) & 0xffu)) return false;
            if (state.compare_exchange_weak(t, t + 1, std::memory_order_acq_rel)) break;
        }
        skin_chunk(jobs[(uint32_t)t]);
        done.fetch_add(1, std::memory_order_acq_rel);
        return true;
    }
    // Waiting for the next call (2026-12-24, the optimisation pass): a spin only while calls come back to back (a house's pieces: 2026-12-19 timing, 151 a
    // frame, ~1,000 vertices each, 3.4 ms skinning wall - a condition-variable wake per piece). The spin was ~300 us after every run: three helpers at 6 - 7 %
    // of a core each on Race of Ages / Death Egg, a fifth of the game's whole CPU time, almost all of it waiting (2026-12-23: -2.4 mJ of 11.8 a frame without).
    static constexpr double kBurstUs = 60.0;
    std::atomic<bool> burst{false};
    void worker() {
        uint32_t seen = 0;  // (the generation last taken, 24 bits)
        for (;;) {
            uint32_t g = 0;
            bool got = false;
            const uint64_t t0 = guest::fast_ticks();
            const uint64_t hold = burst.load(std::memory_order_relaxed) ? (uint64_t)(kBurstUs * 1000.0 / guest::fast_tick_ns()) : 0;
            for (uint32_t i = 0;; ++i) {
                const uint32_t sg = (uint32_t)(state.load(std::memory_order_acquire) >> 40);
                if (sg != seen) { g = sg, got = true; break; }
                if (!hold || ((i & 63) == 63 && guest::fast_ticks() - t0 > hold)) break;
            }
            if (!got) {
                std::unique_lock<std::mutex> lk(mu);
                ++sleeping;
                cv.wait(lk, [&] { return (uint32_t)(gen & 0xffffffu) != seen; });
                --sleeping;
                g = (uint32_t)(gen & 0xffffffu);
            }
            seen = g;
            while (take_and_run(g)) {}
        }
    }
    SkinPool() {
        const unsigned hc = std::thread::hardware_concurrency();
        nthreads = hc > 1 ? (int)std::min(3u, hc - 1) : 0;
        for (int i = 0; i < nthreads; ++i) std::thread([this] { worker(); }).detach();
    }
    void run(int n) {  // jobs[0..n) filled
        uint64_t g;
        bool wake;
        {
            std::lock_guard<std::mutex> lk(mu);
            g = ++gen;
            done.store(0, std::memory_order_relaxed);
            state.store((g & 0xffffffu) << 40 | (uint64_t)n << 32, std::memory_order_release);
            wake = sleeping > 0;
        }
        if (wake) cv.notify_all();
        while (take_and_run(g)) {}
        for (uint32_t spin = 0; done.load(std::memory_order_acquire) < (uint32_t)n; ++spin)
            if (spin > 2000) std::this_thread::yield();
    }
};
SkinPool& skin_pool() { static SkinPool* p = new SkinPool(); return *p; }  // (never destroyed: its threads are detached)

void skin_vertices(CPUState* c) {
    const uint32_t P = c->r[0];
    const uint32_t R0 = ld32(P), R1 = ld32(P + 4), R4 = ld32(P + 16), R5 = ld32(P + 20);
    const uint32_t r2_0 = ld32(P + 8), r3_0 = ld32(P + 12);
    if (R5 > 3) return fn_006d6850_orig(c);
    // the pre-pass: every vertex's record (4 / 8 / 12 / 16 bytes for codes 4 / 1 / 2 / 3), the count; a code 5-7: the original
    static thread_local std::vector<uint32_t> recs;
    recs.clear();
    uint32_t r2e = r2_0;
    for (;;) {
        const uint32_t code = ld32(r2e) >> 29;
        if (code == 0) break;
        if (code > 4 || recs.size() > 4000000u) return fn_006d6850_orig(c);
        recs.push_back(r2e);
        r2e += code == 4 ? 4u : 4u * (code + 1);
    }
    const uint32_t N = (uint32_t)recs.size(), stride = 16 + 8 * R5;  // (per vertex: 16 stream bytes + 8 per normal; out the same)
    static thread_local std::vector<uint8_t> out;
    out.resize((size_t)N * stride);
    SkinRegs Q0;
    for (int i = 0; i < 16; ++i) Q0.q[i] = vreinterpretq_f32_u64(vld1q_u64(&c->d[2 * i]));
    // d22 = (1.0, 1.0), d23 = 0xffffffff00000000
    Q0.q[11] = vcombine_f32(vdup_n_f32(1.0f), vreinterpret_f32_u64(vdup_n_u64(0xffffffff00000000ull)));
    // runs: one, or K over the pool (a run's registers not written by it come from the run before: runs after the first start from a
    // marker no result can equal - a signalling NaN with an odd payload; a NaN loaded is a float edge case, the original anyway)
    constexpr uint32_t kMark = 0x7fa5c3e1u;
    SkinPool* pool = nullptr;
    int K = 1;
    // (a call on its own finds the helpers asleep: waking three costs more than it saves below kAloneMin vertices - ~10 ns each here, ~6 split)
    static std::atomic<uint64_t> last_call{0};
    const uint64_t t_in = guest::fast_ticks();
    const bool close = (double)(t_in - last_call.load(std::memory_order_relaxed)) * guest::fast_tick_ns() < SkinPool::kBurstUs * 1000.0;
    if (N >= fast_math_skin_par_min && N >= 2 * fast_math_skin_chunk_min && (close || N >= fast_math_skin_alone_min)) {
        pool = &skin_pool();
        pool->burst.store(close, std::memory_order_relaxed);
        K = std::min<int>(std::min<int>(pool->nthreads + 1, SkinPool::kMaxJobs), (int)(N / fast_math_skin_chunk_min));
        if (K < 2 || !pool->call_mu.try_lock()) K = 1;  // (another thread skinning at once: this one alone)
    }
    static thread_local SkinJob solo;
    SkinJob* J = K > 1 ? pool->jobs : &solo;
    for (int k = 0; k < K; ++k) {
        const uint32_t v0 = (uint32_t)((uint64_t)N * k / K), v1 = (uint32_t)((uint64_t)N * (k + 1) / K);
        SkinJob& j = J[k];
        if (k == 0) j.Q = Q0;
        else {
            for (int i = 0; i < 16; ++i) j.Q.q[i] = vreinterpretq_f32_u32(vdupq_n_u32(kMark));
            j.Q.q[11] = Q0.q[11];
        }
        j.r2 = v0 < N ? recs[v0] : r2e, j.r3 = r3_0 + v0 * stride, j.R4 = R4, j.R5 = R5, j.n = v1 - v0;
        j.dst = out.data() + (size_t)v0 * stride, j.bad = vdupq_n_u32(0), j.qc = false, j.fallback = false;
    }
    if (K > 1) pool->run(K), pool->call_mu.unlock();
    else skin_chunk(J[0]);
    uint32x4_t bad = vdupq_n_u32(0);
    bool qc = false, fb = false;
    for (int k = 0; k < K; ++k) bad = vorrq_u32(bad, J[k].bad), qc = qc || J[k].qc, fb = fb || J[k].fallback;
    if (fb) return fn_006d6850_orig(c);
    SkinRegs Q = J[K - 1].Q;
    for (int k = K - 2; k >= 0; --k)  // lanes the later runs left unwritten
        for (int i = 0; i < 16; ++i) {
            const uint32x4_t m = vceqq_u32(vreinterpretq_u32_f32(Q.q[i]), vdupq_n_u32(kMark));
            Q.q[i] = vbslq_f32(m, J[k].Q.q[i], Q.q[i]);
        }
    const uint32_t r2 = r2e, r3 = r3_0 + N * stride;
    if (nfv_any(bad)) return fn_006d6850_orig(c);
    // commit: the stack (push {r4-r12, lr}; vpush d8-d15 at the 32-byte aligned sp), the output, the registers
    const uint32_t sp0 = c->r[13], sl = sp0 - 40, al = sl & ~0x1fu;
    for (int i = 0; i < 9; ++i) std::memcpy(g_guest_mem + sl + 4 * i, &c->r[4 + i], 4);
    std::memcpy(g_guest_mem + sl + 36, &c->r[14], 4);
    std::memcpy(g_guest_mem + al - 64, &c->d[8], 64);
    if (!out.empty()) std::memcpy(g_guest_mem + R1, out.data(), out.size());
    for (int i = 0; i < 16; ++i) {
        if (i >= 4 && i <= 7) continue;  // d8-d15: restored (vldmia sp)
        vst1q_u64(&c->d[2 * i], vreinterpretq_u64_f32(Q.q[i]));
    }
    last_call.store(guest::fast_ticks(), std::memory_order_relaxed);
    c->r[0] = R0, c->r[1] = R1 + (uint32_t)out.size(), c->r[2] = r2, c->r[3] = r3;
    if (qc) c->fpscr |= 1u << 27;
    c->r[15] = c->r[14];
    FM_HIT();
}

// SlRuntimePrimRenderBuffer's batch reset (0x72c1e0): every batch of particles / HUD quads drawn is cleared at the frame's end, ten smart pointers each through
// about 25 calls (16 % of the drawing thread on the Mac bench, Race of Ages, 2026-12-24). The same writes; a pointer that is set loses one reference as
// SlInterlockedS32::Decrement does it (compare and swap), and the last reference goes through the game's own Release.
inline void drop_ref(CPUState* c, uint32_t slot, void (*release)(CPUState*)) {
    const uint32_t p = ld32(slot);
    if (!p) return;
    uint32_t* n = reinterpret_cast<uint32_t*>(g_guest_mem + p + 4);
    uint32_t v = __atomic_load_n(n, __ATOMIC_SEQ_CST);
    while (v != 1)
        if (__atomic_compare_exchange_n(n, &v, v - 1, true, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) break;
    if (v == 1) c->r[0] = p, c->r[14] = 0x72c26c, release(c);
    st32(slot, 0);
}
void prim_batch_reset(CPUState* c) {
    const uint32_t b = c->r[0], lr = c->r[14];
    st32(b, 3);
    for (uint32_t o = 4; o <= 0x14; o += 4) st32(b + o, 0);
    drop_ref(c, b + 0x1c, fn_0036b35c);                                             // material
    drop_ref(c, b + 0x20, fn_00369c0c);                                             // vertex declaration
    for (uint32_t o = 0x24; o < 0x44; o += 4) drop_ref(c, b + o, fn_00369f34);      // vertex streams
    drop_ref(c, b + 0x44, fn_0036a124);                                             // index stream
    st32(b + 0x48, 0), st32(b + 0x4c, 0), st32(b + 0x50, 0xffffffffu);
    c->r[14] = lr, c->r[15] = lr;
    FM_HIT();
}


// ---- the water thread (owner, 2026-12-25: "yes, do both"; analysis/heat_rouge_2026-12-25.md: 13 - 18 % of the CPU's energy) ----
// Whole functions with their helpers folded in. ARMv7's vector unit flushes denormals and gives one default NaN: the host does the same with FPCR.FZ | DN, so no
// case needs the original. State kept: memory above the stack and the registers a callee must preserve (both are compiled C++: the rest is dead at the return).
struct ArmVectorMode {
    uint64_t was;
    static uint64_t get() { uint64_t v; __asm__ volatile("mrs %0, fpcr" : "=r"(v)); return v; }
    static void set(uint64_t v) { __asm__ volatile("msr fpcr, %0" : : "r"(v) : "memory"); }  // ("memory": loads, stores and so the maths between them stay inside)
    ArmVectorMode() : was(get()) { set(was | (1ull << 24) | (1ull << 25)); }
    ~ArmVectorMode() { set(was); }
};
inline float32x4_t ldf(uint32_t a) { return f(ld4(a)); }
inline float32x4_t mla(float32x4_t acc, float32x4_t a, float32x4_t b) { return vaddq_f32(acc, vmulq_f32(a, b)); }  // VMLA: the product rounded, then the sum
inline float32x4_t rsqrts7(float32x4_t x, float32x4_t y) {  // VRSQRTS: (3 - x y) / 2, each step rounded; 1.5 for zero x infinity
    const uint32x4_t inf = vdupq_n_u32(0x7f800000u);
    const uint32x4_t special = vorrq_u32(vandq_u32(vceqzq_f32(x), vceqq_u32(u(vabsq_f32(y)), inf)), vandq_u32(vceqzq_f32(y), vceqq_u32(u(vabsq_f32(x)), inf)));
    return vbslq_f32(special, vdupq_n_f32(1.5f), vmulq_f32(vsubq_f32(vdupq_n_f32(3.0f), vmulq_f32(x, y)), vdupq_n_f32(0.5f)));
}
inline float32x4_t rsqrt7(float32x4_t v) {  // the engine's 1 / sqrt: the estimate and two Newton steps
    float32x4_t e = vrsqrteq_f32(v);
    e = vmulq_f32(e, rsqrts7(vmulq_f32(e, e), v));
    return vmulq_f32(e, rsqrts7(vmulq_f32(e, e), v));
}
// Constants reached through the game's own address table (loaded and relocated: read each call)
inline float32x4_t got_f(uint32_t slot) { return ldf(ld32(slot)); }

// Water13SurfaceWaves::Splash::Apply(SimulationJobData const&) const (0x410220): r0 = the splash (four waves, one a lane), r1 = the job: +0x10 points,
// +0x14 their places, +0x18 the results, added to. Each point: phase = (x, z) . direction x + ; sine / cosine from the 256-entry table; (sine + 1) to the wave's power.
void water_splash_apply(CPUState* c) {
    const uint32_t t = c->r[0], job = c->r[1], n = ld32(job + 0x10);
    if (n) {
        const ArmVectorMode mode;
        const uint32_t in = ld32(job + 0x14), out = ld32(job + 0x18);
        const float32x4_t one = got_f(0x945bec), turn = vdupq_n_f32(40.743664f);  // 256 / 2 pi (0x4222f983)
        const uint32_t table = ld32(0x9451bc);
        const float32x4_t k10 = ldf(t + 0x10), k30 = ldf(t + 0x30), k40 = ldf(t + 0x40), k50 = ldf(t + 0x50), k60 = ldf(t + 0x60), k70 = ldf(t + 0x70), k80 = ldf(t + 0x80),
                          k90 = ldf(t + 0x90), kd0 = ldf(t + 0xd0), ke0 = ldf(t + 0xe0);
        const uint32x4_t m1 = ld4(t + 0xa0), m3 = ld4(t + 0xb0), m7 = ld4(t + 0xc0);
        for (uint32_t i = 0; i < n; ++i) {
            const float32x4_t p = ldf(in + 16 * i);
            const float32x4_t c0 = vmulq_laneq_f32(k10, p, 1), b0 = vmulq_laneq_f32(k30, p, 1);
            float32x4_t ph = vaddq_f32(vmulq_laneq_f32(k60, p, 0), vmulq_laneq_f32(k70, p, 2));
            ph = mla(k80, ph, k90);
            uint32_t ix[4];
            vst1q_u32(ix, vshlq_n_u32(vandq_u32(vreinterpretq_u32_s32(vcvtq_s32_f32(vmulq_f32(ph, turn))), vdupq_n_u32(0xff)), 3));
            const uint8_t* tb = g_guest_mem + table;  // (cosine, sine) pairs
            const uint32x4_t e01 = vcombine_u32(vld1_u32(reinterpret_cast<const uint32_t*>(tb + ix[0])), vld1_u32(reinterpret_cast<const uint32_t*>(tb + ix[1])));
            const uint32x4_t e23 = vcombine_u32(vld1_u32(reinterpret_cast<const uint32_t*>(tb + ix[2])), vld1_u32(reinterpret_cast<const uint32_t*>(tb + ix[3])));
            const float32x4_t cs = f(vuzp1q_u32(e01, e23)), sn = f(vuzp2q_u32(e01, e23));
            const float32x4_t s1 = vaddq_f32(sn, one), s2 = vmulq_f32(s1, s1), s3 = vmulq_f32(s2, s1), s7 = vmulq_f32(vmulq_f32(s2, s2), s3);
            float32x4_t pw = vbslq_f32(m1, s1, one);
            pw = vbslq_f32(m3, s3, pw);
            pw = vbslq_f32(m7, s7, pw);
            const float32x4_t up = vmulq_f32(vmulq_f32(pw, s1), ke0), side = vmulq_f32(vmulq_f32(pw, kd0), cs), slope = vmulq_f32(pw, cs);
            const float32x4_t r = vpaddq_f32(vpaddq_f32(vmulq_f32(side, k40), vmulq_f32(c0, up)), vpaddq_f32(vmulq_f32(side, k50), vmulq_f32(b0, slope)));
            st4(out + 16 * i, u(vaddq_f32(ldf(out + 16 * i), r)));
        }
    }
    c->r[15] = c->r[14];
    FM_HIT();
}

inline float32x4_t cross7(float32x4_t a, float32x4_t b) {  // SetCross's x, y, z (the fourth lane is not used here)
    const float32x4_t a1 = __builtin_shufflevector(a, a, 1, 2, 0, 3), a2 = __builtin_shufflevector(a, a, 2, 0, 1, 3);
    const float32x4_t b1 = __builtin_shufflevector(b, b, 1, 2, 0, 3), b2 = __builtin_shufflevector(b, b, 2, 0, 1, 3);
    return vsubq_f32(vmulq_f32(a1, b2), vmulq_f32(a2, b1));
}
inline float32x4_t xyzw(float32x4_t v, float32x4_t w) { return vcopyq_laneq_f32(v, 3, w, 3); }

// WaterTrailSegment::BuildMesh(points&, vertices&, indices&, float*, u16*) (0x412c38): the boats' wake. The two arrays it keeps on its stack (this + 0xf34, + 0xf38) stay
// there: the wave sources called in the middle (virtual) fill the second.
void water_trail_build_mesh(CPUState* c) {
    const uint32_t t = c->r[0], pnv = c->r[1], pbase = c->r[2], pni = c->r[3], sp0 = c->r[13], lr = c->r[14];
    const uint32_t n = ld32(t + 0xf30);
    if (12 * n - 0x24 + ld32(pni) > 0x2ff3 || ld32(pnv) + n >= 0xc00) { c->r[15] = lr; FM_HIT(); return; }
    uint32_t verts = ld32(sp0) + (ld32(pnv) << 6);
    const uint32_t idx = ld32(sp0 + 4);
    uint32_t sp = sp0 - 84 - 0x64 - 0x1a0 - 0x318;
    const uint32_t P = (sp + 15) & ~15u;
    sp -= 0x318;
    const uint32_t N = (sp + 15) & ~15u;
    st32(t + 0xf34, P), st32(t + 0xf38, N);
    std::memset(g_guest_mem + N, 0, 0x300);
    const uint32_t centre = t + 0xf20;
    // (x, y, z, w) masks: 0x10 << component
    const uint32_t masks = ld32(0x944024);
    {
        const ArmVectorMode mode;
        const float32x4_t A = got_f(0x945e44), B = got_f(0x946b88), C = got_f(0x944ec4), D = got_f(0x945bec);
        for (uint32_t i = 0; i < n; i += 3) {
            const uint32_t o = t + 0x920 + 16 * i;
            const float32x4_t a = ldf(o), b = ldf(o + 16), d = ldf(o + 32);
            const float32x4_t s = vdupq_laneq_f32(vminq_f32(mla(A, B, vsubq_f32(C, vdupq_laneq_f32(ldf(t + 0x30 + 16 * i), 3))), D), 0);
            st4(P + 16 * i, u(mla(b, vsubq_f32(a, b), s)));
            st4(P + 16 * i + 16, u(b));
            st4(P + 16 * i + 32, u(mla(b, vsubq_f32(d, b), s)));
        }
        const float32x4_t p0 = ldf(P), p2 = ldf(P + 32), q0 = ldf(P + 16 * n - 48), q2 = ldf(P + 16 * n - 16);
        const uint32x4_t my = ld4(masks + 0x20), mw = ld4(masks + 0x80);
        const float32x4_t lo = f(vbicq_u32(u(vminq_f32(vminq_f32(vminq_f32(p0, p2), q0), q2)), my));
        const float32x4_t hi = f(vbicq_u32(u(vmaxq_f32(vmaxq_f32(vmaxq_f32(p0, p2), q0), q2)), my));
        const float32x4_t half = got_f(0x945474);
        const float32x4_t mid = mla(vmulq_f32(lo, half), hi, half), h2 = vmulq_f32(hi, hi);
        const float32x4_t rr = vdupq_laneq_f32(vaddq_f32(vpaddq_f32(h2, h2), vextq_f32(h2, h2, 2)), 0);
        st4(centre, vbslq_u32(mw, u(rr), u(mid)));
    }
    uint32_t src = ld32(ld32(ld32(ld32(t + 0xf40) + 0xac) + 0x40) + 0x70);
    if (src) {
        c->r[13] = sp;
        for (; src; src = ld32(src + 8)) {
            c->r[0] = src, c->r[1] = centre, c->r[2] = centre, c->r[14] = 0x412f58;
            guest_call(c, ld32(ld32(src) + 0x14));
            if (c->r[15] != 0x412f58) guest_bad_return(c, 0x412f58, 0x412f54);
        }
        c->r[13] = sp0;
    }
    uint32_t ni = ld32(pni), base = ld32(pbase);
    for (uint32_t k = n - 3; k; k -= 3) {
        static const uint8_t kQuad[12] = {4, 1, 0, 4, 2, 1, 4, 0, 3, 4, 5, 2};
        for (int j = 0; j < 12; ++j) st16(idx + 2 * (ni + j), (uint16_t)(base + kQuad[j]));
        ni += 12, base += 3;
    }
    st32(pni, ni), st32(pbase, base + 3), st32(pnv, ld32(pnv) + n);
    {
        const ArmVectorMode mode;
        const float32x4_t one = got_f(0x945bec), kx = vdupq_laneq_f32(got_f(0x944108), 0), lift = vdupq_n_f32(0.05f);
        const uint32x4_t keep = ld4(masks + 0x50);
        const float32x4_t A = got_f(0x945e44), B = got_f(0x946b88), C = got_f(0x944ec4);
        const uint32_t M = ld32(t + 0xf40) + 0x20;
        const float32x4_t m0 = ldf(M), m1 = ldf(M + 16), m2 = ldf(M + 32), m3 = ldf(M + 48);
        for (uint32_t i = 0; i < n; ++i, verts += 0x40) {
            const uint32_t o = t + 16 * i;
            const float32x4_t v = ldf(o + 0x20), mid = ldf(t + 0x30 + 48 * (i / 3)), up = ldf(o + 0x320), along = ldf(o + 0x620), w = ldf(N + 16 * i);
            const float32x4_t s = vdupq_laneq_f32(vminq_f32(mla(A, B, vsubq_f32(C, vdupq_laneq_f32(v, 3))), one), 0);
            const float32x4_t at = mla(mid, vsubq_f32(v, mid), s);
            const float32x4_t inv = rsqrt7(mla(one, w, w));
            const float32x4_t g = vmulq_f32(f(vbslq_u32(keep, u(w), u(one))), __builtin_shufflevector(inv, inv, 0, 0, 2, 2));
            const float32x4_t t1 = __builtin_shufflevector(kx, g, 0, 4, 5, 0), t2 = __builtin_shufflevector(kx, g, 7, 6, 0, 0);  // (k, g.x, g.y, k), (g.w, g.z, k, k)
            const float32x4_t nrm = cross7(t1, t2);
            float32x4_t side = cross7(along, up);
            {   // Normalize3
                const float32x4_t q = vmulq_f32(side, side);
                const float32x4_t d = vdupq_laneq_f32(vaddq_f32(vpaddq_f32(q, q), vextq_f32(q, q, 2)), 0);
                side = vmulq_f32(side, f(vbicq_u32(u(rsqrt7(d)), vceqzq_f32(d))));
            }
            // rows of (side, up, along) x the segment's matrix, the fourth components cleared
            auto row = [&](float32x4_t r) {
                r = vsetq_lane_f32(0.0f, r, 3);
                float32x4_t a = vmulq_laneq_f32(m0, r, 0);
                a = vaddq_f32(a, vmulq_laneq_f32(m1, r, 1)), a = vaddq_f32(a, vmulq_laneq_f32(m2, r, 2));
                return vaddq_f32(a, vmulq_laneq_f32(m3, r, 3));
            };
            const float32x4_t r0 = row(side), r1 = row(up), r2 = row(along);
            auto turn = [&](float32x4_t d) {
                const float32x4_t a = vaddq_f32(vmulq_laneq_f32(r0, d, 0), vmulq_laneq_f32(r1, d, 1));
                return vaddq_f32(a, vmulq_laneq_f32(r2, d, 2));
            };
            const float32x4_t tan = turn(t1), nor = turn(nrm);
            const float32x4_t pos = mla(at, vaddq_f32(vdupq_laneq_f32(w, 1), lift), up);
            float32x4_t wp = vaddq_f32(m3, vmulq_laneq_f32(m0, pos, 0));
            wp = vaddq_f32(wp, vmulq_laneq_f32(m1, pos, 1)), wp = vaddq_f32(wp, vmulq_laneq_f32(m2, pos, 2));
            st4(verts, u(xyzw(wp, at))), st4(verts + 16, u(xyzw(nor, up))), st4(verts + 32, u(xyzw(tan, along))), st4(verts + 48, ld4(o + 0xc20));
        }
    }
    c->r[15] = lr;
    FM_HIT();
}
}  // namespace
#endif

extern "C" void fast_math_install(void) {
#if defined(__aarch64__)
    override_fn_0072c1e0 = prim_batch_reset;
    override_fn_00410220 = water_splash_apply;
    override_fn_00412c38 = water_trail_build_mesh;
    override_fn_003736f8 = set_mul;
    override_fn_0038e820 = normalize3;
    override_fn_0040875c = vector_lerp;
    override_fn_003f3d6c = length3;
    override_fn_003b8708 = length_inverse3;
    override_fn_00409e70 = set_sqrt_inverse4;
    override_fn_0038ff2c = set_cross;
    override_fn_0039a638 = update_cull_sphere;
    override_fn_00409ea8 = dot4;
    override_fn_003a1314 = transform_direction;
    override_fn_0038deb8 = transform_position;
    override_fn_00409e38 = set_xyz0;
    override_fn_00409e54 = set_xyzw;
    override_fn_0040a12c = normalize_with_length4;
    override_fn_0038b438 = normalize_with_length3;
    override_fn_006d6850 = skin_vertices;
#endif
}
