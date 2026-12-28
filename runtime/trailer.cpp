// Trailer tools: see trailer.h. The same file in SAART and SAART+ (only game functions both have).
//
// NO RIVALS: the race's GameConfig loses its other cars before the game builds the race (the player first, one car).
//
// PATH: RECORD writes the player's drive (whoever drives: a person or the AI) on each track to Documents/paths/<track>.path;
// PLAY moves the racer along it. An AI alone cannot drive two apps alike: it steers from random line changes, and SAART+ has other car
// speeds and road surfaces. So at the end of every physics step (Racer::OnPostIntegrate, before cameras and triggers look) the vehicle's
// body gets the recorded position, rotation and speeds for the race clock - the clock on the screen (RaceHandler::m_RaceTime) - and the
// controls get the recorded inputs, so wheels, drifts, boosts and stunts follow. The gates change the vehicle as in any race.
#include "trailer.h"

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#include "gl_bridge.h"
#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" {
void fn_00583010_orig(CPUState* c);
extern void (*override_fn_00583010)(CPUState* c);
void fn_00589c3c_orig(CPUState* c);
extern void (*override_fn_00589c3c)(CPUState* c);
void fn_00573cd0_orig(CPUState* c);
void fn_004dd3d8_orig(CPUState* c);
void fn_00521dc0_orig(CPUState* c);
extern void (*override_fn_00521dc0)(CPUState* c);
void fn_0053a5f4_orig(CPUState* c);
extern void (*override_fn_0053a5f4)(CPUState* c);
void fn_0057b418_orig(CPUState* c);
extern void (*override_fn_0057b418)(CPUState* c);
extern void (*override_fn_004dd3d8)(CPUState* c);
}

namespace guest {
void gl_note_player_driving();
namespace trailer {
namespace {

// guest addresses = ELF + 0x10000
constexpr uint32_t kSwitchToAI = 0x005736bc;        // Racer::SwitchToAIControl()
constexpr uint32_t kIsUnderAI = 0x00576eac;         // Racer::IsUnderAiControl() const
constexpr uint32_t kSetPhysTransform = 0x00597eb0;  // SlBody::SetPhysTransform(SlMatrix4 const&) (SetWorldTransform adds the centre of mass: the car floated)
constexpr uint32_t kCanRacerPause = 0x00504a24, kIsPaused = 0x00504964, kStartPause = 0x0050be4c;  // PauseHandler: (Racer*), (), (int racer, 1, ..)
constexpr uint32_t kHideObject = 0x0053a090;        // HUD::HideObject(HUD instance, HUD::ObjectID, 1)
constexpr uint32_t kRaceComplete = 0x00458760;      // RacerStats::GetIsMyRaceComplete()
constexpr uint32_t kGameConfig = 0x00a62114;        // GameManager::m_GameConfig: +4 TrackInfo*, +0xc cars, +0x10 AI cars
constexpr uint32_t kRaceTime = 0x00a6384c + 4;      // RaceHandler::m_RaceTime: +4 the seconds since GO
constexpr uint32_t kDriveMode = 0x9d88, kStats = 0x9df8;  // Racer: 0 car, 1 boat, 2 plane; RacerStats*

struct Sample {  // 32-bit fields only: the file is an array of these
    float t;
    uint32_t mode;
    float m[12];      // the body's physics matrix: three axes, position
    float lin[3], ang[3];
    uint32_t in[9];   // the vehicle's input words (input_words)
    int32_t stunt;    // a stunt asked for since the last sample, -1 none
    float cam[15];    // the chase camera after this step: eye, target, up (4 each), field of view, near, far; [12] 0 = none
};
struct Header {
    char magic[8];
    uint32_t track, size, count, zero;
};
constexpr char kMagic[8] = {'S', 'A', 'P', 'A', 'T', 'H', '2', 0};

float f32(uint32_t u) { float f; std::memcpy(&f, &u, 4); return f; }
uint32_t u32(float f) { uint32_t u; std::memcpy(&u, &f, 4); return u; }
void log(const std::string& s) { host_log("[trailer] " + s + "\n"); }

Settings g_set;
bool g_set_read = false;
std::string docs() { return host_config().run_dir + "/.."; }

uint32_t g_player = 0, g_track = 0, g_scratch = 0;
std::vector<Sample> g_path;
size_t g_at = 0;            // playback: the sample last passed
double g_t = 0;             // the physics steps' own clock, held to the race clock
int g_mode = 0;             // this race: 0 nothing, 1 record, 2 play (chosen as the race is built)
bool g_done = false, g_kept_old = false;
int g_stunt = -1;           // asked for since the last sample
double g_saved_t = 0, g_logged_t = 0;
bool g_replaying_stunt = false;
float g_w = 0;              // playback: how far from sample g_at to the next
float g_off_max = 0;        // playback: how far a step's own physics left the path

std::string track_file(const char* ext) {
    char b[32];
    std::snprintf(b, sizeof b, "/paths/%08x%s", g_track, ext);
    return docs() + b;
}
uint32_t body_of(uint32_t racer) {
    const uint32_t m = ld32(racer + kDriveMode);
    return m == 1 ? ld32(racer + 0x27c8) : m == 2 ? ld32(racer + 0x4f18) : ld32(racer + 0x78);
}
// where Racer::HandleInputAccel / Brake / Drift / HandBrake / Steer / FlightStick leave the controls, by vehicle
int input_words(uint32_t body, uint32_t mode, uint32_t* at) {
    int n = 0;
    if (mode == 1) {
        for (uint32_t o : {0x4e4u, 0x4e8u, 0x4ecu, 0x4f0u, 0x524u}) at[n++] = body + o;
    } else {
        const uint32_t p = ld32(body + (mode == 2 ? 0x2ecu : 0x318u));
        if (!p) return 0;
        const uint32_t from = mode == 2 ? 0x18u : 0x20u, to = mode == 2 ? 0x2cu : 0x40u;
        for (uint32_t o = from; o <= to; o += 4) at[n++] = p + o;
    }
    return n;
}

void write_path() {
    std::error_code ec;
    std::filesystem::create_directories(docs() + "/paths", ec);
    const std::string to = track_file(".path"), tmp = to + ".tmp";
    {
        std::ofstream f(tmp, std::ios::binary);
        Header h{};
        std::memcpy(h.magic, kMagic, 8);
        h.track = g_track, h.size = sizeof(Sample), h.count = (uint32_t)g_path.size();
        f.write((const char*)&h, sizeof h);
        f.write((const char*)g_path.data(), (std::streamsize)(g_path.size() * sizeof(Sample)));
        if (!f) return log("could not write " + tmp);
    }
    if (!g_kept_old) std::filesystem::rename(to, track_file(".previous"), ec), g_kept_old = true;  // (the take before this one)
    std::filesystem::rename(tmp, to, ec);
    g_saved_t = g_path.empty() ? 0 : g_path.back().t;
}
bool read_path() {
    std::ifstream f(track_file(".path"), std::ios::binary);
    Header h{};
    if (!f.read((char*)&h, sizeof h) || std::memcmp(h.magic, kMagic, 8) != 0 || h.size != sizeof(Sample) || h.count < 2 || h.count > 200000) return false;
    g_path.resize(h.count);
    if (f.read((char*)g_path.data(), (std::streamsize)(h.count * sizeof(Sample)))) return true;
    g_path.clear();
    return false;
}

void take_start() {  // a race built, or restarted
    g_at = 0, g_t = 0, g_done = false, g_kept_old = false, g_stunt = -1, g_saved_t = g_logged_t = 0, g_off_max = 0;
    if (g_mode == 1) g_path.clear();
}
void race_built() {
    const uint32_t ti = ld32(kGameConfig + 4);
    g_track = ti ? ld32(ti) : 0;
    g_player = 0;
    g_path.clear();
    g_mode = g_track ? (int)std::lround(settings().path) : 0;
    take_start();
    char b[160];
    std::snprintf(b, sizeof b, "race on track %08x: cars %u, path %s, AI drives %d", g_track, ld32(kGameConfig + 0xc),
                  g_mode == 1 ? "recorded" : g_mode == 2 ? "played" : "off", settings().ai_drives);
    log(b);
    if (g_mode == 2) {
        if (read_path()) log(std::to_string(g_path.size()) + " samples, " + std::to_string(g_path.back().t) + " s");
        else g_mode = 0, log("no recorded path for this track (" + track_file(".path") + "): drive it with PATH on RECORD first");
    }
}

void record(CPUState* c, uint32_t racer, uint32_t body) {
    if (g_done || f32(ld32(kRaceTime)) <= 0) return;
    Sample s{};
    s.t = (float)g_t;
    s.mode = ld32(racer + kDriveMode);
    for (int r = 0; r < 4; ++r)
        for (int k = 0; k < 3; ++k) s.m[3 * r + k] = f32(ld32(body + 0xf0 + 16 * r + 4 * k));
    for (int k = 0; k < 3; ++k) s.lin[k] = f32(ld32(body + 0x180 + 4 * k)), s.ang[k] = f32(ld32(body + 0x190 + 4 * k));
    uint32_t at[9];
    const int n = input_words(body, s.mode, at);
    for (int k = 0; k < n; ++k) s.in[k] = ld32(at[k]);
    s.stunt = g_stunt, g_stunt = -1;
    if (!g_path.empty() && s.t <= g_path.back().t) return;
    g_path.push_back(s);
    const uint32_t stats = ld32(racer + kStats);
    if (stats && s.t > 5 && guest_invoke(c, kRaceComplete, {stats})) {
        g_done = true;
        write_path();
        log("recorded: " + std::to_string(g_path.size()) + " samples, " + std::to_string(s.t) + " s, the finish reached");
    } else if (s.t > g_saved_t + 10) {  // (kept as it goes: the race may be left any time)
        write_path();
    }
}

void play(CPUState* c, uint32_t racer, uint32_t body) {
    if (g_done || g_path.size() < 2) return;
    const float t = f32(ld32(kRaceTime)) > 0 ? (float)g_t : g_path[0].t;  // (before GO: held on the recorded start)
    if (t > g_path.back().t) {
        g_done = true;
        return log("path finished at " + std::to_string(t) + " s");
    }
    while (g_at + 2 < g_path.size() && g_path[g_at + 1].t <= t) {
        ++g_at;
        const int st = g_path[g_at].stunt;
        if (st >= 0) {
            CPUState keep = *c;
            c->r[0] = racer, c->r[1] = (uint32_t)st;
            g_replaying_stunt = true;
            fn_00573cd0_orig(c);
            g_replaying_stunt = false;
            *c = keep;
        }
    }
    const Sample &a = g_path[g_at], &b = g_path[g_at + 1];
    float w = b.t > a.t ? std::fmin(1.0f, std::fmax(0.0f, (t - a.t) / (b.t - a.t))) : 0.0f, jump = 0, m[12];
    for (int k = 0; k < 3; ++k) jump += (b.m[9 + k] - a.m[9 + k]) * (b.m[9 + k] - a.m[9 + k]);
    if (a.mode != b.mode || jump > 25.0f) w = w < 1.0f ? 0.0f : 1.0f;  // a teleport or a new vehicle: no in-between
    g_w = w;
    for (int k = 0; k < 12; ++k) m[k] = a.m[k] + (b.m[k] - a.m[k]) * w;
    for (int r = 0; r < 3; ++r) {  // (steps of 1/60 s: the blended axes only need their length back)
        float* v = m + 3 * r;
        const float l = std::sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
        if (l > 1e-6f) for (int k = 0; k < 3; ++k) v[k] /= l;
    }
    float off = 0;
    for (int k = 0; k < 3; ++k) { const float d = m[9 + k] - f32(ld32(body + 0x120 + 4 * k)); off += d * d; }
    g_off_max = std::fmax(g_off_max, std::sqrt(off));
    if (!g_scratch) g_scratch = (runtime_alloc(80) + 15u) & ~15u;
    for (int r = 0; r < 4; ++r) {
        for (int k = 0; k < 3; ++k) st32(g_scratch + 16 * r + 4 * k, u32(m[3 * r + k]));
        st32(g_scratch + 16 * r + 12, r == 3 ? 0x3f800000u : 0u);
    }
    guest_invoke(c, kSetPhysTransform, {body, g_scratch});
    for (int k = 0; k < 3; ++k) {
        st32(body + 0x180 + 4 * k, u32(a.lin[k] + (b.lin[k] - a.lin[k]) * w));
        st32(body + 0x190 + 4 * k, u32(a.ang[k] + (b.ang[k] - a.ang[k]) * w));
    }
    if (t > g_logged_t + 10) {
        g_logged_t = t;
        char s[200];
        std::snprintf(s, sizeof s, "playing %.1f s: at %.1f %.1f %.1f, vehicle %u (recorded %u), a step's physics up to %.2f off", t, m[9], m[10], m[11],
                      ld32(racer + kDriveMode), a.mode, g_off_max);
        log(s);
        g_off_max = 0;
    }
}

void post_integrate(CPUState* c) {  // Racer::OnPostIntegrate(float dt), once per car and physics step
    const uint32_t racer = c->r[0], dt = c->r[1], lr = c->r[14];
    if (racer && racer == g_player && (g_mode || settings().ai_drives)) {
        if (settings().ai_drives) gl_note_player_driving();  // (the button opacity: the human controls do not run then)
        const uint32_t body = body_of(racer);
        if (g_mode && body) {
            const double clock = f32(ld32(kRaceTime));
            if (clock + 1.0 < g_t) take_start(), log("race restarted");
            g_t += f32(dt);
            if (std::fabs(g_t - clock) > 0.05) g_t = clock;
            if (static const char* shots = std::getenv("SAART_SHOTS_AT"); shots) {  // (Mac bench: pictures at these seconds of the race clock)
                static const char* at = shots;
                char* end = nullptr;
                const double s = *at ? std::strtod(at, &end) : 1e9;
                if (g_t >= s) {
                    gl_request_screenshot(gl_frame_count() + 1, docs() + "/logs/at_" + std::to_string((int)std::lround(s * 10)) + ".png");
                    at = *end == ',' ? end + 1 : end;
                }
            }
            if (g_mode == 1) record(c, racer, body);
            else play(c, racer, body);
        }
        c->r[0] = racer, c->r[1] = dt, c->r[14] = lr;
    }
    fn_00583010_orig(c);
}

// GameCameraChase::OnUpdate(float), once per physics step after the cars': its result is the SlCameraInfo at +0x10. Its smoothing, shake and
// zoom depend on the car's forces and boosts, which differ a little between the apps, so the recorded view is played too.
void chase_camera(CPUState* c) {
    const uint32_t cam = c->r[0], lr = c->r[14];
    fn_004dd3d8_orig(c);
    if (!g_mode || g_done || !cam || !g_player || g_path.empty() || ld32(cam + 0x820) != g_player || f32(ld32(kRaceTime)) <= 0) return;
    if (g_mode == 1) {
        for (int k = 0; k < 15; ++k) g_path.back().cam[k] = f32(ld32(cam + 0x10 + 4 * k));
    } else if (g_at + 1 < g_path.size() && g_path[g_at].cam[12] > 0) {
        const Sample &a = g_path[g_at], &b = g_path[g_at + 1];
        float jump = 0;
        for (int k = 0; k < 3; ++k) jump += (b.cam[k] - a.cam[k]) * (b.cam[k] - a.cam[k]);
        const float w = b.cam[12] <= 0 || jump > 25.0f ? 0.0f : g_w;  // (a cut)
        for (int k = 0; k < 15; ++k) st32(cam + 0x10 + 4 * k, u32(a.cam[k] + (b.cam[k] - a.cam[k]) * w));
    }
    c->r[14] = lr;
}

// The pause button is read by the player's own controls, which do not run while the AI drives: a tap on it then starts the game's pause here.
int64_t ms_now() { return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
std::atomic<int64_t> g_pause_tap{0}, g_human_ms{0};
// HUDObject_Position::Update(float), every frame before the HUD is drawn: its placement and lap pieces hidden again after it (the
// game shows them at each change); +0x14 created, +0xc the HUD instance
void place_update(CPUState* c) {
    const uint32_t self = c->r[0];
    fn_0053a5f4_orig(c);
    if (!settings().hide_place || !ld32(self + 0x14)) return;
    const uint32_t r0 = c->r[0], lr = c->r[14], pc = c->r[15], hud = ld32(self + 0xc);
    guest_invoke(c, kHideObject, {hud, 0, 1});
    guest_invoke(c, kHideObject, {hud, ld32(self + 0x18), 1});  // (+0x18: its main object, the ring)
    for (uint32_t id = 0x110; id <= 0x11d; ++id) guest_invoke(c, kHideObject, {hud, id, 1});
    c->r[0] = r0, c->r[14] = lr, c->r[15] = pc;
}
void pause_update(CPUState* c) {  // PauseHandler::Update(), every frame
    const int64_t tap = g_pause_tap.exchange(0), now = ms_now();
    if (tap && now - tap < 500 && g_player && now - g_human_ms > 500 && ld32(kGameConfig + 0xc)) {
        const uint32_t self = c->r[0], lr = c->r[14];
        if (guest_invoke(c, kCanRacerPause, {self, g_player}) && !guest_invoke(c, kIsPaused, {self}))
            guest_invoke(c, kStartPause, {self, ld32(g_player + 0x1c), 1});
        c->r[0] = self, c->r[14] = lr;
    }
    fn_00521dc0_orig(c);
}

// Racer::RequestLocalRespot(int, int, int): on a played path the path decides where the car is (a respawn while recording is part of it), not
// this app's idea of the track's edges
void (*g_respot_before)(CPUState*) = nullptr;  // (SAART+ has an override of its own)
void request_respot(CPUState* c) {
    if (g_mode == 2 && !g_done && g_path.size() > 1 && c->r[0] == g_player && f32(ld32(kRaceTime)) > 0) {
        static uint64_t told = 0;
        if (gl_frame_count() > told + 300) told = gl_frame_count(), log("respawn asked at " + std::to_string(g_t) + " s: left out, the path is played");
        c->r[15] = c->r[14];
        return;
    }
    if (g_respot_before) g_respot_before(c);
    else fn_0057b418_orig(c);
}

void start_game(CPUState* c) {  // RaceHandler::StartGame(GameConfig*)
    remove_rivals(c->r[0]);
    race_built();
    fn_00589c3c_orig(c);
}

}  // namespace

Settings& settings() {
    if (!g_set_read) {
        g_set_read = true;
        std::ifstream f(docs() + "/trailer.txt");
        std::string k;
        float v;
        while (f >> k >> v) {
            if (k == "no_rivals") g_set.no_rivals = v != 0;
            else if (k == "ai_drives") g_set.ai_drives = v != 0;
            else if (k == "hide_place") g_set.hide_place = v != 0;
            else if (k == "path" && v >= 0 && v <= 2) g_set.path = v;
        }
    }
    return g_set;
}
void save() {
    const Settings& s = settings();
    std::ofstream(docs() + "/trailer.txt") << "no_rivals " << s.no_rivals << "\nai_drives " << s.ai_drives << "\nhide_place " << s.hide_place << "\npath " << s.path << "\n";
}

// GameConfig: car i at +0x24 (RacerInfo*), +0x44 (control type, 7 = AI), +0x64, +0x84, each + 4 i
void remove_rivals(uint32_t cfg) {
    if (!settings().no_rivals || !cfg) return;
    const uint32_t n = ld32(cfg + 0xc);
    if (n < 2 || n > 8) return;
    uint32_t me = n;
    for (uint32_t i = 0; i < n; ++i)
        if (ld32(cfg + 0x44 + 4 * i) - 7u > 2u) { me = i; break; }
    if (me == n) return;
    for (uint32_t o : {0x24u, 0x44u, 0x64u, 0x84u}) st32(cfg + o, ld32(cfg + o + 4 * me));
    for (uint32_t i = 1; i < n; ++i) st32(cfg + 0x24 + 4 * i, 0), st32(cfg + 0x44 + 4 * i, 7), st32(cfg + 0x64 + 4 * i, 0), st32(cfg + 0x84 + 4 * i, 0xffffffffu);
    st32(cfg + 0xc, 1);
    st32(cfg + 0x10, 0);
    log("no rivals: " + std::to_string(n) + " cars -> the player's (slot " + std::to_string(me) + ")");
}

bool playing() { return g_mode == 2; }

void before_human_controls(CPUState* c, uint32_t racer) {
    if (!racer) return;
    g_player = racer, g_human_ms = ms_now();
    if (!settings().ai_drives || g_mode == 2) return;
    static uint64_t next = 0;
    const uint64_t f = gl_frame_count();
    if (f < next) return;
    next = f + 60;
    const uint32_t r0 = c->r[0], lr = c->r[14];
    if (!guest_invoke(c, kIsUnderAI, {racer})) guest_invoke(c, kSwitchToAI, {racer}), log("the AI drives the player's racer");
    c->r[0] = r0, c->r[14] = lr;
}
void after_human_controls(CPUState*, uint32_t racer) {
    if (g_mode != 2 || g_done || !racer || g_path.size() < 2 || f32(ld32(kRaceTime)) <= 0) return;
    const uint32_t body = body_of(racer), mode = ld32(racer + kDriveMode);
    const Sample& s = g_path[g_at];
    if (!body || s.mode != mode) return;
    uint32_t at[9];
    const int n = input_words(body, mode, at);
    for (int k = 0; k < n; ++k) st32(at[k], s.in[k]);
}
void touch(int action, float x, float y) {
    if (action == 0 && x > 0.84f && y < 0.24f) g_pause_tap = ms_now();
}
void stunt_input(uint32_t racer, uint32_t dir) {
    if (g_mode == 1 && racer == g_player && !g_replaying_stunt && (int32_t)dir >= 0 && dir < 8) g_stunt = (int)dir;
}

void install() {
    settings();
    std::error_code ec;
    std::filesystem::create_directories(docs() + "/paths", ec);  // (there from the start, to copy a path into with the Files app)
    override_fn_00583010 = post_integrate;
    override_fn_00589c3c = start_game;
    override_fn_004dd3d8 = chase_camera;
    override_fn_00521dc0 = pause_update;
    override_fn_0053a5f4 = place_update;
    g_respot_before = override_fn_0057b418;
    override_fn_0057b418 = request_respot;
}

}  // namespace trailer
}  // namespace guest
