// Decodes an ETC1 block stream with the runtime decoder, for tools/etc1_check.py.
// usage: etc1_check <in.etc1> <w> <h> <out.rgb>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

namespace guest {
void etc1_decode_rgb(const uint8_t* src, int w, int h, uint8_t* rgb);
}

int main(int argc, char** argv) {
    if (argc != 5) return 2;
    int w = std::atoi(argv[2]), h = std::atoi(argv[3]);
    std::vector<uint8_t> in((size_t)((w + 3) / 4) * ((h + 3) / 4) * 8), out((size_t)w * h * 3);
    FILE* f = std::fopen(argv[1], "rb");
    if (!f || std::fread(in.data(), 1, in.size(), f) != in.size()) return 1;
    std::fclose(f);
    guest::etc1_decode_rgb(in.data(), w, h, out.data());
    f = std::fopen(argv[4], "wb");
    if (!f) return 1;
    std::fwrite(out.data(), 1, out.size(), f);
    return std::fclose(f) == 0 ? 0 : 1;
}
