#!/usr/bin/env python3
"""Export the recoverable part of each truncated xz message to a .txt file (read-only on the mail store).

Output dir: <outdir>/damaged/
  <account>__<mailbox>__uid<UID>__<guid>.txt   raw decompressed bytes, exactly as recovered
  index.tsv                                    file, account, mailbox, uid, recovered %, Date, From, To, Subject
"""
import csv
import email
import email.header
import email.policy
import lzma
import os
import re
import sys

outdir = sys.argv[1]
dest = os.path.join(outdir, "damaged")
os.makedirs(dest, mode=0o700, exist_ok=True)

def decode(value):
    if not value:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(value))).replace("\t", " ").replace("\n", " ")
    except Exception:
        return value.replace("\t", " ").replace("\n", " ")

rows = [r for r in csv.DictReader(open(os.path.join(outdir, "xz_validated.tsv")), delimiter="\t")
        if r["decompress"] != "ok"]
with open(os.path.join(dest, "index.tsv"), "w") as idx:
    idx.write("file\taccount\tmailbox\tuid\trecovered_bytes\texpected_bytes\trecovered_pct\tdate\tfrom\tto\tsubject\n")
    for r in rows:
        with open(r["file"], "rb") as fh:
            fh.seek(int(r["body_offset"]))
            data = fh.read(int(r["stored_size"]))
        d = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        out = bytearray()
        for i in range(0, len(data), 4096):
            try:
                out += d.decompress(data[i:i + 4096])
            except lzma.LZMAError:
                break
        mailbox, uid = r["live_refs"].split(";")[0].split(":", 1)
        safe_mbx = re.sub(r"[^A-Za-z0-9._-]+", "_", mailbox)
        name = f"{r['account']}__{safe_mbx}__uid{uid}__{r['guid']}.txt"
        path = os.path.join(dest, name)
        with open(path, "wb") as f:
            f.write(out)
        os.chmod(path, 0o600)
        hdr = email.message_from_bytes(bytes(out[:65536]), policy=email.policy.compat32)
        vs = int(r["virtual_size"])
        crlf = len(out) + out.count(b"\n") - out.count(b"\r\n")
        idx.write("\t".join([name, r["account"], mailbox, uid, str(crlf), str(vs), f"{100 * crlf / vs:.1f}",
                             decode(hdr.get("Date")), decode(hdr.get("From")), decode(hdr.get("To")),
                             decode(hdr.get("Subject"))]) + "\n")
print(f"wrote {len(rows)} files to {dest}")
