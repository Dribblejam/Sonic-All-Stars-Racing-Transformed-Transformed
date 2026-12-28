/* Vita Wwise media (HEVAG 0xfffb, ATRAC9 0xfffc) -> mobile Wwise IMA ADPCM (0x0002), same rate and channels.
 *
 * Built by tools/build_wem_transcode.sh into tools/ext/libwemtx.dylib (ctypes, tools/vita_audio.py).
 * Decoders: LibAtrac9 (MIT, owner-approved) and vgmstream's HEVAG table (ISC), both in tools/ext/ (not committed).
 * Output layout follows mobile's own WEMs: RIFF, 24-byte fmt (cbSize 6: u16 0, u32 channel mask), the Vita file's
 * cue/LIST/smpl chunks unchanged (positions are in samples and the rate is kept), JUNK padding so the data payload
 * starts on a 64-byte boundary, data.
 * Wwise IMA (vgmstream decode_wwise_ima): per channel 0x24-byte blocks, channel blocks one after another inside each
 * frame; block = s16 first sample, u8 step index, u8 0, 32 bytes of nibbles (low nibble first) for samples 1..63,
 * the 64th nibble unused; expansion delta = ((code&7)*2+1)*step >> 3.
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "libatrac9.h"
#include "hevag_coefs.h" /* generated: static const float hevag_coefs_f[128][4] */

static const int ima_step[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
    107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767};
static const int ima_index[16] = {-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8};

static int clamp16(int v) { return v < -32768 ? -32768 : v > 32767 ? 32767 : v; }
static uint32_t rd32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static uint16_t rd16(const uint8_t *p) { return p[0] | p[1] << 8; }
static void wr32(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }
static void wr16(uint8_t *p, uint16_t v) { p[0] = v; p[1] = v >> 8; }

static int ima_expand(int code, int *hist, int *idx) {
    int step = ima_step[*idx], d = (((code & 7) * 2 + 1) * step) >> 3;
    *hist = clamp16(*hist + ((code & 8) ? -d : d));
    *idx += ima_index[code];
    if (*idx < 0) *idx = 0;
    if (*idx > 88) *idx = 88;
    return *hist;
}

/* One channel block: 64 samples (missing ones repeat the last) -> 0x24 bytes. Beam search over the 63 nibbles
 * (BEAM best paths by squared error), so the step index can be steered ahead of transients. */
#define BEAM 4
typedef struct { int hist, idx; double cost; uint8_t code[64]; } Path;

static void ima_block(const int16_t *s, int n, int stride, int *idx, uint8_t *out) {
    int x[64];
    for (int i = 0; i < 64; i++) x[i] = s[(i < n ? i : n - 1) * stride];
    static Path cur[BEAM], nxt[BEAM * 16];
    int nc = 1;
    cur[0].hist = x[0], cur[0].idx = *idx, cur[0].cost = 0;
    for (int i = 1; i < 64; i++) {
        int nn = 0;
        for (int p = 0; p < nc; p++)
            for (int c = 0; c < 16; c++) {
                Path *q = &nxt[nn++];
                q->hist = cur[p].hist, q->idx = cur[p].idx;
                double d = (double)ima_expand(c, &q->hist, &q->idx) - x[i];
                q->cost = cur[p].cost + d * d;
                memcpy(q->code, cur[p].code, i - 1);
                q->code[i - 1] = (uint8_t)c;
            }
        /* keep the BEAM cheapest, dropping exact duplicates of (hist, idx) */
        nc = 0;
        while (nc < BEAM) {
            int b = -1;
            for (int k = 0; k < nn; k++)
                if (nxt[k].cost >= 0 && (b < 0 || nxt[k].cost < nxt[b].cost)) b = k;
            if (b < 0) break;
            int dup = 0;
            for (int k = 0; k < nc; k++)
                if (cur[k].hist == nxt[b].hist && cur[k].idx == nxt[b].idx) { dup = 1; break; }
            if (!dup) cur[nc++] = nxt[b];
            nxt[b].cost = -1;
        }
    }
    Path *best = &cur[0];
    wr16(out, (uint16_t)(int16_t)x[0]);
    out[2] = (uint8_t)*idx;
    out[3] = 0;
    memset(out + 4, 0, 32);
    for (int i = 1; i < 64; i++) out[4 + (i - 1) / 2] |= (uint8_t)(best->code[i - 1] << (((i - 1) & 1) ? 4 : 0));
    *idx = best->idx;
}

/* HEVAG (vgmstream decode_hevag): per channel 0x10-byte frames interleaved, 28 samples each. */
static int16_t *hevag_decode(const uint8_t *d, size_t n, int ch, size_t *ns) {
    size_t frames = n / (16 * (size_t)ch);
    int16_t *pcm = malloc(frames * 28 * ch * sizeof(int16_t) + 2);
    for (int c = 0; c < ch; c++) {
        int32_t h1 = 0, h2 = 0, h3 = 0, h4 = 0;
        for (size_t f = 0; f < frames; f++) {
            const uint8_t *fr = d + (f * ch + c) * 16;
            int index = ((fr[0] >> 4) & 0xf) | (fr[1] & 0xf0), shift = fr[0] & 0xf, flag = fr[1] & 0xf;
            if (index > 127) index = 0;
            for (int i = 0; i < 28; i++) {
                int32_t sample = 0;
                if (flag < 7) {
                    int nib = (i & 1) ? fr[2 + i / 2] >> 4 : fr[2 + i / 2] & 0xf;
                    int32_t code = (int32_t)((uint32_t)(nib << 28) >> 0) >> 28; /* signed nibble */
                    code = (code << 12) >> shift;
                    sample = (int32_t)(h1 * hevag_coefs_f[index][0] + h2 * hevag_coefs_f[index][1] +
                                       h3 * hevag_coefs_f[index][2] + h4 * hevag_coefs_f[index][3]);
                    sample = code + sample;
                }
                pcm[(f * 28 + i) * ch + c] = (int16_t)clamp16(sample);
                h4 = h3, h3 = h2, h2 = h1, h1 = sample;
            }
        }
    }
    *ns = frames * 28;
    return pcm;
}

/* ATRAC9 (vgmstream wwise.c): config at fmt+0x18, sample count at fmt+0x1c, encoder delay (u16) at fmt+0x20. */
static int16_t *atrac9_decode(const uint8_t *fmt, const uint8_t *d, size_t n, int ch, size_t *ns, int *err) {
    void *h = Atrac9GetHandle();
    uint8_t cfg[4];
    memcpy(cfg, fmt + 0x18, 4);
    if (Atrac9InitDecoder(h, cfg)) { *err = -10; Atrac9ReleaseHandle(h); return NULL; }
    Atrac9CodecInfo info;
    Atrac9GetCodecInfo(h, &info);
    if (info.channels != ch) { *err = -11; Atrac9ReleaseHandle(h); return NULL; }
    size_t want = rd32(fmt + 0x1c), delay = rd16(fmt + 0x20);
    size_t sfs = n / info.superframeSize, total = sfs * info.framesInSuperframe * info.frameSamples;
    int16_t *all = malloc((total + 1) * ch * sizeof(int16_t)), *pcm;
    size_t got = 0;
    for (size_t s = 0; s < sfs; s++) {
        const uint8_t *p = d + s * info.superframeSize;
        for (int f = 0; f < info.framesInSuperframe; f++) {
            int used = 0;
            if (Atrac9Decode(h, p, all + got * ch, &used)) { *err = -12; break; }
            p += used;
            got += info.frameSamples;
        }
        if (*err) break;
    }
    Atrac9ReleaseHandle(h);
    if (*err) { free(all); return NULL; }
    if (delay > got) delay = got;
    if (want == 0 || want > got - delay) want = got - delay;
    pcm = malloc((want + 1) * ch * sizeof(int16_t));
    memcpy(pcm, all + delay * ch, want * ch * sizeof(int16_t));
    free(all);
    *ns = want;
    return pcm;
}

/* Returns the output size, or a negative error. out must hold wem_transcode_bound(n) bytes.
 * pcm_out (optional, may be NULL) receives the decoded 16-bit PCM for checks: pcm_cap samples (all channels). */
size_t wem_transcode_bound(size_t n) { return n * 12 + 4096; }

long wem_transcode(const uint8_t *w, size_t n, uint8_t *out, size_t cap, int16_t *pcm_out, size_t pcm_cap,
                   size_t *pcm_frames) {
    if (n < 12 || memcmp(w, "RIFF", 4) || memcmp(w + 8, "WAVE", 4)) return -1;
    const uint8_t *fmt = NULL, *data = NULL;
    size_t fmt_n = 0, data_n = 0, keep_n = 0;
    const uint8_t *keep[8];
    size_t keep_sz[8];
    for (size_t p = 12; p + 8 <= n;) {
        uint32_t sz = rd32(w + p + 4);
        if (p + 8 + sz > n) sz = (uint32_t)(n - p - 8); /* truncated (prefetch) */
        if (!memcmp(w + p, "fmt ", 4)) fmt = w + p + 8, fmt_n = sz;
        else if (!memcmp(w + p, "data", 4)) data = w + p + 8, data_n = sz;
        else if ((!memcmp(w + p, "cue ", 4) || !memcmp(w + p, "LIST", 4) || !memcmp(w + p, "smpl", 4)) && keep_n < 8)
            keep[keep_n] = w + p, keep_sz[keep_n++] = 8 + sz + (sz & 1);
        p += 8 + sz + (sz & 1);
    }
    if (!fmt || !data || fmt_n < 24) return -2;
    int codec = rd16(fmt), ch = rd16(fmt + 2), err = 0;
    uint32_t rate = rd32(fmt + 4), mask = rd32(fmt + 0x14);
    if (ch < 1 || ch > 2) return -3;
    size_t ns = 0;
    int16_t *pcm;
    if (codec == 0xfffb) pcm = hevag_decode(data, data_n, ch, &ns);
    else if (codec == 0xfffc && fmt_n >= 0x24) pcm = atrac9_decode(fmt, data, data_n, ch, &ns, &err);
    else return -4;
    if (!pcm) return err ? err : -5;
    if (pcm_out) {
        size_t k = ns * ch < pcm_cap ? ns * ch : pcm_cap;
        memcpy(pcm_out, pcm, k * sizeof(int16_t));
    }
    if (pcm_frames) *pcm_frames = ns;

    size_t blocks = (ns + 63) / 64, dsz = blocks * 0x24 * ch, hdr = 12 + 8 + 24;
    for (size_t k = 0; k < keep_n; k++) hdr += keep_sz[k];
    size_t junk = (64 - (hdr + 8 + 8) % 64) % 64, total = hdr + 8 + junk + 8 + dsz;
    if (total > cap) { free(pcm); return -6; }
    uint8_t *o = out;
    memcpy(o, "RIFF", 4), wr32(o + 4, (uint32_t)(total - 8)), memcpy(o + 8, "WAVE", 4), o += 12;
    memcpy(o, "fmt ", 4), wr32(o + 4, 24), o += 8;
    wr16(o, 2), wr16(o + 2, ch), wr32(o + 4, rate), wr32(o + 8, rate * 0x24 * ch / 64);
    wr16(o + 12, 0x24 * ch), wr16(o + 14, 4), wr16(o + 16, 6), wr16(o + 18, 0), wr32(o + 20, mask), o += 24;
    for (size_t k = 0; k < keep_n; k++) memcpy(o, keep[k], keep_sz[k]), o += keep_sz[k];
    memcpy(o, "JUNK", 4), wr32(o + 4, (uint32_t)junk), memset(o + 8, 0, junk), o += 8 + junk;
    memcpy(o, "data", 4), wr32(o + 4, (uint32_t)dsz), o += 8;
    int idx[2] = {0, 0};
    for (size_t b = 0; b < blocks; b++)
        for (int c = 0; c < ch; c++) {
            size_t first = b * 64, left = ns - first;
            ima_block(pcm + first * ch + c, (int)(left < 64 ? left : 64), ch, &idx[c], o);
            o += 0x24;
        }
    free(pcm);
    return (long)total;
}

/* Wwise IMA decoder for the round-trip check: mobile-format data -> PCM (frames of ch samples). */
size_t wem_ima_decode(const uint8_t *d, size_t n, int ch, int16_t *pcm) {
    size_t blocks = n / (0x24 * (size_t)ch);
    for (size_t b = 0; b < blocks; b++)
        for (int c = 0; c < ch; c++) {
            const uint8_t *blk = d + (b * ch + c) * 0x24;
            int hist = (int16_t)rd16(blk), idx = blk[2] > 88 ? 88 : blk[2];
            pcm[(b * 64) * ch + c] = (int16_t)hist;
            for (int i = 1; i < 64; i++) {
                int code = (blk[4 + (i - 1) / 2] >> (((i - 1) & 1) ? 4 : 0)) & 0xf;
                pcm[(b * 64 + i) * ch + c] = (int16_t)ima_expand(code, &hist, &idx);
            }
        }
    return blocks * 64;
}
