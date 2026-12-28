// Host side of the Android framework the game expects: a fake Java VM (jni.cpp) and the NDK objects
// (ndk.cpp). The platform front end uses this API to play the role of the Android framework.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "cpu_state.h"

namespace guest {
namespace android {

// ---- JNI (jni.cpp) ----
void jni_init();               // builds the JavaVM / JNIEnv function tables in guest memory
uint32_t jni_vm();             // JavaVM*
uint32_t jni_env();            // JNIEnv* (one shared env; JNI calls are serialised on the host)
uint32_t jni_activity();       // jobject of the NativeActivity (ANativeActivity::clazz)
uint32_t jni_callbacks();      // the bridge's JniCallbacks object (0x90 bytes, filled by android_main)
uint64_t jni_call_count();
size_t jni_object_count();  // live Java objects (locals freed at DetachCurrentThread etc.)

// Java bitmaps (android.graphics.Bitmap, ARGB_8888 = RGBA bytes, premultiplied): pixels live in guest
// memory. false if `bitmap` is not a bitmap object.
bool jni_bitmap(uint32_t bitmap, uint32_t* width, uint32_t* height, uint32_t* pixels);

// Text rasterizer provided by the platform layer (Java's Canvas.drawText on Android): coverage mask
// (0-255, w*h bytes, row-major) of one line of UTF-8 text at `size_px`, sized to its advance width
// and ascent+descent height. Returns false if the platform cannot render text.
typedef bool (*TextRasterizer)(const std::string& utf8, float size_px, int* w, int* h, std::vector<uint8_t>* mask);
void set_text_rasterizer(TextRasterizer fn);

// ---- NDK (ndk.cpp) ----
// Allocates ANativeActivity + callbacks table, asset manager, window and input queue objects.
// Returns the guest ANativeActivity*.
uint32_t create_activity();
uint32_t activity_callback(uint32_t activity, int slot);  // guest function pointer from the callbacks table
uint32_t native_window();
uint32_t input_queue();
bool finish_requested();  // ANativeActivity_finish was called

// Queue a touchscreen event for the game (AMOTION_EVENT_ACTION_*: 0 down, 1 up, 2 move), single
// pointer `id` at window pixel (x, y). Thread-safe; wakes the game's looper.
void push_touch(int action, int id, float x, float y);
uint32_t touch_down_count();  // fingers put down so far (any thread)
// Gamepad key event (AKEY_EVENT_ACTION 0 down / 1 up, Android AKEYCODE_*).
void push_key(int action, int keycode);
// Joystick motion event with all 48 AMOTION_EVENT_AXIS_* values (X/Y left stick, Z/RZ right stick,
// LTRIGGER 17 / RTRIGGER 18).
void push_joystick(const float axes[48]);
// An event handle's AInputEvent type / source (0 for an unknown handle) - checkers.
uint32_t event_type(uint32_t handle);
uint32_t event_source(uint32_t handle);
// Accelerometer reading (m/s^2, Android device axes) delivered to the game's sensor queue.
void set_accelerometer(float x, float y, float z);

// Activity callback slots (ANativeActivityCallbacks)
enum {
    kOnStart = 0, kOnResume, kOnSaveInstanceState, kOnPause, kOnStop, kOnDestroy, kOnWindowFocusChanged,
    kOnNativeWindowCreated, kOnNativeWindowResized, kOnNativeWindowRedrawNeeded, kOnNativeWindowDestroyed,
    kOnInputQueueCreated, kOnInputQueueDestroyed, kOnContentRectChanged, kOnConfigurationChanged, kOnLowMemory,
};

}  // namespace android
}  // namespace guest
