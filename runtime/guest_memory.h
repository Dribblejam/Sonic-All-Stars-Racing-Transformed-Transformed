// The guest's 32-bit address space: one 4 GiB host reservation, guest pointer = offset.
// Any 32-bit guest address is inside the reservation, so lifted code needs no bounds checks;
// touching an unmapped page faults on the host.
// Hosts that limit virtual address space (iOS without the extended-virtual-addressing entitlement) get a
// 2 GiB reservation instead: everything the game maps lies below kMainStackTop (0x7F000000), and the space
// after the reservation is covered by the largest PROT_NONE guard that can be placed there.
#pragma once

#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

namespace guest {

struct Region {
    uint32_t start;
    uint32_t size;
    std::string name;
};

class GuestMemory {
public:
    static constexpr uint64_t kSpaceSize = 1ull << 32;
    static constexpr uint64_t kSmallSpaceSize = 1ull << 31;

    GuestMemory() = default;
    ~GuestMemory();
    GuestMemory(const GuestMemory&) = delete;
    GuestMemory& operator=(const GuestMemory&) = delete;

    // force_small: use the 2 GiB layout even if 4 GiB can be reserved (tests)
    bool init(std::string* err, bool force_small = false);
    uint64_t space_size() const { return space_; }

    // Commit [start, start+size) as zeroed read/write memory. Must be guest-page aligned and
    // must not overlap an existing region.
    bool map(uint32_t start, uint32_t size, const std::string& name, std::string* err);
    // Best-effort protection change: only host pages lying entirely inside the range are
    // changed (host pages may be larger than guest pages). Returns false on host failure.
    bool protect(uint32_t start, uint32_t size, int prot);

    bool is_mapped(uint32_t addr, uint32_t size) const;
    std::vector<Region> regions() const;  // snapshot (regions may be added by other threads)

    uint8_t* host(uint32_t addr) { return base_ + addr; }
    const uint8_t* host(uint32_t addr) const { return base_ + addr; }

    // Guest is little-endian, as are all supported hosts (x86-64, arm64).
    uint32_t read32(uint32_t addr) const {
        uint32_t v;
        std::memcpy(&v, base_ + addr, 4);
        return v;
    }
    void write32(uint32_t addr, uint32_t v) { std::memcpy(base_ + addr, &v, 4); }
    void write(uint32_t addr, const void* src, size_t n) { std::memcpy(base_ + addr, src, n); }

private:
    uint8_t* base_ = nullptr;
    uint64_t space_ = 0;
    void* guard_ = nullptr;  // 2 GiB layout: reservation right after the space (may be smaller or absent)
    uint64_t guard_size_ = 0;
    std::vector<Region> regions_;
    mutable size_t last_hit_ = 0;  // (is_mapped: the region that answered last)
    mutable std::mutex mu_;  // guards regions_ and host commits
};

}  // namespace guest
