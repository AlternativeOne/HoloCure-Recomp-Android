// Calls from translated code to native targets outside the guest image (runner
// vtables, callbacks). Win64 -> AAPCS64: ints map in order, but FP args go by
// position on Win64 and in sequence on AArch64, so mixed signatures are not exact.
// MSVC vtable slot 0x10 (InternalGetYYVarRefL) is Itanium's InternalGetYYVarRef
// (two dtor slots): such targets are remapped via pairs registered at boot.
#define _GNU_SOURCE        // dl_iterate_phdr, dladdr on glibc
#include "rt.h"
#include "rt_ext.h"

#include <stdio.h>
#include <dlfcn.h>
#include <string.h>
#include <link.h>

#ifdef __ANDROID__
#include <android/log.h>
#define FLOG(...) __android_log_print(ANDROID_LOG_WARN, "yycrecomp", __VA_ARGS__)
#else
#define FLOG(...) (fprintf(stderr, __VA_ARGS__), fputc('\n', stderr))
#endif

int rt_image_contains(uint64_t a);

// Sorted by `from`: looked up on every native call.
#define MAX_REMAP 256
static uint64_t g_remap_from[MAX_REMAP], g_remap_to[MAX_REMAP];
static int      g_remap_n;
static uint64_t g_foreign_calls, g_remapped, g_rejected;

static int remap_find(uint64_t a)      // index of a, or -(insertion point)-1
{
    int lo = 0, hi = g_remap_n - 1;
    while (lo <= hi) {
        int mid = (lo + hi) / 2;
        if (g_remap_from[mid] == a) return mid;
        if (g_remap_from[mid] < a) lo = mid + 1; else hi = mid - 1;
    }
    return -lo - 1;
}

void rt_foreign_remap_add(uint64_t from, uint64_t to)
{
    if (!from || !to) return;
    int i = remap_find(from);
    if (i >= 0) { g_remap_to[i] = to; return; }       // re-registration
    if (g_remap_n >= MAX_REMAP) return;
    i = -i - 1;
    for (int k = g_remap_n; k > i; k--) {
        g_remap_from[k] = g_remap_from[k - 1];
        g_remap_to[k]   = g_remap_to[k - 1];
    }
    g_remap_from[i] = from;
    g_remap_to[i]   = to;
    g_remap_n++;
}

void rt_foreign_stats(uint64_t *calls, uint64_t *remapped, uint64_t *rejected)
{
    if (calls)    *calls = g_foreign_calls;
    if (remapped) *remapped = g_remapped;
    if (rejected) *rejected = g_rejected;
}


// Only call addresses in loaded code (desynced disassembly yields junk targets):
// a range check for this library (libyoyo), dladdr for anything else.
static uintptr_t g_self_lo, g_self_hi;

static int find_self(struct dl_phdr_info *info, size_t size, void *probe)
{
    (void)size;
    for (int i = 0; i < info->dlpi_phnum; i++) {
        const ElfW(Phdr) *ph = &info->dlpi_phdr[i];
        if (ph->p_type != PT_LOAD || !(ph->p_flags & PF_X)) continue;
        uintptr_t lo = info->dlpi_addr + ph->p_vaddr, hi = lo + ph->p_memsz;
        if ((uintptr_t)probe >= lo && (uintptr_t)probe < hi) {
            g_self_lo = lo; g_self_hi = hi;
            return 1;
        }
    }
    return 0;
}

static int native_code(uint64_t a)
{
    if (!g_self_lo) dl_iterate_phdr(find_self, (void *)(uintptr_t)&native_code);
    if (a >= g_self_lo && a < g_self_hi) return 1;
    // cache confirmed targets: dladdr is slow
    static uint64_t ok[4096];
    uint32_t h = (uint32_t)((a * 0x9E3779B97F4A7C15ull) >> 52) & 4095;
    for (int n = 0; n < 4096 && ok[h]; n++, h = (h + 1) & 4095)
        if (ok[h] == a) return 1;
    Dl_info di;
    int r = dladdr((void *)(uintptr_t)a, &di) && di.dli_fbase;
    if (r && !ok[h]) ok[h] = a;
    return r;
}

typedef uint64_t (*foreign_fn)(uint64_t, uint64_t, uint64_t, uint64_t,
                               uint64_t, uint64_t, uint64_t, uint64_t,
                               double, double, double, double);

void rt_call_foreign(CPU *c, uint64_t a)
{
    // a guest address without a binding is unlifted code: report, return 0
    if (rt_image_contains(a)) {
        lifted_fn f = rt_lookup(a);          // a binding registered by address
        if (f) { f(c); return; }
    }
    if (rt_image_contains(a) || a < 0x10000) {
        if (g_rejected++ < 64)
            FLOG("[foreign] no implementation for call target 0x%llx", (unsigned long long)a);
        c->r[RAX] = 0;
        return;
    }

    // one translation only: a destructor maps to GetYYVarRef, and must not
    // then be carried on to GetYYVarRefL
    int r = remap_find(a);
    if (r >= 0) { a = g_remap_to[r]; g_remapped++; }
    else if (!native_code(a)) {
        if (g_rejected++ < 64)
            FLOG("[foreign] call target 0x%llx is not in any loaded code", (unsigned long long)a);
        c->r[RAX] = 0;
        return;
    }

    // stack args: past the return address and the 32-byte home area
    uint64_t sp = c->r[RSP];
    g_foreign_calls++;
    c->r[RAX] = ((foreign_fn)(uintptr_t)a)(
        c->r[RCX], c->r[RDX], c->r[R8], c->r[R9],
        MEM64(sp + 0x28), MEM64(sp + 0x30), MEM64(sp + 0x38), MEM64(sp + 0x40),
        x_getsd(c, 0), x_getsd(c, 1), x_getsd(c, 2), x_getsd(c, 3));
}

// Unimplemented runner primitive: report once per address, return 0 (a stale
// rax would turn into a wild pointer later).
void rt_unbound(CPU *c, uint64_t addr, const char *name)
{
    enum { SLOTS = 1024 };
    static uint64_t seen[SLOTS];
    uint64_t h = (addr * 0x9E3779B97F4A7C15ull) >> 54;    // 10 bits
    for (int i = 0; i < SLOTS; i++) {
        uint64_t *s = &seen[(h + (uint64_t)i) & (SLOTS - 1)];
        if (*s == addr) break;
        if (*s == 0) {
            *s = addr;
            FLOG("[unbound] runner primitive 0x%llx %s", (unsigned long long)addr,
                 name ? name : "");
            break;
        }
    }
    c->r[RAX] = 0;
}
