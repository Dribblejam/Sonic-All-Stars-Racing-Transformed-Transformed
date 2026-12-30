// Host-side screen-space ambient occlusion for the host GL (gles_host.cpp).
//
// The Android build has SSAO compiled out (SlSceneSSAOTask::Process is `bx lr`; analysis/shadows.md), so this is
// our own post-process, invisible to the game:
//   - the depth+stencil renderbuffer of the game's 3D framebuffer (DEPTH24_STENCIL8, attached to both depth and
//     stencil) is replaced by a DEPTH24_STENCIL8 texture of the same size, so depth can be sampled;
//   - the camera comes from the game's own `gViewProjection` uniform of the opaque draws;
//   - when the opaque part of the 3D pass ends (first blended draw into that framebuffer, or the switch away from
//     it, whichever comes first), AO is computed from depth, blurred depth-aware, and multiplied into the colour
//     buffer. Transparent effects drawn afterwards and the HUD (drawn on the default framebuffer) are untouched.
// All GL state the passes touch is saved and restored; the passes use their own VAO.
#pragma once

#include <cstdint>
#include <string>

namespace guest {
namespace ssao {

void init(void* (*get_proc)(const char*));  // with the platform's EGL/GL lookup, before any other call

// Hooks from the game's GL calls (render thread). Return true where the call was handled here.
void renderbuffer_storage(uint32_t rb, uint32_t fmt, int32_t w, int32_t h);      // after the host call
bool framebuffer_renderbuffer(uint32_t attachment, uint32_t rb);                  // instead of the host call
void before_bind_framebuffer(uint32_t fb);
// MSAA (HostConfig::aa_mode 2 / 3): the game's binds of the scene framebuffer go to the multisampled one until it is resolved
uint32_t redirect_framebuffer(uint32_t fb);
bool is_scene_fb(uint32_t fb);   // the scene framebuffer, or its multisampled stand-in while MSAA redirects it
void ms_resolve_now();           // MSAA: before a mid-scene read of the scene's textures (a copy; drawing stays multisampled)
// TAA (HostConfig::aa_mode 4): this frame's sub-pixel jitter in clip space (false: no TAA now) - for the scene's camera matrices
bool taa_jitter(float& jx, float& jy);
// ... the same jitter in scene pixels, as last made by taa_jitter (false: no TAA) - for passes that read the jittered scene (bloom)
bool taa_jitter_px(float& px, float& py);
bool taa_scene_bound(uint32_t logical_fb);  // the game's framebuffer is the scene's
// at the final pass, before it reads the scene: the scene's colour blended with its history (state restored)
void taa_resolve();
// TAA UPSCALE (ANTI-ALIASING 5): the scene stays jittered at its own size, no scene-size resolve; gl_fsr.cpp blends the final
// pass's picture into a history at the screen's size. What it needs from this frame (false: no history this frame).
struct TaauIn {
    uint32_t depth;     // the scene's depth texture (scene orientation)
    float vp[16];       // world -> camera clip, this frame (unjittered)
    float inv_vp[16];   // camera clip -> world, this frame (unjittered)
    float prev_vp[16];  // world -> clip, the frame the history was made at
    bool prev_ok;       // prev_vp is set
    float flip[4];      // dmr_BufferFlip of the scene
    float jit[2];       // this frame's jitter in scene pixels (Halton - 0.5)
    uint32_t scene_tex; // the scene's colour texture (alpha: the gl_shadows tags - 3/255 emissive), 0 if none
};
bool taau_inputs(TaauIn& o);
void taau_done();  // the history now holds this frame (its view-projection becomes prev_vp)
void before_draw();
void use_program(uint32_t prog);
void program_linked(uint32_t prog);
void uniform_matrix4(int32_t loc, int32_t count, const float* v);
void frame_end();
void frame_stats(int out[2]);
bool last_luminance(float* lum, uint64_t* frame);  // the scene's average luminance of an earlier frame (flash check)  // this frame: effects applied (0/1), opaque scene draws before them
uint32_t scene_framebuffer();
void scene_size(int32_t& w, int32_t& h);  // that framebuffer's size
uint32_t scene_depth_texture();  // its depth (and stencil) texture
void set_track_shadow_ambient(float v);
void set_track_ao(const char* folder);  // the PC's own AO values of this track (none: the menus' old AO)
void set_track_haze(float len, float start, float cap);  // the distance haze's length / start on this track (<= 0 / < 0: from its fog)  // the ambient share left in cast shadows on this track (<= 0: the setting's)
void final_thumb(int w, int h, const std::string& path);  // a small copy of the final picture at the swap -> PNG + float dump
void flickchk_final(int w, int h);  // [flickchk] checker: the final picture at the swap (default framebuffer bound)
bool frame_view_proj(float out[16]);  // this frame's camera world -> clip (the TAA's layout: clip j = (x y z 1) . out[4j..4j+3])
void prewarm();  // compile the effects' shaders now (render thread; during a loading screen)
void set_track(const char* folder);
// The track's fog as the game uploads it (gFogColour = colour x intensity, gFogParams = start, end, cap, 1 / (end - start));
// render thread. The haze pass takes its tint and distances from it.
void set_fog_colour(const float c[3]);
void set_season_tint(const float tint[3]);  // the season sun colour relative to spring (1 1 1: none): the haze follows it (Shinobi)
void set_fog_params(const float p[4]);
void fog_vote_settle();  // the frame's majority gFogParams for the haze (gl_ssao.cpp)
// this frame's haze (colour in scene units, cap; start, 1 / length, sky fade start, 1 / fade length), for later draws (water)
bool haze_now(float out[8]);
// the game's fog colour replaced while the haze is on (the haze colour), false: leave it
bool fog_colour_override(const float in[3], float out[3]);
uint32_t exposure_texture();  // 1x1 half-float texture: r = adapted Vita auto exposure (0 = not available)
float roulette_start();  // 0 - 1: the camera on Roulette Road's start straight (update_exposure)
void set_exposure_params(float key, float lo, float hi, float speed);
void set_meter_late(bool on);  // the exposure metered after the shadow / AO composite, as the PC (default: before it)
void set_pc_meter_weights(bool on);  // the PC's channel weights in the meter (0.45 0.7154 0.3, its shader 0074ffa0), not Rec. 709's
void set_pc_meter(bool on);  // the PC's meter: the sky counted, the luminance smoothed (not the exposure), its own rate
void set_auto_exposure(bool on);
  // per track (the tonemap file's 17th float)
  // loads the track's run-time lights from the add-on (any thread)  // the game's 3D framebuffer that has our depth texture (0 = none yet)

bool auto_exposure_on();  // the switch, or always on Dragon Canyon
}  // namespace ssao
}  // namespace guest
