// Desktop crash reporting.
//
// A host access violation (or other fatal exception) and the runtime's fatal guest traps (bad branch,
// unimplemented import, guest abort()) produce a report on stderr and in <run_dir>/crash_<time>.txt:
// reason, guest thread name, last import on the thread, and a backtrace. Each frame is resolved with
// DbgHelp: lifted functions are named fn_<guest address>, and their line numbers are guest addresses (the
// lifter emits `#line <addr> "guest"` per ARM instruction), so a frame gives the guest function and the exact
// guest instruction; names come from analysis/ASN_functions.csv. The same machinery reports other threads for
// the hang watchdog (write_thread_backtrace).
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <map>
#include <mutex>
#include <sstream>
#include <string>

#include "host_config.h"
#include "imports.h"
#include "lifted_rt.h"

extern "C" void (*guest_fatal_hook)(const char* msg);

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <dbghelp.h>
#include <psapi.h>

namespace {

constexpr uint32_t kImageBase = 0x10000;  // guest address = ELF vaddr + kImageBase
std::recursive_mutex g_mu;                // DbgHelp is single-threaded
bool g_sym_ready = false;
std::map<uint32_t, std::pair<uint32_t, std::string>> g_guest_fns;  // guest addr -> (size, demangled name)

void load_symbols() {
    if (g_sym_ready) return;
    g_sym_ready = true;
    SymSetOptions(SYMOPT_LOAD_LINES | SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS);
    SymInitialize(GetCurrentProcess(), nullptr, TRUE);
    std::ifstream in("analysis/ASN_functions.csv");
    std::string line;
    std::getline(in, line);  // header: addr,mode,size,mangled,demangled
    while (std::getline(in, line)) {
        std::stringstream ss(line);
        std::string addr, mode, size, mangled, demangled;
        std::getline(ss, addr, ',');
        std::getline(ss, mode, ',');
        std::getline(ss, size, ',');
        std::getline(ss, mangled, ',');
        std::getline(ss, demangled);  // may contain commas
        if (!demangled.empty() && demangled.front() == '"') demangled = demangled.substr(1, demangled.size() - 2);
        uint32_t a = (uint32_t)std::strtoul(addr.c_str(), nullptr, 16) + kImageBase;
        g_guest_fns.emplace(a, std::make_pair((uint32_t)std::strtoul(size.c_str(), nullptr, 10),
                                              demangled.empty() ? mangled : demangled));
    }
}

std::string guest_name(uint32_t addr) {
    auto it = g_guest_fns.upper_bound(addr);
    if (it == g_guest_fns.begin()) return "?";
    --it;
    if (addr >= it->first + std::max<uint32_t>(it->second.first, 4)) return "?";
    char off[24];
    std::snprintf(off, sizeof off, "+0x%x", addr - it->first);
    return it->second.second + off;
}

// One frame: "host symbol  [guest 0xADDR name+off]"
std::string describe_pc(DWORD64 pc, bool return_address) {
    DWORD64 lookup = return_address ? pc - 1 : pc;
    char buf[sizeof(SYMBOL_INFO) + 512] = {};
    SYMBOL_INFO* sym = (SYMBOL_INFO*)buf;
    sym->SizeOfStruct = sizeof(SYMBOL_INFO);
    sym->MaxNameLen = 511;
    DWORD64 disp = 0;
    std::string out;
    char tmp[600];
    if (SymFromAddr(GetCurrentProcess(), lookup, &disp, sym)) {
        std::snprintf(tmp, sizeof tmp, "%s+0x%llx", sym->Name, (unsigned long long)disp);
        out = tmp;
    } else {
        std::snprintf(tmp, sizeof tmp, "%p", (void*)pc);
        out = tmp;
    }
    IMAGEHLP_LINE64 line{};
    line.SizeOfStruct = sizeof line;
    DWORD ldisp = 0;
    bool have_line = SymGetLineFromAddr64(GetCurrentProcess(), lookup, &ldisp, &line);
    std::string file = have_line && line.FileName ? line.FileName : "";
    std::string base = file.substr(file.find_last_of("\\/") == std::string::npos ? 0 : file.find_last_of("\\/") + 1);
    if (base == "guest") {  // lifted code: the line number is the guest address
        uint32_t gpc = (uint32_t)line.LineNumber;
        std::snprintf(tmp, sizeof tmp, "  [guest pc 0x%08x %s]", gpc, guest_name(gpc).c_str());
        out += tmp;
    } else if (std::string(sym->Name).rfind("fn_", 0) == 0) {
        uint32_t ga = (uint32_t)std::strtoul(sym->Name + 3, nullptr, 16);
        std::snprintf(tmp, sizeof tmp, "  [guest fn 0x%08x %s]", ga, guest_name(ga).c_str());
        out += tmp;
    } else if (!base.empty()) {
        std::snprintf(tmp, sizeof tmp, "  (%s:%lu)", base.c_str(), line.LineNumber);
        out += tmp;
    }
    return out;
}

std::string backtrace(HANDLE thread, CONTEXT ctx, int max_frames = 48) {
    STACKFRAME64 sf{};
    sf.AddrPC.Offset = ctx.Rip;
    sf.AddrPC.Mode = AddrModeFlat;
    sf.AddrFrame.Offset = ctx.Rbp;
    sf.AddrFrame.Mode = AddrModeFlat;
    sf.AddrStack.Offset = ctx.Rsp;
    sf.AddrStack.Mode = AddrModeFlat;
    std::string out;
    for (int i = 0; i < max_frames; ++i) {
        if (!StackWalk64(IMAGE_FILE_MACHINE_AMD64, GetCurrentProcess(), thread, &sf, &ctx, nullptr,
                         SymFunctionTableAccess64, SymGetModuleBase64, nullptr) ||
            sf.AddrPC.Offset == 0)
            break;
        char head[16];
        std::snprintf(head, sizeof head, "  #%02d ", i);
        out += head + describe_pc(sf.AddrPC.Offset, i > 0) + "\n";
    }
    return out;
}

void emit_report(const std::string& text) {
    std::fputs(text.c_str(), stderr);
    std::fflush(stderr);
    char name[64];
    std::time_t t = std::time(nullptr);
    std::strftime(name, sizeof name, "/crash_%Y%m%d_%H%M%S.txt", std::localtime(&t));
    std::string path = guest::host_config().run_dir + name;
    if (FILE* f = std::fopen(path.c_str(), "w")) {
        std::fputs(text.c_str(), f);
        std::fclose(f);
        std::fprintf(stderr, "*** crash report written to %s\n", path.c_str());
    }
}

std::string header(const std::string& reason) {
    std::string s = "\n*** " + reason + "\n";
    s += std::string("    thread: ") + guest::thread_label() + ", last import: " + guest::imports_last_name() + "\n";
    return s;
}

LONG CALLBACK on_exception(EXCEPTION_POINTERS* info) {
    const EXCEPTION_RECORD* r = info->ExceptionRecord;
    DWORD code = r->ExceptionCode;
    bool fatal = code == EXCEPTION_ACCESS_VIOLATION || code == EXCEPTION_ILLEGAL_INSTRUCTION ||
                 code == EXCEPTION_INT_DIVIDE_BY_ZERO || code == EXCEPTION_STACK_OVERFLOW ||
                 code == EXCEPTION_PRIV_INSTRUCTION || code == EXCEPTION_IN_PAGE_ERROR;
    if (!fatal) return EXCEPTION_CONTINUE_SEARCH;
    std::lock_guard<std::recursive_mutex> lk(g_mu);
    load_symbols();
    char reason[200];
    if (code == EXCEPTION_ACCESS_VIOLATION && r->NumberParameters >= 2) {
        uintptr_t addr = (uintptr_t)r->ExceptionInformation[1], base = (uintptr_t)g_guest_mem;
        const char* kind = r->ExceptionInformation[0] == 1 ? "write" : r->ExceptionInformation[0] == 8 ? "execute" : "read";
        if (base && addr >= base && addr - base < (1ull << 32))
            std::snprintf(reason, sizeof reason, "guest memory fault: %s of unmapped guest address 0x%08x", kind,
                          (unsigned)(addr - base));
        else
            std::snprintf(reason, sizeof reason, "host access violation: %s of %p", kind, (void*)addr);
    } else {
        std::snprintf(reason, sizeof reason, "host exception 0x%08lx", (unsigned long)code);
    }
    emit_report(header(reason) + "    backtrace:\n" + backtrace(GetCurrentThread(), *info->ContextRecord));
    std::_Exit(3);
}

void on_guest_fatal(const char* msg) {  // runtime fatal path (guest_trap / import_fatal); registers follow
    std::lock_guard<std::recursive_mutex> lk(g_mu);
    load_symbols();
    CONTEXT ctx{};
    RtlCaptureContext(&ctx);
    emit_report(header(msg) + "    backtrace:\n" + backtrace(GetCurrentThread(), ctx));
}

}  // namespace

void install_crash_handler() {
    AddVectoredExceptionHandler(1, on_exception);
    guest_fatal_hook = on_guest_fatal;
}

// Backtrace of another (suspended) thread, for the hang watchdog.
std::string write_thread_backtrace(void* thread_handle) {
    std::lock_guard<std::recursive_mutex> lk(g_mu);
    load_symbols();
    HANDLE h = (HANDLE)thread_handle;
    if (SuspendThread(h) == (DWORD)-1) return "  (cannot suspend)\n";
    CONTEXT ctx{};
    ctx.ContextFlags = CONTEXT_FULL;
    std::string out = GetThreadContext(h, &ctx) ? backtrace(h, ctx, 24) : "  (no context)\n";
    ResumeThread(h);
    return out;
}
// ---- guest thread handles (hang reports) ----
namespace {
std::mutex g_threads_mu;
std::map<uint32_t, HANDLE> g_thread_handles;  // guest pthread id -> duplicated OS handle

void on_guest_thread_start(uint32_t id) {
    HANDLE h = nullptr;
    DuplicateHandle(GetCurrentProcess(), GetCurrentThread(), GetCurrentProcess(), &h, 0, FALSE, DUPLICATE_SAME_ACCESS);
    std::lock_guard<std::mutex> lk(g_threads_mu);
    g_thread_handles[id] = h;
}
void on_guest_thread_exit(uint32_t id) {
    std::lock_guard<std::mutex> lk(g_threads_mu);
    auto it = g_thread_handles.find(id);
    if (it != g_thread_handles.end()) {
        CloseHandle(it->second);
        g_thread_handles.erase(it);
    }
}
}  // namespace

void install_thread_tracking() { guest::set_thread_hooks(on_guest_thread_start, on_guest_thread_exit); }

// Backtraces of all running guest threads (each suspended briefly), for the hang watchdog.
std::string guest_threads_report() {
    std::string out;
    for (auto& t : guest::guest_threads_snapshot()) {
        HANDLE h = nullptr;
        {
            std::lock_guard<std::mutex> lk(g_threads_mu);
            auto it = g_thread_handles.find(t.first);
            if (it != g_thread_handles.end()) h = it->second;
        }
        out += "  thread " + t.second + ":\n";
        out += h ? write_thread_backtrace(h) : "    (no handle)\n";
    }
    return out;
}

uint64_t host_private_bytes() {
    PROCESS_MEMORY_COUNTERS_EX pmc{};
    pmc.cb = sizeof pmc;
    return GetProcessMemoryInfo(GetCurrentProcess(), (PROCESS_MEMORY_COUNTERS*)&pmc, sizeof pmc) ? pmc.PrivateUsage : 0;
}
#else
void install_crash_handler() {}
std::string write_thread_backtrace(void*) { return "  (not supported)\n"; }
void install_thread_tracking() {}
std::string guest_threads_report() { return "  (not supported)\n"; }
uint64_t host_private_bytes() { return 0; }
#endif
