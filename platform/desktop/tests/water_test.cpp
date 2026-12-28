// The water thread's two hand-written functions (runtime/fast_math.cpp water_splash_apply 0x410220, water_trail_build_mesh 0x412c38) against the recompiled originals:
// random splashes / wakes with edge values (denormal, NaN, infinite); all memory above the stack, the preserved registers and the calls into the wave sources compared.
// Needs original/lib (the code's literals). usage: water_test [cases] [seed]; "water_test bench": time a call.
#include "fast_math.h"
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
extern "C" {
#include "lifted_decls.h"
uint8_t* g_guest_mem;
GUEST_TLS uint32_t t_excl_addr, t_excl_armed;
GUEST_TLS uint64_t t_excl_val;
}
static uint64_t st = 0x9E3779B97F4A7C15ull;
static uint32_t rnd() { st ^= st << 13; st ^= st >> 7; st ^= st << 17; return (uint32_t)(st >> 11); }
static float frand(float lo, float hi) { return lo + (hi - lo) * (rnd() / 4294967296.0f); }
static uint32_t bits(float v) { uint32_t b; std::memcpy(&b, &v, 4); return b; }
static int g_edge = 0;  // edge values, one in g_edge (0: none)
static uint32_t val(float lo, float hi) {
    if (g_edge && rnd() % g_edge == 0) {
        const uint32_t s = (rnd() & 1) << 31;
        switch (rnd() % 6) {
            case 0: return s | (rnd() & 0x7fffff);
            case 1: return s | 0x7f800000;
            case 2: return s | 0x7fc00000 | (rnd() & 0xffff);
            case 3: return s;
            case 4: return s | 0x00800000 | (rnd() & 0x7fffff);
            default: return s | 0x7e000000 | (rnd() & 0xffffff);
        }
    }
    return bits(frand(lo, hi));
}
static const uint32_t LO = 0x20000000 >> 4, HI = LO + 0x20000;  // compared memory
static uint32_t g_seed;
static std::vector<uint32_t> g_calls;
static bool g_bench = false;
extern "C" {
void guest_call(CPUState* c, uint32_t a) {  // a wave source: fills the wake's heights (this + 0xf38) from the case's seed
    if (c->r[14] == 0x412cec) { std::memset(g_guest_mem + c->r[0], (int)c->r[1], c->r[2]); c->r[15] = c->r[14]; return; }  // (the original's memset)
    if (!g_bench) g_calls.insert(g_calls.end(), {a, c->r[0], c->r[1]});
    const uint32_t trail = c->r[1] - 0xf20, n = ld32(trail + 0xf30), h = ld32(trail + 0xf38);
    if (h % 16 || c->r[13] > h) { std::printf("bad stack in the call: sp %x arrays %x n %u trail %x from %x\n", c->r[13], h, n, trail, c->r[14]); std::abort(); }
    uint32_t x = g_seed ^ a ^ c->r[0];
    for (uint32_t i = 0; i < 4 * n; ++i) {
        x = x * 1664525 + 1013904223;
        float v; const uint32_t b = ld32(h + 4 * i); std::memcpy(&v, &b, 4);
        v += ((int32_t)x / 2147483648.0f) * ((i & 3) == 1 ? 1.5f : 0.6f);
        st32(h + 4 * i, g_edge && (x >> 8) % 97 == 0 ? x : bits(v));
    }
    for (int r = 0; r < 4; ++r) c->r[r] = 0xdead0000 + r;  // what a callee may destroy
    c->r[12] = 0xdead000c;
    for (int d = 16; d < 32; ++d) c->d[d] = 0xdeadbeefdeadbeefull;
    for (int d = 0; d < 8; ++d) c->d[d] = 0xdeadbeefdeadbeefull;
    c->r[15] = c->r[14];
}
void guest_import_call(CPUState* c, uint32_t) { std::memset(g_guest_mem + c->r[0], (int)c->r[1], c->r[2]); c->r[15] = c->r[14]; }  // (memset, the only one used)
void guest_bad_return(CPUState*, uint32_t a, uint32_t) { std::printf("bad return %x\n", a); std::abort(); }
void guest_trap(CPUState*, uint32_t a, const char* m) { std::printf("trap %x %s\n", a, m); std::abort(); }
}
static void fill(uint32_t a, uint32_t end, float lo, float hi) { for (; a < end; a += 4) st32(a, val(lo, hi)); }
static void splash_case(CPUState& c, uint32_t n) {
    const uint32_t t = LO + 0x100, job = LO + 0x40, in = LO + 0x1000, out = LO + 0x4000;
    fill(t, t + 0xf0, -2.0f, 2.0f);
    fill(t + 0x80, t + 0xa0, -30.0f, 30.0f);
    for (uint32_t a = t + 0xa0; a < t + 0xd0; a += 4) st32(a, rnd() & 1 ? 0xffffffffu : 0);
    fill(in, in + 16 * n, -80.0f, 80.0f), fill(out, out + 16 * n, -3.0f, 3.0f);
    st32(job + 0x10, n), st32(job + 0x14, in), st32(job + 0x18, rnd() % 16 ? out : in);
    c.r[0] = t, c.r[1] = job;
}
static void trail_case(CPUState& c, uint32_t n) {
    const uint32_t t = LO + 0x100, sim = LO + 0x1800, x1 = LO + 0x1a00, x2 = LO + 0x1b00, src = LO + 0x1c00, vt = LO + 0x1f00, cnt = LO + 0x1f80, idx = LO + 0x2000, v = LO + 0xa000;
    fill(t, t + 0xf20, -40.0f, 40.0f);
    fill(t + 0x320, t + 0xc20, -1.0f, 1.0f);
    for (uint32_t i = 0; i < 48; ++i) st32(t + 0x2c + 16 * i, val(0.0f, 1.2f));
    st32(t + 0xf30, n), st32(t + 0xf34, 0), st32(t + 0xf38, 0), st32(t + 0xf40, sim);
    fill(sim + 0x20, sim + 0x60, -1.0f, 1.0f), fill(sim + 0x50, sim + 0x5c, -90.0f, 90.0f);
    st32(sim + 0xac, x1), st32(x1 + 0x40, x2);
    const uint32_t k = rnd() % 4;
    st32(x2 + 0x70, k ? src : 0);
    for (uint32_t i = 0; i < k; ++i) st32(src + 0x40 * i, vt), st32(src + 0x40 * i + 8, i + 1 < k ? src + 0x40 * (i + 1) : 0);
    st32(vt + 0x14, 0x500000);
    const bool full = rnd() % 20 == 0;
    st32(cnt, full ? 0xbf0 + rnd() % 32 : rnd() % 0x100), st32(cnt + 4, rnd() % 0x4000), st32(cnt + 8, rnd() % 40 == 0 ? 0x2f00 + rnd() % 0x200 : rnd() % 0x800);
    c.r[0] = t, c.r[1] = cnt, c.r[2] = cnt + 4, c.r[3] = cnt + 8;
    st32(c.r[13], v - (full ? 0xbf0 * 64 - 0x4000 : 0)), st32(c.r[13] + 4, idx);
}
int main(int argc, char** argv) {
    g_guest_mem = (uint8_t*)std::calloc(HI + 0x100000, 1);
    FILE* lib = std::fopen("original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so", "rb");
    if (!lib || std::fread(g_guest_mem + 0x10000, 1, 0x8a0000, lib) < 0x500000) { std::printf("needs original/lib (run from the repo)\n"); return 2; }
    std::fclose(lib);
    // the tables the loader / the game's start would have made: slots, constants, masks, sines
    const uint32_t slots[][2] = {{0x945bec, 0x837f60}, {0x944ec4, 0x9e0980}, {0x945e44, 0x9e0930}, {0x946b88, 0x9e0940}, {0x945474, 0x837f30}, {0x944024, 0x8b2030}, {0x944108, 0x837f70}, {0x9451bc, 0x9e0a08}};
    for (auto& s : slots) st32(s[0], s[1]);
    const uint32_t m = 0xffffffffu, masks[24] = {0, 0, 0, 0, m, 0, 0, 0, 0, m, 0, 0, 0, 0, 0, 0, 0, 0, m, 0, m, m, 0, 0};
    for (int i = 0; i < 24; ++i) st32(0x8b2030 + 4 * i, masks[i]);
    for (int i = 0; i < 4; ++i) st32(0x8b2030 + 0x80 + 4 * i, i == 3 ? m : 0), st32(0x9e0980 + 4 * i, bits(1.0f)), st32(0x9e0930 + 4 * i, bits(0.1f)), st32(0x9e0940 + 4 * i, bits(1.7f));
    for (int i = 0; i < 256; ++i) st32(0x9e0a08 + 8 * i, bits((float)std::cos(i * 6.283185307 / 256))), st32(0x9e0a08 + 8 * i + 4, bits((float)std::sin(i * 6.283185307 / 256)));
    fast_math_install();
    struct T { const char* name; void (*orig)(CPUState*); void (*fast)(CPUState*); } tests[] = {{"Splash::Apply", fn_00410220_orig, override_fn_00410220}, {"BuildMesh", fn_00412c38_orig, override_fn_00412c38}};
    const uint32_t kStack = HI + 0x80000;
    if (argc > 1 && !std::strcmp(argv[1], "bench")) {
        g_bench = true;
        for (int k = 0; k < 2; ++k)
            for (int w = 0; w < 2; ++w) {
                CPUState c{};
                c.r[13] = kStack, c.r[14] = 0x400000;
                k ? trail_case(c, 48) : splash_case(c, 48);
                if (k) st32(ld32(ld32(LO + 0x1800 + 0xac) + 0x40) + 0x70, 0), st32(c.r[1], 0);
                const uint32_t a = ld32(c.r[1]), b = k ? ld32(c.r[2]) : 0, d = k ? ld32(c.r[3]) : 0;
                const auto t0 = std::chrono::steady_clock::now();
                for (int i = 0; i < 100000; ++i) {
                    CPUState x = c;
                    if (k) st32(c.r[1], a), st32(c.r[2], b), st32(c.r[3], d & 0x7ff);
                    (w ? tests[k].fast : tests[k].orig)(&x);
                }
                std::printf("%s %s: %.0f ns for 48 points\n", tests[k].name, w ? "by hand" : "original", std::chrono::duration<double, std::nano>(std::chrono::steady_clock::now() - t0).count() / 100000);
            }
        return 0;
    }
    const long cases = argc > 1 ? std::atol(argv[1]) : 200000;
    if (argc > 2) st ^= std::strtoull(argv[2], nullptr, 10) * 0x2545F4914F6CDD1Dull;
    std::vector<uint8_t> m0(HI - LO), m1(HI - LO);
    int fails = 0;
    for (int k = 0; k < 2; ++k) {
        long bad = 0, early = 0, called = 0;
        for (long i = 0; i < cases; ++i) {
            g_edge = i % 3 == 0 ? 0 : i % 3 == 1 ? 200 : 12, g_seed = rnd();
            CPUState c{};
            for (int r = 0; r < 13; ++r) c.r[r] = rnd();
            for (int d = 0; d < 32; ++d) c.d[d] = (uint64_t)rnd() << 32 | rnd();
            c.r[13] = kStack + 8 * (rnd() % 64), c.r[14] = 0x400000;
            k ? trail_case(c, 3 * (1 + rnd() % 16)) : splash_case(c, rnd() % 49);
            std::memcpy(m0.data(), g_guest_mem + LO, HI - LO);
            CPUState x = c, y = c;
            g_calls.clear(), tests[k].orig(&x);
            const auto cx = g_calls;
            called += !cx.empty();
            std::memcpy(m1.data(), g_guest_mem + LO, HI - LO), std::memcpy(g_guest_mem + LO, m0.data(), HI - LO);
            early += k && !std::memcmp(m0.data(), m1.data(), HI - LO);
            g_calls.clear(), tests[k].fast(&y);
            bool ok = cx == g_calls && x.r[15] == y.r[15] && x.r[13] == y.r[13] && x.fpscr == y.fpscr;
            for (int r = 4; r < 12; ++r) ok = ok && x.r[r] == y.r[r];
            for (int d = 8; d < 16; ++d) ok = ok && x.d[d] == y.d[d];
            const bool same = !std::memcmp(m1.data(), g_guest_mem + LO, HI - LO);
            if ((!ok || !same) && bad++ < 4) {
                std::printf("  %s DIFFERENT at case %ld (edge %d)%s:", tests[k].name, i, g_edge, ok ? "" : " registers / calls");
                int q = 0;
                for (uint32_t a = 0; a < HI - LO && q < 6; a += 4)
                    if (std::memcmp(&m1[a], g_guest_mem + LO + a, 4)) { uint32_t o; std::memcpy(&o, &m1[a], 4); std::printf(" +%x %08x/%08x", a, o, ld32(LO + a)), ++q; }
                std::printf("\n");
            }
        }
        std::printf("%s: %ld cases, %ld differences (%ld turned away at the start, %ld with wave sources)\n", tests[k].name, cases, bad, early, called);
        fails += bad != 0;
    }
    return fails;
}
