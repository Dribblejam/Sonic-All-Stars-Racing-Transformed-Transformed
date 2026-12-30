// Test bench on a Mac: the game off screen, as the iPhone app sets it up, raced by runtime/autorace.cpp (its flag file as on the phone). No window, no sound.
// Built and started by tools/mac/build_mac.sh and tools/mac/race.sh. Graphics through a Mac build of ANGLE (SAART_ANGLE_DIR: a folder with libEGL.dylib and
// libGLESv2.dylib) into a CAMetalLayer nothing shows. The settings: the iPhone app's own code (startGame's settings block, cut out by the build script into
// mac_cfg.inc), over the values of a file of "key=value" words (a '[ios] stored settings:' line of a session log).
// usage: mac_run DIR SETTINGS_FILE [--size WxH] [--seconds S] [--null]     DIR: Documents (autorace.txt read, logs/ and userdata/ written)
#import <Foundation/Foundation.h>
#import <QuartzCore/CAMetalLayer.h>
#import <Metal/Metal.h>
#include <dlfcn.h>
#include <unistd.h>
#include <libproc.h>
#include <pthread.h>
#include <mach/mach.h>
#include <map>
#include <vector>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>

#include "android/android.h"
#include "audio_sink.h"
#include "game_app.h"
#include "gl_bridge.h"
#include "pad_cursor.h"
#include "host_config.h"
#include "host_thread.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"
#include "race_film.h"
#include "results_swipe.h"

namespace ios { void install_text_rasterizer(); }
static void *g_egl, *g_gl;
static void* real_proc(const char* n) {
    if (void* p = dlsym(g_gl, n)) return p;
    if (void* p = dlsym(g_egl, n)) return p;
    static auto f = (void* (*)(const char*))dlsym(g_egl, "eglGetProcAddress");
    return f ? f(n) : nullptr;
}
// --passes N: frame N's render passes, one line each (target, size, format, how it starts, draws, the first and last program)
static uint64_t g_pass_frame = 0;
namespace guest { int autorace_phase(); }
namespace guest { extern int (*g_perf_pick)(); }
static struct Pass { uint32_t fb = 0, prog0 = 0, prog1 = 0, clear = 0, inval = 0; int draws = 0, big = 0; } g_ps;
static std::map<uint32_t, uint32_t> g_first;  // framebuffer -> 1 once drawn this frame
static uint32_t g_cur_fb = 0, g_cur_prog = 0;
static int g_pass_n = 0;
template <class T> static T rp(const char* n) { static std::map<std::string, void*> m; void*& p = m[n]; if (!p) p = real_proc(n); return (T)p; }
static bool pass_on() { return g_pass_frame && guest::gl_frame_count() == g_pass_frame && guest::host_config().racing_now; }
static void pass_flush() {
    if (g_ps.draws || g_ps.clear) {
        int type = 0, tex = 0, w = 0, h = 0, f = 0, vp[4] = {}, now = 0, dt = 0, dn = 0;
        auto geti = rp<void (*)(uint32_t, int*)>("glGetIntegerv");
        auto att = rp<void (*)(uint32_t, uint32_t, uint32_t, int*)>("glGetFramebufferAttachmentParameteriv");
        geti(0x8CA6, &now);
        if (g_ps.fb) {
            rp<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, g_ps.fb);
            att(0x8D40, 0x8CE0, 0x8CD0, &type);
            if (type) att(0x8D40, 0x8CE0, 0x8CD1, &tex);
            att(0x8D40, 0x8D00, 0x8CD0, &dt);
            if (dt) att(0x8D40, 0x8D00, 0x8CD1, &dn);
            if (type == 0x1702) {
                int was = 0; geti(0x8069, &was);
                rp<void (*)(uint32_t, uint32_t)>("glBindTexture")(0x0DE1, tex);
                auto lv = rp<void (*)(uint32_t, int, uint32_t, int*)>("glGetTexLevelParameteriv");
                if (lv) lv(0x0DE1, 0, 0x1000, &w), lv(0x0DE1, 0, 0x1001, &h), lv(0x0DE1, 0, 0x1003, &f);
                rp<void (*)(uint32_t, uint32_t)>("glBindTexture")(0x0DE1, was);
            }
            rp<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, now);
        }
        geti(0x0BA2, vp);
        std::printf("[pass] %2d fb %u tex %d %dx%d fmt %x depth %d | %s%s%s| %d draws (%d full-screen) prog %u .. %u | viewport %dx%d\n", g_pass_n++, g_ps.fb, tex, w, h, f, dn, g_ps.clear ? ("clear " + std::to_string(g_ps.clear) + " ").c_str() : "",
                    g_ps.inval ? "invalidate " : "", g_ps.clear || g_ps.inval ? "" : g_first.count(g_ps.fb) ? "LOAD (again) " : "LOAD (first) ", g_ps.draws, g_ps.big, g_ps.prog0, g_ps.prog1, vp[2], vp[3]);
        g_first[g_ps.fb] = 1;
    }
    g_ps = {}, g_ps.fb = g_cur_fb;
}
static void p_bindfb(uint32_t t, uint32_t f) { if (pass_on() && f != g_cur_fb) pass_flush(); g_cur_fb = f, g_ps.fb = f; rp<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(t, f); }
static void p_prog(uint32_t p) { g_cur_prog = p; rp<void (*)(uint32_t)>("glUseProgram")(p); }
static void p_clear(uint32_t m) { if (pass_on() && !g_ps.draws) g_ps.clear |= m; rp<void (*)(uint32_t)>("glClear")(m); }
static void p_inval(uint32_t t, int n, const uint32_t* a) { if (pass_on() && !g_ps.draws) g_ps.inval = 1; rp<void (*)(uint32_t, int, const uint32_t*)>("glInvalidateFramebuffer")(t, n, a); }
static void pass_draw(bool big) { if (!pass_on()) return; if (!g_ps.draws++) g_ps.prog0 = g_cur_prog; g_ps.prog1 = g_cur_prog, g_ps.big += big; }
// variant 100 + k: the frame's k-th full-screen draw five times (blended, or the chip leaves out the hidden ones): the difference / 4 = its cost
static int g_fs_index = 0;
static uint64_t g_fs_frame = 0;
static void p_da(uint32_t m, int f, int n) {
    const int id = guest::g_perf_pick && guest::host_config().racing_now ? guest::g_perf_pick() : 0;
    if (n == 3) {
        if (g_fs_frame != guest::gl_frame_count()) g_fs_frame = guest::gl_frame_count(), g_fs_index = 0;
        if (id == 100 + g_fs_index++) {
            auto geti = rp<void (*)(uint32_t, int*)>("glGetIntegerv");
            int on = 0, v[4], vp[4];
            geti(0x0BE2, &on), geti(0x80C9, v), geti(0x80C8, v + 1), geti(0x80CB, v + 2), geti(0x80CA, v + 3), geti(0x0BA2, vp);
            static std::map<int, bool> told;
            if (!told[id]) told[id] = true, std::printf("[pass] variant %d: %dx%d prog %u\n", id, vp[2], vp[3], g_cur_prog);
            rp<void (*)(uint32_t)>("glEnable")(0x0BE2);
            rp<void (*)(float, float, float, float)>("glBlendColor")(0.5f, 0.5f, 0.5f, 0.5f);
            rp<void (*)(uint32_t, uint32_t)>("glBlendFunc")(0x8003, 0x8004);
            for (int k = 0; k < 4; ++k) rp<void (*)(uint32_t, int, int)>("glDrawArrays")(m, f, n);
            rp<void (*)(uint32_t, uint32_t, uint32_t, uint32_t)>("glBlendFuncSeparate")(v[0], v[1], v[2], v[3]);
            if (!on) rp<void (*)(uint32_t)>("glDisable")(0x0BE2);
        }
    } pass_draw(n == 3); rp<void (*)(uint32_t, int, int)>("glDrawArrays")(m, f, n); }
static void p_de(uint32_t m, int n, uint32_t t, const void* i) { pass_draw(false); rp<void (*)(uint32_t, int, uint32_t, const void*)>("glDrawElements")(m, n, t, i); }
// SAART_FILM="out.mp4,s,n": n frames of the menu's scene without the menu (film_skip) from s seconds in, as a 60 fps video
// (ffmpeg); the game's clock then goes exactly 1/60 s a frame, however long a frame takes
extern "C" { struct CPUState; extern void (*override_fn_0037abc8)(CPUState*); }
static struct { bool on = false, off = false; int left = 0, w = 0, h = 0; float at = 0; FILE* p = nullptr; uint32_t prog = 0; std::map<uint32_t, bool> ui; } g_film;
static void film_clock(CPUState* c) {
    const uint32_t t = c->r[0];
    const float dt = 1.0f / 60.0f;
    uint32_t u; std::memcpy(&u, &dt, 4);
    st32(t + 8, u), c->r[0] = u, c->r[15] = c->r[14];
}
static void film_prog(uint32_t p) {
    g_film.prog = p, rp<void (*)(uint32_t)>("glUseProgram")(p);
    if (p && !g_film.ui.count(p)) g_film.ui[p] = rp<int (*)(uint32_t, const char*)>("glGetUniformLocation")(p, "gWorld.col[0]") >= 0;
}
static bool film_skip() {  // (the menu: placed in the world and drawn without the depth test; the sky has it, the full-screen passes have no gWorld)
    int depth = 1;
    if (g_film.on && g_film.ui[g_film.prog]) rp<void (*)(uint32_t, int*)>("glGetIntegerv")(0x0B71, &depth);
    return !depth;
}
static void film_da(uint32_t m, int f, int n) { if (!film_skip()) rp<void (*)(uint32_t, int, int)>("glDrawArrays")(m, f, n); }
static void film_de(uint32_t m, int n, uint32_t t, const void* i) { if (!film_skip()) rp<void (*)(uint32_t, int, uint32_t, const void*)>("glDrawElements")(m, n, t, i); }
static uint32_t film_swap(void* d, void* s) {
    static const auto t0 = std::chrono::steady_clock::now();
    static int skip = 30;  // (the first frames without the menu)
    if (!g_film.on && !g_film.off && std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() >= g_film.at) g_film.on = true, override_fn_0037abc8 = film_clock;
    else if (g_film.on && !g_film.off && --skip < 0) {
        static std::vector<uint8_t> px((size_t)g_film.w * g_film.h * 4);
        int fb = 0;
        rp<void (*)(uint32_t, int*)>("glGetIntegerv")(0x8CA6, &fb);
        rp<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, 0);
        rp<void (*)(int, int, int, int, uint32_t, uint32_t, void*)>("glReadPixels")(0, 0, g_film.w, g_film.h, 0x1908, 0x1401, px.data());
        rp<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, (uint32_t)fb);
        std::fwrite(px.data(), 1, px.size(), g_film.p);
        if (--g_film.left <= 0) g_film.off = true, pclose(g_film.p), std::printf("[mac] film done\n"), std::fflush(stdout), std::_Exit(0);
    }
    return rp<uint32_t (*)(void*, void*)>("eglSwapBuffers")(d, s);
}
// SAART_NO_BC=1: a GPU without BC (DXT) textures, as iPhones before the A17 Pro (2026-12-28): the extensions unlisted, such uploads refused.
// SAART_DUMP_BC=<folder>: the DXT uploads (level 0, 400 of them) as files <n>_<format>_<w>x<h>.bc, for tools/mac/bc_check.mm
static void (*g_real_compressed)(unsigned, int, unsigned, int, int, int, int, const void*) = nullptr;
static const unsigned char* (*g_real_getstring)(unsigned) = nullptr;
static void compressed_bench(unsigned target, int level, unsigned fmt, int w, int h, int border, int n, const void* d) {
    static const bool no_bc = std::getenv("SAART_NO_BC") != nullptr;
    static const char* dump = std::getenv("SAART_DUMP_BC");
    if (fmt >= 0x83F0 && fmt <= 0x83F3) {
        static int dumped = 0;
        if (dump && level == 0 && d && w >= 64 && dumped < 400) {
            const std::string p = std::string(dump) + "/" + std::to_string(dumped++) + "_" + std::to_string(fmt) + "_" + std::to_string(w) + "x" + std::to_string(h) + ".bc";
            if (FILE* f = std::fopen(p.c_str(), "wb")) std::fwrite(d, 1, (size_t)n, f), std::fclose(f);
        }
        if (no_bc) {
            static int refused = 0;
            if (++refused == 1 || refused % 500 == 0) std::fprintf(stdout, "[nobc] %d DXT uploads refused\n", refused);
            return;
        }
    }
    g_real_compressed(target, level, fmt, w, h, border, n, d);
}
static const unsigned char* getstring_no_bc(unsigned name) {
    const unsigned char* s = g_real_getstring(name);
    if (name != 0x1F03 || !s) return s;
    static std::string out;
    out.clear();
    std::istringstream in((const char*)s);
    for (std::string w; in >> w;)
        if (w.find("_dxt") == std::string::npos && w.find("s3tc") == std::string::npos) out += w + " ";
    return (const unsigned char*)out.c_str();
}
static void* get_proc_real(const char* n) {
    rfilm::g_proc = real_proc;
    if (void* h = rfilm::hook(n)) return h;
    if (g_film.p) {
        static const std::map<std::string, void*> m = {{"glUseProgram", (void*)film_prog}, {"glDrawArrays", (void*)film_da}, {"glDrawElements", (void*)film_de}, {"eglSwapBuffers", (void*)film_swap}};
        if (const auto i = m.find(n); i != m.end()) return i->second;
    }
    if (g_pass_frame) {
        static const std::map<std::string, void*> m = {{"glBindFramebuffer", (void*)p_bindfb}, {"glUseProgram", (void*)p_prog}, {"glClear", (void*)p_clear}, {"glInvalidateFramebuffer", (void*)p_inval},
                                                       {"glDrawArrays", (void*)p_da}, {"glDrawElements", (void*)p_de}};
        const auto i = m.find(n);
        if (i != m.end()) return i->second;
    }
    return real_proc(n);
}
static void* get_proc(const char* n) {
    void* p = get_proc_real(n);
    static const bool no_bc = std::getenv("SAART_NO_BC") != nullptr, dump = std::getenv("SAART_DUMP_BC") != nullptr;
    if ((no_bc || dump) && p && !std::strcmp(n, "glCompressedTexImage2D")) return g_real_compressed = (decltype(g_real_compressed))p, (void*)compressed_bench;
    if (no_bc && p && !std::strcmp(n, "glGetString")) return g_real_getstring = (decltype(g_real_getstring))p, (void*)getstring_no_bc;
    return p;
}
static struct { double scale = 3.0, nativeScale = 3.0; } scr;

// The meter: this process's CPU work over the racing frames (from 10 s after GO), and each thread's CPU time.
static struct { bool on = false; uint64_t f0 = 0; rusage_info_v6 u0{}; std::chrono::steady_clock::time_point t0; std::map<std::string, double> th0; } g_m;
static std::map<std::string, double> threads_ms() {
    std::map<std::string, double> r;
    thread_act_array_t t; mach_msg_type_number_t n = 0;
    if (task_threads(mach_task_self(), &t, &n) != KERN_SUCCESS) return r;
    for (mach_msg_type_number_t i = 0; i < n; ++i) {
        thread_basic_info_data_t b; mach_msg_type_number_t c = THREAD_BASIC_INFO_COUNT; char nm[64] = "";
        if (thread_info(t[i], THREAD_BASIC_INFO, (thread_info_t)&b, &c) == KERN_SUCCESS) {
            if (pthread_t p = pthread_from_mach_thread_np(t[i])) pthread_getname_np(p, nm, sizeof nm);
            r[nm[0] ? nm : "(unnamed)"] += (b.user_time.seconds + b.system_time.seconds) * 1e3 + (b.user_time.microseconds + b.system_time.microseconds) / 1e3;
        }
        mach_port_deallocate(mach_task_self(), t[i]);
    }
    vm_deallocate(mach_task_self(), (vm_address_t)t, n * sizeof(thread_act_t));
    return r;
}
static void meter(bool end) {
    rusage_info_v6 u{};
    proc_pid_rusage(getpid(), RUSAGE_INFO_V6, (rusage_info_t*)&u);
    if (!end) { g_m.on = true, g_m.f0 = guest::gl_frame_count(), g_m.u0 = u, g_m.t0 = std::chrono::steady_clock::now(), g_m.th0 = threads_ms(); return; }
    if (!g_m.on) return;
    const double f = std::max<double>(1, (double)(guest::gl_frame_count() - g_m.f0)), s = std::chrono::duration<double>(std::chrono::steady_clock::now() - g_m.t0).count();
    std::printf("[mac] meter: %.0f frames, %.1f fps; a frame: %.2f M instructions, %.2f M cycles, %.2f mJ CPU, %.1f wake-ups\n", f, f / s, (u.ri_instructions - g_m.u0.ri_instructions) / f / 1e6,
                (u.ri_cycles - g_m.u0.ri_cycles) / f / 1e6, (u.ri_energy_nj - g_m.u0.ri_energy_nj) / f / 1e6, (u.ri_interrupt_wkups - g_m.u0.ri_interrupt_wkups) / f);
    std::vector<std::pair<double, std::string>> v;
    for (auto& k : threads_ms()) v.push_back({(k.second - g_m.th0[k.first]) / f, k.first});
    std::sort(v.rbegin(), v.rend());
    std::string l = "[mac] threads, ms a frame:";
    for (size_t i = 0; i < v.size() && i < 10; ++i) { char b[96]; std::snprintf(b, sizeof b, " %s %.2f,", v[i].second.c_str(), v[i].first); l += b; }
    std::printf("%s\n", l.c_str());
}
// --ab "name:what,what;name2:..." : the variants in turn, 90 frames each (the first 30 not counted), the whole Mac's GPU energy (IOReport "Energy Model") and this
// process's CPU energy to each. what: a number = gl_perf_ab's variant, key=value = a setting (ab_set).
extern "C" {
typedef struct IOReportSubscription* IOSub;
CFMutableDictionaryRef IOReportCopyChannelsInGroup(CFStringRef, CFStringRef, uint64_t, uint64_t, uint64_t);
IOSub IOReportCreateSubscription(void*, CFMutableDictionaryRef, CFMutableDictionaryRef*, uint64_t, CFTypeRef);
CFDictionaryRef IOReportCreateSamples(IOSub, CFMutableDictionaryRef, CFTypeRef);
CFStringRef IOReportChannelGetChannelName(CFDictionaryRef);
CFStringRef IOReportChannelGetUnitLabel(CFDictionaryRef);
int64_t IOReportSimpleGetIntegerValue(CFDictionaryRef, int);
int IOReportStateGetCount(CFDictionaryRef);
int64_t IOReportStateGetResidency(CFDictionaryRef, int);
}
namespace guest { extern int (*g_perf_pick)(); }
static double gpu_mj() {
    static CFMutableDictionaryRef sub = nullptr;
    static IOSub r = [] { CFMutableDictionaryRef c = IOReportCopyChannelsInGroup(CFSTR("Energy Model"), nullptr, 0, 0, 0); return c ? IOReportCreateSubscription(nullptr, c, &sub, 0, nullptr) : nullptr; }();
    if (!r) return 0;
    CFDictionaryRef a = IOReportCreateSamples(r, sub, nullptr);
    double v = 0;
    for (id d in (__bridge NSArray*)CFDictionaryGetValue(a, CFSTR("IOReportChannels"))) {
        CFDictionaryRef c = (__bridge CFDictionaryRef)d;
        if (![(__bridge NSString*)IOReportChannelGetChannelName(c) isEqualToString:@"GPU Energy"]) continue;
        NSString* u = (__bridge NSString*)IOReportChannelGetUnitLabel(c);
        v = IOReportSimpleGetIntegerValue(c, 0) / ([u hasPrefix:@"nJ"] ? 1e6 : [u hasPrefix:@"uJ"] ? 1e3 : 1.0);
    }
    CFRelease(a);
    return v;
}
// the GPU's busy cycles so far, millions: its time at each clock x that clock (unlike the energy and the ms, the same whichever clock the chip picks). The clocks: ioreg pmgr voltage-states9-sram, M4.
static double gpu_mcyc() {
    static const double f[16] = {0, 338, 618, 796, 836, 928, 952, 1056, 1053, 1170, 1152, 1278, 1204, 1338, 1326, 1470};
    static CFMutableDictionaryRef sub = nullptr;
    static IOSub r = [] { CFMutableDictionaryRef c = IOReportCopyChannelsInGroup(CFSTR("GPU Stats"), CFSTR("GPU Performance States"), 0, 0, 0); return c ? IOReportCreateSubscription(nullptr, c, &sub, 0, nullptr) : nullptr; }();
    if (!r) return 0;
    CFDictionaryRef a = IOReportCreateSamples(r, sub, nullptr);
    double v = 0;
    for (id d in (__bridge NSArray*)CFDictionaryGetValue(a, CFSTR("IOReportChannels"))) {
        CFDictionaryRef c = (__bridge CFDictionaryRef)d;
        if (![(__bridge NSString*)IOReportChannelGetChannelName(c) isEqualToString:@"GPUPH"]) continue;
        for (int i = 0; i < 16 && i < IOReportStateGetCount(c); ++i) v += IOReportStateGetResidency(c, i) / 24e6 * f[i];
    }
    CFRelease(a);
    return v;
}
struct Ab { double cyc = 0; std::vector<double> ecyc; std::string name; int id = 0; std::vector<std::pair<std::string, float>> set; double gpu = 0, cpu = 0, s = 0; int n = 0, blocks = 0; std::vector<double> each; };
static std::vector<Ab> g_ab;
static int g_ab_now = 0, g_ab_frame = 0;
static double g_load_pause = -1;         // --load-pause S: S seconds into the loading, the app paused for 2.3 s and resumed, as when iOS takes the screen away
static double g_freeze = 0;             // --freeze S: S seconds into the race the game's own pause, the 3D view still drawn: the variants on one picture
static std::atomic<bool> g_frozen{false};
static float* ab_key(const std::string& k) {
    guest::HostConfig& c = guest::host_config();
    static const std::map<std::string, float*> m = {{"aa_mode", &c.aa_mode}, {"fsr_sharpness", &c.fsr_sharpness}, {"light_debug", &c.light_debug}};
    const auto i = m.find(k);
    return i == m.end() ? nullptr : i->second;
}
static void ab_parse(const std::string& t) {
    std::stringstream ss(t);
    for (std::string v; std::getline(ss, v, ';');) {
        Ab a;
        const size_t c = v.find(':');
        a.name = v.substr(0, c);
        std::stringstream w(c == std::string::npos ? "" : v.substr(c + 1));
        for (std::string x; std::getline(w, x, ',');) {
            const size_t e = x.find('=');
            if (e == std::string::npos) a.id = std::atoi(x.c_str());
            else if (ab_key(x.substr(0, e))) a.set.push_back({x.substr(0, e), (float)std::atof(x.c_str() + e + 1)});
            else { std::printf("--ab: no setting %s\n", x.c_str()); std::_Exit(2); }
        }
        g_ab.push_back(a);
    }
    guest::g_perf_pick = [] { return guest::host_config().racing_now ? g_ab[g_ab_now].id : 0; };
}
static void ab_frame() {
    if (g_ab.empty() || !guest::host_config().racing_now || (g_freeze > 0 && !g_frozen)) return;
    static double g0, c0, t0, y0;
    static std::map<std::string, float> normal;
    rusage_info_v6 u{};
    auto now = [&] { proc_pid_rusage(getpid(), RUSAGE_INFO_V6, (rusage_info_t*)&u); return u.ri_energy_nj / 1e6; };
    auto clk = [] { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); };
    ++g_ab_frame;
    if (g_ab_frame == 30) g0 = gpu_mj(), y0 = gpu_mcyc(), c0 = now(), t0 = clk();
    if (g_ab_frame < 90) return;
    Ab& a = g_ab[g_ab_now];
    const double g = gpu_mj() - g0, y = gpu_mcyc() - y0;
    a.cyc += y, a.ecyc.push_back(y / 60);
    a.gpu += g, a.cpu += now() - c0, a.s += clk() - t0, a.n += 60, ++a.blocks, a.each.push_back(g / 60);
    for (auto& k : normal) *ab_key(k.first) = k.second;
    normal.clear();
    g_ab_now = (g_ab_now + 1) % (int)g_ab.size(), g_ab_frame = 0;
    for (auto& k : g_ab[g_ab_now].set) normal[k.first] = *ab_key(k.first), *ab_key(k.first) = k.second;
}
static void ab_print() {
    for (size_t v = 0; v < g_ab.size(); ++v) {
        Ab& a = g_ab[v];
        if (!a.n) continue;
        std::printf("[ab] %-22s GPU %6.3f M cycles, %6.2f mJ a frame; CPU %6.2f mJ, %5.1f fps, %d blocks", a.name.c_str(), a.cyc / a.n, a.gpu / a.n, a.cpu / a.n, a.n / a.s, a.blocks);
        for (int w = 0; v && w < 2; ++w) {  // each block against the first variant's blocks before and after it
            const auto &e = w ? a.each : a.ecyc, &z = w ? g_ab[0].each : g_ab[0].ecyc;
            std::vector<double> d;
            for (size_t i = 0; i < e.size() && i < z.size(); ++i) d.push_back(e[i] - (i + 1 < z.size() ? (z[i] * (g_ab.size() - v) + z[i + 1] * v) / g_ab.size() : z[i]));
            double m = 0, sd = 0;
            for (double x : d) m += x / d.size();
            for (double x : d) sd += (x - m) * (x - m);
            if (d.size() > 1) std::printf(w ? ", %+.2f +- %.2f mJ" : "; against the first %+.3f +- %.3f M", m, std::sqrt(sd / (d.size() - 1) / d.size()));
        }
        std::printf("\n");
    }
}
static double g_fps = 0;
static void pace(uint64_t) {  // --fps F: the phone's 60
    ab_frame();
    static bool pass_rel = false;  // (under 1000: frames into the race)
    if (g_pass_frame && g_pass_frame < 1000 && !pass_rel && guest::host_config().racing_now) pass_rel = true, g_pass_frame += guest::gl_frame_count();
    if (g_pass_frame && guest::gl_frame_count() >= g_pass_frame && guest::gl_frame_count() <= g_pass_frame + 1) pass_flush(), std::printf("[pass] -- frame end %llu\n", (unsigned long long)guest::gl_frame_count());
    static auto next = std::chrono::steady_clock::now();
    if (g_fps <= 0 || !guest::host_config().racing_now) return;
    const auto now = std::chrono::steady_clock::now();
    if (next < now - std::chrono::milliseconds(50)) next = now;
    next += std::chrono::nanoseconds((int64_t)(1e9 / g_fps));
    std::this_thread::sleep_until(next);
}

int main(int argc, char** argv) {
    @autoreleasepool {
        if (argc < 3) { std::printf("usage: mac_run DIR SETTINGS_FILE [--size WxH] [--seconds S] [--null]\n"); return 2; }
        const std::string dir = argv[1];
        if (std::getenv("SAART_WAV")) guest::set_audio_sink_factory(rfilm::sink);
        guest::HostConfig& cfg = guest::host_config();
        cfg.width = 2670, cfg.height = 1878;
        double seconds = 300;
        double shot_s = 0;  // --shots S: a picture every S seconds, logs/t_<n>.png
        double shot_from = 0;  // --shots-from S: the first picture S seconds in
        int shots = 0;
        double measure = 0, racing = 0;  // --measure S: stop after S measured seconds of racing
        bool null_gl = false, hdr_screen = false;  // --hdr: the phone's HDR screen: an 8-bit texture of ours standing for it (picture / peak), without its presentation
        for (int i = 3; i < argc; ++i) {
            const std::string a = argv[i];
            if (a == "--size" && i + 1 < argc) std::sscanf(argv[++i], "%dx%d", &cfg.width, &cfg.height);
            else if (a == "--seconds" && i + 1 < argc) seconds = std::atof(argv[++i]);
            else if (a == "--shots" && i + 1 < argc) shot_s = std::atof(argv[++i]);
            else if (a == "--shots-from" && i + 1 < argc) shot_from = std::atof(argv[++i]);
            else if (a == "--fps" && i + 1 < argc) g_fps = std::atof(argv[++i]);
            else if (a == "--measure" && i + 1 < argc) measure = std::atof(argv[++i]);
            else if (a == "--ab" && i + 1 < argc) ab_parse(argv[++i]);
            else if (a == "--hdr") hdr_screen = true;
            else if (a == "--load-pause" && i + 1 < argc) g_load_pause = std::atof(argv[++i]);
            else if (a == "--freeze" && i + 1 < argc) g_freeze = std::atof(argv[++i]);
            else if (a == "--passes" && i + 1 < argc) g_pass_frame = std::atoll(argv[++i]);
            else if (a == "--null") null_gl = true;
            else { std::printf("unknown argument %s\n", a.c_str()); return 2; }
        }
        if (const char* f = std::getenv("SAART_FILM")) {
            char out[512];
            if (std::sscanf(f, "%511[^,],%f,%d", out, &g_film.at, &g_film.left) != 3) return 2;
            g_film.w = cfg.width, g_film.h = cfg.height;
            g_film.p = popen(("ffmpeg -y -loglevel error -f rawvideo -pix_fmt rgba -s " + std::to_string(cfg.width) + "x" + std::to_string(cfg.height) + " -r 60 -i - -vf vflip,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p -c:v libx264 -preset veryfast -crf 12 -colorspace bt709 -color_primaries bt709 -color_trc bt709 '" + out + "'").c_str(), "w");
        }
        cfg.gl = null_gl ? guest::HostConfig::Gl::kNull : guest::HostConfig::Gl::kHost;
        cfg.original_dir = "original", cfg.addon_file = std::getenv("SAART_ADDON") ? std::getenv("SAART_ADDON") : "out/SAARTplus.zip", cfg.run_dir = dir + "/userdata";
        cfg.warm_seed = std::getenv("SAART_WARM_SEED") ? std::getenv("SAART_WARM_SEED") : "platform/ios/warm_seed.bin";
        cfg.gamepad = true;
        cfg.gl_trace_dir = dir + "/logs/gltrace";
        // the settings: the app's defaults, then the file's values
        NSUserDefaults* d = [[NSUserDefaults alloc] initWithSuiteName:@"saart.mac.bench"];
        NSMutableDictionary* v = [@{
#include "mac_defaults.inc"
        } mutableCopy];
        {
            std::ifstream f(argv[2]);
            for (std::string w; f >> w;) {
                const size_t e = w.find('=');
                if (e == std::string::npos) continue;
                const std::string x = w.substr(e + 1);
                v[@(w.substr(0, e).c_str())] = x == "on" ? @YES : x == "off" ? @NO : @(std::atof(x.c_str()));
            }
        }
        [d registerDefaults:v];
#include "mac_cfg.inc"
        cfg.exact_clock = true, cfg.physics_hz = 60, cfg.fruit_machine_min = 1.0f, cfg.stunt_swipe_fix = true;
        cfg.edr_peak = 0.0f, cfg.edr_scene = 0.0f, cfg.edr_glows = false, cfg.edr_shadow = 0.0f;  // (no EDR layer here: the SDR picture)
        if (hdr_screen) {
            cfg.edr_peak = std::min(cfg.hdr_peak_pick, 1.6f), cfg.edr_scene = cfg.hdr_lift_pick, cfg.edr_glows = true, cfg.edr_shadow = 1.0f;
        }
        cfg.settings.shadow_level = (float)shadow_level, cfg.settings.ao_level = (float)ao_level;
        cfg.heat_response = false;
        cfg.save_value = [](const char* k, double x, bool) { std::printf("[mac] setting kept: %s %g\n", k, x); };  // (without it: no EXTRA OPTIONS screen)
        if (!null_gl) {
            setenv("ANGLE_DEFAULT_PLATFORM", "metal", 0);  // (its default on a Mac is OpenGL)
            const char* ad = std::getenv("SAART_ANGLE_DIR");
            const std::string a = ad ? ad : ".";
            g_gl = dlopen((a + "/libGLESv2.dylib").c_str(), RTLD_NOW | RTLD_GLOBAL), g_egl = dlopen((a + "/libEGL.dylib").c_str(), RTLD_NOW);
            if (!g_gl || !g_egl) { std::printf("ANGLE: %s\n", dlerror()); return 1; }
            static CAMetalLayer* layer = [CAMetalLayer layer];
            layer.device = MTLCreateSystemDefaultDevice();
            layer.drawableSize = CGSizeMake(cfg.width, cfg.height);
            layer.bounds = CGRectMake(0, 0, cfg.width, cfg.height);
            guest::GlPlatform plat;
            plat.get_proc = get_proc;
            plat.native_window = (__bridge void*)layer;
            if (hdr_screen) {
                static unsigned tex[2];
                static int at = 0;
                plat.edr_screen_texture = [](int w, int h) -> unsigned {
                    int was = 0;
                    rp<void (*)(uint32_t, int*)>("glGetIntegerv")(0x8069, &was);
                    rp<void (*)(int, unsigned*)>("glGenTextures")(2, tex);
                    for (unsigned t : tex) {
                        rp<void (*)(uint32_t, uint32_t)>("glBindTexture")(0x0DE1, t);
                        rp<void (*)(uint32_t, int, int, int, int, int, uint32_t, uint32_t, const void*)>("glTexImage2D")(0x0DE1, 0, 0x8058, w, h, 0, 0x1908, 0x1401, nullptr);
                        rp<void (*)(uint32_t, uint32_t, int)>("glTexParameteri")(0x0DE1, 0x2801, 0x2601);
                    }
                    rp<void (*)(uint32_t, uint32_t)>("glBindTexture")(0x0DE1, was);
                    return tex[0];
                };
                plat.edr_begin_frame = [](bool) -> unsigned { return tex[at ^= 1]; };
                plat.edr_present = [] { return true; };
                plat.edr_set_format = [](bool) {};
                plat.edr_set_gain = [](float) {};
            }
            guest::gl_set_platform(plat);
        }
        guest::gl_set_frame_hook(pace);
        ios::install_text_rasterizer();
        const auto t0 = std::chrono::steady_clock::now();
        static guest::HostThread boot([] {
            app::BootOptions o;
            o.lib_path = "original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so";
            std::string err;
            if (!app::boot(o, &err)) { std::printf("boot failed: %s\n", err.c_str()); std::_Exit(1); }
            for (;;) app::process_lifecycle(), std::this_thread::sleep_for(std::chrono::milliseconds(5));
        });
        boot.detach();
        // until the race is over (autorace's status file), the time is up, or no frame for 40 s
        uint64_t last = 0;
        double still = 0;
        int rc = 3;
        const char* why = "time up";
        while (std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() < seconds) {
            for (int k = 0; k < 20; ++k) {
                usleep(25000);
                if (shot_s > 0 && std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() >= shot_from + shot_s * (shots + 1))
                    ++shots, guest::gl_request_thumb(guest::gl_frame_count() + 2, dir + "/logs/t_" + std::to_string(shots) + ".png");
            }
            if (static const char* e = std::getenv("SAART_BURST"); e) {  // "s,n;s,n": n pictures of frames in a row, s seconds into the racing
                static int set = 0;
                float at = 0;
                int k = 0;
                if (std::sscanf(e, "%f,%d", &at, &k) == 2 && racing >= at) {
                    for (int i = 0; i < k; ++i) {
                        const uint64_t f = guest::gl_frame_count() + 1;
                        guest::gl_request_thumb(f, dir + "/logs/b" + std::to_string(set) + "_" + std::to_string(100 + i) + ".png");
                        for (int w = 0; w < 2000 && guest::gl_frame_count() <= f; ++w) usleep(500);
                    }
                    const char* z = std::strchr(e, ';');
                    e = z ? z + 1 : "", ++set;
                }
            }
            if (static bool on = std::getenv("SAART_PAD") != nullptr; on) {  // "s:x,y,a,len;...": a controller: stick x, y (y down) and A from s seconds in, for len seconds (a 2: START, 3: B); SAART_TAPS_RESULTS: counted from the results
                on = false;
                std::thread([t0] {
                    struct Step { float at, x, y, a, len; };
                    std::vector<Step> steps;
                    for (const char* e = std::getenv("SAART_PAD"); e && *e; e = std::strchr(e, ';') ? std::strchr(e, ';') + 1 : "") {
                        Step s{};
                        if (std::sscanf(e, "%f:%f,%f,%f,%f", &s.at, &s.x, &s.y, &s.a, &s.len) == 5) steps.push_back(s);
                    }
                    double from = std::getenv("SAART_TAPS_RESULTS") ? 1e9 : 0;
                    int key_was = 0;
                    for (bool a_was = false;; usleep(16667)) {
                        const double run = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
                        if (from > 1e8 && guest::results_swipe::page() > 0) from = run;
                        const double t = run - from;
                        int key = 0;
                        float x = 0, y = 0;
                        bool a = false;
                        for (auto& s : steps)
                            if (t >= s.at && t < s.at + s.len) x += s.x, y += s.y, a = a || s.a == 1, key = s.a == 2 ? 108 : s.a == 3 ? 97 : key;
                        guest::gl_set_gamepad_connected(true);
                        guest::pad_cursor_update(run, true, &x, &y, &a);
                        if (key != key_was) guest::android::push_key(key ? 0 : 1, key ? key : key_was), key_was = key;
                        if (a != a_was) guest::host_log(a ? "[mac] A to the game: down\n" : "[mac] A to the game: up\n"), a_was = a;
                    }
                }).detach();
            }
            const uint64_t n = guest::gl_frame_count();
            if (static const char* e = std::getenv("SAART_TAPS"); e) {  // "s:x,y;s:x,y": finger taps (s:x,y,x2: a swipe) at x, y (0..1 of the picture) s seconds in (menus)
                float at = 0, px = 0, py = 0;
                static auto from = t0;
                if (static bool wait = std::getenv("SAART_TAPS_RESULTS"); wait) {  // the seconds count from the results pages' first
                    from = std::chrono::steady_clock::now();
                    if (guest::results_swipe::page() > 0) wait = false;
                }
                if (std::sscanf(e, "%f:%f,%f", &at, &px, &py) == 3 && std::chrono::duration<double>(std::chrono::steady_clock::now() - from).count() >= at) {
                    float hx = 0, hy = 0, hold = 0;  // "s:x,y,x2,y2,hold": dragged there and held so long, other taps going on
                    if (std::sscanf(e, "%*f:%*f,%*f,%f,%f,%f", &hx, &hy, &hold) == 3) {
                        static int ids = 0;
                        const int id = ids = ids % 2 + 1;
                        const float W = cfg.width, H = cfg.height;
                        std::thread([=] {
                            guest::android::push_touch(id == 1 ? 0 : 5, id, px * W, py * H), usleep(120000);
                            for (int k = 1; k <= 20; k++) guest::android::push_touch(2, id, (px + (hx - px) * k / 20) * W, (py + (hy - py) * k / 20) * H), usleep(16000);
                            usleep((useconds_t)(hold * 1e6)), guest::android::push_touch(id == 1 ? 1 : 6, id, hx * W, hy * H);
                        }).detach();
                    } else {
                        float to = px;  // "s:x,y,x2": a swipe from x to x2
                        std::sscanf(e, "%*f:%*f,%*f,%f", &to);
                        guest::android::push_touch(0, 0, px * cfg.width, py * cfg.height), usleep(120000);
                        for (int k = 1; to != px && k <= 20; k++) guest::android::push_touch(2, 0, (px + (to - px) * k / 20) * cfg.width, py * cfg.height), usleep(16000);
                        guest::android::push_touch(1, 0, to * cfg.width, py * cfg.height);
                    }
                    const char* z = std::strchr(e, ';');
                    e = z ? z + 1 : "";
                }
            }
            if (const char* e = std::getenv("SAART_PROBE")) {  // "x,y,s": the phone's three-finger tap at x, y (0..1 of the picture) s seconds in
                static bool done = false;
                float px = 0, py = 0, at = 0;
                if (!done && std::sscanf(e, "%f,%f,%f", &px, &py, &at) == 3 && std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() >= at)
                    done = true, guest::gl_set_probe_point(px, py), guest::gl_request_trace();
            }
            if (guest::host_config().racing_now) racing += 0.5;
            if (g_load_pause >= 0 && guest::autorace_phase() == 3) {
                usleep((useconds_t)(g_load_pause * 1e6)), g_load_pause = -1;
                guest::host_log("[mac] pause in the loading at frame " + std::to_string(guest::gl_frame_count()) + "\n");
                app::request_pause(), usleep(2300000), app::request_resume();
            }
            if (g_freeze > 0 && !g_frozen && racing >= g_freeze) {
                app::request_pause(), usleep(1000000), app::request_resume(), usleep(3000000);
                guest::gl_request_thumb(guest::gl_frame_count() + 2, dir + "/logs/frozen.png");
                usleep(500000), g_frozen = true;
            }
            if (!g_m.on && racing >= 10) meter(false);
            if (measure > 0 && racing >= std::max(10.0, g_freeze) + measure) { why = "measured", rc = 0; break; }
            still = n == last ? still + 0.5 : 0, last = n;
            if (still >= 40) { why = "HANG: no frame for 40 s", rc = 4; break; }
            std::ifstream f(dir + "/logs/autorace_status.txt");
            std::string s((std::istreambuf_iterator<char>(f)), {});
            // (SAART_AFTER: seconds to stay on after the finish, for the results screens)
            static const double after = std::getenv("SAART_AFTER") ? std::atof(std::getenv("SAART_AFTER")) : 0;
            static double over = 0;
            if (s.find("race_over 1") != std::string::npos && (over += 0.5) > after) { why = "race over", rc = 0; break; }
        }
        meter(true);
        ab_print();
        std::printf("[mac] %s: %llu frames, %.0f s\n", why, (unsigned long long)guest::gl_frame_count(), std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count());
        std::fflush(stdout), std::fflush(stderr);
        std::_Exit(rc);
    }
}
