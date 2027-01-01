// Host-side SSAO (see gl_ssao.h).
//
// Camera: the game's shaders compute `clip = worldPos * gViewProjection` (row-vector convention), so the 16 floats
// of the uniform (column-major) are the clip rows: [0..3] x, [4..7] y, [8..11] z, [12..15] w. The view is rigid,
// so w = distance along the view axis (|row w xyz| = 1, checked in traces), and z = k*w + c with
// k = dot(z.xyz, w.xyz) / |w.xyz|^2 and c = z.w - k*w.w. Depth d (0..1) gives z_ndc = 2d - 1 and
// w = c / (z_ndc - k). |row x xyz| and |row y xyz| are the projection scales for reconstructing view x/y.
#include "prog_map.h"
#include "gl_ssao.h"
#include "gl_bridge.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cctype>
#include <cstdio>
#include <strings.h>
#include <cstring>
#include <unordered_set>
#include <unordered_map>
#include <map>
#include <set>
#include <mutex>
#include <vector>
#include <string>

#include "gl_bridge.h"
#include "gl_bloom.h"
#include "gl_motionblur.h"
#include "gl_shadows.h"
#include "gl_fps.h"
#include "gl_state.h"
#include "host_config.h"
#include "imports_internal.h"
#include "obb_overlay.h"

#if defined(_WIN32) && !defined(_WIN64)
#define SSAO_CALL __stdcall
#else
#define SSAO_CALL
#endif

namespace guest { bool gl_abl_track(); bool gl_sb_track(); bool gl_pcb_track(); bool gl_br_track(); bool gl_ab_track(); bool gl_ov_track(); bool gl_dragon_canyon(); bool gl_tap_point(float& x, float& y); void gl_trace_dump(unsigned fb, int w, int h, const char* tag); bool gl_gi_volume(unsigned tex[3], float mn[4], float dm[4], float ik[3]); void dark_stage(const char* when); void gpu_phase(const char* name); void gl_set_probe_point(float nx, float ny); void gl_request_trace(); bool gl_game_camera(float out[3]); bool gl_is_hdr_target(uint32_t tex); float br_shadow_dark(); bool flick_effects_on(float& x, float& y); void flick_effects_line(const float c[3]); void flick_effects_read(); }
namespace guest {
bool png_write_rgba(const std::string& path, const uint8_t* rgba, int w, int h);  // png_write.cpp

namespace {
std::atomic<int> g_requested{-1};  // gl_set_ssao from any thread; applied at the next frame
}  // namespace

void gl_set_ssao(int mode) { g_requested = mode; }
int gl_ssao() {
    int r = g_requested.load();
    return r >= 0 ? r : host_config().ssao;
}

namespace ssao {
void ms_resolve();  // MSAA (below): the multisampled scene into the scene's textures
void flickchk_stage(int stage);  // [flickchk] (below): 0 the opaque scene before the effects, 1 after the shadow / AO composite
void flickchk_final(int w, int h);  // ... 2: the final picture, at the swap
namespace {

typedef uint32_t U;
typedef int32_t I;

#define SSAO_FUNCS(X)                                                    \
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
    X(void, glDeleteFramebuffers, (I, const U*))                         \
    X(void, glDeleteTextures, (I, const U*))                             \
    X(void, glColorMask, (uint8_t, uint8_t, uint8_t, uint8_t))           \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDepthMask, (uint8_t))                                      \
    X(void, glDepthFunc, (U))                                            \
    X(void, glPolygonOffset, (float, float))                             \
    X(void, glDrawElements, (U, I, U, const void*))                      \
    X(void, glDisable, (U))                                              \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glEnable, (U))                                               \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glFinish, ())                                                \
    X(void, glFramebufferRenderbuffer, (U, U, U, U))                     \
    X(void, glFramebufferTexture2D, (U, U, U, U, I))                     \
    X(const uint8_t*, glGetString, (U))                                  \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glGenFramebuffers, (I, U*))                                  \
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
    X(void, glUniform2fv, (I, I, const float*))                          \
    X(void, glUniform3fv, (I, I, const float*))                          \
    X(void, glUniform4fv, (I, I, const float*))                          \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glUniformMatrix4fv, (I, I, uint8_t, const float*))           \
    X(void, glUniform1f, (I, float))                                     \
    X(void, glGetFramebufferAttachmentParameteriv, (U, U, U, I*))        \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))                                   \
    X(void, glGenerateMipmap, (U))                                       \
    X(void, glReadPixels, (I, I, I, I, U, U, void*))

struct Gl {
#define DECL(ret, name, args) ret(SSAO_CALL* name) args = nullptr;
    SSAO_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false;  // functions and extensions present

// game state we follow
NameMap<U> g_rb_fmt;                // renderbuffer -> internal format
NameMap<std::pair<I, I>> g_rb_size;
NameMap<U> g_rb_tex;                // replaced renderbuffer -> our depth-stencil texture
U g_scene_fb = 0, g_depth_tex = 0;
// a track's own share of ambient left in a cast shadow (set_track_shadow_ambient; <= 0: HostConfig::shadow_ambient) - owner, 2026-12-10,
// Ocean View's PC environment: "shadows in general in our build arent dark enough"
float g_shadow_ambient_track = 0.0f;
I g_w = 0, g_h = 0;
U g_cur_fb = 0, g_cur_prog = 0;
NameMap<I> g_vp_loc;                          // program -> location of gViewProjection (-1 none)
NameMap<std::array<float, 16>> g_vp;          // program -> last gViewProjection
// ... and the frame it came in. The frame's camera was the stored one of the last opaque draw's program: one not given
// the camera this frame (a camera cut) would put every effect - shadows above all - in the last shot's place for a frame
// (owner, 2026-11-07: a shadow flash at race start). Now only a camera uploaded this frame counts (newest by any program).
NameMap<uint64_t> g_vp_frame;
uint64_t g_fx_frame = 1;
std::array<float, 16> g_latest_vp{};
uint64_t g_latest_vp_frame = 0;
uint64_t g_stale_vp = 0;  // frames where a program's stored camera differed from this frame's
std::array<float, 16> g_frame_vp{};
bool g_have_vp = false, g_applied = false;
int g_opaque = 0, g_mode = 0;

// our resources
bool ao_pcx();
U g_prog_fx[16] = {};  // effects pass by variant: 1 = AO, 2 = shadows, 4 = Dragon Canyon's AO (the normal-based estimate)
U g_prog_blur = 0, g_prog_final = 0, g_prog_comp = 0, g_vao = 0, g_vbo = 0;
U g_prog_comp_sh = 0;  // kFsComp with FULLSHADOW: the shadows looked up per pixel (kShadowLib)
U g_prog_comp_sh_noao = 0;  // ... and NOAO: AO off, the half-res buffer neither drawn nor read
int g_comp_sh_state = 0;  // 0 not tried, 1 linked, -1 unavailable (logged)
U g_ao_tex[2] = {0, 0}, g_ao_fb[2] = {0, 0};
float g_lum_last = 0.0f;  // flash check: an earlier frame's average luminance
uint64_t g_lum_last_frame = 0;
bool g_lum_have = false;
std::mutex g_sea_tint_mu;  // set_season_tint (Shinobi's seasons: the haze colour)
float g_sea_tint[3] = {1.0f, 1.0f, 1.0f};
I g_aw = 0, g_ah = 0;
bool g_failed = false;  // resource creation failed: stay off
bool g_logged = false;

const char* kVs = R"(
attribute vec2 a_pos;
varying vec2 v_uv;
void main() { v_uv = a_pos * 0.5 + 0.5; gl_Position = vec4(a_pos, 0.0, 1.0); }
)";

// Effects pass (half resolution by default), compiled with AO and/or SHADOWS defined:
//   r = AO (1 without AO), g/b = linear depth (16 bit, for the depth-aware blur), a = real-time shadow amount 0..1.
// AO: obscurance on a screen-space spiral (see ambient()), HostConfig::ssao_samples samples (AO_SAMPLES), 4x4 rotation pattern. Shadows: world position from depth, near
// cascade 2x2 bilinear PCF taps (16 fetches), far cascade one tap; the blur afterwards softens the edges.
const char* kFsEffectsHead = R"(
precision highp float;
uniform sampler2D u_depth;
uniform vec4 u_proj;   // k, c, 1/P00, 1/P11
uniform vec4 u_par;    // radius, bias, fade distance, 1/depth range
uniform vec2 u_texel;  // 1 / depth texture size
uniform sampler2D u_scene;  // scene colour; alpha = lightmap tag (gl_shadows.cpp) when u_tagged = 1
uniform float u_tagged;
uniform float u_contact;  // contact shade strength (0 = off), divided by the AO strength it is multiplied with later
uniform float u_aodbg;  // 1: the tap checker - this frame's output (ao, depth / 500, counted / 8, far-rejected / 8) instead
uniform float u_aorng;  // x the radius's growth with distance (Ocean View 0.5)
uniform float u_aodc;  // 1: Dragon Canyon - the PC's hemisphere SSAO output (ao^3) and a radius that keeps its screen size with distance
varying vec2 v_uv;
float viewz(vec2 uv) { return u_proj.y / (texture2D(u_depth, uv).r * 2.0 - 1.0 - u_proj.x); }
vec3 viewpos(vec2 uv) {
    float w = viewz(uv);
    vec2 n = uv * 2.0 - 1.0;
    return vec3(n.x * w * u_proj.z, n.y * w * u_proj.w, w);
}
vec2 touv(vec3 p) { return vec2(p.x / (p.z * u_proj.z), p.y / (p.z * u_proj.w)) * 0.5 + 0.5; }
float hash(vec2 p) { return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453); }
// Contact shade (owner, 2026-11-07: the kart looks pasted on; the PC's sits on a soft dark patch from its shadow mask + AO;
// the PC has no kart blob shadow). The AO leaves karts out as occluders of the ground (the halo, 2026-10-23 / 10-25) and
// the game's kart shadow is hidden with the real-time shadows on. Here: is there a surface just above this pixel - 8 points
// 0.08 / 0.3 / 0.8 units out along its normal, 0.3 - 0.35 to the side, projected; each counts by how far the depth there is in front
// of it (0.15 - 1 units: a body over it; farther in front: something else). Beside a kart nothing is above: no halo.
// The sample ring turns per 4x4 cell and the AO blur after this pass smooths it (a first try as its own full-resolution
// pass with yes / no samples stacked 8 shifted kart outlines: 'multiple faint shadows overlapping', owner).
float contact(vec2 uv, vec3 p) {
    vec3 r = viewpos(uv + vec2(u_texel.x, 0.0)) - p, l = p - viewpos(uv - vec2(u_texel.x, 0.0));
    vec3 u = viewpos(uv + vec2(0.0, u_texel.y)) - p, b = p - viewpos(uv - vec2(0.0, u_texel.y));
    vec3 n = normalize(cross(abs(r.z) < abs(l.z) ? r : l, abs(u.z) < abs(b.z) ? u : b));
    if (dot(n, p) > 0.0) n = -n;  // towards the camera (at the origin)
    vec3 t = normalize(abs(n.y) < 0.9 ? cross(n, vec3(0.0, 1.0, 0.0)) : cross(n, vec3(1.0, 0.0, 0.0))), bt = cross(n, t);
    vec2 cell = mod(floor(gl_FragCoord.xy), 4.0);
    float rot = (cell.x * 4.0 + cell.y) * (6.2831853 / 16.0);
    float occ = 0.0;
    // three rings of 4: 0.08 out and 0.3 to the side (the ground at a kart's base, in front of it as seen: with only the
    // two higher rings, nothing was above it and a pale band stayed between the kart and its shadow, owner 2026-11-07),
    // then 0.3 and 0.8 out
    // ... and a fourth, 0.15 out and 0.8 to the side: ground up to about a unit in front of a kart's base (the bumper as
    // seen from behind) darkens towards it, as the PC's AO does; with only 0.3 to the side the strip below the bumper got
    // almost nothing and the bright skirt's glow lay on it (owner's crop IMG_0173, capture 2501: no shade for ~25 px)
    for (int i = 0; i < 16; i++) {
        float ring = floor(float(i) / 4.0);
        float h = ring < 0.5 ? 0.08 : (ring < 1.5 ? 0.3 : (ring < 2.5 ? 0.8 : 0.15));
        float a = float(i) * 1.5708 + ring * 0.5236 + rot;
        vec3 q = p + n * h + (t * cos(a) + bt * sin(a)) * (ring < 0.5 ? 0.3 : (ring < 2.5 ? 0.35 : 0.8));
        if (q.z <= 0.01) continue;
        vec2 quv = touv(q);
        if (quv.x < 0.0 || quv.x > 1.0 || quv.y < 0.0 || quv.y > 1.0) continue;
        float gap = q.z - viewz(quv);  // > 0: a surface in front of the point above this one
        occ += (ring < 0.5 ? 0.12 : (ring < 1.5 ? 0.13 : (ring < 2.5 ? 0.08 : 0.14))) * smoothstep(0.0, 0.15, gap) * (1.0 - smoothstep(1.0, 1.6, gap));
    }
    return max(0.0, 1.0 - u_contact * min(occ, 1.0) * (1.0 - smoothstep(40.0, 60.0, p.z)));
}
float g_dbg_off = 0.0, g_dbg_far = 0.0, g_dbg_ao = 1.0;  // (u_aodbg checker: samples off screen / rejected as far behind; the term before the fade)
#ifdef AO_PCX
// The PC's own SSAO as the game runs it (analysis/ssao.md, 2026-12-29: the owner's exe's shader 0071a220 and the track data): 8 cube corners at
// radius x cos 45, each reflected about one of 9 random directions (3 x 3 pixels, which the 3 x 3 box blur averages); d = how far something is in front of the
// sample / u_pcx.z; in front of it 1.2 x negative, up to 1 as it is, farther nothing; 1 - sum / 4
uniform vec3 u_pcx;  // offset per axis (lower four, upper four), depth range
vec3 pcx_n(float i) {
    if (i < 0.5) return vec3(-0.420, -0.833, 0.360);
    if (i < 1.5) return vec3(-0.951, 0.080, -0.299);
    if (i < 2.5) return vec3(-0.691, 0.012, -0.723);
    if (i < 3.5) return vec3(-0.111, -0.720, -0.685);
    if (i < 4.5) return vec3(-0.150, 0.648, -0.746);
    if (i < 5.5) return vec3(-0.511, 0.235, 0.827);
    if (i < 6.5) return vec3(0.156, -0.209, 0.965);
    if (i < 7.5) return vec3(-0.737, 0.583, -0.342);
    return vec3(-0.640, -0.687, -0.344);
}
float pcx_tap(vec3 p, vec3 o, vec3 n) {
    vec3 s = p + o - 2.0 * dot(o, n) * n;
    if (s.z < 0.05) return 0.0;
    float d = (s.z - viewz(clamp(touv(s), 0.0, 1.0))) / u_pcx.z;
    return d <= 0.0 ? 1.2 * d : (d <= 1.0 ? d : 0.0);
}
float ambient(vec2 uv, vec3 p) {
    vec2 c = mod(floor(gl_FragCoord.xy), 3.0);
    vec3 n = pcx_n(c.y * 3.0 + c.x);
    float a = u_pcx.x, b = u_pcx.y;
    float s = pcx_tap(p, vec3(a, -a, -a), n) + pcx_tap(p, vec3(-a, -a, -a), n) + pcx_tap(p, vec3(-a, -a, a), n) + pcx_tap(p, vec3(a, -a, a), n) +
              pcx_tap(p, vec3(b, b, -b), n) + pcx_tap(p, vec3(-b, b, -b), n) + pcx_tap(p, vec3(-b, b, b), n) + pcx_tap(p, vec3(b, b, b), n);
    return 1.0 - clamp(0.25 * s, 0.0, 1.0);
}
#elif defined(AO_PC)
// The PC build's SSAO (owner, 2026-11-01: AO left off for the heat; tools/d3d9_dis.py, the executable's 8-sample
// estimate 0071bea0): no normals, no per-sample tag read. 8 points of a sphere of the radius around the pixel's view
// position are projected and their depth compared with the depth there: d = (sample depth - scene depth) / radius;
// a sample behind the surface (d > 0) adds d while d <= 1 (farther behind: another object in front, ignored - no halo
// round the karts), a sample in front (d <= 0) subtracts 1.5 |d|, so a flat surface's own half-sphere cancels out;
// AO = 1 - saturate(sum / 4). The PC's sphere offsets are set by its code (not in the shaders): a spread set here,
// turned per 4x4 pixel cell (the blur averages the pattern out).
// Returns (value, counted). A sample with an object far in front of it (d > 1) or off screen is not counted at all: as
// a 0 it took away the slight darkening flat ground gets from its own half-sphere, so the ground along a kart's outline
// came out lighter than the open ground around it - the pale rim between the kart and its shadow (owner, 2026-11-07;
// capture 2175: AO 0.84-0.90 beside the kart, 0.71-0.76 on the open road). The PC's has the same rim, fainter.
vec2 pc_tap(vec3 p, vec3 o, float cs, float sn, float rad) {
    vec3 s = p + vec3(o.x * cs - o.y * sn, o.x * sn + o.y * cs, o.z) * rad;
    vec2 q = touv(s);
    if (q.x < 0.0 || q.x > 1.0 || q.y < 0.0 || q.y > 1.0) { g_dbg_off += 1.0; return vec2(0.0); }
    float d = (s.z - viewz(q)) / rad;
    if (d > 1.0) g_dbg_far += 1.0;
    return d > 1.0 ? vec2(0.0) : vec2(d > 0.0 ? d : 1.5 * d, 1.0);
}
float ambient(vec2 uv, vec3 p) {
    vec2 cell = mod(floor(gl_FragCoord.xy), 4.0);
    float rot = (cell.x * 4.0 + cell.y) * (6.2831853 / 16.0);
    float cs = cos(rot), sn = sin(rot), rad = u_par.x;
    // (Dragon Canyon - owner, 2026-12-15, the canyon cracks: AO image of tap 2728 - the term only near the camera, the canyon walls 60-80
    // units off at 1.00: a fixed world radius covers a pixel or two there. Past 25 units it grows with the distance - its size on screen kept)
    // (... not toward the screen's edges: its samples fell off screen there, the term uneven - owner, 2026-12-15: "some sort of ao bleed at the
    // edges of my screen")
    if (u_aodc > 0.5) rad *= mix(1.0, max(1.0, p.z * u_aorng / 25.0), smoothstep(0.0, 0.1, min(min(uv.x, 1.0 - uv.x), min(uv.y, 1.0 - uv.y))));
    vec2 sum = pc_tap(p, vec3(0.355, 0.312, 0.402), cs, sn, rad) + pc_tap(p, vec3(-0.420, 0.150, 0.330), cs, sn, rad) +
               pc_tap(p, vec3(0.120, -0.510, 0.210), cs, sn, rad) + pc_tap(p, vec3(-0.290, -0.360, -0.480), cs, sn, rad) +
               pc_tap(p, vec3(0.620, -0.180, -0.250), cs, sn, rad) + pc_tap(p, vec3(-0.080, 0.680, -0.310), cs, sn, rad) +
               pc_tap(p, vec3(0.210, 0.430, -0.770), cs, sn, rad) + pc_tap(p, vec3(-0.710, -0.290, 0.510), cs, sn, rad);
    // the PC's sum / 4 of 8 = twice the mean; here the mean of the samples counted
    float ao = sum.y > 0.0 ? 1.0 - clamp(2.0 * sum.x / sum.y, 0.0, 1.0) : 1.0;
    // (... and the PC's other SSAO's output, the 24-sample hemisphere one (NOTES 2026-11-01: mix(tint, white, ao^3)): cubed - creases far
    // deeper than the linear term, which even at full AO strength never darkened the cracks - owner, 2026-12-14 / 15)
    if (u_aodc > 0.5) ao = ao * ao * ao;
    g_dbg_ao = ao;
    return mix(ao, 1.0, smoothstep(u_par.z * 0.6, u_par.z, p.z));
}
#elif defined(AO)
// AO (reimplemented 2026-10-28; owner: "quality is low and the charcoal effect is still visible, typically in lighter
// areas"): an obscurance estimate after McGuire et al., Scalable Ambient Obscurance (2012). Samples on a screen-space
// spiral the size of the world radius; each adds cos(angle to the normal) x a smooth distance falloff instead of a
// hard occluded / not test, so 8 samples give a smooth term. The spiral's rotation is a fixed 4x4 pattern (not a
// random hash per pixel): the depth-aware blur after this pass averages the pattern out, no grain is left.
float ambient(vec2 uv, vec3 p) {
    // normal from the flatter neighbour on each axis (no dark fringe along depth edges)
    vec3 r = viewpos(uv + vec2(u_texel.x, 0.0)) - p, l = p - viewpos(uv - vec2(u_texel.x, 0.0));
    vec3 u = viewpos(uv + vec2(0.0, u_texel.y)) - p, b = p - viewpos(uv - vec2(0.0, u_texel.y));
    vec3 n = normalize(cross(abs(r.z) < abs(l.z) ? r : l, abs(u.z) < abs(b.z) ? u : b));
    if (dot(n, p) > 0.0) n = -n;
    // lightmapped surfaces (the track: its own occlusion is baked) are not occluded by untagged pixels (karts,
    // characters): with a radius of a kart length that left a charcoal halo on the ground around every kart (owner,
    // 2026-10-23); their contact shade is the real-time shadow, or the game's blob shadow with shadows off
    float ra = texture2D(u_scene, uv).a;
    bool lm = u_tagged > 0.5 && ra >= 0.016;
    // ... and where the ground is not lightmapped (untagged like the karts: the converted Seaside Hill road, owner
    // 2026-10-25, the halo again), an untagged occluder more than a quarter radius nearer the camera than the
    // receiver (a kart standing in front of the ground) is skipped too; the kart's own crevices (close in depth) and
    // the contact shade at its wheels stay
    bool open_ground = u_tagged > 0.5 && ra < 0.008;
    vec2 cell = mod(floor(gl_FragCoord.xy), 4.0);
    float rot = (cell.x * 4.0 + cell.y) * (6.2831853 / 16.0) + mod(cell.x + cell.y, 2.0) * 0.19;
    float rad = u_par.x;
    // (Dragon Canyon: the radius grows with the distance past 25 units - its size on screen kept - and not toward the screen's edges; see AO_PC)
    // (x2 the growth - owner, 2026-12-15: "too heavy and doesnt look natural but ... not strong enough to add the layering": AO image 2163 - thin
    // crease lines on the rock, the recesses between its columns untouched at ~7 units of radius)
    if (u_aodc > 0.5) rad *= mix(1.0, max(1.0, p.z * u_aorng / 12.5), smoothstep(0.0, 0.1, min(min(uv.x, 1.0 - uv.x), min(uv.y, 1.0 - uv.y))));
    float r2 = rad * rad;
    vec2 srad = vec2(0.5 * rad / (p.z * u_proj.z), 0.5 * rad / (p.z * u_proj.w));  // world radius in uv
    srad *= min(1.0, 0.12 / max(srad.x, srad.y));  // near the camera: at most 12% of the screen (texture cache)
    float sum = 0.0;
    for (int i = 0; i < AO_SAMPLES; i++) {
        float al = (float(i) + 0.5) / float(AO_SAMPLES);
        float th = al * 6.2831853 * 3.0 + rot;  // three turns
        vec2 quv = uv + vec2(cos(th), sin(th)) * srad * al;
        if (quv.x < 0.0 || quv.x > 1.0 || quv.y < 0.0 || quv.y > 1.0) continue;
        float qa = texture2D(u_scene, quv).a;
        if (lm && qa < 0.008) continue;
        vec3 q = viewpos(quv);
        if (open_ground && qa < 0.008 && p.z - q.z > 0.25 * rad) continue;
        vec3 v = q - p;
        float vv = dot(v, v);
        float f = max(0.0, 1.0 - vv / r2);
        sum += f * f * max(0.0, dot(v, n) - u_par.y) * inversesqrt(vv + 0.0001 * r2);
    }
    float ao = clamp(1.0 - 3.0 * sum / float(AO_SAMPLES), 0.0, 1.0);  // 2 -> 3 (owner 2026-10-28: no visible difference)
    // (the PC hemisphere SSAO's ao^3 - from 25 units out, in full by 60: near the camera the term as it was (the kart 0.12, every near edge black))
    if (u_aodc > 0.5) ao = pow(ao, mix(1.0, 3.0, smoothstep(25.0, 60.0, p.z)));
    g_dbg_ao = ao;
    return mix(ao, 1.0, smoothstep(u_par.z * 0.6, u_par.z, p.z));
}
#endif
)";
// The real-time shadow lookup (the effects pass with SHADOWS; the full-resolution composite, kFsComp FULLSHADOW). The
// host shader defines tag(uv): the scene's alpha tag at uv. Needs u_depth, u_texel.
// Full resolution (owner, 2026-11-18: "the shadow edge issue has been making me believe the game had a low render res look";
// clean with shadows off; the PC and console shadows are clean - the PC looks the shadow map up in each surface's own shader,
// at full resolution): evaluated at half resolution, each value stood for 2 x 2 pixels and the upsampling over edges made
// the stepped bands, black squares and bright rims of 11-03 .. 11-18. The composite now looks it up per pixel at that pixel's
// own depth (LIGHT DEBUG 9 'HALF-RES SHADOWS': the old way).
const char* kShadowLib = R"(
uniform sampler2D u_map0;
uniform sampler2D u_map1;
uniform sampler2D u_dmap0;   // the same cascades with only the casters drawn without a lightmap (karts, props)
uniform sampler2D u_dmap1;
uniform sampler2D u_dfar0;   // the unlit casters' farthest depth (gl_shadows.cpp g_dynfar_tex)
uniform sampler2D u_dfar1;
// static-shadow cache (gl_shadows MaskInputs::st_map): the track meshes' cached maps; the maps above then hold the moving
// casters only. A texel's depth = the nearer of the pair (farthest maps: the farther) - the live map as it was with both
// drawn into it. Without the cache these are the same textures as above.
uniform sampler2D u_smap0;
uniform sampler2D u_smap1;
uniform sampler2D u_sdmap0;
uniform sampler2D u_sdmap1;
uniform sampler2D u_sdfar0;
uniform sampler2D u_sdfar1;
uniform vec4 u_dpar;         // dyn map size, 1/size, 1 = run-time sun lighting (every caster shadows all), 1 = scene texture bound
uniform mat4 u_inv_vp;   // camera clip -> world (S form, used as v * M)
uniform mat4 u_light0;   // world -> light clip, near cascade
uniform mat4 u_light1;   // world -> light clip, far cascade
uniform vec4 u_flip;     // dmr_BufferFlip of the scene
uniform vec4 u_spar;     // depth bias, map size, 1/map size, near tap spacing (texels)
uniform vec2 u_reach;    // HostConfig::shadow_reach in each cascade's depth units (near, far)
uniform vec2 u_sfade;    // shadows faded out by camera distance, from x to y world units (0 0: off) - Dragon Canyon
uniform vec3 u_sbmin[2]; uniform vec3 u_sbmax[2];  // closed PC shadow-only boxes (Samba's moon set): all in shade (min > max: none)
#ifdef FULLSHADOW
// the cells the sun / moon never reaches (gl_shadows dark_cells: the track's own geometry, tools/moonshade.cpp): in shade at any distance
uniform sampler2D u_dkmap;
uniform vec4 u_dkmin;  // grid corner, 1 / cell (0: no map)
uniform vec4 u_dkdim;  // cells x, y, z, slices side by side
bool dark_cell(vec3 p) {
    if (u_dkmin.w <= 0.0) return false;
    vec3 c = floor((p - u_dkmin.xyz) * u_dkmin.w);
    if (any(lessThan(c, vec3(0.0))) || any(greaterThanEqual(c, u_dkdim.xyz))) return false;
    float row = floor(c.y / u_dkdim.w), rows = ceil(u_dkdim.y / u_dkdim.w);
    vec2 t = vec2((c.y - row * u_dkdim.w) * u_dkdim.x + c.x + 0.5, row * u_dkdim.z + c.z + 0.5);
    return texture2D(u_dkmap, t / vec2(u_dkdim.x * u_dkdim.w, u_dkdim.z * rows)).r > 0.5;
}
#endif
uniform vec4 u_zone_a[8];  // shadow-free zones (gl_shadows.cpp kShadowZones): capsule start, radius
uniform vec4 u_zone_b[8];  // capsule end, the share of the shadow taken off inside (1 = shadow-free)
uniform float u_zone_n;
float zone_free(vec3 p) {  // 1 inside a zone, 0 outside, faded over its last 6 units
    float f = 0.0;
    for (int i = 0; i < 8; i++) {
        if (float(i) >= u_zone_n) break;
        vec3 a = u_zone_a[i].xyz, ab = u_zone_b[i].xyz - a;
        float t = clamp(dot(p - a, ab) / max(dot(ab, ab), 1e-4), 0.0, 1.0);
        float d = length(p - (a + ab * t)), r = u_zone_a[i].w;
        f = max(f, (1.0 - smoothstep(r - 6.0, r, d)) * u_zone_b[i].w);
    }
    return f;
}
// Interiors (owner, 2026-10-25: the Starlight hall, Samba Studios' hangars, Dragon Canyon's cave, all of Burning
// Rangers were darkened, muting their lights): a caster more than shadow_reach world units above the receiver
// along the sun (a roof, ceiling, cave top) does not shadow it. The game lights its interiors itself (lightmaps,
// vertex colours, its lights); karts, characters and nearby objects still cast.
// the taps' lattice origin (uv): 0 = the map's own texels; the near cascade's soft lattice puts it where the world origin
// falls in the map (owner, 2026-11-18: "a lot of shimmer, even at sharp; softness makes it worse" - a lattice fixed in the
// map moved over the ground each time the map's box followed the camera; anchored to the world it stays put)
vec2 g_lo = vec2(0.0);
float occ(float o, float z, float lim) { return (o < z && z - o < lim) ? 1.0 : 0.0; }
float dn(sampler2D m, sampler2D ms, vec2 p) { return min(texture2D(m, p).r, texture2D(ms, p).r); }  // nearer of the pair
float df(sampler2D m, sampler2D ms, vec2 p) { return max(texture2D(m, p).r, texture2D(ms, p).r); }  // farther (0 = none)
float tap(sampler2D m, sampler2D ms, vec2 uv, float z, vec2 sz, float lim) {   // bilinear-weighted depth comparison; sz = size, 1/size
    vec2 t = (uv - g_lo) * sz.x - 0.5;
    vec2 f = fract(t);
    vec2 b = g_lo + (floor(t) + 0.5) * sz.y;
    float s00 = occ(dn(m, ms, b), z, lim);
    float s10 = occ(dn(m, ms, b + vec2(sz.y, 0.0)), z, lim);
    float s01 = occ(dn(m, ms, b + vec2(0.0, sz.y)), z, lim);
    float s11 = occ(dn(m, ms, b + vec2(sz.y, sz.y)), z, lim);
    return mix(mix(s00, s10, f.x), mix(s01, s11, f.x), f.y);
}
// tap on one map (owner, 2026-11-27: cut the effects' cost - tap() with the same map twice, as the cached-track lattice, the
// moving casters and the cache-off path call it, read every texel twice: 144 fetches a near-cascade pixel, now 72; same result)
float tap1(sampler2D m, vec2 uv, float z, vec2 sz, float lim) {
    vec2 t = (uv - g_lo) * sz.x - 0.5;
    vec2 f = fract(t);
    vec2 b = g_lo + (floor(t) + 0.5) * sz.y;
    float s00 = occ(texture2D(m, b).r, z, lim);
    float s10 = occ(texture2D(m, b + vec2(sz.y, 0.0)).r, z, lim);
    float s01 = occ(texture2D(m, b + vec2(0.0, sz.y)).r, z, lim);
    float s11 = occ(texture2D(m, b + vec2(sz.y, sz.y)).r, z, lim);
    return mix(mix(s00, s10, f.x), mix(s01, s11, f.x), f.y);
}
// nearest or farthest caster within reach (a kart under something passing high overhead still shadows)
float occf(float o, float z, float lim) { return (o > 0.0 && o < z && z - o < lim) ? 1.0 : 0.0; }  // 0 = no caster
float tapf(sampler2D m, sampler2D ms, vec2 uv, float z, vec2 sz, float lim) {
    vec2 t = (uv - g_lo) * sz.x - 0.5;
    vec2 f = fract(t);
    vec2 b = g_lo + (floor(t) + 0.5) * sz.y;
    float s00 = occf(df(m, ms, b), z, lim);
    float s10 = occf(df(m, ms, b + vec2(sz.y, 0.0)), z, lim);
    float s01 = occf(df(m, ms, b + vec2(0.0, sz.y)), z, lim);
    float s11 = occf(df(m, ms, b + vec2(sz.y, sz.y)), z, lim);
    return mix(mix(s00, s10, f.x), mix(s01, s11, f.x), f.y);
}
// The unlit casters' maps hold no scenery, so a kart or prop behind a wall shadowed the wall's lit face through it
// (Seaside Hill's rolling rocks inside the arch, intro, owner 2026-10-28). An unlit caster counts only where it is the
// first thing the sun meets: no nearer depth in the all-casters map ma (which holds it too) than its own.
float occd(float o, float z, float lim, float f) { return (o < z && z - o < lim && o <= f + 4.0 * u_spar.x) ? 1.0 : 0.0; }
float tapd(sampler2D m, sampler2D ms, sampler2D ma, sampler2D mas, vec2 uv, float z, vec2 sz, float lim) {
    vec2 t = (uv - g_lo) * sz.x - 0.5;
    vec2 f = fract(t);
    vec2 b = g_lo + (floor(t) + 0.5) * sz.y;
    vec2 c10 = b + vec2(sz.y, 0.0), c01 = b + vec2(0.0, sz.y), c11 = b + vec2(sz.y, sz.y);
    float s00 = occd(dn(m, ms, b), z, lim, dn(ma, mas, b));
    float s10 = occd(dn(m, ms, c10), z, lim, dn(ma, mas, c10));
    float s01 = occd(dn(m, ms, c01), z, lim, dn(ma, mas, c01));
    float s11 = occd(dn(m, ms, c11), z, lim, dn(ma, mas, c11));
    return mix(mix(s00, s10, f.x), mix(s01, s11, f.x), f.y);
}
float tap2(sampler2D m, sampler2D ms, sampler2D mf, sampler2D mfs, sampler2D ma, sampler2D mas, vec2 uv, float z, vec2 sz, float lim) {
    if (lim > 100.0) return tapd(m, ms, ma, mas, uv, z, sz, lim);  // no interior rule on this track: the nearest caster decides
    return max(tapd(m, ms, ma, mas, uv, z, sz, lim), tapf(mf, mfs, uv, z, sz, lim));
}
// near cascade PCF taps (spacing u_spar.w texels of the full map = the same world size in both map pairs), far one tap.
// 3 x 3 taps weighted 1-2-1 each way (owner, 2026-11-18: per pixel the shadow edges were "too sharp" - the half-resolution
// blur had softened them; was 2 x 2 equal taps); SHADOW SOFTNESS sets the spacing. The taps' bilinear weights are taken over
// a lattice one spacing wide (szc), not over the map's own texels (owner, 2026-11-18: "3 layers overlapping at different
// opacities" - each tap ramped over one texel, so taps several texels apart left a step each): the ramps meet edge to edge,
// one smooth edge about 3 spacings wide, the same 9 x 4 fetches.
float tw(int i) { return i == 1 ? 0.5 : 0.25; }
vec2 szc() { float sp = max(u_spar.w * u_spar.z, u_spar.z); return vec2(1.0 / sp, sp); }  // lattice size, spacing (uv)
// Moving casters (owner, 2026-11-18: "world shadows no longer shimmer but the shadow cast by my vehicle does": a shadow that
// moves over the world-fixed lattice crosses its widely spaced points, a step at each). With the static-shadow cache the live
// maps hold only what moves (karts, characters, props): those are tapped on the map's own texels (taps 1 texel apart - smooth
// as they move, an edge ~3 texels wide), the cached track on the soft lattice; the shadow is the larger of the two.
// u_cache 0 (cache off: both sets are the same maps): everything on the lattice, as before.
uniform float u_cache;
// The 3 x 3 taps in one (2026-12-24, analysis/gpu_energy_2026-12-24.md): one step apart they share their corners - 36 reads of 16 texels. The weights 1-2-1 by the bilinear ones
// come apart into a row and a column of four: 16 reads, the same sum.
#ifdef PCF_AB
uniform float u_pcfold;  // (the Mac bench: 1 the nine taps)
#endif
float pcf(sampler2D m, vec2 uv, float z, vec2 sz, float lim) {
#ifdef PCF_AB
    if (u_pcfold > 0.5) {
        float sh = 0.0;
        for (int y = 0; y < 3; y++)
            for (int x = 0; x < 3; x++) sh += tw(x) * tw(y) * tap1(m, uv + (vec2(float(x), float(y)) - 1.0) * sz.y, z, sz, lim);
        return sh;
    }
#endif
    vec2 t = (uv - g_lo) * sz.x - 0.5, f = fract(t), b = g_lo + (floor(t) + 0.5) * sz.y;
    vec4 wx = vec4(0.25 - 0.25 * f.x, 0.5 - 0.25 * f.x, 0.25 + 0.25 * f.x, 0.25 * f.x), wy = vec4(0.25 - 0.25 * f.y, 0.5 - 0.25 * f.y, 0.25 + 0.25 * f.y, 0.25 * f.y);
    float sh = 0.0;
    for (int y = 0; y < 4; y++) {
        vec4 o;
        for (int x = 0; x < 4; x++) o[x] = occ(texture2D(m, b + (vec2(float(x), float(y)) - 1.0) * sz.y).r, z, lim);
        sh += wy[y] * dot(wx, o);
    }
    return sh;
}
void anchor(vec2 sp) { g_lo = mod((vec4(0.0, 0.0, 0.0, 1.0) * u_light0).xy * 0.5 + 0.5, vec2(sp)); }
float cascades(vec2 sz, vec3 l0, vec3 l1, float k0, float k1) {
    float sh = 0.0;
    if (k0 > 0.0) {
        float z = l0.z - u_spar.x;
        vec2 lc = szc();
        anchor(lc.yy);
        if (u_cache > 0.5) {
            sh = pcf(u_smap0, l0.xy, z, lc, u_reach.x);
            g_lo = vec2(0.0);
            sh = max(sh, pcf(u_map0, l0.xy, z, sz, u_reach.x));
        } else {
            sh = pcf(u_map0, l0.xy, z, lc, u_reach.x);
        }
    }
    g_lo = vec2(0.0);
    if (k0 < 1.0 && k1 > 0.0) sh = mix(tap(u_map1, u_smap1, l1.xy, l1.z - u_spar.x, sz, u_reach.y) * k1, sh, k0);
    return sh;
}
float cascades_dyn(vec2 sz, vec3 l0, vec3 l1, float k0, float k1) {
    float sh = 0.0;
    if (k0 > 0.0) {
        float z = l0.z - u_spar.x;
        vec2 lc = szc();
        anchor(lc.yy);
        if (u_cache > 0.5) {
            float mv = 0.0;
            for (int y = 0; y < 3; y++)
                for (int x = 0; x < 3; x++)
                    sh += tw(x) * tw(y) * tap2(u_sdmap0, u_sdmap0, u_sdfar0, u_sdfar0, u_map0, u_smap0,
                               l0.xy + (vec2(float(x), float(y)) - 1.0) * lc.y, z, lc, u_reach.x);
            g_lo = vec2(0.0);
            for (int y = 0; y < 3; y++)
                for (int x = 0; x < 3; x++)
                    mv += tw(x) * tw(y) * tap2(u_dmap0, u_dmap0, u_dfar0, u_dfar0, u_map0, u_smap0,
                               l0.xy + (vec2(float(x), float(y)) - 1.0) * sz.y, z, sz, u_reach.x);
            sh = max(sh, mv);
        } else {
            for (int y = 0; y < 3; y++)
                for (int x = 0; x < 3; x++)
                    sh += tw(x) * tw(y) * tap2(u_dmap0, u_sdmap0, u_dfar0, u_sdfar0, u_map0, u_smap0,
                               l0.xy + (vec2(float(x), float(y)) - 1.0) * lc.y, z, lc, u_reach.x);
        }
    }
    g_lo = vec2(0.0);
    if (k0 < 1.0 && k1 > 0.0)
        sh = mix(tap2(u_dmap1, u_sdmap1, u_dfar1, u_sdfar1, u_map1, u_smap1, l1.xy, l1.z - u_spar.x, sz, u_reach.y) * k1, sh, k0);
    return sh;
}
float inside(vec3 l) { vec2 e = min(l.xy, 1.0 - l.xy); return (l.z < 1.0) ? smoothstep(0.0, 0.08, min(e.x, e.y)) : 0.0; }
// The shadow amount 0..1 packed with the cascades' coverage (owner, 2026-10-25: shadows "drawing in" in the
// distance: beyond the far cascade the baked shadows were divided out with no real-time shadow replacing them).
// Fully covered: 0.5 + 0.5 x shadow; otherwise 0.5 x coverage (the cascades' edge band, shadow taken as 0 there).
vec3 wpos(vec2 q, float z) {  // world position of the depth-buffer point at q (z = its depth, 0..1)
    vec4 w = vec4(q * 2.0 - 1.0, z * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    return w.xyz / w.w;
}
vec3 wnb(vec2 q) { return wpos(q, texture2D(u_depth, q).r); }
float shadow(vec2 uv, float d) {
    vec4 wp = vec4(wpos(uv, d), 1.0);
    float edge = 1.0;  // |n . sun| of the surface (1: unknown)
    // Faces turned from the sun (owner, 2026-11-18, recording 23-34-37: "shadows can't fully encompass objects - it goes up to
    // an edge and stops and then continues on the next flat surface", every track): the map test alone leaves a face lit
    // where its own depth is the nearest to the sun, and stair-steps it where it turns edge-on (the map's texels stretched
    // along it). Now: the surface normal from the depth buffer (the shorter difference each way, so not across an outline);
    // the lookup point moved 1.5 map texels along it (no self-shadow specks). (A sun-angle ramp shadowing faces edge-on to
    // the sun went with it: no change on device - the steps were the half-resolution evaluation, see kShadowLib.)
    {
        vec3 px = wnb(uv + vec2(u_texel.x, 0.0)) - wp.xyz, mx = wp.xyz - wnb(uv - vec2(u_texel.x, 0.0));
        vec3 py = wnb(uv + vec2(0.0, u_texel.y)) - wp.xyz, my = wp.xyz - wnb(uv - vec2(0.0, u_texel.y));
        vec3 n = cross(dot(px, px) < dot(mx, mx) ? px : mx, dot(py, py) < dot(my, my) ? py : my);
        if (dot(n, n) > 1e-12) {
            n = normalize(n);
            if (dot(n, wpos(uv, 0.0) - wp.xyz) < 0.0) n = -n;  // towards the camera
            // 1.5 texels of cascade 0, up to 4.5 on faces edge-on to the sun (owner, 2026-12-11, recording 17-38-55 1779-1817: the
            // loop's outer wall crawling with light / dark bands, statues flickering - self-shadow acne where the face is nearly
            // parallel to the sun's rays: the map's texels stretch along it, the fixed offset was too short)
            edge = abs(dot(n, normalize(u_light0[2].xyz)));
            // (world pixels only - owner, 2026-12-11: "his bumper still has it": the offset changes with each triangle's depth normal, so
            // on the karts' low-poly parts it shaded triangle by triangle)
            float g = u_aodc > 0.5 && tag(uv) >= 0.016 ? 1.0 - edge : 0.0;  // (Dragon Canyon only since 2026-12-16 - the other tracks as approved 2026-12-09)
            wp.xyz += n * ((3.0 + 6.0 * g * g) / (length(u_light0[0].xyz) * u_spar.y));
        }
    }
    vec3 l0 = (wp * u_light0).xyz * 0.5 + 0.5;
    vec3 l1 = (wp * u_light1).xyz * 0.5 + 0.5;
    float k0 = inside(l0), k1 = inside(l1);
    // inside a shadow-free zone: fully sunlit, no shadow at all (as LIGHT DEBUG 'NO SHADOWS'; owner, 2026-11-13: Samba
    // Studios' Wild West set is a studio lit from above) - faded in over the zone's last 6 units
    // (0.5 = covered, shadow amount 0: 1.0 is FULL shadow - the first try of this blacked the town out, owner 2026-11-13)
    float zf = zone_free(wp.xyz);
    if (zf > 0.999) return 0.5;
    // inside a closed PC shadow-only box: in its shade at any distance (owner, 2026-12-18, Samba Studios' moon set: the planets "lit faintly
    // and once i get closer shadow overtakes them", "bright moon ground in the distance while our shadow draws in"; PC 70295: the set evenly
    // in shade - its shadowcaster box e7e7ec37 encloses it; ours only within the cascades)
    for (int i = 0; i < 2; ++i)
        if (all(greaterThanEqual(wp.xyz, u_sbmin[i])) && all(lessThanEqual(wp.xyz, u_sbmax[i]))) return 1.0;
#ifdef FULLSHADOW
    // (owner, 2026-12-23, Adder's Lair: "As shadows draw it dims the lighting of the cave/magma" - moonlit beyond the fade's 240 units, shaded as the
    // kart came near)
    if (dark_cell(wp.xyz)) return 1.0;
#endif
    // (a fade by camera distance, 280-380, and a 0.2 far edge fade were tried 2026-11-24 for the moon set's distant pops and
    // withdrawn: owner's recording 23-30-38 - in the roofed hangars the distant carpet lit, darkening as the kart came near)
    float cov = max(k0, k1);
    // (Dragon Canyon - owner, 2026-12-15: "shadows pop in a lot ... can we have shadows 'draw' in at a distance like most games do instead of
    // popping in whole sections?": the far box moves in steps (~40 units), a band switching on at its edge; a fade by the camera's distance
    // moves with the camera instead. Off elsewhere - the 2026-11-24 try darkened Samba Studios' roofed floors as the kart came near)
    if (u_sfade.y > 0.0) cov *= 1.0 - smoothstep(u_sfade.x, u_sfade.y, length(wp.xyz - wpos(uv, 0.0)));
    if (cov < 0.999) return mix(0.5 * cov, 0.5, zf);
    // (objects beyond the near cascade / 18-30 units took no cast shadow, 2026-11-20 - withdrawn the same day: owner, "the stems
    // have no shadows until I'm passing them, defeating the purpose"; the flicker they hid was the foliage's sway, now replayed
    // in the shadow pass, gl_shadows.cpp kVsAlpha)
    float sh = (u_dpar.w > 0.5 && u_dpar.z < 0.5 && tag(uv) >= 0.016)
        ? cascades_dyn(u_dpar.xy, l0, l1, k0, k1)
        : cascades(u_spar.yz, l0, l1, k0, k1);
    // faces nearly edge-on to the sun fully shaded (owner, 2026-12-11, app 010318: "flicker still happens" with the longer offset - the
    // loop's outer wall and the statues: the map's lattice moves with the camera, so the acne bands crawl; such a face takes a sliver
    // of sun at most, so it is shaded steadily instead)
    // (removed 2026-12-11, app 023327 - owner: "Sonic lighting still triangles", "a different type of flicker" since app 014648: the depth-buffer
    // normal is per triangle on the racers' meshes and noisy in the distance, so the shading switched per triangle / per frame)
    // sh = max(sh, 1.0 - smoothstep(0.08, 0.25, edge));
    return mix(0.5 + 0.5 * sh, 0.5, zf);
}
)";
// SHADOWS OFF on a track with dark cells: kShadowLib's stand-in for the composite - the baked cells alone, blended between the 8 nearest
const char* kDarkLib = R"(
uniform mat4 u_inv_vp;
uniform vec4 u_flip;
uniform sampler2D u_dkmap;
uniform vec4 u_dkmin;  // grid corner, 1 / cell (0: no map)
uniform vec4 u_dkdim;  // cells x, y, z, slices side by side
float dk(vec3 c) {
    c = clamp(c, vec3(0.0), u_dkdim.xyz - 1.0);
    float row = floor(c.y / u_dkdim.w), rows = ceil(u_dkdim.y / u_dkdim.w);
    vec2 t = vec2((c.y - row * u_dkdim.w) * u_dkdim.x + c.x + 0.5, row * u_dkdim.z + c.z + 0.5);
    return texture2D(u_dkmap, t / vec2(u_dkdim.x * u_dkdim.w, u_dkdim.z * rows)).r;
}
vec3 wpos(vec2 q, float z) {
    vec4 w = vec4(q * 2.0 - 1.0, z * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    return w.xyz / w.w;
}
vec3 wnb(vec2 q) { return wpos(q, texture2D(u_depth, q).r); }
float shadow(vec2 uv, float d) {
    if (u_dkmin.w <= 0.0) return 0.5;
    vec3 g = (wpos(uv, d) - u_dkmin.xyz) * u_dkmin.w - 0.5;
    if (any(lessThan(g, vec3(-0.5))) || any(greaterThan(g, u_dkdim.xyz - 0.5))) return 0.5;
    vec3 b = floor(g), f = g - b;
    vec2 e = vec2(1.0, 0.0);
    float lo = mix(mix(dk(b), dk(b + e.xyy), f.x), mix(dk(b + e.yyx), dk(b + e.xyx), f.x), f.z);
    float hi = mix(mix(dk(b + e.yxy), dk(b + e.xxy), f.x), mix(dk(b + e.yxx), dk(b + e.xxx), f.x), f.z);
    return 0.5 + 0.5 * smoothstep(0.45, 0.9, mix(lo, hi, f.y));
}
)";
const char* kFsEffectsMain = R"(
void main() {
    vec2 uv = (floor(v_uv / u_texel) + 0.5) * u_texel;  // depth texel centre (this pass may be lower resolution)
    float d = texture2D(u_depth, uv).r;
    if (d >= 0.999999) {  // sky: no AO, far, no shadow
#if defined(AO_PCX) && !defined(SHADOWS)
        gl_FragColor = vec4(1.0);
#else
        gl_FragColor = vec4(1.0, 1.0, 1.0, 0.0);
#endif
        return;
    }
    vec3 p = viewpos(uv);
    float ao = 1.0, sh = 0.0;
#ifdef AO
    ao = ambient(uv, p);
    if (u_contact > 0.0) {
        float cn = contact(uv, p);
#if defined(AO_PCX) && !defined(SHADOWS)
        sh = cn;  // (the PC's AO takes the track's tint, some of them bright blue; our shade under the karts its own: carried apart, in alpha)
#else
        ao *= cn;
#endif
    }
#if defined(AO_PCX) && !defined(SHADOWS)
    else sh = 1.0;
#endif
#endif
#ifdef SHADOWS
    sh = shadow(uv, d);
#endif
#ifdef AO
    if (u_aodbg > 0.5) { gl_FragColor = vec4(g_dbg_ao, clamp(p.z / 500.0, 0.0, 1.0), (8.0 - g_dbg_off - g_dbg_far) / 8.0, g_dbg_far / 8.0); return; }
#endif
    float dn = clamp(p.z * u_par.w, 0.0, 1.0);
    gl_FragColor = vec4(ao, floor(dn * 255.0) / 255.0, fract(dn * 255.0), sh);
}
)";

// separable depth-aware blur (9 taps) of AO (r) and shadow (a). The second pass (FINAL) also turns them into the
// scene multiplier m: AO strength/power, then the real-time shadow combined with the baked one of lightmapped pixels
// (alpha of the scene texture = lightmap sample, see gl_shadows.cpp patch_fragment_source):
//   real-time shadow: min(1, (1 - strength) / baked) (never darker than both); real-time sun: 1 / max(baked, z)
//   (the baked shadow divided out, at most 1/z); no lightmap (karts, characters): 1 - strength * shadow.
// Output m / 2 (the composite blends rgb = 2 * src * dst, so m can brighten up to 2x).
const char* kFsBlur = R"(
precision highp float;
#define OBJ_SHADE_FLOOR 0.6
#define OBJ_AO_FLOOR 0.85
uniform float u_sep;  // FINAL: 1 = the old separable blur's vertical pass (LIGHT DEBUG 8 OLD BLUR)
uniform sampler2D u_ao;
uniform vec2 u_step;
varying vec2 v_uv;
float dep(vec4 s) { return s.g + s.b / 255.0; }
#ifdef FINAL
uniform vec4 u_mode;   // AO strength, AO power, shadow strength, 1 = scene texture bound
uniform float u_view;  // 1: AO term only (no shadows)
uniform vec4 u_bake;   // HostConfig::shadow_baked: full-sun sample, -, lowest baked level divided out, replace amount
uniform float u_brsh;  // Burning Rangers: x the rest of the light in a cast shadow (gles_host kBrShadowDark; 1 elsewhere)
uniform float u_shfloor;  // the least a cast shadow leaves (Dragon Canyon: the PC frame's shade / sun 4-5 %; 0 elsewhere)
uniform vec3 u_sunlit;  // x 1: run-time sun lighting (gl_shadows.h MaskInputs::sunlit): alpha = the pixel's sun share; y: kart shadow scale; z: HostConfig::shadow_ambient
uniform vec2 u_full;   // 1 / scene size
uniform sampler2D u_scene;
uniform float u_box;   // 1: the PC's SSAO - its 3 x 3 box, no depth test
uniform float u_fr;    // 1: shadows looked up in the composite at full resolution - AO ^ power only, here
#endif
void main() {
    vec4 c = texture2D(u_ao, v_uv);
    float dc = dep(c), ws = 1.0;
    vec2 sum = c.ra;
#ifdef FINAL
  if (u_box > 0.5) {
    for (int j = -1; j <= 1; j++)
        for (int i = -1; i <= 1; i++)
            if (i != 0 || j != 0) sum += texture2D(u_ao, v_uv + u_step * vec2(float(i), float(j))).ra, ws += 1.0;
  } else if (u_sep > 0.5) {  // LIGHT DEBUG 8 OLD BLUR (owner, 2026-11-18: edge zig-zags in the shadows - A/B against the 2D pass):
    // the vertical 9-tap pass of the old separable blur, after the horizontal one (u_step: 0, 1 / height)
    for (int i = -4; i <= 4; i++) {
        if (i == 0) continue;
        vec4 s = texture2D(u_ao, v_uv + u_step * float(i));
        float w = exp(-float(i * i) / 12.0) * max(0.0, 1.0 - abs(dep(s) - dc) / (dc * 0.05 + 0.0005));
        sum += s.ra * w;
        ws += w;
    }
  } else {
    // one 2D pass (owner, 2026-11-16: the effects' cost - the horizontal + vertical passes measured 0.4-1.0 ms each at
    // 304 x 208, mostly per-pass overhead): the same Gaussian (e^-r2/12) and depth test over the disc of radius 4 texels,
    // 49 taps - every phase of the AO's 4 x 4 rotation pattern, as the two 9-tap passes covered. u_step = 1 / size.
    for (int j = -4; j <= 4; j++) {
        for (int i = -4; i <= 4; i++) {
            if ((i == 0 && j == 0) || i * i + j * j > 16) continue;
            vec4 s = texture2D(u_ao, v_uv + u_step * vec2(float(i), float(j)));
            float w = exp(-float(i * i + j * j) / 12.0) * max(0.0, 1.0 - abs(dep(s) - dc) / (dc * 0.05 + 0.0005));
            sum += s.ra * w;
            ws += w;
        }
    }
  }
#else
    for (int i = -4; i <= 4; i++) {
        if (i == 0) continue;
        vec4 s = texture2D(u_ao, v_uv + u_step * float(i));
        float w = exp(-float(i * i) / 12.0) * max(0.0, 1.0 - abs(dep(s) - dc) / (dc * 0.05 + 0.0005));
        sum += s.ra * w;
        ws += w;
    }
#endif
    sum /= ws;
#ifdef FINAL
    if (u_fr > 0.5) {
        gl_FragColor = vec4(u_box > 0.5 ? 0.5 * clamp(pow(sum.y, u_mode.y), 0.0, 1.0) : 0.5, c.g, c.b, clamp(pow(sum.x, u_mode.y), 0.0, 1.0));  // (r with the PC's AO: the contact shade / 2)
        return;
    }
    // The scene's tag at the pixel this texel's depth comes from (kFsEffects). Read between pixels, it averaged a kart's tag
    // (0..2 / 255) with the ground's: on the ground side of the edge that could land on 3 / 255, "emissive, not shaded", a pale
    // line one scene pixel wide round the kart (owner, 2026-11-03).
    vec2 suv = (floor(v_uv / u_full) + 0.5) * u_full;
    // sum.y: shadow packed with the cascade coverage (see shadow() in kFsEffects)
    float cov = min(1.0, sum.y * 2.0), sh = max(0.0, sum.y * 2.0 - 1.0), k = u_mode.z, msh = 1.0 - k * sh;
    // AO darkens the indirect light only: half where the sun reaches (with real-time shadows), and 60% on lightmapped
    // receivers, whose bake already holds their occlusion (both read as charcoal on bright surfaces, owner 2026-10-28)
    // (0.5 / 0.6 at first: with the phone's 75% that left ~22% on a sunny road, no visible difference: 0.75 / 0.85)
    float aok = u_mode.x * mix(1.0, mix(0.75, 1.0, sh), cov * step(0.001, k));
    if (u_mode.w > 0.5 && texture2D(u_scene, suv).a >= 0.016) aok *= 0.85;
    float m = mix(1.0, pow(sum.x, u_mode.y), aok);
    if (u_view > 0.5) {  // Show AO only (Diagnostics): the AO term alone, as applied
        gl_FragColor = vec4(clamp(m * 0.5, 0.0, 1.0), c.g, c.b, 1.0);  // (the AO term itself, untinted)
        return;
    }
    if (u_mode.w > 0.5 && u_sunlit.x > 0.5) {
        // run-time sun lighting (the PC build's way): the shadow takes away the sun's share of the pixel's light, its
        // ambient stays; emissive pixels (3/255) and those without a tag (karts: below) as usual
        float a = texture2D(u_scene, suv).a;
        if (a > 0.008 && a < 0.016) {
            m = 1.0;
            msh = 1.0;
        } else if (a >= 0.016) {
            // what stays in a cast shadow: the ambient x z, on pixels the sun reaches at all (those it never reaches
            // have no shadow edge to show and keep their ambient: interiors, walls facing away)
            float s = clamp((a - 0.02) / 0.98, 0.0, 1.0);
            float rem = max((1.0 - s) * mix(1.0, u_sunlit.z, smoothstep(0.0, 0.3, s)) * u_brsh, u_shfloor);
            msh = mix(1.0, mix(1.0, rem, sh), cov);
        } else {  // objects (karts, characters): alpha 0 / 1 / 2 of 255 = their probe bright / dim / dark
            msh = 1.0 - k * u_sunlit.y * (a < 0.002 ? 1.0 : (a < 0.006 ? 0.5 : 0.0)) * sh;
        }
    } else if (u_mode.w > 0.5 && u_bake.x > 0.0) {
        float a = texture2D(u_scene, suv).a;
        if (a > 0.008 && a < 0.016) {  // emissive (3/255, gl_shadows.cpp): a light source, not shaded
            m = 1.0;
            msh = 1.0;
        } else if (a >= 0.016) {
            float b = clamp((a - 0.02) / 0.98 / u_bake.x, 0.0, 1.0);
            float lit = mix(1.0, 1.0 / max(b, u_bake.z), u_bake.w);
            float shade = min(1.0, (1.0 - k) / max(b, 0.05));
            msh = mix(1.0, mix(lit, shade, sh), cov);  // beyond the cascades: the baked lighting as it is
            // next to a kart/character: no brightening (this result is upsampled over its edge)
            vec2 o = u_full * 1.5;
            float an = min(min(texture2D(u_scene, v_uv + vec2(o.x, 0.0)).a, texture2D(u_scene, v_uv - vec2(o.x, 0.0)).a),
                           min(texture2D(u_scene, v_uv + vec2(0.0, o.y)).a, texture2D(u_scene, v_uv - vec2(0.0, o.y)).a));
            if (an < 0.01) msh = min(msh, 1.0);
        }
    }
    // characters and karts (object tags 0..2 / 255) never near black in shade (owner, 2026-11-28: "characters in shade get
    // too near black. Can we raise this?"): the shadow takes at most 40 %, the AO at most 15 %
    if (u_mode.w > 0.5 && texture2D(u_scene, suv).a < 0.008) { msh = max(msh, OBJ_SHADE_FLOOR); m = max(m, OBJ_AO_FLOOR); }
    // the shadows' multiplier / 2 in r (with this texel's depth in g / b for the upsampling) and the AO's in a: the
    // composite tints the AO (the PC's mix(tint, white, ao); owner, 2026-11-01)
    gl_FragColor = vec4(clamp(msh * 0.5, 0.0, 1.0), c.g, c.b, clamp(m, 0.0, 1.0));
#else
    gl_FragColor = vec4(sum.x, c.g, c.b, sum.y);
#endif
}
)";

// The AO's own history (owner, 2026-12-27: "AO has a lot of shimmering" with FXAA): AMBIENT OCCLUSION LOW reads one depth pixel of each 4 x 4
// (HIGH of each 2 x 2), another one as the camera moves; the TAA hid that, FXAA has no history. Here the finished AO term is blended with the
// last frames', reprojected through the depth; the four history texels each count by how well their distance fits this point's, and the result stays
// within what the 3 x 3 texels around hold now (a little wider), so nothing trails behind a kart. Only without a temporal ANTI ALIASING mode.
const char* kFsAoHist = R"(
precision highp float;
uniform sampler2D u_ao, u_hist, u_depth;
uniform mat4 u_inv_vp, u_prev_vp;
uniform vec4 u_flip;
uniform vec4 u_size;    // this buffer's size, 1 / size
uniform vec4 u_ht;      // 1 / scene size, 1 / depth range, new share a frame
uniform vec4 u_racer[10];  // the racers' positions, w 1: there
uniform float u_hmode;  // 1: the AO only view (the term in r)
varying vec2 v_uv;
float dep(vec4 s) { return s.g + s.b / 255.0; }
float term(vec4 s) { return mix(s.a, s.r, u_hmode); }
void main() {
    vec4 c = texture2D(u_ao, v_uv);
    gl_FragColor = c;
    vec2 suv = (floor(v_uv / u_ht.xy) + 0.5) * u_ht.xy;  // the depth pixel this texel was made from (kFsEffects)
    float d = texture2D(u_depth, suv).r;
    if (d >= 0.999999) return;
    vec4 w = vec4(suv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    vec4 p = vec4(w.xyz / w.w, 1.0) * u_prev_vp;
    if (p.w <= 0.0) return;
    vec2 puv = (p.xy * u_flip.xy / p.w) * 0.5 + 0.5 + (v_uv - suv);
    if (puv.x < 0.0 || puv.y < 0.0 || puv.x > 1.0 || puv.y > 1.0) return;
    float x = term(c), lo = x, hi = x, pd = p.w * u_ht.z;
    for (int j = -1; j <= 1; j++)
        for (int i = -1; i <= 1; i++) {
            float n = term(texture2D(u_ao, v_uv + vec2(float(i), float(j)) * u_size.zw));
            lo = min(lo, n); hi = max(hi, n);
        }
    vec2 t = puv * u_size.xy - 0.5, f = fract(t), b = (floor(t) + 0.5) * u_size.zw;
    float h = 0.0, ws = 0.0;
    for (int j = 0; j <= 1; j++)
        for (int i = 0; i <= 1; i++) {
            vec2 o = vec2(float(i), float(j));
            vec4 q = texture2D(u_hist, b + o * u_size.zw);
            vec2 g = mix(1.0 - f, f, o);
            float k = g.x * g.y * max(0.0, 1.0 - abs(dep(q) - pd) / (pd * 0.1 + 0.0002));
            h += term(q) * k; ws += k;
        }
    if (ws < 0.02) return;
    // the racers move on their own, and the contact shade on the ground under them with them: this frame's alone there (with a history it was thinned
    // out by the open ground's)
    float a = u_ht.w;
    vec3 wp = w.xyz / w.w;
    for (int i = 0; i < 10; i++) a = max(a, u_racer[i].w * (1.0 - smoothstep(3.0, 4.5, distance(wp, u_racer[i].xyz))));
    float v = mix(clamp(h / ws, lo - 0.03, hi + 0.03), x, a);
    if (u_hmode > 0.5) gl_FragColor.r = v; else gl_FragColor.a = v;
}
)";
U g_aoh_prog = 0, g_aoh_tex[2] = {0, 0}, g_aoh_fb[2] = {0, 0};
I g_aoh_w = 0, g_aoh_h = 0;
int g_aoh_cur = 0;
bool g_aoh_ok = false, g_aoh_failed = false;
uint64_t g_aoh_frame = 0;  // the history's frame: older than the last one = not used
std::array<float, 16> g_aoh_vp{};

// composite: rgb = 2 * m/2 * scene (blend DST_COLOR, SRC_COLOR; alpha kept); debug (AO term only): u_scale 2, no blend.
// Depth-aware upsampling: of the four half-resolution texels around this pixel, those at another depth (the sky
// behind a hill, the hill behind a wall) get no weight, so silhouettes do not take the background's value (bright
// dashed rims seen on device). Needs the full-resolution depth: the scene framebuffer's depth is detached meanwhile.
// the sky light's colour in the shade (luminance 0.3 / 0.59 / 0.11 = 1: no darker, only cooler)
constexpr float kShadeSky[3] = {0.86f, 1.0f, 1.24f};
// the object mask for kFsComp: 1 where the scene's alpha tag says object (0..2 / 255, gl_shadows), full resolution
const char* kFsObjMask = R"(
precision highp float;
uniform sampler2D u_scene;
varying vec2 v_uv;
void main() {  // g: the tag itself (kFsComp FULLSHADOW reads it here: the composite draws into the scene texture)
    float a = texture2D(u_scene, v_uv).a;
    // (b: the 5/255 tag itself, told apart here at the scene's precision - this mask is 8-bit, where a surface's sun share 0 (0.0200) and
    // the tag (0.0196) are the same value: owner, 2026-12-14, the borders - [stagedump] 3956 / 1991: the outline appears in the shadow composite)
    gl_FragColor = vec4(a < 2.5 / 255.0 ? 1.0 : 0.0, a, abs(a - 5.0 / 255.0) < 0.0002 ? 1.0 : 0.0, 1.0);
}
)";
U g_prog_objmask = 0, g_objmask_tex = 0, g_objmask_fb = 0;
int g_objmask_w = 0, g_objmask_h = 0;
const char* kFsCompHead = R"(
precision highp float;
uniform float u_aodc;  // (kShadowLib's edge-on offset switch - declared here too: without it this program failed to link since 2026-12-16's reset build)
uniform sampler2D u_ao;     // r = m/2, g/b = linear depth of that texel (16 bit)
uniform sampler2D u_depth;  // full-resolution scene depth
uniform vec4 u_proj;        // k, c, 1/depth range, -
uniform vec4 u_half;        // half-resolution size, 1/size
uniform float u_scale;
uniform vec3 u_tint;  // the AO's colour where fully occluded (the PC's g_fSSAOTintColour; black = plain darkening)
uniform float u_aox;  // 1: the PC's SSAO (AO_PCX): scene x mix(tint, 1, ao^2) on everything, in linear light
uniform vec3 u_ctint;  // ... and the contact shade's own darkest colour (u_ao's r then holds that shade / 2)
uniform vec4 u_shade; // sky light in the shade: colour (luminance 1), amount (HostConfig::shade_tint)
// object-aware (owner, 2026-11-16: the pale rim round the car in shadow stayed - a car and the ground under its edge are at
// one depth): u_obj = 1 on object pixels (karts, racers, props: the scene's alpha tags), full resolution; a texel whose own
// pixel (as the combine pass reads it: its centre's full-resolution pixel) is the other kind gets almost no weight
uniform sampler2D u_obj;
uniform vec3 u_objp;  // 1 / scene size, on
uniform float u_edge;  // 1: the edge median (LIGHT DEBUG 7 NO EDGE FIX: 0)
varying vec2 v_uv;
float dep(vec4 s) { return s.g + s.b / 255.0; }
float same(vec2 tc, float own) {
    if (u_objp.z < 0.5) return 1.0;
    float o = texture2D(u_obj, (floor(tc / u_objp.xy) + 0.5) * u_objp.xy).r;
    return mix(0.001, 1.0, 1.0 - abs(o - own));
}
#ifdef FULLSHADOW
// the shadow lookup and the shadow / AO combine of kFsBlur FINAL, per pixel (u_ao's a then holds AO ^ power, r unused)
uniform vec2 u_texel;  // 1 / scene size
uniform vec4 u_mode;   // AO strength, AO power, shadow strength, 1 = tags available
uniform vec4 u_bake;
uniform float u_brsh;
uniform float u_shfloor;
uniform float u_slope;  // (SHADOW SLOPE test switch: 1 the depth-slope share, 0 one 0.7)
uniform vec3 u_sundir;  // toward the sun (world) - the GI world surfaces' share from their facing
uniform vec3 u_sunlit;
float tag(vec2 q) { return texture2D(u_obj, q).g; }
float tagk(vec2 q) { return texture2D(u_obj, q).b; }  // 1: the 5/255 tag (kFsObjMask)
#endif
)";
const char* kFsCompMain = R"(
void main() {
    float d = texture2D(u_depth, v_uv).r;
    float m = 0.5, ao = 1.0;
#ifndef NOAO
    // (NOAO: AO off with the shadows per pixel - the half-res AO / shadow buffer would be overwritten below, not read: its pass, blur and
    // this upsampling skipped - owner, 2026-12-11, performance: ~1.5-2 ms GPU)
    float own = u_objp.z > 0.5 ? texture2D(u_obj, v_uv).r : 0.0;
    float dn = d >= 0.999999 ? 1.0 : clamp(u_proj.y / (d * 2.0 - 1.0 - u_proj.x) * u_proj.z, 0.0, 1.0);
    vec2 t = v_uv * u_half.xy - 0.5;
    vec2 f = fract(t);
    vec2 b = (floor(t) + 0.5) * u_half.zw;
    vec4 s00 = texture2D(u_ao, b);
    vec4 s10 = texture2D(u_ao, b + vec2(u_half.z, 0.0));
    vec4 s01 = texture2D(u_ao, b + vec2(0.0, u_half.w));
    vec4 s11 = texture2D(u_ao, b + u_half.zw);
    // The nearest depth wins, 1 / difference^2: the old linear tolerance (5% + 0.002 of the range) took a car and the ground
    // it stands on as one surface, and a pixel with no matching texel took the four as they were: ground beside the car
    // kept the car's unshadowed value, a pale rim 2 scene pixels wide, wider on screen at lower render scales (owner, 2026-11-03).
    float eps = dn * 0.01 + 0.0002;
    vec4 w = max(vec4((1.0 - f.x) * (1.0 - f.y), f.x * (1.0 - f.y), (1.0 - f.x) * f.y, f.x * f.y), vec4(0.01));
    vec4 dd = abs(vec4(dep(s00), dep(s10), dep(s01), dep(s11)) - dn);
    if (min(min(dd.x, dd.y), min(dd.z, dd.w)) > eps * 2.0) {
        // none of the four is at this pixel's depth: the 4 x 4 around it (edge pixels only)
        float ws = 0.0;
        m = 0.0;
        ao = 0.0;
        for (int j = -1; j <= 2; j++) {
            for (int i = -1; i <= 2; i++) {
                vec2 tc = b + vec2(float(i), float(j)) * u_half.zw;
                vec4 s = texture2D(u_ao, tc);
                float e = abs(dep(s) - dn) + eps;
                float k = same(tc, own) / (e * e);
                m += s.r * k;
                ao += s.a * k;
                ws += k;
            }
        }
        m /= ws;
        ao /= ws;
    } else {
        vec4 e = dd + vec4(eps);
        vec4 sk = vec4(same(b, own), same(b + vec2(u_half.z, 0.0), own), same(b + vec2(0.0, u_half.w), own), same(b + u_half.zw, own));
        vec4 wd = w / (e * e) * sk;
        float ws = dot(wd, vec4(1.0));
        m = dot(wd, vec4(s00.r, s10.r, s01.r, s11.r)) / ws;
        ao = dot(wd, vec4(s00.a, s10.a, s01.a, s11.a)) / ws;
        // corners (owner, 2026-11-17: bright lines along shadowed corners on every track - Ocean View, Dragon Canyon): a wall
        // and the floor meet at one depth, so the depth weights cannot tell them apart and a shadowed floor pixel at the
        // corner took the lit wall's value. Where the same-kind samples at this depth disagree (an edge), lean toward the
        // darkest of them: the shadow reaches into the corner (its lit side ~1 texel darker instead of a bright line)
        // (second pass, owner 2026-11-17 recording 23-19-39: "little black squares or triangles running along edges" on every
        // track - leaning to the darkest pulled a darker texel of the surface behind a beam / stalactite edge in, a
        // half-res block at a time. Now the median of the same-kind texels at this depth (3 or 4 of them): a lone dark or
        // bright texel is dropped - no black blocks, no bright rims; a real shadow edge takes the middle step)
        vec4 ok = step(dd, vec4(eps * 2.0)) * step(0.5, sk);
        float nok = dot(ok, vec4(1.0));
        if (nok >= 3.0 && u_edge > 0.5) {
            vec4 sr = vec4(s00.r, s10.r, s01.r, s11.r);
            vec4 lo = mix(vec4(9.0), sr, ok), hi = mix(vec4(-9.0), sr, ok);
            float mn = min(min(lo.x, lo.y), min(lo.z, lo.w)), mx = max(max(hi.x, hi.y), max(hi.z, hi.w));
            float sum = dot(sr * ok, vec4(1.0));
            float med = nok > 3.5 ? (sum - mn - mx) * 0.5 : sum - mn - mx;  // 4: mean of the middle two; 3: the middle one
            if (mx - mn > 0.05) m = med;
        }
    }
#endif
    float cn = 1.0;
    if (u_aox > 0.5) cn = clamp(m * 2.0, 0.0, 1.0), m = 0.5;
#ifdef FULLSHADOW
    {
        float cov = 0.0, sh = 0.0;
        if (d < 0.999999) {
            float pk = shadow(v_uv, d);
            cov = min(1.0, pk * 2.0);
            sh = max(0.0, pk * 2.0 - 1.0);
        }
        float a = tag(v_uv), k = u_mode.z, msh = 1.0 - k * sh;
        float aok = u_mode.x * mix(1.0, mix(0.75, 1.0, sh), cov * step(0.001, k));
        if (u_mode.w > 0.5 && a >= 0.016) aok *= 0.85;
        float mm = mix(1.0, ao, aok);
        if (u_mode.w > 0.5 && u_sunlit.x > 0.5) {
            if (a > 0.008 && a < 0.016) {
                mm = 1.0;
                msh = 1.0;
            } else if (a >= 0.016) {
                float s = clamp((a - 0.02) / 0.98, 0.0, 1.0);
                // (5/255: the PC GI world's vertex-lit surfaces - their sun share from the surface's facing, the normal from the depth of
                // the neighbouring pixels: K N.L / (K N.L + 1), K 2.78 = 0.7 on flat ground (the PC's shade / sun ~30 %, frame 22365);
                // a wall facing away keeps its ambient - owner, 2026-12-13: "intro castle shaded areas are too dark" with one 0.7 a draw)
                // (only the 5/255 tag itself, 0.0196: a surface's own share of 0 - 0.02, a wall facing away from the sun - fell in here too
                // (< 0.0216) and took a share from the depth slope, wrong at object outlines: owner, 2026-12-14, "a sort of shadow border")
                bool tag5 = tagk(v_uv) > 0.5;
                if (tag5 && u_slope < 0.5) s = 0.7;
                else if (tag5) {
                    // (each axis the shorter one-sided difference over 4 pixels, as the shadow lookup does: not across an object's outline)
                    vec3 p0 = wnb(v_uv);
                    vec3 pxa = wnb(v_uv + vec2(4.0 * u_texel.x, 0.0)) - p0, pxb = p0 - wnb(v_uv - vec2(4.0 * u_texel.x, 0.0));
                    vec3 pya = wnb(v_uv + vec2(0.0, 4.0 * u_texel.y)) - p0, pyb = p0 - wnb(v_uv - vec2(0.0, 4.0 * u_texel.y));
                    vec4 l2 = vec4(dot(pxa, pxa), dot(pxb, pxb), dot(pya, pya), dot(pyb, pyb));
                    // (a side past the picture's edge reads the edge pixel's depth again, a wrong slope: the last row lost its shadow, the speed blur
                    // smeared it up - owner, 2026-12-29: "whats up with the strip at the bottom of the shots")
                    vec4 off = 1e9 * vec4(step(1.0, v_uv.x + 4.0 * u_texel.x), step(v_uv.x - 4.0 * u_texel.x, 0.0), step(1.0, v_uv.y + 4.0 * u_texel.y), step(v_uv.y - 4.0 * u_texel.y, 0.0));
                    // (the side that runs straight - its near pixel, 1 away, in line with the one 4 away: where the 4th pixel up is a tyre's last row, that
                    // difference was the shorter one, the ground there taken for a wall turned from the sun and its shadow left out, a white dash - owner,
                    // 2026-12-25: "white is visible below these karts' tires in shade". Read only where the surface bends between the two sides)
                    vec3 bx = pxa - pxb, by = pya - pyb;
                    if (dot(bx, bx) > 0.02 * min(l2.x, l2.y) || dot(by, by) > 0.02 * min(l2.z, l2.w)) {
                        vec3 xa = 4.0 * (wnb(v_uv + vec2(u_texel.x, 0.0)) - p0) - pxa, xb = 4.0 * (p0 - wnb(v_uv - vec2(u_texel.x, 0.0))) - pxb;
                        vec3 ya = 4.0 * (wnb(v_uv + vec2(0.0, u_texel.y)) - p0) - pya, yb = 4.0 * (p0 - wnb(v_uv - vec2(0.0, u_texel.y))) - pyb;
                        l2 += 50.0 * vec4(dot(xa, xa), dot(xb, xb), dot(ya, ya), dot(yb, yb));
                    }
                    l2 += off;
                    vec3 px = l2.x < l2.y ? pxa : pxb, py = l2.z < l2.w ? pya : pyb;
                    vec3 nn = cross(px, py);  // (over +-4 pixels: the facets of one triangle no longer each their own shade)
                    float nl = 0.0;
                    if (dot(nn, nn) > 1e-12) {
                        nn = normalize(nn);
                        vec3 cam = wpos(v_uv, 0.0);
                        if (dot(nn, cam - p0) < 0.0) nn = -nn;
                        nl = max(dot(nn, u_sundir), 0.0);
                    }
                    s = 2.78 * nl / (2.78 * nl + 1.0);
                }
                float rem = max((1.0 - s) * mix(1.0, u_sunlit.z, smoothstep(0.0, 0.3, s)) * u_brsh, u_shfloor);
                msh = mix(1.0, mix(1.0, rem, sh), cov);
            } else {
                msh = 1.0 - k * u_sunlit.y * (a < 0.002 ? 1.0 : (a < 0.006 ? 0.5 : 0.0)) * sh;
            }
        } else if (u_mode.w > 0.5 && u_bake.x > 0.0) {
            if (a > 0.008 && a < 0.016) {
                mm = 1.0;
                msh = 1.0;
            } else if (a >= 0.016) {
                float bk = clamp((a - 0.02) / 0.98 / u_bake.x, 0.0, 1.0);
                float lit = mix(1.0, 1.0 / max(bk, u_bake.z), u_bake.w);
                float shade = min(1.0, (1.0 - k) / max(bk, 0.05));
                msh = mix(1.0, mix(lit, shade, sh), cov);
            }
        }
        // characters and karts never near black in shade (as kFsBlur FINAL; owner, 2026-11-28)
        if (u_mode.w > 0.5 && a < 0.008) { msh = max(msh, 0.6); mm = max(mm, 0.85); }
        if (u_aox > 0.5) mm = ao;
        m = clamp(msh * 0.5, 0.0, 1.0);
        ao = clamp(mm, 0.0, 1.0);
    }
#endif
    // what is left in a shadow is the sky's light: cool (the PC's shade is blue-grey with its texture, the port's went dark
    // brown; owner's videos, 2026-11-07), by how much of the light the shadow took
    // (over 0.05 - 0.75 of the light taken, not 0.05 - 0.4 - owner, 2026-12-09: "soft shadows seem to give shadows a sort of blueish
    // outline rather than being the same color": the penumbra went fully blue while barely darker; a full shadow takes ~0.75, unchanged)
    vec3 sky = mix(vec3(1.0), u_shade.rgb, u_shade.w * smoothstep(0.05, 0.75, 1.0 - 2.0 * m));
    vec3 at = mix(u_tint, vec3(1.0), ao);
    if (u_aox > 0.5) at = pow(mix(u_ctint, at, cn), vec3(1.0 / 2.2));
    gl_FragColor = vec4(m * u_scale * sky * at, 1.0);
}
)";

// Run-time lights (owner, 2026-10-25: Starlight Carnival's disco hall had none of its interior lighting). The Vita
// lights its scenes at run time with the point / spot lights placed in the track; the mobile shaders take one light.
// The build exports the lights that reach no lightmapped surface (tools/saartplus_build.py track_light_file:
// data/hd/saartplus/lights/<level folder>.bin, 16 floats each); up to kMaxLights of them near the camera light the
// opaque scene here, before AO and shadows: world position from depth, normal from the neighbouring depths,
// (1 - d / range) ^ falloff x N.L x spot cone (the Vita's light terms, as tools/lightbake.py footprint). The Vita
// adds albedo x light; the albedo is unknown here, so two draws: scene x (1 + light) (blend DST_COLOR, ONE; bright
// surfaces) plus light x kLightAlbedo (ONE, ONE; dark ones: on device the hall floor is near black, so the
// multiply alone showed nothing, owner 2026-10-25). kLightAlbedo is a mid-dark albedo x dmr_LDRScale 0.5. The sky (far depth) is left alone; the scene's alpha tags cannot be read here (the scene
// texture is the render target), so emissive surfaces near a light brighten too.
constexpr int kMaxLights = 32;  // 16 -> 32 and reach 150 -> 400 (owner, 2026-10-25: lighting popped in ahead)
constexpr int kLightWanted = 28;     // the nearest lights wanted; the other 4 slots for lights fading out
constexpr float kLightFade = 0.5f;   // seconds to fade a light in or out (draw_lights)
constexpr float kLightAlbedo = 0.05f;  // was 0.175: near Samba Studios' stage lights it washed dark objects (the
                                       // banjo skeleton, the hangar dinosaur) out to pale white (owner 2026-10-27)
const char* kFsLights = R"(
precision highp float;
uniform sampler2D u_depth;
uniform mat4 u_inv_vp;   // camera clip -> world (S form, used as v * M)
uniform vec4 u_flip;     // dmr_BufferFlip of the scene
uniform vec4 u_par;      // light count, gain, 1 = no roll-off (gl_lamps_unrolled: the hard cap at 2 as before), output scale
uniform vec4 u_cam;      // camera position, 1 / scene width
uniform vec4 u_lp[32];   // position, range
uniform vec4 u_lc[32];   // colour x intensity, falloff exponent
uniform vec4 u_ld[32];   // spot axis, cos outer (-2 = point light)
uniform vec4 u_li[32];   // cos inner, 1 / scene height, -, -
uniform float u_sonly;   // 1: no light on objects (karts, racers, props) - Dragon Canyon
uniform sampler2D u_scene;  // the scene colour: alpha 0..2 / 255 = an object (kart, racer, prop; gl_shadows alpha tags)
uniform float u_tagged;     // 1 when the scene carries those tags
uniform float u_excl;       // 1: sun OR lamp per pixel, the stronger (Dragon Canyon - the PC lights a draw with one light)
uniform float u_gion;       // the GI volume (the PC's room light) for that rule: how open the sky is at the pixel
uniform vec4 u_gimin, u_gidim;
uniform vec3 u_gik;
uniform sampler2D u_gi0, u_gi1, u_gi2;
// the volume's flat term 8 units off the surface over the open-air level, as the surface shaders' saart_gie (gles_host kGiDecl)
float gie(vec3 p, vec3 n) {
    vec3 g = (p + n * 8.0 - u_gimin.xyz) * u_gimin.w;
    g.x = clamp(g.x, 0.0, u_gidim.x - 1.0); g.z = clamp(g.z, 0.0, u_gidim.z - 1.0);
    float fy = clamp(g.y, 0.0, u_gidim.y - 1.0), y0 = min(floor(fy), u_gidim.y - 2.0), t = fy - y0;
    float H = u_gidim.y * u_gidim.z;
    vec2 u0 = vec2((g.x + 0.5) / u_gidim.x, (g.z + 0.5 + y0 * u_gidim.z) / H);
    vec2 u1 = u0 + vec2(0.0, u_gidim.z / H);
    vec3 f = vec3(mix(texture2D(u_gi0, u0), texture2D(u_gi0, u1), t).w, mix(texture2D(u_gi1, u0), texture2D(u_gi1, u1), t).w,
                  mix(texture2D(u_gi2, u0), texture2D(u_gi2, u1), t).w) * u_gik;
    return clamp(2.0 * dot(max(f, vec3(0.0)), vec3(0.3, 0.59, 0.11)), 0.03, 1.0);
}
// the light grid (light_grid_build): per cell its lights; u_gon 1 = use it instead of u_lp..u_li
uniform float u_gon;
uniform vec4 u_gmin;        // grid origin, cell size
uniform vec4 u_gdim;        // cells x y z, 1 / cell texture height
uniform vec4 u_glh;         // 1 / list texture height, 1 / light texture width
uniform sampler2D u_gcell, u_glist, u_glight;
varying vec2 v_uv;
vec3 wpos(vec2 uv) {
    float d = texture2D(u_depth, uv).r;
    vec4 w = vec4(uv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    return w.xyz / w.w;
}
// one grid cell's normal (corners a b / c d, row by row), toward the camera; 0 when a corner is beyond lim from p
vec3 celln(vec3 a, vec3 b, vec3 c, vec3 d, vec3 p, float lim) {
    if (max(max(length(a - p), length(b - p)), max(length(c - p), length(d - p))) > lim) return vec3(0.0);
    vec3 q = cross(d - a, b - c);
    if (dot(q, q) < 1e-12) return vec3(0.0);
    q = normalize(q);
    return dot(q, u_cam.xyz - p) < 0.0 ? -q : q;
}
// one light at p: lp position + range (negative: objects only - a light the lightmap already holds, karts and racers in a
// baked pool of light), lc colour + falloff exponent, ld spot axis + cos outer (-2 point), li.x cos inner
vec3 light(vec4 lp, vec4 lc, vec4 ld, vec4 li, vec3 p, vec3 n, float obj) {
    float rng = abs(lp.w);
    if (lp.w < 0.0 && obj < 0.5) return vec3(0.0);
    if (u_sonly > 0.5 && obj > 0.5) return vec3(0.0);  // (surfaces only - the racers take the lamps in their own shaders)
    vec3 l = lp.xyz - p;
    float dist = length(l);
    if (dist >= rng) return vec3(0.0);
    l /= max(dist, 1e-4);
    // (track surfaces: the facing term 25% toward the objects' even 0.6 - a face turned from a lamp still catches some of
    // its glow; with the smoothed normal, the cave's facets fade without losing the light)
    // (lc.w >= 16: the PC's falloff - exponent + 16 x round(255 x start / range): full strength out to the start, then
    // pow(1 - (d - start) / (range - start), exponent) - tools/saartplus_build.py track_light_file, NO_LIGHTMAP_LAMP_TRACKS)
    float fq = floor(lc.w / 16.0), fe = lc.w - 16.0 * fq, fs = rng * fq / 255.0;
    float w = pow(clamp(1.0 - (dist - fs) / max(rng - fs, 1e-3), 0.0, 1.0), fe) * mix(max(dot(n, l), 0.0), 0.6, max(obj, 0.25));
    w *= clamp((-dot(ld.xyz, l) - ld.w) / max(li.x - ld.w, 1e-3), 0.0, 1.0);
    // (Dragon Canyon, u_sonly: fainter, the edge feathered over the outer half of the range - owner, 2026-12-16: the cave's pools "make them a
    // little fainter and feather the circle edges so they dont look so hard"; its small falloff exponents kept the light near full to the edge)
    if (u_sonly > 0.5) w *= 0.7 * smoothstep(0.0, 0.5, 1.0 - dist / rng);
    return lc.rgb * w;
}
void main() {
    // light texel (i, j) is evaluated at full-resolution pixel (2i, 2j) exactly (u_li[0].zw = light buffer size): a
    // sample on the border of two pixels picked either side column by column, striping object edges (owner 2026-10-27)
    vec2 uv = (floor(v_uv * u_li[0].zw) * 2.0 + 0.5) * vec2(u_cam.w, u_li[0].y);
    float d = texture2D(u_depth, uv).r;
    if (d >= 0.999999) { gl_FragColor = vec4(0.0); return; }  // sky: no light (every texel written: no clear needed)
    vec3 p = wpos(uv);
    vec2 tx = vec2(u_cam.w, 0.0), ty = vec2(0.0, u_li[0].y);
    vec3 ax = wpos(uv + tx) - p, bx = p - wpos(uv - tx);
    vec3 ay = wpos(uv + ty) - p, by = p - wpos(uv - ty);
    vec3 n = normalize(cross(dot(ax, ax) < dot(bx, bx) ? ax : bx, dot(ay, ay) < dot(by, by) ? ay : by));
    if (dot(n, u_cam.xyz - p) < 0.0) n = -n;
    // smoothed over a wider footprint (owner, 2026-11-17, Adder's Lair captures 2522 / 2532: the lava light on the cave's
    // large low-poly rock triangles showed every facet - the normal above is flat per triangle): the four cells of a 3 x 3
    // grid of depth samples 12 pixels apart, each cell's normal from its diagonals, averaged; cells reaching across a
    // silhouette (a corner farther than 3 x the grid step from this point) left out, the flat normal when none is left
    {
        vec2 st = vec2(u_cam.w, u_li[0].y) * 12.0;
        float lim = 3.0 * 12.0 * sqrt(max(min(dot(ax, ax), dot(bx, bx)), min(dot(ay, ay), dot(by, by))));
        vec3 g0 = wpos(uv + st * vec2(-1.0, -1.0)), g1 = wpos(uv + st * vec2(0.0, -1.0)), g2 = wpos(uv + st * vec2(1.0, -1.0));
        vec3 g3 = wpos(uv + st * vec2(-1.0, 0.0)), g5 = wpos(uv + st * vec2(1.0, 0.0));
        vec3 g6 = wpos(uv + st * vec2(-1.0, 1.0)), g7 = wpos(uv + st * vec2(0.0, 1.0)), g8 = wpos(uv + st * vec2(1.0, 1.0));
        vec3 acc = vec3(0.0);
        acc += celln(g0, g1, g3, p, p, lim);
        acc += celln(g1, g2, p, g5, p, lim);
        acc += celln(g3, p, g6, g7, p, lim);
        acc += celln(p, g5, g7, g8, p, lim);
        if (dot(acc, acc) > 1e-6) n = normalize(acc);
    }
    // objects: no facing term (owner, 2026-11-10, Roulette Road: every triangle of the kart and racer lit differently - the
    // normal rebuilt from depth is flat per triangle, and a low-poly body showed each one); their own shaders shape the
    // PC lights with smooth normals (gles_host patch_kart_lights_*), this pass adds the light by distance only
    float obj = u_tagged > 0.5 && texture2D(u_scene, uv).a < 2.5 / 255.0 ? 1.0 : 0.0;
    // foliage (tag 3, gles_host sunlit_update / gl_shadows set_foliage_draw): its baked lighting as it is, no lamp light
    // either (owner, 2026-11-18, Shinobi: the blossom trees near lanterns blown out, right with LIGHT DEBUG NO RUN-TIME;
    // capture 5321: a clump 1.39 1.07 0.92 as drawn, then x (1 + light) here)
    if (u_tagged > 0.5) {
        float ta = texture2D(u_scene, uv).a;
        if (ta > 0.008 && ta < 0.016) { gl_FragColor = vec4(0.0); return; }
    }
    vec3 sum = vec3(0.0);
    if (u_gon > 0.5) {
        vec3 g = (p - u_gmin.xyz) / u_gmin.w;
        if (g.x >= 0.0 && g.y >= 0.0 && g.z >= 0.0 && g.x < u_gdim.x && g.y < u_gdim.y && g.z < u_gdim.z) {
            float c = floor(g.x) + u_gdim.x * (floor(g.y) + u_gdim.y * floor(g.z));
            vec4 e = texture2D(u_gcell, vec2((mod(c, 2048.0) + 0.5) / 2048.0, (floor(c / 2048.0) + 0.5) * u_gdim.w));
            float off = floor(e.r * 255.0 + 0.5) + 256.0 * floor(e.g * 255.0 + 0.5) + 65536.0 * floor(e.b * 255.0 + 0.5);
            float cnt = floor(e.a * 255.0 + 0.5);
            for (int i = 0; i < 32; i++) {  // (gles_host kGridKMax)
                if (float(i) >= cnt) break;
                float t = off + float(i);
                vec4 q = texture2D(u_glist, vec2((mod(t, 2048.0) + 0.5) / 2048.0, (floor(t / 2048.0) + 0.5) * u_glh.x));
                float li = floor(q.r * 255.0 + 0.5) + 256.0 * floor(q.g * 255.0 + 0.5);
                sum += light(texture2D(u_glight, vec2((4.0 * li + 0.5) * u_glh.y, 0.5)), texture2D(u_glight, vec2((4.0 * li + 1.5) * u_glh.y, 0.5)),
                             texture2D(u_glight, vec2((4.0 * li + 2.5) * u_glh.y, 0.5)), texture2D(u_glight, vec2((4.0 * li + 3.5) * u_glh.y, 0.5)), p, n, obj);
            }
        }
    } else {
    for (int i = 0; i < 32; i++) {
        if (float(i) >= u_par.x) break;
        sum += light(u_lp[i], u_lc[i], u_ld[i], u_li[i], p, n, obj);
    }
    }
    // soft roll-off instead of the hard cap at 2 (owner, 2026-11-16: Samba Studios' Wild West spot pools "blown out" - kept at
    // 0.4 as a stopgap; a hard cap makes a strong pool one flat slab): faint light as it is, strong light easing toward 1.6
    vec3 lr = u_par.z > 0.5 ? min(sum * u_par.y, vec3(2.0)) : 1.6 * (vec3(1.0) - exp(-sum * u_par.y / 1.6));
    // (the PC takes one light a draw - the sun or a lamp: owner, 2026-12-14, Dragon Canyon: "how could we have so many lamps everywhere if
    // pc doesnt have them?" - its 194 lamps (the PC's own data) added on sunlit stone as orange pools. The light added is a multiple of the
    // scene's (x (1 + L)); the sun's part of it is the pixel's sun share s (alpha 0.02 + 0.98 s; the 5/255 tag 0.7), so the stronger of the
    // two: L - s where the lamp is the stronger, nothing where the sun is. Enclosed / sunless surfaces (s 0) keep every lamp)
    if (u_excl > 0.5 && u_tagged > 0.5) {
        float ta = texture2D(u_scene, uv).a;
        float s = ta >= 0.016 ? (abs(ta - 0.0196) < 0.0002 ? 0.7 : clamp((ta - 0.02) / 0.98, 0.0, 1.0)) : 0.0;
        // (x how open the sky is there - the share is the sun's before shadows: the cave floor faces the sun under its roof; the PC's
        // GI volume is dark in the cave / tunnels (0.11 / 0.03 against 0.6 open), so their lamps stay)
        if (u_gion > 0.5) s *= gie(p, n);
        lr = max(lr - vec3(s), vec3(0.0));
    }
    gl_FragColor = vec4(sqrt(lr * 0.25), 0.0);  // half-resolution light buffer, sqrt(L / 4)
}
)";
// the light buffer applied to the full-resolution scene (two draws: x scene, then x kLightAlbedo added)
// depth-aware upsampling: of the 4 nearest light texels, those whose depth (their full-resolution pixel) matches
// this pixel's are averaged, so an object edge never takes the light of the background behind it or the reverse
const char* kFsLightApply = R"(
precision highp float;
uniform sampler2D u_pre;    // (u_preon 1: the scene before the composite - the lamps light its colour x u_par.w)
uniform float u_preon;
uniform float u_lunit;   // the PC lamp intensity in our linear units (our flat-ground sun / the PC sun)
uniform sampler2D u_light;
uniform sampler2D u_depth;
uniform vec4 u_par;   // -, -, -, output scale
uniform vec4 u_size;  // light buffer size, 1 / scene size
varying vec2 v_uv;
void main() {
    float dc = texture2D(u_depth, v_uv).r;
    vec2 f = v_uv * u_size.xy - 0.5;
    vec2 i0 = floor(f), w = f - i0;
    vec3 sum = vec3(0.0);
    float ws = 0.0;
    for (int k = 0; k < 4; k++) {
        vec2 o = vec2(float(k - (k / 2) * 2), float(k / 2));
        vec2 it = clamp(i0 + o, vec2(0.0), u_size.xy - 1.0);
        float dt = texture2D(u_depth, (it * 2.0 + 0.5) * u_size.zw).r;
        float bw = (o.x > 0.5 ? w.x : 1.0 - w.x) * (o.y > 0.5 ? w.y : 1.0 - w.y);
        float dw = 1.0 / (1e-4 + abs(dt - dc) * 2000.0);
        vec3 t = texture2D(u_light, (it + 0.5) / u_size.xy).rgb;
        sum += t * t * bw * dw;
        ws += bw * dw;
    }
    vec3 L = sum / max(ws, 1e-6) * (4.0 * u_par.w);
    // (LAMPS AFTER SHADE, 2026-12-18 - owner: Samba's moon lamps "still too dim / weak": the lamp light (the PC's intensity x colour) added in
    // linear light as the PC does - its strength in our units (u_lunit: our sun / the PC's, linear), x the surface's linear colour (from the
    // pre-shade scene, x 2: the scene holds colour x 0.5), back to display values; on the near-black shaded set that is what reaches the screen)
    if (u_preon > 0.5) {
        vec3 a = pow(max(texture2D(u_pre, v_uv).rgb * 2.0, vec3(0.0)), vec3(2.2));
        L = 0.5 * pow(max(sum / max(ws, 1e-6) * 4.0 * u_lunit * a, vec3(0.0)), vec3(1.0 / 2.2));
    }
    gl_FragColor = vec4(L, 0.0);
}
)";
std::mutex g_lights_mu;
std::vector<std::array<float, 16>> g_lights;  // the track's run-time lights (see kFsLights)
U g_prog_lights = 0, g_prog_light_apply = 0;
U g_light_tex = 0, g_light_fb = 0;  // the lights evaluated at half resolution (performance: owner 2026-10-26, phone hot -
I g_lw = 0, g_lh = 0;               // the full-resolution pass, twice a frame, took 5-12 ms of GPU time)
bool g_lights_failed = false;

U compile(U type, const char* src) {
    U s = gl.glCreateShader(type);
    gl.glShaderSource(s, 1, &src, nullptr);
    gl.glCompileShader(s);
    I ok = 0;
    gl.glGetShaderiv(s, 0x8B81, &ok);
    if (!ok) {
        char log[2048] = {0};
        gl.glGetShaderInfoLog(s, sizeof log, nullptr, log);
        host_log(std::string("[ssao] shader failed to compile:\n") + log + "\n");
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
        host_log(std::string("[ssao] program failed to link:\n") + log + "\n");
        return 0;
    }
    return p;
}

U make_target_tex(I w, I h, U fmt, U type, U filter) {
    U t = 0;
    gl.glGenTextures(1, &t);
    gl.glBindTexture(0x0DE1, t);
    gl.glTexParameteri(0x0DE1, 0x2801, (I)filter);
    gl.glTexParameteri(0x0DE1, 0x2800, (I)filter);
    gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);  // CLAMP_TO_EDGE
    gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
    gl.glTexImage2D(0x0DE1, 0, (I)fmt, w, h, 0, fmt, type, nullptr);
    return t;
}

// ---- GL state the passes change ----
struct Saved {
    I fb, prog, vao, abuf, active, tex[8], vp[4], cmask[4];
    I blend, src_rgb, dst_rgb, src_a, dst_a, eq_rgb, eq_a;
    I depth_test, depth_mask, cull, scissor, stencil;
};
void save(Saved& s) {
    gl.glGetIntegerv(0x8CA6, &s.fb);
    gl.glGetIntegerv(0x8B8D, &s.prog);
    gl.glGetIntegerv(0x85B5, &s.vao);  // VERTEX_ARRAY_BINDING_OES
    gl.glGetIntegerv(0x8894, &s.abuf);
    gl.glGetIntegerv(0x84E0, &s.active);
    for (int u = 0; u < 8; ++u) {
        gl.glActiveTexture(0x84C0 + u);
        gl.glGetIntegerv(0x8069, &s.tex[u]);
    }
    gl.glGetIntegerv(0x0BA2, s.vp);
    gl.glGetIntegerv(0x0C23, s.cmask);
    gl.glGetIntegerv(0x0BE2, &s.blend);
    gl.glGetIntegerv(0x80C9, &s.src_rgb);
    gl.glGetIntegerv(0x80C8, &s.dst_rgb);
    gl.glGetIntegerv(0x80CB, &s.src_a);
    gl.glGetIntegerv(0x80CA, &s.dst_a);
    gl.glGetIntegerv(0x8009, &s.eq_rgb);
    gl.glGetIntegerv(0x883D, &s.eq_a);
    gl.glGetIntegerv(0x0B71, &s.depth_test);
    gl.glGetIntegerv(0x0B72, &s.depth_mask);
    gl.glGetIntegerv(0x0B44, &s.cull);
    gl.glGetIntegerv(0x0C11, &s.scissor);
    gl.glGetIntegerv(0x0B90, &s.stencil);
}
void enable(U cap, I on) { on ? gl.glEnable(cap) : gl.glDisable(cap); }
void restore(const Saved& s) {
    for (int u = 0; u < 8; ++u) {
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
    gl.glBlendFuncSeparate((U)s.src_rgb, (U)s.dst_rgb, (U)s.src_a, (U)s.dst_a);
    gl.glBlendEquationSeparate((U)s.eq_rgb, (U)s.eq_a);
    enable(0x0BE2, s.blend);
    enable(0x0B71, s.depth_test);
    gl.glDepthMask((uint8_t)s.depth_mask);
    enable(0x0B44, s.cull);
    enable(0x0C11, s.scissor);
    enable(0x0B90, s.stencil);
}

int fx_scale() {
    const HostConfig& cfg = host_config();
    int scale = cfg.ssao_scale >= 2 || cfg.shadows > 0 ? 2 : 1;  // shadows: half resolution (then blurred)
    if (cfg.ao_quarter && !ao_pcx()) scale = 4;  // QUARTER-RES AO (AMBIENT OCCLUSION LOW)
    return scale;
}
// the AO buffers at this scale (their size changes with the track: the PC's AO is half resolution whatever AMBIENT OCCLUSION says)
bool ao_targets(int scale) {
    g_aw = (g_w + scale - 1) / scale;
    g_ah = (g_h + scale - 1) / scale;
    for (int i = 0; i < 2; ++i) {
        if (g_ao_tex[i]) gl.glDeleteTextures(1, &g_ao_tex[i]);
        if (!g_ao_fb[i]) gl.glGenFramebuffers(1, &g_ao_fb[i]);
        g_ao_tex[i] = make_target_tex(g_aw, g_ah, 0x1908, 0x1401, 0x2601);
        gl.glBindFramebuffer(0x8D40, g_ao_fb[i]);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_ao_tex[i], 0);
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            host_log("[ssao] AO framebuffer incomplete\n");
            return false;
        }
    }
    char b[128];
    std::snprintf(b, sizeof b, "[ssao] resources: AO %dx%d (scale %d)\n", g_aw, g_ah, scale);
    host_log(b);
    return true;
}
bool create_resources() {
    const int scale = fx_scale();
    // (2026-11-16: full resolution below a 3/4 render scale was tried against the car's pale rim; with AO LOW at quarter
    // resolution the pass would cost ~16x its 1.2 ms - the rim is handled by the object-aware upsample in kFsComp instead)
    g_aw = (g_w + scale - 1) / scale;
    g_ah = (g_h + scale - 1) / scale;
    host_log("[ssao] effects at " + std::to_string(g_aw) + "x" + std::to_string(g_ah) + (scale == 1 ? " (full resolution: render scale below 75 %)" : scale == 2 ? " (half resolution)" : " (quarter)") + "\n");
    if (!g_prog_blur) g_prog_blur = link(kFsBlur);
    if (!g_prog_final) g_prog_final = link((std::string("#define FINAL\n") + kFsBlur).c_str());
    if (!g_prog_comp) g_prog_comp = link((std::string(kFsCompHead) + kFsCompMain).c_str());
    if (!g_prog_blur || !g_prog_final || !g_prog_comp) return false;
    gl.glGenVertexArraysOES(1, &g_vao);
    gl.glBindVertexArrayOES(g_vao);
    gl.glGenBuffers(1, &g_vbo);
    gl.glBindBuffer(0x8892, g_vbo);
    const float tri[6] = {-1, -1, 3, -1, -1, 3};
    gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
    gl.glEnableVertexAttribArray(0);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    return ao_targets(scale);
}

// the full-resolution shadow composite (compiled on first use); 0 if unavailable: fewer than 16 texture units (it samples
// the 12 shadow maps + AO, depth and tags), or it does not link - then the half-resolution way (logged once)
U program_comp_sh() {
    if (g_comp_sh_state == 0) {
        I units = 0;
        gl.glGetIntegerv(0x8872, &units);  // MAX_TEXTURE_IMAGE_UNITS
        const std::string ab = g_perf_pick ? "#define PCF_AB\n" : "";
        if (units >= 16) g_prog_comp_sh = link((ab + "#define FULLSHADOW\n" + kFsCompHead + kShadowLib + kFsCompMain).c_str());
        if (units >= 16) g_prog_comp_sh_noao = link((ab + "#define FULLSHADOW\n#define NOAO\n" + kFsCompHead + kShadowLib + kFsCompMain).c_str());
        g_comp_sh_state = g_prog_comp_sh ? 1 : -1;
        char b[160];
        std::snprintf(b, sizeof b, "[shadows] full-resolution lookup in the composite: %s (texture units %d)\n",
                      g_prog_comp_sh ? "ready" : units < 16 ? "UNAVAILABLE - too few units, half resolution" : "LINK FAILED - half resolution",
                      (int)units);
        host_log(b);
    }
    return g_prog_comp_sh;
}

// the composite with the dark cells alone (SHADOWS OFF)
U g_prog_comp_dk = 0, g_prog_comp_dk_noao = 0;
U program_comp_dk() {
    static bool tried = false;
    if (!tried) {
        tried = true;
        g_prog_comp_dk = link((std::string("#define FULLSHADOW\n") + kFsCompHead + kDarkLib + kFsCompMain).c_str());
        g_prog_comp_dk_noao = link((std::string("#define FULLSHADOW\n#define NOAO\n") + kFsCompHead + kDarkLib + kFsCompMain).c_str());
        host_log(g_prog_comp_dk && g_prog_comp_dk_noao ? "[shadows] off: caves and tunnels kept dark by the track's cells\n" : "[shadows] off: the dark cells' composite FAILED\n");
    }
    return g_prog_comp_dk_noao ? g_prog_comp_dk : 0;
}
// the effects-pass program for a variant (compiled on first use): bit 0 = AO, bit 1 = shadows
U program_fx(int variant) {
    // (Dragon Canyon - owner, 2026-12-15, the canyon cracks: [aochk] taps 2180-2224 at 76-98 units, all 8 samples counted, AO 1.00 - the 8-sample
    // PC estimate, without normals and with the samples in front of the surface weighed 1.5 x, reads a crack of a few units as flat. The
    // normal-based estimate (Scalable Ambient Obscurance, as the PC's 24-sample hemisphere one is normal-based) there instead, cubed - u_aodc)
    if ((variant & 1) && (guest::gl_dragon_canyon() || guest::gl_ov_track())) variant |= 4;
    if ((variant & 1) && ao_pcx()) variant = (variant & 3) | 8;  // (the PC's own)
    if (!g_prog_fx[variant]) {
        int n = host_config().ssao_samples;
        n = n < 4 ? 4 : n > 32 ? 32 : n;
        std::string src = std::string(variant & 8 ? "#define AO\n#define AO_PCX\n" : variant & 1 ? (host_config().ssao_pc && !(variant & 4) ? "#define AO\n#define AO_PC\n" : "#define AO\n") : "") +
                          (variant & 2 ? "#define SHADOWS\n" : "") +
                          "#define AO_SAMPLES " + std::to_string(n) + "\n" + kFsEffectsHead +
                          (variant & 2 ? std::string("float tag(vec2 q) { return texture2D(u_scene, q).a; }\n") + kShadowLib : std::string()) +
                          kFsEffectsMain;
        g_prog_fx[variant] = link(src.c_str());
    }
    return g_prog_fx[variant];
}

// Distance haze: the PC build's light-scattering post pass (ASN_App_PcDx9 lightscattering.shader, out/pc_shaders/exe/
// 007376c0_ps.asm): colour x extinction^distance + in-scattered colour x (1 - (1 - density)^distance), on the opaque scene.
// Mobile has the task (SlSceneLightScatteringTask) but never creates it; the PC's parameters are set in code, not found in
// the data, so here: one grey extinction (a blend towards the haze colour), the haze colour the track's fog colour (its
// hue, mixed towards white), the length from the track's fog end, the cap kHazeMax. The sky is left as it is (the port's
// horizon is already paler than the PC's). The sky dome is geometry 11000+ units out, not the far plane (capture 1600:
// its deep blue 0.00 0.16 0.70 became 0.30 0.45 0.63 = full haze, the 'overcast day', owner 2026-11-07): no haze from 40%
// to none at 50% of the camera's far distance (Seaside Hill: far ~20000). Blend ONE, ONE_MINUS_SRC_ALPHA (alpha kept): rgb = haze x a + scene x (1 - a).
float g_haze_track_len = 0.0f, g_haze_track_start = -1.0f, g_haze_track_cap = 0.0f;  // set_track_haze (<= 0 / < 0: from the fog)
constexpr float kHazeMax = 0.75f;    // haze at most (the Vita / PC fog caps are 0.3 - 0.95; Seaside Hill 0.8)
constexpr float kHazeWhite = 0.65f;  // the fog hue mixed towards white (Seaside Hill's fog is a saturated cyan; 0.55 read grey)
// haze brightness in scene units (dmr_LDRScale 0.5): HostConfig::haze_level. At 0.36 the haze was darker than the sunlit
// road and pulled the distance to grey, an overcast day (owner, 2026-11-07); a sunny haze lifts the distance instead
const char* kFsHaze = R"(
precision highp float;
uniform sampler2D u_depth;
uniform mat4 u_inv_vp;   // camera clip -> world (S form, used as v * M)
uniform vec4 u_flip;     // dmr_BufferFlip of the scene
uniform vec4 u_cam;      // camera position, 1 / length
uniform vec4 u_par;      // start, cap, sky fade start, 1 / sky fade length
uniform vec3 u_col;      // haze colour (scene units)
uniform vec2 u_sky;      // horizon band: 1 / its height (sine of the elevation), on
varying vec2 v_uv;
// The sky's horizon band (owner, 2026-11-18, Skies of Arcadia: the far islands stood out as white cut-outs against the
// untouched sky - "from pc footage the islands are whited out but it affects the whole scene and looks more volumetric"):
// sky and sky-dome pixels take the haze by their elevation - 0.8 x the cap at the horizon (and below), none from sin 0.2
// (~11.5 degrees) up - so the distance fades into a hazy horizon of the same colour; the sky above keeps its colour (the
// whole dome hazed was the 'overcast day', 2026-11-07). (Owner's captures 4036-4146: a full-cap band 17 degrees high was
// "still too strong".) The whole haze also x the HAZE setting.
float horizon(vec3 dir) { return u_sky.y > 0.5 ? 0.8 * u_par.y * (1.0 - smoothstep(0.0, 1.0, normalize(dir).y * u_sky.x)) : 0.0; }
void main() {
    float d = texture2D(u_depth, v_uv).r;
    vec4 wf = vec4(v_uv * 2.0 - 1.0, 1.0, 1.0) * u_flip * u_inv_vp;  // the view ray's far point
    float hz = horizon(wf.xyz / wf.w - u_cam.xyz);
    if (d >= 0.999999) { gl_FragColor = vec4(u_col * hz, hz); return; }  // sky: the horizon band
    vec4 w = vec4(v_uv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    float r = length(w.xyz / w.w - u_cam.xyz), dist = max(r - u_par.x, 0.0);
    float keep = clamp(1.0 - (r - u_par.z) * u_par.w, 0.0, 1.0);  // 0 on the sky dome (geometry far out)
    float a = mix(hz, u_par.y * (1.0 - exp(-dist * u_cam.w)), keep);
    gl_FragColor = vec4(u_col * a, a);
}
)";
U g_prog_haze = 0;
// this frame's haze for the water drawn after it (gl_pcwater.cpp: the PC water is a blended draw after the opaque scene's
// effects, so it missed the haze and the distant ocean stayed dark next to the hazed land - 'a dark blue void', owner
// 2026-11-08): colour (scene units), cap; start, 1 / length, sky fade start, 1 / sky fade length; valid this frame
float g_haze_now[8] = {};
std::atomic<uint64_t> g_haze_frame{0};
float g_fog_col[3] = {0, 0, 0}, g_fog_par[4] = {0, 0, 0, 0};
std::atomic<bool> g_fog_valid{false};  // a fog seen since the track was set (set_track clears it)
std::atomic<bool> g_haze_track{false};  // in a race (set_track with a level; the menus' scenes get no haze)
// tracks without the distance haze (and its fog colour), by level folder: Samba Studios (classic_d; owner, 2026-11-11)
// ... and Graveyard Gig (owner, 2026-11-16: the intro's orange windows "hardly visible ... could be haze"): its fog colour
// is near black (0.007 0.005 0.020, start 10, end 350), so the haze faded the lit windows to black at fly-by distances
// (Samba Studios back 2026-12-18 - owner: the PC's implementations; the PC has the same fog node)
// ... and Sky Sanctuary (owner, 2026-12-21, "Death Egg in distance too washed out"): the same fog node on the PC and here covers half of it
// already, as the PC's picture; this pass laid a whitish veil on top (tap 17236: 0.121 0.257 0.323 -> 0.200 0.319 0.375)
const char* const kNoHazeTracks[] = {"houseofthedead", "classic_c", "allstarfinale", "nights", "skysanctuary", "shinobi", "jetsetradio", "billyhatcher", "goldenaxe", "samba", "outrun"};  // (+ Graffiti City 2026-12-23: the PC's fog alone)
//  // (+ Seasonal Shrines - owner, 2026-12-22: "haze too white at a
// distance. makes objcts look like AO debug": this pass, 0.39 0.42 0.50 from 50 units, on top of the PC's own fog, which the draws already have)
std::atomic<bool> g_no_haze{false};
// Seasonal Shrines' shade colour (owner, 2026-12-22, the flyover's gate, tap 1613: grey-brown shade, the PC's blue, video 3281 s): the PC's shadow takes the sun alone
// and leaves the sky light - sky / (sky + sun) per colour, luminance 1, over the volume's 8120 open cells 0.90 0.99 1.35 (p10 - p90 within 0.03); measured on its
// paving 0.91 0.99 1.27. Ours scales the lit colour evenly, so the sun's warmth stayed
constexpr float kShShade[3] = {0.90f, 0.99f, 1.35f};
std::atomic<bool> g_sh_shade{false};
// the haze's hue per track, measured from the sky at the horizon (owner, 2026-11-19, Dragon Canyon: "the object is masked
// white ... what's missing is the rest of the atmosphere matching" - the game's fog there is a cool blue, 0.15 0.21 0.48,
// so the far canyon walls faded to blue-white against a mauve / orange sunset sky; captures 16545 / 16573 / 35217, the
// horizon sky away from the sun c6a2b5 .. ccb2cd). The colour at the haze brightness (HAZE settings unchanged); used by the
// haze pass and the objects' own fog (fog_colour_override) alike - both full-screen / upload-time, nothing per draw.
struct HazeHue { const char* track; float r, g, b; };
// (+ Ocean View's mist, blue-green - owner, 2026-12-11: "mist visible now. needs a blue-green tint"; its fog hue gave 0.67 0.91 1.0)
// (Ocean View's entry removed 2026-12-16 - owner: the other tracks back to their 2026-12-09 approved look)
// (Ocean View's mist tint restored 2026-12-16 - owner: "restore the mist and mist tint on ocean view")
const HazeHue kHazeHues[] = {{"panzerdragoon", 1.0f, 0.82f, 0.915f}, {"seasidehill2", 0.6f, 0.98f, 0.94f},
    // (Skies of Arcadia - owner, 2026-12-21: "tone down how white haze makes distant objects look": its fog hue whitened gave 1 0.77 0.80; the PC
    // footage's far islands, mist and horizon, tone curve undone (7 samples, 2641 - 2806 s): 1 0.62 0.66)
    {"skiesofarcadia", 1.0f, 0.62f, 0.66f}};
std::atomic<int> g_haze_hue{-1};  // index into kHazeHues for this track, -1 none

// the haze colour in scene units from the game's fog colour (shader units, mixed before dmr_LDRScale 0.5): the fog's hue
// towards white at the haze brightness - for a dark fog (House of the Dead: 0.007 0.005 0.020, a near-black purple that
// became a bright lavender 0.39 0.37 0.50, 'heavy fog too bright', owner 2026-11-08) the game's own colour instead,
// blended over a fog brightness (largest channel) of 0.03 .. 0.3 (Panzer Dragoon 0.48, Shibuya 1.7, Seaside 3.3: unchanged)
void haze_colour(const float fog[3], float out[3]) {
    const HostConfig& cfg = host_config();
    const float m = std::max(std::max(fog[0], fog[1]), std::max(fog[2], 1e-3f));
    const float t = std::min(1.0f, std::max(0.0f, (m - 0.03f) / 0.27f));
    const int hh = g_haze_hue.load();
    if (hh >= 0) {  // the track's measured sky hue (kHazeHues), already pale: no extra whitening
        const float hue[3] = {kHazeHues[hh].r, kHazeHues[hh].g, kHazeHues[hh].b};
        for (int i = 0; i < 3; ++i) out[i] = 0.5f * fog[i] + (hue[i] * cfg.haze_level - 0.5f * fog[i]) * t;
        return;
    }
    for (int i = 0; i < 3; ++i) {
        const float lit = (fog[i] / m * (1.0f - kHazeWhite) + kHazeWhite) * cfg.haze_level;
        out[i] = 0.5f * fog[i] + (lit - 0.5f * fog[i]) * t;
    }
}

void draw_haze() {
    fog_vote_settle();
    const HostConfig& cfg = host_config();
    if (!cfg.haze || cfg.haze_strength <= 0.0f || !g_fog_valid.load() || !g_haze_track.load() || g_no_haze.load() || g_fog_par[1] <= g_fog_par[0] ||
        g_fog_par[2] <= 0.0f || std::lround(cfg.light_debug) == 11) return;  // (fog off: Samba Studios, FOG_EXCLUDE, washed out pale; LIGHT DEBUG 11 NO HAZE)
    float inv[16], cam[3];
    if (!shadows::invert_view_proj(g_frame_vp.data(), inv, cam)) return;
    if (!g_prog_haze) {
        g_prog_haze = link(kFsHaze);
        host_log(g_prog_haze ? "[haze] pass ready\n" : "[haze] shader failed\n");
    }
    if (!g_prog_haze) return;
    float col[3];
    haze_colour(g_fog_col, col);
    {
        float t[3];
        {
            std::lock_guard<std::mutex> lk(g_sea_tint_mu);
            std::memcpy(t, g_sea_tint, sizeof t);
        }
        const float tl = 0.3f * t[0] + 0.59f * t[1] + 0.11f * t[2];
        if (tl > 1e-3f && (std::fabs(t[0] - t[1]) > 0.02f || std::fabs(t[1] - t[2]) > 0.02f)) {
            const float lum = 0.3f * col[0] + 0.59f * col[1] + 0.11f * col[2];
            for (int i = 0; i < 3; ++i) col[i] += (lum * t[i] / tl - col[i]) * 0.6f;
        }
    }
    // e-folding length half the fog's end: about half the haze where the fog ends at a quarter (Seaside Hill: 4500 -> 2250)
    // (a track's own haze length / start - owner, 2026-12-10, Ocean View: "mist is filling the air in btween these objects which then makes
    // the objects look less saturated. A sort of volumetric fog": with the fog's 120 - 4500 the haze was ~10 % at 200 units)
    const float len = g_haze_track_len > 0.0f ? g_haze_track_len : 0.5f * g_fog_par[1];
    const float ucam[4] = {cam[0], cam[1], cam[2], (g_haze_track_len > 0.0f ? 1.0f : cfg.haze_strength) / len};  // (a track's own length: not x the Diagnostics strength)
    // the camera's far distance, from the projection (as apply(): clip z = k w + c, far where z = w)
    const float* f = g_frame_vp.data();
    const float ww = f[12] * f[12] + f[13] * f[13] + f[14] * f[14];
    const float k = ww > 1e-6f ? (f[8] * f[12] + f[9] * f[13] + f[10] * f[14]) / ww : 0.0f, cc = f[11] - k * f[15];
    const float far0 = std::fabs(1.0f - k) > 1e-9f ? cc / (1.0f - k) : 0.0f;  // (k is just above 1: capture 1658 gives ~20000)
    const float far = far0 > 100.0f && far0 < 1e6f ? far0 : 20000.0f;
    const float amt = cfg.haze_amount > 0.0f ? std::min(cfg.haze_amount, 1.5f) : 1.0f;  // HAZE setting
    const float par[4] = {g_haze_track_start >= 0.0f ? g_haze_track_start : g_fog_par[0], g_haze_track_cap > 0.0f ? g_haze_track_cap : kHazeMax * amt, 0.4f * far, 1.0f / (0.1f * far)};
    float flip[4];
    shadows::buffer_flip(flip);
    static int logged = 0;
    if (logged++ % 1800 == 0) {
        char b[200];
        std::snprintf(b, sizeof b, "[haze] fog colour %.3f %.3f %.3f start %.0f end %.0f -> haze %.3f %.3f %.3f, length %.0f, strength %.2f, brightness %.2f, far %.0f\n",
                      g_fog_col[0], g_fog_col[1], g_fog_col[2], g_fog_par[0], g_fog_par[1], col[0], col[1], col[2], len, cfg.haze_strength, cfg.haze_level, far);
        host_log(b);
    }
    g_haze_now[0] = col[0], g_haze_now[1] = col[1], g_haze_now[2] = col[2], g_haze_now[3] = par[1];
    g_haze_now[4] = par[0], g_haze_now[5] = ucam[3], g_haze_now[6] = par[2], g_haze_now[7] = par[3];
    g_haze_frame = gl_frame_count();
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, 0, 0);  // the depth is sampled: detached meanwhile
    gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, 0, 0);
    gl.glViewport(0, 0, g_w, g_h);
    gl.glUseProgram(g_prog_haze);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_depth_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_haze, "u_depth"), 0);
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_prog_haze, "u_inv_vp"), 1, 0, inv);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_haze, "u_flip"), 1, flip);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_haze, "u_cam"), 1, ucam);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_haze, "u_par"), 1, par);
    const float sky[2] = {1.0f / 0.2f, 1.0f};  // horizon band to sin 0.2 (~11.5 deg), on
    gl.glUniform2fv(gl.glGetUniformLocation(g_prog_haze, "u_sky"), 1, sky);
    gl.glUniform3fv(gl.glGetUniformLocation(g_prog_haze, "u_col"), 1, col);
    gl.glEnable(0x0BE2);
    gl.glBlendEquationSeparate(0x8006, 0x8006);
    gl.glBlendFuncSeparate(1, 0x0303, 0, 1);  // ONE, ONE_MINUS_SRC_ALPHA; alpha (the lightmap tags) kept
    gl.glDrawArrays(4, 0, 3);
    gl.glBindTexture(0x0DE1, 0);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, g_depth_tex, 0);  // depth (and stencil) back
    gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, g_depth_tex, 0);
}

// (Depth of field, 2026-11-07, removed: owner 2026-11-10, heat.)

// haze, then the motion blur: the end of the opaque scene's effects (both paths of apply())
// (tap recorder: the finger's pixel after the shadow / AO composite - owner, 2026-12-11: the loop / structures flicker, and the taps
// read only the scene before it; gles_host flick_effects writes it to flick_<n>.txt as "effects ->")
void finish_effects() {
    flick_effects_read();
    flickchk_stage(1);
    dark_stage("6 before haze / motion blur");
    if (!g_failed && host_config().haze && g_fog_valid.load()) {
        Saved s0;
        save(s0);
        if (g_vao || create_resources()) {
            gl.glBindVertexArrayOES(g_vao);
            gl.glDisable(0x0B71);
            gl.glDepthMask(0);
            gl.glDisable(0x0B44);
            gl.glDisable(0x0C11);
            gl.glDisable(0x0B90);
            gl.glColorMask(1, 1, 1, 1);
            draw_haze();
        }
        restore(s0);
    }
    motionblur::apply(g_scene_fb, g_depth_tex, g_w, g_h, g_frame_vp.data());
    gpu_phase("effects (lights, AO / shadow composite, haze, motion blur)");
}

// Floor lights (tools/saartplus_build.py track_floorlights_file; owner, 2026-11-12: Samba Studios' theatre carpet lined with
// floor lights as on PC): the PC's light boxes along the carpet rails, drawn after the opaque scene and the run-time lights -
// the self-lit texture added (ONE, ONE; alpha kept), depth-tested against the scene and pulled slightly forward (the Vita's
// rail lies on the same surface), unlit, x the file's gain. World-space vertices x gViewProjection as the game's shaders.
std::mutex g_fl_mu;
std::vector<uint8_t> g_fl_pending;  // a new track's file, uploaded at the next draw (render thread)
bool g_fl_dirty = false;
U g_fl_prog = 0, g_fl_vao = 0, g_fl_vbo = 0, g_fl_ibo = 0, g_fl_tex = 0;
I g_fl_count = 0;
float g_fl_gain = 0.6f;
const char* kVsFloor =
    "attribute highp vec3 a_pos;\nattribute highp vec2 a_uv;\nuniform highp mat4 u_vp;\nuniform highp vec4 u_flip;\n"
    "varying highp vec2 v_uv;\n"
    "void main() { highp vec4 c = vec4(a_pos, 1.0) * u_vp; gl_Position = c * u_flip; v_uv = a_uv; }\n";
const char* kFsFloor =
    "precision mediump float;\nuniform sampler2D u_tex;\nuniform float u_gain;\nvarying highp vec2 v_uv;\n"
    "void main() { gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb * u_gain, 0.0); }\n";
void draw_floorlights() {
    {
        std::lock_guard<std::mutex> lk(g_fl_mu);
        if (g_fl_dirty) {
            g_fl_dirty = false;
            g_fl_count = 0;
            const std::vector<uint8_t>& d = g_fl_pending;
            uint32_t h[4] = {};
            float gain = 0.6f;
            if (d.size() >= 24 && std::memcmp(d.data(), "FLT1", 4) == 0) {
                std::memcpy(h, d.data() + 4, 16);
                std::memcpy(&gain, d.data() + 20, 4);
            }
            const size_t vb = (size_t)h[0] * 20, ib = (size_t)h[1] * 2, tb = (size_t)h[2] * h[3] * 4;
            if (h[0] && h[1] && d.size() >= 24 + vb + ib + tb) {
                if (!g_fl_vao) {
                    gl.glGenVertexArraysOES(1, &g_fl_vao);
                    gl.glGenBuffers(1, &g_fl_vbo);
                    gl.glGenBuffers(1, &g_fl_ibo);
                    gl.glGenTextures(1, &g_fl_tex);
                }
                gl.glBindVertexArrayOES(g_fl_vao);
                gl.glBindBuffer(0x8892, g_fl_vbo);
                gl.glBufferData(0x8892, (intptr_t)vb, d.data() + 24, 0x88E4);
                gl.glBindBuffer(0x8893, g_fl_ibo);
                gl.glBufferData(0x8893, (intptr_t)ib, d.data() + 24 + vb, 0x88E4);
                gl.glEnableVertexAttribArray(0);
                gl.glVertexAttribPointer(0, 3, 0x1406, 0, 20, (const void*)0);
                gl.glEnableVertexAttribArray(1);
                gl.glVertexAttribPointer(1, 2, 0x1406, 0, 20, (const void*)12);
                gl.glActiveTexture(0x84C0);
                gl.glBindTexture(0x0DE1, g_fl_tex);
                gl.glTexImage2D(0x0DE1, 0, 0x1908, (I)h[2], (I)h[3], 0, 0x1908, 0x1401, d.data() + 24 + vb + ib);
                gl.glGenerateMipmap(0x0DE1);
                gl.glTexParameteri(0x0DE1, 0x2801, 0x2703);  // trilinear
                gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
                gl.glTexParameteri(0x0DE1, 0x2802, 0x2901);  // repeat along the strip
                gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
                g_fl_count = (I)h[1];
                g_fl_gain = gain;
                char b[120];
                std::snprintf(b, sizeof b, "[floorlights] %u vertices, %u indices, texture %ux%u, gain %.2f\n", h[0], h[1], h[2], h[3], gain);
                host_log(b);
            }
            std::vector<uint8_t>().swap(g_fl_pending);
        }
    }
    if (!g_fl_count) return;
    if (!g_fl_prog) {
        U v = compile(0x8B31, kVsFloor), f = compile(0x8B30, kFsFloor);
        if (!v || !f) { g_fl_count = 0; return; }
        g_fl_prog = gl.glCreateProgram();
        gl.glAttachShader(g_fl_prog, v);
        gl.glAttachShader(g_fl_prog, f);
        gl.glBindAttribLocation(g_fl_prog, 0, "a_pos");
        gl.glBindAttribLocation(g_fl_prog, 1, "a_uv");
        gl.glLinkProgram(g_fl_prog);
        I ok = 0;
        gl.glGetProgramiv(g_fl_prog, 0x8B82, &ok);
        if (!ok) { host_log("[floorlights] program failed to link: off\n"); g_fl_count = 0; return; }
    }
    I dfunc = 0;
    gl.glGetIntegerv(0x0B74, &dfunc);
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    gl.glViewport(0, 0, g_w, g_h);
    gl.glUseProgram(g_fl_prog);
    float flip[4];
    shadows::buffer_flip(flip);
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_fl_prog, "u_vp"), 1, 0, g_frame_vp.data());
    gl.glUniform4fv(gl.glGetUniformLocation(g_fl_prog, "u_flip"), 1, flip);
    gl.glUniform1f(gl.glGetUniformLocation(g_fl_prog, "u_gain"), g_fl_gain);
    gl.glUniform1i(gl.glGetUniformLocation(g_fl_prog, "u_tex"), 0);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_fl_tex);
    gl.glEnable(0x0B71);
    gl.glDepthFunc(0x0203);  // LEQUAL
    gl.glDepthMask(0);
    gl.glEnable(0x8037);     // POLYGON_OFFSET_FILL: in front of the rail it lies on
    gl.glPolygonOffset(-1.0f, -4.0f);
    gl.glDisable(0x0B44);
    gl.glEnable(0x0BE2);
    gl.glBlendEquationSeparate(0x8006, 0x8006);
    gl.glBlendFuncSeparate(1, 1, 0, 1);  // colour added, alpha (the scene's tags) kept
    gl.glColorMask(1, 1, 1, 0);
    gl.glBindVertexArrayOES(g_fl_vao);
    gl.glDrawElements(4, g_fl_count, 0x1403, (const void*)0);
    gl.glDisable(0x8037);
    gl.glDepthFunc((U)dfunc);
    static int logged = 0;
    if (logged++ == 0) host_log("[floorlights] first draw: " + std::to_string(g_fl_count / 3) + " triangles\n");
}

// The light grid (owner, 2026-12-01, Burning Rangers: submarines' lights "pop in" - recording 22-44-35 at 0:15 / 1:08, the
// second sub's yellow turning pale as the camera nears; only 5-9 of the track's 620 lights reach a sub, but the pass took
// the 28-32 nearest the camera, so a light reaching the sub ranked in only as the camera came within ~40-60 units): per cell
// (kLGridCell+ units) the kLGridK lights that reach it most, built once per light list; each pixel reads its own cell's
// lights - nothing depends on the camera. The lights' colours (x their lighting zone's lamp gain x their folder's switch,
// faded over kLGridSwitchS) go to a float texture when they change. Units 2 (cells), 3 (lists), 4 (lights: 4 texels each).
// The nearest-N selection (faded) stays the fallback. Checker: '[lightgrid]' once per light list.
constexpr int kLGridK = 16;
constexpr float kLGridCell = 12.0f, kLGridSwitchS = 0.5f;
struct LightGrid {
    const void* of = nullptr;
    size_t count = 0;
    bool ok = false;
    float org[3] = {}, cell = kLGridCell;
    int nx = 0, ny = 0, nz = 0, cell_h = 0, list_h = 0, lights = 0;
    U tcell = 0, tlist = 0, tlight = 0;
    std::vector<int> ids;       // grid light -> index in g_lights
    std::vector<float> sw, texels;
} g_lgrid;
// a light the Vita's lightmap holds (track_light_file: word 14) - lit on karts / racers only. Not on Dragon Canyon: its world is the PC's
// environment, which takes no Vita lightmap, so those pools were on no surface at all (owner, 2026-12-15: "no teal light pools on the ground"
// in the cave - capture 1648: the crystal lamps #7 / #11, teal spots of reach 25, all objects-only; the frame the same before and after the
// light pass)
inline bool objects_only(const float* l) { return l[14] > 0.5f && !guest::gl_dragon_canyon(); }
void light_grid_build() {  // GL thread, g_lights_mu held
    LightGrid& G = g_lgrid;
    if (G.of == (const void*)g_lights.data() && G.count == g_lights.size()) return;
    G.of = g_lights.data(), G.count = g_lights.size(), G.ok = false;
    G.ids.clear();
    for (size_t i = 0; i < g_lights.size() && G.ids.size() < 16384; ++i)
        if (!objects_only(g_lights[i].data()) && g_lights[i][3] > 0.0f) G.ids.push_back((int)i);  // (objects-only lights: none, as the selection)
    G.lights = (int)G.ids.size();
    if (!G.lights) return;
    float lo[3] = {1e30f, 1e30f, 1e30f}, hi[3] = {-1e30f, -1e30f, -1e30f};
    for (int id : G.ids) {
        const auto& l = g_lights[(size_t)id];
        for (int k = 0; k < 3; ++k) lo[k] = std::min(lo[k], l[k] - l[3]), hi[k] = std::max(hi[k], l[k] + l[3]);
    }
    float cell = kLGridCell;
    int d[3];
    for (;;) {
        for (int k = 0; k < 3; ++k) d[k] = std::max(1, (int)std::ceil((hi[k] - lo[k]) / cell));
        if ((int64_t)d[0] * d[1] * d[2] <= 1500000) break;
        cell *= 1.25f;
    }
    const int64_t cells = (int64_t)d[0] * d[1] * d[2];
    std::unordered_map<int64_t, std::vector<std::pair<float, int>>> lists;
    for (int gi = 0; gi < G.lights; ++gi) {
        const auto& l = g_lights[(size_t)G.ids[(size_t)gi]];
        const float lum = 0.3f * l[4] + 0.59f * l[5] + 0.11f * l[6];
        int a[3], b[3];
        for (int k = 0; k < 3; ++k) {
            a[k] = std::max(0, (int)std::floor((l[k] - l[3] - lo[k]) / cell));
            b[k] = std::min(d[k] - 1, (int)std::floor((l[k] + l[3] - lo[k]) / cell));
        }
        for (int z = a[2]; z <= b[2]; ++z)
            for (int y = a[1]; y <= b[1]; ++y)
                for (int x = a[0]; x <= b[0]; ++x) {
                    float dd = 0.0f;  // the cell box's nearest point to the light
                    const int c3[3] = {x, y, z};
                    for (int k = 0; k < 3; ++k) {
                        const float c0 = lo[k] + c3[k] * cell, c1 = c0 + cell;
                        const float q = l[k] < c0 ? c0 - l[k] : l[k] > c1 ? l[k] - c1 : 0.0f;
                        dd += q * q;
                    }
                    dd = std::sqrt(dd);
                    if (dd >= l[3]) continue;
                    const float sc = std::pow(1.0f - dd / l[3], std::max(std::fmod(l[7], 16.0f), 1.0f)) * (0.05f + lum);  // (word 7 may carry the PC falloff start, x 16)
                    lists[x + (int64_t)d[0] * (y + (int64_t)d[1] * z)].push_back({-sc, gi});
                }
    }
    std::vector<uint8_t> tcell((size_t)((cells + 2047) / 2048 * 2048) * 4, 0), tlist;
    size_t fullest = 0, cut = 0, used = 0;
    std::vector<int64_t> order;
    for (const auto& kv : lists) order.push_back(kv.first);
    std::sort(order.begin(), order.end());
    for (int64_t c : order) {
        auto& l = lists[c];
        std::sort(l.begin(), l.end());
        fullest = std::max(fullest, l.size());
        if (l.size() > (size_t)kLGridK) cut += l.size() - kLGridK;
        const size_t n = std::min<size_t>(l.size(), kLGridK), off = tlist.size() / 4;
        for (size_t j = 0; j < n; ++j) {
            const int id = l[j].second;
            tlist.push_back((uint8_t)(id & 255)), tlist.push_back((uint8_t)(id >> 8)), tlist.push_back(0), tlist.push_back(255);
        }
        uint8_t* e = &tcell[(size_t)c * 4];
        e[0] = (uint8_t)(off & 255), e[1] = (uint8_t)((off >> 8) & 255), e[2] = (uint8_t)((off >> 16) & 255), e[3] = (uint8_t)n;
        ++used;
    }
    const size_t list_texels = tlist.size() / 4;
    tlist.resize(std::max<size_t>(1, (list_texels + 2047) / 2048) * 2048 * 4, 0);
    G.org[0] = lo[0], G.org[1] = lo[1], G.org[2] = lo[2], G.cell = cell, G.nx = d[0], G.ny = d[1], G.nz = d[2];
    G.cell_h = (int)((cells + 2047) / 2048), G.list_h = (int)(tlist.size() / 4 / 2048);
    if (G.cell_h > 16384 || G.list_h > 16384 || G.lights * 4 > 16384) { host_log("[lightgrid] too large: off\n"); return; }
    I prev = 0, active = 0;
    gl.glGetIntegerv(0x84E0, &active);
    gl.glActiveTexture(0x84C0);
    gl.glGetIntegerv(0x8069, &prev);
    auto make = [&](U& t, int w, int h, U type, const void* px) {
        if (!t) gl.glGenTextures(1, &t);
        gl.glBindTexture(0x0DE1, t);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600), gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);  // NEAREST
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F), gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);  // CLAMP_TO_EDGE
        gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, type, px);
    };
    make(G.tcell, 2048, G.cell_h, 0x1401, tcell.data());
    make(G.tlist, 2048, G.list_h, 0x1401, tlist.data());
    G.texels.assign((size_t)G.lights * 16, 0.0f);
    make(G.tlight, G.lights * 4, 1, 0x1406, G.texels.data());
    gl.glBindTexture(0x0DE1, (U)prev);
    gl.glActiveTexture((U)active);
    G.sw.assign((size_t)G.lights, 1.0f);
    G.ok = true;
    char b[260];
    std::snprintf(b, sizeof b, "[lightgrid] %d run-time lights: %dx%dx%d cells of %.0f units (%zu with lights), %zu list entries, fullest cell %zu, %zu light-cell pairs past %d cut\n",
                  G.lights, d[0], d[1], d[2], cell, used, list_texels, fullest, cut, kLGridK);
    host_log(b);
}
void light_grid_frame() {  // GL thread, g_lights_mu held: colours x zone gain x switch (faded), uploaded when changed
    LightGrid& G = g_lgrid;
    if (!G.ok) return;
    static auto last = std::chrono::steady_clock::now();
    const auto now = std::chrono::steady_clock::now();
    const float dt = std::min(0.1f, std::chrono::duration<float>(now - last).count());
    last = now;
    bool changed = false;
    for (int gi = 0; gi < G.lights; ++gi) {
        const auto& l = g_lights[(size_t)G.ids[(size_t)gi]];
        const bool on = !(l[15] > 0.5f && !switch_group_on((int)(l[15] + 0.5f)));
        float& w = G.sw[(size_t)gi];
        const float t = on ? 1.0f : 0.0f;
        const float nw = w < t ? std::min(t, w + dt / kLGridSwitchS) : std::max(t, w - dt / kLGridSwitchS);
        w = nw;
        const float zg = zone_lamp_gain(l.data()) * nw;
        const float v[16] = {l[0], l[1], l[2], l[3], l[4] * zg, l[5] * zg, l[6] * zg, l[7], l[8], l[9], l[10], l[12], l[11], 0.0f, 0.0f, 0.0f};
        float* q = &G.texels[(size_t)gi * 16];
        if (std::memcmp(q, v, sizeof v) != 0) changed = true, std::memcpy(q, v, sizeof v);
    }
    if (!changed) return;
    I prev = 0, active = 0;
    gl.glGetIntegerv(0x84E0, &active);
    gl.glActiveTexture(0x84C0);
    gl.glGetIntegerv(0x8069, &prev);
    gl.glBindTexture(0x0DE1, G.tlight);
    gl.glTexImage2D(0x0DE1, 0, 0x1908, G.lights * 4, 1, 0, 0x1908, 0x1406, G.texels.data());
    gl.glBindTexture(0x0DE1, (U)prev);
    gl.glActiveTexture((U)active);
}
bool g_lamps_after = false;  // (set_track: Dragon Canyon)
// Samba Studios (classic_d): the lamps after the shadow / AO composite, in linear light on the surfaces' pre-shade colour (the PC's shadows only
// block the sun) - from the LAMPS AFTER SHADE A/B, owner 2026-12-18; without Dragon Canyon's other rules (its exclusions, GI on the lamps)
bool g_lamps_post = false;
bool g_samba_start_box = false;  // (Samba Studios' start-area exposure box - its own, not every g_lamps_post track)
bool g_roulette_start_box = false;  // (Roulette Road's start straight: see update_exposure)
float g_roulette_start = 0.0f;  // (how far into it the camera is, 0 - 1)
constexpr float kStartAreaExposure = 0.5f;  // (Samba Studios' start area: see update_exposure)
}  // namespace
bool auto_exposure_on();
void lamp_pre_copy();  // (below, with the blit - ssao scope)
namespace {
// the scene before the shadow / AO composite, for the lamps (Dragon Canyon - owner, 2026-12-16: the cave's light "just looks like colored
// circles rather than washing the ground in a natural way": taps 1648 / 1649 - the floor 0.227 0.165 0.094 before the composite, 0.031
// 0.020 0.012 after it (the roof's shadow), the lamps then added light x kLightAlbedo flat on near black = teal discs. Now the lamps light
// the floor's own unshadowed colour x 0.5 (its albedo with the sun's light taken out, roughly) - the rock's texture and colour lit)
U g_lpre_tex = 0, g_lpre_fb = 0;
I g_lpre_w = 0, g_lpre_h = 0;
bool g_lpre_ok = false, g_lpre_failed = false;
constexpr float kLampPreAlbedo = 0.5f;
// AO radius / strength: Dragon Canyon its own (the AO page's), every other track the AO approved 2026-12-09 (owner, 2026-12-16)
// (+ Ocean View 2026-12-16 - owner: "the new AO" as on its base swap, with its tuning there: range x 0.5, strength x 0.7)
bool ao_new() { return guest::gl_dragon_canyon() || guest::gl_ov_track() || guest::gl_pcb_track(); }
// the PC's own SSAO (AO_PCX; analysis/ssao.md), each track with its PC level data's values - owner, 2026-12-29: Dragon Canyon ("Can we make it accurate
// now?", "Looks great!"), then "Do the other tracks". Folders are the runtime's: classic_d = Samba Studios, samba = Sunshine Tour. No row (menus): the old AO
struct PcAo { const char* track; float r1, r2; float tint[3]; };  // radius of the lower / upper four samples (0: the PC has it off), TintColour
constexpr PcAo kPcAo[] = {
    {"panzerdragoon", 0.3f, 0.3f, {0.396f, 0.263f, 0.0f}},   {"seasidehill2", 0.3f, 0.3f, {0.086f, 0.153f, 0.243f}},
    {"burningrangers", 0.3f, 0.3f, {0.133f, 0.329f, 0.18f}}, {"shinobi", 0.3f, 0.3f, {0.333f, 0.278f, 0.0f}},
    {"afterburner", 0.3f, 0.3f, {0.118f, 0.239f, 0.369f}},   {"classic_d", 1.0f, 0.5f, {0.125f, 0.196f, 0.361f}},
    {"monkeyball", 0.3f, 0.3f, {0.098f, 0.239f, 0.388f}},    {"billyhatcher", 0.3f, 0.3f, {0.071f, 0.173f, 0.416f}},
    {"goldenaxe", 0.3f, 0.3f, {0.482f, 0.231f, 0.0f}},       {"jetsetradio", 0.3f, 0.3f, {0.0f, 0.463f, 0.769f}},
    {"houseofthedead", 0.3f, 0.3f, {0.2f, 0.125f, 0.361f}},  {"starlightcarnival", 0.3f, 0.3f, {0.0f, 0.071f, 0.482f}},
    {"allstarfinale", 0.3f, 0.3f, {0.102f, 0.184f, 0.384f}}, {"outrun", 0.3f, 0.3f, {0.376f, 0.408f, 0.565f}},
    {"skiesofarcadia", 0.3f, 0.3f, {0.416f, 0.18f, 0.071f}}, {"skysanctuary", 0.3f, 0.3f, {0.298f, 0.373f, 0.486f}},
    {"classic_a", 0.3f, 0.3f, {0.298f, 0.082f, 0.035f}},     {"classic_b", 0.3f, 0.3f, {0.376f, 0.306f, 0.463f}},
    {"classic_c", 0.3f, 0.3f, {0.231f, 0.341f, 0.537f}},     {"samba", 0.3f, 0.3f, {0.0f, 0.0f, 0.0f}},
    {"nights", 0.0f, 0.0f, {0.0f, 0.0f, 0.0f}},
};
std::atomic<const PcAo*> g_pc_ao{nullptr};
bool ao_pcx() { return g_pc_ao.load() != nullptr; }
float ao_radius_now() { return ao_new() ? host_config().ssao_radius : host_config().ssao_radius_base; }
float ao_strength_now() { return ao_pcx() || ao_new() ? host_config().ssao_strength * (!ao_pcx() && (guest::gl_ov_track() || guest::gl_pcb_track()) ? 0.7f : 1.0f) : host_config().ssao_strength_base; }
// this frame's AO (g_ao_tex[0]) with its history (kFsAoHist): the texture to composite, 0 without
U ao_history() {
    float inv[16], cam[3];
    if (g_aoh_failed || std::lround(host_config().aa_mode) >= 4 || !shadows::invert_view_proj(g_frame_vp.data(), inv, cam)) return g_aoh_ok = false, 0;
    if (!g_aoh_prog && !(g_aoh_prog = link(kFsAoHist))) return g_aoh_failed = true, 0;
    if (g_aoh_w != g_aw || g_aoh_h != g_ah) {
        for (int k = 0; k < 2; ++k) {
            if (g_aoh_tex[k]) gl.glDeleteTextures(1, &g_aoh_tex[k]);
            if (!g_aoh_fb[k]) gl.glGenFramebuffers(1, &g_aoh_fb[k]);
            g_aoh_tex[k] = make_target_tex(g_aw, g_ah, 0x1908, 0x8D61, 0x2600);  // half float: small steps still add up
            gl.glBindFramebuffer(0x8D40, g_aoh_fb[k]);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_aoh_tex[k], 0);
        }
        const bool ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        g_aoh_w = g_aw, g_aoh_h = g_ah, g_aoh_ok = false, g_aoh_failed = !ok;
        host_log("[ssao] AO history " + std::to_string(g_aw) + "x" + std::to_string(g_ah) + (ok ? "\n" : " incomplete: off\n"));
        if (!ok) return 0;
    }
    const bool have = g_aoh_ok && g_fx_frame - g_aoh_frame <= 2;
    const int out = g_aoh_cur ^ 1;
    float flip[4];
    shadows::buffer_flip(flip);
    gl.glBindFramebuffer(0x8D40, g_aoh_fb[out]);
    gl.glUseProgram(g_aoh_prog);
    const U tex[3] = {g_ao_tex[0], g_aoh_tex[g_aoh_cur], g_depth_tex};
    const char* nm[3] = {"u_ao", "u_hist", "u_depth"};
    for (int k = 0; k < 3; ++k) {
        gl.glActiveTexture(0x84C0 + (U)k), gl.glBindTexture(0x0DE1, tex[k]);
        gl.glUniform1i(gl.glGetUniformLocation(g_aoh_prog, nm[k]), k);
    }
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_aoh_prog, "u_inv_vp"), 1, 0, inv);
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_aoh_prog, "u_prev_vp"), 1, 0, have ? g_aoh_vp.data() : g_frame_vp.data());
    gl.glUniform4fv(gl.glGetUniformLocation(g_aoh_prog, "u_flip"), 1, flip);
    const float size[4] = {(float)g_aw, (float)g_ah, 1.0f / (float)g_aw, 1.0f / (float)g_ah};
    const float ht[4] = {1.0f / (float)g_w, 1.0f / (float)g_h, 1.0f / 2000.0f, have ? 0.1f : 1.0f};
    gl.glUniform4fv(gl.glGetUniformLocation(g_aoh_prog, "u_size"), 1, size);
    gl.glUniform4fv(gl.glGetUniformLocation(g_aoh_prog, "u_ht"), 1, ht);
    float pos[30] = {}, rc[40] = {};
    const int nr = guest::gl_racer_positions(pos, 10);
    for (int k = 0; k < nr; ++k) std::memcpy(rc + 4 * k, pos + 3 * k, 12), rc[4 * k + 3] = 1.0f;
    gl.glUniform4fv(gl.glGetUniformLocation(g_aoh_prog, "u_racer"), 10, rc);
    gl.glUniform1f(gl.glGetUniformLocation(g_aoh_prog, "u_hmode"), g_mode == 2 ? 1.0f : 0.0f);
    gl.glDrawArrays(4, 0, 3);
    for (int k = 2; k >= 0; --k) gl.glActiveTexture(0x84C0 + (U)k), gl.glBindTexture(0x0DE1, 0);
    g_aoh_cur = out, g_aoh_ok = true, g_aoh_frame = g_fx_frame, g_aoh_vp = g_frame_vp;
    return g_aoh_tex[out];
}
// auto exposure: the switch (AUTO EXPOSURE), or always on Dragon Canyon - owner, 2026-12-15: "this is giving the bright sun hitting the ground
// feel ive been looking for", the cave "resolved" (its key / range set in gles_host gl_tonemap_set_track)
// Dragon Canyon's shade floor (2026-12-12, run auto_1212o: the black road - [effectstep] sun shares 0.9-1.0 at the dark points, so the
// composite's (1 - s) x 0.10 left 0.3-1 % of the pixel; the PC video frame 7:05: shaded road 0.024-0.026 against sunlit 0.57, 4-5 %)
float g_shadow_floor = 0.0f;
void draw_lights() {
    if (gl_lightdiag_no_lamps()) return;  // (light breakdown: no lamps - the run-time lamp pass too, 2026-12-18 Samba)
    if (std::lround(host_config().light_debug) == 1) return;  // (LIGHT DEBUG 1: no run-time light pass)
    std::array<float, 16> sel[kMaxLights];
    int n = 0;
    float inv[16], cam[3], fwd[3];
    if (!shadows::invert_view_proj(g_frame_vp.data(), inv, cam, fwd)) return;
    {
        std::lock_guard<std::mutex> lk(g_lights_mu);
        if (g_lights.empty()) return;
        light_grid_build();
        light_grid_frame();
        // the nearest lights whose range reaches within 400 units of the camera, not wholly behind it
        std::vector<std::pair<float, int>> order;
        for (size_t i = 0; i < g_lights.size(); ++i) {
            const auto& l = g_lights[i];
            // objects-only lights (the lightmap holds them): spotlights of small reach only - every baked lamp on karts
            // washed them out white at Samba Studios' start (owner, 2026-11-12, captures 4107-4273); its hangar spots
            // reach 20, one flood light 300
            // ... and none at all now: here a light reaches an object evenly (no facing term), so the kart and racer changed
            // hue as a whole in the pool (owner, 2026-11-12); the object shaders' own PC lamps light them instead
            // (gles_host kart_lights_update: the lamps that reach the kart chosen first)
            if (objects_only(l.data())) continue;
            if (l[15] > 0.5 && !switch_group_on((int)(l[15] + 0.5))) continue;  // its folder (Samba Studios' lap lighting, ...) switched off
            float dx = l[0] - cam[0], dy = l[1] - cam[1], dz = l[2] - cam[2];
            float d = std::sqrt(dx * dx + dy * dy + dz * dz) - l[3];
            if (dx * fwd[0] + dy * fwd[1] + dz * fwd[2] < -l[3]) continue;
            if (d < 400.0f) order.push_back({d, (int)i});
        }
        std::sort(order.begin(), order.end());
        // faded in and out over kLightFade s instead of switched (owner, 2026-12-01, Burning Rangers: "almost all the same
        // lamps still pop in" after the lamp grid - this pass takes the nearest 32 of the track's 620 and was full in every
        // log line, so the 33rd, a few tens of units away in the halls, switched on as it ranked in): the nearest
        // kLightWanted are wanted (each fades toward 1), the rest of the slots go to lights still fading out (toward 0)
        static std::unordered_map<int, float> fade;
        static const void* fade_of = nullptr;  // (the track's light list: indices into another are dropped)
        if (fade_of != (const void*)g_lights.data()) fade.clear(), fade_of = g_lights.data();
        static auto last = std::chrono::steady_clock::now();
        const auto now = std::chrono::steady_clock::now();
        const float step = std::min(0.25f, std::chrono::duration<float>(now - last).count()) / kLightFade;
        last = now;
        std::unordered_set<int> want;
        for (size_t k = 0; k < order.size() && (int)want.size() < kLightWanted; ++k) want.insert(order[k].second);
        for (int i : want) fade.emplace(i, 0.0f);
        std::vector<std::pair<float, int>> going;
        for (auto it = fade.begin(); it != fade.end();) {
            const bool w = want.count(it->first) != 0;
            it->second = std::clamp(it->second + (w ? step : -step), 0.0f, 1.0f);
            if (!w && it->second <= 0.0f) { it = fade.erase(it); continue; }
            if (!w) going.push_back({-it->second, it->first});
            ++it;
        }
        std::sort(going.begin(), going.end());
        auto take = [&](int i) {
            sel[n] = g_lights[(size_t)i];
            const float f = fade[i];
            for (int k = 4; k < 7; ++k) sel[n][k] *= f;
            ++n;
        };
        for (auto& o : order) {
            if (n == kLightWanted) break;
            if (want.count(o.second)) take(o.second);
        }
        for (auto& g : going) {
            if (n == kMaxLights) break;
            take(g.second);
        }
        for (auto it = fade.begin(); it != fade.end();) {  // (no slot left: gone at once - the farthest of those leaving)
            bool used = false;
            for (int k = 0; k < n && !used; ++k) used = std::memcmp(sel[k].data(), g_lights[(size_t)it->first].data(), 4 * sizeof(float)) == 0;
            it = used ? std::next(it) : fade.erase(it);
        }
    }
    // the first frame of a track with run-time lights runs the pass once even with none in reach yet - one dummy light
    // a million units away, no colour, reaching nothing (owner, 2026-11-01: a 72 ms frame shortly after GO, when the
    // first light came in reach and the pass made its buffer and drew with it for the first time; the intro hides it)
    static bool warmed = false;
    if (!n && !warmed && !g_lights_failed) {
        sel[0].fill(0.0f);
        sel[0][0] = 1.0e6f, sel[0][3] = 1.0f;
        n = 1;
    }
    if (!n || g_lights_failed) return;
    warmed = true;
    if (!g_prog_lights) {
        g_prog_lights = link(kFsLights);
        g_prog_light_apply = link(kFsLightApply);
        if (!g_prog_lights || !g_prog_light_apply) {
            g_lights_failed = true;
            return;
        }
    }
    float lp[4 * kMaxLights], lc[4 * kMaxLights], ld[4 * kMaxLights], li[4 * kMaxLights] = {};
    for (int i = 0; i < n; ++i) {
        const auto& l = sel[i];
        for (int k = 0; k < 4; ++k) lp[4 * i + k] = l[k], lc[4 * i + k] = l[4 + k];
        {   // the lighting zone's lamp gain at the light (TRACK_ZONES; as the PC lamps in the track and object shaders)
            const float zg = zone_lamp_gain(l.data());
            for (int k = 0; k < 3; ++k) lc[4 * i + k] *= zg;
        }
        if (objects_only(l.data())) lp[4 * i + 3] = -l[3];  // objects only (the lightmap holds it; tools/saartplus_build.py track_light_file)
        ld[4 * i] = l[8], ld[4 * i + 1] = l[9], ld[4 * i + 2] = l[10], ld[4 * i + 3] = l[12];
        li[4 * i] = l[11];
    }
    li[1] = 1.0f / (float)g_h;
    li[2] = (float)((g_w + 1) / 2), li[3] = (float)((g_h + 1) / 2);  // light buffer size (kFsLights)
    float flip[4];
    shadows::buffer_flip(flip);
    float par[4] = {(float)n, host_config().light_gain, gl_lamps_unrolled() ? 1.0f : 0.0f, 1.0f};
    static int logged = 0;
    if (logged++ % 600 == 0) {
        char b[200];
        std::snprintf(b, sizeof b, "[lights] frame pass: %d lights near camera %.1f %.1f %.1f (nearest at %.1f %.1f %.1f, range %.1f)\n",
                      n, cam[0], cam[1], cam[2], sel[0][0], sel[0][1], sel[0][2], sel[0][3]);
        host_log(b);
    }
    const float ucam[4] = {cam[0], cam[1], cam[2], 1.0f / (float)g_w};
    const I lw = (g_w + 1) / 2, lh = (g_h + 1) / 2;
    if (!g_light_fb || lw != g_lw || lh != g_lh) {
        if (g_light_fb) gl.glDeleteFramebuffers(1, &g_light_fb);
        if (g_light_tex) gl.glDeleteTextures(1, &g_light_tex);
        g_light_tex = make_target_tex(lw, lh, 0x1908, 0x1401, 0x2601);  // RGBA8, linear
        gl.glGenFramebuffers(1, &g_light_fb);
        gl.glBindFramebuffer(0x8D40, g_light_fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_light_tex, 0);
        g_lw = lw, g_lh = lh;
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            host_log("[lights] light buffer incomplete: lights off\n");
            g_lights_failed = true;
            return;
        }
        char b[80];
        std::snprintf(b, sizeof b, "[lights] light buffer %dx%d\n", lw, lh);
        host_log(b);
    }
    // 1. the lights at half resolution (the depth texture is only sampled; the scene framebuffer is untouched)
    I scene_col = 0;
    {
        I type = 0;
        gl.glBindFramebuffer(0x8D40, g_scene_fb);
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
        if (type == 0x1702) gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &scene_col);
    }
    gl.glBindFramebuffer(0x8D40, g_light_fb);
    gl.glViewport(0, 0, lw, lh);
    gl.glDisable(0x0BE2);
    gl.glUseProgram(g_prog_lights);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_depth_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_lights, "u_depth"), 0);
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_prog_lights, "u_inv_vp"), 1, 0, inv);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_flip"), 1, flip);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_par"), 1, par);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_cam"), 1, ucam);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_lp"), kMaxLights, lp);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_lc"), kMaxLights, lc);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_ld"), kMaxLights, ld);
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_li"), kMaxLights, li);
    // (Dragon Canyon: the track only - owner, 2026-12-15, captures 7448 / 7501 / 1952: the karts' "hue of the entire kart" changed in the lamps,
    // "raised blacks": this pass lights objects evenly (0.6, no facing) plus light x kLightAlbedo; their own shaders take the same lamps with
    // the facing term. The lamps reach this pass through the grid (u_gon), so one switch, not a per-lamp flag)
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_lights, "u_sonly"), guest::gl_dragon_canyon() ? 1.0f : 0.0f);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, (U)scene_col);
    gl.glActiveTexture(0x84C0);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_lights, "u_scene"), 1);
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_lights, "u_tagged"), scene_col && shadows::scene_tagged() ? 1.0f : 0.0f);
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_lights, "u_excl"), g_lamps_after ? 1.0f : 0.0f);  // (Dragon Canyon)
    {   // the GI volume on units 5-7 (Dragon Canyon; the effects unbind 1-15 afterwards, the scene draws rebind it - gles_host gi_bind)
        unsigned gt[3] = {0, 0, 0};
        float gmn[4], gdm[4], gik[3];
        const bool gion = g_lamps_after && guest::gl_gi_volume(gt, gmn, gdm, gik);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_lights, "u_gion"), gion ? 1.0f : 0.0f);
        if (gion) {
            const char* nm[3] = {"u_gi0", "u_gi1", "u_gi2"};
            for (int c = 0; c < 3; ++c) {
                gl.glActiveTexture(0x84C5 + (U)c);
                gl.glBindTexture(0x0DE1, (U)gt[c]);
                gl.glUniform1i(gl.glGetUniformLocation(g_prog_lights, nm[c]), 5 + c);
            }
            gl.glActiveTexture(0x84C0);
            gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_gimin"), 1, gmn);
            gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_gidim"), 1, gdm);
            gl.glUniform3fv(gl.glGetUniformLocation(g_prog_lights, "u_gik"), 1, gik);
        }
    }
    const LightGrid& LG = g_lgrid;
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_lights, "u_gon"), LG.ok ? 1.0f : 0.0f);
    if (LG.ok) {
        const float gmin[4] = {LG.org[0], LG.org[1], LG.org[2], LG.cell}, gdim[4] = {(float)LG.nx, (float)LG.ny, (float)LG.nz, 1.0f / (float)LG.cell_h},
                    glh[4] = {1.0f / (float)LG.list_h, 1.0f / (float)(LG.lights * 4), 0.0f, 0.0f};
        gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_gmin"), 1, gmin);
        gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_gdim"), 1, gdim);
        gl.glUniform4fv(gl.glGetUniformLocation(g_prog_lights, "u_glh"), 1, glh);
        const U tex[3] = {LG.tcell, LG.tlist, LG.tlight};
        const char* names[3] = {"u_gcell", "u_glist", "u_glight"};
        for (int k = 0; k < 3; ++k) {
            gl.glActiveTexture(0x84C2 + (U)k);
            gl.glBindTexture(0x0DE1, tex[k]);
            gl.glUniform1i(gl.glGetUniformLocation(g_prog_lights, names[k]), 2 + k);
        }
        gl.glActiveTexture(0x84C0);
    }
    gl.glDrawArrays(4, 0, 3);
    if (LG.ok) {
        for (int k = 0; k < 3; ++k) gl.glActiveTexture(0x84C2 + (U)k), gl.glBindTexture(0x0DE1, 0);
        gl.glActiveTexture(0x84C0);
    }
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, 0);
    gl.glActiveTexture(0x84C0);
    // 2. applied to the scene: rgb = light x scene + scene, then rgb += light x kLightAlbedo; alpha kept
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, 0, 0);  // the depth is sampled (upsampling): detached meanwhile
    gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, 0, 0);
    gl.glViewport(0, 0, g_w, g_h);
    gl.glUseProgram(g_prog_light_apply);
    gl.glBindTexture(0x0DE1, g_light_tex);  // unit 0; the depth on unit 1
    gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);  // the texels are weighted by hand: nearest
    gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_light_apply, "u_light"), 0);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, g_depth_tex);
    gl.glActiveTexture(0x84C0);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_light_apply, "u_depth"), 1);
    const float usize[4] = {(float)lw, (float)lh, 1.0f / (float)g_w, 1.0f / (float)g_h};
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_light_apply, "u_size"), 1, usize);
    float apar[4] = {0, 0, 0, 1.0f};
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_light_apply, "u_par"), 1, apar);
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_light_apply, "u_preon"), 0.0f);
    gl.glEnable(0x0BE2);
    gl.glBlendEquationSeparate(0x8006, 0x8006);
    gl.glBlendFuncSeparate(0x0306, 1, 0, 1);
    gl.glDrawArrays(4, 0, 3);
    // (+ LIGHT DEBUG 49 LAMPS AFTER SHADE - owner, 2026-12-18, Samba's moon set: "i can finally see the ground lamp its just too weak": the lamps
    // on the surfaces' own colour from before the shade, x kLampPreAlbedo 0.5, not a flat 0.05 on the near-black shaded scene)
    const bool pre = (g_lamps_post || (false && g_lamps_after)) && g_lpre_ok;  // (off: owner, 2026-12-16 - "still same"; the pools' hard edge was the falloff)
    apar[3] = pre ? kLampPreAlbedo : kLightAlbedo;
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_light_apply, "u_par"), 1, apar);
    if (pre) {
        gl.glActiveTexture(0x84C2);
        gl.glBindTexture(0x0DE1, g_lpre_tex);
        gl.glActiveTexture(0x84C0);
        gl.glUniform1i(gl.glGetUniformLocation(g_prog_light_apply, "u_pre"), 2);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_light_apply, "u_preon"), 1.0f);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_light_apply, "u_lunit"), guest::gl_pc_lamp_unit() * guest::gl_track_lamp_gain());  // (x the track's lamp strength, TRACK_TONE)
    }
    gl.glBlendFuncSeparate(1, 1, 0, 1);
    gl.glDrawArrays(4, 0, 3);
    if (pre) {
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_light_apply, "u_preon"), 0.0f);
        gl.glActiveTexture(0x84C2);
        gl.glBindTexture(0x0DE1, 0);
        gl.glActiveTexture(0x84C0);
    }
    gl.glDisable(0x0BE2);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, 0);
    gl.glActiveTexture(0x84C0);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, g_depth_tex, 0);
    gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, g_depth_tex, 0);
    gl.glBindTexture(0x0DE1, 0);
}

// ---- Vita auto exposure (owner, 2026-10-26: "exposure is too high" on Shibuya after the Vita tone map) ----
// The Vita's ToneMapper adapts its exposure: key 0.2 (ExposureKeyValue +0xe4), clamped to Minimum / Maximum_Exposure
// (+0xd0 / +0xd4: 0.3 / 4 on most tracks), AdaptSpeed (+0xa4: 3-5). Here: the scene (opaque part, at the end of the
// opaque draws) -> 64x64 log-luminance (linear light: (colour x 2)^2.2, the same space as the tone map) -> mip chain ->
// its 1x1 level = log average; a 1x1 ping-pong pair adapts exposure = clamp(key / average) at 1 - exp(-speed / 60) a
// frame. The tone-map pass (gles_host.cpp saart_filmic) multiplies it in (texture unit 7, exposure_texture()).
const char* kFsLogLum = R"(
precision highp float;
uniform sampler2D u_scene;
uniform sampler2D u_depth;
uniform float u_dark;   // the luminance floor per pixel (0: none)
uniform vec3 u_lumw;    // the channel weights (set_pc_meter_weights)
uniform float u_nosky;  // 1: the sky left out (r = log x weight, g = weight; the average = r / g after the mips)
varying vec2 v_uv;
void main() {
    vec4 t = texture2D(u_scene, v_uv);
    // (a kart's lit screen - Ryo's, the tag 2.7 / 255 of gl_shadows alpha_begin - sits where most tracks' meter reads, the middle: lit, it darkened all
    // of Death Egg, 2026-12-25. The scene to either side of the kart read in its place)
    if (t.a > 0.01054 && t.a < 0.01064) t.rgb = sqrt(max(texture2D(u_scene, v_uv - vec2(0.2, 0.0)).rgb, vec3(0.0)) * max(texture2D(u_scene, v_uv + vec2(0.2, 0.0)).rgb, vec3(0.0)));
    vec3 c = pow(max(t.rgb * 2.0, vec3(0.0)), vec3(2.2));
    // (u_dark: a floor under each pixel's luminance in the log average - Samba Studios, owner 2026-12-19: "even after GO the exposure doesnt
    // settle": at 3 (sunlit tiles) 0.86 -> 0.58, correct; after GO the shaded walls / studio mouth near black (no GI data there) pulled the log
    // average to 0.25 - 0.39 -> 1.0 - 1.5, the sun blown out; a few black pixels no longer rule it)
    float l = log(max(dot(c, u_lumw), max(u_dark, 1e-4)));
    // (owner, 2026-12-14: auto exposure "too jumpy and cant seem to settle for certain sections" - [exposure] in the canyon 0.26 - 0.75 within
    // seconds as the sky came in and out of view)
    float w = u_nosky > 0.5 && texture2D(u_depth, v_uv).r >= 0.999999 ? 0.0 : 1.0;
    gl_FragColor = vec4(l * w, w, 0.0, 1.0);
}
)";
const char* kFsAdapt = R"(
precision highp float;
uniform sampler2D u_log;
uniform sampler2D u_prev;
uniform vec4 u_par;   // key, min, max, rate (0..1 this frame)
uniform float u_floor;  // a scene average under this: the exposure held (0: never)
uniform vec3 u_tame;    // strength (0: off), reference exposure, area bias
uniform float u_pc;     // 1: adapted as the PC (set_pc_meter)
varying vec2 v_uv;
void main() {
    vec4 lg = texture2D(u_log, vec2(0.5), 10.0);
    // (that reads the middle texels only: a constant coordinate has no gradient, so the bias never reaches the 1 x 1 level - Sunshine Tour, owner 2026-12-23, tap
    // 2064 "too dim": meter 0.92, the whole picture 0.26, the middle 1.06; exposure 0.40 where the PC's road needs ~1.0. The PC averages the whole picture
    // (0074dbf0): so here with u_pc. The other auto exposure tracks were approved on the middle reading and keep it)
    if (u_pc > 0.5) {
        lg = vec4(0.0);
        for (int j = 0; j < 32; ++j)
            for (int i = 0; i < 32; ++i) lg += texture2D(u_log, (vec2(float(i), float(j)) + 0.5) / 32.0);  // (2 x 2 texels a tap: all 64 x 64)
        lg /= 1024.0;
    }
    float avg = exp(lg.g > 1e-3 ? lg.r / lg.g : lg.r);
    float target = clamp(u_par.x / max(avg, 1e-4), u_par.y, u_par.z);
    // (u_tame: x strength, y the reference exposure - only part of the way from the reference toward the full adaptation; z an area bias -
    // Samba Studios, owner 2026-12-19: "tame auto exposure and lower it in the intro area")
    if (u_tame.x > 0.0) target = clamp(u_tame.y * pow(target / u_tame.y, u_tame.x) * u_tame.z, u_par.y, u_par.z);
    vec4 p = texture2D(u_prev, vec2(0.5));
    if (p.r > 0.0 && avg < u_floor) { gl_FragColor = p; return; }  // (u_floor 0: unused since 2026-12-19)
    // (a dead zone: within 15 % of the exposure in use it stays - no chasing of small changes of view)
    if (u_pc < 0.5 && p.r > 0.0 && abs(log(target / p.r)) < 0.15) target = p.r;
    float e = p.r > 0.0 ? mix(p.r, target, u_par.w) : target;
    // (the PC, shader 0074bdb0: the clamped luminance is smoothed, exposure = key / it - so 1 / exposure moves evenly: quick to darken, slow to open)
    if (u_pc > 0.5 && p.r > 0.0) e = 1.0 / mix(1.0 / p.r, 1.0 / target, u_par.w);
    // a: the adapted (smoothed) scene luminance, unclamped, for the blue shift (gles_host.cpp saart_filmic)
    float la = p.r > 0.0 ? mix(p.a, avg, u_par.w) : avg;
    gl_FragColor = vec4(e, avg, target, la);
}
)";
U g_prog_loglum = 0, g_prog_adapt = 0, g_lum_tex = 0, g_lum_fb = 0, g_exp_tex[2] = {0, 0}, g_exp_fb[2] = {0, 0};
int g_exp_cur = 0;
bool g_exp_failed = false;
std::atomic<uint32_t> g_exposure_out{0};
std::atomic<bool> g_auto_exp{false};  // (the track's tonemap file asks for it - saartplus_build AUTO_EXPOSURE_TRACKS; set_auto_exposure)
std::atomic<bool> g_meter_late{false};  // (set_meter_late)
std::atomic<bool> g_pc_meter{false};    // (set_pc_meter)
std::atomic<bool> g_pc_weights{false};  // (set_pc_meter_weights)
float g_exp_par[4] = {0.2f, 0.3f, 4.0f, 3.0f};  // key, min, max, adapt speed (set_exposure_params)
std::mutex g_exp_mu;

void update_exposure(U scene_tex) {
    if (g_exp_failed || !scene_tex) return;
    if (!g_prog_loglum) {
        g_prog_loglum = link(kFsLogLum);
        g_prog_adapt = link(kFsAdapt);
        if (!g_prog_loglum || !g_prog_adapt) { g_exp_failed = true; return; }
        g_lum_tex = make_target_tex(64, 64, 0x1908, 0x8D61, 0x2601);  // RGBA half float
        gl.glBindTexture(0x0DE1, g_lum_tex);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2701);  // LINEAR_MIPMAP_NEAREST
        gl.glGenerateMipmap(0x0DE1);
        gl.glGenFramebuffers(1, &g_lum_fb);
        gl.glBindFramebuffer(0x8D40, g_lum_fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_lum_tex, 0);
        bool ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        for (int i = 0; i < 2 && ok; ++i) {
            g_exp_tex[i] = make_target_tex(1, 1, 0x1908, 0x8D61, 0x2600);
            gl.glGenFramebuffers(1, &g_exp_fb[i]);
            gl.glBindFramebuffer(0x8D40, g_exp_fb[i]);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_exp_tex[i], 0);
            ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        }
        if (!ok) { host_log("[exposure] half-float targets incomplete: auto exposure off\n"); g_exp_failed = true; return; }
        host_log("[exposure] auto exposure on\n");
    }
    float par[4];
    {
        std::lock_guard<std::mutex> lk(g_exp_mu);
        std::memcpy(par, g_exp_par, sizeof par);
    }
    const bool pcm = g_pc_meter.load(std::memory_order_relaxed);
    // (pcm: the PC's 1 - 2^(-0.874 dt), dt x AdaptSpeed)
    float rate = 1.0f - std::exp(-par[3] * (pcm ? 0.606f : 0.25f) / 60.0f);  // (x 0.25: settling in ~1.3 s, not 0.33 - the jumpiness)
    const float hold = 0.0f;  // (the pre-race instant mode / fade hold / GO latch withdrawn 2026-12-19 - owner: "sounds like a bandaid")
    gl.glBindFramebuffer(0x8D40, g_lum_fb);
    gl.glViewport(0, 0, 64, 64);
    gl.glUseProgram(g_prog_loglum);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, scene_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_loglum, "u_scene"), 0);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, g_depth_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_loglum, "u_depth"), 1);
    // (the sky counted on the per-track auto exposure tracks - Samba Studios, owner 2026-12-19: "during countdown on 3 the lighting looks
    // perfect, otherwise its blown out" - tap 4463 at 3: average 0.90 -> exposure 0.59; the rest of the intro 1.2 - 2.5: with the sky left out
    // (Dragon Canyon's choice, its jumpiness) an outdoor view's bright sky did not hold the exposure down. Views without sky unchanged)
    // (the PC's 0074ffa0: dot(colour, 0.45 0.7154 0.3) - warm sand and blue sky read 1.4 - 1.8 x brighter than by Rec. 709. OutRun Bay only: the tracks
    // approved on the other weights keep them)
    static const float kPcW[3] = {0.45f, 0.7154f, 0.3f}, kRecW[3] = {0.2126f, 0.7152f, 0.0722f};
    gl.glUniform3fv(gl.glGetUniformLocation(g_prog_loglum, "u_lumw"), 1, g_pc_weights.load(std::memory_order_relaxed) ? kPcW : kRecW);
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_loglum, "u_nosky"), g_depth_tex && !pcm ? 1.0f : 0.0f);  // (the sky counted on Samba for part of 2026-12-19 - withdrawn, a guess)
    // (the 0.05 floor withdrawn 2026-12-19 on Samba - a guess, the cause there the GI's empty points; on Galactic Parade, 2026-12-20 - owner:
    // "Whole map needs to be toned down brightness wise", PC 109797: '[exposure] average luminance 0.0001 -> target 3.000' - the black space
    // ruled the log average and pinned the exposure at its ceiling: a floor of 0.05 a pixel there)
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_loglum, "u_dark"), 0.0f);  // (Galactic Parade's 0.05 withdrawn 2026-12-20 with its auto exposure)
    gl.glDrawArrays(4, 0, 3);
    gl.glBindTexture(0x0DE1, 0);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_lum_tex);
    gl.glGenerateMipmap(0x0DE1);
    // (the per-frame flash check read the last frame's luminance here - removed after it showed no scene jumps:
    // the glReadPixels each frame cost hitches)
    const int nxt = g_exp_cur ^ 1;
    gl.glBindFramebuffer(0x8D40, g_exp_fb[nxt]);
    gl.glViewport(0, 0, 1, 1);
    gl.glUseProgram(g_prog_adapt);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, g_exp_tex[g_exp_cur]);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, g_lum_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_adapt, "u_log"), 0);
    gl.glUniform1i(gl.glGetUniformLocation(g_prog_adapt, "u_prev"), 1);
    // Roulette Road's start / finish straight: how far into it the camera is, faded over 30 units at the ends (gles_host kRouletteStartGain). Its tiles end at
    // z ~-350, before the arrow ramp; upright cameras only: the lap comes back upside down along the purple ceiling, 12 units above the same road
    g_roulette_start = 0.0f;
    if (float inv[16], cam[3], fwd[3]; g_roulette_start_box && shadows::invert_view_proj(g_frame_vp.data(), inv, cam, fwd)) {
        const float lo[3] = {-45.0f, -25.0f, -322.0f}, hi[3] = {35.0f, 20.0f, -225.0f};
        float d2 = 0.0f;
        for (int i = 0; i < 3; ++i) { const float d = std::max(std::max(lo[i] - cam[i], cam[i] - hi[i]), 0.0f); d2 += d * d; }
        const float k = std::max(0.0f, 1.0f - std::sqrt(d2) / 30.0f);
        g_roulette_start = k * k * (3.0f - 2.0f * k) * std::min(std::max(g_frame_vp[5], 0.0f), 1.0f);  // ([5]: the camera's up against the world's, x the zoom ~1.5)
    }
    const float up[4] = {par[0], par[1], par[2], rate};
    gl.glUniform4fv(gl.glGetUniformLocation(g_prog_adapt, "u_par"), 1, up);
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_adapt, "u_floor"), hold);
    gl.glUniform1f(gl.glGetUniformLocation(g_prog_adapt, "u_pc"), pcm ? 1.0f : 0.0f);
    {   // Samba Studios' start area a little darker - the exposure x kStartAreaExposure while the camera is there, nothing else changed (owner,
        // 2026-12-19: "Its simply brightness in one area of the map"; there 1.0 - 2.0 against the 0.58 the owner called correct at the countdown)
        float tame[3] = {0.0f, 1.0f, 1.0f};
        float inv[16], cam[3], fwd[3];
        if (g_samba_start_box && shadows::invert_view_proj(g_frame_vp.data(), inv, cam, fwd) && cam[0] > -255.0f && cam[0] < 120.0f && cam[2] > 200.0f &&
            cam[2] < 470.0f && cam[1] > -90.0f && cam[1] < 160.0f)
            tame[0] = 1.0f, tame[2] = kStartAreaExposure;  // (strength 1: the adaptation as it is, x the bias)
        gl.glUniform3fv(gl.glGetUniformLocation(g_prog_adapt, "u_tame"), 1, tame);
    }
    gl.glDrawArrays(4, 0, 3);
    gl.glActiveTexture(0x84C1);
    gl.glBindTexture(0x0DE1, 0);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, 0);
    g_exp_cur = nxt;
    g_exposure_out = g_exp_tex[nxt];
    if (gl_frame_count() + 1 == host_config().gl_trace_frame) {  // the measured average and the exposure in use, in a capture's log (every 2 s up to 2026-12-26: the read waits for the GPU; owner, 2026-12-14: "the exposure effect is barely effective")
        float px[4] = {0, 0, 0, 0};
        gl.glBindFramebuffer(0x8D40, g_exp_fb[nxt]);
        gl.glReadPixels(0, 0, 1, 1, 0x1908, 0x1406, px);
        char b[160];
        std::snprintf(b, sizeof b, "[exposure] average luminance %.4f -> target %.3f, adapted %.3f (key %.3g, %.3g..%.3g)\n",
                      px[1], px[2], px[0], par[0], par[1], par[2]);
        host_log(b);
    }
}

bool have_lights() {
    if (!host_config().dbg_live_lights) return false;
    std::lock_guard<std::mutex> lk(g_lights_mu);
    return !g_lights.empty();
}

void comp_check(U cp) {  // (the Mac bench) the composite with the nine shadow taps and with pcf(), into a target of its own
    static U tex = 0, fb = 0;
    if (!tex) {
        tex = make_target_tex(g_w, g_h, 0x1908, 0x1401, 0x2600);
        gl.glGenFramebuffers(1, &fb);
        gl.glBindFramebuffer(0x8D40, fb), gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, tex, 0);
        gl.glBindFramebuffer(0x8D40, g_scene_fb);
        return;
    }
    std::vector<uint8_t> a[2];
    gl.glBindFramebuffer(0x8D40, fb);
    gl.glDisable(0x0BE2);
    for (int k = 0; k < 2; ++k) {
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_pcfold"), k ? 0.0f : 1.0f);
        gl.glDrawArrays(4, 0, 3);
        a[k].resize((size_t)g_w * g_h * 4);
        gl.glReadPixels(0, 0, g_w, g_h, 0x1908, 0x1401, a[k].data());
    }
    gl.glEnable(0x0BE2);
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    size_t n[4] = {}, dark = 0;
    int worst = 0;
    for (size_t i = 0; i < a[0].size(); i += 4) {
        const int d = std::abs((int)a[0][i] - a[1][i]);
        ++n[d <= 1 ? d : d <= 4 ? 2 : 3], worst = std::max(worst, d), dark += a[0][i] < 110;
    }
    const double t = (double)g_w * g_h / 100.0;
    char b[200];
    std::snprintf(b, sizeof b, "[pcfchk] same %.4f %%, by 1 %.4f, 2-4 %.4f, more %.4f, worst %d; in shade %.1f %%\n", n[0] / t, n[1] / t, n[2] / t, n[3] / t, worst, dark / t);
    host_log(b);
}
void apply() {
    PerfScope perf_(kPerfEffects);  // (hitch breakdown; includes the shadow maps)
    g_applied = true;
    ms_resolve();  // MSAA: the effects read the resolved scene
    flickchk_stage(0);
    dark_stage("1 effects start (the opaque scene)");
    if (!g_have_vp || !g_depth_tex) return;
    const float* f = g_frame_vp.data();
    float ww = f[12] * f[12] + f[13] * f[13] + f[14] * f[14];
    float px = std::sqrt(f[0] * f[0] + f[1] * f[1] + f[2] * f[2]);
    float py = std::sqrt(f[4] * f[4] + f[5] * f[5] + f[6] * f[6]);
    if (ww < 1e-6f || px < 1e-6f || py < 1e-6f) return;
    float k = (f[8] * f[12] + f[9] * f[13] + f[10] * f[14]) / ww;
    float cc = f[11] - k * f[15];
    if (!(cc < 0.0f) || !(k > 0.0f)) return;  // not a perspective camera we understand (2D, orthographic)
    gpu_phase("scene (opaque)");
    shadows::draw_maps(g_scene_fb, g_depth_tex, g_w, g_h, g_frame_vp.data());  // host sun shadows (marks the opaque end)
    gpu_phase("shadow maps");
    dark_stage("2 after the shadow maps");
    shadows::MaskInputs mi{};
    bool sh = shadows::mask_inputs(mi);
    if (sh && mi.dark_only && !program_comp_dk()) sh = false;
    const bool ao = g_mode != 0 && fps::heat_step() < 2 && gl_perf_ab() != 5;  // no AO at thermal serious and above
    {   // ([exposure] the switch's state as it changes, and why it does not run)
        static int last = -1;
        const int now = (auto_exposure_on() ? 1 : 0) | (host_config().hdr ? 2 : 0);  // (HDR on or off since 2026-12-27: the meter only reads the scene)
        if (now != last) {
            last = now;
            host_log(std::string("[exposure] auto exposure ") + (now & 1 ? "ON" : "off") + (now & 2 ? "" : " (8-bit scene: HDR off)") + "\n");
        }
    }
    // (Chilly Castle, 2026-12-23: metered after the shadow / AO composite, as the PC meters its finished scene - before it the cave still held the moon on
    // every surface: average 0.17, the exposure set for light the composite then took away, the picture 3 x under the PC's)
    auto meter = [&]() {
    if (!g_failed && auto_exposure_on()) {  // auto exposure (measured on the opaque scene)
        Saved s0;
        save(s0);
        if (g_vao || create_resources()) {
            I type = 0, name = 0;
            gl.glBindFramebuffer(0x8D40, g_scene_fb);
            gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
            gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &name);
            gl.glBindVertexArrayOES(g_vao);
            gl.glDisable(0x0BE2);
            gl.glDisable(0x0B71);
            gl.glDepthMask(0);
            gl.glDisable(0x0B44);
            gl.glDisable(0x0C11);
            gl.glDisable(0x0B90);
            gl.glColorMask(1, 1, 1, 1);
            if (type == 0x1702) update_exposure((U)name);
        }
        restore(s0);
    }
    };
    if (!g_meter_late.load(std::memory_order_relaxed)) meter();
    // lamps after the shadow / AO composite on Dragon Canyon (owner, 2026-12-12: "the cave seems to be missing a bunch of detail and
    // lighting" - its 31 PC lamps were added before the composite, which multiplies the whole pixel by (1 - s) x the shadow ambient in
    // shadow: lamp light crushed with the sun's). Elsewhere as before (Ocean View approved)
    auto lamps_pass = [&]() {
    if (!g_failed && have_lights()) {  // run-time lights
        Saved s0;
        save(s0);
        if (g_vao || create_resources()) {
            gl.glBindVertexArrayOES(g_vao);
            gl.glDisable(0x0B71);
            gl.glDepthMask(0);
            gl.glDisable(0x0B44);
            gl.glDisable(0x0C11);
            gl.glDisable(0x0B90);
            gl.glColorMask(1, 1, 1, 1);
            // HostConfig::ssao_timing: GPU time of the lights pass, one frame in 600 (glFinish around it: an upper bound)
            static uint64_t lframes = 0;
            const bool ltimed = gl_gpu_timers() && ++lframes % 600 == 400;
            std::chrono::steady_clock::time_point lt0;
            if (ltimed) {
                gl.glFinish();
                lt0 = std::chrono::steady_clock::now();
            }
            draw_lights();
            dark_stage("3 after the lamps");
            if (ltimed) {
                gl.glFinish();
                char b[100];
                std::snprintf(b, sizeof b, "[lights] GPU: lights pass %.2f ms\n",
                              std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - lt0).count());
                host_log(b);
            }
        } else {
            g_failed = true;
        }
        restore(s0);
    }
    };
    // (+ LIGHT DEBUG 49 LAMPS AFTER SHADE: A/B, 2026-12-18 - Samba Studios' moon set "lamps too dim", the ground unlit; light breakdown
    // taps 5136 / 5619: the whole set ~20 / 255, the lamps adding 3-10 levels - the lamp pass ran before the composite, so the moon box's
    // shade crushed the lamps with the sun (the PC's shadows only ever block the sun), as Dragon Canyon's cave before its lamps_after)
    // (Samba Studios by default since 2026-12-18 - owner: "Studios still look fine with lamps aftershade"; g_lamps_post)
    const bool lamps_after = (g_lamps_after || g_lamps_post) && !g_failed && (ao || sh);
    if (!lamps_after) lamps_pass();
    if (g_failed || (!ao && !sh)) {
        finish_effects();
        if (g_meter_late.load(std::memory_order_relaxed)) meter();
        if (!g_failed) {  // (the floor lights do not need the composite: SHADOWS OFF with AMBIENT OCCLUSION OFF lost them until 2026-12-27)
            Saved sf;
            save(sf);
            draw_floorlights();
            restore(sf);
        }
        return;
    }
    Saved s;
    save(s);
    const int variant = (ao ? 1 : 0) | (sh && !mi.dark_only ? 2 : 0);
    if ((!g_vao && !create_resources()) || !program_fx(variant)) {
        g_failed = true;
        host_log("[ssao] disabled: resource creation failed\n");
        restore(s);
        if (g_meter_late.load(std::memory_order_relaxed)) meter();
        return;
    }
    static bool pcx_was = false;
    const bool pcx_new = pcx_was != ao_pcx();
    pcx_was = ao_pcx();
    if (const int sc = fx_scale(); g_aw != (g_w + sc - 1) / sc && !ao_targets(sc)) {
        g_failed = true;
        restore(s);
        return;
    }
    const HostConfig& cfg = host_config();
    // HostConfig::ssao_timing: GPU time of these passes, one frame in 600 (glFinish around them: an upper bound)
    static uint64_t frames = 0;
    const bool timed = gl_gpu_timers() && ++frames % 600 == 450;
    std::chrono::steady_clock::time_point t0;
    double stage[4] = {0, 0, 0, 0};  // timed frame: AO/shadow pass, blur H, blur V + combine, composite
    auto lap = [&](int i) {
        if (!timed) return;
        gl.glFinish();
        auto now = std::chrono::steady_clock::now();
        stage[i] = std::chrono::duration<double, std::milli>(now - t0).count();
        t0 = now;
    };
    if (timed) {
        gl.glFinish();
        t0 = std::chrono::steady_clock::now();
    }
    if (!g_logged) {
        g_logged = true;
        char b[220];
        std::snprintf(b, sizeof b, "[ssao] camera: k %.6f c %.4f (near ~%.3f) P00 %.4f P11 %.4f; radius %.2f strength %.2f power %.2f; effects at %dx%d: AO %d shadows %d\n",
                      k, cc, -cc / (k + 1.0f), px, py, ao_radius_now(), ao_strength_now(), cfg.ssao_power, g_aw, g_ah, (int)ao, (int)sh);
        host_log(b);
    }
    // the scene's colour texture: its alpha carries the lightmap sample for the baked-shadow combine
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    I type = 0, scene_tex = 0;
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &scene_tex);
    if (type != 0x1702) scene_tex = 0;  // not a texture
    if (sh) shadows::debug_scene_alpha(g_w, g_h);
    gl.glBindVertexArrayOES(g_vao);
    gl.glDisable(0x0BE2);
    gl.glDisable(0x0B71);
    gl.glDepthMask(0);
    gl.glDisable(0x0B44);
    gl.glDisable(0x0C11);
    gl.glDisable(0x0B90);
    gl.glColorMask(1, 1, 1, 1);
    gl.glViewport(0, 0, g_aw, g_ah);
    // the shadow maps and their parameters on a program using kShadowLib (units 1-4, 6-13; the caller has 0 and 5)
    auto bind_shadow = [&](U fx) {
        gl.glActiveTexture(0x84C1);
        gl.glBindTexture(0x0DE1, mi.map[0]);
        gl.glActiveTexture(0x84C2);
        gl.glBindTexture(0x0DE1, mi.map[1]);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_map0"), 1);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_map1"), 2);
        gl.glActiveTexture(0x84C3);
        gl.glBindTexture(0x0DE1, mi.dyn_map[0]);
        gl.glActiveTexture(0x84C4);
        gl.glBindTexture(0x0DE1, mi.dyn_map[1]);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_dmap0"), 3);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_dmap1"), 4);
        gl.glActiveTexture(0x84C6);
        gl.glBindTexture(0x0DE1, mi.dyn_far[0]);
        gl.glActiveTexture(0x84C7);
        gl.glBindTexture(0x0DE1, mi.dyn_far[1]);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_dfar0"), 6);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_dfar1"), 7);
        {  // the static-shadow cache's maps (or the same live maps again), units 8-13
            const U st[6] = {mi.st_map[0], mi.st_map[1], mi.st_dyn[0], mi.st_dyn[1], mi.st_far[0], mi.st_far[1]};
            const char* nm[6] = {"u_smap0", "u_smap1", "u_sdmap0", "u_sdmap1", "u_sdfar0", "u_sdfar1"};
            for (int k = 0; k < 6; ++k) {
                gl.glActiveTexture(0x84C0 + 8 + (U)k);
                gl.glBindTexture(0x0DE1, st[k]);
                gl.glUniform1i(gl.glGetUniformLocation(fx, nm[k]), 8 + k);
            }
        }
        const float dpar[4] = {mi.dyn_size, 1.0f / mi.dyn_size, mi.sunlit ? 1.0f : 0.0f, scene_tex && mi.baked ? 1.0f : 0.0f};
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_dpar"), 1, dpar);
        gl.glUniformMatrix4fv(gl.glGetUniformLocation(fx, "u_inv_vp"), 1, 0, mi.inv_vp);
        gl.glUniformMatrix4fv(gl.glGetUniformLocation(fx, "u_light0"), 1, 0, mi.light[0]);
        gl.glUniformMatrix4fv(gl.glGetUniformLocation(fx, "u_light1"), 1, 0, mi.light[1]);
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_flip"), 1, mi.flip);
        const float spar[4] = {mi.bias, mi.map_size, 1.0f / mi.map_size, mi.softness};
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_spar"), 1, spar);
        gl.glUniform1f(gl.glGetUniformLocation(fx, "u_cache"), mi.st_map[0] != mi.map[0] ? 1.0f : 0.0f);  // cached track maps apart
        // world units along the sun -> map depth (0..1): 0.5 x |z row| of the cascade's world -> light clip matrix
        float reach[2];
        for (int c = 0; c < 2; ++c) {
            const float* L = mi.light[c];
            float zs = 0.5f * std::sqrt(L[8] * L[8] + L[9] * L[9] + L[10] * L[10]);
            reach[c] = cfg.shadow_reach > 0 && mi.reach ? (mi.reach_units > 0 ? mi.reach_units : cfg.shadow_reach) * zs : 1e9f;
        }
        gl.glUniform2fv(gl.glGetUniformLocation(fx, "u_reach"), 1, reach);
        {
            const bool sfo = guest::gl_dragon_canyon() || guest::gl_ab_track() || guest::gl_ov_track() || guest::gl_br_track() || guest::gl_pcb_track();  // (every PC track - owner, 2026-12-16: "add the fade to all pc tracks")
             // (+ AfterBurner 2026-12-16 - owner: "shadows are popping in instead of drawing in")
            const float sf[2] = {sfo ? 240.0f : 0.0f, sfo ? 320.0f : 0.0f};  // (160-220 first; owner: "Increase the shadow draw distance")
            gl.glUniform2fv(gl.glGetUniformLocation(fx, "u_sfade"), 1, sf);
            {   // the closed shadow-only boxes (gl_shadows sun_boxes)
                float mn[6] = {1e9f, 1e9f, 1e9f, 1e9f, 1e9f, 1e9f}, mx[6] = {-1e9f, -1e9f, -1e9f, -1e9f, -1e9f, -1e9f};
                shadows::sun_boxes(mn, mx, 2);
                gl.glUniform3fv(gl.glGetUniformLocation(fx, "u_sbmin"), 2, mn);
                gl.glUniform3fv(gl.glGetUniformLocation(fx, "u_sbmax"), 2, mx);
            }
        }
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_zone_a"), 8, &mi.zone_a[0][0]);
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_zone_b"), 8, &mi.zone_b[0][0]);
        gl.glUniform1f(gl.glGetUniformLocation(fx, "u_zone_n"), (float)mi.zones);
    };
    // Shadows per pixel in the composite (kShadowLib comment): needs the scene's tags (copied out by the object-mask pass)
    // and the program; LIGHT DEBUG 9 'HALF-RES SHADOWS' and the AO-only view use the old half-resolution way
    const bool full_sh = sh && scene_tex && shadows::scene_tagged() && std::lround(cfg.light_debug) != 9 && g_mode != 2 &&
                         (mi.dark_only ? program_comp_dk() : program_comp_sh()) && program_fx(variant & 1);
    if (mi.dark_only && !full_sh) sh = false;
    const float range = 2000.0f;
    // A frame the game re-renders unchanged (camera exactly where it was; shadows::maps_reused): the last frame's AO /
    // shadow multiplier (g_ao_tex[0]) is still right for every pixel and is composited again instead of being recomputed
    // (owner, 2026-11-08: the flicker frames are those frames; reusing only the maps did not help - test of steps 1-3)
    static I fx_w = 0, fx_h = 0;
    static bool fx_full = false;
    static U ao_out = 0;  // the AO the composite reads: this frame's, or with its history
    const bool reuse_fx = !pcx_new && shadows::maps_reused() && fx_w == g_aw && fx_h == g_ah && fx_full == full_sh;
    if (!g_haze_track.load()) {  // checker (owner, 2026-11-24: character shadows on the character select screen - none seen)
        static uint64_t n = 0;
        if (n++ % 300 == 0) {
            char b[260];
            std::snprintf(b, sizeof b, "[ssao] menu scene: shadows handed over %d, strength %.2f, per-pixel %d, scene tagged %d, AO %d, reused %d, casters %zu, view %dx%d\n",
                          sh ? 1 : 0, sh ? mi.strength : 0.0f, full_sh ? 1 : 0, shadows::scene_tagged() ? 1 : 0, ao ? 1 : 0, reuse_fx ? 1 : 0,
                          shadows::casters_last(), g_w, g_h);
            host_log(b);
        }
    }
    if (reuse_fx) {
        static int logged = 0;
        if (logged++ < 20) host_log("[ssao] camera unchanged: last frame's AO / shadow multiplier composited again\n");
    }
    // AO off with the shadows per pixel: the half-res pass and its blur feed nothing (the composite's NOAO variant) - skipped
    // (owner, 2026-12-11, "start with the recommended" - analysis/perf_deep_dive.md item 1; '[gpuphase]' effects 4.5-7.2 ms)
    const bool skip_fx = full_sh && !ao && (mi.dark_only ? g_prog_comp_dk_noao : g_prog_comp_sh_noao) && std::lround(cfg.light_debug) != 41;  // (LIGHT DEBUG 41: the old path, A/B)
    if (skip_fx) fx_w = 0;  // (the last half-res result no longer current)
    if (!reuse_fx && !skip_fx) {
        // 1: AO and/or shadow amount, plus linear depth for the blur
        U fx = program_fx(full_sh ? (variant & 1) : variant);
        const bool old_blur = std::lround(cfg.light_debug) == 8;  // LIGHT DEBUG 8 OLD BLUR: effects -> 0, H 0 -> 1, V 1 -> 0
        gl.glBindFramebuffer(0x8D40, g_ao_fb[old_blur ? 0 : 1]);  // (-> the 2D blur + combine, which writes g_ao_fb[0])
        gl.glUseProgram(fx);
        gl.glActiveTexture(0x84C0);
        gl.glBindTexture(0x0DE1, g_depth_tex);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_depth"), 0);
        const float proj[4] = {k, cc, 1.0f / px, 1.0f / py};
        const float par[4] = {ao_radius_now(), 0.02f * ao_radius_now(), 400.0f, 1.0f / range};
        const float texel[2] = {1.0f / (float)g_w, 1.0f / (float)g_h};
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_proj"), 1, proj);
        gl.glUniform4fv(gl.glGetUniformLocation(fx, "u_par"), 1, par);
        gl.glUniform2fv(gl.glGetUniformLocation(fx, "u_texel"), 1, texel);
        gl.glUniform1f(gl.glGetUniformLocation(fx, "u_aodc"), ao_new() ? 1.0f : 0.0f);
        gl.glUniform1f(gl.glGetUniformLocation(fx, "u_aorng"), guest::gl_ov_track() || guest::gl_pcb_track() ? 0.5f : 1.0f);  // (Ocean View: the range's growth x 0.5)
        const bool tagged = scene_tex && shadows::scene_tagged();
        gl.glActiveTexture(0x84C5);
        gl.glBindTexture(0x0DE1, (U)scene_tex);
        gl.glUniform1i(gl.glGetUniformLocation(fx, "u_scene"), 5);
        gl.glUniform1f(gl.glGetUniformLocation(fx, "u_tagged"), tagged ? 1.0f : 0.0f);
        {  // contact shade: in race only; divided by the AO strength that scales the whole AO term afterwards
            if (const PcAo* pa = g_pc_ao.load()) {  // (offsets: radius x cos 45; the range: their mean length x the falloff, 4 on every track)
                const float a = pa->r1 * 0.70711f, b = pa->r2 * 0.70711f, pcx[3] = {a, b, a > 0.0f ? 1.7320508f * 0.5f * (a + b) * 4.0f : 1e4f};
                gl.glUniform3fv(gl.glGetUniformLocation(fx, "u_pcx"), 1, pcx);
            }
            const float cs = cfg.contact_shade && g_haze_track.load() ? cfg.contact_strength / std::max(ao_strength_now(), 0.25f) : 0.0f;
            gl.glUniform1f(gl.glGetUniformLocation(fx, "u_contact"), cs);
        }
        if (sh && !full_sh) bind_shadow(fx);
        // [aochk] (owner, 2026-12-15: the canyon rock 86 % without any AO, other surfaces with it): on the tap frame, the AO pass's own
        // numbers at the tapped pixel - drawn once in checker mode, read back, then drawn again as normal
        float tpx = -1.0f, tpy = -1.0f;
        const I dbg_loc = gl.glGetUniformLocation(fx, "u_aodbg");
        if (dbg_loc >= 0 && gl_frame_count() + 1 == cfg.gl_trace_frame && guest::gl_tap_point(tpx, tpy)) {
            gl.glUniform1f(dbg_loc, 1.0f);
            gl.glDrawArrays(4, 0, 3);
            char b[400];
            int n = std::snprintf(b, sizeof b, "[aochk] tap %.3f %.3f (AO pass %dx%d, radius %.1f, fade from %.0f):", tpx, tpy, g_aw, g_ah, ao_radius_now(), 400.0f * 0.6f);
            for (int fl = 0; fl < 2; ++fl) {
                const I x = std::min(g_aw - 1, std::max(0, (I)(tpx * g_aw))), y = std::min(g_ah - 1, std::max(0, (I)((fl ? 1.0f - tpy : tpy) * g_ah)));
                uint8_t px[4] = {};
                gl.glReadPixels(x, y, 1, 1, 0x1908, 0x1401, px);
                n += std::snprintf(b + n, sizeof b - n, " [%s] ao %.2f, depth %.1f, samples counted %d, far-behind %d, off screen %d;", fl ? "texel from the bottom" : "texel from the top",
                                   px[0] / 255.0f, px[1] / 255.0f * 500.0f, (int)std::lround(px[2] / 255.0f * 8), (int)std::lround(px[3] / 255.0f * 8),
                                   8 - (int)std::lround(px[2] / 255.0f * 8) - (int)std::lround(px[3] / 255.0f * 8));
            }
            host_log(std::string(b) + "\n");
            gl.glUniform1f(dbg_loc, 0.0f);
        } else if (dbg_loc >= 0) {
            gl.glUniform1f(dbg_loc, 0.0f);
        }
        gl.glDrawArrays(4, 0, 3);
        {  // the scene texture is drawn into later: not left bound where this pass sampled it
            for (U u = 3; u < 14; ++u) {
                gl.glActiveTexture(0x84C0 + u);
                gl.glBindTexture(0x0DE1, 0);
            }
        }
        lap(0);
        // 2: (the horizontal blur pass - now part of the 2D one below; LIGHT DEBUG 8: the old one, 0 -> 1)
        if (old_blur) {
            gl.glBindFramebuffer(0x8D40, g_ao_fb[1]);
            gl.glUseProgram(g_prog_blur);
            gl.glActiveTexture(0x84C0);
            gl.glBindTexture(0x0DE1, g_ao_tex[0]);
            gl.glUniform1i(gl.glGetUniformLocation(g_prog_blur, "u_ao"), 0);
            const float step_h[2] = {1.0f / (float)g_aw, 0.0f};
            gl.glUniform2fv(gl.glGetUniformLocation(g_prog_blur, "u_step"), 1, step_h);
            gl.glDrawArrays(4, 0, 3);
        }
        lap(1);
        // 3: 2D blur 1 -> 0, and the scene multiplier (AO x shadows x baked combine) / 2
        gl.glBindFramebuffer(0x8D40, g_ao_fb[0]);
        gl.glUseProgram(g_prog_final);
        gl.glActiveTexture(0x84C0);
        gl.glBindTexture(0x0DE1, g_ao_tex[1]);
        gl.glUniform1i(gl.glGetUniformLocation(g_prog_final, "u_ao"), 0);
        gl.glActiveTexture(0x84C1);
        gl.glBindTexture(0x0DE1, (U)scene_tex);
        gl.glUniform1i(gl.glGetUniformLocation(g_prog_final, "u_scene"), 1);
        const float step_v[2] = {old_blur ? 0.0f : 1.0f / (float)g_aw, 1.0f / (float)g_ah};
        gl.glUniform2fv(gl.glGetUniformLocation(g_prog_final, "u_step"), 1, step_v);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_final, "u_sep"), old_blur ? 1.0f : 0.0f);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_final, "u_box"), ao_pcx() ? 1.0f : 0.0f);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_final, "u_fr"), full_sh || (ao_pcx() && !sh) ? 1.0f : 0.0f);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_final, "u_view"), g_mode == 2 ? 1.0f : 0.0f);
        const float mode[4] = {ao ? ao_strength_now() : 0.0f, ao_pcx() ? 2.0f : cfg.ssao_power > 0 ? cfg.ssao_power : 1.0f,
                               sh ? mi.strength : 0.0f, scene_tex ? 1.0f : 0.0f};
        gl.glUniform4fv(gl.glGetUniformLocation(g_prog_final, "u_mode"), 1, mode);
        const float no_bake[4] = {0, 0, 0, 0};
        gl.glUniform4fv(gl.glGetUniformLocation(g_prog_final, "u_bake"), 1, sh && mi.baked ? mi.baked_par : no_bake);
        const float sunlit[3] = {sh && mi.sunlit ? 1.0f : 0.0f, mi.sunlit_kart, mi.sunlit_full ? (g_shadow_ambient_track > 0.0f ? g_shadow_ambient_track : cfg.shadow_ambient) : 1.0f};
        gl.glUniform3fv(gl.glGetUniformLocation(g_prog_final, "u_sunlit"), 1, sunlit);
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_final, "u_brsh"), guest::br_shadow_dark());
        gl.glUniform1f(gl.glGetUniformLocation(g_prog_final, "u_shfloor"), g_shadow_floor);
        gl.glUniform2fv(gl.glGetUniformLocation(g_prog_final, "u_full"), 1, texel);
        gl.glDrawArrays(4, 0, 3);
        ao_out = g_ao_tex[0];
        if (const U t = ao ? ao_history() : 0) ao_out = t;
        lap(2);
        fx_w = g_aw, fx_h = g_ah, fx_full = full_sh;
    }
    if (gl_frame_count() + 1 == cfg.gl_trace_frame && !cfg.gl_trace_dir.empty()) {  // three-finger capture: the AO term and the shadow multiplier (half resolution)
        // as grey images, frame_N_ao.png (a: 1 = no AO) and frame_N_shade.png (r x 2: 1 = unshaded; above 0.5 grey =
        // brightened), to find a halo's source (owner, 2026-11-07: a pale rim between the kart and its shadow)
        std::vector<uint8_t> px((size_t)g_aw * (size_t)g_ah * 4), ao(px.size()), sh(px.size());
        gl.glReadPixels(0, 0, g_aw, g_ah, 0x1908, 0x1401, px.data());
        for (I y = 0; y < g_ah; ++y)
            for (I x = 0; x < g_aw; ++x) {
                const uint8_t* q = &px[((size_t)(g_ah - 1 - y) * g_aw + x) * 4];
                uint8_t* a = &ao[((size_t)y * g_aw + x) * 4];
                uint8_t* b = &sh[((size_t)y * g_aw + x) * 4];
                a[0] = a[1] = a[2] = q[3], a[3] = 255;
                b[0] = b[1] = b[2] = q[0], b[3] = 255;  // r = m / 2: mid grey 128 = unshaded, darker = shaded
            }
        const std::string base = cfg.gl_trace_dir + "/frame_" + std::to_string(cfg.gl_trace_frame);
        png_write_rgba(base + "_ao.png", ao.data(), g_aw, g_ah);
        png_write_rgba(base + "_shade.png", sh.data(), g_aw, g_ah);
        host_log("[ssao] AO term and shadow multiplier written to " + base + "_ao.png / _shade.png" +
                 (full_sh ? std::string(" (shadows per pixel in the composite: _shade is flat, the shadows are in the frame itself)") : std::string()) + "\n");
    }
    // 3b: the object mask (full resolution, from the scene's alpha tags) for the object-aware upsampling
    bool objmask = false;
    if (scene_tex && shadows::scene_tagged()) {
        if (!g_prog_objmask) g_prog_objmask = link(kFsObjMask);
        if (g_prog_objmask && (g_objmask_w != g_w || g_objmask_h != g_h)) {
            if (g_objmask_tex) gl.glDeleteTextures(1, &g_objmask_tex);
            if (!g_objmask_fb) gl.glGenFramebuffers(1, &g_objmask_fb);
            g_objmask_tex = make_target_tex(g_w, g_h, 0x1908, 0x1401, 0x2600);  // RGBA8, NEAREST
            gl.glBindFramebuffer(0x8D40, g_objmask_fb);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_objmask_tex, 0);
            g_objmask_w = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5 ? g_w : -1, g_objmask_h = g_h;
            host_log(g_objmask_w > 0 ? "[ssao] object mask " + std::to_string(g_w) + "x" + std::to_string(g_h) + " (object-aware upsampling)\n"
                                     : std::string("[ssao] object mask framebuffer incomplete: off\n"));
        }
        if (g_prog_objmask && g_objmask_w == g_w) {
            gl.glBindFramebuffer(0x8D40, g_objmask_fb);
            gl.glViewport(0, 0, g_w, g_h);
            gl.glDisable(0x0BE2);
            gl.glUseProgram(g_prog_objmask);
            gl.glActiveTexture(0x84C0);
            gl.glBindTexture(0x0DE1, (U)scene_tex);
            gl.glUniform1i(gl.glGetUniformLocation(g_prog_objmask, "u_scene"), 0);
            gl.glDrawArrays(4, 0, 3);
            objmask = true;
        }
    }
    // 4: composite into the game's scene colour buffer (one full-resolution pass, depth-aware upsampling). The
    // depth texture is sampled, so it is detached from the scene framebuffer for this draw (no feedback loop).
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, 0, 0);
    gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, 0, 0);
    gl.glViewport(0, 0, g_w, g_h);
    const U cp = full_sh && mi.dark_only ? (skip_fx ? g_prog_comp_dk_noao : g_prog_comp_dk) : full_sh ? (skip_fx ? g_prog_comp_sh_noao : g_prog_comp_sh) : g_prog_comp;
    gl.glUseProgram(cp);
    gl.glActiveTexture(0x84C0);
    gl.glBindTexture(0x0DE1, ao_out ? ao_out : g_ao_tex[0]);
    gl.glUniform1i(gl.glGetUniformLocation(cp, "u_ao"), 0);
    // (units 14 / 15: 1-13 are the shadow maps' with FULLSHADOW)
    gl.glActiveTexture(0x84C0 + 14);
    gl.glBindTexture(0x0DE1, g_depth_tex);
    gl.glUniform1i(gl.glGetUniformLocation(cp, "u_depth"), 14);
    gl.glActiveTexture(0x84C0 + 15);
    gl.glBindTexture(0x0DE1, objmask ? g_objmask_tex : 0);
    gl.glUniform1i(gl.glGetUniformLocation(cp, "u_obj"), 15);
    if (full_sh) {
        bind_shadow(cp);
        {   // (unit 5: the composite's one free unit)
            float dk[8] = {0, 0, 0, 0, 1, 1, 1, 1};
            const U dt = shadows::dark_cells(dk);
            gl.glActiveTexture(0x84C5);
            gl.glBindTexture(0x0DE1, dt);
            gl.glUniform1i(gl.glGetUniformLocation(cp, "u_dkmap"), 5);
            gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_dkmin"), 1, dk);
            gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_dkdim"), 1, dk + 4);
        }
        const float texel[2] = {1.0f / (float)g_w, 1.0f / (float)g_h};
        gl.glUniform2fv(gl.glGetUniformLocation(cp, "u_texel"), 1, texel);
        // the combine's inputs, as kFsBlur FINAL's; without the tags (object mask failed) the plain 1 - strength x shadow
        const float mode[4] = {ao ? ao_strength_now() : 0.0f, ao_pcx() ? 2.0f : cfg.ssao_power > 0 ? cfg.ssao_power : 1.0f, mi.strength, objmask ? 1.0f : 0.0f};
        gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_mode"), 1, mode);
        const float no_bake[4] = {0, 0, 0, 0};
        gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_bake"), 1, mi.baked ? mi.baked_par : no_bake);
        const float sunlit[3] = {mi.sunlit ? 1.0f : 0.0f, mi.sunlit_kart, mi.sunlit_full ? (g_shadow_ambient_track > 0.0f ? g_shadow_ambient_track : cfg.shadow_ambient) : 1.0f};
        gl.glUniform3fv(gl.glGetUniformLocation(cp, "u_sunlit"), 1, sunlit);
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_brsh"), guest::br_shadow_dark());
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_shfloor"), g_shadow_floor);
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_slope"), host_config().slope_share ? 1.0f : 0.0f);
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_aodc"), guest::gl_dragon_canyon() ? 1.0f : 0.0f);  // (the edge-on shadow offset: Dragon Canyon)
        {
            float sd[3] = {0.0f, 1.0f, 0.0f};
            if (shadows::sun_direction(sd)) for (float& x : sd) x = -x;
            gl.glUniform3fv(gl.glGetUniformLocation(cp, "u_sundir"), 1, sd);
        }
        {   // [effectstep] (2026-12-12, Dragon Canyon's black areas: this composite took the dark points from ~0.1 to ~0.003): its inputs, once a minute
            static uint64_t next_cs = 0;
            if (gl_frame_count() >= next_cs) {
                next_cs = gl_frame_count() + 3600;
                char b[220];
                std::snprintf(b, sizeof b, "[effectstep] composite: u_sunlit %.2f %.2f %.3f (on, kart, shadow ambient), u_brsh %.3f, u_mode %.2f %.2f %.3f %.0f (AO, power, shadow strength, tags)\n",
                              sunlit[0], sunlit[1], sunlit[2], guest::br_shadow_dark(), mode[0], mode[1], mode[2], mode[3]);
                host_log(b);
            }
        }
        if (!objmask) {
            const float dpar[4] = {mi.dyn_size, 1.0f / mi.dyn_size, mi.sunlit ? 1.0f : 0.0f, 0.0f};
            gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_dpar"), 1, dpar);
        }
        static int logged = 0;
        if (logged++ % 3600 == 0) host_log(std::string("[shadows] looked up per pixel in the composite (full resolution), tags ") +
                                           (objmask ? "from the object mask" : "MISSING - plain shadow") + "\n");
    }
    {
        const float op[3] = {1.0f / (float)g_w, 1.0f / (float)g_h, objmask ? 1.0f : 0.0f};
        gl.glUniform3fv(gl.glGetUniformLocation(cp, "u_objp"), 1, op);
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_edge"), std::lround(host_config().light_debug) == 7 ? 0.0f : 1.0f);
    }
    gl.glActiveTexture(0x84C0);
    const float cproj[4] = {k, cc, 1.0f / range, 0.0f};
    gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_proj"), 1, cproj);
    const float half[4] = {(float)g_aw, (float)g_ah, 1.0f / (float)g_aw, 1.0f / (float)g_ah};
    gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_half"), 1, half);
    {
        const HostConfig& hc = host_config();
        const float tint[3] = {hc.ssao_pc ? hc.ssao_tint[0] : 0.0f, hc.ssao_pc ? hc.ssao_tint[1] : 0.0f, hc.ssao_pc ? hc.ssao_tint[2] : 0.0f};
        const PcAo* pa = ao && (full_sh || !sh) ? g_pc_ao.load() : nullptr;
        gl.glUniform3fv(gl.glGetUniformLocation(cp, "u_tint"), 1, pa ? pa->tint : tint);
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_aox"), pa ? 1.0f : 0.0f);
        const float grey[3] = {0.27f, 0.27f, 0.27f};  // (as dark as Dragon Canyon's, which keeps its tint: approved so)
        gl.glUniform3fv(gl.glGetUniformLocation(cp, "u_ctint"), 1, pa && guest::gl_dragon_canyon() ? pa->tint : grey);
        // the shade's colour per track (owner, 2026-11-20, PC Ocean View screenshot: "shadows on PC lean blue"): half way to the
        // track's own sky light (its sun-lighting data's ambient - Ocean View 0.17 0.33 0.58), luminance 1, so a cast shadow
        // keeps the sky's hue (blue under a clear sky, warmer at dusk); the fixed kShadeSky without that data
        float shade[4] = {kShadeSky[0], kShadeSky[1], kShadeSky[2], g_mode == 2 ? 0.0f : hc.shade_tint};
        {
            float sk[3];
            if (gl_track_sky(sk)) {
                const float lum = 0.3f * sk[0] + 0.59f * sk[1] + 0.11f * sk[2];
                if (lum > 1e-4f)
                    for (int i = 0; i < 3; ++i) shade[i] = 0.5f + 0.5f * sk[i] / lum;
                static float logged[3] = {-1, -1, -1};
                if (std::fabs(logged[0] - shade[0]) + std::fabs(logged[2] - shade[2]) > 0.01f) {
                    for (int i = 0; i < 3; ++i) logged[i] = shade[i];
                    char b[120];
                    std::snprintf(b, sizeof b, "[shade] sky light %.2f %.2f %.2f -> shade colour %.2f %.2f %.2f\n", sk[0], sk[1], sk[2], shade[0], shade[1], shade[2]);
                    host_log(b);
                }
            }
        }
        // (Ocean View's road carries the PC's warm sun since 2026-12-29, gles_host kOv: what its light changed by, taken back out of the shade - the PC's stays blue)
        constexpr float kOvShade[3] = {0.928f, 1.0f, 1.123f};  // (0.824 x the probe / kOv's light: change both together)
        if (gl_ov_track())
            for (int i = 0; i < 3; ++i) shade[i] *= kOvShade[i];
        // (Carrier Zone: the PC's sky light over sky + sun, per channel, encoded, luminance 1)
        if (gl_abl_track()) shade[0] = 0.76f, shade[1] = 1.03f, shade[2] = 1.5f;
        if (g_sh_shade)
            for (int i = 0; i < 3; ++i) shade[i] = kShShade[i];
        gl.glUniform4fv(gl.glGetUniformLocation(cp, "u_shade"), 1, shade);
    }
    if (g_mode == 2) {  // debug: the multiplier itself
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_scale"), 2.0f);
    } else {
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_scale"), 1.0f);
        gl.glEnable(0x0BE2);
        gl.glBlendEquationSeparate(0x8006, 0x8006);
        gl.glBlendFuncSeparate(0x0306, 0x0300, 0, 1);  // DST_COLOR, SRC_COLOR: rgb = src*dst + dst*src = 2 * (m/2) * scene; alpha kept
    }
    if (g_lamps_post) lamp_pre_copy();  // (the scene before the shade, for the lamps' albedo - Samba)
    else g_lpre_ok = false;  // (lamp_pre_copy off - see the lamp apply)
    dark_stage("4 before the shadow / AO composite");
    guest::gl_trace_dump(g_scene_fb, g_w, g_h, "s1_before_composite");
    if (g_perf_pick) {  // the bench: 20 the nine taps, 21 both into a target of their own, pixel by pixel
        const int pick = g_perf_pick();
        gl.glUniform1f(gl.glGetUniformLocation(cp, "u_pcfold"), pick == 20 || pick == 22 ? 1.0f : 0.0f);
        if (pick == 21) comp_check(cp);
    }
    gl.glDrawArrays(4, 0, 3);
    dark_stage("5 after the shadow / AO composite");
    guest::gl_trace_dump(g_scene_fb, g_w, g_h, "s2_after_composite");
    if (lamps_after) {
        lamps_pass();
        gl.glBindFramebuffer(0x8D40, g_scene_fb);
        dark_stage("5b lamps after the composite");
        guest::gl_trace_dump(g_scene_fb, g_w, g_h, "s3_after_lamps");
    }
    for (U u = 1; u < 16; ++u) {  // the maps / depth / mask not left bound where the scene is drawn into next
        gl.glActiveTexture(0x84C0 + u);
        gl.glBindTexture(0x0DE1, 0);
    }
    gl.glActiveTexture(0x84C0);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, g_depth_tex, 0);  // depth (and stencil) back
    gl.glFramebufferTexture2D(0x8D40, 0x8D20, 0x0DE1, g_depth_tex, 0);
    if (timed) {
        lap(3);
        char b[220];
        std::snprintf(b, sizeof b, "[ssao] GPU: effects %.2f ms = AO/shadow pass %.2f + blur H %.2f + blur V/combine %.2f + composite %.2f "
                      "(AO %d, shadows %d%s; %dx%d, scene %dx%d)\n", stage[0] + stage[1] + stage[2] + stage[3], stage[0], stage[1],
                      stage[2], stage[3], (int)ao, (int)sh, full_sh ? " per pixel in the composite" : "", g_aw, g_ah, g_w, g_h);
        host_log(b);
    }
    restore(s);
    if (g_meter_late.load(std::memory_order_relaxed)) meter();
    finish_effects();
    {   // floor lights last: self-lit, so after the AO and shadows (which would darken them)
        Saved sf;
        save(sf);
        draw_floorlights();
        restore(sf);
    }
    dark_stage("7 effects end (after haze, motion blur, floor lights)");
}

}  // namespace

uint32_t exposure_texture() { return g_exposure_out.load(); }
// The PC light a draw at p would take where the sun is shaded (Samba Studios' moon set, 2026-12-18): the run-time light (switched on) with the
// largest intensity x luminance x PC falloff x cone at p; its colour x intensity (the PC water shader takes gLight's colour without falloff)
float g_sl_last[4] = {0, 0, 0, 0};
  // (the track's tonemap file asks for it - saartplus_build AUTO_EXPOSURE_TRACKS; set_auto_exposure)
// (Dragon Canyon by its own switch; others per track from the add-on - owner, 2026-12-18: "per track with no settings toggle")
bool auto_exposure_on() { return g_lamps_after || g_auto_exp.load(); }
void set_auto_exposure(bool on) { g_auto_exp = on; }
void set_meter_late(bool on) { g_meter_late = on; }
void set_pc_meter(bool on) { g_pc_meter = on; }
void set_pc_meter_weights(bool on) { g_pc_weights = on; }
void set_exposure_params(float key, float lo, float hi, float speed) {
    std::lock_guard<std::mutex> lk(g_exp_mu);
    g_exp_par[0] = key > 0 ? key : 0.2f, g_exp_par[1] = lo > 0 ? lo : 0.3f;
    g_exp_par[2] = hi > g_exp_par[1] ? hi : 4.0f, g_exp_par[3] = speed > 0 ? speed : 3.0f;
}

// The game's own fog colour as the shaders get it, while the haze is on: the haze colour (x 2: the shaders mix it before
// dmr_LDRScale 0.5). Seaside Hill's fog (0.18 2.41 3.29) clipped to a saturated cyan on the sky's horizon band and the
// far islands' palms, beside the pale haze; the PC's tone map turns it pale (owner 2026-11-08, distant sea vs the PC clip).
bool fog_colour_override(const float in[3], float out[3]) {
    const HostConfig& cfg = host_config();
    if (!cfg.haze || !g_haze_track.load() || g_no_haze.load() || std::lround(cfg.light_debug) == 11) return false;
    haze_colour(in, out);
    // (owner, 2026-11-18: Skies of Arcadia's islands "even at the lowest something keeps them white" - capture 5238: the
    // island's own shader fog (cap 0.78) mixing to this colour, 1 0.775 0.8, at every HAZE level: the setting scaled only the
    // haze pass. The PC's fog node equals the Vita's - its game fog keeps the track's colour, the whitening is its scattering
    // pass.) Now the game's colour at LIGHT, this pale one at FULL, between by the HAZE setting (MEDIUM: half way).
    const float t = std::min(1.0f, std::max(0.0f, (cfg.haze_amount - 0.4f) / 0.6f));
    for (int i = 0; i < 3; ++i) out[i] = in[i] + (out[i] * 2.0f - in[i]) * t;
    static float logged_t = -1.0f;
    if (std::fabs(t - logged_t) > 0.01f) {
        logged_t = t;
        char b[200];
        std::snprintf(b, sizeof b, "[haze] game fog colour %.3f %.3f %.3f -> %.3f %.3f %.3f (HAZE %.2f: %.0f%% of the pale haze colour)\n",
                      in[0], in[1], in[2], out[0], out[1], out[2], cfg.haze_amount, t * 100.0f);
        host_log(b);
    }
    return true;
}

bool haze_now(float out[8]) {
    if (g_haze_frame.load() != gl_frame_count() || !g_haze_frame.load()) return false;
    std::memcpy(out, g_haze_now, sizeof g_haze_now);
    return true;
}

// Shinobi's seasons in the air (owner, 2026-11-18: lap 3 "more like late evening" than the PC's golden light; the PC's
// fog nodes are off - its gold is the light-scattering pass toward the sun): the haze colour toward the season sun's hue
// (its colour relative to spring, normalised to luminance 1), 60 % - autumn's blue haze turns gold
void set_season_tint(const float t[3]) {
    std::lock_guard<std::mutex> lk(g_sea_tint_mu);
    std::memcpy(g_sea_tint, t, sizeof g_sea_tint);
}
void set_fog_colour(const float c[3]) {
    std::memcpy(g_fog_col, c, sizeof g_fog_col);
    g_fog_valid = true;
}
// The fog the haze follows (owner's frame-by-frame screenshots, 2026-11-08: for one frame the distance turned greyer):
// the game's gFogParams as uploaded - the last upload of the frame won, so a program uploading other fog (a backdrop, the
// sky) just before the haze changed it for that frame. Now the value most programs uploaded this frame; the frames where
// the last upload would have differed are logged.
struct FogVote { float p[4]; int n; };
std::vector<FogVote> g_fog_votes;
float g_fog_last[4] = {0, 0, 0, 0};
void set_fog_params(const float p[4]) {
    std::memcpy(g_fog_last, p, sizeof g_fog_last);
    for (FogVote& v : g_fog_votes)
        if (std::memcmp(v.p, p, sizeof v.p) == 0) { ++v.n; return; }
    FogVote v;
    std::memcpy(v.p, p, sizeof v.p);
    v.n = 1;
    g_fog_votes.push_back(v);
    if (g_fog_votes.size() == 1) std::memcpy(g_fog_par, p, sizeof g_fog_par);
}
void fog_vote_settle() {  // before the haze: this frame's majority fog
    if (g_fog_votes.empty()) return;
    const FogVote* best = &g_fog_votes[0];
    for (const FogVote& v : g_fog_votes)
        if (v.n > best->n) best = &v;
    std::memcpy(g_fog_par, best->p, sizeof g_fog_par);
    if (std::memcmp(best->p, g_fog_last, sizeof g_fog_last) != 0) {
        static int logged = 0;
        if (logged++ < 100) {
            char b[220];
            std::snprintf(b, sizeof b, "[haze] fog check frame %llu: %zu fog values uploaded; majority %.0f %.0f %.3g %.3g (x%d), last %.0f %.0f %.3g %.3g\n",
                          (unsigned long long)gl_frame_count(), g_fog_votes.size(), best->p[0], best->p[1], best->p[2], best->p[3], best->n,
                          g_fog_last[0], g_fog_last[1], g_fog_last[2], g_fog_last[3]);
            host_log(b);
        }
    }
}
int g_late_opaque = 0;  // solid scene draws after apply() this frame (self-check)
int g_late_logged = 0;  // ... frames logged on this track
// Mid-scene fades (owner, 2026-11-16: lighting and shadows flickering on Graveyard Gig - recording 23-02-19; the draw check:
// programs that draw solid too applied the effects with 600-900 solid draws still to come, a different program every few
// frames - objects fading in / out, drawn blended among the solid ones). A blended draw from a program that draws solid on
// this track ends the opaque scene only once 80% of last frame's solid draws are in; see-through-only programs as before
// (Starlight's general track shader ends it with its see-through pieces at the end - 2026-11-14).
int g_prev_solid = 0;            // last frame's solid scene draws (before + after the effects)
uint64_t g_fade_skips = 0;       // blended draws passed over as mid-scene fades (summary)
// checker (owner, 2026-11-16: "still flickering" after the 80% rule): the draw that applied the effects (blend factors, depth
// write, viewport) and this frame's fades passed over before it; the first frame with 100+ late solid draws on a track is
// captured (gl_request_trace: the next frame, as a three-finger tap)
char g_trig_info[160] = "";
int g_frame_fades = 0;
bool g_auto_traced = false;
// Blended programs that are not the end of the opaque scene (owner, 2026-11-14: Joe Musashi casts no shadow - capture 3263:
// the game draws a small see-through piece of his (prog 209, 408 indices, blended) BEFORE his kart's solid parts; the
// first blended draw applied the effects, so his kart (13 draws, ~13,000 indices) came after the shadow maps were built:
// no shadow, no AO). A blended program that applied the effects and had 3+ solid scene draws after it in that frame no
// longer applies them; the next blended draw does (or leaving the scene framebuffer). Cleared when the program relinks.
U g_apply_trigger = 0;  // the blended program that applied the effects this frame (0: none / framebuffer change)
// (at most 64, was 16: owner, 2026-11-20, recording 17-50-24 - small patches of shadow flickering on Ocean View with the PC's
// vegetation; the session learnt exactly 16 and stopped, so further blended programs among the plants (prog 468) kept ending
// the opaque scene early: the plants drawn after it lost shadows / effects and left the caster set, by draw order per frame)
NameSet g_not_opaque_end;
// ... only programs that never draw solid geometry on this track (owner, 2026-11-14: Starlight Carnival's disco lights
// "look off" - its general track shader, prog 318 in capture 3224, draws most of the solid scene and a few see-through
// pieces; excluded, its see-through pieces came before the effects and took AO / shadows. Joe's piece is from a
// see-through-only program.)
NameSet g_solid_progs;

// The learned program sets are the render thread's: set_track (game thread) only asks for them to be cleared (owner,
// 2026-11-23: crash leaving Jet Set Radio's race - signal 11 at 0x28 in before_draw, right after set_track(""); the sets were
// cleared while the render thread looked them up)
std::atomic<bool> g_learned_clear{false};
void set_track(const char* folder) {
    g_lamps_after = folder && strcasecmp(folder, "panzerdragoon") == 0;
    // (+ Temple Trouble - owner, 2026-12-19: "The whirlpool area might have the same issue as the moon area, shadow seems to engulf the lighting
    // in there"; [castchk] taps 15930 / 16214: the bottom-pyramid bake 68 units up, the environment 11 - the lamps darkened with the sun's shadow)
    // (Temple Trouble tried 2026-12-19 and taken out the same day - owner: "Warpool area still too dark", "hotspot areas that seem overexposed":
    // taps 4713 (the whirlpool 2 23 24, 92 121 128 with the lamps off) / 3687 (a sunlit floor 157, 22 without lamps))
    g_lamps_post = folder && strcasecmp(folder, "classic_d") == 0;
    g_samba_start_box = folder && strcasecmp(folder, "classic_d") == 0;
    g_roulette_start_box = folder && strcasecmp(folder, "classic_a") == 0;
    g_shadow_floor = g_lamps_after ? 0.045f : 0.0f;
    g_late_logged = 0, g_prev_solid = 0, g_auto_traced = false;
    {   // learned again per track (blended programs that end the opaque scene too early) - kept over races on the same track
        // (owner, 2026-11-20: the last one-frame shadow blips were each newly seen blended program's first frame, ~20 a race,
        // learnt again every race; a program name reused for another shader leaves both sets at its link, program_linked)
        static std::string last;
        const std::string now = folder ? folder : "";
        if (now != last) {
            g_learned_clear = true;  // (cleared by the render thread, before_draw - set_track runs on the game thread)
            last = now;
        }
    }
    g_fog_valid = false;
    g_haze_track = folder && *folder;
    std::vector<std::array<float, 16>> lights;
    std::string name;
    for (const char* c = folder; c && *c; ++c) name += (char)std::tolower((unsigned char)*c);
    {
        bool off = false;
        for (const char* t : kNoHazeTracks) off = off || name == t;
        g_no_haze = off;
        g_sh_shade = name == "shinobi";
        if (off) host_log("[haze] track " + name + ": no distance haze\n");
        int hh = -1;
        for (int i = 0; i < (int)(sizeof kHazeHues / sizeof kHazeHues[0]); ++i)
            if (name == kHazeHues[i].track) hh = i;
        g_haze_hue = hh;
        if (hh >= 0) {
            char b[160];
            std::snprintf(b, sizeof b, "[haze] track %s: haze hue from its sky %.2f %.2f %.2f\n", name.c_str(), kHazeHues[hh].r,
                          kHazeHues[hh].g, kHazeHues[hh].b);
            host_log(b);
        }
    }
    std::vector<uint8_t> d;
    if (!name.empty() && addon_read("data/hd/saartplus/lights/" + name + ".bin", d) && d.size() >= 8 &&
        std::memcmp(d.data(), "LGT1", 4) == 0) {
        uint32_t n;
        std::memcpy(&n, d.data() + 4, 4);
        if (d.size() >= 8 + (size_t)n * 64) {
            lights.resize(n);
            for (uint32_t i = 0; i < n; ++i) std::memcpy(lights[i].data(), d.data() + 8 + i * 64, 64);
        }
    }
    {   // floor lights (track_floorlights_file): uploaded at the next draw
        std::vector<uint8_t> f;
        if (!name.empty()) addon_read("data/hd/saartplus/floorlights/" + name + ".bin", f);
        std::lock_guard<std::mutex> lk(g_fl_mu);
        g_fl_pending.swap(f);
        g_fl_dirty = true;
    }
    {   // folders switched during the race (tools/saartplus_build.py track_switch_file): the lights tagged with one follow it
        std::vector<std::pair<uint32_t, bool>> sw;
        std::vector<uint8_t> f;
        if (!name.empty() && addon_read("data/hd/saartplus/switch/" + name + ".bin", f) && f.size() >= 8 &&
            std::memcmp(f.data(), "SWG1", 4) == 0) {
            uint32_t n;
            std::memcpy(&n, f.data() + 4, 4);
            for (uint32_t i = 0; i < n && 8 + 8 * (size_t)(i + 1) <= f.size(); ++i) {
                uint32_t v[2];
                std::memcpy(v, f.data() + 8 + 8 * (size_t)i, 8);
                sw.push_back({v[0], v[1] != 0});
            }
        }
        set_switch_groups(sw);
        if (!sw.empty()) host_log("[switch] track " + name + ": " + std::to_string(sw.size()) + " switched folders\n");
    }
    char b[160];
    std::snprintf(b, sizeof b, "[lights] track %s: %zu run-time lights\n", name.c_str(), lights.size());
    host_log(b);
    std::lock_guard<std::mutex> lk(g_lights_mu);
    g_lights.swap(lights);
}

// MSAA (HostConfig::aa_mode 2 / 3): EXT_multisampled_render_to_texture - the scene's textures rendered multisampled on the GPU
// and resolved into them, so every reader (the effects' depth, the final pass) sees an ordinary texture
void(SSAO_CALL* g_fb_tex_ms)(U, U, U, U, I, I) = nullptr;  // glFramebufferTexture2DMultisampleEXT
// MSAA through multisampled renderbuffers (owner, 2026-11-16: MSRTT refused our depth-stencil texture, 0x8d56; ANGLE here:
// OpenGL ES 3.0, ANGLE_framebuffer_multisample / _blit, MSRTT v1 only): the opaque scene drawn into g_ms_fb, then colour,
// depth and stencil resolved into the scene's own textures (blit) before the effects read them - or when the game leaves
// the scene without them; everything after (effects, blended draws, the final pass) uses the scene framebuffer as before
void(SSAO_CALL* g_rb_ms)(U, I, U, I, I) = nullptr;                    // glRenderbufferStorageMultisample
void(SSAO_CALL* g_blit)(I, I, I, I, I, I, I, I, U, U) = nullptr;      // glBlitFramebuffer
void(SSAO_CALL* g_gen_rb)(I, U*) = nullptr;
void(SSAO_CALL* g_bind_rb)(U, U) = nullptr;
void lamp_pre_copy() {  // (g_lpre_tex: see its declaration)
    g_lpre_ok = false;
    if (g_lpre_failed || !g_blit || g_w <= 0 || g_h <= 0) return;
    I rfb = 0, dfb = 0;
    gl.glGetIntegerv(0x8CAA, &rfb);
    gl.glGetIntegerv(0x8CA6, &dfb);
    if (!g_lpre_fb || g_lpre_w != g_w || g_lpre_h != g_h) {
        if (g_lpre_tex) gl.glDeleteTextures(1, &g_lpre_tex);
        if (g_lpre_fb) gl.glDeleteFramebuffers(1, &g_lpre_fb);
        gl.glBindFramebuffer(0x8D40, g_scene_fb);
        I type = 0;
        gl.glGetIntegerv(0x8B9A, &type);  // IMPLEMENTATION_COLOR_READ_TYPE: the scene's (half float on the HDR path)
        const bool half = type == 0x140B || type == 0x8D61;
        g_lpre_tex = make_target_tex(g_w, g_h, 0x1908, half ? 0x8D61 : 0x1401, 0x2600);
        gl.glGenFramebuffers(1, &g_lpre_fb);
        gl.glBindFramebuffer(0x8D40, g_lpre_fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_lpre_tex, 0);
        const bool ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        g_lpre_w = g_w, g_lpre_h = g_h;
        host_log(std::string("[lamppre] scene copy for the lamps ") + (ok ? "on" : "INCOMPLETE - off (flat lamp albedo)") + " (" + std::to_string(g_w) + "x" + std::to_string(g_h) + (half ? ", half float)\n" : ", 8-bit)\n"));
        if (!ok) { g_lpre_failed = true; gl.glBindFramebuffer(0x8CA8, (U)rfb), gl.glBindFramebuffer(0x8CA9, (U)dfb); return; }
    }
    gl.glBindFramebuffer(0x8CA8, g_scene_fb);
    gl.glBindFramebuffer(0x8CA9, g_lpre_fb);
    g_blit(0, 0, g_w, g_h, 0, 0, g_w, g_h, 0x4000, 0x2600);
    gl.glBindFramebuffer(0x8CA8, (U)rfb);
    gl.glBindFramebuffer(0x8CA9, (U)dfb);
    g_lpre_ok = true;
}
U g_ms_fb = 0;
int g_ms_samples = 0;
bool g_ms_dirty = false;  // the multisampled scene holds this frame's drawing, not yet resolved
uint64_t g_ms_resolves = 0;
// [flickchk] checker (owner, 2026-12-11: "can you make a checker for the loop thatll catch it?" - the loop's flicker, which taps keep
// missing): every frame three images shrunk to a 96 x 66 grid (blit, nearest) and read back - the scene before the effects (stage 0),
// after the shadow / AO composite (stage 1), and the final picture as shown (stage 2, at the swap: after the TAA, so the jitter's
// shimmer is gone, as the owner sees it). A grid point of the final picture flickers when it goes up then down (or down then up) over
// three frames by more than 0.06 each way and comes back within half of that. Logged: frames with 2+ such points, up to 4 of them
// (screen position, the three final values, the stages' values there, the tag = scene alpha: world sun share 0.02-1, emissive 3/255,
// objects 0-2/255) and the camera. The stages show where it starts: in the scene already (lighting / geometry) or only after the
// composite (shadows / AO) - or only in the final picture (TAA / tone / bloom / haze).
constexpr bool kFlickChk = false;  // (off 2026-12-11 - owner: "it shouldnt take this long"; the A/B switch instead)
constexpr int kFcW = 96, kFcH = 66;
U g_fc_fb[3] = {0, 0, 0}, g_fc_tex[3] = {0, 0, 0};
bool g_fc_failed[3] = {false, false, false};
std::vector<float> g_fc_hist[3][3];  // per stage, the last three frames: luminance per grid point
std::vector<float> g_fc_tag;          // stage 1's alpha, this frame
uint64_t g_fc_frame[3] = {0, 0, 0};
int g_fc_lines = 0;
uint64_t g_fc_events = 0;
// the jitter A/B (owner, 2026-12-11: the scene is jittered for the TAA, so its fine detail shimmers anyway): the TAA jitter held for
// 300 frames, then free for 300, in turn; the flickering points counted apart for each while the camera stands still
bool g_fc_freeze = false;
double g_fc_ab_pts[2] = {0, 0}, g_fc_ab_scene[2] = {0, 0};
uint64_t g_fc_ab_frames[2] = {0, 0};
float g_fc_cam_prev[3] = {1e9f, 1e9f, 1e9f};
void flickchk_grab(int stage, U src_fb, I sw, I sh) {
    I rfb = 0, dfb = 0;
    gl.glGetIntegerv(0x8CAA, &rfb);  // READ_FRAMEBUFFER_BINDING
    gl.glGetIntegerv(0x8CA6, &dfb);  // DRAW_FRAMEBUFFER_BINDING
    gl.glBindFramebuffer(0x8D40, src_fb);
    I fmt = 0, type = 0;
    gl.glGetIntegerv(0x8B9B, &fmt);
    gl.glGetIntegerv(0x8B9A, &type);
    const bool half = type == 0x140B || type == 0x8D61;
    if (!g_fc_fb[stage]) {
        g_fc_tex[stage] = make_target_tex(kFcW, kFcH, 0x1908, half ? 0x8D61 : 0x1401, 0x2600);
        gl.glGenFramebuffers(1, &g_fc_fb[stage]);
        gl.glBindFramebuffer(0x8D40, g_fc_fb[stage]);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_fc_tex[stage], 0);
        const bool ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        char b[120];
        std::snprintf(b, sizeof b, "[flickchk] stage %d: %s (source %dx%d, %s)\n", stage, ok ? "on" : "grid target incomplete, off", sw, sh, half ? "half float" : "8-bit");
        host_log(b);
        if (!ok) { g_fc_failed[stage] = true; gl.glBindFramebuffer(0x8CA8, (U)rfb), gl.glBindFramebuffer(0x8CA9, (U)dfb); return; }
    }
    gl.glBindFramebuffer(0x8CA8, src_fb);
    gl.glBindFramebuffer(0x8CA9, g_fc_fb[stage]);
    g_blit(0, 0, sw, sh, 0, 0, kFcW, kFcH, 0x4000, 0x2600);
    gl.glBindFramebuffer(0x8D40, g_fc_fb[stage]);
    std::vector<float> px((size_t)kFcW * kFcH * 4);
    I f2 = 0, t2 = 0;
    gl.glGetIntegerv(0x8B9B, &f2);
    gl.glGetIntegerv(0x8B9A, &t2);
    if (t2 == 0x140B || t2 == 0x8D61) {
        std::vector<uint16_t> hv((size_t)kFcW * kFcH * 4);
        gl.glReadPixels(0, 0, kFcW, kFcH, (U)f2, (U)t2, hv.data());
        for (size_t i = 0; i < hv.size(); ++i) {
            const int e = (hv[i] >> 10) & 31, m = hv[i] & 1023;
            px[i] = e == 0 ? m / 16777216.0f : std::ldexp(1.0f + m / 1024.0f, e - 15);
        }
    } else if (t2 == 0x1406) {
        gl.glReadPixels(0, 0, kFcW, kFcH, (U)f2, 0x1406, px.data());
    } else {
        std::vector<uint8_t> bv((size_t)kFcW * kFcH * 4);
        gl.glReadPixels(0, 0, kFcW, kFcH, 0x1908, 0x1401, bv.data());
        for (size_t i = 0; i < bv.size(); ++i) px[i] = bv[i] / 255.0f;
    }
    gl.glBindFramebuffer(0x8CA8, (U)rfb);
    gl.glBindFramebuffer(0x8CA9, (U)dfb);
    const uint64_t fr = gl_frame_count();
    auto& H = g_fc_hist[stage];
    if (g_fc_frame[stage] + 1 != fr) H[0].clear(), H[1].clear(), H[2].clear();  // a gap: start over
    g_fc_frame[stage] = fr;
    H[0].swap(H[1]), H[1].swap(H[2]);
    H[2].resize((size_t)kFcW * kFcH);
    for (int i = 0; i < kFcW * kFcH; ++i) H[2][i] = 0.2126f * px[i * 4] + 0.7152f * px[i * 4 + 1] + 0.0722f * px[i * 4 + 2];
    if (stage == 1) {
        g_fc_tag.resize((size_t)kFcW * kFcH);
        for (int i = 0; i < kFcW * kFcH; ++i) g_fc_tag[i] = px[i * 4 + 3];
    }
}
// the autorace's race pictures (owner, 2026-12-12: Dragon Canyon's exposure against the PC video, measured): the final picture at the swap
// blitted down to kThW x kThH and read back - a full-size readback of the HDR (half float) screen crashed ANGLE (Texture::getBytes,
// run 1212m). Written as <path> (PNG: linear values -> sRGB when the screen is half float, clamped) and <path>.f32 (the values as stored,
// RGBA float32, rows bottom-up) for measuring
// (the Mac bench: SAART_SHOT_SIZE=WxH for larger ones)
const std::pair<int, int> kThSize = [] {
    int w = 384, h = 216;
    if (const char* e = std::getenv("SAART_SHOT_SIZE")) std::sscanf(e, "%dx%d", &w, &h);
    return std::pair<int, int>{std::min(std::max(w, 16), 4096), std::min(std::max(h, 16), 4096)};
}();
const int kThW = kThSize.first, kThH = kThSize.second;
U g_th_fb = 0, g_th_tex = 0;
bool g_th_half = false, g_th_failed = false;
void final_thumb(int w, int h, const std::string& path) {
    if (g_th_failed || !g_blit || w <= 0 || h <= 0) return;
    I rfb = 0, dfb = 0;
    gl.glGetIntegerv(0x8CAA, &rfb);
    gl.glGetIntegerv(0x8CA6, &dfb);
    if (!g_th_fb) {
        gl.glBindFramebuffer(0x8D40, 0);
        I type = 0;
        gl.glGetIntegerv(0x8B9A, &type);
        g_th_half = type == 0x140B || type == 0x8D61;
        g_th_tex = make_target_tex(kThW, kThH, 0x1908, g_th_half ? 0x8D61 : 0x1401, 0x2601);
        gl.glGenFramebuffers(1, &g_th_fb);
        gl.glBindFramebuffer(0x8D40, g_th_fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_th_tex, 0);
        const bool ok = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
        char b[120];
        std::snprintf(b, sizeof b, "[thumb] target %s (screen %dx%d, %s)\n", ok ? "on" : "incomplete, off", w, h, g_th_half ? "half float" : "8-bit");
        host_log(b);
        if (!ok) { g_th_failed = true; gl.glBindFramebuffer(0x8CA8, (U)rfb), gl.glBindFramebuffer(0x8CA9, (U)dfb); return; }
    }
    gl.glBindFramebuffer(0x8CA8, 0);
    gl.glBindFramebuffer(0x8CA9, g_th_fb);
    g_blit(0, 0, w, h, 0, 0, kThW, kThH, 0x4000, 0x2601);
    gl.glBindFramebuffer(0x8D40, g_th_fb);
    std::vector<float> px((size_t)kThW * kThH * 4);
    I f2 = 0, t2 = 0;
    gl.glGetIntegerv(0x8B9B, &f2);
    gl.glGetIntegerv(0x8B9A, &t2);
    if (t2 == 0x140B || t2 == 0x8D61) {
        std::vector<uint16_t> hv(px.size());
        gl.glReadPixels(0, 0, kThW, kThH, (U)f2, (U)t2, hv.data());
        for (size_t i = 0; i < hv.size(); ++i) {
            const int e = (hv[i] >> 10) & 31, m = hv[i] & 1023;
            const float v = e == 0 ? m / 16777216.0f : std::ldexp(1.0f + m / 1024.0f, e - 15);
            px[i] = (hv[i] & 0x8000) ? -v : v;
        }
    } else {
        std::vector<uint8_t> bv(px.size());
        gl.glReadPixels(0, 0, kThW, kThH, 0x1908, 0x1401, bv.data());
        for (size_t i = 0; i < bv.size(); ++i) px[i] = bv[i] / 255.0f;
    }
    gl.glBindFramebuffer(0x8CA8, (U)rfb);
    gl.glBindFramebuffer(0x8CA9, (U)dfb);
    if (FILE* f = std::fopen((path + ".f32").c_str(), "wb")) { std::fwrite(px.data(), sizeof(float), px.size(), f); std::fclose(f); }
    std::vector<uint8_t> out(px.size());
    double lum = 0, mx = 0;
    for (int y = 0; y < kThH; ++y)
        for (int x = 0; x < kThW; ++x) {
            const size_t si = ((size_t)y * kThW + x) * 4, di = ((size_t)(kThH - 1 - y) * kThW + x) * 4;
            for (int k = 0; k < 3; ++k) {
                float v = std::min(std::max(px[si + k], 0.0f), 1.0f);
                if (g_th_half) v = v <= 0.0031308f ? 12.92f * v : 1.055f * std::pow(v, 1.0f / 2.4f) - 0.055f;
                out[di + k] = (uint8_t)(v * 255.0f + 0.5f);
            }
            out[di + 3] = 255;
            const double l = 0.2126 * px[si] + 0.7152 * px[si + 1] + 0.0722 * px[si + 2];
            lum += l, mx = std::max(mx, l);
        }
    png_write_rgba(path, out.data(), kThW, kThH);
    char b[200];
    std::snprintf(b, sizeof b, "[thumb] %s: %dx%d of %dx%d, stored %s, mean luminance %.3f, max %.3f\n", path.c_str(), kThW, kThH, w, h,
                  (t2 == 0x140B || t2 == 0x8D61) ? "half float" : "8-bit", lum / (kThW * kThH), mx);
    host_log(b);
}
void flickchk_stage(int stage) {  // 0 / 1: the scene framebuffer
    if (!kFlickChk || stage > 1 || g_fc_failed[stage] || !g_scene_fb || g_w <= 0 || g_h <= 0 || !g_blit) return;
    flickchk_grab(stage, g_scene_fb, g_w, g_h);
}
void flickchk_final(int w, int h) {  // at the swap, the default framebuffer
    if (!kFlickChk || g_fc_failed[2] || !g_blit || w <= 0 || h <= 0) return;
    const uint64_t fr = gl_frame_count();
    if (g_fc_frame[1] != fr && g_fc_frame[1] + 1 != fr) return;  // not a 3D frame
    flickchk_grab(2, 0, w, h);
    auto& F = g_fc_hist[2];
    if (F[0].empty() || F[1].empty()) return;
    auto have = [&](int st) { const auto& X = g_fc_hist[st]; return !X[0].empty() && !X[1].empty() && !X[2].empty(); };
    const bool h0 = have(0), h1 = have(1);
    auto flick = [](float a, float b, float c) {
        const float d1 = b - a, d2 = c - b;
        return std::fabs(d1) > 0.06f && std::fabs(d2) > 0.06f && d1 * d2 < 0.0f && std::fabs(c - a) < 0.5f * std::min(std::fabs(d1), std::fabs(d2));
    };
    int n = 0;
    std::vector<int> hits;
    // (the middle of the picture only, away from the HUD - build 032046: the touch controls / HUD at the edges took nearly every line)
    for (int i = 0; i < kFcW * kFcH; ++i) {
        const int x = i % kFcW, y = i / kFcW;
        if (x < kFcW / 10 || x >= kFcW - kFcW / 10 || y < kFcH / 4 || y >= kFcH - kFcH / 4) continue;
        if (flick(F[0][i], F[1][i], F[2][i])) { ++n; if (hits.size() < 4) hits.push_back(i); }
    }
    if (n > 0) ++g_fc_events;
    {   // the jitter A/B: this frame's counts, camera still (moved under 0.02 units since the last frame)
        float cam[3] = {0, 0, 0};
        gl_game_camera(cam);
        const float dx = cam[0] - g_fc_cam_prev[0], dy = cam[1] - g_fc_cam_prev[1], dz = cam[2] - g_fc_cam_prev[2];
        g_fc_cam_prev[0] = cam[0], g_fc_cam_prev[1] = cam[1], g_fc_cam_prev[2] = cam[2];
        const int mode = g_fc_freeze ? 1 : 0;
        if (dx * dx + dy * dy + dz * dz < 0.0004f && (fr % 300) > 3) {  // (a few frames after each switch left out)
            int ns = 0;
            if (h0) {
                const auto& S0 = g_fc_hist[0];
                for (int y = kFcH / 4; y < kFcH - kFcH / 4; ++y)
                    for (int x = kFcW / 10; x < kFcW - kFcW / 10; ++x) {
                        const int si = y * kFcW + x;
                        ns += flick(S0[0][si], S0[1][si], S0[2][si]);
                    }
            }
            g_fc_ab_pts[mode] += n, g_fc_ab_scene[mode] += ns, ++g_fc_ab_frames[mode];
        }
        g_fc_freeze = (fr / 300) % 2 == 1;
        if (fr % 1200 == 0 && (g_fc_ab_frames[0] || g_fc_ab_frames[1])) {
            char b[300];
            std::snprintf(b, sizeof b, "[flickchk] jitter A/B, camera still: jitter ON %llu frames, %.1f flickering points / frame in the final picture, %.1f in the "
                          "scene | jitter HELD %llu frames, %.1f final, %.1f scene\n", (unsigned long long)g_fc_ab_frames[0],
                          g_fc_ab_frames[0] ? g_fc_ab_pts[0] / g_fc_ab_frames[0] : 0.0, g_fc_ab_frames[0] ? g_fc_ab_scene[0] / g_fc_ab_frames[0] : 0.0,
                          (unsigned long long)g_fc_ab_frames[1], g_fc_ab_frames[1] ? g_fc_ab_pts[1] / g_fc_ab_frames[1] : 0.0,
                          g_fc_ab_frames[1] ? g_fc_ab_scene[1] / g_fc_ab_frames[1] : 0.0);
            host_log(b);
            g_fc_ab_pts[0] = g_fc_ab_pts[1] = g_fc_ab_scene[0] = g_fc_ab_scene[1] = 0, g_fc_ab_frames[0] = g_fc_ab_frames[1] = 0;
        }
    }
    if (fr % 600 == 0 && h1) {  // the grids' alignment: the final picture against the composited scene, as read and upside down
        auto corr = [&](bool flip) {
            const auto& A = F[2];
            const auto& Bv = g_fc_hist[1][2];
            double sa = 0, sb = 0, saa = 0, sbb = 0, sab = 0;
            int cnt = 0;
            for (int y = kFcH / 4; y < kFcH - kFcH / 4; ++y)
                for (int x = kFcW / 10; x < kFcW - kFcW / 10; ++x) {
                    const double a = A[y * kFcW + x], b = Bv[(flip ? kFcH - 1 - y : y) * kFcW + x];
                    sa += a, sb += b, saa += a * a, sbb += b * b, sab += a * b, ++cnt;
                }
            const double va = saa / cnt - (sa / cnt) * (sa / cnt), vb = sbb / cnt - (sb / cnt) * (sb / cnt);
            return va > 1e-9 && vb > 1e-9 ? (sab / cnt - (sa / cnt) * (sb / cnt)) / std::sqrt(va * vb) : 0.0;
        };
        char b2[160];
        std::snprintf(b2, sizeof b2, "[flickchk] grids: final vs composited correlation %.2f as read, %.2f flipped\n", corr(false), corr(true));
        host_log(b2);
    }
    if (fr % 600 == 0) {
        char b[160];
        std::snprintf(b, sizeof b, "[flickchk] last ~600 frames: %llu frames with flickering points in the final picture\n", (unsigned long long)g_fc_events);
        host_log(b);
        g_fc_events = 0;
    }
    // the tap recorder aimed by the checker (owner, 2026-12-11, build 034947: parked at the loop, most flicker already in the scene, world
    // pixels with a small sun share): a world point flickering in the scene before the effects - at most 4 captures, 10 s apart
    {
        static uint64_t last_cap = 0;
        static int caps = 0;
        constexpr int kCaps = 0;  // (4 for build 040118; off for the jitter A/B - each capture stalls the game)
        if (h0 && caps < kCaps && fr > 1200 && fr - last_cap > 600)
            for (int i : hits) {
                const int x = i % kFcW, y = i / kFcW, si = (kFcH - 1 - y) * kFcW + x;
                const auto& S0 = g_fc_hist[0];
                if (!flick(S0[0][si], S0[1][si], S0[2][si]) || g_fc_tag.empty() || g_fc_tag[si] < 0.016f) continue;
                const float sx = (x + 0.5f) / kFcW, sy = 1.0f - (y + 0.5f) / kFcH;  // screen, from the left / top
                char b[200];
                std::snprintf(b, sizeof b, "[flickchk] capture %d: the tap recorder at %.3f %.3f (scene %.2f %.2f %.2f, tag %.3f)\n", caps + 1, sx, sy, S0[0][si],
                              S0[1][si], S0[2][si], g_fc_tag[si]);
                host_log(b);
                gl_set_probe_point(sx, sy);
                gl_request_trace();
                last_cap = fr, ++caps;
                break;
            }
    }
    if (n < 2 || g_fc_lines >= 3000) return;
    ++g_fc_lines;
    float cam[3] = {0, 0, 0};
    gl_game_camera(cam);
    char b[300];
    std::snprintf(b, sizeof b, "[flickchk] frame %llu: %d points flicker in the final picture; camera %.0f %.0f %.0f:", (unsigned long long)fr, n, cam[0], cam[1], cam[2]);
    std::string o = b;
    for (int i : hits) {
        const int x = i % kFcW, y = i / kFcW;
        // (the final picture's rows are upside down against the scene's - '[flickchk] grids' correlation 0.8-0.9 flipped, ~0 as read)
        const int si = (kFcH - 1 - y) * kFcW + x;
        auto v = [&](int st, int k) { return st == 2 ? g_fc_hist[2][k][i] : (st == 0 ? h0 : h1) ? g_fc_hist[st][k][si] : -1.0f; };
        std::snprintf(b, sizeof b, " | at %.2f %.2f final %.2f %.2f %.2f, scene %.2f %.2f %.2f, composited %.2f %.2f %.2f, tag %.3f", (x + 0.5f) / kFcW,
                      (y + 0.5f) / kFcH, v(2, 0), v(2, 1), v(2, 2), v(0, 0), v(0, 1), v(0, 2), v(1, 0), v(1, 1), v(1, 2), g_fc_tag.empty() ? -1.0f : g_fc_tag[si]);
        o += b;
    }
    host_log(o + "\n");
}
void ms_resolve() {
    if (!g_ms_fb || !g_ms_dirty) return;
    g_ms_dirty = false;
    I rd = 0, dr = 0;
    gl.glGetIntegerv(0x8CAA, &rd);  // READ_FRAMEBUFFER_BINDING
    gl.glGetIntegerv(0x8CA6, &dr);  // DRAW_FRAMEBUFFER_BINDING
    gl.glBindFramebuffer(0x8CA8, g_ms_fb);      // READ_FRAMEBUFFER
    gl.glBindFramebuffer(0x8CA9, g_scene_fb);   // DRAW_FRAMEBUFFER
    const I sc = gl_state_get(0x0C11);
    if (sc) gl.glDisable(0x0C11);  // the blit is cut by the scissor test
    g_blit(0, 0, g_w, g_h, 0, 0, g_w, g_h, 0x4000 | 0x100 | 0x400, 0x2600);  // colour, depth, stencil; NEAREST
    if (sc) gl.glEnable(0x0C11);
    // left bound: the scene framebuffer (the multisampled one is done for this frame)
    gl.glBindFramebuffer(0x8CA8, (U)(rd == (I)g_ms_fb ? g_scene_fb : (U)rd));
    gl.glBindFramebuffer(0x8CA9, (U)(dr == (I)g_ms_fb ? g_scene_fb : (U)dr));
    if (++g_ms_resolves == 1) host_log("[aa] MSAA: first resolve\n");
}
void init(void* (*get_proc)(const char*)) {
    if (!get_proc) return;
    g_fb_tex_ms = reinterpret_cast<void(SSAO_CALL*)(U, U, U, U, I, I)>(get_proc("glFramebufferTexture2DMultisampleEXT"));
    g_rb_ms = reinterpret_cast<void(SSAO_CALL*)(U, I, U, I, I)>(get_proc("glRenderbufferStorageMultisample"));
    if (!g_rb_ms) g_rb_ms = reinterpret_cast<void(SSAO_CALL*)(U, I, U, I, I)>(get_proc("glRenderbufferStorageMultisampleANGLE"));
    g_blit = reinterpret_cast<void(SSAO_CALL*)(I, I, I, I, I, I, I, I, U, U)>(get_proc("glBlitFramebuffer"));
    if (!g_blit) g_blit = reinterpret_cast<void(SSAO_CALL*)(I, I, I, I, I, I, I, I, U, U)>(get_proc("glBlitFramebufferANGLE"));
    g_gen_rb = reinterpret_cast<void(SSAO_CALL*)(I, U*)>(get_proc("glGenRenderbuffers"));
    g_bind_rb = reinterpret_cast<void(SSAO_CALL*)(U, U)>(get_proc("glBindRenderbuffer"));
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(SSAO_CALL*) args>(get_proc(#name));            \
    if (!gl.name) all = false;
    SSAO_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
    g_mode = host_config().ssao;
    if (!all) host_log("[ssao] unavailable: missing GL entry points (needs OES_vertex_array_object)\n");
}

void renderbuffer_storage(U rb, U fmt, I w, I h) {
    g_rb_fmt[rb] = fmt;
    g_rb_size[rb] = {w, h};
}

// Depth textures that can also carry stencil: needed for the swap (else the game keeps its renderbuffer)
bool depth_stencil_textures() {
    static int ok = -1;
    if (ok < 0) {
        const char* e = (const char*)gl.glGetString(0x1F03);  // GL_EXTENSIONS
        std::string ext = e ? e : "";
        ok = (ext.find("GL_ANGLE_depth_texture") != std::string::npos || ext.find("GL_OES_depth_texture") != std::string::npos) &&
             ext.find("GL_OES_packed_depth_stencil") != std::string::npos;
        if (!ok) host_log("[ssao] unavailable: no depth-stencil textures (GL_*_depth_texture + GL_OES_packed_depth_stencil)\n");
    }
    return ok == 1;
}

bool framebuffer_renderbuffer(U attachment, U rb) {
    if (!g_ok || (attachment != 0x8D00 && attachment != 0x8D20) || !depth_stencil_textures()) return false;
    auto f = g_rb_fmt.find(rb);
    if (f == g_rb_fmt.end() || f->second != 0x88F0) return false;  // DEPTH24_STENCIL8_OES only
    auto it = g_rb_tex.find(rb);
    if (it == g_rb_tex.end()) {
        if (g_depth_tex) return false;  // one scene framebuffer only
        I bound = 0;
        gl.glGetIntegerv(0x8069, &bound);
        auto sz = g_rb_size[rb];
        U t = make_target_tex(sz.first, sz.second, 0x84F9, 0x84FA, 0x2600);  // DEPTH_STENCIL_OES, UNSIGNED_INT_24_8_OES
        gl.glBindTexture(0x0DE1, (U)bound);
        it = g_rb_tex.emplace(rb, t).first;
        g_depth_tex = t;
        g_w = sz.first;
        g_h = sz.second;
    }
    I fb = 0;
    gl.glGetIntegerv(0x8CA6, &fb);
    g_scene_fb = (U)fb;
    gl.glFramebufferTexture2D(0x8D40, attachment, 0x0DE1, it->second, 0);
    // MSAA: with depth and stencil attached (the game's last step), the colour texture and the depth-stencil texture
    // re-attached multisampled; an incomplete framebuffer goes back to single-sampled (logged)
    const int aa = (int)std::lround(host_config().aa_mode);
    if (attachment == 0x8D20 && (aa == 2 || aa == 3)) {
        const char* e = (const char*)gl.glGetString(0x1F03);
        const std::string ext = e ? e : "";
        {  // checker: what the driver offers for multisampling (owner, 2026-11-16: incomplete 0x8d56 with the depth texture)
            std::string list;
            for (size_t a = 0; a < ext.size();) {
                size_t b = ext.find(' ', a);
                if (b == std::string::npos) b = ext.size();
                const std::string x = ext.substr(a, b - a);
                if (x.find("ultisample") != std::string::npos || x.find("blit") != std::string::npos || x.find("depth") != std::string::npos ||
                    x.find("resolve") != std::string::npos)
                    list += " " + x;
                a = b + 1;
            }
            const char* ver = (const char*)gl.glGetString(0x1F02);
            host_log(std::string("[aa] GL ") + (ver ? ver : "?") + "; extensions:" + list + "\n");
        }
        I maxs = 0;
        gl.glGetIntegerv(0x8D57, &maxs);  // MAX_SAMPLES
        I ctype = 0, cname = 0;
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &ctype);
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &cname);
        const I samples = std::min(aa == 2 ? 2 : 4, maxs);
        std::string why;
        if (!g_rb_ms || !g_blit || !g_gen_rb || !g_bind_rb) why = "no multisampled renderbuffers / blit";
        else if (ctype != 0x1702) why = "the colour attachment is not a texture";
        else if (samples < 2) why = "MAX_SAMPLES " + std::to_string(maxs);
        if (why.empty()) {
            const bool half = gl_is_hdr_target((uint32_t)cname);
            I prev_rb = 0;
            gl.glGetIntegerv(0x8CA7, &prev_rb);  // RENDERBUFFER_BINDING
            U rb[2] = {0, 0};
            g_gen_rb(2, rb);
            g_bind_rb(0x8D41, rb[0]);
            g_rb_ms(0x8D41, samples, half ? 0x881A : 0x8058, g_w, g_h);  // RGBA16F / RGBA8: the scene texture's own
            g_bind_rb(0x8D41, rb[1]);
            g_rb_ms(0x8D41, samples, 0x88F0, g_w, g_h);  // DEPTH24_STENCIL8
            g_bind_rb(0x8D41, (U)prev_rb);
            U mfb = 0;
            gl.glGenFramebuffers(1, &mfb);
            gl.glBindFramebuffer(0x8D40, mfb);
            gl.glFramebufferRenderbuffer(0x8D40, 0x8CE0, 0x8D41, rb[0]);
            gl.glFramebufferRenderbuffer(0x8D40, 0x8D00, 0x8D41, rb[1]);
            gl.glFramebufferRenderbuffer(0x8D40, 0x8D20, 0x8D41, rb[1]);
            const U st = gl.glCheckFramebufferStatus(0x8D40);
            gl.glBindFramebuffer(0x8D40, (U)fb);
            if (st == 0x8CD5) {
                g_ms_fb = mfb, g_ms_samples = samples;
                host_log("[aa] MSAA " + std::to_string(samples) + "x: multisampled framebuffer " + std::to_string(mfb) + " (" + (half ? "RGBA16F" : "RGBA8") +
                         " + D24S8, " + std::to_string(g_w) + "x" + std::to_string(g_h) + "), resolved into the scene framebuffer " + std::to_string(fb) + "\n");
            } else {
                char b[64];
                std::snprintf(b, sizeof b, "multisampled framebuffer incomplete (0x%04x)", st);
                why = b;
            }
        }
        if (!why.empty()) {
        host_log("[aa] MSAA off: " + why + " - FXAA instead\n");
        host_config().aa_fxaa_fallback = true;
        }
    }
    // The game attaches colour first, then depth, then stencil. Once both depth and stencil carry the texture,
    // check the framebuffer; if the host can't render to it, go back to the game's renderbuffer for good.
    if (attachment == 0x8D20 && gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
        gl.glFramebufferRenderbuffer(0x8D40, 0x8D00, 0x8D41, rb);
        gl.glFramebufferRenderbuffer(0x8D40, 0x8D20, 0x8D41, rb);
        g_depth_tex = 0;
        g_scene_fb = 0;
        g_ok = false;
        host_log("[ssao] unavailable: framebuffer with a depth-stencil texture is incomplete; using the game's renderbuffer\n");
        return true;
    }
    char b[128];
    std::snprintf(b, sizeof b, "[ssao] framebuffer %d: 0x%04x -> depth-stencil texture %u (%dx%d) instead of renderbuffer %u\n",
                  fb, attachment, it->second, g_w, g_h, rb);
    host_log(b);
    return true;
}


// ---- TAA (HostConfig::aa_mode 4; owner, 2026-11-16: "smooth out jaggies at lower render resolutions") ----
// The scene's camera matrices are offset by a sub-pixel Halton (2, 3) pattern of 8 (gles_host glUniformMatrix4fv; the
// effects keep the unjittered g_frame_vp). At the final pass the scene's colour (HDR, the depth's own orientation) is
// blended with the previous result, reprojected through depth (current inverse, previous view-projection, unjittered)
// and clamped to the current 3x3 neighbourhood (mean +- spread, tone-mapped space); ~8 % new a frame, more in motion.
// (Tuning, owner 2026-11-16 - ghosting on racers ahead, soft: history alpha = camera distance, a mismatch rejects the
// history; Catmull-Rom history sampling; clamp 1.25 -> 1.0 spread; 0.1 -> 0.08.)
// Written back into the scene texture (rgb; the alpha tags kept). History reset on a size change or no camera.
const char* kFsTaa = R"(
precision highp float;
uniform sampler2D u_cur;
uniform sampler2D u_hist;
uniform sampler2D u_depth;
uniform mat4 u_inv_vp;
uniform mat4 u_prev_vp;
uniform vec4 u_flip;
uniform vec4 u_px;   // 1 / w, 1 / h, history valid, base blend
uniform vec2 u_tol;  // depth rejection: relative tolerance (half-float history / 8-bit), -
varying vec2 v_uv;
vec3 tm(vec3 c) { return c / (1.0 + max(c.r, max(c.g, c.b))); }
vec3 itm(vec3 c) { return c / max(1.0 - max(c.r, max(c.g, c.b)), 1e-3); }
float enc(float w) { return w / (w + 16.0); }   // camera distance in the history's alpha (0..1)
float dec(float e) { return 16.0 * e / max(1.0 - e, 1e-4); }
// Catmull-Rom history (9 bilinear taps folded to 5, corners dropped): the repeated resampling stays sharp
vec3 hist_cr(vec2 uv) {
    vec2 res = 1.0 / u_px.xy, p = uv * res - 0.5, f = fract(p), t1 = floor(p) + 0.5;
    vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f)), w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
    vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f)), w3 = f * f * (-0.5 + 0.5 * f);
    vec2 w12 = w1 + w2, tc12 = (t1 + w2 / w12) * u_px.xy, tc0 = (t1 - 1.0) * u_px.xy, tc3 = (t1 + 2.0) * u_px.xy;
    vec3 r = texture2D(u_hist, vec2(tc12.x, tc0.y)).rgb * (w12.x * w0.y) + texture2D(u_hist, vec2(tc0.x, tc12.y)).rgb * (w0.x * w12.y) +
             texture2D(u_hist, tc12).rgb * (w12.x * w12.y) + texture2D(u_hist, vec2(tc3.x, tc12.y)).rgb * (w3.x * w12.y) +
             texture2D(u_hist, vec2(tc12.x, tc3.y)).rgb * (w12.x * w3.y);
    float n = w12.x * w0.y + w0.x * w12.y + w12.x * w12.y + w3.x * w12.y + w12.x * w3.y;
    return max(r / n, vec3(0.0));
}
void main() {
    vec3 c = tm(texture2D(u_cur, v_uv).rgb);
    vec3 m1 = vec3(0.0), m2 = vec3(0.0), lo = c, hi = c;
    for (int y = -1; y <= 1; y++) {
        for (int x = -1; x <= 1; x++) {
            vec3 s = tm(texture2D(u_cur, v_uv + vec2(float(x), float(y)) * u_px.xy).rgb);
            m1 += s; m2 += s * s; lo = min(lo, s); hi = max(hi, s);
        }
    }
    float d = texture2D(u_depth, v_uv).r;
    vec4 w = vec4(v_uv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0) * u_flip * u_inv_vp;
    float cw = 1.0 / max(abs(w.w), 1e-6);  // this pixel's camera distance (clip w)
    if (u_px.z < 0.5) { gl_FragColor = vec4(itm(c), enc(cw)); return; }
    // added light this frame (the HDR display's mark: alpha > 1 = 16 x an additive draw's colour, gles_host edr_begin) - the
    // speed-line cones, sparks, boost flames: this frame only (owner, 2026-11-30: speed lines gone since ~11-16, when TAA came
    // in - camera-fixed, scrolling streaks have no history to reproject, so the blend smeared them into a faint edge wash)
    if (texture2D(u_cur, v_uv).a > 1.0) { gl_FragColor = vec4(itm(c), enc(cw)); return; }
    vec3 mu = m1 / 9.0, sd = sqrt(max(m2 / 9.0 - mu * mu, 0.0));
    vec3 blo = max(lo, mu - sd), bhi = min(hi, mu + sd);
    vec4 p = vec4(w.xyz / w.w, 1.0) * u_prev_vp;
    vec2 puv = (p.xy * u_flip.xy / p.w) * 0.5 + 0.5;
    if (p.w <= 0.0 || puv.x < 0.0 || puv.y < 0.0 || puv.x > 1.0 || puv.y > 1.0) { gl_FragColor = vec4(itm(c), enc(cw)); return; }
    // depth rejection: the surface that was at puv last frame is not where this one would have been (a moving racer,
    // or what it uncovered) - this frame alone
    float hw = dec(texture2D(u_hist, puv).a);
    if (abs(hw - p.w) > u_tol.x * p.w) { gl_FragColor = vec4(itm(c), enc(cw)); return; }
    vec3 h = clamp(tm(hist_cr(puv)), blo, bhi);
    float vel = length((puv - v_uv) / u_px.xy);
    float a = clamp(u_px.w + vel * 0.01, u_px.w, 0.35);
    gl_FragColor = vec4(itm(mix(h, c, a)), enc(cw));
}
)";
const char* kFsTaaCopy = R"(
precision highp float;
uniform sampler2D u_tex;
varying vec2 v_uv;
void main() { gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb, 1.0); }
)";
U g_taa_prog = 0, g_taa_copy = 0, g_taa_tex[2] = {0, 0}, g_taa_fb[2] = {0, 0};
int g_taa_w = 0, g_taa_h = 0, g_taa_cur = 0;
bool g_taa_hist = false, g_taa_half = false;
std::array<float, 16> g_taa_prev_vp{};
uint64_t g_taa_frames = 0;
float halton(int i, int b) { float f = 1.0f, r = 0.0f; for (; i > 0; i /= b) f /= (float)b, r += f * (float)(i % b); return r; }
bool taa_on() {
    const long m = std::lround(host_config().aa_mode);
    return m >= 4 && m <= 6 && g_ok && !g_failed && g_scene_fb && g_depth_tex && g_w > 0;
}
float g_taa_jit[2] = {0, 0};  // the last jitter given, scene pixels (TAA UPSCALE)
std::array<float, 16> g_taau_prev_vp{};
bool g_taau_prev_ok = false;
bool taa_jitter(float& jx, float& jy) {
    if (!taa_on()) return false;
    const int i = gl_lightdiag_jitter_frozen() || g_fc_freeze ? 1 : (int)(g_fx_frame % (std::lround(host_config().aa_mode) == 6 ? 32 : 8)) + 1;  // (g_fc_freeze: the [flickchk] A/B)  // (light breakdown strip test: held)
    g_taa_jit[0] = halton(i, 2) - 0.5f, g_taa_jit[1] = halton(i, 3) - 0.5f;
    jx = g_taa_jit[0] * 2.0f / (float)g_w;
    jy = g_taa_jit[1] * 2.0f / (float)g_h;
    return true;
}
bool taa_jitter_px(float& px, float& py) {
    if (!taa_on()) return false;
    px = g_taa_jit[0], py = g_taa_jit[1];
    return true;
}
bool taau_inputs(TaauIn& o) {
    if (std::lround(host_config().aa_mode) < 5 || !taa_on() || !g_have_vp) { g_taau_prev_ok = false; return false; }
    float cam[3];
    if (!shadows::invert_view_proj(g_frame_vp.data(), o.inv_vp, cam)) { g_taau_prev_ok = false; return false; }
    o.depth = g_depth_tex;
    std::memcpy(o.vp, g_frame_vp.data(), 64);
    std::memcpy(o.prev_vp, g_taau_prev_vp.data(), 64);
    o.prev_ok = g_taau_prev_ok;
    shadows::buffer_flip(o.flip);
    o.jit[0] = g_taa_jit[0], o.jit[1] = g_taa_jit[1];
    o.scene_tex = 0;
    if (g_scene_fb) {  // (the colour attachment, as the composite finds it)
        I prev = 0, type = 0, tex = 0;
        gl.glGetIntegerv(0x8CA6, &prev);
        gl.glBindFramebuffer(0x8D40, g_scene_fb);
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &type);
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &tex);
        gl.glBindFramebuffer(0x8D40, (U)prev);
        if (type == 0x1702) o.scene_tex = (uint32_t)tex;
    }
    return true;
}
void taau_done() { g_taau_prev_vp = g_frame_vp, g_taau_prev_ok = true; }
bool taa_scene_bound(uint32_t fb) { return fb && fb == g_scene_fb; }
void taa_resolve() {
    if (!taa_on() || !g_have_vp || std::lround(host_config().aa_mode) >= 5) { g_taa_hist = false; return; }  // (5: gl_fsr)
    I ctype = 0, cname = 0;
    Saved s;
    save(s);
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &ctype);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &cname);
    float inv[16], cam[3];
    if (ctype != 0x1702 || !(g_vao || create_resources()) || !shadows::invert_view_proj(g_frame_vp.data(), inv, cam)) { restore(s); g_taa_hist = false; return; }
    const bool half = gl_is_hdr_target((uint32_t)cname);
    if (!g_taa_prog) {
        g_taa_prog = link(kFsTaa), g_taa_copy = link(kFsTaaCopy);
        host_log(g_taa_prog && g_taa_copy ? "[aa] TAA: shaders ready\n" : "[aa] TAA: shaders failed - off\n");
    }
    if (!g_taa_prog || !g_taa_copy) { restore(s); return; }
    if (g_taa_w != g_w || g_taa_h != g_h || g_taa_half != half || !g_taa_tex[0]) {
        for (int k = 0; k < 2; ++k) {
            if (g_taa_tex[k]) gl.glDeleteTextures(1, &g_taa_tex[k]);
            if (!g_taa_fb[k]) gl.glGenFramebuffers(1, &g_taa_fb[k]);
            g_taa_tex[k] = make_target_tex(g_w, g_h, 0x1908, half ? 0x8D61 : 0x1401, 0x2601);
            gl.glBindFramebuffer(0x8D40, g_taa_fb[k]);
            gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_taa_tex[k], 0);
        }
        const U st = gl.glCheckFramebufferStatus(0x8D40);
        g_taa_w = g_w, g_taa_h = g_h, g_taa_half = half, g_taa_hist = false;
        host_log("[aa] TAA: history " + std::to_string(g_w) + "x" + std::to_string(g_h) + (half ? " half-float" : " RGBA8") +
                 (st == 0x8CD5 ? "" : " INCOMPLETE") + "\n");
        if (st != 0x8CD5) { g_failed = true; restore(s); return; }
    }
    float flip[4];
    shadows::buffer_flip(flip);
    const int out = g_taa_cur ^ 1;
    gl.glBindVertexArrayOES(g_vao);
    gl.glDisable(0x0BE2), gl.glDisable(0x0B71), gl.glDepthMask(0), gl.glDisable(0x0B44), gl.glDisable(0x0C11), gl.glDisable(0x0B90);
    gl.glColorMask(1, 1, 1, 1);
    // history + current -> history[out]
    gl.glBindFramebuffer(0x8D40, g_taa_fb[out]);
    gl.glViewport(0, 0, g_w, g_h);
    gl.glUseProgram(g_taa_prog);
    gl.glActiveTexture(0x84C0), gl.glBindTexture(0x0DE1, (U)cname);
    gl.glActiveTexture(0x84C1), gl.glBindTexture(0x0DE1, g_taa_tex[g_taa_cur]);
    gl.glActiveTexture(0x84C2), gl.glBindTexture(0x0DE1, g_depth_tex);
    gl.glUniform1i(gl.glGetUniformLocation(g_taa_prog, "u_cur"), 0);
    gl.glUniform1i(gl.glGetUniformLocation(g_taa_prog, "u_hist"), 1);
    gl.glUniform1i(gl.glGetUniformLocation(g_taa_prog, "u_depth"), 2);
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_taa_prog, "u_inv_vp"), 1, 0, inv);
    gl.glUniformMatrix4fv(gl.glGetUniformLocation(g_taa_prog, "u_prev_vp"), 1, 0, g_taa_prev_vp.data());
    gl.glUniform4fv(gl.glGetUniformLocation(g_taa_prog, "u_flip"), 1, flip);
    const float px[4] = {1.0f / (float)g_w, 1.0f / (float)g_h, g_taa_hist ? 1.0f : 0.0f, 0.08f};
    gl.glUniform4fv(gl.glGetUniformLocation(g_taa_prog, "u_px"), 1, px);
    const float tol[2] = {half ? 0.04f : 0.12f, 0.0f};  // an 8-bit history keeps the distance coarsely
    gl.glUniform2fv(gl.glGetUniformLocation(g_taa_prog, "u_tol"), 1, tol);
    gl.glDrawArrays(4, 0, 3);
    // history[out] -> the scene's colour (rgb; alpha tags kept)
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    gl.glColorMask(1, 1, 1, 0);
    gl.glUseProgram(g_taa_copy);
    gl.glActiveTexture(0x84C0), gl.glBindTexture(0x0DE1, g_taa_tex[out]);
    gl.glUniform1i(gl.glGetUniformLocation(g_taa_copy, "u_tex"), 0);
    gl.glDrawArrays(4, 0, 3);
    g_taa_cur = out, g_taa_hist = true, g_taa_prev_vp = g_frame_vp;
    if (++g_taa_frames == 1) host_log("[aa] TAA: first resolve\n");
    restore(s);
}

// MSAA (owner, 2026-12-19: "fix MSAA ... it breaks Afterburner's water and possibly other things"): our hooks' "is this the scene"
// tests read the bound framebuffer - the multisampled one while the scene draws - so they took it for another target (PC water, capsule
// stencil, blend tags skipped); is_scene_fb accepts both. Mid-scene readers of the scene's textures (the PC water's colour / depth copy,
// the glass's refraction grab) copy the multisampled image into the scene's textures first (ms_resolve_now)
bool is_scene_fb(uint32_t fb) { return fb && ((g_depth_tex && fb == g_scene_fb) || (g_ms_fb && fb == g_ms_fb)); }
// (a copy, the bindings left as they were - owner, same day: "whole track invisible (small pieces visible)" with the first version,
// which switched the rest of the frame to the single-sampled framebuffer: the water code restored the multisampled binding it had
// saved, so everything drawn after the water went to the multisampled image and was never resolved. Now the drawing stays there and
// the scene's own resolve at its end still takes everything)
void ms_resolve_now() {
    if (!g_ms_fb || !g_ms_dirty || !g_blit) return;
    I rd = 0, dr = 0;
    gl.glGetIntegerv(0x8CAA, &rd);  // READ_FRAMEBUFFER_BINDING
    gl.glGetIntegerv(0x8CA6, &dr);  // DRAW_FRAMEBUFFER_BINDING
    gl.glBindFramebuffer(0x8CA8, g_ms_fb);
    gl.glBindFramebuffer(0x8CA9, g_scene_fb);
    const I sc = gl_state_get(0x0C11);
    if (sc) gl.glDisable(0x0C11);
    g_blit(0, 0, g_w, g_h, 0, 0, g_w, g_h, 0x4000 | 0x100 | 0x400, 0x2600);
    if (sc) gl.glEnable(0x0C11);
    gl.glBindFramebuffer(0x8CA8, (U)rd);
    gl.glBindFramebuffer(0x8CA9, (U)dr);
    static int logged = 0;
    if (logged++ < 3) host_log("[aa] MSAA: copied into the scene's textures mid-scene for a scene read (drawing stays multisampled)\n");
}
uint32_t redirect_framebuffer(uint32_t fb) {
    if (g_ms_fb && fb && fb == g_scene_fb && !g_applied) {
        g_ms_dirty = true;
        return g_ms_fb;
    }
    return fb;
}
// Blended draws let through among the solid ones (the 'fade' returns in before_draw) do not write alpha: the scene's alpha is
// the effects' tag (sun share, object, emissive), and particles drawn there (owner, 2026-11-21: "all alpha effects have a faint
// black rectangle" - captures 8560 / 8843, prog 99 before the effects) rewrote it over their quads, which the composite then
// shaded. Restored before the next draw or framebuffer change, if still ours.
bool g_alpha_masked = false;
uint64_t g_alpha_masked_n = 0, g_alpha_kept_n = 0, g_glow_n = 0;
bool g_depth_masked = false;  // checker: let-through blended draws, tags kept / depth-writing (own tag)
void alpha_mask_restore() {
    if (g_depth_masked) {
        g_depth_masked = false;
        gl.glDepthMask(1);
    }
    if (!g_alpha_masked) return;
    g_alpha_masked = false;
    I m[4] = {1, 1, 1, 1};
    gl.glGetIntegerv(0x0C23, m);
    if (!m[3]) gl.glColorMask((uint8_t)m[0], (uint8_t)m[1], (uint8_t)m[2], 1);
}
void alpha_mask_this_draw() {
    ++g_alpha_masked_n;
    I m[4] = {1, 1, 1, 1};
    gl.glGetIntegerv(0x0C23, m);
    if (!m[3]) return;
    gl.glColorMask((uint8_t)m[0], (uint8_t)m[1], (uint8_t)m[2], 0);
    g_alpha_masked = true;
}
// a blended draw let through before the effects: no tag writes, unless it writes depth (a cut-out: a surface, its own tag)
void let_through() {
    // depth test off: a screen glow (owner, 2026-11-21: "a black vignette when going through a tunnel" - capture 7825, Ocean
    // View's tunnel light cones, progs 289 / 262: additive, no depth test, depth writes on; their cone stamped into the depth
    // and tags the effects read, the tunnel shaded as the cone's surface): neither tags nor depth
    if (!gl_state_get(0x0B71)) {
        ++g_glow_n;
        alpha_mask_this_draw();
        I dw = 0;
        gl.glGetIntegerv(0x0B72, &dw);
        if (dw) gl.glDepthMask(0), g_depth_masked = true;
        return;
    }
    if (gl_state_get(0x0B72)) ++g_alpha_kept_n;
    else alpha_mask_this_draw();
}
void before_bind_framebuffer(U fb) {
    alpha_mask_restore();
    if (g_cur_fb == g_scene_fb && g_scene_fb && fb != g_scene_fb && g_opaque > 0 && !g_applied) apply();
    if (g_cur_fb == g_scene_fb && fb != g_scene_fb) ms_resolve();  // leaving the scene without the effects
    g_cur_fb = fb;
}

void before_draw() {
    if (g_learned_clear.exchange(false)) g_not_opaque_end.clear(), g_solid_progs.clear();
    alpha_mask_restore();
    if (g_applied && g_scene_fb && g_cur_fb == g_scene_fb && !gl_state_get(0x0BE2) && gl_state_get(0x0B72) && gl_state_get(0x0B71)) {
        ++g_late_opaque;
        if (g_apply_trigger && g_late_opaque == 3 && g_not_opaque_end.size() < 64 && !g_solid_progs.count(g_apply_trigger) &&
            g_not_opaque_end.insert(g_apply_trigger).second) {
            char b[160];
            std::snprintf(b, sizeof b, "[ssao] blended program %u applied the effects before solid draws (frame %llu): no longer the opaque end\n",
                          g_apply_trigger, (unsigned long long)gl_frame_count());
            host_log(b);
        }
    }
    if (!g_scene_fb || g_cur_fb != g_scene_fb || g_applied) return;
    I blend = 0;
    blend = gl_state_get(0x0BE2);
    if (blend) {
        if (g_opaque > 0 && !g_not_opaque_end.count(g_cur_prog)) {
            // a blended draw that writes depth, of a program that draws solid too, is a cut-out among the solid draws (owner,
            // 2026-11-20: palm stems still flickering - the PC's Ocean View cut-outs (prog 468, blend + depth write) ended the
            // opaque scene every frame, 103 solid draws after the effects; the learning skips programs that draw solid)
            // ... and any blended draw of a program that draws solid too (owner, same day: still flickering while racing - capture
            // 20268: a racer's see-through part, prog 201, blend without depth writes, ended the scene at draw 263 and 116 draws
            // after it lost their shadows; only when a racer was in view at that point of the order): parts of solid objects
            // (kart glass, cut-outs), not the scene's own blended layer, which starts at a blended-only program or the next
            // framebuffer
            // ... but never an additive light overlay (src x alpha + dst, depth tested, no depth writes) - owner, 2026-12-19, Samba
            // Studios' first gorilla: "The hazy and muted is the correct look"; taps 2228 / 6383: its light-beam sprite (prog 520,
            // model 812f7f56) let through before the effects when prog 520 had drawn solid earlier (learned, so "sometimes stuck"),
            // composited under the lighting - vivid; when another blended draw ended the scene first it went on top of the lit scene
            // - the haze, as the PC layers it. Kart glass / cut-outs blend normally (dst 1 - src alpha) or write depth: unchanged
            bool overlay = false;
            if (g_solid_progs.count(g_cur_prog) && gl_state_get(0x0B71) && !gl_state_get(0x0B72)) {
                I dst_rgb = 0;
                gl.glGetIntegerv(0x80C8, &dst_rgb);  // BLEND_DST_RGB
                overlay = dst_rgb == 1;              // GL_ONE
            }
            if (g_solid_progs.count(g_cur_prog) && !overlay) {
                ++g_frame_fades;
                let_through();
                return;
            }
            if (g_solid_progs.count(g_cur_prog) && g_prev_solid > 0 && g_opaque * 5 < g_prev_solid * 4) {
                ++g_fade_skips, ++g_frame_fades;  // a fade among the solid draws: not the opaque end
                let_through();
                return;
            }
            g_apply_trigger = g_cur_prog;
            {
                I src = 0, dst = 0, vp[4] = {0, 0, 0, 0};
                gl.glGetIntegerv(0x80C9, &src);
                gl.glGetIntegerv(0x80C8, &dst);
                gl.glGetIntegerv(0x0BA2, vp);
                std::snprintf(g_trig_info, sizeof g_trig_info, "blend %04x/%04x, depth write %d, viewport %d %d %dx%d, %d fades passed over before it, last frame %d solid",
                              src, dst, gl_state_get(0x0B72), vp[0], vp[1], vp[2], vp[3], g_frame_fades, g_prev_solid);
            }
            apply();
            I now_fb = 0;
            if (g_ms_fb) gl.glGetIntegerv(0x8CA6, &now_fb);
            if (g_ms_fb && now_fb == (I)g_ms_fb) gl.glBindFramebuffer(0x8D40, g_scene_fb);  // (apply restored the multisampled binding)
        } else if (g_opaque > 0) {
            let_through();  // a learned not-the-end program (owner, 2026-11-21: the rectangles stayed - capture 8395's
        }                            // alpha: the flat quad under the kart, let through here, still wrote the tags)
        return;
    }
    ++g_opaque;
    // (the program's bookkeeping once per run of draws - owner, 2026-12-10, "look for potential performance gains": [hookprof] ssao / glass
    // ~2 ms a frame at ~600 draws, two tree lookups and a set insert on every solid draw; consecutive draws mostly share a program)
    static U last_prog = 0;
    static uint64_t last_frame = ~0ull;
    if (g_cur_prog == last_prog && g_fx_frame == last_frame && g_have_vp) return;
    last_prog = g_cur_prog, last_frame = g_fx_frame;
    if (g_solid_progs.insert(g_cur_prog).second) g_not_opaque_end.erase(g_cur_prog);  // (excluded before its first solid draw)
    auto it = g_vp.find(g_cur_prog);
    if (it != g_vp.end()) {
        auto vf = g_vp_frame.find(g_cur_prog);
        if (vf != g_vp_frame.end() && vf->second == g_fx_frame) {
            g_frame_vp = it->second;
            g_have_vp = true;
        } else if (g_latest_vp_frame == g_fx_frame) {
            if (std::memcmp(it->second.data(), g_latest_vp.data(), 64) != 0 && g_stale_vp++ % 50 == 0) {
                char b[120];
                std::snprintf(b, sizeof b, "[ssao] a program's camera was last frame's (%llu times): this frame's used\n",
                              (unsigned long long)g_stale_vp);
                host_log(b);
            }
            g_frame_vp = g_latest_vp;
            g_have_vp = true;
        } else if (!g_have_vp) {  // nothing uploaded this frame yet: the stored one (a still camera)
            g_frame_vp = it->second;
            g_have_vp = true;
        }
    }
}

void use_program(U prog) { g_cur_prog = prog; }

void program_linked(U prog) {
    if (!g_ok) return;
    g_vp_loc[prog] = gl.glGetUniformLocation(prog, "gViewProjection");
    g_vp.erase(prog);
    g_vp_frame.erase(prog);
    g_not_opaque_end.erase(prog);  // (a program name reused: not the same shader)
    g_solid_progs.erase(prog);
}

void uniform_matrix4(I loc, I count, const float* v) {
    if (count < 1 || !v || loc < 0) return;
    auto it = g_vp_loc.find(g_cur_prog);
    if (it == g_vp_loc.end() || it->second != loc) return;
    std::array<float, 16>& m = g_vp[g_cur_prog];
    for (int i = 0; i < 16; ++i) m[i] = v[i];
    g_vp_frame[g_cur_prog] = g_fx_frame;
    if (g_cur_fb == g_scene_fb) g_latest_vp = m, g_latest_vp_frame = g_fx_frame;
}

void scene_size(int32_t& w, int32_t& h) { w = g_w, h = g_h; }
void prewarm() {  // the effects' shaders, compiled before the race (owner, 2026-11-01: a stutter shortly after GO)
    if (!g_ok || g_failed) return;
    const HostConfig& cfg = host_config();
    if (!g_prog_blur) g_prog_blur = link(kFsBlur);
    if (!g_prog_final) g_prog_final = link((std::string("#define FINAL\n") + kFsBlur).c_str());
    if (!g_prog_comp) g_prog_comp = link((std::string(kFsCompHead) + kFsCompMain).c_str());
    const int v = (cfg.ssao > 0 ? 1 : 0) | (cfg.shadows > 0 ? 2 : 0);
    if (v) program_fx(v);
    if (cfg.shadows > 0) program_fx(2);  // (the variant without AO is used where AO is off for a frame)
    if (cfg.shadows > 0) {
        program_comp_sh();
        program_fx(v & 1);  // the effects pass without the shadows (they are looked up in the composite)
    }
    if (!g_prog_lights && !g_lights_failed) {
        g_prog_lights = link(kFsLights);
        g_prog_light_apply = link(kFsLightApply);
    }
}
uint32_t scene_framebuffer() { return g_depth_tex ? g_scene_fb : 0; }
uint32_t scene_depth_texture() { return g_depth_tex; }
float roulette_start() { return g_roulette_start; }
void set_track_shadow_ambient(float v) { g_shadow_ambient_track = v; }
void set_track_ao(const char* folder) {
    const PcAo* f = nullptr;
    for (const PcAo& p : kPcAo)
        if (folder && std::strcmp(folder, p.track) == 0) f = &p;
    g_pc_ao = f;
    if (f) host_log(std::string("[ssao] track ") + f->track + (f->r1 > 0.0f ? ": the PC's AO and tint\n" : ": no AO, as on the PC (the shade under the karts stays)\n"));
}
}  // namespace ssao
void flick_effects_read() {
    using namespace ssao;
    float fx = 0, fy = 0;
    if (!g_scene_fb || g_w <= 0 || g_h <= 0 || !flick_effects_on(fx, fy)) return;
    I prev = 0;
    gl.glGetIntegerv(0x8CA6, &prev);
    gl.glBindFramebuffer(0x8D40, g_scene_fb);
    float flip[4] = {1, 1, 1, 1};
    shadows::buffer_flip(flip);
    const I x = (I)(fx * g_w), y = (I)((flip[1] < 0 ? fy : 1.0f - fy) * g_h);
    I fmt = 0, type = 0;
    gl.glGetIntegerv(0x8B9B, &fmt);
    gl.glGetIntegerv(0x8B9A, &type);
    float c[3] = {0, 0, 0};
    if (type == 0x140B || type == 0x8D61) {
        uint16_t px[4] = {};
        gl.glReadPixels(x, y, 1, 1, (U)fmt, (U)type, px);
        for (int k = 0; k < 3; ++k) {  // half -> float
            const uint16_t h = px[k];
            const int e = (h >> 10) & 31, m = h & 1023;
            c[k] = e == 0 ? m / 16777216.0f : std::ldexp(1.0f + m / 1024.0f, e - 15);
        }
    } else {
        uint8_t px[4] = {};
        gl.glReadPixels(x, y, 1, 1, 0x1908, 0x1401, px);
        for (int k = 0; k < 3; ++k) c[k] = px[k] / 255.0f;
    }
    gl.glBindFramebuffer(0x8D40, (U)prev);
    flick_effects_line(c);
}
namespace ssao {
void set_track_haze(float len, float start, float cap) { g_haze_track_len = len, g_haze_track_start = start, g_haze_track_cap = cap; }
bool frame_view_proj(float out[16]) {
    bool any = false;
    for (float v : g_frame_vp) any = any || v != 0.0f;
    if (any) std::memcpy(out, g_frame_vp.data(), 64);
    return any;
}

void frame_stats(int out[2]) { out[0] = g_applied ? 1 : 0, out[1] = g_opaque; }
bool last_luminance(float* lum, uint64_t* frame) {
    if (!g_lum_have) return false;
    *lum = g_lum_last, *frame = g_lum_last_frame;
    g_lum_have = false;
    return true;
}
void frame_end() {
    ms_resolve();
    // self-check: solid scene draws after the effects were applied (they got no shadows / AO / haze that frame). Per track
    // (owner, 2026-11-16: shadows flickering on Graveyard Gig - the old 100-line budget was spent on Starlight's 3-draw
    // frames first): a frame with 10+ late draws logged (20 per track) with the program that applied the effects and
    // whether it also draws solid (then never excluded - g_solid_progs); every 600 frames a summary of the trigger programs.
    {
        static NameMap<std::array<uint64_t, 3>> by_trig;  // trigger -> frames with late draws, of them 10+, most late
        static uint64_t frames = 0;
        if (g_late_opaque > 0) {
            auto& t = by_trig[g_apply_trigger];
            ++t[0];
            if (g_late_opaque >= 10) ++t[1];
            t[2] = std::max<uint64_t>(t[2], (uint64_t)g_late_opaque);
            if (g_late_opaque >= 10 && g_late_logged < 20) {
                ++g_late_logged;
                char b2[420];
                std::snprintf(b2, sizeof b2, "[ssao] draw check frame %llu: %d solid scene draws after the effects (%d before), applied by %s %u%s; %s\n",
                              (unsigned long long)gl_frame_count(), g_late_opaque, g_opaque, g_apply_trigger ? "blended program" : "framebuffer change",
                              g_apply_trigger, g_apply_trigger && g_solid_progs.count(g_apply_trigger) ? " (it draws solid too)" : "",
                              g_apply_trigger ? g_trig_info : "");
                host_log(b2);
                // (off - owner, 2026-12-19, Temple Trouble: "a large hitch at the first down ramp at the start of the track": this capture,
                // ~1 s (screenshot, shadow-map and scene dumps) once per track, the first time the effects fire early; checkers never stall play)
                if (false && g_late_opaque >= 100 && !g_auto_traced) {
                    g_auto_traced = true;
                    host_log("[ssao] draw check: capturing the next frame (automatic, once per track)\n");
                    gl_request_trace();
                }
            }
        }
        if (++frames % 600 == 0 && (!by_trig.empty() || g_fade_skips)) {
            std::string m = "[ssao] late solid draws, last 600 frames:";
            for (auto& kv : by_trig) {
                char b[120];
                std::snprintf(b, sizeof b, " [prog %u%s: %llu frames, %llu with 10+, most %llu]", kv.first,
                              kv.first && g_solid_progs.count(kv.first) ? " solid too" : "", (unsigned long long)kv.second[0],
                              (unsigned long long)kv.second[1], (unsigned long long)kv.second[2]);
                m += b;
            }
            char f[80];
            std::snprintf(f, sizeof f, " | mid-scene fades passed over: %llu", (unsigned long long)g_fade_skips);
            host_log(m + f + "\n");
            by_trig.clear();
            g_fade_skips = 0;
        }
    }
    if (g_opaque > 0) g_prev_solid = g_opaque + g_late_opaque;
    if (gl_frame_count() % 600 == 0 && (g_alpha_masked_n || g_alpha_kept_n)) {
        char b[240];
        std::snprintf(b, sizeof b, "[ssao] see-through draws before the effects, last 600 frames: %llu drawn without tag writes (%llu glows: no depth either), %llu depth-writing (own tag)\n",
                      (unsigned long long)g_alpha_masked_n, (unsigned long long)g_glow_n, (unsigned long long)g_alpha_kept_n);
        host_log(b);
        g_alpha_masked_n = g_alpha_kept_n = g_glow_n = 0;
    }
    g_frame_fades = 0, g_trig_info[0] = 0;
    g_late_opaque = 0;
    g_apply_trigger = 0;
    g_fog_votes.clear();
    ++g_fx_frame;
    g_opaque = 0;
    g_applied = false;
    g_have_vp = false;
    int r = g_requested.load();
    if (r >= 0 && r != g_mode) {
        g_mode = r;
        host_log(std::string("[ssao] ") + (r == 0 ? "off" : r == 1 ? "on" : "AO term only") + "\n");
    }
}

}  // namespace ssao
}  // namespace guest
