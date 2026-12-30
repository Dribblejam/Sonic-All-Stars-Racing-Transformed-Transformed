// The PC build's water (WaterShader4, with and without a flow map) for the host GL (gles_host.cpp), HostConfig::pc_water. The game's meshes
// and nodes are unchanged: its water13 draw runs a translated PC shader, with copies of the scene's colour and depth taken
// at the frame's first water draw (water is the first blended draw, no depth pre-pass). Data: the PC node's constants, depth fog
// ramp and ripple map, data/hd/saartplus/pcwater/<track>.bin. analysis/pc_water.md.
#pragma once

#include <cstdint>
#include <vector>

namespace guest {
namespace pcwater {

void init(void* (*get_proc)(const char*));
void set_track(const char* folder);  // any thread
void prewarm();  // the boat wakes' GL objects, during loading (render thread, between frames)
float old_uv_scale();  // the old water's UV scale x this on tracks whose meshes hold the PC UVs, 1 elsewhere
// Around a water13 draw (render thread). begin: true when the PC shader is bound; end restores the game's state.
// uv_key: the program's m_vUVScaleVelocity as the game uploaded it (which water node this is).
bool begin(uint32_t game_prog, const float* uv_key);
void end();
void frame_end();
// The linear-light tracks (render thread, once a frame): e = the PC's exposure in the materials (0: the shader as it was), the game fog now - colour
// (linear), start, end, density
void set_linear(float e, const float fog[6]);
// Boat wakes (2026-12-26): one boat's strip, three vertices a row (u -1 / 0 / 1 across it, side = the world x, z direction of +u; time =
// when the row was laid, alpha = its strength). Kept until replaced; empty: gone. now = the rows' clock. Any thread.
struct WakeVertex {
    float pos[3], time, u, v, alpha, side[2];
};
void set_wake(uint32_t id, std::vector<WakeVertex> rows, float now);
float probe_depth(float u, float v);  // checker: the scene depth at (u, v), capture frames (-1: none)  // the PC water's sun colour on this track (false: none drawn yet)

}  // namespace pcwater
}  // namespace guest
