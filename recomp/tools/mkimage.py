#!/usr/bin/env python3
"""Pack the PE's loadable sections into a flat image the runtime maps at ImageBase (no relocs)."""
import struct
import sys
from pathlib import Path

import pefile

MAGIC = b"RCIM\x01\x00\x00\x00"


def main():
    exe, out = sys.argv[1], Path(sys.argv[2])
    pe = pefile.PE(exe, fast_load=True)
    data = Path(exe).read_bytes()
    base = pe.OPTIONAL_HEADER.ImageBase

    secs = []
    for s in pe.sections:
        name = s.Name.rstrip(b"\x00").decode(errors="replace")
        va = base + s.VirtualAddress
        vsz = max(s.Misc_VirtualSize, s.SizeOfRawData)
        raw = data[s.PointerToRawData: s.PointerToRawData + s.SizeOfRawData]
        # mapped at the preferred base: .reloc not needed
        if name == ".reloc":
            continue
        secs.append((name, va, vsz, raw))

    blob = bytearray()
    blob += MAGIC
    blob += struct.pack("<QI", base, len(secs))
    # per-section header: name[8] va[8] vsize[4] rawsize[4] offset[4] pad[4]
    hdr_len = len(blob) + len(secs) * 32
    body = bytearray()
    for name, va, vsz, raw in secs:
        off = hdr_len + len(body)
        blob += struct.pack("<8sQIIII", name.encode()[:8].ljust(8, b"\x00"),
                            va, vsz, len(raw), off, 0)
        body += raw
    assert len(blob) == hdr_len, (len(blob), hdr_len)
    blob += body

    out.write_bytes(bytes(blob))
    tot = sum(v for _, _, v, _ in secs)
    print(f"  image base   0x{base:x}")
    print(f"  sections     {len(secs)}")
    for name, va, vsz, raw in secs:
        print(f"    {name:<10} va=0x{va:x}  vsize={vsz:>12,}  raw={len(raw):>12,}")
    print(f"  mapped span  {tot/1024/1024:.1f} MiB")
    print(f"  file         {out}  ({out.stat().st_size/1024/1024:.1f} MiB)")


if __name__ == "__main__":
    main()
