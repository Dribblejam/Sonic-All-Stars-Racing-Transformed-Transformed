// Desktop front end: plays the part of the Android framework for the recompiled game.
//
//   1. load the library, run its 121 constructors (as dlopen would)
//   2. build an ANativeActivity and call ANativeActivity_onCreate (starts the glue thread -> android_main)
//   3. drive the lifecycle the way Android does at launch: onStart, onResume, onNativeWindowCreated,
//      onInputQueueCreated, onWindowFocusChanged(1)
//   4. act as the Java side: call the registered OBBVerified(true) once android_main has registered it
//   5. let the game run until it has presented --frames frames, then report and exit
//
// Rendering goes to a window through ANGLE (--gl angle, default) or nowhere (--gl null, headless).
//
// usage: saart_run <lib.so> [--frames N] [--timeout S] [--fps F] [--size WxH] [--gl angle|null] [--gl-check]
//                            [--screenshot N:file.png]... [--tap N:x,y]... [--click N:x,y]...
//                            [--vk N:KEY[:FRAMES]]... [--stubs FILE]
//                            [--trace-imports FILE] [--trace-jni] [--trace-files]
//                            [--dump-textures DIR] [--gl-trace N:DIR]  (shader sources + draw log of frame N)
//                            [--ssao off|on|debug] [--ssao-strength F] [--ssao-radius F] [--ssao-power F] [--ssao-scale 1|2]
//                            [--ssao-at N:MODE]... (host SSAO, default on; F10 cycles it)
//                            [--show-fps]  (frame-rate counter, top right)
//                            [--shadows off|on|debug]  (host sun shadows, prototype; default off)
//                            [--original-physics]  (30 Hz race physics and the game's ms-truncated frame clock)
//                            [--original-loading]  (keep the race loading screen's 20 s minimum)
//                            [@FILE]  (more arguments, whitespace-separated, read from FILE)
// Input: mouse = touch, keyboard/XInput = Android gamepad (desktop_window_win32.cpp). For tests,
// --tap/--click/--vk script input at given frames.
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <algorithm>
#include <atomic>
#include <cctype>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "android/android.h"
#include "audio_sink.h"
#include "desktop_window.h"
#include "game_app.h"
#include "gl_bridge.h"
#include "host_config.h"
#include "imports.h"
#include "lifted_rt.h"

void install_crash_handler();   // crash_handler.cpp
void install_text_rasterizer(); // text_win32.cpp
void install_audio_output();    // audio_wasapi.cpp
void install_thread_tracking();           // crash_handler.cpp
std::string guest_threads_report();       // crash_handler.cpp
uint64_t host_private_bytes();            // crash_handler.cpp

namespace {

std::mutex g_mu;
std::condition_variable g_cv;
uint64_t g_target_frames = 3;
bool g_done = false;
double g_fps = 60;  // present pacing (a device swaps at vsync); 0 = unthrottled
std::chrono::steady_clock::time_point g_next_present;
// Scripted input for tests. --tap injects a touch directly into the game's input queue; --click and
// --vk post window messages, so they take the same path as real mouse/keyboard input.
struct Scripted {
    enum Kind { kTap, kClick, kKey, kDrag } kind;
    uint64_t frame, frames;  // start frame, held for `frames`
    int x, y, vk;
    int x2 = 0, y2 = 0;      // kDrag: moves from (x, y) to (x2, y2) over the first quarter, then holds
};
std::vector<Scripted> g_script;
std::atomic<int64_t> g_last_frame_ns{0};  // steady clock, for the hang watchdog
// --peek N:ADDR[:f]: print a guest word (or float) at frame N (debugging)
struct Peek {
    uint64_t frame;
    uint32_t addr;
    bool as_float;
};
std::vector<Peek> g_peeks;
// --poke N:ADDR:VALUE: write a guest word at frame N (debugging, crash-report tests)
struct Poke {
    uint64_t frame;
    uint32_t addr, value;
};
std::vector<Poke> g_pokes;
std::vector<std::pair<uint64_t, int>> g_aniso_at;  // --aniso-at N:LEVEL
std::vector<std::pair<uint64_t, int>> g_ssao_at;   // --ssao-at N:MODE
std::pair<uint64_t, double> g_sim_hang{0, 0};      // --simulate-hang N:SECONDS (tests the hang watchdog)
std::pair<uint64_t, double> g_pause_at{0, 0};      // --pause-at N:SECONDS (tests backgrounding: pause, wait, resume)
FILE* g_trace_file = nullptr;
uint64_t g_trace_from = 0;  // start the import trace at this frame (0 = from the start)

int parse_vk(const std::string& s) {
    static const struct { const char* name; int vk; } names[] = {
        {"LEFT", 0x25}, {"UP", 0x26}, {"RIGHT", 0x27}, {"DOWN", 0x28}, {"ENTER", 0x0D}, {"ESC", 0x1B},
        {"SPACE", 0x20}, {"TAB", 0x09}, {"BACK", 0x08}};
    for (auto& n : names)
        if (s == n.name) return n.vk;
    if (s.size() == 1) return (unsigned char)std::toupper((unsigned char)s[0]);
    return (int)std::strtol(s.c_str(), nullptr, 0);
}

void on_frame(uint64_t n) {
    if (g_sim_hang.first && n == g_sim_hang.first) {  // stall the presenting guest thread inside eglSwapBuffers
        std::fprintf(stderr, "[host] simulated hang: frame %llu, %.0f s\n", (unsigned long long)n, g_sim_hang.second);
        std::this_thread::sleep_for(std::chrono::duration<double>(g_sim_hang.second));
    }
    for (const Poke& pk : g_pokes)
        if (n == pk.frame) {
            std::fprintf(stderr, "[poke] frame %llu [0x%08x] = 0x%08x\n", (unsigned long long)n, pk.addr, pk.value);
            std::memcpy(g_guest_mem + pk.addr, &pk.value, 4);
        }
    for (auto& e : g_aniso_at)
        if (n == e.first) guest::gl_set_aniso(e.second);
    for (auto& e : g_ssao_at)
        if (n == e.first) guest::gl_set_ssao(e.second);
    for (const Peek& pk : g_peeks)
        if (n == pk.frame) {
            uint32_t v;
            std::memcpy(&v, g_guest_mem + pk.addr, 4);
            float f;
            std::memcpy(&f, &v, 4);
            if (pk.as_float) std::fprintf(stderr, "[peek] frame %llu [0x%08x] = %g\n", (unsigned long long)n, pk.addr, f);
            else std::fprintf(stderr, "[peek] frame %llu [0x%08x] = 0x%08x (%u)\n", (unsigned long long)n, pk.addr, v, v);
        }
    if (g_trace_file && g_trace_from && n == g_trace_from) guest::imports_set_trace(g_trace_file);
    if (g_pause_at.first && n == g_pause_at.first) app::request_pause();
    for (const Scripted& e : g_script) {
        if (e.kind == Scripted::kDrag && n > e.frame && n < e.frame + e.frames) {
            uint64_t span = std::max<uint64_t>(1, e.frames / 4), k = std::min<uint64_t>(n - e.frame, span);
            desktop_window_post_move(e.x + (int)((e.x2 - e.x) * (double)k / span), e.y + (int)((e.y2 - e.y) * (double)k / span));
        }
        bool start = n == e.frame, end = n == e.frame + e.frames;
        if (!start && !end) continue;
        switch (e.kind) {
        case Scripted::kTap:
            if (start) std::fprintf(stderr, "[host] tap (%d, %d) at frame %llu\n", e.x, e.y, (unsigned long long)n);
            guest::android::push_touch(start ? 0 : 1, 0, (float)e.x, (float)e.y);
            break;
        case Scripted::kClick:
            if (start) std::fprintf(stderr, "[host] click (%d, %d) at frame %llu\n", e.x, e.y, (unsigned long long)n);
            desktop_window_post_click(e.x, e.y, start);
            break;
        case Scripted::kDrag:
            if (start) std::fprintf(stderr, "[host] drag (%d, %d) -> (%d, %d) at frame %llu\n", e.x, e.y, e.x2, e.y2, (unsigned long long)n);
            if (start) desktop_window_post_click(e.x, e.y, true);
            else desktop_window_post_click(e.x2, e.y2, false);
            break;
        case Scripted::kKey:
            if (start) std::fprintf(stderr, "[host] key VK 0x%02x for %llu frames at frame %llu\n", e.vk,
                                    (unsigned long long)e.frames, (unsigned long long)n);
            desktop_window_post_key(e.vk, start);
            break;
        }
    }
    if (g_fps > 0) {
        auto now = std::chrono::steady_clock::now();
        if (n == 1 || g_next_present < now - std::chrono::milliseconds(100)) g_next_present = now;
        g_next_present += std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(1.0 / g_fps));
        std::this_thread::sleep_until(g_next_present);
    }
    g_last_frame_ns = std::chrono::steady_clock::now().time_since_epoch().count();
    if (n >= g_target_frames) {
        std::lock_guard<std::mutex> lk(g_mu);
        g_done = true;
        g_cv.notify_all();
    }
}

double since(std::chrono::steady_clock::time_point t0) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
}

}  // namespace

int main(int argc, char** argv) {
    // @FILE arguments expand to the whitespace-separated words of FILE (long test scripts exceed the Windows
    // command-line limit)
    static std::vector<std::string> words;
    static std::vector<char*> expanded;
    for (int i = 0; i < argc; ++i) {
        if (argv[i][0] == '@' && i > 0) {
            FILE* f = std::fopen(argv[i] + 1, "r");
            if (!f) { std::fprintf(stderr, "cannot read %s\n", argv[i] + 1); return 2; }
            char w[1024];
            while (std::fscanf(f, "%1023s", w) == 1) words.push_back(w);
            std::fclose(f);
        } else {
            words.push_back(argv[i]);
        }
    }
    for (std::string& w : words) expanded.push_back(&w[0]);
    argc = (int)expanded.size();
    argv = expanded.data();
    if (argc < 2) {
        std::printf("usage: %s <lib.so> [--frames N] [--timeout S] [--fps F] [--size WxH] [--gl angle|null] [--gl-check] "
                    "[--screenshot N:file.png]... [--trace-imports FILE] [--trace-jni] [--trace-files]\n", argv[0]);
        return 2;
    }
    install_crash_handler();
    install_thread_tracking();
    install_text_rasterizer();
    guest::HostConfig& cfg = guest::host_config();
    double timeout_s = 120;
    FILE* trace = nullptr;
    std::string stubs_path = "build/run/stubs.txt";
    bool audio = true;
    double health_s = 30, hang_s = 15;
    bool exit_on_hang = false;
    FILE* health = nullptr;  // --health FILE: CSV of the health samples
    cfg.gl = guest::HostConfig::Gl::kHost;
    // desktop quality defaults (runtime/overrides.cpp); --original-quality restores the game's own choice
    cfg.gpu_profile = 4;
    cfg.render_scale = 1.0f;
    cfg.aniso = 16;
    cfg.aniso_force = 16;
    cfg.ui_fit = true;  // host anisotropy on all mipmapped textures (the game's own path is never used)
    cfg.exact_clock = true;     // even frame times (runtime/overrides.cpp)
    cfg.physics_hz = 60;        // race physics at 60 Hz instead of the game's 30
    cfg.fruit_machine_min = 1.0f;  // race loading screen: 1 s minimum instead of the game's 20 s
    cfg.stunt_swipe_fix = true;  // one stunt per mouse/touch swipe at high resolutions (runtime/overrides.cpp)
    cfg.ssao = 1;       // host SSAO (runtime/gl_ssao.cpp; the game's own SSAO is compiled out on Android)
    for (int i = 2; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--frames" && i + 1 < argc) g_target_frames = std::strtoull(argv[++i], nullptr, 10);
        else if (a == "--timeout" && i + 1 < argc) timeout_s = std::atof(argv[++i]);
        else if (a == "--fps" && i + 1 < argc) g_fps = std::atof(argv[++i]);
        else if (a == "--size" && i + 1 < argc) std::sscanf(argv[++i], "%dx%d", &cfg.width, &cfg.height);
        else if (a == "--trace-imports" && i + 1 < argc) trace = std::fopen(argv[++i], "w");
        else if (a == "--gl" && i + 1 < argc) {
            std::string g = argv[++i];
            cfg.gl = g == "null" ? guest::HostConfig::Gl::kNull : guest::HostConfig::Gl::kHost;
        } else if (a == "--gl-check") cfg.gl_check = true;
        else if (a == "--dump-textures" && i + 1 < argc) cfg.dump_textures = argv[++i];
        else if (a == "--ssao" && i + 1 < argc) {  // off | on | debug
            std::string m = argv[++i];
            cfg.ssao = m == "off" ? 0 : m == "debug" ? 2 : 1;
        } else if (a == "--ssao-strength" && i + 1 < argc) cfg.ssao_strength = (float)std::atof(argv[++i]);
        else if (a == "--ssao-radius" && i + 1 < argc) cfg.ssao_radius = (float)std::atof(argv[++i]);
        else if (a == "--ssao-power" && i + 1 < argc) cfg.ssao_power = (float)std::atof(argv[++i]);
        else if (a == "--ssao-scale" && i + 1 < argc) cfg.ssao_scale = std::atoi(argv[++i]);
        else if (a == "--ssao-timing") cfg.ssao_timing = true;
        else if (a == "--ssao-at" && i + 1 < argc) {  // FRAME:MODE (0 off, 1 on, 2 AO only), for same-view A/B tests
            unsigned long long f = 0;
            int m = 0;
            if (std::sscanf(argv[++i], "%llu:%d", &f, &m) != 2) { std::fprintf(stderr, "--ssao-at wants N:MODE\n"); return 2; }
            g_ssao_at.push_back({f, m});
        } else if (a == "--gl-trace" && i + 1 < argc) {  // FRAME:DIR
            std::string s = argv[++i];
            size_t colon = s.find(':');
            if (colon == std::string::npos) { std::fprintf(stderr, "--gl-trace wants FRAME:DIR\n"); return 2; }
            cfg.gl_trace_frame = std::strtoull(s.substr(0, colon).c_str(), nullptr, 10);
            cfg.gl_trace_dir = s.substr(colon + 1);
        }
        else if (a == "--screenshot" && i + 1 < argc) {
            std::string s = argv[++i];
            size_t colon = s.find(':');
            if (colon == std::string::npos) { std::fprintf(stderr, "--screenshot wants N:file.png\n"); return 2; }
            guest::gl_request_screenshot(std::strtoull(s.c_str(), nullptr, 10), s.substr(colon + 1));
        } else if ((a == "--tap" || a == "--click") && i + 1 < argc) {
            Scripted e{a == "--tap" ? Scripted::kTap : Scripted::kClick, 0, 4, 0, 0, 0};
            unsigned long long f = 0;
            unsigned long long hold = 4;
            if (std::sscanf(argv[++i], "%llu:%d,%d:%llu", &f, &e.x, &e.y, &hold) < 3) { std::fprintf(stderr, "%s wants N:x,y\n", a.c_str()); return 2; }
            e.frame = f;
            e.frames = hold;
            g_script.push_back(e);
        } else if (a == "--drag" && i + 1 < argc) {  // N:x1,y1:x2,y2:FRAMES
            Scripted e{Scripted::kDrag, 0, 60, 0, 0, 0};
            unsigned long long f = 0, hold = 60;
            if (std::sscanf(argv[++i], "%llu:%d,%d:%d,%d:%llu", &f, &e.x, &e.y, &e.x2, &e.y2, &hold) < 5) {
                std::fprintf(stderr, "--drag wants N:x1,y1:x2,y2[:FRAMES]\n");
                return 2;
            }
            e.frame = f;
            e.frames = hold;
            g_script.push_back(e);
        } else if (a == "--vk" && i + 1 < argc) {  // N:KEY[:FRAMES], KEY = LEFT/UP/.../a letter/a VK number
            std::string v = argv[++i];
            size_t c1 = v.find(':'), c2 = v.find(':', c1 + 1);
            if (c1 == std::string::npos) { std::fprintf(stderr, "--vk wants N:KEY[:FRAMES]\n"); return 2; }
            Scripted e{Scripted::kKey, std::strtoull(v.c_str(), nullptr, 10), 6, 0, 0,
                       parse_vk(v.substr(c1 + 1, c2 == std::string::npos ? std::string::npos : c2 - c1 - 1))};
            if (c2 != std::string::npos) e.frames = std::strtoull(v.c_str() + c2 + 1, nullptr, 10);
            g_script.push_back(e);
        } else if (a == "--stubs" && i + 1 < argc) stubs_path = argv[++i];
        else if (a == "--no-gamepad") cfg.gamepad = false;
        else if (a == "--vsync") cfg.vsync = true;
        else if (a == "--safe-area" && i + 1 < argc) std::sscanf(argv[++i], "%d,%d", &cfg.safe_left, &cfg.safe_right);
        else if (a == "--no-audio") audio = false;
        else if (a == "--guest-space-2g") cfg.guest_space_small = true;
        else if (a == "--health" && i + 1 < argc) {
            health = std::fopen(argv[++i], "w");
            if (health) std::fprintf(health, "t_s,frames,fps,guest_heap_mb,guest_blocks,host_private_mb,threads,jni_objects\n");
        } else if (a == "--health-interval" && i + 1 < argc) health_s = std::atof(argv[++i]);
        else if (a == "--hang-seconds" && i + 1 < argc) hang_s = std::atof(argv[++i]);
        else if (a == "--exit-on-hang") exit_on_hang = true;
        else if (a == "--pause-at" && i + 1 < argc) {
            unsigned long long f = 0;
            double sec = 0;
            if (std::sscanf(argv[++i], "%llu:%lf", &f, &sec) != 2) { std::fprintf(stderr, "--pause-at wants N:SECONDS\n"); return 2; }
            g_pause_at = {f, sec};
        } else if (a == "--simulate-hang" && i + 1 < argc) {
            unsigned long long f = 0;
            double sec = 0;
            if (std::sscanf(argv[++i], "%llu:%lf", &f, &sec) != 2) { std::fprintf(stderr, "--simulate-hang wants N:SECONDS\n"); return 2; }
            g_sim_hang = {f, sec};
        }
        else if (a == "--original-quality") cfg.gpu_profile = -1, cfg.render_scale = 0, cfg.aniso = 0, cfg.aniso_force = 0, cfg.ui_fit = false, cfg.ssao = 0;
        else if (a == "--gpu-profile" && i + 1 < argc) cfg.gpu_profile = std::atoi(argv[++i]);
        else if (a == "--render-scale" && i + 1 < argc) cfg.render_scale = (float)std::atof(argv[++i]);
        else if (a == "--aniso" && i + 1 < argc) cfg.aniso = std::atoi(argv[++i]);
        else if (a == "--aniso-force" && i + 1 < argc) cfg.aniso_force = std::atoi(argv[++i]);
        else if (a == "--aniso-at" && i + 1 < argc) {  // N:LEVEL, switch host anisotropy at frame N (A/B tests)
            unsigned long long f = 0;
            int lv = 0;
            if (std::sscanf(argv[++i], "%llu:%d", &f, &lv) != 2) { std::fprintf(stderr, "--aniso-at wants N:LEVEL\n"); return 2; }
            g_aniso_at.push_back({f, lv});
        }
        else if (a == "--audio-dump" && i + 1 < argc) cfg.audio_dump = argv[++i];
        else if (a == "--show-fps") cfg.show_fps = true;
        else if (a == "--shadows" && i + 1 < argc) {  // off | on | debug
            std::string m = argv[++i];
            cfg.shadows = m == "off" ? 0 : m == "debug" ? 2 : 1;
        }
        else if (a == "--original-physics") cfg.exact_clock = false, cfg.physics_hz = 0;
        else if (a == "--original-loading") cfg.fruit_machine_min = 0;
        else if (a == "--run-dir" && i + 1 < argc) cfg.run_dir = argv[++i];
        else if (a == "--poke" && i + 1 < argc) {
            Poke pk{};
            unsigned long long f = 0;
            if (std::sscanf(argv[++i], "%llu:%x:%x", &f, &pk.addr, &pk.value) != 3) { std::fprintf(stderr, "--poke wants N:ADDR:VALUE\n"); return 2; }
            pk.frame = f;
            g_pokes.push_back(pk);
        } else if (a == "--peek" && i + 1 < argc) {
            unsigned long long f = 0;
            unsigned addr = 0;
            char kind = 0;
            int k = std::sscanf(argv[++i], "%llu:%x:%c", &f, &addr, &kind);
            if (k < 2) { std::fprintf(stderr, "--peek wants N:ADDR[:f]\n"); return 2; }
            g_peeks.push_back({f, addr, kind == 'f'});
        } else if (a == "--trace-from" && i + 1 < argc) g_trace_from = std::strtoull(argv[++i], nullptr, 10);
        else if (a == "--trace-jni") cfg.trace_jni = true;
        else if (a == "--trace-files") cfg.trace_files = true;
        else {
            std::fprintf(stderr, "unknown argument %s\n", a.c_str());
            return 2;
        }
    }
    if (audio && cfg.gl == guest::HostConfig::Gl::kHost)
        install_audio_output();
    auto t0 = std::chrono::steady_clock::now();
    std::string err;
    bool windowed = cfg.gl == guest::HostConfig::Gl::kHost;
    if (windowed) {
        guest::GlPlatform plat;
        int req_w = cfg.width, req_h = cfg.height;
        if (!desktop_window_create(&cfg.width, &cfg.height, "SAART (recompiled)", &plat, &err)) {
            std::fprintf(stderr, "window: %s\n", err.c_str());
            return 1;
        }
        if (cfg.width != req_w || cfg.height != req_h)
            std::fprintf(stderr, "[host] window client area is %dx%d (requested %dx%d does not fit the screen)\n",
                         cfg.width, cfg.height, req_w, req_h);
        guest::gl_set_platform(plat);
    }
    g_trace_file = trace;
    if (trace && !g_trace_from)
        guest::imports_set_trace(trace);
    guest::gl_set_frame_hook(on_frame);
    // the host main thread is the "UI thread" of the fake framework (platform/common/game_app.cpp)
    app::BootOptions boot;
    boot.lib_path = argv[1];
    boot.timeout_s = timeout_s;
    if (windowed) boot.pump = [] { desktop_window_pump(); };
    if (!app::boot(boot, &err)) {
        std::fprintf(stderr, "[host] FAIL: %s\n", err.c_str());
        std::_Exit(1);
    }
    namespace A = guest::android;

    bool reached = false, closed = false;
    {
        std::unique_lock<std::mutex> lk(g_mu);
        auto next_health = std::chrono::steady_clock::now();
        uint64_t last_health_frames = 0;
        bool hang_reported = false;
        auto pause_until = std::chrono::steady_clock::time_point::max();
        auto deadline = t0 + std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(timeout_s));
        while (!g_done && !A::finish_requested() && std::chrono::steady_clock::now() < deadline) {
            g_cv.wait_for(lk, std::chrono::milliseconds(10));
            auto now = std::chrono::steady_clock::now();
            // lifecycle: --pause-at holds the game backgrounded for its duration, then resumes it
            lk.unlock();
            bool was_paused = app::paused();
            app::process_lifecycle();
            if (!was_paused && app::paused())
                pause_until = now + std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(g_pause_at.second));
            if (app::paused() && now >= pause_until) {
                pause_until = std::chrono::steady_clock::time_point::max();
                app::request_resume();
                app::process_lifecycle();
                g_last_frame_ns = std::chrono::steady_clock::now().time_since_epoch().count();
            }
            lk.lock();
            // health sample: frames, guest heap, host memory, threads, JNI objects
            if (now >= next_health) {
                double secs = health_s;
                next_health = now + std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(health_s));
                uint64_t frames = guest::gl_frame_count(), hb = 0, hblocks = 0;
                guest::guest_heap_stats(&hb, &hblocks);
                double fps = (frames - last_health_frames) / secs;
                last_health_frames = frames;
                char line[256];
                std::snprintf(line, sizeof line, "%.0f,%llu,%.1f,%.1f,%llu,%.1f,%zu,%zu",
                              since(t0), (unsigned long long)frames, fps, hb / 1048576.0, (unsigned long long)hblocks,
                              host_private_bytes() / 1048576.0, guest::guest_threads_snapshot().size(), A::jni_object_count());
                std::fprintf(stderr, "[health] t_s,frames,fps,guest_heap_mb,guest_blocks,host_private_mb,threads,jni_objects = %s\n", line);
                if (health) { std::fprintf(health, "%s\n", line); std::fflush(health); }
            }
            // hang watchdog: no frame for hang_s seconds after the first one
            int64_t last = g_last_frame_ns.load();
            if (last && hang_s > 0 && !app::paused()) {
                double idle = (now.time_since_epoch().count() - last) / 1e9;
                if (idle > hang_s && !hang_reported) {
                    hang_reported = true;
                    std::string rep = "\n*** HANG: no frame presented for " + std::to_string((int)idle) + " s (frame " +
                                      std::to_string(guest::gl_frame_count()) + ")\n" + guest_threads_report();
                    std::fputs(rep.c_str(), stderr);
                    if (FILE* f = std::fopen((cfg.run_dir + "/hang_report.txt").c_str(), "w")) { std::fputs(rep.c_str(), f); std::fclose(f); }
                    if (exit_on_hang) break;
                } else if (idle < 1) {
                    hang_reported = false;
                }
            }
            if (windowed && !desktop_window_pump()) {
                closed = true;
                break;
            }
        }
        reached = g_done;
    }
    std::fprintf(stderr, "[host] %s: %llu frames presented, %llu import calls, %llu JNI calls, %.2f s\n",
                 reached ? "OK" : closed ? "STOPPED (window closed)" : A::finish_requested() ? "STOPPED (activity finished)" : "TIMEOUT",
                 (unsigned long long)guest::gl_frame_count(), (unsigned long long)guest::imports_call_count(),
                 (unsigned long long)A::jni_call_count(), since(t0));
    if (trace)
        std::fflush(trace);
    guest::AudioReport ar = guest::audio_report();
    if (ar.rate)
        std::fprintf(stderr, "[host] audio: %s, %d Hz %d ch %d bit, game %d x %llu-frame buffers (%.1f ms each), %llu played; "
                     "device buffer %.1f ms, stream latency %.1f ms, underruns %llu; avg OpenSL queue %.2f buffers, avg device fill %.1f ms\n",
                     ar.host_output ? "host output" : "silent", ar.rate, ar.channels, ar.bits, ar.game_buffers,
                     (unsigned long long)ar.game_buffer_frames, ar.game_buffer_frames * 1000.0 / ar.rate,
                     (unsigned long long)ar.buffers_played, ar.sink.device_buffer_ms, ar.sink.stream_latency_ms,
                     (unsigned long long)ar.sink.underruns, ar.mean_game_queue, ar.sink.mean_queued_ms);
    if (FILE* f = std::fopen(stubs_path.c_str(), "w")) {  // placeholder behaviour hit during the run
        for (auto& e : guest::stub_report())
            std::fprintf(f, "%10llu  %s\n", (unsigned long long)e.second, e.first.c_str());
        std::fclose(f);
        std::fprintf(stderr, "[host] stub report: %s (%zu entries)\n", stubs_path.c_str(), guest::stub_report().size());
    }
    std::fflush(stderr);
    std::fflush(stdout);
    std::_Exit(reached ? 0 : 1);  // guest threads are still running; there is no clean way to stop them
}
