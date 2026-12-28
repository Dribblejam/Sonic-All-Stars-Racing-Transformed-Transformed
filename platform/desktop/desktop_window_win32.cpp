// Win32 window, ANGLE loading and input for the desktop front end.
//
// Input is presented to the game as an Android device would deliver it:
//   mouse (left button)     -> touchscreen pointer 0 (AMotionEvent, source TOUCHSCREEN)
//   keyboard, XInput pads   -> one Android gamepad: AKeyEvent keycodes + joystick AMotionEvent axes
//   left stick X            -> also tilts a virtual accelerometer (for the tilt-steering option)
// The game supports Android gamepads natively (SlGamepad_Platform, SlInputHelperJNI).
//
// Keyboard layout:
//   arrows / A D            left stick X (steer), arrows up/down = left stick Y, plus D-pad key events
//   W                       right trigger        S        left trigger
//   Z, Space                BUTTON_A             X        BUTTON_B
//   C                       BUTTON_X             V        BUTTON_Y
//   Q                       L1                   E        R1
//   Enter                   START                Tab      SELECT
//   Esc, Backspace          BACK (Android back key)
//   F9                      host: cycle anisotropic filtering 1x/2x/4x/8x/16x
//   F10                     host: cycle SSAO on / off / AO term only
#include "desktop_window.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <mutex>
#include <set>

#include "android/android.h"

namespace {

HWND g_hwnd = nullptr;
HMODULE g_egl = nullptr, g_gles = nullptr;
bool g_closed = false;
void* (*g_egl_get_proc)(const char*) = nullptr;
bool g_mouse_down = false;

// ---- Android keycodes / axes ----
enum {
    kKeyBack = 4, kDpadUp = 19, kDpadDown = 20, kDpadLeft = 21, kDpadRight = 22, kButtonA = 96, kButtonB = 97,
    kButtonX = 99, kButtonY = 100, kButtonL1 = 102, kButtonR1 = 103, kButtonStart = 108, kButtonSelect = 109,
};
enum { kAxisX = 0, kAxisY = 1, kAxisZ = 11, kAxisRZ = 14, kAxisLTrigger = 17, kAxisRTrigger = 18 };

int keycode_for_vk(WPARAM vk) {
    switch (vk) {
    case VK_UP: return kDpadUp;
    case VK_DOWN: return kDpadDown;
    case VK_LEFT: return kDpadLeft;
    case VK_RIGHT: return kDpadRight;
    case 'Z': case VK_SPACE: return kButtonA;
    case 'X': return kButtonB;
    case 'C': return kButtonX;
    case 'V': return kButtonY;
    case 'Q': return kButtonL1;
    case 'E': return kButtonR1;
    case VK_RETURN: return kButtonStart;
    case VK_TAB: return kButtonSelect;
    case VK_ESCAPE: case VK_BACK: return kKeyBack;
    }
    return 0;
}

// Combined gamepad state from keyboard and XInput
struct PadState {
    float axes[48] = {};
    std::set<int> keys;  // Android keycodes held
};
PadState g_kbd, g_xpad, g_sent;
std::set<WPARAM> g_vk_held;
std::set<WPARAM> g_unmapped_logged;

void kbd_axes() {
    auto held = [](WPARAM a, WPARAM b) { return g_vk_held.count(a) || g_vk_held.count(b); };
    for (float& a : g_kbd.axes) a = 0;
    g_kbd.axes[kAxisX] = (held(VK_RIGHT, 'D') ? 1.0f : 0.0f) - (held(VK_LEFT, 'A') ? 1.0f : 0.0f);
    g_kbd.axes[kAxisY] = (held(VK_DOWN, 0) ? 1.0f : 0.0f) - (held(VK_UP, 0) ? 1.0f : 0.0f);
    g_kbd.axes[kAxisRTrigger] = held('W', 0) ? 1.0f : 0.0f;
    g_kbd.axes[kAxisLTrigger] = held('S', 0) ? 1.0f : 0.0f;
}

// Send whatever changed since the last call: key transitions and one joystick event for the axes.
void flush_pad() {
    PadState now;
    for (int i = 0; i < 48; ++i) {
        float k = g_kbd.axes[i], x = g_xpad.axes[i];
        now.axes[i] = std::fabs(k) >= std::fabs(x) ? k : x;
    }
    now.keys = g_kbd.keys;
    now.keys.insert(g_xpad.keys.begin(), g_xpad.keys.end());
    for (int k : now.keys)
        if (!g_sent.keys.count(k)) guest::android::push_key(0, k);
    for (int k : g_sent.keys)
        if (!now.keys.count(k)) guest::android::push_key(1, k);
    bool axes_changed = false;
    for (int i = 0; i < 48; ++i) axes_changed |= now.axes[i] != g_sent.axes[i];
    if (axes_changed) {
        guest::android::push_joystick(now.axes);
        // virtual accelerometer: device held in landscape tilted back 45 degrees; the stick rolls it
        const float g = 9.80665f, c45 = 0.70710678f;
        float roll = now.axes[kAxisX] * 0.5f;  // up to 30 degrees
        guest::android::set_accelerometer(g * c45 * std::cos(roll), g * std::sin(roll), g * c45 * std::cos(roll));
    }
    g_sent = now;
}

// ---- XInput (loaded at run time; no controller or no DLL is fine) ----
struct XInputGamepad {
    WORD buttons;
    BYTE lt, rt;
    SHORT lx, ly, rx, ry;
};
struct XInputState {
    DWORD packet;
    XInputGamepad pad;
};
DWORD(WINAPI* g_xinput_get_state)(DWORD, XInputState*) = nullptr;

float stick(SHORT v) {
    float f = v / 32767.0f;
    const float dead = 0.24f;  // XInput's recommended left-stick deadzone (7849/32767)
    if (std::fabs(f) < dead) return 0;
    f = (std::fabs(f) - dead) / (1 - dead) * (f < 0 ? -1.0f : 1.0f);
    return std::max(-1.0f, std::min(1.0f, f));
}

void poll_xinput() {
    if (!g_xinput_get_state) return;
    // XInputGetState on an empty slot is slow (device enumeration); while nothing is connected, look
    // again only once a second so the window thread stays responsive (ANGLE's present needs it).
    static ULONGLONG next_probe = 0;
    static bool connected = false;
    if (!connected && GetTickCount64() < next_probe) return;
    XInputState st{};
    PadState p;
    connected = g_xinput_get_state(0, &st) == 0;
    if (!connected) next_probe = GetTickCount64() + 1000;
    if (connected) {
        const XInputGamepad& x = st.pad;
        p.axes[kAxisX] = stick(x.lx);
        p.axes[kAxisY] = -stick(x.ly);  // Android: down is positive
        p.axes[kAxisZ] = stick(x.rx);
        p.axes[kAxisRZ] = -stick(x.ry);
        p.axes[kAxisLTrigger] = x.lt / 255.0f;
        p.axes[kAxisRTrigger] = x.rt / 255.0f;
        const struct { WORD bit; int key; } map[] = {
            {0x0001, kDpadUp}, {0x0002, kDpadDown}, {0x0004, kDpadLeft}, {0x0008, kDpadRight},
            {0x0010, kButtonStart}, {0x0020, kKeyBack}, {0x0100, kButtonL1}, {0x0200, kButtonR1},
            {0x1000, kButtonA}, {0x2000, kButtonB}, {0x4000, kButtonX}, {0x8000, kButtonY},
        };
        for (auto& m : map)
            if (x.buttons & m.bit) p.keys.insert(m.key);
    }
    g_xpad = p;
}

LRESULT CALLBACK wnd_proc(HWND h, UINT msg, WPARAM w, LPARAM l) {
    switch (msg) {
    case WM_CLOSE:
        g_closed = true;
        return 0;
    case WM_ERASEBKGND:
        return 1;  // the game paints everything
    case WM_LBUTTONDOWN:
        SetCapture(h);
        g_mouse_down = true;
        guest::android::push_touch(0, 0, (float)(short)LOWORD(l), (float)(short)HIWORD(l));
        return 0;
    case WM_MOUSEMOVE:
        if (g_mouse_down) guest::android::push_touch(2, 0, (float)(short)LOWORD(l), (float)(short)HIWORD(l));
        return 0;
    case WM_LBUTTONUP:
        if (g_mouse_down) {
            g_mouse_down = false;
            ReleaseCapture();
            guest::android::push_touch(1, 0, (float)(short)LOWORD(l), (float)(short)HIWORD(l));
        }
        return 0;
    case WM_KEYDOWN:
    case WM_SYSKEYDOWN:
    case WM_KEYUP:
    case WM_SYSKEYUP: {
        bool down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;
        if (down && (l & (1 << 30))) return 0;  // auto-repeat
        if (w == VK_F9) {  // host option: cycle anisotropic filtering 1x -> 2x -> 4x -> 8x -> 16x
            if (down) {
                int a = guest::gl_aniso();
                guest::gl_set_aniso(a >= 16 ? 1 : a < 2 ? 2 : a * 2);
            }
            return 0;
        }
        if (w == VK_F10) {  // host option: cycle SSAO on -> off -> AO term only (WM_SYSKEYDOWN: F10 is a system key)
            if (down) {
                int m = guest::gl_ssao();
                guest::gl_set_ssao(m == 1 ? 0 : m == 0 ? 2 : 1);
            }
            return 0;
        }
        if (down) g_vk_held.insert(w);
        else g_vk_held.erase(w);
        int key = keycode_for_vk(w);
        bool axis_key = w == 'A' || w == 'D' || w == 'W' || w == 'S';
        if (key) {
            if (down) g_kbd.keys.insert(key);
            else g_kbd.keys.erase(key);
        } else if (!axis_key && down && g_unmapped_logged.insert(w).second) {
            std::fprintf(stderr, "[input] unmapped key: VK 0x%02x\n", (unsigned)w);
        }
        kbd_axes();
        flush_pad();
        return msg == WM_SYSKEYDOWN || msg == WM_SYSKEYUP ? DefWindowProcW(h, msg, w, l) : 0;
    }
    case WM_KILLFOCUS:  // release everything held when the window loses focus
        g_vk_held.clear();
        g_kbd = PadState{};
        flush_pad();
        return 0;
    }
    return DefWindowProcW(h, msg, w, l);
}

void* get_proc(const char* name) {
    void* p = g_egl ? (void*)GetProcAddress(g_egl, name) : nullptr;
    if (!p && g_gles) p = (void*)GetProcAddress(g_gles, name);
    if (!p && g_egl_get_proc) p = g_egl_get_proc(name);
    return p;
}

std::wstring exe_dir() {
    wchar_t buf[MAX_PATH];
    DWORD n = GetModuleFileNameW(nullptr, buf, MAX_PATH);
    std::wstring s(buf, n);
    return s.substr(0, s.find_last_of(L"\\/") + 1);
}

}  // namespace

bool desktop_window_create(int* pw, int* ph, const std::string& title, guest::GlPlatform* platform, std::string* err) {
    int w = *pw, h = *ph;
    std::wstring dir = exe_dir();
    // libGLESv2 first: libEGL resolves its backend from it
    g_gles = LoadLibraryW((dir + L"libGLESv2.dll").c_str());
    g_egl = LoadLibraryW((dir + L"libEGL.dll").c_str());
    if (!g_egl || !g_gles) {
        *err = "cannot load libEGL.dll / libGLESv2.dll next to the executable (tools/build.sh copies ANGLE there)";
        return false;
    }
    g_egl_get_proc = (void* (*)(const char*))GetProcAddress(g_egl, "eglGetProcAddress");
    if (HMODULE xi = LoadLibraryW(L"xinput1_4.dll"))
        g_xinput_get_state = (DWORD(WINAPI*)(DWORD, XInputState*))GetProcAddress(xi, "XInputGetState");

    HINSTANCE inst = GetModuleHandleW(nullptr);
    WNDCLASSW wc{};
    wc.lpfnWndProc = wnd_proc;
    wc.hInstance = inst;
    wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
    wc.lpszClassName = L"SAARTWindow";
    RegisterClassW(&wc);
    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    RECT r{0, 0, w, h};
    AdjustWindowRect(&r, style, FALSE);
    std::wstring wtitle(title.begin(), title.end());
    g_hwnd = CreateWindowExW(0, wc.lpszClassName, wtitle.c_str(), style, CW_USEDEFAULT, CW_USEDEFAULT,
                             r.right - r.left, r.bottom - r.top, nullptr, nullptr, inst, nullptr);
    if (!g_hwnd) {
        *err = "CreateWindowEx failed";
        return false;
    }
    ShowWindow(g_hwnd, SW_SHOW);
    RECT client{};
    GetClientRect(g_hwnd, &client);
    *pw = client.right - client.left;
    *ph = client.bottom - client.top;
    platform->get_proc = get_proc;
    platform->native_display = nullptr;  // EGL_DEFAULT_DISPLAY
    platform->native_window = (void*)g_hwnd;
    // initial accelerometer: neutral landscape pose
    guest::android::set_accelerometer(9.80665f * 0.70710678f, 0.0f, 9.80665f * 0.70710678f);
    return true;
}

void desktop_window_post_key(int vk, bool down) {
    PostMessageW(g_hwnd, down ? WM_KEYDOWN : WM_KEYUP, (WPARAM)vk, down ? 1 : (LPARAM)0xC0000001);
}
void desktop_window_post_click(int x, int y, bool down) {
    PostMessageW(g_hwnd, down ? WM_LBUTTONDOWN : WM_LBUTTONUP, down ? MK_LBUTTON : 0, MAKELPARAM(x, y));
}
void desktop_window_post_move(int x, int y) { PostMessageW(g_hwnd, WM_MOUSEMOVE, MK_LBUTTON, MAKELPARAM(x, y)); }

bool desktop_window_pump() {
    MSG m;
    while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) {
        TranslateMessage(&m);
        DispatchMessageW(&m);
    }
    poll_xinput();
    flush_pad();
    return !g_closed;
}

#else
bool desktop_window_create(int*, int*, const std::string&, guest::GlPlatform*, std::string* err) {
    *err = "desktop window: only Windows is implemented";
    return false;
}
bool desktop_window_pump() { return true; }
void desktop_window_post_key(int, bool) {}
void desktop_window_post_click(int, int, bool) {}
void desktop_window_post_move(int, int) {}
#endif
