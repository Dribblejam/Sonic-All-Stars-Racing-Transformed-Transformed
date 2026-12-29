// Android NDK objects the game imports: ANativeActivity, ALooper, AInputQueue / AInputEvent,
// ANativeWindow, AConfiguration, AAssetManager (APK assets/), ASensor* (no sensors on desktop),
// AndroidBitmap (no Java bitmaps yet) and ANativeActivity_finish.
//
// All NDK handles are small zeroed guest blocks used only as identities; the state lives on the host.
#include <atomic>
#include <algorithm>
#include <chrono>
#include <cstring>
#include <deque>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <vector>

#include "../trailer.h"
#include "android.h"
#include "guest_io.h"
#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

namespace guest {
namespace android {
namespace {

constexpr int kPollTimeout = -3, kPollError = -4;  // ALOOPER_POLL_*

std::mutex g_mu;  // guards the tables below (never held while calling guest code)
uint32_t g_window = 0, g_queue = 0, g_assets = 0, g_sensor_mgr = 0;
bool g_finish = false;

// ---- loopers ----
struct Source {
    enum Type { kFd, kInputQueue, kSensorQueue } type;
    int fd;  // kFd only
    int ident;
    uint32_t events, callback, data, owner;  // owner: input/sensor queue handle
};
struct Looper {
    std::vector<Source> sources;
};
std::unordered_map<uint32_t, std::unique_ptr<Looper>> g_loopers;  // guest handle -> looper
thread_local uint32_t t_looper = 0;

// ---- input ----
struct Pointer {
    int32_t id;
    float x, y, pressure;
};
struct Event {
    uint32_t type, source, device, action, flags, keycode;
    int64_t time_ns;
    std::vector<Pointer> pointers;
    float axes[48];  // AMotionEvent_getAxisValue (joystick events); touch reports x/y/pressure
};

int64_t now_ns() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

// ---- virtual accelerometer (desktop has none; the front end drives it) ----
struct Sensor {
    bool enabled = false;
    int64_t period_ns = 16666667;  // ASensorEventQueue_setEventRate
    int64_t last_ns = 0;
    float xyz[3] = {0, 0, 0};
};
Sensor g_accel;
uint32_t g_accel_handle = 0, g_accel_queue = 0;
std::deque<uint32_t> g_pending;                        // events waiting in the input queue
std::unordered_map<uint32_t, Event> g_events;          // guest handle -> event
std::vector<uint32_t> g_free_event_handles;

// ---- APK assets ----
struct ZipEntry {
    uint32_t method, csize, usize, local_off;
};
std::map<std::string, ZipEntry> g_apk;  // "assets/..." entries
std::string g_apk_path;
struct Asset {
    std::vector<uint8_t> data;
    size_t pos = 0;
};
std::unordered_map<uint32_t, std::unique_ptr<Asset>> g_open_assets;

uint32_t le32(const uint8_t* p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
uint32_t le16(const uint8_t* p) { return p[0] | p[1] << 8; }

void load_apk_index() {
    g_apk_path = host_config().original_dir + "/game.apk";
    std::error_code ec;
    if (!std::filesystem::exists(g_apk_path, ec))  // (the bench: the owner's file under any name; the app names it on import)
        for (auto& f : std::filesystem::directory_iterator(host_config().original_dir, ec))
            if (f.path().extension() == ".apk") g_apk_path = f.path().string();
    std::ifstream in(g_apk_path, std::ios::binary);
    if (!in) {
        host_log("[ndk] no APK at " + g_apk_path + "; AAssetManager will find nothing\n");
        return;
    }
    in.seekg(0, std::ios::end);
    size_t size = (size_t)in.tellg();
    size_t tail_n = std::min<size_t>(size, 0x10000 + 22);
    std::vector<uint8_t> tail(tail_n);
    in.seekg((std::streamoff)(size - tail_n));
    in.read((char*)tail.data(), (std::streamsize)tail_n);
    size_t eocd = std::string::npos;
    for (size_t i = tail_n - 22 + 1; i-- > 0;)
        if (le32(&tail[i]) == 0x06054b50) { eocd = i; break; }
    if (eocd == std::string::npos) {
        host_log("[ndk] APK has no zip directory\n");
        return;
    }
    uint32_t n = le16(&tail[eocd + 10]), cd_size = le32(&tail[eocd + 12]), cd_off = le32(&tail[eocd + 16]);
    std::vector<uint8_t> cd(cd_size);
    in.seekg(cd_off);
    in.read((char*)cd.data(), cd_size);
    size_t p = 0;
    for (uint32_t i = 0; i < n && p + 46 <= cd.size(); ++i) {
        uint32_t nl = le16(&cd[p + 28]), xl = le16(&cd[p + 30]), cl = le16(&cd[p + 32]);
        std::string name((const char*)&cd[p + 46], nl);
        if (name.rfind("assets/", 0) == 0)
            g_apk[name] = {le16(&cd[p + 10]), le32(&cd[p + 20]), le32(&cd[p + 24]), le32(&cd[p + 42])};
        p += 46 + nl + xl + cl;
    }
}

#define F(name) {#name, []([[maybe_unused]] CPUState* c) {
#define END }}

Looper* looper_of(CPUState* c, uint32_t h) {
    auto it = g_loopers.find(h);
    if (it == g_loopers.end())
        import_fatal(c, "unknown ALooper handle");
    return it->second.get();
}

bool source_ready(const Source& s) {
    switch (s.type) {
    case Source::kFd: return io_fd_readable(s.fd);
    case Source::kInputQueue: return !g_pending.empty();
    case Source::kSensorQueue: return s.owner == g_accel_queue && g_accel.enabled && now_ns() - g_accel.last_ns >= g_accel.period_ns;
    }
    return false;
}

Event* event_of(CPUState* c, uint32_t h) {
    auto it = g_events.find(h);
    if (it == g_events.end())
        import_fatal(c, "unknown AInputEvent handle");
    return &it->second;
}
void ret_f32(CPUState* c, float v) { c->r[0] = bits_f32(v); }

const ImportDef kNdk[] = {
    // ---- ALooper ----
    F(ALooper_prepare) {
        std::lock_guard<std::mutex> lk(g_mu);
        if (!t_looper) {
            t_looper = runtime_alloc(16);
            g_loopers[t_looper] = std::make_unique<Looper>();
        }
        c->r[0] = t_looper; } END,
    F(ALooper_forThread) c->r[0] = t_looper; END,
    F(ALooper_addFd) {  // (looper, fd, ident, events, callback, data)
        std::lock_guard<std::mutex> lk(g_mu);
        Looper* l = looper_of(c, c->r[0]);
        Source s{Source::kFd, (int)c->r[1], (int)c->r[2], c->r[3], import_arg(c, 4), import_arg(c, 5), 0};
        for (auto& e : l->sources)
            if (e.type == Source::kFd && e.fd == s.fd) { e = s; c->r[0] = 1; return; }
        l->sources.push_back(s);
        c->r[0] = 1; } END,
    F(ALooper_pollAll) {  // (timeoutMillis, int* outFd, int* outEvents, void** outData)
        int32_t timeout = (int32_t)c->r[0];
        uint32_t out_fd = c->r[1], out_events = c->r[2], out_data = c->r[3];
        uint32_t looper = t_looper;
        if (!looper) { c->r[0] = (uint32_t)kPollError; return; }
        auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout < 0 ? 0 : timeout);
        for (;;) {
            Source ready{};
            bool found = false;
            {
                std::unique_lock<std::mutex> io(io_event_mutex());
                for (;;) {
                    {
                        std::lock_guard<std::mutex> lk(g_mu);
                        for (const Source& s : looper_of(c, looper)->sources)
                            if (source_ready(s)) { ready = s; found = true; break; }
                    }
                    if (found || timeout == 0) break;
                    if (timeout < 0) io_event_cv().wait_for(io, std::chrono::milliseconds(8));  // sensors are time-based
                    else if (io_event_cv().wait_until(io, deadline) == std::cv_status::timeout) break;
                }
            }
            if (!found) { c->r[0] = (uint32_t)kPollTimeout; return; }
            if (ready.callback) {  // int callback(int fd, int events, void* data); 0 = unregister
                uint32_t keep = guest_invoke(c, ready.callback, {(uint32_t)ready.fd, 1, ready.data});
                if (!keep) {
                    std::lock_guard<std::mutex> lk(g_mu);
                    auto& v = looper_of(c, looper)->sources;
                    for (size_t i = 0; i < v.size(); ++i)
                        if (v[i].fd == ready.fd && v[i].owner == ready.owner) { v.erase(v.begin() + i); break; }
                }
                continue;
            }
            if (out_fd) st32(out_fd, (uint32_t)ready.fd);
            if (out_events) st32(out_events, 1);  // ALOOPER_EVENT_INPUT
            if (out_data) st32(out_data, ready.data);
            c->r[0] = (uint32_t)ready.ident;
            return;
        } } END,

    // ---- AInputQueue / events ----
    F(AInputQueue_attachLooper) {  // (queue, looper, ident, callback, data)
        std::lock_guard<std::mutex> lk(g_mu);
        looper_of(c, c->r[1])->sources.push_back(
            Source{Source::kInputQueue, -1, (int)c->r[2], 1, c->r[3], import_arg(c, 4), c->r[0]});
    } END,
    F(AInputQueue_detachLooper) {
        std::lock_guard<std::mutex> lk(g_mu);
        for (auto& l : g_loopers) {
            auto& v = l.second->sources;
            for (size_t i = v.size(); i-- > 0;)
                if (v[i].type == Source::kInputQueue && v[i].owner == c->r[0]) v.erase(v.begin() + i);
        } } END,
    F(AInputQueue_hasEvents) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = g_pending.empty() ? 0 : 1; } END,
    F(AInputQueue_getEvent) {  // (queue, AInputEvent** out) -> >= 0 on success
        std::lock_guard<std::mutex> lk(g_mu);
        if (g_pending.empty()) { c->r[0] = 0xFFFFFFFFu; return; }
        st32(c->r[1], g_pending.front());
        g_pending.pop_front();
        c->r[0] = 0; } END,
    F(AInputQueue_preDispatchEvent) c->r[0] = 0; END,
    F(AInputQueue_finishEvent) {  // (queue, event, handled)
        std::lock_guard<std::mutex> lk(g_mu);
        auto ev = g_events.find(c->r[1]);
        if (ev != g_events.end() && !c->r[2] && ev->second.type == 1)
            stub_hit("input: key " + std::to_string(ev->second.keycode) + " not handled by the game");
        if (g_events.erase(c->r[1])) g_free_event_handles.push_back(c->r[1]); } END,
    F(AInputEvent_getType) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->type; } END,
    F(AInputEvent_getSource) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->source; } END,
    F(AInputEvent_getDeviceId) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->device; } END,
    F(AKeyEvent_getAction) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->action; } END,
    F(AKeyEvent_getFlags) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->flags; } END,
    F(AKeyEvent_getKeyCode) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->keycode; } END,
    F(AMotionEvent_getAction) { std::lock_guard<std::mutex> lk(g_mu); c->r[0] = event_of(c, c->r[0])->action; } END,
    F(AMotionEvent_getEventTime) {
        std::lock_guard<std::mutex> lk(g_mu);
        uint64_t t = (uint64_t)event_of(c, c->r[0])->time_ns;
        c->r[0] = (uint32_t)t;
        c->r[1] = (uint32_t)(t >> 32); } END,
    F(AMotionEvent_getPointerId) {
        std::lock_guard<std::mutex> lk(g_mu);
        Event* e = event_of(c, c->r[0]);
        if (c->r[1] >= e->pointers.size()) import_fatal(c, "AMotionEvent pointer index out of range");
        c->r[0] = (uint32_t)e->pointers[c->r[1]].id; } END,
    F(AMotionEvent_getRawX) {
        std::lock_guard<std::mutex> lk(g_mu);
        Event* e = event_of(c, c->r[0]);
        if (c->r[1] >= e->pointers.size()) import_fatal(c, "AMotionEvent pointer index out of range");
        ret_f32(c, e->pointers[c->r[1]].x); } END,
    F(AMotionEvent_getRawY) {
        std::lock_guard<std::mutex> lk(g_mu);
        Event* e = event_of(c, c->r[0]);
        if (c->r[1] >= e->pointers.size()) import_fatal(c, "AMotionEvent pointer index out of range");
        ret_f32(c, e->pointers[c->r[1]].y); } END,
    F(AMotionEvent_getPressure) {
        std::lock_guard<std::mutex> lk(g_mu);
        Event* e = event_of(c, c->r[0]);
        if (c->r[1] >= e->pointers.size()) import_fatal(c, "AMotionEvent pointer index out of range");
        ret_f32(c, e->pointers[c->r[1]].pressure); } END,

    // ---- ANativeWindow ----
    F(ANativeWindow_getWidth) c->r[0] = (uint32_t)host_config().width; END,
    F(ANativeWindow_getHeight) c->r[0] = (uint32_t)host_config().height; END,
    F(ANativeWindow_setBuffersGeometry) {  // (window, w, h, format): the host window keeps its size
        // (0, 0, 0) = keep the window's size and format, which is exactly what happens here
        if (c->r[1] || c->r[2] || c->r[3])
            stub_hit("ANativeWindow_setBuffersGeometry(" + std::to_string(c->r[1]) + "x" + std::to_string(c->r[2]) +
                     ", fmt " + std::to_string(c->r[3]) + ") ignored");
        c->r[0] = 0; } END,
    F(ANativeWindow_release) END,
    F(ANativeWindow_fromSurface) {  // only used for a secondary (Everyplay) surface
        stub_hit("ANativeWindow_fromSurface -> NULL");
        c->r[0] = 0; } END,

    // ---- AConfiguration ----
    F(AConfiguration_new) { c->r[0] = guest_malloc(64); std::memset(g_guest_mem + c->r[0], 0, 64); } END,
    F(AConfiguration_delete) guest_free(c->r[0]); END,
    F(AConfiguration_fromAssetManager) END,
    F(AConfiguration_getLanguage) { st8(c->r[1], 'e'); st8(c->r[1] + 1, 'n'); } END,
    F(AConfiguration_getCountry) { st8(c->r[1], 'U'); st8(c->r[1] + 1, 'S'); } END,

    // ---- AAssetManager over the APK's assets/ ----
    F(AAssetManager_open) {  // (mgr, filename, mode)
        std::string name = "assets/" + guest_string(c->r[1]);
        std::lock_guard<std::mutex> lk(g_mu);
        auto it = g_apk.find(name);
        if (host_config().trace_files)
            host_log("[file] AAssetManager_open " + name + (it == g_apk.end() ? "  (not in APK)\n" : "\n"));
        if (it == g_apk.end()) { stub_hit("AAssetManager_open(" + name + ") -> NULL (not in APK)"); c->r[0] = 0; return; }
        if (it->second.method != 0)
            import_fatal(c, "AAssetManager_open: " + name + " is deflate-compressed in the APK (inflate not implemented)");
        auto a = std::make_unique<Asset>();
        std::ifstream in(g_apk_path, std::ios::binary);
        uint8_t lh[30];
        in.seekg(it->second.local_off);
        in.read((char*)lh, 30);
        in.seekg(it->second.local_off + 30 + le16(lh + 26) + le16(lh + 28));
        a->data.resize(it->second.usize);
        in.read((char*)a->data.data(), it->second.usize);
        uint32_t h = guest_malloc(16);
        g_open_assets[h] = std::move(a);
        c->r[0] = h; } END,
    F(AAsset_close) {
        std::lock_guard<std::mutex> lk(g_mu);
        if (!g_open_assets.erase(c->r[0])) import_fatal(c, "AAsset_close on an unknown asset");
        guest_free(c->r[0]); } END,
    F(AAsset_getLength) {
        std::lock_guard<std::mutex> lk(g_mu);
        auto it = g_open_assets.find(c->r[0]);
        if (it == g_open_assets.end()) import_fatal(c, "AAsset_getLength on an unknown asset");
        c->r[0] = (uint32_t)it->second->data.size(); } END,
    F(AAsset_read) {
        std::lock_guard<std::mutex> lk(g_mu);
        auto it = g_open_assets.find(c->r[0]);
        if (it == g_open_assets.end()) import_fatal(c, "AAsset_read on an unknown asset");
        Asset& a = *it->second;
        size_t n = std::min<size_t>(c->r[2], a.data.size() - a.pos);
        std::memcpy(g_guest_mem + c->r[1], a.data.data() + a.pos, n);
        a.pos += n;
        c->r[0] = (uint32_t)n; } END,
    F(AAsset_seek) {  // (asset, off_t offset, whence) -> new position or -1
        std::lock_guard<std::mutex> lk(g_mu);
        auto it = g_open_assets.find(c->r[0]);
        if (it == g_open_assets.end()) import_fatal(c, "AAsset_seek on an unknown asset");
        Asset& a = *it->second;
        int64_t base = c->r[2] == 0 ? 0 : c->r[2] == 1 ? (int64_t)a.pos : (int64_t)a.data.size();
        int64_t p = base + (int32_t)c->r[1];
        if (p < 0 || p > (int64_t)a.data.size()) { c->r[0] = 0xFFFFFFFFu; return; }
        a.pos = (size_t)p;
        c->r[0] = (uint32_t)p; } END,

    // ---- sensors: none on the desktop ----
    F(ASensorManager_getInstance) c->r[0] = g_sensor_mgr; END,
    F(ASensorManager_getDefaultSensor) {  // only the accelerometer (type 1) exists, driven by the host
        std::lock_guard<std::mutex> lk(g_mu);
        if (c->r[1] != 1) { stub_hit("ASensorManager_getDefaultSensor(" + std::to_string(c->r[1]) + ") -> NULL"); c->r[0] = 0; return; }
        if (!g_accel_handle) g_accel_handle = runtime_alloc(16);
        c->r[0] = g_accel_handle; } END,
    F(ASensorManager_createEventQueue) {  // (mgr, looper, ident, callback, data)
        std::lock_guard<std::mutex> lk(g_mu);
        uint32_t q = runtime_alloc(16);
        if (!g_accel_queue) g_accel_queue = q;  // the game creates one queue (SlMotionInput)
        looper_of(c, c->r[1])->sources.push_back(
            Source{Source::kSensorQueue, -1, (int)c->r[2], 1, c->r[3], import_arg(c, 4), q});
        c->r[0] = q; } END,
    F(ASensorManager_destroyEventQueue) {
        std::lock_guard<std::mutex> lk(g_mu);
        for (auto& l : g_loopers) {
            auto& v = l.second->sources;
            for (size_t i = v.size(); i-- > 0;)
                if (v[i].type == Source::kSensorQueue && v[i].owner == c->r[1]) v.erase(v.begin() + i);
        }
        c->r[0] = 0; } END,
    F(ASensorEventQueue_enableSensor) {  // (queue, sensor)
        std::lock_guard<std::mutex> lk(g_mu);
        if (c->r[1] != g_accel_handle || !g_accel_handle) { c->r[0] = (uint32_t)-(int32_t)kEINVAL; return; }
        g_accel.enabled = true;
        c->r[0] = 0; } END,
    F(ASensorEventQueue_disableSensor) { std::lock_guard<std::mutex> lk(g_mu); if (c->r[1] == g_accel_handle) g_accel.enabled = false; c->r[0] = 0; } END,
    F(ASensorEventQueue_setEventRate) {  // (queue, sensor, usec)
        std::lock_guard<std::mutex> lk(g_mu);
        if (c->r[1] != g_accel_handle || !g_accel_handle) { c->r[0] = (uint32_t)-(int32_t)kEINVAL; return; }
        g_accel.period_ns = std::max<int64_t>(1000000, (int64_t)c->r[2] * 1000);
        c->r[0] = 0; } END,
    F(ASensorEventQueue_getEvents) {  // (queue, ASensorEvent* events, count): one accelerometer sample when due
        std::lock_guard<std::mutex> lk(g_mu);
        int64_t t = now_ns();
        if (c->r[0] != g_accel_queue || !g_accel.enabled || c->r[2] == 0 || t - g_accel.last_ns < g_accel.period_ns) { c->r[0] = 0; return; }
        g_accel.last_ns = t;
        uint32_t e = c->r[1];
        std::memset(g_guest_mem + e, 0, 104);  // ASensorEvent (32-bit): version, sensor, type, reserved, timestamp, data[16]
        st32(e, 104);
        st32(e + 4, 1);
        st32(e + 8, 1);  // ASENSOR_TYPE_ACCELEROMETER
        st64(e + 16, (uint64_t)t);
        for (int i = 0; i < 3; ++i) st32(e + 24 + 4 * i, bits_f32(g_accel.xyz[i]));
        st8(e + 24 + 12, 3);  // status: ASENSOR_STATUS_ACCURACY_HIGH
        c->r[0] = 1; } END,

    // ---- AndroidBitmap: Java bitmaps are not modelled yet ----
    // ---- AndroidBitmap over the fake JNI's bitmaps (pixels already in guest memory) ----
    F(AndroidBitmap_getInfo) {  // (env, jobject bitmap, AndroidBitmapInfo* {w, h, stride, format, flags})
        uint32_t w, h, px;
        if (!jni_bitmap(c->r[1], &w, &h, &px)) { stub_hit("AndroidBitmap_getInfo on a non-bitmap -> error"); c->r[0] = (uint32_t)-1; return; }
        st32(c->r[2], w); st32(c->r[2] + 4, h); st32(c->r[2] + 8, w * 4);
        st32(c->r[2] + 12, 1);  // ANDROID_BITMAP_FORMAT_RGBA_8888
        st32(c->r[2] + 16, 0);
        c->r[0] = 0; } END,
    F(AndroidBitmap_lockPixels) {  // (env, bitmap, void** addr)
        uint32_t w, h, px;
        if (!jni_bitmap(c->r[1], &w, &h, &px)) { stub_hit("AndroidBitmap_lockPixels on a non-bitmap -> error"); c->r[0] = (uint32_t)-1; return; }
        if (c->r[2]) st32(c->r[2], px);
        c->r[0] = 0; } END,
    F(AndroidBitmap_unlockPixels) c->r[0] = 0; END,

    F(ANativeActivity_finish) {
        host_log("[ndk] ANativeActivity_finish\n");
        std::lock_guard<std::mutex> lk(g_mu);
        g_finish = true; } END,
};

// AMotionEvent_getAxisValue(event, axis, pointerIndex) is looked up with dlsym (API 12+)
void get_axis_value(CPUState* c) {
    std::lock_guard<std::mutex> lk(g_mu);
    Event* e = event_of(c, c->r[0]);
    uint32_t axis = c->r[1], i = c->r[2];
    if (i >= e->pointers.size()) import_fatal(c, "AMotionEvent pointer index out of range");
    ret_f32(c, axis < 48 ? e->axes[axis] : 0.0f);
}

}  // namespace

uint32_t create_activity() {
    const HostConfig& cfg = host_config();
    load_apk_index();
    std::lock_guard<std::mutex> lk(g_mu);
    g_window = runtime_alloc(16);
    g_queue = runtime_alloc(16);
    g_assets = runtime_alloc(16);
    g_sensor_mgr = runtime_alloc(16);
    uint32_t callbacks = runtime_alloc(16 * 4);
    uint32_t a = runtime_alloc(0x28);
    st32(a + 0x00, callbacks);
    st32(a + 0x04, jni_vm());
    st32(a + 0x08, jni_env());
    st32(a + 0x0C, jni_activity());
    st32(a + 0x10, guest_strdup("/data/data/" + cfg.package + "/files"));
    st32(a + 0x14, guest_strdup("/sdcard/Android/data/" + cfg.package + "/files"));
    st32(a + 0x18, 19);  // sdkVersion: Android 4.4
    st32(a + 0x1C, 0);   // instance (set by onCreate)
    st32(a + 0x20, g_assets);
    st32(a + 0x24, guest_strdup("/sdcard/Android/obb/" + cfg.package));
    return a;
}

namespace {
void enqueue(const Event& e) {
    {
        std::lock_guard<std::mutex> lk(io_event_mutex());  // looper readiness is checked under it
        std::lock_guard<std::mutex> lk2(g_mu);
        uint32_t h;
        if (!g_free_event_handles.empty()) {
            h = g_free_event_handles.back();
            g_free_event_handles.pop_back();
        } else {
            h = runtime_alloc(16);
        }
        g_events[h] = e;
        g_pending.push_back(h);
    }
    io_event_cv().notify_all();
}
}  // namespace

std::atomic<uint32_t> g_touch_downs{0};
uint32_t touch_down_count() { return g_touch_downs.load(); }

void push_touch(int action, int id, float x, float y) {
    trailer::touch(action, x / (float)std::max(1, host_config().width), y / (float)std::max(1, host_config().height));
    if (action == 0 || action == 5) ++g_touch_downs;  // a finger down (ACTION_DOWN / POINTER_DOWN): overrides.cpp swipe fix
    Event e{};
    e.type = 2;          // AINPUT_EVENT_TYPE_MOTION
    e.source = 0x1002;   // AINPUT_SOURCE_TOUCHSCREEN
    e.device = 1;
    e.action = (uint32_t)action;
    e.time_ns = now_ns();
    e.pointers.push_back({id, x, y, action == 1 ? 0.0f : 1.0f});
    e.axes[0] = x, e.axes[1] = y, e.axes[2] = e.pointers[0].pressure;
    enqueue(e);
}

void push_key(int action, int keycode) {
    Event e{};
    e.type = 1;          // AINPUT_EVENT_TYPE_KEY
    e.source = 0x401;    // AINPUT_SOURCE_GAMEPAD | AINPUT_SOURCE_KEYBOARD
    e.device = 2;
    e.action = (uint32_t)action;
    e.keycode = (uint32_t)keycode;
    e.time_ns = now_ns();
    enqueue(e);
}

void push_joystick(const float axes[48]) {
    Event e{};
    e.type = 2;              // AINPUT_EVENT_TYPE_MOTION
    e.source = 0x01000010;   // AINPUT_SOURCE_JOYSTICK
    e.device = 2;
    e.action = 2;            // AMOTION_EVENT_ACTION_MOVE
    e.time_ns = now_ns();
    e.pointers.push_back({0, axes[0], axes[1], 0.0f});
    for (int i = 0; i < 48; ++i) e.axes[i] = axes[i];
    enqueue(e);
}

uint32_t event_type(uint32_t handle) {
    std::lock_guard<std::mutex> lk(g_mu);
    auto it = g_events.find(handle);
    return it == g_events.end() ? 0 : it->second.type;
}
uint32_t event_source(uint32_t handle) {
    std::lock_guard<std::mutex> lk(g_mu);
    auto it = g_events.find(handle);
    return it == g_events.end() ? 0 : it->second.source;
}
void set_accelerometer(float x, float y, float z) {
    std::lock_guard<std::mutex> lk(g_mu);
    g_accel.xyz[0] = x, g_accel.xyz[1] = y, g_accel.xyz[2] = z;
}

uint32_t activity_callback(uint32_t activity, int slot) { return ld32(ld32(activity) + 4u * (uint32_t)slot); }
uint32_t native_window() { return g_window; }
uint32_t input_queue() { return g_queue; }
bool finish_requested() {
    std::lock_guard<std::mutex> lk(g_mu);
    return g_finish;
}

}  // namespace android

uint32_t ndk_dlsym(const std::string& name) {
    static uint32_t axis = 0;
    if (name == "AMotionEvent_getAxisValue") {
        if (!axis) axis = register_host_function(name, android::get_axis_value);
        return axis;
    }
    return 0;
}

std::vector<ImportDef> ndk_imports() {
    return std::vector<ImportDef>(std::begin(android::kNdk), std::end(android::kNdk));
}

}  // namespace guest
