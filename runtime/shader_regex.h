// The shader patches' patterns with a plain-text test in front (2026-12-24, the optimisation pass: std::regex was about half of the loading thread's work - every
// patch tries its pattern on every shader and most do not match). Rx takes from the pattern the longest run of plain characters every match must hold; a source
// without it cannot match and std::regex is not asked. A pattern the reader below is not sure of gets no test (the search as before).
#pragma once
#include <cctype>
#include <cstring>
#include <regex>
#include <string>

namespace guest {

inline std::string rx_literal(const std::string& p) {
    std::string best, run;
    auto cut = [&] { if (run.size() > best.size()) best = run; run.clear(); };
    // a quantifier after the item that ended at i: the item may be missing (* ? {) or repeats (+)
    auto quant = [&](size_t i) { return i < p.size() && (p[i] == '*' || p[i] == '?' || p[i] == '{' || p[i] == '+'); };
    for (size_t i = 0; i < p.size();) {
        const char c = p[i];
        if (c == '|') return "";  // (alternatives: not sure)
        if (c == '(') {
            cut();
            if (i + 1 < p.size() && p[i + 1] == '?') return "";
            ++i;
        } else if (c == ')') {
            if (quant(i + 1)) return "";  // (a group that may be missing)
            cut(), ++i;
        } else if (c == '[') {
            cut();
            size_t j = i + 1;
            if (j < p.size() && p[j] == '^') ++j;
            if (j < p.size() && p[j] == ']') return "";
            while (j < p.size() && p[j] != ']') j += p[j] == '\\' ? 2 : 1;
            i = j + 1;
        } else if (c == '.' || c == '^' || c == '$' || c == '*' || c == '?' || c == '+') {
            cut(), ++i;
        } else if (c == '{') {
            cut();
            while (i < p.size() && p[i] != '}') ++i;
            ++i;
        } else {
            char ch = c;
            size_t n = 1;
            if (c == '\\') {
                if (i + 1 >= p.size()) return "";
                ch = p[i + 1], n = 2;
                if (std::isalnum((unsigned char)ch)) {  // \w \d \s \b \1 ...
                    cut(), i += 2;
                    continue;
                }
            }
            if (quant(i + n)) cut();  // (this character may be missing or repeat: not part of a run)
            else run += ch;
            i += n;
        }
    }
    cut();
    return best.size() >= 4 ? best : "";
}

struct Rx : std::regex {
    std::string must;
    explicit Rx(const char* p) : std::regex(p), must(rx_literal(p)) {}
    explicit Rx(const std::string& p) : std::regex(p), must(rx_literal(p)) {}
    bool possible(const char* b, const char* e) const { return must.empty() || memmem(b, (size_t)(e - b), must.data(), must.size()) != nullptr; }
};

// (std's overloads stay for a plain std::regex; m is left as an unmatched search leaves it: empty, ready)
template <class M> bool rx_search(const std::string& s, M& m, const Rx& r) {
    if (!r.possible(s.data(), s.data() + s.size())) { m = M(); return false; }
    return std::regex_search(s, m, r);
}
inline bool rx_search(const std::string& s, const Rx& r) { return r.possible(s.data(), s.data() + s.size()) && std::regex_search(s, r); }
template <class It, class M> bool rx_search(It b, It e, M& m, const Rx& r) {
    if (b == e || !r.possible(&*b, &*b + (e - b))) { m = M(); return false; }
    return std::regex_search(b, e, m, r);
}
inline std::string rx_replace(const std::string& s, const Rx& r, const char* f, std::regex_constants::match_flag_type fl = std::regex_constants::match_default) {
    return r.possible(s.data(), s.data() + s.size()) ? std::regex_replace(s, r, f, fl) : s;
}
inline std::string rx_replace(const std::string& s, const Rx& r, const std::string& f) { return rx_replace(s, r, f.c_str()); }

}  // namespace guest
