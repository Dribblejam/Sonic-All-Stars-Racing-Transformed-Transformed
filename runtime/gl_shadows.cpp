// Host-side real-time sun shadows, prototype (see gl_shadows.h).
//
// Matrices: the game's shaders compute clip = (pos * M) * dmr_BufferFlip with M uploaded as 16 floats; in ordinary
// column-vector maths that is clip = S * pos where S is the 16 floats read as a ROW-major matrix. Everything here
// uses that S form (row-major float[16], v' = S * v), so products and inverses are the usual ones, and our own
// shaders use `v * u_m` with the same upload so they match.
#include "prog_map.h"
#include "gl_shadows.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <cctype>
#include "obb_overlay.h"
#include <strings.h>
#include <map>
#include <regex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "gl_bridge.h"
#include "gl_ssao.h"
#include "gl_pcwater.h"
namespace guest { int dark_points(float out[4][2]); bool gl_gi_scene_draw(); }  // gles_host ([darkchk]; the PC GI world)
namespace guest { bool gl_kart_caster(); bool gl_zone_no_sun(); }  // gles_host (karts-only shadows)
namespace guest { bool gl_tap_point(float& x, float& y); }  // gles_host: the tap checker's finger (from the left / top)
#include "gl_fps.h"
#include "gl_state.h"
#include "host_config.h"
#include "imports_internal.h"
#include "guest_memory.h"

#if defined(_WIN32) && !defined(_WIN64)
#define SHD_CALL __stdcall
#else
#define SHD_CALL
#endif

namespace guest {
bool png_write_rgba(const std::string& path, const uint8_t* rgba, int w, int h);  // png_write.cpp
extern GuestMemory* g_threads_mem;  // guest_threads.cpp (CPU-position casters: the copied range must be guest memory)
namespace shadows {
namespace {

typedef uint32_t U;
typedef int32_t I;
typedef std::array<float, 16> M4;

#define SHD_FUNCS(X)                                                     \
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
    X(void, glClear, (U))                                                \
    X(void, glClearColor, (float, float, float, float))                  \
    X(void, glClearDepthf, (float))                                      \
    X(void, glColorMask, (uint8_t, uint8_t, uint8_t, uint8_t))           \
    X(void, glCompileShader, (U))                                        \
    X(U, glCreateProgram, ())                                            \
    X(U, glCreateShader, (U))                                            \
    X(void, glDepthFunc, (U))                                            \
    X(void, glDepthMask, (uint8_t))                                      \
    X(void, glDisable, (U))                                              \
    X(void, glDisableVertexAttribArray, (U))                             \
    X(void, glDrawArrays, (U, I, I))                                     \
    X(void, glDrawElements, (U, I, U, const void*))                      \
    X(void, glEnable, (U))                                               \
    X(void, glEnableVertexAttribArray, (U))                              \
    X(void, glFinish, ())                                                \
    X(void, glFramebufferTexture2D, (U, U, U, U, I))                     \
    X(void, glGenBuffers, (I, U*))                                       \
    X(void, glDeleteBuffers, (I, const U*))                              \
    X(void, glGenFramebuffers, (I, U*))                                  \
    X(void, glGenTextures, (I, U*))                                      \
    X(void, glGetAttachedShaders, (U, I, I*, U*))                        \
    X(I, glGetAttribLocation, (U, const char*))                          \
    X(void, glGetFloatv, (U, float*))                                    \
    X(void, glGetIntegerv, (U, I*))                                      \
    X(void, glGetProgramInfoLog, (U, I, I*, char*))                      \
    X(void, glGetProgramiv, (U, U, I*))                                  \
    X(void, glGetShaderInfoLog, (U, I, I*, char*))                       \
    X(void, glGetShaderSource, (U, I, I*, char*))                        \
    X(void, glGetShaderiv, (U, U, I*))                                   \
    X(const uint8_t*, glGetString, (U))                                  \
    X(void, glReadPixels, (I, I, I, I, U, U, void*))                     \
    X(void, glBlendEquation, (U))                                        \
    X(void, glBlendColor, (float, float, float, float))                  \
    X(void, glCopyTexSubImage2D, (U, I, I, I, I, I, I, I))               \
    X(I, glGetUniformLocation, (U, const char*))                         \
    X(void, glGetVertexAttribPointerv, (U, U, void**))                   \
    X(void, glGetVertexAttribiv, (U, U, I*))                             \
    X(void, glGetUniformfv, (U, I, float*))                              \
    X(void, glGetUniformiv, (U, I, I*))                                  \
    X(void, glLinkProgram, (U))                                          \
    X(void, glPolygonOffset, (float, float))                             \
    X(void, glShaderSource, (U, I, const char* const*, const I*))        \
    X(void, glTexImage2D, (U, I, I, I, I, I, U, U, const void*))         \
    X(void, glTexParameteri, (U, U, I))                                  \
    X(void, glUniform1i, (I, I))                                         \
    X(void, glUniform1f, (I, float))                                     \
    X(void, glUniform2fv, (I, I, const float*))                          \
    X(void, glUniform4fv, (I, I, const float*))                          \
    X(void, glVertexAttrib4f, (U, float, float, float, float))           \
    X(void, glUniformMatrix4fv, (I, I, uint8_t, const float*))           \
    X(void, glUseProgram, (U))                                           \
    X(void, glVertexAttribPointer, (U, I, U, uint8_t, I, const void*))   \
    X(void, glViewport, (I, I, I, I))                                    \
    X(void, glGenVertexArraysOES, (I, U*))                               \
    X(void, glBindVertexArrayOES, (U))

struct Gl {
#define DECL(ret, name, args) ret(SHD_CALL* name) args = nullptr;
    SHD_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false, g_failed = false, g_on = false;
bool g_mark = false;  // lightmapped shaders patched / other opaque draws write alpha 0 (baked shadows or motion blur)
// Baked shadows (lightmaps). The game's level shaders compute colour = albedo * lightmap * 2, and the lightmaps have
// the track's sun shadows baked in, so real-time shadows would darken those areas twice (device: caves got darker).
// Lightmapped shaders are patched to also write their lightmap sample into the scene's alpha (0.02 + 0.98 * max
// channel; 0 = no lightmap, forced for other opaque draws); gl_ssao.cpp's half-resolution effects pass reads the
// scene texture and combines the baked and real-time shadows (no framebuffer fetch on ANGLE Metal: not requestable).
bool g_baked = false;
uint64_t g_castchk_frame = 0;  // [castchk]: a frame asked for (castchk_request)
// Skies of Arcadia (owner, 2026-12-21, tap 2418: "a shadow that pops in near the start"): its pirate ships sail ~0.3 units a frame all race. Out of
// view and out of the cascades' reach a ship's entry stood still; back in view the ship was > kMatchDistBig away, became a second entry, and the
// first cast its shadow where no ship was (the tapped pixel: caster z -978, the ship drawn at -864). There a steady ship's entry is advanced every
// frame it is unseen and matched again within a quarter of the way it went (sailing_entry)
bool g_sail_track = false;
// tracks whose moving scene casters are ships: a straight, level course, so a caster out of view may be carried on for as long as its shadow can
// land. Everywhere else kCarryFrames at most (owner, 2026-12-24, OutRun Bay: "random shadows appear behind me on the road": taps 8957 / 8962 = the
// microlight aircraft, which circles: carried on straight for ~880 frames from its flight path's frame 725 it came down on the road by the kart)
bool g_ship_track = false;
bool g_ab_casters = false;  // set_track: AfterBurner - casters kept by their reach, not their index count (draw_maps)
bool g_env_static = false;  // set_track: Dragon Canyon - its environment bake's pieces kept as static scenery out of view
void* (*g_get_proc)(const char*) = nullptr;

// ---- matrices (row-major, v' = S * v) ----
M4 mul(const M4& a, const M4& b) {
    M4 r{};
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 4; ++j) {
            float s = 0;
            for (int k = 0; k < 4; ++k) s += a[i * 4 + k] * b[k * 4 + j];
            r[i * 4 + j] = s;
        }
    return r;
}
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
std::array<float, 4> xform(const M4& m, float x, float y, float z, float w) {
    std::array<float, 4> r;
    for (int i = 0; i < 4; ++i) r[i] = m[i * 4] * x + m[i * 4 + 1] * y + m[i * 4 + 2] * z + m[i * 4 + 3] * w;
    return r;
}

// ---- per program ----
struct Prog {
    I pos = -1, world = -1, wvp = -1, vp = -1, flip = -1;
    bool discard = false;
    bool kart_shadow = false;  // the game's projected kart shadow (carshadowshader: samples sShadowTexture)
    bool lightmapped = false;  // patched by patch_fragment_source: writes its lightmap sample to alpha
    bool em = false;           // its emissive wrap (saart_em): saart_opaque 2 = a moving object's glow
    I tag_loc = -1;            // its saart_opaque uniform: 1 = write the tag (unblended scene draw before the effects)
    I otag_loc = -1;           // saart_otag (gles_host patch_kart_lights_fs bsun): the object tag it writes when its sun is off
    float otag_val = -1.0f;
    I cadd = -1;               // gColourAdd (not lightmapped): a draw whose added colour is a glow is tagged emissive
    I cmul = -1;               // gColourMul (for that draw's alpha: see alpha_begin)
    // alpha-tested (foliage: discard when albedo alpha < gAlphaRef): cast through the alpha-test depth program
    bool alpha_test = false;
    I uv = -1, albedo = -1, alpha_ref = -1, tam_u = -1, tam_v = -1;
    I wave[4] = {-1, -1, -1, -1}, yamp = -1, camtime = -1, sw_attr = -1;  // the game's foliage sway (kVsAlpha)
    int tag_val = -1;
    float world_rows[12] = {};
    bool have_world = false;
    M4 wvp_m{}, vp_m{};
    bool have_wvp = false, have_vp = false;
};
NameMap<Prog> g_progs;
U g_cur_prog = 0, g_cur_fb = 0;
float g_flip[4] = {1, 1, 1, 1};  // dmr_BufferFlip of the scene draws

// ---- captured draws of this frame ----
struct Draw {
    U mode, index_type, vbo, ibo, atype;
    I count, first_or_offset, size, stride;
    uint8_t norm;
    intptr_t aoff;
    M4 obj;           // object -> world (S form), or object -> camera clip when wvp
    bool wvp;         // obj is g_worldViewProj: world = inverse(frame VP) * obj
    bool dyn;         // drawn without a lightmap (karts, characters, props): also casts onto lightmapped surfaces
    bool client = false;  // positions copied from CPU memory this frame (g_client_vbo): never cached
    uint32_t model = 0;   // the model hash (overrides cmd_render_segment), 0 if not known
    // alpha-tested casters: texture-coordinate attribute, albedo texture, alpha reference, texture animation rows
    bool alpha;
    U uvbo, utype;
    I usize, ustride;
    uint8_t unorm;
    intptr_t uoff;
    U tex;
    float aref, tam[8];
    bool sway = false;  // the game's foliage sway, replayed in the shadow pass (kVsAlpha)
    float wave[16] = {}, yamp = 0, time = 0;
    U swbo = 0, swtype = 0;
    I swsize = 0, swstride = 0;
    uint8_t swnorm = 0;
    intptr_t swoff = 0;
    mutable uint64_t st_at = 0, stk = 0;  // draw_maps' pass (g_st_pass) that worked out st / stk for this caster
    mutable bool st = false;              // a static caster in that pass; stk: its key in the static set
    mutable uint64_t gkc = 0, fkc = 0, fk_at = 0;  // geo_key (gk_ok) and fixed_key (made in frame fk_at: the transform may be carried on later)
    mutable bool gk_ok = false;
};
uint64_t g_st_pass = 0;
std::vector<Draw> g_draws;
std::vector<Draw> g_shc_draws;
struct ShadeBox { const char* track; float mn[3], mx[3]; };
const ShadeBox kShadeBoxes[] = {{"classic_d", {-609.0f, -100.0f, 257.0f}, {-275.0f, 216.0f, 617.0f}},
                                // (Temple Trouble's whirlpool tunnel - owner, 2026-12-19: "do shade box for whirlpool area": the PC's whirlpool lamps
                                // x -30..32, y -126..-72, z -711..-384 and the taps' cameras (15 -126 -466, -2 -100 -547), with a margin)
                                // (widened the same day - owner: "the whirlpool now seems to have a square lit patch": the vortex turns about
                                // x 3, z -400 (taps 2887 / 2976, the water's gWorld), on the old box's edge; the whirlpool taps' cameras back to z
                                // -311, the entrance torches at -230; the gold arches (z -154) stay outside)
                                {"monkeyball", {-150.0f, -200.0f, -760.0f}, {150.0f, -30.0f, -220.0f}}};
std::vector<std::array<float, 6>> g_shc_boxes;  // closed shadow-only boxes (8 corners): min xyz, max xyz (sun_box_at)
std::mutex g_shc_box_mu;
std::vector<U> g_shc_bufs;

// Casters out of view. The game only draws what the camera sees, so a pillar or cliff stops casting the moment it
// leaves the view (device: shadows vanished as the kart passed their casters). Casters are followed from frame to
// frame: a draw is matched to the entry of the same geometry whose position is nearest (within kMatchDist), so each
// instance keeps one entry even while it moves. An entry seen in kMinSeen frames that moves slower than kSlowSpeed
// keeps casting with its last matrix for kKeepFrames frames after it was last drawn; its buffers being changed or
// deleted drops it. Slow movers count: Skies of Arcadia's ships bob in place, so a matrix-exact memory never kept
// them, and a ship's shadow vanished as the game stopped drawing it (owner, 2026-10-23). Karts are too fast.
// (30 frames at first; 3 since 2026-10-31: with the run-time sun there is no baked shadow under a lost one, and rocks
// seen for under half a second around a bend lost their shadows as the kart passed them - Dragon Canyon, owner. The
// speed test keeps karts out; 3 frames are enough to measure it.)
constexpr uint32_t kMinSeen = 3;
// Kept while the caster is near the camera, not for a time: Shibuya Downtown's lattice roof over the grid is seen only
// by the intro fly-by camera, and 3 s (the old rule) dropped it during the countdown: its shadow on the grid vanished
// at the start (owner, 2026-10-28; a rule by camera travel since last drawn dropped it at once: the fly-by sees it from
// afar). An entry goes once its position is kKeepDist from the camera, or kKeepFrames after it was last drawn.
constexpr float kKeepDist = 200.0f;     // world units (the near cascade reaches ~80 ahead; large casters' origins sit off-centre)
// the travel rule's distance, and how many out-of-view casters at most per frame (owner, 2026-11-01: races stuttered
// after the travel rule came in - 300-900 cached casters drawn into the maps every frame, up to 1401 kept; the most
// recently seen first)
constexpr float kKeepTravel = 100.0f;
constexpr size_t kMaxCachedDrawn = 600, kMaxCachedDrawnWarm = 300;  // cool 400 -> 600 (owner's Shinobi recording, 2026-11-08: 440-481 wanted at nominal heat)  // warm 150 -> 300 (owner, 2026-11-07: Shibuya's city draws 500-600
                                                                      // casters; at 150 its buildings' shadows popped as blocks left the view)  // the second while the phone is warm (fps::heat_step)
// ... or while the camera is within kKeepDist of where it last drew the caster (owner, 2026-10-31: Dragon Canyon's
// rocks lost their shadows as the kart passed them): the track's own meshes are in world coordinates with an identity
// transform, so their "position" is the world origin - 314 units from the camera in capture 5320 - and the origin rule
// alone dropped every one of them the moment it left the view (the travel rule alone failed Shibuya's fly-by, above).
constexpr uint64_t kKeepFrames = 3600;  // 60 s at 60 fps
constexpr size_t kMaxCached = 4000;
constexpr float kMatchDist = 3.0f;     // world units per frame
// (large meshes (1000+ indices) - owner, 2026-12-09, AfterBurner: the second ship's tower, sailing ~4.7 units a frame, was a new
// entry at every sighting ('[oov] ... seen too few frames (seen 1)'), so its shadow on the carrier's deck popped out as it left
// the view; the big meshes are not repeated a few units apart)
// a caster carried on for as long as its shadow can land (g_ship_track): not AfterBurner's aircraft, which turn (owner, 2026-12-27: a
// helicopter's shadow with still blades on the start carrier after the second flight: the helicopter had last been drawn 1880 frames before,
// its shadow alone still going straight on, 5 - 8 units over the deck, none in the sky; as OutRun Bay's microlight, 2026-12-24)
constexpr uint32_t kFlyingHelicopter = 0x38b9971cu;
constexpr float kMatchDistBig = 8.0f;
// moving casters carried on at their measured velocity once out of view, this long (frames) - their shadow slides on, no pop
constexpr uint64_t kCarryFrames = 120;
constexpr float kBrakeLightMark = 0.2f;  // (gColourAdd.w of the PC racers' brakelights_* materials: tools/saartplus_build.py BRAKE_LIGHT_GLOW)
constexpr float kCarryInView = 3.0f;  // (no carry while its place is this far inside every view plane)
// ... and as long as its shadow can reach a cascade once it has moved steadily (same velocity within 10%) for kSteadyMatches
// matches (owner, 2026-12-09, app 013151: the ship's tower still popped - its parts, 0.3 - 0.9 units a frame, out of view 132 - 291
// frames). Karts and items turn, so they rarely qualify; their carry stays kCarryFrames.
constexpr uint32_t kSteadyMatches = 20;  // (60 first; app 021941: a ship part seen 51 frames, then dropped - the last patch popping)
constexpr float kSlowSpeed = 0.2f;     // world units per frame (12 per second; karts race at ~50)
struct Cached {
    Draw d;
    uint64_t geo = 0, last = 0;
    uint32_t seen = 0;
    float speed = 0;  // recent movement per frame (decaying maximum)
    float seen_at[3] = {0, 0, 0};  // where the game last drew it (sailing_entry: d.obj is carried on meanwhile)
    float vel[3] = {0, 0, 0};  // movement per frame at the last match (a sailing ship: its shadow carried on out of view)
    uint32_t moves = 0;        // matches that measured a movement
    uint32_t steady = 0;       // consecutive matches with the same velocity (a ship: carried on as long as its shadow can land)
    float cam[3] = {0, 0, 0};  // the camera position when last drawn
    bool kept = false;  // in the shadow maps last frame (the out-of-view cap keeps these first)
    // a static track mesh (world_mesh) as one entry: the index ranges the game has drawn of it, merged (uni)
    bool uni = false;
    std::vector<Draw> ranges;
    // first seen while the race warmed up, static and lightmapped (a placed building: Samba Studios' hangar roofs and walls are
    // objects, not world meshes - owner, 2026-11-25: the warm-up brought the first hangar's pop back): kept all race like the
    // world meshes on kKeepWorldTracks
    bool warm = false;
};
// (the helicopter, the three enemy helicopters, the two jets and the two cargo planes: carried up to 2509 frames in a 90 s drive; its hovercraft and
// ships as before)
bool long_carry(const Cached& e) {
    if (!g_ship_track) return false;
    for (uint32_t k : {kFlyingHelicopter, 0xec92bfdbu, 0x5090bfdeu, 0x24ae978du, 0x93676164u, 0xbe06089au, 0xf21a5d63u, 0x461a7c8du})
        if (e.d.model == k) return false;
    return true;
}
bool sailing_entry(const Cached& e) {
    return g_sail_track && !e.uni && e.moves >= 2 && e.steady >= kSteadyMatches && e.speed >= kSlowSpeed && guest::gl_gi_models_known() &&
           guest::gl_gi_scene_model(e.d.model);
}
// Static track meshes, one entry each (owner, 2026-11-08: heavy shadow flicker again with the phone warm). The game draws a
// world mesh in index ranges that change from frame to frame; cached per range, the entries flooded the warm cap (300) and
// the trims dropped ~75 shadows at once, again and again. Now each mesh (its buffers and layout, not the range) is one
// entry holding every range seen, overlapping or adjacent triangle-list ranges merged (gaps are never filled: another
// part of the buffer may use another layout), and the whole set is drawn each frame the mesh is in use.
std::unordered_map<uint64_t, uint64_t> g_uni;  // mesh key -> cache id
uint64_t mesh_key(const Draw& d);
void add_range(std::vector<Draw>& rs, const Draw& d) {
    const uint32_t isz = d.index_type == 0x1405 ? 4 : d.index_type == 0x1403 ? 2 : 1;
    uint64_t s = (uint32_t)d.first_or_offset, e = s + (uint64_t)(uint32_t)d.count * isz;
    for (const Draw& r : rs) {
        const uint64_t rs0 = (uint32_t)r.first_or_offset, re0 = rs0 + (uint64_t)(uint32_t)r.count * isz;
        if (rs0 <= s && e <= re0) return;  // already covered
    }
    if (d.mode == 4) {  // triangle lists: merge with every overlapping or adjacent range
        for (size_t i = 0; i < rs.size();) {
            const uint64_t rs0 = (uint32_t)rs[i].first_or_offset, re0 = rs0 + (uint64_t)(uint32_t)rs[i].count * isz;
            if (rs0 <= e && s <= re0) {
                s = std::min(s, rs0), e = std::max(e, re0);
                rs[i] = rs.back();
                rs.pop_back();
            } else {
                ++i;
            }
        }
    }
    Draw n = d;
    n.first_or_offset = (I)s;
    n.count = (I)((e - s) / isz);
    n.gk_ok = false;  // (another range: another key)
    rs.push_back(n);
}
uint64_t g_cache_next = 1;
std::unordered_map<uint64_t, Cached> g_cache;
// g_cache's placed objects (not the track meshes, whose keys no draw looks up) in its own order, noted by draw_maps' sweep for the next frame's
// matching (2026-12-25: three walks over 2000 - 4000 entries a frame were most of the pass); wrong once an entry goes in between
struct CacheRef { uint64_t geo, id; Cached* e; };
std::vector<CacheRef> g_cache_list;
bool g_cache_list_ok = false;
// Hash sets / maps rebuilt every frame, flat (2026-12-22, owner: "do 1" - Ocean View: ~12 % of the render thread in the casters' bookkeeping, node
// allocations by the thousand): open addressing, cleared by a generation number, the storage kept
struct FlatMap {
    std::vector<uint64_t> k;
    std::vector<uint32_t> gen, v;
    uint32_t now = 1;
    size_t n = 0;
    void clear() {
        n = 0;
        if (++now == 0) std::fill(gen.begin(), gen.end(), 0u), now = 1;
    }
    size_t slot(uint64_t key) const {
        const size_t m = k.size() - 1;
        size_t i = (size_t)((key * 0x9E3779B97F4A7C15ull) >> 32) & m;
        while (gen[i] == now && k[i] != key) i = (i + 1) & m;
        return i;
    }
    uint32_t* find(uint64_t key) {
        if (!n) return nullptr;
        const size_t i = slot(key);
        return gen[i] == now ? &v[i] : nullptr;
    }
    uint32_t& at(uint64_t key, bool& fresh) {  // (0 when new)
        if ((n + 1) * 2 > k.size()) {
            FlatMap b;
            const size_t cap = std::max<size_t>(256, k.size() * 2);
            b.k.assign(cap, 0), b.gen.assign(cap, 0), b.v.assign(cap, 0);
            for (size_t i = 0; i < k.size(); ++i)
                if (gen[i] == now) { const size_t j = b.slot(k[i]); b.k[j] = k[i], b.v[j] = v[i], b.gen[j] = b.now, ++b.n; }
            *this = std::move(b);
        }
        const size_t i = slot(key);
        fresh = gen[i] != now;
        if (fresh) k[i] = key, v[i] = 0, gen[i] = now, ++n;
        return v[i];
    }
};
struct FlatSet {
    FlatMap m;
    void clear() { m.clear(); }
    bool insert(uint64_t key) { bool f; uint32_t& v = m.at(key, f); const bool added = f || !v; v = 1; return added; }
    size_t count(uint64_t key) { const uint32_t* v = m.find(key); return v && *v ? 1 : 0; }
    void erase(uint64_t key) { if (uint32_t* v = m.find(key)) *v = 0; }
};
// GL buffer names marked this frame: a stamp by the name (2026-12-24: the hashed set refilled with every remembered caster's buffers was 2.4 % of the drawing thread)
struct BufferSet {
    std::vector<uint32_t> at;
    uint32_t now = 1;
    FlatSet big;  // (names of 262144 and more: never seen)
    static constexpr uint32_t kMax = 1u << 18;
    void clear() {
        big.clear();
        if (++now == 0) std::fill(at.begin(), at.end(), 0u), now = 1;
    }
    void insert(uint32_t id) {
        if (id >= kMax) { big.insert(id); return; }
        if (id >= at.size()) at.resize((size_t)id + 1024, 0);
        at[id] = now;
    }
    size_t count(uint32_t id) { return id >= kMax ? big.count(id) : id < at.size() && at[id] == now; }
    void erase(uint32_t id) {
        if (id >= kMax) big.erase(id);
        else if (id < at.size()) at[id] = 0;
    }
};
BufferSet g_cache_buffers;  // buffers the cache uses (rebuilt each frame): quick test in buffer_changed
uint64_t g_cache_frame = 0;
uint64_t g_cached_drawn = 0;  // last frame's out-of-view casters (log)
uint64_t mix64(uint64_t h, uint64_t v) { h ^= v + 0x9e3779b97f4a7c15ull + (h << 6) + (h >> 2); return h; }
uint64_t mesh_key(const Draw& d) {  // geo_key without the range
    uint64_t h = 0x9E3779B97F4A7C15ull;
    for (uint64_t v : {(uint64_t)d.vbo, (uint64_t)d.ibo, (uint64_t)d.mode, (uint64_t)d.index_type, (uint64_t)d.atype,
                       (uint64_t)(uint32_t)d.size, (uint64_t)(uint32_t)d.stride, (uint64_t)d.aoff, (uint64_t)d.alpha, (uint64_t)d.tex,
                       (uint64_t)d.uvbo, (uint64_t)d.utype, (uint64_t)(uint32_t)d.usize, (uint64_t)(uint32_t)d.ustride, (uint64_t)d.uoff})
        h = mix64(h, v);
    uint32_t ref;
    std::memcpy(&ref, &d.aref, 4);
    return mix64(h, ref);
}
uint64_t geo_key(const Draw& d) {
    if (d.gk_ok) return d.gkc;
    uint64_t h = 1469598103934665603ull;
    for (uint64_t v : {(uint64_t)d.vbo, (uint64_t)d.ibo, (uint64_t)d.mode, (uint64_t)d.index_type, (uint64_t)d.atype,
                       (uint64_t)(uint32_t)d.count, (uint64_t)(uint32_t)d.first_or_offset, (uint64_t)(uint32_t)d.size,
                       (uint64_t)(uint32_t)d.stride, (uint64_t)d.aoff})
        h = mix64(h, v);
    d.gkc = h, d.gk_ok = true;
    return h;
}
#ifdef SH_CHECK
uint64_t g_shchk[8] = {};
#endif
void forget_buffer(U id) {
    g_cache_list_ok = false;
    for (auto it = g_cache.begin(); it != g_cache.end();)
        it = (it->second.d.vbo == id || it->second.d.ibo == id || (it->second.d.alpha && it->second.d.uvbo == id))
                 ? g_cache.erase(it) : std::next(it);
}

bool g_applied = false;
uint64_t g_frames = 0;
M4 g_far_light{};  // matrix the far cascade was last drawn with (it is redrawn every other frame)
bool g_far_valid = false;
// (checker, owner 2026-11-14: Joe Musashi casts no real-time shadow) what before_draw did with the last draw, for the
// capture lines (gles_host trace: '  caster: ...')
const char* g_caster = "not offered (draw without an index buffer)";
struct Stats { uint64_t captured = 0, no_matrix = 0, client = 0, discard = 0, alpha = 0, other = 0, kart_shadows = 0, copied = 0; } g_stats;
// CPU-skinned characters (owner, 2026-11-19: Amigo's hat casts no shadow on himself, "characters and karts don't cast shadows onto
// themselves in general"; capture 3545 - his body's 10 draws, prog 282: "client arrays (positions / indices)", never a caster: the
// game skins racers on the CPU and draws their positions from guest memory with the indices in a buffer). Their positions are
// copied into buffers of ours (a pool, reused every frame) up to the largest index of the bound index buffer (16-bit indices,
// learnt at upload: index_upload), for draws near the camera, within a byte budget per frame.
std::unordered_map<U, uint32_t> g_ibo_max;  // index buffer -> largest 16-bit index uploaded into it
std::unordered_map<U, std::vector<uint16_t>> g_ibo_data;  // ... and its indices
// The smallest / largest index a draw uses (count 16-bit indices from byte offset off of ibo); false when not known.
// (owner, 2026-11-25: Samba Studios' houses "no shadow in the distance but pops on next to me" - capture 10516: 143 draws a
// frame 'client arrays (far from the camera)'; the cache key and copy covered the vertices up to the whole index buffer's
// largest index, neighbouring scratch data that changes each frame, so a house's key never came back)
struct IboRange { uint64_t key = 0; uint32_t ver = 0, count = 0, lo = 0, hi = 0; };
std::unordered_map<U, uint32_t> g_ibo_ver;  // counted up at every upload: the ranges remembered below go with it
bool client_range(U ibo, uint32_t off, I count, uint32_t& lo, uint32_t& hi) {
    auto it = g_ibo_data.find(ibo);
    if (it == g_ibo_data.end() || off & 1 || count <= 0 || (size_t)off / 2 + (size_t)count > it->second.size()) return false;
    // (the same few ranges every frame - the game's shared quad indices: remembered, 2026-12-24)
    static std::vector<IboRange> memo(1024);
    const uint64_t key = (uint64_t)ibo << 32 | off;
    IboRange& m = memo[(size_t)((key * 0x9E3779B97F4A7C15ull ^ (uint64_t)count * 0xC2B2AE3D27D4EB4Full) >> 40) & 1023];
    const uint32_t ver = g_ibo_ver[ibo];
    if (m.key == key && m.count == (uint32_t)count && m.ver == ver) { lo = m.lo, hi = m.hi; return true; }
    const uint16_t* p = it->second.data() + off / 2;
    uint16_t a = 0xffff, b = 0;  // (16 bit: the compiler does 8 or more indices at a time)
    for (I i = 0; i < count; ++i) a = std::min(a, p[i]), b = std::max(b, p[i]);
    lo = a, hi = b;
    m = {key, ver, (uint32_t)count, lo, hi};
    return true;
}
uint64_t g_far_known = 0, g_far_new = 0;
// Checker (owner, 2026-11-25: "verify if shadows and objects are drawn outside of my camera's view (ie behind me)"): the game's
// scene draws and the shadow casters drawn, by where their origin lies against last frame's view frustum (a 20-unit sphere):
// in view / beside (outside a side plane) / behind (behind the near plane); track meshes (identity matrix) have no position.
uint64_t g_vis_draw[4] = {}, g_vis_cast[4] = {};
inline bool at_origin(const M4& o) { return std::fabs(o[3]) < 1e-3f && std::fabs(o[7]) < 1e-3f && std::fabs(o[11]) < 1e-3f; }  // (= world_mesh)
int view_class(const float* pos) {
    static float fr[5][4], eye[3];
    static uint64_t at = ~0ull;
    static bool ok = false;
    if (at != g_cache_frame) at = g_cache_frame, ok = gl_view_frustum(fr, eye);
    if (!ok) return 3;
    constexpr float r = 20.0f;
    if (fr[4][0] * pos[0] + fr[4][1] * pos[1] + fr[4][2] * pos[2] + fr[4][3] < -r) return 2;
    for (int i = 0; i < 4; ++i)
        if (fr[i][0] * pos[0] + fr[i][1] * pos[1] + fr[i][2] * pos[2] + fr[i][3] < -r) return 1;
    return 0;
}  // checker: far CPU-array draws left out whose contents were seen before / new
// a point well inside last frame's view (every frustum plane at least `margin` in front)
bool in_view_strict(const float* pos, float margin) {
    static float fr[5][4], eye[3];
    static uint64_t at = ~0ull;
    static bool ok = false;
    if (at != g_cache_frame) at = g_cache_frame, ok = gl_view_frustum(fr, eye);
    if (!ok) return false;
    for (int i = 0; i < 5; ++i)
        if (fr[i][0] * pos[0] + fr[i][1] * pos[1] + fr[i][2] * pos[2] + fr[i][3] < margin) return false;
    return true;
}
std::vector<U> g_client_vbo;
size_t g_client_used = 0, g_client_bytes = 0;
// Far copies decided once a frame, not draw by draw (owner, 2026-11-25: 1-2 Samba houses' shadows flickering again - log 205238:
// 'animated beyond 150: 29997 copied, 24616 left out': the budget ran out part-way through frames and which far draws missed it
// changed frame to frame). The frame's wanted copies (near + far) are summed; far copies are on while that last frame's total
// stayed under kFarOn of the budget, off once it went over kFarOff (between: unchanged).
size_t g_want_draws = 0, g_want_bytes = 0;
bool g_far_allow = true;
constexpr float kFarOn = 0.6f, kFarOff = 0.85f;
// (160 / 3 MB until 2026-11-25: with kClientFar the budget ran out part-way through frames, and which draws were left out changed
// frame to frame - owner: some houses' and Ocean View's squid's shadows flickering; log: 'animated beyond 150: 1764 copied, 950
// left out')
constexpr size_t kClientMaxDraws = 320, kClientMaxBytes = 6u << 20;
// ... and to kClientFar while under half the budget (owner, 2026-11-25: the wrestlers' shadows "still in visible range" at 150;
// the nearer draws keep the other half)
constexpr float kClientFar = 400.0f;
uint64_t g_client_far_copied = 0, g_client_far_skipped = 0;  // checker (600 frames)
constexpr float kClientNear = 150.0f;  // world units from last frame's camera (60 until 2026-11-25: the wrestlers' shadows popped on near; the draw / byte budget still caps it)
float g_last_cam[3] = {1e30f, 1e30f, 1e30f};
// The scene's shadow-only models (tools/saartplus_build.py track_shadowcasters_file, data/hd/saartplus/shadowcasters/<folder>.bin):
// the console's / PC's shadow pass draws them, the mobile engine never does (Samba Studios' moon set box, owner 2026-11-25).
// Read at set_track, uploaded at the next pass, cast as track meshes all race.
std::mutex g_shc_mu;
std::vector<uint8_t> g_shc_pending;
std::vector<uint8_t> g_dkc_pending;  // the track's dark cells ('DKC1'), waiting for the GL thread (g_shc_mu)
bool g_dkc_dirty = false;
std::atomic<bool> g_dkc_have{false};
bool g_shc_dirty = false;
// ... and CPU-array geometry that does not change (owner, 2026-11-24: Samba Studios' houses' shadows popping on "when they're
// right next to me"; capture 4990: the house walls drawn from guest memory, 'client arrays (far from the camera)' - cast only
// within kClientNear): kept in a buffer of ours, keyed by address and length, checked by 64 sampled words each draw; a
// match is drawn from it at any distance (and may be remembered off screen); a change marks it animated (racers skinned on the
// CPU), which stay on the per-frame copy near the camera. New copies within kStaticUploadBytes a frame; unused 600 frames: freed.
// (keyed by content - length + the sample sum - not address: the game writes these meshes into a shared scratch buffer each
// frame, different meshes at one address; 2026-11-24 log: every entry 'animated', none reused. Kept once the same contents
// come back in another frame - a CPU-skinned racer's new pose each frame never does)
struct StaticClient { U vbo = 0; uint32_t sum = 0, len = 0; uint64_t last = 0, first = 0; bool animated = false; };
std::unordered_map<uint64_t, StaticClient> g_static_client;
size_t g_static_bytes = 0, g_static_upload = 0;
uint64_t g_static_hits = 0, g_static_new = 0, g_static_anim = 0;
constexpr size_t kStaticUploadBytes = 2u << 20, kStaticMaxBytes = 96u << 20;
uint32_t client_sum(const uint8_t* p, size_t len) {
    uint32_t h = 0x811c9dc5u;
    const size_t n = len / 4;
    if (!n) return h;
    for (size_t i = 0; i < 64; ++i) {
        uint32_t w;
        std::memcpy(&w, p + 4 * ((i * n) / 64), 4);
        h = (h ^ w) * 0x01000193u;
    }
    return h;
}

// ---- the track's sun ----
// SeInstanceLightNode::OnUpdatedWorldMatrix (0x3c139c) copies the world matrix of the light flagged as the shadow
// caster ([node+0x160] bit 7) into the SeShadowManager singleton at +0xb0 and sets +0xf0 = 1. The Android build never
// reads it (its shadow code is stubbed), but it is the sun the console shadows were made with (analysis/shadows_realtime.md).
constexpr U kShadowManagerSingleton = 0x9d51dc;  // SeShadowManager::ms_pSE_RTTI_SINGLETON (guest)
float g_logged_sun[16] = {};

// Sun direction (from the sun) out of the light's world matrix, or false. Row vectors (pos * M): rows 0-2 are the
// light's axes, row 3 its position; the light shines along its Z axis, oriented downwards.
bool game_sun_dir(float dir[3]) {
    U sm = ld32(kShadowManagerSingleton);
    if (!sm || !ld32(sm + 0xf0)) {
        static bool logged = false;
        if (!logged) host_log(sm ? "[shadows] no track sun set yet: fixed direction\n" : "[shadows] no SeShadowManager: fixed direction\n");
        logged = true;
        return false;
    }
    float m[16];
    std::memcpy(m, g_guest_mem + sm + 0xb0, 64);
    const bool changed = std::memcmp(m, g_logged_sun, 64) != 0;
    float d[3] = {m[8], m[9], m[10]};
    float l = std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
    if (!(l > 1e-4f)) return false;
    for (float& v : d) v /= l;
    if (d[1] > 0) for (float& v : d) v = -v;
    const bool ok = d[1] <= -0.1f;  // (nearly) horizontal: not a usable sun
    if (changed) {
        std::memcpy(g_logged_sun, m, 64);
        char b[480];
        std::snprintf(b, sizeof b, "[shadows] track sun matrix: [%.3f %.3f %.3f %.3f] [%.3f %.3f %.3f %.3f] "
                                   "[%.3f %.3f %.3f %.3f] [%.3f %.3f %.3f %.3f] -> dir (%.3f %.3f %.3f)%s\n",
                      m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11], m[12], m[13], m[14], m[15],
                      d[0], d[1], d[2], ok ? "" : " unusable, fixed direction");
        host_log(b);
    }
    if (!ok) return false;
    std::memcpy(dir, d, sizeof d);
    return true;
}

// the direction the shadow maps were last drawn with (from the sun), for the run-time sun lighting
std::mutex g_sun_mu;
float g_sun_used[3] = {0.0f, -1.0f, 0.0f};
bool g_sun_known = false;
// Run-time sun lighting on this track (gles_host.cpp, owner 2026-10-31: the PC build lights its tracks this way):
// lightmapped pixels then carry their sun share in alpha instead of the lightmap sample (see MaskInputs::sunlit)
std::atomic<bool> g_sunlit{false};
std::atomic<bool> g_sunlit_full{false};
std::atomic<float> g_sunlit_kart{1.0f};
std::atomic<int> g_obj_tag{0};  // set_object_tag: alpha 0..2 / 255 for the next draw without a lightmap  // shadows on pixels without a lightmap (karts, characters) x this

// ---- our resources ----
U g_depth_prog = 0, g_vao = 0, g_quad_vbo = 0, g_map_tex[2] = {0, 0}, g_map_fb[2] = {0, 0};
// Map sizes by HostConfig::shadow_quality (owner, 2026-11-08: cut the cost / heat - the maps measured 8.5-12 ms of GPU
// time): 3 high 3072 / 2048 (2026-10-26: 2048 too blocky), 2 medium 2048 / 1536, 1 low 1536 / 1024; one level lower while
// the phone is warm (fps::heat_step). Resized in place (shadow_sizes in draw_maps).
I kMapSize = 2048;
// Lightmapped surfaces have the track's static shadows baked in: they take real-time shadows only from casters drawn
// without a lightmap (karts, characters, props), from a second pair of maps (same light matrices, lower resolution).
// With every caster, the roofs of interiors shadowed bright lightmapped floors (Burning Rangers nearly black, owner
// 2026-10-22), and the baked shadows divided out inside the shadow range left a visible edge where the range ended.
U g_dyn_tex[2] = {0, 0}, g_dyn_fb[2] = {0, 0}, g_alpha_prog = 0;
// The same unlit casters again with the FARTHEST depth per texel (depth test GEQUAL, cleared to 0): the AO/shadow
// pass ignores casters far above a receiver (interiors, gl_ssao.cpp shadow_reach), and with the nearest depth alone
// an object passing high overhead (Afterburner's jets) hid the kart's own shadow below it (owner, 2026-10-26).
U g_dynfar_tex[2] = {0, 0}, g_dynfar_fb[2] = {0, 0};
// Depth precision of every shadow map (owner, 2026-11-16: the shadow passes' cost is mostly fixed per map - a pass with ~1k
// triangles measured as dear as one with 35k - i.e. storing / loading the maps): 16-bit (UNSIGNED_SHORT -> DEPTH_COMPONENT16)
// halves that traffic and the lookups'. The box is 600 units deep along the sun: 16 bits resolve ~0.01 unit, below the
// lookup's bias (0.0005 = 0.3 unit). 32-bit (UNSIGNED_INT) again if a 16-bit map cannot be drawn into (logged).
U g_depth_type = 0x1403;
// Static-shadow cache (owner, 2026-11-16: 60 fps at a higher render scale without heat). The track's own meshes (world
// coordinates, identity transform - foliage included) are drawn into a second set of maps only when their cascade's box
// moves or the set of them changes; every frame those maps are copied into the live ones (glBlitFramebuffer, depth) and
// only the moving casters drawn over them. The boxes hold still and jump kHoldLead of their radius at a time (the
// cached maps stay valid while they hold), ahead along the view by kHoldAhead of it. At most one box jumps per frame unless
// the far one has fallen 1.5 x behind. HostConfig::shadow_cache (QUALITY: SHADOW CACHE).
U g_st_tex[6] = {}, g_st_fb[6] = {};  // 0-1 full, 2-3 unlit casters, 4-5 unlit farthest (as the live maps)
// The cache rebuilt in the background (owner, 2026-12-11: "still feeling it" - the 58 fps drops: a static redraw was 10-18 ms of draw calls in
// one frame, on 'box moved' and 'static set changed' alike): a rebuild snapshots the static casters and draws a quarter of them a frame into
// the back maps (g_st_tex2) with the new box's matrix, while the front maps and their box stay in use; the frame after the last quarter
// they swap (and the box moves). The live pass draws every static caster the front maps do not hold yet (g_front_keys), so nothing loses
// its shadow meanwhile. The first build, a sun change, a restart, a resize: at once, as before.
U g_st_tex2[6] = {}, g_st_fb2[6] = {};
constexpr bool kStBackground = true;
constexpr int kStSlices = 4;
bool g_st_valid[2] = {false, false}, g_st_failed = false;
uint64_t g_st_hash[2] = {0, 0}, g_st_frame[2] = {0, 0};
float g_st_dir[3] = {0, 0, 0};
I g_st_size = 0;
size_t g_st_count = 0;
int g_st_checked = 0;
BufferSet g_st_buffers;  // the static casters' buffers (rewritten = redraw; logged)
struct StBuild {
    bool active = false, moved = false, done = false;
    int slice = 0;
    float hold[3] = {0, 0, 0}, r = 0;
    M4 light{};
    uint64_t hash = 0;
    std::vector<Draw> snap;
    std::unordered_set<uint64_t> keys;
};
StBuild g_stb[2];
std::unordered_set<uint64_t> g_front_keys[2];  // the static casters the front maps hold
void st_build_abort() { for (StBuild& b : g_stb) b = StBuild{}; }
std::unordered_set<uint32_t> g_anim_buffers;  // buffers rewritten while in the static set (3+ times): animated, never static again
std::unordered_map<uint32_t, uint32_t> g_buf_rewrites;  // ... their rewrite counts
// (the fixed placed objects in the static set - fixed_object, below)
constexpr bool kFixedStatic = true;
constexpr uint64_t kFixedFrames = 90;
struct FixedSeen { uint64_t first = 0, last = 0; };
std::unordered_map<uint64_t, FixedSeen> g_fixed_seen;
// (sticky since 2026-12-11, app 010318 '[shadowcache] static set changed 231 / 250' of 600 frames: props joined and left the set as they came
// into and out of view, each change a full static redraw. Now: admitted in batches (at most every kFixedAdmit frames), kept while out of
// view (their shadow is still right), dropped only when one moves (the same geometry seen near it at another transform) or the game
// rewrites its buffers)
constexpr uint64_t kFixedAdmit = 120;
std::unordered_map<uint64_t, Draw> g_fixed_store;  // admitted: key -> its draw
uint64_t g_fixed_admit_frame = 0;
// geometry the game has been seen moving (an instance one frame at a transform 0.01 - 12 units from where it was the frame before) - never
// "fixed" again on this track, restarts included (owner, 2026-12-11, app 014648: "rolling stones still leave a static shadow behind when
// restarting": admitted while standing still in the countdown, they began rolling out of view, so no move was seen to drop them)
std::unordered_set<uint64_t> g_mobile_geo;
bool g_mobile_new = false;  // one added since the store was last swept of them
struct GeoPos { uint64_t k; float p[3]; bool sway; };
struct GeoMove { uint64_t frame = 0; uint32_t n = 0; };
std::unordered_map<uint64_t, GeoMove> g_geo_moves;  // a geometry's moves on consecutive frames (3 = moving geometry)
std::vector<GeoPos> g_geo_pos_last;  // geometry -> its instances' positions last frame
uint64_t g_geo_pos_frame = 0;
std::unordered_map<uint32_t, uint64_t> g_buf_written;  // buffer -> the last frame the game rewrote it (a CPU-animated mesh: never "fixed")
std::vector<U> g_st_rewritten;
float g_hold_c[2][3] = {}, g_hold_r[2] = {0, 0};
bool g_hold_ok[2] = {false, false};
// (far box 0.05 since 2026-11-25: Samba Studios' moon set, distant shadows popping in - a 0.15 jump of the 252 box is 38 units,
// about its 40-unit edge fade, so a band went from no shadow to full at once)
// (far 0.17, was 0.05 - 2026-12-04, performance: a moved box is centred kHoldAhead (0.12) radius ahead of the camera point, so the far
// box's 0.05 was exceeded again on the very next frame and it moved - its static casters redrawn - on every frame: '[shadowcache] far
// redrawn 600 / 600, box moved 600'. Now 0.05 past that lead, as the near box's 0.15)
// (0.3 / 0.3, and the held boxes centred nearer the camera (kHoldAheadK) - owner, 2026-12-11: "frequent drops to 58fps that i can feel
// prettyu prominently": '[shadowcache] ... redrawn near 90-189 / far 46-62 of 600 frames (box moved ...)', each static redraw 10-18 ms of
// draw calls in one frame ('[hitch] ... shadow maps 14-18'); the boxes followed a point 3/4 of the radius ahead, so turning moved them too)
constexpr float kHoldLeadC[2] = {0.3f, 0.3f}, kHoldAhead = 0.05f;
constexpr float kHoldAheadK[2] = {0.35f / 0.75f, 0.6f};  // x the cascades' own "ahead" for the held boxes' centre (cache on)
struct StCount { uint64_t redraw[2], first[2], moved[2], changed[2], deferred, sun, rewrites, frames; } g_stc{};
void(SHD_CALL* g_blit)(I, I, I, I, I, I, I, I, U, U) = nullptr;
U(SHD_CALL* g_get_error)() = nullptr;
I kDynSize = 1536;

const char* kVsDepth = R"(
attribute vec4 a_pos;
uniform mat4 u_m;
void main() { gl_Position = vec4(a_pos.xyz, 1.0) * u_m; }
)";
const char* kFsDepth = R"(
precision mediump float;
void main() { gl_FragColor = vec4(1.0); }
)";
// alpha-tested casters (foliage): the game's alpha test, uv through its texture animation rows (identity if none)
// ... swaying as the game sways them (owner, 2026-11-20: the PC Ocean View plants' shadows flickered - the leaves swayed on
// screen and stood still here, so they moved in and out of their own shadow): the sway of the game's foliage shaders, in world
// space - angle = (time + gWaveOffset) gWaveSpeed + world.xzxz gWaveFreq, s = sin(angle) gWaveAmp x sway weight (a_color1.x),
// xz += s.xy + s.zw, y += s.y s.z gYAmp.x; u_sw.x 0: none
const char* kVsAlpha = R"(
attribute vec4 a_pos;
attribute vec2 a_uv;
attribute vec4 a_sw;
uniform mat4 u_w, u_l;
uniform vec4 u_tu, u_tv;
uniform vec4 u_wa, u_wf, u_ws, u_wo;
uniform vec2 u_sw;  // on, time
uniform float u_ya;
uniform vec4 u_push;  // the sun's travel direction xyz, w units: the caster moved that far away from the sun (Dragon Canyon's leaves)
varying vec2 v_uv;
void main() {
    vec4 t = vec4(a_uv, 1.0, 1.0);
    v_uv = vec2(dot(t, u_tu), dot(t, u_tv));
    vec4 w = vec4(a_pos.xyz, 1.0) * u_w;
    if (u_sw.x > 0.5) {
        vec4 s = sin((u_sw.y + u_wo) * u_ws + w.xzxz * u_wf) * u_wa * a_sw.x;
        w.xz += s.xy + s.zw;
        w.y += s.y * s.z * u_ya;
    }
    w.xyz += u_push.xyz * u_push.w;
    gl_Position = vec4(w.xyz, 1.0) * u_l;
}
)";
const char* kFsAlpha = R"(
precision mediump float;
uniform sampler2D u_tex;
uniform float u_ref;
varying vec2 v_uv;
void main() { if (texture2D(u_tex, v_uv).a < u_ref) discard; gl_FragColor = vec4(1.0); }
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
        host_log(std::string("[shadows] shader failed to compile:\n") + log + "\n");
        return 0;
    }
    return s;
}
U link(const char* vs, const char* fs) {
    U v = compile(0x8B31, vs), f = compile(0x8B30, fs);
    if (!v || !f) return 0;
    U p = gl.glCreateProgram();
    gl.glAttachShader(p, v);
    gl.glAttachShader(p, f);
    gl.glBindAttribLocation(p, 0, "a_pos");
    gl.glBindAttribLocation(p, 1, "a_uv");
    gl.glBindAttribLocation(p, 2, "a_sw");
    gl.glLinkProgram(p);
    I ok = 0;
    gl.glGetProgramiv(p, 0x8B82, &ok);
    if (!ok) {
        char log[2048] = {0};
        gl.glGetProgramInfoLog(p, sizeof log, nullptr, log);
        host_log(std::string("[shadows] program failed to link:\n") + log + "\n");
        return 0;
    }
    return p;
}

U g_pre_depth = 0, g_pre_alpha = 0;  // prewarm(): linked during the loading screen
bool create_resources() {
    if (!host_config().shadow_depth16) g_depth_type = 0x1405;  // (A/B, owner 2026-11-16: shadows flickering on Graveyard Gig)
    g_depth_prog = g_pre_depth ? g_pre_depth : link(kVsDepth, kFsDepth);
    if (!g_depth_prog) return false;
    g_alpha_prog = g_pre_alpha ? g_pre_alpha : link(kVsAlpha, kFsAlpha);  // optional: without it alpha-tested draws do not cast
    if (!g_vao) gl.glGenVertexArraysOES(1, &g_vao);
    gl.glGenBuffers(1, &g_quad_vbo);
    gl.glBindBuffer(0x8892, g_quad_vbo);
    const float tri[6] = {-1, -1, 3, -1, -1, 3};
    gl.glBufferData(0x8892, sizeof tri, tri, 0x88E4);
    for (int c = 0; c < 6; ++c) {
        U& tex = c < 2 ? g_map_tex[c] : c < 4 ? g_dyn_tex[c - 2] : g_dynfar_tex[c - 4];
        U& fb = c < 2 ? g_map_fb[c] : c < 4 ? g_dyn_fb[c - 2] : g_dynfar_fb[c - 4];
        const I size = c < 2 ? kMapSize : kDynSize;
        gl.glGenTextures(1, &tex);
        gl.glBindTexture(0x0DE1, tex);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);  // NEAREST
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glTexImage2D(0x0DE1, 0, 0x1902, size, size, 0, 0x1902, g_depth_type, nullptr);  // DEPTH_COMPONENT, 16 / 32 bit
        gl.glGenFramebuffers(1, &fb);
        gl.glBindFramebuffer(0x8D40, fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, tex, 0);
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5 && g_depth_type == 0x1403 && c == 0) {
            host_log("[shadows] 16-bit shadow map not drawable: 32-bit\n");
            g_depth_type = 0x1405;
            gl.glTexImage2D(0x0DE1, 0, 0x1902, size, size, 0, 0x1902, g_depth_type, nullptr);
        }
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            host_log("[shadows] shadow map framebuffer incomplete\n");
            return false;
        }
    }
    char b[160];
    std::snprintf(b, sizeof b, "[shadows] resources: 2 cascades of %dx%d, unlit-caster maps %dx%d, %s depth, alpha-test program %s\n",
                  kMapSize, kMapSize, kDynSize, kDynSize, g_depth_type == 0x1403 ? "16-bit" : "32-bit", g_alpha_prog ? "ok" : "FAILED");
    host_log(b);
    return true;
}
bool st_resources() {  // the static-shadow cache's maps, made on first use (same sizes and format as the live ones); front and back
    for (int k = 0; k < 12; ++k) {
        const int c = k % 6;
        U& tex = k < 6 ? g_st_tex[c] : g_st_tex2[c];
        U& fbo = k < 6 ? g_st_fb[c] : g_st_fb2[c];
        if (fbo) continue;
        const I size = c < 2 ? kMapSize : kDynSize;
        gl.glGenTextures(1, &tex);
        gl.glBindTexture(0x0DE1, tex);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
        gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        gl.glTexImage2D(0x0DE1, 0, 0x1902, size, size, 0, 0x1902, g_depth_type, nullptr);
        gl.glGenFramebuffers(1, &fbo);
        gl.glBindFramebuffer(0x8D40, fbo);
        gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, tex, 0);
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) {
            host_log("[shadowcache] off: cache map framebuffer incomplete\n");
            return false;
        }
    }
    return true;
}

// ---- GL state the passes change ----
struct Saved {
    I fb, prog, vao, abuf, ebuf_unused, active, tex[4], vp[4], cmask[4];
    I blend, src_rgb, dst_rgb, src_a, dst_a, eq_rgb, eq_a;
    I depth_test, depth_mask, depth_func, cull, scissor, stencil, poly_offset;
    float offset_factor, offset_units, clear_depth;
};
void save(Saved& s) {
    gl.glGetIntegerv(0x8CA6, &s.fb);
    gl.glGetIntegerv(0x8B8D, &s.prog);
    gl.glGetIntegerv(0x85B5, &s.vao);
    gl.glGetIntegerv(0x8894, &s.abuf);
    gl.glGetIntegerv(0x84E0, &s.active);
    for (int u = 0; u < 4; ++u) {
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
    gl.glGetIntegerv(0x0B74, &s.depth_func);
    gl.glGetIntegerv(0x0B44, &s.cull);
    gl.glGetIntegerv(0x0C11, &s.scissor);
    gl.glGetIntegerv(0x0B90, &s.stencil);
    gl.glGetIntegerv(0x8037, &s.poly_offset);
    gl.glGetFloatv(0x8038, &s.offset_factor);
    gl.glGetFloatv(0x2A00, &s.offset_units);
    gl.glGetFloatv(0x0B73, &s.clear_depth);
}
void enable(U cap, I on) { on ? gl.glEnable(cap) : gl.glDisable(cap); }
void restore(const Saved& s) {
    for (int u = 0; u < 4; ++u) {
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
    gl.glDepthFunc((U)s.depth_func);
    enable(0x0B44, s.cull);
    enable(0x0C11, s.scissor);
    enable(0x0B90, s.stencil);
    enable(0x8037, s.poly_offset);
    gl.glPolygonOffset(s.offset_factor, s.offset_units);
    gl.glClearDepthf(s.clear_depth);
}

constexpr float kBoxUp = 1200.0f, kBoxDown = 300.0f;
// (per track, the box's reach towards the sun - owner, 2026-12-19, Temple Trouble: "It almost seems like all floating islands are not supposed
// to cast shadows onto the main course"; [castchk] taps 2958 / 3156 / 3318: the vegetation bake and a track-bake piece on the islands 388-443
// units up toward the sun. The PC's cascades take casters within a short reach above the covered area; its real occluders here sit 16-70 up
// (tunnel, colonnade roof, pyramid). Beyond the box's near plane a caster is clipped - writes no depth, casts nothing)
struct BoxUp { const char* track; float up; };
const BoxUp kBoxUpTracks[] = {{"monkeyball", 250.0f}};
float g_box_up = kBoxUp;
// world -> light clip: orthographic box of half-size r around centre c, looking along dir
M4 light_matrix(const float c[3], const float dir[3], float r) {
    float f[3] = {dir[0], dir[1], dir[2]};
    float up[3] = {0, 1, 0};
    if (std::fabs(f[1]) > 0.99f) up[0] = 1, up[1] = 0;
    float s[3] = {f[1] * up[2] - f[2] * up[1], f[2] * up[0] - f[0] * up[2], f[0] * up[1] - f[1] * up[0]};
    float sl = std::sqrt(s[0] * s[0] + s[1] * s[1] + s[2] * s[2]);
    for (float& v : s) v /= sl;
    float u[3] = {s[1] * f[2] - s[2] * f[1], s[2] * f[0] - s[0] * f[2], s[0] * f[1] - s[1] * f[0]};
    // light-space coordinates of the centre, snapped to whole shadow-map texels (no shimmering when the camera moves) - of
    // BOTH maps drawn with this matrix: the cascade (kMapSize) and the unlit-caster map (kDynSize) that lightmapped
    // surfaces take their shadows from. The step was the cascade's alone: on the 1536 unlit map (Medium) a 2048 texel is
    // 3/4 of one, so the track's shadows crawled as the camera moved (owner, 2026-11-16: "very shimmery not too far
    // ahead, sharper as I approach"). Step = 2r / gcd(sizes): 4 and 3 texels at Medium (512), 3 and 2 at High (1024).
    I g = kMapSize, h2 = kDynSize;
    while (h2) { const I t = g % h2; g = h2; h2 = t; }
    float texel = 2.0f * r / (float)(g > 0 ? g : kMapSize);
    float cs = s[0] * c[0] + s[1] * c[1] + s[2] * c[2], cu = u[0] * c[0] + u[1] * c[1] + u[2] * c[2];
    float cf = f[0] * c[0] + f[1] * c[1] + f[2] * c[2];
    cs = std::floor(cs / texel) * texel;
    cu = std::floor(cu / texel) * texel;
    // box depth along the light: kBoxUp towards the sun, kBoxDown away (600 centred until 2026-11-25: Samba Studios' first
    // hangar - a roof ~350 along the sun fell outside the far box once it was doubled (its centre 396 ahead, off the floor's
    // height when the camera pitches), and the carpet's shade filled in as the near box reached it; first seen 11-24 with the
    // track shadow mesh)
    const float depth = g_box_up + kBoxDown;
    cf -= 0.5f * (g_box_up - kBoxDown);  // (the box's middle, towards the sun)
    M4 m{};
    for (int i = 0; i < 3; ++i) {
        m[0 * 4 + i] = s[i] / r;
        m[1 * 4 + i] = u[i] / r;
        m[2 * 4 + i] = f[i] * (2.0f / depth);
    }
    m[0 * 4 + 3] = -cs / r;
    m[1 * 4 + 3] = -cu / r;
    m[2 * 4 + 3] = -cf * (2.0f / depth);
    m[3 * 4 + 3] = 1.0f;
    return m;
}

}  // namespace

void init(void* (*get_proc)(const char*)) {
    // loaded even with shadows off: the lightmap/alpha marking also serves the motion blur (gl_motionblur.cpp)
    if (!get_proc) return;
    g_on = host_config().shadows > 0 || host_config().sun_only;
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(SHD_CALL*) args>(get_proc(#name));            \
    if (!gl.name) all = false;
    SHD_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
    g_get_proc = get_proc;
    g_blit = reinterpret_cast<void(SHD_CALL*)(I, I, I, I, I, I, I, I, U, U)>(get_proc("glBlitFramebuffer"));
    if (!g_blit) g_blit = reinterpret_cast<void(SHD_CALL*)(I, I, I, I, I, I, I, I, U, U)>(get_proc("glBlitFramebufferANGLE"));
    g_get_error = reinterpret_cast<U(SHD_CALL*)()>(get_proc("glGetError"));
    if (g_on) host_log(g_ok ? host_config().shadows > 0 ? "[shadows] on (prototype)\n" : "[shadows] off: the run-time sun without shadow maps\n" : "[shadows] unavailable: missing GL entry points\n");
}

bool enabled() { return g_ok && g_on && !g_failed; }
// Burning Rangers is entirely indoors: no sun reaches it, and the sun shadows of its roofs only darkened its own
// lights' baked lighting on the karts (owner, 2026-10-23: shadows off on this track). (The run-time sun lighting turns these
// back on: set_sunlit.)
const char* const kNoShadowTracks[] = {"burningrangers"};
// Off even with the run-time sun lighting (owner, 2026-11-27: "disable real time shadows on Nights"; in kNoShadowTracks
// alone set_sunlit turned them back on: "Nights also still seemed to have active shadows")
const char* const kNoShadowTracksAlways[] = {""};
// ... Dream Valley: the karts / racers alone cast (owner, 2026-12-23: "Can you have shadows for karts only?"); its land and trees do not
const char* const kKartShadowTracks[] = {"nights", "allstarfinale"};
std::atomic<bool> g_karts_only{false};
bool g_track_off_always = false;
// The interior rule (gl_ssao.cpp shadow_reach: casters far above a receiver do not shadow it) only on the tracks with
// interiors the owner named (2026-10-25): Starlight's hall, Samba Studios' hangars (its level folder is classic_d,
// TRACK_RENAMES), Dragon Canyon's cave, Burning Rangers. Elsewhere it also ignored tall trees' canopies over the road
// (Seaside Hill palms lost their shadows, owner 2026-10-26) and passing jets (Afterburner).
// (owner, 2026-10-31: reverted - the rule also dropped tall outdoor objects' shadows; the indoor and cave sections
// become shadow-free zones instead, kShadowZones. Was: starlightcarnival, classic_d, panzerdragoon, burningrangers.)
const char* const kInteriorTracks[] = {""};
// Tracks with land far above the road (owner, 2026-11-02: Dream Valley, whose terrain curves up and over the course: the
// land overhead shaded all the ground in shadow range, whose end showed as a shadow drawing in): the same rule, at a
// reach that keeps trees and props, in world units along the sun.
struct TrackReach { const char* track; float reach; };
// Sunshine Tour (folder samba; owner, 2026-11-10: buildings, racers and props all in shade): the all-casters maps held a dome
// over the whole course (capture 3522: near cascade black edge to edge, a faceted dome in the far one), every object under it.
// Samba Studios (folder classic_d; owner, 2026-11-10: "check for the shade dome"): capture 4703's near cascade black edge to
// edge too - the studio roofs over the floor under the straight-down sun (kOverheadSunTracks), taking the hybrid sun share
// off everything below. 25: karts and props still cast; the roofs (the 12 of the old interior rule, 2026-10-25, was the
// hangars' setting before it went global and was reverted for outdoor tracks) do not.
// (Samba Studios' 25 removed, owner 2026-11-24: on the PC its studios are dark because the roofs shadow the sun -
// analysis/samba_lighting.md; the rule stopped exactly that)
// (Sunshine Tour's 60 removed, 2026-12-23: it also dropped the PC's own studio roofs, 80 - 95 over the road, now cast - the studios sunlit in strips, race
// st2; the domes of November are kept out by name instead, in the caster capture: the PC has no shadow copy of them)
const TrackReach kTrackReach[] = {{"", 0.0f}};  // (Dream Valley's 60 out 2026-12-23: its land no longer casts, and a plane flies higher than that)
// Tracks whose building geometry (world meshes) stays in the shadow maps for the whole race once drawn: a studio roof above /
// behind the camera is not drawn, so it would cast nothing and the sun would reach inside (Samba Studios, 2026-11-24)
const char* const kKeepWorldTracks[] = {"classic_d"};
// Far box scale per track (owner, 2026-11-25, recording 15-54-32 from 0:06: Samba Studios' moon floor under the studio roof lit
// beyond the far box, the shadow "shrinking" it as the box's edge swept forward; the box reached ~450 ahead, the set is
// ~800 across): radius and lead x this, the far map's texels spread over it.
struct FarScale { const char* track; float scale; };
// (+ Dragon Canyon 1.3 - owner, 2026-12-15: "Increase the shadow draw distance": shadows fade 240-320 units from the camera (gl_ssao u_sfade),
// the far box (252 -> ~330 radius) covering them so its edge does not pop inside the fade)
// (Samba Studios 2 -> 3 - owner, 2026-12-19: "shadows can still be seen drawing in from a distance when entering the studio": the far map's
// edge sweeping over the first studio's floor as the camera comes in; its roofs' shadows are large shapes, the coarser texels do not show)
// (Carrier Zone, 2027-01-01: shadows fade out 240 - 320 from the camera, but the box fell short of that before each jump: the carrier's
// hull and tower went from lit to shaded in one frame, about once a second)
const FarScale kFarScale[] = {{"classic_d", 3.0f}, {"monkeyball", 3.0f}, {"samba", 3.0f}, {"afterburner", 1.5f}};  // (Sunshine Tour: its studios ~480 across, the far box 252)
                                               // (+ Temple Trouble 2026-12-19: shadow popping under the bridge, tap 14745 outside both cascades)  // (Dragon Canyon: its own far box, see draw_maps)
std::atomic<float> g_far_scale{1.0f};
std::atomic<bool> g_keep_world{false};
std::atomic<float> g_track_reach{0.0f};
std::atomic<bool> g_track_full_reach{true};
std::atomic<bool> g_track_off{false};
// Tracks whose real-time shadows fall straight down instead of along the track's sun: Samba Studios (classic_d), lit
// by its studio ceiling lights (owner, 2026-10-27)
// (owner, 2026-11-13: Samba Studios' Wild West / canal buildings "unnaturally covered in shade" - with the sun straight down
// every wall under a roof edge or awning lay in shadow; the studios now take no sun at all (TRACK_ZONES indoor), so the
// track's own sun direction again)
const char* const kOverheadSunTracks[] = {"__none__"};
// Sun elevation per track, the compass direction kept (owner, 2026-11-19, PC screenshot of Ocean View: the palms' shadows reach
// past the middle of the road, ours stay near the wall - the track's sun is 49 degrees up (log: dir y -0.759), the PC's ~30-35;
// also Amigo's sombrero crown casting on its brim needs a slanted sun). Shadows and the run-time sun lighting alike.
struct SunElevation { const char* track; float degrees; };
// (Ocean View 30 was set, then withdrawn before install: the owner saw the loop-de-loop's shadow already matching the PC's
// with the track's own sun - the sun is right, the palms' short shadows have another cause)
const SunElevation kSunElevation[] = {{"__none__", 0.0f}};
std::atomic<bool> g_overhead_sun{false};
// tracks whose lightmaps already hold the foliage's shade: alpha-tested casters do not cast onto lightmapped surfaces
constexpr const char* kBakedFoliageTracks[] = {"__none__"};  // (Shinobi out 2026-12-21: PC models, no lightmap)
std::atomic<bool> g_baked_foliage{false};
// Shadow-free zones (owner, 2026-10-31): per track, sections given as points the owner marked with three-finger taps at
// the entrance, any bends and the exit of a cave or indoor part; each pair of consecutive points is a capsule of the
// section's radius. Receivers inside take no real-time sun shadow and keep their baked lighting (faded over 6 units).
struct ShadowZone { const char* track; float radius; std::vector<std::array<float, 3>> pts; float lift = 1.0f; };  // lift: share of the shadow taken off (1 = none left)
// Samba Studios' Wild West set (owner, 2026-11-13: the town "unnaturally covered in shade" - LIGHT DEBUG 'NO SHADOWS'
// lifted it; it is a studio set lit by downlights): one capsule along the set (x 138..653, z -618..235), radius 270.
// (owner, 2026-11-23: "turn real time shadows back on for samba studios" - the Wild West capsule removed; was
// {"classic_d", 270, (395, -15, -600) - (395, -15, 220)})
// (owner, 2026-11-25, against the PC video S152ZoyllCk: the plaza close to the PC, but the canal's and the Wild West's houses
// "all shrouded in shadow like they are in our build ... lighter shadows in those areas?" - the PC's facades and the ground in
// their shadows stay bright there) Half-strength zones: the canal's L (pirate houses / decks: x = -330 from z 230 to -270, then
// z = -270 to x 130) and the Wild West's old capsule.
const std::vector<ShadowZone> kShadowZones = {
    // (shortened 2026-11-26: owner, the first hangar "too bright" and the moon surface white again - the canal's L started at z 230
    // with radius 140, reaching the gorilla hangar from z 265; the Wild West capsule ended at z 220 with radius 270, over the moon
    // set's shade box from z 214: their roof shade was halved. Now the canal from z 110 (reach z 250), the Wild West r 220 to
    // z -20 (reach z 200).)
    // (both retired 2026-12-17 with Samba Studios' PC environment - the PC's sun, GI and models in place of the half-strength band-aid; were
    // {"classic_d", 140, (-330 -20 110) (-330 -20 -270) (130 -20 -270), 0.5} and {"classic_d", 220, (395 -15 -600) (395 -15 -20), 0.5})
};
std::mutex g_zone_mu;
std::vector<std::array<float, 8>> g_zone_segs;  // this track's capsules: a xyz, radius, b xyz, -
std::string g_track_name;
// The race's warm-up (owner, 2026-11-25: "stop shadows, objects and foliage drawing off screen" - log 172031: 88% of the game's
// draws in view, 2% beside, 2% behind; the extra draws came from Samba Studios' sector lists bypassed for its roofs' shadows,
// in view but behind walls, ~50 -> 300-550 a frame): the first kWarmFrames shadow passes after set_track draw without them
// (overrides.cpp no_sector_visibility), the world meshes so seen are kept all race (kKeepWorldTracks), then the lists again.
constexpr uint64_t kWarmFrames = 90;
uint64_t g_track_start = 0;

// A race restarted on the same track (gles_host: the camera time jumped back): the out-of-view casters and the static maps forgotten
// (owner, 2026-12-10, Ocean View: "if I restart the race, the Rolling Stones leave behind a static shadow" - no track load on a restart)
void race_restarted() {
    st_build_abort();
    g_cache.clear(), g_cache_list_ok = false;
    g_fixed_seen.clear(), g_buf_written.clear(), g_fixed_store.clear();
    g_cache_buffers.clear();
    g_st_valid[0] = g_st_valid[1] = false, g_hold_ok[0] = g_hold_ok[1] = false;
    host_log("[shadows] race restarted: cached shadows cleared\n");
}
void set_track(const char* name) {
    st_build_abort();
    g_anim_buffers.clear(), g_buf_rewrites.clear(), g_fixed_seen.clear(), g_buf_written.clear(), g_fixed_store.clear();
    g_mobile_geo.clear(), g_geo_pos_last.clear(), g_geo_moves.clear();
    g_st_valid[0] = g_st_valid[1] = false, g_hold_ok[0] = g_hold_ok[1] = false;
    bool over = false;
    for (const char* t : kOverheadSunTracks) over = over || (name && strcasecmp(name, t) == 0);
    g_overhead_sun = over;
    bool off = false;
    for (const char* t : kNoShadowTracks) off = off || (name && std::strcmp(name, t) == 0);
    bool always = false;
    for (const char* t : kNoShadowTracksAlways) always = always || (name && std::strcmp(name, t) == 0);
    g_track_off_always = always;
    bool karts = false;
    for (const char* t : kKartShadowTracks) karts = karts || (name && std::strcmp(name, t) == 0);
    g_karts_only = karts;
    if (karts) host_log(std::string("[shadows] track ") + name + ": real-time shadows from the karts and racers only\n");
    off = off || always;
    if (off != g_track_off.load()) host_log(std::string("[shadows] track ") + (name ? name : "?") + (off ? ": real-time shadows off\n" : ": real-time shadows on\n"));
    g_track_off = off;
    bool interior = false;
    for (const char* t : kInteriorTracks) interior = interior || (name && strcasecmp(name, t) == 0);
    float track_reach = 0.0f;
    for (const TrackReach& t : kTrackReach)
        if (name && strcasecmp(name, t.track) == 0) track_reach = t.reach;
    g_track_reach = track_reach;
    if (track_reach > 0.0f) interior = true, host_log(std::string("[shadows] track ") + name + ": casters over " + std::to_string((int)track_reach) + " units above a surface ignored\n");
    g_track_full_reach = !interior;
    {
        std::lock_guard<std::mutex> lk(g_zone_mu);
        g_track_name = name ? name : "";
    {
        std::vector<uint8_t> m;
        std::string lower = g_track_name;
        for (char& ch : lower) ch = (char)std::tolower((unsigned char)ch);
        if (!lower.empty()) addon_read("data/hd/saartplus/shadowcasters/" + lower + ".bin", m);
        std::lock_guard<std::mutex> lk(g_shc_mu);
        g_shc_pending.swap(m);
        g_shc_dirty = true;
        std::vector<uint8_t> dk;
        // (SHADOWS OFF: its own cells, only where there is a roof too - owner, 2026-12-27: "light does spill into the cave with shadows off")
        if (!lower.empty() && (!host_config().sun_only || !addon_read("data/hd/saartplus/sunless/" + lower + ".bin", dk))) addon_read("data/hd/saartplus/darkcells/" + lower + ".bin", dk);
        g_dkc_have = dk.size() > 32;
        g_dkc_pending.swap(dk);
        g_dkc_dirty = true;
    }
    g_track_start = g_cache_frame;
    g_env_static = strcasecmp(g_track_name.c_str(), "panzerdragoon") == 0;
    g_ab_casters = strcasecmp(g_track_name.c_str(), "afterburner") == 0;
    g_sail_track = strcasecmp(g_track_name.c_str(), "skiesofarcadia") == 0;
    g_ship_track = g_sail_track || strcasecmp(g_track_name.c_str(), "afterburner") == 0;
    {
        bool kw = false;
        for (const char* t : kKeepWorldTracks) kw = kw || (name && strcasecmp(name, t) == 0);
        g_keep_world = kw;
        if (kw) host_log(std::string("[shadows] track ") + name + ": building geometry kept in the shadow maps for the race\n");
    }
        {
            float fs = 1.0f;
            for (const FarScale& f : kFarScale) if (name && strcasecmp(name, f.track) == 0) fs = f.scale;
            g_box_up = kBoxUp;
            for (const BoxUp& b : kBoxUpTracks) if (name && strcasecmp(name, b.track) == 0) g_box_up = b.up;
            g_far_scale = fs;
            if (fs != 1.0f) host_log(std::string("[shadows] track ") + name + ": far shadow box x" + std::to_string(fs) + "\n");
        }
        g_zone_segs.clear();
        for (const ShadowZone& z : kShadowZones)
            if (name && strcasecmp(name, z.track) == 0)
                for (size_t k = 1; k < z.pts.size(); ++k)
                    g_zone_segs.push_back({z.pts[k - 1][0], z.pts[k - 1][1], z.pts[k - 1][2], z.radius,
                                           z.pts[k][0], z.pts[k][1], z.pts[k][2], z.lift});
        if (!g_zone_segs.empty())
            host_log("[shadows] track " + g_track_name + ": " + std::to_string(g_zone_segs.size()) + " shadow zone segments (lighter / shadow-free)\n");
    }
    bool baked_trees = false;
    for (const char* t : kBakedFoliageTracks) baked_trees = baked_trees || (name && strcasecmp(name, t) == 0);
    g_baked_foliage = baked_trees;
}
bool scene_tagged() { return g_mark; }
void castchk_request(uint64_t frame) { g_castchk_frame = frame; }
size_t casters_last() { return g_draws.size(); }  // (checker: the menu scene's casters)
bool sun_direction(float d[3]) {
    std::lock_guard<std::mutex> lk(g_sun_mu);
    if (!g_sun_known) return false;
    std::memcpy(d, g_sun_used, sizeof g_sun_used);
    return true;
}
void set_object_tag(int level) { g_obj_tag = level; }
// foliage tagged as a sunlit surface, not emissive, on the PC-environment tracks (owner, 2026-12-11, Ocean View: palms "too balanced
// rather than having the bright tops and dark innards" - the emissive tag (3) kept every leaf out of the shadows; a sun share of 0.2
// lets a leaf in another's shadow drop to ~1/4 of its light in the composite, the sunlit tops as they are)
std::atomic<bool> g_foliage_world{false};
void set_foliage_world(bool on) { g_foliage_world = on; }
void prewarm() {  // the shadow passes' shaders, compiled before the race (owner, 2026-11-01: a stutter shortly after GO)
    if (!g_ok || g_depth_prog || g_pre_depth) return;
    g_pre_depth = link(kVsDepth, kFsDepth);
    g_pre_alpha = link(kVsAlpha, kFsAlpha);
}
void set_sunlit(bool on, float kart_scale, bool full) {
    if (on != g_sunlit.load()) g_st_valid[0] = g_st_valid[1] = false;  // (the cached unlit-caster maps are drawn only without it)
    g_sunlit = on;
    g_sunlit_full = on && full;
    g_sunlit_kart = on ? kart_scale : 1.0f;
    // the band-aids for the lightmap-scaling shadows are not needed with the PC way (shadows take the sun only):
    // Burning Rangers' shadows come back, Samba Studios' fall along its sun again
    if (on && g_track_off.load() && !g_track_off_always) host_log("[shadows] run-time sun lighting: real-time shadows on for this track\n");
    if (on && g_track_off_always) host_log("[shadows] run-time sun lighting: real-time shadows stay off on this track (owner)\n");
    if (on && g_overhead_sun.load()) host_log("[shadows] run-time sun lighting: shadows along the track's sun (not straight down)\n");
    if (on) g_track_off = g_track_off_always, g_overhead_sun = false;
}
void buffer_flip(float out[4]) { std::memcpy(out, g_flip, 16); }
bool invert_view_proj(const float* view_proj, float inv[16], float cam[3], float fwd[3]) {
    M4 vp, iv;
    std::memcpy(vp.data(), view_proj, 64);
    if (!inverse(vp, iv)) return false;
    auto n = xform(iv, 0, 0, -1, 1);
    if (!(std::fabs(n[3]) > 1e-12f)) return false;
    for (int i = 0; i < 3; ++i) cam[i] = n[i] / n[3];
    if (fwd) {
        auto f = xform(iv, 0, 0, 0.5f, 1);
        float l = 0;
        for (int i = 0; i < 3; ++i) fwd[i] = f[i] / f[3] - cam[i], l += fwd[i] * fwd[i];
        l = std::sqrt(l);
        if (!(l > 1e-6f)) return false;
        for (int i = 0; i < 3; ++i) fwd[i] /= l;
    }
    std::memcpy(inv, iv.data(), 64);
    return true;
}
bool active() { int m = host_config().shadows; return enabled() && (m == 1 || m == 2); }

namespace {
// Debugging (three-finger capture, gl_request_trace): the scene's alpha = lightmap sample, as a grey PNG
void dump_scene_alpha(I w, I h) {
    std::vector<uint8_t> out((size_t)w * (size_t)h * 4);
    if (host_config().hdr) {  // half-float scene (HDR): read as floats (an 8-bit read of it fails and stays black)
        std::vector<float> pf((size_t)w * (size_t)h * 4);
        gl.glReadPixels(0, 0, w, h, 0x1908, 0x1406, pf.data());
        for (I y = 0; y < h; ++y)
            for (I x = 0; x < w; ++x) {
                float a = pf[((size_t)(h - 1 - y) * w + x) * 4 + 3];
                uint8_t* d = &out[((size_t)y * w + x) * 4];
                d[0] = d[1] = d[2] = (uint8_t)std::max(0.0f, std::min(255.0f, a * 255.0f + 0.5f));
                d[3] = 255;
            }
    } else {
        std::vector<uint8_t> px((size_t)w * (size_t)h * 4);
        gl.glReadPixels(0, 0, w, h, 0x1908, 0x1401, px.data());
        for (I y = 0; y < h; ++y)  // flip: GL rows start at the bottom
            for (I x = 0; x < w; ++x) {
                const uint8_t* s = &px[((size_t)(h - 1 - y) * w + x) * 4];
                uint8_t* d = &out[((size_t)y * w + x) * 4];
                d[0] = d[1] = d[2] = s[3];
                d[3] = 255;
            }
    }
    const HostConfig& cfg = host_config();
    std::string path = cfg.gl_trace_dir + "/frame_" + std::to_string(cfg.gl_trace_frame) + "_alpha.png";
    png_write_rgba(path, out.data(), w, h);
    host_log("[shadows] scene alpha (lightmap samples) written to " + path + "\n");
}
// Debugging (three-finger capture): the four shadow maps (all casters near / far, unlit casters near / far) as one
// 2x2 grey PNG, frame_N_shadowmaps.png: dark = caster close to the light, white = nothing (cleared).
const char* kVsShow = "attribute vec4 a_pos; varying vec2 v_uv; void main() { v_uv = a_pos.xy * 0.5 + 0.5; gl_Position = vec4(a_pos.xy, 0.0, 1.0); }";
const char* kFsShow = "precision highp float; uniform sampler2D u_t; varying vec2 v_uv; void main() { float d = texture2D(u_t, v_uv).r; "
                      "gl_FragColor = vec4(vec3(d >= 0.9999 ? 1.0 : clamp((d - 0.25) * 2.0, 0.0, 0.9)), 1.0); }";
void dump_shadow_maps() {
    static U prog = 0, tex = 0, fb = 0;
    const I n = 1024;
    if (!prog) {
        prog = link(kVsShow, kFsShow);
        if (!prog) return;
        gl.glGenTextures(1, &tex);
        gl.glBindTexture(0x0DE1, tex);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, 2 * n, 2 * n, 0, 0x1908, 0x1401, nullptr);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glGenFramebuffers(1, &fb);
        gl.glBindFramebuffer(0x8D40, fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, tex, 0);
    }
    gl.glBindFramebuffer(0x8D40, fb);
    gl.glUseProgram(prog);
    gl.glDisable(0x0B71);
    gl.glDisable(0x0BE2);
    gl.glDisable(0x0B44);
    gl.glColorMask(1, 1, 1, 1);
    gl.glBindBuffer(0x8892, g_quad_vbo);
    gl.glEnableVertexAttribArray(0);
    gl.glVertexAttribPointer(0, 2, 0x1406, 0, 0, nullptr);
    gl.glActiveTexture(0x84C0);
    gl.glUniform1i(gl.glGetUniformLocation(prog, "u_t"), 0);
    const U maps[4] = {g_map_tex[0], g_map_tex[1], g_dyn_tex[0], g_dyn_tex[1]};
    for (int k = 0; k < 4; ++k) {
        gl.glViewport((k & 1) * n, (k >> 1) * n, n, n);
        gl.glBindTexture(0x0DE1, maps[k]);
        gl.glDrawArrays(4, 0, 3);
    }
    std::vector<uint8_t> px((size_t)4 * n * n * 4), out(px.size());
    gl.glReadPixels(0, 0, 2 * n, 2 * n, 0x1908, 0x1401, px.data());
    for (I y = 0; y < 2 * n; ++y) std::memcpy(&out[(size_t)y * 2 * n * 4], &px[(size_t)(2 * n - 1 - y) * 2 * n * 4], (size_t)2 * n * 4);
    const HostConfig& cfg = host_config();
    std::string path = cfg.gl_trace_dir + "/frame_" + std::to_string(cfg.gl_trace_frame) + "_shadowmaps.png";
    png_write_rgba(path, out.data(), 2 * n, 2 * n);
    host_log("[shadows] shadow maps (all near | all far / unlit near | unlit far, top row first in GL order) written to " + path + "\n");
}
}  // namespace

std::string patch_fragment_source(const std::string& src) {
    static bool checked = false;
    if (!checked && g_ok) {
        checked = true;
        const HostConfig& cfg = host_config();
        g_baked = (active() || cfg.sun_only) && cfg.shadow_baked[0] > 0;
        g_mark = g_baked || cfg.motion_blur > 0 || cfg.bloom > 0;
        if (enabled())
            host_log(g_baked ? "[shadows] baked shadows: kept; lightmapped pixels take unlit casters' shadows only (scene copy)\n"
                             : "[shadows] baked shadows: kept\n");
    }
    size_t wrap = src.rfind("zzzz();"), first_main = src.find("void main");
    if (wrap == std::string::npos || first_main == std::string::npos || first_main > wrap) return "";
    std::string s = src;
    // saart_opaque (set per draw by alpha_begin): 1 = unblended scene draw, alpha carries the tag; 0 (also the
    // default) = blended draws (boost rings, decals, particles) and later ones keep the game's alpha for their blending
    if (g_mark)
        s.replace(wrap, 7, "zzzz(); gl_FragData[0].a = mix(gl_FragData[0].a, 0.02 + 0.98 * max(saart_lm.r, max(saart_lm.g, saart_lm.b)), saart_opaque);");
    // wrap every lightmap sample (both spellings occur): texture2D (gAfteburnerTexture, uv) -> saart_lmf(texture2D (...))
    std::vector<size_t> calls;
    for (size_t i = s.find("texture2D"); i != std::string::npos && i < wrap; i = s.find("texture2D", i + 9)) {
        size_t open = s.find('(', i);
        if (open == std::string::npos) break;
        size_t name = s.find_first_not_of(" \t", open + 1);
        if (s.compare(name, 18, "gAfteburnerTexture") == 0 || s.compare(name, 19, "gAfterburnerTexture") == 0)
            calls.push_back(i);
    }
    if (calls.empty()) {
        if (!g_mark) return "";
        // emissive material without a lightmap (lamps, crystals, signs): alpha = the emissive tag 3/255 (gl_bloom.cpp
        // glows it; the AO/shadow combine leaves it unshaded). Between "no lightmap" (0) and the lightmap range (>= 5/255).
        // ... and unlit diffuse materials drawn opaque (owner, 2026-11-25: Samba Studios' first-hangar countdown screens "lost their
        // glow" - capture 5012: prog 495, gDiffuseTexture x colour, no light input, alpha = the texture's ~1: a lit surface to the
        // composite, darkened to 45% under the hangar's roof shadow; the game itself never lights them)
        const bool unlit = src.find("gDiffuseTexture") != std::string::npos && src.find("gShData") == std::string::npos &&
                           src.find("gLight") == std::string::npos && src.find("Afteburner") == std::string::npos &&
                           src.find("Afterburner") == std::string::npos;
        if (src.find("gEmissiveTexture") == std::string::npos && !unlit) return "";
        std::string e = src;
        e.replace(wrap, 7, "zzzz(); gl_FragData[0].a = mix(gl_FragData[0].a, (saart_opaque > 1.5 ? 2.8 : 3.0) / 255.0, min(saart_opaque, 1.0)); /* saart_em */");
        e.insert(first_main, "uniform lowp float saart_opaque;\n");
        return e;
    }
    for (auto it = calls.rbegin(); it != calls.rend(); ++it) {
        size_t open = s.find('(', *it), close = open;
        for (int depth = 0; close < s.size(); ++close) {
            if (s[close] == '(') ++depth;
            else if (s[close] == ')' && --depth == 0) break;
        }
        if (close >= s.size()) return "";
        s.insert(close + 1, ")");
        s.insert(*it, "saart_lmf(");
    }
    // Sun highlight occlusion (always on). The lightmapped level shaders add a per-vertex sun specular term,
    //   T.xyz = (T.xyz + (xlv_TEXCOORDn * gSpecularColour.x)) or (... * T.x) with T.x = specular map x gSpecularColour.x,
    // with no shadowing: the console versions block it with real-time sun shadows, which mobile does not have. Inside
    // the converted tracks' closed rooms (Samba Studios' studios) the sun's highlight came through the roof as a white
    // wash over the carpet that changed with the view (device frame traces, 2026-10-22). The term is scaled by the
    // pixel's lightmap brightness: none in shade (lightmap max channel <= 0.2), full where sunlit (>= 0.4; sunlit
    // lightmaps are ~0.5 and up, the shaders double them).
    static const std::regex spec_add(
        R"((tmpvar_\d+\.xyz = \(tmpvar_\d+\.xyz \+ \()(xlv_TEXCOORD\d+ \* (?:gSpecularColour\.x|tmpvar_\d+\.x)\)\);))");
    s = std::regex_replace(s, spec_add, "$1saart_specocc() * $2");
    s.insert(first_main, std::string("uniform lowp float saart_opaque;\nlowp vec3 saart_lm = vec3(1.0);\nlowp vec4 saart_lmf(lowp vec4 v) { saart_lm = v.xyz; return v; }\n") +
                         // the sun highlight is 0 here; gles_host.cpp patch_specular_fs swaps in the occlusion when it
                         // makes the highlight per pixel - the game's per-vertex one (exponent 1, smeared over large
                         // triangles: a glossy white finish on the converted roads, owner 2026-10-26) is never drawn
                         std::string("lowp float saart_specocc() { return 0.0; } /* saart_specocc_px */\n"));
    return s;
}

namespace {
bool g_alpha_forced = false;
I g_saved_blend[6];
}  // namespace

// Foliage drawn as objects (probe-lit, e.g. Seasonal Shrines' cherry blossom clumps, program 322; owner, 2026-11-09):
// tag 3/255 like an emissive pixel, so the composite neither shadows nor occludes it (the canopy's real-time shadow
// greyed the clumps). Set per draw by gles_host sunlit_update.
bool g_foliage_draw = false;
void set_foliage_draw(bool on) { g_foliage_draw = on; }

bool g_cutout_draw = false, g_alpha_keep_blend = false;
void set_cutout_draw(bool on) { g_cutout_draw = on; }
bool alpha_begin() {
    g_alpha_forced = false;
    g_alpha_keep_blend = false;
    auto it = g_progs.find(g_cur_prog);
    if (it == g_progs.end()) return false;
    // (the patched shaders' saart_opaque set on every draw, marking or not - owner, 2026-12-03: capsule "shadow flickering";
    // object recording flick_5139: the bowl (561 count 132, blended) had saart_opaque 1 in 81 of 562 draws - on frames without
    // marking this returned first and the bowl kept the 1 of the program's solid track draws: its alpha became the object tag,
    // ~0.008)
    if (!g_mark && !it->second.lightmapped) return false;
    const bool scene = !g_applied && g_cur_fb != 0 && g_cur_fb == ssao::scene_framebuffer();
    I blend = 0, dmask = 0, dtest = 0;
    // (the driver's own state again - build 050311's cached reads (gl_state_get) were wrong for GL_BLEND often enough to hit the
    // [glcache] log cap in one race, and the owner saw "shadows flicker throughout": our hooks switch blending directly)
    gl.glGetIntegerv(0x0BE2, &blend);
    // a blended decal on the PC scene (Shibuya - owner, 2026-12-17: "decals on the ground still dont receive shade"; tap 6099: prog 556,
    // SRC_ALPHA / ONE_MINUS over the road, the pixel's alpha 0.0196 (the road's 5/255 tag) -> 0.0358, so the composite no longer read it
    // as shaded ground): its colour blended as the game's, the destination alpha - the tag below it - kept
    if (blend && scene && g_mark && g_sunlit.load() && guest::gl_pcb_track() && guest::gl_gi_scene_draw()) {
        const U q[6] = {0x80C9, 0x80C8, 0x80CB, 0x80CA, 0x8009, 0x883D};
        for (int i = 0; i < 6; ++i) gl.glGetIntegerv(q[i], &g_saved_blend[i]);
        gl.glBlendFuncSeparate((U)g_saved_blend[0], (U)g_saved_blend[1], 0, 1);  // alpha: ZERO, ONE - the tag untouched
        g_alpha_forced = g_alpha_keep_blend = true;
        if (it->second.lightmapped && it->second.tag_loc >= 0 && it->second.tag_val != 0)
            gl.glUniform1f(it->second.tag_loc, 0.0f), it->second.tag_val = 0;
        return true;
    }
    // a kart's glowing part drawn blended (Ryo's screen, prog 457: 2026-12-25, black on Death Egg): it left its own alpha (~1 = "fully sunlit
    // surface" to the composite) and shade took all its light; its colour blend kept, its alpha the moving glow's tag
    if (blend && scene && g_mark && glow_texture_draw() && guest::gl_kart_light()) {
        const U q[6] = {0x80C9, 0x80C8, 0x80CB, 0x80CA, 0x8009, 0x883D};
        for (int i = 0; i < 6; ++i) gl.glGetIntegerv(q[i], &g_saved_blend[i]);
        gl.glBlendColor(0.0f, 0.0f, 0.0f, 2.7f / 255.0f);  // (2.7: a moving glow too, and left out of the exposure meter - gl_ssao kFsLogLum)
        gl.glBlendFuncSeparate((U)g_saved_blend[0], (U)g_saved_blend[1], 0x8003, 0);
        g_alpha_forced = g_alpha_keep_blend = true;
        if (it->second.lightmapped && it->second.tag_loc >= 0 && it->second.tag_val != 0)
            gl.glUniform1f(it->second.tag_loc, 0.0f), it->second.tag_val = 0;
        return true;
    }
    if (it->second.lightmapped) {  // patched shader: the tag only on unblended scene draws before the effects
        Prog& p = it->second;
        int v = g_mark && scene && !blend ? 1 : 0;
        // (Shibuya's banners: not the emissive tag - a surface, shaded as one; owner, 2026-12-17: "remove the light from those")
        if (v && guest::gl_sb_banner_draw()) v = 0;
        // (a kart's own emissive parts: 2 = the moving glow's tag 2.8 / 255, not the track strips' 3 - owner, 2026-12-25: "ryos screen leaves a
        // ghosting trail as well as Ulala kart lighting"; capture 2490: Ulala's wheel wrote 3.0 / 255, so the histories of the TAA and of the
        // glow kept its light as a strip fixed in the world)
        const bool kart = v && (p.em || glow_texture_draw()) && guest::gl_kart_light();
        if (v && p.em && kart) v = 2;
        if (p.tag_loc >= 0 && p.tag_val != v) gl.glUniform1f(p.tag_loc, (float)v), p.tag_val = v;
        if (p.otag_loc >= 0) {  // (the alpha the forced blend below gives an object draw)
            int tag = g_foliage_draw ? 3 : g_sunlit.load() ? g_obj_tag.load() : 0;
            if (glow_texture_draw()) tag = 3;
            float t = kart && tag == 3 ? 2.8f / 255.0f : (float)tag / 255.0f;
            // (the patched shaders' path too - owner, 2026-12-11: "trees are back to the before look (still no bright tops)": the palms
            // (prog 511) are patched, their tag set here, still emissive with build 231539's change in the other path only)
            if (g_foliage_draw && g_foliage_world.load() && g_sunlit.load()) t = 0.02f + 0.98f * 0.2f;
            // (the per-pixel PC lighting draws: the GI world's 5/255 as the other path gives them - owner, 2026-12-14, tap 4224: the PC
            // rock tower (prog 473, patched) took the object tag 0 here, its shadow the object rule)
            else if (g_sunlit.load() && guest::gl_ppl_draw()) t = 5.0f / 255.0f;
            // (Ocean View's GI scene pieces drawn by patched shaders: the same 5/255 - owner, 2026-12-16, shadows "still faint" with it on the
            // unpatched path only; Dragon Canyon's take it through their per-pixel lighting above)
            else if (g_sunlit.load() && guest::gl_gi_scene_draw() && !guest::gl_dragon_canyon()) t = 5.0f / 255.0f;
            if (p.otag_val != t) gl.glUniform1f(p.otag_loc, t), p.otag_val = t;
        }
        return false;
    }
    if (!scene) return false;
    gl.glGetIntegerv(0x0B72, &dmask);
    gl.glGetIntegerv(0x0B71, &dtest);
    // an eye cutout (owner, 2026-12-09: Sonic's irises "only go black if im in the shade ... very similar to gilius and ryo going black
    // in the shade"): drawn blended, so it left its own alpha (~1 = "fully sunlit surface" to the composite) and shade took all its light;
    // its colour blend kept, its alpha the object tag as the opaque draws below (its clear texels are discarded)
    if (blend && g_cutout_draw && dtest) {  // (with or without depth writes: the PC cut-out stone draws without - 2026-12-10)
        const U q[6] = {0x80C9, 0x80C8, 0x80CB, 0x80CA, 0x8009, 0x883D};
        for (int i = 0; i < 6; ++i) gl.glGetIntegerv(q[i], &g_saved_blend[i]);
        const int tag = g_sunlit.load() ? g_obj_tag.load() : 0;
        gl.glBlendColor(0.0f, 0.0f, 0.0f, (float)tag / 255.0f);
        gl.glBlendFuncSeparate((U)g_saved_blend[0], (U)g_saved_blend[1], 0x8003, 0);  // rgb as the game's, alpha = the constant
        g_alpha_forced = g_alpha_keep_blend = true;
        return true;
    }
    if (blend || !dmask || !dtest) return false;
    // (the per-pixel PC lighting draws write their own sun share as the alpha - gles_host saart_pps)
    if (g_sunlit.load() && guest::gl_ppl_draw()) return false;
    // an opaque draw without a lightmap (kart, character, prop): its pixels get alpha 0 = "no baked lighting"
    const U q[6] = {0x80C9, 0x80C8, 0x80CB, 0x80CA, 0x8009, 0x883D};  // blend src/dst rgb/alpha, equations
    for (int i = 0; i < 6; ++i) gl.glGetIntegerv(q[i], &g_saved_blend[i]);
    gl.glEnable(0x0BE2);
    gl.glBlendEquation(0x8006);
    int tag = g_foliage_draw ? 3 : g_sunlit.load() ? g_obj_tag.load() : 0;
    float tagf = -1.0f;
    if (g_foliage_draw && g_foliage_world.load() && g_sunlit.load()) tag = 1, tagf = (0.02f + 0.98f * 0.2f) * 255.0f;
    // the PC GI world's vertex-lit surfaces (the track model, bridge, ledges, bake pieces - analysis/pc_gi.md): tagged 5/255, the composite
    // works out their sun share per pixel (was one 0.7 a draw - too dark where a surface faces away), not the object tag - a cast shadow then keeps 30 % of their light, the PC's (frame 22365: shaded wood 0.17-0.22 against sunlit
    // 0.67 on screen); before, the object rule (at most 40 % taken) left the canyon rock's shadow on the bridge pale. Owner, 2026-12-13: "do 1-2"
    else if (g_sunlit.load() && (guest::gl_gi_scene_draw() || guest::gl_sh_racer_draw())) tag = 1, tagf = 5.0f;  // (5/255: the composite takes their sun share from their facing)
    // (objects that glow - kGlowTextureKeys, the strong added colour below - take 2.8 / 255, not 3: still emissive to the composite and
    // the bloom (3/255 band 0.008-0.016), but not to the TAA's LED hold (gl_fsr em_near), which keeps a missed thin strip's brightness
    // without the depth check - on a moving kart that was a trail: owner, 2026-12-04, "ryo ... his screen shows off the light ghosting")
    if (glow_texture_draw()) tag = 3, tagf = 2.8f;  // a texture on the glow list (gles_host kGlowTextureKeys: Ryo's kart screen)
    // a glow: the draw's added colour strong (owner, 2026-11-16: Graveyard Gig's neon rails flat and shadowed - the converted
    // Vita constcolour parts, gColourMul 0 + gColourAdd = the light's colour): the emissive tag (unshadowed, bloomed). Per
    // draw from the uniform: the same shaders with no added colour (Sonic, spiders - a shader patch blackened them) as before
    if (it->second.cadd >= 0) {
        float a[4] = {0, 0, 0, 0};
        gl.glGetUniformfv(g_cur_prog, it->second.cadd, a);
        // (+ the racers' brake lights - owner, 2026-12-15: "Give racers tail lights HDR glow": the PC racer materials brakelights_* carry
        // gColourAdd.w = kBrakeLightMark (tools/saartplus_build.py BRAKE_LIGHT_GLOW) and their colour x 2.5; the alpha not forced for them
        // (their add.a is the mark: tex.a + 0.2 >= 1 there))
        const bool brake = std::fabs(a[3] - kBrakeLightMark) < 1e-4f;
        if (brake) tag = 3, tagf = 2.8f;
        else if (std::max(a[0], std::max(a[1], a[2])) >= 0.5f) {
            tag = 3, tagf = 2.8f;
            // the tag is the shader's alpha x 3/255 (blend below), and these parts' alpha is a filler texture's (Graveyard
            // Gig's rails: greenlight_diff, mean 0.57, min 0 - the rails stayed dim, owner 2026-11-16): alpha made 1 for
            // this opaque draw (texture.a x mul.a 0 + add.a 1); the game uploads both again with its next material
            if (it->second.cmul >= 0 && a[3] != 1.0f) {
                float m[4] = {0, 0, 0, 0};
                gl.glGetUniformfv(g_cur_prog, it->second.cmul, m);
                const float m2[4] = {m[0], m[1], m[2], 0.0f}, a2[4] = {a[0], a[1], a[2], 1.0f};
                gl.glUniform4fv(it->second.cmul, 1, m2);
                gl.glUniform4fv(it->second.cadd, 1, a2);
                static int logged = 0;
                if (logged++ < 3) host_log("[shadows] glow draw: alpha set to 1 for the emissive tag (prog " + std::to_string(g_cur_prog) + ")\n");
            }
        }
    }
    if (tag > 0) {  // run-time sun: the object's probe is dim / dark: alpha 1 or 2 / 255 (see set_object_tag)
        gl.glBlendColor(0.0f, 0.0f, 0.0f, (tagf > 0.0f ? tagf : (float)tag) / 255.0f);
        gl.glBlendFuncSeparate(1, 0, 0x8003, 0);  // rgb = src, alpha = the constant
    } else {
        gl.glBlendFuncSeparate(1, 0, 0, 0);  // rgb = src, alpha = 0
    }
    g_alpha_forced = true;
    return true;
}

void alpha_end() {
    if (!g_alpha_forced) return;
    g_alpha_forced = false;
    if (!g_alpha_keep_blend) gl.glDisable(0x0BE2);
    g_alpha_keep_blend = false;
    gl.glBlendEquationSeparate((U)g_saved_blend[4], (U)g_saved_blend[5]);
    gl.glBlendFuncSeparate((U)g_saved_blend[0], (U)g_saved_blend[1], (U)g_saved_blend[2], (U)g_saved_blend[3]);
}

void program_linked(U prog) {
    if (!g_ok) return;
    Prog p;
    p.pos = gl.glGetAttribLocation(prog, "a_position");
    p.world = gl.glGetUniformLocation(prog, "gWorld.col");
    if (p.world < 0) p.world = gl.glGetUniformLocation(prog, "gWorld.col[0]");
    p.wvp = gl.glGetUniformLocation(prog, "g_worldViewProj");
    p.vp = gl.glGetUniformLocation(prog, "gViewProjection");
    p.flip = gl.glGetUniformLocation(prog, "dmr_BufferFlip");
    U sh[4];
    I n = 0;
    gl.glGetAttachedShaders(prog, 4, &n, sh);
    for (I i = 0; i < n; ++i) {
        I type = 0, len = 0;
        gl.glGetShaderiv(sh[i], 0x8B4F, &type);  // SHADER_TYPE
        if (type != 0x8B30) continue;
        gl.glGetShaderiv(sh[i], 0x8B88, &len);   // SHADER_SOURCE_LENGTH
        std::string src((size_t)(len > 0 ? len : 1), '\0');
        gl.glGetShaderSource(sh[i], len, nullptr, &src[0]);
        {   // (not the eye-cutout line every wrapped shader carries (gles_host kEyeCutoutKeys, only live at those draws) - owner,
            // 2026-12-09: "everything broke lighting-wise. Start area lost shadows and light pools": with it every caster was
            // "discard without alpha test", no shadow pass, no sun direction)
            static const std::string kCutout = "if (saart_padg < 0.0) { if (gl_FragData[0].a < 0.1) discard; if (saart_padg < -1.5) gl_FragData[0].a = 1.0; }";
            std::string t = src;
            for (size_t c = t.find(kCutout); c != std::string::npos; c = t.find(kCutout)) t.erase(c, kCutout.size());
            p.discard = t.find("discard") != std::string::npos;
        }
        p.kart_shadow = src.find("sShadowTexture") != std::string::npos;
        // (by the tag switch the patched shaders declare, saart_opaque - owner, 2026-12-03: Gilius / Ryo black in shade. The test
        // was 'saart_lm' or 'saart_em', and the emissive boost added later (saart_emg / saart_emk / saart_emt, gles_host) matched
        // 'saart_em': their rider shader (prog 413, vertex-lit) counted as tagging itself, kept alpha 1.0, and the composite read
        // that as a fully sunlit surface - in shadow, all of it taken away)
        p.lightmapped = src.find("saart_opaque") != std::string::npos;
        if (!p.lightmapped) p.cadd = gl.glGetUniformLocation(prog, "gColourAdd"), p.cmul = gl.glGetUniformLocation(prog, "gColourMul");
        p.em = src.find("saart_opaque > 1.5") != std::string::npos;
        if (p.lightmapped) p.tag_loc = gl.glGetUniformLocation(prog, "saart_opaque");
        if (p.lightmapped) p.otag_loc = gl.glGetUniformLocation(prog, "saart_otag");
    }
    if (p.discard) {
        p.uv = gl.glGetAttribLocation(prog, "a_texcoord0");
        p.albedo = gl.glGetUniformLocation(prog, "gAlbedoTexture");
        p.alpha_ref = gl.glGetUniformLocation(prog, "gAlphaRef");
        p.tam_u = gl.glGetUniformLocation(prog, "gTextureAnimationMtxU");
        p.tam_v = gl.glGetUniformLocation(prog, "gTextureAnimationMtxV");
        p.alpha_test = p.uv >= 0 && p.albedo >= 0 && p.alpha_ref >= 0;
    }
    {   // the game's foliage sway (kVsAlpha) - trunks and other solid swaying plants too (owner, 2026-11-20: shadows still flickered
        // on the palm stems, captures 7594 / 7599: solid casters went through the still depth program)
        static const char* kWave[4] = {"gWaveAmp", "gWaveFreq", "gWaveSpeed", "gWaveOffset"};
        for (int i = 0; i < 4; ++i) p.wave[i] = gl.glGetUniformLocation(prog, kWave[i]);
        p.yamp = gl.glGetUniformLocation(prog, "gYAmp");
        p.camtime = gl.glGetUniformLocation(prog, "gCameraPositionTime");
        p.sw_attr = gl.glGetAttribLocation(prog, "a_color1");
    }
    g_progs[prog] = p;
}

void use_program(U prog) { g_cur_prog = prog; }

const char* last_caster() { const char* r = g_caster; g_caster = "not offered (draw without an index buffer)"; return r; }
uint32_t dark_cells(float par[8]) {
    static U tex = 0;
    static float p[8] = {0, 0, 0, 0, 1, 1, 1, 1};
    std::vector<uint8_t> m;
    bool dirty = false;
    {
        std::lock_guard<std::mutex> lk(g_shc_mu);
        dirty = g_dkc_dirty, g_dkc_dirty = false;
        if (dirty) m.swap(g_dkc_pending);
    }
    if (dirty) {
        p[3] = 0.0f;
        uint32_t n[3] = {};
        float g[4] = {};
        if (m.size() > 32 && std::memcmp(m.data(), "DKC1", 4) == 0) std::memcpy(n, m.data() + 4, 12), std::memcpy(g, m.data() + 16, 16);
        const size_t cells = (size_t)n[0] * n[1] * n[2];
        if (cells > 0 && n[0] <= 512 && n[1] < 1024 && n[2] < 1024 && m.size() >= 32 + cells && g[3] > 0.0f) {
            // the slices (y) side by side, z down: x + y' * nx across (a multiple of 4: rows of whole words, whatever the unpack alignment)
            const uint32_t per = std::min((n[1] + 3) & ~3u, (2048u / n[0]) & ~3u), rows = (n[1] + per - 1) / per, w = per * n[0], h = rows * n[2];
            std::vector<uint8_t> px((size_t)w * h, 0);
            size_t dark = 0;
            for (uint32_t y = 0; y < n[1]; ++y)
                for (uint32_t z = 0; z < n[2]; ++z)
                    for (uint32_t x = 0; x < n[0]; ++x) {
                        const uint8_t v = m[32 + ((size_t)y * n[2] + z) * n[0] + x];
                        px[(size_t)(y / per * n[2] + z) * w + y % per * n[0] + x] = v, dark += v != 0;
                    }
            if (!tex) gl.glGenTextures(1, &tex);
            gl.glActiveTexture(0x84C5);
            gl.glBindTexture(0x0DE1, tex);
            gl.glTexImage2D(0x0DE1, 0, 0x1909, (I)w, (I)h, 0, 0x1909, 0x1401, px.data());
            gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
            gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
            gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
            gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
            p[0] = g[0], p[1] = g[1], p[2] = g[2], p[3] = 1.0f / g[3];
            p[4] = (float)n[0], p[5] = (float)n[1], p[6] = (float)n[2], p[7] = (float)per;
            host_log("[shadows] dark cells: " + std::to_string(dark) + " of " + std::to_string(cells) + " (" + std::to_string(w) + "x" + std::to_string(h) + ", GL error " +
                     std::to_string(g_get_error ? g_get_error() : 0u) + "): never sunlit, in shade at any distance\n");
        }
    }
    std::memcpy(par, p, sizeof p);
    return p[3] > 0.0f ? tex : 0;
}
void sun_boxes(float* mn, float* mx, int max_n) {  // up to max_n boxes as min / max triples
    std::lock_guard<std::mutex> lk(g_shc_box_mu);
    for (int i = 0; i < max_n && i < (int)g_shc_boxes.size(); ++i)
        for (int a = 0; a < 3; ++a) mn[3 * i + a] = g_shc_boxes[(size_t)i][a], mx[3 * i + a] = g_shc_boxes[(size_t)i][3 + a];
}
std::vector<std::array<float, 9>> g_shc_tris;  // the shadow-only models' triangles, world space (g_shc_box_mu)
std::map<std::array<int, 3>, bool> g_shc_roof;  // (sun_roof_at's answers, by quarter unit)
bool sun_roof_at(const float p[3]) {
    float ray[3];
    if (!sun_direction(ray)) return false;
    for (float& x : ray) x = -x;
    std::lock_guard<std::mutex> lk(g_shc_box_mu);
    if (g_shc_tris.empty()) return false;
    const std::array<int, 3> key = {(int)std::lround(p[0] * 4), (int)std::lround(p[1] * 4), (int)std::lround(p[2] * 4)};
    auto it = g_shc_roof.find(key);
    if (it != g_shc_roof.end()) return it->second;
    bool hit = false;
    for (const auto& t : g_shc_tris) {
        const float a[3] = {t[3] - t[0], t[4] - t[1], t[5] - t[2]}, b[3] = {t[6] - t[0], t[7] - t[1], t[8] - t[2]}, s[3] = {p[0] - t[0], p[1] - t[1], p[2] - t[2]};
        const float h[3] = {ray[1] * b[2] - ray[2] * b[1], ray[2] * b[0] - ray[0] * b[2], ray[0] * b[1] - ray[1] * b[0]};
        const float det = a[0] * h[0] + a[1] * h[1] + a[2] * h[2];
        if (std::fabs(det) < 1e-6f) continue;
        const float u = (s[0] * h[0] + s[1] * h[1] + s[2] * h[2]) / det;
        const float q[3] = {s[1] * a[2] - s[2] * a[1], s[2] * a[0] - s[0] * a[2], s[0] * a[1] - s[1] * a[0]};
        const float v = (ray[0] * q[0] + ray[1] * q[1] + ray[2] * q[2]) / det, d = (b[0] * q[0] + b[1] * q[1] + b[2] * q[2]) / det;
        if (u >= 0.0f && v >= 0.0f && u + v <= 1.0f && d > 1.0f) { hit = true; break; }
    }
    if (g_shc_roof.size() > 20000) g_shc_roof.clear();
    return g_shc_roof[key] = hit;
}
bool sun_box_at(const float p[3]) {
    std::lock_guard<std::mutex> lk(g_shc_box_mu);
    for (const auto& b : g_shc_boxes)
        if (p[0] >= b[0] && p[0] <= b[3] && p[1] >= b[1] && p[1] <= b[4] && p[2] >= b[2] && p[2] <= b[5]) return true;
    return false;
}
bool client_index_range(uint32_t ibo, uint32_t off, int32_t count, uint32_t& lo, uint32_t& hi) { return client_range((U)ibo, off, (I)count, lo, hi); }
bool skip_draw() {
    if (!active() || g_track_off || (g_karts_only.load() && gl_zone_no_sun())) return false;
    auto it = g_progs.find(g_cur_prog);
    if (it == g_progs.end() || !it->second.kart_shadow) return false;
    ++g_stats.kart_shadows;
    return true;
}

void uniform4fv(I loc, I count, const float* v) {
    if (!g_ok || loc < 0 || count < 1 || !v) return;
    auto it = g_progs.find(g_cur_prog);
    if (it == g_progs.end()) return;
    Prog& p = it->second;
    if (p.world >= 0 && loc >= p.world && loc < p.world + 3) {
        int first = loc - p.world;
        for (int i = 0; i < count && first + i < 3; ++i) std::memcpy(p.world_rows + 4 * (first + i), v + 4 * i, 16);
        if (first + count >= 3) p.have_world = true;
    } else if (loc == p.flip) {
        std::memcpy(g_flip, v, 16);
    }
}

void uniform_matrix4(I loc, I count, const float* v) {
    if (!g_ok || loc < 0 || count < 1 || !v) return;
    auto it = g_progs.find(g_cur_prog);
    if (it == g_progs.end()) return;
    Prog& p = it->second;
    if (loc == p.wvp) {
        std::memcpy(p.wvp_m.data(), v, 64);
        p.have_wvp = true;
    } else if (loc == p.vp) {
        std::memcpy(p.vp_m.data(), v, 64);
        p.have_vp = true;
    }
}

void bind_framebuffer(U fb) { g_cur_fb = fb; }

// the sway uniforms / attribute of a swaying-foliage draw, for kVsAlpha (Draw.sway)
void record_sway(const Prog& p, Draw& d) {
if (p.wave[0] >= 0 && p.camtime >= 0 && p.sw_attr >= 0) {
        I sen = 0, svb = 0;
        gl.glGetVertexAttribiv((U)p.sw_attr, 0x8622, &sen);
        gl.glGetVertexAttribiv((U)p.sw_attr, 0x889F, &svb);
        if (sen && svb) {
            for (int i = 0; i < 4; ++i)
                if (p.wave[i] >= 0) gl.glGetUniformfv(g_cur_prog, p.wave[i], d.wave + 4 * i);
            float ya[4] = {0, 0, 0, 0}, ct[4] = {0, 0, 0, 0};
            if (p.yamp >= 0) gl.glGetUniformfv(g_cur_prog, p.yamp, ya);
            gl.glGetUniformfv(g_cur_prog, p.camtime, ct);
            d.yamp = ya[0], d.time = ct[3];
            I ssz = 0, sty = 0, snm = 0, sst = 0;
            gl.glGetVertexAttribiv((U)p.sw_attr, 0x8623, &ssz);
            gl.glGetVertexAttribiv((U)p.sw_attr, 0x8625, &sty);
            gl.glGetVertexAttribiv((U)p.sw_attr, 0x886A, &snm);
            gl.glGetVertexAttribiv((U)p.sw_attr, 0x8624, &sst);
            void* sp = nullptr;
            gl.glGetVertexAttribPointerv((U)p.sw_attr, 0x8645, &sp);
            d.swbo = (U)svb, d.swsize = ssz, d.swtype = (U)sty, d.swnorm = (uint8_t)snm, d.swstride = sst, d.swoff = (intptr_t)sp;
            d.sway = true;
        }
    }
}

void before_draw(U mode, I count, U index_type, U first_or_offset) {
    g_caster = "off (shadows off / not the scene / applied)";
    if (!enabled() || (host_config().sun_only && std::lround(host_config().aa_mode) != 6) || g_track_off || g_applied || count <= 0 || g_cur_fb == 0 || g_cur_fb != ssao::scene_framebuffer()) return;
    g_caster = "not triangles";
    if (mode < 4 || mode > 6) return;  // triangles, strips, fans only
    g_caster = "blended / no depth write or test";
    I blend = 0, dmask = 0, dtest = 0;
    blend = gl_state_get(0x0BE2);
    dmask = gl_state_get(0x0B72);
    dtest = gl_state_get(0x0B71);
    if (blend || !dmask || !dtest) return;  // casters: opaque, depth-writing geometry (skies draw without depth writes)
    auto it = g_progs.find(g_cur_prog);
    if (it == g_progs.end() || it->second.pos < 0) { ++g_stats.other; g_caster = "other (program not known / no a_position)"; return; }
    const Prog& p = it->second;
    if (p.discard && !p.alpha_test) { ++g_stats.discard; g_caster = "discard without alpha test"; return; }
    if (g_karts_only.load() && (gl_zone_no_sun() || !gl_kart_caster())) { ++g_stats.other; g_caster = "not cast (karts only on this track)"; return; }
    Draw d{};
    // alpha-tested foliage casts onto lightmapped surfaces too: the lightmaps leave tree shadows out (Skies of Arcadia's
    // road reads the same lightmap value under a tree as in full sun, trace 52353; owner: tree shadow much lighter
    // than the kart's, 2026-10-23)
    // ... except on tracks whose lightmaps hold the trees' shade (kBakedFoliageTracks): there foliage shadowed the
    // road a second time (Shinobi's bamboo start went near black, darker as the camera saw more trees; owner
    // recording 2026-10-29); karts and characters still take it from the all-casters maps
    d.dyn = !p.lightmapped || (p.alpha_test && !g_baked_foliage.load());
    if (p.alpha_test) {  // the attribute, texture and constants the game's alpha test reads
        I en = 0, vb = 0, unit = 0, tex = 0;
        gl.glGetVertexAttribiv((U)p.uv, 0x8622, &en);
        gl.glGetVertexAttribiv((U)p.uv, 0x889F, &vb);
        if (!en || !vb) { ++g_stats.client; g_caster = "client arrays (alpha-test UVs)"; return; }
        I usize = 0, utype = 0, unorm = 0, ustride = 0;
        gl.glGetVertexAttribiv((U)p.uv, 0x8623, &usize);
        gl.glGetVertexAttribiv((U)p.uv, 0x8625, &utype);
        gl.glGetVertexAttribiv((U)p.uv, 0x886A, &unorm);
        gl.glGetVertexAttribiv((U)p.uv, 0x8624, &ustride);
        void* up = nullptr;
        gl.glGetVertexAttribPointerv((U)p.uv, 0x8645, &up);
        gl.glGetUniformiv(g_cur_prog, p.albedo, &unit);
        tex = (I)gl_unit_texture(unit);
        if (!tex) { ++g_stats.client; g_caster = "no alpha-test texture"; return; }
        d.alpha = true;
        d.uvbo = (U)vb, d.utype = (U)utype, d.usize = usize, d.ustride = ustride, d.unorm = (uint8_t)unorm;
        d.uoff = (intptr_t)up;
        d.tex = (U)tex;
        record_sway(p, d);
        gl.glGetUniformfv(g_cur_prog, p.alpha_ref, &d.aref);
        const float id[8] = {1, 0, 0, 0, 0, 1, 0, 0};
        std::memcpy(d.tam, id, sizeof id);
        if (p.tam_u >= 0 && p.tam_v >= 0) {
            gl.glGetUniformfv(g_cur_prog, p.tam_u, d.tam);
            gl.glGetUniformfv(g_cur_prog, p.tam_v, d.tam + 4);
        }
        ++g_stats.alpha;
    }
    if (p.have_world) {
        d.obj = {p.world_rows[0], p.world_rows[1], p.world_rows[2], p.world_rows[3],
                 p.world_rows[4], p.world_rows[5], p.world_rows[6], p.world_rows[7],
                 p.world_rows[8], p.world_rows[9], p.world_rows[10], p.world_rows[11],
                 0, 0, 0, 1};
        d.wvp = false;
    } else if (p.have_wvp) {
        d.obj = p.wvp_m;
        d.wvp = true;
    } else {
        ++g_stats.no_matrix;
        g_caster = "no matrix";
        return;
    }
    if (!d.wvp) {
        const float o[3] = {d.obj[3], d.obj[7], d.obj[11]};
        ++g_vis_draw[at_origin(d.obj) ? 3 : view_class(o)];
    }
    U loc = (U)p.pos;
    I enabled_attr = 0, vbo = 0, ibo = 0;
    gl.glGetVertexAttribiv(loc, 0x8622, &enabled_attr);
    gl.glGetVertexAttribiv(loc, 0x889F, &vbo);
    if (index_type) gl.glGetIntegerv(0x8895, &ibo);
    I size = 0, type = 0, norm = 0, stride = 0;
    void* ptr = nullptr;
    if (enabled_attr && !vbo && ibo && index_type == 0x1403 && !d.wvp && !d.alpha) {  // CPU positions (g_client_vbo)
        gl.glGetVertexAttribiv(loc, 0x8623, &size);
        gl.glGetVertexAttribiv(loc, 0x8625, &type);
        gl.glGetVertexAttribiv(loc, 0x886A, &norm);
        gl.glGetVertexAttribiv(loc, 0x8624, &stride);
        gl.glGetVertexAttribPointerv(loc, 0x8645, &ptr);
        auto mx = g_ibo_max.find((U)ibo);
        const float dx = d.obj[3] - g_last_cam[0], dy = d.obj[7] - g_last_cam[1], dz = d.obj[11] - g_last_cam[2];
        const size_t esz = (size_t)size * (type == 0x1406 ? 4 : type == 0x140B || type == 0x1402 || type == 0x1403 ? 2 : 1);
        const size_t st = stride ? (size_t)stride : esz;
        uint32_t ilo = 0, ihi = 0;
        const bool ranged = client_range((U)ibo, first_or_offset, count, ilo, ihi);
        const size_t len = ranged ? (size_t)ihi * st + esz : mx != g_ibo_max.end() ? (size_t)mx->second * st + esz : 0;
        const size_t sum_at = ranged ? (size_t)ilo * st : 0;  // (the key: the vertices this draw uses)
        GuestMemory* gm = g_threads_mem;
        const uintptr_t base = gm ? (uintptr_t)gm->host(0) : 0, pa = (uintptr_t)ptr;
        const bool in_guest = gm && ptr && pa >= base && pa - base + len <= (uintptr_t(1) << 32) &&
                              gm->is_mapped((uint32_t)(pa - base), 1) && gm->is_mapped((uint32_t)(pa - base + len - 1), 1);
        // (first and last byte, not the range: is_mapped wants it inside one region, and the game's per-frame scratch can put a
        // mesh across two adjacent ones - owner, 2026-11-26: one canal house's shadow flickering at any distance; captures
        // 11794-11809: its 354-index draw 'outside guest memory' in some frames, a caster in others. Same as segment_render's
        // guard, 2026-11-22)
        // unchanging geometry: from its own buffer, at any distance
        bool from_static = false;
        if (len && in_guest) {
            const uint32_t sum = client_sum((const uint8_t*)ptr + sum_at, len - sum_at);
            const uint64_t key = ((uint64_t)sum << 32) | (uint64_t)len;
            auto it = g_static_client.find(key);
            if (it == g_static_client.end()) {
                if (g_static_client.size() < 20000) {  // first seen: noted, not copied
                    StaticClient sc;
                    sc.sum = sum, sc.len = (uint32_t)len, sc.last = sc.first = g_cache_frame;
                    g_static_client[key] = sc;
                }
            } else if (it->second.vbo) {
                it->second.last = g_cache_frame, ++g_static_hits;
                vbo = (I)it->second.vbo, ptr = nullptr, from_static = true;
            } else if (it->second.first != g_cache_frame && it->second.last + 1 == g_cache_frame &&  // the same in consecutive frames
                       g_static_upload + len <= kStaticUploadBytes &&
                       g_static_bytes + len <= kStaticMaxBytes) {  // back in another frame: unchanging - copied once
                StaticClient& sc = it->second;
                gl.glGenBuffers(1, &sc.vbo);
                I was0 = 0;
                gl.glGetIntegerv(0x8894, &was0);
                gl.glBindBuffer(0x8892, sc.vbo);
                gl.glBufferData(0x8892, (intptr_t)len, ptr, 0x88E4);  // STATIC_DRAW
                gl.glBindBuffer(0x8892, (U)was0);
                sc.last = g_cache_frame;
                g_static_bytes += len, g_static_upload += len, ++g_static_new;
                vbo = (I)sc.vbo, ptr = nullptr, from_static = true;
            } else {
                it->second.last = g_cache_frame;
            }
        }
        if (from_static) {
            // (this frame's draw only, never remembered: owner, 2026-11-25, Samba Studios' wrestlers at the first hangar -
            // a pose kept by the cache was replayed by the caster memory while they moved, "static shadows ... but they
            // all move"; a kept copy is drawn only when the current contents match it)
            d.client = true;
            ++g_stats.copied;
        } else {
        const float dd = dx * dx + dy * dy + dz * dz;
        if (len && in_guest && dd <= kClientFar * kClientFar) ++g_want_draws, g_want_bytes += len;
        const bool far_ok = dd <= kClientFar * kClientFar && g_far_allow && g_client_used < kClientMaxDraws && g_client_bytes + len <= kClientMaxBytes;
        if (dd > kClientNear * kClientNear && len && in_guest) ++(far_ok ? g_client_far_copied : g_client_far_skipped);
        if (!len || !in_guest || (dd > kClientNear * kClientNear && !far_ok) ||
            g_client_used >= kClientMaxDraws || g_client_bytes + len > kClientMaxBytes) {
            ++g_stats.client;
            if (len && in_guest && !(g_client_used >= kClientMaxDraws || g_client_bytes + len > kClientMaxBytes)) {
                const uint64_t key = ((uint64_t)client_sum((const uint8_t*)ptr + sum_at, len - sum_at) << 32) | (uint64_t)len;
                auto f = g_static_client.find(key);
                ++(f != g_static_client.end() && f->second.first != g_cache_frame ? g_far_known : g_far_new);
            }
            g_caster = !len ? "client arrays (index range unknown)" : !in_guest ? "client arrays (outside guest memory)"
                     : g_client_used >= kClientMaxDraws || g_client_bytes + len > kClientMaxBytes ? "client arrays (over this frame's budget)"
                     : "client arrays (far from the camera)";
            return;
        }
        if (g_client_used >= g_client_vbo.size()) {
            U b = 0;
            gl.glGenBuffers(1, &b);
            g_client_vbo.push_back(b);
        }
        I was = 0;
        gl.glGetIntegerv(0x8894, &was);  // ARRAY_BUFFER_BINDING
        const U b = g_client_vbo[g_client_used++];
        gl.glBindBuffer(0x8892, b);
        gl.glBufferData(0x8892, (intptr_t)len, ptr, 0x88E0);  // STREAM_DRAW
        gl.glBindBuffer(0x8892, (U)was);
        g_client_bytes += len;
        vbo = (I)b, ptr = nullptr, d.client = true;
        ++g_stats.copied;
        }
    } else {
        if (!enabled_attr || !vbo || (index_type && !ibo)) { ++g_stats.client; g_caster = "client arrays (positions / indices)"; return; }
        gl.glGetVertexAttribiv(loc, 0x8623, &size);
        gl.glGetVertexAttribiv(loc, 0x8625, &type);
        gl.glGetVertexAttribiv(loc, 0x886A, &norm);
        gl.glGetVertexAttribiv(loc, 0x8624, &stride);
        gl.glGetVertexAttribPointerv(loc, 0x8645, &ptr);
    }
    d.mode = mode;
    d.count = count;
    d.index_type = index_type;
    d.first_or_offset = (I)first_or_offset;
    d.vbo = (U)vbo;
    d.model = guest::gl_current_model();
    // models the PC never casts (its shadow pass draws the se_entityshadow_ copies; Dragon Canyon's se_entityshadow_bakeddefinition_cave
    // has 0 triangles - owner, 2026-12-12: "the starting stretch is still black": [castchk] the cave bake 14601e3e 15-35 units over the
    // start road, which the PC video shows in full sun)
    // A/B (2026-12-13, owner: "many roads still basically black"): Dragon Canyon's environment bake's placed pieces (own origin, not the
    // world-space meshes) not cast - [castchk] kept naming pieces such as the one at 6.1 108.3 44.9 over roads all along the track, and the
    // capture's near map was covered nearly whole by one flat caster region
    // (off again 2026-12-13 - owner, recording 19-22-06: "the actual shadow thats supposed to be there from the canyon rock is completely
    // missing", the roads as black as before: not the cause - capture 1976, the ground draws 0 0 0 itself, pcw_ambient_draw)
    if (false && g_env_static && d.model == 0xb25adf2cu && !d.wvp && std::fabs(d.obj[3]) + std::fabs(d.obj[7]) + std::fabs(d.obj[11]) > 1e-3f) { ++g_stats.other; g_caster = "not cast (A/B: environment bake piece)"; return; }
    if (d.model == 0x14601e3eu && strcasecmp(g_track_name.c_str(), "panzerdragoon") == 0) { ++g_stats.other; g_caster = "not cast (the PC's shadow copy of this model is empty)"; return; }
    // (Temple Trouble's main area bake, 5ee0a922 - owner, 2026-12-19: "a shadow thats created by the floating island above the track. on PC it
    // seems to be excluded": [castchk] tap 2884, this model 323 units up toward the sun; the PC has se_entityshadow_ copies of its track,
    // pyramids, statues, roof, tunnel, crow's nests, environment and vegetation, but none of monkeyball_area - on the PC it never casts)
    // (Temple Trouble's colonnade roof - owner, 2026-12-19, skylight pools vanishing / shadows popping as we pass: the environment bake's
    // pieces with their origin over the colonnade not cast; the PC's shadow copy of that roof is cast instead, always (saartplus_build
    // PC_SHADOW_REGION, the track's shadow-only models))
    if (d.model == 0xb25adf2cu && !d.wvp && strcasecmp(g_track_name.c_str(), "monkeyball") == 0 && d.obj[3] > -80.0f && d.obj[3] < 200.0f &&
        d.obj[7] > 55.0f && d.obj[7] < 130.0f && d.obj[11] > 300.0f && d.obj[11] < 620.0f) { ++g_stats.other; g_caster = "not cast (the colonnade roof: the PC's shadow copy instead)"; return; }
    // (Seasonal Shrines' spring and autumn sets - owner, 2026-12-22: "our starting grid is covered in shadow when it shouldnt be. I think the
    // flat bamboo card is casting a shadow": rays from the grid to the spring sun, bambooforest_sway in the way at 68 of 105 points,
    // leaf_sway_shinobi at 87. The PC has se_entityshadow_ copies of the summer set, the vegetation and the trunks, none of these two)
    if ((d.model == 0x4a386045u || d.model == 0x6557ed06u) && strcasecmp(g_track_name.c_str(), "shinobi") == 0) { ++g_stats.other; g_caster = "not cast (the PC has no shadow copy of this season's set)"; return; }
    // (Sunshine Tour's four skies, white sphere and three tube floors - 2026-12-23: domes over the course, capture 3522 (2026-11-10); the PC casts its
    // se_entityshadow_ copies of the town, both studios and the environments, none of these)
    if (strcasecmp(g_track_name.c_str(), "samba") == 0)
        for (uint32_t k : {0x54cc3921u, 0xdaf2f0dfu, 0x335bb699u, 0xe66f1bdbu, 0x1af54ed0u, 0x3ddcecd4u, 0x22eb7e47u, 0xe127994au})
            if (d.model == k) { ++g_stats.other; g_caster = "not cast (the PC has no shadow copy of this model)"; return; }
    // (AfterBurner's flying helicopter, its main rotor - owner, 2026-12-27: "the rotors are static on the shadow where typically there should be no
    // shadow": once it is overhead, out of view, its casters are carried on at their velocity (draw_maps) with their last rotation, so the blades
    // stood still. The two pieces that turn, byte offsets 25020 / 25836; the body casts as before, and so does the parked helicopter, another
    // model (c8a42451) whose blades do stand still)
    if (d.model == kFlyingHelicopter && ((first_or_offset == 25020 && count == 408) || (first_or_offset == 25836 && count == 756)) &&
        strcasecmp(g_track_name.c_str(), "afterburner") == 0) { ++g_stats.other; g_caster = "not cast (the flying helicopter's turning rotor)"; return; }
    if (d.model == 0x5ee0a922u && strcasecmp(g_track_name.c_str(), "monkeyball") == 0) { ++g_stats.other; g_caster = "not cast (the PC has no shadow copy of this model)"; return; }
    d.ibo = (U)ibo;
    d.size = size;
    d.atype = (U)type;
    d.norm = (uint8_t)norm;
    d.stride = stride;
    d.aoff = (intptr_t)ptr;
    if (!d.alpha) {  // a solid swaying caster (palm trunks): the alpha-test program for its sway, nothing discarded
        record_sway(p, d);
        if (d.sway && g_alpha_prog) {
            d.alpha = true, d.tex = 0, d.aref = -1.0f;
            const float id[8] = {1, 0, 0, 0, 0, 1, 0, 0};
            std::memcpy(d.tam, id, sizeof d.tam);
            d.uvbo = d.vbo, d.utype = d.atype, d.usize = 2, d.ustride = d.stride ? d.stride : d.size * 4, d.unorm = d.norm, d.uoff = d.aoff;
        }
    }
    if (g_draws.size() < 8192) g_draws.push_back(d);
    ++g_stats.captured;
    g_caster = d.client ? "captured (CPU positions copied)" : d.alpha ? "captured (alpha-tested)" : "captured";
}

const std::vector<uint16_t>* ibo_data(uint32_t ibo) {  // ([nrmchk]: the indices of a buffer, as 16-bit halves)
    auto it = g_ibo_data.find(ibo);
    return it == g_ibo_data.end() ? nullptr : &it->second;
}
void index_upload(uint32_t ibo, const void* data, size_t offset, size_t bytes, bool whole) {
    if (!ibo) return;
    uint32_t m = 0;
    if (data)
        for (size_t i = 0; i + 1 < bytes; i += 2) {
            uint16_t v;
            std::memcpy(&v, (const uint8_t*)data + i, 2);
            m = std::max<uint32_t>(m, v);
        }
    uint32_t& e = g_ibo_max[ibo];
    e = whole ? m : std::max(e, m);
    // the 16-bit indices themselves (a CPU-array draw's own vertex range: client_range)
    auto& v = g_ibo_data[ibo];
    ++g_ibo_ver[ibo];
    if (whole) v.clear();
    if (data && offset / 2 + bytes / 2 <= (8u << 20)) {
        if (v.size() < offset / 2 + bytes / 2) v.resize(offset / 2 + bytes / 2);
        std::memcpy(v.data() + offset / 2, data, bytes / 2 * 2);
    }
}

// This frame's shadow-map state, from draw_maps for draw_mask.
struct Pending {
    bool ready = false, timed = false, st = false;  // st: the live maps hold moving casters only (static ones in g_st_tex)
    U scene_fb = 0, depth_tex = 0;
    I w = 0, h = 0;
    M4 inv_vp{}, lights[2]{};
    float cam[3] = {};
} g_pending;
size_t g_cached_outside = 0;  // remembered casters outside both cascades (not drawn), last maps
size_t g_cached_behind = 0;   // ... whose shadow cannot reach the camera's view (not drawn), last maps
uint64_t g_caster_set = 0;  // sum of the casters' geometry keys (mixed), last maps
size_t g_caster_count = 0;
int g_stat_captured = 0, g_stat_maps = 0;  // this frame (frame_stats)
bool g_maps_reused = false;  // this frame (maps_reused)

// A track mesh in world coordinates (identity transform): its 'position' is the world origin wherever it stands, so the
// position rules below would judge every one of them by the origin (owner, 2026-11-07, Shibuya: the cascade filter
// dropped 456-827 of its buildings and the shadows popped as at the old cap). Their stand-in position is where the camera
// was when the game last drew them.
// (any rotation / scale: Shibuya's pieces carry a uniform scale of 0.54 or 0.8 with no translation - the identity-only test
// missed them, owner 2026-11-07 'still the same')
bool world_mesh(const M4& o) { return std::fabs(o[3]) < 1e-3f && std::fabs(o[7]) < 1e-3f && std::fabs(o[11]) < 1e-3f; }
// Fixed placed objects as static casters too (owner, 2026-12-11: "do the cache fix" - Ocean View's frame drops: GPU-bound, and only
// 36-38 of its several hundred casters were cached; the PC props (statues, palms, rocks) have object transforms, so every frame
// redrew them): an object instance (geometry + transform) seen at the same transform for kFixedFrames frames (gaps of up to 30
// frames out of view allowed) joins the static set. One that moves is a new instance each frame and never qualifies; one that
// stood still and then starts moving (the rolling stones after the countdown) leaves the set, which redraws the cached maps.
bool written_lately(const Draw& d) {
    auto it = g_buf_written.find(d.vbo);
    return it != g_buf_written.end() && g_cache_frame - it->second < kFixedFrames;
}
uint64_t fixed_key(const Draw& d) {
    if (d.fk_at == g_cache_frame && g_cache_frame) return d.fkc;
    uint64_t x = geo_key(d);
    uint64_t w[6];
    std::memcpy(w, d.obj.data(), 48);
    for (uint64_t v : w) x = mix64(x, v);
    d.fkc = x, d.fk_at = g_cache_frame;
    return x;
}
bool fixed_object(const Draw& d) {
    if (!kFixedStatic || d.client) return false;
    return g_fixed_store.count(fixed_key(d)) > 0;
}
// (gk: geo_key of each caster, made once a frame by draw_maps - it was made up to five times each; what is added to the casters here gets its own)
void fixed_update(std::vector<const Draw*>& casters, std::vector<uint64_t>& gk) {  // once a frame, before the static set is taken
    if (!kFixedStatic) return;
    const uint64_t f = g_cache_frame;
    static FlatSet here;
    here.clear();
    std::vector<std::pair<uint64_t, const Draw*>> pending, others;
    {   // moving geometry (g_mobile_geo), from this frame's drawn instances against last frame's (both sorted by geometry)
        static std::vector<GeoPos> now;
        now.clear();
        for (size_t i = 0; i < casters.size(); ++i) {
            const Draw& d = *casters[i];
            if (d.client || world_mesh(d.obj)) continue;
            now.push_back({gk[i], {d.obj[3], d.obj[7], d.obj[11]}, d.sway});
        }
        std::sort(now.begin(), now.end(), [](const GeoPos& a, const GeoPos& b) { return a.k < b.k; });
        if (g_geo_pos_frame + 1 == f) {
            const std::vector<GeoPos>& was = g_geo_pos_last;
            size_t l0 = 0;
            for (size_t i = 0, j; i < now.size(); i = j) {
                const uint64_t k = now[i].k;
                for (j = i; j < now.size() && now[j].k == k;) ++j;
                while (l0 < was.size() && was[l0].k < k) ++l0;
                size_t l1 = l0;
                while (l1 < was.size() && was[l1].k == k) ++l1;
                if (l0 == l1 || g_mobile_geo.count(k)) continue;
                auto d2 = [](const GeoPos& a, const GeoPos& b) { const float dx = a.p[0] - b.p[0], dy = a.p[1] - b.p[1], dz = a.p[2] - b.p[2]; return dx * dx + dy * dy + dz * dz; };
                for (size_t a = i; a < j; ++a) {
                    float best = 1e30f;
                    size_t from = l0;
                    for (size_t q = l0; q < l1; ++q) {
                        const float x = d2(now[a], was[q]);
                        if (x < best) best = x, from = q;
                    }
                    if (!(best > 1e-4f && best < 144.0f)) continue;
                    // (2026-12-25: a second copy of a prop coming into view near the first was taken for the first one moving, and the prop never
                    // cached again: 60 -> 200 - 240 geometries over a race on AfterBurner / OutRun Bay. The place it "came from" still taken = no
                    // move; and a mover moves three frames running, a copy that leaves as another comes does not. Swaying plants as before: live, so
                    // their shadows go with the leaves)
                    if (!now[a].sway) {
                        bool taken = false;
                        for (size_t o = i; o < j && !taken; ++o) taken = d2(now[o], was[from]) <= 1e-4f;
                        if (taken) continue;
                        GeoMove& gm = g_geo_moves[k];
                        gm.n = gm.frame + 1 == f ? gm.n + 1 : 1, gm.frame = f;
                        if (gm.n < 3) break;
                    }
                    g_mobile_geo.insert(k), g_mobile_new = true;
                    break;
                }
            }
        }
        g_geo_pos_last.swap(now);
        g_geo_pos_frame = f;
        if (g_mobile_new)
            for (auto it = g_fixed_store.begin(); it != g_fixed_store.end();)
                it = g_mobile_geo.count(geo_key(it->second)) ? g_fixed_store.erase(it) : std::next(it);
        g_mobile_new = false;
    }
    for (size_t ci = 0; ci < casters.size(); ++ci) {
        const Draw* dp = casters[ci];
        const Draw& d = *dp;
        if (d.client || world_mesh(d.obj) || g_anim_buffers.count(d.vbo) || g_mobile_geo.count(gk[ci])) continue;
        const uint64_t k = fixed_key(d);
        if (!here.insert(k)) continue;
        if (g_fixed_store.count(k)) continue;
        FixedSeen& e = g_fixed_seen[k];
        if (e.last == 0 || f - e.last > 30 || written_lately(d)) e.first = f;
        e.last = f;
        if (f - e.first >= kFixedFrames && !written_lately(d)) pending.push_back({k, dp});
        else others.push_back({k, dp});
    }
    // a stored object that started moving: its geometry this frame at another transform within 12 units, the stored one not drawn
    if (!g_fixed_store.empty() && !others.empty()) {
        std::unordered_map<uint64_t, std::vector<const Draw*>> by_geo;
        for (auto& o : others) by_geo[geo_key(*o.second)].push_back(o.second);
        for (auto it = g_fixed_store.begin(); it != g_fixed_store.end();) {
            bool moved = false;
            if (!here.count(it->first)) {
                auto g = by_geo.find(geo_key(it->second));
                if (g != by_geo.end())
                    for (const Draw* o : g->second) {
                        const float dx = o->obj[3] - it->second.obj[3], dy = o->obj[7] - it->second.obj[7], dz = o->obj[11] - it->second.obj[11];
                        if (dx * dx + dy * dy + dz * dz < 144.0f) { moved = true; break; }
                    }
            }
            it = moved ? g_fixed_store.erase(it) : std::next(it);
        }
    }
    if (!pending.empty() && (g_fixed_store.empty() || f - g_fixed_admit_frame >= kFixedAdmit) && g_fixed_store.size() < 4096) {
        for (auto& pnd : pending) g_fixed_store.emplace(pnd.first, *pnd.second);
        g_fixed_admit_frame = f;
    }
    for (auto& kv : g_fixed_store)  // kept out of view: in the static maps still
        if (!here.count(kv.first)) kv.second.fkc = kv.first, kv.second.fk_at = f, casters.push_back(&kv.second), gk.push_back(geo_key(kv.second));
    if (f % 600 == 0)
        for (auto it = g_fixed_seen.begin(); it != g_fixed_seen.end();) it = f - it->second.last > 600 ? g_fixed_seen.erase(it) : std::next(it);
}
void fixed_forget_buffer(uint32_t id) {
    for (auto it = g_fixed_store.begin(); it != g_fixed_store.end();)
        it = (it->second.vbo == id || it->second.ibo == id || (it->second.alpha && it->second.uvbo == id)) ? g_fixed_store.erase(it) : std::next(it);
}
bool static_caster(const Draw& d) {
    if (d.st_at == g_st_pass && g_st_pass) return d.st;  // (worked out once a pass, draw_maps)
    return !d.client && !g_anim_buffers.count(d.vbo) && (world_mesh(d.obj) || fixed_object(d));
}
bool kept_all_race(const Cached& e) { return g_keep_world.load() && (world_mesh(e.d.obj) || e.warm); }

bool g_trim_small = false;  // SHADOWS MEDIUM and below: small objects cast nothing in the far map (draw_maps trim_small)
void shadow_sizes() {  // the maps' size for the quality setting and heat; reallocated when it changes
    // (levels since 2026-12-22, owner: "drop them and make the current LOW spec the new HIGH. Maybe keep MEDIUM as VERY HIGH for ipad models":
    // 4 VERY HIGH 2048 / 1536, 3 HIGH 1536 / 1024 (the LOW before), 2 MEDIUM the same maps with small far objects out (g_trim_small),
    // 1 LOW 1024 / 768 and the same out; warm (fair) one level lower, serious two)
    int q = (int)(host_config().shadow_quality + 0.5f);
    const int ab = gl_perf_ab();
    q = ab == 10 ? 2 : ab == 11 ? 1 : q - fps::heat_step();
    q = std::max(1, std::min(4, q));
    const I m = q == 4 ? 2048 : q >= 2 ? 1536 : 1024, dsz = q == 4 ? 1536 : q >= 2 ? 1024 : 768;
    if (g_trim_small != (q <= 2)) {
        g_trim_small = q <= 2;
        st_build_abort();
        g_st_valid[0] = g_st_valid[1] = false;
        g_far_valid = false;
        if (!ab) host_log("[shadows] small far casters " + std::string(g_trim_small ? "left out" : "drawn") + " (level " + std::to_string(q) + ")\n");
    }
    if (m == kMapSize && dsz == kDynSize) return;
    kMapSize = m, kDynSize = dsz;
    for (int c = 0; c < 6; ++c) {
        const U tex = c < 2 ? g_map_tex[c] : c < 4 ? g_dyn_tex[c - 2] : g_dynfar_tex[c - 4];
        if (!tex) continue;
        gl.glBindTexture(0x0DE1, tex);
        gl.glTexImage2D(0x0DE1, 0, 0x1902, c < 2 ? m : dsz, c < 2 ? m : dsz, 0, 0x1902, g_depth_type, nullptr);
        if (g_st_tex[c]) {
            gl.glBindTexture(0x0DE1, g_st_tex[c]);
            gl.glTexImage2D(0x0DE1, 0, 0x1902, c < 2 ? m : dsz, c < 2 ? m : dsz, 0, 0x1902, g_depth_type, nullptr);
        }
        if (g_st_tex2[c]) {
            gl.glBindTexture(0x0DE1, g_st_tex2[c]);
            gl.glTexImage2D(0x0DE1, 0, 0x1902, c < 2 ? m : dsz, c < 2 ? m : dsz, 0, 0x1902, g_depth_type, nullptr);
        }
    }
    st_build_abort();
    g_st_valid[0] = g_st_valid[1] = false;
    g_far_valid = false;
    char b[120];
    std::snprintf(b, sizeof b, "[shadows] quality %d%s: cascades %dx%d, unlit-caster maps %dx%d\n", q,
                  fps::heat_step() > 0 ? " (lower while warm)" : "", m, m, dsz, dsz);
    host_log(b);
}
void shadowcasters_upload() {
    std::vector<uint8_t> m;
    {
        std::lock_guard<std::mutex> lk(g_shc_mu);
        if (!g_shc_dirty) return;
        g_shc_dirty = false;
        m.swap(g_shc_pending);
    }
    if (!g_shc_bufs.empty()) gl.glDeleteBuffers((I)g_shc_bufs.size(), g_shc_bufs.data());
    g_shc_bufs.clear(), g_shc_draws.clear();
    {   // (+ per-track shade boxes: the interiors in shade at any distance, as the moon set's PC box - owner, 2026-12-19, Samba Studios' first
        // studio: "I can still see shadows drawing in ... Is there any way we can handle the shadows in there how the moon area does": the PC's
        // kong shadow model's roof, y 81 - 216 over x -609..-275, z 257..617 - its extent as the box)
        std::lock_guard<std::mutex> lk(g_shc_box_mu);
        g_shc_boxes.clear(), g_shc_tris.clear(), g_shc_roof.clear();
        for (const auto& b : kShadeBoxes)
            if (strcasecmp(g_track_name.c_str(), b.track) == 0) g_shc_boxes.push_back({b.mn[0], b.mn[1], b.mn[2], b.mx[0], b.mx[1], b.mx[2]});
    }
    if (m.size() < 16 || std::memcmp(m.data(), "SHC1", 4) != 0) return;
    uint32_t n = 0;
    std::memcpy(&n, m.data() + 4, 4);
    size_t o = 8, tt = 0;
    I was_ab = 0, was_eb = 0;
    gl.glGetIntegerv(0x8894, &was_ab);
    gl.glGetIntegerv(0x8895, &was_eb);
    for (uint32_t c = 0; c < n && o + 8 <= m.size(); ++c) {
        uint32_t nv = 0, ni = 0;
        std::memcpy(&nv, m.data() + o, 4), std::memcpy(&ni, m.data() + o + 4, 4);
        o += 8;
        const size_t vb = (size_t)nv * 12, ib = (size_t)ni * 2, pad = (ni & 1) ? 2 : 0;
        if (o + vb + ib + pad > m.size()) break;
        U b[2] = {0, 0};
        gl.glGenBuffers(2, b);
        gl.glBindBuffer(0x8892, b[0]);
        gl.glBufferData(0x8892, (intptr_t)vb, m.data() + o, 0x88E4);
        gl.glBindBuffer(0x8893, b[1]);
        gl.glBufferData(0x8893, (intptr_t)ib, m.data() + o + vb, 0x88E4);
        g_shc_bufs.push_back(b[0]), g_shc_bufs.push_back(b[1]);
        Draw d{};
        d.mode = 4, d.index_type = 0x1403, d.vbo = b[0], d.ibo = b[1], d.atype = 0x1406;
        d.count = (I)ni, d.size = 3, d.stride = 12;
        d.obj = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
        g_shc_draws.push_back(d);
        if (nv == 8) {  // a closed box (Samba Studios' moon set, e7e7ec37): everything in it is in its shade
            std::array<float, 6> bx = {1e30f, 1e30f, 1e30f, -1e30f, -1e30f, -1e30f};
            for (uint32_t v = 0; v < nv; ++v) {
                float q[3];
                std::memcpy(q, m.data() + o + 12 * v, 12);
                for (int a = 0; a < 3; ++a) bx[a] = std::min(bx[a], q[a]), bx[3 + a] = std::max(bx[3 + a], q[a]);
            }
            std::lock_guard<std::mutex> lk(g_shc_box_mu);
            g_shc_boxes.push_back(bx);
        }
        {
            std::lock_guard<std::mutex> lk(g_shc_box_mu);
            for (uint32_t k = 0; k + 2 < ni; k += 3) {
                std::array<float, 9> t{};
                bool ok = true;
                for (int c3 = 0; c3 < 3; ++c3) {
                    uint16_t vi = 0;
                    std::memcpy(&vi, m.data() + o + vb + 2 * (k + (uint32_t)c3), 2);
                    if (vi >= nv) { ok = false; break; }
                    std::memcpy(&t[(size_t)c3 * 3], m.data() + o + 12 * (size_t)vi, 12);
                }
                if (ok) g_shc_tris.push_back(t);
            }
        }
        o += vb + ib + pad, tt += ni / 3;
    }
    gl.glBindBuffer(0x8892, (U)was_ab);
    gl.glBindBuffer(0x8893, (U)was_eb);
    host_log("[shadows] track " + g_track_name + ": " + std::to_string(tt) + " triangles of the scene's shadow-only models cast\n");
}

bool warming() { return g_cache_frame - g_track_start < kWarmFrames; }

// [castchk] checker (owner, 2026-12-12, Dragon Canyon: open road black where the PC video has it in sun; [effectstep]: the composite takes
// those points to full shadow, sun share 0.4-0.9): at the dark points ([darkchk], gles_host dark_points) on the audit frames, which caster
// the shadow map holds there. Every caster of this frame drawn once more into an ID map (RGBA8: r g = list index + 1, b a = depth) with
// the cascade's matrix; at each point's texel: the caster, its depth against the receiver's, and where the occluder sits in the world.
// (alpha-tested casters drawn solid here)
const char* kFsCastId = R"(
precision highp float;
uniform vec2 u_id;
uniform float u_rz;  // the receiver's depth: only casters between it and the sun (the first occluder above it, not the topmost)
void main() { if (gl_FragCoord.z >= u_rz) discard; float z = gl_FragCoord.z * 255.0; float hi = floor(z); gl_FragColor = vec4(u_id, hi / 255.0, z - hi); }
)";
U g_cid_prog = 0, g_cid_fb = 0, g_cid_tex = 0, g_cid_dtex = 0;
bool g_cid_failed = false;
void cast_check(const std::vector<const Draw*>& casters, const M4 lights[2], const M4& inv_vp, int size) {
    float pts[5][2];
    const uint64_t f = gl_frame_count();
    int n = 0;
    float tpx = -1.0f, tpy = -1.0f;
    const bool tap = f + 1 == host_config().gl_trace_frame && guest::gl_tap_point(tpx, tpy);
    if (tap) {  // (+ the owner's tap: the caster over the tapped pixel - 2026-12-15, the canyon cracks unshadowed with the rim pieces cast)
        float fl[4];
        buffer_flip(fl);
        const float yb = 1.0f - tpy;
        pts[0][0] = tpx, pts[0][1] = fl[1] < 0.0f ? 1.0f - yb : yb;
        n = 1;
        size_t env = 0;
        for (const Draw* dp : casters) env += dp->model == 0xb25adf2cu;
        host_log("[castchk] frame " + std::to_string(f) + ": the tapped pixel; casters " + std::to_string(casters.size()) + ", of them environment pieces " + std::to_string(env) + "\n");
    } else if (f == g_castchk_frame) {  // a requested frame (autorace's start-stretch picture): four spots on the road ahead
        static const float kRoad[4][2] = {{0.5f, 0.3f}, {0.25f, 0.3f}, {0.3f, 0.4f}, {0.5f, 0.15f}};
        // (screen spots from the bottom; the scene image is stored upside down against the screen when its flip is -1 - the requested
        // points of runs 1212z / 1213a came out 19-82 units up: the mirrored spots)
        float fl[4];
        buffer_flip(fl);
        for (int k = 0; k < 4; ++k) pts[k][0] = kRoad[k][0], pts[k][1] = fl[1] < 0.0f ? 1.0f - kRoad[k][1] : kRoad[k][1];
        n = 4;
        host_log("[castchk] frame " + std::to_string(f) + ": requested - the road ahead\n");
    } else {
        return;  // (the periodic run on the darkest cells off - owner, 2026-12-15: 0.5-1.5 s hitches every 1200 frames; taps and requests only)
    }
    if ((n <= 1 && !tap) || g_cid_failed || !host_config().racing_now) return;
    float depth[5];
    for (int k = 0; k < n; ++k) depth[k] = pcwater::probe_depth(pts[k][0], pts[k][1]);
    if (!g_cid_prog) {
        g_cid_prog = link(kVsDepth, kFsCastId);
        if (!g_cid_prog) { g_cid_failed = true; host_log("[castchk] off: program failed\n"); return; }
    }
    if (!g_cid_fb) {
        gl.glGenTextures(1, &g_cid_tex);
        gl.glBindTexture(0x0DE1, g_cid_tex);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glTexImage2D(0x0DE1, 0, 0x1908, size, size, 0, 0x1908, 0x1401, nullptr);
        gl.glGenTextures(1, &g_cid_dtex);
        gl.glBindTexture(0x0DE1, g_cid_dtex);
        gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
        gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        gl.glTexImage2D(0x0DE1, 0, 0x1902, size, size, 0, 0x1902, g_depth_type, nullptr);
        gl.glGenFramebuffers(1, &g_cid_fb);
        gl.glBindFramebuffer(0x8D40, g_cid_fb);
        gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_cid_tex, 0);
        gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, g_cid_dtex, 0);
        if (gl.glCheckFramebufferStatus(0x8D40) != 0x8CD5) { g_cid_failed = true; host_log("[castchk] off: ID map incomplete\n"); return; }
        host_log("[castchk] on: " + std::to_string(size) + "x" + std::to_string(size) + " ID map\n");
    }
    float flip[4];
    buffer_flip(flip);
    const I m_loc = gl.glGetUniformLocation(g_cid_prog, "u_m"), id_loc = gl.glGetUniformLocation(g_cid_prog, "u_id"), rz_loc = gl.glGetUniformLocation(g_cid_prog, "u_rz");
    float clear_col[4] = {0, 0, 0, 0}, clear_d = 1.0f;
    gl.glGetFloatv(0x0C22, clear_col);  // COLOR_CLEAR_VALUE / DEPTH_CLEAR_VALUE: given back below (the game's own clears)
    gl.glGetFloatv(0x0B73, &clear_d);
    struct Back { float* c; float* d; ~Back() { gl.glClearColor(c[0], c[1], c[2], c[3]), gl.glClearDepthf(*d), gl.glDepthFunc(0x0203); } } back{clear_col, &clear_d};
    char b[700];
    for (int k = 0; k < n; ++k) {
        if (depth[k] < 0.0f) { host_log("[castchk] frame " + std::to_string(f) + " point " + std::to_string(k) + ": no scene depth\n"); continue; }
        const auto wq = xform(inv_vp, (pts[k][0] * 2 - 1) * flip[0], (pts[k][1] * 2 - 1) * flip[1], (depth[k] * 2 - 1) * flip[2], flip[3]);
        if (!(std::fabs(wq[3]) > 1e-9f)) continue;
        const float P[3] = {wq[0] / wq[3], wq[1] / wq[3], wq[2] / wq[3]};
        int c = -1;
        float lc[3] = {};
        for (int ci = 0; ci < 2 && c < 0; ++ci) {
            const M4& L = lights[ci];
            for (int r = 0; r < 3; ++r) lc[r] = L[r * 4] * P[0] + L[r * 4 + 1] * P[1] + L[r * 4 + 2] * P[2] + L[r * 4 + 3];
            if (std::fabs(lc[0]) < 0.999f && std::fabs(lc[1]) < 0.999f && std::fabs(lc[2]) <= 1.0f) c = ci;
        }
        if (c < 0) {
            std::snprintf(b, sizeof b, "[castchk] frame %llu point %d uv %.2f %.2f world %.1f %.1f %.1f: outside both cascades\n", (unsigned long long)f, k, pts[k][0], pts[k][1], P[0], P[1], P[2]);
            host_log(b);
            continue;
        }
        {  // the ID map for cascade c and this receiver: the farthest caster depth short of it (GEQUAL from 0)
            gl.glBindFramebuffer(0x8D40, g_cid_fb);
            gl.glViewport(0, 0, size, size);
            gl.glDisable(0x0BE2), gl.glDisable(0x0C11), gl.glDisable(0x0B44), gl.glDisable(0x8037);
            gl.glEnable(0x0B71), gl.glDepthFunc(0x0206), gl.glDepthMask(1), gl.glColorMask(1, 1, 1, 1);
            gl.glClearColor(0, 0, 0, 0), gl.glClearDepthf(0.0f);
            gl.glClear(0x4100);
            gl.glUseProgram(g_cid_prog);
            gl.glUniform1f(rz_loc, (lc[2] * 0.5f + 0.5f) - 0.002f);  // (a small bias: the receiver's own surface left out)
            gl.glDisableVertexAttribArray(1), gl.glDisableVertexAttribArray(2);
            gl.glEnableVertexAttribArray(0);
            for (size_t i = 0; i < casters.size() && i < 65534; ++i) {
                const Draw& d = *casters[i];
                const M4 m = mul(lights[c], d.obj);
                gl.glUniformMatrix4fv(m_loc, 1, 0, m.data());
                const float idv[2] = {(float)((i + 1) & 255) / 255.0f, (float)((i + 1) >> 8) / 255.0f};
                gl.glUniform2fv(id_loc, 1, idv);
                gl.glBindBuffer(0x8892, d.vbo);
                gl.glVertexAttribPointer(0, d.size, d.atype, d.norm, d.stride, (const void*)d.aoff);
                if (d.index_type) {
                    gl.glBindBuffer(0x8893, d.ibo);
                    gl.glDrawElements(d.mode, d.count, d.index_type, (const void*)(intptr_t)d.first_or_offset);
                } else {
                    gl.glDrawArrays(d.mode, d.first_or_offset, d.count);
                }
            }
        }
        const int tx = std::min(size - 1, std::max(0, (int)((lc[0] * 0.5f + 0.5f) * size))), ty = std::min(size - 1, std::max(0, (int)((lc[1] * 0.5f + 0.5f) * size)));
        uint8_t px[4] = {};
        gl.glBindFramebuffer(0x8D40, g_cid_fb);
        gl.glReadPixels(tx, ty, 1, 1, 0x1908, 0x1401, px);
        const int id = px[0] | (px[1] << 8);
        const float oz = (px[2] + px[3] / 255.0f) / 255.0f * 2.0f - 1.0f;  // the occluder's light-space depth (NDC)
        const M4& L = lights[c];
        const float r2 = L[8] * L[8] + L[9] * L[9] + L[10] * L[10];
        const float dist = r2 > 0 ? (lc[2] - oz) / std::sqrt(r2) : 0.0f;
        const float O[3] = {P[0] - L[8] * (lc[2] - oz) / r2, P[1] - L[9] * (lc[2] - oz) / r2, P[2] - L[10] * (lc[2] - oz) / r2};
        if (id == 0 || id > (int)casters.size()) {
            std::snprintf(b, sizeof b, "[castchk] frame %llu point %d uv %.2f %.2f world %.1f %.1f %.1f cascade %d: no caster at its texel (%d %d)\n",
                          (unsigned long long)f, k, pts[k][0], pts[k][1], P[0], P[1], P[2], c, tx, ty);
            host_log(b);
            continue;
        }
        const Draw& d = *casters[id - 1];
        const bool shc = !g_shc_draws.empty() && &d >= &g_shc_draws.front() && &d <= &g_shc_draws.back();
        const char* cls = d.alpha ? "alpha-tested" : static_caster(d) ? (world_mesh(d.obj) ? "track mesh (world space)" : "fixed object") : d.dyn ? "unlit object" : "other object";
        std::snprintf(b, sizeof b, "[castchk] frame %llu point %d uv %.2f %.2f world %.1f %.1f %.1f cascade %d: caster #%d of %zu %s%s model %08x, %d indices, origin %.1f %.1f %.1f, vbo %u ibo %u offset %d; "
                      "first occluder %.1f units toward the sun at %.1f %.1f %.1f%s\n",
                      (unsigned long long)f, k, pts[k][0], pts[k][1], P[0], P[1], P[2], c, id - 1, casters.size(), cls, shc ? " (shadow-only model)" : "", d.model,
                      d.count, d.obj[3], d.obj[7], d.obj[11], d.vbo, d.ibo, d.first_or_offset, dist, O[0], O[1], O[2], dist < 0.5f ? " (at the surface itself)" : "");
        host_log(b);
    }
}
void draw_maps(U scene_fb, U depth_tex, I w, I h, const float* view_proj) {
    PerfScope perf_(kPerfShadowMaps);  // (hitch breakdown)
    // checker (owner, 2026-11-22: a 113 ms shadow-map frame mid-race, the shadow camera jumping 148-217 units nearby): a pass over
    // 20 ms logs its parts - caster list (incl. the remembered ones), static-cache decision, the cascades' drawing
    const auto sp_t0 = std::chrono::steady_clock::now();
    g_applied = true;
    g_pending.ready = false;
    const bool no_maps = host_config().sun_only;
    if (((g_track_off_always && g_track_off) || g_karts_only.load() || no_maps) && enabled() && view_proj) {  // no maps on this track, but its sun lights it: without this the direction stayed the last menu's or
        float dir[3] = {0.0f, -1.0f, 0.0f};               // track's (Dream Valley, 2026-12-23)
        const bool game = game_sun_dir(dir);
        if (gl_season_sun_dir(dir) || game) {
            std::lock_guard<std::mutex> lk(g_sun_mu);
            std::memcpy(g_sun_used, dir, sizeof dir);
            g_sun_known = true;
        }
    }
    if (no_maps && enabled() && view_proj && g_dkc_have && !g_track_off) {  // (only the camera, for the cells' lookup)
        float cam[3];
        if (invert_view_proj(view_proj, g_pending.inv_vp.data(), cam)) g_pending.ready = true;
    }
    if (no_maps || !enabled() || g_track_off || !view_proj || g_draws.empty() || gl_perf_ab() == 7) return;
    // A frame where the game did not advance (owner, 2026-11-08: every flicker frame had the car in exactly the spot of the
    // frame before; the game clock, gCameraPositionTime.w, unchanged): nothing moved, so the last frame's maps (still in
    // the textures) and their matrices are used again instead of being rebuilt from this frame's draws.
    // (The clock kept running on those frames - log 1108_frz2: no frozen racing frame by it - while the owner's frame pairs
    // show the camera and every object in place: frozen = the game's camera position exactly as the last maps'.)
    static float last_t[3] = {1e30f, 1e30f, 1e30f};
    static Pending last_good;
    static bool have_good = false;
    float gt[3] = {0, 0, 0};
    const bool have_t = gl_game_camera(gt);
    if (have_t && have_good && gt[0] == last_t[0] && gt[1] == last_t[1] && gt[2] == last_t[2] && last_good.scene_fb == scene_fb &&
        last_good.w == w && last_good.h == h) {
        g_pending = last_good;
        g_pending.ready = true, g_pending.timed = false, g_pending.depth_tex = depth_tex;
        g_maps_reused = true;
        static int logged = 0;
        if (logged++ < 40) {
            char b[120];
            std::snprintf(b, sizeof b, "[shadows] camera unchanged (frame %llu): last frame's shadow maps reused\n", (unsigned long long)gl_frame_count());
            host_log(b);
        }
        return;
    }
    const HostConfig& cfg = host_config();
    M4 vp, inv_vp;
    std::memcpy(vp.data(), view_proj, 64);
    if (!inverse(vp, inv_vp)) return;
    // camera position and view direction from the inverse view-projection
    auto n = xform(inv_vp, 0, 0, -1, 1), fpt = xform(inv_vp, 0, 0, 0.5f, 1);
    float cam[3] = {n[0] / n[3], n[1] / n[3], n[2] / n[3]}, far_pt[3] = {fpt[0] / fpt[3], fpt[1] / fpt[3], fpt[2] / fpt[3]};
    g_last_cam[0] = cam[0], g_last_cam[1] = cam[1], g_last_cam[2] = cam[2];  // (CPU-position casters: kClientNear)
    float fwd[3] = {far_pt[0] - cam[0], far_pt[1] - cam[1], far_pt[2] - cam[2]};
    float fl = std::sqrt(fwd[0] * fwd[0] + fwd[1] * fwd[1] + fwd[2] * fwd[2]);
    if (!(fl > 1e-4f)) return;
    for (float& v : fwd) v /= fl;
    {   // self-check (owner, 2026-11-08: one-frame flicker - sunlight blocked over the near cascade's area, straight-edged):
        // the camera the shadows are built from (inverse of the frame's view-projection) against the game's own camera
        // position, and one-frame jumps of it. Logged with the frame number.
        static float prev[3] = {0, 0, 0};
        static bool have = false;
        static int logged = 0;
        float g[3];
        const float jump = have ? std::sqrt((cam[0] - prev[0]) * (cam[0] - prev[0]) + (cam[1] - prev[1]) * (cam[1] - prev[1]) + (cam[2] - prev[2]) * (cam[2] - prev[2])) : 0.0f;
        float off = -1.0f;
        if (gl_game_camera(g)) off = std::sqrt((cam[0] - g[0]) * (cam[0] - g[0]) + (cam[1] - g[1]) * (cam[1] - g[1]) + (cam[2] - g[2]) * (cam[2] - g[2]));
        // a camera cut (owner, 2026-12-15: "during race start where its panning over different scenes of the map, shadows load in a second after
        // the scene switch"; [cutchk] frame 924, a jump of 799: the boxes still held at the old place, static maps valid for it - the new view
        // outside them until a background rebuild 5-10 frames on): the boxes and static maps rebuilt at once, as at a race's load
        if (jump > 100.0f) {
            st_build_abort();
            g_st_valid[0] = g_st_valid[1] = false, g_hold_ok[0] = g_hold_ok[1] = false;
        }
        if ((jump > 15.0f || off > 3.0f || !std::isfinite(cam[0] + cam[1] + cam[2] + fwd[0] + fwd[1] + fwd[2])) && logged < 200) {
            ++logged;
            char b[200];
            std::snprintf(b, sizeof b, "[shadows] camera check frame %llu: shadow camera %.1f %.1f %.1f, jump %.1f, off the game's camera %.1f\n",
                          (unsigned long long)gl_frame_count(), cam[0], cam[1], cam[2], jump, off);
            host_log(b);
        }
        std::memcpy(prev, cam, sizeof prev);
        have = true;
    }
    // cascades: near box (sharp) just ahead of the camera around the player, far box for the scenery beyond
    float dir[3] = {cfg.shadow_dir[0], cfg.shadow_dir[1], cfg.shadow_dir[2]};
    if (g_overhead_sun.load()) {
        dir[0] = 0.0f, dir[1] = -1.0f, dir[2] = 0.0f;
    } else if (!cfg.shadow_dir_from_game || !game_sun_dir(dir)) {
        float dl = std::sqrt(dir[0] * dir[0] + dir[1] * dir[1] + dir[2] * dir[2]);
        for (float& v : dir) v /= dl;
    }
    gl_season_sun_dir(dir);  // Shinobi's summer / autumn sun (gles_host.cpp season_fog); the game's otherwise
    // Menus (no track: character select, owner 2026-11-24 "add the character shadows on the character select screen"): the
    // fixed world direction put the racer's shadows where the camera does not see them (checker: maps, strength 0.70, per-pixel
    // and tags all on, 11-38 casters). A key light from the camera's side instead: from above, a little to the left of and
    // behind the viewer - the shadows fall down, right and away across the racer.
    if (g_track_name.empty()) {
        float rx = fwd[2], rz = -fwd[0];  // a horizontal side vector (which side depends on the game's handedness; flip both signs to swap)
        const float rl = std::sqrt(rx * rx + rz * rz);
        if (rl > 1e-4f) {
            rx /= rl, rz /= rl;
            float hx = fwd[0], hz = fwd[2];
            const float hl = std::sqrt(hx * hx + hz * hz);
            if (hl > 1e-4f) hx /= hl, hz /= hl;
            float d[3] = {0.45f * rx + 0.35f * hx, -0.82f, 0.45f * rz + 0.35f * hz};
            const float dl = std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
            for (int i = 0; i < 3; ++i) dir[i] = d[i] / dl;
        }
    }
    for (const SunElevation& se : kSunElevation) {
        if (strcasecmp(g_track_name.c_str(), se.track) != 0) continue;
        const float h = std::sqrt(dir[0] * dir[0] + dir[2] * dir[2]);
        if (h > 1e-4f) {
            const float e = se.degrees * 3.14159265f / 180.0f, k = std::cos(e) / h;
            dir[0] *= k, dir[2] *= k, dir[1] = -std::sin(e);
            static std::string logged;
            if (logged != g_track_name) {
                logged = g_track_name;
                host_log("[shadows] track " + g_track_name + ": sun elevation set to " + std::to_string((int)se.degrees) + " degrees\n");
            }
        }
    }
    {   // the run-time sun lighting (gles_host.cpp sunlit_update) lights with the same direction
        std::lock_guard<std::mutex> lk(g_sun_mu);
        std::memcpy(g_sun_used, dir, sizeof dir);
        g_sun_known = true;
    }
    // far box 100 -> 250 radius, centred 66 -> 200 ahead (owner, 2026-10-26: shadows drew in too close, trees up ahead
    // had none): reaches ~450 units ahead; with the 3072 maps ~6 texels per unit there (soft, at that distance)
    // near (sharp) box: HostConfig::shadow_near radius, centred 3/4 of it ahead (was 16 / 12: the shadows turned sharp
    // only right at the kart, owner 2026-10-27); far: 252 / 198 at the default range 60
    const float rn = cfg.shadow_near > 0.0f ? cfg.shadow_near : cfg.shadow_range * 0.27f;
    const float fsc = g_far_scale.load();
    float radius[2] = {rn, cfg.shadow_range * 4.2f * fsc};
    float ahead[2] = {rn * 0.75f, cfg.shadow_range * 3.3f * fsc};
    // (Dragon Canyon - owner, 2026-12-15, "do the 2 shadow savings": shadows fade out 240-320 units from the camera (gl_ssao u_sfade), so the
    // far box fitted to that: centred 100 ahead, radius 290 - every visible point to 320 inside, 60 degrees off the view included - instead
    // of ~257 / 330 that reached ~590 ahead; ~23 % less area: sharper far shadows, fewer casters in it)
    // (320 / 110, was 290 / 100 - owner: shadows "seem to pop again instead of drawing smoothly but not always": the box holds still and
    // jumps 0.17 of its radius, so before a jump the camera stood ~50 past its centre and a point 300 out 60 degrees off the view fell just
    // outside 290; 320 keeps it inside at the worst moment)
    if (g_env_static) radius[1] = 320.0f, ahead[1] = 110.0f;
    M4 lights[2];
    // static-shadow cache: the boxes hold still (see g_st_tex)
    const bool st_on = cfg.shadow_cache && g_blit && !g_st_failed;
    bool st_moved[2] = {false, false};
    if (!st_on) g_st_valid[0] = g_st_valid[1] = false, g_hold_ok[0] = g_hold_ok[1] = false;
    if (st_on && std::fabs(dir[0] - g_st_dir[0]) + std::fabs(dir[1] - g_st_dir[1]) + std::fabs(dir[2] - g_st_dir[2]) > 1e-4f) {
        if (g_st_valid[0] || g_st_valid[1]) ++g_stc.sun;
        g_st_valid[0] = g_st_valid[1] = false, g_hold_ok[0] = g_hold_ok[1] = false;
        std::memcpy(g_st_dir, dir, sizeof g_st_dir);
        st_build_abort();
    }
    // a background rebuild finished last frame: its maps become the front ones (and the box moves with them)
    if (st_on)
        for (int c = 0; c < 2; ++c) {
            StBuild& b = g_stb[c];
            if (!b.done) continue;
            for (int k : {c, 2 + c, 4 + c}) std::swap(g_st_tex[k], g_st_tex2[k]), std::swap(g_st_fb[k], g_st_fb2[k]);
            if (b.moved) {
                for (int i = 0; i < 3; ++i) g_hold_c[c][i] = b.hold[i];
                g_hold_r[c] = b.r, g_hold_ok[c] = true;
            }
            g_st_hash[c] = b.hash, g_st_valid[c] = true, g_st_frame[c] = g_cache_frame;
            g_front_keys[c].swap(b.keys);
            ++g_stc.redraw[c];
            b = StBuild{};
        }
    bool start_move[2] = {false, false};
    {
        float ct[2][3], dist[2] = {0, 0};
        bool want[2] = {false, false};
        for (int c = 0; c < 2; ++c) {
            for (int i = 0; i < 3; ++i) ct[c][i] = cam[i] + fwd[i] * ahead[c] * (st_on ? kHoldAheadK[c] : 1.0f);
            if (!st_on) continue;
            if (g_hold_ok[c] && g_hold_r[c] == radius[c]) {
                const float x = ct[c][0] - g_hold_c[c][0], y = ct[c][1] - g_hold_c[c][1], z = ct[c][2] - g_hold_c[c][2];
                dist[c] = std::sqrt(x * x + y * y + z * z);
                want[c] = dist[c] > kHoldLeadC[c] * radius[c];
            } else {
                want[c] = true, dist[c] = 1e30f;
            }
        }
        if (want[0] && want[1] && g_hold_ok[0] && g_hold_ok[1] && dist[1] < 1.5f * kHoldLeadC[1] * radius[1]) want[1] = false, ++g_stc.deferred;
        for (int c = 0; c < 2; ++c) {
            if (!st_on) {
                lights[c] = light_matrix(ct[c], dir, radius[c]);
                continue;
            }
            // (a camera cut, the new box clear of the old one: redrawn at once - in the background the old place's maps stayed for some frames)
            const bool cut = g_ab_casters && want[c] && dist[c] > 2.0f * radius[c];
            if (cut) g_stb[c] = StBuild{};
            if (want[c] && !cut && kStBackground && g_st_valid[c] && g_hold_ok[c] && g_hold_r[c] == radius[c]) {
                // (in the background: the new box's matrix for the back maps; this box until they swap)
                if (!g_stb[c].active) {
                    StBuild& b = g_stb[c];
                    for (int i = 0; i < 3; ++i) b.hold[i] = ct[c][i] + fwd[i] * kHoldAhead * radius[c];
                    b.r = radius[c], b.moved = true, b.light = light_matrix(b.hold, dir, radius[c]);
                    start_move[c] = true;
                    ++g_stc.moved[c];
                }
            } else if (want[c]) {
                for (int i = 0; i < 3; ++i) g_hold_c[c][i] = ct[c][i] + fwd[i] * kHoldAhead * radius[c];
                static uint64_t nj = 0;
                if (c == 1 && nj++ % 200 == 0) {
                    char b[160];
                    std::snprintf(b, sizeof b, "[shadows] far box centre %.0f above the camera, %.0f ahead (radius %.0f)\n",
                                  g_hold_c[1][1] - cam[1], ahead[1] + kHoldAhead * radius[1], radius[1]);
                    host_log(b);
                }
                g_hold_ok[c] = true, g_hold_r[c] = radius[c], st_moved[c] = true;
            }
            lights[c] = light_matrix(g_hold_c[c], dir, radius[c]);
        }
    }
    // the far cascade was redrawn every other frame (in between, the mask used the matrix it was drawn with): a fast
    // caster's shadow then jumped at 30 Hz - Afterburner's low jet flyover after GO, its large shadow flashing across the
    // deck (owner's recording, 2026-11-03). Now every frame (the two maps measured 1.6-4 ms together).
    // Every other frame again while the phone is warm (fps::heat_step), the flash coming back only then.
    // (owner, 2026-11-08: heavy flicker again once the phone turned warm, 3.6 min into a Shinobi run, after the cache
    // overflow was fixed: the every-other-frame far cascade, the 2026-11-03 flash. Every frame always now; heat is met by
    // the smaller maps instead - shadow_sizes, one quality level lower while warm.)
    const bool draw_far = true;
    if (draw_far) g_far_light = lights[1];
    else lights[1] = g_far_light;

    Saved s;
    save(s);
    shadow_sizes();
    // HostConfig::ssao_timing: one frame in 600, GPU time of the passes (glFinish around them; the sync itself forces a
    // store/reload of the scene on tile-based GPUs, so the mask figure includes that)
    const bool timed = gl_gpu_timers() && g_frames % 600 == 300;
    std::chrono::steady_clock::time_point t0;
    if (timed) {
        gl.glFinish();
        t0 = std::chrono::steady_clock::now();
    }
    if (!g_depth_prog && !create_resources()) {
        g_failed = true;
        restore(s);
        host_log("[shadows] disabled: resource creation failed\n");
        return;
    }
    // shadow maps: the captured opaque geometry, depth only, from the sun, once per cascade
    gl.glViewport(0, 0, kMapSize, kMapSize);
    gl.glColorMask(0, 0, 0, 0);
    gl.glDisable(0x0BE2);
    gl.glDisable(0x0B44);
    gl.glDisable(0x0C11);
    gl.glDisable(0x0B90);
    gl.glEnable(0x0B71);
    gl.glDepthFunc(0x0203);  // LEQUAL
    gl.glDepthMask(1);
    gl.glClearDepthf(1.0f);
    gl.glEnable(0x8037);     // POLYGON_OFFSET_FILL: slope-scaled bias against acne
    gl.glPolygonOffset(2.0f, 4.0f);
    gl.glUseProgram(g_depth_prog);
    gl.glBindVertexArrayOES(g_vao);
    shadowcasters_upload();  // (our VAO bound: its index buffer binding is ours)
    gl.glEnableVertexAttribArray(0);
    I m_loc = gl.glGetUniformLocation(g_depth_prog, "u_m");
    // this frame's casters (object -> world), then the remembered static ones that are out of view
    std::vector<const Draw*> casters;
    static std::vector<uint64_t> gk;  // geo_key of each
    casters.reserve(g_draws.size() + 256);
    {
        ++g_cache_frame;
        // entries not yet matched this frame, by geometry: spans of cg_e (the cache's order within each)
        struct CandE { uint64_t id; Cached* e; };
        struct CandS { uint32_t at, n; };
        static FlatMap cg_of;
        static std::vector<CandE> cg_e;
        static std::vector<CandS> cg_s;
        static std::vector<uint32_t> cg_g;
        cg_of.clear(), cg_s.clear(), cg_g.clear();
        if (!g_cache_list_ok) {
            g_cache_list.clear();
            for (auto& kv : g_cache)
                if (!kv.second.uni) g_cache_list.push_back({kv.second.geo, kv.first, &kv.second});
        }
#ifdef SH_CHECK
        {
            size_t i = 0, bad = 0;
            for (auto& kv : g_cache)
                if (!kv.second.uni) { if (i >= g_cache_list.size() || g_cache_list[i].geo != kv.second.geo || g_cache_list[i].id != kv.first || g_cache_list[i].e != &kv.second) ++bad; ++i; }
            g_shchk[0] += i, g_shchk[1] += bad + (i != g_cache_list.size());
        }
#endif
        g_cache_list_ok = false;  // (this pass changes the cache; its sweep below makes the next list)
        for (const CacheRef& cr : g_cache_list) {
            bool fresh;
            uint32_t& gi = cg_of.at(cr.geo, fresh);
            if (fresh) gi = (uint32_t)cg_s.size(), cg_s.push_back({0, 0});
            ++cg_s[gi].n, cg_g.push_back(gi);
        }
        {
            uint32_t at = 0;
            for (CandS& sp : cg_s) sp.at = at, at += sp.n, sp.n = 0;
            cg_e.resize(at);
            size_t i = 0;
            for (const CacheRef& cr : g_cache_list) { CandS& sp = cg_s[cg_g[i++]]; cg_e[sp.at + sp.n++] = {cr.id, cr.e}; }
        }
        for (Draw& d : g_draws) {
            if (d.wvp) d.obj = mul(inv_vp, d.obj), d.wvp = false;
            if (d.client) {  // this frame's copy of CPU positions: drawn now, never remembered
                casters.push_back(&d);
                continue;
            }
            // static track mesh: its one entry (ranges), drawn below. Alpha-tested ones too (owner's Ocean View race,
            // 2026-11-16: the shadow cost checker's alpha-tested class grew from 170k to 793k triangles, 2.4 -> 8.6 ms,
            // over one lap - the vegetation bake drawn in per-frame index ranges, each range its own entry kept 60 s, the
            // overlapping ones drawing the same foliage again and again)
            if (world_mesh(d.obj)) {
                const uint64_t mk = mesh_key(d);
                auto u = g_uni.find(mk);
                uint64_t id;
                if (u != g_uni.end() && g_cache.count(u->second)) {
                    id = u->second;
                } else {
                    id = g_cache_next++;
                    g_uni[mk] = id;
                }
                Cached& e = g_cache[id];
                if (!e.uni) e.uni = true, e.d = d, e.geo = mk ^ 0x5555555555555555ull;
                add_range(e.ranges, d);
                if (d.alpha)  // the latest texture animation and alpha reference for every range of it
                    for (Draw& r : e.ranges) std::memcpy(r.tam, d.tam, sizeof r.tam), r.aref = d.aref;
                if (e.last != g_cache_frame) ++e.seen;
                e.last = g_cache_frame, e.speed = 0.0f;
                e.cam[0] = cam[0], e.cam[1] = cam[1], e.cam[2] = cam[2];
                continue;
            }
            casters.push_back(&d);
            uint64_t g = geo_key(d);
            const uint32_t* cgi = cg_of.find(g);
            CandS none{0, 0};
            CandS& cs = cgi ? cg_s[*cgi] : none;
            CandE* const cand = cg_e.data() + cs.at;
            size_t best = cs.n;
            const float near_ = d.count >= 1000 ? kMatchDistBig : kMatchDist;
            float bd = 1e9f;
            for (size_t i = 0; i < cs.n; ++i) {
                const Cached& ce = *cand[i].e;
                const M4& o = ce.d.obj;
                float dx = o[3] - d.obj[3], dy = o[7] - d.obj[7], dz = o[11] - d.obj[11];
                float dist = std::sqrt(dx * dx + dy * dy + dz * dz);
                const float lim = sailing_entry(ce) ? std::max(near_, 0.25f * ce.speed * (float)(g_cache_frame - ce.last)) : near_;
                if (dist <= lim && dist <= bd) bd = dist, best = i;
            }
            uint64_t id;
            float moved = 0;
            Cached* hit = nullptr;
            if (best < cs.n) {
                id = cand[best].id, hit = cand[best].e;
                moved = bd;
                cand[best] = cand[--cs.n];
            } else {
                id = g_cache_next++;
            }
            Cached& e = hit ? *hit : g_cache[id];
            const bool sail = sailing_entry(e);
            if (moved > 0.0f && e.seen) {  // (a match: its velocity per frame since it was last seen)
                const float gap = (float)std::max<uint64_t>(1, g_cache_frame - e.last);
                const float from[3] = {sail ? e.seen_at[0] : e.d.obj[3], sail ? e.seen_at[1] : e.d.obj[7], sail ? e.seen_at[2] : e.d.obj[11]};
                const float nv[3] = {(d.obj[3] - from[0]) / gap, (d.obj[7] - from[1]) / gap, (d.obj[11] - from[2]) / gap};
                const float dv = std::sqrt((nv[0] - e.vel[0]) * (nv[0] - e.vel[0]) + (nv[1] - e.vel[1]) * (nv[1] - e.vel[1]) + (nv[2] - e.vel[2]) * (nv[2] - e.vel[2]));
                const float vm = std::sqrt(nv[0] * nv[0] + nv[1] * nv[1] + nv[2] * nv[2]);
                e.steady = e.moves && dv <= 0.1f * vm + 0.01f ? e.steady + 1 : 0;
                e.vel[0] = nv[0], e.vel[1] = nv[1], e.vel[2] = nv[2];
                if (sail) moved = vm;  // (per frame, not the miss of the carried place)
                ++e.moves;
            }
            e.speed = std::max(moved, e.speed * 0.97f);
            if (!e.seen && warming() && !d.dyn) e.warm = true;
            if (e.speed > 0.05f) e.warm = false;  // (moved: not a building)
            e.d = d, e.geo = g, e.last = g_cache_frame, ++e.seen;
            e.seen_at[0] = d.obj[3], e.seen_at[1] = d.obj[7], e.seen_at[2] = d.obj[11];
            e.cam[0] = cam[0], e.cam[1] = cam[1], e.cam[2] = cam[2];
        }
        if (g_cache.size() > kMaxCached) {  // drop the longest unseen
            std::vector<std::pair<uint64_t, uint64_t>> age;
            for (auto& kv : g_cache) age.push_back({kv.second.last, kv.first});
            std::sort(age.begin(), age.end());
            for (size_t i = 0, n = g_cache.size() - kMaxCached; i < n && i < age.size(); ++i) {
                if (age[i].first == g_cache_frame) continue;
                auto ce = g_cache.find(age[i].second);
                if (ce != g_cache.end() && kept_all_race(ce->second)) continue;  // (kKeepWorldTracks)
                g_cache.erase(age[i].second);
            }
        }
        g_cached_drawn = 0;
        std::vector<Cached*> cached_ok;
        // checker (owner, 2026-12-07, Afterburner recording 00-47-40, taps 6368 / 6606: the parked helicopter's big shadow on the deck
        // "disappears just a bit too early" - gone as the helicopter leaves the view): remembered casters within 80 units of the
        // camera dropped this frame and by which test ('[oov]', at most 6 lines every 2 s)
        static uint64_t oov_next = 0;
        int oov_n = 0;
        const bool oov_log = g_cache_frame >= oov_next;
        auto oov = [&](const Cached& e, const char* why) {
            const float dx = e.d.obj[3] - cam[0], dy = e.d.obj[7] - cam[1], dz = e.d.obj[11] - cam[2];
            // (large casters out to 400 units - owner, 2026-12-09, app 025341: a big ship part's shadow still popped (maps 3766 / 3864)
            // with no line: its origin beyond 80)
            const float lim = e.d.count >= 500 ? 400.0f : 80.0f;
            const bool huge = e.d.count >= 5000;  // (every drop of a very large mesh logged)
            // (2026-12-21: 41000 of 54000 log lines on Skies of Arcadia were its ships, every frame - the same limit for all)
            if (!oov_log || oov_n >= (huge ? 8 : 6)) return;
            if (dx * dx + dy * dy + dz * dz > lim * lim) return;
            ++oov_n;
            char b[260];
            std::snprintf(b, sizeof b, "[oov] caster at %.1f %.1f %.1f (%.0f units, %u indices) dropped: %s (seen %u, speed %.2f, unseen %llu frames, sun %.2f %.2f %.2f)\n",
                          e.d.obj[3], e.d.obj[7], e.d.obj[11], std::sqrt(dx * dx + dy * dy + dz * dz), (unsigned)e.d.count, why, e.seen, e.speed,
                          (unsigned long long)(g_cache_frame - e.last), dir[0], dir[1], dir[2]);
            host_log(b);
        };
        g_cache_list.clear(), g_cache_buffers.clear();
        auto keep = [](uint64_t id, Cached& e) {  // (stays in the cache: its buffers watched, listed for the next frame)
            g_cache_buffers.insert(e.d.vbo), g_cache_buffers.insert(e.d.ibo);
            if (e.d.alpha) g_cache_buffers.insert(e.d.uvbo);
            if (!e.uni) g_cache_list.push_back({e.geo, id, &e});
        };
        for (auto it = g_cache.begin(); it != g_cache.end();) {
            Cached& e = it->second;
            if (e.last == g_cache_frame) {  // the game drew it: in the maps, and kept as it leaves the view
                e.kept = true;
                keep(it->first, e);
                if (e.uni)
                    for (const Draw& r : e.ranges) casters.push_back(&r);
                ++it;
                continue;
            }
            const bool advanced = sailing_entry(e);  // (every unseen frame, in the cascades' reach or not: the ship sails on)
            if (advanced) e.d.obj[3] += e.vel[0], e.d.obj[7] += e.vel[1], e.d.obj[11] += e.vel[2];
            const float cx = cam[0] - e.d.obj[3], cy = cam[1] - e.d.obj[7], cz = cam[2] - e.d.obj[11];
            const float tx = cam[0] - e.cam[0], ty = cam[1] - e.cam[1], tz = cam[2] - e.cam[2];
            const float k2 = kKeepDist * kKeepDist, t2 = kKeepTravel * kKeepTravel;
            // ... except while its shadow can still reach a cascade (origin within twice the box): Shibuya's city was
            // forgotten 200 units off while the far cascade reaches ~450 ahead, its buildings' shadows popping out
            // (owner, 2026-11-07: cached 392 -> 15 -> 2 -> 463 between log lines)
            bool reach = world_mesh(e.d.obj);  // (no position of their own: kept until kKeepFrames)
            for (int c = 0; c < 2 && !reach; ++c) {
                auto q = xform(lights[c], e.d.obj[3], e.d.obj[7], e.d.obj[11], 1.0f);
                reach = std::fabs(q[0]) < 2.0f && std::fabs(q[1]) < 2.0f;
            }
            const bool keep_world = kept_all_race(e);
            // (a steadily moving caster - a sailing ship - is not forgotten for its distance while its shadow can reach a cascade)
            const bool sailing = e.steady >= kSteadyMatches && e.speed >= kSlowSpeed && (long_carry(e) || g_cache_frame - e.last <= kCarryFrames);
            if (!keep_world && (g_cache_frame - e.last > kKeepFrames || (!reach && !sailing && cx * cx + cy * cy + cz * cz > k2 && tx * tx + ty * ty + tz * tz > t2))) {
                if (e.d.count >= 500) oov(e, "forgotten (far)");
                it = g_cache.erase(it);
                continue;
            }
            keep(it->first, e);
            // Static track geometry from the first frame it is drawn (owner, 2026-11-08: one-frame flicker of shadows - the
            // game draws a world mesh in per-frame index ranges and some come for one frame at a time; never seen kMinSeen
            // times, they cast only that frame and the shadow flashed in. Shadows off: no flicker; the caster check logged
            // 300 one-frame casters, all world meshes (identity transform), 3-513 triangles.)
            // ... and Dragon Canyon's PC environment bake (b25adf2c: placed pieces, each with its own origin) the same way (owner, 2026-12-12: "a
            // heavy shadow flicker ... on the wooden bridge", PC clip frame 22365: a steady shadow over the bridge's far half by the dragon; ours there
            // for a frame or two - [bridgeshadow]: the bake's pieces in the caster list 76-92 from frame to frame, the game showing some for 1-2
            // frames, dropped as 'seen too few frames')
            const bool env_static = g_env_static && e.d.model == 0xb25adf2cu;
            if ((e.seen >= kMinSeen || world_mesh(e.d.obj) || env_static) && (e.speed < kSlowSpeed || env_static)) cached_ok.push_back(&e);
            // (not while its place is well inside the view - owner, 2026-12-15: "after the transform gate ... shadows split off from all racers
            // and kinda just go off into the distance": at a transform gate the boat / plane model stops being drawn on screen, and the carry
            // slid its shadow on at racing speed for 2 s. A caster the game no longer draws where the camera sees is gone, not out of view)
            // (steady movers only - owner, 2026-12-16, AfterBurner: "a bunch of shadow copies are made then fly off" - karts / racers / items
            // whose draw went unmatched (behind the camera, a transform gate, a boost past the match distance) were carried 2 s at racing
            // speed: their shadow copies slid away. Ships (steady velocity, kSteadyMatches) keep the carry)
            // (Shibuya: the track scene's own models only - owner, 2026-12-17: "the same shadow issue as afterburner and DC", a shadow wandering
            // away: a racer on a straight holds its speed within 10 % for kSteadyMatches and passed as a ship; karts / racers come from other scenes)
            else if (e.speed >= kSlowSpeed && e.moves >= 2 && e.steady >= kSteadyMatches && (g_cache_frame - e.last <= kCarryFrames || (reach && long_carry(e))) &&
                     // (every track whose model list is known - owner, 2026-12-19, AfterBurner again: "it always happens after a transform
                     // gate. A copy of every object's shadow splits off and keeps traveling away in a linear line": the racers' car
                     // entries, steady on the straight, unmatched once their models change at the gate, were carried as ships)
                     (guest::gl_gi_models_known() ? guest::gl_gi_scene_model(e.d.model) : !guest::gl_pcb_track()) &&
                     [&] { const float p[3] = {e.d.obj[3], e.d.obj[7], e.d.obj[11]}; return !in_view_strict(p, kCarryInView); }()) {
                // a moving caster out of view: carried on at its velocity (the frame's transform advanced one frame's worth)
                if (!advanced) e.d.obj[3] += e.vel[0], e.d.obj[7] += e.vel[1], e.d.obj[11] += e.vel[2];
                cached_ok.push_back(&e);
            } else e.kept = false, oov(e, e.speed >= kSlowSpeed ? "moving" : "seen too few frames");
            ++it;
        }
        // Only remembered casters whose shadow can land in one of the two cascade boxes are drawn and counted: their origin
        // within the box's light-space square, with a margin for their size (owner, 2026-11-07, ring 7840 at thermal fair:
        // the cap cut 185 -> 150 nine times in 4 s, 35 casters' shadows dropping in one frame; most were behind the camera).
        {
            size_t out = 0;
            for (size_t k = 0; k < cached_ok.size();) {
                const M4& o = cached_ok[k]->d.obj;
                bool in = world_mesh(o);
                for (int c = 0; c < 2 && !in; ++c) {
                    auto q = xform(lights[c], o[3], o[7], o[11], 1.0f);
                    // (1.35 at first: a big building's origin can sit far off its body; 4 for the very large meshes, 5000+ indices - owner,
                    // 2026-12-09: the carrier island part's shadow still popped with the out-of-view rule off for them)
                    const float lim = cached_ok[k]->d.count >= 5000 ? 4.0f : 2.0f;
                    in = std::fabs(q[0]) < lim && std::fabs(q[1]) < lim;
                }
                if (in) {
                    ++k;
                } else {
                    oov(*cached_ok[k], "outside the cascades");
                    cached_ok[k]->kept = false;
                    cached_ok[k] = cached_ok.back();
                    cached_ok.pop_back();
                    ++out;
                }
            }
            g_cached_outside = out;
        }
        // ... and only those whose shadow can reach the camera's view (owner, 2026-11-21: performance / heat - 600-715
        // remembered casters a frame, the cascade test's margin is twice the box): the shadow taken as the segment from the
        // object's origin along the sun (60 units at a high sun, longer when low), dropped only when the whole segment lies
        // more than kBehindMargin outside one view-frustum plane. Track meshes stay. LIGHT DEBUG 16 keeps them all (A/B).
        {
            constexpr float kBehindMargin = 30.0f;
            // ... and 80 for big meshes (1000+ indices: parked aircraft, helicopters, vehicles - owner, 2026-12-07, Afterburner: the
            // parked helicopter's shadow "disappears just a bit too early"; '[oov]': 1488 - 8163-index casters 46 - 72 units off, seen
            // hundreds of frames, still, dropped as "shadow out of view" while their bodies - and shadows - reach far past the origin)
            constexpr float kBehindMarginBig = 80.0f;
            float pl[6][4];
            for (int i = 0; i < 3; ++i)
                for (int sgn = 0; sgn < 2; ++sgn) {
                    float* q = pl[i * 2 + sgn];
                    for (int j = 0; j < 4; ++j) q[j] = vp[12 + j] + (sgn ? -vp[i * 4 + j] : vp[i * 4 + j]);
                    const float l = std::sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2]);
                    if (l > 0.0f)
                        for (int j = 0; j < 4; ++j) q[j] /= l;
                }
            const float len = 60.0f / std::max(-dir[1], 0.25f);
            size_t behind = 0;
            if (std::lround(host_config().light_debug) != 16)
                for (size_t k = 0; k < cached_ok.size();) {
                    const M4& o = cached_ok[k]->d.obj;
                    bool out = false;
                    // (not the very large meshes, 5000+ indices - owner, 2026-12-09, AfterBurner: a 7506-index part of the carrier's island
                    // overhead (captures 3058 / 3296 / 3871) left the view and its shadow on the deck ahead went with it; these meshes'
                    // origins sit far from their geometry, so the origin-and-sun segment misjudges where the shadow lands)
                    if (!world_mesh(o) && !cached_ok[k]->uni && cached_ok[k]->d.count < 5000) {
                        const float a[3] = {o[3], o[7], o[11]}, b[3] = {o[3] + dir[0] * len, o[7] + dir[1] * len, o[11] + dir[2] * len};
                        const float mg = cached_ok[k]->d.count >= 1000 ? kBehindMarginBig : kBehindMargin;
                        for (int p = 0; p < 6 && !out; ++p)
                            out = pl[p][0] * a[0] + pl[p][1] * a[1] + pl[p][2] * a[2] + pl[p][3] < -mg &&
                                  pl[p][0] * b[0] + pl[p][1] * b[1] + pl[p][2] * b[2] + pl[p][3] < -mg;
                    }
                    if (out) {
                        oov(*cached_ok[k], "shadow out of view");
                        cached_ok[k]->kept = false;
                        cached_ok[k] = cached_ok.back();
                        cached_ok.pop_back();
                        ++behind;
                    } else {
                        ++k;
                    }
                }
            g_cached_behind = behind;
        }
        if (oov_n) oov_next = g_cache_frame + 120;
        // Over the cap: the most recently seen. Ranked by that alone, a caster flipping in and out of view pushed another out
        // of the maps and back, its shadow blinking (owner's recording 21-44-19, at the warm cap: 150 in the log). What was in
        // the maps last frame stays until it overflows by a quarter; only then the oldest go, in one step.
        const size_t cached_cap = fps::heat_step() ? kMaxCachedDrawnWarm : kMaxCachedDrawn;
        const size_t cached_over = cached_cap + cached_cap / 4;
        std::vector<Cached*> world_kept;  // (kKeepWorldTracks: the world meshes not trimmed)
        if (g_keep_world.load()) {
            size_t k = 0;
            for (Cached* e : cached_ok)
                if (kept_all_race(*e)) world_kept.push_back(e);
                else cached_ok[k++] = e;
            cached_ok.resize(k);
        }
        if (cached_ok.size() > cached_cap) {
            size_t kept = 0;
            for (const Cached* e : cached_ok) kept += e->kept ? 1 : 0;
            const size_t want = kept > cached_over ? cached_cap : std::max(kept, cached_cap);
            // the nearest first (was: the most recently seen - which changed frame to frame in a city, near and far buildings
            // swapping in and out): trimming drops the farthest, smallest shadows
            auto d2 = [&](const Cached* e) {
                const bool wm = world_mesh(e->d.obj);
                const float px = wm ? e->cam[0] : e->d.obj[3], py = wm ? e->cam[1] : e->d.obj[7], pz = wm ? e->cam[2] : e->d.obj[11];
                const float x = cam[0] - px, y = cam[1] - py, z = cam[2] - pz;
                return x * x + y * y + z * z;
            };
            // (Dragon Canyon's environment pieces rank as if in the maps already - owner, 2026-12-15: the cave exit's overhang drawn out of view
            // for its shadow was always new to the maps, so behind every caster kept last frame, and cut; now by distance with them)
            auto kp = [&](const Cached* e) { return e->kept || (g_env_static && e->d.model == 0xb25adf2cu); };
            std::sort(cached_ok.begin(), cached_ok.end(), [&](const Cached* a, const Cached* b) {
                if (kept <= cached_over && kp(a) != kp(b)) return kp(a);
                return d2(a) < d2(b);
            });
            for (size_t k = want; k < cached_ok.size(); ++k) cached_ok[k]->kept = false;
            cached_ok.resize(want);
        }
        cached_ok.insert(cached_ok.end(), world_kept.begin(), world_kept.end());
        // LIGHT DEBUG 15 'NO OFF-VIEW CASTERS' (checker, owner 2026-11-20: Ocean View's palm stems flicker while moving, steady
        // at the start): the remembered objects the game did not draw this frame are left out (track meshes stay - they all go
        // through this set): their trimming at the cap (600, 300 once warm; 600-715 wanted) and the instance matching
        if (std::lround(host_config().light_debug) == 15) {
            size_t k = 0;
            for (Cached* e : cached_ok)
                if (e->uni || e->last == g_cache_frame) cached_ok[k++] = e;
            cached_ok.resize(k);
        }
        // (Temple Trouble's breakable statues on the first downward slope, model 153c723d - owner, 2026-12-19: "leave a shadow behind after
        // being destroyed"; [castchk] taps 10861 / 10862 / 10891: this model, the occluder 2-9 units up: remembered after the game stopped
        // drawing it. Cast only on the frames the game draws it)
        if (strcasecmp(g_track_name.c_str(), "monkeyball") == 0) {
            size_t k = 0;
            for (Cached* e : cached_ok)
                if (e->uni || e->last == g_cache_frame || e->d.model != 0x153c723du) cached_ok[k++] = e;
            cached_ok.resize(k);
        }
        for (Cached* e : cached_ok) {
            e->kept = true, ++g_cached_drawn;
            if (e->uni)
                for (const Draw& r : e->ranges) casters.push_back(&r);
            else
                casters.push_back(&e->d);
        }
        // the scene's shadow-only models - in a race only: they stayed loaded after it, and the menus' own shadow pass
        // (character select) drew the last track's into the shadow map: the racer and kart on the stand covered in shadow
        // (owner, 2026-11-26, after Adder's Lair; earlier with the PC shadow geometry, whose files were much larger)
        if (host_config().racing_now)
            if (!g_karts_only.load()) for (const Draw& sd : g_shc_draws) casters.push_back(&sd);
        if (g_cache_frame % 60 == 0) for (const Draw* cp : casters) {  // (a checker: one frame in 60)
            const float o[3] = {cp->obj[3], cp->obj[7], cp->obj[11]};
            ++g_vis_cast[at_origin(cp->obj) ? 3 : view_class(o)];
        }
        if (g_cache_frame - g_track_start == kWarmFrames) {
            char b[200];
            size_t nw = 0, no = 0;
            for (const auto& kv : g_cache) nw += world_mesh(kv.second.d.obj) ? 1 : 0, no += kv.second.warm ? 1 : 0;
            std::snprintf(b, sizeof b, "[pvs] warm-up over (%llu passes): %zu casters remembered (%zu track meshes, %zu static objects kept all race), %zu drawn this pass\n",
                          (unsigned long long)kWarmFrames, g_cache.size(), nw, no, casters.size());
            host_log(b);
        }
        // which casters are in the maps (flash recorder: a set that changes for one frame and back blinks shadows)
        // (a per-frame one-frame / odd caster check ran here - removed once it had found the world-mesh ranges: it
        // built sets of every caster each frame)
        g_caster_set = 0;
        gk.clear();
        for (const Draw* dp : casters) {
            gk.push_back(geo_key(*dp));
            uint64_t x = gk.back() * 0x9E3779B97F4A7C15ull;
            g_caster_set += x ^ (x >> 29);
        }
        g_caster_count = casters.size();
        g_stat_captured = (int)g_draws.size(), g_stat_maps = 1;
        g_cache_list_ok = true;
#ifdef SH_CHECK
        {
            BufferSet was;
            for (auto& kv : g_cache) {
                was.insert(kv.second.d.vbo), was.insert(kv.second.d.ibo);
                if (kv.second.d.alpha) was.insert(kv.second.d.uvbo);
            }
            for (uint32_t i = 0; i < std::max(was.at.size(), g_cache_buffers.at.size()); ++i) ++g_shchk[2], g_shchk[3] += was.count(i) != g_cache_buffers.count(i);
        }
#endif
    }
    // static-shadow cache: this frame's static casters (track meshes) and which cascade's cached maps are redrawn - a box
    // that jumped (always), else one whose static set changed (one cascade per frame, the one drawn longest ago)
    const auto sp_t1 = std::chrono::steady_clock::now();
    fixed_update(casters, gk);
    bool redraw[2] = {false, false};
    ++g_st_pass;  // (static_caster and the static casters' keys, the front maps' membership g_front_keys: once per caster in the loop below)
    std::vector<const Draw*> st_list;
    uint64_t st_hash = 0;  // (the static set's)
    if (st_on) {
        uint64_t h = 0;
        size_t n = 0;
        g_st_buffers.clear();
        for (size_t ci = 0; ci < casters.size(); ++ci) {
            const Draw* dp = casters[ci];
            const Draw& d = *dp;
            if (d.st_at == g_st_pass) {}  // (listed twice)
            else { const bool is = static_caster(d); d.st = is, d.stk = 0, d.st_at = g_st_pass; }
            if (!d.st) continue;
            uint64_t x = mix64(gk[ci], ((uint64_t)d.tex << 2) | (d.dyn ? 1u : 0u) | (d.alpha ? 2u : 0u));
            uint64_t w[11] = {};
            std::memcpy(w, d.obj.data(), 48);
            std::memcpy(w + 6, d.tam, 32);
            std::memcpy(w + 10, &d.aref, 4);
            for (uint64_t v : w) x = mix64(x, v);
            x *= 0x9E3779B97F4A7C15ull;
            d.stk = x, st_list.push_back(dp);
            h += x ^ (x >> 29), ++n;
            g_st_buffers.insert(d.vbo), g_st_buffers.insert(d.ibo);
            if (d.alpha) g_st_buffers.insert(d.uvbo);
        }
        g_st_count = n, st_hash = h;
        if (!st_resources()) {
            g_st_failed = true;
        } else {
            if (g_st_size != kMapSize) g_st_valid[0] = g_st_valid[1] = false, g_st_size = kMapSize;
            for (int c = 0; c < 2; ++c) {
                if (!g_st_valid[c]) redraw[c] = true, ++g_stc.first[c], g_stb[c] = StBuild{};
                else if (st_moved[c]) redraw[c] = true, ++g_stc.moved[c];
                else if (kStBackground && !g_stb[c].active && (start_move[c] || g_st_hash[c] != h)) {
                    StBuild& b = g_stb[c];
                    if (!start_move[c]) {
                        for (int i = 0; i < 3; ++i) b.hold[i] = g_hold_c[c][i];
                        b.r = g_hold_r[c], b.moved = false, b.light = lights[c];
                        ++g_stc.changed[c];
                    }
                    b.snap.clear(), b.keys.clear();
                    b.snap.reserve(st_list.size());
                    for (const Draw* dp : st_list) b.snap.push_back(*dp), b.keys.insert(dp->stk);
                    b.hash = h, b.slice = 0, b.active = true, b.done = false;
                }
            }
            // (both cascades at once - owner, 2026-12-11: structures "flicker white for a sec" at the race start, then fine: as the fixed
            // props joined the static set (in batches, the first seconds), one cascade per frame was redrawn - the other's cached map lacked
            // the new members, which were already left out of the moving pass: no shadow from them in it for a frame)
            if (!kStBackground)
                for (int c = 0; c < 2; ++c)
                    if (!redraw[c] && g_st_hash[c] != h) redraw[c] = true, ++g_stc.changed[c];
            for (int c = 0; c < 2; ++c)
                if (redraw[c]) {
                    g_st_hash[c] = h, g_st_valid[c] = true, g_st_frame[c] = g_cache_frame, ++g_stc.redraw[c];
                    g_front_keys[c].clear();
                    for (const Draw* dp : st_list) g_front_keys[c].insert(dp->stk);
                }
        }
    }
    const bool use_st = st_on && !g_st_failed;
    ++g_stc.frames;
    // opaque casters with the depth program, alpha-tested ones after them with the alpha-test program (texture unit 0)
    const I a_w = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_w") : -1;
    const I a_l = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_l") : -1;
    const I a_sw = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_sw") : -1;
    const I a_ya = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_ya") : -1;
    I a_wv[4] = {-1, -1, -1, -1};
    if (g_alpha_prog) {
        static const char* kU[4] = {"u_wa", "u_wf", "u_ws", "u_wo"};
        for (int i = 0; i < 4; ++i) a_wv[i] = gl.glGetUniformLocation(g_alpha_prog, kU[i]);
    }
    const I a_tu = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_tu") : -1;
    const I a_tv = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_tv") : -1;
    const I a_ref = g_alpha_prog ? gl.glGetUniformLocation(g_alpha_prog, "u_ref") : -1;
    if (g_alpha_prog) {
        gl.glUseProgram(g_alpha_prog);
        gl.glUniform1i(gl.glGetUniformLocation(g_alpha_prog, "u_tex"), 0);
    }
    gl.glActiveTexture(0x84C0);
    // TRIM FAR SHADOWS (owner's heat test, 2026-11-11; HostConfig::shadow_far_trim): in the far cascade, objects (not track
    // meshes) further than shadow_trim_dist from the camera cast nothing - their shadows are a few texels there
    bool far_pass = false;
    const bool trim = cfg.shadow_far_trim;
    const float trim2 = cfg.shadow_trim_dist * cfg.shadow_trim_dist;
    // ... and on Afterburner, the small objects alone (owner, 2026-12-08: "do 1-3" - item 2, performance: the track ran over the GPU's
    // frame budget, shadow maps ~8 ms on a full redraw with ~900 casters - the PC environment's crates, barriers, carts, small
    // aircraft): in the far cascade, objects under kSmallCasterIndices indices further than kSmallCasterDist; ships and large
    // aircraft keep casting (their shadows are what the far cascade shows)
    constexpr uint32_t kSmallCasterIndices = 600;
    constexpr float kSmallCasterDist = 100.0f;
    const bool trim_small = g_trim_small || strcasecmp(g_track_name.c_str(), "afterburner") == 0;
    // (AfterBurner - owner, 2027-01-01: "shadows still pop": each map left out different casters. The near one skipped a piece whose origin is over
    // half its radius outside (15 units since the radius went 45 -> 30), though the carrier's wall pieces are larger; the far one every piece under
    // 600 indices past 100 units, the tower's among them - a shade changed in one frame where the near map takes over. Here 150 units of
    // margin in the near map, 250 in the far trim: as steady as with nothing left out)
    const float small_dist = g_ab_casters ? 250.0f : kSmallCasterDist;
    uint64_t trimmed_small = 0;
    uint64_t trimmed = 0;
    int cls_only = -1;  // checker: draw only this caster class (see caster_class), -1 all
    int set_filter = 0;  // static-shadow cache: 0 every caster, 1 the static ones (track meshes), 2 the others
    // (static only if neither copied from the CPU this frame nor in a buffer rewritten while static - owner, 2026-12-10, Ocean View's giant
    // squid: "its shadows seems broken. It seems to try and stay static and updates every so often": a CPU-animated PC model at the world
    // origin - left out of the static set's hash (client), yet classed static here, so drawn only when another change redrew the map)
    auto caster_class = [&](const Draw& d) { return d.alpha ? 1 : static_caster(d) ? 0 : d.dyn ? 2 : 3; };
    // (1.5: half the map's width again around it - a prop's size and its shadow's length, so a long shadow from just outside still lands)
    constexpr float kCullClip = 1.5f;
    constexpr uint32_t kCullMaxIndices = 1500;  // (larger meshes always drawn into every map: their size, not their origin, decides)
    uint64_t culled = 0;
    const std::vector<const Draw*>* dlist = &casters;  // (a background rebuild's slice instead)
    int cur_c = 0;
    // the live maps' casters (set_filter 2), picked once: what moves, and the static ones the front maps do not hold yet (none while a map was made
    // from this very set)
    static std::vector<const Draw*> live[2];
    live[0].clear(), live[1].clear();
    if (use_st) {
        const bool missing[2] = {!g_st_valid[0] || g_st_hash[0] != st_hash, !g_st_valid[1] || g_st_hash[1] != st_hash};
        for (const Draw* dp : casters) {
            const bool is = static_caster(*dp);
            for (int c = 0; c < 2; ++c)
                if (!is || (missing[c] && dp->st_at == g_st_pass && dp->stk && !g_front_keys[c].count(dp->stk))) live[c].push_back(dp);
        }
#ifdef SH_CHECK
        for (int c = 0; c < 2; ++c) {
            std::vector<const Draw*> was;
            for (const Draw* dp : casters) {
                if (static_caster(*dp) && (dp->st_at != g_st_pass || !dp->stk || g_front_keys[c].count(dp->stk))) continue;
                was.push_back(dp);
            }
            ++g_shchk[4], g_shchk[5] += was != live[c];
        }
#endif
    }
    auto draw_set = [&](const M4& light, bool dyn_only) {
        for (int pass = 0; pass < 2; ++pass) {
            if (pass == 1) {
                if (!g_alpha_prog) break;
                gl.glUseProgram(g_alpha_prog);
                gl.glEnableVertexAttribArray(1);
                // Dragon Canyon's alpha-tested casters (the leaves) kFoliagePush units farther from the sun: a clump no longer shadows its
                // own leaves a few units below (the "blob shadow at the bottom of each bush", owner 2026-12-14, which the 0.2 sun-share cap
                // hid - and with it every shade on the trees: "they all look the same", 2026-12-15); the ground under them and what
                // shades them from farther off unchanged
                constexpr float kFoliagePush = 4.0f;
                const float push[4] = {dir[0], dir[1], dir[2], g_env_static ? kFoliagePush : 0.0f};
                gl.glUniform4fv(gl.glGetUniformLocation(g_alpha_prog, "u_push"), 1, push);
                gl.glUniformMatrix4fv(a_l, 1, 0, light.data());
            } else {
                gl.glUseProgram(g_depth_prog);
            }
            // (what the draw before set stays: the casters come in runs of one mesh)
            const Draw *pv = nullptr, *ps = nullptr;  // the last draw; the last swaying one
            int sway_on = -1;
            for (const Draw* dp : *dlist) {
                const Draw& d = *dp;
                if (d.alpha != (pass == 1) || (dyn_only && !d.dyn)) continue;
                if (cls_only >= 0 && caster_class(d) != cls_only) continue;
                if (set_filter == 1 && !static_caster(d)) continue;
                // placed objects whose origin is far outside this map's square skipped (owner, 2026-12-11: "still lots of frame time spikes" -
                // '[hitch] ... shadow maps 15-19 ms' on the static-cache redraws, which drew all ~2000 cached props, the whole track's)
                // (only small props, and never one placed at the world origin - owner, 2026-12-12: "shadows disappearing as i approach them.
                // Started yesterday": the test reads the object's origin, not its size - a large mesh, or a PC model whose vertices are in world
                // space with its origin at 0 0 0, was skipped in the near cascade once the camera was close, its shadow kept only far away)
                if (!world_mesh(d.obj) && (uint32_t)d.count < kCullMaxIndices &&
                    std::fabs(d.obj[3]) + std::fabs(d.obj[7]) + std::fabs(d.obj[11]) > 1.0f) {
                    const float ox = d.obj[3], oy = d.obj[7], oz = d.obj[11];
                    const float lx = ox * light[0] + oy * light[1] + oz * light[2] + light[3];
                    const float ly = ox * light[4] + oy * light[5] + oz * light[6] + light[7];
                    const float cl = g_ab_casters ? std::max(kCullClip, 1.0f + 150.0f * std::sqrt(light[0] * light[0] + light[1] * light[1] + light[2] * light[2])) : kCullClip;
                    if (std::fabs(lx) > cl || std::fabs(ly) > cl) { ++culled; continue; }
                }
                if (far_pass && trim && !world_mesh(d.obj)) {
                    const float x = d.obj[3] - cam[0], y = d.obj[7] - cam[1], z = d.obj[11] - cam[2];
                    if (x * x + y * y + z * z > trim2) { ++trimmed; continue; }
                }
                // (Dragon Canyon: objects beyond kDcCasterFar not cast in the far map - past the shadows' 320-unit fade, with 40 for a long
                // shadow back into it; the world-space environment pieces (origin 0 0 0) kept - their origin says nothing of where they are)
                if (far_pass && g_env_static && !world_mesh(d.obj)) {
                    constexpr float kDcCasterFar = 360.0f;
                    const float x = d.obj[3] - cam[0], y = d.obj[7] - cam[1], z = d.obj[11] - cam[2];
                    if (x * x + y * y + z * z > kDcCasterFar * kDcCasterFar) { ++trimmed; continue; }
                }
                if (far_pass && trim_small && !world_mesh(d.obj) && (uint32_t)d.count < kSmallCasterIndices) {
                    const float x = d.obj[3] - cam[0], y = d.obj[7] - cam[1], z = d.obj[11] - cam[2];
                    if (x * x + y * y + z * z > small_dist * small_dist) { ++trimmed_small; continue; }
                }
                if (pass) {
                    gl.glUniformMatrix4fv(a_w, 1, 0, d.obj.data());
                    const float sw[2] = {d.sway ? 1.0f : 0.0f, d.time};
                    if (!pv || pv->sway != d.sway || pv->time != d.time) gl.glUniform2fv(a_sw, 1, sw);
                    if (d.sway) {
                        static int logged = 0;
                        if (logged++ < 1) {
                            char b[160];
                            std::snprintf(b, sizeof b, "[shadows] foliage sway replayed in the shadow pass (amp %.2f %.2f %.2f %.2f, time %.1f)\n",
                                          d.wave[0], d.wave[1], d.wave[2], d.wave[3], d.time);
                            host_log(b);
                        }
                        if (!ps || std::memcmp(ps->wave, d.wave, sizeof d.wave) != 0)
                            for (int i = 0; i < 4; ++i) gl.glUniform4fv(a_wv[i], 1, d.wave + 4 * i);
                        if (!ps || ps->yamp != d.yamp) gl.glUniform1f(a_ya, d.yamp);
                        if (sway_on != 1) gl.glEnableVertexAttribArray(2), sway_on = 1;
                        if (!ps || ps->swbo != d.swbo || ps->swsize != d.swsize || ps->swtype != d.swtype || ps->swnorm != d.swnorm ||
                            ps->swstride != d.swstride || ps->swoff != d.swoff) {
                            gl.glBindBuffer(0x8892, d.swbo);
                            gl.glVertexAttribPointer(2, d.swsize, d.swtype, d.swnorm, d.swstride, (const void*)d.swoff);
                        }
                        ps = &d;
                    } else if (sway_on != 0) {
                        sway_on = 0;
                        gl.glDisableVertexAttribArray(2);
                        gl.glVertexAttrib4f(2, 0.0f, 0.0f, 0.0f, 0.0f);
                    }
                } else {
                    M4 m = mul(light, d.obj);
                    gl.glUniformMatrix4fv(m_loc, 1, 0, m.data());
                }
                if (pass) {
                    if (!pv || std::memcmp(pv->tam, d.tam, sizeof d.tam) != 0) gl.glUniform4fv(a_tu, 1, d.tam), gl.glUniform4fv(a_tv, 1, d.tam + 4);
                    if (!pv || pv->aref != d.aref) gl.glUniform1f(a_ref, d.aref);
                    if (!pv || pv->tex != d.tex) gl.glBindTexture(0x0DE1, d.tex);
                    if (!pv || pv->uvbo != d.uvbo || pv->usize != d.usize || pv->utype != d.utype || pv->unorm != d.unorm || pv->ustride != d.ustride || pv->uoff != d.uoff) {
                        gl.glBindBuffer(0x8892, d.uvbo);
                        gl.glVertexAttribPointer(1, d.usize, d.utype, d.unorm, d.ustride, (const void*)d.uoff);
                    }
                }
                if (!pv || pv->vbo != d.vbo || pv->size != d.size || pv->atype != d.atype || pv->norm != d.norm || pv->stride != d.stride || pv->aoff != d.aoff) {
                    gl.glBindBuffer(0x8892, d.vbo);
                    gl.glVertexAttribPointer(0, d.size, d.atype, d.norm, d.stride, (const void*)d.aoff);
                }
                pv = &d;
                if (d.index_type) {
                    gl.glBindBuffer(0x8893, d.ibo);
                    gl.glDrawElements(d.mode, d.count, d.index_type, (const void*)(intptr_t)d.first_or_offset);
                } else {
                    gl.glDrawArrays(d.mode, d.first_or_offset, d.count);
                }
            }
            if (pass == 1) gl.glDisableVertexAttribArray(1), gl.glDisableVertexAttribArray(2);
        }
    };
    // Shadow cost checker (owner, 2026-11-16: Ocean View's water section - shadow maps 12-15 ms with only 75-160 casters):
    // on a timed frame, the full maps of both cascades drawn once per caster class (each timed alone, before the real
    // maps - which then overwrite them), and the casters with the most triangles. Classes: 0 track mesh, 1 alpha-tested
    // (foliage), 2 unlit object (karts, racers, props), 3 other object.
    if (timed) {
        static const char* kCls[4] = {"track mesh", "alpha-tested", "unlit object", "other object"};
        double ms[4] = {0, 0, 0, 0};
        int n[4] = {0, 0, 0, 0};
        long long tri[4] = {0, 0, 0, 0};
        for (const Draw* dp : casters) { const int k = caster_class(*dp); ++n[k]; tri[k] += dp->count / 3; }
        for (int k = 0; k < 4; ++k) {
            if (!n[k]) continue;
            cls_only = k;
            gl.glFinish();
            const auto t0 = std::chrono::steady_clock::now();
            for (int c = 0; c < (draw_far ? 2 : 1); ++c) {
                gl.glViewport(0, 0, kMapSize, kMapSize);
                gl.glBindFramebuffer(0x8D40, g_map_fb[c]);
                gl.glClear(0x100);
                draw_set(lights[c], false);
            }
            gl.glFinish();
            ms[k] = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        }
        cls_only = -1;
        char b[400];
        std::snprintf(b, sizeof b, "[shadowcost] full maps by class (both cascades, each alone): %s %.2f ms (%d, %lld tris) | %s %.2f ms (%d, %lld) | %s %.2f ms (%d, %lld) | %s %.2f ms (%d, %lld)\n",
                      kCls[0], ms[0], n[0], tri[0], kCls[1], ms[1], n[1], tri[1], kCls[2], ms[2], n[2], tri[2], kCls[3], ms[3], n[3], tri[3]);
        host_log(b);
        std::vector<const Draw*> big(casters.begin(), casters.end());
        std::sort(big.begin(), big.end(), [](const Draw* a, const Draw* b2) { return a->count > b2->count; });
        std::string m = "[shadowcost] most triangles:";
        for (size_t i = 0; i < big.size() && i < 10; ++i) {
            const Draw& d = *big[i];
            std::snprintf(b, sizeof b, " [%d tris %s at %.0f %.0f %.0f]", d.count / 3, kCls[caster_class(d)], d.obj[3], d.obj[7], d.obj[11]);
            m += b;
        }
        host_log(m + "\n");
        // duplicate coverage: triangles drawn more than once in the same mesh (overlapping index ranges of one buffer)
        std::unordered_map<uint64_t, std::vector<Draw>> by_mesh;
        long long drawn = 0, unique = 0;
        for (const Draw* dp : casters) {
            if (!world_mesh(dp->obj)) continue;
            drawn += dp->count / 3;
            add_range(by_mesh[mesh_key(*dp)], *dp);
        }
        for (auto& kv : by_mesh)
            for (const Draw& r : kv.second) unique += r.count / 3;
        std::snprintf(b, sizeof b, "[shadowcost] track meshes: %lld triangles drawn per map, %lld after merging overlaps (%zu meshes)\n",
                      drawn, unique, by_mesh.size());
        host_log(b);
    }
    const auto sp_t2 = std::chrono::steady_clock::now();
    double cascade_ms[2] = {0, 0};
    double st_ms[2][3] = {{0, 0, 0}, {0, 0, 0}};  // static-shadow cache checker: static redraw, copy, moving (per cascade)
    for (int c = 0; c < (draw_far ? 2 : 1); ++c) {
        far_pass = c == 1;
        std::chrono::steady_clock::time_point tc;
        if (timed) {
            gl.glFinish();
            tc = std::chrono::steady_clock::now();
        }
        // one map: cleared or kept (the cached static map copied in), then this pass's casters; farthest = GEQUAL from 0
        cur_c = c;
        auto fill_l = [&](U fb, I size, bool dyn_only, bool farthest, bool clear, const M4& L) {
            gl.glViewport(0, 0, size, size);
            if (farthest) gl.glClearDepthf(0.0f), gl.glDepthFunc(0x0206);
            gl.glBindFramebuffer(0x8D40, fb);
            if (clear) gl.glClear(0x100);
            draw_set(L, dyn_only);
            if (farthest) gl.glDepthFunc(0x0203), gl.glClearDepthf(1.0f);
        };
        auto fill = [&](U fb, I size, bool dyn_only, bool farthest, bool clear) { fill_l(fb, size, dyn_only, farthest, clear, lights[c]); };
        auto copy = [&](U fb, I size, U from) {  // cached static map -> live map (depth)
            const bool chk = g_get_error && (g_st_checked < 6 || timed);
            if (chk) for (int k = 0; k < 8 && g_get_error() != 0; ++k) {}
            gl.glBindFramebuffer(0x8CA8, from);  // READ_FRAMEBUFFER
            gl.glBindFramebuffer(0x8CA9, fb);    // DRAW_FRAMEBUFFER
            g_blit(0, 0, size, size, 0, 0, size, size, 0x100, 0x2600);
            if (chk) {
                ++g_st_checked;
                const U e = g_get_error();
                if (e) {
                    g_st_failed = true;
                    char b[120];
                    std::snprintf(b, sizeof b, "[shadowcache] off: copying the cached map failed (GL error 0x%x)\n", e);
                    host_log(b);
                }
            }
        };
        // The unlit-caster maps (and their farthest-depth twins) are read only for lightmapped pixels with the baked shadows
        // kept and no run-time sun lighting (gl_ssao.cpp shadow(): cascades_dyn when u_dpar.w = baked and u_dpar.z = sunlit is
        // 0); with the sun lighting every pixel takes the full maps (cascades). Not drawn then (owner, 2026-11-27: "lets look
        // into reducing shadow cost" - they were 2 of the 4 map passes a frame, 4 of 6 with the interior rule, unread).
        const bool dyn_maps = g_baked && !g_sunlit.load();
        const bool far_maps = dyn_maps && !g_track_full_reach;  // only read with the interior rule on
        if (c == 0) {  // checker: once per change
            static int logged = -1;
            if (logged != (int)dyn_maps) {
                logged = (int)dyn_maps;
                host_log(dyn_maps ? "[shadows] unlit-caster maps drawn (baked shadows kept, no run-time sun lighting)\n"
                                  : "[shadows] unlit-caster maps not drawn (run-time sun lighting reads the full maps only)\n");
            }
        }
        (void)copy;  // (the copy into the live maps measured as dear as the redraw it saved - 2026-11-16; kept for A/B)
        if (use_st) {
            // checker (owner's race 2026-11-16: the cache ran, static redraws on ~10% of frames, yet the cascades took as
            // long as before): on a timed frame the three steps timed apart - static redraw (forced then), copy, moving
            auto tick = [&]() {
                if (!timed) return std::chrono::steady_clock::time_point{};
                gl.glFinish();
                return std::chrono::steady_clock::now();
            };
            const auto t0 = tick();
            if (redraw[c]) {
                set_filter = 1;
                fill(g_st_fb[c], kMapSize, false, false, true);
                if (dyn_maps) fill(g_st_fb[2 + c], kDynSize, true, false, true);
                if (far_maps) fill(g_st_fb[4 + c], kDynSize, true, true, true);
            }
            if (g_stb[c].active && !g_stb[c].done) {  // a quarter of the background rebuild into the back maps
                StBuild& b = g_stb[c];
                const size_t n = b.snap.size(), i0 = n * (size_t)b.slice / kStSlices, i1 = n * (size_t)(b.slice + 1) / kStSlices;
                std::vector<const Draw*> part;
                part.reserve(i1 - i0);
                for (size_t i = i0; i < i1; ++i) part.push_back(&b.snap[i]);
                dlist = &part;
                set_filter = 0;
                const bool first = b.slice == 0;
                fill_l(g_st_fb2[c], kMapSize, false, false, first, b.light);
                if (dyn_maps) fill_l(g_st_fb2[2 + c], kDynSize, true, false, first, b.light);
                if (far_maps) fill_l(g_st_fb2[4 + c], kDynSize, true, true, first, b.light);
                dlist = &casters;
                if (++b.slice >= kStSlices) b.done = true;
            }
            const auto t1 = tick();
            const auto t2 = t1;  // (no copy: the effects pass and PC water read both maps - MaskInputs::st_map)
            set_filter = 2, dlist = &live[c];
            fill(g_map_fb[c], kMapSize, false, false, true);
            if (dyn_maps) fill(g_dyn_fb[c], kDynSize, true, false, true);
            if (far_maps) fill(g_dynfar_fb[c], kDynSize, true, true, true);
            set_filter = 0, dlist = &casters;
            const auto t3 = tick();
            if (timed) {
                using ms = std::chrono::duration<double, std::milli>;
                st_ms[c][0] = ms(t1 - t0).count(), st_ms[c][1] = ms(t2 - t1).count(), st_ms[c][2] = ms(t3 - t2).count();
            }
        } else {
            fill(g_map_fb[c], kMapSize, false, false, true);
            if (dyn_maps) fill(g_dyn_fb[c], kDynSize, true, false, true);
            if (far_maps) fill(g_dynfar_fb[c], kDynSize, true, true, true);
        }
        if (timed) {
            gl.glFinish();
            cascade_ms[c] = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - tc).count();
        }
    }
    far_pass = false;
    if (timed) {
        char b[200];
        std::snprintf(b, sizeof b, "[shadows] GPU per cascade: near %.2f ms, far %.2f ms (%s); far trim %s, %llu draws trimmed; small far casters skipped %llu\n",
                      cascade_ms[0], cascade_ms[1], g_baked && !g_sunlit.load() ? "full + unlit maps each" : "full map each, unlit maps not drawn",
                      trim ? "on" : "off", (unsigned long long)trimmed, (unsigned long long)trimmed_small);
        host_log(b);
        // static-shadow cache checker: redraws by reason since the last timed frame, and static casters whose buffers
        // the game rewrote (a track piece animated on the CPU: its shadow is redrawn, not frozen)
        char r[600];
        if (use_st) {
            std::string ids;
            for (size_t k = 0; k < g_st_rewritten.size() && k < 8; ++k) ids += " " + std::to_string(g_st_rewritten[k]);
            std::snprintf(r, sizeof r, "[shadowcache] on: %zu static casters; in %llu frames redrawn near %llu / far %llu "
                          "(box moved %llu / %llu, static set changed %llu / %llu, first or resized %llu / %llu), far moves deferred %llu, "
                          "sun changes %llu, static buffers rewritten %llu%s%s, %zu animated buffers\n", g_st_count, (unsigned long long)g_stc.frames,
                          (unsigned long long)g_stc.redraw[0], (unsigned long long)g_stc.redraw[1], (unsigned long long)g_stc.moved[0],
                          (unsigned long long)g_stc.moved[1], (unsigned long long)g_stc.changed[0], (unsigned long long)g_stc.changed[1],
                          (unsigned long long)g_stc.first[0], (unsigned long long)g_stc.first[1], (unsigned long long)g_stc.deferred,
                          (unsigned long long)g_stc.sun, (unsigned long long)g_stc.rewrites, ids.empty() ? "" : ": buffers", ids.c_str(), g_anim_buffers.size());
        } else {
            std::snprintf(r, sizeof r, "[shadowcache] off (%s)\n", !cfg.shadow_cache ? "setting" : !g_blit ? "no glBlitFramebuffer" : "failed, see above");
        }
        host_log(r);
        if (use_st) {
            std::snprintf(r, sizeof r, "[shadowcache] GPU near: static redraw %.2f (on ~%llu of %llu frames), copy %.2f (none now), moving %.2f ms | "
                          "far: static redraw %.2f (~%llu), copy %.2f, moving %.2f ms\n", st_ms[0][0], (unsigned long long)g_stc.redraw[0],
                          (unsigned long long)g_stc.frames, st_ms[0][1], st_ms[0][2], st_ms[1][0], (unsigned long long)g_stc.redraw[1],
                          st_ms[1][1], st_ms[1][2]);
            host_log(r);
        }
        g_stc = StCount{};
        g_st_rewritten.clear();
    }
    gl.glDisable(0x8037);
    if (draw_far) g_far_valid = true;
    cast_check(casters, lights, inv_vp, kMapSize);
    if (gl_frame_count() + 1 == host_config().gl_trace_frame && !host_config().gl_trace_dir.empty()) dump_shadow_maps();
    if (timed) {
        gl.glFinish();
        char b[200];
        std::snprintf(b, sizeof b, "[shadows] GPU: shadow maps %.2f ms (%zu casters x %d; %llu object draws outside a map skipped)\n",
                      std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(), g_draws.size(),
                      draw_far ? 2 : 1, (unsigned long long)culled);
        host_log(b);
    }
    {
        const auto sp_t3 = std::chrono::steady_clock::now();
        auto ms = [](std::chrono::steady_clock::time_point a, std::chrono::steady_clock::time_point b) {
            return std::chrono::duration<double, std::milli>(b - a).count();
        };
        const double total = ms(sp_t0, sp_t3);
#ifdef SH_CHECK
        if (g_cache_frame % 300 == 0) {
            char b[300];
            std::snprintf(b, sizeof b, "[shchk] cache list %llu compared, %llu wrong | buffers %llu, %llu wrong | live lists %llu, %llu wrong\n", (unsigned long long)g_shchk[0], (unsigned long long)g_shchk[1], (unsigned long long)g_shchk[2], (unsigned long long)g_shchk[3], (unsigned long long)g_shchk[4], (unsigned long long)g_shchk[5]);
            host_log(b);
        }
#endif
        static int slow_logged = 0;
        if (total > 20.0 && slow_logged < 40) {
            ++slow_logged;
            char b[300];
            std::snprintf(b, sizeof b, "[shadows] slow pass frame %llu: %.1f ms - caster list %.1f (%zu casters, cache %zu, %llu remembered drawn), static-cache decision %.1f, cascades %.1f (static redraw near %d far %d)\n",
                          (unsigned long long)gl_frame_count(), total, ms(sp_t0, sp_t1), casters.size(), g_cache.size(),
                          (unsigned long long)g_cached_drawn, ms(sp_t1, sp_t2), ms(sp_t2, sp_t3), redraw[0] ? 1 : 0, redraw[1] ? 1 : 0);
            host_log(b);
        }
    }
    restore(s);
    g_pending.ready = true;
    g_pending.timed = timed;
    g_pending.st = use_st && !g_st_failed;
    g_pending.scene_fb = scene_fb;
    g_pending.depth_tex = depth_tex;
    g_pending.w = w;
    g_pending.h = h;
    g_pending.inv_vp = inv_vp;
    g_pending.lights[0] = lights[0];
    g_pending.lights[1] = lights[1];
    std::memcpy(g_pending.cam, cam, sizeof cam);
    last_good = g_pending, have_good = true;
    if (have_t) last_t[0] = gt[0], last_t[1] = gt[1], last_t[2] = gt[2];
}

uint32_t cached_drawn() { return (uint32_t)g_cached_drawn; }
uint64_t caster_set(uint32_t* count) {
    if (count) *count = (uint32_t)g_caster_count;
    return g_caster_set;
}

void last_static_maps(uint32_t map[2]) {
    const bool st = g_pending.st && g_st_tex[0] && g_st_tex[1];
    map[0] = st ? g_st_tex[0] : g_map_tex[0], map[1] = st ? g_st_tex[1] : g_map_tex[1];
}
float map_texel() { return 1.0f / (float)(kMapSize > 0 ? kMapSize : 2048); }
bool last_cascades(uint32_t map[2], float light[2][16]) {
    if (!enabled() || !g_map_tex[0] || !g_map_tex[1]) return false;
    map[0] = g_map_tex[0], map[1] = g_map_tex[1];
    std::memcpy(light[0], g_pending.lights[0].data(), 64);
    std::memcpy(light[1], g_pending.lights[1].data(), 64);
    return true;
}

bool mask_inputs(MaskInputs& mi) {
    if (!g_pending.ready || !enabled()) return false;
    g_pending.ready = false;
    const HostConfig& cfg = host_config();
    mi.dark_only = cfg.sun_only;
    mi.map[0] = g_map_tex[0], mi.map[1] = g_map_tex[1];
    mi.dyn_map[0] = g_dyn_tex[0], mi.dyn_map[1] = g_dyn_tex[1];
    mi.dyn_far[0] = g_dynfar_tex[0], mi.dyn_far[1] = g_dynfar_tex[1];
    for (int c = 0; c < 2; ++c) {
        const bool st = g_pending.st && g_st_tex[c] && g_st_tex[2 + c] && g_st_tex[4 + c];
        mi.st_map[c] = st ? g_st_tex[c] : mi.map[c];
        mi.st_dyn[c] = st ? g_st_tex[2 + c] : mi.dyn_map[c];
        mi.st_far[c] = st ? g_st_tex[4 + c] : mi.dyn_far[c];
    }
    mi.dyn_size = (float)kDynSize;
    std::memcpy(mi.light[0], g_pending.lights[0].data(), 64);
    std::memcpy(mi.light[1], g_pending.lights[1].data(), 64);
    std::memcpy(mi.inv_vp, g_pending.inv_vp.data(), 64);
    std::memcpy(mi.flip, g_flip, 16);
    mi.strength = std::lround(cfg.light_debug) == 3 ? 0.0f : cfg.shadow_strength;  // (LIGHT DEBUG 3: no shadows)
    mi.bias = 0.0005f * 600.0f / (kBoxUp + kBoxDown);  // (the same 0.15 world units as with the 600-deep box)
    mi.map_size = (float)kMapSize;
    // shadow_softness is in texels of a 2048 map: scaled so the soft edge keeps its width on the ground
    mi.softness = cfg.shadow_softness * (cfg.shadow_soft_mul > 0.0f ? cfg.shadow_soft_mul : 1.0f) * (float)kMapSize / 2048.0f;
    mi.reach = !g_track_full_reach;
    mi.reach_units = g_track_reach.load();
    {   // the (up to 8) zone segments nearest the camera
        std::lock_guard<std::mutex> lk(g_zone_mu);
        std::vector<std::pair<float, size_t>> near;
        const float* c = g_pending.cam;
        for (size_t k = 0; k < g_zone_segs.size(); ++k) {
            const auto& z = g_zone_segs[k];
            const float mx = 0.5f * (z[0] + z[4]), my = 0.5f * (z[1] + z[5]), mz = 0.5f * (z[2] + z[6]);
            near.push_back({(mx - c[0]) * (mx - c[0]) + (my - c[1]) * (my - c[1]) + (mz - c[2]) * (mz - c[2]), k});
        }
        std::sort(near.begin(), near.end());
        mi.zones = (int)std::min<size_t>(near.size(), 8);
        for (int k = 0; k < mi.zones; ++k) {
            const auto& z = g_zone_segs[near[(size_t)k].second];
            for (int j = 0; j < 4; ++j) mi.zone_a[k][j] = z[j], mi.zone_b[k][j] = z[4 + j];
        }
    }
    mi.baked = g_baked;
    mi.sunlit = g_baked && g_sunlit.load();
    mi.sunlit_full = g_sunlit_full.load();
    mi.sunlit_kart = g_sunlit_kart.load();
    std::memcpy(mi.baked_par, cfg.shadow_baked, 16);
    if (++g_frames == 1 || g_frames % 600 == 0) {
        char b[480];
        std::snprintf(b, sizeof b, "[shadows] frame: %zu casters drawn; totals: captured %llu (alpha-tested %llu; CPU positions copied %llu), skipped: discard %llu, no matrix %llu, "
                      "client arrays %llu, other %llu; kart blob shadows hidden %llu; out-of-view casters %llu (cache %zu, outside the cascades %zu, shadow out of view %zu, cap %zu); flip %.0f %.0f; camera %.1f %.1f %.1f\n", g_draws.size(),
                      (unsigned long long)g_stats.captured, (unsigned long long)g_stats.alpha, (unsigned long long)g_stats.copied, (unsigned long long)g_stats.discard,
                      (unsigned long long)g_stats.no_matrix, (unsigned long long)g_stats.client,
                      (unsigned long long)g_stats.other, (unsigned long long)g_stats.kart_shadows, (unsigned long long)g_cached_drawn, g_cache.size(), g_cached_outside, g_cached_behind, fps::heat_step() ? kMaxCachedDrawnWarm : kMaxCachedDrawn, g_flip[0], g_flip[1], g_pending.cam[0], g_pending.cam[1],
                      g_pending.cam[2]);
        host_log(b);
    }
    return true;
}

void debug_scene_alpha(int32_t w, int32_t h) {
    if (g_ok && gl_frame_count() + 1 == host_config().gl_trace_frame) dump_scene_alpha(w, h);
}

void buffer_changed(uint32_t id) {
    if (id)
        for (StBuild& b : g_stb)
            if (b.active)
                for (const Draw& d : b.snap)
                    if (d.vbo == id || d.ibo == id || (d.alpha && d.uvbo == id)) { b = StBuild{}; break; }
    if (id && kFixedStatic && g_buf_written.size() < 65536) g_buf_written[id] = g_cache_frame;
    if (id && kFixedStatic && !g_fixed_store.empty()) fixed_forget_buffer(id);
    if (id && g_st_buffers.count(id)) {
        ++g_stc.rewrites;
        // (animated only from the 3rd rewrite - owner, 2026-12-10: "lots of shadow pop in now, and some flicker": a one-off rewrite (the
        // game streaming a buffer) moved that track piece out of the static set for the rest of the race; the squid rewrites every frame)
        // (... and the static maps redrawn when one turns animated - owner, 2026-12-10: "a still shadow from a piece of the track that moves at
        // the very end of the race", recording 6593-6667: its shadow stayed in the cached map)
        if (++g_buf_rewrites[id] >= 3 && g_anim_buffers.size() < 4096 && g_anim_buffers.insert(id).second) g_st_valid[0] = g_st_valid[1] = false;
        if (g_st_rewritten.size() < 8 && std::find(g_st_rewritten.begin(), g_st_rewritten.end(), id) == g_st_rewritten.end()) g_st_rewritten.push_back(id);
    }
    if (id && g_cache_buffers.count(id)) {
        forget_buffer(id);
        g_cache_buffers.erase(id);
    }
}

void frame_stats(int out[4]) {
    out[0] = g_stat_captured, out[1] = (int)g_caster_count, out[2] = (int)g_cached_drawn, out[3] = g_stat_maps;
}
// ---- METALFX: the motion of moving objects (from frame generation's, 2026-11-12) ----
namespace {
U g_mo_prog = 0, g_mo_tex = 0, g_mo_fb = 0, g_mo_depth = 0;
I g_mo_w = 0, g_mo_h = 0;
struct MoPrev { M4 w; float vel[3]; };
std::unordered_map<uint64_t, std::vector<MoPrev>> g_mo_prev;
const char* kVsMotion = R"(
attribute vec4 a_pos;
uniform mat4 u_cur, u_prev;
uniform vec4 u_flip;
varying vec4 v_cur, v_prev;
void main() {
    vec4 p = vec4(a_pos.xyz, 1.0);
    v_cur = p * u_cur;
    v_prev = p * u_prev;
    gl_Position = v_cur * u_flip;
}
)";
const char* kFsMotion = R"(
precision highp float;
varying vec4 v_cur, v_prev;
void main() {
    vec2 c = v_cur.xy / v_cur.w, q = v_prev.xy / max(v_prev.w, 1e-4);
    gl_FragColor = vec4((q - c) * 0.5, v_cur.w, max(v_prev.w, 0.6));  // b: the camera distance (clip w), for the depth match; a: the last frame's (none: 0)
}
)";
uint64_t mo_key(const Draw& d) {  // (positions copied from CPU memory: another buffer every frame - known by their indices)
    uint64_t k = (d.client ? 0x51ull : (uint64_t)d.vbo) * 0x9E3779B97F4A7C15ull ^ ((uint64_t)d.ibo << 32) ^ (uint64_t)(uint32_t)d.first_or_offset;
    return (k ^ ((uint64_t)(uint32_t)d.count << 17) ^ (d.client ? 0 : (uint64_t)d.aoff)) * 0xD6E8FEB86659FD93ull ^ d.model;
}
}  // namespace

std::string g_mo_report;
std::string motion_report() { return g_mo_report; }
U object_motion(I w, I h, const float* vp, const float* prev_vp, const float* flip) {
    if (!g_ok || w <= 0 || h <= 0) return 0;
    if (!g_vao) {  // (made with the shadow maps; METALFX needs the motion with SHADOWS OFF too)
        gl.glGenVertexArraysOES(1, &g_vao);
        if (!g_vao) return 0;
    }
    M4 v{}, inv_vp{}, pv{};
    std::memcpy(v.data(), vp, 64);
    std::memcpy(pv.data(), prev_vp, 64);
    if (!inverse(v, inv_vp)) return 0;
    struct Item { const Draw* d; M4 cur, prev; };
    std::vector<Item> items;
    std::unordered_map<uint64_t, std::vector<MoPrev>> now;
    size_t seen = 0;
    g_mo_report.clear();
    // (whatever moved, not only what is drawn without a lightmap: with the PC environments the karts take the track's light, d.dyn 0, and had the
    // road's motion - FRAME GENERATION tore them in two, run r4 / [mochk] r5, 2026-12-23. What stands where the same mesh stood is still; a mesh
    // whose old place is still taken - rows of posts - is not the one that moved)
    // (all of them, 2026-12-23: Seasonal Shrines' gates, one mesh every 10 units up the stairs, each took its neighbour's place for its own old one
    // and kept that speed from then on. 'loose': the matrix may have been worked back out of the camera's, less exact)
    auto same = [](const M4& a, const M4& b, bool loose) {
        for (size_t i = 0; i < 12; ++i)
            if (std::fabs(a[i] - b[i]) > (i % 4 == 3 ? 0.005f : 0.002f) * (loose ? 4.0f : 1.0f)) return false;
        return true;
    };
    std::unordered_map<uint64_t, std::vector<M4>> stand;
    for (const Draw& d : g_draws)
        if (!d.alpha && (d.dyn || !d.wvp)) stand[mo_key(d)].push_back(d.wvp ? mul(inv_vp, d.obj) : d.obj);
    for (const Draw& d : g_draws) {
        if (d.alpha || (!d.dyn && d.wvp)) continue;
        ++seen;
        const M4 wm = d.wvp ? mul(inv_vp, d.obj) : d.obj;
        const uint64_t k = mo_key(d);
        MoPrev me{wm, {0, 0, 0}};
        const auto it = g_mo_prev.find(k);
        const MoPrev* best = nullptr;
        if (it != g_mo_prev.end()) {  // the same geometry nearest to where its last motion would have taken it (four wheels are one mesh)
            float bd = 6.0f * 6.0f;
            bool still = false;
            for (const MoPrev& p : it->second) still = still || same(p.w, wm, d.dyn || d.wvp);
            if (still) { now[k].push_back(me); continue; }
            const std::vector<M4>& here = stand[k];
            for (const MoPrev& p : it->second) {
                if (std::any_of(here.begin(), here.end(), [&](const M4& m) { return same(m, p.w, d.dyn || d.wvp); })) continue;
                const float x = p.w[3] + p.vel[0] - wm[3], y = p.w[7] + p.vel[1] - wm[7], z = p.w[11] + p.vel[2] - wm[11], q = x * x + y * y + z * z;
                if (q < bd) bd = q, best = &p;
            }
        }
        if (best) {
            float turn = 0.0f;
            for (int i = 0; i < 12; ++i)
                if (i % 4 != 3) turn = std::max(turn, std::fabs(wm[(size_t)i] - best->w[(size_t)i]));
            for (int i = 0; i < 3; ++i) me.vel[i] = wm[(size_t)(i * 4 + 3)] - best->w[(size_t)(i * 4 + 3)];
            const float mv = std::fabs(me.vel[0]) + std::fabs(me.vel[1]) + std::fabs(me.vel[2]);
            if (mv > 0.01f || turn > 0.004f) {  // (still: the camera's motion covers it)
                M4 was = best->w;
                if (turn > 0.35f) {  // (a wheel: more than ~20 degrees a frame - its picture is not followed round, only along)
                    was = wm;
                    for (size_t i = 3; i < 12; i += 4) was[i] = best->w[i];
                }
                items.push_back({&d, mul(v, wm), mul(pv, was)});
                if (guest::g_perf_race.load() && g_mo_report.size() < 12000) {
                    char b[160];
                    std::snprintf(b, sizeof b, "\n   %08x n %d dyn %d client %d at %.1f %.1f %.1f by %.2f %.2f %.2f turn %.3f", d.model, d.count, (int)d.dyn, (int)d.client, wm[3], wm[7], wm[11], me.vel[0], me.vel[1], me.vel[2], turn);
                    g_mo_report += b;
                }
            }
        }
        now[k].push_back(me);
    }
    g_mo_prev.swap(now);
    static uint64_t logged = 0;
    if (logged++ % 1800 == 0) host_log("[metalfx] object motion: " + std::to_string(items.size()) + " moving of " + std::to_string(seen) + " object draws\n");
    if (items.empty()) return 0;
    if (!g_mo_prog && !(g_mo_prog = link(kVsMotion, kFsMotion))) return 0;
    I fb = 0, prog = 0, vao = 0, abuf = 0, vpo[4] = {0, 0, 0, 0}, blend = 0, dtest = 0, dmask = 0, dfunc = 0, cull = 0, scissor = 0, stencil = 0, poly = 0;
    float cc[4] = {0, 0, 0, 0};
    gl.glGetIntegerv(0x8CA6, &fb);
    gl.glGetIntegerv(0x8B8D, &prog);
    gl.glGetIntegerv(0x85B5, &vao);
    gl.glGetIntegerv(0x8894, &abuf);
    gl.glGetIntegerv(0x0BA2, vpo);
    gl.glGetIntegerv(0x0BE2, &blend);
    gl.glGetIntegerv(0x0B71, &dtest);
    gl.glGetIntegerv(0x0B72, &dmask);
    gl.glGetIntegerv(0x0B74, &dfunc);
    gl.glGetIntegerv(0x0B44, &cull);
    gl.glGetIntegerv(0x0C11, &scissor);
    gl.glGetIntegerv(0x0B90, &stencil);
    gl.glGetIntegerv(0x8037, &poly);
    gl.glGetFloatv(0x0C22, cc);
    if (g_mo_w != w || g_mo_h != h) {
        I was = 0;
        gl.glGetIntegerv(0x8069, &was);
        if (!g_mo_tex) gl.glGenTextures(1, &g_mo_tex), gl.glGenTextures(1, &g_mo_depth), gl.glGenFramebuffers(1, &g_mo_fb);
        for (int k = 0; k < 2; ++k) {
            gl.glBindTexture(0x0DE1, k ? g_mo_depth : g_mo_tex);
            if (k) gl.glTexImage2D(0x0DE1, 0, 0x1902, w, h, 0, 0x1902, 0x1405, nullptr);  // (its own depth: a GPU-skinned racer is redrawn in its bind pose)
            else gl.glTexImage2D(0x0DE1, 0, 0x1908, w, h, 0, 0x1908, 0x8D61, nullptr);
            gl.glTexParameteri(0x0DE1, 0x2801, 0x2600);
            gl.glTexParameteri(0x0DE1, 0x2800, 0x2600);
            gl.glTexParameteri(0x0DE1, 0x2802, 0x812F);
            gl.glTexParameteri(0x0DE1, 0x2803, 0x812F);
        }
        gl.glBindTexture(0x0DE1, (U)was);
        g_mo_w = w, g_mo_h = h;
    }
    gl.glBindFramebuffer(0x8D40, g_mo_fb);
    gl.glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, g_mo_tex, 0);
    gl.glFramebufferTexture2D(0x8D40, 0x8D00, 0x0DE1, g_mo_depth, 0);
    U done = 0;
    if (gl.glCheckFramebufferStatus(0x8D40) == 0x8CD5) {
        gl.glViewport(0, 0, w, h);
        for (const U cap : {0x0BE2u, 0x0B44u, 0x0C11u, 0x0B90u, 0x8037u}) gl.glDisable(cap);
        gl.glClearColor(0, 0, 0, 0);
        gl.glClearDepthf(1.0f);
        gl.glDepthMask(1);
        gl.glClear(0x4000 | 0x100);
        gl.glEnable(0x0B71);
        gl.glDepthFunc(0x0201);  // LESS
        gl.glBindVertexArrayOES(g_vao);
        gl.glEnableVertexAttribArray(0);
        for (U a = 1; a < 8; ++a) gl.glDisableVertexAttribArray(a);  // (the shadow pass's foliage inputs)
        gl.glUseProgram(g_mo_prog);
        const I lc = gl.glGetUniformLocation(g_mo_prog, "u_cur"), lp = gl.glGetUniformLocation(g_mo_prog, "u_prev");
        gl.glUniform4fv(gl.glGetUniformLocation(g_mo_prog, "u_flip"), 1, flip);
        for (const Item& it : items) {
            const Draw& d = *it.d;
            gl.glUniformMatrix4fv(lc, 1, 0, it.cur.data());
            gl.glUniformMatrix4fv(lp, 1, 0, it.prev.data());
            gl.glBindBuffer(0x8892, d.vbo);
            gl.glVertexAttribPointer(0, d.size, d.atype, d.norm, d.stride, (const void*)d.aoff);
            if (d.index_type) {
                gl.glBindBuffer(0x8893, d.ibo);
                gl.glDrawElements(d.mode, d.count, d.index_type, (const void*)(intptr_t)d.first_or_offset);
            } else {
                gl.glDrawArrays(d.mode, d.first_or_offset, d.count);
            }
        }
        done = g_mo_tex;
    }
    gl.glBindVertexArrayOES((U)vao);
    gl.glBindBuffer(0x8892, (U)abuf);
    gl.glUseProgram((U)prog);
    gl.glBindFramebuffer(0x8D40, (U)fb);
    gl.glViewport(vpo[0], vpo[1], vpo[2], vpo[3]);
    gl.glClearColor(cc[0], cc[1], cc[2], cc[3]);
    gl.glDepthMask((uint8_t)dmask);
    gl.glDepthFunc((U)dfunc);
    auto put = [](U cap, I on) { on ? gl.glEnable(cap) : gl.glDisable(cap); };
    put(0x8037, poly), put(0x0BE2, blend), put(0x0B71, dtest), put(0x0B44, cull), put(0x0C11, scissor), put(0x0B90, stencil);
    return done;
}

bool maps_reused() { return g_maps_reused; }
void frame_end() {
    g_stat_captured = 0, g_stat_maps = 0, g_maps_reused = false;
    g_draws.clear();
    {
        const float use = std::max((float)g_want_draws / (float)kClientMaxDraws, (float)g_want_bytes / (float)kClientMaxBytes);
        if (use < kFarOn) g_far_allow = true;
        else if (use > kFarOff) g_far_allow = false;
        g_want_draws = g_want_bytes = 0;
    }
    g_client_used = 0, g_client_bytes = 0;
    g_static_upload = 0;
    static uint64_t frames = 0;
    if (++frames % 600 == 0 && !g_static_client.empty()) {  // unused unchanging copies freed; checker
        size_t freed = 0;
        for (auto it = g_static_client.begin(); it != g_static_client.end();) {
            if (!it->second.vbo && g_cache_frame - it->second.last > 120) {  // (noted once, not seen again: a racer's pose)
                it = g_static_client.erase(it);
            } else if (it->second.vbo && !g_keep_world.load() && g_cache_frame - it->second.last > kKeepFrames + 600) {  // (past the remembered casters' life; never on kKeepWorldTracks, whose world meshes stay all race)
                gl.glDeleteBuffers(1, &it->second.vbo);
                g_static_bytes -= it->second.len, ++freed;
                it = g_static_client.erase(it);
            } else {
                ++it;
            }
        }
        char b[420];
        std::snprintf(b, sizeof b, "[shadows] unchanging CPU-array casters: %zu kept (%zu KB), %llu draws from them, %llu new, %llu found animated, %zu freed; "
                      "far ones left out: %llu seen before, %llu new contents; animated beyond %.0f: %llu copied, %llu left out (600 frames; kept = noted + copied)\n",
                      g_static_client.size(), g_static_bytes / 1024, (unsigned long long)g_static_hits, (unsigned long long)g_static_new,
                      (unsigned long long)g_static_anim, freed, (unsigned long long)g_far_known, (unsigned long long)g_far_new,
                      kClientNear, (unsigned long long)g_client_far_copied, (unsigned long long)g_client_far_skipped);
        host_log(b);
        std::snprintf(b, sizeof b, "[view] scene draws: %llu in view, %llu beside, %llu behind, %llu track meshes; shadow casters drawn: %llu in view, %llu beside, %llu behind, %llu track meshes (600 frames)\n",
                      (unsigned long long)g_vis_draw[0], (unsigned long long)g_vis_draw[1], (unsigned long long)g_vis_draw[2], (unsigned long long)g_vis_draw[3],
                      (unsigned long long)g_vis_cast[0], (unsigned long long)g_vis_cast[1], (unsigned long long)g_vis_cast[2], (unsigned long long)g_vis_cast[3]);
        host_log(b);
        for (int i = 0; i < 4; ++i) g_vis_draw[i] = g_vis_cast[i] = 0;
        g_static_hits = g_static_new = g_static_anim = g_far_known = g_far_new = g_client_far_copied = g_client_far_skipped = 0;
    }
    g_applied = false;
}

void log_zone_mark() {
    std::string t;
    {
        std::lock_guard<std::mutex> lk(g_zone_mu);
        t = g_track_name;
    }
    char b[160];
    std::snprintf(b, sizeof b, "[zone mark] track %s camera %.1f %.1f %.1f\n", t.empty() ? "-" : t.c_str(), g_pending.cam[0],
                  g_pending.cam[1], g_pending.cam[2]);
    host_log(b);
}

}  // namespace shadows
}  // namespace guest
