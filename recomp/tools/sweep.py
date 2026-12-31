#!/usr/bin/env python3
"""Lift every gml_* function (no C output) and report unsupported opcodes by frequency."""
import json
import sys
from collections import Counter
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs

sys.path.insert(0, str(Path(__file__).parent))
from lift import Lifter  # noqa: E402


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 0

    inv = json.loads((build / "inventory.json").read_text())
    gml = [(s, e, n) for s, e, n in inv["functions"] if n.startswith("gml_")]
    if limit:
        gml = gml[:limit]

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    sec = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + sec.VirtualAddress, sec.PointerToRawData, sec.SizeOfRawData

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    bad = Counter()
    bad_fns = 0
    clean_fns = 0
    total_ins = 0
    bad_ins = 0
    skipped = 0

    MAX_FN = 1 << 21   # skip pathological outliers (one gml fn is ~15 MB)
    oversize = 0

    for i, (s, e, n) in enumerate(gml):
        if e - s <= 0 or (s - tva) < 0 or (e - tva) > tsz:
            skipped += 1
            continue
        if e - s > MAX_FN:
            oversize += 1
            continue
        code = data[toff + (s - tva): toff + (e - tva)]
        lf = Lifter(md, s, e, n, lambda a: False, lambda a: f"sub_{a:x}")
        try:
            insns = lf.lift(code)
        except Exception as ex:                      # noqa: BLE001
            bad[f"<lifter-error: {type(ex).__name__}>"] += 1
            bad_fns += 1
            continue
        total_ins += len(insns)
        if lf.unsupported:
            bad_fns += 1
            bad_ins += len(lf.unsupported)
            for _, txt, _why in lf.unsupported:
                bad[txt.split()[0]] += 1
        else:
            clean_fns += 1

        if i and i % 2500 == 0:
            sys.stderr.write(f"  ..{i:,}/{len(gml):,}\n")

    tot_fns = clean_fns + bad_fns
    w = sys.stdout.write
    w("=" * 60 + "\n")
    w(f"  functions attempted     {tot_fns:>14,}\n")
    w(f"  fully lifted            {clean_fns:>14,}  ({100*clean_fns/max(tot_fns,1):.1f}%)\n")
    w(f"  with gaps               {bad_fns:>14,}\n")
    w(f"  skipped (range)         {skipped:>14,}\n"); w(f"  skipped (oversize)      {oversize:>14,}\n")
    w(f"  instructions            {total_ins:>14,}\n")
    w(f"  unsupported insns       {bad_ins:>14,}  ({100*bad_ins/max(total_ins,1):.3f}%)\n")
    w("-" * 60 + "\n")
    w("  missing opcodes by frequency:\n")
    for m, c in bad.most_common(30):
        w(f"    {m:<16} {c:>10,}\n")
    w("=" * 60 + "\n")

    (build / "sweep.json").write_text(json.dumps({
        "functions": tot_fns, "clean": clean_fns, "gaps": bad_fns,
        "instructions": total_ins, "unsupported": bad_ins,
        "missing": bad.most_common(),
    }, indent=1))


if __name__ == "__main__":
    main()
