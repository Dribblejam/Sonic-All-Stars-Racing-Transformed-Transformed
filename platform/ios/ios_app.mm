// iOS app shell: app delegate, first-launch import screen, and the game view.
//
//   ImportViewController  until the owner's files are in Documents/original (ios_files.mm): lists what is
//                         missing, imports picked files (document picker) or files copied in with Finder /
//                         the Files app, then offers Start.
//   GameViewController    CAMetalLayer view handed to ANGLE (Metal) as the EGL native window, inset by the
//                         left/right safe areas (black behind): the game edge-aligns menu tiles to the
//                         screen it is given, so they must not reach under the camera housing or the
//                         rounded corners. "Full widescreen" (setting) uses the whole display instead and
//                         passes the insets to the HUD layout (HostConfig::safe_left/right);
//                         starts the game on its own thread (that thread is Android's "UI thread",
//                         platform/common/game_app.h), forwards touches, safe areas, gamepad/tilt
//                         (ios_input.mm) and app lifecycle.
//   SAARTSceneDelegate    UIScene lifecycle (required on iOS 27): creates the window and forwards
//                         active / inactive / background to the root view controller.
//
// Touch: the game reads one pointer per AMotionEvent (pointer index from the action, then that pointer's id
// and raw x/y; SlInput_Platform::InputCallback), so each finger is sent as its own single-pointer event with a
// stable id 0-9: DOWN for the first finger / POINTER_DOWN for more, MOVE, UP for the last / POINTER_UP.
// Coordinates are drawable pixels of the game view.
//
// Settings (Settings app -> Apps -> SAART, Settings.bundle): render scale, SSAO, original quality, full widescreen, FPS counter, smooth race motion, fast race loading.
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <GameController/GameController.h>

#include <dlfcn.h>
#include <mach/mach.h>
#include <os/proc.h>
#include <pthread.h>

#include <algorithm>
#include <cmath>
#include <map>
#include <set>
#include <fstream>
#include <string>
#include <utility>
#include <vector>
#include <sys/resource.h>
#include <sys/utsname.h>
#include <cstring>

#include <atomic>
#include <chrono>
#include <map>
#include <thread>

#include "gl_state.h"
#include "gl_fps.h"
#include "android/android.h"
#include "game_app.h"
#include "gl_bridge.h"
#include "trailer.h"
#include "host_config.h"
#include "host_thread.h"
#include "imports_internal.h"
#include "ios_platform.h"
#include "pad_cursor.h"
#include "ios_framegen.h"
void ios_power_install();  // ios_power.mm

namespace {

void* gl_get_proc(const char* name) {
    void* p = dlsym(RTLD_DEFAULT, name);
    if (!p) {
        static auto egl_get_proc = (void* (*)(const char*))dlsym(RTLD_DEFAULT, "eglGetProcAddress");
        if (egl_get_proc) p = egl_get_proc(name);
    }
    return p;
}

std::atomic<bool> g_game_started{false};

// HostConfig::save_value: one setting from the in-game screen, with the type the Settings app uses
void save_look_value(const char* key, double v, bool is_bool) {
    NSUserDefaults* d = NSUserDefaults.standardUserDefaults;
    NSString* k = [NSString stringWithUTF8String:key];
    if (is_bool) [d setBool:v != 0 forKey:k];
    else [d setDouble:v forKey:k];
    [d synchronize];
}

}  // namespace

// iPhone Duo (iPhone19,4; owner's test phone since 2026-10-23): two displays (outer and inner) of different shapes.
// The game always fills the display it starts on (under the safe areas, the HUD kept inside them, as "Full
// widescreen"). The game's resolution and layout are fixed at start, so after a switch to the other display the
// picture is scaled to fit it (no stretching) until the app is reopened there.
bool is_iphone_duo() {
    struct utsname u;
    return uname(&u) == 0 && std::strcmp(u.machine, "iPhone19,4") == 0;
}
bool fill_display() {
    NSUserDefaults* d = NSUserDefaults.standardUserDefaults;
    return [d boolForKey:@"full_width"] || is_iphone_duo();
}

// ---------------------------------------------------------------------------------------------- game view
@interface SAARTGameView : UIView
@end
@implementation SAARTGameView
+ (Class)layerClass { return [CAMetalLayer class]; }
- (void)layoutSubviews {  // the HDR display's own layer (ios_edr.mm) covers ANGLE's
    [super layoutSubviews];
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    for (CALayer* l in self.layer.sublayers) {  // bounds + position: the layer carries a flip (frame is undefined then)
        l.bounds = self.layer.bounds;
        l.position = CGPointMake(CGRectGetMidX(self.layer.bounds), CGRectGetMidY(self.layer.bounds));
    }
    [CATransaction commit];
}
@end

@interface SAARTGameViewController : UIViewController
- (void)pauseGame;   // scene will resign active / entered background
- (void)resumeGame;  // scene became active
@end

@implementation SAARTGameViewController {
    SAARTGameView* _gameView;  // the safe-area part of self.view
    CADisplayLink* _link;
    std::map<void*, int> _touchIds;  // UITouch -> pointer id
    std::map<void*, double> _fpsTouch;  // touches that began on the FPS counter (start time): kept from the game
    // menu flicks (sendTouches): each touch's recent positions (points) and times; pointer ids held until a delayed UP
    std::map<void*, std::vector<std::pair<double, CGPoint>>> _touchPath;
    std::vector<int> _pendingUp;
    bool _three;    // this event brought the third finger down (capture, unless a fourth came with it)
    CGPoint _probe;  // ... where (0..1 of the game view)
    void* _steer;    // the touch that began on the left half (the steering joystick follows it), or null
    float _scale;      // drawable pixels per point of the game view
    CGSize _startPx;   // the game's drawable size (fixed at start)
    CGSize _fitFor;    // the view size the game view was last fitted to
    UILabel* _reopenNote;
}

- (void)loadView {
    UIView* v = [[UIView alloc] initWithFrame:UIScreen.mainScreen.bounds];
    v.backgroundColor = UIColor.blackColor;
    _gameView = [[SAARTGameView alloc] initWithFrame:v.bounds];
    _gameView.multipleTouchEnabled = YES;
    _gameView.backgroundColor = UIColor.blackColor;
    [v addSubview:_gameView];
    self.view = v;
}

- (BOOL)prefersStatusBarHidden { return YES; }
- (BOOL)prefersHomeIndicatorAutoHidden { return YES; }
- (UIRectEdge)preferredScreenEdgesDeferringSystemGestures { return UIRectEdgeAll; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    [self updateOrientation];
    CGSize sz = self.view.bounds.size;
    if (g_game_started) { [self fitToView]; return; }
    if (sz.width <= sz.height) return;  // start once, in landscape (the size is fixed after)
    if (fill_display()) {  // original quality: the inset view
        _gameView.frame = self.view.bounds;
    } else {
        UIEdgeInsets safe = self.view.safeAreaInsets;
        _gameView.frame = CGRectMake(safe.left, 0, sz.width - safe.left - safe.right, sz.height);
    }
    g_game_started = true;
    [self startGame];
}

// After the view changed size (iPhone Duo: the other display): the game view keeps the game's drawable size in
// pixels and is scaled to fit the new area, centred, aspect kept; touches follow (_scale).
- (void)fitToView {
    CGSize sz = self.view.bounds.size;
    if (_startPx.width <= 0 || sz.width <= sz.height || CGSizeEqualToSize(sz, _fitFor)) return;
    _fitFor = sz;
    CGRect area = self.view.bounds;
    if (!fill_display()) {
        UIEdgeInsets safe = self.view.safeAreaInsets;
        area = CGRectMake(safe.left, 0, sz.width - safe.left - safe.right, sz.height);
    }
    CGFloat k = MIN(area.size.width / _startPx.width, area.size.height / _startPx.height);  // points per pixel
    CGSize fit = CGSizeMake(_startPx.width * k, _startPx.height * k);
    _gameView.frame = CGRectMake(area.origin.x + (area.size.width - fit.width) / 2,
                                 area.origin.y + (area.size.height - fit.height) / 2, fit.width, fit.height);
    _scale = (float)(1.0 / k);
    CAMetalLayer* layer = (CAMetalLayer*)_gameView.layer;
    _gameView.contentScaleFactor = _scale;
    layer.contentsScale = _scale;
    layer.drawableSize = _startPx;
    const bool letterboxed = fit.width < area.size.width - 2 || fit.height < area.size.height - 2;
    char b[200];
    snprintf(b, sizeof b, "[ios] view %.0fx%.0f pt: game %dx%d px fitted to %.0fx%.0f pt%s\n", sz.width, sz.height,
             (int)_startPx.width, (int)_startPx.height, fit.width, fit.height, letterboxed ? " (letterboxed)" : "");
    guest::host_log(b);
    if (!letterboxed) { _reopenNote.hidden = YES; return; }
    if (!_reopenNote) {
        _reopenNote = [[UILabel alloc] init];
        _reopenNote.text = @"Reopen SASRT+ to fill this display";
        _reopenNote.textColor = UIColor.whiteColor;
        _reopenNote.backgroundColor = [UIColor colorWithWhite:0 alpha:0.6];
        _reopenNote.textAlignment = NSTextAlignmentCenter;
        _reopenNote.font = [UIFont boldSystemFontOfSize:15];
        _reopenNote.layer.cornerRadius = 8;
        _reopenNote.clipsToBounds = YES;
        _reopenNote.userInteractionEnabled = NO;
        [self.view addSubview:_reopenNote];
    }
    [_reopenNote sizeToFit];
    CGSize ls = CGSizeMake(_reopenNote.bounds.size.width + 24, _reopenNote.bounds.size.height + 12);
    _reopenNote.frame = CGRectMake((sz.width - ls.width) / 2, sz.height - ls.height - 16, ls.width, ls.height);
    _reopenNote.hidden = NO;
    [self.view bringSubviewToFront:_reopenNote];
    UILabel* note = _reopenNote;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(6 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{ note.hidden = YES; });
}

- (void)updateOrientation {
    UIInterfaceOrientation o = self.view.window.windowScene.interfaceOrientation;
    ios::input_set_landscape_left(o == UIInterfaceOrientationLandscapeLeft);
}

- (void)viewWillTransitionToSize:(CGSize)size withTransitionCoordinator:(id<UIViewControllerTransitionCoordinator>)coord {
    [super viewWillTransitionToSize:size withTransitionCoordinator:coord];
    [coord animateAlongsideTransition:nil completion:^(id<UIViewControllerTransitionCoordinatorContext>) { [self updateOrientation]; }];
}

- (void)startGame {
    // The display the window is on: mainScreen is the iPhone Duo's outer one (3.0) even with the game on the inner one, whose panel is 2670 x 1878 (devicectl, 2026-12-24)
    // behind 951 x 669 points - at 3.0 we drew 2853 x 2007, 14 % more pixels than the panel has, and the system scaled every frame down
    UIScreen* scr = self.view.window.windowScene.screen ?: UIScreen.mainScreen;
    _scale = (float)scr.nativeScale;
    {
        char b[200];
        snprintf(b, sizeof b, "[ios] display: native scale %.4f (main screen %.4f), native %.0fx%.0f px, scale %.2f\n", scr.nativeScale, UIScreen.mainScreen.nativeScale,
                 scr.nativeBounds.size.width, scr.nativeBounds.size.height, scr.scale);
        guest::host_log(b);
    }
    CAMetalLayer* layer = (CAMetalLayer*)_gameView.layer;
    layer.contentsScale = _scale;
    CGSize sz = _gameView.bounds.size;
    UIEdgeInsets safe = self.view.safeAreaInsets;
    NSUserDefaults* d = NSUserDefaults.standardUserDefaults;
    bool full_width = fill_display();  // ULTRAWIDE; always on the iPhone Duo

    guest::HostConfig& cfg = guest::host_config();
    cfg.gl = guest::HostConfig::Gl::kHost;
    cfg.width = (int)(sz.width * _scale + 0.5);
    cfg.height = (int)(sz.height * _scale + 0.5);
    _startPx = CGSizeMake(cfg.width, cfg.height);
    _fitFor = self.view.bounds.size;
    cfg.original_dir = ios::original_dir();
    cfg.addon_file = ios::original_dir() + "/SAARTplus.zip";  // converted Vita content (tools/saartplus_build.py), if imported
    cfg.run_dir = ios::userdata_dir();
    if (NSString* w = [NSBundle.mainBundle pathForResource:@"warm_seed" ofType:@"bin"]) cfg.warm_seed = w.UTF8String;
    if (full_width) {  // the HUD keeps its edge items inside the insets (runtime/overrides.cpp)
        cfg.safe_left = (int)(safe.left * _scale + 0.5);
        cfg.safe_right = (int)(safe.right * _scale + 0.5);
    } else {
        cfg.safe_left = cfg.safe_right = 0;  // the game view already excludes them
    }
    // Always offered (owner, 2026-11-28: "controller support still does not work. At most the O button ... just pauses"): the
    // game copies SlInputHelper.m_bGamepadAvailable once at start-up (SlInputHelperJNI, +0x18) and SlGamepad_Platform::
    // ProcessState / InputCallback drop every stick and trigger while it is 0 - a DualSense connected after launch (both
    // logs: 'gamepad 0') only had its buttons (O = BACK, pause). Touch does not read the flag (desktop always offers one).
    cfg.gamepad = true;
    if ([d doubleForKey:@"ao_level"] > 1.5) [d setDouble:1.0 forKey:@"ao_level"];  // (the old HIGH: ON)
    const int ao_level = (int)std::lround([d doubleForKey:@"ao_level"]), shadow_level = (int)std::lround([d doubleForKey:@"shadow_level"]);
    {
        cfg.gpu_profile = 4;
        cfg.render_scale = (float)[d doubleForKey:@"render_scale"];
        // (the 3D picture keeps its pixels where the panel has fewer than the points x scale it was picked at - the iPhone Duo's inner display, 2026-12-24)
        if (cfg.render_scale > 0.0f) cfg.render_scale = std::min(1.0f, cfg.render_scale * (float)std::clamp(scr.scale / scr.nativeScale, 1.0, 1.2));
        {
            double mp = [d doubleForKey:@"render_mp_cap"];  // MAX RENDER RES (stored 0.001 = off; unset: 1.2)
            cfg.render_mp_cap = mp > 0.0 && mp <= 3.0 ? (mp < 0.01 ? 0.0f : (float)mp) : 1.2f;
        }
        cfg.aniso = 16;
        cfg.aniso_force = 16;
        cfg.ui_fit = true;
        // AMBIENT OCCLUSION: off / on (owner, 2026-12-29; 2 = the old HIGH); SHADOWS: off / low / medium / high (owner, 2026-11-12:
        // one choice each; stored 0.001 = off). The PC build's SSAO (8 samples, tinted) always (PC-style AO removed).
        cfg.ssao = ao_level > 0 ? 1 : 0;
        cfg.ao_quarter = ao_level > 0;  // (menus only: the tracks take the PC's AO at half size)
        cfg.ssao_pc = true;
        cfg.ssao_scale = 2;  // half-resolution AO on the phone GPU
        cfg.shadows = shadow_level > 0 ? 1 : 0;  // host sun shadows
        cfg.sun_only = shadow_level <= 0;        // SHADOWS OFF: the sun without them
        cfg.shadow_quality = (float)std::clamp(shadow_level, 1, 4);
        cfg.ssao_strength = 0.75f;                          // (1.0 with SHADOWS OFF until 2026-12-27: the AO no longer changes with SHADOWS)
        // (settings removed 2026-12-27, owner: "simplify settings ... keep the current setting as the default" - here and below, each fixed at
        // the value the owner's phone had then)
        cfg.ssao_strength_base = cfg.ssao_strength * 0.999f;  // (every track but Dragon Canyon: as approved 2026-12-09)
        cfg.ssao_radius = 2.0f, cfg.ssao_strength = 1.5f;     // AO RADIUS, AO STRENGTH
        cfg.motion_blur = 0;  // motion blur and bloom removed as features (owner, 2026-10-25)
        // bloom back as the PC build's (owner, 2026-10-31): soft-knee bright pass of the finished HDR frame, added after
        // the tone curve (gles_host.cpp bloom_upload); the old pre-curve glow stays retired
        cfg.bloom = [d boolForKey:@"bloom_pc"] ? 1 : 0;  // Diagnostics
        cfg.bloom_pc = cfg.bloom != 0;  // (BLOOM; restart)
        {
            double bs = [d doubleForKey:@"bloom_strength"];
            cfg.bloom_strength = bs > 0.0 && bs <= 8.0 ? (float)bs : 0.5f;
        }
        cfg.bloom_soft = [d boolForKey:@"bloom_soft"];  // Diagnostics
        cfg.radial_blur = [d boolForKey:@"radial_blur"];  // MOTION BLUR
        cfg.quick_race_ai = [d boolForKey:@"quick_race_ai"];  // (no row: a long press on the FPS counter)
        cfg.pc_falloff = true, cfg.shadow_cache = true, cfg.slope_share = true, cfg.auto_exposure = true, cfg.shadow_depth16 = false;
        {
            double rr = [d doubleForKey:@"radial_blur_reach"];
            cfg.radial_blur_reach = rr > 0.0 && rr <= 8.0 ? (float)rr : 1.0f;
        }
        cfg.hdr = [d boolForKey:@"hdr"] ? 1 : 0;                 // HDR prototype: half-float 3D scene (gles_host.cpp)
    }
    cfg.show_fps = [d boolForKey:@"show_fps"];
    cfg.rumble = [d boolForKey:@"rumble"];
    // Diagnostics settled by the owner (2026-10-28: "remove some that we've set in stone"): fixed at the values chosen
    // (the same as the last defaults; Settings keep only tone brightness / vibrance, AO strength, bridge build-out)
    cfg.dbg_glint = true;
    cfg.dbg_vertex_alpha = true;
    cfg.dbg_live_lights = true;
    cfg.dbg_vita_tonemap = true;
    {   // Vita tone curve brightness and vibrance (Diagnostics)
        cfg.tonemap_bias = 1.3f;  // TONE BRIGHTNESS
        double vb = [d doubleForKey:@"tone_vibrance"];  // stored 0.001 = none (a stored 0 reads as unset anyway)
        cfg.tonemap_vibrance = vb > 0.0 && vb <= 3.0 ? (vb < 0.01 ? 0.0f : (float)vb) : 0.0f;
    }
    cfg.highlight_strength = 0.25f;   // per-pixel sun highlight
    cfg.light_gain = 2.0f;            // live lights
    cfg.shadow_strength = 0.7f;       // real-time shadow darkness
    cfg.shadow_near = 30.0f;          // SHARP SHADOWS (30, with SHADOW SOFTNESS 1.6 -> 0.6: the PC's crisp edges by the kart - its splits end at 10 / 30 / 200, owner, 2026-12-29; 45 up to 2026-12-26; 200 from 138e802 on: too few texels for a kart, its shadow on the ground gone - owner, 2026-12-29)
    cfg.paint_reflect = 2.0f;  // (3.0 for build 200441 - owner: "reflection strength is not high enough"; the measured cause was the paint's brightness - the clear coat (gles_host kKartClearCoat) instead)
    //  // (2026-12-08: x the PC racers' factors now gamma-converted (REFL_GAMMA: sonicblue 2 -> 1.37): 2.74, about the owner's 2026-11 look (2 x 1.4); owner: "our kart is more matte too")
    //         // car paint reflection (owner, 2026-11-13: "make the kart gloss less"; was 2.0) - 1.0, the PC's (owner, 2026-12-08: with the racers' city_ref2 at 128 the white trim read 2.1 linear and bloomed)
    {
        double fv = [d doubleForKey:@"fov_scale"];  // Screen: Field of view
        if (fv >= 0.8 && fv <= 1.6) cfg.fov_scale = (float)fv;
    }
    cfg.menu_light = 1.5f, cfg.menu_shine = 6.0f;  // character select
    cfg.object_light = 0.8f;
    cfg.pvs_sector_culling = true;
    cfg.dbg_track_specular = true;
    cfg.dbg_water13 = true;
    cfg.hud_park_cull = true;  // hide off-edge HUD (no longer a setting, owner 2026-11-12)
    // settled by the owner (2026-11-12 settings cleanup): kept at their choices, no longer settings
    cfg.bridge_reveal = true;     // bridge build-out (Starlight)
    cfg.colour_grading = true;    // the PC's colour grading
    cfg.blue_shift = true;
    cfg.heat_response = true;     // cut effects when hot
    cfg.shadow_ambient = 0.25f;   // LIGHT IN SHADOWS
    cfg.shade_tint = 1.0f;        // sky light in shade: full
    cfg.normal_maps = true;
    cfg.sun_lit = true;           // the PC's sun lighting
    cfg.haze = true, cfg.haze_strength = 1.0f, cfg.haze_level = 0.5f;  // distance haze: 100% (owner, 2026-11-13; was 300%), light
    cfg.shadow_far_trim = false, cfg.shadow_trim_dist = 250.0f;
    cfg.fsr = [d boolForKey:@"fsr"];
    cfg.tone_saturation = 1.1f, cfg.tone_contrast = 1.0f;
    {
        const double sb = [d doubleForKey:@"sdr_brightness"];  // BRIGHTNESS (HDR off)
        cfg.sdr_brightness = sb >= 1.0 && sb <= 2.0 ? (float)sb : 1.0f;
    }
    {
        double fo = [d doubleForKey:@"foliage"];  // (stored 0.001 = LOW)
        cfg.foliage = fo > 0.0 && fo < 0.5 ? 0.0f : 1.0f;
    }
    cfg.kart_sun = 0.3f;
    {
        double ba = [d doubleForKey:@"button_alpha"];  // GRAPHICS page
        cfg.button_alpha = ba > 0.0 && ba <= 1.0 ? (ba < 0.01 ? 0.0f : (float)ba) : 1.0f;  // (0 % is stored as 0.001: settings_screen save)
    }
    cfg.normal_flip = false;  // (flip normal green: no longer a setting, owner 2026-11-12)
    cfg.normal_strength = 1.0f;  // (0.5 until 2026-12-29, owner: "increase normals too 100 too")
    cfg.contact_shade = true, cfg.contact_strength = 0.9f;  // (no longer settings, owner 2026-11-12)
    cfg.fsr_sharpness = (float)[d doubleForKey:@"fsr_sharpness"];
    cfg.pc_water = true;  // (no longer a setting, owner 2026-11-12)
    cfg.point_light_gain = 1.0f;  // LOCAL LIGHTS
    cfg.water_swells = 1.0f, cfg.wave_size = 3.0f, cfg.wave_strength = 2.0f, cfg.water_sparkle = 0.5f, cfg.water_flow_rot = 0;
    cfg.expert_speed = 1.25f, cfg.haze_amount = 0.4f, cfg.shadow_soft_mul = 0.6f, cfg.water_waves = 2.0f;
    cfg.ssao_timing = [d boolForKey:@"perf_timing"];  // performance log: GPU time of the passes, one frame in 600
    {
        // HDR (owner, 2026-11-12: one switch): the half-float scene and the HDR display together, at the owner's picks -
        // display Very low (peak 1.15), scene lift 30%, glows on, shadow depth True black
        const bool hdr = cfg.hdr != 0;
        cfg.hdr_peak_pick = 1.6f, cfg.hdr_lift_pick = 0.15f;  // HDR PEAK, HDR SCENE LIFT
        cfg.edr_peak = hdr ? cfg.hdr_peak_pick : 0.0f;
        cfg.edr_scene = hdr ? cfg.hdr_lift_pick : 0.0f;
        cfg.edr_glows = hdr;
        cfg.edr_shadow = hdr ? 1.0f : 0.0f;
        const double fps = [d doubleForKey:@"fps"];  // FPS in races: 30 / 40 / 60 / 120 (the nearest; unset = 60; a stored 45 -> 40,
                                                     // 50 -> 60 - those two removed, owner 2026-12-01)
        float pick = 60.0f;
        for (float c : {30.0f, 40.0f, 60.0f, 120.0f})
            if (fps > 0.0 && std::fabs(fps - c) < std::fabs(fps - pick)) pick = c;
        cfg.race_fps = pick;
        cfg.aa_mode = (float)std::clamp((int)std::lround([d doubleForKey:@"aa_mode"]), 0, 6);  // ANTI-ALIASING
        cfg.frame_gen = false;  // (FRAME GENERATION, ios_framegen.mm: removed as a setting)
    }
    guest::host_log(std::string("[ios] build ") +
                    ([[NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleVersion"] UTF8String] ?: "?") + "\n");
    guest::host_log(std::string("[ios] diagnostics: glint ") + (cfg.dbg_glint ? "on" : "off") + ", vertex alpha " +
                    (cfg.dbg_vertex_alpha ? "on" : "off") + ", live lights " + (cfg.dbg_live_lights ? "on" : "off") +
                    ", Vita tone map " + (cfg.dbg_vita_tonemap ? "on" : "off") + " (brightness " +
                    std::to_string(cfg.tonemap_bias).substr(0, 4) + ", vibrance " + std::to_string(cfg.tonemap_vibrance).substr(0, 4) + ")" + ", sun highlight " +
                    std::to_string(cfg.highlight_strength).substr(0, 4) + ", menu light " + std::to_string(cfg.menu_light).substr(0, 4) + " shine " + std::to_string(cfg.menu_shine).substr(0, 4) + ", object light " +
                    std::to_string(cfg.object_light).substr(0, 4) + ", light strength " + std::to_string(cfg.light_gain).substr(0, 4) +
                    ", shadow darkness " + std::to_string(cfg.shadow_strength).substr(0, 4) +
                    ", paint reflection " + std::to_string(cfg.paint_reflect).substr(0, 4) +
                    ", FOV " + std::to_string(cfg.fov_scale).substr(0, 4) +
                    ", sharp shadows " + std::to_string((int)cfg.shadow_near) +
                    ", sector culling " + (cfg.pvs_sector_culling ? "on" : "off") +
                    ", track sun specular " + (cfg.dbg_track_specular ? "on" : "off") +
                    ", saturation " + std::to_string(cfg.tone_saturation).substr(0, 4) + ", contrast " + std::to_string(cfg.tone_contrast).substr(0, 4) + ", kart sun " + std::to_string(cfg.kart_sun).substr(0, 4) + ", contact shade " + (cfg.contact_shade ? std::to_string(cfg.contact_strength).substr(0, 4) : std::string("off")) + ", shade sky light " + std::to_string(cfg.shade_tint).substr(0, 4) + ", distance haze " + (cfg.haze ? std::to_string(cfg.haze_strength).substr(0, 4) + " brightness " + std::to_string(cfg.haze_level).substr(0, 4) : std::string("off")) +
                    ", performance log " + (cfg.ssao_timing ? "on" : "off") + ", AO strength " + std::to_string(cfg.ssao_strength).substr(0, 4) + (cfg.ssao == 2 ? " (AO only view)" : "") + ", water surface " + (cfg.dbg_water13 ? "on" : "off") + ", hide parked HUD " + (cfg.hud_park_cull ? "on" : "off") + ", bridge build-out " + (cfg.bridge_reveal ? "on" : "off") + ", colour grading " + (cfg.colour_grading ? "on" : "off") + ", sun lighting " + (cfg.sun_lit ? "on" : "off") + ", AO (PC) " + (cfg.ssao_pc ? "on" : "off") + ", radial blur " + (cfg.radial_blur ? "on" : "off") + ", PC falloff " + (cfg.pc_falloff ? "on" : "off") + ", shadow cache " + (cfg.shadow_cache ? "on" : "off") + ", 16-bit shadows " + (cfg.shadow_depth16 ? "on" : "off") + ", bloom (PC) " + (cfg.bloom ? "on x" + std::to_string(cfg.bloom_strength).substr(0, 4) + (cfg.bloom_soft ? " soft" : " add") : std::string("off")) + ", local lights x" + std::to_string(cfg.point_light_gain).substr(0, 4) + ", water flow " + std::to_string(cfg.water_flow_rot) + ", water sparkle " + std::to_string(cfg.water_sparkle).substr(0, 4) +
                    ", wave size " + std::to_string(cfg.wave_size).substr(0, 4) + ", wave strength " + std::to_string(cfg.wave_strength).substr(0, 4) + ", swells " + std::to_string(cfg.water_swells).substr(0, 4) + ", wave swells " + std::to_string(cfg.water_waves).substr(0, 4) + "\n");
    // The hitch recorder: PERFORMANCE LOG on, or an automatic test race - not a metered one (perf=1: as in normal play). It ran in all play from 2026-11-26 to 2026-12-25
    // and took 2.3 % of the CPU's energy, pausing the busy threads every 4 ms (owner, 2026-12-25: "yes, do both").
    {
        std::ifstream f(std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/Documents/autorace.txt");
        bool test = f.good();
        for (std::string l; std::getline(f, l);) test = test && l != "perf=1";
        if (cfg.ssao_timing || test) ios::start_profiler(cfg.ssao_timing);
    }
    if (cfg.ssao_timing) {  // every 30 s: the phone's thermal state and this process's CPU use (all threads)
        UIDevice.currentDevice.batteryMonitoringEnabled = YES;
        std::thread([] {
            static const char* kThermal[] = {"nominal", "fair", "serious", "critical"};
            auto cpu = [] {
                struct rusage ru;
                getrusage(RUSAGE_SELF, &ru);
                return ru.ru_utime.tv_sec + ru.ru_stime.tv_sec + (ru.ru_utime.tv_usec + ru.ru_stime.tv_usec) / 1e6;
            };
            auto t0 = std::chrono::steady_clock::now(), start = t0;
            double c0 = cpu();
            for (;;) {
                std::this_thread::sleep_for(std::chrono::seconds(28));
                guest::guest_import_sample(true);
                std::this_thread::sleep_for(std::chrono::seconds(2));
                guest::guest_import_sample(false);
                guest::guest_import_report(2.0);
                auto t1 = std::chrono::steady_clock::now();
                double c1 = cpu(), wall = std::chrono::duration<double>(t1 - t0).count();
                NSInteger th = NSProcessInfo.processInfo.thermalState;
                char b[200];
                std::snprintf(b, sizeof b, "[perf] %.0f min: thermal %s, CPU %.0f%% of one core (last 30 s), battery %.0f%%%s\n",
                              std::chrono::duration<double>(t1 - start).count() / 60.0, th >= 0 && th < 4 ? kThermal[th] : "?",
                              100.0 * (c1 - c0) / wall, UIDevice.currentDevice.batteryLevel * 100.0,
                              NSProcessInfo.processInfo.lowPowerModeEnabled ? ", low power mode" : "");
                guest::host_log(b);
                {   // where it went (owner, 2026-11-03: CPU heat): timers in ms per second of real time, and the busiest threads
                    using guest::g_perf_ns;
                    static uint64_t prev[guest::kPerfCount], prev_draws;
                    uint64_t now[guest::kPerfCount], draws = guest::g_perf_draws.load();
                    for (int k = 0; k < guest::kPerfCount; ++k) now[k] = g_perf_ns[k].load();
                    auto ms = [&](int k) { return (double)(now[k] - prev[k]) / 1e6 / wall; };
                    std::snprintf(b, sizeof b, "[cpu] per s: draw hooks %.0f ms (driver draw %.0f), swap %.0f, physics %.0f; %.0f draws/s\n",
                                  ms(guest::kPerfDrawHook), ms(guest::kPerfDrawDriver), ms(guest::kPerfSwap), ms(guest::kPerfPhysics), (double)(draws - prev_draws) / wall);
                    guest::host_log(b);
                    for (int k = 0; k < guest::kPerfCount; ++k) prev[k] = now[k];
                    prev_draws = draws;
                    static std::map<thread_act_t, double> last;
                    std::vector<std::pair<double, std::string>> rows;
                    thread_act_array_t threads = nullptr;
                    mach_msg_type_number_t n = 0;
                    if (task_threads(mach_task_self(), &threads, &n) == KERN_SUCCESS) {
                        for (mach_msg_type_number_t i = 0; i < n; ++i) {
                            thread_basic_info_data_t info;
                            mach_msg_type_number_t cnt = THREAD_BASIC_INFO_COUNT;
                            if (thread_info(threads[i], THREAD_BASIC_INFO, (thread_info_t)&info, &cnt) == KERN_SUCCESS) {
                                const double t = info.user_time.seconds + info.system_time.seconds + (info.user_time.microseconds + info.system_time.microseconds) / 1e6;
                                auto it = last.find(threads[i]);
                                const double d = it == last.end() ? 0.0 : t - it->second;
                                last[threads[i]] = t;
                                char name[64] = "";
                                if (pthread_t pt = pthread_from_mach_thread_np(threads[i])) pthread_getname_np(pt, name, sizeof name);
                                rows.emplace_back(100.0 * d / wall, name[0] ? name : "(unnamed)");
                            }
                            mach_port_deallocate(mach_task_self(), threads[i]);
                        }
                        vm_deallocate(mach_task_self(), (vm_address_t)threads, n * sizeof(thread_act_t));
                    }
                    std::sort(rows.rbegin(), rows.rend());
                    std::string line = "[cpu] threads:";
                    for (size_t i = 0; i < rows.size() && i < 8 && rows[i].first >= 0.5; ++i) {
                        char t[96];
                        std::snprintf(t, sizeof t, " %s %.0f%%", rows[i].second.c_str(), rows[i].first);
                        line += t;
                    }
                    guest::host_log((line + "\n").c_str());
                }
                t0 = t1;
                c0 = c1;
            }
        }).detach();
    }
    {   // the phone's heat (owner, 2026-11-01: monitor it): shown after the frame rate (Show FPS) and logged the moment
        // iOS reports a change, with the minutes into the session; the [perf] line above repeats it every 30 s
        static const char* kHeat[] = {"nominal", "fair", "serious", "critical"};
        static auto start = std::chrono::steady_clock::now();
        static NSInteger last = NSProcessInfo.processInfo.thermalState;
        guest::fps::set_thermal((int)last);
        guest::host_log(std::string("[heat] at launch: ") + (last >= 0 && last < 4 ? kHeat[last] : "?") + "\n");
        // memory used and left before iOS closes the app, every 20 s (2027-01-01: an iPhone XS closed on Ocean View, its log only stopped)
        [NSTimer scheduledTimerWithTimeInterval:20.0 repeats:YES block:^(NSTimer*) {
            task_vm_info_data_t vm = {};
            mach_msg_type_number_t n = TASK_VM_INFO_COUNT;
            if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &n) != KERN_SUCCESS) return;
            guest::host_log("[mem] in use " + std::to_string(vm.phys_footprint >> 20) + " MB, left " + std::to_string(os_proc_available_memory() >> 20) + " MB\n");
        }];
        [NSNotificationCenter.defaultCenter addObserverForName:NSProcessInfoThermalStateDidChangeNotification object:nil
                                                         queue:nil usingBlock:^(NSNotification*) {
            NSInteger th = NSProcessInfo.processInfo.thermalState;
            guest::fps::set_thermal((int)th);
            char b[160];
            std::snprintf(b, sizeof b, "[heat] %s -> %s at %.1f min, battery %.0f%%\n", last >= 0 && last < 4 ? kHeat[last] : "?",
                          th >= 0 && th < 4 ? kHeat[th] : "?",
                          std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count() / 60.0,
                          UIDevice.currentDevice.batteryLevel * 100.0);
            guest::host_log(b);
            last = th;
        }];
    }
    {   // SAART+ (kept permanently, owner 2026-10-23): a three-finger tap traces the next frame (draws, textures, uniforms, shader sources and a
        // screenshot) into Documents/logs/gltrace (runtime/gl_frames.cpp gl_request_trace); pulled with the logs
        std::string dir = ios::logs_dir() + "/gltrace";
        [[NSFileManager defaultManager] createDirectoryAtPath:[NSString stringWithUTF8String:dir.c_str()]
                                  withIntermediateDirectories:YES attributes:nil error:nil];
        cfg.gl_trace_dir = dir;
        // captures older than a day are deleted at launch (owner, 2026-10-25: ~4 GB had piled up and the Wi-Fi log
        // pull kept failing)
        NSFileManager* fm = [NSFileManager defaultManager];
        NSString* tdir = [NSString stringWithUTF8String:dir.c_str()];
        NSDate* cutoff = [NSDate dateWithTimeIntervalSinceNow:-24 * 3600];
        int removed = 0;
        unsigned long long freed = 0;
        for (NSString* f in [fm contentsOfDirectoryAtPath:tdir error:nil]) {
            NSString* path = [tdir stringByAppendingPathComponent:f];
            NSDictionary* a = [fm attributesOfItemAtPath:path error:nil];
            if ([a.fileModificationDate compare:cutoff] == NSOrderedAscending) {
                unsigned long long sz = a.fileSize;
                if ([fm removeItemAtPath:path error:nil]) ++removed, freed += sz;
            }
        }
        // ... and at most the 12 newest captures kept (owner, 2026-11-01: 34 from one day, 1.2 GB, in every log pull);
        // a capture is frame_<n>.png + .txt + any frame_<n>_*.png (alpha, shadow maps, AO, shade, the final-pass checker images):
        // one capture per frame_<n>.png, its files deleted together (owner, 2026-11-12: the checker images were counted as
        // captures, so the newest 12 'captures' pushed real ones out and their picture and trace were deleted)
        {
            NSMutableArray* shots = [NSMutableArray array];
            NSArray* all = [fm contentsOfDirectoryAtPath:tdir error:nil];
            NSRegularExpression* main = [NSRegularExpression regularExpressionWithPattern:@"^frame_[0-9]+\\.png$" options:0 error:nil];
            for (NSString* f in all) {
                if ([main numberOfMatchesInString:f options:0 range:NSMakeRange(0, f.length)] == 0) continue;
                NSDictionary* a = [fm attributesOfItemAtPath:[tdir stringByAppendingPathComponent:f] error:nil];
                if (a.fileModificationDate) [shots addObject:@[a.fileModificationDate, [f stringByDeletingPathExtension]]];
            }
            [shots sortUsingComparator:^NSComparisonResult(NSArray* x, NSArray* y) { return [y[0] compare:x[0]]; }];
            for (NSUInteger i = 12; i < shots.count; ++i) {
                NSString* stem = shots[i][1];
                for (NSString* f in all) {
                    if (![f isEqualToString:[stem stringByAppendingString:@".png"]] && ![f isEqualToString:[stem stringByAppendingString:@".txt"]] &&
                        ![f hasPrefix:[stem stringByAppendingString:@"_"]])
                        continue;
                    NSString* path = [tdir stringByAppendingPathComponent:f];
                    unsigned long long sz = [[fm attributesOfItemAtPath:path error:nil] fileSize];
                    if ([fm removeItemAtPath:path error:nil]) ++removed, freed += sz;
                }
            }
        }
        char pb[160];
        snprintf(pb, sizeof pb, "[ios] gltrace: %d files of older captures deleted (older than a day, or beyond the newest 12; %.0f MB)\n", removed, freed / 1048576.0);
        guest::host_log(pb);
    }
    // always (owner, 2026-11-12: smooth race motion and fast race loading no longer settings): even frame times + 60 Hz
    // race physics (runtime/overrides.cpp; 120 Hz at FPS 40); the race loading screen 1 s minimum instead of 20 s
    cfg.exact_clock = true;
    cfg.physics_hz = 60;
    cfg.fruit_machine_min = 1.0f;
    cfg.stunt_swipe_fix = true;  // one stunt per swipe (the game's recogniser counts pixels; ~460 ppi here)
    guest::trailer::settings() = {};  // (the trailer page removed: a stored RECORD or PLAY in Documents/trailer.txt does nothing)
    // in-game EXTRA OPTIONS screen (runtime/settings_screen.cpp): same values and keys as the Settings app page
    guest::HostConfig::PortSettings& ps = cfg.settings;
    ps.tablet = UIDevice.currentDevice.userInterfaceIdiom == UIUserInterfaceIdiomPad;
    ps.shadow_level = (float)std::clamp(shadow_level, 0, 4);
    ps.ao_level = (float)std::clamp(ao_level, 0, 1);
    ps.render_scale = (float)[d doubleForKey:@"render_scale"];
    ps.hdr = [d boolForKey:@"hdr"];
    ps.full_width = [d boolForKey:@"full_width"];
    cfg.save_value = save_look_value;
    char b[200];
    snprintf(b, sizeof b, "[ios] settings read: shadows %d AO %d HDR %d FPS %.0f show_fps %d ultrawide %d render_scale %.2f\n",
             shadow_level, ao_level, (int)[d boolForKey:@"hdr"], cfg.race_fps, (int)[d boolForKey:@"show_fps"], (int)full_width, [d doubleForKey:@"render_scale"]);
    guest::host_log(b);
    snprintf(b, sizeof b, "[ios] drawable %dx%d (scale %.1f), %s, safe area L %d R %d px, gamepad %d, render scale %.2f, SSAO %d\n",
             cfg.width, cfg.height, _scale, full_width ? "full widescreen" : "inset by safe area",
             (int)(safe.left * _scale + 0.5), (int)(safe.right * _scale + 0.5), (int)cfg.gamepad, cfg.render_scale, cfg.ssao);
    guest::host_log(b);

    guest::GlPlatform plat;
    plat.get_proc = gl_get_proc;
    plat.native_display = nullptr;  // EGL_DEFAULT_DISPLAY
    if (cfg.edr_peak > 0.0f) {  // HDR display: values above 1 in the (half-float, extended sRGB) drawable shown brighter than white
        layer.opaque = YES;
        float potential = 1.0f, current = 1.0f;
        if (@available(iOS 16.0, *)) {
            layer.wantsExtendedDynamicRangeContent = YES;
            potential = (float)UIScreen.mainScreen.potentialEDRHeadroom;
            current = (float)UIScreen.mainScreen.currentEDRHeadroom;
        }
        snprintf(b, sizeof b, "[edr] layer EDR on, peak %.2f encoded (%.1fx linear); screen headroom now %.2fx, up to %.2fx\n",
                 cfg.edr_peak, std::pow(cfg.edr_peak, 2.2f), current, potential);
        guest::host_log(b);
    }
    plat.native_window = (__bridge void*)layer;
    {  // our own presentation layer over ANGLE's, always (owner, 2026-11-12): HDR display (EDR) when edr_peak > 0, plain SDR
       // otherwise; it paces the game (60, or 40 in 40 FPS MODE) - the Info.plist lets ProMotion run at 120 Hz, so ANGLE's
       // own vsync-paced swaps would no longer cap the game at 60
        CAMetalLayer* edr = [CAMetalLayer layer];
        edr.bounds = layer.bounds;
        edr.position = CGPointMake(CGRectGetMidX(layer.bounds), CGRectGetMidY(layer.bounds));
        // GL draws rows bottom up into the drawable: shown flipped (free in the compositor)
        edr.affineTransform = CGAffineTransformMakeScale(1.0, -1.0);
        edr.contentsScale = layer.contentsScale;
        edr.opaque = YES;
        [layer addSublayer:edr];
        ios::edr_set_layer((__bridge void*)edr);
        plat.edr_screen_texture = ios::edr_screen_texture;
        plat.edr_present = ios::edr_present;
        plat.edr_begin_frame = ios::edr_begin_frame;
        plat.edr_set_format = ios::edr_set_format;
        plat.edr_set_gain = ios::edr_set_gain;
        plat.fg_hud_texture = [] { return ios::fg_hud_texture(); };
    }
    plat.edr_surface = [](void* w) -> bool {  // HDR display: after ANGLE made the half-float surface on this layer
        CAMetalLayer* l = (__bridge CAMetalLayer*)w;
        CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceExtendedSRGB);
        l.colorspace = cs;
        CGColorSpaceRelease(cs);
        if (@available(iOS 16.0, *)) l.wantsExtendedDynamicRangeContent = YES;
        char t[160];
        snprintf(t, sizeof t, "[edr] layer: pixel format %lu (RGBA16Float = %lu), extended sRGB colour space set\n",
                 (unsigned long)l.pixelFormat, (unsigned long)MTLPixelFormatRGBA16Float);
        guest::host_log(t);
        return l.pixelFormat == MTLPixelFormatRGBA16Float;
    };
    guest::gl_set_platform(plat);
    ios::install_text_rasterizer();
    ios::install_audio_output();
    ios::input_start();

    _link = [CADisplayLink displayLinkWithTarget:self selector:@selector(tick)];
    [_link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];

    std::string lib = ios::lib_path();
    __weak SAARTGameViewController* weakSelf = self;
    static guest::HostThread boot_thread;  // the Android "UI thread"; runs guest code (large stack)
    boot_thread = guest::HostThread([lib, weakSelf] {
        app::BootOptions opt;
        opt.lib_path = lib;
        std::string err;
        if (!app::boot(opt, &err)) {
            guest::host_log("[ios] boot failed: " + err + "\n");
            NSString* msg = [NSString stringWithUTF8String:err.c_str()];
            dispatch_async(dispatch_get_main_queue(), ^{
                UIAlertController* a = [UIAlertController alertControllerWithTitle:@"The game could not start"
                    message:msg preferredStyle:UIAlertControllerStyleAlert];
                [weakSelf presentViewController:a animated:YES completion:nil];
            });
            return;
        }
        for (;;) {  // Android "UI thread": deliver lifecycle requests
            app::process_lifecycle();
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
    });
    boot_thread.detach();
}

- (void)tick {
    ios::input_poll();
    // the display's refresh rate follows what the display links ask (ProMotion): the FPS choice in a race, else 60 - asking
    // nothing kept the panel at 60, where a 25 ms frame rounded up to 33 ms (owner, 2026-11-12: races still at 30)
    const auto& hc = guest::host_config();
    const int rf = (int)std::lround(hc.race_fps), want = hc.racing_now && hc.frame_gen ? 120 : hc.racing_now && rf >= 20 ? rf : 60;
    static int have = 0;
    if (want != have) {
        have = want;
        if (@available(iOS 15.0, *)) _link.preferredFrameRateRange = CAFrameRateRangeMake(want, want, want);
        else _link.preferredFramesPerSecond = want;
        guest::host_log(std::string("[ios] display rate asked: ") + std::to_string(want) + " Hz\n");
    }
}

- (void)pauseGame {
    if (!_link) return;  // game not started yet
    guest::host_log("[ios] app inactive / background: pausing the game\n");  // (black screen after resume, 2026-11-20)
    // Pause and wait until it is delivered (onPause needs the game's render thread running; once paused the
    // presenting thread is held), so no GPU work is submitted after the app leaves the foreground.
    app::request_pause();
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (!app::paused() && std::chrono::steady_clock::now() < deadline)
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    if (!app::paused()) guest::host_log("[ios] pause not delivered within 2 s\n");
}

- (void)resumeGame {
    if (_link) guest::host_log("[ios] app active again: resuming the game\n");
    if (_link) app::request_resume();
}

// ---- touch ----
- (void)sendTouches:(NSSet<UITouch*>*)touches phase:(int)phase {
    const size_t before = _touchIds.size();
    _three = false;
    if (phase == 0) guest::pad_cursor_finger();
    for (UITouch* t in touches) {
        CGPoint p = [t locationInView:_gameView];
        float x = (float)p.x * _scale, y = (float)p.y * _scale;
        void* key = (__bridge void*)t;
        {   // the touch's path (menu flicks): the last ~120 ms
            auto& path = _touchPath[key];
            const double now = t.timestamp;
            path.push_back({now, p});
            while (path.size() > 2 && now - path.front().first > 0.12) path.erase(path.begin());
        }
        if (phase == 0) {  // began
            if (!CGRectContainsPoint(_gameView.bounds, p)) { _touchPath.erase(key); continue; }  // in a black safe-area strip
            {   // a tap on the FPS counter (owner, 2026-12-18): LIGHT DEBUG to its next value; the game never sees the touch
                CGSize sz = _gameView.bounds.size;
                if (sz.width > 0 && sz.height > 0 && guest::gl_fps_counter_hit((float)(p.x / sz.width), (float)(p.y / sz.height))) {
                    _fpsTouch[key] = t.timestamp;  // (decided on release: a short tap cycles LIGHT DEBUG, a long press toggles AI drive)
                    _touchPath.erase(key);
                    continue;
                }
            }
            int id = 0;
            for (bool used = true; used && id < 10;) {
                used = false;
                for (auto& e : _touchIds) used |= e.second == id;
                for (int pid : _pendingUp) used |= pid == id;
                if (used) ++id;
            }
            if (id >= 10) continue;
            int action = _touchIds.empty() ? 0 : 5;  // ACTION_DOWN / ACTION_POINTER_DOWN (pointer index 0)
            _touchIds[key] = id;
            guest::android::push_touch(action, id, x, y);
            CGSize gs = _gameView.bounds.size;
            if (!_steer && gs.width > 0 && p.x < gs.width * 0.5) {
                _steer = key;
                guest::gl_set_steer_touch((float)(p.x / gs.width), (float)(p.y / gs.height), true);
            }
            if (_touchIds.size() == 3) {  // three fingers down: trace the next frame, probing under the third finger (decided
                CGSize sz = _gameView.bounds.size;  // after the whole event: four fingers landing together are not a capture)
                if (sz.width > 0 && sz.height > 0) _probe = CGPointMake(p.x / sz.width, p.y / sz.height), _three = true;
            }
        } else {
            {
                auto ft = _fpsTouch.find(key);
                if (ft != _fpsTouch.end()) {  // (an FPS-counter touch: never the game's)
                    if (phase != 1) {
                        if (t.phase != UITouchPhaseCancelled) {
                            if (t.timestamp - ft->second >= 0.5) guest::quick_race_ai_toggle();  // long press (half a second): AI drive
                            else if (guest::host_config().show_fps) guest::light_debug_cycle();  // (SHOW FPS off: the hold only, no blind taps)
                        }
                        _fpsTouch.erase(ft), _touchPath.erase(key);
                    }
                    continue;
                }
            }
            auto it = _touchIds.find(key);
            if (it == _touchIds.end()) {
                if (phase != 1) _touchPath.erase(key);
                continue;
            }
            if (key == _steer) {
                CGSize gs = _gameView.bounds.size;
                if (gs.width > 0 && gs.height > 0) guest::gl_set_steer_touch((float)(p.x / gs.width), (float)(p.y / gs.height), phase == 1);
                if (phase != 1) _steer = nullptr;
            }
            if (phase == 1) {
                guest::android::push_touch(2, it->second, x, y);  // ACTION_MOVE
            } else {  // ended / cancelled
                int id = it->second;
                _touchIds.erase(it);
                // Menu flicks (owner, 2026-11-19: pamphlets "very sticky", results pages need a swipe "almost across my entire
                // screen ... flicks should be enough"): the game's menus turn pages / scroll by how far the finger went, not
                // how fast. Outside a race (race HUD not updated for 30 frames), a fast release (over 400 points/s in the last
                // ~120 ms) moves the touch on along its direction by speed x 0.10 s (at most a third of the screen) and lifts it two
                // frames later - the game sees a longer swipe, as iOS throws a list. In a race nothing changes (steering,
                // stunt swipes). Checker '[flick] ...'.
                auto pit = _touchPath.find(key);
                bool thrown = false;
                if (pit != _touchPath.end() && pit->second.size() >= 2 && t.phase != UITouchPhaseCancelled &&
                    guest::gl_frame_count() > guest::race_hud_frame() + 30) {
                    const auto& a = pit->second.front();
                    const auto& b = pit->second.back();
                    const double dt = b.first - a.first;
                    if (dt > 0.008) {
                        const double vx = (b.second.x - a.second.x) / dt, vy = (b.second.y - a.second.y) / dt;
                        const double v = std::sqrt(vx * vx + vy * vy);
                        if (v > 400.0) {
                            CGSize gs = _gameView.bounds.size;
                            const double reach = std::min(v * 0.10, 0.33 * std::max(gs.width, gs.height)) / v;  // (owner, 2026-11-19: "less far" - was 0.15 s, half the screen)
                            const float ex = (float)std::clamp(p.x + vx * reach, 0.0, (double)gs.width) * _scale;
                            const float ey = (float)std::clamp(p.y + vy * reach, 0.0, (double)gs.height) * _scale;
                            guest::android::push_touch(2, id, (x + ex) * 0.5f, (y + ey) * 0.5f);  // ACTION_MOVE, half way
                            _pendingUp.push_back(id);
                            const bool last = _touchIds.empty();
                            __weak SAARTGameViewController* weakSelf = self;
                            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(17 * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{
                                guest::android::push_touch(2, id, ex, ey);  // the rest of the throw
                            });
                            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(34 * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{
                                SAARTGameViewController* me = weakSelf;
                                guest::android::push_touch(last && (!me || me->_touchIds.empty()) ? 1 : 6, id, ex, ey);
                                if (me) me->_pendingUp.erase(std::remove(me->_pendingUp.begin(), me->_pendingUp.end(), id), me->_pendingUp.end());
                            });
                            thrown = true;
                            static int logged = 0;
                            if (logged++ < 40) {
                                char b[160];
                                snprintf(b, sizeof b, "[flick] menu flick %.0f pt/s: touch carried on %.0f pt\n", v, v * reach);
                                guest::host_log(b);
                            }
                        }
                    }
                }
                if (pit != _touchPath.end()) _touchPath.erase(pit);
                if (!thrown) guest::android::push_touch(_touchIds.empty() ? 1 : 6, id, x, y);  // ACTION_UP / ACTION_POINTER_UP
            }
        }
    }
    if (phase == 0) {
        const size_t after = _touchIds.size();
        // (the four-finger LOOK cycle replaced by a tap on the FPS counter - owner, 2026-12-18; see _fpsTouch above)
        if (_three && after == 3) {
            guest::gl_set_probe_point((float)_probe.x, (float)_probe.y);
            guest::gl_request_trace();
        }
    }
}
- (void)touchesBegan:(NSSet<UITouch*>*)t withEvent:(UIEvent*)e { [self sendTouches:t phase:0]; }
- (void)touchesMoved:(NSSet<UITouch*>*)t withEvent:(UIEvent*)e { [self sendTouches:t phase:1]; }
- (void)touchesEnded:(NSSet<UITouch*>*)t withEvent:(UIEvent*)e { [self sendTouches:t phase:2]; }
- (void)touchesCancelled:(NSSet<UITouch*>*)t withEvent:(UIEvent*)e { [self sendTouches:t phase:2]; }

@end

// --------------------------------------------------------------------------------------------- import view
@interface SAARTImportViewController : UIViewController <UIDocumentPickerDelegate>
- (void)refresh;  // scene became active (files may have been copied in meanwhile)
@end

@implementation SAARTImportViewController {
    UILabel* _text;
    UIButton* _import;
    UIButton* _start;
    NSMutableString* _log;
}

- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }

- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.systemBackgroundColor;
    _log = [NSMutableString string];
    _text = [[UILabel alloc] init];
    _text.numberOfLines = 0;
    _text.font = [UIFont systemFontOfSize:15];
    _import = [UIButton buttonWithType:UIButtonTypeSystem];
    [_import setTitle:@"Import game files…" forState:UIControlStateNormal];
    _import.titleLabel.font = [UIFont boldSystemFontOfSize:20];
    [_import addTarget:self action:@selector(pick) forControlEvents:UIControlEventTouchUpInside];
    _start = [UIButton buttonWithType:UIButtonTypeSystem];
    [_start setTitle:@"Start" forState:UIControlStateNormal];
    _start.titleLabel.font = [UIFont boldSystemFontOfSize:24];
    [_start addTarget:self action:@selector(start) forControlEvents:UIControlEventTouchUpInside];
    UIStackView* stack = [[UIStackView alloc] initWithArrangedSubviews:@[_text, _import, _start]];
    stack.axis = UILayoutConstraintAxisVertical;
    stack.spacing = 16;
    stack.alignment = UIStackViewAlignmentLeading;
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    UIScrollView* scroll = [[UIScrollView alloc] init];
    scroll.translatesAutoresizingMaskIntoConstraints = NO;
    [scroll addSubview:stack];
    [self.view addSubview:scroll];
    UILayoutGuide* g = self.view.safeAreaLayoutGuide;
    [NSLayoutConstraint activateConstraints:@[
        [scroll.leadingAnchor constraintEqualToAnchor:g.leadingAnchor constant:24],
        [scroll.trailingAnchor constraintEqualToAnchor:g.trailingAnchor constant:-24],
        [scroll.topAnchor constraintEqualToAnchor:g.topAnchor constant:16],
        [scroll.bottomAnchor constraintEqualToAnchor:g.bottomAnchor constant:-16],
        [stack.leadingAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.leadingAnchor],
        [stack.trailingAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.trailingAnchor],
        [stack.topAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.topAnchor],
        [stack.bottomAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.bottomAnchor],
        [stack.widthAnchor constraintEqualToAnchor:scroll.frameLayoutGuide.widthAnchor],
    ]];
}

- (void)viewWillAppear:(BOOL)animated {
    [super viewWillAppear:animated];
    [self refresh];
}

- (void)refresh {
    for (auto& l : ios::organize_documents()) [_log appendFormat:@"%s\n", l.c_str()];
    auto missing = ios::missing_files();
    NSMutableString* s = [NSMutableString stringWithString:
        @"Sonic & All-Stars Racing Transformed — recompiled\n\n"
         "This app contains no game files. Import your own copies from the Android version you own:\n"
         "  • the APK (the library is extracted from it), and\n"
         "  • the OBB data file (main.….obb).\n"
         "Use the button below, or copy the files into this app's folder with Finder or the Files app.\n\n"];
    if (missing.empty()) {
        [s appendString:@"All files are in place.\n"];
    } else {
        [s appendString:@"Still missing:\n"];
        for (auto& m : missing) [s appendFormat:@"  • %s\n", m.c_str()];
    }
    if (_log.length) [s appendFormat:@"\n%@", _log];
    _text.text = s;
    _start.hidden = !missing.empty();
}

- (void)pick {
    UIDocumentPickerViewController* p = [[UIDocumentPickerViewController alloc] initForOpeningContentTypes:@[UTTypeItem] asCopy:YES];
    p.allowsMultipleSelection = YES;
    p.delegate = self;
    [self presentViewController:p animated:YES completion:nil];
}

- (void)documentPicker:(UIDocumentPickerViewController*)c didPickDocumentsAtURLs:(NSArray<NSURL*>*)urls {
    [_log appendString:@"Importing…\n"];
    [self refresh];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSMutableString* out = [NSMutableString string];
        for (NSURL* u in urls) [out appendFormat:@"%s\n", ios::import_file(u.path.UTF8String).c_str()];
        dispatch_async(dispatch_get_main_queue(), ^{
            [self->_log appendString:out];
            [self refresh];
        });
    });
}

- (void)start {
    self.view.window.rootViewController = [[SAARTGameViewController alloc] init];
}

@end

// ------------------------------------------------------------------------------------------ scene delegate
@interface SAARTSceneDelegate : UIResponder <UIWindowSceneDelegate>
@property(strong, nonatomic) UIWindow* window;
@end

@implementation SAARTSceneDelegate
- (void)scene:(UIScene*)scene willConnectToSession:(UISceneSession*)session options:(UISceneConnectionOptions*)opts {
    if (![scene isKindOfClass:[UIWindowScene class]]) return;
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene*)scene];
    if (ios::missing_files().empty())
        self.window.rootViewController = [[SAARTGameViewController alloc] init];
    else
        self.window.rootViewController = [[SAARTImportViewController alloc] init];
    [self.window makeKeyAndVisible];
}

- (void)sceneDidBecomeActive:(UIScene*)scene {
    UIViewController* root = self.window.rootViewController;
    if ([root isKindOfClass:[SAARTGameViewController class]]) [(SAARTGameViewController*)root resumeGame];
    else if ([root isKindOfClass:[SAARTImportViewController class]]) [(SAARTImportViewController*)root refresh];
}

- (void)sceneWillResignActive:(UIScene*)scene { [self pauseGame]; }
- (void)sceneDidEnterBackground:(UIScene*)scene { [self pauseGame]; }  // no-op if already paused

- (void)pauseGame {
    UIViewController* root = self.window.rootViewController;
    if ([root isKindOfClass:[SAARTGameViewController class]]) [(SAARTGameViewController*)root pauseGame];
}
@end

// ------------------------------------------------------------------------------------------- app delegate
@interface SAARTAppDelegate : UIResponder <UIApplicationDelegate>
@end

// The Settings app can keep showing a stale copy of our Settings.bundle page after an update and write values under
// the wrong keys (seen on device: render_scale stored as a toggle's true, which reads as 100%). Log what is stored,
// and drop values of the wrong type and keys the page no longer has, so the registered defaults apply instead.
static void sanitize_settings() {
    NSUserDefaults* d = NSUserDefaults.standardUserDefaults;
    if (![d boolForKey:@"migr_normal_100"]) {  // owner, 2026-11-08: normal strength back to the 100% default, once
        [d removeObjectForKey:@"normal_strength"];
        [d setBool:YES forKey:@"migr_normal_100"];
    }
    if (![d boolForKey:@"migr_haze_300"]) {  // owner, 2026-11-10: haze strength 300% the default, once
        [d removeObjectForKey:@"haze_strength"];
        [d setBool:YES forKey:@"migr_haze_300"];
    }
    if (![d boolForKey:@"migr_kart_sun_50"]) {  // owner, 2026-11-12: kart sun light 50% the default (stored 90%), once
        [d removeObjectForKey:@"kart_sun"];
        [d setBool:YES forKey:@"migr_kart_sun_50"];
    }
    if (![d boolForKey:@"migr_settings_v2"]) {  // owner, 2026-11-12 settings cleanup: the old switches into the new choices, once
        NSDictionary* old = [d persistentDomainForName:NSBundle.mainBundle.bundleIdentifier] ?: @{};
        auto flag = [&](NSString* k, bool def) { id v = old[k]; return [v isKindOfClass:NSNumber.class] ? [v boolValue] : def; };
        auto num = [&](NSString* k, double def) { id v = old[k]; return [v isKindOfClass:NSNumber.class] ? [v doubleValue] : def; };
        // (only from old switches that are there: a fresh install has none and keeps the registered defaults - it got shadows HIGH, AO HIGH
        // out of this and the rename below; owner, 2026-12-29: "make medium default and ao low")
        // (the old defaults: shadows on at MEDIUM, AO on at full resolution, 40 FPS mode off)
        const double sq = std::clamp(std::round(num(@"shadow_quality", 2.0)), 1.0, 3.0);
        if (!old[@"shadow_level"] && (old[@"shadows"] || old[@"shadow_quality"])) [d setDouble:flag(@"shadows", true) ? sq : 0.001 forKey:@"shadow_level"];
        if (!old[@"ao_level"] && (old[@"ssao"] || old[@"ao_quarter"])) [d setDouble:flag(@"ssao", true) ? (flag(@"ao_quarter", false) ? 1.0 : 2.0) : 0.001 forKey:@"ao_level"];
        if (!old[@"fps"] && old[@"fps40"]) [d setDouble:flag(@"fps40", false) ? 40.0 : 60.0 forKey:@"fps"];
        [d setBool:YES forKey:@"migr_settings_v2"];
        char m[160];
        snprintf(m, sizeof m, "[ios] settings cleanup: shadow level %.0f, AO level %.0f, FPS %.0f (from the old switches)\n",
                 [d doubleForKey:@"shadow_level"], [d doubleForKey:@"ao_level"], [d doubleForKey:@"fps"]);
        guest::host_log(m);
    }
    if (![d boolForKey:@"migr_shadow_v3"]) {  // owner, 2026-12-22: the old LOW is the new HIGH, the old MEDIUM (and HIGH) VERY HIGH, on iPads only; once
        id v = ([d persistentDomainForName:NSBundle.mainBundle.bundleIdentifier] ?: @{})[@"shadow_level"];
        const int was = [v isKindOfClass:NSNumber.class] ? (int)std::lround([v doubleValue]) : -1;
        const bool pad = UIDevice.currentDevice.userInterfaceIdiom == UIUserInterfaceIdiomPad;
        if (was >= 1) [d setDouble:was >= 2 && pad ? 4.0 : 3.0 forKey:@"shadow_level"];
        [d setBool:YES forKey:@"migr_shadow_v3"];
        guest::host_log("[ios] shadow levels renamed: stored " + std::to_string(was) + " -> " + std::to_string((int)std::lround([d doubleForKey:@"shadow_level"])) + "\n");
    }
    NSDictionary* stored = [d persistentDomainForName:NSBundle.mainBundle.bundleIdentifier] ?: @{};
    NSSet* toggles = [NSSet setWithArray:@[@"migr_normal_100", @"migr_haze_300", @"migr_kart_sun_50", @"migr_settings_v2", @"migr_shadow_v3", @"hdr", @"full_width", @"show_fps",
                                           @"perf_log", @"fsr", @"bloom_pc", @"bloom_soft", @"radial_blur", @"pc_falloff", @"shadow_cache", @"shadow_depth16", @"quick_race_ai", @"slope_share", @"frame_gen", @"auto_exposure",
                                           @"perf_timing"]];
    // every switch and choice list on our Settings page, from the page itself (owner, 2026-10-31: Diagnostics choices
    // reset with each new build - keys added later were missing from the hand-written lists below and were dropped)
    NSMutableDictionary* page_bool = [NSMutableDictionary dictionary];   // key -> @YES
    NSMutableDictionary* page_range = [NSMutableDictionary dictionary];  // key -> @[min, max] of its listed values
    {
        NSString* root = [NSBundle.mainBundle pathForResource:@"Root" ofType:@"plist" inDirectory:@"Settings.bundle"];
        NSDictionary* plist = root ? [NSDictionary dictionaryWithContentsOfFile:root] : nil;
        for (NSDictionary* spec in plist[@"PreferenceSpecifiers"] ?: @[]) {
            NSString* key = spec[@"Key"], *type = spec[@"Type"];
            if (!key || !type) continue;
            if ([type isEqualToString:@"PSToggleSwitchSpecifier"]) page_bool[key] = @YES;
            else if ([type isEqualToString:@"PSMultiValueSpecifier"]) {
                double lo = 1e300, hi = -1e300;
                for (id x in spec[@"Values"] ?: @[])
                    if ([x isKindOfClass:NSNumber.class]) lo = MIN(lo, [x doubleValue]), hi = MAX(hi, [x doubleValue]);
                if (lo <= hi) page_range[key] = @[@(lo), @(hi)];
            }
        }
    }
    NSMutableString* log = [NSMutableString stringWithString:@"[ios] stored settings:"];
    NSMutableArray* bad = [NSMutableArray array];
    for (NSString* k in [stored.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
        id v = stored[k];
        bool is_bool = [v isKindOfClass:NSNumber.class] && CFGetTypeID((__bridge CFTypeRef)v) == CFBooleanGetTypeID();
        bool ok;
        if (page_bool[k]) {
            ok = is_bool;
        } else if (page_range[k] && ![k isEqualToString:@"render_scale"]) {
            const double x = [v isKindOfClass:NSNumber.class] ? [v doubleValue] : 0;
            const double lo = [page_range[k][0] doubleValue], hi = [page_range[k][1] doubleValue];
            ok = !is_bool && [v isKindOfClass:NSNumber.class] && x >= lo - 1e-3 && x <= hi + 1e-3;
            // a choice whose value is 1 (or 0) is stored by the Settings app as a switch: kept as its number (owner,
            // 2026-11-10: Upscaler MetalFX dropped; 2026-11-11: Local light strength 1x and Tone curve brightness 1.0
            // reset at every launch - point_light_gain=on(dropped))
            if (is_bool) {
                const double b = [v boolValue] ? 1.0 : 0.0;
                if (b >= lo - 1e-3 && b <= hi + 1e-3) {
                    [d setDouble:b forKey:k];
                    ok = true;
                }
            }
        } else if ([k isEqualToString:@"render_scale"]) {  // (motion_blur / glow: removed features, dropped when stored)
            double x = [v isKindOfClass:NSNumber.class] ? [v doubleValue] : 0;
            ok = !is_bool && x >= 0.199 && x <= 1.001;  // 20% .. 100% (settings screen steps of 10)
        } else if ([k isEqualToString:@"tone_brightness"] || [k isEqualToString:@"tone_vibrance"] || [k isEqualToString:@"highlight_strength"] || [k isEqualToString:@"object_light"] || [k isEqualToString:@"ao_strength"] || [k isEqualToString:@"ao_radius"] || [k isEqualToString:@"ao_strength_v2"] || [k isEqualToString:@"menu_light"] || [k isEqualToString:@"menu_shine"] ||
                   [k isEqualToString:@"expert_speed"] || [k isEqualToString:@"light_gain"] || [k isEqualToString:@"contact_strength"] || [k isEqualToString:@"kart_sun"] || [k isEqualToString:@"button_alpha"] || [k isEqualToString:@"normal_strength"] || [k isEqualToString:@"shadow_strength"] || [k isEqualToString:@"shadow_ambient"] || [k isEqualToString:@"paint_reflect"] || [k isEqualToString:@"fov_scale"] || [k isEqualToString:@"shadow_near"] || [k isEqualToString:@"water_flow_rot"] || [k isEqualToString:@"water_sparkle"] || [k isEqualToString:@"wave_size"] || [k isEqualToString:@"wave_strength"] || [k isEqualToString:@"water_swells"] || [k isEqualToString:@"water_waves"] || [k isEqualToString:@"render_mp_cap"] || [k isEqualToString:@"shadow_soft_mul"] || [k isEqualToString:@"haze_amount"]) {
            double x = [v isKindOfClass:NSNumber.class] ? [v doubleValue] : 0;  // Diagnostics multi-value choices
            ok = !is_bool && (([k isEqualToString:@"water_flow_rot"] && x >= 0.0 && x <= 3.0) || (x > 0.0 && x <= 3.0) ||
                              ([k isEqualToString:@"shadow_near"] && x > 0.0 && x <= 200.0) ||
                              ([k isEqualToString:@"ao_radius"] && x > 0.0 && x <= 32.0) ||
                              ([k isEqualToString:@"normal_strength"] && x > 0.0 && x <= 5.0));
        } else {
            ok = [toggles containsObject:k] && is_bool;
        }
        [log appendFormat:@" %@=%@%@", k, is_bool ? ([v boolValue] ? @"on" : @"off") : v, ok ? @"" : @"(dropped)"];
        if (!ok) [bad addObject:k];
    }
    [log appendString:@"\n"];
    guest::host_log(log.UTF8String);
    for (NSString* k in bad) [d removeObjectForKey:k];
}

@implementation SAARTAppDelegate
- (BOOL)application:(UIApplication*)app didFinishLaunchingWithOptions:(NSDictionary*)opts {
    ios::start_session_log();
    ios_power_install();
    ios::install_crash_handler();
    ios::organize_documents();
    // Settings.bundle defaults are only shown by the Settings app; register the same ones for the process
    // (owner, 2026-11-12 settings cleanup: the settings removed then are fixed at the owner's choices in startGame)
    [NSUserDefaults.standardUserDefaults registerDefaults:@{
        @"render_scale": @0.7, @"render_mp_cap": @1.2, @"shadow_level": @2.0, @"ao_level": @1.0, @"fps": @60.0, @"hdr": @YES, @"full_width": @NO, @"show_fps": @NO, @"rumble": @YES,
        @"button_alpha": @1.0, @"foliage": @1.0, @"sdr_brightness": @1.0, @"tone_vibrance": @0.001, @"fsr": @NO, @"aa_mode": @5, @"perf_timing": @NO, @"fsr_sharpness": @1.0,
        @"bloom_pc": @YES, @"bloom_strength": @0.5, @"bloom_soft": @NO, @"radial_blur": @YES, @"radial_blur_reach": @1.0, @"quick_race_ai": @NO, @"fov_scale": @1.3}];  // (the owner's own settings of 2026-12-27; BUTTON OPACITY 100 at their word)
    sanitize_settings();
    UIApplication.sharedApplication.idleTimerDisabled = YES;  // no screen lock while racing
    return YES;
}

- (UISceneConfiguration*)application:(UIApplication*)app
    configurationForConnectingSceneSession:(UISceneSession*)session
                                   options:(UISceneConnectionOptions*)opts {
    UISceneConfiguration* c = [[UISceneConfiguration alloc] initWithName:@"Default Configuration"
                                                             sessionRole:session.role];
    c.delegateClass = [SAARTSceneDelegate class];
    return c;
}
@end

int main(int argc, char* argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass([SAARTAppDelegate class]));
    }
}
