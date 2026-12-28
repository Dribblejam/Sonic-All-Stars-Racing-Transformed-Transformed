// Hand-written SIMD replacements (runtime/fast_math.cpp) against the recompiled originals: 2M cases each, realistic values
// plus edge cases; counts how often the hand-written path ran (it must not be only the fallback). Build (macOS arm64):
//   python tools/equiv.py --out OUT <any address>   (for OUT/gen and OUT/obj/liblifted.a), then
//   clang++ -std=c++17 -O2 -ffp-contract=off -fno-strict-aliasing -DFAST_MATH_TEST -Iruntime -IOUT/gen
//       platform/desktop/tests/fast_math_test.cpp runtime/fast_math.cpp OUT/obj/liblifted.a -o fast_math_test
// 2026-11-11: 0 mismatches; fast path 18% / 81% / 71% of cases; a mutant (two output rows swapped) fails.
// hand-written replacements (runtime/fast_math.cpp) vs the recompiled originals, realistic inputs + edge cases
#include "fast_math.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
extern "C" {
#include "lifted_decls.h"
uint8_t* g_guest_mem;
GUEST_TLS uint32_t t_excl_addr, t_excl_armed;
GUEST_TLS uint64_t t_excl_val;
extern unsigned long fast_math_fast_hits;
extern unsigned fast_math_skin_par_min, fast_math_skin_chunk_min, fast_math_skin_alone_min;  // (SkinPar: every call split over the worker pool)
void guest_call(CPUState* c, uint32_t a) {  // the skinning asm's fragments (0x6d6850: `bx sb` / `bx r5` through its jump tables)
    switch (a) {
        case 0x6d68a0: return fn_006d68a0(c);
        case 0x6d6964: return fn_006d6964(c);
        case 0x6d6a00: return fn_006d6a00(c);
        case 0x6d6a74: return fn_006d6a74(c);
        case 0x6d6aac: return fn_006d6aac(c);
        case 0x6d6b2c: return fn_006d6b2c(c);
        case 0x6d6b94: return fn_006d6b94(c);
        case 0x6d6bd8: return fn_006d6bd8(c);
        case 0x6d6bf8: return fn_006d6bf8(c);
    }
    std::abort();
}
void guest_bad_return(CPUState*, uint32_t, uint32_t) { std::abort(); }
void guest_trap(CPUState*, uint32_t, const char*) { std::abort(); }
void guest_import_call(CPUState*, uint32_t) { std::abort(); }
}
static uint64_t st = 0x9E3779B97F4A7C15ull;
static uint32_t rnd() { st ^= st << 13; st ^= st >> 7; st ^= st << 17; return (uint32_t)st; }
static float frand(float lo, float hi) { return lo + (hi - lo) * (rnd() / 4294967296.0f); }
static uint32_t fval() {  // mostly realistic magnitudes, some edge cases
    uint32_t k = rnd() % 100, s = (rnd() & 1) << 31;
    if (k < 3) return s | (rnd() & 0x7fffffu);                 // denormal / zero
    if (k < 4) return s | 0x7f800000u | (rnd() % 2 ? 0 : 1 + (rnd() & 0x3fffff));  // inf / NaN
    if (k < 6) return s;                                       // zero
    if (k < 8) return s | (1u << 23) | (rnd() & 0x7fffffu);   // just above 2^-126
    float f = frand(-1.0f, 1.0f) * (k < 60 ? 1.0f : k < 85 ? 100.0f : 1e4f);
    uint32_t b; std::memcpy(&b, &f, 4); return b;
}
static uint32_t posval() {  // a positive value, mostly realistic, sometimes an edge case
    uint32_t v = fval();
    return rnd() % 10 ? (v & 0x7fffffffu) : v;
}
int main(int argc, char** argv) {
    const uint32_t MEM = 8u << 20, CMP = 0x10000;  // writes stay below CMP; the code literal at 0x39a728 is read only
    g_guest_mem = (uint8_t*)std::calloc(MEM, 1);
    {   // UpdateCullSphere's literal (0.577 x 4) from the game's code, at its guest address
        FILE* lib = std::fopen("original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so", "rb");
        if (!lib) { std::printf("needs original/lib (run from the repo)\n"); return 2; }
        std::fseek(lib, 0x39a728 - 0x10000, SEEK_SET);
        if (std::fread(g_guest_mem + 0x39a728, 1, 16, lib) != 16) return 2;
        std::fclose(lib);
    }
    {   // the skinning asm's two jump tables (0x6d6c10: bone codes 0-5, 0x6d6c28: normal formats 0-3), relocated guest addresses
        const uint32_t t1[6] = {0x6d6bf8, 0x6d6a00, 0x6d6964, 0x6d68a0, 0x6d6a74, 0x6d6aa4}, t2[4] = {0x6d6bd8, 0x6d6b94, 0x6d6b2c, 0x6d6aac};
        std::memcpy(g_guest_mem + 0x6d6c10, t1, sizeof t1);
        std::memcpy(g_guest_mem + 0x6d6c28, t2, sizeof t2);
    }
    std::vector<uint8_t> mem0(CMP), memA(CMP);
    fast_math_install();
    if (argc > 1 && std::strcmp(argv[1], "bench") == 0) {  // skinning speed on a house-sized call: ns per vertex, original / serial / split
        const uint32_t nv = argc > 2 ? std::strtoul(argv[2], nullptr, 10) : 1000, fmt = 2;
        const uint32_t prm[6] = {0, 0x200000, 0x100000, 0x140000, 0x3000, fmt};
        std::memcpy(g_guest_mem + 0x2000, prm, 24);
        for (uint32_t a = 0x3000; a < 0x3000 + 64 * 64; a += 4) {
            float v = ((a - 0x3000) % 64 >= 48) ? frand(-100.0f, 100.0f) : frand(-1.0f, 1.0f);
            std::memcpy(g_guest_mem + a, &v, 4);
        }
        uint32_t rp = 0x100000, sp2 = 0x140000;
        for (uint32_t i = 0; i < nv; ++i) {
            const uint32_t code = 1 + rnd() % 4, nw = code == 4 ? 1 : code == 1 ? 2 : code == 2 ? 3 : 4;
            for (uint32_t k = 0; k < nw; ++k) {
                uint32_t w = ((rnd() % 64) << 13) | (rnd() & 0x1fff);
                w |= (k == 0 ? code : (rnd() & 7)) << 29;
                std::memcpy(g_guest_mem + rp + 4 * k, &w, 4);
            }
            rp += 4 * nw;
            for (int k = 0; k < 4; ++k) { float v = k == 3 ? 1.0f : frand(-50.0f, 50.0f); std::memcpy(g_guest_mem + sp2 + 4 * k, &v, 4); }
            sp2 += 16;
            for (int k = 0; k < 8; ++k) { int16_t n = (int16_t)((int)(rnd() % 65536) - 32768) / 2; std::memcpy(g_guest_mem + sp2 + 2 * k, &n, 2); }
            sp2 += 16;
        }
        std::memset(g_guest_mem + rp, 0, 16);
        CPUState c0{};
        c0.r[0] = 0x2000, c0.r[13] = 0xe000, c0.r[14] = 0x00400000u;
        auto run = [&](const char* name, void (*fn)(CPUState*), unsigned pm) {
            fast_math_skin_par_min = pm;
            const int reps = 3000;
            for (int i = 0; i < 50; ++i) { CPUState c = c0; fn(&c); }
            const auto t0 = std::chrono::steady_clock::now();
            for (int i = 0; i < reps; ++i) { CPUState c = c0; fn(&c); }
            const double ns = std::chrono::duration<double, std::nano>(std::chrono::steady_clock::now() - t0).count();
            std::printf("%-22s %8.1f us a call, %6.2f ns a vertex\n", name, ns / reps / 1e3, ns / reps / nv);
        };
        std::printf("skinning bench: %u vertices, 2 normals\n", nv);
        run("original (lifted)", fn_006d6850_orig, 768);
        run("fast, serial", override_fn_006d6850, 1u << 30);
        run("fast, split (pool)", override_fn_006d6850, 768);
        const unsigned long hits0 = fast_math_fast_hits;
        { CPUState c = c0; override_fn_006d6850(&c); }
        std::printf("(fast path taken: %s)\n", fast_math_fast_hits > hits0 ? "yes" : "NO - fell back");
        return 0;
    }
    struct T { const char* name; void (*orig)(CPUState*); void (*fast)(CPUState*); int kind; };
    T tests[] = {{"SetMul", fn_003736f8_orig, override_fn_003736f8, 0},
                 {"Normalize3", fn_0038e820_orig, override_fn_0038e820, 0},
                 {"lerp", fn_0040875c_orig, override_fn_0040875c, 0},
                 {"Length3", fn_003f3d6c_orig, override_fn_003f3d6c, 1},
                 {"LengthInv3", fn_003b8708_orig, override_fn_003b8708, 1},
                 {"SqrtInv4", fn_00409e70_orig, override_fn_00409e70, 2},
                 {"SetCross", fn_0038ff2c_orig, override_fn_0038ff2c, 0},
                 {"CullSphere", fn_0039a638_orig, override_fn_0039a638, 3},
                 {"Dot4", fn_00409ea8_orig, override_fn_00409ea8, 0},
                 {"TransDir", fn_003a1314_orig, override_fn_003a1314, 0},
                 {"TransPos", fn_0038deb8_orig, override_fn_0038deb8, 0},
                 {"SetXYZ0", fn_00409e38_orig, override_fn_00409e38, 0},
                 {"SetXYZW", fn_00409e54_orig, override_fn_00409e54, 0},
                 {"NWLength4", fn_0040a12c_orig, override_fn_0040a12c, 0},
                 {"NWLength3", fn_0038b438_orig, override_fn_0038b438, 0},
                 {"Skin", fn_006d6850_orig, override_fn_006d6850, 4},
                 {"SkinPar", fn_006d6850_orig, override_fn_006d6850, 4}};
    const unsigned long N = argc > 1 ? std::strtoul(argv[1], nullptr, 10) : 2000000;
    const char* only = argc > 2 ? argv[2] : nullptr;
    int fails = 0;
    for (const T& t : tests) {
        if (only && std::strcmp(only, t.name) != 0) continue;
        unsigned long hits0 = fast_math_fast_hits, bad = 0;
        if (std::strcmp(t.name, "SkinPar") == 0) fast_math_skin_par_min = 2, fast_math_skin_chunk_min = 1, fast_math_skin_alone_min = 1;
        else fast_math_skin_par_min = 768, fast_math_skin_chunk_min = 256;
        for (unsigned long it = 0; it < N; ++it) {
            for (uint32_t a = 0x1000; a < 0x1400; a += 4) {
                uint32_t v = t.kind == 2 ? posval() : fval();
                std::memcpy(g_guest_mem + a, &v, 4);
            }
            CPUState c0;
            uint32_t* w = reinterpret_cast<uint32_t*>(&c0);
            for (size_t i = 0; i < sizeof c0 / 4; ++i) w[i] = rnd();
            c0.n &= 1, c0.z &= 1, c0.c &= 1, c0.v &= 1, c0.q &= 1, c0.ge &= 15;
            c0.r[13] = 0xe000 + 8 * (rnd() % 256);  // a stack (8-byte aligned) for the functions that use one
            if (t.kind == 4) {  // the skinning asm (0x6d6850): params at 0x2000, records 0x2100, stream 0x2600, bones 0x3000, out 0x4000
                const uint32_t nv = 1 + rnd() % 24, fmt = rnd() % 4;  // (formats 4+ / codes 5-7: both sides run the original, which traps in this harness)
                const uint32_t prm[6] = {rnd(), 0x4000, 0x2100, 0x2600, 0x3000, fmt};
                std::memcpy(g_guest_mem + 0x2000, prm, 24);
                for (uint32_t a = 0x3000; a < 0x3000 + 8 * 64; a += 4) {  // 8 bones: columns ~[-1, 1], translation ~[-100, 100]
                    float v = ((a - 0x3000) % 64 >= 48) ? frand(-100.0f, 100.0f) : frand(-1.0f, 1.0f);
                    uint32_t b; std::memcpy(&b, &v, 4);
                    if (rnd() % 400 == 0) b = fval();
                    std::memcpy(g_guest_mem + a, &b, 4);
                }
                uint32_t rp = 0x2100, sp2 = 0x2600;
                for (uint32_t i = 0; i < nv; ++i) {
                    const uint32_t code = 1 + rnd() % 4;
                    const uint32_t nw = code == 4 ? 1 : code == 1 ? 2 : code == 2 ? 3 : 4;
                    for (uint32_t k = 0; k < nw; ++k) {
                        uint32_t w = ((rnd() % 8) << 13) | (rnd() & 0x1fff);
                        if (k == 0) w |= code << 29; else w |= (rnd() & 7) << 29;
                        std::memcpy(g_guest_mem + rp + 4 * k, &w, 4);
                    }
                    rp += 4 * nw;
                    for (int k = 0; k < 4; ++k) { float v = frand(-50.0f, 50.0f); if (k == 3) v = 1.0f; std::memcpy(g_guest_mem + sp2 + 4 * k, &v, 4); }
                    sp2 += 16;
                    for (int k = 0; k < 12; ++k) { int16_t n = (int16_t)(rnd() & 0xffff); if (rnd() % 3) n = (int16_t)((int)(rnd() % 65536) - 32768) / 2; std::memcpy(g_guest_mem + sp2 + 2 * k, &n, 2); }
                    sp2 += 8 * (fmt < 4 ? fmt : 3);
                }
                const uint32_t end = (rnd() % 8) << 13;  // code 0: exit
                std::memcpy(g_guest_mem + rp, &end, 4);
                std::memcpy(g_guest_mem + rp + 4, &end, 4), std::memcpy(g_guest_mem + rp + 8, &end, 4), std::memcpy(g_guest_mem + rp + 12, &end, 4);
                c0.r[0] = 0x2000;
            } else if (t.kind == 3) {  // UpdateCullSphere: this = an entity in 0x1000..0x13ff, [this+0x18] = 0 or a 16-byte slot
                c0.r[0] = 0x1100 + 0x10 * (rnd() % 8);
                const uint32_t dst = rnd() % 3 ? 0x3000 + 0x10 * (rnd() % 16) : 0;
                std::memcpy(g_guest_mem + c0.r[0] + 0x18, &dst, 4);
            } else {
                // three 16-byte aligned blocks; sometimes the output is an input (SetMul(this, this, x), v.Normalize ...)
                c0.r[0] = 0x1000 + 0x40 * (rnd() % 4), c0.r[1] = 0x1100 + 0x40 * (rnd() % 4), c0.r[2] = 0x1200 + 0x40 * (rnd() % 4);
                if (rnd() % 8 == 0) c0.r[0] = c0.r[1];
                if (rnd() % 8 == 0) c0.r[0] = c0.r[2];
            }
            c0.s[0] = fval();
            c0.r[14] = 0x00400000u + (rnd() & 0xfffc);
            std::memcpy(mem0.data(), g_guest_mem, CMP);
            CPUState a = c0, b = c0;
            t.fast(&a);
            std::memcpy(memA.data(), g_guest_mem, CMP);
            std::memcpy(g_guest_mem, mem0.data(), CMP);
            t.orig(&b);
            if (std::memcmp(&a, &b, sizeof a) != 0 || std::memcmp(memA.data(), g_guest_mem, CMP) != 0) {
                if (bad++ < 3) {
                    std::printf("  %s mismatch at case %lu:", t.name, it);
                    for (size_t i = 0; i < sizeof a / 4; ++i)
                        if (reinterpret_cast<uint32_t*>(&a)[i] != reinterpret_cast<uint32_t*>(&b)[i]) std::printf(" w%zu", i);
                    for (uint32_t i = 0; i < CMP; ++i)
                        if (memA[i] != g_guest_mem[i]) { std::printf(" mem@%x", i); break; }
                    std::printf("\n");
                }
            }
        }
        std::printf("%-10s %lu cases, %lu mismatches, fast path taken %lu times (%.0f%%)\n", t.name, N, bad,
                    fast_math_fast_hits - hits0, 100.0 * (fast_math_fast_hits - hits0) / N);
        fails += bad != 0;
    }
    return fails;
}
