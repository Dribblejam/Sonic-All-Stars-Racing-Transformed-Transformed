// OpenSL ES for the game's Wwise sink: engine, output mix and buffer-queue audio players.
// A player thread takes each enqueued buffer, writes it to the host audio sink (audio_sink.h; blocks at
// the device's pace), then calls the guest's buffer-queue callback so Wwise renders the next one. Without
// a sink (headless) each buffer is "played" for its real duration on a timer and no sound is produced.
// HostConfig::audio_dump additionally records the game's output as a WAV file.
//
// Interface handles are guest blocks {vtable pointer}; vtables hold host functions.
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <thread>

#include "host_thread.h"

#include "audio_sink.h"
#include "host_config.h"

#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

namespace guest {
namespace {

constexpr uint32_t kOk = 0, kParameterInvalid = 2, kBufferInsufficient = 7, kFeatureUnsupported = 0x0C;
constexpr uint32_t kStopped = 1, kPlaying = 3;  // SL_PLAYSTATE_* (2 = paused)

enum class ObjKind { kEngine, kOutputMix, kPlayer };
enum class ItfKind { kObject, kEngine, kPlay, kBufferQueue };

struct Player {
    uint32_t rate_mhz = 44100000, channels = 2, bits = 16, max_buffers = 2;
    uint32_t state = kStopped;
    std::deque<std::pair<uint32_t, uint32_t>> queue;  // (guest buffer, bytes)
    uint32_t played = 0;
    uint32_t callback = 0, context = 0, bq_itf = 0;
    bool quit = false;
    HostThread th;  // calls the game's buffer callback (guest code)
};
struct Object {
    ObjKind kind;
    uint32_t obj_itf = 0, engine_itf = 0, play_itf = 0, bq_itf = 0;
    std::unique_ptr<Player> player;
};

std::mutex G;
std::condition_variable g_cv;
std::map<uint32_t, std::pair<Object*, ItfKind>> g_itfs;  // interface handle -> (object, kind)
std::map<uint32_t, std::unique_ptr<Object>> g_objects;    // object interface handle -> object
uint32_t g_vt_object = 0, g_vt_engine = 0, g_vt_play = 0, g_vt_bq = 0;

uint32_t new_itf(Object* o, ItfKind k, uint32_t vtable) {
    uint32_t h = runtime_alloc(8);
    st32(h, vtable);
    g_itfs[h] = {o, k};
    return h;
}

Object* object_of(CPUState* c, uint32_t itf) {
    auto it = g_itfs.find(itf);
    if (it == g_itfs.end()) import_fatal(c, "OpenSL: unknown interface handle");
    return it->second.first;
}

Object* new_object(ObjKind kind) {
    auto o = std::make_unique<Object>();
    o->kind = kind;
    Object* p = o.get();
    p->obj_itf = new_itf(p, ItfKind::kObject, g_vt_object);
    g_objects[p->obj_itf] = std::move(o);
    return p;
}

AudioSinkFactory g_sink_factory = nullptr;
std::mutex g_report_mu;
AudioReport g_report;
const AudioSink* g_sink = nullptr;  // the active player's sink (for stats)

// WAV recording of the game's output; the header sizes are kept valid after every block, because the
// process ends with _Exit.
struct WavDump {
    FILE* f = nullptr;
    uint32_t data_bytes = 0;
    bool open(const std::string& path, uint32_t rate, uint32_t channels, uint32_t bits) {
        f = std::fopen(path.c_str(), "wb");
        if (!f) return false;
        uint32_t block = channels * bits / 8;
        uint8_t h[44] = {'R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'A', 'V', 'E', 'f', 'm', 't', ' ', 16, 0, 0, 0, 1, 0};
        h[22] = (uint8_t)channels;
        std::memcpy(h + 24, &rate, 4);
        uint32_t byte_rate = rate * block;
        std::memcpy(h + 28, &byte_rate, 4);
        h[32] = (uint8_t)block;
        h[34] = (uint8_t)bits;
        std::memcpy(h + 36, "data", 4);
        std::fwrite(h, 1, 44, f);
        return true;
    }
    void write(const void* p, uint32_t n) {
        if (!f) return;
        std::fwrite(p, 1, n, f);
        data_bytes += n;
        uint32_t riff = 36 + data_bytes;
        std::fseek(f, 4, SEEK_SET);
        std::fwrite(&riff, 4, 1, f);
        std::fseek(f, 40, SEEK_SET);
        std::fwrite(&data_bytes, 4, 1, f);
        std::fseek(f, 0, SEEK_END);
        std::fflush(f);
    }
};

void player_thread(Player* p) {
    set_thread_label("OpenSL player");
    auto next = std::chrono::steady_clock::now();
    uint32_t rate = p->rate_mhz / 1000, frame_bytes = p->channels * (p->bits / 8);
    std::unique_ptr<AudioSink> sink;
    if (g_sink_factory) {
        std::string err;
        sink = g_sink_factory((int)rate, (int)p->channels, (int)p->bits, &err);
        host_log(sink ? "[sl] host audio output opened\n" : "[sl] host audio output failed (" + err + "); continuing silent\n");
    }
    WavDump dump;
    uint64_t queue_sum = 0;
    if (!host_config().audio_dump.empty() && !dump.open(host_config().audio_dump, rate, p->channels, p->bits))
        host_log("[sl] cannot write " + host_config().audio_dump + "\n");
    {
        std::lock_guard<std::mutex> lk(g_report_mu);
        g_report.host_output = sink != nullptr;
        g_report.rate = (int)rate, g_report.channels = (int)p->channels, g_report.bits = (int)p->bits;
        g_report.game_buffers = (int)p->max_buffers;
        g_sink = sink.get();
    }
    for (;;) {
        uint32_t bytes, buf;
        {
            std::unique_lock<std::mutex> lk(G);
            g_cv.wait(lk, [&] { return p->quit || (p->state == kPlaying && !p->queue.empty()); });
            if (p->quit) break;
            buf = p->queue.front().first;
            bytes = p->queue.front().second;
            queue_sum += p->queue.size();
        }
        // The buffer stays owned by OpenSL (the game must not touch it) until the callback below.
        dump.write(g_guest_mem + buf, bytes);
        if (sink) {
            if (!sink->write(g_guest_mem + buf, frame_bytes ? bytes / frame_bytes : 0)) {
                host_log("[sl] host audio output failed; continuing silent\n");
                std::lock_guard<std::mutex> lk(g_report_mu);
                g_sink = nullptr;
                g_report.host_output = false;
                sink.reset();
            }
        } else {
            uint64_t us = frame_bytes ? (uint64_t)bytes * 1000000000ull / ((uint64_t)frame_bytes * p->rate_mhz) : 0;
            auto now = std::chrono::steady_clock::now();
            if (next < now) next = now;
            next += std::chrono::microseconds(us);
            std::this_thread::sleep_until(next);
        }
        {
            std::lock_guard<std::mutex> lk(g_report_mu);
            ++g_report.buffers_played;
            g_report.mean_game_queue = (double)queue_sum / g_report.buffers_played;
            g_report.game_buffer_frames = frame_bytes ? bytes / frame_bytes : 0;
        }
        uint32_t cb, ctx, itf;
        {
            std::lock_guard<std::mutex> lk(G);
            if (p->quit) return;
            if (p->queue.empty()) continue;  // cleared meanwhile
            p->queue.pop_front();
            ++p->played;
            cb = p->callback, ctx = p->context, itf = p->bq_itf;
        }
        if (cb) guest_invoke(thread_cpu(), cb, {itf, ctx});  // slBufferQueueCallback(caller, context)
    }
    std::lock_guard<std::mutex> lk(g_report_mu);
    g_sink = nullptr;
}

#define F(name) []([[maybe_unused]] CPUState* c)

// SLObjectItf_: Realize Resume GetState GetInterface RegisterCallback AbortAsyncOperation Destroy
//               SetPriority GetPriority SetLossOfControlInterfaces
const std::pair<const char*, void (*)(CPUState*)> kObjectVt[] = {
    {"Realize", F() { c->r[0] = kOk; }},
    {"Resume", F() { c->r[0] = kOk; }},
    {"GetState", F() { st32(c->r[1], 2); c->r[0] = kOk; }},  // SL_OBJECT_STATE_REALIZED
    {"GetInterface", F() {  // (self, const SLInterfaceID iid, void* pInterface)
        std::lock_guard<std::mutex> lk(G);
        Object* o = object_of(c, c->r[0]);
        uint32_t iid = c->r[1], out = 0;
        if (o->kind == ObjKind::kEngine && iid == sl_iid("SL_IID_ENGINE")) out = o->engine_itf;
        if (o->kind == ObjKind::kPlayer && iid == sl_iid("SL_IID_PLAY")) out = o->play_itf;
        if (o->kind == ObjKind::kPlayer && iid == sl_iid("SL_IID_BUFFERQUEUE")) out = o->bq_itf;
        if (!out) { stub_hit("OpenSL GetInterface (unsupported interface)"); c->r[0] = kFeatureUnsupported; return; }
        st32(c->r[2], out);
        c->r[0] = kOk; }},
    {"RegisterCallback", F() { c->r[0] = kOk; }},
    {"AbortAsyncOperation", F() { (void)c; }},
    {"Destroy", F() {
        std::unique_ptr<Object> o;
        {
            std::lock_guard<std::mutex> lk(G);
            auto it = g_objects.find(c->r[0]);
            if (it == g_objects.end()) import_fatal(c, "OpenSL: Destroy on an unknown object");
            o = std::move(it->second);
            g_objects.erase(it);
            for (auto i = g_itfs.begin(); i != g_itfs.end();) i = i->second.first == o.get() ? g_itfs.erase(i) : std::next(i);
            if (o->player) o->player->quit = true;
        }
        g_cv.notify_all();
        if (o->player && o->player->th.joinable()) {
            if (o->player->th.is_current()) o->player->th.detach();
            else o->player->th.join();
        } }},
    {"SetPriority", F() { c->r[0] = kOk; }},
    {"GetPriority", F() { c->r[0] = kOk; }},
    {"SetLossOfControlInterfaces", F() { c->r[0] = kOk; }},
};

// SLEngineItf_: CreateLEDDevice CreateVibraDevice CreateAudioPlayer CreateAudioRecorder CreateMidiPlayer
//   CreateListener Create3DGroup CreateOutputMix CreateMetadataExtractor CreateExtensionObject
//   QueryNumSupportedInterfaces QuerySupportedInterfaces QueryNumSupportedExtensions
//   QuerySupportedExtension IsExtensionSupported
void unsupported(CPUState* c) { stub_hit("OpenSL engine call -> FEATURE_UNSUPPORTED"); c->r[0] = kFeatureUnsupported; }
const std::pair<const char*, void (*)(CPUState*)> kEngineVt[] = {
    {"CreateLEDDevice", unsupported}, {"CreateVibraDevice", unsupported},
    {"CreateAudioPlayer", F() {  // (self, SLObjectItf* out, SLDataSource* src, SLDataSink* sink, n, ids, req)
        std::lock_guard<std::mutex> lk(G);
        uint32_t src = c->r[2];
        uint32_t loc = ld32(src), fmt = ld32(src + 4);
        uint32_t loc_type = ld32(loc);
        if (loc_type != 0x800007BDu && loc_type != 6) { c->r[0] = kParameterInvalid; return; }  // (Android simple) buffer queue
        if (ld32(fmt) != 2) { c->r[0] = kParameterInvalid; return; }  // SL_DATAFORMAT_PCM
        Object* o = new_object(ObjKind::kPlayer);
        o->player = std::make_unique<Player>();
        Player* p = o->player.get();
        p->max_buffers = ld32(loc + 4);
        p->channels = ld32(fmt + 4);
        p->rate_mhz = ld32(fmt + 8);
        p->bits = ld32(fmt + 12);
        o->play_itf = new_itf(o, ItfKind::kPlay, g_vt_play);
        o->bq_itf = p->bq_itf = new_itf(o, ItfKind::kBufferQueue, g_vt_bq);
        char buf[128];
        std::snprintf(buf, sizeof buf, "[sl] audio player: %u ch, %u Hz, %u bit, %u buffers\n",
                      p->channels, p->rate_mhz / 1000, p->bits, p->max_buffers);
        host_log(buf);
        p->th = HostThread([p] { player_thread(p); });
        st32(c->r[1], o->obj_itf);
        c->r[0] = kOk; }},
    {"CreateAudioRecorder", unsupported}, {"CreateMidiPlayer", unsupported}, {"CreateListener", unsupported},
    {"Create3DGroup", unsupported},
    {"CreateOutputMix", F() {  // (self, SLObjectItf* out, n, ids, req)
        std::lock_guard<std::mutex> lk(G);
        st32(c->r[1], new_object(ObjKind::kOutputMix)->obj_itf);
        c->r[0] = kOk; }},
    {"CreateMetadataExtractor", unsupported}, {"CreateExtensionObject", unsupported},
    {"QueryNumSupportedInterfaces", unsupported}, {"QuerySupportedInterfaces", unsupported},
    {"QueryNumSupportedExtensions", F() { st32(c->r[1], 0); c->r[0] = kOk; }},
    {"QuerySupportedExtension", unsupported},
    {"IsExtensionSupported", F() { st32(c->r[2], 0); c->r[0] = kOk; }},
};

Player* player_of(CPUState* c, uint32_t itf) {
    Object* o = object_of(c, itf);
    if (!o->player) import_fatal(c, "OpenSL: player interface on a non-player object");
    return o->player.get();
}

// SLPlayItf_: SetPlayState GetPlayState GetDuration GetPosition RegisterCallback SetCallbackEventsMask
//   GetCallbackEventsMask SetMarkerPosition ClearMarkerPosition GetMarkerPosition
//   SetPositionUpdatePeriod GetPositionUpdatePeriod
const std::pair<const char*, void (*)(CPUState*)> kPlayVt[] = {
    {"SetPlayState", F() {
        { std::lock_guard<std::mutex> lk(G); player_of(c, c->r[0])->state = c->r[1]; }
        g_cv.notify_all();
        c->r[0] = kOk; }},
    {"GetPlayState", F() { std::lock_guard<std::mutex> lk(G); st32(c->r[1], player_of(c, c->r[0])->state); c->r[0] = kOk; }},
    {"GetDuration", F() { st32(c->r[1], 0xFFFFFFFFu); c->r[0] = kOk; }},  // SL_TIME_UNKNOWN
    {"GetPosition", F() { st32(c->r[1], 0); c->r[0] = kOk; }},
    {"RegisterCallback", F() { c->r[0] = kOk; }},
    {"SetCallbackEventsMask", F() { c->r[0] = kOk; }},
    {"GetCallbackEventsMask", F() { st32(c->r[1], 0); c->r[0] = kOk; }},
    {"SetMarkerPosition", F() { c->r[0] = kOk; }},
    {"ClearMarkerPosition", F() { c->r[0] = kOk; }},
    {"GetMarkerPosition", F() { st32(c->r[1], 0); c->r[0] = kOk; }},
    {"SetPositionUpdatePeriod", F() { c->r[0] = kOk; }},
    {"GetPositionUpdatePeriod", F() { st32(c->r[1], 1000); c->r[0] = kOk; }},
};

// SLBufferQueueItf_ / SLAndroidSimpleBufferQueueItf_: Enqueue Clear GetState RegisterCallback
const std::pair<const char*, void (*)(CPUState*)> kBqVt[] = {
    {"Enqueue", F() {  // (self, const void* buffer, SLuint32 size)
        {
            std::lock_guard<std::mutex> lk(G);
            Player* p = player_of(c, c->r[0]);
            if (p->queue.size() >= p->max_buffers) { c->r[0] = kBufferInsufficient; return; }
            p->queue.push_back({c->r[1], c->r[2]});
        }
        g_cv.notify_all();
        c->r[0] = kOk; }},
    {"Clear", F() { std::lock_guard<std::mutex> lk(G); player_of(c, c->r[0])->queue.clear(); c->r[0] = kOk; }},
    {"GetState", F() {  // SLBufferQueueState {count, playIndex}
        std::lock_guard<std::mutex> lk(G);
        Player* p = player_of(c, c->r[0]);
        st32(c->r[1], (uint32_t)p->queue.size());
        st32(c->r[1] + 4, p->played);
        c->r[0] = kOk; }},
    {"RegisterCallback", F() {  // (self, callback, context)
        std::lock_guard<std::mutex> lk(G);
        Player* p = player_of(c, c->r[0]);
        p->callback = c->r[1];
        p->context = c->r[2];
        c->r[0] = kOk; }},
};

template <size_t N>
uint32_t vtable(const std::pair<const char*, void (*)(CPUState*)> (&slots)[N], const std::string& prefix) {
    uint32_t t = runtime_alloc(4 * N);
    for (size_t i = 0; i < N; ++i)
        st32(t + 4 * (uint32_t)i, register_host_function(prefix + slots[i].first, slots[i].second));
    return t;
}

const ImportDef kSl[] = {
    {"slCreateEngine", [](CPUState* c) {  // (SLObjectItf* pEngine, numOptions, options, numInterfaces, ids, required)
         std::lock_guard<std::mutex> lk(G);
         if (!g_vt_object) {
             g_vt_object = vtable(kObjectVt, "SLObjectItf::");
             g_vt_engine = vtable(kEngineVt, "SLEngineItf::");
             g_vt_play = vtable(kPlayVt, "SLPlayItf::");
             g_vt_bq = vtable(kBqVt, "SLBufferQueueItf::");
         }
         Object* e = new_object(ObjKind::kEngine);
         e->engine_itf = new_itf(e, ItfKind::kEngine, g_vt_engine);
         st32(c->r[0], e->obj_itf);
         c->r[0] = kOk;
     }},
};

}  // namespace

void set_audio_sink_factory(AudioSinkFactory f) { g_sink_factory = f; }
AudioReport audio_report() {
    std::lock_guard<std::mutex> lk(g_report_mu);
    AudioReport r = g_report;
    if (g_sink) r.sink = g_sink->stats();
    return r;
}

std::vector<ImportDef> opensl_imports() { return std::vector<ImportDef>(std::begin(kSl), std::end(kSl)); }

}  // namespace guest
