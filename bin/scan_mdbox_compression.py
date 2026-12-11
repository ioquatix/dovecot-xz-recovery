#!/usr/bin/env python3
"""Read-only inventory of how every message in Dovecot mdbox storage files is stored.

For each mdbox storage file (<root>/<layout>/<mdbox-dir>/storage/m.*):
  * run `doveadm dump` to get each message record (offset, stored size, GUID, ...)
  * read the first bytes of the message body (offset + msg_header_size)
  * classify by magic number: gz, xz, bz2, zstd, lz4, or plain

Writes:
  <outdir>/messages.tsv   one row per NON-gz/plain message (candidates needing attention)
  <outdir>/summary.txt    counts per account and compression type
Never writes to the mail store.

Layouts:
  domain/user : <root>/<domain>/<user>/<mdbox-dir>   -> account "user@domain"  (default)
  user        : <root>/<user>/<mdbox-dir>            -> account "user"
"""
import argparse
import glob
import os
import re
import subprocess
from collections import Counter, defaultdict

MAGICS = [
    ("xz", b"\xfd7zXZ\x00"),
    ("gz", b"\x1f\x8b"),
    ("bz2", b"BZh"),
    ("zstd", b"\x28\xb5\x2f\xfd"),
    ("lz4", b"Dovecot-LZ4\r\x2a\x9b\xc5"),
]


def classify(head: bytes) -> str:
    for name, magic in MAGICS:
        if head.startswith(magic):
            if name == "bz2" and not (len(head) > 3 and head[3:4].isdigit()):
                continue
            return name
    return "plain"


def parse_dump(text: str):
    header_size = None
    m = re.search(r"^file\.msg_header_size = (\d+)", text, re.M)
    if m:
        header_size = int(m.group(1))
    records = []
    for block in re.split(r"\n(?=offset \d+:)", text):
        mo = re.match(r"offset (\d+):", block)
        if not mo:
            continue
        rec = {"offset": int(mo.group(1))}
        for key, val in re.findall(r"^msg\.([\w-]+) = (.*)$", block, re.M):
            rec[key] = val
        records.append(rec)
    return header_size, records


def find_storage_files(root, layout, mdbox_dir):
    depth = ["*", "*"] if layout == "domain/user" else ["*"]
    pattern = os.path.join(root, *depth, mdbox_dir, "storage", "m.*")
    for path in sorted(glob.glob(pattern)):
        if not re.fullmatch(r"m\.\d+", os.path.basename(path)):
            continue
        home = os.path.dirname(os.path.dirname(os.path.dirname(path)))
        if layout == "domain/user":
            account = f"{os.path.basename(home)}@{os.path.basename(os.path.dirname(home))}"
        else:
            account = os.path.basename(home)
        yield account, path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir")
    ap.add_argument("--root", default="/srv/mail", help="mail root (default: /srv/mail)")
    ap.add_argument("--layout", choices=["domain/user", "user"], default="domain/user")
    ap.add_argument("--mdbox-dir", default="mail.mdbox", help="mdbox directory inside each home (default: mail.mdbox)")
    ap.add_argument("--config", help="dovecot.conf for doveadm (default: system config)")
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)
    doveadm = ["doveadm"] + (["-c", args.config] if args.config else [])
    files = list(find_storage_files(args.root, args.layout, args.mdbox_dir))
    counts = defaultdict(Counter)
    errors = []
    with open(os.path.join(args.outdir, "messages.tsv"), "w") as out:
        out.write("account\tfile\toffset\tbody_offset\tstored_size\tvirtual_size\ttype\tguid\treceived\torig_mailbox\n")
        for i, (account, path) in enumerate(files, 1):
            try:
                dump = subprocess.run(doveadm + ["dump", path], capture_output=True, text=True,
                                      errors="replace", timeout=600)
                header_size, records = parse_dump(dump.stdout)
                if header_size is None or (not records and os.path.getsize(path) > 64):
                    errors.append(f"{path}: could not parse dump (rc={dump.returncode}) {dump.stderr.strip()[:200]}")
                    continue
                with open(path, "rb") as fh:
                    for rec in records:
                        body = rec["offset"] + header_size
                        fh.seek(body)
                        kind = classify(fh.read(16))
                        counts[account][kind] += 1
                        if kind not in ("gz", "plain"):
                            out.write("\t".join(str(x) for x in (
                                account, path, rec["offset"], body, rec.get("size", ""),
                                rec.get("virtual-size", ""), kind, rec.get("guid", ""),
                                rec.get("received", ""), rec.get("orig-mailbox", ""))) + "\n")
            except Exception as exc:  # keep going; report at the end
                errors.append(f"{path}: {exc!r}")
            if i % 500 == 0:
                print(f"progress: {i}/{len(files)} files", flush=True)

    with open(os.path.join(args.outdir, "summary.txt"), "w") as s:
        total = Counter()
        for account in sorted(counts):
            s.write(f"{account}: " + ", ".join(f"{k}={v}" for k, v in sorted(counts[account].items())) + "\n")
            total.update(counts[account])
        s.write("TOTAL: " + ", ".join(f"{k}={v}" for k, v in sorted(total.items())) + "\n")
        s.write(f"files scanned: {len(files)}, errors: {len(errors)}\n")
        for e in errors:
            s.write("ERROR " + e + "\n")
    print(open(os.path.join(args.outdir, "summary.txt")).read())


if __name__ == "__main__":
    main()
