// A guest process packaged as a DLL for tools/init_check.py. Loaded twice (two file copies, so two
// independent sets of globals): copy A runs lifted code, copy B only provides guest memory and the
// import layer to Unicorn, which runs the original code on B's memory.
#include <cstdio>
#include <cstring>

#include "guest_dispatch_table.h"
#include "guest_process.h"
#include "imports.h"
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

static guest::GuestProcess* g_p = nullptr;
static char g_err[512];
static FILE* g_trace = nullptr;

static void on_fatal(const char* msg) {
    std::snprintf(g_err, sizeof g_err, "%s", msg);
#if defined(_WIN32)
    RaiseException(0xE0474553u, EXCEPTION_NONCONTINUABLE, 0, nullptr);
#endif
}

EXPORT int p_start(const char* so, char* err, int n) {
    g_p = new guest::GuestProcess();
    std::string e;
    if (!g_p->start(so, &e)) {
        std::snprintf(err, n, "%s", e.c_str());
        return 0;
    }
    guest_fatal_hook = on_fatal;
    return 1;
}

EXPORT uint8_t* p_mem() { return g_guest_mem; }
EXPORT const char* p_last_error() { return g_err; }
EXPORT CPUState* p_cpu() { return &g_p->cpu(); }
EXPORT uint64_t p_invoke_count() { return guest::guest_invoke_count(); }

// regions as (start, size) pairs; returns the count
EXPORT int p_regions(uint32_t* out, int max) {
    int k = 0;
    for (const guest::Region& r : g_p->mem().regions()) {
        if (k >= max)
            break;
        out[2 * k] = r.start;
        out[2 * k + 1] = r.size;
        ++k;
    }
    return k;
}

EXPORT int p_constructors(uint32_t* out, int max) {
    auto v = g_p->constructors();
    int k = 0;
    for (uint32_t f : v)
        if (k < max)
            out[k++] = f;
    return k;
}

EXPORT void p_trace(const char* path) {
    if (g_trace)
        std::fclose(g_trace);
    g_trace = path ? std::fopen(path, "w") : nullptr;
    guest::imports_set_trace(g_trace);
}

EXPORT void p_flush() {
    if (g_trace)
        std::fflush(g_trace);
}

// run lifted guest code at target on the process's main thread
EXPORT uint32_t p_call(uint32_t target) {
    g_err[0] = 0;
#if defined(_WIN32)
    __try {
        g_p->call(target);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return GetExceptionCode();
    }
#else
    g_p->call(target);
#endif
    return 0;
}

// run one import on the given register state (used by the Unicorn side)
EXPORT uint32_t p_import(CPUState* st, uint32_t index) {
    g_err[0] = 0;
#if defined(_WIN32)
    __try {
        guest_import_call(st, index);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return GetExceptionCode();
    }
#else
    guest_import_call(st, index);
#endif
    return 0;
}
