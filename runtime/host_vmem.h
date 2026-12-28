// Host virtual-memory primitives used by GuestMemory. Implemented per platform
// (platform/desktop/host_vmem.cpp); the runtime itself stays OS-independent.
#pragma once

#include <cstddef>

namespace host {

enum VmemProt : int {
    kProtNone = 0,
    kProtRead = 1,
    kProtWrite = 2,
};

// Reserve address space without committing memory. Returns nullptr on failure.
void* vmem_reserve(size_t size);
// Same, preferring address `hint` (not forced: the result may be elsewhere; the caller checks).
void* vmem_reserve_at(void* hint, size_t size);
// Commit a page-aligned range inside a reservation as zero-filled read/write memory.
bool vmem_commit(void* addr, size_t size);
// Change protection of a committed, page-aligned range.
bool vmem_protect(void* addr, size_t size, int prot);
// Release a whole reservation made by vmem_reserve.
void vmem_release(void* addr, size_t size);
// Host page size (4 KiB on x86-64 Windows, 16 KiB on Apple arm64).
size_t vmem_page_size();

}  // namespace host
