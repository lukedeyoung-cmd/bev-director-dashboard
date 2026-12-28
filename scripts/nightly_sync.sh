#!/usr/bin/env bash
# Nightly ingestion wrapper: R365 first, then Toast.
#
# Order matters: R365 cost data must land before the Toast sales sync so the
# morning digest can join fresh costs to fresh sales. The existing per-source
# scripts (scripts/nightly_r365_sync.sh, scripts/nightly_toast_sync.sh) do the
# actual work; this wrapper adds a singleton lock and per-job logs so the two
# never overlap and failures are attributable.
#
# The hosted sandbox has no cron that survives pause/wake, so scheduling is
# done by scripts/scheduler.sh; on a traditional server, wire this script into
# crontab instead of the two per-source scripts:
#   30 4 * * * APP_DIR=/opt/bev-director-dashboard /opt/bev-director-dashboard/scripts/nightly_sync.sh

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The per-source scripts honor APP_DIR for their own cd; export it so the
# default /opt path never wins.
export APP_DIR
LOG_DIR="${SYNC_LOG_DIR:-$APP_DIR/logs}"
mkdir -p "$LOG_DIR"

# Singleton guard: a second concurrent run exits quietly.
LOCK_FILE="$LOG_DIR/nightly_sync.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "nightly_sync: another run holds the lock; skipping."
    exit 0
fi

# R365 first so costs are fresh for the digest (see D1 of the OD-5 spec).
# Run both even if the first fails (a stale R365 credential must not starve
# Toast sales ingest), but exit non-zero if either failed so alerting fires.
r365_rc=0
"$APP_DIR/scripts/nightly_r365_sync.sh" >> "$LOG_DIR/nightly_r365_sync.log" 2>&1 \
    || r365_rc=$?
if [ "$r365_rc" -eq 0 ]; then
    echo "$(date -Is) r365 sync ok"
else
    echo "$(date -Is) r365 sync FAILED (rc=$r365_rc); continuing to Toast"
fi
toast_rc=0
"$APP_DIR/scripts/nightly_toast_sync.sh" >> "$LOG_DIR/nightly_toast_sync.log" 2>&1 \
    || toast_rc=$?
if [ "$toast_rc" -eq 0 ]; then
    echo "$(date -Is) toast sync ok"
else
    echo "$(date -Is) toast sync FAILED (rc=$toast_rc)"
fi
[ "$r365_rc" -eq 0 ] && [ "$toast_rc" -eq 0 ]
