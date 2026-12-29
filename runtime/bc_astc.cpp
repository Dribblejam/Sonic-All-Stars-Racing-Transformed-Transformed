// BC1 / BC2 / BC3 (DXT1 / 3 / 5) -> ASTC 4x4 LDR, block for block (owner, 2026-12-28: "build the texture conversion for older iphones" - the
// GPUs before the A17 Pro have no BC formats, and the add-on's PC / Vita textures are DXT). No search: a BC block is two colours and 2-bit
// steps between them, which ASTC stores as such (16 bytes a block: DXT1 grows to twice its size, DXT5 keeps it).
// - opaque: one plane, 4 weights (0 21 43 64 of 64: BC1's thirds), RGB endpoints of 8 bits: within a step or two of the original;
// - DXT1's 3-colour blocks: 3 weights (0 32 64); its black texels in the RGB format: a line from black;
// - with alpha: two planes of 4 weights (alpha's own), 8 endpoint values in 48 levels: colour as good as 5-6-5, alpha's 8 steps become 4.
#include "bc_astc.h"

#include <algorithm>
#include <cstring>

namespace guest {
namespace {

struct Bits {
    uint8_t b[16] = {};
    void put(int at, unsigned v, int n) {
        for (int i = 0; i < n; ++i)
            if (v >> i & 1) b[(at + i) >> 3] |= (uint8_t)(1u << ((at + i) & 7));
    }
    void weight(int at, unsigned v, int n) {  // the weights' stream runs backwards from bit 127
        for (int i = 0; i < n; ++i)
            if (v >> i & 1) b[(127 - at - i) >> 3] |= (uint8_t)(1u << ((127 - at - i) & 7));
    }
};

struct Tables {
    uint8_t trits[243];           // t0 + 3 t1 + 9 t2 + 27 t3 + 81 t4 -> the 8 packed bits (the smallest: a cut-short group's upper bits are 0)
    uint8_t q48[256], u48[48];    // nearest encoding (trit << 4 | bits) of a value, and what it decodes to
    Tables() {
        for (int T = 255; T >= 0; --T) {
            int t[5], C;
            if ((T >> 2 & 7) == 7) C = (T >> 5 & 7) << 2 | (T & 3), t[4] = t[3] = 2;
            else {
                C = T & 31;
                if ((T >> 5 & 3) == 3) t[4] = 2, t[3] = T >> 7;
                else t[4] = T >> 7, t[3] = T >> 5 & 3;
            }
            if ((C & 3) == 3) t[2] = 2, t[1] = C >> 4, t[0] = (C >> 3 & 1) << 1 | ((C >> 2 & 1) & ~(C >> 3 & 1));
            else if ((C >> 2 & 3) == 3) t[2] = 2, t[1] = 2, t[0] = C & 3;
            else t[2] = C >> 4, t[1] = C >> 2 & 3, t[0] = (C >> 1 & 1) << 1 | ((C & 1) & ~(C >> 1 & 1));
            const int k = t[0] + 3 * t[1] + 9 * t[2] + 27 * t[3] + 81 * t[4];
            if (k < 243) trits[k] = (uint8_t)T;
        }
        for (int e = 0; e < 48; ++e) {
            const int A = e & 1 ? 0x1ff : 0, x = e >> 1 & 7, B = x << 6 | x;  // dcb000dcb
            const int T = ((e >> 4) * 22 + B) ^ A;
            u48[e] = (uint8_t)((A & 0x80) | T >> 2);
        }
        for (int v = 0; v < 256; ++v) {
            int best = 0;
            for (int e = 1; e < 48; ++e)
                if (std::abs(u48[e] - v) < std::abs(u48[best] - v)) best = e;
            q48[v] = (uint8_t)best;
        }
    }
};
const Tables& tab() {
    static const Tables t;
    return t;
}

struct C3 { int r, g, b; };
C3 c565(unsigned v) {
    const int r = v >> 11, g = v >> 5 & 63, b = v & 31;
    return {r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2};
}
int sum(const C3& c) { return c.r + c.g + c.b; }

// one plane, opaque; steps 4 (w 0..3) or 3 (w 0..2)
void opaque(C3 a, C3 b, uint8_t w[16], int steps, Bits& o) {
    if (sum(b) < sum(a)) {  // (the darker first: the other order means blue-contracted colours)
        std::swap(a, b);
        for (int i = 0; i < 16; ++i) w[i] = (uint8_t)(steps - 1 - w[i]);
    }
    o.put(0, steps == 4 ? 0x42 : 0x51, 11);
    o.put(13, 8, 4);  // RGB direct
    const int v[6] = {a.r, b.r, a.g, b.g, a.b, b.b};
    for (int i = 0; i < 6; ++i) o.put(17 + 8 * i, (unsigned)v[i], 8);
    if (steps == 4) {
        for (int i = 0; i < 16; ++i) o.weight(2 * i, w[i], 2);
    } else {
        for (int g = 0; g < 4; ++g) {
            int k = 0, m = 1;
            for (int i = 0; i < 5 && 5 * g + i < 16; ++i, m *= 3) k += w[5 * g + i] * m;
            o.weight(8 * g, tab().trits[k], g == 3 ? 2 : 8);
        }
    }
}

// two planes: colour weights w, alpha weights chosen here
void with_alpha(C3 a, C3 b, uint8_t w[16], const uint8_t al[16], Bits& o) {
    const Tables& t = tab();
    int lo = 255, hi = 0;
    for (int i = 0; i < 16; ++i) lo = std::min<int>(lo, al[i]), hi = std::max<int>(hi, al[i]);
    uint8_t q[8] = {t.q48[a.r], t.q48[b.r], t.q48[a.g], t.q48[b.g], t.q48[a.b], t.q48[b.b], t.q48[lo], t.q48[hi]};
    if (t.u48[q[1]] + t.u48[q[3]] + t.u48[q[5]] < t.u48[q[0]] + t.u48[q[2]] + t.u48[q[4]]) {
        for (int i = 0; i < 8; i += 2) std::swap(q[i], q[i + 1]);
        for (int i = 0; i < 16; ++i) w[i] = (uint8_t)(3 - w[i]);
    }
    const int a0 = t.u48[q[6]], a1 = t.u48[q[7]];
    static const int W[4] = {0, 21, 43, 64};
    o.put(0, 0x442, 11);
    o.put(13, 12, 4);  // RGBA direct
    int at = 17;
    for (int g = 0; g < 2; ++g) {
        const int n = g ? 3 : 5;
        int k = 0, m = 1;
        for (int i = 0; i < n; ++i, m *= 3) k += (q[5 * g + i] >> 4) * m;
        const unsigned T = t.trits[k];
        static const int kAt[5] = {0, 2, 4, 5, 7}, kN[5] = {2, 2, 1, 2, 1};
        for (int i = 0; i < n; ++i) {
            o.put(at, q[5 * g + i] & 15, 4), at += 4;
            o.put(at, T >> kAt[i] & ((1u << kN[i]) - 1), kN[i]), at += kN[i];
        }
    }
    o.put(62, 3, 2);  // the second plane: alpha
    for (int i = 0; i < 16; ++i) {
        int best = 0, e = 1 << 20;
        for (int k = 0; k < 4; ++k) {
            const int d = std::abs((a0 * (64 - W[k]) + a1 * W[k] + 32) / 64 - al[i]);
            if (d < e) e = d, best = k;
        }
        o.weight(4 * i, w[i], 2), o.weight(4 * i + 2, (unsigned)best, 2);
    }
}

void block(unsigned fmt, const uint8_t* s, uint8_t* out) {
    Bits o;
    uint8_t al[16];
    bool alpha = false;
    if (fmt == 0x83F2) {
        for (int i = 0; i < 16; ++i) al[i] = (uint8_t)((s[i >> 1] >> (i & 1) * 4 & 15) * 17);
        s += 8;
    } else if (fmt == 0x83F3) {
        const int a0 = s[0], a1 = s[1];
        int p[8] = {a0, a1};
        if (a0 > a1) for (int i = 1; i < 7; ++i) p[i + 1] = ((7 - i) * a0 + i * a1) / 7;
        else {
            for (int i = 1; i < 5; ++i) p[i + 1] = ((5 - i) * a0 + i * a1) / 5;
            p[6] = 0, p[7] = 255;
        }
        uint64_t x = 0;
        for (int i = 0; i < 6; ++i) x |= (uint64_t)s[2 + i] << 8 * i;
        for (int i = 0; i < 16; ++i) al[i] = (uint8_t)p[x >> 3 * i & 7];
        s += 8;
    }
    if (fmt >= 0x83F2)
        for (int i = 0; i < 16; ++i) alpha |= al[i] != 255;
    const unsigned c0 = s[0] | s[1] << 8, c1 = s[2] | s[3] << 8;
    const uint32_t ix = s[4] | s[5] << 8 | s[6] << 16 | (uint32_t)s[7] << 24;
    C3 a = c565(c0), b = c565(c1);
    uint8_t w[16];
    if (fmt >= 0x83F2 || c0 > c1) {
        static const uint8_t k4[4] = {0, 3, 1, 2};
        for (int i = 0; i < 16; ++i) w[i] = k4[ix >> 2 * i & 3];
        if (alpha) with_alpha(a, b, w, al, o);
        else opaque(a, b, w, 4, o);
    } else {
        bool clear = false;
        for (int i = 0; i < 16; ++i) clear |= (ix >> 2 * i & 3) == 3;
        if (!clear) {
            static const uint8_t k3[4] = {0, 2, 1, 1};
            for (int i = 0; i < 16; ++i) w[i] = k3[ix >> 2 * i & 3];
            opaque(a, b, w, 3, o);
        } else if (fmt == 0x83F1) {  // clear texels (their colour is not seen); halfway -> the nearer third
            static const uint8_t k4[4] = {0, 3, 1, 1};
            for (int i = 0; i < 16; ++i) w[i] = k4[ix >> 2 * i & 3], al[i] = (ix >> 2 * i & 3) == 3 ? 0 : 255;
            with_alpha(a, b, w, al, o);
        } else {  // the RGB format: those texels black - a line from black to the block's brighter colour
            const C3 m = sum(a) > sum(b) ? a : b, p[4] = {a, b, {(a.r + b.r) / 2, (a.g + b.g) / 2, (a.b + b.b) / 2}, {0, 0, 0}};
            uint8_t kw[4];
            const int mm = m.r * m.r + m.g * m.g + m.b * m.b;
            for (int k = 0; k < 4; ++k) kw[k] = mm ? (uint8_t)std::min(3, (3 * (p[k].r * m.r + p[k].g * m.g + p[k].b * m.b) + mm / 2) / mm) : 0;
            for (int i = 0; i < 16; ++i) w[i] = kw[ix >> 2 * i & 3];
            opaque({0, 0, 0}, m, w, 4, o);
        }
    }
    std::memcpy(out, o.b, 16);
}

}  // namespace

std::vector<uint8_t> bc_to_astc4x4(unsigned fmt, int w, int h, const void* data, size_t n) {
    if (fmt < 0x83F0 || fmt > 0x83F3 || w <= 0 || h <= 0 || !data) return {};
    const size_t count = (size_t)((w + 3) / 4) * (size_t)((h + 3) / 4), bs = fmt <= 0x83F1 ? 8 : 16;
    if (n < count * bs) return {};
    std::vector<uint8_t> out(count * 16);
    const uint8_t* s = static_cast<const uint8_t*>(data);
    for (size_t i = 0; i < count; ++i) block(fmt, s + i * bs, out.data() + 16 * i);
    return out;
}

}  // namespace guest
