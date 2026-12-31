// Runtime-internal declarations, kept out of rt.h so editing them does not
// rebuild every generated shard.
#ifndef RECOMP_RT_EXT_H
#define RECOMP_RT_EXT_H
#include "rt.h"

int      rt_image_contains(uint64_t a);

// Calls to targets outside the guest image (runtime/foreign_call.c).
void     rt_call_foreign(CPU *c, uint64_t a);
void     rt_foreign_remap_add(uint64_t from, uint64_t to);
void     rt_foreign_stats(uint64_t *calls, uint64_t *remapped, uint64_t *rejected);
void     rt_unbound(CPU *c, uint64_t addr, const char *name);

// Native code runs on the thread's own stack (ART checks sp on JNI calls),
// translated code on a large per-thread stack; these hop between the two.
void     rt_register_native(uint64_t addr, lifted_fn fn);   // a binding, not lifted code
int      rt_is_native(uint64_t addr);
void     rt_run_native(lifted_fn fn, CPU *c);
void     rt_run_native_foreign(CPU *c, uint64_t a);
void     rt_run_guest(lifted_fn fn, CPU *c);
int      rt_guest_depth(void);
void     rt_guest_restore_depth(int *depth);    // cleanup-attribute target

#endif
