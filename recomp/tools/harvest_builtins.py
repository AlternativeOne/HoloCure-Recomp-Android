#!/usr/bin/env python3
"""Reconstruct the Windows built-in function table (name, fn, argc) by index.

Index = Function_Add registration order (depth-first over the init call tree, not address order).
"""
import json
import re
import struct
import sys
from bisect import bisect_right
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_REG_RIP

ADD = 0x14388D060          # Function_Add(name /*rcx*/, fn /*rdx*/, argc /*r8d*/, flag /*r9d*/)


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    secs = [(base + s.VirtualAddress, s.SizeOfRawData, s.PointerToRawData)
            for s in pe.sections]
    text = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + text.VirtualAddress, text.PointerToRawData, text.SizeOfRawData
    blob = data[toff:toff + tsz]

    inv = json.loads((build / "inventory.json").read_text())
    starts = [s for s, _, _ in inv["functions"]]
    end_of = {s: e for s, e, _ in inv["functions"]}

    strre = re.compile(rb"[\x20-\x7e]{1,160}")

    def str_at(va):
        for v, sz, fo in secs:
            if v <= va < v + sz:
                m = strre.match(data, fo + (va - v))
                return m.group().decode(errors="replace") if m else None
        return None

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    def owner(va):
        i = bisect_right(starts, va) - 1
        return starts[i] if i >= 0 and starts[i] <= va < end_of[starts[i]] else None

    # which functions contain at least one Function_Add call
    registrars = set()
    for i in range(len(blob) - 5):
        if blob[i] != 0xE8:
            continue
        d = struct.unpack_from("<i", blob, i + 1)[0]
        if tva + i + 5 + d == ADD:
            o = owner(tva + i)
            if o:
                registrars.add(o)

    cache = {}

    def scan(fn):
        """Ordered events in `fn`: ('add', name, ptr, argc) or ('call', target)."""
        if fn in cache:
            return cache[fn]
        out = []
        e = end_of.get(fn)
        if not e or (fn - tva) < 0 or (e - tva) > tsz:
            cache[fn] = out
            return out
        regs = {}
        for ins in md.disasm(blob[fn - tva: e - tva], fn):
            m, ops = ins.mnemonic, ins.operands
            if m == "lea" and len(ops) == 2 and ops[1].type == X86_OP_MEM \
                    and ops[1].mem.base == X86_REG_RIP:
                regs[ins.reg_name(ops[0].reg)] = ins.address + ins.size + ops[1].mem.disp
            elif m == "lea" and len(ops) == 2 and ops[1].type == X86_OP_MEM:
                # lea r8d,[r9+N] -- the arity idiom
                regs[ins.reg_name(ops[0].reg)] = ("imm", ops[1].mem.disp)
            elif m == "xor" and len(ops) == 2 and ops[0].type == ops[1].type == 1 \
                    and ops[0].reg == ops[1].reg:
                regs[ins.reg_name(ops[0].reg)] = ("imm", 0)
            elif m == "mov" and len(ops) == 2 and ops[1].type == X86_OP_IMM:
                regs[ins.reg_name(ops[0].reg)] = ("imm", ops[1].imm)
            elif m == "call" and ops and ops[0].type == X86_OP_IMM:
                tgt = ops[0].imm
                if tgt == ADD:
                    nm = regs.get("rcx")
                    fp = regs.get("rdx")
                    ac = regs.get("r8d") or regs.get("r8")
                    name = str_at(nm) if isinstance(nm, int) else None
                    argc = ac[1] if isinstance(ac, tuple) else None
                    out.append(("add", name, fp if isinstance(fp, int) else None, argc))
                else:
                    out.append(("call", tgt))
                regs.clear()
        cache[fn] = out
        return out

    # depth-first replay of the registration order
    table, seen = [], set()

    def walk(fn, depth=0):
        if fn in seen or depth > 24:
            return
        seen.add(fn)
        for ev in scan(fn):
            if ev[0] == "add":
                table.append({"index": len(table), "name": ev[1],
                              "fn": hex(ev[2]) if ev[2] else None, "argc": ev[3]})
            elif ev[1] in registrars or ev[1] in cache:
                walk(ev[1], depth + 1)
            elif owner(ev[1]) and ev[1] in end_of:
                walk(ev[1], depth + 1)

    roots = sorted(registrars, key=lambda f: -(end_of[f] - f))
    for r in roots:
        walk(r)

    named = [t for t in table if t["name"]]
    (build / "builtins.json").write_text(json.dumps(table, indent=1))

    w = sys.stdout.write
    w("=" * 60 + "\n")
    w(f"  registrar functions     {len(registrars):>8,}\n")
    w(f"  entries recovered       {len(table):>8,}\n")
    w(f"  with a name             {len(named):>8,}\n")
    w(f"  with a fn pointer       {sum(1 for t in table if t['fn']):>8,}\n")
    w("=" * 60 + "\n")
    for t in named[:12]:
        w(f"  [{t['index']:>4}] {str(t['name'])[:40]:<40} argc={t['argc']}\n")
    w("=" * 60 + "\n")


if __name__ == "__main__":
    main()
