// NameMap / NameSet (runtime/prog_map.h) against std::map / std::set: random operations, contents and order compared.
//   clang++ -std=c++17 -O1 -fsanitize=address -Iruntime runtime/tests/prog_map_test.cpp -o t
#include "prog_map.h"
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string>
#define CK(x) do { if (!(x)) { std::printf("FAIL line %d\n", __LINE__); return 1; } } while (0)
int main() {
    std::mt19937 r(7);
    guest::NameMap<std::string> a; std::map<uint32_t, std::string> b;
    guest::NameSet s; std::set<uint32_t> t;
    for (long i = 0; i < 3000000; ++i) {
        uint32_t k = r() % 300;
        if (r() % 50 == 0) k = 65000 + r() % 1200;  // around the table's end
        const std::string v = std::to_string(r() % 1000);
        switch (r() % 12) {
            case 0: a[k] = v, b[k] = v; break;
            case 1: CK(a.emplace(k, v).second == b.emplace(k, v).second); break;
            case 2: CK(a.insert({k, v}).second == b.insert({k, v}).second); break;
            case 3: CK(a.erase(k) == b.erase(k)); break;
            case 4: { auto x = a.find(k); auto y = b.find(k); if (x != a.end()) { x = a.erase(x), y = b.erase(y); CK((x == a.end()) == (y == b.end())); if (y != b.end()) CK(x->first == y->first); } break; }
            case 5: if (r() % 3000 == 0) a.clear(), b.clear(); break;
            case 6: CK(s.insert(k).second == t.insert(k).second); break;
            case 7: CK(s.erase(k) == t.erase(k)); break;
            case 8: if (r() % 3000 == 0) s.clear(), t.clear(); else if (s.count(k)) s.erase(s.find(k)), t.erase(k); break;
            case 9: if (r() % 3000 == 0) { guest::NameMap<std::string> c = a; a[k] = "z", b[k] = "z"; a = c; b = {c.begin(), c.end()}; } break;
            default: break;
        }
        const auto x = a.find(k); const auto y = b.find(k);
        CK((x == a.end()) == (y == b.end()) && a.count(k) == b.count(k) && s.count(k) == t.count(k) && (s.find(k) == s.end()) == (t.find(k) == t.end()));
        if (y != b.end()) CK(x->first == k && x->second == y->second);
        if (i % 5000 == 0) { CK(a.size() == b.size() && s.size() == t.size()); auto p = a.begin(); for (auto& kv : b) { CK(p->first == kv.first && p->second == kv.second); ++p; } auto q = s.begin(); for (uint32_t v2 : t) CK(*q++ == v2); }
    }
    std::printf("prog_map: 3000000 random operations, 0 differences\n");
}
