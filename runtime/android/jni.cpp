// A fake Java VM for the game's JNI calls.
//
// There is no Java code: every JNIEnv function is a host function, Java objects live in a host table
// and guest code sees them as opaque handles in an unmapped guest range (a stray dereference faults).
// Java methods the game calls are answered by name in java_method(); an unknown method returns the
// type's default (0 / null / void) and is logged once, so missing behaviour shows up in the run log.
//
// Also here: the JNI bridge's app hooks (JniCallbacks::Instance, offline netplay helpers).
#include <cstring>
#include <deque>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <vector>

#include "android.h"
#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

namespace guest {
namespace android {
namespace {

constexpr uint32_t kObjBase = 0x0B000000;     // jobject handles: kObjBase + 4 * index
constexpr uint32_t kMethodBase = 0x0D000000;  // jmethodID
constexpr uint32_t kFieldBase = 0x0E000000;   // jfieldID
constexpr uint32_t kJniVersion = 0x00010006;

enum class Kind { kClass, kString, kObject, kArray };
struct Obj {
    Obj(Kind k, std::string c, std::string s = {}) : kind(k), cls(std::move(c)), str(std::move(s)) {}
    Kind kind;
    std::string cls;    // class name (for kClass: the class it represents)
    std::string str;    // kString: UTF-8 contents
    char elem = 0;      // kArray: element type char
    std::vector<uint8_t> data;  // primitive array contents
    std::vector<uint32_t> objs; // object array contents
    std::map<uint32_t, uint64_t> fields;  // field id -> value (statics live on the class object)
    // reference counting (JNI semantics): local refs held by threads, global refs, host-held pins
    int locals = 0, globals = 0;
    bool pinned = false, live = true;
};
struct Member {
    std::string cls, name, sig;
    bool is_static;
};

std::recursive_mutex M;  // guards everything below; JNI calls are serialised
std::deque<Obj> g_objs;  // index 0 unused (null)
std::vector<uint32_t> g_free_slots;  // indices of freed objects, reused by new_obj
// Local references of the calling thread: freed at DetachCurrentThread, DeleteLocalRef, PopLocalFrame
thread_local std::vector<uint32_t> t_locals;
thread_local std::vector<size_t> t_frames;  // PushLocalFrame marks into t_locals
std::map<std::string, uint32_t> g_classes;
std::vector<Member> g_methods, g_fields;
std::map<std::string, uint32_t> g_method_ids, g_field_ids;
std::set<std::string> g_warned;
uint32_t g_vm = 0, g_env = 0, g_activity = 0, g_callbacks = 0;
uint64_t g_calls = 0;

void trace(const std::string& s) {
    if (host_config().trace_jni)
        host_log("[jni] " + s + "\n");
}
void warn_once(const std::string& s) {
    if (g_warned.insert(s).second)
        host_log("[jni] " + s + "\n");
}

uint32_t new_obj(Obj o) {
    if (g_objs.empty())
        g_objs.push_back(Obj{Kind::kObject, "<null>"});
    uint32_t i;
    if (!g_free_slots.empty()) {
        i = g_free_slots.back();
        g_free_slots.pop_back();
        g_objs[i] = std::move(o);
    } else {
        g_objs.push_back(std::move(o));
        i = (uint32_t)(g_objs.size() - 1);
    }
    g_objs[i].locals = 1;  // a new object is a local reference of the creating thread
    t_locals.push_back(i);
    return kObjBase + 4 * i;
}
void maybe_free(uint32_t i) {
    Obj& o = g_objs[i];
    if (!o.live || o.pinned || o.locals > 0 || o.globals > 0) return;
    o.live = false;
    o.str.clear(), o.str.shrink_to_fit();
    o.data.clear(), o.data.shrink_to_fit();
    o.objs.clear(), o.objs.shrink_to_fit();
    o.fields.clear();
    g_free_slots.push_back(i);
}
uint32_t index_of(uint32_t h) { return (h - kObjBase) / 4; }
void pin(uint32_t h) {  // held by the host or by another object (fields, arrays): never freed
    if (h >= kObjBase && index_of(h) < g_objs.size()) g_objs[index_of(h)].pinned = true;
}
void release_locals(size_t from) {  // drop this thread's local refs t_locals[from..]
    for (size_t k = from; k < t_locals.size(); ++k) {
        uint32_t i = t_locals[k];
        if (i < g_objs.size() && g_objs[i].live && g_objs[i].locals > 0) {
            --g_objs[i].locals;
            maybe_free(i);
        }
    }
    t_locals.resize(std::min(from, t_locals.size()));
}
Obj* obj(CPUState* c, uint32_t h, bool allow_null = false) {
    if (h == 0) {
        if (allow_null)
            return nullptr;
        import_fatal(c, "JNI: null object passed where an object is required");
    }
    uint32_t i = (h - kObjBase) / 4;
    if (h < kObjBase || (h & 3) || i >= g_objs.size() || i == 0)
        import_fatal(c, "JNI: invalid object handle");
    if (!g_objs[i].live)
        import_fatal(c, "JNI: use of a freed reference (local ref used after DetachCurrentThread/DeleteLocalRef?)");
    return &g_objs[i];
}
uint32_t class_obj(const std::string& name) {
    auto it = g_classes.find(name);
    if (it != g_classes.end())
        return it->second;
    uint32_t h = new_obj(Obj{Kind::kClass, name});
    pin(h);  // classes are cached here; never freed
    return g_classes[name] = h;
}
uint32_t new_string(const std::string& s) { return new_obj(Obj{Kind::kString, "java/lang/String", s}); }
uint32_t new_object(const std::string& cls) { return new_obj(Obj{Kind::kObject, cls}); }
std::string str_of(CPUState* c, uint32_t h) {
    Obj* o = obj(c, h);
    if (o->kind != Kind::kString)
        import_fatal(c, "JNI: object is not a string");
    return o->str;
}
std::string class_name_of(CPUState* c, uint32_t h) {
    Obj* o = obj(c, h);
    return o->kind == Kind::kClass ? o->cls : o->cls;
}

uint32_t member_id(std::vector<Member>& table, std::map<std::string, uint32_t>& ids, uint32_t base,
                   const Member& m) {
    std::string key = m.cls + "." + m.name + m.sig + (m.is_static ? " static" : "");
    auto it = ids.find(key);
    if (it != ids.end())
        return it->second;
    table.push_back(m);
    return ids[key] = base + 4 * (uint32_t)(table.size() - 1);
}
const Member& method(CPUState* c, uint32_t id) {
    uint32_t i = (id - kMethodBase) / 4;
    if (id < kMethodBase || i >= g_methods.size())
        import_fatal(c, "JNI: invalid jmethodID");
    return g_methods[i];
}
const Member& field(CPUState* c, uint32_t id) {
    uint32_t i = (id - kFieldBase) / 4;
    if (id < kFieldBase || i >= g_fields.size())
        import_fatal(c, "JNI: invalid jfieldID");
    return g_fields[i];
}

// ---- method signatures ----
std::vector<char> arg_types(const std::string& sig) {  // one char per argument: Z B C S I J F D L ([ -> L)
    std::vector<char> out;
    size_t i = 1;
    while (i < sig.size() && sig[i] != ')') {
        char t = sig[i];
        if (t == '[') {
            while (sig[i] == '[') ++i;
            if (sig[i] == 'L') i = sig.find(';', i);
            ++i;
            out.push_back('L');
        } else if (t == 'L') {
            i = sig.find(';', i) + 1;
            out.push_back('L');
        } else {
            out.push_back(t);
            ++i;
        }
    }
    return out;
}
char return_type(const std::string& sig) {
    size_t p = sig.find(')');
    char t = p + 1 < sig.size() ? sig[p + 1] : 'V';
    return t == '[' ? 'L' : t;
}

// Arguments of a Java call: mode 0 = variadic (from argument word `first`), 1 = va_list, 2 = jvalue array
std::vector<uint64_t> read_args(CPUState* c, const std::string& sig, int mode, int first) {
    std::vector<uint64_t> out;
    std::vector<char> ts = arg_types(sig);
    if (mode == 2) {
        uint32_t p = import_arg(c, first);
        for (size_t k = 0; k < ts.size(); ++k, p += 8) {
            switch (ts[k]) {
            case 'Z': out.push_back(ld8(p)); break;
            case 'B': out.push_back((uint64_t)(int64_t)(int8_t)ld8(p)); break;
            case 'C': out.push_back(ld16(p)); break;
            case 'S': out.push_back((uint64_t)(int64_t)(int16_t)ld16(p)); break;
            case 'J': case 'D': out.push_back(ld64(p)); break;
            default: out.push_back(ld32(p)); break;  // I F L
            }
        }
        return out;
    }
    Args a = mode == 0 ? reg_args(c, first) : va_args(c, import_arg(c, first));
    for (char t : ts) {
        if (t == 'J' || t == 'D') {
            out.push_back(a.u64());
        } else if (t == 'F') {  // floats are promoted to double through "..." and va_list
            out.push_back(bits_f32((float)f64_of(a.u64())));
        } else {
            out.push_back(a.u32());
        }
    }
    return out;
}

std::string describe_args(CPUState* c, const std::string& sig, const std::vector<uint64_t>& a) {
    std::vector<char> ts = arg_types(sig);
    std::string s;
    for (size_t k = 0; k < a.size() && k < ts.size(); ++k) {
        if (k) s += ", ";
        if (ts[k] == 'L') {
            Obj* o = obj(c, (uint32_t)a[k], true);
            s += !o ? "null" : o->kind == Kind::kString ? "\"" + o->str + "\"" : o->cls;
        } else if (ts[k] == 'F') {
            s += std::to_string(f32_of((uint32_t)a[k]));
        } else if (ts[k] == 'D') {
            s += std::to_string(f64_of(a[k]));
        } else {
            s += std::to_string((int64_t)(ts[k] == 'J' ? a[k] : (uint64_t)(int64_t)(int32_t)a[k]));
        }
    }
    return s;
}

// ---- com/Sumo/TextRender: the game's Java text renderer (contract taken from TextRenderJNI and
// TextRender_Platform::BuildTexture in the native code) ----
//   Initialise(w, h) -> true       allocate a w x h ARGB_8888 bitmap
//   Clear(color)                   fill it
//   RenderTextToBitmap(s, x, y, size, color) -> Rect   draw s with its top-left at (x, y); the game uses
//                                  right-left / bottom-top as the text size for the texture coordinates
//   GetBitmap() -> Bitmap          read back with AndroidBitmap_lockPixels
struct Bitmap {
    uint32_t w = 0, h = 0, pixels = 0;  // guest RGBA8 premultiplied
};
std::map<uint32_t, Bitmap> g_bitmaps;           // Bitmap object -> pixels
std::map<uint32_t, uint32_t> g_textrender_bmp;  // TextRender object -> its Bitmap object
TextRasterizer g_rasterizer = nullptr;

uint32_t premultiplied_rgba(uint32_t argb) {  // Android int colour -> RGBA bytes (little-endian word)
    uint32_t a = argb >> 24, r = (argb >> 16) & 255, g = (argb >> 8) & 255, b = argb & 255;
    r = r * a / 255, g = g * a / 255, b = b * a / 255;
    return r | g << 8 | b << 16 | a << 24;
}

uint32_t field_id(const std::string& cls, const std::string& name, const std::string& sig) {
    return member_id(g_fields, g_field_ids, kFieldBase, Member{cls, name, sig, false});
}

uint64_t text_render(CPUState* c, const std::string& n, uint32_t self, const std::vector<uint64_t>& a, bool* handled) {
    *handled = true;
    if (n == "Initialise") {  // (II)Z
        uint32_t w = (uint32_t)a[0], h = (uint32_t)a[1];
        uint32_t& bmp = g_textrender_bmp[self];
        if (!bmp) { bmp = new_object("android/graphics/Bitmap"); pin(bmp); }  // owned by the TextRender object
        Bitmap& b = g_bitmaps[bmp];
        if (b.pixels) guest_free(b.pixels);
        b = Bitmap{w, h, guest_malloc(w * h * 4)};
        if (!b.pixels) import_fatal(c, "TextRender.Initialise: guest heap exhausted");
        std::memset(g_guest_mem + b.pixels, 0, (size_t)w * h * 4);
        return 1;
    }
    auto it = g_textrender_bmp.find(self);
    if (it == g_textrender_bmp.end()) import_fatal(c, "TextRender." + n + " before Initialise");
    Bitmap& b = g_bitmaps[it->second];
    if (n == "Clear") {  // (I)V
        uint32_t px = premultiplied_rgba((uint32_t)a[0]);
        for (uint32_t i = 0; i < b.w * b.h; ++i) st32(b.pixels + 4 * i, px);
        return 0;
    }
    if (n == "GetBitmap") return it->second;
    if (n == "RenderTextToBitmap") {  // (Ljava/lang/String;IIII)Landroid/graphics/Rect;
        std::string text = str_of(c, (uint32_t)a[0]);
        int x = (int32_t)a[1], y = (int32_t)a[2], size = (int32_t)a[3];
        uint32_t argb = (uint32_t)a[4];
        int w = 0, h = 0;
        std::vector<uint8_t> mask;
        if (!g_rasterizer || !g_rasterizer(text, (float)size, &w, &h, &mask)) {
            stub_hit("TextRender.RenderTextToBitmap: no host text rasterizer -> empty text");
            w = h = 0;
        }
        // source-over of colour * coverage onto the premultiplied bitmap
        uint32_t ca = argb >> 24, cr = (argb >> 16) & 255, cg = (argb >> 8) & 255, cb = argb & 255;
        for (int yy = 0; yy < h; ++yy) {
            int py = y + yy;
            if (py < 0 || py >= (int)b.h) continue;
            for (int xx = 0; xx < w; ++xx) {
                int px = x + xx;
                if (px < 0 || px >= (int)b.w) continue;
                uint32_t sa = ca * mask[(size_t)yy * w + xx] / 255;
                if (!sa) continue;
                uint8_t* d = g_guest_mem + b.pixels + 4 * ((size_t)py * b.w + px);
                uint32_t inv = 255 - sa;
                d[0] = (uint8_t)(cr * sa / 255 + d[0] * inv / 255);
                d[1] = (uint8_t)(cg * sa / 255 + d[1] * inv / 255);
                d[2] = (uint8_t)(cb * sa / 255 + d[2] * inv / 255);
                d[3] = (uint8_t)(sa + d[3] * inv / 255);
            }
        }
        uint32_t rect = new_object("android/graphics/Rect");
        Obj* r = obj(c, rect);
        r->fields[field_id("android/graphics/Rect", "left", "I")] = (uint32_t)x;
        r->fields[field_id("android/graphics/Rect", "top", "I")] = (uint32_t)y;
        r->fields[field_id("android/graphics/Rect", "right", "I")] = (uint32_t)(x + w);
        r->fields[field_id("android/graphics/Rect", "bottom", "I")] = (uint32_t)(y + h);
        trace("TextRender \"" + text + "\" size " + std::to_string(size) + " -> " + std::to_string(w) + "x" + std::to_string(h));
        return rect;
    }
    *handled = false;
    return 0;
}

uint32_t new_prim_array(char t, const void* data, uint32_t n) {
    Obj o{Kind::kArray, std::string("[") + t};
    o.elem = t;
    o.data.assign((const uint8_t*)data, (const uint8_t*)data + (size_t)n * 4);
    return new_obj(std::move(o));
}

// Constructors with state the native side reads back as fields.
void java_constructed(CPUState* c, uint32_t self, const std::string& cls) {
    if (cls == "com/Sumo/SlInput/SlInputHelper") {
        // What the Java helper reports for a standard Android gamepad (InputDevice motion ranges):
        // left stick X/Y, right stick Z/RZ, triggers L/R. The desktop always offers one (keyboard or XInput).
        static const int32_t axes[6] = {0, 1, 11, 14, 17, 18};
        static const float mins[6] = {-1, -1, -1, -1, 0, 0}, maxs[6] = {1, 1, 1, 1, 1, 1};
        Obj* o = obj(c, self);
        bool pad = host_config().gamepad;
        o->fields[field_id(cls, "m_bGamepadAvailable", "Z")] = pad ? 1 : 0;
        uint32_t a1 = new_prim_array('I', axes, 6), a2 = new_prim_array('F', mins, 6), a3 = new_prim_array('F', maxs, 6);
        pin(a1), pin(a2), pin(a3);  // referenced from fields
        o = obj(c, self);
        o->fields[field_id(cls, "m_gamepadAxisIndices", "[I")] = a1;
        o->fields[field_id(cls, "m_gamepadAxisMinVals", "[F")] = a2;
        o = obj(c, self);  // new_obj may have grown the table
        o->fields[field_id(cls, "m_gamepadAxisMaxVals", "[F")] = a3;
    }
}

// ---- JavaAccessorJNI.AdServ_*: the Java ad service (PlayHaven etc.), offline ----
// The native side queues actions with AdServ_addAction(action, service, placement, s2, s3) -- 0 init
// service, 2 cancel all, 3 preload, 4 request, 5 cancel -- and pumps AdServ_service every frame. Results
// come back through the native callback the game registers at JniCallbacks+0x7c:
// HandleCallback(event, str, int, service, placement), event 1 = requestFailed (from the vtable of
// ContentRequestInterface). Offline, every preload/request fails, as it would on a device without network;
// the front end waits for that answer (ciOSMainMenu::PreUpdate -> cPlayHavenRequestHelper::Update).
struct AdResult {
    uint32_t service;
    std::string placement;
};
std::deque<AdResult> g_ad_results;
constexpr uint32_t kJniCallbacksAdHandler = 0x7C;

void ad_action(CPUState* c, const std::vector<uint64_t>& a) {
    uint32_t action = (uint32_t)a[0], service = (uint32_t)a[1];
    Obj* p = obj(c, (uint32_t)a[2], true);
    std::string placement = p ? p->str : "";
    trace("AdServ action " + std::to_string(action) + " service " + std::to_string(service) + " \"" + placement + "\"");
    if (action == 3 || action == 4) {
        g_ad_results.push_back({service, placement});
    } else if (action == 2 || action == 5) {
        for (size_t i = g_ad_results.size(); i-- > 0;)
            if (g_ad_results[i].service == service && (action == 2 || g_ad_results[i].placement == placement))
                g_ad_results.erase(g_ad_results.begin() + i);
    }
}

void ad_service(CPUState* c) {
    uint32_t handler = ld32(g_callbacks + kJniCallbacksAdHandler);
    while (handler && !g_ad_results.empty()) {
        AdResult r = g_ad_results.front();
        g_ad_results.pop_front();
        uint32_t s = guest_strdup(r.placement);
        trace("AdServ -> requestFailed(service " + std::to_string(r.service) + ", \"" + r.placement + "\")");
        guest_invoke(c, handler, {1, 0, 0, r.service, s});
        guest_free(s);
    }
}

// ---- the Java side: answers by method name ----
uint64_t java_method(CPUState* c, const Member& m, uint32_t self, const std::vector<uint64_t>& a) {
    const HostConfig& cfg = host_config();
    const std::string& n = m.name;
    if (n == "AdServ_addAction") { ad_action(c, a); return 0; }
    if (n == "AdServ_service") { ad_service(c); return 0; }
    if (m.cls == "com/Sumo/TextRender") {
        bool handled;
        uint64_t r = text_render(c, n, self, a, &handled);
        if (handled) return r;
    }
    // java.lang / android framework plumbing
    if (n == "getClassLoader") return new_object("java/lang/ClassLoader");
    if (n == "loadClass") {
        std::string cn = str_of(c, (uint32_t)a[0]);
        for (char& ch : cn) if (ch == '.') ch = '/';
        return class_obj(cn);
    }
    if (n == "getClass") return class_obj(class_name_of(c, self));
    // com/sega/sonic/transformed/JavaAccessorJNI (static helpers of the Java activity)
    if (n == "GetScreenWidth" || n == "GetDisplayWidth") return (uint32_t)cfg.width;
    if (n == "GetScreenHeight" || n == "GetDisplayHeight") return (uint32_t)cfg.height;
    if (n == "GetScreenRotation") return 0;
    if (n == "GetAndroidType") return 0;
    if (n == "isNetworkAvailable") return 0;  // offline by design
    if (n == "GetPackageName") return new_string(cfg.package);
    if (n == "GetSdCardLocation") return new_string("/sdcard");
    if (n == "GetAPKMainFilename")
        return new_string("/sdcard/Android/obb/" + cfg.package + "/main.1." + cfg.package + ".obb");
    if (n == "GetDeviceID") return new_string("SAARTDESKTOP0001");
    if (n == "getOwnerName") return new_string("Player");
    if (n == "setThreadName") {
        std::string name = str_of(c, (uint32_t)a[0]);
        host_log("[jni] thread name: " + name + "\n");
        set_thread_label(name);  // the calling host thread (crash and hang reports)
        return 0;
    }
    if (n == "setThreadPriority") return 0;
    static const std::string kStringResult = ")Ljava/lang/String;";
    if (m.sig.size() >= kStringResult.size() &&
        m.sig.compare(m.sig.size() - kStringResult.size(), kStringResult.size(), kStringResult) == 0) {
        // the game's wrappers pass String results straight to GetStringUTFChars: a device returns a string
        // (e.g. FacebookHelper.GetSignedInID when signed out), never null
        warn_once("unhandled Java method " + m.cls + "." + n + m.sig + " -> \"\"");
        stub_hit("JNI " + m.cls + "." + n + m.sig + " -> \"\"");
        return new_string("");
    }
    warn_once("unhandled Java method " + m.cls + "." + n + m.sig + " -> default value");
    stub_hit("JNI " + m.cls + "." + n + m.sig + " -> default");
    return 0;
}

// ---- JNIEnv functions ----
#define JNI_FN(name) []([[maybe_unused]] CPUState* c)
#define LOCK std::lock_guard<std::recursive_mutex> lk(M); ++g_calls

void set_ret(CPUState* c, char t, uint64_t v) {
    switch (t) {
    case 'V': break;
    case 'Z': c->r[0] = (uint32_t)(v & 0xFF); break;
    case 'B': c->r[0] = (uint32_t)(int32_t)(int8_t)v; break;
    case 'C': c->r[0] = (uint32_t)(v & 0xFFFF); break;
    case 'S': c->r[0] = (uint32_t)(int32_t)(int16_t)v; break;
    case 'J': case 'D': c->r[0] = (uint32_t)v; c->r[1] = (uint32_t)(v >> 32); break;
    default: c->r[0] = (uint32_t)v; break;  // I F L
    }
}

// Call<R>Method family. K: 0 = virtual (env, obj, mid, ...), 1 = nonvirtual (env, obj, cls, mid, ...),
// 2 = static (env, cls, mid, ...). Mode: 0 variadic, 1 V (va_list), 2 A (jvalue*).
template <char R, int K, int Mode>
void call_method(CPUState* c) {
    LOCK;
    uint32_t self = c->r[1];
    int mid_word = K == 1 ? 3 : 2;
    const Member& m = method(c, import_arg(c, mid_word));
    std::vector<uint64_t> args = read_args(c, m.sig, Mode, mid_word + 1);
    char rt = return_type(m.sig);
    if (rt != R && !(R == 'L' && rt == 'L'))
        warn_once("return type mismatch calling " + m.cls + "." + m.name + m.sig);
    trace(std::string(K == 2 ? "static " : "") + m.cls + "." + m.name + "(" + describe_args(c, m.sig, args) + ")");
    uint64_t r = java_method(c, m, self, args);
    set_ret(c, R, r);
}

template <char R, int K, int Mode>
void new_object_fn(CPUState* c) {  // NewObject(env, cls, mid, ...)
    LOCK;
    const Member& m = method(c, c->r[2]);
    std::vector<uint64_t> args = read_args(c, m.sig, Mode, 3);
    std::string cls = obj(c, c->r[1])->cls;
    trace("new " + cls + "(" + describe_args(c, m.sig, args) + ")");
    c->r[0] = new_object(cls);
    java_constructed(c, c->r[0], cls);
}

template <char T, bool Static>
void get_field(CPUState* c) {  // Get<T>Field(env, obj, fid) / GetStatic<T>Field(env, cls, fid)
    LOCK;
    const Member& f = field(c, c->r[2]);
    Obj* o = obj(c, c->r[1]);
    auto it = o->fields.find(c->r[2]);
    if (it == o->fields.end())
        warn_once("read of unset Java field " + f.cls + "." + f.name + " " + f.sig + " -> default value"),
        stub_hit("JNI field " + f.cls + "." + f.name + " -> default");
    set_ret(c, T, it == o->fields.end() ? 0 : it->second);
}
template <char T, bool Static>
void set_field(CPUState* c) {  // Set<T>Field(env, obj, fid, value)
    LOCK;
    Obj* o = obj(c, c->r[1]);
    field(c, c->r[2]);
    uint64_t v = (T == 'J' || T == 'D') ? reg_args(c, 3).u64() : c->r[3];
    o->fields[c->r[2]] = v;
    if (T == 'L' && v) pin((uint32_t)v);  // referenced from a field: lives as long as we can tell
}

constexpr uint32_t elem_size(char t) {
    return t == 'Z' || t == 'B' ? 1 : t == 'C' || t == 'S' ? 2 : t == 'J' || t == 'D' ? 8 : 4;
}
Obj* array(CPUState* c, uint32_t h) {
    Obj* o = obj(c, h);
    if (o->kind != Kind::kArray)
        import_fatal(c, "JNI: object is not an array");
    return o;
}
template <char T>
void new_array(CPUState* c) {  // New<T>Array(env, len)
    LOCK;
    Obj o{Kind::kArray, std::string("[") + T};
    o.elem = T;
    o.data.assign((size_t)c->r[1] * elem_size(T), 0);
    c->r[0] = new_obj(std::move(o));
}
template <char T>
void get_array_elements(CPUState* c) {  // (env, arr, jboolean* isCopy): a guest heap copy
    LOCK;
    Obj* o = array(c, c->r[1]);
    uint32_t p = guest_malloc((uint32_t)o->data.size() + 8);
    if (!o->data.empty()) std::memcpy(g_guest_mem + p, o->data.data(), o->data.size());
    if (c->r[2]) st8(c->r[2], 1);
    c->r[0] = p;
}
template <char T>
void release_array_elements(CPUState* c) {  // (env, arr, elems, mode): 0 copy+free, 1 commit, 2 abort
    LOCK;
    Obj* o = array(c, c->r[1]);
    uint32_t p = c->r[2], mode = c->r[3];
    if (mode != 2 && !o->data.empty()) std::memcpy(o->data.data(), g_guest_mem + p, o->data.size());
    if (mode != 1) guest_free(p);
}
template <char T>
void get_array_region(CPUState* c) {  // (env, arr, start, len, buf)
    LOCK;
    Obj* o = array(c, c->r[1]);
    uint64_t s = (uint64_t)c->r[2] * elem_size(T), n = (uint64_t)c->r[3] * elem_size(T);
    if (s + n > o->data.size()) import_fatal(c, "JNI: array region out of bounds");
    std::memcpy(g_guest_mem + import_arg(c, 4), o->data.data() + s, (size_t)n);
}
template <char T>
void set_array_region(CPUState* c) {
    LOCK;
    Obj* o = array(c, c->r[1]);
    uint64_t s = (uint64_t)c->r[2] * elem_size(T), n = (uint64_t)c->r[3] * elem_size(T);
    if (s + n > o->data.size()) import_fatal(c, "JNI: array region out of bounds");
    std::memcpy(o->data.data() + s, g_guest_mem + import_arg(c, 4), (size_t)n);
}

std::u16string utf16_of(const std::string& s) {
    std::u16string out;
    for (size_t i = 0; i < s.size();) {
        uint8_t b = (uint8_t)s[i];
        uint32_t cp, n;
        if (b < 0x80) cp = b, n = 1;
        else if ((b & 0xE0) == 0xC0) cp = b & 0x1F, n = 2;
        else if ((b & 0xF0) == 0xE0) cp = b & 0x0F, n = 3;
        else cp = b & 0x07, n = 4;
        for (uint32_t k = 1; k < n && i + k < s.size(); ++k) cp = (cp << 6) | ((uint8_t)s[i + k] & 0x3F);
        i += n;
        if (cp >= 0x10000) {
            cp -= 0x10000;
            out += (char16_t)(0xD800 + (cp >> 10));
            out += (char16_t)(0xDC00 + (cp & 0x3FF));
        } else {
            out += (char16_t)cp;
        }
    }
    return out;
}
std::string utf8_of(const std::u16string& s) {
    std::string out;
    for (size_t i = 0; i < s.size(); ++i) {
        uint32_t cp = s[i];
        if (cp >= 0xD800 && cp < 0xDC00 && i + 1 < s.size()) cp = 0x10000 + ((cp - 0xD800) << 10) + (s[++i] - 0xDC00);
        if (cp < 0x80) out += (char)cp;
        else if (cp < 0x800) out += (char)(0xC0 | cp >> 6), out += (char)(0x80 | (cp & 0x3F));
        else if (cp < 0x10000) out += (char)(0xE0 | cp >> 12), out += (char)(0x80 | ((cp >> 6) & 0x3F)), out += (char)(0x80 | (cp & 0x3F));
        else out += (char)(0xF0 | cp >> 18), out += (char)(0x80 | ((cp >> 12) & 0x3F)), out += (char)(0x80 | ((cp >> 6) & 0x3F)), out += (char)(0x80 | (cp & 0x3F));
    }
    return out;
}

void unsupported(CPUState* c, const char* what) { import_fatal(c, std::string("JNI function not supported: ") + what); }

struct Slot {
    const char* name;
    void (*fn)(CPUState*);
};

#define CALLS(K, prefix)                                                                                  \
    {prefix "ObjectMethod", call_method<'L', K, 0>}, {prefix "ObjectMethodV", call_method<'L', K, 1>},     \
    {prefix "ObjectMethodA", call_method<'L', K, 2>}, {prefix "BooleanMethod", call_method<'Z', K, 0>},    \
    {prefix "BooleanMethodV", call_method<'Z', K, 1>}, {prefix "BooleanMethodA", call_method<'Z', K, 2>},  \
    {prefix "ByteMethod", call_method<'B', K, 0>}, {prefix "ByteMethodV", call_method<'B', K, 1>},         \
    {prefix "ByteMethodA", call_method<'B', K, 2>}, {prefix "CharMethod", call_method<'C', K, 0>},         \
    {prefix "CharMethodV", call_method<'C', K, 1>}, {prefix "CharMethodA", call_method<'C', K, 2>},        \
    {prefix "ShortMethod", call_method<'S', K, 0>}, {prefix "ShortMethodV", call_method<'S', K, 1>},       \
    {prefix "ShortMethodA", call_method<'S', K, 2>}, {prefix "IntMethod", call_method<'I', K, 0>},         \
    {prefix "IntMethodV", call_method<'I', K, 1>}, {prefix "IntMethodA", call_method<'I', K, 2>},          \
    {prefix "LongMethod", call_method<'J', K, 0>}, {prefix "LongMethodV", call_method<'J', K, 1>},         \
    {prefix "LongMethodA", call_method<'J', K, 2>}, {prefix "FloatMethod", call_method<'F', K, 0>},        \
    {prefix "FloatMethodV", call_method<'F', K, 1>}, {prefix "FloatMethodA", call_method<'F', K, 2>},      \
    {prefix "DoubleMethod", call_method<'D', K, 0>}, {prefix "DoubleMethodV", call_method<'D', K, 1>},     \
    {prefix "DoubleMethodA", call_method<'D', K, 2>}, {prefix "VoidMethod", call_method<'V', K, 0>},       \
    {prefix "VoidMethodV", call_method<'V', K, 1>}, {prefix "VoidMethodA", call_method<'V', K, 2>}
#define FIELDS(S, prefix)                                                                                 \
    {prefix "ObjectField", get_field<'L', S>}, {prefix "BooleanField", get_field<'Z', S>},                 \
    {prefix "ByteField", get_field<'B', S>}, {prefix "CharField", get_field<'C', S>},                      \
    {prefix "ShortField", get_field<'S', S>}, {prefix "IntField", get_field<'I', S>},                      \
    {prefix "LongField", get_field<'J', S>}, {prefix "FloatField", get_field<'F', S>},                     \
    {prefix "DoubleField", get_field<'D', S>}
#define SET_FIELDS(S, prefix)                                                                             \
    {prefix "ObjectField", set_field<'L', S>}, {prefix "BooleanField", set_field<'Z', S>},                 \
    {prefix "ByteField", set_field<'B', S>}, {prefix "CharField", set_field<'C', S>},                      \
    {prefix "ShortField", set_field<'S', S>}, {prefix "IntField", set_field<'I', S>},                      \
    {prefix "LongField", set_field<'J', S>}, {prefix "FloatField", set_field<'F', S>},                     \
    {prefix "DoubleField", set_field<'D', S>}
#define PRIMS(tmpl, prefix, suffix)                                                                       \
    {prefix "Boolean" suffix, tmpl<'Z'>}, {prefix "Byte" suffix, tmpl<'B'>}, {prefix "Char" suffix, tmpl<'C'>}, \
    {prefix "Short" suffix, tmpl<'S'>}, {prefix "Int" suffix, tmpl<'I'>}, {prefix "Long" suffix, tmpl<'J'>},  \
    {prefix "Float" suffix, tmpl<'F'>}, {prefix "Double" suffix, tmpl<'D'>}

uint32_t get_member(CPUState* c, bool is_static, bool is_method) {  // Get[Static]{Method,Field}ID(env, cls, name, sig)
    LOCK;
    Member m{obj(c, c->r[1])->cls, guest_string(c->r[2]), guest_string(c->r[3]), is_static};
    trace(std::string("Get") + (is_static ? "Static" : "") + (is_method ? "MethodID " : "FieldID ") + m.cls + "." + m.name + m.sig);
    return is_method ? member_id(g_methods, g_method_ids, kMethodBase, m) : member_id(g_fields, g_field_ids, kFieldBase, m);
}

const Slot kEnv[] = {
    {"reserved0", nullptr}, {"reserved1", nullptr}, {"reserved2", nullptr}, {"reserved3", nullptr},
    {"GetVersion", JNI_FN() { c->r[0] = kJniVersion; }},
    {"DefineClass", JNI_FN() { unsupported(c, "DefineClass"); }},
    {"FindClass", JNI_FN() { LOCK; std::string n = guest_string(c->r[1]); trace("FindClass " + n); c->r[0] = class_obj(n); }},
    {"FromReflectedMethod", JNI_FN() { unsupported(c, "FromReflectedMethod"); }},
    {"FromReflectedField", JNI_FN() { unsupported(c, "FromReflectedField"); }},
    {"ToReflectedMethod", JNI_FN() { unsupported(c, "ToReflectedMethod"); }},
    {"GetSuperclass", JNI_FN() { LOCK; c->r[0] = class_obj("java/lang/Object"); }},
    {"IsAssignableFrom", JNI_FN() { c->r[0] = 1; }},
    {"ToReflectedField", JNI_FN() { unsupported(c, "ToReflectedField"); }},
    {"Throw", JNI_FN() { LOCK; warn_once("guest threw a Java exception (ignored)"); stub_hit("JNI Throw (ignored)"); c->r[0] = 0; }},
    {"ThrowNew", JNI_FN() { LOCK; host_log("[jni] ThrowNew: " + guest_string(c->r[2]) + " (ignored)\n"); c->r[0] = 0; }},
    {"ExceptionOccurred", JNI_FN() { c->r[0] = 0; }},
    {"ExceptionDescribe", JNI_FN() {}},
    {"ExceptionClear", JNI_FN() {}},
    {"FatalError", JNI_FN() { import_fatal(c, "JNI FatalError: " + guest_string(c->r[1])); }},
    {"PushLocalFrame", JNI_FN() { LOCK; t_frames.push_back(t_locals.size()); c->r[0] = 0; }},
    {"PopLocalFrame", JNI_FN() {  // (env, result): frees the frame's locals; result survives as a local of the outer frame
        LOCK;
        uint32_t result = c->r[1];
        if (result) { Obj* o = obj(c, result); ++o->locals; }
        size_t mark = t_frames.empty() ? 0 : t_frames.back();
        if (!t_frames.empty()) t_frames.pop_back();
        release_locals(mark);
        if (result) t_locals.push_back(index_of(result));
        c->r[0] = result; }},
    {"NewGlobalRef", JNI_FN() { LOCK; if (c->r[1]) ++obj(c, c->r[1])->globals; c->r[0] = c->r[1]; }},
    {"DeleteGlobalRef", JNI_FN() {
        LOCK;
        Obj* o = obj(c, c->r[1], true);
        if (o && o->globals > 0) { --o->globals; maybe_free(index_of(c->r[1])); } }},
    {"DeleteLocalRef", JNI_FN() {
        LOCK;
        if (!c->r[1]) return;
        uint32_t i = index_of(c->r[1]);
        for (size_t k = t_locals.size(); k-- > 0;)
            if (t_locals[k] == i) {
                t_locals.erase(t_locals.begin() + (long)k);
                if (i < g_objs.size() && g_objs[i].live && g_objs[i].locals > 0) { --g_objs[i].locals; maybe_free(i); }
                break;
            } }},
    {"IsSameObject", JNI_FN() { c->r[0] = c->r[1] == c->r[2]; }},
    {"NewLocalRef", JNI_FN() {
        LOCK;
        if (c->r[1]) { Obj* o = obj(c, c->r[1]); ++o->locals; t_locals.push_back(index_of(c->r[1])); }
        c->r[0] = c->r[1]; }},
    {"EnsureLocalCapacity", JNI_FN() { c->r[0] = 0; }},
    {"AllocObject", JNI_FN() { LOCK; c->r[0] = new_object(obj(c, c->r[1])->cls); }},
    {"NewObject", new_object_fn<'L', 0, 0>}, {"NewObjectV", new_object_fn<'L', 0, 1>}, {"NewObjectA", new_object_fn<'L', 0, 2>},
    {"GetObjectClass", JNI_FN() { LOCK; c->r[0] = class_obj(obj(c, c->r[1])->cls); }},
    {"IsInstanceOf", JNI_FN() { LOCK; Obj* o = obj(c, c->r[1], true); c->r[0] = !o || o->cls == obj(c, c->r[2])->cls; }},
    {"GetMethodID", JNI_FN() { c->r[0] = get_member(c, false, true); }},
    CALLS(0, "Call"),
    CALLS(1, "CallNonvirtual"),
    {"GetFieldID", JNI_FN() { c->r[0] = get_member(c, false, false); }},
    FIELDS(false, "Get"),
    SET_FIELDS(false, "Set"),
    {"GetStaticMethodID", JNI_FN() { c->r[0] = get_member(c, true, true); }},
    CALLS(2, "CallStatic"),
    {"GetStaticFieldID", JNI_FN() { c->r[0] = get_member(c, true, false); }},
    FIELDS(true, "GetStatic"),
    SET_FIELDS(true, "SetStatic"),
    {"NewString", JNI_FN() {  // (env, const jchar*, len)
        LOCK;
        std::u16string s((const char16_t*)(g_guest_mem + c->r[1]), c->r[2]);
        c->r[0] = new_string(utf8_of(s)); }},
    {"GetStringLength", JNI_FN() { LOCK; c->r[0] = (uint32_t)utf16_of(str_of(c, c->r[1])).size(); }},
    {"GetStringChars", JNI_FN() {
        LOCK;
        std::u16string s = utf16_of(str_of(c, c->r[1]));
        uint32_t p = guest_malloc((uint32_t)(s.size() + 1) * 2);
        std::memcpy(g_guest_mem + p, s.c_str(), (s.size() + 1) * 2);
        if (c->r[2]) st8(c->r[2], 1);
        c->r[0] = p; }},
    {"ReleaseStringChars", JNI_FN() { LOCK; guest_free(c->r[2]); }},
    {"NewStringUTF", JNI_FN() { LOCK; c->r[0] = c->r[1] ? new_string(guest_string(c->r[1])) : 0; }},
    {"GetStringUTFLength", JNI_FN() { LOCK; c->r[0] = (uint32_t)str_of(c, c->r[1]).size(); }},
    {"GetStringUTFChars", JNI_FN() {
        LOCK;
        if (!c->r[1]) import_fatal(c, "JNI: GetStringUTFChars(null) (a Java method returned null where the game expects a string)");
        if (c->r[2]) st8(c->r[2], 1);
        c->r[0] = guest_strdup(str_of(c, c->r[1])); }},
    {"ReleaseStringUTFChars", JNI_FN() { LOCK; guest_free(c->r[2]); }},
    {"GetArrayLength", JNI_FN() {
        LOCK;
        Obj* o = array(c, c->r[1]);
        c->r[0] = o->elem == 'L' ? (uint32_t)o->objs.size() : (uint32_t)(o->data.size() / elem_size(o->elem)); }},
    {"NewObjectArray", JNI_FN() {  // (env, len, cls, init)
        LOCK;
        Obj o{Kind::kArray, "[L" + obj(c, c->r[2])->cls + ";"};
        o.elem = 'L';
        o.objs.assign(c->r[1], c->r[3]);
        if (c->r[3]) pin(c->r[3]);
        c->r[0] = new_obj(std::move(o)); }},
    {"GetObjectArrayElement", JNI_FN() {
        LOCK;
        Obj* o = array(c, c->r[1]);
        if (c->r[2] >= o->objs.size()) import_fatal(c, "JNI: object array index out of bounds");
        c->r[0] = o->objs[c->r[2]]; }},
    {"SetObjectArrayElement", JNI_FN() {
        LOCK;
        Obj* o = array(c, c->r[1]);
        if (c->r[2] >= o->objs.size()) import_fatal(c, "JNI: object array index out of bounds");
        o->objs[c->r[2]] = c->r[3];
        if (c->r[3]) pin(c->r[3]); }},
    PRIMS(new_array, "New", "Array"),
    PRIMS(get_array_elements, "Get", "ArrayElements"),
    PRIMS(release_array_elements, "Release", "ArrayElements"),
    PRIMS(get_array_region, "Get", "ArrayRegion"),
    PRIMS(set_array_region, "Set", "ArrayRegion"),
    {"RegisterNatives", JNI_FN() {  // (env, cls, const JNINativeMethod*, n): {name, sig, fnPtr}
        LOCK;
        std::string cls = obj(c, c->r[1])->cls;
        for (uint32_t i = 0; i < c->r[3]; ++i) {
            uint32_t e = c->r[2] + 12 * i;
            host_log("[jni] RegisterNatives " + cls + "." + guest_string(ld32(e)) + guest_string(ld32(e + 4)) + "\n");
        }
        c->r[0] = 0; }},
    {"UnregisterNatives", JNI_FN() { c->r[0] = 0; }},
    {"MonitorEnter", JNI_FN() { c->r[0] = 0; }},
    {"MonitorExit", JNI_FN() { c->r[0] = 0; }},
    {"GetJavaVM", JNI_FN() { st32(c->r[1], g_vm); c->r[0] = 0; }},
    {"GetStringRegion", JNI_FN() {  // (env, str, start, len, jchar* buf)
        LOCK;
        std::u16string s = utf16_of(str_of(c, c->r[1]));
        if ((uint64_t)c->r[2] + c->r[3] > s.size()) import_fatal(c, "JNI: string region out of bounds");
        std::memcpy(g_guest_mem + import_arg(c, 4), s.data() + c->r[2], (size_t)c->r[3] * 2); }},
    {"GetStringUTFRegion", JNI_FN() {  // (env, str, start, len, char* buf): start/len in UTF-16 units
        LOCK;
        std::u16string s = utf16_of(str_of(c, c->r[1]));
        if ((uint64_t)c->r[2] + c->r[3] > s.size()) import_fatal(c, "JNI: string region out of bounds");
        std::string u = utf8_of(s.substr(c->r[2], c->r[3]));
        std::memcpy(g_guest_mem + import_arg(c, 4), u.c_str(), u.size() + 1); }},
    {"GetPrimitiveArrayCritical", JNI_FN() {
        LOCK;
        Obj* o = array(c, c->r[1]);
        uint32_t p = guest_malloc((uint32_t)o->data.size() + 8);
        if (!o->data.empty()) std::memcpy(g_guest_mem + p, o->data.data(), o->data.size());
        if (c->r[2]) st8(c->r[2], 1);
        c->r[0] = p; }},
    {"ReleasePrimitiveArrayCritical", release_array_elements<'B'>},
    {"GetStringCritical", JNI_FN() {
        LOCK;
        std::u16string s = utf16_of(str_of(c, c->r[1]));
        uint32_t p = guest_malloc((uint32_t)(s.size() + 1) * 2);
        std::memcpy(g_guest_mem + p, s.c_str(), (s.size() + 1) * 2);
        if (c->r[2]) st8(c->r[2], 1);
        c->r[0] = p; }},
    {"ReleaseStringCritical", JNI_FN() { LOCK; guest_free(c->r[2]); }},
    {"NewWeakGlobalRef", JNI_FN() { c->r[0] = c->r[1]; }},
    {"DeleteWeakGlobalRef", JNI_FN() {}},
    {"ExceptionCheck", JNI_FN() { c->r[0] = 0; }},
    {"NewDirectByteBuffer", JNI_FN() { unsupported(c, "NewDirectByteBuffer"); }},
    {"GetDirectBufferAddress", JNI_FN() { unsupported(c, "GetDirectBufferAddress"); }},
    {"GetDirectBufferCapacity", JNI_FN() { unsupported(c, "GetDirectBufferCapacity"); }},
    {"GetObjectRefType", JNI_FN() { c->r[0] = 1; }},  // JNILocalRefType
};
static_assert(sizeof(kEnv) / sizeof(kEnv[0]) == 233, "JNINativeInterface has 233 slots (JNI 1.6)");

const Slot kVm[] = {
    {"reserved0", nullptr}, {"reserved1", nullptr}, {"reserved2", nullptr},
    {"DestroyJavaVM", JNI_FN() { c->r[0] = 0; }},
    {"AttachCurrentThread", JNI_FN() { st32(c->r[1], g_env); c->r[0] = 0; }},
    {"DetachCurrentThread", JNI_FN() {  // all local references of the thread die (JNI semantics)
        std::lock_guard<std::recursive_mutex> lk(M);
        t_frames.clear();
        release_locals(0);
        c->r[0] = 0; }},
    {"GetEnv", JNI_FN() { st32(c->r[1], g_env); c->r[0] = 0; }},
    {"AttachCurrentThreadAsDaemon", JNI_FN() { st32(c->r[1], g_env); c->r[0] = 0; }},
};

uint32_t build_table(const Slot* slots, size_t n, const std::string& prefix) {
    uint32_t table = runtime_alloc((uint32_t)n * 4);
    for (size_t i = 0; i < n; ++i)
        st32(table + 4 * (uint32_t)i, slots[i].fn ? register_host_function(prefix + slots[i].name, slots[i].fn) : 0);
    uint32_t obj = runtime_alloc(4);
    st32(obj, table);
    return obj;
}

// ---- JNI bridge app hooks (libJavaToNative) ----
const ImportDef kHooks[] = {
    {"_ZN12JniCallbacks8InstanceEv", [](CPUState* c) { c->r[0] = g_callbacks; }},
    // netplay helpers: offline, so no peers and no Google sockets
    {"_Z15getAndroidPeersv", [](CPUState* c) { c->r[0] = 0; }},
    {"_Z16useGoogleSocketsv", [](CPUState* c) { c->r[0] = 0; }},
    {"_Z18havePassedPeerListv", [](CPUState* c) { c->r[0] = 0; }},
    {"_Z18resetGoogleSocketsv", [](CPUState* c) { (void)c; }},
    {"_Z19IsPeerWithoutAvatarPKc", [](CPUState* c) { c->r[0] = 0; }},
    {"_Z19setUseGoogleSocketsb", [](CPUState* c) { (void)c; }},
    {"_Z22androidNetPlayResetAllv", [](CPUState* c) { (void)c; }},
    {"_Z25haveAcceptedNetPlayInvitev", [](CPUState* c) { c->r[0] = 0; }},
};

}  // namespace

void jni_init() {
    std::lock_guard<std::recursive_mutex> lk(M);
    g_env = build_table(kEnv, sizeof(kEnv) / sizeof(kEnv[0]), "JNIEnv::");
    g_vm = build_table(kVm, sizeof(kVm) / sizeof(kVm[0]), "JavaVM::");
    g_activity = new_object("com/sega/sonic/transformed/NativeSubclass");
    pin(g_activity);
    g_callbacks = runtime_alloc(0x90);  // zeroed; android_main fills in its callbacks
}
bool jni_bitmap(uint32_t bitmap, uint32_t* width, uint32_t* height, uint32_t* pixels) {
    std::lock_guard<std::recursive_mutex> lk(M);
    auto it = g_bitmaps.find(bitmap);
    if (it == g_bitmaps.end()) return false;
    *width = it->second.w, *height = it->second.h, *pixels = it->second.pixels;
    return true;
}
void set_text_rasterizer(TextRasterizer fn) { g_rasterizer = fn; }
uint32_t jni_vm() { return g_vm; }
uint32_t jni_env() { return g_env; }
uint32_t jni_activity() { return g_activity; }
uint32_t jni_callbacks() { return g_callbacks; }
uint64_t jni_call_count() { return g_calls; }
size_t jni_object_count() {
    std::lock_guard<std::recursive_mutex> lk(M);
    return g_objs.empty() ? 0 : g_objs.size() - 1 - g_free_slots.size();  // live objects
}

}  // namespace android

std::vector<ImportDef> app_hook_imports() {
    return std::vector<ImportDef>(std::begin(android::kHooks), std::end(android::kHooks));
}

}  // namespace guest
