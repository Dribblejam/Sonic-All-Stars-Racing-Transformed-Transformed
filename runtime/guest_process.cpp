#include "guest_process.h"

#include <fstream>
#include <iterator>

#include "guest_layout.h"
#include "host_config.h"
#include "imports.h"
#include "lifted_rt.h"

namespace guest {

bool GuestProcess::start(const std::string& so_path, std::string* err) {
    std::ifstream in(so_path, std::ios::binary);
    if (!in) {
        *err = "cannot open " + so_path;
        return false;
    }
    std::vector<uint8_t> file((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    if (!mem_.init(err, host_config().guest_space_small) || !load_elf_image(mem_, file, {kImageBase, true}, &img_, err) || !imports_init(mem_, img_, err))
        return false;
    if (!mem_.map(kMainStackTop - kMainStackSize, kMainStackSize, "main_stack", err))
        return false;
    cpu_ = CPUState{};
    cpu_.r[13] = kMainStackTop;
    return true;
}

std::vector<uint32_t> GuestProcess::constructors() const {
    std::vector<uint32_t> out;
    for (uint32_t i = 0; i < img_.init_array_count; ++i) {
        uint32_t f = mem_.read32(img_.init_array + 4 * i);
        if (f == 0 || f == 0xFFFFFFFFu)  // bionic skips 0 and -1 entries
            continue;
        out.push_back(f);
    }
    return out;
}

void GuestProcess::call(uint32_t target) {
    cpu_.r[14] = kHostReturn;
    guest_call(&cpu_, target);
    if (cpu_.r[15] != kHostReturn)
        guest_bad_return(&cpu_, kHostReturn, target);
}

}  // namespace guest
