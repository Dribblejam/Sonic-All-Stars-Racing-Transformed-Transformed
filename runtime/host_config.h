// Host-side settings shared by the import layer and the platform front end. Set before
// GuestProcess::start(); read-only afterwards (except `settings`, edited by the in-game settings screen).
#pragma once

#include <cstdint>
#include <string>

namespace guest {

struct HostConfig {  // defaults = the owner's Diagnostics choices of 2026-10-28
    std::string original_dir = "original";  // owner's files (read-only): game.apk, obb/
    std::string warm_seed;  // the shader warm-up list shipped with the app (tools/warm_seed.py); none: only what this device noted itself
    std::string run_dir = "build/run";      // writable root for the guest's own files (saves, caches)
    std::string obb_file;                   // host OBB; empty = first *.obb in original_dir/obb
    std::string addon_file;                 // SAART+: zip merged into the OBB view (runtime/obb_overlay.cpp); empty = none
    std::string package = "com.sega.sonic.transformed";
    int width = 1280, height = 720;  // native window size reported to the game
    enum class Gl { kNull, kHost } gl = Gl::kNull;  // gles_null.cpp or gles_host.cpp (see gl_bridge.h)
    // Rendering quality decided by the game's MakeHWDecisions (runtime/overrides.cpp); "game" = untouched
    int gpu_profile = -1;      // 0..4, -1 = the game's choice (an unknown GPU is 1)
    float render_scale = 0;    // 3D render scale, 0 = the game's choice (<= 1280 px wide)
    float render_mp_cap = 1.45f;  // render pixels cap, megapixels (0 off): the scale lowered to stay under it (MAX RENDER RES)
    int aniso = 0;             // anisotropic filtering cap, 0 = the game's choice (off for profiles 0-1)
    int aniso_force = 0;       // host: apply this anisotropy to every mipmapped texture (0 = off)
    bool ui_fit = false;       // fit the 1024x768 UI canvas to the screen width (no side chop on 4:3)
    int safe_left = 0, safe_right = 0;  // safe-area insets in pixels (notches): HUD edge anchors stay inside
    // host SSAO (runtime/gl_ssao.cpp): 0 off, 1 on, 2 AO term only; strength 0..1; radius in world units
    // (a kart is about 4 long); scale 1 = full-resolution AO, 2 = half
    int ssao = 0;
    float ssao_strength = 1.0f, ssao_radius = 4.0f, ssao_power = 1.0f;
    // the AO before Dragon Canyon (approved 2026-12-09): every track but Dragon Canyon, which takes ssao_strength / ssao_radius (the AO page)
    float ssao_strength_base = 0.75f, ssao_radius_base = 4.0f;  // power: contrast curve on the AO term (2 -> 1 with the 2026-10-28 obscurance estimate)
    int ssao_scale = 1;
    int ssao_samples = 8;
    // the PC build's SSAO (gl_ssao.cpp AO_PC: 8 sphere samples, no normals) and its tinted darkening (Diagnostics)
    bool ssao_pc = true;
    float ssao_tint[3] = {0.22f, 0.19f, 0.17f};  // a warm dark (the PC's tint is set by its code: not recoverable)  // AO hemisphere samples per pixel (4-32); 8 since the optimization pass (was 16)
    // HDR display (EDR; owner, 2026-11-11: "hdr pop" on boost trails): the screen surface half-float in extended sRGB, so
    // the picture as before stays in 0..1 and light added by additive effects (trails, flames, glows) may go above white,
    // up to this encoded peak (1.3 / 1.6 / 2.0); 0 = off (an 8-bit surface as before). Restart to switch on or off.
    float edr_peak = 0.0f;
    // the HDR switch's two levels when on (owner, 2026-11-16: back in the menu as percentages): the peak (encoded, 1.15 =
    // 115 %; restart) and the scene lift (0.3 = 30 %; live) - edr_peak / edr_scene take them at launch, the lift also live
    float hdr_peak_pick = 1.15f, hdr_lift_pick = 0.3f;
    bool edr_glows = true;
    // HDR display: the dark end (owner, 2026-11-12, "how dark dark areas can get"): 0 off; >= 1 the contrast (tone_contrast,
    // 92%) only above mid grey, so blacks reach 0; above 1 also a toe, the shadows x (2 x max channel)^(value - 1) below mid grey
    float edr_shadow = 0.0f;
    // FPS (owner, 2026-11-12): races run at 30, 40 or 60 frames a second, each image held 1 / race_fps (ios_edr.mm, even on
    // ProMotion's 120 Hz); menus stay at 60. Race physics one step a frame: 1/30, 1/40, 1/60 s (overrides.cpp
    // physics_time_step; 2026-11-14: 2-3 steps a frame lost flight steering). Applies from the next race.
    float race_fps = 60.0f;
    // ANTI-ALIASING (owner, 2026-11-16; FXAA was tied to FSR): 0 off, 1 FXAA (gl_fsr.cpp, with or without FSR), 2 / 3 MSAA 2x /
    // 4x (gl_ssao.cpp: multisampled renderbuffers resolved into the scene; read when it is made), 4 TAA (gl_ssao.cpp taa_resolve:
    // sub-pixel camera jitter (gles_host glUniformMatrix4fv) + history blended through depth reprojection; owner 2026-11-16)
    float aa_mode = 5.0f;
    bool aa_fxaa_fallback = false;  // runtime: MSAA chosen but unavailable (gl_ssao logs why) - FXAA instead
    // LIGHT DEBUG (owner, 2026-11-13: "implement problem specific diagnostic tools"): 0 off; 1 no run-time light pass
    // (gl_ssao); 2 no PC lamps (track and object shaders); 3 no real-time shadows; 4 no lighting zones. Live; the 4-finger
    // tap cycles it in a race once it is the setting changed last.
    // START LAP (test, Diagnostics; not reloaded at launch): the race begins on this lap (overrides.cpp trigger_phantom_update). The default is
    // the lap being worked on (owner, 2026-12-12: "set the toggle to the needed lap by default when we are working on a certain lap"):
    // (scrapped 2026-12-12 - owner: "it started respawning me in the same spot over and over. scrap this idea ill just race normally": 1, and
    // no settings row; the hooks do nothing at 1)
    float start_lap = 1.0f;
    float light_debug = 0.0f;  // 30 / 40 / 60 (a choice row on the in-game screen)
    bool racing_now = false;  // runtime: a track is loaded (gles_host, each swap) - race_fps paces races only
    // HDR display: the scene's own brightest parts (sunlit walls, sky, bright water) expanded above white by up to this
    // much (encoded), the HUD left at white (owner, 2026-11-11: "the rest of the game looks too dim next to the highlights")
    float edr_scene = 0.15f;  // (owner's pick, 2026-11-12: Low; HDR DISPLAY Very Low 1.15)
    bool ssao_timing = false;  // log the passes' GPU time (glFinish around them; debugging only)
    // heat test switches (owner, 2026-11-11; LOOK 7): AO / shadow mask at quarter resolution (read at launch); far-cascade
    // casters that are objects, beyond shadow_trim_dist from the camera, left out
    bool ao_quarter = false, shadow_far_trim = false;
    bool shadow_cache = true;
    bool frame_gen = false;   // FRAME GENERATION (owner, 2026-12-23): 40 drawn frames shown as 120, its own resolution and AA (ios_app.mm); from the next start
    bool slope_share = true;  // SHADOW SLOPE (test switch, owner 2026-12-14): the composite's sun share from the depth slope on the PC GI world (off: 0.7)
    bool quick_race_ai = false; // QUICK RACE AI: the player's racer driven by the AI in Quick Races (owner, 2026-12-13; autorace.cpp)
    bool shadow_depth16 = true;  // QUALITY: 16-BIT SHADOWS (restart) - the shadow maps' depth precision (gl_shadows g_depth_type)  // QUALITY: SHADOW CACHE - static shadows drawn only when a cascade box jumps (gl_shadows; owner, 2026-11-16)
    float shadow_trim_dist = 120.0f;
    // host sun shadows (runtime/gl_shadows.cpp, prototype): 0 off, 1 on, 2 shadow mask only (debug); strength 0..1,
    // range = half-size of the shadow box in world units (a kart is ~4 long), dir = sun direction (from the sun, Y up)
    int shadows = 0;
    // SHADOWS OFF (owner, 2026-12-27: "it completely breaks the look of tracks further than shadows just being missing"): the run-time sun, ambient and lamps
    // stay, no shadow maps are drawn, the game's own blob shadows show under the karts, KART SUN LIGHT does nothing. With shadows 0
    bool sun_only = false;
    float shadow_strength = 0.70f, shadow_range = 60.0f;  // 0.55 -> 0.70 (owner, 2026-10-25) -> 0.40 with the Vita tone curve (owner, 2026-10-27: "very close")
    // Distance haze (gl_ssao.cpp draw_haze): the PC's light-scattering pass, which mobile never runs; its values are not in the
    // data, so tuned by eye (owner's PC / port videos, 2026-11-07: the port 'flat', the PC's distance fading to a pale blue)
    bool normal_maps = true;         // track surfaces' normal maps lit by the run-time sun (gles_host.cpp normal_map_update; LOOK 6)
    float normal_strength = 1.0f;
    bool normal_flip = false;
    bool normal_view = false;
    float shadow_quality = 2.0f;     // SHADOWS: 1 low, 2 medium, 3 high (1536 / 1024), 4 very high (2048 / 1536; iPad) - gl_shadows shadow_sizes (before 2026-12-22: 3072 / 2048); one lower when warm (LOOK 6)        // test: track surfaces show their (bent) normal as colour        // the green channel's sign (normal-map conventions differ)
    float button_alpha = 0.3f;       // touch buttons' opacity in races, 1 = unchanged (gles_host.cpp hud_update; GRAPHICS page)
    float sdr_brightness = 1.0f;     // BRIGHTNESS: the finished race picture with HDR off, x this in the darks, white kept (gles_host edr_final_upload)
    float foliage = 1.0f;            // FOLIAGE: 1 HIGH, 0 LOW (small, distant plants of the PC vegetation bake not drawn; overrides.cpp foliage_low)
    float kart_sun = 0.5f;           // sun direction in racers' / karts' probe light, 0 = off (gles_host.cpp; LOOK 4)
    bool contact_shade = true;       // gl_ssao.cpp draw_contact: soft shade under karts (owner 2026-11-07: 'pasted on')
    float contact_strength = 0.9f;   // darkest it gets (LOOK 4)
    bool haze = true;
    float haze_strength = 3.0f;  // x the density (Diagnostics; owner 2026-11-10: 300% default)
    float haze_level = 0.5f;     // haze colour brightness, scene units (Diagnostics)
    float expert_speed = 1.25f; // EXPERT SPEED page: the cars' speed multiplier on Expert (the game's: 1.1; boats and planes by the same step; overrides.cpp class_speeds)
    float haze_amount = 0.4f;    // HAZE page: x the haze's cap, sky band included (owner, 2026-11-18: "still too strong"; 2026-11-19: LIGHT the default)
    float shade_tint = 1.0f;     // sky light colour in shadows, 0 = grey as before (Diagnostics; PC's shade blue-grey, 2026-11-07)
    float shadow_ambient = 0.55f;  // ambient left in a cast shadow, ambient + sun tracks (Diagnostics; owner's video: shadows 2-3x darker, 2026-11-04)
    float shadow_near = 45.0f;  // radius of the sharp (near) shadow cascade, world units (16 before 2026-10-27)
    float shadow_reach = 12.0f;  // casters further above the receiver (world units along the sun) are ignored: interiors (gl_ssao.cpp)
    float light_gain = 2.0f;
    // diagnostics (Settings app, "Diagnostics"; owner, 2026-10-26: whole road pieces / characters glowing): each
    // switches one recent rendering change off for A/B tests on device
    bool pvs_sector_culling = true;   // the models' PVS sector tests (overrides.cpp no_sector_visibility): on (the game's
                                      // behaviour); the "culled road" theory was wrong (it was the sun highlight)
    // the sun highlight on lightmapped track surfaces: per pixel only (gles_host.cpp patch_specular_fs, exponent =
    // the material's, 20 when it has none); the game's per-vertex one laid a glossy white finish over whole road
    // pieces (Shibuya, Afterburner; owner 2026-10-26) and is never drawn. Off = no highlight at all.
    bool dbg_track_specular = true;
    bool dbg_glint = true;          // per-pixel sun specular on track surfaces (gles_host.cpp patch_specular_*)
    bool dbg_vertex_alpha = true;   // vertex-colour alpha on the shader output (patch_vertex_alpha_fs)
    bool dbg_live_lights = true;    // run-time point / spot lights (gl_ssao.cpp draw_lights)
    bool dbg_vita_tonemap = true;   // the Vita filmic tone map (gl_tonemap_set_track)
    bool auto_exposure = false;  // Vita-style auto exposure (gl_ssao.cpp update_exposure): off - it swung the screen
                                 // brighter / darker and settled darker than the approved fixed bias (owner, 2026-10-26)
    // per-pixel sun highlight strength (gles_host.cpp patch_specular_fs; owner 2026-10-27: cactus hat, Sonic still
    // too strong at 1.0 - the owner picks in Settings)
    float highlight_strength = 0.25f;
    bool dbg_water13 = true;
    bool hud_park_cull = true;
    float point_light_gain = 8.0f;  // the PC point lights (boost pads, cave tints) x this on top of the sun calibration (Diagnostics):
                                    // our ambient is the Vita bake's, ~50x the PC's relative to the sun, so at 1x they vanish in it
    bool sun_lit = true;  // run-time sun lighting instead of the lightmap on the tracks with data/hd/saartplus/sunlit/ (gles_host.cpp; Diagnostics)
    // the console's blue shift (SeToneMappingInstanceNode Blue_shift_scale / _offset, defaults 3.5 / 0.244 in
    // BloomWithToneMapParameters): dark adapted scenes desaturate toward blue (gles_host.cpp; Diagnostics)
    bool blue_shift = true;
    bool fsr = true;  // FSR 1 upscale of the 3D image at render scales below 100% (gl_fsr.cpp; Diagnostics)
    bool pc_water = true;  // the PC build's water where the add-on has its data (gl_pcwater.cpp; Diagnostics)
    float fsr_sharpness = 1.0f;  // its RCAS sharpening: 0 = none, 1 = strongest
    bool heat_response = true;  // our effects cut back as the phone heats (gl_fps.cpp heat_step; Diagnostics)
    bool colour_grading = true;  // the PC build's per-track colour-grading table in the final pass (gles_host.cpp; Diagnostics)
    bool bridge_reveal = true;  // Starlight Carnival's light bridges build out ahead of the leader (gles_host.cpp; Diagnostics)
    float bridge_reveal_dist = 55.0f;  // world units around the camera (70 -> 40 -> 55, owner 2026-10-28)
    int water_flow_rot = 0;
    float water_sparkle = 0.5f;
    float wave_size = 3.0f, wave_strength = 2.0f;  // owner's picks 2026-10-27 with the swells
    float water_waves = 2.0f;   // PC water swells (200 %: owner, 2026-11-17): four long wave trains tilting the surface normal, x this (0 = off; WAVE SWELLS)
    float water_swells = 1.0f;  // second, larger ripple-map read added to the water13 normal x this (0 = off)  // water13 ripple size (texture repeat / k) and strength (Diagnostics)  // water13 sparkle A and B x this: same threshold, softer glints (Diagnostics)  // water13 scroll velocity turned 90 degrees: 1 one way, -1 the other (Diagnostics)
    float paint_reflect = 2.0f;
    float fov_scale = 1.1f;  // camera field of view x this (overrides.cpp camera_update_fov)  // car paint reflection (gReflectionFactor.x of gGradient programs) x this
    float object_light = 0.8f;
    float menu_light = 1.5f, menu_shine = 6.0f;  // owner 2026-10-28: light 150% looked good, more shine wanted  // character select: probe light x, racers' highlight strength x  // probe (SH) light on objects and racers in races, x this (gles_host.cpp g_sh_locs)  // draw the Vita water13 surfaces (Diagnostics; off = skipped)
    // Vita tone curve shape, fitted to the owner's Vita shots of Samba Studios (2026-10-27: our image "dark / crunchy",
    // objects blown out; Vita p5 / p95 luminance 0.16 / 0.94 vs ours 0.02 / 1.00): lifted blacks, a ceiling below
    // white, a softer shoulder (white 20 instead of the node's 11.2); with them the fitted exposure bias is 2.0
    // ... the fitted shape (lift 0.12, ceiling 0.95, white 20, bias 2.0) looked washed out, "like log footage" (owner,
    // 2026-10-27): reverted to the earlier curve (no lift, ceiling 1, the node's white point, bias 1.3)
    float tonemap_lift = 0.0f, tonemap_top = 1.0f, tonemap_white = 0.0f;
    float tonemap_bias = 1.3f;
    float tone_saturation = 1.1f;   // final picture saturation, 1 = unchanged (Diagnostics; PC less saturated, 2026-11-07)
    float tone_contrast = 0.92f;    // final picture contrast about mid grey, 1 = unchanged (Diagnostics)
    float tonemap_vibrance = 0.0f;  // Vita tone curve vibrance (0 = none; dull colours boosted most, skin tones spared)  // Vita filmic tone map exposure bias (gles_host.cpp saart_filmic): 2.0 (Hable's) was
                                // "a little over exposed" on Dragon Canyon and Seaside Hill (owner, 2026-10-26)  // run-time lights (gl_ssao.cpp kFsLights): scene x (1 + gain x light)
    float shadow_soft_mul = 1.6f;  // QUALITY: SHADOW SOFTNESS - x shadow_softness (owner, 2026-11-18: per-pixel edges too sharp)
    float shadow_softness = 2.5f;  // near cascade PCF tap spacing in shadow-map texels (3x3 taps; ~64 texels per unit)
    float shadow_dir[3] = {0.55f, -0.75f, 0.4f};  // fallback when the track has no sun light
    bool shadow_dir_from_game = true;  // use the track's sun (the light the game hands SeShadowManager)
    // baked sun shadows in the lightmaps (needs framebuffer fetch, runtime/gl_shadows.cpp combine()): lightmap sample
    // of full sun, unused, lowest baked level divided out (max brightening 1/x), replace amount (1 = real-time shadows
    // replace the baked ones in sunlit areas, 0 = only no double darkening); [0] = 0 turns this off
    // replace 0 since 2026-10-23: lightmapped surfaces keep their baked shadows and only take shadows of casters drawn
    // without a lightmap (gl_shadows.cpp); dividing the baked ones out inside the shadow range left a visible edge.
    float shadow_baked[4] = {0.85f, 0.0f, 0.5f, 0.0f};  // full sun 0.85: measured on Dragon Canyon (sunlit p50 0.77, p90 0.91)
    // host camera motion blur (runtime/gl_motionblur.cpp): 0 off, 1 low, 2 high
    int motion_blur = 0;
    // host glow (bloom, runtime/gl_bloom.cpp): 0 off, 1 on
    int bloom = 0;
    bool bloom_pc = false;  // the in-game PC BLOOM row (LOOK 8): saved, applied as bloom at the next launch
    float radial_blur_reach = 1.0f;  // how far out its taps go, x the PC's (Diagnostics 'Radial blur strength'; owner 2026-11-01: stronger)
    bool pc_falloff = false;  // PC lamps: full strength out to their falloff start (SUN3 'STA1'), as the PC's light pass (LIGHTING; owner A/B, 2026-11-14)
    bool radial_blur = true;  // the PC build's radial blur at speed (gles_host.cpp saart_filmic, radial_update; Diagnostics)
    float bloom_strength = 0.5f;
    bool bloom_soft = false;  // the PC bloom added into the headroom left instead of on top (Diagnostics 'Bloom blend')  // the PC bloom (gles_host.cpp bloom_upload) x this, on top of the track's Bloom_Scale
    // HDR prototype (runtime/gles_host.cpp): the 3D scene renders into a half-float target (the game's own tone map
    // then sees values above 2 instead of clipped ones); 0 off, 1 on
    int hdr = 0;
    bool show_fps = false;     // host frame-rate counter, top right (runtime/gl_fps.cpp)
    bool rumble = true;        // RUMBLE: phone / controller haptics (owner, 2026-12-28: a switch, "it costs battery"); off: no haptic engine at all (ios_input.mm)
    bool exact_clock = false;  // game frame time without the whole-millisecond truncation (runtime/overrides.cpp)
    float physics_hz = 0;      // race physics step rate; 0 = the game's 30 Hz (runtime/overrides.cpp)
    float fruit_machine_min = 0;  // race loading screen minimum time in s; 0 = the game's 20 s (runtime/overrides.cpp)
    bool stunt_swipe_fix = false;  // one stunt per swipe on high-density screens (runtime/overrides.cpp)
    bool guest_space_small = false;  // 2 GiB guest reservation even where 4 GiB is available (tests the iOS fallback)
    bool vsync = false;     // host GL: swap interval 1; default 0 (the front end paces frames itself)
    bool gl_check = false;   // host GL: glGetError after every call, log failures
    std::string dump_textures;  // host GL: write uploaded textures as PNG into this directory
    std::string gl_trace_dir;   // host GL: write shader sources here, and a draw-call log of gl_trace_frame
    uint64_t gl_trace_frame = 0;
    std::string audio_dump;  // record the game's audio output to this WAV file
    bool gamepad = true;     // report a gamepad to the game (keyboard or XInput controller drives it)
    bool trace_jni = false;          // log every JNI call
    bool trace_files = false;        // log every file open
    // In-game "EXTRA OPTIONS" screen (runtime/settings_screen.cpp): the launch-time settings as the platform read them,
    // edited there and stored at once through save_value (applied at the next launch). Settings cleanup (owner,
    // 2026-11-12): shadows and AO one choice each, original quality / smooth race motion / fast race loading removed
    // (the last two always on). save_value == nullptr: no screen (the Options menu keeps its Social Options button).
    struct PortSettings {
        bool tablet = false;         // iPad: SHADOWS VERY HIGH offered
        float shadow_level = 2.0f;  // 0 off, 1 low, 2 medium, 3 high, 4 very high (HostConfig::shadows + shadow_quality)
        float ao_level = 1.0f;      // 0 off, 1 on (HostConfig::ssao)
        float render_scale = 0.7f;  // 20% .. 100%
        bool hdr = true;            // HDR: the half-float scene and the HDR display, together
        bool full_width = false;    // ULTRAWIDE
    } settings;
    // one value under its Settings-app key (bool or number), stored at once
    void (*save_value)(const char* key, double v, bool is_bool) = nullptr;
};

HostConfig& host_config();

}  // namespace guest
