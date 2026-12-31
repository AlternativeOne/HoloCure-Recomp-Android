// Semantic check: run one lifted function on a synthetic object and assert the
// RValue it produces. gml_Object_obj_BlackjackController_Alarm_1 (0x1410ff7c0):
//     rax = self->vtable ; rv = (*(rax+0x10))(self, varid)
//     if (kind(rv) refcounted) FREE_RValue(rv)
//     rv->kind = 0xa ; rv->value = 5
#include "rt.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

void game_register_all(void);
void sub_1410ff7c0(CPU *c);

#define VSLOT_GUEST 0x7f00000010ull   // sentinel guest addr for the vtable slot

static uint8_t  g_obj[64]   __attribute__((aligned(16)));
static uint64_t g_vtable[8] __attribute__((aligned(16)));
static uint8_t  g_rvalue[16] __attribute__((aligned(16)));
static int      g_vcalls;

// stands in for the virtual variable-fetch the game calls through +0x10
static void vslot_handler(CPU *c)
{
    g_vcalls++;
    c->r[RAX] = (uint64_t)(uintptr_t)g_rvalue;
}

int main(void)
{
    if (rt_image_load("build/holocure.img") != 0) return 1;
    if (rt_stack_init(8u << 20) != 0) return 1;
    game_register_all();
    rt_register(VSLOT_GUEST, vslot_handler);

    // synthetic self: object[0] -> vtable ; vtable[+0x10] -> our handler
    memset(g_obj, 0, sizeof g_obj);
    memset(g_vtable, 0, sizeof g_vtable);
    memset(g_rvalue, 0, sizeof g_rvalue);
    g_vtable[2] = VSLOT_GUEST;                       // byte offset 0x10
    *(uint64_t *)g_obj = (uint64_t)(uintptr_t)g_vtable;

    // kind 0 is not refcounted, so FREE_RValue must be skipped
    CPU c;
    rt_cpu_init(&c);
    c.r[RSP] -= 8;
    MEM64(c.r[RSP]) = 0xdead0000ull;
    c.r[RCX] = (uint64_t)(uintptr_t)g_obj;           // self

    sub_1410ff7c0(&c);

    uint64_t val  = *(uint64_t *)(g_rvalue + 0);
    uint32_t kind = *(uint32_t *)(g_rvalue + 12);

    printf("== semantic check: obj_BlackjackController_Alarm_1 ==\n");
    printf("  virtual calls through +0x10 : %d   (expect 1)\n", g_vcalls);
    printf("  RValue.kind  = 0x%x          (expect 0xa)\n", kind);
    printf("  RValue.value = %llu          (expect 5)\n", (unsigned long long)val);

    int ok = (g_vcalls == 1) && (kind == 0xa) && (val == 5);
    printf("  --> %s\n", ok ? "PASS" : "FAIL");
    return ok ? 0 : 1;
}
