// prim_batch_reset (runtime/fast_math.cpp) against the game's own 0x72c1e0: random batches (pointers empty, shared, last reference), all memory above the
// stack, the preserved registers and every call made on a last reference compared. Build as fast_math_test.cpp.
#include "fast_math.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
extern "C" {
#include "lifted_decls.h"
uint8_t* g_guest_mem;
GUEST_TLS uint32_t t_excl_addr, t_excl_armed;
GUEST_TLS uint64_t t_excl_val;
static std::vector<uint32_t> g_calls;
void guest_call(CPUState* c, uint32_t a) { g_calls.insert(g_calls.end(), {a, c->r[1]}); c->r[15] = c->r[14]; }
void guest_import_call(CPUState* c, uint32_t i) { g_calls.insert(g_calls.end(), {0xfffu, i}); c->r[0] = 0; c->r[15] = c->r[14]; }
void guest_bad_return(CPUState*, uint32_t a, uint32_t) { std::printf("bad return %x\n", a); std::abort(); }
void guest_trap(CPUState*, uint32_t a, const char* m) { std::printf("trap %x %s\n", a, m); std::abort(); }
}
static uint64_t st = 0x9E3779B97F4A7C15ull;
static uint32_t rnd() { st ^= st << 13; st ^= st >> 7; st ^= st << 17; return (uint32_t)(st >> 11); }
int main(int argc, char** argv) {
    const uint32_t MEM = 16u << 20, LO = 0x4000, HI = 0x9000;
    g_guest_mem = (uint8_t*)std::calloc(MEM, 1);
    fast_math_install();
    const long N = argc > 1 ? std::atol(argv[1]) : 300000;
    std::vector<uint8_t> m0(HI - LO), m1(HI - LO);
    long bad = 0, last = 0;
    for (long i = 0; i < N; ++i) {
        for (uint32_t a = LO; a < HI; a += 4) st32(a, 0);
        const uint32_t b = LO + 0x40;
        for (uint32_t o = 0; o < 0x60; o += 4) st32(b + o, rnd());
        for (uint32_t k = 0; k < 12; ++k) { st32(0x5000 + 0x200 * k + 4, rnd() % 3 ? 2 + rnd() % 5 : rnd() % 8 ? 1 : 0); }  // objects and their counts
        for (uint32_t o = 0x1c; o <= 0x44; o += 4) {
            uint32_t p = rnd() % 2 ? 0x5000 + 0x200 * (rnd() % 12) : 0;
            st32(b + o, p);
        }
        std::memcpy(m0.data(), g_guest_mem + LO, HI - LO);
        CPUState c{};
        for (int r = 0; r < 13; ++r) c.r[r] = rnd();
        c.r[0] = b, c.r[13] = 0x3f00, c.r[14] = 0x400000;
        CPUState x = c, y = c;
        g_calls.clear(), fn_0072c1e0_orig(&x);
        const auto cx = g_calls;
        std::memcpy(m1.data(), g_guest_mem + LO, HI - LO), std::memcpy(g_guest_mem + LO, m0.data(), HI - LO);
        g_calls.clear(), override_fn_0072c1e0(&y);
        last += !cx.empty();
        bool ok = cx == g_calls && !std::memcmp(m1.data(), g_guest_mem + LO, HI - LO) && x.r[15] == y.r[15] && x.r[13] == y.r[13];
        for (int r = 4; r < 12; ++r) ok = ok && x.r[r] == y.r[r];
        for (int d = 8; d < 16; ++d) ok = ok && x.d[d] == y.d[d];
        if (!ok && bad++ < 3) std::printf("DIFFERENT at case %ld (calls %zu / %zu)\n", i, cx.size(), g_calls.size());
    }
    std::printf("prim_batch_reset: %ld cases (%ld with a last reference), %ld differences\n", N, last, bad);
    return bad != 0;
}
