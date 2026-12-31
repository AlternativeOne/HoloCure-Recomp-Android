// Host test for rt_gml_enter: ABI placement, re-entrancy, depth, threads.
#include "rt.h"

#include <pthread.h>
#include <stdio.h>

void *rt_gml_enter(lifted_fn f, void *a1, void *a2, void *a3, int a4, void *a5);
int   rt_guest_depth(void);
int   rt_guest_peak(void);

static int g_fail;
#define CHECK(cond, ...) do { if (!(cond)) { g_fail++; printf("  FAIL: " __VA_ARGS__); printf("\n"); } } while (0)

// ---- 1. argument and stack placement --------------------------------------
static void argcheck(CPU *c)
{
    CHECK(c->r[RCX] == 0x11, "rcx=%llx", (unsigned long long)c->r[RCX]);
    CHECK(c->r[RDX] == 0x22, "rdx");
    CHECK(c->r[R8]  == 0x33, "r8");
    CHECK(c->r[R9]  == 0x44, "r9");
    CHECK(MEM64(c->r[RSP]) == 0xdead0000ull, "return sentinel");
    CHECK(MEM64(c->r[RSP] + 0x28) == 0x55, "fifth arg at [rsp+0x28]");
    CHECK((c->r[RSP] & 15) == 8, "rsp%%16 == 8 at entry (got %llu)",
          (unsigned long long)(c->r[RSP] & 15));
    // callee may use its home area
    for (int i = 0; i < 4; i++) MEM64(c->r[RSP] + 8 + 8 * i) = 0xabcdef;
    c->r[RAX] = 0x1234;
}

// ---- 2. nesting: each level owns a frame and must find it intact ----------
#define FRAME 0x400
static void level(CPU *c);

static void native_reenter(uint64_t depth, uint64_t salt)
{
    rt_gml_enter(level, (void *)(uintptr_t)depth, (void *)(uintptr_t)salt, 0, 0, 0);
}

static void level(CPU *c)
{
    uint64_t depth = c->r[RCX], salt = c->r[RDX];
    // like a real prologue: spill to the home area, then carve a frame
    for (int i = 0; i < 4; i++) MEM64(c->r[RSP] + 8 + 8 * i) = 0x5a5a5a5a00000000ull | depth;
    c->r[RSP] -= FRAME;
    uint64_t sp = c->r[RSP];
    for (uint64_t o = 0; o < FRAME; o += 8) MEM64(sp + o) = (depth << 32) ^ salt ^ o;

    if (depth > 0) native_reenter(depth - 1, salt);   // guest -> native -> guest

    for (uint64_t o = 0; o < FRAME; o += 8)
        if (MEM64(sp + o) != ((depth << 32) ^ salt ^ o)) {
            CHECK(0, "depth %llu frame clobbered at +0x%llx",
                  (unsigned long long)depth, (unsigned long long)o);
            break;
        }
    for (int i = 0; i < 4; i++)
        if (MEM64(sp + FRAME + 8 + 8 * i) != (0x5a5a5a5a00000000ull | depth)) {
            CHECK(0, "depth %llu home area clobbered", (unsigned long long)depth);
            break;
        }
    c->r[RSP] += FRAME;
    c->r[RAX] = depth;
}

static void *thread_main(void *arg)
{
    uintptr_t salt = (uintptr_t)arg;
    for (int rep = 0; rep < 20; rep++)
        rt_gml_enter(level, (void *)(uintptr_t)120, (void *)salt, 0, 0, 0);
    return 0;
}

int main(void)
{
    printf("== rt_gml_enter ==\n");

    void *r = rt_gml_enter(argcheck, (void *)0x11, (void *)0x22, (void *)0x33, 0x44, (void *)0x55);
    CHECK(r == (void *)0x1234, "return value rax");
    printf("  ABI placement                       %s\n", g_fail ? "FAIL" : "ok");

    int before = g_fail;
    rt_gml_enter(level, (void *)(uintptr_t)300, (void *)(uintptr_t)0x77, 0, 0, 0);
    printf("  300-deep native/guest re-entry      %s  (peak depth %d)\n",
           g_fail == before ? "ok" : "FAIL", rt_guest_peak());
    CHECK(rt_guest_depth() == 0, "depth back to 0 after unwinding");

    before = g_fail;
    pthread_t a, b;
    pthread_create(&a, 0, thread_main, (void *)0x1111);
    pthread_create(&b, 0, thread_main, (void *)0x2222);
    pthread_join(a, 0);
    pthread_join(b, 0);
    printf("  two threads, 120-deep x20 each      %s\n", g_fail == before ? "ok" : "FAIL");

    CHECK(rt_gml_enter(0, 0, 0, (void *)0x99, 0, 0) == (void *)0x99, "null fn returns result arg");

    printf("  --> %s\n", g_fail ? "FAIL" : "PASS");
    return g_fail ? 1 : 0;
}
