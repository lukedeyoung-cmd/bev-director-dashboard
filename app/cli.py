"""Management CLI commands (flask <command>)."""

import datetime as dt

import click
import sqlalchemy as sa
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.mapping import DEFAULT_MIN_CONFIDENCE
from app.models.user import User
from app.models.venue import Venue


def _parse_date(value: str, option_name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise click.BadOptionUsage(
            option_name, f"{option_name} must be YYYY-MM-DD: {exc}"
        ) from exc


def _previous_business_date(timezone_name: str) -> dt.date:
    """Yesterday in the venue's timezone (the cron runs after closeout)."""
    from zoneinfo import ZoneInfo

    now_local = dt.datetime.now(ZoneInfo(timezone_name))
    return (now_local - dt.timedelta(days=1)).date()


def _toast_credentials(app) -> tuple[str, str]:
    """Toast client settings from config; errors before touching the API."""
    client_id = app.config.get("TOAST_CLIENT_ID")
    client_secret = app.config.get("TOAST_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise click.ClickException(
            "TOAST_CLIENT_ID / TOAST_CLIENT_SECRET are required in the environment "
            "(see .env.example)."
        )
    return client_id, client_secret


def _echo_sales_result(result) -> None:
    click.echo(
        f"  {result.business_date}: orders={result.orders_seen} "
        f"(voided {result.orders_voided}), checks={result.checks_seen}, "
        f"selections={result.selections_seen} "
        f"(voided {result.selections_voided}), items_created={result.items_created}, "
        f"daily_sales rows={result.rows_written}"
    )
    if result.open_items_without_guid:
        click.echo(
            f"  note: {result.open_items_without_guid} open items without a POS guid "
            "were skipped (no catalog identity)"
        )
    if result.dropped_discount_excess:
        click.echo(
            f"  note: {result.dropped_discount_excess} of comped tax could not be "
            "allocated to items and was dropped"
        )


def register_cli(app) -> None:
    from app.fixtures import register_fixture_commands

    register_fixture_commands(app)

    @app.cli.command("create-admin")
    @click.option("--email", required=True, help="Login email for the new admin.")
    @click.option("--name", required=True, help="Display name.")
    @click.password_option(help="Password (prompted interactively if omitted).")
    def create_admin(email: str, name: str, password: str) -> None:
        """Create an administrator account (run once per deployment)."""
        normalized = email.strip().lower()
        existing = db.session.scalar(sa.select(User).where(User.email == normalized))
        if existing is not None:
            raise click.ClickException(f"A user with email {normalized} already exists.")
        user = User(email=normalized, name=name.strip(), role="admin")
        user.password_hash = generate_password_hash(password)
        db.session.add(user)
        db.session.commit()
        click.echo(f"Created admin user {normalized}")

    @app.cli.command("create-user")
    @click.option("--email", required=True, help="Login email for the new user.")
    @click.option("--name", required=True, help="Display name.")
    @click.option(
        "--role",
        type=click.Choice(User.ROLES),
        default="viewer",
        show_default=True,
        help="Account role — bar_manager requires --venue.",
    )
    @click.option(
        "--venue",
        "venue_code",
        default=None,
        help="Venue code to bind a bar_manager to (required for role bar_manager).",
    )
    @click.password_option(help="Password (prompted interactively if omitted).")
    def create_user(
        email: str, name: str, role: str, venue_code: str | None, password: str
    ) -> None:
        """Create an account; bar_manager accounts are bound to one venue.

        There is no user-management UI — this is how Luke grants a bar
        manager access to their venue's ordering page after deploy.
        """
        normalized = email.strip().lower()
        existing = db.session.scalar(sa.select(User).where(User.email == normalized))
        if existing is not None:
            raise click.ClickException(f"A user with email {normalized} already exists.")

        venue_id = None
        if role == "bar_manager":
            if not venue_code:
                raise click.BadOptionUsage("--venue", "role bar_manager requires --venue.")
            venue = db.session.scalar(sa.select(Venue).where(Venue.code == venue_code))
            if venue is None:
                raise click.BadOptionUsage("--venue", f"No venue with code {venue_code!r}.")
            venue_id = venue.id

        user = User(email=normalized, name=name.strip(), role=role, venue_id=venue_id)
        user.password_hash = generate_password_hash(password)
        db.session.add(user)
        db.session.commit()
        scope = f", bound to venue {venue_code}" if venue_id else ""
        click.echo(f"Created {role} user {normalized}{scope}")

    # ------------------------------------------------------------------
    # Toast ingestion
    # ------------------------------------------------------------------
    @app.cli.command("toast-sync-catalog")
    @click.option("--venue", "venue_code", required=True, help="Venue code.")
    def toast_sync_catalog(venue_code: str) -> None:
        """Sync one venue's POS catalog (menus v2 + config v2)."""
        from app.toast import client_for_venue, get_venue_by_code, sync_catalog

        client_id, client_secret = _toast_credentials(app)
        venue = get_venue_by_code(venue_code)
        if not venue.pos_venue_ref:
            raise click.ClickException(f"Venue {venue.code} has no pos_venue_ref set.")
        result = sync_catalog(venue, client_for_venue(venue, client_id, client_secret))
        click.echo(
            f"Catalog sync for {venue.code}: seen={result.items_seen} "
            f"created={result.items_created} updated={result.items_updated}"
        )

    @app.cli.command("toast-sync-sales")
    @click.option("--venue", "venue_code", required=True, help="Venue code.")
    @click.option(
        "--business-date",
        "business_date_str",
        default=None,
        help="YYYY-MM-DD (default: previous day in the venue's timezone).",
    )
    def toast_sync_sales(venue_code: str, business_date_str: str | None) -> None:
        """Sync one venue's sales for one business date."""
        from app.toast import client_for_venue, get_venue_by_code, sync_business_date

        client_id, client_secret = _toast_credentials(app)
        venue = get_venue_by_code(venue_code)
        if not venue.pos_venue_ref:
            raise click.ClickException(f"Venue {venue.code} has no pos_venue_ref set.")
        business_date = (
            _parse_date(business_date_str, "--business-date")
            if business_date_str
            else _previous_business_date(venue.timezone)
        )
        client = client_for_venue(venue, client_id, client_secret)
        click.echo(f"Syncing {venue.code} business date {business_date}...")
        result = sync_business_date(venue, client, business_date)
        _echo_sales_result(result)

    @app.cli.command("toast-backfill")
    @click.option("--venue", "venue_code", required=True, help="Venue code.")
    @click.option("--start", "start_str", default=None, help="YYYY-MM-DD (inclusive).")
    @click.option("--end", "end_str", default=None, help="YYYY-MM-DD (inclusive).")
    def toast_backfill(venue_code: str, start_str: str | None, end_str: str | None) -> None:
        """Backfill one venue's sales over a date range, skipping failed dates."""
        from app.toast import backfill, client_for_venue, get_venue_by_code

        client_id, client_secret = _toast_credentials(app)
        venue = get_venue_by_code(venue_code)
        if not venue.pos_venue_ref:
            raise click.ClickException(f"Venue {venue.code} has no pos_venue_ref set.")
        end = (
            _parse_date(end_str, "--end")
            if end_str
            else _previous_business_date(venue.timezone)
        )
        start = (
            _parse_date(start_str, "--start")
            if start_str
            else end - dt.timedelta(days=app.config.get("TOAST_BACKFILL_DAYS", 365) - 1)
        )
        if start > end:
            raise click.BadOptionUsage("--start", "--start must not be after --end")

        client = client_for_venue(venue, client_id, client_secret)
        click.echo(f"Backfilling {venue.code} {start} .. {end}")
        results, failures = backfill(venue, client, start, end)
        for result in results:
            _echo_sales_result(result)
        click.echo(
            f"Backfill done: {len(results)} dates synced, {len(failures)} failed"
        )
        for failed_date, error in sorted(failures.items()):
            click.echo(f"  FAILED {failed_date}: {error}")
        if failures:
            raise click.ClickException(f"{len(failures)} date(s) failed; see above.")

    @app.cli.command("toast-sync")
    @click.option(
        "--business-date",
        "business_date_str",
        default=None,
        help="YYYY-MM-DD (default: previous day in each venue's timezone).",
    )
    def toast_sync(business_date_str: str | None) -> None:
        """Nightly job: catalog + sales sync for every connected venue.

        Schedule after closeout (e.g. 6:15 AM venue-local) via cron — see
        scripts/nightly_toast_sync.sh and the README's operations section.
        """
        from app.toast import (
            client_for_venue,
            sync_business_date,
            sync_catalog,
            venues_with_pos_refs,
        )

        client_id, client_secret = _toast_credentials(app)
        venues = venues_with_pos_refs()
        if not venues:
            raise click.ClickException(
                "No active venue has pos_venue_ref set — nothing to sync."
            )

        failed_venues: list[str] = []
        for venue in venues:
            client = client_for_venue(venue, client_id, client_secret)
            try:
                catalog = sync_catalog(venue, client)
                click.echo(
                    f"{venue.code}: catalog created={catalog.items_created} "
                    f"updated={catalog.items_updated}"
                )
                business_date = (
                    _parse_date(business_date_str, "--business-date")
                    if business_date_str
                    else _previous_business_date(venue.timezone)
                )
                result = sync_business_date(venue, client, business_date)
                _echo_sales_result(result)
            except Exception as exc:  # noqa: BLE001 — one venue must not block others
                db.session.rollback()
                failed_venues.append(venue.code)
                click.echo(f"{venue.code}: FAILED: {exc}", err=True)

        if failed_venues:
            raise click.ClickException(
                f"{len(failed_venues)} venue(s) failed: {', '.join(failed_venues)}"
            )
        click.echo(f"toast-sync complete for {len(venues)} venue(s).")

    # ------------------------------------------------------------------
    # Restaurant 365 OData ingestion
    # ------------------------------------------------------------------
    def _r365_credentials(app) -> tuple[str, str]:
        """R365 OData settings from config; errors before touching the API."""
        username = app.config.get("R365_ODATA_USERNAME")
        password = app.config.get("R365_ODATA_PASSWORD")
        if not username or not password:
            raise click.ClickException(
                "R365_ODATA_USERNAME / R365_ODATA_PASSWORD are required in the "
                "environment (see .env.example)."
            )
        return username, password

    def _r365_client(app):
        from app.r365 import R365ODataClient

        username, password = _r365_credentials(app)
        return R365ODataClient(
            username=username,
            password=password,
            base_url=app.config.get("R365_ODATA_BASE_URL"),
            requests_per_second=app.config.get("R365_REQUESTS_PER_SECOND", 2.0),
            timeout=app.config.get("R365_TIMEOUT_SECONDS", 30.0),
            page_size=app.config.get("R365_PAGE_SIZE", 1000),
        )

    def _echo_sync_result(result) -> None:
        click.echo(
            f"  {result.entity}: seen={result.rows_seen} "
            f"created={result.rows_created} updated={result.rows_updated}"
        )

    @app.cli.command("r365-sync-reference")
    def r365_sync_reference() -> None:
        """Full sync of R365 locations, vendors (Company) and items."""
        from app.r365 import sync_reference

        results = sync_reference(_r365_client(app))
        for result in results.values():
            _echo_sync_result(result)

    @app.cli.command("r365-backfill-history")
    @click.option("--start", "start_str", default="2025-11-01", help="YYYY-MM-DD (inclusive).")
    @click.option("--end", "end_str", default="2026-10-31", help="YYYY-MM-DD (inclusive).")
    @click.option(
        "--force",
        is_flag=True,
        default=False,
        help="Re-pull months already marked complete (default: skip them).",
    )
    @click.option(
        "--entities",
        "entities",
        multiple=True,
        type=click.Choice(["R365Transaction", "R365TransactionDetail"]),
        help="Restrict the backfill to these entities (repeatable; default: both).",
    )
    def r365_backfill_history(
        start_str: str, end_str: str, force: bool, entities: tuple[str, ...]
    ) -> None:
        """Month-by-month history load of Transaction headers and detail lines.

        Headers mirror every transaction type (AP invoices, transfers,
        adjustments, ...); AP-only spend is filtered at query time.
        Resumable: completed months recorded in r365_sync_state are skipped,
        so re-running after a failure only pulls the missing months.
        Use --entities R365Transaction for a header-only re-pull that leaves
        the already-complete detail mirror untouched.
        """
        from app.r365 import backfill_history

        start = _parse_date(start_str, "--start")
        end = _parse_date(end_str, "--end")
        if start > end:
            raise click.BadOptionUsage("--start", "--start must not be after --end")

        client = _r365_client(app)
        scope = f", entities: {', '.join(entities)}" if entities else ""
        click.echo(f"Backfilling R365 history {start} .. {end} (month by month){scope}")
        outcomes = backfill_history(
            client, start, end, force=force, entities=entities or None
        )
        for outcome in outcomes.values():
            if outcome.result is not None:
                click.echo(f"{outcome.entity}:")
                _echo_sync_result(outcome.result)
            if outcome.synced_months:
                click.echo(f"  synced months: {', '.join(outcome.synced_months)}")
            if outcome.skipped_months:
                click.echo(
                    f"  skipped (already complete): {', '.join(outcome.skipped_months)}"
                )
            if outcome.failed_month:
                click.echo(f"  FAILED {outcome.failed_month}: {outcome.error}", err=True)

        failed = [o for o in outcomes.values() if o.failed_month]
        if failed:
            raise click.ClickException(
                f"{len(failed)} entity/entities stopped on a failed month; "
                "re-run to resume after the failed month."
            )
        click.echo("R365 history backfill complete.")

    @app.cli.command("r365-sync-incremental")
    @click.option(
        "--since-days",
        default=3,
        show_default=True,
        help="Fallback look-back when no last-sync checkpoint exists yet.",
    )
    def r365_sync_incremental(since_days: int) -> None:
        """Nightly job: new/edited transactions and lines since the last sync.

        Headers of every transaction type are mirrored; AP-only spend is
        filtered at query time. Schedule daily (e.g. 04:30 America/Chicago,
        before the Toast sync) via scripts/nightly_r365_sync.sh.
        """
        from app.r365 import sync_incremental

        results = sync_incremental(_r365_client(app), since_days=since_days)
        for result in results.values():
            _echo_sync_result(result)
        click.echo("r365-sync-incremental complete.")

    @app.cli.command("r365-normalize-invoices")
    def r365_normalize_invoices() -> None:
        """Normalize mirrored AP invoices into Vendor/Invoice/InvoiceLine.

        Runs after the mirror syncs (see scripts/nightly_r365_sync.sh):
        derives unit costs (debit / quantity), maps R365 locations to venues
        via Venue.r365_location_ref, and skips transactions whose venue,
        vendor, or item mirror rows are not yet in place — re-run heals.
        """
        from app.r365 import normalize_invoices

        result = normalize_invoices(db.session)
        click.echo(
            f"Invoices created={result.invoices_created} updated={result.invoices_updated}, "
            f"lines={result.lines_written}, "
            f"vendors created={result.vendors_created} updated={result.vendors_updated}, "
            f"ingredients created={result.ingredients_created} updated={result.ingredients_updated}"
        )
        for reason in result.skipped_transactions:
            click.echo(f"  skipped: {reason}")

    @app.cli.command("r365-sync-vendors")
    def r365_sync_vendors() -> None:
        """Sync the curated Vendor directory from the R365 Company mirror.

        Upserts one Vendor per mirrored company by external_ref (the R365
        company GUID). Contact and rep fields are Luke-supplied and are
        never touched by this sync — the directory page flags them as
        pending until he fills them in.
        """
        from app.r365 import sync_vendors_from_mirror

        result = sync_vendors_from_mirror(db.session)
        click.echo(f"Vendors created={result.created} updated={result.updated}")

    # ------------------------------------------------------------------
    # OpenTable reservation covers (feature-gated)
    # ------------------------------------------------------------------
    def _opentable_client(app):
        from app.opentable.client import OpenTableClient

        client_id = app.config.get("OPENTABLE_CLIENT_ID")
        client_secret = app.config.get("OPENTABLE_CLIENT_SECRET")
        if not client_id or not client_secret:
            raise click.ClickException(
                "OPENTABLE_CLIENT_ID / OPENTABLE_CLIENT_SECRET are required in the "
                "environment (see .env.example)."
            )
        return OpenTableClient(
            client_id=client_id,
            client_secret=client_secret,
            auth_base_url=app.config["OPENTABLE_AUTH_BASE_URL"],
            api_base_url=app.config["OPENTABLE_API_BASE_URL"],
            reservations_path=app.config["OPENTABLE_RESERVATIONS_PATH"],
            requests_per_second=app.config["OPENTABLE_REQUESTS_PER_SECOND"],
            timeout=app.config["OPENTABLE_TIMEOUT_SECONDS"],
            page_size=app.config["OPENTABLE_PAGE_SIZE"],
        )

    @app.cli.command("opentable-sync-covers")
    @click.option(
        "--window-days",
        default=7,
        show_default=True,
        help="lastModified window to re-pull (covers recent edits/cancellations).",
    )
    def opentable_sync_covers(window_days: int) -> None:
        """Nightly job: covers-by-day for every configured venue.

        Aggregates reservation party sizes into daily_covers per venue per
        business date. Schedule via scripts/nightly_opentable_sync.sh, which
        no-ops unless OPENTABLE_ENABLED is set.
        """
        from datetime import UTC, datetime, timedelta

        from app.opentable.ingest import sync_all_venues

        refs = app.config.get("OPENTABLE_VENUE_REFS") or {}
        if not refs:
            raise click.ClickException(
                "OPENTABLE_VENUE_REFS is empty — configure venue-code:restaurant-id "
                "pairs (see .env.example)."
            )
        end = datetime.now(UTC)
        start = end - timedelta(days=window_days)
        outcome = sync_all_venues(
            db.session, _opentable_client(app), refs, start_utc=start, end_utc=end
        )
        for result in outcome.results:
            click.echo(
                f"  {result.venue_code}: reservations={result.rows_seen} "
                f"(skipped {result.rows_skipped}), daily_covers rows={result.days_written}"
            )
        for code in outcome.skipped_venues:
            click.echo(f"  {code}: skipped (no OpenTable ref or unknown venue code)")
        for restaurant_id, error in outcome.failed_venues.items():
            click.echo(f"  {restaurant_id}: FAILED: {error}", err=True)
        if not outcome.ok:
            raise click.ClickException(
                f"{len(outcome.failed_venues)} venue(s) failed"
            )
        click.echo("opentable-sync-covers complete.")

    @app.cli.command("send-digest")
    @click.option(
        "--business-date",
        "business_date_str",
        default=None,
        help="YYYY-MM-DD (default: newest business date present in sales data).",
    )
    def send_digest(business_date_str: str | None) -> None:
        """Build and send the morning digest email (schedule: 7:00 AM CT).

        Cron path — scripts/morning_digest.sh runs this daily. Manual trigger:
        POST /api/digest/send (session + CSRF) or this command on demand.
        """
        from app.digest import DigestError, send_morning_digest

        business_date = (
            _parse_date(business_date_str, "--business-date") if business_date_str else None
        )
        try:
            summary = send_morning_digest(app, business_date=business_date)
        except DigestError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(
            f"Digest sent: {summary['subject']} -> {summary['recipients']} recipient(s), "
            f"{summary['venues']} venue(s), {summary['alerts']} alert(s)."
        )


    # ------------------------------------------------------------------
    # Toast <-> R365 item mapping
    # ------------------------------------------------------------------
    @app.cli.command("map-suggest")
    @click.option("--venue", "venue_code", default=None, help="Venue code (default: all venues).")
    @click.option(
        "--min-confidence",
        default=DEFAULT_MIN_CONFIDENCE,
        show_default=True,
        help="Only suggest pairs scoring at or above this (0..1).",
    )
    @click.option(
        "--dry-run",
        is_flag=True,
        default=False,
        help="Score and report without writing any suggestions.",
    )
    def map_suggest(venue_code: str | None, min_confidence: float, dry_run: bool) -> None:
        """Propose Toast item -> R365 item mappings for human review.

        Writes the best-scoring candidate per active Toast item with status
        'suggested' — never approves. Review decisions are respected: rejected
        pairs are not re-proposed and approved mappings are left alone. Run
        repeatedly; review in the dashboard under Item mapping.
        """
        from app.mapping import suggest_mappings
        from app.models.venue import Venue

        venue_id = None
        if venue_code:
            venue = db.session.scalar(sa.select(Venue).where(Venue.code == venue_code))
            if venue is None:
                raise click.BadOptionUsage("--venue", f"No venue with code {venue_code!r}.")
            venue_id = venue.id

        scope = f"venue {venue_code}" if venue_code else "all venues"
        click.echo(f"Scoring {scope} (min confidence {min_confidence:.2f})...")
        stats = suggest_mappings(
            venue_id=venue_id, min_confidence=min_confidence, dry_run=dry_run
        )

        verb = "would create" if dry_run else "created"
        click.echo(
            f"Items considered: {stats.items_considered}\n"
            f"Suggestions {verb}: {stats.suggestions_created}\n"
            f"Confidence refreshed: {stats.suggestions_updated}\n"
            f"Kept existing suggestion: {stats.kept_stale}\n"
            f"Skipped (already approved): {stats.skipped_approved}\n"
            f"Skipped (pair rejected by reviewer): {stats.skipped_rejected}\n"
            f"Unmatched (no candidate at/above threshold): {stats.unmatched}"
        )
        click.echo("Confidence distribution of live suggestions:")
        for label, count in stats.confidence_buckets.items():
            click.echo(f"  {label}: {count}")
        if not dry_run:
            click.echo("Nothing is approved automatically — review in the dashboard.")
