// SAART+: writes the merged view of <obb zip> + <add-on zip> to <out> (runtime/obb_overlay.cpp), reading it back in odd
// chunk sizes; tools/tests/obb_overlay_check.py builds the inputs and checks the result with Python's zipfile.
// usage: obb_overlay_test <obb> <addon> <out>
#include <cstdio>
#include <string>

#include "../host_config.h"
#include "../obb_overlay.h"

namespace guest {
HostConfig& host_config() { static HostConfig c; return c; }
void host_log(const std::string& s) { std::fputs(s.c_str(), stdout); }
}  // namespace guest

int main(int argc, char** argv) {
    if (argc != 4) return 2;
    auto v = guest::ObbView::open(argv[1], argv[2]);
    if (!v) { std::puts("no view"); return 1; }
    FILE* out = std::fopen(argv[3], "wb");
    std::string buf(7919, '\0');  // a prime chunk size: reads cross every segment boundary
    for (uint64_t pos = 0; pos < v->size();) {
        size_t k = v->read(pos, &buf[0], buf.size());
        if (!k) { std::puts("short read"); return 1; }
        std::fwrite(buf.data(), 1, k, out);
        pos += k;
    }
    std::fclose(out);
    std::printf("size %llu\n", (unsigned long long)v->size());
    return 0;
}
