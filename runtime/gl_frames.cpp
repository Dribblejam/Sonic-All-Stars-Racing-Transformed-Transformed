// Frame counting and screenshot requests shared by both GL implementations (gl_bridge.h).
#include <atomic>
#include <condition_variable>
#include <map>
#include <mutex>

#include "gl_bridge.h"
#include "gl_shadows.h"
#include "host_config.h"
#include "imports_internal.h"

namespace guest {
namespace {
std::atomic<uint64_t> g_frames{0};
void (*g_hook)(uint64_t) = nullptr;
std::mutex g_mu;
std::map<uint64_t, std::string> g_shots;
std::mutex g_gate_mu;
std::condition_variable g_gate_cv;
bool g_gate_paused = false;
}  // namespace

void gl_set_present_paused(bool paused) {
    {
        std::lock_guard<std::mutex> lk(g_gate_mu);
        g_gate_paused = paused;
    }
    g_gate_cv.notify_all();
}

uint64_t gl_frame_count() { return g_frames.load(); }
void gl_set_frame_hook(void (*hook)(uint64_t)) { g_hook = hook; }
uint64_t gl_frame_presented() {
    uint64_t n = ++g_frames;
    if (g_hook)
        g_hook(n);
    std::unique_lock<std::mutex> lk(g_gate_mu);  // backgrounded: hold the presenting thread here
    g_gate_cv.wait(lk, [] { return !g_gate_paused; });
    return n;
}
void gl_request_screenshot(uint64_t frame, const std::string& path) {
    std::lock_guard<std::mutex> lk(g_mu);
    g_shots[frame] = path;
}
void gl_request_trace() {
    HostConfig& cfg = host_config();
    if (cfg.gl_trace_dir.empty()) return;
    uint64_t frame = g_frames + 2;
    cfg.gl_trace_frame = frame;
    gl_request_screenshot(frame, cfg.gl_trace_dir + "/frame_" + std::to_string(frame) + ".png");
    host_log("[gl] trace requested for frame " + std::to_string(frame) + "\n");
    shadows::log_zone_mark();
}
// small final-picture copies (gl_ssao final_thumb): safe with the HDR screen, unlike the full screenshot
std::map<uint64_t, std::string> g_thumbs;
void gl_request_thumb(uint64_t frame, const std::string& path) {
    std::lock_guard<std::mutex> lk(g_mu);
    g_thumbs[frame] = path;
}
std::string gl_thumb_path(uint64_t frame) {
    std::lock_guard<std::mutex> lk(g_mu);
    auto it = g_thumbs.find(frame);
    if (it == g_thumbs.end()) return std::string();
    std::string p = it->second;
    g_thumbs.erase(it);
    return p;
}
std::string gl_screenshot_path(uint64_t frame) {
    std::lock_guard<std::mutex> lk(g_mu);
    auto it = g_shots.find(frame);
    return it == g_shots.end() ? std::string() : it->second;
}

}  // namespace guest
