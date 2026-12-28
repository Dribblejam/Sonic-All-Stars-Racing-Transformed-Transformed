// Trailer tools (owner, 2026-12-26: matched shots of SAART and SAART+): the same drive in both apps, no rivals.
// This pair of files (trailer.h / trailer.cpp) is the same in SAART and SAART+: change both.
#pragma once

#include <cstdint>

struct CPUState;

namespace guest {
namespace trailer {

struct Settings {
    bool no_rivals = false;  // races with the player alone
    bool ai_drives = false;  // the game's AI drives the player's racer (not while a path is played)
    bool hide_place = false; // the race HUD without the placement and the lap
    float path = 0;          // 0 off, 1 record the drive on each track, 2 play it back
};
Settings& settings();  // read from <run_dir>/../trailer.txt on first use
void save();

void install();
void remove_rivals(uint32_t game_config);  // NO RIVALS (also before GrandPrixTournament::Init: its table of the cup's racers)
bool playing();                             // this race follows a recorded path
// BehaviourHuman::UpdateControls, before and after the game's own (game thread); racer 0: none
void before_human_controls(CPUState* c, uint32_t racer);
void after_human_controls(CPUState* c, uint32_t racer);
void touch(int action, float x, float y);         // every finger event (0 down), 0..1 of the picture; any thread
void stunt_input(uint32_t racer, uint32_t dir);  // Racer::HandleInputStunt was called

}  // namespace trailer
}  // namespace guest
