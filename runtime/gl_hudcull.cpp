// Race HUD panels parked off the screen (see gl_hudcull.h).
#include "prog_map.h"
#include "gl_hudcull.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>

#include "gl_bridge.h"
#include "host_config.h"
#include "imports_internal.h"

#if defined(_WIN32) && !defined(_WIN64)
#define HC_CALL __stdcall
#else
#define HC_CALL
#endif

namespace guest {
namespace hudcull {
namespace {

typedef uint32_t U;
typedef int32_t I;

#define HC_FUNCS(X)                                                      \
    X(I, glGetAttribLocation, (U, const char*))                          \
    X(I, glGetUniformLocation, (U, const char*))                         \
    X(void, glGetIntegerv, (U, I*))                                      \
    X(void, glGetVertexAttribiv, (U, U, I*))                             \
    X(void, glGetVertexAttribPointerv, (U, U, void**))

struct Gl {
#define DECL(ret, name, args) ret(HC_CALL* name) args = nullptr;
    HC_FUNCS(DECL)
#undef DECL
} gl;
bool g_ok = false;

struct Prog {
    I pos = -1, world = -1, vp = -1, flip = -1;
    float world_rows[12] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0};
    float vp_m[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
    float flip_v[4] = {1, 1, 1, 1};
};
NameMap<Prog> g_progs;
U g_cur = 0;
uint64_t g_draws = 0, g_skipped = 0, g_quads_out = 0, g_unreadable = 0, g_covered = 0;
// screen boxes of the panels skipped this frame: what is drawn on them afterwards (their text) goes too
// (only the few draws right after the panel: its own text follows it. A notification sliding in later in the frame
// across a parked panel's spot was hidden with it, and replayed its sound while it never showed - owner, 2026-10-28)
struct Box { float x0, y0, x1, y1; uint64_t at; };
std::vector<Box> g_parked;
uint64_t g_parked_frame = 0;
constexpr uint64_t kTextDraws = 6;  // draws after a parked panel still counted as its text
bool inside_parked(float x0, float y0, float x1, float y1);

bool inside_parked(float x0, float y0, float x1, float y1) {
    for (const Box& b : g_parked)
        if (g_draws - b.at <= kTextDraws && x0 >= b.x0 - 4 && x1 <= b.x1 + 4 && y0 >= b.y0 - 4 && y1 <= b.y1 + 4) return true;
    return false;
}

struct Round { float x0, y0, x1, y1; };
std::vector<Round> g_round, g_round_before;  // the round touch buttons on the right, this frame's and the last one's
uint64_t g_round_frame = 0;
bool on_round(const std::vector<Round>& v, float x, float y) {  // on a button or just past its rim
    for (const Round& b : v) {
        const float mx = 0.2f * (b.x1 - b.x0), my = 0.2f * (b.y1 - b.y0);
        if (x > b.x0 - mx && x < b.x1 + mx && y > b.y0 - my && y < b.y1 + my) return true;
    }
    return false;
}

// vertex -> viewport pixel, as the HUD shader: world = gWorld rows . (p, 1); clip = (world, 1) * VP * flip
bool project(const Prog& p, const float* v, const I vp[4], float& x, float& y) {
    float w[3];
    for (int r = 0; r < 3; ++r)
        w[r] = p.world_rows[r * 4] * v[0] + p.world_rows[r * 4 + 1] * v[1] + p.world_rows[r * 4 + 2] * v[2] + p.world_rows[r * 4 + 3];
    float c[4];
    for (int j = 0; j < 4; ++j)
        c[j] = (w[0] * p.vp_m[j * 4] + w[1] * p.vp_m[j * 4 + 1] + w[2] * p.vp_m[j * 4 + 2] + p.vp_m[j * 4 + 3]) * p.flip_v[j];
    if (!(c[3] > 1e-6f || c[3] < -1e-6f)) return false;
    x = vp[0] + (c[0] / c[3] * 0.5f + 0.5f) * vp[2];
    y = vp[1] + (c[1] / c[3] * 0.5f + 0.5f) * vp[3];
    return true;
}

}  // namespace

void init(void* (*get_proc)(const char*)) {
    if (!get_proc) return;
    bool all = true;
#define LOAD(ret, name, args)                                                     \
    gl.name = reinterpret_cast<ret(HC_CALL*) args>(get_proc(#name));             \
    if (!gl.name) all = false;
    HC_FUNCS(LOAD)
#undef LOAD
    g_ok = all;
}

void program_linked(U prog) {
    if (!g_ok) return;
    Prog p;
    p.pos = gl.glGetAttribLocation(prog, "a_position");
    p.world = gl.glGetUniformLocation(prog, "gWorld.col");
    if (p.world < 0) p.world = gl.glGetUniformLocation(prog, "gWorld.col[0]");
    p.vp = gl.glGetUniformLocation(prog, "gViewProjection");
    p.flip = gl.glGetUniformLocation(prog, "dmr_BufferFlip");
    g_progs[prog] = p;
}
void use_program(U prog) { g_cur = prog; }
void uniform4fv(I loc, I count, const float* v) {
    if (!g_ok || loc < 0 || count < 1 || !v) return;
    auto it = g_progs.find(g_cur);
    if (it == g_progs.end()) return;
    Prog& p = it->second;
    if (p.world >= 0 && loc >= p.world && loc < p.world + 3) {
        int first = loc - p.world;
        for (int i = 0; i < count && first + i < 3; ++i) std::memcpy(p.world_rows + 4 * (first + i), v + 4 * i, 16);
    } else if (loc == p.flip) {
        std::memcpy(p.flip_v, v, 16);
    }
}
void uniform_matrix4(I loc, I count, const float* v) {
    if (!g_ok || loc < 0 || count < 1 || !v) return;
    auto it = g_progs.find(g_cur);
    if (it != g_progs.end() && loc == it->second.vp) std::memcpy(it->second.vp_m, v, 64);
}

static char g_note[160] = "";
const char* last_note() { return g_note; }
static void note_box(const char* what, float x0, float y0, float x1, float y1, int dropped, int quads) {
    std::snprintf(g_note, sizeof g_note, "%s, %d of %d quads off, box %.0f,%.0f .. %.0f,%.0f", what, dropped, quads, x0, y0, x1, y1);
}
bool filter(U mode, I count, U index_type, I first, const void* index_ptr, std::vector<uint16_t>& indices, bool& filtered,
            std::vector<uint8_t>* touch) {
    filtered = false;
    if (touch) touch->clear();
    std::snprintf(g_note, sizeof g_note, "not checked (not quads / no position)");
    if (!g_ok || mode != 4 || count < 6 || count % 6 != 0) return true;  // triangles in quads only
    auto it = g_progs.find(g_cur);
    if (it == g_progs.end() || it->second.pos < 0) return true;
    const Prog& p = it->second;
    U loc = (U)p.pos;
    I enabled = 0, vbo = 0, size = 0, type = 0, stride = 0;
    gl.glGetVertexAttribiv(loc, 0x8622, &enabled);
    gl.glGetVertexAttribiv(loc, 0x889F, &vbo);
    gl.glGetVertexAttribiv(loc, 0x8623, &size);
    gl.glGetVertexAttribiv(loc, 0x8625, &type);
    gl.glGetVertexAttribiv(loc, 0x8624, &stride);
    void* base = nullptr;
    gl.glGetVertexAttribPointerv(loc, 0x8645, &base);
    if (!enabled || vbo || !base || type != 0x1406 || size < 2 || (index_type && !index_ptr) ||
        (index_type && index_type != 0x1403 && index_type != 0x1405)) {
        ++g_unreadable;
        std::snprintf(g_note, sizeof g_note, "kept (positions not readable)");
        return true;  // buffer object or another format: cannot see the positions
    }
    const int vstride = stride ? stride : size * 4;
    I vp[4];
    gl.glGetIntegerv(0x0BA2, vp);
    auto index_at = [&](int k) -> uint32_t {
        if (!index_type) return (uint32_t)(first + k);
        return index_type == 0x1403 ? ((const uint16_t*)index_ptr)[k] : ((const uint32_t*)index_ptr)[k];
    };
    if (gl_frame_count() != g_parked_frame) g_parked.clear(), g_parked_frame = gl_frame_count();
    const int quads = count / 6;
    // Touch buttons, a quad at a time (owner, 2026-12-26: faded by screen area, the joystick's knob and the item arrows were cut
    // where they left it): the round controls are 0.215 x 0.215 cells of the HUD's texture, wherever they are dragged; what lies on
    // the ones on the right (icons, the pause sign) goes by its centre; WRONG WAY! and name tags beside them stay.
    const uint8_t* uvs = nullptr;
    int uvstride = 0;
    if (touch) {
        const I tl = gl.glGetAttribLocation(g_cur, "a_texcoord0");
        I tt = 0, tb = 0, ts = 0;
        void* tp = nullptr;
        if (tl >= 0) {
            gl.glGetVertexAttribiv((U)tl, 0x8625, &tt), gl.glGetVertexAttribiv((U)tl, 0x889F, &tb), gl.glGetVertexAttribiv((U)tl, 0x8624, &ts);
            gl.glGetVertexAttribPointerv((U)tl, 0x8645, &tp);
        }
        if (!tb && tt == 0x1406) uvs = (const uint8_t*)tp, uvstride = ts ? ts : 8;
    }
    std::vector<uint8_t> button((size_t)(touch ? quads : 0), 0);
    std::vector<uint8_t> keep((size_t)quads, 1);
    float bx0 = 1e30f, by0 = 1e30f, bx1 = -1e30f, by1 = -1e30f;
    int dropped = 0;
    uint32_t max_index = 0;
    for (int q = 0; q < quads; ++q) {
        float sx = 0, sy = 0, qx0 = 1e30f, qy0 = 1e30f, qx1 = -1e30f, qy1 = -1e30f;
        int n = 0;
        for (int k = 0; k < 6; ++k) {
            uint32_t idx = index_at(q * 6 + k);
            max_index = idx > max_index ? idx : max_index;
            const float* v = (const float*)((const uint8_t*)base + (size_t)idx * (size_t)vstride);
            float pos[3] = {v[0], v[1], size >= 3 ? v[2] : 0.0f}, x, y;
            if (!project(p, pos, vp, x, y)) continue;
            sx += x, sy += y, ++n;
            qx0 = x < qx0 ? x : qx0, qy0 = y < qy0 ? y : qy0, qx1 = x > qx1 ? x : qx1, qy1 = y > qy1 ? y : qy1;
            bx0 = x < bx0 ? x : bx0, by0 = y < by0 ? y : by0, bx1 = x > bx1 ? x : bx1, by1 = y > by1 ? y : by1;
        }
        if (!n) continue;
        float cx = sx / n, cy = sy / n;
        if (touch) {
            const float x = (cx - vp[0]) / (float)vp[2], y = (cy - vp[1]) / (float)vp[3];
            bool b = false;
            if (uvs) {
                float u0 = 9, v0 = 9, u1 = -9, v1 = -9;
                for (int k = 0; k < 6; ++k) {
                    const float* f = (const float*)(uvs + (size_t)index_at(q * 6 + k) * (size_t)uvstride);
                    u0 = std::min(u0, f[0]), v0 = std::min(v0, f[1]), u1 = std::max(u1, f[0]), v1 = std::max(v1, f[1]);
                }
                b = u1 - u0 > 0.213f && u1 - u0 < 0.217f && v1 - v0 > 0.213f && v1 - v0 < 0.217f && v0 > 0.23f;
                // the item arrows, which slide away from their button: cell 0.8635,0.3635 .. 0.9871,0.4382
                b = b || (std::fabs(u0 - 0.8635f) < 0.002f && std::fabs(v0 - 0.3635f) < 0.002f && std::fabs(u1 - 0.9871f) < 0.002f && std::fabs(v1 - 0.4382f) < 0.002f);
            }
            if (gl_frame_count() != g_round_frame) g_round_before.swap(g_round), g_round.clear(), g_round_frame = gl_frame_count();
            if (b && x > 0.6f && g_round.size() < 64) g_round.push_back({qx0, qy0, qx1, qy1});
            if (!b && x > 0.6f && (y < 0.6f || y > 0.75f)) b = on_round(g_round, cx, cy) || on_round(g_round_before, cx, cy);
            button[(size_t)q] = b;
        }
        // off: the centre off the screen and under 8% of the screen's width or height of it on the screen (owner,
        // 2026-11-08: the race notification banner is one quad 2690 px wide on a 2034 px screen; mid-slide its centre was
        // off while it covered two thirds of the screen, so it was hidden and only its sound came - '[hud] hidden panel'
        // box 690,195 .. 3379,384; a parked panel shows ~4% of itself)
        const float vis_w = std::min(qx1, (float)(vp[0] + vp[2])) - std::max(qx0, (float)vp[0]);
        const float vis_h = std::min(qy1, (float)(vp[1] + vp[3])) - std::max(qy0, (float)vp[1]);
        // (2026-11-09: also against the quad's own size: the notification strip is 100 px tall, under 8% of the screen's
        // height even fully on it, so it counted as off whenever its centre was past the edge - box 1482,967 .. 2891,1067
        // hidden with 552 px of it on the screen, and its text after it as text on a parked panel)
        const float qw = qx1 - qx0, qh = qy1 - qy0;
        const bool mostly_off = vis_w < std::min(0.08f * (float)vp[2], 0.5f * qw) || vis_h < std::min(0.08f * (float)vp[3], 0.5f * qh);
        if (((cx < vp[0] || cx > vp[0] + vp[2] || cy < vp[1] || cy > vp[1] + vp[3]) && mostly_off) || inside_parked(qx0, qy0, qx1, qy1))
            keep[(size_t)q] = 0, ++dropped;
    }
    ++g_draws;
    bool ok = true;
    float cx = 0.5f * (bx0 + bx1), cy = 0.5f * (by0 + by1);
    // the draw as a whole (a text string, a panel) is parked off the screen only when every quad of it is: the HUD
    // batches several elements per draw, and a notification on screen batched with a parked panel was skipped with
    // it when the batch's box centre fell off the screen (owner, 2026-10-28: sounds without their notification on
    // Samba Studios); such a draw keeps its on-screen quads (the per-quad filter below)
    const bool all_out = quads > 0 && dropped == quads;
    note_box("kept", bx0, by0, bx1, by1, dropped, quads);
    if (bx1 >= bx0 && all_out && (cx < vp[0] || cx > vp[0] + vp[2] || cy < vp[1] || cy > vp[1] + vp[3])) {
        ++g_skipped;
        ok = false;
        if (g_parked.size() < 64) g_parked.push_back({bx0, by0, bx1, by1, g_draws});
        note_box("SKIPPED: parked off the screen", bx0, by0, bx1, by1, dropped, quads);
    } else if (bx1 >= bx0 && all_out && inside_parked(bx0, by0, bx1, by1)) {
        ++g_covered;
        ok = false;  // drawn on a parked panel (its text)
        note_box("SKIPPED: on a parked panel", bx0, by0, bx1, by1, dropped, quads);
    } else if (dropped && max_index <= 0xffff) {
        indices.clear();
        for (int q = 0; q < quads; ++q)
            if (keep[(size_t)q])
                for (int k = 0; k < 6; ++k) indices.push_back((uint16_t)index_at(q * 6 + k));
        g_quads_out += (uint64_t)dropped;
        filtered = true;
        if (indices.empty()) ok = false;
        note_box(ok ? "quads left out" : "SKIPPED: every quad left out", bx0, by0, bx1, by1, dropped, quads);
    }
    if (touch && ok) {
        int on = 0, kept = 0;
        for (int q = 0; q < quads; ++q)
            if (!filtered || keep[(size_t)q]) ++kept, on += button[(size_t)q];
        if (on == 0 || on == kept) {
            touch->push_back(on != 0);
        } else if (max_index <= 0xffff) {
            const bool all = !filtered;
            if (all) indices.clear();
            for (int q = 0; q < quads; ++q) {
                if (!all && !keep[(size_t)q]) continue;
                touch->push_back(button[(size_t)q]);
                if (all)
                    for (int k = 0; k < 6; ++k) indices.push_back((uint16_t)index_at(q * 6 + k));
            }
            filtered = true;
        }
    }
    static uint64_t logged_at = 0;
    if (g_draws - logged_at >= 20000 || logged_at == 0) {
        logged_at = g_draws;
        char b[200];
        std::snprintf(b, sizeof b, "[hud] parked panels: %llu race-HUD draws checked, %llu skipped, %llu on parked panels, %llu quads left out, %llu not readable\n",
                      (unsigned long long)g_draws, (unsigned long long)g_skipped, (unsigned long long)g_covered,
                      (unsigned long long)g_quads_out, (unsigned long long)g_unreadable);
        host_log(b);
    }
    return ok;
}

}  // namespace hudcull
}  // namespace guest
