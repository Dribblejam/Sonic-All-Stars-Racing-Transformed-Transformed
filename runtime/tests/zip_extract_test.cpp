// Checks platform/common/zip_extract.cpp: extracts entries from the owner's APK and compares them byte for byte
// with reference files (zip_extract verifies size and CRC-32 itself as well).
// usage: zip_extract_test <apk> <entry> <reference file> [<entry> <reference file>]...
#include <cstdio>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "zip_extract.h"

static std::vector<char> slurp(const std::string& p) {
    std::ifstream f(p, std::ios::binary);
    return std::vector<char>(std::istreambuf_iterator<char>(f), {});
}

int main(int argc, char** argv) {
    if (argc < 4 || (argc - 2) % 2) {
        std::printf("usage: %s <apk> <entry> <reference> [<entry> <reference>]...\n", argv[0]);
        return 2;
    }
    int fails = 0;
    for (int i = 2; i + 1 < argc; i += 2) {
        std::string out = "build/zip_extract_test.out", err;
        bool ok = app::zip_extract(argv[1], argv[i], out, &err);
        bool same = ok && slurp(out) == slurp(argv[i + 1]);
        std::printf("%s  %s  %s\n", same ? "PASS" : "FAIL", argv[i], ok ? (same ? "" : "(differs from reference)") : err.c_str());
        fails += !same;
        std::remove(out.c_str());
    }
    return fails ? 1 : 0;
}
