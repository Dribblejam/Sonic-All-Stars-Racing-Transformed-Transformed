#include "guest_memory.h"

#include <cstdio>

#include "guest_layout.h"
#include "host_vmem.h"
#include "imports_internal.h"

extern "C" {
uint8_t* g_guest_mem = nullptr;  // used by lifted code (lifted_rt.h); one guest per process
}

namespace guest {

GuestMemory::~GuestMemory() {
    if (guard_)
        host::vmem_release(guard_, guard_size_);
    if (base_)
        host::vmem_release(base_, space_);
}

bool GuestMemory::init(std::string* err, bool force_small) {
    uint32_t probe = 1;
    if (*reinterpret_cast<uint8_t*>(&probe) != 1) {
        *err = "host is not little-endian";
        return false;
    }
    if (host::vmem_page_size() > 0x10000) {
        *err = "host page size larger than 64 KiB is not supported";
        return false;
    }
    static_assert(kMainStackTop <= kSmallSpaceSize && kHeapLimit <= kSmallSpaceSize, "guest layout exceeds 2 GiB");
    if (!force_small)
        base_ = static_cast<uint8_t*>(host::vmem_reserve(kSpaceSize));
    if (base_) {
        space_ = kSpaceSize;
    } else {
        base_ = static_cast<uint8_t*>(host::vmem_reserve(kSmallSpaceSize));
        if (!base_) {
            *err = "failed to reserve 2 GiB of host address space for the guest";
            return false;
        }
        space_ = kSmallSpaceSize;
        // Guard the rest of the 32-bit range as far as the host allows, so stray pointers above 2 GiB fault
        // instead of reaching other host memory.
        for (uint64_t g = kSmallSpaceSize; g >= (64ull << 20) && !guard_; g /= 2) {
            void* p = host::vmem_reserve_at(base_ + kSmallSpaceSize, static_cast<size_t>(g));
            if (p == base_ + kSmallSpaceSize) {
                guard_ = p;
                guard_size_ = g;
            } else if (p) {
                host::vmem_release(p, static_cast<size_t>(g));
            }
        }
        char b[160];
        std::snprintf(b, sizeof b, "[mem] guest space: 2 GiB reservation (4 GiB %s), guard after it: %llu MiB\n",
                      force_small ? "not tried" : "unavailable", (unsigned long long)(guard_size_ >> 20));
        host_log(b);
    }
    g_guest_mem = base_;
    return true;
}

bool GuestMemory::map(uint32_t start, uint32_t size, const std::string& name, std::string* err) {
    std::lock_guard<std::mutex> lk(mu_);
    if (start % kPageSize || size % kPageSize || size == 0) {
        *err = "map: unaligned or empty range for " + name;
        return false;
    }
    uint64_t end = uint64_t(start) + size;
    if (end > space_) {
        *err = "map: range past the guest space for " + name;
        return false;
    }
    for (const Region& r : regions_) {
        if (start < uint64_t(r.start) + r.size && r.start < end) {
            *err = "map: " + name + " overlaps " + r.name;
            return false;
        }
    }
    // Commit whole host pages; a host page may already be committed by a neighbouring region.
    size_t hp = host::vmem_page_size();
    uint64_t cs = align_down(start, static_cast<uint32_t>(hp));
    uint64_t ce = align_up(end, hp);
    if (!host::vmem_commit(base_ + cs, static_cast<size_t>(ce - cs))) {
        *err = "map: host commit failed for " + name;
        return false;
    }
    std::memset(base_ + start, 0, size);
    regions_.push_back({start, size, name});
    return true;
}

bool GuestMemory::protect(uint32_t start, uint32_t size, int prot) {
    size_t hp = host::vmem_page_size();
    uint64_t s = align_up(start, hp);
    uint64_t e = align_down(static_cast<uint32_t>(uint64_t(start) + size), static_cast<uint32_t>(hp));
    if (e <= s)
        return true;
    return host::vmem_protect(base_ + s, static_cast<size_t>(e - s), prot);
}

std::vector<Region> GuestMemory::regions() const {
    std::lock_guard<std::mutex> lk(mu_);
    return regions_;
}

bool GuestMemory::is_mapped(uint32_t addr, uint32_t size) const {
    std::lock_guard<std::mutex> lk(mu_);
    uint64_t end = uint64_t(addr) + size;
    if (last_hit_ < regions_.size() && addr >= regions_[last_hit_].start && end <= uint64_t(regions_[last_hit_].start) + regions_[last_hit_].size) return true;
    for (const Region& r : regions_)
        if (addr >= r.start && end <= uint64_t(r.start) + r.size) {
            last_hit_ = (size_t)(&r - regions_.data());
            return true;
        }
    return false;
}

}  // namespace guest
