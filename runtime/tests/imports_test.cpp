// M5 checks for the import layer: binding inventory, fake data objects, and implemented functions
// called exactly as lifted code calls them (guest registers in, guest registers/memory out).
//
// usage: imports_test <lib.so>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <random>
#include <string>
#include <vector>

#include "elf_loader.h"
#include "guest_heap.h"
#include "guest_layout.h"
#include "guest_memory.h"
#include "imports.h"
#include "lifted_rt.h"

extern "C" void guest_import_call(CPUState* c, uint32_t index);

static int g_fail = 0, g_pass = 0;
#define CHECK(cond, ...)                                       \
    do {                                                       \
        if (cond) {                                            \
            ++g_pass;                                          \
        } else {                                               \
            ++g_fail;                                          \
            std::printf("FAIL %s:%d: ", __FILE__, __LINE__);   \
            std::printf(__VA_ARGS__);                          \
            std::printf("\n");                                 \
        }                                                      \
    } while (0)

static guest::GuestMemory g_mem;
static uint32_t g_scratch = 0x20000000, g_stack = 0x30000000;

static uint32_t idx(const char* name) {
    for (size_t i = 0; i < guest::imports_count(); ++i)
        if (std::strcmp(guest::import_info(i).name, name) == 0)
            return (uint32_t)i;
    std::printf("no import %s\n", name);
    std::exit(2);
}

// call an import with word arguments (extra ones go on the guest stack)
static CPUState call(const char* name, std::vector<uint32_t> args) {
    CPUState c{};
    c.r[13] = g_stack + 0x8000;
    c.r[14] = 0x12345678;
    for (size_t i = 0; i < args.size(); ++i) {
        if (i < 4)
            c.r[i] = args[i];
        else
            st32(c.r[13] + 4u * (uint32_t)(i - 4), args[i]);
    }
    guest_import_call(&c, idx(name));
    CHECK(c.r[15] == 0x12345678, "%s did not return to lr", name);
    return c;
}

static uint32_t put(const std::string& s) {  // string into scratch, bump allocated
    static uint32_t at = g_scratch;
    uint32_t p = at;
    std::memcpy(g_mem.host(p), s.c_str(), s.size() + 1);
    at += (uint32_t)((s.size() + 16) & ~7u);
    return p;
}
static std::string get(uint32_t p) { return std::string((const char*)g_mem.host(p)); }
static uint32_t fbits(float f) { return bits_f32(f); }
static std::pair<uint32_t, uint32_t> dbits(double d) {
    uint64_t b = bits_f64(d);
    return {(uint32_t)b, (uint32_t)(b >> 32)};
}

int main(int argc, char** argv) {
    if (argc != 2 && argc != 4) {
        std::printf("usage: %s <lib.so> [--call IMPORT]\n", argv[0]);
        return 2;
    }
    std::ifstream in(argv[1], std::ios::binary);
    std::vector<uint8_t> file((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    std::string err;
    guest::LoadedImage img;
    if (!g_mem.init(&err) || !guest::load_elf_image(g_mem, file, {guest::kImageBase, true}, &img, &err) ||
        !guest::imports_init(g_mem, img, &err) || !g_mem.map(g_scratch, 0x100000, "scratch", &err) ||
        !g_mem.map(g_stack, 0x10000, "stack", &err)) {
        std::printf("init failed: %s\n", err.c_str());
        return 1;
    }

    if (argc == 4 && std::string(argv[2]) == "--call") {  // must log loudly and abort for unimplemented imports
        call(argv[3], {0, 0, 0, 0});
        std::printf("returned from %s\n", argv[3]);
        return 0;
    }

    // ---- inventory ----
    size_t impl = 0;
    for (size_t i = 0; i < guest::imports_count(); ++i)
        impl += guest::import_info(i).implemented;
    std::printf("code imports: %zu, implemented: %zu, unimplemented (abort loudly): %zu\n",
                guest::imports_count(), impl, guest::imports_count() - impl);
    CHECK(guest::imports_count() == 321, "expected 321 code imports, got %zu", guest::imports_count());

    // ---- fake data objects ----
    for (const guest::ImportEntry& e : img.imports) {
        if (e.name == "_tolower_tab_" || e.name == "_toupper_tab_") {
            uint32_t tab = ld32(e.guest_addr);
            bool lower = e.name == "_tolower_tab_";
            CHECK((int16_t)ld16(tab) == -1, "%s[EOF]", e.name.c_str());
            for (int ch = 0; ch < 256; ++ch) {
                int want = lower ? ((ch >= 'A' && ch <= 'Z') ? ch + 32 : ch) : ((ch >= 'a' && ch <= 'z') ? ch - 32 : ch);
                if ((int16_t)ld16(tab + 2 + 2 * ch) != want) {
                    CHECK(false, "%s[%d]", e.name.c_str(), ch);
                    break;
                }
            }
        }
        if (e.name == "__stack_chk_guard")
            CHECK(ld32(e.guest_addr) != 0, "stack guard is zero");
        if (e.name.rfind("SL_IID_", 0) == 0)
            CHECK(ld32(e.guest_addr) == e.guest_addr + 16, "%s does not point at its id", e.name.c_str());
    }

    // ---- strings / memory ----
    uint32_t a = put("Hello, World"), b = put("Hello, world"), d = put("................................");
    CHECK(call("strlen", {a}).r[0] == 12, "strlen");
    CHECK((int32_t)call("strcmp", {a, b}).r[0] < 0, "strcmp");
    CHECK(call("strcasecmp", {a, b}).r[0] == 0, "strcasecmp");
    CHECK(call("strncmp", {a, b, 7}).r[0] == 0, "strncmp");
    CHECK(call("strchr", {a, 'W'}).r[0] == a + 7, "strchr");
    CHECK(call("strrchr", {a, 'l'}).r[0] == a + 10, "strrchr");
    CHECK(call("strstr", {a, put("World")}).r[0] == a + 7, "strstr");
    CHECK(call("strstr", {a, put("xyz")}).r[0] == 0, "strstr miss");
    call("memcpy", {d, a, 5});
    CHECK(get(d).substr(0, 6) == "Hello.", "memcpy");
    call("memmove", {d + 1, d, 5});
    CHECK(get(d).substr(0, 7) == "HHello.", "memmove overlap");
    call("memset", {d, 'z', 3});
    CHECK(get(d).substr(0, 4) == "zzzl", "memset");
    CHECK(call("atoi", {put("  -1234xyz")}).r[0] == (uint32_t)-1234, "atoi");
    uint32_t tok = put("a,b;;c"), delim = put(",;");
    CHECK(get(call("strtok", {tok, delim}).r[0]) == "a", "strtok 1");
    CHECK(get(call("strtok", {0, delim}).r[0]) == "b", "strtok 2");
    CHECK(get(call("strtok", {0, delim}).r[0]) == "c", "strtok 3");
    CHECK(call("strtok", {0, delim}).r[0] == 0, "strtok end");

    // ---- printf family against the host's snprintf ----
    uint32_t out = put(std::string(300, ' '));
    {
        auto c = call("sprintf", {out, put("[%d|%5u|%-4x|%08X|%c|%s|%%|%3.1s]"), (uint32_t)-42, 7, 0xab, 0xbeef, 'Q', put("str"), put("xyz")});
        char want[256];
        std::snprintf(want, sizeof want, "[%d|%5u|%-4x|%08X|%c|%s|%%|%3.1s]", -42, 7u, 0xabu, 0xbeefu, 'Q', "str", "xyz");
        CHECK(get(out) == want && c.r[0] == std::strlen(want), "sprintf ints: got '%s' want '%s'", get(out).c_str(), want);
    }
    {
        // doubles: first variadic double after (dst, fmt) is in r2:r3, the next ones on the stack (8-aligned)
        auto p1 = dbits(3.14159), p2 = dbits(-0.000123), p3 = dbits(1e20);
        call("sprintf", {out, put("%.3f %e %g %d"), p1.first, p1.second, p2.first, p2.second, p3.first, p3.second, 9});
        char want[256];
        std::snprintf(want, sizeof want, "%.3f %e %g %d", 3.14159, -0.000123, 1e20, 9);
        CHECK(get(out) == want, "sprintf doubles: got '%s' want '%s'", get(out).c_str(), want);
    }
    {
        // snprintf: n in r1, fmt in r2, first vararg in r3; a double must skip r3 and go to the stack
        auto p = dbits(2.5);
        // 77 in r3; the double goes to the stack at sp+0 (8-byte aligned), not split across r3/stack
        CPUState cs{};
        cs.r[13] = g_stack + 0x8000;
        cs.r[14] = 0x12345678;
        cs.r[0] = out; cs.r[1] = 6; cs.r[2] = put("%d-%.2f"); cs.r[3] = 77;
        st32(cs.r[13], p.first); st32(cs.r[13] + 4, p.second);
        guest_import_call(&cs, idx("snprintf"));
        CHECK(get(out) == "77-2." && cs.r[0] == 7, "snprintf truncation: got '%s' ret %u", get(out).c_str(), cs.r[0]);
    }
    {
        CPUState cs{};
        cs.r[13] = g_stack + 0x8000;
        cs.r[14] = 0x12345678;
        cs.r[0] = out; cs.r[1] = put("%lld %llu %hhd %hd %p");
        cs.r[2] = 0xFFFFFFFE; cs.r[3] = 0xFFFFFFFF;  // -2
        st32(cs.r[13] + 0, 5); st32(cs.r[13] + 4, 1);  // (1 << 32) + 5
        st32(cs.r[13] + 8, 0x1FF); st32(cs.r[13] + 12, 0x18000); st32(cs.r[13] + 16, 0xdead);
        guest_import_call(&cs, idx("sprintf"));
        CHECK(get(out) == "-2 4294967301 -1 -32768 0xdead", "sprintf lengths: got '%s'", get(out).c_str());
    }
    {
        uint32_t iv = put("\x00\x00\x00\x00\x00\x00\x00\x00"), fv = put("\x00\x00\x00\x00"), sv = put(std::string(32, ' '));
        auto c = call("sscanf", {put(" 42 3.5 word end"), put("%d %f %s"), iv, fv, sv});
        CHECK(c.r[0] == 3 && ld32(iv) == 42 && f32_of(ld32(fv)) == 3.5f && get(sv) == "word", "sscanf: %u %u", c.r[0], ld32(iv));
        CHECK(call("sscanf", {put(""), put("%d"), iv}).r[0] == 0xFFFFFFFFu, "sscanf EOF");
        CHECK(call("sscanf", {put("x"), put("%d"), iv}).r[0] == 0, "sscanf no match");
    }

    // ---- math (bit-exact against the host libm we call; exact functions against known values) ----
    CHECK(call("sqrtf", {fbits(2.0f)}).r[0] == fbits(std::sqrt(2.0f)), "sqrtf");
    CHECK(call("floorf", {fbits(-1.5f)}).r[0] == fbits(-2.0f), "floorf");
    CHECK(call("ceilf", {fbits(1.25f)}).r[0] == fbits(2.0f), "ceilf");
    CHECK(call("fmodf", {fbits(7.5f), fbits(2.0f)}).r[0] == fbits(1.5f), "fmodf");
    CHECK(call("atan2f", {fbits(1.0f), fbits(1.0f)}).r[0] == fbits(std::atan2(1.0f, 1.0f)), "atan2f");
    {
        auto x = dbits(2.0), y = dbits(10.0);
        auto c = call("pow", {x.first, x.second, y.first, y.second});
        CHECK(f64_of(((uint64_t)c.r[1] << 32) | c.r[0]) == 1024.0, "pow");
        auto z = dbits(-2.75);
        c = call("floor", {z.first, z.second});
        CHECK(f64_of(((uint64_t)c.r[1] << 32) | c.r[0]) == -3.0, "floor");
        uint32_t ep = put("....");
        auto f = dbits(48.0);
        c = call("frexp", {f.first, f.second, ep});
        CHECK(f64_of(((uint64_t)c.r[1] << 32) | c.r[0]) == 0.75 && ld32(ep) == 6, "frexp");
        c = call("ldexp", {dbits(0.75).first, dbits(0.75).second, 6});
        CHECK(f64_of(((uint64_t)c.r[1] << 32) | c.r[0]) == 48.0, "ldexp");
        uint32_t ip = put("........");
        c = call("modf", {dbits(-3.25).first, dbits(-3.25).second, ip});
        CHECK(f64_of(((uint64_t)c.r[1] << 32) | c.r[0]) == -0.25 && f64_of(ld64(ip)) == -3.0, "modf");
    }
    CHECK(call("__isfinitef", {0x7f800000}).r[0] == 0 && call("__isfinitef", {fbits(1.0f)}).r[0] == 1, "__isfinitef");

    // ---- run-time ABI ----
    {
        auto c = call("__aeabi_uidivmod", {100, 7});
        CHECK(c.r[0] == 14 && c.r[1] == 2, "uidivmod");
        CHECK(call("__aeabi_uidiv", {0xFFFFFFFF, 3}).r[0] == 0x55555555, "uidiv");
        CHECK(call("__aeabi_uidiv", {5, 0}).r[0] == 0xFFFFFFFF, "uidiv by zero");
    }

    // ---- heap: random alloc/free/realloc against a shadow model, with structural checks ----
    {
        std::mt19937 rng(1234);
        std::vector<std::pair<uint32_t, uint32_t>> live;  // (ptr, size)
        bool ok = true;
        std::string why;
        for (int step = 0; step < 20000 && ok; ++step) {
            int op = rng() % 10;
            if (op < 5 || live.empty()) {
                uint32_t sz = rng() % 3 == 0 ? rng() % 70000 : rng() % 256;
                uint32_t p = call("malloc", {sz}).r[0];
                if (!p || p % 8) { ok = false; why = "malloc returned bad pointer"; break; }
                for (auto& l : live)
                    if (p < l.first + l.second && l.first < p + std::max(sz, 1u)) { ok = false; why = "overlap"; }
                std::memset(g_mem.host(p), (int)(p & 0xff), sz);
                live.push_back({p, sz});
            } else if (op < 8) {
                size_t k = rng() % live.size();
                for (uint32_t i = 0; i < live[k].second; ++i)
                    if (g_mem.host(live[k].first)[i] != (uint8_t)(live[k].first & 0xff)) { ok = false; why = "corrupted block"; break; }
                call("free", {live[k].first});
                live.erase(live.begin() + k);
            } else {
                size_t k = rng() % live.size();
                uint32_t nsz = rng() % 512;
                uint32_t old = live[k].first, osz = live[k].second;
                uint8_t fill = (uint8_t)(old & 0xff);
                uint32_t p = call("realloc", {old, nsz}).r[0];
                if (nsz == 0) { live.erase(live.begin() + k); continue; }
                for (uint32_t i = 0; i < std::min(osz, nsz); ++i)
                    if (g_mem.host(p)[i] != fill) { ok = false; why = "realloc lost data"; break; }
                std::memset(g_mem.host(p), (int)(p & 0xff), nsz);
                live[k] = {p, nsz};
            }
            if (step % 1000 == 0 && !g_mem.is_mapped(0x10000000, 16)) { ok = false; why = "heap not mapped"; }
        }
        CHECK(ok, "heap model: %s", why.c_str());
        uint32_t z = call("calloc", {100, 4}).r[0];
        bool zero = true;
        for (int i = 0; i < 400; ++i) zero &= g_mem.host(z)[i] == 0;
        CHECK(zero, "calloc not zeroed");
    }

    // ---- misc ----
    CHECK(call("__errno", {}).r[0] == guest::imports_errno_addr(), "__errno");
    {
        uint32_t tm = put(std::string(44, ' ')), t = put("....");
        st32(t, 86400 * 365);  // 1971-01-01 00:00:00 UTC
        auto c = call("gmtime_r", {t, tm});
        CHECK(c.r[0] == tm && ld32(tm + 20) == 71 && ld32(tm + 12) == 1 && ld32(tm + 16) == 0, "gmtime_r");
    }
    {
        uint32_t cnt = put("....");
        auto c = call("__gnu_Unwind_Find_exidx", {0x400000, cnt});
        CHECK(c.r[0] == img.exidx_start && ld32(cnt) == img.exidx_size / 8 && ld32(cnt) > 20000, "exidx");
    }
    {
        uint32_t v1 = call("lrand48", {}).r[0], v2 = call("lrand48", {}).r[0];
        CHECK(v1 < 0x80000000u && v2 < 0x80000000u && v1 != v2, "lrand48 range");
    }

    std::printf("%d checks passed, %d failed\n", g_pass, g_fail);
    return g_fail ? 1 : 0;
}
