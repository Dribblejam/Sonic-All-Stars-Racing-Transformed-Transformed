// Guest heap backing malloc/calloc/realloc/free (and STLport's node allocator).
// Metadata lives on the host; the blocks live in guest memory, committed in 1 MiB chunks as the
// heap grows. Best-fit with coalescing. Invalid frees are fatal.
#pragma once

#include <cstdint>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <unordered_map>

#include "guest_memory.h"

namespace guest {

class GuestHeap {
public:
    static constexpr uint32_t kAlign = 16;
    static constexpr uint32_t kChunk = 0x100000;

    bool init(GuestMemory* mem, uint32_t base, uint32_t limit, std::string* err);

    uint32_t alloc(uint32_t size);                 // 0 on exhaustion
    uint32_t realloc(uint32_t ptr, uint32_t size);  // C realloc semantics
    bool free(uint32_t ptr);                       // false if ptr was not allocated (caller reports)
    uint32_t size_of(uint32_t ptr) const;          // 0 if not allocated

    uint64_t bytes_in_use() const { return in_use_; }
    size_t blocks_in_use() const { return used_.size(); }
    // Consistency check for tests: free and used blocks tile [base, top) with no overlap or gap,
    // and no two free blocks are adjacent.
    bool check(std::string* why) const;

private:
    bool grow(uint32_t need);
    void insert_free(uint32_t addr, uint32_t size);
    void erase_free(std::map<uint32_t, uint32_t>::iterator it);

    GuestMemory* mem_ = nullptr;
    uint32_t base_ = 0, limit_ = 0, top_ = 0, committed_ = 0;
    std::map<uint32_t, uint32_t> free_by_addr_;            // addr -> size
    std::set<std::pair<uint32_t, uint32_t>> free_by_size_;  // (size, addr)
    std::unordered_map<uint32_t, uint32_t> used_;          // addr -> size
    uint64_t in_use_ = 0;
    mutable std::mutex mu_;
};

}  // namespace guest
