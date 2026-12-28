// Quick Race (owner, 2026-11-04): the main menu's MULTI PLAYER bubble (networking is stubbed) starts a race with no menus:
// a random World Tour race event already finished, a random unlocked and purchased racer, difficulty by Grand Prix cups
// finished on the podium (0 Easy, 1 Normal, 2 Hard, 3 or more Expert). It runs as that World Tour event (full rewards);
// the player's World Tour position, racer and difficulty come back afterwards, and the results lead to the main menu.
//
// How it is done: ciOSMainMenu::Finish takes its own direct-to-ciOSStartGame branch (this+0x28, which sets mode 1), and the
// mode then becomes 2 (World Tour, ciOSStartGame::WorldTourStart reads the fields set here). ciOSConfig::Finish, on the way
// back from the race, picks the next screen by mode: 1 is the main menu. Analysis: analysis/quick_race.md.
#include <algorithm>
#include <cstring>
#include <map>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>

#include "gl_bridge.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" {
void fn_003fc238_orig(CPUState* c);
extern void (*override_fn_003fc238)(CPUState* c);
void fn_0048aa70_orig(CPUState* c);
extern void (*override_fn_0048aa70)(CPUState* c);
void fn_0048abb8_orig(CPUState* c);
extern void (*override_fn_0048abb8)(CPUState* c);
void fn_0048abe4_orig(CPUState* c);
extern void (*override_fn_0048abe4)(CPUState* c);
void fn_0048ac54_orig(CPUState* c);
extern void (*override_fn_0048ac54)(CPUState* c);
void fn_0049ad64_orig(CPUState* c);
extern void (*override_fn_0049ad64)(CPUState* c);
void fn_0045f5ec_orig(CPUState* c);
extern void (*override_fn_0045f5ec)(CPUState* c);
void fn_0045f6c0_orig(CPUState* c);
extern void (*override_fn_0045f6c0)(CPUState* c);
void fn_004c6c80_orig(CPUState* c);
extern void (*override_fn_004c6c80)(CPUState* c);
void fn_004c3d80_orig(CPUState* c);
extern void (*override_fn_004c3d80)(CPUState* c);
void fn_004c03c8_orig(CPUState* c);
void fn_004c0398_orig(CPUState* c);
extern void (*override_fn_004c0398)(CPUState* c);
void fn_0044e288_orig(CPUState* c);
extern void (*override_fn_0044e288)(CPUState* c);
}

namespace guest {
namespace {

constexpr uint32_t kFrontEnd = 0x009c3ce4;       // cFrontEndManager::ms_pSE_RTTI_SINGLETON
constexpr uint32_t kProfile = 0x00a46fec;        // g_ASNProfile
constexpr uint32_t kSelectedRacer = 0x00a567bc;  // ciOSCharacterSelect::m_uSelectedRacerHash
constexpr uint32_t kSceneTransition = 0x00a565fc;  // ciOSInfoHelper::m_SceneTransition
constexpr uint32_t kNumChapters = 0x00a5caac;    // GameDatabase::m_uNumWorldTourChapters
constexpr uint32_t kChapters = 0x00a5c914;       // GameDatabase::m_pWorldTourChapter
constexpr uint32_t kNumGPs = 0x00a5cab0;         // GameDatabase::m_uNumGPS
constexpr uint32_t kGPs = 0x00a5c93c;            // GameDatabase::m_pGPInfo
constexpr uint32_t kNumEconomyChars = 0x00a5ca90;  // GameDatabase::m_uNumEconomyChars
constexpr uint32_t kEconomyChars = 0x00a5ca04;   // GameDatabase::m_pEconomyCharsInfo
constexpr uint32_t kGetRacer = 0x004e151c;       // GameDatabase::GetRacer(unsigned int)
constexpr uint32_t kRatingRank = 0x004becf4;     // FeGameDatabaseHelpers::GetCharacterRatingRank: floor(owned upgrades / 4), 0 E .. 4 A
constexpr uint32_t kGetSceneManager = 0x00455d6c;  // cFrontEndScene::GetSTSceneManager()
constexpr uint32_t kChangeText = 0x0075c054;     // SceneManager::ChangeTextObjectString(unsigned int, CStringGen*)
constexpr uint32_t kSetTexture = 0x0075c08c;     // SceneManager::SetNewTexture(unsigned int, unsigned int)

// Read from iOSMainFE's scene: the bubble's text and icon objects. The flag sprite is added by tools/saartplus_build.py (quick_race_flag_page).
constexpr uint32_t kLabelObject = 0x4ab61ecb, kIconObject = 0x9c4acb27;
constexpr uint32_t kBubbleArea = 0x71;  // ciOSMainMenu's touch area; state 2 in its Finish
constexpr uint32_t kBubbleState = 2;
constexpr uint32_t kCreditsTransition = 7;  // ciOSConfig::Finish: the ending plays first
constexpr uint32_t kExpert = 3;             // g_ASNProfile +0x65c: 0 Easy .. 3 Expert

struct Saved { bool active; uint32_t chapter, event, racer, difficulty; };
Saved g_saved;
// Outrun Bay (owner, 2026-11-09): in no console World Tour event, so never picked; once the Arcade Cup is on the podium
// (GPInfo row hash GP4, +0x10 > 0) it is one more track to pick. It runs as a finished car race (StartVehicle "Car",
// EventInfo +0x4c) whose Location (+0x18) and Laps (+0x24) are lent for the race and put back afterwards (config_finish).
constexpr uint32_t kOutrun = 0x1ef56ce1;       // sumo_hash("outrun"): its Tracks.dat row / Location
constexpr uint32_t kArcadeCup = 0xf145e79d;    // sumo_hash("GP4")
constexpr uint32_t kOutrunLaps = 3;            // mobile's own Outrun race (DLC1_SingleRace_1)
// The track being tested (owner, 2026-12-01: "from now on when we are testing a new track have quick race always put me on that
// track as sonic"): sumo_hash of its folder, 0 = the usual random pick. Quick Race then runs a finished race on it (or a
// finished race lent to it, as Outrun Bay below) with Sonic. Update with each track under test.
constexpr uint32_t kTestTrack = 0;  // 0: the usual random pick (owner, 2026-12-25: "set quick race back to normal"; last under test: OutRun Bay, kOutrun)
constexpr uint32_t kTestRacer = 0x4d046a03;  // sumo_hash("sonic") (Gilius 0xbb45360b while chasing his black rider, 2026-12-03 - fixed)
uint32_t test_racer_hash() {  // (the Mac bench: SAART_TEST_RACER=0x<sumo_hash>, another driver for one race)
    static const char* e = std::getenv("SAART_TEST_RACER");
    static const uint32_t h = e ? (uint32_t)std::strtoul(e, nullptr, 16) : kTestRacer;
    const uint32_t p = g_perf_racer.load();  // (the automatic race's own driver, tools/autorace.sh RACER)
    return p ? p : h;
}
uint32_t test_track() { const uint32_t p = g_perf_track.load(); return p ? p : kTestTrack; }  // (the measured auto-race's own track, tools/perf_race.sh)
constexpr uint32_t kTestLaps = 3;
struct Lent { uint32_t event = 0, location = 0, laps = 0; };
Lent g_lent;
bool g_in_tap = false;
uint32_t g_label_state = 0xffffffffu;

std::mt19937& rng() {
    static std::mt19937 r{std::random_device{}()};
    return r;
}

// WorldTourHelper::Chapter: +8 listed, +0xe8 event count, +0x58 events. EventInfo: +4 type, +0x108 stars.
// (the test track raced solo - owner, 2026-12-20, Galactic Parade's bridges: "If you set the track to 'Sprint' i will be alone and itll be easier
// to record": while a test track is set, a finished HotLap event (solo, timed) is lent first; none finished - a SingleRace as before)
constexpr bool kTestSolo = true;
std::vector<uint32_t> finished_events(uint32_t type) {
    std::vector<uint32_t> out;
    for (uint32_t i = 0, n = ld32(kNumChapters); i < n; ++i) {
        const uint32_t ch = ld32(kChapters + 4 * i);
        if (!ch || !ld8(ch + 8)) continue;
        for (uint32_t k = 0, m = ld32(ch + 0xe8); k < m; ++k) {
            const uint32_t ev = ld32(ch + 0x58 + 4 * k);
            if (ev && ld32(ev + 4) == type && ld32(ev + 0x108) > 0) out.push_back(ev);
        }
    }
    return out;
}
std::vector<uint32_t> finished_races() {
    static const uint32_t kRace = sumohash("SingleRace");
    if (kTestSolo && test_track()) {
        static const uint32_t kHotLap = sumohash("HotLap");
        std::vector<uint32_t> solo = finished_events(kHotLap);
        static bool logged = false;
        if (!logged) { logged = true; host_log("[quickrace] solo test: " + std::to_string(solo.size()) + " finished HotLap events\n"); }
        if (!solo.empty()) return solo;
    }
    std::vector<uint32_t> out;
    for (uint32_t i = 0, n = ld32(kNumChapters); i < n; ++i) {
        const uint32_t ch = ld32(kChapters + 4 * i);
        if (!ch || !ld8(ch + 8)) continue;
        for (uint32_t k = 0, m = ld32(ch + 0xe8); k < m; ++k) {
            const uint32_t ev = ld32(ch + 0x58 + 4 * k);
            if (ev && ld32(ev + 4) == kRace && ld32(ev + 0x108) > 0) out.push_back(ev);
        }
    }
    return out;
}

// EconomyInfo: +4 racer hash, +8 in use, +9 / +0xa owned (as GetAllPurchasedEconomyChars). RacerInfo: +0x154 / +0x15a listed on mobile and in the
// front end. (Not RacerInfo +0x1f0: only a few racers have it, which left 3 of the owner's 12, 2026-11-04.)
std::vector<uint32_t> owned_racers(CPUState* c) {
    std::vector<uint32_t> out;
    const uint32_t arr = ld32(kEconomyChars);
    for (uint32_t i = 0, n = ld32(kNumEconomyChars); i < n; ++i) {
        const uint32_t e = ld32(arr + 4 * i);
        if (!e || !ld8(e + 8) || !(ld8(e + 9) || ld8(e + 0xa))) continue;
        const uint32_t hash = ld32(e + 4), r = guest_invoke(c, kGetRacer, {hash});
        if (r && ld8(r + 0x154) && ld8(r + 0x15a)) out.push_back(hash);
    }
    return out;
}

// Random, but every choice comes up once before any repeats, and never the same one twice running (owner, 2026-11-04: Skies, Afterburner,
// Skies; Knuckles twice). `seen` is this run's history, oldest first; a new round keeps only the last pick.
uint32_t pick_fresh(const std::vector<uint32_t>& all, std::vector<uint32_t>& seen) {
    const auto left = [&](const std::vector<uint32_t>& used) {
        std::vector<uint32_t> out;
        for (uint32_t v : all)
            if (std::find(used.begin(), used.end(), v) == used.end() && std::find(out.begin(), out.end(), v) == out.end()) out.push_back(v);
        return out;
    };
    std::vector<uint32_t> options = left(seen);
    if (options.empty()) {
        if (seen.size() > 1) seen.erase(seen.begin(), seen.end() - 1);
        options = left(seen);
        if (options.empty()) options = left({});
    }
    const uint32_t v = options[rng()() % options.size()];
    seen.push_back(v);
    return v;
}
std::vector<uint32_t> g_seen_tracks, g_seen_racers;

// Racer pool by cups (owner, 2026-11-29: 'still random, but it needs to scale with the difficulty after GPs ... always a competitive
// racer, the pool could shrink'): only racers ranked at least min(podium cups, 4) - 0 cups any, 1 D, 2 C, 3 B, 4 or more A - and,
// when no owned racer is that high yet, the best-ranked ones.
constexpr uint32_t kTopRank = 4;
std::vector<uint32_t> ranked_pool(CPUState* c, const std::vector<uint32_t>& racers, uint32_t cups, uint32_t& floor_out,
                                  std::vector<uint32_t>& ranks) {
    ranks.clear();
    uint32_t best = 0;
    for (uint32_t h : racers) {
        const uint32_t r = guest_invoke(c, kRatingRank, {h});
        ranks.push_back(r);
        best = std::max(best, r);
    }
    floor_out = std::min(std::min(cups, kTopRank), best);
    std::vector<uint32_t> out;
    for (size_t i = 0; i < racers.size(); ++i)
        if (ranks[i] >= floor_out) out.push_back(racers[i]);
    return out;
}

// GPInfo +0x10: best difficulty + 1, written only for a podium finish (cProgressUnlockHelpers::UnlockNextGPEvent).
bool arcade_cup_done() {
    for (uint32_t i = 0, m = ld32(kNumGPs); i < m; ++i) {
        const uint32_t gp = ld32(kGPs + 4 * i);
        if (gp && ld32(gp) == kArcadeCup) return ld32(gp + 0x10) > 0;
    }
    return false;
}
bool is_car_race(uint32_t ev) {
    const uint32_t s = ld32(ev + 0x4c);
    if (!s) return false;
    const char* v = reinterpret_cast<const char*>(g_guest_mem + s);
    return (v[0] == 'C' || v[0] == 'c') && (v[1] == 'a' || v[1] == 'A') && (v[2] == 'r' || v[2] == 'R') && v[3] == 0;
}
uint32_t podium_cups() {
    uint32_t n = 0;
    for (uint32_t i = 0, m = ld32(kNumGPs); i < m; ++i) {
        const uint32_t gp = ld32(kGPs + 4 * i);
        if (gp && ld32(gp + 0x10) > 0) ++n;
    }
    return n;
}

// checker (owner, 2026-11-20: after a while in the background, resume + quit to the menu left a black screen - capture 15166:
// the menu drawn, then the game's full-screen fader quad (prog 25, vertex colour only) at full black on top): every screen
// fade and front-end transition call, and the transition-finished answers when they change
template <void (*Orig)(CPUState*)>
void trans_log(CPUState* c, const char* what, bool result_changes_only) {
    const uint32_t a0 = c->r[0], a1 = c->r[1], a2 = c->r[2], a3 = c->r[3], lr = c->r[14];
    Orig(c);
    if (result_changes_only) {
        static std::map<std::string, uint32_t> last;
        auto it = last.find(what);
        if (it != last.end() && it->second == c->r[0]) return;
        last[what] = c->r[0];
    }
    float f2;
    std::memcpy(&f2, &a2, 4);
    char b[200];
    std::snprintf(b, sizeof b, "[fade] %s: this %08x args %08x %08x(%.3g) %08x from %08x -> %08x\n", what, a0, a1, a2, f2, a3, lr, c->r[0]);
    host_log(b);
}
void trans_003fc238(CPUState* c) { trans_log<fn_003fc238_orig>(c, "fade", false); }
void trans_0048aa70(CPUState* c) { trans_log<fn_0048aa70_orig>(c, "start", false); }
void trans_0048abb8(CPUState* c) { trans_log<fn_0048abb8_orig>(c, "finished?", true); }
void trans_0048abe4(CPUState* c) { trans_log<fn_0048abe4_orig>(c, "finish", false); }
void trans_0048ac54(CPUState* c) { trans_log<fn_0048ac54_orig>(c, "kill", false); }
void trans_0049ad64(CPUState* c) { trans_log<fn_0049ad64_orig>(c, "request", false); }
void trans_0045f5ec(CPUState* c) { trans_log<fn_0045f5ec_orig>(c, "scene start", false); }
void trans_0045f6c0(CPUState* c) { trans_log<fn_0045f6c0_orig>(c, "scene finished?", true); }

// checker (owner, 2026-11-20: three launches crashed at a World Tour start - bus error at guest 0 in
// ciOSStartGame::WorldTourStart, right after the opponents were chosen; the log did not say which event): the event about to
// start - chapter / event (cFrontEndManager +0xb0 / +0xb4), its type, track (Location) and laps, the racer and the opponent pool
void world_tour_start(CPUState* c) {
    const uint32_t self = c->r[0], lr = c->r[14];
    const uint32_t mgr = ld32(kFrontEnd);
    const uint32_t chi = mgr ? ld32(mgr + 0xb0) : 0xffffffffu, evi = mgr ? ld32(mgr + 0xb4) : 0xffffffffu;
    const uint32_t ch = chi < ld32(kNumChapters) ? ld32(kChapters + 4 * chi) : 0;
    const uint32_t ev = ch && evi < ld32(ch + 0xe8) ? ld32(ch + 0x58 + 4 * evi) : 0;
    char b[220];
    std::snprintf(b, sizeof b, "[wtstart] chapter %d event %d (chapter %08x event %08x): type %08x track %08x laps %u, racer %08x\n",
                  (int)chi, (int)evi, ch, ev, ev ? ld32(ev + 4) : 0, ev ? ld32(ev + 0x18) : 0, ev ? ld32(ev + 0x24) : 0,
                  ld32(kSelectedRacer));
    host_log(b);
    c->r[0] = self;
    c->r[14] = lr;
    fn_004c6c80_orig(c);
    host_log("[wtstart] done\n");
}

// ciOSMainMenu::Finish(): checks in the game's order, [this+0x1c] (info strip), [this+0x24] (info-strip jump), [this+0x28] (direct start),
// then [this+0x20] (the bubble).
void main_finish(CPUState* c) {
    const uint32_t self = c->r[0], lr = c->r[14];
    if (ld32(self + 0x1c) != 0 || ld32(self + 0x24) != 0xffffffffu || ld8(self + 0x28) != 0 || ld32(self + 0x20) != kBubbleState)
        return fn_004c3d80_orig(c);
    const std::vector<uint32_t> races = finished_races(), racers = owned_racers(c);
    char b[230];
    if (races.empty() || racers.empty()) {
        std::snprintf(b, sizeof b, "[quickrace] nothing to pick: %zu races, %zu racers\n", races.size(), racers.size());
        host_log(b);
        c->r[0] = self;
        c->r[14] = lr;
        return fn_004c3d80_orig(c);
    }
    std::vector<uint32_t> tracks;  // EventInfo +0x18: Location, several events can share a track
    for (uint32_t e : races) tracks.push_back(ld32(e + 0x18));
    std::vector<uint32_t> cars;
    for (uint32_t e : races)
        if (is_car_race(e)) cars.push_back(e);
    if (arcade_cup_done() && !cars.empty()) tracks.push_back(kOutrun);
    const uint32_t track = test_track() ? test_track() : pick_fresh(tracks, g_seen_tracks);
    std::vector<uint32_t> on_track;
    for (uint32_t e : races)
        if (ld32(e + 0x18) == track) on_track.push_back(e);
    if (test_track() && on_track.empty()) {  // the test track with no finished race of its own: one lent to it
        // (a car race, as Outrun Bay's - owner, 2026-12-17: "we are boats again": the lent event keeps its vehicle (EventInfo +0x4c);
        // the boat starts were chapter 1 event 6 / chapter 3 event 1, the car starts 1-1 / 1-8 / 4-10 - not the PC PVS of 2026-12-17)
        const std::vector<uint32_t>& from = cars.empty() ? races : cars;
        const uint32_t e = from[rng()() % from.size()];
        g_lent = {e, ld32(e + 0x18), ld32(e + 0x24)};
        st32(e + 0x18, test_track());
        st32(e + 0x24, kTestLaps);
        on_track = {e};
        host_log("[quickrace] test track, as a lent finished race\n");
    } else if (track == kOutrun) {  // a finished car race, lent to Outrun Bay for this race
        const uint32_t e = cars[rng()() % cars.size()];
        g_lent = {e, ld32(e + 0x18), ld32(e + 0x24)};
        st32(e + 0x18, kOutrun);
        st32(e + 0x24, kOutrunLaps);
        on_track = {e};
        host_log("[quickrace] Outrun Bay, as a finished car race\n");
    }
    const uint32_t cups = podium_cups();
    uint32_t rank_floor = 0;
    std::vector<uint32_t> ranks;
    const std::vector<uint32_t> pool = ranked_pool(c, racers, cups, rank_floor, ranks);
    const uint32_t ev = on_track[rng()() % on_track.size()];
    static const bool any = std::getenv("SAART_TEST_ANY") != nullptr;  // (the Mac bench: a racer the save does not own yet)
    const bool test_racer = test_track() && (any || std::find(racers.begin(), racers.end(), test_racer_hash()) != racers.end());
    const uint32_t racer = test_racer ? test_racer_hash() : pick_fresh(pool, g_seen_racers);
    if (test_track()) {
        std::snprintf(b, sizeof b, "[quickrace] test track %08x, racer %08x%s\n", test_track(), racer, test_racer ? " (test racer)" : " (test racer not owned)");
        host_log(b);
    }
    const uint32_t difficulty = cups < kExpert ? cups : kExpert;
    const uint32_t mgr = ld32(kFrontEnd), profile = ld32(kProfile);
    g_saved = {true, ld32(mgr + 0xb0), ld32(mgr + 0xb4), ld32(kSelectedRacer), ld32(profile + 0x65c)};
    st32(mgr + 0xb0, ld32(ev + 0x10c) - 1);  // as cFrontEndManager::WorldTourSetCurrent
    st32(mgr + 0xb4, ld32(ev + 0x110) - 1);
    st32(kSelectedRacer, racer);
    st32(profile + 0x65c, difficulty);
    std::snprintf(b, sizeof b, "[quickrace] chapter %u event %u of %zu races, racer %08x of %zu (%zu at rank %c or up), %u podium cups: difficulty %u\n",
                  ld32(ev + 0x10c), ld32(ev + 0x110), races.size(), racer, racers.size(), pool.size(), "EDCBA"[rank_floor], cups, difficulty);
    host_log(b);
    std::string names = "[quickrace] racers:";
    for (size_t i = 0; i < racers.size(); ++i) {
        const uint32_t ri = guest_invoke(c, kGetRacer, {racers[i]});
        names += ' ';
        names += reinterpret_cast<const char*>(g_guest_mem + ld32(ri + 0x10));
        names += '=';
        names += "EDCBA"[std::min(ranks[i], kTopRank)];
    }
    names += '\n';
    host_log(names.c_str());
    st8(self + 0x28, 1);
    c->r[0] = self;
    c->r[14] = lr;
    fn_004c3d80_orig(c);
    st32(mgr + 0x124, 2);
}

bool g_force_locked = false;  // the locked popup lent to the Mobile Tour (mobile_tour_locked_popup)
void multiplayer_unlocked(CPUState* c) {
    if (g_force_locked) {
        c->r[0] = 0;
        c->r[15] = c->r[14];
        return;
    }
    if (!g_in_tap) return fn_004c0398_orig(c);
    c->r[0] = 1;
    c->r[15] = c->r[14];
}

// ciOSConfig::Finish(): back from the race. Mode 1 goes to the main menu, unless the ending has to play first.
void config_finish(CPUState* c) {
    if (g_lent.event) {  // the lent race's own track and laps back
        st32(g_lent.event + 0x18, g_lent.location);
        st32(g_lent.event + 0x24, g_lent.laps);
        g_lent = Lent{};
    }
    if (g_saved.active) {
        g_saved.active = false;
        const uint32_t mgr = ld32(kFrontEnd), profile = ld32(kProfile);
        st32(mgr + 0xb0, g_saved.chapter);
        st32(mgr + 0xb4, g_saved.event);
        st32(kSelectedRacer, g_saved.racer);
        st32(profile + 0x65c, g_saved.difficulty);
        if (ld32(kSceneTransition) != kCreditsTransition) st32(mgr + 0x124, 1);
        char b[90];
        std::snprintf(b, sizeof b, "[quickrace] back from the race, transition %u\n", ld32(kSceneTransition));
        host_log(b);
    }
    fn_0044e288_orig(c);
}

}  // namespace

// From overrides.cpp's main menu tap: nothing finished yet, nothing happens. The bubble's unlock check is the multiplayer item's, skipped here only.
void quick_race_tap(CPUState* c) {
    if (c->r[1] != kBubbleArea) return fn_004c03c8_orig(c);
    if (finished_races().empty()) {
        host_log("[quickrace] no finished race yet\n");
        c->r[15] = c->r[14];
        return;
    }
    g_in_tap = true;
    fn_004c03c8_orig(c);
    g_in_tap = false;
}

// From overrides.cpp's ciOSMainMenu::PreUpdate: the bubble's label and icon, again whenever the scene moves on (its objects appear during
// the first states).
void quick_race_menu(CPUState* c, uint32_t menu) {
    const uint32_t state = ld32(menu + 8);
    if (state == g_label_state) return;
    g_label_state = state;
    const uint32_t sm = guest_invoke(c, kGetSceneManager, {});
    guest_invoke(c, kChangeText, {sm, kLabelObject, runtime_text("QUICK\nRACE")});
    guest_invoke(c, kSetTexture, {sm, kIconObject, sumohash("saartplus_quick_race_flag")});
}

// The MOBILE TOUR bubble tapped while locked (owner, 2026-11-09: 'the way locked multiplayer used to work'): the main
// menu's own locked-mode popup - its multiplayer branch (area 0x71) posts it with the multiplayer economy item's
// how-to-unlock title / text (EconomyInfo +0x7c / +0x80) - with those two lent our keys (tools/saartplus_build.py
// MOBILE_TOUR_LOCKED_TEXTS) and the mode reported locked for the call.
constexpr uint32_t kMultiplayerItem = 0x004c0330;  // FeGameDatabaseHelpers::GetMultiplayerModeEconomyItem()
void mobile_tour_locked_popup(CPUState* c, uint32_t menu) {
    const uint32_t item = guest_invoke(c, kMultiplayerItem, {}), lr = c->r[14];
    if (!item) return;
    const uint32_t title = ld32(item + 0x7c), text = ld32(item + 0x80);
    st32(item + 0x7c, sumohash("SAARTPLUS_MOBILE_TOUR_LOCKED_TITLE"));
    st32(item + 0x80, sumohash("SAARTPLUS_MOBILE_TOUR_LOCKED_DESC"));
    g_force_locked = true;
    c->r[0] = menu, c->r[1] = kBubbleArea, c->r[14] = lr;
    fn_004c03c8_orig(c);
    g_force_locked = false;
    st32(item + 0x7c, title);
    st32(item + 0x80, text);
    c->r[15] = lr;
}

bool quick_race_active() { return g_saved.active; }  // (autorace.cpp: the QUICK RACE AI setting)
bool quick_race_test_pole() { return g_saved.active && test_track() != 0; }  // (owner, 2026-12-20: "put me in first at start" - test track only)
// No AI drive on the Shibuya test track (owner, 2026-12-17: "Turn off AI drive on this map so i can properly drive up to and tap broken
// areas" - the QUICK RACE AI setting stays as it is for the other tracks)
// (2026-12-18, owner: "add the fps counter AI drive" - the setting decides again, toggled live by a long press on the FPS counter)
bool quick_race_manual_track() { return false; }  // (AI drive off in Quick Race - owner, 2026-12-18: "disable ai drive so i can scour the map"; 2026-12-17 "turn ai drive back on": false)

void quick_race_install() {
    override_fn_004c3d80 = main_finish;
    override_fn_004c6c80 = world_tour_start;
    override_fn_003fc238 = trans_003fc238;
    override_fn_0048aa70 = trans_0048aa70;
    override_fn_0048abb8 = trans_0048abb8;
    override_fn_0048abe4 = trans_0048abe4;
    override_fn_0048ac54 = trans_0048ac54;
    override_fn_0049ad64 = trans_0049ad64;
    override_fn_0045f5ec = trans_0045f5ec;
    override_fn_0045f6c0 = trans_0045f6c0;

    override_fn_004c0398 = multiplayer_unlocked;
    override_fn_0044e288 = config_finish;
}

}  // namespace guest
