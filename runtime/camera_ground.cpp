// SAART+: the race camera kept above the ground and the water (owner, 2026-12-27: "the camera clips into the ground very often when landing on
// the ground or water").
// The game keeps the camera's eye about 0.2 over the surface when it comes down on it (SlCameraComponentCollisionInstance: phantom, ray, water),
// but the scene is drawn from a near plane 1.0 ahead, whose low edge is some 0.6 under the eye: it cuts through the road or the sea, and what is
// under them shows. Here, after GameCamera::Update has placed the camera for the frame (so after every blend, shake and played path), the eye and
// the two low corners of the near plane are tested against the track's collision and the water, and the camera is raised by just what is missing,
// still aimed at the same point. Nothing is changed while they have kAhead of room.
#include "camera_ground.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>

#include "gl_bridge.h"
#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" {
void fn_004d95cc_orig(CPUState* c);
extern void (*override_fn_004d95cc)(CPUState* c);
}

namespace guest { namespace camground {
namespace {

// guest addresses = ELF + 0x10000
constexpr uint32_t kRayCast = 0x0071cec4;         // SlCollisionRay::RayCast(from, along, groups, ignored object, max tris, step, materials)
constexpr uint32_t kOnRayHit = 0x004d91e4;        // GameCamera::OnRayHit(result): a surface the camera collides with?
constexpr uint32_t kWaterReset = 0x0042edb8, kWaterBaseReset = 0x0042ed4c;  // WaterSurfaceProperties::InternalReset, ..Base::InternalReset
constexpr uint32_t kWaterAt = 0x0055a7a0;         // Racer::GetWaterProperties(position, distance, WaterSurfaceProperties&)
constexpr uint32_t kSetLocalMatrix = 0x0038e8bc;  // SeInstanceTransformNode::SetLocalMatrix(SlMatrix4 const&)
constexpr uint32_t kOnCustomCollision = 0x004d0520;
constexpr uint32_t kRaceTime = 0x00a6384c + 4;

constexpr float kAbove = 1.6f;    // looked for this far over the lens. Landings dip up to about 1.0; deeper is a pipe's wall or a roof's edge passed (Graffiti City)
constexpr float kMin = 0.12f;     // room always kept
constexpr float kAhead = 0.45f;   // the lift starts with this much left, so it comes in smoothly
constexpr float kWaterExtra = 0.15f;  // (drawn waves stand a little over the game's water height)

struct V { float x, y, z; };
V operator+(V a, V b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
V operator-(V a, V b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
V operator*(V a, float k) { return {a.x * k, a.y * k, a.z * k}; }
float dot(V a, V b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
V cross(V a, V b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
float len(V a) { return std::sqrt(dot(a, a)); }
V unit(V a) { const float l = len(a); return l > 1e-6f ? a * (1 / l) : V{0, 1, 0}; }
float f32(uint32_t a) { const uint32_t u = ld32(a); float f; std::memcpy(&f, &u, 4); return f; }
void put(uint32_t a, float f) { uint32_t u; std::memcpy(&u, &f, 4); st32(a, u); }
V vec(uint32_t a) { return {f32(a), f32(a + 4), f32(a + 8)}; }
void put(uint32_t a, V v, float w) { put(a, v.x), put(a + 4, v.y), put(a + 8, v.z), put(a + 12, w); }

uint32_t g_mem = 0;  // guest scratch: from 0x00, along 0x10, matrix 0x20, water 0x60 (0xb0 bytes), 16-byte aligned
uint32_t g_water_vt = 0, g_water_base_vt = 0;
float g_lift = 0;
struct { uint32_t updates, under_ground, under_water, lifted; float worst; double ms; } g_n{};
int g_event = 0;

// Room between p and the ground under it, along up (negative: p is under it). 'over': a point that is over the ground too (the camera's target):
// a bridge or a roof above both is not the ground.
float ground_room(CPUState* c, uint32_t camera, uint32_t inst, uint32_t ignore, V p, V up, V over) {
    const uint32_t ray = inst + 0x170;
    float top = kAbove;
    for (int k = 0; k < 3 && top > -kAhead; ++k) {
        const V from = p + up * top;
        put(g_mem, from, 1), put(g_mem + 0x10, up * -(top + kAhead + 0.05f), 0);
        if (!guest_invoke(c, kRayCast, {ray, g_mem, g_mem + 0x10, ld32(inst + 0x3b4), ignore, 0, 0, ld32(inst + 8)})) break;
        const uint32_t res = ld32(ray + 0x190);
        if (!res) break;
        const V at = vec(res + 0x30), n = vec(res + 0x40);
        const float room = dot(p - at, up);
        if (dot(n, up) > 0.35f && dot(over - at, n) > 0 && guest_invoke(c, kOnRayHit, {camera, res})) return room;
        top = -room - 0.1f;  // (past this surface)
    }
    return 1e9f;
}

float water_room(CPUState* c, V p, V over, float up_y) {
    const uint32_t w = g_mem + 0x60;
    st32(w, g_water_base_vt), st32(w + 0x50, 0), st32(w + 0x64, 1);  // (as GameCamera::OnCustomCollision builds it)
    guest_invoke(c, kWaterBaseReset, {w});
    st32(w, g_water_vt);
    guest_invoke(c, kWaterReset, {w});
    // (looks down from the position over the distance given, so from over the lens: from under the surface it finds nothing)
    put(g_mem, {p.x, p.y + kAbove, p.z}, 1);
    const float far = kAbove + 1;
    uint32_t d;
    std::memcpy(&d, &far, 4);
    if (!guest_invoke(c, kWaterAt, {g_mem, 0, d, d, d, d, w})) return 1e9f;
    const float y = f32(w + 0x14);
    if (over.y < y - 1.5f) return 1e9f;  // the car is well under this water (a tunnel; a boat's hard landing dips it up to ~0.4)
    return (p.y - y - kWaterExtra) / std::max(up_y, 0.5f);  // (as the ground's: along the camera's up)
}

// The two vtables as OnCustomCollision loads them: [pc + a] + [table offset] + 8, from its own literals
void find_vtables() {
    const uint32_t f = kOnCustomCollision, got = f + 0x2c + 8 + ld32(f + 0xe8);  // add r5, pc, r5 at +0x2c
    g_water_base_vt = ld32(got + ld32(f + 0xec)) + 8;
    g_water_vt = ld32(got + ld32(f + 0xf0)) + 8;
}

void game_camera_update(CPUState* c) {
    const uint32_t self = c->r[0], lr = c->r[14], dtw = c->r[1];
    fn_004d95cc_orig(c);
    float dt;
    std::memcpy(&dt, &dtw, 4);
    const uint32_t index = ld32(self + 0x474), node = ld32(self + 4), info = ld32(self + 0x490);
    if (index > 3 || !node || !info) return;
    const uint32_t chase = ld32(self + 0x440 + 4 * index), inst = chase ? ld32(chase + 0x78) : 0, subject = chase ? ld32(chase + 0x70) : 0;
    if (!inst || !subject || !ld32(inst + 0x3b4)) return;
    const CPUState saved = *c;
    const auto t0 = std::chrono::steady_clock::now();
    if (!g_mem) g_mem = (runtime_alloc(0x130) + 15u) & ~15u, find_vtables();

    const V x = vec(node + 0xc0), y = vec(node + 0xd0), z = vec(node + 0xe0), eye = vec(node + 0xf0), target = vec(info + 0x10);  // looks along -z
    const float fov = f32(node + 0x220), near = gl_scene_near();  // (node +0x228 holds 0.001; 1.0 is drawn)
    const float dist = len(target - eye);
    if (!(fov > 1 && fov < 170) || !(dist > 0.5f && dist < 60)) return;
    const V up = unit(y);  // the camera's own up: it tilts with the slope, so a steep drop needs no more than the road's own distance (and loops, walls)
    const float hy = near * std::tan(fov * 0.00872665f), hx = hy * (float)host_config().width / std::max(host_config().height, 1);

    const uint32_t ray = inst + 0x170, res = ld32(ray + 0x190);  // the game's ray, left as it was found
    uint32_t keep[16], keep_res[32];
    for (int k = 0; k < 16; ++k) keep[k] = ld32(ray + 0x164 + 4 * k);
    for (int k = 0; res && k < 32; ++k) keep_res[k] = ld32(res + 4 * k);
    st32(ray + 0x168, 0);  // (no cached triangle)
    float ground, water;
    auto measure = [&](V e, V cx, V cy, V cz) {  // the eye and the near plane's two low corners
        const V low = e - cz * near - cy * hy;
        ground = water = 1e9f;
        for (const V& p : {e, low - cx * hx, low + cx * hx}) {
            ground = std::min(ground, ground_room(c, self, inst, ld32(subject + 4), p, up, target));
            water = std::min(water, water_room(c, p, target, up.y));
        }
        return std::min(ground, water);
    };
    const float room = measure(eye, x, y, z);
    // room r -> at least kMin, meeting r itself smoothly at kAhead
    const float want = room < kAhead ? kMin + (kAhead - kMin) * std::exp((room - kAhead) / (kAhead - kMin)) - room : 0.0f;
    const float ground0 = ground, water0 = water;
    g_lift = std::max(want / (1 - std::min(near / dist, 0.5f)),  // (aimed down at the target again, the near plane's low edge drops by lift x near / dist)
                      g_lift * std::exp(-std::clamp(dt, 0.0f, 0.1f) * 8.0f));  // up at once, down over about a third of a second
    if (g_lift < 0.002f) g_lift = 0;

    ++g_n.updates;
    if (room < 0) {
        ground0 < water0 ? ++g_n.under_ground : ++g_n.under_water;
        g_n.worst = std::min(g_n.worst, room);
        if (!g_event && g_n.under_ground + g_n.under_water < 400) {
            char b[160];
            std::snprintf(b, sizeof b, "[camground] %s: lens %.2f under at %.2f s, eye %.1f %.1f %.1f, near %.2f\n", ground0 < water0 ? "ground" : "water", -room,
                          f32(kRaceTime), eye.x, eye.y, eye.z, near);
            host_log(b);
        }
        g_event = 20;
    } else if (g_event) --g_event;
    if (g_lift > 0) ++g_n.lifted;
    if (g_n.updates % 1800 == 0) {
        char b[160];
        std::snprintf(b, sizeof b, "[camground] %u updates: under ground %u, under water %u (worst %.2f), lifted %u; %.3f ms each\n", g_n.updates, g_n.under_ground,
                      g_n.under_water, g_n.worst, g_n.lifted, g_n.ms / g_n.updates);
        host_log(b);
    }
    if (g_lift > 0) {
        const V eye2 = eye + up * g_lift;
        // the view turned by the angle between the old and the new direction to the target
        const V a = unit(target - eye), b = unit(target - eye2), axis = cross(a, b);
        const float s = len(axis), co = dot(a, b);
        auto turn = [&](V v) {
            if (s < 1e-5f) return v;
            const V k = axis * (1 / s);
            return v * co + cross(k, v) * s + k * (dot(k, v) * (1 - co));
        };
        const V x2 = turn(x), y2 = turn(y), z2 = turn(z);
        put(g_mem + 0x20, x2, 0), put(g_mem + 0x30, y2, 0), put(g_mem + 0x40, z2, 0), put(g_mem + 0x50, eye2, 1);
        guest_invoke(c, kSetLocalMatrix, {node, g_mem + 0x20});
    }
    for (int k = 0; k < 16; ++k) st32(ray + 0x164 + 4 * k, keep[k]);
    for (int k = 0; res && k < 32; ++k) st32(res + 4 * k, keep_res[k]);

    *c = saved;
    g_n.ms += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    c->r[14] = lr;
}

}  // namespace

void install() { override_fn_004d95cc = game_camera_update; }

} }  // namespace guest::camground
