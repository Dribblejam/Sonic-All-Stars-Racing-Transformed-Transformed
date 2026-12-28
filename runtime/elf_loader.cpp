#include "elf_loader.h"

#include <cstdio>
#include <cstring>
#include <map>

#include "guest_layout.h"
#include "host_vmem.h"

namespace guest {
namespace {

// ELF32 constants and layouts (own definitions: <elf.h> is not available on Windows).
constexpr uint32_t PT_LOAD = 1, PT_DYNAMIC = 2, PT_GNU_RELRO = 0x6474e552, PT_ARM_EXIDX = 0x70000001;
constexpr uint32_t PF_W = 2;
constexpr int32_t DT_NULL = 0, DT_PLTRELSZ = 2, DT_STRTAB = 5, DT_SYMTAB = 6, DT_RELA = 7,
                  DT_STRSZ = 10, DT_SYMENT = 11, DT_REL = 17, DT_RELSZ = 18, DT_RELENT = 19,
                  DT_PLTREL = 20, DT_JMPREL = 23, DT_INIT = 12, DT_FINI = 13, DT_INIT_ARRAY = 25,
                  DT_FINI_ARRAY = 26, DT_INIT_ARRAYSZ = 27, DT_FINI_ARRAYSZ = 28,
                  DT_PREINIT_ARRAY = 32;
constexpr uint32_t R_ARM_GLOB_DAT = 21, R_ARM_JUMP_SLOT = 22, R_ARM_RELATIVE = 23;
constexpr uint8_t STT_OBJECT = 1, STT_FUNC = 2, STB_WEAK = 2;
constexpr uint16_t SHN_UNDEF = 0;

struct Ehdr {
    uint8_t ident[16];
    uint16_t type, machine;
    uint32_t version, entry, phoff, shoff, flags;
    uint16_t ehsize, phentsize, phnum, shentsize, shnum, shstrndx;
};
struct Phdr {
    uint32_t type, offset, vaddr, paddr, filesz, memsz, flags, align;
};
struct Sym {
    uint32_t name, value, size;
    uint8_t info, other;
    uint16_t shndx;
};
static_assert(sizeof(Ehdr) == 52 && sizeof(Phdr) == 32 && sizeof(Sym) == 16, "ELF32 layout");

template <typename T>
bool read_at(const std::vector<uint8_t>& f, uint64_t off, T* out) {
    if (off + sizeof(T) > f.size())
        return false;
    std::memcpy(out, f.data() + off, sizeof(T));
    return true;
}

std::string hex(uint32_t v) {
    char b[16];
    std::snprintf(b, sizeof b, "0x%x", v);
    return b;
}

}  // namespace

bool load_elf_image(GuestMemory& mem, const std::vector<uint8_t>& file, const LoaderConfig& cfg,
                    LoadedImage* out, std::string* err) {
    Ehdr eh;
    if (!read_at(file, 0, &eh) || std::memcmp(eh.ident, "\x7f" "ELF", 4) != 0) {
        *err = "not an ELF file";
        return false;
    }
    if (eh.ident[4] != 1 || eh.ident[5] != 1 || eh.machine != 40 || eh.type != 3) {
        *err = "expected ELF32 little-endian ARM ET_DYN";
        return false;
    }
    if (eh.phentsize != sizeof(Phdr)) {
        *err = "unexpected phentsize";
        return false;
    }
    std::vector<Phdr> ph(eh.phnum);
    for (uint16_t i = 0; i < eh.phnum; ++i)
        if (!read_at(file, uint64_t(eh.phoff) + i * sizeof(Phdr), &ph[i])) {
            *err = "truncated program headers";
            return false;
        }

    LoadedImage img;
    img.base = cfg.image_base;
    const uint32_t B = cfg.image_base;

    // 1. Map PT_LOAD segments. Rule: commit the guest-page-aligned span of [vaddr, vaddr+memsz),
    //    copy file[offset, offset+filesz) to vaddr, leave every other byte of the span zero
    //    (.bss and the alignment slop on either side).
    for (const Phdr& p : ph) {
        if (p.type != PT_LOAD)
            continue;
        if (p.filesz > p.memsz || uint64_t(p.offset) + p.filesz > file.size()) {
            *err = "PT_LOAD at " + hex(p.vaddr) + " has bad sizes";
            return false;
        }
        uint64_t gs = uint64_t(B) + p.vaddr, ge = gs + p.memsz;
        uint32_t ms = align_down(static_cast<uint32_t>(gs), kPageSize);
        uint64_t me = align_up(ge, kPageSize);
        if (me > kImportCodeBase) {
            *err = "image does not fit below the import trampoline region";
            return false;
        }
        LoadedSegment s{p.vaddr, p.memsz, p.filesz, p.offset, p.flags, ms,
                        static_cast<uint32_t>(me - ms)};
        if (!mem.map(s.map_start, s.map_size, "PT_LOAD@" + hex(p.vaddr), err))
            return false;
        mem.write(static_cast<uint32_t>(gs), file.data() + p.offset, p.filesz);
        img.segments.push_back(s);
    }
    if (img.segments.empty()) {
        *err = "no PT_LOAD segments";
        return false;
    }
    // vaddr -> file offset, for reading dynamic tables straight from the file.
    auto file_off = [&](uint32_t vaddr, uint32_t size, uint64_t* off) {
        for (const LoadedSegment& s : img.segments)
            if (vaddr >= s.vaddr && uint64_t(vaddr) + size <= uint64_t(s.vaddr) + s.filesz) {
                *off = uint64_t(s.offset) + (vaddr - s.vaddr);
                return true;
            }
        return false;
    };
    auto writable_at = [&](uint32_t vaddr) {
        for (const LoadedSegment& s : img.segments)
            if (vaddr >= s.vaddr && vaddr < uint64_t(s.vaddr) + s.memsz)
                return (s.flags & PF_W) != 0;
        return false;
    };

    // 2. Dynamic section.
    const Phdr* dynp = nullptr;
    for (const Phdr& p : ph)
        if (p.type == PT_DYNAMIC)
            dynp = &p;
    if (!dynp) {
        *err = "no PT_DYNAMIC";
        return false;
    }
    std::map<int32_t, uint32_t> dt;
    for (uint32_t i = 0; i * 8 < dynp->filesz; ++i) {
        int32_t tag;
        uint32_t val;
        if (!read_at(file, uint64_t(dynp->offset) + i * 8, &tag) ||
            !read_at(file, uint64_t(dynp->offset) + i * 8 + 4, &val)) {
            *err = "truncated dynamic section";
            return false;
        }
        if (tag == DT_NULL)
            break;
        dt[tag] = val;
    }
    if (dt.count(DT_RELA) || (dt.count(DT_PLTREL) && dt[DT_PLTREL] != DT_REL)) {
        *err = "RELA relocations are not supported";
        return false;
    }
    if (dt.count(DT_RELENT) && dt[DT_RELENT] != 8) {
        *err = "unexpected DT_RELENT";
        return false;
    }
    if (dt.count(DT_SYMENT) && dt[DT_SYMENT] != sizeof(Sym)) {
        *err = "unexpected DT_SYMENT";
        return false;
    }
    if (dt.count(DT_PREINIT_ARRAY) || dt.count(DT_INIT) || dt.count(DT_FINI)) {
        *err = "DT_PREINIT_ARRAY / DT_INIT / DT_FINI present: loader must be extended to report them";
        return false;
    }
    uint64_t symtab_off = 0, strtab_off = 0;
    if (!file_off(dt[DT_SYMTAB], sizeof(Sym), &symtab_off) ||
        !file_off(dt[DT_STRTAB], dt[DT_STRSZ], &strtab_off)) {
        *err = "symbol/string table not in a loaded segment";
        return false;
    }
    auto sym_at = [&](uint32_t idx, Sym* s) { return read_at(file, symtab_off + uint64_t(idx) * sizeof(Sym), s); };
    auto sym_name = [&](const Sym& s) {
        if (s.name >= dt[DT_STRSZ])
            return std::string("?");
        const char* p = reinterpret_cast<const char*>(file.data() + strtab_off + s.name);
        return std::string(p, strnlen(p, dt[DT_STRSZ] - s.name));
    };

    struct Rel {
        uint32_t offset, info;
    };
    std::vector<Rel> rels;
    auto add_rels = [&](int32_t tag_addr, int32_t tag_size) {
        if (!dt.count(tag_addr))
            return true;
        uint64_t off;
        if (!file_off(dt[tag_addr], dt[tag_size], &off))
            return false;
        for (uint32_t i = 0; i * 8 < dt[tag_size]; ++i) {
            Rel r;
            read_at(file, off + i * 8, &r);
            rels.push_back(r);
        }
        return true;
    };
    if (!add_rels(DT_REL, DT_RELSZ) || !add_rels(DT_JMPREL, DT_PLTRELSZ)) {
        *err = "relocation table not in a loaded segment";
        return false;
    }

    // 3. Assign import addresses: one per undefined symbol referenced by a relocation, ordered
    //    by dynsym index. Function imports get a UDF trampoline, data imports a zeroed block.
    std::map<uint32_t, ImportEntry> imports;
    for (const Rel& r : rels) {
        uint32_t type = r.info & 0xff, si = r.info >> 8;
        if (type == R_ARM_RELATIVE)
            continue;
        if (type != R_ARM_JUMP_SLOT && type != R_ARM_GLOB_DAT) {
            *err = "unsupported relocation type " + std::to_string(type) + " at " + hex(r.offset);
            return false;
        }
        Sym s;
        if (si == 0 || !sym_at(si, &s)) {
            *err = "relocation at " + hex(r.offset) + " has no symbol";
            return false;
        }
        if (s.shndx != SHN_UNDEF) {
            *err = "relocation against defined symbol " + sym_name(s) + " (not expected for this library)";
            return false;
        }
        uint8_t st = s.info & 0xf;
        ImportEntry::Kind kind;
        if (type == R_ARM_JUMP_SLOT || st == STT_FUNC)
            kind = ImportEntry::kCode;
        else if (st == STT_OBJECT)
            kind = ImportEntry::kData;
        else {
            *err = "GLOB_DAT against untyped symbol " + sym_name(s);
            return false;
        }
        auto it = imports.find(si);
        if (it == imports.end()) {
            ImportEntry e{si, sym_name(s), kind, (s.info >> 4) == STB_WEAK, 0, 0};
            it = imports.emplace(si, e).first;
        } else if (it->second.kind != kind) {
            *err = "symbol " + it->second.name + " used both as code and data";
            return false;
        }
        it->second.relocs++;
    }
    uint32_t n_code = 0, n_data = 0;
    for (auto& kv : imports) {
        ImportEntry& e = kv.second;
        if (e.kind == ImportEntry::kCode) {
            if ((n_code + 1) * kImportCodeStride > kImportCodeSize || n_code > 0xffff) {
                *err = "too many code imports";
                return false;
            }
            e.guest_addr = kImportCodeBase + n_code++ * kImportCodeStride;
        } else {
            if ((n_data + 1) * kImportDataStride > kImportDataSize) {
                *err = "too many data imports";
                return false;
            }
            e.guest_addr = kImportDataBase + n_data++ * kImportDataStride;
        }
        img.imports.push_back(e);
    }
    if (!mem.map(kImportCodeBase, kImportCodeSize, "import_code", err) ||
        !mem.map(kImportDataBase, kImportDataSize, "import_data", err))
        return false;
    for (uint32_t i = 0; i < kImportCodeSize / kImportCodeStride; ++i)
        mem.write32(kImportCodeBase + i * kImportCodeStride, i < n_code ? udf_a32(i) : udf_a32(0xffff));

    // 4. Apply relocations (bionic semantics for REL on ARM):
    //    RELATIVE: *P += B   JUMP_SLOT / GLOB_DAT: *P = S (in-place addend ignored).
    for (const Rel& r : rels) {
        uint32_t type = r.info & 0xff;
        uint64_t P = uint64_t(B) + r.offset;
        if (r.offset % 4 || !mem.is_mapped(static_cast<uint32_t>(P), 4)) {
            *err = "relocation target " + hex(r.offset) + " unaligned or outside the image";
            return false;
        }
        if (!writable_at(r.offset))
            img.n_text_relocs++;
        uint32_t p = static_cast<uint32_t>(P);
        if (type == R_ARM_RELATIVE) {
            mem.write32(p, mem.read32(p) + B);
            img.n_relative++;
        } else {
            mem.write32(p, imports.at(r.info >> 8).guest_addr);
            (type == R_ARM_JUMP_SLOT ? img.n_jump_slot : img.n_glob_dat)++;
        }
    }

    for (const Phdr& p : ph)
        if (p.type == PT_ARM_EXIDX) {
            img.exidx_start = B + p.vaddr;
            img.exidx_size = p.memsz;
        }
    if (dt.count(DT_INIT_ARRAY)) {
        img.init_array = B + dt[DT_INIT_ARRAY];
        img.init_array_count = dt[DT_INIT_ARRAYSZ] / 4;
    }
    if (dt.count(DT_FINI_ARRAY)) {
        img.fini_array = B + dt[DT_FINI_ARRAY];
        img.fini_array_count = dt[DT_FINI_ARRAYSZ] / 4;
    }

    // 5. Protection, as bionic does after relocation: non-writable segments and GNU_RELRO become
    //    read-only, so stray guest writes into them fault loudly on the host.
    if (cfg.apply_protection) {
        for (const LoadedSegment& s : img.segments)
            if (!(s.flags & PF_W) && !mem.protect(s.map_start, s.map_size, host::kProtRead)) {
                *err = "protect failed for text segment";
                return false;
            }
        for (const Phdr& p : ph)
            if (p.type == PT_GNU_RELRO) {
                uint32_t s = align_down(B + p.vaddr, kPageSize);
                uint32_t e = align_down(B + p.vaddr + p.memsz, kPageSize);
                if (e > s && !mem.protect(s, e - s, host::kProtRead)) {
                    *err = "protect failed for GNU_RELRO";
                    return false;
                }
            }
    }
    *out = std::move(img);
    return true;
}

}  // namespace guest
