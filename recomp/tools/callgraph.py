#!/usr/bin/env python3
"""Measure the runner-API surface of YYC game code: distinct non-gml_* callees of gml_* functions."""
import json
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_OP_REG


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    text = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + text.VirtualAddress, text.PointerToRawData, text.SizeOfRawData
    blob = data[toff:toff + tsz]

    starts = [s for s, _, _ in funcs]
    name_of = {s: n for s, _, n in funcs}
    end_of = {s: e for s, e, _ in funcs}

    def owner(va):
        i = bisect_right(starts, va) - 1
        if i >= 0 and starts[i] <= va < end_of[starts[i]]:
            return starts[i]
        return None

    gml = [(s, e) for s, e, n in funcs if n.startswith("gml_")]
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    runner_callees = Counter()
    gml_calls = 0
    indirect_mem = 0
    indirect_reg = 0
    direct = 0
    insns = 0
    tail_jumps = Counter()

    for s, e in gml:
        off = s - tva
        if off < 0 or off + (e - s) > len(blob):
            continue
        for ins in md.disasm(blob[off:off + (e - s)], s):
            insns += 1
            m = ins.mnemonic
            if m != "call" and not (m == "jmp" and ins.operands and ins.operands[0].type == X86_OP_IMM):
                continue
            ops = ins.operands
            if not ops:
                continue
            op = ops[0]
            if op.type == X86_OP_IMM:
                tgt = op.imm
                o = owner(tgt)
                if m == "call":
                    direct += 1
                    if o is None:
                        runner_callees[tgt] += 1
                    elif name_of.get(o, "").startswith("gml_"):
                        gml_calls += 1
                    else:
                        runner_callees[o] += 1
                else:  # tail jump
                    if o is not None and not name_of.get(o, "").startswith("gml_"):
                        tail_jumps[o] += 1
            elif m == "call":
                if op.type == X86_OP_MEM:
                    indirect_mem += 1
                elif op.type == X86_OP_REG:
                    indirect_reg += 1

    merged = Counter(runner_callees)
    merged.update(tail_jumps)

    out = {
        "gml_functions_scanned": len(gml),
        "instructions": insns,
        "direct_calls": direct,
        "gml_to_gml_calls": gml_calls,
        "gml_to_runner_call_sites": sum(runner_callees.values()),
        "distinct_runner_callees": len(merged),
        "indirect_calls_mem": indirect_mem,
        "indirect_calls_reg": indirect_reg,
        "tail_jump_sites": sum(tail_jumps.values()),
    }
    (build / "callgraph.json").write_text(json.dumps({
        "summary": out,
        "runner_callees": [[hex(a), c] for a, c in merged.most_common()],
    }, indent=1))

    w = sys.stdout.write
    w("=" * 60 + "\n")
    for k, v in out.items():
        w(f"  {k:<28} {v:>14,}\n")
    w("-" * 60 + "\n")
    tot = sum(merged.values()) or 1
    run = 0
    for i, (a, c) in enumerate(merged.most_common(15), 1):
        run += c
        w(f"   {i:>2}. {hex(a):<14} {c:>9,} sites  ({100*run/tot:5.1f}% cum)\n")
    w("=" * 60 + "\n")
    top = merged.most_common()
    for cut in (100, 250, 500, 1000):
        if len(top) >= cut:
            w(f"  top {cut:>4} callees cover {100*sum(c for _, c in top[:cut])/tot:5.1f}% of runner call sites\n")
    w("=" * 60 + "\n")


if __name__ == "__main__":
    main()
