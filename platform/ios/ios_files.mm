// File layout and import of the owner's game files (see ios_platform.h).
#import <Foundation/Foundation.h>

#include "ios_platform.h"
#include "obb_overlay.h"
#include "zip_extract.h"

namespace ios {
namespace {

const char* kLibEntry = "lib/armeabi-v7a/libASN_App_Android_10_Unity.so";

NSString* ns(const std::string& s) { return [NSString stringWithUTF8String:s.c_str()]; }
bool exists(const std::string& p) { return [[NSFileManager defaultManager] fileExistsAtPath:ns(p)]; }
void mkdirs(const std::string& p) {
    [[NSFileManager defaultManager] createDirectoryAtPath:ns(p) withIntermediateDirectories:YES attributes:nil error:nil];
}
std::string lower(std::string s) {
    for (char& c : s) c = (char)tolower((unsigned char)c);
    return s;
}
bool ends_with(const std::string& s, const std::string& suf) {
    return s.size() >= suf.size() && s.compare(s.size() - suf.size(), suf.size(), suf) == 0;
}
std::string basename_of(const std::string& p) {
    size_t k = p.find_last_of('/');
    return k == std::string::npos ? p : p.substr(k + 1);
}
bool move_replace(const std::string& from, const std::string& to, std::string* err) {
    NSFileManager* fm = [NSFileManager defaultManager];
    [fm removeItemAtPath:ns(to) error:nil];
    NSError* e = nil;
    if ([fm moveItemAtPath:ns(from) toPath:ns(to) error:&e]) return true;
    if (err) *err = e ? std::string(e.localizedDescription.UTF8String) : "move failed";
    return false;
}
// (SAART+ was the name until 2026-12-28)
bool is_addon(const std::string& lname) { return lname == "sasrtplus.zip" || lname == "saartplus.zip"; }
bool is_tuning(const std::string& lname) { return lname == "sasrtplus_tune.zip" || lname == "saartplus_tune.zip"; }
bool has_obb() {
    NSArray* items = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:ns(original_dir() + "/obb") error:nil];
    for (NSString* f in items)
        if ([[f.pathExtension lowercaseString] isEqualToString:@"obb"]) return true;
    return false;
}

}  // namespace

std::string documents_dir() {
    NSArray* dirs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES);
    return std::string([dirs.firstObject UTF8String]);
}
std::string original_dir() { return documents_dir() + "/original"; }
std::string lib_path() { return original_dir() + "/" + kLibEntry; }
std::string userdata_dir() { return documents_dir() + "/userdata"; }
std::string logs_dir() { return documents_dir() + "/logs"; }

std::vector<std::string> missing_files() {
    std::vector<std::string> m;
    if (!exists(original_dir() + "/game.apk")) m.push_back("the game's APK (.apk)");
    if (!exists(lib_path())) m.push_back("the game library (extracted from the APK, or libASN_App_Android_10_Unity.so)");
    if (!has_obb()) m.push_back("the game's OBB data file (.obb)");
    return m;
}

std::string import_file(const std::string& path) {
    std::string name = basename_of(path), lname = lower(name), err;
    mkdirs(original_dir() + "/obb");
    mkdirs(original_dir() + "/lib/armeabi-v7a");
    if (ends_with(lname, ".obb")) {
        if (!move_replace(path, original_dir() + "/obb/" + name, &err)) return name + ": " + err;
        return name + ": OBB imported";
    }
    if (ends_with(lname, ".apk")) {
        std::string apk = original_dir() + "/game.apk";
        if (!move_replace(path, apk, &err)) return name + ": " + err;
        if (!app::zip_extract(apk, kLibEntry, lib_path(), &err)) return name + ": APK imported, but the library could not be extracted: " + err;
        return name + ": APK imported, library extracted";
    }
    if (lname == "libasn_app_android_10_unity.so") {
        if (!move_replace(path, lib_path(), &err)) return name + ": " + err;
        return name + ": library imported";
    }
    if (is_tuning(lname)) {  // the tuning files (lighting, grading, tone map), read first (runtime/obb_overlay.cpp)
        if (!move_replace(path, original_dir() + "/SAARTplus_tune.zip", &err)) return name + ": " + err;
        return name + ": SASRT+ tuning files imported";
    }
    if (is_addon(lname)) {  // converted Vita content, merged into the OBB view (runtime/obb_overlay.cpp)
        if (!move_replace(path, original_dir() + "/SAARTplus.zip", &err)) return name + ": " + err;
        // A single zip (tools/single_zip.py) has the tuning files in it; a tuning zip from before would be read ahead of them.
        std::string tune = original_dir() + "/SAARTplus_tune.zip";
        if (exists(tune) && guest::zip_lists(original_dir() + "/SAARTplus.zip", "data/hd/saartplus/tune_build.txt")) {
            [[NSFileManager defaultManager] removeItemAtPath:ns(tune) error:nil];
            return name + ": SASRT+ content imported (tuning files included; the older tuning zip was removed)";
        }
        return name + ": SASRT+ content imported";
    }
    return name + ": not a file this app uses (expected .apk, .obb, SASRTplus.zip, SASRTplus_tune.zip or libASN_App_Android_10_Unity.so)";
}

std::vector<std::string> organize_documents() {
    std::vector<std::string> log;
    NSArray* items = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:ns(documents_dir()) error:nil];
    for (NSString* f in items) {
        std::string name = f.UTF8String, lname = lower(name);
        if (ends_with(lname, ".obb") || ends_with(lname, ".apk") || lname == "libasn_app_android_10_unity.so" ||
            is_addon(lname))
            log.push_back(import_file(documents_dir() + "/" + name));
    }
    // (after the add-on: a tuning zip dropped in together with it is the newer word)
    for (NSString* f in items)
        if (is_tuning(lower(f.UTF8String))) log.push_back(import_file(documents_dir() + "/" + f.UTF8String));
    std::string err;
    if (exists(original_dir() + "/game.apk") && !exists(lib_path())) {
        mkdirs(original_dir() + "/lib/armeabi-v7a");
        log.push_back(app::zip_extract(original_dir() + "/game.apk", kLibEntry, lib_path(), &err)
                          ? "library extracted from game.apk"
                          : "library could not be extracted from game.apk: " + err);
    }
    mkdirs(userdata_dir());
    mkdirs(logs_dir());
    return log;
}

}  // namespace ios
