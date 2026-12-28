// Shared helpers for the import-layer source files (not part of the public runtime API).
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

#include "cpu_state.h"
#include "lifted_rt.h"

namespace guest {

struct ImportDef {
    const char* name;
    void (*fn)(CPUState*);
};

// tables contributed by other import source files
std::vector<ImportDef> sync_imports();    // guest_sync.cpp: pthread mutex/cond/key/once/attr, semaphores
std::vector<ImportDef> thread_imports();  // guest_threads.cpp: pthread_create/join
std::vector<ImportDef> io_imports();      // guest_io.cpp: fds, pipes, files, stdio, dirs, sockets (stubbed), dl*
std::vector<ImportDef> ndk_imports();     // android/ndk.cpp: looper, input, window, config, assets, sensors, activity
std::vector<ImportDef> app_hook_imports();  // android/jni.cpp: JniCallbacks, netplay helpers of the JNI bridge
std::vector<ImportDef> gles_null_imports();  // gles_null.cpp: EGL + GLES2, headless (HostConfig::gl == kNull)
std::vector<ImportDef> gles_host_imports();  // gles_host.cpp: EGL + GLES2 forwarded to the host (kHost)
std::vector<ImportDef> opensl_imports();  // opensl.cpp: slCreateEngine (OpenSL ES over the host audio sink)

// ---- helpers shared by the import source files ----
// Sequential reader of guest variadic arguments.
struct Args {
    CPUState* c;
    bool regs;      // true: AAPCS variadic (core registers from ncrn, then stack); false: va_list memory
    int ncrn;
    uint32_t sp;    // next stack slot (regs mode) / ap (va_list mode)
    uint32_t u32() {
        if (regs && ncrn < 4)
            return c->r[ncrn++];
        uint32_t v = ld32(sp);
        sp += 4;
        return v;
    }
    uint64_t u64() {
        if (regs && ncrn < 4) {
            ncrn += ncrn & 1;
            if (ncrn <= 2) {
                uint64_t v = ((uint64_t)c->r[ncrn + 1] << 32) | c->r[ncrn];
                ncrn += 2;
                return v;
            }
            ncrn = 4;
        }
        sp = (sp + 7) & ~7u;
        uint64_t v = ld64(sp);
        sp += 8;
        return v;
    }
};
// variadic arguments starting at argument word `first`
inline Args reg_args(CPUState* c, int first) {
    return {c, true, first, c->r[13] + (first > 4 ? 4u * (first - 4) : 0u)};
}
inline Args va_args(CPUState* c, uint32_t ap) { return {c, false, 4, ap}; }

// argument word i (AAPCS: r0-r3, then the guest stack)
uint32_t import_arg(CPUState* c, int i);
std::string guest_string(uint32_t p);           // NUL-terminated guest string ("(null)" for 0)
uint32_t guest_malloc(uint32_t size);           // guest heap (0 on exhaustion)
void guest_free(uint32_t p);                    // fatal if p is not a heap block
uint32_t guest_strdup(const std::string& s);    // heap copy with terminator
void set_guest_errno(uint32_t e);
// printf-family formatting of guest arguments: variadic from argument word `first`, or a va_list
std::string guest_format_regs(CPUState* c, uint32_t fmt, int first);
std::string guest_format_va(CPUState* c, uint32_t fmt, uint32_t ap);
uint32_t sl_iid(const std::string& name);  // value of the imported SL_IID_<X> (0 if not imported)
// sscanf-style scan of `in` with guest format and pointer arguments from argument word `first`
int guest_scan(CPUState* c, const std::string& in, uint32_t fmt, int first);
// stdio streams: guest FILE* -> write text (stdout/stderr or an open file); false if not a stream
bool io_write_stream(uint32_t file, const std::string& s);
bool stdio_std_stream(uint32_t file, FILE** out);  // bionic __sF stdout/stderr -> host stream
// thread-safe write to the host console
void host_log(const std::string& s);
// Count a call that got placeholder behaviour (a default value, an error code, a no-op) instead of
// what Android would do. The table is reported by stub_report() (imports.h), ordered by hits.
void stub_hit(const std::string& key);
void overrides_install();  // overrides.cpp: install the HostConfig-selected lifted-function overrides
void settings_screen_install();
void quick_race_install();
void mobile_tour_install();
void mobile_tour_locked_popup(CPUState* c, uint32_t menu);  // runtime/quick_race.cpp                     // runtime/mobile_tour.cpp
bool mobile_tour_is_unlocked();
bool mobile_tour_open();
void mobile_tour_main_menu();
bool mobile_tour_tap();
void mobile_tour_difficulty(CPUState* c, uint32_t screen);
void mobile_tour_event_select();
void mobile_tour_character_select();
void mobile_tour_character_select_ryo(CPUState* c);  // mobile_tour.cpp: Ryo's purchase written as soon as it changes
void quick_race_tap(CPUState* c);  // quick_race.cpp: from the main menu overrides in overrides.cpp
void quick_race_menu(CPUState* c, uint32_t menu);
// autorace.cpp: the automated test race (Documents/autorace.txt; tools/autorace.sh)
void autorace_install();
void autorace_force_triggers(CPUState* c, uint32_t mgr);  // the skipped laps' triggers, once (TriggerPhantomManager::OnUpdate)
void autorace_start_lap(CPUState* c);  // at GO: a test race begun on a later lap (autorace.txt lap=n)
void autorace_main_menu(CPUState* c, uint32_t menu);  // from ciOSMainMenu::PreUpdate
bool quick_race_active();
bool quick_race_test_pole();
void quick_race_ai_player(CPUState* c, uint32_t racer);
void quick_race_ai_back(CPUState* c, uint32_t racer);  // (autorace.cpp: QUICK RACE AI off mid-race - the player drives again)
void autorace_player(CPUState* c, uint32_t racer);    // from the human controls' update
// Frame count (gl_frame_count) of the last race-HUD update (overrides.cpp, HUD::HUDInstance::Update); gles_host.cpp
// clips the HUD to the safe area while it is recent (full widescreen: panels parked past a 16:9 edge stay hidden).
uint64_t race_hud_frame();  // settings_screen.cpp: in-game settings screen (HostConfig::save_value)
// Frame count of the last character-select update that showed a locked character (overrides.cpp); while recent,
// gles_host.cpp draws the 3D scene's opaque draws (the racer and its vehicle; the turntable is blended) black.
uint64_t charselect_silhouette_frame();
// Scene folders switched during the race (overrides.cpp, SeNodeBase::ModifyNodeBaseFlags): the track's table
// (data/hd/saartplus/switch/<folder>.bin: folder hash, on at load; sorted by hash), and whether table entry `group` (1-based)
// is switched on now. Run-time lights tagged with a group (tools/lightbake.py switch_groups) are lit only while it is on.
void set_switch_groups(const std::vector<std::pair<uint32_t, bool>>& table);
bool switch_group_on(int group);
// the lamp gain of the first lighting zone (TRACK_ZONES) holding the point p (x y z), 1 outside every zone (gles_host.cpp)
float zone_lamp_gain(const float* p);
std::string pvs_frame_report();
void water_sem_set(uint32_t a);       // guest_sync.cpp: the water manager's end-of-frame semaphore (timed wait)
uint64_t water_sem_timeouts();         // ... and how often it timed out  // overrides.cpp: the gate checker's sector-test record (gles_host gate_frame_end)
// A text key whose string is s, served by the SiffTextManager::GetString override (settings_screen.cpp).
uint32_t runtime_text(const char* s);

// Give a host function a guest code address (a spare import trampoline). Guest code can call or
// store it like any function pointer (JNI tables, OpenSL vtables, ...). Thread-safe.
uint32_t register_host_function(const std::string& name, void (*fn)(CPUState*));

// guest pthread_t of the calling host thread (allocated on first use)
uint32_t guest_thread_self();
void guest_thread_set_self(uint32_t id);
// run pthread key destructors for the calling thread (on thread exit)
void run_key_destructors(CPUState* c);

// CPU context for a host thread that calls into guest code (own guest stack, created on first use)
CPUState* thread_cpu();
// allocate and map a guest stack; returns its top
uint32_t alloc_guest_stack(uint32_t size);

// allocate host-owned guest memory in the runtime data region (never freed)
uint32_t runtime_alloc(uint32_t size);

[[noreturn]] void import_fatal(CPUState* c, const std::string& msg);

// the game's string hash (lookup2, initval 0x04c11db7; settings_screen.cpp)
uint32_t sumohash(const char* s);

// Linux/bionic errno values used by the import layer
constexpr uint32_t kENOENT = 2, kEBADF = 9, kEAGAIN = 11, kENOMEM = 12, kEACCES = 13, kEEXIST = 17,
                   kENOTDIR = 20, kEISDIR = 21, kEINVAL = 22, kENOSYS = 38, kENOTSOCK = 88,
                   kEAFNOSUPPORT = 97, kENETDOWN = 100;

}  // namespace guest
