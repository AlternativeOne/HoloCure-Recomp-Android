#!/usr/bin/env python3
"""Typed bindings (gen_runner_libyoyo.py): Win64 reg/stack int/fp args and results survive."""
import subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from gen_runner_libyoyo import typed_call

SIG = "d(p,i,f,d,f,i,d)"
body = "\n".join(typed_call(0x1, "yyl_test", SIG))
src = f'''#include "rt.h"
#include <stdio.h>
static int g_ok;
static char g_obj;
double test_mixed(void *p, int32_t i, float f, double d, float f5, int32_t i6, double d7)
{{
    g_ok = (p == &g_obj) && i == -7 && f == 1.5f && d == 2.25 && f5 == -3.5f && i6 == 42 && d7 == 9.125;
    if (!g_ok) printf("  got p=%p i=%d f=%g d=%g f5=%g i6=%d d7=%g\\n", p, i, f, d, f5, i6, d7);
    return 123.5;
}}
extern char yyl_test[] __asm__("test_mixed");
void runner_test(CPU *c)
{{
{body}
}}
static uint64_t stk[64];
int main(void)
{{
    CPU c; memset(&c, 0, sizeof c);
    c.r[RSP] = (uint64_t)(uintptr_t)&stk[8];             // [rsp] = return address
    c.r[RCX] = (uint64_t)(uintptr_t)&g_obj;               // arg0 pointer
    c.r[RDX] = (uint64_t)(uint32_t)-7;                    // arg1 int
    x_setss(&c, 2, 1.5f);                                 // arg2 float  -> xmm2
    x_setsd(&c, 3, 2.25);                                 // arg3 double -> xmm3
    float f5 = -3.5f; memcpy((char *)(uintptr_t)(c.r[RSP] + 0x28), &f5, 4);   // arg4 float  (stack)
    MEM64(c.r[RSP] + 0x30) = 42;                                                 // arg5 int    (stack)
    double d7 = 9.125; memcpy((char *)(uintptr_t)(c.r[RSP] + 0x38), &d7, 8);   // arg6 double (stack)
    runner_test(&c);
    int fail = !g_ok || x_getsd(&c, 0) != 123.5;
    printf("  typed binding %s: %s\\n", "{SIG}", fail ? "FAIL" : "ok");
    return fail;
}}'''
with tempfile.TemporaryDirectory() as d:
    d = Path(d); (d/"t.c").write_text(src)
    subprocess.run(["gcc", "-O0", "-w", "-I", ROOT/"runtime", "-o", d/"t", d/"t.c"], check=True)
    sys.exit(subprocess.run([d/"t"]).returncode)
