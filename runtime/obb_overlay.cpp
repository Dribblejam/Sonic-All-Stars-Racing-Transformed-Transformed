// SAART+ merged OBB view (see obb_overlay.h).
#include "obb_overlay.h"

#include <atomic>
#include <cstdio>
#include <cstring>
#include <map>
#include <set>
#include <mutex>
#include <vector>

#include "host_config.h"
#include "imports_internal.h"

namespace guest {
namespace {

uint16_t u16(const uint8_t* p) { return (uint16_t)(p[0] | p[1] << 8); }
uint32_t u32(const uint8_t* p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
void put32(uint8_t* p, uint32_t v) { p[0] = (uint8_t)v, p[1] = (uint8_t)(v >> 8), p[2] = (uint8_t)(v >> 16), p[3] = (uint8_t)(v >> 24); }
void put16(uint8_t* p, uint16_t v) { p[0] = (uint8_t)v, p[1] = (uint8_t)(v >> 8); }

struct Zip {
    FILE* f = nullptr;
    uint64_t size = 0;
    uint32_t cd_offset = 0, cd_size = 0;
    std::vector<uint8_t> cd;                       // the central directory
    std::vector<std::pair<std::string, size_t>> entries;  // name, record offset in cd
    std::string error;

    bool load(const std::string& path) {
        f = std::fopen(path.c_str(), "rb");
        if (!f) return error = "cannot open", false;
        std::fseek(f, 0, SEEK_END);
        size = (uint64_t)std::ftell(f);
        size_t tail = (size_t)std::min<uint64_t>(size, 65536 + 22);
        std::vector<uint8_t> t(tail);
        std::fseek(f, (long)(size - tail), SEEK_SET);
        if (std::fread(t.data(), 1, tail, f) != tail) return error = "short read", false;
        size_t e = std::string::npos;
        for (size_t i = tail - 22 + 1; i-- > 0;)
            if (u32(&t[i]) == 0x06054b50) { e = i; break; }
        if (e == std::string::npos) return error = "no end-of-central-directory record", false;
        uint16_t count = u16(&t[e + 10]);
        cd_size = u32(&t[e + 12]);
        cd_offset = u32(&t[e + 16]);
        if (cd_offset == 0xffffffffu || count == 0xffff) return error = "zip64 is not supported", false;
        cd.resize(cd_size);
        std::fseek(f, (long)cd_offset, SEEK_SET);
        if (std::fread(cd.data(), 1, cd_size, f) != cd_size) return error = "short central directory", false;
        for (size_t p = 0; p + 46 <= cd.size();) {
            if (u32(&cd[p]) != 0x02014b50) return error = "bad central directory record", false;
            size_t n = u16(&cd[p + 28]), m = u16(&cd[p + 30]), k = u16(&cd[p + 32]);
            entries.push_back({std::string((const char*)&cd[p + 46], n), p});
            p += 46 + n + m + k;
        }
        if (entries.size() != count) return error = "entry count mismatch", false;
        return true;
    }
    size_t record_size(size_t p) const { return 46 + u16(&cd[p + 28]) + u16(&cd[p + 30]) + u16(&cd[p + 32]); }
};

std::atomic<uint64_t> g_obb_bytes{0};

class Merged : public ObbView {
public:
    Zip obb, add;
    std::vector<uint8_t> tail;  // new central directory + end record, at [base_tail, ...)
    uint64_t base_add = 0, base_tail = 0;
    std::mutex mu;

    uint64_t size() const override { return base_tail + tail.size(); }
    size_t read(uint64_t pos, void* dst, size_t n) override {
        std::lock_guard<std::mutex> lk(mu);
        uint8_t* out = (uint8_t*)dst;
        size_t done = 0;
        while (done < n && pos < size()) {
            size_t k;
            if (pos < base_add) {
                k = (size_t)std::min<uint64_t>(n - done, base_add - pos);
                std::fseek(obb.f, (long)pos, SEEK_SET);
                k = std::fread(out + done, 1, k, obb.f);
            } else if (pos < base_tail) {
                k = (size_t)std::min<uint64_t>(n - done, base_tail - pos);
                std::fseek(add.f, (long)(pos - base_add), SEEK_SET);
                k = std::fread(out + done, 1, k, add.f);
            } else {
                k = (size_t)std::min<uint64_t>(n - done, size() - pos);
                std::memcpy(out + done, &tail[(size_t)(pos - base_tail)], k);
            }
            if (k == 0) break;
            done += k;
            pos += k;
        }
        g_obb_bytes.fetch_add(done, std::memory_order_relaxed);
        return done;
    }
    ~Merged() override {
        if (obb.f) std::fclose(obb.f);
        if (add.f) std::fclose(add.f);
    }
};

}  // namespace

uint64_t obb_bytes_read() { return g_obb_bytes.load(std::memory_order_relaxed); }

std::shared_ptr<ObbView> ObbView::open(const std::string& obb_path, const std::string& addon_path) {
    if (addon_path.empty()) return nullptr;
    if (FILE* probe = std::fopen(addon_path.c_str(), "rb")) std::fclose(probe);
    else return nullptr;  // no add-on: the plain OBB
    auto m = std::make_shared<Merged>();
    if (!m->obb.load(obb_path)) {
        host_log("[obb] " + obb_path + ": " + m->obb.error + "; add-on not merged\n");
        return nullptr;
    }
    if (!m->add.load(addon_path)) {
        host_log("[obb] " + addon_path + ": " + m->add.error + "; add-on not merged\n");
        return nullptr;
    }
    m->base_add = m->obb.cd_offset;
    m->base_tail = m->base_add + m->add.cd_offset;
    // An add-on entry under kDeletePrefix hides the OBB file of the rest of its name (SAART+: mobile's Grand Prix cups
    // 6-7 when the console's 5 replace them; GameDatabase loads GP_%d for every number that exists). The markers
    // themselves are not listed.
    static const std::string kDeletePrefix = "SAARTPLUS_DELETE/";
    std::map<std::string, size_t> replaced;  // add-on names
    std::set<std::string> deleted;
    for (auto& e : m->add.entries) {
        if (e.first.compare(0, kDeletePrefix.size(), kDeletePrefix) == 0) deleted.insert(e.first.substr(kDeletePrefix.size()));
        else replaced[e.first] = e.second;
    }
    size_t kept = 0, swapped = 0, removed = 0;
    for (auto& e : m->obb.entries) {
        if (replaced.count(e.first)) { ++swapped; continue; }
        if (deleted.count(e.first)) { ++removed; continue; }
        size_t n = m->obb.record_size(e.second);
        m->tail.insert(m->tail.end(), m->obb.cd.begin() + (long)e.second, m->obb.cd.begin() + (long)(e.second + n));
        ++kept;
    }
    size_t markers = 0;
    for (auto& e : m->add.entries) {
        if (e.first.compare(0, kDeletePrefix.size(), kDeletePrefix) == 0) { ++markers; continue; }
        size_t n = m->add.record_size(e.second), at = m->tail.size();
        m->tail.insert(m->tail.end(), m->add.cd.begin() + (long)e.second, m->add.cd.begin() + (long)(e.second + n));
        uint64_t off = u32(&m->tail[at + 42]) + m->base_add;
        if (off > 0xffffffffull) {
            host_log("[obb] merged OBB would pass 4 GiB; add-on not merged\n");
            return nullptr;
        }
        put32(&m->tail[at + 42], (uint32_t)off);
    }
    size_t count = kept + m->add.entries.size() - markers;
    uint64_t cd_size = m->tail.size();
    if (count > 0xfffe || m->base_tail + cd_size + 22 > 0xffffffffull) {
        host_log("[obb] merged OBB too large for a 32-bit zip; add-on not merged\n");
        return nullptr;
    }
    uint8_t eocd[22] = {};
    put32(eocd, 0x06054b50);
    put16(eocd + 8, (uint16_t)count);
    put16(eocd + 10, (uint16_t)count);
    put32(eocd + 12, (uint32_t)cd_size);
    put32(eocd + 16, (uint32_t)m->base_tail);
    m->tail.insert(m->tail.end(), eocd, eocd + 22);
    char b[200];
    std::snprintf(b, sizeof b, "[obb] add-on merged: %zu new files, %zu replaced, %zu removed, %zu from the OBB (%.1f MB)\n",
                  m->add.entries.size() - markers - swapped, swapped, removed, kept, (double)m->size() / 1e6);
    host_log(b);
    return m;
}

namespace {
bool zip_read(Zip* zip, const std::string& name, std::vector<uint8_t>& out) {
    if (!zip) return false;
    for (auto& e : zip->entries) {
        if (e.first != name) continue;
        const uint8_t* r = &zip->cd[e.second];
        if (u16(r + 10) != 0) return false;  // stored entries only
        uint32_t size = u32(r + 20), off = u32(r + 42);
        uint8_t lh[30];
        std::fseek(zip->f, (long)off, SEEK_SET);
        if (std::fread(lh, 1, 30, zip->f) != 30 || u32(lh) != 0x04034b50) return false;
        std::fseek(zip->f, (long)(off + 30 + u16(lh + 26) + u16(lh + 28)), SEEK_SET);
        out.resize(size);
        return std::fread(out.data(), 1, size, zip->f) == size;
    }
    return false;
}
}  // namespace

// The tuning zip (tools/saartplus_build.py TUNE_ZIP: the per-track lighting / grading / tone-map files, a few MB, so a
// tweak does not rebuild and copy the 2.6 GB add-on): SAARTplus_tune.zip next to SAARTplus.zip, looked in first. Its
// build stamp is logged; without it the files come from SAARTplus.zip (a --single build), and if neither has them the
// track runs without them - the log says which.
bool addon_read(const std::string& name, std::vector<uint8_t>& out) {
    static std::mutex mu;
    static Zip* zip = nullptr;
    static Zip* tune = nullptr;
    static bool tried = false;
    std::lock_guard<std::mutex> lk(mu);
    if (!tried) {
        tried = true;
        const std::string& path = host_config().addon_file;
        if (!path.empty()) {
            zip = new Zip;
            if (!zip->load(path)) { delete zip; zip = nullptr; }
            std::string tp = path;
            if (tp.size() > 4 && tp.compare(tp.size() - 4, 4, ".zip") == 0) tp.insert(tp.size() - 4, "_tune");
            tune = new Zip;
            if (!tune->load(tp)) {
                host_log("[addon] no tuning zip (" + tp + ": " + tune->error + "): tuning files from SAARTplus.zip\n");
                delete tune;
                tune = nullptr;
            } else {
                std::vector<uint8_t> st;
                zip_read(tune, "data/hd/saartplus/tune_build.txt", st);
                host_log("[addon] tuning zip: " + std::to_string(tune->entries.size()) + " files, " +
                         (st.empty() ? std::string("no build stamp") : std::string(st.begin(), st.end())) + "\n");
            }
        }
    }
    if (zip_read(tune, name, out)) return true;
    if (zip_read(zip, name, out)) return true;
    if (name.compare(0, 18, "data/hd/saartplus/") == 0) {
        static int logged = 0;
        if (logged++ < 40) host_log("[addon] not found: " + name + "\n");
    }
    return false;
}

bool zip_lists(const std::string& path, const std::string& name) {
    Zip z;
    bool found = false;
    if (z.load(path))
        for (auto& e : z.entries) found = found || e.first == name;
    if (z.f) std::fclose(z.f);
    return found;
}

std::shared_ptr<ObbView> obb_view(const std::string& obb_host_path) {
    static std::mutex mu;
    static bool built = false;
    static std::shared_ptr<ObbView> view;
    std::lock_guard<std::mutex> lk(mu);
    if (!built) {
        built = true;
        view = ObbView::open(obb_host_path, host_config().addon_file);
    }
    return view;
}

}  // namespace guest
