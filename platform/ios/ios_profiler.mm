// Sampling profiler for the game's threads (owner, 2026-11-11: "build the profiler" - where the recompiled game spends its
// CPU, to optimise the hot spots instead of guessing). Every 2 ms each named game thread that is running is paused for a
// moment (thread_suspend), its host PC and frame-pointer call stack read (thread_get_state) and resumed.
// - full (the performance log, HostConfig::ssao_timing, DIAGNOSTIC LOGGING): counts per PC go to Documents/logs/profile.txt
//   every 30 s (the session's totals), with the main image's load address and UUID. tools/profile_report.py maps the PCs
//   to lifted functions and their guest addresses through the build's dSYM (the lifted C carries `#line <guest addr>`).
// - always (owner, 2026-11-26, Adder's Lair: "consistent hitching almost every couple seconds"; [hitch] put the worst
//   frames mostly in the game's own code, "rest"): the frame thread reports each frame's end (g_frame_end_hook); the
//   samples inside a racing frame over 25 ms count as "slow", every racing frame's as "all". Per slow frame a [prof] line
//   (the frame thread's busiest functions, and the busiest other thread); every 30 s logs/hitch_profile.txt: per thread, the
//   functions by share of the slow frames' samples next to their share of all frames' (what grows in a hitch).
//   Functions are named on the phone from the app's own symbol table (the lifted ones are fn_<guest address>).
//   The frame thread is sampled while it waits too (its stack then shows what it waits in).
#import <Foundation/Foundation.h>

#include <cxxabi.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/nlist.h>
#include <mach/mach.h>
#include <pthread.h>

#include "host_config.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "gl_bridge.h"
#include "gl_state.h"
#include "imports_internal.h"
#include "ios_platform.h"

namespace {
constexpr int kTickMs = 4;

// the game's busy threads (names from [cpu] thread named; g0034c30c / g007f5e54 = guest threads named by entry point)
bool wanted(const char* n) {
    static const char* kNames[] = {"SlRenderer", "WaterThread", "SlAnimManager", "SlParticleThread", "AudioUpdateThread", "SlFile",
                                   "SeResourceManager", "SlDecompress"};
    if (n[0] == 'g' && std::strlen(n) == 9) return true;  // g + 8 hex digits
    for (const char* k : kNames)
        if (std::strncmp(n, k, std::strlen(k)) == 0) return true;
    return false;
}

std::string image_uuid(const mach_header_64* h) {
    const uint8_t* p = reinterpret_cast<const uint8_t*>(h) + sizeof(mach_header_64);
    for (uint32_t i = 0; i < h->ncmds; ++i) {
        const load_command* lc = reinterpret_cast<const load_command*>(p);
        if (lc->cmd == LC_UUID) {
            const uint8_t* u = reinterpret_cast<const uuid_command*>(lc)->uuid;
            char b[40];
            std::snprintf(b, sizeof b, "%02X%02X%02X%02X-%02X%02X-%02X%02X-%02X%02X-%02X%02X%02X%02X%02X%02X", u[0], u[1], u[2], u[3], u[4],
                          u[5], u[6], u[7], u[8], u[9], u[10], u[11], u[12], u[13], u[14], u[15]);
            return b;
        }
        p += lc->cmdsize;
    }
    return "?";
}

// The main image's function symbols (LC_SYMTAB, mapped with __LINKEDIT), sorted by address
struct Sym {
    uintptr_t addr;
    const char* name;
};
std::vector<Sym> g_syms;
uintptr_t g_text_lo = 0, g_text_hi = 0;

void load_symbols(const mach_header_64* h) {
    const intptr_t slide = _dyld_get_image_vmaddr_slide(0);
    const uint8_t* p = reinterpret_cast<const uint8_t*>(h) + sizeof(mach_header_64);
    const symtab_command* st = nullptr;
    uintptr_t linkedit = 0;
    for (uint32_t i = 0; i < h->ncmds; ++i) {
        const load_command* lc = reinterpret_cast<const load_command*>(p);
        if (lc->cmd == LC_SYMTAB) st = reinterpret_cast<const symtab_command*>(lc);
        if (lc->cmd == LC_SEGMENT_64) {
            const segment_command_64* sg = reinterpret_cast<const segment_command_64*>(lc);
            if (std::strcmp(sg->segname, "__LINKEDIT") == 0) linkedit = (uintptr_t)(sg->vmaddr + slide - sg->fileoff);
            if (std::strcmp(sg->segname, "__TEXT") == 0) g_text_lo = (uintptr_t)(sg->vmaddr + slide), g_text_hi = g_text_lo + sg->vmsize;
        }
        p += lc->cmdsize;
    }
    if (!st || !linkedit) return;
    const nlist_64* nl = reinterpret_cast<const nlist_64*>(linkedit + st->symoff);
    const char* strs = reinterpret_cast<const char*>(linkedit + st->stroff);
    for (uint32_t i = 0; i < st->nsyms; ++i) {
        if ((nl[i].n_type & N_STAB) || (nl[i].n_type & N_TYPE) != N_SECT || !nl[i].n_value) continue;
        g_syms.push_back({(uintptr_t)(nl[i].n_value + slide), strs + nl[i].n_un.n_strx});
    }
    std::sort(g_syms.begin(), g_syms.end(), [](const Sym& a, const Sym& b) { return a.addr < b.addr; });
}

int sym_index(uintptr_t pc) {  // -1: outside the app (system libraries)
    if (pc < g_text_lo || pc >= g_text_hi || g_syms.empty()) return -1;
    auto it = std::upper_bound(g_syms.begin(), g_syms.end(), pc, [](uintptr_t v, const Sym& s) { return v < s.addr; });
    if (it == g_syms.begin()) return -1;
    return (int)(it - g_syms.begin() - 1);
}

std::string sym_name(int k) {
    if (k < 0) return "(system)";
    const char* n = g_syms[(size_t)k].name;
    if (n[0] == '_') ++n;
    int status = 0;
    char* d = abi::__cxa_demangle(n, nullptr, nullptr, &status);
    std::string s = status == 0 && d ? d : n;
    std::free(d);
    if (s.size() > 90) s = s.substr(0, 90) + "...";
    return s;
}

struct Thread {
    thread_act_t port;
    std::string name;
    uintptr_t stack_lo, stack_hi;
    bool frame_thread;
};

constexpr int kDepth = 24;
struct Sample {
    uint64_t t_ns;
    uint16_t thread;  // index into g_names
    uint8_t depth;
    uint8_t waiting;
    uintptr_t pc[kDepth];
};
constexpr size_t kRing = 16384;  // ~5 s at ~12 threads every 4 ms
std::vector<Sample> g_ring(kRing);
uint64_t g_head = 0;  // samples written (profiler thread only)
std::vector<std::string> g_names;

uint64_t now_ns() {
    return (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

// frame ends from the frame thread
struct Mark {
    uint64_t frame, end_ns;
    double ms;
    bool racing;
};
std::mutex g_mark_mu;
std::vector<Mark> g_marks;
std::atomic<thread_act_t> g_frame_port{MACH_PORT_NULL};

// checker (owner, 2026-11-30, Galactic Parade: "getting large hitches", heat fair at 2.6 min; hitch_profile: in a slow frame
// every thread, the profiler's own too, got fewer samples per ms - the process starved?): per slow racing frame, the frame
// thread's CPU time in it, all threads' CPU time, page-ins / faults and the footprint ('[hitchcpu]'). Frame thread CPU ~ wall
// = it ran the whole time (slower cores / clocks); far under wall with others idle = it was not given a core; page-ins = paging.
uint64_t thread_cpu_us(thread_act_t t) {
    thread_basic_info_data_t bi;
    mach_msg_type_number_t n = THREAD_BASIC_INFO_COUNT;
    if (thread_info(t, THREAD_BASIC_INFO, (thread_info_t)&bi, &n) != KERN_SUCCESS) return 0;
    return (uint64_t)bi.user_time.seconds * 1000000 + bi.user_time.microseconds + (uint64_t)bi.system_time.seconds * 1000000 +
           bi.system_time.microseconds;
}
uint64_t task_cpu_us() {  // live threads' CPU time
    task_thread_times_info_data_t ti;
    mach_msg_type_number_t n = TASK_THREAD_TIMES_INFO_COUNT;
    if (task_info(mach_task_self(), TASK_THREAD_TIMES_INFO, (task_info_t)&ti, &n) != KERN_SUCCESS) return 0;
    return (uint64_t)ti.user_time.seconds * 1000000 + ti.user_time.microseconds + (uint64_t)ti.system_time.seconds * 1000000 +
           ti.system_time.microseconds;
}
void hitch_cpu(uint64_t frame, double ms, bool racing, thread_act_t port) {
    static uint64_t prev_thr = 0, prev_task = 0;
    static int64_t prev_pageins = 0, prev_faults = 0;
    static int logged = 0;
    const float rf = guest::host_config().race_fps;
    const bool slow = racing && ms > (rf >= 25.0f ? 1500.0 / rf : 25.0) && ms < 2000.0;
    const uint64_t thr = thread_cpu_us(port);
    const uint64_t task = slow || logged < 300 ? task_cpu_us() : 0;  // (every frame while logging - the deltas need it)
    task_events_info_data_t ev = {};
    mach_msg_type_number_t n = TASK_EVENTS_INFO_COUNT;
    task_info(mach_task_self(), TASK_EVENTS_INFO, (task_info_t)&ev, &n);
    if (slow && logged < 300 && prev_thr && prev_task) {
        ++logged;
        task_vm_info_data_t vm = {};
        mach_msg_type_number_t vn = TASK_VM_INFO_COUNT;
        task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &vn);
        const int th = (int)[[NSProcessInfo processInfo] thermalState];
        char b[300];
        std::snprintf(b, sizeof b, "[hitchcpu] frame %llu %.0f ms: frame thread on a core %.1f ms, all threads %.1f ms (%.1f cores), page-ins +%lld, faults +%lld, footprint %llu MB, heat %d\n",
                      (unsigned long long)frame, ms, (thr - prev_thr) / 1000.0, (task - prev_task) / 1000.0,
                      (task - prev_task) / 1000.0 / ms, (long long)(ev.pageins - prev_pageins), (long long)(ev.faults - prev_faults),
                      (unsigned long long)(vm.phys_footprint >> 20), th);
        guest::host_log(b);
    }
    prev_thr = thr, prev_task = task, prev_pageins = ev.pageins, prev_faults = ev.faults;
}

void frame_end(uint64_t frame, double ms, bool racing) {
    if (g_frame_port.load(std::memory_order_relaxed) == MACH_PORT_NULL) g_frame_port = mach_thread_self();
    hitch_cpu(frame, ms, racing, g_frame_port.load(std::memory_order_relaxed));
    std::lock_guard<std::mutex> lk(g_mark_mu);
    if (g_marks.size() < 256) g_marks.push_back({frame, now_ns(), ms, racing});
}

struct Counts {
    uint64_t samples = 0, running = 0;
    std::unordered_map<int, uint64_t> self, incl, wait;  // self while running; incl: every function on the stack; wait: where it waited
};
std::map<std::string, Counts> g_slow, g_all;  // per thread name
uint64_t g_slow_frames = 0, g_all_frames = 0;
double g_slow_ms = 0, g_all_ms = 0;

void add(Counts& c, const Sample& s) {
    ++c.samples;
    int leaf = -1;
    for (int d = 0; d < s.depth && leaf < 0; ++d) leaf = sym_index(s.pc[d]);  // the first frame inside the app
    if (s.waiting) {
        ++c.wait[leaf];
        return;
    }
    ++c.running;
    const int k0 = sym_index(s.pc[0]);
    ++c.self[k0 >= 0 ? k0 : leaf >= 0 ? -2 - leaf : -1];  // (-2 - k: in a system library, called from k; -1: no app frame)
    int seen[kDepth], n = 0;
    for (int d = 0; d < s.depth; ++d) {
        const int k = sym_index(s.pc[d]);
        if (k < 0 || std::find(seen, seen + n, k) != seen + n) continue;
        seen[n++] = k;
        ++c.incl[k];
    }
}

std::string self_name(int k) { return k <= -2 ? "(system, from " + sym_name(-2 - k) + ")" : sym_name(k); }

void top(const std::unordered_map<int, uint64_t>& m, size_t n, std::vector<std::pair<uint64_t, int>>& out) {
    out.clear();
    for (auto& kv : m) out.emplace_back(kv.second, kv.first);
    std::sort(out.rbegin(), out.rend());
    if (out.size() > n) out.resize(n);
}

void process_mark(const Mark& m) {
    const uint64_t t0 = m.end_ns - (uint64_t)(m.ms * 1e6);
    const float rf = guest::host_config().race_fps;  // slow = over 1.5 frames at the chosen FPS (60: 25 ms; 30: 50 ms)
    const bool slow = m.racing && m.ms > (rf >= 25.0f ? 1500.0 / rf : 25.0) && m.ms < 2000.0;
    if (!m.racing) return;
    std::map<std::string, Counts> one;
    const uint64_t first = g_head > kRing ? g_head - kRing : 0;
    for (uint64_t i = g_head; i-- > first;) {
        const Sample& s = g_ring[i % kRing];
        if (s.t_ns > m.end_ns) continue;
        if (s.t_ns <= t0) break;
        add(g_all[g_names[s.thread]], s);
        if (slow) add(g_slow[g_names[s.thread]], s), add(one[g_names[s.thread]], s);
    }
    ++g_all_frames, g_all_ms += m.ms;
    if (!slow) return;
    ++g_slow_frames, g_slow_ms += m.ms;
    static uint64_t logged = 0;
    if (++logged > 400) return;  // (the file has the totals)
    std::string line = "[prof] slow frame " + std::to_string(m.frame) + " " + std::to_string((int)m.ms) + " ms:";
    std::vector<std::pair<uint64_t, int>> t;
    const std::string* busiest = nullptr;
    uint64_t busiest_n = 0;
    for (auto& kv : one) {
        if (kv.first.rfind("frame thread", 0) == 0) {
            char b[64];
            std::snprintf(b, sizeof b, " %s %llu samples (%llu waiting):", kv.first.c_str(), (unsigned long long)kv.second.samples,
                          (unsigned long long)(kv.second.samples - kv.second.running));
            line += b;
            top(kv.second.self, 3, t);
            for (auto& r : t) line += " " + self_name(r.second) + " x" + std::to_string(r.first) + ";";
            top(kv.second.wait, 1, t);
            for (auto& r : t) line += " waiting in " + sym_name(r.second) + " x" + std::to_string(r.first) + ";";
        } else if (kv.second.running > busiest_n) {
            busiest_n = kv.second.running, busiest = &kv.first;
        }
    }
    if (busiest) {
        line += " | busiest other: " + *busiest + " " + std::to_string(busiest_n) + " running:";
        top(one[*busiest].self, 2, t);
        for (auto& r : t) line += " " + self_name(r.second) + " x" + std::to_string(r.first) + ";";
    }
    guest::host_log(line + "\n");
}

void write_hitch_file(const std::string& uuid) {
    if (!g_slow_frames) return;
    const std::string path = ios::logs_dir() + "/hitch_profile.txt", tmp = path + ".tmp";
    FILE* f = std::fopen(tmp.c_str(), "w");
    if (!f) return;
    std::fprintf(f, "# SAART hitch profile: image %s; racing frames %llu (%.0f ms), of them over 25 ms %llu (%.0f ms); samples every 4 ms\n"
                    "# per thread: share of its samples in the slow frames / in all racing frames (self = running in it; incl = on the stack)\n",
                 uuid.c_str(), (unsigned long long)g_all_frames, g_all_ms, (unsigned long long)g_slow_frames, g_slow_ms);
    std::vector<std::pair<uint64_t, int>> t;
    for (auto& kv : g_slow) {
        const Counts& s = kv.second;
        const Counts& a = g_all[kv.first];
        auto pct = [](uint64_t n, uint64_t d) { return d ? 100.0 * (double)n / (double)d : 0.0; };
        auto get = [](const std::unordered_map<int, uint64_t>& m, int k) { auto it = m.find(k); return it == m.end() ? 0ull : (unsigned long long)it->second; };
        std::fprintf(f, "\nthread %s: slow %llu samples (%llu running, %.1f per slow frame), all %llu (%llu running, %.1f per frame)\n", kv.first.c_str(),
                     (unsigned long long)s.samples, (unsigned long long)s.running, (double)s.samples / (double)g_slow_frames,
                     (unsigned long long)a.samples, (unsigned long long)a.running, (double)a.samples / (double)std::max<uint64_t>(1, g_all_frames));
        top(s.self, 40, t);
        std::fprintf(f, "  self   slow%%   all%%\n");
        for (auto& r : t) std::fprintf(f, "        %5.1f  %5.1f  %s\n", pct(r.first, s.samples), pct(get(a.self, r.second), a.samples), self_name(r.second).c_str());
        top(s.incl, 60, t);
        std::fprintf(f, "  incl   slow%%   all%%\n");
        for (auto& r : t) std::fprintf(f, "        %5.1f  %5.1f  %s\n", pct(r.first, s.samples), pct(get(a.incl, r.second), a.samples), sym_name(r.second).c_str());
        if (!s.wait.empty()) {
            top(s.wait, 10, t);
            std::fprintf(f, "  waiting in   slow%%   all%%\n");
            for (auto& r : t) std::fprintf(f, "        %5.1f  %5.1f  %s\n", pct(r.first, s.samples), pct(get(a.wait, r.second), a.samples), sym_name(r.second).c_str());
        }
    }
    std::fclose(f);
    std::rename(tmp.c_str(), path.c_str());
}

}  // namespace

namespace ios {

void start_profiler(bool full) {
    guest::g_frame_end_hook = frame_end;
    std::thread([full] {
        pthread_setname_np("SaartProfiler");
        const mach_header_64* h = reinterpret_cast<const mach_header_64*>(_dyld_get_image_header(0));
        const std::string uuid = image_uuid(h);
        load_symbols(h);
        const thread_act_t self = mach_thread_self();
        std::map<std::string, std::unordered_map<uint64_t, uint32_t>> counts;  // thread name -> PC -> samples
        std::map<std::string, uint64_t> running;
        std::vector<Thread> threads;
        std::vector<uint16_t> ids;
        auto list_at = std::chrono::steady_clock::now() - std::chrono::hours(1);
        auto dump_at = std::chrono::steady_clock::now() + std::chrono::seconds(30);
        const auto start = std::chrono::steady_clock::now();
        uint64_t ticks = 0;
        guest::host_log("[profile] sampling the game's threads every 4 ms: hitches -> logs/hitch_profile.txt" +
                        std::string(full ? ", totals -> logs/profile.txt" : "") + " (image UUID " + uuid + ", " +
                        std::to_string(g_syms.size()) + " symbols)\n");
        std::vector<Mark> marks;
        for (;;) {
            // (4 ms, 2026-12-24: 500 wake-ups a second, each pausing every busy thread, all through normal play; a 25 ms hitch still gives ~6 samples)
            std::this_thread::sleep_for(std::chrono::milliseconds(kTickMs));
            const auto now = std::chrono::steady_clock::now();
            const thread_act_t frame_port = g_frame_port.load();
            if (now - list_at > std::chrono::seconds(2)) {  // the thread list, again every 2 s (threads come and go)
                list_at = now;
                for (Thread& t : threads) mach_port_deallocate(mach_task_self(), t.port);
                threads.clear(), ids.clear();
                thread_act_array_t all = nullptr;
                mach_msg_type_number_t n = 0;
                if (task_threads(mach_task_self(), &all, &n) == KERN_SUCCESS) {
                    for (mach_msg_type_number_t i = 0; i < n; ++i) {
                        char name[64] = "";
                        pthread_t pt = pthread_from_mach_thread_np(all[i]);
                        if (pt) pthread_getname_np(pt, name, sizeof name);
                        const bool ft = frame_port != MACH_PORT_NULL && all[i] == frame_port;
                        if (all[i] != self && pt && (ft || (name[0] && wanted(name)))) {
                            const uintptr_t hi = (uintptr_t)pthread_get_stackaddr_np(pt);
                            std::string label = ft ? std::string("frame thread (") + (name[0] ? name : "unnamed") + ")" : name;
                            threads.push_back({all[i], label, hi - pthread_get_stacksize_np(pt), hi, ft});
                            auto it = std::find(g_names.begin(), g_names.end(), label);
                            if (it == g_names.end()) g_names.push_back(label), it = g_names.end() - 1;
                            ids.push_back((uint16_t)(it - g_names.begin()));
                        } else {
                            mach_port_deallocate(mach_task_self(), all[i]);
                        }
                    }
                    vm_deallocate(mach_task_self(), (vm_address_t)all, n * sizeof(thread_act_t));
                }
            }
            ++ticks;
            for (size_t ti = 0; ti < threads.size(); ++ti) {
                const Thread& t = threads[ti];
                thread_basic_info_data_t info;
                mach_msg_type_number_t cnt = THREAD_BASIC_INFO_COUNT;
                if (thread_info(t.port, THREAD_BASIC_INFO, (thread_info_t)&info, &cnt) != KERN_SUCCESS) continue;
                const bool run = info.run_state == TH_STATE_RUNNING;
                if (!run && !t.frame_thread) continue;
                if (thread_suspend(t.port) != KERN_SUCCESS) continue;
                arm_thread_state64_t st;
                mach_msg_type_number_t sc = ARM_THREAD_STATE64_COUNT;
                const bool ok = thread_get_state(t.port, ARM_THREAD_STATE64, (thread_state_t)&st, &sc) == KERN_SUCCESS;
                Sample& s = g_ring[g_head % kRing];
                if (ok) {
                    s.t_ns = now_ns(), s.thread = ids[ti], s.waiting = !run, s.depth = 0;
                    s.pc[s.depth++] = (uintptr_t)arm_thread_state64_get_pc(st);
                    s.pc[s.depth++] = (uintptr_t)arm_thread_state64_get_lr(st);
                    uintptr_t fp = (uintptr_t)arm_thread_state64_get_fp(st);
                    while (s.depth < kDepth && fp >= t.stack_lo && fp + 16 <= t.stack_hi && (fp & 7) == 0) {
                        const uintptr_t* rec = reinterpret_cast<const uintptr_t*>(fp);
                        const uintptr_t next = rec[0], ret = rec[1] & 0x0000007fffffffffull;  // (pointer-auth bits off)
                        if (!ret) break;
                        s.pc[s.depth++] = ret - 4;  // the call, not the return address
                        if (next <= fp) break;
                        fp = next;
                    }
                }
                thread_resume(t.port);
                if (!ok) continue;
                ++g_head;
                if (full && run) ++counts[t.name][(uint64_t)s.pc[0]], ++running[t.name];
            }
            {
                std::lock_guard<std::mutex> lk(g_mark_mu);
                marks.swap(g_marks);
            }
            for (const Mark& m : marks) process_mark(m);
            marks.clear();
            if (now >= dump_at) {
                dump_at = now + std::chrono::seconds(30);
                write_hitch_file(uuid);
                if (!full) continue;
                // written whole to a temporary name, then renamed into place: a log pull never copies a half-written file
                // (owner, 2026-11-11: profile 6 pulled mid-write, 8 KB)
                const std::string path = ios::logs_dir() + "/profile.txt", tmp = path + ".tmp";
                if (FILE* f = std::fopen(tmp.c_str(), "w")) {
                    std::fprintf(f, "# SAART profile: image %s load 0x%llx, %.0f s, %llu ticks of 4 ms\n", uuid.c_str(),
                                 (unsigned long long)(uintptr_t)h, std::chrono::duration<double>(now - start).count(), (unsigned long long)ticks);
                    for (auto& kv : counts) {
                        std::vector<std::pair<uint32_t, uint64_t>> rows;
                        for (auto& pc : kv.second) rows.emplace_back(pc.second, pc.first);
                        std::sort(rows.rbegin(), rows.rend());
                        std::fprintf(f, "thread %s %llu\n", kv.first.c_str(), (unsigned long long)running[kv.first]);
                        for (size_t i = 0; i < rows.size() && i < 6000; ++i) {
                            // outside the app's image (system libraries): the symbol, as only the phone can name it
                            // (owner, 2026-11-11: two unnamed library routines at 3.6% and 2.4%)
                            Dl_info di;
                            // (names for the busiest 200 only: dladdr on thousands of PCs every 30 s cost the profiler ~1% more)
                            if (i < 200 && dladdr(reinterpret_cast<const void*>(rows[i].second), &di) && di.dli_fbase != h && di.dli_sname) {
                                const char* lib = di.dli_fname ? std::strrchr(di.dli_fname, '/') : nullptr;
                                std::fprintf(f, "%llx %u %s+0x%llx(%s)\n", (unsigned long long)rows[i].second, rows[i].first, di.dli_sname,
                                             (unsigned long long)(rows[i].second - (uintptr_t)di.dli_saddr), lib ? lib + 1 : "?");
                            } else {
                                std::fprintf(f, "%llx %u\n", (unsigned long long)rows[i].second, rows[i].first);
                            }
                        }
                    }
                    std::fclose(f);
                    std::rename(tmp.c_str(), path.c_str());
                }
            }
        }
    }).detach();
}

}  // namespace ios
