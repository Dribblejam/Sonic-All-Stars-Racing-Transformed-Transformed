// Import layer: host implementations of the library's imports, called through
// guest_import_call(c, index) with arguments in guest registers (AAPCS softfp: floats and doubles
// travel in core registers; doubles in an even/odd pair; extra arguments on the guest stack).
#include "fast_clock.h"
#include "gl_bridge.h"
#include <pthread.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <map>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

#include "gl_state.h"
#include "imports.h"

#include <cctype>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <condition_variable>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "guest_dispatch_table.h"
#include "guest_heap.h"
#include "guest_layout.h"
#include "host_config.h"
#include "imports_internal.h"
#include "android/android.h"
#include "lifted_rt.h"

namespace guest {
namespace {

typedef void (*ImportFn)(CPUState*);

GuestHeap HEAP;
std::vector<ImportFn> g_by_index;
std::vector<std::string> g_names;
std::vector<bool> g_implemented;
std::atomic<uint32_t> g_nfuncs{0};
uint32_t g_nlib = 0;  // the library's own code imports (the first entries of g_by_index)  // valid entries in g_by_index (grows with register_host_function)
uint32_t g_rt_top = kRuntimeDataBase;  // bump allocator for host-owned guest objects
uint32_t g_errno = 0, g_sF = 0, g_strerror_buf = 0, g_localtime_buf = 0, g_strtok_next = 0;
uint32_t g_exidx_start = 0, g_exidx_count = 0;
std::mutex g_print_mu;
std::unordered_map<std::string, uint32_t> g_sl_iids;  // SL_IID_* name -> interface id pointer

// ---- guest memory / argument helpers ------------------------------------------------------------
uint8_t* H(uint32_t a) { return g_guest_mem + a; }

uint32_t rt_alloc(uint32_t size) {
    uint32_t a = (g_rt_top + 15) & ~15u;
    if (a + size > kRuntimeDataBase + kRuntimeDataSize) {
        std::fprintf(stderr, "*** runtime data region exhausted\n");
        std::abort();
    }
    g_rt_top = a + size;
    return a;
}

uint32_t A(CPUState* c, int i) { return i < 4 ? c->r[i] : ld32(c->r[13] + 4u * (i - 4)); }
float AF(CPUState* c, int i) { return f32_of(A(c, i)); }
double AD(CPUState* c, int i) {  // i = index of the first word of an aligned pair
    return f64_of(((uint64_t)A(c, i + 1) << 32) | A(c, i));
}
void RF(CPUState* c, float v) { c->r[0] = bits_f32(v); }
void RD(CPUState* c, double v) {
    uint64_t b = bits_f64(v);
    c->r[0] = (uint32_t)b;
    c->r[1] = (uint32_t)(b >> 32);
}

std::string gstr(uint32_t p) {
    if (!p)
        return "(null)";
    const char* s = reinterpret_cast<const char*>(H(p));
    return std::string(s, std::strlen(s));
}

[[noreturn]] void fatal(CPUState* c, const std::string& msg) { guest_trap(c, c->r[14], msg.c_str()); }

// ---- printf / scanf on guest arguments (Args: imports_internal.h) ----------------------------------
std::string gformat(CPUState* c, uint32_t fmtp, Args a) {
    std::string fmt = gstr(fmtp), out;
    char buf[512];
    for (size_t i = 0; i < fmt.size();) {
        if (fmt[i] != '%') {
            out += fmt[i++];
            continue;
        }
        size_t start = i++;
        std::string spec = "%";
        while (i < fmt.size() && std::strchr("-+ #0", fmt[i]))
            spec += fmt[i++];
        auto num = [&](void) {
            if (i < fmt.size() && fmt[i] == '*') {
                ++i;
                spec += std::to_string((int32_t)a.u32());
                return;
            }
            while (i < fmt.size() && std::isdigit((unsigned char)fmt[i]))
                spec += fmt[i++];
        };
        num();
        if (i < fmt.size() && fmt[i] == '.') {
            spec += fmt[i++];
            num();
        }
        int len = 0;  // 0 int, 1 hh, 2 h, 3 l, 4 ll, 5 L/j/z/t
        if (i < fmt.size() && fmt[i] == 'h') {
            ++i, len = 2;
            if (i < fmt.size() && fmt[i] == 'h')
                ++i, len = 1;
        } else if (i < fmt.size() && fmt[i] == 'l') {
            ++i, len = 3;
            if (i < fmt.size() && fmt[i] == 'l')
                ++i, len = 4;
        } else if (i < fmt.size() && std::strchr("Ljzt", fmt[i])) {
            len = fmt[i] == 'L' ? 5 : (fmt[i] == 'j' ? 4 : 3);  // intmax_t is 64-bit; size_t/ptrdiff_t 32
            ++i;
        }
        if (i >= fmt.size())
            break;
        char conv = fmt[i++];
        switch (conv) {
        case 'd': case 'i': {
            int64_t v = len == 4 ? (int64_t)a.u64() : (int64_t)(int32_t)a.u32();
            if (len == 1) v = (int8_t)v;
            if (len == 2) v = (int16_t)v;
            std::snprintf(buf, sizeof buf, (spec + "lld").c_str(), (long long)v);
            out += buf;
            break;
        }
        case 'u': case 'o': case 'x': case 'X': {
            uint64_t v = len == 4 ? a.u64() : a.u32();
            if (len == 1) v = (uint8_t)v;
            if (len == 2) v = (uint16_t)v;
            std::snprintf(buf, sizeof buf, (spec + "ll" + conv).c_str(), (unsigned long long)v);
            out += buf;
            break;
        }
        case 'c': {
            std::snprintf(buf, sizeof buf, (spec + 'c').c_str(), (int)(uint8_t)a.u32());
            out += buf;
            break;
        }
        case 's': {
            uint32_t p = a.u32();
            std::string s;
            if (len == 3) {  // wide string, 4-byte wchar_t: narrow ASCII only
                for (uint32_t q = p; q && ld32(q); q += 4)
                    s += (char)(ld32(q) < 0x80 ? ld32(q) : '?');
            } else {
                s = gstr(p);
            }
            std::vector<char> big(s.size() + 512);
            std::snprintf(big.data(), big.size(), (spec + 's').c_str(), s.c_str());
            out += big.data();
            break;
        }
        case 'p': {
            std::snprintf(buf, sizeof buf, "0x%x", a.u32());  // bionic: 0x + lowercase hex
            out += buf;
            break;
        }
        case 'f': case 'F': case 'e': case 'E': case 'g': case 'G': case 'a': case 'A': {
            double v = f64_of(a.u64());
            std::snprintf(buf, sizeof buf, (spec + conv).c_str(), v);
            out += buf;
            break;
        }
        case 'n': {
            uint32_t p = a.u32();
            if (len == 1) st8(p, (uint32_t)out.size());
            else if (len == 2) st16(p, (uint32_t)out.size());
            else st32(p, (uint32_t)out.size());
            break;
        }
        case '%':
            out += '%';
            break;
        default:
            fatal(c, "printf: unsupported conversion '" + fmt.substr(start, i - start) + "'");
        }
    }
    return out;
}

// sscanf subset: %d %i %u %o %x %X %f %e %g %s %c %[...] %n %%, widths, '*', hh h l ll L
int gscan(CPUState* c, const std::string& in, uint32_t fmtp, Args a) {
    std::string fmt = gstr(fmtp);
    size_t s = 0;
    int assigned = 0;
    bool any_conv = false;
    for (size_t i = 0; i < fmt.size();) {
        unsigned char f = fmt[i];
        if (std::isspace(f)) {
            while (s < in.size() && std::isspace((unsigned char)in[s])) ++s;
            ++i;
            continue;
        }
        if (f != '%') {
            if (s >= in.size()) return any_conv ? assigned : -1;
            if (in[s] != (char)f) return assigned;
            ++s, ++i;
            continue;
        }
        ++i;
        if (i < fmt.size() && fmt[i] == '%') {
            while (s < in.size() && std::isspace((unsigned char)in[s])) ++s;
            if (s >= in.size() || in[s] != '%') return assigned;
            ++s, ++i;
            continue;
        }
        bool suppress = false;
        if (i < fmt.size() && fmt[i] == '*') suppress = true, ++i;
        size_t width = 0;
        while (i < fmt.size() && std::isdigit((unsigned char)fmt[i])) width = width * 10 + (fmt[i++] - '0');
        int len = 0;
        if (i < fmt.size() && fmt[i] == 'h') { ++i, len = 2; if (i < fmt.size() && fmt[i] == 'h') ++i, len = 1; }
        else if (i < fmt.size() && fmt[i] == 'l') { ++i, len = 3; if (i < fmt.size() && fmt[i] == 'l') ++i, len = 4; }
        else if (i < fmt.size() && fmt[i] == 'L') { ++i, len = 5; }
        if (i >= fmt.size()) break;
        char conv = fmt[i++];
        if (conv == 'n') {
            if (!suppress) st32(a.u32(), (uint32_t)s);
            continue;
        }
        if (conv != 'c' && conv != '[')
            while (s < in.size() && std::isspace((unsigned char)in[s])) ++s;
        if (s >= in.size()) return any_conv ? assigned : -1;
        any_conv = true;
        size_t lim = width ? std::min(in.size(), s + width) : in.size();
        std::string tok = in.substr(s, lim - s);
        if (std::strchr("diuoxX", conv)) {
            int base = conv == 'd' || conv == 'u' ? 10 : conv == 'i' ? 0 : conv == 'o' ? 8 : 16;
            char* end;
            long long v = (conv == 'd' || conv == 'i') ? std::strtoll(tok.c_str(), &end, base)
                                                       : (long long)std::strtoull(tok.c_str(), &end, base);
            if (end == tok.c_str()) return assigned;
            s += end - tok.c_str();
            if (!suppress) {
                uint32_t p = a.u32();
                if (len == 1) st8(p, (uint32_t)v);
                else if (len == 2) st16(p, (uint32_t)v);
                else if (len == 4) st64(p, (uint64_t)v);
                else st32(p, (uint32_t)v);
                ++assigned;
            }
        } else if (std::strchr("feEgGaA", conv)) {
            char* end;
            double v = std::strtod(tok.c_str(), &end);
            if (end == tok.c_str()) return assigned;
            s += end - tok.c_str();
            if (!suppress) {
                uint32_t p = a.u32();
                if (len == 3 || len == 5) st64(p, bits_f64(v));
                else st32(p, bits_f32((float)v));
                ++assigned;
            }
        } else if (conv == 's' || conv == 'c' || conv == '[') {
            std::string set;
            bool negate = false;
            if (conv == '[') {
                if (i < fmt.size() && fmt[i] == '^') negate = true, ++i;
                if (i < fmt.size() && fmt[i] == ']') set += ']', ++i;
                while (i < fmt.size() && fmt[i] != ']') set += fmt[i++];
                ++i;
            }
            size_t n = 0;
            size_t maxn = conv == 'c' ? (width ? width : 1) : tok.size();
            while (n < maxn && n < tok.size()) {
                char ch = tok[n];
                if (conv == 's' && std::isspace((unsigned char)ch)) break;
                if (conv == '[' && ((set.find(ch) != std::string::npos) == negate)) break;
                ++n;
            }
            if (n == 0 || (conv == 'c' && n < maxn)) return assigned;
            if (!suppress) {
                uint32_t p = a.u32();
                std::memcpy(H(p), tok.data(), n);
                if (conv != 'c') st8(p + (uint32_t)n, 0);
                ++assigned;
            }
            s += n;
        } else {
            fatal(c, std::string("sscanf: unsupported conversion %") + conv);
        }
    }
    return assigned;
}


void write_out(FILE* f, const std::string& s) {
    std::lock_guard<std::mutex> lk(g_print_mu);
    std::fwrite(s.data(), 1, s.size(), f);
    std::fflush(f);
}

uint32_t put_string(uint32_t dst, const std::string& s, uint32_t cap) {  // snprintf-style copy
    if (cap) {
        uint32_t n = (uint32_t)std::min<size_t>(s.size(), cap - 1);
        std::memcpy(H(dst), s.data(), n);
        st8(dst + n, 0);
    }
    return (uint32_t)s.size();
}

// ---- bionic qsort (BSD, Bentley & McIlroy), comparator called in guest ----------------------------
void qs_swap(uint32_t a, uint32_t b, uint32_t n) {
    for (uint32_t k = 0; k < n; ++k) {
        uint8_t t = H(a)[k];
        H(a)[k] = H(b)[k];
        H(b)[k] = t;
    }
}
struct QS {
    CPUState* c;
    uint32_t cmpf;
    int cmp(uint32_t x, uint32_t y) { return (int32_t)guest_invoke(c, cmpf, {x, y}); }
    uint32_t med3(uint32_t a, uint32_t b, uint32_t d) {
        return cmp(a, b) < 0 ? (cmp(b, d) < 0 ? b : (cmp(a, d) < 0 ? d : a))
                             : (cmp(b, d) > 0 ? b : (cmp(a, d) < 0 ? a : d));
    }
    void sort(uint32_t a, uint32_t n, uint32_t es) {
        for (;;) {
            int swapped = 0;
            if (n < 7) {
                for (uint32_t pm = a + es; pm < a + n * es; pm += es)
                    for (uint32_t pl = pm; pl > a && cmp(pl - es, pl) > 0; pl -= es) qs_swap(pl, pl - es, es);
                return;
            }
            uint32_t pm = a + (n / 2) * es;
            if (n > 7) {
                uint32_t pl = a, pn = a + (n - 1) * es;
                if (n > 40) {
                    uint32_t d = (n / 8) * es;
                    pl = med3(pl, pl + d, pl + 2 * d);
                    pm = med3(pm - d, pm, pm + d);
                    pn = med3(pn - 2 * d, pn - d, pn);
                }
                pm = med3(pl, pm, pn);
            }
            qs_swap(a, pm, es);
            uint32_t pa = a + es, pb = a + es, pc = a + (n - 1) * es, pd = a + (n - 1) * es;
            for (;;) {
                int r;
                while (pb <= pc && (r = cmp(pb, a)) <= 0) {
                    if (r == 0) { swapped = 1; qs_swap(pa, pb, es); pa += es; }
                    pb += es;
                }
                while (pb <= pc && (r = cmp(pc, a)) >= 0) {
                    if (r == 0) { swapped = 1; qs_swap(pc, pd, es); pd -= es; }
                    pc -= es;
                }
                if (pb > pc) break;
                qs_swap(pb, pc, es);
                swapped = 1;
                pb += es;
                pc -= es;
            }
            if (!swapped) {
                for (uint32_t q = a + es; q < a + n * es; q += es)
                    for (uint32_t pl = q; pl > a && cmp(pl - es, pl) > 0; pl -= es) qs_swap(pl, pl - es, es);
                return;
            }
            uint32_t pn = a + n * es;
            uint32_t r = std::min(pa - a, pb - pa);
            qs_swap(a, pb - r, r);  // vecswap
            r = std::min(pd - pc, pn - pd - es);
            qs_swap(pb, pn - r, r);
            if ((r = pb - pa) > es)
                sort(a, r / es, es);
            if ((r = pd - pc) > es) {
                a = pn - r;
                n = r / es;
                continue;
            }
            return;
        }
    }
};

// ---- misc state ---------------------------------------------------------------------------------
uint64_t g_rand48 = 0x1234ABCD330Eull;
struct AtExit { uint32_t fn, arg; };
std::vector<AtExit> g_atexit;

void put_tm(uint32_t p, const std::tm& t) {
    int32_t v[9] = {t.tm_sec, t.tm_min, t.tm_hour, t.tm_mday, t.tm_mon, t.tm_year, t.tm_wday, t.tm_yday, t.tm_isdst};
    for (int i = 0; i < 9; ++i) st32(p + 4 * i, (uint32_t)v[i]);
    st32(p + 36, 0);  // tm_gmtoff
    st32(p + 40, 0);  // tm_zone
}
std::tm get_tm(uint32_t p) {
    std::tm t{};
    t.tm_sec = (int32_t)ld32(p); t.tm_min = (int32_t)ld32(p + 4); t.tm_hour = (int32_t)ld32(p + 8);
    t.tm_mday = (int32_t)ld32(p + 12); t.tm_mon = (int32_t)ld32(p + 16); t.tm_year = (int32_t)ld32(p + 20);
    t.tm_wday = (int32_t)ld32(p + 24); t.tm_yday = (int32_t)ld32(p + 28); t.tm_isdst = (int32_t)ld32(p + 32);
    return t;
}
std::mutex g_time_mu;
std::mutex g_guard_mu;
std::condition_variable g_guard_cv;
std::unordered_map<uint32_t, std::thread::id> g_guard_busy;

#define F(name) {#name, [](CPUState* c) { (void)c;
#define END }}

struct Def {
    const char* name;
    ImportFn fn;
};

const Def kImplemented[] = {
    // ---- memory / strings ----
    F(memcpy) std::memmove(H(c->r[0]), H(c->r[1]), c->r[2]); END,  // bionic memcpy on overlap is UB; memmove is a safe superset
    F(memmove) std::memmove(H(c->r[0]), H(c->r[1]), c->r[2]); END,
    F(memset) std::memset(H(c->r[0]), (int)(uint8_t)c->r[1], c->r[2]); END,
    F(memcmp) { int r = std::memcmp(H(c->r[0]), H(c->r[1]), c->r[2]); c->r[0] = (uint32_t)(r < 0 ? -1 : r > 0); } END,
    F(strlen) c->r[0] = (uint32_t)std::strlen((const char*)H(c->r[0])); END,
    F(strcmp) { int r = std::strcmp((const char*)H(c->r[0]), (const char*)H(c->r[1])); c->r[0] = (uint32_t)(r < 0 ? -1 : r > 0); } END,
    F(strncmp) { int r = std::strncmp((const char*)H(c->r[0]), (const char*)H(c->r[1]), c->r[2]); c->r[0] = (uint32_t)(r < 0 ? -1 : r > 0); } END,
    F(strcpy) std::strcpy((char*)H(c->r[0]), (const char*)H(c->r[1])); END,
    F(strncpy) std::strncpy((char*)H(c->r[0]), (const char*)H(c->r[1]), c->r[2]); END,
    F(strcat) std::strcat((char*)H(c->r[0]), (const char*)H(c->r[1])); END,
    F(strchr) { const char* s = (const char*)H(c->r[0]); const char* p = std::strchr(s, (int)(char)c->r[1]);
                c->r[0] = p ? c->r[0] + (uint32_t)(p - s) : 0; } END,
    F(strrchr) { const char* s = (const char*)H(c->r[0]); const char* p = std::strrchr(s, (int)(char)c->r[1]);
                 c->r[0] = p ? c->r[0] + (uint32_t)(p - s) : 0; } END,
    F(strstr) { const char* s = (const char*)H(c->r[0]); const char* p = std::strstr(s, (const char*)H(c->r[1]));
                c->r[0] = p ? c->r[0] + (uint32_t)(p - s) : 0; } END,
    F(strcasecmp) {
        const uint8_t *a = H(c->r[0]), *b = H(c->r[1]);
        int r;
        for (;; ++a, ++b) { r = std::tolower(*a) - std::tolower(*b); if (r || !*a) break; }
        c->r[0] = (uint32_t)r; } END,
    F(strncasecmp) {
        const uint8_t *a = H(c->r[0]), *b = H(c->r[1]);
        int r = 0;
        for (uint32_t n = c->r[2]; n; --n, ++a, ++b) { r = std::tolower(*a) - std::tolower(*b); if (r || !*a) break; }
        c->r[0] = (uint32_t)r; } END,
    F(strtok) {
        uint32_t s = c->r[0] ? c->r[0] : g_strtok_next;
        const char* delim = (const char*)H(c->r[1]);
        if (!s) { c->r[0] = 0; return; }
        s += (uint32_t)std::strspn((const char*)H(s), delim);
        if (!ld8(s)) { g_strtok_next = 0; c->r[0] = 0; return; }
        uint32_t e = s + (uint32_t)std::strcspn((const char*)H(s), delim);
        if (ld8(e)) { st8(e, 0); g_strtok_next = e + 1; } else g_strtok_next = 0;
        c->r[0] = s; } END,
    F(atoi) c->r[0] = (uint32_t)std::atoi((const char*)H(c->r[0])); END,
    F(wcslen) { uint32_t n = 0; while (ld32(c->r[0] + 4 * n)) ++n; c->r[0] = n; } END,
    F(wcsncpy) {
        uint32_t d = c->r[0], s = c->r[1], n = c->r[2], i = 0;
        for (; i < n && ld32(s + 4 * i); ++i) st32(d + 4 * i, ld32(s + 4 * i));
        for (; i < n; ++i) st32(d + 4 * i, 0); } END,
    F(wcstombs) {  // C locale: only 7-bit characters convert
        uint32_t d = c->r[0], s = c->r[1], n = c->r[2], i = 0;
        for (;; ++i) {
            uint32_t w = ld32(s + 4 * i);
            if (w >= 0x80) { c->r[0] = 0xFFFFFFFFu; return; }
            if (!w) { if (d && i < n) st8(d + i, 0); break; }
            if (d) { if (i >= n) break; st8(d + i, w); }
        }
        c->r[0] = i; } END,
    F(towlower) c->r[0] = (c->r[0] >= 'A' && c->r[0] <= 'Z') ? c->r[0] + 32 : c->r[0]; END,
    F(towupper) c->r[0] = (c->r[0] >= 'a' && c->r[0] <= 'z') ? c->r[0] - 32 : c->r[0]; END,
    F(strerror) {
        std::string s = std::strerror((int)c->r[0]);
        put_string(g_strerror_buf, s, 256);
        c->r[0] = g_strerror_buf; } END,

    // ---- math (softfp). Host libm may differ from bionic's in the last ulp of transcendentals. ----
    F(sqrtf) RF(c, std::sqrt(AF(c, 0))); END,
    F(sqrt) RD(c, std::sqrt(AD(c, 0))); END,
    F(sinf) RF(c, std::sin(AF(c, 0))); END,
    F(cosf) RF(c, std::cos(AF(c, 0))); END,
    F(tanf) RF(c, std::tan(AF(c, 0))); END,
    F(asinf) RF(c, std::asin(AF(c, 0))); END,
    F(acosf) RF(c, std::acos(AF(c, 0))); END,
    F(atanf) RF(c, std::atan(AF(c, 0))); END,
    F(atan2f) RF(c, std::atan2(AF(c, 0), AF(c, 1))); END,
    F(expf) RF(c, std::exp(AF(c, 0))); END,
    F(logf) RF(c, std::log(AF(c, 0))); END,
    F(log10f) RF(c, std::log10(AF(c, 0))); END,
    F(powf) RF(c, std::pow(AF(c, 0), AF(c, 1))); END,
    F(fmodf) RF(c, std::fmod(AF(c, 0), AF(c, 1))); END,
    F(floorf) RF(c, std::floor(AF(c, 0))); END,
    F(ceilf) RF(c, std::ceil(AF(c, 0))); END,
    F(sin) RD(c, std::sin(AD(c, 0))); END,
    F(cos) RD(c, std::cos(AD(c, 0))); END,
    F(tan) RD(c, std::tan(AD(c, 0))); END,
    F(acos) RD(c, std::acos(AD(c, 0))); END,
    F(exp) RD(c, std::exp(AD(c, 0))); END,
    F(log10) RD(c, std::log10(AD(c, 0))); END,
    F(pow) RD(c, std::pow(AD(c, 0), AD(c, 2))); END,
    F(floor) RD(c, std::floor(AD(c, 0))); END,
    F(ldexp) RD(c, std::ldexp(AD(c, 0), (int32_t)c->r[2])); END,
    F(frexp) { int e; double m = std::frexp(AD(c, 0), &e); st32(c->r[2], (uint32_t)e); RD(c, m); } END,
    F(modf) { double ip; double fr = std::modf(AD(c, 0), &ip); st64(c->r[2], bits_f64(ip)); RD(c, fr); } END,
    F(modff) { float ip; float fr = std::modf(AF(c, 0), &ip); st32(c->r[1], bits_f32(ip)); RF(c, fr); } END,
    F(__isfinitef) c->r[0] = std::isfinite(AF(c, 0)) ? 1 : 0; END,

    // ---- run-time ABI helpers ----
    F(__aeabi_uidiv) c->r[0] = c->r[1] ? c->r[0] / c->r[1] : (c->r[0] ? 0xFFFFFFFFu : 0); END,
    F(__aeabi_uidivmod) {
        uint32_t n = c->r[0], d = c->r[1];
        if (d) { c->r[0] = n / d; c->r[1] = n % d; } else { c->r[0] = n ? 0xFFFFFFFFu : 0; c->r[1] = n; } } END,
    F(__aeabi_idiv0) std::fprintf(stderr, "warning: integer division by zero (lr=0x%08x)\n", c->r[14]); END,
    F(__aeabi_ldiv0) std::fprintf(stderr, "warning: 64-bit division by zero (lr=0x%08x)\n", c->r[14]); END,

    // ---- heap ----
    F(malloc) c->r[0] = HEAP.alloc(c->r[0]); END,
    F(calloc) {
        uint64_t n = (uint64_t)c->r[0] * c->r[1];
        uint32_t p = n > 0xFFFFFFFFull ? 0 : HEAP.alloc((uint32_t)n);
        if (p) std::memset(H(p), 0, (size_t)n);
        c->r[0] = p; } END,
    F(realloc) {
        uint32_t p = HEAP.realloc(c->r[0], c->r[1]);
        if (p == 0xFFFFFFFFu) fatal(c, "realloc of a pointer not from malloc");
        c->r[0] = p; } END,
    F(free) if (c->r[0] && !HEAP.free(c->r[0])) fatal(c, "free of a pointer not from malloc"); END,
    {"_ZNSt12__node_alloc11_M_allocateERj", [](CPUState* c) { c->r[0] = HEAP.alloc(ld32(c->r[0])); }},
    {"_ZNSt12__node_alloc13_M_deallocateEPvj", [](CPUState* c) {
         if (c->r[0] && !HEAP.free(c->r[0])) fatal(c, "STLport node free of a pointer not from the heap"); }},

    // ---- stdio (stdout/stderr only) and logging ----
    F(printf) write_out(stdout, gformat(c, c->r[0], reg_args(c, 1))); END,
    F(fprintf) {
        std::string out = gformat(c, c->r[1], reg_args(c, 2));
        if (!io_write_stream(c->r[0], out)) fatal(c, "fprintf on an invalid FILE*");
        c->r[0] = (uint32_t)out.size(); } END,
    F(puts) write_out(stdout, gstr(c->r[0]) + "\n"); END,
    F(sprintf) c->r[0] = put_string(c->r[0], gformat(c, c->r[1], reg_args(c, 2)), 0xFFFFFFFFu); END,
    F(snprintf) c->r[0] = put_string(c->r[0], gformat(c, c->r[2], reg_args(c, 3)), c->r[1]); END,
    F(sscanf) c->r[0] = (uint32_t)gscan(c, gstr(c->r[0]), c->r[1], reg_args(c, 2)); END,
    F(__android_log_print) {
        std::string msg = gformat(c, c->r[2], reg_args(c, 3));
        write_out(stderr, "[log " + std::to_string(c->r[0]) + " " + gstr(c->r[1]) + "] " + msg + "\n");
        c->r[0] = (uint32_t)msg.size(); } END,
    F(__android_log_vprint) {
        std::string msg = gformat(c, c->r[2], va_args(c, c->r[3]));
        write_out(stderr, "[log " + std::to_string(c->r[0]) + " " + gstr(c->r[1]) + "] " + msg + "\n");
        c->r[0] = (uint32_t)msg.size(); } END,

    // ---- process / C++ runtime ----
    F(abort) fatal(c, "guest called abort()"); END,
    F(raise) fatal(c, "guest called raise(" + std::to_string(c->r[0]) + ")"); END,
    F(__stack_chk_fail) fatal(c, "stack smashing detected (__stack_chk_fail)"); END,
    F(__assert2) fatal(c, "assertion failed: " + gstr(c->r[3]) + " at " + gstr(c->r[0]) + ":" +
                          std::to_string(c->r[1]) + " in " + gstr(c->r[2])); END,
    {"_ZSt24__stl_throw_length_errorPKc", [](CPUState* c) { fatal(c, "STLport length_error: " + gstr(c->r[0])); }},
    {"_ZSt24__stl_throw_out_of_rangePKc", [](CPUState* c) { fatal(c, "STLport out_of_range: " + gstr(c->r[0])); }},
    // bionic ARM guard: bit 0 of the 32-bit guard word = initialised. Initialisation in progress is
    // tracked on the host; other threads wait for it (recursive init by the same thread is a bug).
    F(__cxa_guard_acquire) {
        std::unique_lock<std::mutex> lk(g_guard_mu);
        for (;;) {
            if (ld32(c->r[0]) & 1) { c->r[0] = 0; return; }
            auto it = g_guard_busy.find(c->r[0]);
            if (it == g_guard_busy.end()) break;
            if (it->second == std::this_thread::get_id()) fatal(c, "recursive static initialisation");
            g_guard_cv.wait(lk);
        }
        g_guard_busy[c->r[0]] = std::this_thread::get_id();
        c->r[0] = 1; } END,
    F(__cxa_guard_release) {
        std::lock_guard<std::mutex> lk(g_guard_mu);
        st32(c->r[0], 1);
        g_guard_busy.erase(c->r[0]);
        g_guard_cv.notify_all(); } END,
    F(__cxa_guard_abort) {
        std::lock_guard<std::mutex> lk(g_guard_mu);
        g_guard_busy.erase(c->r[0]);
        g_guard_cv.notify_all(); } END,
    F(__cxa_atexit) { g_atexit.push_back({c->r[0], c->r[1]}); c->r[0] = 0; } END,
    F(__aeabi_atexit) { g_atexit.push_back({c->r[1], c->r[0]}); c->r[0] = 0; } END,
    F(__cxa_finalize) {
        while (!g_atexit.empty()) {
            AtExit e = g_atexit.back();
            g_atexit.pop_back();
            guest_invoke(c, e.fn, {e.arg});
        } } END,
    F(__gnu_Unwind_Find_exidx) { st32(c->r[1], g_exidx_count); c->r[0] = g_exidx_start; } END,
    F(__errno) c->r[0] = g_errno; END,
    F(__system_property_get) {  // no properties set
        stub_hit("__system_property_get(" + gstr(c->r[0]) + ") -> empty");
        st8(c->r[1], 0); c->r[0] = 0; } END,
    F(qsort) { QS q{c, c->r[3]}; if (c->r[1] > 1 && c->r[2]) q.sort(c->r[0], c->r[1], c->r[2]); } END,
    F(lrand48) {
        g_rand48 = (0x5DEECE66Dull * g_rand48 + 0xB) & 0xFFFFFFFFFFFFull;
        c->r[0] = (uint32_t)(g_rand48 >> 17); } END,

    // ---- time ----
    F(time) {
        uint32_t t = (uint32_t)std::time(nullptr);
        if (c->r[0]) st32(c->r[0], t);
        c->r[0] = t; } END,
    F(gettimeofday) {
        auto us = std::chrono::duration_cast<std::chrono::microseconds>(
                      std::chrono::system_clock::now().time_since_epoch()).count();
        if (c->r[0]) { st32(c->r[0], (uint32_t)(us / 1000000)); st32(c->r[0] + 4, (uint32_t)(us % 1000000)); }
        c->r[0] = 0; } END,
    F(clock_gettime) {
        long long ns = c->r[0] == 0
            ? std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::system_clock::now().time_since_epoch()).count()
            : std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
        st32(c->r[1], (uint32_t)(ns / 1000000000)); st32(c->r[1] + 4, (uint32_t)(ns % 1000000000));
        c->r[0] = 0; } END,
    F(clock) c->r[0] = (uint32_t)((double)std::clock() * 1000000.0 / CLOCKS_PER_SEC); END,  // bionic CLOCKS_PER_SEC = 1e6
    F(usleep) {
        uint32_t us = g_usleep_filter ? g_usleep_filter(c->r[14], c->r[0]) : c->r[0];
        std::this_thread::sleep_for(std::chrono::microseconds(us));
        c->r[0] = 0; } END,
    F(sched_yield) { std::this_thread::yield(); c->r[0] = 0; } END,
    F(gmtime_r) {
        std::lock_guard<std::mutex> lk(g_time_mu);
        std::time_t t = (int32_t)ld32(c->r[0]);
        std::tm* r = std::gmtime(&t);
        if (!r) { c->r[0] = 0; return; }
        put_tm(c->r[1], *r);
        c->r[0] = c->r[1]; } END,
    F(localtime) {
        std::lock_guard<std::mutex> lk(g_time_mu);
        std::time_t t = (int32_t)ld32(c->r[0]);
        std::tm* r = std::localtime(&t);
        if (!r) { c->r[0] = 0; return; }
        put_tm(g_localtime_buf, *r);
        c->r[0] = g_localtime_buf; } END,
    F(mktime) {
        std::lock_guard<std::mutex> lk(g_time_mu);
        std::tm t = get_tm(c->r[0]);
        std::time_t r = std::mktime(&t);
        if (r != (std::time_t)-1) put_tm(c->r[0], t);
        c->r[0] = (uint32_t)(int32_t)r; } END,
};

// Imports deliberately not implemented yet: calling one logs its name and aborts.
// (Empty since M7: every import has a host implementation or an explicit failing stub.)
const char* const kUnimplemented[] = {nullptr};

void unimplemented_import(CPUState* c, uint32_t index) {
    fatal(c, "unimplemented import called: " + g_names[index]);
}

}  // namespace

extern GuestMemory* g_threads_mem;  // guest_threads.cpp

static std::mutex g_rt_mu;
uint32_t runtime_alloc(uint32_t size) {
    std::lock_guard<std::mutex> lk(g_rt_mu);
    return rt_alloc(size);
}

static std::mutex g_host_fn_mu;
uint32_t register_host_function(const std::string& name, void (*fn)(CPUState*)) {
    std::lock_guard<std::mutex> lk(g_host_fn_mu);
    uint32_t idx = (uint32_t)g_by_index.size();
    // the last trampoline slots are reserved as sentinel return addresses
    if (idx >= kImportCodeSize / kImportCodeStride - 8) {
        std::fprintf(stderr, "*** out of host function trampolines\n");
        std::abort();
    }
    g_by_index.push_back(fn);  // capacity reserved in imports_init: readers never see a reallocation
    g_names.push_back(name);
    g_implemented.push_back(true);
    g_nfuncs.store(idx + 1, std::memory_order_release);
    return kImportCodeBase + idx * kImportCodeStride;
}
void import_fatal(CPUState* c, const std::string& msg) { fatal(c, msg); }

uint32_t import_arg(CPUState* c, int i) { return A(c, i); }
std::string guest_string(uint32_t p) { return gstr(p); }
uint32_t guest_malloc(uint32_t size) { return HEAP.alloc(size); }
void guest_free(uint32_t p) {
    if (p && !HEAP.free(p)) {
        std::fprintf(stderr, "*** guest_free of a pointer not from the heap: 0x%08x\n", p);
        std::abort();
    }
}
uint32_t guest_strdup(const std::string& s) {
    uint32_t p = HEAP.alloc((uint32_t)s.size() + 1);
    if (!p) {
        std::fprintf(stderr, "*** guest heap exhausted\n");
        std::abort();
    }
    std::memcpy(H(p), s.c_str(), s.size() + 1);
    return p;
}
void set_guest_errno(uint32_t e) { st32(g_errno, e); }
std::string guest_format_regs(CPUState* c, uint32_t fmt, int first) { return gformat(c, fmt, reg_args(c, first)); }
std::string guest_format_va(CPUState* c, uint32_t fmt, uint32_t ap) { return gformat(c, fmt, va_args(c, ap)); }
uint32_t sl_iid(const std::string& name) {
    auto it = g_sl_iids.find(name);
    return it == g_sl_iids.end() ? 0 : it->second;
}
int guest_scan(CPUState* c, const std::string& in, uint32_t fmt, int first) { return gscan(c, in, fmt, reg_args(c, first)); }
void autorace_note(const std::string& line);  // autorace.cpp: the automated race counts watched texts
void host_log(const std::string& s) { write_out(stderr, s); autorace_note(s); }
static std::mutex g_stub_mu;
static std::unordered_map<std::string, uint64_t> g_stubs;
void stub_hit(const std::string& key) {
    std::lock_guard<std::mutex> lk(g_stub_mu);
    ++g_stubs[key];
}
std::vector<std::pair<std::string, uint64_t>> stub_report() {
    std::lock_guard<std::mutex> lk(g_stub_mu);
    std::vector<std::pair<std::string, uint64_t>> v(g_stubs.begin(), g_stubs.end());
    std::sort(v.begin(), v.end(), [](auto& a, auto& b) { return a.second != b.second ? a.second > b.second : a.first < b.first; });
    return v;
}
bool stdio_std_stream(uint32_t file, FILE** out) {  // used by guest_io.cpp
    if (file == g_sF + 84) { *out = stdout; return true; }
    if (file == g_sF + 168) { *out = stderr; return true; }
    return false;
}

// The sentinel return address used by guest_invoke: an unused trampoline slot (never executed).
static constexpr uint32_t kInvokeReturn = kImportCodeBase + kImportCodeSize - 8;

static uint64_t g_invokes = 0;
uint64_t guest_invoke_count() { return g_invokes; }

uint32_t (*g_usleep_filter)(uint32_t lr, uint32_t us) = nullptr;

uint32_t guest_invoke(CPUState* c, uint32_t fn, std::initializer_list<uint32_t> args) {
    ++g_invokes;
    CPUState saved = *c;
    // AAPCS: words 0-3 in r0-r3, the rest on the stack (sp 8-byte aligned at the call)
    uint32_t n = (uint32_t)args.size();
    if (n > 4)
        c->r[13] = (c->r[13] - 4 * (n - 4)) & ~7u;
    uint32_t i = 0;
    for (uint32_t a : args) {
        if (i < 4) c->r[i] = a;
        else st32(c->r[13] + 4 * (i - 4), a);
        ++i;
    }
    c->r[14] = kInvokeReturn;
    guest_call(c, fn);
    if (c->r[15] != kInvokeReturn)
        guest_bad_return(c, kInvokeReturn, fn);
    uint32_t r = c->r[0];
    *c = saved;
    return r;
}

bool imports_init(GuestMemory& mem, const LoadedImage& img, std::string* err) {
    if (!mem.map(kRuntimeDataBase, kRuntimeDataSize, "runtime_data", err))
        return false;
    if (!HEAP.init(&mem, kHeapBase, kHeapLimit, err))
        return false;
    g_errno = rt_alloc(4);
    g_strerror_buf = rt_alloc(256);
    g_localtime_buf = rt_alloc(44);
    g_exidx_start = img.exidx_start;
    g_exidx_count = img.exidx_size / 8;

    std::unordered_map<std::string, ImportFn> impl;
    for (const Def& d : kImplemented)
        impl[d.name] = d.fn;
    for (auto table : {sync_imports(), thread_imports(), io_imports(), ndk_imports(), app_hook_imports(),
                       host_config().gl == HostConfig::Gl::kHost ? gles_host_imports() : gles_null_imports(),
                       opensl_imports()})
        for (const ImportDef& d : table)
            if (!impl.emplace(d.name, d.fn).second) {
                *err = std::string("import implemented twice: ") + d.name;
                return false;
            }
    g_threads_mem = &mem;
    std::unordered_map<std::string, bool> unimpl;
    for (const char* n : kUnimplemented)
        if (n) {
            if (impl.count(n)) {
                *err = std::string("import both implemented and listed as unimplemented: ") + n;
                return false;
            }
            unimpl[n] = true;
        }

    uint32_t ncode = 0;
    for (const ImportEntry& e : img.imports)
        if (e.kind == ImportEntry::kCode)
            ++ncode;
    constexpr uint32_t kMaxFns = kImportCodeSize / kImportCodeStride;
    g_by_index.reserve(kMaxFns);
    g_names.reserve(kMaxFns);
    g_by_index.assign(ncode, nullptr);
    g_names.assign(ncode, "");
    g_implemented.assign(ncode, false);
    g_nfuncs = ncode;
    g_nlib = ncode;
    for (const ImportEntry& e : img.imports) {
        if (e.kind == ImportEntry::kData) {
            uint32_t a = e.guest_addr;
            if (e.name == "__sF") {
                g_sF = a;  // three bionic FILE structs of 84 bytes: stdin, stdout, stderr (zeroed)
            } else if (e.name == "__stack_chk_guard") {
                mem.write32(a, 0x5A3C96E1u);  // fixed canary; only its consistency matters
            } else if (e.name == "_tolower_tab_" || e.name == "_toupper_tab_") {
                // bionic: const short* _tolower_tab_ -> 257 shorts: [0] = EOF, [c + 1] = mapping of c
                bool lower = e.name == "_tolower_tab_";
                uint32_t tab = a + 16;
                mem.write32(a, tab);
                int16_t v = -1;
                std::memcpy(mem.host(tab), &v, 2);
                for (int ch = 0; ch < 256; ++ch) {
                    int16_t m = (int16_t)ch;
                    if (lower && ch >= 'A' && ch <= 'Z') m = (int16_t)(ch + 32);
                    if (!lower && ch >= 'a' && ch <= 'z') m = (int16_t)(ch - 32);
                    std::memcpy(mem.host(tab + 2 + 2 * ch), &m, 2);
                }
            } else if (e.name.rfind("SL_IID_", 0) == 0) {
                // const SLInterfaceID = pointer to a 16-byte id. Our own unique values: the OpenSL
                // shim compares interface ids by pointer/content it created itself.
                uint32_t id = a + 16;
                mem.write32(a, id);
                for (int k = 0; k < 16; ++k)
                    mem.host(id)[k] = (uint8_t)(e.sym_index >> (8 * (k % 4))) ^ (uint8_t)(0x5A + k);
                g_sl_iids[e.name] = id;
            } else if (e.name == "g_hostPeerID" || e.name == "g_myPeerID" || e.name == "g_stateKey" ||
                       e.name == "g_resolvedVersion") {
                // JNI-bridge netplay globals: left zeroed (networking is stubbed)
            } else {
                *err = "data import with no fake object: " + e.name;
                return false;
            }
            continue;
        }
        uint32_t idx = (e.guest_addr - kImportCodeBase) / kImportCodeStride;
        g_names[idx] = e.name;
        auto it = impl.find(e.name);
        if (it != impl.end()) {
            g_by_index[idx] = it->second;
            g_implemented[idx] = true;
        } else if (!unimpl.count(e.name)) {
            *err = "import in neither the implemented nor the unimplemented list: " + e.name;
            return false;
        }
    }
    android::jni_init();  // JavaVM/JNIEnv tables (needs the trampolines above)
    overrides_install();
    return true;
}

size_t imports_count() { return g_nlib; }
ImportInfo import_info(size_t i) { return {g_names[i].c_str(), (bool)g_implemented[i]}; }
uint32_t imports_errno_addr() { return g_errno; }
uint32_t imports_sF_addr() { return g_sF; }

}  // namespace guest

namespace guest {
static FILE* g_trace = nullptr;
static std::atomic<uint64_t> g_import_calls{0};  // (counted once asked for - the desktop tests: every thread's calls wrote this one word)
static std::atomic<bool> g_count_calls{false};
static thread_local int32_t t_last_import = -1;
const char* imports_last_name() { return t_last_import < 0 ? "(none)" : g_names[t_last_import].c_str(); }
static thread_local std::string t_label;
void guest_thread_relabel(const std::string& name);  // guest_threads.cpp
void set_thread_label(const std::string& name) {
    t_label = name;
    guest_thread_relabel(name);
}
const char* thread_label() { return t_label.empty() ? "(unnamed)" : t_label.c_str(); }
void imports_set_trace(FILE* f) { g_trace = f; }
uint64_t imports_call_count() { g_count_calls = true; return g_import_calls; }
void guest_heap_stats(uint64_t* bytes, uint64_t* blocks) {
    *bytes = HEAP.bytes_in_use();
    *blocks = HEAP.blocks_in_use();
}
}  // namespace guest

namespace guest {
namespace {
constexpr uint32_t kImportTimers = 2048;
std::atomic<bool> g_import_sampling{false};
std::atomic<uint64_t> g_import_ns[kImportTimers], g_import_n[kImportTimers];
std::mutex g_tname_mu;
std::map<uint32_t, std::string> g_tnames;  // guest thread -> the game's name for it
std::atomic<uint32_t> g_tnames_version{0};
thread_local uint32_t t_tnames_version = 0;
// (Darwin names only the calling thread: a name given from another thread is applied when this one is next sampled)
void apply_thread_name() {
    t_tnames_version = g_tnames_version.load();
#if defined(__APPLE__)
    std::lock_guard<std::mutex> lk(g_tname_mu);
    auto it = g_tnames.find(guest_thread_self());
    if (it != g_tnames.end()) pthread_setname_np(it->second.c_str());
#endif
}
}  // namespace

void guest_name_thread(uint32_t guest_thread, const char* name) {
    {
        std::lock_guard<std::mutex> lk(g_tname_mu);
        g_tnames[guest_thread] = name;
    }
    ++g_tnames_version;
    host_log((std::string("[cpu] thread named ") + name + "\n").c_str());
}

void guest_import_sample(bool on) {
    if (on)
        for (uint32_t k = 0; k < kImportTimers; ++k) g_import_ns[k] = 0, g_import_n[k] = 0;
    g_import_sampling = on;
}

void guest_import_report(double seconds) {
    std::vector<std::pair<uint64_t, uint32_t>> rows;
    const uint32_t n = std::min<uint32_t>(g_nfuncs.load(), kImportTimers);
    double gl_ms = 0;
    for (uint32_t k = 0; k < n; ++k) {
        const uint64_t ns = g_import_ns[k].load();
        if (!ns) continue;
        rows.emplace_back(ns, k);
        if (g_names[k].rfind("gl", 0) == 0 || g_names[k].rfind("egl", 0) == 0) gl_ms += (double)ns / 1e6 / seconds;
    }
    std::sort(rows.rbegin(), rows.rend());
    char b[120];
    std::snprintf(b, sizeof b, "[cpu] imports per s: all GL %.0f ms;", gl_ms);
    std::string line = b;
    int shown = 0;
    for (auto& r : rows) {
        const std::string& name = g_names[r.second];
        // (time asleep, not work)
        if (name.find("wait") != std::string::npos || name.find("sleep") != std::string::npos || name.find("poll") != std::string::npos ||
            name.find("join") != std::string::npos || name == "ALooper_pollAll")
            continue;
        std::snprintf(b, sizeof b, " %s %.1f ms x%.0f", name.c_str(), (double)r.first / 1e6 / seconds, (double)g_import_n[r.second].load() / seconds);
        line += b;
        if (++shown == 14) break;
    }
    host_log((line + "\n").c_str());
}
}  // namespace guest

extern "C" void guest_import_call(CPUState* c, uint32_t index) {
    using namespace guest;
    if (index >= g_nfuncs.load(std::memory_order_acquire))
        guest_trap(c, c->r[14], "call to an import trampoline with no import");
    if (g_count_calls.load(std::memory_order_relaxed)) ++g_import_calls;
    t_last_import = (int32_t)index;
    static std::atomic<uint32_t> next_tag{0};
    uint32_t tag = 0;
    if (g_trace) {
        static thread_local uint32_t t_tag = next_tag++;
        tag = t_tag;
    }
    if (g_trace)
        std::fprintf(g_trace, "[t%u] import %s(0x%x, 0x%x, 0x%x, 0x%x) lr=0x%08x\n", tag, g_names[index].c_str(),
                     c->r[0], c->r[1], c->r[2], c->r[3], c->r[14]);
    if (!g_by_index[index])
        unimplemented_import(c, index);
    if (g_import_sampling.load(std::memory_order_relaxed) && index < kImportTimers) {
        if (t_tnames_version != g_tnames_version.load(std::memory_order_relaxed)) apply_thread_name();
        const uint64_t t0 = fast_ticks();
        g_by_index[index](c);
        g_import_ns[index] += (uint64_t)((double)(fast_ticks() - t0) * fast_tick_ns());
        ++g_import_n[index];
    } else {
        g_by_index[index](c);
    }
    if (g_trace)
        std::fprintf(g_trace, "[t%u]   %s -> r0=0x%x r1=0x%x\n", tag, g_names[index].c_str(), c->r[0], c->r[1]);
    c->r[15] = c->r[14];
}
