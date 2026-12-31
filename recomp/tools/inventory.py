#!/usr/bin/env python3
"""Static inventory of a YYC-built GameMaker PE: functions, names, OS import surface.

Outputs build/inventory.json describing what a recompilation would have to cover.
"""
import json
import re
import struct
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path

import pefile


def load(path):
    pe = pefile.PE(path, fast_load=False)
    data = Path(path).read_bytes()
    return pe, data


def sections(pe):
    out = []
    for s in pe.sections:
        out.append({
            "name": s.Name.rstrip(b"\x00").decode(errors="replace"),
            "file_off": s.PointerToRawData,
            "raw_size": s.SizeOfRawData,
            "va": pe.OPTIONAL_HEADER.ImageBase + s.VirtualAddress,
            "vsize": s.Misc_VirtualSize,
        })
    return out


def make_va2off(secs):
    spans = [(s["va"], s["va"] + s["raw_size"], s["file_off"]) for s in secs if s["raw_size"]]
    spans.sort()
    lo = [a for a, _, _ in spans]

    def va2off(va):
        i = bisect_right(lo, va) - 1
        if i < 0:
            return None
        a, b, fo = spans[i]
        return fo + (va - a) if a <= va < b else None

    return va2off


def pdata_functions(pe, data, secs):
    """RUNTIME_FUNCTION table -> function ranges (the x64 unwind directory)."""
    sec = next((s for s in secs if s["name"] == ".pdata"), None)
    if not sec:
        return []
    base = pe.OPTIONAL_HEADER.ImageBase
    off, size = sec["file_off"], sec["raw_size"]
    funcs = []
    for i in range(size // 12):
        b, e, u = struct.unpack_from("<III", data, off + i * 12)
        if b and e > b and (e - b) < (1 << 24):
            funcs.append((base + b, base + e))
    funcs.sort()
    # collapse duplicate/overlapping entries (chained unwind info)
    merged = []
    for s, e in funcs:
        if merged and s == merged[-1][0]:
            merged[-1] = (s, max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def yyc_name_table(pe, data, secs, va2off):
    """YYC emits (…, codeptr, …, nameptr) records; name sits at codeptr_slot+16."""
    base = pe.OPTIONAL_HEADER.ImageBase
    text = next(s for s in secs if s["name"] == ".text")
    tlo, thi = text["va"], text["va"] + text["raw_size"]

    names = {}
    pat = re.compile(rb"gml_(?:Script|Object|GlobalScript|Room)_[A-Za-z0-9_@]{1,160}\x00")
    for s in secs:
        if s["name"] not in (".rdata", ".data"):
            continue
        blob = data[s["file_off"]: s["file_off"] + s["raw_size"]]
        for m in pat.finditer(blob):
            names[s["va"] + m.start()] = m.group()[:-1].decode()

    found = {}
    for s in secs:
        if s["name"] not in (".rdata", ".data"):
            continue
        o, n = s["file_off"], s["raw_size"]
        for p in range(o, o + n - 8, 8):
            q = struct.unpack_from("<Q", data, p)[0]
            if q in names:
                for d in (-16, -8, 8, 16):
                    p2 = p + d
                    if o <= p2 < o + n - 8:
                        cp = struct.unpack_from("<Q", data, p2)[0]
                        if tlo <= cp < thi:
                            found.setdefault(cp, names[q])
                            break
    return found


def import_map(pe):
    """IAT slot VA -> 'DLL!Symbol'."""
    base = pe.OPTIONAL_HEADER.ImageBase
    iat = {}
    for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []):
        dll = entry.dll.decode(errors="replace")
        for imp in entry.imports:
            nm = imp.name.decode(errors="replace") if imp.name else f"ord_{imp.ordinal}"
            iat[base + imp.address - base + imp.address * 0] = None  # placeholder
            iat[imp.address] = f"{dll}!{nm}"
    return iat


def scan_import_calls(data, secs, iat, funcs):
    """Find `call/jmp QWORD PTR [rip+d32]` whose target is an IAT slot."""
    text = next(s for s in secs if s["name"] == ".text")
    o, n, va = text["file_off"], text["raw_size"], text["va"]
    blob = data[o:o + n]

    starts = [s for s, _ in funcs]
    ends = {s: e for s, e in funcs}

    per_api = Counter()
    per_dll = Counter()
    fn_hits = {}
    sites = 0

    i = 0
    L = len(blob)
    while True:
        j = blob.find(b"\xff", i)
        if j < 0 or j + 6 > L:
            break
        op = blob[j + 1]
        if op in (0x15, 0x25):  # call/jmp [rip+disp32]
            disp = struct.unpack_from("<i", blob, j + 2)[0]
            tgt = va + j + 6 + disp
            nm = iat.get(tgt)
            if nm:
                sites += 1
                per_api[nm] += 1
                per_dll[nm.split("!", 1)[0]] += 1
                site_va = va + j
                k = bisect_right(starts, site_va) - 1
                if k >= 0 and starts[k] <= site_va < ends[starts[k]]:
                    fn_hits.setdefault(starts[k], Counter())[nm] += 1
            i = j + 6
        else:
            i = j + 1
    return per_api, per_dll, fn_hits, sites


def main():
    exe = sys.argv[1]
    outdir = Path(sys.argv[2])
    outdir.mkdir(parents=True, exist_ok=True)

    pe, data = load(exe)
    secs = sections(pe)
    va2off = make_va2off(secs)

    funcs = pdata_functions(pe, data, secs)
    names = yyc_name_table(pe, data, secs, va2off)
    iat = {k: v for k, v in import_map(pe).items() if v}
    per_api, per_dll, fn_hits, sites = scan_import_calls(data, secs, iat, funcs)

    text = next(s for s in secs if s["name"] == ".text")
    covered = sum(e - s for s, e in funcs)

    named = {s: names[s] for s, _ in funcs if s in names}
    gml = {k: v for k, v in named.items() if v.startswith("gml_")}
    os_touching = set(fn_hits)
    gml_os = os_touching & set(gml)

    summary = {
        "exe": exe,
        "text_bytes": text["raw_size"],
        "functions": len(funcs),
        "function_bytes": covered,
        "text_coverage_pct": round(100 * covered / text["raw_size"], 1),
        "named_functions": len(named),
        "gml_functions": len(gml),
        "import_symbols_total": len(iat),
        "import_symbols_used": len(per_api),
        "import_call_sites": sites,
        "functions_touching_os": len(os_touching),
        "gml_functions_touching_os": len(gml_os),
        "per_dll": dict(per_dll.most_common()),
        "top_apis": dict(per_api.most_common(40)),
    }

    (outdir / "inventory.json").write_text(json.dumps({
        "summary": summary,
        "functions": [[s, e, named.get(s, "")] for s, e in funcs],
        "imports_used": per_api.most_common(),
    }, indent=1))

    w = sys.stdout.write
    w("=" * 62 + "\n")
    w(f"  .text                 {text['raw_size']:>12,} bytes\n")
    w(f"  functions (.pdata)    {len(funcs):>12,}\n")
    w(f"  covered by functions  {covered:>12,} ({summary['text_coverage_pct']}% of .text)\n")
    w(f"  named via YYC table   {len(named):>12,}\n")
    w(f"    of which gml_*      {len(gml):>12,}\n")
    w("-" * 62 + "\n")
    w(f"  import symbols total  {len(iat):>12,}\n")
    w(f"  import symbols USED   {len(per_api):>12,}   <-- shim surface\n")
    w(f"  import call sites     {sites:>12,}\n")
    w(f"  functions calling OS  {len(os_touching):>12,}\n")
    w(f"    of which gml_*      {len(gml_os):>12,}\n")
    w("-" * 62 + "\n")
    w("  per-DLL call sites:\n")
    for d, c in per_dll.most_common():
        w(f"    {d:<22} {c:>8,}\n")
    w("=" * 62 + "\n")


if __name__ == "__main__":
    main()
