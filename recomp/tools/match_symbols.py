#!/usr/bin/env python3
"""Match Windows runner functions to named ARM64 symbols via shared string literals.

libyoyo.a has -ffunction-sections: .rela.text.<mangled> addends are offsets into .rodata.str1.1.
"""
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ndk import ndk_bin  # noqa: E402

NDK = ndk_bin()
SEC_RE = re.compile(r'\s*\[\s*\d+\]\s+(\S+)\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)')
RELHDR_RE = re.compile(r"^Relocation section '([^']+)'")
STR_RE = re.compile(rb"[\x20-\x7e]{4,200}")


def demangle(names):
    if not names:
        return {}
    p = subprocess.run([f"{NDK}/llvm-cxxfilt"], input="\n".join(names),
                       capture_output=True, text=True)
    return dict(zip(names, p.stdout.splitlines()))


def member_index(path):
    """-> {literal: set(mangled_fn)} for one object file."""
    raw = path.read_bytes()
    secs = subprocess.run(["readelf", "-S", "-W", str(path)],
                          capture_output=True, text=True).stdout
    strsec = None
    for line in secs.splitlines():
        m = SEC_RE.match(line)
        if m and m.group(1) == ".rodata.str1.1":
            strsec = (int(m.group(4), 16), int(m.group(5), 16))
            break
    if not strsec:
        return {}
    soff, ssize = strsec
    blob = raw[soff:soff + ssize]

    # literal offset -> text
    lits = {}
    for m in STR_RE.finditer(blob):
        if sum(ch.isalpha() for ch in m.group().decode(errors="replace")) >= 3:
            lits[m.start()] = m.group().decode(errors="replace")

    rels = subprocess.run(["readelf", "-r", "-W", str(path)],
                          capture_output=True, text=True).stdout
    cur = None
    out = defaultdict(set)
    for line in rels.splitlines():
        h = RELHDR_RE.match(line)
        if h:
            cur = h.group(1)
            continue
        if not cur or ".rodata.str1.1" not in line:
            continue
        if not cur.startswith(".rela.text."):
            continue
        fn = cur[len(".rela.text."):]
        parts = line.rsplit("+", 1)
        if len(parts) != 2:
            continue
        try:
            add = int(parts[1].strip(), 16)   # readelf prints addends in hex
        except ValueError:
            continue
        if add in lits:
            out[lits[add]].add(fn)
    return out


def main():
    build = Path(sys.argv[1])
    members_dir = Path(sys.argv[2])

    profiles = json.loads((build / "runner_profiles.json").read_text())
    want = {}
    for p in profiles:
        for s in p.get("strings", []):
            if "GameMaker" in s and "\\" in s:      # build-path asserts: not distinctive
                continue
            want.setdefault(s, []).append(p)
    if not want:
        print("no string fingerprints in profiles"); return

    # only inspect members that actually contain one of our literals
    objs = sorted(members_dir.glob("*.o"))
    cand = []
    for o in objs:
        raw = o.read_bytes()
        if any(s.encode(errors="replace") in raw for s in want):
            cand.append(o)
    sys.stderr.write(f"[match] {len(cand)} / {len(objs)} members hold a fingerprint\n")

    index = defaultdict(set)
    for i, o in enumerate(cand):
        for lit, fns in member_index(o).items():
            index[lit] |= {(o.name, f) for f in fns}
        if i and i % 25 == 0:
            sys.stderr.write(f"  ..{i}/{len(cand)}\n")

    all_mangled = sorted({f for v in index.values() for _, f in v})
    dm = demangle(all_mangled)

    results = []
    for s, profs in want.items():
        hit = index.get(s, set())
        for p in profs:
            results.append({
                "addr": p["addr"], "sites": p["sites"], "fingerprint": s,
                "candidates": sorted({dm.get(f, f) for _, f in hit}),
                "members": sorted({m for m, _ in hit}),
            })

    byaddr = {}
    for r in results:
        e = byaddr.setdefault(r["addr"], {"addr": r["addr"], "sites": r["sites"],
                                          "cands": None, "fps": []})
        e["fps"].append(r["fingerprint"])
        s = set(r["candidates"])
        e["cands"] = s if e["cands"] is None else (e["cands"] & s or e["cands"])
    final = []
    for e in byaddr.values():
        final.append({"addr": e["addr"], "sites": e["sites"],
                      "resolved": sorted(e["cands"] or []),
                      "fingerprints": e["fps"][:3]})
    final.sort(key=lambda r: -r["sites"])

    (build / "symbol_map.json").write_text(json.dumps(final, indent=1))

    uniq = [r for r in final if len(r["resolved"]) == 1]
    amb = [r for r in final if len(r["resolved"]) > 1]
    none_ = [r for r in final if not r["resolved"]]
    cov = sum(r["sites"] for r in uniq)
    tot = sum(p["sites"] for p in profiles if p.get("sites"))

    w = sys.stdout.write
    w("=" * 70 + "\n")
    w(f"  addresses with fingerprints  {len(final):>8,}\n")
    w(f"  uniquely resolved            {len(uniq):>8,}\n")
    w(f"  ambiguous                    {len(amb):>8,}\n")
    w(f"  unresolved                   {len(none_):>8,}\n")
    w(f"  call sites covered           {cov:>8,}  ({100*cov/max(tot,1):.1f}% of runner traffic)\n")
    w("=" * 70 + "\n")
    for r in uniq[:18]:
        w(f"  {r['addr']:<14} {r['sites']:>8,}  {r['resolved'][0][:72]}\n")
    w("=" * 70 + "\n")


if __name__ == "__main__":
    main()
