// Map Windows built-in indices onto libyoyo.a's table by name (the two runners
// order built-ins differently), cached per Windows index.
#include "rt.h"

#include <stdio.h>
#include <stdlib.h>

extern const int          yy_builtin_count;
extern const char *const  yy_builtin_names[];
extern const signed char  yy_builtin_argc[];

// libyoyo.a, referenced by mangled name so this stays a C translation unit
extern int  Code_Function_Find(const char *name, int *out_index)
    __asm__("_Z18Code_Function_FindPKcPi");
extern void Code_Function_GET_the_function(int index, const char **name,
                                           void **fn, int *argc)
    __asm__("_Z30Code_Function_GET_the_functioniPPKcPPvPi");

typedef void (*yy_builtin_fn)(void * /*RValue& result*/, void * /*self*/,
                              void * /*other*/, int /*argc*/, void * /*args*/);

static yy_builtin_fn *g_resolved;
static int g_resolved_n;
static int g_missing;
static int g_init_done;

int yy_builtins_init(void)
{
    if (g_init_done) return g_resolved_n;
    g_init_done = 1;
    g_resolved_n = yy_builtin_count;
    g_resolved = (yy_builtin_fn *)calloc((size_t)g_resolved_n, sizeof(*g_resolved));
    if (!g_resolved) { g_resolved_n = 0; return 0; }

    int found = 0;
    for (int i = 0; i < g_resolved_n; i++) {
        const char *nm = yy_builtin_names[i];
        if (!nm) continue;
        int idx = -1;
        if (Code_Function_Find(nm, &idx) && idx >= 0) {
            const char *rn = 0; void *fp = 0; int ac = 0;
            Code_Function_GET_the_function(idx, &rn, &fp, &ac);
            if (fp) {
                g_resolved[i] = (yy_builtin_fn)fp;
                found++;
                // arity mismatch: the runner versions disagree on the signature
                if (yy_builtin_argc[i] >= 0 && ac >= 0 && ac != yy_builtin_argc[i]) {
                    g_resolved[i] = 0;
                    found--;
                    fprintf(stderr, "[builtin] arity mismatch %s: win=%d android=%d\n",
                            nm, (int)yy_builtin_argc[i], ac);
                }
            }
        }
        if (!g_resolved[i]) g_missing++;
    }
    fprintf(stderr, "[builtin] resolved %d/%d (%d unavailable)\n",
            found, g_resolved_n, g_missing);
    return found;
}

void *yy_builtin_lookup(int windows_index)
{
    if (!g_init_done) yy_builtins_init();   // works from any entry point
    if (!g_resolved || windows_index < 0 || windows_index >= g_resolved_n)
        return 0;
    return (void *)g_resolved[windows_index];
}

int yy_builtin_total(void)   { return g_resolved_n; }
int yy_builtin_missing(void) { return g_missing; }
