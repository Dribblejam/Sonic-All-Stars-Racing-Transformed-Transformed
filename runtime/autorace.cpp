// Automated test race (owner, 2026-12-12: "launch the game, tap screen on start, tap quick race, then tap one more time after game
// loads to start race ... Essentially automating checkers"). Armed by a file Documents/autorace.txt (tools/autorace.sh copies it,
// launches the app with devicectl and pulls the log): read once at the first frame and deleted, so the next normal launch is normal.
//   1. boot / title: a tap at the screen centre every 3 s until the main menu's first update;
//   2. main menu: once it has updated for 2 s, the QUICK RACE bubble's own release (ciOSMainMenu::TouchMenu_AreaReleased, area 0x71);
//   3. loading / pre-race screen: a centre tap every 3 s until the player's racer takes control updates;
//   4. racing: the player's racer handed to the AI (Racer::SwitchToAIControl), again whenever the human controls run;
//   5. the player over the line (GameState_ManageRaceEnd::WaitForFinishersOnUpdate): '[autorace] race over' - the script's cue.
// Every step logs '[autorace] ...'.
#include <algorithm>
#include <atomic>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include "gl_shadows.h"
#include <fstream>
#include <mutex>
#include <vector>
#include <string>

#include "android/android.h"
#include "gl_bridge.h"
#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"
#include "trailer.h"

extern "C" {
void fn_005290c8_orig(CPUState* c);
extern void (*override_fn_005290c8)(CPUState* c);
}

namespace guest {
namespace {

constexpr uint32_t kSwitchToAIControl = 0x005736bc;  // Racer::SwitchToAIControl() (ELF 0x5636bc)
constexpr uint32_t kIsAiPlayer = 0x0055b344;         // Racer::IsAiPlayer() const (ELF 0x54b344)
constexpr uint32_t kSwitchToHumanControl = 0x005736d8;  // Racer::SwitchToHumanControl() (ELF 0x5636d8)
std::atomic<uint32_t> g_ai_given{0};  // the player's racer QUICK RACE AI handed to the AI (quick_race_ai_back)
constexpr uint32_t kBubbleArea = 0x71;               // the QUICK RACE bubble (quick_race.cpp)

enum Phase { kOff, kBoot, kMenu, kLoading, kRacing, kDone };
std::atomic<int> g_phase{-1};  // -1: flag not read yet
std::atomic<uint64_t> g_menu_first{0}, g_next_tap{0};
std::atomic<bool> g_bubble_sent{false};
// status file (owner, 2026-12-12: the phone link stuck twice mid-race while the script pulled the whole growing log every 30 s): the
// flag file's lines are texts to count in the log; Documents/logs/autorace_status.txt holds the phase, 'race over' and those counts,
// rewritten every 300 frames - the script polls only this, the full log once at the end
std::atomic<bool> g_armed{false};
std::mutex g_watch_mu;
std::vector<std::pair<std::string, uint64_t>> g_watch;  // text -> lines seen
std::atomic<bool> g_over{false};
std::atomic<bool> g_moving{false};       // the player's racer over 5 m/s: the race really started (taps stop)
std::atomic<uint64_t> g_racing_at{0};
constexpr uint32_t kRacerSpeedMps = 0x005728f0;  // Racer speed in m/s (float, as overrides.cpp)

void log(const std::string& s) { host_log("[autorace] " + s + "\n"); }

// A tap held ~0.1 s, pointer id 0 like a first real finger: down now, up 6 frames later (autorace_frame). (App 203251 sent down and up
// together - the game saw both in one update and the title never took them; owner: "its on title screen just sitting there")
std::atomic<uint64_t> g_up_at{0};
void tap_down() {
    android::push_touch(0, 0, host_config().width * 0.5f, host_config().height * 0.5f);  // ACTION_DOWN
    g_up_at = gl_frame_count() + 6;
}
void tap_up_due() {
    const uint64_t at = g_up_at.load();
    if (at && gl_frame_count() >= at) {
        g_up_at = 0;
        android::push_touch(1, 0, host_config().width * 0.5f, host_config().height * 0.5f);  // ACTION_UP
    }
}

void write_status() {
    static const char* const names[] = {"off", "title", "menu", "loading", "racing", "done"};
    std::string t = "phase " + std::string(names[std::max(0, std::min(5, g_phase.load()))]) + "\nrace_over " + (g_over.load() ? "1" : "0") +
                    "\nframe " + std::to_string(gl_frame_count()) + "\n";
    {
        std::lock_guard<std::mutex> lk(g_watch_mu);
        for (auto& w : g_watch) t += "count " + std::to_string(w.second) + " " + w.first + "\n";
    }
    const std::string path = host_config().run_dir + "/../logs/autorace_status.txt";
    if (FILE* f = std::fopen((path + ".tmp").c_str(), "wb")) {
        std::fwrite(t.data(), 1, t.size(), f);
        std::fclose(f);
        std::rename((path + ".tmp").c_str(), path.c_str());
    }
}

void finishers_update(CPUState* c) {
    if (g_phase.load() == kRacing) {
        g_phase = kDone;
        g_over = true;
        log("race over (the player's racer finished)");
        write_status();
    }
    fn_005290c8_orig(c);
}

struct CaptureSpot { float x, y, z, fx, fy; bool done; };
std::vector<CaptureSpot> g_capture;  // autorace.txt capture=x y z fx fy: a draw capture (as a three-finger tap at fx, fy) when the camera is there; test races only
int g_test_lap = 1;  // autorace.txt lap=n (autorace_start_lap; not START LAP, the game's own TriggerToLap: it moves the grid and forces lap triggers)
}  // namespace

// Render thread, each swap.
void autorace_frame() {
    int ph = g_phase.load();
    if (ph < 0) {  // the flag, once: Documents/autorace.txt (run_dir is Documents/userdata)
        const std::string flag = host_config().run_dir + "/../autorace.txt";
        std::ifstream f(flag);
        ph = f.good() ? kBoot : kOff;
        if (ph == kBoot) {
            std::lock_guard<std::mutex> lk(g_watch_mu);
            for (std::string line; std::getline(f, line);)
                if (line.compare(0, 6, "track=") == 0) g_perf_track = (unsigned)std::strtoul(line.c_str() + 6, nullptr, 16);
                else if (line.compare(0, 6, "racer=") == 0) g_perf_racer = (unsigned)std::strtoul(line.c_str() + 6, nullptr, 16);
                else if (line.compare(0, 4, "lap=") == 0) g_test_lap = std::atoi(line.c_str() + 4);
                else if (line.compare(0, 8, "capture=") == 0) {
                    CaptureSpot q{};
                    if (std::sscanf(line.c_str() + 8, "%f %f %f %f %f", &q.x, &q.y, &q.z, &q.fx, &q.fy) == 5) g_capture.push_back(q);
                }
                else if (line.compare(0, 5, "perf=") == 0) g_perf_race = std::atoi(line.c_str() + 5);
                else if (!line.empty()) g_watch.push_back({line, 0});
            if (g_perf_race.load()) host_config().heat_response = false;  // (the same effects from start to end, however warm)
        }
        f.close();
        g_armed = ph == kBoot;
        if (ph == kBoot) {
            std::remove(flag.c_str());
            log("armed by Documents/autorace.txt (deleted): taps through the title, Quick Race, the AI drives");
        }
        g_phase = ph;
        g_next_tap = gl_frame_count() + 300;
        return;
    }
    tap_up_due();
    if (g_perf_race.load(std::memory_order_relaxed) && g_power_frame) g_power_frame();
    {   // [cavepic] checker (2026-12-13, owner: the cave's teal light "needs to be brighter"; the recording 15-06-59 measured the chamber
        // entrance 0.07 dark blue against the PC's 0.18 teal (PC 6:02), before the lamps' r^-0.545 correction): in ANY race on Dragon Canyon
        // (not only autorace), 10 pictures half a second apart from the moment the camera enters the crystal chamber's box (x -78..72,
        // z -85..35, y -12..12), logs/cavepic_<k>.png, with the camera - the same spots as the PC video to measure. No behaviour change.
        static int pics = 0;
        static uint64_t next = 0;
        float cc[3] = {0, 0, 0};
        if (pics < 10 && host_config().racing_now && gl_dragon_canyon() && gl_frame_count() >= next && gl_game_camera(cc) &&
            (pics > 0 || (cc[0] > -78 && cc[0] < 72 && cc[2] > -85 && cc[2] < 35 && cc[1] > -12 && cc[1] < 12))) {
            ++pics;
            next = gl_frame_count() + 30;
            gl_request_thumb(gl_frame_count() + 1, host_config().run_dir + "/../logs/cavepic_" + std::to_string(pics) + ".png");
            char cb[120];
            std::snprintf(cb, sizeof cb, "[cavepic] %d at frame %llu, camera %.1f %.1f %.1f\n", pics, (unsigned long long)gl_frame_count() + 1, cc[0], cc[1], cc[2]);
            host_log(cb);
        }
    }
    if (g_armed.load() && gl_frame_count() % 300 == 0) write_status();
    // screenshots (owner, 2026-12-12: Dragon Canyon's exposure against the PC video, measured): six while racing, one every 10 s from 15 s in,
    // Documents/logs/autorace_shot_<k>.png (+ .f32) - a 384x216 copy of the finished picture as shown (the full-size screenshot of the HDR
    // screen crashed ANGLE, run 1212m)
    if (ph == kRacing && g_racing_at.load() && !g_capture.empty()) {
        static uint64_t next = 0;
        float at[3] = {0, 0, 0};
        if (gl_frame_count() >= next && gl_game_camera(at))
            for (CaptureSpot& q : g_capture) {
                const float dx = at[0] - q.x, dy = at[1] - q.y, dz = at[2] - q.z;
                if (q.done || dx * dx + dy * dy + dz * dz > 20.0f * 20.0f) continue;
                q.done = true, next = gl_frame_count() + 200;
                gl_set_probe_point(q.fx, q.fy);
                gl_request_trace();
                gl_request_thumb(gl_frame_count() + 2, host_config().run_dir + "/../logs/autorace_cave_" + std::to_string(1 + (&q - g_capture.data())) + ".png");
                char cb[120];
                std::snprintf(cb, sizeof cb, "capture asked at frame %llu, camera %.1f %.1f %.1f", (unsigned long long)gl_frame_count(), at[0], at[1], at[2]);
                log(cb);
                break;
            }
    }
    if (ph == kRacing && g_racing_at.load()) {
        static int shots = 0;
        constexpr int kShots = 42;  // (42 since 2026-12-23: a whole race - Chilly Castle's weather changes on lap 2)
        const uint64_t at = g_racing_at.load() + 60 + 240 * (uint64_t)shots;  // (16, every 4 s from 1 s in: the start stretch and the cave caught too, owner 2026-12-12)
        if (shots < kShots && gl_frame_count() == at) {
            ++shots;
            gl_request_thumb(gl_frame_count() + 1, host_config().run_dir + "/../logs/autorace_shot_" + std::to_string(shots) + ".png");
            if (shots <= 2) shadows::castchk_request(gl_frame_count() + 1);  // (the start stretch: what shadows the road, 2026-12-12)
            float cam[3] = {0, 0, 0};
            gl_game_camera(cam);
            char cb[80];
            std::snprintf(cb, sizeof cb, ", camera %.1f %.1f %.1f", cam[0], cam[1], cam[2]);
            log("screenshot " + std::to_string(shots) + " at frame " + std::to_string(gl_frame_count() + 1) + cb);
        }
        // ... and Dragon Canyon's crystal cave chamber (the box of its teal lamps, x -78..72, z -85..35, road y ~-2): up to 4 pictures, 1 s
        // apart, autorace_cave_<k>.png - its lighting against the PC video 0:06:53-0:06:59 (2026-12-12)
        static int caves = 0;
        static uint64_t cave_next = 0;
        float cc[3] = {0, 0, 0};
        if (caves < 4 && gl_frame_count() >= cave_next && gl_game_camera(cc) && cc[0] > -78 && cc[0] < 72 && cc[2] > -85 && cc[2] < 35 && cc[1] > -12 && cc[1] < 12) {
            ++caves;
            cave_next = gl_frame_count() + 60;
            gl_request_thumb(gl_frame_count() + 1, host_config().run_dir + "/../logs/autorace_cave_" + std::to_string(caves) + ".png");
            char cb[96];
            std::snprintf(cb, sizeof cb, "cave picture %d at frame %llu, camera %.1f %.1f %.1f", caves, (unsigned long long)gl_frame_count() + 1, cc[0], cc[1], cc[2]);
            log(cb);
        }
    }
    // (owner: "after race loading screen one more tap is required to actually start the race" - the controls may already update
    // behind that screen, so the taps go on until the car moves)
    // (10 s: the speed check runs from the human controls, which stop once the AI drives - run 204502 tapped for the full minute)
    const bool start_tap = ph == kRacing && !g_moving.load() && gl_frame_count() < g_racing_at.load() + 600;
    if (ph != kBoot && ph != kLoading && !start_tap) return;
    if (static const bool fly = std::getenv("SAART_FLY"); fly && ph == kLoading) return;  // (the Mac bench films the flyover: no tap past it)
    const uint64_t f = gl_frame_count();
    if (f < g_next_tap.load()) return;
    g_next_tap = f + 180;
    tap_down();
    static int taps = 0;
    if (++taps <= 40 || taps % 20 == 0) log(std::string("tap ") + std::to_string(taps) + (ph == kBoot ? " (title)" : ph == kLoading ? " (loading)" : " (race start)"));
}

// ciOSMainMenu::PreUpdate (overrides.cpp mainmenu_pre_update), game thread.
void autorace_main_menu(CPUState* c, uint32_t menu) {
    if (g_phase.load() == kBoot) {
        g_phase = kMenu;
        g_menu_first = gl_frame_count();
        log("main menu");
    }
    if (g_phase.load() != kMenu || g_bubble_sent.load() || gl_frame_count() < g_menu_first.load() + 120) return;
    g_bubble_sent = true;
    const uint32_t lr = c->r[14];
    log("QUICK RACE bubble released");
    g_phase = kLoading;
    g_next_tap = gl_frame_count() + 300;
    c->r[0] = menu, c->r[1] = kBubbleArea;
    quick_race_tap(c);
    c->r[14] = lr;
}

// The triggers of the laps a test race skips, forced as the game's TriggerToLap (guest 0x401248) does, without its new starting grid: only those off on the lap
// begun, the others come with it (Adder's Lair, 2026-12-23: its drawbridge goes up on lap 1 alone and stays up for lap 2 - begun on lap 2 it was down and six
// AI karts stuck on it). TriggerPhantomManager::OnUpdate, game thread. The trigger tests are the game's: active, on that lap, not of its left-out kinds.
std::atomic<int> g_force_laps{0};
int autorace_phase() { return g_phase.load(); }  // (3 loading, 4 racing: the Mac bench)
void autorace_force_triggers(CPUState* c, uint32_t mgr) {
    const int laps = g_force_laps.exchange(0);
    if (laps < 1 || laps > 3) return;
    constexpr uint32_t kNext = 0x00354f84, kDist = 0x00757d04, kForce = 0x004036b4, kTriggerRtti = 0x009cdb30;  // (TriggerPhantomInstanceNode::m_SE_RTTI)
    const uint32_t r0 = c->r[0], lr = c->r[14], head = ld32(mgr + 0x78);
    std::vector<std::pair<float, uint32_t>> v;
    int n = 0;
    for (int lap = 0; lap < laps; ++lap) {
        v.clear();
        for (uint32_t nd = ld32(head + 8), g = 0; nd != head && g < 4096; nd = guest_invoke(c, kNext, {nd}), ++g) {
            const uint32_t t = ld32(nd + 0x14);
            if (!t || !guest_invoke(c, ld32(ld32(t) + 0xe4), {t, kTriggerRtti}) || (ld32(t + 0xc) & 0x25) != 5) continue;
            if (!ld32(t + 0x180 + 4 * lap) || ld32(t + 0x180 + 4 * laps)) continue;
            const uint32_t f = ld32(t + 0x35c), line = ld32(t + 0x360);
            if ((ld32(t + 0x358) != 1 && !(f & 0x200)) || (f & 0x20) || !line) continue;
            const uint32_t d = guest_invoke(c, kDist, {line});
            float x;
            std::memcpy(&x, &d, 4);
            v.push_back({x, t});
        }
        std::sort(v.begin(), v.end());
        for (const auto& p : v) guest_invoke(c, kForce, {p.second, 1}), ++n;
    }
    log("forced " + std::to_string(n) + " triggers of the laps skipped");
    c->r[0] = r0, c->r[14] = lr;
}
// Test races begun at the start of a later lap (owner, 2026-12-23: "On subsequent tests start the race from Lap 2 start"): at GO every racer's lap count
// (RacerStats, racer + 0x9df8: + 8) moved on with the game's own RacerStats::SetCurrentLap(lap, 0), the way its TriggerToLap does.
void autorace_start_lap(CPUState* c) {
    if (!g_armed.load() || g_test_lap < 2) return;
    constexpr uint32_t kGetRacer = 0x00401048, kSetCurrentLap = 0x00457fa4;
    std::string m;
    for (uint32_t i = 0; i < 16; ++i) {
        const uint32_t racer = guest_invoke(c, kGetRacer, {i});
        const uint32_t stats = racer ? ld32(racer + 0x9df8) : 0;
        if (!stats) continue;
        const uint32_t was = ld32(stats + 8);
        guest_invoke(c, kSetCurrentLap, {stats, was + (uint32_t)g_test_lap - 1, 0});
        m += " " + std::to_string(was) + ">" + std::to_string(ld32(stats + 8)) + "/" + std::to_string(ld32(stats + 4));
    }
    for (int k = 1; k < g_test_lap; ++k) gl_lap_completed();
    g_force_laps = g_test_lap - 1;
    log("started on lap " + std::to_string(g_test_lap) + " (each racer's lap count > now / race laps):" + m);
}

// HumanController update (overrides.cpp human_update_controls), game thread: the player's racer.
void autorace_player(CPUState* c, uint32_t racer) {
    const int ph = g_phase.load();
    if (ph != kLoading && ph != kRacing) return;
    const uint32_t lr = c->r[14];  // (guest_invoke below: the caller's return address kept)
    if (ph == kLoading) g_phase = kRacing, g_racing_at = gl_frame_count(), log("race running: the player's racer to the AI");
    if (!g_moving.load()) {
        const uint32_t v = guest_invoke(c, kRacerSpeedMps, {racer});
        float mps;
        std::memcpy(&mps, &v, 4);
        if (mps > 5.0f) g_moving = true, log("the player's racer is moving: start taps done");
    }
    static uint64_t next = 0;
    if (gl_frame_count() >= next) {
        next = gl_frame_count() + 60;
        if (!trailer::playing() && !trailer::settings().ai_drives && !guest_invoke(c, kIsAiPlayer, {racer})) {
            guest_invoke(c, kSwitchToAIControl, {racer});
            static int n = 0;
            if (++n <= 5 || n % 30 == 0) log("SwitchToAIControl (" + std::to_string(n) + ")");
        }
    }
    c->r[14] = lr;
}

// The QUICK RACE AI setting (owner, 2026-12-13: "add a toggle in settings for quick race to use ai driving", on by default): in a Quick
// Race the player's racer handed to the AI as the automated race does (HumanController update, game thread)
bool quick_race_manual_track();  // (quick_race.cpp)
void quick_race_ai_player(CPUState* c, uint32_t racer) {
    if (!host_config().quick_race_ai || !quick_race_active() || !racer || quick_race_manual_track() || trailer::playing()) return;
    if (trailer::settings().ai_drives) return;  // (AI DRIVES hands it over itself: both in one frame crashed as below, 2026-12-26)
    // (an automated race hands the racer to the AI itself; both switching it in one frame - IsAiPlayer still false right after the first -
    // crashed BehaviourHuman::UpdateControls at race start, 2026-12-17, bus error at guest 0xa4a8)
    if (g_armed.load(std::memory_order_relaxed)) return;
    static uint64_t next = 0;
    if (gl_frame_count() < next) return;
    next = gl_frame_count() + 60;
    const uint32_t lr = c->r[14];
    if (!guest_invoke(c, kIsAiPlayer, {racer})) {
        guest_invoke(c, kSwitchToAIControl, {racer});
        g_ai_given = racer;
        static int n = 0;
        if (++n <= 3) host_log("[quickrace] the player's racer driven by the AI (QUICK RACE AI)\n");
    }
    c->r[14] = lr;
}

// ... and back (owner, 2026-12-18: "add the fps counter AI drive" - a long press on the FPS counter toggles QUICK RACE AI mid-race): once the
// AI drives, the human controller's update no longer runs, so the switch back is made from the player's racer update (racer_update) -
// the setting off, the racer still the AI's: Racer::SwitchToHumanControl
// (2026-12-18, owner: "ON works but OFF doesnt" - no '[quickrace] ... back' line: the IsAiPlayer test never passed for it; now by what
// we did - the racer we handed to the AI (g_ai_given) goes back. '[quickrace] AI off ...' logs every attempt, and whether this hook sees it)
void quick_race_ai_back(CPUState* c, uint32_t racer) {
    if (host_config().quick_race_ai || !quick_race_active() || !racer || g_armed.load(std::memory_order_relaxed)) return;
    if (g_ai_given.load() != racer) return;
    static uint64_t next = 0;
    if (gl_frame_count() < next) return;
    next = gl_frame_count() + 30;
    const uint32_t lr = c->r[14];
    const uint32_t ai0 = guest_invoke(c, kIsAiPlayer, {racer});
    guest_invoke(c, kSwitchToHumanControl, {racer});
    const uint32_t ai1 = guest_invoke(c, kIsAiPlayer, {racer});
    g_ai_given = 0;
    char b[160];
    std::snprintf(b, sizeof b, "[quickrace] AI off: the player's racer %08x back to the player (IsAiPlayer %u -> %u)\n", racer, ai0, ai1);
    host_log(b);
    c->r[14] = lr;
}

// host_log (imports.cpp): each log line, while armed - the watched texts counted
void autorace_note(const std::string& line) {
    if (!g_armed.load(std::memory_order_relaxed)) return;
    std::lock_guard<std::mutex> lk(g_watch_mu);
    for (auto& w : g_watch)
        for (size_t p = line.find(w.first); p != std::string::npos; p = line.find(w.first, p + 1)) ++w.second;
}

void autorace_install() { override_fn_005290c8 = finishers_update; }

}  // namespace guest
