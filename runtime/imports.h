// Host implementations of the library's ~330 imports (libc, libm, pthread, GLES2/EGL, Android NDK,
// OpenSL ES, app hooks). Each import is either implemented or bound to a stub that logs the name
// and aborts. imports_init() fails if any import is in neither list.
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <utility>
#include <vector>

#include "cpu_state.h"
#include "elf_loader.h"
#include "guest_memory.h"

namespace guest {

bool imports_init(GuestMemory& mem, const LoadedImage& img, std::string* err);

// Call guest code from host code (qsort comparators, atexit handlers, thread entry points).
// Word arguments per AAPCS (beyond four on the guest stack); returns r0. Registers are restored afterwards.
uint32_t guest_invoke(CPUState* c, uint32_t fn, std::initializer_list<uint32_t> args);
// Optional filter for the guest's usleep: (caller return address, requested us) -> us to sleep (runtime/overrides.cpp)
extern uint32_t (*g_usleep_filter)(uint32_t lr, uint32_t us);

// Inventory for tests and reports.
struct ImportInfo {
    const char* name;
    bool implemented;
};
size_t imports_count();  // the library's code imports (host functions registered later are not counted)
ImportInfo import_info(size_t index);
uint32_t imports_errno_addr();
uint32_t imports_sF_addr();
// Log every import call (name, r0-r3, result) to f; nullptr turns tracing off.
void imports_set_trace(FILE* f);
uint64_t imports_call_count();
void guest_heap_stats(uint64_t* bytes, uint64_t* blocks);  // guest malloc heap in use
const char* imports_last_name();  // last import called on this host thread (for crash reports)
// Name of the calling host thread (guest threads name themselves through Java setThreadName)
void set_thread_label(const std::string& name);
const char* thread_label();
// Guest threads: platform hooks called on the thread itself at start/exit (e.g. to keep an OS handle for
// the hang watchdog), and a snapshot of running threads {pthread id, label}.
void set_thread_hooks(void (*on_start)(uint32_t id), void (*on_exit)(uint32_t id));
std::vector<std::pair<uint32_t, std::string>> guest_threads_snapshot();
CPUState* thread_cpu_if_any();  // the calling host thread's guest CPU state, or nullptr; allocates nothing (freeze reports)
uint64_t guest_invoke_count();  // host -> guest callbacks so far (qsort, pthread_once, atexit)
// Placeholder behaviour hit so far (see stub_hit in imports_internal.h), most hits first.
std::vector<std::pair<std::string, uint64_t>> stub_report();

}  // namespace guest
