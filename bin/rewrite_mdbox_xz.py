#!/usr/bin/env python3
"""Rewrite Dovecot mdbox storage files, re-compressing xz message records as gzip.

Dovecot 2.4 dropped xz support, so messages stored xz-compressed can no longer be read.
This tool rewrites each affected m.* file record by record:

  * gzip / plain records          -> copied byte-for-byte
  * xz records (complete)         -> decompressed, re-compressed with gzip; header size updated
  * xz records (truncated stream) -> everything recoverable is kept, gzip-compressed; the
                                     metadata physical (Z) / virtual (V) sizes are corrected

Record layout (dbox v2, file header "2 M<hdr size hex> C<create stamp hex>\\n"):
  header   : b"\\x01\\x02N" + spaces + 16 hex digits (stored size) + b"\\n"   (M bytes)
  data     : <stored size> bytes
  metadata : b"\\n\\x01\\x03\\n" + b"<K><value>\\n"... + b"\\n"

After rewriting, offsets inside the files change, so Dovecot's map index must be rebuilt
with `doveadm force-resync -u <user> '*'` (mdbox storage rebuild). UIDs are kept.

Default is a dry run (writes and verifies temp files, then deletes them). With --apply the
original file is first preserved in --backup-dir (hard link if on the same filesystem,
otherwise a copy), and the verified temp file replaces it atomically (same owner, mode
and mtime).
"""
import argparse
import gzip
import hashlib
import lzma
import os
import re
import shutil
import sys

XZ_MAGIC = b"\xfd7zXZ\x00"
REC_MAGIC = b"\x01\x02N"
META_MAGIC = b"\n\x01\x03\n"


class ParseError(Exception):
    pass


def crlf(data: bytes) -> bytes:
    return re.sub(rb"(?<!\r)\n", b"\r\n", data)


def parse_file(data: bytes):
    """Return (file_header_bytes, header_size, [record dicts])."""
    nl = data.find(b"\n")
    if nl < 0 or not data.startswith(b"2 "):
        raise ParseError("not a dbox v2 file")
    file_header = data[:nl + 1]
    m = re.search(rb"\bM([0-9a-fA-F]+)\b", file_header)
    if not m:
        raise ParseError("no M (header size) in file header")
    hs = int(m.group(1), 16)
    pos = nl + 1
    records = []
    while pos < len(data):
        hdr = data[pos:pos + hs]
        if len(hdr) != hs or not hdr.startswith(REC_MAGIC) or not hdr.endswith(b"\n"):
            raise ParseError(f"bad record header at offset {pos}: {hdr[:40]!r}")
        size = int(hdr[hs - 17:hs - 1], 16)
        body_start = pos + hs
        body_end = body_start + size
        if data[body_end:body_end + 4] != META_MAGIC:
            raise ParseError(f"missing metadata magic after record at {pos} (size {size})")
        mpos = body_end + 4
        meta_lines = []
        while True:
            e = data.find(b"\n", mpos)
            if e < 0:
                raise ParseError(f"unterminated metadata for record at {pos}")
            line = data[mpos:e]
            mpos = e + 1
            if line == b"":
                break
            meta_lines.append(line)
        meta = {l[:1]: l[1:] for l in meta_lines}
        records.append({
            "offset": pos, "header": hdr, "body": data[body_start:body_end],
            "meta_lines": meta_lines, "guid": meta.get(b"G", b"").decode(),
            "end": mpos,
        })
        pos = mpos
    return file_header, hs, records


def xz_decompress_partial(body: bytes):
    """Return (raw bytes, complete: bool)."""
    d = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
    out = bytearray()
    for i in range(0, len(body), 65536):
        try:
            out += d.decompress(body[i:i + 65536])
        except lzma.LZMAError:
            return bytes(out), False
    return bytes(out), d.eof


def build_record(hs, header, body, meta_lines):
    new_header = header[:hs - 17] + b"%016X" % len(body) + b"\n"
    return new_header + body + META_MAGIC + b"".join(l + b"\n" for l in meta_lines) + b"\n"


def process_file(path, args, report):
    data = open(path, "rb").read()
    file_header, hs, records = parse_file(data)
    if not any(r["body"].startswith(XZ_MAGIC) for r in records):
        return "no-xz"

    out = bytearray(file_header)
    expected = []  # (guid, kind) for verification
    for r in records:
        if not r["body"].startswith(XZ_MAGIC):
            out += data[r["offset"]:r["end"]]  # byte-for-byte copy
            expected.append((r["guid"], "copy", hashlib.sha256(data[r["offset"]:r["end"]]).hexdigest(), None))
            continue
        raw, complete = xz_decompress_partial(r["body"])
        meta = list(r["meta_lines"])
        status = "complete"
        old = {l[:1]: l[1:] for l in meta}
        if not complete:
            status = "truncated"
            meta = [(b"Z%x" % len(raw)) if l[:1] == b"Z" else
                    (b"V%x" % len(crlf(raw))) if l[:1] == b"V" else l for l in meta]
        elif b"Z" in old and int(old[b"Z"], 16) != len(raw):
            status = "complete-size-mismatch"
        gz = gzip.compress(raw, compresslevel=6, mtime=0)
        out += build_record(hs, r["header"], gz, meta)
        expected.append((r["guid"], "xz", hashlib.sha256(raw).hexdigest(), raw))
        report.write("\t".join([path, r["guid"], status, str(len(r["body"])), str(len(gz)), str(len(raw)),
                                (old.get(b"V", b"") or b"").decode(), "%x" % len(crlf(raw)),
                                hashlib.sha256(crlf(raw)).hexdigest()]) + "\n")

    # verify the new file before it is ever used
    _, hs2, new_records = parse_file(bytes(out))
    if hs2 != hs or len(new_records) != len(records):
        raise ParseError("verification: record count / header size changed")
    for nr, (guid, kind, digest, raw) in zip(new_records, expected):
        if nr["guid"] != guid:
            raise ParseError(f"verification: GUID order changed ({nr['guid']} != {guid})")
        if kind == "copy":
            if hashlib.sha256(bytes(out[nr["offset"]:nr["end"]])).hexdigest() != digest:
                raise ParseError(f"verification: copied record {guid} differs")
        elif gzip.decompress(nr["body"]) != raw:
            raise ParseError(f"verification: gzip round-trip failed for {guid}")

    tmp = path + ".xzfix.tmp"
    with open(tmp, "wb") as f:
        f.write(out)
        f.flush()
        os.fsync(f.fileno())
    if not args.apply:
        os.unlink(tmp)
        return f"would-rewrite ({sum(1 for e in expected if e[1] == 'xz')} xz records, {len(data)} -> {len(out)} bytes)"

    st = os.stat(path)
    os.makedirs(args.backup_dir, exist_ok=True)
    backup = os.path.join(args.backup_dir, os.path.basename(path))
    try:
        # Same filesystem: keep the original inode via a hard link (no copy needed). The new
        # content is a separate file that replaces the directory entry, so the link keeps
        # pointing at the untouched original.
        os.link(path, backup)
    except OSError:
        shutil.copy2(path, backup)
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o7777)
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, path)
    dfd = os.open(os.path.dirname(path), os.O_RDONLY)
    os.fsync(dfd)
    os.close(dfd)
    return f"rewritten ({sum(1 for e in expected if e[1] == 'xz')} xz records, {len(data)} -> {len(out)} bytes)"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("storage_dir", help="…/mail.mdbox/storage")
    ap.add_argument("--apply", action="store_true", help="actually replace files (default: dry run)")
    ap.add_argument("--backup-dir", help="where originals are copied before replacement (required with --apply)")
    ap.add_argument("--report", required=True, help="TSV report of every converted xz record")
    args = ap.parse_args()
    if args.apply and not args.backup_dir:
        ap.error("--apply requires --backup-dir")

    files = sorted((os.path.join(args.storage_dir, f) for f in os.listdir(args.storage_dir)
                    if re.fullmatch(r"m\.\d+", f)), key=lambda p: int(p.rsplit(".", 1)[1]))
    counts = {}
    failures = 0
    with open(args.report, "w") as report:
        report.write("file\tguid\tstatus\txz_bytes\tgz_bytes\traw_bytes\told_V\tnew_V\tsha256_crlf\n")
        for path in files:
            try:
                result = process_file(path, args, report)
            except Exception as exc:
                failures += 1
                result = f"ERROR {exc}"
                tmp = path + ".xzfix.tmp"
                if os.path.exists(tmp):
                    os.unlink(tmp)
            key = result.split(" ")[0]
            counts[key] = counts.get(key, 0) + 1
            if key != "no-xz":
                print(f"{os.path.basename(path)}: {result}", flush=True)
    print("summary:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
