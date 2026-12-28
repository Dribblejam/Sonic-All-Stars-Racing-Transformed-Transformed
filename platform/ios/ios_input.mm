// iOS gamepad and tilt input (touch is in ios_app.mm), mirroring platform/desktop/desktop_window_win32.cpp:
//   GameController extended gamepad -> one Android gamepad (AKeyEvent keycodes + joystick axes), same button
//   mapping as XInput there (A/B/X/Y, shoulders L1/R1, Menu = START, Options = BACK, D-pad, sticks, triggers);
//   CoreMotion accelerometer -> the game's accelerometer (tilt steering option), converted to Android's
//   convention: Android reports +9.81 m/s^2 on an axis pointing up (iOS reports -1 g), same device axes.
//   The game was laid out for landscape with the device's +x axis up (desktop's virtual pose); in the other
//   landscape orientation x and y are negated so steering keeps its direction.
#import <CoreHaptics/CoreHaptics.h>
#import <CoreMotion/CoreMotion.h>
#import <QuartzCore/QuartzCore.h>
#import <GameController/GameController.h>

#include <cmath>
#include <atomic>
#include <set>

#include "android/android.h"
#include "imports_internal.h"
#include <string>
#include "gl_bridge.h"
#include "host_config.h"
#include "ios_platform.h"
#include "pad_cursor.h"

namespace {

enum {
    kKeyBack = 4, kDpadUp = 19, kDpadDown = 20, kDpadLeft = 21, kDpadRight = 22, kButtonA = 96, kButtonB = 97,
    kButtonX = 99, kButtonY = 100, kButtonL1 = 102, kButtonR1 = 103, kButtonL2 = 104, kButtonR2 = 105, kButtonStart = 108,
};
enum { kAxisX = 0, kAxisY = 1, kAxisZ = 11, kAxisRZ = 14, kAxisLTrigger = 17, kAxisRTrigger = 18 };

struct PadState {
    float axes[48] = {};
    std::set<int> keys;
};
PadState g_sent;
CMMotionManager* g_motion = nil;
bool g_landscape_left = false;

// Rumble -> Core Haptics (owner, 2026-11-28). The runtime mixes the rumble (gl_rumble_mix: the game's events, boost / hit
// pulses, the engine hum) to one intensity and sharpness; here ONE looping continuous player plays it, its strength set
// through dynamic parameters - not a player per event (2026-11-28 logs: per-event players failed often, "Couldn't
// communicate with a helper application" / -4810, and engines churned). On the controller (GCController.haptics, the
// DualSense) or, without one, the phone (no engine hum there). A failing engine is dropped and made again 1 s later.
struct Haptics {
    CHHapticEngine* engine = nil;
    id<CHHapticAdvancedPatternPlayer> player = nil;
    GCController* owner = nil;
    bool have_owner = false, running = false;
    bool pad_seen = false;  // a controller was used this session: no phone engine from then on
    std::atomic<bool> dead{false};
    double next_make = 0, last_send = 0;
    float sent_amp = -1, sent_sharp = -1;
    int fails = 0, logs = 0, sends = 0;
};
Haptics g_hap;

void hap_log(const std::string& s) {
    if (g_hap.logs++ < 40) guest::host_log("[rumble] " + s + "\n");
}

// the player / engine stopped, guarded (owner's crash 2026-12-11: the app went to the background, the system stopped the engine,
// and stopping its player then threw 'CHHapticEngine checkEngineRunning: self.running', an uncaught NSException - abort)
void hap_stop_all() {
    @try {
        if (g_hap.player && !g_hap.dead.load()) [g_hap.player stopAtTime:CHHapticTimeImmediate error:nil];
    } @catch (NSException* e) {
        hap_log(std::string("player stop threw: ") + (e.reason.UTF8String ?: "?"));
    }
    @try {
        if (g_hap.engine) [g_hap.engine stopWithCompletionHandler:nil];
    } @catch (NSException* e) {
        hap_log(std::string("engine stop threw: ") + (e.reason.UTF8String ?: "?"));
    }
}

void hap_drop(double now, const char* why, NSError* err) {
    hap_log(std::string("engine dropped after ") + std::to_string(g_hap.fails + 1) + " (" + why + (err ? std::string(": ") + err.localizedDescription.UTF8String : std::string()) + "), again in 1 s");
    hap_stop_all();
    g_hap.engine = nil, g_hap.player = nil, g_hap.running = false;
    ++g_hap.fails;
    // back off: 1, 2, 4, 8 s (2026-11-28 log: an engine every second, 39 drops, none worked)
    g_hap.next_make = now + std::min(8.0, (double)(1 << std::min(g_hap.fails - 1, 3)));
}

void hap_ensure(GCController* pad, double now) {
    if (pad) g_hap.pad_seen = true;
    // no phone engine while / after a controller is used (2026-11-28 log: the phone engine was running when the DualSense
    // connected, and every controller engine failed after; the one time a controller play worked, no phone engine existed),
    // and the phone engine made only when there is something to play (hap_update)
    if (!pad && g_hap.pad_seen) return;
    if (!g_hap.have_owner || g_hap.owner != pad) {
        hap_stop_all();
        g_hap.engine = nil, g_hap.player = nil, g_hap.running = false;
        g_hap.owner = pad, g_hap.have_owner = true, g_hap.fails = 0, g_hap.next_make = now;
    }
    if (g_hap.engine && g_hap.dead.exchange(false)) hap_drop(now, "stopped by the system", nil);
    if (g_hap.engine || now < g_hap.next_make) return;
    CHHapticEngine* e = nil;
    const bool handles = (g_hap.fails / 2) % 2 == 1;
    if (pad) {
        if (@available(iOS 14.0, *)) {
            if (pad.haptics) e = [pad.haptics createEngineWithLocality:handles ? GCHapticsLocalityHandles : GCHapticsLocalityDefault];
        }
    } else if (CHHapticEngine.capabilitiesForHardware.supportsHaptics) {
        e = [[CHHapticEngine alloc] initAndReturnError:nil];
        if (e) e.playsHapticsOnly = YES;
    }
    if (!e) {
        hap_log(pad ? "controller gave no haptics engine" : "phone haptics unavailable");
        g_hap.next_make = now + 5.0;
        return;
    }
    g_hap.dead = false;
    e.stoppedHandler = ^(CHHapticEngineStoppedReason reason) {
        g_hap.dead = true;
        guest::host_log("[rumble] engine stopped by the system, reason " + std::to_string((long)reason) + "\n");
    };
    e.resetHandler = ^{ g_hap.dead = true; };
    NSError* err = nil;
    [e startAndReturnError:&err];
    g_hap.engine = e;
    if (err) { hap_drop(now, "start failed", err); return; }
    // the looping player: a 30 s continuous event at full intensity, looped; its strength is the intensity control (0 = silent)
    CHHapticEvent* hum = [[CHHapticEvent alloc] initWithEventType:CHHapticEventTypeHapticContinuous parameters:@[
        [[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticIntensity value:1.0f],
        [[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticSharpness value:0.3f]] relativeTime:0 duration:30.0];
    CHHapticPattern* p = [[CHHapticPattern alloc] initWithEvents:@[hum] parameters:@[] error:&err];
    g_hap.player = p ? [e createAdvancedPlayerWithPattern:p error:&err] : nil;
    if (!g_hap.player) { hap_drop(now, "player", err); return; }
    g_hap.player.loopEnabled = YES;
    g_hap.player.loopEnd = 30.0;
    g_hap.sent_amp = g_hap.sent_sharp = -1;
    hap_log(std::string("engine + looping player made on the ") +
            (pad ? std::string(pad.vendorName.UTF8String ?: "controller") + (handles ? " (handles)" : " (default locality)") : "phone"));
}

// once a poll: the mix -> the player (started on the first sound, parameters only when they change or every 0.5 s)
void hap_update(GCController* pad, double now) {
    float amp = 0, sharp = 0.3f;
    bool eng = false;
    guest::gl_rumble_mix(&amp, &sharp, &eng);  // (also with RUMBLE off: it drops the events that have run out)
    if (!guest::host_config().rumble) {  // RUMBLE off: the engine stopped and let go, not only silent (a running one costs power)
        if (pad) g_hap.pad_seen = true;
        if (g_hap.engine) {
            hap_stop_all();
            hap_log("RUMBLE off: haptic engine stopped");
        }
        g_hap.engine = nil, g_hap.player = nil, g_hap.running = false, g_hap.have_owner = false;
        return;
    }
    if (!pad && eng) amp = 0;  // (the hum on the controller only)
    if (!pad) amp *= 0.35f;  // the phone at about a third (owner, 2026-11-28: "reduce the intensity of haptics in phone mode across
                             // the board. my hands get tingly")
    if (pad || amp > 0.005f || g_hap.engine) hap_ensure(pad, now);
    if (!g_hap.engine || !g_hap.player || g_hap.dead.load()) return;
    NSError* err = nil;
    @try {
    if (!g_hap.running) {
        if (amp <= 0.005f) return;
        [g_hap.player startAtTime:CHHapticTimeImmediate error:&err];
        if (err) { hap_drop(now, "player start", err); return; }
        g_hap.running = true;
        g_hap.sent_amp = -1;
    }
    if (std::fabs(amp - g_hap.sent_amp) < 0.02f && std::fabs(sharp - g_hap.sent_sharp) < 0.05f && now - g_hap.last_send < 0.5) return;
    NSArray* ps = @[[[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticIntensityControl value:amp relativeTime:0],
                    [[CHHapticDynamicParameter alloc] initWithParameterID:CHHapticDynamicParameterIDHapticSharpnessControl value:sharp - 0.3f relativeTime:0]];
    [g_hap.player sendParameters:ps atTime:CHHapticTimeImmediate error:&err];
    if (err) { hap_drop(now, "send", err); return; }
    if (g_hap.sends++ < 2 || (amp > 0.5f && g_hap.sends < 400 && g_hap.sends % 100 == 0)) hap_log("sent intensity " + std::to_string(amp));
    g_hap.sent_amp = amp, g_hap.sent_sharp = sharp, g_hap.last_send = now;
    } @catch (NSException* e) {
        hap_log(std::string("player call threw: ") + (e.reason.UTF8String ?: "?"));
        hap_drop(now, "exception", nil);
    }
}

}  // namespace

namespace ios {

void input_start() {
    g_motion = [[CMMotionManager alloc] init];
    if (g_motion.accelerometerAvailable) {
        g_motion.accelerometerUpdateInterval = 1.0 / 60.0;
        [g_motion startAccelerometerUpdates];
    }
    [GCController startWirelessControllerDiscoveryWithCompletionHandler:nil];
    // neutral landscape pose until the first reading
    guest::android::set_accelerometer(9.80665f * 0.70710678f, 0.0f, 9.80665f * 0.70710678f);
}

void input_set_landscape_left(bool left) { g_landscape_left = left; }

void input_poll() {
    // tilt
    CMAccelerometerData* a = g_motion.accelerometerData;
    if (a) {
        const float g = 9.80665f;
        float x = (float)-a.acceleration.x * g, y = (float)-a.acceleration.y * g, z = (float)-a.acceleration.z * g;
        if (g_landscape_left) x = -x, y = -y;
        guest::android::set_accelerometer(x, y, z);
    }
    // gamepad: first extended gamepad
    PadState now;
    bool pad = false;
    for (GCController* c in [GCController controllers]) {
        GCExtendedGamepad* p = c.extendedGamepad;
        if (!p) continue;
        now.axes[kAxisX] = p.leftThumbstick.xAxis.value;
        now.axes[kAxisY] = -p.leftThumbstick.yAxis.value;  // Android: down is positive
        bool a_button = p.buttonA.isPressed;
        guest::pad_cursor_update(CACurrentMediaTime(), true, &now.axes[kAxisX], &now.axes[kAxisY], &a_button);  // menus: the stick and A / Cross are the cursor's
        // inverted pitch while the player flies (owner, 2026-11-28: "invert flying controls for controller"): stick back = nose
        // up. On the pad's stick, so the game's own flying (rolling starts) is untouched.
        if (guest::gl_player_flying()) now.axes[kAxisY] = -now.axes[kAxisY];
        // right stick y NOT flipped (owner, 2026-11-28: "up stunt seems backwards" with the Android flip, down positive), and
        // held at its strongest push for 100 ms ("stunts dont always seem to register": a quick flick could start and end
        // between two game frames)
        {
            static float hold_x = 0, hold_y = 0;
            static double hold_until = 0;
            const float rx = p.rightThumbstick.xAxis.value, ry = p.rightThumbstick.yAxis.value;
            const double t = CACurrentMediaTime();
            if (rx * rx + ry * ry > 0.25f && rx * rx + ry * ry >= hold_x * hold_x + hold_y * hold_y) hold_x = rx, hold_y = ry, hold_until = t + 0.1;
            const bool held = t < hold_until && rx * rx + ry * ry < hold_x * hold_x + hold_y * hold_y;
            now.axes[kAxisZ] = held ? hold_x : rx;
            now.axes[kAxisRZ] = held ? hold_y : ry;
            if (t >= hold_until) hold_x = hold_y = 0;
        }
        now.axes[kAxisLTrigger] = p.leftTrigger.value;
        now.axes[kAxisRTrigger] = p.rightTrigger.value;
        struct { GCControllerButtonInput* b; int key; } map[] = {
            {p.dpad.up, kDpadUp}, {p.dpad.down, kDpadDown}, {p.dpad.left, kDpadLeft}, {p.dpad.right, kDpadRight},
            {p.buttonA, kButtonA}, {p.buttonB, kButtonB}, {p.buttonX, kButtonX}, {p.buttonY, kButtonY},
            {p.leftShoulder, kButtonL1}, {p.rightShoulder, kButtonR1}, {p.buttonMenu, kButtonStart},
            {p.buttonOptions, kKeyBack},
        };
        for (auto& m : map)
            if (m.key == kButtonA ? a_button : m.b && m.b.isPressed) now.keys.insert(m.key);
        // the triggers also as Android's L2 / R2 buttons (owner, 2026-11-28: "acceleration does not" / "same for braking" with
        // the axes alone; SlGamepad_Platform::ProcessState falls back to the button bits for its trigger slots)
        if (p.leftTrigger.value > 0.3f) now.keys.insert(kButtonL2);
        if (p.rightTrigger.value > 0.3f) now.keys.insert(kButtonR2);
        pad = true;
        break;
    }
    guest::gl_set_gamepad_connected(pad);
    if (!pad) {
        float none[2] = {0, 0};
        bool no = false;
        guest::pad_cursor_update(CACurrentMediaTime(), false, &none[0], &none[1], &no);
    }
    // rumble: the runtime's mix onto the haptic player (controller first, else the phone)
    {
        GCController* hap_pad = nil;
        for (GCController* c in [GCController controllers])
            if (c.extendedGamepad) { hap_pad = c; break; }
        hap_update(hap_pad, CACurrentMediaTime());
    }
    for (int k : now.keys)
        if (!g_sent.keys.count(k)) guest::android::push_key(0, k);
    for (int k : g_sent.keys)
        if (!now.keys.count(k)) guest::android::push_key(1, k);
    bool changed = false;
    for (int i = 0; i < 48; ++i) changed |= now.axes[i] != g_sent.axes[i];
    if (changed) guest::android::push_joystick(now.axes);
    g_sent = now;
}

}  // namespace ios
