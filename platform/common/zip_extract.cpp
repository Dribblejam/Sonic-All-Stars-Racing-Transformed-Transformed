// Extract one entry from a zip file (stored or deflated), with a small self-contained inflate (RFC 1951).
// Used by the iOS importer to take the game library out of the owner's APK; portable, so it is tested on
// the desktop against the library extracted there (runtime/tests/zip_extract_test.cpp).
#include "zip_extract.h"

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

namespace app {
namespace {

uint16_t rd16(const uint8_t* p) { return (uint16_t)(p[0] | p[1] << 8); }
uint32_t rd32(const uint8_t* p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }

// ---- inflate ----
struct Huffman {
    uint16_t count[16];   // codes per length
    uint16_t symbol[320]; // symbols ordered by code
};

struct Inflater {
    const uint8_t* in;
    size_t in_len, pos = 0;
    uint32_t bitbuf = 0;
    int bitcnt = 0;
    std::vector<uint8_t>* out;
    bool error = false;

    int bit() {
        if (bitcnt == 0) {
            if (pos >= in_len) { error = true; return 0; }
            bitbuf = in[pos++];
            bitcnt = 8;
        }
        int b = bitbuf & 1;
        bitbuf >>= 1;
        --bitcnt;
        return b;
    }
    uint32_t bits(int n) {
        uint32_t v = 0;
        for (int i = 0; i < n; ++i) v |= (uint32_t)bit() << i;
        return v;
    }
    int decode(const Huffman& h) {  // canonical Huffman, bit by bit (codes are read MSB-first)
        int code = 0, first = 0, index = 0;
        for (int len = 1; len < 16; ++len) {
            code |= bit();
            int count = h.count[len];
            if (code - count < first) return h.symbol[index + (code - first)];
            index += count;
            first += count;
            first <<= 1;
            code <<= 1;
            if (error) return -1;
        }
        error = true;
        return -1;
    }
};

bool build(Huffman& h, const uint8_t* lengths, int n) {
    std::memset(h.count, 0, sizeof h.count);
    for (int i = 0; i < n; ++i) h.count[lengths[i]]++;
    h.count[0] = 0;
    uint16_t offs[16];
    offs[1] = 0;
    for (int len = 1; len < 15; ++len) offs[len + 1] = (uint16_t)(offs[len] + h.count[len]);
    for (int i = 0; i < n; ++i)
        if (lengths[i]) h.symbol[offs[lengths[i]]++] = (uint16_t)i;
    return true;
}

const uint16_t kLenBase[29] = {3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
const uint8_t kLenExtra[29] = {0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
const uint16_t kDistBase[30] = {1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073,
                                4097, 6145, 8193, 12289, 16385, 24577};
const uint8_t kDistExtra[30] = {0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};

bool codes(Inflater& s, const Huffman& lit, const Huffman& dist) {
    for (;;) {
        int sym = s.decode(lit);
        if (s.error || sym < 0) return false;
        if (sym < 256) {
            s.out->push_back((uint8_t)sym);
        } else if (sym == 256) {
            return true;
        } else {
            sym -= 257;
            if (sym >= 29) return false;
            size_t len = kLenBase[sym] + s.bits(kLenExtra[sym]);
            int d = s.decode(dist);
            if (s.error || d < 0 || d >= 30) return false;
            size_t back = kDistBase[d] + s.bits(kDistExtra[d]);
            if (back > s.out->size()) return false;
            size_t from = s.out->size() - back;
            for (size_t i = 0; i < len; ++i) s.out->push_back((*s.out)[from + i]);
        }
    }
}

bool inflate_raw(const uint8_t* in, size_t len, std::vector<uint8_t>* out) {
    Inflater s;
    s.in = in;
    s.in_len = len;
    s.out = out;
    int last;
    do {
        last = s.bit();
        int type = (int)s.bits(2);
        if (s.error) return false;
        if (type == 0) {  // stored
            s.bitbuf = 0;
            s.bitcnt = 0;
            if (s.pos + 4 > len) return false;
            uint16_t n = rd16(in + s.pos), nn = rd16(in + s.pos + 2);
            s.pos += 4;
            if ((uint16_t)~nn != n || s.pos + n > len) return false;
            out->insert(out->end(), in + s.pos, in + s.pos + n);
            s.pos += n;
        } else if (type == 1) {  // fixed Huffman
            static Huffman lit, dist;
            static bool init = false;
            if (!init) {
                uint8_t l[288];
                for (int i = 0; i < 144; ++i) l[i] = 8;
                for (int i = 144; i < 256; ++i) l[i] = 9;
                for (int i = 256; i < 280; ++i) l[i] = 7;
                for (int i = 280; i < 288; ++i) l[i] = 8;
                build(lit, l, 288);
                uint8_t dl[30];
                for (int i = 0; i < 30; ++i) dl[i] = 5;
                build(dist, dl, 30);
                init = true;
            }
            if (!codes(s, lit, dist)) return false;
        } else if (type == 2) {  // dynamic Huffman
            int nlen = (int)s.bits(5) + 257, ndist = (int)s.bits(5) + 1, ncode = (int)s.bits(4) + 4;
            if (nlen > 286 || ndist > 30) return false;
            static const uint8_t order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};
            uint8_t lengths[320] = {0};
            for (int i = 0; i < ncode; ++i) lengths[order[i]] = (uint8_t)s.bits(3);
            Huffman lencode;
            build(lencode, lengths, 19);
            int idx = 0;
            while (idx < nlen + ndist) {
                int sym = s.decode(lencode);
                if (s.error || sym < 0) return false;
                if (sym < 16) {
                    lengths[idx++] = (uint8_t)sym;
                } else {
                    uint8_t v = 0;
                    int rep;
                    if (sym == 16) {
                        if (idx == 0) return false;
                        v = lengths[idx - 1];
                        rep = 3 + (int)s.bits(2);
                    } else if (sym == 17) {
                        rep = 3 + (int)s.bits(3);
                    } else {
                        rep = 11 + (int)s.bits(7);
                    }
                    if (idx + rep > nlen + ndist) return false;
                    while (rep--) lengths[idx++] = v;
                }
            }
            if (lengths[256] == 0) return false;
            Huffman lit, dist;
            build(lit, lengths, nlen);
            build(dist, lengths + nlen, ndist);
            if (!codes(s, lit, dist)) return false;
        } else {
            return false;
        }
    } while (!last);
    return true;
}

// CRC-32 (zip polynomial), to check the result against the central directory
uint32_t crc32(const uint8_t* p, size_t n) {
    static uint32_t table[256];
    static bool init = false;
    if (!init) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            table[i] = c;
        }
        init = true;
    }
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; ++i) c = table[(c ^ p[i]) & 0xFF] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

}  // namespace

bool zip_extract(const std::string& zip_path, const std::string& entry, const std::string& out_path, std::string* err) {
    FILE* f = std::fopen(zip_path.c_str(), "rb");
    if (!f) { *err = "cannot open " + zip_path; return false; }
    std::fseek(f, 0, SEEK_END);
    long size = std::ftell(f);
    // end of central directory: within the last 64 KiB + 22 bytes
    long tail = size < 65557 ? size : 65557;
    std::vector<uint8_t> buf((size_t)tail);
    std::fseek(f, size - tail, SEEK_SET);
    if (std::fread(buf.data(), 1, buf.size(), f) != buf.size()) { std::fclose(f); *err = "read error"; return false; }
    long eocd = -1;
    for (long i = tail - 22; i >= 0; --i)
        if (rd32(&buf[(size_t)i]) == 0x06054b50) { eocd = i; break; }
    if (eocd < 0) { std::fclose(f); *err = "not a zip file (no end of central directory)"; return false; }
    uint32_t cd_size = rd32(&buf[(size_t)eocd + 12]), cd_off = rd32(&buf[(size_t)eocd + 16]);
    std::vector<uint8_t> cd(cd_size);
    std::fseek(f, (long)cd_off, SEEK_SET);
    if (std::fread(cd.data(), 1, cd.size(), f) != cd.size()) { std::fclose(f); *err = "read error (central directory)"; return false; }
    for (size_t p = 0; p + 46 <= cd.size();) {
        if (rd32(&cd[p]) != 0x02014b50) break;
        uint16_t method = rd16(&cd[p + 10]), nlen = rd16(&cd[p + 28]), xlen = rd16(&cd[p + 30]), clen = rd16(&cd[p + 32]);
        uint32_t crc = rd32(&cd[p + 16]), csize = rd32(&cd[p + 20]), usize = rd32(&cd[p + 24]), loff = rd32(&cd[p + 42]);
        std::string name((const char*)&cd[p + 46], nlen);
        p += 46 + nlen + xlen + clen;
        if (name != entry) continue;
        uint8_t lh[30];
        std::fseek(f, (long)loff, SEEK_SET);
        if (std::fread(lh, 1, 30, f) != 30 || rd32(lh) != 0x04034b50) { std::fclose(f); *err = "bad local header"; return false; }
        std::fseek(f, (long)loff + 30 + rd16(lh + 26) + rd16(lh + 28), SEEK_SET);
        std::vector<uint8_t> comp(csize), data;
        if (std::fread(comp.data(), 1, comp.size(), f) != comp.size()) { std::fclose(f); *err = "read error (entry)"; return false; }
        std::fclose(f);
        if (method == 0) data = std::move(comp);
        else if (method == 8) {
            data.reserve(usize);
            if (!inflate_raw(comp.data(), comp.size(), &data)) { *err = "corrupt deflate data"; return false; }
        } else { *err = "unsupported compression method " + std::to_string(method); return false; }
        if (data.size() != usize || crc32(data.data(), data.size()) != crc) { *err = "size or CRC mismatch"; return false; }
        FILE* o = std::fopen(out_path.c_str(), "wb");
        if (!o) { *err = "cannot write " + out_path; return false; }
        bool ok = std::fwrite(data.data(), 1, data.size(), o) == data.size();
        ok = std::fclose(o) == 0 && ok;
        if (!ok) *err = "write error " + out_path;
        return ok;
    }
    std::fclose(f);
    *err = entry + " not found in " + zip_path;
    return false;
}

}  // namespace app
