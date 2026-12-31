#!/usr/bin/env python3
"""maxsd/minsd (NaN, signed zero), one-operand mul and cmovo through the real lifter."""
import subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from lift import Lifter
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
BASE = 0x140001000
with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    subprocess.run(["as", "--64", "-o", d/"t.o", ROOT/"tests/lift_arith.S"], check=True)
    syms = {l.split()[2]: int(l.split()[0], 16) for l in
            subprocess.run(["nm", d/"t.o"], capture_output=True, text=True).stdout.splitlines()}
    subprocess.run(["objcopy", "-O", "binary", "-j", ".text", d/"t.o", d/"t.bin"], check=True)
    code = (d/"t.bin").read_bytes()
    order = sorted(syms.items(), key=lambda kv: kv[1])
    md = Cs(CS_ARCH_X86, CS_MODE_64); md.detail = True
    out = ['#include "rt.h"', "#include <math.h>", "#include <stdio.h>"]
    for i, (n, o) in enumerate(order):
        e = order[i+1][1] if i+1 < len(order) else len(code)
        lf = Lifter(md, BASE+o, BASE+e, n, lambda a: False, lambda a: f"sub_{a:x}")
        lf.lift(code[o:e])
        out.append(f"void {n}(CPU *c)\n{{\n" + "\n".join(lf.out) + "\n}")
    out.append(r'''
void rt_call_native(CPU *c, uint64_t a) { (void)c; (void)a; }
void rt_unimplemented(const char *w, uint64_t a) { printf("  unimplemented %s at 0x%llx\n", w, (unsigned long long)a); }
uint64_t rt_gs_base(void) { return 0; }
static int fail;
static double fp2(void (*f)(CPU*), double a, double b) { CPU c; memset(&c,0,sizeof c); x_setsd(&c,0,a); x_setsd(&c,1,b); f(&c); return x_getsd(&c,0); }
static uint64_t i2(void (*f)(CPU*), uint64_t a, uint64_t b) { CPU c; memset(&c,0,sizeof c); c.r[RCX]=a; c.r[RDX]=b; f(&c); return c.r[RAX]; }
#define EXPECT(cond, ...) do { if (!(cond)) { fail++; printf("  FAIL: " __VA_ARGS__); printf("\n"); } } while (0)
int main(void) {
    EXPECT(fp2(fmax_sd, 1, 2) == 2 && fp2(fmax_sd, 2, 1) == 2, "maxsd ordinary");
    EXPECT(fp2(fmin_sd, 1, 2) == 1 && fp2(fmin_sd, 2, 1) == 1, "minsd ordinary");
    EXPECT(fp2(fmax_sd, NAN, 1) == 1, "maxsd(NaN,1) returns the source operand");
    EXPECT(isnan(fp2(fmax_sd, 1, NAN)), "maxsd(1,NaN) returns NaN (source)");
    EXPECT(signbit(fp2(fmax_sd, 0.0, -0.0)), "maxsd(+0,-0) returns -0 (source)");
    EXPECT(!signbit(fp2(fmin_sd, -0.0, 0.0)), "minsd(-0,+0) returns +0 (source)");
    EXPECT(i2(mul_ovf, 3, 4) == 12, "mul 3*4");
    EXPECT(i2(mul_ovf, 1ull<<63, 2) == ~0ull, "mul overflow -> cmovo picks -1");
    EXPECT(i2(mul_ovf, 1ull<<32, 1ull<<31) == 1ull<<63, "mul 2^32*2^31 no overflow");
    EXPECT(i2(mul32_hi, 0x80000000u, 4) == 2, "mul r32 high half in edx");
    printf("  maxsd/minsd, mul, cmovo: %s\n", fail ? "FAIL" : "ok");
    return fail;
}''')
    (d/"t.c").write_text("\n".join(out) + "\n")
    subprocess.run(["gcc", "-O0", "-w", "-I", ROOT/"runtime", "-o", d/"t", d/"t.c", "-lm"], check=True)
    sys.exit(subprocess.run([d/"t"]).returncode)
