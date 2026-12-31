#!/usr/bin/env python3
"""End-to-end call/ret lifting (assemble, lift, compile, run): locals and callee-saved regs survive."""
import subprocess, sys, tempfile, os
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from lift import Lifter
from capstone import Cs, CS_ARCH_X86, CS_MODE_64

BASE = 0x140001000
def main():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        subprocess.run(["as", "--64", "-o", d/"t.o", ROOT/"tests/lift_calls.S"], check=True)
        syms = {}
        for line in subprocess.run(["nm", d/"t.o"], capture_output=True, text=True).stdout.splitlines():
            a, t, n = line.split()
            syms[n] = int(a, 16)
        subprocess.run(["objcopy", "-O", "binary", "-j", ".text", d/"t.o", d/"t.bin"], check=True)
        code = (d/"t.bin").read_bytes()
        order = sorted(syms.items(), key=lambda kv: kv[1])
        fns = []
        for i, (n, off) in enumerate(order):
            end = order[i+1][1] if i+1 < len(order) else len(code)
            fns.append((n, BASE + off, BASE + end))
        md = Cs(CS_ARCH_X86, CS_MODE_64); md.detail = True
        lifted = {s for _, s, _ in fns}
        out = ['#include "rt.h"', "#include <stdio.h>"]
        out += [f"void sub_{s:x}(CPU *c);" for _, s, _ in fns]
        for n, s, e in fns:
            lf = Lifter(md, s, e, n, lambda a: a in lifted, lambda a: f"sub_{a:x}")
            lf.lift(code[s-BASE:e-BASE])
            out.append(f"void sub_{s:x}(CPU *c)\n{{\n" + "\n".join(lf.out) + "\n}")
        caller = BASE + syms["caller"]
        out.append(f"""
static uint64_t stk[4096];
void rt_call_native(CPU *c, uint64_t a) {{ (void)c; printf("unexpected native call 0x%llx\\n", (unsigned long long)a); }}
void rt_unimplemented(const char *w, uint64_t a) {{ printf("unimplemented %s at 0x%llx\\n", w, (unsigned long long)a); }}
int main(void) {{
    CPU c; memset(&c, 0, sizeof c);
    c.r[RSP] = (uint64_t)(uintptr_t)&stk[2048];
    c.r[RBX] = 0xB0B; c.r[R14] = 0xE14;
    uint64_t sp0 = c.r[RSP];
    c.r[RSP] -= 8; MEM64(c.r[RSP]) = 0xdead0000ull;      /* as a call site would */
    sub_{caller:x}(&c);
    c.r[RSP] += 8;
    int fail = 0;
    if (c.r[RAX] != 0x3333) {{ printf("  FAIL caller's local after a call: rax=%llx want 3333\\n", (unsigned long long)c.r[RAX]); fail++; }}
    if (c.r[RBX] != 0xB0B || c.r[R14] != 0xE14) {{ printf("  FAIL callee-saved: rbx=%llx r14=%llx\\n", (unsigned long long)c.r[RBX], (unsigned long long)c.r[R14]); fail++; }}
    if (c.r[RSP] != sp0) {{ printf("  FAIL rsp drifted by %lld\\n", (long long)(c.r[RSP] - sp0)); fail++; }}
    printf("  lifted->lifted call discipline: %s\\n", fail ? "FAIL" : "ok");
    return fail;
}}""")
        (d/"t.c").write_text("\n".join(out) + "\n")
        subprocess.run(["gcc", "-O0", "-w", "-I", ROOT/"runtime", "-o", d/"t", d/"t.c"], check=True)
        r = subprocess.run([d/"t"])
        sys.exit(r.returncode)

if __name__ == "__main__":
    main()
