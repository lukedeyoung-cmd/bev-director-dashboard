"""Environment-driven configuration."""

import os


def _env_flag(name: str, default: str = "true") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _database_url() -> str:
    """Resolve the database URL, normalizing common postgres:// shorthand."""
    url = os.environ.get("DATABASE_URL", "sqlite:///bev-dashboard-dev.sqlite3")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Production serves over TLS (nginx); local HTTP dev opts out via env.
    SESSION_COOKIE_SECURE = _env_flag("SESSION_COOKIE_SECURE")
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 12  # 12 hours

    # --- Toast POS integration -------------------------------------------
    # Org-level machine client; each venue's restaurant GUID is stored on its
    # Venue row (pos_venue_ref). Rotating to L&SD's own client is a config
    # change only — nothing in the pipeline reads anything else.
    TOAST_API_HOST = os.environ.get("TOAST_API_HOST", "https://ws-api.toasttab.com")
    TOAST_CLIENT_ID = os.environ.get("TOAST_CLIENT_ID")
    TOAST_CLIENT_SECRET = os.environ.get("TOAST_CLIENT_SECRET")
    TOAST_REQUESTS_PER_SECOND = float(os.environ.get("TOAST_REQUESTS_PER_SECOND", "4"))
    TOAST_TIMEOUT_SECONDS = float(os.environ.get("TOAST_TIMEOUT_SECONDS", "30"))
    # Default depth for the historical sales backfill (CLI --start overrides).
    TOAST_BACKFILL_DAYS = int(os.environ.get("TOAST_BACKFILL_DAYS", "365"))

    # --- Restaurant 365 OData integration --------------------------------
    # Read-only OData access (Basic auth with the domain-prefixed R365
    # login — the value is used exactly as stored). One login covers all
    # L&SD locations; nothing here writes to R365.
    R365_ODATA_BASE_URL = os.environ.get(
        "R365_ODATA_BASE_URL", "https://odata.restaurant365.net/api/v2/views"
    )
    R365_ODATA_USERNAME = os.environ.get("R365_ODATA_USERNAME")
    R365_ODATA_PASSWORD = os.environ.get("R365_ODATA_PASSWORD")
    R365_REQUESTS_PER_SECOND = float(os.environ.get("R365_REQUESTS_PER_SECOND", "2"))
    R365_TIMEOUT_SECONDS = float(os.environ.get("R365_TIMEOUT_SECONDS", "30"))
    # R365 advises modest queries; 1000-row pages balance request count
    # against response size.
    R365_PAGE_SIZE = int(os.environ.get("R365_PAGE_SIZE", "1000"))

    # --- OpenTable reservations (D7) -------------------------------------
    # Partner API, OAuth2 client credentials (docs.opentable.com). The whole
    # pipeline ships behind this flag until the credential scope is verified
    # live; while disabled, the dashboard renders no covers section at all.
    OPENTABLE_ENABLED = _env_flag("OPENTABLE_ENABLED", "false")
    OPENTABLE_CLIENT_ID = os.environ.get("OPENTABLE_CLIENT_ID")
    OPENTABLE_CLIENT_SECRET = os.environ.get("OPENTABLE_CLIENT_SECRET")
    # Token host; sandbox environment is https://oauth-pp.opentable.com.
    OPENTABLE_AUTH_BASE_URL = os.environ.get(
        "OPENTABLE_AUTH_BASE_URL", "https://oauth.opentable.com"
    )
    # Sync API surface — unverified live; override as live verification finds.
    OPENTABLE_API_BASE_URL = os.environ.get(
        "OPENTABLE_API_BASE_URL",
        "https://sync-api.prod.extranet.opentable.com/api/v1",
    )
    OPENTABLE_RESERVATIONS_PATH = os.environ.get(
        "OPENTABLE_RESERVATIONS_PATH", "/restaurants/{rid}/reservations/updated"
    )
    OPENTABLE_REQUESTS_PER_SECOND = float(os.environ.get("OPENTABLE_REQUESTS_PER_SECOND", "2"))
    OPENTABLE_TIMEOUT_SECONDS = float(os.environ.get("OPENTABLE_TIMEOUT_SECONDS", "30"))
    OPENTABLE_PAGE_SIZE = int(os.environ.get("OPENTABLE_PAGE_SIZE", "500"))
    # Venue code → OpenTable restaurant id, e.g. "diceys:123456,parsons:234567".
    # The only place venue↔OpenTable identity is resolved; venues absent here
    # are skipped (and reported) by the sync, never guessed.
    OPENTABLE_VENUE_REFS = {
        entry.strip().split(":", 1)[0].strip(): entry.strip().split(":", 1)[1].strip()
        for entry in os.environ.get("OPENTABLE_VENUE_REFS", "").split(",")
        if entry.strip() and ":" in entry
    }

    # --- SendGrid digest email ---------------------------------------------
    # Daily 07:00 America/Chicago via scripts/morning_digest.sh (cron) or the
    # manual trigger POST /api/digest/send. The From address must be a verified
    # sender in the SendGrid account.
    SENDGRID_API_KEY = os.environ.get("SENDGRID_API_KEY")
    DIGEST_FROM_EMAIL = os.environ.get("DIGEST_FROM_EMAIL", "luke.deyoung@gmail.com")
    DIGEST_RECIPIENTS = [
        entry.strip()
        for entry in os.environ.get("DIGEST_RECIPIENTS", "luke.deyoung@gmail.com").split(",")
        if entry.strip()
    ]
    DIGEST_TIMEZONE = os.environ.get("DIGEST_TIMEZONE", "America/Chicago")
    # Placeholder until hosting lands; the email renders whatever is configured.
    DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "https://bev-director-dashboard.example")
    # Alert sensitivity (see app/digest/builder.py).
    DIGEST_SWING_PCT = float(os.environ.get("DIGEST_SWING_PCT", "40"))
    DIGEST_SWING_FLOOR = os.environ.get("DIGEST_SWING_FLOOR", "200")
    DIGEST_VARIANCE_PCT = float(os.environ.get("DIGEST_VARIANCE_PCT", "10"))
    DIGEST_PRICE_PCT = float(os.environ.get("DIGEST_PRICE_PCT", "10"))
