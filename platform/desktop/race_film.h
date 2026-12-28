// Filming a race on the Mac benches (mac_run.mm, and the original SAART's bench): a clean picture, no HUD, exactly 60 frames a second of
// game time however long a frame takes. Included once by each bench.
//   SAART_RFILM=out.mp4   the race from the HUD's first frame to SAART_RFILM_END seconds on the race clock ("-": the clock only, no video)
//   SAART_FLY=out.mp4     the track's flyover instead: one pass of its scenic cameras, the first shot to where they begin again
//   SAART_RACER=0x<hash>  the original's bench: the driver
//   SAART_LEND=0x<hash>   the original's bench: this track in place of every cup's first race; SAART_TRACKS=1 prints the track table
//   SAART_MFILM=out.mp4   the menus: 60 frames a second of game time from the start, frames SAART_MFILM_SPAN="a,b" kept; SAART_MTAPS="frame:x,y;..."
//                         finger taps (frame:x,y,x2,y2: a drag of 30 frames) at x, y (0..1 of the picture)
//   SAART_WAV=out.raw     the sound at the real pace (a run of its own: its clock is not the film's)
// out.mp4.txt / out.raw.txt: where GO is ("go <video frame or sound frame>"), to line them up
#pragma once
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <sys/statvfs.h>

#include "audio_sink.h"
#include "gl_bridge.h"
#include "host_config.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" { extern void (*override_fn_0037abc8)(CPUState*); }

namespace rfilm {
inline void* (*g_proc)(const char*) = nullptr;
template <class F> F gl(const char* n) {
    static std::map<std::string, void*> m;
    void*& p = m[n];
    if (!p) p = g_proc(n);
    return (F)p;
}
inline bool wanted() { return std::getenv("SAART_MFILM") || std::getenv("SAART_FLY") || std::getenv("SAART_LEND") || std::getenv("SAART_RACER") || std::getenv("SAART_RFILM") || std::getenv("SAART_WAV"); }
inline FILE* g_pipe = nullptr;
inline bool g_on = false, g_go = false;
inline uint32_t g_prog = 0;
inline uint64_t g_frames = 0, g_sound = 0;
inline std::map<uint32_t, bool> g_ui;

inline void clock(CPUState* c) {
    const uint32_t t = c->r[0];
    const float dt = 1.0f / 60.0f;
    uint32_t u;
    std::memcpy(&u, &dt, 4);
    st32(t + 8, u), c->r[0] = u, c->r[15] = c->r[14];
}
inline float race_time() { const uint32_t u = ld32(0x00a63850u); float f; std::memcpy(&f, &u, 4); return f; }
inline void mark(const char* env, uint64_t n) {
    if (const char* p = std::getenv(env); p && *p != '-')
        if (FILE* f = std::fopen((std::string(p) + ".txt").c_str(), "w")) std::fprintf(f, "go %llu\n", (unsigned long long)n), std::fclose(f);
    std::printf("[film] GO at %s frame %llu\n", env, (unsigned long long)n);
}
inline void use(uint32_t p) {
    g_prog = p, gl<void (*)(uint32_t)>("glUseProgram")(p);
    if (g_on && p && !g_ui.count(p)) g_ui[p] = gl<int (*)(uint32_t, const char*)>("glGetUniformLocation")(p, "gWorld.col[0]") >= 0;
}
inline bool skip() {  // the HUD: placed in the world, drawn to the screen without the depth test (the full-screen passes have no gWorld)
    static const bool menu = std::getenv("SAART_MFILM") != nullptr;
    if (menu || !g_on || !g_pipe || !g_ui[g_prog]) return false;
    int fb = 0, depth = 0;
    gl<void (*)(uint32_t, int*)>("glGetIntegerv")(0x8CA6, &fb), gl<void (*)(uint32_t, int*)>("glGetIntegerv")(0x0B71, &depth);
    return fb == 0 && !depth;
}
inline void arrays(uint32_t m, int f, int n) { if (!skip()) gl<void (*)(uint32_t, int, int)>("glDrawArrays")(m, f, n); }
inline void elements(uint32_t m, int n, uint32_t t, const void* i) { if (!skip()) gl<void (*)(uint32_t, int, uint32_t, const void*)>("glDrawElements")(m, n, t, i); }
// RaceHandler's scenic cameras: {group name, kind (2: over and over), shot} and the group asked for, not begun yet
inline int fly_shot() {
    const uint32_t cur = ld32(0x00947c14u), ask = ld32(0x00947ef4u), track = ld32(0x009475ecu);
    if (!cur || !ask || !track || !ld32(track) || ld32(ask) || !ld32(cur) || ld32(cur + 4) != 2) return -1;
    return (int)ld32(cur + 8);
}
inline void lend() {
    if (static const char* e = std::getenv("SAART_LEND"); e) {
        static const uint32_t h = (uint32_t)std::strtoul(e, nullptr, 16);
        for (uint32_t i = 0, n = ld32(0x00a5cab0u); i < n && i < 32; ++i)
            if (const uint32_t gp = ld32(0x00a5c93cu + 4 * i)) st32(gp + 0x5c, h);
    }
    if (static const char* e = std::getenv("SAART_RACER"); e && !g_on && ld32(0x00a5cab0u)) {  // the driver: ciOSCharacterSelect::m_uSelectedRacerHash
        static const uint32_t h = (uint32_t)std::strtoul(e, nullptr, 16);
        st32(0x00a567bcu, h);
    }
    static bool done = !std::getenv("SAART_TRACKS");
    if (done || !ld32(0x00a5cab0u)) return;
    done = true;
    const uint32_t tab = ld32(ld32(0x009470a8u)), n = ld32(ld32(0x00943fa0u));
    auto s = [](uint32_t a) { return a ? (const char*)(g_guest_mem + a) : "-"; };
    for (uint32_t i = 0; i < n && i < 64; ++i) { const uint32_t r = tab + 0x17c * i; std::printf("[track] %08x %s %s %s\n", ld32(r), s(ld32(r + 0xc)), s(ld32(r + 0x10)), s(ld32(r + 0x50))); }
    std::fflush(stdout);
}
inline FILE* encoder(const char* out) {
    const guest::HostConfig& h = guest::host_config();
    const char *z = std::getenv("SAART_OUT"), *r = std::getenv("SAART_RATE");
    return popen(("ffmpeg -y -loglevel error -f rawvideo -pix_fmt rgba -s " + std::to_string(h.width) + "x" + std::to_string(h.height) + " -r 60 -i - -vf vflip,scale=" + (z ? z : "iw:ih") +
                  ":flags=lanczos:out_color_matrix=bt709,format=yuv420p -c:v hevc_videotoolbox -b:v " + (r ? r : "30M") + " -tag:v hvc1 -colorspace bt709 -color_primaries bt709 -color_trc bt709 '" + out + "'").c_str(), "w");
}
inline void menu_film(const char* out) {
    static uint64_t n = 0, a = 0, b = 0;
    static FILE* p = nullptr;
    const guest::HostConfig& h = guest::host_config();
    if (!n) {
        override_fn_0037abc8 = clock;
        if (const char* e = std::getenv("SAART_MFILM_SPAN")) { unsigned long long x = 0, y = 0; std::sscanf(e, "%llu,%llu", &x, &y), a = x, b = y; }
    }
    ++n;
    static const char* e = std::getenv("SAART_MTAPS");
    static float x = 0, y = 0, x2 = 0, y2 = 0;
    static uint64_t down = 0, len = 0;
    if (down) {
        const float k = std::min(1.0f, (float)(n - down) / (float)len);
        const float px = (x + (x2 - x) * k) * h.width, py = (y + (y2 - y) * k) * h.height;
        if (n - down >= len) guest::android::push_touch(1, 0, px, py), down = 0;
        else if (len > 8) guest::android::push_touch(2, 0, px, py);
    } else if (e && *e) {
        unsigned long long at = 0;
        const int k = std::sscanf(e, "%llu:%f,%f,%f,%f", &at, &x, &y, &x2, &y2);
        if (k >= 3 && n >= at) {
            if (k < 5) x2 = x, y2 = y;
            down = n, len = k < 5 ? 6 : 30;
            guest::android::push_touch(0, 0, x * h.width, y * h.height);
            const char* z = std::strchr(e, ';');
            e = z ? z + 1 : "";
        }
    }
    if (n < a) return;
    if (!p) p = encoder(out);
    static std::vector<uint8_t> px((size_t)h.width * h.height * 4);
    gl<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, 0);
    gl<void (*)(int, int, int, int, uint32_t, uint32_t, void*)>("glReadPixels")(0, 0, h.width, h.height, 0x1908, 0x1401, px.data());
    if (p) std::fwrite(px.data(), 1, px.size(), p);
    if (n >= b) {
        if (p) pclose(p);
        std::printf("[film] menu done: frames %llu - %llu\n", (unsigned long long)a, (unsigned long long)n), std::fflush(stdout), std::_Exit(0);
    }
}
inline uint32_t swap(void* d, void* s) {
    if (static const char* mf = std::getenv("SAART_MFILM"); mf) {
        menu_film(mf);
        return gl<uint32_t (*)(void*, void*)>("eglSwapBuffers")(d, s);
    }
    static const char* fly = std::getenv("SAART_FLY");
    lend();
    const int shot = fly ? fly_shot() : -1;
    const guest::HostConfig& h = guest::host_config();
    const char* out = fly ? fly : std::getenv("SAART_RFILM");
    if (!g_on && (fly ? shot >= 0 : guest::race_hud_frame() != 0)) {
        g_on = true;
        if (out) override_fn_0037abc8 = clock;
        if (out && *out != '-') {
            const std::string z = std::to_string(h.width) + "x" + std::to_string(h.height);
            g_pipe = popen(("ffmpeg -y -loglevel error -f rawvideo -pix_fmt rgba -s " + z + " -r 60 -i - -vf vflip,scale=" + std::string(std::getenv("SAART_OUT") ? std::getenv("SAART_OUT") : "iw:ih") + ":flags=lanczos:out_color_matrix=bt709:out_range=tv,format=yuv420p"
                            " -c:v hevc_videotoolbox -b:v " + std::string(std::getenv("SAART_RATE") ? std::getenv("SAART_RATE") : "90M") + " -tag:v hvc1 -colorspace bt709 -color_primaries bt709 -color_trc bt709 '" + std::string(out) + "'").c_str(), "w");
        }
    }
    if (static const char* pp = std::getenv("SAART_FLY_PROBE"); pp && g_on) {  // "x,y,frame" (0..1 from the top left): the light breakdown there
        static float x = 0, y = 0; static int at = -1;
        if (at < 0) std::sscanf(pp, "%f,%f,%d", &x, &y, &at);
        if ((int)g_frames == at) guest::gl_set_probe_point(x, y), guest::gl_request_trace();
    }
    if (g_on && fly) {
        static int last = -1, top = 0;
        if (shot != last) std::printf("[film] shot %d from frame %llu\n", shot, (unsigned long long)g_frames), std::fflush(stdout);
        if (shot < last || g_frames > 60 * 120) {
            if (g_pipe) pclose(g_pipe);
            std::printf("[film] flyover done: %llu frames, %d shots, ended by %s\n", (unsigned long long)g_frames, top + 1, shot == 0 ? "its loop" : shot < 0 ? "its stop" : "the time limit"), std::fflush(stdout), std::_Exit(0);
        }
        last = shot, top = shot > top ? shot : top;
    }
    if (g_on) {
        const float t = race_time();
        if (!fly && !g_go && t > 0 && t < 1) g_go = true, out ? mark("SAART_RFILM", g_frames) : mark("SAART_WAV", g_sound);
        if (g_pipe) {
            static std::vector<uint8_t> px((size_t)h.width * h.height * 4);
            int fb = 0;
            gl<void (*)(uint32_t, int*)>("glGetIntegerv")(0x8CA6, &fb);
            gl<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, 0);
            gl<void (*)(int, int, int, int, uint32_t, uint32_t, void*)>("glReadPixels")(0, 0, h.width, h.height, 0x1908, 0x1401, px.data());
            gl<void (*)(uint32_t, uint32_t)>("glBindFramebuffer")(0x8D40, (uint32_t)fb);
            std::fwrite(px.data(), 1, px.size(), g_pipe);
        }
        ++g_frames;
        // stopped at once: another track than the one asked for, far past the end, or the disk nearly full
        const char* wrong = nullptr;
        static const char* want = std::getenv("SAART_LEND");
        const uint32_t ti = ld32(0x00a62114u + 4);
        if (want && ti && ld32(ti) != (uint32_t)std::strtoul(want, nullptr, 16)) wrong = "the wrong track";
        if (const char* e = std::getenv("SAART_RFILM_END"); e && g_frames > 60 * (uint64_t)(std::atof(e) + 90)) wrong = "far past its end";
        if (g_frames % 300 == 0) { struct statvfs v; if (!statvfs(".", &v) && (double)v.f_bavail * v.f_frsize < 1.2e9) wrong = "the disk nearly full"; }
        if (wrong) {
            if (g_pipe) pclose(g_pipe);
            std::printf("[film] STOPPED: %s, frame %llu\n", wrong, (unsigned long long)g_frames), std::fflush(stdout), std::_Exit(3);
        }
        static const double end = std::getenv("SAART_RFILM_END") ? std::atof(std::getenv("SAART_RFILM_END")) : 1e9;
        if (g_go && t >= end) {
            if (g_pipe) pclose(g_pipe);
            std::printf("[film] done: %llu frames, race clock %.2f\n", (unsigned long long)g_frames, t), std::fflush(stdout), std::_Exit(0);
        }
    }
    return gl<uint32_t (*)(void*, void*)>("eglSwapBuffers")(d, s);
}
inline void* hook(const char* n) {  // from the bench's get_proc
    if (!wanted()) return nullptr;
    static const std::map<std::string, void*> m = {{"glUseProgram", (void*)use}, {"glDrawArrays", (void*)arrays}, {"glDrawElements", (void*)elements}, {"eglSwapBuffers", (void*)swap}};
    const auto i = m.find(n);
    return i == m.end() ? nullptr : i->second;
}
struct Sink : guest::AudioSink {
    FILE* f;
    int rate, frame;
    uint64_t n = 0;
    std::chrono::steady_clock::time_point t0 = std::chrono::steady_clock::now();
    Sink(FILE* f_, int r, int fb) : f(f_), rate(r), frame(fb) {}
    ~Sink() override { std::fclose(f); }
    bool write(const void* p, uint32_t k) override {
        std::fwrite(p, frame, k, f), n += k, g_sound = n;
        std::this_thread::sleep_until(t0 + std::chrono::microseconds(n * 1000000 / rate));
        return true;
    }
    guest::AudioSinkStats stats() const override { guest::AudioSinkStats s; s.frames_written = n; return s; }
};
inline std::unique_ptr<guest::AudioSink> sink(int rate, int ch, int bits, std::string* err) {
    FILE* f = std::fopen(std::getenv("SAART_WAV"), "wb");
    if (!f) { *err = "SAART_WAV"; return nullptr; }
    std::printf("[film] sound: %d Hz, %d channels, %d bits\n", rate, ch, bits);
    return std::make_unique<Sink>(f, rate, ch * bits / 8);
}
}  // namespace rfilm
