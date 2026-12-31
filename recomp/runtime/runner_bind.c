#include <sys/system_properties.h>
#include <stdlib.h>
#include <time.h>
// Hand-written bindings for runner entry points: FORCEINLINE RValue primitives
// (no libyoyo.a counterpart) and calls whose signature changed since 2023.8.
// String refcounts follow Ref.h; on the host (no runner) last refs are leaked.
#include "rt.h"
#include "rt_ext.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#ifdef __ANDROID__
#include <android/log.h>
#define RB_LOG(...) __android_log_print(ANDROID_LOG_WARN, "yycrecomp", __VA_ARGS__)
#else
#define RB_LOG(...) fprintf(stderr, __VA_ARGS__)
#endif
#include <stdlib.h>
#include <string.h>

// RValue kinds (YYRValue.h)
#define K_REAL    0
#define K_STRING  1
#define K_ARRAY   2
#define K_PTR     3
#define K_OBJECT  6
#define K_INT32   7
#define K_INT64  10
#define K_BOOL   13
#define KIND_MASK 0x0ffffffu

// (1<<STRING)|(1<<ARRAY)|(1<<OBJECT), the original's `test dl,0x46`
#define REFCOUNTED_MASK 0x46u
#define ERV_OWNED 0x4u            // RValue::flags bit checked on VALUE_PTR

typedef struct { uint64_t v; uint32_t flags; uint32_t kind; } RV;
// Runner globals: built-in table (RFunction[], stride 0x18) and current built-in.
extern char *the_functions_var __asm__("the_functions") __attribute__((weak));
extern void *g_pFunction_var   __asm__("g_pFunction")   __attribute__((weak));
static void restore_g_pfunction(void **saved) { if (&g_pFunction_var) g_pFunction_var = *saved; }
typedef struct { void *thing; int32_t refcount; int32_t size; } RefThing;

// exported by libyoyo.a
extern void Array_IncRef(void *);
extern void Array_DecRef(void *);

static uint64_t g_leaked_strings;
static uint64_t g_owned_ptr_hits;

static inline int is_refcounted(uint32_t kind) {
    return ((1u << (kind & 0x1fu)) & REFCOUNTED_MASK) != 0;
}


extern void yy_lock_rv(void)        __asm__("_Z17LOCK_RVALUE_MUTEXv")   __attribute__((weak));
extern void yy_unlock_rv(void)      __asm__("_Z19UNLOCK_RVALUE_MUTEXv") __attribute__((weak));
extern void yy_free(const void *p)  __asm__("_Z6YYFreePKv")            __attribute__((weak));
extern void yy_delete(void *p)      __asm__("_ZdlPv")                   __attribute__((weak));

// _RefThing<const char*>::dec()
static void refstring_dec(RefThing *s)
{
    if (!yy_lock_rv || !yy_unlock_rv || !yy_free || !yy_delete) {   // host
        if (--s->refcount <= 0) g_leaked_strings++;
        return;
    }
    yy_lock_rv();
    if (--s->refcount == 0) {
        if (s->size >= 0 && s->thing) yy_free(s->thing);
        s->thing = 0;
        s->size = 0;
        yy_delete(s);
    }
    yy_unlock_rv();
}

static void rv_release(RV *p)
{
    switch (p->kind & KIND_MASK) {
    case K_STRING: {
        RefThing *s = (RefThing *)(uintptr_t)p->v;
        if (s) {
            refstring_dec(s);
            p->v = 0;
        }
        break;
    }
    case K_ARRAY:
        if (p->v) Array_DecRef((void *)(uintptr_t)p->v);
        p->v = 0;
        break;
    case K_OBJECT:
        // GC-owned: dropping the field is enough, collection is the GC's job
        p->v = 0;
        break;
    case K_PTR:
        if (p->flags & ERV_OWNED) g_owned_ptr_hits++;     // virtual dtor: unhandled
        break;
    default:
        break;
    }
}

// GC write barrier: storing an object/array ref must be reported through
// DeterminePotentialRoot, as the original copy helper does, or the GC frees it.
extern void *yyl_ctx_top(void) __asm__("_Z18GetContextStackTopv") __attribute__((weak));
extern void  yyl_potential_root(void *container, void *obj)
    __asm__("_Z22DeterminePotentialRootP12YYObjectBaseS0_") __attribute__((weak));
static void gc_barrier(uint64_t obj)
{
    if (obj && yyl_ctx_top && yyl_potential_root)
        yyl_potential_root(yyl_ctx_top(), (void *)(uintptr_t)obj);
}

static void rv_acquire(RV *p)
{
    switch (p->kind & KIND_MASK) {
    case K_STRING: {
        RefThing *s = (RefThing *)(uintptr_t)p->v;
        if (s) s->refcount++;
        break;
    }
    case K_ARRAY:
        if (p->v) {   // barrier takes the array's backing object (pObjThing, offset 0)
            Array_IncRef((void *)(uintptr_t)p->v);
            gc_barrier(*(uint64_t *)(uintptr_t)p->v);
        }
        break;
    case 6:                                   // VALUE_OBJECT
        gc_barrier(p->v);
        break;
    default:
        break;
    }
}

// --- 0x1402f7910 : FREE_RValue__Pre -------------------------------------
void runner_1402f7910(CPU *c)
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    if (p) rv_release(p);
}

// --- 0x1402f79f0 : conditional release guard ----------------------------
void runner_1402f79f0(CPU *c)
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    if (p && is_refcounted(p->kind)) rv_release(p);
}

// --- 0x1402f7ab0 : assign (frees destination first) ---------------------
void runner_1402f7ab0(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    RV *s = (RV *)(uintptr_t)c->r[RDX];
    if (!d || !s) return;
    if (d != s) {
        RV tmp = *s;                       // original loads src before freeing dst
        if (is_refcounted(d->kind)) rv_release(d);
        *d = tmp;
        rv_acquire(d);
    }
    c->r[RAX] = (uint64_t)(uintptr_t)d;
}

// --- 0x1402f7890 : copy-construct ---------------------------------------
void runner_1402f7890(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    RV *s = (RV *)(uintptr_t)c->r[RDX];
    if (!d || !s) return;
    *d = *s;
    rv_acquire(d);
    c->r[RAX] = (uint64_t)(uintptr_t)d;
}

// ---- GC/temporary root stack ------------------------------------------
// 0x14375d940 pushes onto a growable array, 0x14375d890 pops N. Image-resident
// globals; capacity doubles when full (0 -> 1), as in the original.
#define G_POOL  0x14577b8e0ull   /* void**  buffer   */
#define G_COUNT 0x14577b8e8ull   /* int32   in use   */
#define G_CAP   0x14577b6a8ull   /* int32   capacity */

static uint64_t g_root_pushes, g_root_pops;

// PushContextStack/PopContextStack: the Android GC scans libyoyo's own stack,
// so pushes must go there. The image-resident path is the host fallback.
extern void yy_push_ctx(void *obj) __asm__("_Z16PushContextStackP12YYObjectBase") __attribute__((weak));
extern void yy_pop_ctx(int n)      __asm__("_Z15PopContextStacki")                __attribute__((weak));
extern void rt_sync_runner_globals(void) __attribute__((weak));

void runner_14375d940(CPU *c)          /* push root */
{
    if (yy_push_ctx) {
        yy_push_ctx((void *)(uintptr_t)c->r[RCX]);
        if (rt_sync_runner_globals) rt_sync_runner_globals();
        g_root_pushes++;
        return;
    }
    uint64_t **pool  = (uint64_t **)(uintptr_t)G_POOL;
    int32_t   *count = (int32_t *)(uintptr_t)G_COUNT;
    int32_t   *cap   = (int32_t *)(uintptr_t)G_CAP;

    if (*count == *cap) {
        int32_t nc = *cap * 2;
        if (nc == 0) nc = 1;
        *cap = nc;
        uint64_t *nb = (uint64_t *)realloc(*pool, (size_t)nc * 8u);
        if (!nb) return;                       /* preserve old buffer */
        *pool = nb;
    }
    (*pool)[*count] = c->r[RCX];
    (*count)++;
    g_root_pushes++;
}

void runner_14375d890(CPU *c)          /* pop N roots, clamped at zero */
{
    if (yy_pop_ctx) {
        yy_pop_ctx((int)(uint32_t)c->r[RCX]);
        if (rt_sync_runner_globals) rt_sync_runner_globals();
        g_root_pops++;
        return;
    }
    int32_t *count = (int32_t *)(uintptr_t)G_COUNT;
    int32_t v = *count - (int32_t)(uint32_t)c->r[RCX];
    *count = v < 0 ? 0 : v;
    g_root_pops++;
}

// ---- duplicate emission of RValue assign -------------------------------
// MSVC emitted a second out-of-line copy of the FORCEINLINE assign.
void runner_140307910(CPU *c) { runner_1402f7ab0(c); }

// ---- vtable thunk ------------------------------------------------------
// 0x1402fa230:  mov rax,[rcx] ; jmp [rax+0x8]
void runner_1402fa230(CPU *c)
{
    uint64_t self = c->r[RCX];
    if (!self) return;
    uint64_t vt = MEM64(self);
    if (!vt) return;
    rt_call_indirect(c, MEM64(vt + 8));
}

// ---- RValue scalar conversions ----------------------------------------
// Numeric results return in xmm0, integral ones in rax (Win64 ABI).
static const char *rv_str(const RV *p)
{
    RefThing *s = (RefThing *)(uintptr_t)p->v;
    return (s && s->thing) ? (const char *)s->thing : "";
}

// Delegate to the runner's conversions (they handle typed REF handles, kind 0xf);
// the local versions are only the host-test fallback.
extern double  yyl_real_rvalue_ex(const RV *) __asm__("_Z14REAL_RValue_ExPK6RValue") __attribute__((weak));
extern int64_t yyl_int64_rvalue(const RV *)   __asm__("_Z12INT64_RValuePK6RValue")   __attribute__((weak));
extern int32_t yyl_int32_rvalue(const RV *)   __asm__("_Z12INT32_RValuePK6RValue")   __attribute__((weak));
extern _Bool   yyl_bool_rvalue(const RV *)    __asm__("_Z11BOOL_RValuePK6RValue")    __attribute__((weak));
static double rv_to_real_local(const RV *p);
static int64_t rv_to_int_local(const RV *p);
static inline int use_local(void) { return 0; }
static double  rv_to_real(const RV *p) { return (yyl_real_rvalue_ex && !use_local()) ? yyl_real_rvalue_ex(p) : rv_to_real_local(p); }
static int64_t rv_to_int(const RV *p)  { return (yyl_int64_rvalue && !use_local()) ? yyl_int64_rvalue(p) : rv_to_int_local(p); }

static double rv_to_real_local(const RV *p)
{
    switch (p->kind & KIND_MASK) {
    case K_REAL:   { double d; memcpy(&d, &p->v, 8); return d; }
    case K_INT32:  return (double)(int32_t)(uint32_t)p->v;
    case K_INT64:  return (double)(int64_t)p->v;
    case K_BOOL:   return p->v ? 1.0 : 0.0;
    case K_STRING: return strtod(rv_str(p), NULL);
    default:       return 0.0;
    }
}

static int64_t rv_to_int_local(const RV *p)
{
    switch (p->kind & KIND_MASK) {
    case K_REAL:   { double d; memcpy(&d, &p->v, 8); return (int64_t)d; }
    case K_INT32:  return (int64_t)(int32_t)(uint32_t)p->v;
    case K_INT64:  return (int64_t)p->v;
    case K_BOOL:   return p->v ? 1 : 0;
    case K_STRING: return (int64_t)strtoll(rv_str(p), NULL, 10);
    default:       return 0;
    }
}

static void set_xmm0_double(CPU *c, double d) { memcpy(c->xmm[0], &d, 8); }

void runner_1437645a0(CPU *c)   /* REAL_RValue_Ex(RValue const*) */
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    set_xmm0_double(c, p ? rv_to_real(p) : 0.0);
}

void runner_1402fa210(CPU *c)   /* REAL_RValue(RValue const*) */
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    set_xmm0_double(c, p ? rv_to_real(p) : 0.0);
}
void runner_14040a210(CPU *c) { runner_1402fa210(c); }   /* duplicate emission */

void runner_1437625c0(CPU *c)   /* BOOL_RValue(RValue const*) */
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    c->r[RAX] = p ? ((yyl_bool_rvalue && !use_local()) ? (yyl_bool_rvalue(p) ? 1u : 0u) : (rv_to_real_local(p) > 0.5 ? 1u : 0u)) : 0u;
}

void runner_143763c70(CPU *c)   /* INT32_RValue(RValue const*) */
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    c->r[RAX] = (uint32_t)(p ? ((yyl_int32_rvalue && !use_local()) ? yyl_int32_rvalue(p) : (int32_t)rv_to_int_local(p)) : 0);
}

void runner_143763df0(CPU *c)   /* INT64_RValue(RValue const*) */
{
    RV *p = (RV *)(uintptr_t)c->r[RCX];
    c->r[RAX] = (uint64_t)(p ? rv_to_int(p) : 0);
}

// ====================================================================
//  High-traffic primitives (identified by disassembly)
// ====================================================================

// 0x1437612b0 -- field setter (+0x20)
void runner_1437612b0(CPU *c)
{
    if (c->r[RCX]) MEM64(c->r[RCX] + 0x20) = c->r[RDX];
}

// 0x1402f8180 -- RValue default-construct: kind=VALUE_UNSET, value=0
void runner_1402f8180(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    if (d) { d->v = 0; d->kind = KIND_MASK; }
    c->r[RAX] = c->r[RCX];
}

// 0x140307990 -- ARRAY_RVAL: bounds-checked element address.
// ref layout: data @ +0x8, length @ +0x24; elements are 16-byte RValues.
void runner_140307990(CPU *c)
{
    RV *arr = (RV *)(uintptr_t)c->r[RCX];
    int32_t idx = (int32_t)(uint32_t)c->r[RDX];
    c->r[RAX] = 0;
    if (!arr || (arr->kind & KIND_MASK) != K_ARRAY || !arr->v) return;
    uint64_t ref = arr->v;
    int32_t len = (int32_t)MEM32(ref + 0x24);
    if (idx < 0 || idx >= len) return;            // caller handles the miss
    uint64_t data = MEM64(ref + 0x8);
    if (data) c->r[RAX] = data + (uint64_t)idx * 16u;
}

// 0x1402fa260 -- asset constant (room, sprite...) into an RValue. The newer
// runtime makes typed refs (kind 0xf), which 2023.8 compares unequal to its
// plain-number assets (`room == rm_x` fails), so store the plain index.
void runner_1402fa260(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    uint32_t packed = (uint32_t)c->r[RDX];
    if (d) {
        double v = (double)(int32_t)(packed & 0xffffffu);
        memcpy(&d->v, &v, 8);
        d->flags = 0;
        d->kind = K_REAL;
    }
    c->r[RAX] = c->r[RCX];
}

// 0x1402f7880 -- vtable thunk, slot +0x10 (sibling of the +0x8 form)
void runner_1402f7880(CPU *c)
{
    uint64_t self = c->r[RCX];
    if (!self) return;
    uint64_t vt = MEM64(self);
    if (vt) rt_call_indirect(c, MEM64(vt + 0x10));
}

// 0x143b43d30 / 0x143b44050 -- MSVC EH array iterators. CFG dispatch is dropped;
// lifted code never propagates exceptions, so only the forward path is needed.
static void ehvec_iter(CPU *c, int forward)
{
    uint64_t base = c->r[RCX];
    uint64_t esz  = c->r[RDX];
    uint64_t n    = c->r[R8];
    uint64_t fn   = c->r[R9];
    if (!base || !fn || !esz || n > (1u << 24)) return;
    int depth __attribute__((cleanup(rt_guest_restore_depth))) = rt_guest_depth();
    for (uint64_t i = 0; i < n; i++) {
        uint64_t elem = forward ? base + i * esz
                                : base + (n - 1 - i) * esz;
        CPU sub = *c;
        sub.r[RCX] = elem;
        rt_guest_push(&sub);             // its frame grows below c's
        rt_call_indirect(&sub, fn);
        rt_guest_pop();
    }
}
void runner_143b44050(CPU *c) { ehvec_iter(c, 1); }   // __ehvec_ctor_iter
void runner_143b43d30(CPU *c) { ehvec_iter(c, 0); }   // __ehvec_dtor_iter

// 0x143760080 -- variadic diagnostic reporter: log it and set the sticky flag
// callers test.
static uint64_t g_diag_count;
void runner_143760080(CPU *c)
{
    g_diag_count++;
    MEM8(0x1459a4962ull) = 1;                      // sticky "error seen" flag
    const char *fmt = (const char *)(uintptr_t)c->r[RCX];
    if (fmt && g_diag_count <= 64) {
        // Win64 varargs: rdx/r8/r9, then the stack (past the shadow space).
        uint64_t a[3] = { c->r[RDX], c->r[R8], c->r[R9] };
        char out[300]; int o = 0, k = 0;
        for (const char *q = fmt; *q && o < 280; q++) {
            if (*q != '%' || !q[1]) { out[o++] = *q; continue; }
            q++;
            while (*q && strchr("0123456789.-+ l", *q)) q++;
            uint64_t v = k < 3 ? a[k] : MEM64(c->r[RSP] + 0x28 + 8u * (unsigned)(k - 3)); k++;
            if (*q == 's') o += snprintf(out + o, sizeof out - o, "%.80s", v ? (const char *)(uintptr_t)v : "(null)");
            else if (*q == 'd' || *q == 'i') o += snprintf(out + o, sizeof out - o, "%d", (int)v);
            else if (*q == 'p' || *q == 'x') o += snprintf(out + o, sizeof out - o, "%#llx", (unsigned long long)v);
            else o += snprintf(out + o, sizeof out - o, "%%%c", *q);
        }
        out[o < 299 ? o : 299] = 0;
        RB_LOG("[gm] %s", out);
    }
}

// 0x143760470 -- GML built-in call trampoline (the hottest primitive):
//   f(self rcx, other rdx, result r8, argc r9d, index [arg5], RValue **args [arg6])
// Callees take a flat RValue array while callers hold pointers, hence the copy.
// Descriptor table: 24-byte entries, callee pointer at +8.
#define G_SCRIPT_TABLE 0x1459a4a10ull

// index is a YYVAR val the Android runner patched via Code_Function_Find, i.e.
// an index into libyoyo's own built-in table.
extern void Code_Function_GET_the_function(int index, const char **name,
                                           void **fn, int *argc)
    __asm__("_Z30Code_Function_GET_the_functioniPPKcPPvPi");
extern int the_numb;                 // libyoyo: number of registered built-ins
static uint64_t g_unresolved_calls;



// ---- compressed tilemaps ---------------------------------------------------
// Newer GameMaker RLE-compresses tile layers (byte >= 128: next u32 repeated
// byte-127 times; else that many literal u32s); 2023.8 reads them raw. At room
// start, decode each tile layer from the WAD and write it via the tilemap API.
extern unsigned char *yyl_wad_base __asm__("g_pWADBaseAddress") __attribute__((weak));
extern void yyl_create_string(RV *r, const char *s) __asm__("_Z14YYCreateStringP6RValuePKc") __attribute__((weak));
typedef void (*yy_builtin)(void *, void *, void *, int, void *);
static yy_builtin find_builtin(const char *want)
{
    for (int i = 0; i < the_numb; i++) {
        const char *n = 0; void *f = 0; int a = 0;
        Code_Function_GET_the_function(i, &n, &f, &a);
        if (n && !strcmp(n, want)) return (yy_builtin)f;
    }
    return 0;
}
static double rv_num(const RV *r)
{
    double d = 0;
    if ((r->kind & KIND_MASK) == K_REAL) memcpy(&d, &r->v, 8);
    else d = (double)(int64_t)r->v;
    return d;
}
static uint32_t wad_u32(const unsigned char *b, uint64_t off) { uint32_t v; memcpy(&v, b + off, 4); return v; }

void rt_fix_room_tiles(int room)
{
    if (!&yyl_wad_base || !yyl_wad_base || !yyl_create_string) return;
    const unsigned char *b = yyl_wad_base;
    if (memcmp(b, "FORM", 4)) return;
    uint64_t total = 8ull + wad_u32(b, 4), off = 8, ro = 0;
    while (off + 8 <= total) {
        if (!memcmp(b + off, "ROOM", 4)) { ro = off + 8; break; }
        off += 8ull + wad_u32(b, off + 4);
    }
    if (!ro || room < 0 || (uint32_t)room >= wad_u32(b, ro)) return;
    uint64_t r = wad_u32(b, ro + 4 + 4ull * room), lay = wad_u32(b, r + 4 * 22);
    if (!lay) return;
    static yy_builtin f_layer_get_id, f_tilemap_get_id, f_tilemap_set; static int looked;
    if (!looked) { looked = 1; f_layer_get_id = find_builtin("layer_get_id");
                   f_tilemap_get_id = find_builtin("layer_tilemap_get_id"); f_tilemap_set = find_builtin("tilemap_set"); }
    if (!f_layer_get_id || !f_tilemap_get_id || !f_tilemap_set) return;
    uint32_t nl = wad_u32(b, lay);
    for (uint32_t k = 0; k < nl; k++) {
        uint64_t lp = wad_u32(b, lay + 4 + 4ull * k);
        if (wad_u32(b, lp + 8) != 4) continue;                       // tile layers only
        const char *lname = (const char *)(b + wad_u32(b, lp));
        uint64_t q = lp + 36; q += 12 + 12ull * wad_u32(b, q + 8);   // skip effect block
        uint32_t tx = wad_u32(b, q + 4), ty = wad_u32(b, q + 8); q += 12;
        uint64_t n = (uint64_t)tx * ty;
        if (!n || n > (1u << 24)) continue;
        uint32_t *t = (uint32_t *)malloc(n * 4);
        if (!t) continue;
        uint64_t got = 0, p = q;
        while (got < n && p < total) {
            unsigned op = b[p++];
            if (op >= 128) { uint32_t v = wad_u32(b, p); p += 4; for (unsigned i = 0; i < op - 127 && got < n + 1; i++) { if (got < n) t[got] = v; got++; } }
            else { for (unsigned i = 0; i < op; i++) { if (got < n) t[got] = wad_u32(b, p); got++; p += 4; } }
        }
        if (got != n) { RB_LOG("[tiles] room %d layer %s: not RLE data (%llu/%llu), left as is", room, lname,
                               (unsigned long long)got, (unsigned long long)n); free(t); continue; }
        RV a[4], res; memset(a, 0, sizeof a);
        res.kind = 5; res.v = 0;
        yyl_create_string(&a[0], lname);
        f_layer_get_id(&res, 0, 0, 1, a);
        rv_release(&a[0]);
        double lid = rv_num(&res);
        a[0] = res; res.kind = 5; res.v = 0;
        f_tilemap_get_id(&res, 0, 0, 1, a);
        RV map = res;
        if (lid < 0 || ((map.kind & KIND_MASK) == K_REAL && rv_num(&map) < 0)) {
            RB_LOG("[tiles] room %d layer %s: no runtime tilemap", room, lname); free(t); continue;
        }
        for (uint32_t y = 0; y < ty; y++)
            for (uint32_t x = 0; x < tx; x++) {
                double dv = (double)t[(uint64_t)y * tx + x], dx = x, dy = y;
                a[0] = map;
                a[1].kind = K_REAL; memcpy(&a[1].v, &dv, 8);
                a[2].kind = K_REAL; memcpy(&a[2].v, &dx, 8);
                a[3].kind = K_REAL; memcpy(&a[3].v, &dy, 8);
                res.kind = 5; res.v = 0;
                f_tilemap_set(&res, 0, 0, 4, a);
            }
        RB_LOG("[tiles] room %d layer %s: wrote %ux%u decoded tiles", room, lname, tx, ty);
        free(t);
    }
}

// ---- GLR desktop -> mobile shader remap --------------------------------
// GLR's desktop shaders flip Y for D3D render targets, which blacks out the GLES
// composite; use the mobile twins instead. Ids are SHDR asset indices.
static int glr_shader_remap(int id)
{
    switch (id) {
    case 24: return 23;   // glr_shader_gamma              -> _gamma_mobile
    case 22: return 21;   // glr_shader_gamma_fxaa         -> _gamma_fxaa_mobile
    case 20: return 19;   // glr_shader_gamma_blur         -> _gamma_blur_mobile
    case 34: return 30;   // glr_shader_mesh               -> _mesh_mobile
    case 31: return 29;   // glr_shader_mesh_static        -> _mesh_mobile_static
    case 17: return 15;   // glr_shader_directional        -> _directional_mobile
    case 12: return 11;   // glr_shader_directional_custom -> _directional_custom_mobile
    default: return id;
    }
}

// YYGML_shader_set(int)
extern void yyl_shader_set(int) __asm__("_Z16YYGML_shader_seti") __attribute__((weak));
void runner_1437b89a0(CPU *c)
{
    if (!yyl_shader_set) { rt_unbound(c, 0x1437b89a0ull, "_Z16YYGML_shader_seti"); return; }
    int id = (int)(int32_t)c->r[RCX];
    yyl_shader_set(glr_shader_remap(id));
}

// Remap the shader arg of lookup built-ins so handles match what shader_set binds.
// The arg is a real or a typed asset ref (kind 0xf, index in the low 32 bits).
static void remap_shader_arg(RV *a)
{
    uint32_t k = a->kind & KIND_MASK;
    if (k == K_REAL) {
        double d; memcpy(&d, &a->v, 8);
        if (d == (double)(int)d) { d = glr_shader_remap((int)d); memcpy(&a->v, &d, 8); }
    } else if (k == 0xf) {
        a->v = (a->v & ~0xffffffffull) | (uint32_t)glr_shader_remap((int)(uint32_t)a->v);
    }
}

void runner_143760470(CPU *c)
{
    uint64_t self   = c->r[RCX];
    uint64_t other  = c->r[RDX];
    RV      *result = (RV *)(uintptr_t)c->r[R8];
    int32_t  argc   = (int32_t)(uint32_t)c->r[R9];

    // stack args: past the return address and the 32-byte shadow space
    uint64_t sp     = c->r[RSP];
    int32_t  index  = (int32_t)MEM64(sp + 0x28);
    uint64_t argv   = MEM64(sp + 0x30);

    if (result) {
        if (is_refcounted(result->kind)) rv_release(result);
        result->kind = 5;                    // VALUE_UNDEFINED
        result->v = 0;
    }
    c->r[RAX] = (uint64_t)(uintptr_t)result;

    if (argc < 0 || argc > 1024) argc = 0;
    RV flat[64], *heap = 0, *flatp = flat;
    if (argc > 64) {
        heap = (RV *)malloc((size_t)argc * sizeof(RV));
        if (!heap) return;
        flatp = heap;
    }
    for (int32_t i = 0; i < argc; i++) {
        uint64_t p = argv ? MEM64(argv + (uint64_t)i * 8u) : 0;
        if (p) memcpy(&flatp[i], (void *)(uintptr_t)p, sizeof(RV));
        else   memset(&flatp[i], 0, sizeof(RV));
    }

    // GET_the_function leaves its outputs untouched for an out-of-range index
    // and its own upper check admits index == the_numb, so bound it here.
    typedef void (*yy_fn)(void *, void *, void *, int, void *);
    const char *nm = 0; void *fp = 0; int ac = 0;
    if (index >= 0 && index < the_numb)
        Code_Function_GET_the_function(index, &nm, &fp, &ac);
    if (fp) {
        // Built-ins that need adapting for this runtime, classified once per index.
        enum { SP_UNKNOWN = 0, SP_NONE, SP_EMITTER_DESTROY, SP_SHADER_LOOKUP };
        static uint8_t special[8192];
        int sp = SP_NONE;
        if (index < 8192) {
            if (special[index] == SP_UNKNOWN)
                special[index] = !nm ? SP_NONE
                    : !strcmp(nm, "part_emitter_destroy") ? SP_EMITTER_DESTROY
                    : (!strcmp(nm, "shader_get_uniform") || !strcmp(nm, "shader_get_sampler_index") ||
                       !strcmp(nm, "shader_is_compiled")) ? SP_SHADER_LOOKUP : SP_NONE;
            sp = special[index];
        }
        // Destroying an already-destroyed emitter is a no-op in the newer runtime;
        // 2023.8 raises "invalid reference".
        if (sp == SP_EMITTER_DESTROY && argc >= 2) {
            static void *exists_fp; static int looked;
            if (!looked) {
                looked = 1;
                for (int i = 0; i < the_numb; i++) {
                    const char *n2 = 0; void *f2 = 0; int a2 = 0;
                    Code_Function_GET_the_function(i, &n2, &f2, &a2);
                    if (n2 && !strcmp(n2, "part_emitter_exists")) { exists_fp = f2; break; }
                }
            }
            if (exists_fp) {
                RV ex; ex.kind = 5; ex.v = 0;
                ((yy_fn)exists_fp)(&ex, (void *)(uintptr_t)self, (void *)(uintptr_t)other, 2, flatp);
                double d = 0; if ((ex.kind & KIND_MASK) == K_REAL) memcpy(&d, &ex.v, 8); else d = (double)(ex.v != 0);
                if (d == 0.0) { free(heap); return; }
            }
        }
        if (sp == SP_SHADER_LOOKUP && argc > 0)
            remap_shader_arg(&flatp[0]);
        // First call of each built-in: name it, for tracing start-up order.
        static uint8_t seen[8192];
        if (index < 8192 && !seen[index]) {
            seen[index] = 1;
            RB_LOG("[bind] first call of built-in %s (#%d, argc %d)", nm ? nm : "?", index, (int)argc);
        }
        // As YYGML_CallLegacyFunction: g_pFunction = this RFunction (errors name
        // it), restored afterwards even on throw.
        void *saved_fn __attribute__((cleanup(restore_g_pfunction))) = &g_pFunction_var ? g_pFunction_var : 0;
        if (&g_pFunction_var && &the_functions_var && the_functions_var)
            g_pFunction_var = the_functions_var + (size_t)index * 0x18;
        ((yy_fn)fp)(result, (void *)(uintptr_t)self, (void *)(uintptr_t)other,
                    (int)argc, flatp);
    } else {
        // -1 here means Code_Function_Find did not know the name
        if (g_unresolved_calls++ < 32)
            RB_LOG("[bind] built-in call with unresolved index %d\n", index);
    }

    free(heap);
    c->r[RAX] = (uint64_t)(uintptr_t)result;
}

// 0x1402fa2a0 -- set RValue to REAL from int32, releasing first
void runner_1402fa2a0(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    if (d) {
        if (is_refcounted(d->kind)) rv_release(d);
        double v = (double)(int32_t)(uint32_t)c->r[RDX];
        memcpy(&d->v, &v, 8);
        d->kind = K_REAL;
    }
    c->r[RAX] = c->r[RCX];
}

// 0x1403078f0 -- construct from bool; value is stored as a DOUBLE
void runner_1403078f0(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    if (d) {
        double v = (c->r[RDX] & 1u) ? 1.0 : 0.0;
        memcpy(&d->v, &v, 8);
        d->kind = K_BOOL;
    }
    c->r[RAX] = c->r[RCX];
}

// 0x1402fa350 -- tail-jump alias of INT32_RValue
void runner_143763c70(CPU *c);
void runner_1402fa350(CPU *c) { runner_143763c70(c); }

// 0x1402f8170 -- tail-jump alias of BOOL_RValue
void runner_1437625c0(CPU *c);
void runner_1402f8170(CPU *c) { runner_1437625c0(c); }

// 0x14030b950 -- in-place RValue += int32, kind-dispatched
void runner_14030b950(CPU *c)
{
    RV *v = (RV *)(uintptr_t)c->r[RCX];
    int32_t n = (int32_t)(uint32_t)c->r[RDX];
    c->r[RAX] = c->r[RCX];
    if (!v) return;
    switch (v->kind & KIND_MASK) {
    case K_REAL: { double d; memcpy(&d, &v->v, 8); d += n;
                   memcpy(&v->v, &d, 8); v->kind = K_REAL; break; }
    case K_INT32: v->v = (uint32_t)((int32_t)(uint32_t)v->v + n); break;
    case K_INT64: v->v = (uint64_t)((int64_t)v->v + n); break;
    case K_BOOL:  { double d = ((v->v ? 1.0 : 0.0) + n);
                    memcpy(&v->v, &d, 8); v->kind = K_REAL; break; }
    default: break;                            // string/other: original errors
    }
}

// 0x1402fa360 -- the '++' operator
void runner_1402fa360(CPU *c)
{
    RV *v = (RV *)(uintptr_t)c->r[RCX];
    c->r[RAX] = c->r[RCX];
    if (!v) return;
    switch (v->kind & KIND_MASK) {
    case K_REAL: { double d; memcpy(&d, &v->v, 8); d += 1.0;
                   memcpy(&v->v, &d, 8); break; }
    case K_INT32: v->v = (uint32_t)((int32_t)(uint32_t)v->v + 1); break;
    case K_INT64: v->v = (uint64_t)((int64_t)v->v + 1); break;
    case K_BOOL:  { double d = (v->v ? 1.0 : 0.0) + 1.0;
                    memcpy(&v->v, &d, 8); v->kind = K_REAL; break; }
    case K_STRING: { double d = rv_to_real(v) + 1.0;
                     rv_release(v); memcpy(&v->v, &d, 8);
                     v->kind = K_REAL; break; }
    default: break;
    }
}

// 0x1402f7ba0 / 0x1402fa5c0 -- YYRValue operator== / !=, exactly
// `YYCompareVal(a, b, g_GMLMathEpsilon, false) ==/!= 0`.
extern int yy_compareval(void *a, void *b, double prec, int flag)
    __asm__("_Z12YYCompareValRK6RValueS1_db") __attribute__((weak));
static int rv_compare(CPU *c)
{
    double eps = *(const double *)(uintptr_t)0x1455af068ull;   // g_GMLMathEpsilon
    if (!yy_compareval) return 1;
    return yy_compareval((void *)(uintptr_t)c->r[RCX], (void *)(uintptr_t)c->r[RDX], eps, 0);
}
void runner_1402f7ba0(CPU *c) { c->r[RAX] = rv_compare(c) == 0 ? 1u : 0u; }
void runner_1402fa5c0(CPU *c) { c->r[RAX] = rv_compare(c) != 0 ? 1u : 0u; }

void runner_bind_stats(void)
{
    fprintf(stderr, "[bind] strings leaked at refcount 0 : %llu\n",
            (unsigned long long)g_leaked_strings);
    fprintf(stderr, "[bind] owned-PTR releases unhandled : %llu\n",
            (unsigned long long)g_owned_ptr_hits);
    fprintf(stderr, "[bind] script calls unresolved      : %llu\n",
            (unsigned long long)g_unresolved_calls);
    fprintf(stderr, "[bind] root pushes / pops           : %llu / %llu\n",
            (unsigned long long)g_root_pushes,
            (unsigned long long)g_root_pops);
}

// 0x143761370 -- YYSetScriptRef(out, fn, self): fn is a guest address, so pass
// the native thunk the runner can call.
extern void yy_setscriptref(void *out, void *fn, void *self)
    __asm__("_Z14YYSetScriptRefP6RValuePFRS_P9CInstanceS3_S1_iPS0_EP12YYObjectBase")
    __attribute__((weak));
extern void *rt_guest_fn_native(uint64_t guest) __attribute__((weak));

void runner_143761370(CPU *c)
{
    void    *out  = (void *)(uintptr_t)c->r[RCX];
    uint64_t fn   = c->r[RDX];
    void    *self = (void *)(uintptr_t)c->r[R8];
    c->r[RAX] = (uint64_t)(uintptr_t)out;
    if (!out || !yy_setscriptref || !rt_guest_fn_native) {
        RB_LOG("[bind] YYSetScriptRef unavailable (fn 0x%llx)\n", (unsigned long long)fn);
        return;
    }
    void *native = fn ? rt_guest_fn_native(fn) : 0;
    yy_setscriptref(out, native, self);
}

// 0x143b444b0 -- MSVC __chkstk: the guest stack is committed, so no probing;
// rax (frame size) must survive for the caller's `sub rsp, rax`.
void runner_143b444b0(CPU *c) { (void)c; }

// 0x1402f7850 -- SYYStackTrace(name, line): push a frame onto the list whose
// head (pYYStackTrace) is at 0x1459e3a70.
#define G_STACKTRACE_HEAD 0x1459e3a70ull
void runner_1402f7850(CPU *c)
{
    uint64_t self = c->r[RCX];
    MEM64(self + 8)    = c->r[RDX];
    MEM32(self + 0x10) = (uint32_t)c->r[R8];
    MEM64(self)        = MEM64(G_STACKTRACE_HEAD);
    MEM64(G_STACKTRACE_HEAD) = self;
    c->r[RAX] = self;
}

// 0x1437609e0 -- YYGML_GetStaticObject(id): id is 100000 + the script's SCPT
// index, which both runners share.
extern char yy_getstaticobject[] __asm__("_Z21YYGML_GetStaticObjecti") __attribute__((weak));
extern void yyl_add_global_object(void *obj) __asm__("_Z15AddGlobalObjectP12YYObjectBase") __attribute__((weak));
void runner_1437609e0(CPU *c)
{
    if (!yy_getstaticobject) { c->r[RAX] = 0; return; }
    int id = (int)(uint32_t)c->r[RCX];
    rt_call_foreign(c, (uint64_t)(uintptr_t)yy_getstaticobject);
    // 2023.8 never GC-scans static objects (g_pHashStaticObjs); root each once
    // as a global object or anything held only in a `static` gets collected.
    if (c->r[RAX] && yyl_add_global_object && id >= 100000 && id < 100000 + (1 << 20)) {
        static uint8_t rooted[(1 << 20) / 8];
        uint32_t k = (uint32_t)(id - 100000);
        if (!(rooted[k >> 3] & (1u << (k & 7)))) {
            rooted[k >> 3] |= (uint8_t)(1u << (k & 7));
            yyl_add_global_object((void *)(uintptr_t)c->r[RAX]);
        }
    }
    static int logged;
    if (logged < 40 || !c->r[RAX]) {          // every NULL, plus the first few
        logged++;
        RB_LOG("[bind] GetStaticObject(%d) -> %p\n", id, (void *)(uintptr_t)c->r[RAX]);
    }
}

// 0x143772840 -- YYCompareVal(a, b, double prec, bool). Win64 assigns registers
// by position (xmm2, r9), AAPCS64 by kind (w2, d0): marshal by hand.

void runner_143772840(CPU *c)
{
    if (!yy_compareval) { rt_unbound(c, 0x143772840ull, "YYCompareVal"); return; }
    double prec = x_getsd(c, 2);
    int flag = (int)(uint8_t)c->r[R9];
    c->r[RAX] = (uint64_t)(uint32_t)yy_compareval((void *)(uintptr_t)c->r[RCX],
                                                  (void *)(uintptr_t)c->r[RDX], prec, flag);
    static int traced;
    uint64_t ret_at = MEM64(c->r[RSP]);
    if ((ret_at == 0x140496f8full || ret_at == 0x140496fc2ull) && traced < 40) {
        traced++;
        const uint8_t *a = (const uint8_t *)(uintptr_t)c->r[RCX], *b = (const uint8_t *)(uintptr_t)c->r[RDX];
        uint64_t av = 0, bv = 0; uint32_t ak = 0, bk = 0;
        if (a) { memcpy(&av, a, 8); memcpy(&ak, a + 12, 4); }
        if (b) { memcpy(&bv, b, 8); memcpy(&bk, b + 12, 4); }
        RB_LOG("[cmp] kind %#x val %#llx vs kind %#x val %#llx -> %d (from %#llx)",
               ak, (unsigned long long)av, bk, (unsigned long long)bv, (int)(int32_t)c->r[RAX],
               (unsigned long long)MEM64(c->r[RSP]));
    }
}

// 0x143760140 -- string append (dest = dest + src), as YYRValue operator+: new
// holder over a YYAlloc'd buffer, then release the old dest holder.
// Lengths mask off the constant-string bit.
extern void *yy_operator_new2(size_t n) __asm__("_Znwm")       __attribute__((weak));
extern void *yy_yyalloc(int n)          __asm__("_Z7YYAlloci") __attribute__((weak));
void runner_143760140(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    RV *s = (RV *)(uintptr_t)c->r[RDX];
    if (!d || !s) return;
    RefThing *l = (RefThing *)(uintptr_t)d->v;
    RefThing *r = (RefThing *)(uintptr_t)s->v;
    const char *ls = l ? (const char *)l->thing : 0;
    const char *rs = r ? (const char *)r->thing : 0;
    int ll = l ? (l->size & 0x7fffffff) : 0;
    int rl = r ? (r->size & 0x7fffffff) : 0;

    RefThing *h = yy_operator_new2 ? (RefThing *)yy_operator_new2(sizeof *h)
                                   : (RefThing *)malloc(sizeof *h);
    if (h) {
        char *buf = yy_yyalloc ? (char *)yy_yyalloc(ll + rl + 1) : (char *)malloc((size_t)(ll + rl + 1));
        h->thing = buf;
        h->size = ll + rl;
        h->refcount = 1;
        if (buf) {
            if (ls) strcpy(buf, ls);
            if (rs) strcpy(buf + ll, rs);
            buf[ll + rl] = 0;
        }
    }
    d->v = (uint64_t)(uintptr_t)h;
    d->kind = K_STRING;
    if (l) refstring_dec(l);
    c->r[RAX] = (uint64_t)(uintptr_t)d;
}

// Hand bindings for functions the callgraph never put in the generated switch
// (their callers reach them through the dispatch table instead).
static void register_late_hand_bindings(void);
void rt_register_hand_bindings(void)
{
    rt_register_native(0x143760140ull, runner_143760140);
    register_late_hand_bindings();
}

// ---- MSVC thread-safe local statics ------------------------------------------
// Guards are compared to this thread's _Init_thread_epoch (TLS +0x18);
// _Init_global_epoch is at 0x145631bd0. SRW lock/condvar -> pthread mutex/cond.
#include <pthread.h>
#define G_INIT_GLOBAL_EPOCH 0x145631bd0ull
#define TLS_INIT_THREAD_EPOCH 0x18
void *rt_tls_block(void);
static pthread_mutex_t g_static_mx = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_static_cv = PTHREAD_COND_INITIALIZER;

static int32_t *thread_epoch(void)
{
    return (int32_t *)((uint8_t *)rt_tls_block() + TLS_INIT_THREAD_EPOCH);
}

// 0x143b43c20 -- _Init_thread_header(int *once)
void runner_143b43c20(CPU *c)
{
    int32_t *once = (int32_t *)(uintptr_t)c->r[RCX];
    pthread_mutex_lock(&g_static_mx);
    if (*once == 0) {
        *once = -1;                          // this thread initializes
    } else {
        while (*once == -1) {                // another thread is initializing
            pthread_cond_wait(&g_static_cv, &g_static_mx);
            if (*once == 0) {                // it aborted; take over
                *once = -1;
                pthread_mutex_unlock(&g_static_mx);
                return;
            }
        }
        *thread_epoch() = (int32_t)MEM32(G_INIT_GLOBAL_EPOCH);
    }
    pthread_mutex_unlock(&g_static_mx);
}

// 0x143b43bc0 -- _Init_thread_footer(int *once)
void runner_143b43bc0(CPU *c)
{
    int32_t *once = (int32_t *)(uintptr_t)c->r[RCX];
    pthread_mutex_lock(&g_static_mx);
    int32_t e = (int32_t)MEM32(G_INIT_GLOBAL_EPOCH) + 1;
    MEM32(G_INIT_GLOBAL_EPOCH) = (uint32_t)e;
    *once = e;
    *thread_epoch() = e;
    pthread_mutex_unlock(&g_static_mx);
    pthread_cond_broadcast(&g_static_cv);
}

// 0x143b44038 -- atexit(fn). Registered destructors would only run at process
// exit, which Android does not deliver to apps; report success.
void runner_143b44038(CPU *c) { c->r[RAX] = 0; }

// 0x1437d09b0 -- import thunk: jmp [InitializeSRWLock]. An SRW lock is one
// pointer-sized word whose initial state is 0 (SRWLOCK_INIT).
void runner_1437d09b0(CPU *c) { MEM64(c->r[RCX]) = 0; }

// 0x1437b6b00 -- YYGML_draw_sprite_part: the newer header passes image_index as
// a float (xmm2), 2023.8 an int. top, w, h, x, y are stack floats from +0x28.
extern void yyl_draw_sprite_part(void *self, int spr, int sub, float left, float top,
                                 float w, float h, float x, float y)
    __asm__("_Z22YYGML_draw_sprite_partP9CInstanceiiffffff") __attribute__((weak));
void runner_1437b6b00(CPU *c)
{
    if (!yyl_draw_sprite_part) { rt_unbound(c, 0x1437b6b00ull, "YYGML_draw_sprite_part"); return; }
    const float *stk = (const float *)(uintptr_t)(c->r[RSP] + 0x28);
    yyl_draw_sprite_part((void *)(uintptr_t)c->r[RCX], (int32_t)c->r[RDX], (int)floorf(x_getss(c, 2)),
                         x_getss(c, 3), stk[0], stk[2], stk[4], stk[6], stk[8]);
    c->r[RAX] = 0;
}

// ---- CRT internals reached from translated code -----------------------------
// 0x143b88e40 -- read MXCSR: report the x86 default (all masked, round-nearest).
void runner_143b88e40(CPU *c) { c->r[RAX] = 0x1f80; }
// 0x143b88e50 -- write MXCSR: modes are not emulated.
void runner_143b88e50(CPU *c) { (void)c; }
// 0x143b45ea4 -- InitializeCriticalSectionEx wrapper: report success.
void runner_143b45ea4(CPU *c) { c->r[RAX] = 1; }

// 0x143b49c50 -- _CxxThrowException(object, ThrowInfo*). A C++ throw cannot
// unwind through translated frames; stop loudly rather than continue past it.
void runner_143b49c50(CPU *c)
{
    uint64_t ti = c->r[RDX];
    // ThrowInfo: +0x0c pCatchableTypeArray (image-relative); first entry -> TypeDescriptor name at +0x10.
    const char *name = "?";
    if (rt_image_contains(ti)) {
        uint64_t cta = 0x140000000ull + MEM32(ti + 0x0c);
        if (rt_image_contains(cta)) {
            uint64_t ct = 0x140000000ull + MEM32(cta + 4);
            uint64_t td = rt_image_contains(ct) ? 0x140000000ull + MEM32(ct + 4) : 0;
            if (rt_image_contains(td)) name = (const char *)(uintptr_t)(td + 0x10);
        }
    }
    RB_LOG("C++ exception thrown in translated code: type %s, object %#llx, return address %#llx",
           name, (unsigned long long)c->r[RCX], (unsigned long long)MEM64(c->r[RSP]));
    abort();
}
// 0x143b446e0 -- __report_gsfailure: a /GS stack cookie check failed.
void runner_143b446e0(CPU *c)
{
    RB_LOG("stack cookie check failed in translated code, return address %#llx",
           (unsigned long long)MEM64(c->r[RSP]));
    abort();
}

// 0x1437b6c00 -- sprite_get_texture(result&, sprite, subimg), a direct entry in
// the newer header; 2023.8 only has the built-in form. Returns &result.
typedef struct { double v; uint32_t flags, kind; } rb_rvalue;
extern void yyl_F_SpriteGetTexture(void *result, void *self, void *other, int argc, rb_rvalue *args)
    __asm__("_Z18F_SpriteGetTextureR6RValueP9CInstanceS2_iPS_") __attribute__((weak));
void runner_1437b6c00(CPU *c)
{
    if (!yyl_F_SpriteGetTexture) { rt_unbound(c, 0x1437b6c00ull, "F_SpriteGetTexture"); return; }
    rb_rvalue args[2] = { { (double)(int32_t)c->r[RDX], 0, 0 }, { (double)(int32_t)c->r[R8], 0, 0 } };
    yyl_F_SpriteGetTexture((void *)(uintptr_t)c->r[RCX], NULL, NULL, 2, args);
    c->r[RAX] = c->r[RCX];
}

// 0x1437c1790 -- ds_grid_create(result&, w, h): the newer runtime returns a typed
// handle; 2023.8 has none, so store the plain index as a real.
extern int yyl_ds_grid_create(int w, int h) __asm__("_Z20YYGML_ds_grid_createii") __attribute__((weak));
void runner_1437c1790(CPU *c)
{
    if (!yyl_ds_grid_create) { rt_unbound(c, 0x1437c1790ull, "YYGML_ds_grid_create"); return; }
    rb_rvalue *r = (rb_rvalue *)(uintptr_t)c->r[RCX];
    int idx = yyl_ds_grid_create((int32_t)c->r[RDX], (int32_t)c->r[R8]);
    r->v = (double)idx; r->flags = 0; r->kind = 0;
    c->r[RAX] = c->r[RCX];
}

// 0x1437c51c0 -- vertex_submit(buffer, prim, const YYRValue &tex, offset, count);
// 2023.8 only has (buffer, prim, tex), so sub-ranges other than (0, -1) are ignored.
extern void yyl_F_Vertex_Submit(void *result, void *self, void *other, int argc, rb_rvalue *args)
    __asm__("_Z23F_Vertex_Submit_releaseR6RValueP9CInstanceS2_iPS_") __attribute__((weak));
void runner_1437c51c0(CPU *c)
{
    if (!yyl_F_Vertex_Submit) { rt_unbound(c, 0x1437c51c0ull, "F_Vertex_Submit_release"); return; }
    int32_t offset = (int32_t)c->r[R9];
    int64_t count  = (int64_t)MEM64(c->r[RSP] + 0x28);
    static int warned;
    if ((offset != 0 || count != -1) && !warned++)
        RB_LOG("[bind] vertex_submit sub-range (%d, %lld) not supported by this runner; submitting all", offset, (long long)count);
    // tex is a const YYRValue& (kind PTR at +0xc), not a raw pointer
    const rb_rvalue *tex = (const rb_rvalue *)(uintptr_t)c->r[R8];
    rb_rvalue args[3] = { { (double)(int32_t)c->r[RCX], 0, 0 }, { (double)(int32_t)c->r[RDX], 0, 0 }, { -1.0, 0, 0 } };
    if (tex) args[2] = *tex;
    rb_rvalue result = { 0, 0, 5 };
    yyl_F_Vertex_Submit(&result, NULL, NULL, 3, args);
    c->r[RAX] = 0;
}

// 0x1437a1b50 -- YYGML_keyboard_check(int key). 2023.8 Android files letters
// under lowercase char codes, Windows under uppercase VKs: accept either.
extern _Bool yyl_keyboard_check(int key) __asm__("_Z20YYGML_keyboard_checki") __attribute__((weak));
static _Bool kb_check(int key)
{
    if (!yyl_keyboard_check) return 0;
    if (yyl_keyboard_check(key)) return 1;
    if (key >= 'A' && key <= 'Z') return yyl_keyboard_check(key + 32);
    if (key == 13) return yyl_keyboard_check(10);           // Enter arrives as its character '\n'
    return 0;
}
void runner_1437a1b50(CPU *c)
{
    int key = (int32_t)c->r[RCX];
    _Bool r = kb_check(key);
    c->r[RAX] = r ? 1 : 0;
}

// keyboard_key as Windows reports it (letters uppercase); Android leaves it 0
// for non-text keys. Its YYVAR.val is at 0x14574dc88.
#define YYVAR_KEYBOARD_KEY_VAL 0x14574dc88ull
static int kb_held_key(void)
{
    if (!yyl_keyboard_check || !yyl_keyboard_check(1)) return 0;   // vk_anykey
    for (int k = 8; k < 256; k++)
        if (yyl_keyboard_check(k)) return (k >= 'a' && k <= 'z') ? k - 32 : k;
    return 0;
}

// 0x143773540 -- Variable_GetBuiltIn_Direct(YYObjectBase*, int var, int arr, RValue*),
// with keyboard_key filled in as above when the runner reports 0.
extern _Bool yyl_getbuiltin(void *o, int var, int arr, void *res)
    __asm__("_Z26Variable_GetBuiltIn_DirectP12YYObjectBaseiiP6RValue") __attribute__((weak));
void runner_143773540(CPU *c)
{
    if (!yyl_getbuiltin) { rt_unbound(c, 0x143773540ull, "Variable_GetBuiltIn_Direct"); return; }
    int var = (int32_t)c->r[RDX];
    RV *res = (RV *)(uintptr_t)c->r[R9];
    _Bool ok = yyl_getbuiltin((void *)(uintptr_t)c->r[RCX], var, (int32_t)c->r[R8], res);
    c->r[RAX] = ok ? 1 : 0;
    if (ok && res && var == (int32_t)MEM32(YYVAR_KEYBOARD_KEY_VAL) && (res->kind & KIND_MASK) == K_REAL) {
        double d; memcpy(&d, &res->v, 8);
        if (d == 0.0) {
            int k = kb_held_key();
            if (k) { d = (double)k; memcpy(&res->v, &d, 8); }
        }
    }
}

// 0x1437c1c90 -- YYGML_ds_map_add(int map, const YYRValue &key, const YYRValue &val).
extern int yyl_ds_map_add(int map, void *key, void *val) __asm__("_Z16YYGML_ds_map_addiRK8YYRValueS1_") __attribute__((weak));
void runner_1437c1c90(CPU *c)
{
    if (!yyl_ds_map_add) { rt_unbound(c, 0x1437c1c90ull, "YYGML_ds_map_add"); return; }
    int map = (int32_t)c->r[RCX];
    RV *key = (RV *)(uintptr_t)c->r[RDX];
    int r = yyl_ds_map_add(map, key, (void *)(uintptr_t)c->r[R8]);
    c->r[RAX] = (uint32_t)r;
}

// ---- misc bindings -----------------------------------------------------------
// 0x143756ee0 -- YYRValue copy constructor: clear, then copy-construct.
void runner_1402f7890(CPU *c);
void runner_143756ee0(CPU *c)
{
    RV *d = (RV *)(uintptr_t)c->r[RCX];
    if (d) memset(d, 0, sizeof *d);
    runner_1402f7890(c);
    c->r[RAX] = c->r[RCX];
}

// 0x1437b8910 -- current shader's index (shader_current()), -1 when none.
void runner_1437b8910(CPU *c)
{
    static yy_builtin f; static int looked;
    if (!looked) { looked = 1; f = find_builtin("shader_current"); }
    int r = -1;
    if (f) {
        RV res; res.kind = 5; res.v = 0;
        f(&res, 0, 0, 0, 0);
        r = (int)rv_num(&res);
    }
    c->r[RAX] = (uint64_t)(uint32_t)r;
}

// 0x143765f50 -- `number * string` (GML repeats the string): a = string b
// repeated (int)a times, written back into a. Reached from the multiply helper.
extern void yyl_create_string2(RV *r, const char *s) __asm__("_Z14YYCreateStringP6RValuePKc") __attribute__((weak));
void runner_143765f50(CPU *c)
{
    RV *a = (RV *)(uintptr_t)c->r[RCX];
    RV *b = (RV *)(uintptr_t)c->r[RDX];
    c->r[RAX] = c->r[RCX];
    if (!a || !b || !yyl_create_string2) return;
    int n = (int)rv_to_int(a);
    const char *str = (b->kind & KIND_MASK) == K_STRING ? rv_str(b) : "";
    size_t len = strlen(str);
    char *buf = (char *)malloc((n > 0 ? (size_t)n * len : 0) + 1);
    if (!buf) return;
    size_t o = 0;
    for (int i = 0; i < n; i++) { memcpy(buf + o, str, len); o += len; }
    buf[o] = 0;
    RV out; memset(&out, 0, sizeof out);
    yyl_create_string2(&out, buf);
    free(buf);
    if (is_refcounted(a->kind)) rv_release(a);
    *a = out;
}

// Every hand binding below the registration point, so the ones the generated
// switch has no case for are still reachable through dispatch.
static void register_late_hand_bindings(void)
{
    rt_register_native(0x143b43c20ull, runner_143b43c20);   // _Init_thread_header
    rt_register_native(0x143b43bc0ull, runner_143b43bc0);   // _Init_thread_footer
    rt_register_native(0x143b44038ull, runner_143b44038);   // atexit
    rt_register_native(0x1437d09b0ull, runner_1437d09b0);   // InitializeSRWLock thunk
    rt_register_native(0x1437b6b00ull, runner_1437b6b00);   // YYGML_draw_sprite_part (float sub-image)
    rt_register_native(0x143b88e40ull, runner_143b88e40);   // read MXCSR
    rt_register_native(0x143b88e50ull, runner_143b88e50);   // write MXCSR
    rt_register_native(0x143b45ea4ull, runner_143b45ea4);   // InitializeCriticalSectionEx wrapper
    rt_register_native(0x143b49c50ull, runner_143b49c50);   // _CxxThrowException
    rt_register_native(0x143b446e0ull, runner_143b446e0);   // __report_gsfailure
    rt_register_native(0x1437b6c00ull, runner_1437b6c00);   // sprite_get_texture(result, sprite, subimg)
    rt_register_native(0x1437c1790ull, runner_1437c1790);   // ds_grid_create(result, w, h)
    rt_register_native(0x1437c51c0ull, runner_1437c51c0);   // vertex_submit(buf, prim, tex, offset, count)
    rt_register_native(0x1437a1b50ull, runner_1437a1b50);   // keyboard_check (letter case bridge)
    rt_register_native(0x143773540ull, runner_143773540);   // Variable_GetBuiltIn_Direct (+keyboard_key)
    rt_register_native(0x1437c1c90ull, runner_1437c1c90);   // ds_map_add
    rt_register_native(0x1437b89a0ull, runner_1437b89a0);   // shader_set (GLR mobile remap)
    rt_register_native(0x143756ee0ull, runner_143756ee0);   // YYRValue copy ctor
    rt_register_native(0x1437b8910ull, runner_1437b8910);   // shader_current
    rt_register_native(0x143765f50ull, runner_143765f50);   // number * string
}
