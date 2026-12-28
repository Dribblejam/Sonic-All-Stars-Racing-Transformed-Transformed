// METALFX (ANTI-ALIASING 6; owner, 2026-12-22: "yes, build the metalfx version and install it"): MTLFXTemporalScaler in TAA UPSCALE's place, behind
// gl_fsr.h External. The game draws through ANGLE on Metal: the picture, motion + depth and the result are Metal textures GL also sees
// (EGL_ANGLE_metal_texture_client_buffer, formats ios_edr.mm already shares), the two queues ordered on the GPU by a shared event.
// Conventions checked on a Mac against a supersampled truth (analysis/heat_study_2026-12-22.md): jitter = how far the content moved, +; motion = last
// place - this place, x the input's size. All on the render thread with the game's context current.
#import <Metal/Metal.h>
#import <MetalFX/MetalFX.h>

#include <dlfcn.h>

#include <atomic>
#include <cstdint>
#include <cstdio>
#include <string>

#include "gl_fsr.h"
#include "imports_internal.h"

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
constexpr EGLint kSyncMetalEvent = 0x34D8, kSyncMetalEventObject = 0x34D9, kSyncValueLo = 0x34DA, kSyncValueHi = 0x34DB, kSyncMetalEventSignaled = 0x34DC,
                 kSyncCondition = 0x30F8;

struct Fns {
    EGLDisplay (*eglGetCurrentDisplay)();
    EGLint (*eglGetError)();
    EGLImage (*eglCreateImage)(EGLDisplay, void*, GLenum, void*, const EGLAttrib*);
    EGLBoolean (*eglDestroyImage)(EGLDisplay, EGLImage);
    EGLBoolean (*eglQueryDisplayAttribEXT)(EGLDisplay, EGLint, EGLAttrib*);
    EGLBoolean (*eglQueryDeviceAttribEXT)(void*, EGLint, EGLAttrib*);
    EGLSync (*eglCreateSync)(EGLDisplay, GLenum, const EGLAttrib*);
    EGLBoolean (*eglWaitSync)(EGLDisplay, EGLSync, EGLint);
    EGLBoolean (*eglDestroySync)(EGLDisplay, EGLSync);
    void (*glGenTextures)(int, GLuint*);
    void (*glDeleteTextures)(int, const GLuint*);
    void (*glBindTexture)(GLenum, GLuint);
    void (*glGetIntegerv)(GLenum, int*);
    void (*glTexParameteri)(GLenum, GLenum, int);
    void (*glEGLImageTargetTexture2DOES)(GLenum, void*);
    void (*glFlush)();
    void (*glFinish)();
} f;

id<MTLDevice> g_dev;
id<MTLCommandQueue> g_queue;
id<MTLSharedEvent> g_event;
id<MTLRenderPipelineState> g_split;
id<MTLDepthStencilState> g_always;
id<MTLFXTemporalScaler> g_scaler;
id<MTLTexture> g_t[3], g_motion, g_depth;  // picture, motion + depth packed, result (shared with GL); unpacked for the scaler
EGLImage g_img[3];
GLuint g_gl[3];
uint64_t g_value = 0, g_runs = 0;
bool g_event_sync = true;
std::atomic<double> g_gpu_ms{0.0};
void log(const std::string& s) { guest::host_log("[metalfx] " + s + "\n"); }

const char* kSplit = R"(
#include <metal_stdlib>
using namespace metal;
vertex float4 vs(uint i [[vertex_id]]) { return float4(float2((i << 1) & 2, i & 2) * 2.0 - 1.0, 0.0, 1.0); }
struct O { float2 m [[color(0)]]; float d [[depth(any)]]; };
fragment O fs(float4 p [[position]], texture2d<float> t [[texture(0)]]) {
    float4 v = t.read(uint2(p.xy));
    return {v.xy, 1.0 - v.z};
}
)";

bool device() {
    if (g_scaler || g_split) return true;
    auto gp = (void* (*)(const char*))dlsym(RTLD_DEFAULT, "eglGetProcAddress");
    if (!gp) return false;
#define L(name) if (!(f.name = reinterpret_cast<decltype(f.name)>(gp(#name)))) { log("missing " #name); return false; }
    L(eglGetCurrentDisplay) L(eglGetError) L(eglCreateImage) L(eglDestroyImage) L(eglQueryDisplayAttribEXT) L(eglQueryDeviceAttribEXT) L(eglCreateSync)
    L(eglWaitSync) L(eglDestroySync) L(glGenTextures) L(glDeleteTextures) L(glBindTexture) L(glGetIntegerv) L(glTexParameteri)
    L(glEGLImageTargetTexture2DOES) L(glFlush) L(glFinish)
#undef L
    EGLDisplay dpy = f.eglGetCurrentDisplay();
    EGLAttrib dev = 0, mtl = 0;
    if (!dpy || !f.eglQueryDisplayAttribEXT(dpy, kDeviceExt, &dev) || !dev || !f.eglQueryDeviceAttribEXT((void*)dev, kMetalDevice, &mtl) || !mtl) {
        log("no Metal device from ANGLE");
        return false;
    }
    g_dev = (__bridge id<MTLDevice>)(void*)mtl;
    if (![MTLFXTemporalScalerDescriptor supportsDevice:g_dev]) { log("the temporal scaler does not support this device"); return false; }
    g_queue = [g_dev newCommandQueue];
    g_event = [g_dev newSharedEvent];
    NSError* err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(kSplit) options:nil error:&err];
    if (!lib) { log(std::string("shader: ") + (err ? err.localizedDescription.UTF8String : "?")); return false; }
    MTLRenderPipelineDescriptor* pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"vs"], pd.fragmentFunction = [lib newFunctionWithName:@"fs"];
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatRG16Float, pd.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float;
    MTLDepthStencilDescriptor* dd = [MTLDepthStencilDescriptor new];
    dd.depthCompareFunction = MTLCompareFunctionAlways, dd.depthWriteEnabled = YES;
    g_always = [g_dev newDepthStencilStateWithDescriptor:dd];
    g_split = [g_dev newRenderPipelineStateWithDescriptor:pd error:&err];
    if (!g_split) log(std::string("pipeline: ") + (err ? err.localizedDescription.UTF8String : "?"));
    return g_queue && g_event && g_always && g_split;
}

bool share(int k) {  // g_t[k] as a GL texture
    const EGLAttrib attrs[] = {kNone};
    g_img[k] = f.eglCreateImage(f.eglGetCurrentDisplay(), nullptr, (GLenum)kMetalTexture, (__bridge void*)g_t[k], attrs);
    if (!g_img[k]) {
        log("EGLImage " + std::to_string(k) + " refused (EGL error 0x" + std::to_string(f.eglGetError()) + ")");
        return false;
    }
    int prev = 0;
    f.glGetIntegerv(0x8069, &prev);
    f.glGenTextures(1, &g_gl[k]);
    f.glBindTexture(0x0DE1, g_gl[k]);
    f.glEGLImageTargetTexture2DOES(0x0DE1, g_img[k]);
    f.glTexParameteri(0x0DE1, 0x2801, 0x2601);
    f.glTexParameteri(0x0DE1, 0x2800, 0x2601);
    f.glTexParameteri(0x0DE1, 0x2802, 0x812F);
    f.glTexParameteri(0x0DE1, 0x2803, 0x812F);
    f.glBindTexture(0x0DE1, (GLuint)prev);
    return true;
}
void release() {
    for (int k = 0; k < 3; ++k) {
        if (g_gl[k]) f.glDeleteTextures(1, &g_gl[k]);
        if (g_img[k]) f.eglDestroyImage(f.eglGetCurrentDisplay(), g_img[k]);
        g_gl[k] = 0, g_img[k] = nullptr, g_t[k] = nil;
    }
    g_motion = g_depth = nil, g_scaler = nil;
}

bool targets(int iw, int ih, int ow, int oh, uint32_t* c, uint32_t* a, uint32_t* o) {
    @autoreleasepool {
        if (!device()) return false;
        release();
        const float most = [MTLFXTemporalScalerDescriptor supportedInputContentMaxScaleForDevice:g_dev];
        if ((float)ow > most * (float)iw || (float)oh > most * (float)ih) { log("the picture is too small for this screen (at most " + std::to_string(most) + " times)"); return false; }
        MTLFXTemporalScalerDescriptor* d = [MTLFXTemporalScalerDescriptor new];
        d.colorTextureFormat = MTLPixelFormatRGBA8Unorm, d.depthTextureFormat = MTLPixelFormatDepth32Float;
        d.motionTextureFormat = MTLPixelFormatRG16Float, d.outputTextureFormat = MTLPixelFormatRGBA8Unorm;
        d.inputWidth = (NSUInteger)iw, d.inputHeight = (NSUInteger)ih, d.outputWidth = (NSUInteger)ow, d.outputHeight = (NSUInteger)oh;
        d.requiresSynchronousInitialization = YES;
        g_scaler = [d newTemporalScalerWithDevice:g_dev];
        if (!g_scaler) { log("scaler refused"); return false; }
        auto tex = [&](MTLPixelFormat p, int w, int h, MTLTextureUsage u) {
            MTLTextureDescriptor* t = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:p width:(NSUInteger)w height:(NSUInteger)h mipmapped:NO];
            t.usage = u | MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget, t.storageMode = MTLStorageModePrivate;
            return [g_dev newTextureWithDescriptor:t];
        };
        g_t[0] = tex(MTLPixelFormatRGBA8Unorm, iw, ih, g_scaler.colorTextureUsage);
        g_t[1] = tex(MTLPixelFormatRGBA16Float, iw, ih, 0);
        g_t[2] = tex(MTLPixelFormatRGBA8Unorm, ow, oh, g_scaler.outputTextureUsage);
        g_motion = tex(MTLPixelFormatRG16Float, iw, ih, g_scaler.motionTextureUsage);
        g_depth = tex(MTLPixelFormatDepth32Float, iw, ih, g_scaler.depthTextureUsage);
        if (!g_t[0] || !g_t[1] || !g_t[2] || !g_motion || !g_depth || !share(0) || !share(1) || !share(2)) { release(); return false; }
        g_scaler.colorTexture = g_t[0], g_scaler.depthTexture = g_depth, g_scaler.motionTexture = g_motion, g_scaler.outputTexture = g_t[2];
        g_scaler.inputContentWidth = (NSUInteger)iw, g_scaler.inputContentHeight = (NSUInteger)ih;
        g_scaler.motionVectorScaleX = (float)iw, g_scaler.motionVectorScaleY = (float)ih;
        g_scaler.depthReversed = NO;
        *c = g_gl[0], *a = g_gl[1], *o = g_gl[2];
        log("temporal scaler " + std::to_string(iw) + "x" + std::to_string(ih) + " -> " + std::to_string(ow) + "x" + std::to_string(oh));
        return true;
    }
}

bool gl_event(uint64_t v, bool wait) {  // GL's queue signals the event at v, or waits for it
    EGLDisplay dpy = f.eglGetCurrentDisplay();
    const EGLAttrib attrs[] = {kSyncMetalEventObject, (EGLAttrib)(__bridge void*)g_event, kSyncValueLo, (EGLAttrib)(v & 0xffffffffu), kSyncValueHi, (EGLAttrib)(v >> 32),
                               wait ? kSyncCondition : kNone, wait ? kSyncMetalEventSignaled : kNone, kNone};
    EGLSync s = f.eglCreateSync(dpy, (GLenum)kSyncMetalEvent, attrs);
    if (!s) { log("shared event refused: the CPU waits instead"); return false; }
    bool ok = true;
    if (wait) ok = f.eglWaitSync(dpy, s, 0);
    else f.glFlush();
    f.eglDestroySync(dpy, s);
    return ok;
}

bool run(float jx, float jy, bool reset) {
    @autoreleasepool {
        if (!g_scaler) return false;
        const uint64_t n = g_value + 1;
        const bool ev = g_event_sync && gl_event(n, false);
        if (!ev) g_event_sync = false, f.glFinish();
        id<MTLCommandBuffer> cb = [g_queue commandBuffer];
        if (!cb) return false;
        if (ev) [cb encodeWaitForEvent:g_event value:n];
        MTLRenderPassDescriptor* rp = [MTLRenderPassDescriptor renderPassDescriptor];
        rp.colorAttachments[0].texture = g_motion, rp.colorAttachments[0].loadAction = MTLLoadActionDontCare, rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        rp.depthAttachment.texture = g_depth, rp.depthAttachment.loadAction = MTLLoadActionDontCare, rp.depthAttachment.storeAction = MTLStoreActionStore;
        id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
        [e setRenderPipelineState:g_split];
        [e setDepthStencilState:g_always];
        [e setFragmentTexture:g_t[1] atIndex:0];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [e endEncoding];
        g_scaler.jitterOffsetX = jx, g_scaler.jitterOffsetY = jy;
        g_scaler.reset = reset;
        [g_scaler encodeToCommandBuffer:cb];
        if (ev) [cb encodeSignalEvent:g_event value:n + 1];
        if (++g_runs % 600 == 300) [cb addCompletedHandler:^(id<MTLCommandBuffer> b) {
            if (b.error) log(std::string("GPU error: ") + b.error.localizedDescription.UTF8String);
            g_gpu_ms = (b.GPUEndTime - b.GPUStartTime) * 1000.0;
        }];
        [cb commit];
        g_value = n + 1;
        if (!ev) [cb waitUntilCompleted];
        else if (!gl_event(n + 1, true)) g_event_sync = false, [cb waitUntilCompleted];
        if (g_runs % 600 == 0) {
            char b[120];
            std::snprintf(b, sizeof b, "GPU %.2f ms (motion + depth unpacked, scaler), %s sync", g_gpu_ms.load(), g_event_sync ? "shared-event" : "CPU");
            log(b);
        }
        return true;
    }
}

const guest::fsr::External kTemporal = {targets, run};
struct Register { Register() { guest::fsr::set_external(&kTemporal); } } g_register;

}  // namespace
