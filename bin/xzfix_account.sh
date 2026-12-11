#!/usr/bin/env bash
# Fix one Dovecot mdbox account whose messages are stored xz-compressed (unreadable in Dovecot 2.4).
#
#   xzfix_account.sh --user USER --home MAIL_HOME --work WORKDIR [--config dovecot.conf] [--verify]
#
# Steps (UIDs, flags, folders are preserved):
#   1. [--verify] IMAP snapshot before
#   2. rewrite_mdbox_xz.py --apply : xz records -> gzip, originals copied to WORKDIR/originals
#   3. doveadm force-resync '*'    : rebuild the mdbox map for the new record offsets
#   4. doveadm xzfix vsize-reset   : clear stale sizes/cache for every converted message
#                                    (needs lib10_doveadm_xzfix_plugin.so installed)
#   5. [--verify] IMAP snapshot after + comparison (fails if anything differs)
set -uo pipefail

USER_= HOME_= WORK= CONF= VERIFY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --user) USER_=$2; shift 2;; --home) HOME_=$2; shift 2;; --work) WORK=$2; shift 2;;
    --config) CONF=$2; shift 2;; --verify) VERIFY=1; shift;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
[ -n "$USER_" ] && [ -n "$HOME_" ] && [ -n "$WORK" ] || { echo "usage: $0 --user U --home H --work W [--config C] [--verify]" >&2; exit 2; }

HERE=$(cd "$(dirname "$0")" && pwd)
STORAGE="$HOME_/mail.mdbox/storage"
C=(); [ -n "$CONF" ] && C=(-c "$CONF")
mkdir -p "$WORK"; chmod 700 "$WORK"
log() { echo "[$(date -u +%H:%M:%S)] $USER_: $*" | tee -a "$WORK/run.log"; }
fail=0

snapshot() {
  python3 -I "$HERE/imap_snapshot.py" --user "$USER_" ${CONF:+--config "$CONF"} \
    --imap-log "$WORK/imap-$1.log" "$WORK/$1.tsv" | tee -a "$WORK/run.log"
}

[ -d "$STORAGE" ] || { log "no storage dir $STORAGE"; exit 1; }
[ "$VERIFY" = 1 ] && { log "step 1: snapshot before"; snapshot before; }

log "step 2: rewrite xz records"
python3 -I "$HERE/rewrite_mdbox_xz.py" "$STORAGE" --apply --backup-dir "$WORK/originals" \
  --report "$WORK/report.tsv" > "$WORK/rewrite.log" 2>&1 || { fail=1; log "rewrite reported errors (failed files were left untouched)"; }
grep -E '^summary|ERROR' "$WORK/rewrite.log" | tee -a "$WORK/run.log"
converted=$(($(wc -l < "$WORK/report.tsv") - 1))
log "converted records: $converted ($(cut -f3 "$WORK/report.tsv" | grep -c truncated) truncated)"

if [ "$converted" -gt 0 ]; then
  log "step 3: force-resync"
  doveadm "${C[@]}" force-resync -u "$USER_" '*' > "$WORK/resync.log" 2>&1 || { fail=1; log "force-resync failed"; }

  log "step 4: reset stored sizes of converted messages"
  doveadm "${C[@]}" -f tab fetch -u "$USER_" 'mailbox uid guid' all > "$WORK/index.tsv" 2>>"$WORK/resync.log"
  python3 -I - "$WORK/report.tsv" "$WORK/index.tsv" > "$WORK/targets.tsv" <<'PY'
import csv, sys, collections
conv = {r["guid"] for r in csv.DictReader(open(sys.argv[1]), delimiter="\t")}
by = collections.defaultdict(list)
for r in csv.DictReader(open(sys.argv[2]), delimiter="\t"):
    if r["guid"] in conv:
        by[r["mailbox"]].append(r["uid"])
for m, uids in sorted(by.items()):
    print(m + "\t" + ",".join(uids))
PY
  total=0
  expected=$(cut -f2 "$WORK/targets.tsv" | tr ',' '\n' | grep -c .)
  while IFS=$'\t' read -r mbx uids; do
    out="$WORK/vsize-reset.$(echo "$mbx" | tr -c 'A-Za-z0-9._\n-' '_').tsv"
    if ! doveadm "${C[@]}" -f tab xzfix vsize-reset -u "$USER_" mailbox "$mbx" uid "$uids" \
         > "$out" 2>>"$WORK/vsize-reset.err"; then
      fail=1; log "vsize-reset failed for $mbx"
    fi
    total=$((total + $(grep -c $'\treset$' "$out")))
  done < "$WORK/targets.tsv"
  log "sizes reset for $total of $expected mailbox entries"
  [ "$total" -eq "$expected" ] || { fail=1; log "vsize-reset count mismatch"; }
fi

if [ "$VERIFY" = 1 ]; then
  log "step 5: snapshot after + compare"
  snapshot after
  python3 -I "$HERE/compare_snapshots.py" "$WORK/before.tsv" "$WORK/after.tsv" "$WORK/report.tsv" \
    | tee "$WORK/compare.txt" | tee -a "$WORK/run.log" | head -20
  [ "${PIPESTATUS[0]}" -eq 0 ] || fail=1
fi

log "done (status: $([ $fail = 0 ] && echo OK || echo FAILED))"
exit $fail
