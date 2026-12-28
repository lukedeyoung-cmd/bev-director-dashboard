#!/usr/bin/env bash
# Pause-resilient daily scheduler for the hosted sandbox.
#
# The sandbox has no cron daemon that survives pause/wake, so this loop runs
# alongside the app (started by start_hosted.sh) and re-evaluates every minute:
# each job fires once per America/Chicago calendar day, at or after its slot
# time. If the sandbox is asleep at the slot, the job runs on the next wake —
# data lands late rather than never. State files record the last fired date so
# a restart never double-runs a day.
#
# Slots follow the existing scripts' documented crontab times:
#   R365 04:30 CT, Toast 06:15 CT (R365 first so costs are fresh for digest).

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${SYNC_STATE_DIR:-$APP_DIR/logs}"
mkdir -p "$STATE_DIR"

# Singleton guard: the wake path may restart this loop while an old instance
# is still alive; the lock ensures only one scheduler ever fires jobs.
LOCK_FILE="$STATE_DIR/scheduler.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "scheduler: another instance holds the lock; exiting."
    exit 0
fi

R365_AT="${NIGHTLY_SYNC_R365_AT:-04:30}"
TOAST_AT="${NIGHTLY_SYNC_TOAST_AT:-06:15}"

now_hm() { TZ=America/Chicago date +%H:%M; }
today() { TZ=America/Chicago date +%F; }

fire_when_due() {  # name slot state_file
    local name="$1" slot="$2" state_file="$3"
    local state
    state="$(cat "$state_file" 2>/dev/null || true)"
    if [ "$state" = "$(today)" ]; then
        return
    fi
    if [[ "$(now_hm)" < "$slot" ]]; then
        return
    fi
    echo "$(date -Is) scheduler: firing $name (slot $slot)"
    if "$APP_DIR/scripts/nightly_sync.sh" >> "$STATE_DIR/nightly_sync.log" 2>&1; then
        echo "$(today)" > "$state_file"
    else
        # Job failed; do not mark the day done so the next wake retries.
        echo "$(date -Is) scheduler: $name failed; will retry"
    fi
}

while true; do
    # R365 first, then Toast — nightly_sync.sh enforces the order.
    fire_when_due r365 "$R365_AT" "$STATE_DIR/last_r365"
    fire_when_due toast "$TOAST_AT" "$STATE_DIR/last_toast"
    sleep 60
done
