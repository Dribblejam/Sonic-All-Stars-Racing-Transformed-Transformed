/* Guest code address -> lifted host function table (generated: recomp/generated/lifted_table.c). */
#ifndef GUEST_DISPATCH_TABLE_H
#define GUEST_DISPATCH_TABLE_H

#include <stdint.h>

#include "cpu_state.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef void (*LiftedFnPtr)(CPUState*);
typedef struct LiftedEntry {
    uint32_t key;  /* guest address | 1 for Thumb entries; sorted ascending */
    LiftedFnPtr fn;
} LiftedEntry;

extern const LiftedEntry lifted_fn_table[];
extern const uint32_t lifted_fn_count;

/* Import layer (runtime/imports.cpp, or a test double): run import `index` (its position in the
 * loader's import table), then set c->r[15] = c->r[14]. */
void guest_import_call(CPUState* c, uint32_t index);

#ifdef __cplusplus
}
#endif
#endif
