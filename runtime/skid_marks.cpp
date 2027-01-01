// SAART+: tyre marks on the road, as on the PC (owner, 2026-12-31: "on pc skid marks are left on the ground from racers? possible to add?").
// The mobile game still has the PC's system: every car's wheels feed CarTyreMarks::UpdateWheel, but nothing creates the CarSkidMarks node that
// owns the 150 shared strips and draws them, so the pool is empty. Its constructor puts itself under the scene's root and sets ms_pInstance; the
// destructor clears that again. So: created here when a racing car first updates its marks and there is none.
#include "skid_marks.h"

#include <atomic>
#include <cstdio>


#include "imports.h"
#include "imports_internal.h"
#include "lifted_rt.h"

extern "C" {
void fn_0063139c_orig(CPUState* c);
void fn_00479f98_orig(CPUState* c);
void fn_0046eec0_orig(CPUState* c);
extern void (*override_fn_0046eec0)(CPUState* c);
void fn_00584644_orig(CPUState* c);
extern void (*override_fn_00584644)(CPUState* c);
void fn_00570f9c_orig(CPUState* c);
extern void (*override_fn_00570f9c)(CPUState* c);
extern void (*override_fn_00479f98)(CPUState* c);
extern void (*override_fn_0063139c)(CPUState* c);
extern void (*override_fn_0046f30c)(CPUState* c);
}

namespace guest { namespace skidmarks {
namespace {

constexpr uint32_t kOperatorNew = 0x0034fbc0, kCtor = 0x004778bc, kInstance = 0x00a54a40, kEnable = 0x009937a4, kOnReset = 0x0046e74c;
constexpr uint32_t kAddRenderTask = 0x0046ed7c, kReleaseTask = 0x0047a35c;  // SlRenderer::AddRenderTask<CarSkidMarks>, OnScheduledForDeletionTask
constexpr uint32_t kSize = 0x1c0;  // (the last field the class touches is +0x1a8)

thread_local bool g_drawing = false;
// The node lives on when a race is left, its materials' data does not (a crash drawing them in the next race's loading screen, Mac test 2026-12-31).
// So with the race's world it lets go of them (the class's own render task for its deletion) and rests; it makes them anew in the next race.
std::atomic<bool> g_active{false};

void draw_marks(CPUState* c) {  // CarSkidMarks::OnSceneManager_Task: sets the state and draws the strips, all within
    if (!g_active) { c->r[15] = c->r[14]; return; }
    g_drawing = true;
    fn_00479f98_orig(c);
    g_drawing = false;
}

// SlFixedSizeBitArray<150>::FindNextSetBit(from). The mobile build's counts the trailing zeros of the low 32 bits only: with the next strip in
// the high half it answers 32 again and again, and the drawing thread never leaves the strips' copy (the 33rd strip in use, seconds into a race).
void find_next_set_bit(CPUState* c) {
    const uint32_t a = c->r[0], from = c->r[1];
    uint32_t r = 150;
    for (uint32_t w = from / 64; w < 3; ++w) {
        uint64_t v = ld64(a + 8 * w);
        if (w == from / 64) v &= ~0ull << (from % 64);
        if (v) { r = 64 * w + (uint32_t)__builtin_ctzll(v); break; }
    }
    c->r[0] = r < 150 ? r : 150;
    c->r[15] = c->r[14];
}

void on_render(CPUState* c) {  // CarSkidMarks::OnRender, once a frame: hands the new points to the drawing thread
    if (g_active) fn_0046eec0_orig(c);
    else c->r[15] = c->r[14];
}

void destroy_game_world(CPUState* c) {  // RaceHandler::DestroyGameWorld
    if (const uint32_t o = ld32(kInstance); o && g_active.exchange(false)) {
        const CPUState saved = *c;
        guest_invoke(c, kAddRenderTask, {o, kReleaseTask, 0, 0, 0});  // (after the points already on their way: the tasks run in order)
        *c = saved;
        host_log("[skid] tyre marks let go with the race\n");
    }
    fn_00584644_orig(c);
}

void update_skid_marks(CPUState* c) {  // VehicleModel::UpdateSkidMarks(float)
    if (ld8(kEnable) && !ld32(kInstance)) {
        const CPUState saved = *c;
        const uint32_t p = guest_invoke(c, kOperatorNew, {kSize});
        for (uint32_t k = 0; k < kSize; k += 4) st32(p + k, 0);
        guest_invoke(c, kCtor, {p, 1});
        char b[96];
        std::snprintf(b, sizeof b, "[skid] tyre marks created (%08x, instance %08x)\n", p, ld32(kInstance));
        host_log(b);
        *c = saved;
        g_active = true;
    } else if (ld8(kEnable) && !g_active) {  // the next race
        const CPUState saved = *c;
        for (uint32_t k = 0; k < 24; k += 4) st32(ld32(kInstance) + 0x98 + k, 0);  // (the strips to draw: none)
        guest_invoke(c, kOnReset, {ld32(kInstance)});
        *c = saved;
        g_active = true;
        host_log("[skid] tyre marks back for a new race\n");
    }
    fn_0063139c_orig(c);
}

// Racer::resetSkidMarks, for each racer as a race is set up (a restart too): it hands its strips back to the pool, but those drawn stay on the
// road, never faded again. All cleared here: CarSkidMarks::OnReset.
void reset_skid_marks(CPUState* c) {
    fn_00570f9c_orig(c);
    if (const uint32_t o = ld32(kInstance); o && g_active) {
        const CPUState saved = *c;
        guest_invoke(c, kOnReset, {o});
        *c = saved;
    }
}

}  // namespace

bool drawing() { return g_drawing; }

void install() {
    override_fn_0063139c = update_skid_marks, override_fn_00570f9c = reset_skid_marks, override_fn_00584644 = destroy_game_world;
    override_fn_0046eec0 = on_render, override_fn_00479f98 = draw_marks, override_fn_0046f30c = find_next_set_bit;
}

} }  // namespace guest::skidmarks
