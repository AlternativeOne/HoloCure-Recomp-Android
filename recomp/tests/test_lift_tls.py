#!/usr/bin/env python3
"""gs-relative (TLS) access through the real lifter and runtime: per-thread, not shared."""
import subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from lift import Lifter
from capstone import Cs, CS_ARCH_X86, CS_MODE_64

BASE = 0x140001000
with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    subprocess.run(["as", "--64", "-o", d/"t.o", ROOT/"tests/lift_tls.S"], check=True)
    subprocess.run(["objcopy", "-O", "binary", "-j", ".text", d/"t.o", d/"t.bin"], check=True)
    code = (d/"t.bin").read_bytes()
    md = Cs(CS_ARCH_X86, CS_MODE_64); md.detail = True
    lf = Lifter(md, BASE, BASE + len(code), "tls_bump", lambda a: False, lambda a: f"sub_{a:x}")
    lf.lift(code)
    src = ['#include "rt.h"', "#include <pthread.h>", "#include <stdio.h>",
           f"void sub_{BASE:x}(CPU *c)\n{{\n" + "\n".join(lf.out) + "\n}",
           f"""
void rt_call_native(CPU *c, uint64_t a) {{ (void)c; (void)a; }}
void rt_unimplemented(const char *w, uint64_t a) {{ printf("unimplemented %s at 0x%llx\\n", w, (unsigned long long)a); }}
static int bump(void) {{ CPU c; memset(&c, 0, sizeof c); sub_{BASE:x}(&c); return (int)c.r[RAX]; }}
static void *worker(void *arg) {{ (void)arg; int v = 0; for (int i = 0; i < 1000; i++) v = bump(); return (void *)(intptr_t)v; }}
int main(void) {{
    int fail = 0;
    int a = bump(), b = bump();
    if (a != 1 || b != 2) {{ printf("  FAIL same-thread counter: %d %d\\n", a, b); fail++; }}
    pthread_t t1, t2; void *r1, *r2;
    pthread_create(&t1, 0, worker, 0); pthread_create(&t2, 0, worker, 0);
    pthread_join(t1, &r1); pthread_join(t2, &r2);
    if ((intptr_t)r1 != 1000 || (intptr_t)r2 != 1000) {{ printf("  FAIL per-thread isolation: %ld %ld\\n", (long)(intptr_t)r1, (long)(intptr_t)r2); fail++; }}
    if (bump() != 3) {{ printf("  FAIL main thread disturbed by workers\\n"); fail++; }}
    printf("  gs:[0x58] TLS emulation: %s\\n", fail ? "FAIL" : "ok");
    return fail;
}}"""]
    (d/"t.c").write_text("\n".join(src) + "\n")
    subprocess.run(["gcc", "-O0", "-w", "-I", ROOT/"runtime", "-o", d/"t", d/"t.c",
                    ROOT/"runtime/guest_entry.c", ROOT/"runtime/image.c", "-lpthread"], check=True)
    sys.exit(subprocess.run([d/"t"]).returncode)
