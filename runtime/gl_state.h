// Cheap answers to the GL state our per-draw hooks ask about, and CPU timers for the log (owner, 2026-11-03: CPU heat).
// gl_state_get: blend enable, depth test, depth write, blend destination and the index buffer binding, kept from the game's own
// calls (gles_host.cpp) instead of a driver query per draw. The host passes that change them restore them. Every 256th read also
// asks the driver: a difference is logged ([glcache]) and corrected, so a stale value cannot last.
#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>

#include "fast_clock.h"

namespace guest {

int gl_state_get(uint32_t pname);  // render thread; GL_BLEND, GL_DEPTH_TEST, GL_DEPTH_WRITEMASK, GL_BLEND_DST_RGB, GL_ELEMENT_ARRAY_BUFFER_BINDING

enum PerfTimer { kPerfDrawHook, kPerfDrawDriver, kPerfSwap, kPerfPhysics, kPerfShadowMaps, kPerfEffects, kPerfCount };  // (shadow maps / effects: inside the draw hooks)
extern std::atomic<uint64_t> g_perf_ns[kPerfCount];
extern std::atomic<uint64_t> g_perf_draws;
// Called on the frame thread after every frame (the stutter log): its frame number, length, and whether a race is loaded.
// The iOS hitch profiler (ios_profiler.mm) sets it; null elsewhere.
extern void (*g_frame_end_hook)(uint64_t frame, double ms, bool racing);
// gles_host.cpp: this draw's colour texture is on the glow list (kGlowTextureKeys): gl_shadows tags it emissive
bool glow_texture_draw();
struct PerfScope {
    PerfTimer t;
    uint64_t t0 = fast_ticks();
    explicit PerfScope(PerfTimer which) : t(which) {}
    ~PerfScope() {
        g_perf_ns[t].fetch_add((uint64_t)((double)(fast_ticks() - t0) * fast_tick_ns()), std::memory_order_relaxed);
    }
};

// Time inside each imported function (GL, libc, ...), in a 2 s window of each 30 s so that the timing does not skew itself:
// guest_import_sample(true / false) around the window, then the busiest as one log line (imports.cpp).
void guest_import_sample(bool on);
void guest_import_report(double seconds);
void guest_name_thread(uint32_t guest_thread, const char* name);  // the game's pthread_setname_np: shows in the [cpu] lines

}  // namespace guest
