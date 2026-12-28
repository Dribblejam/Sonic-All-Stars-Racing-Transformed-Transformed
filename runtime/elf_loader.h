// Loads an ARM ELF32 shared library into GuestMemory at a fixed base, the way bionic's
// linker would (BIND_NOW, REL relocations), except that imports are bound to unique guest
// trampoline / data-object addresses instead of other libraries.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "guest_memory.h"

namespace guest {

struct LoadedSegment {
    uint32_t vaddr, memsz, filesz, offset, flags;  // from the program header
    uint32_t map_start, map_size;                  // guest range committed for it
};

struct ImportEntry {
    enum Kind { kCode, kData };
    uint32_t sym_index;
    std::string name;
    Kind kind;
    bool weak;
    uint32_t guest_addr;
    uint32_t relocs;  // number of relocations bound to it
};

struct LoadedImage {
    uint32_t base = 0;
    std::vector<LoadedSegment> segments;
    std::vector<ImportEntry> imports;  // ordered by dynsym index
    uint32_t init_array = 0, init_array_count = 0;
    uint32_t fini_array = 0, fini_array_count = 0;
    uint32_t n_relative = 0, n_jump_slot = 0, n_glob_dat = 0;
    uint32_t n_text_relocs = 0;  // relocations landing in a non-writable segment (DT_TEXTREL)
    uint32_t exidx_start = 0, exidx_size = 0;  // PT_ARM_EXIDX (guest address, bytes)
};

struct LoaderConfig {
    uint32_t image_base;
    bool apply_protection = true;  // text read-only and GNU_RELRO read-only after relocation
};

// Returns false and sets *err on any unsupported or inconsistent input; never skips silently.
bool load_elf_image(GuestMemory& mem, const std::vector<uint8_t>& file, const LoaderConfig& cfg,
                    LoadedImage* out, std::string* err);

}  // namespace guest
