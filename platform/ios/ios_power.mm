// The measured auto-race's meters (owner, 2026-12-22: "auto run performance/heat diagnostics"; tools/perf_race.sh). Only when Documents/autorace.txt says
// perf=1 / 2: every Metal command buffer's GPU time (the union of their spans - ANGLE makes several a frame), the process's CPU time and the CPU energy
// iOS counts for it, per effect variant (gles_host gl_perf_ab), the first 10 frames after each switch left out. '[power]' every 30 s of racing.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <UIKit/UIKit.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <errno.h>
#include <pthread.h>
#include <objc/runtime.h>
#include <sys/resource.h>
#include <time.h>

#include <atomic>
#include <chrono>
#include <algorithm>
#include <cstdio>
#include <map>
#include <vector>
#include <mutex>
#include <string>

#include "gl_bridge.h"
#include "host_config.h"
#include "imports_internal.h"

extern "C" int proc_pid_rusage(int pid, int flavor, void* buffer);

namespace {
constexpr int kVariants = 18;
const char* const kNames[kVariants] = {"normal", "-", "bilinear TAA history", "no lamps", "no PC sun pass", "no AO", "no bloom", "no shadow maps", "no PC water",
                                       "uniform calls before", "shadows MEDIUM", "shadows LOW", "copies WITH discard", "copies without",
                                       "helpers sleep at once", "render thread utility", "other threads utility", "sampler paused"};
struct Sum { double gpu = 0, cpu = 0, mj = 0, wall = 0, cyc = 0, ins = 0, pcyc = 0, pins = 0, pmj = 0, pms = 0, wake = 0; uint64_t frames = 0; };
std::mutex g_mu;
Sum g_sum[kVariants], g_all;
double g_last_end = 0;
std::atomic<int> g_now{-1};  // the variant being counted, -1 between
IMP g_commit = nullptr;

void commit_hook(id self, SEL cmd) {
    const int v = g_now.load(std::memory_order_relaxed);
    if (v >= 0)
        [(id<MTLCommandBuffer>)self addCompletedHandler:^(id<MTLCommandBuffer> b) {
            const double s = b.GPUStartTime, e = b.GPUEndTime;
            if (!(e > s) || s <= 0) return;
            std::lock_guard<std::mutex> lk(g_mu);
            const double from = std::max(s, g_last_end);
            if (e > from) g_sum[v].gpu += e - from, g_last_end = e;
        }];
    ((void (*)(id, SEL))g_commit)(self, cmd);
}
double cpu_s() { timespec t; clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &t); return t.tv_sec + t.tv_nsec / 1e9; }
double energy_mj() {
    rusage_info_v6 r{};
    return proc_pid_rusage(getpid(), RUSAGE_INFO_V6, &r) == 0 ? r.ri_energy_nj / 1e6 : 0.0;
}
void cycles(double& cyc, double& ins) {  // the process's, millions (they do not hang on the clock, unlike the times)
    rusage_info_v6 r{};
    if (proc_pid_rusage(getpid(), RUSAGE_INFO_V6, &r) == 0) cyc = r.ri_cycles / 1e6, ins = r.ri_instructions / 1e6;
}
struct Split { double pcyc = 0, pins = 0, pmj = 0, pms = 0, wake = 0; };  // the fast (P) cores' part, and wake-ups
Split split() {
    static const double tick = [] { mach_timebase_info_data_t t; mach_timebase_info(&t); return (double)t.numer / t.denom / 1e6; }();
    rusage_info_v6 r{};
    if (proc_pid_rusage(getpid(), RUSAGE_INFO_V6, &r) != 0) return {};
    return {r.ri_pcycles / 1e6, r.ri_pinstructions / 1e6, r.ri_penergy_nj / 1e6, (r.ri_user_ptime + r.ri_system_ptime) * tick, (double)(r.ri_interrupt_wkups + r.ri_pkg_idle_wkups)};
}
// each thread's fast / efficient cores' cycles and energy since the last call (PROC_PIDTHREADCOUNTS; says so when iOS refuses)
extern "C" int proc_pidinfo(int pid, int flavor, uint64_t arg, void* buffer, int size);
void threads_split(double frames) {
    struct Level { uint64_t ins, cyc, ut, st, nj; };
    struct Counts { uint16_t len, r0; uint32_t r1; Level l[4]; };
    static std::map<uint64_t, Counts> last;
    thread_act_array_t th = nullptr;
    mach_msg_type_number_t n = 0;
    if (task_threads(mach_task_self(), &th, &n) != KERN_SUCCESS) return;
    std::vector<std::pair<double, std::string>> rows;
    int refused = 0;
    for (mach_msg_type_number_t i = 0; i < n; ++i) {
        thread_identifier_info_data_t id;
        mach_msg_type_number_t c = THREAD_IDENTIFIER_INFO_COUNT;
        if (thread_info(th[i], THREAD_IDENTIFIER_INFO, (thread_info_t)&id, &c) == KERN_SUCCESS) {
            Counts now{};
            if (proc_pidinfo(getpid(), 34, id.thread_id, &now, sizeof now) <= 0) ++refused;
            else {
                const Counts was = last.count(id.thread_id) ? last[id.thread_id] : now;
                last[id.thread_id] = now;
                char name[64] = "", b[160];
                if (pthread_t pt = pthread_from_mach_thread_np(th[i])) pthread_getname_np(pt, name, sizeof name);
                double mj = 0;
                std::string t;
                for (int k = 0; k < std::min<int>(now.len, 4); ++k) {
                    mj += (now.l[k].nj - was.l[k].nj) / 1e6 / frames;
                    std::snprintf(b, sizeof b, " L%d %.2f Mcyc %.2f Mins %.2f mJ;", k, (now.l[k].cyc - was.l[k].cyc) / 1e6 / frames, (now.l[k].ins - was.l[k].ins) / 1e6 / frames, (now.l[k].nj - was.l[k].nj) / 1e6 / frames);
                    t += b;
                }
                rows.emplace_back(mj, std::string(name[0] ? name : "(unnamed)") + t);
            }
        }
        mach_port_deallocate(mach_task_self(), th[i]);
    }
    vm_deallocate(mach_task_self(), (vm_address_t)th, n * sizeof(thread_act_t));
    std::sort(rows.rbegin(), rows.rend());
    if (rows.empty()) guest::host_log("[energy] per-thread counters refused (" + std::to_string(refused) + " threads, errno " + std::to_string(errno) + ")\n");
    for (size_t i = 0; i < rows.size() && i < 12 && rows[i].first > 0.02; ++i) guest::host_log("[energy] " + rows[i].second + "\n");
}
double wall_s() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

void power_frame() {  // render thread, each swap
    if (!g_commit) {
        id<MTLDevice> d = MTLCreateSystemDefaultDevice();
        id<MTLCommandBuffer> b = [[d newCommandQueue] commandBuffer];
        Method m = class_getInstanceMethod(object_getClass(b), @selector(commit));
        if (!m) return;
        g_commit = method_getImplementation(m);
        method_setImplementation(m, (IMP)commit_hook);
        guest::host_log(std::string("[power] metering on, command buffer class ") + object_getClassName(b) + "\n");
    }
    static Split p0;
    static double c0, e0, w0, y0, i0, next = 0;
    static uint64_t f0;
    static int cur = -1;
    const bool racing = guest::host_config().racing_now;
    const uint64_t f = guest::gl_frame_count();
    const int in = (int)(f % 60), v = guest::gl_perf_ab();
    if (cur >= 0 && (in == 59 || !racing || v != cur)) {
        const double c = cpu_s(), e = energy_mj(), w = wall_s();
        g_now = -1;
        std::lock_guard<std::mutex> lk(g_mu);
        Sum& s = g_sum[cur];
        double y = 0, i = 0;
        cycles(y, i);
        const Split p = split();
        s.pcyc += p.pcyc - p0.pcyc, s.pins += p.pins - p0.pins, s.pmj += p.pmj - p0.pmj, s.pms += p.pms - p0.pms, s.wake += p.wake - p0.wake;
        s.cyc += y - y0, s.ins += i - i0;
        s.cpu += c - c0, s.mj += e - e0, s.wall += w - w0, s.frames += f - f0;
        cur = -1;
    } else if (cur < 0 && racing && in == 10 && v >= 0 && v < kVariants) {
        c0 = cpu_s(), e0 = energy_mj(), w0 = wall_s(), f0 = f, cur = v;
        cycles(y0, i0);
        p0 = split();
        g_now = v;
    }
    const double w = wall_s();
    if (!racing || w < next) return;
    next = w + 30;
    static const char* const kHeat[] = {"nominal", "fair", "serious", "critical"};
    const NSInteger th = NSProcessInfo.processInfo.thermalState;
    char b[260];
    std::lock_guard<std::mutex> lk(g_mu);
    const auto& hc = guest::host_config();
    std::snprintf(b, sizeof b, "[power] state: thermal %s, battery %.0f%% (%s), fps %.0f, render scale %.2f, AA %.0f, HDR %.2f\n", th >= 0 && th < 4 ? kHeat[th] : "?",
                  UIDevice.currentDevice.batteryLevel * 100.0, UIDevice.currentDevice.batteryState == UIDeviceBatteryStateUnplugged ? "on battery" : "charging", hc.race_fps, hc.render_scale, hc.aa_mode, hc.edr_peak);
    guest::host_log(b);
    { static uint64_t ef = 0; threads_split((double)std::max<uint64_t>(1, f - ef)); ef = f; }
    for (int k = 0; k < kVariants; ++k) {
        const Sum& s = g_sum[k];
        if (!s.frames) continue;
        std::snprintf(b, sizeof b, "[power] %-20s %6llu frames: GPU %.3f ms, CPU %.3f ms, CPU energy %.3f mJ a frame; %.1f fps\n", kNames[k], (unsigned long long)s.frames, 1000 * s.gpu / s.frames,
                      1000 * s.cpu / s.frames, s.mj / s.frames, s.frames / std::max(s.wall, 1e-3));
        guest::host_log(b);
        std::snprintf(b, sizeof b, "[power]   cycles %.2f M, instructions %.2f M a frame (whole process)\n", s.cyc / s.frames, s.ins / s.frames);
        guest::host_log(b);
        std::snprintf(b, sizeof b, "[power]   fast cores: %.2f M cycles, %.2f M instructions, %.2f ms, %.3f mJ a frame; wake-ups %.1f a frame\n", s.pcyc / s.frames, s.pins / s.frames, s.pms / s.frames, s.pmj / s.frames, s.wake / s.frames);
        guest::host_log(b);
    }
}
}  // namespace

void ios_power_install() { guest::g_power_frame = power_frame; }
