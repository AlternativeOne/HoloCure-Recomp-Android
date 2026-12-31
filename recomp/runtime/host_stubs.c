// Weak host-only stand-ins for libyoyo.a symbols, for x86-64 test builds.
#include <stdint.h>

typedef struct { void *thing; int32_t refcount; int32_t size; } RefThing;

__attribute__((weak)) void Array_IncRef(void *p) {
    if (p) ((RefThing *)p)->refcount++;
}

__attribute__((weak)) void Array_DecRef(void *p) {
    if (p) ((RefThing *)p)->refcount--;
}

// Built-in table accessors, defined under their C++ mangled names.
int  Code_Function_Find(const char *n, int *o)
    __asm__("_Z18Code_Function_FindPKcPi");
void Code_Function_GET_the_function(int i, const char **n, void **f, int *a)
    __asm__("_Z30Code_Function_GET_the_functioniPPKcPPvPi");

__attribute__((weak)) int Code_Function_Find(const char *n, int *o) {
    (void)n; if (o) *o = -1; return 0;
}
__attribute__((weak)) void Code_Function_GET_the_function(int i, const char **n,
                                                          void **f, int *a) {
    (void)i; if (n) *n = 0; if (f) *f = 0; if (a) *a = -1;
}

// libyoyo's built-in count; on the host nothing is registered.
__attribute__((weak)) int the_numb = 0;
