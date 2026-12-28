// Host-side bloom (see gl_bloom.h).
#include "gl_bloom.h"
#include "gl_ssao.h"

#include <cstdlib>
#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstring>
#include <mutex>
#include <vector>
#include <cstdio>
#include <string>

#include "host_config.h"
#include "imports_internal.h"
#include "gl_bridge.h"

#if defined(_WIN32) && !defined(_WIN64)
#define BL_CALL __stdcall
#else
#define BL_CALL
#endif

namespace guest { bool gl_st_track(); bool gl_ra_track(); }
namespace guest {
namespace bloom {
namespace {

typedef uint32_t U;
typedef int32_t I;

#define BL_FUNCS(X)                                                      \
    X(void, glActiveTexture, (U))                                        \
    X(void, glAttachShader, (U, U))                                      \
    X(void, glBindAttribLocation, (U, U, const char*))                   \
    X(void, glBindBuffer, (U, U))                                        \
    X(void, glBindFramebuffer, (U, U))                                   \
    X(void, glBindTexture, (U, U))                                       \
    X(void, glBlendEquationSeparate, (U, U))                             \
    X(void, glBlendFuncSeparate, (U, U, U, U))                           \
    X(void, glBufferData, (U, intptr_t, const void*, U))                 \
    X(U, glCheckFramebufferStatus, (U))                                  \
    X(void, glStencilFunc, (U, I, U))                                    \
    X(void, glUniform1fv, (I, I, const float*))                          \
    X(void, glStencilOp, (U, U, U))                                      \
    X(void, glStencilMask, (U))                                          \
    X(void, glClear, (U))                                                \
    X(void, glClearColor, (float, float, float, float))                  \
    X(void, glColorMask, (uint8_t, uint8_t, uint8_t, uint8_t))           \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDepthMask, (uint8_t))                                      \
    X(void, glDisable, (U))                                              \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glEnable, (U))                                               \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glFinish, ())                                                \
    X(void, glFramebufferTexture2D, (U, U, U, U, I))                     \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glGenFramebuffers, (I, U*))                                  \
    X(void, glGenTextures, (I, U*))                                      \
    X(void, glGetFramebufferAttachmentParameteriv, (U, U, U, I*))        \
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
    X(void, glUniform2fv, (I, I, const float*))                          \
    X(void, glUniform4fv, (I, I, const float*))                          \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glReadPixels, (I, I, I, I, U, U, void*))                     \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))

struct Gl {
#define DECL(ret, name, args) ret(BL_CALL* name) args = nullptr;
    BL_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false, g_failed = false;

U g_bright_pc = 0;
U g_exp_tex = 0;  // the live exposure for the bright pass (set_exposure); 0 = the fixed bias alone
// the scene copy for refracting glass (grab; gles_host glass_draw): its own full-size texture
const char* kFsCopy = R"(
precision highp float;
uniform sampler2D u_tex;
varying vec2 v_uv;
void main() { gl_FragColor = texture2D(u_tex, v_uv); }
)";
U g_copy = 0, g_grab_tex = 0, g_grab_fb = 0;
// the PC bloom smoothed over frames (owner, 2026-12-04: "bloom shimmers" after the lower bright-pass threshold let small sharp
// highlights in): the finished bloom blended into a history at kBloomShare a frame (kFsBloomIn: source-alpha blend), the history returned
U g_bhist_texs[2] = {0, 0}, g_bhist_fbs[2] = {0, 0};
int g_bhist_cur = 0;
I g_bhist_w = 0, g_bhist_h = 0;
bool g_bhist_valid = false;
constexpr float kBloomShare = 1.0f;  // (0.4 reprojected for builds 180128-182609 - owner, 2026-12-04: "bloom looks unstable / not clean. We
                                     // had it perfect at one point": no history again, the clean pipeline of 151920)  // (0.5 for build 163723 - owner: "lots of artifacting and trailing from lights": the history is not
                                     // moved with the view; 1 = no history - the shimmer handled in the bright pass, Karis-weighted)
// (reprojected - the history read where this point was last frame, as gl_fsr's TAAU: owner, 2026-12-04, after the plain history of
// 163723 "trailing from lights" and the Karis pass of 173527 "a steady flicker")
const char* kFsBloomIn = R"(
precision highp float;
uniform sampler2D u_tex;   // this frame's bloom
uniform sampler2D u_hist;  // the history, last frame
uniform vec2 u_k;          // x: this frame's share
uniform vec2 u_px;         // 1 / bloom size
varying vec2 v_uv;
)" R"(uniform sampler2D u_depth;  // the scene's depth (scene orientation)
uniform vec4 u_ivp[4];      // clip -> world this frame (rows as the TAA's mat4: v * m)
uniform vec4 u_pvp[4];      // world -> clip, last frame
uniform vec4 u_flip;        // dmr_BufferFlip
uniform vec2 u_rp;          // x 1: reproject (else no history)
vec4 rp_mul(vec4 v, vec4 m[4]) { return vec4(dot(v, m[0]), dot(v, m[1]), dot(v, m[2]), dot(v, m[3])); }
// this texel's point last frame (scene uv), or -1 off screen / no history - as gl_fsr's TAAU: depth -> world -> last view-projection
vec2 rp_prev(vec2 uv) {
    if (u_rp.x < 0.5) return vec2(-1.0);
    float dp = texture2D(u_depth, uv).r;
    if (!(dp < 0.99999)) return vec2(-1.0);
    vec4 w = rp_mul(vec4(uv * 2.0 - 1.0, dp * 2.0 - 1.0, 1.0) * u_flip, u_ivp);
    if (!(abs(w.w) > 1e-6)) return vec2(-1.0);
    vec4 p = rp_mul(vec4(w.xyz / w.w, 1.0), u_pvp);
    if (!(p.w > 1e-6)) return vec2(-1.0);
    vec2 q = (p.xy * u_flip.xy / p.w) * 0.5 + 0.5;
    return (q.x >= 0.0 && q.y >= 0.0 && q.x <= 1.0 && q.y <= 1.0) ? q : vec2(-1.0);
}
void main() {
    vec3 c = texture2D(u_tex, v_uv).rgb;
    vec2 q = rp_prev(v_uv);
    if (q.x < 0.0) { gl_FragColor = vec4(c, 1.0); return; }
    // (the history clamped to this frame's 3 x 3 neighbourhood, as the TAA - owner, 2026-12-04: "boosts leaving heavy light trails":
    // the boost flames write no depth, so their glow reprojected onto the background behind and stayed there)
    vec3 lo = c, hi = c;
    for (int y = -1; y <= 1; y++)
        for (int x = -1; x <= 1; x++) {
            vec3 n = texture2D(u_tex, v_uv + vec2(float(x), float(y)) * u_px).rgb;
            lo = min(lo, n); hi = max(hi, n);
        }
    gl_FragColor = vec4(mix(clamp(texture2D(u_hist, q).rgb, lo, hi), c, u_k.x), 1.0);
}
)";
U g_bloom_in = 0;
// the reprojection inputs of rp_prev (u_depth on unit `unit`, u_ivp / u_pvp, u_flip): false (u_rp 0) without the TAA's
bool rp_upload(U prog, int unit) {
    ssao::TaauIn ti;
    if (!ssao::taau_inputs(ti) || !ti.prev_ok || !ti.depth) return false;
    gl.glActiveTexture(0x84C0 + (U)unit);
    gl.glBindTexture(0x0DE1, ti.depth);
    gl.glActiveTexture(0x84C0);
    gl.glUniform1i(gl.glGetUniformLocation(prog, "u_depth"), unit);
    gl.glUniform4fv(gl.glGetUniformLocation(prog, "u_ivp"), 4, ti.inv_vp);
    gl.glUniform4fv(gl.glGetUniformLocation(prog, "u_pvp"), 4, ti.prev_vp);
    gl.glUniform4fv(gl.glGetUniformLocation(prog, "u_flip"), 1, ti.flip);
    return true;
}
// Two copies used in turn (owner, 2026-12-03: black boxes outside the tank, black glass, capsule bowls flickering black - build
// 184641's capture test: the glass draw right after a copy sometimes sampled the texture's previous contents (capture 1456:
// luminance 0.071 where the scene and the copy's readback were 0.185; the next glass draw read 0.185): each copy goes to the
// other texture, never the one the glass sampled last
U g_grab_texs[2] = {0, 0}, g_grab_fbs[2] = {0, 0};
int g_grab_i = 0;
// The emissive cores' glow added to the finished bloom with a small soften only, not through the wide blur (owner, 2026-12-03:
// "the bloom on leds is too big ... overall": the strips' halo had the whole bloom's reach)
const char* kFsEmAdd = R"(
precision highp float;
uniform sampler2D u_tex;
uniform vec2 u_px;  // 1 / quarter size
varying vec2 v_uv;
void main() {
    vec3 c = texture2D(u_tex, v_uv).rgb * 0.4 + (texture2D(u_tex, v_uv + vec2(u_px.x, 0.0)).rgb + texture2D(u_tex, v_uv - vec2(u_px.x, 0.0)).rgb
             + texture2D(u_tex, v_uv + vec2(0.0, u_px.y)).rgb + texture2D(u_tex, v_uv - vec2(0.0, u_px.y)).rgb) * 0.15;
    gl_FragColor = vec4(c, 1.0);
}
)";
U g_em_add = 0;
I g_grab_w = 0, g_grab_h = 0;
constexpr bool kCapMask = false;  // (the stencil mask: off 2026-12-09 - empty on ANGLE / Metal and the depth-stencil sharing broke the TAA; see gles_host kCapsuleStencil)
U g_cm_tex = 0, g_cm_fb = 0, g_cm_prog = 0;  // the capsules' stencil mask (capsule_mask)
int g_cm_w = 0, g_cm_h = 0;
float g_cm_share = 0.0f;  // the mask's share of the screen at the last check
const char* kFsCapCopy = R"(
precision mediump float;
uniform sampler2D u_scene;
varying vec2 v_uv;
void main() { gl_FragColor = texture2D(u_scene, v_uv); }
)";
float g_cap[24][4] = {};  // the drawn capsule pillars (set_capsules)
int g_cap_n = 0;
uint64_t g_cap_frames = 0;  // frames that drew pillars ([pillars] checker, gles_host)
U g_em_pc = 0, g_em_tex[2] = {0, 0}, g_em_fb[2] = {0, 0};  // (kFsEmPc and its two frames)
int g_em_cur = 0;
bool g_em_valid = false;
bool g_pillars = false;
U g_bright = 0, g_blur = 0, g_comp = 0, g_vao = 0, g_vbo = 0, g_tex[2] = {0, 0}, g_fb[2] = {0, 0};
I g_qw = 0, g_qh = 0;

const char* kVs = R"(
attribute vec2 a_pos;
varying vec2 v_uv;
void main() { v_uv = a_pos * 0.5 + 0.5; gl_Position = vec4(a_pos, 0.0, 1.0); }
)";
// quarter resolution: 4 bilinear taps cover the 4x4 scene pixels of this texel
const char* kFsBright = R"(
precision mediump float;
uniform sampler2D u_scene;
uniform vec4 u_par;   // emissive weight, highlight threshold, highlight weight, -
uniform vec2 u_full;  // 1 / scene size
varying vec2 v_uv;
vec3 glow(vec2 uv) {
    vec4 c = texture2D(u_scene, uv);
    float em = (c.a > 0.008 && c.a < 0.016) ? u_par.x : 0.0;          // emissive tag 3/255
    float hl = smoothstep(u_par.y, 1.0, max(c.r, max(c.g, c.b))) * u_par.z;  // the brightest highlights
    return c.rgb * (em + hl);
}
void main() {
    vec2 o = u_full;
    vec3 s = glow(v_uv + vec2(-o.x, -o.y)) + glow(v_uv + vec2(o.x, -o.y)) + glow(v_uv + vec2(-o.x, o.y)) + glow(v_uv + vec2(o.x, o.y));
    gl_FragColor = vec4(s * 0.25, 1.0);
}
)";
// separable Gaussian, 9 taps over +-6 texels (linear-filtered pairs)
const char* kFsBlur = R"(
precision mediump float;
uniform sampler2D u_tex;
uniform vec2 u_step;
varying vec2 v_uv;
void main() {
    vec3 s = texture2D(u_tex, v_uv).rgb * 0.2270;
    s += (texture2D(u_tex, v_uv + u_step * 1.3846).rgb + texture2D(u_tex, v_uv - u_step * 1.3846).rgb) * 0.3162;
    s += (texture2D(u_tex, v_uv + u_step * 3.2308).rgb + texture2D(u_tex, v_uv - u_step * 3.2308).rgb) * 0.0703;
    gl_FragColor = vec4(s, 1.0);
}
)";
// The PC build's bright pass (analysis/pc_postprocess.md, 2026-10-31): the frame exactly as the final pass's curve takes
// it (scene x g_fBloomPassThresholdOffset.z, our gamma and exposure: u_a), then per channel max(x - threshold, 0) /
// (that + offset) - a soft knee with the track ToneMapper's Bloom_Threshold / Bloom_Offset (u_b): only strong HDR light
// (lamps, emissive signs, glare, boost glows) blooms. Quarter resolution, 4 bilinear taps.
const char* kFsBrightPc = R"(
precision highp float;
uniform sampler2D u_scene;
uniform vec4 u_a;     // scene scale, gamma, exposure, 1 = linear above white
uniform vec4 u_b;     // threshold, offset, emissive core glow, 1 = threshold after the block's mean (gles_host: Burning Rangers)
uniform vec2 u_jit;   // the TAA jitter (as kFsEmPc)
uniform vec2 u_full;  // 1 / scene size
uniform sampler2D u_exp;  // 1x1: r = the live auto exposure (set_exposure), used when u_exo.x is 1
uniform vec2 u_exo;
varying vec2 v_uv;
// (the start room's strips - the tag 3.6 / 255, gles_host kBrStripKey - bloom warm around their white core, as the PC's: owner,
// 2026-12-04, "leds stable but white")
// (u_b.w 1 (Burning Rangers): the karts' / characters' own pixels - the object tags 0-2 / 255, alpha below 0.008 - into the bloom at
// 0.35: owner, 2026-12-04, "in boat form the hull of my car gives off bloom. i think its from the chrome" (the BR reflection floor,
// kBrObjReflFloor); their lights carry the glow tags (2.8 / 3 / 255) and keep their bloom)
vec3 obj_damp(float a) { return (u_b.w > 0.5 && a < 0.008) ? vec3(0.35) : vec3(1.0); }
vec3 strip_tint(float a) { return (a > 0.0135 && a < 0.0150) ? vec3(1.5, 0.375, 0.225) : vec3(1.0); }  // (1 0.35 0.25 for 215224 - owner: "warmer starting leds")
vec3 curve(vec2 uv) {  // the scene as the final pass's curve takes it
    vec4 t = texture2D(u_scene, uv);
    float ex = u_exo.x > 0.5 ? texture2D(u_exp, vec2(0.5)).r : 1.0;
    vec3 e = max(t.rgb * u_a.x, vec3(0.0));
    // (u_a.w 1 (Burning Rangers): above white the light itself, not its 2.2 power: the lamps' and flames' multipliers are linear light in the
    // PC's scene, and raised they all reached the knee's end - owner, 2026-12-26: "bloom too opaque ... making the track look smeary",
    // capture 14666: halos over 7 % of the width, the PC's 0.6 % at the same gate (clip 7971 s))
    vec3 x = u_a.w > 0.5 ? pow(min(e, vec3(1.0)), vec3(u_a.y)) * max(e, vec3(1.0)) : pow(e, vec3(u_a.y));
    return x * u_a.z * ex * strip_tint(t.a) * obj_damp(t.a);
}
vec3 knee(vec3 x) {
    vec3 b = max(x - u_b.x, vec3(0.0));
    return b / (b + u_b.y);
}
vec3 bp(vec2 uv) {
    vec3 x = curve(uv);  // (strip_tint inside)
    vec3 b = max(x - u_b.x, vec3(0.0));
    // emissive cores (the scene's alpha tag 3/255, gl_shadows; scene luminance past 1): + u_b.z x a red-orange glow (gles_host
    // bloom_build: Burning Rangers' LED strips - owner, 2026-12-02; light breakdown set 1147: no glow 1-24 px from the strips,
    // the thin strips averaged away at this quarter size; PC 0:00: white cores, red glow 0.77 0.18 0.16)
    return b / (b + u_b.y);
}
uniform sampler2D u_em;  // the emissive cores' glow, smoothed over frames (kFsEmPc), added when u_b.z > 0
void main() {
    vec2 o = u_full;
    // (the Karis-weighted taps of 173527 - owner: "bloom now has a steady flicker" - back to the plain mean; the shimmer is taken by
    // the reprojected history, kFsBloomIn)
    vec2 c = v_uv + u_jit;
    // (u_b.w 1: the 4 x 4 pixels' mean first, then the threshold - owner, 2026-12-04: "is there no way to increase bloom across the board
    // in a clean way?": a 1-2 px highlight that sparkles frame to frame is diluted 16 x before the threshold, so only lit areas bloom and
    // the threshold can come down without the shimmer of builds 161129-163723)
    if (u_b.w > 1.5) {  // (2: the block-mean threshold; 1: only the object damping, obj_damp)
        vec3 m = curve(c + vec2(-o.x, -o.y)) + curve(c + vec2(o.x, -o.y)) + curve(c + vec2(-o.x, o.y)) + curve(c + vec2(o.x, o.y));
        gl_FragColor = vec4(knee(m * 0.25), 1.0);
        return;
    }
    vec3 s = bp(c + vec2(-o.x, -o.y)) + bp(c + vec2(o.x, -o.y)) + bp(c + vec2(-o.x, o.y)) + bp(c + vec2(o.x, o.y));
    gl_FragColor = vec4(s * 0.25, 1.0);  // (the emissive cores' glow: added after the blur, kFsEmAdd)
}
)";
// The emissive cores' glow (Burning Rangers' LED strips, gles_host kBrLedGlow): from all 16 full-size pixels this quarter-size
// texel covers, then blended with the last frame's (u_k of this frame) - owner, 2026-12-03, recording 20-51-41 frames 685-825:
// the glow beside a strip pulsed on a 2-3 frame beat (the jittered scene hit / missed the thin strip, and the glow pixels
// are not the strip's, so the TAA history's mark did not keep them)
const char* kFsEmPc = R"(
precision highp float;
uniform sampler2D u_scene;
uniform sampler2D u_prev;  // last frame's result
uniform vec2 u_full;       // 1 / scene size
uniform vec2 u_kg;         // this frame's share, glow gain
uniform vec2 u_el;         // the cores' luminance ramp (1 2; Shibuya 0.5 1.2 - its lights kept under 2 for their texture)
uniform vec2 u_jit;        // this frame's TAA jitter x 1 / scene size: the scene read unjittered (owner, 2026-12-04, recording
                           // 10-15-49 frames 141-175: the LED strip's glow flickered in quarter-size blocks with the jitter)
)" R"(uniform sampler2D u_depth;  // the scene's depth (scene orientation)
uniform vec4 u_ivp[4];      // clip -> world this frame (rows as the TAA's mat4: v * m)
uniform vec4 u_pvp[4];      // world -> clip, last frame
uniform vec4 u_flip;        // dmr_BufferFlip
uniform vec2 u_rp;          // x 1: reproject (else no history)
vec4 rp_mul(vec4 v, vec4 m[4]) { return vec4(dot(v, m[0]), dot(v, m[1]), dot(v, m[2]), dot(v, m[3])); }
// this texel's point last frame (scene uv), or -1 off screen / no history - as gl_fsr's TAAU: depth -> world -> last view-projection
vec2 rp_prev(vec2 uv) {
    if (u_rp.x < 0.5) return vec2(-1.0);
    float dp = texture2D(u_depth, uv).r;
    if (!(dp < 0.99999)) return vec2(-1.0);
    vec4 w = rp_mul(vec4(uv * 2.0 - 1.0, dp * 2.0 - 1.0, 1.0) * u_flip, u_ivp);
    if (!(abs(w.w) > 1e-6)) return vec2(-1.0);
    vec4 p = rp_mul(vec4(w.xyz / w.w, 1.0), u_pvp);
    if (!(p.w > 1e-6)) return vec2(-1.0);
    vec2 q = (p.xy * u_flip.xy / p.w) * 0.5 + 0.5;
    return (q.x >= 0.0 && q.y >= 0.0 && q.x <= 1.0 && q.y <= 1.0) ? q : vec2(-1.0);
}

)" R"(
varying vec2 v_uv;
// (the glow in the core's own hue - owner, 2026-12-04: Burning Rangers' blue floor LEDs "the amber light is covering each light":
// the fixed red-orange 1 0.3 0.2 of the start room's red strips went round every LED; red strips keep their red)
vec3 em(vec2 uv) {
    vec4 t = texture2D(u_scene, uv);
    float l = dot(t.rgb, vec3(0.2126, 0.7152, 0.0722));
    // (the item capsules' tag 4 / 255 - gles_host saart_capg: from a low brightness, their red body is far below the LEDs' 1-2)
    // (the capsules' low-threshold tag of 172916 removed - owner, recording 13-28-56: yellow streaks / a tint flooding the screen: blended
    // effects write a continuous alpha (16 x brightness) and their faint pixels fell in that band; the capsules now use the LED tag)
    // (not the tag 3.6 / 255 (0.0135-0.0150): the start room's strips, bloomed by the main bloom only - gles_host kBrStripKey)
    float k = step(0.008, t.a) * step(t.a, 0.016) * (1.0 - step(0.0135, t.a) * step(t.a, 0.0150)) * smoothstep(u_el.x, u_el.y, l);
    return k * t.rgb / max(max(t.r, max(t.g, t.b)), 0.001);
}
// The item capsules' light pillars (owner, 2026-12-07: "item capsule bloom, even on burning rangers, was a ball of bloom rather than a
// pillar of light" - PC Burning Rangers clip frame 581: each capsule a tall red column, about three times its height; no beam model or
// effect in the PC data, so drawn here): the capsule bodies' tag 4 / 255 (gles_host saart_capg 4, Afterburner), gathered along the
// screen's vertical with a tent falloff (u_rp.y 1). (Build 204500's, restored 2026-12-08 - the owner's pick; build 234138's hue-raised
// version brought vertical lines from the sky / sea pixels sharing that 8-bit tag, and 000105's per-capsule columns glowed white
// through objects)
// (u_rp.y 2: from the capsules' stencil mask, u_capmask - owner, 2026-12-09, "next do capsule bloom pillars" on Burning Rangers, where
// the 4 / 255 alpha band was shared by blended effects (build 165728's streaks); the mask holds only capsule pixels that passed the
// depth test - gles_host capsule_stencil_begin)
uniform sampler2D u_capmask;
// The drawn capsule pillars (owner, 2026-12-09: "go ahead" - Burning Rangers, where no colour / alpha / stencil mark works): each capsule
// (u_cap, world) projected with this frame's camera (u_cvp, the TAA's layout) - a soft column from its base to 12 units above, the
// capsule's own colour (the scene at its centre), hidden where the scene's depth is nearer than the capsule (u_cdepth)
uniform vec4 u_cap[24];
uniform float u_cn;
uniform vec4 u_cvp[4];
uniform vec4 u_cflip;
uniform sampler2D u_cdepth;
vec3 cap_pillars(vec2 uv) {
    vec3 acc = vec3(0.0);
    if (u_cn < 0.5) return acc;
    float sd = texture2D(u_cdepth, uv).r;
    for (int i = 0; i < 24; i++) {
        if (float(i) >= u_cn) break;
        // (5 units from just below the capsule, red - owner, 2026-12-09, build 221203: "giant and white/blue"; PC frame 581: a red column
        // about twice the capsule's height, the capsule's width)
        vec4 p0 = rp_mul(vec4(u_cap[i].xyz - vec3(0.0, 0.5, 0.0), 1.0), u_cvp);
        vec4 p1 = rp_mul(vec4(u_cap[i].xyz + vec3(0.0, 8.0, 0.0), 1.0), u_cvp);  // (5 for build 224402 - owner: "short, and stout")
        vec4 pw = rp_mul(vec4(u_cap[i].xyz + vec3(1.0, 0.0, 0.0), 1.0), u_cvp);
        if (p0.w < 0.1 || p1.w < 0.1) continue;
        vec3 n0 = p0.xyz / p0.w * u_cflip.xyz, n1 = p1.xyz / p1.w * u_cflip.xyz;
        vec2 a = n0.xy * 0.5 + 0.5, b = n1.xy * 0.5 + 0.5;
        float cd = n0.z * 0.5 + 0.5;
        if (sd < cd - 0.0004) continue;  // something nearer than the capsule here
        vec2 ab = b - a;
        float len = length(ab);
        if (len < 1e-4) continue;
        float t = dot(uv - a, ab) / (len * len);
        if (t < -0.08 || t > 1.0) continue;
        float d = length(uv - (a + ab * clamp(t, 0.0, 1.0)));
        float wdt = pw.w > 0.1 ? length(pw.xy / pw.w - p0.xy / p0.w) * 0.2 : len * 0.06;  // (~0.4 unit across; 1 for build 224402: "stout")
        float across = 1.0 - smoothstep(0.0, wdt, d);
        float along = t < 0.0 ? 1.0 + t / 0.08 : 1.0 - t;
        acc += vec3(1.0, 0.04, 0.04) * (across * along * along) * 0.6;  // (1 0.16 0.08 for build 224402: "orange" - owner: "capsule red")
    }
    return acc;
}
vec3 emc(vec2 uv) {
    if (u_rp.y > 1.5) return texture2D(u_capmask, uv).rgb;
    vec4 t = texture2D(u_scene, uv);
    return step(0.0150, t.a) * step(t.a, 0.0165) * t.rgb;
}
void main() {
    // (the brightest of the 16 for build 044626 - owner: "all bloom now has shimmer and the panels still flicker": back to the mean)
    // (tent-weighted over 6 x 6 full-size pixels, not the even 4 x 4 block - owner, 2026-12-04, recording 10-08-24: "led shimmer":
    // a 1-2 px strip sliding over a hard block edge jumped from one block to the next; under the tent it fades across)
    vec3 e = vec3(0.0);
    for (int j = 0; j < 6; j++)
        for (int i = 0; i < 6; i++) {
            float wx = 1.0 - abs(float(i) - 2.5) / 3.0, wy = 1.0 - abs(float(j) - 2.5) / 3.0;
            e += wx * wy * em(v_uv + u_jit + vec2(float(i) - 2.5, float(j) - 2.5) * u_full);
        }
    vec3 now = (e / 9.0) * u_kg.y;
    if (u_rp.y > 0.5) {
        vec3 pl = vec3(0.0);
        for (int j = -16; j <= 16; j++)
            pl += (1.0 - abs(float(j)) / 17.0) * emc(v_uv + u_jit + vec2(0.0, float(j) * 4.0) * u_full);
        now += pl * (0.02 * u_kg.y);
    }
    now += cap_pillars(v_uv) * u_kg.y;
    // (the last frame's glow read where this point was then - reprojected, rp_prev: the plain one trailed behind moving lights)
    // (reprojected with a depth check, as gl_fsr's TAAU - owner, 2026-12-04: "No Led glow made them stable but they lose the warm color":
    // the glow is the unstable part and needs a history over the thin strips; the screen-space one smeared world lights, the plain
    // reprojected one pinned the kart's own lights to the ground. Each history texel keeps its camera distance (alpha, enc) and is used
    // only where it matches the point's distance last frame - a light moving with the camera fails, a fixed strip passes)
    if (u_rp.x < 0.5) { gl_FragColor = vec4(now, 0.0); return; }
    // (a kart's own lights: this frame's glow alone, and marked (alpha 0: the distance check below fails) so the next frame does not take it
    // either - owner, 2026-12-25: "ryos screen leaves a ghosting trail as well as Ulala kart lighting": the history is reprojected as if the
    // light stood still in the world, so their glow stayed on the road behind them, detached. Mac bench, Ulala on Death Egg: the blue
    // patches gone without the history. The track's strips (tag 3) keep theirs)
    // (the tag read at the pixels' centres: between two pixels the filtered alpha mixes 2.8 with the body's 5 into the strips' 3)
    float own = 0.0;
    if (dot(now, vec3(1.0)) > 0.0005) {
        vec2 c0 = floor((v_uv + u_jit) / u_full) + 0.5;
        for (int j = 0; j < 8; j++)
            for (int i = 0; i < 8; i++) {
                float a = texture2D(u_scene, (c0 + vec2(float(i) - 4.0, float(j) - 4.0)) * u_full).a;
                own += step(0.0105, a) * step(a, 0.0114);
            }
    }
    if (own > 0.5) { gl_FragColor = vec4(dot(now, now) < 1e8 ? now : vec3(0.0), 0.0); return; }
    // (no light in this texel's footprint now: no history - owner, 2026-12-04, "lights still leaving ghosting": a passing light's halo
    // lies on the static background, which passed the depth check, so its old glow stayed where it had been)
    // (... fading fast, not cut: x 0.55 a frame - the cut of 222547 made the thin strips flicker again on missed frames, owner "now bloom
    // flickers"; a passed light's left glow is gone in ~4 frames)
    if (!(dot(now, now) < 1e8)) now = vec3(0.0);  // (a NaN scene texel kept out as well)
    bool nolight = dot(now, vec3(1.0)) < 0.01;
    // (every step guarded so no NaN / inf reaches the history - owner, 2026-12-04, build 223807: "black void fills the screen slowly":
    // the far plane (depth 1: w.w ~ 0) made inf / NaN here since 222744, and the blur spread the NaN texels frame by frame. A NaN fails
    // every comparison, so each test is written to fall to "no history")
    float dp = texture2D(u_depth, v_uv).r;
    if (!(dp < 0.99999)) { gl_FragColor = vec4(now, 0.0); return; }
    vec4 w = rp_mul(vec4(v_uv * 2.0 - 1.0, dp * 2.0 - 1.0, 1.0) * u_flip, u_ivp);
    if (!(abs(w.w) > 1e-6)) { gl_FragColor = vec4(now, 0.0); return; }
    float cw = 1.0 / abs(w.w);
    float ce = cw / (cw + 16.0);
    vec4 p = rp_mul(vec4(w.xyz / w.w, 1.0), u_pvp);
    if (!(p.w > 1e-6)) { gl_FragColor = vec4(now, ce); return; }
    vec2 q = (p.xy * u_flip.xy / p.w) * 0.5 + 0.5;
    if (!(q.x >= 0.0 && q.y >= 0.0 && q.x <= 1.0 && q.y <= 1.0)) { gl_FragColor = vec4(now, ce); return; }
    vec4 h = texture2D(u_prev, q);
    if (!(dot(h, h) < 1e8)) { gl_FragColor = vec4(now, ce); return; }
    float hw = 16.0 * h.a / max(1.0 - h.a, 1e-4);
    if (!(abs(hw - p.w) <= 0.12 * p.w)) { gl_FragColor = vec4(now, ce); return; }
    vec3 o = nolight ? h.rgb * 0.55 : mix(h.rgb, now, u_kg.x);
    gl_FragColor = vec4(dot(o, o) < 1e8 ? o : now, ce);
}
)";
const char* kFsComp = R"(
precision mediump float;
uniform sampler2D u_tex;
uniform vec4 u_par;  // strength
varying vec2 v_uv;
void main() { gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb * u_par.x, 0.0); }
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
        host_log(std::string("[bloom] shader failed to compile:\n") + log + "\n");
        return 0;
    }
    return s;
}
U link(const char* fs);
// ---- the lens flare (owner, 2026-12-08: "The lens flare is also missing", "look into lens flare"; the PC's LensFlare_<track>, see
// tools/saartplus_build.py flare_file). Each element a quad on the line from the light's screen point (axis -1) through the centre (0)
// and beyond, its size in half-heights of the screen, its atlas cell x colour x alpha, added to the HDR scene (x 0.5: dmr_LDRScale)
// x the light's visibility: the share of 5 x 5 depth taps around it that see the sky, faded off the screen's edge (kFsFlareVis, into a
// 1 x 1 texture the quads read)
const char* kVsFlare = R"(
attribute vec2 a_pos;
uniform vec4 u_rect;  // centre xy, half size xy (scene clip space)
uniform vec4 u_cell;  // atlas u, v, du, dv
varying vec2 v_uv;
void main() {
    v_uv = u_cell.xy + vec2(a_pos.x * 0.5 + 0.5, 0.5 - a_pos.y * 0.5) * u_cell.zw;
    gl_Position = vec4(u_rect.xy + a_pos * u_rect.zw, 0.0, 1.0);
}
)";
const char* kFsFlare = R"(
precision mediump float;
uniform sampler2D u_tex;
uniform sampler2D u_vis;
uniform vec4 u_col;
varying vec2 v_uv;
void main() {
    gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb * u_col.rgb * texture2D(u_vis, vec2(0.5)).r, 0.0);
}
)";
const char* kFsFlareVis = R"(
precision highp float;
uniform sampler2D u_depth;
uniform sampler2D u_scene;  // (the scene's colour: how bright the sun's pixels are - clouds, planes and haze in front dim the flare)
uniform vec4 u_sun;  // light uv, 1 / scene size
varying vec2 v_uv;
void main() {
    float n = 0.0;
    for (int j = -2; j <= 2; j++)
        for (int i = -2; i <= 2; i++) {
            vec2 q = u_sun.xy + vec2(float(i), float(j)) * 6.0 * u_sun.zw;
            float inside = step(0.0, q.x) * step(q.x, 1.0) * step(0.0, q.y) * step(q.y, 1.0);
            // (the sky; 0.99999 at first - owner, 2026-12-08: "didnt see lens flare") x how bright it is there (x 2: the scene holds colour
            // x 0.5) - owner, same day: "stable white circles rather than the 'pulsing' flare effect": the PC's flare brightens and dims as
            // clouds / the cargo plane cross the sun (clip 6650-6730)
            float l = dot(texture2D(u_scene, q).rgb, vec3(0.2126, 0.7152, 0.0722)) * 2.0;
            n += inside * step(0.9995, texture2D(u_depth, q).r) * smoothstep(0.6, 2.5, l);
        }
    gl_FragColor = vec4(n / 25.0, clamp((1.0 - texture2D(u_depth, u_sun.xy).r) * 200.0, 0.0, 1.0), 0.0, 1.0);  // (g: the checker's depth, (1 - d) x 200)
}
)";
std::mutex g_fl_mu;
std::vector<uint8_t> g_fl_px;
// the flare's tint (Skies of Arcadia, owner 2026-12-21: "the sun glow is white when it should be yellow/sunset", PC 160498: the PC's flare
// elements are near white (as Dragon Canyon's), its orange is the sun's colour 0.48 0.14 0.04 - here scaled to 1 at its strongest; 1 1 1 elsewhere)
float g_fl_tint[3] = {1.0f, 1.0f, 1.0f};
std::vector<std::array<float, 11>> g_fl_el;
float g_fl_light[3] = {0, 0, 0};
int g_fl_w = 0, g_fl_h = 0;
bool g_fl_new = false;
U g_fl_tex = 0, g_fl_prog = 0, g_fl_visprog = 0, g_fl_vistex = 0, g_fl_visfb = 0, g_fl_quad = 0;
bool inv4(const float m[16], float o[16]) {  // general 4 x 4 inverse (rows)
    float inv[16];
    inv[0] = m[5] * m[10] * m[15] - m[5] * m[11] * m[14] - m[9] * m[6] * m[15] + m[9] * m[7] * m[14] + m[13] * m[6] * m[11] - m[13] * m[7] * m[10];
    inv[4] = -m[4] * m[10] * m[15] + m[4] * m[11] * m[14] + m[8] * m[6] * m[15] - m[8] * m[7] * m[14] - m[12] * m[6] * m[11] + m[12] * m[7] * m[10];
    inv[8] = m[4] * m[9] * m[15] - m[4] * m[11] * m[13] - m[8] * m[5] * m[15] + m[8] * m[7] * m[13] + m[12] * m[5] * m[11] - m[12] * m[7] * m[9];
    inv[12] = -m[4] * m[9] * m[14] + m[4] * m[10] * m[13] + m[8] * m[5] * m[14] - m[8] * m[6] * m[13] - m[12] * m[5] * m[10] + m[12] * m[6] * m[9];
    inv[1] = -m[1] * m[10] * m[15] + m[1] * m[11] * m[14] + m[9] * m[2] * m[15] - m[9] * m[3] * m[14] - m[13] * m[2] * m[11] + m[13] * m[3] * m[10];
    inv[5] = m[0] * m[10] * m[15] - m[0] * m[11] * m[14] - m[8] * m[2] * m[15] + m[8] * m[3] * m[14] + m[12] * m[2] * m[11] - m[12] * m[3] * m[10];
    inv[9] = -m[0] * m[9] * m[15] + m[0] * m[11] * m[13] + m[8] * m[1] * m[15] - m[8] * m[3] * m[13] - m[12] * m[1] * m[11] + m[12] * m[3] * m[9];
    inv[13] = m[0] * m[9] * m[14] - m[0] * m[10] * m[13] - m[8] * m[1] * m[14] + m[8] * m[2] * m[13] + m[12] * m[1] * m[10] - m[12] * m[2] * m[9];
    inv[2] = m[1] * m[6] * m[15] - m[1] * m[7] * m[14] - m[5] * m[2] * m[15] + m[5] * m[3] * m[14] + m[13] * m[2] * m[7] - m[13] * m[3] * m[6];
    inv[6] = -m[0] * m[6] * m[15] + m[0] * m[7] * m[14] + m[4] * m[2] * m[15] - m[4] * m[3] * m[14] - m[12] * m[2] * m[7] + m[12] * m[3] * m[6];
    inv[10] = m[0] * m[5] * m[15] - m[0] * m[7] * m[13] - m[4] * m[1] * m[15] + m[4] * m[3] * m[13] + m[12] * m[1] * m[7] - m[12] * m[3] * m[5];
    inv[14] = -m[0] * m[5] * m[14] + m[0] * m[6] * m[13] + m[4] * m[1] * m[14] - m[4] * m[2] * m[13] - m[12] * m[1] * m[6] + m[12] * m[2] * m[5];
    inv[3] = -m[1] * m[6] * m[11] + m[1] * m[7] * m[10] + m[5] * m[2] * m[11] - m[5] * m[3] * m[10] - m[9] * m[2] * m[7] + m[9] * m[3] * m[6];
    inv[7] = m[0] * m[6] * m[11] - m[0] * m[7] * m[10] - m[4] * m[2] * m[11] + m[4] * m[3] * m[10] + m[8] * m[2] * m[7] - m[8] * m[3] * m[6];
    inv[11] = -m[0] * m[5] * m[11] + m[0] * m[7] * m[9] + m[4] * m[1] * m[11] - m[4] * m[3] * m[9] - m[8] * m[1] * m[7] + m[8] * m[3] * m[5];
    inv[15] = m[0] * m[5] * m[10] - m[0] * m[6] * m[9] - m[4] * m[1] * m[10] + m[4] * m[2] * m[9] + m[8] * m[1] * m[6] - m[8] * m[2] * m[5];
    float det = m[0] * inv[0] + m[1] * inv[4] + m[2] * inv[8] + m[3] * inv[12];
    if (!(std::fabs(det) > 1e-20f)) return false;
    for (int i = 0; i < 16; ++i) o[i] = inv[i] / det;
    return true;
}
U compile(U type, const char* src);
U link_vs(const char* vs, const char* fs) {
    U v = compile(0x8B31, vs), f = compile(0x8B30, fs);
    if (!v || !f) return 0;
    U p = gl.glCreateProgram();
    gl.glAttachShader(p, v);
    gl.glAttachShader(p, f);
    gl.glBindAttribLocation(p, 0, "a_pos");
    gl.glLinkProgram(p);
    I ok = 0;
    gl.glGetProgramiv(p, 0x8B82, &ok);
    return ok ? p : 0;
}
// into the scene framebuffer (bound), w x h; GL state is the caller's (make saves / restores it)
void flare_draw(I w, I h, U scene_tex) {
    std::lock_guard<std::mutex> lk(g_fl_mu);
    if (g_fl_el.empty() && !g_fl_new) return;
    if (g_fl_new) {
        g_fl_new = false;
        if (!g_fl_tex) gl.glGenTextures(1, &g_fl_tex);
        gl.glActiveTexture(0x84C0);
        gl.glBindTexture(0x0DE1, g_fl_tex);
        if (!g_fl_px.empty()) gl.glTexImage2D(0x0DE1, 0, 0x1908, g_fl_w, g_fl_h, 0, 0x1908, 0x1401, g_fl_px.data());
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        std::vector<uint8_t>().swap(g_fl_px);
        if (!g_fl_prog) g_fl_prog = link_vs(kVsFlare, kFsFlare);
        if (!g_fl_visprog) g_fl_visprog = link(kFsFlareVis);
        if (!g_fl_vistex) {
            gl.glGenTextures(1, &g_fl_vistex);
            gl.glBindTexture(0x0DE1, g_fl_vistex);
            const uint8_t z[4] = {0, 0, 0, 0};
            gl.glTexImage2D(0x0DE1, 0, 0x1908, 1, 1, 0, 0x1908, 0x1401, z);
            gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
            gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
            gl.glGenFramebuffers(1, &g_fl_visfb);
            gl.glBindFramebuffer(0x8D40, g_fl_visfb);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_fl_vistex, 0);
        }
        if (!g_fl_quad) {
            const float q[12] = {-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1};
            gl.glGenBuffers(1, &g_fl_quad);
            gl.glBindBuffer(0x8892, g_fl_quad);
            gl.glBufferData(0x8892, sizeof q, q, 0x88E4);
        }
        host_log("[flare] " + std::to_string(g_fl_el.size()) + " elements, atlas " + std::to_string(g_fl_w) + " x " + std::to_string(g_fl_h) +
                 (g_fl_prog && g_fl_visprog ? "" : " - shaders failed") + "\n");
    }
    if (g_fl_el.empty() || !g_fl_prog || !g_fl_visprog || !g_fl_tex) return;
    ssao::TaauIn ti;
    float vp[16];
    if (!ssao::taau_inputs(ti) || !ti.depth || !inv4(ti.inv_vp, vp)) return;
    const float* L = g_fl_light;
    float c[4];
    for (int i = 0; i < 4; ++i) c[i] = vp[4 * i] * L[0] + vp[4 * i + 1] * L[1] + vp[4 * i + 2] * L[2] + vp[4 * i + 3];
    if (!(c[3] > 1e-4f)) return;
    const float sx = c[0] / c[3] * ti.flip[0], sy = c[1] / c[3] * ti.flip[1];  // (scene clip space)
    const float edge = std::max(std::fabs(sx), std::fabs(sy));
    if (edge > 1.4f) return;
    I fb = 0;
    gl.glGetIntegerv(0x8CA6, &fb);
    // the light's visibility -> 1 x 1
    gl.glBindFramebuffer(0x8D40, g_fl_visfb);
    gl.glViewport(0, 0, 1, 1);
    gl.glDisable(0x0BE2);
    gl.glUseProgram(g_fl_visprog);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, ti.depth);
    gl.glUniform1i(gl.glGetUniformLocation(g_fl_visprog, "u_depth"), 0);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, scene_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_fl_visprog, "u_scene"), 1);
    gl.glActiveTexture(0x84C0);
    const float sun[4] = {sx * 0.5f + 0.5f, sy * 0.5f + 0.5f, 1.0f / (float)w, 1.0f / (float)h};
    gl.glUniform4fv(gl.glGetUniformLocation(g_fl_visprog, "u_sun"), 1, sun);
    gl.glBindBuffer(0x8892, g_vbo);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    gl.glDrawArrays(4, 0, 3);
    {   // checker ('[flare]', in a capture only since 2026-12-26: every 2 s the read made the CPU wait ~10 ms for the GPU, a 25 - 31 ms frame): the light's
        // screen point, its depth there and the visibility
        if (gl_frame_count() + 1 == host_config().gl_trace_frame) {
            uint8_t px[4] = {0, 0, 0, 0};
            gl.glReadPixels(0, 0, 1, 1, 0x1908, 0x1401, px);
            char b[200];
            std::snprintf(b, sizeof b, "[flare] light at %.2f %.2f (w %.0f), visible %.2f, depth there 1 - %.5f\n", sx, sy, c[3], px[0] / 255.0f, px[1] / 255.0f / 200.0f);
            host_log(b);
        }
    }
    // the elements, added
    gl.glBindFramebuffer(0x8D40, (U)fb);
    gl.glViewport(0, 0, w, h);
    gl.glEnable(0x0BE2);
    gl.glBlendEquationSeparate(0x8006, 0x8006);
    gl.glBlendFuncSeparate(1, 1, 0, 1);  // (rgb added, the scene's alpha tags kept)
    gl.glUseProgram(g_fl_prog);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, g_fl_vistex);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_fl_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_fl_prog, "u_tex"), 0);
    gl.glUniform1i(gl.glGetUniformLocation(g_fl_prog, "u_vis"), 1);
    gl.glBindBuffer(0x8892, g_fl_quad);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    const I lr = gl.glGetUniformLocation(g_fl_prog, "u_rect"), lc = gl.glGetUniformLocation(g_fl_prog, "u_cell"), lk2 = gl.glGetUniformLocation(g_fl_prog, "u_col");
    const float fade = std::min(1.0f, std::max(0.0f, (1.4f - edge) / 0.4f));
    const float aspect = (float)h / (float)w;
    for (const auto& e : g_fl_el) {
        const float rect[4] = {sx * -e[8], sy * -e[8], e[9] * 0.5f * aspect, e[10] * 0.5f};
        // (the ghosts - all but the elements at the light, axis -0.9 and below - x 0.4: our auto exposure (up to x 4) showed them as solid
        // white discs where the PC's are faint)
        const float k = 0.5f * fade * (e[8] > -0.9f ? 0.4f : 1.0f);
        const float col[4] = {e[4] * e[7] * k * g_fl_tint[0], e[5] * e[7] * k * g_fl_tint[1], e[6] * e[7] * k * g_fl_tint[2], 0.0f};
        gl.glUniform4fv(lr, 1, rect);
        gl.glUniform4fv(lc, 1, e.data());
        gl.glUniform4fv(lk2, 1, col);
        gl.glDrawArrays(4, 0, 6);
    }
    gl.glDisable(0x0BE2);
}
void flare_set_impl(const std::vector<uint8_t>& d) {
    std::lock_guard<std::mutex> lk(g_fl_mu);
    g_fl_el.clear();
    g_fl_px.clear();
    if (d.size() >= 28 && std::memcmp(d.data(), "FLR1", 4) == 0) {
        uint32_t w, h;
        std::memcpy(g_fl_light, d.data() + 4, 12);
        std::memcpy(&w, d.data() + 16, 4), std::memcpy(&h, d.data() + 20, 4);
        const size_t px = (size_t)w * h * 4, o = 24 + px;
        if (w && h && w <= 4096 && h <= 4096 && o + 4 <= d.size()) {
            uint32_t n;
            std::memcpy(&n, d.data() + o, 4);
            if (o + 4 + (size_t)n * 44 <= d.size()) {
                g_fl_px.assign(d.begin() + 24, d.begin() + (long)o);
                g_fl_w = (int)w, g_fl_h = (int)h;
                for (uint32_t i = 0; i < n; ++i) {
                    std::array<float, 11> e;
                    std::memcpy(e.data(), d.data() + o + 4 + 44 * i, 44);
                    g_fl_el.push_back(e);
                }
            }
        }
    }
    g_fl_new = true;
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
        host_log(std::string("[bloom] program failed to link:\n") + log + "\n");
        return 0;
    }
    return p;
}

bool create_resources(I w, I h) {
    if (!g_bright) g_bright = link(kFsBright);
    if (!g_blur) g_blur = link(kFsBlur);
    if (!g_comp) g_comp = link(kFsComp);
    if (!g_bright_pc) g_bright_pc = link(kFsBrightPc);
    if (!g_em_pc) g_em_pc = link(kFsEmPc);
    if (!g_bright || !g_blur || !g_comp || !g_bright_pc || !g_em_pc) return false;
    gl.glGenVertexArraysOES(1, &g_vao);
    gl.glGenBuffers(1, &g_vbo);
    gl.glBindBuffer(0x8892, g_vbo);
    const float tri[6] = {-1, -1, 3, -1, -1, 3};
    gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
    g_qw = (w + 3) / 4, g_qh = (h + 3) / 4;
    for (int i = 0; i < 2; ++i) {
        gl.glGenTextures(1, &g_tex[i]);
        gl.glBindTexture(0x0DE1, g_tex[i]);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        // half float (faint glows do not band at 8 bits); RGBA8 where that cannot be rendered to
        gl.glTexImage2D(0x0DE1, 0, 0x1908, g_qw, g_qh, 0, 0x1908, 0x8D61, nullptr);
        gl.glGenFramebuffers(1, &g_fb[i]);
        gl.glBindFramebuffer(0x8D40, g_fb[i]);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_tex[i], 0);
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            gl.glBindTexture(0x0DE1, g_tex[i]);
            gl.glTexImage2D(0x0DE1, 0, 0x1908, g_qw, g_qh, 0, 0x1908, 0x1401, nullptr);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_tex[i], 0);
            if (i == 0) host_log("[bloom] half-float target not renderable: RGBA8\n");
        }
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            host_log("[bloom] framebuffer incomplete\n");
            return false;
        }
    }
    for (int i = 0; i < 2; ++i) {  // the emissive glow's two frames (as above)
        gl.glGenTextures(1, &g_em_tex[i]);
        gl.glBindTexture(0x0DE1, g_em_tex[i]);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, g_qw, g_qh, 0, 0x1908, 0x8D61, nullptr);
        gl.glGenFramebuffers(1, &g_em_fb[i]);
        gl.glBindFramebuffer(0x8D40, g_em_fb[i]);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_em_tex[i], 0);
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            gl.glBindTexture(0x0DE1, g_em_tex[i]);
            gl.glTexImage2D(0x0DE1, 0, 0x1908, g_qw, g_qh, 0, 0x1908, 0x1401, nullptr);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_em_tex[i], 0);
        }
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            host_log("[bloom] emissive framebuffer incomplete\n");
            return false;
        }
    }
    g_em_valid = false;
    char b[96];
    std::snprintf(b, sizeof b, "[bloom] resources: %dx%d\n", g_qw, g_qh);
    host_log(b);
    return true;
}

struct Saved {
    I fb, prog, vao, abuf, active, tex0, tex1, vp[4], cmask[4], blend, depth_test, depth_mask, cull, scissor, stencil;
    I src_rgb, dst_rgb, src_a, dst_a, eq_rgb, eq_a;
};
void save(Saved& s) {
    gl.glGetIntegerv(0x8CA6, &s.fb);
    gl.glGetIntegerv(0x8B8D, &s.prog);
    gl.glGetIntegerv(0x85B5, &s.vao);
    gl.glGetIntegerv(0x8894, &s.abuf);
    gl.glGetIntegerv(0x84E0, &s.active);
    gl.glActiveTexture(0x84C1);
    gl.glGetIntegerv(0x8069, &s.tex1);
    gl.glActiveTexture(0x84C0);
    gl.glGetIntegerv(0x8069, &s.tex0);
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
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, (U)s.tex1);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, (U)s.tex0);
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
    if (!get_proc) return;  // (BLOOM OFF too: the sun's lens flare and the glass read their copies through here)
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(BL_CALL*) args>(get_proc(#name));             \
    if (!gl.name) all = false;
    BL_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
    host_log(g_ok ? (host_config().bloom > 0 ? "[bloom] on\n" : "[bloom] off (lens flare and glass still drawn)\n") : "[bloom] unavailable: missing GL entry points\n");
}

void apply(U scene_fb, I w, I h) {
    if (!g_ok || g_failed || !scene_fb || w <= 0 || h <= 0) return;
    Saved s;
    save(s);
    gl.glBindFramebuffer(0x8D40, scene_fb);
    I type = 0, scene_tex = 0;
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &scene_tex);
    if (type != 0x1702 || !scene_tex) {
        restore(s);
        return;
    }
    if (!g_bright && !create_resources(w, h)) {
        g_failed = true;
        host_log("[bloom] disabled: resource creation failed\n");
        restore(s);
        return;
    }
    // HostConfig::ssao_timing: GPU time, one frame in 600 (glFinish around it: an upper bound)
    static uint64_t frames = 0;
    const bool timed = gl_gpu_timers() && ++frames % 600 == 500;
    std::chrono::steady_clock::time_point t0;
    if (timed) {
        gl.glFinish();
        t0 = std::chrono::steady_clock::now();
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
    gl.glActiveTexture(0x84C0);
    gl.glViewport(0, 0, g_qw, g_qh);
    // 1: bright pass, scene -> 0
    gl.glBindFramebuffer(0x8D40, g_fb[0]);
    gl.glUseProgram(g_bright);
    gl.glBindTexture(0x0DE1, (U)scene_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_bright, "u_scene"), 0);
    const float par[4] = {1.0f, 0.92f, 0.25f, 0.0f};  // emissive weight, highlight threshold, highlight weight (0.35 first)
    gl.glUniform4fv(gl.glGetUniformLocation(g_bright, "u_par"), 1, par);
    const float full[2] = {1.0f / (float)w, 1.0f / (float)h};
    gl.glUniform2fv(gl.glGetUniformLocation(g_bright, "u_full"), 1, full);
    gl.glDrawArrays(4, 0, 3);
    // 2: blur, two iterations: 0 -> 1 (H) -> 0 (V), wider the second time
    gl.glUseProgram(g_blur);
    gl.glUniform1i(gl.glGetUniformLocation(g_blur, "u_tex"), 0);
    I step_loc = gl.glGetUniformLocation(g_blur, "u_step");
    for (int it = 0; it < 2; ++it) {
        float spread = it == 0 ? 1.0f : 2.0f;
        for (int pass = 0; pass < 2; ++pass) {
            gl.glBindFramebuffer(0x8D40, g_fb[1 - pass]);
            gl.glBindTexture(0x0DE1, g_tex[pass]);
            const float st[2] = {pass == 0 ? spread / (float)g_qw : 0.0f, pass == 0 ? 0.0f : spread / (float)g_qh};
            gl.glUniform2fv(step_loc, 1, st);
            gl.glDrawArrays(4, 0, 3);
        }
    }
    // 3: add over the scene
    gl.glBindFramebuffer(0x8D40, scene_fb);
    gl.glViewport(0, 0, w, h);
    gl.glUseProgram(g_comp);
    gl.glBindTexture(0x0DE1, g_tex[0]);
    gl.glUniform1i(gl.glGetUniformLocation(g_comp, "u_tex"), 0);
    const float comp[4] = {0.6f, 0, 0, 0};  // strength (1.2 first, then 0.9; owner asked for less both times)
    gl.glUniform4fv(gl.glGetUniformLocation(g_comp, "u_par"), 1, comp);
    gl.glEnable(0x0BE2);
    gl.glBlendEquationSeparate(0x8006, 0x8006);
    gl.glBlendFuncSeparate(1, 1, 0, 1);  // rgb += glow; alpha kept
    gl.glDrawArrays(4, 0, 3);
    if (timed) {
        gl.glFinish();
        char b[100];
        std::snprintf(b, sizeof b, "[bloom] GPU: %.2f ms (%dx%d)\n",
                      std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(), g_qw, g_qh);
        host_log(b);
    }
    restore(s);
}

bool g_have_res = false;  // textures / framebuffers made (create_resources); the programs may be prewarmed before
void prewarm() {  // the bloom's shaders, compiled before the race (owner, 2026-11-01: a stutter shortly after GO)
    if (!g_ok || g_failed || g_bright_pc || host_config().bloom <= 0) return;
    g_bright = link(kFsBright);
    g_blur = link(kFsBlur);
    g_comp = link(kFsComp);
    g_bright_pc = link(kFsBrightPc);
    g_em_pc = link(kFsEmPc);
    // (+ the ones make() linked on first use - owner, 2026-12-04 full-race log: a 143 ms first race frame "waiting in bloom::link")
    if (!g_em_add) g_em_add = link(kFsEmAdd);
    if (!g_bloom_in) g_bloom_in = link(kFsBloomIn);
    if (!g_copy) g_copy = link(kFsCopy);
}
U make(U scene_fb, I w, I h, const float a[4], const float b[4], bool flare_only) {
    if (flare_only) {  // (nothing to do on a track without a flare)
        std::lock_guard<std::mutex> lk(g_fl_mu);
        if (g_fl_el.empty() && !g_fl_new) return 0;
    }
    if (!g_ok || g_failed || !scene_fb || w <= 0 || h <= 0) return 0;
    Saved s;
    save(s);
    gl.glBindFramebuffer(0x8D40, scene_fb);
    I type = 0, scene_tex = 0;
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &scene_tex);
    if (type != 0x1702 || !scene_tex) {
        restore(s);
        return 0;
    }
    if (!g_have_res) {
        if (!create_resources(w, h)) {
            g_failed = true;
            host_log("[bloom] disabled: resource creation failed\n");
            restore(s);
            return 0;
        }
        g_have_res = true;
    }
    static uint64_t frames = 0;
    const bool timed = gl_gpu_timers() && ++frames % 600 == 500;
    std::chrono::steady_clock::time_point t0;
    if (timed) {
        gl.glFinish();
        t0 = std::chrono::steady_clock::now();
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
    flare_draw(w, h, (U)scene_tex);  // (into the HDR scene, before the bright pass: the bloom spreads it as the PC's glare)
    if (flare_only) {  // BLOOM OFF
        restore(s);
        return 0;
    }
    gl.glBindFramebuffer(0x8D40, scene_fb);
    gl.glBindBuffer(0x8892, g_vbo);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    gl.glActiveTexture(0x84C0);
    gl.glViewport(0, 0, g_qw, g_qh);
    const float full0[2] = {1.0f / (float)w, 1.0f / (float)h};
    float jx = 0.0f, jy = 0.0f;  // (the scene's TAA jitter, undone as the TAA resolve does: + jitter x 1 / size)
    if (!ssao::taa_jitter_px(jx, jy)) jx = jy = 0.0f;
    const float jit_uv[2] = {jx / (float)w, jy / (float)h};
    bool cmask = false;
    if (kCapMask && g_pillars && b[2] > 0.0f) {  // the capsules' mask: the scene's colour where the capsule bodies wrote stencil 1
        I st = 0, sn = 0;
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8D20, 0x8CD0, &st);
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8D20, 0x8CD1, &sn);
        if (st == 0x1702 && sn) {
            if (!g_cm_prog) g_cm_prog = link(kFsCapCopy);
            if (!g_cm_tex || g_cm_w != w || g_cm_h != h) {
                if (!g_cm_tex) gl.glGenTextures(1, &g_cm_tex);
                gl.glBindTexture(0x0DE1, g_cm_tex);
                gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, 0x1401, nullptr);
                gl.glTexParameteri(0x0DE1, 0x2801, 0x2601), gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
                gl.glTexParameteri(0x0DE1, 0x2802, 0x812F), gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
                if (!g_cm_fb) gl.glGenFramebuffers(1, &g_cm_fb);
                gl.glBindFramebuffer(0x8D40, g_cm_fb);
                gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_cm_tex, 0);
                g_cm_w = w, g_cm_h = h;
            }
            gl.glBindFramebuffer(0x8D40, g_cm_fb);
            gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, (U)sn, 0);
            gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, (U)sn, 0);
            if (g_cm_prog && gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5) {
                gl.glViewport(0, 0, w, h);
                gl.glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
                gl.glClear(0x4000);
                gl.glEnable(0x0B90);
                gl.glStencilFunc(0x0202, 1, 0xFF);  // EQUAL 1
                gl.glStencilOp(0x1E00, 0x1E00, 0x1E00);
                gl.glUseProgram(g_cm_prog);
                gl.glBindTexture(0x0DE1, (U)scene_tex);
                gl.glUniform1i(gl.glGetUniformLocation(g_cm_prog, "u_scene"), 0);
                gl.glDrawArrays(4, 0, 3);
                {   // (the mask checker - owner, 2026-12-09, build 213900: "screen covered in light smear": the share of the screen in the
                    // mask, read back every 120 frames; above 10 % the pillars are held off until it is sane again)
                    static uint64_t fr = 0;
                    if (fr++ % 120 == 0) {
                        std::vector<uint8_t> px((size_t)w * h * 4);
                        gl.glReadPixels(0, 0, w, h, 0x1908, 0x1401, px.data());
                        size_t on = 0;
                        for (size_t i = 0; i < px.size(); i += 4) on += (px[i] | px[i + 1] | px[i + 2]) != 0;
                        g_cm_share = (float)on / (float)((size_t)w * h);
                        char lb[200];
                        std::snprintf(lb, sizeof lb, "[capmask] mask covers %.2f %% of the screen (%dx%d)%s\n", 100.0f * g_cm_share, w, h,
                                      g_cm_share > 0.10f ? " - pillars held off" : "");
                        host_log(lb);
                    }
                }
                gl.glStencilMask(0xFF);
                gl.glClear(0x0400);  // the marks cleared for the next frame
                gl.glDisable(0x0B90);
                cmask = g_cm_share <= 0.10f;
                static bool logged = false;
                if (!logged) logged = true, host_log("[bloom] capsule pillars from the stencil mask\n");
            }
            gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, 0, 0);
            gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, 0, 0);
            gl.glViewport(0, 0, g_qw, g_qh);
        } else {
            static bool logged = false;
            if (!logged) logged = true, host_log("[bloom] capsule pillars: the scene's stencil is not a texture - the alpha band instead\n");
        }
        gl.glBindFramebuffer(0x8D40, scene_fb);
    }
    if (b[2] > 0.0f) {  // the emissive glow, this frame blended into the last (kFsEmPc)
        const int nxt = g_em_cur ^ 1;
        gl.glBindFramebuffer(0x8D40, g_em_fb[nxt]);
        gl.glUseProgram(g_em_pc);
        gl.glBindTexture(0x0DE1, (U)scene_tex);
        gl.glActiveTexture(0x84C1);
        gl.glBindTexture(0x0DE1, g_em_tex[g_em_cur]);
        gl.glActiveTexture(0x84C0);
        gl.glUniform1i(gl.glGetUniformLocation(g_em_pc, "u_scene"), 0);
        gl.glUniform1i(gl.glGetUniformLocation(g_em_pc, "u_prev"), 1);
        gl.glUniform2fv(gl.glGetUniformLocation(g_em_pc, "u_full"), 1, full0);
        // (this frame's share 0.65, was 0.35 - owner, 2026-12-03, "lights still have ghosting ... bottom corners below my kart",
        // recording 16-38-15: the track-side strips sweep through the bottom corners fastest and their glow, 65 % last frame's,
        // trailed behind them)
        // (0.85 since build 214716's 0.65 - owner: "lights still ghosting but less")
        // (0.5 with the depth-checked reprojection - 2026-12-04; 0.85 screen-space for builds 182451-211742)
        const float kg[2] = {g_em_valid ? 0.5f : 1.0f, b[2]};
        gl.glUniform2fv(gl.glGetUniformLocation(g_em_pc, "u_kg"), 1, kg);
        {   // (Shibuya - owner, 2026-12-17: the light strips "brighter but no bloom": its signs at 1.2 - 1.4, its light gain kept low so their
            // texture shows - under this ramp's 1 - 2 they took 5 - 15 % of the glow)
            // (Sunshine Tour: 1 - 2 again, 2026-12-23 - its butterfly tunnel's self-lit floor, 0.85 0.94 0.82 in the scene = the PC's light grey, took
            // + 2.2 of the glow on the low ramp: solid white (capture 4235). The PC has no such glow; the capsules, x 3, still pass)
            const bool low = guest::gl_pcb_track() && !guest::gl_st_track();
            // (Race of Ages: no strip glow, the capsule pillars only - 2026-12-24, owner: "weird reflection stripes go across car", capture 2399: the car clean in
            // the scene before the final pass, soft yellow dots over it on the screen; this pass's history, reprojected as if the car stood still, is
            // the likely source (the road's glow at the car's distance). The PC has no such glow; its own bloom stays)
            const bool none = guest::gl_ra_track();
            const float el[2] = {none ? 1e6f : low ? 0.5f : 1.0f, none ? 2e6f : low ? 1.2f : 2.0f};
            gl.glUniform2fv(gl.glGetUniformLocation(g_em_pc, "u_el"), 1, el);
        }
        gl.glUniform2fv(gl.glGetUniformLocation(g_em_pc, "u_jit"), 1, jit_uv);
        {
            const bool rp = g_em_valid && rp_upload(g_em_pc, 2);  // (no history without the TAA's inputs: this frame's glow alone)
            const float rpv[2] = {rp ? 1.0f : 0.0f, g_pillars ? (cmask ? 2.0f : 1.0f) : 0.0f};
            gl.glUniform2fv(gl.glGetUniformLocation(g_em_pc, "u_rp"), 1, rpv);
            {   // the drawn capsule pillars (set_capsules)
                float vp[16];
                ssao::TaauIn ti;
                const bool ok = g_cap_n > 0 && ssao::frame_view_proj(vp) && ssao::taau_inputs(ti) && ti.depth;
                {
                    const float cn[1] = {ok ? (float)g_cap_n : 0.0f};
                    gl.glUniform1fv(gl.glGetUniformLocation(g_em_pc, "u_cn"), 1, cn);
                }
                if (ok) {
                    gl.glUniform4fv(gl.glGetUniformLocation(g_em_pc, "u_cap"), g_cap_n, &g_cap[0][0]);
                    gl.glUniform4fv(gl.glGetUniformLocation(g_em_pc, "u_cvp"), 4, vp);
                    gl.glUniform4fv(gl.glGetUniformLocation(g_em_pc, "u_cflip"), 1, ti.flip);
                    gl.glActiveTexture(0x84C4);
                    gl.glBindTexture(0x0DE1, ti.depth);
                    gl.glActiveTexture(0x84C0);
                    gl.glUniform1i(gl.glGetUniformLocation(g_em_pc, "u_cdepth"), 4);
                    ++g_cap_frames;
                }
                g_cap_n = 0;
            }
            if (cmask) {
                gl.glActiveTexture(0x84C3);
                gl.glBindTexture(0x0DE1, g_cm_tex);
                gl.glActiveTexture(0x84C0);
                gl.glUniform1i(gl.glGetUniformLocation(g_em_pc, "u_capmask"), 3);
            }
        }
        gl.glDrawArrays(4, 0, 3);
        g_em_cur = nxt, g_em_valid = true;
    } else {
        g_em_valid = false;
    }
    gl.glBindFramebuffer(0x8D40, g_fb[0]);
    gl.glUseProgram(g_bright_pc);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, g_em_tex[g_em_cur]);
    gl.glActiveTexture(0x84C0);
    gl.glUniform1i(gl.glGetUniformLocation(g_bright_pc, "u_em"), 1);
    gl.glBindTexture(0x0DE1, (U)scene_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_bright_pc, "u_scene"), 0);
    gl.glUniform4fv(gl.glGetUniformLocation(g_bright_pc, "u_a"), 1, a);
    gl.glUniform4fv(gl.glGetUniformLocation(g_bright_pc, "u_b"), 1, b);
    const float full[2] = {1.0f / (float)w, 1.0f / (float)h};
    gl.glUniform2fv(gl.glGetUniformLocation(g_bright_pc, "u_full"), 1, full);
    gl.glUniform2fv(gl.glGetUniformLocation(g_bright_pc, "u_jit"), 1, jit_uv);
    const float exo[2] = {g_exp_tex ? 1.0f : 0.0f, 0.0f};
    gl.glUniform2fv(gl.glGetUniformLocation(g_bright_pc, "u_exo"), 1, exo);
    gl.glUniform1i(gl.glGetUniformLocation(g_bright_pc, "u_exp"), 2);
    I exp_was = 0;
    if (g_exp_tex) {
        gl.glActiveTexture(0x84C2);
        gl.glGetIntegerv(0x8069, &exp_was);
        gl.glBindTexture(0x0DE1, g_exp_tex);
        gl.glActiveTexture(0x84C0);
    }
    gl.glDrawArrays(4, 0, 3);
    if (g_exp_tex) {
        gl.glActiveTexture(0x84C2);
        gl.glBindTexture(0x0DE1, (U)exp_was);
        gl.glActiveTexture(0x84C0);
    }
    gl.glUseProgram(g_blur);
    gl.glUniform1i(gl.glGetUniformLocation(g_blur, "u_tex"), 0);
    I step_loc = gl.glGetUniformLocation(g_blur, "u_step");
    for (int it = 0; it < 2; ++it) {  // as the PC's chain of 5x5 Gaussians: a wide, soft halo
        float spread = it == 0 ? 1.0f : 2.0f;
        for (int pass = 0; pass < 2; ++pass) {
            gl.glBindFramebuffer(0x8D40, g_fb[1 - pass]);
            gl.glBindTexture(0x0DE1, g_tex[pass]);
            const float st[2] = {pass == 0 ? spread / (float)g_qw : 0.0f, pass == 0 ? 0.0f : spread / (float)g_qh};
            gl.glUniform2fv(step_loc, 1, st);
            gl.glDrawArrays(4, 0, 3);
        }
    }
    if (b[2] > 0.0f) {  // the emissive cores' glow on top (kFsEmAdd), blended ONE, ONE into the result
        if (!g_em_add) g_em_add = link(kFsEmAdd);
        if (g_em_add) {
            gl.glBindFramebuffer(0x8D40, g_fb[0]);
            gl.glUseProgram(g_em_add);
            gl.glBindTexture(0x0DE1, g_em_tex[g_em_cur]);
            gl.glUniform1i(gl.glGetUniformLocation(g_em_add, "u_tex"), 0);
            const float px[2] = {1.0f / (float)g_qw, 1.0f / (float)g_qh};
            gl.glUniform2fv(gl.glGetUniformLocation(g_em_add, "u_px"), 1, px);
            gl.glEnable(0x0BE2);
            gl.glBlendFuncSeparate(1, 1, 1, 1);
            gl.glDrawArrays(4, 0, 3);
            gl.glDisable(0x0BE2);
        }
    }
    if (timed) {
        gl.glFinish();
        char m[100];
        std::snprintf(m, sizeof m, "[bloom] GPU (PC bloom): %.2f ms (%dx%d)\n",
                      std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(), g_qw, g_qh);
        host_log(m);
    }
    U out = g_tex[0];
    if (!g_bloom_in && kBloomShare < 1.0f) g_bloom_in = link(kFsBloomIn);
    if (g_bloom_in && kBloomShare < 1.0f) {  // (no history pass at share 1: this frame's bloom as it is)
        if (g_bhist_w != g_qw || g_bhist_h != g_qh || !g_bhist_texs[0]) {
            for (int k = 0; k < 2; ++k) {
                if (!g_bhist_texs[k]) gl.glGenTextures(1, &g_bhist_texs[k]);
                if (!g_bhist_fbs[k]) gl.glGenFramebuffers(1, &g_bhist_fbs[k]);
                gl.glBindTexture(0x0DE1, g_bhist_texs[k]);
                gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
                gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
                gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
                gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
                gl.glTexImage2D(0x0DE1, 0, 0x1908, g_qw, g_qh, 0, 0x1908, 0x8D61, nullptr);
                gl.glBindFramebuffer(0x8D40, g_bhist_fbs[k]);
                gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_bhist_texs[k], 0);
                if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
                    gl.glBindTexture(0x0DE1, g_bhist_texs[k]);
                    gl.glTexImage2D(0x0DE1, 0, 0x1908, g_qw, g_qh, 0, 0x1908, 0x1401, nullptr);
                    gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_bhist_texs[k], 0);
                }
            }
            g_bhist_w = g_qw, g_bhist_h = g_qh, g_bhist_valid = false;
        }
        const int nx = g_bhist_cur ^ 1;
        gl.glBindFramebuffer(0x8D40, g_bhist_fbs[nx]);
        if (gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5) {
            gl.glUseProgram(g_bloom_in);
            gl.glActiveTexture(0x84C1);
            gl.glBindTexture(0x0DE1, g_bhist_texs[g_bhist_cur]);
            gl.glActiveTexture(0x84C0);
            gl.glBindTexture(0x0DE1, g_tex[0]);
            gl.glUniform1i(gl.glGetUniformLocation(g_bloom_in, "u_tex"), 0);
            gl.glUniform1i(gl.glGetUniformLocation(g_bloom_in, "u_hist"), 1);
            const bool rp = rp_upload(g_bloom_in, 2) && g_bhist_valid;
            const float rpv[2] = {rp ? 1.0f : 0.0f, 0.0f};
            gl.glUniform2fv(gl.glGetUniformLocation(g_bloom_in, "u_rp"), 1, rpv);
            const float k2[2] = {kBloomShare, 0.0f};
            gl.glUniform2fv(gl.glGetUniformLocation(g_bloom_in, "u_k"), 1, k2);
            const float pxq[2] = {1.0f / (float)g_qw, 1.0f / (float)g_qh};
            gl.glUniform2fv(gl.glGetUniformLocation(g_bloom_in, "u_px"), 1, pxq);
            gl.glDrawArrays(4, 0, 3);
            gl.glActiveTexture(0x84C0);
            g_bhist_cur = nx, g_bhist_valid = true;
            out = g_bhist_texs[nx];
        }
    }
    restore(s);
    return out;
}

// The finished-so-far scene (scene_fb's colour texture, w x h) copied into a texture of our own, for the glass drawn next to
// read what lies behind it (gles_host glass_draw, owner 2026-12-03: "all glass currently does" look flat - the PC's
// blurryglass / fresnel glass refract the scene). All GL state it touches is restored. 0 = none.
void set_pillars(bool on) { g_pillars = on; }
void set_exposure(uint32_t tex) { g_exp_tex = (U)tex; }
void set_capsules(const float* xyz, int n) {
    if (false) {  // ([pillars] checker: capsules handed over per frame, frames that drew them - done 2026-12-09, owner: pillars "resolved")
        static uint64_t frames = 0, caps = 0, maxn = 0;
        ++frames, caps += (uint64_t)n, maxn = std::max<uint64_t>(maxn, (uint64_t)n);
        if (frames >= 120) {
            char b[200];
            std::snprintf(b, sizeof b, "[pillars] last 120 frames: %.1f capsules a frame (most %llu), %llu frames drew pillars\n",
                          (double)caps / (double)frames, (unsigned long long)maxn, (unsigned long long)g_cap_frames);
            host_log(b);
            frames = caps = maxn = 0, g_cap_frames = 0;
        }
    }
    g_cap_n = std::min(n, 24);
    for (int i = 0; i < g_cap_n; ++i) g_cap[i][0] = xyz[3 * i], g_cap[i][1] = xyz[3 * i + 1], g_cap[i][2] = xyz[3 * i + 2], g_cap[i][3] = 0.0f;
}
void flare_set(const std::vector<uint8_t>& d) { flare_set_impl(d); }
void flare_tint(float r, float g, float b) { g_fl_tint[0] = r, g_fl_tint[1] = g, g_fl_tint[2] = b; }
U grab_framebuffer() { return g_grab_fb; }
U grab_next_texture() { return g_grab_texs[g_grab_i ^ 1]; }
U grab(U scene_fb, I w, I h) {
    // (at half size - 2026-12-04, performance: the glass made 3-7 full scene copies a frame (up to 11), ~20 MB of memory traffic each;
    // the glass blurs what it shows over ~2.5 scene pixels, and the half-size copy's bilinear read averages each 2 x 2 for free)
    const I cw = (w + 1) / 2, ch = (h + 1) / 2;
    if (!g_ok || g_failed || !scene_fb || w <= 0 || h <= 0) return 0;
    Saved s;
    save(s);
    gl.glBindFramebuffer(0x8D40, scene_fb);
    I type = 0, scene_tex = 0;
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &scene_tex);
    if (type != 0x1702 || !scene_tex) {
        restore(s);
        return 0;
    }
    if (!g_have_res) {
        if (!create_resources(w, h)) {
            g_failed = true;
            host_log("[bloom] disabled: resource creation failed\n");
            restore(s);
            return 0;
        }
        g_have_res = true;
    }
    if (!g_copy) g_copy = link(kFsCopy);
    if (!g_copy) {
        restore(s);
        return 0;
    }
    if (g_grab_w != w || g_grab_h != h) {
        for (int k = 0; k < 2; ++k) {
            if (!g_grab_texs[k]) gl.glGenTextures(1, &g_grab_texs[k]);
            if (!g_grab_fbs[k]) gl.glGenFramebuffers(1, &g_grab_fbs[k]);
            gl.glBindTexture(0x0DE1, g_grab_texs[k]);
            gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
            gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
            gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
            gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
            gl.glTexImage2D(0x0DE1, 0, 0x1908, cw, ch, 0, 0x1908, 0x8D61, nullptr);
            gl.glBindFramebuffer(0x8D40, g_grab_fbs[k]);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_grab_texs[k], 0);
            if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
                gl.glBindTexture(0x0DE1, g_grab_texs[k]);
                gl.glTexImage2D(0x0DE1, 0, 0x1908, cw, ch, 0, 0x1908, 0x1401, nullptr);
                gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_grab_texs[k], 0);
            }
            if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
                host_log("[glass] scene copy framebuffer incomplete\n");
                restore(s);
                return 0;
            }
        }
        g_grab_w = w, g_grab_h = h;
        char m[80];
        std::snprintf(m, sizeof m, "[glass] scene copy: %dx%d (half of %dx%d)\n", cw, ch, w, h);
        host_log(m);
    }
    g_grab_i ^= 1;
    g_grab_tex = g_grab_texs[g_grab_i], g_grab_fb = g_grab_fbs[g_grab_i];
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
    gl.glActiveTexture(0x84C0);
    gl.glViewport(0, 0, cw, ch);
    gl.glBindFramebuffer(0x8D40, g_grab_fb);
    gl.glUseProgram(g_copy);
    gl.glBindTexture(0x0DE1, (U)scene_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_copy, "u_tex"), 0);
    gl.glDrawArrays(4, 0, 3);
    restore(s);
    return g_grab_tex;
}

}  // namespace bloom
}  // namespace guest
