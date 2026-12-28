// Rx (runtime/shader_regex.h) against plain std::regex: the patterns of argv[1] (one R-string list, rx.inc) on every shader file given. Same matches, same positions.
#include "shader_regex.h"
#include <atomic>
#include <chrono>
#include <cstdio>
#include <fstream>
#include <sstream>
#include <thread>
#include <vector>
static const char* const kP[] = {
#include RX_INC
};
int main(int argc, char** argv) {
    std::vector<std::string> src;
    for (int i = 1; i < argc; ++i) { std::ifstream f(argv[i]); std::stringstream b; b << f.rdbuf(); src.push_back(b.str()); }
    std::vector<guest::Rx> rx; int with = 0;
    for (const char* p : kP) rx.emplace_back(p), with += !rx.back().must.empty();
    std::atomic<long> bad{0}, hit{0}, ruled{0}, n{0}; std::atomic<size_t> at{0}; std::atomic<long long> ta{0}, tb{0};
    std::vector<std::thread> th;
    for (int k = 0; k < 8; ++k) th.emplace_back([&] { for (size_t i; (i = at++) < src.size();) for (const guest::Rx& r : rx) {
        std::smatch a, b; const auto t0 = std::chrono::steady_clock::now();
        const bool x = std::regex_search(src[i], a, (const std::regex&)r); const auto t1 = std::chrono::steady_clock::now();
        const bool y = guest::rx_search(src[i], b, r); const auto t2 = std::chrono::steady_clock::now();
        ta += (t1 - t0).count(), tb += (t2 - t1).count(); ++n, hit += x, ruled += !r.possible(src[i].data(), src[i].data() + src[i].size());
        bool same = x == y && a.size() == b.size(); if (same && x) for (size_t q = 0; q < a.size(); ++q) same = same && a.position(q) == b.position(q) && a.length(q) == b.length(q);
        if (!same && bad++ < 5) std::printf("DIFFERENT: %s [%s]\n", kP[&r - rx.data()], r.must.c_str()); } });
    for (auto& t : th) t.join();
    std::printf("%zu shaders x %zu patterns (%d with a plain test): %ld searches, %ld matches, %ld ruled out without std::regex, %ld differences; time %.1f s -> %.1f s\n", src.size(), rx.size(), with, n.load(), hit.load(), ruled.load(), bad.load(), ta / 1e9, tb / 1e9);
    return bad != 0;
}
