// Checks runtime/bc_astc.cpp on the Mac's GPU, which reads both: each dumped DXT texture (mac_run SAART_DUMP_BC=<folder>) sampled as BC and,
// converted, as ASTC; the difference per channel. Build: clang++ -std=c++17 -O2 -fobjc-arc -Iruntime tools/mac/bc_check.mm runtime/bc_astc.cpp
// -framework Metal -framework Foundation -o out/mac2/bc_check; run: out/mac2/bc_check <folder>
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <map>
#include "bc_astc.h"
int main(int argc, char** argv) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> q = [dev newCommandQueue];
        id<MTLLibrary> lib = [dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nkernel void k(texture2d<float> t [[texture(0)]], device uchar4* o [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {"
                                                         " o[p.y * t.get_width() + p.x] = uchar4(round(t.read(p) * 255.0)); }" options:nil error:nil];
        id<MTLComputePipelineState> pipe = [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"k"] error:nil];
        auto read = [&](MTLPixelFormat f, int w, int h, const void* d, int bytes) {
            MTLTextureDescriptor* td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:w height:h mipmapped:NO];
            td.storageMode = MTLStorageModeShared;
            id<MTLTexture> t = [dev newTextureWithDescriptor:td];
            [t replaceRegion:MTLRegionMake2D(0, 0, w, h) mipmapLevel:0 withBytes:d bytesPerRow:(w + 3) / 4 * bytes];
            id<MTLBuffer> b = [dev newBufferWithLength:4 * w * h options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> cb = [q commandBuffer];
            id<MTLComputeCommandEncoder> e = [cb computeCommandEncoder];
            [e setComputePipelineState:pipe], [e setTexture:t atIndex:0], [e setBuffer:b offset:0 atIndex:0];
            [e dispatchThreads:MTLSizeMake(w, h, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];
            [e endEncoding], [cb commit], [cb waitUntilCompleted];
            return b;
        };
        struct Sum { int n = 0; double px = 0, se[4] = {}, ms = 0, worst = 99; int mx[4] = {}; NSString* bad = @""; };
        std::map<unsigned, Sum> sums;
        for (NSString* f in [NSFileManager.defaultManager contentsOfDirectoryAtPath:@(argv[1]) error:nil]) {
            int id_, w, h; unsigned fmt;
            if (std::sscanf(f.UTF8String, "%d_%u_%dx%d", &id_, &fmt, &w, &h) != 4) continue;
            NSData* d = [NSData dataWithContentsOfFile:[@(argv[1]) stringByAppendingPathComponent:f]];
            const auto t0 = std::chrono::steady_clock::now();
            const std::vector<uint8_t> a = guest::bc_to_astc4x4(fmt, w, h, d.bytes, d.length);
            const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
            if (a.empty()) { std::printf("%s: not converted\n", f.UTF8String); continue; }
            const uint8_t* x = (const uint8_t*)read(fmt <= 0x83F1 ? MTLPixelFormatBC1_RGBA : fmt == 0x83F2 ? MTLPixelFormatBC2_RGBA : MTLPixelFormatBC3_RGBA, w, h, d.bytes, fmt <= 0x83F1 ? 8 : 16).contents;
            const uint8_t* y = (const uint8_t*)read(MTLPixelFormatASTC_4x4_LDR, w, h, a.data(), 16).contents;
            Sum& s = sums[fmt];
            double se = 0;
            for (int i = 0; i < w * h; ++i)
                for (int c = 0; c < 4; ++c) {
                    if (fmt == 0x83F0 && c == 3) continue;                    // (the RGB format has no alpha)
                    if (fmt == 0x83F1 && c < 3 && !x[4 * i + 3]) continue;    // (a clear texel's colour)
                    const int e = std::abs(x[4 * i + c] - y[4 * i + c]);
                    s.se[c] += e * e, se += e * e, s.mx[c] = std::max(s.mx[c], e);
                }
            const double psnr = se ? 10 * std::log10(255.0 * 255.0 * 4 * w * h / se) : 99;
            if (psnr < s.worst) s.worst = psnr, s.bad = f;
            ++s.n, s.px += w * h, s.ms += ms;
        }
        for (auto& [fmt, s] : sums) {
            std::printf("%04x: %d textures, %.1f Mpx, %.0f Mpx/s; PSNR", fmt, s.n, s.px / 1e6, s.px / 1e3 / s.ms);
            for (int c = 0; c < 4; ++c) std::printf(" %c %.1f (max %d)", "rgba"[c], s.se[c] ? 10 * std::log10(255 * 255 * s.px / s.se[c]) : 99.0, s.mx[c]);
            std::printf("; worst texture %.1f dB %s\n", s.worst, s.bad.UTF8String);
        }
    }
}
