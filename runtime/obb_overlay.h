// SAART+: the game's OBB as seen by the guest = the owner's OBB with an add-on zip merged in (guest_io.cpp).
//
// The game reads one OBB (the path comes from the Java side) and parses the zip itself, so new files (converted Vita
// racers, tracks, data tables) have to appear inside that zip. Nothing is copied or rewritten on disk: the view is
//   [0, A)        the owner's OBB up to its central directory (all its local entries, untouched)
//   [A, A + B)    the add-on zip up to its central directory
//   [A + B, end)  a new central directory + end record: every OBB entry, except those the add-on replaces (same name),
//                 then the add-on's entries with their offsets moved by A.
// No add-on file (or one that cannot be merged) = the plain OBB, exactly as before. 32-bit zips only (no zip64);
// the merged size must stay under 4 GiB.
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace guest {

class ObbView {
public:
    // The merged view of `obb` and `addon`, or nullptr when there is nothing to merge or it fails (logged).
    static std::shared_ptr<ObbView> open(const std::string& obb, const std::string& addon);
    virtual ~ObbView() = default;
    virtual uint64_t size() const = 0;
    virtual size_t read(uint64_t pos, void* dst, size_t n) = 0;  // thread-safe
};

// A stored (uncompressed) file of the add-on zip by its entry name (host-side data, e.g. data/hd/saartplus/...).
bool addon_read(const std::string& name, std::vector<uint8_t>& out);
// Whether the zip at a path lists a file (only its directory is read).
bool zip_lists(const std::string& path, const std::string& name);

// Bytes the game has read from the merged OBB so far (the loading bar).
uint64_t obb_bytes_read();

// The view for the configured OBB and add-on (HostConfig::addon_file), built once; nullptr = use the plain OBB.
std::shared_ptr<ObbView> obb_view(const std::string& obb_host_path);

}  // namespace guest
