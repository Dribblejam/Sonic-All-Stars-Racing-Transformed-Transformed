// In-game settings screen for the port's own options (HostConfig::settings), built from the game's own UI.
//
// Entry: the Options menu's "SOCIAL OPTIONS" bubble (Facebook / Twitter sign-in; networking is stubbed, so it had
// nothing to offer) is relabelled "EXTRA OPTIONS", and selecting it opens the game's control-settings screen
// (ciOSOptionsControlSettings, scene CONTROLS_MENU: the YES/NO rows and the < value > selector) in "port mode".
// In port mode that screen shows six pages of our settings instead of the controller settings (opts() / kPages:
// GRAPHICS, PERFORMANCE, SCREEN, COLOUR, BRIGHTNESS, LIGHTING); rows 1-3 are YES/NO (a page may leave some
// blank), rows 4-5 a < value > choice. The panel button under the icon (CONTROLS in the original) switches pages; back
// returns to the Options menu. Every change is stored at once (HostConfig::save_value); most apply at once, the rest at
// the next launch, and then the info-strip header reads RESTART TO APPLY instead of the page name. The screen object's
// own fields (the player's control settings, written back to the profile when the screen closes) are never touched, so
// the player's controller settings stay as they were.
//
// How it is done: overrides of the screen's OverrideInfo (draws the rows), TouchMenu_AreaReleased (input) and
// Finish (where to go next), active only for the screen object created here; ciOSOptions::PreUpdate (relabels the
// bubble) and ciOSOptions::Finish (opens the screen); and SiffTextManager::GetString, which serves our strings for
// our own text keys so the labels render in the game's font. Analysis: analysis/settings_screen.md.
#include <cmath>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

#include "gl_fps.h"
#include "host_config.h"
#include "gl_bridge.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" {
void fn_004a2c88_orig(CPUState* c);
extern void (*override_fn_004a2c88)(CPUState* c);
void fn_004c4564_orig(CPUState* c);
extern void (*override_fn_004c4564)(CPUState* c);
void fn_004a3ccc_orig(CPUState* c);
extern void (*override_fn_004a3ccc)(CPUState* c);
void fn_004a456c_orig(CPUState* c);
extern void (*override_fn_004a456c)(CPUState* c);
void fn_004c4a0c_orig(CPUState* c);
void fn_004a4140_orig(CPUState* c);
extern void (*override_fn_004a4140)(CPUState* c);
extern void (*override_fn_004c4a0c)(CPUState* c);
void fn_0075e038_orig(CPUState* c);
extern void (*override_fn_0075e038)(CPUState* c);
}

namespace guest {
namespace {

// ---- game functions (guest addresses = ELF vaddr + 0x10000) ----
constexpr uint32_t kGetSceneManager = 0x00455d6c;     // cFrontEndScene::GetSTSceneManager()
constexpr uint32_t kSetToKeyframe = 0x0075ba38;       // SceneManager::SetToKeyframe(obj, keyframe, bool)
constexpr uint32_t kPlayAnim = 0x0075ba0c;            // SceneManager::PlayObjectAnimByHash(obj, from, to, PLAYBACKTYPE, bool)
constexpr uint32_t kIsAnimFinished = 0x0075bb94;      // SceneManager::IsObjectAnimFinished(obj)
constexpr uint32_t kChangeText = 0x0075c054;          // SceneManager::ChangeTextObjectString(obj, text key)
constexpr uint32_t kSetTexture = 0x0075c08c;          // SceneManager::SetNewTexture(obj, texture hash)
constexpr uint32_t kShowObject = 0x0075bbfc;          // SceneManager::ShowObject(obj, children) (`this` unused)
constexpr uint32_t kHideObject = 0x0075bc48;          // SceneManager::HideObject(obj, children)
constexpr uint32_t kSetHeaderText = 0x0049a2bc;       // ciOSInfoHelper::SetInfoStripHeaderText(text key, 0)
constexpr uint32_t kPlaySound = 0x00490520;           // cFrontEndScene::PlaySound(int, OutputRouting)
constexpr uint32_t kWaitingOnAnim = 0x004a3a78;       // ciOSOptionsControlSettings::WaitingOnAnim(bool)
constexpr uint32_t kOperatorNew = 0x0034fbc0;         // operator new(unsigned)
constexpr uint32_t kControlSettingsCtor = 0x004a3994; // ciOSOptionsControlSettings::ciOSOptionsControlSettings()
constexpr uint32_t kOptionsCtor = 0x004a915c;         // ciOSOptions::ciOSOptions()
constexpr uint32_t kAddScene = 0x004a8d84;            // cFrontEndManager::AddScene(const char*, cFrontEndScene*, unsigned)
constexpr uint32_t kCreateSceneButDontAdd = 0x0048bdc0;  // cFrontEndManager::CreateSceneButDontAdd(same)
constexpr uint32_t kGoToSubScreen = 0x004c286c;       // ciOSInfoHelper::GoToSubScreen(int)
// ---- game data ----
constexpr uint32_t kFrontEndManager = 0x009c3ce4;     // cFrontEndManager* (global, through GOT slot +0x4c18)
constexpr uint32_t kFrontEndQuit = 0x00996d94;        // byte; 0x7f = leave to the main menu (ciOSOptions::Finish)
constexpr uint32_t kStrOptions = 0x008485ff;          // "ciOSOptions" (.rodata, used by the game's own AddScene calls)
constexpr uint32_t kStrControlSettings = 0x0084865d;  // "ciOSOptionsControlSettings"
constexpr uint32_t kOptionsSize = 0x8c, kControlSettingsSize = 0x9c;  // operator new sizes in the game's code
// Object-name hashes of the control-settings screen, filled by a static constructor (.bss, so read at run time):
// table at 0xa56a88 - 0xec4 ... - 0xe88, indexed as in ciOSOptionsControlSettings::OverrideInfo/PreUpdate.
constexpr uint32_t kCsObjects = 0x00a56a88;
uint32_t cs_obj(int neg_off) { return ld32(kCsObjects - (uint32_t)neg_off); }
// selector row (row 4): left/right arrow flash, bar (slide anim), two text objects, left/right touch areas
constexpr int kSelFlashLeft = 0xec4, kSelFlashRight = 0xebc, kSelBar = 0xeb4, kSelTextA = 0xeb0, kSelTextB = 0xeac;
// selector row 5 (touch areas 0x2c/0x2d at -0xea4/-0xe9c; the game adds them in tilt mode only, see cs_pre_update)
struct Sel { int flash_left, flash_right, bar, text_a, text_b; };
constexpr Sel kSel[2] = {{kSelFlashLeft, kSelFlashRight, kSelBar, kSelTextA, kSelTextB}, {0xea8, 0xea0, 0xe98, 0xe94, 0xe90}};
constexpr uint32_t kControlMethod = 0x00993c78;  // global: 1 = tilt (5 rows), read by PreUpdate (GOT slot +0x21d0)
constexpr int kPanelButton = 0xe88;  // the CONTROLS panel button (press animation)

// Object hashes read from the scene file (iOSCommonProjects_EN.stz, CONTROLS_MENU; iOSMainFE_EN.stz, options):
// text objects are stored as {font, text key, object hash}.
constexpr uint32_t kRowToggle[3] = {0x0c3467ef, 0xebdd0a3d, 0x5e7b55ad};  // YES/NO pair of rows 1-3 (also in the code)
constexpr uint32_t kRowLabel[5] = {0x1cf4c8b8, 0x54ac93de, 0x28100ee8, 0x9feefc2c, 0x9f322e01};  // "INVERT FLIGHT" ... "BUTTON POSITION"
constexpr uint32_t kPanelLabel = 0x744fe594;   // "CONTROLS" on the panel button under the icon
constexpr uint32_t kSocialLabel = 0x8e53a805;  // Options menu: "SOCIAL\nOPTIONS" text object
constexpr uint32_t kSocialIcon = 0x2db7fe70;   // Options menu: Facebook icon (texture object)
// Sprites (hash of the sprite name; looked up in the scene's own file): the bubble gets the wrench from the Options
// screen's icon atlas (iOSMainFE atlas 14, sprite record 0x2a2b1bf4, name unknown); the panel icon on the settings
// screen is MenuIcon_Touch.tga (tablet) for GRAPHICS and MenuIcon_iOS7Cont.tga (gamepad) for GAMEPLAY.
constexpr uint32_t kBubbleIcon = 0x2a2b1bf4;
constexpr uint32_t kPageIcon[2] = {0x194eb136, 0x75a95224};
// Keyframes and animations (from the game's code)
// YES/NO pair: which button is lit. The game's own value 1 (e.g. invert flight on) lights the NO side keyframe
// 0x91a08944 and is set by the odd area: its rows are worded the other way round from ours, so ours are swapped
// (device: YES saved 0 before this).
constexpr uint32_t kKfYes = 0xbb9afc3d, kKfNo = 0x91a08944;
constexpr uint32_t kKfSelRest = 0xb2cffeee, kAnimSelLeft = 0x87c12992, kAnimSelRightFrom = 0x768cb0be,
                   kAnimSelRightTo = 0x3194ed3b;
constexpr uint32_t kKfFlashOff = 0xe9f4569d, kKfFlashOn = 0x91f84b75;

}  // namespace

// The game's string hash (sumohash: Bob Jenkins' lookup2 with initval 0x04c11db7), for object/keyframe names.
// Shared (imports_internal.h): overrides.cpp derives the locked-tile image names with it.
uint32_t sumohash(const char* s) {
    auto mix = [](uint32_t& a, uint32_t& b, uint32_t& c) {
        a -= b; a -= c; a ^= c >> 13;
        b -= c; b -= a; b ^= a << 8;
        c -= a; c -= b; c ^= b >> 13;
        a -= b; a -= c; a ^= c >> 12;
        b -= c; b -= a; b ^= a << 16;
        c -= a; c -= b; c ^= b >> 5;
        a -= b; a -= c; a ^= c >> 3;
        b -= c; b -= a; b ^= a << 10;
        c -= a; c -= b; c ^= b >> 15;
    };
    const uint8_t* k = (const uint8_t*)s;
    uint32_t len = (uint32_t)std::strlen(s), n = len;
    uint32_t a = 0x9e3779b9, b = 0x9e3779b9, c = 0x04c11db7;
    auto w = [&](int i) { return (uint32_t)k[i] | (uint32_t)k[i + 1] << 8 | (uint32_t)k[i + 2] << 16 | (uint32_t)k[i + 3] << 24; };
    while (n >= 12) {
        a += w(0), b += w(4), c += w(8);
        mix(a, b, c);
        k += 12, n -= 12;
    }
    c += len;
    switch (n) {
        case 11: c += (uint32_t)k[10] << 24; [[fallthrough]];
        case 10: c += (uint32_t)k[9] << 16; [[fallthrough]];
        case 9: c += (uint32_t)k[8] << 8; [[fallthrough]];
        case 8: b += (uint32_t)k[7] << 24; [[fallthrough]];
        case 7: b += (uint32_t)k[6] << 16; [[fallthrough]];
        case 6: b += (uint32_t)k[5] << 8; [[fallthrough]];
        case 5: b += k[4]; [[fallthrough]];
        case 4: a += (uint32_t)k[3] << 24; [[fallthrough]];
        case 3: a += (uint32_t)k[2] << 16; [[fallthrough]];
        case 2: a += (uint32_t)k[1] << 8; [[fallthrough]];
        case 1: a += k[0];
    }
    mix(a, b, c);
    return c;
}

namespace {

// ---- our text (served by the SiffTextManager::GetString override) ----
std::unordered_map<uint32_t, uint32_t> g_text;  // text key -> guest string
uint32_t text(const char* s) {
    std::string id = std::string("SAART:") + s;
    uint32_t key = sumohash(id.c_str());
    if (!g_text.count(key)) {
        size_t n = std::strlen(s) + 1;
        uint32_t p = runtime_alloc((uint32_t)n);
        std::memcpy(g_guest_mem + p, s, n);
        g_text[key] = p;
    }
    return key;
}

// ---- settings model ----
// Every row is one stored setting (opts()); a page row of -1 is blank (rows 1-3 only: its label empty, its YES/NO hidden).
// Settings cleanup (owner, 2026-11-12): shadows and AO one choice each, FPS 30 / 40 / 60, frame generation, MetalFX,
// original quality, haze, colour grading, blue shift, sun lighting, sky light in shade, light in shadows, bridge build-out,
// heat response, the normal-map switch, flip normal green, contact shade / strength, PC water, hide off-edge HUD, trim far shadows, PC-style AO, smooth race motion and fast race loading removed
// (each kept at the owner's choice, ios_app.mm); no "%" in the values (the game's font has none: it showed "30?").
constexpr int kNone = -1;
// (owner, 2026-11-07: Settings app choices did not stick - after an update it can keep a stale copy of our Settings.bundle
// page and store a switch's value under a choice's key, which sanitize_settings then drops, so the default came back).
// Here each change is stored at once with the right type, and most apply at once (read every frame).
struct Opt {
    const char* label;
    const char* key;   // NSUserDefaults key (the Settings app's)
    bool* b;           // a YES/NO row ...
    float* f;          // ... or a choice
    int n;
    float vals[32];
    const char* names[32];
    bool restart;      // read at launch only
};
const std::vector<Opt>& opts() {
    static std::vector<Opt> o;
    if (o.empty()) {
        HostConfig& h = host_config();
        HostConfig::PortSettings& ps = h.settings;
        // (owner, 2026-12-27: "simplify settings" - the rows of finished tuning and of the trailer removed, their values fixed at the owner's own in
        // ios_app.mm; QUICK RACE AI and LIGHT DEBUG are on no page: a long press and a tap on the FPS counter)
        o = {
            {"HDR", "hdr", &ps.hdr, nullptr, 2, {}, {}, true},                                                       // 0
            {"BLOOM", "bloom_pc", &h.bloom_pc, nullptr, 2, {}, {}, true},                                            // 1
            {"MOTION BLUR", "radial_blur", &h.radial_blur, nullptr, 2, {}, {}, false},                               // 2
            {"SHADOWS", "shadow_level", nullptr, &ps.shadow_level, ps.tablet ? 5 : 4, {0, 1, 2, 3, 4}, {"OFF", "LOW", "MEDIUM", "HIGH", "VERY HIGH"}, true},  // 3
            {"AMBIENT OCCLUSION", "ao_level", nullptr, &ps.ao_level, 2, {0, 1}, {"OFF", "ON"}, true},                // 4 (LOW / HIGH until 2026-12-29: the same in races since the PC's AO; a stored 2 is ON)
            {"FSR UPSCALING", "fsr", &h.fsr, nullptr, 2, {}, {}, false},                                             // 5
            {"SHOW FPS", "show_fps", &h.show_fps, nullptr, 2, {}, {}, false},                                        // 6
            {"DIAGNOSTIC LOGGING", "perf_timing", &h.ssao_timing, nullptr, 2, {}, {"OFF", "ON"}, true},              // 7 (a switch in a choice row)
            {"FPS", "fps", nullptr, &h.race_fps, 4, {30, 40, 60, 120}, {"30", "40", "60", "120"}, false},            // 8 (from the next race)
            {"RENDER SCALE", "render_scale", nullptr, &ps.render_scale, 9, {0.2f, 0.3f, 0.4f, 0.5f, 0.6f, 0.7f, 0.8f, 0.9f, 1.0f},
             {"20", "30", "40", "50", "60", "70", "80", "90", "100"}, true},                                         // 9
            {"ULTRAWIDE", "full_width", &ps.full_width, nullptr, 2, {}, {}, true},                                   // 10
            {"BUTTON OPACITY", "button_alpha", nullptr, &h.button_alpha, 9, {0.0f, 0.1f, 0.2f, 0.3f, 0.45f, 0.6f, 0.75f, 0.9f, 1.0f},
             {"0", "10", "20", "30", "45", "60", "75", "90", "100"}, false},                                         // 11
            // (MSAA takes the scene framebuffer as the game makes it: restart; TAA UPSCALE: instead of FSR, gl_fsr.cpp)
            {"ANTI ALIASING", "aa_mode", nullptr, &h.aa_mode, 7, {0, 1, 2, 3, 4, 5, 6}, {"OFF", "FXAA", "MSAA 2X", "MSAA 4X", "TAA", "TAA UPSCALE", "METALFX"}, true},  // 12
            // the render pixels cap (owner, 2026-11-17: the larger screen at 70 % ran hot; overrides.cpp make_hw_decisions)
            {"MAX RENDER RES", "render_mp_cap", nullptr, &h.render_mp_cap, 7, {0.0f, 0.65f, 0.9f, 1.2f, 1.45f, 1.8f, 2.2f},
             {"OFF", "0.65 MP", "0.9 MP", "1.2 MP", "1.45 MP", "1.8 MP", "2.2 MP"}, true},                           // 13
            {"FOLIAGE", "foliage", nullptr, &h.foliage, 2, {0.0f, 1.0f}, {"LOW", "HIGH"}, false},                    // 14
            // (owner, 2026-12-27: "a new brightness option that only works with hdr off"; gles_host saart_edr.z)
            {"BRIGHTNESS", "sdr_brightness", nullptr, &h.sdr_brightness, 6, {1.0f, 1.15f, 1.3f, 1.5f, 1.75f, 2.0f},
             {"100", "115", "130", "150", "175", "200"}, false},                                                     // 15
            {"QUICK RACE AI", "quick_race_ai", &h.quick_race_ai, nullptr, 2, {}, {}, false},                         // 16
            {"LIGHT DEBUG", "light_debug", nullptr, &h.light_debug, 5, {0, 3, 23, 24, 11},
             {"OFF", "NO SHADOWS", "NO PC SUN", "SUN ANGLE", "NO HAZE"}, false},                                     // 17
            {"RUMBLE", "rumble", &h.rumble, nullptr, 2, {}, {}, false},                                              // 18 (at once; phone and controller)
        };
    }
    return o;
}
struct Page {
    const char* name;
    int count;    // 4 or 5 rows
    int rows[5];  // rows 1-3 YES/NO (or kNone), rows 4-5 choices
};
const Page kPages[] = {
    {"GRAPHICS", 5, {0, 1, 2, 3, 4}},
    {"DETAIL", 5, {kNone, kNone, kNone, 12, 14}},
    {"RESOLUTION", 5, {kNone, kNone, 5, 9, 13}},
    {"FRAME RATE", 4, {kNone, kNone, 6, 8}},
    {"SCREEN", 4, {kNone, kNone, 10, 15}},
    {"CONTROLS", 4, {kNone, kNone, 18, 11}},
    {"DIAGNOSTICS", 4, {kNone, kNone, kNone, 7}},
};
constexpr int kPageCount = (int)(sizeof kPages / sizeof kPages[0]);
const char* label_of(int it) { return it >= 0 ? opts()[it].label : ""; }
// BRIGHTNESS with HDR on: reads HDR ON and does not move; the stored pick is there again with HDR off
bool locked(int it) { return it >= 0 && std::strcmp(opts()[it].key, "sdr_brightness") == 0 && host_config().settings.hdr; }
int get(int it) {
    if (it < 0 || locked(it)) return 0;
    const Opt& o = opts()[it];
    if (o.b) return *o.b ? 1 : 0;
    int best = 0;  // the listed value nearest the current one
    for (int i = 1; i < o.n; ++i)
        if (std::fabs(o.vals[i] - *o.f) < std::fabs(o.vals[best] - *o.f)) best = i;
    return best;
}
void set(int it, int v) {
    if (it < 0 || locked(it)) return;
    const Opt& o = opts()[it];
    if (o.b) *o.b = v != 0;
    else *o.f = o.vals[v];
    // stored as the Settings app does; 'off' choices as 0.001 (a stored 0 reads as unset there)
    if (host_config().save_value) host_config().save_value(o.key, o.b ? (double)(v != 0) : (o.vals[v] > 0.0f ? o.vals[v] : 0.001), o.b != nullptr);
    char b[120];
    std::snprintf(b, sizeof b, "[settings] %s = %s\n", o.key, o.b ? (v ? "on" : "off") : o.names[v]);
    host_log(b);
}
int sel_max(int it) { return it >= 0 ? opts()[it].n - 1 : 0; }
uint32_t sel_text(int it, int v) { return it < 0 ? text("") : text(locked(it) ? "HDR ON" : opts()[it].names[v]); }

// ---- screen state ----
uint32_t g_screen = 0;  // the ciOSOptionsControlSettings object in port mode (0 = none open)
int g_page = 0;
bool g_changed = false;  // a setting was changed during this visit: the header says so (applied at the next launch)
uint32_t g_hash_option_bars = 0, g_hash_4_options = 0, g_hash_5_options = 0, g_hash_info_icon = 0;

uint32_t sm(CPUState* c) { return guest_invoke(c, kGetSceneManager, {}); }
void keyframe(CPUState* c, uint32_t obj, uint32_t kf) { guest_invoke(c, kSetToKeyframe, {sm(c), obj, kf, 1}); }
void anim(CPUState* c, uint32_t obj, uint32_t from, uint32_t to) { guest_invoke(c, kPlayAnim, {sm(c), obj, from, to, 0, 1}); }
void change_text(CPUState* c, uint32_t obj, uint32_t key) { guest_invoke(c, kChangeText, {sm(c), obj, key}); }

// Draw the whole page (no animation): labels, YES/NO states, selector value, header, panel button, row count.
void draw_page(CPUState* c) {
    const Page& p = kPages[g_page];
    guest_invoke(c, kSetHeaderText, {text(g_changed ? "RESTART TO APPLY" : p.name), 0});
    keyframe(c, g_hash_option_bars, p.count == 5 ? g_hash_5_options : g_hash_4_options);
    for (int r = 0; r < p.count; ++r) change_text(c, kRowLabel[r], text(label_of(p.rows[r])));
    for (int r = 0; r < 3; ++r) {
        // a blank row: its YES/NO pair hidden (the game's SceneManager::HideObject; a group hides its children too)
        guest_invoke(c, p.rows[r] < 0 ? kHideObject : kShowObject, {0, kRowToggle[r], 1});
        if (p.rows[r] >= 0) keyframe(c, kRowToggle[r], get(p.rows[r]) ? kKfYes : kKfNo);
    }
    for (int r = 3; r < p.count; ++r) {
        const Sel& q = kSel[r - 3];
        keyframe(c, cs_obj(q.bar), kKfSelRest);
        change_text(c, cs_obj(q.text_a), sel_text(p.rows[r], get(p.rows[r])));
        change_text(c, cs_obj(q.text_b), sel_text(p.rows[r], get(p.rows[r])));
    }
    change_text(c, kPanelLabel, text(kPages[(g_page + 1) % kPageCount].name));  // the button shows the next page
    guest_invoke(c, kSetTexture, {sm(c), g_hash_info_icon, kPageIcon[0]});
}

bool anim_finished(CPUState* c, uint32_t obj) { return guest_invoke(c, kIsAnimFinished, {sm(c), obj}) != 0; }

// ciOSOptionsControlSettings::OverrideInfo(ControlSettings* old): draws the rows; old == 0 on entry.
void cs_override_info(CPUState* c) {
    if (c->r[0] != g_screen) return fn_004a3ccc_orig(c);
    if (c->r[1] == 0) draw_page(c);  // entry (PreUpdate); our changes are drawn in cs_area_released
    c->r[15] = c->r[14];
}

// ciOSOptionsControlSettings::TouchMenu_AreaReleased(area): areas 0x24-0x29 = rows 1-3 (even: YES, odd: NO),
// 0x2a/0x2b = row 4 left/right, 0x2c/0x2d = row 5 left/right, 0x2e = the panel button (page switch here).
void cs_area_released(CPUState* c) {
    uint32_t self = c->r[0], area = c->r[1];
    if (self != g_screen) return fn_004a456c_orig(c);
    c->r[15] = c->r[14];
    if (guest_invoke(c, kWaitingOnAnim, {self, 0})) return;
    const Page& p = kPages[g_page];
    if (area >= 0x24 && area <= 0x29) {
        int r = (int)(area - 0x24) / 2, v = 1 - (int)((area - 0x24) & 1);
        if (p.rows[r] < 0) return;  // a blank row (its YES/NO hidden)
        if (!anim_finished(c, kRowToggle[r]) || get(p.rows[r]) == v) return;
        set(p.rows[r], v);
        anim(c, kRowToggle[r], v ? kKfNo : kKfYes, v ? kKfYes : kKfNo);
    } else if (area >= 0x2a && area <= 0x2d) {
        int r = area <= 0x2b ? 3 : 4;
        if (r >= p.count) return;  // row 5's areas exist on every page; it is hidden on 4-row pages
        const Sel& q = kSel[r - 3];
        bool right = (area & 1) != 0;
        int it = p.rows[r];
        if (locked(it)) return;
        int old = get(it), v = old + (right ? 1 : -1);
        uint32_t flash = cs_obj(right ? q.flash_right : q.flash_left);
        if (v < 0 || v > sel_max(it) || !anim_finished(c, flash)) return;
        set(it, v);
        change_text(c, cs_obj(q.text_a), sel_text(it, v));
        change_text(c, cs_obj(q.text_b), sel_text(it, v));
        if (v < old) anim(c, cs_obj(q.bar), kKfSelRest, kAnimSelLeft);
        else anim(c, cs_obj(q.bar), kAnimSelRightFrom, kAnimSelRightTo);
        anim(c, flash, kKfFlashOff, kKfFlashOn);
        st32(self + 0x34, flash);  // Update() returns the arrow to rest when its flash ends
    } else if (area == 0x2e) {
        anim(c, cs_obj(kPanelButton), kKfFlashOff, kKfFlashOn);
        g_page = (g_page + 1) % kPageCount;
        draw_page(c);
    } else {
        return;
    }
    guest_invoke(c, kPlaySound, {2, 0});
    int row_item = -1;  // the row changed
    if (area >= 0x24 && area <= 0x29) row_item = p.rows[(area - 0x24) / 2];
    else if (area >= 0x2a && area <= 0x2d) row_item = p.rows[area <= 0x2b ? 3 : 4];
    if (row_item >= 0 && opts()[row_item].restart && !g_changed) {  // stored in set(); most apply at once
        g_changed = true;
        guest_invoke(c, kSetHeaderText, {text("RESTART TO APPLY"), 0});
    }
}

// new <cls>, construct it, hand it to the front-end manager (AddScene, or CreateSceneButDontAdd before an
// info-strip jump), as the game's own Finish functions do
uint32_t open_scene(CPUState* c, uint32_t size, uint32_t ctor, uint32_t name, bool add) {
    uint32_t obj = guest_invoke(c, kOperatorNew, {size});
    guest_invoke(c, ctor, {obj});
    guest_invoke(c, add ? kAddScene : kCreateSceneButDontAdd, {ld32(kFrontEndManager), name, obj, 3});
    return obj;
}

// ciOSOptionsControlSettings::PreUpdate(): builds the screen (state 0) and adds its touch areas (state 2). The row-5
// selector's areas (0x2c/0x2d) are only added when the control method is tilt (5 rows); in port mode the method reads
// as tilt during the call so they exist (drawing is ours: OverrideInfo), then the player's method is restored.
void cs_pre_update(CPUState* c) {
    if (c->r[0] != g_screen) return fn_004a4140_orig(c);
    uint32_t method = ld32(kControlMethod);
    st32(kControlMethod, 1);
    fn_004a4140_orig(c);
    st32(kControlMethod, method);
}

// ciOSOptionsControlSettings::Finish(): [this+0x20] = where to (0: info-strip jump to [this+0x24], 1: back, which
// is the Controls screen in the game, 2: main menu, 3: lobby). Port mode: back goes to the Options menu.
void cs_finish(CPUState* c) {
    uint32_t self = c->r[0];
    if (self != g_screen) return fn_004c4a0c_orig(c);
    g_screen = 0;
    uint32_t to = ld32(self + 0x20), sub = ld32(self + 0x24);
    host_log("[settings] screen closed\n");
    if (to == 1) {
        open_scene(c, kOptionsSize, kOptionsCtor, kStrOptions, true);
    } else if (to == 0 && sub != 0xffffffffu) {
        open_scene(c, kOptionsSize, kOptionsCtor, kStrOptions, false);
        guest_invoke(c, kGoToSubScreen, {sub});
    } else {
        return fn_004c4a0c_orig(c);
    }
    c->r[15] = c->r[14];
}

// ciOSOptions::Finish(): [this+0x20] = the bubble picked (0 = SOCIAL OPTIONS, 1 = GAME OPTIONS, 2 = CREDITS); checked
// after the main-menu byte, [this+0x1c] (info strip back / home) and [this+0x24] (info-strip jump), as the game does.
void options_finish(CPUState* c) {
    uint32_t self = c->r[0];
    if (ld8(kFrontEndQuit) == 0x7f || ld32(self + 0x1c) != 0 || ld32(self + 0x24) != 0xffffffffu || ld32(self + 0x20) != 0)
        return fn_004c4564_orig(c);
    g_page = 0;
    g_changed = false;
    g_screen = open_scene(c, kControlSettingsSize, kControlSettingsCtor, kStrControlSettings, true);
    host_log("[settings] EXTRA OPTIONS screen opened\n");
    c->r[15] = c->r[14];
}

// ciOSOptions::PreUpdate(): state [this+8] 0 -> 1 builds the menu; then relabel the Social bubble.
void options_pre_update(CPUState* c) {
    uint32_t self = c->r[0];
    uint32_t before = ld32(self + 8);
    uint32_t lr = c->r[14];
    fn_004a2c88_orig(c);
    if (before == 0 && ld32(self + 8) != 0) {
        change_text(c, kSocialLabel, text("EXTRA\nOPTIONS"));
        guest_invoke(c, kSetTexture, {sm(c), kSocialIcon, kBubbleIcon});
    }
    c->r[15] = lr;
}

// SiffTextManager::GetString(key) const: our keys -> our strings, everything else unchanged.
void text_get_string(CPUState* c) {
    auto it = g_text.find(c->r[1]);
    if (it == g_text.end()) return fn_0075e038_orig(c);
    c->r[0] = it->second;
    c->r[15] = c->r[14];
}

}  // namespace

uint32_t runtime_text(const char* s) { return text(s); }

void quick_race_ai_toggle() {
    static std::mutex mu;
    std::lock_guard<std::mutex> lk(mu);
    const auto& all = opts();
    for (size_t i = 0; i < all.size(); ++i) {
        if (std::strcmp(all[i].key, "quick_race_ai") != 0) continue;
        const int v = get((int)i) ? 0 : 1;
        set((int)i, v);
        fps::show_message(std::string("AI DRIVE ") + (v ? "ON" : "OFF"), 2.5f);
        return;
    }
}

void light_debug_cycle() {
    static std::mutex mu;
    std::lock_guard<std::mutex> lk(mu);
    const auto& all = opts();
    for (size_t i = 0; i < all.size(); ++i) {
        if (std::strcmp(all[i].key, "light_debug") != 0) continue;
        const Opt& o = all[i];
        const int v = (get((int)i) + 1) % o.n;
        set((int)i, v);
        fps::show_message(std::string(o.label) + " " + o.names[v], 2.5f);
        return;
    }
}

void settings_screen_install() {
    const HostConfig& cfg = host_config();
    if (!cfg.save_value) return;
    // the game data this relies on: hash function, scene-name strings
    std::string s1 = guest_string(kStrOptions), s2 = guest_string(kStrControlSettings);
    if (sumohash("CONTROLS_MENU") != 0xe3f99ef5 || s1 != "ciOSOptions" || s2 != "ciOSOptionsControlSettings") {
        host_log("[settings] game data mismatch, in-game settings screen disabled\n");
        return;
    }
    g_hash_option_bars = sumohash("CONTROLS_MENU\\OPTION_BARS");
    g_hash_4_options = sumohash("4_OPTIONS");
    g_hash_5_options = sumohash("5_OPTIONS");
    g_hash_info_icon = sumohash("CONTROLS_MENU\\INFO_ICON");
    override_fn_004a2c88 = options_pre_update;
    override_fn_004c4564 = options_finish;
    override_fn_004a3ccc = cs_override_info;
    override_fn_004a456c = cs_area_released;
    override_fn_004c4a0c = cs_finish;
    override_fn_004a4140 = cs_pre_update;
    override_fn_0075e038 = text_get_string;
}

}  // namespace guest
