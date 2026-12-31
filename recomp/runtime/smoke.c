// Smoke test: map the image, verify globals read back, call lifted code.
// Builds natively (x86-64 host) and for arm64 from identical sources.
#include "rt.h"

#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void game_register_all(void);

static sigjmp_buf g_jmp;
static volatile int g_fault;
static volatile uint64_t g_fault_addr;

static void on_segv(int sig, siginfo_t *si, void *uc)
{
    (void)sig; (void)uc;
    g_fault = 1;
    g_fault_addr = (uint64_t)(uintptr_t)si->si_addr;
    siglongjmp(g_jmp, 1);
}

static void install_handler(void)
{
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = on_segv;
    sa.sa_flags = SA_SIGINFO | SA_NODEFER;
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
}

int main(int argc, char **argv)
{
    const char *img = argc > 1 ? argv[1] : "build/holocure.img";

    printf("== image ==\n");
    if (rt_image_load(img) != 0) { printf("  FAILED to map image\n"); return 1; }
    printf("  mapped at 0x%llx\n", (unsigned long long)rt_image_base());

    if (rt_stack_init(8u << 20) != 0) { printf("  FAILED stack\n"); return 1; }
    printf("  guest stack 8 MiB\n");

    // globals must read back (0x1459e3a70 is in .data, .text start in .text)
    printf("== globals ==\n");
    install_handler();
    g_fault = 0;
    if (sigsetjmp(g_jmp, 1) == 0) {
        volatile uint64_t v = MEM64(0x1459e3a70ull);
        printf("  read [0x1459e3a70] = 0x%llx  (ok)\n", (unsigned long long)v);
        volatile uint32_t t = MEM32(0x140001000ull);
        printf("  read [.text start]  = 0x%08x  (ok)\n", (unsigned)t);
    } else {
        printf("  FAULT reading 0x%llx\n", (unsigned long long)g_fault_addr);
        return 1;
    }

    printf("== dispatch ==\n");
    game_register_all();
    uint64_t probe = argc > 2 ? strtoull(argv[2], NULL, 0) : 0;
    if (probe) {
        lifted_fn f = rt_lookup(probe);
        printf("  rt_lookup(0x%llx) = %s\n", (unsigned long long)probe,
               f ? "resolved" : "NOT FOUND");
        if (f) {
            CPU c;
            rt_cpu_init(&c);
            // return address sentinel; the caller pops it (lifted ret does not)
            c.r[RSP] -= 8;
            MEM64(c.r[RSP]) = 0xdead0000ull;
            printf("  calling lifted fn ...\n");
            g_fault = 0;
            if (sigsetjmp(g_jmp, 1) == 0) {
                f(&c);
                printf("  returned cleanly. rax=0x%llx rsp delta=%+lld\n",
                       (unsigned long long)c.r[RAX],
                       (long long)(c.r[RSP] - (rt_image_base() * 0)));
            } else {
                printf("  FAULT at 0x%llx while executing\n",
                       (unsigned long long)g_fault_addr);
            }
        }
    }
    printf("== done ==\n");
    return 0;
}
