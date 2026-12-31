// Host test for rt_call_foreign: vtable slot remap, argument marshaling,
// rejection of guest/garbage targets.
#include "rt.h"
#include "rt_ext.h"

#include <stdio.h>

static int g_fail;
#define CHECK(cond, ...) do { if (!(cond)) { g_fail++; printf("  FAIL: " __VA_ARGS__); printf("\n"); } } while (0)

// ---- a fake runner object with an Itanium-shaped vtable ---------------------
typedef struct { void *vptr; } Obj;
typedef struct { uint64_t v; int flags, kind; } RV;   // RValue-shaped
static RV ref_store[8], refl_store[8];
static int dtor_calls;
static uint64_t f_d2(void *self)            { (void)self; dtor_calls++; return 0; }
static uint64_t f_d0(void *self)            { (void)self; dtor_calls++; return 0; }
static RV *getref(void *self, int i)        { (void)self; return &ref_store[i & 7]; }
static RV *getrefl(void *self, int i)       { (void)self; return &refl_store[i & 7]; }
static void *itanium_vtable[4] = { (void *)f_d2, (void *)f_d0, (void *)getref, (void *)getrefl };

// ---- marshaling probes ------------------------------------------------------
static uint64_t sum8(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                     uint64_t e, uint64_t f, uint64_t g, uint64_t h)
{
    return a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + 8 * h;
}
static double g_d0, g_d1;
static uint64_t take_doubles(double x, double y) { g_d0 = x; g_d1 = y; return 7; }

static uint64_t g_stack[256];
static CPU fresh(void)
{
    CPU c;
    memset(&c, 0, sizeof c);
    c.r[RSP] = (uint64_t)(uintptr_t)&g_stack[64];   // [rsp] = pushed return address
    MEM64(c.r[RSP]) = 0xdead0000ull;
    return c;
}

int main(void)
{
    printf("== rt_call_foreign ==\n");

    // 1. guest does: mov rax,[rcx]; call [rax+0x10]  (MSVC slot 2 = GetYYVarRefL)
    Obj o = { itanium_vtable };
    rt_foreign_remap_add((uint64_t)(uintptr_t)getref, (uint64_t)(uintptr_t)getrefl);
    CPU c = fresh();
    c.r[RCX] = (uint64_t)(uintptr_t)&o;
    c.r[RDX] = 5;
    uint64_t vp = MEM64(c.r[RCX]);
    rt_call_foreign(&c, MEM64(vp + 0x10));
    CHECK(c.r[RAX] == (uint64_t)(uintptr_t)&refl_store[5],
          "slot 0x10 should reach GetYYVarRefL(5), got %p", (void *)(uintptr_t)c.r[RAX]);
    CHECK(dtor_calls == 0, "destructor must not be called");
    printf("  MSVC slot 0x10 -> Itanium GetYYVarRefL  %s\n", g_fail ? "FAIL" : "ok");

    // 2. all eight integer argument positions, four of them on the stack
    int before = g_fail;
    c = fresh();
    c.r[RCX] = 1; c.r[RDX] = 2; c.r[R8] = 3; c.r[R9] = 4;
    MEM64(c.r[RSP] + 0x28) = 5; MEM64(c.r[RSP] + 0x30) = 6;
    MEM64(c.r[RSP] + 0x38) = 7; MEM64(c.r[RSP] + 0x40) = 8;
    rt_call_foreign(&c, (uint64_t)(uintptr_t)sum8);
    CHECK(c.r[RAX] == 1 + 4 + 9 + 16 + 25 + 36 + 49 + 64, "sum8 = %llu", (unsigned long long)c.r[RAX]);
    printf("  8 integer args (4 regs + 4 stack)       %s\n", g_fail == before ? "ok" : "FAIL");

    // 3. leading floating point arguments come from xmm0/xmm1
    before = g_fail;
    c = fresh();
    x_setsd(&c, 0, 1.5); x_setsd(&c, 1, -2.25);
    rt_call_foreign(&c, (uint64_t)(uintptr_t)take_doubles);
    CHECK(g_d0 == 1.5 && g_d1 == -2.25, "doubles %g %g", g_d0, g_d1);
    CHECK(c.r[RAX] == 7, "rax");
    printf("  floating point args xmm0/xmm1           %s\n", g_fail == before ? "ok" : "FAIL");

    // 4. garbage targets are refused, and rax is left defined
    before = g_fail;
    c = fresh();
    c.r[RAX] = 0x4141414141414141ull;
    rt_call_foreign(&c, 0x1234);
    CHECK(c.r[RAX] == 0, "rejected call must zero rax");
    c.r[RAX] = 0x4242;
    rt_unbound(&c, 0x140001234ull, "test");
    CHECK(c.r[RAX] == 0, "unbound primitive must zero rax");
    printf("  rejected / unbound targets zero rax     %s\n", g_fail == before ? "ok" : "FAIL");


    // 5. slot +0x08: a call landing on the deleting destructor meant GetYYVarRef,
    //    and must stop there rather than chain on to GetYYVarRefL
    before = g_fail;
    rt_foreign_remap_add((uint64_t)(uintptr_t)f_d0, (uint64_t)(uintptr_t)getref);
    for (int k = 0; k < 40; k++)              // unrelated entries, registered out of order
        rt_foreign_remap_add(0x7000000000ull + (uint64_t)((k * 37) % 40) * 16, 0x6000000000ull);
    c = fresh();
    c.r[RCX] = (uint64_t)(uintptr_t)&o;
    c.r[RDX] = 3;
    rt_call_foreign(&c, MEM64(MEM64(c.r[RCX]) + 0x08));
    CHECK(c.r[RAX] == (uint64_t)(uintptr_t)&ref_store[3],
          "slot 0x08 should reach GetYYVarRef(3) only, got %p", (void *)(uintptr_t)c.r[RAX]);
    CHECK(dtor_calls == 0, "destructor must never run");
    c = fresh();
    c.r[RCX] = (uint64_t)(uintptr_t)&o;
    c.r[RDX] = 6;
    rt_call_foreign(&c, MEM64(MEM64(c.r[RCX]) + 0x10));
    CHECK(c.r[RAX] == (uint64_t)(uintptr_t)&refl_store[6], "slot 0x10 still reaches GetYYVarRefL");
    printf("  slot 0x08 -> GetYYVarRef, no chaining     %s\n", g_fail == before ? "ok" : "FAIL");

    // 6. a desync-garbage target outside every loaded module is refused
    before = g_fail;
    c = fresh();
    c.r[RAX] = 0x5555;
    rt_call_foreign(&c, 0x12c283eb5ull);
    CHECK(c.r[RAX] == 0, "garbage target must be refused with rax=0");
    printf("  garbage target outside loaded code      %s\n", g_fail == before ? "ok" : "FAIL");

    uint64_t calls, remapped, rejected;
    rt_foreign_stats(&calls, &remapped, &rejected);
    CHECK(remapped == 3 && rejected == 2, "stats calls=%llu remapped=%llu rejected=%llu",
          (unsigned long long)calls, (unsigned long long)remapped, (unsigned long long)rejected);

    printf("  --> %s\n", g_fail ? "FAIL" : "PASS");
    return g_fail ? 1 : 0;
}
