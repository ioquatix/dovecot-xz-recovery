#!/usr/bin/env bash
# Maintenance window wrapper: repair xz-compressed mdbox messages for a list of accounts.
# Run as root on the mail server.
#
#   xzfix_maintenance.sh --accounts ACCOUNTS.tsv --base DIR --maint-config dovecot-maint.conf \
#                        [--mail-fs /srv/mail] [--min-free-gb 20] [--no-verify]
#
# ACCOUNTS.tsv: one "user<TAB>mail_home" per line (mail_home contains the mdbox directory).
#
#   1. Postfix: defer the "dovecot" transport (mail is still accepted and queued)
#   2. Stop Dovecot, start a private maintenance instance (no IMAP, private sockets)
#   3. xzfix_account.sh [--verify] for each account
#   4. ALWAYS (trap): stop the maintenance instance, start Dovecot, lift the deferral, flush queue
#
# Adjust the Postfix transport name ("dovecot") and service names to your setup.
set -uo pipefail

ACCOUNTS= BASE= MAINT= MAIL_FS=/srv/mail MIN_FREE=20 VERIFY=--verify TRANSPORT=dovecot
while [ $# -gt 0 ]; do
  case "$1" in
    --accounts) ACCOUNTS=$2; shift 2;; --base) BASE=$2; shift 2;; --maint-config) MAINT=$2; shift 2;;
    --mail-fs) MAIL_FS=$2; shift 2;; --min-free-gb) MIN_FREE=$2; shift 2;; --no-verify) VERIFY=; shift;;
    --transport) TRANSPORT=$2; shift 2;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
[ -n "$ACCOUNTS" ] && [ -n "$BASE" ] && [ -n "$MAINT" ] || {
  echo "usage: $0 --accounts ACCOUNTS.tsv --base DIR --maint-config CONF [--mail-fs PATH] [--min-free-gb N] [--no-verify]" >&2; exit 2; }

S=$(cd "$(dirname "$0")" && pwd)
RUN=$BASE/run-$(date -u +%Y%m%d-%H%M)
mkdir -p "$RUN"; chmod 700 "$RUN"
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$RUN/maintenance.log"; }
MAINT_BASE_DIR=$(doveconf -c "$MAINT" -h base_dir 2>/dev/null)

restore() {
  log "RESTORE: stopping maintenance instance, starting dovecot, releasing mail queue"
  local pidfile=$MAINT_BASE_DIR/master.pid pid=
  [ -r "$pidfile" ] && pid=$(cat "$pidfile")
  doveadm -c "$MAINT" stop >/dev/null 2>&1 || true
  for _ in $(seq 1 15); do [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && { log "maintenance instance still running, sending SIGKILL"; kill -9 "$pid"; sleep 1; }
  systemctl start dovecot && log "dovecot: $(systemctl is-active dovecot)"
  postconf -X defer_transports && postfix reload >/dev/null 2>&1 && log "postfix: defer_transports removed"
  postqueue -f && log "postfix: queue flushed ($(postqueue -p | tail -1))"
}

# --- preflight (nothing changes if this fails) ---
for f in xzfix_account.sh rewrite_mdbox_xz.py imap_snapshot.py compare_snapshots.py; do
  [ -r "$S/$f" ] || { log "missing $S/$f"; exit 1; }
done
[ -r "$ACCOUNTS" ] || { log "cannot read $ACCOUNTS"; exit 1; }
doveconf -c "$MAINT" -n >/dev/null 2>&1 || { log "maintenance config invalid"; exit 1; }
[ -n "$MAINT_BASE_DIR" ] && [ "$MAINT_BASE_DIR" != "$(doveconf -h base_dir)" ] || {
  log "maintenance config must set a private base_dir"; exit 1; }
doveadm help 2>&1 | grep -q xzfix || { log "xzfix doveadm plugin not loaded"; exit 1; }
avail=$(df --output=avail -B1G "$MAIL_FS" | tail -1 | tr -d ' ')
[ "$avail" -ge "$MIN_FREE" ] || { log "only ${avail}G free on $MAIL_FS, need ${MIN_FREE}G"; exit 1; }
probe_user=$(awk -F'\t' 'NF>=2 && $1 !~ /^#/ {print $1; exit}' "$ACCOUNTS")
log "preflight OK (${avail}G free), run dir $RUN"

trap restore EXIT

# --- maintenance on ---
postconf -e "defer_transports = $TRANSPORT" && postfix reload >/dev/null 2>&1 && log "postfix: deferring $TRANSPORT transport"
systemctl stop dovecot && log "dovecot: stopped"
dovecot -c "$MAINT" </dev/null >/dev/null 2>&1 && sleep 3
doveadm -c "$MAINT" user "$probe_user" >/dev/null 2>&1 || { log "maintenance instance not answering user lookups"; exit 1; }
log "maintenance instance running"

# --- repair ---
failed=()
while IFS=$'\t' read -r u h; do
  [ -z "$u" ] || [ "${u#\#}" != "$u" ] && continue
  log "== $u"
  if "$S/xzfix_account.sh" --user "$u" --home "$h" --work "$RUN/$u" --config "$MAINT" $VERIFY >/dev/null 2>&1; then
    log "$u: OK"
  else
    log "$u: FAILED (see $RUN/$u/run.log)"; failed+=("$u")
  fi
  grep -E 'converted records|sizes reset|errors before|problems' "$RUN/$u/run.log" | sed -E 's/^\[[0-9:]+\] [^:]+: /   /' | tee -a "$RUN/maintenance.log"
done < "$ACCOUNTS"

log "repair finished: ${#failed[@]} account(s) failed${failed:+: ${failed[*]}}"
[ ${#failed[@]} -eq 0 ]
