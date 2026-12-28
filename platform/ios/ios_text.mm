// iOS text rasterizer for the game's Java text renderer (android/android.h: TextRasterizer), the CoreText
// counterpart of platform/desktop/text_win32.cpp: one line of UTF-8 text in Helvetica (stand-in for Android's
// sans-serif, as Arial is on Windows), greyscale coverage, box = advance width x (ascent + descent).
#import <CoreGraphics/CoreGraphics.h>
#import <CoreText/CoreText.h>
#import <Foundation/Foundation.h>

#include <cmath>
#include <mutex>

#include "android/android.h"
#include "ios_platform.h"

namespace {

std::mutex g_mu;

bool rasterize(const std::string& utf8, float size_px, int* out_w, int* out_h, std::vector<uint8_t>* mask) {
    std::lock_guard<std::mutex> lk(g_mu);
    *out_w = *out_h = 0;
    mask->clear();
    if (utf8.empty()) return true;
    CFStringRef str = CFStringCreateWithBytes(nullptr, (const UInt8*)utf8.data(), (CFIndex)utf8.size(), kCFStringEncodingUTF8, false);
    if (!str) return false;
    CTFontRef font = CTFontCreateWithName(CFSTR("Helvetica"), size_px, nullptr);
    CGColorSpaceRef grey = CGColorSpaceCreateDeviceGray();
    CGFloat white[2] = {1, 1};
    CGColorRef colour = CGColorCreate(grey, white);
    const void* keys[] = {kCTFontAttributeName, kCTForegroundColorAttributeName};
    const void* vals[] = {font, colour};
    CFDictionaryRef attrs = CFDictionaryCreate(nullptr, keys, vals, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFAttributedStringRef astr = CFAttributedStringCreate(nullptr, str, attrs);
    CTLineRef line = CTLineCreateWithAttributedString(astr);
    CGFloat ascent = 0, descent = 0, leading = 0;
    double advance = CTLineGetTypographicBounds(line, &ascent, &descent, &leading);
    int w = (int)std::ceil(advance), h = (int)std::ceil(ascent + descent);
    bool ok = false;
    if (w > 0 && h > 0) {
        mask->assign((size_t)w * h, 0);
        CGContextRef ctx = CGBitmapContextCreate(mask->data(), (size_t)w, (size_t)h, 8, (size_t)w, grey, (CGBitmapInfo)kCGImageAlphaNone);
        if (ctx) {
            CGContextSetShouldAntialias(ctx, true);
            CGContextSetTextPosition(ctx, 0, descent);  // CoreGraphics origin is bottom-left; baseline above the descent
            CTLineDraw(line, ctx);
            CGContextFlush(ctx);
            CGContextRelease(ctx);
            ok = true;  // rows are top-down in memory, as the mask expects
        }
    } else {
        ok = true;
        w = h = 0;
    }
    CFRelease(line);
    CFRelease(astr);
    CFRelease(attrs);
    CGColorRelease(colour);
    CGColorSpaceRelease(grey);
    CFRelease(font);
    CFRelease(str);
    if (ok) {
        *out_w = w;
        *out_h = h;
    }
    return ok;
}

}  // namespace

namespace ios {
void install_text_rasterizer() { guest::android::set_text_rasterizer(rasterize); }
}  // namespace ios
