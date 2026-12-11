#!/usr/bin/env python3
"""Read-only: for xz records that failed to decompress, report how much can be recovered.

Uses a streaming decompressor so partial output is kept, then compares the recovered
size with Dovecot's virtual size. Also checks the xz stream footer ("YZ" magic at the end)
to distinguish truncation from corruption.
"""
import csv
import lzma
import sys

outdir = sys.argv[1]
rows = [r for r in csv.DictReader(open(f"{outdir}/xz_validated.tsv"), delimiter="\t")
        if r["decompress"] != "ok"]
print("account | guid | stored | virtual | recovered | recovered% | footer_ok | error | live_refs")
for r in rows:
    with open(r["file"], "rb") as fh:
        fh.seek(int(r["body_offset"]))
        data = fh.read(int(r["stored_size"]))
    d = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
    out = bytearray()
    err = ""
    # feed in chunks so we keep everything decoded before the failure point
    for i in range(0, len(data), 4096):
        try:
            out += d.decompress(data[i:i + 4096])
        except lzma.LZMAError as exc:
            err = str(exc)
            break
    if not err and not d.eof:
        err = "truncated (stream not finished)"
    footer_ok = data.endswith(b"YZ")
    vs = int(r["virtual_size"]) if r["virtual_size"] else 0
    crlf = len(out) + out.count(b"\n") - out.count(b"\r\n")
    pct = f"{100 * crlf / vs:.1f}" if vs else "?"
    print(" | ".join(map(str, (r["account"], r["guid"], r["stored_size"], vs, crlf, pct,
                                  footer_ok, err, r["live_refs"]))))
