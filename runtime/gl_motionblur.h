// Host-side speed blur for the host GL (gles_host.cpp), HostConfig::motion_blur.
//
// The game computes motion-blur parameters for the console renderer (CameraManager::UpdatePostProcessNodes, from
// RacerEffects::GetMotionBlurParams, during boosts) but the Android build never draws them. This is our own pass,
// at the end of the opaque 3D pass (gl_ssao.cpp's apply point, after SSAO and the shadow mask): a peripheral blur.
// The centre band of the screen stays sharp (and is not drawn at all); towards the left and right edges the scene is
// streaked outward from the focus point (6 taps at quarter resolution, only the two side strips), with a strength from the camera's speed (eased in and out). Pixels whose
// alpha is 0 (karts, characters, props; marked by gl_shadows.cpp) stay sharp and are not smeared into their
// surroundings. Camera cuts reset it.
//
// (The first version reprojected every pixel with the previous frame's camera: it blurred mostly the road behind the
// kart, made thin plank geometry alias into stripes (Dragon Canyon bridge), and smeared flying boost rings close to
// the camera until they vanished.)
#pragma once

#include <cstdint>

namespace guest {
namespace motionblur {

void init(void* (*get_proc)(const char*));  // with the platform's EGL/GL lookup

// Hooks from the game's GL calls (render thread): the scene's dmr_BufferFlip uniform.
void program_linked(uint32_t prog);
void use_program(uint32_t prog);
void uniform4fv(int32_t loc, int32_t count, const float* v);

// Called by gl_ssao.cpp at the end of the opaque 3D pass: scene framebuffer, its depth texture and size, the frame's
// gViewProjection as uploaded.
void apply(uint32_t scene_fb, uint32_t depth_tex, int32_t w, int32_t h, const float* view_proj);

}  // namespace motionblur
}  // namespace guest
