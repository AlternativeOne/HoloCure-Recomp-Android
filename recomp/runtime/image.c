// Maps the packed PE image at its original ImageBase so lifted code can
// dereference absolute addresses directly, and provides a guest stack.
#include "rt.h"
#include "rt_ext.h"

#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

int rt_image_load_pe(const unsigned char *file, size_t flen);

#define MAGIC "RCIM\x01\x00\x00\x00"
#define PAGE  4096u

static uint64_t g_base;
static uint64_t g_lo = ~0ull, g_hi;   // extent of the mapped sections
static void    *g_stack;
static size_t   g_stack_sz;

static uint64_t rd64(const uint8_t *p) { uint64_t v; memcpy(&v, p, 8); return v; }
static uint32_t rd32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return v; }

static size_t round_up(size_t v, size_t a) { return (v + a - 1) & ~(a - 1); }

// Map one section at its original VA and copy its file bytes in; the rest
// of the virtual size stays zero (BSS-like tail of .data).
static int map_section(const char *name, uint64_t va, uint32_t vsz,
                       const uint8_t *raw, uint32_t rsz)
{
    size_t len = round_up(vsz, PAGE);
    if (va < g_lo) g_lo = va;
    if (va + len > g_hi) g_hi = va + len;
    void *want = (void *)(uintptr_t)va;
    void *got = mmap(want, len, PROT_READ | PROT_WRITE,
                     MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (got == MAP_FAILED) {
        // fall back to plain MAP_FIXED if the kernel lacks NOREPLACE
        got = mmap(want, len, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    }
    if (got != want) {
        fprintf(stderr, "[image] %-8s could not map at %p (got %p)\n",
                name, want, got);
        return -1;
    }
    if (rsz) memcpy(got, raw, rsz);   // callers keep rsz <= vsz
    return 0;
}

int rt_image_load(const char *path)
{
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror("open image"); return -1; }
    struct stat st;
    if (fstat(fd, &st) != 0) { perror("fstat"); close(fd); return -1; }

    uint8_t *file = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (file == MAP_FAILED) { perror("mmap image"); return -1; }
    int rc = rt_image_load_mem(file, (size_t)st.st_size);
    munmap(file, (size_t)st.st_size);   // sections were copied out already
    return rc;
}

// The image may live inside another mapping (an APK entry stored uncompressed),
// so the section walk is kept separate from how the bytes were obtained.
int rt_image_load_mem(const unsigned char *file, size_t flen)
{
    (void)flen;

    if (memcmp(file, MAGIC, 8) != 0) {
        fprintf(stderr, "[image] bad magic\n");
        return -1;
    }
    g_base = rd64(file + 8);
    uint32_t n = rd32(file + 16);

    const uint8_t *h = file + 20;
    for (uint32_t i = 0; i < n; i++, h += 32) {
        char name[9] = {0};
        memcpy(name, h, 8);
        if (map_section(name, rd64(h + 8), rd32(h + 16),
                        file + rd32(h + 24), rd32(h + 20)) != 0)
            return -1;
    }

    return 0;
}

// Same mapping straight from the .exe: every section but .reloc at ImageBase +
// RVA, size max(VirtualSize, SizeOfRawData).
int rt_image_load_pe(const unsigned char *file, size_t flen)
{
    if (flen < 0x40 || file[0] != 'M' || file[1] != 'Z') {
        fprintf(stderr, "[image] not a PE file\n");
        return -1;
    }
    uint32_t pe = rd32(file + 0x3c);
    if ((size_t)pe + 24 > flen || memcmp(file + pe, "PE\0\0", 4) != 0) {
        fprintf(stderr, "[image] bad PE header\n");
        return -1;
    }
    uint16_t nsec  = (uint16_t)(file[pe + 6]  | (file[pe + 7]  << 8));
    uint16_t optsz = (uint16_t)(file[pe + 20] | (file[pe + 21] << 8));
    const uint8_t *opt = file + pe + 24;
    if ((size_t)(opt - file) + optsz > flen || optsz < 32 ||
        (opt[0] | (opt[1] << 8)) != 0x20b) {          // PE32+ only
        fprintf(stderr, "[image] not a PE32+ image\n");
        return -1;
    }
    g_base = rd64(opt + 24);

    const uint8_t *sh = opt + optsz;
    if ((size_t)(sh - file) + (size_t)nsec * 40 > flen) {
        fprintf(stderr, "[image] section table overruns file\n");
        return -1;
    }
    for (uint16_t i = 0; i < nsec; i++, sh += 40) {
        char name[9] = {0};
        memcpy(name, sh, 8);
        if (strcmp(name, ".reloc") == 0) continue;   // mapped at preferred base
        uint32_t vsize = rd32(sh + 8), rva = rd32(sh + 12);
        uint32_t rsz = rd32(sh + 16), roff = rd32(sh + 20);
        if ((size_t)roff + rsz > flen) {
            fprintf(stderr, "[image] %s overruns file\n", name);
            return -1;
        }
        uint32_t vsz = vsize > rsz ? vsize : rsz;
        if (map_section(name, g_base + rva, vsz, file + roff, rsz) != 0)
            return -1;
    }
    return 0;
}

int rt_stack_init(size_t bytes)
{
    g_stack_sz = round_up(bytes, PAGE);
    g_stack = mmap(NULL, g_stack_sz, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (g_stack == MAP_FAILED) { perror("mmap stack"); g_stack = 0; return -1; }
    return 0;
}

void rt_cpu_init(CPU *c)
{
    memset(c, 0, sizeof(*c));
    if (g_stack) {
        // leave headroom above and below; keep 16-byte alignment
        uint64_t top = (uint64_t)(uintptr_t)g_stack + g_stack_sz - 4096;
        c->r[RSP] = top & ~15ull;
    }
}

uint64_t rt_image_base(void) { return g_base; }

// True for addresses inside the mapped guest image.
int rt_image_contains(uint64_t a) { return a >= g_lo && a < g_hi; }
