#!/usr/bin/env python3
"""Batch-resolve runner functions from transitive string evidence (collected a few call hops deep).

Signals, strongest first: .cpp source paths (-> one libyoyo.a member), unique diagnostic
strings, then duplicate-shape clusters (resolving one member resolves all).
"""
import json
import re
import subprocess
import sys
from bisect import bisect_right
from collections import defaultdict, deque
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_REG_RIP

sys.path.insert(0, str(Path(__file__).parent))
from dupscan import normalise  # noqa: E402
from ndk import ndk_bin  # noqa: E402

SRC_RE = re.compile(r"[A-Za-z0-9_]+\.(?:cpp|h|c)$", re.I)
PRINTF = re.compile(r"%[-+ #0-9.]*[sdifxXuclp]")


def main():
    exe, build, members = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    starts = [s for s, _, _ in funcs]
    end_of = {s: e for s, e, _ in funcs}
    cg = json.loads((build / "callgraph.json").read_text())
    runner = [(int(a, 16), c) for a, c in cg["runner_callees"]]
    sites = dict(runner)

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    secs = [(base + s.VirtualAddress, s.SizeOfRawData, s.PointerToRawData)
            for s in pe.sections]
    text = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + text.VirtualAddress, text.PointerToRawData, text.SizeOfRawData

    strre = re.compile(rb"[\x20-\x7e]{4,220}")

    def str_at(va):
        for v, sz, fo in secs:
            if v <= va < v + sz:
                m = strre.match(data, fo + (va - v))
                return m.group().decode(errors="replace") if m else None
        return None

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True
    cache = {}

    def scan(a):
        """-> (strings, direct callees) for the function at a."""
        if a in cache:
            return cache[a]
        i = bisect_right(starts, a) - 1
        e = end_of[a] if (i >= 0 and starts[i] == a) else a + 0x300
        if (a - tva) < 0 or (e - tva) > tsz or e <= a:
            cache[a] = ([], [])
            return cache[a]
        ss, cc = [], []
        for ins in md.disasm(data[toff + (a - tva): toff + (e - tva)], a):
            for op in ins.operands:
                if op.type == X86_OP_MEM and op.mem.base == X86_REG_RIP:
                    t = str_at(ins.address + ins.size + op.mem.disp)
                    if t and sum(ch.isalpha() for ch in t) >= 4:
                        ss.append(t)
            if ins.mnemonic == "call" and ins.operands and ins.operands[0].type == X86_OP_IMM:
                cc.append(ins.operands[0].imm)
        cache[a] = (ss, cc)
        return cache[a]

    # transitive string collection, bounded depth
    def evidence(a, depth=2):
        seen, out = set(), []
        q = deque([(a, 0)])
        while q:
            n, d = q.popleft()
            if n in seen or d > depth:
                continue
            seen.add(n)
            ss, cc = scan(n)
            for s in ss:
                out.append((s, d))
            if d < depth:
                for c in cc[:24]:
                    q.append((c, d + 1))
        return out

    # ---- ARM64 side: member -> symbols, and literal -> member
    member_syms = {}
    member_blob = {}
    for o in sorted(members.glob("*.o")):
        member_blob[o.name] = o.read_bytes()
        p = subprocess.run(["nm", "--defined-only", str(o)],
                           capture_output=True, text=True).stdout
        syms = [l.split()[2] for l in p.splitlines()
                if len(l.split()) >= 3 and l.split()[1] in ("T", "t")
                and not l.split()[2].startswith("$")]
        member_syms[o.name] = syms

    def member_for_src(src):
        stem = src.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        stem = stem.rsplit(".", 1)[0]
        cand = f"{stem}.o"
        return cand if cand in member_syms else None

    NDK = ndk_bin()

    results = []
    for a, n in runner:
        ev = evidence(a)
        srcs = [s for s, d in ev if d == 0 and SRC_RE.search(s.replace("\\", "/"))]
        diags = [s for s, d in ev
                 if d == 0 and not SRC_RE.search(s.replace("\\", "/"))
                 and (PRINTF.search(s) or len(s.split()) >= 3)]
        mem = None
        for s in srcs:
            mem = member_for_src(s)
            if mem:
                break
        hit = None
        if mem and diags:
            blob = member_blob[mem]
            for d in diags:
                if d.encode(errors="replace") in blob:
                    hit = d
                    break
        results.append({"addr": hex(a), "sites": n, "member": mem,
                        "n_src": len(srcs), "n_diag": len(diags),
                        "diag_in_member": hit,
                        "diag": diags[:2]})

    with_mem = [r for r in results if r["member"]]
    with_hit = [r for r in results if r["diag_in_member"]]
    (build / "resolve_all.json").write_text(json.dumps(results, indent=1))

    w = sys.stdout.write
    tot = sum(sites.values())
    w("=" * 72 + "\n")
    w(f"  runner targets                  {len(results):>8,}\n")
    w(f"  with source-file attribution    {len(with_mem):>8,}"
      f"   ({100*sum(r['sites'] for r in with_mem)/tot:.1f}% of sites)\n")
    w(f"  with diagnostic confirmed in it {len(with_hit):>8,}"
      f"   ({100*sum(r['sites'] for r in with_hit)/tot:.1f}% of sites)\n")
    w("=" * 72 + "\n")
    for r in sorted(with_mem, key=lambda r: -r["sites"])[:18]:
        mark = "*" if r["diag_in_member"] else " "
        w(f" {mark}{r['addr']:<14}{r['sites']:>9,}  {r['member']}\n")
    w("=" * 72 + "\n")


if __name__ == "__main__":
    main()
