// Android boot: map the user's own HoloCure.exe (from HOLOCURE_GAME_DIR) at its
// original VAs, since lifted code dereferences guest addresses directly.
#include "rt.h"
#include "rt_ext.h"

#include <android/log.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define LOGI(...) __android_log_print(ANDROID_LOG_INFO,  "yycrecomp", __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, "yycrecomp", __VA_ARGS__)

void game_register_all(void);   // generated in build/gen/dispatch.c
int  rt_image_load_pe(const unsigned char *exe, size_t len);   // runtime/image.c

int rt_vtable_remap_init(void);   // generated: runtime/vtable_remap.c
void rt_install_crash_reporter(void);   // runtime/guest_entry.c
void rt_register_libyoyo_bindings(void);   // generated: runtime/runner_bind_libyoyo.c
void rt_register_hand_bindings(void);      // runtime/runner_bind.c

// Runner-written globals the game reads from the image; on Android libyoyo has
// its own copies, mirrored in here.
extern void  *g_pGlobal;               // global-scope object
extern void **g_ContextStack;          // GC context (root) stack
extern int    g_ContextStackTop;
#define IMG_PGLOBAL   0x145785c18ull
#define IMG_CTX_STACK 0x14577b8e0ull
#define IMG_CTX_TOP   0x14577b8e8ull

void rt_sync_runner_globals(void)
{
    MEM64(IMG_PGLOBAL)   = (uint64_t)(uintptr_t)g_pGlobal;
    MEM64(IMG_CTX_STACK) = (uint64_t)(uintptr_t)g_ContextStack;
    MEM32(IMG_CTX_TOP)   = (uint32_t)g_ContextStackTop;
}

#define EXE_NAME "holocure.exe"

// Extracted game files folder, set by the Java side before the library loads.
const char *rt_game_dir(void)
{
    const char *d = getenv("HOLOCURE_GAME_DIR");
    return (d && *d) ? d : 0;
}

static int g_booted;

int rt_android_boot(void)
{
    if (g_booted) return 0;

    const char *dir = rt_game_dir();
    if (!dir) { LOGE("[boot] HOLOCURE_GAME_DIR not set"); return -1; }
    char path[1024];
    snprintf(path, sizeof path, "%s/%s", dir, EXE_NAME);

    int fd = open(path, O_RDONLY);
    if (fd < 0) { LOGE("[boot] cannot open %s", path); return -1; }
    struct stat st;
    if (fstat(fd, &st) != 0) { close(fd); LOGE("[boot] fstat failed"); return -1; }

    const unsigned char *exe = mmap(NULL, (size_t)st.st_size, PROT_READ,
                                    MAP_PRIVATE, fd, 0);
    close(fd);
    if (exe == MAP_FAILED) { LOGE("[boot] mmap %s failed", path); return -1; }

    int rc = rt_image_load_pe(exe, (size_t)st.st_size);
    munmap((void *)exe, (size_t)st.st_size);   // sections were copied out
    if (rc != 0) { LOGE("[boot] image load failed (%s)", path); return -1; }
    LOGI("[boot] %s mapped at guest base 0x%llx", path,
         (unsigned long long)rt_image_base());

    if (rt_stack_init(8u << 20) != 0) { LOGE("[boot] stack init failed"); return -1; }

    game_register_all();
    rt_register_libyoyo_bindings();          // reachable by address too
    rt_register_hand_bindings();
    LOGI("[boot] dispatch table registered");

    // MSVC vs Itanium vtable layout for the two virtual calls translated
    // code makes (see tools/gen_vtable_remap.py)
    LOGI("[boot] vtable remap: %d entries", rt_vtable_remap_init());
    rt_install_crash_reporter();

    g_booted = 1;
    return 0;
}
