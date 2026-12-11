#!/usr/bin/env python3
"""Read-only validation of xz records found by scan_mdbox_compression.py.

1. Liveness: which xz GUIDs are still referenced by a mailbox (doveadm fetch guid, per account).
2. Integrity: decompress every xz record in memory and compare with Dovecot's recorded
   virtual size (message size with CRLF line endings). Nothing is written anywhere except
   the report files in <outdir>.

usage: validate_xz.py [--config dovecot.conf] SCAN_OUTDIR
writes SCAN_OUTDIR/xz_validated.tsv
"""
import argparse
import csv
import lzma
import subprocess
from collections import Counter, defaultdict

ap = argparse.ArgumentParser()
ap.add_argument("outdir", help="output directory of scan_mdbox_compression.py")
ap.add_argument("--config", help="dovecot.conf for doveadm (default: system config)")
args = ap.parse_args()
outdir = args.outdir
doveadm = ["doveadm"] + (["-c", args.config] if args.config else [])
rows = list(csv.DictReader(open(f"{outdir}/messages.tsv"), delimiter="\t"))
rows = [r for r in rows if r["type"] == "xz"]

# 1. live GUIDs per account (a GUID may appear in several mailboxes)
live = defaultdict(lambda: defaultdict(list))
for account in sorted({r["account"] for r in rows}):
    p = subprocess.run(doveadm + ["-f", "tab", "fetch", "-u", account, "guid mailbox uid", "all"],
                       capture_output=True, text=True, errors="replace")
    lines = p.stdout.splitlines()[1:]
    for line in lines:
        parts = line.split("\t")
        if len(parts) >= 3:
            live[account][parts[0]].append((parts[1], parts[2]))
    if p.returncode != 0:
        print(f"WARN fetch {account}: rc={p.returncode} {p.stderr.strip()[:200]}")

# 2. decompress each record
stats = Counter()
per_account = defaultdict(Counter)
bad = []
open_files = {}
with open(f"{outdir}/xz_validated.tsv", "w") as out:
    out.write("account\tfile\tbody_offset\tstored_size\tvirtual_size\tguid\treceived\tlive_refs\tdecompress\tcrlf_size_match\n")
    for r in rows:
        acct, path = r["account"], r["file"]
        fh = open_files.get(path)
        if fh is None:
            for f in list(open_files.values()):
                f.close()
            open_files.clear()
            fh = open_files[path] = open(path, "rb")
        fh.seek(int(r["body_offset"]))
        data = fh.read(int(r["stored_size"]))
        refs = live[acct].get(r["guid"], [])
        state = "live" if refs else "not-referenced"
        try:
            raw = lzma.decompress(data)
            crlf_size = len(raw) + raw.count(b"\n") - raw.count(b"\r\n")
            vs = int(r["virtual_size"]) if r["virtual_size"] else None
            match = "yes" if vs is None or crlf_size == vs or len(raw) == vs else "NO"
            dec = "ok"
        except Exception as exc:
            dec, match = f"FAIL:{type(exc).__name__}", "n/a"
        stats[(state, dec if dec == "ok" else "fail", match)] += 1
        per_account[acct][state] += 1
        if dec != "ok" or match == "NO":
            bad.append((acct, path, r["body_offset"], r["guid"], state, dec, match))
        out.write("\t".join(map(str, (acct, path, r["body_offset"], r["stored_size"], r["virtual_size"],
                                      r["guid"], r["received"], ";".join(f"{m}:{u}" for m, u in refs),
                                      dec, match))) + "\n")

print("== xz records by liveness")
for acct in sorted(per_account):
    print(f"  {acct}: " + ", ".join(f"{k}={v}" for k, v in sorted(per_account[acct].items())))
print("== (liveness, decompress, size-match) counts")
for k, v in sorted(stats.items()):
    print(f"  {k}: {v}")
print(f"== problem records: {len(bad)}")
for b in bad[:20]:
    print("  ", *b)
xz_guids = defaultdict(set)
for r in rows:
    xz_guids[r["account"]].add(r["guid"])
print("== live mailbox entries pointing at xz data (incl. copies in several mailboxes)")
for acct in sorted(xz_guids):
    n = sum(len(live[acct][g]) for g in xz_guids[acct] if g in live[acct])
    mbx = Counter(m for g in xz_guids[acct] for m, _ in live[acct].get(g, []))
    print(f"  {acct}: {n}  " + ", ".join(f"{m}={c}" for m, c in mbx.most_common(6)))
