// AMD FidelityFX Super Resolution 1 for the host GL (gles_host.cpp), HostConfig::fsr (owner, 2026-11-03). With a render scale
// below 100% the game's final pass (tone map, grading, radial blur) stretched the 3D image over the screen with bilinear
// filtering. With FSR that pass draws into a texture of the scene's size, and EASU (edge-adaptive upscale) then RCAS
// (sharpening) put it on the screen; the HUD draws over that as before, at the screen's own resolution.
// FXAA ahead of them at the scene's size whenever FSR runs (removed 2026-11-10, back 2026-11-11). (MetalFX removed, owner 2026-11-12.)
#pragma once

#include <cstdint>

namespace guest {
namespace fsr {

void init(void* (*get_proc)(const char*));  // with the platform's EGL/GL lookup
// Around the final pass's draw call. begin: redirects it when it targets the screen and the scene is smaller than the viewport
// (scene size as ssao::scene_size); end: upscales to the screen, restoring all GL state, or does nothing if begin did not.
void begin(int32_t scene_w, int32_t scene_h);
void end();

// HDR display (HostConfig::edr_peak): live once the screen surface is half-float extended sRGB (gles_host eglCreateWindowSurface).
void set_edr(bool live);
// HDR display: the screen holds the picture x k (1 / peak when it is 8-bit, 1 when half-float); every frame
void set_screen_scale(float k);
// at the final pass, after begin(): what it multiplies its output by - 1 straight to the screen, 1 / peak into the FSR
// targets (the last FSR pass x peak)
float final_pass_scale();

// METALFX (ANTI-ALIASING 6; owner, 2026-12-22): Apple's temporal upscaler in TAA UPSCALE's place, from the platform (ios_metalfx.mm).
struct External {
    // textures shared with GL: the picture (in size, 8-bit), motion + depth (in size, half-float: prev - now in uv; b: 1 - depth, a: 1 - the last frame's depth), the result (out size)
    bool (*targets)(int in_w, int in_h, int out_w, int out_h, uint32_t* gl_color, uint32_t* gl_aux, uint32_t* gl_out);
    bool (*run)(float jit_x, float jit_y, bool reset);  // jitter in input pixels: the picture's content moved by +jit
};
void set_external(const External* e);

// FRAME GENERATION (HostConfig::frame_gen; owner, 2026-12-23; platform/ios/ios_framegen.mm): the 3D picture (TAA, the scene's size) into the platform's
// texture instead of the screen, with motion + depth packed as METALFX's.
struct FrameInfo {
    bool reset = false;  // a cut: no images between this one and the last
    float fov_deg = 60.0f, aspect = 1.5f, near_z = 0.1f, far_z = 1000.0f, dt = 1.0f / 40.0f;
};
struct FrameGen {
    bool (*targets)(int w, int h, uint32_t* gl_color, uint32_t* gl_aux);  // this frame's (they change from frame to frame)
    void (*ready)(const FrameInfo& info);                                 // both drawn
};
void set_framegen(const FrameGen* f);
void framegen_frame(bool allowed);  // each swap: may the next frame go that way (a race, nothing read back from the screen)
bool framegen_drew();               // after end(): it did - the HUD belongs in its own texture

}  // namespace fsr
}  // namespace guest
