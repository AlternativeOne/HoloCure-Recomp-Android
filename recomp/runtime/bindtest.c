// Exercises the four bound runner primitives against known RValue states.
#include "rt.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define K_REAL   0
#define K_STRING 1
#define K_ARRAY  2
#define K_INT64 10

typedef struct { uint64_t v; uint32_t flags; uint32_t kind; } RV;
typedef struct { void *thing; int32_t refcount; int32_t size; } RefThing;

void runner_1402f7910(CPU *c);   // FREE_RValue__Pre
void runner_1402f79f0(CPU *c);   // guard
void runner_1402f7ab0(CPU *c);   // assign
void runner_1402f7890(CPU *c);   // copy-ctor
void runner_bind_stats(void);

static int g_fail;

static void check(const char *what, long got, long want)
{
    int ok = (got == want);
    if (!ok) g_fail++;
    printf("  %-46s got=%-6ld want=%-6ld %s\n", what, got, want, ok ? "ok" : "FAIL");
}

static void call1(void (*fn)(CPU *), void *rcx, void *rdx)
{
    CPU c;
    memset(&c, 0, sizeof c);
    c.r[RCX] = (uint64_t)(uintptr_t)rcx;
    c.r[RDX] = (uint64_t)(uintptr_t)rdx;
    fn(&c);
}

void runner_14375d940(CPU *c);   // push GC root
void runner_14375d890(CPU *c);   // pop N GC roots

#define G_POOL  0x14577b8e0ull
#define G_COUNT 0x14577b8e8ull
#define G_CAP   0x14577b6a8ull

void runner_1437645a0(CPU *c);   // REAL_RValue_Ex
void runner_1437625c0(CPU *c);   // BOOL_RValue
void runner_143763c70(CPU *c);   // INT32_RValue
void runner_143763df0(CPU *c);   // INT64_RValue

typedef struct { uint64_t v; uint32_t flags; uint32_t kind; } RVt;

static double real_of(RVt *p)
{
    CPU c; memset(&c, 0, sizeof c);
    c.r[RCX] = (uint64_t)(uintptr_t)p;
    runner_1437645a0(&c);
    double d; memcpy(&d, c.xmm[0], 8); return d;
}
static long int_of(void (*fn)(CPU *), RVt *p)
{
    CPU c; memset(&c, 0, sizeof c);
    c.r[RCX] = (uint64_t)(uintptr_t)p;
    fn(&c);
    return (long)c.r[RAX];
}

static void conversion_tests(void)
{
    printf("== RValue conversions ==\n");
    double dv = 3.75;
    RVt r = { .kind = K_REAL }; memcpy(&r.v, &dv, 8);
    RVt i32 = { .v = (uint32_t)-7, .kind = 7 };
    RVt i64 = { .v = (uint64_t)-900, .kind = K_INT64 };
    RVt bt  = { .v = 1, .kind = 13 };
    RefThing sNum = { .thing = (void *)"12.5", .refcount = 1, .size = 4 };
    RVt s = { .v = (uint64_t)(uintptr_t)&sNum, .kind = K_STRING };

    check("REAL_RValue_Ex(REAL)", (long)(real_of(&r) * 100), 375);
    check("REAL_RValue_Ex(INT32 -7)", (long)real_of(&i32), -7);
    check("REAL_RValue_Ex(INT64 -900)", (long)real_of(&i64), -900);
    check("REAL_RValue_Ex(STRING \"12.5\")", (long)(real_of(&s) * 10), 125);
    check("INT32_RValue(REAL 3.75)", int_of(runner_143763c70, &r), 3);
    check("INT64_RValue(INT64 -900)", int_of(runner_143763df0, &i64), -900);
    check("BOOL_RValue(BOOL true)", int_of(runner_1437625c0, &bt), 1);
    RVt zero = { .v = 0, .kind = K_INT64 };
    check("BOOL_RValue(INT64 0)", int_of(runner_1437625c0, &zero), 0);
}

static void root_stack_tests(void)
{
    uint64_t **pool  = (uint64_t **)(uintptr_t)G_POOL;
    int32_t   *count = (int32_t *)(uintptr_t)G_COUNT;
    int32_t   *cap   = (int32_t *)(uintptr_t)G_CAP;

    printf("== GC root stack ==\n");
    check("initial count", *count, 0);
    check("initial capacity", *cap, 0);

    uint64_t a = 0x1111, b = 0x2222, d = 0x3333;
    call1(runner_14375d940, (void *)(uintptr_t)a, NULL);
    check("push #1 -> count", *count, 1);
    check("push #1 -> capacity grows 0->1", *cap, 1);
    check("push #1 stored", (long)(*pool)[0], (long)a);

    call1(runner_14375d940, (void *)(uintptr_t)b, NULL);
    check("push #2 -> count", *count, 2);
    check("push #2 -> capacity doubles", *cap, 2);
    check("push #2 stored", (long)(*pool)[1], (long)b);

    call1(runner_14375d940, (void *)(uintptr_t)d, NULL);
    check("push #3 -> capacity doubles again", *cap, 4);
    check("push #3 -> count", *count, 3);

    call1(runner_14375d890, (void *)(uintptr_t)2, NULL);
    check("pop 2 -> count", *count, 1);

    call1(runner_14375d890, (void *)(uintptr_t)99, NULL);
    check("pop past bottom clamps at 0", *count, 0);
    check("capacity unchanged by pops", *cap, 4);
}


// 0x143760140: dest = dest + src for two string RValues
void runner_143760140(CPU *c);
typedef struct { char *thing; int refcount; int size; } StrHolder;
static void string_append_tests(void)
{
    static char foo[] = "foo", bar[] = "bar";
    StrHolder lh = { foo, 2, 3 };                      // another reference keeps it alive
    StrHolder rh = { bar, 1, (int)(3u | 0x80000000u) };// constant-flagged right operand
    RV d = { .v = (uint64_t)(uintptr_t)&lh, .flags = 0, .kind = K_STRING };
    RV s = { .v = (uint64_t)(uintptr_t)&rh, .flags = 0, .kind = K_STRING };
    CPU c; memset(&c, 0, sizeof c);
    c.r[RCX] = (uint64_t)(uintptr_t)&d; c.r[RDX] = (uint64_t)(uintptr_t)&s;
    runner_143760140(&c);
    StrHolder *h = (StrHolder *)(uintptr_t)d.v;
    check("append: result is a new holder", h != &lh, 1);
    check("append: kind STRING", d.kind, K_STRING);
    check("append: text is \"foobar\"", h && h->thing && strcmp(h->thing, "foobar") == 0, 1);
    check("append: size masks constant bit", h ? h->size : -1, 6);
    check("append: new holder refcount", h ? h->refcount : -1, 1);
    check("append: old left released once", lh.refcount, 1);
    check("append: right operand untouched", rh.refcount, 1);
}

int main(void)
{
    if (rt_image_load("build/holocure.img") != 0) {
        printf("could not map image\n");
        return 1;
    }
    printf("== runner primitive bindings ==\n");

    // free on a non-refcounted kind must not touch anything
    RV real = { .v = 42, .flags = 0, .kind = K_REAL };
    call1(runner_1402f7910, &real, NULL);
    check("FREE(REAL) leaves value intact", (long)real.v, 42);

    // free on a string drops one reference
    RefThing s1 = { .thing = (void *)"hi", .refcount = 2, .size = 2 };
    RV str = { .v = (uint64_t)(uintptr_t)&s1, .flags = 0, .kind = K_STRING };
    call1(runner_1402f7910, &str, NULL);
    check("FREE(STRING) decrements refcount", s1.refcount, 1);

    // guard: no-op on non-refcounted, releases on refcounted
    RefThing s2 = { .thing = (void *)"yo", .refcount = 3, .size = 2 };
    RV g = { .v = (uint64_t)(uintptr_t)&s2, .flags = 0, .kind = K_STRING };
    RV gi = { .v = 7, .flags = 0, .kind = K_INT64 };
    call1(runner_1402f79f0, &gi, NULL);
    check("guard(INT64) is a no-op", (long)gi.v, 7);
    call1(runner_1402f79f0, &g, NULL);
    check("guard(STRING) decrements refcount", s2.refcount, 2);

    // copy-construct takes a reference
    RefThing s3 = { .thing = (void *)"cp", .refcount = 1, .size = 2 };
    RV src = { .v = (uint64_t)(uintptr_t)&s3, .flags = 0, .kind = K_STRING };
    RV dst = { 0 };
    call1(runner_1402f7890, &dst, &src);
    check("copy-ctor propagates kind", (long)dst.kind, K_STRING);
    check("copy-ctor shares pointer", (long)(dst.v == src.v), 1);
    check("copy-ctor increments refcount", s3.refcount, 2);

    // assign releases the destination before overwriting
    RefThing s4 = { .thing = (void *)"old", .refcount = 2, .size = 3 };
    RV d2 = { .v = (uint64_t)(uintptr_t)&s4, .flags = 0, .kind = K_STRING };
    RV s_real = { .v = 99, .flags = 0, .kind = K_REAL };
    call1(runner_1402f7ab0, &d2, &s_real);
    check("assign releases old destination", s4.refcount, 1);
    check("assign overwrites kind", (long)d2.kind, K_REAL);
    check("assign overwrites value", (long)d2.v, 99);

    // self-assignment must not release
    RefThing s5 = { .thing = (void *)"self", .refcount = 1, .size = 4 };
    RV d3 = { .v = (uint64_t)(uintptr_t)&s5, .flags = 0, .kind = K_STRING };
    CPU c; memset(&c, 0, sizeof c);
    c.r[RCX] = c.r[RDX] = (uint64_t)(uintptr_t)&d3;
    runner_1402f7ab0(&c);
    check("self-assign preserves refcount", s5.refcount, 1);

    // arrays route through the exported refcount helpers
    RefThing a1 = { .thing = NULL, .refcount = 1, .size = 0 };
    RV arr = { .v = (uint64_t)(uintptr_t)&a1, .flags = 0, .kind = K_ARRAY };
    RV adst = { 0 };
    call1(runner_1402f7890, &adst, &arr);
    check("copy-ctor(ARRAY) calls Array_IncRef", a1.refcount, 2);
    call1(runner_1402f7910, &adst, NULL);
    check("FREE(ARRAY) calls Array_DecRef", a1.refcount, 1);

    conversion_tests();
    root_stack_tests();
    string_append_tests();
    printf("  --> %s\n", g_fail ? "FAIL" : "PASS");
    runner_bind_stats();
    return g_fail ? 1 : 0;
}
