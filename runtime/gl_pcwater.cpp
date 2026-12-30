// PC water (see gl_pcwater.h). Our own translation of the maths in analysis/pc_water.md.
#include "gl_pcwater.h"
#include "gl_bridge.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include "gl_shadows.h"
#include "gl_ssao.h"
#include "host_config.h"
#include "imports_internal.h"
#include "obb_overlay.h"

#if defined(_WIN32) && !defined(_WIN64)
#define PW_CALL __stdcall
#else
#define PW_CALL
#endif

namespace guest {
namespace pcwater {
namespace {

typedef uint32_t U;
typedef int32_t I;

#define PW_FUNCS(X)                                                      \
    X(void, glActiveTexture, (U))                                        \
    X(void, glAttachShader, (U, U))                                      \
    X(void, glBindAttribLocation, (U, U, const char*))                   \
    X(void, glBindBuffer, (U, U))                                        \
    X(void, glBindFramebuffer, (U, U))                                   \
    X(void, glBindTexture, (U, U))                                       \
    X(void, glBlendFuncSeparate, (U, U, U, U))                         \
    X(void, glBufferData, (U, intptr_t, const void*, U))                 \
    X(U, glCheckFramebufferStatus, (U))                                  \
    X(void, glClear, (U))                                                \
    X(void, glClearColor, (float, float, float, float))                  \
    X(void, glColorMask, (uint8_t, uint8_t, uint8_t, uint8_t))           \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDeleteTextures, (I, const U*))                             \
    X(void, glDepthMask, (uint8_t))                                      \
    X(void, glDisable, (U))                                              \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glEnable, (U))                                               \
    X(void, glDrawElements, (U, I, U, const void*))                      \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glFinish, ())                                                \
    X(void, glFramebufferTexture2D, (U, U, U, U, I))                     \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glGenFramebuffers, (I, U*))                                  \
    X(void, glGenerateMipmap, (U))                                       \
    X(void, glGenTextures, (I, U*))                                      \
    X(I, glGetAttribLocation, (U, const char*))                          \
    X(void, glGetBooleanv, (U, uint8_t*))                                \
    X(U, glGetError, ())                                                 \
    X(void, glGetFloatv, (U, float*))                                    \
    X(void, glGetFramebufferAttachmentParameteriv, (U, U, U, I*))        \
    X(void, glGetIntegerv, (U, I*))                                      \
    X(void, glGetProgramInfoLog, (U, I, I*, char*))                      \
    X(void, glGetProgramiv, (U, U, I*))                                  \
    X(void, glGetShaderInfoLog, (U, I, I*, char*))                       \
    X(void, glGetShaderiv, (U, U, I*))                                   \
    X(I, glGetUniformLocation, (U, const char*))                         \
    X(void, glGetUniformfv, (U, I, float*))                              \
    X(void, glGetUniformiv, (U, I, I*))                                  \
    X(uint8_t, glIsEnabled, (U))                                         \
    X(void, glLinkProgram, (U))                                          \
    X(void, glShaderSource, (U, I, const char* const*, const I*))        \
    X(void, glTexImage2D, (U, I, I, I, I, I, U, U, const void*))         \
    X(void, glTexParameteri, (U, U, I))                                  \
    X(void, glUniform1f, (I, float))                                     \
    X(void, glUniform1fv, (I, I, const float*))                          \
    X(void, glUniform1i, (I, I))                                         \
    X(void, glUniform2f, (I, float, float))                              \
    X(void, glUniform3fv, (I, I, const float*))                          \
    X(void, glUniform4fv, (I, I, const float*))                          \
    X(void, glUniformMatrix4fv, (I, I, uint8_t, const float*))           \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glReadPixels, (I, I, I, I, U, U, void*))                     \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))

struct Gl {
#define DECL(ret, name, args) ret(PW_CALL* name) args = nullptr;
    PW_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false;

// data/hd/saartplus/pcwater/<track>.bin (tools/saartplus_build.py track_pcwater_file)
struct Values {
    float fresnel[3], refraction[4], normal_scale[3], sparkle_params[4], sparkle_colour[3];
    float velocity_scale, flow_offset[3], flow_speed, base[3], light[3];
    float shallow[3], deep[3], uv_scale[4], uv_speed[4], weights[2], foam[4], fit_u[3], fit_v[3], foam_off[2];  // WaterShader2, Afterburner
};
const uint32_t kFogW = 256;
struct Node {
    float key[4];  // the Vita node's UV scale and velocity, as the game uploads them
    Values v;
    uint32_t kind = 0;  // 0 WaterShader4, 1 with a flow map, 2 WaterShader2, 3 Afterburner, 4 left to the game
    bool flecks = false;  // + the game water's sparkle flecks (data: kind | 0x100)
    bool glow = false;    // a glowing pool (data: kind | 0x200): the seen-through floor at least u_base bright
    bool lamps = false;   // lit by the PC lamp where the sun is boxed in (data: kind | 0x400 - saartplus_build NO_LIGHTMAP_LAMP_TRACKS)
    uint32_t normal = 0, flow_w = 0, flow_h = 0, flow_type = 0x1401;
    std::vector<uint8_t> fog, flow;  // RGBA (Afterburner's foam map may be half float)
    U tex_fog = 0, tex_flow = 0;
};
struct Normal {
    uint32_t size = 0, mips = 0;
    std::vector<uint8_t> pixels;  // RGBA, every level, largest first
    U tex = 0;
};
float g_lin_e = 0.0f, g_lin_fog[6] = {0, 0, 0, 0, 1, 0};  // (set_linear)
bool g_lamp_lit = false;
float g_lamp_light[3] = {0, 0, 0};
std::mutex g_mu;
std::vector<Node> g_nodes;  // under g_mu: set_track replaces them
std::vector<Normal> g_normals;
std::vector<U> g_old_textures;  // of the last track: deleted on the render thread
float g_old_uv = 1.0f;
bool g_have = false;
uint32_t g_foam_size = 0, g_cube_size = 0;  // Afterburner's foam texture and sky cube (its game program has no cube)
// The sky reflection's scale (the PC's gITMGF, value not readable): with the PC's own sky cube (Afterburner's
// hdr_skycubemap, the raw HDR sky: faces mean blue 0.04 - 0.32) the sky material's gColourMul, 5 7 12 (afterburner_sky.mb
// sky_diff_mat), so the sea reflects the sky as bright as the sky draws. Owner, 2026-12-05: the PC's sea brighter, greyer
// blue - PC clip open sea (median, 10 frames) linear ~0.035 0.09 0.24 vs ours 0.0014 0.011 0.046 (taps 4015 / 4659): the
// reflection needed ~3.8 5.4 9.8 x what x 1 gave. 1 1 1 with the game's cubes (already display range).
float g_itm[3] = {1.0f, 1.0f, 1.0f};
// ... and pulled 27 % toward grey with it (owner, 2026-12-05: the sea's colour "doesnt look natural", brightness fine; our sea
// saturation 0.69 against the PC clip's 0.46 - 0.64 - the same pull as the sky's own, tools/vita_convert.py HDR_SKY_GRADE)
float g_rdesat = 0.0f;
// ... and the whole water colour (deep colour + reflection, before the foam and the sparkle) balanced away from violet
// (owner, 2026-12-06, app 203831: sky right now, the sea "still an unnatural blue"; taps 2051 / 2240 open sea, display
// hue 218 - 227 sat 0.74 - 0.87 vs the PC clip's 203 - 216 / 0.53 - 0.74; in linear, per unit of luminance, ours
// r 0.34 g 0.93 b 3.6 vs the PC's 0.37 1.04 2.5): luminance kept (0.2126 r + 0.7152 g + 0.0722 b of the scale = 1.0)
// (owner, 2026-12-07, app 041727: "too 'fake' looking blue" - taps 3563 / 3579: now hue 194 - 205, sat 0.62 - 0.76 vs the PC's
// 203 - 216 / 0.4 - 0.65: green 1.12 -> 1.05, blue 0.69 -> 0.75, and the water colour 20 % toward its luminance, g_sdesat)
float g_stint[3] = {1.0f, 1.0f, 1.0f};
float g_sdesat = 0.0f;
std::vector<uint8_t> g_foam_pixels, g_cube_pixels;
U g_tex_foam = 0, g_tex_cube = 0;

const U kUnitColour = 12, kUnitDepth = 13, kUnitFog = 14, kUnitNormal = 11, kUnitMap0 = 10, kUnitMap1 = 9, kUnitFlow = 8, kUnitFoam = 15, kUnitCube = 7;
const U kUnitSMap0 = 6, kUnitSMap1 = 5;  // the static-shadow cache's maps (gl_shadows last_static_maps)
const int kUnits = 10;
const U kUnitList[kUnits] = {kUnitColour, kUnitDepth, kUnitFog, kUnitNormal, kUnitMap0, kUnitMap1, kUnitFlow, kUnitFoam, kUnitSMap0, kUnitSMap1};
U g_tex_colour = 0, g_tex_depth = 0, g_fb_colour = 0, g_fb_depth = 0, g_vao = 0, g_prog_copy = 0, g_prog_colour = 0;
I g_w = 0, g_h = 0, g_copy_size = -1, g_copy_depth = -1, g_colour_size = -1, g_colour_src = -1;
bool g_captured = false, g_capture_ok = false;
// begin() -> end()
bool g_active = false;
U g_game_prog = 0;
I g_saved_unit = 0, g_saved_tex[kUnits] = {}, g_saved_cube = 0;
bool g_cube_bound = false;
// HostConfig::ssao_timing: one frame in 600
uint32_t g_frames = 0;
bool g_timed = false;
double g_ms_copy = 0.0, g_ms_water = 0.0;
int g_timed_draws = 0;
std::chrono::steady_clock::time_point g_t0;

struct Prog {
    U id = 0;
    I world[3], vp, flip, cam;  // the game program's
    I n_loc, c_loc;
    I p_world, p_vp, p_flip, p_cam, p_nf, p_size, p_flow, p_fresnel, p_refr, p_nscale, p_spark, p_scol, p_vel, p_base, p_itm, p_light, p_l0, p_l1, p_sh, p_flowinfo;
    I p_glow = -1, p_glowc = -1, p_waves = -1, p_wake = -1, p_wakeon = -1, p_wsun = -1;
    I g_spark = -1, g_scol = -1, g_uv = -1, p_gspark = -1, p_gscol = -1, p_guv = -1, p_gnormal = -1, p_gswell = -1;  // flecks: the game's m_hSparkleParam / m_hSparkleColour, ours
};
std::map<uint64_t, Prog> g_progs;

constexpr U kBlendQ[4] = {0x80C9, 0x80C8, 0x80CB, 0x80CA};  // BLEND_SRC_RGB, BLEND_DST_RGB, BLEND_SRC_ALPHA, BLEND_DST_ALPHA
const char* const kVsCopy =
    "#version 100\n"
    "attribute vec2 a_pos; void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }\n";
const char* const kFsCopy =  // scene depth in three bytes: an RGBA8 texture can be read during the water's own depth test
    "#version 100\n"
    "precision highp float;\n"
    "uniform sampler2D u_depth; uniform vec2 u_size;\n"
    "void main() {\n"
    "  float d = texture2D(u_depth, gl_FragCoord.xy * u_size).x * 255.0;\n"
    "  float a = floor(d); d = (d - a) * 255.0;\n"
    "  float b = floor(d); d = (d - b) * 255.0;\n"
    "  gl_FragColor = vec4(a, b, floor(d), 255.0) / 255.0;\n"
    "}\n";

const char* const kFsColour =  // drawn, not glCopyTexSubImage2D: the scene is BGRA, the copy left an RGBA target black
    "#version 100\n"
    "precision highp float;\n"
    "uniform sampler2D u_src; uniform vec2 u_size;\n"
    "void main() { gl_FragColor = texture2D(u_src, gl_FragCoord.xy * u_size); }\n";

const char* const kVs =
    "struct _mat3x4 { highp vec4 col[3]; };\n"
    "attribute highp vec4 a_position; attribute highp vec4 a_normal; attribute highp vec4 a_texcoord0;\n"
    "uniform lowp vec4 dmr_BufferFlip; uniform _mat3x4 gWorld; uniform highp mat4 gViewProjection;\n"
    "uniform highp vec4 gCameraPositionTime; uniform highp vec3 u_nscale;\n"
    "uniform highp mat4 u_l0; uniform highp mat4 u_l1; varying highp vec3 v_c0; varying highp vec3 v_c1;\n"
    "uniform highp vec4 u_uvs; uniform highp vec4 u_uvsp; uniform highp vec3 u_fitu; uniform highp vec3 u_fitv;\n"
    "varying highp vec4 v_uvn;\n"
    "#ifdef FLECKS\n"  // the game's ripple UVs: its m_vUVScaleVelocity scale and scroll
    "uniform highp vec4 u_guv; varying highp vec2 v_guv;\n"
    "#endif\n"
    "varying highp vec3 v_l0; varying highp vec3 v_l1;\n"
    "varying highp vec4 v_uv; varying highp vec3 v_t; varying highp vec3 v_n; varying highp vec3 v_view; varying highp float v_w;\n"
    "varying highp vec2 v_wxz;\n"  // world x, z (the swells)
    "void main() {\n"
    "  highp vec4 p = vec4(a_position.xyz, 1.0);\n"
    "  highp vec4 w = vec4(dot(gWorld.col[0], p), dot(gWorld.col[1], p), dot(gWorld.col[2], p), 1.0);\n"
    "  highp mat3 m = mat3(gWorld.col[0].xyz, gWorld.col[1].xyz, gWorld.col[2].xyz);\n"
    "  v_n = normalize(a_normal.xyz * m);\n"
    "  v_t = normalize(a_texcoord0.xyz * m);\n"
    "  v_view = w.xyz - gCameraPositionTime.xyz;\n"
    "  v_wxz = w.xz;\n"
    "#if KIND == 3\n"
    "  highp vec2 raw = vec2(dot(u_fitu, vec3(w.x, w.z, 1.0)), dot(u_fitv, vec3(w.x, w.z, 1.0)));\n"  // Afterburner: linear in world x, z
    "#else\n"
    "  highp vec2 raw = vec2(a_normal.w, a_texcoord0.w);\n"  // the surface's own UVs (tools/vita_convert.py WATER13_PC_UVS)
    "#endif\n"
    "#if KIND == 3\n"
    "  v_uvn = vec4(w.xz * u_uvs.xy + u_uvs.zw, 0.0, 0.0);\n"  // the foam map's world placement
    "#else\n"
    "  v_uvn = raw.xyxy * u_uvs + u_uvsp * gCameraPositionTime.w;\n"
    "#endif\n"
    "  v_uv = vec4(raw, raw * u_nscale.xy);\n"
    "#ifdef FLECKS\n"
    "  v_guv = raw * u_guv.xy + fract(u_guv.zw * gCameraPositionTime.w);\n"
    "#endif\n"
    "  v_l0 = (w * u_l0).xyz * 0.5 + 0.5;\n"
    "  v_l1 = (w * u_l1).xyz * 0.5 + 0.5;\n"
    "  v_c0 = (vec4(gCameraPositionTime.xyz, 1.0) * u_l0).xyz * 0.5 + 0.5;\n"  // the camera in the cascades (bed_lit)
    "  v_c1 = (vec4(gCameraPositionTime.xyz, 1.0) * u_l1).xyz * 0.5 + 0.5;\n"
    "  highp vec4 c = w * gViewProjection;\n"
    "  v_w = c.w;\n"
    "  gl_Position = c * dmr_BufferFlip;\n"
    "}\n";

const char* const kFs =
    "precision highp float;\n"
    "uniform sampler2D u_colour; uniform sampler2D u_depth; uniform sampler2D u_fog;\n"
    "uniform mediump sampler2D sNormalTexture; uniform mediump samplerCube sCubeEnv;\n"
    "uniform float u_dbg; uniform vec2 u_nf; uniform vec2 u_size; uniform vec3 u_flow; uniform vec3 u_fresnel; uniform vec4 u_refr;\n"
    "uniform highp vec3 u_bcam; uniform highp vec3 u_bmin[2]; uniform highp vec3 u_bmax[2];\n"  // (the shade boxes, per pixel: the water inside one unshadowed)
    "uniform vec3 u_nscale; uniform vec4 u_spark; uniform vec3 u_scol; uniform vec3 u_vel; uniform vec3 u_base; uniform float u_lin; uniform vec3 u_itm; uniform float u_rdesat; uniform vec3 u_stint; uniform float u_sdesat;\n"
    "uniform float u_glow; uniform vec3 u_glowc;\n"
    "uniform highp vec4 u_pfog; uniform highp vec4 u_pfr;\n"  // (set_linear: fog colour x exposure, density | start, 1 / range, exposure)
    "uniform vec4 u_gspark; uniform vec4 u_gscol; uniform float u_gswell;\n"
    "#ifdef FLECKS\n"
    "uniform mediump sampler2D u_gnormal; varying highp vec2 v_guv;\n"  // the game's ripple map, on its own unit
    "#endif\n"  // FLECKS: the game water's m_hSparkleParam / m_hSparkleColour
    "uniform vec4 u_haze; uniform vec4 u_haze2;\n"  // the distance haze as gl_ssao.cpp draws it on the opaque scene (cap 0: none)
    "uniform vec3 u_shallow; uniform vec3 u_deep; uniform vec2 u_weights; uniform vec4 u_foam;\n"
    "uniform sampler2D u_foamtex; uniform float u_foamt;\n"
    "varying vec4 v_uv; varying vec3 v_t; varying vec3 v_n; varying vec3 v_view; varying float v_w; varying vec4 v_uvn;\n"
    "uniform sampler2D u_map0; uniform sampler2D u_map1; uniform vec3 u_light; uniform vec2 u_sh; uniform float u_mt;\n"
    "uniform sampler2D u_smap0; uniform sampler2D u_smap1;\n"  // static-shadow cache: the nearer of each pair
    "uniform sampler2D u_flowmap; uniform vec4 u_flowinfo;\n"
    "varying vec3 v_l0; varying vec3 v_l1; varying highp vec3 v_c0; varying highp vec3 v_c1;\n"
    // Swells (owner, 2026-11-17: the water "mostly flat on every track", glints "speckles across it instead of looking
    // natural"; the game's water simulation moves the surface only where something disturbs it): four long wave trains in
    // world space - direction, wavelength (units), slope amplitude - moving at the deep-water speed sqrt(g k), each faded
    // out with distance before it gets too fine for the pixels. The surface normal is tilted by their summed slope (x
    // u_waves, the WAVE SWELLS setting), so reflection, glints and flecks follow long crests.
    "uniform highp vec4 gCameraPositionTime; uniform float u_waves; varying highp vec2 v_wxz;\n"
    "vec2 swell1(vec2 p, float t, float dist, vec2 dir, float L, float a) {\n"
    "  float k = 6.2831853 / L;\n"
    "  float ph = k * dot(dir, p) - sqrt(9.8 * k) * t;\n"
    "  return dir * (a * cos(ph) * clamp(1.5 - dist / (L * 15.0), 0.0, 1.0));\n"
    "}\n"
    "vec2 swell(vec2 p, float t, float dist) {\n"
    "  return swell1(p, t, dist, vec2(0.83, 0.56), 47.0, 0.10) + swell1(p, t, dist, vec2(0.97, 0.24), 29.0, 0.08) +\n"
    "         swell1(p, t, dist, vec2(0.55, 0.83), 17.0, 0.06) + swell1(p, t, dist, vec2(0.99, -0.12), 11.0, 0.045);\n"
    "}\n"
    "uniform mediump sampler2D u_wake; uniform float u_wakeon; uniform vec3 u_wsun;\n"  // the boats' wakes (draw_wakes): world slope x, z; foam
    "bool in_map(vec3 l) { return l.z < 1.0 && min(min(l.x, l.y), min(1.0 - l.x, 1.0 - l.y)) > 0.0; }\n"
    // the sun at the water's own point, 1 lit, 0 shadowed: 3 x 3 compares a texel apart, averaged (owner, 2026-11-21: "shadow under
    // me in water is a rectangle now" - one compare per pixel drew the map's texels as hard squares, shown since the composite
    // no longer shades the water; the far cascade's texels are larger, the same offsets soften them less)
    "float taps(sampler2D a, sampler2D b, vec3 l) {\n"
    "  float lit = 0.0;\n"
    "  for (int i = -1; i <= 1; ++i)\n"
    "    for (int j = -1; j <= 1; ++j) {\n"
    "      vec2 q = l.xy + vec2(float(i), float(j)) * u_mt;\n"
    "      lit += min(texture2D(a, q).r, texture2D(b, q).r) < l.z - u_sh.y ? 0.0 : 1.0;\n"
    "    }\n"
    "  return lit / 9.0;\n"
    "}\n"
    // the sun on the bed seen through the water (owner, 2026-11-21: "my vehicle shadow no longer casts underwater" - the water
    // now draws before the effects, so the bed it copies is not shaded yet; before, the effects ran at the water and the
    // bed carried the shadow): the bed's point is k = (its view depth / the surface's) along the camera's ray, and the
    // cascades' coordinates are linear along it
    "float bed_lit(float k) {\n"
    "  if (u_sh.x < 0.5 || k <= 1.0 || k > 50.0) return 1.0;\n"
    "  vec3 b0 = v_c0 + (v_l0 - v_c0) * k, b1 = v_c1 + (v_l1 - v_c1) * k;\n"
    "  if (in_map(b0)) return taps(u_map0, u_smap0, b0 - vec3(0.0, 0.0, u_sh.y));\n"
    "  if (in_map(b1)) return taps(u_map1, u_smap1, b1 - vec3(0.0, 0.0, u_sh.y));\n"
    "  return 1.0;\n"
    "}\n"
    "float sun_lit() {\n"
    "  if (u_sh.x < 0.5) return 1.0;\n"
    "  if (in_map(v_l0)) return taps(u_map0, u_smap0, v_l0);\n"
    "  if (in_map(v_l1)) return taps(u_map1, u_smap1, v_l1);\n"
    "  return 1.0;\n"
    "}\n"
    "float scene_d(vec2 uv) { return dot(texture2D(u_depth, uv).xyz, vec3(1.0, 1.0 / 255.0, 1.0 / 65025.0)); }\n"
    "void main() {\n"
    "  vec3 t = normalize(v_t), up = normalize(v_n), b = normalize(cross(t, up));\n"
    "#if KIND == 2\n"  // WaterShader2: two ripple reads (alpha, green), the z rebuilt, no flow
    "  vec4 r0 = texture2D(sNormalTexture, v_uvn.zw), r1 = texture2D(sNormalTexture, v_uvn.xy);\n"
    "  vec2 rip = u_weights.x * (vec2(r1.w, r1.y) * 2.0 - 1.0) + u_weights.y * (vec2(r0.w, r0.y) * 2.0 - 1.0);\n"
    "  vec3 n = normalize(rip.x * t + rip.y * b + sqrt(abs(1.0 - rip.x * rip.x + rip.y * rip.y)) * up);\n"
    "#else\n"
    "#if KIND == 1\n"  // the flow map by hand (four nearest reads): direction, and strength in blue
    "  vec2 fuv = v_uv.xy, ff = fract(u_flowinfo.zw * fuv);\n"
    "  vec3 s00 = texture2D(u_flowmap, fuv).xyz, s10 = texture2D(u_flowmap, fuv + vec2(u_flowinfo.x, 0.0)).xyz;\n"
    "  vec3 s01 = texture2D(u_flowmap, fuv + vec2(0.0, u_flowinfo.y)).xyz, s11 = texture2D(u_flowmap, fuv + u_flowinfo.xy).xyz;\n"
    "  vec3 fl = mix(mix(s00, s01, ff.y), mix(s10, s11, ff.y), ff.x);\n"
    "  vec2 dir = fl.xy * 2.0 - 1.0;\n"
    "  dir *= fl.z * u_vel.x / max(length(dir), 0.0001);\n"
    "  vec4 ph = vec4(texture2D(sNormalTexture, fuv * 8.0).w * 0.5) + u_flow.xxyy;\n"
    "  vec4 uv2 = dir.xyxy * ph + v_uv.zwzw;\n"
    "  float strength = fl.z;\n"
    "#elif KIND == 3\n"  // Afterburner: noise phase as the flow map's, a fixed speed
    "  vec4 ph = vec4(texture2D(sNormalTexture, v_uv.xy * 8.0).w * 0.5) + u_flow.xxyy;\n"
    "  vec4 uv2 = u_vel.xyxy * ph + v_uv.zwzw;\n"
    "  float strength = 1.0;\n"
    "#else\n"
    "  vec4 ph = vec4(dot(v_uv.xy, v_uv.xy) * 4.0) + u_flow.xxyy;\n"
    "  vec4 uv2 = u_vel.xyxy * ph + v_uv.zwzw;\n"
    "  float strength = u_vel.z;\n"
    "#endif\n"
    "  vec2 n0 = texture2D(sNormalTexture, uv2.xy).xy * 2.0 - 1.0;\n"
    "  vec2 n1 = texture2D(sNormalTexture, uv2.zw).xy * 2.0 - 1.0;\n"
    "  vec2 rip = mix(n0, n1, u_flow.z) * strength;\n"
    "  vec3 r = rip.x * t + rip.y * b;\n"
    "  vec3 n = normalize(r + u_nscale.z * up);\n"
    "#if KIND == 3\n"
    "  vec3 ns = normalize(r + u_spark.xyz * up);\n"
    "#else\n"
    "  vec3 ns = normalize(r + u_spark.w * up);\n"
    "#endif\n"
    "#endif\n"
    "  vec3 swv = vec3(0.0);\n"
    "  if (u_waves > 0.0) { vec2 sw = swell(v_wxz, gCameraPositionTime.w, v_w) * u_waves; swv = vec3(sw.x, 0.0, sw.y); }\n"
    "  vec3 nr = n;\n"  // the refraction keeps the fine ripple only: the swells bending what is seen through read as jelly (owner, 2026-11-17)
    // (the wakes bend everything the surface does: reflection, glints, flecks and what is seen through it)
    "  vec3 wk = vec3(0.0), wsl = vec3(0.0);\n"
    "  if (u_wakeon > 0.5) { wk = texture2D(u_wake, gl_FragCoord.xy * u_size).xyz; vec3 ws = vec3(wk.x, 0.0, wk.y); wsl = ws; swv += ws; }\n"
    "  n = normalize(n - swv);\n"
    "#if KIND != 2\n"
    "  ns = normalize(ns - swv);\n"
    "#endif\n"
    "  vec2 uv = gl_FragCoord.xy * u_size;\n"
    "  float wd = u_nf.y / (scene_d(uv) - u_nf.x) - v_w;\n"
    "  vec2 uvr = uv + (nr.xz * u_refr.y - wsl.xz * u_wsun.z) * clamp(wd * u_refr.x, 0.0, 1.0);\n"
    "  float wdr = u_nf.y / (scene_d(uvr) - u_nf.x) - v_w;\n"
    "  vec4 refr4;\n"
    "  if (wdr >= 0.0) { wd = wdr; refr4 = texture2D(u_colour, uvr); } else { refr4 = texture2D(u_colour, uv); }\n"
    "  vec3 refr = refr4.rgb * 2.0;\n"  // the scene holds colour x 0.5 (dmr_LDRScale)
    "  highp vec3 wp_ = u_bcam + v_view;\n"
    "  bool inb_ = (all(greaterThanEqual(wp_, u_bmin[0])) && all(lessThanEqual(wp_, u_bmax[0]))) || (all(greaterThanEqual(wp_, u_bmin[1])) && all(lessThanEqual(wp_, u_bmax[1])));\n"
    // (split 2026-12-19 - owner, Temple Trouble's whirlpool: with the box unshadowed "the ramp lamp seems okay" but the water "the ugly
    // brightened color"; without it the water right, the ramp's glow gone. In the box only the floor seen through keeps its own lighting
    // (the refracted scene already holds its lamps and shade); the surface's sun light stays shadowed)
    "  float shw = inb_ ? 0.0 : u_refr.w;\n"
    // (Chilly Castle, 2026-12-23, u_pfr.z > 0: the bed's shadow takes the sun's share only - the share the bed's own draw left in the scene's alpha,
    // as the shadow composite reads it (gl_ssao, u_sunlit); glow, lamps and ambient stay, as in the PC's deferred scene. The halving below, on
    // display values, left the always shadowed cave bed 22 % of its light: [waterparts] floor 0.004 0.020 0.080, the PC's ~0.08 0.17 0.34)
    "  if (u_pfr.z > 0.0) refr *= mix(refr4.a < 0.016 ? 1.0 : 1.0 - clamp((refr4.a - 0.02) / 0.98, 0.0, 1.0), 1.0, bed_lit((wd + v_w) / v_w));\n"
    "  else refr *= mix(1.0, bed_lit((wd + v_w) / v_w), shw);\n"
    "  float lit = mix(1.0, sun_lit(), u_refr.w);\n"
    "#if KIND >= 2\n"  // shallow tints what is seen through, deep takes over with the depth
    "  vec3 col = mix(u_shallow * refr * lit, u_deep * lit, clamp(wd * u_refr.z, 0.0, 1.0));\n"
    "#else\n"
    "  vec4 fog = texture2D(u_fog, vec2(clamp(wd * u_refr.z, 0.0, 1.0), 0.5));\n"
    // a glowing pool (u_glow 1: Samba Studios' space-set sauce, lit from under the surface on PC - the indoor zone's dark
    // floor showed through its see-through shallows; owner, 2026-11-13: "still too dark"): the floor at least u_base
    "  vec3 col = fog.rgb * mix(max(refr, u_base * u_glow), u_base + lit * u_light, fog.a);\n"
    // (u_lin: the PC's WS4 sum in linear light - owner, 2026-12-18, Samba Studios' moon sauce: ours deep orange 85 27 8 (G/R 0.32, the ramp's
    // own 255 90 0), the PC's gold 200 125 14 (G/R 0.6); the PC adds and tints in linear, this shader in our display values, which the final
    // pass takes to linear again: redder and darker. Ramp as the PC samples it (linear), the seen-through scene and the light to linear,
    // the result back - as the PC-material emissive constants on Dragon Canyon)
    "  if (u_lin > 0.5) col = pow(max(fog.rgb * mix(pow(max(refr, u_base * u_glow), vec3(2.2)), pow(u_base + lit * u_light, vec3(2.2)), fog.a), vec3(0.0)), vec3(1.0 / 2.2));\n"
    // (Chilly Castle, 2026-12-23: the cave water near black. The PC's base 0.2 and light are linear, at the track's exposure; read as display values
    // 0.2 was 0.026)
    "  if (u_pfr.z > 0.0) col = pow(max(fog.rgb * mix(pow(max(refr, vec3(0.0)), vec3(2.2)), (u_base + lit * u_light) * u_pfr.z, fog.a), vec3(0.0)), vec3(1.0 / 2.2));\n"
    "#endif\n"
    "  vec3 d = normalize(v_view);\n"
    "  float f = pow(max(1.0 - clamp(dot(-d, n), 0.0, 1.0), 0.00001), u_fresnel.x) * u_fresnel.y + u_fresnel.z;\n"
    // (u_rdesat: the reflected sky pulled toward its luminance, brightness kept - Afterburner, as its sky texture, HDR_SKY_GRADE)
    "  vec3 rfl = textureCube(sCubeEnv, reflect(d, n)).rgb * u_itm;\n"
    "  rfl = mix(rfl, vec3(dot(rfl, vec3(0.2126, 0.7152, 0.0722))), u_rdesat);\n"
    // (u_lin: the reflection added in linear light too, as the PC - owner, 2026-12-18, Samba's canal, PC frame 68329: the far water, mostly
    // reflected sky, "needs a push towards a lighter blue")
    "  if (u_lin > 0.5) col = pow(max(pow(max(col, vec3(0.0)), vec3(2.2)) + pow(max(rfl, vec3(0.0)), vec3(2.2)) * f * lit, vec3(0.0)), vec3(1.0 / 2.2)); else\n"  // (clamped: the PC Fresnel bias is -0.01 - a negative sum made NaN, black blotches on the moon sauce, 2026-12-18)
    "  col += rfl * f * lit;\n"
    "  col *= u_stint;\n"
    "  col = mix(col, vec3(dot(col, vec3(0.2126, 0.7152, 0.0722))), u_sdesat);\n"
    // a glowing pool's own light (owner, 2026-11-13, PC clip 1:02-1:15: Samba Studios' space-set sauce glows bright
    // yellow-orange like lava, brightest near the camera): u_glowc (the node's shallow colour, kind | 0x200), full up to ~20
    // units, easing to a third far off
    // (owner, 2026-11-13, next build: "a little too bright ... too uniform now and lost its 'ominous' light underwater
    // look": the glow now follows what is lit under the surface - the refracted scene's brightness, the lamps in the
    // pit - from a fifth where it is dark up to full over a lit spot, and stirred by the ripple)
    "  float glw = clamp(dot(refr, vec3(0.3, 0.59, 0.11)) * 2.5, 0.0, 1.0) * (0.85 + 0.3 * rip.x);\n"
    "  col += u_glowc * mix(0.2, 1.0, glw) * mix(0.35, 1.0, exp(-max(v_w - 20.0, 0.0) / 60.0));\n"
    "#if KIND != 2\n"
    "  vec3 rs = reflect(d, ns);\n"
    "#if KIND == 3\n"
    "  vec4 fm = texture2D(u_flowmap, v_uvn.xy);\n"
    "  float s = pow(max(clamp(rs.y / length(rs), 0.0, 1.0), 0.00001), u_spark.w) * (1.0 - clamp(fm.z, 0.0, 1.0));\n"
    "  col += u_scol * s;\n"
    "  vec3 ft = texture2D(u_foamtex, vec2(fm.x, fm.y + u_foamt) * u_foam.xy).xyz;\n"
    "  col = mix(col, ft * u_foam.z, fm.z * ft.z);\n"
    "#else\n"
    "  float s = pow(max(clamp(rs.y / length(rs), 0.0, 1.0), 0.00001), u_spark.x);\n"
    "  col += u_scol * s;\n"
    "#endif\n"
    // the game water shader's flecks (owner, 2026-11-11: Samba Studios' canal lost them with the PC water): its sparkle
    // normal (the game's own ripple read - its map, UVs, scroll and our swells read, gles_host patch_water13_swells - x
    // m_hSparkleColour.w + the surface's up), the eye reflected about it, and only where that points up past the
    // threshold: colour x max(r.y x param.x - param.y, 0) - small hard glints. (First try used the PC ripple: finer and
    // slower, a dense still pattern around the kart, owner 2026-11-11.)
    "#ifdef FLECKS\n"
    "  vec2 gr = texture2D(u_gnormal, v_guv).xy + (texture2D(u_gnormal, v_guv * 0.23 + vec2(0.37, 0.61)).xy - 0.5) * u_gswell;\n"
    "  gr = gr * 2.0 - 1.0;\n"
    "  vec3 nsp = normalize(normalize((gr.x * t + gr.y * b) * u_gscol.w + up) - swv);\n"
    "  float rw = 2.0 * dot(-d, nsp) * nsp.y + d.y;\n"
    "  col += u_gscol.rgb * max(rw * u_gspark.x - u_gspark.y, 0.0) * lit;\n"
    "#endif\n"
    "#endif\n"
    // the wake's churned water, as the PC's TrailColour (00755800): (the water's own colour + sun) x a pale blue-white, by the strip's opacity
    "  if (wk.z > 0.0) {\n"
    // (its colour near white by the light's brightness only - owner, 2026-12-26: "almost not foam"; the PC's own product came out as dull brown stripes here)
    "    vec3 wl = (u_base + lit * u_light) * 2.0;\n"
    "    if (u_pfr.z > 0.0) wl = pow(wl * u_pfr.z, vec3(1.0 / 2.2));\n"
    "    vec3 wc = clamp(dot(wl, vec3(0.3, 0.59, 0.11)), 0.0, 0.85) * vec3(0.94, 1.0, 1.02);\n"
    "    col = mix(col, wc, min(wk.z, 1.0));\n"
    "  }\n"
    // the crests' sides toward the sun lighter, away from it darker (N.L of the bent surface over the flat one; half as much in shade)
    "  if (u_wakeon > 0.5) col *= clamp(1.0 - dot(wsl.xz, u_wsun.xy) * (0.5 + 0.5 * lit), 0.45, 1.8);\n"
    // (whitecaps on the swell crests, 2026-11-17: six passes, carved from the ripple map - hard edges, unnatural; dropped at
    // the owner's call. A real foam texture - genericfx watertrail_a / _b, the wakes' - would be the way back)
    "  float hr = length(v_view);\n"
    // (the PC's WaterShader4 ends with the scene's distance fog - 00753190_ps, gFogParams / gFogColour - in linear light)
    "  if (u_pfr.z > 0.0) col = pow(max(mix(pow(max(col, vec3(0.0)), vec3(2.2)), u_pfog.rgb, clamp((hr - u_pfr.x) * u_pfr.y, 0.0, 1.0) * u_pfog.w), vec3(0.0)), vec3(1.0 / 2.2));\n"
    "  float ha = u_haze.w * (1.0 - exp(-max(hr - u_haze2.x, 0.0) * u_haze2.y)) * clamp(1.0 - (hr - u_haze2.z) * u_haze2.w, 0.0, 1.0);\n"
    // (alpha 5/255 = sun share 0 for the composite (>= 0.016: a surface, no light taken by its shadow; 3/255 would also mean
    // 'emissive' to the bloom): the 'already shaded' tag of the scene - owner, 2026-11-20, "the entire shadow on the water was black": this
    // shader applies the cast shadows itself (u_smap*), and alpha 1 read as full sun share made the composite take all the
    // light from shaded water a second time; written as is, the colour unblended: begin() sets ONE / ZERO)
    "  gl_FragData[0] = vec4(mix(col * 0.5, u_haze.rgb, ha), 5.0 / 255.0);\n"
    // LIGHT DEBUG 20 WATER DEPTH (checker, owner 2026-11-27: NiGHTS' water near black, PC translucent green): the depth
    // fog's coordinate as measured here, wd x refraction.z - green 0 (shallow end), yellow 0.5, red 1 (the dark end)
    "  if (u_dbg > 0.5) { float q = clamp(wd * u_refr.z, 0.0, 1.0); gl_FragData[0] = vec4(0.5 * min(2.0 * q, 1.0), 0.5 * min(2.0 - 2.0 * q, 1.0), 0.0, 5.0 / 255.0); }\n"
    "}\n";

U compile(U type, const char* src) {
    U s = gl.glCreateShader(type);
    gl.glShaderSource(s, 1, &src, nullptr);
    gl.glCompileShader(s);
    I ok = 0;
    gl.glGetShaderiv(s, 0x8B81, &ok);
    if (!ok) {
        char log[1024] = {};
        gl.glGetShaderInfoLog(s, sizeof log, nullptr, log);
        host_log((std::string("[pcwater] shader compile failed: ") + log + "\n").c_str());
        return 0;
    }
    return s;
}

bool link_done(U p) {
    gl.glLinkProgram(p);
    I ok = 0;
    gl.glGetProgramiv(p, 0x8B82, &ok);
    if (!ok) {
        char log[1024] = {};
        gl.glGetProgramInfoLog(p, sizeof log, nullptr, log);
        host_log((std::string("[pcwater] link failed: ") + log + "\n").c_str());
    }
    return ok != 0;
}

void size_tex(U unit, U t, I w, I h, I filter) {
    gl.glActiveTexture(0x84C0 + unit);
    gl.glBindTexture(0x0DE1, t);
    gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, 0x1401, nullptr);
    gl.glTexParameteri(0x0DE1, 0x2801, filter);
    gl.glTexParameteri(0x0DE1, 0x2800, filter);
    gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
    gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
}

Prog* prog_for(U game, uint32_t kind, bool flecks) {
    const uint64_t key = ((uint64_t)game << 4) | (flecks ? 8u : 0u) | kind;
    auto it = g_progs.find(key);
    if (it != g_progs.end()) return it->second.id ? &it->second : nullptr;
    Prog& p = g_progs[key];
    const std::string head = "#version 100\n#define KIND " + std::to_string(kind) + "\n" + (flecks ? "#define FLECKS 1\n" : "");
    const std::string vs = head + kVs, fs = head + kFs;
    U v = compile(0x8B31, vs.c_str()), f = compile(0x8B30, fs.c_str());
    if (!v || !f) return nullptr;
    U id = gl.glCreateProgram();
    gl.glAttachShader(id, v);
    gl.glAttachShader(id, f);
    for (const char* a : {"a_position", "a_normal", "a_texcoord0"}) {  // same slots as the game's program: its vertex setup stays
        I loc = gl.glGetAttribLocation(game, a);
        if (loc >= 0) gl.glBindAttribLocation(id, (U)loc, a);
    }
    if (!link_done(id)) return nullptr;
    p.world[0] = gl.glGetUniformLocation(game, "gWorld.col[0]");
    p.world[1] = gl.glGetUniformLocation(game, "gWorld.col[1]");
    p.world[2] = gl.glGetUniformLocation(game, "gWorld.col[2]");
    p.vp = gl.glGetUniformLocation(game, "gViewProjection");
    p.flip = gl.glGetUniformLocation(game, "dmr_BufferFlip");
    p.cam = gl.glGetUniformLocation(game, "gCameraPositionTime");
    p.n_loc = gl.glGetUniformLocation(game, "sNormalTexture");
    p.c_loc = gl.glGetUniformLocation(game, "sCubeEnv");
    if (p.world[0] < 0 || p.vp < 0 || p.cam < 0 || p.n_loc < 0 || (kind != 3 && p.c_loc < 0)) {
        host_log("[pcwater] water13 program without the expected uniforms\n");
        return nullptr;
    }
    p.p_world = gl.glGetUniformLocation(id, "gWorld.col[0]");
    p.p_vp = gl.glGetUniformLocation(id, "gViewProjection");
    p.p_flip = gl.glGetUniformLocation(id, "dmr_BufferFlip");
    p.p_cam = gl.glGetUniformLocation(id, "gCameraPositionTime");
    p.p_nf = gl.glGetUniformLocation(id, "u_nf");
    p.p_size = gl.glGetUniformLocation(id, "u_size");
    p.p_flow = gl.glGetUniformLocation(id, "u_flow");
    p.p_fresnel = gl.glGetUniformLocation(id, "u_fresnel");
    p.p_refr = gl.glGetUniformLocation(id, "u_refr");
    p.p_nscale = gl.glGetUniformLocation(id, "u_nscale");
    p.p_spark = gl.glGetUniformLocation(id, "u_spark");
    p.p_scol = gl.glGetUniformLocation(id, "u_scol");
    p.p_vel = gl.glGetUniformLocation(id, "u_vel");
    p.p_flowinfo = gl.glGetUniformLocation(id, "u_flowinfo");
    p.p_base = gl.glGetUniformLocation(id, "u_base");
    p.p_glow = gl.glGetUniformLocation(id, "u_glow");
    p.p_waves = gl.glGetUniformLocation(id, "u_waves");
    p.p_glowc = gl.glGetUniformLocation(id, "u_glowc");
    p.p_wake = gl.glGetUniformLocation(id, "u_wake");
    p.p_wakeon = gl.glGetUniformLocation(id, "u_wakeon");
    p.p_wsun = gl.glGetUniformLocation(id, "u_wsun");
    p.p_itm = gl.glGetUniformLocation(id, "u_itm");
    p.p_light = gl.glGetUniformLocation(id, "u_light");
    p.p_l0 = gl.glGetUniformLocation(id, "u_l0");
    p.p_l1 = gl.glGetUniformLocation(id, "u_l1");
    p.p_sh = gl.glGetUniformLocation(id, "u_sh");
    if (flecks) {
        p.g_spark = gl.glGetUniformLocation(game, "m_hSparkleParam");
        p.g_scol = gl.glGetUniformLocation(game, "m_hSparkleColour");
        p.p_gspark = gl.glGetUniformLocation(id, "u_gspark");
        p.p_gscol = gl.glGetUniformLocation(id, "u_gscol");
        p.g_uv = gl.glGetUniformLocation(game, "m_vUVScaleVelocity");
        p.p_guv = gl.glGetUniformLocation(id, "u_guv");
        p.p_gnormal = gl.glGetUniformLocation(id, "u_gnormal");
        p.p_gswell = gl.glGetUniformLocation(id, "u_gswell");
    }
    p.id = id;
    host_log("[pcwater] shader linked\n");
    return &p;
}

U link_copy(const char* fs) {
    U v = compile(0x8B31, kVsCopy), f = compile(0x8B30, fs);
    if (!v || !f) return 0;
    U id = gl.glCreateProgram();
    gl.glAttachShader(id, v);
    gl.glAttachShader(id, f);
    gl.glBindAttribLocation(id, 0, "a_pos");
    return link_done(id) ? id : 0;
}

bool attach_target(U& fb, U tex, U scene_fb) {
    if (!fb) gl.glGenFramebuffers(1, &fb);
    gl.glBindFramebuffer(0x8D40, fb);
    gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, tex, 0);
    const bool complete = gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5;
    gl.glBindFramebuffer(0x8D40, scene_fb);
    if (!complete) host_log("[pcwater] copy target incomplete\n");
    return complete;
}

// Colour and depth (into bytes) by full-screen passes. The scene framebuffer is bound on entry and on exit.
bool capture(U scene_fb) {
    I w = 0, h = 0;
    ssao::scene_size(w, h);
    const U depth = ssao::scene_depth_texture();
    if (w <= 0 || h <= 0 || !depth) return false;
    if (!g_prog_copy) {
        U id = link_copy(kFsCopy);
        g_prog_colour = link_copy(kFsColour);
        if (!id || !g_prog_colour) return false;
        g_prog_copy = id;
        g_copy_size = gl.glGetUniformLocation(id, "u_size");
        g_copy_depth = gl.glGetUniformLocation(id, "u_depth");
        g_colour_size = gl.glGetUniformLocation(g_prog_colour, "u_size");
        g_colour_src = gl.glGetUniformLocation(g_prog_colour, "u_src");
        I vao = 0, vbo = 0;
        gl.glGetIntegerv(0x85B5, &vao);
        gl.glGetIntegerv(0x8894, &vbo);
        U b = 0;
        gl.glGenBuffers(1, &b);
        gl.glGenVertexArraysOES(1, &g_vao);
        gl.glBindVertexArrayOES(g_vao);
        gl.glBindBuffer(0x8892, b);
        static const float tri[6] = {-1, -1, 3, -1, -1, 3};
        gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
        gl.glEnableVertexAttribArray(0);
        gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
        gl.glBindVertexArrayOES((U)vao);
        gl.glBindBuffer(0x8892, (U)vbo);
    }
    {   // [pcwater] targets checker + guard (owner, 2026-12-12, Dragon Canyon "black looking areas": [darkchk] - the road turned near black
        // inside the water's draw with its depth unchanged, so by a pass without depth; '[pcwater] GL error 1282 in the scene copy'): the
        // copy targets must be ours, never the scene's framebuffer or its textures (GL reuses deleted names) - else rebuilt
        I sc = 0, sn = 0;
        gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &sn);
        sc = (I)scene_fb;
        const bool clash = (g_fb_colour && (g_fb_colour == (U)sc)) || (g_fb_depth && (g_fb_depth == (U)sc)) ||
                           (g_tex_colour && (g_tex_colour == (U)sn || g_tex_colour == depth)) || (g_tex_depth && (g_tex_depth == (U)sn || g_tex_depth == depth));
        static uint64_t next_log = 0;
        if (clash || g_frames >= next_log) {
            next_log = g_frames + 600;
            char b[260];
            std::snprintf(b, sizeof b, "[pcwater] targets: scene fb %d colour tex %d depth tex %u | copy fbs %u %u, copy texs %u %u%s\n", sc, sn, depth,
                          g_fb_colour, g_fb_depth, g_tex_colour, g_tex_depth, clash ? " - CLASH with the scene's: rebuilt" : "");
            host_log(b);
        }
        if (clash) g_fb_colour = g_fb_depth = g_tex_colour = g_tex_depth = 0, g_w = g_h = 0;  // (new names; the old ones are the scene's now)
    }
    if (w != g_w || h != g_h) {
        if (!g_tex_colour) gl.glGenTextures(1, &g_tex_colour);
        if (!g_tex_depth) gl.glGenTextures(1, &g_tex_depth);
        size_tex(kUnitColour, g_tex_colour, w, h, 0x2601);
        size_tex(kUnitDepth, g_tex_depth, w, h, 0x2600);
        if (!attach_target(g_fb_colour, g_tex_colour, scene_fb) || !attach_target(g_fb_depth, g_tex_depth, scene_fb)) return false;
        g_w = w, g_h = h;
    }
    I att_type = 0, att_name = 0;
    // (MSAA - owner, 2026-12-19: "water still reverts"; log: "the scene's colour is not a texture" - the bound framebuffer is the
    // multisampled stand-in, its colour a renderbuffer. The scene's own framebuffer holds the copy ssao::ms_resolve_now just made:
    // its colour texture is read; the water still draws into the bound one)
    const U src_fb = ssao::scene_framebuffer();
    if (src_fb && src_fb != scene_fb) gl.glBindFramebuffer(0x8D40, src_fb);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD0, &att_type);
    gl.glGetFramebufferAttachmentParameteriv(0x8D40, 0x8CE0, 0x8CD1, &att_name);
    if (src_fb && src_fb != scene_fb) gl.glBindFramebuffer(0x8D40, scene_fb);
    static bool logged = false;
    if (!logged) {
        logged = true;
        host_log("[pcwater] scene " + std::to_string(w) + "x" + std::to_string(h) + ", colour attachment type " + std::to_string(att_type) + " name " +
                 std::to_string(att_name) + "\n");
    }
    if (att_type != 0x1702) {  // a texture: nothing else can be sampled
        host_log("[pcwater] the scene's colour is not a texture\n");
        return false;
    }

    I vp[4], vao = 0;
    uint8_t cmask[4], dmask = 0;
    gl.glGetIntegerv(0x0BA2, vp);
    gl.glGetIntegerv(0x85B5, &vao);
    gl.glGetBooleanv(0x0C23, cmask);
    gl.glGetBooleanv(0x0B72, &dmask);
    const U caps[5] = {0x0BE2, 0x0B71, 0x0B90, 0x0B44, 0x0C11};  // blend, depth test, stencil test, cull, scissor
    bool was[5];
    for (int i = 0; i < 5; ++i) {
        was[i] = gl.glIsEnabled(caps[i]) != 0;
        gl.glDisable(caps[i]);
    }
    gl.glColorMask(1, 1, 1, 1);
    gl.glDepthMask(0);
    gl.glViewport(0, 0, w, h);
    gl.glBindVertexArrayOES(g_vao);
    gl.glBindFramebuffer(0x8D40, g_fb_colour);
    gl.glUseProgram(g_prog_colour);
    gl.glActiveTexture(0x84C0 + kUnitColour);
    gl.glBindTexture(0x0DE1, (U)att_name);
    gl.glUniform1i(g_colour_src, (I)kUnitColour);
    gl.glUniform2f(g_colour_size, 1.0f / (float)w, 1.0f / (float)h);
    gl.glDrawArrays(4, 0, 3);
    gl.glBindFramebuffer(0x8D40, g_fb_depth);
    gl.glUseProgram(g_prog_copy);
    gl.glActiveTexture(0x84C0 + kUnitDepth);
    gl.glBindTexture(0x0DE1, depth);
    gl.glUniform1i(g_copy_depth, (I)kUnitDepth);
    gl.glUniform2f(g_copy_size, 1.0f / (float)w, 1.0f / (float)h);
    gl.glDrawArrays(4, 0, 3);
    static int errors = 0;
    if (const U e = gl.glGetError())
        if (errors++ < 4) host_log("[pcwater] GL error " + std::to_string(e) + " in the scene copy\n");
    gl.glBindVertexArrayOES((U)vao);
    gl.glBindFramebuffer(0x8D40, scene_fb);
    gl.glViewport(vp[0], vp[1], vp[2], vp[3]);
    gl.glColorMask(cmask[0], cmask[1], cmask[2], cmask[3]);
    gl.glDepthMask(dmask);
    for (int i = 0; i < 5; ++i)
        if (was[i]) gl.glEnable(caps[i]);
    return true;
}

// ---- Boat wakes (owner, 2026-12-26: "Ours kinda look like pngs getting pasted onto the water rather than water displacement"). Each
// boat's strip is drawn into a half-size map of its own, before the frame's first water draw: the slope it gives the surface (world x, z)
// and its foam. The water shader bends its normal by the slope. The strip, its fade and its pictures are the PC's (GenericBoatTrail); the
// PC paints it only (no PC water shader reads its ripple pass) - bending the water by it is ours: two crests where the PC's bands are
// (u 0.6), a hollow between them, the PC's wake ripple on top.
constexpr float kWakeLife = 3.0f, kWakeFadeIn = 0.05f, kWakeVScale = 0.2f, kWakeVSpeed = 0.2f;  // (the PC definition's; its fade-in is 0.1 s - the chase camera sees only the newest 0.2 s)
constexpr U kHalfFloat = 0x8D61;
std::mutex g_wake_mu;
std::map<uint32_t, std::vector<WakeVertex>> g_wakes;
float g_wake_now = 0.0f;  // under g_wake_mu
std::vector<uint8_t> g_wake_pixels;  // under g_mu, until uploaded
uint32_t g_wake_size = 0;
U g_wake_pic = 0, g_wake_tex = 0, g_wake_fb = 0, g_wake_prog = 0, g_wake_vao = 0, g_wake_vbo = 0, g_wake_ibo = 0;
I g_wake_w = 0, g_wake_h = 0;
bool g_wake_off = false, g_wake_done = false, g_wake_on = false;
const char* const kVsWake =
    "#version 100\n"
    "attribute highp vec4 a_pt; attribute highp vec3 a_uva; attribute highp vec2 a_side;\n"
    "uniform highp mat4 u_vp; uniform highp vec4 u_flip; uniform highp vec4 u_time;\n"
    "varying highp vec2 v_uv; varying mediump float v_a; varying mediump vec2 v_side;\n"
    "void main() {\n"
    "  highp float age = u_time.x - a_pt.w;\n"
    "  v_a = a_uva.z * clamp((u_time.y - age) / u_time.y, 0.0, 1.0) * clamp(age / u_time.z, 0.0, 1.0);\n"
    "  v_uv = vec2(a_uva.x, a_uva.y * u_time.w);\n"
    "  v_side = a_side;\n"
    "  gl_Position = (vec4(a_pt.xyz, 1.0) * u_vp) * u_flip;\n"
    "}\n";
const char* const kFsWake =
    "#version 100\n"
    "precision highp float;\n"
    "uniform sampler2D u_pic; uniform float u_scroll; uniform vec4 u_k;\n"  // u_k: crest slope, ripple slope, foam, picture blur
    "varying highp vec2 v_uv; varying mediump float v_a; varying mediump vec2 v_side;\n"
    "void main() {\n"
    "  float u = abs(v_uv.x), s = v_uv.x < 0.0 ? -1.0 : 1.0;\n"
    // two reads at the PC's two scales (0.2, 0.2323), so the picture does not show its repeat
    "  vec3 p0 = texture2D(u_pic, vec2(u, v_uv.y + u_scroll), u_k.w).xyz, p1 = texture2D(u_pic, vec2(u, v_uv.y * 1.1616 + 0.37 + u_scroll * 0.6156), u_k.w).xyz;\n"
    "  vec2 r = p0.xy + p1.xy - 1.0;\n"
    "  float c = (u - 0.6) / 0.2, d = u / 0.3;\n"
    // the slope across: d/du of exp(-c^2) - 0.6 exp(-d^2), scaled to about 1 at its steepest
    "  float h = -1.17 * c * exp(-c * c) + 0.55 * d * exp(-d * d);\n"
    "  float e = 1.0 - smoothstep(0.8, 1.0, u), a = min(v_a * 2.5, 1.0) * e;\n"
    "  float across = s * (h * u_k.x + r.x * u_k.y), along = r.y * u_k.y;\n"
    "  vec2 w = v_side * across + vec2(-v_side.y, v_side.x) * along;\n"
    "  float fp = 0.5 * (p0.z + p1.z), band = exp(-c * c * 0.8);\n"
    "  float f = clamp(smoothstep(0.2, 0.7, fp * (0.45 + 0.75 * band)) * min(v_a * 1.6, 1.0) * e * u_k.z, 0.0, 1.0);\n"
    "  gl_FragColor = vec4(w * a, f, a);\n"  // (added over what an older strip left, that one covered by a)
    "}\n";

// Render thread, under g_mu, once a frame; the scene framebuffer is bound on entry and exit. False: no wakes this frame.
// warm: one strip outside the picture instead of the boats' (prewarm).
bool draw_wakes(U scene_fb, const float* vp, const float* flip, bool warm = false) {
    if (g_wake_off || !g_wake_size) return false;
    const auto t0 = std::chrono::steady_clock::now();
    static std::vector<WakeVertex> verts;
    static std::vector<uint16_t> idx;
    float now = 0.0f;
    verts.clear(), idx.clear();
    if (warm) {
        for (int k = 0; k < 6; ++k) verts.push_back({{(float)(k % 3) + 50.0f, 50.0f, (float)(k / 3)}, 0.0f, (float)(k % 3) - 1.0f, 0.0f, 0.0f, {1.0f, 0.0f}});
        idx = {0, 1, 3, 3, 1, 4};
    } else {
        std::lock_guard<std::mutex> lk(g_wake_mu);
        now = g_wake_now;
        for (const auto& [id, rows] : g_wakes) {
            const size_t base = verts.size();
            if (base + rows.size() > 65000) break;
            verts.insert(verts.end(), rows.begin(), rows.end());
            for (size_t r = 3; r + 2 < rows.size(); r += 3) {
                if (rows[r].time - rows[r - 3].time > 0.35f) continue;  // (a real gap)
                if (rows[r].alpha <= 0.0f && rows[r - 3].alpha <= 0.0f) continue;  // (a gap: both sides faded to nothing)
                if (now - std::max(rows[r].time, rows[r - 3].time) > kWakeLife) continue;
                const auto at = [&](size_t k) { idx.push_back((uint16_t)(base + k)); };
                for (size_t q = 0; q < 2; ++q) at(r - 3 + q), at(r - 2 + q), at(r + q), at(r + q), at(r - 2 + q), at(r + 1 + q);
            }
        }
    }
    if (idx.empty()) return false;
    I vao = 0, vbo = 0, view[4], prog = 0, unit = 0, tex = 0;
    gl.glGetIntegerv(0x85B5, &vao);
    gl.glGetIntegerv(0x8894, &vbo);
    gl.glGetIntegerv(0x0BA2, view);
    gl.glGetIntegerv(0x8B8D, &prog);
    gl.glGetIntegerv(0x84E0, &unit);
    gl.glActiveTexture(0x84C0 + kUnitFoam);
    gl.glGetIntegerv(0x8069, &tex);
    if (!g_wake_prog) {
        const U v = compile(0x8B31, kVsWake), f = compile(0x8B30, kFsWake);
        U id = 0;
        if (v && f) {
            id = gl.glCreateProgram();
            gl.glAttachShader(id, v), gl.glAttachShader(id, f);
            gl.glBindAttribLocation(id, 0, "a_pt"), gl.glBindAttribLocation(id, 1, "a_uva"), gl.glBindAttribLocation(id, 2, "a_side");
        }
        if (!id || !link_done(id)) g_wake_off = true;
        g_wake_prog = id;
        gl.glGenBuffers(1, &g_wake_vbo);
        gl.glGenBuffers(1, &g_wake_ibo);
        gl.glGenVertexArraysOES(1, &g_wake_vao);
        gl.glBindVertexArrayOES(g_wake_vao);
        gl.glBindBuffer(0x8892, g_wake_vbo);
        gl.glBindBuffer(0x8893, g_wake_ibo);
        const auto attr = [](U i, I n, size_t at) {
            gl.glEnableVertexAttribArray(i);
            gl.glVertexAttribPointer(i, n, 0x1406, 0, (I)sizeof(WakeVertex), (const void*)at);
        };
        attr(0, 4, offsetof(WakeVertex, pos)), attr(1, 3, offsetof(WakeVertex, u)), attr(2, 2, offsetof(WakeVertex, side));
        gl.glBindVertexArrayOES((U)vao);
    }
    if (!g_wake_pic && !g_wake_pixels.empty()) {
        gl.glGenTextures(1, &g_wake_pic);
        gl.glBindTexture(0x0DE1, g_wake_pic);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, (I)g_wake_size, (I)g_wake_size, 0, 0x1908, 0x1401, g_wake_pixels.data());
        gl.glGenerateMipmap(0x0DE1);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2703);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x2901);
        std::vector<uint8_t>().swap(g_wake_pixels);
    }
    const I w = std::max(g_w / 2, 1), h = std::max(g_h / 2, 1);
    if (!g_wake_off && (w != g_wake_w || h != g_wake_h)) {
        if (!g_wake_tex) gl.glGenTextures(1, &g_wake_tex);
        gl.glBindTexture(0x0DE1, g_wake_tex);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, kHalfFloat, nullptr);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        if (!attach_target(g_wake_fb, g_wake_tex, scene_fb)) g_wake_off = true;
        g_wake_w = w, g_wake_h = h;
    }
    if (!g_wake_off) {
        uint8_t cmask[4];
        float cc[4];
        I bl[4];
        gl.glGetBooleanv(0x0C23, cmask);
        gl.glGetFloatv(0x0C22, cc);
        for (int i = 0; i < 4; ++i) gl.glGetIntegerv(kBlendQ[i], &bl[i]);
        const U caps[5] = {0x0BE2, 0x0B71, 0x0B90, 0x0B44, 0x0C11};
        bool was[5];
        for (int i = 0; i < 5; ++i) {
            was[i] = gl.glIsEnabled(caps[i]) != 0;
            if (i) gl.glDisable(caps[i]);
        }
        gl.glEnable(0x0BE2);
        gl.glBlendFuncSeparate(1, 0x0303, 1, 0x0303);  // ONE, ONE_MINUS_SRC_ALPHA
        gl.glColorMask(1, 1, 1, 1);
        gl.glBindFramebuffer(0x8D40, g_wake_fb);
        gl.glViewport(0, 0, w, h);
        gl.glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
        gl.glClear(0x4000);
        gl.glBindVertexArrayOES(g_wake_vao);
        gl.glBindBuffer(0x8892, g_wake_vbo);
        gl.glBufferData(0x8892, (intptr_t)(verts.size() * sizeof(WakeVertex)), verts.data(), 0x88E0);
        gl.glBufferData(0x8893, (intptr_t)(idx.size() * 2), idx.data(), 0x88E0);
        gl.glUseProgram(g_wake_prog);
        gl.glBindTexture(0x0DE1, g_wake_pic);
        static const I l_vp = gl.glGetUniformLocation(g_wake_prog, "u_vp"), l_flip = gl.glGetUniformLocation(g_wake_prog, "u_flip"),
                       l_time = gl.glGetUniformLocation(g_wake_prog, "u_time"), l_pic = gl.glGetUniformLocation(g_wake_prog, "u_pic"),
                       l_scroll = gl.glGetUniformLocation(g_wake_prog, "u_scroll"), l_k = gl.glGetUniformLocation(g_wake_prog, "u_k");
        const float time[4] = {now, kWakeLife, kWakeFadeIn, kWakeVScale};
        static const float k4[4] = {0.8f, 1.0f, 0.6f, 1.0f};
        gl.glUniformMatrix4fv(l_vp, 1, 0, vp);
        gl.glUniform4fv(l_flip, 1, flip);
        gl.glUniform4fv(l_time, 1, time);
        gl.glUniform1i(l_pic, (I)kUnitFoam);
        double whole = 0.0;
        gl.glUniform1f(l_scroll, (float)std::modf((double)now * kWakeVSpeed, &whole));
        gl.glUniform4fv(l_k, 1, k4);
        gl.glDrawElements(4, (I)idx.size(), 0x1403, nullptr);
        static int logged = 0;
        if (!warm && logged++ < 3) {
            float tmax = 0.0f, amax = 0.0f;
            for (const WakeVertex& v : verts) tmax = std::max(tmax, v.time), amax = std::max(amax, v.alpha);
            char b[200];
            std::snprintf(b, sizeof b, "[wake] map %d x %d, %zu vertices, %zu indices, time now %.3f, newest row %.3f, strongest %.2f, GL error %u, %.1f ms\n",
                          w, h, verts.size(), idx.size(), now, tmax, amax, gl.glGetError(),
                          std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count());
            host_log(b);
        }
        gl.glClearColor(cc[0], cc[1], cc[2], cc[3]);
        gl.glColorMask(cmask[0], cmask[1], cmask[2], cmask[3]);
        gl.glBlendFuncSeparate((U)bl[0], (U)bl[1], (U)bl[2], (U)bl[3]);
        for (int i = 0; i < 5; ++i)
            if (was[i]) gl.glEnable(caps[i]);
            else gl.glDisable(caps[i]);
        gl.glBindVertexArrayOES((U)vao);
        gl.glBindBuffer(0x8892, (U)vbo);
        gl.glBindFramebuffer(0x8D40, scene_fb);
        gl.glViewport(view[0], view[1], view[2], view[3]);
        gl.glUseProgram((U)prog);
    }
    gl.glBindTexture(0x0DE1, (U)tex);
    gl.glActiveTexture((U)unit);
    return !g_wake_off;
}

}  // namespace

void set_wake(uint32_t id, std::vector<WakeVertex> rows, float now) {
    std::lock_guard<std::mutex> lk(g_wake_mu);
    if (now > 0.0f) g_wake_now = now;
    if (rows.empty()) g_wakes.erase(id);
    else g_wakes[id] = std::move(rows);
}

// The wakes' program, pipeline, picture and buffers made on the loading screen (owner, 2026-12-29, "some slow downs on ocean view": the first frame
// with a wake took 83 - 128 ms in every phone log). Render thread, between frames, from the track's loading on; once.
void prewarm() {
    static bool done = false;
    if (done || !g_ok) return;
    std::lock_guard<std::mutex> lk(g_mu);
    if (!g_wake_size) return;  // (no water on this track: at the next one's)
    done = true;
    if (g_wake_prog) return;
    const auto t0 = std::chrono::steady_clock::now();
    I fb = 0;
    gl.glGetIntegerv(0x8CA6, &fb);
    const float vp[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1}, flip[4] = {1, 1, 1, 1};
    const bool ok = draw_wakes((U)fb, vp, flip, true);
    char b[120];
    std::snprintf(b, sizeof b, "[prewarm] boat wake %s during loading: %.0f ms, GL error %u\n", ok ? "made" : "FAILED",
                  std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(), gl.glGetError());
    host_log(b);
}

void init(void* (*get_proc)(const char*)) {
#define LOAD(ret, name, args) gl.name = (ret(PW_CALL*) args)get_proc(#name);
    PW_FUNCS(LOAD)
#undef LOAD
    g_ok = true;
#define CHECK(ret, name, args) \
    if (!gl.name) g_ok = false;
    PW_FUNCS(CHECK)
#undef CHECK
    if (!g_ok) host_log("[pcwater] unavailable: missing GL functions\n");
}

void set_track(const char* folder) {
    std::vector<uint8_t> d;
    const std::string name = folder ? folder : "";
    std::vector<Node> nodes;
    std::vector<Normal> normals;
    float old_uv = 1.0f;
    std::vector<uint8_t> new_foam, new_cube;
    uint32_t new_foam_size = 0, new_cube_size = 0;
    bool ok = !name.empty() && addon_read("data/hd/saartplus/pcwater/" + name + ".bin", d) && d.size() > 20 && std::memcmp(d.data(), "PCW4", 4) == 0;
    if (ok) {
        uint32_t nn = 0, nm = 0, nv = 0;
        std::memcpy(&nn, d.data() + 4, 4);
        std::memcpy(&nm, d.data() + 8, 4);
        std::memcpy(&nv, d.data() + 12, 4);
        std::memcpy(&old_uv, d.data() + 16, 4);
        ok = nv * 4 == sizeof(Values);
        size_t at = 20;
        const auto take = [&](void* out, size_t n) {
            if (!ok || at + n > d.size()) {
                ok = false;
                return;
            }
            std::memcpy(out, d.data() + at, n);
            at += n;
        };
        for (uint32_t i = 0; i < nn && ok; ++i) {
            Node node;
            take(node.key, 16);
            take(&node.kind, 4);
            node.flecks = (node.kind & 0x100) != 0;
            node.glow = (node.kind & 0x200) != 0;
            node.lamps = (node.kind & 0x400) != 0;
            node.kind &= 0xff;
            take(&node.normal, 4);
            take(&node.v, sizeof(Values));
            node.fog.resize(kFogW * 4);
            take(node.fog.data(), node.fog.size());
            take(&node.flow_w, 4);
            take(&node.flow_h, 4);
            take(&node.flow_type, 4);
            if (ok) {
                node.flow.resize((size_t)node.flow_w * node.flow_h * (node.flow_type == 0x8D61 ? 8 : 4));
                if (!node.flow.empty()) take(node.flow.data(), node.flow.size());
            }
            nodes.push_back(std::move(node));
        }
        for (uint32_t i = 0; i < nm && ok; ++i) {
            Normal n;
            take(&n.size, 4);
            take(&n.mips, 4);
            size_t want = 0;
            for (uint32_t m = 0; m < n.mips && m < 16; ++m) {
                const size_t sz = std::max(n.size >> m, 1u);
                want += sz * sz * 4;
            }
            if (ok) {
                n.pixels.resize(want);
                take(n.pixels.data(), want);
            }
            normals.push_back(std::move(n));
        }
        uint32_t foam_w = 0, foam_h = 0, cube = 0;
        std::vector<uint8_t> foam_px, cube_px;
        take(&foam_w, 4);
        take(&foam_h, 4);
        if (ok && foam_w) {
            foam_px.resize((size_t)foam_w * foam_h * 4);
            take(foam_px.data(), foam_px.size());
        }
        take(&cube, 4);
        if (ok && cube) {
            cube_px.resize((size_t)cube * cube * 8 * 6);
            take(cube_px.data(), cube_px.size());
        }
        new_foam = std::move(foam_px), new_cube = std::move(cube_px);
        new_foam_size = foam_w, new_cube_size = cube;
        for (const Node& n : nodes)
            if (n.normal >= normals.size()) ok = false;
        ok = ok && at == d.size() && !nodes.empty();
        if (!ok) host_log("[pcwater] track " + name + ": bad data file\n");
    }
    std::vector<uint8_t> pic;
    if (ok && !g_wake_size && (!addon_read("data/hd/saartplus/wake.bin", pic) || pic.size() < 8 || std::memcmp(pic.data(), "WAK1", 4) != 0)) {
        host_log("[wake] no wake picture in the add-on: no wakes\n");
        pic.clear();
    }
    std::lock_guard<std::mutex> lk(g_mu);
    if (!pic.empty()) {
        uint32_t size = 0;
        std::memcpy(&size, pic.data() + 4, 4);
        if (pic.size() == 8 + (size_t)size * size * 4) g_wake_size = size, g_wake_pixels.assign(pic.begin() + 8, pic.end());
    }
    {
        std::lock_guard<std::mutex> wl(g_wake_mu);
        g_wakes.clear();
    }
    for (const Node& n : g_nodes) {
        if (n.tex_fog) g_old_textures.push_back(n.tex_fog);
        if (n.tex_flow) g_old_textures.push_back(n.tex_flow);
    }
    for (const Normal& n : g_normals)
        if (n.tex) g_old_textures.push_back(n.tex);
    if (g_tex_foam) g_old_textures.push_back(g_tex_foam);
    if (g_tex_cube) g_old_textures.push_back(g_tex_cube);
    g_tex_foam = g_tex_cube = 0;
    g_foam_pixels = std::move(new_foam), g_cube_pixels = std::move(new_cube);
    g_foam_size = new_foam_size, g_cube_size = new_cube_size;
    g_rdesat = new_cube_size ? 0.27f : 0.0f;
    // (x 1.35 and 30 % to grey, was x 1 / 20 % - owner, 2026-12-08, full-lap recording 22-02-19: "look at water color" - the open sea
    // 23 44 64 - 50 75 97 (brightness 0.25 - 0.38) against the PC clip's 35 68 110 - 87 118 139 (0.43 - 0.55), deeper and more saturated)
    constexpr float kSeaGain = 1.35f;
    g_stint[0] = new_cube_size ? 1.09f * kSeaGain : 1.0f, g_stint[1] = new_cube_size ? 1.05f * kSeaGain : 1.0f, g_stint[2] = new_cube_size ? 0.75f * kSeaGain : 1.0f;
    g_sdesat = new_cube_size ? 0.3f : 0.0f;
    g_itm[0] = new_cube_size ? 5.0f : 1.0f, g_itm[1] = new_cube_size ? 7.0f : 1.0f, g_itm[2] = new_cube_size ? 12.0f : 1.0f;
    g_have = ok;
    g_old_uv = ok ? old_uv : 1.0f;
    if (ok) {
        g_nodes = std::move(nodes), g_normals = std::move(normals);
        host_log("[pcwater] track " + name + ": " + std::to_string(g_nodes.size()) + " water nodes, " + std::to_string(g_normals.size()) + " ripple maps\n");
    } else {
        g_nodes.clear(), g_normals.clear();
    }
}

float old_uv_scale() {
    std::lock_guard<std::mutex> lk(g_mu);
    return g_old_uv;
}

// Textures are made here on first use, the source pixels then dropped. Under g_mu.
static void upload(Node& n, Normal& m) {
    if (!n.tex_fog && n.kind < 2) {
        gl.glGenTextures(1, &n.tex_fog);
        gl.glActiveTexture(0x84C0 + kUnitFog);
        gl.glBindTexture(0x0DE1, n.tex_fog);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, (I)kFogW, 1, 0, 0x1908, 0x1401, n.fog.data());
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        std::vector<uint8_t>().swap(n.fog);
    }
    if (n.flow_w && !n.tex_flow) {
        gl.glGenTextures(1, &n.tex_flow);
        gl.glActiveTexture(0x84C0 + kUnitFlow);
        gl.glBindTexture(0x0DE1, n.tex_flow);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, (I)n.flow_w, (I)n.flow_h, 0, 0x1908, n.flow_type, n.flow.data());
        const I filter = n.kind == 3 ? 0x2601 : 0x2600;  // nearest: the flow shader filters by hand
        gl.glTexParameteri(0x0DE1, 0x2801, filter);
        gl.glTexParameteri(0x0DE1, 0x2800, filter);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        std::vector<uint8_t>().swap(n.flow);
    }
    if (!m.tex) {
        gl.glGenTextures(1, &m.tex);
        gl.glActiveTexture(0x84C0 + kUnitNormal);
        gl.glBindTexture(0x0DE1, m.tex);
        size_t at = 0;
        for (uint32_t l = 0; l < m.mips; ++l) {
            const I sz = (I)std::max(m.size >> l, 1u);
            gl.glTexImage2D(0x0DE1, (I)l, 0x1908, sz, sz, 0, 0x1908, 0x1401, m.pixels.data() + at);
            at += (size_t)sz * sz * 4;
        }
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2703);  // trilinear, repeat
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x2901);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x2901);
        std::vector<uint8_t>().swap(m.pixels);
    }
    if (g_foam_size && !g_tex_foam) {
        gl.glGenTextures(1, &g_tex_foam);
        gl.glActiveTexture(0x84C0 + kUnitFoam);
        gl.glBindTexture(0x0DE1, g_tex_foam);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, (I)g_foam_size, (I)g_foam_size, 0, 0x1908, 0x1401, g_foam_pixels.data());
        gl.glGenerateMipmap(0x0DE1);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2703);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2601);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x2901);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x2901);
        std::vector<uint8_t>().swap(g_foam_pixels);
    }
    if (g_cube_size && !g_tex_cube) {
        I bound = 0;
        gl.glActiveTexture(0x84C0 + kUnitCube);
        gl.glGetIntegerv(0x8514, &bound);
        gl.glGenTextures(1, &g_tex_cube);
        gl.glBindTexture(0x8513, g_tex_cube);
        const size_t face = (size_t)g_cube_size * g_cube_size * 8;
        for (int i = 0; i < 6; ++i)
            gl.glTexImage2D(0x8515 + (U)i, 0, 0x1908, (I)g_cube_size, (I)g_cube_size, 0, 0x1908, 0x8D61, g_cube_pixels.data() + face * (size_t)i);
        gl.glTexParameteri(0x8513, 0x2801, 0x2601);
        gl.glTexParameteri(0x8513, 0x2800, 0x2601);
        gl.glTexParameteri(0x8513, 0x2802, 0x812F);
        gl.glTexParameteri(0x8513, 0x2803, 0x812F);
        gl.glBindTexture(0x8513, (U)bound);
        std::vector<uint8_t>().swap(g_cube_pixels);
    }
}

I g_saved_blend[4] = {1, 0, 1, 0};
bool begin(U game, const float* uv_key) {
    if (!g_ok || !host_config().pc_water || gl_perf_ab() == 8) return false;
    std::lock_guard<std::mutex> lk(g_mu);
    if (!g_old_textures.empty()) {
        gl.glDeleteTextures((I)g_old_textures.size(), g_old_textures.data());
        g_old_textures.clear();
    }
    if (!g_have || g_nodes.empty()) return false;
    Node* node = &g_nodes[0];
    float best = 1e30f;
    for (Node& n : g_nodes) {
        float d = 0.0f;
        for (int i = 0; i < 4; ++i) d += (n.key[i] - uv_key[i]) * (n.key[i] - uv_key[i]);
        if (d < best) best = d, node = &n;
    }
    static float seen[4] = {};  // each change of node logged, to check the match
    if (std::memcmp(seen, uv_key, 16) != 0) {
        std::memcpy(seen, uv_key, 16);
        static int logged = 0;
        if (logged++ < 24) {
            char b[160];
            std::snprintf(b, sizeof b, "[pcwater] water %.3g %.3g %.3g %.3g -> node %d (distance %.3g)\n", uv_key[0], uv_key[1], uv_key[2], uv_key[3],
                          (int)(node - g_nodes.data()), best);
            host_log(b);
        }
    }
    if (node->kind == 4) return false;  // a surface left to the game's own water shader (Samba Studios' chilli sauce)
    const Values& t = node->v;
    Normal& normal = g_normals[node->normal];
    const uint32_t kind = node->kind;
    const bool flow_on = node->flow_w != 0;
    I fb = 0;
    gl.glGetIntegerv(0x8CA6, &fb);
    if (!ssao::is_scene_fb((U)fb)) return false;
    ssao::ms_resolve_now();  // (MSAA: the copy below reads the scene's textures)
    Prog* p = prog_for(game, kind, node->flecks);
    if (!p) return false;

    gl.glGetIntegerv(0x84E0, &g_saved_unit);
    for (int i = 0; i < kUnits; ++i) {
        gl.glActiveTexture(0x84C0 + kUnitList[i]);
        gl.glGetIntegerv(0x8069, &g_saved_tex[i]);
    }
    const auto restore_units = [&] {
        for (int i = 0; i < kUnits; ++i) {
            gl.glActiveTexture(0x84C0 + kUnitList[i]);
            gl.glBindTexture(0x0DE1, (U)g_saved_tex[i]);
        }
        gl.glActiveTexture((U)g_saved_unit);
    };
    if (!g_captured) {
        g_captured = true;
        g_timed = gl_gpu_timers() && g_frames % 600 == 0;
        if (g_timed) {
            g_ms_water = 0.0, g_timed_draws = 0;
            gl.glFinish();
            g_t0 = std::chrono::steady_clock::now();
        }
        g_capture_ok = capture((U)fb);
        if (g_timed) {
            gl.glFinish();
            g_ms_copy = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - g_t0).count();
        }
        gl.glUseProgram(game);
    }
    if (!g_capture_ok) {
        restore_units();
        return false;
    }
    upload(*node, normal);

    // The game's current values, then its program is swapped for this draw.
    float world[12], vp[16], flip[4] = {1, 1, 1, 1}, cam[4];
    for (int i = 0; i < 3; ++i) gl.glGetUniformfv(game, p->world[i], world + 4 * i);
    gl.glGetUniformfv(game, p->vp, vp);
    if (p->flip >= 0) gl.glGetUniformfv(game, p->flip, flip);
    gl.glGetUniformfv(game, p->cam, cam);
    I c_unit = (I)kUnitCube;
    if (kind != 3) gl.glGetUniformiv(game, p->c_loc, &c_unit);

    // clip z = k w + cc, so depth d in 0..1 gives w = (cc / 2) / (d - (k + 1) / 2) (the game's near plane, as gl_ssao apply)
    const float ww = vp[12] * vp[12] + vp[13] * vp[13] + vp[14] * vp[14];
    if (ww < 1e-6f) {
        restore_units();
        return false;
    }
    const float k = (vp[8] * vp[12] + vp[9] * vp[13] + vp[10] * vp[14]) / ww;
    const float cc = vp[11] - k * vp[15];
    if (!g_wake_done) g_wake_done = true, g_wake_on = draw_wakes((U)fb, vp, flip);
    const U wake_unit = kind == 3 ? kUnitFog : kUnitFoam;  // (the one of ours this kind of water does not use)

    gl.glActiveTexture(0x84C0 + kUnitColour);
    gl.glBindTexture(0x0DE1, g_tex_colour);
    gl.glActiveTexture(0x84C0 + kUnitDepth);
    gl.glBindTexture(0x0DE1, g_tex_depth);
    gl.glActiveTexture(0x84C0 + kUnitFog);
    gl.glBindTexture(0x0DE1, node->tex_fog);
    gl.glActiveTexture(0x84C0 + kUnitNormal);
    gl.glBindTexture(0x0DE1, normal.tex);
    if (flow_on) {
        gl.glActiveTexture(0x84C0 + kUnitFlow);
        gl.glBindTexture(0x0DE1, node->tex_flow);
    }
    g_cube_bound = kind == 3;
    if (kind == 3) {
        gl.glActiveTexture(0x84C0 + kUnitFoam);
        gl.glBindTexture(0x0DE1, g_tex_foam);
        gl.glActiveTexture(0x84C0 + kUnitCube);
        gl.glGetIntegerv(0x8514, &g_saved_cube);
        gl.glBindTexture(0x8513, g_tex_cube);
    }
    if (g_wake_on) {
        gl.glActiveTexture(0x84C0 + wake_unit);
        gl.glBindTexture(0x0DE1, g_wake_tex);
    }
    uint32_t maps[2] = {};
    float light[2][16] = {};
    const bool shadowed = shadows::last_cascades(maps, light);
    if (shadowed) {
        gl.glActiveTexture(0x84C0 + kUnitMap0);
        gl.glBindTexture(0x0DE1, maps[0]);
        gl.glActiveTexture(0x84C0 + kUnitMap1);
        gl.glBindTexture(0x0DE1, maps[1]);
        uint32_t st[2] = {};
        shadows::last_static_maps(st);
        gl.glActiveTexture(0x84C0 + kUnitSMap0);
        gl.glBindTexture(0x0DE1, st[0]);
        gl.glActiveTexture(0x84C0 + kUnitSMap1);
        gl.glBindTexture(0x0DE1, st[1]);
    }
    gl.glActiveTexture((U)g_saved_unit);

    gl.glUseProgram(p->id);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_colour"), (I)kUnitColour);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_depth"), (I)kUnitDepth);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_fog"), (I)kUnitFog);
    {  // the distance haze, as on the opaque scene this frame (none when it did not run)
        float hz[8] = {};
        if (!ssao::haze_now(hz)) hz[3] = 0.0f;
        gl.glUniform4fv(gl.glGetUniformLocation(p->id, "u_haze"), 1, hz);
        gl.glUniform4fv(gl.glGetUniformLocation(p->id, "u_haze2"), 1, hz + 4);
    }
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "sNormalTexture"), (I)kUnitNormal);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "sCubeEnv"), c_unit);
    gl.glUniform4fv(p->p_world, 3, world);
    gl.glUniformMatrix4fv(p->p_vp, 1, 0, vp);
    gl.glUniform4fv(p->p_flip, 1, flip);
    gl.glUniform4fv(p->p_cam, 1, cam);
    gl.glUniform2f(p->p_nf, (k + 1.0f) * 0.5f, cc * 0.5f);
    {   // checker (owner, 2026-11-26: NiGHTS water near black = the depth fog's deep end, wd * refraction.z >= 1): the
        // depth terms once per track and the camera's distance to the surface, to compare with a track whose water is right
        static const void* logged_for = nullptr;
        if (logged_for != &t) {
            logged_for = &t;
            char b[200];
            std::snprintf(b, sizeof b, "[pcwater] depth terms: u_nf %.4f %.4f (k %.4f cc %.4f), camera %.0f %.0f %.0f\n",
                          (k + 1.0f) * 0.5f, cc * 0.5f, k, cc, cam[0], cam[1], cam[2]);
            host_log(b);
        }
    }
    {   // checker (owner, 2026-12-12, Dragon Canyon PC environment: black wedges across the road - capture 3263 / 4470: the water
        // (data height -38.6) drawn over the road with the camera at +1.3 / -14.5, the road's depth written): the water's world
        // matrix as the game gives it, each time it changes - a lifted water level shows as a large y translation
        static float last_w[12] = {};
        static int wlogged = 0;
        if (std::memcmp(last_w, world, sizeof last_w) != 0 && wlogged < 40) {
            std::memcpy(last_w, world, sizeof last_w);
            ++wlogged;
            char b[260];
            std::snprintf(b, sizeof b, "[pcwater] world: x %.3f %.3f %.3f t %.2f | y %.3f %.3f %.3f t %.2f | z %.3f %.3f %.3f t %.2f; camera %.1f %.1f %.1f; frame %llu\n",
                          world[0], world[1], world[2], world[3], world[4], world[5], world[6], world[7], world[8], world[9], world[10],
                          world[11], cam[0], cam[1], cam[2], (unsigned long long)gl_frame_count());
            host_log(b);
        }
    }
    gl.glUniform2f(p->p_size, 1.0f / (float)g_w, 1.0f / (float)g_h);
    const float ft = cam[3] * t.flow_speed, fx = std::fmod(ft, 0.5f);
    const float flow[3] = {fx, fx + 0.5f, std::fabs(0.5f - fx) * 2.0f};
    gl.glUniform3fv(p->p_flow, 1, flow);
    gl.glUniform3fv(p->p_fresnel, 1, t.fresnel);
    {   // (LIGHT DEBUG 47 WATER NO SHADOW: A/B, 2026-12-18 - Samba Studios' moon sauce: the PC's WS4 base = vertex colour + shadow x light colour,
        // the PC's moon area unshadowed (owner, PC frame 70295: the sauce glowing gold, no shadows): the water's shadow term off - full light)
        float rf[4] = {t.refraction[0], t.refraction[1], t.refraction[2], t.refraction[3]};
        // the PC's light for this water where the sun is boxed in (owner, 2026-12-18, Samba Studios' moon sauce, PC frame 70295: glowing gold;
        // the PC WS4 base = vertex colour + shadow x light colour, one light a draw; the moon set sits in a closed shadow-only box, so its draws
        // take a lamp - here the orange spot under the sauce, 8 x (1 0.26 0.05)): that lamp's colour, unshadowed, in this node's units
        g_lamp_lit = false;
        // (the strongest-lamp choice is off - 2026-12-18, owner: "the water looks darker now / black": by the PC falloff and cone the river's
        // strongest lamp is a cyan one (0 0.66 0.96) - the orange spot under it points along -z, its cone barely reaches the river - and
        // orange sauce x cyan light is near black. The PC's per-draw light choice is in its executable. What the owner's A/B showed closer:
        // WATER NO SHADOW - in the box the water keeps the sun's light, unshadowed)
        // (per pixel now - owner, 2026-12-19, Temple Trouble's whirlpool: the water "'pops' back into the old look": the box was tested at
        // the camera, so the whole surface flipped as the camera crossed the box's edge; the shader tests each pixel's world position)
        {
            float bmn[6], bmx[6];
            for (int i = 0; i < 6; ++i) bmn[i] = 1e9f, bmx[i] = -1e9f;
            if (node->lamps) shadows::sun_boxes(bmn, bmx, 2);
            gl.glUniform3fv(gl.glGetUniformLocation(p->id, "u_bcam"), 1, cam);
            gl.glUniform3fv(gl.glGetUniformLocation(p->id, "u_bmin"), 2, bmn);
            gl.glUniform3fv(gl.glGetUniformLocation(p->id, "u_bmax"), 2, bmx);
        }
        gl.glUniform4fv(p->p_refr, 1, rf);
    }
    gl.glUniform1f(gl.glGetUniformLocation(p->id, "u_dbg"), std::lround(host_config().light_debug) == 20 ? 1.0f : 0.0f);
    gl.glUniform3fv(p->p_nscale, 1, t.normal_scale);
    gl.glUniform4fv(p->p_spark, 1, t.sparkle_params);
    gl.glUniform3fv(p->p_scol, 1, t.sparkle_colour);
    I g_unit = -1;  // the game's ripple map stays bound on the game's own unit (ours are 7..15)
    if (node->flecks) gl.glGetUniformiv(game, p->n_loc, &g_unit);
    if (node->flecks && p->g_spark >= 0 && p->g_scol >= 0 && p->g_uv >= 0 && g_unit >= 0 && g_unit < 7) {
        // the game's own fleck settings and ripple scroll, as it uploaded them for this draw
        float gs[4] = {0, 0, 0, 0}, gc[4] = {0, 0, 0, 0}, gu[4] = {0, 0, 0, 0};
        gl.glGetUniformfv(game, p->g_spark, gs);
        gl.glGetUniformfv(game, p->g_scol, gc);
        gl.glGetUniformfv(game, p->g_uv, gu);
        gl.glUniform4fv(p->p_guv, 1, gu);
        gl.glUniform1i(p->p_gnormal, g_unit);
        gl.glUniform1f(p->p_gswell, std::max(host_config().water_swells, 0.0f));
        gl.glUniform4fv(p->p_gspark, 1, gs);
        gl.glUniform4fv(p->p_gscol, 1, gc);
    }
    const float vel[3] = {kind == 1 ? t.velocity_scale : t.flow_offset[0] * t.velocity_scale, t.flow_offset[1] * t.velocity_scale, t.flow_offset[2]};
    gl.glUniform3fv(p->p_vel, 1, vel);
    const auto loc = [&](const char* n) { return gl.glGetUniformLocation(p->id, n); };
    if (kind >= 2) {
        gl.glUniform3fv(loc("u_shallow"), 1, t.shallow);
        gl.glUniform3fv(loc("u_deep"), 1, t.deep);
    }
    if (kind == 2) {
        gl.glUniform4fv(loc("u_uvs"), 1, t.uv_scale);
        gl.glUniform4fv(loc("u_uvsp"), 1, t.uv_speed);
        gl.glUniform2f(loc("u_weights"), t.weights[0], t.weights[1]);
    } else if (kind == 3) {
        gl.glUniform3fv(loc("u_fitu"), 1, t.fit_u);
        gl.glUniform3fv(loc("u_fitv"), 1, t.fit_v);
        gl.glUniform4fv(loc("u_foam"), 1, t.foam);
        gl.glUniform4fv(loc("u_uvs"), 1, t.uv_scale);
        double whole = 0.0;
        gl.glUniform1f(loc("u_foamt"), (float)std::modf((double)cam[3] * t.flow_speed * t.foam[3], &whole));
        gl.glUniform1i(loc("u_foamtex"), (I)kUnitFoam);
        gl.glUniform1i(loc("u_flowmap"), (I)kUnitFlow);
    }
    if (kind == 1) {
        gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_flowmap"), (I)kUnitFlow);
        const float info[4] = {1.0f / (float)node->flow_w, 1.0f / (float)node->flow_h, (float)node->flow_w, (float)node->flow_h};
        gl.glUniform4fv(p->p_flowinfo, 1, info);
    }
    gl.glUniform3fv(p->p_base, 1, t.base);
    if (p->p_glow >= 0) gl.glUniform1f(p->p_glow, node->glow ? 1.0f : 0.0f);
    gl.glUniform1f(p->p_wakeon, g_wake_on ? 1.0f : 0.0f);
    gl.glUniform1i(p->p_wake, (I)wake_unit);
    if (g_wake_on) {  // the sun's direction (the shadow cascades' depth axis), x and z over y: N.L of a bent surface = 1 - slope . this
        float l[3] = {0.5f, 1.0f, 0.3f};
        if (shadowed && std::fabs(light[0][9]) > 1e-9f)
            for (int i = 0; i < 3; ++i) l[i] = light[0][8 + i];
        const float inv = 1.0f / l[1], sx = std::clamp(l[0] * inv, -2.0f, 2.0f), sz = std::clamp(l[2] * inv, -2.0f, 2.0f);
        const float ws3[3] = {sx, sz, 0.06f};  // (z: how far the slope bends the view of the bottom)
        gl.glUniform3fv(p->p_wsun, 1, ws3);
    }
    if (p->p_waves >= 0) gl.glUniform1f(p->p_waves, std::max(host_config().water_waves, 0.0f));
    if (p->p_glowc >= 0) {
        const float none[3] = {0.0f, 0.0f, 0.0f};
        gl.glUniform3fv(p->p_glowc, 1, node->glow ? t.shallow : none);
    }
    gl.glUniform3fv(p->p_light, 1, g_lamp_lit ? g_lamp_light : t.light);
    gl.glUniform1f(gl.glGetUniformLocation(p->id, "u_lin"), node->lamps || g_lin_e > 0.0f ? 1.0f : 0.0f);  // (the PC-environment tracks' water: linear sum)
    const float pfog[4] = {g_lin_fog[0] * g_lin_e, g_lin_fog[1] * g_lin_e, g_lin_fog[2] * g_lin_e, g_lin_fog[5]};
    const float pfr[4] = {g_lin_fog[3], 1.0f / std::max(g_lin_fog[4] - g_lin_fog[3], 1.0f), g_lin_e, 0.0f};
    gl.glUniform4fv(gl.glGetUniformLocation(p->id, "u_pfog"), 1, pfog);
    gl.glUniform4fv(gl.glGetUniformLocation(p->id, "u_pfr"), 1, pfr);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_map0"), (I)kUnitMap0);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_map1"), (I)kUnitMap1);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_smap0"), (I)kUnitSMap0);
    gl.glUniform1i(gl.glGetUniformLocation(p->id, "u_smap1"), (I)kUnitSMap1);
    gl.glUniformMatrix4fv(p->p_l0, 1, 0, light[0]);
    gl.glUniformMatrix4fv(p->p_l1, 1, 0, light[1]);
    gl.glUniform2f(p->p_sh, shadowed ? 1.0f : 0.0f, 0.0005f);  // the bias of gl_shadows mask_inputs
    gl.glUniform1f(gl.glGetUniformLocation(p->id, "u_mt"), shadows::map_texel());
    gl.glUniform3fv(p->p_itm, 1, g_itm);
    gl.glUniform1f(gl.glGetUniformLocation(p->id, "u_rdesat"), g_rdesat);
    gl.glUniform3fv(gl.glGetUniformLocation(p->id, "u_stint"), 1, g_stint);
    gl.glUniform1f(gl.glGetUniformLocation(p->id, "u_sdesat"), g_sdesat);
    g_active = true;
    g_game_prog = game;
    for (int i = 0; i < 4; ++i) gl.glGetIntegerv(kBlendQ[i], &g_saved_blend[i]);
    gl.glBlendFuncSeparate(1, 0, 1, 0);  // ONE, ZERO: colour as the shader writes it (it was opaque: alpha 1), the tag kept
    if (g_timed) {
        gl.glFinish();
        g_t0 = std::chrono::steady_clock::now();
    }
    return true;
}

void end() {
    if (!g_active) return;
    g_active = false;
    gl.glBlendFuncSeparate((U)g_saved_blend[0], (U)g_saved_blend[1], (U)g_saved_blend[2], (U)g_saved_blend[3]);
    if (g_timed) {
        gl.glFinish();
        g_ms_water += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - g_t0).count();
        ++g_timed_draws;
    }
    gl.glUseProgram(g_game_prog);
    for (int i = 0; i < kUnits; ++i) {
        gl.glActiveTexture(0x84C0 + kUnitList[i]);
        gl.glBindTexture(0x0DE1, (U)g_saved_tex[i]);
    }
    if (g_cube_bound) {
        gl.glActiveTexture(0x84C0 + kUnitCube);
        gl.glBindTexture(0x8513, (U)g_saved_cube);
        g_cube_bound = false;
    }
    gl.glActiveTexture((U)g_saved_unit);
}

void set_linear(float e, const float fog[6]) {
    g_lin_e = e;
    if (fog) std::memcpy(g_lin_fog, fog, sizeof g_lin_fog);
}
void frame_end() {
    if (g_timed && g_timed_draws) {
        char b[140];
        std::snprintf(b, sizeof b, "[pcwater] GPU: scene copy %.2f ms, water %.2f ms (%d draws)\n", g_ms_copy, g_ms_water, g_timed_draws);
        host_log(b);
    }
    g_timed = false;
    g_captured = false;
    g_wake_done = g_wake_on = false;
    ++g_frames;
}

// checker (owner, 2026-12-12, Dragon Canyon: "lots of invisible surfaces"): the scene's depth at a pixel (u, v in 0..1 of the
// scene target, GL rows bottom up), for the capture frames' per-draw finger probe - drawn surfaces later painted over by
// farther ones show as the depth they leave (or lose). Its own 1x1 RGBA8 target, the depth in three bytes (kFsCopy's packing);
// every GL state it touches put back. -1 when the scene's depth is not a texture.
U g_fb_probe = 0, g_tex_probe = 0, g_prog_probe = 0;
I g_probe_uv = -1, g_probe_src = -1;
const char* const kFsProbe =
    "#version 100\n"
    "precision highp float;\n"
    "uniform sampler2D u_depth; uniform vec2 u_uv;\n"
    "void main() {\n"
    "  float d = texture2D(u_depth, u_uv).x * 255.0;\n"
    "  float a = floor(d); d = (d - a) * 255.0;\n"
    "  float b = floor(d); d = (d - b) * 255.0;\n"
    "  gl_FragColor = vec4(a, b, floor(d), 255.0) / 255.0;\n"
    "}\n";
float probe_depth(float u, float v) {
    if (!g_ok) return -1.0f;
    const U depth = ssao::scene_depth_texture();
    if (!depth) return -1.0f;
    I fb = 0, prog = 0, vao = 0, vbo = 0, act = 0, tex = 0, vp[4] = {};
    gl.glGetIntegerv(0x8CA6, &fb);
    gl.glGetIntegerv(0x8B8D, &prog);
    gl.glGetIntegerv(0x85B5, &vao);
    gl.glGetIntegerv(0x8894, &vbo);
    gl.glGetIntegerv(0x84E0, &act);
    gl.glGetIntegerv(0x0BA2, vp);
    if (!g_prog_probe) {
        g_prog_probe = link_copy(kFsProbe);
        if (!g_prog_probe) return -1.0f;
        g_probe_uv = gl.glGetUniformLocation(g_prog_probe, "u_uv");
        g_probe_src = gl.glGetUniformLocation(g_prog_probe, "u_depth");
    }
    if (!g_vao) {
        U b = 0;
        gl.glGenBuffers(1, &b);
        gl.glGenVertexArraysOES(1, &g_vao);
        gl.glBindVertexArrayOES(g_vao);
        gl.glBindBuffer(0x8892, b);
        static const float tri[6] = {-1, -1, 3, -1, -1, 3};
        gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
        gl.glEnableVertexAttribArray(0);
        gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    }
    gl.glActiveTexture(0x84C0 + kUnitDepth);
    gl.glGetIntegerv(0x8069, &tex);
    if (!g_fb_probe) {
        gl.glGenTextures(1, &g_tex_probe);
        gl.glBindTexture(0x0DE1, g_tex_probe);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, 1, 1, 0, 0x1908, 0x1401, nullptr);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glGenFramebuffers(1, &g_fb_probe);
        gl.glBindFramebuffer(0x8D40, g_fb_probe);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_tex_probe, 0);
    }
    const U caps[5] = {0x0BE2, 0x0B71, 0x0B90, 0x0B44, 0x0C11};
    bool was[5];
    for (int i = 0; i < 5; ++i) {
        was[i] = gl.glIsEnabled(caps[i]) != 0;
        gl.glDisable(caps[i]);
    }
    uint8_t cmask[4], dmask = 0;
    gl.glGetBooleanv(0x0C23, cmask);
    gl.glGetBooleanv(0x0B72, &dmask);
    gl.glColorMask(1, 1, 1, 1);
    gl.glDepthMask(0);
    gl.glBindFramebuffer(0x8D40, g_fb_probe);
    gl.glViewport(0, 0, 1, 1);
    gl.glBindVertexArrayOES(g_vao);
    gl.glUseProgram(g_prog_probe);
    gl.glBindTexture(0x0DE1, depth);
    gl.glUniform1i(g_probe_src, (I)kUnitDepth);
    gl.glUniform2f(g_probe_uv, u, v);
    gl.glDrawArrays(4, 0, 3);
    uint8_t px[4] = {};
    gl.glReadPixels(0, 0, 1, 1, 0x1908, 0x1401, px);
    gl.glBindTexture(0x0DE1, (U)tex);
    gl.glActiveTexture((U)act);
    gl.glBindVertexArrayOES((U)vao);
    gl.glBindBuffer(0x8892, (U)vbo);
    gl.glUseProgram((U)prog);
    gl.glBindFramebuffer(0x8D40, (U)fb);
    gl.glViewport(vp[0], vp[1], vp[2], vp[3]);
    gl.glColorMask(cmask[0], cmask[1], cmask[2], cmask[3]);
    gl.glDepthMask(dmask);
    for (int i = 0; i < 5; ++i)
        if (was[i]) gl.glEnable(caps[i]);
    return (px[0] + px[1] / 255.0f + px[2] / 65025.0f) / 255.0f;
}

}  // namespace pcwater
}  // namespace guest
