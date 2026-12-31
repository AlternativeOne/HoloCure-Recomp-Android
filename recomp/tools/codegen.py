#!/usr/bin/env python3
"""Emit the whole lifted game as C: shards (sized by insn budget) + dispatch + stubs.

Usage: codegen.py <exe> <build> <outdir> [limit]
"""
import json
import os
import sys
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs

sys.path.insert(0, str(Path(__file__).parent))
from lift import Lifter  # noqa: E402

INSN_BUDGET = 40_000
MAX_FN = 1 << 21
CHUNK_INSNS = 1_000           # per giant-function chunk: clang -O0 is superlinear in block size
MAIN_HDR = '#include "rt.h"\n#include "game.h"\n\n'
APP_HDR = '#include "rt.h"\n#include "game.h"\n#include "game_appendix.h"\n\n'


def main():
    exe = sys.argv[1]
    build = Path(sys.argv[2])
    outdir = Path(sys.argv[3])
    limit = int(sys.argv[4]) if len(sys.argv) > 4 else 0

    outdir.mkdir(parents=True, exist_ok=True)
    produced = set()

    def put(path, text):
        # Skip identical files: ninja keys on mtime.
        produced.add(path.name)
        if path.exists() and path.read_text() == text:
            return
        path.write_text(text)

    inv = json.loads((build / "inventory.json").read_text())
    funcs = [(s, e, n) for s, e, n in inv["functions"]]
    gml = [(s, e, n) for s, e, n in funcs if n.startswith("gml_")]

    # Unnamed game bodies the YYC name table missed (callgraph took them for runner code).
    extra_f = build / "lift_extra.json"
    if extra_f.exists():
        want = {int(x, 16) for x in json.loads(extra_f.read_text())}
        have = {s for s, _, _ in gml}
        byaddr = {s: (s, e, n) for s, e, n in funcs}
        for a in sorted(want - have):
            if a in byaddr:
                s, e, n = byaddr[a]
                gml.append((s, e, n or f"gml_unnamed_{a:x}"))
        gml.sort()
    # Functions over MAX_FN (giant literals) are chunk-lifted into the appendix shards.
    big = [(s, e, n) for s, e, n in gml if e - s > MAX_FN]
    gml = [(s, e, n) for s, e, n in gml if 0 < e - s <= MAX_FN]
    only = os.environ.get("RECOMP_ONLY")
    if only:
        keep = {int(x, 0) for x in only.split(",")}
        gml = [t for t in gml if t[0] in keep]
    elif limit:
        gml = gml[:limit]
    # Extra functions go in trailing shards so existing shards (and ccache) stay identical.
    # Rows carry their own extent: often leaf functions with no .pdata entry.
    appendix = []
    app_f = build / "lift_appendix.json"
    if app_f.exists() and not only and not limit:
        have = {s for s, _, _ in gml}
        for s_hex, e_hex, n in json.loads(app_f.read_text()):
            a, b = int(s_hex, 16), int(e_hex, 16)
            if a not in have and 0 < b - a <= MAX_FN:
                appendix.append((a, b, n))
        appendix.sort()
    if not only and not limit:
        have_app = {a for a, _, _ in appendix}
        appendix += [t for t in big if t[0] not in have_app]
        appendix.sort()
    lifted_main = {s for s, _, _ in gml}
    lifted = lifted_main | {s for s, _, _ in appendix}

    try:
        ind = json.loads((build / "indirect.json").read_text())
        targets = [int(a, 16) for a, _ in ind["targets"]]
    except FileNotFoundError:
        targets = []

    try:
        cg = json.loads((build / "callgraph.json").read_text())
        runner = [int(a, 16) for a, _ in cg["runner_callees"]]
    except FileNotFoundError:
        runner = []

    sym = {}
    p = build / "symbol_map.json"
    if p.exists():
        for r in json.loads(p.read_text()):
            if len(r.get("resolved", [])) == 1:
                sym[int(r["addr"], 16)] = r["resolved"][0]

    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    sec = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff, tsz = base + sec.VirtualAddress, sec.PointerToRawData, sec.SizeOfRawData

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    shard, shard_insns, shard_id = [], 0, 0
    emitted, total_insns, gaps = 0, 0, 0
    decls = []
    shards = []

    def flush(header='#include "rt.h"\n#include "game.h"\n\n'):
        nonlocal shard, shard_insns, shard_id
        if not shard:
            return
        f = outdir / f"game_{shard_id:04d}.c"
        put(f, header + "\n".join(shard) + "\n")
        shards.append(f.name)
        shard, shard_insns = [], 0
        shard_id += 1

    def read_text(a, n):                  # bytes of .text, for jump tables
        if a < tva or a + n > tva + tsz:
            return None
        return data[toff + (a - tva): toff + (a - tva) + n]

    def emit_chunked(s, e, n, known, decl_into, header):
        """Lift a giant function as chained chunks (sub_X_p0, ...), cut where no branch crosses."""
        nonlocal emitted, total_insns, gaps, shard_insns
        code = data[toff + (s - tva): toff + (e - tva)]
        lite = Cs(CS_ARCH_X86, CS_MODE_64)
        addrs, spans = [], []
        for a, size, mn, op in lite.disasm_lite(code, s):
            addrs.append(a)
            if mn.startswith("j") and op.startswith("0x"):
                t = int(op, 16)
                if s <= t < e:
                    spans.append((min(a, t), max(a, t)))
        crossed = lambda a: any(lo < a <= hi for lo, hi in spans)
        cuts, i = [s], CHUNK_INSNS
        while i < len(addrs):
            while i < len(addrs) and crossed(addrs[i]):
                i += 1
            if i < len(addrs):
                cuts.append(addrs[i])
            i += CHUNK_INSNS
        cuts.append(e)
        parts = len(cuts) - 1
        name = lambda k: f"sub_{s:x}_p{k}"
        for k in range(parts):
            a, b = cuts[k], cuts[k + 1]
            lf = Lifter(md, a, b, n, lambda x: x in known, lambda x: f"sub_{x:x}", read=read_text)
            insns = lf.lift(code[a - s: b - s])
            if lf.unsupported:
                gaps += 1
            total_insns += len(insns)
            # falling off the end = continue; a guest `ret` returns without setting the flag
            tail = ["    rt_chunk_cont = 1;"] if k + 1 < parts else []
            decl_into.append(f"void {name(k)}(CPU *c);")
            shard.append(f"/* {n} (part {k + 1}/{parts}) */\nvoid {name(k)}(CPU *c)\n{{\n"
                         + "\n".join(lf.out + tail) + "\n}\n")
            shard_insns += len(insns)
            if shard_insns >= INSN_BUDGET:
                flush(header)
        # driver: runs the chunks in order on a flat native stack
        decl_into.append(f"void sub_{s:x}(CPU *c);")
        table = ",\n        ".join(name(k) for k in range(parts))
        shard.append(f"/* {n} (driver) */\nvoid sub_{s:x}(CPU *c)\n{{\n"
                     f"    static void (*const parts[{parts}])(CPU *) = {{\n        {table}\n    }};\n"
                     f"    for (int k = 0; k < {parts}; k++) {{\n"
                     f"        rt_chunk_cont = 0;\n        parts[k](c);\n"
                     f"        if (!rt_chunk_cont) return;\n    }}\n}}\n")
        emitted += 1
        sys.stderr.write(f"  chunked {n}: {len(addrs):,} insns in {parts} parts\n")

    def emit(s, e, n, known, decl_into, header):
        nonlocal emitted, total_insns, gaps, shard_insns
        if (s - tva) < 0 or (e - tva) > tsz:
            return
        if e - s > MAX_FN:
            emit_chunked(s, e, n, known, decl_into, header)
            return
        code = data[toff + (s - tva): toff + (e - tva)]
        lf = Lifter(md, s, e, n, lambda a: a in known, lambda a: f"sub_{a:x}", read=read_text)
        try:
            insns = lf.lift(code)
        except Exception:                                   # noqa: BLE001
            return
        if lf.unsupported:
            gaps += 1
        total_insns += len(insns)
        emitted += 1
        decl_into.append(f"void sub_{s:x}(CPU *c);")
        shard.append(f"/* {n} */\nvoid sub_{s:x}(CPU *c)\n{{\n" + "\n".join(lf.out) + "\n}\n")
        shard_insns += len(insns)
        if shard_insns >= INSN_BUDGET:
            flush(header)
        if emitted % 2000 == 0:
            sys.stderr.write(f"  ..{emitted:,}/{len(gml):,} fns, {total_insns:,} insns\n")

    app_decls = []
    for s, e, n in gml:
        emit(s, e, n, lifted_main, decls, MAIN_HDR)
    flush(MAIN_HDR)
    # Appendix gets its own header: touching game.h would invalidate every cached main shard.
    for s, e, n in appendix:
        emit(s, e, n, lifted, app_decls, APP_HDR)
    flush(APP_HDR)
    put(outdir / "game_appendix.h",
        "#ifndef GAME_APPENDIX_H\n#define GAME_APPENDIX_H\n#include \"rt.h\"\n\n"
        "extern __thread int rt_chunk_cont;   /* runtime/guest_entry.c: chunked giant functions */\n\n"
        + "\n".join(app_decls) + "\n#endif\n")

    put(outdir / "game.h",
        "#ifndef GAME_H\n#define GAME_H\n#include \"rt.h\"\n\n"
        + "\n".join(decls) + "\n\nvoid game_register_all(void);\n#endif\n")

    # dispatch table: indirect-call targets we actually lifted
    hit = [a for a in targets if a in lifted]
    seen = set(hit)
    hit += [a for a, _, _ in appendix if a not in seen]
    rows = "\n".join(f"    rt_register(0x{a:x}ull, sub_{a:x});" for a in hit)
    put(outdir / "dispatch.c",
        '#include "rt.h"\n#include "game.h"\n#include "game_appendix.h"\n\n'
        f"/* {len(hit):,} of {len(targets):,} indirect targets resolve to lifted code */\n"
        "void game_register_all(void)\n{\n" + rows + "\n}\n")

    # runner shims: named where the symbol map resolved them
    lines = ['#include "rt.h"', '#include "rt_ext.h"', '#include "game.h"', '#include "game_appendix.h"',
             '#include <stdio.h>', "",
             "/* Runner entry points reached from lifted code. Each needs binding",
             "   to its libyoyo.a counterpart; unbound ones trap loudly.       */", ""]
    known = 0
    # "Runner" callees that are really lifted game-side helpers: route them via
    # rt_call_native so the main shards stay byte-identical.
    via_appendix = lifted          # anything lifted, main or appendix
    for a in runner:
        if a in via_appendix:
            continue
        nm = sym.get(a)
        if nm:
            known += 1
            lines.append(f"/* {nm} */")
        # weak trapping body so the image links before bindings exist
        label = (nm or "")[:60].replace("\\", "").replace('"', "")
        lines.append(f"__attribute__((weak)) void runner_{a:x}(CPU *c) "
                     f'{{ rt_unbound(c, 0x{a:x}ull, "{label}"); }}')
    lines += ["", "void rt_call_native(CPU *c, uint64_t a)", "{", "    switch (a) {"]
    # Runner/foreign calls hop to the thread's own stack (rt_run_native); leaf helpers
    # in direct_natives.json can't reach Java and skip the hop.
    dn = build / "direct_natives.json"
    direct = {int(k, 16) for k in json.loads(dn.read_text())["direct"]} if dn.exists() else set()
    for a in runner:
        if a in via_appendix:
            lines.append(f"    case 0x{a:x}ull: sub_{a:x}(c); return;")
        elif a in direct:
            lines.append(f"    case 0x{a:x}ull: runner_{a:x}(c); return;")
        else:
            lines.append(f"    case 0x{a:x}ull: rt_run_native(runner_{a:x}, c); return;")
    lines += ["    default:",
              "        rt_run_native_foreign(c, a);   /* native code, or a guest function not lifted */",
              "        return;", "    }", "}"]
    put(outdir / "runner_stubs.c", "\n".join(lines) + "\n")
    for old in outdir.glob("*.c"):        # shards from a larger previous run
        if old.name not in produced:
            old.unlink()

    sys.stdout.write("=" * 62 + "\n")
    sys.stdout.write(f"  functions emitted      {emitted:>14,}\n")
    sys.stdout.write(f"  with lift gaps         {gaps:>14,}\n")
    sys.stdout.write(f"  x86 instructions       {total_insns:>14,}\n")
    sys.stdout.write(f"  shards                 {len(shards):>14,}\n")
    sys.stdout.write(f"  dispatch entries       {len(hit):>14,}\n")
    sys.stdout.write(f"  appendix functions     {len(appendix):>14,}\n")
    sys.stdout.write(f"  runner stubs           {len(runner):>14,}  ({known} named)\n")
    csz = sum(f.stat().st_size for f in outdir.glob('*.c'))
    sys.stdout.write(f"  generated C            {csz/1024/1024:>14,.1f} MiB\n")
    sys.stdout.write("=" * 62 + "\n")


if __name__ == "__main__":
    main()
