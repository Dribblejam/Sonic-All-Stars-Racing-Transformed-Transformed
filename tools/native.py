"""C versions of the build's hottest pixel loops (owner, 2026-12-21: "We need to optimize build times"), through ctypes.

Each function returns exactly the bytes of the Python loop it replaces (tools/test_native.py compares the two), or None when the library
is not there (no clang) or the input is one the Python version would reject - the caller then runs its own Python loop. The library is
built from SRC below into out/thirdparty/native_<hash>.dylib on first use; the C is in this file so that the track cache key
(saartplus_build.TRACK_CACHE_MODULES) covers it.
"""
import ctypes
import hashlib
import os
import subprocess

SRC = r"""
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8; typedef uint32_t u32; typedef uint64_t u64;
static int clampi(int v) { return v < 0 ? 0 : v > 255 ? 255 : v; }

/* tools/etc1.py decode() */
static const int MOD[8][2] = {{2,8},{5,17},{9,29},{13,42},{18,60},{24,80},{33,106},{47,183}};
void n_etc1(const u8* d, int w, int h, u8* out) {
    int bw = (w + 3) / 4, bh = (h + 3) / 4;
    for (int by = 0; by < bh; ++by) for (int bx = 0; bx < bw; ++bx) {
        const u8* b = d + ((size_t)by * bw + bx) * 8;
        u32 hi = (u32)b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3], lo = (u32)b[4] << 24 | b[5] << 16 | b[6] << 8 | b[7];
        int c[2][3], cw[2] = {(int)(hi >> 5) & 7, (int)(hi >> 2) & 7}, flip = hi & 1;
        for (int k = 0; k < 3; ++k) {
            if (hi >> 1 & 1) {
                int r = hi >> (27 - 8 * k) & 31, dl = hi >> (24 - 8 * k) & 7;
                if (dl & 4) dl -= 8;
                int r2 = (r + dl) & 31;
                c[0][k] = r << 3 | r >> 2, c[1][k] = r2 << 3 | r2 >> 2;
            } else {
                int a = hi >> (28 - 8 * k) & 15, e = hi >> (24 - 8 * k) & 15;
                c[0][k] = a << 4 | a, c[1][k] = e << 4 | e;
            }
        }
        for (int x = 0; x < 4; ++x) for (int y = 0; y < 4; ++y) {
            int xx = bx * 4 + x, yy = by * 4 + y;
            if (xx >= w || yy >= h) continue;
            int i = x * 4 + y, s = flip ? y >= 2 : x >= 2;
            int m = MOD[cw[s]][lo >> i & 1];
            if (lo >> (16 + i) & 1) m = -m;
            u8* p = out + ((size_t)yy * w + xx) * 3;
            for (int k = 0; k < 3; ++k) p[k] = (u8)clampi(c[s][k] + m);
        }
    }
}

/* tools/vita_convert.py decode_dxt() */
void n_dxt(const u8* d, int w, int h, int five, u8* out) {
    int bw = (w + 3) / 4, bh = (h + 3) / 4, bs = five ? 16 : 8;
    for (int by = 0; by < bh; ++by) for (int bx = 0; bx < bw; ++bx) {
        const u8* b = d + ((size_t)by * bw + bx) * bs;
        int pal[8];
        u64 bits = 0;
        if (five) {
            int a0 = b[0], a1 = b[1];
            for (int k = 0; k < 6; ++k) bits |= (u64)b[2 + k] << (8 * k);
            pal[0] = a0, pal[1] = a1;
            if (a0 > a1) for (int k = 1; k < 7; ++k) pal[k + 1] = ((7 - k) * a0 + k * a1) / 7;
            else { for (int k = 1; k < 5; ++k) pal[k + 1] = ((5 - k) * a0 + k * a1) / 5; pal[6] = 0, pal[7] = 255; }
            b += 8;
        }
        u32 c0 = b[0] | b[1] << 8, c1 = b[2] | b[3] << 8, idx = b[4] | b[5] << 8 | b[6] << 16 | (u32)b[7] << 24;
        int c[4][4] = {{(int)(c0 >> 11 & 31) * 255 / 31, (int)(c0 >> 5 & 63) * 255 / 63, (int)(c0 & 31) * 255 / 31, 255},
                       {(int)(c1 >> 11 & 31) * 255 / 31, (int)(c1 >> 5 & 63) * 255 / 63, (int)(c1 & 31) * 255 / 31, 255}};
        if (five || c0 > c1) {
            for (int k = 0; k < 3; ++k) c[2][k] = (2 * c[0][k] + c[1][k]) / 3, c[3][k] = (c[0][k] + 2 * c[1][k]) / 3;
            c[2][3] = c[3][3] = 255;
        } else {
            for (int k = 0; k < 3; ++k) c[2][k] = (c[0][k] + c[1][k]) / 2, c[3][k] = 0;
            c[2][3] = 255, c[3][3] = 0;
        }
        for (int k = 0; k < 16; ++k) {
            int x = bx * 4 + k % 4, y = by * 4 + k / 4;
            if (x >= w || y >= h) continue;
            const int* q = c[idx >> (2 * k) & 3];
            u8* p = out + ((size_t)y * w + x) * 4;
            p[0] = (u8)q[0], p[1] = (u8)q[1], p[2] = (u8)q[2];
            p[3] = (u8)(five ? pal[bits >> (3 * k) & 7] : q[3]);
        }
    }
}

/* tools/pngio.py read_png(): the row filters undone, then RGBA */
void n_png(const u8* raw, int w, int h, int ch, u8* rows, u8* out) {
    size_t st = (size_t)w * ch;
    for (int y = 0; y < h; ++y) {
        const u8* in = raw + y * (st + 1);
        int f = *in++;
        u8* l = rows + y * st;
        const u8* pv = y ? l - st : 0;
        for (size_t i = 0; i < st; ++i) {
            int a = i >= (size_t)ch ? l[i - ch] : 0, b = pv ? pv[i] : 0, c = pv && i >= (size_t)ch ? pv[i - ch] : 0, v = in[i];
            if (f == 1) v += a;
            else if (f == 2) v += b;
            else if (f == 3) v += (a + b) / 2;
            else if (f == 4) {
                int p = a + b - c, pa = abs(p - a), pb = abs(p - b), pc = abs(p - c);
                v += pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
            }
            l[i] = (u8)v;
        }
    }
    for (size_t i = 0, n = (size_t)w * h; i < n; ++i) {
        const u8* p = rows + i * ch;
        u8* q = out + 4 * i;
        if (ch >= 3) q[0] = p[0], q[1] = p[1], q[2] = p[2], q[3] = ch == 4 ? p[3] : 255;
        else q[0] = q[1] = q[2] = p[0], q[3] = ch == 2 ? p[1] : 255;
    }
}

/* tools/ui_tracks.py fit(): bilinear cover + centre crop, the same doubles in the same order (-ffp-contract=off), round half to even */
static double clampd(double v, double hi) { v = v > 0 ? v : 0; return v < hi ? v : hi; }
void n_fit(const u8* s, int sw, int sh, int w, int h, u8* out) {
    double kx = (double)w / sw, ky = (double)h / sh, k = ky > kx ? ky : kx;
    double ox = (sw * k - w) / 2, oy = (sh * k - h) / 2;
    for (int y = 0; y < h; ++y) {
        double fy = clampd((y + 0.5 + oy) / k - 0.5, sh - 1);
        int y0 = (int)fy, y1 = y0 + 1 < sh - 1 ? y0 + 1 : sh - 1;
        double ty = fy - y0;
        for (int x = 0; x < w; ++x) {
            double fx = clampd((x + 0.5 + ox) / k - 0.5, sw - 1);
            int x0 = (int)fx, x1 = x0 + 1 < sw - 1 ? x0 + 1 : sw - 1;
            double tx = fx - x0;
            for (int c = 0; c < 3; ++c) {
                double a = s[3 * ((size_t)y0 * sw + x0) + c] * (1 - tx) + s[3 * ((size_t)y0 * sw + x1) + c] * tx;
                double b = s[3 * ((size_t)y1 * sw + x0) + c] * (1 - tx) + s[3 * ((size_t)y1 * sw + x1) + c] * tx;
                out[3 * ((size_t)y * w + x) + c] = (u8)(int)nearbyint(a * (1 - ty) + b * ty);
            }
        }
    }
}

/* tools/sh_grid.py pack_table(): each bucket's smallest displacement. ks: the keys in bucket order; bn: keys per bucket; bi: bucket ids.
   A and slot (n each; used marks taken slots) are filled; -1 or the bucket id that found no displacement */
int n_displace(const u32* ks, const u32* bn, const u32* bi, int nb, u32 n, u32* A, u32* slot, u8* used) {
    for (int b = 0; b < nb; ++b) {
        u32 m = bn[b], d = 0;
        for (;; ++d) {
            u32 i = 0;
            if (d > 1u << 20) return (int)bi[b];
            for (; i < m; ++i) {
                u32 h = (ks[i] ^ d) % n;
                if (used[h]) break;
                used[h] = 1, slot[h] = ks[i];
            }
            if (i == m) break;
            while (i--) used[(ks[i] ^ d) % n] = 0;
        }
        A[bi[b]] = d;
        ks += m;
    }
    return -1;
}

/* tools/saartplus_build.py sh_box_near_cells(): world positions inside any box -> their grid cells (3 ints each); how many */
int n_near(const u8* src, int count, int stride, const double* r, const double* box, int nbox, double cell, int* out) {
    int n = 0;
    for (int i = 0; i < count; ++i) {
        float f[3];
        memcpy(f, src + (size_t)i * stride, 12);
        double p[3];
        for (int a = 0; a < 3; ++a) p[a] = (double)f[0] * r[a] + (double)f[1] * r[3 + a] + (double)f[2] * r[6 + a] + 1.0 * r[9 + a];
        for (int b = 0; b < nbox; ++b) {
            const double* q = box + 6 * b;
            if (q[0] <= p[0] && p[0] <= q[3] && q[1] <= p[1] && p[1] <= q[4] && q[2] <= p[2] && p[2] <= q[5]) {
                for (int a = 0; a < 3; ++a) out[3 * n + a] = (int)floor(p[a] / cell);
                ++n;
                break;
            }
        }
    }
    return n;
}
"""
_LIB = None


def _lib():
    global _LIB
    if _LIB is None:
        _LIB = False
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'thirdparty')
        path = os.path.join(d, 'native_%s.dylib' % hashlib.sha1(SRC.encode()).hexdigest()[:12])
        try:
            if not os.path.exists(path):
                os.makedirs(d, exist_ok=True)
                tmp = '%s.%d' % (path, os.getpid())
                subprocess.run(['clang', '-O2', '-ffp-contract=off', '-shared', '-x', 'c', '-', '-o', tmp], input=SRC.encode(), check=True)
                os.replace(tmp, path)
            _LIB = ctypes.CDLL(path)
        except (OSError, subprocess.CalledProcessError) as e:
            print('native library not available (%s): the slower Python loops are used' % e)
    return _LIB


def _run(fn, data, size, *args):
    out = ctypes.create_string_buffer(size)
    fn(bytes(data), *args, out)
    return out.raw


def etc1(data, w, h):
    lib = _lib()
    if not lib or w <= 0 or h <= 0 or len(data) < ((w + 3) // 4) * ((h + 3) // 4) * 8:
        return None
    return _run(lib.n_etc1, data, w * h * 3, w, h)


def dxt(data, w, h, five):
    lib = _lib()
    if not lib or w <= 0 or h <= 0 or len(data) < ((w + 3) // 4) * ((h + 3) // 4) * (16 if five else 8):
        return None
    return _run(lib.n_dxt, data, w * h * 4, w, h, int(five))


def png_rgba(raw, w, h, ch):
    lib = _lib()
    if not lib or w <= 0 or h <= 0 or len(raw) < h * (w * ch + 1):
        return None
    rows = ctypes.create_string_buffer(w * h * ch)
    return _run(lib.n_png, raw, w * h * 4, w, h, ch, rows)


def fit(src, sw, sh, w, h):
    lib = _lib()
    if not lib or min(sw, sh, w, h) <= 0 or len(src) < 3 * sw * sh:
        return None
    return _run(lib.n_fit, src, w * h * 3, sw, sh, w, h)


def displace(order, n):
    """order: [(bucket, [keys])] -> (A, slot) of n words each; RuntimeError as pack_table's; None = the Python loop."""
    lib = _lib()
    if not lib or n <= 0 or any(not 0 <= k < 1 << 32 for _, ks in order for k in ks):
        return None
    keys = [k for _, ks in order for k in ks]
    U = ctypes.c_uint32
    A, slot, used = (U * n)(), (U * n)(), ctypes.create_string_buffer(n)
    bad = lib.n_displace((U * len(keys))(*keys), (U * len(order))(*[len(ks) for _, ks in order]), (U * len(order))(*[b for b, _ in order]),
                         len(order), U(n), A, slot, used)
    if bad >= 0:
        raise RuntimeError('no displacement for bucket %d' % bad)
    return list(A), list(slot)


def near_cells(src, first, count, stride, rows, boxes, cell):
    """The grid cells of the `count` positions (float3 at first + i * stride) that land in a box once placed by rows; None = the Python loop."""
    lib = _lib()
    if not lib or count <= 0 or first < 0 or stride < 0 or len(src) < first + (count - 1) * stride + 12:
        return None
    D = ctypes.c_double
    out = (ctypes.c_int * (3 * count))()
    k = lib.n_near(bytes(src[first:first + (count - 1) * stride + 12]), count, stride, (D * 12)(*[v for r in rows[:4] for v in r]),
                   (D * (6 * len(boxes)))(*[v for b in boxes for v in b]), len(boxes), D(cell), out)
    v = out[:3 * k]
    return set(zip(v[0::3], v[1::3], v[2::3]))
