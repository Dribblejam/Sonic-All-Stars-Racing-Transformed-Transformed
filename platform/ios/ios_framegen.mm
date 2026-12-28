// FRAME GENERATION (owner, 2026-12-23: "frame gen ... with smaller picture and whatever res/AA settings you see fit"): 40 drawn frames a second shown as
// 120. gl_fsr leaves the 3D picture (TAA, at the scene's own size) and its motion + depth in textures of ours, the HUD goes to a full-size one. Per drawn
// frame: Apple's MTLFXFrameInterpolator makes the image half way, third_party/mfg from it the ones at 1/3 and 2/3 (all at the scene's size), and a display
// thread shows one image per 120 Hz refresh: enlarged (Catmull-Rom), HUD over it. The game waits so that at most one set of images is queued behind the one
// being shown. History: the 2026-11 version (git 6a0ecc2) generated at the screen's size, 11 - 20 ms a frame, and could not keep an even pace.
#include "ios_framegen.h"

#import <MetalFX/MetalFX.h>
#import <UIKit/UIKit.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <mutex>
#include <string>

#import "MFGKernels.h"
#include "gl_bridge.h"
#include "gl_fsr.h"
#include "gl_shadows.h"
#include "host_config.h"
#include "imports_internal.h"
#include "mfg_metal.h"

namespace ios {
namespace {
void log(const std::string& s) { guest::host_log("[fg] " + s + "\n"); }

constexpr int kSets = 3;  // drawn frames' images: one being shown, one queued, one being drawn
struct Set { id<MTLTexture> col, hud, gen[2]; unsigned gl_col, gl_hud; } g_set[kSets];
struct Image { id<MTLTexture> pic, hud; uint64_t set; bool counts; };

id<MTLDevice> g_dev;
CAMetalLayer* g_layer;
id<MTLCommandQueue> g_show_queue;
id<MTLRenderPipelineState> g_split, g_show;
id<MTLDepthStencilState> g_always;
id<MTLTexture> g_aux, g_motion, g_depth, g_mid;
unsigned g_gl_aux = 0;
id g_interp;  // id<MTLFXFrameInterpolator>
MFGKernels* g_mfg;
int g_sw = 0, g_sh = 0, g_w = 0, g_h = 0;
bool g_ok = false, g_failed = false, g_is_ready = false, g_prev = false;
guest::fsr::FrameInfo g_info;
uint64_t g_k = 1;  // the set being drawn (its textures: g_k % kSets)

std::mutex g_mu;
std::condition_variable g_cv;
std::deque<Image> g_queue;          // finished images, in order
uint64_t g_begun = 0, g_sent = 0;   // the last set whose first image was shown / the last one handed to the GPU
int g_flying = 0;                   // sets on the GPU
std::atomic<float> g_gain{1.0f};
std::atomic<double> g_gen_ms{0.0};
std::atomic<int> g_way{2};  // how an image is handed to the screen: 2 plain (1 per refresh for 100 s; 0 / 1, at a set time, could lock at 2 refreshes: run r1, 2026-12-23)
uint64_t g_made = 0, g_plain = 0, g_timeouts = 0;
struct Shown { uint64_t n[5] = {}, empty = 0, dropped = 0; double last = 0, wait_ms = 0, waits = 0, ticks = 0, step = 0; } g_shown;  // under g_mu

const char* kShaders = R"(
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; float2 uv; };
vertex V vs(uint i [[vertex_id]]) {
    float2 q = float2((i << 1) & 2, i & 2);
    V o; o.p = float4(q * 2.0 - 1.0, 0.0, 1.0); o.uv = float2(q.x, 1.0 - q.y);  // (row for row, as ios_edr.mm: the layer is shown flipped)
    return o;
}
struct O { float2 m [[color(0)]]; float d [[depth(any)]]; };
fragment O split(V in [[stage_in]], texture2d<float> t [[texture(0)]]) {
    float4 v = t.read(uint2(in.p.xy));
    return {v.xy, 1.0 - v.z};
}
// the small picture enlarged with a Catmull-Rom filter (5 bilinear taps), the HUD over it
fragment half4 show(V in [[stage_in]], texture2d<float> t [[texture(0)]], texture2d<half> hud [[texture(1)]], constant float& gain [[buffer(0)]]) {
    constexpr sampler s(coord::normalized, filter::linear, address::clamp_to_edge);
    float2 size = float2(t.get_width(), t.get_height()), p = in.uv * size, c = floor(p - 0.5) + 0.5, f = p - c;
    float2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f)), w1 = 1.0 + f * f * (-2.5 + 1.5 * f), w2 = f * (0.5 + f * (2.0 - 1.5 * f)), w3 = f * f * (-0.5 + 0.5 * f);
    float2 w12 = w1 + w2, a = (c - 1.0) / size, b = (c + w2 / w12) / size, d = (c + 2.0) / size;
    float3 r = t.sample(s, float2(b.x, a.y)).rgb * (w12.x * w0.y) + t.sample(s, float2(a.x, b.y)).rgb * (w0.x * w12.y) + t.sample(s, b).rgb * (w12.x * w12.y) +
               t.sample(s, float2(d.x, b.y)).rgb * (w3.x * w12.y) + t.sample(s, float2(b.x, d.y)).rgb * (w12.x * w3.y);
    r /= w12.x * w0.y + w0.x * w12.y + w12.x * w12.y + w3.x * w12.y + w12.x * w3.y;
    half4 h = hud.read(uint2(in.p.xy));
    return half4((half3(max(r, 0.0)) * (1.0h - h.a) + h.rgb) * half(gain), 1.0h);
}
)";

void show_one(CADisplayLink* link) {
    Image im;
    {
        std::lock_guard<std::mutex> lk(g_mu);
        if (g_queue.empty()) {
            if (g_shown.last > 0 && CACurrentMediaTime() - g_shown.last < 0.1) ++g_shown.empty;
            return;
        }
        im = g_queue.front();
        g_queue.pop_front();
        g_begun = im.set;
    }
    g_cv.notify_all();
    const double t0 = CACurrentMediaTime();
    id<CAMetalDrawable> dr = [g_layer nextDrawable];
    const double waited = (CACurrentMediaTime() - t0) * 1000.0;
    id<MTLCommandBuffer> cb = dr ? [g_show_queue commandBuffer] : nil;
    if (!cb) return;
    MTLRenderPassDescriptor* rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = dr.texture, rp.colorAttachments[0].loadAction = MTLLoadActionDontCare, rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
    const float gain = g_gain.load();
    [e setRenderPipelineState:g_show];
    [e setFragmentTexture:im.pic atIndex:0];
    [e setFragmentTexture:im.hud atIndex:1];
    [e setFragmentBytes:&gain length:sizeof gain atIndex:0];
    [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [e endEncoding];
    [dr addPresentedHandler:^(id<MTLDrawable> d) {
        std::lock_guard<std::mutex> lk(g_mu);
        const double t = d.presentedTime;
        if (t <= 0) { ++g_shown.dropped; return; }
        if (g_shown.last > 0 && t - g_shown.last < 0.2) ++g_shown.n[std::min(4, std::max(0, (int)((t - g_shown.last) * 120.0 + 0.5)))];
        g_shown.last = t;
    }];
    // (one refresh later than the soonest: the game's own GPU work can hold this pass up for some ms)
    switch (g_way.load()) {
        case 0: [cb presentDrawable:dr atTime:link.targetTimestamp + 1.0 / 120.0 - 0.002]; break;
        case 1: [cb presentDrawable:dr atTime:link.targetTimestamp - 0.002]; break;
        case 2: [cb presentDrawable:dr]; break;
        default: [cb presentDrawable:dr afterMinimumDuration:1.0 / 120.0]; break;
    }
    [cb commit];
    if (im.counts) ++guest::g_fg_shown;
    std::lock_guard<std::mutex> lk(g_mu);
    g_shown.wait_ms = std::max(g_shown.wait_ms, waited), g_shown.waits += waited, ++g_shown.ticks, g_shown.step += (link.targetTimestamp - link.timestamp) * 1000.0;
}
}  // namespace
}  // namespace ios

@interface SAARTFrameShow : NSObject
@end
@implementation SAARTFrameShow
- (void)tick:(CADisplayLink*)link { @autoreleasepool { ios::show_one(link); } }
@end

namespace ios {
namespace {
id<MTLTexture> tex(MTLPixelFormat p, int w, int h, MTLTextureUsage u) {
    MTLTextureDescriptor* t = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:p width:(NSUInteger)w height:(NSUInteger)h mipmapped:NO];
    t.usage = u | MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget, t.storageMode = MTLStorageModePrivate;
    return [g_dev newTextureWithDescriptor:t];
}

bool make(int w, int h) {  // the interpolator and every texture for a scene of w x h (once: the scene's size is fixed at the start)
    if (@available(iOS 26.0, *)) {
        const double t0 = CACurrentMediaTime();
        MTLFXFrameInterpolatorDescriptor* d = [MTLFXFrameInterpolatorDescriptor new];
        d.colorTextureFormat = d.outputTextureFormat = MTLPixelFormatRGBA8Unorm;
        d.depthTextureFormat = MTLPixelFormatDepth32Float, d.motionTextureFormat = MTLPixelFormatRG16Float;
        d.inputWidth = d.outputWidth = (NSUInteger)w, d.inputHeight = d.outputHeight = (NSUInteger)h;
        id<MTLFXFrameInterpolator> fi = [d newFrameInterpolatorWithDevice:g_dev];
        if (!fi) { log("the interpolator was refused"); return false; }
        g_interp = fi;
        for (Set& s : g_set) {
            s.col = tex(MTLPixelFormatRGBA8Unorm, w, h, fi.colorTextureUsage), s.hud = tex(MTLPixelFormatRGBA8Unorm, g_sw, g_sh, 0);
            for (auto& g : s.gen) g = tex(MTLPixelFormatRGBA8Unorm, w, h, 0);
            if (!s.col || !s.hud || !s.gen[0] || !s.gen[1] || !(s.gl_col = edr_share_gl(s.col)) || !(s.gl_hud = edr_share_gl(s.hud))) return false;
        }
        g_aux = tex(MTLPixelFormatRGBA16Float, w, h, 0), g_mid = tex(MTLPixelFormatRGBA8Unorm, w, h, fi.outputTextureUsage);
        g_motion = tex(MTLPixelFormatRG16Float, w, h, fi.motionTextureUsage), g_depth = tex(MTLPixelFormatDepth32Float, w, h, fi.depthTextureUsage);
        if (!g_aux || !g_mid || !g_motion || !g_depth || !(g_gl_aux = edr_share_gl(g_aux))) return false;
        if (![g_mfg configureWidth:(NSUInteger)w height:(NSUInteger)h output:g_mid]) { log("the repo's shaders refused this size"); return false; }
        g_w = w, g_h = h;
        char b[200];
        std::snprintf(b, sizeof b, "on: 40 drawn -> 120 shown, picture %dx%d, HUD %dx%d, made in %.0f ms", w, h, g_sw, g_sh, (CACurrentMediaTime() - t0) * 1000.0);
        log(b);
        return true;
    }
    return false;
}

bool targets(int w, int h, uint32_t* col, uint32_t* aux) {
    if (!g_ok || g_failed) return false;
    if (g_w != w || g_h != h) @autoreleasepool {
        if (g_w || !make(w, h)) { g_failed = true, log("off: set-up failed or the scene's size changed"); return false; }
    }
    *col = g_set[g_k % kSets].gl_col, *aux = g_gl_aux;
    return true;
}
void ready(const guest::fsr::FrameInfo& i) { g_info = i, g_is_ready = true; }

// The measured auto-race only: a few sets of images saved whole (Documents/logs/fg_<n>_<image>.rgba), to look at what was made
void save_images(id<MTLCommandBuffer> cb, const Set& now, id<MTLTexture> prev) {
    // (Seasonal Shrines' gate stairs: eight sets there, 25 drawn frames apart; elsewhere one every 400, seven at most)
    static int n = 0, stairs = 0, others = 0;
    static uint64_t next = 0, next_other = 300;
    float cam[3] = {0, 0, 0};
    if (!guest::g_perf_race.load() || !guest::gl_game_camera(cam)) return;
    const bool st = cam[0] > -165 && cam[0] < 85 && cam[1] > -62 && cam[1] < 137 && cam[2] > -100 && cam[2] < 180;
    if (st && stairs < 8 && g_made >= next) ++stairs, next = g_made + 25;
    else if (!st && others < 7 && g_made >= next_other) ++others, next_other = g_made + 400;
    else return;
    const int id_ = n++;
    {
        char b[160];
        std::snprintf(b, sizeof b, "set %d%s, camera %.1f %.1f %.1f; moving:", id_, st ? " (stairs)" : "", cam[0], cam[1], cam[2]);
        log(b + guest::shadows::motion_report());
    }
    NSArray<id<MTLTexture>>* t = @[prev, now.gen[0], g_mid, now.gen[1], now.col, g_motion, g_aux, g_mfg.lastMotion];
    NSMutableArray<id<MTLBuffer>>* bufs = [NSMutableArray array];
    const NSUInteger row = (NSUInteger)g_w * 4;
    id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    for (id<MTLTexture> x in t) {
        const NSUInteger wide = x.pixelFormat == MTLPixelFormatRGBA16Float ? 2 : 1;
        id<MTLBuffer> b = [g_dev newBufferWithLength:row * wide * (NSUInteger)g_h options:MTLResourceStorageModeShared];
        [e copyFromTexture:x sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake((NSUInteger)g_w, (NSUInteger)g_h, 1) toBuffer:b
                destinationOffset:0 destinationBytesPerRow:row * wide destinationBytesPerImage:row * wide * (NSUInteger)g_h];
        [bufs addObject:b];
    }
    [e endEncoding];
    const std::string dir = guest::host_config().run_dir + "/../logs/fg_" + std::to_string(id_) + "_";
    [cb addCompletedHandler:^(id<MTLCommandBuffer>) {
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            bool ok = true;
            for (NSUInteger i = 0; i < bufs.count; ++i) {
                FILE* f = std::fopen((dir + std::to_string(i) + ".rgba").c_str(), "wb");
                ok = f && std::fwrite(bufs[i].contents, 1, bufs[i].length, f) == bufs[i].length && ok;
                if (f) std::fclose(f);
            }
            log("images of set " + std::to_string(id_) + (ok ? " saved" : " NOT saved"));
        });
    }];
}
const guest::fsr::FrameGen kFrameGen = {targets, ready};
}  // namespace

void fg_prepare(id<MTLDevice> dev, CAMetalLayer* layer, int sw, int sh) {
    if (g_ok || !guest::host_config().frame_gen) return;
    if (@available(iOS 26.0, *)) {
        if (![MTLFXFrameInterpolatorDescriptor supportsDevice:dev]) { log("this device has no frame interpolator: off"); return; }
        g_dev = dev, g_layer = layer, g_sw = sw, g_sh = sh;
        g_show_queue = [dev newCommandQueue];
        NSError* err = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:@(kShaders) options:nil error:&err];
        g_mfg = [[MFGKernels alloc] initWithDevice:dev source:[NSString stringWithUTF8String:kMfgMetal]];
        if (!lib || !g_mfg || !g_show_queue) { log(std::string("shaders: ") + (err ? err.localizedDescription.UTF8String : "the repo's refused")); return; }
        MTLRenderPipelineDescriptor* pd = [MTLRenderPipelineDescriptor new];
        pd.vertexFunction = [lib newFunctionWithName:@"vs"], pd.fragmentFunction = [lib newFunctionWithName:@"show"];
        pd.colorAttachments[0].pixelFormat = layer.pixelFormat;
        g_show = [dev newRenderPipelineStateWithDescriptor:pd error:&err];
        pd.fragmentFunction = [lib newFunctionWithName:@"split"];
        pd.colorAttachments[0].pixelFormat = MTLPixelFormatRG16Float, pd.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float;
        g_split = [dev newRenderPipelineStateWithDescriptor:pd error:&err];
        MTLDepthStencilDescriptor* dd = [MTLDepthStencilDescriptor new];
        dd.depthCompareFunction = MTLCompareFunctionAlways, dd.depthWriteEnabled = YES;
        g_always = [dev newDepthStencilStateWithDescriptor:dd];
        if (!g_show || !g_split || !g_always) { log(std::string("pipelines: ") + (err ? err.localizedDescription.UTF8String : "?")); return; }
        NSThread* th = [[NSThread alloc] initWithBlock:^{
            CADisplayLink* link = [CADisplayLink displayLinkWithTarget:[SAARTFrameShow new] selector:@selector(tick:)];
            link.preferredFrameRateRange = CAFrameRateRangeMake(120, 120, 120);
            [link addToRunLoop:NSRunLoop.currentRunLoop forMode:NSRunLoopCommonModes];
            [NSRunLoop.currentRunLoop run];
        }];
        th.name = @"SaartFrameShow", th.qualityOfService = NSQualityOfServiceUserInteractive;
        [th start];
        g_ok = true;
        guest::fsr::set_framegen(&kFrameGen);
    } else {
        log("needs iOS 26: off");
    }
}

void fg_new_frame() { g_is_ready = false; }
bool fg_ready() { return g_is_ready; }
unsigned fg_hud_texture() { return g_is_ready ? g_set[g_k % kSets].gl_hud : 0; }

void fg_encode(id<MTLCommandBuffer> cb, float gain) {
    if (@available(iOS 26.0, *)) {
        g_is_ready = false, g_gain = gain;
        const Set& s = g_set[g_k % kSets];
        id<MTLTexture> prev = g_set[(g_k + kSets - 1) % kSets].col;
        MTLRenderPassDescriptor* rp = [MTLRenderPassDescriptor renderPassDescriptor];
        rp.colorAttachments[0].texture = g_motion, rp.colorAttachments[0].loadAction = MTLLoadActionDontCare, rp.colorAttachments[0].storeAction = MTLStoreActionStore;
        rp.depthAttachment.texture = g_depth, rp.depthAttachment.loadAction = MTLLoadActionDontCare, rp.depthAttachment.storeAction = MTLStoreActionStore;
        id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
        [e setRenderPipelineState:g_split];
        [e setDepthStencilState:g_always];
        [e setFragmentTexture:g_aux atIndex:0];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [e endEncoding];
        const MFGProjection p = {{(float)g_w, (float)g_h}, {0, 0}, 1 / 3.0f, 0};
        bool gen = [g_mfg project:cb motion:g_aux depth:g_depth options:p] && g_prev && !g_info.reset;
        if (gen) {
            id<MTLFXFrameInterpolator> fi = (id<MTLFXFrameInterpolator>)g_interp;
            fi.colorTexture = s.col, fi.prevColorTexture = prev, fi.depthTexture = g_depth, fi.motionTexture = g_motion, fi.outputTexture = g_mid;
            fi.motionVectorScaleX = (float)g_w, fi.motionVectorScaleY = (float)g_h;
            fi.jitterOffsetX = fi.jitterOffsetY = 0, fi.deltaTime = g_info.dt;
            fi.fieldOfView = g_info.fov_deg, fi.aspectRatio = g_info.aspect, fi.nearPlane = g_info.near_z, fi.farPlane = g_info.far_z;
            fi.depthReversed = NO, fi.shouldResetHistory = g_made == 0;
            [fi encodeToCommandBuffer:cb];
            gen = [g_mfg resolve:cb previous:prev current:s.col midpoint:g_mid ui:nil];
        }
        if (gen) {  // (the repo keeps one / two textures of its own for them: copied, they are shown later)
            id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
            [b copyFromTexture:g_mfg.early toTexture:s.gen[0]];
            [b copyFromTexture:g_mfg.late toTexture:s.gen[1]];
            [b endEncoding];
            save_images(cb, s, prev);
        }
        ++(gen ? g_made : g_plain);
        g_prev = true;
        const uint64_t k = g_k++;
        const Image im[3] = {{gen ? s.gen[0] : s.col, s.hud, k, true}, {gen ? s.gen[1] : s.col, s.hud, k, gen}, {s.col, s.hud, k, gen}};
        const Image i0 = im[0], i1 = im[1], i2 = im[2];
        {
            std::lock_guard<std::mutex> lk(g_mu);
            ++g_flying, g_sent = k;
        }
        [cb addCompletedHandler:^(id<MTLCommandBuffer> b) {
            g_gen_ms = (b.GPUEndTime - b.GPUStartTime) * 1000.0;
            if (b.error) log(std::string("GPU error: ") + b.error.localizedDescription.UTF8String);
            {
                std::lock_guard<std::mutex> lk(g_mu);
                g_queue.push_back(i0), g_queue.push_back(i1), g_queue.push_back(i2);
                --g_flying;
            }
            g_cv.notify_all();
        }];
    }
}

void fg_wait() {
    std::unique_lock<std::mutex> lk(g_mu);
    const uint64_t want = g_sent - 1;
    if (!g_cv.wait_for(lk, std::chrono::milliseconds(100), [&] { return g_begun >= want; })) ++g_timeouts;
    static double next = 0;
    if (CACurrentMediaTime() >= next) {
        next = CACurrentMediaTime() + 5.0;
        const Shown s = g_shown;
        g_shown = Shown{}, g_shown.last = s.last;
        lk.unlock();
        char b[500];
        std::snprintf(b, sizeof b, "way %d: display link step %.1f ms, screen waits %.1f ms on average; %llu drawn frames with images between, %llu without; refreshes an image stayed: 0 %llu, 1 %llu, 2 %llu, 3 %llu, 4+ %llu; none ready %llu, not shown %llu, longest wait for a screen %.1f ms; "
                      "making them %.2f ms GPU; game waits given up %llu", g_way.load(), s.step / std::max(1.0, s.ticks), s.waits / std::max(1.0, s.ticks), (unsigned long long)g_made, (unsigned long long)g_plain, (unsigned long long)s.n[0], (unsigned long long)s.n[1],
                      (unsigned long long)s.n[2], (unsigned long long)s.n[3], (unsigned long long)s.n[4], (unsigned long long)s.empty, (unsigned long long)s.dropped, s.wait_ms, g_gen_ms.load(), (unsigned long long)g_timeouts);
        log(b);

    }
}

void fg_drain() {
    if (!g_prev) return;
    g_prev = false;
    std::unique_lock<std::mutex> lk(g_mu);
    g_cv.wait_for(lk, std::chrono::milliseconds(100), [] { return g_queue.empty() && !g_flying; });
}
}  // namespace ios
