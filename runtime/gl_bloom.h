// Host-side bloom for the host GL (gles_host.cpp), HostConfig::bloom. Shown as BLOOM in the settings ("Glow"
// until 2026-10-22; the stored setting key is still `glow`).
//
// The game's own bloom (SlSceneTonalBloomColourGradingTask, Vita bloom shaders) is created on Android but only runs
// with GL_NV_shader_framebuffer_fetch (bit 22 of SlRenderer_Platform::ms_ExtInfo), which ANGLE does not offer (no
// framebuffer fetch at all). This is our own pass, run by gl_ssao.cpp after its effects and the motion blur, before
// the transparent effects and the HUD:
//   - bright pass at quarter resolution from the game's scene colour texture: pixels of emissive materials (alpha =
//     the emissive tag 3/255 written by gl_shadows.cpp's shader patch: lamps, crystals, signs) at full weight, plus
//     a weak glow on the brightest highlights of everything else. The unlit (emissive) material is also used for
//     the sky and distant backdrop scenery, which glow too (owner: liked, kept);
//   - two separable Gaussian blur iterations (a wide, soft halo);
//   - added over the scene (blend ONE, ONE; the scene's alpha kept).
#pragma once

#include <cstdint>
#include <cstdint>
#include <vector>

namespace guest {
namespace bloom {

void init(void* (*get_proc)(const char*));
void apply(uint32_t scene_fb, int32_t w, int32_t h);  // the old pre-curve glow (unused since 2026-10-31)
// The PC build's bloom (2026-10-31): from the finished HDR scene (scene_fb's colour texture, w x h), a quarter-resolution
// soft-knee bright pass (a: scene scale, gamma, exposure as the final pass's curve takes the frame; b: threshold,
// offset) blurred twice; returns its texture (0 = none). The final pass adds it after the curve (gles_host.cpp).
// All GL state it touches is restored.
uint32_t make(uint32_t scene_fb, int32_t w, int32_t h, const float a[4], const float b[4], bool flare_only);  // (flare_only: BLOOM OFF)
void prewarm();  // compile the bloom's shaders now (render thread; during a loading screen)
// The scene so far (scene_fb's colour texture) copied into a texture of our own, for refracting glass; GL state restored.
uint32_t grab(uint32_t scene_fb, int32_t w, int32_t h);
uint32_t grab_framebuffer();
// The item capsules' light pillars (Afterburner): their bodies' tag 4 / 255 drawn up and down as a column in the emissive glow
// (the first version, build 204500 - owner, 2026-12-08: "revert back to the first attempt they looked good"; the per-capsule columns of
// 000105 glowed white, through objects and too wide)
void set_pillars(bool on);
// this frame's item capsules (world x y z each, up to 24): drawn pillars of light, depth-tested (Burning Rangers)
void set_capsules(const float* xyz, int n);
void set_exposure(uint32_t tex);  // the 1x1 live exposure the PC's bright pass multiplies the scene by; 0 = the fixed bias alone
// The track's lens flare (data/hd/saartplus/flare/<folder>.bin 'FLR1', tools/saartplus_build.py flare_file; empty = none), drawn into the
// HDR scene before the bright pass (any thread; the texture is made on the render thread)
void flare_set(const std::vector<uint8_t>& data);
void flare_tint(float r, float g, float b);
uint32_t grab_next_texture();  // the texture the next grab() writes (0 before the first)  // its framebuffer (the capture trace reads the copy back)

}  // namespace bloom
}  // namespace guest
