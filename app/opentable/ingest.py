"""DB orchestration: idempotent OpenTable covers ingestion.

The nightly shape (mirrors the R365/Toast pattern): pull reservations
updated in a recent lastModified window per restaurant, aggregate them
into venue × business-date totals (pure transforms), and upsert into
`daily_covers` by the table's unique key. Re-running a window converges —
edited or cancelled reservations re-aggregate and overwrite their day.

Venue mapping: an OpenTable restaurant id per venue code comes from the
OPENTABLE_VENUE_REFS config (venue-code:restaurant-id pairs); venues
without a ref are skipped and reported, never guessed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.reservations import DailyCovers
from app.models.venue import Venue
from app.opentable.client import OpenTableClient
from app.opentable.transforms import daily_covers, parse_reservation

logger = logging.getLogger(__name__)

SOURCE = "opentable"


@dataclass
class CoversSyncResult:
    venue_code: str
    rows_seen: int = 0
    rows_skipped: int = 0
    days_written: int = 0

    def __add__(self, other: CoversSyncResult) -> CoversSyncResult:
        return CoversSyncResult(
            venue_code=self.venue_code,
            rows_seen=self.rows_seen + other.rows_seen,
            rows_skipped=self.rows_skipped + other.rows_skipped,
            days_written=self.days_written + other.days_written,
        )


@dataclass
class SyncOutcome:
    results: list[CoversSyncResult] = field(default_factory=list)
    skipped_venues: list[str] = field(default_factory=list)  # no ref configured
    failed_venues: dict[str, str] = field(default_factory=dict)  # ref -> error

    @property
    def ok(self) -> bool:
        return not self.failed_venues


def sync_venue_covers(
    session: Session,
    client: OpenTableClient,
    venue: Venue,
    restaurant_id: str,
    *,
    start_utc: datetime,
    end_utc: datetime,
) -> CoversSyncResult:
    """Pull one venue's reservation window and upsert its daily covers."""
    parsed: list[dict] = []
    seen = 0
    skipped = 0
    for row in client.iter_reservations(restaurant_id, start_utc=start_utc, end_utc=end_utc):
        seen += 1
        attrs = parse_reservation(row)
        if attrs is None:
            skipped += 1
            continue
        parsed.append(attrs)

    totals = daily_covers(parsed, timezone_name=venue.timezone)
    written = 0
    for business_date, day_totals in sorted(totals.items()):
        _upsert_daily_covers(
            session,
            venue_id=venue.id,
            business_date=business_date,
            covers=day_totals.covers,
            reservations_count=day_totals.reservations_count,
            source_venue_ref=restaurant_id,
        )
        written += 1
    session.commit()
    return CoversSyncResult(
        venue_code=venue.code, rows_seen=seen, rows_skipped=skipped, days_written=written
    )


def sync_all_venues(
    session: Session,
    client: OpenTableClient,
    refs: dict[str, str],
    *,
    start_utc: datetime,
    end_utc: datetime,
) -> SyncOutcome:
    """Sync every configured venue; one venue's failure never stops the rest."""
    outcome = SyncOutcome()
    venues = session.scalars(sa.select(Venue).where(Venue.is_active)).all()
    by_code = {venue.code: venue for venue in venues}

    for code in sorted(refs):
        restaurant_id = refs[code]
        venue = by_code.get(code)
        if venue is None:
            outcome.skipped_venues.append(code)
            continue
        try:
            outcome.results.append(
                sync_venue_covers(
                    session,
                    client,
                    venue,
                    restaurant_id,
                    start_utc=start_utc,
                    end_utc=end_utc,
                )
            )
        except Exception as exc:  # noqa: BLE001 — one venue's API failure must not
            # block the other five; the error is recorded and reported.
            outcome.failed_venues[restaurant_id] = str(exc)
            logger.exception("OpenTable covers sync failed for venue %s", code)
            session.rollback()
    outcome.skipped_venues.extend(sorted(set(by_code) - set(refs)))
    return outcome


def _upsert_daily_covers(
    session: Session,
    *,
    venue_id,
    business_date,
    covers: int,
    reservations_count: int,
    source_venue_ref: str,
) -> None:
    """Insert or update one venue-day row, keyed by the table's unique key."""
    row = session.scalar(
        sa.select(DailyCovers).where(
            DailyCovers.venue_id == venue_id,
            DailyCovers.business_date == business_date,
            DailyCovers.source == SOURCE,
        )
    )
    if row is None:
        row = DailyCovers(venue_id=venue_id, business_date=business_date, source=SOURCE)
        session.add(row)
    row.covers = covers
    row.reservations_count = reservations_count
    row.source_venue_ref = source_venue_ref


def nightly_window(*, now_utc: datetime | None = None) -> tuple[datetime, datetime]:
    """The lastModified window a nightly run should pull.

    Reservations can be edited for several days after service, so the
    nightly job re-pulls a trailing 7-day lastModified window in one
    bounded request set; re-aggregation makes the overlap harmless.
    """
    now = now_utc or datetime.now(UTC)
    return now - timedelta(days=7), now
