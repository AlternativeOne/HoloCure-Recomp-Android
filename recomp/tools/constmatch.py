#!/usr/bin/env python3
"""Identify runner functions by IDF-weighted constants (immediates/offsets survive x86 -> ARM64)."""
import json
import math
import re
import subprocess
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM, X86_OP_MEM, X86_REG_RIP

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ndk import ndk_bin  # noqa: E402

NDK = ndk_bin()

# constants too common to carry information
BORING = {0, 1, 2, 3, 4, 8, 12, 16, 24, 32, 48, 64, -1, -8, -16}


def keep(v):
    return v not in BORING and -(1 << 31) < v < (1 << 31) and abs(v) > 4


def win_signatures(exe, build):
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

    sigs = {}
    for a, sites in runner:
        i = bisect_right(starts, a) - 1
        if i >= 0 and starts[i] == a:
            e = end_of[a]
        else:
            e = a + 0x200          # no .pdata: take a bounded window
        if (a - tva) < 0 or (e - tva) > tsz or e <= a:
            continue
        code = data[toff + (a - tva): toff + (e - tva)]
        cs, n = Counter(), 0
        for ins in md.disasm(code, a):
            n += 1
            if ins.mnemonic in ("ret", "jmp") and n > 4 and (i < 0 or starts[i] != a):
                break
            for op in ins.operands:
                if op.type == X86_OP_IMM and keep(op.imm):
                    cs[op.imm] += 1
                elif op.type == X86_OP_MEM and op.mem.base != X86_REG_RIP:
                    if keep(op.mem.disp):
                        cs[op.mem.disp] += 1
        if cs:
            sigs[a] = {"sites": sites, "insns": n, "consts": cs}
    return sigs


IMM_RE = re.compile(r"#(-?(?:0x[0-9a-fA-F]+|\d+))")


def arm_signatures(members_dir: Path, cache: Path):
    if cache.exists():
        raw = json.loads(cache.read_text())
        return {k: Counter({int(a): b for a, b in v.items()}) for k, v in raw.items()}
    objs = sorted(members_dir.glob("*.o"))
    out = {}
    for i, o in enumerate(objs):
        d = subprocess.run([f"{NDK}/llvm-objdump", "-d", str(o)],
                           capture_output=True, text=True).stdout
        cur, cs = None, Counter()
        for line in d.splitlines():
            if line.endswith(">:") and "<" in line:
                if cur and cs:
                    out[cur] = cs
                cur, cs = line[line.rfind("<") + 1:-2], Counter()
                continue
            if not cur:
                continue
            for m in IMM_RE.finditer(line):
                try:
                    v = int(m.group(1), 0)
                except ValueError:
                    continue
                if keep(v):
                    cs[v] += 1
        if cur and cs:
            out[cur] = cs
        if i and i % 200 == 0:
            sys.stderr.write(f"  arm ..{i}/{len(objs)}\n")
    cache.write_text(json.dumps({k: {str(a): b for a, b in v.items()}
                                 for k, v in out.items()}))
    return out


def main():
    exe, build, members = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

    win = win_signatures(exe, build)
    sys.stderr.write(f"[cm] windows runner sigs: {len(win):,}\n")
    arm = arm_signatures(members, build / "arm_consts.json")
    sys.stderr.write(f"[cm] arm function sigs  : {len(arm):,}\n")

    df = Counter()
    for cs in arm.values():
        for c in cs:
            df[c] += 1
    N = max(len(arm), 1)
    idf = {c: math.log(N / (1 + n)) for c, n in df.items()}

    index = defaultdict(list)
    for fn, cs in arm.items():
        for c in cs:
            index[c].append(fn)

    known = {int(r["addr"], 16) for r in json.loads((build / "runner_names.json").read_text())}

    results = []
    for a, info in sorted(win.items(), key=lambda kv: -kv[1]["sites"]):
        if a in known:
            continue
        cs = info["consts"]
        rare = [c for c in cs if idf.get(c, 0) > 3.0]
        if len(rare) < 2:
            continue
        score = Counter()
        for c in rare:
            for fn in index.get(c, ()):
                score[fn] += idf[c]
        if not score:
            continue
        top = score.most_common(3)
        best, bs = top[0]
        second = top[1][1] if len(top) > 1 else 0.0
        margin = bs / second if second else float("inf")
        results.append({"addr": hex(a), "sites": info["sites"],
                        "rare_consts": len(rare), "score": round(bs, 1),
                        "margin": round(margin, 2) if margin != float("inf") else None,
                        "best": best,
                        "runners_up": [t[0] for t in top[1:]]})

    names = sorted({r["best"] for r in results} |
                   {n for r in results for n in r["runners_up"]})
    p = subprocess.run([f"{NDK}/llvm-cxxfilt"], input="\n".join(names),
                       capture_output=True, text=True)
    dm = dict(zip(names, p.stdout.splitlines()))
    for r in results:
        r["best"] = dm.get(r["best"], r["best"])

    (build / "const_matches.json").write_text(json.dumps(results, indent=1))

    confident = [r for r in results if r["margin"] is None or r["margin"] >= 1.5]
    w = sys.stdout.write
    w("=" * 74 + "\n")
    w(f"  unnamed runner fns scored   {len(results):>8,}\n")
    w(f"  confident (margin >= 1.5x)  {len(confident):>8,}\n")
    w(f"  sites covered by confident  {sum(r['sites'] for r in confident):>8,}\n")
    w("=" * 74 + "\n")
    for r in confident[:16]:
        m = f"{r['margin']}x" if r["margin"] else "uniq"
        w(f"  {r['addr']:<13}{r['sites']:>8,}  {m:>6}  {r['best'][:46]}\n")
    w("=" * 74 + "\n")


if __name__ == "__main__":
    main()
