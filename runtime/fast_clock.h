// A clock cheap enough to read around every draw: the CPU's own counter (2026-12-24, the optimisation pass: steady_clock's mach_continuous_time was 2.5 % of the
// drawing thread, from the per-draw log timers alone). Differences only; not for anything that must run on through sleep.
#pragma once
#include <chrono>
#include <cstdint>

namespace guest {
inline uint64_t fast_ticks() {
#if defined(__aarch64__) && !defined(_MSC_VER)
    uint64_t t;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(t));
    return t;
#else
    return (uint64_t)std::chrono::steady_clock::now().time_since_epoch().count();
#endif
}
inline double fast_tick_ns() {  // nanoseconds a tick
#if defined(__aarch64__) && !defined(_MSC_VER)
    static const double k = [] {
        uint64_t f;
        __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(f));
        return 1e9 / (double)f;
    }();
    return k;
#else
    static const double k = 1e9 * std::chrono::steady_clock::period::num / std::chrono::steady_clock::period::den;
    return k;
#endif
}
inline double fast_ms_since(uint64_t t0) { return (double)(fast_ticks() - t0) * fast_tick_ns() * 1e-6; }
}  // namespace guest
