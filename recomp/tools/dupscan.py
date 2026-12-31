#!/usr/bin/env python3
"""Find runner functions that are duplicate out-of-line copies of an identified one.

MSVC emits per-TU copies of FORCEINLINE RValue primitives; they match once addresses are normalised.
"""
import json
import sys
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_OP_REG, X86_REG_RIP

# identified by hand; see runner_bind.c
BOUND = {
    0x1402f7910: "FREE_RValue__Pre(RValue*)",
    0x1402f7ab0: "RValue assign",
    0x1402f7890: "RValue copy-construct",
    0x1402f79f0: "FREE_RValue guard",
    0x14375d940: "GC root push",
    0x14375d890: "GC root pop(N)",
}


def normalise(ins_list, lo, hi):
    """Opcode/operand shape with absolute addresses abstracted away."""
    out = []
    for ins in ins_list:
        parts = [ins.mnemonic]
        for op in ins.operands:
            if op.type == X86_OP_REG:
                parts.append("r:" + ins.reg_name(op.reg))
            elif op.type == X86_OP_IMM:
                v = op.imm
                # branches are PC-relative: compare as displacements
                if ins.mnemonic.startswith("j"):
                    parts.append(f"i:+{v - ins.address}")
                elif ins.mnemonic == "call":
                    parts.append("i:call" if not (lo <= v < hi)
                                 else f"i:+{v - ins.address}")
                elif lo <= v < hi:
                    parts.append(f"i:+{v - ins.address}")
                else:
                    parts.append(f"i:{v}")
            elif op.type == X86_OP_MEM:
                m = op.mem
                b = ins.reg_name(m.base) if m.base else "-"
                x = ins.reg_name(m.index) if m.index else "-"
                if m.base == X86_REG_RIP:
                    parts.append(f"m:rip*{op.size}")
                else:
                    parts.append(f"m:{b}+{x}*{m.scale}+{m.disp}*{op.size}")
        out.append("|".join(parts))
    return "\n".join(out)


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    starts = [s for s, _, _ in funcs]
    end_of = {s: e for s, e, _ in funcs}
    cg = json.loads((build / "callgraph.json").read_text())
    runner = [(int(a, 16), c) for a, c in cg["runner_callees"]]

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    sec = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + sec.VirtualAddress, sec.PointerToRawData, sec.SizeOfRawData

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    def shape(a):
        i = bisect_right(starts, a) - 1
        e = end_of[a] if (i >= 0 and starts[i] == a) else a + 0x100
        if (a - tva) < 0 or (e - tva) > tsz or e <= a:
            return None, 0
        ins = []
        for c in md.disasm(data[toff + (a - tva): toff + (e - tva)], a):
            ins.append(c)
            if c.mnemonic == "ret":
                break
            if c.mnemonic == "jmp" and (i < 0 or starts[i] != a):
                break
        if not ins:
            return None, 0
        return normalise(ins, a, e), len(ins)

    groups = defaultdict(list)
    sizes = {}
    for a, sites in runner:
        s, n = shape(a)
        if s and n >= 3:
            groups[s].append((a, sites))
            sizes[a] = n

    ref = {}
    for a, nm in BOUND.items():
        s, _ = shape(a)
        if s:
            ref[s] = (nm, a)

    found = []
    for s, members in groups.items():
        if s not in ref:
            continue
        nm, anchor = ref[s]
        for a, sites in members:
            if a != anchor:
                found.append({"addr": hex(a), "alias_of": hex(anchor),
                              "name": nm, "sites": sites, "insns": sizes[a]})

    # also report unidentified clusters: several runner fns sharing one shape
    clusters = [(s, m) for s, m in groups.items()
                if len(m) > 1 and s not in ref]
    clusters.sort(key=lambda t: -sum(c for _, c in t[1]))

    found.sort(key=lambda r: -r["sites"])
    (build / "runner_aliases.json").write_text(json.dumps(found, indent=1))

    w = sys.stdout.write
    w("=" * 70 + "\n")
    w(f"  runner fns shaped            {len(sizes):>8,}\n")
    w(f"  aliases of bound functions   {len(found):>8,}\n")
    w(f"  extra sites recovered        {sum(r['sites'] for r in found):>8,}\n")
    w("=" * 70 + "\n")
    for r in found[:14]:
        w(f"  {r['addr']:<14}{r['sites']:>9,}  = {r['name']}\n")
    w("-" * 70 + "\n")
    w("  unidentified duplicate clusters (one ID would cover all):\n")
    for s, m in clusters[:8]:
        tot = sum(c for _, c in m)
        addrs = " ".join(hex(a) for a, _ in m[:4])
        w(f"    {len(m)} fns, {tot:>8,} sites   {addrs}\n")
    w("=" * 70 + "\n")


if __name__ == "__main__":
    main()
