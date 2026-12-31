#!/usr/bin/env python3
"""Identify floating-point routines by running them in unicorn and comparing with C math functions.

No AVX: the unset CRT feature flag sends MSVC math down its SSE2 path. Import calls abort the run.
Usage: fingerprint.py EXE ADDR [ADDR ...]
"""
import math
import struct
import sys
from pathlib import Path

import numpy as np
import pefile
from unicorn import UC_ARCH_X86, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED, UC_MODE_64, Uc, UcError
from unicorn.x86_const import (UC_X86_REG_RAX, UC_X86_REG_RCX, UC_X86_REG_RDX,
                               UC_X86_REG_RIP, UC_X86_REG_RSP, UC_X86_REG_XMM0,
                               UC_X86_REG_XMM1, UC_X86_REG_XMM2, UC_X86_REG_XMM3)

STACK_TOP = 0x7FFF0000
STOP = 0x10000000
IAT_LO, IAT_HI = 0x14419C000, 0x14419D000
XMM = [UC_X86_REG_XMM0, UC_X86_REG_XMM1, UC_X86_REG_XMM2, UC_X86_REG_XMM3]

INPUTS_1 = [0.5, 1.0, 2.25, -1.3, 3.0, 10.5, 0.001, -7.75]
INPUTS_2 = [(2.0, 3.0), (7.5, 2.0), (-1.3, 0.7), (0.5, -2.0), (10.0, 3.0), (3.5, 1.25)]

ONE = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "exp": math.exp,
       "log": math.log, "log10": math.log10, "log2": math.log2, "sqrt": math.sqrt,
       "floor": math.floor, "ceil": math.ceil, "round": round, "trunc": math.trunc,
       "fabs": abs, "atan": math.atan, "asin": math.asin, "acos": math.acos,
       "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh, "exp2": lambda x: 2.0 ** x,
       "cbrt": lambda x: math.copysign(abs(x) ** (1 / 3), x)}
TWO = {"pow": math.pow, "atan2": math.atan2, "fmod": math.fmod, "hypot": math.hypot,
       "fmin": min, "fmax": max, "copysign": math.copysign, "remainder": math.remainder}


def load(exe):
    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    uc = Uc(UC_ARCH_X86, UC_MODE_64)
    for s in pe.sections:
        va = base + s.VirtualAddress
        lo, hi = va & ~0xFFF, (va + max(s.Misc_VirtualSize, s.SizeOfRawData) + 0xFFF) & ~0xFFF
        uc.mem_map(lo, hi - lo)
        raw = data[s.PointerToRawData:s.PointerToRawData + s.SizeOfRawData]
        uc.mem_write(va, raw)
    uc.mem_map(STACK_TOP - 0x100000, 0x100000)
    uc.mem_map(STOP & ~0xFFF, 0x1000)
    return uc


def call(uc, fn, xmm_args, single):
    for i, v in enumerate(xmm_args):
        raw = struct.pack("<f", v) if single else struct.pack("<d", v)
        uc.reg_write(XMM[i], int.from_bytes(raw.ljust(16, b"\0"), "little"))
    rsp = STACK_TOP - 0x1000
    rsp -= 8
    uc.mem_write(rsp, struct.pack("<Q", STOP))
    uc.reg_write(UC_X86_REG_RSP, rsp)
    hit_import = []

    def code_hook(u, addr, size, _):
        if IAT_LO <= addr < IAT_HI:
            hit_import.append(addr)
            u.emu_stop()
    h = uc.hook_add(UC_HOOK_CODE, code_hook, begin=IAT_LO, end=IAT_HI)
    try:
        uc.emu_start(fn, STOP, timeout=2_000_000, count=200_000)
    finally:
        uc.hook_del(h)
    if hit_import or uc.reg_read(UC_X86_REG_RIP) != STOP:
        return None
    x0 = uc.reg_read(UC_X86_REG_XMM0).to_bytes(16, "little")
    return struct.unpack("<f", x0[:4])[0] if single else struct.unpack("<d", x0[:8])[0]


def close(a, b, single):
    if a is None or b is None:
        return False
    if math.isnan(a) and math.isnan(b):
        return True
    tol = 1e-6 if single else 1e-12
    return abs(a - b) <= tol * max(1.0, abs(b))


def identify(uc, fn):
    best = []
    for single in (True, False):
        cast = (lambda v: float(np.float32(v))) if single else float
        for arity, cands, inputs in ((1, ONE, [(x,) for x in INPUTS_1]), (2, TWO, INPUTS_2)):
            try:
                outs = [call(uc, fn, [cast(v) for v in args], single) for args in inputs]
            except UcError:
                continue
            if any(o is None for o in outs):
                continue
            for name, f in cands.items():
                ok = 0
                for args, o in zip(inputs, outs):
                    try:
                        want = f(*[cast(v) for v in args])
                        want = cast(want)
                    except (ValueError, OverflowError, ZeroDivisionError):
                        want = float("nan")
                    ok += close(o, want, single)
                if ok == len(inputs):
                    best.append((name + ("f" if single else ""), arity, single))
    return best


def main():
    uc = load(sys.argv[1])
    for a in sys.argv[2:]:
        fn = int(a, 16)
        r = identify(uc, fn)
        print(f"  {fn:#x}: {', '.join(f'{n}({k} arg{'s' if k > 1 else ''})' for n, k, _ in r) or 'no candidate matched'}")


if __name__ == "__main__":
    main()
