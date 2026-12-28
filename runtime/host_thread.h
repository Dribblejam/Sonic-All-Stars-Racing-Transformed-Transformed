// Host thread for running guest code. Lifted functions call each other on the host stack, so guest call
// depth becomes host stack depth: threads that run guest code get kStackSize. std::thread can't set a stack
// size, and its default differs per OS (1 MiB on Windows, 512 KiB for secondary threads on macOS/iOS), so
// POSIX hosts use pthreads directly. On Windows this stays std::thread (1 MiB, as before).
#pragma once

#include <cstddef>
#include <functional>
#include <memory>
#include <utility>

#ifdef _WIN32
#include <thread>
#else
#include <pthread.h>
#endif

namespace guest {

class HostThread {
public:
    static constexpr size_t kStackSize = 8u << 20;

    HostThread() = default;
    explicit HostThread(std::function<void()> fn) {
#ifdef _WIN32
        t_ = std::thread(std::move(fn));
#else
        auto* heap_fn = new std::function<void()>(std::move(fn));
        pthread_attr_t a;
        pthread_attr_init(&a);
        pthread_attr_setstacksize(&a, kStackSize);
        has_ = pthread_create(&t_, &a, &trampoline, heap_fn) == 0;
        pthread_attr_destroy(&a);
        if (!has_) delete heap_fn;
#endif
    }
    HostThread(const HostThread&) = delete;
    HostThread& operator=(const HostThread&) = delete;
    HostThread(HostThread&& o) noexcept { *this = std::move(o); }
    HostThread& operator=(HostThread&& o) noexcept {
#ifdef _WIN32
        t_ = std::move(o.t_);
#else
        t_ = o.t_;
        has_ = o.has_;
        o.has_ = false;
#endif
        return *this;
    }

    bool joinable() const {
#ifdef _WIN32
        return t_.joinable();
#else
        return has_;
#endif
    }
    bool is_current() const {
#ifdef _WIN32
        return t_.get_id() == std::this_thread::get_id();
#else
        return has_ && pthread_equal(t_, pthread_self());
#endif
    }
    void join() {
#ifdef _WIN32
        t_.join();
#else
        if (has_) pthread_join(t_, nullptr);
        has_ = false;
#endif
    }
    void detach() {
#ifdef _WIN32
        t_.detach();
#else
        if (has_) pthread_detach(t_);
        has_ = false;
#endif
    }

private:
#ifdef _WIN32
    std::thread t_;
#else
    pthread_t t_{};
    bool has_ = false;
    static void* trampoline(void* p) {
        std::unique_ptr<std::function<void()>> fn(static_cast<std::function<void()>*>(p));
        (*fn)();
        return nullptr;
    }
#endif
};

}  // namespace guest
