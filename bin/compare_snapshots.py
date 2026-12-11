#!/usr/bin/env python3
"""Compare IMAP snapshots taken before and after rewrite_mdbox_xz.py.

Pass criteria:
  * identical set of (mailbox, uidvalidity, uid), with identical GUIDs and flags
  * every message NOT converted: readable after, and byte-identical to before
  * every converted message: readable after, and identical to the decompressed original
    (sha256 of CRLF-normalised content from the converter report)
  * no fetch errors after

usage: compare_snapshots.py BEFORE.tsv AFTER.tsv REPORT.tsv [REPORT.tsv ...]
"""
import csv
import sys
from collections import Counter


def load(path):
    rows = {}
    for r in csv.DictReader(open(path), delimiter="\t"):
        rows[(r["mailbox"], r["uidvalidity"], r["uid"])] = r
    return rows


before, after = load(sys.argv[1]), load(sys.argv[2])
converted = {}
for rep in sys.argv[3:]:
    for r in csv.DictReader(open(rep), delimiter="\t"):
        converted[r["guid"]] = r

problems = []
stats = Counter()
for key in sorted(set(before) | set(after)):
    b, a = before.get(key), after.get(key)
    if b is None or a is None:
        problems.append(f"{key}: present only {'after' if b is None else 'before'}")
        continue
    if b["guid"] != a["guid"]:
        problems.append(f"{key}: GUID changed {b['guid']} -> {a['guid']}")
    if b["flags"] != a["flags"]:
        problems.append(f"{key}: flags changed {b['flags']!r} -> {a['flags']!r}")
    if a["status"] != "ok":
        problems.append(f"{key}: unreadable after: {a['status']}")
        continue
    conv = converted.get(a["guid"])
    if conv:
        stats[f"converted-{conv['status']}"] += 1
        if a["sha256"] != conv["sha256_crlf"]:
            problems.append(f"{key}: converted message content mismatch (guid {a['guid']})")
        stats["before-was-broken" if b["status"] != "ok" else "before-was-readable(!)"] += 1
    else:
        stats["untouched"] += 1
        if b["status"] != "ok":
            problems.append(f"{key}: not converted but unreadable before: {b['status']}")
        elif b["sha256"] != a["sha256"]:
            problems.append(f"{key}: untouched message changed content")

print(f"messages before={len(before)} after={len(after)}")
print("errors before:", sum(1 for r in before.values() if r["status"] != "ok"),
      " errors after:", sum(1 for r in after.values() if r["status"] != "ok"))
for k, v in sorted(stats.items()):
    print(f"  {k}: {v}")
print(f"problems: {len(problems)}")
for p in problems[:50]:
    print("  ", p)
sys.exit(1 if problems else 0)
