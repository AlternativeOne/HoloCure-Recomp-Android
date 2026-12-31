#!/usr/bin/env python3
"""Lift one x86-64 function from a PE into C (`void sub_<addr>(CPU *c)`) against runtime/rt.h.

Usage: lift.py <exe> <lo> <hi> <name>
"""
import sys
from pathlib import Path

import pefile
from capstone import CS_ARCH_X86, CS_MODE_64, Cs
from capstone.x86 import (X86_OP_IMM, X86_OP_MEM, X86_OP_REG, X86_REG_RIP)

GPR = {
    "rax": "RAX", "rcx": "RCX", "rdx": "RDX", "rbx": "RBX",
    "rsp": "RSP", "rbp": "RBP", "rsi": "RSI", "rdi": "RDI",
    "r8": "R8", "r9": "R9", "r10": "R10", "r11": "R11",
    "r12": "R12", "r13": "R13", "r14": "R14", "r15": "R15",
}
SUB = {
    4: {"eax": "rax", "ecx": "rcx", "edx": "rdx", "ebx": "rbx", "esp": "rsp",
        "ebp": "rbp", "esi": "rsi", "edi": "rdi", "r8d": "r8", "r9d": "r9",
        "r10d": "r10", "r11d": "r11", "r12d": "r12", "r13d": "r13",
        "r14d": "r14", "r15d": "r15"},
    2: {"ax": "rax", "cx": "rcx", "dx": "rdx", "bx": "rbx", "sp": "rsp",
        "bp": "rbp", "si": "rsi", "di": "rdi", "r8w": "r8", "r9w": "r9",
        "r10w": "r10", "r11w": "r11", "r12w": "r12", "r13w": "r13",
        "r14w": "r14", "r15w": "r15"},
    1: {"al": "rax", "cl": "rcx", "dl": "rdx", "bl": "rbx", "spl": "rsp",
        "bpl": "rbp", "sil": "rsi", "dil": "rdi", "r8b": "r8", "r9b": "r9",
        "r10b": "r10", "r11b": "r11", "r12b": "r12", "r13b": "r13",
        "r14b": "r14", "r15b": "r15"},
}
HI8 = {"ah": ("rax", 8), "ch": ("rcx", 8), "dh": ("rdx", 8), "bh": ("rbx", 8)}

CC = {"e": "cc_e", "z": "cc_e", "ne": "cc_ne", "nz": "cc_ne",
      "b": "cc_b", "nae": "cc_b", "c": "cc_b", "ae": "cc_ae", "nb": "cc_ae", "nc": "cc_ae",
      "be": "cc_be", "na": "cc_be", "a": "cc_a", "nbe": "cc_a",
      "l": "cc_l", "nge": "cc_l", "ge": "cc_ge", "nl": "cc_ge",
      "le": "cc_le", "ng": "cc_le", "g": "cc_g", "nle": "cc_g",
      "s": "cc_s", "ns": "cc_ns", "p": "cc_p", "pe": "cc_p", "np": "cc_np", "po": "cc_np",
      "o": "fl_of", "no": "!fl_of"}


IMAGE_BASE = 0x140000000


class Unsupported(Exception):
    pass


class Lifter:
    def __init__(self, md, lo, hi, name, is_lifted, label_of, read=None):
        self.md, self.lo, self.hi = md, lo, hi
        self.read = read                # (guest addr, n) -> bytes or None; for jump tables
        self.jtables = {}               # jmp address -> [case target, ...]
        self.name = name
        self.is_lifted = is_lifted      # guest addr -> bool
        self.label_of = label_of        # guest addr -> C symbol
        self.targets = set()
        self.valid = set()
        self.out = []
        self.unsupported = []

    # ---------------------------------------------------------- operands
    def reg_info(self, rname):
        if rname in GPR:
            return GPR[rname], 8, 0
        for sz, tbl in SUB.items():
            if rname in tbl:
                return GPR[tbl[rname]], sz, 0
        if rname in HI8:
            base, sh = HI8[rname]
            return GPR[base], 1, sh
        raise Unsupported(f"reg {rname}")

    def rd_reg(self, rname):
        idx, sz, sh = self.reg_info(rname)
        e = f"c->r[{idx}]"
        if sh:
            e = f"({e} >> 8)"
        return f"mask_sz({e}, {sz})", sz

    def wr_reg(self, rname, val):
        idx, sz, sh = self.reg_info(rname)
        t = f"c->r[{idx}]"
        if sh:
            return f"{t} = ({t} & ~0xff00ull) | ((({val}) & 0xffull) << 8);"
        if sz == 8:
            return f"{t} = ({val});"
        if sz == 4:
            return f"{t} = (uint32_t)({val});"          # 32-bit writes zero-extend
        m = (1 << (sz * 8)) - 1
        return f"{t} = ({t} & ~0x{m:x}ull) | (({val}) & 0x{m:x}ull);"

    def addr_expr(self, ins, op):
        m = op.mem
        parts = []
        # Win64 gs = TEB (gs:[0x58] = TLS array). lea ignores segments.
        if m.segment != 0 and ins.mnemonic != "lea":
            seg = ins.reg_name(m.segment)
            if seg == "gs":
                parts.append("rt_gs_base()")
            elif seg not in ("ds", "ss", "cs", "es"):
                raise Unsupported(f"segment {seg}")
        if m.base != 0:
            bn = ins.reg_name(m.base)
            if m.base == X86_REG_RIP:
                parts.append(f"0x{ins.address + ins.size:x}ull")
            else:
                parts.append(f"c->r[{GPR[bn]}]" if bn in GPR else self.rd_reg(bn)[0])
        if m.index != 0:
            inm = ins.reg_name(m.index)
            ie = f"c->r[{GPR[inm]}]" if inm in GPR else self.rd_reg(inm)[0]
            parts.append(f"({ie} * {m.scale})" if m.scale != 1 else ie)
        if m.disp or not parts:
            parts.append(f"(int64_t){m.disp}")
        return "(" + " + ".join(parts) + ")"

    def rd(self, ins, op):
        if op.type == X86_OP_REG:
            return self.rd_reg(ins.reg_name(op.reg))
        if op.type == X86_OP_IMM:
            return f"(uint64_t)({op.imm}ll)", op.size
        if op.type == X86_OP_MEM:
            sz = op.size
            if sz not in (1, 2, 4, 8):
                raise Unsupported(f"mem size {sz}")
            return f"MEM{sz*8}({self.addr_expr(ins, op)})", sz
        raise Unsupported("operand type")

    def wr(self, ins, op, val):
        if op.type == X86_OP_REG:
            return self.wr_reg(ins.reg_name(op.reg), val)
        if op.type == X86_OP_MEM:
            sz = op.size
            if sz not in (1, 2, 4, 8):
                raise Unsupported(f"mem size {sz}")
            return f"MEM{sz*8}({self.addr_expr(ins, op)}) = ({val});"
        raise Unsupported("write target")

    # ---------------------------------------------------------- emit
    def e(self, s):
        self.out.append("    " + s)

    def push(self, val):
        self.e(f"c->r[RSP] -= 8; MEM64(c->r[RSP]) = ({val});")

    def pop_to(self, ins, op):
        self.e(self.wr(ins, op, "MEM64(c->r[RSP])"))
        self.e("c->r[RSP] += 8;")

    def binop(self, ins, cop, fop):
        d, sz = self.rd(ins, ins.operands[0])
        s, _ = self.rd(ins, ins.operands[1])
        self.e(f"{{ uint64_t _d = {d}, _s = mask_sz({s}, {sz}), _r;")
        self.e(f"  _r = mask_sz(_d {cop} _s, {sz});")
        self.e(f"  set_flags(c, {fop}, _d, _s, _r, {sz});")
        self.e("  " + self.wr(ins, ins.operands[0], "_r") + " }")

    def cmpop(self, ins, cop, fop):
        d, sz = self.rd(ins, ins.operands[0])
        s, _ = self.rd(ins, ins.operands[1])
        self.e(f"{{ uint64_t _d = {d}, _s = mask_sz({s}, {sz});")
        self.e(f"  set_flags(c, {fop}, _d, _s, mask_sz(_d {cop} _s, {sz}), {sz}); }}")

    def shiftop(self, ins, cop, fop, arith=False):
        d, sz = self.rd(ins, ins.operands[0])
        s, _ = self.rd(ins, ins.operands[1])
        mask = 63 if sz == 8 else 31
        self.e(f"{{ uint64_t _d = {d}; unsigned _n = (unsigned)({s}) & {mask}u; uint64_t _r;")
        if arith:
            self.e(f"  _r = _n ? mask_sz((uint64_t)(sext_sz(_d, {sz}) >> _n), {sz}) : _d;")
        else:
            self.e(f"  _r = _n ? mask_sz(_d {cop} _n, {sz}) : _d;")
        self.e(f"  if (_n) set_flags(c, {fop}, _d, _n, _r, {sz});")
        self.e("  " + self.wr(ins, ins.operands[0], "_r") + " }")

    def call_target(self, tgt):
        if self.is_lifted(tgt):
            self.e(f"{self.label_of(tgt)}(c);")
        else:
            self.e(f"rt_call_native(c, 0x{tgt:x}ull);")

    def lift(self, code):
        md = self.md
        insns = list(md.disasm(code, self.lo))
        # Only real instruction starts can be labelled (the sweep may desync on data-in-code).
        self.valid = {i.address for i in insns}
        # pre-pass: collect intra-function branch targets
        for ins in insns:
            if ins.group(1) or ins.mnemonic.startswith("j"):
                ops = ins.operands
                if ops and ops[0].type == X86_OP_IMM:
                    t = ops[0].imm
                    if t in self.valid:
                        self.targets.add(t)

        # jump tables: `jmp reg` whose cases are labels of this function
        for i, ins in enumerate(insns):
            if (ins.mnemonic == "jmp" and ins.operands and
                    ins.operands[0].type == X86_OP_REG and self.read):
                try:
                    ts = self.jump_table(insns, i)
                except Exception:        # noqa: BLE001 -- recovery is best effort
                    ts = None
                if ts:
                    self.jtables[ins.address] = ts
                    self.targets.update(ts)

        for ins in insns:
            if ins.address in self.targets:
                self.out.append(f"L_{ins.address:x}:;")
            self.out.append(f"    /* {ins.address:x}: {ins.mnemonic} {ins.op_str} */")
            try:
                self.one(ins)
            except Unsupported as ex:
                self.unsupported.append((ins.address, f"{ins.mnemonic} {ins.op_str}", str(ex)))
                self.e(f'rt_unimplemented("{ins.mnemonic} {ins.op_str}", 0x{ins.address:x}ull);')
        return insns

    # MSVC x64 switch lowering, relative to the image base B held in a register:
    #     cmp  idx32, N ; ja default            (bound: N+1 cases)
    #   [ movzx idx, byte ptr [B + j + D1] ]    (optional byte index table)
    #     lea  B, [rip + X]                     (X == image base)
    #     mov  e?x, dword ptr [B + idx*4 + D]   (table of image-relative targets)
    #     add  r?x, B
    #     jmp  r?x
    # Returns the distinct in-function case targets, or None (jmp stays a tail call).
    def jump_table(self, insns, i):
        jreg = insns[i].operands[0].reg
        def fam(r):                      # GPR family index; None for non-GPRs
            try:
                ri = self.reg_info(insns[i].reg_name(r)) if r else None
            except Unsupported:
                ri = None
            return ri[0] if ri else ("other", r)
        back = insns[max(0, i - 16):i][::-1]
        load = base_reg = None
        for k in back:
            o = k.operands
            if (k.mnemonic in ("mov", "movsxd") and len(o) == 2 and o[0].type == X86_OP_REG
                    and fam(o[0].reg) == fam(jreg) and o[1].type == X86_OP_MEM
                    and o[1].mem.scale == 4 and o[1].mem.index and o[1].mem.base
                    and o[1].mem.base != X86_REG_RIP):
                load = k; break
        if not load:
            return None
        mem = load.operands[1].mem
        base_reg, idx_reg, disp = mem.base, mem.index, mem.disp
        # The base register is often loaded once in the prologue: take the last
        # instruction (in address order) that writes it, which must be the lea.
        base = None
        NOWRITE = ("cmp", "test", "push", "bt")
        for k in insns[:insns.index(load)][::-1]:
            o = k.operands
            if (o and o[0].type == X86_OP_REG and fam(o[0].reg) == fam(base_reg)
                    and k.mnemonic not in NOWRITE and not k.mnemonic.startswith("j")):
                if k.mnemonic == "lea" and o[1].type == X86_OP_MEM and o[1].mem.base == X86_REG_RIP:
                    base = k.address + k.size + o[1].mem.disp
                else:
                    base = "other"
                break
        if base == "other":
            # Register reused between lea and dispatch: assume the image base if it's
            # loaded anywhere; the target check below rejects a wrong guess.
            for k in insns:
                o = k.operands
                if (k.mnemonic == "lea" and o and o[0].type == X86_OP_REG and fam(o[0].reg) == fam(base_reg)
                        and o[1].type == X86_OP_MEM and o[1].mem.base == X86_REG_RIP
                        and k.address + k.size + o[1].mem.disp == IMAGE_BASE):
                    base = IMAGE_BASE
                    break
        if base != IMAGE_BASE:
            return None

        def bound_for(reg, before):
            want = fam(reg)
            for k in insns[max(0, before - 24):before][::-1]:
                o = k.operands
                if (k.mnemonic == "cmp" and len(o) == 2 and o[0].type == X86_OP_REG
                        and fam(o[0].reg) == want and o[1].type == X86_OP_IMM):
                    return o[1].imm + 1
                # follow a register copy back to the value that was range-checked
                if (k.mnemonic in ("mov", "movsxd", "movzx") and len(o) == 2 and o[0].type == X86_OP_REG
                        and fam(o[0].reg) == want and o[1].type == X86_OP_REG):
                    want = fam(o[1].reg)
            return None

        li = insns.index(load)
        n = None
        # optional byte index table feeding idx
        for k in insns[max(0, li - 12):li][::-1]:
            o = k.operands
            if (k.mnemonic == "movzx" and o[0].type == X86_OP_REG and fam(o[0].reg) == fam(idx_reg)
                    and o[1].type == X86_OP_MEM and o[1].size == 1 and o[1].mem.base == base_reg):
                cnt = bound_for(o[1].mem.index, insns.index(k))
                raw = self.read(base + o[1].mem.disp, cnt) if cnt and cnt <= 4096 else None
                if not raw:
                    return None
                n = max(raw) + 1
                break
        if n is None:
            n = bound_for(idx_reg, li)
        if not n or n > 4096:
            return None
        raw = self.read(base + disp, 4 * n)
        if not raw:
            return None
        ts = []
        for j in range(n):
            t = base + int.from_bytes(raw[4 * j:4 * j + 4], "little")
            if not (self.lo <= t < self.hi) or t not in self.valid:
                return None
            if t not in ts:
                ts.append(t)
        return ts

    def one(self, ins):
        m, ops = ins.mnemonic, ins.operands

        if m in ("nop", "hint", "endbr64", "int3"):
            return
        if m == "push":
            v, _ = self.rd(ins, ops[0]); self.push(v); return
        if m == "pop":
            self.pop_to(ins, ops[0]); return
        if m == "lea":
            self.e(self.wr(ins, ops[0], self.addr_expr(ins, ops[1]))); return
        if m == "mov":
            v, _ = self.rd(ins, ops[1]); self.e(self.wr(ins, ops[0], v)); return
        if m == "movabs":
            self.e(self.wr(ins, ops[0], f"(uint64_t)({ops[1].imm}ll)")); return
        if m in ("movzx", "movzxd"):
            v, _ = self.rd(ins, ops[1]); self.e(self.wr(ins, ops[0], v)); return
        if m in ("movsx", "movsxd"):
            v, sz = self.rd(ins, ops[1])
            self.e(self.wr(ins, ops[0], f"(uint64_t)sext_sz({v}, {sz})")); return
        if m == "xchg":
            a, _ = self.rd(ins, ops[0]); b, _ = self.rd(ins, ops[1])
            self.e(f"{{ uint64_t _t = {a};")
            self.e("  " + self.wr(ins, ops[0], b))
            self.e("  " + self.wr(ins, ops[1], "_t") + " }")
            return

        if m == "add":  return self.binop(ins, "+", "F_ADD")
        if m == "sub":  return self.binop(ins, "-", "F_SUB")
        if m == "and":  return self.binop(ins, "&", "F_LOGIC")
        if m == "or":   return self.binop(ins, "|", "F_LOGIC")
        if m == "xor":  return self.binop(ins, "^", "F_LOGIC")
        if m == "cmp":  return self.cmpop(ins, "-", "F_SUB")
        if m == "test": return self.cmpop(ins, "&", "F_LOGIC")
        if m in ("shl", "sal"): return self.shiftop(ins, "<<", "F_SHL")
        if m == "shr": return self.shiftop(ins, ">>", "F_SHR")
        if m == "sar": return self.shiftop(ins, ">>", "F_SAR", arith=True)

        if m in ("inc", "dec"):
            d, sz = self.rd(ins, ops[0])
            delta = "1" if m == "inc" else "-1"
            fop = "F_INC" if m == "inc" else "F_DEC"
            self.e(f"{{ uint64_t _d = {d}, _r = mask_sz(_d + ({delta}), {sz});")
            self.e(f"  set_flags(c, {fop}, _d, 1, _r, {sz});")
            self.e("  " + self.wr(ins, ops[0], "_r") + " }")
            return
        if m == "neg":
            d, sz = self.rd(ins, ops[0])
            self.e(f"{{ uint64_t _d = {d}, _r = mask_sz(0 - _d, {sz});")
            self.e(f"  set_flags(c, F_NEG, _d, 0, _r, {sz});")
            self.e("  " + self.wr(ins, ops[0], "_r") + " }")
            return
        if m == "not":
            d, sz = self.rd(ins, ops[0])
            self.e("  " + self.wr(ins, ops[0], f"mask_sz(~{d}, {sz})")); return

        if m.startswith("set"):
            cc = CC.get(m[3:])
            if not cc:
                raise Unsupported(m)
            self.e(self.wr(ins, ops[0], f"(uint64_t)({cc}(c) ? 1 : 0)")); return
        if m.startswith("cmov"):
            cc = CC.get(m[4:])
            if not cc:
                raise Unsupported(m)
            v, _ = self.rd(ins, ops[1])
            self.e(f"if ({cc}(c)) {{ " + self.wr(ins, ops[0], v) + " }"); return

        # 16-byte SSE moves (RValue copies)
        if m in ("movups", "movaps", "movdqa", "movdqu"):
            d, s = ops[0], ops[1]
            if d.type == X86_OP_REG and s.type == X86_OP_MEM:
                self.e(f"mem_read16b(c->xmm[{s.reg if False else self._x(ins, d)}], {self.addr_expr(ins, s)});")
            elif d.type == X86_OP_MEM and s.type == X86_OP_REG:
                self.e(f"mem_write16b({self.addr_expr(ins, d)}, c->xmm[{self._x(ins, s)}]);")
            elif d.type == X86_OP_REG and s.type == X86_OP_REG:
                self.e(f"memcpy(c->xmm[{self._x(ins, d)}], c->xmm[{self._x(ins, s)}], 16);")
            else:
                raise Unsupported(m)
            return

        # ---- scalar SSE float ------------------------------------------
        if m in ("movsd", "movss") and ops:
            dbl = (m == "movsd")
            w, g, s_ = (8, "x_getsd", "x_setsd") if dbl else (4, "x_getss", "x_setss")
            d, s = ops[0], ops[1]
            if self._isx(ins, d) and s.type == X86_OP_MEM:
                self.e(f"x_setq(c, {self._x(ins,d)}, 0); x_zero_hi(c, {self._x(ins,d)});")
                self.e(f"MEM{w*8}((uintptr_t)&c->xmm[{self._x(ins,d)}][0]) = MEM{w*8}({self.addr_expr(ins,s)});")
            elif d.type == X86_OP_MEM and self._isx(ins, s):
                self.e(f"MEM{w*8}({self.addr_expr(ins,d)}) = MEM{w*8}((uintptr_t)&c->xmm[{self._x(ins,s)}][0]);")
            elif self._isx(ins, d) and self._isx(ins, s):
                self.e(f"{s_}(c, {self._x(ins,d)}, {g}(c, {self._x(ins,s)}));")
            else:
                raise Unsupported(m)
            return

        ARITH = {"addsd": "+", "subsd": "-", "mulsd": "*", "divsd": "/",
                 "addss": "+", "subss": "-", "mulss": "*", "divss": "/"}
        if m in ARITH:
            dbl = m.endswith("sd")
            g, s_ = ("x_getsd", "x_setsd") if dbl else ("x_getss", "x_setss")
            cty = "double" if dbl else "float"
            d, s = ops[0], ops[1]
            rhs = (f"{g}(c, {self._x(ins,s)})" if self._isx(ins, s)
                   else f"(*({cty}*)(uintptr_t)({self.addr_expr(ins,s)}))")
            self.e(f"{s_}(c, {self._x(ins,d)}, {g}(c, {self._x(ins,d)}) {ARITH[m]} {rhs});")
            return

        # MAX/MIN: first operand only if strictly greater/less; else (NaN, +0/-0) the second (SDM).
        if m in ("maxsd", "minsd", "maxss", "minss"):
            dbl = m.endswith("sd")
            g, s_ = ("x_getsd", "x_setsd") if dbl else ("x_getss", "x_setss")
            cty = "double" if dbl else "float"
            d, s = ops[0], ops[1]
            rhs = (f"{g}(c, {self._x(ins,s)})" if self._isx(ins, s)
                   else f"(*({cty}*)(uintptr_t)({self.addr_expr(ins,s)}))")
            op = ">" if m.startswith("max") else "<"
            self.e(f"{{ {cty} _a = {g}(c, {self._x(ins,d)}), _b = {rhs};")
            self.e(f"  {s_}(c, {self._x(ins,d)}, (_a {op} _b) ? _a : _b); }}")
            return

        if m in ("comisd", "ucomisd", "comiss", "ucomiss"):
            dbl = "sd" in m
            g = "x_getsd" if dbl else "x_getss"
            cty = "double" if dbl else "float"
            d, s = ops[0], ops[1]
            rhs = (f"{g}(c, {self._x(ins,s)})" if self._isx(ins, s)
                   else f"(*({cty}*)(uintptr_t)({self.addr_expr(ins,s)}))")
            self.e(f"x_cmp_flags(c, (double){g}(c, {self._x(ins,d)}), (double)({rhs}));")
            return

        if m in ("cvtsi2sd", "cvtsi2ss"):
            v, sz = self.rd(ins, ops[1])
            s_ = "x_setsd" if m.endswith("sd") else "x_setss"
            cty = "double" if m.endswith("sd") else "float"
            self.e(f"{s_}(c, {self._x(ins,ops[0])}, ({cty})sext_sz({v}, {sz}));")
            return
        if m in ("cvttsd2si", "cvttss2si", "cvtsd2si", "cvtss2si"):
            g = "x_getsd" if "sd" in m else "x_getss"
            src = (f"{g}(c, {self._x(ins,ops[1])})" if self._isx(ins, ops[1])
                   else f"(*(double*)(uintptr_t)({self.addr_expr(ins,ops[1])}))")
            self.e(self.wr(ins, ops[0], f"(uint64_t)(int64_t)({src})")); return
        if m == "cvtsd2ss":
            self.e(f"x_setss(c, {self._x(ins,ops[0])}, (float)x_getsd(c, {self._x(ins,ops[1])}));"); return
        if m == "cvtss2sd":
            self.e(f"x_setsd(c, {self._x(ins,ops[0])}, (double)x_getss(c, {self._x(ins,ops[1])}));"); return
        if m == "cvtdq2pd":
            src = (f"(int32_t)(uint32_t)x_getq(c, {self._x(ins,ops[1])})" if self._isx(ins, ops[1])
                   else f"(int32_t)MEM32({self.addr_expr(ins,ops[1])})")
            self.e(f"x_setsd(c, {self._x(ins,ops[0])}, (double)({src}));"); return

        BIT128 = {"xorps": 0, "xorpd": 0, "pxor": 0,
                  "andps": 1, "andpd": 1, "pand": 1,
                  "orps": 2, "orpd": 2, "por": 2}
        if m in BIT128:
            d, s = ops[0], ops[1]
            if self._isx(ins, d) and self._isx(ins, s):
                di, si = self._x(ins, d), self._x(ins, s)
                if di == si and BIT128[m] == 0:
                    self.e(f"memset(c->xmm[{di}], 0, 16);")      # xorps x,x == clear
                else:
                    self.e(f"x_bitop(c, {di}, c->xmm[{si}], {BIT128[m]});")
            elif self._isx(ins, d) and s.type == X86_OP_MEM:
                self.e(f"x_bitop(c, {self._x(ins,d)}, (const uint8_t*)(uintptr_t)({self.addr_expr(ins,s)}), {BIT128[m]});")
            else:
                raise Unsupported(m)
            return

        if m == "psrldq":
            self.e(f"x_psrldq(c, {self._x(ins,ops[0])}, {ops[1].imm}u);"); return

        if m in ("movd", "movq"):
            w = 4 if m == "movd" else 8
            d, s = ops[0], ops[1]
            if self._isx(ins, d) and not self._isx(ins, s):
                v, _ = self.rd(ins, s)
                self.e(f"x_setq(c, {self._x(ins,d)}, mask_sz({v}, {w})); x_zero_hi(c, {self._x(ins,d)});")
            elif not self._isx(ins, d) and self._isx(ins, s):
                self.e(self.wr(ins, d, f"mask_sz(x_getq(c, {self._x(ins,s)}), {w})"))
            elif self._isx(ins, d) and self._isx(ins, s):
                self.e(f"x_setq(c, {self._x(ins,d)}, x_getq(c, {self._x(ins,s)})); x_zero_hi(c, {self._x(ins,d)});")
            else:
                raise Unsupported(m)
            return

        # ---- bit test / carry chain ------------------------------------
        if m in ("bt", "bts", "btr", "btc"):
            d, sz = self.rd(ins, ops[0])
            s, _ = self.rd(ins, ops[1])
            nb = sz * 8
            self.e(f"{{ uint64_t _d = {d}; unsigned _n = (unsigned)({s}) % {nb}u;")
            self.e(f"  set_flags_direct(c, ((_d >> _n) & 1u) ? DF_CF : 0);")
            if m != "bt":
                expr = {"bts": "_d | (1ull << _n)",
                        "btr": "_d & ~(1ull << _n)",
                        "btc": "_d ^ (1ull << _n)"}[m]
                self.e("  " + self.wr(ins, ops[0], f"mask_sz({expr}, {sz})"))
            self.e("}")
            return

        if m in ("adc", "sbb"):
            d, sz = self.rd(ins, ops[0])
            s, _ = self.rd(ins, ops[1])
            op = "+" if m == "adc" else "-"
            fop = "F_ADD" if m == "adc" else "F_SUB"
            self.e(f"{{ uint64_t _cf = (uint64_t)fl_cf(c);")
            self.e(f"  uint64_t _d = {d}, _s = mask_sz({s}, {sz});")
            self.e(f"  uint64_t _r = mask_sz(_d {op} _s {op} _cf, {sz});")
            self.e(f"  set_flags(c, {fop}, _d, _s, _r, {sz});")
            self.e("  " + self.wr(ins, ops[0], "_r") + " }")
            return

        if m in ("ror", "rol"):
            d, sz = self.rd(ins, ops[0])
            s, _ = self.rd(ins, ops[1])
            nb = sz * 8
            a, b = (">>", "<<") if m == "ror" else ("<<", ">>")
            self.e(f"{{ uint64_t _d = {d}; unsigned _n = (unsigned)({s}) % {nb}u; uint64_t _r;")
            self.e(f"  _r = _n ? mask_sz((_d {a} _n) | (_d {b} ({nb}u - _n)), {sz}) : _d;")
            self.e("  " + self.wr(ins, ops[0], "_r") + " }")
            return

        # one-operand unsigned MUL: rdx:rax = rax * src; CF=OF = high half != 0
        if m == "mul" and len(ops) == 1:
            v, sz = self.rd(ins, ops[0])
            if sz == 8:
                self.e(f"{{ unsigned __int128 _p = (unsigned __int128)c->r[RAX] * (uint64_t)({v});")
                self.e("  c->r[RAX] = (uint64_t)_p; c->r[RDX] = (uint64_t)(_p >> 64);")
            elif sz == 4:
                self.e(f"{{ uint64_t _p = (uint64_t)(uint32_t)c->r[RAX] * (uint32_t)({v});")
                self.e("  c->r[RAX] = (uint32_t)_p; c->r[RDX] = (uint32_t)(_p >> 32);")
            else:
                raise Unsupported(f"mul size {sz}")
            self.e("  set_flags_direct(c, c->r[RDX] ? (DF_CF|DF_OF) : 0); }")
            return

        if m == "imul":
            if len(ops) == 1:                       # RDX:RAX = RAX * r/m
                s, sz = self.rd(ins, ops[0])
                if sz == 8:
                    self.e(f"{{ __int128 _p = (__int128)(int64_t)c->r[RAX] * (__int128)sext_sz({s}, 8);")
                    self.e("  c->r[RAX] = (uint64_t)_p; c->r[RDX] = (uint64_t)(_p >> 64);")
                    self.e("  set_flags_direct(c, ((__int128)(int64_t)(uint64_t)_p == _p) ? 0 : (DF_CF|DF_OF)); }")
                else:
                    self.e(f"{{ int64_t _p = (int64_t)sext_sz(c->r[RAX], {sz}) * sext_sz({s}, {sz});")
                    self.e(f"  " + self.wr_reg({1: "al", 2: "ax", 4: "eax"}[sz], f"mask_sz((uint64_t)_p, {sz})"))
                    if sz > 1:
                        self.e(f"  " + self.wr_reg({2: "dx", 4: "edx"}[sz], f"mask_sz((uint64_t)_p >> {sz*8}, {sz})"))
                    self.e(f"  set_flags_direct(c, (sext_sz((uint64_t)_p, {sz}) == _p) ? 0 : (DF_CF|DF_OF)); }}")
                return
            a = ops[0]
            if len(ops) == 2:
                x, sz = self.rd(ins, a)
                y, _ = self.rd(ins, ops[1])
                xe, ye = f"sext_sz({x}, {sz})", f"sext_sz({y}, {sz})"
            else:
                x, sz = self.rd(ins, ops[1])
                xe, ye = f"sext_sz({x}, {sz})", f"({ops[2].imm}ll)"
            self.e(f"{{ int64_t _r = (int64_t)({xe}) * (int64_t)({ye});")
            self.e(f"  set_flags_direct(c, (sext_sz((uint64_t)_r, {sz}) == _r) ? 0 : (DF_CF|DF_OF));")
            self.e("  " + self.wr(ins, a, f"mask_sz((uint64_t)_r, {sz})") + " }")
            return

        if m in ("idiv", "div"):
            s, sz = self.rd(ins, ops[0])
            sg = (m == "idiv")
            if sz == 8:
                num = "(((__int128)c->r[RDX] << 64) | c->r[RAX])"
                cty = "__int128" if sg else "unsigned __int128"
                den = "(__int128)sext_sz(_s, 8)" if sg else "(unsigned __int128)_s"
                if sg:
                    num = "(((__int128)(int64_t)c->r[RDX] << 64) | c->r[RAX])"
                self.e(f"{{ uint64_t _s = {s}; if (_s) {{")
                self.e(f"    {cty} _n = ({cty}){num};")
                self.e(f"    c->r[RAX] = (uint64_t)(_n / ({cty})({den}));")
                self.e(f"    c->r[RDX] = (uint64_t)(_n % ({cty})({den})); }} }}")
            else:
                cty = "int64_t" if sg else "uint64_t"
                lo = {1: "mask_sz(c->r[RAX],2)", 2: "((c->r[RDX]&0xffffu)<<16)|(c->r[RAX]&0xffffu)",
                      4: "(((uint64_t)(uint32_t)c->r[RDX])<<32)|(uint32_t)c->r[RAX]"}[sz]
                den = f"sext_sz(_s, {sz})" if sg else f"mask_sz(_s, {sz})"
                self.e(f"{{ uint64_t _s = {s}; if (_s) {{")
                self.e(f"    {cty} _n = ({cty}){lo};")
                self.e(f"    {cty} _q = _n / ({cty})({den}), _m = _n % ({cty})({den});")
                self.e("    " + self.wr_reg({1: "al", 2: "ax", 4: "eax"}[sz], f"mask_sz((uint64_t)_q, {sz})"))
                self.e("    " + self.wr_reg({1: "ah", 2: "dx", 4: "edx"}[sz], f"mask_sz((uint64_t)_m, {sz})") + " } }")
            return

        if m in ("cvtdq2ps", "cvtpd2ps", "cvtps2pd"):
            d = self._x(ins, ops[0])
            if m == "cvtdq2ps":
                src = (f"c->xmm[{self._x(ins,ops[1])}]" if self._isx(ins, ops[1])
                       else f"(const uint8_t*)(uintptr_t)({self.addr_expr(ins,ops[1])})")
                self.e(f"{{ const uint8_t *_s = {src}; float _o[4]; int32_t _i[4];")
                self.e("  memcpy(_i, _s, 16); for (int _k=0;_k<4;_k++) _o[_k]=(float)_i[_k];")
                self.e(f"  memcpy(c->xmm[{d}], _o, 16); }}")
            elif m == "cvtpd2ps":
                s = self._x(ins, ops[1])
                self.e(f"{{ double _i[2]; float _o[4]={{0,0,0,0}}; memcpy(_i, c->xmm[{s}], 16);")
                self.e(f"  _o[0]=(float)_i[0]; _o[1]=(float)_i[1]; memcpy(c->xmm[{d}], _o, 16); }}")
            else:
                s = self._x(ins, ops[1])
                self.e(f"{{ float _i[4]; double _o[2]; memcpy(_i, c->xmm[{s}], 16);")
                self.e(f"  _o[0]=(double)_i[0]; _o[1]=(double)_i[1]; memcpy(c->xmm[{d}], _o, 16); }}")
            return

        if m == "cdqe":
            self.e("c->r[RAX] = (uint64_t)(int64_t)(int32_t)(uint32_t)c->r[RAX];"); return
        if m in ("cdq", "cqo"):
            src = "(int32_t)(uint32_t)c->r[RAX]" if m == "cdq" else "(int64_t)c->r[RAX]"
            self.e(f"c->r[RDX] = ({src}) < 0 ? ~0ull : 0ull;"); return

        if m == "ret":
            # The call site pops its own return address (native targets never ret), so
            # don't pop it here; `ret N` still releases the callee-owned N bytes.
            if ops and ops[0].type == X86_OP_IMM and ops[0].imm:
                self.e(f"c->r[RSP] += {ops[0].imm}; return;"); return
            self.e("return;"); return

        if m == "call":
            op = ops[0]
            if op.type == X86_OP_IMM:
                self.push(f"0x{ins.address + ins.size:x}ull")
                self.call_target(op.imm)
                self.e("c->r[RSP] += 8;")
                return
            tgt, _ = self.rd(ins, op)
            self.push(f"0x{ins.address + ins.size:x}ull")
            self.e(f"rt_call_indirect(c, {tgt});")
            self.e("c->r[RSP] += 8;")
            return

        if m == "jmp":
            op = ops[0]
            if op.type == X86_OP_IMM and op.imm in self.valid:
                self.e(f"goto L_{op.imm:x};"); return
            if op.type == X86_OP_IMM:
                self.call_target(op.imm); self.e("return;"); return
            tgt, _ = self.rd(ins, op)
            ts = self.jtables.get(ins.address)
            if ts:
                self.e(f"{{ uint64_t _t = {tgt}; switch (_t) {{")
                for t in ts:
                    self.e(f"  case 0x{t:x}ull: goto L_{t:x};")
                self.e("  }")
                self.e("  rt_call_indirect(c, _t); return; }"); return
            self.e(f"rt_call_indirect(c, {tgt}); return;"); return

        if m.startswith("j"):
            cc = CC.get(m[1:])
            if not cc or ops[0].type != X86_OP_IMM:
                raise Unsupported(m)
            t = ops[0].imm
            if t in self.valid:
                self.e(f"if ({cc}(c)) goto L_{t:x};")
            elif self.lo <= t < self.hi:
                # target is mid-instruction: the sweep desynced on data
                self.e(f'if ({cc}(c)) {{ rt_unimplemented("desync branch", 0x{t:x}ull); return; }}')
            else:
                self.e(f"if ({cc}(c)) {{ rt_call_native(c, 0x{t:x}ull); return; }}")
            return

        raise Unsupported(m)

    def _isx(self, ins, op):
        return op.type == X86_OP_REG and ins.reg_name(op.reg).startswith("xmm")

    def _x(self, ins, op):
        n = ins.reg_name(op.reg)
        if not n.startswith("xmm"):
            raise Unsupported(f"xmm {n}")
        return int(n[3:])


def main():
    exe, lo, hi, name = sys.argv[1], int(sys.argv[2], 0), int(sys.argv[3], 0), sys.argv[4]
    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase
    sec = next(s for s in pe.sections if s.Name.rstrip(b"\x00") == b".text")
    tva, toff = base + sec.VirtualAddress, sec.PointerToRawData
    code = data[toff + (lo - tva): toff + (hi - tva)]

    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    lf = Lifter(md, lo, hi, name, lambda a: False, lambda a: f"sub_{a:x}")
    insns = lf.lift(code)

    body = "\n".join(lf.out)
    src = f"""// auto-generated by tools/lift.py -- do not edit
// source: {name}
// range : 0x{lo:x}..0x{hi:x}  ({hi-lo} bytes, {len(insns)} insns)
#include "rt.h"

void sub_{lo:x}(CPU *c)
{{
{body}
}}
"""
    sys.stdout.write(src)
    sys.stderr.write(f"[lift] {name}\n")
    sys.stderr.write(f"[lift] {len(insns)} insns, {len(lf.unsupported)} unsupported\n")
    for a, t, why in lf.unsupported:
        sys.stderr.write(f"        0x{a:x}  {t:<32} ({why})\n")


if __name__ == "__main__":
    main()
