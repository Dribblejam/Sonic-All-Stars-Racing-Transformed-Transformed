// Desktop implementation of runtime/host_vmem.h (Windows and POSIX).
#include "host_vmem.h"

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

namespace host {

void* vmem_reserve(size_t size) {
    return VirtualAlloc(nullptr, size, MEM_RESERVE, PAGE_NOACCESS);
}

void* vmem_reserve_at(void* hint, size_t size) {
    void* p = VirtualAlloc(hint, size, MEM_RESERVE, PAGE_NOACCESS);
    return p ? p : VirtualAlloc(nullptr, size, MEM_RESERVE, PAGE_NOACCESS);
}

bool vmem_commit(void* addr, size_t size) {
    return VirtualAlloc(addr, size, MEM_COMMIT, PAGE_READWRITE) != nullptr;
}

bool vmem_protect(void* addr, size_t size, int prot) {
    DWORD p = PAGE_NOACCESS;
    if (prot & kProtWrite)
        p = PAGE_READWRITE;
    else if (prot & kProtRead)
        p = PAGE_READONLY;
    DWORD old;
    return VirtualProtect(addr, size, p, &old) != 0;
}

void vmem_release(void* addr, size_t) {
    VirtualFree(addr, 0, MEM_RELEASE);
}

size_t vmem_page_size() {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    return si.dwPageSize;
}

}  // namespace host

#else
#include <sys/mman.h>
#include <unistd.h>

namespace host {

void* vmem_reserve_at(void* hint, size_t size) {
    int flags = MAP_PRIVATE | MAP_ANONYMOUS;
#ifdef MAP_NORESERVE
    flags |= MAP_NORESERVE;
#endif
    void* p = mmap(hint, size, PROT_NONE, flags, -1, 0);
    return p == MAP_FAILED ? nullptr : p;
}

void* vmem_reserve(size_t size) { return vmem_reserve_at(nullptr, size); }

bool vmem_commit(void* addr, size_t size) {
    return mprotect(addr, size, PROT_READ | PROT_WRITE) == 0;
}

bool vmem_protect(void* addr, size_t size, int prot) {
    int p = PROT_NONE;
    if (prot & kProtRead)
        p |= PROT_READ;
    if (prot & kProtWrite)
        p |= PROT_READ | PROT_WRITE;
    return mprotect(addr, size, p) == 0;
}

void vmem_release(void* addr, size_t size) {
    munmap(addr, size);
}

size_t vmem_page_size() {
    return static_cast<size_t>(sysconf(_SC_PAGESIZE));
}

}  // namespace host
#endif
