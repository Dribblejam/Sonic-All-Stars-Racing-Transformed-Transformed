// POSIX descriptors, pipes, stdio streams, directories and the guest's view of the file system.
//
// Guest paths are mapped onto the host (vfs_resolve):
//   /sdcard/Android/obb/<pkg>/*.obb       -> the owner's OBB in original/obb (read-only)
//   /sys/devices/system/cpu/{present,...}  -> synthesized contents (4 cores, 1.8 GHz)
//   any other absolute path               -> <run_dir>/<path> (writable; saves, caches)
// Nothing outside run_dir is ever written. Sockets are refused (networking is stubbed by design);
// dlopen/dlsym only know the few NDK entry points the game looks up at run time.
#include "guest_io.h"

#include <cstdio>
#include <cstring>
#include <deque>
#include <filesystem>
#include <map>
#include <memory>
#include <unordered_map>
#include <vector>

#include "host_config.h"
#include "imports.h"
#include "imports_internal.h"
#include "obb_overlay.h"
#include "lifted_rt.h"

namespace fs = std::filesystem;

namespace guest {

HostConfig& host_config() {
    static HostConfig cfg;
    return cfg;
}

std::mutex& io_event_mutex() {
    static std::mutex m;
    return m;
}
std::condition_variable& io_event_cv() {
    static std::condition_variable cv;
    return cv;
}
void io_notify() {
    { std::lock_guard<std::mutex> lk(io_event_mutex()); }
    io_event_cv().notify_all();
}

namespace {

// ---- path mapping --------------------------------------------------------------------------------
std::string normalize(const std::string& p) {
    std::string out;
    for (char ch : p) {
        if (ch == '/' && !out.empty() && out.back() == '/')
            continue;
        out += ch;
    }
    return out;
}

bool synthetic_file(const std::string& path, std::string* data) {
    if (path == "/sys/devices/system/cpu/present") {
        *data = "0-3\n";
        return true;
    }
    if (path.rfind("/sys/devices/system/cpu/cpu", 0) == 0 && path.size() > 5 &&
        path.compare(path.size() - 5, 5, "_freq") == 0) {
        *data = "1800000\n";
        return true;
    }
    return false;
}

std::string obb_host_path() {
    HostConfig& cfg = host_config();
    if (!cfg.obb_file.empty())
        return cfg.obb_file;
    std::error_code ec;
    for (auto& e : fs::directory_iterator(fs::path(cfg.original_dir) / "obb", ec))
        if (e.path().extension() == ".obb")
            return cfg.obb_file = e.path().string();
    return "";
}

}  // namespace

bool vfs_resolve(const std::string& guest_path, bool write, std::string* host_path, uint32_t* err) {
    std::string p = normalize(guest_path);
    if (p.empty()) {
        *err = kENOENT;
        return false;
    }
    if (p.size() > 4 && p.compare(p.size() - 4, 4, ".obb") == 0 && p.find("/Android/obb/") != std::string::npos) {
        if (write) {
            *err = kEACCES;
            return false;
        }
        *host_path = obb_host_path();
        if (host_path->empty()) {
            *err = kENOENT;
            return false;
        }
        return true;
    }
    if (p.rfind("/proc/", 0) == 0 || p.rfind("/sys/", 0) == 0 || p.rfind("/dev/", 0) == 0) {
        *err = kENOENT;  // only the synthesized files above exist there
        return false;
    }
    if (p[0] != '/')
        p = "/" + p;  // Android apps start with cwd "/"
    if (p.find("/../") != std::string::npos || (p.size() >= 3 && p.compare(p.size() - 3, 3, "/..") == 0)) {
        *err = kEACCES;  // keep every access inside run_dir
        return false;
    }
    *host_path = host_config().run_dir + p;
    return true;
}

namespace {

// ---- descriptors ---------------------------------------------------------------------------------
struct PipeBuf {
    std::deque<uint8_t> data;
    bool writer_open = true, reader_open = true;
};

struct Fd {
    enum Kind { kPipeRead, kPipeWrite, kFile } kind;
    std::shared_ptr<PipeBuf> pipe;
    FILE* f = nullptr;
    std::string host_path;
    std::shared_ptr<ObbView> view;  // SAART+: the OBB with the add-on merged in (read through the view, f unused)
    uint64_t pos = 0;
};

std::mutex g_fd_mu;  // guards g_fds and pipe buffers (pipe readiness is checked under io_event_mutex)
std::map<int, std::shared_ptr<Fd>> g_fds;
int g_next_fd = 3;

int fd_alloc(std::shared_ptr<Fd> f) {
    int fd = g_next_fd++;
    g_fds[fd] = std::move(f);
    return fd;
}
std::shared_ptr<Fd> fd_get(int fd) {
    std::lock_guard<std::mutex> lk(g_fd_mu);
    auto it = g_fds.find(fd);
    return it == g_fds.end() ? nullptr : it->second;
}

// ---- stdio streams (guest FILE* = 84-byte zeroed guest block, contents never read by the game) ----
struct Stream {
    FILE* f = nullptr;          // host file, or
    std::string data;           // synthesized read-only contents
    size_t pos = 0;
    bool synthetic = false;
    std::shared_ptr<ObbView> view;  // SAART+: the OBB with the add-on merged in (pos = position; f unused)
    std::string guest_path;
    std::mutex mu;
};
std::mutex g_stream_mu;
std::unordered_map<uint32_t, std::shared_ptr<Stream>> g_streams;

std::shared_ptr<Stream> stream_get(uint32_t file) {
    std::lock_guard<std::mutex> lk(g_stream_mu);
    auto it = g_streams.find(file);
    return it == g_streams.end() ? nullptr : it->second;
}

// ---- directories ---------------------------------------------------------------------------------
struct Dir {
    std::vector<std::pair<std::string, bool>> entries;  // name, is_directory
    size_t next = 0;
    uint32_t dirent = 0;  // guest buffer returned by readdir
};
std::mutex g_dir_mu;
std::unordered_map<uint32_t, std::unique_ptr<Dir>> g_dirs;

// bionic arm32 struct stat (104 bytes): st_mode @0x10, st_size @0x30 (checked against GetFileSize)
void put_stat(uint32_t buf, bool is_dir, uint64_t size) {
    std::memset(g_guest_mem + buf, 0, 104);
    st32(buf + 0x10, is_dir ? 0040755u : 0100644u);
    st32(buf + 0x14, 1);                // st_nlink
    st64(buf + 0x30, size);             // st_size
    st32(buf + 0x38, 4096);             // st_blksize
    st64(buf + 0x40, (size + 511) / 512);  // st_blocks
}

int do_stat(const std::string& gpath, uint32_t buf) {
    std::string data, host;
    uint32_t err = 0;
    if (synthetic_file(normalize(gpath), &data)) {
        put_stat(buf, false, data.size());
        return 0;
    }
    if (!vfs_resolve(gpath, false, &host, &err)) {
        set_guest_errno(err);
        return -1;
    }
    std::error_code ec;
    auto st = fs::status(host, ec);
    if (ec || !fs::exists(st)) {
        set_guest_errno(kENOENT);
        return -1;
    }
    bool dir = fs::is_directory(st);
    if (!dir && host == obb_host_path())
        if (auto v = obb_view(host)) {
            put_stat(buf, false, v->size());
            return 0;
        }
    put_stat(buf, dir, dir ? 0 : (uint64_t)fs::file_size(host, ec));
    return 0;
}

void trace_open(const char* what, const std::string& gpath, const std::string& host, bool ok) {
    if (host_config().trace_files)
        host_log(std::string("[file] ") + what + " " + gpath + " -> " + (host.empty() ? "-" : host) +
                 (ok ? "" : "  (failed)") + "\n");
}

// fopen mode -> host mode (always binary), write access?
std::string host_mode(const std::string& m, bool* write) {
    *write = m.find_first_of("wa+") != std::string::npos;
    std::string out;
    for (char ch : m)
        if (ch != 'b' && ch != 't' && ch != 'e')
            out += ch;
    if (out.empty())
        out = "r";
    // move '+' after the base letter and add 'b'
    bool plus = out.find('+') != std::string::npos;
    return std::string(1, out[0]) + "b" + (plus ? "+" : "");
}

void make_parent_dirs(const std::string& host) {
    std::error_code ec;
    fs::create_directories(fs::path(host).parent_path(), ec);
}

#define F(name) {#name, []([[maybe_unused]] CPUState* c) {
#define END }}

const ImportDef kIo[] = {
    // ---- descriptors ----
    F(pipe) {
        auto buf = std::make_shared<PipeBuf>();
        std::lock_guard<std::mutex> lk(g_fd_mu);
        int r = fd_alloc(std::make_shared<Fd>(Fd{Fd::kPipeRead, buf, nullptr, {}}));
        int w = fd_alloc(std::make_shared<Fd>(Fd{Fd::kPipeWrite, buf, nullptr, {}}));
        st32(c->r[0], (uint32_t)r);
        st32(c->r[0] + 4, (uint32_t)w);
        c->r[0] = 0; } END,
    F(open) {  // (path, flags, mode)
        std::string gpath = guest_string(c->r[0]);
        uint32_t flags = c->r[1], acc = flags & 3, err = 0;
        bool write = acc != 0 || (flags & 0x240);  // O_WRONLY/O_RDWR, O_CREAT|O_TRUNC
        std::string host;
        if (!vfs_resolve(gpath, write, &host, &err)) {
            trace_open("open", gpath, "", false);
            set_guest_errno(err);
            c->r[0] = 0xFFFFFFFFu;
            return;
        }
        std::error_code ec;
        bool exists = fs::exists(host, ec);
        if ((flags & 0x40) && (flags & 0x80) && exists) { set_guest_errno(kEEXIST); c->r[0] = 0xFFFFFFFFu; return; }
        if (!exists && !(flags & 0x40)) {
            trace_open("open", gpath, host, false);
            set_guest_errno(kENOENT);
            c->r[0] = 0xFFFFFFFFu;
            return;
        }
        if (fs::is_directory(host, ec)) { set_guest_errno(kEISDIR); c->r[0] = 0xFFFFFFFFu; return; }
        if (!exists)
            make_parent_dirs(host);
        if (acc == 0 && host == obb_host_path())
            if (auto v = obb_view(host)) {
                trace_open("open", gpath, host + " (+ add-on)", true);
                auto d = std::make_shared<Fd>(Fd{Fd::kFile, nullptr, nullptr, host});
                d->view = v;
                std::lock_guard<std::mutex> lk(g_fd_mu);
                c->r[0] = (uint32_t)fd_alloc(d);
                return;
            }
        const char* mode = acc == 0 ? "rb" : (flags & 0x200) || !exists ? (acc == 1 ? "wb" : "w+b")
                                                                         : (flags & 0x400) ? "ab" : "r+b";
        FILE* f = std::fopen(host.c_str(), mode);
        trace_open("open", gpath, host, f != nullptr);
        if (!f) { set_guest_errno(kEACCES); c->r[0] = 0xFFFFFFFFu; return; }
        auto d = std::make_shared<Fd>(Fd{Fd::kFile, nullptr, f, host});
        std::lock_guard<std::mutex> lk(g_fd_mu);
        c->r[0] = (uint32_t)fd_alloc(d); } END,
    F(close) {
        std::shared_ptr<Fd> d;
        {
            std::lock_guard<std::mutex> lk(g_fd_mu);
            auto it = g_fds.find((int)c->r[0]);
            if (it == g_fds.end()) { set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; return; }
            d = it->second;
            g_fds.erase(it);
            if (d->kind == Fd::kPipeWrite) d->pipe->writer_open = false;
            if (d->kind == Fd::kPipeRead) d->pipe->reader_open = false;
        }
        if (d->f) std::fclose(d->f);
        io_notify();
        c->r[0] = 0; } END,
    F(read) {  // (fd, buf, n)
        auto d = fd_get((int)c->r[0]);
        uint32_t buf = c->r[1], n = c->r[2];
        if (!d || d->kind == Fd::kPipeWrite) { set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; return; }
        if (d->kind == Fd::kFile) {
            if (d->view) {
                size_t k = d->view->read(d->pos, g_guest_mem + buf, n);
                d->pos += k;
                c->r[0] = (uint32_t)k;
                return;
            }
            c->r[0] = (uint32_t)std::fread(g_guest_mem + buf, 1, n, d->f);
            return;
        }
        // pipe: block until data or the writer is closed
        std::unique_lock<std::mutex> lk(io_event_mutex());
        io_event_cv().wait(lk, [&] {
            std::lock_guard<std::mutex> lk2(g_fd_mu);
            return !d->pipe->data.empty() || !d->pipe->writer_open;
        });
        std::lock_guard<std::mutex> lk2(g_fd_mu);
        uint32_t k = 0;
        for (; k < n && !d->pipe->data.empty(); ++k) {
            g_guest_mem[buf + k] = d->pipe->data.front();
            d->pipe->data.pop_front();
        }
        c->r[0] = k; } END,
    F(write) {  // (fd, buf, n)
        auto d = fd_get((int)c->r[0]);
        uint32_t buf = c->r[1], n = c->r[2];
        if (!d || d->kind == Fd::kPipeRead) { set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; return; }
        if (d->kind == Fd::kFile) {
            if (d->view) { set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; return; }
            c->r[0] = (uint32_t)std::fwrite(g_guest_mem + buf, 1, n, d->f);
            return;
        }
        {
            std::lock_guard<std::mutex> lk(io_event_mutex());
            std::lock_guard<std::mutex> lk2(g_fd_mu);
            d->pipe->data.insert(d->pipe->data.end(), g_guest_mem + buf, g_guest_mem + buf + n);
        }
        io_event_cv().notify_all();
        c->r[0] = n; } END,
    F(fstat) {
        auto d = fd_get((int)c->r[0]);
        if (!d) { set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; return; }
        uint64_t size = 0;
        if (d->kind == Fd::kFile && d->view) {
            size = d->view->size();
        } else if (d->kind == Fd::kFile) {
            std::fflush(d->f);
            std::error_code ec;
            size = fs::file_size(d->host_path, ec);
        }
        put_stat(c->r[1], false, size);
        c->r[0] = 0; } END,
    F(fcntl) { stub_hit("fcntl -> error"); set_guest_errno(fd_get((int)c->r[0]) ? kEINVAL : kEBADF); c->r[0] = 0xFFFFFFFFu; } END,
    F(ioctl) { stub_hit("ioctl -> error"); set_guest_errno(fd_get((int)c->r[0]) ? kEINVAL : kEBADF); c->r[0] = 0xFFFFFFFFu; } END,
    F(umask) c->r[0] = 022; END,

    // ---- paths ----
    F(stat) c->r[0] = (uint32_t)do_stat(guest_string(c->r[0]), c->r[1]); END,
    F(lstat) c->r[0] = (uint32_t)do_stat(guest_string(c->r[0]), c->r[1]); END,
    F(mkdir) {
        std::string gpath = guest_string(c->r[0]), host;
        uint32_t err = 0;
        if (!vfs_resolve(gpath, true, &host, &err)) { set_guest_errno(err); c->r[0] = 0xFFFFFFFFu; return; }
        std::error_code ec;
        if (fs::exists(host, ec)) { set_guest_errno(kEEXIST); c->r[0] = 0xFFFFFFFFu; return; }
        if (!fs::exists(fs::path(host).parent_path(), ec)) {
            // Android's /sdcard, /data/data/<pkg> exist on a device; create the run-dir parents silently
            make_parent_dirs(host);
        }
        c->r[0] = fs::create_directory(host, ec) ? 0 : (set_guest_errno(kEACCES), 0xFFFFFFFFu); } END,
    F(unlink) {
        std::string host;
        uint32_t err = 0;
        std::error_code ec;
        if (!vfs_resolve(guest_string(c->r[0]), true, &host, &err)) { set_guest_errno(err); c->r[0] = 0xFFFFFFFFu; return; }
        if (!fs::is_regular_file(host, ec)) { set_guest_errno(kENOENT); c->r[0] = 0xFFFFFFFFu; return; }
        c->r[0] = fs::remove(host, ec) ? 0 : (set_guest_errno(kEACCES), 0xFFFFFFFFu); } END,
    F(remove) {
        std::string host;
        uint32_t err = 0;
        std::error_code ec;
        if (!vfs_resolve(guest_string(c->r[0]), true, &host, &err)) { set_guest_errno(err); c->r[0] = 0xFFFFFFFFu; return; }
        if (!fs::exists(host, ec)) { set_guest_errno(kENOENT); c->r[0] = 0xFFFFFFFFu; return; }
        c->r[0] = fs::remove(host, ec) ? 0 : (set_guest_errno(kEACCES), 0xFFFFFFFFu); } END,
    F(opendir) {
        std::string gpath = guest_string(c->r[0]), host;
        uint32_t err = 0;
        std::error_code ec;
        if (!vfs_resolve(gpath, false, &host, &err)) { set_guest_errno(err); c->r[0] = 0; return; }
        if (!fs::is_directory(host, ec)) { set_guest_errno(fs::exists(host, ec) ? kENOTDIR : kENOENT); c->r[0] = 0; return; }
        auto d = std::make_unique<Dir>();
        d->entries = {{".", true}, {"..", true}};
        for (auto& e : fs::directory_iterator(host, ec))
            d->entries.push_back({e.path().filename().string(), e.is_directory(ec)});
        d->dirent = guest_malloc(280);
        uint32_t h = guest_malloc(16);
        std::lock_guard<std::mutex> lk(g_dir_mu);
        g_dirs[h] = std::move(d);
        c->r[0] = h; } END,
    F(readdir) {  // bionic struct dirent: d_ino u64, d_off s64, d_reclen u16 @0x10, d_type u8 @0x12, d_name @0x13
        std::lock_guard<std::mutex> lk(g_dir_mu);
        auto it = g_dirs.find(c->r[0]);
        if (it == g_dirs.end()) { set_guest_errno(kEBADF); c->r[0] = 0; return; }
        Dir& d = *it->second;
        if (d.next >= d.entries.size()) { c->r[0] = 0; return; }
        auto& e = d.entries[d.next++];
        std::memset(g_guest_mem + d.dirent, 0, 280);
        st64(d.dirent, d.next);
        st64(d.dirent + 8, d.next);
        st16(d.dirent + 0x10, 280);
        st8(d.dirent + 0x12, e.second ? 4 : 8);  // DT_DIR / DT_REG
        std::strncpy((char*)g_guest_mem + d.dirent + 0x13, e.first.c_str(), 255);
        c->r[0] = d.dirent; } END,
    F(closedir) {
        std::unique_ptr<Dir> d;
        {
            std::lock_guard<std::mutex> lk(g_dir_mu);
            auto it = g_dirs.find(c->r[0]);
            if (it == g_dirs.end()) { set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; return; }
            d = std::move(it->second);
            g_dirs.erase(it);
        }
        guest_free(d->dirent);
        guest_free(c->r[0]);
        c->r[0] = 0; } END,

    // ---- stdio ----
    F(fopen) {
        std::string gpath = guest_string(c->r[0]), mode = guest_string(c->r[1]), host, data;
        bool write;
        std::string hm = host_mode(mode, &write);
        auto s = std::make_shared<Stream>();
        s->guest_path = gpath;
        if (synthetic_file(normalize(gpath), &data)) {
            if (write) { set_guest_errno(kEACCES); c->r[0] = 0; return; }
            s->synthetic = true;
            s->data = data;
            trace_open("fopen", gpath, "(synthesized)", true);
        } else {
            uint32_t err = 0;
            if (!vfs_resolve(gpath, write, &host, &err)) {
                trace_open("fopen", gpath, "", false);
                set_guest_errno(err);
                c->r[0] = 0;
                return;
            }
            if (hm[0] != 'r')
                make_parent_dirs(host);
            if (!write && host == obb_host_path())
                if ((s->view = obb_view(host))) {
                    trace_open("fopen", gpath, host + " (+ add-on)", true);
                    uint32_t file = guest_malloc(84);
                    std::memset(g_guest_mem + file, 0, 84);
                    std::lock_guard<std::mutex> lk(g_stream_mu);
                    g_streams[file] = s;
                    c->r[0] = file;
                    return;
                }
            s->f = std::fopen(host.c_str(), hm.c_str());
            trace_open("fopen", gpath, host, s->f != nullptr);
            if (!s->f) {
                std::error_code ec;
                set_guest_errno(fs::exists(host, ec) ? kEACCES : kENOENT);
                c->r[0] = 0;
                return;
            }
        }
        uint32_t file = guest_malloc(84);
        std::memset(g_guest_mem + file, 0, 84);
        std::lock_guard<std::mutex> lk(g_stream_mu);
        g_streams[file] = s;
        c->r[0] = file; } END,
    F(fclose) {
        std::shared_ptr<Stream> s;
        {
            std::lock_guard<std::mutex> lk(g_stream_mu);
            auto it = g_streams.find(c->r[0]);
            if (it == g_streams.end()) import_fatal(c, "fclose on an unknown FILE*");
            s = it->second;
            g_streams.erase(it);
        }
        if (s->f) std::fclose(s->f);
        guest_free(c->r[0]);
        c->r[0] = 0; } END,
    F(fread) {  // (ptr, size, n, FILE*)
        auto s = stream_get(c->r[3]);
        if (!s) import_fatal(c, "fread on an unknown FILE*");
        uint32_t size = c->r[1], n = c->r[2];
        if (!size || !n) { c->r[0] = 0; return; }
        std::lock_guard<std::mutex> lk(s->mu);
        if (s->view) {
            size_t k = s->view->read(s->pos, g_guest_mem + c->r[0], (size_t)size * n);
            size_t items = k / size;
            s->pos += items * size;  // like stdio: a partial item is consumed but not counted
            if (k % size) s->pos += k % size;
            c->r[0] = (uint32_t)items;
            return;
        }
        if (s->synthetic) {
            size_t avail = s->data.size() - std::min(s->pos, s->data.size());
            size_t items = std::min<size_t>(n, avail / size);
            std::memcpy(g_guest_mem + c->r[0], s->data.data() + s->pos, items * size);
            s->pos += items * size;
            c->r[0] = (uint32_t)items;
            return;
        }
        c->r[0] = (uint32_t)std::fread(g_guest_mem + c->r[0], size, n, s->f); } END,
    F(fwrite) {
        auto s = stream_get(c->r[3]);
        if (!s) {
            FILE* std_f;
            if (!stdio_std_stream(c->r[3], &std_f)) import_fatal(c, "fwrite on an unknown FILE*");
            host_log(std::string((const char*)g_guest_mem + c->r[0], (size_t)c->r[1] * c->r[2]));
            c->r[0] = c->r[2];
            return;
        }
        std::lock_guard<std::mutex> lk(s->mu);
        if (s->synthetic || s->view) { set_guest_errno(kEBADF); c->r[0] = 0; return; }
        c->r[0] = (uint32_t)std::fwrite(g_guest_mem + c->r[0], c->r[1], c->r[2], s->f); } END,
    F(fseek) {  // (FILE*, long, whence)
        auto s = stream_get(c->r[0]);
        if (!s) import_fatal(c, "fseek on an unknown FILE*");
        int32_t off = (int32_t)c->r[1];
        int whence = (int)c->r[2];
        std::lock_guard<std::mutex> lk(s->mu);
        if (s->synthetic || s->view) {
            int64_t end = s->view ? (int64_t)s->view->size() : (int64_t)s->data.size();
            int64_t base = whence == 0 ? 0 : whence == 1 ? (int64_t)s->pos : end;
            // SEEK_SET on the merged OBB view takes the offset as unsigned: with the SAART+ audio the view is past
            // 2 GiB, and SlFileHandleZipFile / SlFileSystemZip compute their positions in u32 (a negative absolute
            // offset would be invalid anyway). Below 2 GiB this is the same value.
            int64_t delta = whence == 0 && s->view ? (int64_t)c->r[1] : (int64_t)off;
            if (base + delta < 0) { set_guest_errno(kEINVAL); c->r[0] = 0xFFFFFFFFu; return; }
            s->pos = (size_t)(base + delta);
            c->r[0] = 0;
            return;
        }
        c->r[0] = std::fseek(s->f, off, whence == 0 ? SEEK_SET : whence == 1 ? SEEK_CUR : SEEK_END) == 0
                      ? 0 : (set_guest_errno(kEINVAL), 0xFFFFFFFFu); } END,
    F(ftell) {
        auto s = stream_get(c->r[0]);
        if (!s) import_fatal(c, "ftell on an unknown FILE*");
        std::lock_guard<std::mutex> lk(s->mu);
        c->r[0] = s->synthetic || s->view ? (uint32_t)s->pos : (uint32_t)std::ftell(s->f); } END,
    F(fscanf) {  // (FILE*, fmt, ...): scans the rest of the stream, then leaves it at end of file
        auto s = stream_get(c->r[0]);
        if (!s) import_fatal(c, "fscanf on an unknown FILE*");
        std::string rest;
        {
            std::lock_guard<std::mutex> lk(s->mu);
            if (s->view) {
                import_fatal(c, "fscanf on the OBB");
            } else if (s->synthetic) {
                rest = s->data.substr(std::min(s->pos, s->data.size()));
                s->pos = s->data.size();
            } else {
                char buf[4096];
                size_t k;
                while ((k = std::fread(buf, 1, sizeof buf, s->f)) > 0) rest.append(buf, k);
            }
        }
        c->r[0] = (uint32_t)guest_scan(c, rest, c->r[1], 2); } END,

    // ---- sockets: networking is stubbed by design, every socket() fails ----
    F(socket) { stub_hit("socket -> error (networking stubbed)"); set_guest_errno(kEAFNOSUPPORT); c->r[0] = 0xFFFFFFFFu; } END,
    F(bind) { stub_hit("bind -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(listen) { stub_hit("listen -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(accept) { stub_hit("accept -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(send) { stub_hit("send -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(sendto) { stub_hit("sendto -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(recv) { stub_hit("recv -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(recvfrom) { stub_hit("recvfrom -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(setsockopt) { stub_hit("setsockopt -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(shutdown) { stub_hit("shutdown -> error (networking stubbed)"); set_guest_errno(kENOTSOCK); c->r[0] = 0xFFFFFFFFu; } END,
    F(select) { stub_hit("select -> error (networking stubbed)"); set_guest_errno(kEBADF); c->r[0] = 0xFFFFFFFFu; } END,

    // ---- memory mapping: imported but never called (no callers in .text) ----
    F(mmap) import_fatal(c, "mmap called (no known caller; implement when seen)"); END,
    F(munmap) import_fatal(c, "munmap called (no known caller; implement when seen)"); END,

    // ---- dynamic loading: libandroid.so lookups of optional NDK functions ----
    F(dlopen) {
        std::string name = guest_string(c->r[0]);
        host_log("[dl] dlopen(" + name + ")\n");
        c->r[0] = name == "libandroid.so" ? 0x00000A01u : 0; } END,  // opaque handle, never dereferenced
    F(dlsym) {
        std::string name = guest_string(c->r[1]);
        uint32_t a = c->r[0] == 0x00000A01u ? ndk_dlsym(name) : 0;
        host_log("[dl] dlsym(" + name + ") -> " + (a ? "host implementation" : "NULL") + "\n");
        if (!a) stub_hit("dlsym(" + name + ") -> NULL");
        c->r[0] = a; } END,
    F(dlclose) c->r[0] = 0; END,
};

}  // namespace

bool io_fd_readable(int fd) {
    std::lock_guard<std::mutex> lk(g_fd_mu);
    auto it = g_fds.find(fd);
    if (it == g_fds.end() || it->second->kind != Fd::kPipeRead)
        return false;
    return !it->second->pipe->data.empty() || !it->second->pipe->writer_open;
}

bool io_write_stream(uint32_t file, const std::string& text) {
    FILE* std_f;
    if (stdio_std_stream(file, &std_f)) {
        host_log(text);
        return true;
    }
    auto s = stream_get(file);
    if (!s || s->synthetic || s->view)
        return false;
    std::lock_guard<std::mutex> lk(s->mu);
    std::fwrite(text.data(), 1, text.size(), s->f);
    return true;
}

std::vector<ImportDef> io_imports() { return std::vector<ImportDef>(std::begin(kIo), std::end(kIo)); }

}  // namespace guest
