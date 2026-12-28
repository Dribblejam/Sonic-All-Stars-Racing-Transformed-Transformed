// The race loading screen's bar on real progress (owner, 2026-12-23: "The loading screen has become desynced with the game. It shoots up and finishes
// quick but the game still loads for a while after"). The game fills it over the screen's minimum time (ours 1 s, made when a load took 5; the
// PC-environment tracks take 15 - 20 s). Here: bytes read from the game's files since the screen opened, placed on the same track's last load (its
// bytes at each 1/N of its time), so work without reads (shaders, setting up) counts too; within the stretch the bytes allow, the time. Never full
// before the race data is ready, never backwards. A track not loaded before: time against the latest load of any track (17 s at first), slowing
// towards the end. Pure (no guest, no GL): tested offline.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

namespace guest {
struct LoadBar {
    static constexpr int N = 40;
    static constexpr float kTop = 0.97f;  // until the data is ready
    struct Curve { float secs = 0; std::vector<double> bytes; };  // bytes[i] at time secs * i / N
    std::map<std::string, Curve> known;
    std::string track, last_any;
    std::vector<std::pair<float, double>> seen;  // this load: (s, bytes)
    float shown = 0, last_t = 0;
    bool ready = false;

    void read_file(const std::string& path) {
        std::ifstream f(path);
        for (std::string line; std::getline(f, line);) {
            std::istringstream s(line);
            std::string name;
            Curve c;
            if (!(s >> name >> c.secs) || !(c.secs > 0.5f && c.secs < 600)) continue;
            for (double b; s >> b;) c.bytes.push_back(b);
            if ((int)c.bytes.size() != N + 1 || !std::is_sorted(c.bytes.begin(), c.bytes.end())) continue;
            known[name] = c;
            last_any = name;
        }
    }
    void write_file(const std::string& path) const {  // the latest load last
        const std::string tmp = path + ".tmp";
        {
            std::ofstream f(tmp);
            const auto put = [&](const std::string& n, const Curve& c) {
                f << n << ' ' << c.secs;
                for (double b : c.bytes) f << ' ' << (long long)b;
                f << '\n';
            };
            for (const auto& k : known) if (k.first != last_any) put(k.first, k.second);
            const auto l = known.find(last_any);
            if (l != known.end()) put(l->first, l->second);
            if (!f) return;
        }
        std::rename(tmp.c_str(), path.c_str());
    }
    void start() { track.clear(), seen.clear(), shown = last_t = 0, ready = false; }
    float target(float t, double b) const {
        const auto it = known.find(track);
        if (it == known.end()) {
            const auto any = known.find(last_any);
            const float x = t / (any != known.end() ? any->second.secs : 17.0f);
            return x < 0.8f ? x : 0.8f + (kTop - 0.8f) * (1.0f - std::exp(-(x - 0.8f) / (kTop - 0.8f)));
        }
        const Curve& c = it->second;
        const double eps = c.bytes[N] * 0.005;
        int lo = 0, hi = N;
        while (lo < N && c.bytes[lo + 1] <= b - eps) ++lo;
        while (hi > 0 && c.bytes[hi - 1] > b + eps) --hi;
        return std::min(std::clamp(t / c.secs, (float)lo / N, (float)std::max(hi, lo) / N), kTop);
    }
    float update(float t, double b, bool is_ready) {  // -> the bar, 0 - 1
        if (ready) return shown = 1.0f;
        seen.emplace_back(t, b);
        if (is_ready) {
            ready = true;
            return shown = 1.0f;
        }
        const float dt = std::clamp(t - last_t, 0.0f, 0.1f);
        last_t = t;
        return shown = std::max(shown, shown + (target(t, b) - shown) * std::min(1.0f, dt * 5.0f));
    }
    bool learn() {  // after the load: this track's curve
        if (track.empty() || seen.size() < 5 || seen.back().first < 0.5f) return false;
        Curve c;
        c.secs = seen.back().first;
        size_t k = 0;
        for (int i = 0; i <= N; ++i) {
            const float t = c.secs * i / N;
            while (k + 1 < seen.size() && seen[k + 1].first < t) ++k;
            const auto &p = seen[k], &q = seen[std::min(k + 1, seen.size() - 1)];
            const float f = q.first > p.first ? std::clamp((t - p.first) / (q.first - p.first), 0.0f, 1.0f) : 0.0f;
            c.bytes.push_back(std::floor(p.second + (q.second - p.second) * f));
        }
        known[track] = c, last_any = track;
        return true;
    }
};
}  // namespace guest
