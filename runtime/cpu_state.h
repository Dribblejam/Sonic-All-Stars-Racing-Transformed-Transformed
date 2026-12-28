// Guest CPU state for one guest thread. Layout is mirrored by tools/equiv.py (ctypes); change both.
#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct CPUState {
    uint32_t r[16];
    uint32_t n, z, c, v;  // APSR condition flags, each 0 or 1
    uint32_t q;           // APSR.Q sticky saturation flag, 0 or 1
    uint32_t ge;          // APSR.GE[3:0]
    uint32_t fpscr;       // NZCV (31:28) and control bits; cumulative exception bits (7,4:0) not modeled
    uint32_t pad_;
    union {
        uint64_t d[32];  // VFP/NEON D0-D31 (Q[i] = D[2i]:D[2i+1])
        uint32_t s[64];  // S[i] aliases word i: S[2k] = low half of D[k] (little-endian host)
    };
} CPUState;

#ifdef __cplusplus
}
#endif
