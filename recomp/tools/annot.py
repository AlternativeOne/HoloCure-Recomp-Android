#!/usr/bin/env python3
"""Annotated disassembly of one GML function from the Windows exe, with named calls/refs (dev aid).

Usage: annot.py <gml_name> [max_lines]. String reads are clamped (unterminated reads blow up RSS).
"""
import json, re, subprocess, sys
from pathlib import Path
R = Path(__file__).resolve().parent.parent
EXE = R.parent / "HoloCure" / "HoloCure.exe"
B = 0x140000000
import pefile
g = json.loads((R / "build/gml_names.json").read_text())
gi = {int(k, 16): v for k, v in g.items() if v}
name = sys.argv[1]; lim = int(sys.argv[2]) if len(sys.argv) > 2 else 400
a = [k for k, v in gi.items() if v == name][0]
pe = pefile.PE(str(EXE), fast_load=True); d = EXE.read_bytes()
def off(va):
    try: return pe.get_offset_from_rva(va - B)
    except Exception: return None
def s(va, n=60):
    o = off(va)
    if o is None or o < 0 or o >= len(d): return None
    e = d.find(b"\0", o, o + n); e = e if e >= 0 else o + n
    return d[o:e].decode(errors="replace")
def q(va):
    o = off(va); return int.from_bytes(d[o:o + 8], "little") if o is not None else 0
bound = {int(r["addr"], 16): r["symbol"][:34] for r in json.loads((R / "build/runner_symbol_map.json").read_text())}
impl = {}
for k, v in json.loads((R / "build/win_builtin_registry.json").read_text()).items():
    try: impl[int(k, 16)] = v
    except Exception: pass
nxt = min([k for k in gi if k > a] or [a + 0x6000])
out = subprocess.run(["objdump", "-d", "-M", "intel", "--no-show-raw-insn", f"--start-address={a}",
                      f"--stop-address={min(nxt, a + 0x40000)}", str(EXE)], capture_output=True, text=True).stdout
n = 0
for l in out.splitlines():
    m = re.match(r"^ +(14[0-9a-f]+):\s+(.*)$", l)
    if not m: continue
    x, y = m.group(1), m.group(2).strip(); note = ""
    m2 = re.search(r"# 0x(14[0-9a-f]+)", y)
    if m2:
        t = int(m2.group(1), 16); n1 = s(q(t - 8)); n2 = s(t)
        if n1 and n1.isprintable() and 1 < len(n1) < 60 and re.match(r"^[\w@ .:/-]+$", n1): note = "<" + n1 + ">"
        elif n2 and n2.isprintable() and 2 < len(n2) < 60: note = '"' + n2 + '"'
    m3 = re.match(r"call\s+(?:0x)?([0-9a-f]+)", y)
    if m3:
        c = int(m3.group(1), 16); note = "[" + (bound.get(c) or gi.get(c) or impl.get(c) or hex(c)) + "]"
    if note or y.startswith(("call", "ret", "jmp", "cmp", "comisd", "ucomisd")):
        print(x, y[:60], note); n += 1
        if n >= lim: break
