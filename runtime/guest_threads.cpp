// Guest threads run on host threads: each gets a guest stack and its own CPUState.
#include <pthread.h>
#include <cstdio>
#include <cstdio>
#include <map>
#include <memory>
#include <string>
#include <vector>
#include <mutex>
#include <thread>

#include "host_thread.h"
#include <unordered_map>

#include "guest_layout.h"
#include "guest_process.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

namespace guest {

GuestMemory* g_threads_mem = nullptr;  // set by imports_init

namespace {

std::mutex g_mu;
uint32_t g_stack_floor = kMainStackTop - kMainStackSize;  // next thread stack goes below this
constexpr uint32_t kGuard = 0x10000;                       // unmapped gap between stacks

struct Thread {
    uint32_t id = 0;
    HostThread th;  // runs guest code: large host stack
    uint32_t retval = 0;
    bool detached = false;
};
std::unordered_map<uint32_t, std::unique_ptr<Thread>> g_threads;
thread_local CPUState* t_cpu = nullptr;

// Registry of running guest threads for crash/hang reports (labels, entry points) and platform hooks.
struct Info {
    std::string label;
    uint32_t start;
};
std::map<uint32_t, Info> g_running;  // guarded by g_mu
thread_local uint32_t t_guest_id = 0;
void (*g_on_start)(uint32_t) = nullptr;
void (*g_on_exit)(uint32_t) = nullptr;
uint32_t g_thread_seq = 0;

void thread_main(Thread* t, uint32_t top, uint32_t start, uint32_t arg) {
#if defined(__APPLE__)
    {   // the guest entry point as the thread's name: [cpu] log lines (analysis/ASN_functions.csv: address - 0x10000)
        char name[32];
        std::snprintf(name, sizeof name, "g%08x", start);
        pthread_setname_np(name);
    }
#endif
    guest_thread_set_self(t->id);
    char label[48];
    {
        std::lock_guard<std::mutex> lk(g_mu);
        std::snprintf(label, sizeof label, "guest thread %u (entry 0x%08x)", ++g_thread_seq, start);
        g_running[t->id] = {label, start};
        t_guest_id = t->id;
    }
    set_thread_label(label);  // takes g_mu itself
    if (g_on_start) g_on_start(t->id);
    auto c = std::make_unique<CPUState>();
    c->r[13] = top;
    c->r[0] = arg;
    c->r[14] = kHostReturn;
    t_cpu = c.get();
    guest_call(c.get(), start);
    if (c->r[15] != kHostReturn)
        guest_bad_return(c.get(), kHostReturn, start);
    t->retval = c->r[0];
    run_key_destructors(c.get());
    t_cpu = nullptr;
    if (g_on_exit) g_on_exit(t->id);
    std::lock_guard<std::mutex> lk(g_mu);
    g_running.erase(t->id);
}

#define F(name) {#name, [](CPUState* c) {
#define END }}

const ImportDef kThreads[] = {
    F(pthread_create) {  // (pthread_t* out, const pthread_attr_t* attr, void* (*start)(void*), void* arg)
        uint32_t out = c->r[0], attr = c->r[1], start = c->r[2], arg = c->r[3];
        uint32_t size = attr ? ld32(attr + 8) : 1024 * 1024;
        bool detached = attr && (ld32(attr) & 1);
        uint32_t top = alloc_guest_stack(size);
        auto t = std::make_unique<Thread>();
        t->id = runtime_alloc(64);
        t->detached = detached;
        Thread* tp = t.get();
        {
            std::lock_guard<std::mutex> lk(g_mu);
            g_threads[t->id] = std::move(t);
        }
        st32(out, tp->id);
        tp->th = HostThread([tp, top, start, arg] { thread_main(tp, top, start, arg); });
        if (detached)
            tp->th.detach();
        c->r[0] = 0; } END,
    F(pthread_join) {  // (pthread_t, void** retval)
        Thread* t;
        {
            std::lock_guard<std::mutex> lk(g_mu);
            auto it = g_threads.find(c->r[0]);
            if (it == g_threads.end() || it->second->detached) { c->r[0] = 22; return; }  // EINVAL
            t = it->second.get();
        }
        t->th.join();
        if (c->r[1]) st32(c->r[1], t->retval);
        std::lock_guard<std::mutex> lk(g_mu);
        g_threads.erase(c->r[0]);
        c->r[0] = 0; } END,
};

}  // namespace

uint32_t alloc_guest_stack(uint32_t size) {
    size = (size + 0xFFFF) & ~0xFFFFu;
    std::lock_guard<std::mutex> lk(g_mu);
    uint32_t top = g_stack_floor - kGuard;
    uint32_t base = top - size;
    std::string err;
    if (!g_threads_mem->map(base, size, "thread_stack", &err)) {
        std::fprintf(stderr, "*** cannot map a guest thread stack: %s\n", err.c_str());
        std::abort();
    }
    g_stack_floor = base;
    return top;
}

CPUState* thread_cpu() {
    if (!t_cpu) {
        t_cpu = new CPUState{};  // lives as long as the host thread
        t_cpu->r[13] = alloc_guest_stack(256 * 1024);
    }
    return t_cpu;
}

void guest_thread_relabel(const std::string& name) {  // called by set_thread_label
    if (!t_guest_id) return;
    std::lock_guard<std::mutex> lk(g_mu);
    auto it = g_running.find(t_guest_id);
    if (it != g_running.end()) it->second.label = name;
}

void set_thread_hooks(void (*on_start)(uint32_t id), void (*on_exit)(uint32_t id)) {
    g_on_start = on_start;
    g_on_exit = on_exit;
}

CPUState* thread_cpu_if_any() { return t_cpu; }  // as thread_cpu, without creating one (signal handlers)
std::vector<std::pair<uint32_t, std::string>> guest_threads_snapshot() {
    std::lock_guard<std::mutex> lk(g_mu);
    std::vector<std::pair<uint32_t, std::string>> out;
    for (auto& e : g_running) out.push_back({e.first, e.second.label});
    return out;
}

std::vector<ImportDef> thread_imports() { return std::vector<ImportDef>(std::begin(kThreads), std::end(kThreads)); }

}  // namespace guest
