#include <cstddef>
// ETC1 (GL_ETC1_RGB8_OES) decoder, a port of tools/etc1.py: 8-byte big-endian blocks of 4x4
// texels, stored row-major; output is tightly packed RGB8, row-major.
#include <cstdint>

namespace guest {
namespace {

const int kModifiers[8][2] = {{2, 8}, {5, 17}, {9, 29}, {13, 42}, {18, 60}, {24, 80}, {33, 106}, {47, 183}};

inline int clamp255(int v) { return v < 0 ? 0 : v > 255 ? 255 : v; }
inline int ext4(int v) { return (v << 4) | v; }
inline int ext5(int v) { return (v << 3) | (v >> 2); }

void decode_block(const uint8_t* b, uint8_t out[16][3]) {
    uint32_t hi = (uint32_t)b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3];
    uint32_t lo = (uint32_t)b[4] << 24 | b[5] << 16 | b[6] << 8 | b[7];
    bool diff = (hi >> 1) & 1, flip = hi & 1;
    int cw[2] = {(int)((hi >> 5) & 7), (int)((hi >> 2) & 7)};
    int base[2][3];
    if (diff) {
        int r = (hi >> 27) & 31, g = (hi >> 19) & 31, bl = (hi >> 11) & 31;
        int d[3] = {(int)((hi >> 24) & 7), (int)((hi >> 16) & 7), (int)((hi >> 8) & 7)};
        for (int& x : d) if (x & 4) x -= 8;
        base[0][0] = ext5(r), base[0][1] = ext5(g), base[0][2] = ext5(bl);
        base[1][0] = ext5((r + d[0]) & 31), base[1][1] = ext5((g + d[1]) & 31), base[1][2] = ext5((bl + d[2]) & 31);
    } else {
        base[0][0] = ext4((hi >> 28) & 15), base[0][1] = ext4((hi >> 20) & 15), base[0][2] = ext4((hi >> 12) & 15);
        base[1][0] = ext4((hi >> 24) & 15), base[1][1] = ext4((hi >> 16) & 15), base[1][2] = ext4((hi >> 8) & 15);
    }
    for (int x = 0; x < 4; ++x)
        for (int y = 0; y < 4; ++y) {
            int i = x * 4 + y;  // pixel index bits are column-major
            int idx = (int)(((lo >> (16 + i)) & 1) << 1 | ((lo >> i) & 1));
            int sub = flip ? (y >= 2) : (x >= 2);
            int small = kModifiers[cw[sub]][0], big = kModifiers[cw[sub]][1];
            int m = idx == 0 ? small : idx == 1 ? big : idx == 2 ? -small : -big;
            for (int k = 0; k < 3; ++k) out[y * 4 + x][k] = (uint8_t)clamp255(base[sub][k] + m);
        }
}

}  // namespace

void etc1_decode_rgb(const uint8_t* src, int w, int h, uint8_t* rgb) {
    int bw = (w + 3) / 4, bh = (h + 3) / 4;
    uint8_t px[16][3];
    for (int by = 0; by < bh; ++by)
        for (int bx = 0; bx < bw; ++bx) {
            decode_block(src + ((size_t)by * bw + bx) * 8, px);
            for (int y = 0; y < 4 && by * 4 + y < h; ++y)
                for (int x = 0; x < 4 && bx * 4 + x < w; ++x) {
                    uint8_t* p = rgb + ((size_t)(by * 4 + y) * w + bx * 4 + x) * 3;
                    p[0] = px[y * 4 + x][0], p[1] = px[y * 4 + x][1], p[2] = px[y * 4 + x][2];
                }
        }
}

}  // namespace guest
