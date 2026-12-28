// M3 verification helper: load the library with the runtime loader and dump the resulting
// guest memory so tools/loader_check.py can compare it with an independent Unicorn mapping.
//
// usage: loader_dump <lib.so> <out_dir>
// writes: layout.txt, regions.txt, region_<start>.bin per mapped region, imports.csv, summary.txt
#include <cstdio>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "elf_loader.h"
#include "guest_layout.h"
#include "guest_memory.h"

static bool write_file(const std::string& path, const void* data, size_t n) {
    std::ofstream f(path, std::ios::binary);
    f.write(static_cast<const char*>(data), static_cast<std::streamsize>(n));
    return bool(f);
}

int main(int argc, char** argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: %s <lib.so> <out_dir>\n", argv[0]);
        return 2;
    }
    std::ifstream in(argv[1], std::ios::binary);
    if (!in) {
        std::fprintf(stderr, "cannot open %s\n", argv[1]);
        return 1;
    }
    std::vector<uint8_t> file((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    std::string out = argv[2], err;

    guest::GuestMemory mem;
    if (!mem.init(&err)) {
        std::fprintf(stderr, "guest memory: %s\n", err.c_str());
        return 1;
    }
    guest::LoaderConfig cfg{guest::kImageBase, true};
    guest::LoadedImage img;
    if (!guest::load_elf_image(mem, file, cfg, &img, &err)) {
        std::fprintf(stderr, "load failed: %s\n", err.c_str());
        return 1;
    }

    FILE* f = std::fopen((out + "/layout.txt").c_str(), "w");
    std::fprintf(f, "page_size 0x%x\nimage_base 0x%x\nimport_code_base 0x%x\nimport_code_stride 0x%x\n"
                 "import_code_size 0x%x\nimport_data_base 0x%x\nimport_data_stride 0x%x\nimport_data_size 0x%x\n",
                 guest::kPageSize, guest::kImageBase, guest::kImportCodeBase, guest::kImportCodeStride,
                 guest::kImportCodeSize, guest::kImportDataBase, guest::kImportDataStride, guest::kImportDataSize);
    std::fclose(f);

    f = std::fopen((out + "/regions.txt").c_str(), "w");
    for (const guest::Region& r : mem.regions()) {
        std::fprintf(f, "0x%08x 0x%08x %s\n", r.start, r.size, r.name.c_str());
        char name[64];
        std::snprintf(name, sizeof name, "/region_%08x.bin", r.start);
        if (!write_file(out + name, mem.host(r.start), r.size)) {
            std::fprintf(stderr, "write failed\n");
            return 1;
        }
    }
    std::fclose(f);

    f = std::fopen((out + "/imports.csv").c_str(), "w");
    std::fprintf(f, "sym_index,name,kind,weak,guest_addr,relocs\n");
    for (const guest::ImportEntry& e : img.imports)
        std::fprintf(f, "%u,%s,%s,%d,0x%08x,%u\n", e.sym_index, e.name.c_str(),
                     e.kind == guest::ImportEntry::kCode ? "code" : "data", e.weak ? 1 : 0, e.guest_addr, e.relocs);
    std::fclose(f);

    f = std::fopen((out + "/summary.txt").c_str(), "w");
    for (const guest::LoadedSegment& s : img.segments)
        std::fprintf(f, "segment vaddr 0x%x memsz 0x%x filesz 0x%x offset 0x%x flags %u map 0x%08x+0x%x\n",
                     s.vaddr, s.memsz, s.filesz, s.offset, s.flags, s.map_start, s.map_size);
    std::fprintf(f, "relative %u\njump_slot %u\nglob_dat %u\ntext_relocs %u\n", img.n_relative, img.n_jump_slot,
                 img.n_glob_dat, img.n_text_relocs);
    std::fprintf(f, "init_array 0x%08x %u\nfini_array 0x%08x %u\nimports %zu\n", img.init_array,
                 img.init_array_count, img.fini_array, img.fini_array_count, img.imports.size());
    std::fclose(f);

    std::printf("loaded: %zu segments, %u RELATIVE, %u JUMP_SLOT, %u GLOB_DAT, %u text relocs, %zu imports\n",
                img.segments.size(), img.n_relative, img.n_jump_slot, img.n_glob_dat, img.n_text_relocs,
                img.imports.size());
    return 0;
}
