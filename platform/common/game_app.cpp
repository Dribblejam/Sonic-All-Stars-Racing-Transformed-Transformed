// Launch and lifecycle driver shared by the front ends (see game_app.h).
#include "game_app.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <mutex>
#include <thread>

#include "android/android.h"
#include "gl_bridge.h"
#include "guest_process.h"
#include "imports.h"
#include "imports_internal.h"

namespace app {
namespace {

// Exported entry points (ELF vaddr + 0x10000 image base; see analysis/entry_candidates.md)
constexpr uint32_t kANativeActivity_onCreate = 0x0034C66C;
constexpr uint32_t kJniCallbacksOBBVerified = 0x24;  // offset of OBBVerified in JniCallbacks

guest::GuestProcess* g_proc = nullptr;  // lives until process exit (guest threads keep running)
uint32_t g_activity = 0;
std::mutex g_mu;
int g_want = 0;                          // pending request: +1 resume, -1 pause, 0 none (latest wins)
std::atomic<bool> g_paused{false};       // lifecycle state as delivered to the game

void step(const char* what) { guest::host_log(std::string("[host] ") + what + "\n"); }

void callback(int slot, std::initializer_list<uint32_t> args, const char* name) {
    step(name);
    guest::guest_invoke(&g_proc->cpu(), guest::android::activity_callback(g_activity, slot), args);
}

}  // namespace

bool boot(const BootOptions& opt, std::string* err) {
    auto t0 = std::chrono::steady_clock::now();
    auto since = [&] { return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(); };
    g_proc = new guest::GuestProcess;
    if (!g_proc->start(opt.lib_path, err)) return false;
    auto ctors = g_proc->constructors();
    for (uint32_t f : ctors) g_proc->call(f);
    char b[96];
    std::snprintf(b, sizeof b, "[host] %zu constructors ran (%.2f s)\n", ctors.size(), since());
    guest::host_log(b);

    namespace A = guest::android;
    g_activity = A::create_activity();
    step("ANativeActivity_onCreate");
    guest::guest_invoke(&g_proc->cpu(), kANativeActivity_onCreate, {g_activity, 0, 0});
    callback(A::kOnStart, {g_activity}, "onStart");
    callback(A::kOnResume, {g_activity}, "onResume");
    callback(A::kOnNativeWindowCreated, {g_activity, A::native_window()}, "onNativeWindowCreated");
    callback(A::kOnInputQueueCreated, {g_activity, A::input_queue()}, "onInputQueueCreated");
    callback(A::kOnWindowFocusChanged, {g_activity, 1}, "onWindowFocusChanged(1)");

    // The Java activity reports a verified OBB through the bridge: JniCallbacks::OBBVerified(true).
    uint32_t cb_slot = A::jni_callbacks() + kJniCallbacksOBBVerified;
    while (g_proc->mem().read32(cb_slot) == 0) {
        if (since() > opt.timeout_s) {
            *err = "android_main never registered OBBVerified";
            return false;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
        if (opt.pump) opt.pump();
    }
    step("JniCallbacks::OBBVerified(true)");
    guest::guest_invoke(&g_proc->cpu(), g_proc->mem().read32(cb_slot), {1});
    return true;
}

void request_pause() {
    std::lock_guard<std::mutex> lk(g_mu);
    g_want = -1;
}

void request_resume() {
    std::lock_guard<std::mutex> lk(g_mu);
    g_want = +1;
}

bool paused() { return g_paused.load(); }

bool process_lifecycle() {
    int want;
    {
        std::lock_guard<std::mutex> lk(g_mu);
        want = g_want;
        g_want = 0;
    }
    if (!g_proc || !g_activity || want == 0) return false;
    namespace A = guest::android;
    if (want < 0 && !g_paused) {
        callback(A::kOnWindowFocusChanged, {g_activity, 0}, "onWindowFocusChanged(0)");
        callback(A::kOnPause, {g_activity}, "onPause");
        callback(A::kOnStop, {g_activity}, "onStop");
        g_paused = true;
        guest::gl_set_present_paused(true);
        return true;
    }
    if (want > 0 && g_paused) {
        guest::gl_set_present_paused(false);
        callback(A::kOnStart, {g_activity}, "onStart");
        callback(A::kOnResume, {g_activity}, "onResume");
        callback(A::kOnWindowFocusChanged, {g_activity, 1}, "onWindowFocusChanged(1)");
        g_paused = false;
        return true;
    }
    return false;
}

}  // namespace app
