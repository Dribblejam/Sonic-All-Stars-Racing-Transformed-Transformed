/* Test double for the import layer (tools/equiv.py mirrors fake_import() in Python for Unicorn).
 * Every import returns a deterministic mix of its index and r0-r3 in r0/r1, touches nothing else,
 * and returns to lr. */
#include "guest_dispatch_table.h"

static uint32_t rotl(uint32_t x, int k) { return (x << k) | (x >> (32 - k)); }

void guest_import_call(CPUState* c, uint32_t index) {
    uint32_t x = index * 0x9E3779B1u ^ c->r[0] ^ rotl(c->r[1], 7) ^ rotl(c->r[2], 13) ^ rotl(c->r[3], 19);
    x ^= x >> 16;
    x *= 0x85EBCA6Bu;
    x ^= x >> 13;
    x *= 0xC2B2AE35u;
    x ^= x >> 16;
    c->r[0] = x;
    c->r[1] = x * 3u + index;
    c->r[15] = c->r[14];
}
