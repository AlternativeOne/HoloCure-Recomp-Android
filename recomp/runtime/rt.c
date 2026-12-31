// Minimal runtime backing for lifted code: dispatch + diagnostics.
#include "rt.h"
#include "rt_ext.h"

#include <stdio.h>
#include <stdlib.h>

// Open-addressed table for indirect calls; capacity well above ~84k targets.
#define MAP_BITS 18
#define MAP_CAP  (1u << MAP_BITS)
#define MAP_MASK (MAP_CAP - 1u)

static struct { uint64_t addr; lifted_fn fn; } g_map[MAP_CAP];
static unsigned g_map_n;

static inline unsigned hash_addr(uint64_t a) {
    a *= 0x9e3779b97f4a7c15ull;
    return (unsigned)(a >> (64 - MAP_BITS));
}

void rt_register(uint64_t addr, lifted_fn fn) {
    if (g_map_n * 4 >= MAP_CAP * 3) return;   // keep load factor < 0.75
    unsigned i = hash_addr(addr);
    while (g_map[i].addr) {
        if (g_map[i].addr == addr) { g_map[i].fn = fn; return; }
        i = (i + 1) & MAP_MASK;
    }
    g_map[i].addr = addr;
    g_map[i].fn = fn;
    g_map_n++;
}

lifted_fn rt_lookup(uint64_t a) {
    unsigned i = hash_addr(a);
    while (g_map[i].addr) {
        if (g_map[i].addr == a) return g_map[i].fn;
        i = (i + 1) & MAP_MASK;
    }
    return 0;
}

// Addresses whose registered function is a native binding, not lifted code.
#define NAT_CAP 4096
static uint64_t g_native[NAT_CAP];
void rt_register_native(uint64_t addr, lifted_fn fn) {
    rt_register(addr, fn);
    uint32_t i = (uint32_t)((addr * 0x9E3779B97F4A7C15ull) >> 52) & (NAT_CAP - 1);
    while (g_native[i] && g_native[i] != addr) i = (i + 1) & (NAT_CAP - 1);
    g_native[i] = addr;
}
int rt_is_native(uint64_t addr) {
    uint32_t i = (uint32_t)((addr * 0x9E3779B97F4A7C15ull) >> 52) & (NAT_CAP - 1);
    while (g_native[i]) {
        if (g_native[i] == addr) return 1;
        i = (i + 1) & (NAT_CAP - 1);
    }
    return 0;
}

void rt_call_indirect(CPU *c, uint64_t a) {
    lifted_fn f = rt_lookup(a);
    if (f) {
        if (rt_is_native(a)) rt_run_native(f, c);
        else rt_run_guest(f, c);
        return;
    }
    rt_call_native(c, a);
}

__attribute__((weak))
void rt_call_native(CPU *c, uint64_t a) {
    rt_call_foreign(c, a);
}

void rt_unimplemented(const char *what, uint64_t addr) {
    fprintf(stderr, "[rt] unimplemented insn '%s' at 0x%llx\n",
            what, (unsigned long long)addr);
    abort();
}
