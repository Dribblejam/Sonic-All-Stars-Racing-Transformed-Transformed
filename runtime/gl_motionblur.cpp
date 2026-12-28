// Host-side camera motion blur (see gl_motionblur.h).
#include "gl_motionblur.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>

#include "gl_bridge.h"
#include "host_config.h"
#include "imports_internal.h"

#if defined(_WIN32) && !defined(_WIN64)
#define MB_CALL __stdcall
#else
#define MB_CALL
#endif

namespace guest {
namespace motionblur {
namespace {

typedef uint32_t U;
typedef int32_t I;
typedef std::array<float, 16> M4;

#define MB_FUNCS(X)                                                      \
    X(void, glActiveTexture, (U))                                        \
    X(void, glAttachShader, (U, U))                                      \
    X(void, glBindAttribLocation, (U, U, const char*))                   \
    X(void, glBindBuffer, (U, U))                                        \
    X(void, glBindFramebuffer, (U, U))                                   \
    X(void, glBindTexture, (U, U))                                       \
    X(void, glBlendEquation, (U))                                        \
    X(void, glBlendEquationSeparate, (U, U))                             \
    X(void, glFinish, ())                                                \
    X(void, glBlendFuncSeparate, (U, U, U, U))                           \
    X(U, glCheckFramebufferStatus, (U))                                  \
    X(void, glFramebufferTexture2D, (U, U, U, U, I))                     \
    X(void, glGenFramebuffers, (I, U*))                                  \
    X(void, glGetFramebufferAttachmentParameteriv, (U, U, U, I*))        \
    X(void, glBufferData, (U, intptr_t, const void*, U))                 \
    X(void, glColorMask, (uint8_t, uint8_t, uint8_t, uint8_t))           \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDepthMask, (uint8_t))                                      \
    X(void, glDisable, (U))                                              \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glEnable, (U))                                               \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glGenTextures, (I, U*))                                      \
    X(void, glGetIntegerv, (U, I*))                                      \
    X(void, glGetProgramInfoLog, (U, I, I*, char*))                      \
    X(void, glGetProgramiv, (U, U, I*))                                  \
    X(void, glGetShaderInfoLog, (U, I, I*, char*))                       \
    X(void, glGetShaderiv, (U, U, I*))                                   \
    X(I, glGetUniformLocation, (U, const char*))                         \
    X(void, glLinkProgram, (U))                                          \
    X(void, glShaderSource, (U, I, const char* const*, const I*))        \
    X(void, glTexImage2D, (U, I, I, I, I, I, U, U, const void*))         \
    X(void, glTexParameteri, (U, U, I))                                  \
    X(void, glUniform1i, (I, I))                                         \
    X(void, glUniform4fv, (I, I, const float*))                          \
    X(void, glUniformMatrix4fv, (I, I, uint8_t, const float*))           \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))

struct Gl {
#define DECL(ret, name, args) ret(MB_CALL* name) args = nullptr;
    MB_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false, g_failed = false;

// dmr_BufferFlip of the scene draws (clip = (pos * M) * flip)
std::map<U, I> g_flip_loc;
U g_cur_prog = 0;
float g_flip[4] = {1, 1, 1, 1};

// previous frame's camera, the blur strength (eased towards the speed's target)
float g_prev_cam[3] = {};
bool g_have_prev = false;
std::chrono::steady_clock::time_point g_prev_t;
float g_strength = 0;
float g_speed = 0;  // forward camera speed, smoothed

// sharp centre: |x - 0.5| * 2 below this (NDC |x|) is never blurred; the passes draw only the strips outside it
constexpr float kSharp = 0.35f;  // radial now (elliptical distance from the focus, 1 = the side edges)
// camera speed (units/s) where the blur starts and where it is full
constexpr float kSpeedLo = 8.0f, kSpeedHi = 35.0f;  // racing: ~20-57 u/s (device log); was 12 / 50

U g_prog = 0, g_comp = 0, g_vao = 0, g_vbo = 0, g_half_tex = 0, g_half_fb = 0, g_half_tex2 = 0, g_half_fb2 = 0;
I g_half_w = 0, g_half_h = 0;

bool inverse(const M4& m, M4& out) {
    double a[4][8];
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 8; ++j) a[i][j] = j < 4 ? m[i * 4 + j] : (j - 4 == i ? 1.0 : 0.0);
    for (int c = 0; c < 4; ++c) {
        int p = c;
        for (int r = c + 1; r < 4; ++r)
            if (std::fabs(a[r][c]) > std::fabs(a[p][c])) p = r;
        if (std::fabs(a[p][c]) < 1e-12) return false;
        if (p != c)
            for (int j = 0; j < 8; ++j) std::swap(a[p][j], a[c][j]);
        double d = a[c][c];
        for (int j = 0; j < 8; ++j) a[c][j] /= d;
        for (int r = 0; r < 4; ++r)
            if (r != c) {
                double f = a[r][c];
                for (int j = 0; j < 8; ++j) a[r][j] -= f * a[c][j];
            }
    }
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 4; ++j) out[i * 4 + j] = (float)a[i][j + 4];
    return true;
}

const char* kVs = R"(
attribute vec2 a_pos;
varying vec2 v_uv;
void main() { v_uv = a_pos * 0.5 + 0.5; gl_Position = vec4(a_pos, 0.0, 1.0); }
)";
// Peripheral speed blur at quarter resolution, side strips only, reading the game's scene colour texture directly: each pixel is
// streaked along the line from the screen's focus point (centre) through it, longer towards the left and right edges;
// the centre band stays sharp. Output: blurred colour, alpha = how much of it to blend over the scene.
const char* kFs = R"(
precision highp float;
#define MAX_BLEND 0.65
uniform sampler2D u_scene;
uniform vec4 u_par;    // strength 0..1 (from the camera's speed), streak length (uv, at the edges), pass (0 = from the
                       // scene, 1 = soften the first pass), aspect (w / h)
uniform vec4 u_shape;  // sharp radius, full-blur radius (1 = the screen's edge), focus x, focus y (uv)
varying vec2 v_uv;
// "Milky" speed blur (owner, 2026-10-25: the radial streaks looked like stretched textures and washed the statues
// out): pass 0 averages 12 taps spread outward from the focus AND a little sideways (a soft cone, not a line);
// pass 1 is a small round blur of that result (no streak structure left). Blended over the scene at most
// MAX_BLEND, so the scene's own colour and detail always show through. Karts / characters (scene alpha < 0.01)
// are never smeared and never smear.
void main() {
    vec2 d = v_uv - u_shape.zw;
    float e = length(vec2(d.x, d.y / max(u_par.w, 0.1) * 1.2)) * 2.0;  // ~1 at the left/right edges
    float m = smoothstep(u_shape.x, u_shape.y, e) * u_par.x;
    vec4 c0 = texture2D(u_scene, v_uv);
    if (m < 0.01 || c0.a < 0.01) { gl_FragColor = vec4(0.0); return; }
    float j = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);
    vec3 sum = vec3(0.0);
    float wsum = 0.0;
    if (u_par.z < 0.5) {
        vec2 v = d * (u_par.y * 2.0 * m);           // outward
        vec2 side = vec2(-v.y, v.x) * 0.35;          // sideways spread: a cone
        for (int i = 0; i < 12; i++) {
            float t = (float(i) + j) / 12.0;
            float o = fract(float(i) * 0.618034 + j) - 0.5;
            vec4 s = texture2D(u_scene, v_uv - v * t + side * o * t);
            float w = s.a < 0.01 ? 0.0 : (1.0 - 0.6 * t);
            sum += s.rgb * w;
            wsum += w;
        }
    } else {
        vec2 r = vec2(1.0 / 256.0, u_par.w / 256.0) * (1.0 + 3.0 * m);  // small round blur, wider at the edges
        for (int i = 0; i < 8; i++) {
            float a = (float(i) + j) * 0.7853982;
            vec4 s = texture2D(u_scene, v_uv + vec2(cos(a), sin(a)) * r * (0.5 + 0.5 * fract(float(i) * 0.618 + j)));
            float w = s.a < 0.01 ? 0.0 : 1.0;
            sum += s.rgb * w;
            wsum += w;
        }
        sum += c0.rgb * 2.0;
        wsum += 2.0;
    }
    if (wsum < 0.01) { gl_FragColor = vec4(0.0); return; }
    gl_FragColor = vec4(sum / wsum, u_par.z < 0.5 ? m : c0.a * MAX_BLEND);
}
)";
const char* kFsComp = R"(
precision mediump float;
uniform sampler2D u_blur;
varying vec2 v_uv;
void main() { gl_FragColor = texture2D(u_blur, v_uv); }
)";

U compile(U type, const char* src) {
    U s = gl.glCreateShader(type);
    gl.glShaderSource(s, 1, &src, nullptr);
    gl.glCompileShader(s);
    I ok = 0;
    gl.glGetShaderiv(s, 0x8B81, &ok);
    if (!ok) {
        char log[2048] = {0};
        gl.glGetShaderInfoLog(s, sizeof log, nullptr, log);
        host_log(std::string("[motionblur] shader failed to compile:\n") + log + "\n");
        return 0;
    }
    return s;
}

U link(const char* fs) {
    U v = compile(0x8B31, kVs), f = compile(0x8B30, fs);
    if (!v || !f) return 0;
    U p = gl.glCreateProgram();
    gl.glAttachShader(p, v);
    gl.glAttachShader(p, f);
    gl.glBindAttribLocation(p, 0, "a_pos");
    gl.glLinkProgram(p);
    I ok = 0;
    gl.glGetProgramiv(p, 0x8B82, &ok);
    if (!ok) {
        char log[2048] = {0};
        gl.glGetProgramInfoLog(p, sizeof log, nullptr, log);
        host_log(std::string("[motionblur] program failed to link:\n") + log + "\n");
        return 0;
    }
    return p;
}

bool create_resources() {
    g_prog = link(kFs);
    g_comp = link(kFsComp);
    if (!g_prog || !g_comp) return false;
    gl.glGenVertexArraysOES(1, &g_vao);
    gl.glGenBuffers(1, &g_vbo);
    gl.glBindBuffer(0x8892, g_vbo);
    // full screen (the blur is radial now; the shader leaves the region around the focus untouched)
    const float tri[12] = {-1, -1, 1, -1, 1, 1, -1, -1, 1, 1, -1, 1};
    gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
    gl.glGenTextures(1, &g_half_tex);
    gl.glGenFramebuffers(1, &g_half_fb);
    gl.glGenTextures(1, &g_half_tex2);
    gl.glGenFramebuffers(1, &g_half_fb2);
    return true;
}

struct Saved {
    I fb, prog, vao, abuf, active, tex[2], vp[4], cmask[4], blend, depth_test, depth_mask, cull, scissor, stencil;
    I src_rgb, dst_rgb, src_a, dst_a, eq_rgb, eq_a;
};
void save(Saved& s) {
    gl.glGetIntegerv(0x8CA6, &s.fb);
    gl.glGetIntegerv(0x8B8D, &s.prog);
    gl.glGetIntegerv(0x85B5, &s.vao);
    gl.glGetIntegerv(0x8894, &s.abuf);
    gl.glGetIntegerv(0x84E0, &s.active);
    for (int u = 0; u < 2; ++u) {
        gl.glActiveTexture(0x84C0 + u);
        gl.glGetIntegerv(0x8069, &s.tex[u]);
    }
    gl.glGetIntegerv(0x0BA2, s.vp);
    gl.glGetIntegerv(0x0C23, s.cmask);
    gl.glGetIntegerv(0x0BE2, &s.blend);
    gl.glGetIntegerv(0x0B71, &s.depth_test);
    gl.glGetIntegerv(0x0B72, &s.depth_mask);
    gl.glGetIntegerv(0x0B44, &s.cull);
    gl.glGetIntegerv(0x0C11, &s.scissor);
    gl.glGetIntegerv(0x0B90, &s.stencil);
    gl.glGetIntegerv(0x80C9, &s.src_rgb);
    gl.glGetIntegerv(0x80C8, &s.dst_rgb);
    gl.glGetIntegerv(0x80CB, &s.src_a);
    gl.glGetIntegerv(0x80CA, &s.dst_a);
    gl.glGetIntegerv(0x8009, &s.eq_rgb);
    gl.glGetIntegerv(0x883D, &s.eq_a);
}
void enable(U cap, I on) { on ? gl.glEnable(cap) : gl.glDisable(cap); }
void restore(const Saved& s) {
    for (int u = 0; u < 2; ++u) {
        gl.glActiveTexture(0x84C0 + u);
        gl.glBindTexture(0x0DE1, (U)s.tex[u]);
    }
    gl.glActiveTexture((U)s.active);
    gl.glBindVertexArrayOES((U)s.vao);
    gl.glBindBuffer(0x8892, (U)s.abuf);
    gl.glUseProgram((U)s.prog);
    gl.glBindFramebuffer(0x8D40, (U)s.fb);
    gl.glViewport(s.vp[0], s.vp[1], s.vp[2], s.vp[3]);
    gl.glColorMask((uint8_t)s.cmask[0], (uint8_t)s.cmask[1], (uint8_t)s.cmask[2], (uint8_t)s.cmask[3]);
    enable(0x0BE2, s.blend);
    enable(0x0B71, s.depth_test);
    gl.glDepthMask((uint8_t)s.depth_mask);
    enable(0x0B44, s.cull);
    enable(0x0C11, s.scissor);
    enable(0x0B90, s.stencil);
    gl.glBlendFuncSeparate((U)s.src_rgb, (U)s.dst_rgb, (U)s.src_a, (U)s.dst_a);
    gl.glBlendEquationSeparate((U)s.eq_rgb, (U)s.eq_a);
}

}  // namespace

void init(void* (*get_proc)(const char*)) {
    if (!get_proc || host_config().motion_blur <= 0) return;
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(MB_CALL*) args>(get_proc(#name));             \
    if (!gl.name) all = false;
    MB_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
    host_log(g_ok ? "[motionblur] on\n" : "[motionblur] unavailable: missing GL entry points\n");
}

void program_linked(U prog) {
    if (!g_ok) return;
    g_flip_loc[prog] = gl.glGetUniformLocation(prog, "dmr_BufferFlip");
}
void use_program(U prog) { g_cur_prog = prog; }
void uniform4fv(I loc, I count, const float* v) {
    if (!g_ok || loc < 0 || count < 1 || !v) return;
    auto it = g_flip_loc.find(g_cur_prog);
    if (it != g_flip_loc.end() && it->second == loc) std::memcpy(g_flip, v, 16);
}

void apply(U scene_fb, U depth_tex, I w, I h, const float* view_proj) {
    if (!g_ok || g_failed || !view_proj || !depth_tex || w <= 0 || h <= 0) return;
    const HostConfig& cfg = host_config();
    M4 vp, inv_vp;
    std::memcpy(vp.data(), view_proj, 64);
    if (!inverse(vp, inv_vp)) return;
    // camera position: the near-plane centre, through the inverse (same as gl_shadows.cpp)
    float n[4];
    for (int i = 0; i < 4; ++i) n[i] = -inv_vp[i * 4 + 2] + inv_vp[i * 4 + 3];  // inv_vp * (0, 0, -1, 1)
    float cam[3] = {n[0] / n[3], n[1] / n[3], n[2] / n[3]};
    const auto now = std::chrono::steady_clock::now();
    float dist = 0, fwd_dist = 0, dt = std::chrono::duration<float>(now - g_prev_t).count();
    // (the speed along the view only, forward only - owner, 2026-12-08: "When i reverse/come to a complete stop motion blur will
    // freak out/pulse", and the headlights trailed while reversing: the camera's whole movement counted - the chase camera swinging /
    // settling round a stopped or reversing kart read as speed, and the per-frame distance over a jittery dt pulsed at low speed)
    float f4[4];
    for (int i = 0; i < 4; ++i) f4[i] = inv_vp[i * 4 + 2] + inv_vp[i * 4 + 3];  // inv_vp * (0, 0, 1, 1): the far-plane centre
    float fw[3] = {f4[0] / f4[3] - cam[0], f4[1] / f4[3] - cam[1], f4[2] / f4[3] - cam[2]};
    const float fl = std::sqrt(fw[0] * fw[0] + fw[1] * fw[1] + fw[2] * fw[2]);
    if (g_have_prev) {
        float dx = cam[0] - g_prev_cam[0], dy = cam[1] - g_prev_cam[1], dz = cam[2] - g_prev_cam[2];
        dist = std::sqrt(dx * dx + dy * dy + dz * dz);
        if (fl > 1e-6f) fwd_dist = std::max(0.0f, (dx * fw[0] + dy * fw[1] + dz * fw[2]) / fl);
    }
    const bool cut = !g_have_prev || dist > 20.0f || dt <= 0 || dt > 0.25f;  // camera jump, first frame, a stall
    std::memcpy(g_prev_cam, cam, sizeof cam);
    g_prev_t = now;
    g_have_prev = true;
    if (cut) {
        g_strength = 0;
        g_speed = 0;
        return;
    }
    // speed (units/s) -> target strength; eased so boosts ramp in and out instead of popping
    g_speed += (fwd_dist / dt - g_speed) * std::min(1.0f, dt * 6.0f);
    const float speed = g_speed;
    float t = std::min(1.0f, std::max(0.0f, (speed - kSpeedLo) / (kSpeedHi - kSpeedLo)));
    t = t * t * (3.0f - 2.0f * t);
    g_strength += (t - g_strength) * std::min(1.0f, dt * 4.0f);
    static uint64_t speed_logs = 0;
    if (++speed_logs % 600 == 0) {  // calibration of kSpeedLo/Hi from device logs
        char b[96];
        std::snprintf(b, sizeof b, "[motionblur] camera %.1f u/s, strength %.2f\n", speed, g_strength);
        host_log(b);
    }
    if (g_strength < 0.02f) return;

    Saved s;
    save(s);
    // HostConfig::ssao_timing: GPU time of the two passes, one frame in 600 (glFinish around them: an upper bound)
    static uint64_t frames = 0;
    const bool timed = gl_gpu_timers() && ++frames % 600 == 150;
    std::chrono::steady_clock::time_point t0;
    if (timed) {
        gl.glFinish();
        t0 = std::chrono::steady_clock::now();
    }
    if (!g_prog && !create_resources()) {
        g_failed = true;
        restore(s);
        host_log("[motionblur] disabled: resource creation failed\n");
        return;
    }
    // the scene's colour texture (sampled directly: we render into our half-resolution target meanwhile)
    gl.glBindFramebuffer(0x8D40, scene_fb);
    I type = 0, scene_tex = 0;
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &scene_tex);
    if (type != 0x1702 || !scene_tex) {  // not a texture: nothing to sample
        restore(s);
        return;
    }
    const I hw = (w + 3) / 4, hh = (h + 3) / 4;  // quarter resolution: the streaks are soft anyway (phone heat)
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_half_tex);
    if (g_half_w != hw || g_half_h != hh) {
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);  // LINEAR: smooth upsampling in the composite
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, hw, hh, 0, 0x1908, 0x1401, nullptr);
        gl.glBindTexture(0x0DE1, g_half_tex2);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, hw, hh, 0, 0x1908, 0x1401, nullptr);
        gl.glBindFramebuffer(0x8D40, g_half_fb2);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_half_tex2, 0);
        bool ok2 = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        gl.glBindFramebuffer(0x8D40, g_half_fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_half_tex, 0);
        if (!ok2 || gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            g_failed = true;
            restore(s);
            host_log("[motionblur] disabled: half-resolution target incomplete\n");
            return;
        }
        g_half_w = hw, g_half_h = hh;
    }
    gl.glColorMask(1, 1, 1, 1);
    gl.glDisable(0x0BE2);
    gl.glDisable(0x0B71);
    gl.glDepthMask(0);
    gl.glDisable(0x0B44);
    gl.glDisable(0x0C11);
    gl.glDisable(0x0B90);
    gl.glBindVertexArrayOES(g_vao);
    gl.glEnableVertexAttribArray(0);
    gl.glBindBuffer(0x8892, g_vbo);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    // 1: blur from the scene into target 1 (quarter resolution); 2: refine it into target 2
    const bool high = cfg.motion_blur >= 2;
    const float aspect = (float)w / (float)(h > 0 ? h : 1);
    float par[4] = {g_strength, high ? 0.10f : 0.06f, 0.0f, aspect};
    // sharp inside 35% of the way to the edges, full blur at the edges; streaks point away from a focus a little
    // above centre (the road's vanishing point)
    const float shape[4] = {kSharp, 1.15f, 0.5f, 0.55f};  // full blur just past the edges: a gentler ramp
    gl.glUseProgram(g_prog);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog, "u_scene"), 0);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog, "u_shape"), 1, shape);
    gl.glActiveTexture(0x84C0);
    gl.glBindFramebuffer(0x8D40, g_half_fb);
    gl.glViewport(0, 0, hw, hh);
    gl.glBindTexture(0x0DE1, (U)scene_tex);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog, "u_par"), 1, par);
    gl.glDrawArrays(4, 0, 6);
    gl.glBindFramebuffer(0x8D40, g_half_fb2);
    gl.glBindTexture(0x0DE1, g_half_tex);
    par[2] = 1.0f;
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog, "u_par"), 1, par);
    gl.glDrawArrays(4, 0, 6);
    // 3: blend target 2 over the scene (alpha = blur amount; the scene's alpha is kept)
    gl.glBindFramebuffer(0x8D40, scene_fb);
    gl.glViewport(0, 0, w, h);
    gl.glUseProgram(g_comp);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_half_tex2);
    gl.glUniform1i(gl.glGetUniformLocation(g_comp, "u_blur"), 0);
    gl.glEnable(0x0BE2);
    gl.glBlendEquation(0x8006);
    gl.glBlendFuncSeparate(0x0302, 0x0303, 0, 1);  // SRC_ALPHA, ONE_MINUS_SRC_ALPHA; alpha: ZERO, ONE
    gl.glDrawArrays(4, 0, 6);
    if (timed) {
        gl.glFinish();
        char b[120];
        std::snprintf(b, sizeof b, "[motionblur] GPU: %.2f ms (%dx%d, blur at %dx%d)\n",
                      std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(), w, h, hw, hh);
        host_log(b);
    }
    restore(s);
    static bool logged = false;
    if (!logged) {
        logged = true;
        char b[160];
        std::snprintf(b, sizeof b, "[motionblur] first frame: %dx%d (blur at %dx%d), %s (radial, two passes, streak %.0f%% at the edges)\n",
                      w, h, hw, hh, high ? "high" : "low", par[1] * 100.0f);
        host_log(b);
    }
}

}  // namespace motionblur
}  // namespace guest
