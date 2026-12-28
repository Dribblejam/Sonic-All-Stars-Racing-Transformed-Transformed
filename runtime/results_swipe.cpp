// SAART+: swiping between the results pages (owner, 2026-12-27: "swiping between the results pages after a race is very unresponsive").
// The game (GameState_EndOfRaceSequence::SwipeLeft / SwipeRight) turns a page only by the speed left in its TouchMover (+0x254, over 0.7) once
// the finger is up. TouchMover::Update brakes that speed to nearly nothing in one frame in which the finger did not move, so a swipe that slows
// down or rests for a frame before the lift turns nothing; a swipe that begins on the results list is refused (ScrollListInUse), and one made
// while a page still moves is lost. Here a page turns when the finger has gone kFar of the screen, mostly sideways: once per touch, without
// waiting for the lift, and a swipe made while the page moves is kept for it. A plain tap still goes on to the next page, as in the game.
#include "results_swipe.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>

#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" {
void fn_00505b6c_orig(CPUState* c);
extern void (*override_fn_00505b6c)(CPUState* c);
extern void (*override_fn_00506608)(CPUState* c);
extern void (*override_fn_00506688)(CPUState* c);
}

namespace guest { namespace results_swipe {
namespace {

// guest addresses = ELF + 0x10000
constexpr uint32_t kListInUse = 0x005065dc;  // GameState_EndOfRaceSequence::ScrollListInUse()

constexpr float kFar = 0.045f;    // of the screen's width: some 40 points
constexpr float kTap = 0.012f;    // further than this is no tap
constexpr int kKeep = 45;         // updates a swipe is kept while a page still moves

int g_pending = 0, g_age = 0;     // -1 = to the left (next page), 1 = to the right
bool g_down = false, g_used = false, g_dragged = false;

std::atomic<int> g_page{0};

float f32(uint32_t a) { const uint32_t u = ld32(a); float f; std::memcpy(&f, &u, 4); return f; }

// GameState_EndOfRaceSequence::UpdateObjects(), every frame: the touch menu's tracker (SlSingleTouchTracker) is up to date after it
void update_objects(CPUState* c) {
    const uint32_t self = c->r[0];
    fn_00505b6c_orig(c);
    static uint32_t page = 0;
    if (const uint32_t now = ld32(self + 0x1f0); now != page) {
        static int logged = 0;
        if (logged++ < 20) host_log("[resultswipe] page state " + std::to_string(page) + " -> " + std::to_string(now) + "\n");
        page = now, g_page = (int)now;
    }
    if (g_pending && ++g_age > kKeep) g_pending = 0;
    const uint32_t menu = ld32(self + 0x5a4), t = menu ? ld32(menu + 0x3c8) : 0;
    if (!t) { g_down = false; return; }
    const uint32_t flags = ld32(t + 4) >> 16;  // +6: 0x4000 finger down, 0x2000 dragging, 0x10 lifted
    if (flags & 1) g_down = true, g_used = g_dragged = false, g_pending = 0;  // (a new touch)
    if (!g_down) return;
    const float w = (float)std::max(host_config().width, 1);
    const float dx = (f32(t + 0x30) - f32(t + 0x18)) / w, dy = (f32(t + 0x34) - f32(t + 0x1c)) / w;  // from where it came down
    if (std::fabs(dx) > kTap || std::fabs(dy) > kTap) g_dragged = true;
    if (!g_used && std::fabs(dx) > kFar && std::fabs(dx) > 1.3f * std::fabs(dy)) {
        g_used = true, g_pending = dx < 0 ? -1 : 1, g_age = 0;
        static int logged = 0;
        if (logged++ < 20) {
            char b[120];
            std::snprintf(b, sizeof b, "[resultswipe] %s after %.0f %% of the width, page state %u\n", dx < 0 ? "left" : "right", 100 * std::fabs(dx), ld32(self + 0x1f0));
            host_log(b);
        }
    }
    if (!(flags & 0x6000) && !(flags & 0x10)) g_down = false;
}

bool take(int way) {
    if (g_pending != way) return false;
    g_pending = 0;
    return true;
}

void swipe_left(CPUState* c) {
    const uint32_t self = c->r[0], menu = ld32(self + 0x5a4), t = menu ? ld32(menu + 0x3c8) : 0;
    bool go = take(-1);
    // the game's own tap: the finger just lifted, not where a button takes it (+0x754)
    if (!go && t && !g_dragged && !g_used && !(ld32(self + 0x754) & 0xff) && ld32(self + 0x21c) == 0 && (ld32(t + 4) >> 16 & 0x10))
        go = !guest_invoke(c, kListInUse, {self});
    c->r[0] = go;
    c->r[15] = c->r[14];
}

void swipe_right(CPUState* c) {
    c->r[0] = take(1);
    c->r[15] = c->r[14];
}

}  // namespace

int page() { return g_page; }

void install() {
    override_fn_00505b6c = update_objects;
    override_fn_00506608 = swipe_left;
    override_fn_00506688 = swipe_right;
}

} }  // namespace guest::results_swipe
