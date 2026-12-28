// std::map / std::set by GL object name, with the lookup answered from a table indexed by the name (2026-12-24, the optimisation pass: our draw hooks do well over a
// hundred lookups by the current program a draw, each a walk down a tree). Contents, order of iteration and the stability of references are std::map's own;
// names of 65536 and more (none seen) go through the tree. The base is private so that nothing can change it behind the table's back.
#pragma once
#include <cstdint>
#include <initializer_list>
#include <map>
#include <set>
#include <utility>
#include <vector>

namespace guest {

template <class V> class NameMap : private std::map<uint32_t, V> {
    using B = std::map<uint32_t, V>;
    static constexpr uint32_t kMax = 1u << 16;
    struct E { typename B::iterator it{}; bool on = false; };
    std::vector<E> t_;
    void note(typename B::iterator it) {
        const uint32_t k = it->first;
        if (k >= kMax) return;
        if (k >= t_.size()) t_.resize(k + 64 < kMax ? k + 64 : kMax);
        t_[k].it = it, t_[k].on = true;
    }
    void rebuild() {
        t_.clear();
        for (auto it = B::begin(); it != B::end(); ++it) note(it);
    }
    void drop(uint32_t k) { if (k < t_.size()) t_[k].on = false; }

public:
    using typename B::const_iterator;
    using typename B::iterator;
    using typename B::key_type;
    using typename B::mapped_type;
    using typename B::value_type;
    using B::begin;
    using B::empty;
    using B::end;
    using B::size;
    NameMap() = default;
    NameMap(std::initializer_list<value_type> l) : B(l) { rebuild(); }
    NameMap(const NameMap& o) : B(o) { rebuild(); }
    NameMap& operator=(const NameMap& o) {
        if (this != &o) B::operator=(o), rebuild();
        return *this;
    }
    iterator find(uint32_t k) {
        if (k < t_.size()) return t_[k].on ? t_[k].it : B::end();
        return k < kMax ? B::end() : B::find(k);
    }
    const_iterator find(uint32_t k) const {
        if (k < t_.size()) return t_[k].on ? const_iterator(t_[k].it) : B::end();
        return k < kMax ? B::end() : B::find(k);
    }
    size_t count(uint32_t k) const { return find(k) != B::end() ? 1 : 0; }
    V& at(uint32_t k) { return B::at(k); }
    const V& at(uint32_t k) const { return B::at(k); }
    V& operator[](uint32_t k) {
        auto it = find(k);
        if (it == B::end()) it = B::try_emplace(k).first, note(it);
        return it->second;
    }
    template <class... A> std::pair<iterator, bool> emplace(A&&... a) {
        auto r = B::emplace(std::forward<A>(a)...);
        if (r.second) note(r.first);
        return r;
    }
    template <class... A> std::pair<iterator, bool> try_emplace(uint32_t k, A&&... a) {
        auto r = B::try_emplace(k, std::forward<A>(a)...);
        if (r.second) note(r.first);
        return r;
    }
    std::pair<iterator, bool> insert(const value_type& v) {
        auto r = B::insert(v);
        if (r.second) note(r.first);
        return r;
    }
    size_t erase(uint32_t k) { return drop(k), B::erase(k); }
    iterator erase(iterator it) { return drop(it->first), B::erase(it); }
    void clear() {
        for (auto& kv : *static_cast<B*>(this)) drop(kv.first);
        B::clear();
    }
};

class NameSet : private std::set<uint32_t> {
    using B = std::set<uint32_t>;
    static constexpr uint32_t kMax = 1u << 16;
    std::vector<uint8_t> t_;
    void note(uint32_t k) {
        if (k >= kMax) return;
        if (k >= t_.size()) t_.resize(k + 256 < kMax ? k + 256 : kMax, 0);
        t_[k] = 1;
    }

public:
    using B::begin;
    using B::const_iterator;
    using B::empty;
    using B::end;
    using B::iterator;
    using B::size;
    using B::value_type;
    NameSet() = default;
    NameSet(std::initializer_list<uint32_t> l) : B(l) { for (uint32_t k : l) note(k); }
    size_t count(uint32_t k) const { return k < t_.size() ? t_[k] : k < kMax ? 0 : B::count(k); }
    iterator find(uint32_t k) const { return count(k) ? B::find(k) : B::end(); }
    std::pair<iterator, bool> insert(uint32_t k) { return note(k), B::insert(k); }
    size_t erase(uint32_t k) {
        if (k < t_.size()) t_[k] = 0;
        return B::erase(k);
    }
    iterator erase(iterator it) {
        if (*it < t_.size()) t_[*it] = 0;
        return B::erase(it);
    }
    void clear() {
        for (uint32_t k : *static_cast<B*>(this)) if (k < t_.size()) t_[k] = 0;
        B::clear();
    }
};

}  // namespace guest
