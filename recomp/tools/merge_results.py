#!/usr/bin/env python3
"""Merge per-batch ID results, expand across same-shape aliases, report remaining stubs."""
import json
import sys
from pathlib import Path


def main():
    build = Path(sys.argv[1])
    batches = json.loads((build / "batches.json").read_text())
    cg = json.loads((build / "callgraph.json").read_text())
    sites = {int(a, 16): c for a, c in cg["runner_callees"]}
    total = sum(sites.values())

    # representative -> every address sharing its shape
    alias_of = {}
    for b in batches:
        for item in b:
            rep = int(item["rep"], 16)
            alias_of[rep] = [int(x, 16) for x in item["aliases"]]

    BOUND = {
        0x1402F7910: "FREE_RValue__Pre", 0x1402F7AB0: "RValue assign",
        0x1402F7890: "RValue copy-ctor", 0x1402F79F0: "free guard",
        0x14375D940: "GC root push", 0x14375D890: "GC root pop(N)",
        0x140307910: "RValue assign (dup)", 0x1402FA230: "vtable thunk +0x8",
        0x1437645A0: "REAL_RValue_Ex", 0x1402FA210: "REAL_RValue",
        0x14040A210: "REAL_RValue (dup)", 0x1437625C0: "BOOL_RValue",
        0x143763C70: "INT32_RValue", 0x143763DF0: "INT64_RValue",
    }

    resolved = {}
    unknown = []
    for f in sorted(build.glob("results_*.json")):
        try:
            rows = json.loads(f.read_text())
        except Exception as ex:                       # noqa: BLE001
            print(f"  ! {f.name}: {ex}")
            continue
        for r in rows:
            a = int(r["addr"], 16)
            conf = r.get("confidence", "unknown")
            if conf in ("high", "medium") and r.get("semantics"):
                resolved[a] = {"conf": conf, "sem": r["semantics"],
                               "bindable": r.get("bindable", False),
                               "src": f.name}
            else:
                unknown.append(a)

    # expand across aliases
    expanded = dict(resolved)
    for rep, info in resolved.items():
        for al in alias_of.get(rep, []):
            expanded.setdefault(al, dict(info, sem=info["sem"] + " [alias]"))

    covered = set(BOUND) | set(expanded)
    cov_sites = sum(sites.get(a, 0) for a in covered)
    high = {a for a, i in expanded.items() if i["conf"] == "high"}

    w = sys.stdout.write
    w("=" * 70 + "\n")
    w(f"  runner targets               {len(sites):>8,}\n")
    w(f"  already bound                {len(BOUND):>8,}\n")
    w(f"  newly resolved (reps)        {len(resolved):>8,}\n")
    w(f"  after alias expansion        {len(expanded):>8,}   (high conf: {len(high)})\n")
    w(f"  still unknown                {len(unknown):>8,}\n")
    w("-" * 70 + "\n")
    w(f"  TOTAL covered                {len(covered):>8,} / {len(sites):,}\n")
    w(f"  call sites                   {cov_sites:>8,} / {total:,}"
      f"  ({100*cov_sites/total:.1f}%)\n")
    w("=" * 70 + "\n")

    out = [{"addr": hex(a), "sites": sites.get(a, 0), **i}
           for a, i in sorted(expanded.items(), key=lambda kv: -sites.get(kv[0], 0))]
    (build / "binding_plan.json").write_text(json.dumps(out, indent=1))
    for r in out[:20]:
        w(f"  {r['addr']:<14}{r['sites']:>8,}  [{r['conf']:<6}] {r['sem'][:46]}\n")
    w("=" * 70 + "\n")
    remaining = [a for a in sites if a not in covered]
    remaining.sort(key=lambda a: -sites[a])
    w(f"  outstanding, top 10 by traffic:\n")
    for a in remaining[:10]:
        w(f"    {hex(a):<14}{sites[a]:>8,}\n")


if __name__ == "__main__":
    main()
