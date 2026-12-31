#!/usr/bin/env python3
"""Recover indirect-call targets: .reloc DIR64 fixups that land on a known function start."""
import json
import struct
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path

import pefile


def main():
    exe, build = sys.argv[1], Path(sys.argv[2])
    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    starts = [s for s, _, _ in funcs]
    sset = set(starts)
    name_of = {s: n for s, _, n in funcs}
    end_of = {s: e for s, e, _ in funcs}

    pe = pefile.PE(exe, fast_load=False)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase

    secs = []
    for s in pe.sections:
        secs.append((base + s.VirtualAddress, s.SizeOfRawData, s.PointerToRawData,
                     s.Name.rstrip(b"\x00").decode(errors="replace")))

    def off_of(va):
        for v, sz, fo, _ in secs:
            if v <= va < v + sz:
                return fo + (va - v)
        return None

    def sec_of(va):
        for v, sz, _, nm in secs:
            if v <= va < v + sz:
                return nm
        return None

    text_lo = next(v for v, _, _, n in secs if n == ".text")
    text_hi = text_lo + next(sz for _, sz, _, n in secs if n == ".text")

    ptr_sites = []
    for b in getattr(pe, "DIRECTORY_ENTRY_BASERELOC", []):
        for r in b.entries:
            if r.type == 10:  # IMAGE_REL_BASED_DIR64
                va = base + r.rva
                fo = off_of(va)
                if fo is not None and fo + 8 <= len(data):
                    ptr_sites.append((va, struct.unpack_from("<Q", data, fo)[0]))

    into_text = [(sv, tv) for sv, tv in ptr_sites if text_lo <= tv < text_hi]
    on_start = [(sv, tv) for sv, tv in into_text if tv in sset]

    # interior targets: land inside a function but not at its entry
    interior = []
    for sv, tv in into_text:
        if tv in sset:
            continue
        i = bisect_right(starts, tv) - 1
        if i >= 0 and starts[i] <= tv < end_of[starts[i]]:
            interior.append((sv, tv, starts[i]))

    by_sec = Counter(sec_of(sv) or "?" for sv, _ in into_text)
    named = sum(1 for _, tv in on_start if name_of.get(tv))
    gml_t = sum(1 for _, tv in on_start if name_of.get(tv, "").startswith("gml_"))
    distinct = sorted({tv for _, tv in on_start})

    out = {
        "reloc_dir64_sites": len(ptr_sites),
        "pointers_into_text": len(into_text),
        "on_function_start": len(on_start),
        "distinct_targets": len(distinct),
        "named_targets": named,
        "gml_targets": gml_t,
        "interior_targets": len(interior),
        "by_source_section": dict(by_sec.most_common()),
    }
    (build / "indirect.json").write_text(json.dumps({
        "summary": out,
        "targets": [[hex(a), name_of.get(a, "")] for a in distinct],
    }, indent=1))

    w = sys.stdout.write
    w("=" * 60 + "\n")
    for k, v in out.items():
        if isinstance(v, dict):
            w(f"  {k}:\n")
            for kk, vv in v.items():
                w(f"      {kk:<16} {vv:>12,}\n")
        else:
            w(f"  {k:<26} {v:>14,}\n")
    w("=" * 60 + "\n")
    cov = 100 * len(on_start) / max(len(into_text), 1)
    w(f"  {cov:.1f}% of code pointers land exactly on a function entry\n")
    w("=" * 60 + "\n")


if __name__ == "__main__":
    main()
