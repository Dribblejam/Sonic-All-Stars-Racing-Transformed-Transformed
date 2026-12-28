// The controller's cursor in the menus (see pad_cursor.h). Drawn by gl_fps.cpp (fps::set_cursor), just before the frame is shown.
#include "pad_cursor.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>

#include "android/android.h"
#include "gl_bridge.h"
#include "gl_fps.h"
#include "host_config.h"
#include "imports_internal.h"

namespace guest {
namespace {

constexpr float kDead = 0.18f;       // stick dead zone
constexpr float kSpeed = 0.85f;      // full stick: this share of the picture's width a second
constexpr float kSlop = 0.02f;       // held: the finger stays put until the stick has gone this far (of the height), so a tap with a drifting stick is still a tap
constexpr double kMinPress = 0.08;   // a tap lasts at least this long (the game reads the touch once a frame)
constexpr double kBetween = 6.0;     // seconds it stays after the last use where neither a menu nor driving is certain (race intro, results)
constexpr int kId = 0;

struct Cursor {
    float x = 0.5f, y = 0.5f;        // 0..1 of the picture, y down
    bool shown = false, down = false, dragging = false;
    bool a_was = false;              // the button at the last poll
    bool a_ours = false;             // the button's press began on the cursor (or was let go by a finger): the game never sees its rest
    bool a_games = false;            // the button's press began in the game: no tap from its rest
    bool finger = false;             // hidden by a real finger
    bool lift = false;               // let go, waiting for kMinPress
    float slop_x = 0, slop_y = 0, vx = 0, vy = 0;
    double last = 0, used = -100, pressed = 0;
    int was_state = -1;
    bool retry = false;              // RETRY pressed, its intro not there yet
    bool drove = false;              // the player has driven since the track was loaded: not its intro any more
} g;

void touch(int action) {
    const HostConfig& h = host_config();
    android::push_touch(action, kId, g.x * (float)h.width, g.y * (float)h.height);
}

void let_go() {
    if (!g.down) return;
    // Menus turn pages by how far the finger went, not how fast: a release in full motion carries it on, as the phone's flicks (ios_app.mm)
    if (g.dragging && std::hypot(g.vx, g.vy) > 0.4f) {
        g.x = std::clamp(g.x + g.vx * 0.10f, 0.0f, 1.0f), g.y = std::clamp(g.y + g.vy * 0.10f, 0.0f, 1.0f);
        touch(2);
    }
    touch(1);
    g.down = g.dragging = g.lift = false;
}

}  // namespace

void pad_cursor_finger() {
    let_go();
    g.finger = true, g.shown = false;
    fps::set_cursor(g.x, g.y, 0);
}

void pad_cursor_update(double now, bool pad, float* sx, float* sy, bool* a) {
    const float dt = (float)std::clamp(now - g.last, 0.0, 0.05);
    g.last = now;
    const HostConfig& h = host_config();
    const int state = gl_play_state();  // 0 driving, 1 menus, 2 a track loaded, not driving, 3 paused
    if (state == 0) g.drove = true;
    static uint32_t restarts = 0;
    if (const uint32_t r = gl_race_restarts(); r != restarts || state == 1) restarts = r, g.drove = false, g.retry = r != 0 && state != 1;
    if (state == 2) g.retry = false;
    if (g.retry) g.drove = false;  // (RETRY: the last moments of the old race, then its intro again)
    if (state != g.was_state) {
        g.was_state = state;
        static int logged = 0;
        if (pad && logged++ < 60) host_log(state == 0 ? "[cursor] driving: off\n" : state == 1 ? "[cursor] menu\n" : state == 3 ? "[cursor] pause menu\n" : "[cursor] intro / results\n");
    }
    const bool press = *a && !g.a_was;
    if (!*a) g.a_ours = g.a_games = false;
    g.a_was = *a;
    if (!pad || state == 0 || h.width <= 0 || h.height <= 0) {
        let_go();
        g.shown = false;
        if (pad && press) g.a_games = true;
        if (g.a_ours) *a = false;
        fps::set_cursor(g.x, g.y, 0);
        return;
    }
    const float len = std::hypot(*sx, *sy);
    const bool moving = len > kDead;
    if (moving || press) g.finger = g.finger && !moving && !press;
    if (moving || press) g.used = now;
    const bool intro = state == 2 && !g.drove;  // (TAP TO CONTINUE: a tap anywhere will do, so the first press is one)
    const bool was_shown = g.shown;
    g.shown = !g.finger && (state == 1 || state == 3 || g.down || now - g.used < kBetween);
    if (!g.shown) {  // (results / intro, not in use: the button stays the game's)
        if (press) g.a_games = true;
        fps::set_cursor(g.x, g.y, 0);
        return;
    }
    float mx = 0, my = 0;  // the stick's move since the last poll, in picture widths / heights
    g.vx = g.vy = 0;
    if (moving) {
        const float k = std::min(1.0f, (len - kDead) / (1.0f - kDead)), v = kSpeed * (0.25f * k + 0.75f * k * k);  // (fine near the middle, fast at the rim)
        g.vx = *sx / len * v, g.vy = *sy / len * v * (float)h.width / (float)h.height;
        mx = g.vx * dt, my = g.vy * dt;
    }
    *sx = *sy = 0;
    if (press && (was_shown || intro) && !g.down) {  // (the press that brings it back does not tap: the owner has not seen where)
        g.down = true, g.dragging = g.lift = false, g.slop_x = g.slop_y = 0, g.pressed = now, g.used = now;
        g.a_ours = true;
        touch(0);
        static int logged = 0;
        if (logged++ < 60) {
            char b[96];
            std::snprintf(b, sizeof b, "[cursor] press at %.3f %.3f\n", g.x, g.y);
            host_log(b);
        }
    } else if (press) {
        g.a_ours = true, g.used = now;
    }
    if (g.down && !g.dragging) {
        g.slop_x += mx * (float)h.width / (float)h.height, g.slop_y += my;
        if (std::hypot(g.slop_x, g.slop_y) > kSlop && !g.lift) g.dragging = true;
        else mx = my = 0;
    }
    if (mx != 0 || my != 0) {
        g.x = std::clamp(g.x + mx, 0.0f, 1.0f), g.y = std::clamp(g.y + my, 0.0f, 1.0f);
        if (g.down) touch(2);
    }
    if (g.down && (!*a || g.lift)) {
        g.lift = true;
        if (now - g.pressed >= kMinPress) let_go();
    }
    if (g.a_ours || !g.a_games) *a = false;
    fps::set_cursor(g.x, g.y, g.down ? 2 : 1);
}

}  // namespace guest
