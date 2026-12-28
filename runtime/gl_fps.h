// Host-side frame-rate counter for the host GL (gles_host.cpp): "60 FPS" in the top-right corner of the default
// framebuffer, drawn just before each eglSwapBuffers, invisible to the game. Enabled by HostConfig::show_fps.
// Text comes from a built-in 5x7 pixel font (no platform font code), white on a translucent dark box, updated
// twice a second. All GL state it touches is saved and restored; it uses its own VAO.
#pragma once

#include <string>

namespace guest {
namespace fps {

void init(void* (*get_proc)(const char*));  // with the platform's EGL/GL lookup
void frame_end();                           // render thread, before the host swap
void show_message(const std::string& text, float seconds);  // in place of the counter for a while (any thread)
// The controller's cursor (pad_cursor.cpp; any thread): x, y 0..1 of the picture, y down; state 0 hidden, 1 shown, 2 pressed
void set_cursor(float x, float y, int state);
void cursor_frame_end();                    // render thread, before the host swap
void set_thermal(int level);                // the phone's heat level (0 nominal .. 3 critical; any thread)
// How far our effects cut back for heat (HostConfig::heat_response; any thread): 0 none, 1 at fair (far shadow map every
// other frame, fewer out-of-view shadow casters), 2 at serious and above (also no ambient occlusion).
int heat_step();

}  // namespace fps
}  // namespace guest
