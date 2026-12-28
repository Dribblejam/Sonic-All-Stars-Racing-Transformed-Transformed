// A cursor for the menus while a controller is connected (owner, 2026-12-28): the left stick moves it, A / Cross is a finger at its place - a press taps, held while the
// stick moves it drags (scrolls lists, turns pages). Not while the player drives: there the stick and A are the game's.
#pragma once

namespace guest {

// Once an input poll, on the thread that sends the touches. stick: -1..1, y down; a: the button. What the cursor uses is taken out (stick 0, a false) before the
// platform sends the rest to the game.
void pad_cursor_update(double now, bool pad, float* sx, float* sy, bool* a);
// A real finger is about to touch: the cursor's press is let go first, and it hides until the controller is used again.
void pad_cursor_finger();

}  // namespace guest
