// One guest process: address space, loaded library, import layer, main thread.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "cpu_state.h"
#include "elf_loader.h"
#include "guest_memory.h"

namespace guest {

// Return address handed to code the host calls into; an unused import trampoline slot.
constexpr uint32_t kHostReturn = 0x00C0FFFC;

class GuestProcess {
public:
    bool start(const std::string& so_path, std::string* err);

    // init_array entries (relocated; bit0 = Thumb), excluding the NULL terminator
    std::vector<uint32_t> constructors() const;

    // Call guest code at `target` on the main thread with lr = kHostReturn and check that it returns there.
    void call(uint32_t target);

    GuestMemory& mem() { return mem_; }
    const LoadedImage& image() const { return img_; }
    CPUState& cpu() { return cpu_; }

private:
    GuestMemory mem_;
    LoadedImage img_;
    CPUState cpu_{};
};

}  // namespace guest
