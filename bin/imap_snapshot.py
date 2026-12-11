#!/usr/bin/env python3
"""Read-only IMAP-level snapshot of one Dovecot account, as a mail client would see it.

Runs Dovecot's imap binary in pre-authenticated mode (no network, no login) and records,
for every message in every selectable mailbox:

  mailbox, uidvalidity, uid, guid, flags, status, size, sha256(BODY[])

Only EXAMINE (read-only select) and BODY.PEEK[] are used, so no flags change.
Messages are fetched one at a time; if Dovecot fails or disconnects on a broken message,
the error is recorded and a new session continues with the next one.

usage: imap_snapshot.py --user USER [--config dovecot.conf] [--imap-bin PATH] OUT.tsv
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys


class Session:
    log = subprocess.DEVNULL

    def __init__(self, cmd):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=Session.log)
        self.n = 0
        self.readline()  # greeting (PREAUTH)

    def readline(self):
        line = self.p.stdout.readline()
        if not line:
            raise EOFError("imap process closed the connection")
        return line

    def command(self, text):
        """Send a command; return (tagged_status_line, [ (line_bytes, [literals]) ... ])."""
        self.n += 1
        tag = b"x%d" % self.n
        try:  # write straight to the fd so no buffered data is left to flush on a dead pipe
            os.write(self.p.stdin.fileno(), tag + b" " + text.encode() + b"\r\n")
        except (BrokenPipeError, ValueError, OSError) as exc:
            raise EOFError(f"imap process gone: {exc}")
        untagged = []
        while True:
            line = self.readline()
            literals = []
            while True:
                m = re.search(rb"\{(\d+)\}\r\n$", line)
                if not m:
                    break
                literals.append(self.p.stdout.read(int(m.group(1))))
                line = line + b"<lit>" + self.readline()
            if line.startswith(tag + b" "):
                return line, untagged
            untagged.append((line, literals))

    def close(self):
        for action in (lambda: os.write(self.p.stdin.fileno(), b"z LOGOUT\r\n"),
                       lambda: self.p.stdin.close(), lambda: self.p.stdout.close(),
                       lambda: self.p.kill(), lambda: self.p.wait(timeout=5)):
            try:
                action()
            except Exception:
                pass


def quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", required=True)
    ap.add_argument("--config")
    ap.add_argument("--imap-bin", default="/usr/lib/dovecot/imap")
    ap.add_argument("--imap-log", help="append the imap processes' stderr (Dovecot errors) to this file")
    ap.add_argument("out")
    a = ap.parse_args()
    if a.imap_log:
        Session.log = open(a.imap_log, "ab")
    cfg = ["-c", a.config] if a.config else []
    imap_cmd = [a.imap_bin] + cfg + ["-u", a.user]
    doveadm = ["doveadm"] + cfg

    # GUIDs (from Dovecot's index; works even for unreadable messages)
    guids = {}
    p = subprocess.run(doveadm + ["-f", "tab", "fetch", "-u", a.user, "mailbox uid guid", "all"],
                       capture_output=True, text=True, errors="replace")
    for line in p.stdout.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 3:
            guids[(parts[0], parts[1])] = parts[2]

    s = Session(imap_cmd)
    status, lines = s.command('LIST "" "*"')
    mailboxes = []
    for line, lits in lines:
        m = re.match(rb'\* LIST \(([^)]*)\) (?:"[^"]*"|NIL) (.*)\r\n$', line)
        if not m or b"\\Noselect" in m.group(1):
            continue
        raw = m.group(2)
        if raw == b"<lit>" and lits:
            name = lits[0].decode()
        elif raw.startswith(b'"'):
            name = raw[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\").decode()
        else:
            name = raw.decode()
        mailboxes.append(name)

    total = errors = 0
    with open(a.out, "w") as out:
        out.write("mailbox\tuidvalidity\tuid\tguid\tflags\tstatus\tsize\tsha256\n")
        for mbx in sorted(mailboxes):
            status, lines = s.command(f"EXAMINE {quote(mbx)}")
            uidvalidity = next((re.search(rb"UIDVALIDITY (\d+)", l).group(1).decode()
                                for l, _ in lines if b"UIDVALIDITY" in l), "?")
            status, lines = s.command("UID FETCH 1:* (UID FLAGS)")
            msgs = []
            for l, _ in lines:
                m = re.search(rb"UID (\d+)", l)
                f = re.search(rb"FLAGS \(([^)]*)\)", l)
                if m:
                    msgs.append((m.group(1).decode(), (f.group(1).decode() if f else "")))
            for uid, flags in msgs:
                total += 1
                try:
                    st, lines = s.command(f"UID FETCH {uid} (BODY.PEEK[])")
                    body = next((lits[0] for l, lits in lines if lits), None)
                    if body is None or not st.split(b" ")[1].startswith(b"OK"):
                        raise RuntimeError(st.decode(errors="replace").strip()[:120])
                    row = ("ok", str(len(body)), hashlib.sha256(body).hexdigest())
                except EOFError as exc:
                    errors += 1
                    row = (f"ERROR disconnected: {exc}", "", "")
                    s.close()
                    s = Session(imap_cmd)
                    s.command(f"EXAMINE {quote(mbx)}")
                except Exception as exc:
                    errors += 1
                    row = (f"ERROR {exc}", "", "")
                out.write("\t".join([mbx, uidvalidity, uid, guids.get((mbx, uid), ""), flags, *row]) + "\n")
    s.close()
    print(f"{a.user}: {len(mailboxes)} mailboxes, {total} messages, {errors} fetch errors -> {a.out}")


if __name__ == "__main__":
    main()
