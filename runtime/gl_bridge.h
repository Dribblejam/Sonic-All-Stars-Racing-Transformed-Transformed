// The game's EGL/GLES2 imports are served by one of two implementations:
//   gles_null.cpp  headless: consistent answers, no pixels (M7; tests, CI)
//   gles_host.cpp  forwards to a real host EGL/GLES2 (ANGLE) provided by the platform layer (M8)
// HostConfig::gl selects one before GuestProcess::start(). This header also carries the
// frame-counting / screenshot interface the front end uses with either implementation.
#pragma once

#include <cstdint>
#include <atomic>
#include <string>

namespace guest {

// ---- platform side of the host GL (implemented by platform/<os>/) ----
struct GlPlatform {
    // EGL and GLES2 entry points by name (core and extensions); nullptr if absent
    void* (*get_proc)(const char* name) = nullptr;
    void* native_display = nullptr;  // EGLNativeDisplayType for eglGetDisplay(EGL_DEFAULT_DISPLAY)
    void* native_window = nullptr;   // EGLNativeWindowType backing the game's ANativeWindow
    // HDR display (HostConfig::edr_peak): after the window surface is made on a half-float config, the platform puts its
    // layer into extended sRGB itself (ANGLE on Metal offers no EGL scRGB colour space). Returns true if it did.
    bool (*edr_surface)(void* native_window) = nullptr;
    // ... or (ANGLE on Metal has no float window config): the screen as a half-float texture the platform presents itself.
    // edr_screen_texture: a GL texture of w x h the platform shows (0 = failed); edr_present: show it (at each swap).
    unsigned (*edr_screen_texture)(int w, int h) = nullptr;
    bool (*edr_present)() = nullptr;
    // after each swap: the GL texture to draw the next frame into (copy = true: the readable one, for snapshots)
    unsigned (*edr_begin_frame)(bool copy) = nullptr;
    // before edr_screen_texture: an 8-bit screen (the picture / peak) instead of half-float; edr_set_gain: what the
    // presentation multiplies the screen by (peak on an 8-bit screen, else 1), any frame
    void (*edr_set_format)(bool rgba8) = nullptr;
    void (*edr_set_gain)(float gain) = nullptr;
    unsigned (*fg_hud_texture)() = nullptr;  // FRAME GENERATION: the texture (screen size) this frame's HUD goes to
};
void gl_set_platform(const GlPlatform& p);  // before the game creates its EGL surface

// ---- frames ----
extern std::atomic<uint64_t> g_fg_shown;  // FRAME GENERATION: images put on the screen so far (the FPS counter shows their rate)
uint64_t gl_frame_count();  // eglSwapBuffers calls so far
// the GPU-phase timers (glFinish on one frame in 600 per module: a 30-45 ms frame each) - apart from DIAGNOSTIC LOGGING since
// 2026-12-19 (owner: "I still saw dips into the 40s" - the periodic hitches were these); off: kGpuTimers in gles_host
bool gl_gpu_timers();
int gl_perf_ab();
extern int (*g_perf_pick)();  // the Mac bench's variant (platform/desktop/mac_run.mm), null in the app
// the measured auto-race (tools/perf_race.sh; owner, 2026-12-22: "auto run performance/heat diagnostics"): armed by Documents/autorace.txt only
extern void (*g_power_frame)();  // platform/ios/ios_power.mm: its meters, each swap
extern std::atomic<int> g_perf_race;        // 0 off, 1 power log only, 2 + the effects switched off in turn, 60 frames each
extern std::atomic<unsigned> g_perf_racer;  // the driver of a measured race (sumo_hash; 0: the test racer)
extern std::atomic<unsigned> g_perf_track;  // the track to race (sumo_hash; 0: the test track)
bool gl_led_strip_track();  // Burning Rangers / AfterBurner: the TAA upscale's LED-strip hold (gl_fsr em_near)  // [perfab] checker: this 600-frame block's test variant while racing (0 = normal; gles_host)
// the game camera's frustum (left, right, bottom, top, near; world, normalised, inside >= 0) and position, from the last
// view-projection the game uploaded; false before one exists (vegetation culling, overrides.cpp)
bool gl_view_frustum(float planes[5][4], float eye[3]);
// true while the game draws the PC vegetation bake's instances (overrides.cpp segment_render) - their probe lighting is
// replaced (gles_host.cpp veg_light_draw)
bool pc_vegetation_drawing();
// Called on the rendering thread after each eglSwapBuffers with the new frame count.
void gl_set_frame_hook(void (*hook)(uint64_t frame));
uint64_t gl_frame_presented();  // used by the implementations: count the frame, run the hook
// While set, the presenting thread waits inside gl_frame_presented (after eglSwapBuffers), so the game submits
// no GPU work: used while the app is in the background (platform/common/game_app.h).
void gl_set_present_paused(bool paused);

// Save the default framebuffer as a PNG just before eglSwapBuffers of `frame` (host GL only).
void gl_request_screenshot(uint64_t frame, const std::string& png_path);
std::string gl_screenshot_path(uint64_t frame);
void gl_request_thumb(uint64_t frame, const std::string& png_path);  // a small copy of that frame's final picture (HDR-safe)
std::string gl_thumb_path(uint64_t frame);  // (taken: removed)  // "" if none was requested for that frame
// Debugging: log the draws of the frame after next (HostConfig::gl_trace_dir, which must be set from the start so
// shader sources are kept) and save a screenshot of it next to the log. Any thread.
void gl_request_trace();
bool gl_lightdiag_active();
void gl_race_restart();  // the game entered its restart state (GameState_RestartRace::OnEnter)
// The next glDrawElements (this thread) is a model segment with 32-bit indices (SlModelSegment_Platform::KickDraw only knows
// 16 / 8-bit: it passes GL_UNSIGNED_BYTE and an unscaled offset - overrides.cpp kick_draw); cleared after the draw.
void gl_index32_next(bool on);
void autorace_frame();  // autorace.cpp: each swap (render thread)
void gl_model_next(uint32_t model_hash);  // the model whose segment draws next (overrides cmd_render_segment), 0 none
void gl_context_current(const void* ctx);  // after an eglMakeCurrent
bool gl_attribs_all_buffered();  // every vertex attribute switched on reads a buffer, none the CPU's memory
uint32_t gl_unit_texture(int32_t unit);  // the 2D texture bound on a unit (the active unit unchanged)
uint32_t gl_current_model();
int gl_bh_weather();  // Chilly Castle: 0 blizzard, 1 moonlight; -1 another track
int gl_season();  // Seasonal Shrines: 0 spring, 1 summer, 2 autumn
bool gl_dragon_canyon();
bool gl_ov_track();
bool gl_sb_track();  // Shibuya
void gl_moving_lamp(uint32_t node, const float* p);  // (Temple Trouble whirlpool lamps: live positions, overrides.cpp)
bool gl_gp_track(); bool gl_dv_track();  // Galactic Parade (starlightcarnival)
int gl_racer_positions(float* xyz, int max_n);
void gl_racer_pos(uint32_t racer, const float* p);  // (Galactic Parade's PC bridges: the racers' positions)
bool gl_pcb_track();  // the PC-base tracks (Shibuya, Samba Studios): the general PC-environment rules
//  // racing on Shibuya Downtown (the PC environment)  // racing on Ocean View (gles_host g_ov_track)
bool gl_sh_racer_draw();  // a kart / racer lit by Seasonal Shrines' GI volume
bool gl_kart_light();  // this draw stands beside one of the racers (a kart's own part: gl_shadows, the moving glow's tag)
bool gl_ppl_draw();  // this draw takes the per-pixel PC lighting (gles_host ppl_bind)  // racing on Dragon Canyon (gles_host g_sf_fix)
float gl_gi_enclosure_at(float x, float y, float z);
bool gl_gi_scene_model(uint32_t h);
bool gl_gi_models_known();  // the track's scene-model list is loaded (its GI volume): gl_gi_scene_model can tell track pieces from karts / racers
bool gl_sb_banner_draw();  // Shibuya: this draw is a banner / sign board (no light: gl_shadows, the gain)  // one of the track scene's own models (the GI file's MDL1 list)  // the GI volume's enclosure at a point, -1 without one ([startchk])
uint32_t gl_race_restarts();  // races restarted on the same track so far (the camera time jumped back)  // a light breakdown frame is being drawn (gles_host lightdiag_*)
bool gl_lightdiag_jitter_frozen();  // ... one of its strip-shimmer frames with the TAA jitter held (gl_ssao taa_jitter)
bool gl_lightdiag_taa_off();  // ... a frame drawn without TAA history (gl_fsr)
bool gl_lightdiag_no_lamps();  // the light breakdown's no-lamp frames (gl_ssao draw_lights skips the run-time lamp pass)
bool gl_lightdiag_bloom_off();  // ... a strip-shimmer frame without the bloom (gles_host bloom_bind)
// a thread dump requested by the runtime (a stuck load); the iOS watchdog takes it and writes hang_<time>.txt
void request_thread_dump(const char* why);
bool take_thread_dump_request(std::string* why);
// the camera's widened / original vertical FOV tangent ratio (overrides.cpp camera_update_fov; 1 = no change)
void gl_set_near_ratio(float r);
float gl_scene_near();  // the near plane the race is drawn with (camera_ground.cpp)
// the next capture also probes this point (0..1 of the game view, y down: the third finger of the capture gesture)
void gl_set_probe_point(float nx, float ny);
// a four-finger tap (owner, 2026-11-07): the LOOK setting changed last (Kart sun light until then) steps to its next value,
// wraps round, is stored and shown on screen (runtime/settings_screen.cpp). Any thread.
// a tap on the FPS counter (owner, 2026-12-18: "make tapping the fps counter change the light debug instead of 4 finger tap"): LIGHT DEBUG
// steps to its next value, wraps round, is stored and shown on screen. Any thread.
void light_debug_cycle();
// a long press on the FPS counter: QUICK RACE AI on / off, live (the player's racer to the AI or back - autorace.cpp)
void quick_race_ai_toggle();
// whether a touch (0..1 of the game view, y down) lands on the FPS counter as last drawn (with a margin for a finger)
bool gl_fps_counter_hit(float nx, float ny);
float gl_pc_lamp_unit();
float gl_track_lamp_gain();  // the track's lamp strength (TRACK_TONE 3rd value)  // a PC lamp's intensity in our linear units (gles_host)
// the steering finger (a touch that began on the left half; 0..1 of the game view, y down), for the button opacity
void gl_set_steer_touch(float nx, float ny, bool on);
bool gl_steer_touch_active();
// Starlight Carnival / NiGHTS (lamp bypass without the bake's local light): the lamps as before the 2026-11-16 roll-offs
bool gl_lamps_unrolled();
void gl_race_started();                 // the race's GO (Shinobi's seasons reset)
void gl_lap_completed();                // the player finished a lap (Shinobi's seasons: lap 2 summer, lap 3 autumn)
bool gl_track_sky(float rgb[3]);   // the track's sky (ambient) light from its sun-lighting data; false on tracks without one
bool gl_season_sun_dir(float dir[3]);   // in: the game's sun; out: the season's (true when a season overrides it)  // a finger on the steering pad (touch controls; false with a gamepad connected)
void gl_set_gamepad_connected(bool on);
bool gl_gamepad_connected();
int gl_play_state();  // 0 the player drives, 1 no track loaded (menus), 2 a track loaded but not driving (intro, results), 3 paused; any thread
bool gl_player_flying();  // the player steered a plane within the last 10 frames (overrides.cpp flight_stick)
// Rumble (overrides.cpp: the game's rumble events for the player, kPlay_/kStop_Rumble_*): event index 0-14 in the game's
// order (Play L1, Stop L1, Play L1 FallOff, Stop L1 FallOff, ... L2, L3, Short Sml / Med / Lrg), -1 = stop all. Drained by
// the platform (iOS: ios_input.mm, controller haptics or the phone's Taptic Engine).
void gl_push_rumble(int event);
// Rumble mix (gles_host.cpp; owner, 2026-11-28: rumble "tied to acceleration, hitting boosts, getting hit"): layers -
// the game's events (gl_push_rumble), pulses (boosts, hits: overrides.cpp) and the engine hum - mixed to one intensity /
// sharpness the platform plays on one looping haptic player (ios_input.mm).
void gl_rumble_pulse(float amp, float hold_s, float fade_s, float sharp, int tag);  // tag 1 = a game level (its Stop ends it)
void gl_rumble_clear(int tag);                                                       // -1 = all
void gl_rumble_engine(float amp);                                                    // the hum; 0 when not refreshed for 0.25 s
bool gl_rumble_mix(float* amp, float* sharp, bool* engine_part);                     // false = silent  // a controller connected: the touch buttons hidden in races (hud_update)
void gl_flight_sample(uint64_t frame, float speed, float air, uint32_t type);  // the [fly] checker (vehicle_check, plane form)
void gl_note_player_driving();
bool gl_game_camera(float out[3]);
bool gl_game_time(float* t);  // the latest gCameraPositionTime.w (the game clock)  // the latest gCameraPositionTime the game uploaded (gles_host.cpp)  // BehaviourHuman::UpdateControls ran (overrides.cpp)

// Host anisotropic filtering for every mipmapped texture (host GL only): 0/1 = off (the game's own setting),
// 2..16 = level. Applied to existing textures at the next eglSwapBuffers. Starts at HostConfig::aniso_force.
void gl_set_aniso(int level);

// The track's Vita tone map (data/hd/saartplus/tonemap/<folder>.bin from the add-on, tools/saartplus_build.py
// track_tonemap_file): the final pass uses its filmic curve instead of the game's Reinhard curve; none = the game's.
void gl_tonemap_set_track(const char* folder);
void gl_loading_screen_frame();                // the loading screen is up (this frame)
bool gl_loading_picture(const char* folder);  // its track picture (data/hd/saartplus/loading/<folder>.bin)
int gl_aniso();

// Host SSAO (gl_ssao.h, host GL only): 0 = off, 1 = on, 2 = show the AO term only (debug). Takes effect at the
// next frame. Starts at HostConfig::ssao.
void gl_set_ssao(int mode);
int gl_ssao();

}  // namespace guest
