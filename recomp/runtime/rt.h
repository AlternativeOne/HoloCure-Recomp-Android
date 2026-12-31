// x86-64 -> C recompilation runtime: CPU state, lazy flags, memory, dispatch.
#ifndef RECOMP_RT_H
#define RECOMP_RT_H

#include <stdint.h>
#include <string.h>

enum { RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI,
       R8, R9, R10, R11, R12, R13, R14, R15, NGPR };

// Lazy flag evaluation: record the op that last set flags, derive CC on demand.
// F_DIRECT stores an explicit ZF/CF/PF/SF/OF set (used by comis*/bt*).
enum { F_NONE = 0, F_ADD, F_SUB, F_LOGIC, F_INC, F_DEC, F_SHL, F_SHR, F_SAR,
       F_NEG, F_DIRECT };

enum { DF_CF = 1, DF_ZF = 2, DF_PF = 4, DF_SF = 8, DF_OF = 16 };

typedef struct {
    uint64_t r[NGPR];
    uint8_t  xmm[16][16];

    // lazy flag state
    uint64_t fl_dst, fl_src, fl_res;
    uint8_t  fl_op, fl_size;   // size in bytes: 1,2,4,8
    uint8_t  fl_direct;        // bitmask, valid when fl_op == F_DIRECT
} CPU;

// ---------------------------------------------------------------- memory
// The PE image is mapped at its preferred ImageBase, so guest addresses are
// host addresses and RIP-relative references resolve without fixups.
#define MEM8(a)   (*(uint8_t  *)(uintptr_t)(a))
#define MEM16(a)  (*(uint16_t *)(uintptr_t)(a))
#define MEM32(a)  (*(uint32_t *)(uintptr_t)(a))
#define MEM64(a)  (*(uint64_t *)(uintptr_t)(a))

static inline void mem_read16b(void *d, uint64_t a)  { memcpy(d, (void *)(uintptr_t)a, 16); }
static inline void mem_write16b(uint64_t a, const void *s) { memcpy((void *)(uintptr_t)a, s, 16); }

// ---------------------------------------------------------------- helpers
static inline uint64_t mask_sz(uint64_t v, uint8_t sz) {
    switch (sz) {
        case 1:  return v & 0xffu;
        case 2:  return v & 0xffffu;
        case 4:  return v & 0xffffffffu;
        default: return v;
    }
}
static inline int64_t sext_sz(uint64_t v, uint8_t sz) {
    switch (sz) {
        case 1:  return (int8_t)v;
        case 2:  return (int16_t)v;
        case 4:  return (int32_t)v;
        default: return (int64_t)v;
    }
}
static inline uint64_t msb_sz(uint8_t sz) { return 1ull << (sz * 8 - 1); }

static inline void set_flags(CPU *c, uint8_t op, uint64_t d, uint64_t s, uint64_t r, uint8_t sz) {
    c->fl_op = op; c->fl_dst = d; c->fl_src = s; c->fl_res = r; c->fl_size = sz;
}
static inline void set_flags_direct(CPU *c, uint8_t bits) {
    c->fl_op = F_DIRECT; c->fl_direct = bits;
}

// ---------------------------------------------------------------- flags
static inline int fl_zf(const CPU *c) {
    if (c->fl_op == F_DIRECT) return (c->fl_direct & DF_ZF) != 0;
    return mask_sz(c->fl_res, c->fl_size) == 0;
}
static inline int fl_sf(const CPU *c) {
    if (c->fl_op == F_DIRECT) return (c->fl_direct & DF_SF) != 0;
    return (mask_sz(c->fl_res, c->fl_size) & msb_sz(c->fl_size)) != 0;
}

static inline int fl_cf(const CPU *c) {
    uint64_t d = mask_sz(c->fl_dst, c->fl_size), s = mask_sz(c->fl_src, c->fl_size);
    switch (c->fl_op) {
        case F_DIRECT: return (c->fl_direct & DF_CF) != 0;
        case F_ADD:   return mask_sz(c->fl_res, c->fl_size) < d;
        case F_SUB:   return d < s;
        case F_NEG:   return d != 0;
        case F_LOGIC: return 0;
        default:      return 0;
    }
}
static inline int fl_of(const CPU *c) {
    uint64_t m = msb_sz(c->fl_size);
    uint64_t d = mask_sz(c->fl_dst, c->fl_size), s = mask_sz(c->fl_src, c->fl_size),
             r = mask_sz(c->fl_res, c->fl_size);
    switch (c->fl_op) {
        case F_DIRECT: return (c->fl_direct & DF_OF) != 0;
        case F_ADD: return (~(d ^ s) & (d ^ r) & m) != 0;
        case F_SUB: return ((d ^ s) & (d ^ r) & m) != 0;
        case F_NEG: return d == m;
        default:    return 0;
    }
}
static inline int fl_pf(const CPU *c) {
    if (c->fl_op == F_DIRECT) return (c->fl_direct & DF_PF) != 0;
    uint8_t v = (uint8_t)c->fl_res;
    v ^= v >> 4; v ^= v >> 2; v ^= v >> 1;
    return (~v) & 1;
}

// ---------------------------------------------------------------- xmm
// Scalar FP lives in the low lane; 128-bit ops use the raw byte array.
static inline double   x_getsd(const CPU *c, int i) { double  v; memcpy(&v, c->xmm[i], 8); return v; }
static inline float    x_getss(const CPU *c, int i) { float   v; memcpy(&v, c->xmm[i], 4); return v; }
static inline void     x_setsd(CPU *c, int i, double v) { memcpy(c->xmm[i], &v, 8); }
static inline void     x_setss(CPU *c, int i, float  v) { memcpy(c->xmm[i], &v, 4); }
static inline uint64_t x_getq(const CPU *c, int i) { uint64_t v; memcpy(&v, c->xmm[i], 8); return v; }
static inline void     x_setq(CPU *c, int i, uint64_t v) { memcpy(c->xmm[i], &v, 8); }
static inline void     x_zero_hi(CPU *c, int i) { memset(c->xmm[i] + 8, 0, 8); }

static inline void x_bitop(CPU *c, int d, const uint8_t *s, int op) {
    for (int k = 0; k < 16; k++) {
        if (op == 0) c->xmm[d][k] ^= s[k];
        else if (op == 1) c->xmm[d][k] &= s[k];
        else c->xmm[d][k] |= s[k];
    }
}
// byte-granular right shift of the whole 128-bit lane (psrldq)
static inline void x_psrldq(CPU *c, int d, unsigned n) {
    uint8_t t[16] = {0};
    if (n < 16) memcpy(t, c->xmm[d] + n, 16 - n);
    memcpy(c->xmm[d], t, 16);
}

// comis*/ucomis*: unordered -> ZF=PF=CF=1 ; else CF=(a<b), ZF=(a==b)
static inline void x_cmp_flags(CPU *c, double a, double b) {
    uint8_t f = 0;
    if (a != a || b != b)      f = DF_ZF | DF_PF | DF_CF;
    else if (a < b)            f = DF_CF;
    else if (a == b)           f = DF_ZF;
    set_flags_direct(c, f);
}

// condition codes
static inline int cc_e (const CPU *c) { return fl_zf(c); }
static inline int cc_ne(const CPU *c) { return !fl_zf(c); }
static inline int cc_b (const CPU *c) { return fl_cf(c); }
static inline int cc_ae(const CPU *c) { return !fl_cf(c); }
static inline int cc_be(const CPU *c) { return fl_cf(c) || fl_zf(c); }
static inline int cc_a (const CPU *c) { return !fl_cf(c) && !fl_zf(c); }
static inline int cc_l (const CPU *c) { return fl_sf(c) != fl_of(c); }
static inline int cc_ge(const CPU *c) { return fl_sf(c) == fl_of(c); }
static inline int cc_le(const CPU *c) { return fl_zf(c) || (fl_sf(c) != fl_of(c)); }
static inline int cc_g (const CPU *c) { return !fl_zf(c) && (fl_sf(c) == fl_of(c)); }
static inline int cc_s (const CPU *c) { return fl_sf(c); }
static inline int cc_ns(const CPU *c) { return !fl_sf(c); }
static inline int cc_p (const CPU *c) { return fl_pf(c); }
static inline int cc_np(const CPU *c) { return !fl_pf(c); }

// ---------------------------------------------------------------- dispatch
// Indirect calls resolve an original guest address to its lifted function.
typedef void (*lifted_fn)(CPU *);
void      rt_register(uint64_t guest_addr, lifted_fn fn);
lifted_fn rt_lookup(uint64_t guest_addr);
void      rt_call_indirect(CPU *c, uint64_t guest_addr);

// Unlifted / native-backed targets (runner shims) route through here.
void rt_call_native(CPU *c, uint64_t guest_addr);

// Guest entry from native code (runtime/guest_entry.c). Every CPU that runs
// guest code must be registered while it runs, so a nested entry can find
// stack space below everything still live on this thread.
void    *rt_gml_enter(lifted_fn f, void *a1, void *a2, void *a3, int a4, void *a5);
void     rt_guest_push(CPU *c);
void     rt_guest_pop(void);
uint64_t rt_guest_floor(void);

// Emulated Windows TEB for this thread (runtime/guest_entry.c): gs-relative
// operands in translated code resolve against it.
uint64_t rt_gs_base(void);

void rt_unimplemented(const char *what, uint64_t addr);

// ---------------------------------------------------------------- image
// Maps the packed PE sections at their original VAs; lifted code reads
// globals through plain pointers once this succeeds.
int      rt_image_load(const char *path);
int      rt_image_load_mem(const unsigned char *data, size_t len);
int      rt_stack_init(unsigned long bytes);
void     rt_cpu_init(CPU *c);
uint64_t rt_image_base(void);

#endif // RECOMP_RT_H
