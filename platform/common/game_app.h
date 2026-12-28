// The part of the Android framework every front end plays (desktop, iOS): launch the recompiled game and
// drive its activity lifecycle. Portable C++17; platform layers supply the window, GL, audio and input.
//
// Threads: boot() and process_lifecycle() run on one host thread, which acts as Android's UI thread (activity
// callbacks are invoked on it with the process's main CPU state). request_pause()/request_resume() may be
// called from any thread; they take effect at the next process_lifecycle().
#pragma once

#include <cstdint>
#include <functional>
#include <string>

namespace app {

struct BootOptions {
    std::string lib_path;          // the game's libASN_App_Android_10_Unity.so
    double timeout_s = 120;        // give up if android_main never registers OBBVerified
    std::function<void()> pump;    // called while waiting (platform event pump); may be empty
};

// Loads the library, runs its constructors, then ANativeActivity_onCreate, onStart, onResume,
// onNativeWindowCreated, onInputQueueCreated, onWindowFocusChanged(1), and finally calls
// JniCallbacks::OBBVerified(true) once android_main has registered it (the Java side's OBB check).
// Set HostConfig and gl_set_platform() before calling. Returns false with *err on failure.
bool boot(const BootOptions& opt, std::string* err);

// Backgrounding as Android does it: onWindowFocusChanged(0), onPause, onStop; returning: onStart, onResume,
// onWindowFocusChanged(1). While paused, the presenting thread is held after each eglSwapBuffers
// (gl_set_present_paused), so no GPU work is submitted (iOS forbids it in the background).
void request_pause();
void request_resume();
bool paused();
// Delivers pending lifecycle requests (UI thread). Returns true if anything was delivered.
bool process_lifecycle();

}  // namespace app
