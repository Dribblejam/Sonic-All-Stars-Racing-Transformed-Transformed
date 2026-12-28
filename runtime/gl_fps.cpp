// Host-side frame-rate counter (see gl_fps.h).
#include "gl_fps.h"

#include <algorithm>
#include <atomic>

#include <chrono>
#include <cmath>
#include <mutex>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "host_config.h"
#include "imports_internal.h"

#if defined(_WIN32) && !defined(_WIN64)
#define FPS_CALL __stdcall
#else
#define FPS_CALL
#endif

namespace guest {
std::atomic<uint64_t> g_fg_shown{0};
namespace fps {
namespace {

typedef uint32_t U;
typedef int32_t I;

#define FPS_FUNCS(X)                                                     \
    X(void, glActiveTexture, (U))                                        \
    X(void, glAttachShader, (U, U))                                      \
    X(void, glBindAttribLocation, (U, U, const char*))                   \
    X(void, glBindBuffer, (U, U))                                        \
    X(void, glBindFramebuffer, (U, U))                                   \
    X(void, glBindTexture, (U, U))                                       \
    X(void, glBlendEquationSeparate, (U, U))                             \
    X(void, glBlendFuncSeparate, (U, U, U, U))                           \
    X(void, glBufferData, (U, intptr_t, const void*, U))                 \
    X(void, glColorMask, (uint8_t, uint8_t, uint8_t, uint8_t))           \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDisable, (U))                                              \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glEnable, (U))                                               \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glGenTextures, (I, U*))                                      \
    X(void, glGetIntegerv, (U, I*))                                      \
    X(void, glGetProgramiv, (U, U, I*))                                  \
    X(I, glGetUniformLocation, (U, const char*))                         \
    X(void, glLinkProgram, (U))                                          \
    X(void, glPixelStorei, (U, I))                                       \
    X(void, glShaderSource, (U, I, const char* const*, const I*))        \
    X(void, glTexImage2D, (U, I, I, I, I, I, U, U, const void*))         \
    X(void, glTexParameteri, (U, U, I))                                  \
    X(void, glUniform1i, (I, I))                                         \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))

struct Gl {
#define DECL(ret, name, args) ret(FPS_CALL* name) args = nullptr;
    FPS_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false;      // functions present
bool g_failed = false;  // resource creation failed: stay off

U g_prog = 0, g_vao = 0, g_vbo = 0, g_tex = 0;
I g_tex_w = 0, g_tex_h = 0;
std::string g_text;  // what the texture shows
std::mutex g_msg_mu;
std::string g_msg;  // show_message: shown instead of the frame rate until g_msg_until
std::chrono::steady_clock::time_point g_msg_until;

// frame-rate measurement
std::chrono::steady_clock::time_point g_t0;
int g_frames = 0;
bool g_started = false;

// 5x7 glyphs, one byte per row, bit 4 = leftmost column
struct Glyph { char ch; uint8_t rows[7]; };
const Glyph kFont[] = {
    {'0', {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}},
    {'1', {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E}},
    {'2', {0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F}},
    {'3', {0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E}},
    {'4', {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02}},
    {'5', {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E}},
    {'6', {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}},
    {'7', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
    {'8', {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}},
    {'9', {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C}},
    {'F', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}},
    {'P', {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}},
    {'S', {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}},
    // the heat words (set_thermal)
    {'O', {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
    {'K', {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}},
    {'W', {0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0A}},
    {'A', {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
    {'R', {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}},
    {'M', {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}},
    {'H', {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
    {'T', {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
    {'C', {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}},
    {'I', {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}},
    // the rest of the alphabet and % - . for show_message (the LOOK setting cycled by a four-finger tap)
    {'B', {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E}},
    {'D', {0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C}},
    {'E', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}},
    {'G', {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}},
    {'J', {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C}},
    {'L', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}},
    {'N', {0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11}},
    {'Q', {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D}},
    {'U', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
    {'V', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}},
    {'X', {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}},
    {'Y', {0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04}},
    {'Z', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F}},
    {'%', {0x18, 0x19, 0x02, 0x04, 0x08, 0x13, 0x03}},
    {'-', {0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00}},
    {'.', {0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C}},
};
// the phone's heat level (iOS thermal state 0 nominal .. 3 critical), shown after the frame rate in its colour
std::atomic<int> g_thermal{-1};
const char* const kHeatWord[4] = {"OK", "WARM", "HOT", "CRIT"};
const uint8_t kHeatRgb[4][3] = {{120, 255, 120}, {255, 220, 60}, {255, 140, 40}, {255, 60, 60}};
const uint8_t* glyph(char ch) {
    for (const Glyph& g : kFont)
        if (g.ch == ch) return g.rows;
    return nullptr;  // space
}

const char* kVs = R"(
attribute vec2 a_pos;
attribute vec2 a_uv;
varying vec2 v_uv;
void main() { v_uv = a_uv; gl_Position = vec4(a_pos, 0.0, 1.0); }
)";
const char* kFs = R"(
precision mediump float;
varying vec2 v_uv;
uniform sampler2D u_tex;
void main() { gl_FragColor = texture2D(u_tex, v_uv); }
)";

U compile(U type, const char* src) {
    U s = gl.glCreateShader(type);
    gl.glShaderSource(s, 1, &src, nullptr);
    gl.glCompileShader(s);
    return s;
}

bool create_resources() {
    g_prog = gl.glCreateProgram();
    gl.glAttachShader(g_prog, compile(0x8B31, kVs));  // VERTEX_SHADER
    gl.glAttachShader(g_prog, compile(0x8B30, kFs));  // FRAGMENT_SHADER
    gl.glBindAttribLocation(g_prog, 0, "a_pos");
    gl.glBindAttribLocation(g_prog, 1, "a_uv");
    gl.glLinkProgram(g_prog);
    I linked = 0;
    gl.glGetProgramiv(g_prog, 0x8B82, &linked);  // LINK_STATUS
    if (!linked) return false;
    gl.glUseProgram(g_prog);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog, "u_tex"), 0);
    gl.glGenVertexArraysOES(1, &g_vao);
    gl.glBindVertexArrayOES(g_vao);
    gl.glGenBuffers(1, &g_vbo);
    gl.glBindBuffer(0x8892, g_vbo);  // ARRAY_BUFFER
    gl.glEnableVertexAttribArray(0);
    gl.glEnableVertexAttribArray(1);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 16, (const void*)0);  // FLOAT
    gl.glVertexAttribPointer(1, 2, 0x1406, 0, 16, (const void*)8);
    gl.glGenTextures(1, &g_tex);
    return g_prog && g_vao && g_vbo && g_tex;
}

// Rasterizes `text` at one texel per font dot: 1 dot of box padding, 1 dot between glyphs.
void upload_text(const std::string& text) {
    const int pad = 1, adv = 6;
    const size_t heat_at = text.find("  ");  // the heat word follows two spaces
    const int th = g_thermal.load();
    g_tex_w = pad * 2 + (int)text.size() * adv - 1;
    g_tex_h = pad * 2 + 7;
    std::vector<uint8_t> px((size_t)g_tex_w * g_tex_h * 4);
    for (size_t i = 0; i < px.size(); i += 4) px[i + 3] = 115;  // box: black at 45%
    for (size_t k = 0; k < text.size(); ++k) {
        const uint8_t* rows = glyph(text[k]);
        if (!rows) continue;
        for (int y = 0; y < 7; ++y)
            for (int x = 0; x < 5; ++x)
                if (rows[y] & (0x10 >> x)) {
                    uint8_t* p = &px[(((size_t)(pad + y) * g_tex_w) + pad + k * adv + x) * 4];
                    p[0] = p[1] = p[2] = p[3] = 255;
                    if (heat_at != std::string::npos && k > heat_at && th >= 0 && th <= 3)
                        p[0] = kHeatRgb[th][0], p[1] = kHeatRgb[th][1], p[2] = kHeatRgb[th][2];
                }
    }
    gl.glBindTexture(0x0DE1, g_tex);
    gl.glPixelStorei(0x0CF5, 1);  // UNPACK_ALIGNMENT
    gl.glTexImage2D(0x0DE1, 0, 0x1908, g_tex_w, g_tex_h, 0, 0x1908, 0x1401, px.data());  // RGBA, UNSIGNED_BYTE
    gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);  // MIN_FILTER NEAREST
    gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);  // MAG_FILTER NEAREST
    gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);  // CLAMP_TO_EDGE
    gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
    g_text = text;
}

struct Saved {
    I fb, prog, vao, abuf, active, tex, vp[4], cmask[4], unpack;
    I blend, src_rgb, dst_rgb, src_a, dst_a, eq_rgb, eq_a;
    I depth_test, cull, scissor, stencil;
};
void save(Saved& s) {
    gl.glGetIntegerv(0x8CA6, &s.fb);
    gl.glGetIntegerv(0x8B8D, &s.prog);
    gl.glGetIntegerv(0x85B5, &s.vao);  // VERTEX_ARRAY_BINDING_OES
    gl.glGetIntegerv(0x8894, &s.abuf);
    gl.glGetIntegerv(0x84E0, &s.active);
    gl.glActiveTexture(0x84C0);
    gl.glGetIntegerv(0x8069, &s.tex);
    gl.glGetIntegerv(0x0BA2, s.vp);
    gl.glGetIntegerv(0x0C23, s.cmask);
    gl.glGetIntegerv(0x0CF5, &s.unpack);
    gl.glGetIntegerv(0x0BE2, &s.blend);
    gl.glGetIntegerv(0x80C9, &s.src_rgb);
    gl.glGetIntegerv(0x80C8, &s.dst_rgb);
    gl.glGetIntegerv(0x80CB, &s.src_a);
    gl.glGetIntegerv(0x80CA, &s.dst_a);
    gl.glGetIntegerv(0x8009, &s.eq_rgb);
    gl.glGetIntegerv(0x883D, &s.eq_a);
    gl.glGetIntegerv(0x0B71, &s.depth_test);
    gl.glGetIntegerv(0x0B44, &s.cull);
    gl.glGetIntegerv(0x0C11, &s.scissor);
    gl.glGetIntegerv(0x0B90, &s.stencil);
}
void enable(U cap, I on) { on ? gl.glEnable(cap) : gl.glDisable(cap); }
void restore(const Saved& s) {
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, (U)s.tex);
    gl.glActiveTexture((U)s.active);
    gl.glBindVertexArrayOES((U)s.vao);
    gl.glBindBuffer(0x8892, (U)s.abuf);
    gl.glUseProgram((U)s.prog);
    gl.glBindFramebuffer(0x8D40, (U)s.fb);
    gl.glViewport(s.vp[0], s.vp[1], s.vp[2], s.vp[3]);
    gl.glColorMask((uint8_t)s.cmask[0], (uint8_t)s.cmask[1], (uint8_t)s.cmask[2], (uint8_t)s.cmask[3]);
    gl.glPixelStorei(0x0CF5, s.unpack);
    gl.glBlendFuncSeparate((U)s.src_rgb, (U)s.dst_rgb, (U)s.src_a, (U)s.dst_a);
    gl.glBlendEquationSeparate((U)s.eq_rgb, (U)s.eq_a);
    enable(0x0BE2, s.blend);
    enable(0x0B71, s.depth_test);
    enable(0x0B44, s.cull);
    enable(0x0C11, s.scissor);
    enable(0x0B90, s.stencil);
}

}  // namespace

void init(void* (*get_proc)(const char*)) {
    if (!get_proc) return;  // (loaded without the counter too: show_message)
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(FPS_CALL*) args>(get_proc(#name));            \
    if (!gl.name) all = false;
    FPS_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
    host_log(g_ok ? "[fps] overlay ready\n" : "[fps] GL functions missing (VAO extension?): counter off\n");
}

std::mutex g_box_mu;
float g_box[4] = {0, 0, 0, 0};
uint64_t g_box_count = 0, g_box_frame = 0, g_box_seen = 0;
bool counter_hit(float nx, float ny) {
    std::lock_guard<std::mutex> lk(g_box_mu);
    if (g_box[2] <= g_box[0]) return false;  // never drawn (SHOW FPS off: where it would be, for the long press)
    // (a finger's width around it: the box is ~9 pt high)
    const float px = 0.02f, py = 0.03f;  // (kept clear of the pause button just below)
    return nx >= g_box[0] - px && nx <= g_box[2] + px && ny >= g_box[1] - py && ny <= g_box[3] + py;
}
void show_message(const std::string& text, float seconds) {
    std::lock_guard<std::mutex> lk(g_msg_mu);
    g_msg = text;
    g_msg_until = std::chrono::steady_clock::now() + std::chrono::milliseconds((int)(seconds * 1000.0f));
}

void frame_end() {
    if (!g_ok || g_failed) return;
    // frames per second over half-second windows
    auto now = std::chrono::steady_clock::now();
    if (!g_started) g_t0 = now, g_started = true;
    ++g_frames;
    double secs = std::chrono::duration<double>(now - g_t0).count();
    std::string text = g_text;
    if (secs >= 0.5) {
        char b[24];
        const int th = g_thermal.load();
        static uint64_t fg_last = 0;  // (FRAME GENERATION: what reaches the screen; the log line below keeps the drawn frames)
        const uint64_t fg_now = g_fg_shown.load(), fg_new = fg_now - fg_last;
        fg_last = fg_now;
        std::snprintf(b, sizeof b, th >= 0 && th <= 3 ? "%d FPS  %s" : "%d FPS", (int)((fg_new ? (double)fg_new : (double)g_frames) / secs + 0.5), th >= 0 && th <= 3 ? kHeatWord[th] : "");
        text = b;
        {   // checker (owner, 2026-11-28: FPS 30 "displayed 38fps ... drop to 36, 35, 37" while the log measured 33.3 ms frames):
            // what the counter showed, every 10 s, next to its own frame count and window
            static double shown_sum = 0, win_s = 0;
            static int shown_n = 0, lo = 1000, hi = 0, frames = 0;
            const int v = (int)(g_frames / secs + 0.5);
            shown_sum += v, ++shown_n, lo = std::min(lo, v), hi = std::max(hi, v), frames += g_frames, win_s += secs;
            if (win_s >= 10.0) {
                char m[160];
                std::snprintf(m, sizeof m, "[fps] counter last %.1f s: showed %.1f on average (%d .. %d); %d frames counted = %.1f per second\n",
                              win_s, shown_sum / shown_n, lo, hi, frames, frames / win_s);
                host_log(m);
                shown_sum = 0, shown_n = 0, lo = 1000, hi = 0, frames = 0, win_s = 0;
            }
        }
        g_frames = 0;
        g_t0 = now;
    }
    {
        std::lock_guard<std::mutex> lk(g_msg_mu);
        if (!g_msg.empty() && now < g_msg_until) text = g_msg;
        else if (!host_config().show_fps) {  // the box of "60 FPS  FAIR", unseen: holding there still switches the AI drive (2026-12-27)
            const HostConfig& hc = host_config();
            if (hc.width > 0 && hc.height > 0) {
                const float dot = (float)std::max(hc.height / 300, 2), x1 = (float)hc.width - 3.0f * dot - (float)hc.safe_right, y0 = 3.0f * dot;
                std::lock_guard<std::mutex> lb(g_box_mu);
                g_box[0] = (x1 - 73.0f * dot) / (float)hc.width, g_box[1] = y0 / (float)hc.height;
                g_box[2] = x1 / (float)hc.width, g_box[3] = (y0 + 9.0f * dot) / (float)hc.height;
            }
            return;
        }
        else if (text == g_msg) text.clear();  // the message ended: the next measurement takes over
    }
    if (text.empty()) return;  // nothing measured yet

    const HostConfig& cfg = host_config();
    I w = cfg.width, h = cfg.height;
    if (w <= 0 || h <= 0) return;
    Saved s;
    save(s);
    if (!g_prog && !create_resources()) {
        g_failed = true;
        restore(s);
        host_log("[fps] resource creation failed: counter off\n");
        return;
    }
    if (text != g_text) {
        gl.glActiveTexture(0x84C0);
        upload_text(text);
    }
    // about 9 pt on a phone: one font dot = h/300 px (4 px at 1320 high), at least 2
    int dot = h / 300 > 2 ? h / 300 : 2;
    int bw = g_tex_w * dot, bh = g_tex_h * dot;
    int margin = dot * 3;
    int x1 = w - margin - cfg.safe_right, x0 = x1 - bw;  // pixels, origin bottom left
    int y1 = h - margin, y0 = y1 - bh;
    {   // the counter's box for touches (gl_fps_counter_hit): 0..1 of the view, y down
        std::lock_guard<std::mutex> lk(g_box_mu);
        g_box[0] = (float)x0 / w, g_box[1] = 1.0f - (float)y1 / h, g_box[2] = (float)x1 / w, g_box[3] = 1.0f - (float)y0 / h;
        g_box_frame = g_box_count++;
    }
    auto nx = [w](int x) { return 2.0f * x / w - 1.0f; };
    auto ny = [h](int y) { return 2.0f * y / h - 1.0f; };
    const float quad[16] = {nx(x0), ny(y0), 0, 1, nx(x1), ny(y0), 1, 1,
                            nx(x0), ny(y1), 0, 0, nx(x1), ny(y1), 1, 0};

    gl.glBindFramebuffer(0x8D40, 0);
    gl.glViewport(0, 0, w, h);
    gl.glDisable(0x0B71);  // DEPTH_TEST
    gl.glDisable(0x0B44);  // CULL_FACE
    gl.glDisable(0x0C11);  // SCISSOR_TEST
    gl.glDisable(0x0B90);  // STENCIL_TEST
    gl.glColorMask(1, 1, 1, 1);
    gl.glEnable(0x0BE2);   // BLEND
    gl.glBlendEquationSeparate(0x8006, 0x8006);                // FUNC_ADD
    gl.glBlendFuncSeparate(0x0302, 0x0303, 0x0001, 0x0303);  // SRC_ALPHA, ONE_MINUS_SRC_ALPHA; ONE, ONE_MINUS_SRC_ALPHA
    gl.glUseProgram(g_prog);
    gl.glBindVertexArrayOES(g_vao);
    gl.glBindBuffer(0x8892, g_vbo);
    gl.glBufferData(0x8892, sizeof quad, quad, 0x88E0);  // STREAM_DRAW
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_tex);
    gl.glDrawArrays(0x0005, 0, 4);  // TRIANGLE_STRIP
    restore(s);
}

void set_thermal(int level) { g_thermal = level; }

// ---- the controller's cursor ----
std::atomic<float> g_cur_x{0.5f}, g_cur_y{0.5f};
std::atomic<int> g_cur_state{0};
void set_cursor(float x, float y, int state) { g_cur_x = x, g_cur_y = y, g_cur_state = state; }

// A ring with a dot at the place it points to, gold with a dark edge (white was lost on the game's white and blue buttons); pressed: smaller and filled.
void cursor_texture(U tex, bool pressed) {
    const int n = 128;
    std::vector<uint8_t> px((size_t)n * n * 4);
    auto cover = [](float d) { return std::clamp(0.5f - d, 0.0f, 1.0f); };  // d: signed distance to the edge, texels
    for (int y = 0; y < n; ++y)
        for (int x = 0; x < n; ++x) {
            const float r = std::hypot(x + 0.5f - n / 2, y + 0.5f - n / 2), ring = pressed ? 40.0f : 52.0f, half = pressed ? 5.0f : 4.0f;
            const float edge = std::fabs(r - ring) - half, dot = r - 7.0f;
            const float white = std::max(cover(edge), cover(dot)), dark = 0.65f * std::max(cover((edge - 3.0f) / 3.0f), cover((dot - 3.0f) / 3.0f));
            const float fill = (pressed ? 0.45f : 0.12f) * cover(r - ring);
            const float w = std::max(white, fill * (1.0f - dark)), al = std::max(white, std::max(dark, fill));  // straight alpha
            uint8_t* p = &px[((size_t)y * n + x) * 4];
            const float k = al > 0 ? std::min(1.0f, w / al) : 0.0f;
            p[0] = (uint8_t)(255.0f * k), p[1] = (uint8_t)(200.0f * k), p[2] = (uint8_t)(30.0f * k), p[3] = (uint8_t)(255.0f * al);
        }
    gl.glBindTexture(0x0DE1, tex);
    gl.glPixelStorei(0x0CF5, 1);
    gl.glTexImage2D(0x0DE1, 0, 0x1908, n, n, 0, 0x1908, 0x1401, px.data());
    gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);  // LINEAR
    gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
    gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);  // CLAMP_TO_EDGE
    gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
}

void cursor_frame_end() {
    const int state = g_cur_state.load(), w = host_config().width, h = host_config().height;
    if (!state || !g_ok || g_failed || w <= 0 || h <= 0) return;
    Saved s;
    save(s);
    static U tex[2] = {0, 0};
    if (!g_prog && !create_resources()) {
        g_failed = true;
        restore(s);
        host_log("[fps] resource creation failed: counter and cursor off\n");
        return;
    }
    gl.glActiveTexture(0x84C0);
    if (!tex[0]) {
        gl.glGenTextures(2, tex);
        cursor_texture(tex[0], false), cursor_texture(tex[1], true);
    }
    const float ry = 0.1f, rx = ry * (float)h / (float)w, cx = 2.0f * g_cur_x.load() - 1.0f, cy = 1.0f - 2.0f * g_cur_y.load();  // (the ring 8 % of the picture's height across)
    const float quad[16] = {cx - rx, cy - ry, 0, 1, cx + rx, cy - ry, 1, 1, cx - rx, cy + ry, 0, 0, cx + rx, cy + ry, 1, 0};
    gl.glBindFramebuffer(0x8D40, 0);
    gl.glViewport(0, 0, w, h);
    gl.glDisable(0x0B71), gl.glDisable(0x0B44), gl.glDisable(0x0C11), gl.glDisable(0x0B90);  // depth, cull, scissor, stencil
    gl.glColorMask(1, 1, 1, 1);
    gl.glEnable(0x0BE2);
    gl.glBlendEquationSeparate(0x8006, 0x8006);
    gl.glBlendFuncSeparate(0x0302, 0x0303, 0x0001, 0x0303);
    gl.glUseProgram(g_prog);
    gl.glBindVertexArrayOES(g_vao);
    gl.glBindBuffer(0x8892, g_vbo);
    gl.glBufferData(0x8892, sizeof quad, quad, 0x88E0);
    gl.glBindTexture(0x0DE1, tex[state == 2]);
    gl.glDrawArrays(0x0005, 0, 4);
    restore(s);
}

// Up at once, down only after the phone has stayed cooler for 60 s, so the look does not flip at a state boundary.
int heat_step() {
    if (!host_config().heat_response) return 0;
    static std::atomic<int> step{0};
    static std::atomic<int64_t> cool_since{0};
    const int want = std::max(0, std::min(g_thermal.load(), 2)), cur = step.load();
    if (want == cur) {
        cool_since = 0;
        return cur;
    }
    int next = cur;
    if (want > cur) {
        next = want;
        cool_since = 0;
    } else {
        const int64_t now = std::chrono::duration_cast<std::chrono::seconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
        int64_t since = cool_since.load();
        if (!since) cool_since = now;
        else if (now - since >= 60) next = want, cool_since = 0;
    }
    int expected = cur;
    if (next != cur && step.compare_exchange_strong(expected, next)) {
        char b[120];
        std::snprintf(b, sizeof b, "[heat] effects step %d -> %d (thermal level %d)\n", cur, next, g_thermal.load());
        host_log(b);
    }
    return step.load();
}

}  // namespace fps
bool gl_fps_counter_hit(float nx, float ny) { return fps::counter_hit(nx, ny); }
}  // namespace guest
