// Hand-written replacements for the game's hottest SIMD maths helpers (runtime/fast_math.cpp).
#pragma once

#include "lifted_rt.h"

#ifdef __cplusplus
extern "C" {
#endif
void fast_math_install(void);  // sets their override_fn_<addr> pointers (AArch64 hosts; elsewhere nothing)
#ifdef __cplusplus
}
#endif
