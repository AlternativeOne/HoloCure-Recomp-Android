#!/usr/bin/env python3
"""Find runner functions that are provably inert under the image's baked-in flag values.

Entry tests a global flag and jumps straight to the epilogue; bound no-ops assert the flag at boot.
"""
import json
import sys
from bisect import bisect_right
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_REG_RIP

TERM = {"ret", "jmp"}


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    starts = [s for s, _, _ in funcs]
    end_of = {s: e for s, e, _ in funcs}
    cg = json.loads((build / "callgraph.json").read_text())
    runner = [(int(a, 16), c) for a, c in cg["runner_callees"]]
    known = {int(r["addr"], 16)
             for r in json.loads((build / "runner_names.json").read_text())}

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    secs = [(base + s.VirtualAddress, s.SizeOfRawData, s.PointerToRawData)
            for s in pe.sections]
    text = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + text.VirtualAddress, text.PointerToRawData, text.SizeOfRawData

    def read(va, n):
        for v, sz, fo in secs:
            if v <= va < v + sz:
                return data[fo + (va - v): fo + (va - v) + n]
        return None

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    def body(a, e):
        if (a - tva) < 0 or (e - tva) > tsz or e <= a:
            return []
        return list(md.disasm(data[toff + (a - tva): toff + (e - tva)], a))

    def is_bare_return(addr, limit=12):
        """True if `addr` begins an epilogue that returns without side effects."""
        ins = body(addr, min(addr + 0x40, tva + tsz))
        n = 0
        for i in ins:
            n += 1
            if n > limit:
                return False
            m = i.mnemonic
            if m == "ret":
                return True
            if m in ("add", "sub") and i.operands and i.reg_name(i.operands[0].reg or 0) == "rsp":
                continue
            if m in ("pop", "nop", "int3", "leave"):
                continue
            if m == "mov" and i.operands and i.operands[1].type == X86_OP_MEM \
                    and i.operands[1].mem.base != X86_REG_RIP:
                continue           # restoring saved regs
            return False
        return False

    out = []
    for a, sites in runner:
        if a in known:
            continue
        i = bisect_right(starts, a) - 1
        e = end_of[a] if (i >= 0 and starts[i] == a) else a + 0x200
        ins = body(a, e)
        if not ins:
            continue

        flag_va = flag_val = None
        verdict = None
        for k, cur in enumerate(ins[:10]):
            if cur.mnemonic != "cmp":
                continue
            ops = cur.operands
            if len(ops) != 2 or ops[0].type != X86_OP_MEM:
                continue
            if ops[0].mem.base != X86_REG_RIP or ops[1].type != X86_OP_IMM:
                continue
            va = cur.address + cur.size + ops[0].mem.disp
            width = ops[0].size
            raw = read(va, width)
            if raw is None:
                continue
            val = int.from_bytes(raw, "little")
            # MSVC may schedule flag-neutral instructions between cmp and jcc
            NEUTRAL = {"mov", "lea", "push", "movzx", "movsx", "nop", "movsxd"}
            nxt = None
            for cand in ins[k + 1: k + 6]:
                if cand.mnemonic.startswith("j"):
                    nxt = cand
                    break
                if cand.mnemonic not in NEUTRAL:
                    break
            if not nxt or not nxt.operands or nxt.operands[0].type != X86_OP_IMM:
                continue
            tgt = nxt.operands[0].imm
            taken = ((nxt.mnemonic in ("je", "jz") and val == ops[1].imm) or
                     (nxt.mnemonic in ("jne", "jnz") and val != ops[1].imm))
            if taken and is_bare_return(tgt):
                flag_va, flag_val, verdict = va, val, "inert"
                break
        if verdict:
            out.append({"addr": hex(a), "sites": sites,
                        "flag": hex(flag_va), "flag_value": flag_val,
                        "width": 1})

    out.sort(key=lambda r: -r["sites"])
    (build / "noop_runners.json").write_text(json.dumps(out, indent=1))

    w = sys.stdout.write
    w("=" * 66 + "\n")
    w(f"  unnamed runner fns provably inert  {len(out):>8,}\n")
    w(f"  call sites they cover              {sum(r['sites'] for r in out):>8,}\n")
    w("=" * 66 + "\n")
    for r in out[:14]:
        w(f"  {r['addr']:<14}{r['sites']:>9,} sites   flag {r['flag']} = {r['flag_value']}\n")
    w("=" * 66 + "\n")


if __name__ == "__main__":
    main()
