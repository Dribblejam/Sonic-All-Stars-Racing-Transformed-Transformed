// Desktop text rasterizer for the game's Java text renderer (android/android.h: TextRasterizer).
// Android draws with its default sans-serif typeface; on Windows we use Arial (inferred stand-in, the
// Java source is not available) with greyscale antialiasing, and report the line box: advance width x
// (ascent + descent).
#include <algorithm>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "android/android.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

namespace {

std::mutex g_mu;

std::wstring widen(const std::string& s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), w.data(), n);
    return w;
}

bool rasterize(const std::string& utf8, float size_px, int* out_w, int* out_h, std::vector<uint8_t>* mask) {
    std::lock_guard<std::mutex> lk(g_mu);
    std::wstring text = widen(utf8);
    HDC dc = CreateCompatibleDC(nullptr);
    if (!dc) return false;
    // negative height = character height in pixels, like Paint.setTextSize
    HFONT font = CreateFontW(-(int)(size_px + 0.5f), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                             OUT_TT_PRECIS, CLIP_DEFAULT_PRECIS, ANTIALIASED_QUALITY, VARIABLE_PITCH | FF_SWISS, L"Arial");
    HGDIOBJ old_font = SelectObject(dc, font);
    TEXTMETRICW tm{};
    GetTextMetricsW(dc, &tm);
    SIZE ext{};
    GetTextExtentPoint32W(dc, text.c_str(), (int)text.size(), &ext);
    int w = ext.cx, h = tm.tmAscent + tm.tmDescent;
    bool ok = false;
    if (w > 0 && h > 0) {
        BITMAPINFO bi{};
        bi.bmiHeader.biSize = sizeof(bi.bmiHeader);
        bi.bmiHeader.biWidth = w;
        bi.bmiHeader.biHeight = -h;  // top-down
        bi.bmiHeader.biPlanes = 1;
        bi.bmiHeader.biBitCount = 32;
        bi.bmiHeader.biCompression = BI_RGB;
        void* bits = nullptr;
        HBITMAP bmp = CreateDIBSection(dc, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (bmp) {
            HGDIOBJ old_bmp = SelectObject(dc, bmp);
            std::memset(bits, 0, (size_t)w * h * 4);
            SetBkMode(dc, TRANSPARENT);
            SetTextColor(dc, RGB(255, 255, 255));
            TextOutW(dc, 0, 0, text.c_str(), (int)text.size());
            GdiFlush();
            mask->resize((size_t)w * h);
            const uint8_t* p = (const uint8_t*)bits;
            for (size_t i = 0; i < (size_t)w * h; ++i)  // white on black: any channel is the coverage
                (*mask)[i] = std::max(p[4 * i], std::max(p[4 * i + 1], p[4 * i + 2]));
            SelectObject(dc, old_bmp);
            DeleteObject(bmp);
            ok = true;
        }
    } else {
        mask->clear();
        ok = true;  // empty string: zero-size text
    }
    SelectObject(dc, old_font);
    DeleteObject(font);
    DeleteDC(dc);
    *out_w = ok ? w : 0;
    *out_h = ok ? h : 0;
    return ok;
}

}  // namespace

void install_text_rasterizer() { guest::android::set_text_rasterizer(rasterize); }
#else
void install_text_rasterizer() {}
#endif
