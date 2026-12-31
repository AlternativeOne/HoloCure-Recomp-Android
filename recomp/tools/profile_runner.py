#!/usr/bin/env python3
"""Profile runner functions the game calls (strings, imports, fan-out, arg regs) for matching."""
import json
import re
import struct
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_REG_RIP

ARGREGS = {"rcx": 0, "rdx": 1, "r8": 2, "r9": 3,
           "ecx": 0, "edx": 1, "r8d": 2, "r9d": 3}


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    inv = json.loads((build / "inventory.json").read_text())
    cg = json.loads((build / "callgraph.json").read_text())

    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    starts = [s for s, _, _ in funcs]
    end_of = {s: e for s, e, _ in funcs}
    name_of = {s: n for s, _, n in funcs}

    targets = [(int(a, 16), c) for a, c in cg["runner_callees"]]

    pe = pefile.PE(exe, fast_load=False)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    secs = [(base + s.VirtualAddress, s.SizeOfRawData, s.PointerToRawData,
             s.Name.rstrip(b"\x00").decode(errors="replace")) for s in pe.sections]

    def off_of(va):
        for v, sz, fo, _ in secs:
            if v <= va < v + sz:
                return fo + (va - v)
        return None

    text_lo = next(v for v, _, _, n in secs if n == ".text")
    text_sz = next(sz for _, sz, _, n in secs if n == ".text")
    text_off = next(fo for _, _, fo, n in secs if n == ".text")

    # import thunks -> name
    iat = {}
    for ent in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []):
        dll = ent.dll.decode(errors="replace")
        for imp in ent.imports:
            nm = imp.name.decode(errors="replace") if imp.name else f"ord_{imp.ordinal}"
            iat[imp.address] = f"{dll}!{nm}"

    strre = re.compile(rb"[\x20-\x7e]{4,200}\x00")

    def str_at(va):
        fo = off_of(va)
        if fo is None:
            return None
        m = strre.match(data, fo)
        return m.group()[:-1].decode(errors="replace") if m else None

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    out = []
    for addr, sites in targets:
        i = bisect_right(starts, addr) - 1
        if i < 0 or starts[i] != addr:
            out.append({"addr": hex(addr), "sites": sites, "unknown_range": True})
            continue
        end = end_of[addr]
        size = end - addr
        if size <= 0 or size > (1 << 20):
            out.append({"addr": hex(addr), "sites": sites, "size": size, "skipped": True})
            continue

        code = data[text_off + (addr - text_lo): text_off + (end - text_lo)]
        strings, imports, callees = [], [], []
        args = set()
        ninsn = 0
        first = []

        for ins in md.disasm(code, addr):
            ninsn += 1
            if ninsn <= 6:
                first.append(f"{ins.mnemonic} {ins.op_str}")
            for op in ins.operands:
                if op.type == X86_OP_MEM and op.mem.base == X86_REG_RIP:
                    tgt = ins.address + ins.size + op.mem.disp
                    if ins.mnemonic in ("call", "jmp"):
                        nm = iat.get(tgt)
                        if nm:
                            imports.append(nm)
                    else:
                        s = str_at(tgt)
                        if s and sum(ch.isalpha() for ch in s) >= 3:
                            strings.append(s)
            if ins.mnemonic == "lea":
                ops = ins.operands
                if len(ops) == 2 and ops[1].type == X86_OP_MEM and ops[1].mem.base == X86_REG_RIP:
                    s = str_at(ins.address + ins.size + ops[1].mem.disp)
                    if s and sum(ch.isalpha() for ch in s) >= 3:
                        strings.append(s)
            if ins.mnemonic == "call" and ins.operands and ins.operands[0].type == X86_OP_IMM:
                callees.append(ins.operands[0].imm)
            for r in ins.regs_access()[0]:
                rn = ins.reg_name(r)
                if rn in ARGREGS:
                    args.add(ARGREGS[rn])

        out.append({
            "addr": hex(addr),
            "sites": sites,
            "size": size,
            "insns": ninsn,
            "argregs": sorted(args),
            "strings": sorted(set(strings))[:8],
            "imports": sorted(set(imports))[:8],
            "n_callees": len(set(callees)),
            "first": first,
        })

    (build / "runner_profiles.json").write_text(json.dumps(out, indent=1))

    withstr = [p for p in out if p.get("strings")]
    withimp = [p for p in out if p.get("imports")]
    w = sys.stdout.write
    w("=" * 64 + "\n")
    w(f"  runner targets profiled     {len(out):>10,}\n")
    w(f"  with string evidence        {len(withstr):>10,}  <- directly matchable\n")
    w(f"  with import evidence        {len(withimp):>10,}\n")
    w(f"  leaf (no callees)           {sum(1 for p in out if p.get('n_callees')==0):>10,}\n")
    w("=" * 64 + "\n")
    w("  highest-traffic targets carrying strings:\n")
    for p in sorted(withstr, key=lambda p: -p["sites"])[:10]:
        w(f"    {p['addr']:<14} {p['sites']:>8,} sites  {str(p['strings'][:2])[:84]}\n")
    w("=" * 64 + "\n")


if __name__ == "__main__":
    main()
