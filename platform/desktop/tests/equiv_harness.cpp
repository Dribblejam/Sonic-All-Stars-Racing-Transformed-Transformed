// Host side of the lifter equivalence test (tools/equiv.py). Built as a DLL together with the
// whole lifted library. Loads the library with the runtime loader (M3), maps the test scratch and
// stack regions, and runs lifted code with host faults, guest traps and bad returns turned into a
// failed call instead of killing the test process.
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "cpu_state.h"
#include "elf_loader.h"
#include "guest_layout.h"
#include "guest_memory.h"
#include "fast_math.h"

// the runtime's log (imports_internal.h): guest_memory.cpp reports through it since the loader gained logging
namespace guest {
void host_log(const std::string& s) { std::fputs(s.c_str(), stderr); }
}  // namespace guest
#include "lifted_rt.h"

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C" __attribute__((visibility("default")))
#endif

extern "C" {
extern void (*guest_fatal_hook)(const char* msg);
}

static guest::GuestMemory* g_mem = nullptr;
static char g_last_error[512];

static void on_fatal(const char* msg) {
    std::snprintf(g_last_error, sizeof g_last_error, "%s", msg);
#if defined(_WIN32)
    RaiseException(0xE0474553u /* 'GES' */, EXCEPTION_NONCONTINUABLE, 0, nullptr);
#endif
}

EXPORT int h_init(const char* so_path, char* err, int errlen) {
    fast_math_install();  // the hand-written replacements are what gets compared with the original (runtime/fast_math.cpp)
    std::string e;
    std::ifstream in(so_path, std::ios::binary);
    if (!in) {
        std::snprintf(err, errlen, "cannot open %s", so_path);
        return 0;
    }
    std::vector<uint8_t> file((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    g_mem = new guest::GuestMemory();
    guest::LoadedImage img;
    if (!g_mem->init(&e) || !guest::load_elf_image(*g_mem, file, {guest::kImageBase, true}, &img, &e)) {
        std::snprintf(err, errlen, "%s", e.c_str());
        return 0;
    }
    guest_fatal_hook = on_fatal;
    return 1;
}

EXPORT int h_map(uint32_t start, uint32_t size) {
    std::string e;
    return g_mem->map(start, size, "test", &e) ? 1 : 0;
}

EXPORT uint8_t* h_mem() { return g_guest_mem; }
EXPORT const char* h_last_error() { return g_last_error; }

// 0 = returned; 0xE0474553 = guest trap / bad return (see h_last_error); other = host exception code
EXPORT uint32_t h_call(uint32_t addr, CPUState* s) {
    g_last_error[0] = 0;
#if defined(_WIN32)
    __try {
        guest_call(s, addr);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return GetExceptionCode();
    }
#else
    guest_call(s, addr);
#endif
    return 0;
}
