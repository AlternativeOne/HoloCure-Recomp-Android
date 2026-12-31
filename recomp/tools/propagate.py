#!/usr/bin/env python3
"""Name remaining runner functions by call-graph propagation from known anchors.

A Windows function is identified when its callee multiset matches exactly one ARM64 function's.
"""
import json
import re
import subprocess
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import X86_OP_IMM

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ndk import ndk_bin

NDK = ndk_bin()      # for llvm-cxxfilt
RELHDR = re.compile(r"^Relocation section '\.rela\.text\.(\S+)'")

# hand-bound primitives, see runner_bind.c
HAND = {
    0x1402f7910: "FREE_RValue__Pre(RValue*)",
    0x1402f7ab0: "RValue::operator=(RValue const&)",
    0x1402f7890: "RValue::RValue(RValue const&)",
    0x1402f79f0: "FREE_RValue_guard(RValue*)",
}


def arm_callgraph(members_dir: Path, cache: Path):
    if cache.exists():
        return json.loads(cache.read_text())
    graph = {}
    objs = sorted(members_dir.glob("*.o"))
    for i, o in enumerate(objs):
        out = subprocess.run(["readelf", "-r", "-W", str(o)],
                             capture_output=True, text=True).stdout
        cur = None
        for line in out.splitlines():
            m = RELHDR.match(line)
            if m:
                cur = m.group(1)
                graph.setdefault(cur, [])
                continue
            if cur and ("CALL26" in line or "JUMP26" in line):
                p = line.split()
                if len(p) >= 5:
                    graph[cur].append(p[4])
        if i and i % 200 == 0:
            sys.stderr.write(f"  arm ..{i}/{len(objs)}\n")
    cache.write_text(json.dumps(graph))
    return graph


def win_callgraph(exe, build):
    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    starts = [s for s, _, _ in funcs]
    end_of = {s: e for s, e, _ in funcs}

    cg = json.loads((build / "callgraph.json").read_text())
    runner = [int(a, 16) for a, _ in cg["runner_callees"]]

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    sec = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + sec.VirtualAddress, sec.PointerToRawData, sec.SizeOfRawData

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    out = {}
    for a in runner:
        i = bisect_right(starts, a) - 1
        if i < 0 or starts[i] != a:
            continue
        e = end_of[a]
        if not (0 < e - a <= (1 << 20)) or (a - tva) < 0 or (e - tva) > tsz:
            continue
        code = data[toff + (a - tva): toff + (e - tva)]
        callees, n = [], 0
        for ins in md.disasm(code, a):
            n += 1
            if ins.mnemonic == "call" and ins.operands and ins.operands[0].type == X86_OP_IMM:
                callees.append(ins.operands[0].imm)
        out[a] = {"callees": callees, "insns": n, "size": e - a}
    return out


def demangle_all(names):
    uniq = sorted(set(names))
    if not uniq:
        return {}
    p = subprocess.run([f"{NDK}/llvm-cxxfilt"], input="\n".join(uniq),
                       capture_output=True, text=True)
    return dict(zip(uniq, p.stdout.splitlines()))


def main():
    exe, build, members = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])

    arm = arm_callgraph(members, build / "arm_callgraph.json")
    sys.stderr.write(f"[prop] arm functions with call edges: {len(arm):,}\n")

    win = win_callgraph(exe, build)
    sys.stderr.write(f"[prop] windows runner functions: {len(win):,}\n")

    dm = demangle_all([k for k in arm] + [c for v in arm.values() for c in v])

    # seed anchors: string matches + hand-bound
    known = dict(HAND)
    smap = build / "symbol_map.json"
    if smap.exists():
        for r in json.loads(smap.read_text()):
            if len(r.get("resolved", [])) == 1:
                known.setdefault(int(r["addr"], 16), r["resolved"][0])
    sys.stderr.write(f"[prop] seed anchors: {len(known)}\n")

    # arm side keyed by demangled-callee multiset
    arm_sig = {}
    for fn, callees in arm.items():
        sig = Counter(dm.get(c, c) for c in callees)
        arm_sig[fn] = sig

    name_to_arm = defaultdict(list)
    for fn in arm:
        name_to_arm[dm.get(fn, fn)].append(fn)

    resolved = dict(known)
    rounds = 0
    while True:
        rounds += 1
        new = {}
        for a, info in win.items():
            if a in resolved:
                continue
            kn = [resolved[c] for c in info["callees"] if c in resolved]
            if len(kn) < 2:
                continue
            need = Counter(kn)
            cands = [fn for fn, sig in arm_sig.items()
                     if all(sig.get(k, 0) >= v for k, v in need.items())]
            # discriminate with total call count
            tight = [fn for fn in cands
                     if abs(sum(arm_sig[fn].values()) - len(info["callees"])) <= 2]
            pick = tight or cands
            if len(pick) == 1:
                new[a] = dm.get(pick[0], pick[0])
        if not new:
            break
        resolved.update(new)
        sys.stderr.write(f"[prop] round {rounds}: +{len(new)} (total {len(resolved)})\n")
        if rounds > 12:
            break

    cg = json.loads((build / "callgraph.json").read_text())
    sites = {int(a, 16): c for a, c in cg["runner_callees"]}
    tot = sum(sites.values())
    cov = sum(sites.get(a, 0) for a in resolved)

    out = [{"addr": hex(a), "sites": sites.get(a, 0), "name": n}
           for a, n in sorted(resolved.items(), key=lambda kv: -sites.get(kv[0], 0))]
    (build / "runner_names.json").write_text(json.dumps(out, indent=1))

    w = sys.stdout.write
    w("=" * 68 + "\n")
    w(f"  runner targets           {len(sites):>10,}\n")
    w(f"  named (seed + propagated){len(resolved):>10,}\n")
    w(f"  call-site coverage       {cov:>10,}  ({100*cov/max(tot,1):.1f}%)\n")
    w("=" * 68 + "\n")
    for r in out[:16]:
        w(f"  {r['addr']:<14} {r['sites']:>9,}  {r['name'][:62]}\n")
    w("=" * 68 + "\n")


if __name__ == "__main__":
    main()
