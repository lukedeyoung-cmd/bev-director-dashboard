#!/usr/bin/env bash
# Nightly OpenTable covers ingestion for the L&SD Beverage Director Dashboard.
#
# Feature-gated: a no-op unless OPENTABLE_ENABLED is set in the environment.
# Pulls reservations updated in the trailing 7-day lastModified window per
# configured venue (OPENTABLE_VENUE_REFS) and re-aggregates daily_covers —
# the overlap is harmless because each day's totals are recomputed.
#
# Production crontab entry (server where the app is deployed):
#   45 4 * * * /opt/bev-director-dashboard/scripts/nightly_opentable_sync.sh >> /var/log/opentable-sync.log 2>&1
#
# Credentials come from the deployment environment (or .env) — never edit
# them into this script.

set -euo pipefail

APP_DIR="${APP_DIR:-/opt/bev-director-dashboard}"
cd "$APP_DIR"

# Use the deployment venv if present, else fall back to PATH.
if [ -x ".venv/bin/flask" ]; then
    FLASK=".venv/bin/flask"
else
    FLASK="flask"
fi

if [ "${OPENTABLE_ENABLED:-false}" != "true" ]; then
    echo "OpenTable ingest is disabled (OPENTABLE_ENABLED not set) — skipping."
    exit 0
fi

"$FLASK" --app wsgi:app opentable-sync-covers --window-days=7
