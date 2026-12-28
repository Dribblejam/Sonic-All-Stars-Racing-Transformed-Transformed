// iOS platform layer: declarations shared by the .mm files.
//
// Files (in the app's Documents folder, visible in the Files app and Finder):
//   Documents/original/game.apk                                   owner's APK (assets)
//   Documents/original/lib/armeabi-v7a/libASN_App_Android_10_Unity.so   extracted from the APK on import
//   Documents/original/obb/<name>.obb                              owner's OBB
//   Documents/userdata/                                           the game's writable files (saves, caches)
//   Documents/logs/                                               session log, crash and hang reports
// Nothing from the game is bundled with the app; the owner imports their own copies at first launch.
#pragma once

#include <string>
#include <vector>

namespace ios {

std::string documents_dir();
std::string original_dir();   // Documents/original
std::string lib_path();       // the game library inside original_dir
std::string userdata_dir();   // HostConfig::run_dir
std::string logs_dir();
// ios_profiler.mm: game-thread sampling. Always: slow racing frames against all racing frames -> logs/hitch_profile.txt
// and a [prof] line per slow frame; with the performance log (full) also the session's PC totals -> logs/profile.txt.
void start_profiler(bool full);

// What is still missing for a launch (empty = ready). Human-readable items.
std::vector<std::string> missing_files();
// Moves files the user dropped into Documents (Finder / Files app) into the layout above, and extracts
// the library from game.apk if it is not there yet. Returns log lines.
std::vector<std::string> organize_documents();
// Imports one picked file (copy already made by the document picker) into the layout. Returns a log line.
std::string import_file(const std::string& path);

// Platform pieces installed before the game boots
void install_text_rasterizer();   // ios_text.mm (CoreText)
void install_audio_output();      // ios_audio.mm (RemoteIO AudioUnit)
void install_crash_handler();     // ios_crash.mm (signals + guest fatal hook -> Documents/logs/crash_*.txt)
void start_session_log();         // ios_crash.mm: host_log copy to Documents/logs/session.txt
void input_start();               // ios_input.mm: GameController + CoreMotion
void input_poll();                // ios_input.mm: once per display frame (main thread)
void input_set_landscape_left(bool left);  // interface orientation, for accelerometer axes
// ios_edr.mm: HDR display (the game's screen as a half-float Metal texture, shown through our own EDR layer)
void edr_set_layer(void* ca_metal_layer);    // main thread, before the game starts
unsigned edr_screen_texture(int w, int h);   // render thread, context current: the GL texture of the screen (0 = failed)
bool edr_present();                          // render thread, at each swap
unsigned edr_begin_frame(bool copy);
void edr_set_format(bool rgba8);
void edr_set_gain(float gain);         // render thread, after each swap: the GL texture to draw the next frame into

}  // namespace ios
