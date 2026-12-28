/* ETC1 (GL_ETC1_RGB8_OES) encoder / decoder for the UI upscale (tools/ui_upscale.py).
 *
 *   etc1enc enc in.rgb out.etc1 W H     RGB bytes (row-major, W*H*3) -> ETC1 blocks (row-major, 8 bytes each)
 *   etc1enc dec in.etc1 out.rgb W H     the reverse (spec decoder, same as tools/etc1.py)
 *
 * Encoder: per block both flips, individual and differential modes; per sub-block the base colour is the quantized
 * mean shifted along grey by -3..+3 steps (all three channels together, which is the direction ETC1's modifiers move
 * in), every modifier table tried, each texel takes its best modifier; least squared error wins. Block layout and bit
 * order follow the OES_compressed_ETC1_RGB8_texture spec (big-endian 64-bit word, pixel indices column-major).
 * Build: clang -O2 -o out/thirdparty/etc1enc tools/etc1enc.c */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const int MOD[8][2] = {{2, 8}, {5, 17}, {9, 29}, {13, 42}, {18, 60}, {24, 80}, {33, 106}, {47, 183}};

static int clamp255(int v) { return v < 0 ? 0 : v > 255 ? 255 : v; }
static int ext4(int v) { return (v << 4) | v; }
static int ext5(int v) { return (v << 3) | (v >> 2); }

/* error of 8 texels against base colour c with table t; idx[] gets the 2-bit index per texel (0..3 = +a, +b, -a, -b) */
static long sub_error(const int px[8][3], const int c[3], int t, int idx[8]) {
    long total = 0;
    for (int i = 0; i < 8; ++i) {
        long best = -1;
        for (int k = 0; k < 4; ++k) {
            int m = (k & 2 ? -1 : 1) * MOD[t][k & 1];
            long e = 0;
            for (int ch = 0; ch < 3; ++ch) {
                int d = clamp255(c[ch] + m) - px[i][ch];
                e += (long)d * d;
            }
            if (best < 0 || e < best) best = e, idx[i] = k;
        }
        total += best;
    }
    return total;
}

typedef struct { long err; int q[3]; int t; int idx[8]; } SubFit;

/* best base (quantized to `bits` per channel) + table for 8 texels; mean shifted along grey by -3..3 quant steps */
static void fit_sub(const int px[8][3], int bits, SubFit* out) {
    int mean[3] = {0, 0, 0};
    for (int i = 0; i < 8; ++i)
        for (int ch = 0; ch < 3; ++ch) mean[ch] += px[i][ch];
    int maxq = (1 << bits) - 1;
    out->err = -1;
    for (int s = -3; s <= 3; ++s) {
        int q[3], c[3];
        for (int ch = 0; ch < 3; ++ch) {
            int v = (mean[ch] * maxq + 8 * 255 / 2) / (8 * 255) + s;
            q[ch] = v < 0 ? 0 : v > maxq ? maxq : v;
            c[ch] = bits == 4 ? ext4(q[ch]) : ext5(q[ch]);
        }
        for (int t = 0; t < 8; ++t) {
            int idx[8];
            long e = sub_error(px, c, t, idx);
            if (out->err < 0 || e < out->err) {
                out->err = e, out->t = t;
                memcpy(out->q, q, sizeof q);
                memcpy(out->idx, idx, sizeof idx);
            }
        }
    }
}

/* refit sub-block 2 with a base fixed by the differential constraint around q1 (5-bit), deltas -4..3 */
static void fit_sub_diff(const int px[8][3], const int q1[3], SubFit* out) {
    SubFit free_fit;
    fit_sub(px, 5, &free_fit);
    int q[3], c[3];
    for (int ch = 0; ch < 3; ++ch) {
        int d = free_fit.q[ch] - q1[ch];
        d = d < -4 ? -4 : d > 3 ? 3 : d;
        q[ch] = q1[ch] + d;
        c[ch] = ext5(q[ch]);
    }
    out->err = -1;
    for (int t = 0; t < 8; ++t) {
        int idx[8];
        long e = sub_error(px, c, t, idx);
        if (out->err < 0 || e < out->err) {
            out->err = e, out->t = t;
            memcpy(out->q, q, sizeof q);
            memcpy(out->idx, idx, sizeof idx);
        }
    }
}

static void encode_block(const int blk[16][3], uint8_t out[8]) {
    long best_err = -1;
    uint32_t best_hi = 0, best_lo = 0;
    for (int flip = 0; flip < 2; ++flip) {
        int sub[2][8][3], pos[2][8], n[2] = {0, 0};
        for (int y = 0; y < 4; ++y)
            for (int x = 0; x < 4; ++x) {
                int s = flip ? (y >= 2) : (x >= 2);
                memcpy(sub[s][n[s]], blk[y * 4 + x], sizeof(int) * 3);
                pos[s][n[s]++] = x * 4 + y;  /* pixel index bit position (column-major) */
            }
        for (int diff = 0; diff < 2; ++diff) {
            SubFit a, b;
            uint32_t hi;
            if (!diff) {
                fit_sub(sub[0], 4, &a);
                fit_sub(sub[1], 4, &b);
                hi = (uint32_t)a.q[0] << 28 | (uint32_t)b.q[0] << 24 | (uint32_t)a.q[1] << 20 | (uint32_t)b.q[1] << 16 |
                     (uint32_t)a.q[2] << 12 | (uint32_t)b.q[2] << 8;
            } else {
                fit_sub(sub[0], 5, &a);
                fit_sub_diff(sub[1], a.q, &b);
                hi = (uint32_t)a.q[0] << 27 | (uint32_t)((b.q[0] - a.q[0]) & 7) << 24 | (uint32_t)a.q[1] << 19 |
                     (uint32_t)((b.q[1] - a.q[1]) & 7) << 16 | (uint32_t)a.q[2] << 11 | (uint32_t)((b.q[2] - a.q[2]) & 7) << 8;
            }
            long err = a.err + b.err;
            if (best_err >= 0 && err >= best_err) continue;
            hi |= (uint32_t)a.t << 5 | (uint32_t)b.t << 2 | (uint32_t)diff << 1 | (uint32_t)flip;
            uint32_t lo = 0;
            for (int s = 0; s < 2; ++s)
                for (int i = 0; i < 8; ++i) {
                    int k = s ? b.idx[i] : a.idx[i];  /* index = msb * 2 + lsb */
                    lo |= (uint32_t)(k >> 1) << (16 + pos[s][i]) | (uint32_t)(k & 1) << pos[s][i];
                }
            best_err = err, best_hi = hi, best_lo = lo;
        }
    }
    for (int i = 0; i < 4; ++i) out[i] = (uint8_t)(best_hi >> (24 - 8 * i)), out[4 + i] = (uint8_t)(best_lo >> (24 - 8 * i));
}

static void decode_block(const uint8_t b[8], int px[16][3]) {
    uint32_t hi = (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
    uint32_t lo = (uint32_t)b[4] << 24 | (uint32_t)b[5] << 16 | (uint32_t)b[6] << 8 | b[7];
    int diff = (hi >> 1) & 1, flip = hi & 1, cw1 = (hi >> 5) & 7, cw2 = (hi >> 2) & 7, c1[3], c2[3];
    if (diff) {
        int q[3] = {(int)(hi >> 27) & 31, (int)(hi >> 19) & 31, (int)(hi >> 11) & 31};
        int d[3] = {(int)(hi >> 24) & 7, (int)(hi >> 16) & 7, (int)(hi >> 8) & 7};
        for (int ch = 0; ch < 3; ++ch) {
            if (d[ch] & 4) d[ch] -= 8;
            c1[ch] = ext5(q[ch]), c2[ch] = ext5((q[ch] + d[ch]) & 31);
        }
    } else {
        int sh1[3] = {28, 20, 12}, sh2[3] = {24, 16, 8};
        for (int ch = 0; ch < 3; ++ch) c1[ch] = ext4((hi >> sh1[ch]) & 15), c2[ch] = ext4((hi >> sh2[ch]) & 15);
    }
    for (int x = 0; x < 4; ++x)
        for (int y = 0; y < 4; ++y) {
            int i = x * 4 + y, k = (int)((lo >> (16 + i)) & 1) << 1 | (int)((lo >> i) & 1);
            int second = flip ? (y >= 2) : (x >= 2), t = second ? cw2 : cw1;
            int m = (k & 2 ? -1 : 1) * MOD[t][k & 1];
            const int* c = second ? c2 : c1;
            for (int ch = 0; ch < 3; ++ch) px[y * 4 + x][ch] = clamp255(c[ch] + m);
        }
}

int main(int argc, char** argv) {
    if (argc != 6 || (strcmp(argv[1], "enc") && strcmp(argv[1], "dec"))) {
        fprintf(stderr, "usage: etc1enc enc|dec in out W H\n");
        return 2;
    }
    int w = atoi(argv[4]), h = atoi(argv[5]), bw = (w + 3) / 4, bh = (h + 3) / 4;
    int enc = !strcmp(argv[1], "enc");
    size_t in_size = enc ? (size_t)w * h * 3 : (size_t)bw * bh * 8, out_size = enc ? (size_t)bw * bh * 8 : (size_t)w * h * 3;
    uint8_t *in = malloc(in_size), *out = calloc(1, out_size);
    FILE* f = fopen(argv[2], "rb");
    if (!f || fread(in, 1, in_size, f) != in_size) { fprintf(stderr, "cannot read %s\n", argv[2]); return 1; }
    fclose(f);
    for (int by = 0; by < bh; ++by)
        for (int bx = 0; bx < bw; ++bx) {
            int blk[16][3];
            if (enc) {
                for (int y = 0; y < 4; ++y)
                    for (int x = 0; x < 4; ++x) {
                        int xx = bx * 4 + x < w ? bx * 4 + x : w - 1, yy = by * 4 + y < h ? by * 4 + y : h - 1;
                        for (int ch = 0; ch < 3; ++ch) blk[y * 4 + x][ch] = in[((size_t)yy * w + xx) * 3 + ch];
                    }
                encode_block(blk, out + ((size_t)by * bw + bx) * 8);
            } else {
                decode_block(in + ((size_t)by * bw + bx) * 8, blk);
                for (int y = 0; y < 4; ++y)
                    for (int x = 0; x < 4; ++x) {
                        int xx = bx * 4 + x, yy = by * 4 + y;
                        if (xx < w && yy < h)
                            for (int ch = 0; ch < 3; ++ch) out[((size_t)yy * w + xx) * 3 + ch] = (uint8_t)blk[y * 4 + x][ch];
                    }
            }
        }
    f = fopen(argv[3], "wb");
    if (!f || fwrite(out, 1, out_size, f) != out_size) { fprintf(stderr, "cannot write %s\n", argv[3]); return 1; }
    fclose(f);
    return 0;
}
