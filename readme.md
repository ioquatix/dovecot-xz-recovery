# Dovecot xz Recovery

Tools to recover mail stored **xz-compressed** in Dovecot **mdbox** storage, which became unreadable after upgrading to **Dovecot 2.4** (xz/lzma support was removed from the compression plugin).

The repair is done **in place** and preserves **folders, UIDs, UIDVALIDITY, GUIDs and flags**, so mail clients see no changes other than previously broken messages starting to work. Nothing needs to be re-downloaded.

## Symptoms

If you used `zlib_save = xz` (or similar) with Dovecot 2.3 and have since upgraded to 2.4, you may see:

```
imap(user@example.com): Error: Mailbox INBOX: UID 13189: Deleting corrupted cache record:
  Broken virtual size in mailbox INBOX: read(/srv/mail/example.com/user/mail.mdbox/storage/m.479):
  FETCH BODY[] got too little data: 1091 vs 1741
imap(user@example.com): Disconnected: FETCH failed ...
```

  - Clients disconnect on affected messages and often retry in a loop, flooding the logs (we saw thousands of errors per hour, enough to rotate a 500 MB journal in days).
  - Worse, some messages are served **"successfully" as raw compressed bytes**, so clients may cache garbage.
  - Only messages that clients actively fetch show up in the logs. The real number is usually much larger; in our case the logs showed 12, the scan found **51,108**.

Dovecot 2.4 still reads gzip, bzip2, lz4 and zstd; only xz is affected.

## How it works

| Step | Tool | Changes data? |
|---|---|---|
| 1. Inventory every message in every storage file by compression type | `bin/scan_mdbox_compression.py` | no |
| 2. Check which xz messages are live and that they decompress | `bin/validate_xz.py` | no |
| 3. Rewrite each storage file with xz records re-compressed as gzip | `bin/rewrite_mdbox_xz.py` | **yes** (originals kept) |
| 4. Rebuild the mdbox map for the new record offsets | `doveadm force-resync -u USER '*'` | index only |
| 5. Reset stale stored sizes of every converted message | `doveadm xzfix vsize-reset` (plugin) | index only |
| (verify) IMAP snapshot before/after and compare | `bin/imap_snapshot.py`, `bin/compare_snapshots.py` | no |

`bin/xzfix_account.sh` runs steps 3–5 (plus verification) for one account; `bin/xzfix_maintenance.sh` wraps a whole maintenance window (stop Dovecot, run a private maintenance instance, fix all accounts, always restore services).

### The converter

An mdbox storage file (`m.N`) is a sequence of records:

```
header   : "\x01\x02N" + spaces + 16 hex digits (stored size) + "\n"     (file header M=… bytes)
data     : <stored size> bytes (xz / gzip / plain …)
metadata : "\n\x01\x03\n" + "<K><value>\n" … + "\n"     (Z=physical size, V=virtual size, G=GUID, …)
```

`rewrite_mdbox_xz.py` copies gzip/plain records **byte for byte**, re-compresses xz records as gzip and updates only the size field. Every rewritten file is re-parsed and verified (record count, GUID order, byte-identical copies, gzip round trip) **before** it atomically replaces the original. Originals are preserved in a backup directory (hard links when on the same filesystem, so no extra copy).

### The stale `vsize` pitfall (why the plugin exists)

Rewriting the files and running `force-resync` is **not enough**. Dovecot 2.4 stores each message's virtual size in a per-message index extension (`vsize`). For messages it previously served as raw xz bytes, that value was computed from the garbage, and is **smaller** than the real message. Dovecot only detects a stored size that is too *large* ("got too little data"); one that is too small is trusted, and IMAP silently serves the message **truncated** at the stale size.

Neither `doveadm force-resync` nor `doveadm mailbox cache remove` clears it (the latter only drops the cache pointer). The only code path that does is `mail_set_cache_corrupted(mail, MAIL_FETCH_VIRTUAL_SIZE, …)`, which is what Dovecot itself calls when it detects a wrong size. The included doveadm plugin exposes exactly that:

```
doveadm xzfix vsize-reset -u USER mailbox INBOX uid 1,5,9
```

For each matching message it zeroes the `vsize` extension (via `mail_set_cache_corrupted`) and drops the cache record, so sizes and MIME structure are recomputed from the real content on next access. In our rehearsal, skipping this step left 27 of 2,319 converted messages truncated over IMAP.

### Truncated xz streams

A small number of records (28 of 51,108 for us, all from September–October 2020) were **truncated when they were originally written**: the stored size is an exact multiple of 64 KiB and the xz stream has no end marker, apparently a bug in the Dovecot xz writer of the time. Backups contain the same bytes. The converter keeps everything recoverable (typically all headers and text, with the end of the last attachment missing), and corrects the record's `Z`/`V` sizes so Dovecot serves it cleanly. `bin/inspect_xz_failures.py` and `bin/export_damaged.py` report and export these messages so you can see what was lost.

## Requirements

  - Dovecot **2.4** with **mdbox** storage (tested with 2.4.5 on Arch Linux).
  - Python 3, `xz`/`lzma` support in Python (standard).
  - A C compiler and the Dovecot development headers (`/usr/include/dovecot`) to build the plugin.
  - Root access on the mail server, and enough free space to keep the preserved originals next to the rewritten files: roughly the total size of the affected storage files (the scan tells you which files), plus a margin in case gzip is larger than xz for your mail. In our case 10.5 GB of affected files needed about 10 GB of extra space.

## Usage

### 1. Scan (read-only)

```bash
python3 -I bin/scan_mdbox_compression.py /root/xz-recovery/scan --root /srv/mail --layout domain/user
python3 -I bin/validate_xz.py /root/xz-recovery/scan
python3 -I bin/inspect_xz_failures.py /root/xz-recovery/scan     # truncated records, if any
python3 -I bin/export_damaged.py /root/xz-recovery/scan          # optional: export them to .txt
```

`summary.txt` lists counts per account; `xz_validated.tsv` shows which xz messages are live and whether they decompress.

### 2. Build and install the plugin

```bash
cd plugin && make && sudo make install
doveadm help | grep xzfix        # -> xzfix vsize-reset
```

The plugin must be rebuilt for each Dovecot version.

### 3. Rehearse on a copy (strongly recommended)

Restore the affected accounts from backup into a scratch directory and run the full procedure against an unprivileged test instance (`examples/dovecot-test.conf`):

```bash
bin/xzfix_account.sh --user user@example.com --home $W/mail/user@example.com \
  --work $W/rehearsal/user@example.com --config $W/dovecot.conf --verify
```

`--verify` takes an IMAP snapshot of every message (folder, UIDVALIDITY, UID, GUID, flags, SHA-256 of `BODY[]`) before and after, and fails unless untouched messages are byte-identical, converted messages match their decompressed originals, and nothing else changed.

### 4. Production

Stop clients and deliveries while the storage is rewritten. `bin/xzfix_maintenance.sh` does this:

  - Postfix keeps accepting mail but defers the local delivery transport (`defer_transports = dovecot`), so nothing bounces.
  - Dovecot is stopped and a **maintenance instance** (`examples/dovecot-maint.conf`: same config, `protocols =`, private `base_dir`) provides user lookups to doveadm only; dovecot-lda cannot reach it.
  - Each account is fixed (and verified, unless `--no-verify`).
  - A trap **always** stops the maintenance instance, starts Dovecot, lifts the deferral and flushes the queue, even on failure.

```bash
sudo bin/xzfix_maintenance.sh --accounts accounts.tsv --base /root/xz-recovery \
  --maint-config /root/xz-recovery/dovecot-maint.conf --mail-fs /srv/mail
```

`accounts.tsv` contains `user<TAB>mail_home` per line (see `examples/accounts.tsv`). Afterwards, re-run the scan: it should report `xz=0`.

As a guide: 51,108 xz messages across 6 accounts (185,172 messages, ~25 GB) took 65 minutes including full before/after verification on a small VPS.

### Rollback

The original storage files of each account are kept in `<work>/originals/`. To roll back an account: stop Dovecot, copy the originals back over `mail.mdbox/storage/`, start Dovecot and run `doveadm force-resync -u USER '*'`. Delete the originals once you're satisfied.

## Limitations

  - **mdbox only.** sdbox uses the same record format but is untested. Maildir stores each message as a whole xz file and needs a different (simpler) approach.
  - Alternative storage (`mail_alt_path`) is not handled.
  - The plugin is tied to the Dovecot ABI and must be rebuilt per version.
  - Back up first. The tools are careful, but they rewrite mail storage.

## License

The doveadm plugin is derived from Dovecot and licensed under the LGPL-2.1; everything else is MIT. See [license.md](license.md).
