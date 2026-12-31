#!/usr/bin/env python3
"""Decode GameMaker texture pages (PNG / 'fioq' QOI / '2zoq' bzip2+QOI) from data.win/game.droid.

Usage: gmtex.py <data> page <n> <out.png> | gmtex.py <data> sprite <name> <out.png>
"""
import bz2, io, struct, sys
from PIL import Image

def chunks(d):
    o = 8; ch = {}
    while o < len(d):
        n = d[o:o+4].decode(); l = struct.unpack('<I', d[o+4:o+8])[0]; ch[n] = (o+8, l); o += 8+l
    return ch

def qoi_gm(buf):
    """GameMaker's QOI ('fioq', little-endian header, pre-1.0 QOI op set)."""
    assert buf[:4] == b'fioq', buf[:4]
    w, h = struct.unpack('<HH', buf[4:8]); length = struct.unpack('<I', buf[8:12])[0]
    p = 12; end = p + length
    out = bytearray(w * h * 4); idx = [(0, 0, 0, 0)] * 64
    r = g = b = 0; a = 255; run = 0
    for i in range(w * h):
        if run > 0:
            run -= 1
        elif p < end:
            b1 = buf[p]; p += 1
            if (b1 & 0xc0) == 0x00:                      # INDEX
                r, g, b, a = idx[b1 ^ 0x00]
            elif (b1 & 0xe0) == 0x40:                    # RUN_8
                run = b1 & 0x1f
            elif (b1 & 0xe0) == 0x60:                    # RUN_16
                b2 = buf[p]; p += 1; run = (((b1 & 0x1f) << 8) | b2) + 32
            elif (b1 & 0xc0) == 0x80:                    # DIFF_8
                r = (r + ((b1 >> 4) & 3) - 2) & 255; g = (g + ((b1 >> 2) & 3) - 2) & 255; b = (b + (b1 & 3) - 2) & 255
            elif (b1 & 0xe0) == 0xc0:                    # DIFF_16
                b2 = buf[p]; p += 1
                r = (r + (b1 & 0x1f) - 16) & 255; g = (g + (b2 >> 4) - 8) & 255; b = (b + (b2 & 0xf) - 8) & 255
            elif (b1 & 0xf0) == 0xe0:                    # DIFF_24
                b2, b3 = buf[p], buf[p+1]; p += 2
                r = (r + (((b1 & 0xf) << 1) | (b2 >> 7)) - 16) & 255
                g = (g + ((b2 & 0x7c) >> 2) - 16) & 255
                b = (b + (((b2 & 3) << 3) | ((b3 & 0xe0) >> 5)) - 16) & 255
                a = (a + (b3 & 0x1f) - 16) & 255
            elif (b1 & 0xf0) == 0xf0:                    # COLOR
                if b1 & 8: r = buf[p]; p += 1
                if b1 & 4: g = buf[p]; p += 1
                if b1 & 2: b = buf[p]; p += 1
                if b1 & 1: a = buf[p]; p += 1
            idx[(r ^ g ^ b ^ a) & 63] = (r, g, b, a)
        out[4*i:4*i+4] = bytes((r, g, b, a))
    return Image.frombytes("RGBA", (w, h), bytes(out))

def page(d, ch, n):
    to, _ = ch['TXTR']; ent = struct.unpack('<I', d[to+4+4*n:to+8+4*n])[0]
    f = struct.unpack('<8I', d[ent:ent+32])
    for v in f[1:]:
        if 0 < v < len(d) and d[v:v+4] in (b'\x89PNG', b'fioq', b'2zoq'):
            blob = d[v:v+64 << 20] if False else d[v:]
            m = blob[:4]
            if m == b'\x89PNG': return Image.open(io.BytesIO(blob)).convert("RGBA")
            if m == b'fioq': return qoi_gm(blob)
            bzs = blob.find(b'BZh', 8, 32)
            raw = bz2.BZ2Decompressor().decompress(blob[bzs:])
            return qoi_gm(raw)
    raise SystemExit("no texture data")

def sprite(d, ch, name):
    so, _ = ch['SPRT']; cnt = struct.unpack('<I', d[so:so+4])[0]
    for i in range(cnt):
        p = struct.unpack('<I', d[so+4+4*i:so+8+4*i])[0]
        np_ = struct.unpack('<I', d[p:p+4])[0]; e = d.find(b'\0', np_, np_+100)
        if d[np_:e].decode(errors='replace') != name: continue
        # find the frame list: scan for a count followed by TPAG pointers
        to, tl = ch['TPAG']
        for off in range(p + 0x38, p + 0x100, 4):
            c = struct.unpack('<I', d[off:off+4])[0]
            if 0 < c < 256:
                ptrs = struct.unpack('<%dI' % c, d[off+4:off+4+4*c])
                if all(to <= x < to + tl for x in ptrs):
                    return i, ptrs
    raise SystemExit("sprite not found")

if __name__ == "__main__":
    d = open(sys.argv[1], 'rb').read(); ch = chunks(d)
    if sys.argv[2] == "page":
        page(d, ch, int(sys.argv[3])).save(sys.argv[4])
    else:
        si, frames = sprite(d, ch, sys.argv[3])
        x, y, w, h, rx, ry, bw, bh, tw, th, tp = struct.unpack('<11H', d[frames[0]:frames[0]+22])
        img = page(d, ch, tp).crop((x, y, x + w, y + h))
        img.save(sys.argv[4]); print("sprite", si, "frames", len(frames), "page", tp, "rect", (x, y, w, h))
