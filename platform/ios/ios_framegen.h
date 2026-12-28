// FRAME GENERATION (HostConfig::frame_gen), the Metal side: see ios_framegen.mm. Everything here on the render thread.
#pragma once
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>

namespace ios {
unsigned edr_share_gl(id<MTLTexture> t);  // ios_edr.mm: a Metal texture as a GL one (0 = refused)
void fg_prepare(id<MTLDevice> dev, CAMetalLayer* layer, int screen_w, int screen_h);  // once, with the screen texture: shaders, the display thread
void fg_new_frame();                       // the frame's first use of the screen: nothing of it is ready yet
bool fg_ready();                           // this frame's 3D picture went to our own texture (gl_fsr) - present through here
void fg_encode(id<MTLCommandBuffer> cb, float gain);  // the two in-between images, after GL's work
void fg_wait();                            // after the commit: holds the game to one set of images ahead
void fg_drain();                           // before a frame shown the usual way: ours all shown first
unsigned fg_hud_texture();                 // where this frame's HUD goes (screen size)
}  // namespace ios
