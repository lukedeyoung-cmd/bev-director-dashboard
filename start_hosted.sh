#!/bin/bash
# Canonical hosted startup for the Obvious project sandbox (registered flow,
# port 8201). The wake path reruns this script under tmux session svc-8201, so
# it must be idempotent and fast: ensure Postgres, apply migrations, start the
# nightly scheduler loop, then exec gunicorn.
#
# Sandbox-specific paths (pgdata, .hosted_secret) are parameterized with
# defaults matching the deployed instance. Credentials for the sync jobs come
# from the app's .env (gitignored, populated at deploy time) — never committed.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOSTED_PGDATA="${HOSTED_PGDATA:-/home/user/work/pgdata}"

export PATH="/usr/lib/postgresql/17/bin:$PATH"
if ! pg_isready -h 127.0.0.1 -p 5432 >/dev/null; then
    pg_ctl -D "$HOSTED_PGDATA" -l /home/user/work/pg.log \
        -o "-p 5432 -c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp" start
fi
sleep 1

export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://bev:bev@127.0.0.1:5432/bev}"
export SECRET_KEY="${SECRET_KEY:-$(cat "$APP_DIR/.hosted_secret")}"
export SESSION_COOKIE_SECURE="${SESSION_COOKIE_SECURE:-false}"

cd "$APP_DIR"

# Migrations are idempotent (alembic no-ops at head) and keep wake restarts
# safe across schema changes.
.venv/bin/alembic upgrade head

# Credentials for the scheduler's CLI jobs: source the deploy-time .env
# (Flask's CLI also loads it via python-dotenv). Never log or echo it.
if [ -f "$APP_DIR/.env" ]; then
    set -a
    . "$APP_DIR/.env"
    set +a
fi

mkdir -p "$APP_DIR/logs"
# flock inside scheduler.sh guards against a surviving pre-wake instance.
"$APP_DIR/scripts/scheduler.sh" >> "$APP_DIR/logs/scheduler.log" 2>&1 &

exec .venv/bin/gunicorn -w 2 -b 127.0.0.1:8201 wsgi:app
