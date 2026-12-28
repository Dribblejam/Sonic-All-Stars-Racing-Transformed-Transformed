// Which cells of a track the sun / moon never reaches (saartplus_build.py track_darkcells_file; owner, 2026-12-23, Adder's Lair: "Cave might need
// shadow box fix. As shadows draw it dims the lighting of the cave/magma").
// usage: moonshade TRIANGLES.bin OUT.bin CELL SUNX SUNY SUNZ [fill] [box X0 Y0 Z0 X1 Y1 Z1]   (triangles: 9 little-endian floats each, world space; sun: towards the light)
// A cell is dark when no surface sample in it (on the drawn side) sees the light and at least 7 of its 27 volume samples are blocked too.
// fill: also the cells beside a surface with no sample in them, all 27 volume samples blocked (Graveyard Gig: slivers of floor missed - a pool of moonlight in the cellar)
// box: cells only there; what is outside still blocks the light (Egg Hangar: scenery up to 6000 units out)
// OUT: 'DKC1', u32 nx ny nz, f32 min xyz, f32 cell, nx * ny * nz bytes (255 dark, 0 not), x fastest, then z, then y.
#include <cstring>
#include <cstddef>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>
struct V { double x, y, z; };
static V sub(V a, V b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
static V cross(V a, V b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
static double dot(V a, V b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
static V unit(V a) { const double l = std::sqrt(dot(a, a)); return {a.x / l, a.y / l, a.z / l}; }
int main(int argc, char** argv) {
    if (argc != 7 && argc != 8 && argc != 13 && argc != 14) return 2;
    const bool fill = argc == 8 || argc == 14, box = argc >= 13;
    const int bx = argc - 6;
    FILE* f = std::fopen(argv[1], "rb");
    if (!f) return 3;
    std::vector<V> t;
    float q[3];
    while (std::fread(q, 12, 1, f) == 1) t.push_back({q[0], q[1], q[2]});
    std::fclose(f);
    if (t.size() < 3) return 4;
    const double S = std::atof(argv[3]);
    const V L = unit({std::atof(argv[4]), std::atof(argv[5]), std::atof(argv[6])});
    const V U = unit(cross(std::fabs(L.y) > 0.99 ? V{1, 0, 0} : V{0, 1, 0}, L)), W = cross(L, U);
    double u0 = 1e9, u1 = -1e9, w0 = 1e9, w1 = -1e9;
    V lo = {1e9, 1e9, 1e9}, hi = {-1e9, -1e9, -1e9};
    for (const V& p : t) {
        u0 = std::min(u0, dot(p, U)), u1 = std::max(u1, dot(p, U)), w0 = std::min(w0, dot(p, W)), w1 = std::max(w1, dot(p, W));
        lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)}, hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)};
    }
    if (box) lo = {std::atof(argv[bx]), std::atof(argv[bx + 1]), std::atof(argv[bx + 2])}, hi = {std::atof(argv[bx + 3]), std::atof(argv[bx + 4]), std::atof(argv[bx + 5])};
    // the triangles binned on the plane across the light (a point's possible blockers: its bin)
    constexpr double C = 4.0;
    const int nu = (int)((u1 - u0) / C) + 1, nw = (int)((w1 - w0) / C) + 1;
    std::vector<std::vector<uint32_t>> bin((size_t)nu * nw);
    // (MOONSHADE_CASTERS=n in the environment: only the first n triangles block the light, the rest only receive it)
    const char* const only = std::getenv("MOONSHADE_CASTERS");
    const size_t casters = only ? std::min(t.size(), (size_t)std::atoll(only) * 3) : t.size();
    for (size_t i = 0; i + 2 < casters; i += 3) {
        double a0 = 1e9, a1 = -1e9, b0 = 1e9, b1 = -1e9;
        for (int k = 0; k < 3; ++k) {
            const double a = dot(t[i + k], U), b = dot(t[i + k], W);
            a0 = std::min(a0, a), a1 = std::max(a1, a), b0 = std::min(b0, b), b1 = std::max(b1, b);
        }
        for (int y = (int)((b0 - w0) / C); y <= (int)((b1 - w0) / C) && y < nw; ++y)
            for (int x = (int)((a0 - u0) / C); x <= (int)((a1 - u0) / C) && x < nu; ++x) bin[(size_t)y * nu + x].push_back((uint32_t)i);
    }
    auto blocked = [&](V o) {
        const double a = dot(o, U), b = dot(o, W);
        const int x = (int)((a - u0) / C), y = (int)((b - w0) / C);
        if (a < u0 || b < w0 || x >= nu || y >= nw) return false;
        for (uint32_t i : bin[(size_t)y * nu + x]) {
            const V e = sub(t[i + 1], t[i]), h = sub(t[i + 2], t[i]), p = cross(L, h);
            const double k = dot(e, p);
            if (std::fabs(k) < 1e-9) continue;
            const V r = sub(o, t[i]);
            const double u = dot(r, p) / k;
            if (u < 0 || u > 1) continue;
            const V m = cross(r, e);
            const double v = dot(L, m) / k;
            if (v < 0 || u + v > 1) continue;
            if (dot(h, m) / k > 1.0) return true;
        }
        return false;
    };
    const int nx = (int)std::ceil((hi.x - lo.x) / S) + 1, ny = (int)std::ceil((hi.y - lo.y) / S) + 1, nz = (int)std::ceil((hi.z - lo.z) / S) + 1;
    if ((double)nx * ny * nz > 4e6) return 5;
    const size_t N = (size_t)nx * ny * nz;
    std::vector<uint8_t> surf(N), lit(N), dark(N);
    for (size_t i = 0; i + 2 < t.size(); i += 3) {
        const V e = sub(t[i + 1], t[i]), h = sub(t[i + 2], t[i]);
        V n = cross(e, h);
        const double A = std::sqrt(dot(n, n));
        if (A < 1e-6) continue;
        const bool faces = dot(n, L) > 0.0;  // (single-sided meshes, counter-clockwise from the drawn side: one turned away gets no direct light)
        const double sg = 0.6 / A;
        const int m = std::min(60, std::max(1, (int)std::ceil(std::sqrt(std::max(dot(e, e), dot(h, h))) / 3.0)));
        for (int p = 0; p < m; ++p)
            for (int r = 0; r + p < m; ++r) {
                const double b = (p + 0.33) / m, c = (r + 0.33) / m;
                const V o = {t[i].x + e.x * b + h.x * c, t[i].y + e.y * b + h.y * c, t[i].z + e.z * b + h.z * c};
                if (box && (o.x < lo.x || o.y < lo.y || o.z < lo.z || o.x > hi.x || o.y > hi.y || o.z > hi.z)) continue;
                const size_t k = ((size_t)((o.y - lo.y) / S) * nz + (size_t)((o.z - lo.z) / S)) * nx + (size_t)((o.x - lo.x) / S);
                surf[k] = 1;
                if (faces && !lit[k] && !blocked({o.x + n.x * sg, o.y + n.y * sg, o.z + n.z * sg})) lit[k] = 1;
            }
    }
    // (MOONSHADE_AIR: open air tested as well, for what stands or drives there without being in the baked scenery)
    const bool air = std::getenv("MOONSHADE_AIR") != nullptr;
    size_t ns = 0, nd = 0;
    for (int y = 0; y < ny; ++y)
        for (int z = 0; z < nz; ++z)
            for (int x = 0; x < nx; ++x) {
                const size_t k = ((size_t)y * nz + z) * nx + x;
                if (!surf[k] && fill) {
                    bool near = air;
                    for (int i = 0; i < 27 && !near; ++i) {
                        const int a = x + i % 3 - 1, c = y + i / 3 % 3 - 1, e = z + i / 9 - 1;
                        near = a >= 0 && c >= 0 && e >= 0 && a < nx && c < ny && e < nz && surf[((size_t)c * nz + e) * nx + a];
                    }
                    for (int i = 0; i < 27 && near; ++i) near = blocked({lo.x + (x + i % 3 * 0.5) * S, lo.y + (y + i / 3 % 3 * 0.5) * S, lo.z + (z + i / 9 * 0.5) * S});
                    dark[k] = near ? 255 : 0, nd += near;
                    continue;
                }
                if (!surf[k] || lit[k]) { ns += surf[k]; continue; }
                int b = 0;
                for (int i = 0; i < 27; ++i) b += blocked({lo.x + (x + i % 3 * 0.5) * S, lo.y + (y + i / 3 % 3 * 0.5) * S, lo.z + (z + i / 9 * 0.5) * S});
                dark[k] = b >= 7 ? 255 : 0;
                ++ns, nd += dark[k] != 0;
            }
    f = std::fopen(argv[2], "wb");
    if (!f) return 6;
    const uint32_t d[3] = {(uint32_t)nx, (uint32_t)ny, (uint32_t)nz};
    const float g[4] = {(float)lo.x, (float)lo.y, (float)lo.z, (float)S};
    std::fwrite("DKC1", 4, 1, f), std::fwrite(d, 12, 1, f), std::fwrite(g, 16, 1, f), std::fwrite(dark.data(), 1, N, f);
    std::fclose(f);
    std::printf("%dx%dx%d cells, %zu with surface, %zu dark\n", nx, ny, nz, ns, nd);
    return 0;
}
