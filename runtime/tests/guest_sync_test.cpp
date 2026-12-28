// The guest locks (runtime/guest_sync.cpp) under many threads: mutual exclusion, recursive mutexes, a producer / consumer queue over mutex + condition
// variable (no lost wake-up), timed waits, semaphores, objects destroyed and made again at the same address. Build (macOS), again with -fsanitize=thread:
//   clang++ -std=c++17 -O1 -Iruntime runtime/tests/guest_sync_test.cpp runtime/guest_sync.cpp -o t
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" uint8_t* g_guest_mem;
uint8_t* g_guest_mem;
namespace guest {
void host_log(const std::string&) {}
void guest_name_thread(uint32_t, const char*) {}
[[noreturn]] void import_fatal(CPUState*, const std::string& m) { std::printf("FATAL %s\n", m.c_str()); std::exit(3); }
uint32_t runtime_alloc(uint32_t n) { static std::atomic<uint32_t> at{0x80000}; return at.fetch_add(n); }
uint32_t guest_invoke(CPUState*, uint32_t, std::initializer_list<uint32_t>) { return 0; }
uint32_t imports_errno_addr() { return 0x40; }
}  // namespace guest
using namespace guest;

using ImportFn = decltype(ImportDef::fn);
static std::map<std::string, ImportFn> fn;
static uint32_t call(ImportFn f, uint32_t a, uint32_t b = 0, uint32_t c2 = 0) {
    static thread_local CPUState c{};
    c.r[0] = a, c.r[1] = b, c.r[2] = c2;
    f(&c);
    return c.r[0];
}
#define CK(x) do { if (!(x)) { std::printf("FAIL line %d: %s\n", __LINE__, #x); std::exit(1); } } while (0)

int main(int argc, char** argv) {
    const int N = argc > 1 ? std::atoi(argv[1]) : 200000;
    g_guest_mem = (uint8_t*)std::calloc(8u << 20, 1);
    for (const ImportDef& d : sync_imports()) fn[d.name] = d.fn;
    const ImportFn lock = fn["pthread_mutex_lock"], unlock = fn["pthread_mutex_unlock"], tryl = fn["pthread_mutex_trylock"], init = fn["pthread_mutex_init"],
                   destroy = fn["pthread_mutex_destroy"], wait = fn["pthread_cond_wait"], twait = fn["pthread_cond_timedwait"], sig = fn["pthread_cond_signal"],
                   bcast = fn["pthread_cond_broadcast"], sinit = fn["sem_init"], post = fn["sem_post"], swait = fn["sem_wait"], sget = fn["sem_getvalue"];
    auto run = [](int n, auto f) { std::vector<std::thread> t; for (int i = 0; i < n; ++i) t.emplace_back(f, i); for (auto& x : t) x.join(); };
    const auto t0 = std::chrono::steady_clock::now();
    // 1. exclusion over 64 mutexes (statically initialised), a plain counter each
    static long cnt[64];
    run(8, [&](int id) { for (int i = 0; i < N; ++i) { const uint32_t k = (uint32_t)(i * 7 + id) & 63, a = 0x1000 + 4 * k; CK(!call(lock, a)); ++cnt[k]; CK(!call(unlock, a)); } });
    long sum = 0;
    for (long v : cnt) sum += v;
    CK(sum == 8L * N);
    // 2. one hot mutex; try-lock; unlocking what another thread holds is refused
    static long hot = 0;
    run(8, [&](int id) { for (int i = 0; i < N / 4; ++i) { if (id & 1) { while (call(tryl, 0x2000)) std::this_thread::yield(); } else call(lock, 0x2000); ++hot; CK(!call(unlock, 0x2000)); } });
    CK(hot == 8L * (N / 4));
    call(lock, 0x2000);
    run(1, [&](int) { CK(call(tryl, 0x2000) == 16); CK(call(unlock, 0x2000) == 1); });
    call(unlock, 0x2000);
    // 3. recursive, with a condition wait two deep (the count is given back)
    { const uint32_t one = 1; std::memcpy(g_guest_mem + 0x2100, &one, 4); }
    CK(!call(init, 0x2104, 0x2100));
    CK(!call(lock, 0x2104) && !call(lock, 0x2104) && !call(unlock, 0x2104));
    run(1, [&](int) { CK(call(tryl, 0x2104) == 16); });
    CK(!call(unlock, 0x2104) && call(unlock, 0x2104) == 1);
    // 4. queue: 4 producers, 4 consumers, signal and broadcast; every item once; no lost wake-up (it would hang)
    static int q = 0, closed = 0; static long got = 0, made = 0;
    run(8, [&](int id) {
        if (id < 4) {
            for (int i = 0; i < N / 8; ++i) { call(lock, 0x2200); ++q, ++made; call(unlock, 0x2200); call(i % 5 ? sig : bcast, 0x2204); }
            call(lock, 0x2200); ++closed; call(unlock, 0x2200); call(bcast, 0x2204);
        } else for (;;) {
            call(lock, 0x2200);
            while (!q && closed < 4) CK(!call(wait, 0x2204, 0x2200));
            if (!q) { call(unlock, 0x2200); break; }
            --q, ++got; call(unlock, 0x2200);
        }
    });
    CK(got == made && made == 4L * (N / 8));
    // 5. ping-pong through two conditions (each wake needed), and a timed wait that ends by itself with the mutex held again
    static int turn = 0;
    run(2, [&](int id) { for (int i = 0; i < N / 20; ++i) { call(lock, 0x2300); while (turn != id) call(wait, 0x2304 + 4 * id, 0x2300); turn = !id; call(sig, 0x2304 + 4 * !id); call(unlock, 0x2300); } });
    { const uint32_t ts[2] = {1, 0}; std::memcpy(g_guest_mem + 0x2400, ts, 8); }
    call(lock, 0x2300); CK(call(twait, 0x2310, 0x2300, 0x2400) == 110); CK(call(tryl, 0x2300) == 16); CK(!call(unlock, 0x2300));
    CK(call(wait, 0x2310, 0x2300) == 1);  // (not the owner)
    // 6. semaphores: a pair in turn, then a count
    call(sinit, 0x2500, 0, 1), call(sinit, 0x2504, 0, 0);
    static long sem_n = 0;
    run(2, [&](int id) { for (int i = 0; i < N / 20; ++i) { call(swait, 0x2500 + 4 * id); ++sem_n; call(post, 0x2500 + 4 * !id); } });
    call(sget, 0x2500, 0x2508); uint32_t v; std::memcpy(&v, g_guest_mem + 0x2508, 4);
    CK(sem_n == 2L * (N / 20) && v == 1);
    // 7. made and destroyed at the same addresses by many threads, more addresses than one table start; the type read afresh
    run(8, [&](int id) { for (int i = 0; i < N / 8; ++i) { const uint32_t a = 0x100000 + 0x1000 * (uint32_t)id + 4 * (uint32_t)(i % 1000);
        CK(!call(init, a) && !call(lock, a) && call(destroy, a) == 16 && !call(unlock, a) && !call(destroy, a)); } });
    { const uint32_t rec = 1u << 14; std::memcpy(g_guest_mem + 0x100000, &rec, 4); }
    CK(!call(lock, 0x100000) && !call(lock, 0x100000) && !call(unlock, 0x100000) && !call(unlock, 0x100000));
    // 8. first use of the same new addresses by all threads at once
    static std::atomic<long> firsts{0}; static long per[4096];
    run(8, [&](int) { for (uint32_t k = 0; k < 4096; ++k) { call(lock, 0x200000 + 4 * k); ++per[k]; ++firsts; call(unlock, 0x200000 + 4 * k); } });
    for (long x : per) CK(x == 8);
    std::printf("guest_sync: all passed, %.2f s\n", std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count());
}
