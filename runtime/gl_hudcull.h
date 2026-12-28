// Race HUD: hide panels parked off the screen (gles_host.cpp, with the safe-area clip).
//
// The HUD is laid out for 16:9. Some panels wait just past a 16:9 edge (or above the top) until they slide in: the
// drift/score panel, the position-change arrow. On wider screens those spots are partly on the screen. For a race-HUD
// draw (blended, default framebuffer) whose vertex positions are client arrays, the positions are transformed as the
// HUD shader does (gWorld rows, gViewProjection, dmr_BufferFlip); a draw whose bounding-box centre is off the viewport
// is skipped, and in other draws the quads whose centre is off the viewport are left out. Draws or quads that fall
// inside a panel skipped this frame (its text, drawn after it) go too. Panels then appear once they are half on the
// screen. Draws from buffer objects or other formats are left alone.
#pragma once

#include <cstdint>
#include <vector>

namespace guest {
namespace hudcull {

void init(void* (*get_proc)(const char*));

// Hooks from the game's GL calls (render thread).
void program_linked(uint32_t prog);
void use_program(uint32_t prog);
void uniform4fv(int32_t loc, int32_t count, const float* v);
void uniform_matrix4(int32_t loc, int32_t count, const float* v);

// For a race-HUD draw: returns false if the whole draw is to be skipped; otherwise, if some quads are to be left out,
// fills `indices` (16-bit, triangles) with the ones to draw and sets `filtered`. mode/count/type as the GL call;
// `first` for glDrawArrays (index_type 0), `index_ptr` = host pointer to client indices (null: buffer object).
// what the last filter() call decided, for frame traces (gles_host.cpp trace): "kept", "parked: skipped", ...
const char* last_note();
// `touch` (button opacity): which quads belong to the touch buttons. One entry: the whole draw (1 yes, 0 no); one entry a
// quad: a mix, `indices` then holds every quad to draw and `filtered` is set; empty: the positions cannot be read.
bool filter(uint32_t mode, int32_t count, uint32_t index_type, int32_t first, const void* index_ptr,
            std::vector<uint16_t>& indices, bool& filtered, std::vector<uint8_t>* touch = nullptr);

}  // namespace hudcull
}  // namespace guest
