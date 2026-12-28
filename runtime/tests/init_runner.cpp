// M6: run the library's init_array constructors through the lifted code with the real import layer.
//
// usage: init_runner <lib.so> [--trace]     (--trace logs every import call to stdout)
// Prints one line per constructor: index, address, imports called, heap in use, and stops (non-zero
// exit, loud message) at the first guest trap or unimplemented import.
#include <cstdio>
#include <cstring>

#include "guest_process.h"
#include "imports.h"

int main(int argc, char** argv) {
    if (argc < 2) {
        std::printf("usage: %s <lib.so> [--trace]\n", argv[0]);
        return 2;
    }
    guest::GuestProcess p;
    std::string err;
    if (!p.start(argv[1], &err)) {
        std::printf("start failed: %s\n", err.c_str());
        return 1;
    }
    bool trace = argc > 2 && std::strcmp(argv[2], "--trace") == 0;
    if (trace)
        guest::imports_set_trace(stdout);
    auto ctors = p.constructors();
    std::printf("%zu constructors\n", ctors.size());
    for (size_t i = 0; i < ctors.size(); ++i) {
        uint64_t before = guest::imports_call_count();
        std::printf("[%3zu] 0x%08x ...", i, ctors[i]);
        std::fflush(stdout);
        if (trace)
            std::printf("\n");
        p.call(ctors[i]);
        std::printf(" ok  imports=%llu  sp=0x%08x\n", (unsigned long long)(guest::imports_call_count() - before),
                    p.cpu().r[13]);
        std::fflush(stdout);
    }
    std::printf("all %zu constructors returned\n", ctors.size());
    return 0;
}
