#include <sys/system_properties.h>
#include <string.h>
#include <stdlib.h>
#include <time.h>
// Native -> guest entry for code the runner calls through pGMLFuncs. Entries
// nest (event -> built-in -> Create event), so each registers its CPU on a
// per-thread list and a nested entry starts below the lowest live guest RSP.
#include "rt.h"
#include "rt_ext.h"

#include <stdlib.h>
#include <sys/mman.h>
#if defined(__aarch64__)
#include <dlfcn.h>
#include <android/log.h>
#endif

#define GUEST_STACK_BYTES (16u << 20)
#define GUARD_BYTES       (64u << 10)
#define NEST_MARGIN       1024u          // gap below the enclosing frame
#define MAX_DEPTH         4096

static __thread unsigned char *t_stack;   // lowest address of the mapping
static __thread CPU           *t_active[MAX_DEPTH];
static __thread int            t_depth;
static __thread int            t_peak;

static int stack_ensure(void)
{
    if (t_stack) return 0;
    void *p = mmap(NULL, GUEST_STACK_BYTES, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) return -1;
    // overflow should fault here rather than run into unrelated memory
    mprotect(p, GUARD_BYTES, PROT_NONE);
    t_stack = (unsigned char *)p;
    return 0;
}

static uint64_t stack_top(void)
{
    return (uint64_t)(uintptr_t)t_stack + GUEST_STACK_BYTES - 4096;
}

static int on_this_stack(uint64_t sp)
{
    uint64_t lo = (uint64_t)(uintptr_t)t_stack + GUARD_BYTES;
    return sp > lo && sp <= (uint64_t)(uintptr_t)t_stack + GUEST_STACK_BYTES;
}

// Lowest guest stack address currently in use on this thread.
uint64_t rt_guest_floor(void)
{
    if (stack_ensure() != 0) return 0;
    uint64_t lo = stack_top();
    int n = t_depth < MAX_DEPTH ? t_depth : MAX_DEPTH;
    for (int i = 0; i < n; i++) {
        uint64_t sp = t_active[i]->r[RSP];
        if (on_this_stack(sp) && sp < lo) lo = sp;
    }
    return lo;
}

void rt_guest_push(CPU *c)
{
    if (t_depth < MAX_DEPTH) t_active[t_depth] = c;
    t_depth++;
    if (t_depth > t_peak) t_peak = t_depth;
}

void rt_guest_pop(void)
{
    if (t_depth > 0) t_depth--;
}
// For cleanup handlers: put the active-CPU list back to a recorded depth.
void rt_guest_restore_depth(int *d) { t_depth = *d; }

int rt_guest_depth(void) { return t_depth; }

// rt_chunk_cont (chunked-function fallthrough flag) lives in chunk_tls.c
int rt_guest_peak(void)  { return t_peak; }

__attribute__((weak)) void yyc_report_resolution(void);   // android only
__attribute__((weak)) void rt_sync_runner_globals(void);  // android only

// ---- large native stack for translated code ---------------------------------
// -O0 translated code can need >1.2 MB native frames, more than the runner's GL
// thread has, so the first entry hops onto a per-thread 256 MB lazy region.
#if defined(__aarch64__)
#include <sys/mman.h>
#define BIG_STACK   (256ull << 20)
#define BIG_GUARD   (64ull << 10)
// One TLS block for hop/crash state: each __thread access in a dlopen'd library
// goes through the TLS resolver, so the hot path takes its address once.
struct hop_tls {
    uintptr_t big_lo, big_hi;            // the big stack's usable range
    uintptr_t big_resume, orig_resume;   // where each stack resumes on a hop
    uint64_t  last_ret, last_target;     // last call from translated code
    lifted_fn last_fn;
};
static __thread struct hop_tls t_hop;
#define t_big_lo      (t_hop.big_lo)
#define t_big_hi      (t_hop.big_hi)
#define t_big_resume  (t_hop.big_resume)
#define t_orig_resume (t_hop.orig_resume)
#define t_last_ret    (t_hop.last_ret)
#define t_last_target (t_hop.last_target)
#define t_last_fn     (t_hop.last_fn)

void rt_call_on_stack(void (*fn)(void *), void *arg, void *top);
__asm__(
    ".text\n"
    ".p2align 2\n"
    ".globl rt_call_on_stack\n"
    ".type rt_call_on_stack,%function\n"
    "rt_call_on_stack:\n"              // x0 = fn, x1 = arg, x2 = 16-aligned top
    "    .cfi_startproc\n"
    "    stp x29, x30, [sp, #-16]!\n"
    "    .cfi_def_cfa_offset 16\n"
    "    .cfi_offset x29, -16\n"
    "    .cfi_offset x30, -8\n"
    "    mov x29, sp\n"
    "    .cfi_def_cfa w29, 16\n"       // CFA via the frame pointer: valid on either stack,
    "    mov x9, sp\n"                 // so exceptions unwind across the switch
    "    mov sp, x2\n"
    "    stp x9, xzr, [sp, #-16]!\n"   // remember the original sp
    "    mov x10, x0\n"
    "    mov x0, x1\n"
    "    blr x10\n"
    "    ldr x9, [sp]\n"
    "    mov sp, x9\n"
    "    .cfi_def_cfa wsp, 16\n"
    "    ldp x29, x30, [sp], #16\n"
    "    .cfi_def_cfa_offset 0\n"
    "    .cfi_restore x29\n"
    "    .cfi_restore x30\n"
    "    ret\n"
    "    .cfi_endproc\n"
    ".size rt_call_on_stack, .-rt_call_on_stack\n");

static int big_stack_ready(void)
{
    if (t_big_hi) return 1;
    void *m = mmap(NULL, BIG_STACK + BIG_GUARD, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (m == MAP_FAILED) return 0;
    mprotect(m, BIG_GUARD, PROT_NONE);
    t_big_lo = (uintptr_t)m + BIG_GUARD;
    t_big_hi = (uintptr_t)m + BIG_GUARD + BIG_STACK;
    return 1;
}
static inline uintptr_t cur_sp(void)
{
    uintptr_t sp;
    __asm__ volatile("mov %0, sp" : "=r"(sp));
    return sp;
}
static int on_big_stack(void)
{
    uintptr_t sp = cur_sp();
    return t_big_hi && sp >= t_big_lo && sp < t_big_hi;
}
// Where each stack resumes when we hop onto it: everything above is in use by
// frames suspended mid-call on that stack. 0 = not yet used.
#define HOP_MARGIN 512
static inline uintptr_t below_here(void) { return (cur_sp() - HOP_MARGIN) & ~(uintptr_t)15; }

struct hop { lifted_fn fn; CPU *c; uint64_t a; };
static void hop_fn(void *p)      { struct hop *h = p; h->fn(h->c); }
static void hop_foreign(void *p) { struct hop *h = p; rt_call_foreign(h->c, h->a); }

// Cleanups also run when a runner C++ exception unwinds through (-fexceptions).
static void restore_big_resume(uintptr_t *v)  { t_big_resume = *v; }
static void restore_orig_resume(uintptr_t *v) { t_orig_resume = *v; }
static inline void to_orig(void (*f)(void *), struct hop *h)
{
    struct hop_tls *t = &t_hop;
    uintptr_t sp = cur_sp();
    if (!(t->big_hi && sp >= t->big_lo && sp < t->big_hi) || !t->orig_resume) { f(h); return; }
    uintptr_t saved __attribute__((cleanup(restore_big_resume))) = t->big_resume;
    t->big_resume = below_here();
    rt_call_on_stack(f, h, (void *)t->orig_resume);
}
static void to_big(void (*f)(void *), void *arg)
{
    if (on_big_stack() || !big_stack_ready()) { f(arg); return; }
    uintptr_t saved __attribute__((cleanup(restore_orig_resume))) = t_orig_resume;
    t_orig_resume = below_here();
    uintptr_t top = t_big_resume ? t_big_resume : (t_big_hi & ~(uintptr_t)15);
    rt_call_on_stack(f, arg, (void *)top);
}
// Last call from translated code into native code on this thread, for crash
// reports: the native backtrace cannot follow the stack switch.

void rt_run_native(lifted_fn fn, CPU *c)
{
    struct hop_tls *t = &t_hop;
    t->last_ret = MEM64(c->r[RSP]); t->last_fn = fn; t->last_target = 0;
    struct hop h = { fn, c, 0 }; to_orig(hop_fn, &h);
}
void rt_run_native_foreign(CPU *c, uint64_t a)
{
    struct hop_tls *t = &t_hop;
    t->last_ret = MEM64(c->r[RSP]); t->last_fn = 0; t->last_target = a;
    struct hop h = { 0, c, a }; to_orig(hop_foreign, &h);
}

// Crash reporter: log where translated code was, then hand over to the
// previously installed handler (debuggerd) so the tombstone is still written.
#include <signal.h>
static struct sigaction g_prev_segv, g_prev_bus, g_prev_abrt;
static void crash_report(int sig, siginfo_t *si, void *uc)
{
    Dl_info di; const char *fname = "?";
    if (t_last_fn && dladdr((void *)t_last_fn, &di) && di.dli_sname) fname = di.dli_sname;
    __android_log_print(ANDROID_LOG_FATAL, "yycrecomp",
        "[crash] signal %d addr %p; last call from translated code: return address %#llx, "
        "target %s %#llx; guest depth %d", sig, si ? si->si_addr : 0,
        (unsigned long long)t_last_ret, fname, (unsigned long long)t_last_target, t_depth);
    struct sigaction *prev = sig == SIGSEGV ? &g_prev_segv : sig == SIGBUS ? &g_prev_bus : &g_prev_abrt;
    sigaction(sig, prev, 0);
    if ((prev->sa_flags & SA_SIGINFO) && prev->sa_sigaction) prev->sa_sigaction(sig, si, uc);
    else if (prev->sa_handler != SIG_DFL && prev->sa_handler != SIG_IGN) prev->sa_handler(sig);
    else raise(sig);
}
void rt_install_crash_reporter(void)
{
    struct sigaction sa; memset(&sa, 0, sizeof sa);
    sa.sa_sigaction = crash_report; sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGSEGV, &sa, &g_prev_segv);
    sigaction(SIGBUS, &sa, &g_prev_bus);
    sigaction(SIGABRT, &sa, &g_prev_abrt);
}
void rt_run_guest(lifted_fn fn, CPU *c)           { struct hop h = { fn, c, 0 }; to_big(hop_fn, &h); }
#else
void rt_run_native(lifted_fn fn, CPU *c)          { fn(c); }
void rt_run_native_foreign(CPU *c, uint64_t a)    { rt_call_foreign(c, a); }
void rt_run_guest(lifted_fn fn, CPU *c)           { fn(c); }
void rt_install_crash_reporter(void)              { }
#endif

static void *gml_enter_here(lifted_fn f, void *a1, void *a2, void *a3, int a4, void *a5);
struct gml_call { lifted_fn f; void *a1, *a2, *a3; int a4; void *a5; void *ret; };
static void gml_call_tramp(void *p)
{
    struct gml_call *k = p;
    k->ret = gml_enter_here(k->f, k->a1, k->a2, k->a3, k->a4, k->a5);
}

void *rt_gml_enter(lifted_fn f, void *a1, void *a2, void *a3, int a4, void *a5)
{
    struct gml_call k = { f, a1, a2, a3, a4, a5, a3 };
#if defined(__aarch64__)
    to_big(gml_call_tramp, &k);
#else
    gml_call_tramp(&k);
#endif
    return k.ret;
}

#if defined(__aarch64__)
// First entry of each translated function from runner code, for tracing.
static void trace_first_entry(lifted_fn f)
{
    static uintptr_t seen[1 << 15];
    uintptr_t k = (uintptr_t)f;
    uint32_t i = (uint32_t)((k * 0x9E3779B97F4A7C15ull) >> 49) & ((1u << 15) - 1);
    for (int n = 0; n < (1 << 15); n++, i = (i + 1) & ((1u << 15) - 1)) {
        if (seen[i] == k) return;
        if (!seen[i]) {
            seen[i] = k;
            Dl_info di;
            __android_log_print(ANDROID_LOG_INFO, "yycrecomp", "[enter] %s",
                                dladdr((void *)f, &di) && di.dli_sname ? di.dli_sname : "?");
            return;
        }
    }
}
#endif


// Call f as if from Win64 code: a1..a4 in rcx/rdx/r8/r9, a5 at [rsp+0x28].
static void *gml_enter_here(lifted_fn f, void *a1, void *a2, void *a3, int a4, void *a5)
{
    if (!f) return a3;
    if (yyc_report_resolution) yyc_report_resolution();
    if (rt_sync_runner_globals) rt_sync_runner_globals();
    uint64_t floor = rt_guest_floor();
    if (!floor) return a3;

    // R is the caller's 16-byte aligned stack pointer just before the call:
    // [R, R+0x20) home area, [R+0x20] fifth argument.
    uint64_t R = ((floor - NEST_MARGIN) & ~15ull) - 0x30;
    if (!on_this_stack(R - 8)) return a3;          // out of guest stack

    CPU c;
    memset(&c, 0, sizeof c);
    MEM64(R + 0x20) = (uint64_t)(uintptr_t)a5;
    c.r[RSP] = R - 8;
    MEM64(c.r[RSP]) = 0xdead0000ull;               // return-address sentinel
    c.r[RCX] = (uint64_t)(uintptr_t)a1;
    c.r[RDX] = (uint64_t)(uintptr_t)a2;
    c.r[R8]  = (uint64_t)(uintptr_t)a3;
    c.r[R9]  = (uint64_t)(uint32_t)a4;

    int depth __attribute__((cleanup(rt_guest_restore_depth))) = rt_guest_depth();
    rt_guest_push(&c);
    f(&c);
    rt_guest_pop();

    return (void *)(uintptr_t)c.r[RAX];
}

// ---- Windows TEB emulation, just enough for thread-local storage -------------
// gs:[0x58] -> TLS array, slot 0 (MSVC hard-codes it for an EXE) -> this
// thread's copy of the TLS template (_Init_thread_epoch at +0x18).
// PE TLS directory: template 0x144f5aa18..0x144f5aa34, no zero fill, no callbacks.
#define TEB_TLS_POINTER   0x58
#define IMG_TLS_TEMPLATE  0x144f5aa18ull
#define IMG_TLS_SIZE      28

int rt_image_contains(uint64_t a);

static __thread uint64_t t_tls_block[8];        // >= the 28-byte template
static __thread uint64_t t_tls_array[1];
static __thread uint64_t t_teb[0x100 / 8];
static __thread int      t_teb_ready;

uint64_t rt_gs_base(void)
{
    if (!t_teb_ready) {
        if (rt_image_contains(IMG_TLS_TEMPLATE))
            memcpy(t_tls_block, (const void *)(uintptr_t)IMG_TLS_TEMPLATE, IMG_TLS_SIZE);
        t_tls_array[0] = (uint64_t)(uintptr_t)t_tls_block;
        t_teb[TEB_TLS_POINTER / 8] = (uint64_t)(uintptr_t)t_tls_array;
        t_teb_ready = 1;
    }
    return (uint64_t)(uintptr_t)t_teb;
}

// This thread's TLS block for the image (slot 0).
void *rt_tls_block(void)
{
    uint64_t *array = (uint64_t *)(uintptr_t)MEM64(rt_gs_base() + TEB_TLS_POINTER);
    return (void *)(uintptr_t)array[0];
}

#if defined(__aarch64__)
#endif

#if defined(__aarch64__)
// Room start (linked with --wrap): after the runner has built the room, replace
// its tilemaps with the decoded ones (see rt_fix_room_tiles in runner_bind.c).
extern int Current_Room;
void __real__ZN14CCameraManager9StartRoomEv(void *self);
void __wrap__ZN14CCameraManager9StartRoomEv(void *self)
{
    __android_log_print(ANDROID_LOG_INFO, "yycrecomp", "[room] start %d", Current_Room);
    __real__ZN14CCameraManager9StartRoomEv(self);
    extern void rt_fix_room_tiles(int room);
    rt_fix_room_tiles(Current_Room);
}
#endif
