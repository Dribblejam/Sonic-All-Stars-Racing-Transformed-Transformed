#include "guest_heap.h"

#include <cstring>

namespace guest {

static uint32_t round_up(uint32_t v, uint32_t a) { return (v + a - 1) & ~(a - 1); }

bool GuestHeap::init(GuestMemory* mem, uint32_t base, uint32_t limit, std::string* err) {
    if (base % kChunk || limit % kChunk || limit <= base) {
        *err = "heap range must be chunk aligned";
        return false;
    }
    mem_ = mem;
    base_ = top_ = committed_ = base;
    limit_ = limit;
    return true;
}

bool GuestHeap::grow(uint32_t need) {
    // make [top_, top_ + need) committed
    while (uint64_t(top_) + need > committed_) {
        if (uint64_t(committed_) + kChunk > limit_)
            return false;
        std::string e;
        if (!mem_->map(committed_, kChunk, "heap", &e))
            return false;
        committed_ += kChunk;
    }
    return true;
}

void GuestHeap::insert_free(uint32_t addr, uint32_t size) {
    // coalesce with neighbours
    auto next = free_by_addr_.find(addr + size);
    if (next != free_by_addr_.end()) {
        size += next->second;
        erase_free(next);
    }
    auto it = free_by_addr_.lower_bound(addr);
    if (it != free_by_addr_.begin()) {
        auto prev = std::prev(it);
        if (prev->first + prev->second == addr) {
            addr = prev->first;
            size += prev->second;
            erase_free(prev);
        }
    }
    if (addr + size == top_) {  // give the tail back to the bump region
        top_ = addr;
        return;
    }
    free_by_addr_[addr] = size;
    free_by_size_.insert({size, addr});
}

void GuestHeap::erase_free(std::map<uint32_t, uint32_t>::iterator it) {
    free_by_size_.erase({it->second, it->first});
    free_by_addr_.erase(it);
}

uint32_t GuestHeap::alloc(uint32_t size) {
    std::lock_guard<std::mutex> lk(mu_);
    if (size > 0x40000000u)
        return 0;
    uint32_t n = round_up(size ? size : 1, kAlign);
    uint32_t addr;
    auto fit = free_by_size_.lower_bound({n, 0});
    if (fit != free_by_size_.end()) {
        uint32_t bsize = fit->first;
        addr = fit->second;
        erase_free(free_by_addr_.find(addr));
        if (bsize > n) {
            free_by_addr_[addr + n] = bsize - n;
            free_by_size_.insert({bsize - n, addr + n});
        }
    } else {
        if (!grow(n))
            return 0;
        addr = top_;
        top_ += n;
    }
    used_[addr] = n;
    in_use_ += n;
    return addr;
}

bool GuestHeap::free(uint32_t ptr) {
    std::lock_guard<std::mutex> lk(mu_);
    auto it = used_.find(ptr);
    if (it == used_.end())
        return false;
    uint32_t n = it->second;
    used_.erase(it);
    in_use_ -= n;
    insert_free(ptr, n);
    return true;
}

uint32_t GuestHeap::size_of(uint32_t ptr) const {
    std::lock_guard<std::mutex> lk(mu_);
    auto it = used_.find(ptr);
    return it == used_.end() ? 0 : it->second;
}

uint32_t GuestHeap::realloc(uint32_t ptr, uint32_t size) {
    if (!ptr)
        return alloc(size);
    uint32_t old = size_of(ptr);
    if (!old)
        return 0xFFFFFFFFu;  // caller reports an invalid pointer
    if (size == 0) {
        free(ptr);
        return 0;
    }
    if (round_up(size, kAlign) <= old)
        return ptr;
    uint32_t p = alloc(size);
    if (!p)
        return 0;
    std::memcpy(mem_->host(p), mem_->host(ptr), old);
    free(ptr);
    return p;
}

bool GuestHeap::check(std::string* why) const {
    std::lock_guard<std::mutex> lk(mu_);
    std::map<uint32_t, std::pair<uint32_t, bool>> all;  // addr -> (size, is_free)
    for (auto& kv : free_by_addr_)
        all[kv.first] = {kv.second, true};
    for (auto& kv : used_)
        if (!all.emplace(kv.first, std::make_pair(kv.second, false)).second) {
            *why = "block both used and free";
            return false;
        }
    if (free_by_size_.size() != free_by_addr_.size()) {
        *why = "free indexes disagree";
        return false;
    }
    uint32_t at = base_;
    bool prev_free = false;
    for (auto& kv : all) {
        if (kv.first != at) {
            *why = "gap or overlap in heap";
            return false;
        }
        if (prev_free && kv.second.second) {
            *why = "adjacent free blocks not coalesced";
            return false;
        }
        prev_free = kv.second.second;
        at += kv.second.first;
    }
    if (at != top_) {
        *why = "blocks do not end at top";
        return false;
    }
    if (prev_free) {
        *why = "free block at the top (should be returned)";
        return false;
    }
    return true;
}

}  // namespace guest
