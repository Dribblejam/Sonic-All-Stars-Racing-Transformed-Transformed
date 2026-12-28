// Desktop window + host EGL/GLES2 (ANGLE) for the game (desktop_window_win32.cpp).
#pragma once

#include <string>

#include "gl_bridge.h"

// Creates a window whose client area is w x h and loads libEGL/libGLESv2 from the executable's
// directory. Fills *platform for gl_set_platform(). Must run on the thread that pumps messages.
// *w / *h are updated to the client size actually obtained (Windows shrinks windows that do not fit the screen).
bool desktop_window_create(int* w, int* h, const std::string& title, guest::GlPlatform* platform, std::string* err);
// Handles pending window messages; false once the user closed the window.
bool desktop_window_pump();
// Scripted input for tests: post a key (Windows virtual-key code) or a left click to the game window,
// so it goes through the same message handling as real input. Thread-safe.
void desktop_window_post_key(int vk, bool down);
void desktop_window_post_click(int x, int y, bool down);
void desktop_window_post_move(int x, int y);  // mouse move with the left button held
