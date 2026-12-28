// Fixed guest (32-bit) address-space layout. tools/loader_check.py mirrors these values
// independently and checks them against the layout the dump tool reports.
#pragma once

#include <cstdint>

namespace guest {

constexpr uint32_t kPageSize = 0x1000;  // guest page granularity for mapping

// [0, kImageBase) stays unmapped so null and small-offset pointers fault.
// Base 0x10000 makes guest addresses equal to the Ghidra addresses used in analysis/.
constexpr uint32_t kImageBase = 0x00010000;

// One 4-byte A32 "udf #index" per imported function; the address is the import's identity.
constexpr uint32_t kImportCodeBase = 0x00C00000;
constexpr uint32_t kImportCodeStride = 4;
constexpr uint32_t kImportCodeSize = 0x00010000;

// One zero-filled block per imported data object (__sF, __stack_chk_guard, SL_IID_*, ...).
// Contents are filled in by the import layer (M5).
constexpr uint32_t kImportDataBase = 0x00C10000;
constexpr uint32_t kImportDataStride = 0x1000;
constexpr uint32_t kImportDataSize = 0x00040000;

// Host-owned guest objects (errno, strerror/localtime buffers, ...), allocated by the import layer.
constexpr uint32_t kRuntimeDataBase = 0x00C50000;
constexpr uint32_t kRuntimeDataSize = 0x00010000;

// Guest heap for malloc & co., committed on demand.
constexpr uint32_t kHeapBase = 0x10000000;
constexpr uint32_t kHeapLimit = 0x70000000;

// Main guest thread stack (grows down from kMainStackTop). Further thread stacks go below it.
constexpr uint32_t kMainStackSize = 0x00100000;
constexpr uint32_t kMainStackTop = 0x7F000000;

constexpr uint32_t align_down(uint32_t v, uint32_t a) { return v & ~(a - 1); }
constexpr uint64_t align_up(uint64_t v, uint64_t a) { return (v + a - 1) & ~(a - 1); }

// A32 permanently-undefined instruction carrying a 16-bit immediate (UDF #imm16).
constexpr uint32_t udf_a32(uint32_t imm16) {
    return 0xE7F000F0u | ((imm16 & 0xFFF0u) << 4) | (imm16 & 0xFu);
}

}  // namespace guest
