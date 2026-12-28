// pthread synchronisation primitives and semaphores for guest code (bionic 32-bit ABI).
//
// Guest objects are the bionic structs in guest memory; the host keeps the real state in tables keyed
// by guest address, created on first use (statically initialised objects never see an init call).
// Every object has its own host mutex and condition variable (2026-12-24, the optimisation pass; one global mutex before: ~190,000 lock / unlock calls a
// second from every game thread queued on it - 6 % of the game's main thread in the kernel's mutex wait - with a hash-map walk under it). A host object,
// once made, stays for its address: destroy marks it, the next use starts it afresh.
// "Thread identity" is the host thread: guest threads will run on host threads (M7).
#include "gl_state.h"
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <memory>
#include <mutex>
#include <thread>
#include <unordered_map>

#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

namespace guest {
namespace {

// bionic / Linux constants
constexpr uint32_t kEPERM = 1, kEBUSY = 16, kEINVAL = 22, kEDEADLK = 35, kETIMEDOUT = 110;
constexpr uint32_t kTypeNormal = 0, kTypeRecursive = 1, kTypeErrorCheck = 2;
constexpr uint32_t kMutexTypeShift = 14;  // bionic stores the type in bits 14-15 of the mutex word

std::mutex G;  // the tables' growth, the thread-specific keys

struct Mutex {
    std::mutex mu;  // protects the fields
    std::condition_variable cv;
    uint32_t type = kTypeNormal;
    std::thread::id owner;
    bool locked = false;
    bool fresh = true;  // (its type not read yet: made, or destroyed since)
    uint32_t count = 0;
    uint32_t waiting = 0;
};
struct Cond {
    std::mutex mu;
    std::condition_variable cv;
    uint64_t seq = 0;
};
struct Sem {
    std::mutex mu;
    std::condition_variable cv;
    bool fresh = true;  // (its value not read yet)
    uint32_t value = 0;
};
std::atomic<uint32_t> g_water_sem{0};
std::atomic<uint64_t> g_water_sem_timeouts{0};

// guest address -> host object, read without a lock: a slot's object is written before its key, and neither changes again. Full (never seen): the map.
template <class T, uint32_t kSlots>
struct Table {
    struct Slot { std::atomic<uint32_t> key{0}; std::atomic<T*> obj{nullptr}; };
    std::unique_ptr<Slot[]> slots{new Slot[kSlots]};
    uint32_t used = 0;  // (under G)
    std::unordered_map<uint32_t, std::unique_ptr<T>> more;  // (under G)
    static uint32_t hash(uint32_t a) { return (a * 0x9E3779B1u) >> 7; }
    T& at(uint32_t a) {
        uint32_t i = hash(a) & (kSlots - 1);
        if (a)
            for (;; i = (i + 1) & (kSlots - 1)) {
                const uint32_t k = slots[i].key.load(std::memory_order_acquire);
                if (k == a) return *slots[i].obj.load(std::memory_order_relaxed);
                if (!k) break;
            }
        std::lock_guard<std::mutex> lk(G);
        if (a)
            for (;; i = (i + 1) & (kSlots - 1)) {  // (from the free slot seen: another thread may have taken it meanwhile)
                const uint32_t k = slots[i].key.load(std::memory_order_acquire);
                if (k == a) return *slots[i].obj.load(std::memory_order_relaxed);
                if (k) continue;
                if (used >= kSlots - kSlots / 4) break;
                ++used;
                T* t = new T;  // (never freed: another thread may be on its way out of it)
                slots[i].obj.store(t, std::memory_order_relaxed);
                slots[i].key.store(a, std::memory_order_release);
                return *t;
            }
        auto& p = more[a];
        if (!p) p = std::make_unique<T>();
        return *p;
    }
};
Table<Mutex, 1u << 16>& mutexes() { static auto* t = new Table<Mutex, 1u << 16>; return *t; }
Table<Cond, 1u << 13>& conds() { static auto* t = new Table<Cond, 1u << 13>; return *t; }
Table<Sem, 1u << 13>& sems() { static auto* t = new Table<Sem, 1u << 13>; return *t; }
std::unordered_map<uint32_t, uint32_t> g_key_dtor;  // key -> destructor (guest address, 0 = none)
uint32_t g_next_key = 1;
thread_local std::unordered_map<uint32_t, uint32_t> t_specific;
thread_local uint32_t t_self = 0;  // guest pthread_t of this host thread
std::recursive_mutex g_once_mu;

// (the object's own mutex held)
void begin(Mutex& m, uint32_t a) {
    if (!m.fresh) return;
    const uint32_t t = (ld32(a) >> kMutexTypeShift) & 3;  // static initialisers carry the type bits
    m.type = t == 2 ? kTypeErrorCheck : t == 1 ? kTypeRecursive : kTypeNormal;
    m.fresh = false;
}
void begin(Sem& s, uint32_t a) {
    if (s.fresh) s.value = ld32(a), s.fresh = false;
}

// lock, m.mu held (lk)
uint32_t lock_locked(CPUState* c, std::unique_lock<std::mutex>& lk, Mutex& m, bool try_only) {
    const auto self = std::this_thread::get_id();
    if (m.locked && m.owner == self) {
        if (m.type == kTypeRecursive) {
            ++m.count;
            return 0;
        }
        if (m.type == kTypeErrorCheck || try_only)
            return try_only && m.type != kTypeErrorCheck ? kEBUSY : kEDEADLK;
        import_fatal(c, "guest deadlock: a normal mutex was relocked by its owner thread");
    }
    if (m.locked && try_only)
        return kEBUSY;
    if (m.locked) {
        ++m.waiting;
        m.cv.wait(lk, [&] { return !m.locked; });
        --m.waiting;
    }
    m.locked = true;
    m.owner = self;
    m.count = 1;
    return 0;
}

// m.mu held; wake: another thread waits for it
uint32_t unlock_locked(Mutex& m, bool& wake) {
    wake = false;
    if (!m.locked || m.owner != std::this_thread::get_id())
        return kEPERM;
    if (--m.count == 0) {
        m.locked = false;
        m.owner = std::thread::id();
        wake = m.waiting > 0;
    }
    return 0;
}

std::chrono::system_clock::time_point abs_time(uint32_t ts) {
    int64_t sec = (int32_t)ld32(ts), nsec = (int32_t)ld32(ts + 4);
    return std::chrono::system_clock::time_point(std::chrono::duration_cast<std::chrono::system_clock::duration>(
        std::chrono::seconds(sec) + std::chrono::nanoseconds(nsec)));
}

uint32_t cond_wait(CPUState* c, uint32_t ca, uint32_t ma, uint32_t ts) {
    Mutex& m = mutexes().at(ma);
    Cond& cv = conds().at(ca);
    uint32_t saved, rc = 0;
    {
        // (the condition's mutex is held from before the guest mutex is let go until the wait: a thread that takes the guest mutex next and signals is
        // counted after `seq` was read)
        std::unique_lock<std::mutex> cl(cv.mu);
        {
            std::unique_lock<std::mutex> lk(m.mu);
            begin(m, ma);
            if (!m.locked || m.owner != std::this_thread::get_id())
                return kEPERM;
            saved = m.count;
            m.count = 1;
            bool wake;
            unlock_locked(m, wake);
            lk.unlock();
            if (wake) m.cv.notify_one();
        }
        const uint64_t seq = cv.seq;
        if (ts) {
            if (!cv.cv.wait_until(cl, abs_time(ts), [&] { return cv.seq != seq; }))
                rc = kETIMEDOUT;
        } else {
            cv.cv.wait(cl, [&] { return cv.seq != seq; });
        }
    }
    std::unique_lock<std::mutex> lk(m.mu);
    begin(m, ma);
    lock_locked(c, lk, m, false);
    m.count = saved;
    return rc;
}

#define F(name) {#name, [](CPUState* c) {
#define END }}

const ImportDef kSync[] = {
    // ---- mutex attributes (pthread_mutexattr_t = long: the type) ----
    F(pthread_mutexattr_init) st32(c->r[0], kTypeNormal); c->r[0] = 0; END,
    F(pthread_mutexattr_destroy) c->r[0] = 0; END,
    F(pthread_mutexattr_settype) {
        if (c->r[1] > 2) { c->r[0] = kEINVAL; return; }
        st32(c->r[0], c->r[1]);
        c->r[0] = 0; } END,
    // ---- mutexes ----
    F(pthread_mutex_init) {
        const uint32_t a = c->r[0], type = c->r[1] ? ld32(c->r[1]) : kTypeNormal;
        Mutex& m = mutexes().at(a);
        std::lock_guard<std::mutex> lk(m.mu);
        st32(a, type << kMutexTypeShift);
        m.type = type, m.fresh = false, m.locked = false, m.owner = std::thread::id(), m.count = 0;
        c->r[0] = 0; } END,
    F(pthread_mutex_destroy) {
        const uint32_t a = c->r[0];
        Mutex& m = mutexes().at(a);
        std::lock_guard<std::mutex> lk(m.mu);
        if (m.locked) { c->r[0] = kEBUSY; return; }
        m.fresh = true;
        st32(a, 0xdead0000u);  // bionic marks destroyed mutexes
        c->r[0] = 0; } END,
    F(pthread_mutex_lock) {
        const uint32_t a = c->r[0];
        Mutex& m = mutexes().at(a);
        std::unique_lock<std::mutex> lk(m.mu);
        begin(m, a);
        c->r[0] = lock_locked(c, lk, m, false); } END,
    F(pthread_mutex_trylock) {
        const uint32_t a = c->r[0];
        Mutex& m = mutexes().at(a);
        std::unique_lock<std::mutex> lk(m.mu);
        begin(m, a);
        c->r[0] = lock_locked(c, lk, m, true); } END,
    F(pthread_mutex_unlock) {
        const uint32_t a = c->r[0];
        Mutex& m = mutexes().at(a);
        bool wake;
        {
            std::lock_guard<std::mutex> lk(m.mu);
            begin(m, a);
            c->r[0] = unlock_locked(m, wake);
        }
        if (wake) m.cv.notify_one(); } END,
    // ---- condition variables ----
    F(pthread_condattr_init) st32(c->r[0], 0); c->r[0] = 0; END,
    F(pthread_condattr_destroy) c->r[0] = 0; END,
    F(pthread_cond_init) st32(c->r[0], 0); c->r[0] = 0; END,
    F(pthread_cond_destroy) c->r[0] = 0; END,
    F(pthread_cond_signal) {
        Cond& cv = conds().at(c->r[0]);
        {
            std::lock_guard<std::mutex> lk(cv.mu);
            ++cv.seq;
        }
        cv.cv.notify_one();
        c->r[0] = 0; } END,
    F(pthread_cond_broadcast) {
        Cond& cv = conds().at(c->r[0]);
        {
            std::lock_guard<std::mutex> lk(cv.mu);
            ++cv.seq;
        }
        cv.cv.notify_all();
        c->r[0] = 0; } END,
    F(pthread_cond_wait) c->r[0] = cond_wait(c, c->r[0], c->r[1], 0); END,
    F(pthread_cond_timedwait) c->r[0] = cond_wait(c, c->r[0], c->r[1], c->r[2]); END,
    // ---- thread-specific data ----
    F(pthread_key_create) {
        std::lock_guard<std::mutex> lk(G);
        uint32_t k = g_next_key++;
        g_key_dtor[k] = c->r[1];
        st32(c->r[0], k);
        c->r[0] = 0; } END,
    F(pthread_key_delete) {
        std::lock_guard<std::mutex> lk(G);
        c->r[0] = g_key_dtor.erase(c->r[0]) ? 0 : kEINVAL; } END,
    F(pthread_getspecific) {
        auto it = t_specific.find(c->r[0]);
        c->r[0] = it == t_specific.end() ? 0 : it->second; } END,
    F(pthread_setspecific) { t_specific[c->r[0]] = c->r[1]; c->r[0] = 0; } END,
    // ---- once ----
    F(pthread_once) {
        std::lock_guard<std::recursive_mutex> lk(g_once_mu);
        uint32_t once = c->r[0], fn = c->r[1];
        if (ld32(once) == 0) {
            st32(once, 1);  // in progress
            guest_invoke(c, fn, {});
            st32(once, 2);  // done
        }
        c->r[0] = 0; } END,
    // ---- identity, attributes, scheduling ----
    F(pthread_self) c->r[0] = guest_thread_self(); END,  // opaque per-thread object
    F(pthread_attr_init) {  // {flags, stack_base, stack_size, guard_size, sched_policy, sched_priority}
        uint32_t a = c->r[0];
        st32(a, 0); st32(a + 4, 0); st32(a + 8, 1024 * 1024); st32(a + 12, 4096); st32(a + 16, 0); st32(a + 20, 0);
        c->r[0] = 0; } END,
    F(pthread_attr_destroy) c->r[0] = 0; END,
    F(pthread_attr_setdetachstate) {
        uint32_t f = ld32(c->r[0]);
        st32(c->r[0], c->r[1] ? (f | 1) : (f & ~1u));
        c->r[0] = 0; } END,
    F(pthread_attr_getstacksize) { st32(c->r[1], ld32(c->r[0] + 8)); c->r[0] = 0; } END,
    F(pthread_attr_setstacksize) {
        if (c->r[1] < 16384) { c->r[0] = kEINVAL; return; }
        st32(c->r[0] + 8, c->r[1]);
        c->r[0] = 0; } END,
    F(pthread_attr_getschedpolicy) { st32(c->r[1], ld32(c->r[0] + 16)); c->r[0] = 0; } END,
    F(pthread_attr_setschedpolicy) { st32(c->r[0] + 16, c->r[1]); c->r[0] = 0; } END,
    F(pthread_attr_getschedparam) { st32(c->r[1], ld32(c->r[0] + 20)); c->r[0] = 0; } END,
    F(pthread_attr_setschedparam) { st32(c->r[0] + 20, ld32(c->r[1])); c->r[0] = 0; } END,
    F(pthread_setschedparam) c->r[0] = 0; END,  // host scheduling is not changed
    F(pthread_setname_np) {  // shown in the [cpu] log lines (pthread_t = guest_thread_self)
        char name[32] = "";
        for (uint32_t k = 0; k + 1 < sizeof name; ++k) {
            const uint32_t a = c->r[1] + k;
            name[k] = (char)(ld32(a & ~3u) >> ((a & 3u) * 8));
            if (!name[k]) break;
        }
        guest_name_thread(c->r[0], name);
        c->r[0] = 0;
    } END,
    F(sched_get_priority_min) c->r[0] = (c->r[0] == 1 || c->r[0] == 2) ? 1 : 0; END,   // Linux: FIFO/RR 1..99
    F(sched_get_priority_max) c->r[0] = (c->r[0] == 1 || c->r[0] == 2) ? 99 : 0; END,  // OTHER: 0..0
    // ---- semaphores (sem_t = unsigned count) ----
    F(sem_init) {
        Sem& s = sems().at(c->r[0]);
        std::lock_guard<std::mutex> lk(s.mu);
        st32(c->r[0], c->r[2]);
        s.value = c->r[2], s.fresh = false;
        c->r[0] = 0; } END,
    F(sem_destroy) {
        Sem& s = sems().at(c->r[0]);
        std::lock_guard<std::mutex> lk(s.mu);
        s.fresh = true;
        c->r[0] = 0; } END,
    F(sem_post) {
        Sem& s = sems().at(c->r[0]);
        {
            std::lock_guard<std::mutex> lk(s.mu);
            begin(s, c->r[0]);
            ++s.value;
            st32(c->r[0], s.value);
        }
        s.cv.notify_one();
        c->r[0] = 0; } END,
    F(sem_wait) {
        Sem& s = sems().at(c->r[0]);
        std::unique_lock<std::mutex> lk(s.mu);
        begin(s, c->r[0]);
        // the water manager's end-of-frame wait (overrides.cpp water_post_update registers it): at most 150 ms (owner,
        // 2026-12-01: Burning Rangers with the PC environment froze at the drop into the water, twice - the main thread
        // here, the water thread idle, the render thread waiting on the main one); counted for the checker
        if (c->r[0] && c->r[0] == g_water_sem.load(std::memory_order_relaxed)) {
            if (!s.cv.wait_for(lk, std::chrono::milliseconds(150), [&] { return s.value > 0; })) {
                g_water_sem_timeouts.fetch_add(1);
                c->r[0] = 0;
                return;
            }
        } else
        s.cv.wait(lk, [&] { return s.value > 0; });
        --s.value;
        st32(c->r[0], s.value);
        c->r[0] = 0; } END,
    F(sem_timedwait) {
        const uint32_t sa = c->r[0];
        Sem& s = sems().at(sa);
        std::unique_lock<std::mutex> lk(s.mu);
        begin(s, sa);
        if (!s.cv.wait_until(lk, abs_time(c->r[1]), [&] { return s.value > 0; })) {
            st32(imports_errno_addr(), kETIMEDOUT);
            c->r[0] = 0xFFFFFFFFu;
            return;
        }
        --s.value;
        st32(sa, s.value);
        c->r[0] = 0; } END,
    F(sem_getvalue) {
        Sem& s = sems().at(c->r[0]);
        std::lock_guard<std::mutex> lk(s.mu);
        begin(s, c->r[0]);
        st32(c->r[1], s.value);
        c->r[0] = 0; } END,
};

}  // namespace

std::vector<ImportDef> sync_imports() { return std::vector<ImportDef>(std::begin(kSync), std::end(kSync)); }

uint32_t guest_thread_self() {
    if (!t_self)
        t_self = runtime_alloc(64);
    return t_self;
}
void guest_thread_set_self(uint32_t id) { t_self = id; }

void run_key_destructors(CPUState* c) {
    std::vector<std::pair<uint32_t, uint32_t>> todo;  // (destructor, value)
    {
        std::lock_guard<std::mutex> lk(G);
        for (auto& kv : t_specific) {
            auto d = g_key_dtor.find(kv.first);
            if (kv.second && d != g_key_dtor.end() && d->second)
                todo.push_back({d->second, kv.second});
        }
    }
    t_specific.clear();
    for (auto& t : todo)
        guest_invoke(c, t.first, {t.second});
}

}  // namespace guest

namespace guest {
void water_sem_set(uint32_t a) { g_water_sem.store(a, std::memory_order_relaxed); }
uint64_t water_sem_timeouts() { return g_water_sem_timeouts.load(); }
}  // namespace guest
