// Host-side real-time sun shadows for the host GL (gles_host.cpp), prototype.
//
// The Android build has real-time shadows (PSSM) only in its deferred/console path, with no shaders for it
// (analysis/shadows.md), so this is our own pass, invisible to the game:
//   - capture: every opaque draw into the game's 3D framebuffer (the one gl_ssao.cpp gives a depth texture) is
//     recorded: its position attribute (buffer, format), index buffer, draw call and object-to-world matrix (from the
//     program's gWorld rows, or g_worldViewProj with the frame's gViewProjection);
//   - shadow maps: when the opaque part of the 3D pass ends (gl_ssao.cpp's apply point), the recorded geometry (plus
//     remembered static casters out of view) is drawn again, depth only, from the track's sun into two 2048x2048
//     depth textures (near and far cascades, orthographic boxes around the area in front of the camera);
//   - shading: gl_ssao.cpp's half-resolution effects pass looks each pixel up in the maps (mask_inputs), blurs the
//     result with the AO, combines it with the baked lightmap shadow and multiplies the scene in one composite.
// Draws whose fragment shader discards (alpha-tested foliage) are not casters in the prototype. All GL state the
// passes touch is saved and restored; the passes use their own VAO.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace guest {
namespace shadows {

void init(void* (*get_proc)(const char*));  // with the platform's EGL/GL lookup
bool enabled();
// The track being created (TrackManager::CreateTrack, game thread): tracks listed in kNoShadowTracks get no real-time
// shadows (the game's own kart blob shadow stays).
void set_track(const char* name);
bool warming();  // the track's first kWarmFrames shadow passes (the sector lists bypassed on kNoPvsTracks: everything drawn once, kept)
// Scene alpha carries the lightmap tag (lightmapped >= 0.016, emissive 3/255, other opaque draws 0).
bool scene_tagged();
void castchk_request(uint64_t frame);  // [castchk] on that frame, at four spots on the road ahead
size_t casters_last();
// The direction (from the sun) the shadow maps were last drawn with; false before the first maps.
bool sun_direction(float d[3]);
// Run-time sun lighting on the current track (gles_host.cpp): see MaskInputs::sunlit.
void set_sunlit(bool on, float kart_scale = 1.0f, bool full = false);  // full: the track's light is ambient + sun (mode 1)
// The maps and world -> light clip matrices (S form, v * M) last drawn, for a draw after the opaque end (gl_pcwater.cpp).
bool last_cascades(uint32_t map[2], float light[2][16]);
float map_texel();  // 1 / the cascades' size in texels (the PC water's softened lookup)
void last_static_maps(uint32_t map[2]);  // the cached static maps to pair with last_cascades' (or those again)
uint32_t cached_drawn();  // out-of-view casters in the last maps
uint64_t caster_set(uint32_t* count);  // all casters in the last maps: an order-free key of their geometry, and how many
// Run-time sun: how much of the sun the next object draw without a lightmap (kart, character, prop) takes, from its
// light probe (gles_host.cpp): 0 full (probe bright: out in the sun), 1 half, 2 none (probe dark: inside a cave, its
// probe already holds the shade; owner 2026-10-31, karts dark in Dragon Canyon's cave). Written as alpha 0..2 / 255,
// below motion blur's 0.01 (karts stay unblurred) and the emissive tag.
void set_object_tag(int level);
void set_foliage_world(bool on);  // PC-environment tracks: foliage tagged as a sunlit surface (shadowed), not emissive
// Compile this module's shaders now (render thread; during a loading screen), not at their first use in a race.
void prewarm();

// Hooks from the game's GL calls (render thread).
void program_linked(uint32_t prog);
void use_program(uint32_t prog);
void uniform4fv(int32_t loc, int32_t count, const float* v);
void uniform_matrix4(int32_t loc, int32_t count, const float* v);
void bind_framebuffer(uint32_t fb);
// Before a draw call: mode, count, index type (0 for glDrawArrays), first vertex or index-buffer offset.
void before_draw(uint32_t mode, int32_t count, uint32_t index_type, uint32_t first_or_offset);
// True if the draw about to be made is the game's own kart blob shadow and real-time shadows replace it.
bool skip_draw();
// An index buffer's data uploaded (glBufferData: whole, glBufferSubData: a part): its largest 16-bit index is kept for the
// casters whose positions are in CPU memory (the range to copy).
void index_upload(uint32_t ibo, const void* data, size_t offset, size_t bytes, bool whole);
const std::vector<uint16_t>* ibo_data(uint32_t ibo);  // ([nrmchk]) an index buffer's copy, 16-bit halves; nullptr if none
const char* last_caster();  // checker: what before_draw did with the last draw (capture lines)
// inside a closed PC shadow-only box (the sun fully shaded there: the PC lights such places by their lamps)
bool sun_box_at(const float p[3]);
bool sun_roof_at(const float p[3]);  // a shadow-only model of the track between the point and the sun
// the cells the sun never reaches (saartplus/darkcells/<track>.bin 'DKC1'): the map's texture (0: none), par = grid corner, 1 / cell, cells x y z,
// slices per row. GL thread
uint32_t dark_cells(float par[8]);
void sun_boxes(float* mn, float* mx, int max_n);  // the closed boxes as min / max triples (gl_ssao composite)
bool client_index_range(uint32_t ibo, uint32_t off, int32_t count, uint32_t& lo, uint32_t& hi);  // (the host copy of a 16-bit index buffer)
// Lightmap marking (real-time shadows with baked-shadow handling, or motion blur): patched source for a fragment shader
// that samples the level lightmap (it then also writes the sample to alpha), or "" to keep the original. Call from
// glShaderSource.
std::string patch_fragment_source(const std::string& src);
// Around each draw: an opaque scene draw without a lightmap writes alpha 0 (blend state set and restored here).
bool alpha_begin();
// this draw is an eye cutout (gles_host kEyeCutoutKeys: blended, its clear texels discarded): alpha_begin gives it the object tag in
// alpha while keeping its colour blend
void set_cutout_draw(bool on);
void race_restarted();  // the camera time jumped back: cached shadows cleared
// this draw is foliage (gles_host): an object's tag becomes 3/255, 'not shaded' (no real-time shadow, no AO)
void set_foliage_draw(bool on);
// A buffer was deleted or re-specified: remembered out-of-view casters using it are dropped.
void buffer_changed(uint32_t id);
void alpha_end();

// Called by gl_ssao.cpp when the opaque part of the 3D pass ends: draw_maps (scene framebuffer, its depth texture and
// size, the frame's gViewProjection as uploaded) renders the shadow maps into our own framebuffers; mask_inputs then
// hands gl_ssao.cpp what its half-resolution effects pass needs to shade the scene (false: no shadows this frame).
void draw_maps(uint32_t scene_fb, uint32_t depth_tex, int32_t w, int32_t h, const float* view_proj);
struct MaskInputs {
    uint32_t map[2];      // depth textures: near, far cascade (every caster)
    uint32_t dyn_map[2];  // same cascades, casters drawn without a lightmap only (for lightmapped receivers)
    uint32_t dyn_far[2];  // the same casters, farthest depth per texel
    // static-shadow cache (SHADOW CACHE): the track meshes' cached maps for the three above; each live map then holds the
    // moving casters only and a texel's depth is the nearer (farthest maps: the farther) of the pair. Without the cache
    // these are the live maps again (min / max of a texture with itself)
    uint32_t st_map[2], st_dyn[2], st_far[2];
    float dyn_size;       // their size in texels
    float light[2][16];   // world -> light clip per cascade (S form, used as v * M)
    float inv_vp[16];     // camera clip -> world
    float flip[4];        // dmr_BufferFlip of the scene
    float strength, bias, map_size, softness;
    bool reach;           // the interior rule applies on this track (gl_ssao.cpp shadow_reach)
    float reach_units;    // this track's own reach, world units (0: HostConfig::shadow_reach)
    // shadow-free zones near the camera (owner's taps at cave / indoor entrances and exits): capsules a -> b, a.w the
    // radius; receivers inside take no real-time shadow and keep their baked lighting as it is (gl_ssao.cpp shadow())
    float zone_a[8][4], zone_b[8][4];
    int zones;
    bool baked;           // lightmapped pixels carry their lightmap sample in alpha (see patch_fragment_source)
    // run-time sun lighting (set_sunlit): lightmapped pixels carry their sun share instead (0.02 + 0.98 x share); the
    // real-time shadow from every caster removes that share (gl_ssao.cpp FINAL)
    bool sunlit;
    bool sunlit_full;     // ... ambient + sun tracks: HostConfig::shadow_ambient applies (not lamp-lit tracks)
    float sunlit_kart;    // ... and shadows on pixels without a lightmap x this (lamp-lit tracks: the sun's share)
    float baked_par[4];   // HostConfig::shadow_baked
    bool dark_only;       // SHADOWS OFF: no maps, only the baked cells no sun reaches (dark_cells: caves, tunnels)
};
bool mask_inputs(MaskInputs& mi);
// a three-finger capture: logs the track and the camera position (shadow zone marks)
void log_zone_mark();
// dmr_BufferFlip of the scene draws (recorded whenever the GL hooks are live, shadows on or off)
// METALFX: the motion of the objects that moved since the last call (karts, racers, props), from the draws captured for the shadows: a texture of
// this size, scene orientation - rg: last place - this place in uv, b: camera distance, a: 1 on an object. 0: none moved, or shadows are off.
std::string motion_report();  // (checker, FRAME GENERATION: what object_motion took for moving last time)
uint32_t object_motion(int32_t w, int32_t h, const float vp[16], const float prev_vp[16], const float flip[4]);
void buffer_flip(float out[4]);
// camera clip -> world (S form, used as v * M in GLSL) and the camera position, from the frame's view-projection
bool invert_view_proj(const float* view_proj, float inv[16], float cam[3], float fwd[3] = nullptr);  // fwd: unit view direction
// Debugging (gl_request_trace): write the scene alpha (lightmap samples) of the traced frame; scene framebuffer bound.
void debug_scene_alpha(int32_t w, int32_t h);
void frame_end();
void frame_stats(int out[4]);
bool maps_reused();  // this frame's maps are the last frame's (camera unchanged)  // this frame: draws captured, casters in the maps, cached casters, maps drawn (0/1)

}  // namespace shadows
}  // namespace guest
