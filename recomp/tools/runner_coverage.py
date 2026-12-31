#!/usr/bin/env python3
"""Write build/runner_coverage.json: reachable targets neither lifted nor bound, with ID evidence."""
import collections
import json
import re
import sys
from bisect import bisect_right
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_OP_REG, X86_REG_RIP

GAME_HI = 0x14373FB80      # end of YYC-generated code
CRT_LO = 0x143B00000       # statically linked MSVC runtime from here
INT_ARGS = ["rcx", "rdx", "r8", "r9"]
XMM_ARGS = ["xmm0", "xmm1", "xmm2", "xmm3"]


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    root = Path(__file__).resolve().parent.parent
    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    secs = [(base + s.VirtualAddress, s.Misc_VirtualSize, s.PointerToRawData, s.SizeOfRawData)
            for s in pe.sections]

    def off(va):
        for v, vs, fo, rs in secs:
            if v <= va < v + min(vs, rs):
                return fo + (va - v)
        return None

    def cstr(va):
        o = off(va)
        if o is None:
            return None
        e = data.find(b"\0", o, o + 160)
        b = data[o:e]
        return b.decode("latin1") if len(b) >= 4 and all(32 <= c < 127 for c in b) else None

    lifted, sites, callers = set(), collections.Counter(), collections.defaultdict(set)
    gen = build / "gen"
    for f in sorted(gen.glob("game_*.c")):
        cur = None
        for line in f.read_text(errors="ignore").splitlines():
            m = re.match(r"void sub_([0-9a-f]+)\(CPU \*c\)", line)
            if m:
                cur = int(m.group(1), 16)
                lifted.add(cur)
                continue
            for t in re.findall(r"rt_call_native\(c, 0x([0-9a-f]+)ull\)", line):
                sites[int(t, 16)] += 1
                callers[int(t, 16)].add(cur)
    hand = {int(a, 16) for a in re.findall(r"^void runner_([0-9a-f]+)\(CPU \*c\)",
                                           (root / "runtime/runner_bind.c").read_text(), re.M)}
    mapped = {int(r["addr"], 16): r["symbol"]
              for r in json.loads((build / "runner_symbol_map.json").read_text())}

    inv = json.loads((build / "inventory.json").read_text())
    end = {s: e for s, e, _ in inv["functions"]}
    starts = sorted(end)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    def body(a):
        o = off(a)
        if o is None:
            return []
        if a in end:
            lim = end[a]
        else:
            k = bisect_right(starts, a)
            lim = min(starts[k] if k < len(starts) else a + 0x2000, a + 0x2000)
        out, prev = [], None
        for x in md.disasm(data[o:o + (lim - a)], a):
            if x.mnemonic == "int3" and prev in ("ret", "jmp"):
                break
            out.append(x)
            prev = x.mnemonic
        return out

    def regs_read_before_write(ins):
        """Argument registers the body reads before writing (its inputs)."""
        written, read = set(), set()
        for x in ins[:40]:
            try:
                r_ids, w_ids = x.regs_access()
            except Exception:
                break
            rn = {x.reg_name(r) for r in r_ids}
            wn = {x.reg_name(r) for r in w_ids}
            for r in INT_ARGS + XMM_ARGS:
                alias = {r, {"rcx": "ecx", "rdx": "edx", "r8": "r8d", "r9": "r9d"}.get(r, r)}
                if (rn & alias) and r not in written:
                    read.add(r)
                if wn & alias:
                    written.add(r)
            if x.mnemonic in ("call", "ret", "jmp"):
                break
        return read

    def returns_xmm0(ins):
        last = None
        for x in ins:
            if x.mnemonic == "ret":
                return last
            try:
                _, w = x.regs_access()
            except Exception:
                continue
            wn = {x.reg_name(r) for r in w}
            if "xmm0" in wn:
                last = "xmm0"
            elif wn & {"rax", "eax", "al", "ax"}:
                last = "rax"
        return last

    rows = []
    for t, n in sites.items():
        if t in lifted or t in hand or t in mapped:
            continue
        ins = body(t)
        strs, calls = [], []
        for x in ins:
            for op in x.operands:
                if op.type == X86_OP_MEM and op.mem.base == X86_REG_RIP:
                    s = cstr(x.address + x.size + op.mem.disp)
                    if s and s not in strs:
                        strs.append(s)
            if x.mnemonic in ("call", "jmp") and x.operands and x.operands[0].type == X86_OP_IMM:
                tgt = x.operands[0].imm
                if not (t <= tgt < t + 0x2000 and x.mnemonic == "jmp"):
                    calls.append(tgt)
        region = "game" if t < GAME_HI else ("crt" if t >= CRT_LO else "runner")
        rows.append(dict(addr=hex(t), sites=n, region=region, size=(ins[-1].address + ins[-1].size - t) if ins else 0,
                         n_insns=len(ins), inputs=sorted(regs_read_before_write(ins)),
                         result=returns_xmm0(ins), strings=strs[:6],
                         callees=[hex(c) for c in dict.fromkeys(calls)][:12],
                         first=[f"{x.mnemonic} {x.op_str}" for x in ins[:10]],
                         callers=len(callers[t])))
    rows.sort(key=lambda r: -r["sites"])
    (build / "runner_coverage.json").write_text(json.dumps(rows, indent=1))

    total = sum(r["sites"] for r in rows)
    by = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        by[r["region"]][0] += 1
        by[r["region"]][1] += r["sites"]
    print(f"unimplemented call targets: {len(rows)}   call sites: {total:,}")
    for k, (c, s) in sorted(by.items()):
        print(f"  {k:7} {c:4} functions  {s:7,} sites")
    fl = [r for r in rows if r["result"] == "xmm0" or any(a.startswith("xmm") for a in r["inputs"])]
    print(f"  with floating-point arguments or result: {len(fl)}")


if __name__ == "__main__":
    main()
