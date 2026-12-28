// HDR display (EDR; HostConfig::edr_peak; owner, 2026-11-11: boost trails and rings should "hdr pop"). ANGLE on Metal
// offers no float window config and no EGL scRGB colour space (its 10 configs are 8-bit; device log 1111_edr2), so the
// game's screen is a Metal texture instead:
// - screen_texture(): an RGBA16Float Metal texture shared with GL (EGL_ANGLE_metal_texture_client_buffer), which
//   gles_host makes the framebuffer the game and our passes see as "0" (the final pass, FSR, the HUD);
// - present(): at each eglSwapBuffers, the texture is drawn (upside down: GL's rows run bottom up) into the drawable of
//   our own CAMetalLayer (RGBA16Float, extended sRGB, wantsExtendedDynamicRangeContent) above ANGLE's layer, and presented.
//   GL and Metal are ordered on the GPU by a shared event (EGL_ANGLE_metal_shared_event_sync).
// Encoded values in 0..1 show exactly as on the 8-bit surface; above 1 is brighter than white.
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>

#include <dlfcn.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <mutex>
#include <cstdint>
#include <cstdio>
#include <string>

#include "gl_bridge.h"
#include "host_config.h"
#include "imports_internal.h"
#include "ios_platform.h"
#include "ios_framegen.h"

namespace {

typedef void* EGLDisplay;
typedef void* EGLImage;
typedef void* EGLSync;
typedef intptr_t EGLAttrib;
typedef int32_t EGLint;
typedef unsigned EGLBoolean;
typedef unsigned GLenum;
typedef unsigned GLuint;

constexpr EGLint kNone = 0x3038, kDeviceExt = 0x322C, kMetalDevice = 0x34A6, kMetalTexture = 0x34A7;
constexpr EGLint kSyncMetalEvent = 0x34D8, kSyncMetalEventObject = 0x34D9, kSyncValueLo = 0x34DA, kSyncValueHi = 0x34DB,
                 kSyncMetalEventSignaled = 0x34DC, kSyncCondition = 0x30F8;

struct Fns {
    EGLDisplay (*eglGetCurrentDisplay)();
    EGLint (*eglGetError)();
    EGLImage (*eglCreateImage)(EGLDisplay, void*, GLenum, void*, const EGLAttrib*);
    EGLBoolean (*eglQueryDisplayAttribEXT)(EGLDisplay, EGLint, EGLAttrib*);
    EGLBoolean (*eglQueryDeviceAttribEXT)(void*, EGLint, EGLAttrib*);
    EGLSync (*eglCreateSync)(EGLDisplay, GLenum, const EGLAttrib*);
    EGLBoolean (*eglWaitSync)(EGLDisplay, EGLSync, EGLint);
    EGLBoolean (*eglDestroySync)(EGLDisplay, EGLSync);
    void (*glGenTextures)(int, GLuint*);
    void (*glBindTexture)(GLenum, GLuint);
    void (*glGetIntegerv)(GLenum, int*);
    void (*glTexParameteri)(GLenum, GLenum, int);
    void (*glEGLImageTargetTexture2DOES)(GLenum, void*);
    void (*glFlush)();
    void (*glFinish)();
} f;

CAMetalLayer* g_layer = nil;  // ours, above ANGLE's (made by ios_app on the main thread)
id<MTLDevice> g_dev = nil;
id<MTLCommandQueue> g_queue = nil;
id<MTLSharedEvent> g_event = nil;
id<MTLRenderPipelineState> g_pipe = nil;
id<MTLTexture> g_tex = nil;  // readable (shared storage): frames whose pixels are read back (snapshots, capture probes)
EGLImage g_img = nullptr;
GLuint g_gl_tex = 0;
id<MTLTexture> g_fast = nil;  // GPU-only (private storage): every other frame (shared storage is slower to render into)
EGLImage g_fast_img = nullptr;
GLuint g_gl_fast = 0;
id<MTLTexture> g_src = nil;  // the one this frame draws into (edr_begin_frame), copied to the layer at present
// Direct mode (GL draws into the layer's drawable, no copy) is off: the drawable had to be taken before the final pass and
// the frame then missed every other refresh - 25 ms, ~40 fps even in light scenes (owner, 2026-11-11, log 1111_edr9). The
// copy takes the drawable at the end of the frame (present), which paces at 60.
constexpr bool kDirect = false;
bool g_rgba8 = false;        // the screen textures 8-bit (the picture / peak; gles_host edr_make_screen)
float g_gain = 1.0f;         // the presentation multiplies them by this
uint64_t g_value = 0;
bool g_event_sync = true;
uint64_t g_frames = 0;
// direct mode (the usual frame): the game draws straight into our layer's drawable (one EGLImage per drawable texture,
// kept); the copy above through g_tex only on frames whose pixels are read back (snapshots, capture probes: a drawable
// cannot be read from the CPU). The copy cost a full-screen half-float read + write a frame (owner, 2026-11-11: dropped
// frames since HDR)
id<CAMetalDrawable> g_drawable = nil;
struct Shared { id<MTLTexture> tex; EGLImage img; GLuint gl; };
NSMutableArray* g_keep = nil;  // the drawable textures with an EGLImage (keeps them alive; pointers are the keys)
Shared g_shared[8];
int g_nshared = 0;
uint64_t g_direct = 0, g_copied = 0;
std::atomic<double> g_gpu_ms{0.0};  // the present pass, measured one frame in 600

void log(const std::string& s) { guest::host_log("[edr] " + s + "\n"); }

// Pacing checker (owner, 2026-11-26, Adder's Lair hitches: the slow frames waited one refresh more for a drawable; the
// hitch profile ruled out a CPU wait for the GPU). Per presented frame (copy mode): when GL's commands were handed over
// (submit), when the GPU finished them (the shared event reaching the frame's value, a listener), how long nextDrawable
// waited, and when the drawable was actually shown (presented handler). A frame shown more than 25 ms after the one
// before is late; the log tells whether the GPU (GL done long after submit), the game (submits far apart) or the
// presentation (both short) made it so.
struct Pace {
    double submit = 0, gl_done = 0, wait_ms = 0, presented = 0;
};
constexpr int kPace = 64;
Pace g_pace[kPace];
std::mutex g_pace_mu;
MTLSharedEventListener* g_listener = nil;
uint64_t g_pace_frames = 0;
void pace_check(uint64_t k) {  // frame k, a few frames back: its handlers have run
    if (k < 2) return;
    Pace a, b;
    {
        std::lock_guard<std::mutex> lk(g_pace_mu);
        a = g_pace[(k - 1) % kPace], b = g_pace[k % kPace];
    }
    static uint64_t late = 0, window = 0, logged = 0, frames = 0;
    static double worst = 0;
    static Pace worst_p, worst_prev;
    ++frames;
    if (a.presented > 0 && b.presented > 0) {
        const double iv = (b.presented - a.presented) * 1000.0;
        const float rf = guest::host_config().race_fps;
        const double lim = rf >= 25.0f ? 1500.0 / rf : 25.0;  // 1.5 frames at the chosen FPS (60: 25 ms; 30: 50 ms)
        if (iv > lim) {
            ++late;
            const double gpu = b.gl_done > 0 ? (b.gl_done - b.submit) * 1000.0 : -1, cpu = (b.submit - a.submit) * 1000.0;
            if (logged < 60) {
                ++logged;
                char t[220];
                std::snprintf(t, sizeof t, "late frame %llu: shown %.1f ms after the one before; game's frame (submit to submit) %.1f ms, GPU done %.1f ms after submit, waited %.1f ms for a drawable, shown %.1f ms after submit",
                              (unsigned long long)k, iv, cpu, gpu, b.wait_ms, (b.presented - b.submit) * 1000.0);
                log(t);
            }
            if (iv > worst) worst = iv, worst_p = b, worst_prev = a;
        }
    }
    if (frames - window >= 600) {
        window = frames;
        char t[160];
        const float rf = guest::host_config().race_fps;
        std::snprintf(t, sizeof t, "pacing, last 600 frames: %llu shown late (> %.0f ms after the one before), worst %.1f ms", (unsigned long long)late,
                      rf >= 25.0f ? 1500.0 / rf : 25.0, worst);
        log(t);
        late = 0, worst = 0;
    }
}

bool load() {
    static bool done = false, ok = false;
    if (done) return ok;
    done = true;
    auto gp = (void* (*)(const char*))dlsym(RTLD_DEFAULT, "eglGetProcAddress");
    if (!gp) return false;
    ok = true;
#define L(name) f.name = reinterpret_cast<decltype(f.name)>(gp(#name)); if (!f.name) { log(std::string("missing ") + #name); ok = false; }
    L(eglGetCurrentDisplay) L(eglGetError) L(eglCreateImage) L(eglQueryDisplayAttribEXT) L(eglQueryDeviceAttribEXT) L(eglCreateSync)
    L(eglWaitSync) L(eglDestroySync) L(glGenTextures) L(glBindTexture) L(glGetIntegerv) L(glTexParameteri)
    L(glEGLImageTargetTexture2DOES) L(glFlush) L(glFinish)
#undef L
    return ok;
}

const char* kShader = R"(
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; float2 uv; };
vertex V vs(uint i [[vertex_id]]) {
    float2 q = float2((i << 1) & 2, i & 2);  // 0,0 2,0 0,2: one triangle over the screen
    // a straight copy, row for row (the layer is shown flipped: GL's row 0, the bottom, sits in the texture's first row -
    // as in direct mode, where GL draws into the drawable itself; owner, 2026-11-11: direct mode upside down)
    V o; o.p = float4(q * 2.0 - 1.0, 0.0, 1.0); o.uv = float2(q.x, 1.0 - q.y);
    return o;
}
fragment half4 fs(V in [[stage_in]], texture2d<half> t [[texture(0)]], constant float& gain [[buffer(0)]]) {
    constexpr sampler s(coord::normalized, filter::nearest, address::clamp_to_edge);
    return half4(t.sample(s, in.uv).rgb * half(gain), 1.0h);
}

)";

bool device() {
    if (g_dev) return true;
    EGLDisplay dpy = f.eglGetCurrentDisplay();
    EGLAttrib dev = 0, mtl = 0;
    if (!dpy || !f.eglQueryDisplayAttribEXT(dpy, kDeviceExt, &dev) || !dev || !f.eglQueryDeviceAttribEXT((void*)dev, kMetalDevice, &mtl) || !mtl) {
        log("no Metal device from ANGLE");
        return false;
    }
    g_dev = (__bridge id<MTLDevice>)(void*)mtl;
    g_queue = [g_dev newCommandQueue];
    g_event = [g_dev newSharedEvent];
    NSError* err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(kShader) options:nil error:&err];
    if (!lib) {
        log(std::string("present shader: ") + (err ? err.localizedDescription.UTF8String : "?"));
        g_dev = nil;
        return false;
    }
    MTLRenderPipelineDescriptor* pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"vs"];
    pd.fragmentFunction = [lib newFunctionWithName:@"fs"];
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA16Float;
    g_pipe = [g_dev newRenderPipelineStateWithDescriptor:pd error:&err];
    if (!g_pipe || !g_queue || !g_event) {
        log("present pipeline not made");
        g_dev = nil;
        return false;
    }
    return true;
}

bool gl_event(uint64_t v, bool wait) {
    EGLDisplay dpy = f.eglGetCurrentDisplay();
    const EGLAttrib attrs[] = {kSyncMetalEventObject, (EGLAttrib)(__bridge void*)g_event, kSyncValueLo, (EGLAttrib)(v & 0xffffffffu),
                               kSyncValueHi, (EGLAttrib)(v >> 32), wait ? kSyncCondition : kNone, wait ? kSyncMetalEventSignaled : kNone, kNone};
    EGLSync s = f.eglCreateSync(dpy, (GLenum)kSyncMetalEvent, attrs);
    if (!s) {
        log(std::string(wait ? "GL wait" : "GL signal") + " on the shared event refused: CPU waits instead");
        return false;
    }
    bool ok = true;
    if (wait) ok = f.eglWaitSync(dpy, s, 0);
    else f.glFlush();
    f.eglDestroySync(dpy, s);
    return ok;
}

}  // namespace

namespace ios {

unsigned edr_share_gl(id<MTLTexture> t) {
    const EGLAttrib attrs[] = {kNone};
    EGLImage img = f.eglCreateImage(f.eglGetCurrentDisplay(), nullptr, kMetalTexture, (__bridge void*)t, attrs);
    if (!img) { log("EGLImage refused (EGL error 0x" + std::to_string(f.eglGetError()) + ")"); return 0; }
    int prev = 0;
    GLuint gl = 0;
    f.glGetIntegerv(0x8069, &prev);
    f.glGenTextures(1, &gl);
    f.glBindTexture(0x0DE1, gl);
    f.glEGLImageTargetTexture2DOES(0x0DE1, img);
    f.glTexParameteri(0x0DE1, 0x2801, 0x2600);
    f.glTexParameteri(0x0DE1, 0x2800, 0x2600);
    f.glTexParameteri(0x0DE1, 0x2802, 0x812F);
    f.glTexParameteri(0x0DE1, 0x2803, 0x812F);
    f.glBindTexture(0x0DE1, (GLuint)prev);
    return gl;
}

void edr_set_layer(void* layer) { g_layer = (__bridge CAMetalLayer*)layer; }
void edr_set_format(bool rgba8) { g_rgba8 = rgba8; }

void edr_set_gain(float gain) { g_gain = gain; }

unsigned edr_screen_texture(int w, int h) {
    @autoreleasepool {
        if (!g_layer || !load() || !device()) return 0;
        MTLTextureDescriptor* d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:(g_rgba8 ? MTLPixelFormatRGBA8Unorm : MTLPixelFormatRGBA16Float) width:(NSUInteger)w
                                                                                    height:(NSUInteger)h mipmapped:NO];
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
        // shared, not private: ANGLE's glReadPixels of it (snapshots, capture probes) reads the bytes from the CPU, and on a
        // private texture that crashed (owner, 2026-11-11: crash_20261111_173503, rx::mtl::Texture::getBytes)
        auto make = [&](MTLStorageMode mode, EGLImage* img, GLuint* gl) -> id<MTLTexture> {
            d.storageMode = mode;
            id<MTLTexture> tex = [g_dev newTextureWithDescriptor:d];
            if (!tex) return nil;
            const EGLAttrib attrs[] = {kNone};
            *img = f.eglCreateImage(f.eglGetCurrentDisplay(), nullptr, kMetalTexture, (__bridge void*)tex, attrs);
            if (!*img) {
                log("EGLImage of the screen texture refused (EGL error 0x" + std::to_string(f.eglGetError()) + ")");
                return nil;
            }
            int prev = 0;
            f.glGetIntegerv(0x8069, &prev);
            f.glGenTextures(1, gl);
            f.glBindTexture(0x0DE1, *gl);
            f.glEGLImageTargetTexture2DOES(0x0DE1, *img);
            f.glTexParameteri(0x0DE1, 0x2801, 0x2600);
            f.glTexParameteri(0x0DE1, 0x2800, 0x2600);
            f.glBindTexture(0x0DE1, (GLuint)prev);
            return tex;
        };
        g_tex = make(MTLStorageModeShared, &g_img, &g_gl_tex);
        if (!g_tex) return 0;
        g_fast = make(MTLStorageModePrivate, &g_fast_img, &g_gl_fast);
        if (!g_fast) g_gl_fast = 0;  // then the readable one on every frame
        g_src = g_tex;
        g_layer.device = g_dev;
        g_layer.pixelFormat = MTLPixelFormatRGBA16Float;
        g_layer.framebufferOnly = !kDirect;  // in direct mode the drawables are GL render targets (EGLImages)
        g_layer.drawableSize = CGSizeMake(w, h);
        CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceExtendedSRGB);
        g_layer.colorspace = cs;
        CGColorSpaceRelease(cs);
        if (@available(iOS 16.0, *)) g_layer.wantsExtendedDynamicRangeContent = guest::host_config().edr_peak > 0.0f;  // SDR: no EDR mode
        log("screen texture " + std::to_string(w) + "x" + std::to_string(h) + (g_rgba8 ? " RGBA8 (x peak at present)" : " RGBA16Float") + ", presented through our own extended sRGB layer");
        fg_prepare(g_dev, g_layer, w, h);
        return g_gl_tex;
    }
}

unsigned edr_begin_frame(bool copy) {
    @autoreleasepool {
        g_drawable = nil;
        fg_new_frame();
        if (!kDirect) {
            const bool fast = !copy && g_fast;
            g_src = fast ? g_fast : g_tex;
            return fast ? g_gl_fast : g_gl_tex;
        }
        g_src = g_tex;
        if (copy || !g_tex || !g_layer) return g_gl_tex;
        id<CAMetalDrawable> dr = [g_layer nextDrawable];
        if (!dr) return g_gl_tex;
        id<MTLTexture> t = dr.texture;
        for (int i = 0; i < g_nshared; ++i)
            if (g_shared[i].tex == t) {
                g_drawable = dr;
                return g_shared[i].gl;
            }
        if (g_nshared == 8) return g_gl_tex;  // more drawable textures than expected (3): the copy
        const EGLAttrib attrs[] = {kNone};
        EGLImage img = f.eglCreateImage(f.eglGetCurrentDisplay(), nullptr, kMetalTexture, (__bridge void*)t, attrs);
        if (!img) {
            log("EGLImage of a drawable refused (EGL error 0x" + std::to_string(f.eglGetError()) + "): copy mode");
            g_nshared = 8;
            return g_gl_tex;
        }
        int prev = 0;
        GLuint gl = 0;
        f.glGetIntegerv(0x8069, &prev);
        f.glGenTextures(1, &gl);
        f.glBindTexture(0x0DE1, gl);
        f.glEGLImageTargetTexture2DOES(0x0DE1, img);
        f.glTexParameteri(0x0DE1, 0x2801, 0x2600);
        f.glTexParameteri(0x0DE1, 0x2800, 0x2600);
        f.glBindTexture(0x0DE1, (GLuint)prev);
        if (!g_keep) g_keep = [NSMutableArray array];
        [g_keep addObject:t];
        g_shared[g_nshared++] = {t, img, gl};
        log("drawable texture " + std::to_string(g_nshared) + " shared with GL (direct mode)");
        g_drawable = dr;
        return gl;
    }
}

bool edr_present() {
    @autoreleasepool {
        if (!g_tex || !g_layer) return false;
        if (g_drawable) {  // direct: GL drew into the drawable; present it once GL is done
            id<CAMetalDrawable> dr = g_drawable;
            g_drawable = nil;
            const uint64_t n = g_value + 1;
            bool evented = g_event_sync && gl_event(n, false);
            if (!evented) {
                g_event_sync = false;
                f.glFinish();
            }
            id<MTLCommandBuffer> cb = [g_queue commandBuffer];
            if (!cb) return false;
            if (evented) [cb encodeWaitForEvent:g_event value:n];
            [cb presentDrawable:dr];
            [cb commit];
            g_value = n;
            if ((++g_direct + g_copied) % 600 == 0) {
                char b[120];
                std::snprintf(b, sizeof b, "frames presented: %llu direct, %llu copied", (unsigned long long)g_direct, (unsigned long long)g_copied);
                log(b);
            }
            return true;
        }
        if (fg_ready()) {  // FRAME GENERATION: its own images, shown by its own thread
            const uint64_t v = g_value + 1;
            const bool ev = g_event_sync && gl_event(v, false);
            if (!ev) g_event_sync = false, f.glFinish();
            id<MTLCommandBuffer> cb = [g_queue commandBuffer];
            if (!cb) return false;
            if (ev) [cb encodeWaitForEvent:g_event value:v];
            fg_encode(cb, g_gain);
            if (ev) [cb encodeSignalEvent:g_event value:v + 1];
            [cb commit];
            g_value = v + 1;
            if (!ev) [cb waitUntilCompleted];
            else if (!gl_event(v + 1, true)) g_event_sync = false, [cb waitUntilCompleted];
            fg_wait();
            return true;
        }
        fg_drain();
        ++g_copied;
        const uint64_t n = g_value + 1;
        bool evented = g_event_sync && gl_event(n, false);
        if (!evented) {
            g_event_sync = false;
            f.glFinish();
        }
        const uint64_t pk = ++g_pace_frames;
        {
            std::lock_guard<std::mutex> lk(g_pace_mu);
            g_pace[pk % kPace] = Pace{};
            g_pace[pk % kPace].submit = CACurrentMediaTime();
        }
        if (evented) {
            if (!g_listener) g_listener = [[MTLSharedEventListener alloc] initWithDispatchQueue:dispatch_queue_create("saart.pace", DISPATCH_QUEUE_SERIAL)];
            [g_event notifyListener:g_listener atValue:n block:^(id<MTLSharedEvent>, uint64_t) {
                std::lock_guard<std::mutex> lk(g_pace_mu);
                g_pace[pk % kPace].gl_done = CACurrentMediaTime();
            }];
        }
        const double w0 = CACurrentMediaTime();
        id<CAMetalDrawable> dr = [g_layer nextDrawable];
        {
            std::lock_guard<std::mutex> lk(g_pace_mu);
            g_pace[pk % kPace].wait_ms = (CACurrentMediaTime() - w0) * 1000.0;
        }
        if (dr)
            [dr addPresentedHandler:^(id<MTLDrawable> d) {
                std::lock_guard<std::mutex> lk(g_pace_mu);
                g_pace[pk % kPace].presented = d.presentedTime;
            }];
        pace_check(pk > 6 ? pk - 6 : 0);
        id<MTLCommandBuffer> cb = [g_queue commandBuffer];
        if (!cb) return false;
        if (evented) [cb encodeWaitForEvent:g_event value:n];
        if (dr) {
            MTLRenderPassDescriptor* rp = [MTLRenderPassDescriptor renderPassDescriptor];
            rp.colorAttachments[0].texture = dr.texture;
            rp.colorAttachments[0].loadAction = MTLLoadActionDontCare;
            rp.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
            [e setRenderPipelineState:g_pipe];
            [e setFragmentTexture:(g_src ? g_src : g_tex) atIndex:0];
            const float gain = g_gain;
            [e setFragmentBytes:&gain length:sizeof gain atIndex:0];
            [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [e endEncoding];
            // FPS (HostConfig::race_fps; owner, 2026-11-12): in a race each image held at least 1 / race_fps - an even 25 ms at 40
            // on ProMotion (3 of its 120 Hz refreshes), 33 ms at 30; the drawables then pace the game. Menus at 60: with ProMotion
            // above 60 Hz allowed (Info.plist), an unpaced present would let the game run to 120.
            const auto& hc = guest::host_config();
            const int rf = (int)std::lround(hc.race_fps), fps = hc.racing_now && rf >= 20 ? rf : 60;
            [cb presentDrawable:dr afterMinimumDuration:1.0 / fps];
        }
        if (evented) [cb encodeSignalEvent:g_event value:n + 1];
        if (g_frames % 600 == 300)
            [cb addCompletedHandler:^(id<MTLCommandBuffer> b) { g_gpu_ms = (b.GPUEndTime - b.GPUStartTime) * 1000.0; }];
        [cb commit];
        g_value = n + 1;
        if (evented) {
            if (!gl_event(n + 1, true)) {
                g_event_sync = false;
                [cb waitUntilCompleted];
            }
        } else {
            [cb waitUntilCompleted];
        }
        if (++g_frames == 1 || g_frames % 600 == 0) {
            char b[160];
            std::snprintf(b, sizeof b, "presented frame %llu%s, %s sync, present pass GPU %.2f ms", (unsigned long long)g_frames,
                          dr ? "" : " (no drawable)", g_event_sync ? "shared-event" : "CPU", g_gpu_ms.load());
            log(b);
        }
        return dr != nil;
    }
}

}  // namespace ios
